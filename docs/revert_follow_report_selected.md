# Revert grid, user's design: follow the price, $ target per pair, hold (no stop), 1:1, stocks only - set 'selected'

Tickers: LITE, DELL, MU, AMD (high-beta selection, research/beta_rank.py / config/revert_selection.json)

Bonds are not traded. Edge bar: DSR >= 0.95, >= 30 trades, >= 20 days. Series passing: **0** of 48.

**Holding with no exit means the mark-to-market drawdown and the open (stuck) P&L are the key risk:** the realized column only counts pairs that reached their target.

- 60m: OOS 2024-07-01 -> 2026-11-27, 12 series, 108 combos, max DSR 0.250
- 1000T_long: OOS 2026-10-23 -> 2026-11-30, 12 series, 108 combos, max DSR 0.141
- 5m: OOS 2026-10-02 -> 2026-11-27, 12 series, 108 combos, max DSR 0.089
- daily: OOS 2013-01-01 -> 2026-11-27, 12 series, 108 combos, max DSR 0.191

## Totals by variant (walk-forward OOS, sum over pairs)

```
   dataset                             variant  trades  net_realized  open_stuck   total    beta  revert   costs  max_dsr
1000T_long               beta-capture QQQ grid    1214        5344.0     -7528.0 -2185.0    -6.0    93.0 -2271.0      0.0
1000T_long beta-capture QQQ grid + bond filter    1055        5745.0     -7532.0 -1787.0    59.0   137.0 -1983.0      0.0
1000T_long                         spread grid    1639        7595.0    -12052.0 -4457.0 -2146.0   891.0 -3203.0      0.0
        5m               beta-capture QQQ grid     997        5407.0     -7933.0 -2526.0   473.0 -1022.0 -1977.0      0.0
        5m beta-capture QQQ grid + bond filter     943        6149.0     -8798.0 -2648.0   627.0 -1411.0 -1865.0      0.0
        5m                         spread grid    2107       11022.0    -15883.0 -4861.0   810.0 -1247.0 -4424.0      0.0
       60m               beta-capture QQQ grid    2310       26999.0    -32812.0 -5813.0  -169.0  -977.0 -4667.0      0.0
       60m beta-capture QQQ grid + bond filter    1222       11913.0    -16435.0 -4522.0   229.0 -2474.0 -2276.0      0.0
       60m                         spread grid    2902       33681.0    -39994.0 -6313.0   616.0  -914.0 -6015.0      0.0
     daily               beta-capture QQQ grid    2204       17644.0    -22003.0 -4359.0 -1077.0   347.0 -3628.0      0.0
     daily beta-capture QQQ grid + bond filter    1402       10321.0    -14684.0 -4363.0 -1804.0  -499.0 -2061.0      0.0
     daily                         spread grid    2498       24044.0    -30871.0 -6827.0 -4513.0  2202.0 -4515.0      0.0
```

## Stock leg vs QQQ leg (walk-forward OOS; each leg net of its own fees)

```
   dataset                             variant pair  stock_leg_realized  qqq_leg_realized  stock_leg_open  qqq_leg_open  funding  share_stock_gain_gt_qqq_loss  share_stock_leg_positive
       60m               beta-capture QQQ grid LITE            13182.71             82.36       -11215.89       -755.30  -388.87                          0.67                      0.71
       60m                         spread grid LITE            13986.82            417.43       -13901.49      -1000.74  -457.93                          0.66                      0.70
       60m beta-capture QQQ grid + bond filter LITE             4919.94            113.42        -6831.87       -466.46  -181.88                          0.57                      0.63
       60m               beta-capture QQQ grid DELL             3350.91            902.59        -4352.52      -1434.45  -262.66                          0.48                      0.57
       60m                         spread grid DELL             3800.27           1499.17        -4456.62      -1567.46  -298.88                          0.49                      0.57
       60m beta-capture QQQ grid + bond filter DELL              525.16           1457.21        -1158.93      -1570.21  -167.40                          0.38                      0.50
       60m               beta-capture QQQ grid   MU             6412.13            -59.11       -10898.04        118.05  -362.21                          0.55                      0.61
       60m                         spread grid   MU             9794.30           -443.28       -12573.70       -213.50  -448.34                          0.63                      0.67
       60m beta-capture QQQ grid + bond filter   MU             3377.29           -230.72        -3548.50       -402.50  -147.78                          0.57                      0.62
       60m               beta-capture QQQ grid  AMD             2796.60            859.04        -1869.97      -1722.89  -195.25                          0.51                      0.57
       60m                         spread grid  AMD             4671.60            688.94        -4583.81       -892.17  -333.81                          0.55                      0.61
       60m beta-capture QQQ grid + bond filter  AMD             1125.54            927.02          -70.18      -2044.12  -146.85                          0.45                      0.57
1000T_long               beta-capture QQQ grid LITE             2719.50           -785.99        -2717.59        566.12   -15.63                          0.73                      0.73
1000T_long                         spread grid LITE             3443.87           -835.12        -5465.68        846.67   -18.90                          0.78                      0.79
1000T_long beta-capture QQQ grid + bond filter LITE             2363.15           -763.78        -2410.12        531.50   -13.04                          0.71                      0.71
1000T_long               beta-capture QQQ grid DELL             1260.23           -569.95        -1235.60        424.73   -14.81                          0.62                      0.65
1000T_long                         spread grid DELL             1908.62           -454.44        -2115.99        563.67   -25.09                          0.57                      0.66
1000T_long beta-capture QQQ grid + bond filter DELL             1080.65           -440.84        -1224.42        345.82   -11.11                          0.64                      0.67
1000T_long               beta-capture QQQ grid   MU             2084.07           -921.02        -3108.22        704.08   -14.78                          0.78                      0.82
1000T_long                         spread grid   MU             3397.67          -1209.78        -4555.68       1035.39   -25.17                          0.79                      0.80
1000T_long beta-capture QQQ grid + bond filter   MU             2948.56          -1080.57        -3381.01        844.61   -19.39                          0.77                      0.80
1000T_long               beta-capture QQQ grid  AMD             1956.18           -363.13        -2684.33        553.89   -22.35                          0.68                      0.69
1000T_long                         spread grid  AMD             1834.08           -442.66        -3026.00        709.69   -22.23                          0.68                      0.70
1000T_long beta-capture QQQ grid + bond filter  AMD             2194.50           -520.70        -2925.90        719.06   -23.56                          0.70                      0.71
        5m               beta-capture QQQ grid LITE             3425.12          -1041.72        -3645.33        910.93   -17.57                          0.72                      0.73
        5m                         spread grid LITE             4305.77          -1330.66        -6234.78        820.42   -26.16                          0.74                      0.84
        5m beta-capture QQQ grid + bond filter LITE             3210.59          -1063.51        -3368.71        791.69   -16.56                          0.73                      0.75
        5m               beta-capture QQQ grid DELL             1263.63           -293.48        -1805.08        479.68   -17.41                          0.53                      0.57
        5m                         spread grid DELL             3599.26          -1252.45        -3841.04        833.37   -41.58                          0.68                      0.70
        5m beta-capture QQQ grid + bond filter DELL             1662.56           -399.20        -1739.15        401.37   -19.83                          0.50                      0.54
        5m               beta-capture QQQ grid   MU             2516.31          -1025.98        -2962.85        641.33   -20.51                          0.78                      0.80
        5m                         spread grid   MU             6633.04          -1974.74        -6799.35       1270.25   -48.74                          0.77                      0.78
        5m beta-capture QQQ grid + bond filter   MU             2764.71          -1128.01        -3769.34        874.02   -17.64                          0.78                      0.80
        5m               beta-capture QQQ grid  AMD             1157.23           -568.79        -1931.49        421.87   -11.93                          0.74                      0.75
        5m                         spread grid  AMD             2300.26          -1198.57        -2599.37        744.01   -19.70                          0.74                      0.75
        5m beta-capture QQQ grid + bond filter  AMD             1636.03           -506.91        -2509.55        566.49   -17.45                          0.72                      0.75
     daily               beta-capture QQQ grid LITE             3389.71           2244.52        -2157.82      -3563.48  -415.29                          0.43                      0.52
     daily                         spread grid LITE             7270.60           1857.39        -4922.94      -3544.73  -599.78                          0.50                      0.58
     daily beta-capture QQQ grid + bond filter LITE             1705.83            972.49        -1891.57      -2071.13  -301.69                          0.37                      0.49
     daily               beta-capture QQQ grid DELL              986.33           3322.49         -493.41      -4455.25  -425.55                          0.33                      0.44
     daily                         spread grid DELL             2170.92           3761.11        -1992.96      -4641.68  -519.85                          0.36                      0.45
     daily beta-capture QQQ grid + bond filter DELL              311.75           1881.95          252.56      -3011.82  -147.71                          0.30                      0.44
     daily               beta-capture QQQ grid   MU             2982.51           1997.23        -3383.06      -3287.95  -588.72                          0.35                      0.50
     daily                         spread grid   MU             3796.78           2137.57        -6587.06      -3188.55  -748.63                          0.36                      0.50
     daily beta-capture QQQ grid + bond filter   MU             2485.67            840.16        -1748.09      -2908.15  -459.09                          0.27                      0.48
     daily               beta-capture QQQ grid  AMD             1061.42           3113.56           89.07      -4149.32  -625.86                          0.33                      0.45
     daily                         spread grid  AMD             1021.90           3614.98         -781.42      -4273.19  -657.09                          0.33                      0.44
     daily beta-capture QQQ grid + bond filter  AMD              172.67           2711.83         1546.84      -4347.42  -358.14                          0.27                      0.44
```

### 60m / beta-capture QQQ grid (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
LITE     754      0.86           1.07      13093.76       -12188.76   905.01    -3096.94        -3362.80              16  -1452.12     4088.95               -1731.83    0.20 0.25              0.02                 8.0
DELL     515      0.78           0.70       4140.05        -5936.17 -1796.12    -2179.32        -1474.38              16   -470.71     -431.59                -893.82   -0.96 0.01              0.02                 8.0
  MU     519      0.80           0.56       6199.23       -10988.42 -4789.18    -6148.87        -5724.34              16   1304.56    -4926.08               -1167.66   -0.91 0.01              0.02                 8.0
 AMD     522      0.80           0.96       3565.91        -3698.38  -132.47    -1221.20        -1048.75              16    449.04      291.75                -873.26   -0.10 0.13              0.02                 4.0
```

### 60m / spread grid (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
LITE     968      0.88           0.94      14182.77       -15138.68  -955.91    -3523.10        -4074.76              16  -1407.09     2543.45               -2092.27   -0.25 0.09              0.02                 4.0
DELL     585      0.79           0.83       5144.06        -6167.57 -1023.51    -1342.12        -1452.32              16   -918.53      955.98               -1060.96   -0.55 0.03              0.02                 8.0
  MU     773      0.84           0.70       9152.46       -13036.98 -3884.52    -4463.17        -5477.84              16   2017.97    -4158.62               -1743.87   -0.93 0.01              0.02                 4.0
 AMD     576      0.80           0.92       5201.73        -5650.98  -449.26    -1540.81        -1803.05              16    923.26     -254.74               -1117.78   -0.23 0.09              0.02                 8.0
```

### 60m / beta-capture QQQ grid + bond filter (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
LITE     368      0.81           0.67       4974.60        -7421.45 -2446.85    -3026.84        -2513.86              16   -493.88    -1246.59                -706.37   -0.67 0.02              0.02                 4.0
DELL     258      0.72           0.68       1884.16        -2798.33  -914.18    -1101.81         -825.14              16   -217.44     -246.43                -450.31   -1.03 0.01              0.02                16.0
  MU     372      0.84           0.76       3078.68        -4030.89  -952.20    -1672.07        -2185.08              16    949.01    -1200.04                -701.18   -0.33 0.07              0.02                 4.0
 AMD     224      0.69           0.91       1975.83        -2184.41  -208.59     -725.02         -546.33              16     -9.02      218.72                -418.28   -0.29 0.08              0.02                16.0
```

### 1000T_long / beta-capture QQQ grid (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
LITE     245      0.77           0.89       1924.43        -2158.02  -233.59     -971.23        -1075.20              16    373.81     -123.85                -483.55   -0.76 0.14              0.01                 8.0
DELL     348      0.84           0.83        679.41         -814.80  -135.40     -626.88         -501.98              16     82.41      323.64                -541.44   -2.03 0.07              0.01                 2.0
  MU     348      0.82           0.48       1156.36        -2412.23 -1255.87    -1482.62         -964.84              16     10.86     -518.23                -748.50   -4.35 0.00              0.01                 4.0
 AMD     273      0.76           0.74       1583.61        -2143.35  -559.74     -775.49         -944.62              16   -473.57      411.00                -497.17   -3.42 0.02              0.00                 8.0
```

### 1000T_long / spread grid (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
LITE     549      0.86           0.56       2598.73        -4627.88 -2029.15    -2608.96        -2035.15              16   -893.62      -55.42               -1080.11   -5.42 0.00              0.01                 2.0
DELL     261      0.68           0.92       1437.65        -1560.87  -123.22     -596.46         -577.41              16   -443.61      750.72                -430.33   -1.40 0.09              0.00                 8.0
  MU     516      0.84           0.62       2176.23        -3533.80 -1357.57    -1744.84        -1217.92              16   -263.92       32.40               -1126.05   -4.56 0.00              0.01                 2.0
 AMD     313      0.78           0.59       1382.16        -2329.28  -947.13    -1049.73         -950.47              16   -544.39      163.78                -566.51   -4.78 0.01              0.01                 8.0
```

### 1000T_long / beta-capture QQQ grid + bond filter (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl   total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
LITE     205      0.76           0.85       1592.03        -1884.33 -292.30     -801.86         -905.83              16    342.68     -235.32                -399.66   -1.16 0.11              0.01                 8.0
DELL     248      0.81           0.72        631.51         -881.40 -249.89     -617.65         -488.26              16     60.96       79.49                -390.35   -2.10 0.05              0.01                 4.0
  MU     329      0.81           0.73       1858.08        -2545.87 -687.80     -829.27         -911.33              16    146.85     -133.51                -701.14   -2.98 0.02              0.00                 8.0
 AMD     273      0.75           0.75       1663.75        -2220.34 -556.59     -806.92         -939.33              16   -491.18      426.58                -491.99   -2.70 0.05              0.00                 8.0
```

### 5m / beta-capture QQQ grid (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl   total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
LITE     215      0.74           0.87       2376.10        -2744.67 -368.57    -1617.86         -845.13              16    518.02     -438.59                -448.00   -1.19 0.05              0.01                 8.0
DELL     221      0.69           0.72        964.29        -1336.94 -372.65     -570.20         -440.79              16   -109.11      107.63                -371.17   -3.82 0.00              0.01                 4.0
  MU     304      0.82           0.64       1483.79        -2335.50 -851.71    -1358.32         -770.13              15    266.20     -419.58                -698.33   -2.25 0.01              0.01                 4.0
 AMD     257      0.85           0.38        582.93        -1516.04 -933.11    -1055.26         -839.18              12   -201.95     -271.39                -459.78   -4.59 0.00              0.01                 2.0
```

### 5m / spread grid (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
LITE     711      0.79           0.55       2965.29        -5430.68 -2465.40    -3343.41        -1885.90              16    -64.98     -798.02               -1602.40   -5.02 0.00              0.01                 2.0
DELL     513      0.80           0.77       2324.52        -3026.96  -702.44     -952.94         -807.80              16    -38.70      260.46                -924.20   -6.72 0.00              0.00                 4.0
  MU     457      0.77           0.83       4642.14        -5561.68  -919.54    -1321.93        -1456.30              16   1003.00     -815.58               -1106.95   -2.39 0.01              0.01                 8.0
 AMD     426      0.86           0.59       1090.40        -1863.78  -773.37     -920.03         -820.79              16    -89.58      106.34                -790.13   -3.18 0.01              0.01                 2.0
```

### 5m / beta-capture QQQ grid + bond filter (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
LITE     222      0.77           0.83       2139.63        -2586.14  -446.51    -1694.26         -776.98              16    847.02     -832.31                -461.22   -1.50 0.04              0.01                 8.0
DELL     192      0.65           0.93       1256.92        -1351.17   -94.25     -469.51         -446.98              16    -94.54      327.96                -327.66   -0.66 0.09              0.01                 8.0
  MU     284      0.82           0.56       1630.01        -2906.27 -1276.26    -1634.66        -1374.44              16    141.04     -785.98                -631.32   -3.44 0.00              0.00                 8.0
 AMD     245      0.80           0.58       1122.82        -1954.23  -831.40     -960.54         -944.12              16   -266.08     -120.91                -444.41   -3.93 0.00              0.00                 4.0
```

### daily / beta-capture QQQ grid (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
LITE     551      0.78           0.91       5334.89        -5837.25  -502.36    -2214.03        -1818.27              16   -542.39      887.80                -847.78   -0.09 0.11              0.04                 8.0
DELL     475      0.81           0.79       3959.00        -5024.40 -1065.40    -2541.37        -2359.74              16   -700.15      396.44                -761.69   -0.18 0.06              0.04                 8.0
  MU     581      0.72           0.67       4616.33        -6896.32 -2279.99    -5180.87        -3938.36              16    -14.33    -1261.53               -1004.13   -0.21 0.05              0.04                 8.0
 AMD     597      0.73           0.88       3733.95        -4245.08  -511.13    -1540.61        -1858.54              16    179.85      323.84               -1014.83   -0.10 0.11              0.04                 8.0
```

### daily / spread grid (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
LITE     661      0.79           1.01       8749.17        -8688.63    60.54    -4826.44        -4681.54              16  -1705.30     3018.73               -1252.89    0.00 0.19              0.04                 8.0
DELL     577      0.84           0.82       5519.68        -6742.14 -1222.46    -1944.27        -2637.64              16  -1073.82      798.75                -947.39   -0.21 0.05              0.04                 8.0
  MU     621      0.73           0.55       5536.73       -10126.62 -4589.89    -6104.89        -5599.42              16  -1881.87    -1496.34               -1211.68   -0.45 0.01              0.04                 8.0
 AMD     639      0.75           0.80       4238.30        -5313.11 -1074.82    -1991.71        -2264.38              16    147.73     -119.37               -1103.17   -0.19 0.05              0.04                 8.0
```

### daily / beta-capture QQQ grid + bond filter (walk-forward OOS)

```
pair  trades  win_rate  profit_factor  net_realized  open_stuck_pnl    total  max_dd_mtm  worst_open_pnl  max_open_pairs  beta_pnl  revert_pnl  cost_fill_funding_pnl  sharpe  dsr  most_picked_step  most_picked_target
LITE     329      0.71           0.62       2545.01        -4131.09 -1586.08    -2521.20        -1680.52              16    -47.54    -1030.71                -507.83   -0.38 0.01              0.04                 8.0
DELL     278      0.80           0.74       2048.10        -2761.37  -713.26    -1081.11         -901.48              16   -599.40      194.23                -308.10   -0.34 0.02              0.04                 8.0
  MU     390      0.62           0.64       3112.99        -4902.49 -1789.50    -2763.75         -946.55              16   -520.28     -588.54                -680.69   -0.48 0.01              0.04                 8.0
 AMD     405      0.67           0.91       2614.57        -2888.79  -274.22     -633.12         -758.95              16   -636.38      926.29                -564.13   -0.13 0.09              0.04                 8.0
```

## 24/7 run (one grid from OOS start to today, most-picked params, never reset)

```
   dataset                             variant pair  h24_trades_closed  h24_win_rate_closed  h24_net_realized  h24_open_at_end  h24_open_pnl_at_end  h24_total  h24_max_dd_mtm  h24_worst_open_pnl  h24_max_open_pairs
       60m               beta-capture QQQ grid LITE                290                 0.98           4789.46               16             -4006.49     782.97        -4474.35            -6957.62                  16
       60m beta-capture QQQ grid + bond filter LITE                228                 0.96           1965.44               13             -2905.60    -940.16        -5649.24            -6691.43                  16
       60m               beta-capture QQQ grid DELL                250                 0.98           2470.77               16             -2546.29     -75.52        -1180.81            -3229.67                  16
       60m beta-capture QQQ grid + bond filter DELL                100                 0.98           1657.49               16             -1897.89    -240.39        -1729.51            -3086.68                  16
       60m               beta-capture QQQ grid   MU                238                 0.97           3234.09               16             -6443.70   -3209.61        -5844.42            -7924.10                  16
       60m beta-capture QQQ grid + bond filter   MU                175                 0.96           1244.59               16             -4639.43   -3394.84        -7098.55            -7725.58                  16
       60m               beta-capture QQQ grid  AMD                302                 0.97           2044.12               16             -2138.02     -93.90        -1087.83            -2709.79                  16
       60m beta-capture QQQ grid + bond filter  AMD                102                 0.96           1934.57               16             -2081.53    -146.97        -1145.25            -2534.79                  16
1000T_long               beta-capture QQQ grid LITE                136                 1.00           1371.85               16             -1489.12    -117.27         -971.23            -1644.05                  16
1000T_long beta-capture QQQ grid + bond filter LITE                112                 1.00           1191.35               16             -1077.32     114.03         -801.86            -1232.26                  16
1000T_long               beta-capture QQQ grid DELL                174                 1.00            494.66               16              -323.27     171.39         -218.74             -533.67                  16
1000T_long beta-capture QQQ grid + bond filter DELL                103                 1.00            571.10               16              -375.85     195.25         -266.59             -550.21                  16
1000T_long               beta-capture QQQ grid   MU                179                 1.00            786.88               16             -1203.33    -416.45         -933.78            -1466.75                  16
1000T_long beta-capture QQQ grid + bond filter   MU                160                 1.00           1365.71               16             -1809.41    -443.69         -985.01            -1889.85                  16
1000T_long               beta-capture QQQ grid  AMD                 92                 1.00            847.82               16             -1053.69    -205.87         -453.83            -1047.44                  16
1000T_long beta-capture QQQ grid + bond filter  AMD                107                 1.00            974.28               16              -835.33     138.95         -589.61            -1052.74                  16
        5m               beta-capture QQQ grid LITE                142                 1.00           2161.06               16             -3543.27   -1382.21        -2326.53            -3703.78                  16
        5m beta-capture QQQ grid + bond filter LITE                140                 1.00           1823.64               16             -2388.99    -565.35        -1443.42            -2549.51                  16
        5m               beta-capture QQQ grid DELL                 99                 1.00            674.43               16             -1330.90    -656.46         -829.84            -1346.03                  16
        5m beta-capture QQQ grid + bond filter DELL                 78                 1.00            872.91               16              -989.26    -116.36         -504.48             -982.44                  16
        5m               beta-capture QQQ grid   MU                155                 1.00            984.61               16             -2514.11   -1529.50        -1751.65            -2717.52                  16
        5m beta-capture QQQ grid + bond filter   MU                179                 1.00           2104.16               16             -2319.38    -215.22         -989.21            -2388.59                  16
        5m               beta-capture QQQ grid  AMD                195                 0.97            563.82               12              -507.41      56.41         -640.93             -891.62                  16
        5m beta-capture QQQ grid + bond filter  AMD                201                 1.00            999.60               16              -725.19     274.41         -443.65             -857.99                  16
     daily               beta-capture QQQ grid LITE                438                 0.95           6050.28               16             -5548.64     501.64        -3270.01            -6916.33                  16
     daily beta-capture QQQ grid + bond filter LITE                228                 0.93           1889.79               16             -3326.55   -1436.76        -5204.12            -6849.69                  16
     daily               beta-capture QQQ grid DELL                330                 0.92           1855.89               16             -3060.43   -1204.54        -1209.98            -3047.74                  16
     daily beta-capture QQQ grid + bond filter DELL                274                 0.95           1782.67                8             -1449.26     333.40        -1595.58            -2880.26                  16
     daily               beta-capture QQQ grid   MU                358                 0.93           3973.15               16             -6679.06   -2705.91        -4553.00            -7808.50                  16
     daily beta-capture QQQ grid + bond filter   MU                263                 0.92           1886.11               16             -4566.09   -2679.98        -6182.00            -7819.49                  16
     daily               beta-capture QQQ grid  AMD                286                 0.88           1349.97               16             -3047.80   -1697.84        -1697.84            -3033.70                  16
     daily beta-capture QQQ grid + bond filter  AMD                233                 0.90           1203.72               16             -2964.41   -1760.69        -1760.69            -2950.31                  16
```

## TLT readout (analysis only, never traded)

```
   dataset  corr_all  corr_oos  corr_qqq_down  corr_2022  rolling_now  rolling_share_neg  filter_on_share_oos  bonds_opposite_qqq_now
       60m     0.013     0.001         -0.054        NaN       -0.476              0.457                0.468                    True
1000T_long    -0.166    -0.205         -0.195        NaN       -0.084              0.715                0.765                    True
        5m    -0.170    -0.333         -0.297        NaN       -0.661              0.462                0.696                    True
     daily    -0.216    -0.130         -0.280       0.08       -0.157              0.690                0.641                    True
```