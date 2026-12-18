"""Generation orchestrator: scenes × account pool, resumable, retries, clip manifest.

The job state (`<out_dir>/job.json`) is written atomically after every scene, so a crash
or credit exhaustion simply resumes where it stopped (`flow-story generate` again later,
or `flow-story run`).
"""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .driver.base import FlowDriver, GeneratedClip
from .errors import (
    AccountBannedError,
    AuthRequiredError,
    CaptchaOrBlockError,
    ConfigurationError,
    ContentBlockedError,
    CreditsExhaustedError,
    DriverError,
    FlowAccessUnavailableError,
    HostMigratedError,
    PeakHoursBlockedError,
    RateLimitedError,
    TransientDriverError,
)
from .pool import BANNED, EXHAUSTED, LOGIN_REQUIRED, AccountPool
from .utils import probe_duration, sha256_file

JOB_VERSION = 1


@dataclass
class JobResult:
    status: str  # "complete" | "paused_waiting_for_credits" | "failed"
    done: int
    total: int
    clips: list[dict[str, Any]] = field(default_factory=list)
    resume_at: float | None = None
    stop_reason: str | None = None
    per_account: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "done": self.done,
            "total": self.total,
            "clips": self.clips,
            "resume_at": self.resume_at,
            "stop_reason": self.stop_reason,
            "per_account": self.per_account,
        }


class JobStore:
    """Atomic JSON job store for one generation run."""

    def __init__(self, path: str | Path, scene_ids: list[str]) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.data: dict[str, Any] = {"version": JOB_VERSION, "scenes": {}, "order": list(scene_ids)}
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                loaded = None
            if isinstance(loaded, dict) and loaded.get("order") == list(scene_ids):
                self.data = loaded
            else:
                # scene plan changed -> keep the old file for inspection, start a new job
                backup = self.path.with_suffix(".stale.json")
                self.path.replace(backup)
        for sid in scene_ids:
            self.data["scenes"].setdefault(sid, {"status": "pending", "attempts": 0})

    def update(self, scene_id: str, record: dict[str, Any]) -> None:
        with self.lock:
            self.data["scenes"][scene_id] = record
            self._save()

    def get(self, scene_id: str) -> dict[str, Any]:
        with self.lock:
            return dict(self.data["scenes"][scene_id])

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    def clips_in_order(self) -> list[dict[str, Any]]:
        out = []
        for sid in self.data["order"]:
            rec = self.data["scenes"].get(sid, {})
            if rec.get("status") == "done":
                out.append(rec)
        return out


def _scene_outcome(rec: dict[str, Any]) -> str:
    return rec.get("status", "pending")


def _record_success(store: JobStore, scene: dict[str, Any], clip: GeneratedClip, credits_after: float | None, attempt: int) -> dict[str, Any]:
    duration = clip.duration or probe_duration(clip.path)
    rec = {
        "scene_id": scene["id"],
        "status": "done",
        "path": str(Path(clip.path).resolve()),
        "duration": float(duration),
        "sha256": sha256_file(clip.path),
        "account": clip.account,
        "attempts": attempt,
        "credits_after": credits_after,
        "media_id": clip.meta.get("media_id"),
    }
    store.update(scene["id"], rec)
    return rec


def run_generation(
    scenes_doc: dict[str, Any],
    driver: FlowDriver,
    pool: AccountPool,
    out_dir: str | Path,
    *,
    cost: float | None = None,
    concurrency: int = 3,
    max_attempts: int = 2,
    clock: Callable[[], float] = time.time,
    log: Callable[[str], None] = lambda msg: None,
    job_path: str | Path | None = None,
) -> JobResult:
    """Generate (or resume generating) a clip for every scene in `scenes_doc`.

    Returns a JobResult. `paused_waiting_for_credits` means the pool has no eligible
    account right now; re-run later (after `resume_at`) to continue from job.json.
    """
    out_dir = Path(out_dir)
    clips_dir = out_dir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    cost = float(pool.cost if cost is None else cost)
    scenes = scenes_doc["scenes"]
    scene_ids = [s["id"] for s in scenes]
    store = JobStore(job_path or (out_dir / "job.json"), scene_ids)

    pending: list[dict[str, Any]] = []
    for scene in scenes:
        rec = store.get(scene["id"])
        if rec.get("status") == "done" and Path(rec.get("path", "")).is_file():
            continue
        pending.append(scene)

    if not pending:
        return _finish(store, scenes, "complete", clock)

    state_lock = threading.Lock()
    stop_event = threading.Event()
    pause_info: dict[str, Any] = {"resume_at": None, "reason": None}
    pending_iter = iter(pending)
    current_idx = {"n": 0}

    def claim() -> dict[str, Any] | None:
        with state_lock:
            if stop_event.is_set():
                return None
            return next(pending_iter, None)

    def process_scene(scene: dict[str, Any]) -> None:
        sid = scene["id"]
        rec = store.get(sid)
        attempts = int(rec.get("attempts", 0))
        skip_budget = max(20, len(pool.rows()) * (max_attempts + 2))
        skips = 0

        def paused(reason: str) -> None:
            now = float(clock())
            nxt = pool.next_available_at(now)
            with state_lock:
                if pause_info["resume_at"] is None or (nxt and nxt[1] < (pause_info["resume_at"] or float("inf"))):
                    pause_info["resume_at"] = nxt[1] if nxt else None
                    pause_info["reason"] = reason
            stop_event.set()

        while attempts < max_attempts:
            if stop_event.is_set():
                return
            now = float(clock())
            account = pool.pick(now)
            if account is None:
                paused("no eligible account (credits exhausted, cooldown, or peak-hour guard)")
                return
            skips += 1
            if skips > skip_budget:
                paused("too many accounts skipped (balance below cost / auth required); will retry later")
                return
            store.update(sid, {**rec, "attempts": attempts, "last_account": account.name})
            # 1) read the LIVE balance shown by the Flow UI — never a hardcoded number
            try:
                credits = driver.get_credits(account)
            except AuthRequiredError as exc:
                pool.mark_status(account.name, LOGIN_REQUIRED, str(exc), now)
                log(f"[{sid}] {account.name}: session invalid -> login_required ({exc})")
                continue
            except DriverError as exc:
                pool.mark_cooldown(account.name, now + 300, f"credit read failed: {exc}", now)
                log(f"[{sid}] {account.name}: credit read failed ({exc}) -> cooldown 5m")
                continue
            snapshot = pool.set_balance(account.name, credits, now)
            if credits < cost:
                # picked only because its reset window elapsed, yet the live balance is
                # still below cost: re-anchor the reset window instead of spinning on it
                anchor = snapshot.get("reset_anchor_at")
                if anchor is not None and anchor + pool.reset_hours * 3600 <= now:
                    pool.defer_reset(account.name, now)
                log(f"[{sid}] {account.name}: live balance {credits:g} < cost {cost:g} -> skipped")
                continue  # pool marked it exhausted; pick another account
            # 2) generate + wait + download
            attempts += 1
            store.update(sid, {**rec, "attempts": attempts, "last_account": account.name})
            try:
                clip = driver.generate(
                    account,
                    scene_id=sid,
                    prompt=scene["prompt"],
                    model=scenes_doc.get("model") or "veo-3.1-lite",
                    resolution=scenes_doc.get("resolution") or "720p",
                    seconds=int(scene["target_seconds"]),
                    out_dir=clips_dir,
                )
            except CreditsExhaustedError as exc:
                pool.mark_status(account.name, EXHAUSTED, str(exc), now)
                if snapshot.get("reset_anchor_at") is None:
                    pool.record_generation(account.name, 0, now)  # anchors the rolling 24 h window
                log(f"[{sid}] {account.name}: credits exhausted at submit ({exc})")
                continue
            except AuthRequiredError as exc:
                pool.mark_status(account.name, LOGIN_REQUIRED, str(exc), now)
                log(f"[{sid}] {account.name}: auth required ({exc})")
                continue
            except RateLimitedError as exc:
                pool.mark_cooldown(account.name, now + 900, str(exc), now)
                log(f"[{sid}] {account.name}: rate limited -> cooldown 15m ({exc})")
                continue
            except PeakHoursBlockedError as exc:
                pool.mark_cooldown(account.name, now + 3600, str(exc), now)
                log(f"[{sid}] {account.name}: peak-hour block -> cooldown 60m ({exc})")
                continue
            except (CaptchaOrBlockError, AccountBannedError) as exc:
                pool.mark_status(account.name, BANNED, str(exc), now)
                log(f"[{sid}] {account.name}: account blocked/banned ({exc})")
                continue
            except FlowAccessUnavailableError as exc:
                # no entitlement — NOT a ban; park the account for 6 h instead of banning it
                pool.mark_cooldown(account.name, now + 6 * 3600, str(exc), now)
                log(f"[{sid}] {account.name}: no Flow access/entitlement -> cooldown 6h, not banned ({exc})")
                continue
            except HostMigratedError as exc:
                pool.mark_cooldown(account.name, now + 6 * 3600, str(exc), now)
                log(f"[{sid}] {account.name}: Flow host migrated -> cooldown 6h, update gflow-cli ({exc})")
                continue
            except ConfigurationError as exc:
                store.update(sid, {**store.get(sid), "status": "failed", "error": str(exc), "attempts": attempts})
                log(f"[{sid}] gflow refused the request pre-submit, not retrying: {exc}")
                return
            except ContentBlockedError as exc:
                store.update(sid, {**store.get(sid), "status": "failed", "error": str(exc), "attempts": attempts})
                log(f"[{sid}] content blocked, not retrying: {exc}")
                return
            except TransientDriverError as exc:
                pool.mark_cooldown(account.name, now + 60, str(exc), now)
                log(f"[{sid}] {account.name}: transient error ({exc}); retrying")
                continue
            except DriverError as exc:
                pool.mark_cooldown(account.name, now + 600, str(exc), now)
                log(f"[{sid}] {account.name}: driver error ({type(exc).__name__}: {exc})")
                continue
            # 3) record the spend using the post-generation live balance when available
            credits_after = clip.credits_after
            if credits_after is None:
                credits_after = max(0.0, credits - cost)
            pool.record_generation(account.name, credits_after, now)
            rec = _record_success(store, scene, clip, credits_after, attempts)
            log(f"[{sid}] generated by {account.name} -> {clip.path} (balance {credits:g} -> {credits_after:g})")
            return
        store.update(sid, {**store.get(sid), "status": "failed", "error": "max attempts reached"})
        log(f"[{sid}] failed after {attempts} attempts")

    def worker() -> None:
        while True:
            scene = claim()
            if scene is None:
                return
            try:
                process_scene(scene)
            except Exception as exc:  # noqa: BLE001 - never leave a worker dead without a record
                store.update(scene["id"], {**store.get(scene["id"]), "status": "failed", "error": f"{type(exc).__name__}: {exc}"})

    workers = max(1, min(int(concurrency), len(pending)))
    if workers == 1:
        worker()
    else:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="flow-gen") as ex:
            list(ex.map(lambda _: worker(), range(workers)))

    done = sum(1 for s in scenes if store.get(s["id"]).get("status") == "done")
    failed = [s["id"] for s in scenes if store.get(s["id"]).get("status") == "failed"]
    if failed:
        res = _finish(store, scenes, "failed", clock)
        res.stop_reason = f"scenes failed: {', '.join(failed)}"
        return res
    if done == len(scenes):
        return _finish(store, scenes, "complete", clock)
    res = _finish(store, scenes, "paused_waiting_for_credits", clock)
    res.resume_at = pause_info["resume_at"]
    res.stop_reason = pause_info["reason"] or "not all scenes generated"
    return res


def _finish(store: JobStore, scenes: list[dict[str, Any]], status: str, clock: Callable[[], float]) -> JobResult:
    clips = store.clips_in_order()
    per_account: dict[str, int] = {}
    for c in clips:
        per_account[c.get("account", "?")] = per_account.get(c.get("account", "?"), 0) + 1
    manifest = {
        "version": JOB_VERSION,
        "status": status,
        "scene_count": len(scenes),
        "completed": len(clips),
        "clips": [
            {
                "scene_id": c["scene_id"],
                "path": c["path"],
                "sha256": c["sha256"],
                "duration": c["duration"],
                "account": c["account"],
            }
            for c in clips
        ],
        "per_account": per_account,
    }
    mpath = store.path.parent / "manifest.json"
    tmp = mpath.with_suffix(".tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(mpath)
    return JobResult(status=status, done=len(clips), total=len(scenes), clips=clips, per_account=per_account)
