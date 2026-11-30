"""Multi-ticker stat arb: the same z-score pair rules on every ticker vs one hedge (QQQ),
netted into ONE book (one QQQ position, one OMS, one risk manager, one journal).

  * every ticker gets its own SpreadGridStrategy (its own beta, spread and z-score)
  * desired positions are summed per symbol, so the QQQ hedge of all pairs is netted
  * the rolling gate decides which tickers may open trades (trailing Sharpe of the
    ticker's own rule P&L >= gate, re-checked at start-up / each day)
  * live: streaming prices update a provisional z every tick; the decision is taken
    once per day at 15:50 ET (the daily rules were backtested on closes)
"""
from __future__ import annotations

import copy
import logging
import math
from datetime import datetime
from typing import Optional

import pandas as pd

from .approval import make_approval
from .brokers.base import Broker
from .brokers.paper import PaperBroker
from .config import EngineConfig
from .journal import Journal
from .oms import OrderManager
from .portfolio import Portfolio
from .risk import RiskManager
from .signals import peek_spread
from .strategy import SpreadGridStrategy

log = logging.getLogger("spreadgrid.multi")


class MultiEngine:
    def __init__(self, base: EngineConfig, tickers: list[str], broker: Broker,
                 journal: Optional[Journal] = None, allowed: Optional[set] = None, record: bool = True):
        self.cfg = base
        self.hedge = base.hedge
        self.tickers = [t for t in tickers if t != self.hedge]
        self.broker = broker
        self.sim_ts: Optional[datetime] = None
        self.backtest = base.mode == "backtest"
        self.risk = RiskManager(base.risk, clock=lambda: self.sim_ts.timestamp() if self.sim_ts else 0.0)
        self.pf = Portfolio(base.risk.capital, base.costs.borrow_rate_annual, base.costs.bars_per_year)
        self.j = journal or Journal(None)
        self.oms = OrderManager(broker, self.risk, self.pf, self.j, base.execution,
                                make_approval("auto" if self.backtest else base.approval),
                                use_market_orders=self.backtest)
        self.strats = {}
        for t in self.tickers:
            c = copy.deepcopy(base)
            c.target = t
            self.strats[t] = SpreadGridStrategy(c)
        self.allowed = set(self.tickers) if allowed is None else set(allowed)
        self.desired: dict[str, int] = {}
        self.last_prices: dict = {}
        self.last_diag: dict = {}
        self.history = [] if record else None
        self.j.put("meta", {"kind": "multi", "hedge": self.hedge, "tickers": self.tickers,
                            "allowed": sorted(self.allowed), "capital": base.risk.capital,
                            "unit_notional": base.spread.unit_notional, "lookback": base.spread.lookback,
                            "entry_z": list(base.spread.entry_z), "exit_z": base.spread.exit_z,
                            "mode": base.mode, "broker": base.broker, "interval": base.data.interval,
                            "limits": {"max_daily_loss_pct": base.risk.max_daily_loss_pct,
                                       "max_drawdown_pct": base.risk.max_drawdown_pct,
                                       "max_gross_leverage": base.risk.max_gross_leverage,
                                       "kill_file": base.risk.kill_file}})

    def save(self) -> None:
        self.j.put("book", {s: [p.qty, p.avg_price] for s, p in self.pf.positions.items() if p.qty})
        self.j.put("strategy_states", {t: s.state_dict() for t, s in self.strats.items()})

    def restore(self) -> None:
        from .models import Position
        book = self.j.get("book", {}) or {}
        for s, (q, a) in book.items():
            self.pf.positions[s] = Position(s, int(q), float(a))
        if isinstance(self.broker, PaperBroker) and not self.broker.positions():
            self.broker._pos = {s: int(q) for s, (q, _) in book.items()}
        for t, st in (self.j.get("strategy_states", {}) or {}).items():
            if t in self.strats:
                self.strats[t].load_state(st)

    def reconcile(self) -> bool:
        theirs, ours = self.broker.positions(), self.pf.qtys()
        bad = {s: (ours.get(s, 0), theirs.get(s, 0)) for s in set(ours) | set(theirs) if ours.get(s, 0) != theirs.get(s, 0)}
        if bad:
            self.risk.halt(f"reconciliation mismatch (ours, broker): {bad}")
        return not bad

    def warmup(self, px: pd.DataFrame) -> None:
        for _, row in px.iterrows():
            h = row.get(self.hedge)
            if not (h == h and h):
                continue
            for t, s in self.strats.items():
                v = row.get(t)
                if v == v and v:
                    s.warm({t: float(v), self.hedge: float(h),
                            **({s.cfg.bond: float(row[s.cfg.bond])} if s.cfg.bond and row.get(s.cfg.bond) == row.get(s.cfg.bond) else {})})

    def provisional(self, prices: dict) -> dict:
        """Live z for every ticker if today closed at these prices (no state change)."""
        out = {}
        h = prices.get(self.hedge)
        for t, s in self.strats.items():
            if prices.get(t) and h:
                st = peek_spread(s.model, prices[t], [h])
                out[t] = {"z": st.z, "beta": st.beta, "px": prices[t]}
        return out

    def on_bar(self, ts: datetime, prices: dict) -> None:
        self.sim_ts = ts
        self.last_prices.update({k: v for k, v in prices.items() if v})
        if isinstance(self.broker, PaperBroker):
            self.broker.update_market(self.last_prices, ts)
        self.pf.accrue_borrow(self.last_prices)
        eq = self.pf.equity(self.last_prices)
        self.risk.on_equity(eq, ts)
        hpx = self.last_prices.get(self.hedge)
        want: dict[str, int] = {}
        hedge_qty = 0.0
        for t, s in self.strats.items():
            p = prices.get(t)
            if not p or not hpx:
                continue
            blackout = t not in self.allowed and s.direction == 0      # gate blocks NEW trades only
            d = s.on_bar({t: p, self.hedge: hpx, **({s.cfg.bond: prices[s.cfg.bond]} if s.cfg.bond and prices.get(s.cfg.bond) else {})},
                         blackout=blackout or self.risk.is_blackout(ts))
            self.last_diag[t] = {"z": d.diagnostics.get("z"), "beta": d.diagnostics.get("beta"),
                                 "levels": d.levels, "reason": d.reason, "allowed": t in self.allowed}
            want[t] = d.target_qty
            if d.hedge_qty_override is not None:                 # share sizing: explicit hedge shares
                hedge_qty += d.hedge_qty_override.get(self.hedge, 0)
            else:
                ratio = d.hedge_ratios.get(self.hedge, 0.0)
                hedge_qty += ratio * d.target_qty * p / hpx
        want[self.hedge] = int(round(hedge_qty))
        if self.risk.halted:
            want = {k: 0 for k in want}
        self.desired = want
        self.oms.rebalance(want, self.last_prices, ts, lead=None, basket=True,
                           signature=f"multi {sum(1 for t in self.tickers if want.get(t))} pairs")
        self.j.mark(ts, eq, self.pf.gross(self.last_prices), self.pf.net(self.last_prices))
        self.j.put("multi_state", {"ts": str(ts), "equity": eq, "book": self.pf.qtys(), "diag": self.last_diag,
                                   "halted": self.risk.halted})
        self.save()
        if self.history is not None:
            self.history.append({"ts": ts, "equity": eq, "gross": self.pf.gross(self.last_prices),
                                 "pairs_open": sum(1 for t in self.tickers if self.pf.qty(t))})


def rolling_gate(pnl: pd.DataFrame, asof: pd.Timestamp, gate: float = 0.3, min_years: int = 3) -> set:
    """Tickers whose own rule P&L before `asof` has Sharpe >= gate (>= min_years of trading)."""
    hist = pnl.loc[:asof - pd.Timedelta(days=1)]
    ok = set()
    for t in hist.columns:
        x = hist[t].dropna()
        if x.ne(0).sum() > 252 * min_years and x.std() > 0 and x.mean() / x.std() * math.sqrt(252) >= gate:
            ok.add(t)
    return ok
