"""Vercel entry point: the whole dashboard as one Python function, in hosted (view-only) mode.

vercel.json sends every path here. The function reads DATABASE_URL (a limited Postgres role, see
deploy/supabase-web-role.sql) and never holds Meta tokens, so it cannot sync; it can only ask the
machine that holds them to ("Request sync").
"""
import os
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("FANOUT_HOSTED", "1")

from fanout.server import Handler  # noqa: E402


class handler(Handler):  # Vercel looks for a class named `handler`
    def parse_request(self):
        ok = super().parse_request()
        # vercel.json rewrites /<path> to /api/index?__path=<path>. If the runtime hands us the rewritten
        # URL rather than the original, put the original back so routing sees the real path.
        u = urllib.parse.urlsplit(self.path)
        if ok and u.path in ("/api/index", "/api/index.py"):
            q = urllib.parse.parse_qsl(u.query, keep_blank_values=True)
            orig = next((v for k, v in q if k == "__path"), "")
            rest = urllib.parse.urlencode([(k, v) for k, v in q if k != "__path"])
            self.path = "/" + orig.lstrip("/") + (f"?{rest}" if rest else "")
        return ok
