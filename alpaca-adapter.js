// ============================================================
//  ALPACA ADAPTER  —  alpaca-adapter.js
//  Makes Alpaca (US stocks) look like the small part of ccxt the bot uses:
//    loadMarkets, market, fetchTicker, fetchOHLCV, fetchOpenOrders,
//    fetchOrder, createOrder, createLimitOrder, cancelOrder, cancelAllOrders
//  plus sessionGuard() for market hours / end-of-day flattening.
//
//  Env:  ALPACA_KEY_ID, ALPACA_SECRET_KEY,
//        ALPACA_PAPER=true (default)   ALPACA_FEED=iex (free) | sip (paid)
//  Uses Node 18+ global fetch — no extra npm packages.
// ============================================================

const SEC_FEE   = 0.0000278;   // SEC Section 31 fee on sells (rate changes; check current rate)
const TAF_SHARE = 0.000166;    // FINRA TAF per share sold (capped per trade)

class AlpacaAdapter {
  constructor({ keyId, secret, paper = true, feed = "iex", fetchImpl = globalThis.fetch }) {
    if (!keyId || !secret) throw new Error("ALPACA_KEY_ID / ALPACA_SECRET_KEY missing in .env");
    this.id = "alpaca";
    this.trading = paper ? "https://paper-api.alpaca.markets" : "https://api.alpaca.markets";
    this.data = "https://data.alpaca.markets";
    this.feed = feed; this.paper = paper; this._fetch = fetchImpl;
    this.headers = { "APCA-API-KEY-ID": keyId, "APCA-API-SECRET-KEY": secret, "Content-Type": "application/json" };
    this.markets = {}; this._clock = null; this._clockAt = 0;
  }

  async _req(base, path, { method = "GET", body } = {}) {
    const r = await this._fetch(base + path, { method, headers: this.headers, body: body ? JSON.stringify(body) : undefined });
    const txt = await r.text();
    let j = null; try { j = txt ? JSON.parse(txt) : null; } catch (_) {}
    if (!r.ok) throw new Error(`Alpaca ${method} ${path} -> ${r.status} ${j?.message || txt.slice(0, 200)}`);
    return j;
  }

  // ---------- markets ----------
  /** All active, tradable US equities/ETFs: [{symbol, name, exchange}] (cached by the caller). */
  async listAssets() {
    const j = await this._req(this.trading, "/v2/assets?status=active&asset_class=us_equity");
    return j.filter((x) => x.tradable).map((x) => ({ symbol: x.symbol, name: x.name, exchange: x.exchange }));
  }
  async loadMarkets() { return this.markets; }
  async _loadAsset(symbol) {
    if (this.markets[symbol]) return this.markets[symbol];
    const a = await this._req(this.trading, `/v2/assets/${encodeURIComponent(symbol)}`);
    if (!a.tradable) throw new Error(`${symbol} is not tradable on Alpaca`);
    this.markets[symbol] = { symbol, info: a, shortable: !!(a.shortable && a.easy_to_borrow),
      precision: { price: 0.01, amount: 1 }, limits: { amount: { min: 1 }, cost: { min: 1 } },
      maker: 0.00003, taker: 0.00003 };   // ≈ regulatory fees per side, commission-free
    return this.markets[symbol];
  }
  market(symbol) {
    const m = this.markets[symbol];
    if (!m) throw new Error(`call loadSymbol('${symbol}') first`);
    // sub-$1 stocks quote in $0.0001
    if (this._last?.[symbol] != null && this._last[symbol] < 1) m.precision.price = 0.0001;
    return m;
  }
  async loadSymbol(symbol) { await this._loadAsset(symbol); await this.fetchTicker(symbol); return this.market(symbol); }

  // ---------- data ----------
  async fetchTicker(symbol) {
    const t = await this._req(this.data, `/v2/stocks/${encodeURIComponent(symbol)}/trades/latest?feed=${this.feed}`);
    const last = t?.trade?.p;
    if (!last) throw new Error(`no last trade for ${symbol}`);
    this._last = { ...(this._last || {}), [symbol]: last };
    return { symbol, last, timestamp: Date.parse(t.trade.t) };
  }

  /** Latest trade for many symbols in one call (book mode). */
  async fetchTickers(symbols) {
    const out = {};
    for (let i = 0; i < symbols.length; i += 100) {
      const chunk = symbols.slice(i, i + 100).map(encodeURIComponent).join(",");
      const j = await this._req(this.data, `/v2/stocks/trades/latest?symbols=${chunk}&feed=${this.feed}`);
      for (const [sym, tr] of Object.entries(j?.trades || {})) {
        out[sym] = { symbol: sym, last: tr.p, timestamp: Date.parse(tr.t) };
        this._last = { ...(this._last || {}), [sym]: tr.p };
      }
    }
    return out;
  }

  /** ccxt shape: [[ts, o, h, l, c, v], ...] oldest first. Regular-session bars only. */
  async fetchOHLCV(symbol, timeframe = "1m", since, limit = 300) {
    const start = new Date(Date.now() - 7 * 86400e3).toISOString();
    const q = `timeframe=1Min&limit=${Math.min(10000, limit)}&feed=${this.feed}&sort=desc&start=${start}`;
    const j = await this._req(this.data, `/v2/stocks/${encodeURIComponent(symbol)}/bars?${q}`);
    const bars = (j?.bars || []).map((b) => [Date.parse(b.t), b.o, b.h, b.l, b.c, b.v]);
    return bars.reverse();
  }

  /** All 1-minute bars since `sinceMs`, regular session (09:30-16:00 ET) only, paged. */
  async fetchHistory(symbol, sinceMs) {
    const fmt = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", hour12: false });
    const out = []; let token = null;
    do {
      let q = `timeframe=1Min&limit=10000&feed=${this.feed}&sort=asc&start=${new Date(sinceMs).toISOString()}`;
      if (token) q += `&page_token=${encodeURIComponent(token)}`;
      const j = await this._req(this.data, `/v2/stocks/${encodeURIComponent(symbol)}/bars?${q}`);
      for (const b of j?.bars || []) {
        const ts = Date.parse(b.t);
        const [hh, mm] = fmt.format(ts).split(":").map(Number);
        const mins = (hh % 24) * 60 + mm;
        if (mins >= 570 && mins < 960) out.push([ts, b.o, b.h, b.l, b.c, b.v]);   // 09:30 <= t < 16:00 ET
      }
      token = j?.next_page_token || null;
    } while (token);
    return out;
  }

  // ---------- orders ----------
  _map(o) {
    const st = o.status;
    const status = st === "filled" ? "closed"
      : ["canceled", "expired", "rejected", "replaced", "done_for_day", "stopped", "suspended"].includes(st) ? "canceled" : "open";
    return { id: o.id, symbol: o.symbol, side: o.side, type: o.type, status,
      price: o.limit_price != null ? parseFloat(o.limit_price) : undefined,
      amount: parseFloat(o.qty), filled: parseFloat(o.filled_qty || 0),
      average: o.filled_avg_price != null ? parseFloat(o.filled_avg_price) : undefined, info: o };
  }
  async fetchOpenOrders(symbol) {
    const q = symbol ? `&symbols=${encodeURIComponent(symbol)}` : "";
    const j = await this._req(this.trading, `/v2/orders?status=open&limit=500${q}`);
    return j.map((o) => this._map(o));
  }
  async fetchOrder(id) { return this._map(await this._req(this.trading, `/v2/orders/${id}`)); }

  async createOrder(symbol, type, side, amount, price, params = {}) {
    const body = { symbol, side, type, qty: String(amount), time_in_force: "day" };
    if (type === "limit") body.limit_price = String(price);
    // Alpaca has no post-only flag; quotes are already kept on the passive side of last price.
    const o = this._map(await this._req(this.trading, "/v2/orders", { method: "POST", body }));
    if (type === "market") {             // wait briefly for the fill so PnL uses the real price
      for (let i = 0; i < 10 && o.status !== "closed"; i++) {
        await new Promise((r) => setTimeout(r, 300));
        Object.assign(o, await this.fetchOrder(o.id));
      }
    }
    if (side === "sell" && o.filled) {
      const px = o.average || price || 0;
      o.fee = { cost: o.filled * px * SEC_FEE + Math.min(8.30, o.filled * TAF_SHARE), currency: "USD" };
    }
    return o;
  }
  createLimitOrder(symbol, side, amount, price) { return this.createOrder(symbol, "limit", side, amount, price); }
  async cancelOrder(id) {
    try { await this._req(this.trading, `/v2/orders/${id}`, { method: "DELETE" }); }
    catch (e) { if (!/404|422/.test(e.message)) throw e; }   // already filled / gone
    return { id };
  }
  /** Only THIS symbol — Alpaca's DELETE /v2/orders would cancel every symbol in the account. */
  async cancelAllOrders(symbol) {
    const open = await this.fetchOpenOrders(symbol);
    for (const o of open) await this.cancelOrder(o.id);
    return open;
  }

  // ---------- session ----------
  async clock() {
    if (!this._clock || Date.now() - this._clockAt > 5 * 60e3) {
      this._clock = await this._req(this.trading, "/v2/clock"); this._clockAt = Date.now();
    }
    return this._clock;
  }
  /**
   * Returns an async function for InventoryEngine.options.session.
   *   warmupMin  : don't quote for the first N minutes after the open
   *   reduceMin  : last N minutes before close -> reduce-only quotes
   *   flattenMin : last N minutes before close -> cancel all + market-flatten
   * Uses Alpaca's clock, so holidays and early closes are handled.
   */
  sessionGuard({ warmupMin = 5, reduceMin = 20, flattenMin = 5 } = {}) {
    return async () => {
      let c = await this.clock();
      const now = Date.now();
      let nextClose = Date.parse(c.next_close), nextOpen = Date.parse(c.next_open);
      let isOpen = c.is_open;
      // cached clock may be stale across a boundary -> refresh
      if ((isOpen && now >= nextClose) || (!isOpen && now >= nextOpen)) {
        this._clockAt = 0; c = await this.clock();
        nextClose = Date.parse(c.next_close); nextOpen = Date.parse(c.next_open); isOpen = c.is_open;
      }
      if (!isOpen) return { phase: "closed", nextOpen: c.next_open };
      const minsToClose = (nextClose - now) / 60e3;
      const sinceOpenGuess = 390 - minsToClose;   // regular 6.5h session (early-close days just skip the warm-up)
      if (minsToClose <= flattenMin) return { phase: "flatten", minsToClose };
      if (minsToClose <= reduceMin) return { phase: "closing", minsToClose };
      if (sinceOpenGuess >= 0 && sinceOpenGuess < warmupMin) return { phase: "warmup", minsToClose };
      return { phase: "open", minsToClose };
    };
  }
}

module.exports = { AlpacaAdapter };
