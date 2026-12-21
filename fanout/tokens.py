"""Meta access tokens, kept apart from the analytics data.

With SQLite (no DATABASE_URL) tokens stay in the accounts table, as before. With Postgres they are
kept in a small local SQLite file (FANOUT_TOKENS_PATH, default data/tokens.db, readable only by its
owner), so the online database holds metrics only: a leak of it exposes no Instagram access.
The machine that syncs (your Mac) holds the tokens; a hosted dashboard never needs them.
accounts.has_token mirrors whether a token exists, so every machine can show "connected".
"""
from __future__ import annotations

import contextlib
import os
import sqlite3

from . import config

_SCHEMA = "CREATE TABLE IF NOT EXISTS tokens (account_id TEXT PRIMARY KEY, access_token TEXT NOT NULL, token_expires_at INTEGER)"


@contextlib.contextmanager
def _local():
    """The local token file; commits on success and always closes."""
    conn = _open()
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _open():
    path = config.TOKENS_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = not path.exists()
    conn = sqlite3.connect(path, timeout=30)
    if fresh:
        os.chmod(path, 0o600)
    conn.execute(_SCHEMA)
    return conn


def get(conn, account_id: str) -> str | None:
    """The account's access token, or None. `conn` is the main database connection."""
    if not config.DATABASE_URL:
        row = conn.execute("SELECT access_token FROM accounts WHERE id = ?", (account_id,)).fetchone()
        return row[0] if row else None
    with _local() as t:
        row = t.execute("SELECT access_token FROM tokens WHERE account_id = ?", (account_id,)).fetchone()
    return row[0] if row else None


def put(conn, account_id: str, token: str, expires_at: int | None) -> None:
    """Store a token; the account row must already exist. Also sets has_token and token_expires_at."""
    if config.DATABASE_URL:
        with _local() as t:
            t.execute("INSERT INTO tokens(account_id, access_token, token_expires_at) VALUES (?,?,?) "
                      "ON CONFLICT(account_id) DO UPDATE SET access_token = excluded.access_token, "
                      "token_expires_at = excluded.token_expires_at", (account_id, token, expires_at))
        conn.execute("UPDATE accounts SET has_token = 1, token_expires_at = ? WHERE id = ?", (expires_at, account_id))
    else:
        conn.execute("UPDATE accounts SET access_token = ?, has_token = 1, token_expires_at = ? WHERE id = ?",
                     (token, expires_at, account_id))


def delete(account_id: str) -> None:
    if config.DATABASE_URL and config.TOKENS_PATH.exists():
        with _local() as t:
            t.execute("DELETE FROM tokens WHERE account_id = ?", (account_id,))


def held_here(conn) -> set[str]:
    """Account ids whose token this machine can use."""
    if not config.DATABASE_URL:
        return {r[0] for r in conn.execute("SELECT id FROM accounts WHERE access_token IS NOT NULL")}
    if not config.TOKENS_PATH.exists():
        return set()
    with _local() as t:
        return {r[0] for r in t.execute("SELECT account_id FROM tokens")}
