#!/bin/sh
# Share this Mac's Fanout with your team through a Cloudflare quick tunnel.
#
#   sh deploy/share-from-mac.sh          start (or restart) Fanout + tunnel, print the address
#   sh deploy/share-from-mac.sh restart  restart only Fanout (after an update); the link stays the same
#   sh deploy/share-from-mac.sh stop     stop both
#
# - The address is temporary: it changes every time this script starts a new tunnel
#   (and after the Mac restarts). Send the new one to your team each time.
# - Everyone signs in on Fanout's sign-in page with FANOUT_DASHBOARD_PASSWORD from .env;
#   set it before sharing. Changing it signs everyone out.
# - The Mac is kept awake while Fanout runs (closing the lid still sleeps it).
# - Connecting a new Instagram account needs the printed callback URL saved in Meta:
#   App Dashboard > Facebook Login for Business > Settings > Valid OAuth Redirect URIs.
set -eu
cd "$(dirname "$0")/.."
mkdir -p data

stop_pid() {  # stop a process this script started, using its pid file
  if [ -f "data/$1.pid" ]; then
    pid=$(cat "data/$1.pid")
    if kill -0 "$pid" 2>/dev/null; then kill "$pid"; fi
    rm -f "data/$1.pid"
  fi
}

start_server() {  # Fanout, detached, and keep the Mac awake while it runs
  # the project's virtualenv has the Postgres driver; plain python3 is enough for SQLite
  PY=python3; [ -x .venv/bin/python ] && PY=.venv/bin/python
  nohup "$PY" -m fanout serve >> data/server.log 2>&1 &
  echo $! > data/server.pid
  nohup caffeinate -is -w "$(cat data/server.pid)" >/dev/null 2>&1 &
  echo $! > data/awake.pid
  sleep 2
  kill -0 "$(cat data/server.pid)" 2>/dev/null || { echo "Fanout didn't start; see data/server.log"; exit 1; }
}

if [ "${1:-}" = "restart" ]; then
  stop_pid server
  stop_pid awake
  sleep 1
  start_server
  echo "Fanout restarted. The link is unchanged: $(sed -n 's/^FANOUT_PUBLIC_URL=//p' .env)"
  exit 0
fi

stop_pid tunnel
stop_pid server
stop_pid awake
if [ "${1:-}" = "stop" ]; then echo "Fanout and the tunnel are stopped."; exit 0; fi

[ -f .env ] || { echo "No .env found. Copy .env.example to .env first."; exit 1; }
grep -q '^FANOUT_DASHBOARD_PASSWORD=..*' .env || {
  echo "Set FANOUT_DASHBOARD_PASSWORD in .env first: without it, anyone with the link sees your data."; exit 1; }
command -v cloudflared >/dev/null || { echo "Install cloudflared first: brew install cloudflared"; exit 1; }

PORT=$(sed -n 's/^FANOUT_PORT=//p' .env | tr -d '[:space:]')
PORT=${PORT:-8787}
sleep 1
if lsof -ti "tcp:$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Port $PORT is already in use by another program. Stop it, then run this again."; exit 1
fi

# 1. Tunnel, detached from this terminal
: > data/tunnel.log
nohup cloudflared tunnel --no-autoupdate --url "http://localhost:$PORT" >> data/tunnel.log 2>&1 &
echo $! > data/tunnel.pid
URL=""
for _ in $(seq 1 40); do
  URL=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' data/tunnel.log | head -1 || true)
  [ -n "$URL" ] && break
  sleep 1
done
[ -n "$URL" ] || { echo "The tunnel didn't start; see data/tunnel.log"; stop_pid tunnel; exit 1; }

# 2. Point Fanout at the new address (only the FANOUT_PUBLIC_URL line of .env changes)
if grep -q '^FANOUT_PUBLIC_URL=' .env; then
  sed -i '' "s#^FANOUT_PUBLIC_URL=.*#FANOUT_PUBLIC_URL=$URL#" .env
else
  printf '\nFANOUT_PUBLIC_URL=%s\n' "$URL" >> .env
fi
chmod 600 .env

# 3. Fanout
start_server

echo
echo "Fanout is live at:  $URL"
echo "Sign-in: the FANOUT_DASHBOARD_PASSWORD from .env"
echo
echo "To connect new Instagram accounts, Meta needs this redirect URI:"
echo "  $URL/auth/instagram/callback"
echo "Stop sharing:  sh deploy/share-from-mac.sh stop"
