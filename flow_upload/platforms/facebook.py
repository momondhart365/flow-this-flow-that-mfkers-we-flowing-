"""Facebook Reels adapter: `POST /{page-id}/video_reels` start -> rupload -> finish."""

from __future__ import annotations

from typing import Any

from ..errors import AuthError, InvalidRequestError, TransientError
from .base import PublishRequest, PublishResult, Uploader

GRAPH_BASE = "https://graph.facebook.com"
RUPLOAD_BASE = "https://rupload.facebook.com/video-upload"


class FacebookUploader(Uploader):
    platform = "facebook"

    # -- helpers -----------------------------------------------------------
    def _graph(self) -> str:
        return f"{GRAPH_BASE}/{self.cfg.meta.graph_version}"

    def _page_id(self) -> str:
        token = self.require_token()
        page_id = str(token.extra.get("page_id") or self.cfg.profile_settings("facebook", self.profile).get("page_id") or "").strip()
        if not page_id:
            raise AuthError(
                "facebook: no Page id in the stored Meta token — re-run `flow-upload auth facebook`",
                remediation="Run `flow-upload auth facebook --profile <name>` and pick a Page you manage.",
            )
        return page_id

    def _video_state(self, req: PublishRequest) -> str:
        if req.scheduled_at is not None:
            return "SCHEDULED"
        if req.privacy == "DRAFT":
            return "DRAFT"
        return "PUBLISHED"

    def _finish_data(self, req: PublishRequest, video_id: str, access_token: str | None = None) -> dict[str, Any]:
        state = self._video_state(req)
        data: dict[str, Any] = {
            "video_id": video_id,
            "upload_phase": "finish",
            "video_state": state,
            "description": req.description,
            "access_token": access_token if access_token is not None else self.require_token().access_token,
        }
        if req.title:
            data["title"] = req.title
        if state == "SCHEDULED" and req.scheduled_at is not None:
            data["scheduled_publish_time"] = str(int(req.scheduled_at))
        return data

    def _reel_url(self, video_id: str) -> str:
        # Documented public Reel URL shape. The exact live redirect form is UNVERIFIED on this
        # VM (no live API call); the graph video id in `remote_id` is the authoritative handle.
        return f"https://www.facebook.com/reels/{video_id}/"

    # -- Uploader API ------------------------------------------------------
    def publish(self, req: PublishRequest) -> PublishResult:
        token = self.require_token()
        page_id = self._page_id()
        size = self._file_size(req.video_path)

        # 1) start
        start = self._request(
            "POST",
            f"{self._graph()}/{page_id}/video_reels",
            data={"upload_phase": "start", "access_token": token.access_token},
        )
        start_json = self._json(start)
        video_id = str(start_json.get("video_id") or "")
        upload_url = str(start_json.get("upload_url") or "")
        if not video_id:
            raise TransientError("facebook: video_reels start returned no video_id", raw=start.text[:500])
        if not upload_url:
            upload_url = f"{RUPLOAD_BASE}/{self.cfg.meta.graph_version}/{video_id}"

        # 2) upload bytes to rupload
        data = self._read_file(req.video_path)
        up = self._request(
            "POST",
            upload_url,
            headers={
                "Authorization": f"OAuth {token.access_token}",
                "offset": "0",
                "file_size": str(size),
                "Content-Type": "application/octet-stream",
            },
            content=data,
        )
        up_json = self._json(up)
        if up_json.get("success") is False or str(up_json.get("success")).lower() == "false":
            raise TransientError("facebook: rupload reported success=false", raw=up.text[:500])

        # 3) finish
        fin = self._request("POST", f"{self._graph()}/{page_id}/video_reels", data=self._finish_data(req, video_id))
        fin_json = self._json(fin)
        if fin_json.get("success") is False:
            raise TransientError("facebook: video_reels finish returned success=false", raw=fin.text[:500])
        state = self._video_state(req)
        url = self._reel_url(video_id) if state == "PUBLISHED" else None
        return PublishResult(
            state="published",
            remote_id=video_id,
            url=url,
            detail={"PUBLISHED": "published", "DRAFT": "draft", "SCHEDULED": "scheduled"}.get(state, state.lower()),
            raw={"video_state": state, "start": start_json, "finish": fin_json},
        )

    def poll(self, remote_id: str, req: PublishRequest | None = None) -> PublishResult:
        token = self.require_token()
        resp = self._request(
            "GET",
            f"{self._graph()}/{remote_id}",
            params={"fields": "status", "access_token": token.access_token},
        )
        body = self._json(resp)
        status = (body.get("status") or {}) if isinstance(body.get("status"), dict) else {}
        video_status = str(status.get("video_status") or "").lower()
        if video_status in ("ready", "published"):
            return PublishResult(state="published", remote_id=remote_id, url=self._reel_url(remote_id), detail=video_status, raw=body)
        if video_status in ("error", "failed"):
            errors = status.get("errors") or []
            return PublishResult(state="failed", remote_id=remote_id, detail=f"video_status=error {errors}".strip(), raw=body)
        return PublishResult(state="processing", remote_id=remote_id, detail=video_status or "processing", raw=body)

    def dry_run_plan(self, req: PublishRequest) -> dict[str, Any]:
        page_id = str(
            (self.token.extra.get("page_id") if self.token else None)
            or self.cfg.profile_settings("facebook", self.profile).get("page_id")
            or "<page-id>"
        )
        size = self._file_size(req.video_path) if req.video_path else 0
        state = self._video_state(req)
        return {
            "platform": self.platform,
            "title": req.title,
            "description": req.description,
            "tags": [],
            "hashtags": req.hashtags,
            "privacy": state,
            "thumbnail_path": None,
            "scheduled_publish_at": req.scheduled_at,
            "steps": [
                {
                    "step": "video_reels start",
                    "method": "POST",
                    "url": f"{self._graph()}/{page_id}/video_reels",
                    "data": {"upload_phase": "start"},
                },
                {
                    "step": "rupload video bytes",
                    "method": "POST",
                    "url": f"{RUPLOAD_BASE}/{self.cfg.meta.graph_version}/<video_id>",
                    "headers": {"Authorization": "OAuth <page token>", "offset": "0", "file_size": str(size), "Content-Type": "application/octet-stream"},
                },
                {
                    "step": "video_reels finish",
                    "method": "POST",
                    "url": f"{self._graph()}/{page_id}/video_reels",
                    "data": {k: v for k, v in self._finish_data(req, "<video_id>", access_token="<page token>").items() if k != "access_token"},
                },
            ],
        }


def validate_page_id(page_id: str) -> None:
    if not page_id or not page_id.isdigit():
        raise InvalidRequestError(f"invalid Facebook Page id: {page_id!r}")
