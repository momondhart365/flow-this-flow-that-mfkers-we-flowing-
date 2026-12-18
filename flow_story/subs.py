"""Subtitles: narration -> SRT/VTT cues, monotonic and scoped to each scene's slot.

Alignment backends:
- `whisper`: faster-whisper word timestamps on the narration WAV (optional extra).
- `proportional`: deterministic sentence split; cue durations proportional to character
  count inside the scene's narration window (no model download, always available).
- `auto`: whisper if importable, else proportional.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from .errors import SchemaError
from .tts import NarrationSegment

MAX_CUE_CHARS = 84
MIN_CUE_SECONDS = 0.35

_SENTENCE = re.compile(r"[.!?…][\"'”’)\]]*\s+")


def _split_sentences(text: str) -> list[str]:
    parts: list[str] = []
    start = 0
    for match in _SENTENCE.finditer(text):
        end = match.start() + len(match.group(0).rstrip())
        parts.append(text[start:end].strip())
        start = match.end()
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return [p for p in parts if p]


@dataclass
class Cue:
    index: int
    start: float
    end: float
    text: str
    scene_id: str = ""


def split_cue_text(text: str, max_chars: int = MAX_CUE_CHARS) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    sentences = _split_sentences(text)
    parts: list[str] = []
    for sentence in sentences:
        if len(sentence) <= max_chars:
            parts.append(sentence)
            continue
        # split long sentences on commas / semicolons, then hard-wrap if needed
        chunks = [c.strip() for c in re.split(r"(?<=[,;:])\s+", sentence) if c.strip()]
        cur = ""
        for chunk in chunks:
            while len(chunk) > max_chars:
                if cur:
                    parts.append(cur)
                    cur = ""
                parts.append(chunk[:max_chars].rsplit(" ", 1)[0] or chunk[:max_chars])
                chunk = chunk[len(parts[-1]) :].strip()
            if not cur:
                cur = chunk
            elif len(cur) + 1 + len(chunk) <= max_chars:
                cur = f"{cur} {chunk}"
            else:
                parts.append(cur)
                cur = chunk
        if cur:
            parts.append(cur)
    # merge tiny consecutive fragments so cues are readable
    merged: list[str] = []
    for part in parts:
        if merged and len(merged[-1]) + 1 + len(part) <= max_chars and len(part) < 25:
            merged[-1] = f"{merged[-1]} {part}"
        else:
            merged.append(part)
    return merged or [text[:max_chars]]


def _proportional_cues_for_scene(seg: NarrationSegment, scene_start: float, scene_slot: float, max_chars: int = MAX_CUE_CHARS) -> list[Cue]:
    parts = split_cue_text(seg.text, max_chars)
    duration = min(seg.duration, scene_slot) if scene_slot > 0 else seg.duration
    weights = [max(1, len(p)) for p in parts]
    total_w = sum(weights)
    cues: list[Cue] = []
    t = scene_start
    for i, (part, w) in enumerate(zip(parts, weights)):
        share = duration * w / total_w
        end = scene_start + duration if i == len(parts) - 1 else t + share
        if end - t < MIN_CUE_SECONDS and i < len(parts) - 1:
            end = t + MIN_CUE_SECONDS
        cues.append(Cue(index=0, start=t, end=end, text=part, scene_id=seg.scene_id))
        t = end
    return cues


def proportional_cues(
    segments: Sequence[NarrationSegment],
    scene_offsets: Sequence[tuple[float, float]],
    *,
    max_chars: int = MAX_CUE_CHARS,
) -> list[Cue]:
    cues: list[Cue] = []
    for seg, (start, slot) in zip(segments, scene_offsets):
        cues.extend(_merge_short_cues(_proportional_cues_for_scene(seg, start, slot, max_chars)))
    for i, cue in enumerate(cues):
        cue.index = i + 1
    return cues


_WHISPER_MODEL: Any = None


def _whisper_model(model_size: str) -> Any:
    global _WHISPER_MODEL
    if _WHISPER_MODEL is None:
        from faster_whisper import WhisperModel  # type: ignore[import-not-found]

        _WHISPER_MODEL = WhisperModel(model_size, device="cpu", compute_type="int8")
    return _WHISPER_MODEL


def whisper_available() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def whisper_cues(
    segments: Sequence[NarrationSegment],
    scene_offsets: Sequence[tuple[float, float]],
    *,
    model_size: str = "tiny",
    max_chars: int = MAX_CUE_CHARS,
) -> list[Cue]:
    model = _whisper_model(model_size)
    cues: list[Cue] = []
    for seg, (start, slot) in zip(segments, scene_offsets):
        pieces = _whisper_cues_for_scene(model, seg, start, slot, max_chars)
        cues.extend(pieces)
    for i, cue in enumerate(cues):
        cue.index = i + 1
    return cues


def _word_key(word: str) -> str:
    return re.sub(r"[^a-z0-9']+", "", word.lower())


def _map_whisper_to_original(orig_text: str, whisper_tokens: list[str]) -> list[int]:
    """Map each ASR token index to the original narration word index (difflib alignment).

    Whisper gives accurate timings but mis-spells names; the cue TEXT comes from the
    original story words while the TIMING comes from whisper.
    """
    import difflib

    orig = orig_text.split()
    if not orig:
        return [0] * len(whisper_tokens)
    o_norm = [_word_key(w) for w in orig]
    w_norm = [_word_key(w) for w in whisper_tokens]
    mapping: list[int | None] = [None] * len(w_norm)
    sm = difflib.SequenceMatcher(None, o_norm, w_norm, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(j2 - j1):
                if j1 + k < len(mapping):
                    mapping[j1 + k] = i1 + k
        else:
            span = max(0, i2 - i1)
            n = max(1, j2 - j1)
            for k in range(j2 - j1):
                if j1 + k < len(mapping):
                    mapping[j1 + k] = min(i1 + (k * span) // n, len(orig) - 1)
    last = 0
    for idx, m in enumerate(mapping):
        if m is None:
            mapping[idx] = last
        else:
            last = m
    return [int(m) for m in mapping]


def _merge_short_cues(cues: list[Cue], min_seconds: float = MIN_CUE_SECONDS) -> list[Cue]:
    """Fold cues shorter than `min_seconds` into an adjacent cue of the same scene.

    Whisper word timestamps can yield a ~0.1 s fragment (e.g. a lone closing word),
    which is unreadable. A fragment that directly continues the previous cue is merged
    backwards; otherwise it is merged forwards into the next cue of the same scene
    (keeping the earlier start time and prepending its text). Order and scene scoping
    are preserved and the cue window is extended rather than shortened.
    """
    items = [Cue(index=c.index, start=c.start, end=c.end, text=c.text, scene_id=c.scene_id) for c in cues]
    out: list[Cue] = []
    idx = 0
    while idx < len(items):
        cue = items[idx]
        if (cue.end - cue.start) < min_seconds:
            # 1) contiguous with the previous cue of the same scene -> merge backwards
            if out and out[-1].scene_id == cue.scene_id and (cue.start - out[-1].end) <= 0.05:
                out[-1].end = max(out[-1].end, cue.end)
                out[-1].text = f"{out[-1].text} {cue.text}".strip()
                idx += 1
                continue
            # 2) otherwise merge forwards into the next cue of the same scene
            if idx + 1 < len(items) and items[idx + 1].scene_id == cue.scene_id:
                nxt = items[idx + 1]
                nxt.start = min(cue.start, nxt.start)
                nxt.text = f"{cue.text} {nxt.text}".strip()
                idx += 1
                continue
        out.append(cue)
        idx += 1
    return out


def _ends_sentence(token: str) -> bool:
    stripped = token.rstrip("\"'”’)]")
    return bool(stripped) and stripped[-1] in ".!?…"


def _whisper_cues_for_scene(model: Any, seg: NarrationSegment, start: float, slot: float, max_chars: int) -> list[Cue]:
    result, _info = model.transcribe(seg.path, word_timestamps=True, vad_filter=False)
    words: list[tuple[float, float, str]] = []
    for segment in result:
        for word in getattr(segment, "words", None) or []:
            token = (word.word or "").strip()
            if token:
                words.append((float(word.start), float(word.end), token))
    if not words:
        return _proportional_cues_for_scene(seg, start, slot, max_chars)
    boundary = start + min(seg.duration, slot)
    orig_words = seg.text.split()
    mapping = _map_whisper_to_original(seg.text, [w[2] for w in words])

    cues: list[Cue] = []
    cur: list[tuple[float, float, str, int]] = []
    cur_text = ""
    for (w_start, w_end, token), orig_idx in zip(words, mapping):
        cur.append((w_start, w_end, token, orig_idx))
        cur_text = f"{cur_text} {token}".strip()
        orig_token = orig_words[min(orig_idx, len(orig_words) - 1)] if orig_words else ""
        # flush AFTER the token that ends the sentence / overflows the line, so the
        # closing word and its punctuation stay with their sentence
        if _ends_sentence(token) or _ends_sentence(orig_token) or len(cur_text) > max_chars:
            cues.append(_whisper_cue(cur, orig_words, start, boundary, seg.scene_id))
            cur, cur_text = [], ""
    if cur:
        cues.append(_whisper_cue(cur, orig_words, start, boundary, seg.scene_id))
    if not cues:
        return _proportional_cues_for_scene(seg, start, slot, max_chars)
    return _merge_short_cues(cues)


def _whisper_cue(cur: list[tuple[float, float, str, int]], orig_words: list[str], start: float, boundary: float, scene_id: str) -> Cue:
    idxs = [w[3] for w in cur]
    lo, hi = min(idxs), max(idxs)
    text = " ".join(orig_words[lo : hi + 1]).strip() if orig_words else ""
    if not text:
        text = " ".join(w[2] for w in cur).strip()
    return Cue(
        index=0,
        start=max(start, start + cur[0][0]),
        end=min(boundary, start + cur[-1][1]),
        text=text,
        scene_id=scene_id,
    )


def build_cues(
    segments: Sequence[NarrationSegment],
    scene_offsets: Sequence[tuple[float, float]],
    *,
    mode: str = "auto",
    log: Callable[[str], None] = lambda m: None,
) -> tuple[list[Cue], str]:
    """Return (cues, backend_used). Falls back to proportional if whisper fails."""
    backend = "proportional"
    cues: list[Cue] | None = None
    if mode in ("auto", "whisper"):
        if whisper_available():
            try:
                cues = whisper_cues(segments, scene_offsets)
                backend = "whisper"
            except Exception as exc:  # noqa: BLE001
                if mode == "whisper":
                    raise
                log(f"[subs] whisper alignment failed ({type(exc).__name__}: {exc}); using proportional")
        elif mode == "whisper":
            raise SchemaError("align_mode=whisper but faster-whisper is not installed (pip install 'flow-story[whisper]')")
    if cues is None:
        cues = proportional_cues(segments, scene_offsets)
    for i, cue in enumerate(cues):
        cue.index = i + 1
    return cues, backend


def validate_cues(cues: Sequence[Cue], total_duration: float, *, scenes: Sequence[dict[str, Any]] | None = None) -> None:
    if not cues:
        raise SchemaError("no subtitle cues were produced")
    prev_end = -1.0
    seen_scenes: set[str] = set()
    for cue in cues:
        if cue.end <= cue.start:
            raise SchemaError(f"cue {cue.index} has non-positive duration ({cue.start:.3f}..{cue.end:.3f})")
        if cue.start < prev_end - 0.05:
            raise SchemaError(f"cue {cue.index} overlaps the previous cue ({cue.start:.3f} < {prev_end:.3f})")
        if cue.end > total_duration + 0.10:
            raise SchemaError(f"cue {cue.index} ends at {cue.end:.3f}s beyond audio duration {total_duration:.3f}s")
        prev_end = cue.end
        seen_scenes.add(cue.scene_id)
    if scenes is not None:
        missing = [s["id"] for s in scenes if s["id"] not in seen_scenes]
        if missing:
            raise SchemaError(f"scenes without subtitle cues: {missing}")


def _ts_srt(seconds: float) -> str:
    ms_total = int(round(max(0.0, seconds) * 1000))
    h, rem = divmod(ms_total, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _ts_vtt(seconds: float) -> str:
    return _ts_srt(seconds).replace(",", ".")


def to_srt(cues: Sequence[Cue]) -> str:
    blocks = []
    for i, cue in enumerate(cues, start=1):
        blocks.append(f"{i}\n{_ts_srt(cue.start)} --> {_ts_srt(cue.end)}\n{cue.text}\n")
    return "\n".join(blocks)


def to_vtt(cues: Sequence[Cue]) -> str:
    blocks = ["WEBVTT\n"]
    for i, cue in enumerate(cues, start=1):
        blocks.append(f"{i}\n{_ts_vtt(cue.start)} --> {_ts_vtt(cue.end)}\n{cue.text}\n")
    return "\n".join(blocks)


def write_srt(cues: Sequence[Cue], path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(to_srt(cues), encoding="utf-8")
    return p


def write_vtt(cues: Sequence[Cue], path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(to_vtt(cues), encoding="utf-8")
    return p
