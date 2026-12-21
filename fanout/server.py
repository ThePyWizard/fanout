"""HTTP server: JSON API, OAuth connect flow, and the static dashboard."""
from __future__ import annotations

import base64
import html
import json
import mimetypes
import secrets
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import analytics, auth, config, costs, db, google_auth, meta_api, posthog, sync, tokens

WEB = Path(__file__).resolve().parent / "web"
_oauth_states: dict[str, float] = {}
_job = {"running": False, "kind": None, "started": None, "log": [], "result": None}
_job_lock = threading.Lock()


def _start_job(kind: str, fn) -> bool:
    with _job_lock:
        if _job["running"]:
            return False
        _job.update(running=True, kind=kind, started=time.time(), log=[], result=None)

    def runner():
        try:
            _job["result"] = fn(lambda m: _job["log"].append(str(m)))
        except Exception as e:  # surfaced in the UI
            _job["result"] = {"error": str(e)}
            _job["log"].append(traceback.format_exc(limit=2))
        finally:
            _job["running"] = False

    threading.Thread(target=runner, daemon=True).start()
    return True


class Handler(BaseHTTPRequestHandler):
    server_version = "Fanout"

    def log_message(self, fmt, *args):  # keep tokens out of logs: only log the path
        print(f"{self.command} {self.path.split('?')[0]} {args[1] if len(args) > 1 else ''}")

    # ---- helpers -------------------------------------------------------
    # Reachable without signing in: the sign-in page and what it needs, plus Meta's required pages.
    PUBLIC = {"/login", "/privacy", "/data-deletion", "/styles.css", "/mark.svg", "/auth/google", "/auth/google/callback"}

    def _cookie(self, name: str) -> str | None:
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name:
                return v
        return None

    def _client(self) -> str:
        if config.HOSTED:  # behind the host's proxy: it sets the real client address
            fwd = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            return self.headers.get("X-Real-IP") or fwd or self.client_address[0]
        # On the Mac, Fanout listens on 127.0.0.1 behind the tunnel, so the tunnel's header names the client.
        return self.headers.get("CF-Connecting-IP") or self.client_address[0]

    def _https(self) -> bool:
        return self.headers.get("X-Forwarded-Proto") == "https" or config.PUBLIC_URL.startswith("https://")

    def _same_origin(self) -> bool:
        """Refuse cross-site POSTs (CSRF). Browsers send Origin on every POST."""
        origin = self.headers.get("Origin")
        if not origin:
            return True  # not a browser form/fetch (curl, scripts); the session cookie still applies
        host = self.headers.get("Host", "")
        allowed = {f"http://{host}", f"https://{host}", config.PUBLIC_URL}
        return origin.rstrip("/") in allowed

    def _signed_in(self) -> bool:
        if not auth.enabled():
            return True
        conn = db.connect()
        try:
            return auth.valid(conn, self._cookie(auth.COOKIE))
        finally:
            conn.close()

    def _authorized(self) -> bool:
        path = urllib.parse.urlparse(self.path).path
        if config.HOSTED and not auth.enabled() and path not in ("/privacy", "/data-deletion", "/styles.css", "/mark.svg"):
            # A hosted dashboard never runs open: with no sign-in configured it shows nothing.
            msg = ("Sign-in isn't set up yet. Add FANOUT_GOOGLE_CLIENT_ID, FANOUT_GOOGLE_CLIENT_SECRET and "
                   "FANOUT_ALLOWED_DOMAINS (or FANOUT_DASHBOARD_PASSWORD) to the host's environment, then redeploy.")
            if path.startswith("/api/"):
                self._json({"error": msg}, 503)
            else:
                body = (f'<!DOCTYPE html><meta charset="utf-8"><title>Fanout</title><link rel="stylesheet" href="/styles.css">'
                        f'<main class="login-wrap"><div class="card login-card"><h1>Almost there</h1><p>{html.escape(msg)}</p></div></main>').encode()
                self.send_response(503)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            return False
        if path in self.PUBLIC or self._signed_in():
            return True
        if path.startswith("/api/") or self.command != "GET":
            self._json({"error": "Signed out. Sign in again.", "login": True}, 401)
        else:
            nxt = self.path if self.path != "/" else ""
            self._redirect("/login" + ("?next=" + urllib.parse.quote(nxt, safe="") if nxt else ""), 303)
        return False

    @staticmethod
    def _safe_next(nxt: str) -> str:
        nxt = (nxt or "").strip()
        if not nxt.startswith("/") or nxt.startswith("//") or nxt.startswith("/\\") or any(c in nxt for c in "\r\n"):
            return "/"
        return nxt

    def _login_page(self, error: str = "", nxt: str = "/", status: int = 200, disabled: bool = False):
        page = (WEB / "login.html").read_text()
        err = f'<p class="login-error" role="alert">{html.escape(error)}</p>' if error else ""
        google = ""
        if auth.google_enabled():
            href = "/auth/google?next=" + urllib.parse.quote(self._safe_next(nxt), safe="")
            google = (f'<a class="btn primary google-btn" id="googleBtn" href="{html.escape(href, quote=True)}">'
                      '<svg viewBox="0 0 48 48" width="18" height="18" aria-hidden="true"><path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z"/><path fill="#FF3D00" d="m6.3 14.7 6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z"/><path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z"/><path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C36.9 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z"/></svg>'
                      'Sign in with Google</a>'
                      '<p class="login-help">Use your work Google account. You\'ll stay signed in on this device for 7 days.</p>')
        if not auth.password_enabled():
            start, end = page.find("<!--pw-->"), page.find("<!--/pw-->")
            page = page[:start] + page[end + len("<!--/pw-->"):]
        page = (page.replace("{{error}}", err).replace("{{google}}", google)
                .replace("{{next}}", html.escape(self._safe_next(nxt), quote=True))
                .replace("{{disabled}}", "disabled" if disabled else ""))
        body = page.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _set_session_cookie(self, token: str, max_age: int):
        attrs = f"{auth.COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}"
        self.send_header("Set-Cookie", attrs + ("; Secure" if self._https() else ""))

    def _do_login(self):
        n = min(int(self.headers.get("Content-Length") or 0), 4096)
        form = {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(n).decode(errors="replace")).items()}
        nxt = self._safe_next(form.get("next", "/"))
        if not auth.enabled():
            return self._redirect(nxt, 303)
        if not auth.password_enabled():
            return self._login_page("Sign in with your Google account.", nxt, 400)
        client = self._client()
        conn = db.connect()
        try:
            wait = auth.locked_out(conn, client)
            if wait:
                return self._login_page(f"Too many wrong passwords. Try again in {max(1, wait // 60)} min.", nxt, 429)
            if not auth.check_password(form.get("password", "")):
                auth.record_failure(conn, client)
                return self._login_page("That password isn't right. Check it and try again.", nxt, 401)
            auth.clear_failures(conn, client)
            token = auth.create(conn, self.headers.get("User-Agent", ""))
        finally:
            conn.close()
        self.send_response(303)
        self._set_session_cookie(token, auth.session_days() * 86400)
        self.send_header("Location", nxt)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    # ---- Google sign-in ----------------------------------------------
    OAUTH_COOKIE = "fanout_google"

    def _google_start(self, q):
        if not auth.google_enabled():
            return self._redirect("/login", 303)
        state, nonce, verifier = (secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48))
        nxt = self._safe_next(q.get("next", "/"))
        # Held in a short-lived cookie rather than server memory, so it works on a serverless host.
        val = base64.urlsafe_b64encode(json.dumps({"s": state, "n": nonce, "v": verifier, "next": nxt}).encode()).decode()
        self.send_response(302)
        self.send_header("Set-Cookie", f"{self.OAUTH_COOKIE}={val}; Path=/auth/google; HttpOnly; SameSite=Lax; Max-Age=600"
                         + ("; Secure" if self._https() else ""))
        self.send_header("Location", google_auth.authorize_url(state, nonce, verifier))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _google_callback(self, q):
        if not auth.google_enabled():
            return self._redirect("/login", 303)
        try:
            saved = json.loads(base64.urlsafe_b64decode(self._cookie(self.OAUTH_COOKIE) or ""))
        except (ValueError, TypeError):
            saved = {}
        nxt = self._safe_next(saved.get("next", "/"))
        if "error" in q:
            return self._login_page("Google sign-in was cancelled.", nxt, 400)
        if not saved.get("s") or not secrets.compare_digest(str(q.get("state", "")), saved["s"]):
            return self._login_page("That sign-in link expired or came from another browser. Try again.", nxt, 400)
        try:
            claims = google_auth.exchange(q.get("code", ""), saved["v"], saved["n"])
            email = google_auth.allowed_email(claims)
        except google_auth.GoogleSignInError as e:
            return self._login_page(str(e), nxt, 403)
        conn = db.connect()
        try:
            token = auth.create(conn, self.headers.get("User-Agent", ""), email=email)
        finally:
            conn.close()
        self.send_response(303)
        # One Set-Cookie only (some serverless runtimes keep just one); the sign-in cookie expires in 10 min anyway.
        self._set_session_cookie(token, auth.session_days() * 86400)
        self.send_header("Location", nxt)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _do_logout(self):
        conn = db.connect()
        try:
            auth.revoke(conn, self._cookie(auth.COOKIE))
        finally:
            conn.close()
        self.send_response(303)
        self._set_session_cookie("", 0)
        self.send_header("Location", "/login")
        self.end_headers()

    def _json(self, obj, status=200):
        body = json.dumps(obj, default=str).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, url, status=302):
        self.send_response(status)
        self.send_header("Location", url)
        self.end_headers()

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        return json.loads(self.rfile.read(n).decode() or "{}")

    def _static(self, rel: str):
        p = (WEB / rel).resolve()
        if not str(p).startswith(str(WEB)) or not p.is_file():
            p = WEB / "index.html"
        data = p.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", (mimetypes.guess_type(p.name)[0] or "application/octet-stream")
                         + ("; charset=utf-8" if p.suffix in (".html", ".js", ".css") else ""))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # ---- routes --------------------------------------------------------
    def do_GET(self):
        if not self._authorized():
            return
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        path = u.path
        try:
            if path == "/login":
                if not auth.enabled() or self._signed_in():
                    return self._redirect(self._safe_next(q.get("next", "/")), 303)
                return self._login_page(nxt=q.get("next", "/"))
            if path == "/api/session":
                email = None
                if auth.enabled():
                    conn = db.connect()
                    try:
                        email = auth.email_for(conn, self._cookie(auth.COOKIE))
                    finally:
                        conn.close()
                return self._json({"auth": auth.enabled(), "hosted": config.HOSTED, "email": email})
            if path == "/auth/google":
                return self._google_start(q)
            if path == "/auth/google/callback":
                return self._google_callback(q)
            if path.startswith("/api/"):
                return self._api_get(path, q)
            if path in ("/connect/instagram", "/auth/instagram/callback") and config.HOSTED:
                return self._redirect("/#/settings?err=" + urllib.parse.quote(
                    "Connect accounts from the Fanout on the Mac that holds the access tokens, not the hosted dashboard."))
            if path == "/connect/instagram":
                if not (config.IG_APP_ID and config.IG_APP_SECRET):
                    return self._redirect("/#/settings?err=" + urllib.parse.quote("Set IG_APP_ID and IG_APP_SECRET in .env first"))
                state = secrets.token_urlsafe(24)
                _oauth_states[state] = time.time()
                url = (meta_api.unified_authorize_url if config.LOGIN_MODE == "unified" else meta_api.instagram_authorize_url)(state)
                return self._redirect(url)
            if path == "/auth/instagram/callback":
                return self._oauth_callback(q)
            if path == "/privacy":
                return self._static("privacy.html")
            if path == "/data-deletion":
                return self._static("data-deletion.html")
            return self._static(path.lstrip("/") or "index.html")
        except Exception as e:
            traceback.print_exc()
            return self._json({"error": str(e)}, 500)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if not self._same_origin():
            return self._json({"error": "Cross-site request refused."}, 403)
        if path == "/login":
            return self._do_login()
        if not self._authorized():
            return
        if path == "/logout":
            return self._do_logout()
        try:
            return self._api_post(path, self._body())
        except Exception as e:
            traceback.print_exc()
            return self._json({"error": str(e)}, 500)

    def _demo_mode(self, conn, q) -> bool:
        if q.get("demo") in ("1", "0"):
            return q["demo"] == "1"
        return not analytics.has_real_accounts(conn)

    def _api_get(self, path, q):
        conn = db.connect()
        try:
            return self._api_get_with(conn, path, q)
        finally:
            conn.close()   # with Postgres every open connection holds a pooler slot

    def _api_get_with(self, conn, path, q):
        days = max(1, min(180, int(q.get("days", 30))))
        app = q.get("app") or None
        if app not in (None, "all", "none") and not str(app).isdigit():
            return self._json({"error": "app must be all, none or an app id"}, 400)
        if path == "/api/overview":
            return self._json(analytics.overview(conn, days, self._demo_mode(conn, q), app))
        if path == "/api/apps":
            return self._json(analytics.apps(conn, self._demo_mode(conn, q)))
        if path.startswith("/api/channel/"):
            res = analytics.channel(conn, urllib.parse.unquote(path.rsplit("/", 1)[1]), days)
            return self._json(res or {"error": "not found"}, 200 if res else 404)
        if path.startswith("/api/reel/"):
            res = analytics.reel(conn, urllib.parse.unquote(path.rsplit("/", 1)[1]))
            return self._json(res or {"error": "not found"}, 200 if res else 404)
        if path == "/api/reels":
            return self._json(analytics.all_reels(conn, days, self._demo_mode(conn, q), app))
        if path == "/api/settings":
            accts = [dict(r) for r in conn.execute(
                "SELECT id, username, name, api_host, token_expires_at, utm_key, active, is_demo, connected_at, "
                "last_synced_at, last_error, followers_count, app_id FROM accounts ORDER BY is_demo, username")]
            for a in accts:
                a["synced_today"] = sync.synced_today(a["last_synced_at"])
            return self._json({
                "accounts": accts,
                "apps": analytics.apps(conn, False)["apps"],
                "unmapped": [dict(r) for r in conn.execute("SELECT * FROM installs_unmapped ORDER BY installs DESC")],
                "log": [dict(r) for r in conn.execute("SELECT * FROM sync_log ORDER BY id DESC LIMIT 15")],
                "config": {"instagram_login": bool(config.IG_APP_ID and config.IG_APP_SECRET),
                           "posthog": posthog.enabled(),
                           "graph_version": config.GRAPH_VERSION, "redirect_uri": config.IG_REDIRECT_URI,
                           "login_mode": config.LOGIN_MODE,
                           "report_tz": config.REPORT_TZ, "hosted": config.HOSTED},
                "sync_request": sync.last_request(conn),
                "job": {k: _job[k] for k in ("running", "kind", "started", "result")} | {"log": _job["log"][-40:]},
                "next_sync_at": sync.next_sync_at(),
            })
        if path == "/api/sync-request":
            return self._json({"request": sync.last_request(conn)})
        if path == "/api/job":
            return self._json({k: _job[k] for k in ("running", "kind", "started", "result")} | {"log": _job["log"][-40:]})
        return self._json({"error": "unknown endpoint"}, 404)

    def _api_post(self, path, body):
        conn = db.connect()
        try:
            return self._api_post_with(conn, path, body)
        finally:
            conn.close()

    # The only change the hosted dashboard may make: ask the machine with the tokens to sync.
    HOSTED_POSTS = {"/api/sync-request"}

    def _api_post_with(self, conn, path, body):
        if config.HOSTED and path not in self.HOSTED_POSTS:
            return self._json({"error": "This dashboard is view-only. Make changes in Fanout on the Mac that runs the syncs."}, 403)
        if path == "/api/sync-request":
            pending = sync.pending_request(conn)
            if pending:
                return self._json({"ok": True, "request": pending, "note": "A sync is already requested."})
            conn.execute("INSERT INTO sync_requests(requested_at) VALUES (?)", (db.now_text(),))
            conn.commit()
            return self._json({"ok": True, "request": sync.pending_request(conn)})
        if path == "/api/sync":
            ok = _start_job("sync", lambda log: sync.run(full=bool(body.get("full")), log=log))
            return self._json({"started": ok})
        if path == "/api/import/posthog":
            ok = _start_job("posthog", lambda log: posthog.import_posthog(log=log))
            return self._json({"started": ok})
        if path.startswith("/api/accounts/") and path.endswith("/sync"):
            acc = conn.execute("SELECT id, username, is_demo, active, has_token, last_synced_at FROM accounts WHERE id = ?",
                               (urllib.parse.unquote(path.split("/")[3]),)).fetchone()
            if not acc or acc["is_demo"] or not acc["has_token"]:
                return self._json({"error": "This channel can't be synced (demo or not connected)."}, 400)
            if not acc["active"]:
                return self._json({"error": f"@{acc['username']} is paused. Resume it first."}, 409)
            if sync.synced_today(acc["last_synced_at"]):
                return self._json({"error": f"@{acc['username']} already synced today. Channels sync once a day.",
                                   "next_sync_at": sync.next_sync_at()}, 409)
            ok = _start_job("sync", lambda log: sync.run(only=acc["id"], log=log))
            return self._json({"started": ok} if ok else {"error": "Another sync or import is running. Try again in a minute."},
                              200 if ok else 409)
        if path.startswith("/api/accounts/") and path.endswith("/update"):
            acc = urllib.parse.unquote(path.split("/")[3])
            if "utm_key" in body:
                conn.execute("UPDATE accounts SET utm_key = ? WHERE id = ?", ((body["utm_key"] or "").strip() or None, acc))
            if "app_id" in body:
                app_id = body["app_id"]
                app_id = int(app_id) if str(app_id or "").isdigit() else None
                conn.execute("UPDATE accounts SET app_id = ? WHERE id = ?", (app_id, acc))
            if "active" in body:
                conn.execute("UPDATE accounts SET active = ? WHERE id = ?", (1 if body["active"] else 0, acc))
            conn.commit()
            return self._json({"ok": True})
        if path == "/api/apps":
            name = (body.get("name") or "").strip()[:80]
            if not name:
                return self._json({"error": "Give the app a name."}, 400)
            new_id = conn.execute("INSERT INTO apps(name, is_demo, created_at) VALUES (?, 0, ?) RETURNING id",
                                  (name, db.now_text())).fetchone()[0]
            conn.commit()
            return self._json({"ok": True, "id": new_id})
        if path.startswith("/api/apps/") and path.endswith("/update"):
            name = (body.get("name") or "").strip()[:80]
            if not name:
                return self._json({"error": "Give the app a name."}, 400)
            conn.execute("UPDATE apps SET name = ? WHERE id = ?", (name, int(path.split("/")[3])))
            conn.commit()
            return self._json({"ok": True})
        if path.startswith("/api/apps/") and path.endswith("/delete"):
            # channels keep all their data; they just become unassigned
            conn.execute("DELETE FROM apps WHERE id = ?", (int(path.split("/")[3]),))
            conn.commit()
            return self._json({"ok": True})
        if path.startswith("/api/accounts/") and path.endswith("/forget"):
            db.forget_account(conn, urllib.parse.unquote(path.split("/")[3]))
            return self._json({"ok": True})
        if path == "/api/costs":
            n = costs.add(body["account_id"], float(body["amount"]), body["start"], body.get("end") or None,
                          body.get("note") or "")
            return self._json({"ok": True, "days": n})
        if path == "/api/unmapped/assign":
            conn.execute("UPDATE accounts SET utm_key = ? WHERE id = ?", (body["utm_value"], body["account_id"]))
            conn.commit()
            return self._json({"ok": True, "note": "Re-run the PostHog import to pull these installs in."})
        if path == "/api/demo":
            from . import demo
            demo.clear() if body.get("clear") else demo.seed()
            return self._json({"ok": True})
        return self._json({"error": "unknown endpoint"}, 404)

    def _oauth_callback(self, q):
        state = q.get("state", "")
        issued = _oauth_states.pop(state, None)
        if not issued or time.time() - issued > 900:
            return self._redirect("/#/settings?err=" + urllib.parse.quote("Login expired or state mismatch, try again"))
        if "error" in q:
            return self._redirect("/#/settings?err=" + urllib.parse.quote(q.get("error_description", q["error"])))
        if config.LOGIN_MODE == "unified":
            return self._unified_callback(q["code"].split("#")[0])
        tok = meta_api.instagram_exchange_code(q["code"].split("#")[0])
        client = meta_api.Client(tok["access_token"], "instagram")
        me = client.get("me", fields="user_id,username,name,profile_picture_url,followers_count,media_count")
        ig_id = str(me.get("user_id") or tok["user_id"])
        conn = db.connect()
        conn.execute("""
            INSERT INTO accounts(id, username, name, profile_picture_url, followers_count, media_count, api_host,
                                 connected_at)
            VALUES (?,?,?,?,?,?,'instagram',?)
            ON CONFLICT(id) DO UPDATE SET username=excluded.username, name=excluded.name,
              profile_picture_url=excluded.profile_picture_url, followers_count=excluded.followers_count,
              media_count=excluded.media_count, api_host='instagram', active=1, last_error=NULL
        """, (ig_id, me.get("username", ig_id), me.get("name"), me.get("profile_picture_url"), me.get("followers_count"),
              me.get("media_count"), db.now_text()))
        tokens.put(conn, ig_id, tok["access_token"], int(time.time()) + tok["expires_in"])
        conn.commit()
        conn.close()
        return self._redirect("/#/settings?ok=" + urllib.parse.quote(f"Connected @{me.get('username')}"))


    def _unified_callback(self, code: str):
        try:
            tok = meta_api.unified_exchange_code(code)
            accounts = meta_api.Client(tok["access_token"], "facebook").assigned_instagram_accounts()
        except meta_api.GraphError as e:
            return self._redirect("/#/settings?err=" + urllib.parse.quote(f"Meta refused the login: {e}"))
        if not accounts:
            return self._redirect("/#/settings?err=" + urllib.parse.quote(
                "Login worked, but no Instagram account was shared. Log in again and tick the account."))
        expires = int(time.time()) + tok["expires_in"] if tok["expires_in"] else None
        conn = db.connect()
        for me in accounts:
            conn.execute("""
                INSERT INTO accounts(id, username, name, profile_picture_url, followers_count, media_count, api_host,
                                     connected_at)
                VALUES (?,?,?,?,?,?,'facebook',?)
                ON CONFLICT(id) DO UPDATE SET username=excluded.username, name=excluded.name,
                  profile_picture_url=excluded.profile_picture_url, followers_count=excluded.followers_count,
                  media_count=excluded.media_count, api_host='facebook', active=1, last_error=NULL
            """, (str(me["id"]), me.get("username", me["id"]), me.get("name"), me.get("profile_picture_url"),
                  me.get("followers_count"), me.get("media_count"), db.now_text()))
            tokens.put(conn, str(me["id"]), tok["access_token"], expires)
        conn.commit()
        conn.close()
        names = ", ".join("@" + (m.get("username") or str(m["id"])) for m in accounts)
        return self._redirect("/#/settings?ok=" + urllib.parse.quote(f"Connected {names}"))


def serve():
    db.connect().close()   # create the tables up front
    httpd = ThreadingHTTPServer((config.HOST, config.PORT), Handler)
    store = f"Postgres, schema {config.DB_SCHEMA}" if db.POSTGRES else f"SQLite {config.DB_PATH.name}"
    print(f"Fanout on http://{config.HOST}:{config.PORT}  (public URL {config.PUBLIC_URL}; data: {store})")
    httpd.serve_forever()
