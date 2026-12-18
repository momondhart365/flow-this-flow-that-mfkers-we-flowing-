"""Token store: one JSON file per (platform, profile), dir 0700 / files 0600, atomic writes.

Default location: $FLOW_UPLOAD_TOKENS_DIR or ~/.config/flow-upload/tokens (outside the repo).
Token values are never written to logs, doctor output or the queue database.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..errors import AuthError

STORE_PLATFORMS = ("youtube", "meta", "tiktok")


def token_store_platform(platform: str) -> str:
    """facebook + instagram share the Meta (Facebook Login) token."""
    return "meta" if platform in ("facebook", "instagram") else platform


@dataclass
class TokenSet:
    platform: str
    profile: str = "default"
    access_token: str = ""
    refresh_token: str = ""
    token_type: str = "Bearer"
    expires_at: float | None = None
    scopes: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)
    obtained_at: float = 0.0

    def is_expired(self, now: float | None = None, skew: float = 60.0) -> bool:
        if self.expires_at is None:
            return False
        now = time.time() if now is None else now
        return now >= float(self.expires_at) - skew

    def status_dict(self, now: float | None = None) -> dict[str, Any]:
        """Status WITHOUT secret values (safe for doctor / JSON output)."""
        return {
            "platform": self.platform,
            "profile": self.profile,
            "configured": bool(self.access_token),
            "expires_at": self.expires_at,
            "expired": self.is_expired(now),
            "has_refresh_token": bool(self.refresh_token),
            "scopes": list(self.scopes),
            "page_id": self.extra.get("page_id"),
            "ig_user_id": self.extra.get("ig_user_id"),
            "open_id_set": bool(self.extra.get("open_id")),
            "obtained_at": self.obtained_at,
        }


class TokenStore:
    def __init__(self, tokens_dir: str | Path, *, clock: Callable[[], float] = time.time) -> None:
        self.dir = Path(tokens_dir).expanduser()
        self._clock = clock

    # -- paths -------------------------------------------------------------
    def _file(self, platform: str, profile: str) -> Path:
        safe_p = platform.replace("/", "_")
        safe_pr = profile.replace("/", "_")
        return self.dir / f"{safe_p}__{safe_pr}.json"

    def exists(self, platform: str, profile: str = "default") -> bool:
        return self._file(token_store_platform(platform), profile).is_file()

    # -- read/write --------------------------------------------------------
    def load(self, platform: str, profile: str = "default") -> TokenSet | None:
        path = self._file(token_store_platform(platform), profile)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        try:
            return TokenSet(
                platform=str(data.get("platform") or token_store_platform(platform)),
                profile=str(data.get("profile") or profile),
                access_token=str(data.get("access_token") or ""),
                refresh_token=str(data.get("refresh_token") or ""),
                token_type=str(data.get("token_type") or "Bearer"),
                expires_at=(float(data["expires_at"]) if data.get("expires_at") is not None else None),
                scopes=list(data.get("scopes") or []),
                extra=dict(data.get("extra") or {}),
                obtained_at=float(data.get("obtained_at") or 0.0),
            )
        except (TypeError, ValueError):
            return None

    def save(self, tokens: TokenSet) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        path = self._file(tokens.platform, tokens.profile)
        if tokens.obtained_at == 0.0:
            tokens.obtained_at = float(self._clock())
        payload = json.dumps(asdict(tokens), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(self.dir))
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, path)
            os.chmod(path, 0o600)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        return path

    def delete(self, platform: str, profile: str = "default") -> bool:
        path = self._file(token_store_platform(platform), profile)
        if path.exists():
            path.unlink()
            return True
        return False

    # -- helpers -----------------------------------------------------------
    def get_valid(self, platform: str, profile: str = "default") -> TokenSet:
        tokens = self.load(platform, profile)
        if tokens is None or not tokens.access_token:
            raise AuthError(
                f"no stored token for {token_store_platform(platform)} profile {profile!r}",
                remediation=f"Run `flow-upload auth {platform} --profile {profile}`.",
            )
        return tokens

    def status(self, profiles: dict[str, list[str]] | None = None, now: float | None = None) -> list[dict[str, Any]]:
        """Status rows for every configured platform/profile; never contains token values."""
        now = self._clock() if now is None else now
        rows: list[dict[str, Any]] = []
        wanted: dict[str, list[str]] = {}
        for sp in STORE_PLATFORMS:
            names = list((profiles or {}).get(sp) or ["default"])
            wanted[sp] = names
        for sp, names in wanted.items():
            for profile in names:
                tokens = self.load(sp, profile)
                if tokens is None:
                    rows.append({"platform": sp, "profile": profile, "configured": False, "expired": False, "has_refresh_token": False})
                else:
                    rows.append(tokens.status_dict(now))
        # include any extra token files on disk not in the requested list
        if self.dir.is_dir():
            for f in sorted(self.dir.glob("*__*.json")):
                stem = f.stem
                sp, _, profile = stem.partition("__")
                if sp not in wanted or profile in wanted[sp]:
                    continue
                tokens = self.load(sp, profile)
                if tokens is not None:
                    rows.append(tokens.status_dict(now))
        return rows
