"""Story -> scene plan.

Deterministic splitter (default) produces a byte-for-byte reproducible `scenes.json`.
An optional OpenAI-compatible/Ollama LLM adapter is off by default (`Config.llm.enabled`).
"""

from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path
from typing import Any

import httpx

from .config import Config
from .errors import FlowStoryError, SchemaError

SCHEMA_VERSION = 1

STYLE_BIBLE = (
    "Cinematic painterly realism, consistent characters and palette across shots: "
    "warm golden-hour key light, muted teal shadows, 35mm lens, shallow depth of field, "
    "slow deliberate camera movement, no on-screen text, no captions, no watermarks."
)

_SENTENCE_SPLIT = re.compile(r"[.!?…][\"'”’)\]]*\s+")
_TAIL_WORDS = 10


class LLMPlannerError(FlowStoryError):
    """The optional LLM planner could not produce a usable scene plan."""


def normalize_story(text: str) -> str:
    """Collapse all whitespace runs to single spaces and strip."""
    return re.sub(r"\s+", " ", text or "").strip()


def split_sentences(text: str) -> list[str]:
    text = normalize_story(text)
    if not text:
        return []
    parts: list[str] = []
    start = 0
    for match in _SENTENCE_SPLIT.finditer(text):
        end = match.start() + len(match.group(0).rstrip())
        parts.append(text[start:end].strip())
        start = match.end()
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return [p for p in parts if p]


def _word_count(text: str) -> int:
    return len(text.split())


def tail_words(text: str, n: int = _TAIL_WORDS) -> str:
    words = text.split()
    return " ".join(words[-n:])


def scene_count_for(target_seconds: int, scene_seconds: int) -> int:
    return max(1, round(target_seconds / scene_seconds))


def _ensure_chunks(sentences: list[str], n: int) -> list[str]:
    """Split the longest sentences by words until there are at least `n` chunks."""
    chunks = list(sentences)
    while len(chunks) < n:
        longest = max(range(len(chunks)), key=lambda i: _word_count(chunks[i]))
        words = chunks[longest].split()
        if len(words) < 2:
            break
        half = len(words) // 2
        left, right = " ".join(words[:half]), " ".join(words[half:])
        chunks[longest : longest + 1] = [left, right]
    return chunks


def _partition(chunks: list[str], n: int) -> list[list[str]]:
    """Contiguous, word-balanced partition into exactly min(n, len(chunks)) groups."""
    n = max(1, min(n, len(chunks)))
    total_words = sum(_word_count(c) for c in chunks)
    groups: list[list[str]] = []
    idx = 0
    remaining_words = total_words
    for g in range(n):
        groups_left = n - g
        quota = remaining_words / groups_left
        cur: list[str] = []
        cur_words = 0
        max_take = len(chunks) - idx - (groups_left - 1)
        while max_take > 0:
            w = _word_count(chunks[idx])
            if cur and cur_words + w > quota + w / 2:
                break
            cur.append(chunks[idx])
            cur_words += w
            idx += 1
            max_take -= 1
        if not cur:
            cur = [chunks[idx]]
            cur_words = _word_count(chunks[idx])
            idx += 1
        groups.append(cur)
        remaining_words -= cur_words
    if idx < len(chunks):  # defensive: never drop story text
        groups[-1].extend(chunks[idx:])
    return groups


def plan_scenes(
    story: str,
    *,
    target_seconds: int = 300,
    scene_seconds: int = 8,
    title: str | None = None,
    style_bible: str = STYLE_BIBLE,
    visual_prompts: list[str] | None = None,
) -> dict[str, Any]:
    """Deterministically split `story` into sequential scenes.

    Every scene carries: id, index, text (narration), prompt (Flow text-to-video prompt,
    including the style bible and a continuity reference to the previous scene),
    target_seconds, continuity_ref and prev_scene_tail.
    """
    raw_lines = [line.strip() for line in (story or "").strip().splitlines() if line.strip()]
    if title is None and len(raw_lines) > 1 and len(raw_lines[0]) <= 80 and raw_lines[0][-1] not in ".!?…":
        title = raw_lines[0]
        story = "\n".join(raw_lines[1:])
    text = normalize_story(story)
    if not text:
        raise SchemaError("story text is empty")
    sentences = split_sentences(text)
    n = scene_count_for(target_seconds, scene_seconds)
    chunks = _ensure_chunks(sentences, n)
    groups = _partition(chunks, n)

    derived_title = title or _derive_title(text)
    scenes: list[dict[str, Any]] = []
    prev_tail: str | None = None
    for i, group in enumerate(groups):
        scene_text = normalize_story(" ".join(group))
        continuity_ref = (
            f"Continue seamlessly from the previous shot, which ended with: \"{prev_tail}\"."
            if prev_tail
            else "Opening shot of the story."
        )
        visual = (visual_prompts[i] if visual_prompts and i < len(visual_prompts) else scene_text)
        prompt = (
            f"{style_bible} {continuity_ref} "
            f"Shot {i + 1} of {len(groups)} ({scene_seconds} s, single continuous take): {visual} "
            "Slow, deliberate camera; no on-screen text, captions or watermarks."
        )
        scenes.append(
            {
                "id": f"scene_{i + 1:03d}",
                "index": i,
                "text": scene_text,
                "prompt": prompt,
                "target_seconds": scene_seconds,
                "continuity_ref": continuity_ref,
                "prev_scene_tail": prev_tail,
                "style_bible": style_bible,
            }
        )
        prev_tail = tail_words(scene_text)

    data: dict[str, Any] = {
        "version": SCHEMA_VERSION,
        "title": derived_title,
        "style_bible": style_bible,
        "scenes": scenes,
        "target_seconds": target_seconds,
        "scene_seconds": scene_seconds,
        "planned_seconds": len(scenes) * scene_seconds,
        "planner": "deterministic",
    }
    validate_scenes(data)
    return data


def _derive_title(text: str) -> str:
    first = split_sentences(text)[0]
    words = first.split()
    return " ".join(words[:8]).rstrip(",.;:") + ("…" if len(words) > 8 else "")


def validate_scenes(data: Any, *, require_schema: bool = False) -> None:
    """Raise SchemaError if `data` is not a valid scenes.json document."""
    if not isinstance(data, dict):
        raise SchemaError("scenes.json must be a JSON object")
    for key in ("title", "style_bible", "scenes", "scene_seconds", "target_seconds"):
        if key not in data:
            raise SchemaError(f"scenes.json missing key: {key}")
    scenes = data["scenes"]
    if not isinstance(scenes, list) or not scenes:
        raise SchemaError("scenes must be a non-empty list")
    seen_ids: set[str] = set()
    for i, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            raise SchemaError(f"scene #{i} must be an object")
        for key in ("id", "index", "text", "prompt", "target_seconds"):
            if key not in scene:
                raise SchemaError(f"scene #{i} missing key: {key}")
        if scene["id"] in seen_ids:
            raise SchemaError(f"duplicate scene id: {scene['id']}")
        seen_ids.add(scene["id"])
        if scene["index"] != i:
            raise SchemaError(f"scene {scene['id']} has index {scene['index']}, expected {i}")
        if not isinstance(scene["text"], str) or not scene["text"].strip():
            raise SchemaError(f"scene {scene['id']} has empty text")
        if not isinstance(scene["prompt"], str) or not scene["prompt"].strip():
            raise SchemaError(f"scene {scene['id']} has empty prompt")
        if not isinstance(scene["target_seconds"], (int, float)) or scene["target_seconds"] <= 0:
            raise SchemaError(f"scene {scene['id']} has invalid target_seconds")
        if i > 0:
            prev = scenes[i - 1]
            expected_tail = tail_words(prev["text"])
            tail = scene.get("prev_scene_tail")
            if not tail or tail != expected_tail:
                raise SchemaError(
                    f"scene {scene['id']} prev_scene_tail does not match the end of "
                    f"{prev['id']} (expected {expected_tail!r}, got {tail!r})"
                )
            if expected_tail not in scene["prompt"] or expected_tail not in (scene.get("continuity_ref") or ""):
                raise SchemaError(f"scene {scene['id']} prompt lacks its continuity reference")
    if require_schema and data.get("version") != SCHEMA_VERSION:
        raise SchemaError(f"unsupported scenes schema version: {data.get('version')!r}")


def scenes_summary(data: dict[str, Any]) -> dict[str, Any]:
    scenes = data["scenes"]
    scene_seconds = data["scene_seconds"]
    planned = len(scenes) * scene_seconds
    target = data["target_seconds"]
    return {
        "title": data["title"],
        "scene_count": len(scenes),
        "scene_seconds": scene_seconds,
        "planned_seconds": planned,
        "target_seconds": target,
        "deviation_pct": round((planned - target) / target * 100, 2) if target else 0.0,
        "words_total": sum(_word_count(s["text"]) for s in scenes),
        "planner": data.get("planner", "unknown"),
        "with_continuity_ref": sum(1 for s in scenes if s.get("prev_scene_tail")),
    }


def scenes_digest(data: dict[str, Any]) -> str:
    """Stable digest used by tests and evidence for byte-for-byte reproducibility."""
    import hashlib

    payload = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def write_scenes(data: dict[str, Any], path: str) -> None:
    validate_scenes(data)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


# --------------------------------------------------------------------------- LLM adapter


def _llm_request_payload(story: str, target_seconds: int, scene_seconds: int, n: int, model: str) -> dict[str, Any]:
    system = (
        "You split a story into sequential short-video scenes for a text-to-video model. "
        "Reply ONLY with a JSON object: {\"title\": str, \"scenes\": [{\"text\": str, "
        "\"visual_prompt\": str}]}. Each scene covers consecutive narrative text and the "
        "visual_prompt describes one continuous cinematic shot (no text on screen)."
    )
    user = (
        f"Split the story below into exactly {n} scenes. Each scene is {scene_seconds} seconds "
        f"(total about {target_seconds} seconds). Keep the narration text verbatim and in order; "
        "only split, never rewrite.\n\nSTORY:\n" + normalize_story(story)
    )
    return {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
    }


def plan_scenes_llm(
    story: str,
    cfg: Config,
    *,
    client: httpx.Client | None = None,
    env: dict[str, str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Optional LLM planner (OpenAI-compatible chat completions, e.g. Ollama /v1).

    Returns (scenes_document, warnings). On ANY failure it falls back to the
    deterministic planner and records a warning — a run never dies on the LLM.
    """
    env = env if env is not None else os.environ
    n = scene_count_for(cfg.target_seconds, cfg.scene_seconds)
    owned = client is None
    headers = {"Content-Type": "application/json"}
    api_key = env.get(cfg.llm.api_key_env) if cfg.llm.api_key_env else None
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if owned:
        client = httpx.Client(timeout=cfg.llm.timeout_seconds)
    try:
        url = cfg.llm.base_url.rstrip("/") + "/chat/completions"
        payload = _llm_request_payload(story, cfg.target_seconds, cfg.scene_seconds, n, cfg.llm.model)
        resp = client.post(url, json=payload, headers=headers)
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        raw_scenes = parsed.get("scenes")
        if not isinstance(raw_scenes, list) or not raw_scenes:
            raise LLMPlannerError("LLM response has no scenes")
        texts = [str(s["text"]) for s in raw_scenes]
        visuals = [str(s.get("visual_prompt") or s["text"]) for s in raw_scenes]
        # Re-group into exactly n scenes deterministically if the LLM miscounted.
        if len(texts) != n:
            chunks = [t for t in texts]
            chunks = _ensure_chunks(split_sentences(" ".join(chunks)), n)
            groups = _partition(chunks, n)
            texts = [" ".join(g) for g in groups]
            visuals = texts
        data = plan_scenes(
            " ".join(texts),
            target_seconds=cfg.target_seconds,
            scene_seconds=cfg.scene_seconds,
            title=str(parsed.get("title") or "") or None,
            visual_prompts=visuals,
        )
        data["planner"] = "llm"
        return data, []
    except Exception as exc:  # noqa: BLE001 - deliberate fallback
        fallback = plan_scenes(story, target_seconds=cfg.target_seconds, scene_seconds=cfg.scene_seconds)
        fallback["planner"] = "deterministic_llm_fallback"
        return fallback, [f"llm planner failed ({type(exc).__name__}: {exc}); used deterministic planner"]
    finally:
        if owned:
            client.close()


def count_sentences(text: str) -> int:
    return len(split_sentences(text))


def expected_scene_count(target_seconds: int, scene_seconds: int) -> int:
    return int(math.floor(target_seconds / scene_seconds + 0.5))
