"""Record the exact Hyperliquid trade tape (websocket `trades`) for QQQ (xyz:XYZ100), the bond proxy
(xyz:TLT) and the grid pairs, continuously, so 100T / 1000T bars can be rebuilt exactly later.

Storage: data/ticks/live/trades_YYYYMMDD.csv (UTC day, appended every 10 s, deduplicated by
coin+tid). Finished days are gzipped (trades_YYYYMMDD.csv.gz). Status (rows per coin, last trade,
disk free, file sizes) goes to state/recorder_status.json every minute. Disk guard: below 5 GB free
it logs a warning; below 2 GB it records only the core coins (XYZ100, TLT, MU); below 0.5 GB it
pauses writing. Runs until killed (--hours 0); a stale feed (no message for 90 s) reconnects.

    python research/record_trades.py [--hours 0] [--coins all|grid]
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import logging
import shutil
import sys
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import websocket

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from spreadgrid.grid_live import BOND_COIN, CLOCK_COIN, PAIRS  # noqa: E402

CORE = {CLOCK_COIN, BOND_COIN, "xyz:MU"}
OUT = ROOT / "data/ticks/live"
STATUS = ROOT / "state/recorder_status.json"
log = logging.getLogger("recorder")


class Recorder:
    def __init__(self, coins, hours):
        self.coins = sorted(coins)
        self.stop_at = time.time() + hours * 3600 if hours > 0 else float("inf")
        self.lock = threading.Lock()
        self.rows: list = []
        self.seen: dict = {}
        self.count = Counter()
        self.last_trade: dict = {}
        self.last_msg = time.time()
        self.mode = "all"
        self.ws = None
        OUT.mkdir(parents=True, exist_ok=True)
        STATUS.parent.mkdir(parents=True, exist_ok=True)

    def on_open(self, ws):
        for c in self.coins:
            ws.send(json.dumps({"method": "subscribe", "subscription": {"type": "trades", "coin": c}}))
        log.info("subscribed %d coins", len(self.coins))

    def on_message(self, ws, msg):
        self.last_msg = time.time()
        d = json.loads(msg)
        if d.get("channel") != "trades":
            return
        with self.lock:
            for t in d.get("data", []):
                c = t["coin"]
                if self.mode == "paused" or (self.mode == "core" and c not in CORE):
                    continue
                k = (c, t["tid"])
                if k in self.seen:
                    continue
                self.seen[k] = t["time"]
                self.rows.append([t["time"], c, t["px"], t["sz"], t["side"], t["tid"]])
                self.count[c] += 1
                self.last_trade[c] = t["time"]

    def flush(self):
        with self.lock:
            batch, self.rows = self.rows, []
        by_day: dict = {}
        for r in batch:
            by_day.setdefault(datetime.fromtimestamp(r[0] / 1000, timezone.utc).strftime("%Y%m%d"), []).append(r)
        for day, rs in by_day.items():
            f = OUT / f"trades_{day}.csv"
            if (OUT / f"trades_{day}.csv.gz").exists() and not f.exists():
                f = OUT / f"trades_{day}.late.csv"          # late rows for an already gzipped day
            new = not f.exists()
            with open(f, "a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(["time_ms", "coin", "px", "sz", "side", "tid"])
                w.writerows(rs)
        if len(self.seen) > 500_000:                       # keep the last ~hour of ids for dedupe
            cut = time.time() * 1000 - 3600_000
            self.seen = {k: v for k, v in self.seen.items() if v >= cut}

    def rotate(self):
        today = datetime.now(timezone.utc).strftime("%Y%m%d")
        for f in OUT.glob("trades_*.csv"):
            day = f.stem.split("_")[1].split(".")[0]
            if day < today and time.time() - f.stat().st_mtime > 600:
                gz = f.with_suffix(".csv.gz") if ".late" not in f.name else f.with_name(f.name + ".gz")
                with open(f, "rb") as a, gzip.open(gz, "ab", 6) as b:
                    shutil.copyfileobj(a, b)
                f.unlink()
                log.info("rotated %s -> %s", f.name, gz.name)

    def disk(self):
        free = shutil.disk_usage(OUT).free / 1e9
        mode = "all" if free >= 2 else "core" if free >= 0.5 else "paused"
        if mode != self.mode:
            log.warning("disk free %.2f GB -> recording mode %s", free, mode)
            self.mode = mode
        elif free < 5:
            log.warning("disk free %.2f GB", free)
        return free

    def status(self, free):
        files = sorted(OUT.glob("trades_*"))
        st = {"asof": datetime.now(timezone.utc).isoformat(timespec="seconds"), "mode": self.mode, "disk_free_gb": round(free, 2),
              "coins": self.coins, "rows_since_start": dict(self.count),
              "last_trade_utc": {c: datetime.fromtimestamp(t / 1000, timezone.utc).isoformat(timespec="seconds")
                                 for c, t in self.last_trade.items()},
              "feed_age_s": round(time.time() - self.last_msg, 1), "dir": str(OUT),
              "total_mb": round(sum(f.stat().st_size for f in files) / 1e6, 2),
              "files": {f.name: round(f.stat().st_size / 1e6, 3) for f in files[-10:]}}
        tmp = STATUS.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, indent=1))
        tmp.replace(STATUS)

    def housekeeping(self):
        n = 0
        while time.time() < self.stop_at:
            time.sleep(10)
            try:
                self.flush()
                n += 1
                if n % 6 == 0:
                    free = self.disk()
                    self.status(free)
                if n % 60 == 0:
                    self.rotate()
                if time.time() - self.last_msg > 90 and self.ws is not None:
                    log.warning("feed stale, reconnecting")
                    self.ws.close()
            except Exception as e:  # noqa: BLE001
                log.exception("housekeeping: %r", e)
        self.flush()

    def run(self):
        self.disk()
        threading.Thread(target=self.housekeeping, daemon=True).start()
        while time.time() < self.stop_at:
            self.ws = websocket.WebSocketApp("wss://api.hyperliquid.xyz/ws", on_open=self.on_open, on_message=self.on_message)
            self.ws.run_forever(ping_interval=30, ping_timeout=10)
            log.warning("ws closed, reconnecting in 3 s")
            time.sleep(3)
        self.flush()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("hours_pos", nargs="?", type=float, default=None)
    ap.add_argument("--hours", type=float, default=0.0, help="0 = run until killed")
    ap.add_argument("--coins", default="grid", choices=["grid", "all"])
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    coins = {CLOCK_COIN, BOND_COIN} | set(PAIRS.values())
    if a.coins == "all":
        U = json.load(open(ROOT / "config/perp_universe.json"))
        coins |= {c for t, c in U["map"].items() if t not in U.get("watch_only", [])}
    Recorder(coins, a.hours_pos if a.hours_pos is not None else a.hours).run()
