"""`flow-upload doctor`: environment + configuration + token status (never prints secrets)."""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping

from .auth.store import TokenStore, token_store_platform
from .config import UploaderConfig, credentials_configured
from .limits import LIMITS, PLATFORMS, QUOTAS

PLATFORM_LABEL = {"youtube": "YouTube", "facebook": "Facebook", "instagram": "Instagram", "tiktok": "TikTok"}
STORE_TO_PLATFORMS = {"youtube": ["youtube"], "meta": ["facebook", "instagram"], "tiktok": ["tiktok"]}


def _tool_version(cmd: list[str]) -> str | None:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except Exception:  # noqa: BLE001
        return None
    if proc.returncode != 0:
        return None
    out = proc.stdout or proc.stderr
    return out.splitlines()[0].strip() if out else "unknown"


def collect_doctor(cfg: UploaderConfig, store: TokenStore, *, env: Mapping[str, str] | None = None, now: float | None = None) -> tuple[int, dict[str, Any], list[str]]:
    lines: list[str] = []
    ok = True
    py_ok = sys.version_info >= (3, 11)
    lines.append(f"python: {platform.python_version()} ({sys.executable}) {'OK' if py_ok else 'TOO OLD (need >=3.11)'}")
    ok &= py_ok

    for tool in ("ffmpeg", "ffprobe"):
        path = shutil.which(tool)
        if path:
            ver = _tool_version([path, "-version"]) or "unknown"
            lines.append(f"{tool}: {ver} [{path}] OK")
        else:
            lines.append(f"{tool}: MISSING — install ffmpeg (apt-get install ffmpeg)")
            ok = False

    rows = store.status({sp: cfg.profile_names(sp if sp != "meta" else "facebook") for sp in STORE_TO_PLATFORMS}, now=now)
    by_key = {(r["platform"], r["profile"]): r for r in rows}
    platforms_out: list[dict[str, Any]] = []
    lines.append("")
    lines.append("platforms (profiles / credentials / tokens):")
    for p in PLATFORMS:
        sp = token_store_platform(p)
        creds = credentials_configured(cfg, p)
        for profile in cfg.profile_names(p):
            st = by_key.get((sp, profile), {"configured": False})
            configured = bool(st.get("configured"))
            state = "configured" if configured else "not configured"
            if configured and st.get("expired"):
                state = "configured (expired)"
            lines.append(
                f"  {PLATFORM_LABEL[p]} [{profile}]: {state}; credentials {'set' if creds else 'not set'}; "
                f"daily cap {LIMITS[p].daily_cap}"
            )
            platforms_out.append(
                {
                    "platform": p,
                    "label": PLATFORM_LABEL[p],
                    "profile": profile,
                    "credentials_configured": creds,
                    "token_configured": configured,
                    "token_expired": bool(st.get("expired")) if configured else False,
                    "token_expires_at": st.get("expires_at") if configured else None,
                    "has_refresh_token": bool(st.get("has_refresh_token")) if configured else False,
                    "scopes": st.get("scopes") if configured else [],
                    "state": state,
                    "daily_cap": LIMITS[p].daily_cap,
                }
            )
    lines.append("")
    lines.append("notes:")
    lines.append("  - TikTok: unaudited apps can only post SELF_ONLY (private) to <=5 users/24 h; public posts need the Content Posting API audit.")
    lines.append("  - YouTube: a Google Cloud OAuth consent screen in 'Testing' expires refresh tokens after ~7 days; re-run `flow-upload auth youtube`.")
    lines.append("  - Tokens directory: " + str(store.dir))
    if store.dir.is_dir():
        try:
            mode = oct(store.dir.stat().st_mode & 0o777)
            lines.append(f"  - Tokens directory mode: {mode}")
        except OSError:
            pass
    data = {
        "ok": bool(ok),
        "python": platform.python_version(),
        "ffmpeg": _tool_version(["ffmpeg", "-version"]) if shutil.which("ffmpeg") else None,
        "ffprobe": _tool_version(["ffprobe", "-version"]) if shutil.which("ffprobe") else None,
        "tokens_dir": str(store.dir),
        "platforms": platforms_out,
        "quota_sources": {p: {"source": QUOTAS[p].source, "as_of": QUOTAS[p].as_of} for p in PLATFORMS},
    }
    return (0 if ok else 1), data, lines
