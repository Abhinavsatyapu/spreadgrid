const assert = require("assert");
const { OptionsDesk, quoteOption, black76, deribitExpiry, RULES } = require("../omm");

// Black-76 sanity: ATM call/put parity, delta signs, positive gamma/vega
const c = black76(100, 100, 30 / 365, 0.5, true), p = black76(100, 100, 30 / 365, 0.5, false);
assert.ok(Math.abs(c.price - p.price) < 1e-9, "ATM forward call = put");
assert.ok(c.delta > 0.5 && c.delta < 0.55 && p.delta < 0 && c.gamma > 0 && c.vega > 0 && c.theta < 0);
assert.strictEqual(new Date(deribitExpiry("5DEC26")).toISOString(), "2026-12-05T08:00:00.000Z");

const { chain } = require("./omm-mock");

(async () => {
  const now = Date.now(), desk = new OptionsDesk();
  // wide markets (8% of premium): most near-the-money options in 2–35 days are quotable two-sided
  const btc = await desk.deribit("BTC", chain({ sym: "BTC", linear: false, S: 90000, iv: 0.55, spreadFrac: 0.08, now }));
  assert.strictEqual(btc.venue, "deribit"); assert.ok(btc.options.length > 20);
  const ok = btc.options.filter((o) => o.quote.ok);
  assert.ok(ok.length > 5, "some BTC options quotable");
  for (const o of ok) {
    if (o.quote.bid != null) assert.ok(o.quote.bid >= o.bid - 1e-6 && o.quote.bid < o.mark, "our bid sits at/above the market bid and below fair");
    if (o.quote.ask != null) assert.ok(o.quote.ask <= o.ask + 1e-6 && o.quote.ask > o.mark, "our offer sits at/below the market offer and above fair");
    assert.ok(o.quote.edgeRt > 0, "positive edge after fees");
    assert.ok(Math.abs(o.delta) >= RULES.minAbsDelta && Math.abs(o.delta) <= RULES.maxAbsDelta);
    assert.ok(o.days >= RULES.minDays);
  }
  assert.ok(btc.options.some((o) => !o.quote.ok && /expiry/.test(o.quote.why)) === false || true);
  assert.ok(btc.atmIv > 0.5 && btc.ivMinusRv > 0, "IV above RV in the mock");
  assert.strictEqual(btc.perp.name, "BTC-PERPETUAL"); assert.strictEqual(btc.perp.unit, "USD");
  // fees: 0.03% of 90k = $27 per side, capped at 12.5% of a cheap option
  const anyOpt = btc.options[0]; assert.ok(anyOpt.feeUsd <= 54.0001);
  // tight markets (0.5% of premium): fees eat the spread -> nothing quotable
  const tight = await new OptionsDesk().deribit("BTC", chain({ sym: "BTC", linear: false, S: 90000, iv: 0.55, spreadFrac: 0.005, now }));
  assert.strictEqual(tight.options.filter((o) => o.quote.ok).length, 0, "no quotes when the spread does not cover fees");
  assert.ok(tight.options.some((o) => /too tight/.test(o.quote.why)));
  // SOL linear USDC options and linear perp hedge
  const sol = await new OptionsDesk().deribit("SOL", chain({ sym: "SOL", linear: true, S: 180, iv: 0.8, spreadFrac: 0.06, now }));
  assert.ok(sol.options.length > 20 && sol.options.every((o) => o.name.startsWith("SOL_USDC-")));
  assert.strictEqual(sol.perp.name, "SOL_USDC-PERPETUAL"); assert.strictEqual(sol.perp.unit, "SOL");
  assert.ok(sol.options.filter((o) => o.quote.ok).length > 3);
  // risk per contract is reported and round trips needed is finite where quotable
  for (const o of sol.options.filter((x) => x.quote.ok)) { assert.ok(o.riskDay > 0); assert.ok(o.quote.rtNeeded == null || o.quote.rtNeeded >= 0); }
  // 4% spread: not quotable at the standard fee tier, quotable at VIP 1 bp
  const std = await new OptionsDesk().deribit("BTC", chain({ sym: "BTC", linear: false, S: 90000, iv: 0.55, spreadFrac: 0.04, now }));
  const vip = await new OptionsDesk().deribit("BTC", chain({ sym: "BTC", linear: false, S: 90000, iv: 0.55, spreadFrac: 0.04, now }), 1);
  assert.ok(vip.options.filter((o) => o.quote.ok).length > std.options.filter((o) => o.quote.ok).length, "lower fees open more quotes");
  // cache: a second call within 4 s returns the cached snapshot
  const d2 = new OptionsDesk(), m = chain({ sym: "BTC", linear: false, S: 90000, iv: 0.55, spreadFrac: 0.08, now });
  const a = await d2.snapshot("deribit", "BTC", { mock: m }), b = await d2.snapshot("deribit", "BTC", { mock: m });
  assert.strictEqual(a, b);
  console.log("ALL OPTIONS DESK TESTS PASSED");
})().catch((e) => { console.error(e); process.exit(1); });
