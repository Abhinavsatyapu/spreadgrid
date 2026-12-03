// Trend-adaptive asymmetry, desk rules and the decision layer.
const assert = require("assert"); const path = require("path");
const { buildQuotes, InventoryEngine, DEFAULTS } = require(path.join(__dirname, "..", "inventory-engine.js"));
const o = { ...DEFAULTS, trendSkew: 0.5, trendSize: 1.0, trendGate: true };
const p = (t) => ({ spacing: 0.3, target: 0.3, qty: 10, qMax: 50, tstat: t, capSteps: 5, sigma: 0.001 });
const sum = (q, side) => q.filter((x) => x.side === side).reduce((a, x) => a + x.qty, 0);
const nearest = (q, side, px) => Math.min(...q.filter((x) => x.side === side).map((x) => Math.abs(x.price - px)));

// flat, downtrend (t = -1.5 => s = -0.75): buy less, sell more, quotes lean lower
let dn = buildQuotes({ price: 100, q: 0, anchor: 100, p: p(-1.5), o, tickSize: 0.01, stepSize: 1 }).quotes;
let fl = buildQuotes({ price: 100, q: 0, anchor: 100, p: p(0), o, tickSize: 0.01, stepSize: 1 }).quotes;
let up = buildQuotes({ price: 100, q: 0, anchor: 100, p: p(1.5), o, tickSize: 0.01, stepSize: 1 }).quotes;
assert(sum(dn, "buy") < sum(fl, "buy") && sum(dn, "sell") > sum(fl, "sell"), "downtrend: buy less, sell more");
assert(sum(up, "buy") > sum(fl, "buy") && sum(up, "sell") < sum(fl, "sell"), "uptrend: mirror");
assert(nearest(dn, "buy", 100) > nearest(fl, "buy", 100), "downtrend: bids further away");
assert(nearest(dn, "sell", 100) < nearest(fl, "sell", 100), "downtrend: offers closer");
// strong downtrend gate
let gate = buildQuotes({ price: 100, q: 0, anchor: 100, p: p(-3), o, tickSize: 0.01, stepSize: 1 }).quotes;
assert.strictEqual(sum(gate, "buy"), 0, "strong downtrend: no new buys");
// toxic/vol block stops only NEW risk: long inventory still gets its exits, no new bids
let blk = buildQuotes({ price: 100, q: 20, anchor: 100, lastBuy: 100, p: p(0), o, tickSize: 0.01, stepSize: 1, blockBid: true, blockAsk: true }).quotes;
assert(sum(blk, "buy") === 0 && sum(blk, "sell") > 0, "blocks never stop exits");
console.log("asymmetry + blocks ok:", { flat: [sum(fl, "buy"), sum(fl, "sell")], down: [sum(dn, "buy"), sum(dn, "sell")], up: [sum(up, "buy"), sum(up, "sell")] });

// decision layer + toxic + daily stop, driven through the engine with a fake clock
(async () => {
  let now = 1.7e12; const placed = [];
  const ex = { fetchOHLCV: async () => Array.from({ length: 300 }, (_, i) => [now - (300 - i) * 60e3, 100, 100, 100, 100 + 0.05 * Math.sin(i), 1]),
    fetchOpenOrders: async () => [], fetchOrder: async (id) => ({ id, status: "canceled", filled: 0 }),
    createOrder: async (s, t, side, q, px) => { placed.push([t, side, q]); return { id: String(placed.length), status: t === "market" ? "closed" : "open", filled: t === "market" ? q : 0, average: px || 100 }; },
    cancelOrder: async () => ({}) };
  const eng = new InventoryEngine({ exchange: ex, symbol: "X", market: { tickSize: 0.01, stepSize: 1 }, log: () => {},
    options: { notionalPerStep: 1000, wholeUnits: true, toxN: 2, toxWinMin: 5, toxCoolMin: 10, dayStop: 1, clock: () => now } });
  await eng.init(100);
  let d = eng.decide(100); assert.strictEqual(d.action, "MAKE_TWO_SIDED", "flat + range -> make two-sided: " + d.action);
  // two buy fills inside 5 minutes -> toxic block on buys
  eng._applyFill("buy", 99.9, 10); now += 60e3; eng._applyFill("buy", 99.8, 10); now += 60e3;
  await eng.step(99.8);
  assert(eng.blockUntil.buy > now, "toxic flow blocks new buys");
  assert(eng.orders.length === 0 || eng.lastQuote.quotes.every((x) => x.side === "sell"), "only exits while blocked and long");
  d = eng.decide(99.8);
  assert(["PAUSE_NEW_RISK", "LEAN_TO_UNLOAD"].includes(d.action), "long + toxic -> pause/unload: " + d.action);
  // big loss -> daily stop flattens
  await eng.step(90);
  assert(eng.dayStopped && Math.abs(eng.q) < 1, "daily stop flattened the position");
  assert.strictEqual(eng.decide(90).action, "DAY_STOPPED");
  console.log("decision layer + toxic + daily stop ok");
  console.log("ALL RULE TESTS PASSED");
})().catch((e) => { console.error(e); process.exit(1); });
