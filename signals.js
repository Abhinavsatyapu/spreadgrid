// ============================================================
//  SIGNALS  —  signals.js
//  1. Grid health: completed round trips per forced exit.
//     A round trip = inventory closed by the grid's own limit order (spread captured).
//     A forced exit = inventory closed at market (unwind, stop, end-of-day flatten).
//     Backtest (18 stocks, 2023): ~$0.30 per round trip, ~-$3 per forced exit, so the
//     grid needs roughly 10 round trips per exit to break even. Once there is enough
//     data, the break-even ratio is taken from this grid's own averages.
//  2. Earnings warning: Alpha Vantage calendar if ALPHAVANTAGE_API_KEY is set,
//     otherwise the public Nasdaq calendar (next 10 days).
// ============================================================
const https = require("https");

const DEFAULT_BREAKEVEN = 10;

function emptyTally() { return { rt: 0, rtPnl: 0, ex: 0, exPnl: 0 }; }

/** h = { rt, rtPnl, ex, exPnl } with rt/ex counted in steps. */
function healthSignal(h) {
  h = h || emptyTally();
  const rt = h.rt || 0, ex = h.ex || 0, net = (h.rtPnl || 0) + (h.exPnl || 0);
  const base = { rt: +rt.toFixed(1), ex: +ex.toFixed(1), rtPnl: +(h.rtPnl || 0).toFixed(2), exPnl: +(h.exPnl || 0).toFixed(2), net: +net.toFixed(2) };
  if (rt + ex < 10) return { ...base, level: "wait", ratio: null, breakeven: DEFAULT_BREAKEVEN, text: `Not enough trades yet (${(rt + ex).toFixed(0)} of 10 needed)` };
  const avgRt = rt ? h.rtPnl / rt : 0, avgEx = ex ? h.exPnl / ex : 0;
  let breakeven = DEFAULT_BREAKEVEN, own = false;
  if (rt >= 10 && ex >= 2 && avgRt > 0 && avgEx < 0) { breakeven = Math.min(40, Math.max(3, -avgEx / avgRt)); own = true; }
  const ratio = ex > 0 ? rt / ex : Infinity;
  let level;
  if (rt >= 20 && avgRt <= 0) level = "red";
  else if (ratio >= breakeven) level = "green";
  else if (ratio >= 0.6 * breakeven) level = "amber";
  else level = "red";
  const rTxt = ratio === Infinity ? `${rt.toFixed(0)} round trips, no forced exits` : `${ratio.toFixed(1)} round trips per forced exit`;
  const bTxt = `break-even ${breakeven.toFixed(1)}, ${own ? "from this grid's own averages" : "from the backtest"}`;
  const verdict = level === "green" ? "Keep on" : level === "amber" ? "Watch" : avgRt <= 0 && rt >= 20 ? "Round trips are not earning — turn off" : "Turn off";
  return { ...base, level, ratio: ratio === Infinity ? null : +ratio.toFixed(2), breakeven: +breakeven.toFixed(2), avgRt: +avgRt.toFixed(3), avgEx: +avgEx.toFixed(3),
           text: `${rTxt} (${bTxt}). ${verdict}.` };
}

/** Tally from recorded fill events (records.js rows) that carry kind/closedSteps/closedPnl. */
function tallyFromFills(rows) {
  const out = {};
  for (const r of rows) {
    const d = r.data || {}; if (!d.kind || d.kind === "open") continue;
    const t = (out[r.symbol] ||= { ...emptyTally(), days: new Set() });
    t.days.add(String(r.day));
    if (d.kind === "roundtrip") { t.rt += d.closedSteps || 0; t.rtPnl += d.closedPnl || 0; }
    else if (d.kind === "exit") { t.ex += d.closedSteps || 0; t.exPnl += d.closedPnl || 0; }
  }
  for (const k in out) out[k].days = out[k].days.size;
  return out;
}

// ---------------------------------------------------------------- earnings
function get(url, headers = {}) {
  return new Promise((resolve, reject) => {
    const req = https.get(url, { headers: { "User-Agent": "Mozilla/5.0 (GridDesk)", Accept: "application/json, text/csv, */*", ...headers }, timeout: 15000 }, (res) => {
      if (res.statusCode >= 300 && res.statusCode < 400 && res.headers.location) { res.resume(); return resolve(get(res.headers.location, headers)); }
      let b = ""; res.setEncoding("utf8"); res.on("data", (c) => (b += c));
      res.on("end", () => (res.statusCode === 200 ? resolve(b) : reject(new Error(`HTTP ${res.statusCode}`))));
    });
    req.on("timeout", () => req.destroy(new Error("timeout"))); req.on("error", reject);
  });
}
const nyDate = (ms = Date.now()) => new Date(ms).toLocaleDateString("en-CA", { timeZone: "America/New_York" });
const addDays = (ymd, n) => { const d = new Date(ymd + "T12:00:00Z"); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };
const isWeekday = (ymd) => { const w = new Date(ymd + "T12:00:00Z").getUTCDay(); return w >= 1 && w <= 5; };
const nextWeekday = (ymd) => { let d = addDays(ymd, 1); while (!isWeekday(d)) d = addDays(d, 1); return d; };
const prevWeekday = (ymd) => { let d = addDays(ymd, -1); while (!isWeekday(d)) d = addDays(d, -1); return d; };
const weekdaysBetween = (a, b) => { let n = 0, d = a; while (d < b) { d = addDays(d, 1); if (isWeekday(d)) n++; } return n; };

const cache = { map: null, ts: 0, source: null, error: null };
async function loadCalendar(log = () => {}) {
  if (cache.map && Date.now() - cache.ts < 6 * 3600e3) return cache;
  const map = {}; let source = null;
  const key = process.env.ALPHAVANTAGE_API_KEY;
  try {
    if (key) {
      const csv = await get(`https://www.alphavantage.co/query?function=EARNINGS_CALENDAR&horizon=3month&apikey=${encodeURIComponent(key)}`);
      const lines = csv.trim().split(/\r?\n/); const head = lines.shift().split(",");
      const iS = head.indexOf("symbol"), iD = head.indexOf("reportDate"), iT = head.indexOf("timeOfTheDay");
      if (iS < 0 || iD < 0) throw new Error(csv.slice(0, 120));
      for (const l of lines) {
        const c = l.split(","); const s = c[iS], d = c[iD];
        if (!s || !d) continue;
        const t = iT >= 0 ? c[c.length - 1] : "";
        (map[s] ||= []).push({ date: d, time: /pre/i.test(t) ? "pre" : /post/i.test(t) ? "post" : "unknown" });
      }
      source = "Alpha Vantage";
    } else {
      const today = nyDate();
      for (let i = 0; i < 14; i++) {
        const d = addDays(today, i); if (!isWeekday(d)) continue;
        const j = JSON.parse(await get(`https://api.nasdaq.com/api/calendar/earnings?date=${d}`));
        for (const r of j?.data?.rows || []) {
          const t = String(r.time || "");
          (map[String(r.symbol).toUpperCase()] ||= []).push({ date: d, time: /pre/i.test(t) ? "pre" : /after|post/i.test(t) ? "post" : "unknown" });
        }
      }
      source = "Nasdaq";
    }
    Object.assign(cache, { map, ts: Date.now(), source, error: null });
    log(`[EARNINGS] calendar loaded from ${source}: ${Object.keys(map).length} symbols`, "info");
  } catch (e) {
    cache.error = e.message; cache.ts = Date.now() - 5 * 3600e3;   // retry in ~1 h
    if (!cache.map) cache.map = {};
    log(`[EARNINGS] calendar unavailable: ${e.message}`, "warn");
  }
  return cache;
}

/** Earnings warning for one symbol relative to today's New York date. */
function earningsStatus(sym, cal, today = nyDate()) {
  if (!cal?.map) return { level: "unknown", text: "Earnings calendar not loaded" };
  const s = String(sym).toUpperCase().replace("/", ".");
  const risk = (e) => (e.time === "pre" ? [e.date] : e.time === "post" ? [nextWeekday(e.date)] : [e.date, nextWeekday(e.date)]);
  const ev = (cal.map[s] || []).filter((e) => risk(e).some((d) => d >= today) || e.date === today).sort((a, b) => a.date.localeCompare(b.date))[0];
  if (!ev) return { level: cal.error && !Object.keys(cal.map).length ? "unknown" : "none", text: cal.error && !Object.keys(cal.map).length ? "Earnings calendar unavailable" : "No earnings in the next few weeks", source: cal.source };
  // the day the stock reacts: same day for before-open, next trading day for after-close
  const when = ev.time === "pre" ? "before the open" : ev.time === "post" ? "after the close" : "time not given";
  const base = { date: ev.date, time: ev.time, source: cal.source };
  const riskDays = risk(ev);
  if (riskDays.includes(today)) return { ...base, level: "red", text: `Earnings reaction day (${ev.date}, ${when}). Turn this grid off today.` };
  if (ev.time === "post" && ev.date === today) return { ...base, level: "amber", text: `Reports today after the close. Grid is flat by then; turn it off for tomorrow.` };
  const n = weekdaysBetween(today, riskDays[0]);
  if (n <= 3) return { ...base, level: "amber", text: `Earnings ${ev.date} (${when}) — ${n} trading day${n === 1 ? "" : "s"} away. Plan to turn off on ${riskDays[0]}.` };
  return { ...base, level: "none", text: `Next earnings ${ev.date} (${when}).` };
}

module.exports = { healthSignal, tallyFromFills, emptyTally, loadCalendar, earningsStatus, nyDate, DEFAULT_BREAKEVEN };
