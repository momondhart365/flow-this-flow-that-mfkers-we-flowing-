"""Local SQLite job queue for scheduled / resumable / retried publishes.

States: pending -> running -> processing -> published | failed | needs_auth (cancelled).
Idempotency: a unique key per (platform, profile, video sha256, part, title, scheduled_at)
means re-running `upload --at T` never duplicates jobs, and a published job is never
re-published. A job with a `remote_id` is always resumed by POLLING, never re-initialised.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from .errors import ConfigurationError

STATES = ("pending", "running", "processing", "published", "failed", "needs_auth", "cancelled")
ACTIVE_STATES = ("pending", "processing", "running", "needs_auth")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idem_key TEXT NOT NULL UNIQUE,
    platform TEXT NOT NULL,
    profile TEXT NOT NULL DEFAULT 'default',
    video TEXT NOT NULL,
    part_index INTEGER NOT NULL DEFAULT 1,
    part_count INTEGER NOT NULL DEFAULT 1,
    payload TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    scheduled_at REAL,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    remote_id TEXT,
    url TEXT,
    error TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    next_attempt_at REAL,
    published_at REAL
);
CREATE INDEX IF NOT EXISTS idx_jobs_state ON jobs(state, scheduled_at, next_attempt_at);
"""


@dataclass
class Job:
    id: int
    idem_key: str
    platform: str
    profile: str
    video: str
    part_index: int
    part_count: int
    payload: str
    state: str
    scheduled_at: float | None
    attempts: int
    max_attempts: int
    remote_id: str | None
    url: str | None
    error: str | None
    created_at: float
    updated_at: float
    next_attempt_at: float | None
    published_at: float | None
    resumed_from: str | None = None  # transient: state before claim_due

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("resumed_from", None)
        return d


def make_idem_key(platform: str, profile: str, video_sha256: str, part_index: int, title: str, scheduled_at: float | None) -> str:
    raw = f"{platform}|{profile}|{video_sha256}|{part_index}|{title}|{scheduled_at if scheduled_at is not None else 'now'}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class JobStore:
    def __init__(self, db_path: str | Path, *, clock: Callable[[], float] = time.time) -> None:
        self.db_path = str(db_path)
        self._clock = clock
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def now(self) -> float:
        return float(self._clock())

    def close(self) -> None:
        self._conn.close()

    # -- helpers -----------------------------------------------------------
    def _row(self, row: sqlite3.Row | None) -> Job | None:
        if row is None:
            return None
        data = dict(row)
        return Job(**{k: data.get(k) for k in Job.__dataclass_fields__ if k in data})

    def _one(self, job_id: int) -> Job:
        job = self._row(self._conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
        if job is None:
            raise ConfigurationError(f"job {job_id} not found")
        return job

    # -- enqueue / query ---------------------------------------------------
    def enqueue(
        self,
        *,
        platform: str,
        profile: str,
        video: str,
        payload: str | dict[str, Any],
        scheduled_at: float | None = None,
        max_attempts: int = 3,
        part_index: int = 1,
        part_count: int = 1,
        video_sha256: str | None = None,
        title: str | None = None,
        now: float | None = None,
    ) -> tuple[Job, bool]:
        """Insert a job unless the same (platform, profile, video, part, title, schedule) exists."""
        now = self.now() if now is None else float(now)
        payload_text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, sort_keys=True)
        title_for_key = title
        if title_for_key is None:
            try:
                title_for_key = str(json.loads(payload_text).get("title") or "")
            except json.JSONDecodeError:
                title_for_key = ""
        digest = video_sha256 or file_sha256(video)
        key = make_idem_key(platform, profile, digest, part_index, title_for_key, scheduled_at)
        existing = self._row(self._conn.execute("SELECT * FROM jobs WHERE idem_key=?", (key,)).fetchone())
        if existing is not None:
            return existing, False
        cur = self._conn.execute(
            "INSERT INTO jobs(idem_key, platform, profile, video, part_index, part_count, payload, state, scheduled_at, "
            "attempts, max_attempts, created_at, updated_at, next_attempt_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, platform, profile, str(video), part_index, part_count, payload_text, "pending", scheduled_at, 0, max_attempts, now, now, scheduled_at),
        )
        self._conn.commit()
        return self._one(int(cur.lastrowid)), True

    def get(self, job_id: int) -> Job:
        return self._one(job_id)

    def list(self, *, state: str | None = None, platform: str | None = None, profile: str | None = None) -> list[Job]:
        sql = "SELECT * FROM jobs WHERE 1=1"
        params: list[Any] = []
        if state:
            sql += " AND state=?"
            params.append(state)
        if platform:
            sql += " AND platform=?"
            params.append(platform)
        if profile:
            sql += " AND profile=?"
            params.append(profile)
        sql += " ORDER BY id"
        return [j for j in (self._row(r) for r in self._conn.execute(sql, params)) if j is not None]

    def counts(self) -> dict[str, int]:
        rows = self._conn.execute("SELECT state, COUNT(*) AS n FROM jobs GROUP BY state").fetchall()
        return {str(r["state"]): int(r["n"]) for r in rows}

    # -- state transitions -------------------------------------------------
    def claim_due(self, now: float | None = None) -> Job | None:
        """Claim the next job that is due: pending (scheduled <= now), processing poll, or stale running."""
        now = self.now() if now is None else float(now)
        stale_before = now - 3600.0
        row = self._conn.execute(
            "SELECT * FROM jobs WHERE "
            "(state='pending' AND (scheduled_at IS NULL OR scheduled_at <= ?) AND (next_attempt_at IS NULL OR next_attempt_at <= ?)) "
            "OR (state='processing' AND (next_attempt_at IS NULL OR next_attempt_at <= ?)) "
            "OR (state='running' AND updated_at <= ?) "
            "ORDER BY COALESCE(scheduled_at, created_at), id LIMIT 1",
            (now, now, now, stale_before),
        ).fetchone()
        if row is None:
            return None
        job = self._row(row)
        assert job is not None
        prev = job.state
        attempts = job.attempts if prev == "processing" else job.attempts + 1
        self._conn.execute(
            "UPDATE jobs SET state='running', attempts=?, updated_at=? WHERE id=?", (attempts, now, job.id)
        )
        self._conn.commit()
        claimed = self._one(job.id)
        claimed.resumed_from = "processing" if prev in ("processing", "running") else prev
        return claimed

    def mark_processing(self, job_id: int, remote_id: str | None, *, next_attempt_at: float | None, now: float | None = None) -> Job:
        now = self.now() if now is None else float(now)
        self._conn.execute(
            "UPDATE jobs SET state='processing', remote_id=COALESCE(?, remote_id), next_attempt_at=?, updated_at=?, error=NULL WHERE id=?",
            (remote_id, next_attempt_at, now, job_id),
        )
        self._conn.commit()
        return self._one(job_id)

    def mark_published(self, job_id: int, remote_id: str | None, url: str | None, *, now: float | None = None, detail: str = "") -> Job:
        now = self.now() if now is None else float(now)
        self._conn.execute(
            "UPDATE jobs SET state='published', remote_id=COALESCE(?, remote_id), url=?, published_at=?, updated_at=?, error=NULL, next_attempt_at=NULL WHERE id=?",
            (remote_id, url, now, now, job_id),
        )
        self._conn.commit()
        return self._one(job_id)

    def mark_failed(self, job_id: int, error: str, *, now: float | None = None) -> Job:
        now = self.now() if now is None else float(now)
        self._conn.execute(
            "UPDATE jobs SET state='failed', error=?, updated_at=?, next_attempt_at=NULL WHERE id=?",
            (error, now, job_id),
        )
        self._conn.commit()
        return self._one(job_id)

    def mark_needs_auth(self, job_id: int, error: str, *, now: float | None = None) -> Job:
        now = self.now() if now is None else float(now)
        self._conn.execute(
            "UPDATE jobs SET state='needs_auth', error=?, updated_at=?, next_attempt_at=NULL WHERE id=?",
            (error, now, job_id),
        )
        self._conn.commit()
        return self._one(job_id)

    def retry(self, job_id: int, error: str, *, next_attempt_at: float, now: float | None = None, keep_processing: bool = False) -> Job:
        """Put a failed attempt back to pending (keeps remote_id so the resume polls)."""
        now = self.now() if now is None else float(now)
        self._conn.execute(
            "UPDATE jobs SET state=?, error=?, next_attempt_at=?, updated_at=? WHERE id=?",
            ("processing" if keep_processing else "pending", error, next_attempt_at, now, job_id),
        )
        self._conn.commit()
        return self._one(job_id)

    def cancel(self, job_id: int, *, now: float | None = None) -> Job:
        now = self.now() if now is None else float(now)
        job = self._one(job_id)
        if job.state in ("published",):
            raise ConfigurationError(f"job {job_id} is already published; cannot cancel")
        self._conn.execute("UPDATE jobs SET state='cancelled', updated_at=? WHERE id=?", (now, job_id))
        self._conn.commit()
        return self._one(job_id)

    def requeue(self, job_id: int, *, now: float | None = None) -> Job:
        """Re-queue a needs_auth / failed / cancelled job for another attempt (e.g. after re-auth)."""
        now = self.now() if now is None else float(now)
        job = self._one(job_id)
        if job.state in ("pending", "processing", "running"):
            raise ConfigurationError(f"job {job_id} is already active ({job.state})")
        self._conn.execute(
            "UPDATE jobs SET state=?, error=NULL, next_attempt_at=?, updated_at=?, attempts=0 WHERE id=?",
            ("processing" if job.remote_id else "pending", now, now, job_id),
        )
        self._conn.commit()
        return self._one(job_id)
