"""Mean-reversion ("revert") pair grid: the classic buy-low / sell-high grid applied to a QQQ-vs-ticker
pair, 1 share per leg (the user's correction of 2026-11-30, modelled on the reference Binance grid bot).

Classic grid (reference bot, server.js): evenly spaced levels; a BUY entry rests below the price and
its take-profit is a SELL one spacing higher; a SELL entry rests above the price and its take-profit is
a BUY one spacing lower. After a round trip the level re-arms (a new entry rests there again).

Pair version. A level ladder is drawn on a "grid quantity" g, anchored at g0 (its value when the grid
starts), with arithmetic spacing d = step * (reference price at the anchor), levels L_k = g0 + k*d.

  kind "qqq"      g = QQQ price. Buy-low entry (QQQ falls to L_k): LONG 1 ticker / SHORT 1 QQQ.
                  Sell-high entry (QQQ rises to L_k): SHORT 1 ticker / LONG 1 QQQ.
                  (beta capture: the high-beta ticker falls more than QQQ, so the 1:1 spread is "low")
  kind "qqq_inv"  g = QQQ price, legs inverted: buy-low = LONG 1 QQQ / SHORT 1 ticker (literally buy QQQ
                  low, ticker as the hedge); sell-high = SHORT 1 QQQ / LONG 1 ticker.
  kind "spread"   g = ticker - h*QQQ (the pair spread itself, h = 1 share for 1:1).
                  Buy-low (spread falls to L_k): LONG 1 ticker / SHORT h QQQ; sell-high: the reverse.

  tsign = -1      inverse asset (bonds, xyz:TLT): the "ticker" leg is traded reversed, because bonds
                  rise when QQQ falls (qqq buy-low = SHORT 1 TLT / SHORT 1 QQQ; spread g = -TLT - QQQ).

Take-profit: a buy-low position opened at L_k closes when g returns UP to L_{k+1}; a sell-high
position opened at L_k closes when g returns DOWN to L_{k-1}. Both legs close together.

  zone "anchored"  buy-low levels only below the anchor (k = -1..-K), sell-high only above (k = 1..K).
  zone "rolling"   like the reference bot: every level crossed downward opens a buy-low and every
                   level crossed upward opens a sell-high (at most K open per side).
  range_stop       anchored: when g moves beyond L_{+-(K+1)} close everything and re-anchor at g.
                   rolling: a position closes when g is K+1 levels against its entry level.
                   off: positions are held (the reference bot only cancels orders at its limits and
                   leaves inventory) -> stuck inventory is reported, never hidden.

Fill model on bar closes (no intrabar highs/lows), honest about which leg can rest:
  * qqq_inv: the QQQ leg is a resting limit (buy below / sell above the market) -> maker fee at the
    level price, filled only when a bar closes THROUGH the level by `through_bp`. Ticker leg: taker at
    the bar close.
  * qqq: at a lower level the QQQ leg must SELL into the drop (a stop order, not a resting limit) ->
    both legs taker at the bar close (trigger: close at/through the level).
  * spread: a spread level cannot rest on one book -> both legs taker at the bar close.
  * fill="optimistic": every leg pays the maker fee (fee sensitivity only). Prices stay as above: a leg
    that would have to be a stop order is never filled at the (better) level price, because on bar
    closes that would sell above / buy below where the market already traded (a phantom edge).
Funding per bar: longs pay, shorts receive (perps).
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np
from numba import njit

KINDS = {"qqq": 0, "qqq_inv": 1, "spread": 2}
ZONES = {"anchored": 0, "rolling": 1}
REASONS = {1: "target", 2: "range_stop", 4: "end_of_window"}
R = 3000                     # level index range +-R around the anchor


@dataclass
class RevertParams:
    kind: str = "qqq"          # qqq | qqq_inv | spread
    zone: str = "anchored"     # anchored | rolling
    step: float = 0.005        # level spacing as a fraction of the reference price at the anchor
    max_levels: int = 4
    range_stop: bool = False
    fill: str = "realistic"    # realistic | optimistic
    through_bp: float = 1.0
    hedge: str = "1:1"         # 1:1 | beta (QQQ shares = dollar beta, side note only)
    tsign: int = 1             # -1 = inverse asset (bonds / TLT): the "ticker" leg is traded reversed,
                               # i.e. where a stock pair would be long the ticker it is short TLT

    def to_dict(self):
        return asdict(self)


def leg_signs(kind: int, dirn: int, h: float = 1.0):
    """(ticker shares, QQQ shares) for a buy-low (dirn=+1) or sell-high (dirn=-1) entry."""
    st = float(dirn) if kind != 1 else -float(dirn)
    return st, -st * h


@njit(cache=True)
def _gval(kind, p, q, h, ts=1.0):
    return ts * p - h * q if kind == 2 else q


@njit(cache=True)
def revert_sim(P, Q, H, a0, a1, kind, zone, step, K, brk, optimistic, through, mk, tk, fl, fs, tsign=1.0):
    """P, Q: ticker / QQQ closes; H: QQQ shares per ticker share (ones for 1:1) known at each bar.
    Returns pnl per bar, trades [entry_t, exit_t, dir, pnl, gross0, level, reason, n_open_at_entry],
    open count per bar, open gross notional per bar, open (unrealized) P&L per bar."""
    n = len(Q)
    pnl = np.zeros(n); nopen = np.zeros(n); gross = np.zeros(n); unrl = np.zeros(n)
    M = 2 * R + 1
    op = np.zeros((2, M), np.int64); armed = np.zeros((2, M), np.int64)
    et = np.zeros((2, M), np.int64); st = np.zeros((2, M)); sq = np.zeros((2, M))
    tp = np.zeros((2, M)); g0 = np.zeros((2, M)); nent = np.zeros((2, M))
    T = np.zeros((200000, 8)); nt = 0
    lst = np.zeros(2 * M, np.int64); nl = 0          # open slot ids (side*M + idx)
    side_cnt = np.zeros(2, np.int64)
    # only qqq_inv can rest its QQQ leg as a limit at the level (buy below / sell above the market);
    # "optimistic" = maker fees on every leg (fee sensitivity), never a better-than-close price for a
    # leg that would have to be a stop order
    maker_q = kind == 1
    ftk = mk if optimistic else tk                  # ticker-leg fee
    fq = mk if (maker_q or optimistic) else tk      # QQQ-leg fee
    thr = 0.0 if optimistic else through
    A = np.nan; d = 0.0; hA = 1.0; kprev = 0
    for t in range(a0, a1 + 1):
        p, q, h = P[t], Q[t], H[t]
        if not (p == p and q == q and p > 0 and q > 0):
            continue
        # 1) mark-to-market + funding
        if t > a0 and nl > 0:
            pp, qp = P[t - 1], Q[t - 1]
            for ii in range(nl):
                s = lst[ii] // M; ix = lst[ii] % M
                dm = 0.0
                if pp == pp and qp == qp:
                    dm = st[s, ix] * (p - pp) + sq[s, ix] * (q - qp)
                dm += -p * fl if st[s, ix] > 0 else p * fs
                dm += -sq[s, ix] * q * fl if sq[s, ix] > 0 else -sq[s, ix] * q * fs
                tp[s, ix] += dm; pnl[t] += dm
        if A != A:
            hA = h if h == h and h > 0 else 1.0
            A = _gval(kind, p, q, hA, tsign)
            d = step * ((p + hA * q) * 0.5 if kind == 2 else q)
            for s in range(2):
                for ix in range(M):
                    k = ix - R
                    armed[s, ix] = 1 if (s == 0 and k < 0) or (s == 1 and k > 0) else 0
            kprev = 0
            continue
        g = _gval(kind, p, q, hA, tsign)
        last = t == a1
        # 2) take-profits and per-position range stops; window end closes everything (stuck inventory)
        ii = 0
        while ii < nl:
            s = lst[ii] // M; ix = lst[ii] % M; k = ix - R
            dirn = 1 if s == 0 else -1
            Lt = A + (k + dirn) * d                    # take-profit level
            why = 0; qx = q
            if kind == 2:
                if (dirn > 0 and g >= Lt) or (dirn < 0 and g <= Lt):
                    why = 1
            else:
                if maker_q:
                    if (dirn > 0 and q >= Lt * (1 + thr)) or (dirn < 0 and q <= Lt * (1 - thr)):
                        why = 1; qx = Lt
                elif (dirn > 0 and q >= Lt) or (dirn < 0 and q <= Lt):
                    why = 1
            if why == 0 and brk and zone == 1:
                Ls = A + (k - dirn * (K + 1)) * d
                if (dirn > 0 and g <= Ls) or (dirn < 0 and g >= Ls):
                    why = 2; qx = q
            if why == 0 and last:
                why = 4
            if why > 0:
                fee_q = (fq if why == 1 else tk) * abs(sq[s, ix]) * qx
                fee_t = (ftk if why == 1 else tk) * p
                x = sq[s, ix] * (qx - q) - fee_q - fee_t
                tp[s, ix] += x; pnl[t] += x
                if nt < T.shape[0]:
                    T[nt, 0] = et[s, ix]; T[nt, 1] = t; T[nt, 2] = dirn; T[nt, 3] = tp[s, ix]
                    T[nt, 4] = g0[s, ix]; T[nt, 5] = k; T[nt, 6] = why; T[nt, 7] = nent[s, ix]; nt += 1
                op[s, ix] = 0; side_cnt[s] -= 1
                if why == 1:
                    armed[s, ix] = 1        # price is on the profitable side of the level: re-arm
                lst[ii] = lst[nl - 1]; nl -= 1
                continue
            ii += 1
        if last:
            break
        # 3) anchored range stop -> close all, re-anchor
        kc = int(math.floor((g - A) / d)) if d > 0 else 0
        if zone == 0 and brk and (g >= A + (K + 1) * d or g <= A - (K + 1) * d):
            for ii in range(nl):
                s = lst[ii] // M; ix = lst[ii] % M
                x = -(tk * abs(sq[s, ix]) * q + tk * p)
                tp[s, ix] += x; pnl[t] += x
                if nt < T.shape[0]:
                    T[nt, 0] = et[s, ix]; T[nt, 1] = t; T[nt, 2] = 1 if s == 0 else -1; T[nt, 3] = tp[s, ix]
                    T[nt, 4] = g0[s, ix]; T[nt, 5] = ix - R; T[nt, 6] = 2; T[nt, 7] = nent[s, ix]; nt += 1
                op[s, ix] = 0
            nl = 0; side_cnt[:] = 0
            hA = h if h == h and h > 0 else 1.0
            A = _gval(kind, p, q, hA, tsign)
            d = step * ((p + hA * q) * 0.5 if kind == 2 else q)
            for s in range(2):
                for ix in range(M):
                    k = ix - R
                    armed[s, ix] = 1 if (s == 0 and k < 0) or (s == 1 and k > 0) else 0
            kprev = 0
            nopen[t] = 0
            continue
        # 4) arm + fill entries over the levels swept since the last bar
        lo = min(kprev, kc) - 2; hi = max(kprev, kc) + 2
        for k in range(lo, hi + 1):
            ix = k + R
            if ix < 0 or ix >= M:
                continue
            L = A + k * d
            for s in range(2):
                dirn = 1 if s == 0 else -1
                if zone == 0 and ((s == 0 and not (-K <= k <= -1)) or (s == 1 and not (1 <= k <= K))):
                    continue
                if op[s, ix]:
                    continue
                if (dirn > 0 and g > L) or (dirn < 0 and g < L):
                    armed[s, ix] = 1             # order rests on the right side of the price
                    continue
                if not armed[s, ix]:
                    continue
                if zone == 1 and side_cnt[s] >= K:
                    continue
                qf = q
                if kind == 2:
                    hit = (dirn > 0 and g <= L) or (dirn < 0 and g >= L)
                elif maker_q:
                    hit = (dirn > 0 and q <= L * (1 - thr)) or (dirn < 0 and q >= L * (1 + thr))
                    qf = L
                else:
                    hit = (dirn > 0 and q <= L) or (dirn < 0 and q >= L)
                if not hit:
                    continue
                sgn_t = float(dirn) if kind != 1 else -float(dirn)
                hh = hA if kind == 2 else (h if h == h and h > 0 else 1.0)
                st[s, ix] = sgn_t * tsign; sq[s, ix] = -sgn_t * hh
                c = ftk * p + fq * hh * qf
                x = sq[s, ix] * (q - qf) - c
                tp[s, ix] = x; pnl[t] += x
                g0[s, ix] = p + hh * qf; et[s, ix] = t; op[s, ix] = 1; armed[s, ix] = 0
                side_cnt[s] += 1; nent[s, ix] = nl + 1
                lst[nl] = s * M + ix; nl += 1
        kprev = kc
        nopen[t] = nl
        gsum = 0.0; usum = 0.0
        for ii in range(nl):
            s = lst[ii] // M; ix = lst[ii] % M
            gsum += p + abs(sq[s, ix]) * q; usum += tp[s, ix]
        gross[t] = gsum; unrl[t] = usum
    return pnl, T[:nt], nopen, gross, unrl


def run_revert(P, Q, params: RevertParams, costs, bpy: float, window=None, H=None):
    P = np.asarray(P, float); Q = np.asarray(Q, float)
    n = len(Q)
    a0, a1 = window if window else (0, n - 1)
    H = np.ones(n) if H is None else np.asarray(H, float)
    return revert_sim(P, Q, H, int(a0), int(min(a1, n - 1)), KINDS[params.kind], ZONES[params.zone],
                      float(params.step), int(params.max_levels), bool(params.range_stop),
                      params.fill == "optimistic", float(params.through_bp) * 1e-4,
                      float(getattr(costs, "maker_bps", 1.5)) * 1e-4, (costs.fee_bps + costs.slippage_bps) * 1e-4,
                      costs.funding_long_annual / bpy, costs.funding_short_annual / bpy, float(params.tsign))


class RevertBook:
    """Live PAPER version of revert_sim for one QQQ-vs-ticker grid (1:1 shares), same decision logic on
    every bar close. Same interface as grid_live.GridBook (on_bar / configure / state / restore / view)."""

    mode = "revert"

    def __init__(self, ticker, pset, step, max_levels, kind="qqq", zone="anchored", range_stop=False,
                 through_bp=1.0, costs=None, step_mode="pct", **_ignored):
        from .vector import Costs
        self.ticker, self.pset = ticker, pset
        self.step, self.K, self.kind, self.zone, self.range_stop = step, max_levels, kind, zone, bool(range_stop)
        self.step_mode = step_mode
        self.target = self.stop = 0.0                  # take-profit is the adjacent level, no $ target
        self.enabled = True
        self.through = through_bp * 1e-4
        c = costs or Costs.perps()
        self.mk, self.tk = getattr(c, "maker_bps", 1.5) * 1e-4, (c.fee_bps + c.slippage_bps) * 1e-4
        self.fl_y, self.fs_y = c.funding_long_annual, c.funding_short_annual
        self.A = None; self.d = 0.0
        self.pos: dict = {}                          # "s:k" -> position dict
        self.armed: dict = {}                        # "s:k" -> bool (default by zone/anchor side)
        self.kprev = 0
        self.realized = 0.0; self.n_closed = self.n_wins = 0; self.bars = 0
        self.reanchor_seq = self.apply_open_seq = 0
        self.pending_reanchor = False
        self.mark = {"equity": 0.0, "ts": None, "version": None}
        self.last_fill = None

    key = property(lambda self: f"{self.ticker}|{self.pset}")

    def params(self):
        return {"enabled": self.enabled, "mode": "revert", "step": self.step, "step_mode": self.step_mode, "target": 0.0,
                "stop": 0.0, "max_levels": self.K, "kind": self.kind, "zone": self.zone, "range_stop": self.range_stop}

    def g(self, p, q):
        return p - q if self.kind == "spread" else q

    def level(self, k):
        return self.A + k * self.d

    def open_pairs(self):
        return list(self.pos.values())

    def open_pnl(self):
        return sum(s["tp"] for s in self.pos.values())

    def equity(self):
        return self.realized + self.open_pnl()

    def _anchor(self, p, q):
        self.A = self.g(p, q)
        self.d = self.step if self.step_mode == "usd" else self.step * ((p + q) * 0.5 if self.kind == "spread" else q)
        self.armed = {}; self.kprev = 0

    def _armed(self, s, k):
        v = self.armed.get(f"{s}:{k}")
        return v if v is not None else ((s == 0 and k < 0) or (s == 1 and k > 0))

    def configure(self, cfg: dict, version=None, ts=None) -> list[str]:
        changed = []
        for k, attr in (("enabled", "enabled"), ("step", "step"), ("step_mode", "step_mode"), ("max_levels", "K"),
                        ("kind", "kind"), ("zone", "zone"), ("range_stop", "range_stop")):
            if k in cfg and cfg[k] is not None and getattr(self, attr) != cfg[k]:
                setattr(self, attr, cfg[k]); changed.append(k)
        if {"step", "step_mode", "kind"} & set(changed) and self.A is not None:
            self.pending_reanchor = True              # ladder redrawn at the next bar; open positions keep their levels
        if cfg.get("reanchor_seq", 0) > self.reanchor_seq:
            self.reanchor_seq = cfg["reanchor_seq"]; self.pending_reanchor = True; changed.append("reanchor")
        if changed:
            self.mark = {"equity": self.equity(), "ts": ts, "version": version}
        return changed

    def _close(self, key, p, q, qx, ts, why, out, maker):
        s = self.pos.pop(key)
        fee_q = (self.mk if maker else self.tk) * abs(s["sq"]) * qx
        s["tp"] += s["sq"] * (qx - q) - fee_q - self.tk * p      # ticker leg is always taker
        self.realized += s["tp"]; self.n_closed += 1; self.n_wins += s["tp"] > 0
        self.last_fill = ts
        out.append({"book": self.key, "ticker": self.ticker, "pset": self.pset, "level": s["k"], "side": s["dir"],
                    "opened": s["ts"], "closed": ts, "entry_px": s["pe"], "entry_qqq": s["qe"], "exit_px": p,
                    "exit_qqq": qx, "pnl": s["tp"], "reason": REASONS[why], "anchor": self.A, "mode": "revert"})

    def on_bar(self, p, q, p0, q0, dt_years, ts) -> list:
        out = []
        self.bars += 1
        if not (p == p and q == q and p > 0 and q > 0):
            return out
        fl, fs = self.fl_y * dt_years, self.fs_y * dt_years
        for s in self.pos.values():
            dm = s["st"] * (p - p0) + s["sq"] * (q - q0) if p0 == p0 and q0 == q0 else 0.0
            dm += -p * fl if s["st"] > 0 else p * fs
            dm += -s["sq"] * q * fl if s["sq"] > 0 else -s["sq"] * q * fs
            s["tp"] += dm
        if self.A is None:
            self._anchor(p, q); return out
        maker_q = self.kind == "qqq_inv"
        g = self.g(p, q)
        for key in list(self.pos):
            s = self.pos[key]; k, dirn = s["k"], s["dir"]
            Lt = s["A"] + (k + dirn) * s["d"]
            gg = p - q if self.kind == "spread" else q
            why, qx = 0, q
            if self.kind == "spread" or not maker_q:
                if (dirn > 0 and gg >= Lt) or (dirn < 0 and gg <= Lt):
                    why = 1
            elif (dirn > 0 and q >= Lt * (1 + self.through)) or (dirn < 0 and q <= Lt * (1 - self.through)):
                why, qx = 1, Lt
            if not why and self.range_stop and self.zone == "rolling":
                Ls = s["A"] + (k - dirn * (self.K + 1)) * s["d"]
                if (dirn > 0 and gg <= Ls) or (dirn < 0 and gg >= Ls):
                    why = 2
            if why:
                self._close(key, p, q, qx, ts, why, out, maker_q and why == 1)
                if why == 1 and s["A"] == self.A:
                    self.armed[key] = True
        if self.pending_reanchor:
            self.pending_reanchor = False
            self._anchor(p, q)
            return out                         # open positions keep their own ladder (A, d, k)
        kc = math.floor((g - self.A) / self.d) if self.d > 0 else 0
        if self.zone == "anchored" and self.range_stop and abs(g - self.A) >= (self.K + 1) * self.d:
            for key in list(self.pos):
                self._close(key, p, q, q, ts, 2, out, False)
            self._anchor(p, q)
            return out
        if not self.enabled or not (q0 == q0):
            self.kprev = kc
            return out
        lo, hi = min(self.kprev, kc) - 2, max(self.kprev, kc) + 2
        for k in range(lo, hi + 1):
            L = self.level(k)
            for s_ in (0, 1):
                dirn = 1 if s_ == 0 else -1
                if self.zone == "anchored" and ((s_ == 0 and not -self.K <= k <= -1) or (s_ == 1 and not 1 <= k <= self.K)):
                    continue
                key = f"{s_}:{k}"
                if key in self.pos:
                    continue
                if (dirn > 0 and g > L) or (dirn < 0 and g < L):
                    self.armed[key] = True; continue
                if not self._armed(s_, k):
                    continue
                if self.zone == "rolling" and sum(1 for v in self.pos.values() if v["dir"] == dirn) >= self.K:
                    continue
                qf = q
                if self.kind == "spread":
                    hit = (dirn > 0 and g <= L) or (dirn < 0 and g >= L)
                elif maker_q:
                    hit = (dirn > 0 and q <= L * (1 - self.through)) or (dirn < 0 and q >= L * (1 + self.through))
                    qf = L
                else:
                    hit = (dirn > 0 and q <= L) or (dirn < 0 and q >= L)
                if not hit:
                    continue
                st, sq = leg_signs(KINDS[self.kind], dirn)
                c = self.tk * p + (self.mk if maker_q else self.tk) * qf
                # "side" = ticker-leg sign (the dashboard's spread formula); "dir" = +1 buy-low / -1 sell-high
                self.pos[key] = {"k": k, "dir": dirn, "st": st, "sq": sq, "pe": p, "qe": qf, "tp": sq * (q - qf) - c,
                                 "A": self.A, "d": self.d, "ts": ts, "level": k, "side": int(st), "tg": None, "sl": None,
                                 "target_level": self.A + (k + dirn) * self.d}
                self.armed[key] = False
                self.last_fill = ts
                out.append({"book": self.key, "ticker": self.ticker, "pset": self.pset, "level": k, "side": dirn,
                            "opened": ts, "entry_px": p, "entry_qqq": qf, "action": "open", "anchor": self.A, "mode": "revert"})
        self.kprev = kc
        return out

    def state(self):
        return {"mode": "revert", "A": self.A, "d": self.d, "pos": self.pos, "armed": self.armed, "kprev": self.kprev,
                "realized": self.realized, "n_closed": self.n_closed, "n_wins": self.n_wins, "bars": self.bars,
                "params": self.params(), "reanchor_seq": self.reanchor_seq, "apply_open_seq": self.apply_open_seq,
                "pending_reanchor": self.pending_reanchor, "mark": self.mark, "last_fill": self.last_fill}

    def restore(self, st):
        if st.get("mode") != "revert":
            return                                    # a trend book's state is not reused
        self.A, self.d = st.get("A"), st.get("d", 0.0)
        self.pos, self.armed, self.kprev = st.get("pos") or {}, st.get("armed") or {}, st.get("kprev", 0)
        self.realized = st.get("realized", 0.0)
        self.n_closed, self.n_wins, self.bars = st.get("n_closed", 0), st.get("n_wins", 0), st.get("bars", 0)
        self.reanchor_seq, self.apply_open_seq = st.get("reanchor_seq", 0), st.get("apply_open_seq", 0)
        self.pending_reanchor = st.get("pending_reanchor", False)
        self.mark = st.get("mark") or self.mark
        self.last_fill = st.get("last_fill")
        pr = st.get("params") or {}
        for k, attr in (("enabled", "enabled"), ("step", "step"), ("step_mode", "step_mode"), ("max_levels", "K"),
                        ("kind", "kind"), ("zone", "zone"), ("range_stop", "range_stop")):
            if k in pr:
                setattr(self, attr, pr[k])

    def view(self, p, q):
        lv = (self.g(p, q) - self.A) / self.d if self.A is not None and self.d and p == p and q == q else None
        return {"book": self.key, "ticker": self.ticker, "pset": self.pset, "anchor": self.A, **self.params(),
                "equity": self.equity(), "realized": self.realized, "unrealized": self.open_pnl(),
                "open_pairs": len(self.pos), "closed": self.n_closed,
                "win_rate": self.n_wins / self.n_closed if self.n_closed else None, "level_now": lv,
                "since_change": self.equity() - self.mark["equity"], "changed_at": self.mark["ts"],
                "config_version": self.mark["version"], "last_fill": self.last_fill,
                "levels": [{"k": k, "px": self.level(k)} for k in range(-self.K, self.K + 1)] if self.A is not None else [],
                "slots": [dict(v) for _, v in sorted(self.pos.items())], "px": p}
