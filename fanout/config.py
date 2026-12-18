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
    return os.environ.get(key, default).strip()


# Storage / server
DB_PATH = Path(get("FANOUT_DB_PATH", str(ROOT / "data" / "fanout.db")))
HOST = get("FANOUT_HOST", "127.0.0.1")
PORT = int(get("FANOUT_PORT", "8787"))
PUBLIC_URL = get("FANOUT_PUBLIC_URL", f"http://localhost:{PORT}").rstrip("/")
DASHBOARD_PASSWORD = get("FANOUT_DASHBOARD_PASSWORD")  # HTTP basic auth when set (user: any)

# Meta / Instagram
GRAPH_VERSION = get("META_GRAPH_VERSION", "v27.0")
IG_APP_ID = get("IG_APP_ID")          # Instagram app ID (Instagram > API setup with Instagram login)
IG_APP_SECRET = get("IG_APP_SECRET")  # Instagram app secret
IG_REDIRECT_URI = get("IG_REDIRECT_URI", f"{PUBLIC_URL}/auth/instagram/callback")
IG_SCOPES = "instagram_business_basic,instagram_business_manage_insights"

# Reporting day boundaries for Instagram account insights. Meta reports "day"
# periods on Pacific time, so keep this unless you have a reason not to.
REPORT_TZ = get("FANOUT_REPORT_TZ", "America/Los_Angeles")

# Reel snapshot policy (media insights are lifetime totals; daily numbers come from
# day-over-day snapshot deltas).
REEL_DAILY_DAYS = int(get("FANOUT_REEL_DAILY_DAYS", "45"))    # snapshot every day while younger than this
REEL_WEEKLY_DAYS = int(get("FANOUT_REEL_WEEKLY_DAYS", "180"))  # then weekly until this age, then stop
ACCOUNT_BACKFILL_DAYS = int(get("FANOUT_ACCOUNT_BACKFILL_DAYS", "88"))  # Meta keeps user metrics ~90 days

# Metabase (installs by UTM)
METABASE_URL = get("METABASE_URL").rstrip("/")
METABASE_API_KEY = get("METABASE_API_KEY")
METABASE_CARD_ID = get("METABASE_CARD_ID")
METABASE_DATE_COL = get("METABASE_DATE_COL", "date")
METABASE_KEY_COL = get("METABASE_KEY_COL", "utm_source")
METABASE_INSTALLS_COL = get("METABASE_INSTALLS_COL", "installs")
METABASE_CLICKS_COL = get("METABASE_CLICKS_COL")      # optional
METABASE_REVENUE_COL = get("METABASE_REVENUE_COL")    # optional
METABASE_LOOKBACK_DAYS = int(get("METABASE_LOOKBACK_DAYS", "120"))
