"""Typed configuration, loaded from TOML and validated before anything trades."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields, asdict
from pathlib import Path
from typing import Any


@dataclass
class SpreadGridParams:
    """Beta-hedged spread grid. Defaults = the most robust set from reports/backtest_study.

    mode "mean_reversion": grid levels fade the spread back to its mean.
    mode "momentum":       ride the spread when the target persistently out/under-performs.
    """
    mode: str = "mean_reversion"
    lookback: int = 26                 # bars for the rolling hedge regression
    zwin: int = 0                      # bars for z-score stats (0 = same as lookback)
    entry_z: tuple = (2.0, 2.5)        # one grid level per threshold
    exit_z: float = 0.0                # close all levels once |z| is back inside this
    level_exit_step: float = 0.0       # >0: also scale out level k when |z| < entry_k - step
    stop_z: float = 3.0                # flatten beyond this (mean_reversion only)
    cooldown_bars: int = 4
    unit_notional: float = 10_000.0    # target-leg $ per grid level
    beta_min: float = 0.3              # refuse new levels if hedge beta leaves this band
    beta_max: float = 5.0
    max_half_life: float = 6.0         # bars; refuse when spread reverts too slowly
    min_corr: float = 0.0              # refuse when return correlation to QQQ falls below
    trend_tilt: float = 0.0            # 0 = neutral; 0.25 -> long-spread x1.25 / short x0.75 in RISK_ON
    regime_rule: str = "flat_riskoff"  # "none" | "no_long_riskoff" | "no_new_riskoff" | "flat_riskoff"
    hedge_rebalance_band: float = 0.10 # re-size hedge only when beta moved >10%
    leg_ratio: str = "beta"            # "beta": hedge $ = beta x target $ | "one_to_one": equal $ both legs
    direction: str = "both"            # "both" | "long_only" (only long target/short hedge) | "short_only"
    risk_per_level: float = 0.0        # >0: size each level so it carries this annual vol as a fraction of
                                       #     capital (e.g. 0.02 = 2%); 0 = fixed unit_notional
    max_size_mult: float = 3.0         # cap on vol-scaled size vs unit_notional
    beta_instability_cut: float = 0.30 # halve size when hedge beta moved >30% vs 1 lookback ago
    sizing: str = "notional"           # "notional": unit_notional $ per level | "shares": fixed share counts
    unit_shares: int = 1               # sizing="shares": target shares per level (1 MU ...)
    hedge_shares: int = 1              # sizing="shares": hedge shares per level (... vs 1 QQQ)


@dataclass
class LegGridParams:
    """The original idea: 1:1 shares, independent grid on each leg."""
    step_pct: float = 0.05             # grid spacing as % of anchor price
    max_levels: int = 4                # inventory cap per leg in units
    unit_shares: int = 0               # 0 = auto-size target leg to unit_notional
    unit_notional: float = 10_000.0
    trend_ma: int = 40                 # direction filter on the hedge symbol (QQQ)


@dataclass
class StaticPairParams:
    """Fixed 1:1 pair: long target / short hedge (your original idea, without the grid)."""
    unit_notional: float = 10_000.0    # $ per leg (ratio="dollar", or ratio="shares" with unit_shares=0)
    ratio: str = "dollar"              # "dollar" = equal $ per leg | "shares" = equal share count
    unit_shares: int = 0               # ratio="shares": target shares (1 = literally 1 MU); 0 = from unit_notional
    hedge_shares: int = 0              # ratio="shares": hedge shares (0 = same as the target leg)
    filter: str = "always"             # "always" | "uptrend_only" (flat when hedge < MA) | "trend_flip"
    trend_ma: int = 40                 # bars for the hedge-symbol trend filter
    diag_lookback: int = 52            # bars for the beta / z-score shown on the dashboard


@dataclass
class RegimeParams:
    ma: int = 40                       # bars for QQQ / IEF trend filters
    corr_window: int = 26              # bars for stock/bond correlation


@dataclass
class DataParams:
    history: str = "yfinance"          # "yfinance" | "alphavantage" | "csv" | "ibkr"
    quotes: str = "yfinance"           # "yfinance" | "finnhub" | "alphavantage" | "ibkr"
    interval: str = "1d"               # bar size the strategy runs on: "1d", "60m", "15m", "5m"
    history_bars: int = 300            # warm-up bars fetched at start (>= lookback)
    poll_seconds: float = 5.0          # live quote polling cadence
    csv_dir: str = "data"


@dataclass
class SessionParams:
    """Intraday only (interval ending in 'm'). Times are US/Eastern regular hours."""
    flat_at_close: bool = True        # no overnight risk: flatten on the bar before the close
    skip_open_bars: int = 1           # no new entries in the first N bars (opening auction noise)
    no_entry_last_bars: int = 3       # no new entries in the last N bars


@dataclass
class RiskLimits:
    capital: float = 100_000.0
    max_gross_leverage: float = 3.0        # gross $ / capital
    max_symbol_notional: float = 150_000.0
    max_order_notional: float = 60_000.0   # fat-finger guard
    max_order_qty: int = 5_000
    max_daily_loss_pct: float = 0.03       # kill switch: halt for the day
    max_drawdown_pct: float = 0.20         # kill switch: halt until manual reset
    price_collar_bps: float = 150.0        # reject limits too far from last price
    max_orders_per_min: int = 30
    stale_data_seconds: float = 120.0      # live only
    blackout_dates: list = field(default_factory=list)  # e.g. earnings: ["2026-12-17"]
    kill_file: str = "KILL"                # touch this file to halt instantly


@dataclass
class ExecutionParams:
    lead_leg: str = "target"         # trade the less liquid leg first, then hedge actual fill
    limit_offset_bps: float = 5.0    # limit vs reference price: >0 marketable, 0 = at mid/last, <0 passive
    leg_timeout_s: float = 20.0      # cancel lead leg if unfilled after this
    hedge_retry: int = 3             # widen-and-retry hedge leg, then go market
    hedge_widen_bps: float = 10.0
    min_rebalance_shares: int = 1
    rebalance_band_pct: float = 0.0  # skip same-side resizes smaller than this fraction of the position


@dataclass
class CostModel:
    commission_per_share: float = 0.005    # IBKR fixed-style
    commission_min: float = 1.0
    slippage_bps: float = 5.0
    borrow_rate_annual: float = 0.005      # on short notional
    bars_per_year: int = 52


@dataclass
class EngineConfig:
    target: str = "MU"
    hedge: str = "QQQ"
    extra_hedges: list = field(default_factory=list)   # e.g. ["IEF"] -> hedge on QQQ+IEF
    bond: str = "IEF"                                  # regime confirmation feed; "" disables
    strategy: str = "spread_grid"          # "spread_grid" | "leg_grid" | "pair_static"
    mode: str = "backtest"                 # "backtest" | "paper" | "live"
    broker: str = "paper"                  # "paper" | "ibkr"
    approval: str = "auto"                 # "auto" | "console"
    db_path: str = "state/spreadgrid.db"
    fill_mode: str = "next_close"          # backtest: "next_close" (conservative) | "same_close"
    spread: SpreadGridParams = field(default_factory=SpreadGridParams)
    leg: LegGridParams = field(default_factory=LegGridParams)
    static: StaticPairParams = field(default_factory=StaticPairParams)
    regime: RegimeParams = field(default_factory=RegimeParams)
    session: SessionParams = field(default_factory=SessionParams)
    data: DataParams = field(default_factory=DataParams)
    risk: RiskLimits = field(default_factory=RiskLimits)
    execution: ExecutionParams = field(default_factory=ExecutionParams)
    costs: CostModel = field(default_factory=CostModel)

    def validate(self) -> None:
        errs = []
        if self.static.filter not in ("always", "uptrend_only", "trend_flip"):
            errs.append(f"unknown static.filter {self.static.filter}")
        if self.static.ratio not in ("dollar", "shares"):
            errs.append(f"unknown static.ratio {self.static.ratio}")
        if self.strategy not in ("spread_grid", "leg_grid", "pair_static"):
            errs.append(f"unknown strategy {self.strategy}")
        if self.mode not in ("backtest", "paper", "live"):
            errs.append(f"unknown mode {self.mode}")
        if self.mode == "live" and self.broker == "paper":
            errs.append("mode=live requires a real broker (broker='ibkr')")
        s = self.spread
        if list(s.entry_z) != sorted(s.entry_z):
            errs.append("spread.entry_z must be ascending")
        if s.mode not in ("mean_reversion", "momentum"):
            errs.append(f"unknown spread.mode {s.mode}")
        if s.mode == "mean_reversion" and s.stop_z <= max(s.entry_z):
            errs.append("spread.stop_z must exceed the largest entry_z")
        if s.mode == "mean_reversion" and s.exit_z >= min(s.entry_z):
            errs.append("spread.exit_z must be below the smallest entry_z")
        if s.lookback < 10:
            errs.append("spread.lookback too short for a stable regression")
        if not 0 < self.risk.max_daily_loss_pct < 1:
            errs.append("risk.max_daily_loss_pct must be a fraction")
        if s.sizing not in ("notional", "shares"):
            errs.append(f"unknown spread.sizing {s.sizing}")
        if s.leg_ratio not in ("beta", "one_to_one"):
            errs.append(f"unknown spread.leg_ratio {s.leg_ratio}")
        if s.direction not in ("both", "long_only", "short_only"):
            errs.append(f"unknown spread.direction {s.direction}")
        if s.regime_rule not in ("none", "no_long_riskoff", "no_new_riskoff", "flat_riskoff"):
            errs.append(f"unknown spread.regime_rule {s.regime_rule}")
        if self.target in [self.hedge, *self.extra_hedges]:
            errs.append("target and hedge must differ")
        if errs:
            raise ValueError("Invalid config:\n  - " + "\n  - ".join(errs))


def _merge(dc_cls, data: dict[str, Any]):
    kwargs = {}
    names = {f.name: f for f in fields(dc_cls)}
    for k, v in data.items():
        if k not in names:
            raise ValueError(f"Unknown config key '{k}' for {dc_cls.__name__}")
        if isinstance(v, list) and k == "entry_z":
            v = tuple(v)
        kwargs[k] = v
    return dc_cls(**kwargs)


def load_config(path: str | Path | None = None, **overrides) -> EngineConfig:
    data: dict[str, Any] = {}
    if path:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    data.update(overrides)
    sub = {"spread": SpreadGridParams, "leg": LegGridParams, "risk": RiskLimits, "static": StaticPairParams,
           "regime": RegimeParams, "data": DataParams, "session": SessionParams,
           "execution": ExecutionParams, "costs": CostModel}
    kwargs = {}
    for k, v in data.items():
        if k in sub:
            kwargs[k] = _merge(sub[k], v) if isinstance(v, dict) else v
        else:
            kwargs[k] = v
    cfg = EngineConfig(**kwargs)
    cfg.validate()
    return cfg


def config_dict(cfg: EngineConfig) -> dict:
    return asdict(cfg)
