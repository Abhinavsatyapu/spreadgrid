// ============================================================
//  FILL MODEL  —  fill-model.js
//  One fill model for the keyless paper broker and the grid backtest.
//
//  Stat Arb on `main` (spreadgrid/brokers/paper.py) simulates a broker:
//  slippage in bps against the order, a per-share commission with a minimum,
//  limit orders that fill only while still marketable, and optional partials.
//  This desk keeps that shape and adds the grid backtest rule: a resting limit
//  fills only when the bar trades THROUGH the limit by at least one tick.
//  Barely-through prints take a queue haircut (partial). Deep prints fill in full.
//  Commission defaults match Alpaca's regulatory fee (commission-free shares),
//  not IBKR's $0.005, because these grids are sized like commission-free US stocks.
// ============================================================

const COSTS = {
  slippageBps: 1,
  feeRate: 0.00003,
  commissionPerShare: 0,
  commissionMin: 0,
  queueFrac: 0.65,
  deepTicks: 3,
  tick: 0.01,
};

function feeFor(qty, px, costs) {
  const c = { ...COSTS, ...costs };
  return Math.max(c.commissionMin, qty * c.commissionPerShare) + px * qty * c.feeRate;
}

/**
 * @param order { side, type, price, remaining }
 * @param bar [ts, o, h, l, c, v]  (ts ignored)
 * @returns null or { qty, price, fee, taker, partial }
 */
function tryFill(order, bar, costs = {}) {
  const c = { ...COSTS, ...costs };
  const tick = c.tick;
  const hi = bar[2], lo = bar[3], close = bar[4];
  if (!(close > 0)) return null;
  const rem = order.remaining ?? order.qty;
  if (!(rem > 0)) return null;
  if (order.type === "market") {
    const slip = close * c.slippageBps / 1e4;
    const px = order.side === "buy" ? close + slip : Math.max(tick, close - slip);
    const qty = rem;
    return { qty, price: +px.toFixed(4), fee: feeFor(qty, px, c), taker: true, partial: false };
  }
  const limit = order.price;
  const through = order.side === "buy" ? limit - lo : hi - limit;
  if (!(through >= tick - 1e-9)) return null;
  const deep = through >= c.deepTicks * tick - 1e-9;
  let qty = rem;
  if (!deep && qty > 1) qty = Math.max(1, Math.floor(qty * c.queueFrac));
  const px = limit;
  return { qty, price: px, fee: feeFor(qty, px, c), taker: false, partial: qty < rem - 1e-9 };
}

module.exports = { COSTS, tryFill, feeFor };
