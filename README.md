# Reddit ↔ Lemmy Mirror

A self-hosted bridge that **syncs posts and comments** between Reddit and Lemmy communities — automatically, bi-directionally, and with media mirroring. It can also mirror **Odysee channels** into Lemmy communities.

---

### 🌍 Overview

This system mirrors:
- **Reddit → Lemmy:** posts, comments, images, galleries, and videos  
- **Lemmy → Reddit:** comments (humanized phrasing + media rehosting)  
- **Odysee → Lemmy (optional):** each channel's uploads as link posts, one community per channel  
- **Dashboard control:** live stats, logs, and Docker container management  

Built for self-hosted instances and community moderation, the mirror runs entirely via Docker containers and SQLite databases.

---

### 🧱 Architecture

| Component | Purpose | Default |
|------------|----------|----------|
| `reddit-mirror` | Mirrors Reddit → Lemmy posts | Enabled |
| `reddit-refresh` | Periodically re-runs mirror cycles | Enabled |
| `reddit_comment_sync` | Mirrors Reddit comments → Lemmy | Enabled |
| `lemmy_comment_sync` | Mirrors Lemmy comments → Reddit | DISABLED by Default |
| `odysee-mirror` | Mirrors Odysee channel uploads → Lemmy communities | Optional (idle until `ODYSEE_MAP` is set) |
| `mirror-dashboard` | FastAPI dashboard: status, activity, logs, worker controls | Enabled |
| `data/` | Persistent storage for SQLite and caches | Enabled |

The containers share one SQLite database, `data/jobs.db` (under `/opt/Reddit-Mirror-2-Lemmy`):
Reddit↔Lemmy mappings live in `posts`/`comments`, the job queue in `jobs`, and other sources
(Odysee) in `source_posts`. The media cache is `data/media_cache.json`. Activity from every
worker is logged to `logs/bridge.log`, errors to `logs/errors.log`.

---

### ✨ Features

- ✅ Full **two-way** post & comment mirroring  
- ✅ **Media rehosting** (images and Reddit videos with sound → `/pictrs`; link posts keep their link)  
- ✅ **Odysee channel mirroring** with full-history backfill  
- ✅ **Dashboard** with live status, 24-hour activity, logs, and Docker controls  
- ✅ **Nightly backups**, log rotation, and a repair tool for older posts  
- ✅ **Job queue persistence** (via SQLite)  
- ✅ Automatic **token renewal** for Lemmy & Reddit  
- ✅ Built-in **rate limiting and backoff** handling  
- ✅ Configurable sync intervals and comment filters  
- ✅ Support for `.env` hot reloads (e.g., SUB_MAP updates)

---

## 📦 Requirements

- Docker and Docker Compose
- A Lemmy instance (self-hosted or federated)
- Two Lemmy bot accounts (recommended):
  - One for posts (e.g. `mirrorbot`)
  - One for comments (e.g. `mirrorcomments`)
- 2 Reddit accounts with Reddit API credentials (from [Reddit App Console](https://www.reddit.com/prefs/apps))
  - One for Reddit to Lemmy - Choose script not web app when creating
  - One for Lemmy to Reddit - Choose script not web app when creating

> ⚠️ **Avoiding Reddit blocks.** Reddit restricts accounts and IP addresses that
> look like unlabeled bots, and it blocks many VPS/datacenter IPs outright
> ("You've been blocked by network security"). While blocked, nothing on the
> server can reach Reddit, OAuth included. To lower the risk:
> - **Use accounts made for the bot, not your personal account.** Reddit may ask
>   an account that behaves like a bot to verify it's human; a personal account
>   that also runs the bot can get restricted.
> - **Apply for Reddit's [App] label** for the bot accounts (see r/redditdev).
> - **The bridge reads Reddit logged in as `REDDIT_USERNAME`.** Reddit returns
>   empty listings to app-only logins for subreddits it age-gates (even ones not
>   marked NSFW), so the account matters: it must not use two-factor
>   authentication, and if Reddit ever asks it to verify its age, do that once on
>   the website or app while logged in as it. If its login fails, the bridge logs
>   a warning and falls back to an app-only login.
> - **Set a descriptive user agent** in Reddit's format, e.g.
>   `REDDIT_USER_AGENT=linux:MyMirrorBot:1.0 (by /u/your_username)`.
> - **Keep the request volume modest.** Comment sync re-checks every post from
>   the last `SYNC_WINDOW_DAYS` days every `REDDIT_COMMENT_SYNC_INTERVAL` seconds;
>   the example `.env` uses 7 days and 30 minutes.
> - **Check your server isn't already blocked** before setting up:
>   `curl -s -o /dev/null -w "%{http_code}\n" -A "ip-test/1.0" https://www.reddit.com/r/all/about.json`
>   (200 is fine, 403 is blocked). See [When Reddit Blocks the Server](#-when-reddit-blocks-the-server).
---

### 📦 Installation

#### 1️⃣ Clone and prepare
```bash
git clone https://github.com/Stuck7hrottle/Reddit-Mirror-2-Lemmy.git
cd Reddit-Mirror-2-Lemmy
cp examples/.env .env
cp examples/docker-compose.yml docker-compose.yml
```

#### 2️⃣ Edit `.env`
Set up credentials and mappings:
```
LEMMY_URL=https://your.lemmy.instance
LEMMY_USER=botuser
LEMMY_PASS=botpass
REDDIT_CLIENT_ID=xxxx
REDDIT_CLIENT_SECRET=xxxx
REDDIT_USERNAME=redditbot
REDDIT_PASSWORD=secret
SUB_MAP=fosscad:fosscad,gundeals:gundeals
ENABLE_LEMMY_COMMENT_SYNC=false      # true to also mirror Lemmy comments back to Reddit

# Optional: Odysee channels → Lemmy communities (create each community first)
# ODYSEE_MAP=@hoffmantactical:3=hoffman_odysee
```
See [Mirroring Odysee Channels](#-mirroring-odysee-channels) before enabling `ODYSEE_MAP`.

#### 3️⃣ Start the stack
```bash
docker compose up -d
```
The `odysee-mirror` container starts too; it stays idle until `ODYSEE_MAP` is set.
Leave it out of `docker-compose.yml` if you don't want it.

#### 4️⃣ Visit the Dashboard
The dashboard only listens on the server itself (`127.0.0.1:8080`) because it can
start and stop containers. Reach it one of two ways:

- **Through nginx with a login:** see `examples/nginx.conf`, then open
  `https://your-lemmy-domain/dashboard/`
- **Through an SSH tunnel:** run `ssh -L 8080:127.0.0.1:8080 you@your-server`,
  then open `http://localhost:8080/dashboard/`

Never publish port 8080 to the internet.

You’ll see:
- Live post/comment stats
- Container health (CPU/RAM)
- Start/stop/build controls
- Real-time logs

---

## 🔁 Refresh Cycles & Pagination

- The **refresh container** checks every hour by default (`REFRESH_INTERVAL=3600`).  
- Each cycle checks all configured subreddits and mirrors new or edited content.  
- `POST_FETCH_LIMIT=all` enables full backfill with pagination — fetching thousands of posts safely.  
- The bridge pauses between batches to avoid Reddit API rate limits.

Example log:
```
🔁 Fetching subreddit: r/fosscad2
🪶 Found Reddit post abc123: New Frame Release
✨ Done — processed 145 posts from r/fosscad2.
```
---

### 🧠 Usage Notes

#### Mirror Cycles
- New Reddit posts: checked hourly by `reddit-refresh` (`REFRESH_INTERVAL`)
- Reddit comments: synced every 10 minutes (`REDDIT_COMMENT_SYNC_INTERVAL`)
- Odysee uploads: checked hourly by `odysee-mirror` (`ODYSEE_INTERVAL_SECS`)
- Backfill and edit syncs enabled via `.env`

#### Dashboard API Endpoints
| Path | Description |
|------|--------------|
| `/dashboard/` | Main overview |
| `/dashboard/logs` | Live log page |
| `/dashboard/ws/logs` | WebSocket log stream |
| `/dashboard/health` | Docker container stats |
| `/dashboard/metrics` | JSON metrics API |
| `/dashboard/container/{name}/{action}` | Start/stop/restart a mirror worker (POST) |
| `/dashboard/container/{name}/build` | Rebuild and start a mirror worker (POST) |

Control endpoints only accept the mirror's own worker containers and require the
`X-Requested-With: mirror-dashboard` header, which the dashboard's own buttons send.

---

### 🎬 Media and Links

| Reddit post links to | What the Lemmy post gets |
|---|---|
| An image or gallery (i.redd.it, imgur, direct .jpg/.png/.gif) | Rehosted on your Lemmy and embedded |
| A Reddit video (v.redd.it) or a direct .mp4/.webm | Downloaded with sound, rehosted and embedded. Falls back to a link if your Lemmy rejects it (too long or too large) or the download fails |
| YouTube, Rumble, Odysee, Vimeo, Streamable, Twitch, Kick | Not downloaded. Used as the post's link, so Lemmy shows a thumbnail (and a player for YouTube) |
| Any other web page (news articles, stores...) | Used as the post's link; Lemmy fetches its title and thumbnail |
| Reddit itself (self posts, crossposts) | No link back to Reddit |

#### Allowing longer videos

Videos are stored by **pict-rs**, Lemmy's media server, which by default rejects
anything over **900 frames** (about 30 seconds at 30 fps) or **40 MB**, and stops
processing after **30 seconds**. Raise these in the `pictrs` service's
`environment:` in your **Lemmy** `docker-compose.yml`, then recreate pict-rs:

```yaml
      PICTRS__MEDIA__MAX_FILE_SIZE: "300"             # MB, all uploads
      PICTRS__MEDIA__VIDEO__MAX_FILE_SIZE: "300"      # MB, videos
      PICTRS__MEDIA__VIDEO__MAX_FRAME_COUNT: "36000"  # 20 min at 30 fps
      PICTRS__MEDIA__VIDEO__ALLOW_AUDIO: "true"       # keep sound
      PICTRS__MEDIA__PROCESS_TIMEOUT: "900"           # seconds to transcode
```

Every web server between the bridge and pict-rs must also accept the file size
(`client_max_body_size` in nginx). On the bridge side, keep
`MEDIA_UPLOAD_TIMEOUT_SECS` (default 600) longer than pict-rs takes to transcode,
or the bridge will give up and upload the same video again.

### 📺 Mirroring Odysee Channels

`odysee_mirror.py` mirrors Odysee channels into Lemmy communities, one community
per channel. Each upload becomes a link post: its title, its Odysee page as the
link (Lemmy shows the thumbnail and preview), the creator's description, and a
credit line. Videos and files are linked, not copied. It reads Odysee's public
API, so a channel's whole history is available, and keeps its own record of
what it has posted (separate from the Reddit records).

**1. Create the community** in Lemmy (names: lowercase letters, numbers and
underscores, 20 characters max), e.g. `hoffman_odysee`.

**2. Map channels to communities** in `.env`. The channel is the `@name:id`
part of its Odysee address:

```
ODYSEE_MAP=@hoffmantactical:3=hoffman_odysee
ODYSEE_BACKFILL=true          # first run: mirror the whole history, oldest first
ODYSEE_INTERVAL_SECS=3600     # then check for new uploads hourly
ODYSEE_POST_DELAY_SECS=10     # pause between posts
```

**3. Preview, then try a few** (from the worker container; `-e` passes the map
before the service exists):

```bash
docker exec -e ODYSEE_MAP=@hoffmantactical:3=hoffman_odysee reddit_mirror_worker python3 odysee_mirror.py --dry-run
docker exec -e ODYSEE_MAP=@hoffmantactical:3=hoffman_odysee reddit_mirror_worker python3 odysee_mirror.py --once --limit 5
```

**4. Run it continuously** by adding the `odysee-mirror` service from
`examples/docker-compose.yml` to your `docker-compose.yml`, then
`docker compose up -d --build odysee-mirror`. Progress shows on the dashboard's
Logs page (lines start with 📺).

Before mirroring someone else's channel, it's worth checking they're happy with
it; every post credits and links back to them.

### 💾 Backups and Logs

`data/jobs.db` is the one file that can't be rebuilt: it records which Reddit
post or comment became which Lemmy one. Lose it and the mirror re-posts
everything as duplicates.

**Install nightly backups and log rotation** (run once, from the project folder):

```bash
sudo cp contrib/cron.d-reddit-mirror /etc/cron.d/reddit-mirror
sudo cp contrib/logrotate.conf /etc/logrotate.d/reddit-mirror
sudo contrib/backup.sh          # make the first backup now
```

- Backups go to `backups/mirror-YYYY-MM-DD.tar.gz` (database, media cache and
  `.env`), readable by root only, kept for 14 days (`KEEP_DAYS`).
- `logs/bridge.log` rotates daily (or at 100 MB) and keeps 14 days;
  `logs/errors.log` rotates weekly.
- If the project isn't in `/opt/Reddit-Mirror-2-Lemmy`, edit the paths in both files.
- Backups live on the same disk as the mirror. They protect against corruption
  and mistakes, not a lost server, so copy them somewhere else now and then.

**Restore a backup:**

```bash
docker compose stop reddit-mirror reddit-refresh reddit_comment_sync lemmy_comment_sync
mkdir -p /tmp/restore && tar -xzf backups/mirror-YYYY-MM-DD.tar.gz -C /tmp/restore
mv data/jobs.db data/jobs.db.before-restore
cp /tmp/restore/jobs.db data/jobs.db
docker compose start reddit-mirror reddit-refresh reddit_comment_sync lemmy_comment_sync
```

### 🛠️ Repairing Old Posts

Older versions dropped the link from link posts (news articles etc.), and long
Reddit videos fell back to a link. `repair_posts.py` fixes just those posts:
it checks each against the original on Reddit (25 per request) and edits the
Lemmy post **only** when there's something to add. Genuine title-only posts,
and videos that still don't fit, are left alone. It never deletes a post or changes
a title, and it edits each post as it is on Lemmy right now: text your mirror
saved is kept even if the Reddit original was later deleted or removed, and
Reddit's `[deleted]`/`[removed]` placeholders are never copied.

**1. List the candidates** from Lemmy's database (read-only). Replace
`lemmy-postgres-1` with your Postgres container and `mirrorbot` with your bot's username:

```bash
docker exec -i lemmy-postgres-1 psql -U lemmy -d lemmy -At -F, -c "
SELECT p.id,
       CASE WHEN p.body LIKE '%[Video](https://v.redd.it/%' THEN 'video_link' ELSE 'title_only' END
FROM post p JOIN person u ON u.id = p.creator_id
WHERE u.name = 'mirrorbot' AND u.local AND NOT p.deleted AND NOT p.removed
  AND ((p.url IS NULL AND coalesce(p.body,'') = '') OR p.body LIKE '%[Video](https://v.redd.it/%')
ORDER BY p.id" > data/repair_candidates.csv
```

**2. See what would change** (edits nothing):

```bash
docker exec reddit_mirror_worker python3 repair_posts.py --dry-run
```

**3. Run it** in the background; progress shows on the dashboard's Logs page:

```bash
docker exec -d reddit_mirror_worker python3 repair_posts.py
```

Progress is saved in `data/repair_progress.json`, so if it's interrupted, run
step 3 again and it continues where it stopped. To stop a background run, create
`data/repair.stop` (`touch data/repair.stop`); it stops before the next batch.
If Reddit is down it pauses and retries, and one failing post never ends the
run: it's reported and retried next time. `--limit 20` stops after 20
edits, handy for a first look.

### 🚧 When Reddit Blocks the Server

If the comment sync logs `⛔ Reddit is not reachable — 403 'blocked by network
security'`, Reddit is refusing your server's IP address (it does this to many
VPS and datacenter ranges). The sync skips each cycle until it's lifted and
does not give up on any posts. To confirm from the server:

```bash
curl -s -A "ip-test/1.0" https://www.reddit.com/r/all/about.json | grep -o "blocked by network security"
```

To get unblocked, file a ticket from the block page's "file a ticket" link
(include the server's IP and your app's client ID), or send Reddit traffic
through another IP by setting `HTTPS_PROXY` on the Reddit containers only.
Lowering `SYNC_WINDOW_DAYS` and raising `REDDIT_COMMENT_SYNC_INTERVAL` cuts how
many requests the bot makes.

Older versions marked every post "forbidden" during a block. After upgrading,
clear posts ignored since the block started (time in UTC) so their comments
are synced again:

```bash
docker exec reddit_comment_sync python3 reddit_comment_sync.py --unignore-since "2026-11-13 03:00"
```

### ⚙️ Configuration Reference

| Variable | Description | Default |
|-----------|--------------|----------|
| `LEMMY_URL` | Base Lemmy instance URL | required |
| `SUB_MAP` | `reddit_sub:lemmy_comm` mappings | example values |
| `ENABLE_LEMMY_COMMENT_SYNC` | Mirror Lemmy → Reddit comments | false |
| `REDDIT_COMMENT_SYNC_INTERVAL` | Reddit → Lemmy interval (sec) | 600 |
| `SYNC_WINDOW_DAYS` | How many days back comment sync re-checks posts for new comments | 30 |
| `REDDIT_USER_AGENT` | User agent for Reddit → Lemmy; use `platform:app:version (by /u/name)` | varies by script |
| `LEMMY_TO_REDDIT_USER_AGENT` | User agent for Lemmy → Reddit | `LemmySyncBot/1.0` |
| `LEMMY_COMMENT_SYNC_INTERVAL` | Lemmy → Reddit interval (sec) | 600 |
| `DATA_DIR` | Data directory | `/opt/Reddit-Mirror-2-Lemmy/data` |
| `MIRROR_COMMENTS` | Enable comment mirroring | true |
| `MAX_POSTS_PER_RUN` | Limit per cycle | 5 |
| `POST_FETCH_LIMIT` | Post fetch limit | `all` |
| `REDDIT_BOT_USERNAME` | Prevents self-loop comments | optional |
| `REFRESH_INTERVAL` | Seconds between Reddit checks | 3600 |
| `MAX_IMAGE_BYTES` | Largest image/video to rehost (bytes) | 524288000 (500 MB) |
| `MEDIA_UPLOAD_TIMEOUT_SECS` | Wait for Lemmy to store/convert media; keep above pict-rs's processing time | 600 |
| `YT_DLP_TIMEOUT_SECS` | Max time to download one video | 600 |
| `ODYSEE_MAP` | `@channel:id=community` pairs, comma-separated | unset (Odysee off) |
| `ODYSEE_BACKFILL` | Mirror each new channel's whole history, oldest first | true |
| `ODYSEE_INTERVAL_SECS` | Seconds between Odysee checks | 3600 |
| `ODYSEE_POST_DELAY_SECS` | Pause between Odysee posts | 10 |

---

### 🧩 Development

To run components manually:
```bash
python3 background_worker.py
python3 mirror_worker.py
python3 lemmy_comment_sync.py
python3 reddit_comment_sync.py
python3 odysee_mirror.py --dry-run          # Odysee: preview
python3 repair_posts.py --dry-run           # repair tool: preview
cd dashboard && uvicorn main:app --port 8080  # dashboard
```

---

### 🪄 Legacy Version

The legacy JSON On-Way bridge (pre–SQLite) is archived here:
🔗 **[`legacy-json` branch](https://github.com/Stuck7hrottle/Reddit-Mirror-2-Lemmy/tree/legacy-json)**

The legacy SQLite One-Way bridge is archived here:
🔗 **[`legacy-sqlite` branch](https://github.com/Stuck7hrottle/Reddit-Mirror-2-Lemmy/tree/legacy-sqlite)**

---

### 🧾 License

MIT © 2025 — Developed by FOSSCAD contributors and the open-source community.
