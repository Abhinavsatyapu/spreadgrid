// ============================================================
//  GEX  —  gex.js
//  Dealer gamma exposure for one underlying, from the Alpaca option chain.
//
//  Convention (the usual desk shorthand): customers are net long puts and short calls,
//  so dealers are long call gamma and short put gamma.
//    GEX per contract = gamma x open interest x 100 x S^2 x 1%      ($ of stock dealers trade per 1% move)
//    net GEX = calls - puts.  Positive: dealers buy dips / sell rips (dampens moves, choppy).
//                              Negative: dealers chase the move (trends, gaps).
//  Also returns the "gamma flip": the price where net GEX changes sign, and net GEX as a share of the
//  stock's average daily dollar volume, so names of different size can be compared.
//
//  NOT BACKTESTED: no historical open-interest data was available. It is shown and recorded so it can be
//  validated against live grid results; it only filters names when the user switches the GEX filter on.
// ============================================================
const nd = (x) => Math.exp(-0.5 * x * x) / Math.sqrt(2 * Math.PI);
function bsGamma(S, K, T, iv) {
  if (!(T > 0) || !(iv > 0) || !(S > 0)) return 0;
  const d1 = (Math.log(S / K) + 0.5 * iv * iv * T) / (iv * Math.sqrt(T));
  return nd(d1) / (S * iv * Math.sqrt(T));
}
const ymd = (ms) => new Date(ms).toISOString().slice(0, 10);

async function pages(fetchPage, max = 30) {
  const out = []; let token = null, n = 0;
  do { const j = await fetchPage(token); out.push(j); token = j?.next_page_token || null; } while (token && ++n < max);
  return out;
}

/**
 * @param alpaca  AlpacaAdapter (uses its _req, trading and data base URLs)
 * @param symbol  underlying, e.g. "TSLA"
 * @param spot    current price
 * @param adv     average daily dollar volume (optional, for the normalised reading)
 */
async function computeGex(alpaca, symbol, spot, { adv = null, maxDays = 45, now = Date.now() } = {}) {
  const feed = process.env.ALPACA_OPTIONS_FEED || "indicative";
  const lte = ymd(now + maxDays * 86400e3), gte = ymd(now);
  // contracts: open interest, strike, type, expiry
  const cps = await pages((tok) => alpaca._req(alpaca.trading,
    `/v2/options/contracts?underlying_symbols=${encodeURIComponent(symbol)}&status=active&expiration_date_gte=${gte}&expiration_date_lte=${lte}&limit=10000${tok ? "&page_token=" + encodeURIComponent(tok) : ""}`));
  const C = new Map();
  for (const j of cps) for (const c of j?.option_contracts || []) {
    const oi = parseFloat(c.open_interest || 0);
    if (oi > 0) C.set(c.symbol, { type: c.type, K: parseFloat(c.strike_price), exp: c.expiration_date, oi });
  }
  if (!C.size) return { ok: false, symbol, note: "No open interest found (no listed options, or data not available on this account)." };
  // snapshots: gamma and implied vol
  const sps = await pages((tok) => alpaca._req(alpaca.data,
    `/v1beta1/options/snapshots/${encodeURIComponent(symbol)}?feed=${feed}&limit=1000&expiration_date_gte=${gte}&expiration_date_lte=${lte}${tok ? "&page_token=" + encodeURIComponent(tok) : ""}`));
  const snap = {};
  for (const j of sps) Object.assign(snap, j?.snapshots || {});
  const legs = [];
  for (const [sym, c] of C) {
    const s = snap[sym]; const iv = s?.impliedVolatility; const T = Math.max(1 / 365, (Date.parse(c.exp + "T20:00:00Z") - now) / (365 * 86400e3));
    const g = s?.greeks?.gamma != null ? s.greeks.gamma : iv ? bsGamma(spot, c.K, T, iv) : null;
    if (g == null) continue;
    legs.push({ ...c, g, iv: iv || null, T, sign: c.type === "call" ? 1 : -1 });
  }
  if (!legs.length) return { ok: false, symbol, note: "Option greeks not available (check the options data feed on this account)." };
  const at = (S, useLive) => legs.reduce((a, l) => {
    const g = useLive ? l.g : l.iv ? bsGamma(S, l.K, l.T, l.iv) : 0;
    return a + l.sign * g * l.oi * 100 * S * S * 0.01;
  }, 0);
  let calls = 0, puts = 0;
  for (const l of legs) { const v = l.g * l.oi * 100 * spot * spot * 0.01; if (l.sign > 0) calls += v; else puts += v; }
  const net = calls - puts;
  // gamma flip: scan +/-15% around spot with Black-Scholes gamma at each price
  let flip = null; const grid = [];
  for (let k = -30; k <= 30; k++) { const S = spot * (1 + k * 0.005); grid.push([S, at(S, false)]); }
  let best = Infinity;
  for (let i = 1; i < grid.length; i++) {
    const [s0, v0] = grid[i - 1], [s1, v1] = grid[i];
    if (v0 === 0 || Math.sign(v0) !== Math.sign(v1)) {
      const x = v1 === v0 ? s0 : s0 + (s1 - s0) * (0 - v0) / (v1 - v0);
      if (Math.abs(x - spot) < best) { best = Math.abs(x - spot); flip = x; }
    }
  }
  return {
    ok: true, symbol, spot, net, calls, puts, legs: legs.length, feed,
    flip: flip ? +flip.toFixed(2) : null, flipPct: flip ? +((spot / flip - 1) * 100).toFixed(2) : null,
    advShare: adv ? +(net / adv).toFixed(4) : null,
    regime: net > 0 ? (flip && spot < flip ? "positive, but price is below the flip" : "positive") : "negative",
    asOf: new Date(now).toISOString(),
  };
}

module.exports = { computeGex, bsGamma };
