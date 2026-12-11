// HTTP surface for the portal desk. The snapshot route is mounted before
// the password gate and accepts only the shared secret. Everything else
// stays behind the existing login.
const crypto = require("crypto");
const fs = require("fs");
const path = require("path");
const { nyLabel, istLabel, marketPhase } = require("./market-clock");
const { PORTAL_DRIVERS, paperStates, liveStates } = require("./portal-desk");

// Unpacked and store extensions both use a chrome-extension://<32 a-p chars> origin.
const EXT_ORIGIN = /^chrome-extension:\/\/[a-p]{32}$/;

function portalCors(req, res) {
  const origin = String(req.get("origin") || "");
  if (!EXT_ORIGIN.test(origin)) return false;
  res.setHeader("Access-Control-Allow-Origin", origin);
  res.setHeader("Vary", "Origin");
  res.setHeader("Access-Control-Allow-Methods", "POST, OPTIONS");
  res.setHeader("Access-Control-Allow-Headers", "Content-Type, x-portal-secret");
  res.setHeader("Access-Control-Max-Age", "600");
  return true;
}

function secretOk(req) {
  const secret = process.env.PORTAL_INGEST_SECRET || "";
  const got = String(req.get("x-portal-secret") || "");
  if (!secret || got.length !== secret.length) return false;
  return crypto.timingSafeEqual(Buffer.from(got), Buffer.from(secret));
}

function ingest(req, res, ctx) {
  if (!secretOk(req)) return res.status(401).json({ error: "Portal ingest secret rejected." });
  if (!ctx.portal) return res.status(503).json({ error: "Desk is still starting." });
  const result = ctx.portal.ingest(req.body || {}, Date.now(), "ingest");
  if (!result.ok) return res.status(400).json(result);
  try { ctx.portal.saveFile(); } catch (_) {}
  const body = req.body || {};
  const feeds = body.feeds || {};
  for (const id of Object.keys(feeds)) ctx.run?.kick(id, feeds[id]?.data ?? feeds[id]);
  res.json({ ok: true, ids: result.ids, warnings: result.warnings, fresh: ctx.portal.fresh() });
}

function research() {
  try { return JSON.parse(fs.readFileSync(path.join(__dirname, "backtest", "portal-grid.json"), "utf8")); }
  catch (_) { return null; }
}

function deskBody(ctx) {
    const run = ctx.run;
    const m = marketPhase();
    const books = run?.state().books || {};
    return {
      mode: "SIM PAPER",
      liveOrders: false,
      clocks: { ny: nyLabel(), ist: istLabel() },
      market: m,
      portal: ctx.portal.status(Date.now(), { allowFixture: run?.allowFixture }),
      drivers: PORTAL_DRIVERS,
      rules: run?.states || paperStates(),
      paperDefaults: paperStates(),
      liveDefaults: liveStates(),
      desk: run ? run.state() : { enabled: false },
      books,
      alpaca: { configured: !!(process.env.ALPACA_KEY_ID && process.env.ALPACA_SECRET_KEY), paperOnly: true },
      research: research() ? { generatedAt: research().generatedAt, sourceNote: research().sourceNote, winners: research().winners, rows: (research().rows || []).slice(0, 40), fleet: research().fleet, objective: research().objective, goLive: research().goLive } : null,
    };
}

function mount(app, ctx) {
  app.get("/api/desk", (req, res) => res.json(deskBody(ctx)));
  app.get("/api/portal", (req, res) => res.json(ctx.portal.status(Date.now(), { allowFixture: ctx.run?.allowFixture })));
  app.get("/api/rules", (req, res) => res.json({ states: ctx.run?.states || {}, drivers: PORTAL_DRIVERS }));
  app.post("/api/rules", (req, res) => {
    const { id, state } = req.body || {};
    if (!ctx.run || !["on", "off", "shadow"].includes(state) || !(id in ctx.run.states)) return res.status(400).json({ error: "Unknown rule or state." });
    if (id === "param.collar" && state === "on") return res.status(400).json({ error: "Collar spacing stays off. It is a backtest prior only." });
    ctx.run.states[id] = state;
    ctx.recorder?.record("rule-config", null, { id, state });
    res.json({ ok: true, states: ctx.run.states });
  });
  app.get("/api/backtest", (req, res) => res.json(research() || { rows: [], note: "No backtest yet. Run npm run backtest -- --tickers all --days 60" }));
  app.post("/api/desk/kill", async (req, res) => {
    const run = ctx.run;
    if (!run) return res.status(400).json({ error: "Desk is not running." });
    run.halted = true;
    try {
      if (run.portalBook?.running) { await run.portalBook.flattenAll("kill switch"); await run.portalBook.stop("kill switch"); }
      if (run.baseBook?.running) { await run.baseBook.flattenAll("kill switch"); await run.baseBook.stop("kill switch"); }
    } catch (e) { return res.status(500).json({ error: e.message }); }
    res.json({ ok: true });
  });
}

module.exports = { ingest, mount, deskBody, secretOk, portalCors };
