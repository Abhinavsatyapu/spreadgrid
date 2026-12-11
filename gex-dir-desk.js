// ============================================================
//  GEX-DIRECTIONAL DESK  —  gex-dir-desk.js   (STRATEGY=gex_dir_v1, paper only, no broker orders)
//  Runs gex-dir.js on the F4 universe with the firm limits and exposes a Book-like state() so the
//  v2 blotter, fills and risk views work unchanged. Writes data/strategy-latest.json for the
//  Models & Rules tab and the blotter Mode chip (long-grid | short-grid | stand-aside + reasons).
//
//  Inputs: portal zones rows (base = prior close gex_score / pw / cw; cur.gex_score = live reading per poll),
//  Yahoo 5-minute bars (fills on completed bars) and Yahoo daily bars (14-day ATR known before the open).
// ============================================================
const fs = require("fs");
const path = require("path");
const G = require("./gex-dir");
const { marketPhase } = require("./market-clock");

const num = (v) => (v == null || v === "" || !Number.isFinite(+v) ? null : +v);
const up = (s) => String(s || "").toUpperCase();
const FIRM = Object.freeze({ maxGrossUsd: 45000, maxNetUsd: 15000, dayLossUsd: 750, killUsd: 1800, sleeveUsd: 45000, ddHalfPct: 0.03 });

function strategyName() { return (process.env.STRATEGY || "gex_dir_v1").toLowerCase(); }
function enabled() { return strategyName() === "gex_dir_v1"; }

/** ATR(14) from daily bars [[ts,o,h,l,c,v]...], using only sessions before `beforeDate` (YYYY-MM-DD, ET). */
function atr14(daily, beforeDate) {
  const et = (ts) => new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York" }).format(new Date(ts));
  const d = daily.filter((b) => et(b[0]) < beforeDate);
  if (d.length < 15) return null;
  const tr = [];
  for (let i = 1; i < d.length; i++) {
    const [, , h, l] = d[i], pc = d[i - 1][4];
    tr.push(Math.max(h - l, Math.abs(h - pc), Math.abs(l - pc)));
  }
  const last = tr.slice(-14);
  return last.reduce((a, b) => a + b, 0) / last.length;
}

function zoneInputs(row) {
  if (!row) return null;
  const b = row.base || {}, c = row.cur || {};
  return {
    symbol: up(row.symbol || b.symbol),
    gex: num(b.gex_score ?? row.gex_score), pw: num(b.pw ?? row.pw), cw: num(b.cw ?? row.cw), flip: num(b.flip ?? row.flip),
    live: num(c.gex_score ?? row.atm_live?.gex),
  };
}

class GexDirDesk {
  constructor({ portal, recorder = null, log = () => {}, clock = null, market = null, fetchBars, universe = G.U12, cfg = G.DEFAULTS,
    dataDir = path.join(__dirname, "data"), allowFixture = false, rangeModel = null } = {}) {
    this.portal = portal; this.recorder = recorder; this.log = log; this.cfg = cfg; this.universe = universe.map(up);
    this.clock = clock || (() => Date.now());
    this.market = market || ((now) => marketPhase(now));
    this.fetchBars = fetchBars;
    this.dataDir = dataDir; this.allowFixture = allowFixture;
    this.label = "gex_dir_v1"; this.venue = "paper";
    this.running = false; this.killed = false; this.dayStopped = false; this.directives = {};
    this.day = null; this.plans = {}; this.names = {}; this.events = []; this.series = [];
    this.lastBarTs = {}; this.bars = {}; this.atr = {}; this.daily = {}; this.prices = {};
    this.lastZonesAt = null; this.ledger = this._loadLedger();
    this.rangeModel = rangeModel || (() => { try { return JSON.parse(fs.readFileSync(path.join(__dirname, "models", "gexdir-range-model.json"), "utf8")); } catch (_) { return null; } })();
    this.firm = { ...FIRM };
    this.shadow = {};
    this.minReadingGapMs = (num(process.env.GEXDIR_READING_GAP_SEC) ?? 270) * 1000;
    this.lastReadingAt = null;
  }

  // ── ledger (equity across days for the $1,800 kill and the 3% half-size breaker) ──
  _ledgerFile() { return path.join(this.dataDir, "gexdir-ledger.json"); }
  _loadLedger() {
    try { return JSON.parse(fs.readFileSync(this._ledgerFile(), "utf8")); } catch (_) { return { equity: 0, peak: 0, killed: false, days: [] }; }
  }
  _saveLedger() { try { fs.mkdirSync(this.dataDir, { recursive: true }); fs.writeFileSync(this._ledgerFile(), JSON.stringify(this.ledger)); } catch (_) {} }

  _event(text, cat = "INFO", sym = null) {
    this.events.unshift({ ts: new Date(this.clock()).toISOString(), text: sym ? `${sym}: ${text}` : text, cat, level: cat === "RISK" ? "warn" : "info" });
    this.events = this.events.slice(0, 80);
    this.log(`[GEXDIR] ${sym ? sym + ": " : ""}${text}`);
    try { this.recorder?.record("gexdir", sym, { kind: "event", text, cat }); } catch (_) {}
  }

  fresh() { return !!this.portal?.fresh(this.clock(), { allowFixture: this.allowFixture }); }
  _rows() { const m = {}; for (const r of this.portal?.zoneRows() || []) { const z = zoneInputs(r); if (z?.symbol) m[z.symbol] = z; } return m; }

  async start() {
    this.running = true;
    this.killed = !!this.ledger.killed;
    if (this.killed) this._event("Kill switch is set from an earlier session ($1,800 peak-to-trough). No new books.", "RISK");
    this._event(`Strategy gex_dir_v1 on (paper). Universe: ${this.universe.join(", ")}. Risk per name $${this.cfg.riskUsd}.`, "START");
    this.writeStrategy();
  }
  async stop(why = "stop") { this.flattenAll(why); this.running = false; }

  _resetDay(date) {
    if (this.day && Object.keys(this.names).length) this._closeDay();
    this.day = date; this.plans = {}; this.names = {}; this.lastBarTs = {}; this.bars = {}; this.dayStopped = false;
    this.series = []; this.planned = false; this.closed = false; this.lastZonesAt = null; this.lastReadingAt = null; this.shadow = {};
  }
  _closeDay() {
    const pnl = this.dayPnl();
    if (this.ledger.days.some((d) => d.date === this.day)) return;
    this.ledger.equity += pnl; this.ledger.peak = Math.max(this.ledger.peak, this.ledger.equity);
    this.ledger.days.push({ date: this.day, pnl: +pnl.toFixed(2) });
    if (this.ledger.peak - this.ledger.equity >= this.firm.killUsd) { this.ledger.killed = true; this.killed = true; this._event("Kill: $1,800 peak-to-trough reached. Desk stops opening books.", "RISK"); }
    this._saveLedger();
    try { this.recorder?.record("journal", null, { kind: "gexdir_close", day: this.day, pnl, names: this.namePnl() }); } catch (_) {}
  }

  async _ensureAtr(sym, date) {
    if (this.atr[sym]?.date === date) return this.atr[sym].v;
    const daily = await this.fetchBars(sym, { interval: "1d", range: "3mo" });
    this.daily[sym] = daily;
    const v = atr14(daily, date);
    this.atr[sym] = { date, v };
    return v;
  }

  /** Mode for every name at 10:00 ET (or a preview before then, using the latest price). */
  async plan(m, { final = true } = {}) {
    const rows = this._rows(), q = rows.QQQ?.gex ?? null, spy = rows.SPY?.gex ?? null;
    const plans = {};
    for (const sym of this.universe) {
      const z = rows[sym];
      let open = null, atr = null, err = null;
      try {
        atr = await this._ensureAtr(sym, m.date);
        const bars = await this._bars(sym, true);
        const b10 = bars.find((b) => this._etMin(b[0]) >= this.cfg.startMin && this._etDate(b[0]) === m.date);
        open = final ? (b10 ? b10[1] : null) : (bars.length ? bars[bars.length - 1][4] : null);
      } catch (e) { err = e.message; }
      const p = G.planName({ symbol: sym, open, atr, gex: z?.gex, pw: z?.pw, cw: z?.cw, qqqGex: q }, this.cfg);
      if (!z) p.reasons.unshift("ticker not in the portal zones feed");
      if (err) p.reasons.push(`price feed: ${err}`);
      if (this.killed) { p.mode = "stand-aside"; p.side = 0; p.reasons.unshift("kill switch set"); }
      if (!final && p.side) p.reasons.push("preview: the book is built at 10:00 ET from the 10:00 price");
      // ML range forecast: shadow only, logged, never acted on
      const d = this.daily[sym] || [];
      const prevD = d.filter((b) => this._etDate(b[0]) < m.date), pv = prevD[prevD.length - 1];
      if (atr && open && pv) {
        const f = { gex: z?.gex, absgex: z?.gex != null ? Math.abs(z.gex) : null,
          pwd: z?.pw ? Math.max(-3, Math.min(3, (open - z.pw) / atr)) : null, cwd: z?.cw ? Math.max(-3, Math.min(3, (z.cw - open) / atr)) : null,
          flipd: z?.flip ? Math.max(-3, Math.min(3, (open - z.flip) / atr)) : null, atrp: atr / open, prng: (pv[2] - pv[3]) / atr,
          poc: (pv[4] - pv[1]) / atr, gap: (open - pv[4]) / atr, spygex: spy };
        const r = G.rangeForecast(this.rangeModel, f);
        if (r != null) this.shadow[sym] = { rangeAtr: +r.toFixed(3), low: +(open - r * atr / 2).toFixed(2), high: +(open + r * atr / 2).toFixed(2), model: this.rangeModel?.name };
      }
      plans[sym] = p;
    }
    this.plans = plans;
    if (final) {
      this.planned = true;
      const ddNow = this.ledger.peak - this.ledger.equity;
      const mult = ddNow >= this.firm.ddHalfPct * this.firm.sleeveUsd ? 0.5 : 1;
      for (const p of Object.values(plans)) {
        if (!p.side) continue;
        const b = new G.GexDirName(p, this.cfg);
        b.sizeMult = mult;
        this.names[p.symbol] = b;
        this._event(`${p.mode}: ${p.reasons[0]}. Box ${p.S.toFixed(2)}–${p.R.toFixed(2)}, spacing ${p.spacing.toFixed(2)}, ${p.qty} sh/leg, cap ${p.cap}`, "START", p.symbol);
      }
      if (mult < 1) this._event("Sleeve drawdown ≥ 3%: half size today", "RISK");
      if (!Object.keys(this.names).length) this._event("No book today: every name stands aside under the QQQ gate / data checks");
      try { this.recorder?.record("journal", null, { kind: "gexdir_plan", day: m.date, plans, shadow: this.shadow }); } catch (_) {}
    }
    this.writeStrategy();
    return plans;
  }

  _etMin(ts) { const p = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", hourCycle: "h23", hour: "2-digit", minute: "2-digit" }).formatToParts(new Date(ts)); const g = (t) => +p.find((x) => x.type === t).value; return g("hour") * 60 + g("minute"); }
  _etDate(ts) { return new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York" }).format(new Date(ts)); }

  async _bars(sym, force = false) {
    const c = this.bars[sym];
    if (!force && c && this.clock() - c.at < 30e3) return c.v;
    const v = await this.fetchBars(sym, { interval: "5m", range: "1d" });
    this.bars[sym] = { at: this.clock(), v };
    if (v.length) this.prices[sym] = v[v.length - 1][4];
    return v;
  }

  dayPnl() { return Object.values(this.names).reduce((a, b) => a + b.mtm(this.prices[b.symbol] ?? b.lastPx), 0); }
  firmPnl() { return this.ledger.equity + this.dayPnl(); }
  namePnl() { return Object.fromEntries(Object.values(this.names).map((b) => [b.symbol, +b.mtm(this.prices[b.symbol] ?? b.lastPx).toFixed(2)])); }
  exposures() {
    let gross = 0, net = 0;
    for (const b of Object.values(this.names)) { const px = this.prices[b.symbol] ?? b.lastPx; gross += b.gross(px); net += b.shares() * px; }
    return { gross, net };
  }

  flattenOne(sym, why = "manual") {
    const b = this.names[up(sym)]; if (!b) return;
    const px = this.prices[b.symbol] ?? b.lastPx;
    if (b.lots.length) { b.flatten(px, why); this._event(`flattened (${why})`, "RISK", b.symbol); }
    b.stopped = true;
  }
  flattenAll(why) { for (const sym of Object.keys(this.names)) this.flattenOne(sym, why); }

  /** Step completed 5-minute bars for every live name in timestamp order, with the firm limits. */
  stepBars(barsBySym, nowMs) {
    const pending = {};
    for (const [sym, bars] of Object.entries(barsBySym)) {
      if (!this.names[sym]) continue;
      for (const b of bars) {
        const [ts, o, h, l, c] = b;
        if (this._etDate(ts) !== this.day || this._etMin(ts) < this.cfg.startMin) continue;
        if (ts + this.cfg.barMin * 60e3 > nowMs) continue;               // bar not complete
        if (this.lastBarTs[sym] != null && ts <= this.lastBarTs[sym]) continue;
        (pending[ts] = pending[ts] || []).push({ sym, bar: { ts: new Date(ts).toISOString(), o, h, l, c, min: this._etMin(ts) } });
      }
    }
    for (const ts of Object.keys(pending).map(Number).sort((a, b) => a - b)) {
      const items = pending[ts];
      for (const it of items) this.prices[it.sym] = it.bar.c;
      let { gross, net } = this.exposures();
      for (const { sym, bar } of items) {
        const b = this.names[sym];
        const nf = b.fillLog.length;
        const canAdd = (dollars) => {
          if (this.dayStopped || this.killed || gross + dollars > this.firm.maxGrossUsd || Math.abs(net) + dollars > this.firm.maxNetUsd) return false;
          gross += dollars; return true;
        };
        b.step(bar, canAdd);
        this.lastBarTs[sym] = ts;
        for (const f of b.fillLog.slice(nf)) this._recordFill(b, f);
        if (b.lastEvent) { this._event(b.lastEvent, /stop|aging|stale|GEX/.test(b.lastEvent) ? "RISK" : "INFO", sym); b.lastEvent = null; }
      }
      const tot = this.dayPnl();
      this.series.push({ t: new Date(ts + this.cfg.barMin * 60e3).toISOString(), pnl: +(this.ledger.equity + tot).toFixed(2) });
      if (!this.dayStopped && tot <= -this.firm.dayLossUsd) {
        this.dayStopped = true; this.flattenAll("day loss $750"); this._event("Day loss $750 reached: all books flat for the day", "RISK");
      }
      if (this.ledger.peak - (this.ledger.equity + tot) >= this.firm.killUsd && !this.killed) {
        this.killed = true; this.ledger.killed = true; this._saveLedger(); this.flattenAll("kill $1,800"); this._event("Kill: $1,800 peak-to-trough", "RISK");
      }
    }
  }

  /** One live GEX reading per new zones poll. Stale portal -> names stop adding and rely on the price stop. */
  readings() {
    const fresh = this.fresh();
    for (const b of Object.values(this.names)) {
      const was = b.stale; b.setStale(!fresh);
      if (!was && b.stale) this._event("portal stale (PORTAL_STALE_MIN): no new adds, price stop only", "RISK", b.symbol);
      if (b.lastEvent && b.stale) b.lastEvent = null;
    }
    if (!fresh) return;
    const zAt = this.portal.feeds?.zones?.fetchedAt ?? this.portal.receivedAt ?? null;
    if (zAt == null || zAt === this.lastZonesAt) return;
    // one reading per zones refresh (5 min); a re-push of the same snapshot inside the gap is not a new reading
    if (this.lastReadingAt != null && this.clock() - this.lastReadingAt < this.minReadingGapMs) return;
    this.lastZonesAt = zAt; this.lastReadingAt = this.clock();
    const rows = this._rows();
    for (const b of Object.values(this.names)) {
      const v = rows[b.symbol]?.live;
      if (v == null) continue;
      const nf = b.fillLog.length;
      const msgs = b.onReading(v, this.prices[b.symbol] ?? b.lastPx);
      for (const f of b.fillLog.slice(nf)) this._recordFill(b, f);
      for (const t of msgs) this._event(t, "RISK", b.symbol);
      try { this.recorder?.record("gexdir", b.symbol, { kind: "reading", gex: v, n: b.readings.length }); } catch (_) {}
    }
  }

  _recordFill(b, f) {
    try { this.recorder?.record("gexdir", b.symbol, { kind: "fill", ...f }); } catch (_) {}
  }

  async step() {
    if (!this.running) return;
    const now = this.clock(), m = this.market(now);
    if (this.day !== m.date) this._resetDay(m.date);
    if (m.phase === "closed" || m.phase === "afterclose") {
      if (!this.closed && Object.keys(this.names).length) { this.flattenAll("session end"); this._closeDay(); this.closed = true; this.writeStrategy(); }
      return;
    }
    if (!this.planned) {
      if (m.minutes >= this.cfg.startMin && m.phase === "open" && !this.killed) await this.plan(m, { final: true });
      else if (!this._previewAt || now - this._previewAt > 5 * 60e3) { this._previewAt = now; await this.plan(m, { final: false }).catch(() => {}); }
      if (!this.planned) return;
    }
    const barsBySym = {};
    for (const sym of Object.keys(this.names)) {
      try { barsBySym[sym] = await this._bars(sym); } catch (e) { this._event(`bars: ${e.message}`, "WARN", sym); }
    }
    this.stepBars(barsBySym, now);
    this.readings();
    if (m.phase === "flatten" && !this.closed) { this.flattenAll("15:55 ET flat"); this._closeDay(); this.closed = true; }
    this.writeStrategy();
  }

  /** data/strategy-latest.json: the contract read by /api/strategy (desk-ui.js). */
  strategyPayload() {
    const out = [];
    for (const sym of this.universe) {
      const p = this.plans[sym], b = this.names[sym], sh = this.shadow[sym] || null;
      if (!p) { out.push({ symbol: sym, mode: "stand-aside", modeReason: "not planned yet (books are built at 10:00 ET)" }); continue; }
      const st = b ? b.status() : null;
      let mode = p.mode, why = p.reasons.join("; ");
      if (b && (b.stopped || b.gexOff.includes(b.mode))) { mode = "stand-aside"; why = `${b.stopped ? "stopped for the day" : "GEX flip exit"}; was ${p.mode}. ${why}`; }
      if (b && b.stale) why = `portal stale: no adds, price stop only. ${why}`;
      out.push({
        symbol: sym, mode, modeReason: why, status: st,
        gex: { priorClose: p.gex, qqqPriorClose: p.qqqGex, live: b?.readings.slice(-1)[0] ?? null, readings: b?.readings.length ?? 0,
          dayPeak: b ? Math.max(b.g0, ...b.readings) : null, dayTrough: b ? Math.min(b.g0, ...b.readings) : null, off: b?.gexOff || [] },
        range: p.side ? { low: +p.S.toFixed(2), high: +p.R.toFixed(2), confidence: null, horizonMin: 360, source: "walls (put/call), fallback ±0.75 ATR" } : null,
        stops: p.side ? { long: +p.Lstop.toFixed(2), short: +p.Hstop.toFixed(2), zoneAtr: this.cfg.bandAtr, stopAtr: this.cfg.stopAtr } : null,
        grid: p.side ? { spacing: +p.spacing.toFixed(3), target: +p.target.toFixed(3), levelsUp: p.side === -1 ? (b?.levelsShort.length ?? 0) : 0,
          levelsDown: p.side === 1 ? (b?.levelsLong.length ?? p.levelsLong.length) : 0, qtyPerLeg: p.qty, invCapShares: p.qty * (p.cap + 1), cap: p.cap } : null,
        unwind: p.side ? [{ level: 1, fraction: 1 / 3 }, { level: 2, fraction: 1 / 3 }, { level: 3, fraction: 1 / 3 }] : [],
        mlShadow: sh ? { ...sh, note: "shadow only: logged, not acted on" } : null,
        pnl: b ? +b.mtm(this.prices[sym] ?? b.lastPx).toFixed(2) : 0,
      });
    }
    return {
      generatedAt: new Date(this.clock()).toISOString(),
      model: { name: "gex_dir_v1 (F4)", version: "1", trainedThrough: "2026-12-03",
        oosNote: "Backtest Oct 9 – Dec 3 2026, 12 names, firm limits: +$344 (H1 +$108 / H2 +$235), max DD $67. Paper only.",
        riskUsd: this.cfg.riskUsd, universe: this.universe, firm: this.firm, stale: !this.fresh() },
      day: this.day, killed: this.killed, dayStopped: this.dayStopped,
      symbols: out,
    };
  }
  writeStrategy() {
    try {
      fs.mkdirSync(this.dataDir, { recursive: true });
      const f = path.join(this.dataDir, "strategy-latest.json");
      fs.writeFileSync(f + ".tmp", JSON.stringify(this.strategyPayload(), null, 1));
      fs.renameSync(f + ".tmp", f);
    } catch (e) { this.log(`[GEXDIR] strategy file: ${e.message}`, "warn"); }
  }

  /** Book-like state so the v2 blotter, fills and risk views need no change. */
  state() {
    const x = this.exposures(), day = this.dayPnl();
    const grids = Object.values(this.names).map((b) => {
      const px = this.prices[b.symbol] ?? b.lastPx, inv = b.shares(), unreal = b.mtm(px) - b.real;
      const avg = inv ? b.lots.reduce((a, l) => a + l.px * l.qty, 0) / b.lots.reduce((a, l) => a + l.qty, 0) : null;
      let q = 0;
      const fills = b.fillLog.map((f) => { q += f.side * f.qty; return { ts: f.ts, side: f.side > 0 ? "buy" : "sell", qty: f.qty, price: f.px, q, reason: f.why, taker: false }; });
      const openOrders = [
        ...b.levelsLong.filter((l) => !b.lots.some((y) => y.side === 1 && y.lvl === l)).slice(0, Math.max(0, b.cap - b.n(1))).map((l) => ({ side: "buy", price: +l.toFixed(2), qty: b.q })),
        ...b.levelsShort.filter((l) => !b.lots.some((y) => y.side === -1 && y.lvl === l)).slice(0, Math.max(0, b.cap - b.n(-1))).map((l) => ({ side: "sell", price: +l.toFixed(2), qty: b.q })),
        ...b.lots.filter((l) => !l.core).map((l) => ({ side: l.side > 0 ? "sell" : "buy", price: +(l.lvl + l.side * b.tm * b.s).toFixed(2), qty: l.qty, exit: true })),
      ];
      const oldest = b.lots.length ? Math.min(...b.lots.map((l) => l.i)) : null;
      return {
        symbol: b.symbol, price: px, anchor: b.o, inventory: inv, avgCost: avg, realisedPnl: +b.real.toFixed(2), equityPnl: +b.mtm(px).toFixed(2),
        fees: +(b.fillLog.reduce((a, f) => a + f.qty, 0) * this.cfg.fee).toFixed(2), fills: fills.slice(-200), openOrders,
        params: { spacing: b.s, target: b.tm * b.s, qty: b.q, qMax: b.q * (b.cap + 1), regime: b.mode === 1 ? "long-grid" : "short-grid" },
        inventoryView: { usd: inv * px, unrealized: +unreal.toFixed(2), atCap: Math.max(b.n(1), b.n(-1)) >= b.cap, ageMin: oldest == null ? 0 : (b.i - oldest) * 5 },
        paused: b.stopped || b.stale || b.gexOff.includes(b.mode), pauseReason: b.stopped ? "stopped for the day" : b.stale ? "portal stale: price stop only" : b.gexOff.includes(b.mode) ? "GEX flip exit" : null,
        rules: { reduceOnly: b.stale || b.gexOff.includes(b.mode), dayStopped: b.stopped },
        decision: b.status(), unwinds: b.events,
        limits: { nameBudgetUsd: this.cfg.riskUsd, invCapUsd: this.cfg.nameCapUsd, halfLifeMin: this.cfg.ageMin, wallExitMult: this.cfg.stopAtr, capSteps: b.cap },
      };
    });
    return {
      running: this.running, killed: this.killed, dayStopped: this.dayStopped, venue: "paper", strategy: "gex_dir_v1", label: this.label,
      clockNow: this.clock(), symbols: Object.keys(this.names),
      firm: { ...this.firm, pnl: this.firmPnl(), day, gross: x.gross, net: x.net, netBeta: x.net, netAfterHedge: x.net, limit: this.dayStopped ? "day loss" : this.killed ? "kill" : null },
      hedge: { enabled: false },
      grids, series: this.series.slice(-900), events: this.events.slice(0, 50), records: null,
    };
  }
}

module.exports = { GexDirDesk, atr14, zoneInputs, enabled, strategyName, FIRM };
