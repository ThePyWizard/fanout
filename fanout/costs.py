"""Spend entry. A cost for a period is spread evenly over its days so CPM/CPI work for any date range."""
from __future__ import annotations

import csv
import datetime as dt

from . import db


def add(account_id: str, amount: float, start: str, end: str | None = None, note: str = "") -> int:
    s = dt.date.fromisoformat(start)
    e = dt.date.fromisoformat(end) if end else s
    if e < s:
        s, e = e, s
    n = (e - s).days + 1
    conn = db.connect()
    for i in range(n):
        conn.execute("INSERT INTO costs(account_id, date, amount, note) VALUES (?,?,?,?)",
                     (account_id, (s + dt.timedelta(days=i)).isoformat(), amount / n, note))
    conn.commit()
    conn.close()
    return n


def import_csv(path: str) -> int:
    """CSV columns: username (or account_id), amount, start, end (optional), note (optional)."""
    conn = db.connect()
    by_name = {r["username"].lower(): r["id"] for r in conn.execute("SELECT id, username FROM accounts")}
    conn.close()
    count = 0
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            acc = row.get("account_id") or by_name.get((row.get("username") or "").lower().lstrip("@"))
            if not acc:
                continue
            add(acc, float(row["amount"]), row["start"], row.get("end") or None, row.get("note") or "")
            count += 1
    return count
