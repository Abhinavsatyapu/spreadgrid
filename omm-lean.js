/**
 * Quote adjustments shared by the server paper trader (Node) and the dashboard (browser).
 * Takes the base quote from omm.js quoteOption() and leans it for:
 *   1. Inventory  - book net short vega (or short this option) -> raise bid and offer, so traders sell to us;
 *                   net long -> lower them. Up to half the market spread at the vega limit.
 *   2. Volatility - implied vol above realised -> options look rich -> lean to sell (lower both);
 *                   below -> lean to buy. 10% of the spread per 10 vol points of IV - RV, capped at 20%.
 *   3. Fast market- if the underlying moved since our last update by more than edge / |delta|, our old price
 *                   would already be wrong: PULL this option's quotes for this update, and quote with
 *                   double edge for the next 60 seconds.
 * The edge rule always holds: bid <= fair - edge, offer >= fair + edge, and we never cross the market.
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.OMMLean = factory();
})(typeof self !== "undefined" ? self : this, function () {
  const LEAN = { invSkew: 0.5, posSkew: 0.5, volPerTenPts: 0.10, volCap: 0.20, fastEdgeMult: 2, fastMs: 60e3 };
  const clip = (x, a, b) => Math.max(a, Math.min(b, x));
  const down = (x, t) => Math.floor(x / t + 1e-9) * t, up = (x, t) => Math.ceil(x / t - 1e-9) * t;

  /**
   * o   : option row from omm.js (mark, bid, ask, mult, vega per contract, delta per contract, tick, quote{ok,bid,ask,edgeSide})
   * ctx : { bookVega, vegaLimit, maxVega, posQty, maxPos, ivMinusRv, move (abs underlying move since last update), fast (bool: within fast window) }
   * returns { ok, bid, ask, shift, pulled, why }
   */
  function leanQuote(o, ctx = {}) {
    const q = o.quote; if (!q || !q.ok) return { ok: false, bid: null, ask: null, shift: 0, pulled: false, why: q ? q.why : "no quote" };
    const mult = o.mult || 1, tick = o.tick || 0.01, fair = o.mark, spread = (o.ask - o.bid) || 0;
    let edge = (q.edgeSide || 0) / mult;
    // 3. fast market: pull if the move since our last price is bigger than our edge
    const dUnit = Math.abs((o.delta || 0) / mult);
    if (ctx.move != null && dUnit > 0 && ctx.move * dUnit > edge) {
      return { ok: false, bid: null, ask: null, shift: 0, pulled: true, why: `pulled: underlying moved ${ctx.move.toFixed(2)} > edge ÷ delta (${(edge / dUnit).toFixed(2)})` };
    }
    if (ctx.fast) edge *= LEAN.fastEdgeMult;
    // 1. inventory lean (fraction of the spread; + = raise prices)
    const vegaFrac = ctx.vegaLimit ? clip((ctx.bookVega || 0) / ctx.vegaLimit, -1, 1) : 0;
    const share = ctx.maxVega ? Math.abs(o.vega || 0) / ctx.maxVega : 1;
    const posFrac = ctx.maxPos ? clip((ctx.posQty || 0) / ctx.maxPos, -1, 1) : 0;
    const inv = -LEAN.invSkew * vegaFrac * share - LEAN.posSkew * 0.5 * posFrac;
    // 2. volatility lean
    const vol = ctx.ivMinusRv == null ? 0 : -clip(ctx.ivMinusRv / 0.10 * LEAN.volPerTenPts, -LEAN.volCap, LEAN.volCap);
    const shift = (inv + vol) * spread;
    let bid = q.bid != null ? Math.min(down(q.bid + shift, tick), down(fair - edge, tick)) : null;
    let ask = q.ask != null ? Math.max(up(q.ask + shift, tick), up(fair + edge, tick)) : null;
    if (bid != null && (bid <= 0 || (o.ask != null && bid >= o.ask))) bid = null;
    if (ask != null && o.bid != null && ask <= o.bid) ask = null;
    const parts = [];
    if (Math.abs(inv) > 1e-6) parts.push(`inventory ${inv > 0 ? "+" : "−"}${(Math.abs(inv * spread) * mult).toFixed(2)}`);
    if (Math.abs(vol) > 1e-6) parts.push(`IV−RV ${vol > 0 ? "+" : "−"}${(Math.abs(vol * spread) * mult).toFixed(2)}`);
    if (ctx.fast) parts.push("fast market: double edge");
    return { ok: bid != null || ask != null, bid: bid != null ? +bid.toFixed(8) : null, ask: ask != null ? +ask.toFixed(8) : null,
      shift: shift * mult, pulled: false, why: parts.length ? `${q.why}; lean ${parts.join(", ")}` : q.why };
  }
  return { leanQuote, LEAN };
});
