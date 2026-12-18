"""YouTube Shorts adapter: Data API v3 resumable `videos.insert` + `thumbnails.set`.

Quota (as of Dec 2026 — see limits.QUOTAS["youtube"]): videos.insert is 1 call from its
own 100 calls/day bucket; thumbnails.set is 50 units of the shared 10,000 units/day pool.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..errors import InvalidRequestError, TransientError
from .base import PublishRequest, PublishResult, Uploader

YT_API = "https://www.googleapis.com/youtube/v3"
YT_UPLOAD = "https://www.googleapis.com/upload/youtube/v3"


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class YouTubeUploader(Uploader):
    platform = "youtube"

    # -- helpers -----------------------------------------------------------
    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.require_token().access_token}"}

    def _insert_body(self, req: PublishRequest) -> dict[str, Any]:
        snippet: dict[str, Any] = {
            "title": req.title,
            "description": req.description,
            "categoryId": str(self.cfg.category_id),
        }
        if req.tags:
            snippet["tags"] = list(req.tags)
        status: dict[str, Any] = {
            "privacyStatus": req.privacy or "private",
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": bool(req.ai_disclosure),
        }
        if req.scheduled_at is not None:
            # native scheduling: the video must be private with publishAt set
            status["privacyStatus"] = "private"
            status["publishAt"] = iso_utc(req.scheduled_at)
        return {"snippet": snippet, "status": status}

    def _video_url(self, remote_id: str, req: PublishRequest | None) -> str:
        if req is not None and not req.longform:
            return f"https://www.youtube.com/shorts/{remote_id}"
        return f"https://www.youtube.com/watch?v={remote_id}"

    # -- Uploader API ------------------------------------------------------
    def publish(self, req: PublishRequest) -> PublishResult:
        self.require_token()
        body = self._insert_body(req)
        size = self._file_size(req.video_path)
        params = {"uploadType": "resumable", "part": "snippet,status"}
        resp = self._request(
            "POST",
            f"{YT_UPLOAD}/videos",
            params=params,
            headers={
                **self._auth_headers(),
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Length": str(size),
                "X-Upload-Content-Type": "video/*",
            },
            json=body,
        )
        upload_url = resp.headers.get("location") or resp.headers.get("Location")
        if not upload_url:
            raise TransientError("youtube: resumable upload session returned no Location header")
        data = self._read_file(req.video_path)
        put = self._request(
            "PUT",
            upload_url,
            headers={"Content-Type": "video/mp4", "Content-Length": str(len(data))},
            content=data,
        )
        video = self._json(put)
        remote_id = str(video.get("id") or "")
        if not remote_id:
            raise TransientError("youtube: upload finished without a video id", raw=put.text[:500])
        raw: dict[str, Any] = {"video_id": remote_id, "status": video.get("status", {})}
        if req.thumbnail_path:
            try:
                self.set_thumbnail(remote_id, req.thumbnail_path)
                raw["thumbnail_set"] = True
            except Exception as exc:  # noqa: BLE001 - thumbnail failure must not hide a successful upload
                raw["thumbnail_error"] = f"{type(exc).__name__}: {exc}"
        return PublishResult(state="published", remote_id=remote_id, url=self._video_url(remote_id, req), detail="uploaded", raw=raw)

    def set_thumbnail(self, video_id: str, thumbnail_path: str) -> dict[str, Any]:
        data = self._read_file(thumbnail_path)
        resp = self._request(
            "POST",
            f"{YT_UPLOAD}/thumbnails/set",
            params={"videoId": video_id, "uploadType": "media"},
            headers={**self._auth_headers(), "Content-Type": "image/jpeg", "Content-Length": str(len(data))},
            content=data,
        )
        return self._json(resp)

    def poll(self, remote_id: str, req: PublishRequest | None = None) -> PublishResult:
        self.require_token()
        resp = self._request(
            "GET",
            f"{YT_API}/videos",
            params={"part": "status,processingDetails", "id": remote_id},
            headers=self._auth_headers(),
        )
        body = self._json(resp)
        items = body.get("items") or []
        if not items:
            return PublishResult(state="failed", remote_id=remote_id, detail="video not found")
        status = items[0].get("status") or {}
        upload_status = str(status.get("uploadStatus") or "").lower()
        fail = str(status.get("failureReason") or status.get("rejectionReason") or "")
        if upload_status in ("failed", "rejected"):
            return PublishResult(state="failed", remote_id=remote_id, detail=f"uploadStatus={upload_status} {fail}".strip(), raw={"status": status})
        if upload_status in ("processed", ""):
            return PublishResult(state="published", remote_id=remote_id, url=self._video_url(remote_id, req), detail=upload_status or "processed", raw={"status": status})
        return PublishResult(state="processing", remote_id=remote_id, detail=upload_status, raw={"status": status})

    def dry_run_plan(self, req: PublishRequest) -> dict[str, Any]:
        body = self._insert_body(req)
        size = self._file_size(req.video_path) if req.video_path else 0
        steps: list[dict[str, Any]] = [
            {
                "step": "videos.insert (resumable session)",
                "method": "POST",
                "url": f"{YT_UPLOAD}/videos",
                "params": {"uploadType": "resumable", "part": "snippet,status"},
                "body": body,
                "headers": {"X-Upload-Content-Length": str(size), "X-Upload-Content-Type": "video/*"},
            },
            {
                "step": "upload video bytes",
                "method": "PUT",
                "url": "<Location from step 1>",
                "headers": {"Content-Type": "video/mp4", "Content-Length": str(size)},
            },
        ]
        if req.thumbnail_path:
            steps.append(
                {
                    "step": "thumbnails.set",
                    "method": "POST",
                    "url": f"{YT_UPLOAD}/thumbnails/set",
                    "params": {"videoId": "<video id>", "uploadType": "media"},
                    "body": "<thumbnail JPEG bytes>",
                }
            )
        return {
            "platform": self.platform,
            "title": req.title,
            "description": req.description,
            "tags": req.tags,
            "hashtags": req.hashtags,
            "privacy": body["status"]["privacyStatus"],
            "scheduled_publish_at": body["status"].get("publishAt"),
            "containsSyntheticMedia": body["status"]["containsSyntheticMedia"],
            "thumbnail_path": req.thumbnail_path,
            "steps": steps,
        }
