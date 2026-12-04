// ============================================================
//  GRID BACKTEST  —  backtest-grids.js
//  Multi-ticker search. Portal spacing (or collar-optimal, low trust) is
//  only the centre of the search. The objective is P&L per fill / Calmar
//  under a drawdown and CVaR cap, with penalties for time at the inventory
//  cap, peak inventory and inventory-driven drawdown.
//  Walk-forward train / holdout, Deflated Sharpe, shrink toward the default.
//  Fleet P&L is copied into the report as a noisy reference and is not a gate.
//
//  npm run backtest -- --tickers all --days 60
// ============================================================
const fs = require("fs");
const path = require("path");
const zlib = require("zlib");
const { tryFill, COSTS } = require("./fill-model");
const { cvar, goLiveGate } = require("./portal-desk");

function parseArgs(argv) {
  const out = { tickers: "all", days: 60, source: "yahoo", portal: path.join(__dirname, "data", "portal-latest.json"), out: path.join(__dirname, "backtest", "portal-grid.json"), limit: 0 };
  for (let i = 2; i < argv.length; i++) {
    const a = argv[i];
    const next = argv[i + 1];
    if (a === "--tickers") { out.tickers = next; i++; }
    else if (a === "--days") { out.days = parseInt(next, 10) || 60; i++; }
    else if (a === "--source") { out.source = next; i++; }
    else if (a === "--portal") { out.portal = next; i++; }
    else if (a === "--out") { out.out = next; i++; }
    else if (a === "--limit") { out.limit = parseInt(next, 10) || 0; i++; }
  }
  return out;
}

function splitSessions(bars, gapMin = 30) {
  const out = []; let cur = [];
  for (let i = 0; i < bars.length; i++) {
    const b = bars[i], p = bars[i - 1];
    if (p && b[0] - p[0] > gapMin * 60e3 && cur.length) { out.push(cur); cur = []; }
    cur.push(b);
  }
  if (cur.length) out.push(cur);
  return out.filter((s) => s.length >= 20);
}

function maxDD(daily) {
  let peak = 0, eq = 0, dd = 0;
  for (const d of daily) { eq += d; peak = Math.max(peak, eq); dd = Math.min(dd, eq - peak); }
  return dd;
}

function sharpe(daily) {
  if (!daily?.length) return 0;
  const m = daily.reduce((a, b) => a + b, 0) / daily.length;
  const v = daily.reduce((a, b) => a + (b - m) ** 2, 0) / daily.length;
  return v > 0 ? m / Math.sqrt(v) : 0;
}
function normCdf(x) {
  const t = 1 / (1 + 0.2316419 * Math.abs(x));
  const d = 0.3989423 * Math.exp(-x * x / 2);
  const p = d * t * (0.3193815 + t * (-0.3565638 + t * (1.781478 + t * (-1.821256 + t * 1.330274))));
  return x >= 0 ? 1 - p : p;
}
function normInv(p) {
  const a = [2.50662823884, -18.61500062529, 41.39119773534, -25.44106049637];
  const b = [-8.4735109309, 23.08336743743, -21.06224101826, 3.13082909833];
  const c = [0.3374754822726147, 0.9761690190917186, 0.160797932687089, 0.0276438810333863, 0.0038405729373609, 0.0003951896511919, 0.0000321767881768, 0.0000002888167364, 0.0000003960315187];
  const y = p - 0.5;
  if (Math.abs(y) < 0.42) {
    const r = y * y;
    return y * (((a[3] * r + a[2]) * r + a[1]) * r + a[0]) / ((((b[3] * r + b[2]) * r + b[1]) * r + b[0]) * r + 1);
  }
  const r = p < 0.5 ? p : 1 - p;
  const s = Math.log(-Math.log(r));
  let t = c[0] + s * (c[1] + s * (c[2] + s * (c[3] + s * (c[4] + s * (c[5] + s * (c[6] + s * (c[7] + s * c[8])))))));
  return p < 0.5 ? -t : t;
}
function deflatedSharpe(trialDaily, chosen) {
  const srs = trialDaily.map(sharpe);
  const sr = sharpe(chosen);
  const n = Math.max(2, srs.length);
  const m = srs.reduce((a, b) => a + b, 0) / srs.length;
  const v = srs.reduce((a, b) => a + (b - m) ** 2, 0) / srs.length;
  const euler = 0.5772156649;
  const sr0 = Math.sqrt(Math.max(v, 1e-8)) * ((1 - euler) * normInv(1 - 1 / n) + euler * normInv(1 - 1 / (n * Math.E)));
  const T = Math.max(2, chosen.length);
  const z = (sr - sr0) * Math.sqrt(T - 1) / Math.sqrt(1 + 0.5 * sr * sr);
  return { sr: +sr.toFixed(3), sr0: +sr0.toFixed(3), psr: +normCdf(z).toFixed(3), trials: srs.length };
}

function simulate(sessions, params, costs = COSTS) {
  const daily = [];
  const fillPx = [];
  let bars = 0, atCap = 0, peakInv = 0, invDd = 0;
  const capQty = params.capSteps * params.qty;
  for (const sess of sessions) {
    let q = 0, cash = 0, avg = 0;
    const anchor = sess[Math.min(5, sess.length - 1)][4];
    const orders = [];
    const restock = () => {
      orders.length = 0;
      for (let i = 1; i <= 3; i++) {
        if (q < capQty) orders.push({ side: "buy", price: +(anchor - i * params.spacing).toFixed(2), rem: params.qty });
        if (-q < capQty) orders.push({ side: "sell", price: +(anchor + i * params.spacing).toFixed(2), rem: params.qty });
      }
    };
    restock();
    for (const bar of sess) {
      bars++;
      for (const o of orders) {
        if (o.rem <= 0) continue;
        if ((o.side === "buy" && q >= capQty) || (o.side === "sell" && -q >= capQty)) continue;
        const f = tryFill({ side: o.side, type: "limit", price: o.price, remaining: o.rem }, bar, costs);
        if (!f) continue;
        const sgn = o.side === "buy" ? 1 : -1;
        const q0 = q, q1 = q0 + sgn * f.qty;
        if (q0 === 0 || Math.sign(q0) === sgn) avg = (Math.abs(q0) * avg + f.qty * f.price) / Math.abs(q1 || 1);
        else if (Math.sign(q1) !== Math.sign(q0) && Math.abs(q1) > 1e-9) avg = f.price;
        if (Math.abs(q1) < 1e-9) avg = 0;
        q = q1;
        cash -= sgn * f.price * f.qty + f.fee;
        o.rem -= f.qty;
        fillPx.push(f.price);
      }
      if (Math.abs(q) >= capQty - 1e-6) atCap++;
      peakInv = Math.max(peakInv, Math.abs(q) * bar[4]);
      if (q && avg) invDd = Math.min(invDd, (bar[4] - avg) * q);
    }
    if (Math.abs(q) > 0) {
      const last = sess[sess.length - 1];
      const side = q > 0 ? "sell" : "buy";
      const f = tryFill({ side, type: "market", remaining: Math.abs(q) }, last, costs);
      if (f) cash -= (side === "buy" ? 1 : -1) * f.price * f.qty + f.fee;
      q = 0;
    }
    daily.push(cash);
  }
  const pnl = daily.reduce((a, b) => a + b, 0);
  const n = fillPx.length;
  return {
    pnl: +pnl.toFixed(2), daily, fills: n, pnlPerFill: n ? +(pnl / n).toFixed(4) : 0,
    maxDD: +maxDD(daily).toFixed(2), cvar: +cvar(daily).toFixed(2),
    timeAtCap: bars ? +(atCap / bars).toFixed(3) : 0, peakInv: +peakInv.toFixed(0), invDd: +invDd.toFixed(2),
    fillsPerDay: sessions.length ? +(n / sessions.length).toFixed(2) : 0,
  };
}

function scoreOf(sim, lim) {
  if (sim.maxDD < -lim.dd) return -Infinity;
  if (sim.cvar < -lim.cvar) return -Infinity;
  const calmar = sim.maxDD < -1 ? sim.pnl / Math.abs(sim.maxDD) : sim.pnl / lim.dd;
  const penalty = lim.wCap * sim.timeAtCap * Math.abs(sim.pnlPerFill || 1) + lim.wInv * (sim.peakInv / lim.nameUsd) + lim.wInvDd * (Math.abs(Math.min(sim.invDd, 0)) / lim.dd);
  return sim.pnlPerFill + 0.002 * calmar - penalty;
}

function loadPortal(file) {
  try { return JSON.parse(fs.readFileSync(file, "utf8")); } catch (_) { return null; }
}
function collarSpacing(portal, sym) {
  const data = portal?.feeds?.collar_recommend?.data;
  if (!data) return null;
  const row = data[sym] || (Array.isArray(data) ? data.find((r) => r.symbol === sym) : null);
  const s = row?.spacing ?? row?.width;
  return s > 0 ? +s : null;
}
function fleetNote(portal) {
  if (!portal?.feeds) return null;
  const ids = ["fleet_pnl", "g4_pnl", "cpnl_summary", "cpnl_daily"].filter((id) => portal.feeds[id]);
  if (!ids.length) return null;
  return { trust: "noisy", inGoLiveGate: false, feeds: ids, note: "Short portal test runs. Shown as a reference only. Not a benchmark and not in the go-live gate." };
}

function loadDemoBars() {
  const d = JSON.parse(zlib.gunzipSync(fs.readFileSync(path.join(__dirname, "test", "demo_book.json.gz"))));
  const out = {};
  for (const sym of Object.keys(d.symbols)) {
    if (sym === "IDX") continue;
    out[sym] = d.t.map((ts, i) => {
      const b = d.symbols[sym][i];
      return [ts, b[0], b[1], b[2], b[3], b[4] || 0];
    });
  }
  return out;
}

async function loadYahoo(symbols, days) {
  const { yahooBars } = require("./yahoo-feed");
  const interval = days > 7 ? "5m" : "1m";
  const range = days > 7 ? "60d" : "5d";
  const out = {};
  for (const s of symbols) {
    try { out[s] = await yahooBars(s, { interval, range }); }
    catch (e) { out[s] = { error: e.message }; }
  }
  return { bars: out, interval, range };
}

function runSymbol(sym, bars, { collar, dd = 400, cvarLim = 250, nameUsd = 15000 } = {}) {
  const sessions = splitSessions(bars);
  if (sessions.length < 4) return { symbol: sym, error: `only ${sessions.length} sessions` };
  const cut = Math.max(2, Math.floor(sessions.length * 0.7));
  const train = sessions.slice(0, cut), hold = sessions.slice(cut);
  const spot = train[0][0][4];
  const fee = 3 * 2 * 0.00003 * spot;
  let atr = 0; const sample = train[train.length - 1].slice(-30);
  for (const b of sample) atr += b[2] - b[3];
  atr = sample.length ? atr / sample.length : fee;
  const center = collar || Math.max(fee, atr);
  const defaults = { spacing: Math.max(fee, atr), targetMult: 1, qty: Math.max(1, Math.round(200 / Math.max(center, 0.05))) };
  const spacings = [...new Set([center * 0.75, center, center * 1.25, defaults.spacing].map((x) => +x.toFixed(4)))];
  const targets = [0.8, 1, 1.25];
  const qtys = [...new Set([defaults.qty, Math.max(1, Math.round(defaults.qty * 0.6))])];
  const lim = { dd, cvar: cvarLim, nameUsd, wCap: 0.15, wInv: 0.05, wInvDd: 0.25 };
  const trials = [];
  for (const spacing of spacings) for (const targetMult of targets) for (const qty of qtys) {
    const params = { spacing, targetMult, qty, capSteps: 4 };
    const sim = simulate(train, params);
    trials.push({ params, sim, score: scoreOf(sim, lim) });
  }
  trials.sort((a, b) => b.score - a.score);
  const best = trials.find((t) => t.score > -Infinity) || trials[0];
  const rejected = trials.filter((t) => t.score === -Infinity).length;
  const holdSim = simulate(hold, best.params);
  const holdOk = holdSim.maxDD >= -dd && holdSim.cvar >= -cvarLim;
  const shrunk = {
    spacing: +(defaults.spacing + 0.5 * (best.params.spacing - defaults.spacing)).toFixed(4),
    targetMult: +(1 + 0.5 * (best.params.targetMult - 1)).toFixed(3),
    qty: Math.max(1, Math.round(defaults.qty + 0.5 * (best.params.qty - defaults.qty))),
    capSteps: 4,
  };
  const dsr = deflatedSharpe(trials.map((t) => t.sim.daily), best.sim.daily);
  const stable = holdOk && holdSim.pnlPerFill > 0 && dsr.psr >= 0.95 && best.score > -Infinity;
  return {
    symbol: sym, sessions: sessions.length, train: train.length, holdout: hold.length,
    collar: collar || null,
    distance: collar ? +((best.params.spacing - collar) / collar).toFixed(3) : null,
    best: best.params, shrunk, score: +best.score.toFixed(4),
    pnlPerFill: best.sim.pnlPerFill, maxDD: best.sim.maxDD, cvar: best.sim.cvar,
    fillsPerDay: best.sim.fillsPerDay, timeAtCap: best.sim.timeAtCap, peakInv: best.sim.peakInv,
    holdoutPnl: holdSim.pnl, holdoutPnlPerFill: holdSim.pnlPerFill, holdoutDD: holdSim.maxDD, holdoutFills: holdSim.fills,
    oosPass: holdOk, dsr, stable, rejectedForDrawdown: rejected, defaults,
  };
}

async function runBacktest(opts) {
  const portal = loadPortal(opts.portal);
  let symbols = opts.tickers === "all"
    ? (portal?.feeds?.zones?.data?.zones || portal?.feeds?.zones?.data || []).map((z) => z.symbol).filter(Boolean)
    : String(opts.tickers).split(",").map((s) => s.trim().toUpperCase()).filter(Boolean);
  if (!symbols.length) symbols = Object.keys(loadDemoBars());
  if (opts.limit > 0) symbols = symbols.slice(0, opts.limit);
  let bars, sourceNote;
  if (opts.source === "demo") { bars = loadDemoBars(); sourceNote = "local demo tape, Mar–Apr 2023 1-minute bars"; symbols = symbols.filter((s) => bars[s]); }
  else if (opts.source === "yahoo") {
    const y = await loadYahoo(symbols, opts.days);
    bars = {};
    for (const [s, v] of Object.entries(y.bars)) if (Array.isArray(v)) bars[s] = v;
    sourceNote = `Yahoo ${y.interval} ${y.range}`;
    symbols = symbols.filter((s) => bars[s]);
  } else throw new Error(`unknown source ${opts.source}`);
  const rows = symbols.map((s) => runSymbol(s, bars[s], { collar: collarSpacing(portal, s) }));
  const winners = rows.filter((r) => r.stable).map((r) => r.symbol);
  const report = {
    generatedAt: new Date().toISOString(), source: opts.source, sourceNote, days: opts.days,
    objective: "P&L per fill and Calmar, subject to max drawdown and CVaR, penalising time at cap, peak inventory and inventory drawdown",
    fleet: fleetNote(portal),
    goLive: goLiveGate({
      markoutBp: null, pnlPerFill: null, maxDD: null, holdoutPnl: null, holdoutMarkout: null, nFills: 0,
    }),
    winners, rows,
  };
  // go-live stays on sim-paper evidence, not this search and not the fleet
  report.goLive.note = "The go-live gate uses sim-paper markouts, P&L per fill, drawdown, walk-forward and holdout. This table does not pass it, and fleet P&L is not an input.";
  return report;
}

async function main() {
  const opts = parseArgs(process.argv);
  const report = await runBacktest(opts);
  fs.mkdirSync(path.dirname(opts.out), { recursive: true });
  fs.writeFileSync(opts.out, JSON.stringify(report, null, 1));
  const ok = report.rows.filter((r) => !r.error).length;
  console.log(`wrote ${opts.out}  ${ok} tickers  source ${report.sourceNote || opts.source}  stable ${report.winners.length}`);
}

module.exports = { runBacktest, runSymbol, simulate, scoreOf, deflatedSharpe, splitSessions, loadDemoBars, parseArgs };

if (require.main === module) main().catch((e) => { console.error(e); process.exit(1); });
