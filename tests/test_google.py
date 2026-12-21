"""Sign in with Google: only verified Workspace accounts on the allowed domain (or listed addresses) get in."""
import http.client
import json
import os
import sys
import threading
import time
import unittest
import urllib.parse
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _env  # noqa: E402,F401  (test settings, before fanout is imported)

from fanout import auth, config, db, google_auth, server  # noqa: E402

CLAIMS = {
    "ok": {"email": "ana@example.com", "email_verified": True, "hd": "example.com"},
    "personal": {"email": "ana@example.com", "email_verified": True},          # matching address, no Workspace
    "gmail": {"email": "someone@gmail.com", "email_verified": True},
    "unverified": {"email": "bo@example.com", "email_verified": False, "hd": "example.com"},
    "other_ws": {"email": "cy@other.com", "email_verified": True, "hd": "other.com"},
    "guest": {"email": "guest@partner.org", "email_verified": True},           # listed individually
}


class GoogleSignInTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved = {k: getattr(config, k) for k in
                      ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "ALLOWED_DOMAINS", "ALLOWED_EMAILS",
                       "DASHBOARD_PASSWORD", "PUBLIC_URL")}
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        config.GOOGLE_CLIENT_ID, config.GOOGLE_CLIENT_SECRET = "client-123", "secret-xyz"
        config.ALLOWED_DOMAINS, config.ALLOWED_EMAILS = ["example.com"], ["guest@partner.org"]
        config.DASHBOARD_PASSWORD = "old shared password"     # Google replaces it
        config.PUBLIC_URL = f"http://127.0.0.1:{cls.port}"
        cls._exchange = google_auth.exchange
        google_auth.exchange = lambda code, verifier, nonce: dict(CLAIMS[code])   # no call to Google
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        google_auth.exchange = cls._exchange
        for k, v in cls._saved.items():
            setattr(config, k, v)

    def req(self, method, path, headers=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def start(self, nxt="/"):
        r, _ = self.req("GET", "/auth/google?next=" + urllib.parse.quote(nxt))
        self.assertEqual(r.status, 302)
        loc = urllib.parse.urlparse(r.getheader("Location"))
        q = dict(urllib.parse.parse_qsl(loc.query))
        cookie = r.getheader("Set-Cookie").split(";")[0]
        return loc, q, cookie

    def finish(self, code, state, cookie):
        return self.req("GET", f"/auth/google/callback?code={code}&state={urllib.parse.quote(state)}",
                        {"Cookie": cookie})

    def test_login_page_offers_google_only(self):
        r, body = self.req("GET", "/login")
        self.assertIn(b"Sign in with Google", body)
        self.assertNotIn(b'name="password"', body)
        r, body = self.req("POST", "/login", {"Content-Type": "application/x-www-form-urlencoded"},
                           "password=old+shared+password")
        self.assertEqual(r.status, 400)              # the old shared password no longer works
        self.assertIsNone(r.getheader("Set-Cookie"))

    def test_redirect_to_google(self):
        loc, q, cookie = self.start()
        self.assertEqual(loc.netloc, "accounts.google.com")
        self.assertEqual(q["client_id"], "client-123")
        self.assertEqual(q["hd"], "example.com")
        self.assertEqual(q["code_challenge_method"], "S256")
        self.assertEqual(q["redirect_uri"], f"http://127.0.0.1:{self.port}/auth/google/callback")
        self.assertTrue(q["state"] and q["nonce"])
        self.assertTrue(cookie.startswith("fanout_google="))

    def test_workspace_account_signs_in(self):
        _, q, cookie = self.start("/#/reels")
        r, _ = self.finish("ok", q["state"], cookie)
        self.assertEqual(r.status, 303)
        self.assertEqual(r.getheader("Location"), "/#/reels")
        session = r.getheader("Set-Cookie").split(";")[0]
        self.assertTrue(session.startswith("fanout_session=") and len(session) > 30)
        self.assertIn("Max-Age=604800", r.getheader("Set-Cookie"))     # 7 days
        r, body = self.req("GET", "/api/session", {"Cookie": session})
        self.assertEqual(json.loads(body)["email"], "ana@example.com")
        r, _ = self.req("GET", "/api/overview?days=7", {"Cookie": session})
        self.assertEqual(r.status, 200)

    def test_listed_individual_signs_in(self):
        _, q, cookie = self.start()
        self.assertEqual(self.finish("guest", q["state"], cookie)[0].status, 303)

    def test_others_refused(self):
        for code in ("personal", "gmail", "unverified", "other_ws"):
            _, q, cookie = self.start()
            r, body = self.finish(code, q["state"], cookie)
            self.assertEqual(r.status, 403, code)
            self.assertIsNone(r.getheader("Set-Cookie"), code)

    def test_state_must_match_this_browser(self):
        _, q, cookie = self.start()
        r, _ = self.finish("ok", "forged-state", cookie)
        self.assertEqual(r.status, 400)
        r, _ = self.finish("ok", q["state"], "fanout_google=")           # no cookie: another browser
        self.assertEqual(r.status, 400)

    def test_signed_out_api_refused(self):
        r, _ = self.req("GET", "/api/overview?days=7")
        self.assertEqual(r.status, 401)

    def test_changing_allow_list_signs_everyone_out(self):
        _, q, cookie = self.start()
        session = self.finish("ok", q["state"], cookie)[0].getheader("Set-Cookie").split(";")[0]
        config.ALLOWED_DOMAINS = ["example.com", "new.com"]
        try:
            self.assertEqual(self.req("GET", "/api/overview?days=7", {"Cookie": session})[0].status, 401)
        finally:
            config.ALLOWED_DOMAINS = ["example.com"]

    def test_claim_checks(self):
        good = {"iss": "https://accounts.google.com", "aud": "client-123", "exp": time.time() + 300, "nonce": "n1"}
        google_auth.check_claims(dict(good), "n1")
        for bad in ({"aud": "someone-else"}, {"iss": "https://evil.example"}, {"exp": time.time() - 1}, {"nonce": "n2"}):
            with self.assertRaises(google_auth.GoogleSignInError):
                google_auth.check_claims({**good, **bad}, "n1")


if __name__ == "__main__":
    unittest.main()
