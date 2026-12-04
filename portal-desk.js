// ============================================================
//  PORTAL DESK  —  portal-desk.js
//  Portal feeds are the primary input to every grid decision.
//  ATR, realized vol and fees are sanity bounds and a fallback when a
//  portal field is missing. Collar-optimal spacing is not an input here
//  (live weight 0). Fleet P&L is not read.
//
//  In SIM PAPER the portal rules default to on. The same names are also
//  planned with portal rules off (the baseline) so the console can compare.
// ============================================================

const PORTAL_DRIVERS = [
  { feature: "Which tickers", fields: "zones base/cur gex_score, regime, spot, pw, cw, flip; flow_vel.tag; velocity.state; hi20; gai ignition; macro_events.gate and events; earnings calendar" },
  { feature: "Range and anchor", fields: "pw, cw; cb_scan floor/shelf/drop; lid floor and lid; wallflow strikes; intraday_gex and gex_hist crest; map shelves" },
  { feature: "Ladder rungs", fields: "map shelves (rungs sit on them), walls and lid (rungs just inside); map pocket and trapdoor (rungs skipped)" },
  { feature: "Size per rung", fields: "shelf strength, wallflow flow, map net_above_m / net_below_m, trapdoor proximity, zerodte_share, iv_rank, atm_live.dex" },
  { feature: "Spacing", fields: "zones.spacing (primary). 3× round-trip fee and a loose ATR band are sanity bounds. ATR/IV only if spacing is missing" },
  { feature: "Target", fields: "distance to the next shelf, else 1× spacing; widened or tightened later from our own fill markouts" },
  { feature: "Quantity", fields: "per-name risk budget over the distance to the nearer wall; shrunk by zerodte_share, high iv_rank, and 1-min volume (sanity cap)" },
  { feature: "Inventory side", fields: "atm_live.dex, flow banner/tag, market_tide tag/ofi; distance to call wall/lid (no new longs) and put wall/floor (no new shorts)" },
  { feature: "Pause, reduce, flatten", fields: "gex_score, regime, flip vs spot, cb_scan break, lid breach, flow CONTINUATION, shock state, market_tide, credit_context.gate, macro_events.gate, expiry_today, gai, hi20, signal_tape to-state, fresh_status / feed age" },
  { feature: "When to re-tune", fields: "signal_tape changes, shock changes, wallflow and lid updates, map rewrite.verdict, intraday_gex shift. Fast feeds are polled at their own cadence" },
  { feature: "Baseline book", fields: "none. Same tickers, spacing from fee and ATR only, no portal pause or shelf rungs" },
  { feature: "Backtest search centre", fields: "collar-optimal /api/spread/recommend spacing is a low-trust prior inside the search only. It does not set the live spacing" },
  { feature: "Not used for decisions", fields: "collar-fleet, grid-4000 and collar-pnl P&L (noisy reference in the research report only)" },
];

const num = (v) => (v == null || v === "" || !Number.isFinite(+v) ? null : +v);
const up = (s) => String(s || "").toUpperCase();

function paperStates() {
  const on = (id) => [id, "on"];
  const ids = [
    "portal.pos_gex", "portal.inside_walls", "portal.flip_outside", "portal.no_continuation",
    "portal.no_event_48h", "portal.hi20", "portal.gai", "portal.rank",
    "portal.live_gex", "portal.live_wall", "portal.live_tide", "portal.shock",
    "portal.credit_gate", "portal.macro_gate", "portal.expiry", "portal.signal_tape",
    "portal.stale", "portal.inventory_side", "portal.shelves", "portal.spacing",
    "inv.cap", "inv.skew", "inv.halflife", "inv.wall_stop", "inv.eod",
    "risk.sleeve", "risk.name", "risk.sector", "risk.corr", "risk.dd", "risk.day_loss",
  ];
  const s = Object.fromEntries(ids.map(on));
  s["param.collar"] = "off";          // never drives live spacing
  s["param.backtest_prior"] = "shadow"; // our own research, logged until it agrees with the portal
  s["risk.hedge"] = "shadow";
  return s;
}
function liveStates() {
  const s = paperStates();
  for (const k of Object.keys(s)) if (k.startsWith("portal.") || k.startsWith("param.")) s[k] = "shadow";
  s["portal.stale"] = "on";
  s["param.collar"] = "off";
  return s;
}
const isOn = (states, id) => (states?.[id] || "off") === "on";

function listOf(data) {
  if (!data) return [];
  if (Array.isArray(data)) return data;
  if (Array.isArray(data.rows)) return data.rows;
  if (Array.isArray(data.zones)) return data.zones;
  if (Array.isArray(data.events)) return data.events;
  return [];
}
function bySym(data, sym) {
  if (!data) return null;
  if (Array.isArray(data)) return data.find((r) => up(r.symbol || r.ticker) === sym) || null;
  if (data[sym]) return data[sym];
  const u = up(sym);
  for (const [k, v] of Object.entries(data)) if (up(k) === u) return v;
  return null;
}

function pxList(v) {
  if (!v) return [];
  const arr = Array.isArray(v) ? v : [v];
  return arr.map((x) => num(x?.px ?? x?.price ?? x?.strike ?? x?.k ?? x)).filter((n) => n != null);
}

/** One name, portal fields merged from zones + cb_scan + lid + map + wallflow. */
function assemble(zone, ex = {}) {
  const b = zone?.base || {};
  const c = zone?.cur || b;
  const sym = up(zone?.symbol || b.symbol || c.symbol);
  const cb = bySym(ex.cb, sym) || {};
  const lid = bySym(ex.lid, sym) || {};
  const map = bySym(ex.maps, sym) || {};
  const close = map.close || map.latest || {};
  const wall = bySym(ex.walls, sym) || {};
  const spot = num(c.spot ?? b.spot ?? close.spot);
  const pw = num(c.pw ?? b.pw ?? close.pw);
  const cw = num(c.cw ?? b.cw ?? close.cw);
  const flip = num(c.flip ?? b.flip ?? close.flip);
  const gex = num(b.gex_score ?? c.gex_score ?? close.score);
  const vel = zone?.velocity || {};
  const flow = up(zone?.flow_vel?.tag || vel.state || map.flow?.banner || map.flow?.cur);
  const shelves = [...pxList(close.shelves), ...pxList(map.latest?.shelves)];
  const hist = listOf(zone?.intraday_gex).concat(listOf(zone?.gex_hist));
  let crest = null, crestG = -Infinity;
  for (const row of hist) {
    const px = num(row?.[0] ?? row?.strike ?? row?.k ?? row?.px);
    const g = num(row?.[1] ?? row?.gex ?? row?.v) ?? 0;
    if (px != null && g >= crestG) { crestG = g; crest = px; }
  }
  const strikes = listOf(wall.strikes || wall.core);
  return {
    symbol: sym, spot, pw, cw, flip, gex,
    regime: up(zone?.regime || b.regime || c.regime),
    flow, flowZ: num(zone?.flow_vel?.z),
    state: up(vel.state),
    dex: num(zone?.atm_live?.dex),
    atmGex: num(zone?.atm_live?.gex),
    openGex: num(zone?.atm_live?.open_gex),
    dGex: num(vel.d_gex_1d),
    ivRank: num(vel.iv_rank),
    iv: num(vel.iv ?? vel.iv_d5),
    ivD5: num(vel.iv_d5),
    zerodte: num(vel.zerodte_share),
    spacingHint: num(zone?.spacing),
    sector: zone?.sector || "Other",
    floor: num(cb.floor ?? lid.floor) ?? pw,
    shelf: num(cb.shelf ?? lid.lid) ?? cw,
    drop: num(cb.drop),
    break: up(cb.break || cb.classification),
    shelves, crest,
    pockets: pxList(close.pocket),
    trapdoors: pxList(close.trapdoor),
    netAbove: num(close.net_above_m),
    netBelow: num(close.net_below_m),
    lhf: num(close.lhf),
    rewrite: up(map.rewrite?.verdict),
    wallStrikes: strikes.map((s) => ({ px: num(s.strike ?? s.k ?? s.px), wall: up(s.wall), flow: num(s.flow) || 0 })),
    lidOi: listOf(lid.strikes).map((s) => ({ px: num(s.k ?? s.strike), oi: num(s.oi) || 0 })),
    hi20: !!(bySym(ex.hi20, sym)?.hi20 || bySym(ex.hi20, sym)?.breakout),
    gai: !!(bySym(ex.gai, sym)?.ignition || bySym(ex.gaiFocus, sym)?.ignition),
    expiry: !!(bySym(ex.expiry, sym) && (num(bySym(ex.expiry, sym).dte) === 0 || bySym(ex.expiry, sym).dte === "0")),
  };
}

function feeFloor(spot, makerFee = 0.00003) { return 3 * 2 * makerFee * spot; }

function portalSpacing(n, { atr = null, makerFee = 0.00003 } = {}) {
  const fee = feeFloor(n.spot, makerFee);
  // Values under 5% are fractions of spot (0.004 = 40 bp). Larger numbers are already a price gap.
  const hint = n.spacingHint > 0 && n.spacingHint < 0.05 ? n.spacingHint * n.spot : n.spacingHint;
  let spacing, source;
  if (hint > 0) {
    spacing = hint;
    source = "portal spacing";
    if (atr > 0) {
      const lo = 0.15 * atr, hi = 8 * atr;
      if (spacing < lo) { spacing = lo; source += ", raised to the ATR floor"; }
      else if (spacing > hi) { spacing = hi; source += ", capped by the ATR band"; }
    }
    if (spacing < fee) { spacing = fee; source += ", raised to 3× fees"; }
  } else {
    const iv = n.iv > 0 ? (n.iv > 3 ? n.iv / 100 : n.iv) : (n.ivRank != null ? 0.15 + n.ivRank / 500 : 0.2);
    const em = n.spot * iv * Math.sqrt(30 / (390 * 252));
    spacing = Math.max(fee, atr || 0, em);
    source = "fallback (no portal spacing): fee, ATR, IV move";
  }
  return { spacing, source, fee };
}

function buildRungs(n, anchor, spacing, lo, hi) {
  const raw = [];
  for (const px of n.shelves) if (px > lo && px < hi) raw.push({ px, kind: "shelf", size: 1.25, why: "map shelf" });
  for (const s of n.wallStrikes) {
    if (s.px > lo && s.px < hi) raw.push({ px: s.px, kind: "wallflow", size: 1 + Math.min(0.5, Math.abs(s.flow) / 5), why: `wallflow ${s.wall || "strike"}` });
  }
  if (n.floor > lo && n.floor < hi) raw.push({ px: n.floor + spacing * 0.25, kind: "floor", size: 0.8, why: "just inside cb_scan/lid floor" });
  if (n.shelf > lo && n.shelf < hi) raw.push({ px: n.shelf - spacing * 0.25, kind: "shelf-edge", size: 0.8, why: "just inside cb_scan/lid shelf" });
  raw.push({ px: lo + spacing * 0.5, kind: "put-wall", size: 0.7, why: "inside put wall" });
  raw.push({ px: hi - spacing * 0.5, kind: "call-wall", size: 0.7, why: "inside call wall" });
  for (let i = 1; i <= 3; i++) {
    raw.push({ px: anchor - i * spacing, kind: "ladder", size: 1, why: "spacing ladder" });
    raw.push({ px: anchor + i * spacing, kind: "ladder", size: 1, why: "spacing ladder" });
  }
  const avoid = [...n.pockets, ...n.trapdoors];
  const kept = [];
  for (const r of raw) {
    if (!(r.px > lo && r.px < hi)) continue;
    if (avoid.some((p) => Math.abs(r.px - p) < spacing * 0.4)) continue;
    const nearTrap = n.trapdoors.some((p) => Math.abs(r.px - p) < spacing);
    if (nearTrap) r.size *= 0.45;
    if (n.netAbove > 1 && r.px >= anchor) r.size *= 1.1;
    kept.push(r);
  }
  kept.sort((a, b) => a.px - b.px);
  const dedup = [];
  for (const r of kept) {
    const prev = dedup[dedup.length - 1];
    if (prev && Math.abs(prev.px - r.px) < spacing * 0.25) {
      if (r.kind === "shelf" || r.kind === "wallflow") dedup[dedup.length - 1] = r;
      continue;
    }
    dedup.push({ ...r, px: +r.px.toFixed(2), size: +r.size.toFixed(2) });
  }
  return dedup.slice(0, 8);
}

function gridPlan(n, opts = {}) {
  const states = opts.states || paperStates();
  const reasons = [];
  if (!(n.spot > 0)) return { trade: false, reasons: ["no portal spot"], symbol: n.symbol };
  if (isOn(states, "portal.pos_gex") && (!(n.gex > 0) || n.regime.includes("NEG")))
    return { trade: false, reasons: [`GEX ${n.gex} / ${n.regime || "n/a"}`], symbol: n.symbol };
  if (isOn(states, "portal.no_continuation") && n.flow.includes("CONTINUATION"))
    return { trade: false, reasons: ["flow is CONTINUATION"], symbol: n.symbol };
  if (isOn(states, "portal.hi20") && n.hi20) return { trade: false, reasons: ["hi20 breakout"], symbol: n.symbol };
  if (isOn(states, "portal.gai") && n.gai) return { trade: false, reasons: ["gamma ignition"], symbol: n.symbol };
  const lo = Math.min(n.floor ?? n.pw ?? n.spot * 0.97, n.pw ?? n.spot);
  const hi = Math.max(n.shelf ?? n.cw ?? n.spot * 1.03, n.cw ?? n.spot);
  const width = hi - lo;
  if (isOn(states, "portal.inside_walls") && n.pw != null && n.cw != null) {
    if (!(n.spot > n.pw && n.spot < n.cw)) return { trade: false, reasons: ["spot is outside the put/call walls"], symbol: n.symbol };
    const room = Math.min(n.spot - n.pw, n.cw - n.spot);
    if (room < 0.12 * (n.cw - n.pw)) return { trade: false, reasons: ["spot has no room inside the walls"], symbol: n.symbol };
  }
  const { spacing, source, fee } = isOn(states, "portal.spacing") || opts.forcePortal
    ? portalSpacing(n, opts) : { spacing: Math.max(feeFloor(n.spot, opts.makerFee), opts.atr || 0), source: "baseline vol/fee", fee: feeFloor(n.spot, opts.makerFee) };
  let anchor = n.crest != null && n.crest > lo && n.crest < hi ? n.crest : (lo + hi) / 2;
  if (n.shelves.length) {
    const inside = n.shelves.filter((p) => p > lo && p < hi);
    if (inside.length) anchor = inside.sort((a, b) => Math.abs(a - n.spot) - Math.abs(b - n.spot))[0];
  }
  const avoid = [...n.pockets, ...n.trapdoors];
  if (avoid.some((p) => Math.abs(anchor - p) < spacing * 0.4)) anchor = n.spot;
  const levels = Math.max(1, Math.min(8, Math.floor(width / spacing) || 1));
  const rangeLow = anchor - levels * spacing;
  const rangeHigh = anchor + levels * spacing;
  if (isOn(states, "portal.flip_outside") && n.flip != null && n.flip > Math.min(rangeLow, lo) && n.flip < Math.max(rangeHigh, hi) && n.flip > lo && n.flip < hi)
    return { trade: false, reasons: ["flip sits inside the grid range"], symbol: n.symbol };
  const useShelves = isOn(states, "portal.shelves");
  const rungs = useShelves ? buildRungs(n, anchor, spacing, lo, hi) : [];
  const nextShelf = n.shelves.filter((p) => p > n.spot).sort((a, b) => a - b)[0];
  let targetMult = 1;
  if (nextShelf) targetMult = Math.max(0.8, Math.min(1.5, (nextShelf - n.spot) / spacing));
  if (opts.markoutBp > 1) targetMult = Math.min(1.5, targetMult + 0.1);
  else if (opts.markoutBp < -0.5) targetMult = Math.max(0.8, targetMult - 0.1);
  const stopDist = Math.max(spacing, Math.min(Math.abs(n.spot - (n.pw ?? lo)), Math.abs((n.cw ?? hi) - n.spot), 6 * spacing));
  const nameRisk = opts.nameRiskUsd || 1500;
  const capSteps = opts.capSteps || 5;
  let qty = nameRisk / (capSteps * stopDist);
  if (n.zerodte > 0.45) { qty *= 0.6; reasons.push("size down: high zerodte_share"); }
  if (n.ivRank > 70) qty *= 0.75;
  if (opts.macro) qty *= 0.5;
  if (opts.volume1m > 0) qty = Math.min(qty, 0.01 * opts.volume1m);
  qty = Math.max(1, Math.floor(qty));
  reasons.unshift(source);
  const score = portalScore(n);
  return {
    trade: true, symbol: n.symbol, anchor: +anchor.toFixed(2), spacing: +spacing.toFixed(4), targetMult: +targetMult.toFixed(2),
    target: +(spacing * targetMult).toFixed(4), qty, notional: +(qty * n.spot).toFixed(2),
    rangeLow: +lo.toFixed(2), rangeHigh: +hi.toFixed(2), levels, rungs, score, reasons, fee,
    drivers: "portal",
  };
}

function baselinePlan(n, opts = {}) {
  const spot = n.spot || opts.price;
  if (!(spot > 0)) return { trade: false, symbol: n.symbol, reasons: ["no price"] };
  const fee = feeFloor(spot, opts.makerFee);
  const spacing = Math.max(fee, opts.atr || spot * 0.0015);
  const qty = Math.max(1, Math.floor((opts.nameRiskUsd || 1500) / (5 * Math.max(spacing * 6, spacing))));
  return {
    trade: true, symbol: n.symbol, anchor: +spot.toFixed(2), spacing: +spacing.toFixed(4), targetMult: 1,
    target: +spacing.toFixed(4), qty, notional: +(qty * spot).toFixed(2), levels: 3, rungs: [],
    reasons: ["baseline: fee and ATR only, portal rules off"], score: 0, drivers: "price",
  };
}

function portalScore(n) {
  let s = 0;
  if (n.gex > 0) s += Math.max(0, Math.min(40, Math.abs(n.gex) <= 10 ? n.gex * 8 : 40 * Math.tanh(n.gex / 1e7)));
  if (n.pw != null && n.cw != null && n.cw > n.pw) {
    const room = Math.min(n.spot - n.pw, n.cw - n.spot) / (n.cw - n.pw);
    s += Math.max(0, room) * 25;
  }
  if (n.flow.includes("FADE")) s += 12;
  if (n.state.includes("FADE") || n.state.includes("RANGE")) s += 6;
  if (n.dGex > 0 && n.gex > 0) s += 4;
  if (n.ivRank != null) s += (40 - Math.abs(n.ivRank - 35)) / 10;
  if (n.zerodte > 0.4) s -= 8;
  if (n.flowZ != null && Math.abs(n.flowZ) > 1.5) s -= 6;
  return +s.toFixed(2);
}

function scan(zones, ex = {}, opts = {}) {
  const states = opts.states || paperStates();
  const rows = [];
  for (const z of zones) {
    const n = assemble(z, ex);
    if (!n.symbol) continue;
    const ev = eventHit(n, ex, opts.now || Date.now());
    if (isOn(states, "portal.no_event_48h") && ev) {
      rows.push({ ...n, trade: false, eligible: false, reasons: [ev], plan: null, baseline: null, score: portalScore(n) });
      continue;
    }
    const plan = gridPlan(n, { ...opts, states });
    const base = baselinePlan(n, opts);
    rows.push({ ...n, trade: plan.trade, eligible: plan.trade, reasons: plan.reasons, plan: plan.trade ? plan : null, baseline: base.trade ? base : null, score: plan.score || portalScore(n) });
  }
  const ranked = rows.filter((r) => r.eligible).sort((a, b) => b.score - a.score);
  ranked.forEach((r, i) => { r.rank = i + 1; });
  for (const r of rows) if (!r.eligible) r.rank = null;
  const cap = opts.maxNames || ranked.length;
  for (const r of ranked) if (r.rank > cap) { r.eligible = false; r.reasons = [...r.reasons, `ranked below the top ${cap}`]; }
  return rows.sort((a, b) => (b.score || 0) - (a.score || 0));
}

function eventHit(n, ex, now) {
  const macro = ex.macro;
  const events = listOf(macro?.events || macro);
  for (const e of events) {
    const ts = Date.parse(e.date || e.ts || e.when || "");
    if (!Number.isFinite(ts)) continue;
    if (ts >= now - 12 * 3600e3 && ts <= now + 48 * 3600e3) {
      const gate = up(macro?.gate);
      if (!e.symbol || up(e.symbol) === n.symbol || gate === "CLOSED" || gate === "BLOCK") return `${e.name || e.type || "macro"} inside 48h`;
    }
  }
  if (macro && up(macro.gate) === "CLOSED") return "macro gate closed";
  return null;
}

function readingOf(n, ex, mem = {}) {
  const tide = ex.tide || {};
  const shock = ex.shock || {};
  const credit = ex.credit || {};
  const tape = listOf(ex.tape).filter((t) => up(t.ticker || t.symbol) === n.symbol);
  const lastTape = tape[tape.length - 1];
  const outside = (n.pw != null && n.spot < n.pw) || (n.cw != null && n.spot > n.cw) || n.break.includes("BREAK");
  const prevOut = mem.outside || 0;
  return {
    stale: ex.stale === true,
    gexNeg: !(n.gex > 0) || n.regime.includes("NEG"),
    flipCrossed: n.flip != null && mem.prevSpot != null && (n.spot - n.flip) * (mem.prevSpot - n.flip) < 0,
    outside,
    outsideCount: outside ? prevOut + 1 : 0,
    wallBreak: outside && (prevOut + 1 >= 2 || n.break.includes("BREAK")),
    continuation: n.flow.includes("CONTINUATION"),
    shock: up(shock.state || shock.tag || "QUIET") !== "QUIET",
    tideAdverse: /SHOCK|ADVERSE|RISK.?OFF|PANIC/.test(up(tide.tag || tide.state)) || tide.shock === true || (num(tide.ofi) != null && num(tide.ofi) <= -1.5),
    creditClosed: up(credit.gate) === "CLOSED" || /STRESS/.test(up(ex.creditReact?.state)),
    macroClosed: up(ex.macro?.gate) === "CLOSED",
    expiry: n.expiry || (n.zerodte != null && n.zerodte >= 0.5),
    gai: n.gai, hi20: n.hi20,
    tapeAdverse: lastTape && /SHOCK|BREAK|CONTINUATION|HALT/.test(up(lastTape.to || lastTape.to_state)),
    rewrite: n.rewrite === "SHIFT",
  };
}

const ACTION_RANK = { running: 0, "reduce-only": 1, paused: 2, flat: 3 };

function liveStep(prev, reading, states = paperStates(), { hysteresis = 3 } = {}) {
  const want = [];
  const add = (id, on, action, why) => { if (on) want.push({ id, action, why }); };
  add("portal.stale", isOn(states, "portal.stale") && reading.stale, "paused", "portal stale — no new risk");
  add("portal.live_wall", isOn(states, "portal.live_wall") && reading.wallBreak, "flat", "confirmed wall break (cb_scan / walls)");
  add("portal.gai", isOn(states, "portal.gai") && reading.gai, "flat", "ignition");
  add("portal.shock", isOn(states, "portal.shock") && reading.shock, "paused", "shock is not QUIET");
  add("portal.live_tide", isOn(states, "portal.live_tide") && reading.tideAdverse, "paused", "market tide adverse");
  add("portal.credit_gate", isOn(states, "portal.credit_gate") && reading.creditClosed, "paused", "credit gate");
  add("portal.macro_gate", isOn(states, "portal.macro_gate") && reading.macroClosed, "paused", "macro gate");
  add("portal.signal_tape", isOn(states, "portal.signal_tape") && reading.tapeAdverse, "paused", "signal_tape state");
  add("portal.live_gex", isOn(states, "portal.live_gex") && (reading.gexNeg || reading.flipCrossed), "reduce-only", reading.flipCrossed ? "flip crossed" : "GEX negative");
  add("portal.no_continuation", isOn(states, "portal.no_continuation") && reading.continuation, "reduce-only", "CONTINUATION flow");
  add("portal.expiry", isOn(states, "portal.expiry") && reading.expiry, "reduce-only", "0DTE expiry heavy");
  add("portal.hi20", isOn(states, "portal.hi20") && reading.hi20, "reduce-only", "hi20 breakout");
  want.sort((a, b) => ACTION_RANK[b.action] - ACTION_RANK[a.action]);
  const top = want[0];
  const action = top ? top.action : "running";
  const hard = action === "flat";
  let state = prev?.state || "running";
  let good = prev?.good || 0;
  let reason = top ? `${top.id}: ${top.why}` : "portal clear";
  if (hard || (prev?.hard && state === "flat")) {
    return { state: "flat", good: 0, hard: true, reason: hard ? reason : prev.reason, triggers: want, retune: !!reading.rewrite };
  }
  if (action === "running") {
    good += 1;
    if (state === "running") return { state, good, hard: false, reason, triggers: want, retune: !!reading.rewrite };
    if (good >= hysteresis) return { state: "running", good, hard: false, reason: `resumed after ${good} clear portal reads`, triggers: want, retune: true };
    return { state, good, hard: false, reason: `${prev?.reason || reason} (${good}/${hysteresis} clear)`, triggers: want, retune: !!reading.rewrite };
  }
  return { state: action, good: 0, hard: false, reason, triggers: want, retune: action !== "paused" && !!reading.rewrite };
}

function inventorySide(n, states = paperStates()) {
  if (!isOn(states, "portal.inventory_side")) return {};
  const out = {};
  const nearCall = n.cw != null && n.spot != null && (n.cw - n.spot) < 0.15 * ((n.cw - (n.pw || n.spot)));
  const nearPut = n.pw != null && n.spot != null && (n.spot - n.pw) < 0.15 * (((n.cw || n.spot) - n.pw));
  if (nearCall || (n.dex != null && n.dex < -0.4)) out.noLong = nearCall ? "no new longs near the call wall / lid" : "bearish dex caps longs";
  if (nearPut || (n.dex != null && n.dex > 0.4)) out.noShort = nearPut ? "no new shorts near the put wall / floor" : "bullish dex caps shorts";
  if (n.flow.includes("CONTINUATION") && n.flowZ != null && n.flowZ < 0) out.noLong = out.noLong || "bearish continuation";
  return out;
}

function assessRisk(positions, caps = {}) {
  const C = { sleeveUsd: 45000, nameUsd: 15000, sectorUsd: 20000, corrUsd: 22000, corrCut: 0.75, ...caps };
  const gross = positions.reduce((s, p) => s + Math.abs(p.usd || 0), 0);
  const net = positions.reduce((s, p) => s + (p.usd || 0), 0);
  const breaches = [];
  if (gross > C.sleeveUsd) breaches.push({ id: "risk.sleeve", detail: `gross $${Math.round(gross)} > sleeve $${C.sleeveUsd}` });
  const bySec = {};
  for (const p of positions) {
    if (Math.abs(p.usd) > C.nameUsd) breaches.push({ id: "risk.name", symbol: p.symbol, detail: `${p.symbol} $${Math.round(p.usd)} > $${C.nameUsd}` });
    const sec = p.sector || "Other";
    bySec[sec] = (bySec[sec] || 0) + Math.abs(p.usd);
  }
  for (const [sec, v] of Object.entries(bySec)) if (v > C.sectorUsd) breaches.push({ id: "risk.sector", detail: `${sec} $${Math.round(v)} > $${C.sectorUsd}` });
  const corr = caps.corr || {};
  const seen = new Set();
  for (const a of positions) for (const b of positions) {
    if (a.symbol >= b.symbol) continue;
    const key = `${a.symbol}|${b.symbol}`;
    const c = corr[key] ?? corr[`${b.symbol}|${a.symbol}`];
    if (c != null && c >= C.corrCut) {
      const g = Math.abs(a.usd) + Math.abs(b.usd);
      if (g > C.corrUsd && !seen.has(key)) { seen.add(key); breaches.push({ id: "risk.corr", detail: `${a.symbol}/${b.symbol} corr ${c} gross $${Math.round(g)} > $${C.corrUsd}` }); }
    }
  }
  return { gross, net, bySec, breaches, ok: breaches.length === 0 };
}

function drawdownBreaker(prev, pnl, lim = {}) {
  const L = { halveUsd: 900, haltUsd: 1800, recoverUsd: 450, hysteresis: 3, ...lim };
  const peak = Math.max(prev?.peak ?? pnl, pnl);
  const dd = peak - pnl;
  let sizeMult = 1, haltNew = false, reason = "inside drawdown limits", good = 0;
  if (dd >= L.haltUsd) { sizeMult = 0; haltNew = true; reason = `drawdown $${dd.toFixed(0)} ≥ halt $${L.haltUsd}`; }
  else if (dd >= L.halveUsd) { sizeMult = 0.5; reason = `drawdown $${dd.toFixed(0)} ≥ halve $${L.halveUsd}`; }
  else if (prev?.haltNew || (prev?.sizeMult || 1) < 1) {
    good = (prev?.good || 0) + 1;
    if (dd <= L.recoverUsd && good >= L.hysteresis) { sizeMult = 1; reason = `drawdown recovered (${good} reads under $${L.recoverUsd})`; }
    else { sizeMult = prev?.haltNew ? 0 : 0.5; haltNew = !!prev?.haltNew && dd > L.recoverUsd; reason = `waiting for recovery (${good}/${L.hysteresis})`; }
  }
  return { peak, dd: +dd.toFixed(2), sizeMult, haltNew, reason, good };
}

function goLiveGate(ev = {}) {
  const ddLimit = ev.ddLimit ?? 400;
  const checks = [
    { id: "markout", pass: ev.markoutBp > 0, detail: `mean markout ${ev.markoutBp} bp` },
    { id: "pnl_per_fill", pass: ev.pnlPerFill > 0, detail: `P&L per fill ${ev.pnlPerFill}` },
    { id: "drawdown", pass: ev.maxDD >= -Math.abs(ddLimit), detail: `max drawdown ${ev.maxDD} vs limit -${Math.abs(ddLimit)}` },
    { id: "walk_forward", pass: ev.holdoutPnl > 0, detail: `holdout P&L ${ev.holdoutPnl}` },
    { id: "holdout_markout", pass: ev.holdoutMarkout > 0, detail: `holdout markout ${ev.holdoutMarkout} bp` },
    { id: "sample", pass: (ev.nFills || 0) >= (ev.minFills || 30), detail: `${ev.nFills || 0} fills` },
  ];
  return { pass: checks.every((c) => c.pass), checks, liveOrders: false, usesFleet: false };
}

const FAST_FEEDS = new Set(["signal_tape", "shock", "wallflow", "lid", "zones"]);

function affectedSymbols(id, data) {
  if (id === "shock" || id === "zones" || id === "zones_swing" || id === "market_tide") return ["*"];
  if (id === "signal_tape") return listOf(data).map((r) => up(r.ticker || r.symbol)).filter(Boolean);
  if (id === "wallflow" || id === "lid" || id === "flow_map") {
    if (Array.isArray(data)) return data.map((r) => up(r.symbol)).filter(Boolean);
    return Object.keys(data || {}).map(up);
  }
  return [];
}

function cvar(daily, q = 0.05) {
  if (!daily?.length) return 0;
  const s = [...daily].sort((a, b) => a - b);
  const k = Math.max(1, Math.ceil(s.length * q));
  return s.slice(0, k).reduce((a, b) => a + b, 0) / k;
}

module.exports = {
  PORTAL_DRIVERS, paperStates, liveStates, isOn, assemble, gridPlan, baselinePlan, portalSpacing,
  scan, readingOf, liveStep, inventorySide, assessRisk, drawdownBreaker, goLiveGate,
  affectedSymbols, FAST_FEEDS, portalScore, buildRungs, cvar,
};
