"""Platform constraints and quota notes — the single place where platform numbers live.

Every number carries its source URL and the date it was checked ("as of Dec 2026").
Quota rules change; if a platform updates its docs, edit this file only.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

AS_OF = "2026-12"
PLATFORMS: tuple[str, ...] = ("youtube", "facebook", "instagram", "tiktok")

HORIZONTAL = "16:9"
VERTICAL = "9:16"
SQUARE_OR_VERTICAL = "vertical_or_square"
ANY_ASPECT = "any"

SQUARE_OR_VERTICAL_MAX = 180      # YouTube Shorts: square/vertical, <= 3 min (since 2024-10-15)
FBMeta_MAX_DURATION = 90          # Facebook Reels: 3-90 s
IG_MAX_DURATION = 900             # Instagram Reels: 3 s - 15 min
TIKTOK_MAX_DURATION = 600         # TikTok: 3 s - 10 min (also capped by creator max_video_post_duration_sec)


@dataclass(frozen=True)
class PlatformLimits:
    platform: str
    label: str
    min_duration: float
    max_duration: float            # short-form / default (also the prepare split target)
    max_duration_longform: float   # maximum when --longform is used
    aspect: str                    # VERTICAL | 9:16 | vertical_or_square | any  (short-form rule)
    min_width: int
    min_height: int
    max_bytes: int
    formats: tuple[str, ...]
    max_audio_sample_rate: int | None
    max_bitrate: int | None        # bits/s
    title_max_chars: int | None
    title_forbidden_chars: str
    description_max_bytes: int | None
    tags_max_chars: int | None
    caption_max_chars: int | None
    hashtags_max: int | None
    daily_cap: int | None
    daily_cap_note: str
    source: str


LIMITS: dict[str, PlatformLimits] = {
    "youtube": PlatformLimits(
        platform="youtube",
        label="YouTube Shorts",
        min_duration=1.0,
        max_duration=180.0,
        max_duration_longform=12 * 3600.0,
        aspect=SQUARE_OR_VERTICAL,
        min_width=540,
        min_height=540,
        max_bytes=128 * 1024**3,
        formats=("mp4", "mov", "webm", "m4v"),
        max_audio_sample_rate=None,
        max_bitrate=None,
        title_max_chars=100,
        title_forbidden_chars="<>",
        description_max_bytes=5000,
        tags_max_chars=500,
        caption_max_chars=None,
        hashtags_max=None,
        daily_cap=100,
        daily_cap_note="videos.insert = 1 call from its own 100 calls/day (+100/min) bucket per project",
        source="https://developers.google.com/youtube/v3/determine_quota_cost",
    ),
    "facebook": PlatformLimits(
        platform="facebook",
        label="Facebook Reels",
        min_duration=3.0,
        max_duration=float(FBMeta_MAX_DURATION),
        max_duration_longform=float(FBMeta_MAX_DURATION),  # Reels only — no long-form on this endpoint
        aspect=VERTICAL,
        min_width=540,
        min_height=960,
        max_bytes=4 * 1024**3,
        formats=("mp4", "mov"),
        max_audio_sample_rate=48000,
        max_bitrate=None,
        title_max_chars=None,
        title_forbidden_chars="",
        description_max_bytes=None,
        tags_max_chars=None,
        caption_max_chars=None,
        hashtags_max=None,
        daily_cap=30,
        daily_cap_note="~30 Reels posts / 24 h per Page (Meta Reels Publishing API guide)",
        source="https://developers.facebook.com/docs/video-api/guides/reels-publishing",
    ),
    "instagram": PlatformLimits(
        platform="instagram",
        label="Instagram Reels",
        min_duration=3.0,
        max_duration=float(IG_MAX_DURATION),
        max_duration_longform=float(IG_MAX_DURATION),
        aspect=VERTICAL,
        min_width=540,
        min_height=960,
        max_bytes=300 * 1024 * 1024,
        formats=("mp4", "mov"),
        max_audio_sample_rate=48000,
        max_bitrate=25_000_000,
        title_max_chars=None,
        title_forbidden_chars="",
        description_max_bytes=None,
        tags_max_chars=None,
        caption_max_chars=2200,
        hashtags_max=30,
        daily_cap=50,
        daily_cap_note="read GET /{ig-id}/content_publishing_limit; docs also mention 100 — conservative default 50 per 24 h",
        source="https://developers.facebook.com/docs/instagram-platform/content-publishing",
    ),
    "tiktok": PlatformLimits(
        platform="tiktok",
        label="TikTok",
        min_duration=3.0,
        max_duration=float(TIKTOK_MAX_DURATION),
        max_duration_longform=float(TIKTOK_MAX_DURATION),
        aspect=VERTICAL,
        min_width=540,
        min_height=960,
        max_bytes=4 * 1024**3,
        formats=("mp4", "mov", "webm"),
        max_audio_sample_rate=None,
        max_bitrate=None,
        title_max_chars=None,
        title_forbidden_chars="",
        description_max_bytes=None,
        tags_max_chars=None,
        caption_max_chars=None,  # title is limited in UTF-16 code units (2200) -> see title_max_utf16_units
        hashtags_max=None,
        daily_cap=15,
        daily_cap_note="~15 posts / 24 h per creator; 6 requests/min/token; unaudited apps: SELF_ONLY, <=5 users/24 h",
        source="https://developers.tiktok.com/doc/content-posting-api-get-started",
    ),
}

TIKTOK_TITLE_MAX_UTF16_UNITS = 2200


@dataclass(frozen=True)
class QuotaNote:
    platform: str
    rule: str
    source: str
    as_of: str = AS_OF
    historical: str = ""


QUOTAS: dict[str, QuotaNote] = {
    "youtube": QuotaNote(
        platform="youtube",
        rule=(
            "YouTube Data API v3: videos.insert costs 1 call from its OWN quota bucket of 100 calls/day "
            "(+100/min). thumbnails.set costs 50 units of the shared 10,000 units/day pool."
        ),
        source="https://developers.google.com/youtube/v3/determine_quota_cost",
        historical=(
            "Historical: before the 2025-12-04 quota-documentation revision an upload was widely quoted as "
            "~1,600 units of the shared 10,000/day pool; since 2026-06-01 uploads use a dedicated bucket."
        ),
    ),
    "facebook": QuotaNote(
        platform="facebook",
        rule="Facebook Reels Publishing API: ~30 posts per 24 h per Page (plus per-app rate limits).",
        source="https://developers.facebook.com/docs/video-api/guides/reels-publishing",
    ),
    "instagram": QuotaNote(
        platform="instagram",
        rule=(
            "Instagram Content Publishing: 50 posts per 24 h per IG user (some docs say 100 — the tool reads "
            "GET /{ig-id}/content_publishing_limit and defaults to the conservative 50). "
            "400 containers per 24 h; a container expires after 24 h."
        ),
        source="https://developers.facebook.com/docs/instagram-platform/content-publishing",
    ),
    "tiktok": QuotaNote(
        platform="tiktok",
        rule=(
            "TikTok Content Posting API: 6 requests/min/token; ~15 posts/24 h per creator; unaudited apps can "
            "only post SELF_ONLY (private) to <=5 users per 24 h (error unaudited_client_can_only_post_to_private_accounts)."
        ),
        source="https://developers.tiktok.com/doc/content-posting-api-reference-direct-post",
    ),
}


@dataclass
class Violation:
    platform: str
    field: str
    code: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {"platform": self.platform, "field": self.field, "code": self.code, "message": self.message}


def aspect_ratio(width: int, height: int) -> float:
    return width / height if height else 0.0


def aspect_ok(platform: str, width: int, height: int, *, longform: bool = False) -> bool:
    lim = LIMITS[platform]
    if longform and platform == "youtube":
        return True  # regular long-form videos can be any aspect
    if lim.aspect == ANY_ASPECT:
        return True
    r = aspect_ratio(width, height)
    if lim.aspect == SQUARE_OR_VERTICAL:
        return r <= 1.0 + 1e-6
    if lim.aspect == VERTICAL:
        return 0.50 <= r <= 0.625  # 9:16 = 0.5625 with tolerance for 4:5-9:16 crops
    return True


def validate_video(platform: str, probe: Any, *, longform: bool = False) -> list[Violation]:
    """Validate a probed video against a platform's limits. Returns [] when compliant."""
    lim = LIMITS[platform]
    out: list[Violation] = []
    dur = float(getattr(probe, "duration", 0.0) or 0.0)
    max_dur = lim.max_duration_longform if longform else lim.max_duration
    if dur < lim.min_duration - 1e-6:
        out.append(Violation(platform, "duration", "too_short", f"{dur:.2f} s < minimum {lim.min_duration:g} s for {lim.label}"))
    if dur > max_dur + 1e-6:
        if longform and lim.max_duration_longform <= lim.max_duration:
            out.append(
                Violation(
                    platform,
                    "duration",
                    "too_long",
                    f"{dur:.2f} s > {lim.max_duration:g} s — {lim.label} has no long-form mode on this endpoint"
                    + ("; split into parts or drop the platform" if platform == "facebook" else ""),
                )
            )
        else:
            out.append(Violation(platform, "duration", "too_long", f"{dur:.2f} s > maximum {max_dur:g} s for {lim.label}"))
    if not aspect_ok(platform, int(probe.width), int(probe.height), longform=longform):
        want = "9:16 vertical" if lim.aspect == VERTICAL else "vertical or square"
        out.append(
            Violation(
                platform,
                "aspect",
                "aspect_not_allowed",
                f"{probe.width}x{probe.height} is not {want} (required by {lim.label}); run `flow-upload prepare`",
            )
        )
    if int(probe.width) < lim.min_width or int(probe.height) < lim.min_height:
        out.append(
            Violation(
                platform,
                "dimensions",
                "too_small",
                f"{probe.width}x{probe.height} < minimum {lim.min_width}x{lim.min_height} for {lim.label}",
            )
        )
    fmt = (getattr(probe, "format_name", "") or "").lower()
    if lim.formats and not any(f in fmt for f in lim.formats):
        out.append(Violation(platform, "format", "format_not_allowed", f"container '{fmt}' not in {lim.formats} for {lim.label}"))
    if lim.max_bytes and int(probe.size_bytes) > lim.max_bytes:
        out.append(
            Violation(
                platform,
                "size",
                "too_large",
                f"{probe.size_bytes / 1e6:.1f} MB > {lim.max_bytes / 1e6:.0f} MB limit for {lim.label}",
            )
        )
    if lim.max_audio_sample_rate and getattr(probe, "audio_sample_rate", None):
        if int(probe.audio_sample_rate) > lim.max_audio_sample_rate:
            out.append(
                Violation(
                    platform,
                    "audio",
                    "audio_sample_rate",
                    f"audio {probe.audio_sample_rate} Hz > {lim.max_audio_sample_rate} Hz for {lim.label}",
                )
            )
    if lim.max_bitrate and getattr(probe, "bitrate", None) and int(probe.bitrate) > lim.max_bitrate:
        out.append(
            Violation(
                platform,
                "bitrate",
                "bitrate_too_high",
                f"{int(probe.bitrate) / 1e6:.1f} Mbps > {lim.max_bitrate / 1e6:.0f} Mbps for {lim.label}",
            )
        )
    return out


def validate_text(platform: str, rendered: Any, *, longform: bool = False) -> list[Violation]:
    """Validate rendered metadata (title/description/tags/caption/hashtags) for a platform."""
    lim = LIMITS[platform]
    out: list[Violation] = []
    title = getattr(rendered, "title", "") or ""
    description = getattr(rendered, "description", "") or ""
    tags = list(getattr(rendered, "tags", []) or [])
    hashtags = list(getattr(rendered, "hashtags", []) or [])
    caption = getattr(rendered, "caption", "") or ""

    if lim.title_max_chars is not None and len(title) > lim.title_max_chars:
        out.append(Violation(platform, "title", "title_too_long", f"title {len(title)} chars > {lim.title_max_chars}"))
    for ch in lim.title_forbidden_chars:
        if ch in title:
            out.append(Violation(platform, "title", "title_forbidden_char", f"title contains {ch!r} which {lim.label} rejects"))
    if lim.description_max_bytes is not None and len(description.encode("utf-8")) > lim.description_max_bytes:
        out.append(
            Violation(
                platform,
                "description",
                "description_too_long",
                f"description {len(description.encode('utf-8'))} UTF-8 bytes > {lim.description_max_bytes}",
            )
        )
    if lim.tags_max_chars is not None:
        joined = ",".join(tags)
        if len(joined) > lim.tags_max_chars:
            out.append(Violation(platform, "tags", "tags_too_long", f"tags (comma-joined) {len(joined)} chars > {lim.tags_max_chars}"))
    if lim.caption_max_chars is not None and len(caption) > lim.caption_max_chars:
        out.append(Violation(platform, "caption", "caption_too_long", f"caption {len(caption)} chars > {lim.caption_max_chars}"))
    if lim.hashtags_max is not None and len(hashtags) > lim.hashtags_max:
        out.append(Violation(platform, "hashtags", "too_many_hashtags", f"{len(hashtags)} hashtags > {lim.hashtags_max}"))
    if platform == "tiktok":
        units = len(title.encode("utf-16-le")) // 2
        if units > TIKTOK_TITLE_MAX_UTF16_UNITS:
            out.append(
                Violation(
                    platform,
                    "title",
                    "title_too_long",
                    f"title {units} UTF-16 units > {TIKTOK_TITLE_MAX_UTF16_UNITS}",
                )
            )
    return out


def validate(platform: str, probe: Any, rendered: Any = None, *, longform: bool = False) -> list[Violation]:
    """Full local validation: video limits + (optionally) rendered metadata limits."""
    if platform not in LIMITS:
        raise ValueError(f"unknown platform: {platform}")
    out = validate_video(platform, probe, longform=longform)
    if rendered is not None:
        out.extend(validate_text(platform, rendered, longform=longform))
    return out


def quota_table() -> list[dict[str, Any]]:
    rows = []
    for p in PLATFORMS:
        lim = LIMITS[p]
        q = QUOTAS[p]
        rows.append(
            {
                "platform": p,
                "label": lim.label,
                "max_duration_seconds": lim.max_duration,
                "max_duration_longform_seconds": lim.max_duration_longform,
                "aspect": lim.aspect,
                "daily_cap": lim.daily_cap,
                "daily_cap_note": lim.daily_cap_note,
                "rule": q.rule,
                "source": q.source,
                "historical": q.historical,
                "as_of": q.as_of,
            }
        )
    return rows


def today() -> str:
    return date.today().isoformat()
