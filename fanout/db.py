"""Storage: a local SQLite file by default, or Postgres (e.g. Supabase) when DATABASE_URL is set.

Every query in Fanout is written once, in SQL that both databases accept (`?` placeholders,
ON CONFLICT upserts, RETURNING). With Postgres, connect() returns a thin wrapper that turns `?`
into `%s`, gives rows that work like sqlite3.Row (row["col"], row[0], dict(row)), and turns
NUMERIC results back into int/float. Tables live in their own schema (FANOUT_DB_SCHEMA,
default "fanout"), outside Supabase's API-exposed "public" schema.

Meta access tokens never go to Postgres: see tokens.py.
"""
from __future__ import annotations

import decimal
import os
import sqlite3
import threading

from . import config

POSTGRES = bool(config.DATABASE_URL)


def now_text() -> str:
    """UTC 'YYYY-MM-DD HH:MM:SS', the format SQLite's datetime('now') gave (for created_at-style columns)."""
    import datetime as dt
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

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
    access_token     TEXT,                       -- SQLite mode only; with Postgres, tokens stay in data/tokens.db
    has_token        INTEGER NOT NULL DEFAULT 0, -- 1 when a Meta token is stored for this account
    token_expires_at INTEGER,                    -- unix seconds; NULL = does not expire
    utm_key          TEXT,                       -- utm_campaign value in PostHog that identifies this channel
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

-- First-party attribution (from PostHog / CSV), already mapped to a channel.
-- clicks = bio-link visits, store_clicks = taps on an app store button.
CREATE TABLE IF NOT EXISTS installs_daily (
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    date       TEXT NOT NULL,
    installs   INTEGER NOT NULL DEFAULT 0,
    clicks     INTEGER,
    store_clicks INTEGER,
    revenue    REAL,
    PRIMARY KEY (account_id, date)
);

-- UTM values seen in PostHog that match no channel yet.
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

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
    last_seen INTEGER NOT NULL, pw_fp TEXT NOT NULL, user_agent TEXT, email TEXT
);
-- failed sign-ins, for rate limiting; client is a hash of the address, never the address itself
CREATE TABLE IF NOT EXISTS login_attempts (client TEXT NOT NULL, at INTEGER NOT NULL);
-- "Request sync" from the hosted dashboard; the machine with the tokens picks these up
CREATE TABLE IF NOT EXISTS sync_requests (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    requested_at TEXT NOT NULL,
    started_at   TEXT,
    finished_at  TEXT,
    result       TEXT
);
"""


PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS apps (
    id         BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    name       TEXT NOT NULL,
    is_demo    INTEGER NOT NULL DEFAULT 0,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS accounts (
    id               TEXT PRIMARY KEY,
    username         TEXT NOT NULL,
    name             TEXT,
    profile_picture_url TEXT,
    followers_count  BIGINT,
    media_count      BIGINT,
    api_host         TEXT NOT NULL DEFAULT 'instagram',
    access_token     TEXT,               -- always NULL here: tokens stay on the syncing machine (tokens.py)
    has_token        INTEGER NOT NULL DEFAULT 0,
    token_expires_at BIGINT,
    utm_key          TEXT,
    active           INTEGER NOT NULL DEFAULT 1,
    is_demo          INTEGER NOT NULL DEFAULT 0,
    connected_at     TEXT,
    last_synced_at   TEXT,
    last_error       TEXT,
    app_id           BIGINT REFERENCES apps(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS reels (
    id           TEXT PRIMARY KEY,
    account_id   TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    permalink    TEXT,
    caption      TEXT,
    thumbnail_url TEXT,
    posted_at    TEXT NOT NULL,
    posted_date  TEXT NOT NULL,
    last_snapshot_date TEXT
);
CREATE INDEX IF NOT EXISTS reels_account ON reels(account_id, posted_date);
CREATE TABLE IF NOT EXISTS reel_snapshots (
    reel_id    TEXT NOT NULL REFERENCES reels(id) ON DELETE CASCADE,
    snap_date  TEXT NOT NULL,
    views      BIGINT,
    reach      BIGINT,
    likes      BIGINT,
    comments   BIGINT,
    saved      BIGINT,
    shares     BIGINT,
    total_interactions BIGINT,
    avg_watch_time_ms  BIGINT,
    total_watch_time_ms BIGINT,
    PRIMARY KEY (reel_id, snap_date)
);
CREATE TABLE IF NOT EXISTS account_daily (
    account_id   TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    date         TEXT NOT NULL,
    views        BIGINT,
    reel_views   BIGINT,
    reach        BIGINT,
    accounts_engaged BIGINT,
    total_interactions BIGINT,
    profile_views BIGINT,
    profile_links_taps BIGINT,
    website_clicks BIGINT,
    follows      BIGINT,
    unfollows    BIGINT,
    follower_count BIGINT,
    PRIMARY KEY (account_id, date)
);
CREATE TABLE IF NOT EXISTS installs_daily (
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    date       TEXT NOT NULL,
    installs   BIGINT NOT NULL DEFAULT 0,
    clicks     BIGINT,
    store_clicks BIGINT,
    revenue    DOUBLE PRECISION,
    PRIMARY KEY (account_id, date)
);
CREATE TABLE IF NOT EXISTS installs_unmapped (
    utm_value TEXT PRIMARY KEY,
    installs  BIGINT NOT NULL,
    last_seen TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS costs (
    id         BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    date       TEXT NOT NULL,
    amount     DOUBLE PRECISION NOT NULL,
    note       TEXT
);
CREATE INDEX IF NOT EXISTS costs_account ON costs(account_id, date);
CREATE TABLE IF NOT EXISTS sync_log (
    id         BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    kind       TEXT NOT NULL,
    status     TEXT,
    detail     TEXT,
    api_calls  BIGINT
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, created_at BIGINT NOT NULL, expires_at BIGINT NOT NULL,
    last_seen BIGINT NOT NULL, pw_fp TEXT NOT NULL, user_agent TEXT, email TEXT
);
ALTER TABLE sessions ADD COLUMN IF NOT EXISTS email TEXT;
-- failed sign-ins, for rate limiting; client is a hash of the address, never the address itself
CREATE TABLE IF NOT EXISTS login_attempts (client TEXT NOT NULL, at BIGINT NOT NULL);
-- "Request sync" from the hosted dashboard; the machine with the tokens picks these up
CREATE TABLE IF NOT EXISTS sync_requests (
    id           BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    requested_at TEXT NOT NULL,
    started_at   TEXT,
    finished_at  TEXT,
    result       TEXT
);
"""

# ------------------------------------------------------------------ Postgres wrapper


def _num(v):
    if isinstance(v, decimal.Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    return v


class Row:
    """Behaves like sqlite3.Row: row["name"], row[0], dict(row), iterating gives the values."""
    __slots__ = ("_keys", "_vals", "_idx")

    def __init__(self, keys, idx, vals):
        self._keys, self._idx, self._vals = keys, idx, tuple(_num(v) for v in vals)

    def __getitem__(self, k):
        return self._vals[k] if isinstance(k, int) else self._vals[self._idx[k]]

    def keys(self):
        return list(self._keys)

    def __iter__(self):
        return iter(self._vals)

    def __len__(self):
        return len(self._vals)

    def __repr__(self):
        return f"Row({dict(zip(self._keys, self._vals))!r})"


def _row_factory(cursor):
    keys = [d.name for d in (cursor.description or [])]
    idx = {k: i for i, k in enumerate(keys)}
    return lambda vals: Row(keys, idx, vals)


def _to_pg(sql: str) -> str:
    """`?` placeholders -> `%s`, and literal `%` -> `%%`, leaving quoted strings alone."""
    out, quote = [], None
    for ch in sql:
        if quote:
            out.append("%%" if ch == "%" else ch)
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            out.append(ch)
        elif ch == "?":
            out.append("%s")
        elif ch == "%":
            out.append("%%")
        else:
            out.append(ch)
    return "".join(out)


class _Cursor:
    def __init__(self, cur):
        self._cur = cur

    def fetchone(self):
        return self._cur.fetchone() if self._cur.description else None

    def fetchall(self):
        return self._cur.fetchall() if self._cur.description else []

    def __iter__(self):
        return iter(self.fetchall())

    @property
    def rowcount(self):
        return self._cur.rowcount


class PgConnection:
    """The subset of sqlite3.Connection that Fanout uses, on top of psycopg."""

    def __init__(self, raw):
        self._raw = raw

    def execute(self, sql: str, params=()):
        cur = self._raw.cursor(row_factory=_row_factory)
        if params:
            cur.execute(_to_pg(sql), tuple(params))
        else:
            cur.execute(sql)
        return _Cursor(cur)

    def executescript(self, sql: str):
        self._raw.execute(sql)

    def executemany(self, sql: str, rows):
        with self._raw.cursor() as cur:
            cur.executemany(_to_pg(sql), rows)

    def commit(self):
        self._raw.commit()

    def rollback(self):
        self._raw.rollback()

    def close(self):
        self._raw.close()

    # sqlite3 uses isolation_level = None for autocommit; map it to psycopg's autocommit
    @property
    def isolation_level(self):
        return None if self._raw.autocommit else "DEFERRED"

    @isolation_level.setter
    def isolation_level(self, value):
        if self._raw.info.transaction_status != 0:  # finish any open transaction first
            self._raw.commit()
        self._raw.autocommit = value is None


_pg_ready = False


def _pg_connect() -> PgConnection:
    global _pg_ready
    try:
        import psycopg
    except ImportError:
        raise RuntimeError("DATABASE_URL is set but the Postgres driver is missing: "
                           "run  .venv/bin/pip install 'psycopg[binary]'  and start Fanout with .venv/bin/python") from None
    schema = config.DB_SCHEMA
    if config.HOSTED:
        # Hosted: Supabase's transaction pooler, a role that may not create anything, and no startup
        # options (the pooler doesn't pass them on). The role's own search_path (see
        # deploy/supabase-web-role.sql) is what applies on every pooled backend; this SET is a fallback.
        raw = psycopg.connect(config.DATABASE_URL, connect_timeout=15, prepare_threshold=None, autocommit=True)
        raw.execute(f'SET search_path TO "{schema}"')
        raw.autocommit = False
        return PgConnection(raw)
    raw = psycopg.connect(config.DATABASE_URL, connect_timeout=20, prepare_threshold=None,
                          options=f"-c search_path={schema}")
    conn = PgConnection(raw)
    if not _pg_ready:
        with _lock:
            if not _pg_ready:
                conn.executescript(f'CREATE SCHEMA IF NOT EXISTS "{schema}"; SET search_path TO "{schema}";' + PG_SCHEMA)
                conn.commit()
                _pg_ready = True
    return conn


_lock = threading.Lock()


def connect():
    """A connection to Fanout's database: Postgres when DATABASE_URL is set, else the SQLite file."""
    if POSTGRES:
        return _pg_connect()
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


def _migrate(conn) -> None:
    """Bring databases created by older versions up to the current schema."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(accounts)")}
    if "app_id" not in cols:
        conn.execute("ALTER TABLE accounts ADD COLUMN app_id INTEGER REFERENCES apps(id) ON DELETE SET NULL")
        conn.commit()
    if "store_clicks" not in {r["name"] for r in conn.execute("PRAGMA table_info(installs_daily)")}:
        conn.execute("ALTER TABLE installs_daily ADD COLUMN store_clicks INTEGER")
        conn.commit()
    if "email" not in {r["name"] for r in conn.execute("PRAGMA table_info(sessions)")}:
        conn.execute("ALTER TABLE sessions ADD COLUMN email TEXT")
        conn.commit()
    if "has_token" not in cols:
        conn.execute("ALTER TABLE accounts ADD COLUMN has_token INTEGER NOT NULL DEFAULT 0")
        conn.execute("UPDATE accounts SET has_token = 1 WHERE access_token IS NOT NULL")
        conn.commit()


def kv_get(conn, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT v FROM kv WHERE k = ?", (key,)).fetchone()
    return row["v"] if row else default


def kv_set(conn, key: str, value: str) -> None:
    conn.execute("INSERT INTO kv(k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (key, value))
    conn.commit()


def forget_account(conn, account_id: str) -> None:
    """Delete everything held for one account (Platform Terms 3.d: delete on request / disconnect)."""
    conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
    conn.commit()
    from . import tokens
    tokens.delete(account_id)
