// Offline test: drives InventoryEngine against a mock exchange on price paths.
// Run:  node test/engine.test.js
const path = require("path");
const assert = require("assert");
const { InventoryEngine, buildQuotes, computeParams } = require(path.join(__dirname, "..", "inventory-engine.js"));
const paths = require("./paths.json");

let NOW = 1.7e12; const realNow = Date.now; Date.now = () => NOW;

class MockExchange {
  constructor(history) { this.hist = history; this.orders = new Map(); this.id = 0; this.price = history[history.length - 1]; }
  async fetchOHLCV(s, tf, since, limit) { return this.hist.slice(-limit).map((c, i) => [i, c, c, c, c, 0]); }
  async fetchOpenOrders() { return [...this.orders.values()].filter(o => o.status === "open"); }
  async fetchOrder(id) { const o = this.orders.get(String(id)); if (!o) throw new Error("unknown"); return o; }
  async createOrder(sym, type, side, qty, price, params = {}) {
    const id = String(++this.id);
    if (type === "market") return { id, status: "closed", filled: qty, average: this.price, price: this.price };
    if (params.postOnly && ((side === "buy" && price >= this.price) || (side === "sell" && price <= this.price)))
      throw new Error("post-only would cross");
    const o = { id, side, price, amount: qty, filled: 0, status: "open" }; this.orders.set(id, o); return o;
  }
  async cancelOrder(id) { const o = this.orders.get(String(id)); if (o && o.status === "open") o.status = "canceled"; return o; }
  tick(prev, p) {
    const lo = Math.min(prev, p), hi = Math.max(prev, p);
    for (const o of this.orders.values()) {
      if (o.status !== "open") continue;
      if ((o.side === "buy" && lo <= o.price) || (o.side === "sell" && hi >= o.price)) { o.filled = o.amount; o.average = o.price; o.status = "closed"; }
    }
    this.price = p; this.hist.push(p);
  }
}

// ---------- unit checks ----------
{
  const o = { notionalPerStep: 100, levels: 3, capSteps: 5, capStepsTrend: 3, skew: 2, widen: 1, sizeUp: 1,
    kSpacing: 1, horizonMin: 30, feeMult: 3, makerFee: 0.0002, volWinMin: 240, trendWinMin: 120, trendT: 2 };
  const p = computeParams({ closes: paths._warm, price: 100, tickSize: 0.01, stepSize: 0.001, o });
  assert(p.spacing > 0.3 && p.spacing < 0.9, "spacing ~ sigma*sqrt(30) for 4%/day: " + p.spacing);
  assert(Math.abs(p.qty - 1) < 0.01, "qty = $100/price");
  const flat = buildQuotes({ price: 100, q: 0, anchor: 100, p, o, tickSize: 0.01, stepSize: 0.001 }).quotes;
  assert.strictEqual(flat.filter(x => x.side === "buy").length, 3); assert.strictEqual(flat.filter(x => x.side === "sell").length, 3);
  const full = buildQuotes({ price: 100, q: p.qMax, anchor: 100, lastBuy: 100, p, o, tickSize: 0.01, stepSize: 0.001 }).quotes;
  assert.strictEqual(full.filter(x => x.side === "buy").length, 0, "no bids at cap");
  const a1 = Math.min(...full.filter(x => x.side === "sell").map(x => x.price));
  const a0 = Math.min(...flat.filter(x => x.side === "sell").map(x => x.price));
  assert(a1 < a0, "asks pulled toward market when long");
  const trend = buildQuotes({ price: 100, q: 0, anchor: 100, p: { ...p, tstat: -3 }, o, tickSize: 0.01, stepSize: 0.001 }).quotes;
  assert.strictEqual(trend.filter(x => x.side === "buy").length, 0, "trend filter blocks knife-catching");
  console.log("unit checks passed  (spacing", p.spacing, "qty", p.qty, ")");
}

// ---------- scenario runs ----------
(async () => {
  for (const [name, series] of Object.entries(paths)) {
    if (name.startsWith("_")) continue;
    NOW = 1.7e12;
    const warm = paths._warm.map(x => x * series[0] / 100);
    const ex = new MockExchange([...warm]);
    const eng = new InventoryEngine({ exchange: ex, symbol: "SOL/FDUSD",
      market: { tickSize: 0.01, stepSize: 0.001, makerFee: 0.0002, takerFee: 0.0005 },
      options: { notionalPerStep: 100, maxLossUsd: 0 }, log: () => {} });
    await eng.init(series[0]);
    let maxInv = 0, minEq = 0;
    for (let t = 1; t < series.length; t++) {
      NOW += 60e3; ex.tick(series[t - 1], series[t]);
      await eng.step(series[t]);
      maxInv = Math.max(maxInv, Math.abs(eng.q)); minEq = Math.min(minEq, eng.equity(series[t]));
      assert(Math.abs(eng.q) <= eng.p.qMax * 1.6 + eng.p.qty * 2.5, `inventory blew past cap: ${eng.q}`);
    }
    const pe = series[series.length - 1];
    const pnl = eng.equity(pe) - Math.abs(eng.q) * pe * 0.0005;
    console.log(`${name.padEnd(22)} pnl ${pnl.toFixed(1).padStart(7)}  maxInv ${maxInv.toFixed(2).padStart(5)}  worstEq ${minEq.toFixed(1).padStart(7)}  fills ${eng.fills.length}  unwinds ${eng.unwinds}`);
  }
  // kill switch
  NOW = 1.7e12;
  const crash = paths["Crash -15% then chop"];
  const ex = new MockExchange(paths._warm.slice());
  let killed = null;
  const eng = new InventoryEngine({ exchange: ex, symbol: "SOL/FDUSD", market: { tickSize: 0.01, stepSize: 0.001, makerFee: 0.0002, takerFee: 0.0005 },
    options: { notionalPerStep: 100, maxLossUsd: 15, stopSpacings: 999 }, log: () => {}, onKill: async (r) => { killed = r; } });
  await eng.init(crash[0]);
  for (let t = 1; t < crash.length && !eng.killed; t++) { NOW += 60e3; ex.tick(crash[t - 1], crash[t]); await eng.step(crash[t]); }
  assert(killed && Math.abs(eng.q) < 0.01 && eng.orders.length === 0, "kill switch flattens and cancels");
  console.log("kill switch ok:", killed);
  Date.now = realNow;
  console.log("ALL TESTS PASSED");
})().catch(e => { console.error(e); process.exit(1); });
