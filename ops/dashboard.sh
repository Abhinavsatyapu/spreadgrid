#!/usr/bin/env bash
# Dashboard with HTTP Basic auth: admin (full) and guest (read-only).
# Passwords come from SG_ADMIN_PASSWORD and SG_GUEST_PASSWORD in the environment
# (never on the command line, never from a file in the repo). Binds 127.0.0.1 only;
# the public route is the tunnel (ops/tunnel.sh). Legacy DASH_USER / DASH_PASSWORD
# in state/dash_credentials.txt are retired and must not be sourced.
ROOT=$(cd "$(dirname "$0")/.." && pwd); cd "$ROOT"
unset DASH_USER DASH_PASSWORD
[ -n "$SG_ADMIN_PASSWORD" ] || { echo "set SG_ADMIN_PASSWORD in the environment"; exit 1; }
[ -n "$SG_GUEST_PASSWORD" ] || { echo "set SG_GUEST_PASSWORD in the environment"; exit 1; }
exec python -m spreadgrid dashboard --db state/tick_paper.db --port 8091 --host 127.0.0.1
