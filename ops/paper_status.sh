#!/usr/bin/env bash
# Status of the long paper run: processes, feed freshness, grid P&L per book, storage and disk.
ROOT=$(cd "$(dirname "$0")/.." && pwd); cd "$ROOT"; . .venv/bin/activate
for n in sg-recorder sg-gridpaper; do
  s=$(cat state/run/$n.supervisor.pid 2>/dev/null); c=$(cat state/run/$n.pid 2>/dev/null)
  if [ -n "$s" ] && kill -0 $s 2>/dev/null; then st=up; else st=DOWN; fi
  echo "$n: $st supervisor=$s child=$c restarts=$(grep -c '\[supervisor\] exit' logs/$n.log 2>/dev/null)"
done
python - <<'PY'
import json, sqlite3, shutil, pathlib, datetime as dt
r = json.load(open("state/recorder_status.json")) if pathlib.Path("state/recorder_status.json").exists() else {}
print(f"recorder: mode={r.get('mode')} feed_age={r.get('feed_age_s')}s tape={r.get('total_mb')} MB disk_free={r.get('disk_free_gb')} GB")
print("  rows since start:", r.get("rows_since_start"))
try:
    c = sqlite3.connect("file:state/grid_paper.db?mode=ro", uri=True)
    g = json.loads(c.execute("select v from kv where k='grid_live'").fetchone()[0])
    n = c.execute("select count(*) from trades").fetchone()[0]
    age = (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(g["asof"])).total_seconds()
    print(f"grid paper: last bar {g['asof']} ({age:.0f}s ago), bars={g['bars']}, QQQ={g['qqq']:.2f}, closed pairs={n}, total P&L=${g['total_equity']:.2f}")
    for b in sorted(g["books"], key=lambda b: -b["equity"]):
        print(f"  {b['book']:16s} P&L ${b['equity']:9.2f}  open {b['open_pairs']}  closed {b['closed']}  level {b['level_now'] if b['level_now'] is None else round(b['level_now'],2)}")
except Exception as e:
    print("grid paper: no journal yet", e)
print(f"disk: {shutil.disk_usage('.').free/1e9:.1f} GB free; db {pathlib.Path('state/grid_paper.db').stat().st_size/1e6 if pathlib.Path('state/grid_paper.db').exists() else 0:.1f} MB")
PY
