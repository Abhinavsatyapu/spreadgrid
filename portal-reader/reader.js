#!/usr/bin/env node
// Optional Playwright reader. Google often refuses to sign in inside this
// Chromium ("This browser or app may not be secure"). The supported path is
// portal-reader-extension/: a normal Chrome extension in the browser where
// you are already signed in. This script remains for a profile that already
// has a session. GET only. Never POST to the portal.
//
//   cd portal-reader && npm install && npx playwright install chromium
//   PORTAL_INGEST_SECRET=... GRID_DESK_URL=https://grid-desk.onrender.com node reader.js
//
// First launch opens a profile at portal-reader/.profile. Sign in with Google
// there once. Later runs reuse it.
const path = require("path");
const { ENDPOINTS, urlFor } = require("../portal-registry");

const DESK = (process.env.GRID_DESK_URL || "http://127.0.0.1:3000").replace(/\/$/, "");
const SECRET = process.env.PORTAL_INGEST_SECRET || "";
const PROFILE = process.env.PORTAL_PROFILE || path.join(__dirname, ".profile");
const SYMBOLS = (process.env.PORTAL_SYMBOLS || "SPY,QQQ,AAPL,MSFT,NVDA,AMZN,META,TSLA,AMD,JPM").split(",").map((s) => s.trim()).filter(Boolean);
const DAYS = process.env.PORTAL_DAYS || "5";

if (!SECRET) {
  console.error("Set PORTAL_INGEST_SECRET to the same value as on the desk.");
  process.exit(1);
}

async function main() {
  let chromium;
  try { ({ chromium } = require("playwright")); }
  catch (_) {
    console.error("Install the reader deps:\n  cd portal-reader && npm install && npx playwright install chromium");
    process.exit(1);
  }
  const ctx = await chromium.launchPersistentContext(PROFILE, { headless: process.env.PORTAL_HEADLESS !== "0" ? true : false });
  const page = await ctx.newPage();
  await page.goto("https://" + require("../portal-registry").HOSTS.gex + "/", { waitUntil: "domcontentloaded", timeout: 60000 }).catch(() => {});
  console.log("Profile", PROFILE, "— if a Google login is showing, sign in once in this browser.");
  const next = new Map(ENDPOINTS.map((e) => [e.id, 0]));
  const latest = {};
  for (;;) {
    const now = Date.now();
    const due = ENDPOINTS.filter((e) => now >= (next.get(e.id) || 0));
    for (const ep of due) {
      next.set(ep.id, now + ep.intervalSec * 1000);
      const targets = ep.perSymbol ? SYMBOLS : [null];
      const bag = ep.perSymbol ? {} : null;
      let rows = ep.perSymbol ? null : undefined;
      for (const sym of targets) {
        const date = new Date().toLocaleDateString("en-CA", { timeZone: "America/New_York" });
        const url = urlFor(ep, { symbol: sym || "", days: DAYS, sym: sym || "", date });
        try {
          const data = await page.evaluate(async (u) => {
            const r = await fetch(u, { credentials: "include" });
            if (!r.ok) throw new Error(r.status + " " + u);
            return r.json();
          }, url);
          if (ep.perSymbol) bag[sym] = data;
          else rows = data;
          await new Promise((r) => setTimeout(r, 150));
        } catch (e) {
          console.error(ep.id, sym || "", e.message);
        }
      }
      const data = ep.perSymbol ? bag : rows;
      if (data != null) latest[ep.id] = { fetchedAt: new Date().toISOString(), data };
    }
    if (Object.keys(latest).length) {
      const res = await fetch(DESK + "/api/portal/snapshot", {
        method: "POST",
        headers: { "Content-Type": "application/json", "x-portal-secret": SECRET },
        body: JSON.stringify({ fetchedAt: new Date().toISOString(), feeds: latest }),
      });
      console.log(new Date().toISOString(), "push", res.status, Object.keys(latest).length, "feeds");
    }
    const soon = Math.min(...ENDPOINTS.map((e) => next.get(e.id))) - Date.now();
    await new Promise((r) => setTimeout(r, Math.max(1000, Math.min(soon, 15000))));
  }
}

main().catch((e) => { console.error(e); process.exit(1); });
