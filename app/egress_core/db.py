"""SQLite storage in the state directory.

Two kinds of data:
- the administrator-managed state (domains, reports, settings versions, pin, blacklist,
  current location) is one JSON document in the wire format, rewritten after every
  successful action; it is small and always read whole;
- history that grows (audit, events, probes) is in tables, so it can be queried and
  trimmed by age.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
  obj TEXT NOT NULL, result TEXT NOT NULL, kind TEXT NOT NULL, mono INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, level TEXT NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS probes (
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, location TEXT NOT NULL,
  mbps REAL, rtt_ms REAL, loss_pct REAL, ok INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS probes_ts ON probes (ts);
"""


class Database:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # ---- state document

    def load_state(self) -> dict | None:
        row = self.conn.execute("SELECT value FROM kv WHERE key = 'state'").fetchone()
        return json.loads(row[0]) if row else None

    def save_state(self, snap: dict) -> None:
        self.conn.execute("INSERT INTO kv (key, value) VALUES ('state', ?) "
                          "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                          (json.dumps(snap, ensure_ascii=False),))

    # ---- history

    def add_audit(self, ts: datetime, actor: str, action: str, obj: str, result: str, kind: str, mono: bool) -> None:
        self.conn.execute("INSERT INTO audit (ts, actor, action, obj, result, kind, mono) VALUES (?,?,?,?,?,?,?)",
                          (ts.isoformat(), actor, action, obj, result, kind, int(mono)))

    def audit(self, limit: int = 500) -> list[tuple]:
        return self.conn.execute("SELECT ts, actor, action, obj, result, kind, mono FROM audit "
                                 "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()

    def add_event(self, ts: datetime, level: str, title: str, detail: str) -> None:
        self.conn.execute("INSERT INTO events (ts, level, title, detail) VALUES (?,?,?,?)",
                          (ts.isoformat(), level, title, detail))

    def events(self, limit: int = 100) -> list[tuple]:
        return self.conn.execute("SELECT ts, level, title, detail FROM events ORDER BY id DESC LIMIT ?",
                                 (limit,)).fetchall()

    def add_probe(self, ts: datetime, location: str, mbps: float | None, rtt_ms: float | None,
                  loss_pct: float | None, ok: bool) -> None:
        self.conn.execute("INSERT INTO probes (ts, location, mbps, rtt_ms, loss_pct, ok) VALUES (?,?,?,?,?,?)",
                          (ts.isoformat(), location, mbps, rtt_ms, loss_pct, int(ok)))

    def probes_since(self, since: datetime) -> list[tuple[str, float]]:
        return self.conn.execute("SELECT ts, COALESCE(mbps, 0) FROM probes WHERE ts >= ? ORDER BY ts",
                                 (since.isoformat(),)).fetchall()

    def trim(self, now: datetime, keep_days: int = 90) -> None:
        cutoff = (now - timedelta(days=keep_days)).isoformat()
        for table in ("events", "probes"):
            self.conn.execute(f"DELETE FROM {table} WHERE ts < ?", (cutoff,))  # noqa: S608 — fixed names
