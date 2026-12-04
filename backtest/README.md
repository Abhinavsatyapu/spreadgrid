# Backtest (Python 3, numpy)
- `mmbt.py` — simulator: replica of server.js grid logic + inventory-aware/AUTO variants, session support for stocks
- `run_par.py 20` — 7 crypto scenarios × 20 seeds + real SOL 90-day path → results.json
- `sweep.py 8` — cap/skew/trend-filter parameter sweep
- `tickers.py` — same settings on $2 / $100 / $3000 tickers + volatility spike
- `stocks_bt.py` — US-stock sessions with overnight gaps (current logic vs AUTO)
- `make_report.py` — builds the HTML report from the json outputs

## Real US-stock backtest (2023, 18 S&P 500 names, 1-minute bars)
```bash
bash fetch_us_minute_data.sh && python3 build_dataset.py   # -> us18.pkl
python3 stocks_real.py     # 8 strategies x 18 stocks, 218 sessions  -> stocks_real.json
python3 wf.py              # walk-forward self-tuning, out-of-sample  -> wf.json (~10 min)
```
Fill model: limit fills only if price trades THROUGH by 1 cent; market orders pay 1 cent; SEC/FINRA fees.

## Rulebook experiment (trend asymmetry + desk rules), Feb-Jul calibrate / Aug-Dec validate
```bash
python3 rules_exp.py   # ~20 min -> rules_exp.json (stage 1 trend tilt, stage 2 desk rules, stage 3 checks)
python3 ablation.py    # ~4 min  -> ablation.json
```

## Book beta-hedge backtest
`python3 hedge_bt.py` — 18-stock book (final rulebook), hedge in an equal-weight index proxy.
Finding: a tight hedge cuts daily P&L swings ~20% but doubles the loss (it cancels the grid's
mean-reversion edge); a tail hedge (only beta-dollars beyond ~5 orders, every 30 min) is roughly
P&L-neutral and trims daily swings ~8% and the worst day slightly. Default in the book: tail hedge.
