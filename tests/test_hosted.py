"""Hosted (view-only) mode: reads work, changes are refused, and the only write is "Request sync"."""
import http.client
import json
import os
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _env  # noqa: E402,F401  (test settings, before fanout is imported)

from fanout import config, db, server, sync  # noqa: E402


class HostedTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved = (config.HOSTED, config.DASHBOARD_PASSWORD)
        config.HOSTED, config.DASHBOARD_PASSWORD = True, ""   # sign-in itself is covered in test_auth
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        config.HOSTED, config.DASHBOARD_PASSWORD = cls._saved

    def setUp(self):
        conn = db.connect()
        conn.execute("DELETE FROM sync_requests")
        conn.commit()
        conn.close()

    def req(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=json.dumps(body) if body is not None else None,
                  headers={"Content-Type": "application/json"} if body is not None else {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, r.getheader("Location"), data

    def test_reads_work(self):
        for path in ("/api/session", "/api/overview?days=7", "/api/settings", "/api/sync-request"):
            status, _, data = self.req("GET", path)
            self.assertEqual(status, 200, path)
        self.assertTrue(json.loads(self.req("GET", "/api/session")[2])["hosted"])

    def test_changes_refused(self):
        for path, body in (("/api/sync", {}), ("/api/import/posthog", {}), ("/api/apps", {"name": "X"}),
                           ("/api/accounts/a/forget", {}), ("/api/accounts/a/update", {"active": False}),
                           ("/api/unmapped/assign", {"utm_value": "x", "account_id": "a"}), ("/api/demo", {})):
            status, _, data = self.req("POST", path, body)
            self.assertEqual(status, 403, path)
            self.assertIn("view-only", json.loads(data)["error"])

    def test_connect_blocked(self):
        for path in ("/connect/instagram", "/auth/instagram/callback?code=x&state=y"):
            status, loc, _ = self.req("GET", path)
            self.assertEqual(status, 302, path)
            self.assertIn("err=", loc)

    def test_request_sync(self):
        status, _, data = self.req("POST", "/api/sync-request", {})
        self.assertEqual(status, 200)
        first = json.loads(data)["request"]
        self.assertIsNone(first["finished_at"])
        # asking again while one is waiting doesn't queue a second
        again = json.loads(self.req("POST", "/api/sync-request", {})[2])
        self.assertEqual(again["request"]["id"], first["id"])
        # the Mac side answers it; the sync itself is faked so the test never calls Meta
        real_run, sync.run = sync.run, lambda **kw: {"accounts": 2, "skipped": 3, "errors": 0}
        try:
            out = sync.run_requests(log=lambda m: None)
        finally:
            sync.run = real_run
        self.assertEqual(out["accounts"], 2)
        done = json.loads(self.req("GET", "/api/sync-request")[2])["request"]
        self.assertTrue(done["finished_at"])
        self.assertEqual(done["result"], "2 synced, 3 already up to date, 0 errors")
        self.assertIsNone(sync.run_requests(log=lambda m: None))   # nothing left to do


if __name__ == "__main__":
    unittest.main()
