#!/usr/bin/env bash
# Start (idempotent) the password-protected dashboard + public tunnel, each supervised.
ROOT=$(cd "$(dirname "$0")/.." && pwd); cd "$ROOT"
up() { local n=$1; shift
  if [ -f state/run/$n.supervisor.pid ] && kill -0 $(cat state/run/$n.supervisor.pid) 2>/dev/null; then
    echo "$n already running (supervisor pid $(cat state/run/$n.supervisor.pid))"; return; fi
  setsid nohup ops/supervise.sh $n -- "$@" > /dev/null 2>&1 < /dev/null &
  sleep 1; echo "$n started (supervisor pid $(cat state/run/$n.supervisor.pid 2>/dev/null))"; }
up sg-dashboard bash ops/dashboard.sh
up sg-tunnel bash ops/tunnel.sh
sleep 8; echo "public URL: $(cat state/dash_url.txt 2>/dev/null)"
