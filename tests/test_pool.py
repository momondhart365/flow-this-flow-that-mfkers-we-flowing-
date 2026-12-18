import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from flow_story.driver.base import FlowDriver, GeneratedClip
from flow_story.errors import AuthRequiredError, ConfigError, ContentBlockedError, CreditsExhaustedError, TransientDriverError
from flow_story.generator import run_generation
from flow_story.planner import plan_scenes
from flow_story.pool import (
    ACTIVE,
    BANNED,
    EXHAUSTED,
    LOGIN_REQUIRED,
    Account,
    AccountPool,
    load_accounts,
)

START = datetime(2026, 1, 15, 8, 0, tzinfo=timezone.utc).timestamp()


class FakeClock:
    def __init__(self, t: float = START):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def make_pool(tmp_path, n=20, credits=50.0, cost=10, clock=None, subscribers=False):
    accounts = [Account(name=f"a{i:02d}", subscriber=subscribers) for i in range(1, n + 1)]
    pool = AccountPool(tmp_path / "pool.sqlite", accounts, cost, peak_guard=True, clock=clock or FakeClock())
    for acc in accounts:
        pool.set_balance(acc.name, credits, clock() if callable(clock) else START)
    return pool, accounts


class DummyDriver(FlowDriver):
    """No ffmpeg: writes 8 bytes per clip; balances mirror the live UI."""

    name = "dummy"

    def __init__(self, balances: dict[str, float], cost: float = 10.0, duration: float = 8.0):
        self.balances = dict(balances)
        self.cost = cost
        self.duration = duration
        self.calls = []
        self.raise_once: dict[str, list[Exception]] = {}

    def login_bootstrap(self, account):
        pass

    def get_credits(self, account):
        return self.balances[account.name]

    def generate(self, account, *, scene_id, prompt, model, resolution, seconds, out_dir):
        excs = self.raise_once.get(scene_id) or []
        if excs:
            exc = excs.pop(0)
            self.calls.append((scene_id, account.name, type(exc).__name__))
            raise exc
        if self.balances[account.name] < self.cost:
            raise CreditsExhaustedError("balance too low")
        self.balances[account.name] -= self.cost
        out = Path(out_dir) / f"{scene_id}.mp4"
        out.write_bytes(b"FAKEMP4!" + scene_id.encode())
        self.calls.append((scene_id, account.name, "ok"))
        return GeneratedClip(
            scene_id=scene_id,
            path=out,
            duration=self.duration,
            credits_after=self.balances[account.name],
            account=account.name,
            handle={"local_path": str(out)},
        )


def _scenes(n: int) -> dict:
    # build a scene doc with n scenes directly from the splitter
    doc = plan_scenes(" ".join(f"Sentence number {i} walks along the shore." for i in range(1, n + 1)), target_seconds=n * 8, scene_seconds=8)
    assert len(doc["scenes"]) == n
    doc["model"] = "veo-3.1-lite"
    doc["resolution"] = "720p"
    return doc


# --- AC3: pool + scheduler ------------------------------------------------------


def test_ac3_no_account_assigned_past_budget_and_resumes_at_reset(tmp_path):
    clock = FakeClock()
    pool, accounts = make_pool(tmp_path, n=20, credits=50.0, cost=10, clock=clock)
    balances = {a.name: 50.0 for a in accounts}
    driver = DummyDriver(balances, cost=10)
    scenes = _scenes(150)  # 150 clips x 10 cr = 1500 cr > 20 accounts x 50 cr = 1000 cr

    result = run_generation(scenes, driver, pool, tmp_path / "out", cost=10, concurrency=1, clock=clock)

    assert result.status == "paused_waiting_for_credits"
    assert result.done == 100
    assert result.total == 150
    assert all(count == 5 for count in result.per_account.values()), result.per_account
    assert len(result.per_account) == 20
    # no account was assigned/generated past its budget
    for acc in accounts:
        row = pool.get(acc.name)
        assert row["generations"] == 5
        assert row["credits"] == 0
        assert row["status"] == EXHAUSTED
    # the 51st generation waits for an account reset: earliest anchor + 24h
    assert result.resume_at == pytest.approx(START + 24 * 3600)

    # nothing can be picked before the reset
    assert pool.pick(START + 24 * 3600 - 1) is None
    # at the reset time the accounts become eligible again (balance is re-read live)
    pick = pool.pick(START + 24 * 3600)
    assert pick is not None

    # simulate the UI refresh: balances are back, clock advanced -> generation resumes
    clock.t = START + 24 * 3600
    for a in accounts:
        driver.balances[a.name] = 50.0
    result2 = run_generation(scenes, driver, pool, tmp_path / "out", cost=10, concurrency=1, clock=clock)
    assert result2.status == "complete"
    assert result2.done == 150
    # job.json is resumable and lists every clip in scene order
    import json

    job = json.loads((tmp_path / "out" / "job.json").read_text())
    assert [job["scenes"][s["id"]]["status"] for s in scenes["scenes"]].count("done") == 150
    manifest = json.loads((tmp_path / "out" / "manifest.json").read_text())
    assert [c["scene_id"] for c in manifest["clips"]] == [s["id"] for s in scenes["scenes"]]
    assert sum(manifest["per_account"].values()) == 150


def test_ac3_still_exhausted_at_reset_pauses_instead_of_failing(tmp_path):
    clock = FakeClock()
    pool, accounts = make_pool(tmp_path, n=2, clock=clock)
    driver = DummyDriver({a.name: 50.0 for a in accounts}, cost=10)
    scenes = _scenes(12)  # 2 accounts x 5 clips = 10 done, 2 pending
    r1 = run_generation(scenes, driver, pool, tmp_path / "out", cost=10, concurrency=1, clock=clock)
    assert r1.status == "paused_waiting_for_credits" and r1.done == 10
    # 24 h later the UI still shows 0 credits for every account (refresh delayed)
    clock.t = START + 24 * 3600
    driver.balances = {a.name: 0.0 for a in accounts}
    r2 = run_generation(scenes, driver, pool, tmp_path / "out", cost=10, concurrency=1, clock=clock)
    assert r2.status == "paused_waiting_for_credits"  # not "failed"
    assert r2.done == 10
    assert r2.resume_at == pytest.approx(START + 2 * 24 * 3600)
    assert all(pool.get(a.name)["status"] == EXHAUSTED for a in accounts)


def test_ac3_cooldown_accounts_are_skipped_until_cooldown_ends(tmp_path):
    clock = FakeClock()
    pool, accounts = make_pool(tmp_path, n=3, clock=clock)
    pool.mark_cooldown("a01", START + 600, "rate limited")
    picks = [pool.pick().name for _ in range(4)]
    assert "a01" not in picks
    assert set(picks) == {"a02", "a03"}
    assert pool.pick(START + 599) is not None
    row = pool.get("a01")
    assert row["status"] == "cooldown" and row["cooldown_until"] == START + 600
    # after cooldown a01 is usable again
    assert "a01" in {pool.pick(START + 600).name for _ in range(3)}
    nxt = pool.next_available_at(START)
    assert nxt is not None and nxt[1] == START


def test_ac3_peak_hours_skip_non_subscribers_but_not_subscribers(tmp_path):
    clock = FakeClock(datetime(2026, 1, 15, 15, 0, tzinfo=timezone.utc).timestamp())
    accounts = [Account(name="free1"), Account(name="free2"), Account(name="sub1", subscriber=True)]
    pool = AccountPool(tmp_path / "pool.sqlite", accounts, 10, peak_guard=True, clock=clock)
    for a in accounts:
        pool.set_balance(a.name, 50, clock())
    # 15:00 UTC: only the subscriber is eligible
    picks = {pool.pick().name for _ in range(3)}
    assert picks == {"sub1"}
    # a pool of only non-subscribers reports 17:00 UTC as the next available moment
    pool2 = AccountPool(tmp_path / "pool2.sqlite", [Account(name="f1"), Account(name="f2")], 10, clock=clock)
    for name in ("f1", "f2"):
        pool2.set_balance(name, 50, clock())
    assert pool2.pick() is None
    nxt = pool2.next_available_at(clock())
    assert nxt is not None and nxt[1] == datetime(2026, 1, 15, 17, 0, tzinfo=timezone.utc).timestamp()
    # 17:00 UTC: the window is over, non-subscribers are eligible again
    assert pool.pick(datetime(2026, 1, 15, 17, 0, tzinfo=timezone.utc).timestamp()) is not None
    # 14:00 is inside the window
    assert pool2.pick(datetime(2026, 1, 15, 14, 0, tzinfo=timezone.utc).timestamp()) is None


def test_ac3_balance_below_cost_is_skipped(tmp_path):
    clock = FakeClock()
    pool, _ = make_pool(tmp_path, n=2, clock=clock)
    pool.set_balance("a01", 5, START)
    assert pool.pick().name == "a02"
    pool.record_generation("a02", 0, START + 1)
    assert pool.pick(START + 2) is None


def test_balance_is_only_ever_written_from_live_reads(tmp_path):
    clock = FakeClock()
    pool, _ = make_pool(tmp_path, n=1, credits=0, clock=clock)
    row = pool.get("a01")
    assert row["credits"] == 0
    # after a generation the balance comes from credits_after (live read) not from 50-cost
    pool.set_balance("a01", 50, START)
    pool.record_generation("a01", 40, START + 5)
    assert pool.get("a01")["credits"] == 40
    pool.record_generation("a01", 30, START + 10)
    assert pool.get("a01")["credits"] == 30
    # no hardcoded 50 anywhere in the package
    import flow_story

    pkg = Path(flow_story.__file__).parent
    import re

    for py in pkg.rglob("*.py"):
        text = py.read_text(encoding="utf-8")
        # no production module may hardcode a balance of 50 ("start_credits=50.0" in the
        # MockDriver / dry-run CLI is a mock-only seed and explicitly excluded)
        assert not re.search(r"(?<!start_)credits\s*=\s*50\b", text), py
        assert not re.search(r"balance\s*=\s*50\b", text), py


def test_round_robin_spreads_generations(tmp_path):
    clock = FakeClock()
    pool, _ = make_pool(tmp_path, n=3, clock=clock)
    picks = [pool.pick().name for _ in range(6)]
    assert picks == ["a01", "a02", "a03", "a01", "a02", "a03"]


def test_reset_at_24h_after_first_generation_anchor(tmp_path):
    clock = FakeClock()
    pool, _ = make_pool(tmp_path, n=1, credits=0, clock=clock)
    # fresh tranche observed at START+100 anchors the rolling 24 h window there
    pool.set_balance("a01", 50, START + 100)
    pool.record_generation("a01", 0, START + 100)
    row = pool.get("a01")
    assert row["status"] == EXHAUSTED and row["reset_anchor_at"] == START + 100
    assert pool.pick(START + 100 + 24 * 3600 - 1) is None
    assert pool.pick(START + 100 + 24 * 3600) is not None


def test_set_balance_new_tranche_resets_anchor(tmp_path):
    clock = FakeClock()
    pool, _ = make_pool(tmp_path, n=1, credits=0, clock=clock)
    pool.record_generation("a01", 0, START)
    assert pool.get("a01")["reset_anchor_at"] == START
    pool.set_balance("a01", 50, START + 30 * 3600)
    row = pool.get("a01")
    assert row["status"] == ACTIVE
    assert row["reset_anchor_at"] == START + 30 * 3600


def test_mark_status_login_required_and_banned_are_not_picked(tmp_path):
    clock = FakeClock()
    pool, _ = make_pool(tmp_path, n=3, clock=clock)
    pool.mark_status("a01", LOGIN_REQUIRED, "session expired")
    pool.mark_status("a02", BANNED, "blocked")
    assert {pool.pick().name for _ in range(3)} == {"a03"}
    assert pool.pick().name == "a03"  # a01/a02 stay unusable; a03 keeps rotating
    nxt = pool.next_available_at(START)
    assert nxt is not None and nxt[0].name == "a03"


# --- generator error handling ---------------------------------------------------


def test_generator_retries_transient_on_next_account(tmp_path):
    clock = FakeClock()
    pool, accounts = make_pool(tmp_path, n=2, clock=clock)
    balances = {a.name: 50.0 for a in accounts}
    driver = DummyDriver(balances)
    driver.raise_once["scene_001"] = [TransientDriverError("timeout")]
    scenes = _scenes(2)
    result = run_generation(scenes, driver, pool, tmp_path / "out", concurrency=1, clock=clock)
    assert result.status == "complete"
    rec = result.clips[0]
    assert rec["scene_id"] == "scene_001" and rec["attempts"] == 2
    # the failing account got a cooldown, the retry went to the other account
    assert pool.get("a01")["cooldown_until"] == START + 60
    assert rec["account"] == "a02"


def test_generator_marks_login_required_and_uses_other_account(tmp_path):
    clock = FakeClock()
    pool, accounts = make_pool(tmp_path, n=2, clock=clock)
    balances = {a.name: 50.0 for a in accounts}
    driver = DummyDriver(balances)
    driver.raise_once["scene_001"] = [AuthRequiredError("sign in again")]
    result = run_generation(_scenes(1), driver, pool, tmp_path / "out", concurrency=1, clock=clock)
    assert result.status == "complete"
    assert pool.get("a01")["status"] == LOGIN_REQUIRED
    assert pool.get("a02")["generations"] == 1


def test_generator_stops_on_content_blocked(tmp_path):
    clock = FakeClock()
    pool, accounts = make_pool(tmp_path, n=2, clock=clock)
    driver = DummyDriver({a.name: 50.0 for a in accounts})
    driver.raise_once["scene_002"] = [ContentBlockedError("policy")]
    result = run_generation(_scenes(2), driver, pool, tmp_path / "out", concurrency=1, clock=clock)
    assert result.status == "failed"
    assert "scene_002" in (result.stop_reason or "")


def test_generator_skips_account_whose_live_balance_is_below_cost(tmp_path):
    clock = FakeClock()
    pool, accounts = make_pool(tmp_path, n=2, credits=50, clock=clock)
    balances = {"a01": 5.0, "a02": 50.0}
    driver = DummyDriver(balances)
    result = run_generation(_scenes(1), driver, pool, tmp_path / "out", concurrency=1, clock=clock)
    assert result.status == "complete"
    assert result.clips[0]["account"] == "a02"
    assert pool.get("a01")["status"] == EXHAUSTED


def test_generator_resume_skips_done_scenes(tmp_path):
    clock = FakeClock()
    pool, accounts = make_pool(tmp_path, n=5, clock=clock)
    balances = {a.name: 50.0 for a in accounts}
    driver = DummyDriver(balances)
    scenes = _scenes(3)
    r1 = run_generation(scenes, driver, pool, tmp_path / "out", concurrency=1, clock=clock, max_attempts=1)
    assert r1.status == "complete"
    n_calls = len(driver.calls)
    r2 = run_generation(scenes, driver, pool, tmp_path / "out", concurrency=1, clock=clock)
    assert r2.status == "complete"
    assert len(driver.calls) == n_calls  # nothing regenerated


# --- accounts.yaml --------------------------------------------------------------


def test_load_accounts_accepts_aliases(tmp_path):
    p = tmp_path / "accounts.yaml"
    p.write_text(yaml.safe_dump({"accounts": [{"name": "a1", "email": "a1@example.com", "subscriber": False}, {"name": "a2"}]}))
    accs = load_accounts(p)
    assert [a.name for a in accs] == ["a1", "a2"]
    assert accs[1].subscriber is False and accs[1].enabled is True


def test_load_accounts_refuses_passwords(tmp_path):
    p = tmp_path / "accounts.yaml"
    p.write_text(yaml.safe_dump({"accounts": [{"name": "a1", "password": "hunter2"}]}))
    with pytest.raises(ConfigError, match="password"):
        load_accounts(p)


def test_load_accounts_rejects_duplicates(tmp_path):
    p = tmp_path / "accounts.yaml"
    p.write_text(yaml.safe_dump({"accounts": [{"name": "a1"}, {"name": "a1"}]}))
    with pytest.raises(ConfigError, match="duplicate"):
        load_accounts(p)


# --- F6: exit 39 / 36 / 11 must not be treated as a ban or a silent generic error ---


def test_generator_access_unavailable_is_cooldown_not_ban(tmp_path):
    from flow_story.errors import FlowAccessUnavailableError

    clock = FakeClock()
    pool, accounts = make_pool(tmp_path, n=2, clock=clock)
    driver = DummyDriver({a.name: 50.0 for a in accounts})
    driver.raise_once["scene_001"] = [FlowAccessUnavailableError("gflow exit 39: no Flow access/entitlement")]
    result = run_generation(_scenes(1), driver, pool, tmp_path / "out", concurrency=1, clock=clock)
    assert result.status == "complete"
    row = pool.get("a01")
    assert row["status"] == "cooldown", row
    assert row["status"] != BANNED
    assert row["cooldown_until"] == START + 6 * 3600
    assert result.clips[0]["account"] == "a02"


def test_generator_host_migrated_cools_down_and_retries(tmp_path):
    from flow_story.errors import HostMigratedError

    clock = FakeClock()
    pool, accounts = make_pool(tmp_path, n=2, clock=clock)
    driver = DummyDriver({a.name: 50.0 for a in accounts})
    driver.raise_once["scene_001"] = [HostMigratedError("gflow exit 36: Flow host migrated")]
    result = run_generation(_scenes(1), driver, pool, tmp_path / "out", concurrency=1, clock=clock)
    assert result.status == "complete"
    assert pool.get("a01")["cooldown_until"] == START + 6 * 3600
    assert result.clips[0]["account"] == "a02"


def test_generator_configuration_error_fails_scene_without_retry(tmp_path):
    from flow_story.errors import ConfigurationError

    clock = FakeClock()
    pool, accounts = make_pool(tmp_path, n=3, clock=clock)
    driver = DummyDriver({a.name: 50.0 for a in accounts})
    driver.raise_once["scene_001"] = [ConfigurationError("gflow exit 11: refused pre-submit")]
    result = run_generation(_scenes(1), driver, pool, tmp_path / "out", concurrency=1, clock=clock, max_attempts=3)
    assert result.status == "failed"
    assert "scene_001" in (result.stop_reason or "")
    assert len(driver.calls) == 1  # no retry on a deterministic pre-submit refusal
    assert all(pool.get(a.name)["status"] == ACTIVE for a in accounts)  # nobody was blamed
