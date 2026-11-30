"""In-process latency of the tick engine's hot path, using the real code path end to end:
websocket-style trade messages -> on_trades -> bar close -> signal -> asyncio order queue ->
order template fill -> paper "sent". Historical 100T bars (candle proxy) are replayed as trade
messages (one print per stock, then 100 XYZ100 prints), so the regime produces real entries/exits.
Network is excluded (see `python -m spreadgrid tick-rtt`).

    python research/latency_bench.py  -> results/latency.json
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from spreadgrid.tick_live import CLOCK_COIN, build, measure_rtt  # noqa: E402
from spreadgrid.tickbars import bars_from_candles  # noqa: E402


async def bench(eng, bars: pd.DataFrame, n: int):
    eng.orders = asyncio.Queue()
    worker = asyncio.create_task(eng.order_worker())
    inv = {v: k for k, v in eng.idx.items()}
    names = [inv.get(j) for j in range(len(eng.names))]
    fq = eng.fq
    P = bars.reindex(columns=eng.names).to_numpy(float) / eng.factor
    Q = bars["QQQ"].to_numpy(float) / fq
    tms = int(time.time() * 1000)
    for i in range(len(bars)):
        stock_msg = [{"coin": names[j], "px": str(P[i, j]), "sz": "1", "side": "B", "time": tms, "tid": 0}
                     for j in range(len(names)) if names[j] and np.isfinite(P[i, j])]
        eng.on_trades(stock_msg, time.perf_counter_ns())
        q_msg = [{"coin": CLOCK_COIN, "px": str(Q[i]), "sz": "0.01", "side": "A", "time": tms, "tid": 0}]
        for _ in range(n):
            eng.on_trades(q_msg, time.perf_counter_ns())
            await asyncio.sleep(0)          # let the order worker run, as the event loop would
    await asyncio.sleep(0.01)
    worker.cancel()


def main():
    eng, _ = build(active="100T", journal=None, warm=False)
    df = pd.read_csv(ROOT / "data/ticks/candles_1m.csv.gz", index_col=0, parse_dates=True)
    fac = json.load(open(ROOT / "data/ticks/factors.json"))["factors"]
    bars = bars_from_candles(df, 100, factors=fac)
    warm, test = bars.iloc[:600], bars.iloc[600:]
    eng.warm("100T", warm)
    eng.books.pop("1000T", None)
    eng.bar_times.pop("1000T", None)
    t = time.perf_counter()
    asyncio.run(bench(eng, test, 100))
    el = time.perf_counter() - t
    lat = eng.lat.summary()
    lat.pop("exch_lag_ms", None)          # synthetic timestamps here; measured in the live run
    out = {"bars": len(test), "orders": len(eng.paper_orders), "trade_msgs": eng.msgs, "elapsed_s": el,
           "names": len(eng.names), "latency_us": lat,
           "sample_order": list(eng.paper_orders)[-1] if eng.paper_orders else None,
           "rtt": measure_rtt(20)}
    json.dump(out, open(ROOT / "results/latency.json", "w"), indent=1, default=str)
    print(json.dumps({k: v for k, v in out.items() if k != "sample_order"}, indent=1, default=str))


if __name__ == "__main__":
    main()
