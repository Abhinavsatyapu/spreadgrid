// Live Friday read for the pullback page.
// Daily bars refresh on a clock close to the desk: once at startup, then at
// most every 30 minutes while the cash session can still print a bar, and one
// full reload after the close so Friday's official bar replaces the partial.
// The page reads this cache plus the stored backtest file. It does not rerun
// the long backtest on each request.
const fs = require("fs");
const path = require("path");
const { marketPhase, nyLabel, istLabel } = require("./market-clock");
const { RULES, CAPITAL, UNIVERSE, latestRead } = require("./pullback-squeeze");
const { loadSeries, readCache, cashSessionComplete, lastCompletedSessionDate } = require("./pullback-data");

const BACKTEST = path.join(__dirname, "backtest", "pullback-squeeze.json");
const ACTIVE = new Set(["preopen", "warmup", "open", "closing", "flatten", "afterclose"]);

let mem = { series: null, errors: {}, fetchedAt: 0, mode: null, fullFor: null };
let backtestCache = { mtime: 0, json: null };
let refreshing = null;
let timer = null;

function log(msg) { console.log(`[PULLBACK] ${msg}`); }

function readBacktest() {
  try {
    const st = fs.statSync(BACKTEST);
    if (backtestCache.json && backtestCache.mtime === st.mtimeMs) return backtestCache.json;
    const json = JSON.parse(fs.readFileSync(BACKTEST, "utf8"));
    backtestCache = { mtime: st.mtimeMs, json };
    return json;
  } catch (_) { return null; }
}

function publicBacktest(raw) {
  if (!raw) return null;
  const trades = raw.trades || [];
  const recent = trades.slice(-40).reverse();
  const { trades: _all, ...rest } = raw;
  return { ...rest, tradeCount: trades.length, recentTrades: recent };
}

async function refresh(mode) {
  if (refreshing) return refreshing;
  refreshing = (async () => {
    const seed = mem.series ? { symbols: mem.series, errors: mem.errors } : readCache();
    const payload = await loadSeries({ mode, seed, log });
    mem = {
      series: payload.symbols,
      errors: payload.errors || {},
      fetchedAt: Date.now(),
      mode: payload.mode,
      fullFor: payload.mode === "full" ? lastCompletedSessionDate() : mem.fullFor,
    };
    log(`quotes ${payload.mode}, ${Object.keys(payload.symbols).length} names`);
  })().catch((e) => { log(e.message); }).finally(() => { refreshing = null; });
  return refreshing;
}

function ensureFresh() {
  const now = Date.now();
  const phase = marketPhase(now);
  const age = mem.fetchedAt ? now - mem.fetchedAt : Infinity;
  const session = lastCompletedSessionDate(now);
  if (!mem.series) return refresh(readCache()?.symbols ? "incremental" : "full");
  if (cashSessionComplete(now) && mem.fullFor !== session && age > 60e3) return refresh("full");
  if ((ACTIVE.has(phase.phase) || !cashSessionComplete(now)) && age > 30 * 60e3) return refresh("incremental");
  return null;
}

function candidates() {
  if (!mem.series) return { ready: false, reason: "Daily prices are still downloading." };
  const now = Date.now();
  const phase = marketPhase(now);
  try {
    return latestRead(mem.series, { today: phase.date, sessionComplete: cashSessionComplete(now) });
  } catch (e) {
    return { ready: false, reason: e.message };
  }
}

function payload() {
  const now = Date.now();
  const bt = publicBacktest(readBacktest());
  const quoteDates = mem.series?.QQQ || mem.series?.SPY || [];
  return {
    rules: RULES,
    capital: CAPITAL,
    universe: UNIVERSE,
    clocks: { ny: nyLabel(now), ist: istLabel(now) },
    market: marketPhase(now),
    quotes: {
      fetchedAt: mem.fetchedAt ? new Date(mem.fetchedAt).toISOString() : null,
      mode: mem.mode,
      asOf: quoteDates.length ? quoteDates[quoteDates.length - 1].date : null,
      names: mem.series ? Object.keys(mem.series).length : 0,
      errors: mem.errors,
      refreshing: !!refreshing,
    },
    candidates: candidates(),
    backtest: bt,
  };
}

function start() {
  if (timer) return;
  const cached = readCache();
  if (cached?.symbols) {
    mem.series = cached.symbols;
    mem.errors = cached.errors || {};
    mem.fetchedAt = cached.fetchedAt ? Date.parse(cached.fetchedAt) : 0;
    mem.mode = cached.mode || "cache";
  }
  ensureFresh();
  timer = setInterval(() => { try { ensureFresh(); } catch (e) { log(e.message); } }, 5 * 60e3);
  timer.unref?.();
  log("scheduler on");
}

module.exports = { start, payload, BACKTEST, ensureFresh };
