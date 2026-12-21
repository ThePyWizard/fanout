"""Daily sync: pull account insights + reel snapshots for every connected account.

Run once a day (cron / launchd): `python3 -m fanout sync`.
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from zoneinfo import ZoneInfo

from . import config, db, meta_api, tokens
from .meta_api import GraphError

TZ = ZoneInfo(config.REPORT_TZ)

ACCOUNT_METRICS = ["views", "reach", "accounts_engaged", "total_interactions",
                   "profile_views", "profile_links_taps", "website_clicks"]
REEL_METRICS = ["views", "reach", "likes", "comments", "saved", "shares", "total_interactions",
                "ig_reels_avg_watch_time", "ig_reels_video_view_total_time"]
REFETCH_RECENT_DAYS = 3   # Meta may revise the last ~48h, so re-read them each run


def today_local() -> dt.date:
    return dt.datetime.now(TZ).date()


def day_bounds(d: dt.date) -> tuple[int, int]:
    start = dt.datetime.combine(d, dt.time(0), TZ)
    end = start + dt.timedelta(days=1)
    return int(start.timestamp()), int(end.timestamp())


def insights_window(d: dt.date) -> tuple[int, int]:
    """since/until for one day of total_value account insights.

    Meta includes a day when that day's *end* falls inside [since, until]. Midnight-to-midnight would
    catch the end of the previous day too and double every number, so start one second after midnight.
    """
    start, end = day_bounds(d)
    return start + 1, end


def to_local_date(iso: str) -> str:
    ts = dt.datetime.strptime(iso.replace("Z", "+0000"), "%Y-%m-%dT%H:%M:%S%z")
    return ts.astimezone(TZ).date().isoformat()


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


# ---- once a day per channel --------------------------------------------
# A "day" is the report day (Meta's day, FANOUT_REPORT_TZ): new data only exists once it rolls over.
def synced_today(last_synced_at: str | None) -> bool:
    if not last_synced_at:
        return False
    try:
        ts = dt.datetime.fromisoformat(last_synced_at)
    except ValueError:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(TZ).date() == today_local()


def next_sync_at() -> str:
    """When the next report day starts (UTC ISO): the earliest a channel synced today can sync again."""
    start = dt.datetime.combine(today_local() + dt.timedelta(days=1), dt.time(0), TZ)
    return start.astimezone(dt.timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# metric support discovery: some metrics are "in development" or unavailable
# for one login type; learn which ones the API rejects and stop asking.

def _unsupported(conn, scope: str) -> set[str]:
    return set(json.loads(db.kv_get(conn, f"unsupported:{scope}", "[]")))


def _mark_unsupported(conn, scope: str, metric: str) -> None:
    s = _unsupported(conn, scope)
    s.add(metric)
    db.kv_set(conn, f"unsupported:{scope}", json.dumps(sorted(s)))


def _fetch_tolerant(conn, scope: str, metrics: list[str], fetch) -> dict:
    """Ask for all metrics at once; if the API rejects the set (code 100), ask one by one and remember failures."""
    wanted = [m for m in metrics if m not in _unsupported(conn, scope)]
    if not wanted:
        return {}
    try:
        return fetch(wanted)
    except GraphError as e:
        if e.code != 100 or len(wanted) == 1:
            raise
    out = {}
    for m in wanted:
        try:
            out.update(fetch([m]))
        except GraphError as e:
            if e.code == 100:
                _mark_unsupported(conn, scope, m)
            else:
                raise
    return out


# ---------------------------------------------------------------------------

def refresh_tokens(conn: sqlite3.Connection) -> list[str]:
    """Instagram Login tokens last 60 days; refresh any that expire within 20 days."""
    notes = []
    soon = int(time.time()) + 20 * 86400
    held = tokens.held_here(conn)
    rows = [r for r in conn.execute("SELECT id, username, token_expires_at FROM accounts "
                                    "WHERE api_host = 'instagram' AND is_demo = 0 AND has_token = 1 "
                                    "AND token_expires_at IS NOT NULL AND token_expires_at < ?", (soon,)).fetchall()
            if r["id"] in held]
    for r in rows:
        try:
            res = meta_api.instagram_refresh(tokens.get(conn, r["id"]))
            tokens.put(conn, r["id"], res["access_token"], int(time.time()) + res["expires_in"])
            notes.append(f"refreshed token for @{r['username']}")
        except GraphError as e:
            notes.append(f"token refresh failed for @{r['username']}: {e}")
    conn.commit()
    return notes


def sync_account(account_id: str, full: bool = False) -> dict:
    conn = db.connect()
    # Autocommit: each write is saved at once, so no write lock is held while waiting on Meta's API.
    # Channels sync in parallel threads; a lock held across slow API calls made the others time out.
    conn.isolation_level = None
    acc = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    client = meta_api.Client(tokens.get(conn, account_id), acc["api_host"])
    host = acc["api_host"]
    today = today_local()
    stats = {"username": acc["username"], "days": 0, "reels_seen": 0, "snapshots": 0}
    try:
        # profile
        p = client.profile(acc["id"])
        conn.execute("UPDATE accounts SET username = ?, name = ?, profile_picture_url = ?, followers_count = ?, "
                     "media_count = ? WHERE id = ?",
                     (p.get("username", acc["username"]), p.get("name"), p.get("profile_picture_url"),
                      p.get("followers_count"), p.get("media_count"), acc["id"]))

        # ---- account insights, one day per call (total_value sums the whole window)
        have = {r["date"] for r in conn.execute("SELECT date FROM account_daily WHERE account_id = ? AND views IS NOT NULL",
                                                (acc["id"],))}
        first = today - dt.timedelta(days=config.ACCOUNT_BACKFILL_DAYS)
        days = [first + dt.timedelta(days=i) for i in range((today - first).days)]  # excludes today (incomplete)
        recent = {today - dt.timedelta(days=i) for i in range(1, REFETCH_RECENT_DAYS + 1)}
        todo = [d for d in days if full or d.isoformat() not in have or d in recent]
        for d in todo:
            since, until = insights_window(d)
            base = _fetch_tolerant(conn, f"user:{host}", ACCOUNT_METRICS,
                                   lambda ms: client.user_insights_total(acc["id"], ms, since, until))
            reel_views = None
            follows = unfollows = None
            try:
                bd = client.user_insights_total(acc["id"], ["views"], since, until, breakdown="media_product_type")
                reel_views = (bd.get("views") or {}).get("REEL", 0) if bd else None
            except GraphError as e:
                if e.code != 100:
                    raise
            try:
                fu = client.user_insights_total(acc["id"], ["follows_and_unfollows"], since, until, breakdown="follow_type")
                g = fu.get("follows_and_unfollows") or {}
                follows, unfollows = g.get("FOLLOWER"), g.get("NON_FOLLOWER")
            except GraphError as e:
                if e.code != 100:
                    raise
            conn.execute("""
                INSERT INTO account_daily(account_id, date, views, reel_views, reach, accounts_engaged, total_interactions,
                                          profile_views, profile_links_taps, website_clicks, follows, unfollows)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(account_id, date) DO UPDATE SET
                  views=excluded.views, reel_views=excluded.reel_views, reach=excluded.reach,
                  accounts_engaged=excluded.accounts_engaged, total_interactions=excluded.total_interactions,
                  profile_views=excluded.profile_views, profile_links_taps=excluded.profile_links_taps,
                  website_clicks=excluded.website_clicks, follows=excluded.follows, unfollows=excluded.unfollows
            """, (acc["id"], d.isoformat(), base.get("views", 0) or 0, reel_views, base.get("reach"),
                  base.get("accounts_engaged"), base.get("total_interactions"), base.get("profile_views"),
                  _num(base.get("profile_links_taps")), base.get("website_clicks"), follows, unfollows))
            stats["days"] += 1
        conn.commit()

        # follower_count: time_series, last 30 days only, needs >= 100 followers
        try:
            since, _ = day_bounds(today - dt.timedelta(days=29))
            _, until = day_bounds(today - dt.timedelta(days=1))
            for end_time, value in client.user_insights_series(acc["id"], "follower_count", since, until):
                d = (to_local_date(end_time[:19] + "+0000") if end_time else None)
                if not d:
                    continue
                # end_time marks the end of the day window, so the value belongs to the day before
                d = (dt.date.fromisoformat(d) - dt.timedelta(days=1)).isoformat()
                conn.execute("INSERT INTO account_daily(account_id, date, follower_count) VALUES (?,?,?) "
                             "ON CONFLICT(account_id, date) DO UPDATE SET follower_count = excluded.follower_count",
                             (acc["id"], d, value))
            conn.commit()
        except GraphError:
            pass

        # ---- reels: list, then snapshot lifetime insights on a schedule
        cutoff = (today - dt.timedelta(days=config.REEL_WEEKLY_DAYS)).isoformat()
        for m in client.iter_media(acc["id"], stop_before_iso=cutoff):
            if m.get("media_product_type") != "REELS":
                continue
            stats["reels_seen"] += 1
            conn.execute("""
                INSERT INTO reels(id, account_id, permalink, caption, thumbnail_url, posted_at, posted_date)
                VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET permalink=excluded.permalink, caption=excluded.caption,
                                              thumbnail_url=excluded.thumbnail_url
            """, (m["id"], acc["id"], m.get("permalink"), (m.get("caption") or "")[:500], m.get("thumbnail_url"),
                  m["timestamp"], to_local_date(m["timestamp"])))
        conn.commit()

        snap_date = today.isoformat()
        for r in conn.execute("SELECT id, posted_date, last_snapshot_date FROM reels WHERE account_id = ?",
                              (acc["id"],)).fetchall():
            age = (today - dt.date.fromisoformat(r["posted_date"])).days
            last = r["last_snapshot_date"]
            if last == snap_date:
                continue
            if age > config.REEL_DAILY_DAYS:
                if age > config.REEL_WEEKLY_DAYS:
                    continue
                if last and (today - dt.date.fromisoformat(last)).days < 7:
                    continue
            try:
                ins = _fetch_tolerant(conn, f"reel:{host}", REEL_METRICS,
                                      lambda ms: client.media_insights(r["id"], ms))
            except GraphError as e:
                if e.is_auth or e.is_rate_limit:
                    raise
                continue  # e.g. media removed; keep going
            conn.execute("""
                INSERT INTO reel_snapshots(reel_id, snap_date, views, reach, likes, comments, saved, shares,
                    total_interactions, avg_watch_time_ms, total_watch_time_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(reel_id, snap_date) DO UPDATE SET views=excluded.views, reach=excluded.reach,
                    likes=excluded.likes, comments=excluded.comments, saved=excluded.saved, shares=excluded.shares,
                    total_interactions=excluded.total_interactions, avg_watch_time_ms=excluded.avg_watch_time_ms,
                    total_watch_time_ms=excluded.total_watch_time_ms
            """, (r["id"], snap_date, ins.get("views"), ins.get("reach"), ins.get("likes"), ins.get("comments"),
                  ins.get("saved"), ins.get("shares"), ins.get("total_interactions"),
                  ins.get("ig_reels_avg_watch_time"), ins.get("ig_reels_video_view_total_time")))
            conn.execute("UPDATE reels SET last_snapshot_date = ? WHERE id = ?", (snap_date, r["id"]))
            stats["snapshots"] += 1
        conn.execute("UPDATE accounts SET last_synced_at = ?, last_error = NULL WHERE id = ?", (now_iso(), acc["id"]))
        conn.commit()
    except GraphError as e:
        conn.execute("UPDATE accounts SET last_error = ? WHERE id = ?", (str(e)[:500], acc["id"]))
        conn.commit()
        stats["error"] = str(e)
    stats["api_calls"] = client.calls
    conn.close()
    return stats


def _num(v):
    if isinstance(v, dict):  # profile_links_taps may come back broken down
        return sum(x for x in v.values() if isinstance(x, (int, float)))
    return v


def run(full: bool = False, only: str | None = None, workers: int = 4, log=print, force: bool = False) -> dict:
    """Sync active channels. A channel already synced this report day is skipped unless force=True."""
    conn = db.connect()
    started = now_iso()
    log_id = conn.execute("INSERT INTO sync_log(started_at, kind, status) VALUES (?, 'instagram', 'running') RETURNING id",
                          (started,)).fetchone()[0]
    conn.commit()
    notes = refresh_tokens(conn)
    for n in notes:
        log(n)
    q = ("SELECT id, username, last_synced_at FROM accounts "
         "WHERE active = 1 AND is_demo = 0 AND has_token = 1")
    args: tuple = ()
    if only:
        q += " AND (username = ? OR id = ?)"
        args = (only.lstrip("@"), only)
    held = tokens.held_here(conn)   # with Postgres, only the machine holding the tokens can sync
    accounts = [a for a in conn.execute(q, args).fetchall() if a["id"] in held]
    skipped = [] if force else [a for a in accounts if synced_today(a["last_synced_at"])]
    for a in skipped:
        log(f"@{a['username']}: already synced today, skipped (next sync after {next_sync_at()} UTC)")
    accounts = [a for a in accounts if a not in skipped]
    results = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futs = {pool.submit(sync_account, a["id"], full): a["username"] for a in accounts}
        for f in as_completed(futs):
            try:
                s = f.result()
            except Exception as e:  # never let one account stop the run
                s = {"username": futs[f], "error": repr(e), "api_calls": 0}
            results.append(s)
            log(f"@{s['username']}: " + (f"ERROR {s['error']}" if s.get("error") else
                f"{s['days']} days, {s['reels_seen']} reels, {s['snapshots']} snapshots, {s['api_calls']} calls"))
    errors = [r for r in results if r.get("error")]
    calls = sum(r.get("api_calls", 0) for r in results)
    status = "ok" if not errors else ("partial" if len(errors) < len(results) else "failed")
    detail = (f"{len(results)} accounts, {len(errors)} errors" + (f", {len(skipped)} already synced today" if skipped else "")
              + ("; " + "; ".join(notes) if notes else ""))
    conn.execute("UPDATE sync_log SET finished_at = ?, status = ?, detail = ?, api_calls = ? WHERE id = ?",
                 (now_iso(), status, detail, calls, log_id))
    conn.commit()
    conn.close()
    out = {"status": status, "accounts": len(results), "errors": len(errors), "skipped": len(skipped), "api_calls": calls}
    # a full run (not a single channel) also refreshes bio-link visits and installs from PostHog
    from . import posthog
    if not only and posthog.enabled():
        try:
            out["posthog"] = posthog.import_posthog(log=log)
        except Exception as e:
            log(f"PostHog import failed: {e}")
            out["posthog"] = {"error": str(e)}
    return out


# ---- sync requests from the hosted dashboard ---------------------------
def _request_row(r) -> dict | None:
    return {k: r[k] for k in ("id", "requested_at", "started_at", "finished_at", "result")} if r else None


def pending_request(conn) -> dict | None:
    """The oldest request nobody has finished yet."""
    return _request_row(conn.execute(
        "SELECT * FROM sync_requests WHERE finished_at IS NULL ORDER BY id LIMIT 1").fetchone())


def last_request(conn) -> dict | None:
    return _request_row(conn.execute("SELECT * FROM sync_requests ORDER BY id DESC LIMIT 1").fetchone())


def run_requests(log=print) -> dict | None:
    """On the machine with the tokens: if the hosted dashboard asked for a sync, run one.

    Channels still sync once a day (a request can't make Meta's numbers newer than that); the request
    refreshes channels not yet synced today and re-imports PostHog. Every waiting request is answered.
    """
    conn = db.connect()
    try:
        if not pending_request(conn):
            return None
        started = db.now_text()
        conn.execute("UPDATE sync_requests SET started_at = ? WHERE finished_at IS NULL AND started_at IS NULL",
                     (started,))
        conn.commit()
    finally:
        conn.close()
    log("Sync requested from the hosted dashboard")
    try:
        out = run(log=log)
        result = (f"{out.get('accounts', 0)} synced, {out.get('skipped', 0)} already up to date, "
                  f"{out.get('errors', 0)} errors")
        if isinstance(out.get("posthog"), dict) and "rows" in out["posthog"]:
            result += "; PostHog refreshed"
    except Exception as e:  # noqa: BLE001 - reported back to the dashboard
        out, result = {"error": str(e)}, f"failed: {e}"[:300]
    conn = db.connect()
    try:
        conn.execute("UPDATE sync_requests SET finished_at = ?, result = ? WHERE finished_at IS NULL AND started_at IS NOT NULL",
                     (db.now_text(), result))
        conn.commit()
    finally:
        conn.close()
    return out
