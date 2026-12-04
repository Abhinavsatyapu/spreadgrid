// ============================================================
//  YAHOO FEED  —  yahoo-feed.js
//  Free US equity bars and last prices. No API key.
//  Same source Stat Arb uses via yfinance: the public Yahoo chart endpoint.
//  1-minute history is about 7 days; 5-minute history is about 60 days.
// ============================================================
const https = require("https");

function getJson(url, timeout = 12000) {
  return new Promise((resolve, reject) => {
    const req = https.get(url, {
      headers: { "User-Agent": "Mozilla/5.0 (GridDesk paper)", Accept: "application/json" },
      timeout,
    }, (res) => {
      if (res.statusCode >= 300 && res.statusCode < 400 && res.headers.location) {
        res.resume();
        return resolve(getJson(res.headers.location, timeout));
      }
      let b = "";
      res.setEncoding("utf8");
      res.on("data", (c) => (b += c));
      res.on("end", () => {
        if (res.statusCode !== 200) return reject(new Error(`Yahoo HTTP ${res.statusCode}`));
        try { resolve(JSON.parse(b)); } catch (e) { reject(e); }
      });
    });
    req.on("timeout", () => req.destroy(new Error("Yahoo timeout")));
    req.on("error", reject);
  });
}

function chartUrl(symbol, interval, range) {
  const q = new URLSearchParams({ interval, range, includePrePost: "false", events: "div,splits" });
  return `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(symbol)}?${q}`;
}

/** @returns [[tsMs, o, h, l, c, v], ...] */
async function yahooBars(symbol, { interval = "1m", range = "5d", timeout } = {}) {
  const j = await getJson(chartUrl(symbol, interval, range), timeout);
  const res = j?.chart?.result?.[0];
  if (!res) throw new Error(j?.chart?.error?.description || `no Yahoo data for ${symbol}`);
  const ts = res.timestamp || [];
  const q = res.indicators?.quote?.[0] || {};
  const out = [];
  for (let i = 0; i < ts.length; i++) {
    const c = q.close?.[i];
    if (c == null || !(c > 0)) continue;
    out.push([ts[i] * 1000, q.open?.[i] ?? c, q.high?.[i] ?? c, q.low?.[i] ?? c, c, q.volume?.[i] || 0]);
  }
  if (!out.length) throw new Error(`Yahoo returned no bars for ${symbol}`);
  return out;
}

async function yahooQuote(symbol) {
  const bars = await yahooBars(symbol, { interval: "1m", range: "1d" });
  const last = bars[bars.length - 1];
  return { symbol, last: last[4], timestamp: last[0], bar: last };
}

module.exports = { yahooBars, yahooQuote, chartUrl };
