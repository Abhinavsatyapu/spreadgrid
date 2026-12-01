# Institutional stat-arb practices vs the Live rule

Paper research only (`research/statarb_institutional.py`, results in `results/statarb_institutional.json`). No live rules,
grid logic or journals were changed.

## Bottom line

**Nothing here beats the Live rule out of sample on win rate, net and drawdown together, so no book E was added.**

- The Avellaneda–Lee residual / eigenportfolio book (E) **loses money out of sample** in every form:
  fixed a-priori settings, nested walk-forward selection, and with the ML meta-label layer on top.
  Before costs its edge is about zero on these names and bars; costs then make it negative.
- The ML layer (gradient boosting + logistic + random forest ensemble, calibrated, purged) has an out-of-sample AUC of
  **0.45–0.56** on E's trades, which is essentially a coin flip. The p ≥ 0.60 gate cuts E's losses by about 60%,
  but E is still negative, so it is not adopted either (not even in shadow, because there is no E book to gate).
- GGR distance pairs: top-20 nets slightly more than Live (+$1,087 vs +$1,003) but with a lower win rate and a
  drawdown nearly 3x worse.
- The closest call is an **earnings blackout on Live** (no new entries from 1 session before to 1 session after either
  stock leg's earnings): win rate 58.9% vs 57.6%, net +$1,017 vs +$1,003, **but max drawdown −$337 vs −$287**, so it
  fails the "no worse drawdown" rule over the full 29-month OOS period. In the last 12 months it beats Live on all three
  (67.5% / +$698 / −$167 vs 65.9% / +$652 / −$173). It is a candidate to re-test, not adopted.
- The liquidity gate changes nothing for Live (all Live/scanner legs already have <15 bp impact for a $500 order).

This matches the published record. Gatev et al. (2006) and Do & Faff (2010) document that simple pairs profits fell
sharply after the 1990s. Avellaneda & Lee (2010) report that their PCA / ETF residual strategy's Sharpe dropped after
2002–2003. Krauss (2017) surveys the same decay. The firms that still make money with it trade thousands of names at
far lower cost with constant research. On ~60 liquid HL perps with retail costs (7.5–19.5 bp per leg per side), the
residual edge we can measure is gone.

## Data and setup

- 60m closes 2024-07-01 → 2026-11-27 for 98 names (HL HIP-3 stock/ETF perps, exchange closes as proxy).
  OOS = quarterly walk-forward folds from 2024-07-01 (10 folds). Same as every earlier stat-arb study.
- Costs: taker 4.5 bp + **per-name slippage = max(3 bp, measured VWAP impact of a $500 order)** from a live
  Hyperliquid L2 snapshot (`data/hl_l2_snapshot.json`, 103 books, median 3.4 bp, thin names 17–97 bp), per leg per side.
  Funding 6.5%/yr long, 3%/yr short. Next-bar fills, max 8 open, $1,000 gross per position, $150 stop.
- Live is re-scored with the same liquidity costs: 450 trades, 57.6% win, +$1,003 (vs +$1,013 with the flat costs).
  The generic simulator reproduces the published Live engine exactly with flat costs (asserted in the run).
- E universe: 61 tradable stocks (ETFs excluded as traded legs; liquidity gate 15 bp). PCA uses all 98 names.
- **Trials:** 493 configurations here + 36,133 earlier = **36,626** in the Deflated Sharpe Ratio.

## What was tested

| Practice (reference) | How it was implemented here |
|---|---|
| Residual / eigenportfolio s-score (Avellaneda & Lee 2010) | Regress each stock's hourly return on factor returns over W = 280 or 420 bars, refit daily: QQQ only; QQQ + SMH (ETF factors); or the top 3 rolling PCA eigenportfolios. Fit an AR(1)/OU on the cumulative residual, s = (X − m)/σ_eq, trade only when the half-life < W/4. Long the stock / short β·QQQ when s < −z_in, exit inside ±z_out. |
| Cross-sectional ranking | Every bar, all signals are ranked by \|s\| and the strongest take the 8 slots (instead of fixed pairs). |
| Factor neutrality | Each position is β-hedged to QQQ (dollar-beta). The PCA/ETF factors are used for the signal; the hedge stays QQQ only because trading full eigenportfolio baskets on HL costs too much. |
| OU-optimal entry (Bertram 2010) | Per name and bar, the z_in on a 1.0–3.0 grid that maximises (expected reversion − round-trip cost) / expected first-passage time (closed form with erfi). |
| Cost / impact-aware entry | Enter only if the expected reversion in $ ≥ 2× the round-trip cost at that name's measured impact. |
| Regime filters | bond (QQQ/TLT correlation < 0, as Live), calm (skip the top 20% QQQ-vol hours), earnings blackout (−2/+3 sessions). |
| Distance pairs (Gatev, Goetzmann & Rouwenhorst 2006) | 6-month formation, top-10/20 smallest SSD of normalised prices, open at 2σ, close at the crossing, hold ≤ 1 quarter. |
| Meta-labeling, triple barrier, purged CV (López de Prado 2018) | Label = the rule's own triple-barrier outcome (target vs z/$ stop vs time) as win/loss. Ensemble HGB + logistic + random forest, Platt-calibrated on the newest 20% of training trades. Train only on trades that exited ≥ 35 bars before the fold. Features: s, \|s\|, side, half-life, σ_eq, R², Dickey–Fuller t of the residual, QQQ β, 3-bar change of s, measured liquidity, QQQ vol and its percentile, QQQ 35/140-bar trend, cross-sectional dispersion, hour, weekday, QQQ/TLT correlation. Used as a gate (p ≥ 0.50/0.55/0.60) or sizer (0.5×–1.5×). Funding history is not available for HL HIP-3 back to 2024, so funding is not a feature. |
| Dynamic hedge ratios | Live already uses a Kalman return-beta; E refits OLS betas daily. |

Selection for "E nested": at each fold, the configuration with the best training Sharpe (≥ 20 trades) over all
480 E configurations, using data before the fold only. The fixed A&L row uses no data-driven choice.

## Results: full OOS (2024-07-01 → 2026-11-27, ~29 months)

Adoption rule: beat Live (liquidity costs) on win rate **and** net, with max DD no worse.

| Candidate | Trades | Win % | Net $ | Max DD $ | PF | Sharpe | DSR | Vs Live |
|---|---|---|---|---|---|---|---|---|
| Live (published costs) | 450 | 57.6 | +1,013 | -285 | 1.5 | 1.06 | 0.002 | baseline |
| Live (liquidity costs) | 450 | 57.6 | +1,003 | -287 | 1.49 | 1.05 | 0.002 | baseline |
| E fixed A&L (PCA3, W=420, 1.25/0.5) | 672 | 50.4 | -2,397 | -2,492 | 0.77 | -1.41 | 0.0 | fails: win rate, net, drawdown |
| E nested walk-forward | 710 | 54.8 | -1,791 | -1,791 | 0.79 | -1.31 | 0.0 | fails: win rate, net, drawdown |
| E nested + ML gate 0.50 | 699 | 53.9 | -1,798 | -1,965 | 0.78 | -1.33 | 0.0 | fails: win rate, net, drawdown |
| E nested + ML gate 0.55 | 383 | 54.3 | -1,348 | -1,601 | 0.74 | -1.24 | 0.0 | fails: win rate, net, drawdown |
| E nested + ML gate 0.60 | 358 | 56.4 | -746 | -789 | 0.81 | -0.73 | 0.0 | fails: win rate, net, drawdown |
| E nested + ML sizer | 708 | 54.4 | -1,875 | -1,875 | 0.78 | -1.32 | 0.0 | fails: win rate, net, drawdown |
| GGR distance top-20 | 94 | 56.4 | +1,087 | -816 | 1.29 | 0.52 | 0.0 | fails: win rate, drawdown |
| GGR distance top-10 | 111 | 63.1 | -119 | -1,603 | 0.97 | -0.07 | 0.0 | fails: net, drawdown |
| Live + earnings blackout (-1/+1) | 426 | 58.9 | +1,017 | -337 | 1.52 | 1.12 | 0.003 | fails: drawdown |
| Live + earnings blackout (-2/+3 sessions) | 405 | 57.8 | +737 | -300 | 1.38 | 0.84 | 0.001 | fails: net, drawdown |
| Live + liquidity gate (15 bp) | 450 | 57.6 | +1,003 | -287 | 1.49 | 1.05 | 0.002 | fails: win rate, net |
| Live + calm-vol regime | 327 | 57.5 | +429 | -189 | 1.28 | 0.58 | 0.0 | fails: win rate, net |
| E best in hindsight (QQQ W=420 z_in 1.5 z_out 0.5 bond+earn) — not a valid OOS result | 340 | 64.1 | +532 | -516 | 1.13 | 0.44 | 0.0 | n/a |

DSR is ≈ 0 for everything, Live included: with 36,626 trials, nothing on this sample is distinguishable from
the best of many random strategies. Live's own value comes from it being a simple, pre-registered rule, not from DSR.

## Last 12 months (2025-12-01 → 2026-11-27)

| Candidate | Trades | Win % | Net $ | Max DD $ | PF | Sharpe | DSR |
|---|---|---|---|---|---|---|---|
| Live (published costs) | 88 | 65.9 | +657 | -172 | 2.61 | 1.63 | 0.089 |
| Live (liquidity costs) | 88 | 65.9 | +652 | -173 | 2.59 | 1.62 | 0.087 |
| E fixed A&L (PCA3, W=420, 1.25/0.5) | 244 | 41.8 | -2,308 | -2,347 | 0.55 | -3.05 | 0.0 |
| E nested walk-forward | 142 | 50.7 | -1,344 | -1,418 | 0.48 | -2.85 | 0.0 |
| E nested + ML gate 0.50 | 145 | 49.7 | -1,321 | -1,346 | 0.49 | -2.91 | 0.0 |
| E nested + ML gate 0.55 | 120 | 52.5 | -1,521 | -1,601 | 0.38 | -3.4 | 0.0 |
| E nested + ML gate 0.60 | 99 | 57.6 | -688 | -745 | 0.56 | -1.5 | 0.0 |
| E nested + ML sizer | 144 | 50.0 | -1,426 | -1,503 | 0.48 | -2.94 | 0.0 |
| GGR distance top-20 | 42 | 64.3 | +924 | -816 | 1.88 | 0.83 | 0.023 |
| GGR distance top-10 | 55 | 70.9 | +77 | -1,196 | 1.15 | 0.1 | 0.003 |
| Live + earnings blackout (-1/+1) | 83 | 67.5 | +698 | -167 | 2.79 | 1.89 | 0.152 |
| Live + earnings blackout (-2/+3 sessions) | 81 | 61.7 | +489 | -196 | 2.07 | 1.31 | 0.054 |
| Live + liquidity gate (15 bp) | 88 | 65.9 | +652 | -173 | 2.59 | 1.62 | 0.087 |
| Live + calm-vol regime | 53 | 67.9 | +360 | -173 | 2.52 | 1.1 | 0.027 |
| E best in hindsight (QQQ W=420 z_in 1.5 z_out 0.5 bond+earn) — not a valid OOS result | 71 | 74.6 | +281 | -286 | 1.34 | 0.84 | 0.025 |

## Why E fails (diagnostics)

- **Before costs**, the A&L residual book makes +$223 (QQQ factor) or −$1,392 (PCA3, QQQ hedge) over 29 months on
  ~650 trades: no gross edge. At ~$1.6 of cost per trade it is negative after costs.
- In-sample Sharpe of the fold picks is high (0.6–5.7 annualised) and OOS is negative. That is the overfitting / decay
  pattern the deflated Sharpe is designed to catch.
- The cost-aware filter never binds (σ_eq ≈ 5% of residual return, much larger than costs), so it changed nothing.
  The Bertram band also did not help: it maximises return per unit time, which is not the bottleneck.
- The earnings blackout is the only overlay that helped E (QQQ factor: 57.7% win, −$491) and Live.

### One-factor changes to the fixed A&L setting (all OOS)

| Change vs fixed A&L | Trades | Win % | Net $ | Max DD $ | Sharpe |
|---|---|---|---|---|---|
| (fixed A&L: PCA3, W=420, z 1.25/0.5) | 672 | 50.4 | -2,397 | -2,492 | -1.41 |
| factor QQQ | 637 | 55.3 | -1,046 | -1,586 | -0.59 |
| factor QQQ+SMH | 646 | 53.9 | -1,526 | -1,760 | -0.89 |
| W=280 | 1027 | 53.7 | -2,486 | -3,163 | -1.46 |
| z_in 1.5 | 671 | 51.7 | -2,004 | -2,357 | -1.2 |
| z_in 2.0 | 689 | 52.5 | -1,543 | -2,216 | -0.92 |
| z_out 0.75 | 900 | 53.7 | -1,999 | -2,481 | -1.22 |
| bond filter | 383 | 51.7 | -1,215 | -1,330 | -1.07 |
| calm filter | 531 | 51.4 | -2,898 | -2,923 | -1.9 |
| earnings filter | 626 | 54.0 | -2,285 | -2,419 | -1.36 |
| QQQ + earnings filter | 605 | 57.7 | -491 | -1,162 | -0.28 |
| cost-aware 2x | 672 | 50.4 | -2,397 | -2,492 | -1.41 |
| Bertram band | 675 | 50.7 | -2,482 | -2,658 | -1.46 |

### ML meta-label diagnostics (out of sample, per fold, on E's unconstrained candidate trades)

| Fold | Train trades | Train win rate | OOS candidates | OOS win rate | OOS AUC |
|---|---|---|---|---|---|
| 0 | 197 | 0.538 | 325 | 0.557 | 0.509 |
| 1 | 145 | 0.593 | 155 | 0.529 | 0.449 |
| 2 | 1036 | 0.542 | 385 | 0.535 | 0.487 |
| 3 | 1313 | 0.528 | 355 | 0.479 | 0.491 |
| 4 | 1646 | 0.524 | 390 | 0.479 | 0.542 |
| 5 | 1289 | 0.542 | 358 | 0.581 | 0.529 |
| 6 | 2573 | 0.527 | 429 | 0.531 | 0.526 |
| 9 | 1510 | 0.564 | 160 | 0.506 | 0.557 |

### Nested picks per fold (data before the fold only)

- 2024-07-01: PCA3 W=420 Bertram z_out 0.75 earn (training Sharpe 5.68)
- 2024-10-01: QQQ W=280 z_in 2.0 z_out 0.5 bond (training Sharpe 2.51)
- 2025-01-02: PCA3 W=420 Bertram z_out 0.75 none (training Sharpe 1.44)
- 2025-04-01: PCA3 W=420 z_in 1.25 z_out 0.75 none cost>=2x (training Sharpe 1.53)
- 2025-07-01: PCA3 W=420 z_in 1.25 z_out 0.75 none cost>=2x (training Sharpe 1.4)
- 2025-10-01: PCA3 W=420 Bertram z_out 0.75 bond (training Sharpe 1.11)
- 2026-01-02: PCA3 W=420 Bertram z_out 0.75 none (training Sharpe 1.0)
- 2026-04-01: PCA3 W=420 Bertram z_out 0.75 bond+earn (training Sharpe 0.66)
- 2026-07-01: PCA3 W=420 Bertram z_out 0.75 bond+earn (training Sharpe 0.6)
- 2026-10-01: PCA3 W=420 Bertram z_out 0.75 bond+earn (training Sharpe 0.57)

## What is live

The residual / PCA book was not added. After review, the **±1-session earnings blackout on Live** was adopted as
**paper shadow book E** (`E: Live + earnings skip` in `config/statarb_shadow.json`): same rules and universe as Live
(it follows `scanner.live_entries`, so while Live is core-17 only, E is too), no new entries from 1 session before to
1 session after either stock leg's earnings. Open positions are not force-closed. The calendar is the public Nasdaq
earnings calendar (yfinance fallback), cached for the NY day; if it is unavailable E fails open and the card shows
the status. Live, A, B, C and D are unchanged. The weekly Actions retrain is unchanged (E is not a training source).


## Caveats

- The liquidity snapshot is a single moment (US session, 2026-12-01 ~20:25 UTC). Real impact varies by hour.
- Exchange closes stand in for HL perp marks before HIP-3 listing. Funding is a flat rate, not history.
- PCA signals are hedged with QQQ only, so E keeps some sector/style exposure. A fully neutral eigenportfolio hedge
  needs many legs per trade, which is not practical at these costs.
- The ML layer has only ~150–2,600 training trades per fold; more live data will not fix a ~0.5 AUC by itself.

## References

- Avellaneda, M. & Lee, J.-H. (2010). Statistical arbitrage in the US equities market. *Quantitative Finance* 10(7), 761–782.
- Gatev, E., Goetzmann, W. N. & Rouwenhorst, K. G. (2006). Pairs trading: performance of a relative-value arbitrage rule. *Review of Financial Studies* 19(3), 797–827.
- Do, B. & Faff, R. (2010). Does simple pairs trading still work? *Financial Analysts Journal* 66(4), 83–95.
- Krauss, C. (2017). Statistical arbitrage pairs trading strategies: review and outlook. *Journal of Economic Surveys* 31(2), 513–545.
- Bertram, W. K. (2010). Analytic solutions for optimal statistical arbitrage trading. *Physica A* 389(11), 2234–2243.
- López de Prado, M. (2018). *Advances in Financial Machine Learning*. Wiley (triple barrier and meta-labeling ch. 3, purged CV ch. 7).
- Bailey, D. H. & López de Prado, M. (2014). The deflated Sharpe ratio. *Journal of Portfolio Management* 40(5), 94–107.

_Generated by `python research/statarb_institutional.py` in 40.9s. Paper only._
