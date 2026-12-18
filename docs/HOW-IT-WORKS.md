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
 ┌──────────────────────┐   Metabase card API (JSON)  │        data/fanout.db      │
 │  Metabase            │ ◀────────────────────────── │                            │
 │  installs by UTM/day │                             │   fanout import-metabase   │
 └──────────────────────┘                             └─────────────┬──────────────┘
                                                                    │ SQL
 ┌──────────────────────┐   your spend (Settings/CSV)               ▼
 │  You                 │ ─────────────────────────▶  ┌────────────────────────────┐
 └──────────────────────┘                             │  fanout serve              │
                                                      │  JSON API + dashboard      │──▶ browser
                                                      └────────────────────────────┘
```

Fanout has three jobs, and they run independently:

1. **Collect.** Once a day, `sync` asks Meta for each account's daily numbers and each reel's running totals. `import-metabase` pulls installs per channel per day.
2. **Store.** Everything goes into one SQLite file, `data/fanout.db`. Meta only keeps about 90 days of account data, so this file becomes your long-term history.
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
| `fanout/metabase.py` | Imports installs from a Metabase saved question (or a CSV) and maps UTM values to channels. |
| `fanout/costs.py` | Adds spend entries and spreads each one across its days. |
| `fanout/analytics.py` | Every calculation behind the dashboard: totals, period comparisons, snapshot → daily gain. |
| `fanout/server.py` | The web server: JSON API endpoints, the Instagram login callback, and static files. |
| `fanout/demo.py` | Generates 30 simulated channels, labelled SIMULATED, so the dashboard can be explored with no accounts. |
| `fanout/__main__.py` | The `python3 -m fanout …` commands. |
| `fanout/web/` | The dashboard: `index.html`, `styles.css` (Fanout brand), `charts.js` (SVG charts), `app.js` (pages), plus `privacy.html`, `data-deletion.html` and `mark.svg`. |
| `tests/test_sync.py` | Offline tests that replay fake Meta and Metabase responses through the real code. |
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

## 6. Installs from Metabase

`metabase.import_metabase()`:

1. `POST {METABASE_URL}/api/card/{METABASE_CARD_ID}/query/json` with header `X-API-Key`. Metabase runs your saved question and returns its rows as JSON.
2. For each row, it reads the date (`METABASE_DATE_COL`, which accepts `2026-12-01`, `2026-12-01T00:00:00Z`, `12/01/2026` and similar), the UTM value (`METABASE_KEY_COL`) and installs (`METABASE_INSTALLS_COL`), plus optional clicks and revenue.
3. **Matching to a channel:** the UTM value is lower-cased and stripped of `@` and spaces, then compared with every account's **UTM key** (defaulting to its username).
   - Match: added to `installs_daily` for that account and date. Several rows for the same channel and day (for example two campaigns) are **summed**.
   - No match: totalled into `installs_unmapped`, which Settings lists for you to assign.
4. Each import **overwrites** a channel-day with the latest figure, so re-importing is always safe.

The join with Instagram data happens only at **channel × day** level. No person-level data from either side is ever combined.

A CSV with the same columns works the same way: `python3 -m fanout import-installs file.csv`.

---

## 7. Spend, CPM and CPI

- A spend entry is an amount over a date range. `costs.add()` divides it evenly across those days (for example $600 over 30 days is $20 a day), so any date range in the dashboard picks up the right share.
- **CPM** = spend ÷ views × 1,000. **CPI** = spend ÷ installs.
- With no spend in the period, both show "—" rather than a misleading $0.
- Meta has no CPM for organic reels. These are *your* effective costs.

---

## 8. Every number on the dashboard

The date range buttons (7/14/30/60/90 days) end **yesterday** (Pacific time), because today isn't complete yet. "vs prior" compares with the same number of days immediately before.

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
| **Installs** | Sum of `installs_daily` from Metabase. |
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
KPI tiles for that channel, the same daily charts, **bio link clicks** (your own UTM clicks from Metabase when `METABASE_CLICKS_COL` is set; otherwise Meta's `website_clicks`, labelled "Bio link taps (Meta)". Meta's count is often near zero even when the profile has a bio link, and its `profile_links_taps` only counts the call, email, address and text buttons, so Fanout no longer adds it in), a **Top reels** strip for that channel (same ranking as on the Overview), and the reel table:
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

`python3 -m fanout serve` listens on `127.0.0.1:8787` by default (set `FANOUT_HOST` / `FANOUT_PORT`). If `FANOUT_DASHBOARD_PASSWORD` is set, every request except `/privacy` and `/data-deletion` needs HTTP basic auth (any username, that password).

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
| `POST /api/import/metabase` | Starts a background import |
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
- **Days are Pacific time** to match Meta. If Metabase counts installs in another timezone, daily comparisons can be shifted by a few hours.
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
| Installs all in *UTM values with no channel* | UTM keys don't match Metabase's values | Set each channel's UTM key in Settings, then re-import |
| Metabase `HTTP 401/403` | API key wrong, or its group can't see the question | Check the key and collection permissions |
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
