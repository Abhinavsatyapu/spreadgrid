// ============================================================
//  OPTIONS MARKET-MAKING DESK  —  omm.js
//  Earn the options bid-ask spread, hedge direction with futures.
//  Live data: Deribit public API (BTC / ETH options + perpetual & dated futures, no keys needed),
//  or Alpaca (US stock options; hedge with shares — US single-stock futures don't exist) when keys are set.
//
//  Rules come from the analysis (backtest/…/optmm_bt.py on MU): holding one delta-hedged option swings
//  about ±$420–610 a day per contract; hedging every 5–30 minutes was the best trade-off; the spread captured
//  has to beat fees + that risk, so only options whose spread clears the hurdle are quoted.
// ============================================================
const https = require("https");

const RULES = {
  // which options to quote
  minDays: 2, maxDays: 35,               // expiries 2–35 days out
  minAbsDelta: 0.10, maxAbsDelta: 0.60,  // skip deep in/out of the money
  maxStrikes: 60,                        // per snapshot, closest to the money first
  // pricing and edge
  minEdgeFrac: 0.25,                     // our edge per side >= 25% of the market spread …
  minEdgeTicks: 1,                       // … and at least 1 tick above fees
  maxMidVsMarkFrac: 0.5,                 // skip if market mid is more than half a spread from fair (stale / moving)
  // inventory skew (greeks)
  vegaSkew: 0.5,                         // at the vega limit, shift quotes by half the market spread
  // risk limits (per $100k of capital; scaled on the page)
  limits: { deltaBand: 0.10, gamma: 0.02, vega: 1500, theta: 1500, dayLoss: 2000 },
  // futures hedge
  hedgeEveryMin: 5, hedgeForceMin: 30, hedgeBandFrac: 1.0, urgentBandMult: 3,
};

const N = (x) => 0.5 * (1 + erf(x / Math.SQRT2));
const n = (x) => Math.exp(-0.5 * x * x) / Math.sqrt(2 * Math.PI);
function erf(x) { const s = Math.sign(x); x = Math.abs(x); const t = 1 / (1 + 0.3275911 * x);
  const y = 1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-x * x); return s * y; }

/** Black-76 on the forward F (futures price for that expiry). Greeks per 1 unit of underlying, in USD. */
function black76(F, K, T, iv, call, r = 0) {
  if (!(T > 0) || !(iv > 0)) { const intr = Math.max(0, call ? F - K : K - F); return { price: intr, delta: call ? (F > K ? 1 : 0) : (F < K ? -1 : 0), gamma: 0, vega: 0, theta: 0 }; }
  const sq = iv * Math.sqrt(T), d1 = (Math.log(F / K) + 0.5 * iv * iv * T) / sq, d2 = d1 - sq, df = Math.exp(-r * T);
  const price = call ? df * (F * N(d1) - K * N(d2)) : df * (K * N(-d2) - F * N(-d1));
  return { price, delta: call ? df * N(d1) : df * (N(d1) - 1), gamma: df * n(d1) / (F * sq),
           vega: df * F * n(d1) * Math.sqrt(T) / 100,                      // per 1 vol point
           theta: -(df * F * n(d1) * iv) / (2 * Math.sqrt(T)) / 365 };      // per calendar day
}

function get(url, headers = {}) {
  return new Promise((resolve, reject) => {
    const req = https.get(url, { headers: { "User-Agent": "GridDesk/1.0", Accept: "application/json", ...headers }, timeout: 10000 }, (res) => {
      let b = ""; res.setEncoding("utf8"); res.on("data", (c) => (b += c));
      res.on("end", () => { if (res.statusCode !== 200) return reject(new Error(`HTTP ${res.statusCode} ${b.slice(0, 120)}`)); try { resolve(JSON.parse(b)); } catch (e) { reject(e); } });
    });
    req.on("timeout", () => req.destroy(new Error("timeout"))); req.on("error", reject);
  });
}
const MON = { JAN: 0, FEB: 1, MAR: 2, APR: 3, MAY: 4, JUN: 5, JUL: 6, AUG: 7, SEP: 8, OCT: 9, NOV: 10, DEC: 11 };
function deribitExpiry(code) {            // "5DEC26" -> 08:00 UTC that day
  const m = /^(\d{1,2})([A-Z]{3})(\d{2})$/.exec(code); if (!m) return null;
  return Date.UTC(2000 + +m[3], MON[m[2]], +m[1], 8, 0, 0);
}
const roundTick = (x, tick, dir) => (dir < 0 ? Math.floor(x / tick + 1e-9) : dir > 0 ? Math.ceil(x / tick - 1e-9) : Math.round(x / tick)) * tick;

// ---------------------------------------------------------------- quote engine (venue-neutral)
/**
 * o: { name, expiryMs, strike, call, bid, ask, mark, iv (decimal), F (forward), tick, mult, feeSide (USD per contract per side) }
 * all prices in USD per 1 unit of underlying; mult = units per contract.
 */
function quoteOption(o, now, rvDaily) {
  const T = (o.expiryMs - now) / (365 * 86400e3), days = T * 365;
  const g = black76(o.F, o.strike, T, o.iv, o.call);
  const mult = o.mult, spread = o.bid != null && o.ask != null ? o.ask - o.bid : null;
  const mid = spread != null ? (o.bid + o.ask) / 2 : null, fair = o.mark ?? g.price;
  const feeU = o.feeSide / mult;                                          // fee per unit of underlying, per side
  const out = { name: o.name, expiryMs: o.expiryMs, days: +days.toFixed(2), strike: o.strike, call: o.call,
    bid: o.bid, ask: o.ask, mid, mark: fair, iv: o.iv, mult, tick: o.tick, F: o.F, last: o.last ?? null, lastTs: o.lastTs ?? null, vol24: o.vol24 ?? null,
    delta: g.delta * mult, gamma: g.gamma * mult, vega: g.vega * mult, theta: g.theta * mult,   // per contract
    spreadUsd: spread != null ? spread * mult : null, feeUsd: o.feeSide * 2 };
  // daily risk of holding 1 contract delta-hedged: gamma P&L ½Γ(ΔS² − σ²S²) has st.dev ≈ ½·|Γ|·S²·σd²·√2
  out.riskDay = 0.5 * Math.abs(g.gamma * mult) * o.F * o.F * rvDaily * rvDaily * Math.SQRT2;
  const why = [];
  if (days < RULES.minDays || days > RULES.maxDays) why.push(`expiry ${days.toFixed(1)} days (quote ${RULES.minDays}–${RULES.maxDays})`);
  if (Math.abs(g.delta) < RULES.minAbsDelta || Math.abs(g.delta) > RULES.maxAbsDelta) why.push(`delta ${g.delta.toFixed(2)} outside ±${RULES.minAbsDelta}–${RULES.maxAbsDelta}`);
  if (spread == null) why.push("no two-sided market");
  if (why.length) return { ...out, quote: { ok: false, why: why.join("; ") } };
  const edge = Math.max(RULES.minEdgeFrac * spread, feeU + RULES.minEdgeTicks * o.tick);   // per unit, per side
  if (Math.abs(mid - fair) > RULES.maxMidVsMarkFrac * spread) return { ...out, quote: { ok: false, why: `market mid ${(mid - fair >= 0 ? "+" : "")}${((mid - fair) * mult).toFixed(2)} from fair: stale or moving` } };
  // improve the best price by one tick if the edge is still there; otherwise join at fair ∓ edge if inside the market
  let qb = roundTick(Math.min(o.bid + o.tick, fair - edge), o.tick, -1), qa = roundTick(Math.max(o.ask - o.tick, fair + edge), o.tick, 1);
  const bidOk = qb > 0 && fair - qb >= edge - 1e-12 && qb >= o.bid - 1e-12;
  const askOk = qa > 0 && qa - fair >= edge - 1e-12 && qa <= o.ask + 1e-12;
  if (!bidOk && !askOk) return { ...out, quote: { ok: false, why: `spread ${(spread * mult).toFixed(2)} too tight: fees ${(feeU * 2 * mult).toFixed(2)} + edge leave no room` } };
  const edgeRt = ((bidOk ? fair - qb : 0) + (askOk ? qa - fair : 0)) * mult - (bidOk && askOk ? o.feeSide * 2 : o.feeSide);
  return { ...out, quote: { ok: true, bid: bidOk ? +qb.toFixed(8) : null, ask: askOk ? +qa.toFixed(8) : null, edgeSide: +(edge * mult).toFixed(2),
    edgeRt: +edgeRt.toFixed(2), rtNeeded: edgeRt > 0 ? +(out.riskDay * 2 / Math.sqrt(252) / edgeRt + 0).toFixed(2) : null,
    why: bidOk && askOk ? "two-sided" : bidOk ? "bid only (offer has no edge)" : "offer only (bid has no edge)" } };
}

// ---------------------------------------------------------------- venues
const DERIBIT = "https://www.deribit.com/api/v2/public";
// BTC / ETH: inverse options (priced in coin, 1 coin per contract) hedged with the inverse perpetual.
// SOL: linear USDC options (priced in USDC) hedged with the linear SOL_USDC perpetual.
const CRYPTO = {
  BTC: { currency: "BTC", prefix: "BTC-", linear: false, index: "btc_usd", perp: "BTC-PERPETUAL" },
  ETH: { currency: "ETH", prefix: "ETH-", linear: false, index: "eth_usd", perp: "ETH-PERPETUAL" },
  SOL: { currency: "USDC", prefix: "SOL_USDC-", linear: true, index: "sol_usdc", perp: "SOL_USDC-PERPETUAL" },
};
function tickFor(meta, price) {
  let t = meta?.tick_size || 0.0001;
  for (const s of meta?.tick_size_steps || []) if (price >= s.above_price) t = s.tick_size;
  return t;
}
const strikeOf = (s) => +String(s).replace("d", ".");

class OptionsDesk {
  constructor({ log = () => {}, alpaca = null } = {}) { this.log = log; this.alpacaFactory = alpaca; this.cache = {}; this.health = { ok: null, at: null, venue: null, error: null, options: 0 }; }

  async _rv(key, fetchCloses, perYear) {   // realised vol from 1-minute closes; cached 60 s (crypto) / 10 min (US: saves Alpaca calls)
    const c = this.cache["rv:" + key];
    if (c && Date.now() - c.ts < (key.startsWith("alpaca:") ? 600e3 : 60e3)) return c.v;
    const closes = await fetchCloses();
    const lr = []; for (let i = 1; i < closes.length; i++) if (closes[i] > 0 && closes[i - 1] > 0) lr.push(Math.log(closes[i] / closes[i - 1]));
    const sd = (a) => { if (a.length < 5) return null; const m = a.reduce((x, y) => x + y, 0) / a.length; return Math.sqrt(a.reduce((x, y) => x + (y - m) ** 2, 0) / (a.length - 1)); };
    const k = Math.sqrt(perYear);
    const v = { h1: sd(lr.slice(-60)) != null ? sd(lr.slice(-60)) * k : null, h24: sd(lr) != null ? sd(lr) * k : null };
    this.cache["rv:" + key] = { ts: Date.now(), v }; return v;
  }
  async _meta(currency, kind) {            // instrument specs (contract size, ticks, fees), cached 1 h
    const k = `meta:${currency}:${kind}`, c = this.cache[k];
    if (c && Date.now() - c.ts < 3600e3) return c.v;
    const j = await get(`${DERIBIT}/get_instruments?currency=${currency}&kind=${kind}&expired=false`);
    const v = Object.fromEntries((j.result || []).map((x) => [x.instrument_name, x]));
    this.cache[k] = { ts: Date.now(), v }; return v;
  }

  async deribit(sym = "BTC", mock = null, feeBps = null) {
    const C = CRYPTO[sym]; if (!C) throw new Error(`Crypto options: BTC, ETH or SOL (got ${sym}).`);
    const now = Date.now();
    const [opts, futs, idx, metaO, metaF] = mock ? [mock.options, mock.futures, mock.index, mock.metaO, mock.metaF] : await Promise.all([
      get(`${DERIBIT}/get_book_summary_by_currency?currency=${C.currency}&kind=option`).then((j) => j.result),
      get(`${DERIBIT}/get_book_summary_by_currency?currency=${C.currency}&kind=future`).then((j) => j.result),
      get(`${DERIBIT}/get_index_price?index_name=${C.index}`).then((j) => j.result.index_price),
      this._meta(C.currency, "option"), this._meta(C.currency, "future")]);
    const rv = mock ? mock.rv : await this._rv(`deribit:${sym}`, async () => {
      const j = await get(`${DERIBIT}/get_tradingview_chart_data?instrument_name=${C.perp}&start_timestamp=${now - 24 * 3600e3}&end_timestamp=${now}&resolution=1`);
      return j.result?.close || [];
    }, 525600);
    const rvDaily = (rv.h24 || rv.h1 || 0.5) / Math.sqrt(365);
    const rows = [];
    for (const s of opts) {
      if (!s.instrument_name.startsWith(C.prefix)) continue;
      const p = s.instrument_name.split("-");                       // BTC-26DEC26-100000-C · SOL_USDC-26DEC26-150-C
      const expiryMs = deribitExpiry(p[1]); if (!expiryMs || expiryMs <= now) continue;
      const meta = metaO[s.instrument_name] || {}, mult = meta.contract_size || 1;
      const strike = strikeOf(p[2]), call = p[3] === "C", F = s.underlying_price || idx;
      const toUsd = (x) => (x == null || x === 0 ? null : C.linear ? x : x * idx);       // inverse options are quoted in coin
      const markNative = s.mark_price, tick = tickFor(meta, markNative || 0);
      const comm = feeBps != null ? feeBps / 1e4 : (meta.maker_commission ?? 0.0003);       // fraction of the underlying (tier override)
      const premUsd = toUsd(markNative) || 0;
      const feeSide = Math.min(comm * idx, 0.125 * premUsd) * mult;                         // USD per contract per side
      rows.push({ name: s.instrument_name, expiryMs, strike, call, bid: toUsd(s.bid_price), ask: toUsd(s.ask_price), mark: toUsd(markNative),
                  iv: (s.mark_iv || 0) / 100, F, tick: C.linear ? tick : tick * idx, mult, feeSide, oi: s.open_interest,
                  last: toUsd(s.last), lastTs: null, vol24: s.volume ?? null });
    }
    const hedges = futs.filter((f) => f.instrument_name.startsWith(C.linear ? "SOL_USDC-" : C.prefix)).map((f) => {
      const m = metaF[f.instrument_name] || {};
      return { name: f.instrument_name, mark: f.mark_price, bid: f.bid_price, ask: f.ask_price,
        expiryMs: /PERPETUAL$/.test(f.instrument_name) ? null : deribitExpiry(f.instrument_name.split("-")[1]),
        basisPct: f.mark_price && idx ? (f.mark_price / idx - 1) * 100 : null, funding8h: f.funding_8h ?? null,
        contractSize: m.contract_size || (C.linear ? 0.1 : 10), minTrade: m.min_trade_amount || null, linear: C.linear,
        unit: C.linear ? sym : "USD" };
    }).sort((a, b) => (a.expiryMs ?? 0) - (b.expiryMs ?? 0));
    const perp = hedges.find((h) => h.name === C.perp) || hedges[0];
    return this._assemble({ venue: "deribit", symbol: sym, unitName: sym,
      contractNote: C.linear ? `Linear USDC options; 1 contract = ${rows[0]?.mult ?? 1} ${sym}, priced and settled in USDC` : `Inverse options; 1 contract = 1 ${sym}, priced in ${sym}, min 0.1`,
      spot: idx, hedgeName: perp?.name, hedgePrice: perp?.mark, hedges, perp,
      hedgeUnit: C.linear ? `${sym} on ${C.perp} (linear, amount in ${sym})` : `USD on ${C.perp} (inverse, amount in USD, $10 per contract)`,
      rv, rvDaily, rows, now,
      feeNote: "Fees are read from Deribit's instrument specs: options pay a % of the underlying per side, capped at 12.5% of the option price. Perpetual maker fees are near zero; taker fees apply when you hedge at market." });
  }

  async alpaca(symbol = "MU") {
    if (!this.alpacaFactory) throw new Error("US stock options need Alpaca keys: add ALPACA_KEY_ID and ALPACA_SECRET_KEY on Render.");
    const ex = this.alpacaFactory(), now = Date.now();
    const spot = (await ex.fetchTicker(symbol)).last;
    const feed = process.env.ALPACA_OPTIONS_FEED || "indicative";
    const lte = new Date(now + RULES.maxDays * 86400e3).toISOString().slice(0, 10), gte = new Date(now).toISOString().slice(0, 10);
    const snaps = {}; let tok = null, pages = 0;
    do {
      const j = await ex._req(ex.data, `/v1beta1/options/snapshots/${symbol}?feed=${feed}&limit=1000&expiration_date_gte=${gte}&expiration_date_lte=${lte}${tok ? "&page_token=" + encodeURIComponent(tok) : ""}`);
      Object.assign(snaps, j.snapshots || {}); tok = j.next_page_token; pages++;
    } while (tok && pages < 10);
    const rv = await this._rv(`alpaca:${symbol}`, async () => (await ex.fetchOHLCV(symbol, "1m", now - 3 * 86400e3, 1000)).map((b) => b[4]), 252 * 390);
    const rows = [];
    for (const [occ, s] of Object.entries(snaps)) {
      const m = /^([A-Z.]+)(\d{2})(\d{2})(\d{2})([CP])(\d{8})$/.exec(occ); if (!m) continue;
      const expiryMs = Date.UTC(2000 + +m[2], +m[3] - 1, +m[4], 21, 0, 0), strike = +m[6] / 1000, q = s.latestQuote || {};
      const bid = q.bp || null, ask = q.ap || null, iv = s.impliedVolatility || null; if (!iv) continue;
      const T = (expiryMs - now) / (365 * 86400e3), mark = bid && ask ? (bid + ask) / 2 : black76(spot, strike, T, iv, m[5] === "C").price;
      const t = feed === "opra" ? (s.latestTrade || {}) : {};   // indicative-feed trades are 15 min late: never use them for fills
      rows.push({ name: occ, expiryMs, strike, call: m[5] === "C", bid, ask, mark, iv, F: spot, tick: (mark < 3 ? 0.01 : 0.05), mult: 100, feeSide: 0.03,
                  last: t.p ?? null, lastTs: t.t ? Date.parse(t.t) : null });
    }
    const rvDaily = (rv.h24 || rv.h1 || 0.5) / Math.sqrt(252);
    return this._assemble({ venue: "alpaca", symbol, unitName: "shares", contractNote: "1 option = 100 shares",
      spot, hedgeName: `${symbol} shares`, hedgePrice: spot, hedgeUnit: "shares (no US single-stock futures exist)",
      hedges: [{ name: `${symbol} shares`, mark: spot, bid: null, ask: null, expiryMs: null, basisPct: 0, contractSize: 1, linear: true, unit: "shares" }],
      perp: { name: `${symbol} shares`, mark: spot, contractSize: 1, linear: true, unit: "shares" }, rv, rvDaily, rows, now,
      feed, feeNote: "Options: ~$0.03 per contract regulatory fees; stock commission-free on Alpaca." + (feed === "opra" ? "" : " Free indicative feed: quotes are approximations of OPRA and trades are 15 minutes late. Set ALPACA_OPTIONS_FEED=opra (Algo Trader Plus) for real quotes.") });
  }

  _assemble(d) {
    const { rows, now, rvDaily } = d;
    const quoted = rows.map((o) => quoteOption(o, now, rvDaily));
    // closest-to-the-money first within each expiry; keep the window small
    const exps = [...new Set(quoted.map((q) => q.expiryMs))].sort((a, b) => a - b);
    const inRange = quoted.filter((q) => q.days >= 0.2 && q.days <= RULES.maxDays + 30);
    const pick = inRange.sort((a, b) => a.expiryMs - b.expiryMs || Math.abs(a.strike - d.spot) - Math.abs(b.strike - d.spot));
    const byExp = {}; for (const q of pick) (byExp[q.expiryMs] ||= []).push(q);
    const options = Object.values(byExp).flatMap((list) => list.slice(0, RULES.maxStrikes)).sort((a, b) => a.expiryMs - b.expiryMs || a.strike - b.strike || (a.call ? -1 : 1));
    // ATM IV of the nearest quotable expiry
    const near = options.filter((q) => q.days >= RULES.minDays).sort((a, b) => a.expiryMs - b.expiryMs || Math.abs(a.strike - d.spot) - Math.abs(b.strike - d.spot))[0];
    const atmIv = near ? near.iv : null, rv = d.rv.h24 ?? d.rv.h1;
    const ok = options.filter((q) => q.quote?.ok);
    this.health = { ok: true, at: new Date(now).toISOString(), venue: d.venue, symbol: d.symbol, options: rows.length, quotable: ok.length, error: null };
    return { ...d, rows: undefined, ts: now, atmIv, ivMinusRv: atmIv != null && rv != null ? atmIv - rv : null, expiries: exps.filter((e) => (e - now) / 86400e3 <= RULES.maxDays + 30),
      options, quotable: ok.length, rules: RULES };
  }

  async snapshot(venue, symbol, { mock = null, feeBps = null } = {}) {
    const key = `${venue}:${symbol}:${feeBps ?? ""}`, c = this.cache[key];
    if (c && Date.now() - c.ts < 4000) return c.data;
    try {
      const data = venue === "alpaca" ? await this.alpaca(symbol) : await this.deribit(symbol, mock, feeBps);
      this.cache[key] = { ts: Date.now(), data }; return data;
    } catch (e) { this.health = { ...this.health, ok: false, error: e.message, at: new Date().toISOString() }; throw e; }
  }
}

module.exports = { OptionsDesk, quoteOption, black76, RULES, deribitExpiry, CRYPTO };
