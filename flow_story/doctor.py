"""`flow-story doctor`: environment report used by AC1 and troubleshooting."""

from __future__ import annotations

import importlib
import importlib.metadata
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from .config import Config
from .tts import default_voices_dir


def _version(pkg: str) -> str | None:
    try:
        return importlib.metadata.version(pkg)
    except importlib.metadata.PackageNotFoundError:
        return None


def _cmd_version(cmd: list[str], pattern: str | None = None) -> str | None:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except Exception:  # noqa: BLE001
        return None
    if proc.returncode != 0:
        return None
    first = (proc.stdout or proc.stderr).splitlines()[0] if (proc.stdout or proc.stderr) else ""
    return first.strip()


def _has_module(name: str) -> bool:
    try:
        importlib.import_module(name)
        return True
    except Exception:  # noqa: BLE001
        return False


def run_doctor(cfg: Config | None = None, env: dict[str, str] | None = None) -> tuple[int, list[str]]:
    env = env if env is not None else os.environ
    lines: list[str] = []
    ok = True

    py_ok = sys.version_info >= (3, 11)
    lines.append(f"python: {platform.python_version()} ({sys.executable}) {'OK' if py_ok else 'TOO OLD (need >=3.11)'}")
    ok &= py_ok

    ffmpeg_path = shutil.which("ffmpeg")
    if ffmpeg_path:
        ver = _cmd_version([ffmpeg_path, "-version"]) or "unknown"
        lines.append(f"ffmpeg: {ver} [{ffmpeg_path}] OK")
    else:
        lines.append("ffmpeg: MISSING — install ffmpeg (apt-get install ffmpeg)")
        ok = False

    ffprobe_path = shutil.which("ffprobe")
    if ffprobe_path:
        lines.append(f"ffprobe: {_cmd_version([ffprobe_path, '-version']) or 'unknown'} [{ffprobe_path}] OK")
    else:
        lines.append("ffprobe: MISSING — install ffmpeg (apt-get install ffmpeg)")
        ok = False

    piper_ver = _version("piper-tts")
    if piper_ver and _has_module("piper"):
        lines.append(f"piper: piper-tts {piper_ver} OK")
    else:
        lines.append("piper: MISSING — pip install piper-tts")
        ok = False

    voice = cfg.voice if cfg else "en_US-lessac-medium"
    vdir = default_voices_dir(env)
    model = vdir / f"{voice}.onnx"
    if model.is_file():
        lines.append(f"piper voice: {voice} present at {model} OK")
    else:
        lines.append(f"piper voice: {voice} not cached yet at {vdir} (downloaded on first run, ~63 MB) INFO")

    key = (env.get("ELEVENLABS_API_KEY") or "").strip()
    lines.append(f"ELEVENLABS_API_KEY: {'set (***) — ElevenLabs narration will be used' if key else 'not set (optional) — Piper offline narration will be used'}")

    gitleaks = shutil.which("gitleaks")
    lines.append(f"gitleaks: {(_cmd_version([gitleaks, 'version']) or 'present') + ' OK' if gitleaks else 'not found (optional, for secret scanning)'}")

    gflow = shutil.which("gflow") or shutil.which("gflow-cli")
    if gflow:
        lines.append(f"gflow-cli: {(_version('gflow-cli') or 'present')} [{gflow}] OK (live driver available)")
    else:
        lines.append("gflow-cli: not found (optional) — install with pip install 'flow-story[live]' for live Flow generation")

    fw = _version("faster-whisper")
    lines.append(f"faster-whisper: {fw + ' OK' if fw else 'not installed (optional) — subtitle alignment falls back to proportional'}")

    if cfg and cfg.llm.enabled:
        lines.append(f"llm planner: enabled model={cfg.llm.model} base_url={cfg.llm.base_url}")
    else:
        lines.append("llm planner: disabled (deterministic splitter is the default)")

    lines.append(f"display: {'DISPLAY=' + env['DISPLAY'] if env.get('DISPLAY') else 'none (live login/generation needs a headed browser or Xvfb)'}")

    try:
        usage = shutil.disk_usage(Path(env.get("HOME", "/tmp")))
        lines.append(f"disk free: {usage.free / 1e9:.1f} GB")
    except OSError:
        pass
    return (0 if ok else 1), lines


def print_doctor(cfg: Config | None = None, env: dict[str, str] | None = None) -> int:
    code, lines = run_doctor(cfg, env)
    for line in lines:
        print(line)
    return code
