"use strict";
/**
 * Options market-making PAPER trader. Runs on the server 24/7; never sends an order anywhere.
 *
 * Every cycle, per market (BTC, ETH, SOL on Deribit; US stocks via Alpaca during market hours):
 *  1. Read the live option chain (omm.js) and post our bid/offer on every quotable option (same rules as the dashboard).
 *  2. Paper fills, decided on the NEXT live read (conservative: the market has to come to our price):
 *       - market ask <= our bid, or a new trade printed at <= our bid  -> we bought at our bid
 *       - market bid >= our offer, or a new trade printed at >= our offer -> we sold at our offer
 *  3. Hedge net delta with the perpetual (crypto) or shares (stocks):
 *       now if |delta $| > 3 x band; otherwise every 30 min if |delta $| > half the band. Band = 2% of capital.
 *  4. Limits: per-option position, net vega 1.5% of capital per vol point, gamma 5% per 1% move;
 *     daily loss 2% of capital -> stop quoting that market until tomorrow.
 *  5. Mark to market, settle expired options at intrinsic, save state to data/omm-paper.json.
 */
const fs = require("fs"), path = require("path");
const { black76, RULES } = require("./omm");
const { leanQuote, LEAN } = require("./omm-lean");

const DEF_QTY = { BTC: 0.1, ETH: 1, SOL: 1 };
const HEDGE_COST = { deribit: 2e-4, alpaca: 0.005 };       // crypto: 2 bp of notional; stocks: $0.005 per share
const HEDGE_EVERY_MS = 30 * 60e3;
const US_PER_CYCLE = Math.max(1, Math.min(4, +process.env.OMM_US_PER_CYCLE || 2));
// The most liquid US option names (index ETFs, mega caps, high-volume single stocks). Override with OMM_US=SYM,SYM,...
const LIQUID_US = ["SPY", "QQQ", "IWM", "DIA", "AAPL", "NVDA", "TSLA", "AMD", "AMZN", "META", "MSFT", "GOOGL", "GOOG", "NFLX", "AVGO",
  "MU", "PLTR", "COIN", "MSTR", "SMCI", "INTC", "BA", "JPM", "BAC", "C", "WFC", "GS", "XOM", "CVX", "UBER", "SHOP", "SNOW", "CRM",
  "ORCL", "ADBE", "PYPL", "SQ", "DIS", "NKE", "WMT", "COST", "HD", "LLY", "UNH", "PFE", "MRNA", "ARM", "TSM", "BABA", "SOFI",
  "RIVN", "LCID", "F", "GM", "HOOD", "MARA", "RIOT", "XLF", "XLE", "GLD", "SLV", "TLT", "SMH", "SOXL", "TQQQ"];

function nyNow(t = Date.now()) {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", weekday: "short", hour: "2-digit", minute: "2-digit", year: "numeric", month: "2-digit", day: "2-digit", hour12: false })
    .formatToParts(new Date(t)).map((x) => [x.type, x.value]));
  return { wd: p.weekday, min: (+p.hour % 24) * 60 + +p.minute, date: `${p.year}-${p.month}-${p.day}` };
}
const usOpen = (t) => { const n = nyNow(t); return !["Sat", "Sun"].includes(n.wd) && n.min >= 9 * 60 + 35 && n.min < 15 * 60 + 55; };

class OptionsPaperTrader {
  constructor({ desk, file = path.join(__dirname, "data", "omm-paper.json"), log = () => {}, crypto = ["BTC", "ETH", "SOL"],
    stocks = (process.env.OMM_US ? process.env.OMM_US.split(",") : LIQUID_US).map((s) => s.trim().toUpperCase()).filter(Boolean),
    capital = +process.env.OMM_CAPITAL || 100000, hasAlpaca = false, fetch = null } = {}) {
    Object.assign(this, { desk, file, log, capital });
    this.fetch = fetch || ((m) => desk.snapshot(m.venue, m.symbol));
    this.markets = [...crypto.map((s) => ({ venue: "deribit", symbol: s })), ...(hasAlpaca ? stocks.map((s) => ({ venue: "alpaca", symbol: s })) : [])];
    this.noAlpaca = !hasAlpaca;
    this.state = this._load(); this.running = false; this.timer = null; this.usIdx = 0; this.heldIdx = 0; this.lastSave = 0;
  }

  _blank(m) {
    return { venue: m.venue, symbol: m.symbol, cash: 0, pos: {}, hedge: { units: 0, lastAt: 0, n: 0 }, quotes: {}, seen: {},
      fees: 0, hedgeCost: 0, capture: 0, captureVega: 0, fills: [], nFills: 0, daily: {}, dayStart: null, dayKey: null,
      halted: null, equity: 0, delta: 0, vega: 0, gamma: 0, theta: 0, spot: null, lastRun: null, error: null, started: Date.now() };
  }
  _load() {
    try { const s = JSON.parse(fs.readFileSync(this.file, "utf8")); if (s && s.markets) return s; } catch (_) {}
    return { markets: {}, created: Date.now() };
  }
  _save(force) {
    if (!force && Date.now() - this.lastSave < 20e3) return;
    try { fs.mkdirSync(path.dirname(this.file), { recursive: true }); fs.writeFileSync(this.file + ".tmp", JSON.stringify(this.state)); fs.renameSync(this.file + ".tmp", this.file); this.lastSave = Date.now(); }
    catch (e) { this.log(`[OMM-PAPER] save failed: ${e.message}`, "error"); }
  }
  book(m) { const k = `${m.venue}:${m.symbol}`; return (this.state.markets[k] ||= this._blank(m)); }

  start() {
    if (this.running) return; this.running = true; this.state.running = true; this._save(true);
    this.log(`[OMM-PAPER] started: ${this.markets.map((m) => m.symbol).join(", ")}${this.noAlpaca ? " (US stocks off: no Alpaca keys)" : ""}`, "info");
    const loop = async () => {
      if (!this.running) return;
      try { await this.cycle(); } catch (e) { this.log(`[OMM-PAPER] ${e.message}`, "error"); }
      this.timer = setTimeout(loop, 5000);
    };
    loop();
  }
  stop() { this.running = false; this.state.running = false; clearTimeout(this.timer); this._save(true); this.log("[OMM-PAPER] stopped", "warn"); }
  reset() { this.state = { markets: {}, created: Date.now(), running: this.running }; this._save(true); }

  async cycle() {
    const now = Date.now(), crypto = this.markets.filter((m) => m.venue === "deribit"), us = this.markets.filter((m) => m.venue === "alpaca");
    const todo = [...crypto];
    if (us.length && usOpen(now)) {
      // Alpaca allows ~200 data calls a minute, so US names are visited in turn: every 5 s, the next name with an
      // open position (so hedges and fills stay current) plus the next US_PER_CYCLE names from the whole list.
      const held = us.filter((m) => Object.keys(this.book(m).pos).length);
      if (held.length) { todo.push(held[this.heldIdx++ % held.length]); }
      for (let k = 0, tries = 0; k < US_PER_CYCLE && tries < us.length; tries++) {
        const m = us[this.usIdx++ % us.length], b = this.book(m);
        if (b.skipUntil && now < b.skipUntil) continue;             // no options / repeated errors: back off 30 min
        if (!todo.includes(m)) { todo.push(m); k++; }
      }
    }
    for (const m of todo) {
      const b = this.book(m);
      try { const snap = await this.fetch(m); this.step(b, snap, now); b.error = null; b.errN = 0; b.skipUntil = null; }
      catch (e) { b.error = e.message; b.errN = (b.errN || 0) + 1; if (m.venue === "alpaca" && b.errN >= 3 && !Object.keys(b.pos).length) b.skipUntil = now + 30 * 60e3; }
    }
    this._save(false);
  }

  /** one live read for one market: fills -> settle -> limits -> hedge -> mark -> new quotes */
  step(b, snap, now) {
    const lim = { vega: 0.015 * this.capital, gamma: 0.05 * this.capital, band: 0.02 * this.capital, day: 0.02 * this.capital };
    const qty = b.venue === "deribit" ? (DEF_QTY[b.symbol] || 1) : 1, maxPos = 3 * qty;
    const opts = Object.fromEntries((snap.options || []).map((o) => [o.name, o]));
    const S = snap.spot, H = snap.hedgePrice || S; b.spot = S; b.hedgePrice = H; b.lastRun = now;
    const dayKey = b.venue === "alpaca" ? nyNow(now).date : new Date(now).toISOString().slice(0, 10);

    // 1. fills against the quotes we posted last time
    for (const [name, q] of Object.entries(b.quotes)) {
      const o = opts[name]; if (!o) continue;
      const prev = b.seen[name] || {};
      const newTrade = o.last != null && (o.lastTs != null ? o.lastTs > q.at : (o.vol24 != null && prev.vol24 != null && o.vol24 > prev.vol24 && o.last !== prev.last));
      if (q.bid != null && ((o.ask != null && o.ask <= q.bid) || (newTrade && o.last <= q.bid))) this._fill(b, o, +1, q.bid, q.qty, now);
      else if (q.ask != null && ((o.bid != null && o.bid >= q.ask) || (newTrade && o.last >= q.ask))) this._fill(b, o, -1, q.ask, q.qty, now);
    }
    for (const o of snap.options || []) b.seen[o.name] = { last: o.last, vol24: o.vol24 };

    // 2. settle expired options at intrinsic value
    for (const [name, p] of Object.entries(b.pos)) {
      if (now < p.expiryMs) continue;
      const intr = Math.max(0, p.call ? S - p.strike : p.strike - S);
      b.cash += p.qty * intr * p.mult; this._log(b, now, `expired ${name} at intrinsic ${intr.toFixed(2)}`, 0);
      delete b.pos[name];
    }

    // 3. greeks of the book (per contract greeks from the live chain; Black-76 if the option is off the board)
    let delta = 0, gamma = 0, vega = 0, theta = 0, optVal = 0;
    for (const [name, p] of Object.entries(b.pos)) {
      const o = opts[name];
      if (o) { p.mark = o.mark; p.iv = o.iv || p.iv; Object.assign(p, { d: o.delta, g: o.gamma, v: o.vega, th: o.theta }); }
      else {
        const T = Math.max(0, (p.expiryMs - now) / (365 * 86400e3)), g = black76(S, p.strike, T, p.iv || 0.6, p.call);
        p.mark = g.price; Object.assign(p, { d: g.delta * p.mult, g: g.gamma * p.mult, v: g.vega * p.mult, th: g.theta * p.mult });
      }
      delta += p.qty * p.d; gamma += p.qty * p.g; vega += p.qty * p.v; theta += p.qty * p.th; optVal += p.qty * p.mark * p.mult;
    }

    // 4. hedge with the perpetual / shares
    const net = delta + b.hedge.units, netUsd = net * S;
    const urgent = Math.abs(netUsd) > RULES.urgentBandMult * lim.band, due = now - b.hedge.lastAt >= HEDGE_EVERY_MS && Math.abs(netUsd) > 0.5 * lim.band;
    if (urgent || due) {
      let tr = -net; if (b.venue === "alpaca") tr = Math.round(tr);
      if (tr !== 0) {
        const cost = b.venue === "alpaca" ? Math.abs(tr) * HEDGE_COST.alpaca : Math.abs(tr) * H * HEDGE_COST.deribit;
        b.cash -= tr * H + cost; b.hedgeCost += cost; b.hedge.units += tr; b.hedge.n++;
        this._log(b, now, `hedge ${tr > 0 ? "buy" : "sell"} ${Math.abs(tr).toFixed(b.venue === "alpaca" ? 0 : 4)} ${b.venue === "alpaca" ? "shares" : b.symbol + " perp"} @ ${H.toFixed(2)} (${urgent ? "urgent" : "30-min check"})`, -cost);
      }
      b.hedge.lastAt = now;
    }

    // 5. mark to market, daily P&L, loss limit
    b.equity = b.cash + optVal + b.hedge.units * H;
    Object.assign(b, { delta: delta + b.hedge.units, gamma, vega, theta, nPos: Object.keys(b.pos).length });
    if (b.dayKey !== dayKey) { b.dayKey = dayKey; b.dayStart = b.equity; b.halted = null; }
    b.daily[dayKey] = +(b.equity - b.dayStart).toFixed(2);
    const keys = Object.keys(b.daily).sort(); if (keys.length > 120) delete b.daily[keys[0]];
    if (!b.halted && b.daily[dayKey] < -lim.day) { b.halted = `daily loss ${b.daily[dayKey].toFixed(0)} beyond −${lim.day}`; this._log(b, now, `stopped quoting: ${b.halted}`, 0); }

    // 6. new quotes: lean for inventory / IV vs RV, pull on fast moves, then skip sides that would breach limits
    const move = b.lastS != null ? Math.abs(S - b.lastS) : null; b.lastS = S;
    b.quotes = {}; b.pulledNow = 0;
    if (b.halted || (b.venue === "alpaca" && !usOpen(now))) return;
    const quotable = (snap.options || []).filter((o) => o.quote?.ok);
    const maxVega = Math.max(1e-9, ...quotable.map((o) => Math.abs(o.vega)));
    const fast = b.fastUntil != null && now < b.fastUntil;
    for (const o of quotable) {
      const have = b.pos[o.name]?.qty || 0;
      const lq = leanQuote(o, { bookVega: vega, vegaLimit: lim.vega, maxVega, posQty: have, maxPos, ivMinusRv: snap.ivMinusRv, move, fast });
      if (lq.pulled) { b.pulledNow++; continue; }
      if (!lq.ok) continue;
      const canBuy = lq.bid != null && have + qty <= maxPos + 1e-9 && Math.abs(vega + qty * o.vega) <= lim.vega && Math.abs(gamma + qty * o.gamma) * S * S * 0.01 <= lim.gamma;
      const canSell = lq.ask != null && have - qty >= -maxPos - 1e-9 && Math.abs(vega - qty * o.vega) <= lim.vega && Math.abs(gamma - qty * o.gamma) * S * S * 0.01 <= lim.gamma;
      if (canBuy || canSell) b.quotes[o.name] = { bid: canBuy ? lq.bid : null, ask: canSell ? lq.ask : null, qty, at: now, S, shift: lq.shift };
    }
    if (b.pulledNow) {
      b.pulled = (b.pulled || 0) + b.pulledNow; b.fastUntil = now + LEAN.fastMs;
      this._log(b, now, `fast market: ${b.symbol} moved ${move.toFixed(2)}; pulled ${b.pulledNow} quotes, double edge for 60 s`, 0);
    }
    b.nQuotes = Object.keys(b.quotes).length; b.fast = fast || !!b.pulledNow;
  }

  _fill(b, o, side, px, qty, now) {
    const fee = (o.feeUsd / 2) * qty;                          // feeUsd is per contract round trip
    b.cash -= side * px * qty * o.mult + fee; b.fees += fee; b.nFills++;
    const edge = side * (o.mark - px) * qty * o.mult;            // spread captured vs fair value at the moment of the fill
    b.capture += edge; b.captureVega += Math.abs(o.vega * qty);
    const p = (b.pos[o.name] ||= { qty: 0, strike: o.strike, call: o.call, expiryMs: o.expiryMs, mult: o.mult, iv: o.iv, avg: 0 });
    const nq = p.qty + side * qty;
    if (Math.sign(p.qty) === side || p.qty === 0) p.avg = (p.avg * Math.abs(p.qty) + px * qty) / Math.abs(nq);
    p.qty = +nq.toFixed(6); if (Math.abs(p.qty) < 1e-9) delete b.pos[o.name];
    this._log(b, now, `${side > 0 ? "bought" : "sold"} ${qty} ${o.name} @ ${px.toFixed(2)} (fair ${o.mark.toFixed(2)}, edge ${edge >= 0 ? "+" : ""}${edge.toFixed(2)}, fee ${fee.toFixed(2)})`, edge - fee);
    delete b.quotes[o.name];
  }
  _log(b, t, msg, usd) { b.fills.unshift({ t, msg, usd: +(+usd).toFixed(2) }); if (b.fills.length > 300) b.fills.length = 300; }

  summary() {
    const markets = this.markets.map((m) => {
      const b = this.book(m), days = Math.max(1, Object.keys(b.daily).length);
      return { key: `${m.venue}:${m.symbol}`, venue: m.venue, symbol: m.symbol, equity: +b.equity.toFixed(2), today: b.daily[b.dayKey] ?? 0,
        fills: b.nFills, fees: +b.fees.toFixed(2), hedgeCost: +b.hedgeCost.toFixed(2), capture: +b.capture.toFixed(2),
        captureVolPts: b.captureVega > 0 ? +(b.capture / b.captureVega).toFixed(2) : null, capturePerDay: +(b.capture / days).toFixed(2), days,
        delta: +(b.delta || 0).toFixed(4), vega: +(b.vega || 0).toFixed(2), gamma1pct: +((b.gamma || 0) * (b.spot || 0) ** 2 * 0.01).toFixed(2), theta: +(b.theta || 0).toFixed(2),
        positions: b.nPos || 0, quotes: b.nQuotes || 0, pulled: b.pulled || 0, fast: !!b.fast, hedges: b.hedge.n, halted: b.halted, error: b.error, lastRun: b.lastRun, spot: b.spot,
        marketOpen: m.venue === "deribit" ? true : usOpen(Date.now()), daily: b.daily };
    });
    const act = (m) => (m.venue === "deribit" ? 2e9 : 0) + m.positions * 1e6 + m.fills * 1e3 + m.quotes;
    markets.sort((a, b) => act(b) - act(a));
    const usM = markets.filter((m) => m.venue === "alpaca");
    const us = { names: usM.length, quoting: usM.filter((m) => m.quotes > 0).length, withFills: usM.filter((m) => m.fills > 0).length,
      equity: +usM.reduce((a, m) => a + m.equity, 0).toFixed(2), today: +usM.reduce((a, m) => a + (m.today || 0), 0).toFixed(2), open: usOpen(Date.now()) };
    return { running: this.running, capital: this.capital, startedAt: this.state.created, noAlpaca: this.noAlpaca, markets, us,
      total: { equity: +markets.reduce((a, m) => a + m.equity, 0).toFixed(2), today: +markets.reduce((a, m) => a + (m.today || 0), 0).toFixed(2), fills: markets.reduce((a, m) => a + m.fills, 0) } };
  }
  detail(key) {
    const b = this.state.markets[key]; if (!b) return null;
    return { ...this.summary().markets.find((m) => m.key === key), hedgeUnits: b.hedge.units, hedgePrice: b.hedgePrice,
      pos: Object.entries(b.pos).map(([name, p]) => ({ name, qty: p.qty, avg: p.avg, mark: p.mark, pnl: (p.mark - p.avg) * p.qty * p.mult, delta: p.d * p.qty, vega: p.v * p.qty, expiryMs: p.expiryMs })),
      log: b.fills.slice(0, 60) };
  }
}

module.exports = { OptionsPaperTrader, usOpen, LIQUID_US };
