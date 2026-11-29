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

## Continuous paper trading on Hyperliquid perps (`python -m spreadgrid perp --serve`)

Live mids come from Hyperliquid's WebSocket, with a REST fallback and no API key. Coverage is every HIP-3 stock/ETF perp on the `xyz`, `para` and `io` dexes; QQQ is hedged with `xyz:XYZ100`. On every price update the engine computes beta and z from 252 daily closes plus the live price, and live funding comes from `metaAndAssetCtxs`. **Paper only: no orders reach Hyperliquid and no wallet key is used.**

### Live rules (`config/live_rules.json`, chosen walk-forward; see the evidence below)

| | Rule |
|---|---|
| Signal | Out-of-sample rolling OLS of ln(stock) on ln(QQQ) over the previous 252 closes. z = today's spread vs the previous 252 spreads. Live: the same fit, with the live price as "today" |
| Entry | z ≥ +1.0, held 10 min. Long only: BUY stock perp, SHORT QQQ perp |
| Exit | z ≤ +0.5, held 10 min (minimum hold 1 h) |
| Universe | All mapped HL equity perps (102). **Only tickers passing the gate trade**: trailing-history Sharpe of these rules ≥ 0.3 with ≥ 3 active years, recomputed at each start (`results/perp_gate.json`, refreshed daily by CI) |
| Portfolio | At most 10 open pairs. If more signal at once, the biggest \|z\| goes first |
| Size (default) | **1 share/contract of the stock long : 1 QQQ short** (`--sizing shares --unit-shares 1 --hedge-shares 1`). Options: `--sizing notional --unit 10000` ($ per leg, hedge = β × $) |
| Costs | Taker fee 4.5 bp + 3 bp slippage per side, plus hourly funding accrued on both legs |
| ML | Off. Meta-labeling did not beat rules-only out of sample (see below). Turn it on with `--ml` after `python -m spreadgrid ml-train` activates a model; a live guard falls back to rules-only when the model underperforms |

Persistence: set `DATABASE_URL` (Neon/any Postgres) and positions, the trade log, equity marks, the calibration cache and the ML guard are mirrored every 30 s and restored on start. A sleeping Render free service then wakes with its book intact. Without it the local SQLite file is used.

### Evidence: published baselines vs these rules (`research/final_rules.py`, `research/baselines_walkforward.py`)

Setup:
- 103 HL-mapped tickers vs QQQ, daily closes 2010-01 → 2026-11. HL perps have only months of history, so the research uses the underlying stocks.
- Fills at the next close; equity costs (5 bp slippage + $0.005/share, $1 minimum, 0.5%/yr borrow on the short). The CURRENT book is also re-run under HL perp costs + funding (row 2).
- $10k per leg; book capped at 10 pairs; same rolling gate for every rule set.
- Walk-forward: each year uses the rule set with the best Sharpe on all years before it (expanding window), then trades that year out of sample.

| Rule set (published parameters, source) | Sharpe | P&L | Max DD | Trades |
|---|---|---|---|---|
| **CURRENT: momentum z≥+1 / z≤+0.5, long only (kept)** | **0.69** | **+$194,587** | **−$33,678** | 386 |
| CURRENT under HL perp costs: 4.5 bp fee + 3 bp slip, funding 6.5%/yr long, 3%/yr short | 0.60 | +$165,170 | −$33,790 | 324 |
| GGR distance, 2σ open / cross close (Gatev, Goetzmann & Rouwenhorst 2006) | −0.73 | −$209,568 | −$214,455 | 224 |
| Engle-Granger cointegration, ADF < −3.37, ±2/0 (Vidyamurthy 2004; Engle & Granger 1987; MacKinnon 2010) | 0.32 | +$6,983 | −$2,339 | 14 |
| OU half-life ≤ 30 d + time stop 2×HL (Chan 2013; arbitragelab) | −0.03 | −$434 | −$3,059 | 13 |
| Avellaneda-Lee s-score, open \|s\|>1.25, close long s>−0.5 / short s<+0.75 (A&L 2010) | 0.06 | +$7,816 | −$27,316 | 2,289 |
| Kalman hedge ratio, ±1σ of forecast error (Chan 2013 ch. 3) | −0.37 | −$27,340 | −$31,421 | 480 |
| Hurst < 0.5 filter + ±2/0 (arbitragelab / Quantopian lectures) | 0.13 | +$24,111 | −$70,316 | 269 |
| Momentum refined, 576-set grid, **in-sample best** (optimistic) | 0.88 | +$157,000 | −$13,900 | 199 |
| Momentum refined, **walk-forward out of sample** | 0.64 | +$173,562 | −$40,616 | 309 |

Each family was also tuned. The uncapped book has 334 rule sets; walk-forward Sharpe vs in-sample best:

| Family | IS best | WF OOS |
|---|---|---|
| CURRENT | 0.79 | 0.73 |
| A&L | 0.43 | 0.21 |
| COINT | 0.71 | −0.32 |
| OU | 0.31 | −0.13 |
| KALMAN | 0.16 | −0.02 |
| GGR | −0.14 | −0.28 |
| HURST | 0.12 | −0.24 |

Decisions:
1. Every mean-reversion baseline is flat or negative OOS on single stocks vs QQQ, so this is not a mean-reverting pair universe. The CURRENT relative-strength rule is the only family whose OOS Sharpe holds up.
2. The refined grid wins in sample (0.88), but its deflated-Sharpe probability is only 0.21 and its walk-forward OOS (0.64) is *below* CURRENT (0.69). So the CURRENT thresholds stay.
3. Walk-forward always picked long-only and never the IEF regime filter. Both are now fixed in the rules.
4. Since 2015 the capped CURRENT book makes +$179k, Sharpe 0.79, DD −$33.7k (−14%), with 2 losing years of 12.

**Caveats:**
- The universe is today's HL listings, so it carries survivorship and popularity bias.
- CURRENT itself was picked on 2015–26 data by the earlier study.
- Treat a Sharpe of ~0.5 as a realistic expectation.

### Live-engine replay (`python -m spreadgrid perp-replay`)

This replays the *live* engine code over daily closes from 2025-01-02 to 2026-11-27:
- Ticks at 15:59 and 16:02 New York, so fills land at the next close.
- Gate fixed as of 2024-12-31, which allows 8 tickers.
- Constant funding.

| Sizing | Closed trades | Realized P&L | Win rate |
|---|---|---|---|
| $10k per leg | 19 | +$41,021 | 26% |
| 1 share : 1 share | 19 | +$190 | 37% |

Returns are concentrated: one MU trade (Jun 2025 → Apr 2026) made +$31k at $10k per leg. Open the journal with `python -m spreadgrid dashboard --db state/perp_replay.db`.

### Dashboard (`/desk`, served by the engine: `perp --serve`, or `dashboard --db …`)

The page is a light, report-style desk with no external JS and responsive layout. It polls `/api/desk` every 2 s and gzips the JSON.

**Live desk tab:**
- Headline verdict and KPI tiles: equity, realized and unrealized P&L, day P&L vs limit, drawdown vs limit, gross exposure, net β-$ to QQQ, feed.
- Equity curve and drawdown.
- Risk panel: limit bars, net β-adjusted and dollar exposure, engine and halt status, kill switch, resume.
- Open positions: entry, current, z, funding, unrealized.
- Universe monitor across all 101 tickers: sortable and filterable, live z with entry/exit marks, β, gate PASS/watch with trailing Sharpe and years in the market, funding per year, pending timers.
- Trade blotter.
- ML panel: registry version, purged AUC, live guard precision, fallback status.
- Engine rules.

**Research tab:**
- Verdict and KPIs.
- Strategy comparison with citations.
- Equity curves with a toggle legend.
- Walk-forward: in-sample vs OOS per family, plus picks by year.
- Rolling MU/QQQ beta and the IEF–QQQ correlation factor chart.
- ML comparison, 1:1 vs $10k sizing, and cost assumptions.
- All variants, and "Run it" commands.

`/live` (the old page) still works.

### 1 share : 1 share sizing (MU long 1 : QQQ short 1), 2010–2026 (`research/mu_one_to_one.py`)

| MU, CURRENT rules | Sharpe | P&L | Max DD | Trades |
|---|---|---|---|---|
| 1:1 shares, perp costs + funding | 0.13 | +$94 | −$119 | 26 |
| 1:1 shares, IBKR costs ($1 min ticket) | −0.03 | −$19 | −$219 | 26 |
| $10k/leg, β-hedged | 0.77 | +$50,920 | — | — |
| Static 1:1 hold, no trading | −0.12 | −$275 | −$514 | — |

Why 1:1 shares underperforms:
- Before 2024 one MU share was worth a fraction of a QQQ share (about $6 vs $57 in 2012, $62 vs $363 in 2023), so 1:1 shares was mostly a net QQQ short.
- A $1 ticket is large next to a ~$20 trade P&L.
- Today MU ≈ QQQ ≈ $650, so 1:1 shares is close to dollar-neutral again. The last two years made +$165 per 1:1 unit, roughly 6.5% of the $10k book.

Scale with `--unit-shares N --hedge-shares N`. Use `--sizing notional` to match the backtested dollar-neutral book.

### ML meta-labeling (`spreadgrid/ml.py`, `research/ml_meta.py`)

Method:
- Labels: triple-barrier (±1.5·σ·√40, 40 bars) on every rule entry. 3,519 events; base hit rate 0.48.
- Features: z, z velocity (5/20), β and its stability, half-life, Hurst, ADF, spread vol, corr, QQQ 200-d trend and 20-d return, IEF, stock vol, relative return, funding.
- Validation: purged walk-forward with a 20-day embargo.

| Book (capped, 2010–26) | Sharpe | P&L | Max DD | Trades | OOS AUC | Precision |
|---|---|---|---|---|---|---|
| **Rules only** | **0.69** | **+$194,587** | −$33,678 | 367 | — | 0.48 base |
| + LightGBM filter | 0.69 | +$188,650 | — | fewer | 0.50 | — |
| + random forest | 0.66 | — | — | — | 0.50 | — |
| + SGD (online) | 0.65 | — | — | — | 0.50 | — |
| + logistic | 0.64 | — | — | — | 0.51 | 0.49 |

No model separates winners from losers (AUC ≈ 0.5), so ML stays off.

What exists for later:
- `ml-train` retrains on history plus live paper trades (features stored at entry).
- It versions artifacts in `models/registry.json` and activates a new version only if its purged AUC is ≥ 0.53 and ≥ the active version's.
- `LiveGuard` turns the model off when approved trades do worse than vetoed ones (shadow-tracked).

### Commands

```bash
python -m spreadgrid universe                 # rebuild config/perp_universe.json from live HL markets
python research/fetch_universe.py && python research/perp_gate.py   # refresh closes + gate
python -m spreadgrid perp --serve             # paper engine + dashboard (/live)
python -m spreadgrid perp --sizing notional --unit 10000            # $ sizing instead of 1:1 shares
python research/final_rules.py               # re-run the walk-forward rule study (~70 s, numba)
python -m spreadgrid ml-train --db state/perp_live.db              # retrain + maybe activate a model
```

References:
- Gatev, Goetzmann & Rouwenhorst (2006), *Pairs Trading*, RFS 19(3).
- Vidyamurthy (2004), *Pairs Trading: Quantitative Methods and Analysis*.
- Engle & Granger (1987), Econometrica.
- MacKinnon (2010), critical values for cointegration tests.
- Avellaneda & Lee (2010), *Statistical arbitrage in the US equities market*, Quantitative Finance 10(7).
- Chan (2013), *Algorithmic Trading*, ch. 2–3.
- Bailey & López de Prado (2014), *The Deflated Sharpe Ratio*.
- López de Prado (2018), *Advances in Financial Machine Learning*, ch. 3 and 7.
- Hudson & Thames `arbitragelab` docs.
- Quantopian/QuantConnect pairs-trading lectures.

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
  vector.py      numba vectorized signals + backtester (OLS/Kalman/distance/OU, costs, funding)
  perp_live.py   live perp paper engine               perp_run.py  HL stream + gate + calibration
  perp_gate.py   rolling trailing-Sharpe gate         universe.py  discover/validate HL equity perps
  persist.py     Postgres mirror (DATABASE_URL)       ml.py / ml_train.py  meta-labeling + retraining
  feeds/         yfinance, Alpha Vantage, Finnhub, CSV
  brokers/       paper (slippage, partial fills), IBKR (ib_async)
config/          mu_qqq.toml (momentum), amd_qqq.toml (mean-reversion, borderline)
reports/         study tables behind every default
```

Not investment advice. Paper-trade first; the IBKR adapter has not been run against a live gateway
from the build environment.
