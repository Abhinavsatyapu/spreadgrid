#!/usr/bin/env bash
# Start (idempotent) the long paper run: tape recorder + anchored-grid paper engine, each supervised.
ROOT=$(cd "$(dirname "$0")/.." && pwd); cd "$ROOT"
up() { local n=$1; shift
  if [ -f state/run/$n.supervisor.pid ] && kill -0 $(cat state/run/$n.supervisor.pid) 2>/dev/null; then
    echo "$n already running (supervisor pid $(cat state/run/$n.supervisor.pid))"; return; fi
  setsid nohup ops/supervise.sh $n -- "$@" > /dev/null 2>&1 < /dev/null &
  sleep 1; echo "$n started (supervisor pid $(cat state/run/$n.supervisor.pid 2>/dev/null))"; }
up sg-recorder python research/record_trades.py --hours 0 --coins grid
up sg-gridpaper python -m spreadgrid grid-live --db state/grid_paper.db
