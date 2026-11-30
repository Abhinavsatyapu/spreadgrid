# Revert grid, user's design: follow the price, $ target per pair, hold (no stop), 1:1, stocks only - set 'previous10'

Tickers: MU, AMD, SNDK, CRWV, DELL, LITE, NVDA, AVGO, WDC, STX

Bonds are not traded. Edge bar: DSR >= 0.95, >= 30 trades, >= 20 days. Series passing: **0** of 120.

**Holding with no exit means the mark-to-market drawdown and the open (stuck) P&L are the key risk:** the realized column only counts pairs that reached their target.

- 60m: OOS 2024-07-01 -> 2026-11-27, 30 series, 270 combos, max DSR 0.433
- 1000T_long: OOS 2026-10-23 -> 2026-11-30, 30 series, 270 combos, max DSR 0.050
- 5m: OOS 2026-10-02 -> 2026-11-27, 30 series, 270 combos, max DSR 0.017
- daily: OOS 2013-01-01 -> 2026-11-27, 30 series, 270 combos, max DSR 0.307

## Totals by variant (walk-forward OOS, sum over pairs)

```
   dataset                             variant  trades  net_realized  open_stuck    total    beta  revert    costs  max_dsr
1000T_long               beta-capture QQQ grid    3020       10399.0    -21633.0 -11234.0   -42.0 -5927.0  -5265.0      0.0
1000T_long beta-capture QQQ grid + bond filter    2562       18743.0    -23826.0  -5083.0   778.0 -1323.0  -4538.0      0.0
1000T_long                         spread grid    3543       18206.0    -29713.0 -11507.0 -1734.0 -3236.0  -6537.0      0.0
        5m               beta-capture QQQ grid    2740       11696.0    -17340.0  -5645.0   712.0 -1637.0  -4720.0      0.0
        5m beta-capture QQQ grid + bond filter    2418       12320.0    -16744.0  -4424.0  1274.0 -1603.0  -4095.0      0.0
        5m                         spread grid    4057       20057.0    -27193.0  -7136.0  2263.0 -1865.0  -7534.0      0.0
       60m               beta-capture QQQ grid    5120       47370.0    -55393.0  -8023.0  2427.0  -901.0  -9549.0      0.0
       60m beta-capture QQQ grid + bond filter    2834       21020.0    -25946.0  -4926.0   346.0  -531.0  -4741.0      0.0
       60m                         spread grid    6341       61105.0    -70725.0  -9621.0  3835.0 -1312.0 -12144.0      0.0
     daily               beta-capture QQQ grid    4746       35783.0    -42340.0  -6557.0 -3167.0  4214.0  -7604.0      0.0
     daily beta-capture QQQ grid + bond filter    2981       21400.0    -29397.0  -7997.0 -4074.0   538.0  -4462.0      0.0
     daily                         spread grid    5271       47480.0    -57828.0 -10348.0 -5358.0  4197.0  -9187.0      0.0
```

## Stock leg vs QQQ leg (walk-forward OOS; each leg net of its own fees)

```
   dataset                             variant pair  stock_leg_realized  qqq_leg_realized  stock_leg_open  qqq_leg_open  funding  share_stock_gain_gt_qqq_loss  share_stock_leg_positive
       60m               beta-capture QQQ grid   MU             6412.13            -59.11       -10898.04        118.05  -362.21                          0.55                      0.61
       60m                         spread grid   MU             9794.30           -443.28       -12573.70       -213.50  -448.34                          0.63                      0.67
       60m beta-capture QQQ grid + bond filter   MU             3377.29           -230.72        -3548.50       -402.50  -147.78                          0.57                      0.62
       60m               beta-capture QQQ grid  AMD             2796.60            859.04        -1869.97      -1722.89  -195.25                          0.51                      0.57
       60m                         spread grid  AMD             4671.60            688.94        -4583.81       -892.17  -333.81                          0.55                      0.61
       60m beta-capture QQQ grid + bond filter  AMD             1125.54            927.02          -70.18      -2044.12  -146.85                          0.45                      0.57
       60m               beta-capture QQQ grid SNDK              810.65           1585.19        -1148.74      -1554.37  -166.78                          0.46                      0.53
       60m                         spread grid SNDK              994.49           2394.90        -1347.28      -2180.23  -207.85                          0.48                      0.56
       60m beta-capture QQQ grid + bond filter SNDK             -383.65           1311.99           27.50       -581.49   -39.90                          0.38                      0.43
       60m               beta-capture QQQ grid CRWV              -27.24           2311.03         -177.12      -2447.42  -173.14                          0.35                      0.52
       60m                         spread grid CRWV              299.33           2559.52         -693.09      -2585.94  -168.67                          0.42                      0.54
       60m beta-capture QQQ grid + bond filter CRWV              136.28            813.68         -365.85       -826.10   -72.74                          0.33                      0.45
       60m               beta-capture QQQ grid DELL             3350.91            902.59        -4352.52      -1434.45  -262.66                          0.48                      0.57
       60m                         spread grid DELL             3800.27           1499.17        -4456.62      -1567.46  -298.88                          0.49                      0.57
       60m beta-capture QQQ grid + bond filter DELL              525.16           1457.21        -1158.93      -1570.21  -167.40                          0.38                      0.50
       60m               beta-capture QQQ grid LITE            13182.71             82.36       -11215.89       -755.30  -388.87                          0.67                      0.71
       60m                         spread grid LITE            13986.82            417.43       -13901.49      -1000.74  -457.93                          0.66                      0.70
       60m beta-capture QQQ grid + bond filter LITE             4919.94            113.42        -6831.87       -466.46  -181.88                          0.57                      0.63
       60m               beta-capture QQQ grid NVDA             -593.48           2732.80          676.17      -3332.20  -223.22                          0.29                      0.41
       60m                         spread grid NVDA             -747.59           2919.31          702.14      -3180.58  -190.56                          0.29                      0.40
       60m beta-capture QQQ grid + bond filter NVDA             -217.14           1517.09          438.00      -1596.90  -107.49                          0.31                      0.43
       60m               beta-capture QQQ grid AVGO             1468.92           1018.91         -617.71      -1829.37  -233.64                          0.48                      0.56
       60m                         spread grid AVGO             1212.34           1638.60        -1675.88      -1318.76  -275.78                          0.49                      0.55
       60m beta-capture QQQ grid + bond filter AVGO              981.18            858.56         -178.22      -1747.44  -196.18                          0.45                      0.54
       60m               beta-capture QQQ grid  WDC             4006.66            850.64        -3477.49      -1467.46  -265.05                          0.48                      0.55
       60m                         spread grid  WDC             5910.02           1043.25        -5773.44      -1405.81  -331.76                          0.47                      0.52
       60m beta-capture QQQ grid + bond filter  WDC              880.23            882.63           -6.66      -1552.04   -90.09                          0.37                      0.48
       60m               beta-capture QQQ grid  STX             6565.49            215.10        -6458.51         20.03  -278.84                          0.60                      0.64
       60m                         spread grid  STX             9533.77            369.13       -10391.42         32.27  -441.79                          0.65                      0.69
       60m beta-capture QQQ grid + bond filter  STX             2230.39            380.90        -2040.01       -731.13  -129.39                          0.50                      0.58
1000T_long               beta-capture QQQ grid   MU             2084.07           -921.02        -3108.22        704.08   -14.78                          0.78                      0.82
1000T_long                         spread grid   MU             3397.67          -1209.78        -4555.68       1035.39   -25.17                          0.79                      0.80
1000T_long beta-capture QQQ grid + bond filter   MU             2948.56          -1080.57        -3381.01        844.61   -19.39                          0.77                      0.80
1000T_long               beta-capture QQQ grid  AMD             1956.18           -363.13        -2684.33        553.89   -22.35                          0.68                      0.69
1000T_long                         spread grid  AMD             1834.08           -442.66        -3026.00        709.69   -22.23                          0.68                      0.70
1000T_long beta-capture QQQ grid + bond filter  AMD             2194.50           -520.70        -2925.90        719.06   -23.56                          0.70                      0.71
1000T_long               beta-capture QQQ grid SNDK             2272.49           -560.21        -9002.74        405.93   -16.15                          0.70                      0.77
1000T_long                         spread grid SNDK             6099.70           -794.73       -11274.65        528.63   -32.73                          0.76                      0.80
1000T_long beta-capture QQQ grid + bond filter SNDK             9477.23           -739.32       -10484.30        322.21   -30.02                          0.75                      0.79
1000T_long               beta-capture QQQ grid CRWV             -196.39            800.13          212.32      -1017.89    -9.14                          0.23                      0.35
1000T_long                         spread grid CRWV             -263.78            914.08          171.51      -1159.77   -12.78                          0.17                      0.31
1000T_long beta-capture QQQ grid + bond filter CRWV             -189.56            726.57          188.46       -951.53    -7.90                          0.23                      0.35
1000T_long               beta-capture QQQ grid DELL             1260.23           -569.95        -1235.60        424.73   -14.81                          0.62                      0.65
1000T_long                         spread grid DELL             1908.62           -454.44        -2115.99        563.67   -25.09                          0.57                      0.66
1000T_long beta-capture QQQ grid + bond filter DELL             1080.65           -440.84        -1224.42        345.82   -11.11                          0.64                      0.67
1000T_long               beta-capture QQQ grid LITE             2719.50           -785.99        -2717.59        566.12   -15.63                          0.73                      0.73
1000T_long                         spread grid LITE             3443.87           -835.12        -5465.68        846.67   -18.90                          0.78                      0.79
1000T_long beta-capture QQQ grid + bond filter LITE             2363.15           -763.78        -2410.12        531.50   -13.04                          0.71                      0.71
1000T_long               beta-capture QQQ grid NVDA             -132.24            573.81          -50.16       -645.05   -12.15                          0.26                      0.37
1000T_long                         spread grid NVDA              -67.11            763.30          -81.67       -978.85   -17.03                          0.18                      0.41
1000T_long beta-capture QQQ grid + bond filter NVDA              -75.21            585.53           -7.91       -866.22   -12.51                          0.25                      0.40
1000T_long               beta-capture QQQ grid AVGO              291.75            416.02         -861.70       -285.29   -19.25                          0.41                      0.44
1000T_long                         spread grid AVGO              388.65            513.73         -910.71       -278.46   -26.20                          0.37                      0.45
1000T_long beta-capture QQQ grid + bond filter AVGO              350.41            372.19         -692.10       -390.30   -18.27                          0.39                      0.50
1000T_long               beta-capture QQQ grid  WDC              932.58           -398.76        -1224.55        219.17   -13.24                          0.59                      0.62
1000T_long                         spread grid  WDC              971.03            -59.86        -1508.83        212.88   -19.87                          0.45                      0.56
1000T_long beta-capture QQQ grid + bond filter  WDC             1068.82           -182.63        -1476.12        139.41   -22.71                          0.44                      0.53
1000T_long               beta-capture QQQ grid  STX             1685.15           -585.87        -2229.55        415.72   -14.26                          0.68                      0.69
1000T_long                         spread grid  STX             2869.25           -669.09        -2650.10        342.36   -19.25                          0.74                      0.75
1000T_long beta-capture QQQ grid + bond filter  STX             2308.03           -657.73        -2475.82        462.06   -16.74                          0.67                      0.69
        5m               beta-capture QQQ grid   MU             2516.31          -1025.98        -2962.85        641.33   -20.51                          0.78                      0.80
        5m                         spread grid   MU             6633.04          -1974.74        -6799.35       1270.25   -48.74                          0.77                      0.78
        5m beta-capture QQQ grid + bond filter   MU             2764.71          -1128.01        -3769.34        874.02   -17.64                          0.78                      0.80
        5m               beta-capture QQQ grid  AMD             1157.23           -568.79        -1931.49        421.87   -11.93                          0.74                      0.75
        5m                         spread grid  AMD             2300.26          -1198.57        -2599.37        744.01   -19.70                          0.74                      0.75
        5m beta-capture QQQ grid + bond filter  AMD             1636.03           -506.91        -2509.55        566.49   -17.45                          0.72                      0.75
        5m               beta-capture QQQ grid SNDK             -358.89            801.44          488.10      -1176.98    -8.41                          0.22                      0.41
        5m                         spread grid SNDK             -492.23           1033.24          362.24       -993.97   -13.41                          0.25                      0.44
        5m beta-capture QQQ grid + bond filter SNDK             -278.45            864.28          237.19       -950.02   -12.07                          0.18                      0.42
        5m               beta-capture QQQ grid CRWV             -237.39            852.22          256.47      -1285.46    -7.87                          0.16                      0.35
        5m                         spread grid CRWV             -269.66           1173.86          296.07      -1342.22   -18.48                          0.24                      0.38
        5m beta-capture QQQ grid + bond filter CRWV             -391.48           1449.75          324.70      -1490.33    -7.68                          0.16                      0.37
        5m               beta-capture QQQ grid DELL             1263.63           -293.48        -1805.08        479.68   -17.41                          0.53                      0.57
        5m                         spread grid DELL             3599.26          -1252.45        -3841.04        833.37   -41.58                          0.68                      0.70
        5m beta-capture QQQ grid + bond filter DELL             1662.56           -399.20        -1739.15        401.37   -19.83                          0.50                      0.54
        5m               beta-capture QQQ grid LITE             3425.12          -1041.72        -3645.33        910.93   -17.57                          0.72                      0.73
        5m                         spread grid LITE             4305.77          -1330.66        -6234.78        820.42   -26.16                          0.74                      0.84
        5m beta-capture QQQ grid + bond filter LITE             3210.59          -1063.51        -3368.71        791.69   -16.56                          0.73                      0.75
        5m               beta-capture QQQ grid NVDA             -481.12           1323.80          249.42      -1557.02   -18.60                          0.18                      0.37
        5m                         spread grid NVDA             -252.87           1062.86          193.41      -1438.98   -21.12                          0.20                      0.40
        5m beta-capture QQQ grid + bond filter NVDA             -353.94            987.28          120.64      -1191.12    -8.19                          0.20                      0.36
        5m               beta-capture QQQ grid AVGO              127.26            487.31         -412.74       -542.39   -26.34                          0.29                      0.46
        5m                         spread grid AVGO               91.00            472.15         -435.07       -557.81   -26.86                          0.26                      0.46
        5m beta-capture QQQ grid + bond filter AVGO               -3.67            527.25         -265.78       -681.42   -21.70                          0.32                      0.49
        5m               beta-capture QQQ grid  WDC             1404.62           -337.63        -2107.35        300.94   -28.27                          0.47                      0.55
        5m                         spread grid  WDC             1696.95           -367.59        -2302.68        410.95   -31.26                          0.55                      0.61
        5m beta-capture QQQ grid + bond filter  WDC              795.70           -209.20         -828.58       -124.16   -17.95                          0.61                      0.67
        5m               beta-capture QQQ grid  STX             3907.58          -1165.69        -4284.78        750.78   -31.91                          0.75                      0.79
        5m                         spread grid  STX             6529.30          -1579.94        -6444.35       1043.69   -52.35                          0.77                      0.78
        5m beta-capture QQQ grid + bond filter  STX             3927.84          -1107.53        -3814.01        776.87   -29.89                          0.73                      0.77
     daily               beta-capture QQQ grid   MU             2982.51           1997.23        -3383.06      -3287.95  -588.72                          0.35                      0.50
     daily                         spread grid   MU             3796.78           2137.57        -6587.06      -3188.55  -748.63                          0.36                      0.50
     daily beta-capture QQQ grid + bond filter   MU             2485.67            840.16        -1748.09      -2908.15  -459.09                          0.27                      0.48
     daily               beta-capture QQQ grid  AMD             1061.42           3113.56           89.07      -4149.32  -625.86                          0.33                      0.45
     daily                         spread grid  AMD             1021.90           3614.98         -781.42      -4273.19  -657.09                          0.33                      0.44
     daily beta-capture QQQ grid + bond filter  AMD              172.67           2711.83         1546.84      -4347.42  -358.14                          0.27                      0.44
     daily               beta-capture QQQ grid SNDK              838.02            270.28         -716.26        230.86  -136.86                          0.50                      0.54
     daily                         spread grid SNDK             1564.15           -726.45        -1601.43        772.32  -211.30                          0.59                      0.59
     daily beta-capture QQQ grid + bond filter SNDK              -75.06            265.01           89.45       -212.07    -4.64                          0.08                      0.23
     daily               beta-capture QQQ grid CRWV               22.97            792.73         -249.50       -677.44   -81.63                          0.37                      0.53
     daily                         spread grid CRWV              -83.97           1369.77         -145.15      -1020.02  -136.64                          0.25                      0.41
     daily beta-capture QQQ grid + bond filter CRWV             -128.51            505.39           77.99       -389.06   -31.29                          0.12                      0.50
     daily               beta-capture QQQ grid DELL              986.33           3322.49         -493.41      -4455.25  -425.55                          0.33                      0.44
     daily                         spread grid DELL             2170.92           3761.11        -1992.96      -4641.68  -519.85                          0.36                      0.45
     daily beta-capture QQQ grid + bond filter DELL              311.75           1881.95          252.56      -3011.82  -147.71                          0.30                      0.44
     daily               beta-capture QQQ grid LITE             3389.71           2244.52        -2157.82      -3563.48  -415.29                          0.43                      0.52
     daily                         spread grid LITE             7270.60           1857.39        -4922.94      -3544.73  -599.78                          0.50                      0.58
     daily beta-capture QQQ grid + bond filter LITE             1705.83            972.49        -1891.57      -2071.13  -301.69                          0.37                      0.49
     daily               beta-capture QQQ grid NVDA            -1017.00           5215.83         1338.14      -6087.53  -475.36                          0.17                      0.37
     daily                         spread grid NVDA            -1064.66           6212.96          830.81      -5872.28  -437.38                          0.16                      0.32
     daily beta-capture QQQ grid + bond filter NVDA             -340.28           3255.38          534.82      -3919.54  -291.41                          0.11                      0.36
     daily               beta-capture QQQ grid AVGO              826.32           3439.11         -102.60      -3881.01  -565.17                          0.24                      0.39
     daily                         spread grid AVGO              350.10           4585.46         -304.23      -4275.22  -631.15                          0.21                      0.35
     daily beta-capture QQQ grid + bond filter AVGO              697.72           2347.87         -151.11      -2745.68  -523.98                          0.17                      0.40
     daily               beta-capture QQQ grid  WDC             1245.83           3509.78         -799.33      -4266.85  -484.60                          0.39                      0.50
     daily                         spread grid  WDC             1424.29           5075.31        -2617.12      -4936.18  -713.00                          0.40                      0.51
     daily beta-capture QQQ grid + bond filter  WDC              196.72           2600.73          -11.44      -4334.88  -417.60                          0.34                      0.52
     daily               beta-capture QQQ grid  STX             1806.32           3254.09        -1409.18      -3444.20  -593.83                          0.35                      0.50
     daily                         spread grid  STX             3259.07           3682.42        -3498.23      -3670.64  -702.90                          0.39                      0.51
     daily beta-capture QQQ grid + bond filter  STX             1114.89           1594.55         -278.94      -2709.55  -349.72                          0.31                      0.50
```

### 60m / beta-capture QQQ grid (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
  MU     519      0.80           0.56       6199.23       -10988.42 -4789.18    -6148.87        -5724.34              16   1304.56    -4926.08               -1167.66   -0.91 0.00              0.02                 8.0
 AMD     522      0.80           0.96       3565.91        -3698.38  -132.47    -1221.20        -1048.75              16    449.04      291.75                -873.26   -0.10 0.09              0.02                 4.0
SNDK     374      0.83           0.83       2325.42        -2799.48  -474.06     -860.35        -1000.08              16    255.44     -166.88                -562.62   -0.52 0.02              0.02                 4.0
CRWV     204      0.69           0.81       2203.27        -2717.15  -513.89     -958.21         -794.99              16    122.91     -236.81                -399.99   -0.66 0.02              0.02                16.0
DELL     515      0.78           0.70       4140.05        -5936.17 -1796.12    -2179.32        -1474.38              16   -470.71     -431.59                -893.82   -0.96 0.00              0.02                 8.0
LITE     754      0.86           1.07      13093.76       -12188.76   905.01    -3096.94        -3362.80              16  -1452.12     4088.95               -1731.83    0.20 0.19              0.02                 8.0
NVDA     529      0.82           0.73       2010.09        -2750.01  -739.92    -1227.17         -733.25              16     32.78       47.16                -819.86   -0.78 0.01              0.02                 4.0
AVGO     546      0.83           0.93       2392.79        -2585.70  -192.90    -1103.22         -697.13              16    -56.94      813.85                -949.81   -0.18 0.08              0.02                 4.0
 WDC     556      0.81           0.93       4748.59        -5101.29  -352.70    -2325.84        -2456.91              16    267.29      333.15                -953.14   -0.17 0.07              0.02                 4.0
 STX     601      0.82           1.01       6690.45        -6627.18    63.27    -3152.11        -3483.79              16   1975.13     -714.66               -1197.21    0.02 0.12              0.02                 4.0
```

### 60m / spread grid (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
  MU     773      0.84           0.70       9152.46       -13036.98 -3884.52    -4463.17        -5477.84              16   2017.97    -4158.62               -1743.87   -0.93 0.01              0.02                 4.0
 AMD     576      0.80           0.92       5201.73        -5650.98  -449.26    -1540.81        -1803.05              16    923.26     -254.74               -1117.78   -0.23 0.06              0.02                 8.0
SNDK     449      0.81           0.91       3290.20        -3636.18  -345.98     -692.48         -953.14              16    412.71      -35.00                -723.68   -0.36 0.04              0.02                16.0
CRWV     254      0.72           0.82       2748.71        -3337.55  -588.85     -917.80         -902.62              16    284.13     -422.78                -450.19   -0.57 0.02              0.02                16.0
DELL     585      0.79           0.83       5144.06        -6167.57 -1023.51    -1342.12        -1452.32              16   -918.53      955.98               -1060.96   -0.55 0.02              0.02                 8.0
LITE     968      0.88           0.94      14182.77       -15138.68  -955.91    -3523.10        -4074.76              16  -1407.09     2543.45               -2092.27   -0.25 0.06              0.02                 4.0
NVDA     538      0.81           0.80       2038.67        -2535.96  -497.29    -1068.16         -842.33              16    109.93      184.13                -791.35   -0.50 0.03              0.02                 4.0
AVGO     626      0.82           0.87       2728.64        -3148.12  -419.48    -1009.02         -830.09              16    362.99      324.88               -1107.35   -0.33 0.05              0.02                 4.0
 WDC     684      0.84           0.93       6840.90        -7398.64  -557.74    -1794.23        -2587.84              16     92.71      521.99               -1172.45   -0.32 0.05              0.02                 4.0
 STX     888      0.86           0.92       9776.40       -10674.44  -898.05    -2562.90        -4245.53              16   1957.03     -970.99               -1884.09   -0.31 0.05              0.02                 4.0
```

### 60m / beta-capture QQQ grid + bond filter (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
  MU     372      0.84           0.76       3078.68        -4030.89  -952.20    -1672.07        -2185.08              16    949.01    -1200.04                -701.18   -0.33 0.05              0.02                 4.0
 AMD     224      0.69           0.91       1975.83        -2184.41  -208.59     -725.02         -546.33              16     -9.02      218.72                -418.28   -0.29 0.05              0.02                16.0
SNDK     182      0.92           1.58        909.18         -574.73   334.45     -193.22         -282.19              10    423.37      128.66                -217.58    0.67 0.43              0.02                 4.0
CRWV     114      0.75           0.75        933.89        -1248.63  -314.73     -670.75         -653.11              16     25.76     -144.91                -195.58   -0.41 0.04              0.02                16.0
DELL     258      0.72           0.68       1884.16        -2798.33  -914.18    -1101.81         -825.14              16   -217.44     -246.43                -450.31   -1.03 0.00              0.02                16.0
LITE     368      0.81           0.67       4974.60        -7421.45 -2446.85    -3026.84        -2513.86              16   -493.88    -1246.59                -706.37   -0.67 0.01              0.02                 4.0
NVDA     300      0.84           1.03       1226.67        -1193.11    33.56     -407.75         -333.23              16    173.41      283.41                -423.26    0.05 0.13              0.02                 4.0
AVGO     416      0.81           0.86       1763.06        -2045.16  -282.10     -984.76         -625.76              16   -130.55      560.84                -712.39   -0.30 0.05              0.01                 4.0
 WDC     296      0.82           1.07       1709.72        -1595.65   114.07     -289.98         -414.35              16   -128.78      641.04                -398.19    0.18 0.18              0.02                 4.0
 STX     304      0.81           0.90       2564.53        -2853.77  -289.25     -873.17        -1443.29              16   -245.41      473.91                -517.74   -0.26 0.05              0.02                 4.0
```

### 1000T_long / beta-capture QQQ grid (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
  MU     348      0.82           0.48       1156.36        -2412.23 -1255.87    -1482.62         -964.84              16     10.86     -518.23                -748.50   -4.35 0.00              0.01                 4.0
 AMD     273      0.76           0.74       1583.61        -2143.35  -559.74     -775.49         -944.62              16   -473.57      411.00                -497.17   -3.42 0.00              0.00                 8.0
SNDK     451      0.83           0.20       1702.95        -8603.63 -6900.68    -7155.43        -5817.26              16   -310.39    -5585.20               -1005.09   -3.92 0.00              0.00                 2.0
CRWV     318      0.87           0.74        596.00         -806.97  -210.97     -287.55         -282.45              16     64.70       72.48                -348.15   -3.68 0.00              0.01                 2.0
DELL     348      0.84           0.83        679.41         -814.80  -135.40     -626.88         -501.98              16     82.41      323.64                -541.44   -2.03 0.02              0.01                 2.0
LITE     245      0.77           0.89       1924.43        -2158.02  -233.59     -971.23        -1075.20              16    373.81     -123.85                -483.55   -0.76 0.04              0.01                 8.0
NVDA     236      0.81           0.63        433.36         -699.14  -265.78     -407.36         -357.81              16    113.78      -72.13                -307.44   -4.38 0.00              0.01                 2.0
AVGO     194      0.70           0.61        703.09        -1161.56  -458.47     -461.78         -338.15              16     25.79     -175.81                -308.44   -8.09 0.00              0.01                 2.0
 WDC     262      0.77           0.52        527.72        -1012.53  -484.81     -505.02         -483.94              16    -26.58      -65.45                -392.78   -7.17 0.00              0.01                 2.0
 STX     345      0.85           0.60       1091.87        -1820.68  -728.81    -1058.40         -997.12              16     97.03     -193.34                -632.50   -3.83 0.00              0.01                 2.0
```

### 1000T_long / spread grid (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
  MU     516      0.84           0.62       2176.23        -3533.80 -1357.57    -1744.84        -1217.92              16   -263.92       32.40               -1126.05   -4.56 0.00              0.01                 2.0
 AMD     313      0.78           0.59       1382.16        -2329.28  -947.13    -1049.73         -950.47              16   -544.39      163.78                -566.51   -4.78 0.00              0.01                 8.0
SNDK     455      0.85           0.49       5286.90       -10760.68 -5473.78    -5757.93        -6061.47              16      4.74    -4393.65               -1084.87   -4.61 0.00              0.01                 8.0
CRWV     326      0.83           0.65        641.51         -992.24  -350.73     -413.27         -285.41              16     46.60      -34.71                -362.62   -4.41 0.00              0.01                 2.0
DELL     261      0.68           0.92       1437.65        -1560.87  -123.22     -596.46         -577.41              16   -443.61      750.72                -430.33   -1.40 0.02              0.00                 8.0
LITE     549      0.86           0.56       2598.73        -4627.88 -2029.15    -2608.96        -2035.15              16   -893.62      -55.42               -1080.11   -5.42 0.00              0.01                 2.0
NVDA     178      0.63           0.66        692.77        -1074.11  -381.35     -454.53         -463.10              16      3.34     -143.79                -240.90   -5.08 0.00              0.01                 8.0
AVGO     215      0.65           0.75        893.86        -1206.85  -312.99     -347.69         -351.17              16     30.91        4.44                -348.35   -5.89 0.00              0.00                 8.0
 WDC     195      0.60           0.69        906.16        -1310.82  -404.66     -490.79         -504.10              16    -80.59      -16.48                -307.59   -4.94 0.00              0.01                 8.0
 STX     535      0.86           0.95       2189.94        -2316.77  -126.83     -803.73         -925.49              16    406.56      456.74                -990.12   -0.60 0.05              0.01                 2.0
```

### 1000T_long / beta-capture QQQ grid + bond filter (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
  MU     329      0.81           0.73       1858.08        -2545.87  -687.80     -829.27         -911.33              16    146.85     -133.51                -701.14   -2.98 0.00              0.00                 8.0
 AMD     273      0.75           0.75       1663.75        -2220.34  -556.59     -806.92         -939.33              16   -491.18      426.58                -491.99   -2.70 0.01              0.00                 8.0
SNDK     405      0.83           0.86       8721.75       -10175.95 -1454.21    -2286.13        -5861.94              16    779.44    -1300.41                -933.23   -2.68 0.01              0.00                 8.0
CRWV     292      0.87           0.69        530.04         -764.00  -233.96     -276.14         -282.45              16     31.29       53.42                -318.67   -4.18 0.00              0.00                 2.0
DELL     248      0.81           0.72        631.51         -881.40  -249.89     -617.65         -488.26              16     60.96       79.49                -390.35   -2.10 0.01              0.01                 4.0
LITE     205      0.76           0.85       1592.03        -1884.33  -292.30     -801.86         -905.83              16    342.68     -235.32                -399.66   -1.16 0.03              0.01                 8.0
NVDA     204      0.75           0.58        503.60         -879.94  -376.33     -489.55         -466.56              16    -34.03      -75.03                -267.27   -6.99 0.00              0.01                 2.0
AVGO     157      0.64           0.66        718.58        -1096.64  -378.06     -388.15         -337.37              16     22.22     -148.21                -252.06   -8.63 0.00              0.01                 8.0
 WDC     198      0.57           0.65        881.92        -1355.15  -473.23     -520.45         -462.61              16    -75.50      -86.27                -311.46   -7.50 0.00              0.00                 8.0
 STX     251      0.77           0.81       1642.08        -2022.28  -380.20    -1016.26        -1014.50              16     -4.42       96.75                -472.53   -1.84 0.02              0.00                 8.0
```

### 5m / beta-capture QQQ grid (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl   total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
  MU     304      0.82           0.64       1483.79        -2335.50 -851.71    -1358.32         -770.13              15    266.20     -419.58                -698.33   -2.25 0.00              0.01                 4.0
 AMD     257      0.85           0.38        582.93        -1516.04 -933.11    -1055.26         -839.18              12   -201.95     -271.39                -459.78   -4.59 0.00              0.01                 2.0
SNDK     256      0.79           0.63        437.55         -692.29 -254.73     -351.16         -161.94              16    -52.77      110.25                -312.21   -3.46 0.00              0.01                 2.0
CRWV     255      0.79           0.59        612.07        -1034.10 -422.03     -515.71         -212.73              16   -158.52       21.03                -284.55   -3.73 0.00              0.01                 2.0
DELL     221      0.69           0.72        964.29        -1336.94 -372.65     -570.20         -440.79              16   -109.11      107.63                -371.17   -3.82 0.00              0.01                 4.0
LITE     215      0.74           0.87       2376.10        -2744.67 -368.57    -1617.86         -845.13              16    518.02     -438.59                -448.00   -1.19 0.01              0.01                 8.0
NVDA     253      0.75           0.64        836.08        -1319.60 -483.52     -488.26         -409.87              16     31.55     -166.05                -349.02   -8.84 0.00              0.01                 4.0
AVGO     192      0.61           0.66        611.87         -978.76 -366.89     -406.92         -237.83              16     22.58      -70.08                -319.40   -5.95 0.00              0.01                 8.0
 WDC     249      0.61           0.59       1062.92        -1830.60 -767.68     -820.57         -476.12              16    116.99     -476.47                -408.20   -9.61 0.00              0.00                 8.0
 STX     538      0.82           0.77       2727.97        -3551.99 -824.01    -1020.40        -1182.63              16    278.78      -33.26               -1069.53   -3.70 0.00              0.00                 4.0
```

### 5m / spread grid (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
  MU     457      0.77           0.83       4642.14        -5561.68  -919.54    -1321.93        -1456.30              16   1003.00     -815.58               -1106.95   -2.39 0.00              0.01                 8.0
 AMD     426      0.86           0.59       1090.40        -1863.78  -773.37     -920.03         -820.79              16    -89.58      106.34                -790.13   -3.18 0.00              0.01                 2.0
SNDK     328      0.77           0.84        533.66         -637.79  -104.13     -361.80         -131.48              16    266.09       40.89                -411.10   -1.05 0.01              0.01                 2.0
CRWV     399      0.84           0.85        896.47        -1056.89  -160.42     -375.17         -274.92              16    161.76      138.35                -460.54   -1.06 0.01              0.01                 2.0
DELL     513      0.80           0.77       2324.52        -3026.96  -702.44     -952.94         -807.80              16    -38.70      260.46                -924.20   -6.72 0.00              0.00                 4.0
LITE     711      0.79           0.55       2965.29        -5430.68 -2465.40    -3343.41        -1885.90              16    -64.98     -798.02               -1602.40   -5.02 0.00              0.01                 2.0
NVDA     224      0.71           0.64        802.98        -1259.68  -456.70     -536.69         -441.66              16   -128.01      -17.03                -311.66   -5.70 0.00              0.01                 4.0
AVGO     185      0.61           0.56        558.76        -1015.36  -456.60     -470.66         -266.25              16      2.37     -145.79                -313.18   -6.25 0.00              0.01                 4.0
 WDC     259      0.65           0.69       1319.47        -1913.10  -593.63     -705.79         -493.07              16    256.54     -414.13                -436.04   -5.34 0.00              0.01                 8.0
 STX     555      0.81           0.91       4923.21        -5426.88  -503.67     -764.26        -1204.63              16    894.47     -220.72               -1177.42   -3.53 0.00              0.00                 8.0
```

### 5m / beta-capture QQQ grid + bond filter (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
  MU     284      0.82           0.56       1630.01        -2906.27 -1276.26    -1634.66        -1374.44              16    141.04     -785.98                -631.32   -3.44 0.00              0.00                 8.0
 AMD     245      0.80           0.58       1122.82        -1954.23  -831.40     -960.54         -944.12              16   -266.08     -120.91                -444.41   -3.93 0.00              0.00                 4.0
SNDK     219      0.74           0.83        581.67         -720.75  -139.08     -244.96         -180.13              16     12.61      124.45                -276.14   -2.10 0.01              0.01                 2.0
CRWV     259      0.77           0.90       1053.86        -1168.89  -115.04     -255.40         -301.68              16    112.04       63.30                -290.37   -1.27 0.01              0.01                 4.0
DELL     192      0.65           0.93       1256.92        -1351.17   -94.25     -469.51         -446.98              16    -94.54      327.96                -327.66   -0.66 0.02              0.01                 8.0
LITE     222      0.77           0.83       2139.63        -2586.14  -446.51    -1694.26         -776.98              16    847.02     -832.31                -461.22   -1.50 0.01              0.01                 8.0
NVDA     200      0.78           0.59        628.19        -1073.54  -445.34     -457.29         -410.45              16     17.61     -199.19                -263.77   -7.09 0.00              0.01                 2.0
AVGO     173      0.64           0.55        518.54         -963.88  -445.33     -446.01         -257.54              16    -43.73     -118.96                -282.64   -6.01 0.00              0.01                 4.0
 WDC     288      0.80           0.60        581.82         -966.01  -384.19     -455.76         -381.82              16    193.71     -124.50                -453.40   -4.02 0.00              0.01                 2.0
 STX     336      0.75           0.92       2806.77        -3053.49  -246.73     -613.45         -944.37              16    354.12       62.95                -663.79   -1.36 0.01              0.00                 8.0
```

### daily / beta-capture QQQ grid (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
  MU     581      0.72           0.67       4616.33        -6896.32 -2279.99    -5180.87        -3938.36              16    -14.33    -1261.53               -1004.13   -0.21 0.01              0.04                 8.0
 AMD     597      0.73           0.88       3733.95        -4245.08  -511.13    -1540.61        -1858.54              16    179.85      323.84               -1014.83   -0.10 0.04              0.04                 8.0
SNDK      46      0.67           1.88       1028.09         -542.04   486.04     -374.84         -938.30              16    -14.73      694.61                -193.84    0.25 0.31              0.04                32.0
CRWV      38      0.63           0.78        675.45         -868.33  -192.88     -492.98        -1114.08              16     82.68     -150.85                -124.71   -0.12 0.03              0.04                32.0
DELL     475      0.81           0.79       3959.00        -5024.40 -1065.40    -2541.37        -2359.74              16   -700.15      396.44                -761.69   -0.18 0.02              0.04                 8.0
LITE     551      0.78           0.91       5334.89        -5837.25  -502.36    -2214.03        -1818.27              16   -542.39      887.80                -847.78   -0.09 0.04              0.04                 8.0
NVDA     611      0.75           0.79       3675.34        -4701.26 -1025.92    -1311.11         -971.52              16   -739.64      533.04                -819.32   -0.38 0.00              0.04                 8.0
AVGO     600      0.76           0.93       3842.39        -4125.73  -283.35    -1207.95         -862.36              16   -725.58     1391.28                -949.05   -0.09 0.04              0.04                 8.0
 WDC     626      0.75           0.85       4293.51        -5088.67  -795.16    -2603.88        -2102.47              16   -739.35      815.06                -870.88   -0.14 0.03              0.04                 8.0
 STX     621      0.75           0.92       4624.12        -5010.93  -386.81    -3614.02        -3494.08              16     46.99      584.26               -1018.05   -0.04 0.06              0.04                 8.0
```

### daily / spread grid (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
  MU     621      0.73           0.55       5536.73       -10126.62 -4589.89    -6104.89        -5599.42              16  -1881.87    -1496.34               -1211.68   -0.45 0.00              0.04                 8.0
 AMD     639      0.75           0.80       4238.30        -5313.11 -1074.82    -1991.71        -2264.38              16    147.73     -119.37               -1103.17   -0.19 0.02              0.04                 8.0
SNDK      39      0.59           0.81        863.35        -1066.08  -202.72     -402.23        -1229.40              16   -351.60      405.80                -256.93   -0.13 0.03              0.02                32.0
CRWV      51      0.69           0.99       1107.64        -1123.64   -16.00     -396.04        -1198.41              16    273.84      -95.21                -194.64   -0.01 0.07              0.02                32.0
DELL     577      0.84           0.82       5519.68        -6742.14 -1222.46    -1944.27        -2637.64              16  -1073.82      798.75                -947.39   -0.21 0.01              0.04                 8.0
LITE     661      0.79           1.01       8749.17        -8688.63    60.54    -4826.44        -4681.54              16  -1705.30     3018.73               -1252.89    0.00 0.08              0.04                 8.0
NVDA     702      0.79           0.93       4619.80        -4950.35  -330.55    -1036.72         -864.59              16    196.26      291.60                -818.41   -0.09 0.04              0.04                 8.0
AVGO     661      0.79           0.94       4461.95        -4736.99  -275.04    -1067.70         -930.41              16   -537.63     1312.91               -1050.32   -0.07 0.05              0.04                 8.0
 WDC     613      0.75           0.78       5915.98        -7682.68 -1766.70    -2899.58        -3069.35              16   -837.69      161.45               -1090.46   -0.32 0.00              0.04                16.0
 STX     707      0.77           0.88       6467.25        -7397.51  -930.26    -4523.66        -4993.66              16    411.77      -81.40               -1260.64   -0.10 0.04              0.04                 8.0
```

### daily / beta-capture QQQ grid + bond filter (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
  MU     390      0.62           0.64       3112.99        -4902.49 -1789.50    -2763.75         -946.55              16   -520.28     -588.54                -680.69   -0.48 0.00              0.04                 8.0
 AMD     405      0.67           0.91       2614.57        -2888.79  -274.22     -633.12         -758.95              16   -636.38      926.29                -564.13   -0.13 0.03              0.04                 8.0
SNDK      13      0.46           1.45        192.23         -129.53    62.69      -53.17         -158.55               8     34.48       47.40                 -19.18    0.16 0.19              0.04                32.0
CRWV      32      0.56           1.10        358.06         -323.52    34.53     -132.27         -393.74              14    102.01       -2.58                 -64.90    0.06 0.11              0.01                 8.0
DELL     278      0.80           0.74       2048.10        -2761.37  -713.26    -1081.11         -901.48              16   -599.40      194.23                -308.10   -0.34 0.00              0.04                 8.0
LITE     329      0.71           0.62       2545.01        -4131.09 -1586.08    -2521.20        -1680.52              16    -47.54    -1030.71                -507.83   -0.38 0.00              0.04                 8.0
NVDA     390      0.69           0.79       2670.80        -3431.82  -761.02     -886.87         -980.90              16   -470.63      174.66                -465.05   -0.37 0.00              0.04                 8.0
AVGO     353      0.67           0.89       2765.50        -3140.69  -375.19     -817.93         -853.22              16   -281.87      608.05                -701.37   -0.14 0.03              0.04                16.0
 WDC     392      0.61           0.58       2593.42        -4559.90 -1966.48    -2618.92         -967.56              16  -1218.66     -141.97                -605.85   -0.60 0.00              0.04                 8.0
 STX     399      0.66           0.81       2499.36        -3128.12  -628.76     -853.16         -930.10              16   -435.90      351.64                -544.50   -0.34 0.00              0.04                 8.0
```

## 24/7 run (one grid from OOS start to today, most-picked params, never reset)

```
   dataset                             variant pair  h24_trades_closed  h24_win_rate_closed  h24_net_realized  h24_open_at_end  h24_open_pnl_at_end  h24_total  h24_max_dd_mtm  h24_worst_open_pnl  h24_max_open_pairs
       60m               beta-capture QQQ grid   MU                238                 0.97           3234.09               16             -6443.70   -3209.61        -5844.42            -7924.10                  16
       60m beta-capture QQQ grid + bond filter   MU                175                 0.96           1244.59               16             -4639.43   -3394.84        -7098.55            -7725.58                  16
       60m               beta-capture QQQ grid  AMD                302                 0.97           2044.12               16             -2138.02     -93.90        -1087.83            -2709.79                  16
       60m beta-capture QQQ grid + bond filter  AMD                102                 0.96           1934.57               16             -2081.53    -146.97        -1145.25            -2534.79                  16
       60m               beta-capture QQQ grid SNDK                162                 0.98            977.69               16             -1288.20    -310.51         -647.16            -1482.24                  16
       60m beta-capture QQQ grid + bond filter SNDK                193                 0.96           1063.46               13              -432.26     631.20         -528.94             -891.39                  15
       60m               beta-capture QQQ grid CRWV                140                 1.00           2145.00               16             -1708.82     436.18         -523.16            -1715.25                  16
       60m beta-capture QQQ grid + bond filter CRWV                 83                 1.00           1279.14               16             -1463.17    -184.02        -1089.55            -1523.75                  16
       60m               beta-capture QQQ grid DELL                250                 0.98           2470.77               16             -2546.29     -75.52        -1180.81            -3229.67                  16
       60m beta-capture QQQ grid + bond filter DELL                100                 0.98           1657.49               16             -1897.89    -240.39        -1729.51            -3086.68                  16
       60m               beta-capture QQQ grid LITE                290                 0.98           4789.46               16             -4006.49     782.97        -4474.35            -6957.62                  16
       60m beta-capture QQQ grid + bond filter LITE                228                 0.96           1965.44               13             -2905.60    -940.16        -5649.24            -6691.43                  16
       60m               beta-capture QQQ grid NVDA                248                 0.89            787.93               14             -1327.35    -539.42         -943.15            -1504.84                  16
       60m beta-capture QQQ grid + bond filter NVDA                183                 0.92            698.76               10              -995.26    -296.50         -883.51            -1232.65                  16
       60m               beta-capture QQQ grid AVGO                384                 0.95           1915.58               16              -945.76     969.81         -378.54            -1038.91                  16
       60m beta-capture QQQ grid + bond filter AVGO                237                 0.94            961.46               16              -778.07     183.39         -743.07            -1122.05                  16
       60m               beta-capture QQQ grid  WDC                335                 0.96           2156.68               16             -2073.03      83.65        -3136.49            -4248.43                  16
       60m beta-capture QQQ grid + bond filter  WDC                266                 0.97           1539.70               16              -873.78     665.92        -1725.75            -2196.92                  16
       60m               beta-capture QQQ grid  STX                286                 0.97           2100.33               16             -4499.16   -2398.83        -5303.13            -6700.60                  16
       60m beta-capture QQQ grid + bond filter  STX                211                 0.95           1333.91               14             -2736.98   -1403.07        -5773.13            -6394.12                  16
1000T_long               beta-capture QQQ grid   MU                179                 1.00            786.88               16             -1203.33    -416.45         -933.78            -1466.75                  16
1000T_long beta-capture QQQ grid + bond filter   MU                160                 1.00           1365.71               16             -1809.41    -443.69         -985.01            -1889.85                  16
1000T_long               beta-capture QQQ grid  AMD                 92                 1.00            847.82               16             -1053.69    -205.87         -453.83            -1047.44                  16
1000T_long beta-capture QQQ grid + bond filter  AMD                107                 1.00            974.28               16              -835.33     138.95         -589.61            -1052.74                  16
1000T_long               beta-capture QQQ grid SNDK                336                 0.93           1336.08               14             -7907.54   -6571.46        -6803.49            -7920.99                  16
1000T_long beta-capture QQQ grid + bond filter SNDK                255                 1.00           7307.36               16             -9082.29   -1774.93        -2268.45            -9073.38                  16
1000T_long               beta-capture QQQ grid CRWV                181                 1.00            368.24               16              -453.13     -84.88         -322.28             -575.97                  16
1000T_long beta-capture QQQ grid + bond filter CRWV                195                 1.00            419.96               16              -656.80    -236.84         -287.05             -648.35                  16
1000T_long               beta-capture QQQ grid DELL                174                 1.00            494.66               16              -323.27     171.39         -218.74             -533.67                  16
1000T_long beta-capture QQQ grid + bond filter DELL                103                 1.00            571.10               16              -375.85     195.25         -266.59             -550.21                  16
1000T_long               beta-capture QQQ grid LITE                136                 1.00           1371.85               16             -1489.12    -117.27         -971.23            -1644.05                  16
1000T_long beta-capture QQQ grid + bond filter LITE                112                 1.00           1191.35               16             -1077.32     114.03         -801.86            -1232.26                  16
1000T_long               beta-capture QQQ grid NVDA                119                 0.99            184.20               16              -407.09    -222.89         -313.14             -442.58                  16
1000T_long beta-capture QQQ grid + bond filter NVDA                132                 0.99            193.58               11              -274.31     -80.73         -309.38             -414.14                  16
1000T_long               beta-capture QQQ grid AVGO                131                 1.00            194.90               16              -552.10    -357.20         -576.30             -733.99                  16
1000T_long beta-capture QQQ grid + bond filter AVGO                 62                 1.00            468.62               16              -709.54    -240.92         -264.23             -699.17                  16
1000T_long               beta-capture QQQ grid  WDC                138                 0.99            247.65               15              -394.21    -146.56         -220.94             -402.75                  16
1000T_long beta-capture QQQ grid + bond filter  WDC                 38                 1.00            327.95               16              -603.18    -275.23         -311.65             -603.06                  16
1000T_long               beta-capture QQQ grid  STX                161                 0.99            439.15               13              -562.21    -123.07         -562.52             -674.24                  16
1000T_long beta-capture QQQ grid + bond filter  STX                 79                 1.00            892.35               16             -1428.18    -535.83        -1041.28            -1438.92                  16
        5m               beta-capture QQQ grid   MU                155                 1.00            984.61               16             -2514.11   -1529.50        -1751.65            -2717.52                  16
        5m beta-capture QQQ grid + bond filter   MU                179                 1.00           2104.16               16             -2319.38    -215.22         -989.21            -2388.59                  16
        5m               beta-capture QQQ grid  AMD                195                 0.97            563.82               12              -507.41      56.41         -640.93             -891.62                  16
        5m beta-capture QQQ grid + bond filter  AMD                201                 1.00            999.60               16              -725.19     274.41         -443.65             -857.99                  16
        5m               beta-capture QQQ grid SNDK                165                 0.96            262.89               13              -109.51     153.38         -208.89             -328.94                  16
        5m beta-capture QQQ grid + bond filter SNDK                187                 0.98            331.27                7               -45.50     285.76         -193.67             -239.42                  16
        5m               beta-capture QQQ grid CRWV                173                 1.00            412.72               15              -591.94    -179.22         -476.24             -802.34                  16
        5m beta-capture QQQ grid + bond filter CRWV                126                 1.00            687.51               16              -645.12      42.38         -360.58             -765.48                  16
        5m               beta-capture QQQ grid DELL                 99                 1.00            674.43               16             -1330.90    -656.46         -829.84            -1346.03                  16
        5m beta-capture QQQ grid + bond filter DELL                 78                 1.00            872.91               16              -989.26    -116.36         -504.48             -982.44                  16
        5m               beta-capture QQQ grid LITE                142                 1.00           2161.06               16             -3543.27   -1382.21        -2326.53            -3703.78                  16
        5m beta-capture QQQ grid + bond filter LITE                140                 1.00           1823.64               16             -2388.99    -565.35        -1443.42            -2549.51                  16
        5m               beta-capture QQQ grid NVDA                104                 1.00            401.86               16              -439.29     -37.43         -210.98             -471.57                  16
        5m beta-capture QQQ grid + bond filter NVDA                180                 0.98            375.76               16              -168.27     207.50         -154.23             -328.21                  16
        5m               beta-capture QQQ grid AVGO                 67                 1.00            537.84               16              -783.83    -245.99         -259.47             -772.26                  16
        5m beta-capture QQQ grid + bond filter AVGO                 87                 1.00            353.07               16              -708.10    -355.04         -417.41             -696.53                  16
        5m               beta-capture QQQ grid  WDC                 59                 1.00            580.29               16              -607.60     -27.31         -212.14             -623.06                  16
        5m beta-capture QQQ grid + bond filter  WDC                 81                 0.95            136.99               16              -447.28    -310.29         -432.65             -544.13                  16
        5m               beta-capture QQQ grid  STX                283                 1.00           1878.53               16             -1886.04      -7.51         -525.68            -1913.47                  16
        5m beta-capture QQQ grid + bond filter  STX                162                 1.00           1827.39               16             -1484.74     342.65         -307.03            -1482.90                  16
     daily               beta-capture QQQ grid   MU                358                 0.93           3973.15               16             -6679.06   -2705.91        -4553.00            -7808.50                  16
     daily beta-capture QQQ grid + bond filter   MU                263                 0.92           1886.11               16             -4566.09   -2679.98        -6182.00            -7819.49                  16
     daily               beta-capture QQQ grid  AMD                286                 0.88           1349.97               16             -3047.80   -1697.84        -1697.84            -3033.70                  16
     daily beta-capture QQQ grid + bond filter  AMD                233                 0.90           1203.72               16             -2964.41   -1760.69        -1760.69            -2950.31                  16
     daily               beta-capture QQQ grid SNDK                 37                 1.00           1281.05               16             -1222.67      58.38         -364.51            -1406.02                  16
     daily beta-capture QQQ grid + bond filter SNDK                 21                 1.00            784.49               14             -1012.65    -228.16         -878.74            -1438.42                  16
     daily               beta-capture QQQ grid CRWV                 50                 1.00           1541.02               16             -1384.97     156.05         -664.00            -1538.32                  16
     daily beta-capture QQQ grid + bond filter CRWV                 79                 0.94            921.80               16             -1107.78    -185.98         -977.91            -1324.75                  16
     daily               beta-capture QQQ grid DELL                330                 0.92           1855.89               16             -3060.43   -1204.54        -1209.98            -3047.74                  16
     daily beta-capture QQQ grid + bond filter DELL                274                 0.95           1782.67                8             -1449.26     333.40        -1595.58            -2880.26                  16
     daily               beta-capture QQQ grid LITE                438                 0.95           6050.28               16             -5548.64     501.64        -3270.01            -6916.33                  16
     daily beta-capture QQQ grid + bond filter LITE                228                 0.93           1889.79               16             -3326.55   -1436.76        -5204.12            -6849.69                  16
     daily               beta-capture QQQ grid NVDA                387                 0.91           1988.16               16             -3334.51   -1346.35        -1346.35            -3324.00                  16
     daily beta-capture QQQ grid + bond filter NVDA                307                 0.92           1625.13               12             -3000.22   -1375.09        -1826.84            -3236.13                  16
     daily               beta-capture QQQ grid AVGO                285                 0.89            934.99               16             -2415.11   -1480.12        -1480.12            -2402.48                  16
     daily beta-capture QQQ grid + bond filter AVGO                123                 0.89            605.85               16             -2126.21   -1520.36        -1779.57            -2471.64                  16
     daily               beta-capture QQQ grid  WDC                384                 0.93           2757.32               16             -3657.28    -899.96        -1662.01            -4197.59                  16
     daily beta-capture QQQ grid + bond filter  WDC                308                 0.92           2226.61               16             -1508.41     718.19        -2065.68            -4197.59                  16
     daily               beta-capture QQQ grid  STX                384                 0.93           3390.90               16             -5707.93   -2317.03        -3741.40            -6683.76                  16
     daily beta-capture QQQ grid + bond filter  STX                312                 0.96           2686.34               11             -2856.29    -169.95        -4465.69            -6682.39                  16
```

## TLT readout (analysis only, never traded)

```
   dataset  corr_all  corr_oos  corr_qqq_down  corr_2022  rolling_now  rolling_share_neg  filter_on_share_oos  bonds_opposite_qqq_now
       60m     0.013     0.001         -0.054        NaN       -0.476              0.457                0.468                    True
1000T_long    -0.166    -0.205         -0.195        NaN       -0.084              0.715                0.765                    True
        5m    -0.170    -0.333         -0.297        NaN       -0.661              0.462                0.696                    True
     daily    -0.216    -0.130         -0.280       0.08       -0.157              0.690                0.641                    True
```