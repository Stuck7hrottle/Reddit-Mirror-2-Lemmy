#!/usr/bin/env python3
"""
reddit_auth.py — one Reddit API login for the bridge's direct API calls.

Logs in as the bridge's Reddit account (REDDIT_USERNAME / REDDIT_PASSWORD)
when they're set, otherwise as the app alone (REDDIT_CLIENT_ID /
REDDIT_CLIENT_SECRET only).

Logging in as the account matters: Reddit returns empty listings, with no
error, to app-only logins for subreddits it age-gates, even ones that aren't
marked NSFW. An app-only login has no user who could be age-verified.

The token is cached until shortly before it expires and shared between
threads.
"""

from __future__ import annotations

import os
import threading
import time

import requests

TOKEN_URL = "https://www.reddit.com/api/v1/access_token"

_lock = threading.Lock()
_cache = {"token": None, "expires": 0.0}
_last_warning = {"text": None}


def _log(msg: str) -> None:
    try:
        from utils import log
        log(msg)
    except Exception:
        print(msg, flush=True)


def _warn_once(msg: str) -> None:
    """Log a login problem once, not on every call."""
    if _last_warning["text"] != msg:
        _last_warning["text"] = msg
        _log(msg)


def _user_agent() -> str:
    return os.getenv("REDDIT_USER_AGENT", "reddit-lemmy-bridge")


def _request_token(data: dict) -> tuple[str | None, float, str]:
    """Returns (token, expires_at, problem)."""
    try:
        r = requests.post(
            TOKEN_URL,
            auth=requests.auth.HTTPBasicAuth(os.getenv("REDDIT_CLIENT_ID"), os.getenv("REDDIT_CLIENT_SECRET")),
            data=data,
            headers={"User-Agent": _user_agent()},
            timeout=15,
        )
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    except (requests.RequestException, ValueError) as e:
        return None, 0.0, f"{e.__class__.__name__}"
    token = body.get("access_token")
    if not token:
        return None, 0.0, f"HTTP {r.status_code} {body.get('error', '')}".strip()
    expires = time.time() + max(300, int(body.get("expires_in", 3600)) - 120)
    return token, expires, ""


def get_token(force: bool = False) -> str | None:
    """A bearer token for oauth.reddit.com, or None if Reddit login isn't possible."""
    with _lock:
        if not force and _cache["token"] and time.time() < _cache["expires"]:
            return _cache["token"]
        if not (os.getenv("REDDIT_CLIENT_ID") and os.getenv("REDDIT_CLIENT_SECRET")):
            _warn_once("⚠️ REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET not set — can't log in to Reddit's API")
            return None

        user, password = os.getenv("REDDIT_USERNAME"), os.getenv("REDDIT_PASSWORD")
        token, expires, problem = None, 0.0, ""
        if user and password:
            token, expires, problem = _request_token(
                {"grant_type": "password", "username": user, "password": password}
            )
            if not token:
                _warn_once(
                    f"⚠️ Reddit login as u/{user} failed ({problem}); using an app-only login, which "
                    "sees nothing in age-gated subreddits. Check REDDIT_USERNAME / REDDIT_PASSWORD "
                    "(and that the account has no two-factor authentication)."
                )
        if not token:
            token, expires, problem = _request_token({"grant_type": "client_credentials"})
            if not token:
                _warn_once(f"⚠️ Reddit login failed ({problem})")
                _cache.update(token=None, expires=0.0)
                return None
        _cache.update(token=token, expires=expires)
        return token


def auth_headers(force: bool = False) -> dict:
    """Request headers for oauth.reddit.com: User-Agent, plus Authorization when logged in."""
    headers = {"User-Agent": _user_agent()}
    token = get_token(force=force)
    if token:
        headers["Authorization"] = f"bearer {token}"
    return headers
