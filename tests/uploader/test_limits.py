from types import SimpleNamespace

import pytest

from flow_upload.limits import (
    AS_OF,
    LIMITS,
    PLATFORMS,
    QUOTAS,
    TIKTOK_TITLE_MAX_UTF16_UNITS,
    quota_table,
    validate,
    validate_text,
    validate_video,
)
from flow_upload.metadata import Metadata, RenderedMeta, render
from flow_upload.config import UploaderConfig


def probe(width=1080, height=1920, duration=30.0, size=5_000_000, fmt="mp4", audio_rate=48000, bitrate=2_000_000, has_audio=True):
    return SimpleNamespace(
        width=width,
        height=1920 if height is None else height,
        duration=duration,
        size_bytes=size,
        format_name=fmt,
        audio_sample_rate=audio_rate,
        bitrate=bitrate,
        has_audio=has_audio,
        video_codec="h264",
        audio_codec="aac" if has_audio else "",
    )


def rendered(**kw):
    base = dict(
        title="A nice title",
        description="A description",
        tags=["a", "b"],
        hashtags=["#a"],
        caption="A description",
        privacy="private",
        ai_disclosure=True,
    )
    base.update(kw)
    return RenderedMeta(platform="youtube", **base)


def test_limits_are_the_approved_numbers():
    assert LIMITS["youtube"].max_duration == 180
    assert LIMITS["facebook"].max_duration == 90
    assert LIMITS["instagram"].max_duration == 900
    assert LIMITS["tiktok"].max_duration == 600
    assert LIMITS["youtube"].max_duration_longform == 12 * 3600
    assert LIMITS["facebook"].max_duration_longform == 90  # Reels endpoint has no long-form
    assert LIMITS["youtube"].daily_cap == 100
    assert LIMITS["facebook"].daily_cap == 30
    assert LIMITS["instagram"].daily_cap == 50
    assert LIMITS["tiktok"].daily_cap == 15
    assert set(LIMITS) == set(PLATFORMS)


def test_youtube_quota_rule_and_historical_note():
    q = QUOTAS["youtube"]
    assert "100 calls/day" in q.rule
    assert "1 call" in q.rule
    assert "thumbnails.set" in q.rule and "50 units" in q.rule and "10,000" in q.rule
    assert "1,600" in q.historical
    assert q.source == "https://developers.google.com/youtube/v3/determine_quota_cost"
    assert q.as_of == AS_OF == "2026-12"


def test_quota_table_rows_have_sources_and_dates():
    rows = quota_table()
    assert [r["platform"] for r in rows] == list(PLATFORMS)
    for r in rows:
        assert r["source"].startswith("https://")
        assert r["as_of"] == "2026-12"
        assert r["daily_cap"] == LIMITS[r["platform"]].daily_cap


def test_video_validation_accepts_compliant_vertical_clip():
    p = probe(width=1080, height=1920, duration=30.0)
    for platform in PLATFORMS:
        assert validate_video(platform, p) == []


@pytest.mark.parametrize(
    "platform,duration,expected_code",
    [
        ("youtube", 200.0, "too_long"),
        ("facebook", 91.0, "too_long"),
        ("instagram", 901.0, "too_long"),
        ("tiktok", 601.0, "too_long"),
        ("facebook", 2.0, "too_short"),
        ("tiktok", 2.0, "too_short"),
        ("youtube", 0.5, "too_short"),
    ],
)
def test_duration_limits(platform, duration, expected_code):
    v = validate_video(platform, probe(duration=duration))
    assert any(x.code == expected_code for x in v), [x.to_dict() for x in v]


def test_aspect_rules():
    horiz = probe(width=1280, height=720, duration=30.0)
    assert any(v.code == "aspect_not_allowed" for v in validate_video("youtube", horiz))
    assert any(v.code == "aspect_not_allowed" for v in validate_video("facebook", horiz))
    assert any(v.code == "aspect_not_allowed" for v in validate_video("instagram", horiz))
    assert any(v.code == "aspect_not_allowed" for v in validate_video("tiktok", horiz))
    # square is OK for YouTube Shorts but not for IG/FB/TikTok Reels
    sq = probe(width=1080, height=1080, duration=30.0)
    assert validate_video("youtube", sq) == []
    assert any(v.code == "aspect_not_allowed" for v in validate_video("instagram", sq))


def test_longform_only_relaxes_youtube():
    p = probe(width=1920, height=1080, duration=600.0)
    # without longform a 600 s horizontal clip is not a Short
    codes = {v.code for v in validate_video("youtube", p, longform=False)}
    assert {"too_long", "aspect_not_allowed"} <= codes
    assert validate_video("youtube", p, longform=True) == [], "long-form YouTube accepts horizontal"
    fb = validate_video("facebook", probe(duration=120.0), longform=True)
    assert any(v.code == "too_long" and "90" in v.message for v in fb)
    assert validate_video("facebook", probe(duration=120.0), longform=True) is not None


def test_min_dimensions_format_size_and_audio_limits():
    small = probe(width=320, height=300, duration=30.0)
    codes = {v.code for v in validate_video("instagram", small)}
    assert "too_small" in codes and "aspect_not_allowed" in codes
    badfmt = probe(fmt="avi", duration=30.0)
    assert any(v.code == "format_not_allowed" for v in validate_video("facebook", badfmt))
    huge = probe(size=301 * 1024 * 1024, duration=30.0)
    assert any(v.code == "too_large" for v in validate_video("instagram", huge))
    hi_rate = probe(audio_rate=96000, duration=30.0)
    assert any(v.code == "audio_sample_rate" for v in validate_video("instagram", hi_rate))
    hi_bitrate = probe(bitrate=30_000_000, duration=30.0)
    assert any(v.code == "bitrate_too_high" for v in validate_video("instagram", hi_bitrate))


# --- text limits ---------------------------------------------------------------


def test_youtube_title_limits_and_forbidden_chars():
    v = validate_text("youtube", rendered(title="x" * 101))
    assert any(x.code == "title_too_long" for x in v)
    v = validate_text("youtube", rendered(title="A <script> & title"))
    assert any(x.code == "title_forbidden_char" for x in v)
    assert validate_text("youtube", rendered(title="Short title")) == []


def test_youtube_description_bytes_and_tags_chars():
    # 4999 ASCII bytes + a 4-byte emoji pushes it over 5000 bytes even though chars < 5000
    desc = "a" * 4999 + "😀"
    assert len(desc) == 5000 and len(desc.encode("utf-8")) == 5003
    v = validate_text("youtube", rendered(description=desc))
    assert any(x.code == "description_too_long" for x in v)
    ok_desc = "é" * 2500  # 5000 UTF-8 bytes exactly
    assert validate_text("youtube", rendered(description=ok_desc)) == []
    tags = ["t" * 20 for _ in range(30)]
    v = validate_text("youtube", rendered(tags=tags))
    assert any(x.code == "tags_too_long" for x in v)


def test_instagram_caption_chars_and_hashtag_count():
    v = validate_text("instagram", rendered(caption="c" * 2201))
    assert any(x.code == "caption_too_long" for x in v)
    assert validate_text("instagram", rendered(caption="c" * 2200)) == []
    many = [f"#h{i}" for i in range(31)]
    v = validate_text("instagram", rendered(hashtags=many))
    assert any(x.code == "too_many_hashtags" for x in v)
    assert validate_text("instagram", rendered(hashtags=many[:30], caption="ok")) == []


def test_tiktok_title_counts_utf16_units():
    emoji = "😀"  # 2 UTF-16 units
    title = emoji * (TIKTOK_TITLE_MAX_UTF16_UNITS // 2 + 1)
    v = validate_text("tiktok", rendered(title=title))
    assert any(x.code == "title_too_long" for x in v)
    ok_title = emoji * (TIKTOK_TITLE_MAX_UTF16_UNITS // 2)
    assert validate_text("tiktok", rendered(title=ok_title)) == []


def test_validate_combines_video_and_text():
    cfg = UploaderConfig().validate()
    meta = Metadata(title="Hello world", description="Body text", tags=["a"], hashtags=["#a"])
    r = render("youtube", meta, cfg)
    assert validate("youtube", probe(width=1080, height=1920, duration=10.0), r) == []
    bad = probe(width=1280, height=720, duration=400.0)
    codes = {v.code for v in validate("youtube", bad, r)}
    assert {"aspect_not_allowed", "too_long"} <= codes


def test_unknown_platform_raises():
    with pytest.raises(ValueError):
        validate("myspace", probe())
