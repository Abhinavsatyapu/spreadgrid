# More pairs? Universe-expansion study (Dec 2026, paper research)

Script: `research/statarb_expand.py` -> `results/statarb_expand.json`; liquidity snapshot
`results/statarb_liquidity_snapshot.json` (volume, open interest, impact spread, book depth per HL perp).

Universe on Hyperliquid: 10 perp dexes listed, but only xyz, para and io have live US-stock markets
(flx, vntl, hyna, km, abcd, cash: every market delisted; mkts: BVIV only). 113 equity-like coins, 80 in the
stat-arb scanner after ETF/foreign exclusions; 52 pass the live liquidity gate, 39 pass the strict both-leg gate.
Only new listing since the universe build: para:VAR (~$49k/day, illiquid). 21 tickers are listed on two dexes;
the scanner keeps one venue per ticker (xyz first), which is the more liquid venue for every name except LRCX.

Same live rule, walk-forward scanner, OOS 2024-07 .. 2026-11, liquidity-adjusted slippage, trials 36,133:

| cell | trades | net | max DD | win % | PF | DSR |
|---|---|---|---|---|---|---|
| core17 (live core pairs only) | 436 | 1,055 | -334 | 57.8 | 1.58 | 0.08 |
| hl_live (core + scanner as live today) | 463 | 662 | -382 | 58.1 | 1.25 | 0.01 |
| hl_liq (strict liquidity) | 456 | 502 | -427 | 56.8 | 1.19 | 0.01 |
| hl_liq_q (+ strict quality) | 440 | 884 | -485 | 58.0 | 1.42 | 0.04 |
| hl_liq_q10 (cap 10) | 493 | 832 | -674 | 56.6 | 1.33 | 0.03 |
| us_q (+39 US stocks, not HL-tradeable) | 453 | 618 | -634 | 58.3 | 1.23 | 0.01 |
| us_q10 | 530 | 408 | -796 | 57.4 | 1.12 | 0.01 |

Scanner pairs lost money in every cell. More pairs did not keep win rate / PF / DD; none is promoted.
Book D (paper shadow) = hl_liq_q at the live cap of 8, to collect forward evidence; live book unchanged.
