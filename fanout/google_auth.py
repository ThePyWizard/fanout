"""Sign in with Google (OpenID Connect), limited to your company's Google Workspace domain.

Turned on by FANOUT_GOOGLE_CLIENT_ID and FANOUT_GOOGLE_CLIENT_SECRET. Who may sign in:
- FANOUT_ALLOWED_DOMAINS: Google Workspace domains, e.g. "example.com". The account must belong to that
  Workspace (Google's `hd` claim), not just have a matching address, so a personal Gmail account can't pass.
- FANOUT_ALLOWED_EMAILS: optional extra individual addresses (e.g. a contractor).
With neither set, nobody can sign in (fails closed).

The authorization-code flow uses PKCE, a state value and a nonce. The ID token comes straight from Google's
token endpoint over verified TLS, authenticated with the client secret, so (OpenID Connect Core 3.1.3.7) TLS
stands in for checking its signature; its issuer, audience, expiry and nonce are still checked.
"""
from __future__ import annotations

import base64
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config

AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
ISSUERS = {"https://accounts.google.com", "accounts.google.com"}


class GoogleSignInError(Exception):
    """Shown to the person signing in; never includes tokens."""


def enabled() -> bool:
    return bool(config.GOOGLE_CLIENT_ID and config.GOOGLE_CLIENT_SECRET)


def redirect_uri() -> str:
    return f"{config.PUBLIC_URL}/auth/google/callback"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def authorize_url(state: str, nonce: str, verifier: str) -> str:
    params = {
        "client_id": config.GOOGLE_CLIENT_ID,
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": "openid email",
        "state": state,
        "nonce": nonce,
        "code_challenge": _b64url(hashlib.sha256(verifier.encode()).digest()),
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    if len(config.ALLOWED_DOMAINS) == 1:
        params["hd"] = config.ALLOWED_DOMAINS[0]   # only a hint for Google's account picker; enforced below
    return AUTHORIZE + "?" + urllib.parse.urlencode(params)


def exchange(code: str, verifier: str, nonce: str) -> dict:
    """Trade the code for an ID token and return its checked claims."""
    body = urllib.parse.urlencode({
        "code": code, "client_id": config.GOOGLE_CLIENT_ID, "client_secret": config.GOOGLE_CLIENT_SECRET,
        "redirect_uri": redirect_uri(), "grant_type": "authorization_code", "code_verifier": verifier,
    }).encode()
    req = urllib.request.Request(TOKEN, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            tok = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            detail = json.load(e).get("error_description") or ""
        except Exception:  # noqa: BLE001
            detail = ""
        raise GoogleSignInError(f"Google refused the sign-in{': ' + detail if detail else ''}. Try again.") from None
    except (urllib.error.URLError, TimeoutError):
        raise GoogleSignInError("Couldn't reach Google. Try again in a minute.") from None
    try:
        claims = json.loads(_b64url_decode(tok["id_token"].split(".")[1]))
    except (KeyError, IndexError, ValueError):
        raise GoogleSignInError("Google's answer was incomplete. Try again.") from None
    check_claims(claims, nonce)
    return claims


def check_claims(claims: dict, nonce: str) -> None:
    if claims.get("iss") not in ISSUERS or claims.get("aud") != config.GOOGLE_CLIENT_ID:
        raise GoogleSignInError("That sign-in wasn't meant for this dashboard. Try again.")
    if int(claims.get("exp", 0)) < time.time():
        raise GoogleSignInError("The sign-in expired. Try again.")
    if not nonce or claims.get("nonce") != nonce:
        raise GoogleSignInError("The sign-in didn't match this browser. Try again.")


def allowed_email(claims: dict) -> str:
    """The signed-in address if it may use the dashboard; otherwise GoogleSignInError."""
    email = str(claims.get("email") or "").strip().lower()
    if not email or claims.get("email_verified") not in (True, "true"):
        raise GoogleSignInError("Your Google account has no verified email address.")
    if email in config.ALLOWED_EMAILS:
        return email
    domain = email.rsplit("@", 1)[-1]
    # hd is set only for Google Workspace accounts, so a personal account can't pass with a matching address
    if domain in config.ALLOWED_DOMAINS and str(claims.get("hd") or "").lower() == domain:
        return email
    raise GoogleSignInError("That Google account can't open this dashboard. Sign in with your work account.")
