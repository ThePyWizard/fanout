"""Offline tests: the sync and import paths against canned Graph API / Metabase responses."""
import json
import os
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["FANOUT_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["FANOUT_ACCOUNT_BACKFILL_DAYS"] = "5"

from fanout import analytics, db, meta_api, metabase, sync  # noqa: E402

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
        conn.execute("INSERT INTO accounts(id, username, api_host, access_token) VALUES ('123','acct','instagram','tok')")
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

        # metabase rows -> installs, unknown values parked
        out = metabase.ingest([
            {"date": "2026-12-12", "utm_source": "ACCT", "installs": "40"},
            {"date": "2026-12-12T00:00:00Z", "utm_source": "acct", "installs": 2},
            {"date": "2026-12-12", "utm_source": "unknown_page", "installs": 9},
        ], date_col="date", key_col="utm_source", installs_col="installs")
        self.assertEqual(out["channel_days"], 1)
        self.assertEqual(conn.execute("SELECT installs FROM installs_daily").fetchone()[0], 42)
        self.assertEqual(conn.execute("SELECT utm_value FROM installs_unmapped").fetchone()[0], "unknown_page")

        self.assertIsNotNone(analytics.overview(conn, 7, False)["channels"])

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
        app_id = conn.execute("INSERT INTO apps(name) VALUES ('Planner')").lastrowid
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
