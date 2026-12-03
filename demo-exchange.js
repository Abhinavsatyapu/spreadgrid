// ============================================================
//  DEMO EXCHANGE  —  demo-exchange.js
//  Replays REAL 1-minute bars (test/tsla_21sessions.json: 21 TSLA sessions,
//  Mar-Apr 2023) as a fake broker so the dashboard and engine can run
//  without API keys. One call to advance() = one market minute.
//
//  Fill model (conservative, same as the backtests): a resting limit order
//  fills only if the bar trades THROUGH it by one tick. Market orders fill at
//  the bar close +/- one tick. Market hours: each session's bars, with a short
//  "closed" gap between sessions so session counting and the self-tuner work.
// ============================================================
const path = require("path");

class DemoExchange {
  constructor({ file = path.join(__dirname, "test", "tsla_21sessions.json"), symbol = "TSLA", startSession = 10 } = {}) {
    this.id = "demo"; this.paper = true; this.feed = "replay";
    this.symbol = symbol;
    const bars = require(file);
    // split into sessions on gaps > 30 min
    this.sessions = [];
    let cur = [];
    for (let i = 0; i < bars.length; i++) {
      if (i && bars[i][0] - bars[i - 1][0] > 30 * 60e3) { this.sessions.push(cur); cur = []; }
      cur.push(bars[i]);
    }
    if (cur.length) this.sessions.push(cur);
    this.si = Math.min(startSession, this.sessions.length - 1); this.k = 0;
    this.loopOffset = 0;            // shifts timestamps forward each time the replay wraps around
    this.closedTicks = 0;           // ticks spent "closed" between sessions
    this.orders = new Map(); this.oid = 0;
    this.markets = { [symbol]: { symbol, precision: { price: 0.01, amount: 1 }, limits: { amount: { min: 1 }, cost: { min: 1 } },
                                 maker: 0.00003, taker: 0.00003, shortable: true } };
  }

  // ---- clock / replay ----
  _bar() { return this.sessions[this.si][this.k]; }
  _ts(b) { return b[0] + this.loopOffset; }
  now() { return this.closedTicks > 0 ? this._ts(this._bar()) + 30 * 60e3 : this._ts(this._bar()); }
  price() { return this._bar()[4]; }

  /** Advance one minute. Returns {phase} so the server can log session boundaries. */
  advance() {
    if (this.closedTicks > 0) {                       // between sessions
      this.closedTicks--;
      if (this.closedTicks === 0) {
        this.si++; this.k = 0;
        if (this.si >= this.sessions.length) {        // wrap: replay again, later in time
          const span = this.sessions[this.sessions.length - 1].slice(-1)[0][0] - this.sessions[0][0][0];
          this.loopOffset += span + 86400e3; this.si = 0;
        }
      }
      return;
    }
    const s = this.sessions[this.si];
    if (this.k >= s.length - 1) {                     // session over -> expire DAY orders, go "closed"
      for (const o of this.orders.values()) if (o.status === "open") o.status = "canceled";
      this.closedTicks = 3; return;
    }
    this.k++;
    const [, , hi, lo] = this._bar();
    for (const o of this.orders.values()) {
      if (o.status !== "open") continue;
      if ((o.side === "buy" && lo <= o.price - 0.01) || (o.side === "sell" && hi >= o.price + 0.01)) {
        o.status = "closed"; o.filled = o.amount; o.average = o.price;
      }
    }
  }

  sessionGuard({ warmupMin = 5, reduceMin = 20, flattenMin = 5 } = {}) {
    return async () => {
      if (this.closedTicks > 0) return { phase: "closed" };
      const n = this.sessions[this.si].length, k = this.k, minsToClose = n - 1 - k;
      if (minsToClose < flattenMin) return { phase: "flatten", minsToClose };
      if (minsToClose < reduceMin) return { phase: "closing", minsToClose };
      if (k < warmupMin) return { phase: "warmup", minsToClose };
      return { phase: "open", minsToClose };
    };
  }

  // ---- ccxt-like surface ----
  async loadMarkets() { return this.markets; }
  async loadSymbol() { return this.market(this.symbol); }
  market() { return this.markets[this.symbol]; }
  async fetchTicker() { return { symbol: this.symbol, last: this.price(), timestamp: this.now() }; }
  _history() {
    const out = [];
    for (let i = 0; i < this.si; i++) for (const b of this.sessions[i]) out.push([this._ts(b), b[1], b[2], b[3], b[4], b[5]]);
    for (let j = 0; j <= this.k; j++) { const b = this.sessions[this.si][j]; out.push([this._ts(b), b[1], b[2], b[3], b[4], b[5]]); }
    return out;
  }
  async fetchOHLCV(symbol, tf, since, limit = 300) { return this._history().slice(-limit); }
  async fetchHistory(symbol, sinceMs) { return this._history().filter((b) => b[0] >= sinceMs); }
  async fetchOpenOrders() { return [...this.orders.values()].filter((o) => o.status === "open"); }
  async fetchOrder(id) { const o = this.orders.get(String(id)); if (!o) throw new Error("order not found"); return o; }
  async createOrder(symbol, type, side, amount, price) {
    const id = String(++this.oid);
    if (this.closedTicks > 0) throw new Error("market closed");
    if (type === "market") {
      const px = +(this.price() + (side === "buy" ? 0.01 : -0.01)).toFixed(2);
      const o = { id, side, type, amount, filled: amount, average: px, price: px, status: "closed" };
      this.orders.set(id, o); return o;
    }
    const o = { id, side, type, amount, price, filled: 0, status: "open" };
    this.orders.set(id, o); return o;
  }
  createLimitOrder(symbol, side, amount, price) { return this.createOrder(symbol, "limit", side, amount, price); }
  async cancelOrder(id) { const o = this.orders.get(String(id)); if (o && o.status === "open") o.status = "canceled"; return { id }; }
  async cancelAllOrders() { for (const o of this.orders.values()) if (o.status === "open") o.status = "canceled"; return []; }
}

module.exports = { DemoExchange };
