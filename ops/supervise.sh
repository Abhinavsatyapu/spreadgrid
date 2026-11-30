#!/usr/bin/env bash
# Supervisor: keeps one command alive forever with restart backoff and size-rotated logs.
#   ops/supervise.sh NAME -- command args...
# pidfiles: state/run/NAME.supervisor.pid (this loop), state/run/NAME.pid (current child)
set -u
NAME=$1; shift; [ "${1:-}" = "--" ] && shift
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
mkdir -p state/run logs
LOG=logs/$NAME.log
echo $$ > state/run/$NAME.supervisor.pid
. .venv/bin/activate
export PYTHONPATH=$ROOT PYTHONUNBUFFERED=1
trap 'kill $(cat state/run/$NAME.pid 2>/dev/null) 2>/dev/null; rm -f state/run/$NAME.pid state/run/$NAME.supervisor.pid; exit 0' TERM INT
backoff=5
while true; do
  [ -f "$LOG" ] && [ $(stat -c %s "$LOG") -gt 50000000 ] && { gzip -c "$LOG" > "$LOG.1.gz"; : > "$LOG"; }
  echo "$(date -Is) [supervisor] start: $*" >> "$LOG"
  start=$(date +%s)
  "$@" >> "$LOG" 2>&1 &
  echo $! > state/run/$NAME.pid
  wait $!
  rc=$?
  ran=$(( $(date +%s) - start ))
  echo "$(date -Is) [supervisor] exit rc=$rc after ${ran}s" >> "$LOG"
  [ $ran -gt 600 ] && backoff=5
  sleep $backoff
  backoff=$(( backoff * 2 > 300 ? 300 : backoff * 2 ))
done
