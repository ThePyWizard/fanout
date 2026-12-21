# Host the dashboard on Vercel

The hosted dashboard is **view-only**. It reads the Postgres database (for example Supabase) through a limited role and never holds Meta access tokens. Syncing stays on the machine that has the tokens, such as your Mac; the hosted side can only ask for a sync.

```
Mac (has the tokens)                     Supabase (Postgres)              Vercel (view-only)
  06:30 daily: sync + PostHog + email ──▶  data  ◀── reads ───────────────  dashboard
  every 15 min: answers "Request sync" ◀── sync_requests ◀── inserts ─────  "Request sync" button
```

## What the hosted dashboard can and can't do

| Can | Can't |
|---|---|
| Show every page: overview, apps, channels, reels | Sync, import, or call Meta |
| Sign in with the dashboard password | Connect, pause or delete accounts |
| Ask the Mac for a sync | Edit apps, UTM keys or spend |

The database role enforces the same split, so a leaked Vercel setting can't change or delete data.

## Before you start

- Fanout already runs on Postgres (`DATABASE_URL` set on the Mac, data migrated).
- The code is on GitHub.
- Vercel's Hobby plan is for personal, non-commercial use; a company dashboard needs Pro.

## 1. Create the limited database role (Supabase)

1. Supabase › SQL Editor › New query. Paste `deploy/supabase-web-role.sql` and run it. It creates the role `fanout_web` without a password, so nobody can log in as it yet.
2. Generate a long random password (a password manager works) and run, in a new query:
   ```sql
   ALTER ROLE fanout_web WITH LOGIN PASSWORD 'your-long-random-password';
   ```
   Don't paste the password anywhere else.
3. Supabase › Connect › **Transaction pooler** (port 6543). Copy that string and change the user part from `postgres.<project-ref>` to `fanout_web.<project-ref>` and the password to the one from step 2:
   ```
   postgresql://fanout_web.<project-ref>:<password>@aws-0-<region>.pooler.supabase.com:6543/postgres
   ```

## 2. Create the Vercel project

1. vercel.com › Add New › Project › import the GitHub repository and choose the branch to deploy.
2. Framework preset: **Other**. Leave the build and output settings empty; `vercel.json` does the routing and pins the region to Mumbai (`bom1`), next to a Supabase project in ap-south-1. Change the region there if your database is elsewhere.
3. Environment variables (Production):

   | Name | Value |
   |---|---|
   | `DATABASE_URL` | the `fanout_web` transaction-pooler string from step 1 |
   | `FANOUT_DB_SCHEMA` | `fanout` |
   | `FANOUT_GOOGLE_CLIENT_ID` | from step 2b |
   | `FANOUT_GOOGLE_CLIENT_SECRET` | from step 2b |
   | `FANOUT_ALLOWED_DOMAINS` | your Google Workspace domain, e.g. `example.com` (comma-separate several) |
   | `FANOUT_ALLOWED_EMAILS` | optional: individual addresses outside the domain |
   | `FANOUT_PUBLIC_URL` | `https://<your-project>.vercel.app`, or your own domain once added |
   | `FANOUT_REPORT_TZ` | the same as on the Mac, e.g. `America/Los_Angeles` |

   Don't add Meta, PostHog or email settings: the hosted side never uses them.
4. Deploy.

## 2b. Sign in with Google

Only verified Google Workspace accounts on `FANOUT_ALLOWED_DOMAINS` (and any `FANOUT_ALLOWED_EMAILS`) can sign in. The account must belong to the Workspace, not just have a matching address, so personal Gmail accounts can't get in. Sessions last 7 days. With Google on, the shared password is switched off.

1. console.cloud.google.com › create or pick a project in your Workspace organisation.
2. **Google Auth Platform › Branding**: app name `Fanout`, your support email. **Audience**: choose **Internal**, so only your Workspace's users can ever be offered the sign-in.
3. **Data access**: no scopes need adding; Fanout asks only for `openid` and `email`.
4. **Clients › Create client › Web application**:
   - Authorized redirect URI: `https://<your Vercel domain>/auth/google/callback` (add a second one if you add your own domain later).
5. Copy the **Client ID** and **Client secret** into Vercel's environment variables (step 2). Don't paste them anywhere else.

Changing the client, secret or allow list signs everyone out. To cut off one person, remove them in Google Workspace; their Fanout session ends within 7 days, or at once if you change the allow list.

If you'd rather use a shared password, leave the Google settings out and set `FANOUT_DASHBOARD_PASSWORD` instead.

## 3. Let the Mac answer "Request sync"

Install the 15-minute job (it does nothing unless someone pressed the button):

```sh
P="$PWD"
sed -e "s#/path/to/fanout#$P#g" deploy/com.fanout.requests.plist > ~/Library/LaunchAgents/com.fanout.requests.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.fanout.requests.plist
```

Requests are answered only while the Mac is awake.

## 4. Check it

- Open the Vercel URL, sign in, and compare a few numbers with the Mac's dashboard.
- Settings shows **Refresh the data** with a **Request sync** button instead of the editing tools.
- Press Request sync; within 15 minutes the status shows the result.

## 5. Update Meta's URLs

In the Meta app dashboard, set the **Privacy policy URL** and **Data deletion instructions URL** to `https://<your domain>/privacy` and `https://<your domain>/data-deletion`. Connecting accounts still happens on the Mac's Fanout, so the OAuth redirect URL stays as it is.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Every page fails with a password error | `DATABASE_URL` user must be `fanout_web.<project-ref>`, not plain `fanout_web` |
| `relation "accounts" does not exist` | The role's search path didn't apply: re-run `deploy/supabase-web-role.sql`, or check `FANOUT_DB_SCHEMA` |
| `permission denied for table …` | A table was added after the role script ran: run the script again |
| Request sync stays "requested" | The Mac is asleep or the 15-minute job isn't installed (`launchctl list | grep fanout`) |
