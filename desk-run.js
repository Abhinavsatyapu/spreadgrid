// ============================================================
//  DESK RUN  —  desk-run.js
//  In-process scheduler for Render Free (no separate cron).
//  Pre-open: portal scan and params. Open: start the portal book and the
//  baseline book. Intraday: re-tune on a timer and immediately when a fast
//  feed is pushed. Close: flatten (session guard) and write the journal.
//  After the close: a short incremental backtest. Restarts reload the paper ledger.
//  STRATEGY=gex_dir_v1 (default in this branch): the portal book is the GEX-directional desk
//  (gex-dir-desk.js) instead of the legacy portal grid; STRATEGY=legacy restores the old books.
// ============================================================
const { Book } = require("./book");
const { PaperExchange } = require("./paper-broker");
const { yahooBars } = require("./yahoo-feed");
const { marketPhase, canStartNewBooks } = require("./market-clock");
const D = require("./portal-desk");
const GD = require("./gex-dir-desk");

class DeskRun {
  constructor({ portal, recorder, ledger, log = () => {}, allowFixture = false, enabled = true, maxNames = 4, clock = null, market = null, strategy = null, fetchBars = null, dataDir = null } = {}) {
    this.strategy = (strategy || GD.strategyName()).toLowerCase();
    this.fetchBars = fetchBars || ((sym, q) => yahooBars(sym, q));
    this.dataDir = dataDir;
    this.portal = portal;
    this.recorder = recorder;
    this.ledger = ledger;
    this.log = log;
    this.allowFixture = allowFixture;
    this.enabled = enabled;
    this.maxNames = maxNames;
    this.states = D.paperStates();
    this.portalBook = null;
    this.baseBook = null;
    this.rows = [];
    this.liveMem = {};
    this.triggers = [];
    this.events = [];
    this.dd = { peak: 0, sizeMult: 1, haltNew: false, good: 0, dd: 0, reason: "no P&L yet" };
    this.selectedFor = null;
    this.backtestedFor = null;
    this.journalFor = null;
    this.busy = false;
    this.lastRetune = 0;
    this.halted = false;
    this.starting = false;
    this.clock = clock || (() => Date.now());
    this.market = market || ((now) => marketPhase(now));
  }

  _market() { return this.market(this.clock()); }

  _event(text, level = "info") {
    this.events.unshift({ ts: new Date().toISOString(), text, level });
    this.events = this.events.slice(0, 40);
    this.log(`[DESK] ${text}`, level);
  }

  fresh() { return this.portal.fresh(Date.now(), { allowFixture: this.allowFixture }); }

  scan() {
    const ex = this.portal.extras();
    ex.stale = !this.fresh();
    this.rows = D.scan(this.portal.zoneRows(), ex, { states: this.states, maxNames: this.maxNames, now: Date.now() });
    return this.rows;
  }

  picks() { return this.rows.filter((r) => r.eligible).slice(0, this.maxNames); }

  gexOn() { return this.strategy === "gex_dir_v1"; }

  async _books(symbols) {
    if (this.gexOn()) {
      const desk = new GD.GexDirDesk({ portal: this.portal, recorder: this.recorder, log: this.log, clock: this.clock, market: this.market,
        fetchBars: this.fetchBars, allowFixture: this.allowFixture, ...(this.dataDir ? { dataDir: this.dataDir } : {}) });
      await desk.start();
      this.portalBook = desk; this.baseBook = null;
      this._event(`Started gex_dir_v1 (paper): ${desk.universe.join(", ")}`, "success");
      return;
    }
    const fetchBars = (sym, q) => yahooBars(sym, q);
    const px = new PaperExchange({ fetchBars, ledger: this.ledger, ledgerId: "portal", log: this.log });
    const bx = new PaperExchange({ fetchBars, ledger: this.ledger, ledgerId: "baseline", log: this.log });
    await px.restore(); await bx.restore();
    const perPortal = {}, perBase = {};
    for (const r of this.picks()) {
      if (!r.plan) continue;
      perPortal[r.symbol] = {
        portal: true, spacing: r.plan.spacing, targetMult: r.plan.targetMult, qty: r.plan.qty,
        rungs: r.plan.rungs, anchor: r.plan.anchor, levels: Math.min(r.plan.levels, 6),
        halfLifeMin: 90, invCapUsd: 15000, invCapShares: 0, nameBudgetUsd: 400, wallExitMult: 2,
        riskCtx: { ...D.inventorySide(r, this.states), pw: r.pw, cw: r.cw },
      };
      if (r.baseline) perBase[r.symbol] = { spacing: r.baseline.spacing, qty: r.baseline.qty, anchor: r.baseline.anchor, levels: 3, targetMult: 1 };
    }
    const common = {
      venue: "paper", notionalPerStep: 2000, recorder: this.recorder, selfTune: false,
      log: this.log, alert: async () => {}, clock: () => Date.now(),
      engineOptions: { capSteps: 5, skew: 2, widen: 1, longOnly: false, makerFee: 0.00003, takerFee: 0.00003 },
      firm: { maxGrossUsd: 45000, maxNetUsd: 15000, dayLossUsd: 750, killUsd: 1800 },
      hedge: { enabled: false },
    };
    this.portalBook = new Book({ ...common, exchange: px, symbols, perSymbol: perPortal, label: "portal" });
    this.baseBook = new Book({ ...common, exchange: bx, symbols, perSymbol: perBase, label: "baseline" });
    await this.portalBook.start();
    await this.baseBook.start();
    this._event(`Started portal and baseline books: ${symbols.join(", ")}`, "success");
  }

  _directives() {
    if (!this.portalBook) return;
    const ex = this.portal.extras();
    ex.stale = !this.fresh();
    const dir = {};
    const fired = [];
    for (const r of this.picks()) {
      const mem = this.liveMem[r.symbol] || { state: "running", good: 0 };
      const reading = D.readingOf(r, ex, mem);
      const next = D.liveStep(mem, reading, this.states);
      next.outside = reading.outsideCount;
      next.prevSpot = r.spot;
      this.liveMem[r.symbol] = next;
      if (next.triggers?.length) fired.push(...next.triggers.map((t) => ({ ...t, symbol: r.symbol })));
      const plan = r.plan || {};
      dir[r.symbol] = {
        mode: this.halted || this.dd.haltNew ? "paused" : next.state === "flat" ? "paused" : next.state,
        reason: this.dd.haltNew ? this.dd.reason : next.reason,
        rungs: plan.rungs, spacing: plan.spacing, anchor: plan.anchor,
        riskCtx: { ...D.inventorySide(r, this.states), pw: r.pw, cw: r.cw, reduceOnly: next.state !== "running", reason: next.reason, flatten: next.state === "flat" },
      };
    }
    this.triggers = fired.slice(0, 30);
    this.portalBook.directives = dir;
    if (this.dd.sizeMult === 0.5) {
      for (const eng of this.portalBook.engines.values()) if (eng.p?.qty) eng.o.fixedQty = Math.max(1, Math.floor(eng.p.qty * 0.5));
    }
  }

  /** Open the sim books as soon as a fresh scan has names. Not during the closing window. */
  async maybeStart() {
    if (!this.enabled || this.starting || this.portalBook?.running || this.halted || this.dd.haltNew) return;
    if (this.gexOn()) {
      // the GEX desk runs all day: it previews modes before 10:00 ET and builds its books at 10:00
      this.starting = true;
      try { await this._books([]); this.selectedFor = this._market().date; }
      catch (e) { this._event(`Start failed: ${e.message}`, "error"); this.portalBook = null; }
      finally { this.starting = false; }
      return;
    }
    const m = this._market();
    if (!canStartNewBooks(m.phase) || !this.fresh()) return;
    this.scan();
    const symbols = this.picks().map((r) => r.symbol);
    if (!symbols.length) {
      if (this.selectedFor !== m.date) {
        this.selectedFor = m.date;
        this._event("No name passed the portal rules");
      }
      return;
    }
    this.starting = true;
    try {
      await this._books(symbols);
      this.selectedFor = m.date;
      this.recorder?.record("journal", null, { kind: "select", day: m.date, picks: symbols, phase: m.phase });
    } catch (e) {
      this._event(`Start failed: ${e.message}`, "error");
      try { await this.portalBook?.stop("start failed"); } catch (_) {}
      try { await this.baseBook?.stop("start failed"); } catch (_) {}
      this.portalBook = null; this.baseBook = null;
    } finally { this.starting = false; }
  }

  async tick() {
    if (!this.enabled || this.busy) return;
    this.busy = true;
    try {
      const m = this._market();
      if (!this.rows.length || canStartNewBooks(m.phase) && !this.portalBook?.running) this.scan();
      await this.maybeStart();
      if (this.gexOn()) {
        if (this.portalBook?.running) {
          try { await this.portalBook.step(); } catch (e) { this._event(`gex_dir_v1: ${e.message}`, "error"); }
          if (this.portalBook.killed) this.halted = true;
        }
        if (m.phase === "afterclose" && this.backtestedFor !== m.date) {
          this.backtestedFor = m.date;
          this._nightly().catch((e) => this._event(`Backtest: ${e.message}`, "warn"));
        }
        return;
      }
      if (this.portalBook?.running) {
        this._directives();
        for (const sym of Object.keys(this.portalBook.directives || {})) {
          const d = this.portalBook.directives[sym];
          if (d.riskCtx?.flatten) {
            try { await this.portalBook.flattenOne(sym, d.reason); } catch (_) {}
            d.riskCtx.flatten = false;
          }
        }
        try { await this.portalBook.step(); } catch (e) { this._event(`Portal book: ${e.message}`, "error"); }
        try { await this.baseBook?.step(); } catch (e) { this._event(`Baseline book: ${e.message}`, "error"); }
        const pnl = this.portalBook.firmPnl?.() || 0;
        this.dd = D.drawdownBreaker(this.dd, pnl, {});
        if (this.portalBook.killed) this.halted = true;
      }
      if ((m.phase === "afterclose" || m.phase === "closed") && this.journalFor !== m.date && this.portalBook) {
        this.journalFor = m.date;
        const snap = this.snapshot();
        this.recorder?.record("journal", null, { kind: "close", day: m.date, compare: snap.compare, dd: this.dd });
        this._event(`Journal ${m.date} written`);
      }
      if (m.phase === "afterclose" && this.backtestedFor !== m.date) {
        this.backtestedFor = m.date;
        this._nightly().catch((e) => this._event(`Backtest: ${e.message}`, "warn"));
      }
    } catch (e) { this._event(e.message, "error"); }
    finally { this.busy = false; }
  }

  async _nightly() {
    const { runBacktest } = require("./backtest-grids");
    const path = require("path");
    try { this.portal.saveFile(); } catch (_) {}
    const report = await runBacktest({
      tickers: "all", days: 60, source: process.env.BACKTEST_SOURCE || "yahoo",
      limit: parseInt(process.env.BACKTEST_NIGHTLY || "8", 10) || 8,
      portal: path.join(__dirname, "data", "portal-latest.json"),
      out: path.join(__dirname, "backtest", "portal-grid.json"),
    });
    const fs = require("fs");
    const out = path.join(__dirname, "backtest", "portal-grid.json");
    fs.mkdirSync(path.dirname(out), { recursive: true });
    fs.writeFileSync(out, JSON.stringify(report));
    this._event(`Nightly backtest: ${report.rows.length} names, ${report.winners.length} stable`);
  }

  kick(id, data) {
    const { FAST_FEEDS, affectedSymbols } = D;
    if (!FAST_FEEDS.has(id)) return;
    const syms = affectedSymbols(id, data);
    this._event(`Feed ${id} pushed — rechecking ${syms[0] === "*" ? "every grid" : syms.join(", ") || "desk"}`);
    this.scan();
    if (this.gexOn()) { if (this.portalBook?.running) { try { this.portalBook.readings(); this.portalBook.writeStrategy(); } catch (_) {} } return; }
    if (this.portalBook?.running) this._directives();
    else this.maybeStart().catch((e) => this._event(e.message, "error"));
  }

  snapshot() {
    const portal = this.portalBook?.state() || null;
    const base = this.baseBook?.state() || null;
    const cmp = [];
    const pGrids = Object.fromEntries((portal?.grids || []).map((g) => [g.symbol, g]));
    const bGrids = Object.fromEntries((base?.grids || []).map((g) => [g.symbol, g]));
    for (const sym of new Set([...Object.keys(pGrids), ...Object.keys(bGrids)])) {
      const fillCount = (g) => (g?.fills || []).length;
      const pnl = (g) => g?.equityPnl || 0;
      cmp.push({
        symbol: sym,
        portalPnl: +pnl(pGrids[sym]).toFixed(2),
        basePnl: +pnl(bGrids[sym]).toFixed(2),
        portalPnlPerFill: fillCount(pGrids[sym]) ? +(pnl(pGrids[sym]) / fillCount(pGrids[sym])).toFixed(3) : null,
        basePnlPerFill: fillCount(bGrids[sym]) ? +(pnl(bGrids[sym]) / fillCount(bGrids[sym])).toFixed(3) : null,
        portalInv: pGrids[sym]?.inventoryView || null,
        baseInv: bGrids[sym]?.inventoryView || null,
      });
    }
    return { portal, baseline: base, compare: cmp };
  }

  state() {
    const m = this._market();
    return {
      enabled: this.enabled, halted: this.halted, phase: m.phase, date: m.date, strategy: this.strategy,
      fresh: this.fresh(), allowFixture: this.allowFixture,
      dd: this.dd, triggers: this.triggers, events: this.events.slice(0, 20),
      rows: this.rows.map((r) => ({
        symbol: r.symbol, score: r.score, rank: r.rank, eligible: r.eligible, reasons: r.reasons,
        gex: r.gex, regime: r.regime, flow: r.flow, spot: r.spot, pw: r.pw, cw: r.cw, flip: r.flip,
        ivRank: r.ivRank, zerodte: r.zerodte, sector: r.sector,
        plan: r.plan, baseline: r.baseline, live: this.liveMem[r.symbol] || null,
      })),
      books: this.snapshot(),
    };
  }
}

module.exports = { DeskRun };
