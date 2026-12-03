import json, html
R = json.load(open("results.json")); S = R["summary"]; C = R["curves"]
T = json.load(open("tickers.json")); K = json.load(open("stocks.json"))

def money(x, d=0):
    if x is None: return "—"
    return f"{'+' if x > 0 else '−' if x < 0 else ''}${abs(x):,.{d}f}"

def cls(x): return "pos" if x and x > 0 else "neg" if x and x < 0 else ""

SC = list(S.keys())
crypto_rows = []
for sc in SC:
    a, h = S[sc]["A. Current bot"], S[sc]["H. AUTO engine"]
    crypto_rows.append(f"""<tr><td>{html.escape(sc)}</td>
      <td class="num {cls(a['pnl'])}">{money(a['pnl'])}</td><td class="num {cls(a['pnl_min'])}">{money(a['pnl_min'])}</td><td class="num">{a['max_inv']:.0f}</td><td class="num">{a['stuck_hrs']:.0f} h</td>
      <td class="num {cls(h['pnl'])}">{money(h['pnl'])}</td><td class="num {cls(h['pnl_min'])}">{money(h['pnl_min'])}</td><td class="num">{h['max_inv']:.1f}</td><td class="num">{h['stuck_hrs']:.0f} h</td></tr>""")

ALL = ["A. Current bot", "B. Current + 80% long hedge", "C. Current + 2-sided hedge band", "D. Hard cap only (5 steps)",
       "E. Cap + inventory skew", "F. Cap + skew + trend filter", "G. F + stop/age unwind", "H. AUTO engine"]
var_rows = []
for st in ALL:
    pn = [S[sc][st]["pnl"] for sc in SC[:-1]]
    wr = min(S[sc][st]["pnl_min"] for sc in SC[:-1])
    mi = max(S[sc][st]["max_inv"] for sc in SC[:-1])
    real = S[SC[-1]][st]
    var_rows.append(f"""<tr><td>{html.escape(st)}</td><td class="num {cls(sum(pn)/len(pn))}">{money(sum(pn)/len(pn))}</td>
      <td class="num {cls(wr)}">{money(wr)}</td><td class="num">{mi:.0f} SOL</td>
      <td class="num {cls(real['pnl'])}">{money(real['pnl'])}</td><td class="num {cls(real['maxdd'])}">{money(real['maxdd'])}</td><td class="num">{real['max_inv']:.0f} SOL</td></tr>""")

tick_rows = []
for tk, d in T.items():
    for pn, d2 in d.items():
        for st, m in d2.items():
            tick_rows.append(f"""<tr><td>{html.escape(tk)}</td><td>{html.escape(pn)}</td><td>{html.escape(st)}</td>
              <td class="num {cls(m['pnl'])}">{money(m['pnl'])}</td><td class="num {cls(m['pnl_min'])}">{money(m['pnl_min'])}</td>
              <td class="num">${m['max_inv_usd']:,.0f}</td><td class="num">{m['fills']:,.0f}</td><td class="num">${m['fees']:,.0f}</td></tr>""")

stock_rows = []
for sc, d in K.items():
    for st, m in d.items():
        stock_rows.append(f"""<tr><td>{html.escape(sc)}</td><td>{html.escape(st)}</td>
          <td class="num {cls(m['pnl'])}">{money(m['pnl'])}</td><td class="num {cls(m['worst'])}">{money(m['worst'])}</td>
          <td class="num">${m['max_inv_usd']:,}</td><td class="num">${m['overnight_usd']:,}</td><td class="num {cls(m['maxdd'])}">{money(m['maxdd'])}</td></tr>""")

chart_data = {
    "scen": [s.replace("Real SOL path, 90d (101 -> 68)", "Real SOL 90d*") for s in SC],
    "pnlA": [S[s]["A. Current bot"]["pnl"] for s in SC],
    "pnlH": [S[s]["H. AUTO engine"]["pnl"] for s in SC],
    "worstA": [S[s]["A. Current bot"]["pnl_min"] for s in SC],
    "worstH": [S[s]["H. AUTO engine"]["pnl_min"] for s in SC],
    "gd": {k: C["Grind down -20%"][k] for k in ["price"]},
    "gdqA": C["Grind down -20%"]["A. Current bot"]["q"], "gdqH": C["Grind down -20%"]["H. AUTO engine"]["q"],
    "rqA": C[SC[-1]]["A. Current bot"]["q"], "rqH": C[SC[-1]]["H. AUTO engine"]["q"],
    "reA": C[SC[-1]]["A. Current bot"]["eq"], "reH": C[SC[-1]]["H. AUTO engine"]["eq"],
    "rp": C[SC[-1]]["price"],
}

page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Grid bot: inventory risk backtest &amp; AUTO engine</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<style>
.viz-root{{color-scheme:light;--surface-1:#ffffff;--surface-2:#f6f7f9;--border:#e3e6ea;--text-primary:#191919;--text-secondary:#666666;
  --series-1:#257de0;--series-2:#f47230;--good:#0a7a2f;--bad:#c62828;--grid:#eceef1}}
@media (prefers-color-scheme: dark){{:root:where(:not([data-theme="light"])) .viz-root{{color-scheme:dark;--surface-1:#191919;--surface-2:#222326;--border:#33353a;
  --text-primary:#efefef;--text-secondary:#9c9c9c;--series-1:#338ced;--series-2:#e76624;--good:#4cc36a;--bad:#ff6b6b;--grid:#2b2d31}}}}
*{{box-sizing:border-box}} body{{margin:0}}
.viz-root{{background:var(--surface-1);color:var(--text-primary);font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,sans-serif;padding:28px 18px 60px}}
main{{max-width:980px;margin:0 auto}}
h1{{font-size:26px;line-height:1.25;margin:0 0 6px}} h2{{font-size:19px;margin:38px 0 10px;padding-top:12px;border-top:1px solid var(--border)}}
h3{{font-size:15px;margin:20px 0 6px}} p,li{{color:var(--text-primary)}} .muted{{color:var(--text-secondary);font-size:13px}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin:18px 0}}
.kpi{{background:var(--surface-2);border:1px solid var(--border);border-radius:10px;padding:14px}}
.kpi .l{{font-size:12px;color:var(--text-secondary);text-transform:uppercase;letter-spacing:.04em}} .kpi .v{{font-size:20px;font-weight:650;margin-top:4px}}
.kpi .s{{font-size:12px;color:var(--text-secondary)}}
table{{width:100%;border-collapse:collapse;font-size:13px;margin:8px 0 4px}} th,td{{padding:7px 8px;border-bottom:1px solid var(--border);text-align:left;vertical-align:top}}
th{{font-size:11px;text-transform:uppercase;letter-spacing:.04em;color:var(--text-secondary);font-weight:600}}
td.num,th.num{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}} .pos{{color:var(--good)}} .neg{{color:var(--bad)}}
.scroll{{overflow-x:auto}} .chart{{position:relative;height:320px;margin:10px 0 2px}}
.legend{{display:flex;gap:16px;font-size:13px;color:var(--text-secondary);margin-top:4px}} .sw{{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:6px;vertical-align:-1px}}
code,pre{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12.5px}} pre{{background:var(--surface-2);border:1px solid var(--border);border-radius:8px;padding:12px;overflow-x:auto}}
.callout{{background:var(--surface-2);border-left:3px solid var(--series-1);padding:10px 14px;border-radius:6px;margin:14px 0}}
.th-group{{text-align:center !important;border-bottom:2px solid var(--border)}}
</style></head>
<body><div class="viz-root"><main>
<h1>Grid bot: why inventory piles up, and an AUTO engine that keeps it near zero</h1>
<p class="muted">Backtest of the uploaded <code>grid-bot-main</code> logic vs. inventory-aware variants · 20 random seeds × 7 crypto scenarios + a real SOL 90-day path · multi-ticker &amp; volatility-spike tests · US-stock session test (16 seeds × 5 scenarios). Generated 3 Dec 2026.</p>

<div class="kpis">
 <div class="kpi"><div class="l">Worst 1-week loss, crypto scenarios</div><div class="v">{money(min(S[s]['A. Current bot']['pnl_min'] for s in SC[:-1]))} → {money(min(S[s]['H. AUTO engine']['pnl_min'] for s in SC[:-1]))}</div><div class="s">current bot → AUTO engine, $100/step</div></div>
 <div class="kpi"><div class="l">Peak inventory</div><div class="v">{max(S[s]['A. Current bot']['max_inv'] for s in SC):.0f} → {max(S[s]['H. AUTO engine']['max_inv'] for s in SC):.1f} SOL</div><div class="s">across all scenarios incl. real SOL</div></div>
 <div class="kpi"><div class="l">Longest time stuck ≥ 5 SOL</div><div class="v">{max(S[s]['A. Current bot']['stuck_hrs'] for s in SC):.0f} h → 0 h</div><div class="s">real SOL 90-day path</div></div>
 <div class="kpi"><div class="l">US stocks, worst month</div><div class="v">{money(min(m['worst'] for d in K.values() for st,m in d.items() if st.startswith('A')))} → {money(min(m['worst'] for d in K.values() for st,m in d.items() if st.startswith('H.')))}</div><div class="s">current logic → AUTO long-only, $2,000/step</div></div>
</div>

<div class="callout"><b>Bottom line.</b> Your bot loses money in trends because it keeps buying a falling market, and it has no plan to get rid of what it bought. A grid only makes money when price <i>mean-reverts</i> at the grid's scale. The inventory it holds is the size of that bet. The fix is not a better target. It is to <b>cap and skew inventory</b>, <b>stop adding against a trend</b>, <b>unwind stale or losing inventory</b>, and <b>derive spacing and size from each ticker's live volatility</b>. The AUTO engine does all of this. It cuts tail losses by roughly 10×, but it does not make a trending market profitable, and nothing can.</div>

<h2>1 · What the current code actually does (and where inventory leaks)</h2>
<ol>
<li><b>Targets get abandoned.</b> <code>maintainGrid()</code> cancels any target more than <code>3 × spacing</code> from price. In a fall, every buy's take-profit is cancelled after a 3-level drop. The coins stay in the wallet with no exit order, and the bot keeps buying 3 levels lower. Inventory grows linearly with the move: −$20 on a $0.5 grid is about 40 SOL.</li>
<li><b>No inventory limit.</b> Nothing caps how much the bot can accumulate. The only brake is the ±<code>distance</code> emergency stop, which <i>cancels orders and leaves the whole position open</i>.</li>
<li><b>"Live PnL" overstates profit.</b> It is <code>min(buys, sells) × targetSpread × qty</code>. That counts round trips but ignores the mark-to-market loss on orphaned inventory, so it can show profit while the account is losing.</li>
<li><b>The hedge is fixed at 80% and long-only.</b> <code>checkAndRebalanceHedge()</code> ignores the <code>hedgePct</code> slider (fixed in the delivered code). It never hedges short inventory, and it hedges the <i>entire</i> spot SOL balance, not just what the bot accumulated.</li>
<li><b>Everything is in fixed dollars.</b> Spacing, target and distance are absolute $. They don't adapt when volatility changes, and they are wrong for any other ticker. At $0.5 spacing, a $3,000 asset trades 19,000 times a week into fees, and a $2 asset never trades.</li>
</ol>

<h2>2 · Crypto backtest: current bot vs. AUTO engine</h2>
<p class="muted">$100 per step (1 SOL at $100), 3 orders per side, maker 0.02% / taker 0.05%, 1-minute paths at 4%/day vol, 7 days each, 20 seeds. Open inventory is closed at market at the end, so PnL is fully realised. *Real SOL: CoinGecko 90-day series (101 → 68), interpolated to 1 minute, 4 seeds.</p>
<div class="chart"><canvas id="c1" aria-label="Average PnL per scenario, current vs AUTO"></canvas></div>
<div class="legend"><span><span class="sw" style="background:var(--series-2)"></span>Current bot</span><span><span class="sw" style="background:var(--series-1)"></span>AUTO engine</span></div>
<div class="scroll"><table>
<thead><tr><th rowspan="2">Scenario</th><th colspan="4" class="th-group">Current bot</th><th colspan="4" class="th-group">AUTO engine</th></tr>
<tr><th class="num">Avg PnL</th><th class="num">Worst</th><th class="num">Max inv (SOL)</th><th class="num">Stuck ≥5 SOL</th><th class="num">Avg PnL</th><th class="num">Worst</th><th class="num">Max inv</th><th class="num">Stuck</th></tr></thead>
<tbody>{''.join(crypto_rows)}</tbody></table></div>
<p>The current bot only wins in <b>chop</b> and in the <b>V-shape</b>, where holding a large inventory happens to pay off because price comes back. In every one-way move it loses 3–10× more than AUTO. In a pure random walk its average is negative while the spread of outcomes is huge (worst week −$796). That is what an unhedged bet looks like.</p>

<h3>Inventory over time: grind down −20%</h3>
<div class="chart"><canvas id="c2" aria-label="Inventory over time in a 20% grind down"></canvas></div>
<div class="legend"><span><span class="sw" style="background:var(--series-2)"></span>Current bot</span><span><span class="sw" style="background:var(--series-1)"></span>AUTO engine</span></div>
<p class="muted">The current bot's inventory climbs as price falls and is never sold. AUTO stays within its 3–5 step cap, stops buying while the trend t-stat is below −2, and sells into every bounce.</p>

<h3>Real SOL path, 90 days: equity (mark-to-market PnL)</h3>
<div class="chart"><canvas id="c3" aria-label="Equity over the real SOL 90 day path"></canvas></div>
<div class="legend"><span><span class="sw" style="background:var(--series-2)"></span>Current bot</span><span><span class="sw" style="background:var(--series-1)"></span>AUTO engine</span></div>
<p class="muted">On a −32% quarter, the current bot's drawdown reaches about −$1,000 with 66 SOL held. AUTO loses about −$240 in a straight, controlled line. That is the cost of quoting through a downtrend: mostly fees plus small trend losses, never an unbounded position.</p>

<h3>Every variant tested (what each fix contributes)</h3>
<div class="scroll"><table><thead><tr><th>Strategy</th><th class="num">Avg / week (7 synthetic)</th><th class="num">Worst week</th><th class="num">Peak inv</th><th class="num">Real SOL 90d PnL</th><th class="num">Real SOL max DD</th><th class="num">Real SOL peak inv</th></tr></thead>
<tbody>{''.join(var_rows)}</tbody></table></div>
<ul>
<li><b>B, the existing 80% long hedge:</b> looks great on real SOL only because that quarter fell. In a rally it loses as much as the unhedged bot, because it never hedges shorts. It is a directional bet, not protection.</li>
<li><b>C, a two-sided hedge band:</b> caps <i>net</i> exposure at 5 SOL. But the grid keeps accumulating, so you pay fees on both legs and give back the hedge when price reverts.</li>
<li><b>D, a hard cap alone:</b> the biggest single improvement. It bounds the worst case.</li>
<li><b>E, skew:</b> exits faster and accumulates slower as inventory grows (Avellaneda–Stoikov style). Lower variance.</li>
<li><b>F, trend filter:</b> stops buying into a falling market and stops selling into a rally. The best average.</li>
<li><b>G, stop/age unwind:</b> helps most in crashes.</li>
<li><b>H, AUTO:</b> F + G, with every parameter derived from data. Close to the best hand-tuned settings, without tuning.</li>
</ul>
<p class="muted">Parameter sweep (3 caps × 4 skews × 4 trend thresholds, 8 seeds): the best region was a 5-step cap, skew 2, and trend filter on. The best settings cut the average loss from −$113 to about −$22 per week, and the worst scenario from −$321 to about −$34.</p>

<h2>3 · How the AUTO engine sets every parameter</h2>
<div class="scroll"><table><thead><tr><th>Parameter</th><th>Rule (recomputed every 15 min from the ticker's own 1-minute candles)</th></tr></thead><tbody>
<tr><td>Spacing</td><td><code>σ₁ₘ × price × √30</code>, the typical 30-minute move. Floored at 3× the round-trip maker fee and 5 ticks, so every round trip clears fees. Overnight/halt gaps are excluded from σ.</td></tr>
<tr><td>Target</td><td>= spacing. When long, the sell target is <code>min(last buy + target, skewed ask)</code>, so it tightens as inventory grows.</td></tr>
<tr><td>Qty per step</td><td><code>$ per step ÷ price</code>, rounded to the exchange step and min-notional. The same $ risk on any ticker.</td></tr>
<tr><td>Reservation price</td><td><code>r = anchor − skew × (q / qMax) × spacing</code>. Long inventory pulls both quotes down: exits get closer, new buys get further away.</td></tr>
<tr><td>Accumulating side</td><td>Spacing × (1 + q/qMax), size × (1 − q/qMax), <b>off</b> at the cap.</td></tr>
<tr><td>Reducing side</td><td>Size × (1 + q/qMax), so it unloads faster.</td></tr>
<tr><td>Regime / cap</td><td>Trend t = 120-min log return ÷ (σ₁ₘ √120). |t| &gt; 1.33 → cap drops from 5 to 3 steps. t &lt; −2 → no new buys while long or flat. t &gt; +2 → no new shorts.</td></tr>
<tr><td>Stop / age unwind</td><td>Price 6 spacings past average cost, or inventory older than 12 h → market-reduce 20% every 15 min.</td></tr>
<tr><td>Kill switch</td><td>Optional: session loss ≥ $X → cancel everything, flatten, stop, and send a Telegram alert.</td></tr>
<tr><td>Hard price limits</td><td>Optional (the inventory cap already bounds the risk).</td></tr>
</tbody></table></div>

<h3>Same settings, different tickers: why fixed parameters break</h3>
<p class="muted">"SOL-tuned" = $0.50 spacing and target with $100 per step, applied unchanged. 10 seeds, 7 days.</p>
<div class="scroll"><table><thead><tr><th>Ticker</th><th>Path</th><th>Strategy</th><th class="num">Avg PnL</th><th class="num">Worst</th><th class="num">Peak inventory $</th><th class="num">Fills</th><th class="num">Fees</th></tr></thead>
<tbody>{''.join(tick_rows)}</tbody></table></div>
<p>At $3,000, a $0.50 grid sits inside the noise. It churns about 19,000 fills a week, and fees alone cost more than $300. At $2 it never fills. AUTO lands at about 280 fills and $6 of fees on every ticker, and a 3× volatility spike doesn't move its numbers.</p>

<h2>4 · US stocks (Alpaca)</h2>
<p>Added: an <code>alpaca-adapter.js</code> broker connector (paper trading by default) and market-session handling in the engine.</p>
<ul>
<li><b>Session:</b> no quotes for the first 5 min after the open. Reduce-only from 15:40 ET. Cancel everything and market-flatten from 15:55. Nothing held overnight. Holidays and early closes come from Alpaca's market clock.</li>
<li><b>Whole shares</b> and <code>DAY</code> orders. Overnight/halt gaps are excluded from the volatility estimate.</li>
<li><b>Long-only by default:</b> it never sells more than the bot bought. Short selling is opt-in and only allowed if the stock is easy to borrow.</li>
<li><b>Pattern-day-trader rule:</b> market making is many day trades. A margin account needs ≥ $25k equity, or Alpaca will block it.</li>
<li><b>Costs:</b> commission-free, plus SEC and FINRA fees on sells (modelled). Alpaca has no post-only flag, so quotes are kept a tick away from the last price.</li>
</ul>
<p class="muted">Stock backtest: $200 large-cap, 2%/day intraday vol, 1.2% overnight gaps, 20 sessions, $2,000 per step, 16 seeds. Your current logic is replicated with $0.40 spacing and 10 shares, DAY orders, holding inventory overnight.</p>
<div class="scroll"><table><thead><tr><th>Scenario</th><th>Strategy</th><th class="num">Avg PnL / month</th><th class="num">Worst</th><th class="num">Peak inventory</th><th class="num">Avg held overnight</th><th class="num">Max DD</th></tr></thead>
<tbody>{''.join(stock_rows)}</tbody></table></div>
<p>Same pattern, larger stakes. The current logic piles up $47k–152k of stock and carries it through overnight gaps (worst month −$44k). AUTO stays under $5k and holds nothing overnight. Both AUTO versions are profitable when the stock mean-reverts intraday, long/short more so. Long-only loses less when the stock trends, which is why it's the default.</p>

<h2>5 · How to run it</h2>
<pre>npm install
# .env (copy .env.example)
BINANCE_API_KEY=...        BINANCE_SECRET_KEY=...      # crypto
ALPACA_KEY_ID=...          ALPACA_SECRET_KEY=...       # US stocks
ALPACA_PAPER=true          ALPACA_FEED=iex             # keep paper until proven
TELEGRAM_BOT_TOKEN=...     TELEGRAM_CHAT_ID=...
npm start   →  http://localhost:3000

node test/engine.test.js   # engine on simulated paths + kill switch
node test/stocks.test.js   # Alpaca adapter, market hours, long-only, flat by close</pre>
<p>In the UI pick <b>Strategy Mode → AUTO</b> and set three things: <b>$ per order step</b>, <b>max inventory (steps)</b> and, optionally, a <b>kill-switch loss</b>. Everything else is derived. For stocks, choose <b>US Stocks (Alpaca)</b> and type a ticker. Manual mode still runs your original logic unchanged, except for the hedge-% fix.</p>
<p><b>Rollout:</b> 1–2 weeks on Alpaca paper or a small crypto size, with $/step at about 0.5% of the account and a kill switch of 3–5 steps' worth. Then compare the live mark-to-market PnL panel with the backtest before sizing up.</p>

<h2>6 · Limits of this analysis</h2>
<ul>
<li>Most paths are synthetic (calibrated to SOL's ~4%/day). The "real SOL" path keeps the real 90-day shape but interpolates the intraday moves. Run the engine on your own exchange candle history before trusting the numbers.</li>
<li>Fills are assumed whenever price touches the order. Real queue position means fewer passive fills and more adverse ones, so real results will be somewhat worse for every strategy.</li>
<li>In a driftless market a limit-order grid has <b>no edge before fees</b>. Profit comes only from mean reversion (or rebates). The engine limits damage when that edge is missing; it cannot create the edge.</li>
<li>Perp funding (hedge variants), borrow fees (stock shorts) and exchange outages are not modelled.</li>
</ul>
</main></div>
<script>
const D = {json.dumps(chart_data)};
const css = n => getComputedStyle(document.querySelector('.viz-root')).getPropertyValue(n).trim();
const C1 = css('--series-1'), C2 = css('--series-2'), TX = css('--text-secondary'), GR = css('--grid');
Chart.defaults.color = TX; Chart.defaults.font.family = getComputedStyle(document.querySelector('.viz-root')).fontFamily; Chart.defaults.font.size = 12;
const fmt = v => (v < 0 ? '−$' : '$') + Math.abs(v).toLocaleString(undefined, {{maximumFractionDigits: 0}});
new Chart(document.getElementById('c1'), {{type: 'bar',
  data: {{labels: D.scen, datasets: [
    {{label: 'Current bot', data: D.pnlA, backgroundColor: C2, borderRadius: 4, borderSkipped: false}},
    {{label: 'AUTO engine', data: D.pnlH, backgroundColor: C1, borderRadius: 4, borderSkipped: false}}]}},
  options: {{indexAxis: 'y', maintainAspectRatio: false, plugins: {{legend: {{display: false}},
    tooltip: {{callbacks: {{label: c => c.dataset.label + ': ' + fmt(c.raw) + ' avg · worst ' + fmt((c.datasetIndex ? D.worstH : D.worstA)[c.dataIndex])}}}}}},
    scales: {{x: {{grid: {{color: GR}}, ticks: {{callback: fmt}}, title: {{display: true, text: 'Average PnL ($)'}}}}, y: {{grid: {{display: false}}}}}},
    datasets: {{bar: {{barPercentage: .8, categoryPercentage: .7}}}}}}}});
const line = (id, a, b, ylab, step, tfmt) => new Chart(document.getElementById(id), {{type: 'line',
  data: {{labels: a.map((_, i) => i * step), datasets: [
    {{label: 'Current bot', data: a, borderColor: C2, borderWidth: 2, pointRadius: 0}},
    {{label: 'AUTO engine', data: b, borderColor: C1, borderWidth: 2, pointRadius: 0}}]}},
  options: {{maintainAspectRatio: false, interaction: {{mode: 'index', intersect: false}},
    plugins: {{legend: {{display: false}}, tooltip: {{callbacks: {{title: t => tfmt(+t[0].label), label: c => c.dataset.label + ': ' + (id === 'c3' ? fmt(c.raw) : c.raw + ' SOL')}}}}}},
    scales: {{x: {{grid: {{display: false}}, ticks: {{maxTicksLimit: 8, callback: function(v) {{ return tfmt(+this.getLabelForValue(v)); }}}}}},
              y: {{grid: {{color: GR}}, title: {{display: true, text: ylab}}, ticks: id === 'c3' ? {{callback: fmt}} : {{}}}}}}}}}});
line('c2', D.gdqA, D.gdqH, 'Inventory (SOL)', 30, m => 'Day ' + (m / 1440).toFixed(1));
line('c3', D.reA, D.reH, 'PnL ($)', 240, m => 'Day ' + Math.round(m / 1440));
</script>
</body></html>"""
open("/home/claude/out/Grid-Bot-Backtest-Report.html", "w").write(page)
print("ok", len(page))
