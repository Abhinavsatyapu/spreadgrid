// Full-history backtest for the Pullback-Squeeze Weekly Long.
// Writes backtest/pullback-squeeze.json. The page reads that file.
//   node backtest/pullback-run.js
const path = require("path");
const fs = require("fs");
const { loadSeries, cashSessionComplete } = require("../pullback-data");
const { marketPhase } = require("../market-clock");
const {
  UNIVERSE, RULES, CAPITAL, SIZE, COST, STOP, MAXPOS, BENCHMARKS,
  runBacktest, prepareSymbol,
} = require("../pullback-squeeze");

async function main() {
  const phase = marketPhase();
  const sessionComplete = cashSessionComplete();
  console.log(`NY ${phase.date} ${phase.label} session ${sessionComplete ? "complete" : "still open"}`);
  const book = await loadSeries({ mode: "full", log: (m) => console.log(m) });
  if (!book.symbols.QQQ?.length) throw new Error("QQQ history is required for the regime split and did not download.");
  const bt = runBacktest(book.symbols, { today: phase.date, sessionComplete });
  const coverage = {};
  let earliest = null, before2010 = 0;
  for (const sym of UNIVERSE) {
    const bars = book.symbols[sym];
    if (!bars?.length) { coverage[sym] = null; continue; }
    coverage[sym] = { first: bars[0].date, last: bars[bars.length - 1].date, bars: bars.length };
    if (!earliest || bars[0].date < earliest) earliest = bars[0].date;
    if (bars[0].date <= "2010-01-04") before2010++;
  }
  const qqq = book.symbols.QQQ;
  const qPrep = prepareSymbol(qqq);
  const qLast = qqq[qqq.length - 1];
  const result = {
    generatedAt: new Date().toISOString(),
    source: "Yahoo Finance chart API, daily bars, period1=0, split- and dividend-adjusted open/high/low/close.",
    asOf: phase.date,
    sessionComplete,
    partialSession: sessionComplete ? null : phase.date,
    parameters: { size: SIZE, costPerSide: COST, stop: STOP, maxPositions: MAXPOS, capital: CAPITAL, benchmarks: BENCHMARKS },
    rules: RULES,
    universe: UNIVERSE,
    coverage,
    earliestBar: earliest,
    namesWithHistoryBy2010: before2010,
    names: Object.keys(book.symbols).length,
    downloadErrors: book.errors,
    qqq: { date: qLast.date, close: qLast.c, sma50: qPrep.sma50.get(qLast.date) ?? null },
    signals: bt.signals,
    weeks: bt.weeks,
    summary: bt.summary,
    trades: bt.trades,
    caveats: [
      "Survivorship: the universe is today's cohort lists plus the extra names in the research file. Delisted names are absent, so a long history is biased toward survivors.",
      "LEAN, call/put days and option walls are not in Yahoo prices. The VC3 squeeze and the strong close are price proxies for that portal read, not the portal fields themselves.",
      "One rule set, run once on the history it was inspected against. Costs are 5bp per side of the $15,000 with no extra spread or borrow.",
      "Prices are split- and dividend-adjusted. A 6% stop is 6% under the adjusted entry open on this series.",
      "Percent, max drawdown and Sharpe use $120,000, the most the book deploys (8 × $15,000). Sharpe puts $0 on business days with no exit and annualizes by √252. Drawdown walks the trades in exit-week order. P&L is booked on the trade week's last session, including stops.",
      sessionComplete
        ? `The cash session on ${phase.date} was finished, so that session is eligible to close a week.`
        : `The cash session on ${phase.date} was still open, so that session is not allowed to finish a week. It is not an exit and not a Friday read in this file.`,
    ],
  };
  const out = path.join(__dirname, "pullback-squeeze.json");
  fs.writeFileSync(out, JSON.stringify(result));
  const o = bt.summary.overall;
  console.log(`trades ${o.trades} pnl ${o.totalPnl?.toFixed?.(2)} return ${o.totalReturn} sharpe ${o.sharpe} dd ${o.maxDrawdown} stopped ${o.stoppedPct}`);
  console.log(`window ${o.first} → ${o.last}  names ${result.names}  earliest ${earliest}  history by 2010: ${before2010}`);
  console.log(`wrote ${out}`);
}

main().catch((e) => { console.error(e); process.exit(1); });
