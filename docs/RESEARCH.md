# Fanout: research notes on Meta's official APIs and compliance

Researched 18 Dec 2026 against Meta's own developer documentation. The current Graph API version is **v27.0**. This is research, not legal advice. Before going live, have someone own the compliance checklist at the end.

## 1. Which official API to use

The Instagram **Basic Display API is gone** (shut down 4 Dec 2024). Two official routes are left, and both give the insights Fanout needs:

| | **Instagram API with Instagram Login** (option A) | **Instagram API with Facebook Login** (option B) |
|---|---|---|
| Host | `graph.instagram.com` | `graph.facebook.com` |
| Needs a Facebook Page? | No | Yes: each IG account must be linked to a Page |
| Permissions | `instagram_business_basic`, `instagram_business_manage_insights` | `instagram_basic`, `instagram_manage_insights`, `pages_read_engagement`, `pages_show_list` |
| Token | One per account, valid 60 days, refreshable (Fanout refreshes it automatically) | A **system user** token from Business Manager can cover all 30 accounts and does not expire |
| Extra metrics | n/a | `total_views`, `reposts`, `viewers`, `link_clicks` (stories), `crossposted_views` |

**Recommendation:** if your 30 accounts already sit in a Business Portfolio with Pages, use **option B with a system user**: one token, no per-account logins, no expiry. Otherwise use **option A**. Fanout supports both, and they can be mixed.

### Do you need App Review? No.

Meta says **Standard Access** is enough when an app only serves Instagram professional accounts that you own or manage. App Review and Business Verification (Advanced Access) are only required to serve accounts you don't own. Under Standard Access, an account must have a role on the app:

- Option A: App Dashboard › App roles › add each Instagram account as an **Instagram Tester**, then accept the invite in the Instagram app (Settings › Website permissions › Apps and websites › Tester invites).
- Option B: the system user must be assigned the Pages and Instagram assets in Business Manager.

All 30 accounts must be **professional** (Business or Creator). Personal accounts have no API access.

## 2. What data Meta actually provides

### Reel (media) insights: `GET /{media-id}/insights`
Reel metrics: `views`, `reach`, `likes`, `comments`, `saved`, `shares`, `total_interactions`, `ig_reels_avg_watch_time`, `ig_reels_video_view_total_time`, `reels_skip_rate`, and `facebook_views`/`crossposted_views` if the reel was crossposted to Facebook.

- **Media metrics are lifetime totals. There is no per-day breakdown for a reel.** To show views a reel gained each day, Fanout records each reel's lifetime totals once a day and takes the difference. It snapshots daily for the first 45 days after posting, weekly until 180 days, then stops (both limits can be changed). Daily per-reel history therefore starts on the day you first sync, and can't be backfilled.
- `impressions`, `plays`, `clip_replays_count` and `ig_reels_aggregated_all_plays_count` were **deprecated on 21 Apr 2025**. `views` replaces them.
- `reposts`, `viewers`, `total_views`, `total_likes` and `total_comments` work only with Facebook Login.
- Several metrics are marked "in development" (`views`, `total_interactions`, `ig_reels_video_view_total_time`). Fanout notes any metric the API rejects and stops requesting it.

### Account insights: `GET /{ig-user-id}/insights`
Daily (`period=day`, `metric_type=total_value`): `views` (breakdown `media_product_type` gives reel views), `reach`, `accounts_engaged`, `total_interactions`, `profile_views`, `profile_links_taps`, `website_clicks`, `follows_and_unfollows`, plus `likes`, `comments`, `saves`, `shares`.

- `total_value` sums the whole `since`–`until` window, so Fanout requests **one day per call** to build a true daily series.
- **Meta keeps account metrics for about 90 days.** `follower_count` covers only the last 30 days and needs at least 100 followers. Fanout backfills 88 days on the first sync and keeps every day after that in its own database, so your history grows past Meta's window.
- Data can be **up to 48 hours late**. Each sync re-reads the last 3 days.
- "Day" is reported on Pacific time. Fanout uses `America/Los_Angeles` day boundaries so its days line up with Meta's.
- `profile_links_taps` and `website_clicks` count taps on your bio link, which feed your UTM funnel. They're useful to compare with PostHog installs: taps → installs is your landing-page conversion rate.

### Rate limits
Instagram Platform allows **4800 × (accounts reached in the last 24 h)** calls per app–account pair in a rolling 24 hours. Estimated usage per account: about 270 calls on the first sync (88 days × 3 calls, plus media pages), then about 15 calls plus one per tracked reel each day. That is well within the limit for any account that is actually posting.

## 3. CPM, and what "cost" means here

Organic reels **have no CPM**. Meta reports CPM only for paid ads, through the Marketing API (`ads_read`). Fanout computes an **effective CPM and CPI** from the spend you enter per channel (creators, editing, boosts): CPM = spend ÷ views × 1000 and CPI = spend ÷ installs. If you also boost reels or run ads from these accounts, we can add a Marketing API pull for real ad CPM later. That needs `ads_read` on the ad account.

## 4. Attribution from PostHog

Fanout calls one PostHog endpoint per project, `POST /api/projects/{id}/endpoints/{name}/run` with a personal API key scoped to `endpoint:read`. The endpoint is a saved HogQL query that returns `date, utm_campaign, bio_visits, store_clicks, installs` per Pacific day. Each UTM value maps to a channel through its **UTM key**, which defaults to the username and can be edited in Settings. Values that match no channel are listed in Settings so you can assign them. A CSV import is also available.

The join is **channel × day**, aggregated on both sides. No individual's data is matched to Instagram data, and that keeps it clearly within Meta's rules (see 5b).

Before relying on the numbers, check that your link-in-bio tool and your app use the same day and timezone that Meta uses.

## 5. Compliance

### What Meta's Platform Terms require (sections cited from developers.facebook.com/terms, updated 3 Feb 2026)
| Obligation | Where | How Fanout handles it |
|---|---|---|
| Use only official APIs within the licence, no circumvention | 2.a, 3.a | Only Graph API calls with OAuth/system-user tokens. No scraping, no logins with passwords. |
| No selling, licensing or buying Platform Data | 3.a.iv | Internal tool only. Don't export it to vendors or clients. |
| No building or augmenting user profiles, no re-identification | 3.a.v–vi | Only aggregate account and reel metrics are stored. Nothing about viewers or commenters is collected. |
| Delete data when no longer needed, when the service stops, or on request | 3.d | Settings › *Delete data* and `forget @user` remove all rows for an account. Pick a retention period and write it in the privacy policy. |
| Public privacy policy URL, also entered in the App Dashboard | 4.a–b | `/privacy` is a template. **Fill in the bracketed fields.** It stays public even when the dashboard password is on. |
| Deletion instructions or callback | Data deletion doc | `/data-deletion` (instructions page). Enter that URL in the App Dashboard. |
| Written agreements with any service provider that processes the data | 5.a | If you host on a cloud VM or managed DB, their standard data-processing terms cover this. Keep a list. |
| Security that meets industry standards. Protect tokens and app secrets. | 6.a | DB file is chmod 600. Tokens are never sent to the browser or written to logs. Server binds to 127.0.0.1 by default. Optional password via `FANOUT_DASHBOARD_PASSWORD`. Put it behind HTTPS and your SSO/VPN if hosted. |
| Report security incidents to Meta | 6.b | Process step: whoever owns the tool reports any token leak. |
| Meta may audit (at most yearly) and may ask for certifications | 7.c–d | Keep this doc, the privacy policy and access logs as your records. |
| Unused permissions can be removed after 28 days | 7.e.iii | The daily sync uses both permissions, so neither goes unused. |

### Direct answers
- **(a) Storing insights long-term?** Allowed. The Terms set no fixed limit. The test is whether you still need the data for a legitimate business purpose (3.d.i.2.a). Document a retention period, for example 25 months.
- **(b) Combining with your install data?** Allowed at the aggregate channel and day level, which is what Fanout does. Never join at the person level, for example matching a commenter or follower to an install.
- **(c) Third-party scrapers instead of the API?** Don't. Data collected by scraping is outside the Platform licence, and Instagram's Terms prohibit unauthorised automated collection. *(The Instagram Terms page could not be fetched during this research. Read the clause yourself.)* Tools that scrape public profiles fall in this category. Use the official API for your own accounts.
- **(d) Automating Instagram logins?** Prohibited (6.a.iii: no collecting Meta login credentials). Fanout never sees a password, only OAuth tokens.

### Before going live
1. Fill in the `[brackets]` in `fanout/web/privacy.html` and `data-deletion.html`, and publish them on an HTTPS URL.
2. In the App Dashboard, set the Privacy Policy URL, the Data Deletion Instructions URL, the app icon and the category.
3. Add the 30 accounts as Instagram Testers (option A), or assign them to the system user (option B).
4. Decide where Fanout runs, and put it behind HTTPS plus your SSO, VPN or `FANOUT_DASHBOARD_PASSWORD`.
5. Name an owner who handles deletion requests and Meta's annual Data Use Checkup in the App Dashboard.

## Sources
- Instagram Platform overview, access levels, rate limits: https://developers.facebook.com/documentation/instagram-platform/overview
- Insights guide (retention, delay, permissions): https://developers.facebook.com/documentation/instagram-platform/insights
- Media insights reference: https://developers.facebook.com/docs/instagram-platform/reference/instagram-media/insights
- Account insights reference: https://developers.facebook.com/documentation/instagram-platform/api-reference/instagram-user/insights
- Instagram Platform changelog: https://developers.facebook.com/documentation/instagram-platform/changelog/
- Graph API v22 changelog (views replaces impressions and plays): https://developers.facebook.com/docs/graph-api/changelog/version22.0/
- Insights on Instagram Login announcement: https://developers.facebook.com/blog/post/2025/03/24/user-and-media-insights-on-instagram-api-with-instagram-login/
- App Review for Instagram: https://developers.facebook.com/docs/instagram-platform/app-review
- Meta Platform Terms: https://developers.facebook.com/terms/
- Developer Policies: https://developers.facebook.com/devpolicy/
- Data deletion callback: https://developers.facebook.com/docs/development/create-an-app/app-dashboard/data-deletion-callback
- PostHog endpoints: https://posthog.com/docs/endpoints, PostHog personal API keys: https://posthog.com/docs/api#private-endpoint-authentication

**Not verified directly:** the token refresh endpoint (`graph.instagram.com/refresh_access_token`) is Meta's documented flow, but its page wasn't fetched during this research. The Instagram Terms of Use scraping clause also wasn't fetched.
