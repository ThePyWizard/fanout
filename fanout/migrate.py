"""One-time copy of the local SQLite file into Postgres (DATABASE_URL).

    .venv/bin/python -m fanout migrate-to-postgres [--include-demo] [--replace]

The SQLite file is only read, never changed, so it stays as a backup. Access tokens are not
copied to Postgres: they move to the local token file (tokens.py) and accounts.has_token is set.
Demo data is left out unless --include-demo. Refuses to run into a database that already holds
accounts unless --replace (which empties Fanout's tables there first).
"""
from __future__ import annotations

import sqlite3

from . import config, db

# parent tables first
TABLES = ["apps", "accounts", "reels", "reel_snapshots", "account_daily", "installs_daily",
          "installs_unmapped", "costs", "sync_log", "kv", "sessions"]
IDENTITY = ["apps", "costs", "sync_log"]

# rows to copy per table; demo rows are skipped unless asked for
WHERE = {
    "apps": "is_demo = 0",
    "accounts": "is_demo = 0",
    "reels": "account_id IN (SELECT id FROM accounts WHERE is_demo = 0)",
    "reel_snapshots": "reel_id IN (SELECT r.id FROM reels r JOIN accounts a ON a.id = r.account_id WHERE a.is_demo = 0)",
    "account_daily": "account_id IN (SELECT id FROM accounts WHERE is_demo = 0)",
    "installs_daily": "account_id IN (SELECT id FROM accounts WHERE is_demo = 0)",
    "costs": "account_id IN (SELECT id FROM accounts WHERE is_demo = 0)",
}


def run(include_demo: bool = False, replace: bool = False, log=print) -> dict:
    if not db.POSTGRES:
        raise RuntimeError("Set DATABASE_URL in .env first (the Postgres connection string).")
    src_path = config.DB_PATH
    if not src_path.exists():
        raise RuntimeError(f"No SQLite file at {src_path}")
    src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    have = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    dst = db.connect()
    existing = dst.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
    if existing and not replace:
        raise RuntimeError(f"The Postgres database already has {existing} accounts. "
                           "Run again with --replace to overwrite Fanout's tables there.")
    if replace:
        dst.execute("TRUNCATE " + ", ".join(TABLES) + " RESTART IDENTITY CASCADE")
    dst_cols = {t: [r[0] for r in dst.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = ? AND table_name = ?",
        (config.DB_SCHEMA, t))] for t in TABLES}
    counts = {}
    moved_tokens = 0
    for t in TABLES:
        if t not in have:
            counts[t] = 0
            continue
        src_cols = [r[1] for r in src.execute(f"PRAGMA table_info({t})")]
        cols = [c for c in src_cols if c in dst_cols[t]]
        where = "" if include_demo or t not in WHERE else f" WHERE {WHERE[t]}"
        rows = [dict(r) for r in src.execute(f"SELECT {', '.join(src_cols)} FROM {t}{where}")]
        if t == "accounts":
            from . import tokens
            for r in rows:
                if r.get("access_token"):
                    with tokens._local() as tk:
                        tk.execute("INSERT INTO tokens(account_id, access_token, token_expires_at) VALUES (?,?,?) "
                                   "ON CONFLICT(account_id) DO UPDATE SET access_token = excluded.access_token, "
                                   "token_expires_at = excluded.token_expires_at",
                                   (r["id"], r["access_token"], r.get("token_expires_at")))
                    moved_tokens += 1
                r["has_token"] = 1 if r.get("access_token") else 0
                r["access_token"] = None          # never stored online
            if "has_token" not in cols and "has_token" in dst_cols[t]:
                cols.append("has_token")
        if rows:
            dst.executemany(f"INSERT INTO {t}({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                            [tuple(r.get(c) for c in cols) for r in rows])
        counts[t] = len(rows)
        log(f"{t}: {len(rows)} rows")
    for t in IDENTITY:
        dst.execute(f"SELECT setval(pg_get_serial_sequence('{t}', 'id'), COALESCE((SELECT MAX(id) FROM {t}), 0) + 1, false)")
    dst.commit()
    # verify: what landed equals what was read
    for t in TABLES:
        got = dst.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        if got != counts[t]:
            raise RuntimeError(f"{t}: copied {counts[t]} rows but Postgres has {got}")
    dst.close()
    src.close()
    log(f"Done. {sum(counts.values())} rows copied and verified; {moved_tokens} access tokens moved to "
        f"{config.TOKENS_PATH.name} (not to Postgres). The SQLite file was not changed.")
    return {"rows": counts, "tokens_moved": moved_tokens}
