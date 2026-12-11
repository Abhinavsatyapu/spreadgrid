// Desk UI v2: read-only endpoints (regime banner, symbol context, strategy slot, sample payload)
const assert = require("assert");
const fs = require("fs");
const os = require("os");
const path = require("path");
const http = require("http");
const express = require("express");
const { buildFixture } = require("../portal/fixture");
const { PortalStore } = require("../portal");
const UI = require("../desk-ui");

const T = Date.parse("2026-12-04T15:00:00Z");
const store = new PortalStore({ now: () => T });
assert.strictEqual(store.ingest(buildFixture(T), T, "ingest").ok, true);

// regime banner reads only portal feeds
const r = UI.regime(store, T);
assert.ok(r.caution && ["NORMAL", "WATCH", "CAUTION", "RISK-OFF"].includes(r.caution.level), "caution level");
assert.ok(Array.isArray(r.caution.reasons) && r.caution.derived === true, "caution is a labelled roll-up");
assert.ok(r.spy && r.spy.symbol === "SPY", "SPY summary from zones");
assert.strictEqual(r.spy.putWall, 480); assert.strictEqual(r.spy.callWall, 525);
assert.strictEqual(r.portal.fresh, true);
assert.ok(r.portal.nZones >= 100);

// live-shaped zones (object with rows, gex_breadth, regime object on a row)
const live = new PortalStore({ now: () => T });
const zl = { as_of: "09:40:00", gex_breadth: { breadth: 27.4, regime: "BEAR", gear_label: "BEAR", buy_gated: true, trail: [{ d: "2026-12-03", b: 31.2 }] },
  ign_ctx: { band: "AVOID", note: "x" },
  rows: [{ symbol: "SPY", cur: { spot: 703.3, pw: 700, cw: 710, flip: null, gex_score: -0.38, regime: "NEGATIVE", et: "09:39" }, base: { gex_score: -0.55 }, regime: { state: "SHORT_GAMMA", hint: "amplifying" }, gex_hist: [-0.1, -0.2] }] };
assert.strictEqual(live.ingest({ feeds: { zones: { data: zl }, market_tide: { data: { tide: "OUT", breadth: 28.9, avg5: 48.4, prev5: [{ d: "2026-12-10", b: 28.9 }] } }, shock: { data: { state: "CLOSED", line: "starts 09:35", symbols: [{ symbol: "SPY", z5: -1.31, z10: -1.19, z15: -1.17 }] } } } }, T).ok, true);
const rl = UI.regime(live, T);
assert.strictEqual(rl.spy.gexScore, -0.38); assert.strictEqual(rl.spy.gammaState, "SHORT_GAMMA"); assert.strictEqual(rl.spy.regime, "NEGATIVE");
assert.strictEqual(rl.gexBreadth.buyGated, true); assert.strictEqual(rl.tide.tide, "OUT");
assert.deepStrictEqual(rl.shock.symbols[0], { symbol: "SPY", state: null, z5: -1.31, z10: -1.19, z15: -1.17 });
assert.ok(rl.caution.reasons.length >= 3 && rl.caution.level !== "NORMAL", "adverse reads raise the caution level");
assert.strictEqual(rl.qqq, null, "missing name is null, not invented");

// symbol context
const sc = UI.symbolContext(live, "spy");
assert.strictEqual(sc.symbol, "SPY"); assert.strictEqual(sc.zone.putWall, 700); assert.strictEqual(sc.expectedMove, null);
assert.strictEqual(UI.symbolContext(live, "<script>").symbol, "SCRIPT", "symbol is sanitised");

// strategy slot: missing, invalid, valid
const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gd-ui-"));
const f = path.join(dir, "strategy-latest.json");
let s = UI.readStrategy(f);
assert.strictEqual(s.available, false); assert.ok(s.contract && s.contract.shape.symbols, "contract published");
fs.writeFileSync(f, JSON.stringify({ symbols: "nope" }));
s = UI.readStrategy(f); assert.strictEqual(s.available, false); assert.ok(/rejected/.test(s.reason));
fs.writeFileSync(f, JSON.stringify({ generatedAt: "2026-12-11T14:00:00Z", symbols: [{ symbol: "mu", mode: "long-grid" }, { symbol: "x", mode: "yolo" }, { mode: "neutral" }] }));
s = UI.readStrategy(f); assert.strictEqual(s.available, true); assert.strictEqual(s.symbols.length, 2);
assert.strictEqual(s.symbols[0].symbol, "MU"); assert.strictEqual(s.symbols[1].mode, null, "unknown mode dropped");

(async () => {
  // sample payload is clearly flagged and has a running book in /api/desk shape
  const sample = await UI.buildSample({ mode: "SIM PAPER" });
  assert.strictEqual(sample.sample, true); assert.ok(/SAMPLE/.test(sample.sampleNote));
  assert.ok(sample.books.portal.grids.length >= 4, "sample grids");
  assert.ok(sample.books.portal.grids.every((g) => g.limits && "nameBudgetUsd" in g.limits), "grid limits exposed");
  assert.strictEqual(sample.books.portal.firm.maxGrossUsd, 45000);
  const ss = UI.sampleStrategy(sample);
  assert.strictEqual(ss.sample, true); assert.ok(/SAMPLE/.test(ss.model.name));

  // HTTP: endpoints are GET-only and answer JSON
  const app = express();
  const ctx = { portal: live, run: null, dataDir: dir };
  UI.mountUi(app, ctx, { deskPayload: () => ({ mode: "SIM PAPER" }) });
  const srv = app.listen(0); const port = srv.address().port;
  const get = (p, method = "GET") => new Promise((ok, no) => { const q = http.request({ port, path: p, method }, (res) => { let b = ""; res.on("data", (c) => (b += c)); res.on("end", () => ok({ code: res.statusCode, body: b })); }); q.on("error", no); q.end(); });
  let x = await get("/api/desk/regime"); assert.strictEqual(x.code, 200); assert.strictEqual(JSON.parse(x.body).spy.symbol, "SPY");
  x = await get("/api/desk/symbol/SPY"); assert.strictEqual(x.code, 200); assert.strictEqual(JSON.parse(x.body).zone.callWall, 710);
  x = await get("/api/strategy"); assert.strictEqual(JSON.parse(x.body).available, true);
  x = await get("/api/strategy?sample=1"); assert.strictEqual(JSON.parse(x.body).sample, true);
  x = await get("/api/desk/sample"); assert.strictEqual(JSON.parse(x.body).sample, true);
  x = await get("/api/desk/regime", "POST"); assert.strictEqual(x.code, 404, "no write route");
  srv.close();
  console.log("ALL DESK UI TESTS PASSED");
})().catch((e) => { console.error(e); process.exit(1); });
