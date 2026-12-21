"""Simulated data so the dashboard can be explored before any account is connected.

Every row it writes belongs to an account with is_demo = 1, and the UI labels it SIMULATED.
`python3 -m fanout demo --clear` removes it.
"""
from __future__ import annotations

import datetime as dt
import math
import random

from . import db
from .sync import today_local

THEMES = ["roadtrip", "travel.hacks", "budget.trips", "hidden.beaches", "mountain.drives", "city.walks",
          "food.trails", "van.life", "island.hop", "desert.routes", "snow.escapes", "coast.drives",
          "weekend.getaways", "train.journeys", "solo.travel", "family.trips", "camp.spots", "lake.views",
          "old.towns", "night.markets", "sky.views", "waterfall.hunt", "map.stories", "border.runs",
          "scenic.rails", "pass.roads", "slow.travel", "cliff.edges", "sunset.points", "trail.finder"]


# Simulated apps; the 30 channels are split evenly between them.
DEMO_APPS = ["Roadtrip Planner", "Travel Video Maker", "City Guide"]


def clear() -> None:
    conn = db.connect()
    conn.execute("DELETE FROM accounts WHERE is_demo = 1")
    conn.execute("DELETE FROM apps WHERE is_demo = 1")
    conn.commit()
    conn.close()


def seed(n_accounts: int = 30, days: int = 120, seed_value: int = 7) -> None:
    clear()
    rng = random.Random(seed_value)
    conn = db.connect()
    today = today_local()
    start = today - dt.timedelta(days=days)
    app_ids = [conn.execute("INSERT INTO apps(name, is_demo, created_at) VALUES (?, 1, ?) RETURNING id",
                            (name, db.now_text())).fetchone()[0] for name in DEMO_APPS]
    for k in range(n_accounts):
        acc_id = f"demo_{k:02d}"
        username = f"{THEMES[k % len(THEMES)]}.demo"
        size = rng.lognormvariate(9.4, 0.8)  # follower scale
        followers = int(size)
        conn.execute("INSERT INTO accounts(id, username, name, followers_count, media_count, api_host, utm_key, is_demo,"
                     " connected_at, last_synced_at, app_id) VALUES (?,?,?,?,?,?,?,1,?,?,?)",
                     (acc_id, username, username.replace(".", " ").title(), followers, 0, "instagram", username,
                      start.isoformat(), dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                      app_ids[min(len(app_ids) - 1, k * len(app_ids) // n_accounts)]))
        posts_per_week = rng.choice([2, 3, 4, 5, 7, 10, 14])
        install_rate = rng.uniform(0.3, 3.0) / 1000  # installs per view
        momentum = rng.uniform(-0.006, 0.012)
        daily_views: dict[str, float] = {}
        reel_n = 0
        for i in range(days):
            d = start + dt.timedelta(days=i)
            if rng.random() < posts_per_week / 7:
                reel_n += 1
                rid = f"{acc_id}_r{reel_n:04d}"
                base = size * rng.lognormvariate(-0.9, 0.9) * (1 + momentum) ** i
                viral = rng.random() < 0.04
                if viral:
                    base *= rng.uniform(5, 15)
                decay = rng.uniform(0.35, 0.6)
                conn.execute("INSERT INTO reels(id, account_id, permalink, caption, posted_at, posted_date) VALUES (?,?,?,?,?,?)",
                             (rid, acc_id, None, f"Simulated reel #{reel_n} for @{username}",
                              f"{d.isoformat()}T{rng.randint(6, 22):02d}:00:00+0000", d.isoformat()))
                total = 0.0
                watch = rng.randint(3500, 14000)
                eng = rng.uniform(0.5, 1.8)
                for age in range((today - d).days):
                    gain = base * math.exp(-decay * age) * rng.uniform(0.7, 1.3)
                    total += gain
                    day = (d + dt.timedelta(days=age)).isoformat()
                    daily_views[day] = daily_views.get(day, 0) + gain
                    snap = (d + dt.timedelta(days=age + 1)).isoformat()
                    if age <= 45 or age % 7 == 0:
                        v = int(total)
                        e = eng
                        conn.execute("INSERT INTO reel_snapshots(reel_id, snap_date, views, reach, likes, comments, saved,"
                                     " shares, total_interactions, avg_watch_time_ms, total_watch_time_ms)"
                                     " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                     (rid, snap, v, int(v * 0.62), int(v * 0.045 * e), int(v * 0.002 * e), int(v * 0.006 * e),
                                      int(v * 0.004 * e), int(v * 0.057 * e), watch, v * watch))
                        conn.execute("UPDATE reels SET last_snapshot_date = ? WHERE id = ?", (snap, rid))
        conn.execute("UPDATE accounts SET media_count = ? WHERE id = ?", (reel_n, acc_id))
        for i in range(days):
            day = (start + dt.timedelta(days=i)).isoformat()
            rv = daily_views.get(day, 0)
            other = size * rng.uniform(0.05, 0.2)
            views = int(rv + other)
            taps = int(views * rng.uniform(0.0015, 0.004))
            installs = max(0, int(round(views * install_rate * rng.uniform(0.6, 1.4))))
            follows = int(views * rng.uniform(0.0008, 0.002))
            conn.execute("INSERT INTO account_daily(account_id, date, views, reel_views, reach, accounts_engaged,"
                         " total_interactions, profile_views, profile_links_taps, follows, unfollows)"
                         " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (acc_id, day, views, int(rv), int(views * 0.6), int(views * 0.03), int(views * 0.05),
                          int(views * 0.01), taps, follows, int(follows * rng.uniform(0.1, 0.4))))
            conn.execute("INSERT INTO installs_daily(account_id, date, installs, clicks) VALUES (?,?,?,?)",
                         (acc_id, day, installs, taps))
        # a monthly cost for some channels so CPM / CPI have something to show
        if rng.random() < 0.7:
            monthly = rng.choice([150, 300, 500, 800, 1200])
            for i in range(days):
                conn.execute("INSERT INTO costs(account_id, date, amount, note) VALUES (?,?,?,?)",
                             (acc_id, (start + dt.timedelta(days=i)).isoformat(), monthly / 30,
                              "simulated monthly content cost"))
    conn.commit()
    conn.close()
