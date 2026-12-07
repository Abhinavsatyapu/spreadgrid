const { black76 } = require("../omm");
// mock chain builder: market quotes around Black-76 fair with a chosen spread
function chain({ sym, linear, S, iv, spreadFrac, now }) {
  const exps = [3, 10, 24].map((d) => now + d * 86400e3), options = [], metaO = {};
  const code = (ms) => { const d = new Date(ms); return `${d.getUTCDate()}${["JAN","FEB","MAR","APR","MAY","JUN","JUL","AUG","SEP","OCT","NOV","DEC"][d.getUTCMonth()]}${String(d.getUTCFullYear()).slice(2)}`; };
  for (const e of exps) {
    const exp8 = Date.UTC(new Date(e).getUTCFullYear(), new Date(e).getUTCMonth(), new Date(e).getUTCDate(), 8);
    for (let k = -6; k <= 6; k++) for (const call of [true, false]) {
      const K = Math.round(S * (1 + k * 0.025)), T = (exp8 - now) / (365 * 86400e3), fair = black76(S, K, T, iv, call).price;
      const name = `${linear ? sym + "_USDC" : sym}-${code(exp8)}-${K}-${call ? "C" : "P"}`;
      const native = linear ? 1 : 1 / S, spr = Math.max(fair * spreadFrac, linear ? 0.02 : S * 0.0001);
      options.push({ instrument_name: name, mark_price: fair * native, bid_price: (fair - spr / 2) * native, ask_price: (fair + spr / 2) * native,
                     mark_iv: iv * 100, underlying_price: S, open_interest: 10 });
      metaO[name] = { contract_size: 1, tick_size: linear ? 0.01 : 0.0001, tick_size_steps: linear ? [] : [{ above_price: 0.005, tick_size: 0.0005 }], maker_commission: 0.0003 };
    }
  }
  const perp = linear ? `${sym}_USDC-PERPETUAL` : `${sym}-PERPETUAL`;
  return { options, index: S, rv: { h1: iv * 0.9, h24: iv * 0.9 },
           futures: [{ instrument_name: perp, mark_price: S * 1.0002, bid_price: S, ask_price: S * 1.0004, funding_8h: 0.0001 }],
           metaO, metaF: { [perp]: { contract_size: linear ? 0.1 : 10, min_trade_amount: linear ? 0.1 : 10 } } };
}


module.exports = { chain };
