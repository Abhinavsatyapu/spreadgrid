#!/usr/bin/env bash
ROOT=$(cd "$(dirname "$0")/.." && pwd); cd "$ROOT"
for n in sg-recorder sg-gridpaper; do
  [ -f state/run/$n.supervisor.pid ] && kill $(cat state/run/$n.supervisor.pid) 2>/dev/null && echo "stopped $n"
done
