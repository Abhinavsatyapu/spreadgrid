# Stat-arb: can the win rate go from ~58% to 70-80% without a bigger drawdown? (research only, live config unchanged)

Script `research/statarb_winrate.py` -> `results/statarb_winrate.json`. Same OOS setup as the live rule (60m bars,
2024-07 .. 2026-11, costs + funding, next-bar fills, max 8 open pairs, $150 stop). 507 rule candidates per universe
(exit, entry, reversal, 12 quality filters, $ targets, 31 stop structures, LightGBM meta-label gate, 432-cell combo
grid, high-win-rate shapes). DSR deflated over 35,654 trials (all research so far + every candidate here).
Nested walk-forward: per quarter, pick on pre-quarter data only the highest-win-rate candidate with training net
>= 75% and training DD no worse than the live rule; stitch out of sample.

## Answer: 70-80% is not reachable without destroying the profit
- Highest win rate of any candidate: 67.7% (core17) / 69.2% (core+scan) - a $3 profit target with no z stop.
  Net falls to +$378 / +$108-260 (-65% to -90%), average win $6 vs average loss $11-13, Sharpe 0.15-0.6,
  and on core+scan the drawdown gets worse (-$361 to -$452 vs -$285).
- Why: even the trades that exit at the z target win only 63% after costs (the spread "reverts" partly because its
  mean and volatility move, not only because prices converge), and z-stop / time-stop exits win 13-20%.
  Every rule that lifts the win rate does it by taking profits smaller, which lowers payoff 1:1 more than it helps.
- Earlier exits (z 0.75-1.25), stricter entry (z_in 2.25-3) and reversal confirmation all LOWER the win rate.
- Nested walk-forward over everything: 58.4% / 59.1% win, net +$510 / +$473, DD -$402 / -$400 - worse than the
  live rule. Picking for win rate in-sample does not carry out of sample.

## Best variants that keep DD at or below the baseline (WR / net / DD / PF / avg win / avg loss / exp per trade / trades / Sharpe / DSR)
core+scan (baseline 57.6% / +$1,013 / -$285 / 1.50 / 11.75 / -10.63 / 2.25 / 450 / 1.06 / 0.07):
- z stop 5 + time stop 6x half-life: 59.4% / +$1,064 / -$288 / 1.57 / 11.83 / -11.06 / 2.54 / 419 / 1.15 / 0.09
- ML gate p>=0.5: 58.6% / +$1,088 / -$291 / 1.53 / 12.12 / -11.20 / 2.46 / 442 / 1.14 / 0.09 (nested: 58.0% / +$849 / -$291)
- $10 target: 61.0% / +$778 / -$267 / 1.34 / 9.90 / -11.60 / 1.52 / 513 / 0.94 / 0.05
core17 (baseline 57.8% / +$1,067 / -$330 / 1.59 / 11.43 / -9.85 / 2.45 / 436 / 1.21 / 0.09):
- z stop 5 + time stop 6x: 59.5% / +$1,069 / -$318 / 1.65 / 11.32 / -10.04 / 2.66 / 402 / 1.22 / 0.09
- ML gate p>=0.5: 59.3% / +$1,218 / -$318 / 1.68 / 11.88 / -10.28 / 2.85 / 427 / 1.33 / 0.12 (nested: 58.9% / +$1,158 / -$318)
- $8 target, no z/$ stop, 6x time stop: 63.7% / +$729 / -$248 / 1.38 / 8.66 / -10.95 / 1.53 / 476 / 1.04 / 0.06

## Recommendation (user decides)
Realistic ceiling is ~59-61% while keeping profit and drawdown; 63-64% costs ~30% of net; 67-69% costs 65-90%.
If a change is wanted, the most consistent one is z stop 4 -> 5 with time stop 3x -> 6x half-life (+1.7-1.8 win-rate
points, net and DD about unchanged on both universes). It is one of ~500 tries and the nested stop-family pick did not
find it, so treat it as a candidate for paper shadow-testing, not a proven improvement (DSR 0.09, all DSR < 0.2).
Caveat on the ML gate: probabilities come from per-pair simulated signals (same pipeline as statarb_ml.py), exist
only after enough training trades, and block a whole signal episode below the threshold.
