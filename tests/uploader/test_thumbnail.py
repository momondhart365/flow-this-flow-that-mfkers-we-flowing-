import subprocess
from pathlib import Path

import pytest

from flow_upload.errors import MediaError
from flow_upload.media import probe
from flow_upload.thumbnail import default_at, make_thumbnails


def test_default_at_is_min_of_2s_and_10_percent():
    assert default_at(300.0) == 2.0
    assert default_at(12.0) == pytest.approx(1.2)
    assert default_at(12.0, 5.0) == 5.0
    assert default_at(0.0) == 0.0


def test_make_thumbnails_variants_and_dims(sample_video, tmp_path):
    thumbs = make_thumbnails(sample_video, tmp_path / "thumbs")
    assert thumbs.at_seconds == pytest.approx(1.2)
    assert thumbs.custom is False
    yt = probe(thumbs.youtube)
    vert = probe(thumbs.vertical)
    assert (yt.width, yt.height) == (1280, 720)
    assert (vert.width, vert.height) == (1080, 1920)
    assert Path(thumbs.youtube).stat().st_size > 1000
    assert Path(thumbs.vertical).stat().st_size > 1000
    d = thumbs.to_dict()
    assert d["youtube"].endswith("thumb_youtube_1280x720.jpg")
    assert d["vertical"].endswith("thumb_vertical_1080x1920.jpg")


def test_custom_thumbnail_image_is_used(sample_video, tmp_path):
    custom = tmp_path / "cover.png"
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:size=640x640:duration=1", "-frames:v", "1", str(custom)],
        check=True,
    )
    thumbs = make_thumbnails(sample_video, tmp_path / "thumbs2", custom=custom)
    assert thumbs.custom is True
    assert (probe(thumbs.youtube).width, probe(thumbs.youtube).height) == (1280, 720)
    assert (probe(thumbs.vertical).width, probe(thumbs.vertical).height) == (1080, 1920)


def test_missing_custom_thumbnail_raises(sample_video, tmp_path):
    with pytest.raises(MediaError, match="custom thumbnail not found"):
        make_thumbnails(sample_video, tmp_path / "t", custom=tmp_path / "nope.jpg")
