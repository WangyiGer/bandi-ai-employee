"""治理层持久化：三态开关、墙钟、死人开关、拦截词、一次性授权、usage 指标。"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

CST = timezone(timedelta(hours=8))


class GovernanceStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.connection = sqlite3.connect(self.path, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self._init()

    def _init(self) -> None:
        with self._lock, self.connection:
            self.connection.execute("""
                CREATE TABLE IF NOT EXISTS switches (
                  id INTEGER PRIMARY KEY CHECK (id = 1),
                  mode TEXT NOT NULL DEFAULT 'on',
                  wall_clock_window TEXT NOT NULL DEFAULT '00:00-23:59',
                  deadman_ttl_sec INTEGER NOT NULL DEFAULT 0,
                  last_heartbeat TEXT,
                  fail_closed INTEGER NOT NULL DEFAULT 1
                )
            """)
            self.connection.execute("""
                CREATE TABLE IF NOT EXISTS intercept_words (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  word TEXT NOT NULL,
                  scope TEXT NOT NULL DEFAULT 'global',
                  action TEXT NOT NULL DEFAULT 'ask',
                  UNIQUE (word, scope)
                )
            """)
            self.connection.execute("""
                CREATE TABLE IF NOT EXISTS usage (
                  assignee TEXT NOT NULL,
                  stat_date TEXT NOT NULL,
                  runs INTEGER NOT NULL DEFAULT 0,
                  input_tokens INTEGER NOT NULL DEFAULT 0,
                  output_tokens INTEGER NOT NULL DEFAULT 0,
                  cost_micro_usd INTEGER NOT NULL DEFAULT 0,
                  rejected_runs INTEGER NOT NULL DEFAULT 0,
                  PRIMARY KEY (assignee, stat_date)
                )
            """)
            self.connection.execute("""
                CREATE TABLE IF NOT EXISTS grants (
                  dispatch_id TEXT PRIMARY KEY,
                  granted_at TEXT NOT NULL,
                  consumed INTEGER NOT NULL DEFAULT 0
                )
            """)
            self.connection.execute(
                "INSERT OR IGNORE INTO switches (id, mode, wall_clock_window, deadman_ttl_sec, "
                "last_heartbeat, fail_closed) VALUES (1, 'on', '00:00-23:59', 0, ?, 1)",
                (datetime.now(CST).isoformat(timespec="seconds"),),
            )

    def get_switch(self) -> dict:
        with self._lock:
            row = self.connection.execute("SELECT * FROM switches WHERE id = 1").fetchone()
        if row is None:
            raise RuntimeError("governance switch row missing")
        return dict(row)

    def set_switch(self, *, mode: str | None = None, window: str | None = None,
                   deadman_ttl_sec: int | None = None, last_heartbeat: str | None = None) -> dict:
        current = self.get_switch()
        next_mode = current["mode"] if mode is None else mode
        if next_mode not in ("on", "off", "ask"):
            raise ValueError("mode must be on/off/ask")
        next_window = current["wall_clock_window"] if window is None else window
        next_ttl = current["deadman_ttl_sec"] if deadman_ttl_sec is None else int(deadman_ttl_sec)
        next_heartbeat = current["last_heartbeat"] if last_heartbeat is None else last_heartbeat
        with self._lock, self.connection:
            self.connection.execute(
                "UPDATE switches SET mode = ?, wall_clock_window = ?, deadman_ttl_sec = ?, "
                "last_heartbeat = ? WHERE id = 1",
                (next_mode, next_window, next_ttl, next_heartbeat),
            )
        return self.get_switch()

    def heartbeat(self, now: datetime | None = None) -> None:
        now = now or datetime.now(CST)
        with self._lock, self.connection:
            self.connection.execute("UPDATE switches SET last_heartbeat = ? WHERE id = 1",
                                    (now.isoformat(timespec="seconds"),))

    def list_intercept_words(self) -> list[dict]:
        with self._lock:
            rows = self.connection.execute("SELECT word, scope, action FROM intercept_words").fetchall()
        return [dict(row) for row in rows]

    def add_intercept_word(self, word: str, scope: str = "global", action: str = "ask") -> None:
        if action not in ("ask", "deny"):
            raise ValueError("action must be ask/deny")
        with self._lock, self.connection:
            self.connection.execute(
                "INSERT OR REPLACE INTO intercept_words (word, scope, action) VALUES (?, ?, ?)",
                (word, scope, action),
            )

    def grant(self, dispatch_id: str, now: datetime | None = None) -> None:
        now = now or datetime.now(CST)
        with self._lock, self.connection:
            # Never reset an already consumed grant. A stale/duplicate approval
            # card must not turn a used grant back into a fresh permission.
            self.connection.execute(
                "INSERT INTO grants (dispatch_id, granted_at, consumed) VALUES (?, ?, 0) "
                "ON CONFLICT(dispatch_id) DO NOTHING",
                (dispatch_id, now.isoformat(timespec="seconds")),
            )

    def consume_grant(self, dispatch_id: str) -> bool:
        with self._lock, self.connection:
            row = self.connection.execute(
                "SELECT consumed FROM grants WHERE dispatch_id = ?", (dispatch_id,)
            ).fetchone()
            if row is None or int(row["consumed"]) != 0:
                return False
            self.connection.execute("UPDATE grants SET consumed = 1 WHERE dispatch_id = ?", (dispatch_id,))
            return True

    def record_usage(self, assignee: str, stat_date: str, *, runs: int = 0,
                     input_tokens: int = 0, output_tokens: int = 0,
                     cost_micro_usd: int = 0, rejected: bool = False) -> None:
        with self._lock, self.connection:
            self.connection.execute("""
                INSERT INTO usage (assignee, stat_date, runs, input_tokens, output_tokens,
                                   cost_micro_usd, rejected_runs)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(assignee, stat_date) DO UPDATE SET
                  runs = runs + excluded.runs,
                  input_tokens = input_tokens + excluded.input_tokens,
                  output_tokens = output_tokens + excluded.output_tokens,
                  cost_micro_usd = cost_micro_usd + excluded.cost_micro_usd,
                  rejected_runs = rejected_runs + excluded.rejected_runs
                """, (assignee, stat_date, runs, input_tokens, output_tokens,
                      cost_micro_usd, 1 if rejected else 0))

    def metrics(self, stat_date: str | None = None) -> dict:
        stat_date = stat_date or datetime.now(CST).date().isoformat()
        with self._lock:
            rows = self.connection.execute(
                "SELECT * FROM usage WHERE stat_date = ?", (stat_date,)
            ).fetchall()
        runs = sum(int(row["runs"]) for row in rows)
        input_tokens = sum(int(row["input_tokens"]) for row in rows)
        output_tokens = sum(int(row["output_tokens"]) for row in rows)
        cost = sum(int(row["cost_micro_usd"]) for row in rows)
        rejected = sum(int(row["rejected_runs"]) for row in rows)
        return {
            "stat_date": stat_date,
            "runs": runs,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cost_micro_usd": cost,
            "rejected_runs": rejected,
            "reject_rate": round(rejected / runs, 4) if runs else 0.0,
        }

    def metrics_by_assignee(self, stat_date: str | None = None) -> list[dict]:
        stat_date = stat_date or datetime.now(CST).date().isoformat()
        with self._lock:
            rows = self.connection.execute(
                "SELECT * FROM usage WHERE stat_date = ? ORDER BY assignee", (stat_date,)
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["reject_rate"] = round(item["rejected_runs"] / item["runs"], 4) if item["runs"] else 0.0
            result.append(item)
        return result

    def close(self) -> None:
        with self._lock:
            self.connection.close()
