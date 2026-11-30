#!/usr/bin/env bash
# Start (idempotent) the stat-arb v2 PAPER engine and its weekly ML retrain loop, each supervised.
# Separate process + journal (state/statarb_paper.db); never touches the grid engine or its journal.
ROOT=$(cd "$(dirname "$0")/.." && pwd); cd "$ROOT"
up() { local n=$1; shift
  if [ -f state/run/$n.supervisor.pid ] && kill -0 $(cat state/run/$n.supervisor.pid) 2>/dev/null; then
    echo "$n already running (supervisor pid $(cat state/run/$n.supervisor.pid))"; return; fi
  setsid nohup ops/supervise.sh $n -- "$@" > /dev/null 2>&1 < /dev/null &
  sleep 1; echo "$n started (supervisor pid $(cat state/run/$n.supervisor.pid 2>/dev/null))"; }
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
up sg-statarb-paper python -m spreadgrid statarb-live --db state/statarb_paper.db --no-mirror
up sg-statarb-retrain bash ops/statarb_retrain_loop.sh
