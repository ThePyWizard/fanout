# Launch plan: open source + a live, team-only Fanout

This plan covers two goals and what each needs:

1. **Open source.** Anyone can clone Fanout and run it for their own organisation or personal channels.
2. **Your own live instance.** Fanout runs on a real domain, and your co-founder and team sign in to read the data and make decisions.

Meta compliance runs through both. Part 1 sets the rules, and Part 4 turns them into automatic checks so they stay in place.

> Researched 18 Dec 2026 against Meta Platform Terms (last updated 3 Feb 2026), Developer Policies (last updated 1 Dec 2026) and the Instagram Platform docs. This is engineering guidance, not legal advice. Sources are listed at the end.

---

## Part 1. The compliance model: one rule decides everything

**Every organisation runs its own copy, with its own Meta app, for Instagram accounts it owns or manages.**

That one rule keeps every deployment, including yours, in the simplest tier Meta has:

| | Self-hosted (what we ship) | A hosted service you run for other businesses (what we don't ship) |
|---|---|---|
| Who is "the developer" under Meta's terms | Each organisation running it | You, for every customer |
| Meta access level | **Standard Access** is enough for "accounts you own or manage and have added to your app" | **Advanced Access**, which needs App Review and Business Verification |
| Annual Meta audit | Data Use Checkup isn't required for Standard Access apps | Yearly Data Use Checkup and data protection questions |
| Extra obligations | None beyond the Platform Terms | Tech Provider rules (Terms 5.b): act only on each client's instructions, keep each client's data separate, keep a client list |

So in the open-source project:

- **Never ship an App ID or app secret.** Each deployer creates their own Meta app. Terms 6.a.iv says you must protect app secrets and access tokens.
- **Say plainly in the README** that Fanout is for analysing accounts you own or manage. Running it for other businesses' accounts makes the operator a Tech Provider, with App Review and Business Verification.
- **Don't offer "Fanout Cloud"** (one hosted copy serving many companies) unless you're prepared to go through Advanced Access, Business Verification and the yearly audits. If you ever want that, it's a separate project.

### What the Platform Terms require of every deployment (and how Fanout meets it)

| Requirement | Where | Fanout today | Gap to close |
|---|---|---|---|
| Use data only for permitted purposes. No surveillance, selling or profiling, and no eligibility decisions | 3.a | Own-account analytics only | Write it into the README and privacy template |
| Share data only as the Terms allow (by law, with a Service Provider, at the user's direction) | 3.c | Nothing is shared | Your **hosting company** counts as a Service Provider (5.a). Its terms must say it processes data only for you. Mainstream clouds' data processing agreements cover this, so keep a copy |
| Delete data when it's no longer needed, when the user asks, when you stop running the product | 3.d | `forget @user` and Settings › "Delete data" | Add a **retention limit** with automatic purging, and a deletion callback (Part 3) |
| A user-facing way to request deletion | 3.d.i.1, 4.b | `/data-deletion` page | Fill in the template; optionally add the automatic callback |
| A public, crawlable, non-geoblocked privacy policy, linked in the App Dashboard | 4.a | `/privacy` page (template with `[…]` placeholders) | Fill it in; the server should refuse to go live with placeholders (Part 4) |
| Security that meets industry standards | 6.a.i | Tokens kept in a file only the owner can read; optional single password | **Encrypt tokens at rest, give each person their own sign-in, use HTTPS everywhere** (Parts 2 and 3) |
| An easy way to report security vulnerabilities | 6.a.ii | None | `SECURITY.md` and a contact on the privacy page |
| Report security incidents to Meta "as soon as practicable" | 6.b | n/a | A one-page incident runbook in `docs/` |
| Don't use Meta's brands to imply endorsement | Dev Policies 1.4, 2.4, 2.5 | The name is "Fanout" | Keep "Instagram" out of the name and logo. "Works with Instagram" is fine. Add a "not affiliated with Meta" line |
| Access unused for 28 days can be suspended | 7.e.iii | Daily sync uses it | Keep the daily job running |

**Your team viewing the data.** The Terms don't separately regulate your own staff looking at your own accounts' insights. Your staff are part of the developer. Security (6.a) still applies, so restrict access to named people, remove leavers, and keep a log of who signed in. That's what Part 3 builds.

---

## Part 2. Making your instance live

### 2.1 Where to run it
Fanout is one process with a SQLite file and a daily job. It needs a small always-on machine with a persistent disk. Serverless platforms that wipe the disk won't work.

**Recommended:** one small Linux VM (1 vCPU, 1–2 GB RAM is plenty for 30–100 channels) from any mainstream cloud, set up as follows:

- **Caddy** in front for automatic HTTPS. Python's `http.server`, which Fanout uses, is "not recommended for production", so it must only listen on `127.0.0.1` behind a proxy.
- **systemd** keeps `python3 -m fanout serve` running, and a **systemd timer or cron** runs the daily sync.
- **Nightly backups** of `data/fanout.db`, encrypted (for example with `sqlite3 .backup` + `age`, or Litestream to object storage). Delete them on the same retention schedule as the live data.
- Region and host: pick one whose data processing agreement you've read (Platform Terms 5.a).

We'll also ship a `Dockerfile` and a `docker-compose.yml` (app + Caddy + backup) for people who prefer containers.

### 2.2 Domain and Meta App Dashboard
- [ ] Choose a subdomain, e.g. `fanout.yourcompany.com`, and point DNS at the VM.
- [ ] In the Meta App Dashboard, set:
  - App Domains
  - the Privacy Policy URL `https://…/privacy`
  - the User data deletion URL `https://…/data-deletion`, or the callback once Part 3 adds it
  - the Instagram Business Login **redirect URI** `https://…/auth/instagram/callback`
- [ ] These URLs must stay public (Meta's crawler checks them). Everything else must sit behind sign-in.
- [ ] Keep using **Standard Access**. Add each of your Instagram accounts to the app as described in the checklist.
- [ ] Set `FANOUT_PUBLIC_URL`, `IG_REDIRECT_URI` and the new security settings (Part 3) in `.env` on the server, and nowhere else.

---

## Part 3. Team sign-in, and the security work that comes with going live

Today Fanout has a sign-in page with one shared team password. For a co-founder and a team, each person needs their own sign-in, and you need to be able to remove someone.

### 3.1 Two ways to add sign-in (we support both)

**Option A: an identity-aware proxy in front (no code, live today).**
Cloudflare Tunnel + Cloudflare Access, with Google Workspace sign-in restricted to your company domain or a named list of emails. The free plan covers up to 50 users.
- Fanout listens only on localhost, and the tunnel is the only way in.
- `/privacy`, `/data-deletion` and the OAuth callback are set as public bypass paths.
- *Good for:* your instance now.
- *Limit:* everyone gets the same rights.

**Option B: built-in "Sign in with Google / Microsoft" (to build, for the open-source release).**
Standard OpenID Connect, which works with any provider. Configuration:
```
FANOUT_AUTH=oidc
FANOUT_OIDC_ISSUER=https://accounts.google.com
FANOUT_OIDC_CLIENT_ID=… / FANOUT_OIDC_CLIENT_SECRET=…
FANOUT_ALLOWED_DOMAINS=yourcompany.com        # and/or FANOUT_ALLOWED_EMAILS=…
FANOUT_ADMINS=you@yourcompany.com,cofounder@yourcompany.com
```
- This can stay dependency-free, because the ID token comes straight from the provider over TLS (allowed by the OpenID Connect spec, Core 3.1.3.7).
- *Good for:* anyone who clones the repo and has no proxy.

### 3.2 Roles
| Role | Can |
|---|---|
| **Viewer** (team) | Everything read-only: Overview, apps, channels, reels |
| **Admin** (you, co-founder) | All of that, plus connect or remove accounts, run sync and imports, manage apps and spend, delete data, manage people |

Admins manage the people list in **Settings › People**: invite by email, change role, remove.

### 3.3 Security work required before going live
These are what "industry-standard safeguards" (Terms 6.a.i) mean for this app:

- [ ] **Sessions.** Cookies are `HttpOnly`, `Secure`, `SameSite=Lax`, and stored on the server so they can be revoked. Sessions time out after inactivity (say 12 h) and have an absolute limit (say 30 days).
- [x] **CSRF protection** on every POST: done for the shared-password sign-in (`SameSite=Lax` cookie plus an `Origin` check). Keep both when adding per-person sign-in.
- [ ] **Encrypt Meta access tokens at rest** with a key from the environment (`FANOUT_SECRET_KEY`). The database alone then reveals nothing. This needs one small, well-known crypto library; it's the only dependency worth adding.
- [ ] **Security headers.** HSTS, a strict Content-Security-Policy, `X-Frame-Options: DENY`, `Referrer-Policy`.
- [ ] **Self-host the fonts.** Loading Google Fonts sends every visitor's IP to Google, which European courts have ruled a GDPR problem. Space Grotesk and Inter are OFL-licensed, so we can bundle them.
- [ ] **Audit log.** Record sign-ins, role changes, account connects and disconnects, deletions and exports, with who and when, and show them in Settings.
- [ ] **Rate-limit sign-in and the callbacks.** Never log tokens, codes or cookies (paths only, as today).
- [ ] **Data deletion callback (optional but better).** `POST /meta/data-deletion` verifies Meta's `signed_request` with the app secret, deletes that account's data, and returns `{url, confirmation_code}` with a public status page. The **deauthorize callback** does the same when someone removes the app from Instagram. Meta's docs leave both fields optional if the instructions URL is filled in, so we keep the instructions page as a fallback.
- [ ] **Retention.** `FANOUT_RETENTION_MONTHS` (default 25) purges insights, snapshots and installs older than that every night, and the privacy page states the same number automatically.

---

## Part 4. Keeping Meta compliance checks in place, automatically

Compliance shouldn't depend on someone remembering. Three layers enforce it.

### 4.1 `python3 -m fanout compliance`: a self-check that runs everywhere
It prints PASS/WARN/FAIL with the Terms section for each check, and exits non-zero on any FAIL.

| Check | Fails when |
|---|---|
| Privacy and data-deletion pages filled in | Any `[placeholder]` remains, or no contact email is set |
| Public URLs are HTTPS and reachable | `FANOUT_PUBLIC_URL` isn't `https://`, or `/privacy` doesn't return 200 to an anonymous request |
| Sign-in is on | Production mode with no auth configured, or the server bound to a public interface without a proxy |
| Secrets are secrets | App secret or tokens found in the repo or logs; `.env` readable by other users; tokens unencrypted |
| Only official Meta hosts are called | Any outbound host other than `graph.instagram.com`, `graph.facebook.com`, `api.instagram.com`, `www.instagram.com/oauth` (login page) or the configured PostHog endpoint |
| Only the documented scopes are requested | `IG_SCOPES` includes anything beyond the read-only insights scopes |
| No scraping code | Any HTTP client, headless browser or HTML parser pointed at instagram.com outside the OAuth flow |
| Retention is configured and the purge ran in the last 48 h | Purge disabled or stale |
| Graph API version still supported | `META_GRAPH_VERSION` older than the current version minus 2 (Meta retires versions after about 2 years) |
| Tokens healthy | Any token expired, or due to expire in under 7 days without a refresh |
| Data use statement present | README / privacy page missing the "own or managed accounts only" statement |

### 4.2 Where it runs
1. **At server start in production** (`FANOUT_ENV=production`). The server **refuses to start** on any FAIL and explains how to fix it. You can't go live with a template privacy page or no sign-in.
2. **Every night after the sync.** The result is shown as a banner in Settings for admins, and the last run is recorded in the audit log.
3. **On every pull request**, in GitHub Actions on the open-source repo, along with the tests:
   - the static checks (hosts, scopes, scraping, secrets) run on every change;
   - a **secret scanner** (for example gitleaks) runs too;
   - contributors can't merge code that calls unofficial endpoints or adds scopes.

### 4.3 Things only people can do (calendar reminders, also listed in `CHECKLIST.md`)
- **Yearly:**
  - Re-read the Platform Terms and Developer Policies changelog.
  - Confirm your hosting provider's data processing agreement is current.
  - Review who has access.
- **When Meta emails or shows a banner:** act on Data Use Checkup or policy notices. You shouldn't get a Data Use Checkup on Standard Access, but if one appears, it's mandatory.
- **When someone leaves:** remove them in Settings › People (or in the proxy), the same day.

---

## Part 5. Preparing the open-source release

### 5.1 Repository hygiene
- [x] **Start a fresh git repository** (done 18 Dec 2026: github.com/ThePyWizard/fanout).
- [ ] **Run a secret scan before the first push.**
- [ ] Keep `.env`, `data/` and backups ignored. Also ignore personal tool folders: `.claude/settings.local.json`, `.impeccable/critique/`, `.impeccable/audit/`, `.impeccable/config.local.json`.
- [x] Keep `PRODUCT.md` (internal design brief) and the design tooling folders (`.claude/`, `.impeccable/`) out of the public repo. Both are in `.gitignore`.
- [ ] Make PostHog one option among several: "PostHog endpoint, or CSV, or any URL that returns rows". Your own PostHog details stay in your `.env` only.

### 5.2 Files to add
| File | Why |
|---|---|
| `LICENSE` | **Apache-2.0** ✓ added |
| `README.md` rewrite | What it is, a screenshot of demo data, a 10-minute quick start, the "own or managed accounts only" rule, and "Fanout is not affiliated with or endorsed by Meta or Instagram" |
| `SECURITY.md` | How to report vulnerabilities privately, and response times (Terms 6.a.ii) |
| `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` | Standard; includes "PRs must keep `fanout compliance` green, and no unofficial endpoints" |
| `docs/DEPLOY.md` | VM + Caddy + systemd, Docker Compose, and Cloudflare Access recipes |
| `docs/INCIDENT.md` | What to do on a breach: rotate secrets, revoke tokens, notify Meta through its incident form and users as the law requires |
| `Dockerfile`, `docker-compose.yml`, `deploy/Caddyfile`, `deploy/fanout.service` | One-command deploys |
| `.github/workflows/ci.yml` | Tests, JS syntax check, `fanout compliance --static`, secret scan |
| Issue and PR templates | Include a "does this touch Meta data or scopes?" checkbox |

### 5.3 Naming and brand
- [ ] **Check "Fanout" is free to use** (trademark search in your markets, and the GitHub org and domain).
- [ ] Don't put "Instagram", "Insta", "IG" or "gram" in the project name, logo or domain. "for Instagram" in a description is the accepted wording.
- [ ] Use no Instagram logos in the UI except as the brand guidelines allow.

### 5.4 Privacy templates
The `/privacy` and `/data-deletion` pages stay as templates with clear placeholders. A line at the top says "Have this reviewed for your jurisdiction". The production start-up check (4.2) blocks going live until they're filled in.

---

## Part 6. Order of work

| Phase | What | Outcome |
|---|---|---|
| **0. Now (no code)** | Move to a VM with HTTPS. Put Cloudflare Access (Google sign-in, your domain) in front. Fill in the privacy and deletion pages. Update the Meta App Dashboard URLs | Co-founder and team can sign in this week |
| **1. Compliance gate** | `fanout compliance` command; production start-up gate; retention purge; secret encryption; security headers; self-hosted fonts | Compliance enforced in code, not memory |
| **2. Built-in sign-in** | OIDC sign-in, viewer/admin roles, Settings › People, audit log, CSRF, sessions | Works for people who clone it, no proxy needed |
| **3. Meta callbacks** | Data deletion and deauthorize callbacks with a public status page | Deletion is automatic, not just instructions |
| **4. Release kit** | LICENSE, README, SECURITY, CONTRIBUTING, DEPLOY, INCIDENT, Docker, CI, templates; fresh repo, secret scan, publish | Public open-source v1.0 |

Phases 1–4 are code changes I can make in this repo. Phase 0 needs you: choosing a host and domain, setting up the Cloudflare account, filling in your legal details and changing Meta App Dashboard settings.

---

## Sources
- Meta Platform Terms (updated 3 Feb 2026): https://developers.facebook.com/terms/dfc_platform_terms/ (sections 2.a, 3.a, 3.c, 3.d, 4, 5.a, 5.b, 6, 7.e.iii)
- Meta Developer Policies (updated 1 Dec 2026): https://developers.facebook.com/devpolicy (1.4, 2.4, 2.5, 5.3)
- Business Login for Instagram, access levels: https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login/business-login
- App Review for the Instagram API: https://developers.facebook.com/docs/instagram-platform/app-review
- Access levels and Business Verification: https://developers.facebook.com/documentation/development/graph-api/overview/access-levels
- Data Use Checkup (Standard Access exemption, Live mode, annual): https://developers.facebook.com/docs/resp-plat-initiatives/individual-processes/data-use-checkup
- Data deletion request callback: https://developers.facebook.com/docs/development/create-an-app/app-dashboard/data-deletion-callback
- Create an Instagram app (deauthorize and deletion URL fields): https://developers.facebook.com/docs/instagram-platform/create-an-instagram-app
- Instagram brand guidelines: https://www.meta.com/brand/resources/instagram/instagram-brand/
- Cloudflare Zero Trust plans (free up to 50 users): https://www.cloudflare.com/plans/sase-zero-trust.md
- Python `http.server` security note: https://docs.python.org/3/library/http.server.html
- OpenID Connect Core 1.0, ID token validation (3.1.3.7): https://openid.net/specs/openid-connect-core-1_0.html
