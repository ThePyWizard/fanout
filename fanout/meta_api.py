"""Thin client for Meta's official Instagram Graph API. Standard library only.

Two hosts, same shapes:
  * graph.instagram.com  - Instagram API with Instagram Login (no Facebook Page needed)
  * graph.facebook.com   - Instagram API with Unified Login or Facebook Login (system-user tokens)
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config

HOSTS = {
    "instagram": "https://graph.instagram.com",
    "facebook": "https://graph.facebook.com",
}
USER_AGENT = "Fanout/1.0 (internal analytics)"


class GraphError(Exception):
    def __init__(self, message: str, code: int | None = None, subcode: int | None = None, status: int | None = None):
        super().__init__(message)
        self.code = code
        self.subcode = subcode
        self.status = status

    @property
    def is_rate_limit(self) -> bool:
        return self.code in (4, 17, 32, 613) or self.status == 429

    @property
    def is_auth(self) -> bool:
        return self.code == 190


def _request(url: str, *, method: str = "GET", data: dict | None = None, retries: int = 3) -> dict:
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=body, method=method, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(e.read().decode() or "{}")
            except ValueError:
                payload = {}
            err = payload.get("error") or {}
            ge = GraphError(
                err.get("message") or err.get("error_message") or payload.get("error_message") or f"HTTP {e.code}",
                err.get("code"), err.get("error_subcode"), e.code,
            )
            if (ge.is_rate_limit or e.code >= 500) and attempt < retries:
                time.sleep(min(60, 5 * 2 ** attempt))
                continue
            raise ge from None
        except urllib.error.URLError as e:
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
                continue
            raise GraphError(f"network error: {e.reason}") from None
    raise GraphError("unreachable")


def _redact(url: str) -> str:
    return url.split("access_token=")[0] + "access_token=…" if "access_token=" in url else url


class Client:
    def __init__(self, token: str, host: str = "instagram"):
        self.token = token
        self.host = host
        self.base = f"{HOSTS[host]}/{config.GRAPH_VERSION}"
        self.calls = 0

    def _proof(self) -> str | None:
        if self.host == "facebook" and config.APPSECRET_PROOF and config.IG_APP_SECRET:
            return appsecret_proof(self.token)
        return None

    def get(self, path: str, **params) -> dict:
        params = {k: v for k, v in params.items() if v is not None}
        params["access_token"] = self.token
        proof = self._proof()
        if proof:
            params["appsecret_proof"] = proof
        url = f"{self.base}/{path.lstrip('/')}?{urllib.parse.urlencode(params)}"
        self.calls += 1
        return _request(url)

    def get_url(self, url: str) -> dict:
        """Follow a paging.next URL (it already carries the token; add the proof if Meta left it out)."""
        proof = self._proof()
        if proof and "appsecret_proof=" not in url:
            url += ("&" if "?" in url else "?") + "appsecret_proof=" + proof
        self.calls += 1
        return _request(url)

    # ---- objects -------------------------------------------------------
    def profile(self, ig_id: str) -> dict:
        return self.get(ig_id, fields="id,username,name,profile_picture_url,followers_count,media_count")

    def iter_media(self, ig_id: str, stop_before_iso: str | None = None):
        """Yield media newest-first; stop once older than stop_before_iso."""
        fields = "id,caption,media_type,media_product_type,permalink,thumbnail_url,timestamp"
        page = self.get(f"{ig_id}/media", fields=fields, limit=50)
        while True:
            for m in page.get("data", []):
                if stop_before_iso and m.get("timestamp", "") < stop_before_iso:
                    return
                yield m
            nxt = (page.get("paging") or {}).get("next")
            if not nxt:
                return
            page = self.get_url(nxt)

    # ---- insights ------------------------------------------------------
    def media_insights(self, media_id: str, metrics: list[str]) -> dict[str, int]:
        res = self.get(f"{media_id}/insights", metric=",".join(metrics))
        out: dict[str, int] = {}
        for item in res.get("data", []):
            vals = item.get("values") or []
            if vals:
                out[item["name"]] = vals[0].get("value")
            elif "total_value" in item:
                out[item["name"]] = item["total_value"].get("value")
        return out

    def user_insights_total(self, ig_id: str, metrics: list[str], since: int, until: int,
                            breakdown: str | None = None) -> dict:
        """period=day, metric_type=total_value over [since, until). Returns {metric: value or {breakdown: value}}."""
        res = self.get(f"{ig_id}/insights", metric=",".join(metrics), period="day", metric_type="total_value",
                       since=since, until=until, breakdown=breakdown)
        out: dict = {}
        for item in res.get("data", []):
            tv = item.get("total_value") or {}
            if breakdown:
                groups: dict[str, int] = {}
                for b in tv.get("breakdowns", []) or []:
                    for r in b.get("results", []) or []:
                        key = "|".join(r.get("dimension_values") or [])
                        groups[key] = r.get("value", 0)
                out[item["name"]] = groups
            else:
                out[item["name"]] = tv.get("value")
        return out

    def user_insights_series(self, ig_id: str, metric: str, since: int, until: int) -> list[tuple[str, int]]:
        """metric_type=time_series (only follower_count, reach, viewers support it). Returns [(end_time, value)]."""
        res = self.get(f"{ig_id}/insights", metric=metric, period="day", since=since, until=until)
        out = []
        for item in res.get("data", []):
            for v in item.get("values", []) or []:
                out.append((v.get("end_time", ""), v.get("value", 0)))
        return out

    # ---- Unified Login discovery ---------------------------------------
    def assigned_instagram_accounts(self) -> list[dict]:
        """Instagram accounts the client shared with this app during Unified Login, with their profiles."""
        page = self.get("me/assigned_instagram_accounts", limit=100)
        ids = []
        while True:
            for item in page.get("data", []):
                i = item.get("id") or item.get("instagram_account_id") or item.get("ig_id")
                if i:
                    ids.append(str(i))
            nxt = (page.get("paging") or {}).get("next")
            if not nxt:
                break
            page = self.get_url(nxt)
        return [self.profile(i) for i in dict.fromkeys(ids)]

    # ---- Facebook Login discovery -------------------------------------
    def pages_with_instagram(self) -> list[dict]:
        fields = "name,instagram_business_account{id,username,name,profile_picture_url,followers_count,media_count}"
        page = self.get("me/accounts", fields=fields, limit=100)
        found = []
        while True:
            for p in page.get("data", []):
                if p.get("instagram_business_account"):
                    found.append(p["instagram_business_account"])
            nxt = (page.get("paging") or {}).get("next")
            if not nxt:
                return found
            page = self.get_url(nxt)


def appsecret_proof(token: str) -> str:
    """HMAC-SHA256 of the access token keyed with the app secret, as Meta's "Require app secret" expects."""
    return hmac.new(config.IG_APP_SECRET.encode(), token.encode(), hashlib.sha256).hexdigest()


# ---- Unified Login (Facebook Login for Business with a configuration) ---
def unified_authorize_url(state: str) -> str:
    q = urllib.parse.urlencode({
        "client_id": config.IG_APP_ID,
        "redirect_uri": config.IG_REDIRECT_URI,
        "config_id": config.META_LOGIN_CONFIG_ID,
        "response_type": "code",
        "override_default_response_type": "true",
        "state": state,
    })
    return f"https://www.facebook.com/{config.GRAPH_VERSION}/dialog/oauth?{q}"


def unified_exchange_code(code: str) -> dict:
    """code -> Business Integration System User access token. Returns {access_token, expires_in or None}."""
    q = urllib.parse.urlencode({
        "client_id": config.IG_APP_ID,
        "client_secret": config.IG_APP_SECRET,
        "redirect_uri": config.IG_REDIRECT_URI,
        "code": code,
    })
    res = _request(f"{HOSTS['facebook']}/{config.GRAPH_VERSION}/oauth/access_token?{q}")
    exp = res.get("expires_in")
    return {"access_token": res["access_token"], "expires_in": int(exp) if exp else None}


# ---- Business Login for Instagram (OAuth) ------------------------------
def instagram_authorize_url(state: str) -> str:
    q = urllib.parse.urlencode({
        "client_id": config.IG_APP_ID,
        "redirect_uri": config.IG_REDIRECT_URI,
        "response_type": "code",
        "scope": config.IG_SCOPES,
        "state": state,
    })
    return f"https://www.instagram.com/oauth/authorize?{q}"


def instagram_exchange_code(code: str) -> dict:
    """code -> short-lived token -> long-lived (60 day) token. Returns {access_token, user_id, expires_in}."""
    short = _request("https://api.instagram.com/oauth/access_token", method="POST", data={
        "client_id": config.IG_APP_ID,
        "client_secret": config.IG_APP_SECRET,
        "grant_type": "authorization_code",
        "redirect_uri": config.IG_REDIRECT_URI,
        "code": code,
    })
    if "data" in short and isinstance(short["data"], list):  # some responses wrap the payload
        short = short["data"][0]
    q = urllib.parse.urlencode({
        "grant_type": "ig_exchange_token",
        "client_secret": config.IG_APP_SECRET,
        "access_token": short["access_token"],
    })
    long_ = _request(f"https://graph.instagram.com/access_token?{q}")
    return {"access_token": long_["access_token"], "user_id": str(short.get("user_id", "")),
            "expires_in": int(long_.get("expires_in", 60 * 86400))}


def instagram_refresh(token: str) -> dict:
    """Extend a long-lived Instagram Login token by another 60 days (token must be >= 24h old)."""
    q = urllib.parse.urlencode({"grant_type": "ig_refresh_token", "access_token": token})
    res = _request(f"https://graph.instagram.com/refresh_access_token?{q}")
    return {"access_token": res["access_token"], "expires_in": int(res.get("expires_in", 60 * 86400))}
