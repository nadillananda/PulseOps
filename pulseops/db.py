"""SQLite connection and schema shared by every store."""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, List, Optional, Sequence

SCHEMA = """
CREATE TABLE IF NOT EXISTS metrics (
    ts    REAL NOT NULL,
    name  TEXT NOT NULL,
    value REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_metrics_name_ts ON metrics (name, ts);

CREATE TABLE IF NOT EXISTS incidents (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'system',
    severity    TEXT NOT NULL,
    title       TEXT NOT NULL,
    message     TEXT NOT NULL,
    eta_seconds REAL,
    value       REAL,
    created_ts  REAL NOT NULL,
    updated_ts  REAL NOT NULL,
    resolved_ts REAL
);
CREATE INDEX IF NOT EXISTS idx_incidents_kind ON incidents (kind, resolved_ts);

-- Per-app history: only the biggest, busiest and growing apps of each scan are kept.
CREATE TABLE IF NOT EXISTS app_samples (
    ts          REAL NOT NULL,
    app         TEXT NOT NULL,
    processes   INTEGER NOT NULL,
    rss_mb      REAL NOT NULL,
    cpu_percent REAL NOT NULL,
    started_ts  REAL
);
CREATE INDEX IF NOT EXISTS idx_app_samples_app_ts ON app_samples (app, ts);
CREATE INDEX IF NOT EXISTS idx_app_samples_ts ON app_samples (ts);

-- Likely causes, saved with the incident so the answer outlives the process. app NULL = System & other.
CREATE TABLE IF NOT EXISTS incident_causes (
    incident_id INTEGER NOT NULL REFERENCES incidents (id) ON DELETE CASCADE,
    rank        INTEGER NOT NULL,
    app         TEXT,
    metric      TEXT NOT NULL,
    increase    REAL NOT NULL,
    share       REAL NOT NULL,
    captured_ts REAL NOT NULL,
    PRIMARY KEY (incident_id, rank)
);

-- What cleanup moved to the Trash, by whom. Kept in this private file only.
CREATE TABLE IF NOT EXISTS cleanup_actions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         REAL NOT NULL,
    username   TEXT NOT NULL,
    category   TEXT NOT NULL,
    path       TEXT NOT NULL,
    size       INTEGER NOT NULL
);

-- Every notification attempt (after retries): which channel, for what, and whether it got through.
CREATE TABLE IF NOT EXISTS notification_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL NOT NULL,
    channel     TEXT NOT NULL,
    event       TEXT NOT NULL,
    incident_id INTEGER,
    ok          INTEGER NOT NULL,
    error       TEXT NOT NULL DEFAULT ''
);

-- Other machines sending their metrics here. Only a hash of each agent's token is stored.
CREATE TABLE IF NOT EXISTS agents (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL UNIQUE COLLATE NOCASE,
    token_hash   TEXT NOT NULL UNIQUE,
    platform     TEXT,
    created_ts   REAL NOT NULL,
    created_by   TEXT NOT NULL,
    last_seen_ts REAL,
    last_ip      TEXT,
    enabled      INTEGER NOT NULL DEFAULT 1
);

-- Size of each measured folder, one row per folder per scan.
CREATE TABLE IF NOT EXISTS folder_sizes (
    ts     REAL NOT NULL,
    folder TEXT NOT NULL,
    bytes  REAL NOT NULL,
    files  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_folder_sizes_folder_ts ON folder_sizes (folder, ts);

-- Alert rules an admin changed from the dashboard. NULL means "keep the default".
CREATE TABLE IF NOT EXISTS rule_settings (
    kind       TEXT PRIMARY KEY,
    threshold  REAL,
    horizon_s  REAL,
    enabled    INTEGER NOT NULL DEFAULT 1,
    updated_ts REAL NOT NULL,
    updated_by TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    username            TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash       TEXT NOT NULL,
    role                TEXT NOT NULL CHECK (role IN ('admin', 'viewer')),
    is_active           INTEGER NOT NULL DEFAULT 1,
    created_ts          REAL NOT NULL,
    password_changed_ts REAL NOT NULL,
    last_login_ts       REAL
);

-- Only hashes of session and reset tokens are stored, never the tokens themselves.
CREATE TABLE IF NOT EXISTS sessions (
    token_hash   TEXT PRIMARY KEY,
    user_id      INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    csrf_token   TEXT NOT NULL,
    created_ts   REAL NOT NULL,
    last_seen_ts REAL NOT NULL,
    expires_ts   REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS reset_tokens (
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    created_ts REAL NOT NULL,
    expires_ts REAL NOT NULL,
    used_ts    REAL
);
"""


class Database:
    """One SQLite connection guarded by a lock.

    Every statement is parameterised; callers never build SQL from user input.
    """

    def __init__(self, path: str = ":memory:") -> None:
        self.path = path
        if path != ":memory:":
            _create_private_file(path)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._depth = 0
        with self.transaction() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.executescript(SCHEMA)
            _migrate(conn)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run several statements atomically. Nested calls join the outer transaction."""
        with self._lock:
            self._depth += 1
            try:
                yield self._conn
                if self._depth == 1:
                    self._conn.commit()
            except BaseException:
                if self._depth == 1:
                    self._conn.rollback()
                raise
            finally:
                self._depth -= 1

    def execute(self, sql: str, args: Sequence[Any] = ()) -> sqlite3.Cursor:
        with self.transaction() as conn:
            return conn.execute(sql, args)

    def executemany(self, sql: str, rows: Iterable[Sequence[Any]]) -> None:
        with self.transaction() as conn:
            conn.executemany(sql, rows)

    def all(self, sql: str, args: Sequence[Any] = ()) -> List[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args)]

    def one(self, sql: str, args: Sequence[Any] = ()) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute(sql, args).fetchone()
        return dict(row) if row else None

    def scalar(self, sql: str, args: Sequence[Any] = ()) -> Any:
        with self._lock:
            row = self._conn.execute(sql, args).fetchone()
        return row[0] if row else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _create_private_file(path: str) -> None:
    # The database holds password hashes and sessions: owner-only access.
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not p.exists():
        os.close(os.open(p, os.O_CREAT | os.O_WRONLY, 0o600))
    os.chmod(p, 0o600)


def _migrate(conn: sqlite3.Connection) -> None:
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(incidents)")}
    if "source" not in columns:  # added in 0.2
        conn.execute("ALTER TABLE incidents ADD COLUMN source TEXT NOT NULL DEFAULT 'system'")
