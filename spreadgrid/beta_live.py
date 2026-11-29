"""Live beta_capture engine (the DEFAULT live strategy) on Hyperliquid perp prices.

Every live tick:
  1. Regime. QQQ (XYZ100 perp) and the bond proxy (xyz:TLT perp) each get an EMA fast/slow trend
     call from completed intraday bars plus the live price as the provisional newest bar. The call
     has a noise floor (thr) and a hysteresis band (|gap| < thr/2 = flat), and a new call must hold
     for `confirm_s` seconds before it is published (the tuned fast confirmation; replaces the old
     10-minute z confirmation). risk-on = QQQ up AND bonds down; risk-off = QQQ down AND bonds up.
  2. Selection (re-ranked at every bar close): rolling beta, upside beta, downside beta and
     correlation of each perp's bar returns vs QQQ over `beta_win` bars. Risk-on longs = highest
     upside beta with corr >= min_corr, beta in band, upside >= downside; risk-off shorts = highest
     downside beta. In share sizing, a name also needs beta*P_stock/P_qqq >= min_dollar_beta, or a
     1:1-share pair would actually be net short the market.
  3. Entry: risk-on -> BUY stock + SHORT QQQ (1 share : 1 share by default) for the top-K names;
     risk-off -> SHORT stock + BUY QQQ for the top-K downside-beta names.
  4. Exit: the regime no longer matches the pair's side (flip or flat), per-trade stop, trailing
     stop, residual-z breakdown (the stock stopped out-performing its beta), risk halt / kill switch.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Optional

import numpy as np
import pandas as pd

from .beta_capture import BCParams, SHARE_MODES, capture_betas, residual_z, scores, _ema
from .brokers.paper import PaperBroker
from .perp_live import Pair, PerpLiveEngine, PerpParams, us_hours

log = logging.getLogger("spreadgrid.beta_live")


class LiveTrend:
    """Streaming EMA trend call with noise floor, hysteresis and a time-based confirmation."""

    def __init__(self, fast: int, slow: int, thr: float, confirm_s: float):
        self.fast, self.slow, self.thr, self.confirm_s = fast, slow, thr, confirm_s
        self.af, self.as_ = 2.0 / (fast + 1), 2.0 / (slow + 1)
        self.ef = self.es = float("nan")
        self.n = 0
        self.raw = 0
        self.state = 0
        self.cand, self.cand_since = 0, 0.0
        self.gap = float("nan")

    def warm(self, closes: np.ndarray, state: int = 0):
        x = closes[np.isfinite(closes)]
        if len(x):
            self.ef = float(_ema(x, self.fast)[-1])
            self.es = float(_ema(x, self.slow)[-1])
        self.n = len(x)
        self.state = self.raw = int(state)
        self.cand = self.state

    def commit(self, close: float):
        """A bar closed: fold it into the EMAs."""
        if not (close == close):
            return
        if self.ef != self.ef:
            self.ef = self.es = close
        else:
            self.ef = self.af * close + (1 - self.af) * self.ef
            self.es = self.as_ * close + (1 - self.as_) * self.es
        self.n += 1

    def update(self, price: Optional[float], ts: float) -> int:
        if not price or self.ef != self.ef or self.n < self.slow:
            return self.state
        ef = self.af * price + (1 - self.af) * self.ef      # live price as the provisional bar
        es = self.as_ * price + (1 - self.as_) * self.es
        g = ef / es - 1.0
        self.gap = g
        if g > self.thr:
            self.raw = 1
        elif g < -self.thr:
            self.raw = -1
        elif abs(g) < self.thr * 0.5:
            self.raw = 0
        if self.raw == self.state:
            self.cand, self.cand_since = self.state, 0.0
        else:
            if self.raw != self.cand:
                self.cand, self.cand_since = self.raw, ts
            if ts - self.cand_since >= self.confirm_s:
                self.state, self.cand_since = self.raw, 0.0
        return self.state

    def view(self) -> dict:
        return {"state": self.state, "raw": self.raw, "gap": None if self.gap != self.gap else self.gap,
                "pending": self.cand if self.cand != self.state else None,
                "pending_s": None, "fast": self.fast, "slow": self.slow, "thr": self.thr}


class BetaCaptureEngine(PerpLiveEngine):
    def __init__(self, base, tickers, history, broker, journal, allowed, params: PerpParams,
                 bc: BCParams, bars: pd.DataFrame, bar_seconds: int = 300, confirm_s: float | None = None,
                 bond: str = "TLT", **kw):
        self.bc, self.bar_s, self.bond_sym = bc, int(bar_seconds), bond
        super().__init__(base, tickers, history, broker, journal, allowed, params, **kw)
        self.p.max_open = bc.top_k
        self.confirm_s = float(confirm_s if confirm_s is not None else bc.confirm * bar_seconds)
        self.names = [t for t in self.tickers if t in bars.columns and t != bond]
        keep = max(bc.slow * 6, bc.beta_win + 4 * bc.z_win + 20, 300)
        cols = [self.hedge] + ([bond] if bond in bars else []) + self.names
        self.bars = bars[cols].dropna(subset=[self.hedge]).tail(keep).astype(float)
        self.bucket = None
        self.cur: dict = {}
        from .beta_capture import _trend
        q = self.bars[self.hedge].ffill().to_numpy()
        self.tq = LiveTrend(bc.fast, bc.slow, bc.thr, self.confirm_s)
        self.tq.warm(q, int(_trend(q, bc.fast, bc.slow, bc.thr, bc.confirm)[-1]) if len(q) > bc.slow else 0)
        bf, bs = bc.bond_fast or bc.fast, bc.bond_slow or bc.slow
        bt = bc.thr if bc.bond_thr is None else bc.bond_thr
        self.tb = LiveTrend(bf, bs, bt, self.confirm_s)
        if bond in self.bars:
            b = self.bars[bond].ffill().to_numpy()
            self.tb.warm(b, int(_trend(b, bf, bs, bt, bc.confirm)[-1]) if len(b) > bs else 0)
        self.side = 0
        self.rank: dict = {}
        self._rerank()

    # ---------------------------------------------------------------- bars / ranking
    def _rerank(self):
        S = self.bars[self.names].ffill(limit=3)
        q = self.bars[self.hedge]
        tail = max(self.bc.beta_win + 2, 4 * self.bc.z_win + 2)
        b = capture_betas(S.tail(tail + self.bc.beta_win), q.tail(tail + self.bc.beta_win), self.bc.beta_win)
        z = residual_z(S.tail(tail + self.bc.beta_win), q.tail(tail + self.bc.beta_win), b["beta"], self.bc.z_win)
        sl, ss = scores(b, self.bc)
        last = lambda df: df.iloc[-1] if len(df) else pd.Series(dtype=float)
        self.rank = {"beta": last(b["beta"]), "beta_up": last(b["beta_up"]), "beta_dn": last(b["beta_dn"]),
                     "corr": last(b["corr"]), "long": last(sl), "short": last(ss), "z": last(z),
                     "asof": str(self.bars.index[-1])}

    def _roll_bar(self, now: datetime, prices: dict):
        bucket = int(now.timestamp() // self.bar_s)
        if self.bucket is None:
            self.bucket = bucket
        if bucket != self.bucket and self.cur:
            ts = pd.Timestamp(self.bucket * self.bar_s + self.bar_s, unit="s", tz="UTC")
            row = {c: self.cur.get(c, np.nan) for c in self.bars.columns}
            self.bars.loc[ts] = row
            self.bars = self.bars.iloc[-len(self.bars):]
            self.tq.commit(row.get(self.hedge, np.nan))
            if self.bond_sym in row:
                self.tb.commit(row.get(self.bond_sym, np.nan))
            self._rerank()
            self.cur = {}
        self.bucket = bucket
        for c in self.bars.columns:
            if prices.get(c):
                self.cur[c] = prices[c]

    def regime(self, prices: dict, ts: float) -> int:
        qs = self.tq.update(prices.get(self.hedge), ts)
        bs = self.tb.update(prices.get(self.bond_sym), ts) if self.bc.bond_filter else 0
        if self.bc.bond_filter and self.tb.n < self.tb.slow:
            return 0                                     # no bond data yet: stay flat
        on = qs > 0 and (bs < 0 if self.bc.bond_filter else True)
        off = qs < 0 and (bs > 0 if self.bc.bond_filter else True)
        return 1 if on else (-1 if off and self.bc.reverse else 0)

    def dollar_beta(self, t: str, prices: dict) -> float:
        b = self.rank.get("beta", {}).get(t, np.nan) if len(self.rank.get("beta", [])) else np.nan
        ph, pt = prices.get(self.hedge), prices.get(t)
        return float(b * pt / ph) if (b == b and ph and pt) else float("nan")

    def candidates(self, side: int, prices: dict) -> list[str]:
        sc = self.rank.get("long" if side > 0 else "short")
        if sc is None or not len(sc):
            return []
        sc = sc.dropna().sort_values(ascending=False)
        out = []
        for t in sc.index:
            if not prices.get(t):
                continue
            if self.p.sizing in SHARE_MODES and self.bc.min_dollar_beta > 0 \
                    and not (self.dollar_beta(t, prices) >= self.bc.min_dollar_beta):
                continue
            out.append(t)
        return out

    def net_qqq(self, t: str, q_t: float, q_h: float, prices: dict) -> float:
        b = self.rank["beta"].get(t, np.nan) if len(self.rank.get("beta", [])) else np.nan
        b = b if b == b else 1.0
        return float(b * q_t * prices.get(t, 0.0) + q_h * prices.get(self.hedge, 0.0))

    # ---------------------------------------------------------------- main
    def tick(self, now: datetime, prices: dict, ages: Optional[dict] = None):
        if isinstance(self.broker, PaperBroker):
            self.broker.update_market(prices, now)
        ts = now.timestamp()
        self._roll_bar(now, prices)
        self._accrue_funding(prices, ts)
        eq = (self.pf.equity(prices) if prices else self.pf.capital) + self.funding_total()
        self.risk.on_equity(eq, now)
        can_trade = self.p.trade_hours == "always" or us_hours(now)
        side = self.regime(prices, ts)
        if side != self.side:
            log.info("REGIME %s -> %s (QQQ %+d, bond %+d)", self.side, side, self.tq.state, self.tb.state)
            self.side = side
            self._dirty = True
        opnl = self.open_pnl(prices)
        zr = self.rank.get("z", pd.Series(dtype=float))
        for t, pr in self.pairs.items():
            if pr.status not in ("open", "exit_pending") or not prices.get(t) or not prices.get(self.hedge):
                continue
            pnl = opnl.get(t, 0.0)
            pr.peak = max(pr.peak, pnl)
            g0 = abs(pr.q_t * pr.entry_t) + abs(pr.q_h * pr.entry_h)
            z = float(zr.get(t, np.nan)) if len(zr) else float("nan")
            why = None
            if self.risk.halted:
                why = f"halt: {self.risk.halted}"
            elif pr.side != side:
                why = "regime flip: " + {1: "risk-on", -1: "risk-off", 0: "flat"}[side]
            elif self.bc.stop > 0 and pnl < -self.bc.stop * g0:
                why = f"stop -{self.bc.stop:.1%}"
            elif self.bc.trail > 0 and pr.peak > 0 and pr.peak - pnl > self.bc.trail * g0:
                why = f"trailing stop {self.bc.trail:.1%}"
            elif self.bc.z_break > 0 and z == z and pr.side * z < -self.bc.z_break:
                why = f"residual z breakdown ({z:+.2f})"
            if why and (can_trade or self.risk.halted):
                self._close(t, now, prices, z if z == z else 0.0, why)
        if side != 0 and can_trade and self.risk.can_open and not self.risk.halted:
            held = self.n_open()
            for t in self.candidates(side, prices):
                if held >= self.bc.top_k:
                    break
                if self.pairs[t].status != "flat":
                    continue
                beta = float(self.rank["beta"].get(t, 1.0))
                self._open(t, ts, prices, float(zr.get(t, 0.0)) if len(zr) else 0.0, {"beta": beta}, side)
                pr = self.pairs[t]
                if pr.status == "open":
                    pr.features = {"beta": beta, "beta_up": float(self.rank["beta_up"].get(t, np.nan)),
                                   "beta_dn": float(self.rank["beta_dn"].get(t, np.nan)),
                                   "net_qqq_usd": self.net_qqq(t, pr.q_t, pr.q_h, prices),
                                   "dollar_beta": self.dollar_beta(t, prices), "regime": side}
                    held += 1
        self._publish(now, ts, prices, eq, can_trade, ages)

    def board(self, prices: dict, ages: Optional[dict]) -> dict:
        out = {}
        R = self.rank
        longs = self.candidates(1, prices)          # eligible ranking (incl. the 1:1 $-beta filter)
        shorts = self.candidates(-1, prices)
        for t in self.names:
            pr = self.pairs[t]
            g = lambda k: (None if not len(R.get(k, [])) or R[k].get(t) != R[k].get(t) or R[k].get(t) is None
                           else float(R[k].get(t)))
            bu, bd = g("beta_up"), g("beta_dn")
            out[t] = {"px": prices.get(t), "beta": g("beta"), "beta_up": bu, "beta_dn": bd, "corr": g("corr"),
                      "capture": (bu / bd) if (bu and bd and bd > 0) else None, "z": g("z"),
                      "dollar_beta": self.dollar_beta(t, prices),
                      "rank_long": longs.index(t) + 1 if t in longs else None,
                      "rank_short": shorts.index(t) + 1 if t in shorts else None,
                      "status": pr.status, "side": pr.side if pr.status != "flat" else 0,
                      "allowed": True, "age_s": (ages or {}).get(t)}
        return out

    def _publish(self, now, ts, prices, eq, can_trade, ages):
        want = self._desired()
        if any(want.get(s, 0) != self.pf.qty(s) for s in want):
            self.oms.rebalance(want, prices, now, lead=None, basket=True, signature="beta-capture")
            self._dirty = True
        if ts - self.last_live >= self.p.live_every_s or self._dirty:
            board = self.board(prices, ages)
            opnl = self.open_pnl(prices)
            realized = sum(x["pnl"] for x in self.trades)
            top_l = [t for t in self.candidates(1, prices)][:self.bc.top_k]
            top_s = [t for t in self.candidates(-1, prices)][:self.bc.top_k] if self.bc.reverse else []
            pairs = {}
            for t, p in self.pairs.items():
                if p.status != "flat":
                    d = asdict(p)
                    d["net_qqq_usd"] = self.net_qqq(t, p.q_t, p.q_h, prices)
                    pairs[t] = d
            self.live = {"ts": now.isoformat(), "strategy": "beta_capture", "board": board, "prices": prices,
                         "open_pnl": opnl, "realized": realized, "unrealized": sum(opnl.values()),
                         "equity_book": eq, "equity": self.pf.capital + realized + sum(opnl.values()),
                         "can_trade": can_trade, "halted": self.risk.halted, "allowed": sorted(self.names),
                         "pairs": pairs, "trades": self.trades[-200:], "params": asdict(self.p),
                         "bc": self.bc.to_dict(), "hedge": self.hedge, "capital": self.pf.capital,
                         "n_open": self.n_open(), "funding": self.funding_rates,
                         "regime": {"side": self.side, "label": {1: "RISK-ON", -1: "RISK-OFF", 0: "FLAT"}[self.side],
                                    "qqq": self.tq.view(), "bond": self.tb.view(), "bond_symbol": self.bond_sym,
                                    "bond_filter": self.bc.bond_filter, "reverse": self.bc.reverse,
                                    "confirm_s": self.confirm_s, "bar_s": self.bar_s, "bars_asof": self.rank.get("asof"),
                                    "top_long": top_l, "top_short": top_s},
                         "net_qqq_usd": sum(d["net_qqq_usd"] for d in pairs.values() if not d.get("shadow")),
                         "risk": self._risk_view(prices, board, eq),
                         "ml": {"active": False, "version": None, "guard": None,
                                "note": "ML meta-filter applies to the z-score modes only"}}
            self.j.put("perp_live", self.live)
            self.last_live = ts
        if ts - self.last_mark >= 60:
            self.j.mark(now.isoformat(), self.live.get("equity", eq), self.pf.gross(prices), self.pf.net(prices))
            self.last_mark = ts
        self._save()
