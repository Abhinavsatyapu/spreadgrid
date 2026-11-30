# Statistical arbitrage: what the literature says, and which rule each source gives us

Paper-only research for the separate stat-arb strategy (not the QQQ pair grid). Each section is one method
or reference, what it says, and the concrete rule it contributes to `spreadgrid/statarb2.py` /
`research/statarb_v2.py`. The numbers we finally trade are in `docs/statarb_report_v2.md` and
`config/statarb_rules.json`.

## 1. Distance method: Gatev, Goetzmann & Rouwenhorst (2006)
*"Pairs Trading: Performance of a Relative-Value Arbitrage Rule", Review of Financial Studies 19(3).*
<https://doi.org/10.1093/rfs/hhj020>

* Normalise prices, pick partners with the smallest sum of squared distances over a 12-month formation
  window, trade over the next 6 months: open when the spread diverges by 2 historical standard deviations,
  close when prices cross.
* Excess returns of ~11%/yr in 1962-2002, but Do & Faff (2010, FAJ, <https://doi.org/10.2469/faj.v66.n4.1>)
  show the profit fell sharply after 2002 and is thin after costs.
* **Rules we take:** a formation (in-sample) window strictly before the trading window; a 2-sigma entry
  band is the natural centre of the z_in grid (1.5 / 2.0 / 2.5); exit at the mean (z_out = 0) is one of the
  tested exits; profits must be checked net of costs because the edge is small.

## 2. Cointegration: Engle & Granger (1987), Johansen (1991), Vidyamurthy (2004)
* Engle & Granger, "Co-integration and Error Correction", Econometrica 55(2). <https://doi.org/10.2307/1913236>
* Johansen, "Estimation and Hypothesis Testing of Cointegration Vectors in Gaussian VAR Models",
  Econometrica 59(6). <https://doi.org/10.2307/2938278>
* Vidyamurthy, *Pairs Trading: Quantitative Methods and Analysis*, Wiley 2004.
* Two I(1) log prices are cointegrated when `log A - beta log B` is stationary. Engle-Granger: OLS for beta,
  then an ADF test on the residual with the 2-series MacKinnon critical values; Johansen: a VAR-based trace
  test that does not depend on which leg is on the left. Vidyamurthy stresses an economic reason for the
  pair (same industry, same supply chain) before the statistics, and re-testing as relationships break.
* **Rules we take:** pair filter `coint` = Engle-Granger p <= 0.10 on the trailing 900 60m bars (~5 months)
  re-tested every fold; Johansen trace (5% critical value 15.49) is reported for every pair; stock-vs-stock
  pairs are only proposed inside one industry (memory, semis, optical, neocloud, crypto, servers).

## 3. Ornstein-Uhlenbeck half-life and optimal bands: Bertram (2010), Leung & Li (2015), Hudson & Thames
* Bertram, "Analytic solutions for optimal statistical arbitrage trading", Physica A 389(11).
  <https://doi.org/10.1016/j.physa.2010.01.003>
* Leung & Li, *Optimal Mean Reversion Trading*, World Scientific 2015.
* Hudson & Thames ArbitrageLab, cointegration tests and minimum-profit optimisation:
  <https://github.com/hudson-and-thames/arbitragelab/blob/master/docs/source/cointegration_approach/cointegration_tests.rst>,
  <https://hudsonthames.org/minimum-profit-optimization/>
* Fit `ds_t = a + k s_{t-1}`; half-life = -ln 2 / ln(1 + k). A spread that reverts in 5 hours and one that
  takes 5 weeks need different look-backs and holding limits; ArbitrageLab's rule of thumb is that look-back
  windows should not be much shorter than the half-life. Bertram / Leung-Li show the optimal entry band
  shrinks as costs fall and widens as costs rise.
* **Rules we take:** half-life bounds 3-140 bars in the `coint` filter; time stop = k x half-life
  (k in {2, 3}), half-life re-estimated daily on the trailing 450 bars with the beta known at that time;
  z look-back L in {35, 70, 140} bars around the typical 15-50 bar half-lives we measured; entry bands
  tested net of our real costs (7.5 bp per leg per side + funding).

## 4. Hurst exponent
* Hurst (1951); for markets see Lo (1991), "Long-Term Memory in Stock Market Prices", Econometrica 59(5),
  <https://doi.org/10.2307/2938368>.
* H < 0.5 = mean-reverting, 0.5 = random walk, > 0.5 = trending.
* **Rule we take:** `coint` and `loose` pair filters require H < 0.5 on the trailing residual.

## 5. Kalman-filter hedge ratio: Chan (2013), QuantConnect
* Ernest P. Chan, *Algorithmic Trading: Winning Strategies and Their Rationale*, Wiley 2013, ch. 3
  (Kalman filter as a dynamic linear regression; the forecast error / its std is the trading signal).
  <https://www.wiley.com/en-us/Algorithmic+Trading%3A+Winning+Strategies+and+Their+Rationale-p-9781118460146>
* QuantConnect "Kalman Filters and Stat Arb":
  <https://www.quantconnect.com/docs/v2/research-environment/applying-research/kalman-filters-and-stat-arb>
  and the Research-to-Production notebook
  <https://github.com/QuantConnect/Research/blob/master/Research2Production/Python/04%20Kalman%20Filters%20and%20Pairs%20Trading.ipynb>
  (their own published backtest was roughly flat, a useful warning).
* A Kalman filter with states [beta, alpha] treated as random walks updates the hedge ratio every bar
  instead of waiting for a rolling window to roll; less lag than OLS, but it can chase noise.
* **Rule we take:** four hedge-ratio estimators compete in the walk-forward: rolling OLS on returns, scalar
  Kalman on returns (v1), rolling OLS on log price levels (Engle-Granger style), and Chan's 2-state Kalman
  on log price levels. The z-score is always recomputed with today's beta.

## 6. PCA / factor residual s-score: Avellaneda & Lee (2010)
* Avellaneda & Lee, "Statistical arbitrage in the U.S. equities market", Quantitative Finance 10(7).
  <https://doi.org/10.1080/14697680903124632>, preprint <https://math.nyu.edu/~avellane/AvellanedaLeeStatArb20090616.pdf>
* Regress each stock's returns on sector ETFs or PCA factors over 60 days, model the cumulative residual as an
  OU process, and trade the "s-score": open at |s| > 1.25, close long at s > -0.5 and short at s < +0.75,
  only trade residuals whose mean-reversion speed implies a reversion time under ~30 days
  (kappa > 252/30). They report Sharpe ~1.4 for ETF factors in 1997-2007, falling after 2002.
* QQQ vs ticker is the one-factor version of their model: QQQ is the factor, beta is the factor loading,
  the spread is the residual.
* **Rules we take:** lower entry bands (1.5) are in the grid; asymmetric/early exits (z_out = 0.5) are in
  the grid; a mean-reversion speed cut-off (half-life bound) is the `coint` filter; a "cross-back" entry
  option waits for the s-score to turn back inside the band before opening (avoids catching a falling knife).

## 7. Surveys and practitioner walk-throughs
* Krauss, "Statistical arbitrage pairs trading strategies: review and outlook", Journal of Economic Surveys
  31(2) 2017. <https://doi.org/10.1111/joes.12153> - distance, cointegration, time-series, stochastic-control
  and ML approaches; most published edges decay out of sample and with costs.
* Quantopian lecture series (Delaney Mackenzie, Max Margenot), "Introduction to Pairs Trading":
  <https://www.quantrocket.com/codeload/quant-finance-lectures/quant_finance_lectures/Lecture42-Introduction-to-Pairs-Trading.ipynb.html>
  and the YouTube talks "Basic Statistical Arbitrage: Understanding the Math Behind Pairs Trading"
  (Margenot, Quantopian, 2017, <https://www.youtube.com/watch?v=g-qvFjvyqcs>) and
  "Integration, Cointegration, and Stationarity" (<https://www.youtube.com/watch?v=Pn_RiDbK82M>).
  Key warning: scanning many pairs for low p-values creates multiple-comparison bias; prefer pairs with
  an economic reason and correct for the number of tests.
* **Rules we take:** a fixed, economically motivated candidate list (no all-pairs scan); every selection
  step happens on in-sample data only; the deflated Sharpe ratio counts every variant we tried.

## 8. Overfitting control: Bailey & Lopez de Prado
* Bailey & Lopez de Prado, "The Deflated Sharpe Ratio", Journal of Portfolio Management 40(5) 2014.
  <https://doi.org/10.3905/jpm.2014.40.5.094>
* Bailey, Borwein, Lopez de Prado & Zhu, "The Probability of Backtest Overfitting", J. Computational Finance 2017.
  <https://doi.org/10.21314/JCF.2016.322>
* **Rules we take:** walk-forward only (quarterly OOS folds, parameters from data before each fold);
  nested walk-forward for the meta choices (universe, sizing, pair filter, pooled vs per-pair) where each
  fold uses only the earlier OOS track record; DSR against the dispersion of all family Sharpes with
  n_trials = families (lenient) and families x variants (strict); block-bootstrap Sharpe CI;
  the edge bar stays DSR >= 0.95 with >= 30 trades and >= 20 OOS days.

## 9. Bonds and regimes
* QQQ-TLT return correlation was reliably negative before 2021 and roughly zero to positive since (our v1
  analysis). A negative stock-bond correlation is the classic "risk-on / risk-off" regime in which equity
  dispersion mean-reverts faster.
* **Rules we take:** TLT is never traded; two regime filters compete: `bond` (enter only while the
  140-bar QQQ-TLT return correlation is negative) and `calm` (skip entries while QQQ's 35-bar realised
  volatility is in the top 20% of its trailing year, since spreads trend in volatility spikes).

## 10. Execution practice (what makes it "execution grade")
* Both legs at once as one spread order, legging risk measured; taker fees 4.5 bp + 3 bp slippage per leg per
  side on Hyperliquid; funding 6.5%/yr on long notional and +3%/yr on short notional.
* Hard risk outside the statistics: per-pair $ stop, max open pairs, max gross, daily loss kill switch,
  stale-data guard, reconciliation of the position book against the fill log every bar, restart-safe state.
