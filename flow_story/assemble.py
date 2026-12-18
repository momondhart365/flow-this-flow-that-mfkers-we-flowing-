"""ffmpeg assembly: normalise clips -> concat -> narration + ducked music + subtitles -> MP4.

Timeline rule: each scene occupies `slot_i = max(clip_i.duration, narration_i.duration)`
seconds. A clip shorter than its narration is held on its last frame (tpad clone) so the
narration always finishes before the next scene starts; the final duration is therefore
sum(slot_i) — this is the "narration+scene total" checked by the dry-run test.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from .config import Config
from .errors import AssemblyError
from .subs import Cue
from .tts import NarrationSegment
from .utils import export_ffmpeg, export_ffprobe, probe_duration, sha256_file

DEFAULT_FONT = "DejaVu Sans"


@dataclass
class Timeline:
    scene_ids: list[str]
    offsets: list[tuple[float, float]]  # (start, slot) per scene
    slots: list[float]
    total: float


@dataclass
class AssemblyResult:
    out_path: str
    duration: float
    total_planned: float
    narration_path: str
    srt_path: str
    vtt_path: str | None
    sha256: str
    size_bytes: int
    subtitles: str  # "burned" | "soft"
    video: dict[str, Any]
    audio: dict[str, Any]


def compute_timeline(clips: Sequence[dict[str, Any]], segments: Sequence[NarrationSegment]) -> Timeline:
    by_scene = {c["scene_id"]: c for c in clips}
    offsets: list[tuple[float, float]] = []
    slots: list[float] = []
    ids: list[str] = []
    t = 0.0
    for seg in segments:
        clip = by_scene.get(seg.scene_id)
        if clip is None:
            raise AssemblyError(f"missing clip for {seg.scene_id}")
        slot = max(float(clip["duration"]), float(seg.duration))
        offsets.append((t, slot))
        slots.append(slot)
        ids.append(seg.scene_id)
        t += slot
    return Timeline(scene_ids=ids, offsets=offsets, slots=slots, total=t)


def _run(cmd: list[str], *, cwd: Path | None = None, what: str) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(cwd) if cwd else None)
    if proc.returncode != 0:
        raise AssemblyError(f"{what} failed ({proc.returncode}): {proc.stderr[-1200:]}")
    return proc


def _concat_line(path: Path) -> str:
    escaped = str(path.resolve()).replace("'", "'\\''")
    return f"file '{escaped}'\n"


def _normalise_clip(
    src: Path,
    dest: Path,
    *,
    slot: float,
    cfg: Config,
    keep_audio: bool,
) -> None:
    ffmpeg = export_ffmpeg()
    dur = probe_duration(src)
    extra = max(0.0, slot - dur) + 0.05
    vf = (
        f"scale={cfg.width}:{cfg.height}:force_original_aspect_ratio=decrease,"
        f"pad={cfg.width}:{cfg.height}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,"
        f"fps={cfg.fps},format=yuv420p,"
        f"tpad=stop_mode=clone:stop_duration={extra:.3f},"
        f"trim=duration={slot:.3f},setpts=PTS-STARTPTS"
    )
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(src), "-vf", vf, "-t", f"{slot:.3f}"]
    if keep_audio:
        cmd += ["-af", f"aresample=48000,apad=whole_dur={slot:.3f},atrim=0:{slot:.3f}", "-c:a", "aac", "-b:a", "128k"]
    else:
        cmd += ["-an"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p", str(dest)]
    _run(cmd, what=f"clip normalise {src.name}")


def _pad_narration(seg: NarrationSegment, dest: Path, slot: float) -> None:
    ffmpeg = export_ffmpeg()
    af = f"aresample=48000,aformat=sample_fmts=s16:channel_layouts=mono,apad=whole_dur={slot:.3f},atrim=0:{slot:.3f},asetpts=PTS-STARTPTS"
    _run(
        [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", seg.path, "-af", af, "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(dest)],
        what=f"narration pad {seg.scene_id}",
    )


def _concat_media(parts: Sequence[Path], list_file: Path, out: Path, *, video: bool) -> None:
    ffmpeg = export_ffmpeg()
    list_file.write_text("".join(_concat_line(p) for p in parts), encoding="utf-8")
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(list_file)]
    if video:
        cmd += ["-c", "copy", str(out)]
    else:
        cmd += ["-c:a", "pcm_s16le", str(out)]
    _run(cmd, what=f"concat {'video' if video else 'audio'}")


def _subtitle_style(cfg: Config) -> str:
    return (
        f"FontName={DEFAULT_FONT},FontSize={max(14, round(cfg.height / 30))},"
        "PrimaryColour=&H00FFFFFF,OutlineColour=&H90000000,BorderStyle=1,Outline=1.2,Shadow=0,"
        f"Alignment=2,MarginV={max(20, round(cfg.height / 18))}"
    )


def assemble_video(
    scenes_doc: dict[str, Any],
    clips: Sequence[dict[str, Any]],
    segments: Sequence[NarrationSegment],
    timeline: Timeline,
    srt_path: str | Path,
    out_path: str | Path,
    *,
    cfg: Config,
    music_path: str | Path | None = None,
    work_dir: str | Path,
    log: Callable[[str], None] = lambda m: None,
) -> AssemblyResult:
    from .music import resolve_music

    work_dir = Path(work_dir).resolve()
    norm_dir = work_dir / "norm"
    narr_dir = work_dir / "narr"
    norm_dir.mkdir(parents=True, exist_ok=True)
    narr_dir.mkdir(parents=True, exist_ok=True)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    srt_path = Path(srt_path).resolve()

    by_scene = {c["scene_id"]: c for c in clips}
    keep_clip_audio = cfg.clip_volume > 0
    norm_paths: list[Path] = []
    narr_paths: list[Path] = []
    for seg, slot in zip(segments, timeline.slots):
        clip = by_scene[seg.scene_id]
        npath = norm_dir / f"{seg.scene_id}.mp4"
        _normalise_clip(Path(clip["path"]), npath, slot=slot, cfg=cfg, keep_audio=keep_clip_audio)
        norm_paths.append(npath)
        apath = narr_dir / f"{seg.scene_id}.wav"
        _pad_narration(seg, apath, slot)
        narr_paths.append(apath)
    log(f"[assemble] normalised {len(norm_paths)} clips to {cfg.width}x{cfg.height}@{cfg.fps}")

    video_concat = work_dir / "concat_video.txt"
    video_track = work_dir / "video_track.mp4"
    _concat_media(norm_paths, video_concat, video_track, video=True)
    narr_concat = work_dir / "concat_narration.txt"
    narration_wav = work_dir / "narration.wav"
    _concat_media(narr_paths, narr_concat, narration_wav, video=False)

    total = timeline.total
    music = resolve_music(music_path, work_dir)
    ffmpeg = export_ffmpeg()

    # ffmpeg runs with cwd=work_dir so the subtitles filename needs no filter escaping
    subs_filename = srt_path.name
    if srt_path.resolve() != (work_dir / subs_filename).resolve():
        shutil.copyfile(srt_path, work_dir / subs_filename)

    inputs = ["-f", "concat", "-safe", "0", "-i", str(video_concat), "-i", str(narration_wav), "-stream_loop", "-1", "-i", str(music)]
    fade_out = max(0.0, total - 3.0)
    if cfg.burn_subtitles:
        vchain = f"[0:v]subtitles={subs_filename}:force_style='{_subtitle_style(cfg)}'[v]"
        subs_mode = "burned"
        extra_inputs: list[str] = []
        sub_out_args: list[str] = []
        sub_map: list[str] = []
    else:
        vchain = "[0:v]null[v]"
        subs_mode = "soft"
        extra_inputs = ["-i", str(work_dir / subs_filename)]
        sub_out_args = ["-c:s", "mov_text", "-metadata:s:s:0", "language=eng"]
        sub_map = ["-map", "3:s"]

    audio_parts = [
        f"[2:a]atrim=0:{total:.3f},asetpts=PTS-STARTPTS,volume={cfg.music_volume},"
        f"afade=t=in:st=0:d=2,afade=t=out:st={fade_out:.2f}:d=3[m]",
        "[1:a]asplit=2[n1][n2]",
        "[m][n2]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[md]",
        f"[n1]volume={cfg.narration_volume}[nv]",
    ]
    mix_inputs = "[nv][md]"
    if keep_clip_audio:
        audio_parts.append(f"[0:a]volume={cfg.clip_volume}[ca]")
        mix_inputs += "[ca]"
    n_mix = 2 + (1 if keep_clip_audio else 0)
    audio_parts.append(f"{mix_inputs}amix=inputs={n_mix}:normalize=0:duration=first,alimiter=limit=0.95[a]")
    filter_complex = ";".join([vchain, *audio_parts])

    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        *inputs, *extra_inputs,
        "-filter_complex", filter_complex,
        "-map", "[v]", "-map", "[a]", *sub_map,
        "-t", f"{total:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
        *sub_out_args,
        "-movflags", "+faststart",
        str(out_path.resolve()),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(work_dir))
    if proc.returncode != 0:
        raise AssemblyError(f"final assembly failed ({proc.returncode}): {proc.stderr[-1500:]}")

    info = _ffprobe_info(out_path)
    video = next((s for s in info["streams"] if s["codec_type"] == "video"), {})
    audio = next((s for s in info["streams"] if s["codec_type"] == "audio"), {})
    return AssemblyResult(
        out_path=str(out_path.resolve()),
        duration=float(info["format"]["duration"]),
        total_planned=total,
        narration_path=str(narration_wav.resolve()),
        srt_path=str(srt_path),
        vtt_path=str(srt_path.with_suffix(".vtt")) if srt_path.with_suffix(".vtt").is_file() else None,
        sha256=sha256_file(out_path),
        size_bytes=out_path.stat().st_size,
        subtitles=subs_mode,
        video={"codec": video.get("codec_name"), "width": video.get("width"), "height": video.get("height"), "fps": video.get("r_frame_rate"), "pix_fmt": video.get("pix_fmt")},
        audio={"codec": audio.get("codec_name"), "sample_rate": audio.get("sample_rate"), "channels": audio.get("channels")},
    )


def _ffprobe_info(path: Path) -> dict[str, Any]:
    proc = subprocess.run(
        [export_ffprobe(), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise AssemblyError(f"ffprobe failed: {proc.stderr[-500:]}")
    return json.loads(proc.stdout)


def volumedetect(path: str | Path, *, stream: str = "a:0") -> dict[str, str]:
    """Run ffmpeg volumedetect and return {mean_volume, max_volume}."""
    ffmpeg = export_ffmpeg()
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-map", f"0:{stream}", "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True,
        text=True,
    )
    out = proc.stderr
    result: dict[str, str] = {}
    for line in out.splitlines():
        if "mean_volume:" in line:
            result["mean_volume"] = line.split("mean_volume:")[1].strip()
        elif "max_volume:" in line:
            result["max_volume"] = line.split("max_volume:")[1].strip()
    if not result:
        raise AssemblyError(f"volumedetect parsed nothing: {out[-400:]}")
    return result
