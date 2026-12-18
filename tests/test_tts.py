import io
import wave
from pathlib import Path

import httpx
import pytest

from flow_story.config import Config
from flow_story.errors import TTSError
from flow_story.tts import (
    ElevenLabsEngine,
    PiperEngine,
    TTSEngine,
    default_voices_dir,
    select_engine,
    synthesize_all,
)
from flow_story.utils import probe_duration


def _wav_bytes(seconds: float = 0.5, rate: int = 16000) -> bytes:
    import math
    import struct

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * 440 * i / rate))) for i in range(int(seconds * rate)))
        w.writeframes(frames)
    return buf.getvalue()


# --- AC7: engine selection ------------------------------------------------------


def test_select_engine_uses_piper_when_key_unset():
    engine = select_engine(Config().validate(), env={})
    assert isinstance(engine, PiperEngine)
    assert engine.name == "piper" and engine.voice == "en_US-lessac-medium"


def test_select_engine_uses_elevenlabs_when_key_set():
    engine = select_engine(Config().validate(), env={"ELEVENLABS_API_KEY": "sk-secret", "ELEVENLABS_VOICE_ID": "voice123"})
    assert isinstance(engine, ElevenLabsEngine)
    assert engine.voice_id == "voice123"
    engine.close()


def test_select_engine_ignores_blank_key():
    engine = select_engine(Config().validate(), env={"ELEVENLABS_API_KEY": "   "})
    assert isinstance(engine, PiperEngine)


def test_default_voices_dir_honours_env(monkeypatch, tmp_path):
    monkeypatch.setenv("FLOW_STORY_VOICES_DIR", str(tmp_path / "v"))
    assert default_voices_dir() == tmp_path / "v"


# --- AC7: ElevenLabs adapter exercised with mocked HTTP ------------------------


def test_elevenlabs_adapter_request_and_wav_conversion(tmp_path):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("xi-api-key")
        seen["body"] = request.read().decode()
        return httpx.Response(200, content=_wav_bytes(0.6), headers={"content-type": "audio/mpeg"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    engine = ElevenLabsEngine("sk-test-key", "voice-abc", client=client)
    out = tmp_path / "speech.wav"
    engine.synth("Hello from the mocked ElevenLabs endpoint.", out)

    assert "api.elevenlabs.io/v1/text-to-speech/voice-abc" in seen["url"]
    assert "output_format=mp3_44100_128" in seen["url"]
    assert seen["key"] == "sk-test-key"
    assert "Hello from the mocked ElevenLabs endpoint." in seen["body"]
    import json as _json
    body = _json.loads(seen["body"])
    assert body["model_id"] == "eleven_multilingual_v2"
    assert body["text"].startswith("Hello from the mocked ElevenLabs endpoint.")
    assert out.is_file() and out.stat().st_size > 100
    assert abs(probe_duration(out) - 0.6) < 0.15


def test_elevenlabs_adapter_raises_on_http_error(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": {"message": "invalid api key"}})

    engine = ElevenLabsEngine("sk-bad", "v", client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(TTSError, match="HTTP 401"):
        engine.synth("text", tmp_path / "x.wav")


def test_elevenlabs_adapter_rejects_empty_key():
    with pytest.raises(TTSError):
        ElevenLabsEngine("")


def test_synthesize_all_uses_elevenlabs_when_selected(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_wav_bytes(0.4))

    engine = ElevenLabsEngine("sk-test", "v", client=httpx.Client(transport=httpx.MockTransport(handler)))
    scenes = [{"id": "scene_001", "text": "One."}, {"id": "scene_002", "text": "Two."}]
    segs = synthesize_all(scenes, engine, work_dir=tmp_path / "w", cache_dir=tmp_path / "c")
    assert [s.engine for s in segs] == ["elevenlabs", "elevenlabs"]
    assert all(Path(s.path).is_file() and s.duration > 0.2 for s in segs)
    assert [s.scene_id for s in segs] == ["scene_001", "scene_002"]


# --- cache ----------------------------------------------------------------------


class CountingEngine(TTSEngine):
    name = "counting"

    def __init__(self, tmp_src: Path):
        self.calls: list[str] = []
        self.src = tmp_src

    @property
    def voice_key(self) -> str:
        return "counting:v1"

    def synth(self, text: str, out_wav: Path) -> None:
        self.calls.append(text)
        out_wav.write_bytes(self.src.read_bytes())


def test_synthesize_all_caches_by_text_hash(tmp_path):
    src = tmp_path / "src.wav"
    src.write_bytes(_wav_bytes(0.3))
    engine = CountingEngine(src)
    scenes = [{"id": "scene_001", "text": "Alpha beta."}, {"id": "scene_002", "text": "Gamma delta."}]
    first = synthesize_all(scenes, engine, work_dir=tmp_path / "w", cache_dir=tmp_path / "cache")
    assert len(engine.calls) == 2
    assert not any(s.cached for s in first)
    second = synthesize_all(scenes, engine, work_dir=tmp_path / "w", cache_dir=tmp_path / "cache")
    assert len(engine.calls) == 2  # no new synthesis
    assert all(s.cached for s in second)
    assert [s.path for s in first] == [s.path for s in second]
    assert abs(first[0].duration - 0.3) < 0.1


# --- real Piper (offline fallback) ---------------------------------------------


def test_piper_voice_key_includes_voice_and_length_scale(tmp_path):
    e = PiperEngine("en_US-lessac-medium", tmp_path, length_scale=1.1)
    assert e.voice_key == "piper:en_US-lessac-medium:1.1"
    assert e.is_installed() is False


def test_piper_synth_real_offline(tmp_path):
    # Use the normal voice cache (FLOW_STORY_VOICES_DIR or ~/.cache/flow-story/voices) —
    # never a gitignored repo directory — so a pristine extraction of the repo runs the
    # same tests. If the voice is not cached yet it is downloaded once; if that is not
    # possible (offline) the test skips cleanly instead of failing.
    engine = PiperEngine("en_US-lessac-medium", default_voices_dir())
    if not engine.is_installed():
        try:
            engine.ensure_voice()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Piper voice not cached and download failed: {exc}")
    out = tmp_path / "hello.wav"
    engine.synth("The lantern woke with a golden sigh.", out)
    assert out.is_file() and out.stat().st_size > 5000
    assert 1.0 < probe_duration(out) < 6.0
