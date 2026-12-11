// ============================================================
//  GRID BOT BACKEND  —  server.js
//  Features: Symbol Dropdown, Auto Limits, Telegram Alerts
// ============================================================

require("dotenv").config();
const express   = require("express");
const cors      = require("cors");
const http      = require("http");
const WebSocket = require("ws");
const ccxt      = require("ccxt");
const https     = require("https");
const crypto    = require("crypto");
const path      = require("path");
const fs        = require("fs");
const { InventoryEngine } = require("./inventory-engine");
const { AlpacaAdapter }   = require("./alpaca-adapter");
const { tune }            = require("./self-tuner");
const { DemoExchange }    = require("./demo-exchange");
const { Book }            = require("./book");
const { Recorder }        = require("./records");
const { DEFAULTS: ENGINE_DEFAULTS } = require("./inventory-engine");

// ── RULEBOOK: final desk rules, one source (rulebook.js). Chosen on Feb-Jul 2023, judged on Aug-Dec 2023
//    (backtest/final_run.py). Engine fields can still be overridden from the dashboard.
const RB = require("./rulebook");
const RULEBOOK = { ...RB.ENGINE };

const app    = express();
const server = http.createServer(app);

// ── ACCESS CONTROL ──────────────────────────────────────────
// Set DASHBOARD_PASSWORD to require a login (cookie, 30 days). On a server (RENDER /
// REQUIRE_PASSWORD set) the app refuses to serve controls until a password is configured.
const DASH_PW      = process.env.DASHBOARD_PASSWORD || "";
const MUST_HAVE_PW = !!(process.env.RENDER || process.env.REQUIRE_PASSWORD);
const AUTH_TOKEN   = DASH_PW ? crypto.createHmac("sha256", DASH_PW).update("grid-desk-session-v1").digest("hex") : "";
const cookieOf = (hdr, name) => {
  for (const part of String(hdr || "").split(";")) { const [k, ...v] = part.trim().split("="); if (k === name) return decodeURIComponent(v.join("=")); }
  return null;
};
const authed = (req) => {
  if (!DASH_PW) return !MUST_HAVE_PW;
  const c = cookieOf(req.headers.cookie, "gd_auth") || "";
  return c.length === AUTH_TOKEN.length && crypto.timingSafeEqual(Buffer.from(c), Buffer.from(AUTH_TOKEN));
};
const LOGIN_PAGE = (msg = "") => `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="theme-color" content="#0d1726"><title>Grid Desk · sign in</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0d1726;color:#e7edf6;font:16px/1.5 -apple-system,"IBM Plex Sans",Roboto,sans-serif}
form{background:#13203a;border:1px solid #22365a;border-radius:14px;padding:28px;width:min(360px,90vw)}h1{font-size:20px;margin:0 0 4px}p{color:#93a4bf;margin:0 0 18px;font-size:14px}
input{width:100%;box-sizing:border-box;background:#0d1726;border:1px solid #22365a;border-radius:8px;padding:12px;color:inherit;font:inherit}
button{margin-top:14px;width:100%;padding:12px;border:0;border-radius:8px;background:#f2c14e;color:#1b1503;font:600 16px/1 inherit;cursor:pointer}.e{color:#ef6f6f;font-size:14px;margin-top:10px}</style></head>
<body><form method="post" action="/login"><h1>Grid Desk</h1><p>${DASH_PW ? "Enter the dashboard password." : "Set DASHBOARD_PASSWORD on the server to enable sign-in."}</p>
<input type="password" name="password" autocomplete="current-password" autofocus aria-label="Password" ${DASH_PW ? "" : "disabled"}>
<button ${DASH_PW ? "" : "disabled"}>Sign in</button><div class="e" role="alert">${msg}</div></form></body></html>`;

app.set("trust proxy", 1);
app.use(cors({ origin: false }));
app.use(express.json({ limit: "12mb" }));
app.use(express.urlencoded({ extended: false }));
app.get("/healthz", (req, res) => res.json({ ok: true, running: botState.running }));
app.get("/login", (req, res) => res.type("html").send(LOGIN_PAGE()));
const loginFails = new Map();
app.post("/login", (req, res) => {
  const ip = req.ip, f = loginFails.get(ip) || { n: 0, t: 0 };
  if (f.n >= 5 && Date.now() - f.t < 10 * 60e3) return res.status(429).type("html").send(LOGIN_PAGE("Too many attempts. Try again in 10 minutes."));
  const pw = String(req.body?.password || "");
  const ok = DASH_PW && pw.length === DASH_PW.length && crypto.timingSafeEqual(Buffer.from(pw), Buffer.from(DASH_PW));
  if (!ok) { loginFails.set(ip, { n: f.n + 1, t: Date.now() }); return res.status(401).type("html").send(LOGIN_PAGE("Wrong password.")); }
  loginFails.delete(ip);
  res.setHeader("Set-Cookie", `gd_auth=${AUTH_TOKEN}; Path=/; HttpOnly; SameSite=Strict; Max-Age=${30 * 86400}${req.secure ? "; Secure" : ""}`);
  res.redirect("/");
});
app.post("/logout", (req, res) => { res.setHeader("Set-Cookie", "gd_auth=; Path=/; Max-Age=0"); res.redirect("/login"); });
const deskCtx = {};
const deskHttpEarly = require("./desk-http");
function portalSnapshot(req, res) {
  const allowed = deskHttpEarly.portalCors(req, res);
  if (req.method === "OPTIONS") return res.sendStatus(allowed ? 204 : 403);
  try { deskHttpEarly.ingest(req, res, deskCtx); }
  catch (e) { if (!res.headersSent) res.status(500).json({ error: e.message }); }
}
app.options("/api/portal/snapshot", portalSnapshot);
app.post("/api/portal/snapshot", portalSnapshot);
// ── Options market-making desk (omm.js): live options + futures hedge suggestions ──
const { OptionsDesk } = require("./omm");
const optionsDesk = new OptionsDesk({
  log: (m, l) => log(m, l),
  alpaca: process.env.ALPACA_KEY_ID && process.env.ALPACA_SECRET_KEY ? () => buildExchange("alpaca") : null,
});
// public, no market data: lets a monitor check the live feed without signing in
app.get("/api/omm/health", (req, res) => res.json(optionsDesk.health));
app.use((req, res, next) => {
  if (authed(req)) return next();
  if (req.path.startsWith("/api/")) return res.status(401).json({ error: "Sign in first." });
  res.redirect("/login");
});

const wss    = new WebSocket.Server({ server, verifyClient: (info) => authed(info.req) });

app.get("/", (req, res) => res.sendFile(path.join(__dirname, "desk-v2.html")));
app.get("/v1", (req, res) => res.sendFile(path.join(__dirname, "desk.html")));
app.get("/api/omm", async (req, res) => {
  const venue = req.query.venue === "alpaca" ? "alpaca" : "deribit";
  const symbol = String(req.query.symbol || (venue === "alpaca" ? "MU" : "BTC")).toUpperCase().replace(/[^A-Z.]/g, "").slice(0, 10);
  const feeBps = req.query.feeBps != null && req.query.feeBps !== "" && !Number.isNaN(+req.query.feeBps) ? Math.max(0, Math.min(10, +req.query.feeBps)) : null;
  let mock = null;
  if (process.env.OMM_MOCK === "1" && venue === "deribit") {   // local testing without network
    const { chain } = require("./test/omm-mock"); const S0 = { BTC: 90000, ETH: 3200, SOL: 180 }[symbol] || 100;
    mock = chain({ sym: symbol, linear: symbol === "SOL", S: S0 * (1 + 0.002 * Math.sin(Date.now() / 7000)), iv: 0.6, spreadFrac: 0.07, now: Date.now() });
  }
  try { res.json(await optionsDesk.snapshot(venue, symbol, { feeBps, mock })); }
  catch (e) { res.status(502).json({ error: e.message, venue, symbol }); }
});
// ── Options market-making PAPER trader: runs 24/7 on the server, never sends orders ──
const { OptionsPaperTrader } = require("./omm-paper");
const ommMock = (symbol) => { const { chain } = require("./test/omm-mock"); const S0 = { BTC: 90000, ETH: 3200, SOL: 180 }[symbol] || 100;
  return chain({ sym: symbol, linear: symbol === "SOL", S: S0 * (1 + 0.004 * Math.sin(Date.now() / 20000)), iv: 0.6, spreadFrac: 0.09, now: Date.now() }); };
const ommPaper = new OptionsPaperTrader({ desk: optionsDesk, log: (m, l) => log(m, l),
  hasAlpaca: !!(process.env.ALPACA_KEY_ID && process.env.ALPACA_SECRET_KEY),
  fetch: process.env.OMM_MOCK === "1" ? (m) => optionsDesk.snapshot(m.venue, m.symbol, { mock: m.venue === "deribit" ? ommMock(m.symbol) : null }) : null });
if (process.env.OMM_PAPER !== "0") setTimeout(() => ommPaper.start(), 3000);
app.get("/api/omm/paper", (req, res) => {
  if (req.query.market) { const d = ommPaper.detail(String(req.query.market)); return d ? res.json(d) : res.status(404).json({ error: "no data for that market yet" }); }
  res.json(ommPaper.summary());
});
app.post("/api/omm/paper/:action", (req, res) => {
  const a = req.params.action;
  if (a === "start") ommPaper.start(); else if (a === "stop") ommPaper.stop(); else if (a === "reset") ommPaper.reset();
  else return res.status(400).json({ error: "start, stop or reset" });
  res.json(ommPaper.summary());
});
app.get("/book", (req, res) => res.sendFile(path.join(__dirname, "book.html")));
app.get("/grid", (req, res) => res.sendFile(path.join(__dirname, "dashboard.html")));
app.get("/explain", (req, res) => res.sendFile(path.join(__dirname, "explain.html")));
app.get("/omm-lean.js", (req, res) => res.type("application/javascript").sendFile(path.join(__dirname, "omm-lean.js")));
app.get("/classic", (req, res) => res.sendFile(path.join(__dirname, "index.html")));
app.get("/api/rulebook", (req, res) => res.json({ rulebook: RULEBOOK, defaults: ENGINE_DEFAULTS, rules: RB.RULES, selection: RB.SELECTION,
  session: RB.SESSION, firm: RB.FIRM, finalRun: RB.FINAL_RUN }));

// ── Global bot state ────────────────────────────────────────
let botState = {
  series              : [],
  running             : false,
  config              : null,
  exchange            : null,
  openOrders          : [],
  entryPrice          : null,
  lastPrice           : null,
  upperLimit          : null,
  lowerLimit          : null,
  fillHistory         : [],   // every individual fill
  pendingRoundTrips   : [],   // leg 1 filled, waiting for leg 2 (target) to fill
  completedRoundTrips : [],   // both legs filled = 1 complete round trip with PnL
  logs                : [],
  loopTimer           : null,

  // ── Hedge state ─────────────────────────────────────────────────
  hedge : {
    enabled          : false,   // true when futures API key is configured
    futuresExchange  : null,    // separate ccxt binancecoinm instance
    currentShortQty  : 0,       // current futures short size in SOL (positive = short)
    targetShortQty   : 0,       // 80% of spot inventory
    spotInventory    : 0,       // SOL held in spot wallet
    lastCheckTs      : 0,       // last time hedge was checked
    lastRebalanceTs  : 0,       // last time hedge was rebalanced
    symbol           : "SOL/USD:SOL",    // COIN-M perpetual symbol
    log              : [],      // hedge-specific log
  },
};

// ============================================================
//  TELEGRAM BOT ENGINE
//  FIXES vs previous version:
//  1. fetchAllSpotPrices() failure (Railway 451 block) no longer
//     causes "no balances" — falls back to botState.lastPrice
//     for the base asset and px map is pre-seeded with it
//  2. Binance API error responses {code, msg} are now shown
//     explicitly instead of silently showing "no balances"
//  3. COIN-M / USDM fetch errors are printed, not swallowed
//  4. Distance shown in /status and as 5th restart param
// ============================================================

const tgConv   = {};
let   tgOffset = 0;

function tgPost(method, body) {
  const token = process.env.TELEGRAM_BOT_TOKEN;
  if (!token) return Promise.resolve(null);
  return new Promise((resolve) => {
    const payload = JSON.stringify(body);
    const req = https.request({
      host:"api.telegram.org", path:`/bot${token}/${method}`, method:"POST",
      headers:{"Content-Type":"application/json","Content-Length":Buffer.byteLength(payload),"User-Agent":"node"},
    }, (res) => {
      let d=""; res.on("data",c=>d+=c);
      res.on("end",()=>{try{resolve(JSON.parse(d))}catch(e){resolve(null)}});
    });
    req.on("error",()=>resolve(null));
    req.write(payload); req.end();
  });
}

async function sendTelegram(token, chatId, message) {
  if (!token)  { console.log("[TELEGRAM] SKIPPED — TELEGRAM_BOT_TOKEN not set in .env"); return; }
  if (!chatId) { console.log("[TELEGRAM] SKIPPED — TELEGRAM_CHAT_ID not set in .env"); return; }
  console.log(`[TELEGRAM] Sending: ${String(message).substring(0,80)}`);
  const r = await tgPost("sendMessage", {chat_id:chatId, text:message, parse_mode:"HTML"});
  if (r?.ok) console.log("[TELEGRAM] delivered");
  else       console.error("[TELEGRAM] error:", r?.description||"unknown");
}

function tgSend(chatId, text, keyboard) {
  const body = {chat_id:chatId, text, parse_mode:"HTML", disable_web_page_preview:true};
  if (keyboard) body.reply_markup = {inline_keyboard:keyboard};
  return tgPost("sendMessage", body);
}

function tgEdit(chatId, msgId, text, keyboard) {
  const body = {chat_id:chatId, message_id:msgId, text, parse_mode:"HTML", disable_web_page_preview:true};
  body.reply_markup = {inline_keyboard: keyboard||[]};
  return tgPost("editMessageText", body);
}

function tgAck(queryId, toast) {
  return tgPost("answerCallbackQuery", {callback_query_id:queryId, text:toast||""});
}

function mainMenu() {
  return [
    [{text:"📊 Status",      callback_data:"cb_status"   },{text:"💼 Portfolio",  callback_data:"cb_portfolio"}],
    [{text:"🔄 Restart Bot", callback_data:"cb_restart"  },{text:"⏹ Stop Bot",   callback_data:"cb_stop"     }],
    [{text:"📈 PnL Report",  callback_data:"cb_report"   },{text:"❓ Help",       callback_data:"cb_help"     }],
  ];
}

function tgStatusText() {
  const s=botState, cfg=s.config;
  if (!s.running) return "<b>Grid Bot — 🔴 STOPPED</b>\n\nBot is not running.\nTap 🔄 Restart to bring it back.";
  const st=s.stats||{};
  return `<b>Grid Bot — 🟢 RUNNING</b>

📌 <b>Symbol :</b> <code>${cfg?.symbol||"—"}</code>
💵 <b>Price  :</b> <code>$${(s.lastPrice||0).toFixed(4)}</code>
🎯 <b>Entry  :</b> <code>$${(s.entryPrice||0).toFixed(4)}</code>
🔼 <b>Upper  :</b> <code>$${(s.upperLimit||0).toFixed(4)}</code>
🔽 <b>Lower  :</b> <code>$${(s.lowerLimit||0).toFixed(4)}</code>

📦 <b>Open Orders :</b> <code>${s.openOrders.length}</code>
✅ <b>Round Trips :</b> <code>${st.totalRoundTrips||0}</code>
💰 <b>Live PnL    :</b> <code>$${(st.totalPnl||0).toFixed(4)}</code>
📊 <b>Buys / Sells:</b> <code>${st.totalBuys||0} / ${st.totalSells||0}</code>

⚙️ <b>Sell spacing :</b> <code>$${cfg?.avgSellSpacing||"—"}</code>
⚙️ <b>Buy  spacing :</b> <code>$${cfg?.avgBuySpacing||"—"}</code>
⚙️ <b>Target spread:</b> <code>$${cfg?.targetSpread||"—"}</code>
⚙️ <b>Qty / step   :</b> <code>${cfg?.qtyPerStep||"—"}</code>
📏 <b>Distance     :</b> <code>$${cfg?.distance||"—"}</code>`;
}

function tgHelpText() {
  return `<b>🤖 Grid Bot — Commands</b>

/menu       Show control panel
/status     Live bot status &amp; params
/portfolio  Full portfolio in USDT
/report     24 h PnL report
/restart    Restart with new params
/stop       Stop the bot

<b>Restart — send 5 numbers on one line:</b>
<code>sellSpread  buySpread  targetSpread  qty  distance</code>

• <b>sellSpread</b>   sell order spacing   (e.g. 1.0)
• <b>buySpread</b>    buy  order spacing   (e.g. 1.0)
• <b>targetSpread</b> profit per RT        (e.g. 0.5)
• <b>qty</b>          coins per order      (e.g. 0.1)
• <b>distance</b>     upper/lower range    (e.g. 10)

Example: <code>1.0  1.0  0.5  0.1  10</code>`;
}

function restartPromptText(lastCfg) {
  const hint = lastCfg
    ? `\n📌 <b>Last used:</b>\n<code>${lastCfg.avgSellSpacing}  ${lastCfg.avgBuySpacing}  ${lastCfg.targetSpread}  ${lastCfg.qtyPerStep}  ${lastCfg.distance}</code>\n`
    : "";
  return `🔄 <b>Restart Bot</b>${hint}
Send <b>5 numbers</b> separated by spaces:

<code>sellSpread  buySpread  targetSpread  qty  distance</code>

• <b>sellSpread</b>   sell order spacing   e.g. <code>1.0</code>
• <b>buySpread</b>    buy  order spacing   e.g. <code>1.0</code>
• <b>targetSpread</b> profit per RT        e.g. <code>0.5</code>
• <b>qty</b>          coins per order      e.g. <code>0.1</code>
• <b>distance</b>     upper/lower range    e.g. <code>10</code>

Example:
<code>1.0  1.0  0.5  0.1  10</code>`;
}

function tgReportText() {
  const now=Date.now(), fromTs=now-24*60*60*1000;
  const r=getRoundTripReport(fromTs, now), cfg=botState.config;
  return `<b>📈 24 h PnL Report</b>

Symbol  : <code>${cfg?.symbol||"—"}</code>
RTs     : <code>${r.count}</code>
PnL/RT  : <code>+$${(r.perRtPnl||0).toFixed(4)}</code>
Total   : <b>+$${(r.pnl||0).toFixed(4)} USDT</b>
Buys    : <code>${r.periodBuys}</code>   Sells: <code>${r.periodSells}</code>
Win rate: <code>${r.winRate}%</code>`;
}

// ── Portfolio timestamp sync ─────────────────────────────────
// -1021 means Railway's clock drifted from Binance.
// We fetch Binance server time once per portfolio call, cache the
// offset for 60 s, then add it to every Date.now() in the signed
// requests below.  This is separate from syncExchangeTime() which
// only patches the CCXT exchange object.
let _portfolioTsOffset = 0;
let _portfolioTsLastFetch = 0;

async function getPortfolioTsOffset() {
  const now = Date.now();
  if (now - _portfolioTsLastFetch < 60_000) return _portfolioTsOffset; // cached
  try {
    const serverTime = await new Promise((resolve, reject) => {
      https.get({ host:"api.binance.com", path:"/api/v3/time", headers:{"User-Agent":"node"} }, (res) => {
        let raw=""; res.on("data",c=>raw+=c);
        res.on("end",()=>{ try{resolve(JSON.parse(raw).serverTime)}catch(e){reject(e)} });
      }).on("error", reject);
    });
    _portfolioTsOffset    = serverTime - Date.now();
    _portfolioTsLastFetch = Date.now();
    console.log(`[PORTFOLIO TS] offset=${_portfolioTsOffset}ms`);
  } catch(e) {
    console.log(`[PORTFOLIO TS] sync failed (${e.message}), using 0`);
  }
  return _portfolioTsOffset;
}

// Corrected timestamp for Binance signed requests
async function binanceTs() { return Date.now() + await getPortfolioTsOffset(); }

function fapiSignedGet(path, apiKey, secretKey, ts) {
  return new Promise((resolve, reject) => {
    const q=`timestamp=${ts}&recvWindow=60000`;
    const sig=crypto.createHmac("sha256",secretKey).update(q).digest("hex");
    https.get({host:"fapi.binance.com",path:`${path}?${q}&signature=${sig}`,headers:{"X-MBX-APIKEY":apiKey,"User-Agent":"node"}},
      (res)=>{let raw="";res.on("data",c=>raw+=c);res.on("end",()=>{try{resolve(JSON.parse(raw))}catch(e){reject(new Error(raw.slice(0,200)))}});
    }).on("error",reject);
  });
}

// ── FIX 1: fetchAllSpotPrices via dapi (works from Railway) ──
// api.binance.com/api/v3/ticker/price is geo-blocked on Railway (451).
// We try it first, but pre-seed the map with botState.lastPrice so
// the base asset always converts correctly even if the fetch fails.
async function fetchAllSpotPrices() {
  const base      = (botState.config?.symbol||"SOL/FDUSD").split("/")[0];
  const livePrice = botState.lastPrice || 0;

  // Pre-seed with the live price we already have from the running bot
  const map = {};
  if (base && livePrice) map[`${base}USDT`] = livePrice;

  // Try to fetch full ticker list — may fail on Railway (geo-block)
  try {
    const raw = await new Promise((resolve, reject) => {
      https.get({host:"api.binance.com",path:"/api/v3/ticker/price",headers:{"User-Agent":"node"}},
        (res)=>{let d="";res.on("data",c=>d+=c);res.on("end",()=>{try{resolve(JSON.parse(d))}catch(e){reject(e)}});
      }).on("error",reject);
    });
    if (Array.isArray(raw)) {
      raw.forEach(t=>{ map[t.symbol]=parseFloat(t.price); });
      console.log(`[PORTFOLIO] fetched ${raw.length} ticker prices`);
    }
  } catch(e) {
    // Geo-blocked on Railway — not an error, we'll use the pre-seeded base price
    console.log(`[PORTFOLIO] ticker fetch skipped (${e.message}) — using live bot price for ${base}`);
  }

  return map;
}

// ── FIX 2: coinToUsdt uses botState.lastPrice as ultimate fallback ─
function coinToUsdt(asset, qty, px) {
  if (!qty||qty===0) return 0;
  if (asset==="USDT") return qty;
  const stables=["FDUSD","BUSD","TUSD","USDC","DAI","USDP"];
  if (stables.includes(asset)) return qty*(px[`${asset}USDT`]||1);
  if (px[`${asset}USDT`])      return qty*px[`${asset}USDT`];
  if (px[`${asset}BTC`]&&px["BTCUSDT"]) return qty*px[`${asset}BTC`]*px["BTCUSDT"];
  if (px[`${asset}ETH`]&&px["ETHUSDT"]) return qty*px[`${asset}ETH`]*px["ETHUSDT"];
  // Last resort: use bot's live price if this IS the base trading asset
  const base=(botState.config?.symbol||"SOL/FDUSD").split("/")[0];
  if (asset===base && botState.lastPrice) return qty*botState.lastPrice;
  return 0;
}

// ── FIX 3: tgPortfolioText with proper error surfacing ────────
async function tgPortfolioText() {
  const apiKey    = process.env.BINANCE_API_KEY;
  const secretKey = process.env.BINANCE_SECRET_KEY;
  const futKey    = process.env.FUTURES_API_KEY    || apiKey;
  const futSecret = process.env.FUTURES_SECRET_KEY || secretKey;
  if (!apiKey||!secretKey) return "❌ API keys not configured in .env";

  // Sync clock ONCE before any signed request — fixes -1021 on Railway
  const ts = await binanceTs();

  const px        = await fetchAllSpotPrices();
  const botSymbol = botState.config?.symbol||"SOL/FDUSD";
  const base      = botSymbol.split("/")[0];

  // spotGet uses the synced ts, not raw Date.now()
  const spotGet = (path) => new Promise((res,rej)=>{
    const q=`timestamp=${ts}&recvWindow=60000`;
    const sig=crypto.createHmac("sha256",secretKey).update(q).digest("hex");
    https.get({host:"api.binance.com",path:`${path}?${q}&signature=${sig}`,
      headers:{"X-MBX-APIKEY":apiKey,"User-Agent":"node"}},
      (r)=>{let d="";r.on("data",c=>d+=c);r.on("end",()=>{try{res(JSON.parse(d))}catch(e){rej(e)}});
    }).on("error",rej);
  });

  // ── 1. SPOT ────────────────────────────────────────────────
  let spotLines="", spotTotal=0;
  try {
    const spotData = await spotGet("/api/v3/account");

    // FIX: detect Binance error response before trying to iterate
    if (spotData.code && spotData.msg) {
      spotLines = `  ❌ Binance error ${spotData.code}: ${spotData.msg}\n`;
    } else {
      const nonZero=(spotData.balances||[]).filter(b=>
        parseFloat(b.free||0)+parseFloat(b.locked||0)>0.00001
      );
      for (const b of nonZero) {
        const qty   =parseFloat(b.free||0)+parseFloat(b.locked||0);
        const usdVal=coinToUsdt(b.asset,qty,px);
        if (usdVal<0.01) continue;
        spotTotal+=usdVal;
        const lk=parseFloat(b.locked||0)>0?` <i>(${parseFloat(b.locked).toFixed(4)} locked)</i>`:"";
        spotLines+=`  <code>${b.asset.padEnd(8)}</code>${qty.toFixed(4)}${lk} ≈ <b>$${usdVal.toFixed(2)}</b>\n`;
      }
      if (!spotLines) spotLines="  (no non-zero balances)\n";
    }
  } catch(e) { spotLines=`  ❌ ${e.message}\n`; }

  // ── 2. COIN-M Futures ──────────────────────────────────────
  let coinmLines="", coinmTotal=0;
  try {
    const coinmData = await dapiSignedRequest("/dapi/v1/account", futKey, futSecret, ts);

    // FIX: detect Binance error response
    if (coinmData.code && coinmData.msg) {
      coinmLines = `  ❌ Binance error ${coinmData.code}: ${coinmData.msg}\n`;
    } else if (Array.isArray(coinmData.assets)) {
      for (const a of coinmData.assets) {
        const wallet =parseFloat(a.walletBalance   ||0);
        const unrealP=parseFloat(a.unrealizedProfit||0);
        const equity =wallet+unrealP;
        if (Math.abs(equity)<0.000001) continue;
        const coinPrice=px[`${a.asset}USDT`]||botState.lastPrice||0;
        const usdVal   =coinToUsdt(a.asset,equity,px);
        coinmTotal    +=usdVal;
        const pnlNote =unrealP!==0?` (uPnL ${unrealP>=0?"+":""}${unrealP.toFixed(4)} ${a.asset})`:"";
        const calcNote=coinPrice>0?` × $${coinPrice.toFixed(2)}`:"";
        coinmLines+=`  <code>${a.asset.padEnd(6)}</code>${equity.toFixed(4)}${calcNote}${pnlNote} = <b>$${usdVal.toFixed(2)}</b>\n`;
      }
      // Show open positions
      try {
        const pos=await dapiSignedRequest("/dapi/v1/positionRisk",futKey,futSecret,ts);
        if (Array.isArray(pos)) {
          pos.filter(p=>parseFloat(p.positionAmt)!==0).forEach(p=>{
            const side=parseFloat(p.positionAmt)<0?"SHORT":"LONG";
            const uPnl=parseFloat(p.unRealizedProfit||0);
            coinmLines+=`  📍 ${p.symbol} ${side}  uPnL: ${uPnl>=0?"+":""}$${uPnl.toFixed(2)}\n`;
          });
        }
      } catch(_){}
      if (!coinmLines) coinmLines="  (no balances)\n";
    } else {
      coinmLines=`  ⚠️ Unexpected response: ${JSON.stringify(coinmData).slice(0,120)}\n`;
    }
  } catch(e) { coinmLines=`  ❌ ${e.message}\n`; }

  // ── 3. USDM Futures ────────────────────────────────────────
  let usdmLines="", usdmTotal=0;
  try {
    const usdmData = await fapiSignedGet("/fapi/v2/account", futKey, futSecret, ts);

    // FIX: detect Binance error response
    if (usdmData.code && usdmData.msg) {
      usdmLines=`  ❌ Binance error ${usdmData.code}: ${usdmData.msg}\n`;
    } else if (Array.isArray(usdmData.assets)) {
      for (const a of usdmData.assets) {
        const w=parseFloat(a.walletBalance||0),u=parseFloat(a.unrealizedProfit||0);
        const equity=w+u;
        if (Math.abs(equity)<0.01) continue;
        usdmTotal+=equity;
        const pnlNote=u!==0?` (PnL ${u>=0?"+":""}$${u.toFixed(2)})`:"";
        usdmLines+=`  <code>${a.asset.padEnd(8)}</code>$${equity.toFixed(2)}${pnlNote}\n`;
      }
      // Open positions
      try {
        const posData=await fapiSignedGet("/fapi/v2/positionRisk",futKey,futSecret,ts);
        if (Array.isArray(posData)) {
          posData.filter(p=>parseFloat(p.positionAmt)!==0).forEach(p=>{
            const side=parseFloat(p.positionAmt)<0?"SHORT":"LONG";
            const uPnl=parseFloat(p.unRealizedProfit||0);
            usdmLines+=`  📍 ${p.symbol} ${side}  uPnL: ${uPnl>=0?"+":""}$${uPnl.toFixed(2)}\n`;
          });
        }
      } catch(_){}
      if (!usdmLines) usdmLines="  (no balances)\n";
    } else if (usdmData.totalWalletBalance!==undefined) {
      const w=parseFloat(usdmData.totalWalletBalance||0),u=parseFloat(usdmData.totalUnrealizedProfit||0);
      usdmTotal=w+u;
      usdmLines=`  <code>USDT    </code>$${usdmTotal.toFixed(2)} (PnL ${u>=0?"+":""}$${u.toFixed(2)})\n`;
    } else {
      usdmLines=`  ⚠️ Unexpected response: ${JSON.stringify(usdmData).slice(0,120)}\n`;
    }
  } catch(e) { usdmLines=`  ❌ ${e.message}\n`; }

  const grandTotal=spotTotal+coinmTotal+usdmTotal;
  const livePrice =botState.lastPrice||px[`${base}USDT`]||0;

  return `<b>💼 Portfolio Report</b>
<i>${new Date().toLocaleString()}</i>

━━━━━━━━━━━━━━━━━━━━━━━━━
🏦 <b>SPOT Wallet</b>
${spotLines}  Subtotal: <b>$${spotTotal.toFixed(2)}</b>

━━━━━━━━━━━━━━━━━━━━━━━━━
📉 <b>COIN-M Futures</b>
${coinmLines}  Subtotal: <b>$${coinmTotal.toFixed(2)}</b>

━━━━━━━━━━━━━━━━━━━━━━━━━
📈 <b>USDM Futures</b>
${usdmLines}  Subtotal: <b>$${usdmTotal.toFixed(2)}</b>

━━━━━━━━━━━━━━━━━━━━━━━━━
💵 <b>TOTAL: $${grandTotal.toFixed(2)} USDT</b>
<i>${base} price: $${livePrice.toFixed(4)}</i>`;
}

async function tgDoRestart(chatId, sellSpread, buySpread, targetSpread, qty, distance) {
  const prev=botState.config;
  if (!prev) {
    await tgSend(chatId,"❌ No previous config. Start from web UI first.",mainMenu());
    return;
  }
  if (prev.strategyMode === "auto") {
    await tgSend(chatId,"🤖 This bot runs in <b>AUTO</b> mode — spacing, target and qty are chosen by the engine, so manual restart numbers don't apply.\nUse /stop, then start again from the web UI.",mainMenu());
    return;
  }
  await tgSend(chatId,
    `⏳ Restarting...\n\nSell spacing : <code>$${sellSpread}</code>\nBuy  spacing : <code>$${buySpread}</code>\nTarget spread: <code>$${targetSpread}</code>\nQty / step   : <code>${qty}</code>\nDistance     : <code>$${distance}</code>`
  );
  if (botState.running) {
    clearInterval(botState.loopTimer); botState.running=false;
    try{await cancelAllOrders();}catch(e){}
    log("Telegram restart: stopped previous session","warn");
  }
  const cfg={...prev,avgSellSpacing:sellSpread,avgBuySpacing:buySpread,targetSpread,qtyPerStep:qty,distance,
    apiKey:process.env.BINANCE_API_KEY, secretKey:process.env.BINANCE_SECRET_KEY,
    telegramToken:process.env.TELEGRAM_BOT_TOKEN, telegramChatId:process.env.TELEGRAM_CHAT_ID};
  try {
    const exchange=buildExchange(cfg.priceSource,cfg.apiKey,cfg.secretKey);
    await exchange.loadMarkets(); await syncExchangeTime(exchange);
    const entryPrice=await getCurrentPrice(exchange,cfg.symbol);
    const upperLimit=parseFloat((entryPrice+cfg.distance).toFixed(8));
    const lowerLimit=parseFloat((entryPrice-cfg.distance).toFixed(8));
    Object.assign(botState,{config:cfg,exchange,entryPrice,lastPrice:entryPrice,
      upperLimit,lowerLimit,running:true,openOrders:[],fillHistory:[],
      pendingRoundTrips:[],completedRoundTrips:[],logs:[],loopCount:0,lastNotifiedRt:0});
    try{await exchange.cancelAllOrders(cfg.symbol);}catch(e){
      try{const p2=await exchange.fetchOpenOrders(cfg.symbol);
          for(const o of p2){try{await exchange.cancelOrder(o.id,cfg.symbol);}catch(_){}}
      }catch(_){}
    }
    await maintainGrid(entryPrice);
    botState.loopTimer=setInterval(gridLoop,5000);
    log(`Telegram restart: RUNNING | Entry $${entryPrice} | ${cfg.symbol}`,"success");
    broadcast("state",buildStateSnapshot());
    await tgSend(chatId,
      `✅ <b>Bot Restarted!</b>\n\nSymbol : <code>${cfg.symbol}</code>\nEntry  : <code>$${entryPrice.toFixed(4)}</code>\nUpper  : <code>$${upperLimit.toFixed(4)}</code>\nLower  : <code>$${lowerLimit.toFixed(4)}</code>\nRange  : <code>±$${distance}</code>`,
      mainMenu());
  } catch(err) {
    log(`Telegram restart failed: ${err.message}`,"error");
    await tgSend(chatId,`❌ Restart failed:\n<code>${err.message}</code>`,mainMenu());
  }
}

async function handleTgUpdate(update) {
  const allowedId=String(process.env.TELEGRAM_CHAT_ID||"");
  if (update.callback_query) {
    const cb=update.callback_query, fromId=String(cb.from?.id||""), msgId=cb.message?.message_id;
    if (allowedId&&fromId!==allowedId){await tgAck(cb.id,"Unauthorized");return;}
    await tgAck(cb.id);
    switch(cb.data){
      case "cb_status":    await tgEdit(fromId,msgId,tgStatusText(),mainMenu()); break;
      case "cb_portfolio":
        await tgEdit(fromId,msgId,"⏳ Fetching balances from all accounts...",null);
        await tgEdit(fromId,msgId,await tgPortfolioText(),mainMenu()); break;
      case "cb_report":    await tgEdit(fromId,msgId,tgReportText(),mainMenu()); break;
      case "cb_help":      await tgEdit(fromId,msgId,tgHelpText(),mainMenu()); break;
      case "cb_stop":
        if (!botState.running){await tgEdit(fromId,msgId,"ℹ️ Bot already stopped.",mainMenu());break;}
        clearInterval(botState.loopTimer);botState.running=false;
        try{await cancelAllOrders();}catch(e){}
        log("Telegram cb_stop","warn");broadcast("state",buildStateSnapshot());
        await tgEdit(fromId,msgId,`🛑 <b>Bot Stopped</b>\n\nSymbol: <code>${botState.config?.symbol||"—"}</code>\nLast Price: <code>$${botState.lastPrice||"—"}</code>\nTime: ${new Date().toLocaleString()}`,mainMenu());break;
      case "cb_restart":
        tgConv[fromId]={step:"awaiting_params"};
        await tgEdit(fromId,msgId,restartPromptText(botState.config),[[{text:"❌ Cancel",callback_data:"cb_cancel_restart"}]]);break;
      case "cb_cancel_restart":
        delete tgConv[fromId];
        await tgEdit(fromId,msgId,"❌ Restart cancelled.",mainMenu());break;
      default: await tgEdit(fromId,msgId,tgStatusText(),mainMenu());
    }
    return;
  }
  if (update.message) {
    const msg=update.message, fromId=String(msg.chat?.id||""), text=(msg.text||"").trim();
    if (allowedId&&fromId!==allowedId) return;
    const conv=tgConv[fromId];
    if (conv?.step==="awaiting_params"&&!text.startsWith("/")) {
      const parts=text.split(/\s+/).map(Number);
      if (parts.length!==5||parts.some(isNaN)||parts.some(v=>v<=0)){
        await tgSend(fromId,
          `❌ Need exactly <b>5 positive numbers</b>:\n<code>sellSpread  buySpread  targetSpread  qty  distance</code>\n\nExample: <code>1.0  1.0  0.5  0.1  10</code>`,
          [[{text:"❌ Cancel",callback_data:"cb_cancel_restart"}]]);
        return;
      }
      delete tgConv[fromId];
      const [ss,bs,ts,q,dist]=parts;
      await tgDoRestart(fromId,ss,bs,ts,q,dist);
      return;
    }
    const cmd=text.split(/\s+/)[0].toLowerCase();
    switch(cmd){
      case "/start":
      case "/menu":
        await tgSend(fromId,`👋 <b>Grid Bot Control Panel</b>\n\nBot is <b>${botState.running?"🟢 RUNNING":"🔴 STOPPED"}</b>\n\nChoose an action:`,mainMenu());break;
      case "/status":   await tgSend(fromId,tgStatusText(),mainMenu()); break;
      case "/portfolio":
        await tgSend(fromId,"⏳ Fetching all account balances...");
        await tgSend(fromId,await tgPortfolioText(),mainMenu()); break;
      case "/report":   await tgSend(fromId,tgReportText(),mainMenu()); break;
      case "/stop":
        if (!botState.running){await tgSend(fromId,"ℹ️ Bot is not running.",mainMenu());break;}
        clearInterval(botState.loopTimer);botState.running=false;
        try{await cancelAllOrders();}catch(e){}
        log("Telegram /stop","warn");broadcast("state",buildStateSnapshot());
        await tgSend(fromId,`🛑 <b>Bot Stopped</b>\n\nLast Price: <code>$${botState.lastPrice||"—"}</code>\nTime: ${new Date().toLocaleString()}`,mainMenu());break;
      case "/restart":
        tgConv[fromId]={step:"awaiting_params"};
        await tgSend(fromId,restartPromptText(botState.config)); break;
      case "/help":     await tgSend(fromId,tgHelpText(),mainMenu()); break;
      default:
        if (!conv) await tgSend(fromId,"Use /menu or tap the buttons below:",mainMenu());
    }
  }
}

function startTelegramPoller() {
  const token=process.env.TELEGRAM_BOT_TOKEN;
  if (!token){console.log("[TG POLLER] Skipped — TELEGRAM_BOT_TOKEN not in .env");return;}
  console.log("[TG POLLER] Started — polling every 2 s");
  tgPost("setMyCommands",{commands:[
    {command:"menu",      description:"Show control panel"},
    {command:"status",    description:"Live bot status & params"},
    {command:"portfolio", description:"Full portfolio in USDT"},
    {command:"report",    description:"24 h PnL report"},
    {command:"restart",   description:"Restart with 5 new params"},
    {command:"stop",      description:"Stop the bot"},
    {command:"help",      description:"Command reference"},
  ]}).catch(()=>{});
  const poll=()=>{
    const path=`/bot${token}/getUpdates?offset=${tgOffset}&timeout=1&allowed_updates=message,callback_query`;
    https.get({host:"api.telegram.org",path,headers:{"User-Agent":"node"}},(res)=>{
      let raw="";res.on("data",c=>raw+=c);
      res.on("end",async()=>{
        try{
          const data=JSON.parse(raw);
          if (data.ok&&Array.isArray(data.result)){
            for(const upd of data.result){
              tgOffset=upd.update_id+1;
              handleTgUpdate(upd).catch(e=>console.error("[TG POLLER] err:",e.message));
            }
          }
        }catch(_){}
      });
    }).on("error",()=>{});
  };
  setInterval(poll,2000);
}


// ── WebSocket broadcast ──────────────────────────────────────
function broadcast(type, data) {
  const msg = JSON.stringify({ type, data, ts: Date.now() });
  wss.clients.forEach(client => {
    if (client.readyState === WebSocket.OPEN) client.send(msg);
  });
}

// ── Log helper ───────────────────────────────────────────────
function log(msg, level = "info") {
  const entry = { msg, level, ts: new Date().toISOString() };
  botState.logs.unshift(entry);
  if (botState.logs.length > 200) botState.logs.pop();
  broadcast("log", entry);
  console.log(`[${level.toUpperCase()}] ${msg}`);
}
// ============================================================
//  HEDGE ENGINE
//  Strategy: Short futures = 80% of spot SOL inventory
//  Only rebalance if gap >= 1 SOL (fee protection)
// ============================================================

function logHedge(msg, level = "info") {
  const entry = { msg: `[HEDGE] ${msg}`, level, ts: new Date().toISOString() };
  botState.logs.unshift(entry);
  if (botState.logs.length > 200) botState.logs.pop();
  broadcast("log", entry);
  console.log(`[HEDGE/${level.toUpperCase()}] ${msg}`);
  botState.hedge.log.unshift(entry);
  if (botState.hedge.log.length > 50) botState.hedge.log.pop();
}

// Fetch current spot SOL balance from Binance spot wallet
async function fetchSpotSOLBalance(exchange) {
  const balance = await exchange.fetchBalance();
  // Symbol base asset — e.g. SOL/FDUSD → base is SOL
  const base = (botState.config?.symbol || "SOL/FDUSD").split("/")[0];
  const free  = parseFloat(balance?.free?.[base]  || 0);
  const used  = parseFloat(balance?.used?.[base]  || 0);
  return parseFloat((free + used).toFixed(4));  // total held (including open sell orders)
}

// ── Raw signed HTTPS request to Binance COIN-M API ─────────────────────────
// Bypasses CCXT fetch entirely — avoids the "fetch failed" network issue
// COIN-M endpoint: dapi.binance.com
function dapiSignedRequest(path, apiKey, secretKey, tsOverride) {
  return new Promise((resolve, reject) => {
    const timestamp = tsOverride || Date.now();  // use synced ts when provided
    const queryStr  = `timestamp=${timestamp}&recvWindow=60000`;
    const signature = crypto.createHmac("sha256", secretKey).update(queryStr).digest("hex");
    const fullPath  = `${path}?${queryStr}&signature=${signature}`;

    https.get({
      host   : "dapi.binance.com",
      path   : fullPath,
      headers: { "X-MBX-APIKEY": apiKey, "User-Agent": "node" },
    }, (res) => {
      let raw = "";
      res.on("data", c => raw += c);
      res.on("end", () => {
        try { resolve(JSON.parse(raw)); }
        catch(e) { reject(new Error("Bad JSON: " + raw.slice(0, 200))); }
      });
    }).on("error", reject);
  });
}

// Fetch current short position from COIN-M via raw HTTPS (bypasses CCXT fetch)
// Returns SOL quantity (positive = short) or null if fetch failed
async function fetchFuturesShortQty(futuresEx, symbol) {
  try {
    const cfg       = botState.config;
    const apiKey    = process.env.FUTURES_API_KEY    || cfg.apiKey;
    const secretKey = process.env.FUTURES_SECRET_KEY || cfg.secretKey;
    const base      = symbol.split("/")[0].toUpperCase();  // "SOL"

    // GET /dapi/v1/positionRisk — returns all positions
    const data = await dapiSignedRequest("/dapi/v1/positionRisk", apiKey, secretKey);

    if (!Array.isArray(data)) {
      logHedge(`Unexpected positionRisk response: ${JSON.stringify(data).slice(0,200)}`, "error");
      return null;
    }

    // Log all non-zero positions
    const nonZero = data.filter(p => parseFloat(p.positionAmt) !== 0);
    logHedge(`COIN-M positions (${nonZero.length} open): ${nonZero.map(p => `${p.symbol}=${p.positionAmt}`).join(", ") || "none"}`);

    for (const pos of nonZero) {
      if (!pos.symbol.toUpperCase().startsWith(base)) continue;

      const contracts  = parseFloat(pos.positionAmt);   // negative = short
      const markPrice  = parseFloat(pos.markPrice || botState.lastPrice || 85);
      // COIN-M contract size = 10 USD for SOL perpetual
      const contractSz = 10;
      const solQty     = parseFloat((Math.abs(contracts) * contractSz / markPrice).toFixed(4));

      logHedge(`${pos.symbol}: ${contracts} contracts × $${contractSz} / $${markPrice} = ${solQty} SOL`);

      if (contracts < 0) return solQty;   // short ✅
      if (contracts > 0) {
        logHedge(`WARNING: LONG position ${solQty} SOL on ${pos.symbol}`, "warn");
        return 0;
      }
    }

    logHedge(`No ${base} COIN-M position found — flat`);
    return 0;

  } catch (err) {
    logHedge(`fetchFuturesShortQty ERROR: ${err.message}`, "error");
    return null;  // null = fetch failed → safety block will trigger
  }
}

// Core hedge rebalance — called every 12 loops (~60 seconds)
async function checkAndRebalanceHedge() {
  const h   = botState.hedge;
  const cfg = botState.config;
  if (!h.enabled || !h.futuresExchange) return;

  try {
    h.lastCheckTs = Date.now();

    // ── 1. Fetch current spot inventory ─────────────────────────────────────
    const spotQty = await fetchSpotSOLBalance(botState.exchange);
    h.spotInventory = spotQty;

    // ── 2. Calculate target short (80% of spot) ──────────────────────────────
    const hedgeFrac   = Math.min(1, Math.max(0, (parseFloat(cfg?.hedgePct) || 80) / 100));   // was hard-coded 0.8
    const targetShort = parseFloat((spotQty * hedgeFrac).toFixed(4));
    h.targetShortQty  = targetShort;

    // ── 3. Always fetch live futures position ────────────────────────────────
    const currentShort = await fetchFuturesShortQty(h.futuresExchange, h.symbol);

    // ⚠️  SAFETY: if fetch returned null (API error), NEVER place an order
    if (currentShort === null) {
      logHedge(`⚠️ Position fetch failed — SKIPPING rebalance to prevent duplicate hedging`, "warn");
      return;
    }

    h.currentShortQty = currentShort;

    const diff    = parseFloat((targetShort - currentShort).toFixed(4));
    const absDiff = Math.abs(diff);

    logHedge(`Spot: ${spotQty} SOL | Target short: ${targetShort} | Current short: ${currentShort} | Diff: ${diff > 0 ? "+" : ""}${diff}`);

    // ── 4. Only rebalance if diff >= threshold (user-configured, default 1 SOL) ──
    const rebalanceThreshold = parseFloat(botState.config?.hedgeThreshold || 1);
    if (absDiff < rebalanceThreshold) {
      logHedge(`Diff ${absDiff.toFixed(4)} SOL < threshold ${rebalanceThreshold} SOL — no action (fee protection)`);
      return;
    }

    // ⚠️  SAFETY: if currentShort is 0 but spotInventory > 2 SOL, something is wrong
    if (currentShort === 0 && spotQty > 2 && diff > 0) {
      logHedge(`⚠️ SAFETY BLOCK: currentShort=0 but spot=${spotQty} SOL — position fetch may be unreliable. Check logs above and manually verify on Binance before re-enabling.`, "error");
      if (cfg?.telegramToken && cfg?.telegramChatId) {
        await sendTelegram(cfg.telegramToken, cfg.telegramChatId,
          `⚠️ HEDGE SAFETY BLOCK
Bot detected spot=${spotQty} SOL but futures short=0.
This may be a position read error.
NO ORDER was placed.
Please check your COIN-M position on Binance manually.`
        );
      }
      return;
    }

    // ── 5. Rebalance ─────────────────────────────────────────────────────────
    const currentPrice = botState.lastPrice || 0;

    // COIN-M orders are placed in CONTRACTS (each = $10 USD)
    // contracts = SOL qty × currentPrice / contractSize(10)
    // e.g. 2.4 SOL @ $85 = 2.4 × 85 / 10 = 20.4 → round to 20 contracts
    const contractSize = 10;  // SOLUSD COIN-M = $10 per contract
    const contractsNeeded = Math.round(absDiff * currentPrice / contractSize);

    if (contractsNeeded < 1) {
      logHedge(`Diff ${absDiff} SOL = ${(absDiff * currentPrice / contractSize).toFixed(2)} contracts — too small, skip`, "info");
      return;
    }

    // Limit price: slight offset from current price to get filled quickly
    // Selling (increasing short) → price slightly BELOW market (more likely to fill)
    // Buying  (reducing short)   → price slightly ABOVE market (more likely to fill)
    // 0.05% offset — tight enough to fill fast, avoids market order slippage
    const LIMIT_OFFSET = 0.0005;

    // Place order via raw HTTPS — CCXT coinm fetch is unreliable
    const apiKey    = process.env.FUTURES_API_KEY    || cfg.apiKey;
    const secretKey = process.env.FUTURES_SECRET_KEY || cfg.secretKey;

    // Get exact symbol name Binance uses (e.g. SOLUSD_PERP)
    // dapi.binance.com uses "SOLUSD_PERP" not "SOL/USD:SOL"
    const base        = h.symbol.split("/")[0].toUpperCase();  // "SOL"
    const binanceSymbol = `${base}USD_PERP`;

    if (diff > 0) {
      const limitPrice = parseFloat((currentPrice * (1 - LIMIT_OFFSET)).toFixed(2));
      logHedge(`Increasing short: ${absDiff} SOL = ${contractsNeeded} contracts | Limit SELL @ $${limitPrice}`, "info");

      const params = `symbol=${binanceSymbol}&side=SELL&type=LIMIT&quantity=${contractsNeeded}&price=${limitPrice}&timeInForce=GTC&timestamp=${Date.now()}&recvWindow=60000`;
      const sig    = crypto.createHmac("sha256", secretKey).update(params).digest("hex");
      const result = await new Promise((res, rej) => {
        const req = https.request({
          host: "dapi.binance.com", path: "/dapi/v1/order", method: "POST",
          headers: { "X-MBX-APIKEY": apiKey, "Content-Type": "application/x-www-form-urlencoded", "User-Agent": "node" },
        }, (r) => { let d=""; r.on("data",c=>d+=c); r.on("end",()=>{ try{res(JSON.parse(d))}catch(e){rej(new Error(d))} }); });
        req.on("error", rej);
        req.write(`${params}&signature=${sig}`);
        req.end();
      });
      if (result.orderId) {
        logHedge(`Limit SELL placed: +${contractsNeeded} contracts @ $${limitPrice} | orderId: ${result.orderId}`, "success");
        h.currentShortQty = parseFloat((currentShort + absDiff).toFixed(4));
      } else {
        logHedge(`Order failed: ${JSON.stringify(result)}`, "error");
      }

    } else {
      const limitPrice = parseFloat((currentPrice * (1 + LIMIT_OFFSET)).toFixed(2));
      logHedge(`Reducing short: ${absDiff} SOL = ${contractsNeeded} contracts | Limit BUY @ $${limitPrice}`, "info");

      const params = `symbol=${binanceSymbol}&side=BUY&type=LIMIT&quantity=${contractsNeeded}&price=${limitPrice}&timeInForce=GTC&reduceOnly=true&timestamp=${Date.now()}&recvWindow=60000`;
      const sig    = crypto.createHmac("sha256", secretKey).update(params).digest("hex");
      const result = await new Promise((res, rej) => {
        const req = https.request({
          host: "dapi.binance.com", path: "/dapi/v1/order", method: "POST",
          headers: { "X-MBX-APIKEY": apiKey, "Content-Type": "application/x-www-form-urlencoded", "User-Agent": "node" },
        }, (r) => { let d=""; r.on("data",c=>d+=c); r.on("end",()=>{ try{res(JSON.parse(d))}catch(e){rej(new Error(d))} }); });
        req.on("error", rej);
        req.write(`${params}&signature=${sig}`);
        req.end();
      });
      if (result.orderId) {
        logHedge(`Limit BUY placed: -${contractsNeeded} contracts @ $${limitPrice} | orderId: ${result.orderId}`, "success");
        h.currentShortQty = parseFloat((currentShort - absDiff).toFixed(4));
      } else {
        logHedge(`Order failed: ${JSON.stringify(result)}`, "error");
      }
    }

    h.lastRebalanceTs = Date.now();

    // ── 6. Telegram notification ──────────────────────────────────────────────
    if (cfg?.telegramToken && cfg?.telegramChatId) {
      const action = diff > 0 ? `Increased short +${absDiff} SOL` : `Reduced short -${absDiff} SOL`;
      await sendTelegram(cfg.telegramToken, cfg.telegramChatId,
        `🛡 Hedge Rebalanced
${action}
Spot: ${spotQty} SOL
Short: ${h.currentShortQty} SOL (target: ${targetShort})
Price: $${currentPrice.toFixed(2)}`
      );
    }

  } catch (err) {
    logHedge(`Rebalance error: ${err.message}`, "error");
  }
}



// ── Round helpers ────────────────────────────────────────────
function roundPrice(price, tickSize) {
  if (!tickSize) return parseFloat(price.toFixed(8));
  const decimals = (tickSize.toString().split(".")[1] || "").length;
  return parseFloat(price.toFixed(decimals));
}
function roundQty(qty, stepSize) {
  if (!stepSize) return parseFloat(qty.toFixed(8));
  const decimals = (stepSize.toString().split(".")[1] || "").length;
  return parseFloat(qty.toFixed(decimals));
}

// ── Build exchange (with API keys) ──────────────────────────
function buildExchange(priceSource, apiKey, secretKey) {
  if (priceSource === "demo") return new DemoExchange({ symbol: "TSLA" });
  if (priceSource === "alpaca") {
    return new AlpacaAdapter({
      keyId : process.env.ALPACA_KEY_ID,
      secret: process.env.ALPACA_SECRET_KEY,
      paper : true,   // this desk never sends live orders. ALPACA_PAPER=false is ignored.
      feed  : process.env.ALPACA_FEED || "iex",
    });
  }
  const creds = {
    apiKey,
    secret                 : secretKey,
    adjustForTimeDifference: false,
    recvWindow             : 60000,
    options: {
      recvWindow           : 60000,
      // ── Disable ALL unnecessary API calls that cause 451 ────
      // CCXT by default calls sapi/v1/capital/config/getall (wallet info)
      // and fetchCurrencies on startup — Binance blocks these from non-UAE IPs
      fetchCurrencies      : false,   // skip currency/wallet info fetch
      defaultType          : "spot",  // will be overridden for futures below
    },
  };

  // Completely skip the capital/config endpoint
  // by overriding the CCXT method that calls it
  const buildBase = (exchange) => {
    exchange.fetchCurrencies = async () => ({});  // return empty, skip the call
    exchange.currencies      = {};
    exchange.currencies_by_id = {};
    return exchange;
  };

  if (priceSource === "binance_futures") {
    const ex = new ccxt.binanceusdm({ ...creds, options: { ...creds.options, defaultType: "future" } });
    return buildBase(ex);
  }
  if (priceSource === "binance_coinm") {
    const ex = new ccxt.binancecoinm({ ...creds, options: { ...creds.options, defaultType: "delivery" } });
    return buildBase(ex);
  }
  const ex = new ccxt.binance(creds);
  return buildBase(ex);
}

// ── Manual clock sync — overrides CCXT nonce() directly ────────────────
// CCXT calls exchange.nonce() to get the timestamp for every signed request.
// By replacing nonce() with our own function that adds the offset,
// we guarantee the correct time is used — nothing can override it.
async function syncExchangeTime(exchange) {
  try {
    // ── Fetch Binance server time via raw HTTPS (bypasses CCXT entirely) ──
    const serverTime = await new Promise((resolve, reject) => {
      // Pick the correct Binance endpoint based on exchange type
      const isUsdm   = exchange.id === "binanceusdm";
      const isCoinm  = exchange.id === "binancecoinm";
      const host     = "api.binance.com";
      const path     = isUsdm ? "/fapi/v1/time" : isCoinm ? "/dapi/v1/time" : "/api/v3/time";

      https.get({ host, path, headers: { "User-Agent": "node" } }, (res) => {
        let raw = "";
        res.on("data", c => raw += c);
        res.on("end", () => {
          try { resolve(JSON.parse(raw).serverTime); }
          catch(e) { reject(new Error("Bad response: " + raw)); }
        });
      }).on("error", reject);
    });

    const localTime = Date.now();
    const offset    = serverTime - localTime;  // negative means local is ahead

    console.log("==============================================");
    console.log(`[TIME SYNC] Binance server : ${serverTime}`);
    console.log(`[TIME SYNC] Your PC clock  : ${localTime}`);
    console.log(`[TIME SYNC] Offset needed  : ${offset}ms`);
    console.log(`[TIME SYNC] Meaning        : your PC is ${Math.abs(offset)}ms ${offset < 0 ? "AHEAD of" : "BEHIND"} Binance`);
    console.log("==============================================");

    // ── Apply fix via ALL four CCXT mechanisms — one will stick ──

    // 1. timeDifference — used by older CCXT versions
    exchange.timeDifference = offset;

    // 2. options.timeDifference — used by some CCXT builds
    exchange.options.timeDifference = offset;

    // 3. nonce() — some CCXT versions call this for the timestamp
    exchange.nonce = () => Date.now() + offset;

    // 4. milliseconds() — CCXT 4.x uses THIS internally when signing requests
    //    This is the one that actually works in ccxt v4
    exchange.milliseconds = () => Date.now() + offset;

    console.log(`[TIME SYNC] All 4 timestamp hooks patched with offset ${offset}ms`);

  } catch (err) {
    console.warn("[TIME SYNC] Failed:", err.message);
  }
}

// buildPublicExchange removed — symbols now fetched client-side from browser

async function getCurrentPrice(exchange, symbol) {
  const ticker = await exchange.fetchTicker(symbol);
  return ticker.last;
}

async function getMarketInfo(exchange, symbol) {
  await exchange.loadMarkets();
  const market   = exchange.market(symbol);
  const tickSize = market.precision?.price  || 0.01;
  const stepSize = market.precision?.amount || 0.001;
  return {
    tickSize, stepSize,
    minQty      : market.limits?.amount?.min || 0,
    minNotional : market.limits?.cost?.min   || 0,
    makerFee    : market.maker,
    takerFee    : market.taker,
    shortable   : market.shortable,
  };
}

// ============================================================
//  EMERGENCY STOP — cancel orders + send Telegram
// ============================================================
async function emergencyStop(reason) {
  clearResume("emergency stop");
  if (!botState.running) return;
  clearInterval(botState.loopTimer);
  botState.running = false;
  log(`EMERGENCY STOP: ${reason}`, "error");
  try { await cancelAllOrders(); } catch(e) {}

  const cfg = botState.config;
  if (cfg?.telegramToken && cfg?.telegramChatId) {
    const msg =
      `GRID BOT STOPPED\n\n` +
      `Symbol: ${cfg.symbol}\n` +
      `Reason: ${reason}\n` +
      `Last Price: $${botState.lastPrice}\n` +
      `Upper Limit: $${botState.upperLimit}\n` +
      `Lower Limit: $${botState.lowerLimit}\n` +
      `Time: ${new Date().toLocaleString()}`;
    await sendTelegram(cfg.telegramToken, cfg.telegramChatId, msg);
  }
  broadcast("state", buildStateSnapshot());
}

// ============================================================
//  GRID LOOP — runs every 5 seconds
// ============================================================
// ============================================================
//  SELF-TUNER — per-ticker walk-forward parameter selection
// ============================================================
const SELF_TUNE = { stocks: { lookback: 20, reoptSessions: 10 }, crypto: { lookback: 10, reoptMs: 2 * 86400e3 } };

async function fetchCcxtHistory(ex, symbol, sinceMs) {
  const out = []; let since = sinceMs;
  for (let i = 0; i < 60 && since < Date.now() - 60e3; i++) {
    const page = await ex.fetchOHLCV(symbol, "1m", since, 1000);
    if (!page.length) break;
    for (const b of page) if (!out.length || b[0] > out[out.length - 1][0]) out.push(b);
    since = page[page.length - 1][0] + 60e3;
  }
  return out;
}

async function runSelfTune(reason) {
  const eng = botState.engine, cfg = botState.config, ex = botState.exchange;
  if (!eng || botState.tuneBusy) return;
  botState.tuneBusy = true;
  const isStocks = cfg.priceSource === "alpaca" || cfg.priceSource === "demo";
  const P = isStocks ? SELF_TUNE.stocks : SELF_TUNE.crypto;
  const nowMs = ex.now ? ex.now() : Date.now();
  try {
    const t0 = Date.now();
    const since = nowMs - (isStocks ? P.lookback * 1.6 + 5 : P.lookback + 2) * 86400e3;
    const bars = isStocks ? await ex.fetchHistory(cfg.symbol, since) : await fetchCcxtHistory(ex, cfg.symbol, since);
    const market = { tickSize: eng.tickSize, stepSize: eng.stepSize, minQty: eng.minQty, minNotional: eng.minNotional };
    const r = tune(bars, eng.o, market, { session: isStocks, lookback: P.lookback });
    const top = (r.table || []).slice(0, 3).map((x) =>
      `k${x.params.kSpacing}/cap${x.params.capSteps}/skew${x.params.skew}: ${x.pnl >= 0 ? "+" : ""}${x.pnl.toFixed(0)} (t ${x.t.toFixed(1)})`).join(" | ");
    const meta = { reason, sessions: r.sessions, score: r.score, t: r.t, top, tookMs: Date.now() - t0, bars: bars.length };
    if (r.trade) { eng.applyTuning(r.best, meta); eng.setPaused(false); }
    else { eng.tuning = { ...meta, params: null, ts: new Date().toISOString() }; eng.setPaused(true, r.reason); }
    botState.selfTune = { lastTs: Date.now(), sessionsSince: 0 };
    log(`[TUNE] ${reason}: ${r.trade ? "TRADE with " + JSON.stringify(r.best) : "SIT OUT — " + r.reason} | top: ${top} | ${bars.length} bars, ${Date.now() - t0} ms`, r.trade ? "success" : "warn");
    await sendTelegram(cfg.telegramToken, cfg.telegramChatId,
      `🧪 Self-tune ${cfg.symbol} (${reason})\n${r.trade ? "TRADE: spacing×" + r.best.kSpacing + ", cap " + r.best.capSteps + ", skew " + r.best.skew : "SIT OUT: " + r.reason}\nTop: ${top}`);
  } catch (e) {
    log(`[TUNE] failed: ${e.message} — keeping current parameters`, "warn");
  } finally { botState.tuneBusy = false; }
}

async function maybeSelfTune() {
  const cfg = botState.config, eng = botState.engine;
  if (!cfg?.selfTune || !eng || botState.tuneBusy) return;
  const st = botState.selfTune || { lastTs: 0, sessionsSince: 0 };
  if (cfg.priceSource === "alpaca" || cfg.priceSource === "demo") {
    // count completed sessions; re-tune while the market is closed
    if (botState.prevPhase && botState.prevPhase !== "closed" && eng.phase === "closed") st.sessionsSince++;
    botState.prevPhase = eng.phase;
    botState.selfTune = st;
    if (eng.phase === "closed" && st.sessionsSince >= SELF_TUNE.stocks.reoptSessions) await runSelfTune(`every ${SELF_TUNE.stocks.reoptSessions} sessions`);
  } else if (Date.now() - st.lastTs > SELF_TUNE.crypto.reoptMs) {
    await runSelfTune("every 2 days");
  }
}

// ============================================================
//  AUTO MODE LOOP — InventoryEngine decides every parameter
// ============================================================
async function autoLoop() {
  if (!botState.running || !botState.engine) return;
  if (botState.loopBusy) return;            // never overlap two loops
  botState.loopBusy = true;
  try {
    if (botState.exchange.advance) botState.exchange.advance();          // demo replay: one market minute per tick
    const price = await getCurrentPrice(botState.exchange, botState.config.symbol);
    botState.lastPrice = price;
    if (price >= botState.upperLimit || price <= botState.lowerLimit) {
      await emergencyStop(`Price $${price} hit hard limit (${botState.lowerLimit} / ${botState.upperLimit})`);
      return;
    }
    const r = await botState.engine.step(price);
    const est = botState.engine.state();
    botState.openOrders = est.openOrders;
    const qs = est.openOrders;
    const bb = qs.filter((o) => o.side === "buy").map((o) => o.price), aa = qs.filter((o) => o.side === "sell").map((o) => o.price);
    botState.series.push({ t: botState.engine.now(), p: price, q: est.inventory, pnl: +est.equityPnl.toFixed(2),
      bid: bb.length ? Math.max(...bb) : null, ask: aa.length ? Math.min(...aa) : null,
      act: est.decision?.action, s: est.decision?.signal });
    if (botState.series.length > 3000) botState.series.splice(0, botState.series.length - 3000);
    await maybeSelfTune();
    botState.loopCount = (botState.loopCount || 0) + 1;
    if (botState.loopCount % 12 === 0) await checkAndRebalanceHedge();
    if (botState.loopCount % 720 === 0) {   // ~hourly heartbeat
      const st = botState.engine.state(), cfg = botState.config;
      await sendTelegram(cfg.telegramToken, cfg.telegramChatId,
        `🤖 AUTO ${cfg.symbol} | ${st.params?.regime}\nPrice ${price}\nInventory ${st.inventory.toFixed(4)} @ ${st.avgCost.toFixed(4)}\nPnL (MTM) ${st.equityPnl.toFixed(2)}  fees ${st.fees.toFixed(2)}\nSpacing ${st.params?.spacing}  qty ${st.params?.qty}  cap ${st.params?.capSteps} steps`);
    }
    if (r.killed) {
      clearResume("kill switch");
      clearInterval(botState.loopTimer);
      botState.running = false;
    }
    broadcast("state", buildStateSnapshot());
  } catch (err) {
    log(`Auto loop error: ${err.message}`, "error");
  } finally {
    botState.loopBusy = false;
  }
}

async function gridLoop() {
  if (!botState.running) return;
  try {
    const currentPrice = await getCurrentPrice(botState.exchange, botState.config.symbol);
    botState.lastPrice = currentPrice;

    if (currentPrice >= botState.upperLimit) {
      await emergencyStop(`Price $${currentPrice} reached UPPER LIMIT $${botState.upperLimit}`);
      return;
    }
    if (currentPrice <= botState.lowerLimit) {
      await emergencyStop(`Price $${currentPrice} reached LOWER LIMIT $${botState.lowerLimit}`);
      return;
    }

    // 1. Check fills FIRST — must happen before sync removes filled orders from state
    await checkAndHandleFills(currentPrice);

    // 2. Sync every 5 loops (~25 seconds) to remove orphans — runs AFTER fills are processed
    botState.loopCount = (botState.loopCount || 0) + 1;
    if (botState.loopCount % 5 === 0) {
      await syncOrdersFromExchange();
    }

    // 3. Maintain grid last
    await maintainGrid(currentPrice);

    // 4. Hedge check every 12 loops (~60 seconds) — fee-safe frequency
    if (botState.loopCount % 12 === 0) {
      await checkAndRebalanceHedge();
    }

    // 5. Send Telegram when a new RT is completed (based on min buys/sells)
    const cfg2   = botState.config;
    const fills  = botState.fillHistory;
    const buys   = fills.filter(f => f.side === "buy").length;
    const sells  = fills.filter(f => f.side === "sell").length;
    const currRt = Math.min(buys, sells);
    if (currRt > (botState.lastNotifiedRt || 0) && cfg2?.telegramToken && cfg2?.telegramChatId) {
      const tsp      = cfg2.targetSpread || 0;
      const qty      = cfg2.qtyPerStep   || 0;
      const totalPnl = parseFloat((currRt * tsp * qty).toFixed(4));
      const perRtPnl = parseFloat((tsp * qty).toFixed(4));
      await sendTelegram(cfg2.telegramToken, cfg2.telegramChatId,
        `✅ Round Trip #${currRt} Complete!
Symbol: ${cfg2.symbol}
Price: $${currentPrice.toFixed(4)}
PnL this RT: +$${perRtPnl}
Total PnL: +$${totalPnl}
Total Buys: ${buys}  Sells: ${sells}`
      );
      botState.lastNotifiedRt = currRt;
      log(`📲 Telegram sent — RT #${currRt}  PnL: +$${totalPnl}`, "info");
    }

    broadcast("state", buildStateSnapshot());
  } catch (err) {
    log(`Loop error: ${err.message}`, "error");
  }
}

// ============================================================
//  CHECK FILLS
//  ┌─────────────────────────────────────────────────────┐
//  │  ENTRY fill  → place TARGET opposite side            │
//  │               open pendingRoundTrip                  │
//  │               maintainGrid re-fills the gap         │
//  │                                                      │
//  │  TARGET fill → complete roundTrip + PnL             │
//  │               maintainGrid auto places re-entry     │
//  └─────────────────────────────────────────────────────┘
// ============================================================
async function checkAndHandleFills(currentPrice) {
  const cfg = botState.config;
  if (botState.openOrders.length === 0) return;

  const stillOpen = [];

  for (const tracked of botState.openOrders) {
    try {
      const order = await botState.exchange.fetchOrder(tracked.id, cfg.symbol);

      if (order.status === "closed" || order.status === "filled") {
        const fillTs    = new Date().toISOString();
        const fillPrice = parseFloat(order.average || order.price || tracked.price);
        const fillQty   = parseFloat(order.filled  || order.amount || tracked.qty);

        log(`FILLED [${tracked.type.toUpperCase()}] ${tracked.side.toUpperCase()} @ $${fillPrice}  qty:${fillQty}`, "success");
        botState.fillHistory.unshift({ side: tracked.side, price: fillPrice, qty: fillQty, type: tracked.type, ts: fillTs });

        if (tracked.type === "entry") {
          // ── Compute target price purely from fill math ──────────────────────
          // entry SELL @ P → target BUY  @ P - targetSpread
          // entry BUY  @ P → target SELL @ P + targetSpread
          const { tickSize } = await getMarketInfo(botState.exchange, cfg.symbol);
          const targetSide  = tracked.side === "sell" ? "buy" : "sell";
          const targetPrice = tracked.side === "sell"
            ? roundPrice(fillPrice - cfg.targetSpread, tickSize)
            : roundPrice(fillPrice + cfg.targetSpread, tickSize);

          // ── Register pending RT keyed by entryPrice + entrySide ────────────
          // This is the ONLY key we need — deterministic, no ID needed
          const rtKey = `${tracked.side}_${fillPrice.toFixed(6)}`;
          // Avoid duplicate RTs for same entry price
          const alreadyPending = botState.pendingRoundTrips.some(rt => rt.rtKey === rtKey);
          if (!alreadyPending) {
            botState.pendingRoundTrips.push({
              rtKey,
              id         : `rt_${Date.now()}`,
              openSide   : tracked.side,
              openPrice  : fillPrice,
              targetSide,
              targetPrice,
              qty        : fillQty,
              openTs     : fillTs,
            });
            log(`Pending RT [${rtKey}]: target ${targetSide.toUpperCase()} @ $${targetPrice}`, "info");
          }

          // ── Place the actual target order on exchange ───────────────────────
          await placeTargetOrder(tracked.side, fillPrice, fillQty);

        } else if (tracked.type === "target") {
          // ── Target filled: find its pending RT by reverse math ──────────────
          // target BUY  @ P → came from entry SELL @ P + targetSpread
          // target SELL @ P → came from entry BUY  @ P - targetSpread
          const { tickSize } = await getMarketInfo(botState.exchange, cfg.symbol);
          const entrySide  = tracked.side === "buy" ? "sell" : "buy";
          const entryPrice = tracked.side === "buy"
            ? roundPrice(fillPrice + cfg.targetSpread, tickSize)
            : roundPrice(fillPrice - cfg.targetSpread, tickSize);
          const rtKey = `${entrySide}_${entryPrice.toFixed(6)}`;

          const idx = botState.pendingRoundTrips.findIndex(rt => rt.rtKey === rtKey);
          if (idx !== -1) {
            const rt        = botState.pendingRoundTrips.splice(idx, 1)[0];
            const buyPrice  = rt.openSide === "buy"  ? rt.openPrice : fillPrice;
            const sellPrice = rt.openSide === "sell" ? rt.openPrice : fillPrice;
            const pnl       = parseFloat(((sellPrice - buyPrice) * rt.qty).toFixed(8));

            botState.completedRoundTrips.unshift({
              id: rt.id, openSide: rt.openSide,
              openPrice: rt.openPrice, closePrice: fillPrice,
              qty: rt.qty, pnl,
              openTs: rt.openTs, closeTs: fillTs,
              durationMs: Date.now() - new Date(rt.openTs).getTime(),
            });
            log(`✅ ROUND TRIP  Buy@$${buyPrice.toFixed(4)} Sell@$${sellPrice.toFixed(4)}  PnL:$${pnl.toFixed(4)}`, "success");

            if (cfg?.telegramToken && cfg?.telegramChatId) {
              sendTelegram(cfg.telegramToken, cfg.telegramChatId,
                `✅ Round Trip
Symbol: ${cfg.symbol}
Buy: $${buyPrice.toFixed(4)}
Sell: $${sellPrice.toFixed(4)}
PnL: $${pnl.toFixed(4)}`
              );
            }
          } else {
            log(`Target ${tracked.side.toUpperCase()} @ $${fillPrice} filled — RT key [${rtKey}] not found in ${botState.pendingRoundTrips.length} pending`, "warn");
          }
        }

      } else if (order.status === "open" || order.status === "partially_filled") {
        stillOpen.push(tracked);
      }
      // canceled/expired orders are dropped silently

    } catch (err) {
      // If fetch fails, keep the order — don't lose it
      log(`fetchOrder error (${tracked.id}): ${err.message}`, "warn");
      stillOpen.push(tracked);
    }
  }

  botState.openOrders = stillOpen;
}

// ============================================================
//  PLACE TARGET ORDER
//
//  Rule: always 3 per side.
//  entry BUY  fills → target SELL placed on SELL side
//                   → cancel furthest entry SELL to keep sell side = 3
//  entry SELL fills → target BUY  placed on BUY  side
//                   → cancel furthest entry BUY  to keep buy  side = 3
//  maintainGrid then refills the emptied entry slot automatically
// ============================================================
// ============================================================
//  PLACE TARGET ORDER
//
//  entry SELL fills @ P → target BUY  @ P - targetSpread  (goes on BUY side)
//  entry BUY  fills @ P → target SELL @ P + targetSpread  (goes on SELL side)
//
//  Side rule: target side must stay at max 3 total orders
//  If full → cancel furthest ENTRY on that side to make room
//
//  Example (spacing=0.1, targetSpread=0.1):
//    Entry SELL @ 84.1 fills → Target BUY  @ 84.0  placed on BUY side
//    Entry SELL @ 84.2 fills → Target BUY  @ 84.1  placed on BUY side
//    Entry BUY  @ 83.9 fills → Target SELL @ 84.0  placed on SELL side
//    Entry BUY  @ 83.8 fills → Target SELL @ 83.9  placed on SELL side
// ============================================================
async function placeTargetOrder(filledSide, fillPrice, fillQty) {
  const cfg = botState.config;
  const { tickSize, stepSize } = await getMarketInfo(botState.exchange, cfg.symbol);

  // entry SELL @ P → target BUY  @ P - targetSpread
  // entry BUY  @ P → target SELL @ P + targetSpread
  const targetSide  = filledSide === "sell" ? "buy" : "sell";
  const targetPrice = filledSide === "sell"
    ? roundPrice(fillPrice - cfg.targetSpread, tickSize)
    : roundPrice(fillPrice + cfg.targetSpread, tickSize);
  const qty = roundQty(fillQty, stepSize);

  // Skip if already exists on exchange (tracked)
  const existing = botState.openOrders.find(
    o => o.side === targetSide && Math.abs(o.price - targetPrice) < 0.000001
  );
  if (existing) {
    log(`Target ${targetSide.toUpperCase()} @ $${targetPrice} already on exchange`, "info");
    return;
  }

  // Make room: if target side already has 3 orders, cancel furthest entry
  const sideOrders = botState.openOrders.filter(o => o.side === targetSide);
  if (sideOrders.length >= 3) {
    const victim = sideOrders
      .filter(o => o.type === "entry")
      .sort((a, b) => Math.abs(b.price - fillPrice) - Math.abs(a.price - fillPrice))[0];
    if (victim) {
      try {
        await botState.exchange.cancelOrder(victim.id, cfg.symbol);
        botState.openOrders = botState.openOrders.filter(o => o.id !== victim.id);
        log(`Removed ENTRY ${victim.side.toUpperCase()} @ $${victim.price} — making room for target`, "info");
      } catch (err) {
        log(`Could not remove entry: ${err.message}`, "warn");
      }
    }
  }

  try {
    const order = await botState.exchange.createLimitOrder(cfg.symbol, targetSide, qty, targetPrice);
    botState.openOrders.push({ id: order.id, side: targetSide, price: targetPrice, qty, type: "target" });
    log(`Target ${targetSide.toUpperCase()} placed @ $${targetPrice}`, "info");
  } catch (err) {
    log(`Target placement failed @ $${targetPrice}: ${err.message}`, "error");
  }
}



// ============================================================
//  MAINTAIN GRID
//
//  RULE: Exactly 3 orders on SELL side + 3 on BUY side = 6 total
//  Cancels:
//    - ENTRY on wrong side of price (price crossed it without fill)
//    - TARGET more than (spacing × 5) away from current price (stuck)
//  Places:
//    - Missing ENTRY orders at correct slots from snapped price
// ============================================================
async function maintainGrid(currentPrice) {
  const cfg = botState.config;
  const { tickSize, stepSize } = await getMarketInfo(botState.exchange, cfg.symbol);
  const qty = roundQty(cfg.qtyPerStep, stepSize);

  // ── Step 1: Cancel stale orders ─────────────────────────────────────────────
  // • ENTRY on wrong side of price → price moved past it without filling
  // • TARGET stuck too far from price → spacing × 5 threshold
  //   e.g. spacing=0.1 → cancel target if more than $0.50 from price
  // spacing×3 = if price moves 3 steps away, target is stale and blocks the grid
  // e.g. spacing=0.1 → cancel target if >$0.30 from price
  // Tight enough to catch volatile moves quickly (every 5 sec loop)
  const staleTargetDist = cfg.avgSellSpacing * 3;
  const keepOrders = [];
  for (const o of botState.openOrders) {
    let shouldCancel = false;
    let reason = "";

    if (o.type === "entry") {
      if (o.side === "sell" && o.price <= currentPrice) { shouldCancel = true; reason = "wrong-side (sell below price)"; }
      if (o.side === "buy"  && o.price >= currentPrice) { shouldCancel = true; reason = "wrong-side (buy above price)"; }
    } else {
      // TARGET: cancel if stuck more than 5×spacing away from current price
      const dist = Math.abs(o.price - currentPrice);
      if (dist > staleTargetDist) { shouldCancel = true; reason = `stuck $${dist.toFixed(4)} from price (limit $${staleTargetDist})`; }
    }

    if (shouldCancel) {
      try {
        await botState.exchange.cancelOrder(o.id, cfg.symbol);
        log(`Cancelled ${o.type.toUpperCase()} ${o.side.toUpperCase()} @ $${o.price} — ${reason}`, "info");
      } catch (err) {
        log(`Cancel failed (${o.id}): ${err.message}`, "warn");
        keepOrders.push(o);
      }
    } else {
      keepOrders.push(o);
    }
  }
  botState.openOrders = keepOrders;

  // ── Step 2: Count orders per side (ALL types count toward the 3 limit) ──────
  const sellSideCount = botState.openOrders.filter(o => o.price > currentPrice).length;
  const buySideCount  = botState.openOrders.filter(o => o.price < currentPrice).length;

  const sellNeeded = Math.max(0, 3 - sellSideCount);
  const buyNeeded  = Math.max(0, 3 - buySideCount);

  if (sellNeeded === 0 && buyNeeded === 0) {
    const eS = botState.openOrders.filter(o=>o.side==="sell").length;
    const eB = botState.openOrders.filter(o=>o.side==="buy").length;
    log(`Grid full: ${eS} sell-side + ${eB} buy-side = ${botState.openOrders.length} total`, "info");
    return;
  }

  // ── Step 3: Compute entry slots from snapped price ──────────────────────────
  // Snap to nearest spacing boundary so slots don't shift on every tick
  const spacing      = cfg.avgSellSpacing;
  const snappedPrice = roundPrice(Math.round(currentPrice / spacing) * spacing, tickSize);

  // All occupied prices (entries only — targets don't block entry slots)
  const occupiedEntryPrices = new Set(
    botState.openOrders.filter(o => o.type === "entry").map(o => o.price)
  );

  // ── Step 4: Place missing SELL entries (step×spacing above snapped price) ───
  if (sellNeeded > 0) {
    let placed = 0, step = 1;
    while (placed < sellNeeded && step <= 20) {
      const price = roundPrice(snappedPrice + step * cfg.avgSellSpacing, tickSize);
      step++;
      if (price <= currentPrice)        continue;
      if (price > botState.upperLimit)  continue;
      if (occupiedEntryPrices.has(price)) continue;
      try {
        const order = await botState.exchange.createLimitOrder(cfg.symbol, "sell", qty, price);
        log(`Entry SELL @ $${price}  [sell-side ${sellSideCount + placed + 1}/3]`, "info");
        botState.openOrders.push({ id: order.id, side: "sell", price, qty, type: "entry" });
        occupiedEntryPrices.add(price);
        placed++;
      } catch (err) {
        log(`Entry SELL failed @ $${price}: ${err.message}`, "error");
      }
    }
  }

  // ── Step 5: Place missing BUY entries (step×spacing below snapped price) ────
  if (buyNeeded > 0) {
    let placed = 0, step = 1;
    while (placed < buyNeeded && step <= 20) {
      const price = roundPrice(snappedPrice - step * cfg.avgBuySpacing, tickSize);
      step++;
      if (price >= currentPrice)        continue;
      if (price < botState.lowerLimit)  continue;
      if (occupiedEntryPrices.has(price)) continue;
      try {
        const order = await botState.exchange.createLimitOrder(cfg.symbol, "buy", qty, price);
        log(`Entry BUY  @ $${price}  [buy-side  ${buySideCount + placed + 1}/3]`, "info");
        botState.openOrders.push({ id: order.id, side: "buy", price, qty, type: "entry" });
        occupiedEntryPrices.add(price);
        placed++;
      } catch (err) {
        log(`Entry BUY  failed @ $${price}: ${err.message}`, "error");
      }
    }
  }

  const eS = botState.openOrders.filter(o=>o.price>currentPrice).length;
  const eB = botState.openOrders.filter(o=>o.price<currentPrice).length;
  log(`Grid[snap=$${snappedPrice}]: ${eS} sell-side + ${eB} buy-side = ${botState.openOrders.length} total`, "info");
}

// ============================================================
//  CANCEL ALL ORDERS
//  Step 1: Try Binance bulk cancel API (fastest)
//  Step 2: Fetch ALL open orders from exchange + cancel each
//  This ensures orphan orders are also cancelled on stop
// ============================================================
async function cancelAllOrders() {
  const cfg = botState.config;

  // Try bulk cancel first
  try {
    await botState.exchange.cancelAllOrders(cfg.symbol);
    log(`All orders cancelled via bulk API`, "success");
    botState.openOrders = [];
    return;
  } catch (err) {
    log(`Bulk cancel failed: ${err.message} — fetching all open orders...`, "warn");
  }

  // Fetch every open order directly from exchange (catches orphans too)
  try {
    const allOrders = await botState.exchange.fetchOpenOrders(cfg.symbol);
    log(`Found ${allOrders.length} open orders on exchange to cancel`, "info");
    for (const o of allOrders) {
      try {
        await botState.exchange.cancelOrder(o.id, cfg.symbol);
        log(`Cancelled order ${o.id} @ $${o.price}`, "info");
      } catch (e) {
        log(`Cancel error (${o.id}): ${e.message}`, "warn");
      }
    }
  } catch (err) {
    log(`fetchOpenOrders failed: ${err.message}`, "warn");
    // Last resort: cancel only tracked orders
    for (const o of botState.openOrders) {
      try {
        await botState.exchange.cancelOrder(o.id, cfg.symbol);
        log(`Cancelled tracked order ${o.id}`, "info");
      } catch (e) {
        log(`Cancel error (${o.id}): ${e.message}`, "warn");
      }
    }
  }
  botState.openOrders = [];
}

// ============================================================
//  SYNC OPEN ORDERS FROM EXCHANGE
//  - Orphan orders (on exchange but not in state) → CANCEL them
//  - Stale tracked orders (in state but not on exchange) → remove
// ============================================================
async function syncOrdersFromExchange() {
  const cfg = botState.config;
  try {
    const exchangeOrders = await botState.exchange.fetchOpenOrders(cfg.symbol);
    const exchangeIds    = new Set(exchangeOrders.map(o => o.id));
    const trackedIds     = new Set(botState.openOrders.map(o => o.id));

    // Cancel orphan orders — they are from previous sessions or network duplicates
    const orphans = exchangeOrders.filter(o => !trackedIds.has(o.id));
    if (orphans.length > 0) {
      log(`Found ${orphans.length} orphan orders — cancelling them`, "warn");
      for (const o of orphans) {
        try {
          await botState.exchange.cancelOrder(o.id, cfg.symbol);
          log(`Cancelled orphan ${o.side.toUpperCase()} @ $${o.price}`, "info");
        } catch (e) {
          log(`Orphan cancel failed (${o.id}): ${e.message}`, "warn");
        }
      }
    }

    // Remove stale tracked orders (filled or cancelled externally)
    const stale = botState.openOrders.filter(o => !exchangeIds.has(o.id));
    if (stale.length > 0) {
      log(`Removing ${stale.length} stale tracked orders`, "info");
      botState.openOrders = botState.openOrders.filter(o => exchangeIds.has(o.id));
    }

  } catch (err) {
    log(`syncOrdersFromExchange failed: ${err.message}`, "warn");
  }
}

// ── Calculate live stats from fill history ──────────────────
function calcLiveStats() {
  const fills = botState.fillHistory;

  // Buy average — average price of all buy fills
  const buys  = fills.filter(f => f.side === "buy");
  const sells = fills.filter(f => f.side === "sell");
  const buyAvg  = buys.length  ? buys.reduce((s,f)  => s + f.price, 0) / buys.length  : null;
  const sellAvg = sells.length ? sells.reduce((s,f) => s + f.price, 0) / sells.length : null;

  // Live PnL — sum of all completed round trip PnLs
  const totalPnl = botState.completedRoundTrips.reduce((s, rt) => s + rt.pnl, 0);

  const rt  = Math.min(buys.length, sells.length);
  const qty = botState.config?.qtyPerStep    || 0;
  const tsp = botState.config?.targetSpread  || 0;
  const simplePnl = parseFloat((rt * tsp * qty).toFixed(4));

  const eng = botState.engine && botState.config?.strategyMode === "auto" ? botState.engine.state() : null;
  return {
    totalPnl       : eng ? parseFloat(eng.equityPnl.toFixed(4)) : simplePnl,
    buyAvg         : buyAvg  ? parseFloat(buyAvg.toFixed(4))  : null,
    sellAvg        : sellAvg ? parseFloat(sellAvg.toFixed(4)) : null,
    totalRoundTrips: rt,
    pendingLegs    : botState.pendingRoundTrips.length,
    totalBuys      : buys.length,
    totalSells     : sells.length,
    totalFills     : fills.length,
    targetSpread   : tsp,
    qtyPerStep     : qty,
    perRtPnl       : parseFloat((tsp * qty).toFixed(4)),
  };
}

// ── Filter round trips by period using fillHistory ───────────
// RT = min(buys, sells) in the period
// PnL = RT × targetSpread × qtyPerStep
function getRoundTripReport(fromTs, toTs) {
  const tsp      = botState.config?.targetSpread || 0;
  const qty      = botState.config?.qtyPerStep   || 0;
  const perRtPnl = parseFloat((tsp * qty).toFixed(6));
  // Allow ±10% tolerance around targetSpread for floating point & price rounding
  const tolerance = tsp * 0.10;

  // Filter fills in the period
  const periodFills = botState.fillHistory.filter(f => {
    const t = new Date(f.ts).getTime();
    return t >= fromTs && t <= toTs;
  });

  const periodBuys  = periodFills.filter(f => f.side === "buy").length;
  const periodSells = periodFills.filter(f => f.side === "sell").length;

  // ── Match valid round trips by price difference = targetSpread ─────────────
  // Rule: a buy at price B pairs with a sell at price B + targetSpread (±tolerance)
  //       a sell at price S pairs with a buy at price S - targetSpread (±tolerance)
  // Strategy: for each entry fill, find its matching target fill by price
  const usedBuyIdx  = new Set();
  const usedSellIdx = new Set();
  const rows        = [];

  const buyFills  = periodFills.filter(f => f.side === "buy") .sort((a,b) => new Date(a.ts)-new Date(b.ts));
  const sellFills = periodFills.filter(f => f.side === "sell").sort((a,b) => new Date(a.ts)-new Date(b.ts));

  // Pass 1: match entry BUYs with their target SELL (sellPrice - buyPrice ≈ targetSpread)
  for (let bi = 0; bi < buyFills.length; bi++) {
    if (usedBuyIdx.has(bi)) continue;
    const b = buyFills[bi];
    const expectedSell = b.price + tsp;

    for (let si = 0; si < sellFills.length; si++) {
      if (usedSellIdx.has(si)) continue;
      const s = sellFills[si];
      const diff = s.price - b.price;

      if (Math.abs(diff - tsp) <= tolerance && new Date(s.ts) >= new Date(b.ts)) {
        usedBuyIdx.add(bi);
        usedSellIdx.add(si);
        rows.push({
          openSide  : "BUY",
          buyPrice  : b.price,
          sellPrice : s.price,
          qty,
          pnl       : perRtPnl,
          openTs    : b.ts,
          closeTs   : s.ts,
          durationMs: new Date(s.ts) - new Date(b.ts),
        });
        break;
      }
    }
  }

  // Pass 2: match entry SELLs with their target BUY (sellPrice - buyPrice ≈ targetSpread)
  for (let si = 0; si < sellFills.length; si++) {
    if (usedSellIdx.has(si)) continue;
    const s = sellFills[si];

    for (let bi = 0; bi < buyFills.length; bi++) {
      if (usedBuyIdx.has(bi)) continue;
      const b = buyFills[bi];
      const diff = s.price - b.price;

      if (Math.abs(diff - tsp) <= tolerance && new Date(b.ts) >= new Date(s.ts)) {
        usedSellIdx.add(si);
        usedBuyIdx.add(bi);
        rows.push({
          openSide  : "SELL",
          buyPrice  : b.price,
          sellPrice : s.price,
          qty,
          pnl       : perRtPnl,
          openTs    : s.ts,
          closeTs   : b.ts,
          durationMs: new Date(b.ts) - new Date(s.ts),
        });
        break;
      }
    }
  }

  // Sort newest first
  rows.sort((a, b) => new Date(b.closeTs) - new Date(a.closeTs));

  const rt  = rows.length;
  const pnl = parseFloat((rt * perRtPnl).toFixed(4));

  return {
    count      : rt,
    pnl,
    wins       : rt,
    losses     : 0,
    winRate    : rt > 0 ? 100 : 0,
    roundTrips : rows,
    periodBuys,
    periodSells,
    perRtPnl,
  };
}

function buildStateSnapshot() {
  const h = botState.hedge;
  return {
    running             : botState.running,
    lastPrice           : botState.lastPrice,
    entryPrice          : botState.entryPrice,
    upperLimit          : botState.upperLimit,
    lowerLimit          : botState.lowerLimit,
    openOrders          : botState.openOrders,
    fillHistory         : botState.fillHistory.slice(0, 50),
    completedRoundTrips : botState.completedRoundTrips.slice(0, 50),
    pendingRoundTrips   : botState.pendingRoundTrips,
    stats               : calcLiveStats(),
    logsRecent          : botState.logs.slice(0, 50),
    mode                : botState.config?.strategyMode || "manual",
    symbol              : botState.config?.symbol || null,
    source              : botState.config?.priceSource || null,
    paper               : botState.exchange ? !!botState.exchange.paper || botState.config?.priceSource === "demo" : null,
    series              : (botState.series || []).slice(-900),
    auto                : botState.engine ? { ...(({ options, ...rest }) => rest)(botState.engine.state()), clockNow: botState.engine.now() } : null,
    killLimit           : botState.engine?.o?.maxLossUsd || 0,
    keepAwake           : botState.keepAwake,
    resume              : { ...botState.resume, autostartJson: botState.resume?.current ? JSON.stringify(botState.resume.current) : null,
                            envSet: !!process.env.AUTOSTART_CONFIG },
    hedge : {
      enabled         : h.enabled,
      spotInventory   : h.spotInventory,
      currentShortQty : h.currentShortQty,
      targetShortQty  : h.targetShortQty,
      lastCheckTs     : h.lastCheckTs,
      lastRebalanceTs : h.lastRebalanceTs,
      symbol          : h.symbol,
      log             : h.log.slice(0, 20),
    },
  };
}

// ============================================================
//  API ROUTES
// ============================================================

// ── GET /api/symbols REMOVED ────────────────────────────────
// Binance blocks requests from Railway's US servers (error 451).
// Symbols are now fetched directly from the browser (client-side)
// so the request comes from the user's UAE IP — Binance allows it.

// ── GET /api/status ─────────────────────────────────────────
app.get("/api/status", (req, res) => res.json(buildStateSnapshot()));

// ── GET /api/account — live portfolio overview ───────────────
app.get("/api/account", async (req, res) => {
  try {
    const apiKey    = process.env.BINANCE_API_KEY;
    const secretKey = process.env.BINANCE_SECRET_KEY;
    const futKey    = process.env.FUTURES_API_KEY    || apiKey;
    const futSecret = process.env.FUTURES_SECRET_KEY || secretKey;
    const livePrice = botState.lastPrice || 0;

    if (!apiKey || !secretKey) return res.status(400).json({ error: "API keys not configured" });

    // ── Spot balance via raw HTTPS ────────────────────────────────────────────
    function spotRequest(path) {
      return new Promise((resolve, reject) => {
        const ts  = Date.now();
        const q   = `timestamp=${ts}&recvWindow=60000`;
        const sig = crypto.createHmac("sha256", secretKey).update(q).digest("hex");
        https.get({ host:"api.binance.com", path:`${path}?${q}&signature=${sig}`,
          headers:{"X-MBX-APIKEY":apiKey,"User-Agent":"node"} }, (r) => {
          let d=""; r.on("data",c=>d+=c); r.on("end",()=>{ try{resolve(JSON.parse(d))}catch(e){reject(e)} });
        }).on("error", reject);
      });
    }

    // ── COIN-M balance via raw HTTPS ──────────────────────────────────────────
    const spotBal = await spotRequest("/api/v3/account");
    const balances = spotBal.balances || [];

    const symbol = botState.config?.symbol || "SOL/FDUSD";
    const base   = symbol.split("/")[0];   // "SOL"
    const quote  = symbol.split("/")[1];   // "FDUSD"

    const quoteBal = balances.find(b => b.asset === quote);
    const solBal   = balances.find(b => b.asset === base);

    const spotFdusd    = quoteBal ? parseFloat(quoteBal.free) + parseFloat(quoteBal.locked) : 0;
    const spotSolQty   = solBal   ? parseFloat(solBal.free)   + parseFloat(solBal.locked)   : 0;
    const spotSolValue = parseFloat((spotSolQty * livePrice).toFixed(2));

    // ── Futures COIN-M balance ────────────────────────────────────────────────
    let futuresBalance = null, futuresUnrealizedPnl = null;
    try {
      const futData = await dapiSignedRequest("/dapi/v1/account", futKey, futSecret);
      // COIN-M: balance in SOL (the collateral)
      if (Array.isArray(futData.assets)) {
        const solAsset = futData.assets.find(a => a.asset === base);
        if (solAsset) {
          const walletBal  = parseFloat(solAsset.walletBalance  || 0);
          const unrealPnl  = parseFloat(solAsset.unrealizedProfit || 0);
          futuresBalance       = parseFloat((walletBal  * livePrice).toFixed(2));
          futuresUnrealizedPnl = parseFloat((unrealPnl  * livePrice).toFixed(2));
        }
      }
    } catch(e) {
      console.log("[ACCT] Futures fetch failed:", e.message);
    }

    const totalUsd = parseFloat((
      spotFdusd + spotSolValue +
      (futuresBalance || 0)
    ).toFixed(2));

    res.json({ spotFdusd, spotSolQty, spotSolValue, futuresBalance, futuresUnrealizedPnl, totalUsd, livePrice });

  } catch(err) {
    res.status(500).json({ error: err.message });
  }
});

// ── GET /api/timecheck — diagnostic: shows your PC time vs Binance time ──
// Open http://localhost:3000/api/timecheck in browser to debug timestamp issues
app.get("/api/timecheck", async (req, res) => {
  const localTime = Date.now();
  try {
    const serverTime = await new Promise((resolve, reject) => {
      https.get({ host: "api.binance.com", path: "/api/v3/time", headers: { "User-Agent": "node" } }, (r) => {
        let raw = "";
        r.on("data", c => raw += c);
        r.on("end", () => { try { resolve(JSON.parse(raw).serverTime); } catch(e) { reject(e); }});
      }).on("error", reject);
    });
    const offset = serverTime - localTime;
    res.json({
      binanceServerTime : serverTime,
      yourPCTime        : localTime,
      offsetMs          : offset,
      yourPCIs          : offset < 0 ? `${Math.abs(offset)}ms AHEAD of Binance` : `${offset}ms BEHIND Binance`,
      withinAllowedRange: Math.abs(offset) < 1000 ? "YES — should work fine" : "NO — this causes -1021 error",
    });
  } catch(err) {
    res.status(500).json({ error: err.message });
  }
});

// ── POST /api/start ─────────────────────────────────────────
app.post("/api/start", async (req, res) => {
  if (botState.running) return res.status(400).json({ error: "Bot is already running" });
  if (botState.book?.running) return res.status(400).json({ error: "The book is running. Stop it before starting a single grid." });

  const startBody = JSON.parse(JSON.stringify(req.body || {}));   // what the dashboard sent (no secrets)
  const cfg = req.body;

  // ── API keys come from .env — NOT from the frontend ─────
  cfg.apiKey    = process.env.BINANCE_API_KEY;
  cfg.secretKey = process.env.BINANCE_SECRET_KEY;

  // ── Telegram comes from .env — NOT from the frontend ────
  cfg.telegramToken  = process.env.TELEGRAM_BOT_TOKEN;
  cfg.telegramChatId = process.env.TELEGRAM_CHAT_ID;

  const isDemo   = cfg.priceSource === "demo";
  const isStocks = cfg.priceSource === "alpaca" || isDemo;     // session markets: hours, whole shares, flat by close
  if (isDemo) {
    cfg.strategyMode = "auto"; cfg.hedgeEnabled = false;
    cfg.symbol = String(cfg.symbol || "TSLA").toUpperCase().trim();
    if (!DEMO_SYMBOLS.includes(cfg.symbol)) return res.status(400).json({ error: `Demo has ${DEMO_SYMBOLS.join(", ")}.` });
  } else if (isStocks) {
    if (!process.env.ALPACA_KEY_ID || !process.env.ALPACA_SECRET_KEY)
      return res.status(400).json({ error: "ALPACA_KEY_ID or ALPACA_SECRET_KEY missing in .env file" });
    cfg.strategyMode = "auto";            // stocks run only in AUTO mode (needs market-hours + EOD flatten)
    cfg.hedgeEnabled = false;             // Binance COIN-M hedge does not apply to stocks
    cfg.symbol = String(cfg.symbol || "").toUpperCase().split("/")[0].trim();
  }
  // Validate .env keys are present
  else if (!cfg.apiKey || !cfg.secretKey) {
    return res.status(400).json({ error: "BINANCE_API_KEY or BINANCE_SECRET_KEY missing in .env file" });
  }

  // Validate form fields sent from frontend
  const isAuto   = cfg.strategyMode === "auto";
  const required = isAuto
    ? ["priceSource","symbol"]
    : ["priceSource","symbol","distance","avgSellSpacing","avgBuySpacing","targetSpread","qtyPerStep"];
  for (const field of required) {
    if (!cfg[field] && cfg[field] !== 0)
      return res.status(400).json({ error: `Missing field: ${field}` });
  }
  if (isAuto && !(parseFloat(cfg.notionalPerStep) > 0) && !(parseFloat(cfg.sharesPerOrder) > 0))
    return res.status(400).json({ error: "Enter $ per order or quantity per order." });

  cfg.distance       = parseFloat(cfg.distance);
  cfg.avgSellSpacing = parseFloat(cfg.avgSellSpacing);
  cfg.avgBuySpacing  = parseFloat(cfg.avgBuySpacing);
  cfg.targetSpread   = parseFloat(cfg.targetSpread);
  cfg.qtyPerStep     = parseFloat(cfg.qtyPerStep);

  try {
    const exchange   = buildExchange(cfg.priceSource, cfg.apiKey, cfg.secretKey);

    // ── Step 1: loadMarkets is PUBLIC — no auth needed, safe to call first ──
    if (isStocks) await exchange.loadSymbol(cfg.symbol);
    else          await exchange.loadMarkets();

    // ── Step 2: Sync time AFTER loadMarkets — because loadMarkets resets timeDifference to 0 ──
    if (!isStocks) await syncExchangeTime(exchange);

    // ── Step 3: Now make authenticated calls — timeDifference is correctly set ──
    const entryPrice = await getCurrentPrice(exchange, cfg.symbol);

    // AUTO-CALCULATE limits: entry ± distance
    // In AUTO mode distance is optional: 0/empty = no hard price limits (inventory cap + kill switch protect instead)
    const hasLimits  = !isAuto || cfg.distance > 0;
    const upperLimit = hasLimits ? parseFloat((entryPrice + cfg.distance).toFixed(8)) : Infinity;
    const lowerLimit = hasLimits ? parseFloat((entryPrice - cfg.distance).toFixed(8)) : -Infinity;

    botState.config               = cfg;
    botState.exchange             = exchange;
    botState.entryPrice           = entryPrice;
    botState.lastPrice            = entryPrice;
    botState.upperLimit           = upperLimit;
    botState.lowerLimit           = lowerLimit;
    botState.running              = true;
    botState.openOrders           = [];
    botState.fillHistory          = [];
    botState.pendingRoundTrips    = [];
    botState.completedRoundTrips  = [];
    botState.logs                 = [];
    botState.loopCount            = 0;
    botState.lastNotifiedRt       = 0;
    botState.engine               = null;
    botState.series               = [];
    botState.selfTune             = null;
    botState.prevPhase            = null;

    // ── Hedge init ─────────────────────────────────────────────────────────
    const futuresApiKey    = process.env.FUTURES_API_KEY    || cfg.apiKey;
    const futuresSecretKey = process.env.FUTURES_SECRET_KEY || cfg.secretKey;

    if (cfg.hedgeEnabled && futuresApiKey && futuresSecretKey) {
      // ── COIN-M perpetual: SOL/USD:SOL ───────────────────────────────────────
      // User's position is on Binance COIN-M (collateral = SOL, quoted in USD)
      // NOT USDT-M (binanceusdm) — that requires USDT margin which user doesn't have there
      const futEx = new ccxt.binancecoinm({
        apiKey : futuresApiKey,
        secret : futuresSecretKey,
        adjustForTimeDifference: false,
        recvWindow: 60000,
        options: { recvWindow: 60000, defaultType: "delivery" },
      });
      futEx.fetchCurrencies = async () => ({});
      futEx.currencies = {};
      await futEx.loadMarkets();
      await syncExchangeTime(futEx);

      // COIN-M symbol format: SOL/USD:SOL  (base/quote:settlement)
      // e.g. SOL/FDUSD spot → hedge on SOL/USD:SOL COIN-M perpetual
      const base = cfg.symbol.split("/")[0];    // "SOL"
      const hedgeSymbol = `${base}/USD:${base}`; // "SOL/USD:SOL"

      // ── Read existing position on startup ────────────────────────────────────
      // We pass entryPrice explicitly because botState.lastPrice may be null here
      let existingShort = 0;
      try {
        const positions = await futEx.fetchPositions([hedgeSymbol]);
        for (const pos of positions) {
          if (pos.symbol === hedgeSymbol) {
            const contracts   = parseFloat(pos.info?.positionAmt ?? pos.contracts ?? 0);
            const contractSz  = parseFloat(pos.contractSize ?? pos.info?.multiplier ?? 10);
            const markPx      = parseFloat(pos.markPrice ?? pos.info?.markPrice ?? entryPrice);
            if (contracts < 0) {
              existingShort = parseFloat((Math.abs(contracts) * contractSz / markPx).toFixed(4));
            }
          }
        }
        log(`Hedge: existing COIN-M short = ${existingShort} ${base} (markPrice used for conversion)`, "info");
      } catch(e) {
        log(`Hedge: could not read existing position (${e.message}) — will fetch on first check`, "warn");
      }

      botState.hedge = {
        enabled          : true,
        futuresExchange  : futEx,
        currentShortQty  : existingShort,
        targetShortQty   : 0,
        spotInventory    : 0,
        lastCheckTs      : 0,
        lastRebalanceTs  : 0,
        symbol           : hedgeSymbol,
        log              : [],
      };
      const hedgePct = cfg.hedgePct || 80;
      log(`Hedge enabled: COIN-M ${hedgeSymbol} | ${hedgePct}% of spot | Existing short: ${existingShort} ${base}`, "success");
      log(`Rule: target = spotInventory × ${hedgePct}% | Only rebalance if diff ≥ 1 ${base}`, "info");
    } else {
      botState.hedge.enabled = false;
      log(`Hedge disabled: set FUTURES_API_KEY / FUTURES_SECRET_KEY in .env to enable`, "warn");
    }

    // Cancel any leftover orders from previous session before placing new grid
    log(`Cancelling any leftover orders from previous session...`, "info");
    try {
      await exchange.cancelAllOrders(cfg.symbol);
      log(`Previous orders cleared`, "info");
    } catch(e) {
      // If cancelAll fails try fetchAndCancel
      try {
        const prev = await exchange.fetchOpenOrders(cfg.symbol);
        for (const o of prev) {
          try { await exchange.cancelOrder(o.id, cfg.symbol); } catch(_) {}
        }
        log(`Cleared ${prev.length} previous orders one by one`, "info");
      } catch(_) {}
    }

    log(`Bot started! Entry: $${entryPrice} | ${cfg.symbol}`, "success");
    log(`Upper: $${upperLimit}  |  Lower: $${lowerLimit}`, "info");
    log(`Sell spacing: $${cfg.avgSellSpacing}  |  Buy spacing: $${cfg.avgBuySpacing}`, "info");

    // Telegram alert — reads from cfg which came from .env
    await sendTelegram(cfg.telegramToken, cfg.telegramChatId,
      `Grid Bot Started\nSymbol: ${cfg.symbol}\nEntry: $${entryPrice}\nUpper: $${upperLimit}\nLower: $${lowerLimit}\nTime: ${new Date().toLocaleString()}`
    );

    if (isAuto) {
      const mkt = await getMarketInfo(exchange, cfg.symbol);
      const num = (v) => (v === undefined || v === null || v === "" ? undefined : parseFloat(v));
      // rulebook defaults, then any per-rule override sent from the dashboard (whitelisted to engine options)
      const ruleOverrides = Object.fromEntries(Object.entries(cfg.rules || {})
        .filter(([k, v]) => k in ENGINE_DEFAULTS && typeof v !== "function" && v !== "" && v !== null)
        .map(([k, v]) => [k, typeof ENGINE_DEFAULTS[k] === "boolean" ? (v === true || v === "true") : parseFloat(v)])
        .filter(([, v]) => typeof v === "boolean" || !Number.isNaN(v)));
      const options = { ...RULEBOOK, ...ruleOverrides, ...Object.fromEntries(Object.entries({
        notionalPerStep : num(cfg.notionalPerStep),
        fixedQty        : num(cfg.sharesPerOrder),
        capSteps        : num(cfg.capSteps),
        manualCap       : num(cfg.capSteps) > 0,
        capStepsTrend   : num(cfg.capStepsTrend) ?? (num(cfg.capSteps) > 0 ? Math.max(1, Math.min(RULEBOOK.capStepsTrend ?? 3, num(cfg.capSteps))) : undefined),
        levels          : num(cfg.levels),
        skew            : num(cfg.skew),
        stopSpacings    : num(cfg.stopSpacings),
        maxLossUsd      : num(cfg.maxLossUsd),
        makerFee        : num(cfg.makerFeePct) !== undefined ? num(cfg.makerFeePct) / 100 : undefined,
      }).filter(([, v]) => v !== undefined && !Number.isNaN(v))) };
      if (isDemo) options.clock = () => exchange.now();
      options.hooks = { fill: (sym, d) => recorder.record("fill", sym, d, options.clock ? options.clock() : Date.now()) };
      if (isStocks) {
        options.wholeUnits = true;
        options.longOnly   = !(cfg.allowShort === true || cfg.allowShort === "true");
        options.session    = exchange.sessionGuard({
          warmupMin : num(cfg.warmupMin)  ?? 5,
          reduceMin : num(cfg.reduceMin)  ?? 20,
          flattenMin: num(cfg.flattenMin) ?? 5,
        });
        if (!options.longOnly && !mkt.shortable) {
          options.longOnly = true;
          log(`${cfg.symbol} is not easy-to-borrow on Alpaca — running long-only`, "warn");
        }
      }
      botState.engine = new InventoryEngine({
        exchange, symbol: cfg.symbol, market: mkt, options, log,
        onKill: async (reason) => {
          log(`KILL SWITCH: ${reason}`, "error");
          await sendTelegram(cfg.telegramToken, cfg.telegramChatId, `🛑 AUTO KILL SWITCH\n${cfg.symbol}\n${reason}\nInventory flattened, orders cancelled, bot stopped.`);
        },
      });
      cfg.selfTune = !(cfg.selfTune === false || cfg.selfTune === "false");
      if (cfg.selfTune) await runSelfTune("start");
      await botState.engine.init(entryPrice);
      const p = botState.engine.p;
      cfg.avgSellSpacing = cfg.avgBuySpacing = cfg.targetSpread = p.spacing;   // for Telegram /status
      cfg.qtyPerStep = p.qty;
      if (isDemo) log(`DEMO: replaying 21 real TSLA sessions (Mar-Apr 2023), 1 market minute per tick — no keys, no real orders`, "success");
      else if (isStocks) log(`US STOCKS via Alpaca (${exchange.paper ? "PAPER" : "LIVE"}, feed ${exchange.feed}) | ${options.longOnly ? "long-only" : "long/short"} | flat by close`, "success");
      log(`AUTO mode: spacing ${p.spacing} | qty ${p.qty} | cap ${p.capSteps} steps | regime ${p.regime} | maker fee ${(botState.engine.o.makerFee*100).toFixed(3)}%`, "success");
      botState.loopTimer = setInterval(autoLoop, isDemo ? Math.max(100, parseInt(cfg.demoMsPerMinute) || 400) : 5000);
    } else {
      await maintainGrid(entryPrice);
      botState.loopTimer = setInterval(gridLoop, 5000);
    }

    saveResume(startBody);
    res.json({ success: true, entryPrice, upperLimit, lowerLimit });
  } catch (err) {
    log(`Start failed: ${err.message}`, "error");
    botState.running = false;
    res.status(500).json({ error: err.message });
  }
});

// ============================================================
//  24/7 SUPPORT — keep-awake ping + auto-resume after restarts
// ============================================================
// Render Free spins a service down after 15 min without inbound traffic. While a grid is
// running, ping our own public URL every 5 min so it never goes idle.
//   KEEP_AWAKE = "running" (default: only while a grid runs) | "always" | "off"
// RENDER_EXTERNAL_URL is set by Render automatically; PUBLIC_URL overrides it elsewhere.
const KEEP_AWAKE  = (process.env.KEEP_AWAKE || "running").toLowerCase();
const PUBLIC_URL  = (process.env.PUBLIC_URL || process.env.RENDER_EXTERNAL_URL || "").replace(/\/$/, "");
const RESUME_FILE = path.join(__dirname, ".resume.json");
botState.keepAwake = { mode: KEEP_AWAKE, url: PUBLIC_URL || null, lastPing: null, lastOk: null, lastError: null, pings: 0 };
botState.resume = { source: null, at: null, note: null };

function startKeepAwake() {
  if (KEEP_AWAKE === "off" || !PUBLIC_URL) {
    if (!PUBLIC_URL && KEEP_AWAKE !== "off") console.log("[KEEP-AWAKE] no public URL (RENDER_EXTERNAL_URL / PUBLIC_URL) — not pinging");
    return;
  }
  const ping = async () => {
    if (KEEP_AWAKE !== "always" && !botState.running && !botState.book?.running && !botState.desk?.enabled) return;
    const ka = botState.keepAwake; ka.lastPing = new Date().toISOString(); ka.pings++;
    try {
      const r = await fetch(`${PUBLIC_URL}/healthz?keepalive=1`, { signal: AbortSignal.timeout(20000) });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      ka.lastOk = ka.lastPing; ka.lastError = null;
    } catch (e) { ka.lastError = e.message; console.log(`[KEEP-AWAKE] ping failed: ${e.message}`); }
  };
  setInterval(ping, 5 * 60e3);
  setTimeout(ping, 30e3);
  console.log(`[KEEP-AWAKE] pinging ${PUBLIC_URL}/healthz every 5 min (${KEEP_AWAKE === "always" ? "always" : "while a grid runs"})`);
}

function saveResume(body) {
  try { fs.writeFileSync(RESUME_FILE, JSON.stringify({ body, savedAt: new Date().toISOString() })); } catch (_) {}
  botState.resume.current = body;
}
function clearResume(why) {
  try { if (fs.existsSync(RESUME_FILE)) fs.unlinkSync(RESUME_FILE); } catch (_) {}
  botState.resume.current = null;
  if (why) botState.resume.note = `auto-resume cleared (${why})`;
}
async function autoResume() {
  let body = null, source = null;
  try { if (fs.existsSync(RESUME_FILE)) { body = JSON.parse(fs.readFileSync(RESUME_FILE, "utf8")).body; source = "saved state"; } } catch (_) {}
  if (!body && process.env.AUTOSTART_CONFIG) {
    try { body = JSON.parse(process.env.AUTOSTART_CONFIG); source = "AUTOSTART_CONFIG"; }
    catch (e) { log(`AUTOSTART_CONFIG is not valid JSON: ${e.message}`, "error"); }
  }
  if (!body || botState.running || botState.book?.running || botState.autopilot?.running) return;
  const isBook = body.kind === "book", isAp = body.kind === "autopilot";
  log(`Server (re)started — resuming ${isAp ? "autopilot" : isBook ? "book" : "grid"} from ${source}`, "warn");
  try {
    const r = await fetch(`http://127.0.0.1:${PORT}${isAp ? "/api/autopilot/start" : isBook ? "/api/book/start" : "/api/start"}`, { method: "POST",
      headers: { "Content-Type": "application/json", ...(AUTH_TOKEN ? { Cookie: `gd_auth=${AUTH_TOKEN}` } : {}) }, body: JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    botState.resume = { ...botState.resume, source, at: new Date().toISOString(), note: r.ok ? "resumed" : `resume failed: ${j.error || r.status}` };
    log(r.ok ? `Grid resumed (${source})` : `Auto-resume failed: ${j.error || r.status}`, r.ok ? "success" : "error");
    if (r.ok && body) await sendTelegram(process.env.TELEGRAM_BOT_TOKEN, process.env.TELEGRAM_CHAT_ID, `♻️ Grid Desk restarted and resumed ${body.symbol || ""} (${source}).`);
  } catch (e) { log(`Auto-resume error: ${e.message}`, "error"); }
}

// ============================================================
//  BOOK (multi-ticker desk) + RECORDS + REPORTS
// ============================================================
const recorder = new Recorder({ log: (m, l) => log(m, l) });
recorder.init().catch((e) => log(`[RECORDS] init failed: ${e.message}`, "error"));
botState.book = null;
let lastBookBroadcast = 0;

async function bookLoop() {
  if (botState.desk?.enabled) return; // the desk scheduler steps the portal and baseline books
  const b = botState.book;
  if (!b || !b.running || botState.bookBusy) return;
  botState.bookBusy = true;
  try {
    if (b.raw.advance) b.raw.advance();
    await b.step();
    if (!b.running) { clearInterval(botState.bookTimer); clearResume(b.killed ? "firm kill switch" : null); }
    if (Date.now() - lastBookBroadcast > 400) { lastBookBroadcast = Date.now(); broadcast("book", b.state()); }
  } catch (e) { log(`Book loop error: ${e.message}`, "error"); }
  finally { botState.bookBusy = false; }
}

function parseBookBody(body) {
  const num = (v, d) => (v === undefined || v === null || v === "" || isNaN(parseFloat(v)) ? d : parseFloat(v));
  const step = num(body.notionalPerStep, 2000);
  const ruleOverrides = Object.fromEntries(Object.entries(body.rules || {})
    .filter(([k, v]) => k in ENGINE_DEFAULTS && v !== "" && v !== null)
    .map(([k, v]) => [k, typeof ENGINE_DEFAULTS[k] === "boolean" ? (v === true || v === "true") : parseFloat(v)])
    .filter(([, v]) => typeof v === "boolean" || !Number.isNaN(v)));
  return {
    step,
    engineOptions: { ...RULEBOOK, ...ruleOverrides, capSteps: num(body.capSteps, RULEBOOK.capSteps),
                     maxLossUsd: num(body.gridKillUsd, 0), longOnly: !(body.allowShort === true || body.allowShort === "true") },
    firm: { maxGrossUsd: num(body.firm?.maxGrossUsd, 30 * step), maxNetUsd: num(body.firm?.maxNetUsd, 10 * step),
            dayLossUsd: num(body.firm?.dayLossUsd, 0.5 * step), killUsd: num(body.firm?.killUsd, 1.0 * step) },
    hedge: { enabled: body.hedge?.enabled !== false, mode: body.hedge?.mode || "short",
             bandSteps: num(body.hedge?.bandSteps, 5), everyMin: num(body.hedge?.everyMin, 30) },
  };
}
function bookExchange(venue) {
  if (venue === "demo") return new DemoExchange({});
  const keys = process.env.ALPACA_KEY_ID && process.env.ALPACA_SECRET_KEY;
  if (venue === "alpaca" && keys) return buildExchange("alpaca");
  const { PaperExchange } = require("./paper-broker");
  const { yahooBars } = require("./yahoo-feed");
  return new PaperExchange({ fetchBars: (s, q) => yahooBars(s, q), ledger: deskCtx.ledger, ledgerId: "manual", log: (m, l) => log(m, l) });
}

/** Create and start a book on `exchange` (shared by the Book page and the autopilot). */
async function launchBook(body, symbols, exchange) {
  const venue = body.venue || "demo", P = parseBookBody(body);
  const clock = exchange.now ? () => exchange.now() : () => Date.now();
  const book = new Book({
    exchange, venue, symbols, notionalPerStep: P.step, recorder, selfTune: body.selfTune !== false, clock,
    log: (m, l) => log(m, l),
    alert: (m) => sendTelegram(process.env.TELEGRAM_BOT_TOKEN, process.env.TELEGRAM_CHAT_ID, m),
    engineOptions: P.engineOptions, firm: P.firm, hedge: P.hedge,
  });
  botState.book = book;
  await book.start();
  const ms = venue === "demo" ? Math.max(100, parseInt(body.demoMsPerMinute) || 400) : 10000;
  clearInterval(botState.bookTimer);
  botState.bookTimer = setInterval(bookLoop, ms);
  broadcast("book", book.state());
  return book;
}
async function haltBook(why) {
  const b = botState.book; if (!b?.running) return;
  clearInterval(botState.bookTimer);
  if ([...b.engines.values()].some((e) => Math.abs(e.q) > 1e-9)) await b.flattenAll(`${why} (safety: position left at stop)`);
  await b.stop(why);
  broadcast("book", b.state());
}

app.post("/api/book/start", async (req, res) => {
  if (botState.book?.running) return res.status(400).json({ error: "The book is already running." });
  if (botState.autopilot?.running) return res.status(400).json({ error: "The autopilot is running the book. Switch it off first." });
  if (botState.running) return res.status(400).json({ error: "A single grid is running. Stop it first." });
  const body = JSON.parse(JSON.stringify(req.body || {}));
  const venue = body.venue || "demo";
  if (!["demo", "alpaca"].includes(venue)) return res.status(400).json({ error: "The book runs on US stocks: choose Demo replay or Alpaca." });
  if (venue === "alpaca" && (!process.env.ALPACA_KEY_ID || !process.env.ALPACA_SECRET_KEY))
    return res.status(400).json({ error: "Add ALPACA_KEY_ID and ALPACA_SECRET_KEY on the server first (Render → Environment)." });
  const symbols = (Array.isArray(body.symbols) ? body.symbols : String(body.symbols || "").split(/[\s,]+/)).map((x) => String(x).toUpperCase().trim()).filter(Boolean);
  if (!symbols.length) return res.status(400).json({ error: "Add at least one ticker." });
  if (symbols.length > 30) return res.status(400).json({ error: "At most 30 tickers per book." });
  try {
    const book = await launchBook(body, symbols, bookExchange(venue));
    saveResume({ ...body, kind: "book" });
    res.json({ success: true, symbols: book.symbols });
  } catch (e) {
    log(`Book start failed: ${e.message}`, "error");
    if (botState.book) botState.book.running = false;
    res.status(500).json({ error: e.message });
  }
});

// ============================================================
//  AUTOPILOT: picks tickers every day, starts and stops the book on its own
// ============================================================
const { Autopilot } = require("./autopilot");
botState.autopilot = null;
async function autopilotLoop() {
  const ap = botState.autopilot; if (!ap?.running) return;
  await ap.tick();
  broadcast("autopilot", ap.state());
}
app.post("/api/autopilot/start", async (req, res) => {
  if (botState.autopilot?.running) return res.status(400).json({ error: "The autopilot is already on." });
  if (botState.book?.running) return res.status(400).json({ error: "Stop the running book first; the autopilot starts its own." });
  if (botState.running) return res.status(400).json({ error: "A single grid is running. Stop it first." });
  const body = JSON.parse(JSON.stringify(req.body || {}));
  const venue = body.venue || "demo";
  if (!["demo", "alpaca", "paper"].includes(venue)) return res.status(400).json({ error: "The autopilot runs on US stocks: sim paper, demo replay, or Alpaca paper." });
  if (venue === "alpaca" && (!process.env.ALPACA_KEY_ID || !process.env.ALPACA_SECRET_KEY))
    return res.status(400).json({ error: "No Alpaca keys yet — leave the venue on sim paper. Keys switch the book to Alpaca paper later." });
  let universe = (Array.isArray(body.universe) ? body.universe : String(body.universe || "").split(/[\s,]+/)).map((x) => String(x).toUpperCase().trim()).filter(Boolean);
  universe = [...new Set(universe)];
  if (venue === "demo") universe = universe.filter((s) => DEMO_SYMBOLS.includes(s));
  if (!universe.length) return res.status(400).json({ error: venue === "demo" ? `Demo tickers: ${DEMO_SYMBOLS.join(", ")}.` : "Add at least one ticker to the watch list." });
  if (universe.length > 40) return res.status(400).json({ error: "At most 40 tickers on the watch list." });
  const num = (v, d) => (v === undefined || v === null || v === "" || isNaN(parseFloat(v)) ? d : parseFloat(v));
  try {
    const exchange = bookExchange(venue), P = parseBookBody(body);
    const ap = new Autopilot({
      exchange, venue, universe, maxNames: Math.max(1, Math.min(30, num(body.maxNames, RB.SELECTION.maxNames))),
      lookback: venue === "demo" ? Math.min(num(body.lookback, RB.SELECTION.lookback), 10) : num(body.lookback, RB.SELECTION.lookback),
      minMarkoutBp: num(body.minMarkoutBp, RB.SELECTION.minMarkoutBp),
      minSessions: venue === "demo" ? 5 : 20, gexFilter: body.gexFilter === true || body.gexFilter === "true",
      selectBy: body.selectBy === "pnl" ? "pnl" : "markout",
      engineOptions: P.engineOptions, step: P.step,
      startBook: (symbols) => launchBook(body, symbols, exchange),
      stopBook: (why) => haltBook(why), getBook: () => botState.book,
      log: (m, l) => log(m, l), alert: (m) => sendTelegram(process.env.TELEGRAM_BOT_TOKEN, process.env.TELEGRAM_CHAT_ID, m),
      now: exchange.now ? () => exchange.now() : () => Date.now(),
    });
    botState.autopilot = ap; ap.start();
    clearInterval(botState.autopilotTimer);
    botState.autopilotTimer = setInterval(autopilotLoop, venue === "demo" ? Math.max(100, parseInt(body.demoMsPerMinute) || 400) : 30000);
    saveResume({ ...body, kind: "autopilot" });
    autopilotLoop();
    res.json({ success: true, universe });
  } catch (e) { log(`Autopilot start failed: ${e.message}`, "error"); res.status(500).json({ error: e.message }); }
});
app.post("/api/autopilot/stop", async (req, res) => {
  clearResume("manual stop");
  const ap = botState.autopilot; if (!ap?.running) return res.json({ message: "Autopilot was not on" });
  clearInterval(botState.autopilotTimer);
  await ap.stop("switched off from the dashboard");
  broadcast("autopilot", ap.state());
  res.json({ success: true });
});
app.post("/api/autopilot/select", async (req, res) => {
  const ap = botState.autopilot; if (!ap?.running) return res.status(400).json({ error: "The autopilot is off." });
  if (botState.book?.running) return res.status(400).json({ error: "Grids are running for today; the next selection is before the next open." });
  try { ap.selectedFor = null; await ap.tick(); res.json({ success: true, state: ap.state() }); } catch (e) { res.status(500).json({ error: e.message }); }
});
app.get("/api/autopilot", (req, res) => res.json(botState.autopilot ? botState.autopilot.state() : { running: false }));

app.post("/api/book/stop", async (req, res) => {
  clearResume("manual stop");
  const b = botState.book;
  if (!b?.running) return res.json({ message: "Book was not running" });
  clearInterval(botState.bookTimer);
  await b.stop("manual stop");
  broadcast("book", b.state());
  res.json({ success: true });
});

app.post("/api/book/flatten", async (req, res) => {
  const b = botState.book;
  if (!b?.running) return res.status(400).json({ error: "The book isn't running." });
  try {
    if (req.body?.symbol) await b.flattenOne(String(req.body.symbol).toUpperCase(), "manual flatten from dashboard");
    else await b.flattenAll("manual flatten from dashboard");
    b._event("manual", req.body?.symbol ? `Manual flatten: ${req.body.symbol}` : "Manual flatten: whole book", "warn");
    broadcast("book", b.state());
    res.json({ success: true });
  } catch (e) { res.status(500).json({ error: `Flatten failed: ${e.message}` }); }
});

// ── GET /api/signals?symbols=A,B&venue=  : on/off signals per grid (last-10-session health + earnings)
const signals = require("./signals");
signals.loadCalendar((m, l) => log(m, l)).catch(() => {});
setInterval(() => signals.loadCalendar((m, l) => log(m, l)).catch(() => {}), 3 * 3600e3).unref?.();
app.get("/api/signals", async (req, res) => {
  try {
    const syms = String(req.query.symbols || "").split(",").map((x) => x.trim()).filter(Boolean).slice(0, 60);
    const demo = String(req.query.venue || "") === "demo";
    const cal = demo ? null : await signals.loadCalendar((m, l) => log(m, l));
    let last10 = {}, days = [];
    try {
      days = (await recorder.days()).slice(0, 10);
      if (days.length) {
        const rows = await recorder.query({ type: "fill", from: `${days[days.length - 1]}T00:00:00.000Z`, limit: 300000 });
        last10 = signals.tallyFromFills(rows.filter((r) => !syms.length || syms.includes(r.symbol)));
      }
    } catch (e) { log(`[SIGNALS] records: ${e.message}`, "warn"); }
    const out = {};
    for (const s of syms) {
      const t = last10[s];
      out[s] = {
        last10: { ...signals.healthSignal(t), sessions: t ? t.days : 0 },
        earnings: demo ? { level: "none", text: "Demo replay: earnings not applied." } : signals.earningsStatus(s, cal),
      };
    }
    res.json({ symbols: out, sessionsInRecords: days.length, calendar: demo ? null : { source: cal?.source || null, error: cal?.error || null, loadedAt: cal?.ts ? new Date(cal.ts).toISOString() : null } });
  } catch (e) { res.status(500).json({ error: e.message }); }
});

app.get("/api/book", (req, res) => res.json(botState.book ? botState.book.state() : { running: false, records: recorder.status() }));
app.get("/api/reports/days", async (req, res) => { try { res.json({ days: await recorder.days(), records: recorder.status() }); } catch (e) { res.status(500).json({ error: e.message }); } });
app.get("/api/reports/daily", async (req, res) => {
  try { const day = String(req.query.day || new Date().toISOString().slice(0, 10)); res.json(await recorder.dailyReport(day)); }
  catch (e) { res.status(500).json({ error: e.message }); }
});
// ── GET /api/reports/summary?days=60 : multi-day performance for the Performance view (past days cached)
const summaryCache = new Map();
app.get("/api/reports/summary", async (req, res) => {
  try {
    const n = Math.max(1, Math.min(250, parseInt(req.query.days) || 60));
    const days = (await recorder.days()).slice(0, n);
    const today = days[0];
    const out = [];
    for (const day of days) {
      let r = day !== today ? summaryCache.get(day) : null;
      if (!r) {
        const d = await recorder.dailyReport(day);
        const fills = await recorder.query({ type: "fill", day, limit: 200000 });
        const t = signals.tallyFromFills(fills);
        const rt = Object.values(t).reduce((a, x) => a + x.rt, 0), ex = Object.values(t).reduce((a, x) => a + x.ex, 0);
        r = { day, pnl: d.firm?.pnl ?? null, hedgePnl: d.firm?.hedgePnl ?? null, worst: d.firm?.worstIntraday ?? null, maxGross: d.firm?.maxGross ?? null,
              fills: d.fills, roundTrips: +rt.toFixed(1), exits: +ex.toFixed(1),
              symbols: d.symbols.map((x) => ({ symbol: x.symbol, pnl: x.pnl, fills: x.fills })) };
        if (day !== today) summaryCache.set(day, r);
      }
      out.push(r);
    }
    res.json({ days: out.reverse(), records: recorder.status() });
  } catch (e) { res.status(500).json({ error: e.message }); }
});
app.get("/api/records.csv", async (req, res) => {
  try {
    const type = String(req.query.type || "fill"), day = req.query.day ? String(req.query.day) : undefined;
    const rows = await recorder.query({ type, day, limit: 200000 });
    const keys = [...new Set(rows.flatMap((r) => Object.keys(r.data || {})))];
    const esc = (v) => { const t = v == null ? "" : typeof v === "object" ? JSON.stringify(v) : String(v); return /[",\n]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t; };
    const csv = [["ts", "type", "symbol", ...keys].join(","), ...rows.map((r) => [r.ts, r.type, r.symbol, ...keys.map((k) => r.data?.[k])].map(esc).join(","))].join("\n");
    res.setHeader("Content-Type", "text/csv");
    res.setHeader("Content-Disposition", `attachment; filename="grid-desk-${type}-${day || "all"}.csv"`);
    res.send(csv);
  } catch (e) { res.status(500).json({ error: e.message }); }
});

// ============================================================
//  TICKER SEARCH + QUOTES (for the launch form)
// ============================================================
const DEMO_SYMBOLS = ["AAPL", "MSFT", "NVDA", "TSLA", "AMZN", "JPM", "XOM", "KO"];
const POPULAR_US = [
  ["SPY","SPDR S&P 500 ETF"],["QQQ","Invesco QQQ (Nasdaq-100)"],["IWM","iShares Russell 2000 ETF"],["DIA","SPDR Dow Jones ETF"],
  ["AAPL","Apple"],["MSFT","Microsoft"],["NVDA","NVIDIA"],["AMZN","Amazon"],["GOOGL","Alphabet A"],["GOOG","Alphabet C"],["META","Meta Platforms"],
  ["TSLA","Tesla"],["AVGO","Broadcom"],["AMD","Advanced Micro Devices"],["MU","Micron Technology"],["INTC","Intel"],["QCOM","Qualcomm"],
  ["TSM","Taiwan Semiconductor ADR"],["ARM","Arm Holdings"],["SMCI","Super Micro Computer"],["PLTR","Palantir"],["CRM","Salesforce"],
  ["ORCL","Oracle"],["ADBE","Adobe"],["NFLX","Netflix"],["UBER","Uber"],["SHOP","Shopify"],["COIN","Coinbase"],["MSTR","MicroStrategy"],
  ["HOOD","Robinhood"],["SOFI","SoFi"],["PYPL","PayPal"],["SQ","Block"],["JPM","JPMorgan Chase"],["BAC","Bank of America"],["WFC","Wells Fargo"],
  ["GS","Goldman Sachs"],["MS","Morgan Stanley"],["C","Citigroup"],["V","Visa"],["MA","Mastercard"],["BRK.B","Berkshire Hathaway B"],
  ["XOM","Exxon Mobil"],["CVX","Chevron"],["OXY","Occidental"],["KO","Coca-Cola"],["PEP","PepsiCo"],["WMT","Walmart"],["COST","Costco"],
  ["HD","Home Depot"],["MCD","McDonald's"],["NKE","Nike"],["DIS","Disney"],["BA","Boeing"],["CAT","Caterpillar"],["GE","GE Aerospace"],
  ["F","Ford"],["GM","General Motors"],["RIVN","Rivian"],["LCID","Lucid"],["NIO","NIO ADR"],["BABA","Alibaba ADR"],["PFE","Pfizer"],
  ["MRNA","Moderna"],["LLY","Eli Lilly"],["NVO","Novo Nordisk ADR"],["UNH","UnitedHealth"],["JNJ","Johnson & Johnson"],["ABBV","AbbVie"],
  ["T","AT&T"],["VZ","Verizon"],["XLF","Financial Select SPDR"],["XLE","Energy Select SPDR"],["XLK","Technology Select SPDR"],
  ["SMH","VanEck Semiconductor ETF"],["SOXL","Direxion Semis Bull 3x"],["TQQQ","ProShares UltraPro QQQ"],["SQQQ","ProShares UltraPro Short QQQ"],
  ["GLD","SPDR Gold"],["SLV","iShares Silver"],["TLT","iShares 20+ Yr Treasury"],["SH","ProShares Short S&P 500"],
].map(([symbol, name]) => ({ symbol, name }));
const symbolCache = {};
async function symbolList(venue) {
  const c = symbolCache[venue];
  if (c && Date.now() - c.ts < 12 * 3600e3) return c;
  let list = [], source = "";
  if (venue === "demo") { list = DEMO_SYMBOLS.map((s) => ({ symbol: s, name: "real minute replay, Mar–Apr 2023" })); source = "demo"; }
  else if (venue === "alpaca") {
    if (process.env.ALPACA_KEY_ID && process.env.ALPACA_SECRET_KEY) {
      try { list = await buildExchange("alpaca").listAssets(); source = "alpaca"; } catch (e) { log(`Ticker list from Alpaca failed: ${e.message}`, "warn"); }
    }
    if (!list.length) { list = POPULAR_US; source = "popular"; }
  } else if (venue === "binance_spot") {
    try {
      const ex = new ccxt.binance({ options: { defaultType: "spot" } });
      const m = await ex.loadMarkets();
      list = Object.values(m).filter((x) => x.spot && x.active).map((x) => ({ symbol: x.symbol, name: `${x.base} / ${x.quote}` }));
      source = "binance";
    } catch (e) { log(`Pair list from Binance failed: ${e.message}`, "warn"); list = ["BTC/USDT","ETH/USDT","SOL/USDT","SOL/FDUSD","BNB/USDT","XRP/USDT","DOGE/USDT"].map((s) => ({ symbol: s, name: s.replace("/", " / ") })); source = "fallback"; }
  }
  const pop = new Map(POPULAR_US.map((p, i) => [p.symbol, i]));
  list.sort((a, b) => (pop.has(a.symbol) ? pop.get(a.symbol) : 1e6) - (pop.has(b.symbol) ? pop.get(b.symbol) : 1e6) || a.symbol.localeCompare(b.symbol));
  return (symbolCache[venue] = { list, source, ts: Date.now() });
}
app.get("/api/symbols", async (req, res) => {
  try {
    const venue = String(req.query.venue || "alpaca"), q = String(req.query.q || "").trim().toUpperCase();
    const { list, source } = await symbolList(venue);
    let out = list;
    if (q) {
      const starts = list.filter((x) => x.symbol.toUpperCase().startsWith(q));
      const named = list.filter((x) => !x.symbol.toUpperCase().startsWith(q) && (x.name || "").toUpperCase().includes(q));
      out = [...starts.sort((a, b) => a.symbol.length - b.symbol.length), ...named];
    }
    res.json({ source, total: list.length, results: out.slice(0, 60) });
  } catch (e) { res.status(500).json({ error: e.message }); }
});
const quoteEx = {};
app.get("/api/quote", async (req, res) => {
  try {
    const venue = String(req.query.venue || ""), sym = String(req.query.symbol || "").trim();
    if (!sym) return res.status(400).json({ error: "symbol required" });
    let price = null;
    if (venue === "demo") price = (quoteEx.demo ||= new DemoExchange({})).price(sym.toUpperCase());
    else if (venue === "alpaca") {
      if (!process.env.ALPACA_KEY_ID) return res.json({ price: null, note: "Add Alpaca keys to see live prices." });
      price = (await (quoteEx.alpaca ||= buildExchange("alpaca")).fetchTicker(sym.toUpperCase())).last;
    } else if (venue === "binance_spot") price = (await (quoteEx.binance ||= new ccxt.binance()).fetchTicker(sym)).last;
    res.json({ price });
  } catch (e) { res.json({ price: null, note: e.message }); }
});

// ── POST /api/flatten — cancel the grid's orders and close its position at market ──
app.post("/api/flatten", async (req, res) => {
  const eng = botState.engine;
  if (!botState.running || !eng) return res.status(400).json({ error: "No grid is running." });
  try {
    const px = await getCurrentPrice(botState.exchange, botState.config.symbol);
    await eng.flatten(px, "manual flatten from dashboard");
    log(`Manual flatten: position closed at ~${px}`, "warn");
    broadcast("state", buildStateSnapshot());
    res.json({ success: true, inventory: eng.q });
  } catch (e) { res.status(500).json({ error: `Flatten failed: ${e.message}` }); }
});

// ── POST /api/stop ───────────────────────────────────────────
app.post("/api/stop", async (req, res) => {
  clearResume("manual stop");
  if (!botState.running) return res.json({ message: "Bot was not running" });

  clearInterval(botState.loopTimer);
  botState.running = false;
  log("Manual stop — cancelling orders...", "warn");

  // ── Cancel orders (errors here won't block Telegram) ────────
  try {
    await cancelAllOrders();
    log("All orders cancelled. Bot stopped.", "success");
  } catch (err) {
    log(`Cancel error during stop: ${err.message}`, "warn");
  }

  // ── Send Telegram ALWAYS — read directly from process.env ───
  // Never rely on cfg which might be null or missing keys
  const token  = process.env.TELEGRAM_BOT_TOKEN;
  const chatId = process.env.TELEGRAM_CHAT_ID;
  const symbol = botState.config?.symbol || "Unknown";
  const price  = botState.lastPrice      || "Unknown";

  console.log(`[STOP] Sending Telegram to token=${token ? "set" : "MISSING"} chatId=${chatId ? "set" : "MISSING"}`);

  await sendTelegram(token, chatId,
    `🛑 Grid Bot Manually Stopped

Symbol: ${symbol}
Last Price: $${price}
Time: ${new Date().toLocaleString()}`
  );

  res.json({ success: true });
  broadcast("state", buildStateSnapshot());
});

app.get("/api/logs", (req, res) => res.json(botState.logs));

// ── GET /api/report?period=24h|7d|30d|custom&from=ts&to=ts ──
app.get("/api/report", (req, res) => {
  const now    = Date.now();
  const period = req.query.period || "24h";
  let fromTs, toTs = now;

  if (period === "24h") {
    fromTs = now - 24 * 60 * 60 * 1000;
  } else if (period === "7d") {
    fromTs = now - 7  * 24 * 60 * 60 * 1000;
  } else if (period === "30d") {
    fromTs = now - 30 * 24 * 60 * 60 * 1000;
  } else if (period === "custom") {
    fromTs = parseInt(req.query.from) || (now - 24 * 60 * 60 * 1000);
    toTs   = parseInt(req.query.to)   || now;
  } else {
    fromTs = now - 24 * 60 * 60 * 1000;
  }

  res.json({ period, fromTs, toTs, ...getRoundTripReport(fromTs, toTs) });
});

wss.on("connection", (ws) => {
  console.log("Frontend connected");
  ws.send(JSON.stringify({ type: "state", data: buildStateSnapshot() }));
});

if (process.env.ALPACA_PAPER === "false") console.log("[DESK] ALPACA_PAPER=false ignored — orders stay on paper");
{
  const { PortalStore } = require("./portal");
  const { PaperLedger } = require("./paper-broker");
  const { DeskRun } = require("./desk-run");
  const { buildFixture } = require("./portal/fixture");
  const deskHttp = require("./desk-http");
  const portal = new PortalStore({ recorder, log: (m, l) => log(m, l) });
  const allowFixture = !process.env.RENDER && process.env.PORTAL_FIXTURE !== "0";
  if (allowFixture) portal.loadFixture(buildFixture(Date.now()));
  const ledger = new PaperLedger({ log: (m, l) => log(m, l) });
  const run = new DeskRun({
    portal, recorder, ledger, allowFixture, log: (m, l) => log(m, l),
    enabled: (process.env.DESK_AUTO || "on").toLowerCase() !== "off",
  });
  const origBooks = run._books.bind(run);
  run._books = async (symbols) => {
    await origBooks(symbols);
    botState.book = run.portalBook;
    botState.baseline = run.baseBook;
    botState.desk = run;
  };
  deskCtx.portal = portal;
  deskCtx.recorder = recorder;
  deskCtx.ledger = ledger;
  deskCtx.run = run;
  botState.desk = run;
  deskHttp.mount(app, deskCtx);
  require("./desk-ui").mountUi(app, deskCtx, { deskPayload: () => deskHttp.deskBody(deskCtx) });
  ledger.init().then(() => {
    if (run.enabled) {
      setInterval(() => run.tick().catch((e) => log(`[DESK] ${e.message}`, "error")), 15000);
      setTimeout(() => run.tick().catch(() => {}), 1500);
      log("Desk scheduler on: portal-first sim paper, baseline book beside it. No manual params.", "success");
    }
  }).catch((e) => log(`[DESK] ledger: ${e.message}`, "error"));
}
const PORT = process.env.PORT || 3000;
// Must bind to 0.0.0.0 on Railway (not just localhost)
server.listen(PORT, "0.0.0.0", () => {
  console.log(`\n  Grid Bot running on port ${PORT}\n`);
  startTelegramPoller();
  startKeepAwake();
  setTimeout(autoResume, 3000);
});