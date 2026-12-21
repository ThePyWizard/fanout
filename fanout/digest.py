"""The daily email: yesterday's numbers per channel, attributed downloads, and high performers.

    python3 -m fanout digest                 send it (once per report day; --force to send again)
    python3 -m fanout digest --preview F     write the email as HTML to F instead of sending

Sent over SMTP with the settings in .env (FANOUT_SMTP_*, FANOUT_MAIL_FROM, FANOUT_DIGEST_TO).
Run it right after the daily sync, so the numbers are fresh.
"""
from __future__ import annotations

import datetime as dt
import html
import email.utils
import smtplib
import ssl
from email.message import EmailMessage

from . import analytics, config, db
from .sync import today_local

ACCENT = "#4338FF"
INK = "#0E1330"
MUTED = "#5B6075"
LINE = "#E4E6EF"


def enabled() -> bool:
    return bool(config.SMTP_HOST and config.MAIL_FROM and config.DIGEST_TO)


def _fmt(v) -> str:
    if v is None:
        return "—"
    v = float(v)
    for div, suf in ((1e6, "M"), (1e3, "K")):
        if abs(v) >= div:
            return f"{v / div:.1f}".rstrip("0").rstrip(".") + suf
    return f"{v:,.0f}"


def _chg(cur, base) -> str:
    """Change vs the baseline average, as an arrow and percent."""
    if not base:
        return ""
    pct = (cur - base) / base * 100
    color = "#0F7B4A" if pct >= 0 else "#B42318"
    return f'<span style="color:{color};font-size:12px">{"▲" if pct >= 0 else "▼"} {abs(pct):.0f}%</span>'


def build(conn=None) -> dict:
    """Subject, HTML and plain-text bodies for the latest complete report day."""
    own = conn is None
    conn = conn or db.connect()
    # Report the latest day Meta has settled (it revises the last SETTLE_DAYS days), or the latest synced
    # day if the sync is behind. Right after a daily sync that is the day before yesterday.
    settled = today_local() - dt.timedelta(days=1 + analytics.SETTLE_DAYS)
    latest = conn.execute("SELECT MAX(d.date) FROM account_daily d JOIN accounts a ON a.id = d.account_id "
                          "WHERE a.is_demo = 0 AND a.active = 1 AND d.date <= ?", (settled.isoformat(),)).fetchone()[0]
    end = dt.date.fromisoformat(latest) if latest else settled
    last_sync = conn.execute("SELECT MAX(last_synced_at) FROM accounts WHERE is_demo = 0 AND active = 1").fetchone()[0]
    hours_since = ((dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(last_sync)).total_seconds() / 3600
                   if last_sync else None)
    stale = hours_since is None or hours_since > 30
    o = analytics.overview(conn, 8, False, end=end)   # 8 days: the report day + the 7 days before it
    day = end.isoformat()
    ids = [c["id"] for c in o["channels"]]
    week = o["dates"][-7:] if o.get("dates") else [day]
    stats = analytics.post_stats(conn, ids, week) if ids else {}
    highs = analytics.high_performers(conn, ids, week, limit=8) if ids else []
    app_names = {a["id"]: a["name"] for a in o.get("apps", [])}
    if own:
        conn.close()

    keys = ["views", "reel_views", "installs", "clicks", "store_clicks", "follows", "posts"]
    tot = {k: 0 for k in keys}
    base = {k: 0.0 for k in keys}
    rows = []
    for c in o["channels"]:
        cur = c["cur"]
        y = {k: (cur.get(k) or [0])[-1] for k in keys}
        b = {k: sum((cur.get(k) or [0])[:-1]) / max(1, len(cur.get(k) or [0]) - 1) for k in keys}
        for k in keys:
            tot[k] += y[k]
            base[k] += b[k]
        rows.append((c, y, b, stats.get(c["id"], {}).get("avg_views")))
    rows.sort(key=lambda r: r[1]["views"], reverse=True)

    nice_day = dt.date.fromisoformat(day).strftime("%a %d %b")
    subject = (f"Fanout · {nice_day}: {_fmt(tot['views'])} views, {_fmt(tot['installs'])} downloads"
               + (f", {len(highs)} high performer{'s' if len(highs) != 1 else ''}" if highs else ""))
    esc = html.escape
    td = f'style="padding:8px 10px;border-bottom:1px solid {LINE};text-align:right;white-space:nowrap"'
    tdl = f'style="padding:8px 10px;border-bottom:1px solid {LINE};text-align:left"'
    th = f'style="padding:8px 10px;border-bottom:2px solid {LINE};text-align:right;font-size:12px;color:{MUTED};font-weight:600"'
    thl = th.replace("text-align:right", "text-align:left")

    def tile(label, k, note=""):
        return (f'<td style="padding:12px 14px;border:1px solid {LINE};border-radius:10px;background:#fff;vertical-align:top">'
                f'<div style="font-size:12px;color:{MUTED}">{label}</div>'
                f'<div style="font-size:22px;font-weight:700;color:{INK};margin-top:2px">{_fmt(tot[k])}</div>'
                f'<div>{_chg(tot[k], base[k])} <span style="font-size:12px;color:{MUTED}">{note}</span></div></td>')

    tiles = [tile("Views", "views", "vs 7-day avg"), tile("Downloads (attributed)", "installs", "vs 7-day avg"),
             tile("Bio link visits", "clicks", "vs 7-day avg"), tile("Store clicks", "store_clicks", ""),
             tile("Net followers", "follows", ""), tile("Reels posted", "posts", "")]
    tile_html = "".join(f"<tr>{''.join(tiles[i:i + 3])}</tr><tr><td style='height:8px'></td></tr>"
                        for i in range(0, len(tiles), 3))

    def app_line(c):
        name = app_names.get(c["app_id"])
        return f'<br><span style="font-size:12px;color:{MUTED}">{esc(name)}</span>' if name else ""

    body_rows = "".join(
        f"<tr><td {tdl}><b>@{esc(c['username'])}</b>{app_line(c)}</td>"
        f"<td {td}>{_fmt(y['views'])}<br>{_chg(y['views'], b['views'])}</td>"
        f"<td {td}>{_fmt(y['installs'])}</td><td {td}>{_fmt(y['clicks'])}</td>"
        f"<td {td}>{y['posts']}</td><td {td}>{_fmt(avg)}</td></tr>"
        for c, y, b, avg in rows) or f'<tr><td {tdl} colspan="6">No channels yet.</td></tr>'
    high_html = "".join(
        f"<tr><td {tdl}><a href=\"{esc(h['permalink'] or '#')}\" style=\"color:{ACCENT};text-decoration:none\">"
        f"{esc((h['caption'] or 'untitled')[:70])}</a><br><span style=\"font-size:12px;color:{MUTED}\">@{esc(h['username'])} · posted {esc(h['posted_date'])}</span></td>"
        f"<td {td}><b>{_fmt(h['views'])}</b></td><td {td}>{h['multiple']}× usual</td></tr>" for h in highs) or (f"<tr><td {tdl}>None this week: no reel reached {analytics.HIGH_FACTOR:g}x "
                         "its channel's usual views.</td></tr>")

    link = config.PUBLIC_URL
    stale_note = (f'<br><b style="color:#B42318">Last sync was {round(hours_since / 24, 1) if hours_since else "never"}'
                  f'{" days" if hours_since else ""} ago, so these numbers may be incomplete: check that the daily sync ran.</b>'
                  if stale else "")
    page = f"""<!DOCTYPE html><html><body style="margin:0;background:#F6F7FB;font-family:Inter,Segoe UI,Helvetica,Arial,sans-serif;color:{INK}">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#F6F7FB"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="640" cellpadding="0" cellspacing="0" style="max-width:640px;width:100%">
<tr><td style="padding:0 0 4px;font-size:13px;color:{ACCENT};font-weight:700;letter-spacing:.02em">FANOUT DAILY</td></tr>
<tr><td style="padding:0 0 4px;font-size:24px;font-weight:700">{esc(nice_day)}</td></tr>
<tr><td style="padding:0 0 16px;font-size:13px;color:{MUTED}">{len(rows)} channels · Pacific day · the latest day Meta has finished counting{stale_note}</td></tr>
<tr><td><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:separate;border-spacing:8px 0">{tile_html}</table></td></tr>
<tr><td style="padding:18px 0 8px;font-size:16px;font-weight:700">By channel</td></tr>
<tr><td style="background:#fff;border:1px solid {LINE};border-radius:12px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;font-size:14px">
<tr><th {thl}>Channel</th><th {th}>Views</th><th {th}>Downloads</th><th {th}>Bio visits</th><th {th}>Reels</th><th {th}>Avg views/post (7d)</th></tr>
{body_rows}
</table></td></tr>
<tr><td style="padding:18px 0 8px;font-size:16px;font-weight:700">High performers, last 7 days</td></tr>
<tr><td style="background:#fff;border:1px solid {LINE};border-radius:12px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;font-size:14px">
{high_html}
</table></td></tr>
<tr><td style="padding:18px 0;font-size:13px;color:{MUTED}">Views and reels from Meta's Instagram API · downloads, bio visits and store clicks from PostHog UTM attribution.<br>
<a href="{esc(link)}" style="color:{ACCENT}">Open the dashboard</a></td></tr>
</table></td></tr></table></body></html>"""

    text = [f"Fanout daily, {nice_day}" + (" (warning: the daily sync hasn't run recently)" if stale else ""), "",
            f"Views {_fmt(tot['views'])} · Downloads {_fmt(tot['installs'])} · Bio visits {_fmt(tot['clicks'])} · "
            f"Store clicks {_fmt(tot['store_clicks'])} · Net followers {_fmt(tot['follows'])} · Reels {tot['posts']}", "",
            "By channel (views / downloads / bio visits / reels / avg views per post 7d):"]
    text += [f"  @{c['username']}: {_fmt(y['views'])} / {_fmt(y['installs'])} / {_fmt(y['clicks'])} / {y['posts']} / {_fmt(avg)}"
             for c, y, b, avg in rows]
    text += ["", "High performers, last 7 days:"]
    text += [f"  @{h['username']} {h['posted_date']}: {_fmt(h['views'])} views, {h['multiple']}x usual {h['permalink'] or ''}"
             for h in highs] or ["  none"]
    text += ["", f"Dashboard: {link}"]
    return {"day": day, "subject": subject, "html": page, "text": "\n".join(text)}


def send(force: bool = False, log=print) -> dict:
    if not enabled():
        raise RuntimeError("Set FANOUT_SMTP_HOST, FANOUT_MAIL_FROM and FANOUT_DIGEST_TO in .env")
    conn = db.connect()
    mail = build(conn)
    if not force and db.kv_get(conn, "digest_sent_for") == mail["day"]:
        conn.close()
        log(f"Digest for {mail['day']} already sent; use --force to send again")
        return {"sent": False, "day": mail["day"]}
    to = [a.strip() for a in config.DIGEST_TO.split(",") if a.strip()]
    msg = EmailMessage()
    name, addr = email.utils.parseaddr(config.MAIL_FROM)
    sender = email.utils.formataddr((name or config.MAIL_FROM_NAME, addr)) if addr else config.MAIL_FROM
    msg["Subject"], msg["From"], msg["To"] = mail["subject"], sender, ", ".join(to)
    msg.set_content(mail["text"])
    msg.add_alternative(mail["html"], subtype="html")
    ctx = ssl.create_default_context()
    if config.SMTP_PORT == 465:
        server = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, context=ctx, timeout=60)
    else:
        server = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=60)
        server.starttls(context=ctx)
    with server:
        if config.SMTP_USER:
            server.login(config.SMTP_USER, config.SMTP_PASSWORD)
        server.send_message(msg)
    db.kv_set(conn, "digest_sent_for", mail["day"])
    conn.close()
    log(f"Digest for {mail['day']} sent to {len(to)} recipient{'s' if len(to) != 1 else ''}")
    return {"sent": True, "day": mail["day"], "recipients": len(to)}
