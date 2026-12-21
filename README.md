# Fanout · Social views & installs tracker

A dashboard that shows daily performance for all of your Instagram channels, built only on Meta's official Instagram Graph API. It covers daily views, reel views, reach, bio link clicks and followers for each channel, plus every reel's daily view curve, and joins them with bio-link visits and installs attributed by UTM in PostHog.

- **[CHECKLIST.md](CHECKLIST.md)**: everything you need to do to go from demo data to your real accounts.
- **[docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md)**: the full working model: where every number comes from and how it's calculated.
- **[docs/RESEARCH.md](docs/RESEARCH.md)**: Meta API research and compliance reasoning.
- **[docs/LAUNCH-PLAN.md](docs/LAUNCH-PLAN.md)**: going open source and live with team sign-in, and how Meta compliance is enforced.

## Run it

It needs only Python 3.10+, with no packages to install.

```sh
cp .env.example .env               # fill in later; the demo works without it
python3 -m fanout demo        # optional: 30 simulated channels, clearly labelled SIMULATED
python3 -m fanout serve       # http://localhost:8787
```

Once a real account is connected, the dashboard shows only real data. Remove the demo with `python3 -m fanout demo --clear`.

## Connect your accounts

**Option A: Instagram Login, one login per account**
1. Go to developers.facebook.com › Create app › use case "Manage messaging & content on Instagram", then open **API setup with Instagram login**.
2. Copy the Instagram app ID and secret into `.env` as `IG_APP_ID` and `IG_APP_SECRET`. Register the redirect URL `https://<your host>/auth/instagram/callback`.
3. Under App roles › Instagram Testers, add each account. Accept each invite in Instagram.
4. In Fanout › Settings, click **Connect** once per account.

**Option B: Business Manager system user, one token for all accounts**
1. Link each Instagram account to a Facebook Page in your Business Portfolio.
2. Business settings › System users › add a user, assign it the Pages and IG accounts, and generate a token with `instagram_basic, instagram_manage_insights, pages_show_list, pages_read_engagement`.
3. Run `python3 -m fanout add-system-user <TOKEN>`.

Then pull the data:
```sh
python3 -m fanout sync        # first run backfills ~88 days of account insights
```
Schedule the sync to run daily. Reel-level daily views come from day-over-day snapshots, so they build up from the first sync. See `deploy/com.fanout.sync.plist` (macOS) or the cron line in it.

## Bio-link visits and installs from PostHog
1. Tag every bio link with `utm_source=instagram&utm_content=link_in_bio&utm_campaign=<channel>`.
2. In each PostHog project, save the query in [docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md#6-bio-link-visits-and-installs-from-posthog) as an endpoint named `instagram_bio_link_daily`. It returns `date, utm_campaign, bio_visits, store_clicks, installs`.
3. In `.env`, set `POSTHOG_API_KEY` (a personal API key with only the `endpoint:read` scope) and `POSTHOG_PROJECTS`.
4. `python3 -m fanout sync` pulls it after the channels, or run `python3 -m fanout import-posthog`, or click **Import from PostHog** in Settings.

UTM values are matched to channels by each channel's **UTM key** (default: its username, editable in Settings). Values that match no channel are listed in Settings for you to assign. A CSV import also works: `python3 -m fanout import-installs file.csv`.

## Spend, for CPM and CPI
Organic reels have no CPM from Meta. Enter what each channel costs you in Settings, or bulk-load it with `python3 -m fanout import-costs costs.csv` (columns `username, amount, start, end, note`). The amount is spread evenly over the dates.

## What's in the dashboard
- **Overview**: totals with change versus the previous period (including attributed downloads, bio-link visits, store clicks, average views per post and the number of high performers); daily views (reel-posting days marked) next to daily downloads; a **High performers** strip of reels posted in the period with at least 2× their channel's usual views; a heatmap of channels × days for spotting which days each channel improved (shaded against the channel's own range, or one shared scale); and a sortable leaderboard (views, Δ, sparkline, reels posted, views per reel, average views per post, bio visits, downloads, downloads per 1K views, CPM, CPI, top reel).
- **Channel**: daily views and reel views, installs, bio link clicks, and every reel with lifetime stats and the views it gained in the selected period. Click a reel to see its daily curve.
- **Reels**: every reel across all channels, sortable by lifetime views, day-1 views, watch time, shares, saves and engagement.
- **Settings**: connections, token expiry, UTM mapping, sync and import buttons, spend, a run log, and per-account data deletion.
- **Daily email**: `python3 -m fanout digest` emails the latest settled day per channel (views, downloads, bio visits, reels, average views per post) and the week's high performers. Set the `FANOUT_SMTP_*` lines in `.env`; preview with `--preview out.html`.

## Layout
```
fanout/
  meta_api.py   Graph API client (Instagram + Facebook Login, OAuth, token refresh)
  sync.py       daily sync: account insights per day, reel list, reel snapshots
  posthog.py    bio-link visits / store clicks / installs from a PostHog endpoint
  attribution.py  maps UTM rows to channels (PostHog or CSV)
  analytics.py  queries behind the dashboard, snapshot → daily-gain logic
  server.py     JSON API, OAuth callback, static files (stdlib http.server)
  web/          dashboard (vanilla JS + SVG charts), privacy and data-deletion pages
tests/          offline tests with a mocked Graph API:  python3 -m unittest discover tests
```

Data lives in `data/fanout.db` (SQLite, owner-only permissions). It holds access tokens, so never commit it or `.env`.

## Use it for accounts you own or manage

Fanout is self-hosted. Each organisation runs its own copy with **its own Meta app** (create it in the Meta App Dashboard; no App ID or secret ships with this repo) and connects only Instagram professional accounts it owns or manages. That keeps you on Meta's Standard Access, with no App Review. Running one copy for other businesses' accounts makes you a Meta "Tech Provider", with App Review, Business Verification and extra obligations. Fanout isn't built for that. See [docs/LAUNCH-PLAN.md](docs/LAUNCH-PLAN.md) for the compliance model and going live.

Fanout only reads insights through Meta's official API. It never scrapes, never asks for Instagram passwords, and never posts. Please keep contributions that way.

## License

[Apache License 2.0](LICENSE).

Fanout is an independent project. It is not affiliated with, endorsed by, or sponsored by Meta Platforms, Inc. or Instagram. Instagram is a trademark of Meta Platforms, Inc.

## Hosting the dashboard

To share a view-only dashboard without exposing your Meta tokens, run Fanout on Postgres and host the read-only side on Vercel: see [docs/DEPLOY-VERCEL.md](docs/DEPLOY-VERCEL.md).
