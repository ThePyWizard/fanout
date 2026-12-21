"""Sign-in for the dashboard: Google (company accounts only) or one team password; server-side sessions.

- Google: turned on by FANOUT_GOOGLE_CLIENT_ID and FANOUT_GOOGLE_CLIENT_SECRET (see google_auth.py). It
  replaces the password. Sessions then last GOOGLE_SESSION_DAYS, so someone who leaves loses access soon.
- Password: turned on by FANOUT_DASHBOARD_PASSWORD. With neither set, the dashboard is open (local use only).
- The cookie holds a random token; only its SHA-256 is stored, so the database can't be used to sign in.
- Changing the password (or the Google client or allow list) signs everyone out: each session remembers a
  fingerprint of the sign-in settings it was made under.
- Sessions last SESSION_DAYS. Failed sign-ins are rate-limited per client and overall, counted in the
  database (login_attempts) so the limit holds on a serverless host too. Clients are stored as a hash.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time

from . import config

COOKIE = "fanout_session"
SESSION_DAYS = 30
GOOGLE_SESSION_DAYS = 7
MAX_FAILS_PER_CLIENT = 8      # per window
MAX_FAILS_TOTAL = 40          # per window, across all clients (guards against rotating IPs)
FAIL_WINDOW = 15 * 60         # seconds


def google_enabled() -> bool:
    return bool(config.GOOGLE_CLIENT_ID and config.GOOGLE_CLIENT_SECRET)


def password_enabled() -> bool:
    return bool(config.DASHBOARD_PASSWORD) and not google_enabled()


def enabled() -> bool:
    return google_enabled() or bool(config.DASHBOARD_PASSWORD)


def session_days() -> int:
    return GOOGLE_SESSION_DAYS if google_enabled() else SESSION_DAYS


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _pw_fp() -> str:
    if google_enabled():
        allow = "|".join(sorted(config.ALLOWED_DOMAINS)) + "#" + "|".join(sorted(config.ALLOWED_EMAILS))
        msg = f"fanout-google-v1:{config.GOOGLE_CLIENT_ID}:{allow}".encode()
        return hmac.new(config.GOOGLE_CLIENT_SECRET.encode(), msg, hashlib.sha256).hexdigest()[:24]
    return hmac.new(config.DASHBOARD_PASSWORD.encode(), b"fanout-session-v1", hashlib.sha256).hexdigest()[:24]


def check_password(pw: str) -> bool:
    return password_enabled() and hmac.compare_digest(pw.encode(), config.DASHBOARD_PASSWORD.encode())


def create(conn, user_agent: str = "", email: str | None = None) -> str:
    now = int(time.time())
    token = secrets.token_urlsafe(32)
    conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
    conn.execute("INSERT INTO sessions(token_hash, created_at, expires_at, last_seen, pw_fp, user_agent, email) "
                 "VALUES (?,?,?,?,?,?,?)",
                 (_hash(token), now, now + session_days() * 86400, now, _pw_fp(), user_agent[:200], email))
    conn.commit()
    return token


def email_for(conn, token: str | None) -> str | None:
    if not token:
        return None
    row = conn.execute("SELECT email FROM sessions WHERE token_hash = ?", (_hash(token),)).fetchone()
    return row["email"] if row else None


def valid(conn, token: str | None) -> bool:
    if not token:
        return False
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
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash(token),))
        conn.commit()


# ---- rate limiting -----------------------------------------------------
def _client_key(client: str) -> str:
    return hmac.new(b"fanout-login-v1", client.encode(), hashlib.sha256).hexdigest()[:20]


def locked_out(conn, client: str) -> int:
    """Seconds until this client may try again (0 = allowed)."""
    now = int(time.time())
    since = now - FAIL_WINDOW
    conn.execute("DELETE FROM login_attempts WHERE at < ?", (since,))
    conn.commit()
    for where, args, cap in (("client = ? AND at >= ?", (_client_key(client), since), MAX_FAILS_PER_CLIENT),
                             ("at >= ?", (since,), MAX_FAILS_TOTAL)):
        row = conn.execute(f"SELECT COUNT(*) n, MIN(at) first FROM login_attempts WHERE {where}", args).fetchone()
        if row["n"] >= cap:
            return int(FAIL_WINDOW - (now - row["first"])) + 1
    return 0


def record_failure(conn, client: str) -> None:
    conn.execute("INSERT INTO login_attempts(client, at) VALUES (?, ?)", (_client_key(client), int(time.time())))
    conn.commit()


def clear_failures(conn, client: str) -> None:
    conn.execute("DELETE FROM login_attempts WHERE client = ?", (_client_key(client),))
    conn.commit()
