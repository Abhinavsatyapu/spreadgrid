# Stat-arb mid-frequency backtest

Paper research only. Same costs as the live hourly rule (taker 4.5 bp + 3 bp slip per leg per side, funding 6.5%/3% year, next-bar fills, max 8 open pairs, $150 stop). Universes: the core 17 QQQ pairs, and core + the research scanner (same `statarb_scan.RULES` as the published 1-year study).

## Window

- Mid-frequency data is yfinance 5m / 15m / 30m, `2026-09-08 13:30:00+00:00` → last complete session `2026-11-30 20:30:00+00:00` (4561 5m bars). Yahoo only serves ~60 trading days of these intervals.
- Hyperliquid `candleSnapshot` returns at most 5,000 candles: **~17 days of 5m**, ~52 days of 15m, ~104 days of 30m, ~208 days of 1h. That is shorter than yfinance for 5m, so a live 5m book could not be warmed from HL candles alone.
- The hourly live rule is scored on **the same common trade window**: `2026-10-08 13:30:00+00:00` → `2026-11-30 20:30:00+00:00`. Scaled Kalman W=140h and z L=70h need ~21 sessions of mid-freq bars; all variants including hourly are scored from this common trade start to 2026-11-30.
- Half-life for the time stop is the hourly 450-bar estimator (the mid-freq history is shorter than 450 hours), mapped onto mid-freq bars.
- DSR uses n_trials = 36126 (prior published research 35654 + every mid-freq grid / variant evaluated here).

Adoption (out of sample, this window): win rate ≥ hourly, max drawdown no worse, net at least 90% of hourly (or not more than $25 worse if hourly net is ≤ 0). At least 8 trades and 10 sessions.

## core17

| Variant | Trades | Win % | Net $ | Max DD $ | PF | Avg win | Avg loss | Fees $ | Sharpe | DSR | Vs hourly |
| --- | ---: | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| hourly live | 51 | 58.8 | +514.81 | -115.52 | 2.79 | +26.77 | -13.73 | +71.83 | 4.18 | 0.03 |  |
| hourly A-stops | 49 | 61.2 | +576.06 | -108.51 | 3.51 | +26.87 | -12.10 | +69.13 | 4.85 | 0.04 | pass |
| 30m scaled | 57 | 64.9 | +557.35 | -106.88 | 3.15 | +22.08 | -12.99 | +80.49 | 4.93 | 0.08 | pass |
| 30m scaled + A-stops | 50 | 66.0 | +559.76 | -96.31 | 3.57 | +23.55 | -12.79 | +70.83 | 6.04 | 0.14 | pass |
| 30m retuned nested (live stops) | 51 | 52.9 | -23.60 | -283.36 | 0.78 | +17.83 | -25.62 | +72.36 | -0.25 | 0.00 | win rate 52.9 < hourly 58.8 |
| 30m retuned nested (A-stops) | 37 | 62.2 | -12.79 | -343.28 | 1.24 | +19.42 | -25.64 | +55.30 | -0.14 | 0.00 | max DD -343.28 worse than hourly -115.52 |
| 15m scaled | 68 | 55.9 | +327.67 | -110.87 | 1.76 | +20.01 | -14.42 | +96.22 | 3.84 | 0.04 | win rate 55.9 < hourly 58.8 |
| 15m scaled + A-stops | 54 | 70.4 | +600.61 | -100.88 | 3.91 | +21.23 | -12.88 | +76.77 | 5.63 | 0.11 | pass |
| 15m retuned nested (live stops) | 82 | 64.6 | +241.42 | -148.73 | 1.66 | +15.84 | -17.42 | +117.67 | 3.25 | 0.03 | max DD -148.73 worse than hourly -115.52 |
| 15m retuned nested (A-stops) | 60 | 68.3 | +236.89 | -272.62 | 1.79 | +16.46 | -19.87 | +83.64 | 2.32 | 0.01 | max DD -272.62 worse than hourly -115.52 |
| 5m scaled | 95 | 54.7 | +115.75 | -182.80 | 1.20 | +13.62 | -13.78 | +138.57 | 1.60 | 0.01 | win rate 54.7 < hourly 58.8 |
| 5m scaled + A-stops | 73 | 60.3 | +336.50 | -155.62 | 1.81 | +17.08 | -14.31 | +105.96 | 4.13 | 0.04 | max DD -155.62 worse than hourly -115.52 |
| 5m retuned nested (live stops) | 90 | 52.2 | -30.54 | -381.48 | 1.05 | +16.53 | -17.16 | +133.70 | -0.37 | 0.00 | win rate 52.2 < hourly 58.8 |
| 5m retuned nested (A-stops) | 67 | 58.2 | +169.33 | -347.83 | 1.25 | +20.37 | -22.70 | +104.05 | 1.82 | 0.01 | win rate 58.2 < hourly 58.8 |
| intrabar persist 5m | 51 | 52.9 | +170.35 | -203.38 | 1.45 | +20.33 | -15.77 | +70.59 | 2.68 | 0.02 | win rate 52.9 < hourly 58.8 |
| intrabar persist 5m + A-stops | 45 | 48.9 | +196.72 | -199.71 | 1.56 | +24.87 | -15.24 | +62.61 | 2.33 | 0.01 | win rate 48.9 < hourly 58.8 |
| intrabar persist 15m | 49 | 55.1 | +89.39 | -193.54 | 1.23 | +17.45 | -17.35 | +68.02 | 1.62 | 0.01 | win rate 55.1 < hourly 58.8 |
| intrabar persist 15m + A-stops | 44 | 52.3 | +152.76 | -193.90 | 1.45 | +21.52 | -16.29 | +61.16 | 1.93 | 0.01 | win rate 52.3 < hourly 58.8 |
| intrabar persist 30m | 49 | 51.0 | +106.27 | -180.65 | 1.30 | +18.47 | -14.81 | +68.02 | 1.99 | 0.01 | win rate 51.0 < hourly 58.8 |
| intrabar persist 30m + A-stops | 44 | 50.0 | +36.45 | -249.19 | 1.09 | +20.65 | -18.99 | +60.31 | 0.43 | 0.00 | win rate 50.0 < hourly 58.8 |

Passes adoption: **hourly A-stops, 30m scaled, 30m scaled + A-stops, 15m scaled + A-stops.**

Nested picks — 30m retuned nested (live stops):

- fold 0: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-08 → 2026-10-09
- fold 1: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-12 → 2026-10-16
- fold 2: L=70h, z_in=2.0, z_out=0.5 (start_fallback)  2026-10-19 → 2026-10-23
- fold 3: L=140h, z_in=1.5, z_out=1.0 (is_sharpe=0.57)  2026-10-26 → 2026-10-30
- fold 4: L=140h, z_in=1.5, z_out=0.5 (is_sharpe=0.58)  2026-11-02 → 2026-11-06
- fold 5: L=105h, z_in=1.5, z_out=0.0 (is_sharpe=0.42)  2026-11-09 → 2026-11-13
- fold 6: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.39)  2026-11-16 → 2026-11-20
- fold 7: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.41)  2026-11-23 → 2026-11-27
- fold 8: L=70h, z_in=2.5, z_out=0.5 (is_sharpe=0.36)  2026-11-30 → 2026-11-30

Nested picks — 30m retuned nested (A-stops):

- fold 0: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-08 → 2026-10-09
- fold 1: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-12 → 2026-10-16
- fold 2: L=70h, z_in=2.0, z_out=0.5 (start_fallback)  2026-10-19 → 2026-10-23
- fold 3: L=140h, z_in=1.5, z_out=1.0 (is_sharpe=0.57)  2026-10-26 → 2026-10-30
- fold 4: L=140h, z_in=1.5, z_out=0.5 (is_sharpe=0.57)  2026-11-02 → 2026-11-06
- fold 5: L=105h, z_in=1.5, z_out=0.0 (is_sharpe=0.45)  2026-11-09 → 2026-11-13
- fold 6: L=70h, z_in=2.5, z_out=0.5 (is_sharpe=0.36)  2026-11-16 → 2026-11-20
- fold 7: L=70h, z_in=2.5, z_out=0.5 (is_sharpe=0.40)  2026-11-23 → 2026-11-27
- fold 8: L=70h, z_in=2.5, z_out=0.5 (is_sharpe=0.45)  2026-11-30 → 2026-11-30

Nested picks — 15m retuned nested (live stops):

- fold 0: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-08 → 2026-10-09
- fold 1: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-12 → 2026-10-16
- fold 2: L=70h, z_in=2.0, z_out=0.5 (start_fallback)  2026-10-19 → 2026-10-23
- fold 3: L=70h, z_in=1.5, z_out=1.0 (is_sharpe=0.42)  2026-10-26 → 2026-10-30
- fold 4: L=140h, z_in=1.5, z_out=1.0 (is_sharpe=0.53)  2026-11-02 → 2026-11-06
- fold 5: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.45)  2026-11-09 → 2026-11-13
- fold 6: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.41)  2026-11-16 → 2026-11-20
- fold 7: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.48)  2026-11-23 → 2026-11-27
- fold 8: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.46)  2026-11-30 → 2026-11-30

Nested picks — 15m retuned nested (A-stops):

- fold 0: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-08 → 2026-10-09
- fold 1: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-12 → 2026-10-16
- fold 2: L=70h, z_in=2.0, z_out=0.5 (start_fallback)  2026-10-19 → 2026-10-23
- fold 3: L=70h, z_in=1.5, z_out=1.0 (is_sharpe=0.42)  2026-10-26 → 2026-10-30
- fold 4: L=140h, z_in=1.5, z_out=1.0 (is_sharpe=0.53)  2026-11-02 → 2026-11-06
- fold 5: L=105h, z_in=1.5, z_out=0.0 (is_sharpe=0.44)  2026-11-09 → 2026-11-13
- fold 6: L=70h, z_in=2.5, z_out=1.0 (is_sharpe=0.36)  2026-11-16 → 2026-11-20
- fold 7: L=70h, z_in=2.5, z_out=1.0 (is_sharpe=0.43)  2026-11-23 → 2026-11-27
- fold 8: L=70h, z_in=2.5, z_out=1.0 (is_sharpe=0.48)  2026-11-30 → 2026-11-30

Nested picks — 5m retuned nested (live stops):

- fold 0: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-08 → 2026-10-09
- fold 1: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-12 → 2026-10-16
- fold 2: L=70h, z_in=2.0, z_out=0.5 (start_fallback)  2026-10-19 → 2026-10-23
- fold 3: L=70h, z_in=1.5, z_out=0.5 (is_sharpe=0.42)  2026-10-26 → 2026-10-30
- fold 4: L=105h, z_in=2.0, z_out=0.0 (is_sharpe=0.47)  2026-11-02 → 2026-11-06
- fold 5: L=105h, z_in=2.5, z_out=1.0 (is_sharpe=0.31)  2026-11-09 → 2026-11-13
- fold 6: L=105h, z_in=1.5, z_out=0.0 (is_sharpe=0.21)  2026-11-16 → 2026-11-20
- fold 7: L=105h, z_in=1.5, z_out=0.0 (is_sharpe=0.25)  2026-11-23 → 2026-11-27
- fold 8: L=105h, z_in=2.5, z_out=0.0 (is_sharpe=0.29)  2026-11-30 → 2026-11-30

Nested picks — 5m retuned nested (A-stops):

- fold 0: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-08 → 2026-10-09
- fold 1: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-12 → 2026-10-16
- fold 2: L=70h, z_in=2.0, z_out=0.5 (start_fallback)  2026-10-19 → 2026-10-23
- fold 3: L=70h, z_in=1.5, z_out=0.5 (is_sharpe=0.40)  2026-10-26 → 2026-10-30
- fold 4: L=140h, z_in=1.5, z_out=0.0 (is_sharpe=0.56)  2026-11-02 → 2026-11-06
- fold 5: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.31)  2026-11-09 → 2026-11-13
- fold 6: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.21)  2026-11-16 → 2026-11-20
- fold 7: L=70h, z_in=2.5, z_out=0.5 (is_sharpe=0.27)  2026-11-23 → 2026-11-27
- fold 8: L=70h, z_in=2.5, z_out=0.5 (is_sharpe=0.34)  2026-11-30 → 2026-11-30

## core+scan

| Variant | Trades | Win % | Net $ | Max DD $ | PF | Avg win | Avg loss | Fees $ | Sharpe | DSR | Vs hourly |
| --- | ---: | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| hourly live | 49 | 63.3 | +482.31 | -115.71 | 2.84 | +24.03 | -14.60 | +69.14 | 4.08 | 0.03 |  |
| hourly A-stops | 48 | 66.7 | +562.67 | -107.40 | 3.36 | +25.02 | -14.88 | +68.15 | 4.83 | 0.06 | pass |
| 30m scaled | 60 | 65.0 | +707.40 | -132.95 | 3.67 | +24.93 | -12.61 | +87.08 | 5.88 | 0.17 | max DD -132.95 worse than hourly -115.71 |
| 30m scaled + A-stops | 51 | 68.6 | +741.74 | -99.75 | 4.26 | +27.69 | -14.22 | +74.14 | 6.64 | 0.20 | pass |
| 30m retuned nested (live stops) | 57 | 56.1 | +284.39 | -230.45 | 1.20 | +20.57 | -21.98 | +85.62 | 2.35 | 0.01 | win rate 56.1 < hourly 63.3 |
| 30m retuned nested (A-stops) | 46 | 67.4 | +68.51 | -251.61 | 1.68 | +19.02 | -23.34 | +69.60 | 0.72 | 0.00 | max DD -251.61 worse than hourly -115.71 |
| 15m scaled | 69 | 56.5 | +533.23 | -113.18 | 2.45 | +23.08 | -12.23 | +99.36 | 5.01 | 0.08 | win rate 56.5 < hourly 63.3 |
| 15m scaled + A-stops | 57 | 66.7 | +775.93 | -110.82 | 4.32 | +26.57 | -12.31 | +81.94 | 6.15 | 0.18 | pass |
| 15m retuned nested (live stops) | 89 | 64.0 | +320.61 | -164.40 | 1.55 | +17.85 | -20.53 | +129.53 | 3.47 | 0.03 | max DD -164.4 worse than hourly -115.71 |
| 15m retuned nested (A-stops) | 73 | 67.1 | +340.45 | -259.08 | 1.83 | +16.66 | -18.55 | +103.20 | 2.84 | 0.02 | max DD -259.08 worse than hourly -115.71 |
| 5m scaled | 100 | 57.0 | +286.36 | -210.98 | 1.44 | +16.42 | -15.11 | +148.13 | 2.96 | 0.02 | win rate 57.0 < hourly 63.3 |
| 5m scaled + A-stops | 76 | 60.5 | +506.85 | -117.69 | 2.11 | +20.90 | -15.15 | +110.53 | 5.37 | 0.11 | win rate 60.5 < hourly 63.3 |
| 5m retuned nested (live stops) | 100 | 54.0 | -37.26 | -354.18 | 1.08 | +16.63 | -18.12 | +150.11 | -0.40 | 0.00 | win rate 54.0 < hourly 63.3 |
| 5m retuned nested (A-stops) | 76 | 56.6 | +22.43 | -405.97 | 1.15 | +18.98 | -21.48 | +114.80 | 0.23 | 0.00 | win rate 56.6 < hourly 63.3 |
| intrabar persist 5m | 55 | 50.9 | +168.90 | -261.81 | 1.37 | +22.17 | -16.74 | +77.51 | 2.06 | 0.01 | win rate 50.9 < hourly 63.3 |
| intrabar persist 5m + A-stops | 46 | 52.2 | +267.46 | -213.91 | 1.91 | +23.37 | -13.34 | +64.45 | 2.88 | 0.01 | win rate 52.2 < hourly 63.3 |
| intrabar persist 15m | 53 | 54.7 | +124.67 | -237.81 | 1.28 | +19.50 | -18.37 | +75.33 | 1.94 | 0.01 | win rate 54.7 < hourly 63.3 |
| intrabar persist 15m + A-stops | 45 | 46.7 | +147.88 | -236.90 | 1.48 | +21.80 | -12.92 | +62.44 | 1.56 | 0.01 | win rate 46.7 < hourly 63.3 |
| intrabar persist 30m | 51 | 52.9 | +72.83 | -271.58 | 1.18 | +17.71 | -16.89 | +72.12 | 1.15 | 0.00 | win rate 52.9 < hourly 63.3 |
| intrabar persist 30m + A-stops | 45 | 48.9 | +38.89 | -306.14 | 1.09 | +21.63 | -19.00 | +62.71 | 0.42 | 0.00 | win rate 48.9 < hourly 63.3 |

Passes adoption: **hourly A-stops, 30m scaled + A-stops, 15m scaled + A-stops.**

Nested picks — 30m retuned nested (live stops):

- fold 0: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-08 → 2026-10-09
- fold 1: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-12 → 2026-10-16
- fold 2: L=70h, z_in=2.0, z_out=0.5 (start_fallback)  2026-10-19 → 2026-10-23
- fold 3: L=140h, z_in=1.5, z_out=1.0 (is_sharpe=0.56)  2026-10-26 → 2026-10-30
- fold 4: L=140h, z_in=1.5, z_out=1.0 (is_sharpe=0.58)  2026-11-02 → 2026-11-06
- fold 5: L=70h, z_in=2.0, z_out=0.5 (is_sharpe=0.40)  2026-11-09 → 2026-11-13
- fold 6: L=70h, z_in=2.0, z_out=0.5 (is_sharpe=0.41)  2026-11-16 → 2026-11-20
- fold 7: L=70h, z_in=2.0, z_out=0.5 (is_sharpe=0.44)  2026-11-23 → 2026-11-27
- fold 8: L=70h, z_in=2.0, z_out=0.5 (is_sharpe=0.38)  2026-11-30 → 2026-11-30

Nested picks — 30m retuned nested (A-stops):

- fold 0: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-08 → 2026-10-09
- fold 1: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-12 → 2026-10-16
- fold 2: L=70h, z_in=2.0, z_out=0.5 (start_fallback)  2026-10-19 → 2026-10-23
- fold 3: L=140h, z_in=1.5, z_out=1.0 (is_sharpe=0.56)  2026-10-26 → 2026-10-30
- fold 4: L=140h, z_in=1.5, z_out=1.0 (is_sharpe=0.57)  2026-11-02 → 2026-11-06
- fold 5: L=70h, z_in=2.5, z_out=0.0 (is_sharpe=0.45)  2026-11-09 → 2026-11-13
- fold 6: L=70h, z_in=2.5, z_out=0.5 (is_sharpe=0.43)  2026-11-16 → 2026-11-20
- fold 7: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.40)  2026-11-23 → 2026-11-27
- fold 8: L=70h, z_in=2.5, z_out=0.5 (is_sharpe=0.46)  2026-11-30 → 2026-11-30

Nested picks — 15m retuned nested (live stops):

- fold 0: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-08 → 2026-10-09
- fold 1: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-12 → 2026-10-16
- fold 2: L=70h, z_in=2.0, z_out=0.5 (start_fallback)  2026-10-19 → 2026-10-23
- fold 3: L=70h, z_in=1.5, z_out=1.0 (is_sharpe=0.40)  2026-10-26 → 2026-10-30
- fold 4: L=140h, z_in=1.5, z_out=1.0 (is_sharpe=0.52)  2026-11-02 → 2026-11-06
- fold 5: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.49)  2026-11-09 → 2026-11-13
- fold 6: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.39)  2026-11-16 → 2026-11-20
- fold 7: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.46)  2026-11-23 → 2026-11-27
- fold 8: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.44)  2026-11-30 → 2026-11-30

Nested picks — 15m retuned nested (A-stops):

- fold 0: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-08 → 2026-10-09
- fold 1: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-12 → 2026-10-16
- fold 2: L=70h, z_in=2.0, z_out=0.5 (start_fallback)  2026-10-19 → 2026-10-23
- fold 3: L=70h, z_in=1.5, z_out=1.0 (is_sharpe=0.40)  2026-10-26 → 2026-10-30
- fold 4: L=140h, z_in=1.5, z_out=1.0 (is_sharpe=0.52)  2026-11-02 → 2026-11-06
- fold 5: L=105h, z_in=1.5, z_out=0.0 (is_sharpe=0.44)  2026-11-09 → 2026-11-13
- fold 6: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.40)  2026-11-16 → 2026-11-20
- fold 7: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.47)  2026-11-23 → 2026-11-27
- fold 8: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.50)  2026-11-30 → 2026-11-30

Nested picks — 5m retuned nested (live stops):

- fold 0: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-08 → 2026-10-09
- fold 1: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-12 → 2026-10-16
- fold 2: L=70h, z_in=2.0, z_out=0.5 (start_fallback)  2026-10-19 → 2026-10-23
- fold 3: L=70h, z_in=1.5, z_out=0.5 (is_sharpe=0.44)  2026-10-26 → 2026-10-30
- fold 4: L=105h, z_in=2.0, z_out=0.0 (is_sharpe=0.50)  2026-11-02 → 2026-11-06
- fold 5: L=105h, z_in=2.5, z_out=0.0 (is_sharpe=0.38)  2026-11-09 → 2026-11-13
- fold 6: L=105h, z_in=1.5, z_out=0.5 (is_sharpe=0.16)  2026-11-16 → 2026-11-20
- fold 7: L=105h, z_in=1.5, z_out=0.5 (is_sharpe=0.14)  2026-11-23 → 2026-11-27
- fold 8: L=105h, z_in=1.5, z_out=1.0 (is_sharpe=0.22)  2026-11-30 → 2026-11-30

Nested picks — 5m retuned nested (A-stops):

- fold 0: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-08 → 2026-10-09
- fold 1: L=70h, z_in=2.0, z_out=0.5 (holdout_start)  2026-10-12 → 2026-10-16
- fold 2: L=70h, z_in=2.0, z_out=0.5 (start_fallback)  2026-10-19 → 2026-10-23
- fold 3: L=70h, z_in=1.5, z_out=0.5 (is_sharpe=0.41)  2026-10-26 → 2026-10-30
- fold 4: L=105h, z_in=2.0, z_out=0.0 (is_sharpe=0.49)  2026-11-02 → 2026-11-06
- fold 5: L=70h, z_in=2.5, z_out=1.0 (is_sharpe=0.34)  2026-11-09 → 2026-11-13
- fold 6: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.25)  2026-11-16 → 2026-11-20
- fold 7: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.31)  2026-11-23 → 2026-11-27
- fold 8: L=70h, z_in=2.0, z_out=1.0 (is_sharpe=0.33)  2026-11-30 → 2026-11-30

## Decision

Variants that pass the adoption criteria on **both** universes (hourly A-stops is already paper book A, not a new frequency):

| Variant | core+scan win % / net / max DD | core17 win % / net / max DD |
| --- | --- | --- |
| hourly live (baseline) | 63.3 / +$482 / −$116 | 58.8 / +$515 / −$116 |
| hourly A-stops (existing book A) | 66.7 / +$563 / −$107 | 61.2 / +$576 / −$109 |
| **30m scaled + A-stops** | **68.6 / +$742 / −$100** | **66.0 / +$560 / −$96** |
| 15m scaled + A-stops | 66.7 / +$776 / −$111 | 70.4 / +$601 / −$101 |

**Paper book C is 30m scaled + A-stops** (z_in 2, z_out 0.5, z_stop 5, time stop 6× half-life, L=140 30m bars / Kalman W=280, bond window 280). On the live engine's universe (core+scan) it has the highest mid-frequency win rate and the best max DD, with net well above the 90% floor. 15m + A-stops also passes (higher net, and 70.4% win rate on core17) but loses slightly on core+scan win rate and drawdown, and Hyperliquid only keeps ~52 days of 15m candles vs ~104 days of 30m (enough to warm C from public candles).

5m bars, all nested retunes, and the hourly-intrabar persistence variants fail: they lose win rate, worsen drawdown, or both. Nested selection over 37 sessions is too short and was unstable (often fell back or picked a worse L / z).

DSR is 0.14–0.20 even for the passers: n_trials = 36,126 and the window is only 37 sessions in a strong two-month stretch (Oct–Nov 2026). That is why C is an additive paper book, not a replacement of the live hourly rule.

The live book is unchanged.

_Generated in 10.9s. Paper only._
