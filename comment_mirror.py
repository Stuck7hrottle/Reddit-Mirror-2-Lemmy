#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Comment mirroring with SQLite cache + JSON migration.
- Reads legacy comment_map.json and migrates into SQLite on startup (keeps JSON as backup).
- Uses SQLite for duplicate detection and parent mapping going forward.
"""

import os
import json
import time
import argparse
from pathlib import Path
from typing import Dict, Any, Optional

import requests
import praw
from praw.models import Comment
from dotenv import load_dotenv

from db_cache import DB

# --------------------------
# Config / .env
# --------------------------
load_dotenv()

REDDIT_CLIENT_ID = os.getenv("REDDIT_CLIENT_ID")
REDDIT_CLIENT_SECRET = os.getenv("REDDIT_CLIENT_SECRET")
REDDIT_USERNAME = os.getenv("REDDIT_USERNAME")
REDDIT_PASSWORD = os.getenv("REDDIT_PASSWORD")
REDDIT_USER_AGENT = os.getenv("REDDIT_USER_AGENT", "reddit-lemmy-bridge/1.0")

LEMMY_URL = os.getenv("LEMMY_URL", "https://example.com")
# Comment account: LEMMY_USER_COMMENTS (examples/.env) or LEMMY_COMMENT_USER (older name),
# else the post account. The same order is used everywhere comments are posted.
LEMMY_USER = os.getenv("LEMMY_USER_COMMENTS") or os.getenv("LEMMY_COMMENT_USER") or os.getenv("LEMMY_USER")
LEMMY_PASS = os.getenv("LEMMY_PASS_COMMENTS") or os.getenv("LEMMY_COMMENT_PASS") or os.getenv("LEMMY_PASS")

DATA_DIR = Path(os.getenv("DATA_DIR", "/app/data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

POST_MAP_FILE = DATA_DIR / "post_map.json"          # legacy (read-only in this branch)
COMMENT_MAP_FILE = DATA_DIR / "comment_map.json"    # legacy (read-only in this branch)

COMMENT_SLEEP = float(os.getenv("COMMENT_SLEEP", "0.3"))
COMMENT_LIMIT_TOTAL = int(os.getenv("COMMENT_LIMIT_TOTAL", "500"))

TOKEN_FILE = Path(os.getenv("TOKEN_FILE_COMMENTS", str(DATA_DIR / "token.json")))

# --------------------------
# CLI / REFRESH flag
# --------------------------
parser = argparse.ArgumentParser(description="Mirror Reddit comments to Lemmy.")
parser.add_argument(
    "--refresh",
    action="store_true",
    help="Resync all mapped posts and fill missing comments (also enabled by REFRESH=true env var).",
)
args, _unknown = parser.parse_known_args()
REFRESH = args.refresh or os.getenv("REFRESH", "false").lower() == "true"

print(f"{'🔁' if REFRESH else '▶️'} comment_mirror.py starting (refresh={REFRESH})")

# --------------------------
# Helpers
# --------------------------

# Determine whether this Lemmy instance supports 'Old' or 'Oldest' sort key
LEM_MY_SORT_KEY = None

def detect_lemmy_sort_key(jwt: str) -> str:
    """
    Detects whether the connected Lemmy instance expects 'Old' or 'Oldest' for comment sort.
    Caches the result globally to avoid repeated 400 errors.
    """
    global LEM_MY_SORT_KEY

    if LEM_MY_SORT_KEY:
        return LEM_MY_SORT_KEY

    test_url = f"{LEMMY_URL}/api/v3/comment/list"
    params = {"limit": 1, "page": 1, "sort": "Old", "auth": jwt}

    try:
        resp = requests.get(test_url, params=params, timeout=10)
        if resp.status_code == 400 and "unknown variant" in resp.text:
            print("↩️ Lemmy API does not support 'Old'; falling back to 'Oldest'")
            LEM_MY_SORT_KEY = "Oldest"
        else:
            LEM_MY_SORT_KEY = "Old"
    except Exception as e:
        print(f"⚠️ Lemmy sort key detection failed, defaulting to 'Old': {e}")
        LEM_MY_SORT_KEY = "Old"

    return LEM_MY_SORT_KEY

def load_json(path: Path, default):
    if path.exists():
        try:
            with path.open("r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"⚠️ Failed to read {path}: {e}. Using default.")
    return default

def save_json(path: Path, obj) -> None:
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    tmp.replace(path)

def sanitise_markdown(text: str) -> str:
    if text is None:
        return ""
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()

def author_label(comment: Comment) -> str:
    if getattr(comment, "author", None) is None:
        return "**u/[deleted]:**"
    name = getattr(comment.author, "name", None)
    return f"**u/{name}:**" if name else "**u/[deleted]:**"

def reddit_comment_signature(comment: Comment) -> str:
    a = "[deleted]" if comment.author is None else getattr(comment.author, "name", "[deleted]")
    body = getattr(comment, "body", "") or ""
    return f"{a}|{body[:120]}".strip()

# --------------------------
# Lemmy API
# --------------------------
def _cached_jwt() -> str | None:
    """The saved login, only if it was saved for LEMMY_USER (older files don't say whose it is)."""
    if not TOKEN_FILE.exists():
        return None
    data = load_json(TOKEN_FILE, {})
    if str(data.get("user") or "").lower() != str(LEMMY_USER or "").lower():
        return None
    return data.get("jwt")


def lemmy_login(force: bool = False) -> str:
    if not force:
        jwt = _cached_jwt()
        if jwt:
            return jwt

    payload = {"username_or_email": LEMMY_USER, "password": LEMMY_PASS}
    url = f"{LEMMY_URL}/api/v3/user/login"

        # 🧩 Prevent redundant logins if another process logged in recently
    if not force and not acquire_token_lock(timeout=90):
        jwt = _cached_jwt()
        if jwt:
            print("♻️ Reusing cached Lemmy JWT due to recent login lock.")
            return jwt

    for attempt in range(5):
        global LAST_LOGIN_TIME
        if "LAST_LOGIN_TIME" not in globals():
            LAST_LOGIN_TIME = 0

        elapsed = time.time() - LAST_LOGIN_TIME
        if elapsed < 60:
            wait = 60 - elapsed
            print(f"⏳ Too soon to log in again. Waiting {wait:.0f}s before retry...")
            time.sleep(wait)

        LAST_LOGIN_TIME = time.time()
        print(f"🔑 Logging in to {url} as {LEMMY_USER} (attempt {attempt + 1}/5)")
        r = requests.post(url, json=payload, timeout=30)

        if r.status_code == 400 and "rate_limit_error" in r.text:
            wait_time = 120 + attempt * 30
            print(f"⚠️ Lemmy rate limit hit. Waiting {wait_time}s before retry...")
            time.sleep(wait_time)
            continue

        if r.status_code != 200:
            raise RuntimeError(f"Lemmy login failed: {r.status_code} {r.text}")

        jwt = r.json().get("jwt")
        if not jwt:
            raise RuntimeError("No JWT returned by Lemmy login.")

        save_json(TOKEN_FILE, {"jwt": jwt, "user": LEMMY_USER, "cached_at": time.time()})
        print("✅ Logged into Lemmy (token cached)")

        try:
            user_info = requests.get(
                f"{LEMMY_URL}/api/v3/site",
                headers={"Authorization": f"Bearer {jwt}"},
                timeout=15,
            )
            if user_info.ok:
                data = user_info.json()
                username = (
                    data.get("my_user", {})
                    .get("local_user_view", {})
                    .get("person", {})
                    .get("name", "(unknown)")
                )
                print(f"✅ Logged into Lemmy as: {username}")
            else:
                print(f"⚠️ Could not fetch user info: {user_info.status_code} {user_info.text[:120]}")
        except Exception as e:
            print(f"⚠️ Error verifying Lemmy user: {e}")

        return jwt

    raise RuntimeError("Lemmy login failed after multiple retries.")

import threading

_last_refresh_time = 0
_jwt_cache = None
_token_lock = threading.Lock()

def get_or_refresh_jwt(force: bool = False) -> str:
    global _jwt_cache
    with _token_lock:
        now = time.time()
        if not isinstance(_jwt_cache, dict):
            _jwt_cache = {"token": None, "timestamp": 0}
        if (not force) and _jwt_cache.get("token") and (now - _jwt_cache.get("timestamp", 0)) < 3600:
            test = requests.get(
                f"{LEMMY_URL}/api/v3/site",
                headers={"Authorization": f"Bearer {_jwt_cache['token']}"},
                timeout=15,
            )
            if test.ok and "my_user" in test.text:
                return _jwt_cache["token"]
            else:
                print("⚠️ Cached JWT invalid — forcing refresh")

        print("♻️ Refreshing Lemmy JWT (scheduled or forced)...")
        jwt = lemmy_login(force=True)

        verify = requests.get(
            f"{LEMMY_URL}/api/v3/site",
            headers={"Authorization": f"Bearer {jwt}"},
            timeout=15,
        )
        if not verify.ok or "my_user" not in verify.text:
            print("❌ New JWT failed verification, retrying login...")
            time.sleep(3)
            jwt = lemmy_login(force=True)

        _jwt_cache = {"token": jwt, "timestamp": now}
        save_json(TOKEN_FILE, {"jwt": jwt, "user": LEMMY_USER, "cached_at": now})
        print("✅ JWT refreshed and verified")
        return jwt

def get_existing_lemmy_comments(post_id: int) -> Dict[str, int]:
    """
    Retrieve all existing Lemmy comments for a given post, with pagination.
    Auto-detects and reuses the correct Lemmy sort key ('Old' or 'Oldest').
    """
    url = f"{LEMMY_URL}/api/v3/comment/list"
    existing: Dict[str, int] = {}

    sort_value = detect_lemmy_sort_key(jwt)  # detect once and cache globally
    params = {"post_id": post_id, "sort": sort_value, "limit": 50, "page": 1}

    while True:
        try:
            r = requests.get(url, params=params, timeout=30)

            # Fallback for older Lemmy servers that don't support 'Old'
            if r.status_code == 400 and "unknown variant" in r.text and sort_value == "Old":
                sort_value = "Oldest"
                params["sort"] = sort_value
                print(f"↩️ Lemmy API rejected 'Old'; retrying with 'Oldest'")
                r = requests.get(url, params=params, timeout=30)

            if r.status_code != 200:
                print(f"⚠️ Failed to list comments for post {post_id}: {r.status_code} {r.text}")
                break

            data = r.json()
            comments = data.get("comments", [])
            if not comments:
                break

            for c in comments:
                cid = c.get("comment", {}).get("id")
                content = c.get("comment", {}).get("content", "") or ""
                sig = (content[:120]).strip()
                if cid and sig:
                    existing[sig] = cid

            # stop if this page was shorter than the limit
            if len(comments) < params["limit"]:
                break

            params["page"] += 1

        except Exception as e:
            print(f"⚠️ Exception while listing comments for post {post_id}: {e}")
            break

    return existing

def post_lemmy_comment(jwt: str, post_id: int, content: str, parent_id: Optional[int]) -> Optional[int]:
    url = f"{LEMMY_URL}/api/v3/comment"
    payload = {"post_id": post_id, "content": content}
    if parent_id is not None:
        payload["parent_id"] = parent_id
    headers = {"Authorization": f"Bearer {jwt}"}

    for attempt in range(1, 4):
        try:
            r = requests.post(url, json=payload, headers=headers, timeout=30)
            if r.status_code == 200:
                comment_id = r.json().get("comment_view", {}).get("comment", {}).get("id")
                if comment_id:
                    print(f"✅ Comment posted (Lemmy ID={comment_id})")
                else:
                    print(f"⚠️ Lemmy responded 200 but no comment ID returned: {r.text[:180]}")
                return comment_id

            if r.status_code == 401 or "jwt" in r.text.lower() or "login" in r.text.lower():
                print("🔄 JWT appears invalid — refreshing once...")
                jwt = get_or_refresh_jwt(force=True)
                headers = {"Authorization": f"Bearer {jwt}"}
                time.sleep(2)
                continue

            if r.status_code in (400, 429, 502, 503):
                if "rate_limit_error" in r.text:
                    wait_time = 60 * attempt
                    print(f"⚠️ Lemmy rate limit hit (attempt {attempt}/3). Waiting {wait_time}s...")
                    time.sleep(wait_time)
                    continue
                print(f"⚠️ Lemmy responded {r.status_code}: {r.text[:180]}")
                time.sleep(5)
                continue

            print(f"⚠️ Lemmy responded {r.status_code}: {r.text[:180]}")
            return None

        except requests.RequestException as e:
            print(f"⚠️ Network error posting comment: {e} (attempt {attempt}/3)")
            time.sleep(3)

    print("❌ All attempts failed posting a comment.")
    return None

# --------------------------
# Reddit + mapping helpers
# --------------------------
def reddit_client():
    missing = [k for k, v in [
        ("REDDIT_CLIENT_ID", REDDIT_CLIENT_ID),
        ("REDDIT_CLIENT_SECRET", REDDIT_CLIENT_SECRET),
        ("REDDIT_USERNAME", REDDIT_USERNAME),
        ("REDDIT_PASSWORD", REDDIT_PASSWORD),
    ] if not v]
    if missing:
        raise RuntimeError(f"Missing Reddit credentials in .env: {', '.join(missing)}")
    return praw.Reddit(
        client_id=REDDIT_CLIENT_ID,
        client_secret=REDDIT_CLIENT_SECRET,
        username=REDDIT_USERNAME,
        password=REDDIT_PASSWORD,
        user_agent=REDDIT_USER_AGENT,
        ratelimit_seconds=5,
    )

def load_post_map() -> Dict[str, Any]:
    m = load_json(POST_MAP_FILE, {})
    if not m:
        print(f"ℹ️ No map for posts at {POST_MAP_FILE}. Run auto_mirror.py first.")
    return m

def load_comment_map() -> Dict[str, Dict[str, int]]:
    return load_json(COMMENT_MAP_FILE, {})

def save_comment_map(comment_map: Dict[str, Dict[str, int]]) -> None:
    save_json(COMMENT_MAP_FILE, comment_map)  # legacy write maintained (backup)

def get_lemmy_post_id(entry: Any) -> Optional[int]:
    if isinstance(entry, int):
        return entry
    if isinstance(entry, dict):
        val = (entry.get("lemmy_id") or entry.get("lemmy_post_id") or entry.get("lemmyPostId"))
        if isinstance(val, int):
            return val
        # accept numeric strings
        if isinstance(val, str) and val.isdigit():
            return int(val)
    return None

# --------------------------
# Mirroring logic
# --------------------------
def compose_comment_body(c: Comment) -> str:
    body = getattr(c, "body", "") or ""
    if body in ("[deleted]", "[removed]"):
        body = ""
    return f"{author_label(c)}\n\n{sanitise_markdown(body)}".strip()

def migrate_legacy_comments_to_sqlite(db: DB, legacy_map: Dict[str, Dict[str, int]]) -> None:
    """Import legacy JSON comment_map structure into SQLite once (keeps JSON intact)."""
    if not legacy_map:
        print("ℹ️ No legacy comment_map.json entries to migrate.")
        return

    imported = skipped = 0
    for reddit_post_id, cm in legacy_map.items():
        if not isinstance(cm, dict):
            continue
        for reddit_comment_id, lemmy_comment_id in cm.items():
            try:
                if db.get_lemmy_comment_id(reddit_comment_id):
                    skipped += 1
                    continue
                # parent info is not present in legacy JSON
                db.save_comment(str(reddit_comment_id), str(lemmy_comment_id), None, None)
                imported += 1
            except Exception as e:
                print(f"⚠️ Comment migration error for rid={reddit_comment_id}: {e}")

    print(f"📦 Comment migration complete: imported={imported}, skipped(existing)={skipped} (JSON kept as backup).")

def mirror_comments_for_post(reddit, jwt, reddit_post_id, lemmy_post_id, comment_map, db: DB):
    """Queue comment mirror jobs for a given Reddit post."""
    per_post_map = comment_map.setdefault(reddit_post_id, {})
    existing_lemmy_sig = get_existing_lemmy_comments(lemmy_post_id) if REFRESH else {}

    submission = reddit.submission(id=reddit_post_id)
    submission.comments.replace_more(limit=None)

    def parent_reddit_id(c):
        pid = getattr(c, "parent_id", None) or ""
        return pid[3:] if pid.startswith("t1_") else None

    temp_parent_map = {**per_post_map}
    mirrored = skipped = total_processed = 0

    for c in submission.comments.list():
        if total_processed >= COMMENT_LIMIT_TOTAL:
            print(f"⏹️ Reached COMMENT_LIMIT_TOTAL={COMMENT_LIMIT_TOTAL} for {reddit_post_id}")
            break

        rid = getattr(c, "id", None)
        if not rid:
            continue
        total_processed += 1

        # Skip if already mirrored
        if rid in per_post_map and not REFRESH:
            skipped += 1
            continue

        existing_comment = db.get_lemmy_comment_id(rid)
        if existing_comment and not REFRESH:
            skipped += 1
            continue

        content = compose_comment_body(c)
        content_sig = (content[:120]).strip()
        if REFRESH and rid not in per_post_map and content_sig in existing_lemmy_sig:
            per_post_map[rid] = existing_lemmy_sig[content_sig]
            skipped += 1
            continue

        # ✅ Proper structured enqueue
        from job_queue import enqueue_job
        import asyncio

        payload = {
            "reddit_id": reddit_post_id,
            "lemmy_post_id": lemmy_post_id,
            "reddit_comment_id": rid,
        }

        asyncio.run(enqueue_job("mirror_comment", payload))
        print(f"💬 Enqueued background job for comment {rid} (post {reddit_post_id} → Lemmy {lemmy_post_id})")
        mirrored += 1

    print(f"🧮 Done queuing comments for {reddit_post_id}: mirrored={mirrored}, skipped={skipped}")
    return mirrored, skipped

# --------------------------
# Main
# --------------------------
def main():
    reddit = reddit_client()
    jwt = get_or_refresh_jwt()

    post_map = load_post_map()
    comment_map = load_comment_map()
    db = DB()

    # Migrate legacy comment_map into SQLite (one-time, JSON remains)
    migrate_legacy_comments_to_sqlite(db, comment_map)

    if not post_map:
        print("🕒 Finished comment mirror (no posts mapped yet).")
        return

    total_mirrored = total_skipped = 0
    for rp_id, entry in post_map.items():
        lemmy_post_id = get_lemmy_post_id(entry)
        if not lemmy_post_id:
            print(f"ℹ️ Skipping Reddit post {rp_id}: no Lemmy post ID in map.")
            continue

        print(f"🧵 Mirroring comments for Reddit post {rp_id} → Lemmy post {lemmy_post_id} (refresh={REFRESH})")
        m, s = mirror_comments_for_post(reddit, jwt, rp_id, lemmy_post_id, comment_map, db)
        total_mirrored += m
        total_skipped += s
        # Keep legacy JSON up to date as a backup only
        save_comment_map(comment_map)

    print(f"🧮 Comment mirror complete. Mirrored: {total_mirrored}, Skipped: {total_skipped}")

# --------------------------
# Background Worker-compatible version
# --------------------------
import asyncio

async def mirror_comment_to_lemmy(payload: dict) -> dict:
    """
    Mirrors *all* Reddit comments for a given post to its Lemmy counterpart.
    Example payload: {"reddit_id": "1o2ubp2", "lemmy_post_id": 515}
    """
    reddit_post_id = payload.get("reddit_id")
    lemmy_post_id = payload.get("lemmy_post_id")

    # Normalize Lemmy ID
    if isinstance(lemmy_post_id, str) and lemmy_post_id.isdigit():
        lemmy_post_id = int(lemmy_post_id)

    if not reddit_post_id or not lemmy_post_id:
        raise ValueError("Payload must include reddit_id and lemmy_post_id")

    from job_queue import JobDB
    db = JobDB()

    reddit = reddit_client()
    jwt = get_or_refresh_jwt()

    print(f"💬 Mirroring comments for Reddit post {reddit_post_id} → Lemmy post {lemmy_post_id}")

    submission = reddit.submission(id=reddit_post_id)
    submission.comments.replace_more(limit=None)

    mirrored = 0
    skipped = 0

    for c in submission.comments.list():
        reddit_comment_id = getattr(c, "id", None)
        if not reddit_comment_id:
            continue

        # ✅ Step 1: Skip if this comment already exists
        if db.get_lemmy_comment_id(reddit_comment_id):
            skipped += 1
            print(f"⏭️ Skipping duplicate comment {reddit_comment_id}")
            continue

        # ✅ Step 2: Compose comment content
        content = compose_comment_body(c)
        parent_id = getattr(c, "parent_id", None)
        parent_lemmy_id = None
        if parent_id and parent_id.startswith("t1_"):
            parent_lemmy_id = db.get_lemmy_comment_id(parent_id[3:])

        # ✅ Step 3: Post to Lemmy
        lemmy_comment_id = post_lemmy_comment(jwt, int(lemmy_post_id), content, parent_lemmy_id)

        if lemmy_comment_id:
            # ✅ Step 4: Record new mapping to DB
            db.save_comment(
                reddit_comment_id,
                str(lemmy_comment_id),
                parent_id[3:] if parent_id and parent_id.startswith("t1_") else None,
                str(parent_lemmy_id) if parent_lemmy_id else None,
            )
            print(f"✅ Mirrored Reddit comment {reddit_comment_id} → Lemmy {lemmy_comment_id}")
            mirrored += 1
        else:
            print(f"⚠️ Failed to mirror comment {reddit_comment_id}")

        import random
        await asyncio.sleep(COMMENT_SLEEP + random.uniform(0, 2))

    print(f"✅ Completed comment mirror for Reddit post {reddit_post_id}: {mirrored} new, {skipped} skipped.")
    return {"mirrored": mirrored, "skipped": skipped}

# --------------------------
# Manual test mode (standalone)
# --------------------------
if __name__ == "__main__":
    main()
