# Fanout setup checklist

Everything **you** need to do to take Fanout from demo data to your real 30 Instagram channels and their installs. Work through it top to bottom and tick each box as you go. Most steps happen in Meta's or Metabase's own websites, which Fanout can't do for you. Plan on about half a day the first time.

> **Before you start, pick a connection route.** It changes Part 2.
> - **Route B, Business Manager system user (recommended):** one token covers every account and never expires. Each Instagram account must be linked to a Facebook Page in your Business Portfolio.
> - **Route A, Instagram Login:** no Facebook Pages needed, but someone logs in once per account (30 logins). Tokens last 60 days and Fanout renews them automatically.
>
> You can mix the two. Accounts already on Pages can use B and the rest A.

---

## Part 1. Get your Instagram accounts ready

- [ ] **1.1 Make sure all 30 accounts are professional accounts** (Business or Creator). In the Instagram app: Profile › ☰ › Settings › Account type and tools › Switch to professional account. Personal accounts have no API access at all.
- [ ] **1.2 List the accounts** in a sheet with columns: username, Business or Creator, linked Facebook Page (if any), who can log in to it, and its UTM value in your link-in-bio tool. You'll use this list in Parts 2, 5 and 6.
- [ ] **1.3 Note any account under 100 followers.** Meta doesn't return some metrics (follower counts, demographics) for those. Fanout still works, but those numbers will be blank.
- [ ] **1.4 (Route B only) Link every account to a Facebook Page:**
  - [ ] Each account is connected to a Page (Page › Settings › Linked accounts › Instagram).
  - [ ] Every Page and Instagram account is in **one Business Portfolio** (business.facebook.com › Settings › Accounts › Pages / Instagram accounts).

## Part 2. Create the Meta developer app

- [ ] **2.1 Have a developer account.** Go to developers.facebook.com and log in with the Facebook account that admins your Business Portfolio. Accept the developer terms if asked.
- [ ] **2.2 Create the app:** My Apps › Create app.
  - App name: something like `Fanout Internal`. Avoid "Instagram" or "Meta" in the name, because Meta rejects those.
  - Contact email: a company address that is checked.
  - Use case: **"Manage messaging & content on Instagram"** for Route A. For Route B choose **Other › Business**, then add the Instagram product.
  - Business portfolio: choose one that holds **no ad accounts, pixels or payment methods**, such as an empty portfolio made just for Fanout. Don't pick the portfolio your ads run from: the app's owner is the portfolio Meta looks at if the app is ever flagged. It can be unverified; verification is only needed for Advanced Access. Unified Login (below) requires a portfolio.
- [ ] **2.3 Fill in App settings › Basic** (Meta checks these):
  - [ ] Privacy Policy URL: `https://<your Fanout host>/privacy`. Finish Part 4 first, or come back to this.
  - [ ] User data deletion: choose **"Data deletion instructions URL"** and enter `https://<your Fanout host>/data-deletion`.
  - [ ] App icon: upload `fanout/web/mark.svg` exported as a 1024×1024 PNG.
  - [ ] Category: Business and pages.
- [ ] **2.4 Leave the app on Standard Access, with no App Review and no Business Verification.** Meta only requires those for apps that serve accounts you *don't* own. Don't request "Advanced Access".

### Route A (apps created since late 2026): Unified Login
Meta no longer offers "API setup with Instagram login" to new apps. Use this instead.
- [ ] **2.5U** Instagram › **API setup with Unified login** › **Create new configuration**:
  - Access token: system-user access token. Expiration: **Never** (Fanout doesn't refresh this token type yet).
  - Business assets: **Instagram account only**. Leave "Ad account" unticked.
  - Permissions: keep `instagram_basic`, add `instagram_manage_insights`, and **remove** `ads_management`, `ads_read`, `instagram_manage_comments` and `instagram_content_publish`. (`instagram_manage_messages` may be locked on; Fanout never uses it.)
- [ ] **2.6U** Register the redirect URL `https://<your Fanout host>/auth/instagram/callback`. Settings › Connect shows the exact URL Fanout expects.
- [ ] **2.7U** In `.env` set `IG_APP_ID` and `IG_APP_SECRET` to the **App ID and App secret from App settings › Basic**, and `META_LOGIN_CONFIG_ID` to the configuration's ID (it's the `config_id` in the login URL Meta shows).
- [ ] **2.8U** Leave **Require app secret** on (App settings › Advanced). Fanout signs every call with `appsecret_proof`.
- [ ] **2.9U** Add each account as an Instagram Tester and accept the invites, as in 2.7A and 2.8A below.
- [ ] **2.10U** In Fanout › Settings › **Connect**, log in, pick the portfolio that owns the account, and tick it. Accounts stay in their own portfolio; nothing is moved or partner-shared.

### Route A (older apps): Instagram Login
- [ ] **2.5A** Go to Instagram › **API setup with Instagram login**. Copy the **Instagram app ID** and **Instagram app secret**. Keep the secret private and never paste it into chat or tickets.
- [ ] **2.6A** Under "Set up Instagram business login" › Business login settings, add the **OAuth redirect URI** `https://<your Fanout host>/auth/instagram/callback`. It must match `IG_REDIRECT_URI` in `.env` exactly, including https and with no trailing slash.
- [ ] **2.7A** Add each account as a tester: App roles › Roles › **Instagram Testers** › Add, then type the username. Repeat for all accounts.
- [ ] **2.8A** Accept each invite. In each account's Instagram (web is easiest): Settings › Website permissions › Apps and websites › **Tester invites** › Accept. This must be done while logged in as that account.

### Route B: system user
- [ ] **2.5B** business.facebook.com › Settings › Users › **System users** › Add, name it `fanout-reader`, role **Employee**. Admin isn't needed.
- [ ] **2.6B** Click **Assign assets**. Add every Page, every Instagram account and the app. For each one choose the smallest access level that still includes viewing content and insights (Meta's labels change, so read the options rather than granting full control).
- [ ] **2.7B** Click **Generate new token**, pick your app, set expiry to **Never**, and tick exactly these permissions: `instagram_basic`, `instagram_manage_insights`, `pages_show_list`, `pages_read_engagement`. Copy the token and store it in your password manager.

## Part 3. Decide where Fanout runs

Fanout is one small Python program with a SQLite file. It needs Python 3.10+ and nothing else.

- [ ] **3.1 Pick a host:**
  - **Small company server or cloud VM (recommended):** stays on, so the daily sync runs, and can serve HTTPS.
  - **Your Mac:** fine for trying it out. The sync only runs while the Mac is awake, and Route A's login callback needs HTTPS (see 3.3).
- [ ] **3.2 Copy the project folder** to the host, for example `/srv/fanout`.
- [ ] **3.3 Put HTTPS in front of it.** Use your usual reverse proxy (nginx, Caddy, a load balancer) pointing at `127.0.0.1:8787`. Caddy is the simplest and gets a certificate automatically. Meta requires HTTPS for the login redirect and for the privacy pages.
- [ ] **3.4 Restrict who can open the dashboard.** Use your VPN or SSO in front of it, *or* set `FANOUT_DASHBOARD_PASSWORD` (step 4.1). `/privacy` and `/data-deletion` stay public on purpose, because Meta has to be able to reach them.

## Part 4. Configure Fanout

- [ ] **4.1 Create `.env`:** run `cp .env.example .env` and fill in:
  - [ ] `FANOUT_PUBLIC_URL=https://<your host>`
  - [ ] `FANOUT_DASHBOARD_PASSWORD=` a long random string (unless SSO/VPN protects it)
  - [ ] Route A: `IG_APP_ID=` and `IG_APP_SECRET=` from 2.5A
  - [ ] Leave `META_GRAPH_VERSION=v27.0` and `FANOUT_REPORT_TZ=America/Los_Angeles` as they are. Meta's daily figures use Pacific time.
- [ ] **4.2 Lock the file down:** `chmod 600 .env`. Never commit `.env` or the `data/` folder (both are already in `.gitignore`).
- [ ] **4.3 Finish the privacy pages.** Edit `fanout/web/privacy.html` and `fanout/web/data-deletion.html` and replace every **[bracketed]** item: company legal name, address, privacy contact email, security contact email, retention period (for example 25 months) and date.
- [ ] **4.4 Start it:** `python3 -m fanout serve`. Open `https://<your host>/privacy` from a phone off your network to confirm it's public.
- [ ] **4.5 Finish step 2.3** now that the URLs work.
- [ ] **4.6 Remove the demo data** once you're ready for real numbers: `python3 -m fanout demo --clear`. The dashboard switches to real data automatically as soon as one real account exists.

## Part 5. Connect the accounts

- [ ] **Route A:** open Fanout › Settings › **Connect an Instagram account**. Log in as account 1, approve the two permissions, and you land back on Settings with "Connected @…". **Log out of Instagram in that browser** and repeat for each account. A private or incognito window per account makes this easier.
- [ ] **Route B:** on the host, run `python3 -m fanout add-system-user <TOKEN>`. It prints every Instagram account it found. Check the count matches your list from 1.2. A missing account usually wasn't assigned in 2.6B or isn't linked to a Page.
- [ ] **5.1 Run the first sync:** `python3 -m fanout sync`. It backfills about 88 days of daily account data, which takes roughly 2–4 minutes per account. Every account should print `N days, N reels, N snapshots`. Any `ERROR` line names the account and Meta's message. See *Troubleshooting* in `docs/HOW-IT-WORKS.md`.
- [ ] **5.2 Spot-check one account against the Instagram app:** Professional dashboard › Insights › Views for the last 7 days. The numbers should be close. Meta's own figures for the last 2 days can still move.

- [ ] **5.3 Group channels by app:** in Settings › **Apps**, add one app per mobile app you promote (for example "Roadtrip Planner"). Then, in the **Accounts** table, pick each channel's app from its **App** dropdown. The **App** filter above each page then shows one app's channels at a time, and the **Channel** filter next to it opens any one of them. **All apps** compares the apps side by side. A channel can belong to one app. Deleting an app keeps its channels and data, and leaves them with no app.

## Part 6. Connect Metabase (installs)

- [ ] **6.1 Build one saved question** in Metabase that returns **one row per day per channel**:

  | date | utm_campaign | installs | clicks |
  |---|---|---|---|
  | 2026-12-01 | roadtrip.diaries | 42 | 310 |

  - Tag every bio link the same way, with the channel in **`utm_campaign`**: `https://yourapp.com/?utm_source=instagram&utm_medium=social&utm_content=link_in_bio&utm_campaign=<username>`. Check for typos such as a trailing `/` after the username, or that channel's installs won't match.
  - Group by day and by the field holding the channel (`utm_campaign` if you tag links as above).
  - Filter it to the last 120 days or so. A relative date filter keeps it fresh.
  - Add a **`clicks`** column (bio-link visits) if you can. Meta's own bio-link tap count is often near zero, so Fanout shows your clicks instead when they're there. `revenue` is optional too.
  - Note its ID: the number in the URL `/question/123-...`.
- [ ] **6.2 Check the day definition matches.** Is "date" the install day in UTC, IST or PT? Fanout's Instagram days are Pacific time. If yours are a different timezone, note it. Daily comparisons may be shifted by a few hours, while weekly and monthly totals are unaffected.
- [ ] **6.3 Create an API key:** Metabase › Admin › Settings › Authentication › **API keys** › Create. Assign it to a group that can **only view the collection holding this question**.
- [ ] **6.4 Add to `.env`:** `METABASE_URL`, `METABASE_API_KEY`, `METABASE_CARD_ID`, and the column names if yours differ from `date`, `utm_campaign`, `installs` (`METABASE_KEY_COL`), plus `METABASE_CLICKS_COL` for the clicks column.
- [ ] **6.5 Restart Fanout and import:** Settings › **Import installs from Metabase**, or `python3 -m fanout import-metabase`.
- [ ] **6.6 Map the channels.** Fanout matches each UTM value to a channel by the channel's **UTM key**, which defaults to its username and ignores capitals and `@`. Look at Settings › *UTM values with no channel*:
  - [ ] Assign each listed value to its channel, or type the right value into that channel's UTM key box.
  - [ ] Re-run the import. Repeat until that list is empty, apart from values that genuinely aren't Instagram.
- [ ] **6.7 Spot-check:** one channel's installs for one day in Fanout should equal the same cell in Metabase.

## Part 7. Spend (for CPM and CPI)

- [ ] **7.1 Decide what counts as "cost" per channel,** for example creator fees, editing, music licences and boosts. Organic reels have no CPM from Meta, so these numbers are your own.
- [ ] **7.2 Enter it:** Settings › *Spend* (channel, amount, from, to), or in bulk with `python3 -m fanout import-costs costs.csv` (columns `username,amount,start,end,note`). A monthly amount is spread evenly over its days.
- [ ] **7.3 Keep it current** each month. Days without spend show "—" for CPM and CPI, not $0.

## Part 8. Schedule the daily run

- [ ] **8.1 Linux server:** run `crontab -e` and add
  `30 6 * * * cd /srv/fanout && python3 -m fanout sync && python3 -m fanout import-metabase >> data/sync.log 2>&1`
- [ ] **8.1 (Mac):** edit the two paths in `deploy/com.fanout.sync.plist`, then `cp deploy/com.fanout.sync.plist ~/Library/LaunchAgents/ && launchctl load ~/Library/LaunchAgents/com.fanout.sync.plist`
- [ ] **8.2 Keep the server running** as a service (systemd, launchd or your process manager) so the dashboard is always up.
- [ ] **8.3 Check it the next morning:** Settings › *Recent runs* shows an `instagram` row and a `metabase` row with status `ok`.
- [ ] **8.4 Check it two days later:** open any reel. Its daily curve appears after the second daily snapshot.

## Part 9. Compliance

- [ ] **9.1 Name an owner** for Fanout's Meta app. They handle deletion requests and Meta notices, and complete Meta's **Data Use Checkup** in the App Dashboard when asked (yearly).
- [ ] **9.2 Keep it internal.** Don't export Meta-sourced numbers to clients or vendors, and don't sell them.
- [ ] **9.3 Never connect accounts you don't own or manage.** That would need App Review and Advanced Access.
- [ ] **9.4 Don't add scraping tools** or anything that logs in to Instagram with a password alongside Fanout. Use only the official API.
- [ ] **9.5 Honour deletion:** when an account leaves the company, use Settings › *Delete data* (or `python3 -m fanout forget @user`), then remove it as a tester or unassign it from the system user.
- [ ] **9.6 Back up `data/fanout.db`** (it holds tokens, so encrypt the backup) and keep it within the retention period you wrote in the privacy policy.
- [ ] **9.7 Read Instagram's Terms of Use** section on automated data collection once. It's the one clause I couldn't fetch during research.

## Part 10. Ongoing (monthly, about 10 minutes)

- [ ] Settings › Accounts: no ⚠ errors, and no token showing "expired" (Route A).
- [ ] *UTM values with no channel* is empty.
- [ ] Spend entered for the new month.
- [ ] When you add a new Instagram channel: Part 1 → 2.7A/2.8A or 2.6B → Part 5 → set its UTM key.
- [ ] When Meta announces a new Graph API version, bump `META_GRAPH_VERSION` in `.env` and run one sync. Fanout learns which metrics a version rejects and stops asking for them.
