# Statistical arbitrage: QQQ vs high-beta tickers (paper research, no edge claimed unless stated)

Generated 2026-11-30 19:44 IST by `research/statarb_search.py`. Paper only: no orders, no keys.

## Verdict

**No pair and no portfolio clears the edge bar** (strict DSR >= 0.95 with >= 30 OOS trades and >= 20 OOS days).

## Data caveats

* 60m / 5m / daily are exchange stock prices (yfinance, US hours) standing in for the Hyperliquid perps; 1000T_long is 1000-trade bars rebuilt from Hyperliquid 15m candle trade counts (no public trade tape). The live recorded tape (data/ticks/live) covers about one day so far, too short for the 20-day bar.
* At 1 share each, the dollar exposure of each leg is the share price: a $100 ticker against a ~$650 QQQ share means the QQQ leg dominates the P&L. 'beta x price - QQQ' > 0 means the 1:1 pair is net long beta on a long-spread trade.

## Rules tested

* Spread `s = log(ticker) - beta_t * log(QQQ)`; `beta_t` = rolling OLS of log returns over W bars, or a Kalman random-walk beta with ~W-bar memory. `z = (s - mean_L) / std_L`, with the window re-computed using today's beta (no fake jumps when beta moves).
* **Entry**: z <= -z_in -> long spread (long 1 ticker, short 1 QQQ); z >= +z_in -> short spread (short 1 ticker, long 1 QQQ). Optional bond filter: entries only while the rolling QQQ-TLT return correlation is negative (TLT is never traded).
* **Exit**: spread back (long exits at z >= -z_out, short at z <= +z_out); **stop** at |z| >= z_stop (no re-entry until |z| < z_in); **time stop** at 3 x the in-sample OU half-life (clipped to [3, 4L] bars); flat at the end of every test window.
* Fills: decided on a bar's close, filled at the NEXT bar's close, taker on both legs.
* Costs per leg per side: 4.5 bp taker + 3.0 bp slippage; funding: longs pay 6.5%/yr, shorts receive 3.0%/yr.
* Grid: z_in [1.5, 2.0, 2.5], z_out [0.0, 0.5], z_stop [3.0, 4.0], beta ['ols', 'kalman'], bond filter [False, True], L per dataset {'daily': [10, 20, 40], '60m': [35, 70, 140], '5m': [78, 234, 390], '1000T_long': [48, 96, 192]}, W {'daily': 60, '60m': 140, '5m': 780, '1000T_long': 192}.
* Walk-forward: each fold, every pair trades the variant with the best in-sample Sharpe (>= 5 IS trades, all data before the fold). **filtered** = only folds where the recent IS window shows Engle-Granger p <= 0.10 and half-life within limits; **all** = no cointegration filter. **pooled rule** = one variant per dataset picked once on pre-OOS data across all pairs, then run untouched over the whole OOS span.
* DSR strict deflates by variants x 2 families x pairs x 4 datasets; lenient by that pair's variants x 2 families.
* Sizing: 1 ticker share vs 1 QQQ share (your standing rule). Beta-neutral sizing (ticker notional = 1 QQQ share, QQQ shares = beta) is a side comparison only.

## Pairs

| ticker | Hyperliquid coin | daily beta (252d) | corr | median trades / 15m |
|---|---|---|---|---|
| MU | xyz:MU | 2.76 | 0.76 | 595.50 |
| AMD | xyz:AMD | 2.56 | 0.79 | 226.00 |
| SNDK | xyz:SNDK | 3.34 | 0.66 | 700.00 |
| DELL | xyz:DELL | 1.99 | 0.57 | 41.00 |
| LITE | xyz:LITE | 2.58 | 0.60 | 53.00 |
| NVDA | xyz:NVDA | 1.57 | 0.73 | 622.00 |
| AVGO | xyz:AVGO | 1.51 | 0.72 | 24.00 |
| WDC | xyz:WDC | 2.40 | 0.67 | 35.00 |
| CRWV | xyz:CRWV | 2.58 | 0.60 | 133.00 |
| STX | para:STX | 2.14 | 0.64 | 0.00 |
| AAOI | xyz:AAOI | 3.33 | 0.55 | 34.00 |
| IREN | xyz:IREN | 3.05 | 0.65 | 50.00 |
| NBIS | xyz:NBIS | 3.01 | 0.62 | 220.00 |
| BE | xyz:BE | 2.98 | 0.64 | 43.00 |
| MRVL | xyz:MRVL | 2.68 | 0.72 | 116.00 |
| ARM | xyz:ARM | 2.64 | 0.72 | 31.00 |
| INTC | xyz:INTC | 2.57 | 0.70 | 308.00 |
| RKLB | xyz:RKLB | 2.35 | 0.60 | 38.00 |

STX (para:STX) shows no trades in the Hyperliquid 15m candle file: thin, kept only because you listed it.

## Bonds vs QQQ (analysis only)

Daily QQQ-TLT return correlation since 2010: -0.25; last 63 days: -0.16.

By year: 2010: -0.53, 2011: -0.62, 2012: -0.56, 2013: -0.2, 2014: -0.41, 2015: -0.33, 2016: -0.29, 2017: -0.16, 2018: -0.23, 2019: -0.41, 2020: -0.42, 2021: 0.07, 2022: 0.08, 2023: 0.15, 2024: 0.01, 2025: 0.04, 2026: 0.1

Bonds were a reliable opposite of QQQ until 2020; from 2021 the correlation has been around zero to positive.

## 60m: 2024-01-02 to 2026-11-27, out-of-sample from 2024-07-01 (10 folds)

### Analysis

| ticker | beta (full) | beta now (OLS) | beta now (Kalman) | corr | coint p (full) | coint p (recent) | % windows coint | half-life bars | half-life h | Hurst | beta x price - QQQ ($, 1:1) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| MU | 2.16 | 2.56 | 2.50 | 0.69 | 0.652 | 0.179 | 2.40 | 19.60 | 19.60 | 0.34 | 991.04 |
| AMD | 2.01 | 2.35 | 2.56 | 0.68 | 0.823 | 0.445 | 4.80 | 42.60 | 42.60 | 0.44 | 336.73 |
| SNDK | 2.58 | 3.10 | 2.98 | 0.60 | 0.631 | 0.328 | 4.20 | 26.00 | 26.00 | 0.31 | -389.25 |
| DELL | 1.84 | 2.73 | 2.76 | 0.58 | 0.803 | 0.329 | 4.80 | 27.50 | 27.50 | 0.42 | 214.23 |
| LITE | 2.18 | 2.77 | 2.83 | 0.58 | 0.178 | 0.04 | 7.10 | 13.40 | 13.40 | 0.28 | 744.40 |
| NVDA | 1.78 | 2.28 | 1.59 | 0.75 | 0.013 | 0.358 | 9.50 | 27.70 | 27.70 | 0.39 | -307.14 |
| AVGO | 1.64 | 1.35 | 1.55 | 0.69 | 0.277 | 0.105 | 11.90 | 23.10 | 23.10 | 0.32 | -225.77 |
| WDC | 1.90 | 2.37 | 2.35 | 0.62 | 0.409 | 0.602 | 14.30 | 52.60 | 52.60 | 0.46 | 31.33 |
| CRWV | 2.71 | 2.99 | 2.97 | 0.56 | 0.493 | 0.584 | 0.00 | 51.10 | 51.10 | 0.41 | -516.52 |
| STX | 1.59 | 2.44 | 2.40 | 0.56 | 0.186 | 0.477 | 17.10 | 38.20 | 38.20 | 0.39 | 564.16 |
| AAOI | 2.87 | 3.06 | 3.24 | 0.50 | 0.292 | 0.18 | 4.80 | 23.10 | 23.10 | 0.29 | -525.07 |
| IREN | 2.68 | 3.30 | 3.40 | 0.52 | 0.665 | 0.802 | 4.80 | 47.50 | 47.50 | 0.40 | -602.80 |
| BE | 2.42 | 3.24 | 3.12 | 0.50 | 0.031 | 0.447 | 4.80 | 23.00 | 23.00 | 0.41 | -122.14 |
| MRVL | 2.25 | 2.56 | 2.70 | 0.67 | 0.612 | 0.023 | 4.80 | 12.10 | 12.10 | 0.35 | -297.28 |
| ARM | 2.27 | 2.53 | 2.54 | 0.62 | 0.155 | 0.47 | 4.80 | 35.00 | 35.00 | 0.42 | -222.45 |
| INTC | 1.86 | 2.50 | 2.23 | 0.55 | 0.322 | 0.752 | 7.10 | 25.80 | 25.80 | 0.38 | -506.86 |
| RKLB | 2.01 | 2.16 | 2.10 | 0.48 | 0.634 | 0.663 | 11.90 | 53.90 | 53.90 | 0.55 | -538.79 |

Bond filter: QQQ-TLT correlation over the beta window is negative on 40% of bars (now -0.3).

### Walk-forward OOS, filtered (1:1 shares)

| pair | trades | win % | PF | avg win $ | avg loss $ | net $ | stock leg $ | QQQ leg $ | max DD $ | Sharpe | DSR (strict) | DSR (lenient) | avg hold h | OOS days | edge |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QQQ vs MU | 18 | 50.00 | 1.01 | 19.66 | -19.53 | 1.17 | 44.42 | -43.25 | -141.49 | 0.01 | 0.0 | 0.015 | 16.10 | 606 | False |
| QQQ vs AMD | 10 | 40.00 | 0.52 | 6.05 | -7.68 | -21.90 | -37.38 | 15.48 | -46.37 | -0.41 | 0.0 | 0.008 | 32.30 | 606 | False |
| QQQ vs SNDK | 9 | 11.10 | 0.19 | 5.42 | -3.61 | -23.42 | -3.26 | -20.16 | -41.67 | -0.99 | 0.0 | 0.001 | 23.70 | 444 | False |
| QQQ vs DELL | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 606 | False |
| QQQ vs LITE | 9 | 88.90 | 83.80 | 90.34 | -8.62 | 714.09 | 763.62 | -49.54 | -95.50 | 1.73 | 0.135 | 0.682 | 20.00 | 606 | False |
| QQQ vs NVDA | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 606 | False |
| QQQ vs AVGO | 14 | 50.00 | 3.52 | 19.62 | -5.57 | 98.36 | 72.87 | 25.49 | -42.97 | 0.82 | 0.001 | 0.176 | 29.70 | 606 | False |
| QQQ vs WDC | 18 | 55.60 | 0.70 | 4.47 | -7.92 | -18.70 | -22.19 | 3.50 | -69.53 | -0.22 | 0.0 | 0.001 | 18.10 | 606 | False |
| QQQ vs CRWV | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 420 | False |
| QQQ vs STX | 10 | 20.00 | 0.10 | 5.40 | -13.96 | -100.92 | -122.11 | 21.20 | -165.23 | -0.58 | 0.0 | 0.001 | 15.90 | 606 | False |
| QQQ vs AAOI | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 606 | False |
| QQQ vs IREN | 5 | 60.00 | 2.61 | 15.82 | -9.08 | 29.31 | -2.16 | 31.47 | -26.82 | 0.51 | 0.001 | 0.237 | 24.00 | 606 | False |
| QQQ vs BE | 3 | 33.30 | 0.13 | 6.02 | -22.90 | -39.78 | 4.87 | -44.64 | -48.82 | -0.66 | 0.0 | 0.0 | 10.70 | 606 | False |
| QQQ vs MRVL | 16 | 62.50 | 2.50 | 10.76 | -7.17 | 64.55 | -88.51 | 153.06 | -47.00 | 0.88 | 0.013 | 0.281 | 14.20 | 606 | False |
| QQQ vs ARM | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 606 | False |
| QQQ vs INTC | 1 | 0.00 | 0.00 | 0.00 | -6.99 | -6.99 | 0.33 | -7.32 | -16.89 | -0.37 | 0.0 | 0.003 | 37.00 | 606 | False |
| QQQ vs RKLB | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 606 | False |

Portfolio (all pairs summed): trades 113, win_pct 48.7, pf 2.18, net 695.77, stock_leg 610.49, qqq_leg 85.28, max_dd -312.82, sharpe 1.27, sharpe_ci [-0.02, 2.46], dsr 0.059, oos_days 606, exits {'target (z back)': 58, 'z stop': 25, 'time stop': 24, 'end of window': 6}

### Walk-forward OOS, all (1:1 shares)

| pair | trades | win % | PF | avg win $ | avg loss $ | net $ | stock leg $ | QQQ leg $ | max DD $ | Sharpe | DSR (strict) | DSR (lenient) | avg hold h | OOS days | edge |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QQQ vs MU | 55 | 47.30 | 0.89 | 10.74 | -10.86 | -35.47 | 36.62 | -72.09 | -183.42 | -0.18 | 0.0 | 0.007 | 18.90 | 606 | False |
| QQQ vs AMD | 36 | 55.60 | 0.65 | 9.10 | -17.48 | -97.73 | -199.48 | 101.75 | -159.05 | -0.57 | 0.0 | 0.002 | 22.50 | 606 | False |
| QQQ vs SNDK | 45 | 42.20 | 0.96 | 11.80 | -9.01 | -9.98 | 41.72 | -51.70 | -133.79 | -0.09 | 0.001 | 0.04 | 27.20 | 444 | False |
| QQQ vs DELL | 27 | 59.30 | 1.88 | 9.63 | -7.46 | 72.07 | 24.23 | 47.84 | -64.39 | 0.65 | 0.005 | 0.274 | 29.00 | 606 | False |
| QQQ vs LITE | 85 | 58.80 | 1.82 | 26.54 | -20.81 | 598.63 | 546.62 | 52.01 | -322.40 | 0.95 | 0.017 | 0.186 | 21.80 | 606 | False |
| QQQ vs NVDA | 36 | 61.10 | 1.47 | 8.85 | -9.46 | 62.38 | -83.10 | 145.48 | -41.52 | 0.55 | 0.004 | 0.034 | 25.30 | 606 | False |
| QQQ vs AVGO | 44 | 61.40 | 2.38 | 11.08 | -7.38 | 173.76 | 120.81 | 52.95 | -42.97 | 1.12 | 0.019 | 0.392 | 26.40 | 606 | False |
| QQQ vs WDC | 43 | 51.20 | 0.67 | 5.33 | -8.29 | -56.84 | -40.94 | -15.91 | -105.82 | -0.48 | 0.0 | 0.0 | 24.80 | 606 | False |
| QQQ vs CRWV | 15 | 53.30 | 1.64 | 13.01 | -9.08 | 40.52 | -24.40 | 64.92 | -45.47 | 0.53 | 0.007 | 0.197 | 24.20 | 420 | False |
| QQQ vs STX | 36 | 47.20 | 0.98 | 14.02 | -12.86 | -6.02 | -61.78 | 55.76 | -165.23 | -0.02 | 0.0 | 0.034 | 24.80 | 606 | False |
| QQQ vs AAOI | 44 | 45.50 | 1.17 | 8.76 | -6.25 | 25.07 | 71.45 | -46.38 | -96.07 | 0.17 | 0.001 | 0.07 | 25.30 | 606 | False |
| QQQ vs IREN | 27 | 55.60 | 2.87 | 11.83 | -5.16 | 115.51 | -17.03 | 132.54 | -44.97 | 0.94 | 0.011 | 0.507 | 29.60 | 606 | False |
| QQQ vs BE | 34 | 41.20 | 0.79 | 7.98 | -7.07 | -29.71 | 10.33 | -40.05 | -99.81 | -0.27 | 0.0 | 0.017 | 18.60 | 606 | False |
| QQQ vs MRVL | 60 | 58.30 | 1.73 | 7.68 | -6.22 | 113.26 | -119.98 | 233.23 | -47.00 | 0.91 | 0.014 | 0.298 | 16.40 | 606 | False |
| QQQ vs ARM | 37 | 43.20 | 0.45 | 6.06 | -10.37 | -120.81 | -190.00 | 69.19 | -162.99 | -0.99 | 0.0 | 0.0 | 36.30 | 606 | False |
| QQQ vs INTC | 40 | 45.00 | 1.10 | 10.14 | -7.55 | 16.34 | -7.03 | 23.37 | -62.94 | 0.11 | 0.0 | 0.04 | 22.60 | 606 | False |
| QQQ vs RKLB | 27 | 48.10 | 0.89 | 10.00 | -10.47 | -16.47 | 0.16 | -16.63 | -109.87 | -0.12 | 0.0 | 0.021 | 26.40 | 606 | False |

Portfolio (all pairs summed): trades 691, win_pct 51.8, pf 1.25, net 844.49, stock_leg 108.2, qqq_leg 736.29, max_dd -718.36, sharpe 0.87, sharpe_ci [-0.47, 2.06], dsr 0.015, oos_days 606, exits {'target (z back)': 481, 'z stop': 134, 'time stop': 45, 'end of window': 31}

### Pooled rule (picked once on pre-OOS data)

Rule: `{'beta': 'kalman', 'L': 70, 'z_in': 2.0, 'z_out': 0.5, 'z_stop': 4.0, 'regime': True}` (IS score 0.82).

OOS: trades 502, win_pct 53.6, pf 1.34, net 753.42, stock_leg 220.98, qqq_leg 532.43, max_dd -369.61, sharpe 0.85, sharpe_ci [-0.41, 1.91], dsr 0.01, oos_days 606

* fill_same_bar: trades 502, win_pct 55.2, pf 1.32, net 686.23, stock_leg -269.62, qqq_leg 955.84, max_dd -383.02, sharpe 0.81, dsr 0.009
* zero_costs: trades 502, win_pct 59.2, pf 1.69, net 1338.29, stock_leg 322.86, qqq_leg 1015.44, max_dd -210.04, sharpe 1.5, dsr 0.096
* zero_costs_same_bar: trades 502, win_pct 59.4, pf 1.67, net 1269.55, stock_leg -168.16, qqq_leg 1437.7, max_dd -235.15, sharpe 1.48, dsr 0.091

### Side comparison: beta-neutral sizing (not your 1:1 rule)

* filtered: trades 92, win_pct 50.0, pf 0.98, net -21.67, stock_leg -264.93, qqq_leg 243.26, max_dd -329.66, sharpe -0.04, dsr 0.0
* all: trades 615, win_pct 53.5, pf 0.74, net -2765.07, stock_leg -2410.53, qqq_leg -354.53, max_dd -2942.62, sharpe -1.37, dsr 0.0

Parameters chosen by the walk-forward (count of pair-folds): {'beta': {'ols': 45, 'kalman': 40}, 'L': {'70': 49, '35': 24, '140': 12}, 'z_in': {'2.5': 36, '2.0': 31, '1.5': 18}, 'z_out': {'0.0': 51, '0.5': 34}, 'z_stop': {'4.0': 44, '3.0': 41}, 'regime': {'True': 46, 'False': 39}}

Folds passing the cointegration filter: {'MU': '2/10', 'AMD': '2/10', 'SNDK': '1/10', 'DELL': '0/10', 'LITE': '1/10', 'NVDA': '0/10', 'AVGO': '3/10', 'WDC': '3/10', 'CRWV': '0/10', 'STX': '3/10', 'AAOI': '0/10', 'IREN': '2/10', 'BE': '1/10', 'MRVL': '2/10', 'ARM': '1/10', 'INTC': '1/10', 'RKLB': '0/10'}

## daily: 2010-01-04 to 2026-11-27, out-of-sample from 2013-01-02 (14 folds)

### Analysis

| ticker | beta (full) | beta now (OLS) | beta now (Kalman) | corr | coint p (full) | coint p (recent) | % windows coint | half-life bars | half-life h | Hurst | beta x price - QQQ ($, 1:1) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| MU | 1.57 | 2.51 | 2.61 | 0.64 | 0.734 | 0.071 | 6.20 | 14.50 | 348.40 | 0.45 | 971.77 |
| AMD | 1.61 | 2.52 | 2.64 | 0.59 | 0.396 | 0.34 | 12.50 | 13.20 | 316.00 | 0.28 | 419.20 |
| SNDK | 2.43 | 1.83 | 2.43 | 0.56 | 0.547 | 0.278 | 0.00 | 19.80 | 474.70 | 0.52 | -478.40 |
| DELL | 1.08 | 2.48 | 2.44 | 0.53 | 0.682 | 0.632 | 5.30 | 15.20 | 363.90 | 0.42 | 135.70 |
| LITE | 1.33 | 2.84 | 2.83 | 0.50 | 0.924 | 0.453 | 4.80 | 25.50 | 611.40 | 0.56 | 809.20 |
| NVDA | 1.58 | 1.89 | 1.44 | 0.72 | 0.191 | 0.932 | 9.40 | 17.60 | 423.50 | 0.34 | -366.41 |
| AVGO | 1.26 | 1.44 | 1.54 | 0.68 | 0.334 | 0.294 | 23.40 | 14.20 | 341.60 | 0.34 | -199.78 |
| WDC | 1.29 | 2.15 | 2.26 | 0.57 | 0.941 | 0.409 | 4.70 | 25.50 | 611.20 | 0.50 | -22.38 |
| CRWV | 2.34 | 2.69 | 2.68 | 0.51 | 0.495 | 0.858 | 0.00 | 34.00 | 815.40 | 0.37 | -532.25 |
| STX | 1.10 | 2.16 | 2.19 | 0.51 | 0.793 | 0.227 | 7.80 | 14.80 | 356.20 | 0.40 | 450.32 |
| AAOI | 1.61 | 3.18 | 3.27 | 0.38 | 0.712 | 0.745 | 2.00 | 43.60 | 1,047.20 | 0.60 | -520.78 |
| IREN | 2.19 | 3.01 | 3.12 | 0.45 | 0.227 | 0.992 | 5.90 | 3,450.10 | 82,803.30 | 0.46 | -610.03 |
| NBIS | 2.67 | 3.03 | 3.05 | 0.55 | 0.133 | 0.579 | 20.00 | 11.80 | 284.40 | 0.34 | -379.93 |
| BE | 1.62 | 2.84 | 2.80 | 0.42 | 0.587 | 0.367 | 3.30 | 14.10 | 339.20 | 0.40 | -187.52 |
| MRVL | 1.48 | 2.71 | 2.73 | 0.64 | 0.209 | 0.088 | 6.20 | 10.10 | 243.10 | 0.34 | -270.40 |
| ARM | 2.32 | 2.65 | 2.55 | 0.65 | 0.247 | 0.412 | 0.00 | 17.40 | 418.20 | 0.37 | -196.08 |
| INTC | 1.15 | 2.48 | 2.48 | 0.60 | 0.269 | 0.333 | 4.70 | 12.30 | 296.00 | 0.29 | -508.58 |
| RKLB | 1.62 | 2.16 | 2.16 | 0.48 | 0.601 | 0.691 | 0.00 | 23.70 | 569.90 | 0.43 | -541.27 |

Bond filter: QQQ-TLT correlation over the beta window is negative on 69% of bars (now -0.16).

### Walk-forward OOS, filtered (1:1 shares)

| pair | trades | win % | PF | avg win $ | avg loss $ | net $ | stock leg $ | QQQ leg $ | max DD $ | Sharpe | DSR (strict) | DSR (lenient) | avg hold h | OOS days | edge |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QQQ vs MU | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 3498 | False |
| QQQ vs AMD | 16 | 31.20 | 0.51 | 6.90 | -6.09 | -32.51 | -37.14 | 4.64 | -63.34 | -0.25 | 0.0 | 0.001 | 306.00 | 3498 | False |
| QQQ vs SNDK | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 450 | False |
| QQQ vs DELL | 4 | 50.00 | 3.89 | 21.34 | -5.48 | 31.71 | -2.31 | 34.01 | -22.91 | 0.31 | 0.035 | 0.33 | 540.00 | 2585 | False |
| QQQ vs LITE | 12 | 66.70 | 1.35 | 4.45 | -6.61 | 9.19 | 33.16 | -23.97 | -28.86 | 0.09 | 0.004 | 0.024 | 296.00 | 2855 | False |
| QQQ vs NVDA | 4 | 50.00 | 12.59 | 37.00 | -2.94 | 68.12 | -11.52 | 79.64 | -16.78 | 0.44 | 0.043 | 0.547 | 294.00 | 3498 | False |
| QQQ vs AVGO | 30 | 46.70 | 1.14 | 10.92 | -8.41 | 18.36 | 60.88 | -42.52 | -80.09 | 0.04 | 0.001 | 0.121 | 160.00 | 3498 | False |
| QQQ vs WDC | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 3498 | False |
| QQQ vs CRWV | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 420 | False |
| QQQ vs STX | 6 | 50.00 | 0.57 | 2.05 | -3.57 | -4.56 | -2.45 | -2.11 | -12.24 | -0.12 | 0.0 | 0.002 | 464.00 | 3498 | False |
| QQQ vs AAOI | 1 | 100.00 |  | 24.09 | 0.00 | 24.09 | -15.15 | 39.24 | -36.68 | 0.12 | 0.004 | 0.093 | 264.00 | 3313 | False |
| QQQ vs IREN | 9 | 66.70 | 10.01 | 12.05 | -2.41 | 65.06 | 17.88 | 47.18 | -23.45 | 0.44 | 0.125 | 0.293 | 93.30 | 1262 | False |
| QQQ vs NBIS | 18 | 66.70 | 1.71 | 15.35 | -17.93 | 76.65 | 155.48 | -78.83 | -51.98 | 0.43 | 0.253 | 0.492 | 174.70 | 528 | False |
| QQQ vs BE | 1 | 100.00 |  | 11.11 | 0.00 | 11.11 | -1.64 | 12.74 | -3.55 | 0.43 | 0.037 | 0.383 | 168.00 | 2098 | False |
| QQQ vs MRVL | 7 | 28.60 | 0.20 | 0.59 | -1.15 | -4.58 | 2.40 | -6.99 | -7.62 | -0.23 | 0.0 | 0.002 | 157.70 | 3498 | False |
| QQQ vs ARM | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 805 | False |
| QQQ vs INTC | 5 | 20.00 | 0.56 | 4.90 | -2.19 | -3.84 | -4.46 | 0.62 | -33.78 | -0.03 | 0.0 | 0.045 | 292.80 | 3498 | False |
| QQQ vs RKLB | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 1509 | False |

Portfolio (all pairs summed): trades 113, win_pct 50.4, pf 1.67, net 258.78, stock_leg 195.13, qqq_leg 63.65, max_dd -97.79, sharpe 0.34, sharpe_ci [-0.07, 0.77], dsr 0.018, oos_days 3498, exits {'target (z back)': 88, 'z stop': 12, 'time stop': 10, 'end of window': 3}

### Walk-forward OOS, all (1:1 shares)

| pair | trades | win % | PF | avg win $ | avg loss $ | net $ | stock leg $ | QQQ leg $ | max DD $ | Sharpe | DSR (strict) | DSR (lenient) | avg hold h | OOS days | edge |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QQQ vs MU | 53 | 43.40 | 0.32 | 3.77 | -9.17 | -188.37 | -84.53 | -103.84 | -243.85 | -0.42 | 0.0 | 0.0 | 404.40 | 3498 | False |
| QQQ vs AMD | 100 | 50.00 | 1.82 | 7.33 | -4.02 | 165.22 | 128.78 | 36.44 | -85.12 | 0.34 | 0.02 | 0.143 | 217.20 | 3498 | False |
| QQQ vs SNDK | 4 | 50.00 | 2.43 | 19.40 | -8.00 | 22.81 | -10.64 | 33.45 | -43.04 | 0.25 | 0.21 | 0.394 | 132.00 | 450 | False |
| QQQ vs DELL | 55 | 41.80 | 0.53 | 6.14 | -8.30 | -124.28 | -62.01 | -62.28 | -153.80 | -0.31 | 0.0 | 0.007 | 303.30 | 2585 | False |
| QQQ vs LITE | 102 | 51.00 | 1.75 | 25.09 | -14.88 | 560.77 | 854.73 | -293.95 | -526.61 | 0.36 | 0.038 | 0.133 | 196.50 | 2855 | False |
| QQQ vs NVDA | 43 | 51.20 | 1.56 | 6.59 | -4.44 | 51.74 | 22.39 | 29.35 | -36.03 | 0.20 | 0.006 | 0.208 | 242.20 | 3498 | False |
| QQQ vs AVGO | 61 | 52.50 | 1.18 | 7.86 | -7.34 | 38.77 | 71.40 | -32.62 | -80.09 | 0.09 | 0.001 | 0.155 | 166.40 | 3498 | False |
| QQQ vs WDC | 80 | 41.20 | 0.61 | 9.66 | -11.07 | -201.50 | -366.65 | 165.14 | -304.45 | -0.27 | 0.0 | 0.003 | 411.90 | 3498 | False |
| QQQ vs CRWV | 10 | 50.00 | 1.39 | 15.24 | -11.00 | 21.24 | 48.82 | -27.58 | -64.63 | 0.18 | 0.183 | 0.374 | 290.40 | 420 | False |
| QQQ vs STX | 66 | 47.00 | 0.93 | 6.53 | -6.25 | -16.31 | 148.49 | -164.80 | -134.98 | -0.04 | 0.0 | 0.006 | 277.50 | 3498 | False |
| QQQ vs AAOI | 78 | 52.60 | 0.85 | 4.67 | -6.08 | -33.58 | -111.15 | 77.57 | -75.51 | -0.10 | 0.0 | 0.016 | 246.50 | 3313 | False |
| QQQ vs IREN | 20 | 55.00 | 1.77 | 12.78 | -8.82 | 61.23 | 21.73 | 39.51 | -57.82 | 0.32 | 0.108 | 0.234 | 116.40 | 1262 | False |
| QQQ vs NBIS | 18 | 66.70 | 1.71 | 15.35 | -17.93 | 76.65 | 155.48 | -78.83 | -51.98 | 0.43 | 0.253 | 0.492 | 174.70 | 528 | False |
| QQQ vs BE | 53 | 43.40 | 0.30 | 3.81 | -9.83 | -207.29 | -48.42 | -158.87 | -231.13 | -0.86 | 0.0 | 0.0 | 185.70 | 2098 | False |
| QQQ vs MRVL | 66 | 47.00 | 0.88 | 6.13 | -6.19 | -26.59 | -13.32 | -13.27 | -86.85 | -0.09 | 0.0 | 0.01 | 246.90 | 3498 | False |
| QQQ vs ARM | 37 | 54.10 | 1.00 | 12.15 | -14.33 | -0.58 | -268.70 | 268.12 | -115.81 | -0.00 | 0.059 | 0.166 | 239.40 | 805 | False |
| QQQ vs INTC | 48 | 39.60 | 0.30 | 3.69 | -8.04 | -162.95 | 9.05 | -172.00 | -182.15 | -0.47 | 0.0 | 0.0 | 221.00 | 3498 | False |
| QQQ vs RKLB | 32 | 46.90 | 1.83 | 18.71 | -9.00 | 127.63 | 40.78 | 86.85 | -86.50 | 0.46 | 0.146 | 0.359 | 306.80 | 1509 | False |

Portfolio (all pairs summed): trades 926, win_pct 48.1, pf 1.04, net 164.6, stock_leg 536.22, qqq_leg -371.63, max_dd -990.62, sharpe 0.06, sharpe_ci [-0.5, 0.55], dsr 0.001, oos_days 3498, exits {'target (z back)': 769, 'z stop': 93, 'end of window': 38, 'time stop': 26}

### Pooled rule (picked once on pre-OOS data)

Rule: `{'beta': 'kalman', 'L': 10, 'z_in': 2.5, 'z_out': 0.0, 'z_stop': 3.0, 'regime': False}` (IS score 0.43).

OOS: trades 399, win_pct 45.9, pf 0.5, net -990.48, stock_leg -329.38, qqq_leg -661.1, max_dd -1085.06, sharpe -0.74, sharpe_ci [-1.2, -0.25], dsr 0.0, oos_days 3498

* fill_same_bar: trades 399, win_pct 45.6, pf 0.54, net -905.41, stock_leg -253.1, qqq_leg -652.31, max_dd -1154.25, sharpe -0.65, dsr 0.0
* zero_costs: trades 399, win_pct 48.9, pf 0.63, net -689.05, stock_leg -296.3, qqq_leg -392.75, max_dd -804.23, sharpe -0.51, dsr 0.0
* zero_costs_same_bar: trades 399, win_pct 49.9, pf 0.67, net -602.84, stock_leg -219.8, qqq_leg -383.04, max_dd -890.5, sharpe -0.43, dsr 0.0

### Side comparison: beta-neutral sizing (not your 1:1 rule)

* filtered: trades 125, win_pct 53.6, pf 0.54, net -1302.58, stock_leg -1600.37, qqq_leg 297.78, max_dd -1847.41, sharpe -0.38, dsr 0.0
* all: trades 813, win_pct 52.9, pf 0.49, net -7156.58, stock_leg -7994.6, qqq_leg 838.02, max_dd -8080.55, sharpe -0.91, dsr 0.0

Parameters chosen by the walk-forward (count of pair-folds): {'beta': {'ols': 57, 'kalman': 46}, 'L': {'40': 48, '10': 42, '20': 13}, 'z_in': {'2.5': 48, '2.0': 36, '1.5': 19}, 'z_out': {'0.5': 56, '0.0': 47}, 'z_stop': {'3.0': 90, '4.0': 13}, 'regime': {'False': 65, 'True': 38}}

Folds passing the cointegration filter: {'MU': '0/14', 'AMD': '3/14', 'SNDK': '0/14', 'DELL': '1/14', 'LITE': '2/14', 'NVDA': '1/14', 'AVGO': '5/14', 'WDC': '0/14', 'CRWV': '0/14', 'STX': '1/14', 'AAOI': '1/14', 'IREN': '1/14', 'NBIS': '1/14', 'BE': '1/14', 'MRVL': '2/14', 'ARM': '0/14', 'INTC': '3/14', 'RKLB': '0/14'}

## 5m: 2026-09-03 to 2026-11-27, out-of-sample from 2026-10-02 (8 folds)

### Analysis

| ticker | beta (full) | beta now (OLS) | beta now (Kalman) | corr | coint p (full) | coint p (recent) | % windows coint | half-life bars | half-life h | Hurst | beta x price - QQQ ($, 1:1) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| MU | 2.48 | 2.49 | 2.45 | 0.86 | 0.349 | 0.459 | 0.00 | 109.60 | 9.10 | 0.47 | 955.29 |
| AMD | 2.38 | 2.06 | 2.25 | 0.81 | 0.068 | 0.843 | 0.00 | 296.40 | 24.70 | 0.49 | 227.94 |
| SNDK | 3.00 | 2.91 | 2.94 | 0.82 | 0.317 | 0.293 | 0.00 | 85.70 | 7.10 | 0.47 | -403.11 |
| DELL | 2.95 | 3.10 | 2.90 | 0.79 | 0.411 | 0.158 | 0.00 | 84.40 | 7.00 | 0.48 | 318.20 |
| LITE | 2.88 | 2.94 | 2.91 | 0.74 | 0.099 | 0.191 | 12.50 | 107.30 | 8.90 | 0.50 | 863.34 |
| NVDA | 2.06 | 2.56 | 1.96 | 0.77 | 0.336 | 0.789 | 0.00 | 298.70 | 24.90 | 0.52 | -265.39 |
| AVGO | 1.47 | 1.29 | 1.48 | 0.76 | 0.286 | 0.793 | 12.50 | 272.40 | 22.70 | 0.53 | -247.34 |
| WDC | 2.35 | 2.31 | 2.31 | 0.74 | 0.627 | 0.517 | 0.00 | 225.80 | 18.80 | 0.51 | 23.59 |
| CRWV | 3.20 | 3.28 | 3.22 | 0.77 | 0.669 | 0.275 | 12.50 | 76.20 | 6.40 | 0.48 | -506.01 |
| STX | 2.33 | 2.42 | 2.41 | 0.69 | 0.433 | 0.468 | 12.50 | 179.40 | 14.90 | 0.50 | 584.30 |
| AAOI | 3.23 | 2.99 | 3.15 | 0.74 | 0.182 | 0.188 | 12.50 | 77.20 | 6.40 | 0.46 | -528.45 |
| IREN | 3.33 | 3.52 | 3.41 | 0.77 | 0.664 | 0.642 | 12.50 | 149.30 | 12.40 | 0.53 | -602.85 |
| NBIS | 3.39 | 3.37 | 3.33 | 0.77 | 0.5 | 0.495 | 12.50 | 106.60 | 8.90 | 0.50 | -349.55 |
| BE | 3.34 | 3.05 | 3.10 | 0.79 | 0.259 | 0.014 | 25.00 | 37.60 | 3.10 | 0.47 | -158.32 |
| MRVL | 2.87 | 2.57 | 2.62 | 0.83 | 0.073 | 0.174 | 37.50 | 105.00 | 8.80 | 0.50 | -288.06 |
| ARM | 2.70 | 2.46 | 2.51 | 0.82 | 0.583 | 0.188 | 0.00 | 61.10 | 5.10 | 0.49 | -229.01 |
| INTC | 2.81 | 2.17 | 2.17 | 0.74 | 0.266 | 0.0 | 12.50 | 37.60 | 3.10 | 0.39 | -525.20 |
| RKLB | 2.01 | 1.83 | 1.86 | 0.70 | 0.701 | 0.864 | 12.50 | 434.80 | 36.20 | 0.56 | -557.34 |

Bond filter: QQQ-TLT correlation over the beta window is negative on 51% of bars (now -0.61).

### Walk-forward OOS, filtered (1:1 shares)

| pair | trades | win % | PF | avg win $ | avg loss $ | net $ | stock leg $ | QQQ leg $ | max DD $ | Sharpe | DSR (strict) | DSR (lenient) | avg hold h | OOS days | edge |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QQQ vs MU | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 40 | False |
| QQQ vs AMD | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 40 | False |
| QQQ vs SNDK | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 40 | False |
| QQQ vs DELL | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 40 | False |
| QQQ vs LITE | 6 | 66.70 | 0.54 | 9.78 | -36.23 | -33.36 | -41.57 | 8.21 | -88.27 | -1.85 | 0.0 | 0.0 | 3.60 | 40 | False |
| QQQ vs NVDA | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 40 | False |
| QQQ vs AVGO | 2 | 50.00 | 1.12 | 3.57 | -3.17 | 0.40 | -1.86 | 2.26 | -4.09 | 0.21 | 0.0 | 0.0 | 1.50 | 40 | False |
| QQQ vs WDC | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 40 | False |
| QQQ vs CRWV | 2 | 50.00 | 2.30 | 10.09 | -4.38 | 5.71 | -1.26 | 6.96 | -5.86 | 1.21 | 0.0 | 0.048 | 3.40 | 40 | False |
| QQQ vs STX | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 40 | False |
| QQQ vs AAOI | 6 | 33.30 | 0.18 | 1.79 | -4.93 | -16.14 | -4.93 | -11.21 | -18.20 | -3.03 | 0.0 | 0.0 | 1.60 | 40 | False |
| QQQ vs IREN | 2 | 100.00 |  | 25.38 | 0.00 | 50.76 | -3.76 | 54.52 | -9.80 | 3.09 | 0.0 | 0.002 | 9.50 | 40 | False |
| QQQ vs NBIS | 5 | 80.00 | 9.74 | 10.27 | -4.22 | 36.85 | 27.71 | 9.13 | -5.26 | 3.48 | 0.0 | 0.0 | 3.00 | 40 | False |
| QQQ vs BE | 7 | 71.40 | 6.19 | 6.39 | -2.58 | 26.78 | -0.12 | 26.90 | -10.22 | 4.45 | 0.0 | 0.077 | 6.60 | 40 | False |
| QQQ vs MRVL | 9 | 55.60 | 1.53 | 5.16 | -4.21 | 8.96 | 25.91 | -16.95 | -12.26 | 1.13 | 0.0 | 0.017 | 3.00 | 40 | False |
| QQQ vs ARM | 1 | 0.00 | 0.00 | 0.00 | -0.26 | -0.26 | 4.57 | -4.83 | -3.45 | -0.61 | 0.0 | 0.0 | 10.80 | 40 | False |
| QQQ vs INTC | 2 | 50.00 | 56.44 | 12.83 | -0.23 | 12.61 | -10.78 | 23.39 | -19.83 | 1.53 | 0.0 | 0.003 | 9.80 | 40 | False |
| QQQ vs RKLB | 3 | 66.70 | 4.50 | 4.28 | -1.90 | 6.66 | 1.31 | 5.34 | -4.35 | 1.71 | 0.0 | 0.115 | 3.70 | 40 | False |

Portfolio (all pairs summed): trades 45, win_pct 60.0, pf 1.77, net 98.95, stock_leg -4.77, qqq_leg 103.72, max_dd -98.98, sharpe 2.41, sharpe_ci [-1.87, 5.6], dsr 0.0, oos_days 40, exits {'target (z back)': 22, 'z stop': 14, 'end of window': 6, 'time stop': 3}

### Walk-forward OOS, all (1:1 shares)

| pair | trades | win % | PF | avg win $ | avg loss $ | net $ | stock leg $ | QQQ leg $ | max DD $ | Sharpe | DSR (strict) | DSR (lenient) | avg hold h | OOS days | edge |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QQQ vs MU | 24 | 50.00 | 1.72 | 20.83 | -12.11 | 104.67 | 170.86 | -66.18 | -96.82 | 2.25 | 0.0 | 0.066 | 6.00 | 40 | False |
| QQQ vs AMD | 23 | 39.10 | 0.37 | 6.91 | -11.88 | -104.07 | -103.53 | -0.55 | -159.41 | -3.16 | 0.0 | 0.0 | 4.00 | 40 | False |
| QQQ vs SNDK | 8 | 62.50 | 1.36 | 5.74 | -7.02 | 7.65 | -42.33 | 49.97 | -20.92 | 0.77 | 0.0 | 0.003 | 12.90 | 40 | False |
| QQQ vs DELL | 29 | 51.70 | 0.48 | 4.22 | -9.51 | -69.83 | -45.08 | -24.75 | -117.63 | -3.57 | 0.0 | 0.0 | 2.90 | 40 | False |
| QQQ vs LITE | 20 | 40.00 | 0.58 | 20.31 | -23.44 | -118.79 | -165.40 | 46.62 | -208.19 | -2.63 | 0.0 | 0.0 | 3.00 | 40 | False |
| QQQ vs NVDA | 20 | 50.00 | 1.01 | 3.70 | -3.67 | 0.30 | 13.05 | -12.74 | -28.36 | 0.03 | 0.0 | 0.0 | 4.70 | 40 | False |
| QQQ vs AVGO | 14 | 35.70 | 0.16 | 2.75 | -9.66 | -73.16 | -41.99 | -31.18 | -84.78 | -6.29 | 0.0 | 0.0 | 7.60 | 40 | False |
| QQQ vs WDC | 24 | 50.00 | 0.48 | 5.35 | -11.14 | -69.43 | -68.16 | -1.27 | -84.71 | -4.14 | 0.0 | 0.0 | 4.10 | 40 | False |
| QQQ vs CRWV | 24 | 33.30 | 0.95 | 7.31 | -3.84 | -3.01 | 2.13 | -5.13 | -27.41 | -0.22 | 0.0 | 0.028 | 2.20 | 40 | False |
| QQQ vs STX | 20 | 50.00 | 0.86 | 20.04 | -23.25 | -32.11 | -66.68 | 34.57 | -165.20 | -0.72 | 0.0 | 0.0 | 6.00 | 40 | False |
| QQQ vs AAOI | 28 | 46.40 | 1.68 | 7.14 | -3.69 | 37.44 | -51.17 | 88.61 | -41.84 | 1.87 | 0.0 | 0.011 | 3.80 | 40 | False |
| QQQ vs IREN | 14 | 50.00 | 3.27 | 17.05 | -5.21 | 82.92 | -4.22 | 87.13 | -35.18 | 3.15 | 0.0 | 0.05 | 5.90 | 40 | False |
| QQQ vs NBIS | 18 | 66.70 | 3.15 | 10.16 | -6.46 | 83.22 | -5.97 | 89.18 | -30.87 | 4.92 | 0.0 | 0.017 | 6.00 | 40 | False |
| QQQ vs BE | 21 | 61.90 | 1.90 | 4.69 | -4.00 | 28.88 | -23.82 | 52.70 | -16.09 | 2.64 | 0.0 | 0.031 | 4.70 | 40 | False |
| QQQ vs MRVL | 14 | 64.30 | 2.75 | 7.43 | -4.87 | 42.49 | -32.71 | 75.20 | -25.26 | 2.87 | 0.0 | 0.07 | 5.00 | 40 | False |
| QQQ vs ARM | 10 | 50.00 | 4.62 | 6.46 | -1.40 | 25.30 | -27.69 | 52.98 | -12.11 | 3.14 | 0.0 | 0.006 | 5.90 | 40 | False |
| QQQ vs INTC | 13 | 46.20 | 0.60 | 6.87 | -9.79 | -27.35 | -14.00 | -13.34 | -62.78 | -1.10 | 0.0 | 0.0 | 6.50 | 40 | False |
| QQQ vs RKLB | 16 | 81.20 | 16.46 | 9.32 | -2.45 | 113.76 | -44.60 | 158.36 | -26.32 | 6.43 | 0.0 | 0.879 | 8.20 | 40 | False |

Portfolio (all pairs summed): trades 340, win_pct 50.6, pf 1.02, net 28.88, stock_leg -551.31, qqq_leg 580.19, max_dd -331.33, sharpe 0.28, sharpe_ci [-5.39, 3.66], dsr 0.0, oos_days 40, exits {'target (z back)': 175, 'z stop': 98, 'end of window': 60, 'time stop': 7}

### Pooled rule (picked once on pre-OOS data)

Rule: `{'beta': 'kalman', 'L': 390, 'z_in': 1.5, 'z_out': 0.0, 'z_stop': 4.0, 'regime': False}` (IS score 1.28).

OOS: trades 279, win_pct 60.2, pf 1.19, net 330.5, stock_leg -196.22, qqq_leg 526.72, max_dd -388.63, sharpe 1.86, sharpe_ci [-3.03, 6.06], dsr 0.0, oos_days 40

* fill_same_bar: trades 279, win_pct 60.2, pf 1.24, net 419.56, stock_leg -22.06, qqq_leg 441.62, max_dd -332.98, sharpe 2.2, dsr 0.0
* zero_costs: trades 279, win_pct 64.2, pf 1.48, net 765.03, stock_leg -63.16, qqq_leg 828.19, max_dd -302.58, sharpe 4.31, dsr 0.0
* zero_costs_same_bar: trades 279, win_pct 64.5, pf 1.54, net 853.76, stock_leg 111.09, qqq_leg 742.67, max_dd -270.5, sharpe 4.49, dsr 0.0

### Side comparison: beta-neutral sizing (not your 1:1 rule)

* filtered: trades 48, win_pct 45.8, pf 1.08, net 30.92, stock_leg -510.58, qqq_leg 541.5, max_dd -367.48, sharpe 0.32, dsr 0.0
* all: trades 316, win_pct 50.3, pf 0.86, net -390.46, stock_leg -2838.77, qqq_leg 2448.31, max_dd -979.23, sharpe -1.67, dsr 0.0

Parameters chosen by the walk-forward (count of pair-folds): {'beta': {'kalman': 43, 'ols': 41}, 'L': {'390': 41, '234': 35, '78': 8}, 'z_in': {'2.5': 34, '2.0': 25, '1.5': 25}, 'z_out': {'0.0': 56, '0.5': 28}, 'z_stop': {'3.0': 43, '4.0': 41}, 'regime': {'False': 51, 'True': 33}}

Folds passing the cointegration filter: {'MU': '0/8', 'AMD': '0/8', 'SNDK': '0/8', 'DELL': '0/8', 'LITE': '1/8', 'NVDA': '0/8', 'AVGO': '1/8', 'WDC': '0/8', 'CRWV': '1/8', 'STX': '0/8', 'AAOI': '2/8', 'IREN': '2/8', 'NBIS': '2/8', 'BE': '3/8', 'MRVL': '5/8', 'ARM': '1/8', 'INTC': '1/8', 'RKLB': '1/8'}

## 1000T_long: 2026-10-09 to 2026-11-30, out-of-sample from 2026-10-23 (6 folds)

### Analysis

| ticker | beta (full) | beta now (OLS) | beta now (Kalman) | corr | coint p (full) | coint p (recent) | % windows coint | half-life bars | half-life h | Hurst | beta x price - QQQ ($, 1:1) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| MU | 2.32 | 2.67 | 2.37 | 0.81 | 0.262 | 0.744 | 18.20 | 114.40 | 50.90 | 0.48 | 1,122.25 |
| AMD | 2.37 | 2.67 | 2.21 | 0.78 | 0.65 | 0.356 | 18.20 | 104.30 | 46.50 | 0.43 | 505.63 |
| SNDK | 2.67 | 3.02 | 2.92 | 0.15 | 0.615 | 0.163 | 9.10 | 45.90 | 20.40 | 0.37 | -385.73 |
| DELL | 2.33 | 1.68 | 1.75 | 0.66 | 0.148 | 0.027 | 9.10 | 9.70 | 4.30 | 0.33 | -110.55 |
| LITE | 2.62 | 2.73 | 2.31 | 0.66 | 0.162 | 0.432 | 9.10 | 36.80 | 16.40 | 0.39 | 802.85 |
| NVDA | 1.89 | 2.12 | 1.97 | 0.72 | 0.598 | 0.539 | 18.20 | 94.10 | 41.90 | 0.50 | -338.20 |
| AVGO | 1.45 | 1.10 | 1.30 | 0.74 | 0.521 | 0.529 | 9.10 | 128.70 | 57.30 | 0.48 | -306.96 |
| WDC | 2.24 | 2.02 | 1.94 | 0.72 | 0.518 | 0.063 | 9.10 | 30.10 | 13.40 | 0.38 | -46.68 |
| CRWV | 3.21 | 3.05 | 2.82 | 0.73 | 0.025 | 0.347 | 9.10 | 33.20 | 14.80 | 0.40 | -520.42 |
| STX | 1.48 | 1.31 | 1.46 | 0.47 | 0.276 | 0.124 | 9.10 | 13.10 | 5.80 | 0.26 | 42.38 |
| AAOI | 3.14 | 3.01 | 2.56 | 0.71 | 0.049 | 0.057 | 0.00 | 20.50 | 9.10 | 0.32 | -530.20 |
| IREN | 3.03 | 3.10 | 2.86 | 0.71 | 0.457 | 0.059 | 18.20 | 30.60 | 13.60 | 0.34 | -613.97 |
| NBIS | 3.43 | 3.28 | 3.13 | 0.75 | 0.569 | 0.494 | 18.20 | 55.20 | 24.60 | 0.34 | -355.38 |
| BE | 3.00 | 2.81 | 2.53 | 0.77 | 0.005 | 0.047 | 27.30 | 10.80 | 4.80 | 0.23 | -181.87 |
| MRVL | 2.54 | 2.61 | 2.21 | 0.79 | 0.311 | 0.013 | 18.20 | 11.50 | 5.10 | 0.33 | -278.34 |
| ARM | 2.29 | 2.55 | 2.15 | 0.77 | 0.005 | 0.419 | 9.10 | 31.80 | 14.20 | 0.41 | -208.58 |
| INTC | 2.31 | 2.41 | 2.10 | 0.73 | 0.522 | 0.009 | 9.10 | 22.40 | 10.00 | 0.34 | -516.68 |
| RKLB | 2.10 | 1.88 | 1.85 | 0.69 | 0.457 | 0.674 | 0.00 | 78.40 | 34.90 | 0.47 | -560.22 |

Bond filter: QQQ-TLT correlation over the beta window is negative on 80% of bars (now -0.21).

### Walk-forward OOS, filtered (1:1 shares)

| pair | trades | win % | PF | avg win $ | avg loss $ | net $ | stock leg $ | QQQ leg $ | max DD $ | Sharpe | DSR (strict) | DSR (lenient) | avg hold h | OOS days | edge |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QQQ vs MU | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 39 | False |
| QQQ vs AMD | 4 | 50.00 | 0.50 | 4.72 | -9.42 | -9.41 | 8.72 | -18.13 | -33.28 | -1.23 | 0.0 | 0.0 | 7.60 | 39 | False |
| QQQ vs SNDK | 8 | 75.00 | 4.40 | 20.62 | -14.05 | 95.62 | 119.81 | -24.18 | -60.14 | 4.88 | 0.0 | 0.104 | 8.90 | 39 | False |
| QQQ vs DELL | 4 | 50.00 | 0.16 | 4.23 | -26.99 | -45.52 | -72.86 | 27.34 | -58.77 | -2.69 | 0.0 | 0.0 | 4.30 | 39 | False |
| QQQ vs LITE | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 39 | False |
| QQQ vs NVDA | 5 | 60.00 | 0.65 | 0.78 | -1.81 | -1.27 | -3.87 | 2.61 | -3.99 | -1.09 | 0.0 | 0.001 | 4.00 | 39 | False |
| QQQ vs AVGO | 5 | 0.00 | 0.00 | 0.00 | -3.59 | -17.93 | -1.21 | -16.71 | -19.69 | -5.89 | 0.0 | 0.0 | 9.90 | 39 | False |
| QQQ vs WDC | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 39 | False |
| QQQ vs CRWV | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 39 | False |
| QQQ vs STX | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 39 | False |
| QQQ vs AAOI | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 39 | False |
| QQQ vs IREN | 14 | 35.70 | 0.39 | 4.61 | -6.50 | -35.46 | 0.11 | -35.57 | -42.83 | -3.50 | 0.0 | 0.0 | 6.70 | 39 | False |
| QQQ vs NBIS | 12 | 58.30 | 1.61 | 5.30 | -4.62 | 14.00 | -9.51 | 23.51 | -18.20 | 2.08 | 0.0 | 0.046 | 10.20 | 39 | False |
| QQQ vs BE | 13 | 76.90 | 8.00 | 3.57 | -1.49 | 31.20 | 60.11 | -28.92 | -8.13 | 4.83 | 0.0 | 0.014 | 11.30 | 39 | False |
| QQQ vs MRVL | 5 | 20.00 | 0.94 | 13.75 | -3.67 | -0.92 | 0.72 | -1.64 | -14.57 | -0.17 | 0.0 | 0.03 | 12.70 | 39 | False |
| QQQ vs ARM | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 39 | False |
| QQQ vs INTC | 9 | 22.20 | 0.28 | 1.93 | -1.95 | -9.80 | 5.11 | -14.92 | -10.41 | -3.12 | 0.0 | 0.0 | 3.10 | 39 | False |
| QQQ vs RKLB | 0 |  |  |  |  | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 |  |  |  | 39 | False |

Portfolio (all pairs summed): trades 79, win_pct 48.1, pf 1.09, net 20.51, stock_leg 107.11, qqq_leg -86.61, max_dd -84.09, sharpe 0.57, sharpe_ci [-4.2, 6.15], dsr 0.0, oos_days 39, exits {'target (z back)': 39, 'z stop': 23, 'time stop': 10, 'end of window': 7}

### Walk-forward OOS, all (1:1 shares)

| pair | trades | win % | PF | avg win $ | avg loss $ | net $ | stock leg $ | QQQ leg $ | max DD $ | Sharpe | DSR (strict) | DSR (lenient) | avg hold h | OOS days | edge |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| QQQ vs MU | 36 | 55.60 | 1.12 | 14.49 | -16.11 | 32.07 | 83.34 | -51.27 | -113.02 | 0.77 | 0.0 | 0.008 | 10.80 | 39 | False |
| QQQ vs AMD | 14 | 42.90 | 1.56 | 16.70 | -8.05 | 35.81 | -3.46 | 39.28 | -47.51 | 1.46 | 0.0 | 0.002 | 11.30 | 39 | False |
| QQQ vs SNDK | 33 | 60.60 | 1.10 | 19.94 | -27.94 | 35.45 | 59.16 | -23.71 | -257.34 | 0.49 | 0.0 | 0.024 | 14.70 | 39 | False |
| QQQ vs DELL | 21 | 47.60 | 0.41 | 4.97 | -11.13 | -72.70 | -81.86 | 9.16 | -91.83 | -3.40 | 0.0 | 0.0 | 13.40 | 39 | False |
| QQQ vs LITE | 38 | 44.70 | 0.58 | 12.41 | -17.28 | -152.04 | -154.07 | 2.03 | -232.53 | -2.71 | 0.0 | 0.0 | 4.80 | 39 | False |
| QQQ vs NVDA | 21 | 61.90 | 0.68 | 4.95 | -11.77 | -29.90 | -51.34 | 21.43 | -54.67 | -1.93 | 0.0 | 0.001 | 20.40 | 39 | False |
| QQQ vs AVGO | 24 | 37.50 | 0.40 | 3.20 | -4.75 | -42.54 | -80.93 | 38.39 | -50.84 | -4.94 | 0.0 | 0.0 | 16.20 | 39 | False |
| QQQ vs WDC | 27 | 44.40 | 0.59 | 3.76 | -5.13 | -31.82 | -50.30 | 18.48 | -62.56 | -2.95 | 0.0 | 0.0 | 9.60 | 39 | False |
| QQQ vs CRWV | 31 | 29.00 | 0.39 | 5.32 | -5.55 | -74.25 | 11.94 | -86.19 | -77.74 | -5.37 | 0.0 | 0.0 | 12.90 | 39 | False |
| QQQ vs STX | 27 | 59.30 | 1.69 | 13.86 | -11.96 | 90.24 | 133.52 | -43.28 | -76.76 | 3.00 | 0.0 | 0.12 | 9.10 | 39 | False |
| QQQ vs AAOI | 34 | 41.20 | 0.76 | 5.25 | -4.81 | -22.67 | -8.07 | -14.60 | -61.16 | -1.55 | 0.0 | 0.001 | 11.50 | 39 | False |
| QQQ vs IREN | 21 | 33.30 | 0.45 | 6.55 | -7.32 | -56.59 | 0.83 | -57.42 | -59.51 | -3.87 | 0.0 | 0.001 | 12.80 | 39 | False |
| QQQ vs NBIS | 22 | 54.50 | 1.01 | 4.32 | -5.13 | 0.56 | 7.77 | -7.21 | -20.19 | 0.06 | 0.0 | 0.013 | 13.40 | 39 | False |
| QQQ vs BE | 26 | 61.50 | 5.03 | 5.96 | -1.89 | 76.33 | 100.33 | -24.00 | -12.48 | 6.51 | 0.0 | 0.031 | 12.60 | 39 | False |
| QQQ vs MRVL | 27 | 37.00 | 0.93 | 4.85 | -3.06 | -3.52 | -50.51 | 46.99 | -32.79 | -0.32 | 0.0 | 0.027 | 17.90 | 39 | False |
| QQQ vs ARM | 21 | 28.60 | 1.06 | 6.39 | -2.42 | 2.01 | -32.80 | 34.81 | -19.64 | 0.27 | 0.0 | 0.001 | 7.90 | 39 | False |
| QQQ vs INTC | 24 | 33.30 | 0.50 | 7.06 | -7.08 | -56.86 | 6.96 | -63.82 | -81.45 | -3.34 | 0.0 | 0.0 | 9.80 | 39 | False |
| QQQ vs RKLB | 27 | 51.90 | 2.29 | 6.45 | -3.03 | 50.82 | -24.60 | 75.41 | -34.20 | 2.68 | 0.0 | 0.001 | 14.10 | 39 | False |

Portfolio (all pairs summed): trades 474, win_pct 46.2, pf 0.9, net -219.6, stock_leg -134.08, qqq_leg -85.52, max_dd -401.49, sharpe -1.68, sharpe_ci [-5.58, 3.56], dsr 0.0, oos_days 39, exits {'target (z back)': 263, 'z stop': 144, 'time stop': 35, 'end of window': 32}

### Pooled rule (picked once on pre-OOS data)

Rule: `{'beta': 'ols', 'L': 192, 'z_in': 1.5, 'z_out': 0.5, 'z_stop': 4.0, 'regime': True}` (IS score 2.1).

OOS: trades 489, win_pct 49.3, pf 0.93, net -138.15, stock_leg -139.06, qqq_leg 0.91, max_dd -342.49, sharpe -1.11, sharpe_ci [-5.39, 3.94], dsr 0.0, oos_days 39

* fill_same_bar: trades 494, win_pct 52.2, pf 1.02, net 33.48, stock_leg -4.83, qqq_leg 38.31, max_dd -340.67, sharpe 0.3, dsr 0.0
* zero_costs: trades 489, win_pct 58.7, pf 1.32, net 575.74, stock_leg 76.69, qqq_leg 499.05, max_dd -295.26, sharpe 4.94, dsr 0.003
* zero_costs_same_bar: trades 494, win_pct 59.3, pf 1.42, net 756.24, stock_leg 214.8, qqq_leg 541.43, max_dd -276.6, sharpe 7.23, dsr 0.016

### Side comparison: beta-neutral sizing (not your 1:1 rule)

* filtered: trades 70, win_pct 48.6, pf 1.15, net 83.33, stock_leg 270.9, qqq_leg -187.57, max_dd -164.92, sharpe 1.24, dsr 0.0
* all: trades 492, win_pct 47.4, pf 0.83, net -580.17, stock_leg -672.5, qqq_leg 92.33, max_dd -738.28, sharpe -3.43, dsr 0.0

Parameters chosen by the walk-forward (count of pair-folds): {'beta': {'kalman': 36, 'ols': 36}, 'L': {'192': 35, '96': 29, '48': 8}, 'z_in': {'2.5': 30, '1.5': 26, '2.0': 16}, 'z_out': {'0.0': 49, '0.5': 23}, 'z_stop': {'4.0': 37, '3.0': 35}, 'regime': {'True': 36, 'False': 36}}

Folds passing the cointegration filter: {'MU': '0/6', 'AMD': '2/6', 'SNDK': '1/6', 'DELL': '1/6', 'LITE': '0/6', 'NVDA': '1/6', 'AVGO': '1/6', 'WDC': '0/6', 'CRWV': '0/6', 'STX': '0/6', 'AAOI': '0/6', 'IREN': '3/6', 'NBIS': '2/6', 'BE': '3/6', 'MRVL': '2/6', 'ARM': '0/6', 'INTC': '1/6', 'RKLB': '0/6'}

