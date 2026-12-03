// Self-tuner on 21 real TSLA sessions (Mar-Apr 2023, 1-minute bars).
const assert = require("assert"); const path = require("path");
const { tune, splitSessions, DEFAULT_GRID } = require(path.join(__dirname, "..", "self-tuner.js"));
const { InventoryEngine } = require(path.join(__dirname, "..", "inventory-engine.js"));
const bars = require("./tsla_21sessions.json");

assert.strictEqual(splitSessions(bars, { session: true }).length, 21, "21 sessions split on overnight gaps");
const base = { notionalPerStep: 2000, makerFee: 0.00003, takerFee: 0.00003, wholeUnits: true };
const t0 = Date.now();
const r = tune(bars, base, { tickSize: 0.01, stepSize: 1 }, { session: true, lookback: 20 });
const ms = Date.now() - t0;
assert.strictEqual(r.table.length, DEFAULT_GRID.length);
assert.strictEqual(r.sessions, 20);
assert(r.table[0].pnl >= r.table[r.table.length - 1].pnl, "sorted best first");
assert.strictEqual(r.trade, r.table[0].pnl > 0 && r.table[0].t > 0.5, "trade only with an edge");
console.log(`tune: ${r.trade ? "TRADE " + JSON.stringify(r.best) : "SIT OUT (" + r.reason + ")"} in ${ms} ms`);
console.log("top 3:", r.table.slice(0, 3).map(x => `${JSON.stringify(x.params)} ${x.pnl.toFixed(0)}`).join(" | "));
assert(ms < 20000, "fast enough to run between sessions");

// a strict threshold forces SIT OUT
const r2 = tune(bars, base, { tickSize: 0.01, stepSize: 1 }, { session: true, lookback: 20, minT: 99 });
assert.strictEqual(r2.trade, false);

// paused engine never adds risk
(async () => {
  const ex = { fetchOHLCV: async () => bars.slice(0, 300).map(b => b), fetchOpenOrders: async () => [], fetchOrder: async () => ({}),
    createOrder: async (s, t, side, q, p) => { placed.push(side); return { id: String(placed.length) }; }, cancelOrder: async () => ({}) };
  const placed = [];
  const eng = new InventoryEngine({ exchange: ex, symbol: "TSLA", market: { tickSize: 0.01, stepSize: 1 }, options: { notionalPerStep: 2000, wholeUnits: true }, log: () => {} });
  eng.setPaused(true, "test");
  await eng.init(bars[299][4]);
  assert.strictEqual(placed.length, 0, "flat + paused => no orders");
  eng.q = 20; eng.avgCost = bars[299][4];
  await eng.reconcile(bars[299][4], true);
  assert(placed.length > 0 && placed.every(s => s === "sell"), "paused with inventory => only reducing orders");
  eng.applyTuning({ kSpacing: 2, capSteps: 3 }, { reason: "test" });
  assert.strictEqual(eng.o.kSpacing, 2); assert.strictEqual(eng.lastTune, 0);
  console.log("ALL SELF-TUNE TESTS PASSED");
})().catch(e => { console.error(e); process.exit(1); });
