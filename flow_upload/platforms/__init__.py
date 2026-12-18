"""Platform adapters (official APIs only) behind one Uploader protocol."""

from __future__ import annotations

import time
from typing import Any, Callable

import httpx

from ..auth.store import TokenStore
from ..config import UploaderConfig
from ..errors import ConfigurationError
from ..limits import PLATFORMS
from .base import PublishRequest, PublishResult, Uploader
from .facebook import FacebookUploader
from .instagram import InstagramUploader
from .tiktok import TikTokUploader
from .youtube import YouTubeUploader

UPLOADERS: dict[str, type[Uploader]] = {
    "youtube": YouTubeUploader,
    "facebook": FacebookUploader,
    "instagram": InstagramUploader,
    "tiktok": TikTokUploader,
}

__all__ = [
    "PLATFORMS",
    "PublishRequest",
    "PublishResult",
    "Uploader",
    "UPLOADERS",
    "FacebookUploader",
    "InstagramUploader",
    "TikTokUploader",
    "YouTubeUploader",
    "make_uploader",
    "parse_platforms",
]


def parse_platforms(value: str | None) -> list[str]:
    if value is None or str(value).strip().lower() in ("", "all"):
        return list(PLATFORMS)
    out: list[str] = []
    for item in str(value).split(","):
        name = item.strip().lower()
        if not name:
            continue
        if name not in PLATFORMS:
            raise ConfigurationError(f"unknown platform {name!r}; choose from {', '.join(PLATFORMS)} or 'all'")
        if name not in out:
            out.append(name)
    if not out:
        raise ConfigurationError("no platforms selected")
    return out


def make_uploader(
    platform: str,
    cfg: UploaderConfig,
    *,
    profile: str | None = None,
    store: TokenStore | None = None,
    client: httpx.Client | None = None,
    dry_run: bool = False,
    clock: Callable[[], float] = time.time,
    refresh: bool = True,
) -> Uploader:
    """Build the adapter for `platform`; loads a valid token unless `dry_run`."""
    if platform not in UPLOADERS:
        raise ConfigurationError(f"unknown platform: {platform}")
    pname = cfg.resolve_profile("facebook" if platform in ("facebook", "instagram") else platform, profile)
    token = None
    if not dry_run:
        if store is None:
            raise ConfigurationError("a TokenStore is required for live uploads")
        token = store.load(platform, pname)
        if token is None or not token.access_token:
            from ..errors import AuthError

            raise AuthError(
                f"{platform}: no stored token for profile {pname!r}",
                remediation=f"Run `flow-upload auth {platform} --profile {pname}`.",
            )
        if token.is_expired(clock()):
            if not refresh:
                from ..errors import AuthError

                raise AuthError(f"{platform}: token expired — re-run `flow-upload auth {platform}`")
            from ..auth.flows import refresh_tokens

            owned = client is None
            rc = client or httpx.Client(timeout=60.0)
            try:
                token = refresh_tokens(platform, token, cfg, client=rc, clock=clock)
                store.save(token)
            finally:
                if owned:
                    rc.close()
    return UPLOADERS[platform](cfg, profile=pname, token=token, client=client, clock=clock)
