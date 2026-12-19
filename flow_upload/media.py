"""Media handling: ffprobe, 9:16 rendition (center-crop or blurred pad), splitting into parts.

Short-form rule (`shortform.mode=auto`, default):
  * a video that already satisfies a platform (aspect, duration, size, codecs) is passed
    through with a **stream copy remux** (no re-encode);
  * otherwise a 1080x1920 vertical rendition is produced (crop center by default;
    `pad-blur` fallback) and split into the fewest parts that fit the platform's maximum
    clip length, cutting on scene boundaries when `scenes.json`/`manifest.json` are found
    next to the video, else at equal chunks.

Splitting strategy that keeps the encode cost at ~1x the source duration: the source is
encoded once into *atomic chunks* no longer than the smallest requested platform maximum
(e.g. 90 s for Facebook Reels); each platform's parts are then concatenations of those
chunks with `-c copy` (fast, exact, identical stream parameters).
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .config import UploaderConfig
from .errors import MediaError, ValidationError
from .limits import LIMITS, PLATFORMS, validate

VIDEO_FORMATS = ("mp4", "mov", "webm", "m4v", "matroska")

# ffmpeg's -t plus AAC/container priming makes a probed chunk/concat a few milliseconds longer
# than its nominal span (measured ~0.02 s for a two-chunk concat). Chunk planning and part
# grouping therefore keep this headroom below each platform maximum so a probed part can never
# exceed the limit by a frame (F1: 2 x 90 s nominal -> 180.022 s YouTube part > 180 s).
SAFETY_MARGIN = 0.10


@dataclass
class Probe:
    path: str
    width: int
    height: int
    duration: float
    fps: float
    video_codec: str
    audio_codec: str
    audio_sample_rate: int
    bitrate: int
    size_bytes: int
    format_name: str
    has_audio: bool = True

    @property
    def aspect_ratio(self) -> float:
        return self.width / self.height if self.height else 0.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["aspect_ratio"] = round(self.aspect_ratio, 4)
        return d


def _which(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise MediaError(f"{name} not found on PATH — install ffmpeg (apt-get install ffmpeg)")
    return found


def _run(cmd: list[str], *, what: str, timeout: int = 3600) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise MediaError(f"{what} failed ({proc.returncode}): {proc.stderr[-1200:]}")
    return proc


def probe(path: str | Path) -> Probe:
    """Probe a media file with ffprobe; raises MediaError when it is not a readable video."""
    p = Path(path)
    if not p.is_file():
        raise MediaError(f"video not found: {p}")
    proc = _run(
        [_which("ffprobe"), "-v", "error", "-show_format", "-show_streams", "-of", "json", str(p)],
        what=f"ffprobe {p.name}",
    )
    info = json.loads(proc.stdout or "{}")
    streams = info.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    if v is None:
        raise MediaError(f"{p} has no video stream")
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = info.get("format", {})
    fps_raw = str(v.get("avg_frame_rate") or v.get("r_frame_rate") or "0/1")
    try:
        num, den = fps_raw.split("/")
        fps = float(num) / float(den) if float(den) else 0.0
    except ValueError:
        fps = 0.0
    try:
        duration = float(fmt.get("duration") or v.get("duration") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        raise MediaError(f"{p}: ffprobe reported no duration")
    return Probe(
        path=str(p),
        width=int(v.get("width") or 0),
        height=int(v.get("height") or 0),
        duration=duration,
        fps=round(fps, 3),
        video_codec=str(v.get("codec_name") or ""),
        audio_codec=str((a or {}).get("codec_name") or ""),
        audio_sample_rate=int((a or {}).get("sample_rate") or 0),
        bitrate=int(fmt.get("bit_rate") or 0),
        size_bytes=p.stat().st_size,
        format_name=str(fmt.get("format_name") or ""),
        has_audio=a is not None,
    )


# --------------------------------------------------------------------------- boundaries


def _load_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def scene_boundaries(video: str | Path, duration: float | None = None) -> list[float]:
    """Scene cut times (seconds) from manifest.json / scenes.json near the video, else [].

    `manifest.json` (flow-story clip list) gives real clip durations; `scenes.json` gives
    `target_seconds` per scene which are scaled to the real duration when they differ.
    """
    v = Path(video)
    for candidate_dirs in (v.parent, v.parent / "work", v.parent.parent, Path.cwd()):
        manifest = _load_json(candidate_dirs / "manifest.json")
        if manifest and isinstance(manifest.get("clips"), list):
            clips = manifest["clips"]
            cuts: list[float] = []
            t = 0.0
            for clip in clips:
                t += float(clip.get("duration") or 0.0)
                cuts.append(round(t, 3))
            cuts = cuts[:-1]  # the last one is the end of the video
            if cuts and all(b > 0 for b in cuts):
                return cuts
        scenes_doc = _load_json(candidate_dirs / "scenes.json")
        if scenes_doc and isinstance(scenes_doc.get("scenes"), list):
            durs = [float(s.get("target_seconds") or 0.0) for s in scenes_doc["scenes"]]
            total = sum(durs)
            if total > 0:
                cuts = []
                t = 0.0
                for d in durs[:-1]:
                    t += d
                    cuts.append(round(t, 3))
                if duration and abs(total - duration) > 0.5:
                    factor = duration / total
                    cuts = [round(c * factor, 3) for c in cuts]
                return [c for c in cuts if 0 < c < (duration or total)]
    return []


def plan_cuts(total: float, max_duration: float, boundaries: list[float] | None = None, *, min_tail: float = 1.0) -> list[float]:
    """Return cut points [0, ..., total] so every chunk is <= max_duration.

    Prefers scene boundaries; falls back to equal chunks when a boundary gap is too large.
    """
    if total <= 0:
        raise MediaError("cannot split a video with zero duration")
    if max_duration <= 0:
        raise MediaError("max_duration must be > 0")
    bounds = sorted({round(float(b), 3) for b in (boundaries or []) if 0.05 < float(b) < total - 0.05})
    cuts: list[float] = [0.0]
    start = 0.0
    for b in bounds:
        if b - start > max_duration + 1e-6:
            # boundary too far away: add equal cut(s) before it
            while b - start > max_duration + 1e-6:
                cuts.append(round(start + max_duration, 3))
                start = cuts[-1]
        if 0.05 < b - start <= max_duration + 1e-6:
            cuts.append(b)
            start = b
    while total - start > max_duration + 1e-6:
        cuts.append(round(start + max_duration, 3))
        start = cuts[-1]
    cuts.append(round(total, 3))
    # avoid a tiny tail: pull the last interior cut back so the tail is >= min_tail
    if len(cuts) > 2 and cuts[-1] - cuts[-2] < min_tail:
        need = round(cuts[-1] - min_tail, 3)
        if need - cuts[-3] >= 0.05 and cuts[-2] - cuts[-3] + (cuts[-2] - need) <= max_duration + 1e-6:
            cuts[-2] = need
        else:
            cuts.pop(-2)  # merge the tiny tail into the previous chunk (still <= 2*max for safety check below)
            if cuts[-1] - cuts[-2] > max_duration * 1.5:
                cuts.insert(-1, round(cuts[-1] - max_duration, 3))
    return cuts


# --------------------------------------------------------------------------- ffmpeg work


def _vertical_filter(cfg: UploaderConfig, mode: str, *, has_audio: bool) -> tuple[list[str], str, list[str]]:
    """Return (extra input args, filter_complex or simple -vf, map args) for the 9:16 rendition."""
    w, h, fps = cfg.shortform.width, cfg.shortform.height, cfg.shortform.fps
    if mode == "crop":
        vf = (
            f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,"
            f"fps={fps},format=yuv420p"
        )
        return ["-vf", vf], "", []
    # pad-blur: blurred background + fitted foreground
    fc = (
        f"[0:v]split=2[bg][fg];"
        f"[bg]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},boxblur=20:5,setsar=1[bg2];"
        f"[fg]scale={w}:{h}:force_original_aspect_ratio=decrease,setsar=1[fg2];"
        f"[bg2][fg2]overlay=(W-w)/2:(H-h)/2,fps={fps},format=yuv420p[v]"
    )
    return [], fc, ["-map", "[v]"]


def _encode_chunk(
    src: Probe,
    dest: Path,
    start: float,
    end: float,
    cfg: UploaderConfig,
    vertical_mode: str,
) -> None:
    ffmpeg = _which("ffmpeg")
    dur = max(0.05, end - start)
    dest.parent.mkdir(parents=True, exist_ok=True)
    extra_in, fc, maps = _vertical_filter(cfg, vertical_mode, has_audio=src.has_audio)
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(src.path)]
    if fc:
        cmd += ["-filter_complex", fc, *maps]
    else:
        cmd += extra_in
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p"]
    if src.has_audio:
        cmd += ["-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2"]
    else:
        cmd += ["-an"]
    cmd += ["-movflags", "+faststart", "-t", f"{dur:.3f}", str(dest)]
    _run(cmd, what=f"encode chunk {dest.name}")


def _concat_copy(parts: list[Path], dest: Path) -> None:
    if len(parts) == 1:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(parts[0], dest)
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    list_file = dest.with_suffix(".concat.txt")
    list_file.write_text("".join(f"file '{p.resolve()}'\n" for p in parts), encoding="utf-8")
    try:
        _run(
            [
                _which("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", str(list_file),
                "-c", "copy", "-movflags", "+faststart", str(dest),
            ],
            what=f"concat {dest.name}",
        )
    finally:
        list_file.unlink(missing_ok=True)


def _remux_copy(src: Probe, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run(
        [_which("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error", "-i", str(src.path), "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart", str(dest)],
        what=f"remux {dest.name}",
    )


def is_compliant(platform: str, src: Probe, *, longform: bool = False) -> bool:
    return not validate(platform, src, None, longform=longform)


def _platform_part_limits(platform: str, longform: bool) -> float:
    lim = LIMITS[platform]
    return lim.max_duration_longform if longform else lim.max_duration


def prepare(
    video: str | Path,
    out_dir: str | Path,
    platforms: list[str],
    cfg: UploaderConfig,
    *,
    vertical: str | None = None,
    longform: bool | None = None,
    boundaries: list[float] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Prepare per-platform parts for `video`.

    Returns a JSON-able manifest:
      {"source": probe, "rendition": {...}, "platforms": {p: {"parts": [...], "validation": [...]}}}
    Raises ValidationError when a requested platform cannot accept the result (e.g.
    `--longform` on a >90 s Facebook Reel).
    """
    video = Path(video)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg.validate()
    for p in platforms:
        if p not in LIMITS:
            raise ValidationError(f"unknown platform: {p}")
    vmode = vertical or cfg.shortform.vertical
    if vmode not in ("crop", "pad-blur"):
        raise ValidationError(f"vertical mode must be crop|pad-blur, got {vmode!r}")
    use_longform = cfg.shortform.longform if longform is None else bool(longform)
    no_convert = use_longform or cfg.shortform.mode == "off"

    src = probe(video)
    bounds = list(boundaries) if boundaries is not None else scene_boundaries(video, src.duration)

    result: dict[str, Any] = {
        "source": src.to_dict(),
        "out_dir": str(out_dir.resolve()),
        "rendition": {"mode": "passthrough", "width": src.width, "height": src.height, "fps": src.fps, "vertical": vmode},
        "boundaries": [round(b, 3) for b in bounds],
        "platforms": {},
    }

    # Which platforms can pass through untouched?
    pass_through: dict[str, bool] = {}
    for p in platforms:
        pass_through[p] = is_compliant(p, src, longform=use_longform)

    convert_platforms = [p for p in platforms if not pass_through[p] and not no_convert]
    atomic_chunks: list[Path] = []
    chunk_spans: list[tuple[float, float]] = []
    chunk_durations: list[float] = []

    if convert_platforms:
        atomic_max = min(_platform_part_limits(p, False) for p in convert_platforms)
        # headroom for the few-ms ffmpeg/AAC overshoot so a single probed chunk stays under the
        # platform max (2 x SAFETY_MARGIN also keeps the tightest two-chunk group safe)
        target_max = max(1.0, atomic_max - 2 * SAFETY_MARGIN)
        cuts = plan_cuts(src.duration, target_max, bounds)
        chunk_dir = out_dir / "chunks"
        for i, (a, b) in enumerate(zip(cuts, cuts[1:])):
            dest = chunk_dir / f"chunk_{i + 1:03d}.mp4"
            if force or not dest.is_file():
                _encode_chunk(src, dest, a, b, cfg, vmode)
            atomic_chunks.append(dest)
            chunk_spans.append((a, b))
            chunk_durations.append(probe(dest).duration)
        result["chunk_durations"] = [round(d, 3) for d in chunk_durations]
        p0 = probe(atomic_chunks[0])
        result["rendition"] = {
            "mode": f"vertical-{vmode}",
            "width": p0.width,
            "height": p0.height,
            "fps": p0.fps,
            "vertical": vmode,
        }
        result["chunk_count"] = len(atomic_chunks)

    errors: list[dict[str, Any]] = []
    for platform in platforms:
        pdir = out_dir / "parts" / platform
        parts: list[dict[str, Any]] = []
        if pass_through[platform] or no_convert:
            dest = pdir / "part_01.mp4"
            if force or not dest.is_file():
                _remux_copy(src, dest)
            parts.append(_part_entry(1, 1, dest))
        else:
            max_dur = _platform_part_limits(platform, False)
            # group by the PROBED chunk durations (not the nominal spans) with a safety margin
            groups = _group_chunks(chunk_durations, max_dur)
            for i, idxs in enumerate(groups):
                dest = pdir / f"part_{i + 1:02d}.mp4"
                if force or not dest.is_file():
                    _concat_copy([atomic_chunks[j] for j in idxs], dest)
                parts.append(_part_entry(i + 1, len(groups), dest))
        # validate every part against the platform
        violations: list[dict[str, Any]] = []
        for part in parts:
            pr = probe(part["path"])
            part["probe"] = pr.to_dict()
            part["duration"] = round(pr.duration, 3)
            for v in validate(platform, pr, None, longform=use_longform):
                violations.append(v.to_dict())
        result["platforms"][platform] = {
            "parts": parts,
            "validation": violations,
            "passthrough": bool(pass_through[platform]),
            "max_duration": _platform_part_limits(platform, use_longform),
        }
        errors.extend(violations)

    (out_dir / "prepared.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if errors:
        msgs = "; ".join(f"{e['platform']} {e['field']}: {e['message']}" for e in errors[:8])
        raise ValidationError(f"prepared media does not satisfy platform limits: {msgs}")
    return result


def _part_entry(index: int, count: int, path: Path) -> dict[str, Any]:
    pr = probe(path)
    return {"part": index, "part_count": count, "path": str(path.resolve()), "duration": round(pr.duration, 3), "size_bytes": pr.size_bytes, "probe": pr.to_dict()}


def _group_chunks(durations: list[float], max_dur: float, margin: float = SAFETY_MARGIN) -> list[list[int]]:
    """Group consecutive atomic chunks into parts.

    `durations` are the *probed* chunk durations; a group is closed while the sum of probed
    durations would exceed `max_dur - margin` (concat adds a few ms per join).
    """
    limit = max_dur - margin
    groups: list[list[int]] = []
    cur: list[int] = []
    cur_total = 0.0
    for idx, d in enumerate(durations):
        if cur and cur_total + d > limit + 1e-9:
            groups.append(cur)
            cur, cur_total = [], 0.0
        cur.append(idx)
        cur_total += d
    if cur:
        groups.append(cur)
    return groups


def ffprobe_summary(paths: list[str | Path]) -> list[dict[str, Any]]:
    rows = []
    for p in paths:
        pr = probe(p)
        rows.append(pr.to_dict())
    return rows
