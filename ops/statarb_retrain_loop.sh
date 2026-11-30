#!/usr/bin/env bash
# Weekly ML meta-label retrain for stat-arb (paper). Runs research/statarb_ml.py --retrain when the last run is
# older than 7 days, checking hourly, outside US hours on weekends preferred (Saturday). The engine hot-reloads
# models/statarb_meta/current.json; the model gates orders only if the new version beats rules-only OOS.
ROOT=$(cd "$(dirname "$0")/.." && pwd); cd "$ROOT"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
STAMP=state/statarb_retrain.stamp
while true; do
  last=$( [ -f $STAMP ] && stat -c %Y $STAMP || echo 0 )
  age=$(( $(date +%s) - last ))
  if [ $age -gt $((7*86400)) ] && [ "$(date -u +%u)" -ge 6 ] || [ $age -gt $((8*86400)) ]; then
    echo "$(date -Is) retrain start"
    if python research/statarb_ml.py --retrain; then touch $STAMP; echo "$(date -Is) retrain ok"; else echo "$(date -Is) retrain failed"; fi
  fi
  sleep 3600
done
