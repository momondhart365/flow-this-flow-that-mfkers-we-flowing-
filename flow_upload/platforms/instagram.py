"""Instagram Reels adapter: `POST /{ig-id}/media?media_type=REELS` (resumable) -> poll -> `media_publish`."""

from __future__ import annotations

from typing import Any

from ..errors import AuthError, TransientError
from .base import PublishRequest, PublishResult, Uploader

GRAPH_BASE = "https://graph.facebook.com"


class InstagramUploader(Uploader):
    platform = "instagram"

    # -- helpers -----------------------------------------------------------
    def _graph(self) -> str:
        return f"{GRAPH_BASE}/{self.cfg.meta.graph_version}"

    def _ig_user_id(self) -> str:
        token = self.require_token()
        ig_id = str(
            token.extra.get("ig_user_id")
            or self.cfg.profile_settings("instagram", self.profile).get("ig_user_id")
            or ""
        ).strip()
        if not ig_id:
            raise AuthError(
                "instagram: no linked Instagram professional account (instagram_business_account) on the Page — "
                "link an IG professional account to the Facebook Page and re-run `flow-upload auth facebook`",
            )
        return ig_id

    def _reel_url(self, media_id: str) -> str:
        return f"https://www.instagram.com/reel/{media_id}/"

    # -- Uploader API ------------------------------------------------------
    def publish(self, req: PublishRequest) -> PublishResult:
        token = self.require_token()
        ig_id = self._ig_user_id()
        size = self._file_size(req.video_path)

        # 1) create a resumable REELS container
        params: dict[str, Any] = {
            "media_type": "REELS",
            "upload_type": "resumable",
            "caption": req.caption or req.description,
            "access_token": token.access_token,
        }
        if req.thumb_offset_ms is not None:
            params["thumb_offset"] = str(int(req.thumb_offset_ms))
        created = self._request("POST", f"{self._graph()}/{ig_id}/media", data=params)
        body = self._json(created)
        container_id = str(body.get("id") or "")
        upload_uri = str(body.get("uri") or "")
        if not container_id or not upload_uri:
            raise TransientError("instagram: media container creation returned no id/uri", raw=created.text[:500])

        # 2) upload the bytes to the container's resumable uri
        data = self._read_file(req.video_path)
        self._request(
            "POST",
            upload_uri,
            headers={
                "Authorization": f"OAuth {token.access_token}",
                "offset": "0",
                "file_size": str(size),
                "Content-Type": "application/octet-stream",
            },
            content=data,
        )
        return PublishResult(state="processing", remote_id=container_id, detail="container_uploaded", raw={"container_id": container_id})

    def container_status(self, container_id: str) -> dict[str, Any]:
        token = self.require_token()
        resp = self._request(
            "GET",
            f"{self._graph()}/{container_id}",
            params={"fields": "status_code,status", "access_token": token.access_token},
        )
        return self._json(resp)

    def publish_container(self, container_id: str) -> PublishResult:
        token = self.require_token()
        ig_id = self._ig_user_id()
        resp = self._request(
            "POST",
            f"{self._graph()}/{ig_id}/media_publish",
            data={"creation_id": container_id, "access_token": token.access_token},
        )
        body = self._json(resp)
        media_id = str(body.get("id") or "")
        if not media_id:
            raise TransientError("instagram: media_publish returned no media id", raw=resp.text[:500])
        return PublishResult(state="published", remote_id=media_id, url=self._reel_url(media_id), detail="published", raw={"container_id": container_id, "media_id": media_id})

    def poll(self, remote_id: str, req: PublishRequest | None = None) -> PublishResult:
        self.require_token()
        st = self.container_status(remote_id)
        code = str(st.get("status_code") or "").upper()
        if code == "FINISHED":
            return self.publish_container(remote_id)
        if code in ("ERROR", "EXPIRED"):
            return PublishResult(state="failed", remote_id=remote_id, detail=f"container status_code={code}: {st.get('status') or ''}".strip(), raw=st)
        return PublishResult(state="processing", remote_id=remote_id, detail=code or "in_progress", raw=st)

    def publishing_limit(self) -> dict[str, Any]:
        """GET /{ig-id}/content_publishing_limit — current 24 h quota usage (for doctor)."""
        token = self.require_token()
        ig_id = self._ig_user_id()
        resp = self._request(
            "GET",
            f"{self._graph()}/{ig_id}/content_publishing_limit",
            params={"fields": "config,quota_usage", "access_token": token.access_token},
        )
        return self._json(resp)

    def dry_run_plan(self, req: PublishRequest) -> dict[str, Any]:
        ig_id = str(
            (self.token.extra.get("ig_user_id") if self.token else None)
            or self.cfg.profile_settings("instagram", self.profile).get("ig_user_id")
            or "<ig-user-id>"
        )
        size = self._file_size(req.video_path) if req.video_path else 0
        return {
            "platform": self.platform,
            "title": req.title,
            "description": req.description,
            "tags": [],
            "hashtags": req.hashtags,
            "privacy": "PUBLIC",
            "caption": req.caption or req.description,
            "thumbnail_path": None,
            "thumb_offset_ms": req.thumb_offset_ms,
            "steps": [
                {
                    "step": "create REELS container (resumable)",
                    "method": "POST",
                    "url": f"{self._graph()}/{ig_id}/media",
                    "data": {
                        "media_type": "REELS",
                        "upload_type": "resumable",
                        "caption": req.caption or req.description,
                        **({"thumb_offset": str(int(req.thumb_offset_ms))} if req.thumb_offset_ms is not None else {}),
                    },
                },
                {
                    "step": "upload video bytes to container uri",
                    "method": "POST",
                    "url": "<uri from step 1>",
                    "headers": {"Authorization": "OAuth <page token>", "offset": "0", "file_size": str(size)},
                },
                {"step": "poll container", "method": "GET", "url": f"{self._graph()}/<container-id>", "params": {"fields": "status_code,status"}},
                {"step": "media_publish", "method": "POST", "url": f"{self._graph()}/{ig_id}/media_publish", "data": {"creation_id": "<container-id>"}},
            ],
        }
