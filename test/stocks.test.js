// Offline tests for US-stock mode: Alpaca adapter (mocked HTTP) + session guard + long-only.
const assert = require("assert");
const path = require("path");
const { AlpacaAdapter } = require(path.join(__dirname, "..", "alpaca-adapter.js"));
const { InventoryEngine, buildQuotes } = require(path.join(__dirname, "..", "inventory-engine.js"));

let NOW = Date.parse("2026-12-03T14:30:00Z");     // 09:30 ET
const realNow = Date.now; Date.now = () => NOW;
const CLOSE = Date.parse("2026-12-03T21:00:00Z"); // 16:00 ET

// --- fake Alpaca REST ---
const calls = []; let px = 200; let oid = 0; const orders = new Map();
const bars = Array.from({ length: 300 }, (_, i) => ({ t: new Date(NOW - (300 - i) * 60e3).toISOString(),
  o: 200, h: 200, l: 200, c: 200 * Math.exp(0.0008 * Math.sin(i * 1.7) + (i >= 150 ? 0.02 : 0)), v: 1000 }));
bars.slice(0, 150).forEach((b) => (b.t = new Date(Date.parse(b.t) - 17.5 * 3600e3).toISOString())); // prior session
px = +bars[bars.length - 1].c.toFixed(2);   // live price continues from the last bar
async function fakeFetch(url, { method = "GET", body } = {}) {
  calls.push(`${method} ${url}`);
  const ok = (j) => ({ ok: true, status: 200, text: async () => JSON.stringify(j) });
  const u = new URL(url);
  if (u.pathname === "/v2/clock") {
    const open = NOW < CLOSE;
    return ok({ timestamp: new Date(NOW).toISOString(), is_open: open,
      next_close: new Date(open ? CLOSE : CLOSE + 86400e3).toISOString(), next_open: new Date(CLOSE + 17.5 * 3600e3).toISOString() });
  }
  if (u.pathname.startsWith("/v2/assets/")) return ok({ symbol: "AAPL", tradable: true, shortable: true, easy_to_borrow: true });
  if (u.pathname.endsWith("/trades/latest")) return ok({ trade: { p: px, t: new Date(NOW).toISOString() } });
  if (u.pathname.endsWith("/bars")) { assert(u.searchParams.get("sort") === "desc"); return ok({ bars: [...bars].reverse() }); }
  if (u.pathname === "/v2/orders" && method === "POST") {
    const b = JSON.parse(body); const id = "o" + ++oid;
    assert.strictEqual(b.time_in_force, "day"); assert(Number.isInteger(+b.qty), "whole shares only");
    const o = { id, symbol: b.symbol, side: b.side, type: b.type, qty: b.qty, limit_price: b.limit_price, status: "new", filled_qty: "0" };
    if (b.type === "market") Object.assign(o, { status: "filled", filled_qty: b.qty, filled_avg_price: String(px) });
    orders.set(id, o); return ok(o);
  }
  if (u.pathname === "/v2/orders" && method === "GET") {
    assert.strictEqual(u.searchParams.get("symbols"), "AAPL");
    return ok([...orders.values()].filter((o) => ["new", "partially_filled"].includes(o.status)));
  }
  if (u.pathname.startsWith("/v2/orders/")) {
    const o = orders.get(u.pathname.split("/").pop());
    if (method === "DELETE") { if (o && o.status === "new") o.status = "canceled"; return { ok: true, status: 204, text: async () => "" }; }
    return ok(o);
  }
  throw new Error("unexpected " + url);
}
function cross(prev, p) {
  for (const o of orders.values()) {
    if (o.status !== "new" || o.type !== "limit") continue;
    const lp = +o.limit_price;
    if ((o.side === "buy" && Math.min(prev, p) <= lp) || (o.side === "sell" && Math.max(prev, p) >= lp))
      Object.assign(o, { status: "filled", filled_qty: o.qty, filled_avg_price: o.limit_price });
  }
}

(async () => {
  const ex = new AlpacaAdapter({ keyId: "k", secret: "s", fetchImpl: fakeFetch });
  const m = await ex.loadSymbol("AAPL");
  assert.strictEqual(m.precision.price, 0.01);
  // ohlcv sorted oldest first
  const o = await ex.fetchOHLCV("AAPL", "1m", undefined, 300);
  assert(o[0][0] < o[o.length - 1][0]);

  const guard = ex.sessionGuard({ warmupMin: 5, reduceMin: 20, flattenMin: 5 });
  assert.strictEqual((await guard()).phase, "warmup");
  NOW += 6 * 60e3; assert.strictEqual((await guard()).phase, "open");

  const eng = new InventoryEngine({ exchange: ex, symbol: "AAPL", market: { tickSize: 0.01, stepSize: 1, makerFee: 0.00003, takerFee: 0.00003 },
    options: { notionalPerStep: 2000, wholeUnits: true, longOnly: true, session: guard }, log: () => {} });
  await eng.init(px);
  assert.strictEqual(eng.p.qty, 10, "10 shares x $200 = $2000 per step");
  assert(eng.p.spacing > 0.05 && eng.p.spacing < 1.5, "spacing sane, overnight gap excluded: " + eng.p.spacing);
  // long-only with q=0 -> bids only
  assert(eng.orders.every((x) => x.side === "buy") && eng.orders.length === 3, "long-only flat: 3 bids, no asks");

  // walk price down through the bids, then up; trade the whole session
  let prev = px, maxQ = 0, minQ = 0, sawClosing = false;
  for (let t = 0; NOW < CLOSE + 10 * 60e3; t++) {
    NOW += 60e3;
    px = +(204 + 2.5 * Math.sin(t / 40) - (t < 120 ? t * 0.01 : 1.2)).toFixed(2);
    cross(prev, px); prev = px;
    const r = await eng.step(px);
    if (r.phase === "closing") { sawClosing = true;
      const q = eng.q; const bids = eng.orders.filter((x) => x.side === "buy").length;
      if (q >= 0) assert.strictEqual(bids, 0, "closing: no new buys when long"); }
    // reduce-only/long-only: open sell size never exceeds inventory
    const sellQty = eng.orders.filter((x) => x.side === "sell").reduce((a, x) => a + x.qty, 0);
    assert(sellQty <= Math.max(0, eng.q) + 1e-9, `sells ${sellQty} > inventory ${eng.q}`);
    maxQ = Math.max(maxQ, eng.q); minQ = Math.min(minQ, eng.q);
  }
  assert(sawClosing, "closing phase reached");
  assert(minQ >= 0, "long-only never went short");
  assert.strictEqual(eng.q, 0, "flat after the close");
  assert.strictEqual([...orders.values()].filter((o) => o.status === "new").length, 0, "no orders left overnight");
  console.log(`session ok: fills ${eng.fills.length}, max inv ${maxQ} sh, pnl ${eng.equity(px).toFixed(2)}, API calls ${calls.length}`);
  const perMin = calls.length / (6.5 * 60);
  assert(perMin < 60, "well inside Alpaca 200 req/min: " + perMin.toFixed(1));
  Date.now = realNow;
  console.log("ALL STOCK TESTS PASSED");
})().catch((e) => { console.error(e); process.exit(1); });
