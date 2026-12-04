// ============================================================
//  RULEBOOK  —  rulebook.js
//  The desk's final rules, one place. The server serves this to the dashboard (/api/rulebook), and the
//  engine, book and autopilot defaults are taken from it. Every rule carries the evidence it rests on.
//  Final walk-forward run: backtest/final_run.py (18 US stocks, 1-minute bars, Feb–Dec 2023;
//  all choices made on Feb–Jul, judged on Aug–Dec).
// ============================================================

// engine parameters (inventory-engine.js option names)
const ENGINE = {
  skew: 2, capSteps: 5, capStepsTrend: 3, unwind: true, stopSpacings: 6,
  trendSkew: 0.5, trendSize: 1.0, trendWiden: 0, trendGate: true,
  toxN: 2, toxWinMin: 5, toxCoolMin: 10,
  volK: 4, volCoolMin: 5,
  openMult: 1.5, openMin: 30,
  dayStop: 6,
  defend: false,
};

// autopilot selection
const SELECTION = { lookback: 60, minMarkoutBp: -0.25, minFills: 30, maxNames: 4, markoutMin: 5, gexFilter: false, earningsFilter: true };

// session timing (minutes)
const SESSION = { warmupMin: 5, reduceMin: 20, flattenMin: 5 };

// firm limits, as multiples of $ per order (the Launch form fills these in)
const FIRM = { grossSteps: 30, netSteps: 10, dayLossSteps: 0.5, killSteps: 1.0, hedgeBandSteps: 5, hedgeEveryMin: 30 };

const FINAL_RUN = {
  period: "Aug–Dec 2023 (out of sample), 18 US stocks, $2,000 per order",
  allNames: { pnl: -1255, sharpe: -1.34, maxDD: -2309 },
  system: { pnl: 493, sharpe: 1.02, winDays: 0.54, maxDD: -644, worstDay: -149, names: 4 },
  inSampleAfterWarmup: { pnl: -228, allNames: -2127 },
  stress: { touchFills: 464, twoCentsThrough: 133, feesX3: 54 },
  concentration: "TSLA contributed +$414 of the +$493",
};

// The rule list the dashboard shows. status: "active" (enforced), "info" (shown, not enforced), "off" (tested and rejected)
const RULES = [
  // ---------------- selection ----------------
  { id: "select", group: "Which stocks", status: "active", name: "Trade only names with a non-negative edge per fill",
    rule: `Every morning, replay each watch-list stock's last ${SELECTION.lookback} sessions with these rules and measure where the price was ${SELECTION.markoutMin} minutes after each fill. Run a grid only if that average is above ${SELECTION.minMarkoutBp} bp (at least ${SELECTION.minFills} fills), best first, up to ${SELECTION.maxNames} names.`,
    evidence: "Per-stock edge per fill persisted from Feb–Jul to Aug–Dec (rank correlation 0.80). Walk-forward: −$1,255 → +$493 Aug–Dec with 4 names; positive with every cap tested (+$212 to +$493)." },
  { id: "earnings", group: "Which stocks", status: "active", name: "No grid on an earnings reaction day",
    rule: "Skip a stock on the day it reacts to earnings: the report day if before the open, the next trading day if after the close.",
    evidence: "Desk practice; gap days are where forced exits happen. Not in the backtest data (no earnings calendar)." },
  { id: "gex", group: "Which stocks", status: "info", name: "Dealer gamma (GEX) shown, not used",
    rule: "Net call-minus-put gamma from the Alpaca option chain is shown for every stock. It removes names only if the GEX filter is switched on.",
    evidence: "Not backtestable: no historical open-interest data. Recorded live so it can be validated." },
  // ---------------- quoting ----------------
  { id: "spacing", group: "How it quotes", status: "active", name: "Spacing follows volatility, never below fees",
    rule: "Gap between orders scales with the stock's recent minute volatility, with a floor of 3× the round-trip fee.",
    evidence: "Base of every test." },
  { id: "skew", group: "How it quotes", status: "active", name: "Lean against inventory",
    rule: `Centre the grid on the last fill, shifted against the position (skew ${ENGINE.skew}): long → buy lower and sell sooner; short → the mirror.`,
    evidence: "Avellaneda–Stoikov reservation price; anchoring to the last fill stopped the grid chasing price." },
  { id: "trend", group: "How it quotes", status: "active", name: "Trend tilt and gate",
    rule: `In a downtrend buy less and sell more (mirror in an uptrend); no new orders against a strong trend; max inventory ${ENGINE.capSteps} orders, ${ENGINE.capStepsTrend} in a trend.`,
    evidence: "Part of the rule set that roughly halved losses in and out of sample." },
  { id: "open", group: "How it quotes", status: "active", name: "Wider at the open",
    rule: `No orders for the first ${SESSION.warmupMin} minutes; spacing ×${ENGINE.openMult} until ${ENGINE.openMin} minutes after the open.`,
    evidence: "The open is the most volatile window." },
  // ---------------- protection ----------------
  { id: "toxic", group: "Protection", status: "active", name: "Toxic-flow pause",
    rule: `${ENGINE.toxN} fills on the same side within ${ENGINE.toxWinMin} minutes → stop adding on that side for ${ENGINE.toxCoolMin} minutes.`,
    evidence: "Repeated one-sided fills signal informed flow (adverse selection)." },
  { id: "vol", group: "Protection", status: "active", name: "Volatility pause",
    rule: `A one-minute range above ${ENGINE.volK}σ → no new risk for ${ENGINE.volCoolMin} minutes.`, evidence: "Shock bars precede runs." },
  { id: "stop", group: "Protection", status: "active", name: "Stop-out and daily stop",
    rule: `Cut inventory in slices if it is ${ENGINE.stopSpacings} spacings under water; flatten a name for the day if its loss passes ${ENGINE.dayStop} spacings × size × cap.`,
    evidence: "Safety net; no measurable cost in tests." },
  { id: "close", group: "Protection", status: "active", name: "Flat every night",
    rule: `Reduce-only for the last ${SESSION.reduceMin} minutes; close anything left ${SESSION.flattenMin} minutes before the close.`,
    evidence: "No overnight gap risk." },
  // ---------------- firm ----------------
  { id: "gross", group: "Firm limits", status: "active", name: "Gross and net limits, checked before every order",
    rule: `Gross ≤ ${FIRM.grossSteps}× and beta-adjusted net ≤ ${FIRM.netSteps}× the order size; resting orders that add risk count as filled. At the limit, grids go reduce-only in that direction.`,
    evidence: "Pre-trade budget stopped the book overshooting its limit in tests." },
  { id: "loss", group: "Firm limits", status: "active", name: "Daily loss stop and kill switch",
    rule: `Day loss ${FIRM.dayLossSteps}× order size → flatten until the next session. Total loss ${FIRM.killSteps}× → flatten and stop.`, evidence: "Hard limits." },
  { id: "hedge", group: "Firm limits", status: "active", name: "Tail hedge only",
    rule: `Hedge beta-dollars beyond ±${FIRM.hedgeBandSteps}× order size with SPY (or SH), checked every ${FIRM.hedgeEveryMin} minutes.`,
    evidence: "A tight beta hedge erased the edge; a tail hedge was neutral and caps market risk." },
  // ---------------- rejected ----------------
  { id: "options", group: "Tested and rejected", status: "off", name: "Options overlays",
    rule: "No straddles, covered calls or trigger puts/calls.", evidence: "Straddles −$7.8k to −$9.2k, covered calls −$2.4k to −$4.5k (Aug–Dec); trigger hedge fired 3 times in 218 days." },
  { id: "core", group: "Tested and rejected", status: "off", name: "Starting the day with inventory",
    rule: "The grid starts flat.", evidence: "A directional bet: −$4.1k to −$8.2k Aug–Dec; the grid part did worse with a core." },
  { id: "trendoff", group: "Tested and rejected", status: "off", name: "Intraday trend switch-off",
    rule: "Not used.", evidence: "Fired on 91% of days; worse combined with selection." },
  { id: "forecast", group: "Tested and rejected", status: "off", name: "Pre-open 'choppy day' forecasts",
    rule: "Not used.", evidence: "No out-of-sample skill (rank correlation 0.006)." },
];

module.exports = { ENGINE, SELECTION, SESSION, FIRM, FINAL_RUN, RULES };
