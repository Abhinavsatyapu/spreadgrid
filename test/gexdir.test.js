// gex_dir_v1 (F4) rules: one block per rule, plus parity with the Python research engine.
const assert = require("assert");
const fs = require("fs");
const os = require("os");
const path = require("path");
const G = require("../gex-dir");
const { GexDirDesk, atr14, zoneInputs } = require("../gex-dir-desk");
const { readStrategy } = require("../desk-ui");
const { DeskRun } = require("../desk-run");

const C = G.DEFAULTS;
const near = (a, b, tol, msg) => assert.ok(Math.abs(a - b) <= tol, `${msg}: ${a} vs ${b}`);
let bar = 0;
const B = (o, h, l, c, min) => ({ ts: new Date(Date.UTC(2026, 11, 4, 15) + bar++ * 300e3).toISOString(), o, h, l, c, min: min ?? 600 + (bar % 60) * 5 });
const base = { symbol: "TST", open: 100, atr: 2, gex: 0.3, pw: 98, cw: 102.5, qqqGex: 0.2 };

// ── 1. Parity with the Python engine (39 traded name-days, Oct 9 – Dec 3, F4 sizing, no firm limits) ──
{
  const fx = JSON.parse(fs.readFileSync(path.join(__dirname, "gexdir_parity.json"), "utf8"));
  let tj = 0, tp = 0;
  for (const r of fx) {
    const p = G.planName({ symbol: r.symbol, open: r.open, atr: r.atr, gex: r.gex, pw: r.pw, cw: r.cw, qqqGex: r.qqq });
    assert.strictEqual(p.qty, r.q, `${r.symbol} ${r.day} qty`); assert.strictEqual(p.cap, r.cap, `${r.symbol} ${r.day} cap`);
    const b = new G.GexDirName(p);
    r.bars.forEach(([ts, o, h, l, c, min, g], j) => { b.step({ ts, o, h, l, c, min, gex: g }); if (j === r.bars.length - 1 && b.lots.length) b.flatten(c, "close"); });
    assert.strictEqual(b.fills, r.fills, `${r.symbol} ${r.day} fills`);
    near(b.real, r.real, 0.01, `${r.symbol} ${r.day} P/L`);
    tj += b.real; tp += r.real;
  }
  near(tj, tp, 0.05, "parity total");
  assert.ok(fx.length >= 30);
}

// ── 2. QQQ prior-day gate ──
{
  assert.strictEqual(G.planName({ ...base, gex: 0.3, qqqGex: 0.2 }).mode, "long-grid");
  const a = G.planName({ ...base, gex: 0.3, qqqGex: -0.1 });
  assert.strictEqual(a.mode, "stand-aside"); assert.ok(/QQQ.*blocks longs/.test(a.reasons[0]));
  assert.strictEqual(G.planName({ ...base, gex: -0.3, qqqGex: -0.2 }).mode, "short-grid");
  const b = G.planName({ ...base, gex: -0.3, qqqGex: 0.05 });
  assert.strictEqual(b.mode, "stand-aside"); assert.ok(/blocks shorts/.test(b.reasons[0]));
  assert.strictEqual(G.planName({ ...base, qqqGex: null }).mode, "stand-aside", "no QQQ score -> stand aside");
  assert.strictEqual(G.planName({ ...base, qqqGex: 0 }).mode, "stand-aside", "QQQ exactly 0 allows neither side");
}

// ── 3. Box, 0.25 ATR zone, stop 0.75 ATR beyond the wall, 10:00 open as P0 ──
{
  const p = G.planName(base);
  assert.strictEqual(p.S, 98); assert.strictEqual(p.R, 102.5);
  near(p.band, 0.5, 1e-9, "zone = 0.25 ATR"); near(p.Lstop, 96.5, 1e-9, "long stop = pw - 0.75 ATR"); near(p.Hstop, 104, 1e-9, "short stop = cw + 0.75 ATR");
  near(p.spacing, 0.18, 1e-9, "spacing = 0.09 ATR");
  near(p.levelsLong[0], 98.5, 1e-9, "first buy at put wall + zone");
  const far = G.planName({ ...base, pw: 90, cw: 120 });
  near(far.S, 98.5, 1e-9, "far put wall -> P0 - 0.75 ATR"); near(far.R, 101.5, 1e-9, "far call wall -> P0 + 0.75 ATR");
  assert.strictEqual(C.startMin, 600, "books start 10:00 ET");
}

// ── 4. Risk sizing: a full ladder + core stopped out loses <= $450 (60% of the $750 day budget) ──
{
  for (const x of [base, { ...base, gex: -0.4, qqqGex: -0.3 }, { ...base, atr: 0.6, open: 30, pw: 29.5, cw: 30.8 }]) {
    const p = G.planName(x);
    const L = p.side === 1 ? p.levelsLong.slice(0, p.cap) : Array.from({ length: p.cap }, (_, k) => p.R - p.band + k * p.spacing);
    const stop = p.side === 1 ? p.Lstop : p.Hstop;
    const loss = p.qty * (L.reduce((a, l) => a + Math.abs(l - stop), 0) + Math.abs(L[0] - stop));
    assert.ok(loss <= 450 + 1e-6, `ladder loss ${loss}`);
    assert.ok(p.qty * (p.cap + 1) * x.open <= 15000 + 1e-6, "name cap $15k");
  }
  assert.strictEqual(C.riskUsd, 450);
}

// ── 5. Short only after a 5-minute close rejecting back below the call-wall zone ──
{
  const p = G.planName({ ...base, gex: -0.4, qqqGex: -0.3 });
  const b = new G.GexDirName(p);
  b.step(B(100, 101, 99.8, 100.5)); assert.strictEqual(b.levelsShort.length, 0, "no shorts before the top");
  b.step(B(100.5, 102.3, 100.4, 102.2)); assert.strictEqual(b.levelsShort.length, 0, "touch without a rejection close: still no shorts");
  assert.strictEqual(b.lots.length, 0);
  b.step(B(102.2, 102.4, 101.5, 101.6)); // closes < R - zone - 0.5*spacing = 101.91
  assert.ok(b.armedShort && b.levelsShort.length > 0, "armed after the rejection close");
  near(b.levelsShort[0], 101.6 + p.spacing, 1e-9, "first short level one spacing over the close");
  assert.strictEqual(b.lots.filter((x) => !x.core).length, 0, "no grid short fills inside the arming bar");
  assert.strictEqual(b.lots.filter((x) => x.core && x.side === -1).length, 1, "core short at the rejection close");
  b.step(B(101.6, 101.85, 101.5, 101.7)); assert.strictEqual(b.lots.filter((x) => !x.core).length, 1, "next bar can fill the first short level");
}

// ── 6. Scaled unwind: 1/3 at target, then 2x and 3x ──
{
  const p = G.planName({ ...base, open: 100, pw: 99.6, cw: 104 });
  const b = new G.GexDirName({ ...p, qty: 9 }); b.q = 9;
  b.step(B(100, 100.05, 99.9, 99.95));
  b.step(B(99.95, 99.96, p.levelsLong[0] - 0.05, p.levelsLong[0] - 0.02)); // first buy fills
  const lot = b.lots.find((x) => !x.core); assert.ok(lot, "grid long filled");
  const q0 = lot.qty, lvl0 = lot.lvl;
  const t1 = lvl0 + b.tm * b.s * Math.max(0.5, 1 - 0.5 * b.skew * b.n(1) / b.cap);
  b.step(B(lot.px, t1 + 0.02, lot.px - 0.01, t1 + 0.015));
  const rest = b.lots.find((x) => !x.core);
  assert.strictEqual(rest.qty, q0 - G.pyRound(q0 / 3), "1/3 sold at the first target");
  assert.strictEqual(rest.stage, 1); near(rest.lvl, lvl0 + b.s, 1e-9, "rest moves out one target step (2x)");
  assert.ok(b.fillLog.some((f) => f.why === "target"));
}

// ── 7. Live GEX: peak-drop 0.10 with 2 consecutive readings; absolute backstop; mirror for shorts ──
{
  const p = G.planName({ ...base, gex: 0.30 });
  const b = new G.GexDirName(p);
  b.lots.push({ side: 1, lvl: 98.5, px: 98.5, qty: 5, i: 0 });
  assert.deepStrictEqual(b.onReading(0.45, 99), [], "new peak 0.45");
  assert.deepStrictEqual(b.onReading(0.34, 99), [], "one reading 0.11 under the peak is not enough");
  assert.strictEqual(b.lots.length, 1);
  const m = b.onReading(0.33, 99);
  assert.ok(m.length === 1 && /longs off/.test(m[0]), "two readings under peak - 0.10 unwind longs");
  assert.strictEqual(b.lots.length, 0); assert.strictEqual(b.levelsLong.length, 0); assert.ok(b.gexOff.includes(1));
  assert.ok(b.fillLog.some((f) => f.why === "gexflip"));
  const s = new G.GexDirName(G.planName({ ...base, gex: -0.2, qqqGex: -0.3 }));
  s.lots.push({ side: -1, lvl: 102, px: 102, qty: 5, i: 0 });
  s.onReading(-0.35, 101); s.onReading(-0.24, 101); assert.strictEqual(s.lots.length, 1, "one reading over trough + 0.10");
  s.onReading(-0.245, 101); assert.strictEqual(s.lots.length, 0, "shorts out off the trough");
  // absolute backstop (redundant with peak-drop for books opened on the right side, kept as asked)
  const a = new G.GexDirName({ ...G.planName(base), gex: 0.0 }); a.g0 = -0.5;
  a.lots.push({ side: 1, lvl: 98.5, px: 98.5, qty: 1, i: 0 });
  a.onReading(-0.12, 99); a.onReading(-0.11, 99); assert.strictEqual(a.lots.length, 0, "absolute -0.10 backstop");
}

// ── 8. Stale portal: no adds, readings ignored, price stop still works ──
{
  const p = G.planName(base);
  const b = new G.GexDirName(p);
  b.setStale(true);
  b.step(B(100, 100, 98.0, 98.2)); assert.strictEqual(b.lots.length, 0, "stale: no new adds");
  assert.deepStrictEqual(b.onReading(-1, 98), [], "stale: readings ignored");
  b.setStale(false);
  b.lots.push({ side: 1, lvl: 98.5, px: 98.5, qty: 3, i: b.i }); b.setStale(true);
  b.step(B(98.2, 98.2, 96.0, 96.3)); // close < 96.5 stop
  assert.strictEqual(b.lots.length, 0, "price stop flattens while stale"); assert.ok(b.events.stop_long);
}

// ── 9. Wall stop is close-confirmed ──
{
  const b = new G.GexDirName(G.planName(base));
  b.lots.push({ side: 1, lvl: 98.5, px: 98.5, qty: 3, i: 0 });
  b.step(B(97, 97.2, 96.2, 96.7)); assert.ok(b.lots.length >= 1, "wick through the stop, close above: hold");
  b.step(B(96.7, 96.8, 96.3, 96.4)); assert.strictEqual(b.lots.length, 0, "close beyond the stop: flat"); assert.strictEqual(b.levelsLong.length, 0);
}

// ── 10. 90-minute aging unwind ──
{
  const b = new G.GexDirName(G.planName({ ...base, pw: 97.5 }));
  b.levelsLong = [];
  b.lots.push({ side: 1, lvl: 99, px: 99, qty: 2, i: 0 });
  for (let k = 0; k < 18; k++) b.step(B(98.3, 98.35, 98.25, 98.3)); // bars 0..17: 85 min old
  assert.strictEqual(b.lots.length, 1, "under water but younger than 90 minutes");
  b.step(B(98.3, 98.35, 98.25, 98.3));
  assert.strictEqual(b.lots.length, 0, "aging unwind at 90 minutes, > 3 spacings under");
}

// ── 11. Taper from 15:15 and flat by 15:55 ──
{
  const b = new G.GexDirName(G.planName(base));
  b.lots.push({ side: 1, lvl: 98.5, px: 99, qty: 2, i: 0, core: true }, { side: 1, lvl: 98.32, px: 99, qty: 2, i: 1, core: false });
  b.levelsLong = [];
  b.step(B(99, 99.1, 98.9, 99, 15 * 60 + 15)); assert.strictEqual(b.lots.length, 2);
  b.step(B(99, 99.1, 98.9, 99, 15 * 60 + 35)); assert.strictEqual(b.lots.length, 1, "taper halves inventory by 15:35");
  b.step(B(99, 99.1, 98.9, 99, 15 * 60 + 55)); assert.strictEqual(b.lots.length, 0, "flat at 15:55");
}

// ── 12. ML range forecast is shadow only ──
{
  const model = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "models", "gexdir-range-model.json"), "utf8"));
  const r = G.rangeForecast(model, { gex: 0.3, atrp: 0.02, prng: 1.1 });
  assert.ok(r > 0.2 && r < 3, "range in ATR units");
  assert.ok(/shadow/.test(model.use));
}

// ── 13. Desk: firm limits, 10:00 start, strategy file, Mode chip contract, DeskRun wiring ──
(async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gexdir-"));
  const day = "2026-12-04", t0 = Date.parse("2026-12-04T14:30:00Z"); // 09:30 ET
  let now = Date.parse("2026-12-04T14:50:00Z");                      // 09:50 ET
  const mins = (ts) => Math.round((ts - t0) / 60e3) + 570;
  const zones = (q, live = {}) => [
    { symbol: "QQQ", base: { gex_score: q, pw: 490, cw: 510 }, cur: { gex_score: q } },
    { symbol: "AAA", base: { gex_score: 0.4, pw: 98, cw: 102.5 }, cur: { gex_score: live.AAA ?? 0.4 } },
    { symbol: "BBB", base: { gex_score: -0.5, pw: 48, cw: 51.5 }, cur: { gex_score: -0.5 } },
  ];
  const portal = {
    feeds: { zones: { fetchedAt: now } }, rows: zones(0.3), freshFlag: true,
    fresh() { return this.freshFlag; }, zoneRows() { return this.rows; },
  };
  const daily = (p) => Array.from({ length: 30 }, (_, i) => [Date.parse("2026-10-20T20:00:00Z") + i * 86400e3, p, p + 1, p - 1, p, 1e6]);
  const path5 = { AAA: [], QQQ: [], BBB: [] };
  for (let k = 0; k < 78; k++) {
    const ts = t0 + k * 300e3, m = mins(ts);
    let a = 100;
    if (m >= 615 && m < 660) a = 98.4;      // dip to the put-wall zone
    if (m >= 660) a = 98.8;
    path5.AAA.push([ts, a, a + 0.05, a - 0.05, a, 1e5]);
    path5.QQQ.push([ts, 500, 500.5, 499.5, 500, 1e5]);
    path5.BBB.push([ts, 50, 50.05, 49.95, 50, 1e5]);
  }
  const fetchBars = async (sym, q) => (q.interval === "1d" ? daily(sym === "AAA" ? 100 : sym === "BBB" ? 50 : 500) : path5[sym].filter((b) => b[0] <= now));
  const market = (ts) => {
    const m = mins(ts);
    return { date: day, minutes: m, phase: m < 575 ? "warmup" : m < 915 ? "open" : m < 955 ? "closing" : m < 960 ? "flatten" : "afterclose" };
  };
  const desk = new GexDirDesk({ portal, fetchBars, clock: () => now, market, dataDir: dir, universe: ["QQQ", "AAA", "BBB"] });
  await desk.start();
  await desk.step();
  let s = readStrategy(path.join(dir, "strategy-latest.json"));
  assert.ok(s.available, s.reason);
  assert.strictEqual(Object.keys(desk.names).length, 0, "no books before 10:00 ET");
  assert.ok(s.symbols.find((x) => x.symbol === "AAA").modeReason.includes("preview"), "pre-open preview");
  now = t0 + 31 * 60e3; // 10:01
  await desk.step();
  s = readStrategy(path.join(dir, "strategy-latest.json"));
  const by = Object.fromEntries(s.symbols.map((x) => [x.symbol, x]));
  assert.strictEqual(by.AAA.mode, "long-grid", "AAA +GEX, QQQ +: long grid");
  assert.strictEqual(by.BBB.mode, "stand-aside", "BBB -GEX blocked by QQQ > 0"); assert.ok(/blocks shorts/.test(by.BBB.modeReason));
  assert.ok(by.AAA.grid.spacing > 0 && by.AAA.unwind.length === 3 && by.AAA.range.low === 98);
  assert.ok(by.AAA.mlShadow && /shadow/.test(by.AAA.mlShadow.note), "ML range forecast logged as shadow");
  assert.strictEqual(desk.names.AAA.q, desk.plans.AAA.qty, "ML shadow does not change size");
  // step through the dip: long fills, then readings
  now = t0 + 95 * 60e3; await desk.step();
  const st = desk.state();
  const g = st.grids.find((x) => x.symbol === "AAA");
  assert.ok(g.fills.length > 0 && g.fills[0].side === "buy", "long grid bought the dip");
  assert.ok(st.firm.gross <= 45000 && Math.abs(st.firm.net) <= 15000);
  // live GEX readings: peak 0.4 -> two polls at 0.25 -> longs off
  desk.minReadingGapMs = 0;
  portal.rows = zones(0.3, { AAA: 0.25 }); portal.feeds.zones.fetchedAt = now + 1; desk.readings();
  assert.ok(desk.names.AAA.lots.length > 0, "one reading: hold");
  portal.feeds.zones.fetchedAt = now + 2; desk.readings();
  assert.strictEqual(desk.names.AAA.lots.length, 0, "second reading: GEX-flip unwind");
  desk.writeStrategy();
  s = readStrategy(path.join(dir, "strategy-latest.json"));
  assert.strictEqual(s.symbols.find((x) => x.symbol === "AAA").mode, "stand-aside", "Mode chip shows stand-aside after the flip exit");
  // stale -> readings ignored
  portal.freshFlag = false; portal.feeds.zones.fetchedAt = now + 3; desk.readings();
  assert.ok(desk.names.AAA.stale);
  // firm limits: gross / net checks reject adds
  const d2 = new GexDirDesk({ portal, fetchBars, clock: () => now, market, dataDir: dir });
  d2.day = day; d2.names.X = new G.GexDirName(G.planName({ ...base, symbol: "X" }));
  d2.firm = { ...d2.firm, maxNetUsd: 50 };
  d2.stepBars({ X: [[t0 + 30 * 60e3, 100, 100, 98.0, 98.1]] }, t0 + 40 * 60e3);
  assert.strictEqual(d2.names.X.lots.length, 0, "net limit blocks the add");
  // day loss $750 flattens everything
  const d3 = new GexDirDesk({ portal, fetchBars, clock: () => now, market, dataDir: fs.mkdtempSync(path.join(os.tmpdir(), "gexdir3-")) });
  d3.day = day; d3.names.X = new G.GexDirName(G.planName({ ...base, symbol: "X" })); d3.names.X.levelsLong = [];
  d3.names.X.lots.push({ side: 1, lvl: 99, px: 99, qty: 1000, i: 0 });
  d3.stepBars({ X: [[t0 + 30 * 60e3, 98.5, 98.5, 98.1, 98.2]] }, t0 + 40 * 60e3);
  assert.ok(d3.dayStopped && d3.names.X.lots.length === 0, "day loss stop");
  // ATR helper and zone parsing
  near(atr14(daily(100), "2026-12-04"), 2, 1e-9, "ATR14");
  assert.deepStrictEqual(zoneInputs({ symbol: "q", base: { gex_score: 1, pw: 2, cw: 3 }, cur: { gex_score: 0.5 } }).live, 0.5);
  // DeskRun: STRATEGY=gex_dir_v1 swaps the portal book for the GEX desk
  const run = new DeskRun({ portal: { ...portal, fresh: () => true, zoneRows: () => portal.rows, extras: () => ({}) }, enabled: true, strategy: "gex_dir_v1",
    clock: () => now, market, fetchBars, dataDir: fs.mkdtempSync(path.join(os.tmpdir(), "gexdir4-")) });
  await run.tick();
  assert.ok(run.portalBook instanceof GexDirDesk, "gex desk is the portal book");
  assert.strictEqual(run.baseBook, null);
  assert.strictEqual(run.state().strategy, "gex_dir_v1");
  assert.ok(Array.isArray(run.snapshot().portal.grids));
  assert.strictEqual(new DeskRun({ portal, strategy: "legacy" }).gexOn(), false);
  console.log("ALL GEX-DIR TESTS PASSED");
})().catch((e) => { console.error(e); process.exit(1); });
