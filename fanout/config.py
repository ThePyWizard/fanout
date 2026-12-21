"""Settings, read from the environment and an optional .env file in the project root."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for raw in env.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


_load_dotenv()


def get(key: str, default: str = "") -> str:
    """A setting, or `default` when it's missing or left empty (as in a copied .env.example)."""
    return os.environ.get(key, "").strip() or default


# Storage / server
DB_PATH = Path(get("FANOUT_DB_PATH", str(ROOT / "data" / "fanout.db")))
# Postgres (e.g. Supabase): set DATABASE_URL to use it instead of the SQLite file above.
DATABASE_URL = get("DATABASE_URL")
DB_SCHEMA = get("FANOUT_DB_SCHEMA", "fanout")       # tables go here, not in Supabase's API-exposed "public"
# Where Meta access tokens are kept when DATABASE_URL is set: a local file that never leaves this machine.
TOKENS_PATH = Path(get("FANOUT_TOKENS_PATH", str(ROOT / "data" / "tokens.db")))
HOST = get("FANOUT_HOST", "127.0.0.1")
PORT = int(get("FANOUT_PORT", "8787"))
PUBLIC_URL = get("FANOUT_PUBLIC_URL", f"http://localhost:{PORT}").rstrip("/")
# Hosted, read-only dashboard (e.g. on Vercel): shows the data in DATABASE_URL, never holds Meta tokens or
# calls Meta, and never changes the schema. Syncs run on the machine with the tokens; this side can only
# ask for one ("Request sync"). On by default on Vercel.
HOSTED = get("FANOUT_HOSTED") == "1" or os.environ.get("VERCEL") == "1"
DASHBOARD_PASSWORD = get("FANOUT_DASHBOARD_PASSWORD")  # sign-in page + session cookie when set (see auth.py)
# Sign in with Google instead of a shared password (see google_auth.py). When the client ID and secret are
# set, Google replaces the password. Only Workspace accounts on ALLOWED_DOMAINS, plus ALLOWED_EMAILS, get in.
GOOGLE_CLIENT_ID = get("FANOUT_GOOGLE_CLIENT_ID")
GOOGLE_CLIENT_SECRET = get("FANOUT_GOOGLE_CLIENT_SECRET")
ALLOWED_DOMAINS = [d.strip().lower().lstrip("@") for d in get("FANOUT_ALLOWED_DOMAINS").split(",") if d.strip()]
ALLOWED_EMAILS = [e.strip().lower() for e in get("FANOUT_ALLOWED_EMAILS").split(",") if e.strip()]

# Meta / Instagram
GRAPH_VERSION = get("META_GRAPH_VERSION", "v27.0")
# App ID and secret. With Unified Login (every app created since late 2026) these are the Meta app's
# ID and secret from App settings > Basic. With the older Instagram Login they are the Instagram app's.
IG_APP_ID = get("META_APP_ID") or get("IG_APP_ID")
IG_APP_SECRET = get("META_APP_SECRET") or get("IG_APP_SECRET")
IG_REDIRECT_URI = get("IG_REDIRECT_URI", f"{PUBLIC_URL}/auth/instagram/callback")
IG_SCOPES = "instagram_business_basic,instagram_business_manage_insights"
# Unified Login: the ID of the Facebook Login for Business configuration (Instagram > API setup with
# Unified login). When set, "Connect" uses Unified Login; when empty, the older Instagram Login.
META_LOGIN_CONFIG_ID = get("META_LOGIN_CONFIG_ID")
LOGIN_MODE = "unified" if META_LOGIN_CONFIG_ID else "instagram"
# Sign graph.facebook.com calls with appsecret_proof (needed when "Require app secret" is on, Meta's default).
APPSECRET_PROOF = get("FANOUT_APPSECRET_PROOF", "1") not in ("0", "false", "no")

# Reporting day boundaries for Instagram account insights. Meta reports "day"
# periods on Pacific time, so keep this unless you have a reason not to.
REPORT_TZ = get("FANOUT_REPORT_TZ", "America/Los_Angeles")

# Reel snapshot policy (media insights are lifetime totals; daily numbers come from
# day-over-day snapshot deltas).
REEL_DAILY_DAYS = int(get("FANOUT_REEL_DAILY_DAYS", "45"))    # snapshot every day while younger than this
REEL_WEEKLY_DAYS = int(get("FANOUT_REEL_WEEKLY_DAYS", "180"))  # then weekly until this age, then stop
ACCOUNT_BACKFILL_DAYS = int(get("FANOUT_ACCOUNT_BACKFILL_DAYS", "88"))  # Meta keeps user metrics ~90 days

# PostHog (bio-link visits, store clicks and installs by utm_campaign; see posthog.py)
POSTHOG_HOST = get("POSTHOG_HOST", "https://us.posthog.com").rstrip("/")  # EU cloud: https://eu.posthog.com
POSTHOG_API_KEY = get("POSTHOG_API_KEY")          # personal API key, scope endpoint:read only
POSTHOG_PROJECTS = get("POSTHOG_PROJECTS")        # project IDs, comma-separated; pin a version with id:version
POSTHOG_ENDPOINT = get("POSTHOG_ENDPOINT", "instagram_bio_link_daily")

# Daily email (see digest.py). Any SMTP server: Google Workspace / Gmail with an app password
# (smtp.gmail.com:587), or a sending service such as Resend, Postmark, SES or Brevo.
SMTP_HOST = get("FANOUT_SMTP_HOST")
SMTP_PORT = int(get("FANOUT_SMTP_PORT", "587"))   # 465 = implicit TLS, otherwise STARTTLS
SMTP_USER = get("FANOUT_SMTP_USER")
SMTP_PASSWORD = get("FANOUT_SMTP_PASSWORD")
MAIL_FROM = get("FANOUT_MAIL_FROM")
MAIL_FROM_NAME = get("FANOUT_MAIL_FROM_NAME", "Fanout")   # sender name shown in the inbox
DIGEST_TO = get("FANOUT_DIGEST_TO")               # comma-separated recipients
