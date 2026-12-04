// Grid Desk portal reader. GET only against *.dashboards.pertsoft.xyz.
// The only POST is the snapshot push to the desk, with the shared secret.
// chrome.alarms cannot fire faster than 30s, so wallflow (15s) is ticked
// from the offscreen document.
importScripts("registry.js");

const { ENDPOINTS, urlFor, DEFAULT_SYMBOLS, DEFAULT_DESK } = self.PortalRegistry;
const ALARM_MIN_SEC = 30;
const FAST = ENDPOINTS.filter((e) => e.intervalSec < ALARM_MIN_SEC);

chrome.runtime.onInstalled.addListener(() => boot());
chrome.runtime.onStartup.addListener(() => boot());
chrome.alarms.onAlarm.addListener((alarm) => {
  const id = alarm.name.startsWith("feed:") ? alarm.name.slice(5) : "";
  if (id) pollFeed(id).catch((e) => remember(id, { error: e.message, signIn: !!e.signIn }));
});
chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg || typeof msg.type !== "string") return;
  if (msg.type === "fast-tick") {
    Promise.all(FAST.map((e) => pollFeed(e.id))).then(() => sendResponse({ ok: true })).catch((e) => sendResponse({ ok: false, error: e.message }));
    return true;
  }
  if (msg.type === "poll-now") {
    pollDue(true).then((r) => sendResponse(r)).catch((e) => sendResponse({ ok: false, error: e.message }));
    return true;
  }
  if (msg.type === "get-state") {
    stateView().then(sendResponse);
    return true;
  }
});

async function boot() {
  const cfg = await config();
  await chrome.alarms.clearAll();
  for (const ep of ENDPOINTS) {
    if (ep.intervalSec < ALARM_MIN_SEC) continue;
    const minutes = Math.max(ep.intervalSec, ALARM_MIN_SEC) / 60;
    chrome.alarms.create("feed:" + ep.id, { periodInMinutes: minutes, delayInMinutes: Math.min(minutes, 0.5) });
  }
  if (FAST.length) await ensureOffscreen();
  if (cfg.secret && cfg.enabled !== false) pollDue(true).catch(() => {});
}

async function ensureOffscreen() {
  if (!chrome.offscreen) return;
  const has = await chrome.offscreen.hasDocument();
  if (has) return;
  await chrome.offscreen.createDocument({
    url: "offscreen.html",
    reasons: ["DOM_PARSER"],
    justification: "Tick the 15 second wallflow poll. chrome.alarms cannot run faster than 30 seconds."
  });
}

async function config() {
  const bag = await chrome.storage.local.get(["config"]);
  const c = bag.config || {};
  return {
    deskUrl: String(c.deskUrl || DEFAULT_DESK).replace(/\/$/, ""),
    secret: String(c.secret || ""),
    symbols: String(c.symbols || DEFAULT_SYMBOLS.join(",")).split(/[\s,]+/).map((s) => s.trim().toUpperCase()).filter(Boolean),
    days: String(c.days || "5"),
    enabled: c.enabled !== false
  };
}

async function pollDue(force) {
  const cfg = await config();
  if (!cfg.enabled) return { ok: false, error: "Paused in options." };
  if (!cfg.secret) return { ok: false, error: "Add the ingest secret on the options page." };
  const now = Date.now();
  const bag = await chrome.storage.local.get(["feedStatus"]);
  const prev = bag.feedStatus || {};
  const due = force ? ENDPOINTS : ENDPOINTS.filter((e) => {
    const last = Date.parse(prev[e.id]?.okAt || prev[e.id]?.at || 0) || 0;
    return now - last >= e.intervalSec * 1000;
  });
  for (const ep of due) await pollFeed(ep.id);
  return { ok: true };
}

async function pollFeed(id) {
  const ep = ENDPOINTS.find((e) => e.id === id);
  if (!ep) return;
  const cfg = await config();
  if (!cfg.enabled || !cfg.secret) return;
  const targets = ep.perSymbol ? cfg.symbols : [null];
  const bag = ep.perSymbol ? {} : null;
  let data = null;
  try {
    for (const sym of targets) {
      const date = new Date().toLocaleDateString("en-CA", { timeZone: "America/New_York" });
      const url = urlFor(ep, { symbol: sym || "", sym: sym || "", days: cfg.days, date });
      const json = await getJson(url);
      if (ep.perSymbol) bag[sym] = json;
      else data = json;
    }
    data = ep.perSymbol ? bag : data;
    await remember(id, { okAt: new Date().toISOString(), error: "", signIn: false });
    await push(cfg, id, data);
  } catch (e) {
    await remember(id, { error: e.signIn ? "Open portal to sign in" : e.message, signIn: !!e.signIn });
  }
}

async function getJson(url) {
  let res;
  try {
    res = await fetch(url, { method: "GET", credentials: "include", redirect: "manual", cache: "no-store" });
  } catch (e) {
    const err = new Error(e.message || "fetch failed");
    if (/redirect|Failed to fetch/i.test(err.message)) err.signIn = true;
    throw err;
  }
  if (res.type === "opaqueredirect" || (res.status >= 300 && res.status < 400)) {
    const loc = res.headers.get("location") || "";
    const err = new Error("Open portal to sign in");
    err.signIn = true;
    err.location = loc;
    throw err;
  }
  const text = await res.text();
  const ct = (res.headers.get("content-type") || "").toLowerCase();
  if (!res.ok) {
    const err = new Error("HTTP " + res.status);
    if (res.status === 401 || res.status === 403 || /accounts\.google|sign in/i.test(text.slice(0, 800))) err.signIn = true;
    throw err;
  }
  if (!ct.includes("json") && /^\s*</.test(text)) {
    const err = new Error("Open portal to sign in");
    err.signIn = true;
    throw err;
  }
  try { return JSON.parse(text); }
  catch (_) { const err = new Error("Portal did not return JSON"); throw err; }
}

function deskEndpoint(deskUrl) {
  const u = new URL(deskUrl + "/api/portal/snapshot");
  if (u.protocol !== "https:" || u.hostname !== "grid-desk.onrender.com" || u.pathname !== "/api/portal/snapshot") {
    throw new Error("Desk URL must be https://grid-desk.onrender.com");
  }
  return u.toString();
}

async function push(cfg, id, data) {
  const url = deskEndpoint(cfg.deskUrl);
  const body = JSON.stringify({
    fetchedAt: new Date().toISOString(),
    feeds: { [id]: { fetchedAt: new Date().toISOString(), data } }
  });
  const res = await fetch(url, {
    method: "POST",
    credentials: "omit",
    headers: { "Content-Type": "application/json", "x-portal-secret": cfg.secret },
    body
  });
  const text = await res.text();
  const entry = { at: new Date().toISOString(), feed: id, ok: res.ok, status: res.status, error: res.ok ? "" : text.slice(0, 180) };
  const bag = await chrome.storage.local.get(["lastPush"]);
  const lastPush = [entry, ...(bag.lastPush || [])].slice(0, 12);
  await chrome.storage.local.set({ lastPush });
  if (!res.ok) throw new Error("Desk " + res.status + " " + text.slice(0, 120));
}

async function remember(id, patch) {
  const bag = await chrome.storage.local.get(["feedStatus"]);
  const feedStatus = bag.feedStatus || {};
  feedStatus[id] = { ...(feedStatus[id] || {}), ...patch, at: new Date().toISOString() };
  await chrome.storage.local.set({ feedStatus });
}

async function stateView() {
  const cfg = await config();
  const bag = await chrome.storage.local.get(["feedStatus", "lastPush"]);
  return {
    deskUrl: cfg.deskUrl,
    enabled: cfg.enabled,
    hasSecret: !!cfg.secret,
    symbols: cfg.symbols,
    feeds: ENDPOINTS.map((e) => ({ id: e.id, every: e.intervalSec, ...(bag.feedStatus?.[e.id] || {}) })),
    lastPush: bag.lastPush || [],
    signIn: Object.values(bag.feedStatus || {}).some((s) => s.signIn)
  };
}
