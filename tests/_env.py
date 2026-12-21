"""Test environment. Import before any fanout module: settings are read once, at import time.

Tests never touch your real database: they use a temporary SQLite file, or, when
FANOUT_TEST_DATABASE_URL is set, a throwaway schema in that Postgres database that is dropped afterwards.
"""
import atexit
import os
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_tmp = tempfile.mkdtemp()
os.environ["FANOUT_DB_PATH"] = os.path.join(_tmp, "t.db")
os.environ["FANOUT_TOKENS_PATH"] = os.path.join(_tmp, "tokens.db")
os.environ["FANOUT_ACCOUNT_BACKFILL_DAYS"] = "5"
# set before config reads .env, so a DATABASE_URL in .env is ignored here
os.environ["DATABASE_URL"] = os.environ.get("FANOUT_TEST_DATABASE_URL", "")
# and never reach real services: no PostHog key, no mail server (tests that need them fake them)
for _k in ("POSTHOG_API_KEY", "POSTHOG_PROJECTS", "FANOUT_SMTP_HOST", "FANOUT_SMTP_USER", "FANOUT_SMTP_PASSWORD",
           "FANOUT_MAIL_FROM", "FANOUT_DIGEST_TO", "FANOUT_GOOGLE_CLIENT_ID", "FANOUT_GOOGLE_CLIENT_SECRET",
           "FANOUT_ALLOWED_DOMAINS", "FANOUT_ALLOWED_EMAILS", "FANOUT_DASHBOARD_PASSWORD"):
    os.environ[_k] = ""
if os.environ["DATABASE_URL"]:
    schema = "fanout_test_" + uuid.uuid4().hex[:8]
    os.environ["FANOUT_DB_SCHEMA"] = schema

    def _drop():
        import psycopg
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
            c.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
    atexit.register(_drop)
