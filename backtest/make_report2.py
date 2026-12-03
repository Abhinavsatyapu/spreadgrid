import json, math, html, numpy as np, pickle
R = json.load(open("stocks_real.json")); W = json.load(open("wf.json"))
LAD = [json.loads(l.rstrip(",")) for l in open("/tmp/ladder.json").read().split("\n") if l.startswith("[{") or l.startswith("{")] if False else None
lad_txt = open("/tmp/ladder.json").read().split("\ntrend ")
ladder = json.loads(lad_txt[0]); trend_q = json.loads(lad_txt[1])

names = list(dict.fromkeys(r["strat"] for r in R))
syms = sorted({r["sym"] for r in R})
by = {(r["sym"], r["strat"]): r for r in R}
data = pickle.load(open("us18.pkl", "rb"))
x0 = data["AAPL"]; starts = np.r_[0, np.nonzero(x0["d"][1:] != x0["d"][:-1])[0] + 1]
dates = [str(x0["d"][i]) for i in starts]

def money(v, d=0):
    if v is None: return "—"
    return f"{'+' if v > 0 else '−' if v < 0 else ''}${abs(v):,.{d}f}"
def cls(v): return "pos" if v and v > 0 else "neg" if v and v < 0 else ""
def hrs(m): return "—" if m is None else (f"{m/60:.0f} h" if m >= 120 else f"{m:.0f} min")

agg = {}
for n in names:
    rs = [by[(s, n)] for s in syms]
    d = np.array([r["daily"] for r in rs]).sum(0)
    tt = [r["ttf_mean"] for r in rs if r["ttf_mean"]]
    agg[n] = dict(total=sum(r["pnl"] for r in rs), win=sum(r["pnl"] > 0 for r in rs), worst=float(d.min()),
                  pos=100*float((d > 0).mean()), maxinv=max(r["max_inv"] for r in rs),
                  overnight=float(np.mean([r["overnight"] for r in rs])), ttf=float(np.mean(tt)) if tt else None,
                  fills=float(np.mean([r["fills"] for r in rs]))/218, fees=sum(r["fees"] for r in rs), daily=d)

LABEL = {
 "A. Current logic (holds overnight)": "Your current logic (holds overnight)",
 "A2. Current logic + flat by close": "Your logic + sell everything at the close",
 "D. AUTO params, cap only": "AUTO spacing + inventory cap only",
 "E. AUTO params, cap + skew": "+ skew (targets tighten, entries widen)",
 "H. AUTO (long/short)": "+ trend filter + stop/age unwind = AUTO",
 "H-LO. AUTO long-only": "AUTO, long-only",
 "H-FAST. AUTO, fastest to zero": "AUTO tuned for fastest return to zero",
 "H (touch fills, optimistic)": "AUTO with optimistic fills (touch = fill)",
}
rows = "".join(f"""<tr><td>{html.escape(LABEL[n])}</td><td class="num {cls(a['total'])}">{money(a['total'])}</td><td class="num">{a['win']}/18</td>
 <td class="num {cls(a['worst'])}">{money(a['worst'])}</td><td class="num">{a['pos']:.0f}%</td><td class="num">${a['maxinv']:,.0f}</td>
 <td class="num">${a['overnight']:,.0f}</td><td class="num">{hrs(a['ttf'])}</td><td class="num">{a['fills']:.1f}</td></tr>""" for n, a in agg.items())

speed = [("D. AUTO params, cap only"), ("E. AUTO params, cap + skew"), ("H. AUTO (long/short)"), ("H-FAST. AUTO, fastest to zero")]
speed_rows = "".join(f"""<tr><td>{html.escape(LABEL[n])}</td><td class="num">{hrs(agg[n]['ttf'])}</td><td class="num">${agg[n]['maxinv']:,.0f}</td>
 <td class="num {cls(agg[n]['worst'])}">{money(agg[n]['worst'])}</td><td class="num {cls(agg[n]['total'])}">{money(agg[n]['total'])}</td></tr>""" for n in speed)

tick_rows = ""
wfby = {w["sym"]: w for w in W}
for s in syms:
    A = by[(s, names[0])]; A2 = by[(s, names[1])]; H = by[(s, "H. AUTO (long/short)")]; LO = by[(s, "H-LO. AUTO long-only")]; T = by[(s, "H (touch fills, optimistic)")]
    w = wfby[s]; tr = sum(c["trade"] for c in w["choices"])
    tick_rows += f"""<tr><td>{s}</td><td class="num">${data[s]['c'][0]:.0f}→${data[s]['c'][-1]:.0f}</td>
     <td class="num {cls(A['pnl'])}">{money(A['pnl'])}</td><td class="num {cls(A2['pnl'])}">{money(A2['pnl'])}</td>
     <td class="num {cls(H['pnl'])}">{money(H['pnl'])}</td><td class="num {cls(LO['pnl'])}">{money(LO['pnl'])}</td>
     <td class="num {cls(sum(w['self']))}">{money(sum(w['self']))}</td><td class="num">{tr}/{len(w['choices'])}</td>
     <td class="num">{H['spacing']:.2f}</td><td class="num">{hrs(H['ttf_mean'])}</td></tr>"""

S = np.array([w["self"] for w in W]); F = np.array([w["fixed"] for w in W])
off = len(dates) - S.shape[1]
oos_dates = dates[off:]
def cum(a): return np.cumsum(a).round(0).tolist()
series = {
  "AUTO (fixed formula)": cum(agg["H. AUTO (long/short)"]["daily"][off:]),
  "Your logic + flat by close": cum(agg["A2. Current logic + flat by close"]["daily"][off:]),
  "AUTO self-tuning": cum(S.sum(0)),
  "AUTO long-only": cum(agg["H-LO. AUTO long-only"]["daily"][off:]),
}
cumA = cum(agg[names[0]]["daily"][off:])
self_tot, fix_tot = float(S.sum()), float(F.sum())
dS, dF = S.sum(0), F.sum(0)

lad_rows = ""
for L in ladder:
    lad_rows += f"""<tr><td class="num">{L['q']} sh</td><td class="num">${L['price']:.2f}</td><td class="num">${L['res']:.2f}</td>
      <td>{' · '.join(L['bids']) or '<b>none — at cap</b>'}</td><td>{' · '.join(L['asks'])}</td></tr>"""

ha, a2, hlo, ff = agg["H. AUTO (long/short)"], agg["A2. Current logic + flat by close"], agg["H-LO. AUTO long-only"], agg["H-FAST. AUTO, fastest to zero"]
A = agg[names[0]]; T = agg["H (touch fills, optimistic)"]

page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>US-stock market making: real-data backtest &amp; self-tuning engine</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<style>
.viz-root{{color-scheme:light;--surface-1:#fff;--surface-2:#f6f7f9;--border:#e3e6ea;--text-primary:#191919;--text-secondary:#666;
 --s1:#257de0;--s2:#f47230;--s3:#00b894;--s4:#6a4ce2;--good:#0a7a2f;--bad:#c62828;--grid:#eceef1}}
@media (prefers-color-scheme: dark){{:root:where(:not([data-theme="light"])) .viz-root{{color-scheme:dark;--surface-1:#191919;--surface-2:#222326;--border:#33353a;
 --text-primary:#efefef;--text-secondary:#9c9c9c;--s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#9887ef;--good:#4cc36a;--bad:#ff6b6b;--grid:#2b2d31}}}}
*{{box-sizing:border-box}} body{{margin:0}}
.viz-root{{background:var(--surface-1);color:var(--text-primary);font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,sans-serif;padding:28px 18px 60px}}
main{{max-width:1000px;margin:0 auto}} h1{{font-size:26px;line-height:1.25;margin:0 0 6px}}
h2{{font-size:19px;margin:38px 0 10px;padding-top:12px;border-top:1px solid var(--border)}} h3{{font-size:15px;margin:20px 0 6px}}
.muted{{color:var(--text-secondary);font-size:13px}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px;margin:18px 0}}
.kpi{{background:var(--surface-2);border:1px solid var(--border);border-radius:10px;padding:14px}}
.kpi .l{{font-size:12px;color:var(--text-secondary);text-transform:uppercase;letter-spacing:.04em}} .kpi .v{{font-size:20px;font-weight:650;margin-top:4px}} .kpi .s{{font-size:12px;color:var(--text-secondary)}}
table{{width:100%;border-collapse:collapse;font-size:13px;margin:8px 0 4px}} th,td{{padding:7px 8px;border-bottom:1px solid var(--border);text-align:left;vertical-align:top}}
th{{font-size:11px;text-transform:uppercase;letter-spacing:.04em;color:var(--text-secondary);font-weight:600}}
td.num,th.num{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}} .pos{{color:var(--good)}} .neg{{color:var(--bad)}}
.scroll{{overflow-x:auto}} .chart{{position:relative;height:340px;margin:10px 0 2px}}
.legend{{display:flex;flex-wrap:wrap;gap:16px;font-size:13px;color:var(--text-secondary);margin-top:4px}} .sw{{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:6px;vertical-align:-1px}}
.callout{{background:var(--surface-2);border-left:3px solid var(--s1);padding:10px 14px;border-radius:6px;margin:14px 0}}
code,pre{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12.5px}} pre{{background:var(--surface-2);border:1px solid var(--border);border-radius:8px;padding:12px;overflow-x:auto}}
</style></head><body><div class="viz-root"><main>
<h1>US-stock market making on real data: protection solved, profit not (yet)</h1>
<p class="muted">18 S&amp;P 500 stocks · 1-minute bars · 218 trading sessions (17 Feb – 29 Dec 2023) · about 1.5 million bars · $2,000 per order step. Limit orders fill only when price trades <b>through</b> them by 1¢; market orders pay 1¢ slippage; SEC/FINRA fees included. Generated 3 Dec 2026.</p>

<div class="kpis">
 <div class="kpi"><div class="l">Worst single day (18 stocks)</div><div class="v">{money(A['worst'])} → {money(ha['worst'])}</div><div class="s">your logic → AUTO</div></div>
 <div class="kpi"><div class="l">Peak inventory</div><div class="v">${A['maxinv']/1000:,.0f}k → ${ha['maxinv']/1000:,.1f}k</div><div class="s">largest single position</div></div>
 <div class="kpi"><div class="l">Time back to ~zero inventory</div><div class="v">{hrs(A['ttf'])} → {hrs(ha['ttf'])}</div><div class="s">from ≥ 2 steps to ≤ ½ step, average</div></div>
 <div class="kpi"><div class="l">Year PnL (18 stocks)</div><div class="v">{money(A['total'])} → {money(ha['total'])}</div><div class="s">self-tuning, out of sample: {money(self_tot)}</div></div>
</div>

<div class="callout"><b>Bottom line.</b> Everything you asked for to protect the position works on real data. Inventory is capped on both sides. Targets and entries re-price automatically as shares build up. Inventory gets back to zero in about {ha['ttf']:.0f} minutes instead of about {A['ttf']/60:.0f} hours. Nothing is held overnight, and the worst day shrinks about {A['worst']/ha['worst']:.0f}×.
<br><br>What it does <b>not</b> do is make money. On these 18 liquid large caps in 2023, a passive grid had no edge once you assume realistic fills. Self-tuning halves the loss but doesn't flip it positive. The edge is there only if your orders fill whenever price touches them (≈ break-even: {money(T['total'])}). That depends on queue position and speed, not on the grid logic. <b>Run it on paper only. Don't put real money into it until it shows a positive PnL there.</b></div>

<h2>1 · How the engine rebalances spreads and targets as inventory builds</h2>
<p>Example: AAPL at $190, 30¢ spacing, 10 shares per step, cap 50 shares. Price grinds down and the bot keeps getting filled on bids:</p>
<div class="scroll"><table><thead><tr><th class="num">Inventory</th><th class="num">Price</th><th class="num">Reservation price</th><th>Buy ladder (entries)</th><th>Sell ladder (targets)</th></tr></thead><tbody>{lad_rows}</tbody></table></div>
<ul>
<li><b>Targets move toward the market.</b> The first sell goes from 30¢ above price (flat) to 1¢ above it (full). The bot exits on the smallest bounce instead of waiting for a full target that may never come.</li>
<li><b>Target size grows:</b> 10 → 20 shares, so one bounce sheds more inventory.</li>
<li><b>Entries back off and shrink.</b> Bid spacing widens from 30¢ to 54¢ and size drops 10 → 2. At the cap there are no bids at all.</li>
<li><b>Strong downtrend</b> (2-hour move &gt; 2× normal volatility): bids switch off even below the cap. Only sells remain: {' · '.join(f"{o['qty']}@{o['price']}" for o in trend_q)}.</li>
<li><b>Mirror image when short:</b> on a rally, buy-backs tighten and new shorts back off.</li>
<li><b>Backstops:</b> 6 spacings against your average cost, or held 12 h → sell 20% at market every 15 min. From 15:40 ET it only reduces; at 15:55 ET it sells everything.</li>
</ul>

<h2>2 · Real-data results: 18 stocks, 218 sessions</h2>
<div class="scroll"><table><thead><tr><th>Strategy</th><th class="num">Total PnL</th><th class="num">Stocks +</th><th class="num">Worst day</th><th class="num">Up days</th><th class="num">Peak inventory</th><th class="num">Avg overnight</th><th class="num">Back to ~0</th><th class="num">Fills/day/stock</th></tr></thead><tbody>{rows}</tbody></table></div>
<p class="muted">"Back to ~0" = average time for one stock's position to fall from ≥ 2 steps ($4,000) to ≤ ½ step ($1,000). Your current logic was replicated with spacing set from each stock's first week of volatility, so only the inventory handling differs.</p>

<h3>Cumulative PnL, out-of-sample period (all 18 stocks)</h3>
<div class="chart"><canvas id="c1" aria-label="Cumulative PnL over 2023"></canvas></div>
<div class="legend"><span><span class="sw" style="background:var(--s1)"></span>AUTO (fixed formula)</span><span><span class="sw" style="background:var(--s2)"></span>Your logic + flat by close</span><span><span class="sw" style="background:var(--s3)"></span>AUTO self-tuning</span><span><span class="sw" style="background:var(--s4)"></span>AUTO long-only</span></div>
<p class="muted">Your current logic, holding overnight, isn't drawn because it would flatten the other lines. Over the same period it ends at {money(cumA[-1])} and swings by tens of thousands of dollars. The values behind the chart are in the tables.</p>

<h2>3 · "Get inventory to zero faster": the trade-off</h2>
<div class="scroll"><table><thead><tr><th>Setting</th><th class="num">Back to ~0</th><th class="num">Peak inventory</th><th class="num">Worst day</th><th class="num">Total PnL</th></tr></thead><tbody>{speed_rows}</tbody></table></div>
<p>Getting flat faster always costs money. The fastest version (skew 4, cap 3, unwind after 60 min) is back to zero in about {ff['ttf']:.0f} minutes and has the smallest worst day. But it pays the spread on almost every exit and loses the most overall ({money(ff['total'])}). The default AUTO (about {ha['ttf']:.0f} min) is the balance point. Exiting faster than the market comes back to you turns a market maker into a spread payer.</p>

<h2>4 · Per stock</h2>
<div class="scroll"><table><thead><tr><th>Stock</th><th class="num">2023 move</th><th class="num">Your logic</th><th class="num">+ flat by close</th><th class="num">AUTO</th><th class="num">AUTO long-only</th><th class="num">Self-tuning (OOS)</th><th class="num">Blocks traded</th><th class="num">Avg spacing</th><th class="num">Back to ~0</th></tr></thead><tbody>{tick_rows}</tbody></table></div>
<p>Low-priced stocks (F, PFE, KO, INTC, DIS) are where fixed formulas bleed most. Their volatility-based spacing is only 5–13¢, a few ticks, so the 1¢ trade-through and fees eat the edge. The self-tuner learned to widen spacing or sit out on exactly these names. TSLA and AMZN were the only names where AUTO made money with the fixed formula.</p>

<h2>5 · Self-tuning: the engine picks parameters per ticker</h2>
<p>Every 10 sessions, for each stock separately, the engine replays the previous 20 sessions with 16 candidate settings: spacing × 0.75 / 1.25 / 2 / 3, cap 3 or 6 steps, skew 1 or 3. It trades the next 10 sessions with the winner. If no setting made money with some consistency, it <b>sits out</b>. Every traded day here is out of sample: parameters were chosen only from earlier days.</p>
<div class="kpis">
 <div class="kpi"><div class="l">Self-tuning, OOS total</div><div class="v {cls(self_tot)}">{money(self_tot)}</div><div class="s">worst day {money(float(dS.min()))}</div></div>
 <div class="kpi"><div class="l">Fixed AUTO formula, same days</div><div class="v {cls(fix_tot)}">{money(fix_tot)}</div><div class="s">worst day {money(float(dF.min()))}</div></div>
 <div class="kpi"><div class="l">Blocks it chose to sit out</div><div class="v">{sum(1 for w in W for c in w['choices'] if not c['trade'])} / {sum(len(w['choices']) for w in W)}</div><div class="s">most often PFE, DIS, INTC, KO</div></div>
</div>
<p><b>What worked:</b> it about halved the loss, mostly by widening spacing on cheap, choppy names and refusing to trade them when the recent record had no edge.</p>
<p><b>What didn't:</b> the "best" setting changed almost every block (the per-stock choices jump between 0.75× and 3×). On TSLA and NFLX it did worse than the fixed formula. Twenty sessions of a near-zero-edge strategy is mostly noise, so the tuner partly chases luck. That's why the bot has a sit-out rule and conservative defaults rather than trusting the top score.</p>

<h2>6 · What would actually create an edge</h2>
<ul>
<li><b>Fill quality:</b> the biggest swing in these tests. Touch-fills ≈ {money(T['total'])} vs trade-through {money(ha['total'])}. Passive orders earn money only when you're near the front of the queue. That favours brokers and venues with better routing, or less crowded, wider-spread names.</li>
<li><b>Rebates:</b> retail commission-free brokers don't pay maker rebates. Direct-access brokers do, and on a strategy making about 12 fills a day per stock that can be the difference between red and black.</li>
<li><b>Choosing what to trade, not just how:</b> market making needs mean reversion at the grid's scale. Screening for names and days where price oscillates (and skipping news, earnings and trend days) matters more than fine-tuning spacing.</li>
<li>The inventory logic follows the standard approach in the market-making literature (Avellaneda–Stoikov reservation price; Hummingbot's inventory skew). It manages risk well; it is not a source of profit by itself.</li>
</ul>

<h2>7 · Run it</h2>
<pre>npm install            # then copy .env.example → .env and add Alpaca PAPER keys
node test/engine.test.js &amp;&amp; node test/stocks.test.js &amp;&amp; node test/selftune.test.js
npm start              # http://localhost:3000 → US Stocks (Alpaca) → ticker → AUTO
                       #   ✓ Self-tune per ticker   $ per step ≈ 0.5% of account   max inventory 5   kill switch ≈ 3 steps</pre>
<p>US session (Dec): 8:00 PM – 2:30 AM IST. The bot tunes at start and again every 10 sessions while the market is closed. It logs the top 3 candidate settings and sends them to Telegram, and shows <i>SITTING OUT</i> when it decides there is no edge.</p>

<h2>8 · Limits</h2>
<ul>
<li>One year (2023), 18 large caps, regular hours only. 1-minute bars cannot show queue position; trade-through fills are a conservative proxy and touch fills an optimistic one. Reality is in between.</li>
<li>Minute data comes from a public dataset (MapleFrogStudio/DATASETS on GitHub, originally from Yahoo Finance). Bars can occasionally be missing or adjusted.</li>
<li>Borrow fees for shorts, the pattern-day-trader rule (≥ $25k equity), halts and outages are not modelled.</li>
</ul>
</main></div>
<script>
const L = {json.dumps(oos_dates)}; const S = {json.dumps(series)};
const css = n => getComputedStyle(document.querySelector('.viz-root')).getPropertyValue(n).trim();
Chart.defaults.color = css('--text-secondary'); Chart.defaults.font.family = getComputedStyle(document.querySelector('.viz-root')).fontFamily;
const fmt = v => (v < 0 ? '−$' : '$') + Math.abs(v).toLocaleString(undefined, {{maximumFractionDigits: 0}});
const cols = ['--s1','--s2','--s3','--s4'].map(css);
new Chart(document.getElementById('c1'), {{type:'line', data:{{labels:L, datasets:Object.entries(S).map(([k,v],i)=>({{label:k,data:v,borderColor:cols[i],borderWidth:2,pointRadius:0}}))}},
 options:{{maintainAspectRatio:false, interaction:{{mode:'index',intersect:false}}, plugins:{{legend:{{display:false}}, tooltip:{{callbacks:{{label:c=>c.dataset.label+': '+fmt(c.raw)}}}}}},
 scales:{{x:{{grid:{{display:false}}, ticks:{{maxTicksLimit:8}}}}, y:{{grid:{{color:css('--grid')}}, ticks:{{callback:fmt}}, title:{{display:true,text:'Cumulative PnL ($)'}}}}}}}}}});
</script></body></html>"""
open("/home/claude/out/US-Stocks-Market-Making-Report.html", "w").write(page)
print("ok", len(page), "self", round(self_tot), "fixed", round(fix_tot), "sitout", sum(1 for w in W for c in w['choices'] if not c['trade']))
