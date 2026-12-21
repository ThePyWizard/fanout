"""Sign-in: the login page, session cookies, rate limiting, sign-out, and cross-site POSTs."""
import http.client
import os
import sys
import threading
import unittest
import urllib.parse
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _env  # noqa: E402,F401  (test settings, before fanout is imported)

from fanout import auth, config, db, server  # noqa: E402

PW = "correct horse battery"


class AuthFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._pw = config.DASHBOARD_PASSWORD
        config.DASHBOARD_PASSWORD = PW
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        config.DASHBOARD_PASSWORD = cls._pw

    def setUp(self):
        conn = db.connect()
        conn.execute("DELETE FROM login_attempts")
        conn.commit()
        conn.close()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def login(self, pw, nxt="/", headers=None):
        body = urllib.parse.urlencode({"password": pw, "next": nxt})
        h = {"Content-Type": "application/x-www-form-urlencoded"} | (headers or {})
        return self.req("POST", "/login", body, h)

    def test_signed_out(self):
        r, _ = self.req("GET", "/")
        self.assertEqual((r.status, r.getheader("Location")), (303, "/login"))
        self.assertIsNone(r.getheader("WWW-Authenticate"))  # no browser password popup
        r, _ = self.req("GET", "/?x=1")
        self.assertEqual(r.getheader("Location"), "/login?next=%2F%3Fx%3D1")
        r, body = self.req("GET", "/api/overview")
        self.assertEqual(r.status, 401)
        self.assertIn(b'"login": true', body)
        for public in ("/login", "/privacy", "/data-deletion", "/styles.css"):
            self.assertEqual(self.req("GET", public)[0].status, 200, public)
        r, body = self.req("GET", "/login?next=%2Fx")
        self.assertIn(b'value="/x"', body)

    def test_login_session_logout(self):
        r, body = self.login("wrong")
        self.assertEqual(r.status, 401)
        self.assertIn(b"password isn&#x27;t right", body)
        self.assertIsNone(r.getheader("Set-Cookie"))

        r, _ = self.login(PW, "/reels?x=1")
        self.assertEqual((r.status, r.getheader("Location")), (303, "/reels?x=1"))
        cookie = r.getheader("Set-Cookie")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        token = cookie.split(";")[0]
        jar = {"Cookie": token}
        self.assertEqual(self.req("GET", "/api/session", headers=jar)[0].status, 200)
        r, _ = self.req("GET", "/login", headers=jar)  # already signed in
        self.assertEqual((r.status, r.getheader("Location")), (303, "/"))

        # changing the password ends every session
        config.DASHBOARD_PASSWORD = PW + "!"
        self.assertEqual(self.req("GET", "/api/session", headers=jar)[0].status, 401)
        config.DASHBOARD_PASSWORD = PW
        self.assertEqual(self.req("GET", "/api/session", headers=jar)[0].status, 200)

        r, _ = self.req("POST", "/logout", headers=jar)
        self.assertEqual((r.status, r.getheader("Location")), (303, "/login"))
        self.assertIn("Max-Age=0", r.getheader("Set-Cookie"))
        self.assertEqual(self.req("GET", "/api/session", headers=jar)[0].status, 401)

    def test_open_redirects_refused(self):
        for bad in ("https://evil.example", "//evil.example", "/\\evil.example", "javascript:alert(1)"):
            r, _ = self.login(PW, bad)
            self.assertEqual(r.getheader("Location"), "/", bad)

    def test_rate_limit(self):
        h = {"CF-Connecting-IP": "203.0.113.9"}
        for _ in range(auth.MAX_FAILS_PER_CLIENT):
            self.assertEqual(self.login("nope", headers=h)[0].status, 401)
        r, body = self.login(PW, headers=h)  # even the right password waits
        self.assertEqual(r.status, 429)
        self.assertIn(b"Too many", body)
        self.assertEqual(self.login(PW, headers={"CF-Connecting-IP": "203.0.113.10"})[0].status, 303)

    def test_cross_site_post_refused(self):
        r, _ = self.login(PW)
        jar = {"Cookie": r.getheader("Set-Cookie").split(";")[0]}
        r, _ = self.req("POST", "/api/sync", "{}", jar | {"Origin": "https://evil.example", "Content-Type": "application/json"})
        self.assertEqual(r.status, 403)
        r, _ = self.req("POST", "/login", "password=" + urllib.parse.quote(PW), {"Origin": "https://evil.example"})
        self.assertEqual(r.status, 403)


if __name__ == "__main__":
    unittest.main()
