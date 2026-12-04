// ============================================================
//  PORTAL REGISTRY  —  portal-registry.js
//  Every Pertsoft dashboard feed the reader polls. GET only.
//  The reader must never POST, and never call start / stop / rebalance.
//
//  collar-optimal spacing is a low-trust BACKTEST prior (live weight 0).
//  collar-fleet, grid-4000 and collar-pnl are a noisy reference in the
//  research report only. They are not a benchmark and not a go-live input.
// ============================================================

const HOSTS = {
  gex: "gex-source-corrected.dashboards.pertsoft.xyz",
  swing: "gamma-swing.dashboards.pertsoft.xyz",
  flow: "flow.dashboards.pertsoft.xyz",
  collar: "collar-optimal.dashboards.pertsoft.xyz",
  wave: "wave-cycle.dashboards.pertsoft.xyz",
  connors: "connors.dashboards.pertsoft.xyz",
  fleet: "collar-fleet.dashboards.pertsoft.xyz",
  grid4000: "grid-4000.dashboards.pertsoft.xyz",
  collarpnl: "collar-pnl.dashboards.pertsoft.xyz",
};

// role: trade | backtest-prior | noisy-reference
const ENDPOINTS = [
  { id: "zones", host: "gex", path: "/api/zones", params: { date: "{date}" }, intervalSec: 60, staleSec: 180, role: "trade" },
  { id: "zones_swing", host: "swing", path: "/api/zones", params: { date: "{date}" }, intervalSec: 300, staleSec: 720, role: "trade" },
  { id: "market_tide", host: "gex", path: "/api/market_tide", intervalSec: 60, staleSec: 180, role: "trade" },
  { id: "market_tide_swing", host: "swing", path: "/api/market_tide", intervalSec: 300, staleSec: 720, role: "trade" },
  { id: "credit_context", host: "gex", path: "/api/credit_context", intervalSec: 120, staleSec: 360, role: "trade" },
  { id: "macro_events", host: "gex", path: "/api/macro_events", intervalSec: 300, staleSec: 900, role: "trade" },
  { id: "wave_alerts", host: "swing", path: "/api/wave_alerts", intervalSec: 60, staleSec: 180, role: "trade" },
  { id: "cb_scan", host: "gex", path: "/api/cb_scan", intervalSec: 60, staleSec: 180, role: "trade" },
  { id: "signal_tape", host: "gex", path: "/api/signal_tape", intervalSec: 30, staleSec: 90, role: "trade" },
  { id: "expiry_today", host: "gex", path: "/api/expiry_today", intervalSec: 60, staleSec: 180, role: "trade" },
  { id: "fresh_status", host: "gex", path: "/api/fresh_status", intervalSec: 60, staleSec: 150, role: "trade" },
  { id: "hi20", host: "gex", path: "/api/hi20", intervalSec: 60, staleSec: 180, role: "trade" },
  { id: "credit_react", host: "gex", path: "/api/credit_react", intervalSec: 60, staleSec: 180, role: "trade" },
  { id: "swing_low", host: "gex", path: "/api/swing_low", intervalSec: 60, staleSec: 180, role: "trade" },
  { id: "swing_low_swing", host: "swing", path: "/api/swing_low", intervalSec: 300, staleSec: 720, role: "trade" },
  { id: "credit_ledger", host: "gex", path: "/api/credit_ledger", intervalSec: 120, staleSec: 360, role: "trade" },
  { id: "credit_ledger_swing", host: "swing", path: "/api/credit_ledger", intervalSec: 300, staleSec: 720, role: "trade" },
  { id: "flow_map", host: "flow", path: "/api/map", params: { symbol: "{symbol}" }, perSymbol: true, intervalSec: 60, staleSec: 180, role: "trade" },
  { id: "wallflow", host: "flow", path: "/api/wallflow", params: { symbol: "{symbol}", parts: "core" }, perSymbol: true, intervalSec: 15, staleSec: 45, role: "trade" },
  { id: "shock", host: "flow", path: "/api/shock", intervalSec: 30, staleSec: 90, role: "trade" },
  { id: "lid", host: "flow", path: "/api/lid", params: { symbol: "{symbol}" }, perSymbol: true, intervalSec: 60, staleSec: 180, role: "trade" },
  { id: "gai", host: "flow", path: "/api/gai", intervalSec: 60, staleSec: 180, role: "trade" },
  { id: "gai_focus", host: "flow", path: "/api/gai_focus", params: { sym: "{symbol}" }, perSymbol: true, intervalSec: 60, staleSec: 180, role: "trade" },
  { id: "connors_universe", host: "connors", path: "/api/universe", intervalSec: 3600, staleSec: 86400, role: "trade" },
  { id: "wave_alloc", host: "wave", path: "/api/alloc", intervalSec: 300, staleSec: 900, role: "trade" },
  // low-trust prior for the backtest search only — live auto-tuner weight is 0
  { id: "collar_recommend", host: "collar", path: "/api/spread/recommend", params: { symbol: "{symbol}", days: "{days}" }, perSymbol: true, intervalSec: 300, staleSec: 900, role: "backtest-prior", liveWeight: 0 },
  { id: "collar_recs", host: "collar", path: "/api/recommendations", intervalSec: 300, staleSec: 900, role: "backtest-prior", liveWeight: 0 },
  // noisy reference, research report only
  { id: "fleet_roster", host: "fleet", path: "/api/roster", intervalSec: 300, staleSec: 900, role: "noisy-reference", liveWeight: 0 },
  { id: "fleet_pnl", host: "fleet", path: "/api/pnl", intervalSec: 60, staleSec: 180, role: "noisy-reference", liveWeight: 0 },
  { id: "g4_roster", host: "grid4000", path: "/api/roster", intervalSec: 300, staleSec: 900, role: "noisy-reference", liveWeight: 0 },
  { id: "g4_pnl", host: "grid4000", path: "/api/pnl", intervalSec: 60, staleSec: 180, role: "noisy-reference", liveWeight: 0 },
  { id: "cpnl_summary", host: "collarpnl", path: "/api/summary", intervalSec: 120, staleSec: 360, role: "noisy-reference", liveWeight: 0 },
  { id: "cpnl_daily", host: "collarpnl", path: "/api/daily", intervalSec: 300, staleSec: 900, role: "noisy-reference", liveWeight: 0 },
  { id: "cpnl_accounts", host: "collarpnl", path: "/api/accounts", intervalSec: 300, staleSec: 900, role: "noisy-reference", liveWeight: 0 },
];

const BY_ID = Object.fromEntries(ENDPOINTS.map((e) => [e.id, e]));

function urlFor(ep, vars = {}) {
  const e = typeof ep === "string" ? BY_ID[ep] : ep;
  if (!e) throw new Error(`unknown portal endpoint ${ep}`);
  const host = HOSTS[e.host] || e.host;
  let path = e.path;
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(e.params || {})) {
    const val = String(v).replace(/\{(\w+)\}/g, (_, name) => vars[name] ?? "");
    if (val) q.set(k, val);
  }
  const qs = q.toString();
  return `https://${host}${path}${qs ? "?" + qs : ""}`;
}

module.exports = { HOSTS, ENDPOINTS, BY_ID, urlFor };
