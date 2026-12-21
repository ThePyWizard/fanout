"""Queries behind the dashboard. Everything returns plain dicts/lists for JSON."""
from __future__ import annotations

import datetime as dt
import sqlite3
from collections import defaultdict

from . import config
from .sync import next_sync_at, synced_today, today_local

SNAP_FIELDS = ["views", "reach", "likes", "comments", "saved", "shares", "total_interactions"]


# Meta can revise the most recent days for up to ~48h, so the last two report days may still change.
SETTLE_DAYS = 2


def date_range(days: int, end: dt.date | None = None) -> list[str]:
    end = end or (today_local() - dt.timedelta(days=1))  # today is incomplete
    return [(end - dt.timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]


def reel_daily_views(snaps: list[sqlite3.Row], posted_date: str) -> dict[str, float]:
    """Turn lifetime snapshots into views gained per day.

    A snapshot taken on day D (the daily sync runs early in the morning) is treated as the
    total at the end of day D-1, so the gain between two snapshots belongs to the days before
    the later one. Gaps (weekly cadence, missed runs) are spread evenly across the gap.
    The first snapshot counts only if it was taken within 3 days of posting; otherwise it is
    just a baseline and its lifetime total is not attributed to any day.
    """
    out: dict[str, float] = defaultdict(float)
    prev_date, prev_val = None, None
    posted = dt.date.fromisoformat(posted_date)
    for s in snaps:
        d = dt.date.fromisoformat(s["snap_date"])
        v = s["views"]
        if v is None:
            continue
        if prev_date is None:
            if (d - posted).days <= 3:
                span = max(1, (d - posted).days)
                for i in range(span):
                    out[(posted + dt.timedelta(days=i)).isoformat()] += v / span
            prev_date, prev_val = d, v
            continue
        gain = max(0, v - prev_val)
        gap = (d - prev_date).days
        for i in range(gap):
            out[(prev_date + dt.timedelta(days=i)).isoformat()] += gain / gap
        prev_date, prev_val = d, v
    return out


def _app_filter(app) -> tuple[str, tuple]:
    """SQL fragment for an app choice: None/'all' = every channel, 'none' = channels with no app, else an app id."""
    if app in (None, "", "all"):
        return "", ()
    if app == "none":
        return " AND app_id IS NULL", ()
    return " AND app_id = ?", (int(app),)


def apps(conn, demo_mode: bool) -> dict:
    rows = conn.execute("""
        SELECT p.id, p.name, COUNT(a.id) AS channels
        FROM apps p LEFT JOIN accounts a ON a.app_id = p.id AND a.active = 1 AND a.is_demo = p.is_demo
        WHERE p.is_demo = ? GROUP BY p.id, p.name ORDER BY lower(p.name)
    """, (1 if demo_mode else 0,)).fetchall()
    unassigned = conn.execute("SELECT COUNT(*) FROM accounts WHERE active = 1 AND is_demo = ? AND app_id IS NULL",
                              (1 if demo_mode else 0,)).fetchone()[0]
    chans = conn.execute("SELECT id, username, app_id FROM accounts WHERE active = 1 AND is_demo = ? "
                         "ORDER BY lower(username)", (1 if demo_mode else 0,)).fetchall()
    return {"apps": [dict(r) for r in rows], "unassigned": unassigned, "demo": demo_mode,
            "channel_list": [dict(c) for c in chans]}


def _accounts(conn, demo_mode: bool, app=None):
    frag, args = _app_filter(app)
    return conn.execute(f"SELECT * FROM accounts WHERE active = 1 AND is_demo = ?{frag} ORDER BY username",
                        (1 if demo_mode else 0, *args)).fetchall()


def has_real_accounts(conn) -> bool:
    return conn.execute("SELECT 1 FROM accounts WHERE is_demo = 0 LIMIT 1").fetchone() is not None


TOP_REELS = 8


def _snapshots_for(conn, reel_ids: list[str]) -> dict[str, list]:
    """Every snapshot of these reels in one query (in chunks), oldest first, keyed by reel id."""
    out = defaultdict(list)
    for i in range(0, len(reel_ids), 500):
        chunk = reel_ids[i:i + 500]
        for s in conn.execute(f"SELECT * FROM reel_snapshots WHERE reel_id IN ({','.join('?' * len(chunk))}) "
                              "ORDER BY reel_id, snap_date", chunk):
            out[s["reel_id"]].append(s)
    return out


def top_reels(conn: sqlite3.Connection, ids: list[str], window: list[str], n: int = TOP_REELS) -> list[dict]:
    """The reels that gained the most views inside `window`, wherever they were posted, best first."""
    if not ids:
        return []
    ph = ",".join("?" * len(ids))
    rows = conn.execute(f"""
        SELECT r.id, r.account_id, a.username, a.app_id, r.permalink, r.caption, r.thumbnail_url, r.posted_date
        FROM reels r JOIN accounts a ON a.id = r.account_id
        WHERE r.account_id IN ({ph})
          AND EXISTS (SELECT 1 FROM reel_snapshots s WHERE s.reel_id = r.id AND s.snap_date >= ?)
    """, (*ids, window[0])).fetchall()
    if not rows:
        return []
    snaps = _snapshots_for(conn, [r["id"] for r in rows])
    days = set(window)
    out = []
    for r in rows:
        ss = snaps[r["id"]]
        gained = reel_daily_views(ss, r["posted_date"])
        in_window = round(sum(v for d, v in gained.items() if d in days))
        if in_window <= 0:
            continue
        out.append({**dict(r), "views_in_range": in_window, "lifetime_views": ss[-1]["views"] if ss else None})
    out.sort(key=lambda x: x["views_in_range"], reverse=True)
    return out[:n]


# A reel is a "high performer" when its lifetime views reach HIGH_FACTOR x its channel's median
# (reels from the last BASELINE_DAYS that are at least SETTLED_AGE days old), with at least HIGH_MIN views.
HIGH_FACTOR = 2.0
HIGH_MIN = 1000
BASELINE_DAYS = 90
SETTLED_AGE = 3
MIN_BASELINE_REELS = 5


def _reels_with_views(conn, ids: list[str], since: str, until: str) -> list[dict]:
    """Reels posted in [since, until] with their latest lifetime views (None before the first snapshot)."""
    if not ids:
        return []
    ph = ",".join("?" * len(ids))
    return [dict(r) for r in conn.execute(f"""
        SELECT r.id, r.account_id, a.username, a.app_id, r.permalink, r.caption, r.thumbnail_url, r.posted_date,
               (SELECT views FROM reel_snapshots s WHERE s.reel_id = r.id ORDER BY snap_date DESC LIMIT 1) AS views
        FROM reels r JOIN accounts a ON a.id = r.account_id
        WHERE r.account_id IN ({ph}) AND r.posted_date BETWEEN ? AND ?
    """, (*ids, since, until))]


def post_stats(conn, ids: list[str], window: list[str]) -> dict[str, dict]:
    """Per channel: reels posted in the window and their average lifetime views (as of the latest snapshot)."""
    out = {i: {"posts": 0, "views": 0, "measured": 0} for i in ids}
    for r in _reels_with_views(conn, ids, window[0], window[-1]):
        o = out[r["account_id"]]
        o["posts"] += 1
        if r["views"] is not None:
            o["views"] += r["views"]
            o["measured"] += 1
    for o in out.values():
        o["avg_views"] = round(o["views"] / o["measured"]) if o["measured"] else None
    return out


def _median(xs: list[float]) -> float | None:
    xs = sorted(xs)
    if not xs:
        return None
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2


def high_performers(conn, ids: list[str], window: list[str], limit: int = 12) -> list[dict]:
    """Reels posted in the window whose views are well above their own channel's usual."""
    end = dt.date.fromisoformat(window[-1])
    base_from = (end - dt.timedelta(days=BASELINE_DAYS)).isoformat()
    settled_to = (end - dt.timedelta(days=SETTLED_AGE)).isoformat()
    baseline = defaultdict(list)
    candidates = []
    for r in _reels_with_views(conn, ids, min(base_from, window[0]), window[-1]):
        if r["views"] is None:
            continue
        if base_from <= r["posted_date"] <= settled_to:
            baseline[r["account_id"]].append(r["views"])
        if r["posted_date"] >= window[0]:
            candidates.append(r)
    out = []
    for r in candidates:
        b = baseline[r["account_id"]]
        med = _median(b) if len(b) >= MIN_BASELINE_REELS else None
        if not med or r["views"] < HIGH_MIN or r["views"] < HIGH_FACTOR * med:
            continue
        out.append({**r, "usual_views": round(med), "multiple": round(r["views"] / med, 1)})
    out.sort(key=lambda x: x["multiple"], reverse=True)
    return out[:limit]


def overview(conn: sqlite3.Connection, days: int, demo_mode: bool, app=None, end: dt.date | None = None) -> dict:
    dates = date_range(days * 2, end)
    cur_dates, prev_dates = dates[days:], dates[:days]
    idx = {d: i for i, d in enumerate(dates)}
    accts = _accounts(conn, demo_mode, app)
    ids = [a["id"] for a in accts]
    app_list = apps(conn, demo_mode)
    if not ids:
        return {"dates": cur_dates, "channels": [], "demo": demo_mode, "app": app or "all", **app_list}
    ph = ",".join("?" * len(ids))
    n = len(dates)

    def blank():
        return [0] * n

    series = {a: {"views": blank(), "reel_views": blank(), "reach": blank(), "installs": blank(), "posts": blank(),
                  "follows": blank(), "link_taps": blank(), "clicks": blank(), "store_clicks": blank(),
                  "cost": [0.0] * n} for a in ids}
    for r in conn.execute(f"SELECT * FROM account_daily WHERE account_id IN ({ph}) AND date BETWEEN ? AND ?",
                          (*ids, dates[0], dates[-1])):
        i = idx[r["date"]]
        s = series[r["account_id"]]
        s["views"][i] = r["views"] or 0
        s["reel_views"][i] = r["reel_views"] or 0
        s["reach"][i] = r["reach"] or 0
        s["follows"][i] = (r["follows"] or 0) - (r["unfollows"] or 0) if r["follows"] is not None else (r["follower_count"] or 0)
        # bio link taps: website_clicks only (profile_links_taps counts call/email/address/text buttons)
        s["link_taps"][i] = r["website_clicks"] or 0
    for r in conn.execute(f"SELECT * FROM installs_daily WHERE account_id IN ({ph}) AND date BETWEEN ? AND ?",
                          (*ids, dates[0], dates[-1])):
        sr = series[r["account_id"]]
        sr["installs"][idx[r["date"]]] = r["installs"] or 0
        sr["clicks"][idx[r["date"]]] = r["clicks"] or 0
        sr["store_clicks"][idx[r["date"]]] = r["store_clicks"] or 0
    for r in conn.execute(f"SELECT account_id, date, SUM(amount) amt FROM costs WHERE account_id IN ({ph}) "
                          f"AND date BETWEEN ? AND ? GROUP BY account_id, date", (*ids, dates[0], dates[-1])):
        series[r["account_id"]]["cost"][idx[r["date"]]] = r["amt"] or 0
    reels_by_acct = defaultdict(list)
    for r in conn.execute(f"SELECT id, account_id, posted_date, permalink, caption, thumbnail_url FROM reels "
                          f"WHERE account_id IN ({ph}) AND posted_date BETWEEN ? AND ?", (*ids, dates[0], dates[-1])):
        series[r["account_id"]]["posts"][idx[r["posted_date"]]] += 1
        reels_by_acct[r["account_id"]].append(r)

    # top reel per channel in the current window, by latest lifetime views
    top = {}
    for r in conn.execute(f"""
        SELECT r.id, r.account_id, r.permalink, r.caption, r.thumbnail_url, r.posted_date, s.views
        FROM reels r JOIN reel_snapshots s ON s.reel_id = r.id
        WHERE r.account_id IN ({ph}) AND r.posted_date >= ?
          AND s.snap_date = (SELECT MAX(snap_date) FROM reel_snapshots WHERE reel_id = r.id)
    """, (*ids, cur_dates[0])):
        if r["account_id"] not in top or (r["views"] or 0) > (top[r["account_id"]]["views"] or 0):
            top[r["account_id"]] = dict(r)

    stats = post_stats(conn, ids, cur_dates)
    channels = []
    for a in accts:
        s = series[a["id"]]
        channels.append({
            "id": a["id"], "username": a["username"], "name": a["name"], "followers": a["followers_count"],
            "picture": a["profile_picture_url"], "last_synced_at": a["last_synced_at"], "last_error": a["last_error"],
            "utm_key": a["utm_key"] or a["username"], "app_id": a["app_id"],
            "cur": {k: v[days:] for k, v in s.items()},
            "prev_totals": {k: sum(v[:days]) for k, v in s.items()},
            "top_reel": top.get(a["id"]),
            "avg_views_per_post": stats[a["id"]]["avg_views"],
            "posts_measured": stats[a["id"]]["measured"],
            "post_views": stats[a["id"]]["views"],
        })
    has_installs = conn.execute(f"SELECT 1 FROM installs_daily WHERE account_id IN ({ph}) LIMIT 1", ids).fetchone()
    has_costs = conn.execute(f"SELECT 1 FROM costs WHERE account_id IN ({ph}) LIMIT 1", ids).fetchone()
    return {"dates": cur_dates, "prev_dates": prev_dates, "channels": channels, "demo": demo_mode,
            "has_installs": bool(has_installs), "has_costs": bool(has_costs),
            "report_tz": config.REPORT_TZ, "settle_days": SETTLE_DAYS, "app": app or "all",
            "top_reels": top_reels(conn, ids, cur_dates), "high_performers": high_performers(conn, ids, cur_dates),
            "high_rule": {"factor": HIGH_FACTOR, "min_views": HIGH_MIN, "baseline_days": BASELINE_DAYS},
            "has_clicks": bool(conn.execute(f"SELECT 1 FROM installs_daily WHERE account_id IN ({ph}) "
                                            "AND clicks IS NOT NULL LIMIT 1", ids).fetchone()),
            **app_list}


def channel(conn: sqlite3.Connection, account_id: str, days: int) -> dict | None:
    a = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if not a:
        return None
    dates = date_range(days)
    idx = {d: i for i, d in enumerate(dates)}
    n = len(dates)
    keys = ["views", "reel_views", "reach", "accounts_engaged", "total_interactions", "profile_views",
            "link_taps", "follows", "unfollows", "net_followers", "installs", "clicks", "store_clicks", "cost", "posts",
            "reel_delta"]
    daily = {k: [0] * n for k in keys}
    for r in conn.execute("SELECT * FROM account_daily WHERE account_id = ? AND date BETWEEN ? AND ?",
                          (account_id, dates[0], dates[-1])):
        i = idx[r["date"]]
        for k in ["views", "reel_views", "reach", "accounts_engaged", "total_interactions", "profile_views",
                  "follows", "unfollows"]:
            daily[k][i] = r[k] or 0
        # bio link taps: website_clicks only (profile_links_taps counts call/email/address/text buttons)
        daily["link_taps"][i] = r["website_clicks"] or 0
        daily["net_followers"][i] = ((r["follows"] or 0) - (r["unfollows"] or 0)) if r["follows"] is not None \
            else (r["follower_count"] or 0)
    for r in conn.execute("SELECT * FROM installs_daily WHERE account_id = ? AND date BETWEEN ? AND ?",
                          (account_id, dates[0], dates[-1])):
        i = idx[r["date"]]
        daily["installs"][i] = r["installs"] or 0
        daily["clicks"][i] = r["clicks"] or 0
        daily["store_clicks"][i] = r["store_clicks"] or 0
    for r in conn.execute("SELECT date, SUM(amount) amt FROM costs WHERE account_id = ? AND date BETWEEN ? AND ? "
                          "GROUP BY date", (account_id, dates[0], dates[-1])):
        daily["cost"][idx[r["date"]]] = r["amt"] or 0

    reels = []
    reel_rows = conn.execute("SELECT * FROM reels WHERE account_id = ? ORDER BY posted_at DESC", (account_id,)).fetchall()
    snap_map = _snapshots_for(conn, [r["id"] for r in reel_rows])
    for r in reel_rows:
        snaps = snap_map[r["id"]]
        gained = reel_daily_views(snaps, r["posted_date"])
        in_window = sum(v for d, v in gained.items() if d in idx)
        for d, v in gained.items():
            if d in idx:
                daily["reel_delta"][idx[d]] += v
        if r["posted_date"] in idx:
            daily["posts"][idx[r["posted_date"]]] += 1
        last = snaps[-1] if snaps else None
        if not last and r["posted_date"] < dates[0]:
            continue
        reels.append({
            "id": r["id"], "permalink": r["permalink"], "caption": r["caption"], "thumbnail_url": r["thumbnail_url"],
            "posted_date": r["posted_date"], "views_in_range": round(in_window),
            "lifetime": {k: (last[k] if last else None) for k in SNAP_FIELDS},
            "avg_watch_time_ms": last["avg_watch_time_ms"] if last else None,
            "snap_date": last["snap_date"] if last else None,
            "first_day_views": round(gained.get(r["posted_date"], 0)),
        })
        if len(reels) >= 400:
            break
    daily["reel_delta"] = [round(v) for v in daily["reel_delta"]]
    return {
        "account": {"id": a["id"], "username": a["username"], "name": a["name"], "followers": a["followers_count"],
                    "media_count": a["media_count"], "picture": a["profile_picture_url"], "api_host": a["api_host"],
                    "utm_key": a["utm_key"] or a["username"], "last_synced_at": a["last_synced_at"],
                    "last_error": a["last_error"], "is_demo": bool(a["is_demo"]), "app_id": a["app_id"],
                    "active": bool(a["active"]), "connected": bool(a["has_token"]),
                    "synced_today": synced_today(a["last_synced_at"]), "next_sync_at": next_sync_at(),
                    "app_name": (conn.execute("SELECT name FROM apps WHERE id = ?", (a["app_id"],)).fetchone() or [None])[0]},
        "dates": dates, "daily": daily, "reels": reels,
        # bio-link visits from your own UTM tracking (PostHog), when imported
        "has_clicks": conn.execute("SELECT 1 FROM installs_daily WHERE account_id = ? AND clicks IS NOT NULL LIMIT 1",
                                   (account_id,)).fetchone() is not None,
        "avg_views_per_post": post_stats(conn, [account_id], dates)[account_id]["avg_views"],
        "high_performers": high_performers(conn, [account_id], dates),
        "high_rule": {"factor": HIGH_FACTOR, "min_views": HIGH_MIN, "baseline_days": BASELINE_DAYS},
    }


def reel(conn: sqlite3.Connection, reel_id: str) -> dict | None:
    r = conn.execute("SELECT r.*, a.username FROM reels r JOIN accounts a ON a.id = r.account_id WHERE r.id = ?",
                     (reel_id,)).fetchone()
    if not r:
        return None
    snaps = conn.execute("SELECT * FROM reel_snapshots WHERE reel_id = ? ORDER BY snap_date", (reel_id,)).fetchall()
    gained = reel_daily_views(snaps, r["posted_date"])
    return {
        "reel": {k: r[k] for k in ["id", "account_id", "username", "permalink", "caption", "thumbnail_url", "posted_date"]},
        "snapshots": [dict(s) for s in snaps],
        "daily_views": [{"date": d, "views": round(v)} for d, v in sorted(gained.items())],
    }


def all_reels(conn: sqlite3.Connection, days: int, demo_mode: bool, app=None) -> dict:
    dates = date_range(days)
    first = dates[0]
    out = []
    frag, fargs = _app_filter(app)
    rows = conn.execute(f"""
        SELECT r.*, a.username, a.app_id FROM reels r JOIN accounts a ON a.id = r.account_id
        WHERE a.active = 1 AND a.is_demo = ? AND r.posted_date >= ?{frag.replace("app_id", "a.app_id")}
        ORDER BY r.posted_at DESC LIMIT 3000
    """, (1 if demo_mode else 0, first, *fargs)).fetchall()
    snap_map = _snapshots_for(conn, [r["id"] for r in rows])
    for r in rows:
        snaps = snap_map[r["id"]]
        last = snaps[-1] if snaps else None
        gained = reel_daily_views(snaps, r["posted_date"])
        d1 = gained.get(r["posted_date"], 0)
        first3 = sum(gained.get((dt.date.fromisoformat(r["posted_date"]) + dt.timedelta(days=i)).isoformat(), 0)
                     for i in range(3))
        out.append({
            "id": r["id"], "account_id": r["account_id"], "username": r["username"], "app_id": r["app_id"], "permalink": r["permalink"],
            "caption": r["caption"], "thumbnail_url": r["thumbnail_url"], "posted_date": r["posted_date"],
            "lifetime": {k: (last[k] if last else None) for k in SNAP_FIELDS},
            "avg_watch_time_ms": last["avg_watch_time_ms"] if last else None,
            "first_day_views": round(d1), "first3_views": round(first3),
        })
    return {"dates": dates, "reels": out}
