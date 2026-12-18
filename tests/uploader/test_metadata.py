import json
from pathlib import Path

import httpx
import pytest

from flow_upload.config import UploaderConfig
from flow_upload.limits import LIMITS, TIKTOK_TITLE_MAX_UTF16_UNITS, validate_text
from flow_upload.metadata import (
    Metadata,
    build_metadata,
    humanize_stem,
    load_context,
    refine_metadata_llm,
    render,
    truncate_utf16,
    truncate_utf8,
    utf16_units,
)


def test_truncate_utf8_never_splits_a_code_point():
    text = "a" * 10 + "😀" * 10
    cut = truncate_utf8(text, 12)  # 10 ASCII + 2 bytes of the first emoji
    assert cut == "a" * 10
    assert len(cut.encode("utf-8")) <= 12
    assert truncate_utf8("abc", 10) == "abc"


def test_truncate_utf16_counts_surrogate_pairs():
    assert utf16_units("😀") == 2
    assert utf16_units("abc") == 3
    t = truncate_utf16("ab😀cd", 4)
    assert t == "ab😀"
    assert utf16_units(t) == 4


def test_build_metadata_is_deterministic(tmp_path):
    video = tmp_path / "the_lantern_keeper_of_wren_hollow.mp4"
    video.write_bytes(b"x")
    cfg = UploaderConfig().validate()
    a = build_metadata(video, cfg=cfg)
    b = build_metadata(video, cfg=cfg)
    assert a == b
    assert json.dumps(a.__dict__, sort_keys=True) == json.dumps(b.__dict__, sort_keys=True)
    assert a.title == "The lantern keeper of wren hollow"
    assert a.tags[:3] == ["story", "ai", "shorts"]
    assert a.hashtags == ["#story", "#ai", "#shorts"]


def test_context_from_scenes_json(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "scenes.json").write_text(
        json.dumps(
            {
                "title": "The Lantern Keeper of Wren Hollow",
                "scenes": [{"text": "Every evening old Mara climbed the tower."}, {"text": "One night the lantern died."}],
            }
        )
    )
    video = tmp_path / "final.mp4"
    video.write_bytes(b"x")
    ctx = load_context(video)
    assert ctx.title == "The Lantern Keeper of Wren Hollow"
    assert "climbed the tower" in ctx.story and "lantern died" in ctx.story
    meta = build_metadata(video, cfg=UploaderConfig().validate())
    assert meta.title == "The Lantern Keeper of Wren Hollow"
    assert "Every evening old Mara" in meta.description
    assert meta.tags[:3] == ["story", "ai", "shorts"]
    assert "lantern" in meta.tags or "keeper" in meta.tags


def test_context_from_story_txt_title_line(tmp_path):
    (tmp_path / "story.txt").write_text("My Story Title\n\nOnce upon a time. It ended well.\n")
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"x")
    ctx = load_context(video)
    assert ctx.title == "My Story Title"
    assert ctx.story == "Once upon a time. It ended well."


def test_overrides_win(tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"x")
    (tmp_path / "scenes.json").write_text(json.dumps({"title": "Context title", "scenes": [{"text": "story body"}]}))
    meta = build_metadata(
        video,
        title="Override title",
        description="Override description",
        tags="alpha, beta",
        hashtags="one, #two",
        cfg=UploaderConfig().validate(),
    )
    assert meta.title == "Override title"
    assert meta.description == "Override description"
    assert meta.tags[:2] == ["alpha", "beta"]
    assert meta.hashtags == ["#one", "#two", "#story", "#ai", "#shorts"]
    assert meta.source == "deterministic"


def test_render_youtube_truncates_to_limits():
    cfg = UploaderConfig().validate()
    meta = Metadata(
        title="<b>" + "A very long title " * 12 + "</b>",
        description="é" * 4000 + " " + "x" * 3000,
        tags=["tag" * 30] * 12,
        hashtags=["#a", "#b", "#c"],
    )
    r = render("youtube", meta, cfg, privacy="public")
    lim = LIMITS["youtube"]
    assert len(r.title) <= lim.title_max_chars
    assert "<" not in r.title and ">" not in r.title
    assert len(r.description.encode("utf-8")) <= lim.description_max_bytes
    assert len(",".join(r.tags)) <= lim.tags_max_chars
    assert r.privacy == "public"
    assert r.ai_disclosure is True
    assert validate_text("youtube", r) == []


def test_render_instagram_caption_and_hashtags():
    cfg = UploaderConfig().validate()
    meta = Metadata(title="Reel title", description="Sentence. " * 400, tags=[], hashtags=[f"#h{i}" for i in range(40)])
    r = render("instagram", meta, cfg)
    assert len(r.caption) <= LIMITS["instagram"].caption_max_chars
    assert len(r.hashtags) <= LIMITS["instagram"].hashtags_max
    assert "#h0" in r.caption
    assert validate_text("instagram", r) == []
    assert any("always public" in n for n in r.notes)


def test_render_tiktok_title_utf16_limit_and_hashtags():
    cfg = UploaderConfig().validate()
    meta = Metadata(title="😀" * 2000, description="x", tags=[], hashtags=["#story", "#ai"])
    r = render("tiktok", meta, cfg, privacy="private")
    assert utf16_units(r.title) <= TIKTOK_TITLE_MAX_UTF16_UNITS
    assert r.privacy == "SELF_ONLY"
    assert "#story" in r.title
    assert validate_text("tiktok", r) == []


def test_render_part_suffix_fits_youtube_title():
    cfg = UploaderConfig().validate()
    meta = Metadata(title="T" * 150, description="d", tags=[], hashtags=[])
    r = render("youtube", meta, cfg, part_index=2, part_count=3)
    assert r.title.endswith(" (part 2/3)")
    assert len(r.title) <= 100
    assert r.part_index == 2 and r.part_count == 3


def test_privacy_mapping_per_platform():
    cfg = UploaderConfig().validate()
    meta = Metadata(title="T", description="D", tags=[], hashtags=[])
    assert render("youtube", meta, cfg, privacy="public").privacy == "public"
    assert render("youtube", meta, cfg, privacy="unlisted").privacy == "unlisted"
    assert render("facebook", meta, cfg, privacy="public").privacy == "PUBLISHED"
    assert render("facebook", meta, cfg, privacy="private").privacy == "DRAFT"
    assert render("tiktok", meta, cfg, privacy="public").privacy == "PUBLIC_TO_EVERYONE"
    assert render("tiktok", meta, cfg, privacy="private").privacy == "SELF_ONLY"
    assert render("tiktok", meta, cfg, privacy="unlisted").privacy == "SELF_ONLY"
    assert render("instagram", meta, cfg, privacy="private").privacy == "PUBLIC"


def test_ai_disclosure_flag_is_configurable():
    cfg = UploaderConfig(ai_disclosure=False).validate()
    meta = Metadata(title="T", description="D", tags=[], hashtags=[])
    assert render("youtube", meta, cfg).ai_disclosure is False
    cfg2 = UploaderConfig().validate()
    assert render("youtube", meta, cfg2).ai_disclosure is True
    assert render("tiktok", meta, cfg2).ai_disclosure is True


# --- optional LLM adapter ------------------------------------------------------


def test_llm_disabled_by_default_makes_no_request():
    called = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        called["n"] += 1
        return httpx.Response(500)

    cfg = UploaderConfig().validate()
    assert cfg.llm.enabled is False
    meta = Metadata(title="T", description="D", tags=["a"], hashtags=["#a"])
    client = httpx.Client(transport=httpx.MockTransport(handler))
    out, warnings = refine_metadata_llm(meta, cfg, client=client)
    assert out is meta and warnings == [] and called["n"] == 0


def test_llm_enabled_parses_openai_compatible_response():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        body = json.loads(request.read())
        seen["model"] = body["model"]
        content = {"title": "Punchy title", "description": "Short desc.", "tags": ["story", "lantern"], "hashtags": ["#story", "#lantern"]}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(content)}}]})

    cfg = UploaderConfig().validate()
    cfg.llm.enabled = True
    cfg.llm.base_url = "http://llm.local/v1"
    meta = Metadata(title="Old", description="Old desc", tags=["a"], hashtags=["#a"])
    client = httpx.Client(transport=httpx.MockTransport(handler))
    out, warnings = refine_metadata_llm(meta, cfg, client=client, env={"OPENAI_API_KEY": "sk-test"})
    assert warnings == []
    assert out.source == "llm"
    assert out.title == "Punchy title" and out.tags == ["story", "lantern"] and out.hashtags == ["#story", "#lantern"]
    assert seen["url"] == "http://llm.local/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-test"
    assert seen["model"] == "llama3.1"


def test_llm_failure_falls_back_to_deterministic_with_warning():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="model loading")

    cfg = UploaderConfig().validate()
    cfg.llm.enabled = True
    meta = Metadata(title="Keep me", description="Keep desc", tags=["a"], hashtags=["#a"])
    client = httpx.Client(transport=httpx.MockTransport(handler))
    out, warnings = refine_metadata_llm(meta, cfg, client=client, env={})
    assert out is meta and out.title == "Keep me"
    assert warnings and "llm metadata failed" in warnings[0]


def test_humanize_stem():
    assert humanize_stem("the_lantern-keeper_001") == "The lantern keeper 001"
