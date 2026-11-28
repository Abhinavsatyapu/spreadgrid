"""The engine: one event loop for backtest, paper and live.

    bar close ──> strategy.on_bar ──> desired positions ──> OMS ──> risk ──> approval ──> broker
    tick (between bars) ──> OMS re-checks working orders & leg balance

Hedge legs are sized from the target leg's *actual* position in live/paper
(legged mode), or from the desired position in backtest (basket mode).
"""
from __future__ import annotations

import logging
from datetime import datetime, time as dtime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
RTH_OPEN, RTH_CLOSE = dtime(9, 30), dtime(16, 0)

from .approval import make_approval
from .brokers.base import Broker
from .brokers.paper import PaperBroker
from .config import EngineConfig
from .journal import Journal
from .oms import OrderManager
from .portfolio import Portfolio
from .risk import RiskManager
from .strategy import Decision, make_strategy

log = logging.getLogger("spreadgrid.engine")


class Engine:
    def __init__(self, cfg: EngineConfig, broker: Broker, journal: Optional[Journal] = None,
                 approval=None, record: bool = True, flatten_on_halt: bool = True):
        self.cfg = cfg
        self.broker = broker
        self.sim_ts: Optional[datetime] = None
        self.backtest = cfg.mode == "backtest"
        self.risk = RiskManager(cfg.risk, clock=self._clock)
        self.pf = Portfolio(cfg.risk.capital, cfg.costs.borrow_rate_annual, cfg.costs.bars_per_year)
        self.j = journal or Journal(None)
        self.oms = OrderManager(broker, self.risk, self.pf, self.j, cfg.execution,
                                approval or make_approval("auto" if cfg.mode == "backtest" else cfg.approval),
                                use_market_orders=self.backtest)
        self.strategy = make_strategy(cfg)
        self.traded = [cfg.target, cfg.hedge, *cfg.extra_hedges]
        self.data_syms = list(dict.fromkeys(self.traded + ([cfg.bond] if cfg.bond else [])))
        self.flatten_on_halt = flatten_on_halt
        self.desired: dict[str, int] = {s: 0 for s in self.traded}
        self.last_decision: Optional[Decision] = None
        self.history: list[dict] = [] if record else None
        self.last_prices: dict = {}
        self.j.put("meta", {"target": cfg.target, "hedge": cfg.hedge, "bond": cfg.bond,
                            "extra_hedges": cfg.extra_hedges, "strategy": cfg.strategy,
                            "spread_mode": cfg.spread.mode, "mode": cfg.mode, "broker": cfg.broker,
                            "interval": cfg.data.interval, "capital": cfg.risk.capital,
                            "entry_z": list(cfg.spread.entry_z), "exit_z": cfg.spread.exit_z,
                            "stop_z": cfg.spread.stop_z, "lookback": cfg.spread.lookback,
                            "unit_notional": cfg.static.unit_notional if cfg.strategy == "pair_static" else cfg.spread.unit_notional,
                            "static_filter": cfg.static.filter, "static_ratio": cfg.static.ratio,
                            "limits": {"max_daily_loss_pct": cfg.risk.max_daily_loss_pct,
                                       "max_drawdown_pct": cfg.risk.max_drawdown_pct,
                                       "max_gross_leverage": cfg.risk.max_gross_leverage,
                                       "max_symbol_notional": cfg.risk.max_symbol_notional,
                                       "kill_file": cfg.risk.kill_file}})
        saved = self.j.get("strategy_state")
        if saved:
            self.strategy.load_state(saved)
            log.info("restored strategy state: %s", saved)

    def _session(self, ts: datetime) -> tuple[bool, bool]:
        """(flatten_now, block_new_entries) for intraday intervals."""
        iv = self.cfg.data.interval
        if not iv.endswith("m") or iv == "1wk":
            return False, False
        n = int(iv[:-1])
        if ts.tzinfo is not None:
            ts = ts.astimezone(NY).replace(tzinfo=None)
        # backtest timestamps are bar START (yfinance); live passes the bar END (now)
        end = ts + timedelta(minutes=n) if self.backtest else ts
        mins = end.hour * 60 + end.minute
        open_m, close_m = 9 * 60 + 30, 16 * 60
        sp = self.cfg.session
        eod = sp.flat_at_close and mins >= close_m - n
        no_entry = (mins <= open_m + sp.skip_open_bars * n) or (mins >= close_m - sp.no_entry_last_bars * n)
        return eod, no_entry

    def _clock(self) -> float:
        return self.sim_ts.timestamp() if self.sim_ts else 0.0

    # ---------------------------------------------------------------
    def _hedge_targets(self, d: Decision, prices: dict) -> dict[str, int]:
        if d.hedge_qty_override is not None:
            return dict(d.hedge_qty_override)
        t = self.cfg.target
        basis_qty = d.target_qty if self.backtest else self.pf.qty(t)
        tgt_notional = basis_qty * prices[t]
        return {h: int(round(r * tgt_notional / prices[h])) if prices.get(h) else 0
                for h, r in d.hedge_ratios.items()}

    def on_bar(self, ts: datetime, prices: dict) -> Decision:
        """Called once per completed bar with close prices for all data symbols."""
        missing = [s for s in self.traded if not prices.get(s)]   # bond feed is optional
        if missing:
            log.warning("%s: missing prices %s — skipping bar", ts, missing)
            return self.last_decision
        self.sim_ts = ts
        self.last_prices = prices
        if isinstance(self.broker, PaperBroker):
            self.broker.update_market(prices, ts)       # fills resting orders (next_close mode)
        self.pf.accrue_borrow(prices)
        eq = self.pf.equity(prices)
        self.risk.on_equity(eq, ts)

        blackout = self.risk.is_blackout(ts)
        eod, no_entry = self._session(ts)
        d = self.strategy.on_bar(prices, blackout or no_entry)
        if eod:
            self.strategy.reset_session()
            if d.levels or d.target_qty:
                d.reason = "EOD flatten"
            d.levels, d.target_qty = 0, 0
            if d.hedge_qty_override is not None:
                d.hedge_qty_override = {k: 0 for k in d.hedge_qty_override}
        self.last_decision = d
        if self.risk.halted and self.flatten_on_halt:
            self.desired = {s: 0 for s in self.traded}
            d.reason = f"HALT flatten: {self.risk.halted}"
        else:
            self.desired = {self.cfg.target: d.target_qty, **self._hedge_targets(d, prices)}
        self._route(ts, prices, d)

        if d.reason not in ("hold", "warmup") and not (
                d.reason.startswith(("HOLD", "flat")) and d.reason == getattr(self, "_last_reason", None)):
            self.j.decision(ts, d.reason, d.levels, d.target_qty, d.diagnostics)
        self._last_reason = d.reason
        self.j.mark(ts, eq, self.pf.gross(prices), self.pf.net(prices))
        if d.diagnostics:
            self.j.signal(ts, prices[self.cfg.target], prices[self.cfg.hedge], d.diagnostics, d.levels)
        self.j.put("risk", {"halted": self.risk.halted, "day_halted": str(self.risk.day_halted or ""),
                            "peak_equity": self.risk.peak_equity, "day_start_equity": self.risk.day_start_equity,
                            "equity": eq, "gross": self.pf.gross(prices), "net": self.pf.net(prices),
                            "realized": self.pf.realized(), "unrealized": self.pf.unrealized(prices),
                            "commissions": self.pf.commissions, "borrow": self.pf.borrow_paid,
                            "last_prices": {k: v for k, v in prices.items() if v}, "ts": str(ts)})
        self.save_book()
        if self.history is not None:
            self.history.append({"ts": ts, "equity": eq, "gross": self.pf.gross(prices),
                                 "net": self.pf.net(prices), "levels": d.levels,
                                 "reason": d.reason, **{f"q_{s}": self.pf.qty(s) for s in self.traded},
                                 **{k: v for k, v in d.diagnostics.items() if not isinstance(v, tuple)}})
        return d

    def warmup(self, history) -> int:
        """Prime signals from a DataFrame of closes (rows=bars, cols=symbols). No orders."""
        n = 0
        for _, row in history.dropna(subset=self.traded).iterrows():
            self.strategy.warm({k: (float(v) if v == v else None) for k, v in row.items()})
            n += 1
        log.info("warm-up complete: %d bars", n)
        return n

    def on_tick(self, ts: datetime, prices: dict) -> None:
        """Between bars (live/paper): manage working orders, finish legging into hedges."""
        self.sim_ts = ts
        self.last_prices.update(prices)
        if isinstance(self.broker, PaperBroker):
            self.broker.update_market(prices, ts)
        if self.last_decision is None:
            return
        if not (self.risk.halted and self.flatten_on_halt):
            self.desired = {self.cfg.target: self.desired.get(self.cfg.target, 0),
                            **self._hedge_targets(self.last_decision, self.last_prices)}
        self._route(ts, self.last_prices, self.last_decision)

    def _route(self, ts, prices, d: Decision) -> None:
        sig = f"{self.cfg.target}/{self.cfg.hedge} levels={d.levels}"
        self.oms.rebalance(self.desired, prices, ts, lead=self.cfg.target,
                           basket=self.backtest, signature=sig)

    # ---------------------------------------------------------------
    def save_book(self) -> None:
        self.j.put("strategy_state", self.strategy.state_dict())
        self.j.put("book", {s: [p.qty, p.avg_price] for s, p in self.pf.positions.items() if p.qty})

    def restore_book(self) -> None:
        """Rebuild our position book after a restart from the journal.

        Paper broker: re-seed it from the journal (simulated continuity).
        Real broker: the broker is the source of truth; reconcile() halts on mismatch.
        """
        from .models import Position
        book = self.j.get("book", {}) or {}
        for s, (q, avg) in book.items():
            self.pf.positions[s] = Position(s, int(q), float(avg))
        if isinstance(self.broker, PaperBroker) and not self.broker.positions():
            self.broker._pos = {s: int(q) for s, (q, _) in book.items()}
        if book:
            log.info("restored book from journal: %s", book)

    def reconcile(self) -> bool:
        """Compare our book with the broker's. Mismatch -> halt (never auto-'fix' silently)."""
        theirs = self.broker.positions()
        ours = self.pf.qtys()
        bad = {s: (ours.get(s, 0), theirs.get(s, 0)) for s in set(ours) | set(theirs)
               if ours.get(s, 0) != theirs.get(s, 0) and s in self.traded}
        if bad:
            self.risk.halt(f"reconciliation mismatch (ours, broker): {bad}")
            return False
        return True
