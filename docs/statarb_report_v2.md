# Stat-arb v2: rules, walk-forward results, scanner, ML and the paper execution engine

PAPER ONLY. No wallet keys, no real orders. `config/statarb_rules.json` has `enabled_live: false`; the engine refuses to start with a live broker or with `enabled_live: true`.
Generated 30 Nov 2026 (IST). Data: 60-minute US regular-session closes, 2024-07-01 to 2026-11-27 out of sample (606 trading days), 10 quarterly walk-forward folds.
Costs on every leg and side: taker 4.5 bp plus 3 bp slippage. Funding: longs pay 6.5%/yr, shorts receive 3%/yr.

## 1. Research basis (details: docs/statarb_research.md)
| Source | What it gave the rules |
|---|---|
| Gatev-Goetzmann-Rouwenhorst 2006; Do & Faff 2010 | Distance/z entry near 2σ and exit near the mean. The edge decays after costs, so expect thin results. |
| Engle-Granger, Johansen, Vidyamurthy | Cointegration test (MacKinnon p) on log prices; Johansen trace as a cross-check |
| Chan 2013 / QuantConnect Kalman | Time-varying hedge ratio (Kalman beta). The z uses the current beta. |
| Bertram; Leung-Li; ArbitrageLab | OU half-life sets the time stop (3 × HL) and the hold expectation |
| Hurst / Lo | Hurst < 0.5 screen for mean reversion |
| Avellaneda-Lee 2010 | Stock vs factor (QQQ) residual trading |
| Krauss 2017 | ML on top of rule signals: realistic gains are small |
| Bailey & López de Prado | Deflated Sharpe (DSR), PBO, purged/embargoed CV, all trials counted |

## 2. Rules, start vs optimised (all out of sample)
**Starting rule** (v1 pooled rule, fixed before the v2 study): Kalman beta on returns, z window L = 70 bars, enter at |z| ≥ 2.0, exit at |z| ≤ 0.5, z stop 4.0, time stop 3 × half-life (5..280 bars). Trade only while the QQQ–TLT 140-bar return correlation is below 0. Entry on level, 1:1 shares vs QQQ, 17 QQQ pairs.

**Optimisation:** 1,728 variants (beta method × L × z_in × z_out × z_stop × filter × time stop × entry type) grouped into 54 families (universe × sizing × pair filter × choice rule). Two procedures:
- **Nested walk-forward:** each quarter, pick the family with the best prior OOS record, then trade the next quarter.
- **Single-shot:** pick in-sample once per universe/sizing.

| Rule set (OOS 2024-07 → 2026-11) | Trades | Net | Max DD | Sharpe (95% CI) | PSR | DSR |
|---|---|---|---|---|---|---|
| Starting rule | 497 | +$980 | −$420 | 1.02 (−0.26, 2.06) | 0.956 | 0.134 (1,728 trials) |
| Optimised, nested WF | 405 | −$299 | −$659 | −0.25 (−1.39, 0.75) | 0.35 | 0.017 lenient / 0.000 strict |
| Best single-shot (qqq, shares) | 450 | +$394 | | 0.53 | | |
| Best family in hindsight (qqq+sector, beta_vt, coint) | 130 | +$681 | −$398 | 0.84 | 0.92 | 0.014 |
| Starting rule + pre-registered $40 stop, max 8 open | 448 | +$421 | −$361 | 0.56 | 0.81 | |
| **Selected (live): starting rule + max 8 open + $150 catastrophe stop** | **436** | **+$1,067** | **−$330** | **1.21 (0.05, 2.21)** | **0.98** | **0.08 (34,560 trials)** |

Re-optimising did worse than keeping the starting rule; this is the classic overfitting signature. So the live rule is the starting rule plus a risk layer:
- **Max 8 open pairs**, entries ordered by the largest |z| first.
- **A $150 per-pair catastrophe stop.** It was never hit in the backtest, so it equals no stop. It replaces the pre-registered $40 stop, which cut winners and cost about $560 OOS.

**Disclosure:** the risk layer was picked from a 20-cell grid on the same OOS period, which is why the DSR counts 34,560 trials.

**Selected rule detail:**
- Trade profile: win rate 57.8%, profit factor 1.59, average hold 29.8 bars, worst day −$110, best day +$196.
- P&L by leg: stock leg +$403, QQQ leg +$664.
- Exits: 389 target, 31 z stop, 10 time stop, 6 end of data.
- **Per quarter:** −77, +97, +355, +294, −73, −96, −23, 0, 0, +596. Folds 7–8 had no trades because the bond filter was closed. Four of eight active quarters lost money.
- **Cost stress (rule without the risk layer):** base +$968; slippage ×2 +$777; maker-entry proxy +$1,158; no funding +$1,066; zero cost +$1,542.
- **Leave one pair out:** net stays between +$671 and +$972, so no single pair carries the result.

**Verdict:** positive OOS P&L and a Sharpe CI that just excludes zero, but **no proven edge**. The DSR is 0.08 against a 0.95 bar, and the P&L comes in bursts (one quarter is 56% of it). Paper only.

## 3. Continuous pair scanner (spreadgrid/statarb_scan.py)
**Schedule and universe:** runs at every 60m bar close (plus once at start) on the trailing 900 bars, never looking ahead. The universe is every US-stock perp on Hyperliquid (xyz / para dexes) plus QQQ, excluding ETFs and non-US names. TLT is analysed, never traded.

**Liquidity gate:** Hyperliquid day notional ≥ $1M and impact spread ≤ 20 bp, refreshed hourly.

**Candidates and score:** pairs with return correlation ≥ 0.60, stock–stock and stock–QQQ. Each candidate gets Engle-Granger p, OU half-life and Hurst of the residual. Score = −log10 p + 0.3·min(|z|, 3).

**Add and retire:**
- **Qualify:** p ≤ 0.05, half-life 5–100 bars, Hurst < 0.45.
- **Retire:** p > 0.20, half-life > 200, Hurst ≥ 0.50 or correlation < 0.50 (hysteresis).
- Retirement only blocks new entries. An open trade keeps its exits and stops and is never force-closed.
- **Caps:** 12 scanner pairs, 2 per stock, 8 on QQQ. The 17 core pairs are always kept.

**Scanner walk-forward backtest** (same rule, 31 liquid symbols, scan every 7 bars, research/statarb_scan_bt.py):

| Variant | Trades | Net | Max DD | Sharpe | Pairs ever active |
|---|---|---|---|---|---|
| core 17 only | 436 | +$1,067 | −$330 | 1.21 | 17 |
| scanner only, all pairs | 114 | −$468 | −$690 | −0.80 | 70 |
| scanner only, QQQ pairs | 46 | +$71 | −$133 | 0.30 | 22 |
| core 17 + scanner (live) | 450 | +$1,013 | −$285 | 1.06 | 56 |

The scanner on its own lost money. Core plus scanner costs a little Sharpe (1.21 → 1.06) but lowers drawdown. It runs live because it was requested, and its pairs are flagged "scanner" on the page so their P&L can be judged separately.

## 4. ML meta-labelling (spreadgrid/statarb_ml.py, research/statarb_ml.py)
**Setup:**
- **Label:** did the rule trade hit its target before a stop or time-out?
- **Features (19):** z, |z|, z change, side, half-life, coint p, Hurst, beta and its s.e., spread volatility, volatility regime, QQQ trend, QQQ–TLT correlation, hour, weekday, stock-vs-QQQ, funding/day and dollar imbalance.
- **Models:** logistic regression, sklearn HistGradientBoosting and LightGBM, each used as a filter (take only if p ≥ base rate) or as sizing (p / base, clipped to 0.5–1.5).
- **Validation:** purged walk-forward with a 35-bar embargo, 1,184 samples (792 OOS).

**OOS results, core 17:**

| Variant | Trades | Net | Max DD | Win | Sharpe | AUC |
|---|---|---|---|---|---|---|
| rules only | 320 | +$864 | −$343 | 55.6% | 1.26 | – |
| HGB filter | 255 | +$692 | −$275 | 58.8% | 1.37 | 0.72 |
| LightGBM filter | 260 | +$598 | −$248 | 57.7% | 1.18 | 0.77 |
| LightGBM sizing | 320 | +$899 | −$353 | 55.6% | 1.30 | 0.77 |
| logit filter | 258 | +$436 | −$237 | 55.0% | 0.88 | 0.58 |

All 41 pairs: rules only lost −$623; no model fixed that.

**Decision:** the policy was "live only if net, Sharpe and max DD are all better than rules-only". No model met it. Filters cut drawdown and raise win rate but give up net; LightGBM sizing adds $35 with a deeper drawdown. **The model (v1, HGB) runs in SHADOW mode:** the page logs its probability on every signal, but it never changes an order.

**Weekly retraining:** retraining adds closed live paper trades (features are stored with each open). It runs weekly on the box (`research/statarb_ml.py --retrain`) and writes a new version. The engine hot-reloads it and uses it live only if that version passes the same test.

The ML table's DSR counts only the ML variants, so it is far more lenient than the headline DSR.

## 5. Execution engine (spreadgrid/statarb_live.py)
**Market data:**
- Hyperliquid REST allMids every 5 s; QQQ = xyz:XYZ100 × 0.0243.
- 60m bars are built on the NYSE calendar (holidays, 13:00 early closes), seeded from research data and backfilled from 30m candles after downtime.
- Decisions happen only at bar close. A bar seen more than 300 s late is recorded, never traded.

**OMS and broker:**
- Order states NEW → RISK_REJECTED | SUBMITTED → FILLED | REJECTED, each journaled. Fills are journaled per leg.
- PaperBroker fills at mid ± 3 bp plus the 4.5 bp taker fee. HyperliquidBroker is a stub that rejects everything.

**Pre-trade risk checks:**
- Quotes: no quote; stale quotes (> 180 s).
- Limits: kill switch; daily-loss halt ($150); max 8 open pairs; max gross $12,000.
- Price guard: price moved > 100 bp since the bar close.
- Closes are only blocked by missing or stale quotes.

**Continuous controls:**
- The $150 per-pair stop and the daily-loss kill run on every poll.
- Kill/flatten from the page goes through the same edit auth as /grid.
- **Reconciliation:** positions rebuilt from the fill log are compared with the book at start and every bar. A mismatch turns the kill switch on and leaves positions for a human (no auto-flatten).

**Restart safety and persistence:**
- State is restored from the SQLite journal (positions, cool-downs, scanner set, order id, risk state).
- Commands issued before a restart are not replayed, and signals seen at restart are not traded.
- On Render the journal is mirrored to Postgres under namespace `statarb_paper`, separate from the grid's `grid_paper`. The grid journal and config are never touched.

**Tests:** tests/test_statarb_live.py covers calendar, broker, OMS lifecycle, every risk rejection, reconciliation kill, $ stop, manual commands, restart restore, retired/bond-filter entry blocks, scanner caps/retirement, ML shadow vs live and the API. Full suite: 137 passed, 2 skipped.

**Known simplifications:**
- Both legs fill together in paper; a live broker must handle partial fills and legging out.
- The page's "z live" between bars uses the last bar's beta (display only).
- The spread panel uses each bar's own beta, so it can differ slightly from the z panel, which uses today's beta like the engine.

## 6. Comparison with v1 (docs/statarb_report.md)
v1 found no edge, with the pooled rule chosen pre-OOS. v2 re-tests that rule on 60m bars over the same OOS period with entry-attributed P&L, adds 1,728 variants with nested selection, a risk layer, a scanner and ML. None of these additions produces a proven edge. The fixed v1 rule plus a position cap remains the best honest candidate.
