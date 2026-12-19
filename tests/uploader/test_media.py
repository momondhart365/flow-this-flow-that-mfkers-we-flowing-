import json
from pathlib import Path

import pytest

from flow_upload.errors import MediaError, ValidationError
from flow_upload.media import SAFETY_MARGIN, _group_chunks, is_compliant, plan_cuts, prepare, probe, scene_boundaries

from .conftest import make_video


def test_probe_reads_streams_and_format(sample_video):
    p = probe(sample_video)
    assert (p.width, p.height) == (1280, 720)
    assert 11.5 <= p.duration <= 12.5
    assert p.video_codec == "h264" and p.audio_codec == "aac"
    assert p.has_audio is True
    assert p.audio_sample_rate == 48000
    assert p.format_name.startswith("mp4") or "mp4" in p.format_name
    assert p.size_bytes > 1000
    assert 1.7 < p.aspect_ratio < 1.8  # 1280/720


def test_probe_rejects_missing_and_non_video(tmp_path):
    with pytest.raises(MediaError):
        probe(tmp_path / "nope.mp4")
    junk = tmp_path / "junk.mp4"
    junk.write_text("not a video")
    with pytest.raises(MediaError):
        probe(junk)


def test_plan_cuts_equal_chunks_without_boundaries():
    cuts = plan_cuts(200.0, 90.0)
    assert cuts[0] == 0.0 and cuts[-1] == 200.0
    assert all(b - a <= 90.0 + 1e-6 for a, b in zip(cuts, cuts[1:]))
    assert len(cuts) == 4  # 0, 90, 180, 200


def test_plan_cuts_prefers_scene_boundaries():
    bounds = [16.0, 32.0, 48.0, 64.0, 80.0]
    cuts = plan_cuts(96.0, 90.0, bounds)
    assert cuts == [0.0, 16.0, 32.0, 48.0, 64.0, 80.0, 96.0]


def test_plan_cuts_falls_back_when_boundary_gap_too_large():
    cuts = plan_cuts(200.0, 90.0, [150.0])
    assert all(b - a <= 90.0 + 1e-6 for a, b in zip(cuts, cuts[1:]))
    assert 150.0 in cuts


def test_plan_cuts_merges_tiny_tail():
    cuts = plan_cuts(95.0, 90.0)
    assert all(b - a >= 1.0 for a, b in zip(cuts, cuts[1:]))
    assert all(b - a <= 90.0 + 1e-6 for a, b in zip(cuts, cuts[1:]))


def test_scene_boundaries_from_scenes_json_and_manifest(tmp_path, sample_video):
    work = tmp_path / "work"
    work.mkdir()
    video = tmp_path / "final.mp4"
    video.write_bytes(b"x")
    (work / "scenes.json").write_text(json.dumps({"scenes": [{"target_seconds": 4}, {"target_seconds": 4}, {"target_seconds": 4}]}))
    assert scene_boundaries(video, 12.0) == [4.0, 8.0]
    (work / "manifest.json").write_text(json.dumps({"clips": [{"duration": 3.0}, {"duration": 4.5}, {"duration": 4.5}]}))
    assert scene_boundaries(video, 12.0) == [3.0, 7.5]


# --- prepare on a 96 s horizontal clip (AC4 logic, small rendition for speed) ----


def test_prepare_splits_horizontal_clip_per_platform_on_scene_boundaries(long_horizontal, small_cfg, tmp_path):
    video = tmp_path / "story.mp4"
    video.write_bytes(long_horizontal.read_bytes())
    (tmp_path / "scenes.json").write_text(json.dumps({"scenes": [{"target_seconds": 16} for _ in range(6)]}))
    out = tmp_path / "prep"
    manifest = prepare(video, out, ["youtube", "facebook", "instagram", "tiktok"], small_cfg, vertical="crop", force=True)

    assert manifest["rendition"]["mode"] == "vertical-crop"
    assert (manifest["rendition"]["width"], manifest["rendition"]["height"]) == (540, 960)
    assert manifest["boundaries"] == [16.0, 32.0, 48.0, 64.0, 80.0]

    fb = manifest["platforms"]["facebook"]
    durs = [p["duration"] for p in fb["parts"]]
    assert len(durs) == 2 and abs(durs[0] - 80.0) < 0.2 and abs(durs[1] - 16.0) < 0.2  # cut on scene boundaries, both <= 90
    assert all(p["duration"] <= 90.0 for p in fb["parts"])
    yt = manifest["platforms"]["youtube"]
    assert len(yt["parts"]) == 1 and yt["parts"][0]["duration"] <= 180.0
    ig = manifest["platforms"]["instagram"]
    assert len(ig["parts"]) == 1 and ig["parts"][0]["duration"] <= 900.0
    tt = manifest["platforms"]["tiktok"]
    assert len(tt["parts"]) == 1 and tt["parts"][0]["duration"] <= 600.0
    for p in ("youtube", "facebook", "instagram", "tiktok"):
        assert manifest["platforms"][p]["validation"] == []
        for part in manifest["platforms"][p]["parts"]:
            pr = probe(part["path"])
            assert (pr.width, pr.height) == (540, 960)
            assert pr.video_codec == "h264" and pr.audio_codec == "aac"


def test_prepare_equal_split_without_scene_boundaries(long_horizontal, small_cfg, tmp_path):
    out = tmp_path / "prep"
    manifest = prepare(long_horizontal, out, ["facebook"], small_cfg, force=True)
    fb = manifest["platforms"]["facebook"]
    assert len(fb["parts"]) == 2
    durs = [p["duration"] for p in fb["parts"]]
    assert all(d <= 90.0 + 0.05 for d in durs)
    assert abs(sum(durs) - 96.0) < 0.3


def test_prepare_passthrough_is_a_stream_copy_for_compliant_vertical_clip(tmp_path, small_cfg):
    clip = make_video(tmp_path / "vertical.mp4", width=1080, height=1920, seconds=8.0, fps=30)
    src = probe(clip)
    assert is_compliant("youtube", src) and is_compliant("facebook", src) and is_compliant("instagram", src) and is_compliant("tiktok", src)
    manifest = prepare(clip, tmp_path / "prep", ["youtube", "facebook", "instagram", "tiktok"], small_cfg, force=True)
    for p in ("youtube", "facebook", "instagram", "tiktok"):
        d = manifest["platforms"][p]
        assert d["passthrough"] is True, p
        assert len(d["parts"]) == 1
        out = probe(d["parts"][0]["path"])
        assert (out.width, out.height) == (1080, 1920)
        assert out.bitrate == src.bitrate, f"{p}: stream copy must preserve bit_rate (no re-encode)"
        assert out.video_codec == src.video_codec and 7.5 <= out.duration <= 8.5
    assert manifest["rendition"]["mode"] == "passthrough"


def test_prepare_pad_blur_rendition(tmp_path, small_cfg):
    src = make_video(tmp_path / "horiz.mp4", width=1280, height=720, seconds=4.0)
    manifest = prepare(src, tmp_path / "prep", ["tiktok"], small_cfg, vertical="pad-blur", force=True)
    assert manifest["rendition"]["mode"] == "vertical-pad-blur"
    pr = probe(manifest["platforms"]["tiktok"]["parts"][0]["path"])
    assert (pr.width, pr.height) == (540, 960)


def test_longform_refuses_facebook_over_90s(long_horizontal, small_cfg, tmp_path):
    with pytest.raises(ValidationError) as excinfo:
        prepare(long_horizontal, tmp_path / "prep", ["facebook"], small_cfg, longform=True, force=True)
    msg = str(excinfo.value)
    assert "facebook" in msg and "90" in msg and "no long-form" in msg


def test_longform_allows_youtube_horizontal_as_single_passthrough(long_horizontal, small_cfg, tmp_path):
    manifest = prepare(long_horizontal, tmp_path / "prep", ["youtube"], small_cfg, longform=True, force=True)
    yt = manifest["platforms"]["youtube"]
    assert yt["passthrough"] is True and len(yt["parts"]) == 1
    assert abs(yt["parts"][0]["duration"] - 96.0) < 0.3
    assert yt["validation"] == []


def test_prepare_rejects_unknown_platform(sample_video, small_cfg, tmp_path):
    with pytest.raises(ValidationError):
        prepare(sample_video, tmp_path / "p", ["myspace"], small_cfg)


# --- F1 regression: probed/overshooting durations must never exceed a platform max ----


def test_group_chunks_uses_probed_durations_with_margin():
    # F1: two nominal 90 s chunks probe/concat to ~90.02 s each -> 180.04 s > 180 s YouTube max
    # must NOT be grouped into one 180 s part.
    assert _group_chunks([90.022, 90.022], 180.0) == [[0], [1]]
    # normal case: two 89.81 s chunks fit into a YouTube part (<= 180 - margin)
    assert _group_chunks([89.81, 89.81, 10.3], 180.0) == [[0, 1], [2]]
    # a single chunk over the limit is still returned alone (validation will report it)
    assert _group_chunks([95.0], 90.0) == [[0]]
    assert SAFETY_MARGIN >= 0.05


def test_group_chunks_keeps_facebook_chunks_single():
    durs = [89.81, 89.81, 89.81, 5.4]
    assert _group_chunks(durs, 90.0) == [[0], [1], [2], [3]]


def test_f1_bare_horizontal_over_180s_all_platforms_within_limits(bare_long_horizontal, small_cfg, tmp_path):
    """F1 repro: a bare 185 s 1280x720 horizontal MP4 with NO manifest.json/scenes.json sidecars.

    Equal-chunk splitting used to put 90 + 90 s into a YouTube part whose probed duration was
    180.02 s -> validation rejected the whole prepare. With probed-duration grouping + headroom
    every part must be within its platform limit and prepare must succeed for all platforms.
    """
    assert scene_boundaries(bare_long_horizontal, 185.0) == []
    out = tmp_path / "prep_bare"
    manifest = prepare(bare_long_horizontal, out, ["youtube", "facebook", "instagram", "tiktok"], small_cfg, vertical="crop", force=True)
    limits = {"youtube": 180.0, "facebook": 90.0, "instagram": 900.0, "tiktok": 600.0}
    for platform, max_dur in limits.items():
        d = manifest["platforms"][platform]
        assert d["validation"] == [], d["validation"]
        durs = [p["duration"] for p in d["parts"]]
        assert durs, platform
        assert all(x <= max_dur for x in durs), (platform, durs)
        for part in d["parts"]:
            pr = probe(part["path"])
            assert pr.duration <= max_dur + 1e-6, (platform, part["path"], pr.duration)
    # chunk math: each probed chunk stays under the Facebook max (90 s) after the headroom
    assert all(x <= 90.0 for x in manifest["chunk_durations"])
    assert len(manifest["platforms"]["facebook"]["parts"]) >= 3  # 185 s / <=90 s
    assert len(manifest["platforms"]["youtube"]["parts"]) == 2  # 2 x ~89.8 s groups
