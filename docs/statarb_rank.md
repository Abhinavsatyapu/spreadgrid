# Paper-book ranking (walk-forward OOS, liquidity costs)

Generated 2026-12-02 02:24 IST (Asia/Calcutta). Research only; the live engine, journals and shadow books were not changed. Script: `research/statarb_rank.py`.

## Setup

- **Period (hourly):** 2024-07-01 13:30:00+00:00 → 2026-11-27 16:30:00+00:00 (606 session days). Last 12 months start 2025-12-01 14:30:00+00:00.
- **Book C window:** 30-minute bars 2026-09-22 19:30:00+00:00 → 2026-11-27 16:30:00+00:00 (48 session days). yfinance / the stored 5m panel only go back ~60 trading days; Hyperliquid keeps ~104 days of 30m candles. C cannot be scored on the full 2024-07..2026-11 span.
- **Costs (every book):** 4.5 bp taker + per-name slippage = max(3 bp, measured $500 VWAP impact in `data/hl_l2_snapshot.json`) per leg per side, plus funding 6.5%/yr long and 3%/yr short. Same formula as `research/statarb_institutional.py`. Fills are the next bar after the decision.
- **Risk:** max 8 open pairs, $1,000 gross per pair, $150 catastrophe stop. Return % is net / $12,000.
- **Scanner:** walk-forward, every 7 hourly bars, trailing 900 bars, live caps (30 active, 3 per ticker). Today's liquidity snapshot decides which names pass the live or strict gate (look-ahead on membership, not on prices).
- **DSR** is deflated by 36,633 research trials (36,626 through the institutional study + 7 books here). The deflator (sr0) is the institutional study's published value, so these DSRs are comparable to that report.

### Book definitions

| Book | What is tested |
| --- | --- |
| **Live · core 17** | Current Live rule: only the 17 core QQQ pairs may open. z_stop 4, time stop 3× half-life, bond filter. |
| **Live-29** | The previous Live rule, for reference: core 17 + walk-forward scanner (live liquidity gate). Same stops. |
| **A** | Live-29 universe and signals, wider stops: z_stop 5, time stop 6× half-life. |
| **B** | Live-29 universe, live stops, meta-label gate p ≥ 0.5 (LightGBM, purged walk-forward with a 35-bar embargo; no probability → allowed). |
| **C** | 30-minute bars, lookbacks scaled to the same clock time as the hourly rule (L=140, Kalman W=280, bond 280), A-stops, Live-29 pair set mapped onto 30m bars. |
| **D** | Core 17 + scanner pairs that pass the strict both-leg liquidity gate and the strict quality bar (p ≤ 0.01, HL ≤ 60, Hurst < 0.40, corr ≥ 0.70). Live stops. |
| **E** | Live · core 17 plus an earnings blackout: no new entries from 1 session before to 1 session after either stock leg's scheduled earnings. Research definition only — a live shadow book E may still be landing separately. |

Composite rank = average of the five ranks on **net**, **Sharpe**, **max drawdown** (shallower is better), **win rate**, and **profit factor**. Ties take the average rank. A missing profit factor is treated as last. The headline ranking uses the full hourly OOS window (C is excluded there). A second ranking includes C on the common short window.

## Full OOS (Jul 2024 – Nov 2026), hourly books

| # | Book | Trades | Win % | Net $ | Ret % on $12k | Max DD $ | PF | Sharpe | Calmar | Avg trade $ | DSR | Rank avg |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | E (Live + earnings ±1 session) | 411 | 59.6 | +1211.04 | 10.1 | -242.92 | 1.71 | 1.37 | 4.99 | +2.95 | 0.006 | 1.20 |
| 2 | Live · core 17 | 436 | 57.8 | +1056.80 | 8.8 | -333.40 | 1.58 | 1.20 | 3.17 | +2.42 | 0.003 | 2.80 |
| 3 | D (strict liquidity+quality) | 440 | 58.0 | +886.41 | 7.4 | -484.29 | 1.42 | 1.00 | 1.83 | +2.01 | 0.001 | 4.00 |
| 4 | Live-29 (core+scanner) | 465 | 58.5 | +742.55 | 6.2 | -382.20 | 1.28 | 0.72 | 1.94 | +1.60 | 0.000 | 4.00 |
| 5 | B (ML filter p≥0.5) | 454 | 58.8 | +679.48 | 5.7 | -379.67 | 1.26 | 0.68 | 1.79 | +1.50 | 0.000 | 4.40 |
| 6 | A (z-stop 5 + 6× HL) | 430 | 60.2 | +675.26 | 5.6 | -419.00 | 1.27 | 0.66 | 1.61 | +1.57 | 0.000 | 4.60 |

**Headline: E (Live + earnings ±1 session)** ranks first on the full sample (rank-average 1.20).

## Last 12 months

| # | Book | Trades | Win % | Net $ | Ret % on $12k | Max DD $ | PF | Sharpe | Calmar | Avg trade $ | DSR | Rank avg |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | E (Live + earnings ±1 session) | 84 | 65.5 | +763.64 | 6.4 | -166.81 | 2.80 | 1.92 | 4.58 | +8.61 | 0.140 | 1.40 |
| 2 | Live · core 17 | 89 | 62.9 | +688.18 | 5.7 | -172.65 | 2.53 | 1.76 | 3.99 | +7.27 | 0.103 | 2.70 |
| 3 | B (ML filter p≥0.5) | 90 | 67.8 | +388.43 | 3.2 | -265.48 | 1.45 | 0.96 | 1.46 | +3.71 | 0.025 | 3.40 |
| 4 | D (strict liquidity+quality) | 90 | 62.2 | +571.31 | 4.8 | -172.65 | 2.02 | 1.49 | 3.31 | +5.90 | 0.065 | 3.50 |
| 5 | A (z-stop 5 + 6× HL) | 90 | 65.6 | +355.60 | 3.0 | -276.90 | 1.44 | 0.91 | 1.28 | +3.17 | 0.022 | 4.50 |
| 6 | Live-29 (core+scanner) | 92 | 64.1 | +335.06 | 2.8 | -276.90 | 1.38 | 0.83 | 1.21 | +3.05 | 0.020 | 5.50 |

## Common window (book C's 30m history), all seven books

Window: 2026-09-22 19:30:00+00:00 → 2026-11-27 16:30:00+00:00. Hourly books are the same simulations, sliced to this window (trades entered in the window). C trades about twice as often because it decides every 30 minutes.

| # | Book | Trades | Win % | Net $ | Ret % on $12k | Max DD $ | PF | Sharpe | Calmar | Avg trade $ | DSR | Rank avg |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | E (Live + earnings ±1 session) | 45 | 68.9 | +616.31 | 5.1 | -115.52 | 3.68 | 4.27 | 5.34 | +13.70 | 0.791 | 1.30 |
| 2 | Live · core 17 | 47 | 63.8 | +499.63 | 4.2 | -115.52 | 2.98 | 3.54 | 4.33 | +10.63 | 0.650 | 2.60 |
| 3 | C (30m + A-stops) | 47 | 72.3 | +427.58 | 3.6 | -180.23 | 2.23 | 3.70 | 2.37 | +9.48 | 0.650 | 2.60 |
| 4 | D (strict liquidity+quality) | 48 | 62.5 | +382.77 | 3.2 | -133.54 | 2.10 | 2.76 | 2.87 | +7.97 | 0.486 | 4.20 |
| 5 | B (ML filter p≥0.5) | 49 | 67.3 | +368.48 | 3.1 | -239.59 | 1.93 | 2.53 | 1.54 | +7.52 | 0.444 | 5.00 |
| 6 | A (z-stop 5 + 6× HL) | 47 | 63.8 | +311.40 | 2.6 | -193.70 | 1.96 | 2.21 | 1.61 | +6.63 | 0.381 | 5.30 |
| 7 | Live-29 (core+scanner) | 49 | 61.2 | +270.14 | 2.2 | -240.67 | 1.65 | 1.89 | 1.12 | +5.51 | 0.332 | 7.00 |

## Verdict

On the full out-of-sample window, **E (Live + earnings ±1 session)** is the best all-round book: 411 trades, win rate 59.6%, net +$1,211 (10.1% on $12k), max drawdown −$243, profit factor 1.71, Sharpe 1.37, Calmar 4.99. It leads on net, Sharpe, drawdown and profit factor; only A has a slightly higher win rate. Second is the current **Live · core 17** book (net +$1,057, win 57.8%, DD −$333).

The old 29-pair Live book (core + scanner) is clearly weaker than core-17: net +$743 vs +$1,057, profit factor 1.28 vs 1.58, and a deeper drawdown (−$382 vs −$333). The extra scanner pairs add trades but do not add edge, which is why new Live entries were switched to the 17 core pairs.

**A** has the highest full-sample win rate (60.2%) but gives back more than it keeps: net and drawdown are both worse than Live-29, so it ranks last among the hourly books. **B**'s ML gate lifts win rate a little versus Live-29 (58.8% vs 58.5%) and trims a few trades, but net stays lower than core-17 and the drawdown is not improved enough to matter. **D** sits between core-17 and Live-29 on net, with a deeper drawdown (−$484) than either.

Over the last 12 months E still leads (win 65.5%, net +$764, DD −$167), with Live · core 17 second. On the short common window that book C can actually trade (48 sessions after lookback warmup, mid-Sep to late-Nov 2026), E ranks first again. **C** itself looks strong there — 72.3% win rate, net +$428, DD −$180 — and ties Live · core 17 for second on rank-average, but that is one autumn episode and should not overturn the 2.5-year ranking. The 0.79 DSR for E on this short window is a small-sample figure; on the full record every DSR stays near zero because of the large trial count.

## Caveats

- Today's Hyperliquid book and volume snapshot is applied to the whole history: that is a look-ahead on **which** names were liquid and on the **size** of slippage, not on prices or signals.
- Book C's history is short (~60 session days). A good or bad number on that window is one episode, not a 2.5-year record.
- Book B's gate is a purged walk-forward research model, not the exact weekly-retrain file the live shadow book B uses.
- Book E here is the pre-registered Live + earnings ±1 session overlay. It is not a claim about whatever the other worker ships as a live book E.
- The backtest of Live is the core-17 rule over the whole OOS period. It does not include the leftover scanner positions that the live paper book is still managing to their exits.
- None of these DSRs is high. With 36,000+ trials already behind us, a Sharpe around 1 is not statistically decisive.
- Paper only: next-bar fills, no queue position, no live-order rejects.

Runtime 29.5s. n_trials = 36,633.
