import time

import pytest

from flow_upload.errors import ConfigurationError
from flow_upload.queue import JobStore, file_sha256, make_idem_key


@pytest.fixture()
def video(tmp_path):
    p = tmp_path / "clip.mp4"
    p.write_bytes(b"VIDEO-BYTES" * 100)
    return p


def payload(title="Clip", **kw):
    import json

    base = {"platform": "youtube", "profile": "default", "part_index": 1, "part_count": 1, "video_path": "/v.mp4", "title": title, "description": "d", "tags": [], "hashtags": [], "caption": "", "privacy": "private"}
    base.update(kw)
    return json.dumps(base)


def test_enqueue_is_idempotent(video, tmp_path):
    store = JobStore(tmp_path / "q.sqlite", clock=lambda: 100.0)
    j1, created1 = store.enqueue(platform="youtube", profile="default", video=str(video), payload=payload(), scheduled_at=200.0)
    assert created1 is True and j1.state == "pending" and j1.scheduled_at == 200.0 and j1.attempts == 0
    j2, created2 = store.enqueue(platform="youtube", profile="default", video=str(video), payload=payload(), scheduled_at=200.0)
    assert created2 is False and j2.id == j1.id
    # different platform / part / schedule / title -> different jobs
    j3, c3 = store.enqueue(platform="tiktok", profile="default", video=str(video), payload=payload(), scheduled_at=200.0)
    j4, c4 = store.enqueue(platform="youtube", profile="default", video=str(video), payload=payload(), scheduled_at=300.0)
    j5, c5 = store.enqueue(platform="youtube", profile="default", video=str(video), payload=payload(title="Other"), scheduled_at=200.0)
    j6, c6 = store.enqueue(platform="youtube", profile="default", video=str(video), payload=payload(), scheduled_at=200.0, part_index=2)
    assert all([c3, c4, c5, c6]) and len({j1.id, j3.id, j4.id, j5.id, j6.id}) == 5


def test_idem_key_stable_and_sha_based(video):
    k1 = make_idem_key("youtube", "default", file_sha256(str(video)), 1, "Clip", 200.0)
    k2 = make_idem_key("youtube", "default", file_sha256(str(video)), 1, "Clip", 200.0)
    assert k1 == k2 and len(k1) == 64
    assert k1 != make_idem_key("youtube", "default", file_sha256(str(video)), 1, "Clip", None)
    assert len(file_sha256(str(video))) == 64


def test_claim_due_respects_schedule(video, tmp_path):
    store = JobStore(tmp_path / "q.sqlite")
    job, _ = store.enqueue(platform="youtube", profile="default", video=str(video), payload=payload(), scheduled_at=1000.0)
    assert store.claim_due(999.0) is None
    claimed = store.claim_due(1000.0)
    assert claimed is not None and claimed.id == job.id
    assert claimed.state == "running" and claimed.attempts == 1 and claimed.resumed_from == "pending"
    assert store.claim_due(1000.0) is None  # running is not re-claimed
    fresh = store.get(job.id)
    assert fresh.state == "running" and fresh.attempts == 1


def test_immediate_job_claimable_now(video, tmp_path):
    store = JobStore(tmp_path / "q.sqlite")
    store.enqueue(platform="tiktok", profile="default", video=str(video), payload=payload())
    claimed = store.claim_due(5.0)
    assert claimed is not None and claimed.scheduled_at is None


def test_mark_processing_then_poll_resume_does_not_bump_attempts(video, tmp_path):
    store = JobStore(tmp_path / "q.sqlite")
    job, _ = store.enqueue(platform="instagram", profile="default", video=str(video), payload=payload())
    c1 = store.claim_due(10.0)
    assert c1 is not None
    store.mark_processing(job.id, "CONTAINER1", next_attempt_at=15.0, now=10.0)
    row = store.get(job.id)
    assert row.state == "processing" and row.remote_id == "CONTAINER1" and row.attempts == 1 and row.next_attempt_at == 15.0
    assert store.claim_due(14.0) is None
    c2 = store.claim_due(15.0)
    assert c2 is not None and c2.resumed_from == "processing" and c2.attempts == 1 and c2.remote_id == "CONTAINER1"


def test_published_job_is_never_claimed_again(video, tmp_path):
    store = JobStore(tmp_path / "q.sqlite")
    job, _ = store.enqueue(platform="youtube", profile="default", video=str(video), payload=payload())
    store.claim_due(10.0)
    store.mark_published(job.id, "VID1", "https://y/watch?v=VID1", now=11.0, detail="uploaded")
    row = store.get(job.id)
    assert row.state == "published" and row.remote_id == "VID1" and row.url.endswith("VID1") and row.published_at == 11.0
    assert store.claim_due(100.0) is None


def test_failed_needs_auth_retry_cancel_requeue(video, tmp_path):
    store = JobStore(tmp_path / "q.sqlite")
    j, _ = store.enqueue(platform="youtube", profile="default", video=str(video), payload=payload())
    store.claim_due(1.0)
    store.mark_failed(j.id, "boom", now=2.0)
    assert store.get(j.id).state == "failed"
    assert store.claim_due(50.0) is None

    j2, _ = store.enqueue(platform="tiktok", profile="default", video=str(video), payload=payload())
    store.claim_due(1.0)
    store.mark_needs_auth(j2.id, "token expired", now=2.0)
    assert store.get(j2.id).state == "needs_auth"
    rq = store.requeue(j2.id, now=3.0)
    assert rq.state == "pending" and rq.attempts == 0 and rq.error is None
    c = store.claim_due(4.0)
    assert c is not None and c.id == j2.id
    store.retry(j2.id, "transient", next_attempt_at=100.0, now=5.0)
    row = store.get(j2.id)
    assert row.state == "pending" and row.next_attempt_at == 100.0 and row.error == "transient"
    assert store.claim_due(99.0) is None
    assert store.claim_due(100.0).id == j2.id

    cancelled = store.cancel(j2.id, now=101.0)
    assert cancelled.state == "cancelled"
    assert store.claim_due(1000.0) is None
    assert store.counts() == {"failed": 1, "cancelled": 1}

    published, _ = store.enqueue(platform="youtube", profile="default", video=str(video), payload=payload(title="Pub"), now=1.0)
    store.claim_due(1.0)
    store.mark_published(published.id, "X", "u", now=1.0)
    with pytest.raises(ConfigurationError):
        store.cancel(published.id)


def test_stale_running_job_is_recovered(video, tmp_path):
    store = JobStore(tmp_path / "q.sqlite")
    job, _ = store.enqueue(platform="youtube", profile="default", video=str(video), payload=payload(), now=1.0)
    store.claim_due(1.0)  # running, updated_at=1.0
    assert store.claim_due(100.0) is None  # not stale yet
    recovered = store.claim_due(1.0 + 3601.0)
    assert recovered is not None and recovered.id == job.id and recovered.resumed_from == "processing"


def test_list_filters_and_counts(video, tmp_path):
    store = JobStore(tmp_path / "q.sqlite")
    store.enqueue(platform="youtube", profile="default", video=str(video), payload=payload())
    store.enqueue(platform="tiktok", profile="default", video=str(video), payload=payload())
    assert [j.platform for j in store.list()] == ["youtube", "tiktok"]
    assert [j.platform for j in store.list(platform="tiktok")] == ["tiktok"]
    assert store.list(state="published") == []
    assert store.counts() == {"pending": 2}
