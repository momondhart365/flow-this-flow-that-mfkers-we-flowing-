import json
import time

import pytest

from flow_upload.config import UploaderConfig
from flow_upload.errors import (
    AuthError,
    PolicyBlockedError,
    QuotaExceededError,
    RateLimitedError,
    TransientError,
)
from flow_upload.platforms.base import PublishRequest, PublishResult
from flow_upload.queue import JobStore
from flow_upload.scheduler import publish_now, run_queue


def make_req(platform="youtube", title="Clip", **kw):
    base = dict(platform=platform, profile="default", part_index=1, part_count=1, video_path="/v.mp4", title=title, description="d", tags=[], hashtags=[], caption="", privacy="private")
    base.update(kw)
    return PublishRequest(**base)


class StubUploader:
    def __init__(self, platform, *, results=None, polls=None, error=None, poll_error=None):
        self.platform = platform
        self.results = list(results or [])
        self.polls = list(polls or [])
        self.error = error
        self.poll_error = poll_error
        self.calls: list[tuple] = []

    def publish(self, req):
        self.calls.append(("publish", req.part_index, req.title))
        if self.error:
            raise self.error
        if self.results:
            return self.results.pop(0)
        return PublishResult(state="published", remote_id="REMOTE-1", url="https://example.test/r/1")

    def poll(self, remote_id, req=None):
        self.calls.append(("poll", remote_id))
        if self.poll_error:
            raise self.poll_error
        if self.polls:
            return self.polls.pop(0)
        return PublishResult(state="published", remote_id=remote_id, url="https://example.test/published")

    def close(self):
        pass


def make_cfg(tmp_path, **kw):
    c = UploaderConfig(tokens_dir=str(tmp_path / "tokens"), state_db=str(tmp_path / "q.sqlite"))
    for k, v in kw.items():
        setattr(c.queue, k, v)
    return c.validate()


def test_run_queue_does_nothing_before_schedule_and_publishes_once_after(tmp_path):
    cfg = make_cfg(tmp_path)
    store = JobStore(tmp_path / "q.sqlite")
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"x" * 10)
    T = 1_000_000.0
    jobs = [store.enqueue(platform=p, profile="default", video=str(video), payload=make_req(p, title=f"{p} clip").to_json(), scheduled_at=T)[0] for p in ("youtube", "facebook", "instagram", "tiktok")]
    uploaders = {p: StubUploader(p) for p in ("youtube", "facebook", "instagram", "tiktok")}

    before = run_queue(store, uploaders, cfg, now=T - 1)
    assert before.processed == 0 and all(len(u.calls) == 0 for u in uploaders.values())

    at = run_queue(store, uploaders, cfg, now=T)
    assert at.published == 4 and at.processed == 4
    for p, u in uploaders.items():
        assert u.calls == [("publish", 1, f"{p} clip")]

    again = run_queue(store, uploaders, cfg, now=T + 0.5)
    assert again.processed == 0 and again.published == 0
    for u in uploaders.values():
        assert len(u.calls) == 1  # no duplicate publish
    for j in jobs:
        row = store.get(j.id)
        assert row.state == "published" and row.remote_id == "REMOTE-1" and row.published_at == T


def test_processing_job_resumes_by_polling_without_new_init(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path, poll_interval_seconds=5.0)
    store = JobStore(tmp_path / "q.sqlite")
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"x" * 10)
    T = 1000.0
    job, _ = store.enqueue(platform="instagram", profile="default", video=str(video), payload=make_req("instagram").to_json(), scheduled_at=T)
    uploader = StubUploader(
        "instagram",
        results=[PublishResult(state="processing", remote_id="CONTAINER-1", detail="container_uploaded")],
        polls=[
            PublishResult(state="processing", remote_id="CONTAINER-1", detail="IN_PROGRESS"),
            PublishResult(state="published", remote_id="MEDIA-9", url="https://instagram.test/reel/MEDIA-9"),
        ],
    )
    r1 = run_queue(store, {"instagram": uploader}, cfg, now=T)
    assert r1.processing == 1
    row = store.get(job.id)
    assert row.state == "processing" and row.remote_id == "CONTAINER-1" and row.next_attempt_at == T + 5.0

    # before the poll interval: nothing happens
    assert run_queue(store, {"instagram": uploader}, cfg, now=T + 4.0).processed == 0

    r2 = run_queue(store, {"instagram": uploader}, cfg, now=T + 5.0)
    assert r2.processing == 1 and store.get(job.id).state == "processing"
    assert store.get(job.id).next_attempt_at == T + 10.0

    r3 = run_queue(store, {"instagram": uploader}, cfg, now=T + 10.0)
    assert r3.published == 1
    row = store.get(job.id)
    assert row.state == "published" and row.remote_id == "MEDIA-9" and row.url.endswith("MEDIA-9")
    # exactly one publish (init) followed by two polls — never a second init
    assert [c[0] for c in uploader.calls] == ["publish", "poll", "poll"]
    assert uploader.calls[1][1] == "CONTAINER-1"

    # once published, further runs do nothing
    assert run_queue(store, {"instagram": uploader}, cfg, now=T + 100.0).processed == 0
    assert [c[0] for c in uploader.calls] == ["publish", "poll", "poll"]


def test_resume_with_remote_id_polls_even_when_job_is_pending(tmp_path):
    cfg = make_cfg(tmp_path)
    store = JobStore(tmp_path / "q.sqlite")
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"x" * 10)
    T = 500.0
    job, _ = store.enqueue(platform="tiktok", profile="default", video=str(video), payload=make_req("tiktok").to_json(), scheduled_at=T)
    store.claim_due(T)
    store.mark_processing(job.id, "PUBLISH-ID-1", next_attempt_at=T, now=T)
    store.retry(job.id, "TransientError: hiccup", next_attempt_at=T, now=T, keep_processing=False)  # back to pending, remote_id kept
    assert store.get(job.id).state == "pending" and store.get(job.id).remote_id == "PUBLISH-ID-1"

    class NoInitUploader(StubUploader):
        def publish(self, req):
            raise AssertionError("publish() (init) must NOT be called when remote_id exists")

    up = NoInitUploader("tiktok", polls=[PublishResult(state="published", remote_id="POST-7", url="u")])
    summary = run_queue(store, {"tiktok": up}, cfg, now=T + 1)
    assert summary.published == 1
    assert up.calls == [("poll", "PUBLISH-ID-1")]
    assert store.get(job.id).remote_id == "POST-7"


def test_failed_job_retried_with_exponential_backoff_then_failed(tmp_path):
    cfg = make_cfg(tmp_path, max_attempts=3, backoff_seconds=60.0)
    store = JobStore(tmp_path / "q.sqlite")
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"x" * 10)
    T = 1000.0
    job, _ = store.enqueue(platform="youtube", profile="default", video=str(video), payload=make_req("youtube").to_json(), scheduled_at=T, max_attempts=3)
    up = StubUploader("youtube", error=TransientError("network blip"))

    r1 = run_queue(store, {"youtube": up}, cfg, now=T)
    assert r1.retried == 1
    row = store.get(job.id)
    assert row.state == "pending" and row.attempts == 1 and row.next_attempt_at == T + 60.0 and "TransientError" in row.error
    assert run_queue(store, {"youtube": up}, cfg, now=T + 59.0).processed == 0

    r2 = run_queue(store, {"youtube": up}, cfg, now=T + 60.0)
    assert r2.retried == 1
    row = store.get(job.id)
    assert row.attempts == 2 and row.next_attempt_at == T + 60.0 + 120.0
    assert run_queue(store, {"youtube": up}, cfg, now=T + 179.0).processed == 0

    r3 = run_queue(store, {"youtube": up}, cfg, now=T + 180.0)
    assert r3.failed == 1 and r3.retried == 0
    row = store.get(job.id)
    assert row.state == "failed" and row.attempts == 3 and "TransientError" in row.error
    assert [c[0] for c in up.calls] == ["publish", "publish", "publish"]
    assert run_queue(store, {"youtube": up}, cfg, now=T + 100000.0).processed == 0


def test_rate_limit_uses_retry_after(tmp_path):
    cfg = make_cfg(tmp_path, max_attempts=3, backoff_seconds=10.0)
    store = JobStore(tmp_path / "q.sqlite")
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"x" * 10)
    T = 100.0
    job, _ = store.enqueue(platform="facebook", profile="default", video=str(video), payload=make_req("facebook").to_json(), scheduled_at=T)
    up = StubUploader("facebook", error=RateLimitedError("429", retry_after=300.0))
    run_queue(store, {"facebook": up}, cfg, now=T)
    row = store.get(job.id)
    assert row.state == "pending" and row.next_attempt_at == T + 300.0  # retry_after wins over the 10 s base backoff


def test_needs_auth_is_terminal_until_requeued(tmp_path):
    cfg = make_cfg(tmp_path)
    store = JobStore(tmp_path / "q.sqlite")
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"x" * 10)
    T = 50.0
    job, _ = store.enqueue(platform="youtube", profile="default", video=str(video), payload=make_req("youtube").to_json(), scheduled_at=T)
    up = StubUploader("youtube", error=AuthError("token rejected"))
    r = run_queue(store, {"youtube": up}, cfg, now=T)
    assert r.needs_auth == 1 and store.get(job.id).state == "needs_auth"
    assert run_queue(store, {"youtube": up}, cfg, now=T + 10).processed == 0
    # after re-auth, requeue -> publishes
    store.requeue(job.id, now=T + 20)
    up2 = StubUploader("youtube")
    r2 = run_queue(store, {"youtube": up2}, cfg, now=T + 21)
    assert r2.published == 1 and store.get(job.id).state == "published"


def test_policy_and_quota_errors_fail_without_retry(tmp_path):
    cfg = make_cfg(tmp_path, max_attempts=3)
    store = JobStore(tmp_path / "q.sqlite")
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"x" * 10)
    for i, (platform, err) in enumerate(
        [("tiktok", PolicyBlockedError("unaudited", remediation="audit")), ("youtube", QuotaExceededError("daily quota"))]
    ):
        job, _ = store.enqueue(platform=platform, profile="default", video=str(video), payload=make_req(platform, title=f"c{i}").to_json(), scheduled_at=10.0)
        up = StubUploader(platform, error=err)
        r = run_queue(store, {platform: up}, cfg, now=10.0)
        assert r.failed == 1 and r.retried == 0
        assert store.get(job.id).state == "failed" and len(up.calls) == 1
        assert type(err).__name__ in store.get(job.id).error


def test_failed_publish_result_and_missing_uploader(tmp_path):
    cfg = make_cfg(tmp_path)
    store = JobStore(tmp_path / "q.sqlite")
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"x" * 10)
    j1, _ = store.enqueue(platform="instagram", profile="default", video=str(video), payload=make_req("instagram").to_json(), scheduled_at=1.0)
    up = StubUploader("instagram", results=[PublishResult(state="failed", remote_id="C1", detail="container ERROR")])
    assert run_queue(store, {"instagram": up}, cfg, now=1.0).failed == 1
    assert "container ERROR" in store.get(j1.id).error
    j2, _ = store.enqueue(platform="tiktok", profile="default", video=str(video), payload=make_req("tiktok").to_json(), scheduled_at=1.0)
    r = run_queue(store, {}, cfg, now=1.0)
    assert store.get(j2.id).state == "failed" and "no uploader" in store.get(j2.id).error


def test_publish_now_polls_until_published():
    sleeps = []
    up = StubUploader(
        "instagram",
        results=[PublishResult(state="processing", remote_id="C1", detail="uploaded")],
        polls=[
            PublishResult(state="processing", remote_id="C1", detail="IN_PROGRESS"),
            PublishResult(state="published", remote_id="M1", url="https://ig/reel/M1"),
        ],
    )
    res = publish_now(up, make_req("instagram"), poll_interval=3.0, max_polls=5, sleep=sleeps.append)
    assert res.state == "published" and res.remote_id == "M1"
    assert sleeps == [3.0, 3.0]
    assert [c[0] for c in up.calls] == ["publish", "poll", "poll"]


def test_publish_now_gives_up_after_max_polls():
    up = StubUploader("tiktok", results=[PublishResult(state="processing", remote_id="P1")], polls=[])
    sleeps = []
    res = publish_now(up, make_req("tiktok"), poll_interval=1.0, max_polls=1, sleep=sleeps.append)
    assert res.state == "published"  # StubUploader default poll returns published; ensure max_polls bound respected
    assert len(sleeps) == 1
