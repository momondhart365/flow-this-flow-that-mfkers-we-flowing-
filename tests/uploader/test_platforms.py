import json
from pathlib import Path

import pytest

from flow_upload import errors
from flow_upload import platforms as platforms_mod
from flow_upload.config import config_from_dict
from flow_upload.errors import (
    AuthError,
    InvalidRequestError,
    PolicyBlockedError,
    QuotaExceededError,
    RateLimitedError,
    TransientError,
)
from flow_upload.platforms import (
    FacebookUploader,
    InstagramUploader,
    TikTokUploader,
    YouTubeUploader,
    make_uploader,
    parse_platforms,
)
from flow_upload.platforms.base import PublishRequest
from flow_upload.platforms import tiktok as tiktok_mod
from flow_upload.auth.store import TokenStore

from .conftest import make_token
from .fakes import FakeGateway


def req(platform: str, video: Path, **kw) -> PublishRequest:
    thumb = kw.pop("thumbnail_path", None)
    base = dict(
        platform=platform,
        profile="default",
        part_index=1,
        part_count=1,
        video_path=str(video),
        title="Lantern Keeper",
        description="A story about a lighthouse.",
        tags=["story", "lantern"],
        hashtags=["#story", "#ai"],
        caption="Lantern Keeper\n\nA story about a lighthouse.\n\n#story #ai",
        privacy="private",
        thumbnail_path=thumb,
        ai_disclosure=True,
    )
    base.update(kw)
    return PublishRequest(**base)


def cfg_for(tmp_path):
    return config_from_dict({"tokens_dir": str(tmp_path / "tokens"), "state_db": str(tmp_path / "q.sqlite")})


# --------------------------------------------------------------------------- YouTube


def yt_gateway(*, upload_status="processed", init_status=200, init_body=None, init_headers=None):
    gw = FakeGateway()
    gw.route(
        "POST",
        "googleapis.com",
        "/upload/youtube/v3/videos",
        lambda cap: init_body
        if init_body is not None
        else (
            init_status,
            {"kind": "youtube#video", "id": "VID123"},
            init_headers or {"Location": "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&upload_id=SESSION1"},
        ),
    )
    gw.route("PUT", "googleapis.com", "/upload/youtube/v3/videos", lambda cap: {"id": "VID123", "status": {"uploadStatus": "uploaded"}})
    gw.route("POST", "googleapis.com", "/upload/youtube/v3/thumbnails/set", lambda cap: {"kind": "youtube#thumbnailSetResponse", "items": [{"default": {}}]})
    gw.route("GET", "googleapis.com", "/youtube/v3/videos", lambda cap: {"items": [{"id": cap.query.get("id"), "status": {"uploadStatus": upload_status, "privacyStatus": "private", "failureReason": "copyright" if upload_status == "failed" else None}}]})
    return gw


def yt_uploader(tmp_path, gw, **kw):
    cfg = cfg_for(tmp_path)
    token = make_token("youtube", access_token="YT-TOKEN", extra={})
    return YouTubeUploader(cfg, token=token, client=gw.client(), **kw)


def test_youtube_publish_request_shape(tmp_path, sample_video):
    gw = yt_gateway()
    up = yt_uploader(tmp_path, gw)
    thumb = tmp_path / "thumb.jpg"
    thumb.write_bytes(b"\xff\xd8\xff\xe0FAKEJPEG")
    r = req("youtube", sample_video, thumbnail_path=str(thumb), privacy="public")
    res = up.publish(r)
    assert res.state == "published" and res.remote_id == "VID123"
    assert res.url == "https://www.youtube.com/shorts/VID123"
    assert res.raw["thumbnail_set"] is True

    posts = gw.requests_for("POST", "googleapis.com", "/upload/youtube/v3/videos")
    assert len(posts) == 1
    init = posts[0]
    assert init.query == {"uploadType": "resumable", "part": "snippet,status"}
    assert init.header("authorization") == "Bearer YT-TOKEN"
    assert init.header("x-upload-content-length") == str(sample_video.stat().st_size)
    assert init.header("x-upload-content-type") == "video/*"
    assert "application/json" in init.header("content-type")
    body = init.json_body
    assert body["snippet"] == {"title": "Lantern Keeper", "description": "A story about a lighthouse.", "categoryId": "22", "tags": ["story", "lantern"]}
    assert body["status"] == {"privacyStatus": "public", "selfDeclaredMadeForKids": False, "containsSyntheticMedia": True}
    assert "publishAt" not in body["status"]

    puts = gw.requests_for("PUT", "googleapis.com", "/upload/youtube/v3/videos")
    assert len(puts) == 1
    assert puts[0].url.startswith("https://www.googleapis.com/upload/youtube/v3/videos")
    assert puts[0].raw_body == sample_video.read_bytes()
    assert puts[0].header("content-type") == "video/mp4"
    assert puts[0].header("content-length") == str(sample_video.stat().st_size)

    th = gw.requests_for("POST", "googleapis.com", "/upload/youtube/v3/thumbnails/set")
    assert len(th) == 1
    assert th[0].query == {"videoId": "VID123", "uploadType": "media"}
    assert th[0].header("content-type") == "image/jpeg"
    assert th[0].raw_body == b"\xff\xd8\xff\xe0FAKEJPEG"
    assert th[0].header("authorization") == "Bearer YT-TOKEN"


def test_youtube_scheduled_uses_private_and_publish_at(tmp_path, sample_video):
    gw = yt_gateway()
    up = yt_uploader(tmp_path, gw)
    r = req("youtube", sample_video, privacy="public", scheduled_at=1700000000)
    up.publish(r)
    body = gw.requests_for("POST", "googleapis.com", "/upload/youtube/v3/videos")[0].json_body
    assert body["status"]["privacyStatus"] == "private"
    assert body["status"]["publishAt"] == "2023-11-14T22:13:20Z"
    assert body["status"]["containsSyntheticMedia"] is True


def test_youtube_ai_disclosure_off(tmp_path, sample_video):
    gw = yt_gateway()
    up = yt_uploader(tmp_path, gw)
    up.publish(req("youtube", sample_video, ai_disclosure=False))
    body = gw.requests_for("POST", "googleapis.com", "/upload/youtube/v3/videos")[0].json_body
    assert body["status"]["containsSyntheticMedia"] is False


def test_youtube_upload_without_thumbnail(tmp_path, sample_video):
    gw = yt_gateway()
    up = yt_uploader(tmp_path, gw)
    res = up.publish(req("youtube", sample_video))
    assert res.state == "published"
    assert gw.count("POST", "/thumbnails/set") == 0


def test_youtube_poll_processed_failed_and_processing(tmp_path):
    gw = yt_gateway(upload_status="processed")
    up = yt_uploader(tmp_path, gw)
    res = up.poll("VID123", None)
    assert res.state == "published" and res.remote_id == "VID123"
    get = gw.requests_for("GET", "googleapis.com", "/youtube/v3/videos")[0]
    assert get.query["id"] == "VID123" and get.query["part"] == "status,processingDetails"

    up_f = yt_uploader(tmp_path, yt_gateway(upload_status="failed"))
    assert up_f.poll("VID123", None).state == "failed"
    up_p = yt_uploader(tmp_path, yt_gateway(upload_status="uploaded"))
    assert up_p.poll("VID123", None).state == "processing"


def test_youtube_errors_mapping(tmp_path, sample_video):
    def make(handler):
        gw = FakeGateway()
        gw.route("POST", "googleapis.com", "/upload/youtube/v3/videos", handler)
        return yt_uploader(tmp_path, gw)

    with pytest.raises(AuthError):
        make(lambda cap: (401, {"error": {"code": 401, "message": "Invalid Credentials"}})).publish(req("youtube", sample_video))
    with pytest.raises(QuotaExceededError):
        make(lambda cap: (403, {"error": {"code": 403, "message": "quotaExceeded", "errors": [{"reason": "quotaExceeded"}]}})).publish(req("youtube", sample_video))
    rl = None
    with pytest.raises(RateLimitedError) as exc:
        make(lambda cap: (429, {"error": {"message": "Too many requests"}}, {"Retry-After": "30"})).publish(req("youtube", sample_video))
    rl = exc.value
    assert rl.retry_after == 30.0 and rl.retryable is True
    with pytest.raises(TransientError):
        make(lambda cap: (503, {"error": {"message": "backend error"}})).publish(req("youtube", sample_video))


def test_youtube_missing_location_header_is_transient(tmp_path, sample_video):
    gw = FakeGateway()
    gw.route("POST", "googleapis.com", "/upload/youtube/v3/videos", lambda cap: {"id": "VID123"})
    up = yt_uploader(tmp_path, gw)
    with pytest.raises(TransientError, match="Location"):
        up.publish(req("youtube", sample_video))


def test_youtube_requires_token(tmp_path, sample_video):
    cfg = cfg_for(tmp_path)
    up = YouTubeUploader(cfg, token=None, client=FakeGateway().client())
    with pytest.raises(AuthError, match="no stored token"):
        up.publish(req("youtube", sample_video))


# --------------------------------------------------------------------------- Facebook


def fb_gateway(*, status="ready", finish_ok=True):
    gw = FakeGateway()

    def reels(cap):
        assert cap.form_body is not None
        if cap.form_body.get("upload_phase") == "start":
            return {"video_id": "FBVID1", "upload_url": "https://rupload.facebook.com/video-upload/v21.0/FBVID1"}
        assert cap.form_body.get("upload_phase") == "finish"
        return {"success": finish_ok}

    gw.route("POST", "graph.facebook.com", "/v21.0/PAGE-1/video_reels", reels)
    gw.route("POST", "rupload.facebook.com", "/video-upload/v21.0/FBVID1", lambda cap: {"success": True})
    gw.route("GET", "graph.facebook.com", "/v21.0/FBVID1", lambda cap: {"id": "FBVID1", "status": {"video_status": status}})
    return gw


def fb_uploader(tmp_path, gw):
    cfg = cfg_for(tmp_path)
    token = make_token("meta", access_token="PAGE-TOKEN", extra={"page_id": "PAGE-1", "ig_user_id": "IG-1"})
    return FacebookUploader(cfg, token=token, client=gw.client())


def test_facebook_publish_start_upload_finish(tmp_path, sample_video):
    gw = fb_gateway()
    up = fb_uploader(tmp_path, gw)
    res = up.publish(req("facebook", sample_video, privacy="PUBLISHED", title="FB title", description="FB desc #story"))
    assert res.state == "published" and res.remote_id == "FBVID1" and res.detail == "published"
    assert res.url == "https://www.facebook.com/reels/FBVID1/"

    rq = gw.requests
    assert [(r.method, r.host, r.path) for r in rq] == [
        ("POST", "graph.facebook.com", "/v21.0/PAGE-1/video_reels"),
        ("POST", "rupload.facebook.com", "/video-upload/v21.0/FBVID1"),
        ("POST", "graph.facebook.com", "/v21.0/PAGE-1/video_reels"),
    ]
    start = rq[0].form_body
    assert start["upload_phase"] == "start" and start["access_token"] == "PAGE-TOKEN"
    up_req = rq[1]
    assert up_req.header("authorization") == "OAuth PAGE-TOKEN"
    assert up_req.header("offset") == "0"
    assert up_req.header("file_size") == str(sample_video.stat().st_size)
    assert up_req.header("content-type") == "application/octet-stream"
    assert up_req.raw_body == sample_video.read_bytes()
    fin = rq[2].form_body
    assert fin["upload_phase"] == "finish" and fin["video_id"] == "FBVID1"
    assert fin["video_state"] == "PUBLISHED"
    assert fin["description"] == "FB desc #story" and fin["title"] == "FB title"
    assert "scheduled_publish_time" not in fin


def test_facebook_scheduled_and_draft_states(tmp_path, sample_video):
    gw = fb_gateway()
    up = fb_uploader(tmp_path, gw)
    res = up.publish(req("facebook", sample_video, privacy="PUBLISHED", scheduled_at=1700000000))
    fin = gw.requests_for("POST", "graph.facebook.com", "/video_reels")[-1].form_body
    assert fin["video_state"] == "SCHEDULED" and fin["scheduled_publish_time"] == "1700000000"
    assert res.state == "published" and res.detail == "scheduled" and res.url is None

    gw2 = fb_gateway()
    up2 = fb_uploader(tmp_path, gw2)
    res2 = up2.publish(req("facebook", sample_video, privacy="DRAFT"))
    fin2 = gw2.requests_for("POST", "graph.facebook.com", "/video_reels")[-1].form_body
    assert fin2["video_state"] == "DRAFT" and res2.detail == "draft" and res2.url is None


def test_facebook_poll_and_errors(tmp_path, sample_video):
    up = fb_uploader(tmp_path, fb_gateway(status="ready"))
    assert up.poll("FBVID1", None).state == "published"
    assert fb_uploader(tmp_path, fb_gateway(status="processing")).poll("FBVID1", None).state == "processing"
    assert fb_uploader(tmp_path, fb_gateway(status="error")).poll("FBVID1", None).state == "failed"

    gw = FakeGateway()
    gw.route("POST", "graph.facebook.com", "/v21.0/PAGE-1/video_reels", lambda cap: (429, {"error": {"message": "rate limit"}}, {"Retry-After": "60"}))
    with pytest.raises(RateLimitedError) as exc:
        fb_uploader(tmp_path, gw).publish(req("facebook", sample_video))
    assert exc.value.retry_after == 60.0

    gw401 = FakeGateway()
    gw401.route("POST", "graph.facebook.com", "/v21.0/PAGE-1/video_reels", lambda cap: (401, {"error": {"message": "Invalid OAuth access token"}}))
    with pytest.raises(AuthError):
        fb_uploader(tmp_path, gw401).publish(req("facebook", sample_video))


def test_facebook_missing_page_id_raises_auth_error(tmp_path, sample_video):
    cfg = cfg_for(tmp_path)
    up = FacebookUploader(cfg, token=make_token("meta", access_token="PAGE-TOKEN", extra={}), client=FakeGateway().client())
    with pytest.raises(AuthError, match="no Page id"):
        up.publish(req("facebook", sample_video))


# --------------------------------------------------------------------------- Instagram


def ig_gateway(*, statuses=("IN_PROGRESS", "FINISHED")):
    gw = FakeGateway()
    state = {"poll": 0}

    gw.route(
        "POST",
        "graph.facebook.com",
        "/v21.0/IG-1/media",
        lambda cap: {"id": "CONTAINER1", "uri": "https://graph.facebook.com/v21.0/IG-1/media_upload?upload_id=UP1"},
    )
    gw.route("POST", "graph.facebook.com", "/v21.0/IG-1/media_upload", lambda cap: {"success": True})

    def container(cap):
        i = min(state["poll"], len(statuses) - 1)
        state["poll"] += 1
        return {"id": "CONTAINER1", "status_code": statuses[i], "status": "ok"}

    gw.route("GET", "graph.facebook.com", "/v21.0/CONTAINER1", container)
    gw.route("POST", "graph.facebook.com", "/v21.0/IG-1/media_publish", lambda cap: {"id": "IGMEDIA1"})
    gw.route("GET", "graph.facebook.com", "/v21.0/IG-1/content_publishing_limit", lambda cap: {"data": [{"quota_usage": 2, "config": {"quota_total": 50, "quota_duration": 86400}}]})
    return gw


def ig_uploader(tmp_path, gw):
    cfg = cfg_for(tmp_path)
    token = make_token("meta", access_token="PAGE-TOKEN", extra={"page_id": "PAGE-1", "ig_user_id": "IG-1"})
    return InstagramUploader(cfg, token=token, client=gw.client())


def test_instagram_create_container_upload_poll_publish(tmp_path, sample_video):
    gw = ig_gateway()
    up = ig_uploader(tmp_path, gw)
    res = up.publish(req("instagram", sample_video, thumb_offset_ms=2000))
    assert res.state == "processing" and res.remote_id == "CONTAINER1"

    created = gw.requests_for("POST", "graph.facebook.com", "/v21.0/IG-1/media")[0]
    assert created.form_body["media_type"] == "REELS"
    assert created.form_body["upload_type"] == "resumable"
    assert created.form_body["caption"].startswith("Lantern Keeper")
    assert created.form_body["thumb_offset"] == "2000"
    assert created.form_body["access_token"] == "PAGE-TOKEN"
    up_req = gw.requests_for("POST", "graph.facebook.com", "/v21.0/IG-1/media_upload")[0]
    assert up_req.header("authorization") == "OAuth PAGE-TOKEN"
    assert up_req.header("offset") == "0"
    assert up_req.header("file_size") == str(sample_video.stat().st_size)
    assert up_req.raw_body == sample_video.read_bytes()

    p1 = up.poll("CONTAINER1", None)
    assert p1.state == "processing" and p1.detail == "IN_PROGRESS"
    p2 = up.poll("CONTAINER1", None)
    assert p2.state == "published" and p2.remote_id == "IGMEDIA1"
    assert p2.url == "https://www.instagram.com/reel/IGMEDIA1/"
    pub = gw.requests_for("POST", "graph.facebook.com", "/v21.0/IG-1/media_publish")[0]
    assert pub.form_body == {"creation_id": "CONTAINER1", "access_token": "PAGE-TOKEN"}
    # polling again never re-publishes (we only call media_publish once)
    assert gw.count("POST", "/media_publish") == 1


def test_instagram_poll_error_expired_and_limit_endpoint(tmp_path):
    up = ig_uploader(tmp_path, ig_gateway(statuses=("ERROR",)))
    r = up.poll("CONTAINER1", None)
    assert r.state == "failed"
    up2 = ig_uploader(tmp_path, ig_gateway(statuses=("EXPIRED",)))
    assert up2.poll("CONTAINER1", None).state == "failed"
    gw = ig_gateway()
    lim = ig_uploader(tmp_path, gw).publishing_limit()
    assert lim["data"][0]["quota_usage"] == 2
    req_ = gw.requests_for("GET", "graph.facebook.com", "/content_publishing_limit")[0]
    assert req_.query == {"fields": "config,quota_usage", "access_token": "PAGE-TOKEN"}


def test_instagram_missing_professional_account_raises(tmp_path, sample_video):
    cfg = cfg_for(tmp_path)
    up = InstagramUploader(cfg, token=make_token("meta", access_token="PAGE-TOKEN", extra={"page_id": "PAGE-1"}), client=FakeGateway().client())
    with pytest.raises(AuthError, match="no linked Instagram professional account"):
        up.publish(req("instagram", sample_video))


# --------------------------------------------------------------------------- TikTok


def tt_gateway(*, init_error=None, status="PROCESSING_DOWNLOAD", max_duration=600):
    gw = FakeGateway()
    gw.route(
        "POST",
        "open.tiktokapis.com",
        "/v2/post/publish/creator_info/query/",
        lambda cap: {"data": {"creator_username": "creator", "max_video_post_duration_sec": max_duration, "privacy_level_options": ["SELF_ONLY", "PUBLIC_TO_EVERYONE"]}, "error": {"code": "ok", "message": ""}},
    )
    gw.route(
        "POST",
        "open.tiktokapis.com",
        "/v2/post/publish/video/init/",
        lambda cap: {"data": {"publish_id": "PUB1", "upload_url": "https://open.tiktokapis.com/v2/post/publish/video/upload/?upload_id=U1"}, "error": init_error or {"code": "ok", "message": ""}},
    )
    gw.route("PUT", "open.tiktokapis.com", "/v2/post/publish/video/upload/*", lambda cap: (201, {"ok": True}))
    gw.route(
        "POST",
        "open.tiktokapis.com",
        "/v2/post/publish/status/fetch/",
        lambda cap: {"data": {"status": status, "publicly_available_post_id": [12345] if status == "PUBLISH_COMPLETE" else [], "fail_reason": "spam_risk" if status == "FAILED" else None}, "error": {"code": "ok", "message": ""}},
    )
    return gw


def tt_uploader(tmp_path, gw):
    cfg = cfg_for(tmp_path)
    token = make_token("tiktok", access_token="TT-TOKEN", extra={"open_id": "OPEN-1"})
    return TikTokUploader(cfg, token=token, client=gw.client())


def test_tiktok_creator_info_init_and_single_chunk_upload(tmp_path, sample_video):
    gw = tt_gateway()
    up = tt_uploader(tmp_path, gw)
    size = sample_video.stat().st_size
    res = up.publish(req("tiktok", sample_video, title="Lantern Keeper #story #ai", privacy="SELF_ONLY", thumb_offset_ms=1500))
    assert res.state == "processing" and res.remote_id == "PUB1"

    info = gw.requests_for("POST", "open.tiktokapis.com", "/creator_info/query/")[0]
    assert info.json_body == {} and info.header("authorization") == "Bearer TT-TOKEN"
    assert "application/json" in info.header("content-type")
    init = gw.requests_for("POST", "open.tiktokapis.com", "/video/init/")[0]
    body = init.json_body
    assert body["post_info"] == {
        "title": "Lantern Keeper #story #ai",
        "privacy_level": "SELF_ONLY",
        "disable_duet": False,
        "disable_comment": False,
        "disable_stitch": False,
        "video_cover_timestamp_ms": 1500,
        "is_aigc": True,
    }
    assert body["source_info"] == {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": size, "total_chunk_count": 1}
    puts = gw.requests_for("PUT", "open.tiktokapis.com", "/video/upload/")
    assert len(puts) == 1
    assert puts[0].header("content-range") == f"bytes 0-{size - 1}/{size}"
    assert puts[0].header("content-length") == str(size)
    assert puts[0].header("content-type") == "video/mp4"
    assert puts[0].raw_body == sample_video.read_bytes()


def test_tiktok_multi_chunk_upload_and_poll(tmp_path, sample_video, monkeypatch):
    monkeypatch.setattr(tiktok_mod, "CHUNK_UPPER_BOUND", 3 * tiktok_mod.MB)
    monkeypatch.setattr(tiktok_mod, "DEFAULT_CHUNK", 2 * tiktok_mod.MB)
    big = tmp_path / "big.mp4"
    size = 5 * tiktok_mod.MB
    big.write_bytes(b"\x00" * size)
    plan = tiktok_mod.chunk_plan(size)
    assert [(o, l) for o, l in plan] == [(0, 2 * tiktok_mod.MB), (2 * tiktok_mod.MB, 2 * tiktok_mod.MB), (4 * tiktok_mod.MB, 1 * tiktok_mod.MB)]

    gw = tt_gateway(max_duration=None)  # skip the real ffprobe of the padded file
    up = tt_uploader(tmp_path, gw)
    monkeypatch.setattr(up, "_file_size", lambda p: size)
    res = up.publish(req("tiktok", big, title="Big #ai"))
    assert res.state == "processing"
    init = gw.requests_for("POST", "open.tiktokapis.com", "/video/init/")[0].json_body
    assert init["source_info"] == {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": 2 * tiktok_mod.MB, "total_chunk_count": 3}
    puts = gw.requests_for("PUT", "open.tiktokapis.com", "/video/upload/")
    assert [p.header("content-range") for p in puts] == [
        f"bytes 0-{2 * tiktok_mod.MB - 1}/{size}",
        f"bytes {2 * tiktok_mod.MB}-{4 * tiktok_mod.MB - 1}/{size}",
        f"bytes {4 * tiktok_mod.MB}-{size - 1}/{size}",
    ]
    assert [len(p.raw_body) for p in puts] == [2 * tiktok_mod.MB, 2 * tiktok_mod.MB, 1 * tiktok_mod.MB]

    assert up.poll("PUB1", None).state == "processing"
    gw_done = tt_gateway(status="PUBLISH_COMPLETE")
    done = tt_uploader(tmp_path, gw_done).poll("PUB1", None)
    assert done.state == "published" and done.remote_id == "12345" and "tiktok.com/video/12345" in done.url
    failed = tt_uploader(tmp_path, tt_gateway(status="FAILED")).poll("PUB1", None)
    assert failed.state == "failed" and "spam_risk" in failed.detail


def test_tiktok_unaudited_error_is_policy_blocked_with_remediation(tmp_path, sample_video):
    err = {"code": "unaudited_client_can_only_post_to_private_accounts", "message": "Unaudited client can only post to private accounts"}
    gw = tt_gateway(init_error=err)
    up = tt_uploader(tmp_path, gw)
    with pytest.raises(PolicyBlockedError) as exc:
        up.publish(req("tiktok", sample_video, privacy="PUBLIC_TO_EVERYONE"))
    msg = str(exc.value)
    assert "unaudited_client_can_only_post_to_private_accounts" in msg
    remediation = exc.value.remediation.lower()
    assert "audit" in remediation and "self_only" in remediation
    assert exc.value.code == "policy_blocked"


def test_tiktok_error_taxonomy():
    with pytest.raises(RateLimitedError):
        tiktok_mod.raise_for_tiktok_error({"error": {"code": "rate_limit_exceeded", "message": "slow down"}})
    with pytest.raises(AuthError):
        tiktok_mod.raise_for_tiktok_error({"error": {"code": "access_token_invalid", "message": "bad token"}})
    with pytest.raises(InvalidRequestError):
        tiktok_mod.raise_for_tiktok_error({"error": {"code": "duration_check_failed", "message": "too long"}})
    with pytest.raises(TransientError):
        tiktok_mod.raise_for_tiktok_error({"error": {"code": "internal_error", "message": "oops"}})
    tiktok_mod.raise_for_tiktok_error({"error": {"code": "ok", "message": ""}})  # no raise


def test_tiktok_duration_over_creator_max_is_invalid(tmp_path, sample_video):
    gw = tt_gateway(max_duration=5)
    up = tt_uploader(tmp_path, gw)
    with pytest.raises(InvalidRequestError, match="max_video_post_duration_sec"):
        up.publish(req("tiktok", sample_video))


def test_tiktok_dry_run_warns_when_public(tmp_path, sample_video):
    gw = tt_gateway()
    up = tt_uploader(tmp_path, gw)
    plan = up.dry_run_plan(req("tiktok", sample_video, privacy="PUBLIC_TO_EVERYONE"))
    assert plan["warnings"] and "audited" in plan["warnings"][0].lower()
    assert plan["steps"][0]["url"].endswith("/creator_info/query/")
    assert plan["steps"][-1]["url"].endswith("/status/fetch/")
    assert gw.requests == []  # dry-run sends nothing
    plan_private = up.dry_run_plan(req("tiktok", sample_video, privacy="SELF_ONLY"))
    assert plan_private["warnings"] == []


# --------------------------------------------------------------------------- dry-run plans + registry


def test_dry_run_plans_issue_no_requests(tmp_path, sample_video):
    gw = FakeGateway()
    cfg = cfg_for(tmp_path)
    samples = {
        "youtube": (YouTubeUploader(cfg, token=None, client=gw.client()), make_token("youtube")),
        "facebook": (FacebookUploader(cfg, token=make_token("meta", extra={"page_id": "PAGE-1"}), client=gw.client()), make_token("meta")),
        "instagram": (InstagramUploader(cfg, token=make_token("meta", extra={"ig_user_id": "IG-1"}), client=gw.client()), make_token("meta")),
        "tiktok": (TikTokUploader(cfg, token=None, client=gw.client()), make_token("tiktok")),
    }
    for platform, (up, _) in samples.items():
        plan = up.dry_run_plan(req(platform, sample_video))
        assert plan["platform"] == platform
        assert len(plan["steps"]) >= 2
        assert all({"step", "method", "url"} <= set(s) for s in plan["steps"])
    assert gw.requests == []


def test_make_uploader_registry_and_profiles(tmp_path, sample_video, store):
    cfg = cfg_for(tmp_path)
    for p in ("youtube", "meta", "tiktok"):
        store.save(make_token(p, "default", extra={"page_id": "PAGE-1", "ig_user_id": "IG-1"}))
    for p, cls in (("youtube", YouTubeUploader), ("facebook", FacebookUploader), ("instagram", InstagramUploader), ("tiktok", TikTokUploader)):
        up = make_uploader(p, cfg, store=store, dry_run=True)
        assert isinstance(up, cls)
    empty_store = TokenStore(config_from_dict({"tokens_dir": str(tmp_path / "empty_tokens"), "state_db": str(tmp_path / "q2.sqlite")}).tokens_path())
    with pytest.raises(errors.AuthError, match="no stored token"):
        make_uploader("youtube", cfg, profile="default", store=empty_store, dry_run=False)
    with pytest.raises(errors.ConfigurationError):
        make_uploader("nonexistent", cfg, store=store, dry_run=True)


def test_parse_platforms():
    assert parse_platforms(None) == ["youtube", "facebook", "instagram", "tiktok"]
    assert parse_platforms("all") == ["youtube", "facebook", "instagram", "tiktok"]
    assert parse_platforms("youtube, tiktok,youtube") == ["youtube", "tiktok"]
    with pytest.raises(errors.ConfigurationError):
        parse_platforms("myspace")
    with pytest.raises(errors.ConfigurationError):
        parse_platforms(",")


def test_no_api_hostnames_outside_platforms_and_auth():
    """AC6: only flow_upload/platforms/ and flow_upload/auth/ may contain real API host names.

    limits.py is the documented exception: it carries the quota-table SOURCE URLs (plain
    strings for docs/doctor) and imports no HTTP client.
    """
    pkg = Path(platforms_mod.__file__).resolve().parent.parent
    # API endpoint host names (not documentation URLs): only platforms/ and auth/ may hold them
    hosts = [
        "googleapis.com",
        "graph.facebook.com",
        "rupload.facebook.com",
        "open.tiktokapis.com",
        "www.tiktok.com",
        "www.instagram.com",
        "www.facebook.com",
        "accounts.google.com",
    ]
    allowed_dirs = {"platforms", "auth"}
    for py in sorted(pkg.rglob("*.py")):
        rel = py.relative_to(pkg)
        if rel.parts[0] in allowed_dirs or rel.name == "limits.py":
            continue
        text = py.read_text(encoding="utf-8")
        for host in hosts:
            assert host not in text, f"{rel} mentions {host} outside platforms/auth"
    limits_text = (pkg / "limits.py").read_text(encoding="utf-8")
    assert "httpx" not in limits_text and "urllib.request" not in limits_text
    assert "developers.google.com/youtube/v3/determine_quota_cost" in limits_text
