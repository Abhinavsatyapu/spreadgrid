# Stat-arb: last 12 months OOS (2025-12-01 .. 2026-11-27) - Live vs A vs B (research, `research/statarb_1y.py`)

Same costs/setup as the full OOS study (simulated from 2024-07; stats on bars and trades entered in the window).

| universe | book | trades | win % | net | max DD | PF | Sharpe |
|---|---|---|---|---|---|---|---|
| core+scan | Live | 88 | 65.9 | +$657 | -$172 | 2.61 | 1.63 |
| core+scan | A: z stop 5 + 6x HL | 85 | 70.6 | +$727 | -$168 | 3.10 | 1.92 |
| core+scan | B: ML p>=0.5 | 87 | 69.0 | +$787 | -$168 | 2.85 | 1.93 |
| core17 | Live | 89 | 62.9 | +$693 | -$172 | 2.55 | 1.77 |
| core17 | A | 85 | 65.9 | +$680 | -$168 | 2.84 | 1.85 |
| core17 | B | 87 | 65.5 | +$822 | -$168 | 2.88 | 1.94 |

Live monthly P&L (core+scan): Dec +23, Jan +7, Feb -6, Mar +151, Apr-Sep 0 (no trades: the bond filter - QQQ/TLT
140-bar correlation >= 0 - blocked every entry from April to September 2026), Oct +98, Nov +384.
Core17: Dec +39, Jan +7, Feb -6, Mar +151, Apr-Sep 0, Oct +98, Nov +405.
Caveat: ~85-90 trades in about six active months; the 70% win rate of A here is a good year, not the long-run rate
(full 29-month OOS: A 59.4%).
