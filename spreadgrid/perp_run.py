"""Run the continuous perp stat arb (+ optional dashboard) — the process Render keeps alive.

    python -m spreadgrid perp --serve          # engine + dashboard on $PORT (password: SG_ADMIN_PASSWORD)
"""
from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from .brokers.paper import PaperBroker
from .config import load_config
from .feeds.hyperliquid import DEFAULT_MAP, HyperliquidStream, watch_only
from .journal import Journal
from .live_multi import ticker_pnl
from .multi import rolling_gate
from .perp_live import PerpLiveEngine, PerpParams
from .persist import PgMirror

log = logging.getLogger("spreadgrid.perp_run")
NY = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parents[1]


def load_live_params(path=None, **overrides) -> PerpParams:
    """PerpParams from config/live_rules.json (the walk-forward-chosen rules) + CLI overrides."""
    f = Path(path) if path else ROOT / "config/live_rules.json"
    if not f.is_absolute() and not f.exists():
        f = ROOT / f
    p = PerpParams()
    if f.exists():
        lr = json.load(open(f))
        r = lr.get("rules", {})
        p.entry_z, p.exit_z = float(r.get("entry_z", p.entry_z)), float(r.get("exit_z", p.exit_z))
        p.max_open = int(lr.get("cap", p.max_open))
        p.side = "both" if r.get("side", "long") == "both" else "long"
        if r.get("regime_ma"):
            p.trend_filter, p.trend_ma = True, int(r["regime_ma"])
        if r.get("max_hold"):
            p.max_hold_s = float(r["max_hold"]) * 86400 * 7 / 5          # trading days -> seconds
        if lr.get("ml_enabled") is True:
            p.use_ml = True
    for k, v in overrides.items():
        if v is not None:
            setattr(p, k, v)
    return p


def load_bc_rules(path=None, sizing=None, **overrides):
    """(BCParams, bar_seconds, PerpParams) for the beta_capture mode from config/beta_capture_rules.json."""
    from .beta_capture import BCParams
    f = Path(path) if path else ROOT / "config/beta_capture_rules.json"
    if not f.is_absolute() and not f.exists():
        f = ROOT / f
    lr = json.load(open(f)) if f.exists() else {}
    bc = BCParams.from_dict(lr.get("params", {}))
    for k, v in overrides.items():
        if v is not None and hasattr(bc, k):
            setattr(bc, k, v)
    if sizing:
        bc.sizing = sizing
    bar_s = int(lr.get("bar_seconds", 300))
    p = PerpParams(sizing=bc.sizing, unit_shares=bc.unit_shares, hedge_shares=bc.unit_shares, unit=bc.unit_notional,
                   max_open=bc.top_k, confirm_s=bc.confirm * bar_s, min_hold_s=0.0, side="both")
    return bc, bar_s, p


def _intraday_bars(syms: list[str], bar_s: int, stream=None, n: int = 1500) -> pd.DataFrame:
    """Warm-up bars: the repo's yfinance file if fresh (< 4 days old), else Hyperliquid candles
    scaled by the stream's stock-equivalent calibration factors."""
    iv = {300: "5m", 3600: "60m"}.get(bar_s, "5m")
    f = ROOT / f"data/intraday/close_{iv}.csv.gz"
    if f.exists():
        b = pd.read_csv(f, index_col=0, parse_dates=True).sort_index()
        if (pd.Timestamp.now(tz="UTC") - b.index[-1]).days < 4 or stream is None:
            return b
    from .feeds.hyperliquid import hl_candles
    cols = {}
    hiv = {"5m": "5m", "60m": "1h"}[iv]
    for s_ in syms:
        coin = getattr(stream, "map", {}).get(s_)
        if not coin:
            continue
        c = hl_candles(coin, hiv, n)
        if c:
            k = getattr(stream, "factor", {}).get(s_, 1.0)
            cols[s_] = pd.Series([v * k for _, v in c], index=pd.to_datetime([t for t, _ in c], unit="ms", utc=True))
        time.sleep(0.05)
    b = pd.DataFrame(cols).sort_index()
    log.info("warm-up bars from Hyperliquid candles: %s", b.shape)
    return b


def run(config="config/mu_qqq_daily.toml", db="state/perp_live.db", serve=False, port=8080,
        tickers=None, params: PerpParams | None = None, max_loops=None, stream=None, history=None,
        mirror: PgMirror | None | bool = None, models_dir=None, sleep_s: float = 1.0,
        strategy: str = "beta_capture", bc_rules=None, bc_overrides: dict | None = None, bars=None):
    cfg = load_config(ROOT / config if not Path(config).is_absolute() else config, mode="paper")
    cfg.risk.max_symbol_notional = max(cfg.risk.max_symbol_notional, 100_000)
    cfg.risk.max_order_notional = max(cfg.risk.max_order_notional, 60_000)
    cfg.risk.max_gross_leverage = max(cfg.risk.max_gross_leverage, 3.0)
    bc = None
    if strategy == "beta_capture":
        bc, bar_s, p0 = load_bc_rules(bc_rules, **(bc_overrides or {}))
        if params is not None:                    # CLI overrides on sizing / units
            p0.sizing, p0.unit, p0.unit_shares, p0.hedge_shares = params.sizing, params.unit, params.unit_shares, params.hedge_shares
            p0.trade_hours = params.trade_hours
            bc.sizing = params.sizing
        params = p0
    params = params or load_live_params()
    px = history if history is not None else pd.read_csv(ROOT / "data/universe/close_1d.csv", index_col=0, parse_dates=True)
    tickers = tickers or [t for t in DEFAULT_MAP if t not in ("QQQ", "SMH", "TLT", "IEF") and t in px]
    dbp = str(ROOT / db) if not Path(db).is_absolute() and db != ":memory:" else db
    j = Journal(dbp)
    # durable state: restore from Postgres (DATABASE_URL) BEFORE the engine reads the journal
    if mirror is None:
        mirror = PgMirror.from_env(Path(db).stem)
    elif mirror is False:
        mirror = None
    if mirror is not None:
        mirror.restore(j)
    if serve:                                   # bind the port first: hosts kill apps that start slowly
        from .dashboard.server import serve as dserve
        srv = dserve([dbp], int(os.environ.get("PORT", port)), str(ROOT / "results"),
                     "0.0.0.0" if os.environ.get("SG_ADMIN_PASSWORD") else "127.0.0.1")
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    if bc is not None:
        return _run_beta_capture(cfg, j, dbp, tickers, params, bc, bar_s, stream, mirror, px, max_loops, sleep_s, bars)
    gate_file = ROOT / "results/perp_gate.json"
    g = json.load(open(gate_file)) if gate_file.exists() else {}
    if g and set(g.get("tickers", [])) >= set(tickers):
        allowed, sharpe = set(g["allowed"]), g["trailing_sharpe"]
        log.info("gate from %s (as of %s): %s", gate_file.name, g.get("asof"), sorted(allowed))
    else:
        log.info("history to %s; computing the gate for %d perp tickers", px.index[-1].date(), len(tickers))
        from .perp_gate import compute_gate
        g = compute_gate(px, tickers, cfg)
        allowed, sharpe = set(g["allowed"]), g["trailing_sharpe"]
    allowed = (allowed & set(tickers)) - watch_only()
    log.info("gate allows %d of %d: %s", len(allowed), len(tickers), sorted(allowed))
    j.put("gate", {"allowed": sorted(allowed), "trailing_sharpe": sharpe})
    j.put("perp_live", {"ts": datetime.now(timezone.utc).isoformat(), "board": {}, "params": vars(params),
                        "hedge": cfg.hedge, "trades": [], "capital": cfg.risk.capital, "starting": True})
    stream = stream or HyperliquidStream(tickers + [cfg.hedge])
    last = px.index[-1]
    close_ms = int(datetime(last.year, last.month, last.day, 16, 0, tzinfo=NY).timestamp() * 1000)
    if hasattr(stream, "calibrate"):
        cached = j.get("calibration") or {}
        if cached.get("asof") == str(last.date()) and cached.get("factors"):
            stream.factor.update(cached["factors"])           # wake-up from sleep: no re-calibration
            log.info("calibration reused from the journal (%d factors, as of %s)", len(cached["factors"]), cached["asof"])
        else:
            f = stream.calibrate({t: float(px[t].iloc[-1]) for t in tickers + [cfg.hedge]
                                  if px[t].iloc[-1] == px[t].iloc[-1]}, close_ms)
            j.put("calibration", {"asof": str(last.date()), "factors": f})
    ml = guard = feat_src = None
    if params.use_ml:
        from .ml import LiveGuard, MetaModel
        ml = MetaModel.load(models_dir or ROOT / "models")
        guard = LiveGuard.from_state(j.get("ml_guard"))
        if ml is None:
            log.warning("use_ml set but no model artifact found; rules-only")
        else:
            log.info("ML meta-filter %s loaded (guard %s)", ml.version, "on" if guard.enabled else f"OFF: {guard.reason}")
    feat_src = _daily_features(px, cfg)          # features are logged at every entry (retraining data)
    broker = PaperBroker(cfg.costs, fill_on_submit=True)
    eng = PerpLiveEngine(cfg, tickers, px, broker, j, allowed, params, ml=ml, guard=guard, mirror=mirror,
                         funding_src=getattr(stream, "funding", None), features_src=feat_src)
    if mirror is not None:
        mirror.start(j)
    stop = {"f": False}
    try:
        signal.signal(signal.SIGTERM, lambda *a: stop.update(f=True))
        signal.signal(signal.SIGINT, lambda *a: stop.update(f=True))
    except ValueError:
        pass                                   # not in main thread (tests)
    loops = 0
    syms = tickers + [cfg.hedge]
    while not stop["f"]:
        loops += 1
        if max_loops and loops > max_loops:
            break
        now = datetime.now(timezone.utc)
        q = stream.quotes(syms)
        prices = {s: p for s, (p, _) in q.items()}
        ages = {s: (now - ts).total_seconds() for s, (_, ts) in q.items()}
        if prices.get(cfg.hedge):
            try:
                eng.tick(now, prices, ages)
            except Exception:
                log.exception("tick failed")
        if loops % 300 == 1:
            lv = eng.live or {}
            zs = {t: round(float(b["z"]), 2) for t, b in (lv.get("board") or {}).items() if b.get("z") is not None}
            log.info("heartbeat: %d prices via %s, equity %.2f, open %s, trades %d, z %s", len(prices),
                     getattr(stream, "mode", "?"), lv.get("equity", 0), {t: p.get("status") for t, p in (lv.get("pairs") or {}).items()},
                     len(lv.get("trades") or []), dict(sorted(zs.items(), key=lambda x: -x[1])[:5]))
        if loops % 10 == 0 and j.get("reset_request"):
            eng.risk.reset()
            j.put("reset_request", False)
        if sleep_s:
            time.sleep(sleep_s)
    eng._save(force=True)
    if mirror is not None:
        mirror.close(j)
    stream.close()
    return eng


def _daily_features(px: pd.DataFrame, cfg) -> callable:
    """Per-ticker ML features from daily closes (computed once at start; the live z overrides)."""
    from .ml import features
    from .vector import add_diagnostics, rolling_spread
    cache: dict = {}

    def get(t: str) -> dict:
        if t not in cache:
            s = add_diagnostics(rolling_spread(px[t].dropna().tail(800), px[cfg.hedge], 252), 252)
            f = features(s, px[cfg.hedge], px[cfg.bond] if cfg.bond in px else None)
            cache[t] = f.iloc[-1].to_dict() if len(f) else {}
        return cache[t]
    return get


def _run_beta_capture(cfg, j, dbp, tickers, params, bc, bar_s, stream, mirror, px, max_loops, sleep_s, bars):
    """Live loop for the default beta_capture mode (regime + upside/downside-beta ranking)."""
    from .beta_live import BetaCaptureEngine
    tickers = [t for t in tickers if t not in watch_only()]
    if "SMH" in DEFAULT_MAP and "SMH" not in tickers:      # the research universe includes SMH
        tickers.append("SMH")
    bond = "TLT"
    syms = tickers + [cfg.hedge, bond]
    j.put("perp_live", {"ts": datetime.now(timezone.utc).isoformat(), "strategy": "beta_capture", "board": {},
                        "params": vars(params), "bc": bc.to_dict(), "hedge": cfg.hedge, "trades": [],
                        "capital": cfg.risk.capital, "starting": True})
    stream = stream or HyperliquidStream(syms)
    if hasattr(stream, "calibrate"):
        last = px.index[-1]
        cached = j.get("calibration") or {}
        if cached.get("asof") == str(last.date()) and cached.get("factors"):
            stream.factor.update(cached["factors"])
        else:
            close_ms = int(datetime(last.year, last.month, last.day, 16, 0, tzinfo=NY).timestamp() * 1000)
            f = stream.calibrate({t: float(px[t].iloc[-1]) for t in syms if t in px and px[t].iloc[-1] == px[t].iloc[-1]},
                                 close_ms)
            j.put("calibration", {"asof": str(last.date()), "factors": f})
    bars = bars if bars is not None else _intraday_bars(syms, bar_s, stream)
    broker = PaperBroker(cfg.costs, fill_on_submit=True)
    eng = BetaCaptureEngine(cfg, [t for t in tickers if t in px], px, broker, j, set(tickers), params, bc=bc,
                            bars=bars, bar_seconds=bar_s, bond=bond, mirror=mirror,
                            funding_src=getattr(stream, "funding", None))
    log.info("beta_capture: %d names, bars %s, confirm %.0fs, bond filter %s, reverse %s, top-%d, sizing %s",
             len(eng.names), bar_s, eng.confirm_s, bc.bond_filter, bc.reverse, bc.top_k, params.sizing)
    if mirror is not None:
        mirror.start(j)
    stop = {"f": False}
    try:
        signal.signal(signal.SIGTERM, lambda *a: stop.update(f=True))
        signal.signal(signal.SIGINT, lambda *a: stop.update(f=True))
    except ValueError:
        pass
    loops = 0
    while not stop["f"]:
        loops += 1
        if max_loops and loops > max_loops:
            break
        now = datetime.now(timezone.utc)
        q = stream.quotes(syms)
        prices = {s: p for s, (p, _) in q.items()}
        ages = {s: (now - ts).total_seconds() for s, (_, ts) in q.items()}
        if prices.get(cfg.hedge):
            try:
                eng.tick(now, prices, ages)
            except Exception:
                log.exception("tick failed")
        if loops % 300 == 1:
            rg = (eng.live or {}).get("regime", {})
            log.info("heartbeat: %s (QQQ %s, bond %s) open %s equity %.2f top-long %s", rg.get("label"),
                     rg.get("qqq", {}).get("state"), rg.get("bond", {}).get("state"),
                     {t: p.get("side") for t, p in ((eng.live or {}).get("pairs") or {}).items()},
                     (eng.live or {}).get("equity", 0), rg.get("top_long"))
        if loops % 10 == 0 and j.get("reset_request"):
            eng.risk.reset()
            j.put("reset_request", False)
        if sleep_s:
            time.sleep(sleep_s)
    eng._save(force=True)
    if mirror is not None:
        mirror.close(j)
    stream.close()
    return eng
