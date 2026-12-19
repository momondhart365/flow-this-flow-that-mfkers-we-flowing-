import json
import socket
from pathlib import Path

import pytest

from flow_upload.auth.store import TokenStore
from flow_upload.cli import build_parser, main
from flow_upload.platforms.base import PublishResult

from .conftest import make_token


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    """Run the CLI in an empty cwd with its tokens dir / state db redirected into tmp."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FLOW_UPLOAD_TOKENS_DIR", str(tmp_path / "tokens"))
    monkeypatch.setenv("FLOW_UPLOAD_STATE_DB", str(tmp_path / "state" / "queue.sqlite"))
    monkeypatch.delenv("FLOW_UPLOAD_CONFIG", raising=False)
    monkeypatch.delenv("FLOW_UPLOAD_YT_CLIENT_ID", raising=False)
    monkeypatch.delenv("FLOW_UPLOAD_YT_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("FLOW_UPLOAD_META_APP_ID", raising=False)
    monkeypatch.delenv("FLOW_UPLOAD_META_APP_SECRET", raising=False)
    monkeypatch.delenv("FLOW_UPLOAD_TIKTOK_CLIENT_KEY", raising=False)
    monkeypatch.delenv("FLOW_UPLOAD_TIKTOK_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    return tmp_path


def _block_sockets(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("network access attempted during an offline command")

    monkeypatch.setattr(socket.socket, "connect", boom)
    monkeypatch.setattr(socket, "create_connection", boom)


# --------------------------------------------------------------------------- AC1 doctor


def test_ac1_doctor_exit_zero_and_platform_status(isolated_env, capsys):
    rc = main(["doctor"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "ffmpeg: ffmpeg version" in out and "ffprobe: ffprobe version" in out
    for label in ("YouTube", "Facebook", "Instagram", "TikTok"):
        assert f"{label} [default]: not configured" in out
    assert out.count("not configured") == 4
    assert "TikTok: unaudited apps can only post SELF_ONLY" in out


def test_ac8_doctor_never_prints_token_values(isolated_env, capsys):
    store = TokenStore(isolated_env / "tokens")
    store.save(make_token("youtube", access_token="SENTINEL-ACCESS-TOKEN-123", refresh_token="SENTINEL-REFRESH-456", expires_at=9999999999.0, scopes=["s"]))
    rc = main(["doctor"])
    out = capsys.readouterr().out
    assert rc == 0 and "YouTube [default]: configured" in out
    assert "SENTINEL" not in out
    rc2 = main(["doctor", "--json"])
    out2 = capsys.readouterr().out
    assert rc2 == 0 and "SENTINEL" not in out2
    data = json.loads(out2)
    yt = next(p for p in data["platforms"] if p["platform"] == "youtube")
    assert yt["token_configured"] is True and yt["state"] == "configured"
    assert data["tokens_dir"] == str(isolated_env / "tokens")


# --------------------------------------------------------------------------- AC2 dry-run


ENTRY_KEYS = {"platform", "title", "description", "tags", "hashtags", "privacy", "thumbnail_path", "parts", "rendition", "validation"}


def test_ac2_upload_dry_run_all_platforms_json_only_and_no_network(isolated_env, capsys, sample_video, monkeypatch):
    _block_sockets(monkeypatch)  # AC2: zero network calls
    rc = main(["upload", "--video", str(sample_video), "--platforms", "all", "--dry-run"])
    cap = capsys.readouterr()
    assert rc == 0, cap.err
    data = json.loads(cap.out)  # stdout is pure JSON
    assert data["dry_run"] is True and data["validation"] == "pass"
    assert [e["platform"] for e in data["entries"]] == ["youtube", "facebook", "instagram", "tiktok"]
    for e in data["entries"]:
        assert ENTRY_KEYS <= set(e), ENTRY_KEYS - set(e)
        assert e["validation"] == "pass" and e["violations"] == []
        assert e["title"] and e["description"] and isinstance(e["tags"], list) and isinstance(e["hashtags"], list)
        assert e["privacy"] in ("private", "DRAFT", "PUBLIC", "SELF_ONLY")
        assert len(e["parts"]) == e["part_count"]
        assert all(Path(p).is_file() for p in e["parts"])
        assert Path(e["thumbnail_path"]).is_file()
        assert e["rendition"]["width"] == 1080 and e["rendition"]["height"] == 1920
        assert e["rendition_mode"] == "vertical-crop"
        assert e["dry_run_plan"] and e["dry_run_plan"]["steps"]
        assert e["ai_disclosure"] is True
    assert "[prepare]" in cap.err and "Entries" not in cap.out
    assert data["thumbnail"]["vertical"].endswith("thumb_vertical_1080x1920.jpg")
    # parts are 1080x1920 and within each platform's limit
    from flow_upload.media import probe

    for part in data["parts"]:
        pr = probe(part["path"])
        assert (pr.width, pr.height) == (1080, 1920)
        assert part["duration_seconds"] <= {"youtube": 180, "facebook": 90, "instagram": 900, "tiktok": 600}[part["platform"]]
        assert part["validation"] == "pass"


def test_ac2_dry_run_needs_no_tokens_or_credentials(isolated_env, capsys, sample_video):
    assert not (isolated_env / "tokens").exists()
    rc = main(["upload", "--video", str(sample_video), "--platforms", "youtube,tiktok", "--dry-run"])
    cap = capsys.readouterr()
    assert rc == 0
    data = json.loads(cap.out)
    assert [e["platform"] for e in data["entries"]] == ["youtube", "tiktok"]
    assert not (isolated_env / "tokens").exists()


def test_dry_run_pad_blur_and_privacy_override(isolated_env, capsys, sample_video):
    rc = main(["upload", "--video", str(sample_video), "--platforms", "tiktok", "--dry-run", "--vertical", "pad-blur", "--privacy", "public"])
    data = json.loads(capsys.readouterr().out)
    assert rc == 0
    e = data["entries"][0]
    assert data["rendition"]["mode"] == "vertical-pad-blur"
    assert e["privacy"] == "PUBLIC_TO_EVERYONE"
    assert any("audited" in w.lower() for w in e["dry_run_plan"]["warnings"])


def test_dry_run_longform_refuses_facebook_horizontal(isolated_env, capsys, sample_video):
    rc = main(["upload", "--video", str(sample_video), "--platforms", "facebook", "--dry-run", "--longform"])
    cap = capsys.readouterr()
    assert rc == 1
    assert "validation" in cap.err and "aspect" in cap.err.lower()
    assert cap.out == ""


# --------------------------------------------------------------------------- AC3 metadata CLI


def test_ac3_metadata_cli_deterministic_and_overrides(isolated_env, capsys, sample_video):
    work = isolated_env / "storywork"
    work.mkdir()
    (work / "scenes.json").write_text(json.dumps({"title": "The Lantern Keeper", "scenes": [{"text": "Mara climbed the tower. The lantern woke."}]}))
    video = work / "final.mp4"
    video.write_bytes(sample_video.read_bytes())

    assert main(["metadata", "--video", str(video), "--platforms", "all", "--out", str(isolated_env / "metadata.json")]) == 0
    out1 = capsys.readouterr().out
    assert main(["metadata", "--video", str(video), "--platforms", "all", "--out", str(isolated_env / "metadata.json")]) == 0
    out2 = capsys.readouterr().out
    assert out1 == out2  # deterministic across runs
    data = json.loads(out1)
    assert data["metadata"]["title"] == "The Lantern Keeper"
    assert data["platforms"]["youtube"]["title"] == "The Lantern Keeper"
    assert "climbed the tower" in data["platforms"]["youtube"]["description"]
    assert data["platforms"]["youtube"]["privacy"] == "private"
    assert data["platforms"]["facebook"]["privacy"] == "DRAFT"
    assert data["platforms"]["tiktok"]["privacy"] == "SELF_ONLY"
    assert Path(data["out"]).is_file()

    rc = main(["metadata", "--video", str(video), "--platforms", "youtube,instagram", "--title", "Override Title", "--description", "Override description", "--tags", "alpha,beta", "--hashtags", "one,two"])
    d2 = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert d2["metadata"]["title"] == "Override Title" and d2["metadata"]["description"] == "Override description"
    assert d2["platforms"]["youtube"]["tags"][:2] == ["alpha", "beta"]
    assert d2["platforms"]["youtube"]["title"] == "Override Title"
    assert "#one" in d2["platforms"]["instagram"]["caption"] and "#two" in d2["platforms"]["instagram"]["caption"]


# --------------------------------------------------------------------------- prepare / thumbnail CLI


def test_prepare_cli_parts_and_longform_exit(isolated_env, capsys, sample_video):
    rc = main(["prepare", "--video", str(sample_video), "--platforms", "youtube,facebook"])
    cap = capsys.readouterr()
    assert rc == 0, cap.err
    data = json.loads(cap.out)
    assert data["rendition"]["mode"] == "vertical-crop"
    for p in ("youtube", "facebook"):
        d = data["platforms"][p]
        assert d["validation"] == "pass" and len(d["parts"]) == 1
        assert Path(d["parts"][0]["path"]).is_file()
        assert d["parts"][0]["duration"] <= {"youtube": 180, "facebook": 90}[p]


def test_thumbnail_cli(isolated_env, capsys, sample_video):
    rc = main(["thumbnail", "--video", str(sample_video), "--at", "3.5"])
    data = json.loads(capsys.readouterr().out)
    assert rc == 0 and data["at_seconds"] == 3.5
    assert data["youtube_size"] == [1280, 720] and data["vertical_size"] == [1080, 1920]
    assert Path(data["youtube"]).is_file() and Path(data["vertical"]).is_file()


# --------------------------------------------------------------------------- auth CLI


def test_auth_status_cli_and_missing_credentials(isolated_env, capsys, monkeypatch):
    rc = main(["auth", "status"])
    data = json.loads(capsys.readouterr().out)
    assert rc == 0 and data["tokens_dir"] == str(isolated_env / "tokens")
    assert all(p["configured"] is False for p in data["profiles"])

    store = TokenStore(isolated_env / "tokens")
    store.save(make_token("tiktok", access_token="TT-SENTINEL", extra={"open_id": "OPEN"}))
    rc2 = main(["auth", "status"])
    out2 = capsys.readouterr().out
    assert rc2 == 0 and "TT-SENTINEL" not in out2
    row = next(p for p in json.loads(out2)["profiles"] if p["platform"] == "tiktok")
    assert row["configured"] is True

    # no client credentials configured -> clear config error, no network attempt
    rc3 = main(["auth", "youtube", "--manual"])
    cap3 = capsys.readouterr()
    assert rc3 == 2 and "youtube.client_id" in cap3.err


def test_auth_help_documents_headless_manual_flow():
    parser = build_parser()
    show = next(a for a in parser._actions if a.dest == "command")
    auth_parser = show.choices["auth"]
    text = auth_parser.format_help()
    assert "--manual" in text and "--no-browser" in text and "--redirect-url" in text
    assert "headless" in text.lower() or "copy-paste" in text.lower()
    assert "run-queue" in parser.format_help() and "schedule" in parser.format_help()


# --------------------------------------------------------------------------- schedule / queue / run-queue (AC7 via CLI)


def _schedule_args(video, *extra):
    return ["schedule", "--video", str(video), "--platforms", "youtube,tiktok", "--at", "2026-12-20T18:00:00Z", "--out-dir", str(video.parent / "prep-out"), *extra]


def test_schedule_creates_jobs_idempotently_and_queue_commands(isolated_env, capsys, sample_video):
    rc = main(_schedule_args(sample_video))
    cap = capsys.readouterr()
    assert rc == 0, cap.err
    data = json.loads(cap.out)
    assert len(data["scheduled"]) == 2 and all(j["created"] for j in data["scheduled"])
    assert {j["platform"] for j in data["scheduled"]} == {"youtube", "tiktok"}
    sched_iso = "2026-12-20T18:00:00Z"
    assert all(j["scheduled_at_iso"] == sched_iso and j["state"] == "pending" for j in data["scheduled"])

    rc2 = main(_schedule_args(sample_video))
    data2 = json.loads(capsys.readouterr().out)
    assert rc2 == 0 and all(j["created"] is False for j in data2["scheduled"])
    assert [j["job_id"] for j in data2["scheduled"]] == [j["job_id"] for j in data["scheduled"]]

    rc3 = main(["queue", "list"])
    ql = json.loads(capsys.readouterr().out)
    assert rc3 == 0 and len(ql["jobs"]) == 2 and ql["counts"] == {"pending": 2}
    assert all(j["scheduled_at_iso"] == sched_iso for j in ql["jobs"])

    rc4 = main(["status"])
    st = json.loads(capsys.readouterr().out)
    assert rc4 == 0 and st["queue"]["counts"] == {"pending": 2} and st["queue"]["next_scheduled_at_iso"] == sched_iso
    assert len(st["quota_table"]) == 4

    job_id = data["scheduled"][0]["job_id"]
    rc5 = main(["queue", "cancel", str(job_id)])
    assert rc5 == 0 and json.loads(capsys.readouterr().out)["cancelled"]["state"] == "cancelled"
    assert main(["queue", "list", "--state", "pending"]) == 0
    assert len(json.loads(capsys.readouterr().out)["jobs"]) == 1


def test_run_queue_cli_before_time_and_publish_with_stub_uploader(isolated_env, capsys, sample_video, monkeypatch):
    import flow_upload.cli as cli_mod

    calls = []

    class StubUploader:
        def __init__(self, platform):
            self.platform = platform

        def publish(self, req):
            calls.append(("publish", self.platform, req.title))
            return PublishResult(state="published", remote_id="REMOTE-1", url="https://example.test/1")

        def poll(self, remote_id, req=None):
            calls.append(("poll", self.platform, remote_id))
            return PublishResult(state="published", remote_id=remote_id, url="https://example.test/1")

        def close(self):
            pass

    monkeypatch.setattr(cli_mod, "make_uploader", lambda platform, cfg, **kw: StubUploader(platform))
    assert main(_schedule_args(sample_video)) == 0
    capsys.readouterr()

    # 2026-12-20T18:00:00Z = 1797789600
    import datetime as dt

    T = dt.datetime(2026, 12, 20, 18, 0, tzinfo=dt.timezone.utc).timestamp()
    rc_before = main(["run-queue", "--once", "--now", str(T - 60)])
    before = json.loads(capsys.readouterr().out)
    assert rc_before == 0 and before["processed"] == 0 and calls == []

    rc_at = main(["run-queue", "--once", "--now", str(T + 1)])
    cap = capsys.readouterr()
    at = json.loads(cap.out)
    assert rc_at == 0 and at["published"] == 2 and at["counts"].get("published") == 2
    assert sorted(c[1] for c in calls) == ["tiktok", "youtube"]

    rc_again = main(["run-queue", "--once", "--now", str(T + 120)])
    again = json.loads(capsys.readouterr().out)
    assert rc_again == 0 and again["processed"] == 0 and len(calls) == 2


def test_upload_now_with_stub_uploader_reports_results(isolated_env, capsys, sample_video, monkeypatch):
    import flow_upload.cli as cli_mod

    TokenStore(isolated_env / "tokens").save(make_token("youtube", access_token="YT-T"))

    seen = {}

    class StubUploader:
        platform = "youtube"

        def publish(self, req):
            seen["privacy"] = req.privacy
            seen["title"] = req.title
            return PublishResult(state="published", remote_id="VID-1", url="https://www.youtube.com/shorts/VID-1")

        def poll(self, remote_id, req=None):
            return PublishResult(state="published", remote_id=remote_id, url="x")

        def close(self):
            pass

    monkeypatch.setattr(cli_mod, "make_uploader", lambda platform, cfg, **kw: StubUploader())
    rc = main(["upload", "--video", str(sample_video), "--platforms", "youtube", "--now", "--privacy", "unlisted", "--title", "My Clip"])
    cap = capsys.readouterr()
    data = json.loads(cap.out)
    assert rc == 0 and data["published"] == 1
    res = data["results"][0]
    assert res["status"] == "published" and res["remote_id"] == "VID-1" and res["url"].endswith("VID-1")
    assert seen == {"privacy": "unlisted", "title": "My Clip"}


def test_run_queue_before_time_leaves_future_jobs_pending_without_tokens(isolated_env, capsys, sample_video):
    assert main(_schedule_args(sample_video)) == 0
    capsys.readouterr()
    rc = main(["run-queue", "--once", "--now", "2026-12-20T17:00:00Z"])
    data = json.loads(capsys.readouterr().out)
    assert rc == 0 and data["processed"] == 0 and data["counts"] == {"pending": 2}
    # only once the time is due does a missing token surface (as needs_auth, exit 0)
    rc2 = main(["run-queue", "--once", "--now", "2026-12-20T18:00:05Z"])
    cap = capsys.readouterr()
    data2 = json.loads(cap.out)
    assert rc2 == 0 and data2["processed"] == 0 and data2["counts"] == {"needs_auth": 2}
    assert "needs auth" in cap.err


def test_f1_bare_long_horizontal_upload_dry_run_all_platforms(isolated_env, capsys, bare_long_horizontal, monkeypatch):
    """F1 repro through the CLI: bare 185 s 1280x720 horizontal MP4 (no sidecars) →
    `flow-upload upload --dry-run --platforms all` must exit 0 with every part inside its limit.

    A small rendition (540x960) is used via --config to keep the test fast; the part files are
    prepared once with the same config and reused by the CLI (prepare skips existing parts).
    """
    import flow_upload.media as media_mod
    from flow_upload.config import config_from_dict
    from flow_upload.limits import LIMITS
    from flow_upload.media import probe

    cfg_path = isolated_env / "small-uploader.yaml"
    cfg_path.write_text("uploader:\n  shortform:\n    width: 540\n    height: 960\n    fps: 24\n", encoding="utf-8")
    small = config_from_dict({"shortform": {"width": 540, "height": 960, "fps": 24}})
    work = isolated_env / "prep_f1"
    media_mod.prepare(
        bare_long_horizontal, work / "prepared", ["youtube", "facebook", "instagram", "tiktok"], small, vertical="crop", force=True
    )
    _block_sockets(monkeypatch)  # dry-run: no network even here
    rc = main(
        [
            "upload", "--video", str(bare_long_horizontal), "--platforms", "all", "--dry-run",
            "--out-dir", str(work), "--config", str(cfg_path),
        ]
    )
    cap = capsys.readouterr()
    assert rc == 0, cap.err
    data = json.loads(cap.out)
    assert data["validation"] == "pass"
    seen: list[str] = []
    for e in data["entries"]:
        if e["platform"] not in seen:
            seen.append(e["platform"])
        assert e["validation"] == "pass" and e["violations"] == [], (e["platform"], e["violations"])
    assert seen == ["youtube", "facebook", "instagram", "tiktok"]
    yt = [e for e in data["entries"] if e["platform"] == "youtube"]
    assert len(yt) == 2
    assert [e["title"] for e in yt] == ["Bare185 (part 1/2)", "Bare185 (part 2/2)"]
    fb = [e for e in data["entries"] if e["platform"] == "facebook"]
    assert len(fb) >= 3
    for part in data["parts"]:
        pr = probe(part["path"])
        assert pr.duration <= LIMITS[part["platform"]].max_duration + 1e-6, (part["platform"], pr.duration)
        assert part["duration_seconds"] <= LIMITS[part["platform"]].max_duration
        assert part["validation"] == "pass"
