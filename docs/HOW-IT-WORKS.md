# How Fanout works

This document explains the whole tool from end to end: where every number comes from, how it is stored and calculated, what each screen shows, and what to do when something goes wrong. For setup steps see [CHECKLIST.md](../CHECKLIST.md). For the API research and compliance reasoning see [RESEARCH.md](RESEARCH.md).

---

## 1. The big picture

```
 ┌──────────────────────┐     official Graph API      ┌────────────────────────────┐
 │  Meta / Instagram    │ ◀────────────────────────── │                            │
 │  30 professional     │  account insights per day   │   fanout sync  (daily)     │
 │  accounts            │  reel list + lifetime stats │                            │
 └──────────────────────┘                             │                            │
                                                      │        SQLite database     │
 ┌──────────────────────┐   PostHog endpoint (JSON)   │        data/fanout.db      │
 │  PostHog             │ ◀────────────────────────── │                            │
 │  visits/installs/day │                             │   fanout import-posthog    │
 └──────────────────────┘                             └─────────────┬──────────────┘
                                                                    │ SQL
 ┌──────────────────────┐   your spend (Settings/CSV)               ▼
 │  You                 │ ─────────────────────────▶  ┌────────────────────────────┐
 └──────────────────────┘                             │  fanout serve              │
                                                      │  JSON API + dashboard      │──▶ browser
                                                      └────────────────────────────┘
```

Fanout has three jobs, and they run independently:

1. **Collect.** Once a day, `sync` asks Meta for each account's daily numbers and each reel's running totals. After the channels, it calls a PostHog endpoint for bio-link visits, store clicks and installs per channel per day (`import-posthog` does only that part).
2. **Store.** Everything goes into one database: the SQLite file `data/fanout.db`, or Postgres when `DATABASE_URL` is set (section 9). Meta only keeps about 90 days of account data, so this file becomes your long-term history.
3. **Show.** `serve` runs a small web server. The browser asks it for JSON, and the page draws the charts and tables.

It is plain Python (standard library only) plus vanilla JavaScript. There are no frameworks and nothing to install.

---

## 2. The files

| File | What it does |
|---|---|
| `fanout/config.py` | Reads settings from `.env` and the environment. Every tunable lives here. |
| `fanout/db.py` | Creates the database tables and holds small helpers (key-value store, delete-an-account). |
| `fanout/meta_api.py` | Talks to Meta: builds requests, retries, reads errors, follows pages, handles the OAuth login and token refresh. |
| `fanout/sync.py` | The daily collector. Decides what to fetch for each account and writes it to the database. |
| `fanout/posthog.py` | Calls the PostHog endpoint for bio-link visits, store clicks and installs. |
| `fanout/attribution.py` | Maps UTM rows (from PostHog or a CSV) to channels and stores them in `installs_daily`. |
| `fanout/costs.py` | Adds spend entries and spreads each one across its days. |
| `fanout/digest.py` | Builds and sends the daily email (SMTP). |
| `fanout/analytics.py` | Every calculation behind the dashboard: totals, period comparisons, snapshot → daily gain. |
| `fanout/server.py` | The web server: JSON API endpoints, the Instagram login callback, and static files. |
| `fanout/demo.py` | Generates 30 simulated channels, labelled SIMULATED, so the dashboard can be explored with no accounts. |
| `fanout/__main__.py` | The `python3 -m fanout …` commands. |
| `fanout/web/` | The dashboard: `index.html`, `styles.css` (Fanout brand), `charts.js` (SVG charts), `app.js` (pages), plus `privacy.html`, `data-deletion.html` and `mark.svg`. |
| `tests/test_sync.py` | Offline tests that replay fake Meta and PostHog responses through the real code. |
| `deploy/com.fanout.sync.plist` | Runs the daily jobs on a Mac. The cron line for Linux is inside it. |

---

## 3. Connecting to Meta

### Two ways in
- **Instagram Login** (`api_host = 'instagram'`, `graph.instagram.com`). Each account logs in once:
  1. Settings › Connect sends the browser to `instagram.com/oauth/authorize` with your app ID, the two permissions `instagram_business_basic` and `instagram_business_manage_insights`, and a random **state** value.
  2. Instagram sends the browser back to `/auth/instagram/callback?code=…&state=…`. Fanout checks the state matches one it issued in the last 15 minutes, which blocks forged callbacks.
  3. The code is exchanged for a short-lived token (1 hour), which is immediately swapped for a **long-lived token (60 days)**.
  4. Fanout calls `/me` to learn the account ID and username, then saves the account and token.
  5. On every sync, any Instagram Login token within 20 days of expiry is refreshed through `refresh_access_token`, which gives another 60 days. As long as the sync runs at least every ~40 days, tokens never expire.
- **Facebook Login / system user** (`api_host = 'facebook'`, `graph.facebook.com`). `add-system-user <TOKEN>` calls `/me/accounts` to list every Page the token can see, takes each Page's linked `instagram_business_account`, and saves them all with that one token. System-user tokens don't expire.

Both routes return the same data shapes, so everything after this point is identical. The only difference is the base URL in `meta_api.Client`.

### How a request is made (`meta_api._request`)
- Every call is a plain HTTPS GET with the token as a query parameter.
- **Rate limits** (Meta error codes 4, 17, 32, 613 or HTTP 429) and **server errors** (5xx) are retried up to 3 times, waiting 5 s, 10 s and 20 s.
- Any other error becomes a `GraphError` carrying Meta's code and message. Code **190** means the token is invalid. That account is marked with the error and skipped until it's reconnected.
- Tokens are never written to logs. The server logs paths only.

---

## 4. The daily sync, step by step

`python3 -m fanout sync` runs `sync.run()`:

1. Writes a "running" row to `sync_log`.
2. Refreshes Instagram Login tokens that are close to expiry.
3. Picks every account where `active = 1`, that has a token, and isn't demo data, and **skips any channel already synced this report day** (see below).
4. Syncs **4 accounts in parallel** (a thread pool). Each account runs `sync_account()`, below.
5. Records the result (`ok`, `partial` or `failed`) with the number of API calls.

### Once a day per channel
Each channel syncs at most once per **report day** (Meta's day, `FANOUT_REPORT_TZ`, Pacific by default), because a new day of data only exists after Meta's midnight. The rule holds everywhere:
- **Sync now** on a channel page or a Settings row. After a sync the button shows **✓ Synced today** and is disabled; hovering it shows when the next sync is possible, in your local time.
- **Sync all channels** in Settings syncs only the channels that haven't synced today, and is disabled once all have.
- The daily scheduled job skips channels you already synced by hand that day.
- The server enforces it too: `POST /api/accounts/{id}/sync` answers 409 when the channel already synced today.
- A failed sync doesn't count, so you can retry it.

The only way around it is the command line, for repairs: `python3 -m fanout sync --force` (add `--full` to re-read the whole 88-day history, `--only @user` for one channel).

### `sync_account()` for one account

**a) Profile.** It reads username, name, picture, follower count and media count, and updates the `accounts` row.

**b) Daily account insights, one call per day.** For each day from 88 days ago up to yesterday:
- It skips days already stored, except the **last 3 days**, which are always re-read because Meta can revise them for up to 48 hours.
- It makes three calls for that day, with `since` = midnight and `until` = next midnight, Pacific time:
  1. `views, reach, accounts_engaged, total_interactions, profile_views, profile_links_taps, website_clicks` with `metric_type=total_value`.
  2. `views` with `breakdown=media_product_type`. The `REEL` part becomes **reel views**.
  3. `follows_and_unfollows` with `breakdown=follow_type`, which gives follows and unfollows.
- Why one call per day? `total_value` returns **one sum for the whole window**. Asking for 30 days at once would return a single number, not 30.
- Today is never fetched, because it isn't over yet.

**c) Follower count.** `follower_count` is only available as a daily `time_series` for the last 30 days, and only for accounts with 100+ followers. Each value's `end_time` marks the end of its day, so it's stored against the previous day. Failures here are ignored on purpose.

**d) Reel list.** It walks the account's media list newest-first, 50 per page, until posts are older than 180 days (`FANOUT_REEL_WEEKLY_DAYS`). Only items with `media_product_type = REELS` are kept. Each reel's post time is converted to a Pacific-time **posted date**.

**e) Reel snapshots.** For each reel, it decides whether to read its insights today:

| Reel age | Snapshot |
|---|---|
| 0–45 days (`FANOUT_REEL_DAILY_DAYS`) | every day |
| 46–180 days | once a week |
| over 180 days | never again (history kept) |

A snapshot stores the reel's **lifetime totals at that moment**: `views, reach, likes, comments, saved, shares, total_interactions, ig_reels_avg_watch_time, ig_reels_video_view_total_time`. At most one snapshot per reel per day is taken, so running sync twice in a day doesn't double count.

**f)** It marks the account `last_synced_at`, or stores the error in `last_error`. One failing account never stops the others.

### Learning which metrics Meta accepts
Meta labels some metrics "in development", and some don't exist for one login type. If Meta rejects a request with error **100** (invalid parameter), Fanout:
1. retries the same metrics **one at a time**,
2. remembers each one Meta rejects in the `kv` table (key `unsupported:user:instagram`, `unsupported:reel:facebook` and so on),
3. never asks for those again on that host.

So a new Graph API version that drops a metric costs a few extra calls once, and then the sync carries on with the rest. To try a forgotten metric again, delete its `kv` row.

### API budget
- First sync: about 88 × 3 = 264 calls per account, plus a few media pages.
- Each day after that: about 3 × 4 recent days = 12 calls, plus 1 call per reel under 45 days old and roughly 1/7 of the reels aged 45–180 days.
- Meta's limit is 4800 × (accounts reached in the last 24 h) per account per day. A posting account uses well under 1% of it.

---

## 5. Turning lifetime totals into daily views (the key idea)

Meta tells you a reel has **12,400 views in total**. It never tells you how many of those came on Tuesday. Fanout works that out by reading the total every day and subtracting.

`analytics.reel_daily_views()`:

- A snapshot taken on day **D** (the sync runs early morning) is treated as the total **at the end of day D−1**.
- The gain between two snapshots is assigned to the days in between:

```
snapshot 3 Dec: 1,000 views      → (first snapshot, reel posted 2 Dec) → 2 Dec gets 1,000
snapshot 4 Dec: 1,600 views      → 3 Dec gets 600
snapshot 5 Dec: 1,900 views      → 4 Dec gets 300
snapshot 12 Dec: 2,600 views     → 700 over 7 days → 5–11 Dec get 100 each
```

- **Gaps** (weekly snapshots, or a missed day) are spread **evenly** across the gap.
- **First snapshot:** if it was taken within 3 days of posting, its whole total is spread from the posting day up to the day before the snapshot. If the reel was already older when Fanout first saw it, that first total is only a **baseline**. Its earlier views can't be placed on any day, so they aren't. This is why per-reel daily history begins on your first sync.
- A total that goes *down* (Meta occasionally corrects numbers) counts as 0 gain, never negative.

The same deltas, summed per day across a channel's reels, give the channel page's per-reel daily numbers. The **Reel views** line in the charts instead comes straight from Meta's account-level `views` with the `REEL` breakdown, which is exact per day. The two should agree closely.

---

## 6. Bio-link visits and installs from PostHog

Each PostHog project (one per app) holds a saved query exposed as an endpoint, `instagram_bio_link_daily`, materialised and refreshed every 6 hours:

```sql
SELECT toDate(toTimeZone(timestamp, 'America/Los_Angeles')) AS date,
       replaceRegexpAll(lower(trim(toString(properties.utm_campaign))), '/+$', '') AS utm_campaign,
       uniqIf(person_id, event = '$pageview') AS bio_visits,
       uniqIf(person_id, event IN ('w2a_store_click', 'app_download_clicked_from_web')) AS store_clicks,
       -- an install counts only when the app matched it to the link
       uniqIf(person_id, event = 'app_first_open_attributed'
              AND (coalesce(toString(properties.w2a_id), '') != ''
                   OR coalesce(toString(properties.install_referrer), '') != '')) AS installs
FROM events
WHERE timestamp >= now() - INTERVAL 120 DAY
  AND event IN ('$pageview', 'w2a_store_click', 'app_download_clicked_from_web',
                'app_first_open_attributed')
  AND properties.utm_source = 'instagram'
  AND properties.utm_content = 'link_in_bio'
  AND properties.utm_campaign IS NOT NULL
GROUP BY date, utm_campaign
ORDER BY date, utm_campaign
LIMIT 50000
```

Each number is unique people per day, so a person who visits on two days counts on both. Edit the event lists if your apps name these events differently.

**What counts as an install.** `app_first_open_attributed` fires on the app's first open and carries the link's UTM tags. It counts only when one of two attribution keys is present, which are the source of truth:

- `w2a_id` on iOS: a web-to-app ID the bio-link page hands to the app.
- `install_referrer` on Android: the Google Play install referrer.

A first open with neither key is not counted. Every app's endpoint uses this same install rule. Only the store-click event name differs per app (for example `download_app_clicked` or `download_button_clicked`), so an app that does not send `app_first_open_attributed` yet shows 0 downloads until it does.

`posthog.import_posthog()`, run at the end of every full `sync`:

1. For each project in `POSTHOG_PROJECTS`, `POST {POSTHOG_HOST}/api/projects/{id}/endpoints/{POSTHOG_ENDPOINT}/run` (with `?version=N` when pinned) and header `Authorization: Bearer <personal API key>`. The key needs only the `endpoint:read` scope. Only these aggregate rows leave PostHog; no events or person data do.
2. All projects' rows go to `attribution.ingest()`, which reads `date`, `utm_campaign`, `bio_visits` (stored as `clicks`), `store_clicks` and `installs`.
3. **Matching to a channel:** the UTM value is lower-cased and stripped of `@`, spaces and a trailing `/`, then compared with every account's **UTM key** (defaulting to its username).
   - Match: added to `installs_daily` for that account and date. Several rows for the same channel and day (for example from two projects) are **summed**.
   - No match: totalled into `installs_unmapped`, which Settings lists for you to assign.
4. Each import **overwrites** a channel-day with the latest figure, so re-importing is always safe. A project that fails is logged and the others still import.

The join with Instagram data happens only at **channel × day** level. No person-level data from either side is ever combined.

A CSV with the same columns (`date, utm_campaign, installs`, optionally `bio_visits, store_clicks, revenue`) works the same way: `python3 -m fanout import-installs file.csv`.

---

## 7. Spend, CPM and CPI

- A spend entry is an amount over a date range. `costs.add()` divides it evenly across those days (for example $600 over 30 days is $20 a day), so any date range in the dashboard picks up the right share.
- **CPM** = spend ÷ views × 1,000. **CPI** = spend ÷ installs.
- With no spend in the period, both show "—" rather than a misleading $0.
- Meta has no CPM for organic reels. These are *your* effective costs.

---

## 8. Every number on the dashboard

The date range buttons (7/14/30/60/90 days) end **yesterday** (Pacific time), because today isn't complete yet. "vs prior" compares with the same number of days immediately before.

### Downloads, average views per post and high performers
- **Downloads** are attributed app installs from PostHog (`installs_daily.installs`): people who opened the app for the first time with a bio-link UTM attribution. Internally the column is still called `installs`.
- **Average views per post** is the mean lifetime views, as of the latest snapshot, of the reels posted in the selected period. Recent reels are still growing, so the latest days pull it down a little.
- A **high performer** is a reel posted in the period whose lifetime views are at least **2×** its channel's median, and at least 1,000. The median uses that channel's reels from the last 90 days that are at least 3 days old, and needs 5 of them. The thresholds are `HIGH_FACTOR`, `HIGH_MIN`, `BASELINE_DAYS`, `SETTLED_AGE` and `MIN_BASELINE_REELS` in `analytics.py`.

### The daily email
`python3 -m fanout digest` (run after the sync by `deploy/com.fanout.sync.plist`) emails the latest day Meta has finished counting (today minus 3 days, Pacific), compared with the 7 days before it: totals, a row per channel (views, downloads, bio visits, reels, average views per post over 7 days) and the high performers of the last 7 days. It sends once per report day (`--force` to resend) over SMTP (`FANOUT_SMTP_HOST`, `_PORT`, `_USER`, `_PASSWORD`, `FANOUT_MAIL_FROM`, `FANOUT_DIGEST_TO`). If no channel has synced for 30 hours, the email says so at the top. `--preview file.html` writes it without sending.

### Filters: App, Channel and date range
The filter bar under each page title holds three controls: **App**, **Channel** and the date range (7–90 days). The left sidebar holds navigation (Overview, Reels, Settings) and the light/dark switch. On narrow screens the sidebar becomes a strip across the top.

Each channel can belong to one **app**, the mobile app it drives installs to. You set this in Settings. The **App** filter limits the Overview and Reels pages:

- **All apps**: every channel. It adds an **Apps** table that sums each app's channels (views, Δ views, installs, Δ installs, installs per 1K views, CPI, reels). The heatmap is **grouped by app**: apps are ordered by their total, and channels are sorted inside each app. The leaderboard gets an **App** column.
- **One app**: only that app's channels. Every tile, chart, heatmap row and leaderboard row is limited to them.
- **No app**: channels not assigned yet. This option only appears when some exist.

The **Channel** filter lists the channels of the selected app (grouped by app when showing all apps). On the Overview it opens that channel's page; on the Reels page it narrows the table to that channel. **All channels** goes back. Opening a channel that belongs to another app switches the App filter to match.

Every KPI card shows the period's total, the change against the previous period of the same length, and a sparkline of each day. Hover the **i** for what the number means.

The app choice is remembered in the browser. Clicking an app's name anywhere (Apps table, heatmap group header, leaderboard, channel page) opens that app. Installs are still matched to channels by UTM key, so an app's installs are the sum of its channels' installs.

### Overview
| Item | How it's calculated |
|---|---|
| **Views** (hero tile) | Sum of Meta's daily account `views` for all channels in the range. This counts every surface: reels, posts and stories. |
| **Reel views** | Sum of daily `views` with the `REEL` breakdown. |
| **Installs** | Sum of `installs_daily` from PostHog (attributed app installs). |
| **Installs / 1K views** | installs ÷ views × 1,000. Your content-to-install conversion. |
| **CPM / CPI** | See section 7. A down arrow is shown as good for these. |
| **Reels posted** | Count of reels whose posted date falls in the range. |
| **Net followers** | follows − unfollows per day (or Meta's `follower_count` where that's all there is). |
| **Daily views chart** | All views (filled) and reel views (line) per day. Grey dots under the axis mark days reels were posted, and bigger dots mean more reels. |
| **Daily installs chart** | Installs per day. Hover shows installs per 1K views for that day. |
| **Top reels** | The 8 reels with the most **views gained inside the range** across the selected app's channels (section 5), wherever they were posted, so an older reel still picking up views can rank. Each card shows the cover (`thumbnail_url`), views this period, caption, channel, posted date and lifetime views. The cover opens the reel on Instagram (`permalink`). Meta's cover links expire. The sync refreshes them for reels from the last `FANOUT_REEL_WEEKLY_DAYS` days, and a cover that no longer loads shows a plain placeholder. |
| **Daily pulse (heatmap)** | One row per channel, one square per day. The metric can be Views, Reel views, Installs or Installs/1K views. **vs own range** shades each row against that channel's own best day, so a small channel's good day still stands out. **across channels** uses one scale for all. A small bar under a square means a reel was posted that day. **Sort: momentum** puts channels whose second half of the range beat the first half at the top. |
| **Leaderboard** | Per channel: followers, views, Δ views vs prior, a daily sparkline, reels posted, reel views per reel, installs, installs per 1K views, CPM, CPI, net followers, and the top reel posted in the range (highest latest lifetime views). Click any column to sort and any row to open the channel. |

### Channel page
KPI tiles for that channel, the same daily charts, **bio link visits** (people who opened the bio link, from PostHog, with store-button taps as a second line; otherwise Meta's `website_clicks`, labelled "Bio link taps (Meta)". Meta's count is often near zero even when the profile has a bio link, and its `profile_links_taps` only counts the call, email, address and text buttons, so Fanout no longer adds it in), a **Top reels** strip for that channel (same ranking as on the Overview), and the reel table:
- **Views (lifetime)**: the latest snapshot's total.
- **Views this period**: the sum of that reel's daily gains inside the selected range (section 5).
- **Day-1 views**: gain on its posting day. This is the quickest read on whether a hook worked.
- **Avg watch**: Meta's `ig_reels_avg_watch_time`.
- **Engagement / reach**: total interactions ÷ reach.
- Click a reel to see a bar chart of its views gained per day.

### Reels page
Every reel posted in the range across all channels, filterable by channel and sortable by any column. It adds a **First 3 days** column (views gained in the first three days) for spotting reels that start strong.

### Settings
Connection instructions, accounts (UTM key, token days left, last sync, errors, pause, delete data), Sync / Full re-sync / Import buttons with a live log, unmapped UTM values, spend entry, the last 15 runs, demo data controls, and links to the compliance pages.

---

## 9. The database

Fanout stores everything in one of two places:

- **SQLite** (default): the file `data/fanout.db`, readable only by its owner.
- **Postgres** (for example Supabase), when `DATABASE_URL` is set. Tables live in their own schema, `fanout` by default (`FANOUT_DB_SCHEMA`), so they stay out of Supabase's API-exposed `public` schema. Install the driver with `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt` and run Fanout with `.venv/bin/python`. Copy an existing SQLite file across once with `.venv/bin/python -m fanout migrate-to-postgres`; it only reads the SQLite file and checks every table's row count afterwards.

The same SQL runs on both: `db.connect()` returns a small wrapper for Postgres that turns `?` into `%s` and gives rows that behave like `sqlite3.Row`. Write new queries with `?` placeholders, `ON CONFLICT … DO UPDATE` upserts and `RETURNING id`, which both databases accept.

**Meta access tokens never go to Postgres.** With `DATABASE_URL` set they live in `data/tokens.db` on the machine that syncs (`tokens.py`), and `accounts.has_token` records that a channel is connected. A hosted dashboard reading the same Postgres can show everything but cannot call Meta.

`data/fanout.db`, created on first run with owner-only permissions (it holds tokens).

| Table | One row per | Key columns |
|---|---|---|
| `apps` | A mobile app the channels promote | id, name, is_demo |
| `accounts` | Instagram account | id, username, api_host, access_token, token_expires_at, utm_key, active, is_demo, last_synced_at, last_error, app_id (→ apps, set to NULL if the app is deleted) |
| `account_daily` | account × day | views, reel_views, reach, accounts_engaged, total_interactions, profile_views, profile_links_taps, website_clicks, follows, unfollows, follower_count |
| `reels` | reel | account_id, permalink, caption (first 500 chars), thumbnail_url, posted_at, posted_date, last_snapshot_date |
| `reel_snapshots` | reel × snapshot day | lifetime views, reach, likes, comments, saved, shares, total_interactions, avg/total watch time |
| `installs_daily` | account × day | installs, clicks, revenue |
| `installs_unmapped` | unknown UTM value | installs total, last seen |
| `costs` | account × day | amount (already spread), note |
| `sync_log` | run | kind, status, detail, api_calls |
| `kv` | setting | learned unsupported metrics |

Deleting an account (Settings › Delete data, or `forget`) removes its row, and every related row goes with it automatically (foreign keys with `ON DELETE CASCADE`).

You can query it directly: `sqlite3 data/fanout.db "SELECT date, views FROM account_daily WHERE account_id = '…' ORDER BY date DESC LIMIT 7"`.

---

## 10. The web server and its API

`python3 -m fanout serve` listens on `127.0.0.1:8787` by default (set `FANOUT_HOST` / `FANOUT_PORT`). If `FANOUT_DASHBOARD_PASSWORD` is set, Fanout shows a **sign-in page** (`/login`) and everything except `/login`, `/privacy` and `/data-deletion` needs a session:
- Signing in sets an `HttpOnly`, `SameSite=Lax` cookie (`Secure` over https) holding a random token. The `sessions` table stores only its SHA-256, so a copy of the database can't be used to sign in.
- Sessions last 30 days. **Sign out** in the sidebar ends one; changing the password ends all of them.
- Wrong passwords are rate-limited: 8 per client per 15 minutes, 40 overall.
- Every POST must come from Fanout's own pages (an `Origin` check), so other sites can't trigger syncs or deletions in a signed-in browser.
- Unknown pages redirect to the sign-in page and back afterwards; API calls get a JSON 401, and the dashboard returns to the sign-in page by itself.

| Method & path | Returns / does |
|---|---|
| `GET /api/overview?days=30&app=all` | Channels' daily arrays for the range and the prior range, used by the whole Overview page. `app` is `all`, `none` or an app id. The response also lists the apps |
| `GET /api/apps` | Apps with their channel counts, plus how many channels have no app |
| `POST /api/apps` `{name}` | Create an app |
| `POST /api/apps/{id}/update` `{name}` | Rename an app |
| `POST /api/apps/{id}/delete` | Delete an app (its channels stay, with no app) |
| `GET /api/channel/{id}?days=30` | One channel's daily series and reel table |
| `GET /api/reel/{id}` | One reel's snapshots and daily gains |
| `GET /api/reels?days=30&app=all` | All reels posted in the range, optionally for one app |
| `GET /api/settings` | Accounts (no tokens), unmapped UTMs, run log, config flags |
| `POST /api/sync` `{full}` | Starts a background sync (one job at a time) |
| `POST /api/import/posthog` | Starts a background PostHog import |
| `GET /api/job` | Live log of the running job |
| `POST /api/accounts/{id}/sync` | Sync one channel now. 409 if it already synced today, it's paused, or another job is running |
| `POST /api/accounts/{id}/update` `{utm_key, active, app_id}` | Edit mapping, pause, or move the channel to an app (`app_id: null` = no app) |
| `POST /api/accounts/{id}/forget` | Delete all data for the account |
| `POST /api/costs` `{account_id, amount, start, end, note}` | Add spend |
| `POST /api/unmapped/assign` `{utm_value, account_id}` | Map a UTM value to a channel |
| `POST /api/demo` `{clear}` | Load or remove demo data |
| `GET /connect/instagram`, `GET /auth/instagram/callback` | Instagram Login (section 3) |

**Demo vs real:** if any real (non-demo) account exists, the pages show real accounts only. Otherwise they show demo accounts, with the SIMULATED banner. Add `?demo=1` or `?demo=0` to an API call to force either.

The front end (`app.js`) is a small router on the URL hash (`#/overview`, `#/channel/<id>`, `#/reels`, `#/settings`). `charts.js` draws SVG line, area and bar charts with a hover crosshair and tooltip, plus sparklines, with no chart library. Your chosen range, heatmap mode and theme are remembered in the browser's localStorage.

---

## 11. Design system

The look comes from the Fanout logo design:
- **Colors:** accent indigo `#4338FF`, ink navy `#0E1330`, paper `#F6F7FB`, muted `#4A5072` (light) / `#B7BBD6` (dark). The top bar is the dark lockup.
- **Type:** Space Grotesk (wordmark, headings, big numbers, tight letter-spacing) and Inter (body), with uppercase spaced labels echoing the tagline.
- **Chart colors:** views indigo, installs orange `#F2622E`, reel views teal `#0F9D7A`, each with a brighter dark-mode step. Both sets were run through a colorblind-safety check and pass. The heatmap uses one indigo ramp, light to dark (reversed in dark mode). Up/down changes always show an arrow ▲▼ as well as color.
- Light and dark themes: the button in the top bar switches between them, and the default follows your system.

---

## 12. Security and privacy, in short

- Read-only permissions. Fanout can't post, comment or change anything on Instagram.
- Tokens live only in the database file (chmod 600). They are never sent to the browser and never logged.
- It binds to localhost by default. Expose it only through HTTPS plus SSO, VPN or the dashboard password.
- No viewer, follower or commenter data is collected. Everything is aggregate.
- Per-account deletion is one click, and the privacy and deletion pages are built in.

---

## 13. Limits to know about

- **Per-reel daily history starts at your first sync.** Meta has no daily per-reel data to backfill.
- **Account history before the first sync is limited to about 88 days** (Meta's retention). Follower counts go back only 30 days.
- **Numbers for the last ~2 days can still change.** Fanout re-reads them, so yesterday's figure may grow slightly overnight.
- **Days are Pacific time** to match Meta. The PostHog endpoint groups by Pacific day too (`toTimeZone(timestamp, 'America/Los_Angeles')`). Change both if you change `FANOUT_REPORT_TZ`.
- **Under-100-follower accounts** don't get some metrics.
- **CPM is your own spend-based figure,** not a Meta ad metric.

---

## 14. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `Invalid OAuth access token` / code 190 | Token revoked, expired, or the account removed the app | Reconnect it (Route A) or generate a new system-user token and rerun `add-system-user` (Route B) |
| `(#10) Application does not have permission` | Account isn't a tester / not assigned to the system user, or a permission wasn't granted | Redo checklist 2.7A–2.8A or 2.6B–2.7B |
| `Login expired or state mismatch` | Took more than 15 minutes, or the callback was opened twice | Click Connect again |
| Redirect URI error on the Instagram page | `IG_REDIRECT_URI` doesn't exactly match the app's setting | Make them identical, https and no trailing slash |
| Account shows views but no reel views | Meta rejected the `media_product_type` breakdown for that account | Fanout leaves reel views blank and carries on. Per-reel numbers from snapshots still work |
| Follower count blank | Account under 100 followers, or older than 30 days | Expected |
| Installs all in *UTM values with no channel* | UTM keys don't match the `utm_campaign` values in PostHog | Set each channel's UTM key in Settings, then re-import |
| PostHog `HTTP 401/403` | API key wrong, or missing the `endpoint:read` scope or the project | Check the key's scopes and projects |
| PostHog `HTTP 404` | Endpoint name or project ID wrong, or the endpoint is inactive | Check `POSTHOG_PROJECTS` and `POSTHOG_ENDPOINT` |
| A reel has no daily curve | Fewer than 2 snapshots yet | Wait for the next daily sync |
| Sync slow on first run | Backfilling 88 days × 30 accounts | Normal, one time only |
| Rate-limit retries in the log | Very small accounts get a small budget | Fanout backs off and retries. Lower parallelism by calling `sync.run(workers=2)` if it persists |

Run the offline tests any time with `python3 -m unittest discover tests`.

---

## 15. Extending it

- **Another metric:** add it to `ACCOUNT_METRICS` or `REEL_METRICS` in `sync.py`, add a column in `db.py` (or an `ALTER TABLE`), and surface it in `analytics.py` and `app.js`.
- **Real ad CPM:** if you boost reels, add a Marketing API pull (`ads_read`) of spend and impressions per ad account, and write it to `costs`.
- **Postgres or a hosted DB:** `db.py` is the only file that opens connections. The SQL is plain and portable apart from `ON CONFLICT` upserts, which Postgres also supports.
- **Alerts:** a cron job that queries `account_daily` for drops (for example views −50% vs the 7-day average) and posts to Slack.
