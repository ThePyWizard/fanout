"""SQLite storage. One file, created on first use, readable only by its owner."""
from __future__ import annotations

import os
import sqlite3
import threading

from . import config

SCHEMA = """
-- A mobile app that one or more Instagram channels drive installs to.
CREATE TABLE IF NOT EXISTS apps (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    is_demo    INTEGER NOT NULL DEFAULT 0,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS accounts (
    id               TEXT PRIMARY KEY,          -- Instagram professional account id
    username         TEXT NOT NULL,
    name             TEXT,
    profile_picture_url TEXT,
    followers_count  INTEGER,
    media_count      INTEGER,
    api_host         TEXT NOT NULL DEFAULT 'instagram',  -- 'instagram' (Instagram Login) | 'facebook' (Facebook Login / system user)
    access_token     TEXT,
    token_expires_at INTEGER,                    -- unix seconds; NULL = does not expire
    utm_key          TEXT,                       -- value in Metabase that identifies this channel
    active           INTEGER NOT NULL DEFAULT 1,
    is_demo          INTEGER NOT NULL DEFAULT 0,
    connected_at     TEXT,
    last_synced_at   TEXT,
    last_error       TEXT,
    app_id           INTEGER REFERENCES apps(id) ON DELETE SET NULL  -- which app this channel promotes
);

CREATE TABLE IF NOT EXISTS reels (
    id           TEXT PRIMARY KEY,
    account_id   TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    permalink    TEXT,
    caption      TEXT,
    thumbnail_url TEXT,
    posted_at    TEXT NOT NULL,      -- ISO timestamp from the API
    posted_date  TEXT NOT NULL,      -- YYYY-MM-DD in FANOUT_REPORT_TZ
    last_snapshot_date TEXT
);
CREATE INDEX IF NOT EXISTS reels_account ON reels(account_id, posted_date);

-- Lifetime totals as read on snap_date. Daily figures = differences between snapshots.
CREATE TABLE IF NOT EXISTS reel_snapshots (
    reel_id    TEXT NOT NULL REFERENCES reels(id) ON DELETE CASCADE,
    snap_date  TEXT NOT NULL,
    views      INTEGER,
    reach      INTEGER,
    likes      INTEGER,
    comments   INTEGER,
    saved      INTEGER,
    shares     INTEGER,
    total_interactions INTEGER,
    avg_watch_time_ms  INTEGER,
    total_watch_time_ms INTEGER,
    PRIMARY KEY (reel_id, snap_date)
);

-- Account-level daily insights (period=day), straight from Meta.
CREATE TABLE IF NOT EXISTS account_daily (
    account_id   TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    date         TEXT NOT NULL,
    views        INTEGER,
    reel_views   INTEGER,     -- views with breakdown media_product_type = REEL
    reach        INTEGER,
    accounts_engaged INTEGER,
    total_interactions INTEGER,
    profile_views INTEGER,
    profile_links_taps INTEGER,
    website_clicks INTEGER,
    follows      INTEGER,
    unfollows    INTEGER,
    follower_count INTEGER,   -- net new followers that day (Meta's follower_count metric)
    PRIMARY KEY (account_id, date)
);

-- First-party attribution (from Metabase / CSV), already mapped to a channel.
CREATE TABLE IF NOT EXISTS installs_daily (
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    date       TEXT NOT NULL,
    installs   INTEGER NOT NULL DEFAULT 0,
    clicks     INTEGER,
    revenue    REAL,
    PRIMARY KEY (account_id, date)
);

-- UTM values seen in Metabase that match no channel yet.
CREATE TABLE IF NOT EXISTS installs_unmapped (
    utm_value TEXT PRIMARY KEY,
    installs  INTEGER NOT NULL,
    last_seen TEXT NOT NULL
);

-- Your own spend per channel (creators, editing, boosts) for CPM / CPI. Organic reels have no CPM of their own.
CREATE TABLE IF NOT EXISTS costs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    date       TEXT NOT NULL,
    amount     REAL NOT NULL,
    note       TEXT
);
CREATE INDEX IF NOT EXISTS costs_account ON costs(account_id, date);

CREATE TABLE IF NOT EXISTS sync_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    kind       TEXT NOT NULL,
    status     TEXT,
    detail     TEXT,
    api_calls  INTEGER
);

CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""

_lock = threading.Lock()


def connect() -> sqlite3.Connection:
    path = config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = not path.exists()
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    if fresh:
        os.chmod(path, 0o600)  # holds access tokens
    with _lock:
        conn.executescript(SCHEMA)
        _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring databases created by older versions up to the current schema."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(accounts)")}
    if "app_id" not in cols:
        conn.execute("ALTER TABLE accounts ADD COLUMN app_id INTEGER REFERENCES apps(id) ON DELETE SET NULL")
        conn.commit()


def kv_get(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT v FROM kv WHERE k = ?", (key,)).fetchone()
    return row["v"] if row else default


def kv_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO kv(k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (key, value))
    conn.commit()


def forget_account(conn: sqlite3.Connection, account_id: str) -> None:
    """Delete everything held for one account (Platform Terms 3.d: delete on request / disconnect)."""
    conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
    conn.commit()
