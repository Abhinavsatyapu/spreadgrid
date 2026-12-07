// Unit test for the server-side options paper trader (no network).
const assert = require("assert"), os = require("os"), path = require("path");
const { OptionsPaperTrader } = require("../omm-paper");
const file = path.join(os.tmpdir(), `omm-paper-test-${process.pid}.json`);
const T = new OptionsPaperTrader({ desk: {}, file, crypto: ["BTC"], stocks: [], capital: 100000 });
const b = T.book({ venue: "deribit", symbol: "BTC" });
const exp = Date.now() + 7 * 86400e3;
const opt = (o) => ({ name: "BTC-X-80000-C", strike: 80000, call: true, expiryMs: exp, mult: 1, iv: 0.6, mark: 2000, delta: 0.5, gamma: 0.00003, vega: 40, theta: -60,
  feeUsd: 48, last: null, lastTs: null, vol24: 10, quote: { ok: true, bid: 1950, ask: 2050, edgeSide: 50, why: "two-sided" }, tick: 5, bid: 1900, ask: 2100, ...o });
const snap = (o, spot = 80000) => ({ spot, hedgePrice: spot, options: [opt(o)] });
let t = Date.now();
T.step(b, snap({}), t);                                      // posts quotes
assert.ok(b.quotes["BTC-X-80000-C"], "quote posted");
T.step(b, snap({ ask: 1950, bid: 1850 }), t += 5000);         // market offer comes down to our bid -> we buy 0.1
assert.strictEqual(b.pos["BTC-X-80000-C"].qty, 0.1, "bought 0.1");
assert.ok(Math.abs(b.capture - 0.1 * (2000 - 1950)) < 1e-9, "captured $5 vs fair");
T.step(b, snap({ last: 2060, vol24: 11, bid: 1950, ask: 2150 }), t += 5000);   // trade printed above our offer -> we sell 0.1
assert.ok(!b.pos["BTC-X-80000-C"], "flat after selling");
assert.strictEqual(b.nFills, 2);
// round trip: bought 1950, sold 2050 (our offer) on 0.1 = +$10, minus fees 2 x 2.4
const optCash = b.cash + b.hedge.units * 80000 + b.hedgeCost;   // strip out the delta hedge it placed after the first fill
assert.ok(Math.abs(optCash - (10 - 4.8)) < 1e-6, `option cash ${optCash}`);
// hedging: build a big short-call position, check an urgent hedge fires and delta is ~flat afterwards
b.pos["BTC-Y"] = { qty: -3, strike: 80000, call: true, expiryMs: exp, mult: 1, iv: 0.6, avg: 2000 };
T.step(b, { spot: 80000, hedgePrice: 80000, options: [opt({ name: "BTC-Y" })] }, t += 5000);
assert.ok(b.hedge.units > 1.4 && b.hedge.units < 1.6 + 0.1, `hedge units ${b.hedge.units}`);
assert.ok(Math.abs(b.delta) < 1e-9, "delta flat after hedge");
// expiry settles at intrinsic
b.pos["BTC-Y"].expiryMs = t; T.step(b, { spot: 81000, hedgePrice: 81000, options: [] }, t += 5000);
assert.ok(!b.pos["BTC-Y"], "expired option settled");
// daily loss limit halts quoting
b.dayStart = b.equity + 5000; T.step(b, snap({}, 81000), t += 5000);
assert.ok(b.halted && Object.keys(b.quotes).length === 0, "halted after 2% day loss");
// quote leaning (omm-lean.js)
const { leanQuote } = require("../omm-lean");
const base = { mark: 28, bid: 27.40, ask: 28.60, mult: 100, tick: 0.05, vega: 37, delta: 52, quote: { ok: true, bid: 27.45, ask: 28.55, edgeSide: 30, why: "two-sided" } };
let l = leanQuote(base, {});
assert.deepStrictEqual([l.bid, l.ask], [27.45, 28.55], "no lean without inventory");
l = leanQuote(base, { bookVega: -1500, vegaLimit: 1500, maxVega: 37 });          // short vega at the limit -> raise both, bid capped at fair - edge
assert.ok(l.bid > 27.45 && l.bid <= 27.70 + 1e-9 && l.ask > 28.55, `short-vega lean ${l.bid} ${l.ask}`);
l = leanQuote(base, { bookVega: 1500, vegaLimit: 1500, maxVega: 37 });           // long vega -> lower both, offer floored at fair + edge
assert.ok(l.bid < 27.45 && l.ask < 28.55 && l.ask >= 28.30 - 1e-9, `long-vega lean ${l.bid} ${l.ask}`);
l = leanQuote(base, { ivMinusRv: 0.15 });                                         // IV rich -> lean to sell
assert.ok(l.ask < 28.55 && l.bid < 27.45, "IV above RV leans to sell");
l = leanQuote(base, { move: 1.0 });                                               // $1 move x 0.52 = 0.52 > 0.30 edge -> pull
assert.ok(l.pulled && !l.ok, "pulled on a fast move");
l = leanQuote(base, { move: 0.3, fast: true });                                   // within fast window -> double edge
assert.ok(l.bid <= 27.40 + 1e-9 && l.ask >= 28.60 - 1e-9, `fast widen ${l.bid} ${l.ask}`);
console.log("OPTIONS PAPER TRADER TESTS PASSED");
require("fs").rmSync(file, { force: true });
