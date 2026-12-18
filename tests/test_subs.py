import pytest

from flow_story import subs
from flow_story.errors import SchemaError
from flow_story.planner import plan_scenes
from flow_story.subs import (
    Cue,
    build_cues,
    proportional_cues,
    split_cue_text,
    to_srt,
    to_vtt,
    validate_cues,
    write_srt,
    write_vtt,
)
from flow_story.tts import NarrationSegment


def _segments(scenes_doc, duration_per_scene=7.5):
    return [
        NarrationSegment(scene_id=s["id"], index=i, text=s["text"], path=f"/tmp/{s['id']}.wav", duration=duration_per_scene, engine="test")
        for i, s in enumerate(scenes_doc["scenes"])
    ]


def _offsets(segments, clip_seconds=8.0):
    out = []
    t = 0.0
    for seg in segments:
        slot = max(clip_seconds, seg.duration)
        out.append((t, slot))
        t += slot
    return out, t


def test_ac5_at_least_one_cue_per_scene_monotonic_and_within_audio(scenes_300):
    segments = _segments(scenes_300)
    offsets, total = _offsets(segments)
    cues = proportional_cues(segments, offsets)
    validate_cues(cues, total, scenes=scenes_300["scenes"])
    assert len(cues) >= len(scenes_300["scenes"])
    per_scene = {}
    for c in cues:
        per_scene[c.scene_id] = per_scene.get(c.scene_id, 0) + 1
    assert set(per_scene) == {s["id"] for s in scenes_300["scenes"]}
    assert all(v >= 1 for v in per_scene.values())
    for a, b in zip(cues, cues[1:]):
        assert a.end <= b.start + 1e-9
        assert b.start >= a.start
    assert cues[0].start == 0.0
    assert cues[-1].end <= total + 1e-6
    assert [c.index for c in cues] == list(range(1, len(cues) + 1))


def test_ac5_cues_stay_inside_their_own_scene_window(scenes_300):
    segments = _segments(scenes_300)
    offsets, total = _offsets(segments)
    cues = proportional_cues(segments, offsets)
    by_scene = {seg.scene_id: off for seg, off in zip(segments, offsets)}
    for c in cues:
        start, slot = by_scene[c.scene_id]
        assert start - 1e-6 <= c.start < c.end <= start + slot + 1e-6


def test_short_narration_than_clip_window_is_placed_at_scene_start():
    seg = NarrationSegment(scene_id="scene_001", index=0, text="Short line.", path="/tmp/x.wav", duration=2.0, engine="test")
    cues = proportional_cues([seg], [(0.0, 8.0)])
    assert len(cues) == 1
    assert cues[0].start == 0.0 and abs(cues[0].end - 2.0) < 1e-6


def test_long_narration_longer_than_slot_uses_narration_duration():
    seg = NarrationSegment(scene_id="scene_001", index=0, text="One. Two. Three.", path="/tmp/x.wav", duration=9.5, engine="test")
    cues = proportional_cues([seg], [(0.0, 9.5)])
    assert abs(cues[-1].end - 9.5) < 1e-6


def test_split_cue_text_respects_max_chars_and_keeps_text():
    text = (
        "This is a deliberately long sentence that keeps going with commas, clauses, and more clauses, "
        "until it is definitely longer than eighty four characters by a comfortable margin. Second sentence here."
    )
    parts = split_cue_text(text, max_chars=84)
    assert len(parts) >= 2
    assert all(len(p) <= 84 for p in parts)
    assert " ".join(parts) == " ".join(text.split())


def test_srt_and_vtt_format():
    cues = [Cue(index=1, start=0.0, end=2.5, text="Hello there.", scene_id="s1"), Cue(index=2, start=2.5, end=61.0, text="Next line.", scene_id="s1")]
    srt = to_srt(cues)
    assert "1\n00:00:00,000 --> 00:00:02,500\nHello there.\n" in srt
    assert "2\n00:00:02,500 --> 00:01:01,000\nNext line.\n" in srt
    vtt = to_vtt(cues)
    assert vtt.startswith("WEBVTT")
    assert "00:00:02.500 --> 00:01:01.000" in vtt


def test_write_srt_vtt(tmp_path):
    cues = [Cue(index=1, start=0.0, end=1.0, text="Hi.", scene_id="s1")]
    srt = write_srt(cues, tmp_path / "a.srt")
    vtt = write_vtt(cues, tmp_path / "a.vtt")
    assert "Hi." in srt.read_text() and "WEBVTT" in vtt.read_text()


# --- validation -----------------------------------------------------------------


def test_validate_cues_rejects_overlap_and_out_of_range():
    good = [Cue(index=1, start=0.0, end=2.0, text="a", scene_id="s1"), Cue(index=2, start=2.0, end=4.0, text="b", scene_id="s1")]
    validate_cues(good, 4.0)
    with pytest.raises(SchemaError, match="overlaps"):
        validate_cues([good[0], Cue(index=2, start=1.0, end=3.0, text="x", scene_id="s1")], 4.0)
    with pytest.raises(SchemaError, match="beyond"):
        validate_cues([Cue(index=1, start=0.0, end=9.0, text="a", scene_id="s1")], 4.0)
    with pytest.raises(SchemaError, match="non-positive"):
        validate_cues([Cue(index=1, start=2.0, end=2.0, text="a", scene_id="s1")], 4.0)
    with pytest.raises(SchemaError, match="no subtitle cues"):
        validate_cues([], 4.0)
    with pytest.raises(SchemaError, match="without subtitle cues"):
        validate_cues(good, 4.0, scenes=[{"id": "s1"}, {"id": "s2"}])


# --- alignment backend selection ------------------------------------------------


def test_build_cues_whisper_mode_errors_when_whisper_missing(monkeypatch, scenes_300):
    segments = _segments(scenes_300, duration_per_scene=2.0)
    offsets, total = _offsets(segments)
    monkeypatch.setattr(subs, "whisper_available", lambda: False)
    with pytest.raises(SchemaError, match="faster-whisper"):
        build_cues(segments, offsets, mode="whisper")
    cues, backend = build_cues(segments[:3], offsets[:3], mode="auto")
    assert backend == "proportional" and len(cues) >= 3


def test_build_cues_whisper_failure_falls_back_to_proportional(monkeypatch, scenes_300):
    segments = _segments({"scenes": scenes_300["scenes"][:3]}, duration_per_scene=2.0)
    offsets, total = _offsets(segments)

    def broken(*args, **kwargs):
        raise RuntimeError("model download failed")

    monkeypatch.setattr(subs, "whisper_available", lambda: True)
    monkeypatch.setattr(subs, "whisper_cues", broken)
    logs = []
    cues, backend = build_cues(segments, offsets, mode="auto", log=logs.append)
    assert backend == "proportional"
    assert any("whisper alignment failed" in m for m in logs)
    validate_cues(cues, total)


# --- whisper alignment with a fake model (timing from ASR, text from the story) --


class _W:
    def __init__(self, start, end, word):
        self.start, self.end, self.word = start, end, word


class _Seg:
    def __init__(self, words):
        self.words = words


class FakeWhisperModel:
    def transcribe(self, path, word_timestamps=True, vad_filter=False):
        tokens = ["The", "lantern", "keyper", "of", "Renn", "Hollow", "lit", "the", "harbor."]
        step = 0.5
        words = [_W(i * step, (i + 1) * step, t) for i, t in enumerate(tokens)]
        return [_Seg(words)], {"language": "en"}


def test_whisper_cues_use_asr_timing_and_original_story_text(monkeypatch):
    seg = NarrationSegment(
        scene_id="scene_001",
        index=0,
        text="The lantern keeper of Wren Hollow lit the harbor.",
        path="/tmp/fake.wav",
        duration=5.0,
        engine="test",
    )
    cues = subs._whisper_cues_for_scene(FakeWhisperModel(), seg, 10.0, 8.0, 84)
    assert cues, "expected at least one cue"
    text = " ".join(c.text for c in cues)
    assert "Wren Hollow" in text  # original spelling, not the ASR "Renn Hollow"
    assert "keeper" in text
    for c in cues:
        assert 10.0 <= c.start < c.end <= 10.0 + 5.0 + 1e-6
    # monotonic
    for a, b in zip(cues, cues[1:]):
        assert a.end <= b.start + 1e-6


def test_build_cues_whisper_backend_when_available(monkeypatch):
    seg = NarrationSegment(scene_id="scene_001", index=0, text="A lantern lit the harbor.", path="/tmp/x.wav", duration=3.0, engine="test")
    monkeypatch.setattr(subs, "whisper_available", lambda: True)
    monkeypatch.setattr(subs, "_whisper_model", lambda size="tiny": FakeWhisperModel())
    cues, backend = build_cues([seg], [(0.0, 8.0)], mode="whisper")
    assert backend == "whisper"
    assert all(c.scene_id == "scene_001" for c in cues)


# --- F3: sentence endings stay attached; no unreadable micro-cues --------------


def test_merge_short_cues_folds_fragments_into_neighbour():
    cues = [
        Cue(index=1, start=0.0, end=4.0, text="A full cue.", scene_id="s1"),
        Cue(index=2, start=4.0, end=4.1, text="tail.", scene_id="s1"),
        Cue(index=3, start=8.0, end=8.2, text="Short.", scene_id="s1"),
        Cue(index=4, start=8.2, end=10.0, text="Follow-up sentence.", scene_id="s1"),
        Cue(index=5, start=10.0, end=10.5, text="Other scene.", scene_id="s2"),
    ]
    merged = subs._merge_short_cues(cues, min_seconds=0.35)
    assert [(c.start, c.end, c.text, c.scene_id) for c in merged] == [
        (0.0, 4.1, "A full cue. tail.", "s1"),
        (8.0, 10.0, "Short. Follow-up sentence.", "s1"),
        (10.0, 10.5, "Other scene.", "s2"),
    ]


class _TightWhisperModel:
    """Whisper word timings so tight that raw cues would be < MIN_CUE_SECONDS."""

    def __init__(self, tokens, step=0.08):
        self.tokens, self.step = tokens, step

    def transcribe(self, path, word_timestamps=True, vad_filter=False):
        words = [_W(i * self.step, (i + 1) * self.step, t) for i, t in enumerate(self.tokens)]
        return [_Seg(words)], {"language": "en"}


def test_whisper_cues_keep_sentence_ending_with_its_sentence(monkeypatch):
    seg = NarrationSegment(
        scene_id="scene_001",
        index=0,
        text="Sara lit the harbor lantern. Then she waited for dawn.",
        path="/tmp/fake.wav",
        duration=10.0,
        engine="test",
    )
    model = _TightWhisperModel(["Sara", "lit", "the", "harbor", "lantern.", "Then", "she", "waited", "for", "dawn."], step=0.5)
    cues = subs._whisper_cues_for_scene(model, seg, 0.0, 10.0, 84)
    texts = [c.text for c in cues]
    # the closing word/punctuation is never orphaned into its own cue
    assert not any(t.strip() in {"lantern.", "dawn."} for t in texts)
    assert any(t.startswith("Sara lit the harbor lantern.") for t in texts)
    assert " ".join(texts) == seg.text
    for c in cues:
        assert c.end - c.start >= subs.MIN_CUE_SECONDS - 1e-9, c


def test_proportional_cues_have_no_micro_cues(scenes_300):
    segments = _segments(scenes_300, duration_per_scene=1.2)  # very short narration windows
    offsets, total = _offsets(segments)
    cues = proportional_cues(segments, offsets)
    assert all(c.end - c.start >= subs.MIN_CUE_SECONDS - 0.05 for c in cues), [c for c in cues if c.end - c.start < 0.35]
    validate_cues(cues, total)
