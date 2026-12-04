// ============================================================
//  DEMO EXCHANGE  —  demo-exchange.js
//  Replays REAL 1-minute bars as a fake broker so the dashboard, engines,
//  book and hedge can run without API keys. One advance() = one market minute.
//
//  Data: test/demo_book.json.gz — 21 sessions (Mar–Apr 2023) for AAPL, MSFT,
//  NVDA, TSLA, AMZN, JPM, XOM, KO on one shared clock, plus IDX: an
//  equal-weight index of 18 S&P 500 stocks used as the demo hedge instrument.
//
//  Fills (conservative, same as the backtests): a resting limit order fills only
//  if the bar trades THROUGH it by one tick. Market orders fill at the bar close
//  +/- one tick. Each session is followed by a short "closed" gap so session
//  counting, end-of-day flattening and the self-tuner behave as in live trading.
// ============================================================
const path = require("path");
const fs = require("fs");
const zlib = require("zlib");

let DATA = null;
function load(file) {
  if (!DATA) DATA = JSON.parse(zlib.gunzipSync(fs.readFileSync(file)).toString("utf8"));
  return DATA;
}

class DemoExchange {
  constructor({ file = path.join(__dirname, "test", "demo_book.json.gz"), symbol = "TSLA", startSession = 10 } = {}) {
    this.id = "demo"; this.paper = true; this.feed = "replay";
    this.symbol = symbol;
    const d = load(file);
    this.t = d.t; this.bars = d.symbols; this.symbols = Object.keys(d.symbols);
    // session boundaries on gaps > 30 min
    this.sess = []; let s0 = 0;
    for (let i = 1; i <= this.t.length; i++) {
      if (i === this.t.length || this.t[i] - this.t[i - 1] > 30 * 60e3) { this.sess.push([s0, i - 1]); s0 = i; }
    }
    this.si = Math.min(startSession, this.sess.length - 1); this.i = this.sess[this.si][0];
    this.loopOffset = 0; this.closedTicks = 0;
    this.orders = new Map(); this.oid = 0;
  }

  // ---- clock / replay ----
  _ts(i = this.i) { return this.t[i] + this.loopOffset; }
  now() { return this.closedTicks > 0 ? this._ts() + 30 * 60e3 : this._ts(); }
  _bar(sym, i = this.i) { const b = this.bars[sym]; if (!b) throw new Error(`demo has no data for ${sym} (available: ${this.symbols.join(", ")})`); return b[i]; }
  price(sym = this.symbol) { return this._bar(sym)[3]; }

  advance() {
    if (this.closedTicks > 0) {
      this.closedTicks--;
      if (this.closedTicks === 0) {
        this.si++;
        if (this.si >= this.sess.length) {                     // wrap around, later in time
          this.loopOffset += this.t[this.t.length - 1] - this.t[0] + 86400e3; this.si = 0;
        }
        this.i = this.sess[this.si][0];
      }
      return;
    }
    if (this.i >= this.sess[this.si][1]) {                     // session over: DAY orders expire
      for (const o of this.orders.values()) if (o.status === "open") o.status = "canceled";
      this.closedTicks = 3; return;
    }
    this.i++;
    for (const o of this.orders.values()) {
      if (o.status !== "open") continue;
      const [, hi, lo] = this._bar(o.symbol);
      if ((o.side === "buy" && lo <= o.price - 0.01) || (o.side === "sell" && hi >= o.price + 0.01)) {
        o.status = "closed"; o.filled = o.amount; o.average = o.price;
      }
    }
  }

  sessionGuard({ warmupMin = 5, reduceMin = 20, flattenMin = 5 } = {}) {
    return async () => {
      if (this.closedTicks > 0) return { phase: "closed" };
      const [a, b] = this.sess[this.si], k = this.i - a, minsToClose = b - this.i;
      if (minsToClose < flattenMin) return { phase: "flatten", minsToClose };
      if (minsToClose < reduceMin) return { phase: "closing", minsToClose };
      if (k < warmupMin) return { phase: "warmup", minsToClose };
      return { phase: "open", minsToClose };
    };
  }

  // ---- ccxt-like surface ----
  async loadMarkets() { return Object.fromEntries(this.symbols.map((s) => [s, this.market(s)])); }
  async loadSymbol(sym = this.symbol) { return this.market(sym); }
  market(sym = this.symbol) {
    if (!this.bars[sym]) throw new Error(`demo has no data for ${sym} (available: ${this.symbols.filter((s) => s !== "IDX").join(", ")})`);
    return { symbol: sym, precision: { price: 0.01, amount: 1 }, limits: { amount: { min: 1 }, cost: { min: 1 } },
             maker: 0.00003, taker: 0.00003, shortable: true };
  }
  async fetchTicker(sym = this.symbol) { return { symbol: sym, last: this.price(sym), timestamp: this.now() }; }
  async fetchTickers(syms) { const o = {}; for (const s of syms) o[s] = await this.fetchTicker(s); return o; }
  _hist(sym) {
    const out = [], b = this.bars[sym];
    for (let i = 0; i <= this.i; i++) out.push([this._ts(i), b[i][0], b[i][1], b[i][2], b[i][3], 0]);
    return out;
  }
  async fetchOHLCV(sym = this.symbol, tf, since, limit = 300) { return this._hist(sym).slice(-limit); }
  async fetchHistory(sym = this.symbol, sinceMs) { return this._hist(sym).filter((x) => x[0] >= sinceMs); }
  async fetchOpenOrders(sym) { return [...this.orders.values()].filter((o) => o.status === "open" && (!sym || o.symbol === sym)); }
  async fetchOrder(id) { const o = this.orders.get(String(id)); if (!o) throw new Error("order not found"); return o; }
  async createOrder(sym, type, side, amount, price) {
    if (this.closedTicks > 0) throw new Error("market closed");
    const id = String(++this.oid);
    if (type === "market") {
      const px = +(this.price(sym) + (side === "buy" ? 0.01 : -0.01)).toFixed(2);
      const o = { id, symbol: sym, side, type, amount, filled: amount, average: px, price: px, status: "closed" };
      this.orders.set(id, o); return o;
    }
    const o = { id, symbol: sym, side, type, amount, price, filled: 0, status: "open" };
    this.orders.set(id, o); return o;
  }
  createLimitOrder(sym, side, amount, price) { return this.createOrder(sym, "limit", side, amount, price); }
  async cancelOrder(id) { const o = this.orders.get(String(id)); if (o && o.status === "open") o.status = "canceled"; return { id }; }
  async cancelAllOrders(sym) { for (const o of this.orders.values()) if (o.status === "open" && (!sym || o.symbol === sym)) o.status = "canceled"; return []; }
}

module.exports = { DemoExchange };
