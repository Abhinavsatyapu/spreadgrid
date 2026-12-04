const assert = require("assert");
const { healthSignal, earningsStatus, tallyFromFills } = require("../signals");
// health
assert.strictEqual(healthSignal({ rt: 8, rtPnl: 1, ex: 1, exPnl: -1 }).level, "wait");
assert.strictEqual(healthSignal({ rt: 2, rtPnl: 1, ex: 0, exPnl: 0 }).level, "wait");
assert.strictEqual(healthSignal({ rt: 30, rtPnl: 9, ex: 2, exPnl: -6 }).level, "green");     // 15/exit vs break-even 10
assert.strictEqual(healthSignal({ rt: 20, rtPnl: 6, ex: 3, exPnl: -9 }).level, "amber");     // 6.7 vs 10
assert.strictEqual(healthSignal({ rt: 10, rtPnl: 3, ex: 4, exPnl: -12 }).level, "red");      // 2.5 vs 10
assert.strictEqual(healthSignal({ rt: 22, rtPnl: -1, ex: 0, exPnl: 0 }).level, "red");       // round trips not earning
assert.strictEqual(healthSignal({ rt: 12, rtPnl: 2, ex: 0, exPnl: 0 }).level, "green");       // no exits yet
const own = healthSignal({ rt: 40, rtPnl: 20, ex: 4, exPnl: -4 });                          // avg +0.5 vs -1 -> break-even 3 (floor)
assert.strictEqual(own.breakeven, 3); assert.strictEqual(own.level, "green");
// tally from records
const t = tallyFromFills([
  { symbol: "MU", day: "2026-12-01", data: { kind: "roundtrip", closedSteps: 1, closedPnl: 0.4 } },
  { symbol: "MU", day: "2026-12-02", data: { kind: "exit", closedSteps: 2, closedPnl: -5 } },
  { symbol: "MU", day: "2026-12-02", data: { kind: "open" } }]);
assert.deepStrictEqual([t.MU.rt, t.MU.ex, t.MU.days], [1, 2, 2]);
// earnings: MU reports Thu 2026-12-17 after the close -> reaction Fri 12-18
const cal = { map: { MU: [{ date: "2026-12-17", time: "post" }], AAPL: [{ date: "2026-12-14", time: "pre" }], X: [{ date: "2026-12-11", time: "unknown" }] }, source: "test" };
assert.strictEqual(earningsStatus("MU", cal, "2026-12-04").level, "none");
assert.strictEqual(earningsStatus("MU", cal, "2026-12-15").level, "amber");
assert.strictEqual(earningsStatus("MU", cal, "2026-12-17").level, "amber");     // reports after today's close
assert.strictEqual(earningsStatus("MU", cal, "2026-12-18").level, "red");       // reaction day
assert.strictEqual(earningsStatus("AAPL", cal, "2026-12-14").level, "red");     // before the open
assert.strictEqual(earningsStatus("AAPL", cal, "2026-12-11").level, "amber");   // Friday, 1 trading day away
assert.strictEqual(earningsStatus("X", cal, "2026-12-14").level, "red");        // unknown time: day after also risky
assert.strictEqual(earningsStatus("ZZZ", cal, "2026-12-04").level, "none");
assert.strictEqual(earningsStatus("AAPL", cal, "2026-12-15").level, "none");        // reaction day passed
assert.strictEqual(earningsStatus("MU", cal, "2026-12-21").level, "none");
console.log("ALL SIGNAL TESTS PASSED");
