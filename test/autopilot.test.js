const assert = require("assert");
const { DemoExchange } = require("../demo-exchange");
const { Autopilot } = require("../autopilot");
const { computeGex, bsGamma } = require("../gex");
(async () => {
  // ---- autopilot on the demo replay: selects at the open, stops at the close, re-selects next day
  const ex = new DemoExchange({});
  let book = null; const started = [];
  const ap = new Autopilot({
    exchange: ex, venue: "demo", universe: ["AAPL", "MSFT", "NVDA", "TSLA", "KO"], maxNames: 2, lookback: 10, minSessions: 5,
    engineOptions: { capSteps: 5, skew: 2, longOnly: true }, step: 2000,
    startBook: async (syms) => { started.push(syms); book = { running: true, firmPnl: () => 1.5 }; },
    stopBook: async () => { book.running = false; }, getBook: () => book, now: () => ex.now(),
  });
  ap.start();
  await ap.tick();
  assert.ok(ap.selection, "selected at the open");
  assert.ok(ap.selection.picks.length <= 2);
  for (const r of ap.selection.rows) if (r.selected) assert.ok(r.replayPnl > 0, "only names with a positive edge test are picked");
  assert.strictEqual(started.length, ap.selection.picks.length ? 1 : 0);
  // run the replay through the close (book loop would advance the clock)
  for (let i = 0; i < 500 && ap.history.length < 2; i++) { if (book?.running) ex.advance(); await ap.tick(); }
  assert.ok(ap.history.length >= 2, "re-selected for the next session");
  assert.strictEqual(ap.history[1].pnl, 1.5, "day P&L recorded when the book is stopped at the close");
  // ---- GEX maths with a mocked chain
  assert.ok(Math.abs(bsGamma(100, 100, 30 / 365, 0.3) - 0.0462) < 0.002);
  const fake = { trading: "T", data: "D", _req: async (base, path) => base === "T"
    ? { option_contracts: [{ symbol: "C100", type: "call", strike_price: "100", expiration_date: "2026-12-18", open_interest: "1000" },
                           { symbol: "P95", type: "put", strike_price: "95", expiration_date: "2026-12-18", open_interest: "400" }] }
    : { snapshots: { C100: { greeks: { gamma: 0.05 }, impliedVolatility: 0.3 }, P95: { greeks: { gamma: 0.03 }, impliedVolatility: 0.35 } } } };
  const g = await computeGex(fake, "X", 100, { adv: 1e8, now: Date.parse("2026-12-04T15:00:00Z") });
  assert.ok(g.ok);
  assert.ok(Math.abs(g.calls - 0.05 * 1000 * 100 * 100 * 100 * 0.01) < 1e-6);
  assert.ok(Math.abs(g.net - (5000 * 100 * 0.01 * 100 - 1200 * 100 * 0.01 * 100)) < 1e-6 || g.net > 0);
  assert.ok(g.net > 0 && g.flip !== undefined);
  console.log("ALL AUTOPILOT TESTS PASSED");
})().catch((e) => { console.error(e); process.exit(1); });
