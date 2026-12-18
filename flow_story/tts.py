"""Narration (TTS).

- ElevenLabs adapter when ELEVENLABS_API_KEY is set (`ELEVENLABS_VOICE_ID` optional).
- Piper offline adapter otherwise (default): voice model downloaded on demand into a cache
  dir OUTSIDE the repo (or FLOW_STORY_VOICES_DIR) and never committed.
- Synthesised audio is cached by sha256(engine|voice|text).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import httpx

from .config import Config
from .errors import TTSError
from .utils import probe_duration, sha256_text

ELEVENLABS_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
DEFAULT_ELEVENLABS_VOICE = "21m00Tcm4TlvDq8ikWAM"


@dataclass
class NarrationSegment:
    scene_id: str
    index: int
    text: str
    path: str
    duration: float
    engine: str
    cached: bool = False


class TTSEngine(ABC):
    name: str = "base"

    @property
    @abstractmethod
    def voice_key(self) -> str: ...

    @abstractmethod
    def synth(self, text: str, out_wav: Path) -> None:
        """Write 48 kHz mono PCM WAV narration for `text` to `out_wav`."""


def default_voices_dir(env: dict[str, str] | None = None) -> Path:
    env = env if env is not None else os.environ
    if env.get("FLOW_STORY_VOICES_DIR"):
        return Path(env["FLOW_STORY_VOICES_DIR"]).expanduser()
    return Path.home() / ".cache" / "flow-story" / "voices"


class PiperEngine(TTSEngine):
    name = "piper"

    def __init__(self, voice: str = "en_US-lessac-medium", voices_dir: str | Path | None = None, *, length_scale: float | None = None) -> None:
        self.voice = voice
        self.voices_dir = Path(voices_dir) if voices_dir else default_voices_dir()
        self.length_scale = length_scale

    @property
    def voice_key(self) -> str:
        return f"piper:{self.voice}:{self.length_scale or 'default'}"

    @property
    def model_path(self) -> Path:
        return self.voices_dir / f"{self.voice}.onnx"

    def is_installed(self) -> bool:
        return self.model_path.is_file() and (self.voices_dir / f"{self.voice}.onnx.json").is_file()

    def ensure_voice(self) -> Path:
        if self.is_installed():
            return self.model_path
        self.voices_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [sys.executable, "-m", "piper.download_voices", "--download-dir", str(self.voices_dir), self.voice],
            capture_output=True,
            text=True,
            timeout=600,
        )
        if proc.returncode != 0 or not self.is_installed():
            raise TTSError(
                f"could not download Piper voice {self.voice!r} ({proc.returncode}): "
                f"{(proc.stderr or proc.stdout)[-400:]}"
            )
        return self.model_path

    def synth(self, text: str, out_wav: Path) -> None:
        model = self.ensure_voice()
        out_wav = Path(out_wav)
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        args = [sys.executable, "-m", "piper", "-m", str(model), "-f", str(out_wav)]
        if self.length_scale:
            args += ["--length-scale", str(self.length_scale)]
        proc = subprocess.run(args, input=text, capture_output=True, text=True, timeout=600)
        if proc.returncode != 0 or not out_wav.is_file() or out_wav.stat().st_size < 100:
            raise TTSError(f"piper failed ({proc.returncode}): {(proc.stderr or proc.stdout)[-400:]}")


class ElevenLabsEngine(TTSEngine):
    name = "elevenlabs"

    def __init__(
        self,
        api_key: str,
        voice_id: str | None = None,
        *,
        model_id: str = "eleven_multilingual_v2",
        client: httpx.Client | None = None,
        out_format: str = "mp3_44100_128",
    ) -> None:
        if not api_key:
            raise TTSError("ELEVENLABS_API_KEY is empty")
        self.api_key = api_key
        self.voice_id = voice_id or DEFAULT_ELEVENLABS_VOICE
        self.model_id = model_id
        self.out_format = out_format
        self._client = client or httpx.Client(timeout=180)
        self._owns_client = client is None

    @property
    def voice_key(self) -> str:
        return f"elevenlabs:{self.voice_id}:{self.model_id}"

    def synth(self, text: str, out_wav: Path) -> None:
        out_wav = Path(out_wav)
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        url = ELEVENLABS_URL.format(voice_id=self.voice_id)
        try:
            resp = self._client.post(
                url,
                params={"output_format": self.out_format},
                headers={"xi-api-key": self.api_key, "accept": "audio/mpeg", "content-type": "application/json"},
                json={"text": text, "model_id": self.model_id, "voice_settings": {"stability": 0.5, "similarity_boost": 0.75}},
            )
        except httpx.HTTPError as exc:
            raise TTSError(f"ElevenLabs request failed: {exc}") from exc
        if resp.status_code >= 400:
            raise TTSError(f"ElevenLabs HTTP {resp.status_code}: {resp.text[:300]}")
        audio = resp.content
        if len(audio) < 200:
            raise TTSError("ElevenLabs returned an empty audio body")
        with tempfile.TemporaryDirectory() as td:
            mp3 = Path(td) / "speech.mp3"
            mp3.write_bytes(audio)
            _to_wav(mp3, out_wav)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


def _to_wav(src: Path, dest: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise TTSError("ffmpeg not found (needed to normalise ElevenLabs audio)")
    proc = subprocess.run(
        [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(src), "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(dest)],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise TTSError(f"ffmpeg audio normalisation failed: {proc.stderr[-400:]}")


def select_engine(
    cfg: Config,
    env: dict[str, str] | None = None,
    *,
    voices_dir: str | Path | None = None,
    client: httpx.Client | None = None,
) -> TTSEngine:
    """ElevenLabs if ELEVENLABS_API_KEY is set, else offline Piper."""
    env = env if env is not None else os.environ
    key = (env.get("ELEVENLABS_API_KEY") or "").strip()
    if key:
        voice_id = env.get("ELEVENLABS_VOICE_ID") or cfg.__dict__.get("elevenlabs_voice_id") or DEFAULT_ELEVENLABS_VOICE
        return ElevenLabsEngine(key, voice_id, client=client)
    return PiperEngine(cfg.voice, voices_dir or default_voices_dir(env))


def synthesize_all(
    scenes: list[dict[str, Any]],
    engine: TTSEngine,
    *,
    work_dir: str | Path,
    cache_dir: str | Path,
    log: Callable[[str], None] = lambda m: None,
) -> list[NarrationSegment]:
    """Synthesise (or reuse cached) narration per scene; returns one segment per scene."""
    work_dir = Path(work_dir)
    cache_dir = Path(cache_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    segments: list[NarrationSegment] = []
    for i, scene in enumerate(scenes):
        text = scene["text"].strip()
        key = sha256_text(f"{engine.voice_key}|{text}")
        wav = cache_dir / f"{key}.wav"
        cached = wav.is_file() and wav.stat().st_size > 44
        if not cached:
            tmp = cache_dir / f"{key}.tmp.wav"
            engine.synth(text, tmp)
            tmp.replace(wav)
            log(f"[tts] {scene['id']} synthesised with {engine.name} ({wav.stat().st_size} bytes)")
        duration = probe_duration(wav)
        segments.append(
            NarrationSegment(
                scene_id=scene["id"],
                index=i,
                text=text,
                path=str(wav),
                duration=duration,
                engine=engine.name,
                cached=cached,
            )
        )
    return segments
