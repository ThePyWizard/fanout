"""Fanout command line.

  python3 -m fanout serve                 start the dashboard
  python3 -m fanout sync [--full] [--only @user] [--force]
                                          pull insights from Meta; each channel syncs once per day
                                          unless --force (e.g. after a fix that needs a re-read)
  python3 -m fanout add-system-user TOKEN  register every IG account behind a Facebook Login / system-user token
  python3 -m fanout import-posthog        pull bio-link visits, store clicks and installs from PostHog
                                          (sync does this too, after the channels)
  python3 -m fanout import-installs FILE.csv
  python3 -m fanout digest [--force] [--preview FILE.html]
                                          email yesterday's report (once per day), or preview it
  python3 -m fanout import-costs FILE.csv
  python3 -m fanout sync-requests          run a sync if the hosted dashboard asked for one
  python3 -m fanout migrate-to-postgres [--include-demo] [--replace]
                                          one-time copy of the SQLite file into DATABASE_URL
  python3 -m fanout forget @username      delete all stored data for one account
  python3 -m fanout demo [--clear]        load / remove simulated data
"""
from __future__ import annotations

import sys


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd, args = argv[0], argv[1:]
    from . import db

    if cmd == "serve":
        from .server import serve
        serve()
    elif cmd == "sync":
        from . import sync
        only = args[args.index("--only") + 1] if "--only" in args else None
        print(sync.run(full="--full" in args, only=only, force="--force" in args))
    elif cmd == "add-system-user":
        from . import meta_api, tokens
        token = args[0]
        client = meta_api.Client(token, "facebook")
        found = client.pages_with_instagram()
        conn = db.connect()
        for ig in found:
            conn.execute("""
                INSERT INTO accounts(id, username, name, profile_picture_url, followers_count, media_count, api_host,
                                     connected_at)
                VALUES (?,?,?,?,?,?,'facebook',?)
                ON CONFLICT(id) DO UPDATE SET api_host='facebook', username=excluded.username, active=1
            """, (ig["id"], ig.get("username", ig["id"]), ig.get("name"), ig.get("profile_picture_url"),
                  ig.get("followers_count"), ig.get("media_count"), db.now_text()))
            tokens.put(conn, ig["id"], token, None)
            print(f"registered @{ig.get('username')} ({ig['id']})")
        conn.commit()
        print(f"{len(found)} Instagram accounts found")
    elif cmd == "import-posthog":
        from . import posthog
        print(posthog.import_posthog())
    elif cmd == "import-installs":
        from . import attribution
        print(attribution.import_csv(args[0]))
    elif cmd == "digest":
        from . import digest
        if "--preview" in args:
            out = args[args.index("--preview") + 1]
            mail = digest.build()
            with open(out, "w") as f:
                f.write(mail["html"])
            print(f"{mail['subject']}\nwritten to {out}")
        elif not digest.enabled():
            print("Daily email not set up (FANOUT_SMTP_HOST, FANOUT_MAIL_FROM, FANOUT_DIGEST_TO in .env); skipped")
        else:
            print(digest.send(force="--force" in args))
    elif cmd == "import-costs":
        from . import costs
        print(f"{costs.import_csv(args[0])} cost rows imported")
    elif cmd == "sync-requests":
        from . import sync
        out = sync.run_requests()
        if out is None:
            print("no sync requested")
    elif cmd == "migrate-to-postgres":
        from . import migrate
        migrate.run(include_demo="--include-demo" in args, replace="--replace" in args)
    elif cmd == "forget":
        conn = db.connect()
        row = conn.execute("SELECT id FROM accounts WHERE username = ? OR id = ?", (args[0].lstrip("@"), args[0])).fetchone()
        if not row:
            print("no such account")
            return 1
        db.forget_account(conn, row["id"])
        print("deleted")
    elif cmd == "demo":
        from . import demo
        if "--clear" in args:
            demo.clear()
            print("demo data removed")
        else:
            demo.seed()
            print("demo data loaded (30 simulated channels)")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
