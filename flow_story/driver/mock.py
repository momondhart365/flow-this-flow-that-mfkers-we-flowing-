"""MockDriver — offline stand-in for the live Flow UI.

Used by every test and by `--dry-run`: it never opens a browser, never touches
Google Flow and needs no credentials. It still enforces the live rules (live balance
read, cost per clip, exhausted accounts) and produces real H.264/AAC clips with ffmpeg.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

from ..errors import CreditsExhaustedError, FlowStoryError
from ..pool import Account
from .base import FlowDriver, GeneratedClip

# Visual palette per scene so the synthetic clips are easy to tell apart.
_HUES = [10, 45, 90, 140, 190, 240, 290, 330]


def _ffmpeg_bin() -> str:
    for candidate in ("ffmpeg", "/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        found = shutil.which(candidate) or (candidate if Path(candidate).is_file() else None)
        if found:
            return found
    raise FlowStoryError("ffmpeg not found — install ffmpeg first (see README)")


class MockDriver(FlowDriver):
    name = "mock"

    def __init__(
        self,
        work_dir: str | Path,
        *,
        start_credits: float = 50.0,
        cost_per_clip: float = 10.0,
        width: int = 1280,
        height: int = 720,
        fps: int = 24,
        fail_plan: dict[str, list[Exception]] | None = None,
        on_generate: Callable[[str, str], None] | None = None,
    ) -> None:
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.cost_per_clip = float(cost_per_clip)
        self.width = width
        self.height = height
        self.fps = fps
        self._balances: dict[str, float] = {}
        self._start_credits = float(start_credits)
        self.fail_plan = fail_plan or {}
        self.on_generate = on_generate
        self.calls: list[dict[str, Any]] = []

    # -- balances ----------------------------------------------------------
    def _balance(self, account: Account) -> float:
        if account.name not in self._balances:
            self._balances[account.name] = self._start_credits
        return self._balances[account.name]

    def seed_balance(self, account: Account, credits: float) -> None:
        self._balances[account.name] = float(credits)

    def get_credits(self, account: Account) -> float:
        return self._balance(account)

    def login_bootstrap(self, account: Account) -> None:
        # Mock has no browser session; nothing to persist.
        self.calls.append({"op": "login_bootstrap", "account": account.name})

    # -- generation --------------------------------------------------------
    def generate(
        self,
        account: Account,
        *,
        scene_id: str,
        prompt: str,
        model: str,
        resolution: str,
        seconds: int,
        out_dir: Path,
    ) -> GeneratedClip:
        if self.fail_plan.get(scene_id):
            exc = self.fail_plan[scene_id].pop(0)
            self.calls.append({"op": "generate", "account": account.name, "scene_id": scene_id, "error": repr(exc)})
            raise exc
        balance = self._balance(account)
        if balance < self.cost_per_clip:
            raise CreditsExhaustedError(f"mock balance {balance:g} < cost {self.cost_per_clip:g}")
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{scene_id}.mp4"
        idx = self._render_count = getattr(self, "_render_count", 0) + 1
        hue = _HUES[idx % len(_HUES)]
        self._render(out_path, seconds=seconds, hue=hue)
        self._balances[account.name] = balance - self.cost_per_clip
        duration = _probe_duration(out_path)
        rec = {
            "op": "generate",
            "account": account.name,
            "scene_id": scene_id,
            "model": model,
            "resolution": resolution,
            "seconds": seconds,
            "path": str(out_path),
            "credits_after": self._balances[account.name],
        }
        self.calls.append(rec)
        if self.on_generate:
            self.on_generate(account.name, scene_id)
        return GeneratedClip(
            scene_id=scene_id,
            path=out_path,
            duration=duration,
            credits_after=self._balances[account.name],
            account=account.name,
            handle={"local_path": str(out_path)},
            meta={"mock": True, "prompt": prompt},
        )

    def _render(self, out_path: Path, *, seconds: int, hue: int) -> None:
        ffmpeg = _ffmpeg_bin()
        vf = (
            f"hue=h={hue},drawbox=x=40:y=40:w=iw-80:h=ih-80:color=white@0.25:t=4,"
            f"boxblur=luma_radius=2:luma_power=1"
        )
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"testsrc2=size={self.width}x{self.height}:rate={self.fps}:duration={seconds}",
            "-f", "lavfi", "-i", f"sine=frequency={180 + hue}:duration={seconds}:sample_rate=48000",
            "-vf", vf,
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "96k", "-t", str(seconds), "-movflags", "+faststart",
            str(out_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise FlowStoryError(f"MockDriver ffmpeg failed ({proc.returncode}): {proc.stderr[-800:]}")


def _probe_duration(path: Path) -> float | None:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    proc = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True,
        text=True,
    )
    try:
        return float(proc.stdout.strip())
    except ValueError:
        return None
