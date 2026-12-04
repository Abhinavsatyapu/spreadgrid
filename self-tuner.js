// ============================================================
//  SELF-TUNER  —  self-tuner.js
//  Per-ticker, per-regime parameter selection by walk-forward replay.
//
//  Every `reoptEvery` sessions (stocks) / days (crypto):
//    1. pull the last `lookback` sessions of 1-minute bars for THIS ticker
//    2. replay the InventoryEngine quoting logic bar-by-bar with each
//       candidate parameter set (spacing width, inventory cap, skew)
//    3. pick the best set — or decide to SIT OUT if no set had an edge
//       (total PnL <= 0 or consistency t-stat <= minT)
//
//  The replay uses the same computeParams() and buildQuotes() as the live
//  engine, a conservative fill model (price must trade THROUGH the limit by
//  one tick), maker/taker fees, 1-tick slippage on market orders, and the same
//  session rules (warm-up, reduce-only, flatten) when `session` is true.
// ============================================================
const { computeParams, buildQuotes, roundTo, DEFAULTS } = require("./inventory-engine");

const DEFAULT_GRID = [];
for (const kSpacing of [0.75, 1.25, 2.0, 3.0])
  for (const capSteps of [3, 6])
    for (const skew of [1, 3])
      DEFAULT_GRID.push({ kSpacing, capSteps, capStepsTrend: Math.max(2, Math.floor(capSteps / 2)), skew });

/** Split [ts,o,h,l,c,v] bars into sessions: a gap > gapMin minutes (stocks) or a UTC day (crypto). */
function splitSessions(bars, { session = true, gapMin = 30 } = {}) {
  const out = []; let cur = [];
  for (let i = 0; i < bars.length; i++) {
    const b = bars[i], p = bars[i - 1];
    const brk = p && (session ? b[0] - p[0] > gapMin * 60e3
                              : new Date(b[0]).getUTCDate() !== new Date(p[0]).getUTCDate());
    if (brk && cur.length) { out.push(cur); cur = []; }
    cur.push(b);
  }
  if (cur.length) out.push(cur);
  return out;
}

/** Replay one parameter set over consecutive sessions. Returns daily PnL array. */
function replay(sessions, opts, market, { session = true, warm = [] } = {}) {
  const o = { ...DEFAULTS, ...opts };
  const tick = market.tickSize, step = o.wholeUnits ? 1 : market.stepSize, ft = tick;  // trade-through 1 tick
  const slip = tick;
  let hist = warm.map((b) => b[4]), htimes = warm.map((b) => b[0]);
  const daily = [];
  for (const bars of sessions) {
    let q = 0, cash = 0, avg = 0, anchor = null, lastBuy = null, lastSell = null, orders = [];
    let p = null, flatSince = 0, lastUnwind = -1e9;
    let stopped = false; const fills = { buy: [], sell: [] }, block = { buy: -1, sell: -1 }; let pull = -1;
    const n = bars.length, sfills = [];
    const fill = (side, px, qty, taker) => {
      if (taker) px += side === "buy" ? slip : -slip;
      sfills.push([curK, side === "buy" ? 1 : -1, px]);
      const fee = px * qty * (taker ? o.takerFee : o.makerFee);
      const sg = side === "buy" ? 1 : -1, q0 = q, q1 = q + sg * qty;
      if (q0 === 0 || Math.sign(q0) === sg) avg = (avg * Math.abs(q0) + px * qty) / Math.abs(q1);
      else if (Math.sign(q1) !== Math.sign(q0) && Math.abs(q1) > 1e-12) avg = px;
      if (Math.abs(q1) < 1e-12) avg = 0;
      q = q1; cash -= sg * px * qty + fee;
      if (o._log) o._log.push([o._log.length, side, +px.toFixed(2), +qty.toFixed(3), taker, p ? p.spacing : null]);
      if (!taker) { if (sg > 0) lastBuy = px; else lastSell = px; fills[side].push(curK); }
    };
    let curK = 0;
    for (let k = 0; k < n; k++) {
      curK = k;
      const [ts, , hi, lo, c] = bars[k];
      // fills against resting orders
      if (orders.length) {
        const keep = []; let lastFill = null;
        for (const od of orders) {
          if ((od.side === "buy" && lo <= od.price - ft) || (od.side === "sell" && hi >= od.price + ft)) {
            fill(od.side, od.price, od.qty, false); lastFill = od.price;
          } else keep.push(od);
        }
        orders = keep; if (lastFill != null) anchor = lastFill;
      }
      hist.push(c); htimes.push(ts);
      if (hist.length > 400) { hist = hist.slice(-400); htimes = htimes.slice(-400); }
      if (!p || k % o.retuneEveryMin === 0) {
        if (hist.length > 31) {
          p = computeParams({ closes: hist, times: htimes, price: c, tickSize: tick, stepSize: step,
            minQty: market.minQty || 0, minNotional: market.minNotional || 0, o: { ...o, trendWinMin: Math.min(o.trendWinMin, Math.max(k, 1)) } });
          if (k < 30) p.tstat = 0;
          if (session && o.openMult > 1 && k < o.openMin) { p.spacing = roundTo(p.spacing * o.openMult, tick, "ceil"); p.target = p.spacing; }
        }
      }
      if (!p) continue;
      if (session && o.openMult > 1 && k === o.openMin) {            // opening window over -> normal spacing
        p = computeParams({ closes: hist, times: htimes, price: c, tickSize: tick, stepSize: step,
          minQty: market.minQty || 0, minNotional: market.minNotional || 0, o: { ...o, trendWinMin: Math.min(o.trendWinMin, k) } });
      }
      // live trend t-stat every bar (session-limited window), same as the engine
      { const w = Math.min(o.trendWinMin, k); p.tstat = w >= 30 ? Math.log(c / bars[k - w][4]) / (p.sigma * Math.sqrt(w)) : 0; }
      // desk rules
      if (o.toxN > 0) for (const sd of ["buy", "sell"]) {
        fills[sd] = fills[sd].filter((x) => x > k - o.toxWinMin);
        if (fills[sd].length >= o.toxN && block[sd] < k) block[sd] = k + o.toxCoolMin;
      }
      if (o.volK > 0 && hi - lo > o.volK * p.sigma * c && pull < k) pull = k + o.volCoolMin;
      if (o.dayStop > 0 && !stopped && -(cash + q * c) > o.dayStop * p.spacing * p.qty * p.capSteps) {
        stopped = true; orders = [];
        if (Math.abs(q) > 0) fill(q > 0 ? "sell" : "buy", c, Math.abs(q), true);
      }
      if (Math.abs(q) < p.qty * 0.5) flatSince = k;
      // session phases (minutes from open / to close)
      let phase = "open";
      if (session) {
        if (k < 5) phase = "warmup"; else if (k >= n - 5) phase = "flatten"; else if (k >= n - 20) phase = "closing";
      }
      if (phase === "warmup") { orders = []; continue; }
      if (phase === "flatten") { orders = []; if (Math.abs(q) > 0) fill(q > 0 ? "sell" : "buy", c, Math.abs(q), true); anchor = null; continue; }
      // stop / age unwind
      if (Math.abs(q) >= p.qty * 0.5) {
        const adverse = q > 0 ? avg - c : c - avg;
        const old = k - flatSince > o.maxAgeMin && Math.abs(q) > p.qMax / 2;
        const sg = Math.max(-1, Math.min(1, p.tstat / o.trendT));
        const defend = o.defend && ((q > 0 && sg <= -o.defendS) || (q < 0 && sg >= o.defendS))
                       && Math.abs(q) >= o.defendFrac * p.qMax && adverse >= o.defendSp * p.spacing;
        if ((adverse > o.stopSpacings * p.spacing || old || defend) && k - lastUnwind >= o.unwindEveryMin) {
          let sz = roundTo(Math.min(Math.abs(q), Math.max(p.qty, Math.abs(q) * o.unwindFrac)), step, "floor");
          if (sz > 0) { fill(q > 0 ? "sell" : "buy", c, sz, true); lastUnwind = k; }
        }
      }
      const r = buildQuotes({ price: c, q, anchor, lastBuy, lastSell, p, o, tickSize: tick, stepSize: step,
                              reduceOnly: phase === "closing" || stopped,
                              blockBid: k < block.buy || k < pull, blockAsk: k < block.sell || k < pull });
      anchor = r.anchor; orders = r.quotes.map((x) => ({ ...x }));
    }
    // end of session/day: mark-to-market (crypto) or already flat (stocks)
    const last = bars[n - 1][4];
    if (Math.abs(q) > 0) { fill(q > 0 ? "sell" : "buy", last, Math.abs(q), true); }
    daily.push(cash);
    // edge per fill ("markout"): price 5 minutes after each fill, in our favour, in basis points
    if (o._markouts) for (const [k, sg, px] of sfills) {
      o._markouts.sum += sg * (bars[Math.min(k + 5, n - 1)][4] - px) / px * 1e4; o._markouts.n++;
    }
  }
  return daily;
}

function tstat(d) {
  const n = d.length; if (!n) return 0;
  const m = d.reduce((a, b) => a + b, 0) / n;
  const s = Math.sqrt(d.reduce((a, b) => a + (b - m) ** 2, 0) / n);
  return s > 0 ? (m / s) * Math.sqrt(n) : 0;
}

/**
 * Choose parameters for the next period.
 * @returns {{trade:boolean, best:object, score:number, t:number, table:Array}}
 */
function tune(bars, baseOptions, market, { session = true, lookback = 20, grid = DEFAULT_GRID, minT = 0.5 } = {}) {
  const sessions = splitSessions(bars, { session }).filter((s) => s.length >= (session ? 150 : 600));
  if (sessions.length < 3) return { trade: false, reason: `only ${sessions.length} sessions of history`, table: [] };
  const use = sessions.slice(-lookback);
  const warm = sessions.length > use.length ? sessions[sessions.length - use.length - 1] : [];
  const table = grid.map((g) => {
    const d = replay(use, { ...baseOptions, ...g }, market, { session, warm });
    return { params: g, pnl: d.reduce((a, b) => a + b, 0), t: tstat(d), days: d.length };
  }).sort((a, b) => b.pnl - a.pnl);
  const top = table[0];
  const trade = top.pnl > 0 && top.t > minT;
  return { trade, best: top.params, score: top.pnl, t: top.t, sessions: use.length, table,
           reason: trade ? "edge found" : `no edge in last ${use.length} sessions (best ${top.pnl.toFixed(0)}, t ${top.t.toFixed(2)})` };
}

module.exports = { tune, replay, splitSessions, DEFAULT_GRID };
