// ============================================================
//  PAPER BROKER  —  paper-broker.js
//  Keyless simulated US-equity broker.
//
//  Prices: Yahoo chart (same free source Stat Arb uses through yfinance),
//  unless a test injects bars. Fills: fill-model.js (trade-through, slippage
//  on market orders, regulatory fee, queue haircut). State: Postgres when
//  DATABASE_URL is set, else a JSON file. Restarts reload positions.
//  Resting orders are cleared on load; the grid quotes again. Positions stay.
// ============================================================
const fs = require("fs");
const path = require("path");
const { COSTS, tryFill } = require("./fill-model");
const { marketPhase } = require("./market-clock");

class PaperLedger {
  constructor({ databaseUrl = process.env.DATABASE_URL, file = path.join(__dirname, "data", "paper-state.json"), log = () => {} } = {}) {
    this.url = databaseUrl || null;
    this.file = file;
    this.log = log;
    this.pool = null;
    this.mem = null;
  }
  async init() {
    if (!this.url) return this;
    try {
      const { Pool } = require("pg");
      const local = /localhost|127\.0\.0\.1/.test(this.url);
      this.pool = new Pool({ connectionString: this.url, max: 2, ssl: local ? false : { rejectUnauthorized: false } });
      await this.pool.query(`CREATE TABLE IF NOT EXISTS gd_paper_state (
        id TEXT PRIMARY KEY, data JSONB NOT NULL, updated_at TIMESTAMPTZ NOT NULL)`);
      this.log("[PAPER] Postgres ledger ready");
    } catch (e) {
      this.log(`[PAPER] Postgres ledger unavailable (${e.message}) — using ${this.file}`);
      this.pool = null;
    }
    return this;
  }
  async load(id = "book") {
    if (this.pool) {
      const r = await this.pool.query(`SELECT data FROM gd_paper_state WHERE id = $1`, [id]);
      return r.rows[0]?.data || null;
    }
    if (!fs.existsSync(this.file)) return null;
    try {
      const all = JSON.parse(fs.readFileSync(this.file, "utf8"));
      return all[id] || null;
    } catch (_) { return null; }
  }
  async save(id, data) {
    if (this.pool) {
      await this.pool.query(
        `INSERT INTO gd_paper_state (id, data, updated_at) VALUES ($1, $2::jsonb, NOW())
         ON CONFLICT (id) DO UPDATE SET data = EXCLUDED.data, updated_at = NOW()`,
        [id, JSON.stringify(data)]);
      return;
    }
    fs.mkdirSync(path.dirname(this.file), { recursive: true });
    let all = {};
    try { if (fs.existsSync(this.file)) all = JSON.parse(fs.readFileSync(this.file, "utf8")); } catch (_) {}
    all[id] = data;
    fs.writeFileSync(this.file, JSON.stringify(all));
  }
}

class PaperExchange {
  constructor({ id = "paper", costs = {}, bars = null, fetchBars = null, ledger = null, ledgerId = "portal", now = () => Date.now(), log = () => {} } = {}) {
    this.id = id;
    this.paper = true;
    this.sim = true;
    this.mode = "SIM PAPER";
    this.feed = fetchBars ? "yahoo" : "scripted";
    this.costs = { ...COSTS, ...costs };
    this.fetchBars = fetchBars;
    this.ledger = ledger;
    this.ledgerId = ledgerId;
    this.now = now;
    this.log = log;
    this.markets = {};
    this.bars = {};          // symbol -> [[ts,o,h,l,c,v]]
    this.seenTs = {};        // last bar ts already matched
    this.orders = new Map();
    this.oid = 1;
    this.pos = {};           // symbol -> { qty, avgCost, cash }
    this.cash = 0;
    this.fees = 0;
    if (bars) for (const [s, rows] of Object.entries(bars)) this._setBars(s, rows);
  }

  _setBars(sym, rows, { consume = true } = {}) {
    this.bars[sym] = rows;
    const last = rows[rows.length - 1];
    if (consume && last && this.seenTs[sym] == null) this.seenTs[sym] = last[0];
  }

  async restore() {
    if (!this.ledger) return null;
    const saved = await this.ledger.load(this.ledgerId);
    if (!saved) return null;
    this.pos = saved.pos || {};
    this.cash = saved.cash || 0;
    this.fees = saved.fees || 0;
    this.orders = new Map(); // resting orders are not carried across a restart
    return saved;
  }

  async persist() {
    if (!this.ledger) return;
    const open = [...this.orders.values()].filter((o) => o.status === "open");
    await this.ledger.save(this.ledgerId, {
      pos: this.pos, cash: this.cash, fees: this.fees,
      openOrders: open.map((o) => ({ symbol: o.symbol, side: o.side, price: o.price, amount: o.amount, filled: o.filled })),
      savedAt: new Date(this.now()).toISOString(),
    });
  }

  market(symbol) {
    return this.markets[symbol] || {
      symbol, precision: { price: 0.01, amount: 1 }, limits: { amount: { min: 1 }, cost: { min: 1 } },
      maker: this.costs.feeRate, taker: this.costs.feeRate, shortable: true,
    };
  }
  async loadSymbol(symbol) {
    this.markets[symbol] = this.market(symbol);
    if (this.fetchBars && !this.bars[symbol]) {
      try { this._setBars(symbol, await this.fetchBars(symbol, { interval: "1m", range: "5d" })); }
      catch (e) { this.log(`[PAPER] ${symbol} bars: ${e.message}`); }
    }
    return this.market(symbol);
  }
  async loadMarkets() { return this.markets; }

  lastPrice(symbol) {
    const b = this.bars[symbol];
    return b?.length ? b[b.length - 1][4] : null;
  }

  /** Test hook and the live path: a newly closed bar may fill resting limits. */
  ingestBar(symbol, bar) {
    const rows = this.bars[symbol] || (this.bars[symbol] = []);
    if (!rows.length || rows[rows.length - 1][0] !== bar[0]) rows.push(bar);
    else rows[rows.length - 1] = bar;
    this._match(symbol, bar);
  }

  _match(symbol, bar) {
    if (this.seenTs[symbol] >= bar[0]) return;
    this.seenTs[symbol] = bar[0];
    for (const o of this.orders.values()) {
      if (o.symbol !== symbol || o.status !== "open" || o.type === "market") continue;
      const left = o.amount - o.filled;
      const fill = tryFill({ side: o.side, type: "limit", price: o.price, remaining: left }, bar, this.costs);
      if (!fill) continue;
      this._apply(o, fill);
    }
  }

  _apply(o, fill) {
    o.filled += fill.qty;
    o.average = o.average ? (o.average * (o.filled - fill.qty) + fill.price * fill.qty) / o.filled : fill.price;
    o.fee = (o.fee || 0) + fill.fee;
    o.status = o.filled >= o.amount - 1e-9 ? "closed" : "open";
    const sgn = o.side === "buy" ? 1 : -1;
    const p = this.pos[o.symbol] || { qty: 0, avgCost: 0 };
    const q0 = p.qty, q1 = q0 + sgn * fill.qty;
    if (q0 === 0 || Math.sign(q0) === sgn) p.avgCost = (Math.abs(q0) * p.avgCost + fill.qty * fill.price) / Math.abs(q1);
    else if (Math.sign(q1) !== Math.sign(q0) && Math.abs(q1) > 1e-9) p.avgCost = fill.price;
    if (Math.abs(q1) < 1e-9) { p.qty = 0; p.avgCost = 0; } else p.qty = q1;
    this.pos[o.symbol] = p;
    this.cash -= sgn * fill.price * fill.qty + fill.fee;
    this.fees += fill.fee;
  }

  sessionGuard({ warmupMin = 5, reduceMin = 45, flattenMin = 5 } = {}) {
    return async () => {
      const m = marketPhase(this.now());
      if (m.phase === "closed" || m.phase === "preopen" || m.phase === "afterclose") return { phase: "closed", minsToClose: m.minsToClose, nextOpen: null };
      if (m.phase === "flatten" || (m.minsToClose != null && m.minsToClose <= flattenMin)) return { phase: "flatten", minsToClose: m.minsToClose };
      if (m.phase === "closing" || (m.minsToClose != null && m.minsToClose <= reduceMin)) return { phase: "closing", minsToClose: m.minsToClose };
      if (m.phase === "warmup") return { phase: "warmup", minsToClose: m.minsToClose };
      return { phase: "open", minsToClose: m.minsToClose };
    };
  }

  async _ensure(symbol) {
    if (!this.bars[symbol] && this.fetchBars) await this.loadSymbol(symbol);
  }

  async refresh(symbols) {
    if (!this.fetchBars) return;
    for (const s of symbols) {
      try {
        const rows = await this.fetchBars(s, { interval: "1m", range: "1d" });
        const seen = this.seenTs[s];
        this.bars[s] = rows;
        if (seen == null) { this.seenTs[s] = rows.at(-1)?.[0] || 0; continue; }
        for (const bar of rows) if (bar[0] > seen) this._match(s, bar);
      } catch (e) { this.log(`[PAPER] refresh ${s}: ${e.message}`); }
    }
  }

  async fetchTicker(symbol) {
    await this._ensure(symbol);
    const px = this.lastPrice(symbol);
    if (!(px > 0)) throw new Error(`no price for ${symbol}`);
    return { symbol, last: px, timestamp: this.bars[symbol].at(-1)[0] };
  }
  async fetchTickers(symbols) {
    await this.refresh(symbols);
    const out = {};
    for (const s of symbols) {
      try { out[s] = await this.fetchTicker(s); } catch (e) { this.log(`[PAPER] ${s}: ${e.message}`); }
    }
    return out;
  }
  async fetchOHLCV(symbol, tf, since, limit = 300) {
    await this._ensure(symbol);
    return (this.bars[symbol] || []).slice(-(limit || 300));
  }
  async fetchHistory(symbol, sinceMs = 0) {
    await this._ensure(symbol);
    return (this.bars[symbol] || []).filter((b) => b[0] >= sinceMs);
  }
  async fetchOpenOrders(symbol) {
    return [...this.orders.values()].filter((o) => o.status === "open" && (!symbol || o.symbol === symbol));
  }
  async fetchOrder(id) {
    const o = this.orders.get(String(id));
    if (!o) throw new Error("order not found");
    return o;
  }
  async createOrder(symbol, type, side, amount, price) {
    await this._ensure(symbol);
    const id = String(this.oid++);
    const o = { id, symbol, side, type, amount: +amount, price: price == null ? null : +price, filled: 0, average: null, status: "open", fee: 0 };
    this.orders.set(id, o);
    if (type === "market") {
      const px = this.lastPrice(symbol);
      if (!(px > 0)) throw new Error(`no price for ${symbol}`);
      const bar = [this.now(), px, px, px, px, 0];
      const fill = tryFill({ side, type: "market", price: px, remaining: +amount }, bar, this.costs);
      if (fill) this._apply(o, fill);
    }
    await this.persist();
    return o;
  }
  createLimitOrder(symbol, side, amount, price) { return this.createOrder(symbol, "limit", side, amount, price); }
  async cancelOrder(id) {
    const o = this.orders.get(String(id));
    if (o && o.status === "open") o.status = "canceled";
    return { id };
  }
  async cancelAllOrders(symbol) {
    for (const o of this.orders.values()) if (o.status === "open" && (!symbol || o.symbol === symbol)) o.status = "canceled";
    return [];
  }

  /** Push any bars the feed has that this book has not matched yet. */
  async poll(symbols) {
    for (const s of symbols) {
      await this._ensure(s);
      const rows = this.bars[s] || [];
      for (const bar of rows) if (!(this.seenTs[s] >= bar[0])) this._match(s, bar);
    }
    await this.persist();
  }
}

module.exports = { PaperExchange, PaperLedger };
