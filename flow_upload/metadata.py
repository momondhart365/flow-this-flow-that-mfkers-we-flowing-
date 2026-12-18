"""Metadata: deterministic title/description/tags/hashtags from the video's context.

Priority: CLI overrides > scenes.json / story.txt / manifest next to the video > filename.
Everything is deterministic (same inputs -> byte-identical JSON); an optional
OpenAI-compatible LLM adapter is off by default (`llm.enabled=false`) and always falls
back to the deterministic result.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .config import UploaderConfig
from .errors import UploadError
from .limits import LIMITS, TIKTOK_TITLE_MAX_UTF16_UNITS

_STOPWORDS = {"the", "and", "that", "with", "this", "from", "they", "have", "were", "will", "into", "over", "when", "what", "which", "their", "there", "then", "than", "been", "were", "about", "after", "before", "while", "where", "would", "could", "should", "your", "they're"}


@dataclass
class StoryContext:
    title: str | None = None
    story: str = ""
    source_files: list[str] = field(default_factory=list)


@dataclass
class Metadata:
    title: str
    description: str
    tags: list[str]
    hashtags: list[str]
    source: str = "deterministic"
    warnings: list[str] = field(default_factory=list)


@dataclass
class RenderedMeta:
    platform: str
    title: str
    description: str
    tags: list[str]
    hashtags: list[str]
    caption: str
    privacy: str
    ai_disclosure: bool
    part_index: int = 1
    part_count: int = 1
    thumb_offset_ms: int | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "title": self.title,
            "description": self.description,
            "tags": self.tags,
            "hashtags": self.hashtags,
            "caption": self.caption,
            "privacy": self.privacy,
            "ai_disclosure": self.ai_disclosure,
            "part_index": self.part_index,
            "part_count": self.part_count,
            "thumb_offset_ms": self.thumb_offset_ms,
            "notes": self.notes,
        }


# --------------------------------------------------------------------------- context


def _load_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def humanize_stem(stem: str) -> str:
    text = re.sub(r"[_\-]+", " ", stem).strip()
    text = re.sub(r"\s+", " ", text)
    return text[:1].upper() + text[1:] if text else "Untitled story"


def load_context(video: str | Path, source_dir: str | Path | None = None) -> StoryContext:
    """Read scenes.json / story.txt near the video (tolerant: missing files are fine)."""
    v = Path(video)
    dirs: list[Path] = []
    if source_dir:
        dirs.append(Path(source_dir))
    dirs += [v.parent, v.parent / "work", v.parent.parent, Path.cwd()]
    seen: set[Path] = set()
    ctx = StoryContext()
    for d in dirs:
        try:
            d = d.resolve()
        except OSError:
            continue
        if d in seen or not d.is_dir():
            continue
        seen.add(d)
        scenes = _load_json(d / "scenes.json")
        if scenes and isinstance(scenes.get("scenes"), list) and not ctx.story:
            if scenes.get("title"):
                ctx.title = str(scenes["title"]).strip() or None
            parts = [str(s.get("text", "")).strip() for s in scenes["scenes"] if isinstance(s, dict)]
            text = " ".join(p for p in parts if p).strip()
            if text:
                ctx.story = text
                ctx.source_files.append(str(d / "scenes.json"))
        story_file = d / "story.txt"
        if story_file.is_file() and not ctx.story:
            try:
                raw = story_file.read_text(encoding="utf-8")
            except OSError:
                raw = ""
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            if lines:
                if ctx.title is None and len(lines) > 1 and len(lines[0]) <= 80 and lines[0][-1] not in ".!?…":
                    ctx.title = lines[0]
                    lines = lines[1:]
                ctx.story = re.sub(r"\s+", " ", " ".join(lines)).strip()
                ctx.source_files.append(str(story_file))
    return ctx


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?…])[\"'”’)\]]*\s+", re.sub(r"\s+", " ", text).strip())
    return [p.strip() for p in parts if p.strip()]


def _summarise(story: str, max_chars: int = 280) -> str:
    if not story:
        return ""
    out: list[str] = []
    for sent in _sentences(story):
        if out and len(" ".join(out + [sent])) > max_chars:
            break
        out.append(sent)
        if len(" ".join(out)) >= max_chars * 0.6:
            break
    summary = " ".join(out).strip()
    if len(summary) > max_chars:
        summary = summary[: max_chars - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return summary


def _keywords(title: str, limit: int = 8) -> list[str]:
    words = re.findall(r"[A-Za-z][A-Za-z0-9']+", title.lower())
    out: list[str] = []
    for w in words:
        if len(w) < 4 or w in _STOPWORDS or w in out:
            continue
        out.append(w)
        if len(out) >= limit:
            break
    return out


def _normalise_tags(tags: list[str] | None, cfg: UploaderConfig | None, title: str) -> list[str]:
    out: list[str] = []
    for t in list(tags or []) + list((cfg.default_tags if cfg else []) or []):
        t = str(t).strip().lstrip("#")
        if t and t not in out:
            out.append(t)
    for kw in _keywords(title):
        if kw not in out:
            out.append(kw)
    return out[:20]


def _normalise_hashtags(hashtags: list[str] | None, cfg: UploaderConfig | None) -> list[str]:
    out: list[str] = []
    for h in list(hashtags or []) + list((cfg.default_hashtags if cfg else []) or []):
        h = str(h).strip()
        if not h:
            continue
        if not h.startswith("#"):
            h = "#" + h
        h = re.sub(r"\s+", "", h)
        if h not in out:
            out.append(h)
    return out


def _parse_list(value: str | list[str] | None) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [v.strip() for v in str(value).split(",") if v.strip()]


def build_metadata(
    video: str | Path,
    *,
    title: str | None = None,
    description: str | None = None,
    tags: str | list[str] | None = None,
    hashtags: str | list[str] | None = None,
    source_dir: str | Path | None = None,
    cfg: UploaderConfig | None = None,
) -> Metadata:
    """Deterministic metadata from overrides + context files + filename."""
    v = Path(video)
    ctx = load_context(v, source_dir)
    base_title = (title or ctx.title or humanize_stem(v.stem)).strip()
    base_title = re.sub(r"\s+", " ", base_title)
    hashes = _normalise_hashtags(_parse_list(hashtags), cfg)
    tag_list = _normalise_tags(_parse_list(tags), cfg, base_title)
    if description is not None:
        desc = description.strip()
    else:
        summary = _summarise(ctx.story)
        parts = [p for p in (base_title if not summary else summary,) if p]
        desc = "\n\n".join(parts)
    return Metadata(title=base_title, description=desc, tags=tag_list, hashtags=hashes, source="deterministic")


# --------------------------------------------------------------------------- truncation


def truncate_utf8(text: str, max_bytes: int) -> str:
    """Truncate to at most `max_bytes` UTF-8 bytes without splitting a code point."""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    cut = raw[:max_bytes].decode("utf-8", errors="ignore")
    return cut.rstrip()


def utf16_units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def truncate_utf16(text: str, max_units: int) -> str:
    if utf16_units(text) <= max_units:
        return text
    out = []
    used = 0
    for ch in text:
        u = 2 if ord(ch) > 0xFFFF else 1
        if used + u > max_units:
            break
        out.append(ch)
        used += u
    return "".join(out)


def _fit_tags(tags: list[str], max_chars: int) -> list[str]:
    """Drop trailing tags until the comma-joined string fits `max_chars`."""
    out = list(tags)
    while out and len(",".join(out)) > max_chars:
        out.pop()
    if not out and tags and max_chars > 0:
        out = [tags[0][:max_chars]]
    return out


def _fit_hashtags(hashtags: list[str], max_count: int | None, text: str | None = None, max_chars: int | None = None) -> list[str]:
    out = list(hashtags)
    if max_count is not None:
        out = out[:max_count]
    if text is not None and max_chars is not None:
        while out and len(text) + 1 + len(" ".join(out)) > max_chars:
            out.pop()
    return out


# --------------------------------------------------------------------------- render


PRIVACY_MAP = {
    "youtube": {"public": "public", "private": "private", "unlisted": "unlisted"},
    "facebook": {"public": "PUBLISHED", "private": "DRAFT", "unlisted": "PUBLISHED"},
    "instagram": {"public": "PUBLIC", "private": "PUBLIC", "unlisted": "PUBLIC"},
    "tiktok": {"public": "PUBLIC_TO_EVERYONE", "private": "SELF_ONLY", "unlisted": "SELF_ONLY"},
}


def render(platform: str, meta: Metadata, cfg: UploaderConfig, *, privacy: str | None = None, part_index: int = 1, part_count: int = 1, thumb_offset_ms: int | None = None) -> RenderedMeta:
    """Render + truncate metadata for one platform (deterministic)."""
    lim = LIMITS[platform]
    priv_in = (privacy or cfg.privacy).lower()
    if priv_in not in PRIVACY_MAP[platform]:
        raise UploadError(f"privacy must be public|private|unlisted, got {privacy!r}")
    notes: list[str] = []

    # --- title (with part suffix), per-platform limits
    suffix = f" (part {part_index}/{part_count})" if part_count > 1 else ""
    title = meta.title
    if platform == "youtube":
        for ch in lim.title_forbidden_chars:
            title = title.replace(ch, "")
        budget = (lim.title_max_chars or 100) - len(suffix)
        title = title[: max(1, budget)].rstrip()
    elif platform == "tiktok":
        budget = TIKTOK_TITLE_MAX_UTF16_UNITS - utf16_units(suffix)
        title = truncate_utf16(title, budget).rstrip()
    full_title = (title + suffix).strip()

    hashtags = list(meta.hashtags)
    tags = list(meta.tags)
    description = meta.description.strip()

    if platform == "youtube":
        tags = _fit_tags(tags, lim.tags_max_chars or 500)
        tail = " ".join(hashtags).strip()
        desc = f"{description}\n\n{tail}" if tail else description
        if lim.description_max_bytes is not None:
            desc = truncate_utf8(desc, lim.description_max_bytes)
        caption = ""
        privacy_out = PRIVACY_MAP[platform][priv_in] if priv_in != "private" else "private"
    elif platform == "facebook":
        tail = " ".join(hashtags).strip()
        desc = f"{description}\n\n{tail}" if tail else description
        caption = desc
        tags = []
        privacy_out = PRIVACY_MAP[platform][priv_in]
    elif platform == "instagram":
        hashtags = _fit_hashtags(hashtags, lim.hashtags_max)
        body = f"{full_title}\n\n{description}".strip()
        tail = " ".join(hashtags).strip()
        cap = f"{body}\n\n{tail}" if tail else body
        if lim.caption_max_chars is not None and len(cap) > lim.caption_max_chars:
            # keep as many hashtags as fit, then truncate the body
            room = lim.caption_max_chars - (len(tail) + 2 if tail else 0)
            if room < 60:
                hashtags = _fit_hashtags(hashtags, lim.hashtags_max, text=body, max_chars=lim.caption_max_chars)
                tail = " ".join(hashtags)
                room = lim.caption_max_chars - (len(tail) + 2 if tail else 0)
            body2 = truncate_utf8(body, max(1, room * 4))[: max(0, room)].rstrip()
            cap = f"{body2}\n\n{tail}" if tail else body2
            if len(cap) > lim.caption_max_chars:
                cap = cap[: lim.caption_max_chars]
        caption = cap
        desc = cap
        tags = []
        privacy_out = PRIVACY_MAP[platform][priv_in]
        if priv_in != "public":
            notes.append("Instagram Reels are always public once published; the privacy setting is ignored for this platform.")
    else:  # tiktok
        tail = " ".join(hashtags).strip()
        budget = TIKTOK_TITLE_MAX_UTF16_UNITS - (utf16_units(tail) + 1 if tail else 0)
        base_t = truncate_utf16(full_title, max(1, budget)).rstrip()
        full_title = f"{base_t} {tail}".strip() if tail else base_t
        caption = full_title
        desc = full_title
        tags = []
        privacy_out = PRIVACY_MAP[platform][priv_in]

    return RenderedMeta(
        platform=platform,
        title=full_title,
        description=desc,
        tags=tags,
        hashtags=hashtags,
        caption=caption,
        privacy=privacy_out,
        ai_disclosure=bool(cfg.ai_disclosure),
        part_index=part_index,
        part_count=part_count,
        thumb_offset_ms=thumb_offset_ms,
        notes=notes,
    )


# --------------------------------------------------------------------------- optional LLM


def _llm_payload(meta: Metadata, model: str, platform: str) -> dict[str, Any]:
    system = (
        "You write short-form social media metadata. Reply ONLY with JSON: "
        '{"title": str, "description": str, "tags": [str], "hashtags": [str]}. '
        "Keep the title punchy, the description 1-3 sentences, hashtags start with #."
    )
    user = (
        f"Platform: {platform}\nCurrent title: {meta.title}\nCurrent description: {meta.description}\n"
        "Rewrite for that platform without inventing facts."
    )
    return {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0.4,
        "response_format": {"type": "json_object"},
    }


def refine_metadata_llm(
    meta: Metadata,
    cfg: UploaderConfig,
    platform: str = "youtube",
    *,
    client: httpx.Client | None = None,
    env: dict[str, str] | None = None,
) -> tuple[Metadata, list[str]]:
    """Optional LLM refinement. Disabled by default; on ANY failure returns `meta` unchanged."""
    if not cfg.llm.enabled:
        return meta, []
    env = env if env is not None else os.environ
    owned = client is None
    if owned:
        client = httpx.Client(timeout=cfg.llm.timeout_seconds)
    headers = {"Content-Type": "application/json"}
    key = env.get(cfg.llm.api_key_env) if cfg.llm.api_key_env else None
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        resp = client.post(cfg.llm.base_url.rstrip("/") + "/chat/completions", json=_llm_payload(meta, cfg.llm.model, platform), headers=headers)
        resp.raise_for_status()
        parsed = json.loads(resp.json()["choices"][0]["message"]["content"])
        title = str(parsed.get("title") or "").strip() or meta.title
        description = str(parsed.get("description") or "").strip() or meta.description
        tags = [str(t).strip().lstrip("#") for t in (parsed.get("tags") or []) if str(t).strip()]
        hashtags = [str(h).strip() for h in (parsed.get("hashtags") or []) if str(h).strip()]
        hashtags = [h if h.startswith("#") else "#" + h for h in hashtags]
        return (
            Metadata(title=title, description=description, tags=tags or meta.tags, hashtags=hashtags or meta.hashtags, source="llm"),
            [],
        )
    except Exception as exc:  # noqa: BLE001 - deliberate fallback to deterministic metadata
        return meta, [f"llm metadata failed ({type(exc).__name__}: {exc}); kept deterministic metadata"]
    finally:
        if owned:
            client.close()
