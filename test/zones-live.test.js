const assert = require("assert");
const { PortalStore, extractZoneRows } = require("../portal");
const { DeskRun } = require("../desk-run");
const { canStartNewBooks } = require("../market-clock");
const ext = require("../portal-reader-extension/registry");

// Shape of the archived gex /api/zones?date=YYYY-MM-DD body: an object with
// the board under `rows` (about 127 names a day), plus gex_breadth, ign_ctx, ogap.
// The extension posts that object as feeds.zones.data. It is not a bare array
// and the array is not named `zones`, which is why nZones stayed 0.
const liveZones = {
  date: "2026-12-04",
  gex_breadth: 0.62,
  ign_ctx: { hot: ["NVDA"] },
  ogap: { SPY: 0.12 },
  rows: [
    {
      symbol: "SPY", phase: "PIN",
      base: { cw: 525, et: 0.2, flip: 450, gex_score: 2.4, pw: 480, regime: "POSITIVE", spot: 500, symbol: "SPY", total_gex: 2.4e6 },
      cur: { cw: 525, et: 0.2, flip: 450, gex_score: 2.4, pw: 480, regime: "POSITIVE", spot: 500, symbol: "SPY", total_gex: 2.4e6 },
      atm_live: { dex: 0.2, dod: 0.1, et: 0.2, gex: 2.4, open_gex: 2.1 },
      flow_vel: { tag: "FADE", z: 0.2 },
      velocity: { atm_flow: 0.1, d_gex_1d: 0.05, gex: 2.4, iv_d5: -0.01, iv_rank: 28, iv: 0.16, short_share: 0.2, state: "FADE", zerodte_share: 0.22 },
      gex_hist: [[480, 0.4], [505, 2.4], [525, 0.6]],
      intraday_gex: [[505, 2.4]], regime: "POSITIVE", spacing: 0.8,
    },
    {
      symbol: "TSLA", phase: "ACTIVE",
      base: { cw: 280, flip: 260, gex_score: -1.2, pw: 220, regime: "NEGATIVE", spot: 250, symbol: "TSLA" },
      cur: { cw: 280, flip: 260, gex_score: -1.2, pw: 220, regime: "NEGATIVE", spot: 250, symbol: "TSLA" },
      flow_vel: { tag: "CONTINUATION", z: 1.4 },
      velocity: { state: "TREND", iv_rank: 78, zerodte_share: 0.55 },
      regime: "NEGATIVE", spacing: 1.5,
    },
  ],
};

assert.strictEqual(extractZoneRows(liveZones).length, 2);
assert.strictEqual(extractZoneRows({ zones: liveZones.rows }).length, 2);

const now = Date.now(); // wall clock; the session phase is injected separately
const store = new PortalStore({ now: () => now });
const ing = store.ingest({ feeds: { zones: { fetchedAt: new Date(now).toISOString(), data: liveZones } } }, now, "ingest");
assert.strictEqual(ing.ok, true, (ing.errors || []).join(";"));
assert.strictEqual(store.zoneRows().length, 2, "nZones from the rows wrapper");
assert.strictEqual(store.fresh(now), true);
assert.strictEqual(store.extras().tide, null);

assert.strictEqual(canStartNewBooks("open"), true);
assert.strictEqual(canStartNewBooks("warmup"), true);
assert.strictEqual(canStartNewBooks("closing"), false, "no new books in the close window");
assert.strictEqual(canStartNewBooks("flatten"), false);

(async () => {
  const started = [];
  const run = new DeskRun({
    portal: store, allowFixture: false, enabled: true, strategy: "legacy",
    clock: () => now,
    market: () => ({ phase: "open", date: "2026-12-04", minsToClose: 172 }),
  });
  run._books = async (symbols) => {
    started.push(symbols);
    run.portalBook = { running: true, state: () => ({ grids: [] }), firmPnl: () => 0 };
    run.baseBook = { running: true, state: () => ({ grids: [] }) };
  };
  // Redeploy mid-session: no pre-open scan has happened. Fresh zones are already in.
  await run.tick();
  assert.deepStrictEqual(started, [["SPY"]], "SPY starts immediately; TSLA is negative GEX");

  const late = new PortalStore({ now: () => Date.now() });
  const run2 = new DeskRun({
    portal: late, allowFixture: false, enabled: true, strategy: "legacy",
    clock: () => now,
    market: () => ({ phase: "open", date: "2026-12-04", minsToClose: 172 }),
  });
  const started2 = [];
  run2._books = async (symbols) => { started2.push(symbols); run2.portalBook = { running: true }; };
  await run2.tick();
  assert.strictEqual(started2.length, 0, "nothing to trade before zones arrive");
  late.ingest({ feeds: { zones: { fetchedAt: new Date().toISOString(), data: liveZones } } }, Date.now(), "ingest");
  run2.kick("zones", liveZones);
  await new Promise((r) => setImmediate(r));
  assert.deepStrictEqual(started2, [["SPY"]], "a mid-session zones push starts the books");

  const closing = new DeskRun({
    portal: store, allowFixture: false, enabled: true, strategy: "legacy",
    clock: () => now,
    market: () => ({ phase: "closing", date: "2026-12-04", minsToClose: 20 }),
  });
  const started3 = [];
  closing._books = async (symbols) => { started3.push(symbols); };
  await closing.tick();
  assert.strictEqual(started3.length, 0, "closing window does not open new books");

  assert.strictEqual(
    ext.urlFor("zones", { date: "2026-12-04" }),
    "https://gex-source-corrected.dashboards.pertsoft.xyz/api/zones?date=2026-12-04"
  );
  console.log("ALL ZONES LIVE-SHAPE TESTS PASSED");
})().catch((e) => { console.error(e); process.exit(1); });
