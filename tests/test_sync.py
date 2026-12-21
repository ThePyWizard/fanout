"""Offline tests: the sync and import paths against canned Graph API / PostHog responses."""
import json
import os
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _env  # noqa: E402,F401  (test settings, before fanout is imported)

from fanout import analytics, config, db, digest, meta_api, posthog, sync, tokens  # noqa: E402

CALLS = []


def fake_request(url, method="GET", data=None, retries=3):
    u = urllib.parse.urlparse(url)
    q = dict(urllib.parse.parse_qsl(u.query))
    path = u.path.split("/", 2)[-1]
    CALLS.append((path, q))
    if path == "123":
        return {"id": "123", "username": "acct", "followers_count": 5000, "media_count": 3}
    if path == "123/media":
        return {"data": [
            {"id": "m1", "media_product_type": "REELS", "timestamp": "2026-12-10T18:00:00+0000", "caption": "a", "permalink": "p"},
            {"id": "m2", "media_product_type": "FEED", "timestamp": "2026-12-09T18:00:00+0000"},
        ]}
    if path == "123/insights":
        metrics = q["metric"].split(",")
        if q.get("metric_type") != "total_value":  # follower_count time series
            return {"data": [{"name": "follower_count", "values": [{"value": 7, "end_time": "2026-12-15T08:00:00+0000"}]}]}
        if "website_clicks" in metrics and len(metrics) > 1:
            raise meta_api.GraphError("(#100) metric not supported", 100)
        if "website_clicks" in metrics:
            raise meta_api.GraphError("(#100) metric not supported", 100)
        if q.get("breakdown") == "media_product_type":
            return {"data": [{"name": "views", "total_value": {"value": 900, "breakdowns": [{"results": [
                {"dimension_values": ["REEL"], "value": 800}, {"dimension_values": ["POST"], "value": 100}]}]}}]}
        if q.get("breakdown") == "follow_type":
            return {"data": [{"name": "follows_and_unfollows", "total_value": {"breakdowns": [{"results": [
                {"dimension_values": ["FOLLOWER"], "value": 12}, {"dimension_values": ["NON_FOLLOWER"], "value": 3}]}]}}]}
        return {"data": [{"name": m, "total_value": {"value": 100 + i}} for i, m in enumerate(metrics)]}
    if path == "m1/insights":
        metrics = q["metric"].split(",")
        if "ig_reels_video_view_total_time" in metrics and len(metrics) > 1:
            raise meta_api.GraphError("(#100) bad metric", 100)
        if metrics == ["ig_reels_video_view_total_time"]:
            raise meta_api.GraphError("(#100) bad metric", 100)
        return {"data": [{"name": m, "values": [{"value": 1000}]} for m in metrics]}
    raise AssertionError(f"unexpected call {path}")


class SyncTest(unittest.TestCase):
    def test_sync_and_import(self):
        meta_api._request = fake_request
        conn = db.connect()
        conn.execute("INSERT INTO accounts(id, username, api_host) VALUES ('123','acct','instagram')")
        tokens.put(conn, "123", "tok", None)
        conn.commit()
        res = sync.run(log=lambda m: None)
        self.assertEqual(res["errors"], 0, res)
        rows = conn.execute("SELECT * FROM account_daily WHERE views IS NOT NULL").fetchall()
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0]["reel_views"], 800)
        self.assertEqual(rows[0]["follows"], 12)
        self.assertIsNone(rows[0]["website_clicks"])  # learned as unsupported
        self.assertIn("website_clicks", db.kv_get(conn, "unsupported:user:instagram"))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM reels").fetchone()[0], 1)
        snap = conn.execute("SELECT * FROM reel_snapshots").fetchone()
        self.assertEqual(snap["views"], 1000)
        self.assertNotIn("access_token", json.dumps(res))

        # second run the same day: only the recent days are re-read, no duplicate snapshot
        CALLS.clear()
        sync.run(log=lambda m: None)
        self.assertFalse(any(p == "m1/insights" for p, _ in CALLS))

        # PostHog endpoint rows -> visits, store clicks, installs; two projects add up; unknown values parked
        pages = {
            "1": {"columns": ["date", "utm_campaign", "bio_visits", "store_clicks", "installs"],
                  "results": [["2026-12-12", "ACCT", 30, 10, 40], ["2026-12-12", "unknown_page", 5, 1, 9]]},
            "2": {"columns": ["date", "utm_campaign", "bio_visits", "store_clicks", "installs"],
                  "results": [["2026-12-12", "acct/", 3, 1, 2]]},
        }
        seen = []

        def fake_post(url, body):
            seen.append(url)
            return pages[url.split("/projects/")[1].split("/")[0]]
        orig = (posthog._post, config.POSTHOG_API_KEY, config.POSTHOG_PROJECTS)
        posthog._post, config.POSTHOG_API_KEY, config.POSTHOG_PROJECTS = fake_post, "k", "1:2,2"
        try:
            out = posthog.import_posthog(log=lambda m: None)
        finally:
            posthog._post, config.POSTHOG_API_KEY, config.POSTHOG_PROJECTS = orig
        self.assertTrue(seen[0].endswith("/api/projects/1/endpoints/instagram_bio_link_daily/run?version=2"))
        self.assertEqual(out["channel_days"], 1)
        row = conn.execute("SELECT installs, clicks, store_clicks FROM installs_daily").fetchone()
        self.assertEqual(tuple(row), (42, 33, 11))
        self.assertEqual(conn.execute("SELECT utm_value FROM installs_unmapped").fetchone()[0], "unknown_page")
        self.assertEqual(conn.execute("SELECT status FROM sync_log WHERE kind = 'posthog'").fetchone()[0], "ok")
        ch = analytics.channel(conn, "123", 30)
        if "2026-12-12" in ch["dates"]:
            self.assertEqual(ch["daily"]["store_clicks"][ch["dates"].index("2026-12-12")], 11)

        self.assertIsNotNone(analytics.overview(conn, 7, False)["channels"])

    def test_high_performers_and_digest(self):
        conn = db.connect()
        conn.execute("INSERT INTO accounts(id, username, active, is_demo) VALUES ('hp', 'hpchan', 1, 0) ON CONFLICT DO NOTHING")
        end = analytics.date_range(1)[0]
        day = __import__("datetime").date.fromisoformat(end)
        views = [1000, 1200, 900, 1100, 1000, 1050, 30000]   # six ordinary reels, then one hit
        for i, v in enumerate(views):
            posted = (day - __import__("datetime").timedelta(days=60 - i * 9 if i < 6 else 1)).isoformat()
            rid = f"hp{i}"
            conn.execute("INSERT INTO reels(id, account_id, posted_at, posted_date) VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
                         (rid, "hp", posted + "T12:00:00+0000", posted))
            conn.execute("INSERT INTO reel_snapshots(reel_id, snap_date, views) VALUES (?,?,?) ON CONFLICT DO NOTHING",
                         (rid, end, v))
        conn.commit()
        window = analytics.date_range(7)
        hp = analytics.high_performers(conn, ["hp"], window)
        self.assertEqual([h["id"] for h in hp], ["hp6"])
        self.assertEqual(hp[0]["usual_views"], 1025)
        stats = analytics.post_stats(conn, ["hp"], analytics.date_range(90))
        self.assertEqual(stats["hp"]["posts"], 7)
        mail = digest.build(conn)
        self.assertIn("@hpchan", mail["html"])
        self.assertIn("High performers", mail["html"])
        self.assertTrue(mail["subject"].startswith("Fanout · "))
        db.forget_account(conn, "hp")   # leave the shared test database as other tests expect it
        conn.close()

    def test_reel_daily_views(self):
        snaps = [{"snap_date": "2026-12-02", "views": 100}, {"snap_date": "2026-12-03", "views": 160},
                 {"snap_date": "2026-12-10", "views": 230}]
        out = analytics.reel_daily_views(snaps, "2026-12-01")
        self.assertAlmostEqual(out["2026-12-01"], 100)
        self.assertAlmostEqual(out["2026-12-02"], 60)
        self.assertAlmostEqual(sum(out.values()), 230)
        # baseline: first snapshot long after posting is not attributed
        out = analytics.reel_daily_views(snaps, "2026-10-01")
        self.assertAlmostEqual(sum(out.values()), 130)


if __name__ == "__main__":
    unittest.main()


class AppGroupingTest(unittest.TestCase):
    def test_overview_filters_by_app(self):
        conn = db.connect()
        app_id = conn.execute("INSERT INTO apps(name) VALUES ('Planner') RETURNING id").fetchone()[0]
        for acc, app in (("g1", app_id), ("g2", app_id), ("g3", None)):
            conn.execute("INSERT INTO accounts(id, username, app_id) VALUES (?, ?, ?)", (acc, acc, app))
        conn.commit()
        ids = lambda app: sorted(c["id"] for c in analytics.overview(conn, 7, False, app)["channels"] if c["id"].startswith("g"))
        self.assertEqual(ids(str(app_id)), ["g1", "g2"])
        self.assertEqual(ids("none"), ["g3"])
        self.assertEqual(ids("all"), ["g1", "g2", "g3"])
        listing = analytics.apps(conn, False)
        self.assertEqual([(a["name"], a["channels"]) for a in listing["apps"]], [("Planner", 2)])
        # deleting an app keeps its channels, now with no app
        conn.execute("DELETE FROM apps WHERE id = ?", (app_id,))
        conn.commit()
        self.assertEqual(ids("none"), ["g1", "g2", "g3"])


class UnifiedLoginTest(unittest.TestCase):
    def setUp(self):
        from fanout import config
        self.config = config
        self.saved = (config.IG_APP_ID, config.IG_APP_SECRET, config.META_LOGIN_CONFIG_ID, config.LOGIN_MODE)
        config.IG_APP_ID, config.IG_APP_SECRET = "111", "shh"
        config.META_LOGIN_CONFIG_ID, config.LOGIN_MODE = "999", "unified"
        self.orig = meta_api._request

    def tearDown(self):
        c = self.config
        c.IG_APP_ID, c.IG_APP_SECRET, c.META_LOGIN_CONFIG_ID, c.LOGIN_MODE = self.saved
        meta_api._request = self.orig

    def test_authorize_url_uses_config_id(self):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(meta_api.unified_authorize_url("st")).query))
        self.assertEqual((q["config_id"], q["client_id"], q["response_type"], q["state"]), ("999", "111", "code", "st"))
        self.assertNotIn("scope", q)  # permissions come from the configuration, not the URL

    def test_exchange_discovery_and_proof(self):
        seen = []

        def fake(url, method="GET", data=None, retries=3):
            u = urllib.parse.urlparse(url)
            q = dict(urllib.parse.parse_qsl(u.query))
            seen.append((u.netloc, u.path, q))
            if u.path.endswith("/oauth/access_token"):
                return {"access_token": "SUAT", "token_type": "bearer"}
            if u.path.endswith("/me/assigned_instagram_accounts"):
                return {"data": [{"id": "177"}]}
            if u.path.endswith("/177"):
                return {"id": "177", "username": "chan", "followers_count": 10}
            raise AssertionError(url)

        meta_api._request = fake
        tok = meta_api.unified_exchange_code("CODE")
        self.assertEqual(tok, {"access_token": "SUAT", "expires_in": None})
        accts = meta_api.Client(tok["access_token"], "facebook").assigned_instagram_accounts()
        self.assertEqual([a["username"] for a in accts], ["chan"])
        graph_calls = [c for c in seen if "/oauth/" not in c[1]]
        self.assertTrue(all(c[0] == "graph.facebook.com" for c in seen))
        self.assertTrue(all(c[2].get("appsecret_proof") == meta_api.appsecret_proof("SUAT") for c in graph_calls))
        self.assertNotIn("appsecret_proof", seen[0][2])
        # Instagram-host clients never send a proof
        self.assertIsNone(meta_api.Client("x", "instagram")._proof())


class InsightsWindowTest(unittest.TestCase):
    def test_one_day_window_excludes_previous_day_end(self):
        import datetime as dt
        d = dt.date(2026, 11, 21)
        start, end = sync.day_bounds(d)
        since, until = sync.insights_window(d)
        # Meta counts a day when its end falls in [since, until]: the previous day ends at `start`.
        self.assertGreater(since, start)
        self.assertEqual(until, end)
        self.assertEqual(until - since, 86400 - 1)


class OncePerDayTest(unittest.TestCase):
    def test_synced_today_and_skip(self):
        import datetime as dt
        self.assertFalse(sync.synced_today(None))
        self.assertTrue(sync.synced_today(sync.now_iso()))
        yesterday = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=2)).isoformat(timespec="seconds")
        self.assertFalse(sync.synced_today(yesterday))
        self.assertGreater(sync.next_sync_at(), sync.now_iso())

        conn = db.connect()
        conn.execute("INSERT INTO accounts(id, username, api_host, active, is_demo, last_synced_at) "
                     "VALUES ('daily1', 'daily1', 'instagram', 1, 0, ?) ON CONFLICT(id) DO UPDATE SET "
                     "last_synced_at = excluded.last_synced_at", (sync.now_iso(),))
        tokens.put(conn, "daily1", "tok", None)
        conn.commit()
        orig = meta_api._request

        def boom(*a, **k):
            raise AssertionError("must not call Meta for a channel synced today")
        meta_api._request = boom
        try:
            res = sync.run(only="daily1", log=lambda m: None)
        finally:
            meta_api._request = orig
        self.assertEqual((res["accounts"], res["skipped"], res["api_calls"]), (0, 1, 0))

        meta_api._request = boom
        try:  # force overrides the rule (it reaches Meta, which this fake refuses)
            res = sync.run(only="daily1", log=lambda m: None, force=True)
        finally:
            meta_api._request = orig
        self.assertEqual((res["accounts"], res["skipped"]), (1, 0))
        conn.execute("DELETE FROM accounts WHERE id = 'daily1'")
        conn.commit()
