// ============================================================
//  GEX-DIRECTIONAL GRID  —  gex-dir.js   (STRATEGY=gex_dir_v1, paper only)
//  Port of the research engine in /workspace/gex-grid (gexgrid.py DirBook + engine.Book),
//  rule set F4 = F3 rules with risk-based sizing. One instance per ticker per session.
//
//  1. Mode at 10:00 ET:  ticker prior-close gex >= 0 and QQQ prior gex > 0 -> long grid at the bottom
//                        ticker prior-close gex <  0 and QQQ prior gex < 0 -> short grid at the top
//                        otherwise stand aside.
//  2. Box: S = put wall (else P0-0.75 ATR), R = call wall (else P0+0.75 ATR); zone 0.25 ATR;
//     stops 0.75 ATR beyond the walls (close-confirmed).
//  3. Short entries only after a high touches R-zone and a 5-minute bar closes back under it.
//  4. Scaled unwind: 1/3 at target, 1/3 at 2x, 1/3 at 3x; a laddered rest exits at breakeven.
//  5. Live GEX: per new portal reading, longs out when the last 2 readings are <= day peak - 0.10
//     (shorts: >= day trough + 0.10); absolute +/-0.10 backstop. Stale portal -> no adds, price stop only.
//  6. 90-min aging unwind, $300 name day stop, taper 15:15, flat 15:55. Firm limits live in gex-dir-desk.js.
// ============================================================

const DEFAULTS = Object.freeze({
  name: "gex_dir_v1",
  startMin: 10 * 60,          // 10:00 ET book start
  stopAtr: 0.75, bandAtr: 0.25, emAtr: 0.75, maxWallAtr: 1.5,
  k: 0.09, tm: 1.0, skew: 0.5, minSpacing: 0.09, capMin: 2, capMax: 6,
  gexDrop: 0.10, gexAbs: 0.10, debounce: 2,
  riskUsd: 450,               // F4: full ladder to the stop loses <= $450 (60% of the $750 day budget)
  nameCapUsd: 15000, nameDayStopUsd: 300,
  fee: 0.005, slip: 0.01,
  ageMin: 90, ageK: 3, barMin: 5,
  taperMin: 15 * 60 + 15, flatMin: 15 * 60 + 55, shortCutoffMin: 15 * 60,
  curve: [1, 1, 1],
  core: true, flipTop: true,
});

const U12 = ["SPY", "QQQ", "NVDA", "TSLA", "AAPL", "AMD", "MU", "AVGO", "META", "MSFT", "AMZN", "GOOG"];
const fin = (v) => v != null && v !== "" && Number.isFinite(+v);
const num = (v) => (fin(v) ? +v : null);
/** Python round(): half to even. Keeps share counts identical to the backtest. */
function pyRound(x) {
  const f = Math.floor(x), d = x - f;
  if (Math.abs(d - 0.5) < 1e-12) return f % 2 === 0 ? f : f + 1;
  return Math.round(x);
}

/**
 * Plan one ticker for the session. Inputs are known at 10:00 ET.
 * @param {{symbol, open, atr, gex, pw, cw, qqqGex}} x  open = price at 10:00 ET; gex/pw/cw = prior close
 */
function planName(x, cfg = DEFAULTS) {
  const reasons = [];
  const out = { symbol: String(x.symbol || "").toUpperCase(), mode: "stand-aside", side: 0, reasons, gex: num(x.gex), qqqGex: num(x.qqqGex) };
  const o = num(x.open), atr = num(x.atr), g = num(x.gex), q = num(x.qqqGex);
  if (o == null || o <= 0) { reasons.push("no 10:00 price"); return out; }
  if (atr == null || atr <= 0) { reasons.push("no ATR"); return out; }
  if (g == null) { reasons.push("no prior-close GEX score"); return out; }
  if (q == null) { reasons.push("no QQQ prior-close GEX score (gate needs it)"); return out; }
  let side;
  if (g >= 0) {
    if (!(q > 0)) { reasons.push(`GEX ${g.toFixed(2)} wants longs, but QQQ GEX ${q.toFixed(2)} ≤ 0 blocks longs`); return out; }
    side = 1; reasons.push(`GEX ${g.toFixed(2)} ≥ 0 and QQQ ${q.toFixed(2)} > 0: long grid at the bottom`);
  } else {
    if (!(q < 0)) { reasons.push(`GEX ${g.toFixed(2)} wants shorts, but QQQ GEX ${q.toFixed(2)} ≥ 0 blocks shorts`); return out; }
    side = -1; reasons.push(`GEX ${g.toFixed(2)} < 0 and QQQ ${q.toFixed(2)} < 0: short grid at the top after a rejection close`);
  }
  const pw = num(x.pw), cw = num(x.cw);
  const S = pw != null && pw < o && o - pw <= cfg.maxWallAtr * atr ? pw : o - cfg.emAtr * atr;
  const R = cw != null && cw > o && cw - o <= cfg.maxWallAtr * atr ? cw : o + cfg.emAtr * atr;
  if (S !== pw) reasons.push(`put wall ${pw ?? "—"} unusable: support at P0 − ${cfg.emAtr} ATR`);
  if (R !== cw) reasons.push(`call wall ${cw ?? "—"} unusable: resistance at P0 + ${cfg.emAtr} ATR`);
  const sp = Math.max(cfg.minSpacing, cfg.k * atr);
  if (R - S < 3 * sp) { reasons.push("box narrower than 3 spacings"); return out; }
  const band = cfg.bandAtr * atr, stopx = cfg.stopAtr * atr;
  const cap = Math.max(cfg.capMin, Math.min(cfg.capMax, Math.floor((stopx + band) / sp) + 1));
  const Lstop = S - stopx, Hstop = R + stopx;
  const levelsLong = side === 1 ? armLong({ S, band, o, sp, Lstop }) : [];
  // size: a full ladder (cap grid lots + the core lot) carried to the stop loses <= riskUsd
  const L = levelsLong.slice(0, cap);
  const H = side === -1 ? Array.from({ length: cap }, (_, k) => R - band + k * sp) : [];
  const lossL = L.reduce((a, l) => a + (l - Lstop), 0) + (L.length && cfg.core && side === 1 ? L[0] - Lstop : 0);
  const lossH = H.reduce((a, h) => a + (Hstop - h), 0) + (H.length && cfg.core && side === -1 ? Hstop - H[0] : 0);
  const loss = Math.max(lossL, lossH, 1e-6);
  const qty = Math.max(0, Math.floor(Math.min(cfg.riskUsd / loss, cfg.nameCapUsd / ((cap + 1) * o))));
  if (qty < 1) { reasons.push("size rounds to 0 shares"); return out; }
  Object.assign(out, {
    mode: side === 1 ? "long-grid" : "short-grid", side, open: o, atr, S, R, band, Lstop, Hstop,
    spacing: sp, target: cfg.tm * sp, cap, qty, levelsLong, riskUsd: cfg.riskUsd,
  });
  return out;
}
function armLong({ S, band, o, sp, Lstop }) {
  const top = Math.min(S + band, o - sp), out = [];
  for (let k = 0; k < 200; k++) { const l = top - k * sp; if (l > Lstop + 1e-9) out.push(l); else break; }
  return out;
}
function armShort(start, sp, Hstop) {
  const out = [];
  for (let k = 0; k < 200; k++) { const l = start + k * sp; if (l < Hstop - 1e-9) out.push(l); else break; }
  return out;
}

/** One ticker's paper book for one session. Bars are completed 5-minute bars from 10:00 ET. */
class GexDirName {
  constructor(plan, cfg = DEFAULTS) {
    this.cfg = cfg;
    this.plan = plan;
    this.symbol = plan.symbol;
    this.mode = plan.side;           // 1 long | -1 short | 0 none
    this.startMode = plan.side;
    this.o = plan.open; this.atr = plan.atr; this.S = plan.S; this.R = plan.R; this.band = plan.band;
    this.s = plan.spacing; this.tm = cfg.tm; this.cap = plan.cap; this.q = plan.qty; this.skew = cfg.skew;
    this.Lstop = plan.Lstop; this.Hstop = plan.Hstop;
    this.levelsLong = plan.side === 1 ? plan.levelsLong.slice() : [];
    this.levelsShort = [];
    this.lots = []; this.blocked = []; this.last = null; this.real = 0; this.fills = 0; this.stopped = false;
    this.fillLog = []; this.events = {}; this.coreDone = []; this.armedShort = false; this.touchedTop = false;
    this.g0 = plan.gex; this.readings = []; this.gexOff = []; this.sizeMult = 1; this.taperN = null; this.i = -1;
    this.stale = false; this.lastPx = plan.open; this.sidePnl = { "1": 0, "-1": 0 };
    this.gateShort = false;          // QQQ gate: a long book never flips short on the same day
  }
  ev(k, text) { this.events[k] = (this.events[k] || 0) + 1; if (text) this.lastEvent = text; }
  n(side) { return this.lots.filter((x) => x.side === side).length; }
  shares() { return this.lots.reduce((a, x) => a + x.side * x.qty, 0); }
  gross(px) { return this.lots.reduce((a, x) => a + x.qty, 0) * px; }
  mtm(px) { return this.real + this.lots.reduce((a, x) => a + x.side * x.qty * (px - x.px), 0); }
  isBlocked(side, lvl) { return this.blocked.some(([s, l]) => s === side && l === lvl); }

  _closeRaw(lot, px, why) {
    const c = this.cfg, fill = px - c.slip * lot.side;
    const p = lot.side * lot.qty * (fill - lot.px) - c.fee * lot.qty;
    this.real += p; this.fills += 1; this.sidePnl[String(lot.side)] += p;
    this.lots.splice(this.lots.indexOf(lot), 1);
    if (why !== "target") this.blocked.push([lot.side, lot.lvl]);
    this.fillLog.push({ i: this.i, ts: this.ts, px: +fill.toFixed(4), side: -lot.side, qty: lot.qty, why, pnl: +p.toFixed(2) });
  }
  /** Scaled unwind: 1/3 at the target, the rest moves out one target step at a time. */
  _close(lot, px, why) {
    const w = this.cfg.curve;
    if (why === "target" && !lot.core && w.length > 1) {
      const st = lot.stage || 0;
      if (st < w.length - 1 && lot.qty >= 2) {
        const rem = w.slice(st), q1 = Math.max(1, pyRound(lot.qty * rem[0] / rem.reduce((a, b) => a + b, 0)));
        if (q1 < lot.qty) {
          const part = { ...lot, qty: q1 };
          this.lots.push(part);
          this._closeRaw(part, px, st === 0 ? "target" : "ladder");
          lot.qty -= q1; lot.stage = st + 1; lot.lvl += lot.side * this.tm * this.s;
          if (st === 0) this.ev("scaled_unwind");
          return;
        }
      }
      if (st > 0) why = "ladder";
    }
    if (lot.core && !why.startsWith("core")) why = "core_" + why;
    this._closeRaw(lot, px, why);
  }
  flatten(px, why) { for (const lot of this.lots.slice()) this._close(lot, px, why); }
  _addCore(side, px, canAdd) {
    const c = this.cfg, q = this.q;
    if (q < 1 || this.gross(px) + q * px > c.nameCapUsd || !canAdd(q * px)) return;
    const fill = px + c.slip * side;
    this.real -= c.fee * q; this.fills += 1; this.sidePnl[String(side)] -= c.fee * q;
    this.lots.push({ side, lvl: side * 1e9, px: fill, qty: q, i: this.i, core: true });
    this.fillLog.push({ i: this.i, ts: this.ts, px: +fill.toFixed(4), side, qty: q, why: "core" });
    this.coreDone.push(side);
  }

  /**
   * Step one completed 5-minute bar. bar = {ts, o, h, l, c, min} (min = ET minutes of the bar start).
   * canAdd(dollars) applies the firm limits; it returns false to block an add.
   */
  step(bar, canAdd = () => true) {
    if (this.stopped) return;
    this.i += 1; this.ts = bar.ts; const c = this.cfg, { o, h, l } = bar, cl = bar.c, nowMin = bar.min;
    this.lastPx = cl;
    const add = this.stale ? () => false : canAdd;          // stale portal: no new adds, price stop stays
    const n0 = this.fillLog.length;
    const taper = nowMin >= c.taperMin;
    // intrabar path (up bar O->L->H->C, down bar O->H->L->C); fills need a $0.01 trade-through
    const start = this.last != null ? this.last : o;
    const legs = [[start, o, true]].concat(cl >= o ? [[o, l, false], [l, h, false], [h, cl, false]] : [[o, h, false], [h, l, false], [l, cl, false]]);
    for (const [p0, p1, gap] of legs) {
      if (p1 === p0) continue;
      const down = p1 < p0;
      let side = down ? -1 : 1;
      const nx = this.n(side), tgt = this.tm * this.s * Math.max(0.5, 1 - 0.5 * this.skew * nx / this.cap);
      for (const lot of this.lots.filter((x) => x.side === side)) {
        const ex = lot.lvl + side * tgt;
        if ((side === 1 && p1 >= ex + 0.01 && p0 < ex) || (side === -1 && p1 <= ex - 0.01 && p0 > ex)) this._close(lot, gap ? p1 : ex, "target");
      }
      if (taper) continue;
      side = down ? 1 : -1;
      const levels = side === 1 ? this.levelsLong : this.levelsShort;
      for (const lvl of levels) {
        const nn = this.n(side);
        if (nn >= this.cap) break;
        if (this.lots.some((x) => x.lvl === lvl && x.side === side)) continue;
        if (this.isBlocked(side, lvl)) continue;
        const trig = lvl - side * 0.5 * this.skew * this.s * nn / this.cap;
        const crossed = side === 1 ? p1 <= trig - 0.01 && p0 > trig : p1 >= trig + 0.01 && p0 < trig;
        const beyond = side === 1 ? trig >= p0 : trig <= p0;
        if (beyond) continue;
        if (!crossed) break;
        const qty = Math.floor(this.q * this.sizeMult * (1 - 0.5 * this.skew * nn / this.cap));
        if (qty < 1) break;
        if (this.gross(trig) + qty * trig > c.nameCapUsd) break;
        if (!add(qty * trig)) break;
        const fill = (gap ? p1 : trig) + c.slip * side;
        this.real -= c.fee * qty; this.fills += 1; this.sidePnl[String(side)] -= c.fee * qty;
        this.lots.push({ side, lvl, px: fill, qty, i: this.i });
        this.fillLog.push({ i: this.i, ts: this.ts, px: +fill.toFixed(4), side, qty, why: "add" });
      }
    }
    this.last = cl;
    this.blocked = this.blocked.filter(([sd, lv]) => !((sd === 1 && cl >= lv) || (sd === -1 && cl <= lv)));
    // aging: oldest lot older than 90 min and under water by more than 3 spacings, one per bar
    const old = this.lots.filter((x) => (this.i - x.i) * c.barMin >= c.ageMin && x.side * (cl - x.px) < -c.ageK * this.s);
    if (old.length) { this._close(old.reduce((a, b) => (b.i < a.i ? b : a)), cl, "aging"); this.ev("aging_unwind", "aging unwind"); }
    if (this.mtm(cl) <= -c.nameDayStopUsd) { this.flatten(cl, "namestop"); this.ev("name_loss_stop", "name day stop"); this.stopped = true; }
    if (taper && this.lots.length) {
      if (this.taperN == null) this.taperN = this.lots.length;
      const allowed = Math.floor(this.taperN * Math.max(c.flatMin - nowMin, 0) / 40);
      while (this.lots.length > allowed) this._close(this.lots.reduce((a, b) => (b.i < a.i ? b : a)), cl, "taper");
    }
    if (this.stopped) return;
    // laddered remainders exit at breakeven
    for (const x of this.lots.filter((y) => (y.stage || 0) >= 1 && y.side * (cl - y.px) <= 0)) this._close(x, cl, "ladder_be");
    // a GEX reading that arrived during this bar (replay/backtest path; live polls call onReading directly)
    if (bar.gex != null) this.onReading(bar.gex, cl);
    // core lot after the first grid add on the book's side
    if (c.core && (this.mode === 1 || this.mode === -1) && !taper) {
      for (const f of this.fillLog.slice(n0)) if (f.why === "add" && f.side === this.mode && !this.coreDone.includes(f.side)) this._addCore(f.side, f.px, add);
    }
    // unwind at the opposite zone
    if (this.mode === 1 && h >= this.R - this.band) {
      const U = Math.max(this.R - this.band, o), longs = this.lots.filter((x) => x.side === 1);
      for (const lot of longs) this._close(lot, U, "unwind");
      if (longs.length) this.ev("unwind_top", "unwound longs at the call-wall zone");
      this.levelsLong = [];
      if (c.flipTop && !taper && this.gateShort && !this.gexOff.includes(-1)) { this.mode = -1; this.touchedTop = true; this.ev("flip_short"); }
    } else if (this.mode === -1 && l <= this.S + this.band && this.lots.some((x) => x.side === -1)) {
      const D = Math.min(this.S + this.band, o);
      for (const lot of this.lots.filter((x) => x.side === -1)) this._close(lot, D, "unwind");
      this.ev("unwind_bottom", "covered shorts at the put-wall zone"); this.levelsShort = [];
    }
    // wall stops, close-confirmed
    if (cl < this.Lstop && (this.lots.some((x) => x.side === 1) || this.levelsLong.length)) {
      for (const lot of this.lots.filter((x) => x.side === 1)) this._close(lot, cl, "stop");
      this.levelsLong = []; this.ev("stop_long", "long side stopped: close beyond put wall − 0.75 ATR");
    }
    if (cl > this.Hstop && (this.lots.some((x) => x.side === -1) || this.levelsShort.length)) {
      for (const lot of this.lots.filter((x) => x.side === -1)) this._close(lot, cl, "stop");
      this.levelsShort = []; this.ev("stop_short", "short side stopped: close beyond call wall + 0.75 ATR");
    }
    // confirmed short: a high touched the call-wall zone and this bar closed back under it.
    // Armed at the close, so short levels can only fill from the next bar on.
    if (this.mode === -1 && !this.levelsShort.length && !this.armedShort && !this.gexOff.includes(-1)) {
      if (h >= this.R - this.band) this.touchedTop = true;
      if (this.touchedTop && cl < this.R - this.band - 0.5 * this.s && nowMin < c.shortCutoffMin) {
        this.armedShort = true; this.levelsShort = armShort(cl + this.s, this.s, this.Hstop);
        this.ev("short_armed", "rejection close under the call-wall zone: short grid armed");
        if (c.core) this._addCore(-1, cl, add);
      }
    }
  }

  /**
   * A new live GEX reading for this ticker (one per portal poll). px = current price for any unwind.
   * Longs unwind when the last `debounce` readings are all <= day peak - 0.10 (peak includes the prior close);
   * shorts when all >= day trough + 0.10. Absolute backstop: long <= -0.10, short >= +0.10.
   */
  onReading(value, px) {
    const v = num(value);
    if (v == null || this.stopped || this.stale) return [];
    this.readings.push(v);
    const c = this.cfg, d = c.debounce, fired = [];
    if (this.readings.length < d) return fired;
    const last = this.readings.slice(-d), all = [this.g0, ...this.readings];
    const peak = Math.max(...all), trough = Math.min(...all);
    const trigL = last.every((x) => x <= peak - c.gexDrop) || last.every((x) => x <= -c.gexAbs);
    const trigS = last.every((x) => x >= trough + c.gexDrop) || last.every((x) => x >= c.gexAbs);
    for (const [sd, trig] of [[1, trigL], [-1, trigS]]) {
      if (!trig || this.gexOff.includes(sd)) continue;
      this.gexOff.push(sd);
      if (sd === 1) this.levelsLong = []; else this.levelsShort = [];
      if (sd === -1 && this.mode === -1) this.armedShort = true;
      const lots = this.lots.filter((x) => x.side === sd);
      if (sd === this.mode) fired.push(sd === 1 ? `GEX ${v.toFixed(2)}: 2 readings ≥ 0.10 under the day peak ${peak.toFixed(2)}, longs off` : `GEX ${v.toFixed(2)}: 2 readings ≥ 0.10 over the day trough ${trough.toFixed(2)}, shorts off`);
      if (!lots.length) continue;
      this.ev(sd === 1 ? "gexflip_long" : "gexflip_short", fired[fired.length - 1]);
      for (const x of lots) this._close(x, px, "gexflip");
    }
    return fired;
  }

  setStale(stale) {
    if (stale && !this.stale) this.ev("portal_stale", "portal stale: no new adds, price stop only");
    this.stale = !!stale;
  }

  status() {
    const off = this.gexOff.includes(this.mode);
    if (this.stopped) return "stopped";
    if (off) return "gex-off";
    if (this.stale) return "stale";
    if (this.mode === -1 && !this.armedShort) return "waiting-rejection";
    return this.lots.length ? "in-inventory" : "working";
  }
}

/** ML range forecast (shadow only): ridge on pre-open features, output in ATR units. Never sizes or trades. */
function rangeForecast(model, f) {
  if (!model?.coef) return null;
  let y = model.intercept;
  for (const k of model.features) {
    let v = num(f[k]);
    if (v == null) v = model.median[k];
    y += model.coef[k] * (v - model.mean[k]) / (model.std[k] || 1);
  }
  return Math.max(0.2, y);
}

module.exports = { DEFAULTS, U12, planName, GexDirName, rangeForecast, pyRound, armLong, armShort };
