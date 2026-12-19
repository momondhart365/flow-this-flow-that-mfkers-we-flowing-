"""TikTok adapter: creator-info -> Direct Post init (FILE_UPLOAD) -> chunked PUT -> status poll.

Unaudited apps can only post `SELF_ONLY` (private); the adapter surfaces TikTok's
`unaudited_client_can_only_post_to_private_accounts` as PolicyBlockedError with
remediation text instead of hiding it.
"""

from __future__ import annotations

import math
from typing import Any

from ..errors import (
    AuthError,
    InvalidRequestError,
    PolicyBlockedError,
    RateLimitedError,
    TransientError,
)
from .base import PublishRequest, PublishResult, Uploader

TIKTOK_API = "https://open.tiktokapis.com/v2/post/publish"
CREATOR_INFO_URL = f"{TIKTOK_API}/creator_info/query/"
INIT_URL = f"{TIKTOK_API}/video/init/"
STATUS_URL = f"{TIKTOK_API}/status/fetch/"

MB = 1024 * 1024
SINGLE_CHUNK_MAX = 5 * MB          # < 5 MB: one request with the whole file
CHUNK_UPPER_BOUND = 64 * MB        # chunk_size must stay within 5-64 MB above that
DEFAULT_CHUNK = 10 * MB
DEFAULT_COVER_TIMESTAMP_MS = 1000  # used when the request carries no thumb_offset_ms

UNAUDITED_REMEDIATION = (
    "Your TikTok app is not audited: TikTok only allows SELF_ONLY (private) posts from it, to at most 5 users "
    "per 24 h. Use privacy `private`/SELF_ONLY until the app passes the Content Posting API / Direct Post audit "
    "(developers.tiktok.com -> your app -> Content Posting API -> Apply for audit)."
)


def tiktok_error_code(body: dict[str, Any]) -> str:
    err = body.get("error")
    if isinstance(err, dict):
        return str(err.get("code") or "")
    return str(err or "")


def tiktok_error_message(body: dict[str, Any]) -> str:
    err = body.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or "")
    return ""


def raise_for_tiktok_error(body: dict[str, Any], *, platform: str = "tiktok") -> None:
    code = tiktok_error_code(body)
    if code.lower() in ("", "ok"):
        return
    message = tiktok_error_message(body)
    low = f"{code} {message}".lower()
    if "unaudited" in low or "private account" in low:
        raise PolicyBlockedError(
            f"tiktok: {code}: {message}".strip(), remediation=UNAUDITED_REMEDIATION, raw=str(body)[:1000]
        )
    if code in ("rate_limit_exceeded", "spam_risk_too_many_posts") or "rate limit" in low or "too many" in low:
        raise RateLimitedError(f"tiktok: {code}: {message}".strip(), raw=str(body)[:1000])
    if code in ("access_token_invalid", "access_token_expired", "scope_not_authorized", "scope_permission_missed"):
        raise AuthError(f"tiktok: {code}: {message}".strip(), remediation="Run `flow-upload auth tiktok` (ensure the video.publish scope is granted).", raw=str(body)[:1000])
    if code.startswith("internal") or code in ("internal_error",):
        raise TransientError(f"tiktok: {code}: {message}".strip(), raw=str(body)[:1000])
    raise InvalidRequestError(f"tiktok: {code}: {message}".strip(), raw=str(body)[:1000])


def chunk_plan(size: int) -> list[tuple[int, int]]:
    """Return [(offset, length), ...] for TikTok FILE_UPLOAD."""
    if size <= 0:
        raise InvalidRequestError("tiktok: empty video file")
    if size <= CHUNK_UPPER_BOUND:
        return [(0, size)]
    chunk = DEFAULT_CHUNK
    count = math.ceil(size / chunk)
    plan = []
    off = 0
    while off < size:
        length = min(chunk, size - off)
        plan.append((off, length))
        off += length
    assert len(plan) == count
    return plan


class TikTokUploader(Uploader):
    platform = "tiktok"

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.require_token().access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        }

    def creator_info(self) -> dict[str, Any]:
        resp = self._request("POST", CREATOR_INFO_URL, headers=self._headers(), json={})
        body = self._json(resp)
        raise_for_tiktok_error(body, platform=self.platform)
        return dict(body.get("data") or {})

    def _post_info(self, req: PublishRequest) -> dict[str, Any]:
        privacy = req.privacy or "SELF_ONLY"
        return {
            "title": req.title,
            "privacy_level": privacy,
            "disable_duet": False,
            "disable_comment": False,
            "disable_stitch": False,
            "video_cover_timestamp_ms": int(req.thumb_offset_ms if req.thumb_offset_ms is not None else DEFAULT_COVER_TIMESTAMP_MS),
            "is_aigc": bool(req.ai_disclosure),
        }

    def _source_info(self, req: PublishRequest) -> dict[str, Any]:
        size = self._file_size(req.video_path)
        plan = chunk_plan(size)
        # chunk_size is the size of the first chunk: == size for a single-chunk upload (<=64 MB),
        # DEFAULT_CHUNK for multi-chunk uploads
        return {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": plan[0][1], "total_chunk_count": len(plan)}

    # -- Uploader API ------------------------------------------------------
    def publish(self, req: PublishRequest) -> PublishResult:
        self.require_token()
        info = self.creator_info()
        max_dur = info.get("max_video_post_duration_sec")
        if max_dur:
            from ..media import probe

            dur = probe(req.video_path).duration
            if dur > float(max_dur) + 1e-6:
                raise InvalidRequestError(
                    f"tiktok: this creator's max_video_post_duration_sec is {max_dur} s but the clip is {dur:.1f} s — split it"
                )
        size = self._file_size(req.video_path)
        plan = chunk_plan(size)
        init_body = {"post_info": self._post_info(req), "source_info": self._source_info(req)}
        resp = self._request("POST", INIT_URL, headers=self._headers(), json=init_body)
        body = self._json(resp)
        raise_for_tiktok_error(body, platform=self.platform)
        data = body.get("data") or {}
        publish_id = str(data.get("publish_id") or "")
        upload_url = str(data.get("upload_url") or "")
        if not publish_id or not upload_url:
            raise TransientError("tiktok: video init returned no publish_id/upload_url", raw=resp.text[:500])

        raw_bytes = self._read_file(req.video_path)
        for offset, length in plan:
            end = offset + length - 1
            chunk = raw_bytes[offset : offset + length]
            try:
                up = self.client.put(
                    upload_url,
                    headers={
                        "Content-Type": "video/mp4",
                        "Content-Range": f"bytes {offset}-{end}/{size}",
                        "Content-Length": str(len(chunk)),
                    },
                    content=chunk,
                )
            except Exception as exc:  # noqa: BLE001
                raise TransientError(f"tiktok: chunk upload failed: {exc}") from exc
            if up.status_code >= 400:
                from ..errors import error_for_status

                raise error_for_status(up.status_code, up.text, platform=self.platform)
        return PublishResult(state="processing", remote_id=publish_id, detail="uploaded", raw={"publish_id": publish_id, "chunks": len(plan)})

    def poll(self, remote_id: str, req: PublishRequest | None = None) -> PublishResult:
        self.require_token()
        resp = self._request("POST", STATUS_URL, headers=self._headers(), json={"publish_id": remote_id})
        body = self._json(resp)
        raise_for_tiktok_error(body, platform=self.platform)
        data = body.get("data") or {}
        status = str(data.get("status") or "").upper()
        if status == "PUBLISH_COMPLETE":
            post_ids = data.get("publicly_available_post_id") or []
            vid = str(post_ids[0]) if isinstance(post_ids, list) and post_ids else remote_id
            username = str(data.get("creator_username") or (self.token.extra.get("username") if self.token else "") or "")
            url = f"https://www.tiktok.com/@{username}/video/{vid}" if username else f"https://www.tiktok.com/video/{vid}"
            return PublishResult(state="published", remote_id=vid, url=url, detail="published", raw=body)
        if status == "FAILED":
            reason = str(data.get("fail_reason") or "unknown")
            return PublishResult(state="failed", remote_id=remote_id, detail=f"FAILED: {reason}", raw=body)
        return PublishResult(state="processing", remote_id=remote_id, detail=status or "processing", raw=body)

    def dry_run_plan(self, req: PublishRequest) -> dict[str, Any]:
        size = self._file_size(req.video_path) if req.video_path else 0
        plan = chunk_plan(size) if size else [(0, 0)]
        post_info = self._post_info(req)
        source_info = {
            "source": "FILE_UPLOAD",
            "video_size": size,
            "chunk_size": plan[0][1] if plan else 0,
            "total_chunk_count": len(plan),
        }
        steps: list[dict[str, Any]] = [
            {"step": "creator_info query", "method": "POST", "url": CREATOR_INFO_URL, "body": {}},
            {"step": "video init", "method": "POST", "url": INIT_URL, "body": {"post_info": post_info, "source_info": source_info}},
        ]
        for offset, length in plan:
            steps.append(
                {
                    "step": f"PUT chunk {offset}-{offset + length - 1}",
                    "method": "PUT",
                    "url": "<upload_url from init>",
                    "headers": {"Content-Type": "video/mp4", "Content-Range": f"bytes {offset}-{offset + length - 1}/{size}"},
                }
            )
        steps.append({"step": "status poll", "method": "POST", "url": STATUS_URL, "body": {"publish_id": "<publish_id>"}})
        return {
            "platform": self.platform,
            "title": post_info["title"],
            "description": post_info["title"],
            "tags": [],
            "hashtags": req.hashtags,
            "privacy": post_info["privacy_level"],
            "is_aigc": post_info["is_aigc"],
            "thumbnail_path": None,
            "warnings": [
                "Unaudited TikTok apps can only post SELF_ONLY (private); public posts need the Content Posting API audit."
            ]
            if req.privacy != "SELF_ONLY"
            else [],
            "steps": steps,
        }
