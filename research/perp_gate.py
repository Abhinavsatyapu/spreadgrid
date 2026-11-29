"""Precompute the gate for the perp live engine (so a small free server starts fast).
    python research/perp_gate.py  -> results/perp_gate.json   (vectorised: ~1 s for 150 tickers)"""
import json, logging, sys, time
from pathlib import Path
import pandas as pd
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); logging.disable(logging.CRITICAL)
from spreadgrid.feeds.hyperliquid import DEFAULT_MAP
from spreadgrid.perp_gate import compute_gate
t0 = time.time()
px = pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, parse_dates=True)
tickers = [t for t in DEFAULT_MAP if t not in ("QQQ", "SMH") and t in px]
out = compute_gate(px, tickers)
json.dump(out, open(ROOT / "results/perp_gate.json", "w"), indent=1)
print(out["asof"], len(tickers), "tickers,", len(out["allowed"]), "allowed:", out["allowed"], f"{time.time() - t0:.1f}s")
