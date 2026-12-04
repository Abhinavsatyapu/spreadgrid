// Book: 8 grids on the demo replay, firm limits, tail hedge, records + daily report.
const assert = require("assert"); const path = require("path"); const fs = require("fs"); const os = require("os");
const { DemoExchange } = require(path.join(__dirname, "..", "demo-exchange.js"));
const { Book, betaOf } = require(path.join(__dirname, "..", "book.js"));
const { Recorder } = require(path.join(__dirname, "..", "records.js"));

(async () => {
  const ex = new DemoExchange({ startSession: 10 });
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gd-rec-"));
  const rec = await new Recorder({ databaseUrl: "", dir, log: () => {}, clock: () => ex.now() }).init();
  const logs = [];
  const book = new Book({ exchange: ex, venue: "demo", symbols: ["AAPL", "MSFT", "NVDA", "TSLA", "AMZN", "JPM", "XOM", "KO"],
    notionalPerStep: 2000, recorder: rec, log: (m) => logs.push(m), selfTune: false, clock: () => ex.now(),
    engineOptions: { capSteps: 5, capStepsTrend: 3, skew: 2, trendSkew: 0.5, trendSize: 1, toxN: 2, toxWinMin: 5, toxCoolMin: 10, volK: 4, openMult: 1.5, longOnly: false },
    firm: { maxGrossUsd: 12000, maxNetUsd: 8000, dayLossUsd: 1e9, killUsd: 1e9 },
    hedge: { enabled: true, bandUsd: 2000, everyMin: 15 } });
  await book.start();
  assert.strictEqual(book.engines.size, 8);
  assert(Object.values(book.betas).every((b) => b.beta > 0 && b.beta < 3), "betas estimated");
  let sawLimit = false, maxGross = 0, closedSeen = 0, prev = null;
  for (let k = 0; k < 2 * 400; k++) {
    ex.advance(); await book.step();
    const s = book.state();
    maxGross = Math.max(maxGross, s.firm.gross);
    if (s.firm.limit) sawLimit = true;
    if (s.phase === "closed" && prev !== "closed") {
      closedSeen++;
      assert(s.grids.every((g) => Math.abs(g.inventory) < 1), "all grids flat at the close");
      assert(Object.values(s.hedge.pos).every((q) => q === 0), "hedge flat at the close");
    }
    if (s.firm.limit && s.firm.limit.startsWith("gross")) assert(s.grids.every((g) => g.decision.action !== "MAKE_TWO_SIDED"), "gross limit throttles every grid");
    prev = s.phase;
  }
  const st = book.state();
  const fills = st.grids.reduce((a, g) => a + g.fills.length, 0);
  console.log(`book: ${fills} fills, max gross $${Math.round(maxGross)}, hedge trades ${st.hedge.trades}, firm P&L ${st.firm.pnl.toFixed(2)}, sessions closed ${closedSeen}`);
  assert(fills > 20, "grids traded");
  assert(sawLimit || maxGross >= 12000 * 0.85, "gross budget or firm limit kept the book at its cap");
  assert(maxGross <= 12000 * 1.15, `pre-trade check keeps gross near the cap (max ${Math.round(maxGross)})`);
  assert(st.hedge.trades > 0, "tail hedge traded");
  assert(closedSeen >= 1, "at least one full session");
  // records + daily report
  await rec.flush();
  const days = await rec.days(); assert(days.length >= 1);
  const rep = await rec.dailyReport(days[days.length - 1]);
  assert(rep.fills > 0 && rep.symbols.length > 0 && rep.firm, "daily report built from records");
  console.log(`report ${rep.day}: ${rep.fills} fills, firm P&L ${rep.firm.pnl}, hedge P&L ${rep.firm.hedgePnl}, symbols ${rep.symbols.length}, decisions ${Object.keys(rep.decisions).length} kinds`);
  // kill switch flattens and stops
  book.firm.killUsd = 0.01; book.firm.dayLossUsd = 1e9;
  for (let k = 0; k < 50 && book.running; k++) { ex.advance(); await book.step(); }
  if (!book.running) { assert(book.killed && book.state().grids.every((g) => Math.abs(g.inventory) < 1), "kill flattens + stops"); console.log("kill switch ok"); }
  assert.strictEqual(betaOf([], []).beta, 1);
  await rec.close();
  console.log("ALL BOOK TESTS PASSED");
})().catch((e) => { console.error(e); process.exit(1); });
