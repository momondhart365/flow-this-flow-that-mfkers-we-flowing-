"""Thumbnails: grab a JPEG frame with ffmpeg and build per-platform variants."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .errors import MediaError
from .media import probe

DEFAULT_AT = 2.0
DEFAULT_FRACTION = 0.10


@dataclass
class ThumbnailSet:
    source_video: str
    at_seconds: float
    youtube: str                  # 1280x720 JPEG (YouTube custom thumbnail)
    vertical: str                 # 1080x1920 JPEG (IG/TikTok cover, FB)
    custom: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def default_at(duration: float, at: float | None = None) -> float:
    if at is not None:
        return max(0.0, float(at))
    return max(0.0, min(DEFAULT_AT, duration * DEFAULT_FRACTION)) if duration > 0 else 0.0


def extract_frame(video: str | Path, dest: str | Path, at_seconds: float) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise MediaError("ffmpeg not found on PATH")
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{max(0.0, at_seconds):.3f}", "-i", str(video),
        "-frames:v", "1", "-q:v", "2", str(dest),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0 or not dest.is_file() or dest.stat().st_size == 0:
        raise MediaError(f"thumbnail frame grab failed ({proc.returncode}): {proc.stderr[-600:]}")
    return dest


def _scale(src: Path, dest: Path, width: int, height: int) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise MediaError("ffmpeg not found on PATH")
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},format=yuvj420p"
    )
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(src), "-vf", vf, "-frames:v", "1", "-q:v", "2", str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0 or not dest.is_file():
        raise MediaError(f"thumbnail resize failed ({proc.returncode}): {proc.stderr[-600:]}")


def make_thumbnails(
    video: str | Path,
    out_dir: str | Path,
    *,
    at: float | None = None,
    custom: str | Path | None = None,
) -> ThumbnailSet:
    """Grab a frame at `at` (default min(2 s, 10 % of duration)) and build variants.

    `custom` (an existing JPEG/PNG image) replaces the grabbed frame for all variants.
    """
    video = Path(video)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    pr = probe(video)
    when = default_at(pr.duration, at)

    yt = out_dir / "thumb_youtube_1280x720.jpg"
    vert = out_dir / "thumb_vertical_1080x1920.jpg"
    if custom is not None:
        cpath = Path(custom)
        if not cpath.is_file():
            raise MediaError(f"custom thumbnail not found: {cpath}")
        base = out_dir / "thumb_custom_base.jpg"
        if cpath.suffix.lower() in (".jpg", ".jpeg"):
            shutil.copyfile(cpath, base)
        else:
            extract_frame(cpath, base, 0.0)
        _scale(base, yt, 1280, 720)
        _scale(base, vert, 1080, 1920)
        return ThumbnailSet(source_video=str(video.resolve()), at_seconds=when, youtube=str(yt.resolve()), vertical=str(vert.resolve()), custom=True)

    frame = out_dir / "frame.jpg"
    extract_frame(video, frame, when)
    _scale(frame, yt, 1280, 720)
    _scale(frame, vert, 1080, 1920)
    return ThumbnailSet(source_video=str(video.resolve()), at_seconds=when, youtube=str(yt.resolve()), vertical=str(vert.resolve()), custom=False)
