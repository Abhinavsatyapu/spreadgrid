import json, html, base64, numpy as np
R = json.load(open("rules_exp.json")); A = json.load(open("ablation.json"))
runs = R["runs"]; dates = R["dates"]; split = R["split"]
base = runs["H. AUTO baseline"]; final = runs[R["final"]]
dash_b64 = base64.b64encode(open("/tmp/dash.jpg", "rb").read()).decode()

def money(v, d=0):
    if v is None: return "—"
    return f"{'+' if v > 0 else '−' if v < 0 else ''}${abs(v):,.{d}f}"
def cls(v): return "pos" if v and v > 0 else "neg" if v and v < 0 else ""
def mins(m): return "—" if m is None else f"{m:.0f} min"

def NICEF(k):
    if k == "H. AUTO baseline": return "Baseline AUTO (inventory skew + cap + trend gate)"
    _, sk, sz, wd = k.split(" ")
    t = f"Size tilt ×{sz[4:]}, price lean {sk[4:]}" + (", widen against trend" if wd != "widen0.0" else "")
    return t + ("  (picked)" if k == "T skew0.5 size1.0 widen0.0" else "")
stage1 = [k for k in runs if k.startswith("T ") and "+" not in k]
stage1_rows = "".join(f"""<tr><td>{html.escape(NICEF(k))}</td>
  <td class="num {cls(runs[k]['IS']['total'])}">{money(runs[k]['IS']['total'])}</td><td class="num {cls(runs[k]['OOS']['total'])}">{money(runs[k]['OOS']['total'])}</td>
  <td class="num">{money(runs[k]['OOS']['worst'])}</td><td class="num">{mins(runs[k]['ttf'])}</td></tr>""" for k in ["H. AUTO baseline"] + stage1)

steps = [k for k in runs if " + " in k]
LBL = {"toxic 3/10m": "toxic-flow pause (3 fills / 10 min)", "toxic 2/5m": "toxic-flow pause (2 fills / 5 min)",
       "vol-spike 4x": "volatility pause (bar > 4σ)", "vol-spike 6x": "volatility pause (bar > 6σ)", "open x1.5 (30m)": "opening widen ×1.5 (30 min)",
       "day-stop 3": "daily stop (3 grid units)", "day-stop 6": "daily stop (6 grid units)", "no hard trend gate": "remove the hard trend gate"}
prev_is = runs["T skew0.5 size1.0 widen0.0"]["IS"]["total"]
st2 = ""
kept_chain = ["T skew0.5 size1.0 widen0.0"]
for k in steps:
    last = k.split(" + ")[-1]
    parent = " + ".join(k.split(" + ")[:-1])
    pis = runs[parent]["IS"]["total"] if parent in runs else prev_is
    kept = runs[k]["IS"]["total"] > pis and k in [R["final"]] + [x for x in steps if R["final"].startswith(x)]
    st2 += f"""<tr><td>{html.escape(LBL.get(last, last))}</td><td class="num {cls(runs[k]['IS']['total'])}">{money(runs[k]['IS']['total'])}</td>
      <td class="num {cls(runs[k]['OOS']['total'])}">{money(runs[k]['OOS']['total'])}</td><td class="num">{money(runs[k]['OOS']['worst'])}</td>
      <td>{'kept' if kept else 'dropped'}</td></tr>"""

abl = "".join(f"""<tr><td>{html.escape(k.replace('FINAL (greedy)','Final rulebook').replace('FINAL','Final').replace(' - ',' without ').replace(' + ',' with '))}</td>
  <td class="num {cls(v['IS']['total'])}">{money(v['IS']['total'])}</td><td class="num {cls(v['OOS']['total'])}">{money(v['OOS']['total'])}</td>
  <td class="num">{money(v['OOS']['worst'])}</td><td class="num">{mins(v['ttf'])}</td></tr>""" for k, v in A.items())

ref = [("Final rulebook, long-only", runs["FINAL long-only"]), ("Baseline, long-only", runs["H long-only"]),
       ("Final rulebook, optimistic fills", runs["FINAL with touch fills"]), ("Baseline, optimistic fills", runs["H with touch fills"])]
ref_rows = "".join(f"""<tr><td>{n}</td><td class="num {cls(v['IS']['total'])}">{money(v['IS']['total'])}</td><td class="num {cls(v['OOS']['total'])}">{money(v['OOS']['total'])}</td>
  <td class="num">{v['OOS']['names']}/18</td></tr>""" for n, v in ref)

cb = np.cumsum(base["port"]).round(0).tolist(); cf = np.cumsum(final["port"]).round(0).tolist()
split_i = next(i for i, d in enumerate(dates) if d >= split)

page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Grid desk rulebook: how professional market makers manage inventory</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<style>
.viz-root{{color-scheme:light;--surface-1:#fff;--surface-2:#f6f7f9;--border:#e3e6ea;--text-primary:#191919;--text-secondary:#666;--s1:#257de0;--s2:#f47230;--good:#0a7a2f;--bad:#c62828;--grid:#eceef1}}
@media (prefers-color-scheme: dark){{:root:where(:not([data-theme="light"])) .viz-root{{color-scheme:dark;--surface-1:#191919;--surface-2:#222326;--border:#33353a;--text-primary:#efefef;--text-secondary:#9c9c9c;--s1:#338ced;--s2:#e76624;--good:#4cc36a;--bad:#ff6b6b;--grid:#2b2d31}}}}
*{{box-sizing:border-box}} body{{margin:0}}
.viz-root{{background:var(--surface-1);color:var(--text-primary);font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,sans-serif;padding:28px 18px 60px}}
main{{max-width:980px;margin:0 auto}} h1{{font-size:26px;line-height:1.25;margin:0 0 6px}}
h2{{font-size:19px;margin:40px 0 10px;padding-top:12px;border-top:1px solid var(--border)}} h3{{font-size:15px;margin:20px 0 6px}}
.muted{{color:var(--text-secondary);font-size:13px}} p,li{{max-width:75ch}}
table{{width:100%;border-collapse:collapse;font-size:13px;margin:8px 0 4px}} th,td{{padding:7px 8px;border-bottom:1px solid var(--border);text-align:left;vertical-align:top}}
th{{font-size:12px;color:var(--text-secondary);font-weight:600}} td.num,th.num{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}}
.pos{{color:var(--good)}} .neg{{color:var(--bad)}} .scroll{{overflow-x:auto}}
.callout{{background:var(--surface-2);border-left:3px solid var(--s1);padding:12px 16px;border-radius:6px;margin:14px 0}}
.chart{{position:relative;height:320px;margin:10px 0 2px}} .legend{{display:flex;gap:16px;font-size:13px;color:var(--text-secondary)}}
.sw{{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:6px;vertical-align:-1px}}
img.shot{{width:100%;border-radius:10px;border:1px solid var(--border)}}
code{{font-family:ui-monospace,Menlo,monospace;font-size:12.5px}}
</style></head><body><div class="viz-root"><main>
<h1>The grid desk rulebook: what professional market makers do, and what held up on real data</h1>
<p class="muted">18 S&amp;P 500 stocks, 1-minute bars, 218 sessions of 2023. Rules were chosen only on Feb–Jul, then judged once on Aug–Dec. Fills require price to trade through the order by 1¢; market orders pay 1¢; regulatory fees included. Generated 4 Dec 2026.</p>

<div class="callout"><b>Bottom line.</b> The rulebook roughly halves the loss of the earlier AUTO engine, on the months it was tuned on <i>and</i> on months it never saw: {money(base['IS']['total'])} → {money(final['IS']['total'])} (Feb–Jul) and {money(base['OOS']['total'])} → {money(final['OOS']['total'])} (Aug–Dec). The worst day improves from {money(base['OOS']['worst'])} to {money(final['OOS']['worst'])}, and 9 of 18 stocks finish positive out of sample, up from 5.
<br><br>It is still slightly negative overall with realistic fills, and positive only with optimistic ones. As the professionals' own filings say, the spread is the business. A retail account can't capture enough of it to beat costs on the most liquid stocks. Treat this as a risk-controlled engine to <b>paper-trade</b> and to point at less crowded names, not as a proven money-maker.</div>

<h2>1 · What market making is, and how the professionals run it</h2>
<p>A market maker quotes a price to buy and a price to sell, and earns the gap when both get filled. Virtu, one of the largest, describes the business exactly this way: it stands ready to buy and sell, and profits from earning small bid/ask spreads on very large volumes across tens of thousands of instruments. Holding stock is a by-product, not the goal. The main danger is <b>adverse selection</b>: trading with someone better informed and ending up holding the wrong side just before a big move.</p>
<div class="scroll"><table><thead><tr><th>What professional desks do</th><th>How this engine copies it</th><th>What a retail bot can't copy</th></tr></thead><tbody>
<tr><td><b>Treat inventory as unpaid risk.</b> You're paid for providing liquidity, not for being long or short, so excess position gets removed fast.</td><td>Hard cap (5 orders, 3 in a trend). Inventory skew pulls exits in and pushes entries out as the position grows. Flat by the close.</td><td>—</td></tr>
<tr><td><b>Reservation price.</b> Avellaneda–Stoikov and Guéant–Lehalle–Fernandez-Tapia shift both quotes away from the side you're heavy on, and cap inventory.</td><td><code>r = anchor − skew·(q/qMax)·spacing</code>, plus the cap.</td><td>Their models need fill-intensity estimates from tick data.</td></tr>
<tr><td><b>Rebalance within minutes rather than over-hedge.</b> One study of options market makers found most cut risk by rebalancing inventory within minutes, not by constant delta hedging.</td><td>Average time back to near-zero inventory: about 1.5 hours with the rulebook. Stale/losing inventory is cut at market.</td><td>—</td></tr>
<tr><td><b>Detect toxic flow</b> (VPIN: volume imbalance and trade intensity) and step back when informed traders are active.</td><td>Toxic-flow pause: 2 same-side fills in 5 minutes stops adding on that side for 10 minutes. Volatility pause on bars above 4σ.</td><td>True VPIN needs trade-by-trade data; minute bars are a proxy.</td></tr>
<tr><td><b>Directional tilts are a choice, not a free lunch.</b> Fodra and Labadie show directional bets raise P&amp;L but add inventory risk.</td><td>A <i>small</i> price lean (0.5 spacing) and a size tilt with the trend. Bigger leans lost money in testing.</td><td>—</td></tr>
<tr><td><b>Hedge with correlated instruments</b> (e.g. sell index futures against a long stock using its beta) and quote thousands of names so risks offset.</td><td>Not yet: one ticker at a time. A next step would be a SPY/QQQ beta hedge across several grids.</td><td>Scale: firms like Virtu quote 25,000+ instruments.</td></tr>
<tr><td><b>Get paid to provide liquidity.</b> Exchanges pay makers rebates (about $0.0013–0.0018/share on Nasdaq/NYSE) and charge takers about $0.0030/share.</td><td>Not available through Alpaca.</td><td>A direct-access broker with rebates changes the maths on 10+ fills a day.</td></tr>
<tr><td><b>Layered risk controls:</b> strategy lockdowns, central monitoring, aggregate exposure limits, operational controls.</td><td>Daily stop, kill switch, flatten button, live risk panel, Telegram alerts.</td><td>—</td></tr>
</tbody></table></div>

<h2>2 · The rulebook: what the engine does at each moment</h2>
<p>Every loop the engine reads the market (range, drift, trend, volatile, toxic, opening, closing) and its inventory (flat, light, heavy, at cap; with or against the trend; in profit or underwater). It then takes one action and shows the reason on the dashboard.</p>
<div class="scroll"><table><thead><tr><th>Situation</th><th>Action</th><th>Spreads and targets</th><th>Order size</th></tr></thead><tbody>
<tr><td>Range, inventory light</td><td><b>Make two-sided</b></td><td>Spacing = 1-min vol × √30 (×1.5 in the first 30 min)</td><td>$ per order ÷ price, equal both sides</td></tr>
<tr><td>Drifting down, flat or light</td><td><b>Lean to the offer</b></td><td>Both quotes shift down up to 0.5 spacing</td><td>Buys shrink to as little as 0×, sells grow to 2×</td></tr>
<tr><td>Drifting up</td><td><b>Lean to the bid</b></td><td>Mirror</td><td>Mirror</td></tr>
<tr><td>Holding ≥ 50% of cap, or holding against the trend</td><td><b>Lean to unload</b></td><td>Exits move toward the market (as close as 1 tick); entries widen up to 2×</td><td>Exits up to 2×, entries down to 0×</td></tr>
<tr><td>Strong trend (|t| &gt; 2)</td><td><b>No new risk against it</b></td><td>The accumulating side is switched off</td><td>Exits only on that side</td></tr>
<tr><td>2 same-side fills in 5 min</td><td><b>Toxic-flow pause</b>, 10 min</td><td>No new orders on that side; exits keep working</td><td>—</td></tr>
<tr><td>1-min range &gt; 4σ</td><td><b>Volatility pause</b>, 5 min</td><td>No new risk on either side; exits keep working</td><td>—</td></tr>
<tr><td>Price 6 spacings past cost, or held 12 h</td><td><b>Cut</b></td><td>20% at market every 15 min</td><td>—</td></tr>
<tr><td>At cap</td><td><b>Stop accumulating</b></td><td>No entries</td><td>—</td></tr>
<tr><td>15:40 / 15:55 ET</td><td><b>Reduce-only / flatten</b></td><td>Exits only, then market-flatten</td><td>Never more than the position</td></tr>
<tr><td>Session loss &gt; 6 full grids</td><td><b>Daily stop</b></td><td>Flatten, done until the next session</td><td>—</td></tr>
<tr><td>Self-tuner finds no edge</td><td><b>Sit out</b></td><td>Reduce-only</td><td>—</td></tr>
</tbody></table></div>

<h2>3 · How each rule earned its place</h2>
<h3>Step 1: trend tilt, chosen on Feb–Jul only</h3>
<div class="scroll"><table><thead><tr><th>Setting</th><th class="num">Feb–Jul</th><th class="num">Aug–Dec (unseen)</th><th class="num">Worst unseen day</th><th class="num">Back to ~0</th></tr></thead><tbody>{stage1_rows}</tbody></table></div>
<p>Size tilt helps; a large price lean hurts. Leaning prices with the trend is a directional bet, and at 2 spacings it doubled the loss. This matches the research on directional bets adding inventory risk.</p>
<h3>Step 2: desk rules, each kept only if it improved Feb–Jul</h3>
<div class="scroll"><table><thead><tr><th>Rule added</th><th class="num">Feb–Jul</th><th class="num">Aug–Dec</th><th class="num">Worst unseen day</th><th>Decision</th></tr></thead><tbody>{st2}</tbody></table></div>
<h3>Step 3: ablation, removing pieces from the final rulebook</h3>
<div class="scroll"><table><thead><tr><th>Variant</th><th class="num">Feb–Jul</th><th class="num">Aug–Dec</th><th class="num">Worst unseen day</th><th class="num">Back to ~0</th></tr></thead><tbody>{abl}</tbody></table></div>
<p>The volatility pause looked harmful when first added, but inside the full rulebook it's what protects the unseen months: removing it nearly doubles the Aug–Dec loss. "Defend" (cutting heavy, underwater, against-trend inventory at market) made things worse, because it pays the spread at the worst moments, so it ships switched off.</p>

<h3>Cumulative P&amp;L, all 18 stocks</h3>
<div class="chart"><canvas id="c1" aria-label="Cumulative PnL baseline vs rulebook"></canvas></div>
<div class="legend"><span><span class="sw" style="background:var(--s1)"></span>Rulebook</span><span><span class="sw" style="background:var(--s2)"></span>Baseline AUTO</span><span>dashed line = 1 Aug, start of the unseen period</span></div>

<h3>Other checks</h3>
<div class="scroll"><table><thead><tr><th>Variant</th><th class="num">Feb–Jul</th><th class="num">Aug–Dec</th><th class="num">Stocks positive (Aug–Dec)</th></tr></thead><tbody>{ref_rows}</tbody></table></div>
<p>With optimistic fills (any touch fills) the rulebook is close to break-even in Feb–Jul and positive in Aug–Dec. The gap between the two fill models is the size of the edge that queue position and rebates decide. That's where professionals spend their money.</p>

<h2>4 · The dashboard</h2>
<img class="shot" alt="Grid Desk dashboard running the demo replay: the engine's current decision, the live order ladder with average cost and fair price, price/inventory/P&L charts and the live risk-control panel" src="data:image/jpeg;base64,{dash_b64}">
<p class="muted">Running the built-in demo: real TSLA minutes replayed, no keys needed. Left: launch settings and the rulebook. Centre: the engine's decision in words, your resting orders, then price with your quotes and fills, inventory and P&amp;L. Right: every risk control with its live state, plus the self-tuner's choice.</p>
<ul>
<li><b>Start it:</b> <code>npm install</code>, then <code>npm start</code>, then open <code>http://localhost:3000</code>. Pick <b>Demo replay</b> and press <b>Start grid</b>.</li>
<li><b>With your keys later:</b> add them to <code>.env</code> (Alpaca paper first) and pick <b>US stocks</b> or <b>Crypto</b>. Everything else is the same.</li>
<li><b>Controls:</b> <i>Flatten now</i> closes the position at market (click twice to confirm). <i>Stop grid</i> cancels all orders. The old screen is still at <code>/classic</code>.</li>
</ul>

<h2>5 · Limits</h2>
<ul><li>One year, 18 liquid large caps, regular hours, minute bars. Fill realism sits between the two fill models shown.</li>
<li>Six choices were made in sequence on Feb–Jul, so some optimism remains even in Aug–Dec. Paper-trade before trusting the numbers.</li>
<li>No borrow fees, halts, outages or pattern-day-trader limits modelled.</li></ul>

<h2>Sources</h2>
<ul class="muted">
<li>Virtu Financial Form 10-K filings (SEC EDGAR): business model, adverse selection, risk-management approach.</li>
<li>Easley, López de Prado &amp; O'Hara (2012), "Flow Toxicity and Liquidity in a High-Frequency World", Review of Financial Studies 25(5).</li>
<li>Guéant, Lehalle &amp; Fernandez-Tapia (2013), "Dealing with the Inventory Risk", Mathematics and Financial Economics 7(4).</li>
<li>Fodra &amp; Labadie (2012), "High-frequency market-making with inventory constraints and directional bets", arXiv:1206.4810.</li>
<li>Muravyev et al., options market-maker inventory management (FMA 2025 paper).</li>
<li>Exchange fee schedules: Nasdaq Rule 7018, Cboe EDGX, Interactive Brokers exchange-fee tables.</li>
<li>Minute data: MapleFrogStudio/DATASETS (GitHub), originally from Yahoo Finance.</li>
</ul>
</main></div>
<script>
const css = n => getComputedStyle(document.querySelector('.viz-root')).getPropertyValue(n).trim();
Chart.defaults.color = css('--text-secondary'); Chart.defaults.font.family = getComputedStyle(document.querySelector('.viz-root')).fontFamily;
const fmt = v => (v < 0 ? '−$' : '$') + Math.abs(v).toLocaleString(undefined,{{maximumFractionDigits:0}});
const L = {json.dumps(dates)}, SPL = {split_i};
const splitLine = {{id:'split', afterDraw(c){{const x=c.scales.x.getPixelForValue(SPL), y=c.scales.y; const g=c.ctx; g.save(); g.setLineDash([4,4]); g.strokeStyle=css('--text-secondary'); g.beginPath(); g.moveTo(x,y.top); g.lineTo(x,y.bottom); g.stroke(); g.restore();}}}};
new Chart(document.getElementById('c1'), {{type:'line', plugins:[splitLine], data:{{labels:L, datasets:[
  {{label:'Rulebook', data:{json.dumps(cf)}, borderColor:css('--s1'), borderWidth:2, pointRadius:0}},
  {{label:'Baseline AUTO', data:{json.dumps(cb)}, borderColor:css('--s2'), borderWidth:2, pointRadius:0}}]}},
  options:{{maintainAspectRatio:false, interaction:{{mode:'index',intersect:false}}, plugins:{{legend:{{display:false}}, tooltip:{{callbacks:{{label:c=>c.dataset.label+': '+fmt(c.raw)}}}}}},
  scales:{{x:{{grid:{{display:false}}, ticks:{{maxTicksLimit:8}}}}, y:{{grid:{{color:css('--grid')}}, ticks:{{callback:fmt}}, title:{{display:true,text:'Cumulative P&L ($)'}}}}}}}}}});
</script></body></html>"""
open("/home/claude/out/Grid-Desk-Rulebook-Report.html", "w").write(page)
print("ok", len(page))
