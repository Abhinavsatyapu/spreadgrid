// Daily bars for the pullback book. Yahoo chart history, cached under data/.
// The cache is local only (data/ is gitignored). Render's disk is ephemeral,
// so a fresh process downloads again; the stored backtest JSON does not.
const fs = require("fs");
const path = require("path");
const { yahooDaily } = require("./yahoo-feed");
const { marketPhase } = require("./market-clock");
const { UNIVERSE, previousWeekday } = require("./pullback-squeeze");

const CACHE = path.join(__dirname, "data", "pullback-daily.json");

function cashSessionComplete(now = Date.now()) {
  const m = marketPhase(now);
  if (m.weekday === "Sat" || m.weekday === "Sun") return true;
  return m.minutes >= 16 * 60;
}

/** Last NYSE session that has already closed. Holidays are not on the clock. */
function lastCompletedSessionDate(now = Date.now()) {
  const m = marketPhase(now);
  if (m.weekday === "Sat" || m.weekday === "Sun" || m.minutes < 16 * 60) return previousWeekday(m.date);
  return m.date;
}

function mergeBars(prev, next) {
  const map = new Map();
  for (const b of prev || []) map.set(b.date, b);
  for (const b of next || []) map.set(b.date, b);
  return [...map.values()].sort((a, b) => a.date < b.date ? -1 : 1);
}

async function mapPool(items, n, fn) {
  const ret = new Array(items.length);
  let i = 0;
  async function worker() {
    while (i < items.length) {
      const k = i++;
      ret[k] = await fn(items[k], k);
    }
  }
  await Promise.all(Array.from({ length: Math.min(n, items.length) }, worker));
  return ret;
}

async function fetchOne(symbol, { period1 = 0 } = {}) {
  let lastErr;
  for (let attempt = 1; attempt <= 3; attempt++) {
    try { return await yahooDaily(symbol, { period1 }); }
    catch (e) {
      lastErr = e;
      await new Promise((r) => setTimeout(r, 400 * attempt));
    }
  }
  throw lastErr;
}

function readCache() {
  try { return JSON.parse(fs.readFileSync(CACHE, "utf8")); }
  catch (_) { return null; }
}

function writeCache(payload) {
  fs.mkdirSync(path.dirname(CACHE), { recursive: true });
  fs.writeFileSync(CACHE, JSON.stringify(payload));
}

/**
 * @param {"full"|"incremental"|"auto"} mode
 * full pulls every name from the start of Yahoo history.
 * incremental pulls about 45 days and overlays a cache or an in-memory book.
 */
async function loadSeries({ mode = "auto", symbols = UNIVERSE, concurrency = 4, log = () => {}, seed = null } = {}) {
  const cached = seed || readCache();
  const have = cached?.symbols || {};
  const useIncremental = mode === "incremental" || (mode === "auto" && Object.keys(have).length > 0);
  const period1 = useIncremental ? Math.floor(Date.now() / 1000) - 45 * 86400 : 0;
  const errors = { ...(cached?.errors || {}) };
  let done = 0;
  const fetched = await mapPool(symbols, concurrency, async (symbol) => {
    try {
      const bars = await fetchOne(symbol, { period1: have[symbol] ? period1 : 0 });
      errors[symbol] = undefined;
      done++;
      if (done % 10 === 0 || done === symbols.length) log(`${done}/${symbols.length} ${symbol}`);
      return [symbol, have[symbol] ? mergeBars(have[symbol], bars) : bars];
    } catch (e) {
      errors[symbol] = e.message;
      done++;
      log(`${symbol} failed: ${e.message}`);
      return [symbol, have[symbol] || null];
    }
  });
  const symbolsOut = {};
  for (const [symbol, bars] of fetched) if (bars?.length) symbolsOut[symbol] = bars;
  for (const [symbol, bars] of Object.entries(have)) if (!symbolsOut[symbol] && bars?.length) symbolsOut[symbol] = bars;
  const cleanErrors = {};
  for (const [k, v] of Object.entries(errors)) if (v && !symbolsOut[k]) cleanErrors[k] = v;
  const payload = {
    fetchedAt: new Date().toISOString(),
    mode: useIncremental ? "incremental" : "full",
    symbols: symbolsOut,
    errors: cleanErrors,
  };
  try { writeCache(payload); } catch (e) { log(`cache write failed: ${e.message}`); }
  return payload;
}

module.exports = { CACHE, cashSessionComplete, lastCompletedSessionDate, loadSeries, readCache, mergeBars };
