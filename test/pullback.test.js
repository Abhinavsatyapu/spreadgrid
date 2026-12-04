const assert = require("assert");
const fs = require("fs");
const path = require("path");
const S = require("../pullback-squeeze");
const { cashSessionComplete, lastCompletedSessionDate } = require("../pullback-data");

assert.strictEqual(S.weekEndingFriday("2024-01-05"), "2024-01-05");
assert.strictEqual(S.weekEndingFriday("2024-01-06"), "2024-01-12");
assert.strictEqual(S.weekEndingFriday("2024-01-08"), "2024-01-12");
assert.strictEqual(S.weekEndingFriday("2024-01-01"), "2024-01-05");
assert.strictEqual(S.previousWeekday("2024-01-08"), "2024-01-05");
assert.deepStrictEqual(S.businessDays("2024-01-05", "2024-01-08"), ["2024-01-05", "2024-01-08"]);
assert.deepStrictEqual(S.spreadIndices(10, 8), [0, 1, 2, 3, 5, 6, 7, 9]);
assert.deepStrictEqual(S.spreadIndices(3, 8), [0, 1, 2]);

assert.strictEqual(S.passes({ sma20: 90, sma50: 100, sma200: 80, range: 0.02, prevRanges: [0.03, 0.04], closePos: 0.7 }), true);
assert.strictEqual(S.passes({ sma20: 90, sma50: 100, sma200: 80, range: 0.02, prevRanges: [0.03, 0.04], closePos: 0.699 }), false);
assert.strictEqual(S.passes({ sma20: 90, sma50: 100, sma200: 80, range: 0.03, prevRanges: [0.03, 0.04], closePos: 0.9 }), false);
assert.strictEqual(S.passes({ sma20: 101, sma50: 100, sma200: 80, range: 0.01, prevRanges: [0.03, 0.04], closePos: 0.9 }), false);
assert.strictEqual(S.passes({ sma20: 90, sma50: 70, sma200: 80, range: 0.01, prevRanges: [0.03, 0.04], closePos: 0.9 }), false);

const touch = S.settleLong(100, [
  { date: "2024-01-08", o: 100, h: 101, l: 99, c: 100 },
  { date: "2024-01-09", o: 97, h: 98, l: 93, c: 94 },
]);
assert.strictEqual(touch.why, "stop");
assert.strictEqual(touch.exit, 94);
assert.strictEqual(touch.exitDate, "2024-01-09");
assert.strictEqual(touch.pnl, -915);

const gap = S.settleLong(100, [{ date: "2024-01-08", o: 90, h: 91, l: 88, c: 89 }]);
assert.strictEqual(gap.why, "stop");
assert.strictEqual(gap.exit, 90);
assert.strictEqual(gap.pnl, -1515);

const held = S.settleLong(100, [
  { date: "2024-01-08", o: 100, h: 105, l: 99, c: 104 },
  { date: "2024-01-12", o: 104, h: 112, l: 103, c: 110 },
]);
assert.strictEqual(held.why, "week_close");
assert.strictEqual(held.exit, 110);
assert.strictEqual(held.pnl, 1485);

const m = S.metricsOf([
  { date: "2024-01-05", pnl: 100, why: "week_close" },
  { date: "2024-01-05", pnl: -40, why: "stop" },
  { date: "2024-01-08", pnl: 10, why: "week_close" },
], 1000);
assert.strictEqual(m.trades, 3);
assert.strictEqual(m.winRate, 2 / 3);
assert.strictEqual(m.avgWin, 55);
assert.strictEqual(m.avgLoss, -40);
assert.strictEqual(m.profitFactor, 110 / 40);
assert.strictEqual(m.totalPnl, 70);
assert.strictEqual(m.totalReturn, 0.07);
assert.strictEqual(m.stoppedPct, 1 / 3);
assert.ok(Math.abs(m.maxDrawdown - (-40 / 1100)) < 1e-12);
assert.ok(Math.abs(m.sharpe - 15.715) < 0.01, m.sharpe);

function dates(n, start = "2010-01-04") {
  const out = [];
  const d = new Date(start + "T00:00:00Z");
  while (out.length < n) {
    const wd = d.getUTCDay();
    if (wd !== 0 && wd !== 6) out.push(d.toISOString().slice(0, 10));
    d.setUTCDate(d.getUTCDate() + 1);
  }
  return out;
}
const ds = dates(270);
const closes = ds.map((_, i) => {
  if (i < 220) return 80 + i * 0.6;
  if (i < 245) return 80 + 219 * 0.6 - (i - 219) * 1.4;
  if (i < 250) return 176;
  if (i < 255) return 180;
  return 182;
});
const stock = ds.map((date, i) => {
  const c = closes[i];
  const span = c * (i >= 245 && i < 250 ? 0.008 : 0.04);
  const pos = i >= 245 && i < 250 ? 0.9 : 0.5;
  const l = c - span * pos;
  return { date, o: c * 0.997, h: l + span, l, c };
});
const qqqC = ds.map((_, i) => i < 200 ? 100 : 100 - (i - 200) * 0.3);
const qqq = ds.map((date, i) => ({ date, o: qqqC[i], h: qqqC[i] * 1.01, l: qqqC[i] * 0.99, c: qqqC[i] }));
const bt = S.runBacktest({ AAPL: stock, QQQ: qqq, SPY: stock }, { today: "2099-01-01", sessionComplete: true });
assert.strictEqual(bt.trades.length, 1);
assert.strictEqual(bt.trades[0].sym, "AAPL");
assert.strictEqual(bt.trades[0].why, "week_close");
assert.strictEqual(bt.trades[0].regime, "below");
assert.ok(bt.trades.every((t) => !S.EXCLUDE.has(t.sym)));
const gross = S.SIZE * (bt.trades[0].exit / bt.trades[0].entry - 1);
assert.ok(Math.abs(bt.trades[0].pnl - (gross - S.COST * 2 * S.SIZE)) < 0.02);

const gapStock = stock.map((b) => b.date === "2010-12-21"
  ? { ...b, o: 160, l: 150, h: Math.max(b.h, 160) }
  : b);
const stopped = S.runBacktest({ AAPL: gapStock, QQQ: qqq }, { today: "2099-01-01", sessionComplete: true });
assert.strictEqual(stopped.trades[0].why, "stop");
assert.strictEqual(stopped.trades[0].exit, 160);
assert.strictEqual(stopped.trades[0].exitDate, "2010-12-21");

const cut = (limit) => ({
  AAPL: stock.filter((b) => b.date <= limit),
  QQQ: qqq.filter((b) => b.date <= limit),
});
const pending = S.latestRead(cut("2010-12-17"), { today: "2010-12-18", sessionComplete: true });
assert.strictEqual(pending.phase, "awaiting-entry");
assert.ok(pending.names.some((n) => n.sym === "AAPL" && n.selected && n.status === "pending"));
const live = S.latestRead(cut("2010-12-22"), { today: "2010-12-22", sessionComplete: false });
assert.strictEqual(live.phase, "in-trade");
const aapl = live.names.find((n) => n.sym === "AAPL");
assert.strictEqual(aapl.status, "open");
assert.ok(aapl.stop < aapl.entry);

assert.strictEqual(cashSessionComplete(Date.parse("2026-12-05T15:00:00Z")), true);
assert.strictEqual(cashSessionComplete(Date.parse("2026-12-04T15:00:00Z")), false);
assert.strictEqual(cashSessionComplete(Date.parse("2026-12-04T21:30:00Z")), true);
assert.strictEqual(lastCompletedSessionDate(Date.parse("2026-12-07T14:00:00Z")), "2026-12-04");

const root = path.join(__dirname, "..");
assert.ok(fs.readFileSync(path.join(root, "desk.html"), "utf8").includes('href="/pullback"'));
assert.ok(fs.readFileSync(path.join(root, "server.js"), "utf8").includes('"/pullback"'));
assert.ok(fs.readFileSync(path.join(root, "server.js"), "utf8").includes('"/api/pullback"'));
assert.ok(!fs.readFileSync(path.join(root, "desk-http.js"), "utf8").includes("pullback"));

console.log("ALL PULLBACK TESTS PASSED");
