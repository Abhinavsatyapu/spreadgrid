// Deterministic portal snapshot in the shape the reader pushes.
// Named cases (SPY, TSLA, NVDA, …) are fixed so tests can assert filters.
const UNIVERSE = require("./universe");
const { ENDPOINTS } = require("../portal-registry");

function hash(s) {
  let h = 2166136261;
  for (const c of s) h = Math.imul(h ^ c.charCodeAt(0), 16777619);
  return h >>> 0;
}
function rnd(sym, salt) {
  const x = Math.sin(hash(sym + ":" + salt)) * 10000;
  return x - Math.floor(x);
}

const SECTOR = {
  SPY: "Index", QQQ: "Index", IWM: "Index", DIA: "Index",
  AAPL: "Tech", MSFT: "Tech", NVDA: "Tech", AVGO: "Tech", AMD: "Tech", ORCL: "Tech", ADBE: "Tech", CRM: "Tech", CSCO: "Tech",
  AMZN: "Disc", TSLA: "Disc", HD: "Disc", MCD: "Disc", SBUX: "Disc", NKE: "Disc",
  META: "Comm", GOOGL: "Comm", NFLX: "Comm", DIS: "Comm",
  JPM: "Fin", BAC: "Fin", GS: "Fin", MS: "Fin", V: "Fin", MA: "Fin",
  XOM: "Energy", CVX: "Energy", COP: "Energy",
  KO: "Staples", PEP: "Staples", PG: "Staples", WMT: "Staples", COST: "Staples",
  JNJ: "Health", UNH: "Health", LLY: "Health", PFE: "Health", MRK: "Health",
};

function zoneFor(sym, i) {
  // fixed stories for the names tests and the console call out
  const special = {
    SPY: { spot: 500, pw: 480, cw: 525, flip: 450, gex: 2.4, regime: "POSITIVE", flow: "FADE", state: "FADE", ivr: 28, spacing: 0.8, zdt: 0.22 },
    QQQ: { spot: 440, pw: 420, cw: 465, flip: 400, gex: 1.8, regime: "POSITIVE", flow: "BALANCED", state: "RANGE", ivr: 36, spacing: 0.9, zdt: 0.3 },
    AAPL: { spot: 190, pw: 180, cw: 205, flip: 165, gex: 1.6, regime: "POSITIVE", flow: "FADE", state: "FADE", ivr: 32, spacing: 0.45, zdt: 0.18 },
    MSFT: { spot: 420, pw: 400, cw: 445, flip: 370, gex: 1.4, regime: "POSITIVE", flow: "BALANCED", state: "RANGE", ivr: 30, spacing: 0.7, zdt: 0.15 },
    TSLA: { spot: 250, pw: 220, cw: 280, flip: 260, gex: -1.2, regime: "NEGATIVE", flow: "CONTINUATION", state: "TREND", ivr: 78, spacing: 1.5, zdt: 0.55 },
    NVDA: { spot: 140, pw: 125, cw: 160, flip: 110, gex: 0.8, regime: "POSITIVE", flow: "CONTINUATION", state: "TREND", ivr: 62, spacing: 0.6, zdt: 0.4 },
    AMD: { spot: 160, pw: 145, cw: 175, flip: 130, gex: 0.4, regime: "POSITIVE", flow: "BALANCED", state: "RANGE", ivr: 55, spacing: 0.5, zdt: 0.2, hi20: true },
    META: { spot: 560, pw: 530, cw: 600, flip: 500, gex: 1.1, regime: "POSITIVE", flow: "BALANCED", state: "RANGE", ivr: 40, spacing: 1.1, zdt: 0.25, gai: true },
    JPM: { spot: 202, pw: 200, cw: 230, flip: 180, gex: 0.9, regime: "POSITIVE", flow: "FADE", state: "FADE", ivr: 22, spacing: 0.4, zdt: 0.1 },
    KO: { spot: 62, pw: 58, cw: 68, flip: 52, gex: 0.3, regime: "POSITIVE", flow: "BALANCED", state: "RANGE", ivr: 18, spacing: 0.15, zdt: 0.05 },
  }[sym];
  const u = rnd(sym, "u");
  const spot = special?.spot || +(40 + (i % 50) * 7 + u * 20).toFixed(2);
  const width = special ? null : spot * (0.04 + u * 0.03);
  const pw = special?.pw ?? +(spot - width * 0.55).toFixed(2);
  const cw = special?.cw ?? +(spot + width * 0.45).toFixed(2);
  const flip = special?.flip ?? +(pw - spot * 0.02).toFixed(2);
  const gex = special?.gex ?? +((u - 0.35) * 3).toFixed(2);
  const regime = special?.regime || (gex > 0 ? "POSITIVE" : "NEGATIVE");
  const flow = special?.flow || (u > 0.85 ? "CONTINUATION" : u > 0.4 ? "BALANCED" : "FADE");
  const state = special?.state || (flow === "FADE" ? "FADE" : flow === "CONTINUATION" ? "TREND" : "RANGE");
  const ivr = special?.ivr ?? Math.round(15 + u * 70);
  const spacing = special?.spacing ?? +(Math.max(0.05, spot * 0.004)).toFixed(2);
  const iv = +(0.12 + ivr / 400).toFixed(3);
  const pack = { cw, et: 0.2, flip, gex_score: gex, pw, regime, spot, symbol: sym, total_gex: gex * 1e6 };
  const crest = +((pw + cw) / 2 + (u - 0.5) * (cw - pw) * 0.2).toFixed(2);
  return {
    symbol: sym, phase: gex > 1 ? "PIN" : "ACTIVE",
    base: pack, cur: { ...pack, spot },
    atm_live: { dex: +((u - 0.5) * 2).toFixed(2), dod: 0.1, et: 0.2, gex, open_gex: gex * 0.9 },
    flow_vel: { tag: flow, z: +((u - 0.5) * 2).toFixed(2) },
    velocity: { atm_flow: 0.1, d_gex_1d: 0.05, gex, iv_d5: -0.01, iv_rank: ivr, iv, short_share: 0.2, state, zerodte_share: special?.zdt ?? +(0.05 + u * 0.3).toFixed(2) },
    gex_hist: [[pw, gex * 0.3], [crest, Math.max(gex, 0.2) * 1.4], [cw, gex * 0.4]],
    intraday_gex: [[crest, gex]], ogex: gex * 0.8, cross: false, fresh: true, gapup: false,
    regime, spacing, sector: SECTOR[sym] || ["Tech", "Fin", "Health", "Disc", "Energy", "Staples"][i % 6],
    _hi20: !!special?.hi20, _gai: !!special?.gai,
  };
}

function buildFixture(now = Date.now()) {
  const zones = UNIVERSE.map(zoneFor);
  const iso = new Date(now).toISOString();
  const cb = zones.map((z) => ({
    symbol: z.symbol, floor: z.base.pw, shelf: z.base.cw, drop: +(z.base.pw - z.spacing).toFixed(2),
    break: z.symbol === "TSLA" ? "BROKEN" : "HELD", classification: z.symbol === "TSLA" ? "BREAK" : "HOLD",
  }));
  const tape = [
    { ticker: "NVDA", kind: "FLOW", from: "BALANCED", to: "CONTINUATION", ts: iso },
    { ticker: "AAPL", kind: "GEX", from: "FLAT", to: "FADE", ts: iso },
  ];
  const hi20 = zones.filter((z) => z._hi20).map((z) => ({ symbol: z.symbol, hi20: true, breakout: true }));
  const gai = zones.filter((z) => z._gai).map((z) => ({ symbol: z.symbol, ignition: true }));
  const lid = {};
  const walls = {};
  const maps = {};
  const collar = {};
  for (const z of zones) {
    lid[z.symbol] = { symbol: z.symbol, lid: z.base.cw, floor: z.base.pw, strikes: [{ k: z.base.cw, oi: 1000 }, { k: z.base.pw, oi: 800 }] };
    walls[z.symbol] = { symbol: z.symbol, parts: "core", strikes: [{ strike: z.base.pw, wall: "put", flow: 1 }, { strike: z.base.cw, wall: "call", flow: -1 }] };
    const shelfHi = +((z.base.cw + z.base.spot) / 2).toFixed(2);
    const shelfLo = +((z.base.pw + z.base.spot) / 2).toFixed(2);
    maps[z.symbol] = {
      close: {
        cw: z.base.cw, pw: z.base.pw, flip: z.base.flip, spot: z.base.spot, score: z.base.gex_score,
        shelves: [{ px: shelfLo, strength: 0.8 }, { px: shelfHi, strength: 1.2 }],
        pocket: z.symbol === "KO" ? [z.base.spot] : [],
        trapdoor: z.symbol === "JPM" ? [+(z.base.spot - z.spacing).toFixed(2)] : [],
        lhf: 0.25, net_above_m: 1.1, net_below_m: 0.45,
      },
      latest: { cw: z.base.cw, pw: z.base.pw, flip: z.base.flip, spot: z.base.spot, shelves: [shelfLo, shelfHi] },
      flow: { banner: z.flow_vel.tag, buckets: [], cur: z.flow_vel.tag, term: "0d" },
      rewrite: { verdict: z.symbol === "NVDA" ? "SHIFT" : "STABLE", status: "ok" },
      vol: { rows: [{ iv: z.velocity.iv }] }, shape: "pin", path: [],
    };
    // deliberately offset from the zone spacing so the backtest can report distance
    collar[z.symbol] = { symbol: z.symbol, days: 5, spacing: +(z.spacing * (z.symbol === "AAPL" ? 2.2 : 1.35)).toFixed(3), note: "low-trust prior" };
  }
  const feeds = {};
  const put = (id, data) => { feeds[id] = { fetchedAt: iso, data }; };
  put("zones", { zones, gex_breadth: 0.62, ign_ctx: { hot: gai.map((g) => g.symbol) }, ogap: { SPY: 0.1 } });
  put("market_tide", { ofi: 0.15, tag: "NEUTRAL", state: "CALM", shock: false, avg5: 0.1, breadth: 0.58, spy_live: 500, hist: [] });
  put("credit_context", { gate: "OPEN", score: 0.2 });
  put("macro_events", { gate: "OPEN", next_high: null, events: [{ name: "CPI", type: "CPI", date: new Date(now + 8 * 86400e3).toISOString().slice(0, 10) }] });
  put("cb_scan", cb);
  put("signal_tape", tape);
  put("expiry_today", [{ symbol: "TSLA", dte: 0, share: 0.55 }]);
  put("fresh_status", { ok: true, zones_age_sec: 20 });
  put("hi20", hi20);
  put("credit_react", { state: "CALM", score: 0.1 });
  put("swing_low", { state: "HOLD", qqq: 440, line: 430 });
  put("credit_ledger", { score: 0.1, trend: "flat" });
  put("shock", { state: "QUIET" });
  put("lid", lid);
  put("gai", gai);
  put("flow_map", maps);
  put("wallflow", walls);
  put("connors_universe", UNIVERSE.map((s) => ({ symbol: s })));
  put("wave_alloc", { books: [], portfolio: { budget: 45000, gross: 0 } });
  put("collar_recommend", collar);
  put("collar_recs", Object.values(collar));
  put("fleet_pnl", { note: "fixture only — not a live read", rows: [] });
  put("g4_pnl", { rows: [] });
  put("cpnl_summary", { note: "fixture" });
  // touch every id so the System view shows a row with data for non-symbol feeds
  for (const ep of ENDPOINTS) {
    if (feeds[ep.id] || ep.perSymbol) continue;
    if (ep.path === "/api/zones") continue;
    put(ep.id, { ok: true, note: "fixture heartbeat" });
  }
  return { fetchedAt: iso, feeds };
}

module.exports = { buildFixture, SECTOR };
