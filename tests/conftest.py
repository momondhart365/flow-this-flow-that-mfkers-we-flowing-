import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from flow_story.config import Config  # noqa: E402
from flow_story.planner import plan_scenes  # noqa: E402

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


@pytest.fixture()
def requires_ffmpeg():
    if not HAS_FFMPEG:
        pytest.skip("ffmpeg/ffprobe not installed")

SAMPLE_STORY = (ROOT / "samples" / "story.txt").read_text(encoding="utf-8")


@pytest.fixture(scope="session")
def sample_story() -> str:
    return SAMPLE_STORY


@pytest.fixture()
def scenes_300(sample_story) -> dict:
    return plan_scenes(sample_story, target_seconds=300, scene_seconds=8)


@pytest.fixture()
def cfg() -> Config:
    return Config().validate()
