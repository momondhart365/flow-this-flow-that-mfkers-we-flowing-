"""Uploader protocol shared by the four platform adapters."""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

import httpx

from ..config import UploaderConfig
from ..errors import AuthError, TransientError, error_for_status
from ..auth.store import TokenSet


@dataclass
class PublishRequest:
    platform: str
    profile: str = "default"
    part_index: int = 1
    part_count: int = 1
    video_path: str = ""
    title: str = ""
    description: str = ""
    tags: list[str] = field(default_factory=list)
    hashtags: list[str] = field(default_factory=list)
    caption: str = ""
    privacy: str = "private"
    thumbnail_path: str | None = None
    scheduled_at: float | None = None
    ai_disclosure: bool = True
    longform: bool = False
    thumb_offset_ms: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_json(cls, text: str | dict[str, Any]) -> "PublishRequest":
        data = json.loads(text) if isinstance(text, str) else dict(text)
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PublishResult:
    state: str  # published | processing | failed
    remote_id: str | None = None
    url: str | None = None
    detail: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"state": self.state, "remote_id": self.remote_id, "url": self.url, "detail": self.detail}


class Uploader(ABC):
    platform: str = "base"

    def __init__(
        self,
        cfg: UploaderConfig,
        *,
        profile: str = "default",
        token: TokenSet | None = None,
        client: httpx.Client | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.cfg = cfg
        self.profile = profile
        self.token = token
        self.clock = clock
        self._owns_client = client is None
        self.client = client or httpx.Client(timeout=httpx.Timeout(180.0, connect=30.0))

    # -- lifecycle ---------------------------------------------------------
    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    # -- helpers -----------------------------------------------------------
    def require_token(self) -> TokenSet:
        if self.token is None or not self.token.access_token:
            raise AuthError(
                f"{self.platform}: no stored token for profile {self.profile!r}",
                remediation=f"Run `flow-upload auth {self.platform} --profile {self.profile}`.",
            )
        return self.token

    def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Perform one HTTP request, mapping transport errors and HTTP status to the taxonomy."""
        try:
            resp = self.client.request(method, url, **kwargs)
        except httpx.TimeoutException as exc:
            raise TransientError(f"{self.platform}: request timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise TransientError(f"{self.platform}: network error: {exc}") from exc
        if resp.status_code >= 400:
            retry_after = None
            ra = resp.headers.get("retry-after") or resp.headers.get("Retry-After")
            if ra:
                try:
                    retry_after = float(ra)
                except ValueError:
                    retry_after = None
            raise error_for_status(resp.status_code, resp.text, platform=self.platform, retry_after=retry_after)
        return resp

    @staticmethod
    def _json(resp: httpx.Response) -> dict[str, Any]:
        if not resp.content:
            return {}
        try:
            data = resp.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def _file_size(self, path: str) -> int:
        import os

        return os.path.getsize(path)

    def _read_file(self, path: str) -> bytes:
        with open(path, "rb") as fh:
            return fh.read()

    # -- interface ---------------------------------------------------------
    @abstractmethod
    def publish(self, req: PublishRequest) -> PublishResult: ...

    @abstractmethod
    def poll(self, remote_id: str, req: PublishRequest | None = None) -> PublishResult: ...

    @abstractmethod
    def dry_run_plan(self, req: PublishRequest) -> dict[str, Any]:
        """Describe the HTTP calls `publish` would make, without sending anything."""
