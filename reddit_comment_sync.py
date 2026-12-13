#!/usr/bin/env python3
"""
Reddit → Lemmy Comment Mirror (Selective, Safe Two-Way, Media Complete)
- Adds author label (u/Name) and mirrors images/videos found in Reddit comments.
- Images rehosted to Lemmy /pictrs; videos kept as labeled outbound links.
- Persistent media cache in DATA_DIR/media_cache.json.
"""

import os
import sys
import time
import praw
import prawcore
import requests

from db_cache import DB
from utils import get_valid_token, log, log_error
from auto_backfill import is_first_run, mark_backfill_complete
from mirror_media import find_urls, mirror_url

LEMMY_URL = os.getenv("LEMMY_URL", "https://fosscad.guncaddesigns.com").rstrip("/")
DATA_DIR = os.getenv("DATA_DIR", "/opt/Reddit-Mirror-2-Lemmy/data")

SYNC_INTERVAL_SECS = int(os.getenv("REDDIT_COMMENT_SYNC_INTERVAL", "600"))  # 10 minutes default
REDDIT_BOT_USERNAME = os.getenv("REDDIT_BOT_USERNAME", "").lower()

def create_reddit_client():
    return praw.Reddit(
        client_id=os.getenv("REDDIT_CLIENT_ID"),
        client_secret=os.getenv("REDDIT_CLIENT_SECRET"),
        username=os.getenv("REDDIT_USERNAME"),
        password=os.getenv("REDDIT_PASSWORD"),
        user_agent=os.getenv("REDDIT_USER_AGENT", "RedditCommentBridge/1.3"),
    )

def format_reddit_comment_body(comment):
    """
    Generate Markdown for Lemmy with locally mirrored media.
    Ensures no outbound links to Reddit remain in the comment body.
    """
    author = getattr(comment, "author", None)
    name = getattr(author, "name", None)
    author_line = f"**u/{name}:**" if name else "**u/[deleted]:**"

    body = (getattr(comment, "body", "") or "").strip()
    if not body or body in ("[deleted]", "[removed]"):
        return None

    # Extract & mirror media using your updated mirror_media engine
    # This now handles both images and videos locally
    urls = find_urls(body)
    mirrored_links: list[str] = []

    for u in urls:
        try:
            # mirror_url now downloads and rehosts videos and images locally
            m = mirror_url(u)
            if m:
                mirrored_links.append(m)
                # Remove the original outbound URL from the comment text
                body = body.replace(u, "")
        except Exception as e:
            log_error("reddit_comment_sync.mirror_media", e)

    parts = [author_line, "", body.strip()]

    if mirrored_links:
        parts += ["", "📸 **Mirrored media:**"]
        for m in mirrored_links:
            # Check for video extensions to provide appropriate labeling
            for m in mirrored_links:
                # If mirror_url returned markdown already, include it verbatim.
                if m.startswith("[") and "](" in m:
                    parts.append(f"- {m}")
                    continue

                low = m.lower()
                if any(low.endswith(ext) for ext in (".mp4", ".webm", ".mov")):
                    parts.append(f"- [Video]({m})")
                else:
                    parts.append(f"- ![Image]({m})")

    return "\n".join([p for p in parts if p]).strip()

def _describe_reddit_error(e) -> str:
    """Short, human-readable reason for a Reddit API failure."""
    resp = getattr(e, "response", None)
    status = getattr(resp, "status_code", None)
    text = (getattr(resp, "text", "") or "").lower()
    if "blocked by network security" in text:
        return ("403 'blocked by network security' — Reddit is blocking this server's IP. "
                "File a ticket from the block page, or route Reddit traffic through another IP (HTTPS_PROXY)")
    if status == 403:
        return "403 Forbidden — the bot account may be suspended, or the API app revoked"
    if status == 401:
        return "401 Unauthorized — check REDDIT_CLIENT_ID / SECRET / USERNAME / PASSWORD (2FA is not supported)"
    if status:
        return f"HTTP {status}"
    return f"{type(e).__name__}: {e}"


def reddit_is_reachable(reddit) -> bool:
    """
    Check that Reddit answers for this account at all before touching any posts.
    When it doesn't (IP block, suspension, outage, bad credentials), every post
    would fail the same way, and none of those failures are about the post.
    """
    try:
        if os.getenv("REDDIT_USERNAME"):
            reddit.user.me()
        else:
            next(iter(reddit.subreddit("all").new(limit=1)), None)
        return True
    except (prawcore.exceptions.PrawcoreException, praw.exceptions.PRAWException) as e:
        log(f"⛔ Reddit is not reachable — {_describe_reddit_error(e)}. "
            f"Skipping this cycle; no posts were marked ignored.")
        return False


def mirror_new_reddit_replies(force_backfill=False):
    db = DB()
    reddit = create_reddit_client()

    if not reddit_is_reachable(reddit):
        return

    # 🛠️ Configuration: Pull window from env, default to 30 days
    sync_days = int(os.getenv("SYNC_WINDOW_DAYS", "30"))

    # Replace the old 'SELECT ALL' block with this filtered version
    try:
        active_posts = db.get_active_posts(days=sync_days)
    except Exception as e:
        log_error("reddit_comment_sync.load_active_posts", e)
        return

    # Use DB-based ignored posts tracking
    ignored_posts = set(db.get_ignored_posts())

    # Use DB-based ignore comments tracking
    ignored_comments = set(db.get_ignored_comments())
    
    skipped = [p for p, _ in active_posts if p in ignored_posts]
    to_sync = [(p, l) for p, l in active_posts if p not in ignored_posts]

    log(f"🔄 Syncing comments for {len(to_sync)} active posts (Window: {sync_days} days"
        + (f"; {len(skipped)} ignored posts skipped" if skipped else "") + ")")
    if active_posts and not to_sync:
        log("⚠️ Every active post is on the ignore list — if Reddit was blocked or down earlier, "
            "clear it with: python3 reddit_comment_sync.py --unignore-since 'YYYY-MM-DD HH:MM'")

    for reddit_post_id, lemmy_post_id in to_sync:

        # 💡 Fetch a fresh JWT at the start of every batch
        jwt = get_valid_token(
            username=os.getenv("LEMMY_USER_COMMENTS") or os.getenv("LEMMY_COMMENT_USER") or os.getenv("LEMMY_USER"),
            password=os.getenv("LEMMY_PASS_COMMENTS") or os.getenv("LEMMY_COMMENT_PASS") or os.getenv("LEMMY_PASS"),
        )
        headers = {"Authorization": f"Bearer {jwt}"}

        try:
            submission = reddit.submission(id=reddit_post_id)
            try:
                submission.comments.replace_more(limit=None)
                comments = submission.comments.list()
            except prawcore.exceptions.TooManyRequests:
                log("⚠️ Rate limited by Reddit (429) — sleeping 2 minutes before retrying.")
                time.sleep(120)
                continue
            except prawcore.exceptions.Forbidden as e:
                # A 403 here can mean "this post is gone" or "Reddit is refusing
                # us entirely". Only the first is a reason to ignore the post, so
                # re-check Reddit itself before blaming the post.
                if not reddit_is_reachable(reddit):
                    log("⏸️ Stopping this cycle early; will try again next cycle.")
                    return
                log(f"⚠️ Ignoring Reddit post {reddit_post_id} from now on — 403 for this post only "
                    f"(removed, private, or its subreddit is restricted).")
                db.mark_post_ignored(reddit_post_id, reason="forbidden")
                continue
            except Exception as e:
                log_error("reddit_comment_sync.fetch_comments", e)
                continue

            for rc in comments:
                # Skip bot's own Reddit comments to avoid loops
                if REDDIT_BOT_USERNAME and str(rc.author).lower() == REDDIT_BOT_USERNAME:
                    continue

                reddit_comment_id = rc.id
                parent_id = rc.parent_id  # "t1_xxx" or "t3_xxx"

                # Skip duplicates unless forcing backfill
                if not force_backfill and db.get_lemmy_comment_id(reddit_comment_id):
                    continue

                # Skip comments that previously failed to create on Lemmy
                if reddit_comment_id in ignored_comments:
                    log(f"🚫 Ignoring previously failed comment {reddit_comment_id}")
                    continue

                formatted = format_reddit_comment_body(rc)
                if not formatted or len(formatted.strip()) < 3:
                    continue

                payload = {"content": formatted, "post_id": int(lemmy_post_id)}
                parent_lemmy_id = None

                if parent_id.startswith("t3_"):  # reply to post
                    if not db.get_lemmy_post_id(reddit_post_id):
                        continue
                elif parent_id.startswith("t1_"):  # reply to comment
                    parent_reddit_id = parent_id.split("_", 1)[1]
                    parent_lemmy_id = db.get_lemmy_comment_id(parent_reddit_id)
                    if not parent_lemmy_id:
                        continue
                    payload["parent_id"] = int(parent_lemmy_id)
                else:
                    continue

                try:
                    r = requests.post(
                        f"{LEMMY_URL}/api/v3/comment",
                        json=payload,
                        headers=headers,
                        timeout=20,
                    )

                    # 🔄 Refresh on 401
                    if r.status_code == 401:
                        jwt = get_valid_token(
                            username=os.getenv("LEMMY_USER_COMMENTS") or os.getenv("LEMMY_COMMENT_USER") or os.getenv("LEMMY_USER"),
                            password=os.getenv("LEMMY_PASS_COMMENTS") or os.getenv("LEMMY_COMMENT_PASS") or os.getenv("LEMMY_PASS"),
                        )
                        headers = {"Authorization": f"Bearer {jwt}"}
                        r = requests.post(
                            f"{LEMMY_URL}/api/v3/comment",
                            json=payload,
                            headers=headers,
                            timeout=20,
                        )

                    # 🧩 Retry once if Lemmy DB lag / transient 400
                    if r.status_code == 400 and "couldnt_create_comment" in r.text:
                        log(f"⚠️ Lemmy rejected comment — retrying once after 3s (r:{reddit_comment_id})…")
                        time.sleep(3)
                        jwt = get_valid_token(
                            username=os.getenv("LEMMY_USER_COMMENTS") or os.getenv("LEMMY_COMMENT_USER") or os.getenv("LEMMY_USER"),
                            password=os.getenv("LEMMY_PASS_COMMENTS") or os.getenv("LEMMY_COMMENT_PASS") or os.getenv("LEMMY_PASS"),
                        )
                        headers = {"Authorization": f"Bearer {jwt}"}
                        r = requests.post(
                            f"{LEMMY_URL}/api/v3/comment",
                            json=payload,
                            headers=headers,
                            timeout=20,
                        )

                    # If still failing after retry, permanently ignore this comment
                    if not r.ok and r.status_code == 400 and "couldnt_create_comment" in r.text:
                        db.mark_comment_ignored(reddit_comment_id, reason="couldnt_create_comment")
                        log(f"🚫 Permanently ignoring comment {reddit_comment_id} (Lemmy rejected twice)")
                        continue

                    if not r.ok:
                        log(f"⚠️ Failed Lemmy comment ({r.status_code}): {r.text[:150]}")
                        continue

                    lemmy_comment_id = r.json()["comment_view"]["comment"]["id"]

                    db.save_comment(
                        reddit_id=reddit_comment_id,
                        lemmy_id=str(lemmy_comment_id),
                        parent_reddit_id=parent_id.split("_", 1)[1] if parent_id.startswith("t1_") else None,
                        parent_lemmy_id=str(parent_lemmy_id) if parent_lemmy_id else None,
                        source="reddit",
                    )

                    log(f"💬 Mirrored Reddit comment u/{getattr(rc.author, 'name', '[deleted]')} "
                        f"(r:{reddit_comment_id} → l:{lemmy_comment_id})")

                    # 🕒 Gentle per-comment delay
                    #import random
                    #time.sleep(2.5 + random.uniform(0.5, 1.5))

                except Exception as e:
                    log_error("reddit_comment_sync.mirror_comment", e)
                    continue

        except Exception as e:
            log_error("reddit_comment_sync.post_loop", e)
            continue

def unignore_cli(argv) -> bool:
    """
    `python3 reddit_comment_sync.py --unignore-since "2026-11-13 03:00"` clears posts
    put on the ignore list at or after that UTC time, e.g. after a Reddit block.
    Returns True if it handled the command line.
    """
    if "--unignore-since" not in argv:
        return False
    i = argv.index("--unignore-since")
    if i + 1 >= len(argv):
        print("usage: reddit_comment_sync.py --unignore-since 'YYYY-MM-DD HH:MM' (UTC)")
        sys.exit(2)
    since = argv[i + 1]
    n = DB().unignore_posts_since(since)
    print(f"Removed {n} post(s) ignored since {since} UTC. They will be retried next cycle.")
    return True


def main():
    if unignore_cli(sys.argv[1:]):
        return

    delay = int(os.getenv("REDDIT_COMMENT_SYNC_STARTUP_DELAY", "90"))
    log(f"⏳ Waiting {delay}s before starting Reddit→Lemmy comment sync...")
    time.sleep(delay)

    log("🚀 Starting Reddit → Lemmy comment sync loop")
    db = DB()

    if is_first_run(db, flag_name="reddit_backfill_done"):
        log("🆕 First run detected — performing one-time Reddit comment backfill...")
        try:
            mirror_new_reddit_replies(force_backfill=True)
            mark_backfill_complete(db, flag_name="reddit_backfill_done")
            log("✅ Reddit comment backfill complete — future runs will only sync new comments.")
        except Exception as e:
            log_error("reddit_comment_sync.backfill", e)

    while True:
        try:
            mirror_new_reddit_replies()
        except Exception as e:
            log_error("reddit_comment_sync.loop", e)
        log(f"⏳ Sleeping {SYNC_INTERVAL_SECS // 60} minutes before next Reddit→Lemmy sync…")
        time.sleep(SYNC_INTERVAL_SECS)

if __name__ == "__main__":
    main()
