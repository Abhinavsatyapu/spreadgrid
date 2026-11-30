# Revert grid optimization: return / MTM drawdown, nested walk-forward (paper research)

Pairs: the 10 live paper pairs (QQQ vs MU, AMD, SNDK, CRWV, DELL, LITE, NVDA, AVGO, WDC, STX). Bonds never traded.
Selection inside each outer fold uses only earlier data (in-sample return / |MTM max DD|, >= 10 closed trades); the picked config trades the next fold from flat; open positions at the fold end are marked (stuck P&L).
Structured space: 192 configs (user 3x3 step x $target grid x on/off of 5 additions). Random space (for lever discovery): 531 configs over all levers.

## Portfolio totals (sum of 10 pairs, OOS)

```
   dataset     search               mode      total  max_dd_mtm  ret_dd  sharpe   dsr  open_stuck  trades  configs
       60m          -        user design  -7880.623  -14475.846  -0.544  -0.626 0.051  -57044.330    4978        9
       60m structured optimized per pair    630.139   -3074.476   0.205   0.102 0.000  -12431.044    3538      192
       60m structured   optimized pooled   3509.533   -3330.834   1.054   0.410 0.000  -11379.102    2943      192
     daily          -        user design -11866.990  -18079.637  -0.656  -0.511 0.003  -59519.840    4682        9
     daily structured optimized per pair  -3060.579   -6558.671  -0.467  -0.217 0.000   -6135.620    5143      192
     daily structured   optimized pooled  -3639.571   -6312.894  -0.577  -0.196 0.000   -4362.179    5210      192
1000T_long          -        user design -11058.727  -11552.739  -0.957  -5.143 0.000  -21854.383    3015        9
1000T_long structured optimized per pair -11335.436  -11640.778  -0.974  -5.761 0.000  -20859.867    2637      192
1000T_long structured   optimized pooled  -6457.337   -7216.913  -0.895  -4.251 0.000  -24921.065    2452      192
       60m     random optimized per pair  -1825.391   -5191.408  -0.352  -0.212 0.000  -14113.542    3506      531
       60m     random   optimized pooled    928.209   -7934.032   0.117   0.076 0.000   -8483.921    3344      531
     daily     random optimized per pair  -7835.333  -11243.782  -0.697  -0.354 0.000   -9116.061    4461      533
     daily     random   optimized pooled  -1671.381   -3212.362  -0.520  -0.154 0.000   -2665.599    4225      533
1000T_long     random optimized per pair  -3790.125   -4563.895  -0.830  -3.999 0.000  -10662.312    1349      532
1000T_long     random   optimized pooled  -5027.336   -5960.533  -0.843  -4.262 0.000  -14454.757    1207      532
```

## 60m: per pair, user design vs optimized pooled (structured)

```
pair  user_total  user_mtm_dd  user_ret_dd  user_win  user_pf  user_dsr  opt_total  opt_mtm_dd  opt_ret_dd  opt_win  opt_pf  opt_dsr  user_stuck  opt_stuck
  MU    -3593.62     -5763.47        -0.62      0.77     0.66      0.06     929.47     -711.55        1.31     0.83    1.44     0.01   -10702.41   -1347.82
 AMD      229.95     -1131.71         0.20      0.79     1.06      0.36     726.59     -777.67        0.93     0.78    1.46     0.01    -4004.87   -1041.30
SNDK     -309.38      -695.68        -0.44      0.82     0.89      0.00     147.38     -402.29        0.37     0.81    1.13     0.00    -2773.42    -797.13
CRWV     -513.89      -958.21        -0.54      0.69     0.81      0.01    -225.87     -765.42       -0.30     0.77    0.79     0.00    -2717.15    -702.26
DELL    -1820.89     -2179.32        -0.84      0.76     0.70      0.03      95.05     -837.72        0.11     0.80    1.05     0.00    -5958.21   -1301.18
LITE      123.94     -3664.69         0.03      0.85     1.01      0.38    -481.05    -2442.96       -0.20     0.84    0.88     0.00   -13043.05   -2707.65
NVDA     -932.06     -1229.28        -0.76      0.78     0.69      0.00     -61.61     -517.54       -0.12     0.75    0.96     0.00    -2980.33    -876.32
AVGO     -192.90     -1103.22        -0.17      0.83     0.93      0.04     195.41     -636.18        0.31     0.76    1.16     0.00    -2585.70    -477.25
 WDC     -352.70     -2325.84        -0.15      0.81     0.93      0.19     892.02     -476.34        1.87     0.83    1.65     0.00    -5101.29    -905.80
 STX     -519.08     -3561.40        -0.15      0.82     0.93      0.12    1292.14     -522.58        2.47     0.82    1.77     0.01    -7177.89   -1222.38
```

Pooled picks per fold (60m):

- fold 1: step 2%, target $4, trend filter x step 1, bond filter
- fold 2: step 2%, target $4, trend filter x step 1, bond filter
- fold 3: step 0.5%, target $16, trend filter x step 1, time stop bars 140, bond filter
- fold 4: step 1%, target $4, trend filter x step 1, bond filter
- fold 5: step 2%, target $4, trend filter x step 1, bond filter
- fold 6: step 2%, target $4, trend filter x step 1, bond filter
- fold 7: step 1%, target $8, trend filter x step 1, bond filter
- fold 8: step 0.5%, target $8, trend filter x step 1, time stop bars 140, bond filter
- fold 9: step 0.5%, target $8, trend filter x step 1, time stop bars 140, bond filter
- fold 10: step 0.5%, target $8, trend filter x step 1, time stop bars 140, bond filter

Leave-one-out (60m, pooled): P&L and drawdown change when the lever is reset to the user's rule (positive d_total = the lever added P&L; positive d_dd = the lever made the drawdown smaller)

```
    search        lever  folds_used  d_total    d_dd
structured    time stop           4   -164.0  -590.0
structured trend filter          10   4950.0   777.0
structured  bond filter          10   7876.0  8542.0
    random      spacing           5   1926.0 -4206.0
    random  target type           5   1977.0   342.0
    random      tighten           3   -377.0     0.0
    random          cap           3   3417.0  1200.0
    random close oldest           1    164.0    -0.0
    random      entries           1    -58.0     0.0
    random    time stop           5     36.0     0.0
    random    loss stop           2   -183.0     0.0
    random    step stop           4   -189.0     0.0
    random trend filter           9   -686.0   806.0
    random  bond filter           8   2200.0  3183.0
    random       sizing           5   -535.0 -4876.0
```

## daily: per pair, user design vs optimized pooled (structured)

```
pair  user_total  user_mtm_dd  user_ret_dd  user_win  user_pf  user_dsr  opt_total  opt_mtm_dd  opt_ret_dd  opt_win  opt_pf  opt_dsr  user_stuck  opt_stuck
  MU    -1772.83     -4650.45        -0.38      0.67     0.83      0.18    -267.55    -1092.82       -0.24     0.71    0.92     0.00   -10220.84    -400.29
 AMD     -687.09     -1425.13        -0.48      0.63     0.90      0.00    -618.19     -875.82       -0.71     0.68    0.79     0.00    -6461.86    -789.81
SNDK      486.04      -374.84         1.30      0.67     1.88      0.38      15.51     -242.61        0.06     0.54    1.04     0.00     -542.04    -158.59
CRWV     -151.60      -255.16        -0.59      0.64     0.86      0.13    -303.53     -595.39       -0.51     0.45    0.54     0.00    -1065.20    -213.42
DELL    -1347.75     -2498.16        -0.54      0.82     0.79      0.00    -845.65    -1017.44       -0.83     0.62    0.70     0.00    -6386.53    -442.72
LITE     -524.90     -2214.03        -0.24      0.78     0.91      0.28     122.08     -816.75        0.15     0.72    1.05     0.01    -5868.98    -425.36
NVDA    -1443.76     -1464.99        -0.99      0.72     0.77      0.00    -629.37     -858.60       -0.73     0.69    0.79     0.00    -5815.64    -525.26
AVGO     -879.47     -1225.80        -0.72      0.68     0.85      0.00      23.78     -720.60        0.03     0.68    1.01     0.00    -5465.95    -396.16
 WDC    -2707.58     -3679.20        -0.74      0.74     0.69      0.00    -805.52    -1448.40       -0.56     0.69    0.76     0.00    -8584.52    -502.46
 STX    -2838.05     -3842.18        -0.74      0.69     0.69      0.00    -331.15     -908.61       -0.36     0.69    0.89     0.00    -9108.28    -508.11
```

Pooled picks per fold (daily):

- fold 1: step 1%, target 1x spacing, trend filter x step 1, time stop bars 40
- fold 2: step 1%, target 1x spacing, trend filter x step 1, time stop bars 40, bond filter
- fold 3: step 1%, target 1x spacing, trend filter x step 1, time stop bars 40, bond filter
- fold 4: step 1%, target 1x spacing, trend filter x step 1, time stop bars 40, bond filter
- fold 5: step 1%, target 1x spacing, trend filter x step 1, time stop bars 40, bond filter
- fold 6: step 1%, target 1x spacing, trend filter x step 1, time stop bars 40, bond filter
- fold 7: step 4%, target 1x spacing, trend filter x step 1, time stop bars 40
- fold 8: step 2%, target $16, trend filter x step 1, time stop bars 40, bond filter
- fold 9: step 1%, target 1x spacing, trend filter x step 1, time stop bars 40, bond filter
- fold 10: step 2%, target $16, trend filter x step 1, time stop bars 40, bond filter
- fold 11: step 2%, target $16, loss stop x tgt 4, trend filter x step 1, time stop bars 40, bond filter
- fold 12: step 4%, target $32, loss stop x tgt 4, trend filter x step 1, bond filter
- fold 13: step 2%, target $16, loss stop x tgt 4, trend filter x step 1, time stop bars 40, bond filter
- fold 14: step 4%, target $32, loss stop x tgt 4, trend filter x step 1, bond filter

Leave-one-out (daily, pooled): P&L and drawdown change when the lever is reset to the user's rule (positive d_total = the lever added P&L; positive d_dd = the lever made the drawdown smaller)

```
    search        lever  folds_used  d_total   d_dd
structured  target type           8   1934.0 1908.0
structured    time stop          12   3633.0 3652.0
structured    loss stop           4    -94.0   -5.0
structured trend filter          14    658.0 -949.0
structured  bond filter          12   2744.0 3416.0
    random      spacing          11    383.0  340.0
    random  target type           7    786.0  448.0
    random      tighten          12     10.0  100.0
    random          cap           4  -1105.0   17.0
    random close oldest           5      0.0    0.0
    random      entries           8   1442.0 1353.0
    random    time stop          14   1609.0 1707.0
    random    loss stop           6    -16.0    0.0
    random    step stop           9    -55.0 -497.0
    random trend filter          14   3729.0 2299.0
    random  bond filter          10  -1471.0   32.0
    random       sizing           7    133.0  670.0
```

## 1000T_long: per pair, user design vs optimized pooled (structured)

```
pair  user_total  user_mtm_dd  user_ret_dd  user_win  user_pf  user_dsr  opt_total  opt_mtm_dd  opt_ret_dd  opt_win  opt_pf  opt_dsr  user_stuck  opt_stuck
  MU    -1263.21     -1489.96        -0.85      0.81     0.46      0.02    -555.14     -971.44       -0.57     0.83    0.81      0.0    -2331.18   -2945.30
 AMD     -559.74      -775.49        -0.72      0.76     0.74      0.04    -562.12     -806.92       -0.70     0.75    0.75      0.0    -2143.35   -2223.13
SNDK    -7034.71     -7262.02        -0.97      0.79     0.19      0.00   -3563.97    -3731.66       -0.96     0.83    0.59      0.0    -8674.07   -8642.00
CRWV     -147.63      -274.43        -0.54      0.88     0.78      0.03     -84.02     -201.37       -0.42     0.73    0.93      0.0     -667.39   -1143.79
DELL     -147.37      -626.88        -0.24      0.82     0.83      0.10     278.14     -331.41        0.84     0.71    1.26      0.0     -850.70   -1040.83
LITE     -233.59      -971.23        -0.24      0.77     0.89      0.06     -72.81     -801.86       -0.09     0.81    0.97      0.0    -2158.02   -2629.67
NVDA     -260.31      -335.07        -0.78      0.72     0.71      0.00    -323.08     -375.51       -0.86     0.66    0.73      0.0     -889.41   -1166.53
AVGO     -387.40      -390.72        -0.99      0.71     0.68      0.01    -384.05     -415.77       -0.92     0.64    0.70      0.0    -1190.32   -1241.17
 WDC     -484.81      -505.02        -0.96      0.77     0.52      0.00    -512.85     -542.12       -0.95     0.57    0.62      0.0    -1012.53   -1319.77
 STX     -539.96     -1058.40        -0.51      0.85     0.72      0.15    -677.44    -1080.33       -0.63     0.73    0.74      0.0    -1937.42   -2568.86
```

Pooled picks per fold (1000T_long):

- fold 1: step 1%, target $8, bond filter
- fold 2: step 0.5%, target $8, bond filter
- fold 3: step 0.5%, target $8, bond filter
- fold 4: step 0.5%, target $8, bond filter
- fold 5: step 0.25%, target $8, bond filter
- fold 6: step 0.25%, target $8, bond filter

Leave-one-out (1000T_long, pooled): P&L and drawdown change when the lever is reset to the user's rule (positive d_total = the lever added P&L; positive d_dd = the lever made the drawdown smaller)

```
    search        lever  folds_used  d_total   d_dd
structured  bond filter           6    630.0 1105.0
    random      spacing           2    502.0 -281.0
    random  target type           4    370.0  219.0
    random      tighten           2  -1356.0 -837.0
    random          cap           1    528.0  528.0
    random close oldest           1     -2.0    0.0
    random      entries           2      0.0    0.0
    random    time stop           4      0.0    0.0
    random    loss stop           2   -296.0   68.0
    random    step stop           3    178.0  178.0
    random trend filter           2    252.0   89.0
    random  bond filter           6   1658.0 1883.0
    random       sizing           4   -807.0 -750.0
```

## User design vs optimized (60m, the live timeframe): rule by rule

| Rule | User design | Optimized (latest walk-forward pick) | Why / OOS impact (leave-one-out, pooled) |
|---|---|---|---|
| Sizing | 1 ticker share : 1 QQQ share | unchanged | 2 ticker shares or a beta$ QQQ hedge raised MTM drawdown (random search: -$535 P&L, drawdown $4.9k larger) |
| Anchor | follows the price, 3 entries/side | unchanged | ATR spacing added +$1.9k but drawdown $4.2k larger; entries 1 vs 3 ~0 |
| Step | 2% of QQQ | 0.5% (re-picked each fold: 2% early, 0.5% the last 3 folds) | picked in-sample per fold |
| Target | fixed $ per pair ($4-16) | fixed $8 (spacing-multiple target only helped daily: +$1.9k) | picked in-sample per fold |
| Exit for stuck inventory | none (hold) | time stop 140 bars (~20 trading days) in the last 4 folds | 60m: -$0.2k (mixed); daily: +$3.6k and drawdown $3.7k smaller |
| Loss stop / step stop / close-oldest / tighten when loaded | none | not used | no consistent help |
| Trend filter | none | no new entries against QQQ's trend (EMA20/EMA100 gap > 1 step) | +$5.0k, drawdown $0.8k smaller (all 10 folds) |
| Bond filter (TLT never traded) | none | new entries only while 70-bar QQQ-TLT corr < 0 | +$7.9k, drawdown $8.5k smaller (all 10 folds) |
| Cap per side | 8 | 8 | cap 2-4 mixed |

Caveats: (1) the five on/off additions of the structured space were chosen after seeing the random search's
leave-one-out results, so the structured result is optimistic; (2) portfolio DSR is ~0 after deflating by the
192 (531) configs tried: the improvement is mostly lower exposure and smaller stuck inventory, not a proven edge;
(3) daily and 1000-trade bars stay negative after optimization (smaller losses); (4) the live engine runs on
100-trade bars, so the filters would have to be computed on 60m bars inside the engine before going live on paper.

