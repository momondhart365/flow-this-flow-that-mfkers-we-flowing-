"""Queue runner + immediate publish helper.

`run_queue(store, uploaders, now=...)` claims due jobs until none are left:
  * job.remote_id set            -> `uploader.poll(remote_id, req)` (resume: never re-init)
  * otherwise                    -> `uploader.publish(req)`
Results update the job: published / processing (poll again after poll_interval) /
pending (retry with backoff) / failed / needs_auth.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from .config import UploaderConfig
from .errors import (
    AuthError,
    InvalidRequestError,
    MediaError,
    PolicyBlockedError,
    QuotaExceededError,
    RateLimitedError,
    TransientError,
    UploadError,
    ValidationError,
)
from .platforms.base import PublishRequest, PublishResult, Uploader
from .queue import Job, JobStore


@dataclass
class RunSummary:
    processed: int = 0
    published: int = 0
    processing: int = 0
    retried: int = 0
    failed: int = 0
    needs_auth: int = 0
    jobs: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _log_noop(msg: str) -> None:
    return


def _requeue_or_fail(store: JobStore, job: Job, exc: UploadError, now: float, cfg: UploaderConfig, log: Callable[[str], None]) -> str:
    delay = cfg.queue.backoff_seconds * (2 ** max(0, job.attempts - 1))
    if isinstance(exc, RateLimitedError) and exc.retry_after:
        delay = max(delay, float(exc.retry_after))
    if job.attempts >= job.max_attempts:
        store.mark_failed(job.id, f"{type(exc).__name__}: {exc}")
        log(f"[queue] job {job.id} ({job.platform}) failed after {job.attempts} attempts: {exc}")
        return "failed"
    store.retry(job.id, f"{type(exc).__name__}: {exc}", next_attempt_at=now + delay, now=now, keep_processing=bool(job.remote_id))
    log(f"[queue] job {job.id} ({job.platform}) retry {job.attempts}/{job.max_attempts} in {delay:g}s: {exc}")
    return "retried"


def run_queue(
    store: JobStore,
    uploaders: dict[str, Uploader],
    cfg: UploaderConfig,
    *,
    now: float | None = None,
    clock: Callable[[], float] = time.time,
    log: Callable[[str], None] = _log_noop,
    max_iterations: int = 1000,
) -> RunSummary:
    """Process every job that is due at `now` (single pass; safe to call from cron)."""
    now = float(clock()) if now is None else float(now)
    summary = RunSummary()
    for _ in range(max_iterations):
        job = store.claim_due(now)
        if job is None:
            break
        summary.processed += 1
        uploader = uploaders.get(job.platform)
        if uploader is None:
            store.mark_failed(job.id, f"no uploader configured for {job.platform}")
            summary.failed += 1
            summary.jobs.append(_job_row(store.get(job.id)))
            continue
        try:
            req = PublishRequest.from_json(job.payload)
        except Exception as exc:  # noqa: BLE001
            store.mark_failed(job.id, f"invalid stored payload: {exc}")
            summary.failed += 1
            summary.jobs.append(_job_row(store.get(job.id)))
            continue
        try:
            if job.remote_id:
                result = uploader.poll(job.remote_id, req)
            else:
                result = uploader.publish(req)
            outcome = _apply_result(store, job, result, now, cfg, log)
        except AuthError as exc:
            store.mark_needs_auth(job.id, f"{type(exc).__name__}: {exc}")
            log(f"[queue] job {job.id} ({job.platform}) needs auth: {exc}")
            outcome = "needs_auth"
        except (RateLimitedError, TransientError) as exc:
            outcome = _requeue_or_fail(store, job, exc, now, cfg, log)
        except (QuotaExceededError, PolicyBlockedError, InvalidRequestError, ValidationError, MediaError) as exc:
            store.mark_failed(job.id, f"{type(exc).__name__}: {exc}")
            log(f"[queue] job {job.id} ({job.platform}) failed: {exc}")
            outcome = "failed"
        except UploadError as exc:
            if getattr(exc, "retryable", False):
                outcome = _requeue_or_fail(store, job, exc, now, cfg, log)
            else:
                store.mark_failed(job.id, f"{type(exc).__name__}: {exc}")
                log(f"[queue] job {job.id} ({job.platform}) failed: {exc}")
                outcome = "failed"
        setattr(summary, outcome, getattr(summary, outcome) + 1)
        summary.jobs.append(_job_row(store.get(job.id)))
    return summary


def _apply_result(store: JobStore, job: Job, result: PublishResult, now: float, cfg: UploaderConfig, log: Callable[[str], None]) -> str:
    if result.state == "published":
        store.mark_published(job.id, result.remote_id, result.url, now=now, detail=result.detail)
        log(f"[queue] job {job.id} ({job.platform}) published: {result.remote_id} {result.url or ''}".rstrip())
        return "published"
    if result.state == "processing":
        store.mark_processing(job.id, result.remote_id, next_attempt_at=now + cfg.queue.poll_interval_seconds, now=now)
        log(f"[queue] job {job.id} ({job.platform}) processing: {result.remote_id} ({result.detail})")
        return "processing"
    store.mark_failed(job.id, f"platform reported failure: {result.detail}")
    log(f"[queue] job {job.id} ({job.platform}) failed: {result.detail}")
    return "failed"


def _job_row(job: Job) -> dict[str, Any]:
    d = job.to_dict()
    d["payload"] = "<stored>"  # never echo payloads in summaries/logs
    return d


def publish_now(
    uploader: Uploader,
    req: PublishRequest,
    *,
    poll_interval: float = 5.0,
    max_polls: int = 60,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
    log: Callable[[str], None] = _log_noop,
) -> PublishResult:
    """Publish immediately and poll until published/failed (or max_polls)."""
    result = uploader.publish(req)
    polls = 0
    while result.state == "processing" and result.remote_id and polls < max_polls:
        polls += 1
        log(f"[upload] {req.platform} {req.part_index}/{req.part_count} processing ({result.detail}); poll {polls}/{max_polls}")
        sleep(poll_interval)
        result = uploader.poll(result.remote_id, req)
    return result
