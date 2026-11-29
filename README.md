# SpreadGrid — pair / spread grid execution engine (any ticker vs QQQ, with IEF regime)

One codebase for research, backtest, paper and live trading. The **same** strategy, risk manager
and order manager run in every mode; only the broker adapter and the data feed change, so what you
backtest is what trades.

```
history provider ─┐                        ┌─> RiskManager (pre-trade + kill switches)
(yfinance/AV/IBKR)│                        │
quote provider ───┼─> Engine ─> Strategy ──┼─> Approval gate (new exposure only)
(yfinance/Finnhub │   (bars,   (target     │
 /AV/IBKR)        │    ticks)   positions) └─> OrderManager ─> Broker (Paper | IBKR)
                  └─> RegimeDetector (QQQ trend + IEF flight-to-quality)     │
SQLite journal <── orders, fills, decisions, equity, strategy state <────────┘
```

## Quick start

```bash
pip install -r requirements.txt
python -m pytest -q tests                                   # 17 tests: accounting, rules, OMS, risk, live loop

# 1) Score any universe vs QQQ with LIVE history (no static files)
python -m spreadgrid scan --universe MU,AMD,SNDK,NVDA,AVGO,TSM --interval 1wk
python -m spreadgrid scan --universe MU,AMD,SNDK --interval 1d   # re-learn on daily bars

# 2) Backtest both designs (your 1:1 leg grid vs beta-hedged spread grid)
python -m spreadgrid backtest --target MU --strategy both --interval 1wk --no-kill

# 3) Paper trade with live quotes (asks y/n before new exposure)
python -m spreadgrid paper --config config/mu_qqq.toml

# 4) Status / audit trail
python -m spreadgrid status --db state/mu_qqq.db

# 5) Live (IB Gateway, paper account port 4002 first!)
pip install ib_async
# set broker = "ibkr" and mode = "live" in the config
python -m spreadgrid live --config config/mu_qqq.toml
```

Data keys (optional): `FINNHUB_API_KEY` (real-time quotes, free tier), `ALPHAVANTAGE_API_KEY`
(+ `ALPHAVANTAGE_ENTITLEMENT=realtime` on premium). With no keys, yfinance is used.

## Dashboard (institutional desk view)

```bash
python -m spreadgrid replay --config config/mu_qqq.toml --interval 1wk --db state/mu_qqq.db   # optional: fill from a backtest
python -m spreadgrid dashboard --db state/mu_qqq.db,state/amd_qqq.db --port 8080               # http://127.0.0.1:8080
DASH_USER=me DASH_PASSWORD=... python -m spreadgrid serve --config config/mu_qqq.toml          # engine + dashboard, one process
```

One tab per book. Shows: equity / total and day P&L / gross-net / drawdown vs limit, the live spread
z-score with entry/exit/stop bands and shaded open grid levels, positions by leg with unrealised P&L,
strategy state, hedge beta and half-life, risk-limit meters, QQQ/IEF regime with RISK_OFF shading,
order/fill/decision blotter, scanner beta score cards per interval, and the intraday walk-forward
study. **Kill switch** and **Resume** buttons write to the engine (kill file / reset request); the
dashboard never sends orders. Password-protected via HTTP Basic (`DASH_USER`/`DASH_PASSWORD`); without a
password it only listens on 127.0.0.1. `render.yaml` deploys engine + dashboard to Render.

## Intraday results (GitHub Actions, refreshed after every US close)

`.github/workflows/intraday.yml` downloads 5m/15m (60 days) and 60m (2 years) bars with yfinance,
runs `research/intraday_study.py` and the scanner, and commits `data/` + `results/`.
Finding (Nov 2026): **no ticker/interval passes** — mean reversion has ~zero edge even before costs,
momentum's small gross edge disappears at 1 bp per side. Intraday trading stays off until a run passes.

## Fixed 1:1 pair (`strategy = "pair_static"`, config/mu_qqq_static.toml)

Long $10k MU / short $10k QQQ, held continuously, no grid. Weekly engine backtest 2015 – Nov 2026:
about +$21k, worst drawdown about −$12k, 6 losing years of 12; almost all of the gain came in 2025–26
(2015–2024 was roughly flat). It profits when the market rises and/or MU beats QQQ and loses when QQQ
falls (MU usually falls more). Filters `uptrend_only` and `trend_flip` tested slightly worse.

```bash
python -m spreadgrid paper --config config/mu_qqq_static.toml
```

## Every ticker, live (`python -m spreadgrid multi`)

The daily z-score rules (252-day beta, BUY stock + SHORT QQQ at z ≥ +1.0, close at z ≤ +0.5, $10k per
leg) run on every ticker; all pairs share ONE netted QQQ hedge. A rolling gate lets a ticker open trades
only if its own rule P&L before today has Sharpe ≥ 0.3. Netted $100k book backtest 2015 – Nov 2026:
+$34.7k, Sharpe 0.72, worst drop −$5.9k, 3 losing years of 12, max 4 pairs open; 2026 +$15.3k.

Live prices: `--feed finnhub` streams real-time trades over WebSocket (free key, ≤ 50 symbols,
sub-second); `--feed ibkr` uses IB Gateway streaming quotes (use it when IBKR executes).

```bash
export FINNHUB_API_KEY=...
python -m spreadgrid multi --feed finnhub                       # paper, default semis universe
python -m spreadgrid dashboard --db state/mu_qqq_daily_multi.db  # open http://127.0.0.1:8080/multi
```
The stream must run on an always-on machine during US hours (your PC, a VPS, or a paid Render
service). GitHub Actions refreshes the daily signals and dashboards after every close.

## Continuous live trading on Hyperliquid perps (`python -m spreadgrid perp --serve`)

Live mids from Hyperliquid's WebSocket (HIP-3 `xyz` stock perps, QQQ hedged with `xyz:XYZ100`; no API
key; REST fallback). Every price update: beta + z-score from 252 daily closes plus the live price.
ENTRY z ≥ +1.0 held 10 min (ticker passes the gate) → BUY $10k stock perp + SHORT $10k hedge.
EXIT z ≤ +0.5 held 10 min → close both. Every closed trade is logged with entry, exit and P&L, and the
dashboard at `/live` shows open pairs with live P&L. Paper only: no real orders. Evaluating the daily
rules continuously is not the backtested timing.

## The rules (defaults come from the backtest study — reports/)

**Beta score card** (scanner, per ticker vs QQQ): `beta_now`, `beta_median`, `beta_stability`
(1 − IQR/median of the rolling beta), `corr`, `up_mult` / `dn_mult` (how many × QQQ's move on big
QQQ bars), `same_dir`, `half_life`, `ief_beta`, then a walk-forward test of both modes.
**A ticker trades live only if** in-sample Sharpe ≥ 0 **and** out-of-sample Sharpe ≥ 0.3 and OOS
drawdown better than −10% of capital. The gate re-runs on live history at every start.

**Spread** = ln(target) − β·ln(QQQ) − α, fitted on the previous `lookback` bars only (out-of-sample),
z = spread vs the previous `zwin` spreads. Hedge $ = return-beta × target $.

| | Mean-reversion mode (fade) | Momentum mode (relative strength) |
|---|---|---|
| Entry | level k when \|z\| ≥ entry_z[k] (2.0, 2.5); z<0 → long target / short QQQ | \|z\| ≥ 1.0, in the direction of z |
| Filters | beta in [0.3, 5], half-life ≤ 6 bars, not blackout, not cooldown, regime not RISK_OFF | beta in [0.3, 5] |
| Exit | \|z\| ≤ 0 (back to mean) or z crosses zero | \|z\| ≤ 0.5 or z flips sign |
| Stop | \|z\| ≥ 3.0 → flatten, 4-bar cooldown | — (exit rule is the stop) |
| IEF regime | RISK_OFF (QQQ < 40-bar MA and IEF > MA, or stock/bond corr > 0) → flatten | off (it hurt) |
| Size | $10k target per level; hedge = β × that, re-sized only if β moves > 10% | same |

**Kill switches** (independent of strategy): daily loss 2–3%, max drawdown 10–20% → flatten and
halt until `RiskManager.reset()`; `touch KILL` halts instantly; fat-finger qty/notional caps (exits
are sliced, never blocked); price collar on limits; 30 orders/min; stale-data halt; earnings
`blackout_dates`; broker reconciliation mismatch → halt.

**Execution**: target leg first as a marketable limit (5 bps), hedge sized from the shares that
actually filled; unfilled after 20 s → cancel and re-price wider (+10 bps per try), market after 3
tries. Orders crossing zero are split so the exit half can never be risk-blocked. Every order has an
idempotent client id; state survives restarts via SQLite (WAL) and is reconciled with the broker.

## What the backtest found (weekly, 1999–2026, Alpha Vantage adjusted closes)

* **1:1 shares, grid each leg (the original idea) loses the account from every start date tested**
  (2001, 2003, 2009, 2015, 2020 → −67% to −105% without a kill switch). It is a leveraged long-beta
  bet; in rising markets the QQQ leg keeps adding shorts, in falling markets the MU leg keeps adding
  longs while the QQQ short gets covered.
* **MU moves ~1.4–1.6× QQQ** on big weeks (not 3–4×), same direction ~76–89% of the time. SNDK is
  the high-beta one (2.4–4×, only 90 weeks of history). Beta drifts: MU's is 2.3–2.5 now vs a 1.5
  median.
* **Mean-reversion grid on the hedged spread: no robust edge on MU** (negative in every period),
  borderline on AMD (OOS Sharpe ~0.3). **Momentum on the spread works modestly on MU** (OOS Sharpe
  0.4–0.5 since 2015). Returns are small at the default size (~1–2%/yr on $100k, very low vol, ~0
  beta to QQQ) — scale `unit_notional` to taste.
* **IEF is not reliably opposite QQQ**: weekly correlation −0.41 (2008–13), +0.23 (2022), ~0
  (2023–26). As a *regime filter* it halved AMD's drawdown (−8% vs −16%); as a *hedge leg* it was inconsistent (worse on AMD, worse on MU since 2023).
* Weekly bars only — intraday mean reversion could not be tested here. Run `scan --interval 15m`
  (yfinance gives 60 days) or `60m` (730 days) on your machine before trusting intraday parameters.

## Layout

```
spreadgrid/
  config.py      typed TOML config + validation      signals.py   rolling OOS spread, half-life, regime
  strategy.py    SpreadGrid (MR/momentum), LegGrid    risk.py      pre-trade checks, kill switches
  oms.py         legged execution, splits, retries    engine.py    one loop for backtest/paper/live
  portfolio.py   avg-cost P&L, borrow accrual         journal.py   SQLite audit + crash recovery
  scanner.py     beta score card + walk-forward gate  live.py      quote polling, bars, RTH, shutdown
  backtest.py    engine-driven backtest               metrics.py   Sharpe, DD, beta to QQQ
  feeds/         yfinance, Alpha Vantage, Finnhub, CSV
  brokers/       paper (slippage, partial fills), IBKR (ib_async)
config/          mu_qqq.toml (momentum), amd_qqq.toml (mean-reversion, borderline)
reports/         study tables behind every default
```

Not investment advice. Paper-trade first; the IBKR adapter has not been run against a live gateway
from the build environment.
