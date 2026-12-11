// ============================================================
//  BOOK  —  book.js
//  Runs a portfolio of inventory-aware grids like a market-making desk:
//   • one InventoryEngine per ticker, sharing one broker connection
//   • firm limits: gross exposure, net beta-adjusted exposure, firm daily loss, firm kill switch
//   • tail beta hedge in an index ETF (SPY short, or long SH inverse ETF when shorting isn't allowed):
//     only the beta-dollars ABOVE a band are hedged, re-checked every `everyMin` minutes
//     (backtest: a tight hedge cancels the grid's mean-reversion edge; a tail hedge keeps it)
//   • every order, fill, decision change, firm event and a 5-min snapshot go to the Recorder
// ============================================================
const { InventoryEngine, roundTo } = require("./inventory-engine");
const { tune } = require("./self-tuner");

/** One shared open-orders call per loop instead of one per ticker (broker rate limits). */
class LoopCache {
  constructor(ex) { this.ex = ex; this.open = null; }
  reset() { this.open = null; }
  wrap() {
    const self = this, ex = this.ex;
    return new Proxy(ex, {
      get(target, prop) {
        if (prop === "fetchOpenOrders") return async (sym) => {
          if (!self.open) self.open = await ex.fetchOpenOrders();
          return self.open.filter((o) => !sym || o.symbol === sym);
        };
        const v = target[prop];
        return typeof v === "function" ? v.bind(target) : v;
      },
    });
  }
}

function betaOf(a, b) {
  // a, b: [[ts, o, h, l, c, v], ...]; align on timestamps, 1-min log returns, skip gaps > 5 min
  const mb = new Map(b.map((x) => [x[0], x[4]]));
  const xs = [], ys = [];
  for (let i = 1; i < a.length; i++) {
    const t0 = a[i - 1][0], t1 = a[i][0];
    if (t1 - t0 > 5 * 60e3 || !mb.has(t0) || !mb.has(t1)) continue;
    ys.push(Math.log(a[i][4] / a[i - 1][4])); xs.push(Math.log(mb.get(t1) / mb.get(t0)));
  }
  if (xs.length < 200) return { beta: 1, n: xs.length };
  const mx = xs.reduce((p, c) => p + c, 0) / xs.length, my = ys.reduce((p, c) => p + c, 0) / ys.length;
  let cov = 0, vx = 0;
  for (let i = 0; i < xs.length; i++) { cov += (xs[i] - mx) * (ys[i] - my); vx += (xs[i] - mx) ** 2; }
  return { beta: vx > 0 ? Math.max(0, Math.min(3, cov / vx)) : 1, n: xs.length };
}

class Book {
  constructor(cfg) {
    const { exchange, venue, symbols, notionalPerStep = 2000, engineOptions = {}, firm = {}, hedge = {},
            recorder = null, log = console.log, alert = async () => {}, selfTune = true, clock = () => Date.now() } = cfg;
    this.venue = venue; this.raw = exchange; this.cache = new LoopCache(exchange); this.ex = this.cache.wrap();
    this.symbols = [...new Set(symbols.map((s) => s.trim().toUpperCase()).filter(Boolean))];
    this.step$ = notionalPerStep; this.engineOptions = engineOptions; this.log = log; this.alert = alert;
    this.rec = recorder; this.selfTune = selfTune; this.now = clock;
    const S = notionalPerStep;
    this.firm = { maxGrossUsd: firm.maxGrossUsd ?? 30 * S, maxNetUsd: firm.maxNetUsd ?? 10 * S,
                  dayLossUsd: firm.dayLossUsd ?? 0.5 * S, killUsd: firm.killUsd ?? 1.0 * S };
    const demo = venue === "demo";
    this.hedgeCfg = { enabled: hedge.enabled !== false, mode: hedge.mode || "short",
                      symbol: hedge.symbol || (demo ? "IDX" : "SPY"), inverseSymbol: hedge.inverseSymbol || "SH",
                      bandUsd: hedge.bandUsd ?? (hedge.bandSteps ?? 5) * S, everyMin: hedge.everyMin ?? 30 };
    if (demo) this.hedgeCfg.mode = "short";                     // demo index proxy has no inverse ETF
    this.engines = new Map(); this.betas = {}; this.prices = {};
    this.hedge = { pos: {}, cash: 0, fees: 0, lastCheck: 0, lastTarget: 0, trades: 0 };
    this.running = false; this.killed = false; this.dayStopped = false; this.dayEq0 = null; this.dayKey = null;
    this.limitState = { reason: null, kind: null }; this.series = []; this.events = []; this.lastSnap = 0;
    this.sessionsSinceTune = 0; this.prevPhase = null; this.phase = null;
    this.perSymbol = cfg.perSymbol || {};
    this.label = cfg.label || "book";
    this.directives = null;
    this.onFill = cfg.onFill || null;
  }

  _event(kind, text, level = "warn") {
    const e = { ts: new Date(this.now()).toISOString(), kind, text };
    this.events.unshift(e); if (this.events.length > 100) this.events.pop();
    this.rec?.record("firm", null, { kind, text }, this.now());
    this.log(`[BOOK] ${text}`, level);
  }

  hooksFor() {
    const rec = this.rec, now = this.now;
    return {
      fill: (sym, d) => { rec?.record("fill", sym, { ...d, book: this.label }, now()); this.onFill?.(sym, d); },
      order: (sym, d) => rec?.record("order", sym, d, now()),
      decision: (sym, d) => rec?.record("decision", sym, d, now()),
    };
  }

  async start() {
    this.running = true;
    if (this.raw.loadSymbol) for (const s of this.symbols) await this.raw.loadSymbol(s);
    if (this.hedgeCfg.enabled && this.raw.loadSymbol) {
      await this.raw.loadSymbol(this.hedgeCfg.symbol);
      if (this.hedgeCfg.mode === "inverse") await this.raw.loadSymbol(this.hedgeCfg.inverseSymbol);
    }
    const session = this.raw.sessionGuard ? this.raw.sessionGuard({ warmupMin: 5, reduceMin: 20, flattenMin: 5 }) : null;
    this.session = session;
    for (const sym of this.symbols) {
      const m = this.raw.market(sym);
      const market = { tickSize: m.precision?.price || 0.01, stepSize: m.precision?.amount || 1, minQty: m.limits?.amount?.min || 0,
                       minNotional: m.limits?.cost?.min || 0, makerFee: m.maker, takerFee: m.taker };
      const extra = this.perSymbol[sym] || {};
      const opts = { ...this.engineOptions, ...extra, notionalPerStep: extra.notionalPerStep || this.step$, wholeUnits: true, session, clock: this.now, hooks: this.hooksFor(),
        rungPrices: extra.rungs || null, spacingFloor: extra.portal ? 0 : (extra.spacing || 0),
        portalSpacing: extra.portal ? extra.spacing : 0, targetMult: extra.targetMult || 1,
        fixedQty: extra.qty || 0, halfLifeMin: extra.halfLifeMin || 0, invCapUsd: extra.invCapUsd || 0,
        invCapShares: extra.invCapShares || 0, nameBudgetUsd: extra.nameBudgetUsd || 0, wallExitMult: extra.wallExitMult || 0,
        progressiveClose: extra.progressiveClose !== false && !!extra.portal };
      if (this.engineOptions.longOnly === false && m.shortable === false) opts.longOnly = true;
      const eng = new InventoryEngine({ exchange: this.ex, symbol: sym, market, options: opts,
        log: (msg, lvl) => this.log(`[${sym}] ${msg}`, lvl) });
      this.engines.set(sym, eng);
    }
    await this.refreshBetas();
    if (this.selfTune) await this.tuneAll("start");
    const tk = await this._prices();
    const share = this.firm.maxGrossUsd / Math.max(1, this.engines.size);      // pre-trade budget from the first order
    for (const [sym, eng] of this.engines) {
      eng.ext = { blockBid: false, blockAsk: false, reduceOnly: false, reason: null, budget: share };
      const extra = this.perSymbol[sym] || {};
      if (extra.anchor) eng.anchor = extra.anchor;
      eng.riskCtx = extra.riskCtx || null;
      await eng.init(tk[sym]);
      if (extra.anchor) eng.anchor = extra.anchor;
    }
    this._event("start", `Book started: ${this.symbols.join(", ")} | $${this.step$}/order | gross ≤ $${this.firm.maxGrossUsd}, net ≤ $${this.firm.maxNetUsd} | hedge ${this.hedgeCfg.enabled ? `${this.hedgeCfg.mode === "inverse" ? this.hedgeCfg.inverseSymbol + " (inverse)" : this.hedgeCfg.symbol} above $${this.hedgeCfg.bandUsd}` : "off"}`, "success");
  }

  async refreshBetas() {
    if (!this.hedgeCfg.enabled && !this.firm.maxNetUsd) return;
    try {
      const idx = await this.raw.fetchOHLCV(this.hedgeCfg.symbol, "1m", undefined, 2000);
      for (const sym of this.symbols) {
        const a = await this.raw.fetchOHLCV(sym, "1m", undefined, 2000);
        this.betas[sym] = betaOf(a, idx);
      }
      this.log(`[BOOK] betas vs ${this.hedgeCfg.symbol}: ${Object.entries(this.betas).map(([s, b]) => `${s} ${b.beta.toFixed(2)}`).join(", ")}`);
    } catch (e) {
      for (const sym of this.symbols) this.betas[sym] = this.betas[sym] || { beta: 1, n: 0 };
      this.log(`[BOOK] beta estimate failed (${e.message}) — using 1.0`, "warn");
    }
  }

  async tuneAll(reason) {
    for (const [sym, eng] of this.engines) {
      try {
        const since = this.now() - 35 * 86400e3;
        const bars = this.raw.fetchHistory ? await this.raw.fetchHistory(sym, since) : [];
        const r = tune(bars, eng.o, { tickSize: eng.tickSize, stepSize: eng.stepSize }, { session: true, lookback: 20 });
        const top = (r.table || []).slice(0, 3).map((x) => `k${x.params.kSpacing}/cap${x.params.capSteps}/skew${x.params.skew}: ${x.pnl >= 0 ? "+" : ""}${x.pnl.toFixed(0)}`).join(" | ");
        if (r.trade) { eng.applyTuning(r.best, { reason, sessions: r.sessions, top }); eng.setPaused(false); }
        else { eng.tuning = { reason, sessions: r.sessions, top, params: null, ts: new Date(this.now()).toISOString() }; eng.setPaused(true, r.reason); }
      } catch (e) { this.log(`[${sym}] self-tune failed: ${e.message}`, "warn"); }
    }
    this.sessionsSinceTune = 0;
  }

  async _prices() {
    const syms = [...this.symbols];
    if (this.hedgeCfg.enabled) { syms.push(this.hedgeCfg.symbol); if (this.hedgeCfg.mode === "inverse") syms.push(this.hedgeCfg.inverseSymbol); }
    let tk;
    if (this.raw.fetchTickers) tk = await this.raw.fetchTickers(syms);
    else { tk = {}; for (const s of syms) tk[s] = await this.raw.fetchTicker(s); }
    for (const s of syms) if (tk[s]?.last) this.prices[s] = tk[s].last;
    return this.prices;
  }

  // ---------- exposures ----------
  exposures() {
    let gross = 0, net = 0, netBeta = 0;
    const rows = {};
    for (const [sym, eng] of this.engines) {
      const px = this.prices[sym] || eng.lastPrice || 0, pos = eng.q * px, b = this.betas[sym]?.beta ?? 1;
      gross += Math.abs(pos); net += pos; netBeta += pos * b;
      rows[sym] = { pos, beta: b };
    }
    const hedgeBeta = this.hedgeBetaDollars();
    // pre-trade view: resting orders that ADD risk counted as if already filled (worst case)
    let pendBuy$ = 0, pendSell$ = 0;
    for (const eng of this.engines.values()) {
      const b = this.betas[eng.symbol]?.beta ?? 1;
      for (const o of eng.orders) {
        const rem = (o.qty - (o.filledSeen || 0)) * o.price;
        if (o.side === "buy" && eng.q >= 0) pendBuy$ += rem * b;
        if (o.side === "sell" && eng.q <= 0) pendSell$ += rem * b;
      }
    }
    const projGross = gross + pendBuy$ + pendSell$;
    return { gross, net, netBeta, hedgeBeta, netAfterHedge: netBeta + hedgeBeta, rows,
             projGross, projLong: netBeta + hedgeBeta + pendBuy$, projShort: netBeta + hedgeBeta - pendSell$ };
  }
  hedgeBetaDollars() {
    let v = 0;
    for (const [sym, q] of Object.entries(this.hedge.pos)) {
      const px = this.prices[sym] || 0;
      v += q * px * (sym === this.hedgeCfg.inverseSymbol ? -1 : 1);
    }
    return v;
  }
  hedgePnl() { let v = this.hedge.cash; for (const [s, q] of Object.entries(this.hedge.pos)) v += q * (this.prices[s] || 0); return v; }
  firmPnl() { let v = this.hedgePnl(); for (const eng of this.engines.values()) v += eng.equity(this.prices[eng.symbol] || eng.lastPrice || 0); return v; }

  // ---------- firm limits -> throttle every grid ----------
  applyLimits(x) {
    let ext = { blockBid: false, blockAsk: false, reduceOnly: false, reason: null };
    // pre-trade gross: the WORST CASE (all resting risk-adding orders filled) must stay under the limit
    const F = this.firm, was = this.limitState.reason || "";
    // hysteresis: a limit that is on stays on until the exposure is back under 90% of it
    const g = was.startsWith("gross") ? 0.9 : 1, nl = was.includes("net long") ? 0.9 : 1, ns = was.includes("net short") ? 0.9 : 1;
    // (the per-grid risk budget below keeps gross + resting risk-adding orders within the limit before orders are sent;
    //  this backstop makes every grid reduce-only if ACTUAL gross still reaches the limit, e.g. after price jumps)
    if (x.gross >= g * F.maxGrossUsd) ext = { ...ext, reduceOnly: true, reason: `gross $${Math.round(x.gross)} ≥ $${F.maxGrossUsd}` };
    else {
      // net: actual beta-adjusted exposure after the hedge (pending orders are already bounded by the gross budget)
      if (x.netAfterHedge >= nl * F.maxNetUsd) ext = { ...ext, blockBid: true, reason: `net long $${Math.round(x.netAfterHedge)} ≥ $${F.maxNetUsd}` };
      else if (x.netAfterHedge <= -ns * F.maxNetUsd) ext = { ...ext, blockAsk: true, reason: `net short $${Math.round(-x.netAfterHedge)} ≥ $${F.maxNetUsd}` };
    }
    if (this.dayStopped) ext = { ...ext, reduceOnly: true, reason: "firm daily loss limit" };
    if (ext.reason !== this.limitState.reason) {
      if (ext.reason) this._event("limit", `Firm limit: ${ext.reason} → ${ext.reduceOnly ? "all grids reduce-only" : ext.blockBid ? "no new buys anywhere" : "no new sells anywhere"}`);
      else if (this.limitState.reason) this._event("limit", "Firm limits clear — grids back to normal", "success");
      this.limitState = { reason: ext.reason };
    }
    // share the remaining gross headroom across grids; each grid keeps what it already has resting
    const head = Math.max(0, F.maxGrossUsd - x.projGross), n = Math.max(1, this.engines.size);
    for (const eng of this.engines.values()) {
      let mine = 0;
      for (const o of eng.orders) if ((o.side === "buy" && eng.q >= 0) || (o.side === "sell" && eng.q <= 0)) mine += (o.qty - (o.filledSeen || 0)) * o.price;
      eng.ext = { ...ext, budget: ext.reduceOnly ? 0 : mine + head / n };
    }
    this._applyDirectives();
  }

  _applyDirectives() {
    if (!this.directives) return;
    for (const [sym, d] of Object.entries(this.directives)) {
      const eng = this.engines.get(sym);
      if (!eng) continue;
      if (d.rungs) eng.o.rungPrices = d.rungs;
      if (d.spacing) eng.o.spacingFloor = d.spacing;
      if (d.anchor) eng.anchor = d.anchor;
      eng.riskCtx = d.riskCtx || null;
      if (d.mode === "paused") eng.setPaused(true, d.reason);
      else if (d.mode === "reduce-only") { eng.setPaused(false); eng.ext = { ...eng.ext, reduceOnly: true, reason: d.reason }; }
      else if (d.mode === "running") eng.setPaused(false);
    }
  }

  // ---------- tail beta hedge ----------
  async hedgeStep(x, phase) {
    const H = this.hedgeCfg; if (!H.enabled) return;
    const now = this.now();
    if (phase === "flatten" || phase === "closed" || this.killed) {
      if (Object.values(this.hedge.pos).some((q) => q)) await this._hedgeTo({}, "close");
      return;
    }
    if (phase !== "open" && phase !== "closing") return;
    if (now - this.hedge.lastCheck < H.everyMin * 60e3) return;
    this.hedge.lastCheck = now;
    const E = x.netBeta, band = H.bandUsd;
    const excess = Math.abs(E) > band ? E - Math.sign(E) * band : 0;
    const want = {};
    const pIdx = this.prices[H.symbol];
    if (excess && pIdx) {
      if (H.mode === "inverse" && excess > 0) { const pInv = this.prices[H.inverseSymbol]; if (pInv) want[H.inverseSymbol] = Math.round(excess / pInv); }
      else want[H.symbol] = -Math.round(excess / pIdx);       // short index vs long book (or long index vs short book)
    }
    this.hedge.lastTarget = -excess;
    const curr$ = this.hedgeBetaDollars(), want$ = -excess;
    if (Math.abs(want$ - curr$) < 0.25 * this.step$ && !(excess === 0 && Object.values(this.hedge.pos).some((q) => q))) return;
    const usd = (v) => (v < 0 ? "−$" : "$") + Math.abs(Math.round(v)).toLocaleString("en-US");
    await this._hedgeTo(want, excess ? `book beta-dollars ${usd(E)} vs band ±${usd(band)}` : "back inside band");
  }

  async _hedgeTo(want, why) {
    const syms = new Set([...Object.keys(this.hedge.pos), ...Object.keys(want)]);
    for (const s of syms) {
      const cur = this.hedge.pos[s] || 0, tgt = want[s] || 0, d = tgt - cur;
      if (!d) continue;
      const side = d > 0 ? "buy" : "sell";
      try {
        const r = await this.raw.createOrder(s, "market", side, Math.abs(d));
        const px = parseFloat(r.average || r.price || this.prices[s]); const q = parseFloat(r.filled || Math.abs(d));
        const fee = px * q * 0.00003;
        this.hedge.cash -= (side === "buy" ? 1 : -1) * px * q + fee; this.hedge.fees += fee;
        this.hedge.pos[s] = cur + (side === "buy" ? q : -q); this.hedge.trades++;
        this.rec?.record("hedge", s, { side, qty: q, price: px, position: this.hedge.pos[s], why }, this.now());
        this._event("hedge", `Hedge ${side} ${q} ${s} @ ${px.toFixed(2)} → position ${this.hedge.pos[s]} (${why})`, "info");
      } catch (e) { this._event("hedge-error", `Hedge order failed for ${s}: ${e.message}`, "error"); }
    }
  }

  // ---------- firm P&L limits ----------
  async firmRisk(phase) {
    const pnl = this.firmPnl();
    const key = phase === "open" && ["closed", "warmup", "flatten", null].includes(this.prevPhase) ? this.now() : this.dayKey;
    if (key !== this.dayKey || this.dayEq0 == null) { this.dayKey = key; this.dayEq0 = pnl; this.dayStopped = false; }
    const day = pnl - this.dayEq0;
    if (!this.dayStopped && this.firm.dayLossUsd && day <= -this.firm.dayLossUsd) {
      this.dayStopped = true;
      this._event("day-stop", `Firm daily loss $${day.toFixed(0)} hit limit $${this.firm.dayLossUsd} — flattening everything until next session`, "error");
      await this.flattenAll("firm daily loss");
      await this.alert(`🛑 Firm daily loss limit hit (${day.toFixed(0)}). Book flattened until next session.`);
    }
    if (!this.killed && this.firm.killUsd && pnl <= -this.firm.killUsd) {
      this.killed = true;
      this._event("kill", `Firm kill switch: total P&L $${pnl.toFixed(0)} ≤ −$${this.firm.killUsd} — flattening and stopping the book`, "error");
      await this.flattenAll("firm kill switch");
      await this.stop("firm kill switch");
      await this.alert(`🛑 Firm kill switch hit (${pnl.toFixed(0)}). Book flattened and stopped.`);
    }
    return { pnl, day };
  }

  // ---------- main loop ----------
  async step() {
    if (!this.running) return;
    this.cache.reset();
    await this._prices();
    let phase = "open";
    if (this.session) { try { phase = (await this.session()).phase; } catch (_) { phase = "closed"; } }
    if (this.prevPhase && this.prevPhase !== "closed" && phase === "closed") {
      this.sessionsSinceTune++;
      if (this.selfTune && this.sessionsSinceTune >= 10) await this.tuneAll("every 10 sessions");
      await this.refreshBetas();
    }
    const x = this.exposures();
    this.applyLimits(x);
    for (const [sym, eng] of this.engines) {
      try { await eng.step(this.prices[sym]); } catch (e) { this.log(`[${sym}] step error: ${e.message}`, "error"); }
    }
    const x2 = this.exposures();
    await this.hedgeStep(x2, phase);
    const { pnl, day } = await this.firmRisk(phase);
    this.phase = phase; this.prevPhase = phase;
    const t = this.now();
    this.series.push({ t, pnl: +pnl.toFixed(2), gross: Math.round(x2.gross), net: Math.round(x2.netBeta), hedge: Math.round(x2.hedgeBeta) });
    if (this.series.length > 3000) this.series.splice(0, this.series.length - 3000);
    if (t - this.lastSnap >= 5 * 60e3) { this.lastSnap = t; this.rec?.record("snapshot", null, this.snapshot(x2, pnl, day), t); }
  }

  snapshot(x, pnl, day) {
    const grids = {};
    for (const [sym, eng] of this.engines) grids[sym] = { q: eng.q, price: this.prices[sym], pnl: +eng.equity(this.prices[sym] || 0).toFixed(2), action: eng.lastAction };
    return { firm: { pnl: +pnl.toFixed(2), day: +day.toFixed(2), gross: Math.round(x.gross), netBeta: Math.round(x.netBeta), netAfterHedge: Math.round(x.netAfterHedge) },
             hedge: { pnl: +this.hedgePnl().toFixed(2), pos: { ...this.hedge.pos } }, grids };
  }

  async flattenAll(why) {
    for (const [sym, eng] of this.engines) { try { await eng.flatten(this.prices[sym], why); } catch (e) { this.log(`[${sym}] flatten failed: ${e.message}`, "error"); } }
    if (Object.values(this.hedge.pos).some((q) => q)) await this._hedgeTo({}, why);
  }
  async flattenOne(sym, why) { const eng = this.engines.get(sym); if (eng) await eng.flatten(this.prices[sym], why); }

  async stop(why = "manual stop") {
    this.running = false;
    for (const eng of this.engines.values()) { try { await eng.cancelAll(); } catch (_) {} }
    this._event("stop", `Book stopped (${why}). Resting orders cancelled; positions left as they are.`, "warn");
  }

  state() {
    const x = this.exposures(), pnl = this.firmPnl();
    const grids = [...this.engines.entries()].map(([sym, eng]) => {
      const st = eng.state();
      return { symbol: sym, price: this.prices[sym], beta: this.betas[sym]?.beta ?? 1, position$: x.rows[sym]?.pos ?? 0,
               ...(({ options, ...rest }) => rest)(st),
               limits: st.options ? { nameBudgetUsd: st.options.nameBudgetUsd || 0, invCapUsd: st.options.invCapUsd || 0,
                 halfLifeMin: st.options.halfLifeMin || 0, wallExitMult: st.options.wallExitMult || 0, capSteps: st.options.capSteps ?? null } : null };
    });
    return {
      running: this.running, killed: this.killed, dayStopped: this.dayStopped, venue: this.venue, phase: this.phase,
      clockNow: this.now(), symbols: this.symbols, stepUsd: this.step$,
      firm: { ...this.firm, pnl, day: this.dayEq0 != null ? pnl - this.dayEq0 : 0, gross: x.gross, net: x.net, netBeta: x.netBeta,
              netAfterHedge: x.netAfterHedge, limit: this.limitState.reason },
      hedge: { ...this.hedgeCfg, pos: this.hedge.pos, beta$: x.hedgeBeta, pnl: this.hedgePnl(), fees: this.hedge.fees,
               trades: this.hedge.trades, lastCheck: this.hedge.lastCheck, target$: this.hedge.lastTarget,
               prices: { [this.hedgeCfg.symbol]: this.prices[this.hedgeCfg.symbol], [this.hedgeCfg.inverseSymbol]: this.prices[this.hedgeCfg.inverseSymbol] } },
      grids, series: this.series.slice(-900), events: this.events.slice(0, 50), records: this.rec?.status() || null,
    };
  }
}

module.exports = { Book, betaOf };
