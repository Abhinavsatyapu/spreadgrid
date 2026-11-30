"""Strategies produce *target positions* (shares per symbol) from market state.

They never send orders. The engine diffs targets against actual positions and
routes the difference through risk -> approval -> execution. This makes the
same strategy object usable in backtest, paper and live without changes.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

from .config import EngineConfig
from .signals import MovingAverage, Regime, RegimeDetector, RegimeState, RollingSpread, SpreadState


@dataclass
class Decision:
    """What the strategy wants, plus everything needed to audit why."""
    target_qty: int                      # desired shares of the target leg
    hedge_ratios: dict                   # symbol -> hedge $ per $1 of target notional (signed)
    reason: str = ""
    levels: int = 0                      # signed number of open grid levels
    diagnostics: dict = field(default_factory=dict)
    hedge_qty_override: Optional[dict] = None  # leg grid: explicit hedge shares


class SpreadGridStrategy:
    """Beta-hedged spread grid with regime filter.

    Rules (mean_reversion mode; defaults from the backtest study in reports/):
      ENTRY   open grid level k when |z| >= entry_z[k], all levels same direction.
              z < 0 -> target cheap vs hedge -> LONG spread (long target, short hedge).
              z > 0 -> SHORT spread.
      FILTERS no new levels when: hedge regression not ready, beta outside
              [beta_min, beta_max], half-life > max_half_life, blackout date,
              cooldown after a stop, or the regime rule blocks it.
      EXIT    (a) all levels when |z| <= exit_z or z crosses zero against the position
              (b) level k alone when |z| < entry_z[k] - level_exit_step  (scale-out)
              (c) STOP: all levels when |z| >= stop_z, then cooldown_bars
              (d) regime_rule == "flat_riskoff": flatten on RISK_OFF
      SIZE    target $ = levels * unit_notional (x tilt); hedge $_i = beta_i * target $
    """

    def __init__(self, cfg: EngineConfig):
        self.cfg = cfg
        self.p = cfg.spread
        self.hedges = [cfg.hedge, *cfg.extra_hedges]
        self.model = RollingSpread(self.p.lookback, len(self.hedges), self.p.zwin or None)
        self.regime = RegimeDetector(cfg.regime.ma, cfg.regime.corr_window)
        self.open_levels: set[int] = set()
        self.direction = 0               # +1 long spread, -1 short spread, 0 flat
        self.cooldown = 0
        self.last: SpreadState = SpreadState()
        self.last_regime: RegimeState = RegimeState()
        self._ratios: dict = {h: 0.0 for h in self.hedges}
        from collections import deque
        self._beta_hist = deque(maxlen=self.p.lookback + 1)

    # ---- persistence -------------------------------------------------
    def state_dict(self) -> dict:
        return {"open_levels": sorted(self.open_levels), "direction": self.direction,
                "cooldown": self.cooldown, "ratios": self._ratios}

    def load_state(self, d: dict) -> None:
        self.open_levels = set(d.get("open_levels", []))
        self.direction = d.get("direction", 0)
        self.cooldown = d.get("cooldown", 0)
        self._ratios.update(d.get("ratios", {}))

    def reset_session(self) -> None:
        self._flat("EOD")

    def warm(self, prices: dict) -> None:
        """Feed history to the signal models without taking positions."""
        self.model.update(prices[self.cfg.target], [prices[h] for h in self.hedges])
        self.regime.update(prices[self.cfg.hedge],
                           prices.get(self.cfg.bond) if self.cfg.bond else None)

    # ---- core ----------------------------------------------------------
    def _flat(self, reason: str) -> str:
        self.open_levels.clear()
        self.direction = 0
        return reason

    def on_bar(self, prices: dict, blackout: bool = False) -> Decision:
        p = self.p
        tgt = prices[self.cfg.target]
        st = self.model.update(tgt, [prices[h] for h in self.hedges])
        bond_px = prices.get(self.cfg.bond) if self.cfg.bond else None
        rg = self.regime.update(prices[self.cfg.hedge], bond_px)
        self.last, self.last_regime = st, rg
        if self.cooldown > 0:
            self.cooldown -= 1

        reason = "hold"
        if not st.ready:
            return Decision(0, dict(self._ratios), "warmup", 0, self._diag(st, rg))

        z = st.z
        hb = st.hedge_betas[0] if st.hedge_betas else float("nan")
        quality_ok = (p.beta_min <= abs(hb) <= p.beta_max and st.half_life <= p.max_half_life
                      and (not math.isfinite(st.corr) or st.corr >= p.min_corr))
        if p.mode == "momentum":
            quality_ok = p.beta_min <= abs(hb) <= p.beta_max     # trend mode doesn't need fast reversion

        # ---------- exits ----------
        if self.direction != 0:
            if p.mode == "momentum":
                if abs(z) <= p.exit_z or (self.direction > 0 and z < 0) or (self.direction < 0 and z > 0):
                    reason = self._flat("EXIT momentum faded")
                elif p.regime_rule == "flat_riskoff" and rg.regime == Regime.RISK_OFF:
                    reason = self._flat("EXIT regime RISK_OFF")
            elif abs(z) >= p.stop_z:
                reason = self._flat("STOP |z|>=stop_z")
                self.cooldown = p.cooldown_bars
            elif abs(z) <= p.exit_z or (self.direction > 0 and z > 0) or (self.direction < 0 and z < 0):
                reason = self._flat("EXIT mean reverted")
            elif p.regime_rule == "flat_riskoff" and rg.regime == Regime.RISK_OFF:
                reason = self._flat("EXIT regime RISK_OFF")
            elif p.level_exit_step > 0:
                for k in sorted(self.open_levels, reverse=True):
                    if abs(z) < p.entry_z[k] - p.level_exit_step:
                        self.open_levels.discard(k)
                        reason = f"SCALE-OUT L{k + 1}"
                if not self.open_levels:
                    self.direction = 0

        # ---------- entries ----------
        if p.mode == "momentum":
            want_dir = 1 if z > 0 else -1          # follow relative strength
        else:
            want_dir = 1 if z < 0 else -1          # fade the dislocation
        blocked = None
        if blackout:
            blocked = "blackout"
        elif self.cooldown > 0:
            blocked = "cooldown"
        elif not quality_ok:
            blocked = "spread quality (beta/half-life/corr)"
        elif rg.regime == Regime.RISK_OFF and p.regime_rule in ("no_new_riskoff", "flat_riskoff"):
            blocked = "regime RISK_OFF"
        elif rg.regime == Regime.RISK_OFF and p.regime_rule == "no_long_riskoff" and want_dir > 0:
            blocked = "regime RISK_OFF (long spread)"
        elif p.mode == "mean_reversion" and abs(z) >= p.stop_z:
            blocked = "beyond stop"
        elif (p.direction == "long_only" and want_dir < 0) or (p.direction == "short_only" and want_dir > 0):
            blocked = "direction not allowed"

        if blocked is None and (self.direction in (0, want_dir)):
            for k, ez in enumerate(p.entry_z):
                if abs(z) >= ez and k not in self.open_levels:
                    self.open_levels.add(k)
                    self.direction = want_dir
                    reason = f"ENTRY L{k + 1} z={z:+.2f}"
        elif blocked and reason == "hold" and abs(z) >= p.entry_z[0] and self.direction == 0:
            reason = f"skip: {blocked}"

        # ---------- sizing ----------
        levels = len(self.open_levels) * self.direction
        unit = p.unit_notional
        size_note = ""
        if p.risk_per_level > 0 and math.isfinite(st.spread_vol) and st.spread_vol > 0:
            ann = st.spread_vol * math.sqrt(self.cfg.costs.bars_per_year)
            unit = min(self.cfg.risk.capital * p.risk_per_level / ann, p.unit_notional * p.max_size_mult)
            size_note = f"vol-sized ${unit:,.0f}/level"
        self._beta_hist.append(hb)
        if (p.beta_instability_cut and len(self._beta_hist) == self._beta_hist.maxlen
                and abs(self._beta_hist[0]) > 1e-9
                and abs(hb / self._beta_hist[0] - 1) > p.beta_instability_cut):
            unit *= 0.5
            size_note += " beta unstable: half size"
        notional = levels * unit
        if p.trend_tilt and rg.regime == Regime.RISK_ON and levels:
            notional *= (1 + p.trend_tilt) if levels > 0 else (1 - p.trend_tilt)
        target_qty = int(round(notional / tgt)) if tgt > 0 else 0
        if p.sizing == "shares":
            # fixed share counts: N target shares vs M hedge shares per level (e.g. 1 MU : 1 QQQ)
            target_qty = levels * int(p.unit_shares)
            d = Decision(target_qty, dict(self._ratios), reason, levels, self._diag(st, rg),
                         {h: -levels * int(p.hedge_shares) for h in self.hedges[:1]})
            d.diagnostics["sizing"] = f"{p.unit_shares}:{p.hedge_shares} shares per level"
            return d
        # hedge $ per target $ : -beta_i, refreshed only when beyond the band (cuts churn)
        for h, b in zip(self.hedges, st.hedge_betas):
            cur = self._ratios.get(h, 0.0)
            new = -1.0 if p.leg_ratio == "one_to_one" else -b
            if cur == 0.0 or abs(new - cur) > p.hedge_rebalance_band * abs(cur):
                self._ratios[h] = new
        d = Decision(target_qty, dict(self._ratios), reason, levels, self._diag(st, rg))
        if size_note:
            d.diagnostics["sizing"] = size_note.strip()
        return d

    def _diag(self, st: SpreadState, rg: RegimeState) -> dict:
        return {"z": st.z, "beta": st.beta, "betas": st.hedge_betas, "half_life": st.half_life,
                "corr": st.corr, "r2": st.r2, "regime": rg.regime.value,
                "stock_bond_corr": rg.stock_bond_corr, "cooldown": self.cooldown}


class LegGridStrategy:
    """The original idea, implemented faithfully for comparison.

    Direction from QQQ vs its MA. Uptrend: long u shares target, short u
    shares QQQ (1:1 share count). Each leg runs its own price grid:
      target leg : buy one unit per step down, sell one unit per step up
                   (inventory 0..max_levels units)
      hedge leg  : cover one unit per step down, short one more per step up;
                   can 'reverse' to net long after enough steps down
                   (inventory -max..+max units)
    Downtrend mirrors everything. A direction flip flattens and re-anchors.
    """

    def __init__(self, cfg: EngineConfig):
        self.cfg = cfg
        self.p = cfg.leg
        self.ma = MovingAverage(self.p.trend_ma)
        self.d = 0
        self.u = 0
        self.anchor = {}
        self.level = {}

    def state_dict(self) -> dict:
        return {"d": self.d, "u": self.u, "anchor": self.anchor, "level": self.level}

    def load_state(self, s: dict) -> None:
        self.d, self.u = s.get("d", 0), s.get("u", 0)
        self.anchor, self.level = s.get("anchor", {}), s.get("level", {})

    def reset_session(self) -> None:
        self.d = 0          # re-anchor next session

    def warm(self, prices: dict) -> None:
        self.ma.update(prices[self.cfg.hedge])

    def _step_levels(self, sym: str, px: float) -> None:
        a, step = self.anchor[sym], self.p.step_pct
        lv = self.level[sym]
        while px >= a * (1 + (lv + 1) * step):
            lv += 1
        while px <= a * (1 + (lv - 1) * step) and (1 + (lv - 1) * step) > 0:
            lv -= 1
        self.level[sym] = lv

    def on_bar(self, prices: dict, blackout: bool = False) -> Decision:
        t, h = self.cfg.target, self.cfg.hedge
        m = self.ma.update(prices[h])
        if m is None:
            return Decision(0, {h: 0.0}, "warmup", 0, {}, {h: 0})
        d = 1 if prices[h] > m else -1
        reason = "hold"
        if d != self.d:
            self.d = d
            self.u = self.p.unit_shares or max(1, int(round(self.p.unit_notional / prices[t])))
            self.anchor = {t: prices[t], h: prices[h]}
            self.level = {t: 0, h: 0}
            reason = f"RE-ANCHOR trend {'UP' if d > 0 else 'DOWN'}"
        else:
            self._step_levels(t, prices[t])
            self._step_levels(h, prices[h])
        mx = self.p.max_levels
        lt, lh = self.level[t], self.level[h]
        tq = d * self.u * min(max(1 - d * lt, 0), mx)
        hq = -d * self.u * min(max(1 + d * lh, -mx), mx)
        return Decision(tq, {h: 0.0}, reason, int(tq / self.u) if self.u else 0,
                        {"trend": d, "lvl_t": lt, "lvl_h": lh}, {h: hq})


class StaticPairStrategy:
    """Long target / short hedge at a fixed 1:1 ratio, held continuously (no grid).

    Rules
      filter "always":       always long target $U, short hedge $U (or equal shares)
      filter "uptrend_only": that position only while the hedge (QQQ) is above its MA, else flat
      filter "trend_flip":   long target / short hedge in uptrends, reversed in downtrends
    Net exposure is roughly (beta - 1) x U of the hedge index: it profits when the market rises
    and/or the target outperforms, and loses when the market falls. Beta and z-score are computed
    for the dashboard only; they do not drive trades.
    """

    def __init__(self, cfg: EngineConfig):
        self.cfg = cfg
        self.p = cfg.static
        self.ma = MovingAverage(self.p.trend_ma)
        self.model = RollingSpread(self.p.diag_lookback, 1)
        self.regime = RegimeDetector(cfg.regime.ma, cfg.regime.corr_window)

    def state_dict(self) -> dict:
        return {}

    def load_state(self, d: dict) -> None:
        pass

    def reset_session(self) -> None:
        pass

    def warm(self, prices: dict) -> None:
        t, h = self.cfg.target, self.cfg.hedge
        self.ma.update(prices[h])
        self.model.update(prices[t], [prices[h]])
        self.regime.update(prices[h], prices.get(self.cfg.bond) if self.cfg.bond else None)

    def on_bar(self, prices: dict, blackout: bool = False) -> Decision:
        t, h = self.cfg.target, self.cfg.hedge
        m = self.ma.update(prices[h])
        st = self.model.update(prices[t], [prices[h]])
        rg = self.regime.update(prices[h], prices.get(self.cfg.bond) if self.cfg.bond else None)
        diag = {"z": st.z, "beta": st.beta, "half_life": st.half_life, "corr": st.corr,
                "regime": rg.regime.value, "stock_bond_corr": rg.stock_bond_corr}
        if self.p.filter == "always":
            d = 1
        elif m is None:
            return Decision(0, {h: 0.0}, "warmup", 0, diag, {h: 0})
        else:
            up = prices[h] > m
            d = (1 if up else 0) if self.p.filter == "uptrend_only" else (1 if up else -1)
        if self.p.ratio == "shares" and self.p.unit_shares:
            tq = d * int(self.p.unit_shares)                       # literally N target shares
            hq = -d * int(self.p.hedge_shares or self.p.unit_shares)
        elif self.p.ratio == "shares":
            tq = d * int(round(self.p.unit_notional / prices[t]))
            hq = -tq
        else:
            tq = d * int(round(self.p.unit_notional / prices[t]))
            hq = -d * int(round(self.p.unit_notional / prices[h]))
        reason = {1: "HOLD long target / short hedge", -1: "HOLD short target / long hedge", 0: "flat (filter)"}[d]
        return Decision(tq, {h: 0.0}, reason, d, diag, {h: hq})


def make_strategy(cfg: EngineConfig):
    if cfg.strategy == "pair_static":
        return StaticPairStrategy(cfg)
    return SpreadGridStrategy(cfg) if cfg.strategy == "spread_grid" else LegGridStrategy(cfg)
