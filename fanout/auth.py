"""Sign-in for the dashboard: one team password, server-side sessions in a cookie.

- Turned on by FANOUT_DASHBOARD_PASSWORD. With it unset, the dashboard is open (local use only).
- The cookie holds a random token; only its SHA-256 is stored, so the database can't be used to sign in.
- Changing the password signs everyone out: each session remembers a fingerprint of the password it used.
- Sessions last SESSION_DAYS. Failed sign-ins are rate-limited per client and overall.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time

from . import config

COOKIE = "fanout_session"
SESSION_DAYS = 30
MAX_FAILS_PER_CLIENT = 8      # per window
MAX_FAILS_TOTAL = 40          # per window, across all clients (guards against rotating IPs)
FAIL_WINDOW = 15 * 60         # seconds

SCHEMA = """CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
  last_seen INTEGER NOT NULL, pw_fp TEXT NOT NULL, user_agent TEXT)"""

_fails: dict[str, list[float]] = {}
_fails_lock = threading.Lock()


def enabled() -> bool:
    return bool(config.DASHBOARD_PASSWORD)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _pw_fp() -> str:
    return hmac.new(config.DASHBOARD_PASSWORD.encode(), b"fanout-session-v1", hashlib.sha256).hexdigest()[:24]


def check_password(pw: str) -> bool:
    return enabled() and hmac.compare_digest(pw.encode(), config.DASHBOARD_PASSWORD.encode())


def create(conn, user_agent: str = "") -> str:
    conn.execute(SCHEMA)
    now = int(time.time())
    token = secrets.token_urlsafe(32)
    conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
    conn.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?)",
                 (_hash(token), now, now + SESSION_DAYS * 86400, now, _pw_fp(), user_agent[:200]))
    conn.commit()
    return token


def valid(conn, token: str | None) -> bool:
    if not token:
        return False
    conn.execute(SCHEMA)
    now = int(time.time())
    row = conn.execute("SELECT expires_at, last_seen, pw_fp FROM sessions WHERE token_hash = ?", (_hash(token),)).fetchone()
    if not row or row["expires_at"] < now or not hmac.compare_digest(row["pw_fp"], _pw_fp()):
        return False
    if now - row["last_seen"] > 3600:
        conn.execute("UPDATE sessions SET last_seen = ? WHERE token_hash = ?", (now, _hash(token)))
        conn.commit()
    return True


def revoke(conn, token: str | None) -> None:
    if token:
        conn.execute(SCHEMA)
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash(token),))
        conn.commit()


# ---- rate limiting -----------------------------------------------------
def _recent(key: str, now: float) -> list[float]:
    xs = [t for t in _fails.get(key, []) if now - t < FAIL_WINDOW]
    _fails[key] = xs
    return xs


def locked_out(client: str) -> int:
    """Seconds until this client may try again (0 = allowed)."""
    now = time.time()
    with _fails_lock:
        for key, cap in ((client, MAX_FAILS_PER_CLIENT), ("*", MAX_FAILS_TOTAL)):
            xs = _recent(key, now)
            if len(xs) >= cap:
                return int(FAIL_WINDOW - (now - xs[0])) + 1
    return 0


def record_failure(client: str) -> None:
    now = time.time()
    with _fails_lock:
        for key in (client, "*"):
            _recent(key, now).append(now)


def clear_failures(client: str) -> None:
    with _fails_lock:
        _fails.pop(client, None)
