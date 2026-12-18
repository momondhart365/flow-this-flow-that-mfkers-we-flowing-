"""Music bed.

A small CC0 ambient pad is synthesised deterministically with ffmpeg on first run
(``<work_dir>/music/ambient_pad.ogg``; sine sources + tremolo/aecho/lowpass, no
third-party samples) so the repository itself carries no media files. Pass
--music FILE to use your own licence-clean track instead.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from .errors import AssemblyError
from .utils import export_ffmpeg

BUNDLED = Path(__file__).resolve().parent.parent / "assets" / "music" / "ambient_pad.ogg"


def synth_ambient_pad(out_path: str | Path, *, seconds: int = 64) -> Path:
    """Deterministically synthesise a soft looping ambient pad (CC0)."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = export_ffmpeg()
    freq = [220.0, 277.18, 329.63, 440.0]
    inputs: list[str] = []
    for f in freq:
        inputs += ["-f", "lavfi", "-i", f"sine=frequency={f}:sample_rate=48000:duration={seconds}"]
    fade_out = max(0, seconds - 4)
    fc = (
        "[0:a][1:a][2:a][3:a]amix=inputs=4:normalize=1,"
        "tremolo=f=0.12:d=0.55,aecho=0.8:0.6:60|110:0.25|0.15,"
        f"lowpass=f=1400,volume=0.45,afade=t=in:st=0:d=4,afade=t=out:st={fade_out}:d=4[a]"
    )
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error", *inputs,
        "-filter_complex", fc, "-map", "[a]", "-t", str(seconds),
        "-c:a", "libvorbis", "-q:a", "3", str(out_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise AssemblyError(f"music synthesis failed ({proc.returncode}): {proc.stderr[-600:]}")
    return out_path


def resolve_music(music_path: str | Path | None, work_dir: str | Path) -> Path:
    """Return a usable music file: user-supplied path, else the bundled pad."""
    if music_path:
        p = Path(music_path)
        if not p.is_file():
            raise AssemblyError(f"music file not found: {p}")
        return p
    if BUNDLED.is_file():
        return BUNDLED
    # regenerate the bundled pad deterministically if the asset is missing
    return synth_ambient_pad(Path(work_dir) / "music" / "ambient_pad.ogg")
