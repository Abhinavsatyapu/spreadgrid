"""Continuous live stat arb on Hyperliquid perp prices: any ticker vs QQQ (hedged with XYZ100).

Signal (per ticker, on EVERY live price update)
  rolling beta  OLS of ln(stock) on ln(QQQ) over the previous 252 daily closes (out-of-sample:
                the fit never includes the point being scored); return beta for the beta band
  live z        today's live perp prices scored against that fit, standardised by the previous
                252 out-of-sample daily spreads. Re-fitted after every US close.
Rules (config/live_rules.json, chosen by walk-forward; see README "Final rules")
  ENTRY  z >= +entry for `confirm_s` seconds in a row, ticker passes the gate, beta 0.3-5, fewer
         than `max_open` pairs open, (optional) ML meta-filter approves
         -> BUY the stock perp + SHORT the QQQ hedge together
  EXIT   z <= +exit for `confirm_s` seconds (held >= min_hold_s), or the time stop -> close both
  Sizing default = 1 share-equivalent of the stock vs 1 share-equivalent of QQQ ("shares"); set
  sizing="notional" for $unit per leg. Paper fills at the live mid +/- slippage + taker fee;
  hourly funding is accrued on both legs from Hyperliquid's live funding rates.
Evaluating the daily rules continuously with a confirmation window is NOT the backtested timing.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, time as dtime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .approval import make_approval
from .brokers.base import Broker
from .brokers.paper import PaperBroker
from .config import EngineConfig
from .journal import Journal
from .models import Position
from .oms import OrderManager
from .portfolio import Portfolio
from .risk import RiskManager
from .signals import fast_z

log = logging.getLogger("spreadgrid.perp")
NY = ZoneInfo("America/New_York")


@dataclass
class Pair:
    ticker: str
    status: str = "flat"            # flat | entry_pending | open | exit_pending
    since: float = 0.0              # when the pending condition started (epoch s)
    opened: float = 0.0
    q_t: int = 0
    q_h: int = 0
    entry_t: float = 0.0
    entry_h: float = 0.0
    z_open: float = 0.0
    funding: float = 0.0            # funding accrued on both legs (+ = received)
    side: int = 0                   # +1 long stock / short QQQ, -1 short stock / long QQQ
    pend_side: int = 0              # direction of the pending entry
    beta_open: float = 0.0          # hedge beta at entry (beta sizing: resize when it drifts > band)
    ml_p: Optional[float] = None
    shadow: bool = False            # ML vetoed: tracked for the guard, no orders
    features: Optional[dict] = None # feature row at entry (for retraining the ML filter)
    peak: float = 0.0               # best open P&L so far (beta_capture trailing stop)


@dataclass
class PerpParams:
    entry_z: float = 1.0
    exit_z: float = 0.5
    side: str = "both"              # "both" (user spec: z>=+1 long stock, z<=-1 short stock) | "long" (one-sided momentum)
    trend_filter: bool = False      # option: long stock only when QQQ > its trend_ma-day MA, short only below
    trend_ma: int = 200
    beta_band: float = 0.10         # beta sizing: resize the QQQ leg only when beta moves > 10%
    confirm_s: float = 600.0        # condition must hold this long (filters tick noise)
    min_hold_s: float = 3600.0
    max_hold_s: float = 0.0         # time stop (0 = off)
    sizing: str = "shares"          # "shares" (unit_shares : hedge_shares) | "notional" ($unit per leg) | "beta" (QQQ = beta x $unit)
    unit_shares: float = 1.0        # 1 MU ...
    hedge_shares: float = 1.0       # ... vs 1 QQQ (stock-equivalent units)
    unit: float = 10_000.0          # $ per leg when sizing="notional"
    max_open: int = 10              # portfolio cap on simultaneously open pairs
    trade_hours: str = "always"     # "always" (perps trade 24/7) | "us" (09:30-16:00 ET weekdays)
    beta_min: float = 0.3
    beta_max: float = 5.0
    slippage_bps: float = 3.0
    fee_bps: float = 4.5            # Hyperliquid taker fee per side
    funding: bool = True            # accrue hourly funding on open legs
    use_ml: bool = False            # ML meta-filter (only if the model passed validation)
    live_every_s: float = 2.0       # dashboard snapshot cadence (journal write)
    save_every_s: float = 15.0      # state checkpoint cadence (also on every open/close)


def us_hours(now: datetime) -> bool:
    ny = now.astimezone(NY)
    return ny.weekday() < 5 and dtime(9, 30) <= ny.time() < dtime(16, 0)


def snapshot_from_history(t: np.ndarray, h: np.ndarray, n: int = 252, zwin: int = 0) -> Optional[dict]:
    """Vectorised equivalent of signals.fast_snapshot(RollingSpread warmed on these closes):
    level coefficients from the LAST n bars (applied to the next, live, point) and the mean/sd of
    the previous `zwin` out-of-sample spreads. O(len) instead of len x lstsq."""
    zwin = zwin or n
    ok = np.isfinite(t) & np.isfinite(h) & (t > 0) & (h > 0)
    t, h = np.log(t[ok]), np.log(h[ok])
    if len(t) < n + zwin:
        return None
    y, x = pd.Series(t), pd.Series(h)
    cov = x.rolling(n).cov(y).shift(1)
    var = x.rolling(n).var().shift(1)
    b = cov / var
    a = y.rolling(n).mean().shift(1) - b * x.rolling(n).mean().shift(1)
    sp = (y - a - b * x).to_numpy()[-zwin:]
    if np.isnan(sp).any():
        return None
    yy, xx = t[-n:], h[-n:]
    X = np.column_stack([np.ones(n), xx])
    coef, *_ = np.linalg.lstsq(X, yy, rcond=None)
    ry, rx = np.diff(yy), np.diff(xx)
    rb = float(np.cov(rx, ry)[0, 1] / np.var(rx, ddof=1)) if np.var(rx) > 0 else float("nan")
    sd = float(np.std(sp, ddof=1))
    if sd <= 1e-12:
        return None
    zs = (sp[-20:] - sp.mean()) / sd                 # recent daily z (for z velocity features)
    return {"coef": coef, "mean": float(sp.mean()), "sd": sd, "beta": rb, "z_hist": zs.tolist()}


class PerpLiveEngine:
    def __init__(self, base: EngineConfig, tickers: list[str], history: pd.DataFrame, broker: Broker,
                 journal: Journal, allowed: set, params: PerpParams = PerpParams(), ml=None, guard=None,
                 mirror=None, funding_src=None, features_src=None):
        self.cfg, self.p = base, params
        self.hedge = base.hedge
        self.tickers = [t for t in tickers if t in history and t != self.hedge]
        self.broker, self.j = broker, journal
        self.allowed = set(allowed)
        self.risk = RiskManager(base.risk, clock=time.time)
        self.pf = Portfolio(base.risk.capital, base.costs.borrow_rate_annual, 252 * 24 * 60)
        self.oms = OrderManager(broker, self.risk, self.pf, journal, base.execution, make_approval("auto"),
                                use_market_orders=isinstance(broker, PaperBroker))
        self.pairs = {t: Pair(t) for t in self.tickers}
        self.trades: list[dict] = []
        self.live: dict = {}
        self.last_mark = self.last_live = self.last_save = self.last_fund = 0.0
        self.rolled_on = None
        self.n = base.spread.lookback
        self.zwin = base.spread.zwin or base.spread.lookback
        keep = self.n + self.zwin + 5
        cols = [self.hedge] + self.tickers + ([base.bond] if base.bond and base.bond in history else [])
        self.hist = history[cols].dropna(subset=[self.hedge]).tail(max(keep, 260))
        self.history_end = self.hist.index[-1]
        self.snaps = self._snapshots()
        self.hedge_ma = self._hedge_ma()
        self.ml, self.guard, self.mirror = ml, guard, mirror
        self.funding_src = funding_src              # callable -> {ticker: hourly rate}
        self.features_src = features_src            # callable(ticker) -> daily feature row (dict)
        self.funding_rates: dict = {}
        self._dirty = False
        self._restore()

    def _snapshots(self) -> dict:
        h = self.hist[self.hedge].to_numpy(float)
        return {t: snapshot_from_history(self.hist[t].to_numpy(float), h, self.n, self.zwin) for t in self.tickers}

    # ---------------------------------------------------------------- state
    def _restore(self):
        st = self.j.get("perp_state") or {}
        fields_ = set(Pair.__dataclass_fields__)
        for t, d in (st.get("pairs") or {}).items():
            if t in self.pairs:
                self.pairs[t] = Pair(**{k: v for k, v in d.items() if k in fields_})
        self.trades = [{k: v for k, v in r.items() if k != "_id"} for r in self.j.trades(1000)] or st.get("trades", [])
        for s, (q, a) in (self.j.get("book") or {}).items():
            self.pf.positions[s] = Position(s, int(q), float(a))
        if isinstance(self.broker, PaperBroker) and not self.broker.positions():
            self.broker._pos = {s: p.qty for s, p in self.pf.positions.items() if p.qty}
        self.pf.capital = st.get("capital", self.pf.capital)
        if self.pf.positions or self.trades:
            log.info("restored book %s and %d trades", self.pf.qtys(), len(self.trades))

    def _save(self, force: bool = False):
        now = time.time()
        if not force and not self._dirty and now - self.last_save < self.p.save_every_s:
            return
        self.j.put("perp_state", {"pairs": {t: asdict(p) for t, p in self.pairs.items() if p.status != "flat" or p.shadow},
                                  "capital": self.pf.capital})
        self.j.put("book", {s: [p.qty, p.avg_price] for s, p in self.pf.positions.items() if p.qty})
        if self.guard is not None:
            self.j.put("ml_guard", self.guard.state())
        self.last_save, self._dirty = now, False

    # ---------------------------------------------------------------- helpers
    def _desired(self) -> dict:
        want = {t: self.pairs[t].q_t for t in self.tickers if not self.pairs[t].shadow}
        want[self.hedge] = sum(p.q_h for p in self.pairs.values() if not p.shadow)
        return want

    def _cost(self, notional: float) -> float:
        return abs(notional) * (self.p.slippage_bps + self.p.fee_bps) / 1e4

    def size(self, pt: float, ph: float, side: int = 1, beta: float = 1.0) -> tuple[int, int]:
        """Whole share-equivalents (the OMS and the paper broker trade integers), signed by side."""
        if self.p.sizing == "shares":
            qt, qh = int(round(self.p.unit_shares)), int(round(self.p.hedge_shares))
        elif self.p.sizing == "shares_scaled":                 # 1:1 share count, QQQ leg ~= $unit
            qt = qh = max(1, int(round(self.p.unit / ph)))
        elif self.p.sizing == "beta":
            b = abs(beta) if beta == beta and beta else 1.0
            qt, qh = int(round(self.p.unit / pt)), int(round(b * self.p.unit / ph))
        else:
            qt, qh = int(round(self.p.unit / pt)), int(round(self.p.unit / ph))
        return side * qt, -side * qh

    def trend_up(self, hp: Optional[float]) -> Optional[bool]:
        """QQQ above its trend_ma-day average (history closes + the live price as today)."""
        if self.hedge_ma is None or not hp:
            return None
        return hp > self.hedge_ma

    def n_open(self) -> int:
        return sum(1 for p in self.pairs.values() if p.status in ("open", "exit_pending") and not p.shadow)

    def _feature_row(self, t: str, z: float, sn: dict) -> Optional[dict]:
        if not self.features_src:
            return None
        try:
            row = dict(self.features_src(t))
        except Exception:
            return None
        zh = sn.get("z_hist") or []
        row.update({"z": z, "beta": sn["beta"],
                    "z_vel5": z - zh[-5] if len(zh) >= 5 else np.nan,
                    "z_vel20": z - zh[-20] if len(zh) >= 20 else np.nan,
                    "funding": self.funding_rates.get(t, 0.0) * 24 * 365})
        return {k: (None if v != v else float(v)) for k, v in row.items() if isinstance(v, (int, float))}

    def _ml_ok(self, row: Optional[dict]) -> tuple[bool, Optional[float]]:
        if not (self.p.use_ml and self.ml is not None and (self.guard is None or self.guard.enabled)) or row is None:
            return True, None
        try:
            ok, p = self.ml.take({k: (np.nan if v is None else v) for k, v in row.items()})
            return ok, p
        except Exception:
            log.exception("ML filter failed; rules-only for this entry")
            return True, None

    def _open(self, t, now, prices, z, sn, side: int = 1):
        pt, ph = prices[t], prices[self.hedge]
        q_t, q_h = self.size(pt, ph, side, sn.get("beta", 1.0))
        if q_t == 0 or q_h == 0 or (q_t > 0) == (q_h > 0):
            return
        row = self._feature_row(t, z, sn)
        ok, p = self._ml_ok(row)
        pr = self.pairs[t]
        pr.features = row
        pr.status, pr.opened, pr.q_t, pr.q_h = "open", now, q_t, q_h
        pr.entry_t, pr.entry_h, pr.z_open, pr.funding, pr.ml_p, pr.shadow = pt, ph, z, 0.0, p, not ok
        pr.side, pr.pend_side, pr.beta_open = side, 0, float(sn.get("beta", 1.0))
        self._dirty = True
        a, b = ("BUY", "SHORT") if side > 0 else ("SHORT", "BUY")
        log.info("%s %s: %s %g %s @ %.2f, %s %g %s @ %.2f (z %.2f%s)", "SHADOW (ML veto)" if not ok else "OPEN",
                 t, a, abs(q_t), t, pt, b, abs(q_h), self.hedge, ph, z, f", ml p {p:.2f}" if p is not None else "")

    def _close(self, t, now, prices, z, why):
        pr = self.pairs[t]
        pt, ph = prices[t], prices[self.hedge]
        gross = pr.q_t * (pt - pr.entry_t) + pr.q_h * (ph - pr.entry_h)
        costs = self._cost(pr.q_t * pr.entry_t) + self._cost(pr.q_h * pr.entry_h) \
            + self._cost(pr.q_t * pt) + self._cost(pr.q_h * ph)
        pnl = gross - costs + pr.funding
        rec = {"ticker": t, "opened": datetime.fromtimestamp(pr.opened, timezone.utc).isoformat(),
               "closed": now.isoformat(), "q_t": pr.q_t, "entry_t": pr.entry_t, "exit_t": pt,
               "q_h": pr.q_h, "entry_h": pr.entry_h, "exit_h": ph, "z_open": pr.z_open,
               "z_close": z, "gross": gross, "costs": costs, "funding": pr.funding, "pnl": pnl, "why": why,
               "ml_p": pr.ml_p, "shadow": pr.shadow, "sizing": self.p.sizing, "features": pr.features,
               "side": "long stock / short " + self.hedge if pr.side >= 0 else "short stock / long " + self.hedge}
        if self.guard is not None and pr.ml_p is not None:
            self.guard.record(not pr.shadow, pnl)
        if not pr.shadow:
            self.trades.append(rec)
        self.j.trade(rec)
        if self.mirror is not None:
            self.mirror.kick()
        log.info("CLOSE %s%s (%s): P&L %+.2f", t, " [shadow]" if pr.shadow else "", why, pnl)
        self.pairs[t] = Pair(t)
        self._dirty = True

    def _accrue_funding(self, prices, ts):
        dt = ts - self.last_fund if self.last_fund else 0.0
        self.last_fund = ts
        if not self.p.funding or dt <= 0:
            return
        if self.funding_src is not None:
            try:
                self.funding_rates = self.funding_src() or self.funding_rates
            except Exception:
                pass
        rh = self.funding_rates.get(self.hedge, 0.0)
        for t, pr in self.pairs.items():
            if pr.status in ("open", "exit_pending") and t in prices:
                rt = self.funding_rates.get(t, 0.0)
                # positive rate: longs pay shorts (per hour, on notional)
                pr.funding += (-pr.q_t * prices[t] * rt - pr.q_h * prices[self.hedge] * rh) * dt / 3600.0

    def open_pnl(self, prices) -> dict:
        out = {}
        for t, pr in self.pairs.items():
            if pr.q_t and not pr.shadow and t in prices and self.hedge in prices:
                g = pr.q_t * (prices[t] - pr.entry_t) + pr.q_h * (prices[self.hedge] - pr.entry_h)
                out[t] = g - self._cost(pr.q_t * pr.entry_t) - self._cost(pr.q_h * pr.entry_h) + pr.funding
        return out

    def _hedge_ma(self) -> Optional[float]:
        h = self.hist[self.hedge].dropna() if self.hedge in self.hist else pd.Series(dtype=float)
        n = self.p.trend_ma
        return float(h.tail(n).mean()) if len(h) >= n else None

    def _resize_hedge(self, t: str, prices: dict, beta: float):
        """Beta sizing: re-size the QQQ leg when beta moved more than beta_band since entry (rule card)."""
        pr = self.pairs[t]
        new_qh = -(pr.side or 1) * int(round(abs(beta) * self.p.unit / prices[self.hedge]))
        if new_qh and new_qh != pr.q_h:
            # book the P&L of the old hedge quantity at the current price into the entry price
            ph = prices[self.hedge]
            pr.entry_h = (pr.q_h * pr.entry_h + (new_qh - pr.q_h) * ph) / new_qh
            pr.funding -= self._cost((new_qh - pr.q_h) * ph)        # carry field also holds resize costs
            log.info("RESIZE %s hedge %d -> %d (beta %.2f -> %.2f)", t, pr.q_h, new_qh, pr.beta_open, beta)
            pr.q_h, pr.beta_open = new_qh, float(beta)
            self._dirty = True

    def funding_total(self) -> float:
        return sum(t.get("funding", 0.0) or 0.0 for t in self.trades) + \
            sum(p.funding for p in self.pairs.values() if p.status in ("open", "exit_pending") and not p.shadow)

    def _risk_view(self, prices: dict, board: dict, eq: float) -> dict:
        """Exposure + limits for the dashboard risk panel (net beta-$ = QQQ-equivalent dollars)."""
        gross = net = beta_usd = 0.0
        syms = set(self.tickers) | {self.hedge}
        for s_ in syms:
            q = self.pf.qty(s_)
            px = prices.get(s_)
            if not q or not px:
                continue
            v = q * px
            gross += abs(v)
            net += v
            b = 1.0 if s_ == self.hedge else (board.get(s_, {}).get("beta") or 0.0)
            beta_usd += v * (b if b == b else 0.0)
        l = self.risk.l
        return {"gross": gross, "net": net, "net_beta_usd": beta_usd, "capital": l.capital,
                "gross_lev": gross / l.capital if l.capital else 0.0, "max_gross_lev": l.max_gross_leverage,
                "day_start_equity": self.risk.day_start_equity, "peak_equity": self.risk.peak_equity,
                "day_pnl": eq - self.risk.day_start_equity, "dd": eq - self.risk.peak_equity,
                "max_daily_loss_pct": l.max_daily_loss_pct, "max_drawdown_pct": l.max_drawdown_pct,
                "halted": self.risk.halted, "day_halted": str(self.risk.day_halted) if self.risk.day_halted else None,
                "kill_file": l.kill_file}

    # ---------------------------------------------------------------- main
    def roll_day(self, now: datetime, prices: dict):
        """After the US close: today's prices become the newest daily bar; re-fit every ticker."""
        day = pd.Timestamp(now.astimezone(NY).date())
        row = {c: prices.get(c, np.nan) for c in self.hist.columns}
        self.hist.loc[day] = row
        self.hist = self.hist.tail(len(self.hist))
        self.snaps = self._snapshots()
        self.hedge_ma = self._hedge_ma()
        self.rolled_on = now.astimezone(NY).date()
        log.info("daily bar committed for %s", self.rolled_on)

    def tick(self, now: datetime, prices: dict, ages: Optional[dict] = None):
        if isinstance(self.broker, PaperBroker):
            self.broker.update_market(prices, now)
        ny = now.astimezone(NY)
        if ny.weekday() < 5 and ny.time() >= dtime(16, 1) and self.rolled_on != ny.date() \
                and pd.Timestamp(ny.date()) > self.history_end:
            self.roll_day(now, prices)
            self.history_end = pd.Timestamp(ny.date())
        ts = now.timestamp()
        self._accrue_funding(prices, ts)
        eq = self.pf.equity(prices) if prices else self.pf.capital
        eq += self.funding_total()                      # the paper book does not see funding; risk must
        self.risk.on_equity(eq, now)
        can_trade = self.p.trade_hours == "always" or us_hours(now)
        hp = prices.get(self.hedge)
        up = self.trend_up(hp)
        board = {}
        for t in self.tickers:
            pr = self.pairs[t]
            px = prices.get(t)
            sn = self.snaps.get(t)
            if not px or not hp or sn is None:
                board[t] = {"status": pr.status, "z": None, "px": px, "allowed": t in self.allowed}
                continue
            z, beta = fast_z(sn, px, [hp]), sn["beta"]
            ok_beta = self.p.beta_min <= abs(beta) <= self.p.beta_max if beta == beta else False
            if self.risk.halted and pr.status in ("open", "exit_pending"):
                self._close(t, now, prices, z, f"halt: {self.risk.halted}")
            elif pr.status in ("flat", "entry_pending"):
                want = 1 if z >= self.p.entry_z else (-1 if (z <= -self.p.entry_z and self.p.side == "both") else 0)
                if want and self.p.trend_filter and up is not None:
                    want = want if (want > 0) == up else 0
                cond = (want != 0 and t in self.allowed and ok_beta and can_trade
                        and self.risk.can_open and self.n_open() < self.p.max_open)
                if not cond or (pr.status == "entry_pending" and pr.pend_side != want):
                    pr.status, pr.since, pr.pend_side = ("entry_pending", ts, want) if cond else ("flat", 0.0, 0)
                elif pr.status == "flat":
                    pr.status, pr.since, pr.pend_side = "entry_pending", ts, want
                elif ts - pr.since >= self.p.confirm_s:
                    self._open(t, ts, prices, z, sn, want)
            else:
                held = ts - pr.opened
                sd = pr.side or 1
                if self.p.max_hold_s and held >= self.p.max_hold_s and can_trade:
                    self._close(t, now, prices, z, "time stop")
                else:
                    if self.p.sizing == "beta" and pr.status == "open" and not pr.shadow and beta == beta and pr.beta_open \
                            and abs(abs(beta) / abs(pr.beta_open) - 1) > self.p.beta_band and can_trade:
                        self._resize_hedge(t, prices, beta)
                    back = (z <= self.p.exit_z) if sd > 0 else (z >= -self.p.exit_z)     # back inside the band / flipped
                    cond = back and can_trade and held >= self.p.min_hold_s
                    if not cond:
                        pr.status, pr.since = "open", 0.0
                    elif pr.status == "open":
                        pr.status, pr.since = "exit_pending", ts
                    elif ts - pr.since >= self.p.confirm_s:
                        self._close(t, now, prices, z, ("z back inside ±%g" % self.p.exit_z) if abs(z) <= self.p.exit_z
                                    else "z flipped sign")
            pr = self.pairs[t]
            board[t] = {"z": z, "beta": beta, "px": px, "status": pr.status, "allowed": t in self.allowed,
                        "side": pr.side if pr.status in ("open", "exit_pending") else pr.pend_side,
                        "pending_s": (ts - pr.since) if pr.status.endswith("pending") else None,
                        "age_s": (ages or {}).get(t), "shadow": pr.shadow}
        want = self._desired()
        if any(want.get(s, 0) != self.pf.qty(s) for s in want):
            self.oms.rebalance(want, prices, now, lead=None, basket=True, signature="perp-live")
            self._dirty = True
        if ts - self.last_live >= self.p.live_every_s or self._dirty:
            opnl = self.open_pnl(prices)
            realized = sum(x["pnl"] for x in self.trades)
            self.live = {"ts": now.isoformat(), "board": board, "prices": prices, "open_pnl": opnl,
                         "realized": realized, "unrealized": sum(opnl.values()), "equity_book": eq,
                         "equity": self.pf.capital + realized + sum(opnl.values()),
                         "can_trade": can_trade, "halted": self.risk.halted, "allowed": sorted(self.allowed),
                         "pairs": {t: asdict(p) for t, p in self.pairs.items() if p.status != "flat"},
                         "trades": self.trades[-200:], "params": asdict(self.p), "hedge": self.hedge,
                         "capital": self.pf.capital, "n_open": self.n_open(), "funding": self.funding_rates,
                         "trend": {"up": up, "ma": self.hedge_ma, "ma_days": self.p.trend_ma, "filter": self.p.trend_filter},
                         "risk": self._risk_view(prices, board, eq),
                         "ml": {"active": bool(self.p.use_ml and self.ml is not None and (self.guard is None or self.guard.enabled)),
                                "version": getattr(self.ml, "version", None),
                                "guard": self.guard.state() if self.guard is not None else None}}
            self.j.put("perp_live", self.live)
            self.last_live = ts
        if ts - self.last_mark >= 60:
            self.j.mark(now.isoformat(), self.live.get("equity", eq), self.pf.gross(prices), self.pf.net(prices))
            self.last_mark = ts
        self._save()
