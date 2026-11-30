#!/usr/bin/env bash
# Dashboard with HTTP Basic auth: credentials come from state/dash_credentials.txt (chmod 600, gitignored),
# exported into the environment so they never appear on a command line. Binds 127.0.0.1 only; the
# public route is the tunnel (ops/tunnel.sh).
ROOT=$(cd "$(dirname "$0")/.." && pwd); cd "$ROOT"
set -a; . state/dash_credentials.txt; set +a
[ -n "$DASH_PASSWORD" ] || { echo "no DASH_PASSWORD in state/dash_credentials.txt"; exit 1; }
exec python -m spreadgrid dashboard --db state/tick_paper.db --port 8091 --host 127.0.0.1
