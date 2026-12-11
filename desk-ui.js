// ============================================================
//  DESK UI (v2) — read-only endpoints behind the dashboard password
//  /api/desk/regime        market banner from portal feeds (no new numbers, only reads)
//  /api/desk/symbol/:sym   portal context for one ticker (walls, gex history, expected move)
//  /api/strategy           slot for the GEX-directional / ML strategy outputs (data contract)
//  /api/desk/sample        /api/desk-shaped SAMPLE payload from the demo replay (UI preview only)
//  Nothing here places, cancels or changes orders.
// ============================================================
const fs = require("fs");
const path = require("path");

const num = (v) => (v == null || v === "" || !Number.isFinite(+v) ? null : +v);
const up = (v) => String(v ?? "").toUpperCase();
const symOf = (r) => r?.symbol || r?.ticker || r?.base?.symbol || r?.cur?.symbol || null;

function zoneRows(portal) {
  try { return portal.zoneRows(); } catch (_) { return []; }
}

function zoneSummary(r) {
  if (!r) return null;
  const cur = r.cur || {}, base = r.base || {};
  return {
    symbol: symOf(r),
    spot: num(cur.spot ?? base.spot ?? r.spot),
    gexScore: num(cur.gex_score ?? r.gex_score ?? base.gex_score),
    gexScorePrevClose: num(base.gex_score),
    regime: cur.regime || base.regime || (typeof r.regime === "string" ? r.regime : null),
    gammaState: r.regime && typeof r.regime === "object" ? r.regime.state || null : null,
    gammaHint: r.regime && typeof r.regime === "object" ? r.regime.hint || null : null,
    putWall: num(cur.pw ?? r.pw ?? base.pw),
    callWall: num(cur.cw ?? r.cw ?? base.cw),
    flip: num(cur.flip ?? r.flip ?? base.flip),
    asOf: cur.et || base.et || null,
    gexHist: Array.isArray(r.gex_hist) ? r.gex_hist.map(num) : [],
    ivRank: num(r.velocity?.iv_rank),
    flowState: r.velocity?.state || r.flow_vel?.tag || null,
  };
}

/** Market banner. Every figure is read from a portal feed; `caution` is a labelled roll-up of those reads. */
function regime(portal, now = Date.now(), opts = {}) {
  const ex = portal.extras ? portal.extras() : {};
  const zonesFeed = portal.feeds?.zones?.data || portal.feeds?.zones_swing?.data || {};
  const gb = zonesFeed && typeof zonesFeed === "object" && !Array.isArray(zonesFeed) ? zonesFeed.gex_breadth || null : null;
  const rows = zoneRows(portal);
  const find = (s) => zoneSummary(rows.find((r) => up(symOf(r)) === s));
  const tide = ex.tide || null;
  const shock = ex.shock || null;
  const credit = ex.credit || null;
  const macroEvents = Array.isArray(ex.macro?.events) ? ex.macro.events : [];
  const nextMacro = macroEvents.filter((e) => num(e.mins_until) != null && e.mins_until > -60).sort((a, b) => a.mins_until - b.mins_until).slice(0, 3)
    .map((e) => ({ key: e.key, title: e.title, when: e.et || e.time_et, importance: e.importance, minsUntil: num(e.mins_until), today: !!e.is_today }));
  const spy = find("SPY"), qqq = find("QQQ");
  const shockSyms = Array.isArray(shock?.symbols) ? shock.symbols.map((s) => ({
    symbol: s.symbol || s.sym || null, state: s.state || s.tag || null,
    z5: num(s.z5 ?? s.z_5m ?? s.z?.["5m"] ?? s.z?.m5), z10: num(s.z10 ?? s.z_10m ?? s.z?.["10m"] ?? s.z?.m10), z15: num(s.z15 ?? s.z_15m ?? s.z?.["15m"] ?? s.z?.m15),
  })) : [];
  const ign = zonesFeed?.ign_ctx || null;

  // caution roll-up: count adverse reads, list them so the UI can show why
  const reasons = [];
  if (spy?.gexScore != null && spy.gexScore < 0) reasons.push(`SPY GEX ${spy.gexScore.toFixed(2)} (short gamma)`);
  if (gb?.buy_gated) reasons.push(`GEX breadth ${gb.gear_label || gb.regime || ""}: buys gated`.trim());
  if (up(tide?.tide) === "OUT") reasons.push(`Market tide OUT (${num(tide.breadth) ?? "—"}% breadth)`);
  if (shock && !["QUIET", "CLOSED", "", "NORMAL"].includes(up(shock.state || shock.tag))) reasons.push(`Shock ${up(shock.state || shock.tag)}`);
  if (credit?.gate && /DETERIOR|RISK.?OFF|STRESS|WIDEN/.test(up(credit.gate))) reasons.push(`Credit ${credit.gate}`);
  if (nextMacro.some((e) => e.today && up(e.importance) === "HIGH")) reasons.push("High-impact macro event today");
  if (ign?.band && up(ign.band) === "AVOID") reasons.push("Ignition context AVOID");
  const level = reasons.length >= 4 ? "RISK-OFF" : reasons.length >= 2 ? "CAUTION" : reasons.length === 1 ? "WATCH" : "NORMAL";

  const st = portal.status ? portal.status(now, opts) : {};
  return {
    asOf: zonesFeed?.as_of || null,
    portal: { origin: st.origin || null, receivedAt: st.receivedAt || null, fresh: !!st.fresh, nZones: st.nZones || 0, staleTrade: st.staleTrade || [] },
    caution: { level, reasons, derived: true, note: "Roll-up of the portal reads listed in reasons; not a model output." },
    gexBreadth: gb ? {
      breadth: num(gb.breadth), regime: gb.regime || null, gearLabel: gb.gear_label || null, gear: num(gb.gear), advice: gb.gear_advice || null,
      buyGated: !!gb.buy_gated, trail: Array.isArray(gb.trail) ? gb.trail.map((t) => ({ d: t.d, b: num(t.b) })) : [], date: gb.date || null,
    } : null,
    spy, qqq,
    tide: tide ? {
      tide: tide.tide || tide.state || null, breadth: num(tide.breadth), avg5: num(tide.avg5), n: num(tide.n), nPos: num(tide.n_pos),
      live: !!tide.live, asOf: tide.as_of || null, prev5: Array.isArray(tide.prev5) ? tide.prev5.map((p) => ({ d: p.d, b: num(p.b) })) : [],
      spyPrior: tide.spy_prior || null,
    } : null,
    shock: shock ? { state: shock.state || shock.tag || null, line: shock.line || null, live: !!shock.live, symbols: shockSyms } : null,
    credit: credit ? { gate: credit.gate || null, ratioDir: credit.ratio_dir || null, drawdownPct: num(credit.drawdown_pct), breadthLabel: credit.breadth?.label || null } : null,
    macro: nextMacro,
    swingLow: ex.swingLow?.line || null,
    ignition: ign ? { band: ign.band || null, note: ign.note || null } : null,
  };
}

/** Portal context for one symbol: zone row, wall-flow book, expected move, daily ATR. */
function symbolContext(portal, sym) {
  const S = up(sym).replace(/[^A-Z.]/g, "").slice(0, 10);
  const ex = portal.extras ? portal.extras() : {};
  const row = zoneRows(portal).find((r) => up(symOf(r)) === S);
  const wf = ex.walls?.[S] || null;
  const live = wf?.book_live || null;
  const collar = ex.collar?.[S] || null;
  const lid = ex.lid?.[S] || null;
  const expiry = ex.expiry?.rows?.[S] || null;
  return {
    symbol: S,
    zone: zoneSummary(row),
    wallflow: live ? { asOf: wf.asof || live.et || null, putWall: num(live.pw), callWall: num(live.cw), spot: num(live.spot),
      shelfAbove: num(live.shelf_above), shelfBelow: num(live.shelf_below), scoreAtm: num(live.score_atm), scoreW: num(live.score_w) } : null,
    expectedMove: collar ? { expiry: collar.expiry || null, dte: num(collar.dte), atmIv: num(collar.atm_iv), move: num(collar.expected_move),
      movePct: num(collar.expected_move_pct), lower: num(collar.range_lower), upper: num(collar.range_upper) } : null,
    daily: lid?.daily ? { atr: num(lid.daily.atr), atrPct: num(lid.daily.atr_pct), pdh: num(lid.daily.pdh), pdl: num(lid.daily.pdl), prevClose: num(lid.daily.prev_close) } : null,
    shelves: lid ? { above: num(lid.first_shelf_above), below: num(lid.first_shelf_below) } : null,
    expiry: expiry ? { today: num(expiry.today), oi: num(expiry.oi), share: num(expiry.share), next: expiry.next || null } : null,
  };
}

// ── Strategy slot ───────────────────────────────────────────
// The GEX-directional / ML strategy writes data/strategy-latest.json. Until it does, the UI shows
// empty slots. Shape (all fields optional except generatedAt + symbols[].symbol):
const STRATEGY_CONTRACT = {
  file: "data/strategy-latest.json",
  shape: {
    generatedAt: "ISO time",
    model: { name: "string", version: "string", trainedThrough: "YYYY-MM-DD", oosNote: "string" },
    symbols: [{
      symbol: "MU",
      mode: "long-grid | short-grid | neutral | stand-aside",
      modeReason: "string",
      regime: { label: "trend-up | trend-down | chop", confidence: "0..1" },
      range: { low: "price", high: "price", confidence: "0..1", horizonMin: "minutes" },
      wallHold: { put: "0..1", call: "0..1" },
      grid: { spacing: "$", target: "$", levelsUp: "int", levelsDown: "int", qtyPerLeg: "int", invCapShares: "int" },
      unwind: [{ level: "int (1 = nearest)", fraction: "0..1 of inventory sold/covered at that level" }],
    }],
  },
};
const MODES = new Set(["long-grid", "short-grid", "neutral", "stand-aside"]);
function readStrategy(file) {
  let raw;
  try { raw = JSON.parse(fs.readFileSync(file, "utf8")); } catch (_) { return { available: false, reason: "No strategy output yet.", contract: STRATEGY_CONTRACT }; }
  const errs = [];
  if (!raw || typeof raw !== "object") errs.push("not an object");
  if (!Array.isArray(raw?.symbols)) errs.push("symbols must be an array");
  if (errs.length) return { available: false, reason: `Strategy file rejected: ${errs.join("; ")}`, contract: STRATEGY_CONTRACT };
  const symbols = raw.symbols.filter((s) => s && s.symbol).map((s) => ({
    ...s, symbol: up(s.symbol), mode: MODES.has(s.mode) ? s.mode : null,
  }));
  return { available: true, generatedAt: raw.generatedAt || null, model: raw.model || null, sample: !!raw.sample, symbols, contract: STRATEGY_CONTRACT };
}

// ── Sample payload (demo replay) ────────────────────────────
let sampleCache = null;
async function buildSample(base) {
  if (sampleCache && Date.now() - sampleCache.at < 10 * 60e3) return { ...base, ...sampleCache.body };
  const { DemoExchange } = require("./demo-exchange");
  const { Book } = require("./book");
  const ex = new DemoExchange({ startSession: 10 });
  const symbols = ["AAPL", "MSFT", "NVDA", "TSLA", "AMZN", "JPM"];
  const book = new Book({ exchange: ex, venue: "demo", symbols, notionalPerStep: 2000, log: () => {}, selfTune: false, clock: () => ex.now(),
    engineOptions: { capSteps: 5, skew: 2, widen: 1, longOnly: false },
    firm: { maxGrossUsd: 45000, maxNetUsd: 15000, dayLossUsd: 750, killUsd: 1800 }, hedge: { enabled: false } });
  await book.start();
  for (let k = 0; k < 260; k++) { ex.advance(); await book.step(); }
  const st = book.state();
  // walls for the sample are drawn from the replay's own range so the ladder has something to show
  const rows = st.grids.map((g, i) => {
    const pts = (g.fills || []).map((f) => f.price).concat(g.price || []);
    const lo = Math.min(...pts), hi = Math.max(...pts), mid = (lo + hi) / 2, span = Math.max(hi - lo, g.params?.spacing * 6 || 1);
    return { symbol: g.symbol, score: +(60 - i * 6).toFixed(1), rank: i + 1, eligible: true, reasons: ["sample"], gex: i % 3 === 2 ? -0.4 : 1.2,
      regime: i % 3 === 2 ? "NEGATIVE" : "POSITIVE", flow: "SAMPLE", spot: g.price, pw: +(lo - span * 0.25).toFixed(2), cw: +(hi + span * 0.25).toFixed(2),
      flip: +(mid - span * 0.6).toFixed(2), sector: "Sample",
      plan: { trade: true, anchor: g.anchor, spacing: g.params?.spacing, target: g.params?.target, qty: g.params?.qty, levels: 6,
        rangeLow: +(lo - span * 0.25).toFixed(2), rangeHigh: +(hi + span * 0.25).toFixed(2), reasons: ["sample"] }, live: { state: "running" } };
  });
  const body = {
    sample: true, sampleNote: "SAMPLE: demo replay of Apr-2023 bars through the real Book/engine. Walls are synthetic. Not live, not portal.",
    desk: { ...(base.desk || {}), enabled: true, halted: false, rows, events: [], triggers: [],
      dd: { peak: Math.max(0, ...st.series.map((s) => s.pnl)), dd: 0, reason: "sample" } },
    books: { portal: st, baseline: null, compare: [] },
  };
  sampleCache = { at: Date.now(), body };
  return { ...base, ...body };
}

/** SAMPLE strategy output so the slots can be previewed. Placeholder values, not a model. */
function sampleStrategy(sample) {
  const rows = sample?.desk?.rows || [];
  return {
    available: true, sample: true, generatedAt: new Date().toISOString(),
    model: { name: "SAMPLE placeholder (not a model)", version: "0", oosNote: "Shows the data contract only." },
    symbols: rows.map((r) => ({
      symbol: r.symbol,
      mode: r.gex > 0 ? "long-grid" : "short-grid",
      modeReason: "SAMPLE: sign of the sample GEX value",
      regime: { label: "chop", confidence: 0.5 },
      range: { low: r.plan?.rangeLow ?? null, high: r.plan?.rangeHigh ?? null, confidence: 0.5, horizonMin: 390 },
      wallHold: { put: 0.5, call: 0.5 },
      grid: { spacing: r.plan?.spacing ?? null, target: r.plan?.target ?? null, levelsUp: 4, levelsDown: 4, qtyPerLeg: r.plan?.qty ?? null, invCapShares: null },
      unwind: [0.1, 0.15, 0.2, 0.25, 0.3].map((fraction, i) => ({ level: i + 1, fraction })),
    })),
    contract: STRATEGY_CONTRACT,
  };
}

function mountUi(app, ctx, { deskPayload } = {}) {
  const dataDir = ctx.dataDir || path.join(__dirname, "data");
  app.get("/api/desk/regime", (req, res) => {
    try { res.json(regime(ctx.portal, Date.now(), { allowFixture: ctx.run?.allowFixture })); }
    catch (e) { res.status(500).json({ error: e.message }); }
  });
  app.get("/api/desk/symbol/:sym", (req, res) => {
    try { res.json(symbolContext(ctx.portal, req.params.sym)); }
    catch (e) { res.status(500).json({ error: e.message }); }
  });
  app.get("/api/strategy", async (req, res) => {
    if (req.query.sample === "1") {
      try { return res.json(sampleStrategy(await buildSample(deskPayload ? deskPayload() : {}))); }
      catch (e) { return res.status(500).json({ error: e.message }); }
    }
    res.json(readStrategy(path.join(dataDir, "strategy-latest.json")));
  });
  app.get("/api/desk/sample", async (req, res) => {
    try { res.json(await buildSample(deskPayload ? deskPayload() : {})); }
    catch (e) { res.status(500).json({ error: e.message }); }
  });
}

module.exports = { mountUi, sampleStrategy, regime, symbolContext, readStrategy, buildSample, zoneSummary, STRATEGY_CONTRACT };
