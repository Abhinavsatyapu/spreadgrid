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
SG_ADMIN_PASSWORD=... SG_GUEST_PASSWORD=... python -m spreadgrid serve --config config/mu_qqq.toml  # engine + dashboard, one process
```

One tab per book. Shows: equity / total and day P&L / gross-net / drawdown vs limit, the live spread
z-score with entry/exit/stop bands and shaded open grid levels, positions by leg with unrealised P&L,
strategy state, hedge beta and half-life, risk-limit meters, QQQ/IEF regime with RISK_OFF shading,
order/fill/decision blotter, scanner beta score cards per interval, and the intraday walk-forward
study. **Kill switch** and **Resume** buttons write to the engine (kill file / reset request); the
dashboard never sends orders. Password-protected via HTTP Basic: username `admin` (`SG_ADMIN_PASSWORD`, full access) or
`guest` (`SG_GUEST_PASSWORD`, read-only; mutating requests return 403). Without `SG_ADMIN_PASSWORD`
it only listens on 127.0.0.1. `render.yaml` deploys engine + dashboard to Render.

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

## Tick-bar engine: 100T / 1000T bars, 1 share : 1 share, low latency (`python -m spreadgrid tick`)

**Verdict first: none of the 24 variants tested shows a statistically significant edge after costs.** Every
95% Sharpe interval spans zero, and every deflated Sharpe ratio (DSR) is about 0. Do **not** trade real money
on this yet. The engine is paper only and contains no keys and no signer.

![tick desk](docs/dashboard/tick_live_top.png)
![edge research](docs/dashboard/tick_research_top.png)

### How it works
* **Clock.** One bar = N trades of the QQQ perp (`xyz:XYZ100`), the most active market in the universe.
  100T is about 2 minutes and 1000T about 15–20 minutes in US hours. Every stock is sampled at its last
  trade when the clock bar closes, so all series share one clock (needed for betas).
* **Strategy.** beta_capture on those bars (`spreadgrid/tick_live.py::TickBook`):
  * the QQQ EMA trend sets the regime;
  * **risk-on:** long the highest-upside-beta name, short QQQ;
  * **risk-off:** short the highest-downside-beta name, long QQQ;
  * always **1 share stock : 1 share QQQ** (stock-equivalent; perp size = shares × calibration factor,
    e.g. 1 QQQ share = 0.0243 XYZ100);
  * $500k is a capital label only;
  * exit when the regime flips (optional stop, trail, residual-z break).
  * The tick book reproduces the vectorised simulator **trade for trade** (tests).
* **Hot path** (asyncio, one event loop):
  * websocket `trades` → orjson → last-price array (O(1) per trade);
  * every N clock trades: incremental betas, up/down betas, correlation and residual z in O(m) running sums
    (`tickbars.IncrementalBetas`, equal to the pandas versions to 1e-9), EMA regime in O(1)
    (`tickbars.BarTrend`), exits/entries;
  * `asyncio.Queue` → pre-built **unsigned** Hyperliquid order actions (asset id, size decimals, IOC limit)
    → paper fill.
  * The SQLite journal is written by a background thread in 1-second batches; nothing on the hot path
    touches disk.
* **Clocks.** Both books (100T and 1000T) run from one feed; the dashboard selector picks which one routes
  orders (`/tick`, POST `/api/clock`).

### Latency
| Path (this host) | p50 / p99 |
|---|---|
| Replay benchmark: trade received → signal (45 signals, 96 names) | 0.14 / 0.32 ms |
| Replay benchmark: trade received → paper order sent | 0.18 / 0.47 ms |
| Replay benchmark: bar compute (all names, every bar) | 0.11 / 0.21 ms |
| Live run: message handled (parse + update), median | ~0.05 ms |
| Network RTT to `api.hyperliquid.xyz`: websocket ping | 181 / 319 ms |
| Network RTT: REST `POST /info` (keep-alive) | 159 / 293 ms |

The code path is about 0.2 ms; the network is about 150 ms. That is roughly 1000× larger, so co-locating near
Hyperliquid's API (AWS Tokyo) is the only latency work that matters. Reproduce with
`python research/latency_bench.py` and `python -m spreadgrid tick-rtt`.

### Data: how much tick history exists (honestly)
* **No historical trade tape.** Hyperliquid has no public historical trade-tape API: `recentTrades` returns
  the last 10 trades, and the S3 node archive is requester-pays and needs AWS credentials.
* **Candle proxy.** Tick bars are rebuilt from candle trade counts (`n`). A bar closes on the candle where
  cumulative XYZ100 trades cross the next multiple of N (`research/fetch_tick_proxy.py`,
  `tickbars.bars_from_candles`).
  * **100T:** 1-minute candles, 2015 bars, 2026-11-26 → 2026-11-30 (3.5 days).
    The out-of-sample window is a **weekend**, so 100T results are uninformative.
  * **1000T:** 5-minute candles, 1490 bars over 17 days.
  * **1000T_long:** 15-minute candles, 2803 bars over 52 days (2026-10-09 → 2026-11-30).
    This is the main sample. The 17-day set is its tail, so the two are not independent.
* **Exact tape.** `research/record_trades.py` records the live tape from this host
  (`data/ticks/tape_*.csv.gz`). It holds hours, not enough for a backtest yet.

### Edge research (`research/edge_search.py` → `results/edge_search.json`)
* **Method.** Walk-forward, out of sample only. Each fold picks the combo with the best in-sample Sharpe and
  trades the next unseen window with a fresh book. Folds: 14-day train and 7-day steps on 1000T_long.
* **Costs.** Taker 4.5 bp plus 3 bp slippage per side per leg (15 bp of gross per round trip), and funding
  (longs pay 6.5%/yr, shorts receive 3%/yr).
* **Statistics.** Sharpe from hourly P&L ×√8760, block-bootstrap CI, trade t-stat, PSR and the DSR with the
  24 variants as trials.

**1000T_long (52 days, OOS 2026-10-23 → 2026-11-30):**

| # | Variant | OOS Sharpe | 95% CI | P&L (1:1 sh) | Max DD | Trades | Win | bp/trade | t | DSR | Risk-on side | Risk-off side |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | bc: both, risk-off needs 3x confirmation | 2.41 | [-7.4, 6.0] | $573 | −$407 | 126 | 39% | 31.0 | 0.79 | 0.00 | −$162 | $735 |
| 2 | bc: both + bond, high-vol regime only | 1.92 | [-8.2, 5.7] | $448 | −$528 | 101 | 30% | 29.1 | 0.60 | 0.00 | −$181 | $630 |
| 3 | bc: both sides, no bond filter **(default)** | 1.87 | [-6.0, 6.2] | $482 | −$569 | 142 | 41% | 26.0 | 0.73 | 0.00 | −$259 | $741 |
| 4 | bc: risk-off only + bond filter | 1.57 | [-10.8, 5.2] | $346 | −$356 | 78 | 37% | 30.1 | 0.49 | 0.00 | $0 | $346 |
| 5 | bc: both sides + bond filter (previous default) | 1.32 | [-10.6, 5.1] | $297 | −$420 | 80 | 29% | 23.9 | 0.39 | 0.00 | −$65 | $362 |
| 6 | bc: risk-on only + bond filter | -0.52 | [-10.1, 6.1] | −$21 | −$169 | 36 | 25% | -5.2 | -0.19 | 0.00 | −$21 | $0 |
| 7 | bc: risk-off only, no bond filter | -0.84 | [-7.4, 5.5] | −$83 | −$422 | 105 | 40% | -7.7 | -0.61 | 0.00 | $0 | −$83 |
| 8 | bc: risk-on only, no bond filter | -1.58 | [-8.4, 4.5] | −$148 | −$316 | 59 | 44% | -11.9 | -0.51 | 0.00 | −$148 | $0 |
| 9 | bc: both + bond, low-vol regime only | -2.32 | [-5.3, 4.6] | −$48 | −$78 | 25 | 28% | -13.5 | -1.51 | 0.00 | −$3 | −$45 |
| 10 | bc: both + bond, US hours only | -4.35 | [-7.8, -0.1] | −$112 | −$140 | 28 | 32% | -30.4 | -1.97 | 0.00 | −$59 | −$52 |
| 11 | resmr: fade overshoot, liquid + fresh prints | -4.99 | [-12.2, 1.2] | −$289 | −$342 | 339 | 38% | -9.9 | -2.45 | 0.00 | −$150 | −$140 |
| 12 | resmr: fade overshoot, liquid top-30 | -5.02 | [-12.3, 1.2] | −$291 | −$344 | 340 | 38% | -9.9 | -2.47 | 0.00 | −$152 | −$140 |
| 13 | resmr: fade residual overshoot (rolling beta) | -6.56 | [-11.8, -0.1] | −$336 | −$370 | 543 | 43% | -8.5 | -2.92 | 0.00 | −$243 | −$93 |
| 14 | resmr: liquid + fresh, US hours | -7.16 | [-12.1, -2.2] | −$278 | −$295 | 164 | 41% | -16.6 | -2.86 | 0.00 | −$60 | −$219 |
| 15 | resmr: liquid + fresh, earnings blackout | -7.30 | [-14.2, -0.6] | −$361 | −$386 | 314 | 37% | -12.3 | -3.41 | 0.00 | −$137 | −$224 |
| 16 | resmr: liquid + fresh, 1-bar execution delay | -8.26 | [-15.1, -2.0] | −$387 | −$421 | 323 | 38% | -12.5 | -3.34 | 0.00 | −$146 | −$241 |
| 17 | resmom: residual momentum | -8.38 | [-16.1, -1.5] | −$507 | −$628 | 278 | 35% | -18.2 | -3.11 | 0.00 | −$366 | −$141 |
| 18 | resmr: liquid + fresh, high-vol only | -8.58 | [-15.3, -0.9] | −$340 | −$390 | 225 | 40% | -15.0 | -3.32 | 0.00 | −$158 | −$182 |
| 19 | resmr: fade overshoot (Kalman beta) | -9.90 | [-15.6, -3.4] | −$555 | −$592 | 587 | 40% | -11.8 | -4.78 | 0.00 | −$388 | −$167 |
| 20 | leadlag: laggard catch-up, both sides | -10.52 | [-16.4, -4.4] | −$436 | −$463 | 455 | 36% | -11.4 | -5.99 | 0.00 | −$140 | −$296 |
| 21 | leadlag: catch-up, liquid + fresh, US hours | -10.86 | [-17.2, -4.8] | −$293 | −$309 | 196 | 30% | -17.4 | -5.69 | 0.00 | −$132 | −$160 |
| 22 | leadlag: catch-up, risk-on side only | -13.66 | [-17.6, -9.7] | −$290 | −$296 | 194 | 26% | -15.6 | -6.07 | 0.00 | −$290 | $0 |
| 23 | leadlag: catch-up, liquid + fresh | -15.45 | [-20.8, -10.1] | −$523 | −$530 | 321 | 25% | -18.2 | -8.12 | 0.00 | −$268 | −$256 |
| 24 | leadlag: catch-up, liquid + fresh, 1-bar delay | -20.42 | [-25.1, -15.8] | −$677 | −$682 | 377 | 20% | -20.3 | -10.61 | 0.00 | −$346 | −$331 |
| – | *diag: resmr liquid + fresh, ZERO costs* | 1.29 | [-3.8, 6.8] | $74 | −$167 | 786 | 54% | 0.2 | 0.10 | – | −$11 | $85 |
| – | *diag: leadlag liquid + fresh, ZERO costs* | 1.12 | [-4.3, 7.7] | $26 | −$87 | 468 | 56% | 1.1 | 0.79 | – | −$16 | $42 |
| – | *diag: leadlag liquid + fresh, maker-ish 2bp/side* | -5.21 | [-11.6, 0.9] | −$133 | −$164 | 309 | 43% | -5.6 | -3.19 | – | −$73 | −$60 |

**1000T (17 days):**

| # | Variant | OOS Sharpe | 95% CI | P&L (1:1 sh) | Max DD | Trades | Win | bp/trade | t | DSR | Risk-on side | Risk-off side |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | bc: risk-off only, no bond filter | 6.32 | [-4.2, 13.8] | $780 | −$91 | 49 | 39% | 117.4 | 1.21 | 0.00 | $0 | $780 |
| 2 | bc: risk-off only + bond filter | 5.61 | [-6.9, 10.4] | $687 | −$54 | 19 | 47% | 258.6 | 1.04 | 0.00 | $0 | $687 |
| 3 | bc: both sides, no bond filter **(default)** | 2.02 | [-21.1, 9.0] | $254 | −$357 | 107 | 30% | 16.0 | 0.35 | 0.00 | −$324 | $578 |
| 4 | bc: both + bond, low-vol regime only | 0.33 | [-15.6, 7.7] | $2 | −$52 | 18 | 22% | 3.9 | 0.34 | 0.00 | −$33 | $35 |
| 5 | bc: both + bond, high-vol regime only | -0.36 | [-6.0, 10.2] | −$7 | −$109 | 63 | 44% | -0.4 | -0.04 | 0.00 | −$87 | $80 |
| 6 | resmr: fade overshoot (Kalman beta) | -0.71 | [-13.5, 8.8] | −$14 | −$148 | 122 | 39% | -6.2 | -0.82 | 0.00 | −$79 | $65 |
| 7 | bc: both, risk-off needs 3x confirmation | -2.90 | [-13.4, 6.1] | −$46 | −$107 | 36 | 42% | -5.2 | -0.46 | 0.00 | −$77 | $30 |
| 8 | bc: both + bond, US hours only | -3.98 | [-12.1, 3.6] | −$74 | −$122 | 15 | 27% | -36.7 | -1.47 | 0.00 | −$82 | $7 |
| – | *diag: resmr liquid + fresh, ZERO costs* | 4.60 | [-2.9, 12.1] | $46 | −$47 | 453 | 52% | 1.1 | 0.61 | – | $29 | $17 |
| – | *diag: leadlag liquid + fresh, ZERO costs* | 6.31 | [-4.7, 18.3] | $59 | −$43 | 393 | 56% | 2.1 | 1.16 | – | $78 | −$19 |
| – | *diag: leadlag liquid + fresh, maker-ish 2bp/side* | -5.11 | [-11.3, 6.4] | −$42 | −$68 | 143 | 49% | -2.7 | -0.63 | – | −$4 | −$39 |

**What was kept and why**
* **Default: `bc: both sides, no bond filter` on 1000T.** It is the only beta_capture variant with positive OOS P&L on both
  1000T samples. The bond filter lowered OOS Sharpe in both comparisons, so it is now **off by default**
  (`--bond-filter on` restores it).
* **Risk-off side: kept.** It made all the money in every beta_capture variant, and the risk-on side lost in
  every sample. But QQQ fell about 6% across the 52-day test (about −14% at the Nov 25 low). Profits from
  shorting high-beta names in a falling market are **market direction, not demonstrated skill.**
  `--risk-on-only` remains available.
* **One day carries the default.** Its whole profit comes from **Nov 20, 2026**: +$749 that day on 52 days
  and +$658 on 17 days. Without that day it loses $267 and $400. That is one market move, not a repeatable
  edge.
* **Dropped:**
  * residual mean reversion ("fade overshoots": rolling or Kalman beta, liquidity, fresh prints, US hours,
    earnings blackout, vol filter, execution delay);
  * QQQ→stock lead-lag catch-up;
  * residual momentum;
  * US-hours-only and low-vol filters;
  * 3× risk-off confirmation (best on 52 days but negative on 17 days).
* **The lead-lag effect is real but too small.** QQQ's bar return correlates about +0.09 with the next
  100T-bar residual of the median stock, and residuals mean-revert at about −0.07. Before costs that is worth
  only +1 to +2 bp per trade (the zero-cost diagnostics). The taker round trip costs 15 bp, and even a
  maker-level 2 bp per side loses.
* **Not testable historically:**
  * order-flow imbalance needs the signed tape (only hours recorded; the engine logs it live);
  * funding tilt (funding is charged, not traded).

### Recommended rules (paper)
`config/tick_rules.json`:
* 1000T clock, fast/slow EMA 8/89 bars,
  noise floor 0.002, confirm 2, beta window
  48 bars, top 3 names, bond filter off,
  both sides.
* **Enter** on a 1000T bar close when the regime is on. Pick names with correlation ≥ 0.4, beta 0.3–5 and
  dollar beta ≥ 1.25 (so the 1:1 pair really is net long the market on the risk-on side).
* **Exit** when the regime flips.

### Before any real money (not implemented on purpose)
1. **Evidence.** A positive result on the exact live tape across several months, with a DSR above 0.95,
   including at least one rising-market stretch for the risk-off side. Today the evidence does not reach
   this bar.
2. **Wallet.** A dedicated API wallet (agent key) with withdrawal disabled, held in an HSM or secrets
   manager, plus a signer for Hyperliquid L1 actions. `sign_and_send` raises today.
3. **Execution.** Exchange-side reduce-only and IOC handling, a fill/partial-fill reconciler, and a
   position sync against `clearinghouseState` for the xyz dex (several names are isolated-margin only).
4. **Risk.** Per-name and gross caps, a max daily loss, a kill switch wired to cancel-all, and an alert on
   websocket gaps.
5. **Infrastructure.** Co-located host near the API (cuts ~150 ms to a few ms), redundant websocket feeds,
   and clock sync (NTP/PTP).
6. **Sizing.** 1 share per leg is about $1.3k gross per pair (0.26% of $500k). Any scale-up should be
   decided after the evidence step, not before.

### Commands
```bash
python research/fetch_tick_proxy.py       # candle trade-count proxy (1m/5m/15m) + calibration factors
python research/record_trades.py 8        # record the exact live tape for 8 hours
python research/fetch_earnings.py         # earnings dates for the blackout filter
python research/edge_search.py            # all variants, walk-forward OOS -> results/edge_search.json + config/tick_rules.json
python research/latency_bench.py          # in-process latency + RTT -> results/latency.json
python -m spreadgrid tick                 # live paper engine (both clocks; default 1000T routes orders)
python -m spreadgrid tick --clock 100T --bond-filter on --risk-on-only
python -m spreadgrid dashboard --db state/tick_paper.db --port 8080   # -> /tick
```

## Continuous paper trading on Hyperliquid perps (`python -m spreadgrid perp --serve`)

Live mids come from Hyperliquid's WebSocket, with a REST fallback and no API key. Coverage is every HIP-3 stock/ETF perp on the `xyz`, `para` and `io` dexes; QQQ is hedged with `xyz:XYZ100`. The default mode is `beta_capture` (below). The z-score modes compute beta and z from 252 daily closes plus the live price on every update. Live funding comes from `metaAndAssetCtxs`. **Paper only: no orders reach Hyperliquid and no wallet key is used.**

### DEFAULT live mode: `beta_capture` (risk-on / risk-off beta trade)

The user's core strategy. **Risk-on** = QQQ trending UP and bonds (TLT) trending DOWN → immediately BUY the highest-upside-beta perps (MU, LITE, STX, …) and SHORT QQQ, 1 share : 1 share. A stock with beta 3–5 moves 3–5× QQQ, so the stock leg out-earns the QQQ short. **Risk-off** = QQQ trending DOWN and bonds UP → the mirror trade: SHORT the names with the highest *downside* beta and BUY QQQ, 1 : 1. Exit the moment the regime stops matching the pair's side.

| | Rule (`config/beta_capture_rules.json`, latest walk-forward pick; code: `spreadgrid/beta_capture.py`, `spreadgrid/beta_live.py`) |
|---|---|
| Prices | Hyperliquid mids for every equity perp, QQQ = `xyz:XYZ100`, **bond proxy = `xyz:TLT`** (a live Hyperliquid TLT perp exists; `para:10Y`/`km:USBOND` were also found). History/warm-up: yfinance bars in `data/intraday/` (or Hyperliquid candles if stale) |
| Regime | EMA 6 / 96 on **5-minute bars** of QQQ and TLT, with the live price as the provisional newest bar. Noise floor: \|EMA gap\| > 0.20 %; hysteresis: the call only goes flat when the gap is back under 0.10 %; **confirmation 10 min** (a new call must hold 2 bars before it's published; it replaces the old 10-min z confirmation, and the walk-forward picked it) |
| Selection | Re-ranked at every bar close: rolling beta, **upside beta** (QQQ-up bars), **downside beta** (QQQ-down bars) and correlation of 5-min returns vs QQQ over 780 bars (~10 sessions). Longs = highest upside beta with corr ≥ 0.4, beta 0.3–5 and upside ≥ downside; shorts = highest downside beta. For 1:1 shares, a name also needs **$-beta = beta × P_stock / P_QQQ ≥ 1.25**. Without that filter, a $20 stock vs a $650 QQQ share is net *short* the market in "risk-on" |
| Entry | Top-3 names: risk-on BUY stock + SHORT QQQ; risk-off SHORT stock + BUY QQQ (`--no-reverse` turns the risk-off side off; `--no-bond-filter` uses the QQQ trend alone) |
| Exit | Regime flip or flat. Optional per-trade stop, trailing stop and residual-z breakdown (they're in the grid, but the walk-forward didn't pick them). Risk limits: −2 % day pause, −10 % drawdown halt, kill switch |
| Size | **1 share stock : 1 share QQQ** (default). Options: `--sizing shares_scaled --unit 10000` (equal share counts, QQQ leg ≈ $10k), `notional` ($ per leg), `beta` (QQQ leg = β × $) |
| Exposure | Every position and trade reports its **net QQQ-equivalent $** = β × stock $ + QQQ $. At $10k per leg the average risk-on pair was **+$19.6k QQQ-equivalent long**, and the average risk-off pair **−$20.9k** |
| Costs | 4.5 bp taker + 3 bp slippage per side, hourly funding on both legs (backtest: longs pay 6.5 %/yr, shorts receive 3 %/yr; live: Hyperliquid's own rates) |

**Caveat: this is not market-neutral.** Long high-beta / short QQQ 1:1 is net LONG the market in risk-on, and the reverse side is net SHORT in risk-off. The P&L is mostly a leveraged bet that the short-term QQQ trend persists. It's a directional trend trade with a partial hedge, not stat-arb.

#### Evidence (`research/beta_capture_wf.py` → `results/beta_capture.json`; data via `research/fetch_intraday_panel.py`)

Every combination of EMA fast/slow, noise floor, confirmation, top-K, stop, z-break and beta window (2,160–2,880 per dataset) is simulated causally. An expanding walk-forward then trades, in each fold, the combination that was best on all earlier data, and stitches those test windows together. "IS-best" is the single best combination on the whole sample. It has look-ahead, and its gap to OOS shows the overfitting. Baselines use the same window and costs with fixed rules. "Short-side P&L" is the risk-off (short-stock / long-QQQ) trades. "Funding on short-stock legs" is what those legs received.

**60-minute bars, 2024-01 → 2026-11 (OOS from 2024-07, 10 quarterly folds) — $10k per leg (≤ 5 pairs ≈ $100k gross)**

| Strategy | Sharpe | P&L on $100k | Max DD | Trades | Win | Short-side P&L | Funding on short-stock legs | IS-best Sharpe |
|---|---|---|---|---|---|---|---|---|
| **beta_capture (bond filter + risk-off reverse) DEFAULT** | -0.20 | -7,508 | -24,301 | 367 | 41% | -7,184 | +365 | 1.00 |
| beta_capture, no bond filter (+ reverse) | -0.31 | -17,778 | -43,551 | 647 | 39% | -28,160 | +962 | 1.17 |
| beta_capture, bond filter, long side only | -0.24 | -6,079 | -15,931 | 146 | 45% | +0 | +0 | 1.07 |
| beta_capture, no bond filter, long side only | 0.88 | +41,174 | -36,039 | 499 | 41% | +0 | +0 | 1.49 |
| always-hold MU long / QQQ short 1:1 *(baseline)* | 1.22 | +17,275 | -4,968 | 1 | — | — | — | — |
| always-hold top-5 upside-beta / QQQ short 1:1 *(baseline)* | -0.13 | -2,635 | -14,473 | 5 | — | — | — | — |
| two-sided z-score (+-1 in, +-0.5 out) universe cap 5 *(baseline)* | 0.20 | +7,737 | -14,985 | 550 | 39% | — | — | — |
| one-sided momentum (previous) universe cap 5 *(baseline)* | -0.22 | -8,754 | -27,062 | 562 | 35% | — | — | — |

**60-minute bars, 2024-01 → 2026-11 (OOS from 2024-07, 10 quarterly folds) — 1:1 share count, QQQ leg ≈ $10k**

| Strategy | Sharpe | P&L on $100k | Max DD | Trades | Win | Short-side P&L | Funding on short-stock legs | IS-best Sharpe |
|---|---|---|---|---|---|---|---|---|
| **beta_capture (bond filter + risk-off reverse) DEFAULT** | -0.73 | -11,669 | -15,672 | 119 | 38% | -5,355 | +260 | 0.02 |
| beta_capture, no bond filter (+ reverse) | -1.30 | -38,402 | -44,013 | 308 | 34% | -26,992 | +707 | -0.23 |
| beta_capture, bond filter, long side only | -0.10 | -1,184 | -6,194 | 81 | 41% | +0 | +0 | 0.45 |
| beta_capture, no bond filter, long side only | -0.79 | -16,376 | -19,396 | 192 | 36% | +0 | +0 | 0.48 |
| always-hold MU long / QQQ short 1:1 *(baseline)* | 0.34 | +6,848 | -11,338 | 1 | 100% | +0 | +0 | — |
| always-hold top-5 upside-beta / QQQ short 1:1 *(baseline)* | -0.20 | -10,915 | -27,797 | 5 | 20% | +0 | +0 | — |
| two-sided z-score (+-1 in, +-0.5 out) universe cap 5 *(baseline)* | -1.13 | -23,242 | -24,721 | 550 | 37% | — | — | — |
| one-sided momentum (previous) universe cap 5 *(baseline)* | -0.53 | -13,284 | -26,804 | 562 | 36% | — | — | — |

**5-minute bars, 2026-09 → 2026-11 (OOS 7 weekly folds — short sample) — $10k per leg (≤ 5 pairs ≈ $100k gross)**

| Strategy | Sharpe | P&L on $100k | Max DD | Trades | Win | Short-side P&L | Funding on short-stock legs | IS-best Sharpe |
|---|---|---|---|---|---|---|---|---|
| **beta_capture (bond filter + risk-off reverse) DEFAULT** | -2.64 | -12,766 | -13,699 | 176 | 38% | -7,422 | +63 | 1.32 |
| beta_capture, no bond filter (+ reverse) | 0.37 | +2,167 | -14,887 | 212 | 42% | +8,256 | +84 | 1.32 |
| beta_capture, bond filter, long side only | -0.90 | -1,072 | -2,650 | 78 | 38% | +0 | +0 | 2.05 |
| beta_capture, no bond filter, long side only | -0.06 | -89 | -3,208 | 49 | 41% | +0 | +0 | 1.63 |
| always-hold MU long / QQQ short 1:1 *(baseline)* | -2.65 | -2,823 | -3,091 | 1 | — | — | — | — |
| always-hold top-5 upside-beta / QQQ short 1:1 *(baseline)* | -3.72 | -17,149 | -20,418 | 5 | — | — | — | — |
| two-sided z-score (+-1 in, +-0.5 out) universe cap 5 *(baseline)* | 1.80 | +4,214 | -3,676 | 125 | 38% | — | — | — |
| one-sided momentum (previous) universe cap 5 *(baseline)* | -2.83 | -7,927 | -12,964 | 126 | 34% | — | — | — |

**5-minute bars, 2026-09 → 2026-11 (OOS 7 weekly folds — short sample) — 1:1 share count, QQQ leg ≈ $10k**

| Strategy | Sharpe | P&L on $100k | Max DD | Trades | Win | Short-side P&L | Funding on short-stock legs | IS-best Sharpe |
|---|---|---|---|---|---|---|---|---|
| **beta_capture (bond filter + risk-off reverse) DEFAULT** | -1.99 | -2,742 | -3,428 | 84 | 33% | -434 | +22 | 1.20 |
| beta_capture, no bond filter (+ reverse) | 2.03 | +7,596 | -5,822 | 221 | 40% | +9,133 | +81 | 1.77 |
| beta_capture, bond filter, long side only | -0.26 | -178 | -1,820 | 67 | 37% | +0 | +0 | 1.06 |
| beta_capture, no bond filter, long side only | 0.55 | +564 | -1,969 | 55 | 38% | +0 | +0 | 0.29 |
| always-hold MU long / QQQ short 1:1 *(baseline)* | -2.81 | -4,021 | -4,343 | 1 | 0% | +0 | +0 | — |
| always-hold top-5 upside-beta / QQQ short 1:1 *(baseline)* | -4.29 | -16,343 | -16,559 | 5 | 0% | +0 | +0 | — |
| two-sided z-score (+-1 in, +-0.5 out) universe cap 5 *(baseline)* | 0.72 | +866 | -2,571 | 125 | 36% | — | — | — |
| one-sided momentum (previous) universe cap 5 *(baseline)* | 0.47 | +847 | -3,844 | 126 | 40% | — | — | — |

**daily closes 2010 → 2026 (OOS 2013 → 2026, 14 yearly folds) — $10k per leg (≤ 5 pairs ≈ $100k gross)**

| Strategy | Sharpe | P&L on $100k | Max DD | Trades | Win | Short-side P&L | Funding on short-stock legs | IS-best Sharpe |
|---|---|---|---|---|---|---|---|---|
| **beta_capture (bond filter + risk-off reverse) DEFAULT** | 0.26 | +39,687 | -23,434 | 138 | 44% | -17,675 | +616 | 0.66 |
| beta_capture, no bond filter (+ reverse) | 0.20 | +59,400 | -60,275 | 171 | 43% | -11,921 | +2,659 | 0.54 |
| beta_capture, bond filter, long side only | 0.48 | +80,260 | -23,434 | 123 | 47% | +0 | +0 | 0.70 |
| beta_capture, no bond filter, long side only | 0.22 | +75,385 | -81,726 | 112 | 46% | +0 | +0 | 0.59 |
| always-hold MU long / QQQ short 1:1 *(baseline)* | 0.57 | +32,320 | -12,743 | 1 | — | — | — | — |
| always-hold top-5 upside-beta / QQQ short 1:1 *(baseline)* | 0.39 | +40,095 | -16,977 | 5 | — | — | — | — |
| two-sided z-score (+-1 in, +-0.5 out) universe cap 5 *(baseline)* | -0.03 | -4,150 | -32,062 | 523 | 35% | — | — | — |
| one-sided momentum (previous) universe cap 5 *(baseline)* | 0.48 | +149,326 | -57,347 | 496 | 33% | — | — | — |

**daily closes 2010 → 2026 (OOS 2013 → 2026, 14 yearly folds) — 1:1 share count, QQQ leg ≈ $10k**

| Strategy | Sharpe | P&L on $100k | Max DD | Trades | Win | Short-side P&L | Funding on short-stock legs | IS-best Sharpe |
|---|---|---|---|---|---|---|---|---|
| **beta_capture (bond filter + risk-off reverse) DEFAULT** | -0.50 | -49,854 | -54,140 | 162 | 40% | -21,989 | +710 | 0.05 |
| beta_capture, no bond filter (+ reverse) | -0.43 | -78,950 | -100,267 | 396 | 40% | -54,899 | +3,626 | 0.03 |
| beta_capture, bond filter, long side only | -0.09 | -8,933 | -33,933 | 63 | 41% | +0 | +0 | 0.12 |
| beta_capture, no bond filter, long side only | -0.17 | -24,657 | -45,479 | 115 | 36% | +0 | +0 | 0.15 |
| always-hold MU long / QQQ short 1:1 *(baseline)* | 0.03 | +11,863 | -91,049 | 1 | 100% | +0 | +0 | — |
| always-hold top-5 upside-beta / QQQ short 1:1 *(baseline)* | -0.01 | -7,638 | -253,763 | 5 | 40% | +0 | +0 | — |

**2026 monthly P&L, DEFAULT, walk-forward OOS**

| Book | Jan | Feb | Mar | Apr | May | Jun | Jul | Aug | Sep | Oct | Nov | YTD |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 60m, $10k/leg | -330 | -3,870 | -2,198 | +6,701 | +7,107 | -4,576 | -3,030 | -4,542 | +837 | +5,337 | +2,584 | +4,019 |
| 60m, 1:1 shares scaled | +0 | +80 | +0 | -153 | -596 | -1,565 | -1,863 | +1,349 | -626 | -585 | +26 | -3,934 |
| 60m, literally 1:1 share ($) | +0 | +5 | +0 | -10 | -50 | -112 | -135 | +96 | -46 | -41 | +8 | -286 |
| daily, $10k/leg | +0 | +0 | -45 | +766 | +744 | +8,420 | -2,096 | +195 | +4,478 | -5,067 | -58 | +7,337 |
| 5m, $10k/leg | — | — | — | — | — | — | — | — | — | -5,930 | -6,836 | -12,766 |

DEFAULT 60m $10k/leg: avg net QQQ-equivalent exposure per pair at entry: long-stock trades +19,580, short-stock trades -20,868; funding long-stock legs -1,455, short-stock legs +365, QQQ legs -170; exits {'regime': 364, 'end': 3}


Daily 1:1-share always-hold rows hold the share counts fixed from 2013, when QQQ was ~$65, so by 2026 the legs are ~10× larger. Read them as "literally holding N : N shares", not $100k.

**What the evidence says:**
- **The DEFAULT as specified (bond filter + risk-off reverse) does not show an out-of-sample edge on intraday data.** OOS Sharpe was −0.20 on 60-min bars ($10k/leg), −0.73 at 1:1 shares and −2.64 over the 7-week 5-min sample. On daily bars since 2013 it scored +0.26 ($10k/leg). IS-best Sharpes of 1.0–1.3 collapse out of sample.
- **The risk-off reverse side lost money in every 60-min and daily book** (60m $10k/leg: −$7.2k for the default, −$28.2k without the bond filter), even though the short-stock legs *received* funding (+$365 / +$962). Only on the 5-min Oct–Nov 2026 sample did it help (+$8.3k, no bond filter), and that sample is too short to rely on.
- **The bond filter cut trades and drawdown but didn't add return on 60-min bars.** On daily bars it was the best variant (bond filter, long side only: Sharpe 0.48, +$80k, DD −$23k).
- **The best 60-min variant was QQQ-trend only, long side only** (Sharpe 0.88, +$41k, DD −$36k on $10k/leg). A plain always-hold MU-long / QQQ-short $10k pair did better still on that window (Sharpe 1.22, +$17k, DD −$5k). The 2024-26 sample is a strong high-beta bull market, which favours anything net long semis.
- **1:1 share sizing is the weak point.** Almost every 1:1-share book was negative, because only names priced near QQQ (MU, LITE, STX, AMD, TSLA) carry enough $-beta. In a literal 1 MU : 1 QQQ position the P&L is tiny: the 60-min default made −$286 in 2026.
- The defaults stay as the user specified (`bond_filter=true`, `reverse=true`). `--no-reverse` and `--no-bond-filter` switch to the variants that did better. Nothing here is a reason to expect profits. Paper only.

### Alternative mode: z-score stat arb (`--strategy two_sided`, `config/live_rules.json`; `--strategy momentum_long` = previous one-sided rule)


| | Rule |
|---|---|
| Signal | Out-of-sample rolling OLS of ln(stock) on ln(QQQ) over the previous 252 closes. z = today's spread vs the previous 252 spreads. Live: the same fit, with the live price as "today" |
| Entry | z ≥ +1.0 held 10 min → BUY stock perp + SHORT QQQ; z ≤ −1.0 → SHORT stock + BUY QQQ (`momentum_long`: long side only) |
| Exit | z back inside ±0.5 (or a sign flip), held 10 min (minimum hold 1 h). Optional QQQ 200-day trend filter (`--trend`) |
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

![beta_capture live desk](docs/dashboard/bc_live_top.png)
![beta_capture research](docs/dashboard/bc_research_top.png)

**Live desk tab** (beta_capture, the default mode, adds):
- **Regime panel**: risk-on / risk-off / flat light, QQQ trend and bond (TLT) trend with their EMA gaps and any pending (unconfirmed) flip, the confirmation time, and the current top upside-β long names and top downside-β short names.
- Universe monitor re-cast as the live β ranking: long rank, short rank, β, β up, β down, up/down capture, corr, $-β for 1:1 shares, residual z, funding, side.
- Positions and blotter show the side (long or short stock) and the **net QQQ-equivalent $** of each pair.

The z-score modes show the panels below:
- Headline verdict and KPI tiles: equity, realized and unrealized P&L, day P&L vs limit, drawdown vs limit, gross exposure, net β-$ to QQQ, feed.
- Equity curve and drawdown.
- Risk panel: limit bars, net β-adjusted and dollar exposure, engine and halt status, kill switch, resume.
- Open positions: entry, current, z, funding, unrealized.
- Universe monitor across all 101 tickers: sortable and filterable, live z with entry/exit marks, β, gate PASS/watch with trailing Sharpe and years in the market, funding per year, pending timers.
- Trade blotter.
- ML panel: registry version, purged AUC, live guard precision, fallback status.
- Engine rules.

**Research tab:**
- beta_capture study: OOS comparison table (60-min / 5-min / daily × $10k-per-leg / 1:1-scaled / 1-share), OOS equity curves, 2026 monthly P&L of the default, live parameters and walk-forward picks.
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
- Labels: triple-barrier (±1.5·σ·√40, 40 bars) on every entry of the two-sided z-score rules (side-aware: long and short entries labelled by their own direction). 7,157 events; base hit rate 0.482.
- Features: z, z velocity (5/20), β and its stability, half-life, Hurst, ADF, spread vol, corr, QQQ 200-d trend and 20-d return, IEF, stock vol, relative return, funding.
- Validation: purged walk-forward with a 20-day embargo, plus purged 5-fold.

| Book (two-sided z-score, capped, 2010–26) | Sharpe | P&L | Max DD | Trades | OOS AUC | Purged k-fold AUC | Precision |
|---|---|---|---|---|---|---|---|
| **Rules only** | **0.225** | **+$41,690** | −$35,401 | 287 | — | — | 0.482 base |
| + random forest | 0.245 | +$44,341 | −$28,532 | 268 | 0.496 | 0.498 | 0.483 |
| + SGD (online) | 0.233 | +$38,658 | −$31,194 | 244 | 0.509 | 0.494 | 0.482 |
| + logistic | 0.188 | +$34,442 | −$35,425 | 269 | 0.494 | 0.483 | 0.478 |
| + LightGBM | 0.165 | +$29,029 | −$34,014 | 253 | 0.493 | 0.487 | 0.472 |

The random forest has the best book (+0.02 Sharpe), but its AUC is 0.496: it doesn't separate winners from losers, and the small Sharpe gain is noise. ML is enabled only when the book improves **and** purged AUC ≥ 0.53 (the same bar `ml-train` uses), so it stays off. ML doesn't apply to beta_capture.


What exists for later:
- `ml-train` retrains on history plus live paper trades (features stored at entry).
- It versions artifacts in `models/registry.json` and activates a new version only if its purged AUC is ≥ 0.53 and ≥ the active version's.
- `LiveGuard` turns the model off when approved trades do worse than vetoed ones (shadow-tracked).

### Commands

```bash
python research/fetch_intraday_panel.py       # yfinance 60m (730 d) + 5m (60 d) closes for every perp + QQQ/TLT/IEF
python research/beta_capture_wf.py            # beta_capture walk-forward (~3 min) -> results/beta_capture.json, config/beta_capture_rules.json
python -m spreadgrid perp-replay --strategy beta_capture --db state/bc_replay.db   # live engine over 5-min bars
python -m spreadgrid perp --serve             # DEFAULT beta_capture, 1:1 shares, paper
python -m spreadgrid perp --serve --no-reverse --no-bond-filter   # QQQ-trend-only long side
python -m spreadgrid perp --serve --strategy two_sided            # z-score stat arb (alternative)
python -m spreadgrid universe                 # rebuild config/perp_universe.json from live HL markets
python research/fetch_universe.py && python research/perp_gate.py   # refresh closes + gate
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

## Anchored pair grid (`--strategy anchored_grid`) and the optimized grid engine (paper research)

**Verdict: no edge.** No grid survives out of sample after deflating for the trials. That holds for your rule per pair, for dynamic pair choice by up/down beta, and for the fully optimized engine. The grid is not wired to live trading (`config/grid_rules.json` has `enabled_live: false`). No keys and no real orders.

**Rules.** Every grid trade is one atomic pair: 1 share of ONE ticker vs 1 share of QQQ, both legs entered and exited together, one pair per level.
- Trend rule (yours): QQQ crosses up through level +k → buy 1 ticker / sell 1 QQQ. QQQ crosses down through −k → sell 1 ticker / buy 1 QQQ.
- Each pair takes profit on its spread P&L.
- The grid re-anchors after a max-levels breach, or optionally after N bars.
- Fill model:
  - Maker: the QQQ leg rests at the level. It fills only if a bar closes through the level by `through_bp`, and some fills can be missed at random.
  - The ticker leg and all exits are taker.
  - Costs: taker 4.5 bp + 3 bp slippage, maker 1.5 bp, plus funding.

### Per-pair grids (`research/grid_search.py` → `results/anchored_grid.json`)
Walk-forward OOS, fresh grid each fold. DSR deflates over 35 trials per dataset.

| dataset (OOS) | positive / 32 pair grids | your rule, P&L per pair (MU, AMD, SNDK, DELL, NVDA, LITE, AVGO, WDC) | best DSR |
|---|---|---|---|
| 1000T (Oct 23–Nov 30 2026) | 3 | −11, −174, +534, −130, −288, −10, −160, −85 | 0.12 |
| 5m (Oct–Nov 2026) | 7 | −280, −107, +46, −34, −102, +152, −59, −90 | 0.21 |
| 60m (Jul 2024–Nov 2026) | 6 | **+814**, −508, +61, −570, −335, −80, −700, −236 | 0.43 (QQQ/MU) |
| daily (2013–2026) | 6 | −1250, −1870, +94, −1258, −1017, −2251, −1010, −487 | 0.12 |

**Static vs dynamic pair choice** (trend maker; OOS P&L):

| choice | 1000T | 5m | 60m | daily |
|---|---|---|---|---|
| static best pair, chosen per fold | −399 | +152 | −714 | −2373 |
| dynamic, highest $ capture (β_up/β_down × price) | **+585** | −228 | −448 | +56 |
| dynamic, highest raw β_up/β_down | −186 | −248 | +211 | −1273 |

Dynamic $-capture choice wins on 2 of 4 datasets, but none of these is significant (DSR ≤ 0.06).

**Baselines** (OOS P&L):

| baseline | 1000T | 5m | 60m | daily |
|---|---|---|---|---|
| beta_capture | +482 | −347 | −3107 | −2682 |
| hold long 1 MU / short 1 QQQ | −157 | −356 | +327 | +70 |

### Optimized engine (`research/grid_optimize.py` → `results/grid_optimize.json`)
Ten switchable components:
- pair choice by live up/down beta, with a stability filter;
- QQQ EMA regime confirmation;
- TLT divergence;
- ATR-scaled step and targets;
- time re-anchor;
- time-of-day filter;
- earnings blackout;
- time-stop;
- regime-flip exit;
- maker fill.

**Nested walk-forward.**
- Inner layer: each fold picks its parameters on earlier data only.
- Outer layer: each fold trades the component set with the best OOS record on *earlier* folds.

| dataset | base (your rule) | full engine | greedy best set (in-sample choice) | **nested engine (honest)** |
|---|---|---|---|---|
| 60m | Sh 0.85, +$947, DSR 0.08 | Sh 0.09, +$23 | tod+earn, taker: Sh 1.85 [0.6, 2.8], +$1,438, t 5.5, DSR 0.56 | **Sh 0.24, +$221, DSR 0.02** |
| 1000T | Sh −0.48, −$29 | Sh −4.4, −$62 | pair+regime+bond, taker: Sh 7.8, +$241, DSR 0.28 | **Sh 0.61, +$30** |
| 5m | Sh 0.43, +$37 | Sh 3.0, +$84 | atr+tod+maker: Sh 3.5, +$147, 9 trades, DSR 0.16 | **Sh −6.0, −$433** |
| daily | Sh −0.11, −$280 | Sh 0.33, +$189 | bond, taker: Sh 0.59 [0.1, 1.1], +$678, DSR 0.37 | **Sh 0.25, +$194, DSR 0.06** |

**Ablation.** The full table per dataset is in the JSON and on the dashboard. No component helps on every dataset:
- time-of-day helps 60m (+0.45 Sharpe when added) but hurts 1000T and 5m;
- TLT divergence helps daily (+0.49) and 1000T, but hurts 60m;
- dynamic pair choice helps 1000T (+3.2) but hurts 60m and 5m;
- ATR-scaled steps, time-stop and regime-flip exit hurt when added to the base on 60m and 5m.

The greedy sets look good only because they were chosen on the same OOS record. Once the choice is made fold by fold, the edge disappears.

**Why the grid doesn't work.**
1. At 1:1 shares the pair profits only if the ticker moves more *dollars* than QQQ, and MU's dollar beta was 0.2–0.6 from 2013 to 2025.
2. Betas are unstable.
3. Chop pays about 15 bp per round trip.
4. Limit fills on the QQQ leg are adversely selected.
5. The grid's payoff is many small wins and a few large trend losses.

### Beta leaderboard and forecast accuracy
- Live board: `/api/betas`, `python -m spreadgrid betas`, and a dashboard card on the Live tab.
- Columns: rolling β, β_up, β_down, corr, stability (std of β / |β|, OLS 95% CI), dollar β at 1:1, and expected spread capture per 1% QQQ move for the long and short pair.
- Forecast accuracy (`research/beta_forecast.py`), as realized ratio = ticker % / QQQ % move over the next h bars:
  - Up/down betas are **not** better than one plain beta. Median |ratio error| is 1.11 vs 1.06 (1000T), 1.18 vs 1.16 (5m), 1.37 vs 1.32 (60m) and 1.17 vs 1.16 (daily). R² is 0.34–0.64 and slightly lower than plain beta.
  - Both beat a ratio of 1. Calibration slope is 0.86–0.99.
  - The sign of dollar beta − 1 is called right 71–89% of the time.
  - *Given* the QQQ direction, the highest-$-capture pick was the best of 8 pairs 40–58% of the time (random: 13–15%). That conditional skill does not survive the grid's entry timing and costs.

Screenshots: `docs/dashboard/grid_research_top.png`, `grid_research_full.png`, `grid_mobile.png`, `beta_leaderboard_live.png`.

## Long paper run on the live tape (QQQ vs each ticker, 1:1 shares, user's rule): weeks-long

- **What runs** (paper only, `enabled_live: false`, no keys, no orders), started by `ops/paper_up.sh` (idempotent), each under `ops/supervise.sh` (restart with 5 s→300 s backoff, logs rotated at 50 MB):
  - `sg-gridpaper`: `python -m spreadgrid grid-live`, 20 books = 10 pairs (MU, AMD, SNDK, CRWV, DELL, LITE, NVDA, AVGO, WDC, STX on para:STX) × 2 pre-registered param sets (rule_60m: 2% step / $16 target / 8 levels; rule_fast: 0.5% / $4 / 4 levels / $8 stop), decided on 100-trade XYZ100 bars with exactly the backtest's grid logic (unit-tested equal to `grid_sim`). State (anchors, open pairs) is saved every bar and restored after a restart. Journal: `state/grid_paper.db` (trades, equity, bars, kv `grid_live`/`grid_state`).
  - `sg-recorder`: `research/record_trades.py --hours 0` (no cutoff): exact trade tape of xyz:XYZ100, xyz:TLT and the 10 pair coins → `data/ticks/live/trades_YYYYMMDD.csv` (UTC day), finished days gzipped, dedupe by coin+tid, stale-feed reconnect, disk guard (warn < 5 GB, core coins only < 2 GB, pause < 0.5 GB), status in `state/recorder_status.json`.
- **Check**: `ops/paper_status.sh` (process up/down, restarts, feed age, per-book P&L, disk) · logs `logs/sg-recorder.log`, `logs/sg-gridpaper.log` · stop: `ops/paper_down.sh`.
- **Disk**: about 7 MB/day raw tape at Asian-session rates (≈ 54 bytes/trade), likely 10–20 MB/day with US hours; gzip ≈ 30% → 2–6 MB/day kept; the journal adds < 1 MB/day. Weeks of running stay well under 1 GB.
- **Retest**: `python research/retest_live_tape.py --wf` rebuilds exact 100T/1000T bars from the tape and ranks every pair (grid rule sets, beta_capture per pair, day-by-day walk-forward search) with Sharpe CI, t-stat, PSR and DSR; edge only if DSR ≥ 0.95 with ≥ 30 trades and ≥ 20 days.
- **Box vs Render**: the box has no systemd/cron (PID 1 is tini); the supervisor restarts crashed processes but nothing restarts the supervisors if the box itself is replaced or rebooted — rerun `ops/paper_up.sh` (state and tape on /workspace persist). A Render Background Worker with a persistent disk would be more reliable for weeks (auto-restart on crash and on host maintenance, health alerts), at the cost of a paid instance + disk; not deployed.

### Live grid dashboard and per-pair parameter editing
- **Route**: `http://localhost:8091/grid` (API `GET /api/grid-live`, `GET /api/grid-config`). Read-only view of `state/grid_paper.db` + supervisor pid files/logs + `state/recorder_status.json`; refreshes every 3 s; never writes to the engine journal.
- Shows QQQ live with the anchor and grid levels (rule_60m / rule_fast, near-price or all levels), open pairs as dots at their QQQ-leg fills, aggregate paper P&L and equity curve (all grids and per rule set), per-pair cards and table for all 10 tickers (levels filled, open pairs with both legs' entry prices, unrealized / realized / total, nearest distance to target and stop, P&L since the last parameter change, last fill), the beta leaderboard (from the engine's own 100-trade bars once ≥ 60 exist), feed / recorder health (process up, restarts, feed age, disk), the parameter change log and closed pairs.
- **Editing** (per pair and rule set: step in % of anchor or $ of QQQ, target $, stop $, max levels, enable/disable, re-anchor, reset to defaults): `POST /api/grid-config`, `POST /api/grid-reanchor`. Validated ranges: step 0.05–10% or $0.25–$100, target $0.10–$500, stop 0 or $0.10–$1,000, levels 1–20. Saved atomically to `config/grid_pairs.json` (version, timestamp, change log with old → new values). The running engine hot-reloads the file at its next bar (no restart): new params apply to new levels; open pairs keep their entry target/stop unless saved with "apply to open"; ladder changes and re-anchors carry open pairs until their own exits; disabled pairs take no new entries. A malformed or out-of-range file is rejected per pair and the last good params stay.
- **Protection**: edits are accepted only from loopback when `SG_ADMIN_PASSWORD` is unset (the server only binds 127.0.0.1 then), or with HTTP Basic as user `admin` when `SG_ADMIN_PASSWORD` is set via env (no password in the repo). User `guest` (`SG_GUEST_PASSWORD`) can view `/grid` and `/statarb` but every POST/PUT/DELETE returns 403 and edit controls are hidden. Render can use salted `SG_ADMIN_PW_HASH` / `SG_GUEST_PW_HASH` (PBKDF2-SHA256) instead of plaintext. Every edit also needs a JSON body, the `X-SG-Edit: 1` header and a same-host Origin (blocks cross-site form posts). Legacy `DASH_USER`/`DASH_PASSWORD` are not accepted.

## Render: live paper grid + /grid dashboard (spreadgrid-live)

`python -m spreadgrid grid-serve` runs the password-protected dashboard on `0.0.0.0:$PORT` and the PAPER
grid-live engine (10 QQQ-vs-ticker pairs x 2 rule sets, 1:1 shares) in one process. It refuses to start
without `SG_ADMIN_PASSWORD`. With `DATABASE_URL` set, the grid journal (state, trades, equity, bars) and the
per-pair parameter edits (`config/grid_pairs.json`) are mirrored to Postgres every 30 s and restored on
start, so free-plan sleeps and redeploys keep the book. The service `spreadgrid-live` keeps its start command
`python -m spreadgrid perp --serve` and sets `SG_ENTRY=grid-serve`, which dispatches to the same entry point.
Free plan caveat: the service sleeps after ~15 min without HTTP requests, so the paper engine pauses while
asleep (bars are missed, nothing trades) and resumes on the next visit (~1 min cold start). A GitHub Actions
workflow (`.github/workflows/keep-alive.yml`) pings `/healthz` every 10 minutes to keep it awake. Because
this repository is private, that schedule uses more than the 2,000-minute monthly Actions allowance; a free
external uptime monitor hitting `https://spreadgrid-live.onrender.com/healthz` every 5 minutes is the more
durable keep-alive and does not consume Actions minutes. GitHub may also disable scheduled workflows after
60 days of repository inactivity. Render free instance hours (750/month) cover one always-on service.
State lives in Neon Postgres (`DATABASE_URL`) and is restored on every start, including after a crash
restart (the process exits if the grid thread dies; the stat-arb thread retries on its own). Weekly
stat-arb meta-label retraining runs in GitHub Actions (`.github/workflows/statarb-retrain.yml`), not on
a developer box. It trains on the research sample plus the closed live paper trades (live book + hourly shadow books A/B; the 30m
book C is counted only; D and E are not training sources), read from Neon with a SELECT-only role in the `STATARB_RO_DATABASE_URL` secret. Live rows
are weighted 3x (shadows 1.5x, live share capped at 25%), de-duplicated, and kept out of the walk-forward that
decides shadow vs live; they get their own forward-in-time test. The engine records entry features on every
shadow open so the data grows each week. Without the secret it falls back to research-only and says so. The continuous tick tape recorder is research-only and still runs on the box; the live
paper engines use the REST mid feed and do not need it. A paid option is Render Starter (~$7/month),
which stays always-on and does not need a keep-alive.
