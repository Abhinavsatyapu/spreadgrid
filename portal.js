// ============================================================
//  PORTAL STORE  —  portal.js
//  Validates a pushed snapshot, keeps the latest feeds, and marks each
//  endpoint stale from its own registry interval. Trading reads only
//  role:"trade" feeds. Collar spacing and fleet P&L are stored so the
//  backtest and the research report can see them; they do not gate orders.
// ============================================================
const fs = require("fs");
const path = require("path");
const { ENDPOINTS, BY_ID } = require("./portal-registry");

const num = (v) => (v == null || v === "" || !Number.isFinite(+v) ? null : +v);

function looksLikeZone(row) {
  return !!row && typeof row === "object" && !Array.isArray(row) && !!(row.symbol || row.ticker || row.base?.symbol || row.cur?.symbol);
}

/** Live /api/zones is an object: date, gex_breadth, ign_ctx, ogap, and the board under `rows` (about 127 names). Also accept a bare array, `zones`, or a symbol map. */
function extractZoneRows(data) {
  if (!data) return [];
  if (Array.isArray(data)) return data.filter(looksLikeZone);
  if (typeof data !== "object") return [];
  for (const key of ["rows", "zones", "data", "items", "results", "names", "universe", "symbols"]) {
    const v = data[key];
    if (Array.isArray(v)) {
      const rows = v.filter(looksLikeZone);
      if (rows.length) return rows;
    } else if (v && typeof v === "object") {
      const nested = extractZoneRows(v);
      if (nested.length) return nested;
    }
  }
  for (const v of Object.values(data)) {
    if (!Array.isArray(v)) continue;
    const rows = v.filter(looksLikeZone);
    if (rows.length && rows.length >= v.length / 2) return rows;
  }
  const mapped = [];
  for (const [k, v] of Object.entries(data)) {
    if (!looksLikeZone(v)) continue;
    mapped.push(v.symbol || v.base?.symbol ? v : { ...v, symbol: k });
  }
  return mapped;
}

function asArray(data) {
  if (Array.isArray(data)) return data;
  if (Array.isArray(data?.rows)) return data.rows;
  if (Array.isArray(data?.data)) return data.data;
  if (Array.isArray(data?.symbols)) return data.symbols;
  return null;
}

function checkFeed(id, data) {
  const warnings = [];
  if (data == null || (typeof data !== "object" && !Array.isArray(data))) return { ok: false, error: `${id}: data must be an object or array` };
  if (id === "zones" || id === "zones_swing") {
    const rows = extractZoneRows(data);
    if (!rows.length && data && typeof data === "object") return { ok: false, error: `${id}: expected a list of zones` };
    const good = rows.filter((r) => r && (r.symbol || r.ticker || r.base?.symbol));
    if (!good.length) return { ok: false, error: `${id}: no symbol on any row` };
    if (good.length < rows.length) warnings.push(`${id}: dropped ${rows.length - good.length} rows without a symbol`);
  }
  if (id === "cb_scan") {
    const rows = asArray(data);
    if (rows && rows.length && !rows.some((r) => r && (r.symbol || r.ticker))) warnings.push("cb_scan: rows have no symbol");
  }
  if (id === "signal_tape") {
    const rows = asArray(data);
    if (rows && rows.length && !rows.some((r) => r && (r.ticker || r.symbol))) warnings.push("signal_tape: rows have no ticker");
  }
  return { ok: true, warnings };
}

/** Accept { feeds: { id: { data, fetchedAt } } } or a legacy { zones, tide, maps, walls } body. */
function validateSnapshot(body) {
  const warnings = [];
  if (!body || typeof body !== "object") return { ok: false, errors: ["body must be a JSON object"], warnings, feeds: {} };
  const feeds = {};
  if (body.feeds && typeof body.feeds === "object") {
    for (const [id, raw] of Object.entries(body.feeds)) {
      if (!BY_ID[id]) { warnings.push(`ignored unknown feed ${id}`); continue; }
      const data = raw && Object.prototype.hasOwnProperty.call(raw, "data") ? raw.data : raw;
      const chk = checkFeed(id, data);
      if (!chk.ok) return { ok: false, errors: [chk.error], warnings, feeds: {} };
      warnings.push(...(chk.warnings || []));
      feeds[id] = { data, fetchedAt: raw?.fetchedAt || body.fetchedAt || null };
    }
  }
  // legacy single-payload shapes from the first reader sketch
  if (Array.isArray(body.zones) && !feeds.zones) {
    const chk = checkFeed("zones", body.zones);
    if (!chk.ok) return { ok: false, errors: [chk.error], warnings, feeds: {} };
    feeds.zones = { data: body.zones, fetchedAt: body.fetchedAt || null };
  }
  if (body.tide && !feeds.market_tide) feeds.market_tide = { data: body.tide, fetchedAt: body.fetchedAt || null };
  if (body.maps && !feeds.flow_map) feeds.flow_map = { data: body.maps, fetchedAt: body.fetchedAt || null };
  if (body.walls && !feeds.wallflow) feeds.wallflow = { data: body.walls, fetchedAt: body.fetchedAt || null };
  if (body.macro && !feeds.macro_events) feeds.macro_events = { data: body.macro, fetchedAt: body.fetchedAt || null };
  if (!Object.keys(feeds).length) return { ok: false, errors: ["no recognised feeds"], warnings, feeds: {} };
  return { ok: true, errors: [], warnings, feeds };
}

function zonesOf(feed) {
  if (!feed) return [];
  return extractZoneRows(feed.data);
}

class PortalStore {
  constructor({ staleMin = num(process.env.PORTAL_STALE_MIN) || 10, now = () => Date.now(), recorder = null } = {}) {
    this.staleMin = staleMin;
    this.now = now;
    this.recorder = recorder;
    this.origin = null;
    this.receivedAt = 0;
    this.feeds = {};
    this.warnings = [];
    this.history = [];
  }

  ingest(body, now = this.now(), origin = "ingest") {
    const v = validateSnapshot(body);
    if (!v.ok) return { ok: false, errors: v.errors, warnings: v.warnings };
    const at = now;
    for (const [id, f] of Object.entries(v.feeds)) {
      const fetchedAt = Date.parse(f.fetchedAt || "") || at;
      this.feeds[id] = { id, data: f.data, fetchedAt, receivedAt: at };
    }
    this.receivedAt = at;
    this.origin = origin;
    this.warnings = v.warnings;
    this.history.unshift({ at, origin, ids: Object.keys(v.feeds) });
    this.history = this.history.slice(0, 50);
    try { this.recorder?.record("portal", null, { origin, ids: Object.keys(v.feeds), warnings: v.warnings }, at); } catch (_) {}
    return { ok: true, warnings: v.warnings, ids: Object.keys(v.feeds) };
  }

  loadFixture(snapshot, now = this.now()) {
    return this.ingest(snapshot, now, "fixture");
  }

  _age(feed, now) {
    if (!feed) return Infinity;
    return Math.max(0, now - (feed.fetchedAt || feed.receivedAt || 0));
  }

  feedHealth(now = this.now()) {
    return ENDPOINTS.map((ep) => {
      const f = this.feeds[ep.id];
      const ageSec = f ? Math.round(this._age(f, now) / 1000) : null;
      const limit = ep.staleSec || this.staleMin * 60;
      const stale = !f || ageSec > limit;
      return { id: ep.id, host: ep.host, path: ep.path, role: ep.role, liveWeight: ep.liveWeight ?? (ep.role === "trade" ? 1 : 0),
        intervalSec: ep.intervalSec, staleSec: limit, ageSec, stale, have: !!f, perSymbol: !!ep.perSymbol };
    });
  }

  /** Trading freshness. Fixture data is fresh for local demo; a deploy must not treat it as live. */
  fresh(now = this.now(), { allowFixture = false } = {}) {
    if (this.origin === "fixture") return !!allowFixture;
    const z = this.feeds.zones || this.feeds.zones_swing;
    if (!z) return false;
    const ep = BY_ID[this.feeds.zones ? "zones" : "zones_swing"];
    const limit = ep?.staleSec || this.staleMin * 60;
    return this._age(z, now) / 1000 <= limit;
  }

  zoneRows() {
    const primary = zonesOf(this.feeds.zones);
    if (primary.length) return primary;
    return zonesOf(this.feeds.zones_swing);
  }

  extras() {
    const g = (id) => this.feeds[id]?.data ?? null;
    return {
      tide: g("market_tide") || g("market_tide_swing"),
      credit: g("credit_context"),
      macro: g("macro_events"),
      alerts: g("wave_alerts"),
      cb: g("cb_scan"),
      tape: g("signal_tape"),
      expiry: g("expiry_today"),
      freshStatus: g("fresh_status"),
      hi20: g("hi20"),
      creditReact: g("credit_react"),
      swingLow: g("swing_low") || g("swing_low_swing"),
      creditLedger: g("credit_ledger") || g("credit_ledger_swing"),
      shock: g("shock"),
      lid: g("lid"),
      gai: g("gai"),
      gaiFocus: g("gai_focus"),
      maps: g("flow_map"),
      walls: g("wallflow"),
      collar: g("collar_recommend"),
      collarRecs: g("collar_recs"),
      alloc: g("wave_alloc"),
      connors: g("connors_universe"),
      fleet: { roster: g("fleet_roster"), pnl: g("fleet_pnl"), grid4000: g("g4_pnl"), summary: g("cpnl_summary"), daily: g("cpnl_daily") },
    };
  }

  status(now = this.now(), opts) {
    const health = this.feedHealth(now);
    const trade = health.filter((h) => h.role === "trade");
    return {
      origin: this.origin, receivedAt: this.receivedAt ? new Date(this.receivedAt).toISOString() : null,
      fresh: this.fresh(now, opts), allowFixture: !!opts?.allowFixture,
      warnings: this.warnings, nZones: this.zoneRows().length,
      staleTrade: trade.filter((h) => h.stale).map((h) => h.id),
      feeds: health,
    };
  }

  saveFile(file = path.join(__dirname, "data", "portal-latest.json")) {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    const feeds = {};
    for (const [id, f] of Object.entries(this.feeds)) feeds[id] = { data: f.data, fetchedAt: new Date(f.fetchedAt).toISOString() };
    fs.writeFileSync(file, JSON.stringify({ fetchedAt: new Date(this.receivedAt || Date.now()).toISOString(), origin: this.origin, feeds }));
    return file;
  }
}

module.exports = { PortalStore, validateSnapshot, extractZoneRows, num };
