#!/usr/bin/env bash
# Stop the public tunnel (and, with --all, the dashboard too). The paper engine and recorder are untouched.
ROOT=$(cd "$(dirname "$0")/.." && pwd); cd "$ROOT"
for n in sg-tunnel $([ "$1" = "--all" ] && echo sg-dashboard); do
  [ -f state/run/$n.supervisor.pid ] && kill $(cat state/run/$n.supervisor.pid) 2>/dev/null && echo "stopped $n"
done
pkill -f "cloudflared tunnel --no-autoupdate"; pkill -f "ngrok http 127.0.0.1:8091" 2>/dev/null; true
