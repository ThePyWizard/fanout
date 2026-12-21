"""Pull bio-link visits, store clicks and attributed installs per channel from PostHog.

Each PostHog project listed in POSTHOG_PROJECTS has a saved query exposed as an endpoint
(POSTHOG_ENDPOINT, by default `instagram_bio_link_daily`) that returns one row per day (Pacific)
and per utm_campaign:

    date | utm_campaign | bio_visits | store_clicks | installs

Fanout calls `POST {POSTHOG_HOST}/api/projects/{id}/endpoints/{name}/run` with a personal API key
(scope: endpoint:read, read-only) and stores the rows with attribution.ingest(). Only that one
endpoint is called; no events or person data leave PostHog.
"""
from __future__ import annotations

import datetime as dt
import json
import urllib.error
import urllib.parse
import urllib.request

from . import attribution, config, db

PAGE = 10000


def enabled() -> bool:
    return bool(config.POSTHOG_API_KEY and config.POSTHOG_PROJECTS)


def projects() -> list[tuple[str, str | None]]:
    """POSTHOG_PROJECTS like "12345:2,67890" -> [("12345", "2"), ("67890", None)]."""
    out = []
    for part in config.POSTHOG_PROJECTS.split(","):
        pid, _, version = part.strip().partition(":")
        if pid:
            out.append((pid, version or None))
    return out


def _post(url: str, body: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": f"Bearer {config.POSTHOG_API_KEY}",
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"PostHog returned HTTP {e.code}: {e.read()[:300].decode(errors='replace')}") from None


def fetch_rows(project_id: str, version: str | None = None) -> list[dict]:
    path = f"/api/projects/{urllib.parse.quote(project_id)}/endpoints/{urllib.parse.quote(config.POSTHOG_ENDPOINT)}/run"
    url = config.POSTHOG_HOST + path + (f"?version={urllib.parse.quote(version)}" if version else "")
    rows, offset = [], 0
    while True:
        data = _post(url, {"refresh": "cache", "limit": PAGE, "offset": offset})
        cols = data.get("columns") or []
        batch = [dict(zip(cols, r)) for r in data.get("results") or []]
        rows += batch
        if not data.get("hasMore") or not batch:
            return rows
        offset += len(batch)


def import_posthog(log=print) -> dict:
    if not enabled():
        raise RuntimeError("Set POSTHOG_API_KEY and POSTHOG_PROJECTS in .env")
    conn = db.connect()
    started = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    rows, errors = [], []
    for pid, version in projects():
        try:
            got = fetch_rows(pid, version)
            log(f"PostHog project {pid}: {len(got)} rows")
            rows += got
        except Exception as e:  # one project failing shouldn't stop the others
            errors.append(f"project {pid}: {e}")
            log(f"PostHog project {pid}: ERROR {e}")
    res = attribution.ingest(rows) if rows else {"rows": 0, "channel_days": 0, "unmapped_values": 0, "skipped": 0}
    res["errors"] = len(errors)
    status = "ok" if not errors else ("partial" if rows else "failed")
    detail = json.dumps(res) + ("; " + "; ".join(errors) if errors else "")
    conn.execute("INSERT INTO sync_log(started_at, finished_at, kind, status, detail) VALUES (?,?,?,?,?)",
                 (started, dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "posthog", status, detail[:1000]))
    conn.commit()
    conn.close()
    return res
