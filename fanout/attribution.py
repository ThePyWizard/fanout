"""Store first-party attribution per channel per day: bio-link visits, store clicks and installs.

Rows come from PostHog (see posthog.py) or a CSV, one per (day, UTM value):

    date        | utm_campaign       | bio_visits | store_clicks | installs
    2026-12-01  | roadtrip.diaries   | 310        | 96           | 42

UTM values are matched to channels by each account's `utm_key` (defaults to its username,
case-insensitive, trailing "/" ignored). Unmatched values are kept in `installs_unmapped` so you
can map them in Settings. Rows for the same channel and day are added together, so one channel
can be fed by several sources (for example two PostHog projects).
"""
from __future__ import annotations

import csv
import datetime as dt

from . import db


def norm(s) -> str:
    return str(s or "").strip().lower().lstrip("@").rstrip("/")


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


def ingest(rows: list[dict], *, date_col: str = "date", key_col: str = "utm_campaign",
           installs_col: str = "installs", clicks_col: str | None = "bio_visits",
           store_clicks_col: str | None = "store_clicks", revenue_col: str | None = None) -> dict:
    conn = db.connect()
    lookup = {}
    for a in conn.execute("SELECT id, username, utm_key FROM accounts"):
        lookup[norm(a["utm_key"] or a["username"])] = a["id"]
        lookup.setdefault(norm(a["username"]), a["id"])
    agg: dict[tuple[str, str], list] = {}
    unmapped: dict[str, int] = {}
    skipped = 0

    def add(cell, i, v):
        if v is not None:
            cell[i] = (cell[i] or 0) + v

    for row in rows:
        d = _parse_date(row.get(date_col))
        key = norm(row.get(key_col))
        installs = _to_num(row.get(installs_col)) or 0
        if not d or not key:
            skipped += 1
            continue
        acc = lookup.get(key)
        if not acc:
            unmapped[key] = unmapped.get(key, 0) + installs
            continue
        cell = agg.setdefault((acc, d), [0, None, None, None])
        cell[0] += installs
        if clicks_col:
            add(cell, 1, _to_num(row.get(clicks_col)))
        if store_clicks_col:
            add(cell, 2, _to_num(row.get(store_clicks_col)))
        if revenue_col:
            add(cell, 3, _to_num(row.get(revenue_col), float))
    for (acc, d), (inst, clicks, store, rev) in agg.items():
        conn.execute("""INSERT INTO installs_daily(account_id, date, installs, clicks, store_clicks, revenue)
                        VALUES (?,?,?,?,?,?)
                        ON CONFLICT(account_id, date) DO UPDATE SET installs=excluded.installs, clicks=excluded.clicks,
                        store_clicks=excluded.store_clicks, revenue=excluded.revenue""",
                     (acc, d, inst, clicks, store, rev))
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


def import_csv(path: str) -> dict:
    """A CSV with the columns date, utm_campaign, installs and optionally bio_visits, store_clicks, revenue."""
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    return ingest(rows, revenue_col="revenue")
