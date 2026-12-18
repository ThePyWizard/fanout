"""Import daily installs per channel from a Metabase saved question, or from a CSV.

The saved question should return one row per (day, UTM value) with an installs count, e.g.

    date        | utm_campaign      | installs | clicks
    2026-12-01  | roadtrip.diaries  | 42       | 310

Column names are configurable in .env. UTM values are matched to channels by each
account's `utm_key` (defaults to its username, case-insensitive). Unmatched values are
kept in `installs_unmapped` so you can map them in Settings.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import urllib.error
import urllib.request

from . import config, db


def _norm(s) -> str:
    return str(s or "").strip().lower().lstrip("@")


def fetch_card_rows() -> list[dict]:
    if not (config.METABASE_URL and config.METABASE_API_KEY and config.METABASE_CARD_ID):
        raise RuntimeError("Set METABASE_URL, METABASE_API_KEY and METABASE_CARD_ID in .env")
    url = f"{config.METABASE_URL}/api/card/{config.METABASE_CARD_ID}/query/json"
    req = urllib.request.Request(url, data=b"{}", method="POST", headers={
        "X-API-Key": config.METABASE_API_KEY,
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Metabase returned HTTP {e.code}: {e.read()[:300].decode(errors='replace')}") from None
    if isinstance(data, dict):  # error payloads come back as objects
        raise RuntimeError(f"Metabase error: {str(data)[:300]}")
    return data


def _parse_date(v) -> str | None:
    if not v:
        return None
    s = str(v)[:10]
    try:
        return dt.date.fromisoformat(s).isoformat()
    except ValueError:
        for fmt in ("%m/%d/%Y", "%d/%m/%Y", "%B %d, %Y"):
            try:
                return dt.datetime.strptime(str(v), fmt).date().isoformat()
            except ValueError:
                pass
    return None


def _to_num(v, cast=int):
    if v in (None, ""):
        return None
    try:
        return cast(float(str(v).replace(",", "")))
    except ValueError:
        return None


def ingest(rows: list[dict], *, date_col: str, key_col: str, installs_col: str,
           clicks_col: str | None = None, revenue_col: str | None = None) -> dict:
    conn = db.connect()
    lookup = {}
    for a in conn.execute("SELECT id, username, utm_key FROM accounts"):
        lookup[_norm(a["utm_key"] or a["username"])] = a["id"]
        lookup.setdefault(_norm(a["username"]), a["id"])
    agg: dict[tuple[str, str], list] = {}
    unmapped: dict[str, int] = {}
    skipped = 0
    for row in rows:
        d = _parse_date(row.get(date_col))
        key = _norm(row.get(key_col))
        installs = _to_num(row.get(installs_col)) or 0
        if not d or not key:
            skipped += 1
            continue
        acc = lookup.get(key)
        if not acc:
            unmapped[key] = unmapped.get(key, 0) + installs
            continue
        cell = agg.setdefault((acc, d), [0, None, None])
        cell[0] += installs
        if clicks_col:
            c = _to_num(row.get(clicks_col))
            if c is not None:
                cell[1] = (cell[1] or 0) + c
        if revenue_col:
            r = _to_num(row.get(revenue_col), float)
            if r is not None:
                cell[2] = (cell[2] or 0) + r
    for (acc, d), (inst, clicks, rev) in agg.items():
        conn.execute("""INSERT INTO installs_daily(account_id, date, installs, clicks, revenue) VALUES (?,?,?,?,?)
                        ON CONFLICT(account_id, date) DO UPDATE SET installs=excluded.installs,
                        clicks=excluded.clicks, revenue=excluded.revenue""", (acc, d, inst, clicks, rev))
    today = dt.date.today().isoformat()
    for k, n in unmapped.items():
        conn.execute("""INSERT INTO installs_unmapped(utm_value, installs, last_seen) VALUES (?,?,?)
                        ON CONFLICT(utm_value) DO UPDATE SET installs=excluded.installs, last_seen=excluded.last_seen""",
                     (k, n, today))
    # values that are now mapped no longer belong in the unmapped list
    for k in list(lookup):
        conn.execute("DELETE FROM installs_unmapped WHERE utm_value = ?", (k,))
    conn.commit()
    conn.close()
    return {"rows": len(rows), "channel_days": len(agg), "unmapped_values": len(unmapped), "skipped": skipped}


def import_metabase() -> dict:
    rows = fetch_card_rows()
    conn = db.connect()
    started = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    res = ingest(rows, date_col=config.METABASE_DATE_COL, key_col=config.METABASE_KEY_COL,
                 installs_col=config.METABASE_INSTALLS_COL, clicks_col=config.METABASE_CLICKS_COL or None,
                 revenue_col=config.METABASE_REVENUE_COL or None)
    conn.execute("INSERT INTO sync_log(started_at, finished_at, kind, status, detail) VALUES (?,?,?,?,?)",
                 (started, dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "metabase", "ok",
                  json.dumps(res)))
    conn.commit()
    conn.close()
    return res


def import_csv(path: str) -> dict:
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    return ingest(rows, date_col=config.METABASE_DATE_COL, key_col=config.METABASE_KEY_COL,
                  installs_col=config.METABASE_INSTALLS_COL, clicks_col=config.METABASE_CLICKS_COL or None,
                  revenue_col=config.METABASE_REVENUE_COL or None)
