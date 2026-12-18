"""Account pool & credit-aware scheduler.

State lives in a small SQLite database (gitignored, under the flow-story state dir):
credit balance last *read live from the Flow UI*, reset anchor, cooldown, status.

Rules (from the approved plan):
- The balance is NEVER hardcoded. `credits` is only written from a live driver read.
- An account is skipped when its balance is below the cost of one clip.
- The 24 h credit refresh is anchored on the account's first generation (rolling window),
  so an exhausted account becomes eligible again at `reset_anchor_at + 24 h`.
- Cooldown and 14:00-17:00 UTC peak-hour (non-subscribers only) are honoured.
- Round-robin selection across eligible accounts.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import yaml

from .errors import ConfigError

ACTIVE = "active"
EXHAUSTED = "exhausted"
COOLDOWN = "cooldown"
LOGIN_REQUIRED = "login_required"
BANNED = "banned"
DISABLED = "disabled"

_USABLE = (ACTIVE, EXHAUSTED, COOLDOWN)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    name TEXT PRIMARY KEY,
    email TEXT NOT NULL DEFAULT '',
    subscriber INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    credits REAL,
    credits_updated_at REAL,
    reset_anchor_at REAL,
    cooldown_until REAL,
    status TEXT NOT NULL DEFAULT 'active',
    last_used_at REAL,
    last_error TEXT,
    generations INTEGER NOT NULL DEFAULT 0,
    pick_seq INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    account TEXT,
    kind TEXT NOT NULL,
    detail TEXT
);
"""


@dataclass
class Account:
    name: str
    email: str = ""
    subscriber: bool = False
    enabled: bool = True


def load_accounts(path: str | Path) -> list[Account]:
    """Load accounts.yaml. Passwords/secrets are refused: sessions live outside the repo."""
    p = Path(path)
    if not p.is_file():
        raise ConfigError(f"accounts file not found: {p}")
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    entries = data.get("accounts") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        raise ConfigError("accounts.yaml must contain a non-empty 'accounts' list")
    accounts: list[Account] = []
    seen: set[str] = set()
    forbidden = {"password", "passwd", "pwd", "secret", "totp_secret", "credentials"}
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("name"):
            raise ConfigError("each account needs a 'name'")
        bad = forbidden.intersection({str(k).lower() for k in entry})
        if bad:
            raise ConfigError(
                f"account {entry['name']}: refusing to load {sorted(bad)} from accounts.yaml; "
                "passwords must never be stored in the repo — use `flow-story login --account <name>`"
            )
        name = str(entry["name"]).strip()
        if name in seen:
            raise ConfigError(f"duplicate account name: {name}")
        seen.add(name)
        accounts.append(
            Account(
                name=name,
                email=str(entry.get("email", "")),
                subscriber=bool(entry.get("subscriber", False)),
                enabled=bool(entry.get("enabled", True)),
            )
        )
    return accounts


def _utc_hour(ts: float) -> int:
    return datetime.fromtimestamp(ts, tz=timezone.utc).hour


class AccountPool:
    def __init__(
        self,
        db_path: str | Path,
        accounts: list[Account],
        cost_per_clip: int,
        *,
        peak_guard: bool = True,
        peak_hours_utc: tuple[int, int] = (14, 17),
        reset_hours: float = 24.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if cost_per_clip <= 0:
            raise ConfigError("cost_per_clip must be > 0")
        self.db_path = str(db_path)
        self.cost = float(cost_per_clip)
        self.peak_guard = peak_guard
        self.peak_hours = (int(peak_hours_utc[0]), int(peak_hours_utc[1]))
        self.reset_hours = float(reset_hours)
        self._clock = clock
        self._lock = threading.RLock()
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self.upsert_accounts(accounts)

    # -- helpers -----------------------------------------------------------
    def now(self) -> float:
        return float(self._clock())

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _log(self, kind: str, account: str | None, detail: str = "", ts: float | None = None) -> None:
        self._conn.execute(
            "INSERT INTO events(ts, account, kind, detail) VALUES (?,?,?,?)",
            (self.now() if ts is None else ts, account, kind, detail),
        )

    def upsert_accounts(self, accounts: list[Account]) -> None:
        with self._lock:
            for acc in accounts:
                self._conn.execute(
                    "INSERT INTO accounts(name, email, subscriber, enabled) VALUES (?,?,?,?) "
                    "ON CONFLICT(name) DO UPDATE SET email=excluded.email, "
                    "subscriber=excluded.subscriber, enabled=excluded.enabled",
                    (acc.name, acc.email, int(acc.subscriber), int(acc.enabled)),
                )
            self._conn.commit()

    def get(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM accounts WHERE name=?", (name,)).fetchone()
            return dict(row) if row else None

    def rows(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute("SELECT * FROM accounts ORDER BY name")]

    def events(self, account: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if account:
                cur = self._conn.execute("SELECT * FROM events WHERE account=? ORDER BY id", (account,))
            else:
                cur = self._conn.execute("SELECT * FROM events ORDER BY id")
            return [dict(r) for r in cur]

    # -- state transitions -------------------------------------------------
    def _peak_blocked(self, row: dict[str, Any], now: float) -> bool:
        if not self.peak_guard or row["subscriber"]:
            return False
        hour = _utc_hour(now)
        return self.peak_hours[0] <= hour < self.peak_hours[1]

    def _peak_end(self, now: float) -> float:
        dt = datetime.fromtimestamp(now, tz=timezone.utc)
        end = dt.replace(hour=self.peak_hours[1], minute=0, second=0, microsecond=0)
        return end.timestamp()

    def _defer_peak(self, row: dict[str, Any], ts: float) -> float:
        if self.peak_guard and not row["subscriber"] and self.peak_hours[0] <= _utc_hour(ts) < self.peak_hours[1]:
            return self._peak_end(ts)
        return ts

    def _reset_at(self, row: dict[str, Any]) -> float | None:
        if row["reset_anchor_at"] is None:
            return None
        return float(row["reset_anchor_at"]) + self.reset_hours * 3600.0

    def _eligible(self, row: dict[str, Any], now: float) -> bool:
        if not row["enabled"] or row["status"] not in _USABLE:
            return False
        if row["cooldown_until"] is not None and row["cooldown_until"] > now:
            return False
        if row["status"] == COOLDOWN:
            # cooldown expired: usable again (status flips back on the next state write)
            pass
        credits = row["credits"]
        if row["status"] == EXHAUSTED or (credits is not None and credits < self.cost):
            reset_at = self._reset_at(row)
            # eligible again only once the rolling 24 h window has passed (re-read balance)
            if reset_at is None or now < reset_at:
                return False
        if self._peak_blocked(row, now):
            return False
        return True

    def _account(self, row: dict[str, Any]) -> Account:
        return Account(
            name=row["name"],
            email=row["email"],
            subscriber=bool(row["subscriber"]),
            enabled=bool(row["enabled"]),
        )

    # -- public API --------------------------------------------------------
    def pick(self, now: float | None = None) -> Account | None:
        """Round-robin pick of an eligible account, or None when nothing is usable now."""
        now = self.now() if now is None else float(now)
        with self._lock:
            rows = [dict(r) for r in self._conn.execute("SELECT * FROM accounts")]
            eligible = [r for r in rows if self._eligible(r, now)]
            if not eligible:
                return None
            eligible.sort(key=lambda r: (r["pick_seq"], r["name"]))
            chosen = eligible[0]
            next_seq = max((r["pick_seq"] for r in rows), default=0) + 1
            self._conn.execute(
                "UPDATE accounts SET last_used_at=?, pick_seq=? WHERE name=?", (now, next_seq, chosen["name"])
            )
            self._log("pick", chosen["name"], f"credits={chosen['credits']}", now)
            self._conn.commit()
            return self._account(chosen)

    def set_balance(self, name: str, credits: float | None, now: float | None = None) -> dict[str, Any]:
        """Record a LIVE credit balance read for `name` (never a hardcoded value)."""
        now = self.now() if now is None else float(now)
        with self._lock:
            row = self.get(name)
            if row is None:
                raise ConfigError(f"unknown account: {name}")
            if credits is None:
                return row
            credits = float(credits)
            prev = row["credits"]
            anchor = row["reset_anchor_at"]
            if prev is None or credits > prev:
                anchor = now  # first observation / refreshed tranche starts the rolling clock
            status = row["status"]
            if credits >= self.cost:
                if status in (EXHAUSTED, COOLDOWN):
                    status = ACTIVE
                last_error = None
            else:
                status = EXHAUSTED if status == ACTIVE else status
                last_error = f"balance {credits:g} < cost {self.cost:g}"
            self._conn.execute(
                "UPDATE accounts SET credits=?, credits_updated_at=?, reset_anchor_at=?, "
                "status=?, last_error=? WHERE name=?",
                (credits, now, anchor, status, last_error, name),
            )
            self._log("balance", name, f"credits={credits:g} prev={prev} status={status}", now)
            self._conn.commit()
            return self.get(name)  # type: ignore[return-value]

    def record_generation(self, name: str, credits_after: float | None, now: float | None = None) -> dict[str, Any]:
        """Record one completed generation: spends the clip cost and advances state."""
        now = self.now() if now is None else float(now)
        with self._lock:
            row = self.get(name)
            if row is None:
                raise ConfigError(f"unknown account: {name}")
            prev = row["credits"]
            anchor = row["reset_anchor_at"]
            if anchor is None:
                anchor = now  # first generation in this tranche starts the rolling 24 h clock
            after = credits_after if credits_after is not None else (
                None if prev is None else max(0.0, float(prev) - self.cost)
            )
            status = row["status"]
            if after is not None and after < self.cost:
                status = EXHAUSTED
            elif after is not None and status == EXHAUSTED:
                status = ACTIVE
            self._conn.execute(
                "UPDATE accounts SET credits=?, credits_updated_at=?, reset_anchor_at=?, status=?, "
                "last_used_at=?, generations=generations+1 WHERE name=?",
                (after if after is not None else prev, now, anchor, status, now, name),
            )
            self._log("generation", name, f"credits_after={after} status={status}", now)
            self._conn.commit()
            return self.get(name)  # type: ignore[return-value]

    def defer_reset(self, name: str, now: float | None = None) -> None:
        """Push an exhausted account's reset anchor forward (balance still low after reset)."""
        now = self.now() if now is None else float(now)
        with self._lock:
            self._conn.execute(
                "UPDATE accounts SET reset_anchor_at=? WHERE name=? AND status=?", (now, name, EXHAUSTED)
            )
            self._log("defer_reset", name, f"new anchor={now}", now)
            self._conn.commit()

    def mark_cooldown(self, name: str, until: float, reason: str = "", now: float | None = None) -> None:
        now = self.now() if now is None else float(now)
        with self._lock:
            self._conn.execute(
                "UPDATE accounts SET cooldown_until=?, status=CASE WHEN status=? THEN ? ELSE status END, "
                "last_error=? WHERE name=?",
                (float(until), ACTIVE, COOLDOWN, reason, name),
            )
            self._log("cooldown", name, f"until={until} reason={reason}", now)
            self._conn.commit()

    def mark_status(self, name: str, status: str, reason: str = "", now: float | None = None) -> None:
        if status not in (ACTIVE, EXHAUSTED, COOLDOWN, LOGIN_REQUIRED, BANNED, DISABLED):
            raise ConfigError(f"unknown status: {status}")
        now = self.now() if now is None else float(now)
        with self._lock:
            self._conn.execute(
                "UPDATE accounts SET status=?, last_error=?, "
                "cooldown_until=CASE WHEN ?='cooldown' THEN COALESCE(cooldown_until, ?) ELSE cooldown_until END "
                "WHERE name=?",
                (status, reason or None, status, now, name),
            )
            self._log("status", name, f"{status} {reason}".strip(), now)
            self._conn.commit()

    def _next_for_row(self, row: dict[str, Any], now: float) -> float | None:
        if not row["enabled"] or row["status"] in (BANNED, DISABLED, LOGIN_REQUIRED):
            return None
        credits = row["credits"]
        if row["cooldown_until"] is not None and row["cooldown_until"] > now:
            candidate = float(row["cooldown_until"])
        elif row["status"] == EXHAUSTED or (credits is not None and credits < self.cost):
            if self._eligible(row, now):
                candidate = now
            else:
                candidate = self._reset_at(row) or now
        else:
            candidate = now
        candidate = self._defer_peak(row, candidate)
        return max(candidate, now)

    def next_available_at(self, now: float | None = None) -> tuple[Account, float] | None:
        """Earliest moment any account can be used again (after reset, cooldown or peak end)."""
        now = self.now() if now is None else float(now)
        best: tuple[Account, float] | None = None
        for row in self.rows():
            candidate = self._next_for_row(row, now)
            if candidate is None:
                continue
            if best is None or candidate < best[1]:
                best = (self._account(row), candidate)
        return best

    def snapshot(self, now: float | None = None) -> list[dict[str, Any]]:
        now = self.now() if now is None else float(now)
        out = []
        for row in self.rows():
            out.append(
                {
                    "name": row["name"],
                    "status": row["status"],
                    "credits": row["credits"],
                    "generations": row["generations"],
                    "cooldown_until": row["cooldown_until"],
                    "reset_anchor_at": row["reset_anchor_at"],
                    "next_eligible_at": None if self._eligible(row, now) else self._next_for_row(row, now),
                    "last_error": row["last_error"],
                }
            )
        return out
