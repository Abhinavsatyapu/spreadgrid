# Stat-arb: can we raise "max 8 open pairs"? (research only, live config unchanged)

Script `research/statarb_cap_sweep.py` -> `results/statarb_cap_sweep.json`. Same out-of-sample setup as the
live rule: 60m bars, 2024-07 .. 2026-11, taker 4.5 bp + slippage 3 bp per leg each way, funding, next-bar fills,
unchanged entry/exit rule. Reproduces the published numbers exactly at cap 8 (core17 +$1,067 / DD -$330 / 436
trades; core+scan +$1,013 / DD -$285 / 450 trades). 60 new cells -> DSR deflated over 34,620 trials.

Variants: **base** $150 stop only; **a** live daily kill $150 and gross $12k scaled by cap/8; **b1** each trade
sized x 8/cap (fixed total risk); **b2** full size, stop $150 x 8/cap; **c** half-size new entries while the
portfolio is >= $250 below peak (back to full under $125). A hard "no new entries" brake dead-locks (no trades ->
no recovery) and was dropped.

## Results (base; a is identical because the kill/gross limits never bind - worst day is -$110)

| universe | cap | net $ | max DD $ | win % | PF | Sharpe | DSR | trades | signals missed by cap |
|---|---|---|---|---|---|---|---|---|---|
| core17 | 8 | 1,067 | -330 | 57.8 | 1.59 | 1.21 | 0.08 | 436 | 190 (72 filled later) |
| core17 | 10 | 1,112 | -320 | 56.7 | 1.56 | 1.21 | 0.08 | 476 | 78 |
| core17 | 12 | 983 | -373 | 56.4 | 1.47 | 1.06 | 0.05 | 493 | 22 |
| core17 | 14 / 17 / none | 890 | -421 | 55.7 | 1.42 | 0.96 | 0.04 | 494 | 0-1 |
| core+scan (live) | 8 | 1,013 | -285 | 57.6 | 1.50 | 1.06 | 0.05 | 450 | 322 (106 filled later) |
| core+scan (live) | 10 | 1,022 | -407 | 56.4 | 1.42 | 1.07 | 0.06 | 512 | 159 |
| core+scan (live) | 12 | 604 | -582 | 56.2 | 1.21 | 0.59 | 0.01 | 546 | 59 |
| core+scan (live) | 14 / 17 / none | ~535 | -607..-633 | 56.0 | 1.18 | 0.53 | 0.01 | 555-559 | 0-24 |

Risk-budget variants at cap 10: b1 core17 +$890 / DD -$256, core+scan +$818 / DD -$325; b2 = base at 10;
c core17 +$933 / DD -$263, core+scan +$855 / DD -$321. At caps >= 12 every variant is worse than cap 8 on both
net and risk-adjusted terms (full table in the JSON).

Half-year net, cap 8 vs 10 (core17): 63/23, 538/541, -188/-175, 152/127, 503/597 -> cap 10 wins 3 of 5 halves,
total +$45: a tie, not an edge. core+scan: -11/-81, 388/323, 2/64, 152/127, 482/590.

## Overlap
- Book is >= 8 pairs on 16% (core17) / 21% (core+scan) of bars; average open 5.7-7.2 even with no cap.
- Average correlation of daily P&L between pairs held on the same day: 0.09-0.16; all QQQ legs on the same side in
  26-31% of multi-position bars; ~3.3-4.7 "effective independent bets" at a time. So the book is not one bet most
  of the time, but the bars where it fills up are the stressed, crowded ones - the extra trades taken then are the
  ones that lose (caps 12+ add 50-100 trades and lose $100-$480 net).

## Recommendation (user decides)
- Live paper engine runs core+scan: **keep max 8.** Cap 10 adds +$9 over 29 months and pushes DD to -$407 (over the
  ~$400 bar), win 57.6 -> 56.4 %. Caps 12+ clearly hurt.
- If missing signals matters more than P&L: cap 10 with size x 0.8 (b1) keeps DD at -$325 but costs ~$195 net.
- On core17 alone, cap 10 is acceptable (same Sharpe, DD -$320, win -1.1 pt) but the gain is noise.
