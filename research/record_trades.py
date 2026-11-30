"""Record raw Hyperliquid trades (websocket `trades` channel) for QQQ (xyz:XYZ100), the bond proxy
(xyz:TLT) and every mapped equity perp, so tick bars can be rebuilt exactly later.

    python research/record_trades.py [hours]      -> data/ticks/trades_YYYYMMDD.csv (append)
"""
from __future__ import annotations

import csv
import json
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import websocket

ROOT = Path(__file__).resolve().parents[1]
U = json.load(open(ROOT / "config/perp_universe.json"))
coins = sorted({c for t, c in U["map"].items() if t not in U.get("watch_only", [])} | {"xyz:XYZ100", "xyz:TLT"})
hours = float(sys.argv[1]) if len(sys.argv) > 1 else 6.0
stop_at = time.time() + hours * 3600
out_dir = ROOT / "data/ticks"
out_dir.mkdir(parents=True, exist_ok=True)
lock = threading.Lock()
rows: list = []
seen: set = set()


def on_open(ws):
    for c in coins:
        ws.send(json.dumps({"method": "subscribe", "subscription": {"type": "trades", "coin": c}}))


def on_message(ws, msg):
    d = json.loads(msg)
    if d.get("channel") != "trades":
        return
    with lock:
        for t in d.get("data", []):
            k = (t["coin"], t["tid"])
            if k in seen:
                continue
            seen.add(k)
            rows.append([t["time"], t["coin"], t["px"], t["sz"], t["side"], t["tid"]])


def flusher():
    while time.time() < stop_at:
        time.sleep(10)
        with lock:
            batch, rows[:] = rows[:], []
        if batch:
            f = out_dir / f"trades_{datetime.now(timezone.utc):%Y%m%d}.csv"
            new = not f.exists()
            with open(f, "a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(["time_ms", "coin", "px", "sz", "side", "tid"])
                w.writerows(batch)
        if len(seen) > 2_000_000:
            seen.clear()


threading.Thread(target=flusher, daemon=True).start()
while time.time() < stop_at:
    ws = websocket.WebSocketApp("wss://api.hyperliquid.xyz/ws", on_open=on_open, on_message=on_message)
    ws.run_forever(ping_interval=30, ping_timeout=10)
    time.sleep(2)
