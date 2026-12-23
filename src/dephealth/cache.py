"""A small on-disk cache: one SQLite file, JSON values, per-entry expiry.

Every network response passes through here, so a second scan of the same lockfile spends no
API quota. SQLite is thread-safe enough for our use when each thread gets its own connection.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    expires REAL NOT NULL
)
"""


def default_path() -> Path:
    base = os.environ.get("DEPHEALTH_CACHE_DIR") or os.environ.get("XDG_CACHE_HOME")
    root = Path(base) if base else Path.home() / ".cache"
    if not os.environ.get("DEPHEALTH_CACHE_DIR"):
        root = root / "dephealth"
    return root / "cache.sqlite3"


class Cache:
    def __init__(self, path: Path | None = None, enabled: bool = True):
        self.enabled = enabled
        self.path = path or default_path()
        self._local = threading.local()
        self.hits = 0
        self.misses = 0
        if enabled:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._conn() as conn:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute(_SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30)
            self._local.conn = conn
        return conn

    def get(self, key: str) -> Any | None:
        if not self.enabled:
            return None
        row = (
            self._conn()
            .execute("SELECT value, expires FROM entries WHERE key = ?", (key,))
            .fetchone()
        )
        if row is None or row[1] < time.time():
            self.misses += 1
            return None
        self.hits += 1
        return json.loads(row[0])

    def set(self, key: str, value: Any, ttl: float) -> None:
        if not self.enabled:
            return
        with self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO entries (key, value, expires) VALUES (?, ?, ?)",
                (key, json.dumps(value, separators=(",", ":")), time.time() + ttl),
            )

    def prune(self) -> int:
        if not self.enabled:
            return 0
        with self._conn() as conn:
            return conn.execute("DELETE FROM entries WHERE expires < ?", (time.time(),)).rowcount

    def clear(self) -> None:
        if self.enabled:
            with self._conn() as conn:
                conn.execute("DELETE FROM entries")


HOUR = 3600
DAY = 24 * HOUR
