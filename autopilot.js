// ============================================================
//  AUTOPILOT  —  autopilot.js
//  Decides every day, on its own, which tickers get a grid, then starts and stops the book.
//
//  Rules (from backtest/regime_bt.py, select_wf.py, regime_rules.py — 18 stocks, 2023, walk-forward):
//   1. SELECT BY EDGE PER FILL ("markout"): replay the grid (same engine rules, conservative fills) over the
//      last `lookback` sessions of that ticker and measure, for every fill, where the price was 5 minutes later
//      (in our favour, basis points). Trade the name only if that average is above -0.25 bp; rank by it.
//      Walk-forward (backtest/markout_wf.py): OOS -1,255 -> +440 with 60 sessions, positive in all 9 settings
//      tried (+127..+867), versus +174 for the previous rule (replay P&L > 0). selectBy:"pnl" keeps the old rule.
//   2. SKIP EARNINGS: never run a grid on an earnings reaction day.
//   3. GEX (optional, not backtested): when the filter is on, skip names whose dealer gamma is negative.
//   4. Day-by-day "will it be choppy" forecasts from price features were tested and did NOT hold up
//      out-of-sample, so they are shown for information only and never used to select.
//  Timing: selection ~15 min before the open (or at once if started during the session); the book
//  goes flat by the close (engine session rules) and is stopped; the next day starts over.
// ============================================================
const { splitSessions, replay } = require("./self-tuner");
const signals = require("./signals");
const { computeGex } = require("./gex");
const RB = require("./rulebook");

const nyDay = (ms) => new Date(ms).toLocaleDateString("en-CA", { timeZone: "America/New_York" });

class Autopilot {
  constructor(cfg) {
    Object.assign(this, {
      exchange: cfg.exchange, venue: cfg.venue, universe: cfg.universe, maxNames: cfg.maxNames || RB.SELECTION.maxNames,
      lookback: cfg.lookback || RB.SELECTION.lookback, minSessions: cfg.minSessions || 20, gexFilter: !!cfg.gexFilter,
      selectBy: cfg.selectBy === "pnl" ? "pnl" : "markout", minMarkoutBp: cfg.minMarkoutBp ?? RB.SELECTION.minMarkoutBp,
      engineOptions: cfg.engineOptions || {}, step: cfg.step || 2000,
      startBook: cfg.startBook, stopBook: cfg.stopBook, getBook: cfg.getBook,
      log: cfg.log || (() => {}), alert: cfg.alert || (() => {}),
      now: cfg.now || (() => Date.now()),
    });
    this.running = false; this.phase = "idle"; this.busy = false;
    this.selectedFor = null; this.selection = null; this.history = []; this.events = [];
    this.guard = this.exchange.sessionGuard ? this.exchange.sessionGuard({ warmupMin: 5, reduceMin: 20, flattenMin: 5 }) : null;
    this.prevPhase = null;
  }

  _event(text, level = "info") {
    this.events.unshift({ ts: new Date(this.now()).toISOString(), text, level }); this.events = this.events.slice(0, 60);
    this.log(`[AUTOPILOT] ${text}`, level);
  }

  start() { this.running = true; this.phase = "waiting"; this._event(`On: ${this.universe.length} tickers, up to ${this.maxNames} grids a day, ${this.lookback}-session ${this.selectBy === "markout" ? "edge-per-fill" : "replay P&L"} test${this.gexFilter ? ", GEX filter on" : ""}.`, "success"); }
  async stop(why = "switched off") {
    this.running = false; this.phase = "idle";
    const b = this.getBook(); if (b?.running) await this.stopBook(`autopilot ${why}`);
    this._event(`Off (${why}).`, "warn");
  }

  /** Score every ticker in the universe and pick today's grids. */
  async select(reason) {
    this.phase = "selecting"; const t0 = Date.now(), now = this.now(), day = nyDay(now);
    this._event(`Selecting for ${day} (${reason})…`);
    const cal = this.venue === "demo" ? null : await signals.loadCalendar(this.log).catch(() => null);
    const rows = [];
    for (const sym of this.universe) {
      const r = { symbol: sym, replayPnl: null, t: null, sessions: 0, earnings: null, gex: null, eligible: false, reason: "" };
      try {
        if (this.exchange.loadSymbol) await this.exchange.loadSymbol(sym);
        const m = this.exchange.market(sym);
        const market = { tickSize: m.precision?.price || 0.01, stepSize: m.precision?.amount || 1, minQty: m.limits?.amount?.min || 0,
                         makerFee: m.maker, takerFee: m.taker };
        const bars = await this.exchange.fetchHistory(sym, now - Math.ceil(this.lookback * 1.6 + 10) * 86400e3);
        const sess = splitSessions(bars, { session: true }).filter((s) => s.length >= 150);
        // only completed sessions (today's partial session is excluded)
        const done = sess.filter((s) => nyDay(s[s.length - 1][0]) !== day || s.length >= 385);
        const use = done.slice(-this.lookback), warm = done.length > use.length ? done[done.length - use.length - 1] : [];
        r.sessions = use.length;
        const px = bars.length ? bars[bars.length - 1][4] : null; r.price = px;
        if (use.length >= Math.min(this.minSessions, this.lookback)) {
          const opts = { ...this.engineOptions, notionalPerStep: this.step, wholeUnits: true, makerFee: market.makerFee ?? 0.00003, takerFee: market.takerFee ?? 0.00003 };
          const mk = { sum: 0, n: 0 };
          const d = replay(use, { ...opts, _markouts: mk }, market, { session: true, warm });
          r.markoutBp = mk.n ? +(mk.sum / mk.n).toFixed(2) : null; r.replayFills = mk.n;
          const sum = d.reduce((a, b) => a + b, 0), mean = sum / d.length, sd = Math.sqrt(d.reduce((a, b) => a + (b - mean) ** 2, 0) / d.length);
          r.replayPnl = +sum.toFixed(2); r.t = sd > 0 ? +(mean / sd * Math.sqrt(d.length)).toFixed(2) : 0;
          r.posDays = +(d.filter((x) => x > 0).length / d.length * 100).toFixed(0);
          // information only (did not predict out-of-sample): how choppy were the last 5 sessions
          const er = (s) => { let p = 0; for (let i = 1; i < s.length; i++) p += Math.abs(s[i][4] - s[i - 1][4]); return p ? Math.abs(s[s.length - 1][4] - s[0][4]) / p : 0; };
          r.chop5 = +(1 - use.slice(-5).reduce((a, s) => a + er(s), 0) / Math.min(5, use.length)).toFixed(3);
          // average daily $ volume for the GEX reading
          r.adv = use.slice(-20).reduce((a, s) => a + s.reduce((x, b) => x + b[4] * (b[5] || 0), 0), 0) / Math.min(20, use.length);
        }
        if (cal) r.earnings = signals.earningsStatus(sym, cal, day);
        if (this.venue === "alpaca" && px) {
          try { r.gex = await computeGex(this.exchange, sym, px, { adv: r.adv || null, now }); }
          catch (e) { r.gex = { ok: false, note: e.message.slice(0, 160) }; }
        }
        // decision
        if (r.replayPnl == null) r.reason = `Only ${r.sessions} sessions of history (needs ${Math.min(this.minSessions, this.lookback)}).`;
        else if (this.selectBy === "markout" && (r.replayFills || 0) < RB.SELECTION.minFills) r.reason = `Too few replayed fills (${r.replayFills || 0}) to measure edge per fill.`;
        else if (this.selectBy === "markout" && r.markoutBp <= this.minMarkoutBp)
          r.reason = `No edge per fill: 5 min after our fills the price was ${Math.abs(r.markoutBp)} bp ${r.markoutBp < 0 ? "against" : "for"} us on average (needs above ${this.minMarkoutBp} bp).`;
        else if (this.selectBy === "pnl" && r.replayPnl <= 0) r.reason = `No edge: last ${r.sessions} sessions replay ${r.replayPnl >= 0 ? "+" : "−"}$${Math.abs(r.replayPnl).toFixed(0)}.`;
        else if (r.earnings?.level === "red") r.reason = r.earnings.text;
        else if (this.gexFilter && r.gex?.ok && r.gex.net < 0) r.reason = `Negative GEX (dealers short gamma): moves tend to run.`;
        else { r.eligible = true; r.reason = this.selectBy === "markout"
          ? `Edge per fill ${r.markoutBp >= 0 ? "+" : ""}${r.markoutBp} bp over ${r.replayFills} replayed fills (${r.sessions} sessions).`
          : `Edge: last ${r.sessions} sessions replay +$${r.replayPnl.toFixed(0)} (t ${r.t}).`; }
      } catch (e) { r.reason = `Data error: ${e.message.slice(0, 140)}`; }
      rows.push(r);
    }
    const key = this.selectBy === "markout" ? "markoutBp" : "replayPnl";
    const picks = rows.filter((r) => r.eligible).sort((a, b) => b[key] - a[key]).slice(0, this.maxNames);
    for (const r of rows) r.selected = picks.includes(r);
    for (const r of rows) if (r.eligible && !r.selected) r.reason += ` Ranked below the top ${this.maxNames}.`;
    this.selection = { day, at: new Date(now).toISOString(), reason, tookMs: Date.now() - t0, rows, picks: picks.map((r) => r.symbol) };
    this.history.unshift({ day, picks: this.selection.picks }); this.history = this.history.slice(0, 30);
    this.selectedFor = day;
    this._event(picks.length ? `Picked ${picks.map((r) => r.symbol).join(", ")} for ${day}.` : `No ticker passed today — sitting out ${day}.`, picks.length ? "success" : "warn");
    this.alert(`🤖 Autopilot ${day}: ${picks.length ? "grids on " + picks.map((r) => r.symbol).join(", ") : "sitting out (no ticker passed)"}`);
    return picks.map((r) => r.symbol);
  }

  /** Called every loop tick. */
  async tick() {
    if (!this.running || this.busy) return;
    this.busy = true;
    try {
      const book = this.getBook(), g = this.guard ? await this.guard() : { phase: "open" };
      const now = this.now(), day = nyDay(now);
      // end of session: book is flat (engine rules) -> stop it
      if (book?.running && g.phase === "closed" && this.prevPhase && this.prevPhase !== "closed") {
        const pnl = book.firmPnl ? book.firmPnl() : null;
        await this.stopBook("autopilot: session over"); this.phase = "waiting";
        if (this.history[0] && pnl != null) this.history[0].pnl = +pnl.toFixed(2);
        this._event(`Session over${pnl != null ? ` (${pnl >= 0 ? "+" : "−"}$${Math.abs(pnl).toFixed(2)})` : ""}. Grids stopped flat; next selection before the next open.`);
      }
      if (!this.getBook()?.running) {
        let selectNow = false, why = "";
        if (g.phase !== "closed" && this.selectedFor !== day) { selectNow = true; why = "market open"; }
        else if (g.phase === "closed" && g.nextOpen) {
          const mins = (Date.parse(g.nextOpen) - now) / 60e3, openDay = nyDay(Date.parse(g.nextOpen));
          if (mins <= 15 && this.selectedFor !== openDay) { selectNow = true; why = "15 minutes before the open"; }
        }
        if (selectNow) {
          const picks = await this.select(why);
          if (picks.length) { await this.startBook(picks); this.phase = "trading"; }
          else this.phase = "sitting out";
        } else if (this.venue === "demo" && this.exchange.advance) this.exchange.advance();   // move the replay clock while no book runs
        else if (this.phase !== "sitting out") this.phase = "waiting";
      } else this.phase = "trading";
      this.prevPhase = g.phase;
    } catch (e) { this._event(`Error: ${e.message}`, "error"); }
    finally { this.busy = false; }
  }

  state() {
    return { running: this.running, phase: this.phase, venue: this.venue, universe: this.universe, maxNames: this.maxNames,
             lookback: this.lookback, gexFilter: this.gexFilter, selectBy: this.selectBy, minMarkoutBp: this.minMarkoutBp, selection: this.selection, history: this.history, events: this.events.slice(0, 25),
             totalPnl: +this.history.reduce((s, h) => s + (h.pnl || 0), 0).toFixed(2),
             clockNow: this.now() };
  }
}

module.exports = { Autopilot };
