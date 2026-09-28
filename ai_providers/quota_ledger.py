"""Persistent atomic request reservations shared by all BookDesk workers."""
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from contextlib import contextmanager

PACIFIC = ZoneInfo("America/Los_Angeles")


def day_bounds(now: float) -> tuple[float, float]:
    local = datetime.fromtimestamp(now, PACIFIC)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


class QuotaLedger:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS calls (scope TEXT, at REAL, tokens INTEGER)")
            db.execute("CREATE INDEX IF NOT EXISTS calls_scope_at ON calls(scope, at)")
            db.execute("CREATE TABLE IF NOT EXISTS cooldowns (scope TEXT PRIMARY KEY, until REAL)")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        try:
            yield db
        finally:
            db.close()

    def reserve(self, scope: str, tokens: int, rpm: int, tpm: int, rpd: int,
                now: float | None = None, parent_scope: str | None = None) -> float:
        """Return 0 on reservation, otherwise earliest retry time. Never refund failures."""
        now = time.time() if now is None else now
        if tokens > tpm:
            raise ValueError("This request exceeds the configured TPM budget; reduce chunk/context size")
        day_start, day_end = day_bounds(now)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                blocked = db.execute("SELECT MAX(until) FROM cooldowns WHERE scope IN (?, ?)",
                                     (scope, parent_scope or scope)).fetchone()[0] or 0
                count = db.execute("SELECT COUNT(*) FROM calls WHERE scope=? AND at>=?",
                                   (scope, day_start)).fetchone()[0]
                if blocked > now or count >= rpd:
                    return max(blocked, day_end if count >= rpd else now)
                recent = db.execute("SELECT at, tokens FROM calls WHERE scope=? AND at>? ORDER BY at",
                                    (scope, now - 60)).fetchall()
                total = sum(row[1] for row in recent)
                if len(recent) >= rpm or total + tokens > tpm:
                    remaining = len(recent)
                    for at, used in recent:
                        remaining -= 1
                        total -= used
                        if remaining < rpm and total + tokens <= tpm:
                            return at + 60.01
                db.execute("INSERT INTO calls VALUES (?, ?, ?)", (scope, now, tokens))
                db.execute("DELETE FROM calls WHERE at<?", (day_start - 86400,))
                return 0
            finally:
                db.commit()

    def block(self, scope: str, until: float):
        with self.connect() as db:
            db.execute("INSERT INTO cooldowns VALUES (?, ?) ON CONFLICT(scope) DO UPDATE SET until=MAX(until, excluded.until)",
                       (scope, until))

    def usage(self, scope: str, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        start, reset = day_bounds(now)
        with self.connect() as db:
            count = db.execute("SELECT COUNT(*) FROM calls WHERE scope=? AND at>=?", (scope, start)).fetchone()[0]
            blocked = db.execute("SELECT until FROM cooldowns WHERE scope=?", (scope,)).fetchone()
        return {"requests_today": count, "daily_reset_at": reset,
                "retry_at": blocked[0] if blocked and blocked[0] > now else None}
