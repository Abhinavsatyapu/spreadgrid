"""Backtest = the real Engine driven bar-by-bar with the PaperBroker.

fill_mode:
  next_close  orders decided on bar t's close fill at bar t+1's close (conservative,
              no look-ahead even if you can't trade the exact close)
  same_close  orders fill at bar t's close + slippage (MOC-style execution)
"""
from __future__ import annotations

import copy
from dataclasses import replace

import pandas as pd

from .brokers.paper import PaperBroker
from .config import EngineConfig
from .engine import Engine
from .metrics import stats


def run_backtest(cfg: EngineConfig, prices: pd.DataFrame, start=None, end=None, journal=None) -> dict:
    cfg = copy.deepcopy(cfg)
    cfg.mode = "backtest"
    need = [cfg.target, cfg.hedge, *cfg.extra_hedges]
    px = prices.dropna(subset=need)
    if start or end:
        px = px.loc[start:end]
    broker = PaperBroker(cfg.costs, fill_on_submit=(cfg.fill_mode == "same_close"))
    if journal is not None:
        journal.batch = True
    eng = Engine(cfg, broker, journal=journal, record=True)
    for ts, row in px.iterrows():
        eng.on_bar(ts.to_pydatetime(), {k: (float(v) if pd.notna(v) else None) for k, v in row.items()})
    if journal is not None:
        journal.commit()
        journal.batch = False
    h = pd.DataFrame(eng.history).set_index("ts")
    s = stats(h["equity"], cfg.costs.bars_per_year, px[cfg.hedge], cfg.risk.capital)
    s.update({"fills": eng.pf.n_fills, "commissions": eng.pf.commissions,
              "borrow": eng.pf.borrow_paid, "turnover_x": eng.pf.traded_notional / cfg.risk.capital,
              "max_gross": h["gross"].max(), "avg_gross": h["gross"].mean(),
              "pct_time_in_market": (h["gross"] > 0).mean(),
              "risk_rejects": len(eng.oms.rejects), "halted": eng.risk.halted})
    return {"stats": s, "history": h, "engine": eng}
