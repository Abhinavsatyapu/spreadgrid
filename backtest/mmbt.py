"""
Market-making / grid backtester
================================
Replicates the logic of grid-bot-main/server.js ("CURRENT") and compares it with
inventory-aware variants that re-price spreads/targets as inventory builds up.

Model
-----
* 1-minute price path. A resting limit BUY fills if the minute's low <= its price,
  a SELL if the minute's high >= its price. Fills at the limit price (maker fee).
* Inventory q can be negative: it is measured relative to a base holding
  (on spot you hold SOL and the bot sells out of it => "short" vs baseline).
* PnL = cash + q * price + perp-hedge PnL - fees. At the end the open inventory
  and hedge are closed at market with taker fee, so PnL is fully realised.
* Funding on the perp hedge is ignored.
"""
from __future__ import annotations
import math, json
import numpy as np
from dataclasses import dataclass, field

# --------------------------------------------------------------------------- #
#  Config
# --------------------------------------------------------------------------- #
@dataclass
class Cfg:
    spacing: float = 0.5        # avgSellSpacing == avgBuySpacing ($)
    target: float = 0.5         # targetSpread ($)
    qty: float = 1.0            # qtyPerStep (SOL)
    levels: int = 3             # orders per side (bot uses 3)
    distance: float = 10.0      # emergency-stop distance ($) -> current bot
    maker_fee: float = 0.0002   # 0.02 %
    taker_fee: float = 0.0005   # 0.05 %
    tick: float = 0.01

    # ---- strategy switches ----
    mode: str = "current"       # "current" | "skew"
    hedge: str = "none"         # "none" | "long80" (current bot) | "band" (two-sided)
    hedge_ratio: float = 0.8
    hedge_threshold: float = 1.0
    hedge_band: float = 5.0     # band mode: hedge |q| beyond this
    auto_restart: bool = True   # current: after emergency stop, re-centre & continue

    # ---- inventory-aware ("skew") parameters ----
    q_max: float = 10.0         # hard inventory cap (SOL)
    skew: float = 3.0           # centre shift at |q|=q_max, in spacings
    widen: float = 1.0          # extra spacing on accumulating side at |q|=q_max (x)
    size_up: float = 1.0        # extra size on reducing side at |q|=q_max (x)
    trend_filter: bool = False
    ema_fast: int = 60
    ema_slow: int = 360
    trend_k: float = 4.0        # |ema_f-ema_s| > trend_k*spacing => trending
    unwind: bool = False
    stop_spacings: float = 8.0  # adverse move beyond avg cost (spacings) => unwind
    max_age_min: int = 12*60    # inventory older than this (|q|>q_max/2) => unwind
    unwind_frac: float = 0.2
    unwind_every: int = 15

    long_only: bool = False
    session_flat: bool = False  # current-mode variant: flatten at the close
    fill_through: float = 0.0   # limit fills only if price trades THROUGH it by this much ($)
    taker_slip: float = 0.0     # $ slippage per share on market orders
    # ---- AUTO-TUNE (all derived from the ticker's own data) ----
    auto: bool = False
    retune_every: int = 15      # minutes
    vol_win: int = 240          # minutes of 1m returns for realised vol
    horizon_min: float = 30     # spacing = k * sigma_1m * price * sqrt(horizon)
    k_spacing: float = 1.0
    fee_mult: float = 3.0       # spacing >= fee_mult * round-trip maker fee
    notional_step: float = 100  # $ per grid step  -> qty = notional / price
    cap_steps: int = 5          # max inventory = cap_steps * qty (calm)
    cap_steps_trend: int = 3    # ... when |trend t-stat| > trend_t/1.5
    trend_win: int = 120
    trend_t: float = 2.0        # |t| above this => stop adding against the trend

    # ---- TREND-ADAPTIVE ASYMMETRY (signal s = clip(t / trend_t, -1, 1), updated every minute) ----
    trend_skew: float = 0.0     # shift reservation price by trend_skew * s * spacing (downtrend -> quotes lower)
    trend_widen: float = 0.0    # spacing on the against-trend side x (1 + trend_widen*|s|)
    trend_size: float = 0.0     # against-trend size x (1 - trend_size*|s|), with-trend size x (1 + trend_size*|s|)
    trend_gate: bool = True     # |t| > trend_t: switch off the accumulating side (previous rule)
    # ---- DESK RISK RULES ----
    tox_n: int = 0              # >= tox_n same-side fills within tox_win min -> block that side tox_cool min (0=off)
    tox_win: int = 10
    tox_cool: int = 15
    vol_k: float = 0.0          # 1-min bar range > vol_k * sigma_1m * price -> no new risk for vol_cool min (0=off)
    vol_cool: int = 5
    open_mult: float = 1.0      # spacing x open_mult during the first open_min minutes of a session
    open_min: int = 30
    defend: bool = False        # heavy + underwater + trend against the position -> reduce at market in slices
    defend_frac: float = 0.5    # "heavy" = |q| >= defend_frac * q_max
    defend_s: float = 0.5       # "against" = trend signal s <= -defend_s while long (mirror when short)
    defend_sp: float = 2.0      # "underwater" = price >= defend_sp spacings past average cost
    day_stop: float = 0.0       # session loss > day_stop * spacing * qty * cap_steps -> flatten, done for the day (0=off)
    # ---- REGIME OFF-SWITCH: the day turned into a trend -> reduce-only for the rest of the session ----
    trend_off: float = 0.0      # efficiency ratio over the last trend_off_win minutes above this -> off (0 = disabled)
    trend_off_win: int = 60
    trend_off_flat: bool = False  # also close inventory at market when switching off
    # ---- CORE INVENTORY: buy base_steps x qty at the open, grid around it, flat by the close ----
    base_steps: float = 0.0


# --------------------------------------------------------------------------- #
#  Engine
# --------------------------------------------------------------------------- #
class Sim:
    def __init__(self, cfg: Cfg, path: np.ndarray, phase: np.ndarray | None = None,
                 high: np.ndarray | None = None, low: np.ndarray | None = None, day_start: np.ndarray | None = None):
        self.high = high; self.low = low; self.day_start = day_start
        # phase per minute (stocks): 0 warmup, 1 open, 2 closing(reduce-only), 3 flatten, 4 last bar of day
        self.phase = phase
        self.c = cfg; self.path = path
        self.q = 0.0; self.cash = 0.0; self.fees = 0.0
        self.h = 0.0; self.h_cash = 0.0            # perp hedge (signed qty), its cash
        self.orders: list[dict] = []
        self.oid = 0
        self.n_fills = 0; self.n_taker = 0; self.restarts = 0
        self.avg_cost = 0.0                         # avg cost of open inventory
        self.flat_since = 0                         # minute inventory was last ~flat
        self.last_unwind = -10**9
        self.ema_f = self.ema_s = None
        self.eq = np.zeros(len(path)); self.qs = np.zeros(len(path)); self.hs = np.zeros(len(path)); self.ts = np.zeros(len(path))
        self.last_buy = None; self.last_sell = None; self.anchor = None
        self.tstat = 0.0; self.lr = np.diff(np.log(path)); self.tune_log = []
        self.sig = None; self.fill_t = {"buy": [], "sell": []}
        self.block_until = {"buy": -1, "sell": -1}; self.pull_until = -1
        self.day_eq0 = 0.0; self.day_stopped = False; self.cur_day = -1
        self.n_tox = 0; self.n_vol = 0; self.n_daystop = 0; self.n_trendoff = 0
        self.q_base = 0.0; self.base_day = -1; self.base_log = []

    # ---------------- book-keeping ----------------
    def _trade(self, side, px, qty, taker=False):
        if taker: px = px + (self.c.taker_slip if side == "buy" else -self.c.taker_slip)
        fee = px*qty*(self.c.taker_fee if taker else self.c.maker_fee)
        self.fees += fee
        sgn = 1 if side == "buy" else -1
        # avg-cost tracking (for stop logic)
        q0 = self.q; q1 = q0 + sgn*qty
        if q0 == 0 or (q0 > 0) == (sgn > 0):            # increasing
            self.avg_cost = (self.avg_cost*abs(q0) + px*qty)/abs(q1) if q1 != 0 else 0
        elif (q0 > 0) != (q1 > 0) and q1 != 0:          # flipped
            self.avg_cost = px
        if abs(q1) < 1e-9: self.avg_cost = 0
        self.q = q1
        if not taker:
            if sgn > 0: self.last_buy = px
            else: self.last_sell = px
        self.cash -= sgn*px*qty + fee
        self.n_fills += 1; self.n_taker += taker
        if getattr(self, 'trades', None) is not None: self.trades.append((self._t, sgn, px, qty, taker, fee))

    def _hedge_to(self, target, px):
        d = target - self.h
        if abs(d) < 1e-9: return
        fee = abs(d)*px*self.c.taker_fee
        self.fees += fee; self.h_cash -= d*px + fee; self.h = target

    def _rt(self, x):  # round to tick
        t = self.c.tick; return round(round(x/t)*t, 10)

    def _place(self, side, px, qty, typ="entry"):
        self.oid += 1
        o = dict(id=self.oid, side=side, price=self._rt(px), qty=qty, type=typ)
        self.orders.append(o); return o

    # ---------------- main loop ----------------
    def run(self):
        c = self.c; p0 = self.path[0]; self._t = 0
        self.entry = p0; self.upper = p0 + c.distance; self.lower = p0 - c.distance
        self.ema_f = self.ema_s = p0
        if c.auto: self._autotune(0, p0)
        if c.mode == "current": self._maintain_current(p0)
        else: self._quote_skew(p0, 0)
        for t in range(1, len(self.path)):
            self._t = t
            p_prev, p = self.path[t-1], self.path[t]
            if self.low is not None: lo, hi = self.low[t], self.high[t]
            else: lo, hi = min(p_prev, p), max(p_prev, p)
            ft = c.fill_through
            af = 2/(c.ema_fast+1); as_ = 2/(c.ema_slow+1)
            self.ema_f += af*(p-self.ema_f); self.ema_s += as_*(p-self.ema_s)

            filled = []
            keep = []
            for o in self.orders:
                if (o["side"] == "buy" and lo <= o["price"] - ft) or (o["side"] == "sell" and hi >= o["price"] + ft):
                    self._trade(o["side"], o["price"], o["qty"]); filled.append(o)
                    self.fill_t[o["side"]].append(t)
                else: keep.append(o)
            self.orders = keep
            if filled: self.anchor = min(filled, key=lambda o: abs(o["price"]-p))["price"]
            if abs(self.q) < c.qty*0.5: self.flat_since = t

            ph = self.phase[t] if self.phase is not None else 1
            if ph == 4:                                        # DAY orders expire at the close
                self.orders = []; self._do_hedge(p); self._mark(t, p); continue
            if c.mode == "current" and c.session_flat:
                if ph == 0: self.orders = []; self._mark(t, p); continue
                if ph == 3:
                    self.orders = []
                    if abs(self.q) > 1e-9: self._trade("sell" if self.q > 0 else "buy", p, abs(self.q), taker=True)
                    self._mark(t, p); continue
            if c.mode == "current":
                if p >= self.upper or p <= self.lower:          # emergency stop
                    self.orders = []
                    if c.auto_restart:
                        self.restarts += 1
                        self.entry = p; self.upper = p+c.distance; self.lower = p-c.distance
                    else:
                        self._mark(t, p)
                        for k in range(t+1, len(self.path)): self._mark(k, self.path[k])
                        break
                for o in filled:
                    if o["type"] == "entry": self._place_target(o)
                self._maintain_current(p)
            else:
                if c.auto and t % c.retune_every == 0: self._autotune(t, p)
                if ph == 0: self.orders = []; self._mark(t, p); continue
                if ph == 3:
                    self.orders = []
                    if abs(self.q) > 1e-9: self._trade("sell" if self.q > 0 else "buy", p, abs(self.q), taker=True)
                    self.anchor = None; self._mark(t, p); continue
                self._risk_rules(t, p, lo, hi)
                if c.base_steps and ph == 1 and not self.day_stopped and self.base_day != self.cur_day:
                    self.base_day = self.cur_day; qb = c.base_steps*c.qty
                    self._trade("buy", p, qb, taker=True); self.q_base = qb; self.base_log.append((t, p, qb))
                if ph != 1 or self.day_stopped: self.q_base = 0.0
                self._unwind_check(t, p)
                self._quote_skew(p, t, reduce_only=(ph == 2 or self.day_stopped))

            self._do_hedge(p)
            self._mark(t, p)
        # close out at the end
        pe = self.path[-1]
        if abs(self.q) > 1e-9:
            self._trade("sell" if self.q > 0 else "buy", pe, abs(self.q), taker=True)
        self._hedge_to(0.0, pe)
        self.final_pnl = self.cash + self.h_cash
        return self

    def _mark(self, t, p):
        self.eq[t] = self.cash + self.q*p + self.h_cash + self.h*p
        self.qs[t] = self.q; self.hs[t] = self.h; self.ts[t] = self.tstat

    # ---------------- hedge ----------------
    def _do_hedge(self, p):
        c = self.c
        if c.hedge == "long80":     # what server.js does: short 80% of long spot, never hedge shorts
            tgt = -c.hedge_ratio*max(self.q, 0)
            if abs(tgt - self.h) >= c.hedge_threshold: self._hedge_to(tgt, p)
        elif c.hedge == "band":     # two-sided: keep net exposure within +/- band
            excess = max(0.0, abs(self.q) - c.hedge_band)
            tgt = -math.copysign(excess, self.q) if excess > 0 else 0.0
            if abs(tgt - self.h) >= c.hedge_threshold or (tgt == 0 and self.h != 0):
                self._hedge_to(tgt, p)

    # =================================================================== #
    #  CURRENT bot replica (server.js placeTargetOrder + maintainGrid)
    # =================================================================== #
    def _place_target(self, o):
        c = self.c
        tside = "buy" if o["side"] == "sell" else "sell"
        tpx = o["price"] - c.target if o["side"] == "sell" else o["price"] + c.target
        tpx = self._rt(tpx)
        if any(x["side"] == tside and abs(x["price"]-tpx) < 1e-6 for x in self.orders): return
        side_orders = [x for x in self.orders if x["side"] == tside]
        if len(side_orders) >= c.levels:
            ents = [x for x in side_orders if x["type"] == "entry"]
            if ents:
                victim = max(ents, key=lambda x: abs(x["price"]-o["price"]))
                self.orders.remove(victim)
        self._place(tside, tpx, o["qty"], "target")

    def _maintain_current(self, p):
        c = self.c
        stale = c.spacing*3
        keep = []
        for o in self.orders:
            if o["type"] == "entry":
                if o["side"] == "sell" and o["price"] <= p: continue
                if o["side"] == "buy" and o["price"] >= p: continue
            elif abs(o["price"]-p) > stale:     # target abandoned => inventory orphaned
                continue
            keep.append(o)
        self.orders = keep
        sell_n = sum(1 for o in self.orders if o["price"] > p)
        buy_n = sum(1 for o in self.orders if o["price"] < p)
        snap = self._rt(round(p/c.spacing)*c.spacing)
        occ = {o["price"] for o in self.orders if o["type"] == "entry"}
        need, step = c.levels-sell_n, 1
        while need > 0 and step <= 20:
            px = self._rt(snap + step*c.spacing); step += 1
            if px <= p or px > self.upper or px in occ: continue
            self._place("sell", px, c.qty); occ.add(px); need -= 1
        need, step = c.levels-buy_n, 1
        while need > 0 and step <= 20:
            px = self._rt(snap - step*c.spacing); step += 1
            if px >= p or px < self.lower or px in occ: continue
            self._place("buy", px, c.qty); occ.add(px); need -= 1

    # =================================================================== #
    #  INVENTORY-AWARE quoting
    #  reservation price  r = p - skew * (q/q_max) * spacing
    #  accumulating side: wider spacing, smaller size, off at |q|>=q_max
    #  reducing side    : tighter (via r), bigger size
    #  trend filter     : don't add to the side the trend is running against
    # =================================================================== #
    def _quote_skew(self, p, t, reduce_only=False):
        qa = self.q; self.q = qa - self.q_base
        try: self._quote_skew_x(p, t, reduce_only, qa)
        finally: self.q = qa

    def _quote_skew_x(self, p, t, reduce_only, qa):
        c = self.c
        qn = max(-1.0, min(1.0, self.q/c.q_max))
        if self.anchor is None or abs(p - self.anchor) > c.levels*c.spacing:
            self.anchor = p                       # re-anchor if price ran away from an idle side
        sgn = max(-1.0, min(1.0, self.tstat/c.trend_t)) if c.auto else 0.0     # trend signal
        dn_, up_ = max(-sgn, 0.0), max(sgn, 0.0)
        r = self.anchor - c.skew*qn*c.spacing + c.trend_skew*sgn*c.spacing
        s_bid = c.spacing*(1 + c.widen*max(qn, 0))*(1 + c.trend_widen*dn_)
        s_ask = c.spacing*(1 + c.widen*max(-qn, 0))*(1 + c.trend_widen*up_)
        bid_sz = c.qty*max(0.0, 1 - max(qn, 0))
        ask_sz = c.qty*max(0.0, 1 - max(-qn, 0))
        if qn > 0: ask_sz = c.qty*(1 + c.size_up*qn)
        if qn < 0: bid_sz = c.qty*(1 + c.size_up*(-qn))
        # downtrend: buy less, sell more.  uptrend: mirror.
        bid_sz *= max(0.0, 1 - c.trend_size*dn_)*(1 + c.trend_size*up_)
        ask_sz *= max(0.0, 1 - c.trend_size*up_)*(1 + c.trend_size*dn_)

        allow_bid = self.q < c.q_max - 1e-9 or self.q < 0
        allow_ask = self.q > -c.q_max + 1e-9 or self.q > 0
        if c.auto:
            tr = self.tstat; k = c.trend_t
            if c.trend_gate and tr < -k and self.q >= 0: allow_bid = False
            if c.trend_gate and tr > k and self.q <= 0: allow_ask = False
            if t < self.block_until["buy"] and self.q >= 0: allow_bid = False
            if t < self.block_until["sell"] and self.q <= 0: allow_ask = False
            if t < self.pull_until:
                if self.q >= 0: allow_bid = False
                if self.q <= 0: allow_ask = False
        elif c.trend_filter:
            tr = (self.ema_f - self.ema_s)/c.spacing
            if tr < -c.trend_k and self.q >= 0: allow_bid = False   # falling: don't catch knife
            if tr > c.trend_k and self.q <= 0: allow_ask = False    # rising: don't short a rally

        # Ladder is anchored to the LAST FILL (like a grid) so orders rest and get hit.
        tk = c.tick
        up = lambda x: round(math.ceil(x/tk - 1e-6)*tk, 10)
        dn = lambda x: round(math.floor(x/tk + 1e-6)*tk, 10)
        # First level on each side. The REDUCING side keeps the bot's
        # "fill + targetSpread" target, but it is pulled toward the market as
        # inventory grows (r shifts), so exits get tighter, entries get wider.
        b1 = r - s_bid; a1 = r + s_ask
        if self.q > 0 and self.last_buy: a1 = min(a1, self.last_buy + c.target)
        if self.q < 0 and self.last_sell: b1 = max(b1, self.last_sell - c.target)
        b1 = min(b1, p - c.tick); a1 = max(a1, p + c.tick)

        if reduce_only:
            if qa >= 0: allow_bid = False
            if qa <= 0: allow_ask = False
        if c.long_only and qa <= 0: allow_ask = False
        if self.q_base and qa > 0: allow_ask = allow_ask or self.q > -self.q_base   # may sell the core down to flat
        ask_left = qa if ((reduce_only or c.long_only) and qa > 0) else 1e18
        bid_left = -qa if (reduce_only and qa < 0) else 1e18
        self.orders = []
        for i in range(c.levels):
            if allow_bid and bid_sz > 1e-9:
                sz = bid_sz if self.q >= 0 else min(bid_sz, max(c.qty, -self.q))
                sz = min(sz, bid_left)
                px = dn(b1 - i*s_bid)
                if px < p and sz > 1e-9: self._place("buy", px, sz); bid_left -= sz
            if allow_ask and ask_sz > 1e-9:
                sz = ask_sz if self.q <= 0 else min(ask_sz, max(c.qty, self.q))
                sz = min(sz, ask_left)
                px = up(a1 + i*s_ask)
                if px > p and sz > 1e-9: self._place("sell", px, sz); ask_left -= sz

    def _autotune(self, t, p):
        """Derive every grid parameter from the ticker's recent 1-min data."""
        c = self.c
        a = max(0, t - c.vol_win); b = max(t, a + 30)          # (live bot: fetch past candles at start)
        seg = self.lr[a:b]
        if self.phase is not None:
            seg = seg[self.phase[a:b] != 4]          # drop close->next-open gap returns
        sig = float(np.std(seg)) or 1e-4
        self.sig = sig
        sp = c.k_spacing*sig*p*math.sqrt(c.horizon_min)
        if self.day_start is not None and t - self.day_start[t] < c.open_min: sp *= c.open_mult
        sp = max(sp, c.fee_mult*2*c.maker_fee*p, 5*c.tick)
        c.spacing = round(math.ceil(sp/c.tick - 1e-9)*c.tick, 10); c.target = c.spacing   # ceil to tick (same as live engine)
        c.qty = c.notional_step/p
        w = min(c.trend_win, t)
        if self.day_start is not None: w = min(w, t - self.day_start[t])
        self.tstat = math.log(p/self.path[t-w])/(sig*math.sqrt(w)) if w >= 30 else 0.0
        steps = c.cap_steps_trend if abs(self.tstat) > c.trend_t/1.5 else c.cap_steps
        c.q_max = steps*c.qty
        if t % 240 == 0: self.tune_log.append((t, round(p, 4), round(c.spacing, 6), round(c.qty, 4), round(self.tstat, 2), steps))

    def _risk_rules(self, t, p, lo, hi):
        c = self.c
        # new session bookkeeping
        d0 = self.day_start[t] if self.day_start is not None else (t // 1440) * 1440
        if d0 != self.cur_day:
            self.cur_day = d0; self.day_stopped = False
            self.day_eq0 = self.cash + self.q*p + self.h_cash + self.h*p
        # per-minute trend signal (same definition as autotune, vol from last tune)
        if c.auto and self.sig:
            w = min(c.trend_win, t - d0) if self.day_start is not None else min(c.trend_win, t)
            self.tstat = math.log(p/self.path[t-w])/(self.sig*math.sqrt(w)) if w >= 30 else 0.0
        # toxic flow: repeated fills on one side = someone informed is trading through us
        if c.tox_n:
            for side in ("buy", "sell"):
                ft = [x for x in self.fill_t[side] if x > t - c.tox_win]; self.fill_t[side] = ft
                if len(ft) >= c.tox_n and self.block_until[side] < t:
                    self.block_until[side] = t + c.tox_cool; self.n_tox += 1
        # volatility spike: a bar far larger than normal -> step back
        if c.vol_k and self.sig and (hi - lo) > c.vol_k*self.sig*p and self.pull_until < t:
            self.pull_until = t + c.vol_cool; self.n_vol += 1
        # regime off-switch: the session has turned into a trend
        if c.trend_off and not self.day_stopped and self.day_start is not None and t - d0 >= c.trend_off_win:
            seg = self.path[t - c.trend_off_win:t + 1]; path_len = float(np.abs(np.diff(seg)).sum())
            if path_len > 0 and abs(seg[-1] - seg[0])/path_len > c.trend_off:
                self.day_stopped = True; self.n_trendoff += 1
                if c.trend_off_flat and abs(self.q) > 1e-9: self._trade("sell" if self.q > 0 else "buy", p, abs(self.q), taker=True)
        # per-ticker daily stop
        if c.day_stop and not self.day_stopped:
            eq = self.cash + self.q*p + self.h_cash + self.h*p
            if self.day_eq0 - eq > c.day_stop*c.spacing*c.qty*c.cap_steps:
                self.day_stopped = True; self.n_daystop += 1
                if abs(self.q) > 1e-9: self._trade("sell" if self.q > 0 else "buy", p, abs(self.q), taker=True)

    def _unwind_check(self, t, p):
        c = self.c
        if not c.unwind or abs(self.q - self.q_base) < c.qty*0.5: return
        adverse = (self.avg_cost - p) if self.q > 0 else (p - self.avg_cost)
        old = (t - self.flat_since) > c.max_age_min and abs(self.q) > c.q_max/2
        defend = False
        if c.defend:
            s = max(-1.0, min(1.0, self.tstat/c.trend_t))
            against = (self.q > 0 and s <= -c.defend_s) or (self.q < 0 and s >= c.defend_s)
            defend = against and abs(self.q) >= c.defend_frac*c.q_max and adverse >= c.defend_sp*c.spacing
            if defend: self.n_defend = getattr(self, "n_defend", 0) + 1
        if (adverse > c.stop_spacings*c.spacing or old or defend) and t - self.last_unwind >= c.unwind_every:
            xq = abs(self.q - self.q_base) if self.q_base and self.q > self.q_base else abs(self.q)
            sz = max(c.qty, xq*c.unwind_frac); sz = min(sz, xq)
            self._trade("sell" if self.q > 0 else "buy", p, sz, taker=True)
            self.last_unwind = t


# --------------------------------------------------------------------------- #
#  Metrics
# --------------------------------------------------------------------------- #
def metrics(sim: Sim, big=5.0, flat=1.0):
    q = sim.qs; eq = sim.eq
    peak = np.maximum.accumulate(eq); dd = (eq-peak).min()
    # excursions: |q| crosses `big` -> back to <= `flat`
    durs = []; start = None; open_end = None
    for i, v in enumerate(np.abs(q)):
        if start is None and v >= big: start = i
        elif start is not None and v <= flat: durs.append(i-start); start = None
    stuck = len(q)-start if start is not None else 0
    net = np.abs(q + sim.hs)
    return dict(
        pnl=round(sim.final_pnl, 2),
        fees=round(sim.fees, 2),
        max_inv=round(float(np.abs(q).max()), 1),
        avg_inv=round(float(np.abs(q).mean()), 2),
        max_net=round(float(net.max()), 1),
        pct_big=round(100*float((np.abs(q) >= big).mean()), 1),
        flat_hrs=round(float(np.mean(durs))/60, 1) if durs else None,
        n_exc=len(durs), stuck_hrs=round(stuck/60, 1),
        maxdd=round(float(dd), 2),
        fills=sim.n_fills, taker=sim.n_taker, restarts=sim.restarts,
    )


# --------------------------------------------------------------------------- #
#  Price scenarios (1-min, start $100, SOL-like vol ~4 %/day)
# --------------------------------------------------------------------------- #
SIG = 0.04/math.sqrt(1440)

def gbm(n, rng, drift_total=0.0, sig=SIG, p0=100.0):
    mu = drift_total/n
    r = rng.normal(mu - 0.5*sig*sig, sig, n-1)
    return p0*np.exp(np.concatenate([[0], np.cumsum(r)]))

def piecewise(n, rng, knots, sig=SIG, p0=100.0):
    """knots: list of (frac_of_time, price). Brownian bridge between knots."""
    pts = [(0, p0)] + [(int(f*(n-1)), v) for f, v in knots]
    out = np.empty(n)
    for (i0, v0), (i1, v1) in zip(pts[:-1], pts[1:]):
        m = i1-i0
        if m <= 0: continue
        w = np.concatenate([[0], np.cumsum(rng.normal(0, sig, m))])
        bridge = w - np.linspace(0, 1, m+1)*w[-1]
        out[i0:i1+1] = np.exp(np.linspace(math.log(v0), math.log(v1), m+1) + bridge)
    return out

def ou(n, rng, p0=100.0, sig=SIG, half_life=240):
    k = math.log(2)/half_life; x = np.empty(n); x[0] = 0
    e = rng.normal(0, sig, n)
    for i in range(1, n): x[i] = x[i-1]*(1-k) + e[i]
    return p0*np.exp(x)

def scenarios(rng, days=7):
    n = days*1440
    return {
        "Range / chop":        ou(n, rng),
        "Random walk":         gbm(n, rng),
        "Grind down -20%":     piecewise(n, rng, [(1.0, 80)]),
        "Crash -15% then chop": piecewise(n, rng, [(0.10, 100), (0.12, 85), (1.0, 86)]),
        "V-shape -15% / back": piecewise(n, rng, [(0.5, 85), (1.0, 100)]),
        "Grind up +20%":       piecewise(n, rng, [(1.0, 120)]),
        "Pump +15% then dump -25%": piecewise(n, rng, [(0.35, 115), (1.0, 86)]),
    }

def real_sol(rng, file="sol_90d_coingecko.json"):
    d = json.load(open(file)); p = np.array(d["prices"])
    n = int((d["endTs"]-d["startTs"])/60000)+1
    knots = [(i/(len(p)-1), v) for i, v in enumerate(p)][1:]
    return piecewise(n, rng, knots, p0=p[0])
