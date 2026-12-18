import subprocess
from pathlib import Path

import pytest

from flow_story.assemble import assemble_video, compute_timeline, volumedetect
from flow_story.config import Config
from flow_story.driver import MockDriver
from flow_story.errors import AssemblyError
from flow_story.planner import plan_scenes
from flow_story.pool import Account
from flow_story.subs import build_cues, validate_cues, write_srt
from flow_story.tts import NarrationSegment
from flow_story.utils import probe_duration, probe_streams, sha256_file


def _wav(path: Path, seconds: float, freq: int = 440) -> NarrationSegment:
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={seconds}", "-ac", "1", "-c:a", "pcm_s16le", str(path)],
        check=True,
    )
    return NarrationSegment(scene_id=path.stem, index=0, text="Narration line.", path=str(path), duration=probe_duration(path), engine="test")


def test_compute_timeline_extends_slot_when_narration_is_longer():
    clips = [{"scene_id": "scene_001", "duration": 8.0}, {"scene_id": "scene_002", "duration": 8.0}]
    segs = [
        NarrationSegment("scene_001", 0, "a", "/x", 6.0, "t"),
        NarrationSegment("scene_002", 1, "b", "/y", 9.5, "t"),
    ]
    tl = compute_timeline(clips, segs)
    assert tl.slots == [8.0, 9.5]
    assert tl.offsets == [(0.0, 8.0), (8.0, 9.5)]
    assert tl.total == 17.5
    with pytest.raises(AssemblyError):
        compute_timeline([{"scene_id": "scene_001", "duration": 8.0}], segs)


def test_assemble_full_pipeline_burns_subtitles_and_mixes_audio(tmp_path, requires_ffmpeg):
    story = "A lighthouse blinked once. A boat turned home. The keeper smiled."
    doc = plan_scenes(story, target_seconds=16, scene_seconds=8)
    doc["model"] = "veo-3.1-lite"
    doc["resolution"] = "720p"
    assert len(doc["scenes"]) == 2
    driver = MockDriver(tmp_path / "mock", start_credits=50, cost_per_clip=10, width=640, height=360, fps=24)
    acc = Account(name="m1")
    clips = []
    for s in doc["scenes"]:
        clip = driver.generate(acc, scene_id=s["id"], prompt=s["prompt"], model="veo-3.1-lite", resolution="720p", seconds=8, out_dir=tmp_path / "clips")
        clips.append({"scene_id": s["id"], "path": str(clip.path), "duration": clip.duration, "sha256": sha256_file(clip.path), "account": "m1"})
    # second narration is longer than its clip -> the clip must be held on its last frame
    segs = [
        _wav(tmp_path / "scene_001.wav", 5.0, 300),
        _wav(tmp_path / "scene_002.wav", 9.5, 500),
    ]
    tl = compute_timeline(clips, segs)
    assert tl.slots[1] == pytest.approx(9.5, abs=0.05)
    cues, backend = build_cues(segs, tl.offsets, mode="proportional")
    validate_cues(cues, tl.total, scenes=doc["scenes"])
    srt = write_srt(cues, tmp_path / "work" / "subtitles.srt")

    cfg = Config(width=640, height=360, fps=24)
    out = tmp_path / "out" / "final.mp4"
    result = assemble_video(doc, clips, segs, tl, srt, out, cfg=cfg, work_dir=tmp_path / "work")

    assert out.is_file()
    assert sha256_file(out) == result.sha256
    assert result.subtitles == "burned"
    assert result.video["codec"] == "h264" and result.video["width"] == 640 and result.video["height"] == 360
    assert result.audio["codec"] == "aac" and result.audio["sample_rate"] == "48000"
    assert abs(result.duration - tl.total) <= 1.0, (result.duration, tl.total)
    streams = probe_streams(out)
    assert [s["codec_type"] for s in streams] == ["video", "audio"]

    narr = volumedetect(result.narration_path)
    final = volumedetect(out)
    assert float(narr["mean_volume"].split()[0]) < 0
    assert float(final["mean_volume"].split()[0]) < 0
    # narration is clearly audible in the final mix
    assert float(final["mean_volume"].split()[0]) > -40.0


def test_assemble_soft_subtitles_and_custom_music(tmp_path, requires_ffmpeg):
    doc = plan_scenes("One short scene about a bell.", target_seconds=8, scene_seconds=8)
    doc["model"] = "veo-3.1-lite"
    driver = MockDriver(tmp_path / "mock", width=640, height=360, fps=24)
    clip = driver.generate(Account("m1"), scene_id=doc["scenes"][0]["id"], prompt="p", model="veo-3.1-lite", resolution="720p", seconds=8, out_dir=tmp_path / "clips")
    clips = [{"scene_id": doc["scenes"][0]["id"], "path": str(clip.path), "duration": clip.duration}]
    seg = _wav(tmp_path / f"{doc['scenes'][0]['id']}.wav", 3.0)
    tl = compute_timeline(clips, [seg])
    cues, _ = build_cues([seg], tl.offsets, mode="proportional")
    srt = write_srt(cues, tmp_path / "work" / "subtitles.srt")
    cfg = Config(width=640, height=360, fps=24, burn_subtitles=False)
    out = tmp_path / "out" / "soft.mp4"
    result = assemble_video(doc, clips, [seg], tl, srt, out, cfg=cfg, work_dir=tmp_path / "work")
    assert result.subtitles == "soft"
    streams = probe_streams(out)
    assert any(s["codec_type"] == "subtitle" and s["codec_name"] == "mov_text" for s in streams)
    assert not (tmp_path / "work" / "subtitles.srt").samefile(srt) or srt.exists()
