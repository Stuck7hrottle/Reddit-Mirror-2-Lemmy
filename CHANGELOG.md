# Changelog

## [Unreleased]

### Fixed
- Comments mirrored together with posts could be posted by the post account instead of the comment account. The post worker read `LEMMY_USER_COMMENTS` / `LEMMY_PASS_COMMENTS` while the comment syncs read `LEMMY_COMMENT_USER` / `LEMMY_COMMENT_PASS`; every part now accepts both names, in the same order. The worker's saved Lemmy login now records which account it belongs to and is only reused for that account, so a login saved for the post account isn't used for comments
- New Reddit posts stopped being found in some subreddits: Reddit returns empty listings, with no error, to app-only API logins for subreddits it age-gates, even ones not marked NSFW. The bridge's Reddit API calls now log in as the bridge account (`REDDIT_USERNAME` / `REDDIT_PASSWORD`) through the new `reddit_auth.py`, falling back to an app-only login with one warning if that fails. The login is reused until it expires instead of being requested for every subreddit and post
- Reddit comment sync no longer blacklists every post when Reddit refuses the whole server (an IP block such as "blocked by network security", a suspended account, or bad credentials). Each cycle first checks that Reddit answers for the bot account; if it doesn't, it logs one line saying why and skips the cycle. A 403 on a single post re-checks Reddit before that post is ignored
- The "Reddit is not reachable" line shows under Problems on the dashboard's Logs page
- The comment sync log no longer prints one "Permanently ignoring previously skipped post" line per ignored post every cycle; it prints a count instead, and warns when every active post is ignored

### Changed
- README: a warning under Requirements on avoiding Reddit blocks (dedicated bot accounts, the [App] label, user agent format, request volume, checking the server IP first); `SYNC_WINDOW_DAYS` and the user agent settings added to the configuration table
- `examples/.env`: user agents in Reddit's `platform:app:version (by /u/name)` format, and lighter comment sync defaults for new installs (`SYNC_WINDOW_DAYS=7`, `REDDIT_COMMENT_SYNC_INTERVAL=1800`). Existing `.env` files and the code defaults are unchanged

### Added
- `python3 reddit_comment_sync.py --unignore-since 'YYYY-MM-DD HH:MM'` (UTC) clears posts ignored at or after that time, e.g. after a Reddit block, so their comments are retried

## [3.0.0] - 2026-11-01

### Upgrading from 2.x
- **Dashboard port:** the example compose file now binds the dashboard to `127.0.0.1:8080` only. If you reached it directly on the server's public IP, put it behind nginx (see `examples/nginx.conf`) or use an SSH tunnel
- **Dashboard login:** the example nginx config now requires HTTP basic auth and belongs in your HTTPS server block. Create the password file first: `sudo htpasswd -c /etc/nginx/.dashboard_htpasswd yourusername`
- **New optional service:** add the `odysee-mirror` service from `examples/docker-compose.yml` if you want Odysee mirroring; it stays idle until `ODYSEE_MAP` is set
- **Backups and log rotation** are opt-in: see "Backups and Logs" in the README to install `contrib/backup.sh`, `contrib/logrotate.conf` and `contrib/cron.d-reddit-mirror`
- Rebuild the containers after pulling (`docker compose up -d --build`) so the Reddit video download fix and new ffmpeg flags take effect

### Changed
- README brought up to date: Odysee in the overview, architecture, features, `.env` setup and configuration table; correct refresh interval (hourly); database/log layout; today's media settings; dashboard and tool run commands
- odysee_mirror.py idles instead of exiting when `ODYSEE_MAP` isn't set, so the example compose service can't restart-loop

### Changed
- Dashboard shows the Odysee mirror as a worker (with restart/stop/rebuild) when its container exists, and leaves it out otherwise. Odysee posts count in the activity strip, totals ("including N from Odysee") and last-post time; its "Posted" lines are filed under Mirrored on the Logs page

### Added
- `odysee_mirror.py`: mirrors Odysee channels into Lemmy communities as link posts (title, Odysee link and thumbnail, description, credit line). Reads Odysee's API, so a channel's whole history can be backfilled oldest first; then checks for new uploads. Dry-run and `--limit` modes; its own records, separate from Reddit's
- `core/models.py` (shared post/comment format, from the multi-source-bridge branch) and `sources/odysee.py`, the first non-Reddit source

### Fixed
- repair_posts.py stopped silently partway through a long run: any Reddit error (or the access token expiring) ended it. It now renews the token before it expires and on 401, waits out 429/5xx/connection errors, treats a single post's 403/404 as gone, pauses 5 then 15 minutes if Reddit is down before stopping cleanly, and carries on past an unexpected error on one post (reported, and retried on the next run). Any fatal error is written to bridge.log. `touch data/repair.stop` stops a background run cleanly
- Direct v.redd.it downloads failed on ffmpeg 7.1+: Reddit's audio segments are named .aac but contain MPEG-TS, which newer ffmpeg rejects ("mismatches allowed extensions"). ffmpeg is now told to accept them (`-extension_picky 0`, retried without on older ffmpeg)
- Reddit videos failed to download: Reddit now blocks yt-dlp's reddit.com lookups from servers ("403 Blocked", then "Account authentication is required"). Videos are now saved directly from Reddit's video CDN (v.redd.it HLS playlist, video and sound) with ffmpeg; yt-dlp remains a fallback
- repair_posts.py no longer edits a title-only post when all it could add is a link back to the Reddit video
- repair_posts.py now starts from the post as it is on Lemmy: titles are never changed, text saved before a Reddit post was deleted or removed is kept, `[deleted]`/`[removed]` placeholders are never copied, and posts edited since the candidate list was made are left alone
- repair_posts.py treated 3 in 4 posts as deleted from Reddit: /by_id returns only 25 posts per request. It now asks for 25 at a time and re-checks any post a batch leaves out
- Log rotation uses numbered files (bridge.log.1, .2…) so rotating twice in one day can't fail

### Added
- `contrib/backup.sh`: nightly consistent backup of jobs.db, media cache and .env, kept 14 days
- `contrib/logrotate.conf` and `contrib/cron.d-reddit-mirror` to install log rotation and the backup schedule
- README section on installing backups and restoring one
- `repair_posts.py`: fixes old posts that lost their link or whose video fell back to a link, editing only posts that gain something. Dry-run mode, resumable, fetches Reddit 25 posts per request

### Fixed
- Link posts (news articles and other web pages) arrived on Lemmy with only a title: the link was dropped. The link is now the post's URL, so Lemmy shows its preview
- YouTube/Rumble/etc. links are now the post's URL instead of a "[Video]" line in the body, so Lemmy shows a thumbnail and player
- If Lemmy refuses a link, the post is created with the link in the body instead of failing
- Post and media activity is now written to bridge.log, so it shows on the dashboard's Logs page

### Changed
- Upload and video-download timeouts default to 600 seconds so long videos aren't re-uploaded while pict-rs transcodes them
- README documents how media is handled and how to allow longer videos in pict-rs

### Fixed
- Dashboard showed 0 posts mirrored per hour: the post worker only prints to its console, never to bridge.log. Hourly activity and "last post/comment" now come from the database's created_at timestamps
- Hour labels and "Updated at" now show in the viewer's own time zone instead of the server's UTC

### Dashboard redesign
- New look: drafting-paper theme with automatic dark mode, readable on phones
- Overview leads with a plain status ("Mirroring normally", "Quiet for 3 hours", "1 worker stopped")
- 24-hour activity strip: posts and comments mirrored per hour, read from bridge.log
- Totals now come from the posts and comments tables; adds last 24 hours, queue, errors and uptime
- Uptime is how long the workers have been running (was based on the data folder's timestamp)
- Workers show plain-language names, how long they've been up or when they stopped/crashed, and CPU/memory bars
- Worker stats are fetched in parallel, so the list loads in about a second instead of four or more
- Logs page: filter box, Everything/Mirrored/Problems views, follows new lines until you scroll up
- No external CSS/JS libraries (Tailwind, Chart.js, htmx removed); Tailwind's stylesheet had never loaded
- Removed the "Videos uploaded" count, which read a log message nothing writes

### Security
- Dashboard can only start/stop/restart/build the four mirror workers, not any container on the host
- Dashboard control requests require a custom header, blocking cross-site (CSRF) requests from other web pages
- Example nginx config now requires a login by default and must sit in the HTTPS block
- Example compose files bind the dashboard to 127.0.0.1 only
- Added `.gitignore` so `.env`, data, tokens and logs can't be committed by accident

### Fixed
- Dashboard crashed with "Internal Server Error" on Starlette 1.x (new `TemplateResponse` signature)
- "View Logs", "JSON Metrics" and auto-refreshing stats pointed at paths outside `/dashboard/`
- Live log stream moved to `/dashboard/ws/logs` so nginx proxies it; it now shows recent history on connect and survives log rotation
- Build button never worked (its route was shadowed); it now rebuilds and starts the worker
- Worker CPU % always showed 0 on cgroup v2 hosts
- Toggle Sync no longer reorders `.env`

### Changed
- Dashboard dependencies are pinned
- Example dashboard service no longer runs with `--reload`

## [1.4.0] - 2025-10-12
### Added
- Full gallery/media embedding support
- `--update-existing` rewritten for jobs.db
- Improved retry logic & rate limiting
- Updated Docker Compose example

### Fixed
- Images not appearing in mirrored galleries
- Empty `post_map.json` errors on update
