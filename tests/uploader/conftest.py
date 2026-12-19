"""Fixtures for the flow_upload test-suite (all offline; ffmpeg for media tests)."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from flow_upload.auth.store import TokenSet, TokenStore  # noqa: E402
from flow_upload.config import UploaderConfig, config_from_dict  # noqa: E402

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


@pytest.fixture()
def requires_ffmpeg():
    if not HAS_FFMPEG:
        pytest.skip("ffmpeg/ffprobe not installed")


def make_video(path: Path, *, width: int = 1280, height: int = 720, seconds: float = 12.0, fps: int = 24, audio: bool = True, label: str = "testsrc2") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"{label}=size={width}x{height}:rate={fps}:duration={seconds}",
    ]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=330:sample_rate=48000:duration={seconds}", "-c:a", "aac", "-b:a", "128k", "-shortest"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path)]
    subprocess.run(cmd, check=True)
    return path


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory) -> Path:
    if not HAS_FFMPEG:
        pytest.skip("ffmpeg/ffprobe not installed")
    p = tmp_path_factory.mktemp("media") / "sample.mp4"
    return make_video(p, width=1280, height=720, seconds=12.0)


@pytest.fixture(scope="session")
def long_horizontal(tmp_path_factory) -> Path:
    """96 s 1280x720 horizontal clip (used for split tests; cheap to build at 320x180? no — 1280x720 as AC4 says)."""
    if not HAS_FFMPEG:
        pytest.skip("ffmpeg/ffprobe not installed")
    p = tmp_path_factory.mktemp("media") / "long.mp4"
    return make_video(p, width=1280, height=720, seconds=96.0, fps=24, audio=True, label="testsrc2")


@pytest.fixture(scope="session")
def bare_long_horizontal(tmp_path_factory) -> Path:
    """Bare 185 s 1280x720 horizontal MP4 with NO sidecars (manifest/scenes) — the F1 repro shape."""
    if not HAS_FFMPEG:
        pytest.skip("ffmpeg/ffprobe not installed")
    p = tmp_path_factory.mktemp("media") / "bare185.mp4"
    return make_video(p, width=1280, height=720, seconds=185.0, fps=24, audio=True, label="testsrc2")


@pytest.fixture()
def cfg(tmp_path) -> UploaderConfig:
    c = UploaderConfig(tokens_dir=str(tmp_path / "tokens"), state_db=str(tmp_path / "state" / "queue.sqlite"))
    c.validate()
    return c


@pytest.fixture()
def small_cfg(tmp_path) -> UploaderConfig:
    """Same config but a smaller vertical rendition (540x960, still platform-valid) so split tests encode fast."""
    c = config_from_dict(
        {
            "tokens_dir": str(tmp_path / "tokens"),
            "state_db": str(tmp_path / "state" / "queue.sqlite"),
            "shortform": {"width": 540, "height": 960, "fps": 24},
        }
    )
    return c


@pytest.fixture()
def store(cfg) -> TokenStore:
    return TokenStore(cfg.tokens_path())


def make_token(platform: str = "youtube", profile: str = "default", **kw) -> TokenSet:
    defaults = dict(access_token="ACCESS-TOKEN-SENTINEL", refresh_token="REFRESH-TOKEN-SENTINEL", expires_at=None, scopes=[])
    defaults.update(kw)
    return TokenSet(platform=platform, profile=profile, **defaults)
