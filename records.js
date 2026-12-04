// ============================================================
//  RECORDS  —  records.js
//  Permanent audit trail: every order, fill, decision change, firm event and a
//  book snapshot every 5 minutes. Daily reports are built from these records.
//
//  Backend: Postgres when DATABASE_URL is set (any provider), otherwise JSONL
//  files under ./data (fine locally; wiped on Render restarts).
//  Writes are queued and flushed in batches so trading is never slowed down.
// ============================================================
const fs = require("fs");
const path = require("path");

class Recorder {
  constructor({ databaseUrl = process.env.DATABASE_URL, dir = path.join(__dirname, "data"), log = console.log, clock = () => Date.now() } = {}) {
    this.url = databaseUrl || null; this.dir = dir; this.log = log; this.clock = clock;
    this.q = []; this.written = 0; this.lastError = null; this.backend = this.url ? "postgres" : "files"; this.ready = false;
  }

  async init() {
    if (this.url) {
      try {
        const { Pool } = require("pg");
        const local = /localhost|127\.0\.0\.1/.test(this.url);
        this.pool = new Pool({ connectionString: this.url, max: 3, ssl: local ? false : { rejectUnauthorized: false } });
        await this.pool.query(`CREATE TABLE IF NOT EXISTS gd_events (
          id BIGSERIAL PRIMARY KEY, ts TIMESTAMPTZ NOT NULL, day DATE NOT NULL, type TEXT NOT NULL,
          symbol TEXT, data JSONB NOT NULL)`);
        await this.pool.query(`CREATE INDEX IF NOT EXISTS gd_events_day_type ON gd_events (day, type)`);
        await this.pool.query(`CREATE INDEX IF NOT EXISTS gd_events_ts ON gd_events (ts)`);
        this.ready = true;
        this.log("[RECORDS] connected to Postgres — permanent records on", "success");
      } catch (e) {
        this.lastError = e.message; this.backend = "files"; this.pool = null;
        this.log(`[RECORDS] Postgres unavailable (${e.message}) — falling back to files`, "error");
      }
    }
    if (!this.pool) { fs.mkdirSync(this.dir, { recursive: true }); this.ready = true; }
    this.timer = setInterval(() => this.flush().catch(() => {}), 3000);
    return this;
  }

  record(type, symbol, data, ts = this.clock()) {
    const t = new Date(ts);
    this.q.push({ ts: t.toISOString(), day: t.toISOString().slice(0, 10), type, symbol: symbol || null, data });
    if (this.q.length > 20000) this.q.splice(0, this.q.length - 20000);   // never grow without bound
  }

  async flush() {
    if (!this.ready || !this.q.length || this.flushing) return;
    this.flushing = true;
    try { while (this.q.length) { const n = this.q.length; await this._flushBatch(); if (this.q.length >= n) break; } }
    finally { this.flushing = false; }
  }

  async _flushBatch() {
    const batch = this.q.splice(0, this.pool ? 1000 : 20000);
    try {
      if (this.pool) {
        const vals = [], args = [];
        batch.forEach((r, i) => { vals.push(`($${i * 5 + 1},$${i * 5 + 2},$${i * 5 + 3},$${i * 5 + 4},$${i * 5 + 5})`); args.push(r.ts, r.day, r.type, r.symbol, JSON.stringify(r.data)); });
        await this.pool.query(`INSERT INTO gd_events (ts, day, type, symbol, data) VALUES ${vals.join(",")}`, args);
      } else {
        const byDay = {};
        for (const r of batch) (byDay[r.day] ||= []).push(JSON.stringify(r));
        for (const [d, lines] of Object.entries(byDay)) fs.appendFileSync(path.join(this.dir, `records-${d}.jsonl`), lines.join("\n") + "\n");
      }
      this.written += batch.length; this.lastError = null;
    } catch (e) {
      this.lastError = e.message; this.q.unshift(...batch);              // retry next flush
    }
  }

  async query({ type, symbol, day, from, to, limit = 5000 } = {}) {
    await this.flush();
    if (this.pool) {
      const w = [], a = [];
      if (type) { a.push(type); w.push(`type = $${a.length}`); }
      if (symbol) { a.push(symbol); w.push(`symbol = $${a.length}`); }
      if (day) { a.push(day); w.push(`day = $${a.length}`); }
      if (from) { a.push(from); w.push(`ts >= $${a.length}`); }
      if (to) { a.push(to); w.push(`ts <= $${a.length}`); }
      a.push(limit);
      const r = await this.pool.query(`SELECT ts, day, type, symbol, data FROM gd_events ${w.length ? "WHERE " + w.join(" AND ") : ""} ORDER BY ts ASC LIMIT $${a.length}`, a);
      return r.rows.map((x) => ({ ts: new Date(x.ts).toISOString(), day: String(x.day instanceof Date ? x.day.toISOString().slice(0, 10) : x.day), type: x.type, symbol: x.symbol, data: x.data }));
    }
    const files = fs.existsSync(this.dir) ? fs.readdirSync(this.dir).filter((f) => f.startsWith("records-")).sort() : [];
    const out = [];
    for (const f of files) {
      const d = f.slice(8, 18);
      if (day && d !== day) continue;
      for (const line of fs.readFileSync(path.join(this.dir, f), "utf8").split("\n")) {
        if (!line) continue;
        const r = JSON.parse(line);
        if (type && r.type !== type) continue;
        if (symbol && r.symbol !== symbol) continue;
        if (from && r.ts < from) continue;
        if (to && r.ts > to) continue;
        out.push(r); if (out.length >= limit) return out;
      }
    }
    return out;
  }

  async days() {
    await this.flush();
    if (this.pool) return (await this.pool.query(`SELECT DISTINCT day FROM gd_events ORDER BY day DESC LIMIT 400`)).rows
      .map((r) => (r.day instanceof Date ? r.day.toISOString().slice(0, 10) : String(r.day)));
    return fs.existsSync(this.dir) ? fs.readdirSync(this.dir).filter((f) => f.startsWith("records-")).map((f) => f.slice(8, 18)).sort().reverse() : [];
  }

  /** One trading day: P&L by symbol, hedge, fills, volume, fees, decisions, firm events. */
  async dailyReport(day) {
    const fills = await this.query({ type: "fill", day, limit: 100000 });
    const snaps = await this.query({ type: "snapshot", day, limit: 100000 });
    const events = await this.query({ type: "firm", day, limit: 5000 });
    const decisions = await this.query({ type: "decision", day, limit: 100000 });
    const bySym = {};
    for (const f of fills) {
      const s = (bySym[f.symbol] ||= { symbol: f.symbol, fills: 0, maker: 0, taker: 0, boughtQty: 0, soldQty: 0, boughtUsd: 0, soldUsd: 0, fees: 0 });
      s.fills++; s[f.data.taker ? "taker" : "maker"]++;
      if (f.data.side === "buy") { s.boughtQty += f.data.qty; s.boughtUsd += f.data.qty * f.data.price; }
      else { s.soldQty += f.data.qty; s.soldUsd += f.data.qty * f.data.price; }
      s.fees += f.data.fee || 0;
    }
    let first = null, last = null;
    if (snaps.length) { first = snaps[0].data; last = snaps[snaps.length - 1].data; }
    const pnl = {};
    if (first && last) for (const [sym, g] of Object.entries(last.grids || {})) {
      const g0 = first.grids?.[sym];
      pnl[sym] = +(g.pnl - (g0 ? g0.pnl : 0)).toFixed(2);
      (bySym[sym] ||= { symbol: sym, fills: 0, maker: 0, taker: 0, boughtQty: 0, soldQty: 0, boughtUsd: 0, soldUsd: 0, fees: 0 });
    }
    for (const s of Object.values(bySym)) { s.pnl = pnl[s.symbol] ?? null; s.fees = +s.fees.toFixed(2); s.boughtUsd = +s.boughtUsd.toFixed(2); s.soldUsd = +s.soldUsd.toFixed(2); }
    const actions = {};
    for (const d of decisions) actions[d.data.action] = (actions[d.data.action] || 0) + 1;
    const firm = last && first ? {
      pnl: +((last.firm?.pnl || 0) - (first.firm?.pnl || 0)).toFixed(2),
      hedgePnl: +((last.hedge?.pnl || 0) - (first.hedge?.pnl || 0)).toFixed(2),
      maxGross: Math.max(...snaps.map((x) => x.data.firm?.gross || 0)),
      maxNetBeta: Math.max(...snaps.map((x) => Math.abs(x.data.firm?.netBeta || 0))),
      worstIntraday: Math.min(...snaps.map((x) => (x.data.firm?.pnl || 0) - (first.firm?.pnl || 0))),
    } : null;
    return { day, firm, symbols: Object.values(bySym).sort((a, b) => (b.pnl ?? 0) - (a.pnl ?? 0)),
             fills: fills.length, decisions: actions, firmEvents: events.map((e) => ({ ts: e.ts, ...e.data })), snapshots: snaps.length };
  }

  status() { return { backend: this.backend, ready: this.ready, written: this.written, queued: this.q.length, lastError: this.lastError,
                      permanent: this.backend === "postgres" }; }

  async close() { clearInterval(this.timer); await this.flush(); if (this.pool) await this.pool.end(); }
}

module.exports = { Recorder };
