const assert = require("assert");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { buildFixture } = require("../portal/fixture");
const { PortalStore } = require("../portal");
const { paperStates, liveStates, scan, gridPlan, assemble, liveStep, assessRisk, drawdownBreaker, goLiveGate, inventorySide, affectedSymbols, buildRungs } = require("../portal-desk");
const { PaperExchange, PaperLedger } = require("../paper-broker");
const { applyLots, buildQuotes, DEFAULTS } = require("../inventory-engine");
const { simulate, scoreOf, runSymbol } = require("../backtest-grids");
const { marketPhase } = require("../market-clock");

const fx = buildFixture(Date.parse("2026-12-04T15:00:00Z"));
const store = new PortalStore({ now: () => Date.parse("2026-12-04T15:00:00Z") });
const ing = store.ingest(fx, Date.parse("2026-12-04T15:00:00Z"), "ingest");
assert.strictEqual(ing.ok, true, ing.errors?.join(";"));
assert.ok(store.zoneRows().length >= 100, "fixture universe");
assert.strictEqual(store.fresh(), true);
store.feeds.zones.fetchedAt -= 30 * 60e3;
assert.strictEqual(store.fresh(), false, "stale zones block fresh");

const zones = fx.feeds.zones.data.zones;
const ex = {
  cb: fx.feeds.cb_scan.data, lid: fx.feeds.lid.data, maps: fx.feeds.flow_map.data,
  walls: fx.feeds.wallflow.data, hi20: fx.feeds.hi20.data, gai: fx.feeds.gai.data,
  expiry: fx.feeds.expiry_today.data, tide: fx.feeds.market_tide.data, shock: fx.feeds.shock.data,
  credit: fx.feeds.credit_context.data, macro: fx.feeds.macro_events.data, tape: fx.feeds.signal_tape.data,
};
const rows = scan(zones, ex, { states: paperStates(), maxNames: 4, now: Date.parse("2026-12-04T15:00:00Z") });
const by = Object.fromEntries(rows.map((r) => [r.symbol, r]));
assert.ok(by.SPY.eligible, "SPY passes portal rules: " + (by.SPY.reasons || []).join(";"));
assert.ok(!by.TSLA.eligible && /GEX|CONTINUATION/.test(by.TSLA.reasons.join(" ")), by.TSLA.reasons.join());
assert.ok(!by.NVDA.eligible, "continuation fails");
assert.ok(!by.AMD.eligible, "hi20 fails");
assert.ok(!by.META.eligible, "ignition fails");
assert.ok(!by.JPM.eligible, "no room inside walls");
assert.ok(by.SPY.plan.spacing >= 0.8 - 1e-6, "portal spacing is primary");
assert.ok(by.SPY.baseline && by.SPY.baseline.drivers === "price");
assert.ok(by.SPY.plan.rungs.length > 0, "shelves become rungs");
const aapl = gridPlan(assemble(zones.find((z) => z.symbol === "AAPL"), ex), { states: paperStates(), atr: 0.05 });
const aapl2 = gridPlan(assemble(zones.find((z) => z.symbol === "AAPL"), ex), { states: paperStates(), atr: 0.05, collarSpacing: 99 });
assert.strictEqual(aapl.spacing, aapl2.spacing, "collar spacing has zero weight");
const ko = assemble(zones.find((z) => z.symbol === "KO"), ex);
const rungs = buildRungs(ko, ko.spot, ko.spacingHint, ko.pw, ko.cw);
assert.ok(rungs.every((r) => Math.abs(r.px - ko.spot) > ko.spacingHint * 0.4), "no rung inside the KO pocket");

// live state machine
let mem = liveStep(null, { gexNeg: true }, paperStates());
assert.strictEqual(mem.state, "reduce-only");
mem = liveStep(mem, { wallBreak: true }, paperStates());
assert.strictEqual(mem.state, "flat");
assert.strictEqual(mem.hard, true);
let back = liveStep(mem, {}, paperStates());
assert.strictEqual(back.state, "flat", "hard flat does not resume");
let pause = liveStep({ state: "running", good: 0 }, { shock: true }, paperStates());
assert.strictEqual(pause.state, "paused");
let one = liveStep(pause, {}, paperStates());
assert.strictEqual(one.state, "paused");
let two = liveStep(one, {}, paperStates());
let three = liveStep(two, {}, paperStates());
assert.strictEqual(three.state, "running", "three clear reads resume");
const stale = liveStep({ state: "running" }, { stale: true }, paperStates());
assert.strictEqual(stale.state, "paused");
const shadow = liveStep({ state: "running" }, { gexNeg: true, shock: true }, liveStates());
assert.strictEqual(shadow.state, "running", "live-mode portal rules stay shadow except stale");

// risk + drawdown
const risk = assessRisk([{ symbol: "AAPL", usd: 20000, sector: "Tech" }, { symbol: "MSFT", usd: 10000, sector: "Tech" }], { corr: { "AAPL|MSFT": 0.9 } });
assert.ok(risk.breaches.some((b) => b.id === "risk.name"));
assert.ok(risk.breaches.some((b) => b.id === "risk.sector"));
assert.ok(risk.breaches.some((b) => b.id === "risk.corr"));
let dd = drawdownBreaker({ peak: 0 }, -2000, { halveUsd: 900, haltUsd: 1800, recoverUsd: 400, hysteresis: 3 });
assert.strictEqual(dd.haltNew, true);
assert.strictEqual(dd.sizeMult, 0);
const goodEv = { markoutBp: 0.4, pnlPerFill: 0.12, maxDD: -80, holdoutPnl: 40, holdoutMarkout: 0.2, nFills: 40 };
assert.strictEqual(goLiveGate(goodEv).pass, true);
assert.deepStrictEqual(goLiveGate(goodEv), goLiveGate({ ...goodEv, fleetPnl: -1e9 }), "fleet P&L is not a gate input");
assert.strictEqual(goLiveGate({ ...goodEv, maxDD: -5000 }).pass, false);

// inventory lots and portal rungs
let lots = applyLots([], "buy", 10, 100, 0);
lots = applyLots(lots, "sell", 4, 101, 1000);
assert.strictEqual(lots.length, 1);
assert.strictEqual(lots[0].qty, 6);
const side = inventorySide(by.JPM, paperStates());
assert.ok(side.noLong || side.noShort);
const q = buildQuotes({
  price: 100, q: 0, anchor: 100, p: { spacing: 0.5, target: 0.5, qty: 10, qMax: 50, tstat: 0, capSteps: 5 },
  o: { ...DEFAULTS, rungPrices: [{ px: 99, size: 1.2 }, { px: 101, size: 0.5 }] }, tickSize: 0.01, stepSize: 1,
});
assert.ok(q.quotes.some((o) => o.side === "buy" && o.price <= 99));
assert.ok(q.quotes.some((o) => o.side === "sell" && o.qty < q.quotes.find((x) => x.side === "buy").qty), "trapdoor/shelf size tilt");

// paper fills: trade-through, not a touch; partial on a shallow print; reload
(async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gd-paper-"));
  const ledger = new PaperLedger({ databaseUrl: "", file: path.join(dir, "state.json") });
  const ex = new PaperExchange({ bars: { AAPL: [[1_000, 100, 100.2, 99.9, 100, 1000]] }, ledger, ledgerId: "t" });
  await ex.createOrder("AAPL", "limit", "buy", 10, 99.7);
  ex.ingestBar("AAPL", [2_000, 100, 100, 99.7, 99.8, 1000]); // touch, not through
  assert.strictEqual(ex.pos.AAPL?.qty || 0, 0, "touch does not fill");
  ex.ingestBar("AAPL", [3_000, 99.8, 99.85, 99.6, 99.7, 5000]); // through by 0.10, deep (>= 3 ticks)
  assert.strictEqual(ex.pos.AAPL.qty, 10, "trade-through fills");
  assert.ok(ex.fees > 0, "fee charged");
  const shallow = new PaperExchange({ bars: { AAPL: [[1, 100, 100, 99.9, 100, 1]] } });
  await shallow.createOrder("AAPL", "limit", "buy", 10, 99.5);
  shallow.ingestBar("AAPL", [2, 100, 100, 99.48, 99.6, 1]); // through by 0.02, one tick, queue haircut
  assert.ok(shallow.pos.AAPL.qty > 0 && shallow.pos.AAPL.qty < 10, "queue haircut partial " + shallow.pos.AAPL.qty);
  await ex.persist();
  const ex2 = new PaperExchange({ ledger, ledgerId: "t" });
  await ex2.restore();
  assert.strictEqual(ex2.pos.AAPL.qty, 10, "position reloads");
  assert.strictEqual([...ex2.orders.values()].length, 0, "resting orders are not restored");

  // backtest rejects a drawdown breach and reports collar distance
  const sessions = [];
  let px = 100;
  for (let d = 0; d < 8; d++) {
    const sess = [];
    for (let i = 0; i < 40; i++) {
      px += Math.sin(i / 3) * 0.15 - (d === 7 ? 0.8 : 0);
      sess.push([d * 86400e3 + i * 60e3, px, px + 0.2, px - 0.2, px, 1000]);
    }
    sessions.push(sess);
  }
  const bad = simulate(sessions, { spacing: 0.05, targetMult: 1, qty: 50, capSteps: 8 });
  const lim = { dd: 5, cvar: 5, nameUsd: 15000, wCap: 0.15, wInv: 0.05, wInvDd: 0.25 };
  if (bad.maxDD < -5) assert.strictEqual(scoreOf(bad, lim), -Infinity);
  const row = runSymbol("AAA", sessions.flat(), { collar: 2 });
  assert.ok(row.distance != null, "distance vs collar prior");
  assert.ok(row.best && row.shrunk);
  assert.strictEqual(affectedSymbols("shock", { state: "DROP" })[0], "*");
  assert.deepStrictEqual(affectedSymbols("signal_tape", [{ ticker: "nvda", to: "CONTINUATION" }]), ["NVDA"]);
  // clock helper returns a phase
  assert.ok(marketPhase(Date.parse("2026-12-05T15:00:00Z")).phase); // Saturday
  assert.strictEqual(marketPhase(Date.parse("2026-12-05T15:00:00Z")).phase, "closed");
  console.log("ALL DESK TESTS PASSED");
})().catch((e) => { console.error(e); process.exit(1); });
