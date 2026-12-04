// ============================================================
//  INVENTORY ENGINE  —  inventory-engine.js
//  Fully automatic, inventory-aware market making for one ticker.
//
//  Every parameter is derived from the ticker's own data:
//    spacing  = sigma_1m * price * sqrt(horizonMin)       (volatility-scaled)
//               floored at feeMult x round-trip maker fee, and 5 ticks
//    target   = spacing
//    qty/step = notionalPerStep / price                  (risk-budget sizing)
//    trend    = t-stat of the last trendWinMin of returns (vol-normalised)
//    max inv  = capSteps x qty (calm)  |  capStepsTrend x qty (trending)
//
//  Inventory control (Avellaneda-Stoikov style reservation price):
//    r = anchor - skew * (q / qMax) * spacing
//    accumulating side: wider spacing, smaller size, OFF at |q| >= qMax
//    reducing side    : pulled toward the market, bigger size
//    trend filter     : stop adding against a strong trend (|t| > trendT)
//    stop / age unwind: if price moves stopSpacings x spacing past avg cost,
//                       or inventory is older than maxAgeMin, market-reduce
//                       unwindFrac of it every unwindEveryMin
//    kill switch      : session loss > maxLossUsd -> flatten + stop
//
//  q is the bot's OWN net position since start (relative to the balance you
//  already hold), so a "short" on spot means the bot sold some of your base
//  holding and will buy it back.
//
//  The engine talks to the exchange only through a ccxt-compatible object:
//    fetchOHLCV, fetchOpenOrders, fetchOrder, createOrder, cancelOrder
// ============================================================

const { healthSignal } = require("./signals");

const DEFAULTS = {
  notionalPerStep : 100,   // $ per grid order
  fixedQty        : 0,     // if > 0: fixed shares/coins per order instead of $ per order
  levels          : 3,     // orders per side
  capSteps        : 5,     // max inventory (in steps) in calm markets
  capStepsTrend   : 3,     // ... when trending
  skew            : 2,     // reservation-price shift at |q| = qMax, in spacings
  widen           : 1,     // accumulating-side spacing multiplier at |q| = qMax (+100%)
  sizeUp          : 1,     // reducing-side size multiplier at |q| = qMax (+100%)
  kSpacing        : 1.0,
  horizonMin      : 30,
  feeMult         : 3,
  makerFee        : 0.001, // overwritten from exchange market info if available
  takerFee        : 0.001,
  volWinMin       : 240,
  trendWinMin     : 120,
  trendT          : 2.0,
  retuneEveryMin  : 15,
  stopSpacings    : 6,
  maxAgeMin       : 720,
  unwindFrac      : 0.2,
  unwindEveryMin  : 15,
  maxLossUsd      : 0,     // 0 = disabled
  postOnly        : true,
  // ---- trend-adaptive asymmetry: s = clip(trend t / trendT, -1, 1), updated every loop ----
  trendSkew       : 0,     // reservation price += trendSkew * s * spacing  (downtrend -> both quotes lower)
  trendWiden      : 0,     // against-trend side spacing x (1 + trendWiden*|s|)
  trendSize       : 0,     // against-trend size x (1 - trendSize*|s|); with-trend size x (1 + trendSize*|s|)
  trendGate       : true,  // |t| > trendT: no new risk against the trend
  // ---- desk risk rules ----
  toxN            : 0,     // >= toxN same-side fills within toxWinMin -> block that side for toxCoolMin (0 = off)
  toxWinMin       : 10,
  toxCoolMin      : 15,
  volK            : 0,     // 1-min price range > volK * sigma_1m * price -> no new risk for volCoolMin (0 = off)
  volCoolMin      : 5,
  openMult        : 1,     // spacing x openMult in the first openMin minutes of a session (stocks)
  openMin         : 30,
  defend          : false, // heavy + underwater + trend against the position -> market-reduce in slices
  defendFrac      : 0.5,   //   heavy      = |q| >= defendFrac * qMax
  defendS         : 0.5,   //   against    = trend signal <= -defendS while long (mirror when short)
  defendSp        : 2,     //   underwater = price >= defendSp spacings past average cost
  dayStop         : 0,     // session loss > dayStop * spacing * qty * capSteps -> flatten, done for the session (0 = off)
  wholeUnits      : false, // stocks: integer share quantities
  longOnly        : false, // never sell more than the bot bought (no shorting / no selling your base holding)
  invCapShares    : 0,     // hard share cap (0 = capSteps only)
  invCapUsd       : 0,     // hard dollar cap (0 = off)
  halfLifeMin     : 0,     // aged-inventory unwind (0 = off). Desk paper turns this on.
  halfLifeK       : 1,     // adverse move, in spacings, before that unwind
  wallExitMult    : 0,     // flatten this many spacings past the portal wall (0 = off)
  nameBudgetUsd   : 0,     // flatten if unrealized inventory loss exceeds this (0 = off)
  progressiveClose: false, // scale the cap down during the closing window
  closeWindowMin  : 45,
  coolMin         : 20,
  spacingFloor    : 0,     // portal spacing, applied as a floor under vol spacing
  targetMult      : 1,
  rungPrices      : null,  // portal shelves / walls. Null keeps the geometric ladder.
  // Optional session guard (US stocks). async () => ({ phase, minsToClose })
  //   phase: "open" | "warmup" (skip first minutes) | "closing" (reduce only)
  //          | "flatten" (cancel + flatten now) | "closed"
  session         : null,
};

// ---------------- pure helpers (unit-testable) ----------------
const decimalsOf = (step) => {
  const s = String(step);
  if (s.includes("e-")) return parseInt(s.split("e-")[1], 10);
  return (s.split(".")[1] || "").length;
};
const roundTo = (x, step, mode = "round") => {
  const f = mode === "floor" ? Math.floor : mode === "ceil" ? Math.ceil : Math.round;
  const n = f(x / step + (mode === "floor" ? 1e-9 : mode === "ceil" ? -1e-9 : 0));
  return parseFloat((n * step).toFixed(decimalsOf(step)));
};

function computeParams({ closes, times = null, price, tickSize, stepSize, minQty = 0, minNotional = 0, o }) {
  const rets = [];
  for (let i = 1; i < closes.length; i++) {
    // skip returns across session gaps (overnight / halts) so they don't inflate intraday vol
    if (times && times[i] && times[i - 1] && times[i] - times[i - 1] > 5 * 60e3) continue;
    rets.push(Math.log(closes[i] / closes[i - 1]));
  }
  const vol = rets.slice(-o.volWinMin);
  const mean = vol.reduce((a, b) => a + b, 0) / Math.max(1, vol.length);
  const sigma = Math.sqrt(vol.reduce((a, b) => a + (b - mean) ** 2, 0) / Math.max(1, vol.length)) || 1e-4;

  let spacing = o.kSpacing * sigma * price * Math.sqrt(o.horizonMin);
  const feeFloor = o.feeMult * 2 * o.makerFee * price;
  spacing = Math.max(spacing, feeFloor, o.spacingFloor || 0, 5 * tickSize);
  spacing = roundTo(spacing, tickSize, "ceil");

  // order size: fixed quantity per order if set (shares / coins), otherwise $ per order / price
  let qty = o.fixedQty > 0 ? o.fixedQty : o.notionalPerStep / price;
  qty = Math.max(qty, minQty, minNotional ? (minNotional * 1.05) / price : 0);
  qty = roundTo(qty, stepSize, o.fixedQty > 0 ? "round" : "ceil") || stepSize;

  const w = Math.min(o.trendWinMin, closes.length - 1);
  const tstat = w >= 30 ? Math.log(price / closes[closes.length - 1 - w]) / (sigma * Math.sqrt(w)) : 0;
  const steps = Math.abs(tstat) > o.trendT / 1.5 ? o.capStepsTrend : o.capSteps;
  const regime = tstat > o.trendT ? "TREND_UP" : tstat < -o.trendT ? "TREND_DOWN"
               : Math.abs(tstat) > o.trendT / 1.5 ? "DRIFT" : "RANGE";
  const tMult = o.targetMult > 0 ? o.targetMult : 1;
  return { sigma, spacing, target: spacing * tMult, qty, tstat, capSteps: steps, qMax: steps * qty,
           feeFloor, regime, ts: Date.now() };
}

/** Tighten qMax for hard share/$ caps and the closing window. Returns the same object when nothing binds. */
function applyCaps(p, price, o, phase, session) {
  if (!p) return p;
  let qMax = p.qMax;
  let changed = false;
  if (o.invCapShares > 0 && o.invCapShares < qMax) { qMax = o.invCapShares; changed = true; }
  if (o.invCapUsd > 0 && price > 0) { const c = o.invCapUsd / price; if (c < qMax) { qMax = c; changed = true; } }
  if (o.progressiveClose && phase === "closing") {
    const m = session?.minsToClose ?? o.closeWindowMin;
    qMax *= Math.max(0.15, Math.min(1, m / (o.closeWindowMin || 45)));
    changed = true;
  }
  if (!changed) return p;
  return { ...p, qMax, capSteps: p.qty > 0 ? qMax / p.qty : p.capSteps };
}

function applyLots(lots, side, qty, price, ts) {
  const out = (lots || []).map((l) => ({ ...l }));
  const sgn = side === "buy" ? 1 : -1;
  let left = qty;
  while (left > 1e-9 && out.length && out[0].sgn !== sgn) {
    const take = Math.min(out[0].qty, left);
    out[0].qty -= take;
    left -= take;
    if (out[0].qty <= 1e-9) out.shift();
  }
  if (left > 1e-9) out.push({ sgn, qty: left, price, ts });
  return out;
}

function inventoryMetrics(eng, price) {
  const lots = eng.lots || [];
  const now = eng.now ? eng.now() : Date.now();
  const oldest = lots.length ? Math.max(...lots.map((l) => (now - l.ts) / 60000)) : 0;
  const unreal = eng.q && price ? (price - eng.avgCost) * eng.q : 0;
  const qMax = eng.pEff?.qMax || eng.p?.qMax || 0;
  const atCap = qMax > 0 && Math.abs(eng.q) >= qMax - 1e-6;
  const levels = eng.p?.qty > 0 ? Math.abs(eng.q) / eng.p.qty : 0;
  return {
    qty: eng.q, usd: price ? eng.q * price : 0, levels: +levels.toFixed(2),
    side: eng.q > 0 ? "long" : eng.q < 0 ? "short" : "flat",
    avgCost: eng.avgCost, unrealized: +unreal.toFixed(2),
    lots: lots.map((l) => ({ side: l.sgn > 0 ? "long" : "short", qty: +l.qty.toFixed(2), price: l.price, ageMin: +((now - l.ts) / 60000).toFixed(1) })),
    ageMin: +oldest.toFixed(1), halfLifeMin: eng.halfLifeMin ?? null, halfLifeTarget: eng.o?.halfLifeMin || 0,
    timeAtCapMin: +((eng.timeAtCapMs || 0) / 60000).toFixed(1), atCap,
    control: eng.invDecision?.reason || null,
  };
}

/** Desired ladder given inventory state. Mirrors the backtested logic. */
function buildQuotes({ price, q, anchor, lastBuy, lastSell, p, o, tickSize, stepSize, reduceOnly = false,
                      blockBid = false, blockAsk = false, riskBudget = Infinity }) {
  o = { ...DEFAULTS, ...o };
  const qn = Math.max(-1, Math.min(1, q / p.qMax));
  const s = Math.max(-1, Math.min(1, (p.tstat || 0) / o.trendT));          // trend signal
  const dn = Math.max(-s, 0), up = Math.max(s, 0);
  if (anchor == null || Math.abs(price - anchor) > o.levels * p.spacing) anchor = price;
  const r = anchor - o.skew * qn * p.spacing + o.trendSkew * s * p.spacing;
  const sBid = p.spacing * (1 + o.widen * Math.max(qn, 0)) * (1 + o.trendWiden * dn);
  const sAsk = p.spacing * (1 + o.widen * Math.max(-qn, 0)) * (1 + o.trendWiden * up);
  let bidSz = p.qty * Math.max(0, 1 - Math.max(qn, 0));
  let askSz = p.qty * Math.max(0, 1 - Math.max(-qn, 0));
  if (qn > 0) askSz = p.qty * (1 + o.sizeUp * qn);
  if (qn < 0) bidSz = p.qty * (1 + o.sizeUp * -qn);
  // downtrend: buy less, sell more.  uptrend: mirror.
  bidSz *= Math.max(0, 1 - o.trendSize * dn) * (1 + o.trendSize * up);
  askSz *= Math.max(0, 1 - o.trendSize * up) * (1 + o.trendSize * dn);

  let allowBid = q < p.qMax - 1e-12 || q < 0;
  let allowAsk = q > -p.qMax + 1e-12 || q > 0;
  if (o.trendGate && p.tstat < -o.trendT && q >= 0) allowBid = false;   // falling hard: don't catch the knife
  if (o.trendGate && p.tstat >  o.trendT && q <= 0) allowAsk = false;   // rising hard: don't short the rally
  if (blockBid && q >= 0) allowBid = false;                             // toxic-flow / vol-spike blocks only stop NEW risk
  if (blockAsk && q <= 0) allowAsk = false;
  if (reduceOnly) { if (q >= 0) allowBid = false; if (q <= 0) allowAsk = false; }
  if (o.longOnly) { if (q <= 0) allowAsk = false; askSz = Math.min(askSz, Math.max(q, 0)); }

  let b1 = r - sBid, a1 = r + sAsk;
  if (q > 0 && lastBuy)  a1 = Math.min(a1, lastBuy + p.target);   // classic target, but never wider than skewed ask
  if (q < 0 && lastSell) b1 = Math.max(b1, lastSell - p.target);
  b1 = Math.min(b1, price - tickSize);
  a1 = Math.max(a1, price + tickSize);

  const out = [];
  // total size on a reduce-only side may never exceed the inventory it reduces
  let askLeft = (reduceOnly || o.longOnly) && q > 0 ? q : Infinity;
  let bidLeft = reduceOnly && q < 0 ? -q : Infinity;
  // firm pre-trade budget: total size of orders that ADD risk must fit in riskBudget dollars
  if (Number.isFinite(riskBudget)) {
    const per = Math.max(0, riskBudget) / (q === 0 ? 2 : 1) / price;     // flat: both sides add risk, split the budget
    if (q >= 0) bidLeft = Math.min(bidLeft, per);
    if (q <= 0) askLeft = Math.min(askLeft, per);
  }
  if (Array.isArray(o.rungPrices) && o.rungPrices.length) {
    const rungOut = [];
    let bidL = bidLeft, askL = askLeft;
    for (const rung of o.rungPrices) {
      const raw = rung.px ?? rung;
      const side = raw < price ? "buy" : "sell";
      if (side === "buy" && !allowBid) continue;
      if (side === "sell" && !allowAsk) continue;
      const px = roundTo(raw, tickSize, side === "buy" ? "floor" : "ceil");
      if (side === "buy" && !(px < price)) continue;
      if (side === "sell" && !(px > price)) continue;
      const mult = rung.size > 0 ? rung.size : 1;
      let sz = (side === "buy" ? bidSz : askSz) * mult;
      sz = roundTo(Math.min(sz, side === "buy" ? bidL : askL), stepSize, "floor");
      if (!(sz > 0)) continue;
      rungOut.push({ side, price: px, qty: sz });
      if (side === "buy") bidL -= sz; else askL -= sz;
    }
    return { quotes: rungOut, anchor, reservation: r, signal: s, sizes: { bid: bidSz, ask: askSz }, spacing: { bid: sBid, ask: sAsk } };
  }
  for (let i = 0; i < o.levels; i++) {
    if (allowBid && bidSz > 0) {
      const px = roundTo(b1 - i * sBid, tickSize, "floor");
      let sz = q >= 0 ? bidSz : Math.min(bidSz, reduceOnly ? -q : Math.max(p.qty, -q));
      sz = roundTo(Math.min(sz, bidLeft), stepSize, "floor");
      if (px < price && sz > 0) { out.push({ side: "buy", price: px, qty: sz }); bidLeft -= sz; }
    }
    if (allowAsk && askSz > 0) {
      const px = roundTo(a1 + i * sAsk, tickSize, "ceil");
      let sz = q <= 0 ? askSz : Math.min(askSz, (reduceOnly || o.longOnly) ? q : Math.max(p.qty, q));
      sz = roundTo(Math.min(sz, askLeft), stepSize, "floor");
      if (px > price && sz > 0) { out.push({ side: "sell", price: px, qty: sz }); askLeft -= sz; }
    }
  }
  return { quotes: out, anchor, reservation: r, signal: s, sizes: { bid: bidSz, ask: askSz }, spacing: { bid: sBid, ask: sAsk } };
}

// ---------------- stateful engine ----------------
class InventoryEngine {
  constructor({ exchange, symbol, market, options = {}, log = console.log, onKill = null }) {
    this.ex = exchange; this.symbol = symbol; this.log = log; this.onKill = onKill;
    this.now = options.clock || (() => Date.now());      // injectable clock (demo replay / tests)
    this.o = { ...DEFAULTS, ...options };
    this.tickSize = market.tickSize; this.stepSize = market.stepSize;
    this.minQty = market.minQty || 0; this.minNotional = market.minNotional || 0;
    if (this.o.wholeUnits) this.stepSize = Math.max(1, this.stepSize || 1);
    if (market.makerFee != null && options.makerFee == null) this.o.makerFee = market.makerFee;
    if (market.takerFee != null && options.takerFee == null) this.o.takerFee = market.takerFee;
    Object.assign(this, {
      q: 0, cash: 0, fees: 0, avgCost: 0, anchor: null, lastBuy: null, lastSell: null,
      flatSince: this.now(), lastUnwind: 0, lastTune: 0, p: null, orders: [], fills: [],
      killed: false, lastPrice: null, unwinds: 0, realised: 0,
      health: { total: { rt: 0, rtPnl: 0, ex: 0, exPnl: 0 }, session: { rt: 0, rtPnl: 0, ex: 0, exPnl: 0 } },
      paused: false, pauseReason: null, tuning: null,
      samples: [], fillTimes: { buy: [], sell: [] }, blockUntil: { buy: 0, sell: 0 }, pullUntil: 0,
      dayEq0: null, dayKey: null, dayStopped: false, sessionStartTs: null, prevPhase: null, openWidened: false,
      counters: { toxic: 0, volSpike: 0, dayStop: 0 }, lastQuote: null,
      ext: { blockBid: false, blockAsk: false, reduceOnly: false, reason: null },   // firm-level throttle set by the book
      lastAction: null, lots: [], timeAtCapMs: 0, lastStepTs: 0, invDecision: null, pEff: null, coolUntil: 0, halfLifeMin: null, riskCtx: null,
    });
  }

  // ---- accounting ----
  _applyFill(side, price, qty, fee = null, taker = false) {
    const sgn = side === "buy" ? 1 : -1;
    const q0 = this.q, q1 = q0 + sgn * qty;
    const f = fee != null ? fee : price * qty * (taker ? this.o.takerFee : this.o.makerFee);
    // realised PnL on the reducing part; classify it as a round trip (own limit order) or a forced exit (market order)
    let kind = "open", closed = 0, closedPnl = 0;
    const stepQty = this.p?.qty || qty;
    if (q0 !== 0 && Math.sign(q0) !== sgn) {
      closed = Math.min(Math.abs(q0), qty);
      closedPnl = closed * (price - this.avgCost) * Math.sign(q0);
      this.realised += closedPnl;
      kind = taker ? "exit" : "roundtrip";
      const k = taker ? ["ex", "exPnl"] : ["rt", "rtPnl"];
      for (const h of [this.health.total, this.health.session]) { h[k[0]] += closed / stepQty; h[k[1]] += closedPnl; }
    }
    if (q0 === 0 || Math.sign(q0) === sgn) {
      this.avgCost = (this.avgCost * Math.abs(q0) + price * qty) / Math.abs(q1);
    } else if (Math.sign(q1) !== Math.sign(q0) && Math.abs(q1) > 1e-12) {
      this.avgCost = price;
    }
    if (Math.abs(q1) < 1e-12) this.avgCost = 0;
    this.q = parseFloat(q1.toFixed(12));
    this.lots = applyLots(this.lots, side, qty, price, this.now());
    this.cash -= sgn * price * qty + f; this.fees += f;
    if (!taker) { if (sgn > 0) this.lastBuy = price; else this.lastSell = price; this.fillTimes[side].push(this.now()); }
    this.fills.unshift({ side, price, qty, taker, ts: new Date(this.now ? this.now() : Date.now()).toISOString(), q: this.q });
    this._emit("fill", { side, price, qty, taker, fee: f, inventory: this.q, avgCost: this.avgCost, realised: this.realised,
                         kind, closedSteps: +(closed / stepQty).toFixed(4), closedPnl: +closedPnl.toFixed(4) });
    if (this.fills.length > 500) this.fills.pop();
    if (Math.abs(this.q) < (this.p?.qty || 0) * 0.5) this.flatSince = this.now();
  }

  equity(price = this.lastPrice) { return this.cash + this.q * price; }

  // ---- parameters ----
  async retune(price, force = false) {
    const now = this.now();
    if (!force && now - this.lastTune < this.o.retuneEveryMin * 60e3) return;
    const limit = Math.max(this.o.volWinMin, this.o.trendWinMin) + 5;
    const ohlcv = await this.ex.fetchOHLCV(this.symbol, "1m", undefined, limit);
    const good = ohlcv.filter((c) => c[4] > 0);
    const closes = good.map((c) => c[4]);
    const times = good.map((c) => (c[0] > 1e12 ? c[0] : null));
    if (closes.length < 31) throw new Error(`not enough candles (${closes.length})`);
    const prev = this.p;
    this.p = computeParams({ closes: [...closes.slice(0, -1), price], times, price, tickSize: this.tickSize,
      stepSize: this.stepSize, minQty: this.minQty, minNotional: this.minNotional, o: this.o });
    this.lastTune = now;
    if (this.o.portalSpacing > 0) {
      this.p.spacing = roundTo(Math.max(this.o.portalSpacing, this.p.feeFloor || 0), this.tickSize, "ceil");
      this.p.target = this.p.spacing * (this.o.targetMult > 0 ? this.o.targetMult : 1);
    }
    const mso = this._minsSinceOpen();
    this.openWidened = false;
    if (this.o.openMult > 1 && mso != null && mso < this.o.openMin) {
      this.p.spacing = roundTo(this.p.spacing * this.o.openMult, this.tickSize, "ceil");
      this.p.target = this.p.spacing * (this.o.targetMult > 0 ? this.o.targetMult : 1);
      this.openWidened = true;
    }
    if (!prev || prev.spacing !== this.p.spacing || prev.regime !== this.p.regime || prev.capSteps !== this.p.capSteps)
      this.log(`[AUTO] retune ${this.p.regime} | sigma1m ${(this.p.sigma * 100).toFixed(3)}% | spacing ${this.p.spacing} | ` +
               `qty ${this.p.qty} | t ${this.p.tstat.toFixed(2)} | cap ${this.p.capSteps} steps (${this.p.qMax.toFixed(4)})`);
  }

  // ---- fills ----
  async syncFills() {
    if (!this.orders.length) return;
    let open;
    try { open = await this.ex.fetchOpenOrders(this.symbol); }
    catch (e) { this.log(`[AUTO] fetchOpenOrders failed: ${e.message}`, "warn"); return; }
    const openById = new Map(open.map((o) => [String(o.id), o]));
    const keep = [];
    for (const t of this.orders) {
      let o = openById.get(String(t.id));
      if (!o) {
        try { o = await this.ex.fetchOrder(t.id, this.symbol); }
        catch (e) { this.log(`[AUTO] fetchOrder ${t.id} failed: ${e.message}`, "warn"); keep.push(t); continue; }
      }
      const filled = parseFloat(o.filled || 0);
      const delta = filled - (t.filledSeen || 0);
      if (delta > 1e-12) {
        const px = parseFloat(o.average || o.price || t.price);
        this._applyFill(t.side, px, delta);
        t.filledSeen = filled;
        this.anchor = px;
        this.log(`[AUTO] FILL ${t.side.toUpperCase()} ${delta} @ ${px} | inv ${this.q.toFixed(6)} | avg ${this.avgCost.toFixed(4)}`, "success");
      }
      if (o.status === "open") keep.push(t);
    }
    this.orders = keep;
  }

  // ---- protection ----
  async unwindCheck(price) {
    const o = this.o, p = this.p;
    if (Math.abs(this.q) < p.qty * 0.5) return;
    const adverse = this.q > 0 ? this.avgCost - price : price - this.avgCost;
    const old = this.now() - this.flatSince > o.maxAgeMin * 60e3 && Math.abs(this.q) > p.qMax / 2;
    const defend = this._defendNow(price);
    if ((adverse > o.stopSpacings * p.spacing || old || defend) && this.now() - this.lastUnwind >= o.unwindEveryMin * 60e3) {
      let sz = Math.min(Math.abs(this.q), Math.max(p.qty, Math.abs(this.q) * o.unwindFrac));
      sz = roundTo(sz, this.stepSize, "floor");
      if (sz <= 0) return;
      const side = this.q > 0 ? "sell" : "buy";
      await this._market(side, sz, price, defend ? "DEFEND: heavy, underwater, trend against" : old ? "inventory too old" : `adverse ${adverse.toFixed(4)} > ${o.stopSpacings}x spacing`);
      this.lastUnwind = this.now(); this.unwinds++;
    }
  }

  async _market(side, qty, price, why) {
    try {
      const r = await this.ex.createOrder(this.symbol, "market", side, qty);
      const px = parseFloat(r.average || r.price || price);
      const fq = parseFloat(r.filled || qty);
      const fee = r.fee?.cost != null && r.fee?.currency && this.symbol.endsWith(r.fee.currency) ? parseFloat(r.fee.cost) : null;
      this._applyFill(side, px, fq, fee, true);
      this.log(`[AUTO] UNWIND ${side.toUpperCase()} ${fq} @ ${px} (${why}) | inv ${this.q.toFixed(6)}`, "warn");
    } catch (e) { this.log(`[AUTO] unwind failed: ${e.message}`, "error"); }
  }

  async killCheck(price) {
    if (!this.o.maxLossUsd || this.killed) return false;
    const eq = this.equity(price);
    if (eq > -this.o.maxLossUsd) return false;
    this.killed = true;
    this.log(`[AUTO] KILL SWITCH: session PnL ${eq.toFixed(2)} <= -${this.o.maxLossUsd}. Flattening.`, "error");
    await this.cancelAll();
    if (Math.abs(this.q) > 0) {
      const sz = roundTo(Math.abs(this.q), this.stepSize, "floor");
      if (sz > 0) await this._market(this.q > 0 ? "sell" : "buy", sz, price, "kill switch");
    }
    if (this.onKill) await this.onKill(`Session loss ${eq.toFixed(2)} hit limit ${this.o.maxLossUsd}`);
    return true;
  }

  // ---- order reconciliation (keep matching orders, replace the rest) ----
  _inventoryDecision(price) {
    const o = this.o, p = this.pEff || this.p;
    if (!p || !(price > 0)) return null;
    const ctx = this.riskCtx;
    const armed = o.halfLifeMin > 0 || o.nameBudgetUsd > 0 || o.wallExitMult > 0 || ctx;
    if (!armed) return null;
    const unreal = (price - this.avgCost) * this.q;
    const age = this.lots.length ? Math.max(...this.lots.map((l) => (this.now() - l.ts) / 60000)) : 0;
    const adverse = this.q > 0 ? this.avgCost - price : this.q < 0 ? price - this.avgCost : 0;
    let blockBid = false, blockAsk = false, reduceOnly = false, flatten = false, unwindQty = 0, reason = null;
    if (ctx?.noLong) { blockBid = this.q >= 0; reason = ctx.noLong; }
    if (ctx?.noShort) { blockAsk = this.q <= 0; reason = reason || ctx.noShort; }
    if (ctx?.reduceOnly) { reduceOnly = true; reason = ctx.reason || reason || "portal reduce-only"; }
    if (ctx?.flatten) { flatten = true; reason = ctx.reason || "portal flatten"; }
    if (o.wallExitMult > 0 && ctx?.pw && ctx?.cw && p.spacing) {
      if (price < ctx.pw - o.wallExitMult * p.spacing || price > ctx.cw + o.wallExitMult * p.spacing) {
        flatten = true; reason = `price exited the wall by ${o.wallExitMult}× spacing`;
      }
    }
    if (o.nameBudgetUsd > 0 && this.q && -unreal >= o.nameBudgetUsd) {
      flatten = true; reason = `inventory loss $${(-unreal).toFixed(0)} ≥ $${o.nameBudgetUsd}`;
    }
    if (!flatten && o.halfLifeMin > 0 && age >= o.halfLifeMin && adverse > o.halfLifeK * p.spacing && Math.abs(this.q) > 0) {
      unwindQty = Math.max(this.stepSize, Math.abs(this.q) * (o.unwindFrac || 0.25));
      reason = reason || `inventory age ${age.toFixed(0)}m ≥ half-life ${o.halfLifeMin}m and ${adverse.toFixed(2)} adverse`;
    }
    return { blockBid, blockAsk, reduceOnly, flatten, unwindQty, reason, ageMin: age, unrealized: unreal };
  }

  async reconcile(price, reduceOnly = false) {
    const now = this.now();
    this.pEff = applyCaps(this.p, price, this.o, this.phase, this.sessionInfo);
    const saved = this.p;
    if (this.pEff && this.pEff !== this.p) this.p = this.pEff;
    const inv = this._inventoryDecision(price);
    this.invDecision = inv;
    const ext0 = this.ext;
    if (inv) this.ext = { ...ext0, blockBid: ext0.blockBid || inv.blockBid, blockAsk: ext0.blockAsk || inv.blockAsk, reduceOnly: ext0.reduceOnly || inv.reduceOnly, reason: inv.reason || ext0.reason };
    const bq = buildQuotes({ price, q: this.q, anchor: this.anchor,
      lastBuy: this.lastBuy, lastSell: this.lastSell, p: this.p, o: this.o,
      tickSize: this.tickSize, stepSize: this.stepSize, reduceOnly: reduceOnly || this.ext.reduceOnly,
      blockBid: now < this.blockUntil.buy || now < this.pullUntil || this.ext.blockBid,
      blockAsk: now < this.blockUntil.sell || now < this.pullUntil || this.ext.blockAsk,
      riskBudget: this.ext.budget ?? Infinity });
    const { quotes, anchor, reservation } = bq;
    this.anchor = anchor; this.reservation = reservation;
    this.lastQuote = { signal: bq.signal, sizes: bq.sizes, spacing: bq.spacing, quotes, reduceOnly };
    this.p = saved;
    if (inv) this.ext = ext0;
    const want = [...quotes];
    const keep = [];
    for (const t of this.orders) {
      const i = want.findIndex((w) => w.side === t.side && Math.abs(w.price - t.price) < this.tickSize / 2
                                    && Math.abs(w.qty - (t.qty - (t.filledSeen || 0))) < this.stepSize / 2);
      if (i >= 0) { want.splice(i, 1); keep.push(t); continue; }
      try { await this.ex.cancelOrder(t.id, this.symbol); this._emit("order", { action: "cancel", id: t.id, side: t.side, price: t.price, qty: t.qty }); }
      catch (e) {
        // may have filled in the meantime -> keep tracking so syncFills sees it
        this.log(`[AUTO] cancel ${t.id} failed: ${e.message}`, "warn"); keep.push(t);
      }
    }
    this.orders = keep;
    for (const w of want) {
      try {
        const params = this.o.postOnly ? { postOnly: true } : {};
        const r = await this.ex.createOrder(this.symbol, "limit", w.side, w.qty, w.price, params);
        this.orders.push({ id: r.id, side: w.side, price: w.price, qty: w.qty, filledSeen: 0 });
        this._emit("order", { action: "place", id: r.id, side: w.side, price: w.price, qty: w.qty });
      } catch (e) {
        this.log(`[AUTO] place ${w.side} ${w.qty} @ ${w.price} failed: ${e.message}`, "warn");
      }
    }
  }

  async cancelAll() {
    for (const t of this.orders) { try { await this.ex.cancelOrder(t.id, this.symbol); } catch (_) {} }
    this.orders = [];
  }

  _defendNow(price) {
    const o = this.o, p = this.p;
    if (!o.defend || !p || Math.abs(this.q) < p.qty * 0.5) return false;
    const s = Math.max(-1, Math.min(1, (p.tstat || 0) / o.trendT));
    const adverse = this.q > 0 ? this.avgCost - price : price - this.avgCost;
    const against = (this.q > 0 && s <= -o.defendS) || (this.q < 0 && s >= o.defendS);
    return against && Math.abs(this.q) >= o.defendFrac * p.qMax && adverse >= o.defendSp * p.spacing;
  }

  /**
   * The desk's call for THIS moment: read market + inventory, name the action, explain it.
   * The numbers come from the same buildQuotes() result that was just sent to the exchange.
   */
  decide(price = this.lastPrice) {
    const o = this.o, p = this.p, now = this.now();
    if (!p || price == null) return { action: "WAIT", text: "Waiting for market data." };
    const s = Math.max(-1, Math.min(1, (p.tstat || 0) / o.trendT));
    const mso = this._minsSinceOpen();
    let market = Math.abs(p.tstat) > o.trendT ? (p.tstat > 0 ? "TREND_UP" : "TREND_DOWN")
               : Math.abs(s) >= 0.5 ? (s > 0 ? "DRIFT_UP" : "DRIFT_DOWN") : "RANGE";
    if (now < this.pullUntil) market = "VOLATILE";
    if (this.phase === "closing") market = "CLOSING";
    if (this.phase === "closed" || this.phase === "warmup") market = this.phase.toUpperCase();
    const toxic = now < this.blockUntil.buy ? "buy" : now < this.blockUntil.sell ? "sell" : null;
    const fullness = p.qMax ? Math.abs(this.q) / p.qMax : 0;
    const side = this.q > 0 ? "LONG" : this.q < 0 ? "SHORT" : "FLAT";
    const inv = side === "FLAT" ? "FLAT" : `${side}_${fullness >= 0.999 ? "AT_CAP" : fullness >= 0.5 ? "HEAVY" : "LIGHT"}`;
    const adverse = this.q > 0 ? this.avgCost - price : this.q < 0 ? price - this.avgCost : 0;
    const relation = side === "FLAT" || Math.abs(s) < 0.25 ? "NEUTRAL" : (s > 0) === (this.q > 0) ? "WITH_TREND" : "AGAINST_TREND";
    let action;
    if (this.killed) action = "KILLED";
    else if (this.dayStopped) action = "DAY_STOPPED";
    else if (this.phase === "closed" || this.phase === "warmup") action = "WAIT";
    else if (this.phase === "flatten") action = "FLATTEN";
    else if (this.paused) action = "SIT_OUT";
    else if (this.ext.reason && (this.ext.reduceOnly || this.ext.blockBid || this.ext.blockAsk)) action = "FIRM_LIMIT";
    else if (this._defendNow(price)) action = "DEFEND_EXIT";
    else if (market === "VOLATILE" || toxic) action = "PAUSE_NEW_RISK";
    else if (this.phase === "closing") action = "REDUCE_ONLY";
    else if (side !== "FLAT" && (fullness >= 0.5 || relation === "AGAINST_TREND")) action = "LEAN_TO_UNLOAD";
    else if (Math.abs(s) >= 0.5) action = s < 0 ? "LEAN_SHORT_SIDE" : "LEAN_LONG_SIDE";
    else action = "MAKE_TWO_SIDED";
    const qs = this.lastQuote?.quotes || [];
    const bids = qs.filter((x) => x.side === "buy"), asks = qs.filter((x) => x.side === "sell");
    const dist = (x) => Math.abs(x.price - price);
    const fmtSide = (arr, verb) => arr.length
      ? `${verb} ${arr.reduce((a, x) => a + x.qty, 0)} in ${arr.length} orders, nearest ${dist(arr[0]).toFixed(this.tickSize < 0.01 ? 4 : 2)} away`
      : `no ${verb === "buy" ? "bids" : "offers"}`;
    const WHY = {
      MAKE_TWO_SIDED: "Range-bound and inventory light: quote both sides evenly and earn the spread.",
      LEAN_SHORT_SIDE: "Market drifting down: buy less and further away, offer more and closer.",
      LEAN_LONG_SIDE: "Market drifting up: offer less and further away, bid more and closer.",
      LEAN_TO_UNLOAD: `${side === "LONG" ? "Long" : "Short"} ${(fullness * 100).toFixed(0)}% of cap${relation === "AGAINST_TREND" ? " against the trend" : ""}: orders that reduce the position are enlarged, orders that add to it are shrunk${fullness >= 0.999 ? " to zero" : ""}.`,
      DEFEND_EXIT: `Heavy, ${adverse.toFixed(2)} underwater and the trend is against us: cutting ${Math.round(o.unwindFrac * 100)}% at market every ${o.unwindEveryMin} min while resting exits work the rest.`,
      PAUSE_NEW_RISK: toxic ? `Repeated ${toxic} fills (informed flow): no new ${toxic}s until the cool-down ends; exits stay.` : "Volatility spike: no new risk until it settles; exits stay.",
      REDUCE_ONLY: "Close approaching: only orders that reduce inventory.",
      FLATTEN: "Final minutes: flattening at market. Nothing is held overnight.",
      DAY_STOPPED: "Daily loss limit hit: flat and done until the next session.",
      SIT_OUT: `Self-tuner found no edge for this ticker recently: no new risk. ${this.pauseReason || ""}`,
      WAIT: this.phase === "warmup" ? "Opening minutes: waiting for prices to settle." : "Market closed.",
      KILLED: "Kill switch: flattened and stopped.",
      FIRM_LIMIT: `Firm risk limit: ${this.ext.reason || ""}. ${this.ext.reduceOnly ? "Only reducing orders." : this.ext.blockBid ? "No new buys." : "No new sells."}`,
    };
    if (action !== this.lastAction) { this._emit("decision", { action, market, inventory: inv, relation, tstat: +(p.tstat || 0).toFixed(2), text: WHY[action] }); this.lastAction = action; }
    return {
      action, market, inventory: inv, relation, signal: +s.toFixed(2), tstat: +(p.tstat || 0).toFixed(2),
      fullness: +fullness.toFixed(2), underwater: +Math.max(adverse, 0).toFixed(4),
      minsSinceOpen: mso, text: WHY[action], bids: fmtSide(bids, "buy"), asks: fmtSide(asks, "sell"),
    };
  }

  _emit(type, data) { try { this.o.hooks?.[type]?.(this.symbol, data); } catch (_) {} }

  // ---- desk rules (evaluated every loop) ----
  _minsSinceOpen() {
    if (this.sessionInfo?.minsToClose != null) return 390 - this.sessionInfo.minsToClose;
    return null;                                            // 24/7 markets: no opening auction
  }

  async _rules(price, phase) {
    const o = this.o, now = this.now(), p = this.p;
    // new session / new UTC day
    const key = this.o.session ? (phase === "open" && ["closed", "warmup", "flatten", null].includes(this.prevPhase) ? now : this.dayKey)
                               : new Date(now).toISOString().slice(0, 10);
    if (key !== this.dayKey) {
      this.dayKey = key; this.dayEq0 = this.equity(price); this.dayStopped = false;
      this.health.session = { rt: 0, rtPnl: 0, ex: 0, exPnl: 0 };
      this.sessionStartTs = now; this.samples = []; this.lastTune = 0;
    }
    this.prevPhase = phase;
    // price samples (for live trend + 1-min range)
    this.samples.push([now, price]);
    const keepMs = (Math.max(o.trendWinMin, 2) + 2) * 60e3;
    while (this.samples.length && this.samples[0][0] < now - keepMs) this.samples.shift();
    // live trend t-stat
    const mso = this._minsSinceOpen();
    let w = o.trendWinMin;
    if (mso != null) w = Math.min(w, mso);
    const ref = this.samples.find((x) => x[0] >= now - w * 60e3);
    if (ref && w >= 30 && ref[0] <= now - (w - 1.5) * 60e3 && p.sigma > 0) {
      p.tstat = Math.log(price / ref[1]) / (p.sigma * Math.sqrt(w));
    } else if (mso != null && mso < 30) p.tstat = 0;
    // re-derive spacing once the opening window ends
    if (this.openWidened && mso != null && mso >= o.openMin) this.lastTune = 0;
    // toxic flow
    if (o.toxN > 0) for (const side of ["buy", "sell"]) {
      this.fillTimes[side] = this.fillTimes[side].filter((x) => x > now - o.toxWinMin * 60e3);
      if (this.fillTimes[side].length >= o.toxN && this.blockUntil[side] < now) {
        this.blockUntil[side] = now + o.toxCoolMin * 60e3; this.counters.toxic++;
        this.log(`[RULE] toxic flow: ${this.fillTimes[side].length} ${side} fills in ${o.toxWinMin} min -> no new ${side}s for ${o.toxCoolMin} min`, "warn");
      }
    }
    // volatility spike
    if (o.volK > 0 && p.sigma > 0) {
      const last = this.samples.filter((x) => x[0] >= now - 60e3).map((x) => x[1]);
      if (last.length > 1 && Math.max(...last) - Math.min(...last) > o.volK * p.sigma * price && this.pullUntil < now) {
        this.pullUntil = now + o.volCoolMin * 60e3; this.counters.volSpike++;
        this.log(`[RULE] volatility spike (1-min range > ${o.volK}σ) -> no new risk for ${o.volCoolMin} min`, "warn");
      }
    }
    // daily stop
    if (o.dayStop > 0 && !this.dayStopped && this.dayEq0 != null) {
      const loss = this.dayEq0 - this.equity(price), lim = o.dayStop * p.spacing * p.qty * p.capSteps;
      if (loss > lim) {
        this.dayStopped = true; this.counters.dayStop++;
        this.log(`[RULE] daily stop: session loss ${loss.toFixed(2)} > ${lim.toFixed(2)} -> flatten, done until next session`, "error");
        await this.flatten(price, "daily stop");
      }
    }
  }

  // ---- self-tuning hooks ----
  /** Apply parameters chosen by the self-tuner (kSpacing, capSteps, capStepsTrend, skew, ...). */
  applyTuning(params, meta = {}) {
    params = { ...params };
    if (this.o.manualCap) { delete params.capSteps; delete params.capStepsTrend; }   // user-entered max inventory is never overridden
    Object.assign(this.o, params);
    this.tuning = { ...meta, params, ts: new Date(this.now ? this.now() : Date.now()).toISOString() };
    this.lastTune = 0;                       // force re-derivation of spacing/qty/cap on next step
  }
  /** Sit out: no new risk. Existing inventory is still worked out with reduce-only quotes. */
  setPaused(paused, reason = null) {
    if (paused !== this.paused) this.log(`[AUTO] ${paused ? "PAUSED" : "RESUMED"}${reason ? " — " + reason : ""}`, paused ? "warn" : "success");
    this.paused = paused; this.pauseReason = reason;
  }

  // ---- lifecycle ----
  async init(price) {
    this.lastPrice = price; this.anchor = price;
    await this.retune(price, true);
    const ph = await this._phase();
    if (ph === "open" || ph === "closing") await this.reconcile(price, ph === "closing" || this.paused);
  }

  async _phase() {
    if (!this.o.session) return "open";
    try { const s = await this.o.session(); this.sessionInfo = s; return s.phase; }
    catch (e) { this.log(`[AUTO] session check failed: ${e.message} — treating as closed`, "warn"); return "closed"; }
  }

  async flatten(price, why) {
    await this.cancelAll();
    const sz = roundTo(Math.abs(this.q), this.stepSize, "floor");
    if (sz > 0) await this._market(this.q > 0 ? "sell" : "buy", sz, price, why);
  }

  async step(price) {
    if (this.killed) return { killed: true };
    this.lastPrice = price;
    await this.syncFills();
    const phase = await this._phase();
    this.phase = phase;
    if (phase === "closed" || phase === "warmup") {
      if (this.orders.length) await this.cancelAll();
      return { killed: false, phase };
    }
    if (phase === "flatten") {
      if (this.orders.length || Math.abs(this.q) >= this.stepSize) await this.flatten(price, "end-of-day flatten");
      this.anchor = null;
      return { killed: false, phase };
    }
    try { await this.retune(price); } catch (e) { this.log(`[AUTO] retune failed: ${e.message}`, "warn"); }
    await this._rules(price, phase);
    if (await this.killCheck(price)) return { killed: true };
    await this.unwindCheck(price);
    const dt = this.lastStepTs ? Math.max(0, this.now() - this.lastStepTs) : 0;
    this.lastStepTs = this.now();
    const qMax = (this.pEff || this.p)?.qMax || 0;
    if (qMax > 0 && Math.abs(this.q) >= qMax - 1e-6) this.timeAtCapMs += dt;
    const inv = this._inventoryDecision(price);
    if (inv?.flatten && this.now() >= (this.coolUntil || 0)) {
      await this.flatten(price, inv.reason || "inventory stop");
      this.coolUntil = this.now() + (this.o.coolMin || 20) * 60e3;
      this.invDecision = { ...inv, reason: inv.reason };
      return { killed: false, phase };
    }
    if (inv?.unwindQty > 0 && this.now() - this.lastUnwind >= (this.o.unwindEveryMin || 15) * 60e3) {
      const sz = roundTo(Math.min(Math.abs(this.q), inv.unwindQty), this.stepSize, "floor");
      if (sz > 0) {
        await this._market(this.q > 0 ? "sell" : "buy", sz, price, inv.reason);
        this.lastUnwind = this.now();
      }
    }
    const cooled = this.now() < (this.coolUntil || 0);
    await this.reconcile(price, phase === "closing" || this.paused || this.dayStopped || cooled || !!inv?.reduceOnly);
    return { killed: false, phase };
  }

  state() {
    const price = this.lastPrice;
    return {
      inventory: this.q, avgCost: this.avgCost, anchor: this.anchor, reservation: this.reservation,
      equityPnl: price ? this.equity(price) : 0, realisedPnl: this.realised, fees: this.fees,
      unwinds: this.unwinds, killed: this.killed, params: this.p, options: this.o,
      health: { session: healthSignal(this.health.session), total: healthSignal(this.health.total) },
      phase: this.phase || "open", session: this.sessionInfo || null,
      paused: this.paused, pauseReason: this.pauseReason, tuning: this.tuning,
      decision: this.decide(price),
      rules: {
        signal: this.lastQuote?.signal ?? 0, sizes: this.lastQuote?.sizes, spacing: this.lastQuote?.spacing,
        reduceOnly: !!this.lastQuote?.reduceOnly, dayStopped: this.dayStopped, counters: this.counters,
        blockBidUntil: this.blockUntil.buy, blockAskUntil: this.blockUntil.sell, pullUntil: this.pullUntil,
        dayPnl: this.dayEq0 != null && price ? this.equity(price) - this.dayEq0 : 0, openWidened: this.openWidened,
      },
      openOrders: this.orders.map((o) => ({ id: o.id, side: o.side, price: o.price, qty: o.qty, type: "auto" })),
      fills: this.fills.slice(0, 50),
      inventoryView: inventoryMetrics(this, price),
    };
  }
}

module.exports = { InventoryEngine, computeParams, buildQuotes, roundTo, DEFAULTS, applyLots, applyCaps, inventoryMetrics };
