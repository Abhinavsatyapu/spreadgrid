const assert = require("assert");
const nodeReg = require("../portal-registry");
const ext = require("../portal-reader-extension/registry");
const { portalCors } = require("../desk-http");

const key = (list) => list.map((e) => [e.id, e.host, e.path, e.intervalSec, e.staleSec, e.role, JSON.stringify(e.params || null), !!e.perSymbol]);
assert.deepStrictEqual(key(ext.ENDPOINTS), key(nodeReg.ENDPOINTS), "extension registry drifted from portal-registry.js");
assert.deepStrictEqual(ext.HOSTS, nodeReg.HOSTS);
assert.strictEqual(
  ext.urlFor("wallflow", { symbol: "SPY" }),
  "https://flow.dashboards.pertsoft.xyz/api/wallflow?symbol=SPY&parts=core"
);
assert.ok(ext.ENDPOINTS.find((e) => e.id === "wallflow").intervalSec === 15);
assert.ok(ext.ENDPOINTS.find((e) => e.id === "signal_tape").intervalSec === 30);

function fakeRes() {
  const headers = {};
  return { headers, setHeader: (k, v) => { headers[k.toLowerCase()] = v; } };
}
const origin = "chrome-extension://abcdefghijklmnopabcdefghijklmnop";
const ok = fakeRes();
assert.strictEqual(portalCors({ get: (h) => (h === "origin" ? origin : "") }, ok), true);
assert.strictEqual(ok.headers["access-control-allow-origin"], origin);
assert.match(ok.headers["access-control-allow-headers"], /x-portal-secret/i);
assert.match(ok.headers["access-control-allow-methods"], /POST/);
const bad = fakeRes();
assert.strictEqual(portalCors({ get: () => "https://evil.example" }, bad), false);
assert.strictEqual(bad.headers["access-control-allow-origin"], undefined);
const web = fakeRes();
assert.strictEqual(portalCors({ get: () => "https://grid-desk.onrender.com" }, web), false);

console.log("ALL EXTENSION TESTS PASSED");
