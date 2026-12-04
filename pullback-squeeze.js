// Pullback-Squeeze Weekly Long.
// Friday close read, long book only. Price proxies for the portal's option-flow
// fields (LEAN, call/put days, walls), which are not in the daily tape.
// Universe: s3 cohort baskets plus the extra names from the s4 research list.
// SPY, QQQ and IWM are downloaded for the calendar and the QQQ regime, never traded.

const COHORTS = {
  Cybersecurity: ["CRWD", "ZS", "PANW", "NET", "FTNT", "OKTA"],
  Quantum: ["IONQ", "RGTI", "QBTS"],
  "Processors ex-AI": ["AMD", "INTC", "QCOM", "ARM"],
  "Space & Satellite": ["RKLB", "ASTS", "LUNR"],
  "Adv. Nuclear": ["OKLO", "SMR", "NNE"],
  "AI Cloud & DC": ["CRWV", "NBIS", "ORCL", "CORZ"],
  "Memory & Storage": ["MU", "WDC", "STX", "SNDK"],
  Optical: ["COHR", "LITE", "CIEN"],
  "Semi Equipment": ["AMAT", "LRCX", "KLAC"],
  "US Banks": ["JPM", "BAC", "C", "WFC"],
  "AI Networking": ["AVGO", "MRVL", "ANET", "CRDO"],
  Uranium: ["CCJ", "UEC", "NXE"],
  "App Software": ["CRM", "NOW", "ADBE", "WDAY"],
  "Digital Lending": ["SOFI", "AFRM", "UPST"],
  "Crypto Trading": ["COIN", "HOOD"],
  "Bitcoin-linked/DAT": ["MSTR", "MARA", "RIOT"],
  "Power Generation": ["GEV", "VRT", "ETN"],
  "Large-Cap Pharma": ["LLY", "MRK", "PFE", "ABBV"],
};

const EXTRA = ["NVDA", "MSFT", "META", "AMZN", "AAPL", "TSLA", "PLTR", "GOOGL",
  "DELL", "SMCI", "NFLX", "UBER", "SNOW", "MDB", "SHOP", "TEAM", "LLY", "TSM", "ADBE",
  "QQQ", "SPY", "IWM"];

const BENCHMARKS = ["SPY", "QQQ", "IWM"];
const EXCLUDE = new Set(BENCHMARKS);
const UNIVERSE = [...new Set([...Object.values(COHORTS).flat(), ...EXTRA])].sort();

const SIZE = 15_000;
const COST = 0.0005; // 5 bp per side
const STOP = 0.06;
const MAXPOS = 8;
// Most the book can have on at once: 8 positions × $15k. Percent, drawdown and
// Sharpe use this as the capital base (the research helper used a larger firm
// capital shared with other books).
const CAPITAL = MAXPOS * SIZE;

const RULES = {
  name: "Pullback-Squeeze Weekly Long",
  evaluated: "At the Friday close, per stock. The read uses the last session of the week when Friday is a holiday.",
  excluded: "SPY, QQQ and IWM are never bought. QQQ's 50-day average is the regime tag only.",
  checks: [
    { id: "trend", label: "Long-term uptrend", rule: "50-day average is above the 200-day average." },
    { id: "pullback", label: "Short-term pullback", rule: "20-day average is below the 50-day average." },
    { id: "vc3", label: "VC3 squeeze", rule: "This week's (high − low) / close is narrower than each of the prior two weeks." },
    { id: "close", label: "Strong close", rule: "The week's close sits in the top 30% of that week's high–low range." },
  ],
  entry: "Next week's first session open, normally Monday. $15,000 a name. At most 8 names. If more qualify, 8 are spread evenly across the alphabetical list.",
  exit: "A 6% stop checked against each session's low. If the open gaps through the stop, the fill is the open (the lesser of the stop and the open). Otherwise the position is sold at that week's closing print.",
  costs: "5 basis points per side of the $15,000, charged on every trade ($15 round trip).",
  regime: "Each trade is tagged by whether QQQ's close that signal Friday was below its own 50-day average. The tag is not a filter.",
  proxies: "LEAN, call/put days and the option walls are not in this data. The squeeze and the strong close are price proxies for that portal read.",
  survivorship: "The list is today's cohort baskets plus the extra names from the research file. Stocks that disappeared before today are missing.",
  capitalNote: "Percent return, max drawdown and Sharpe use $120,000, the most this book deploys. Sharpe is business-day P&L divided by that capital, with $0 on sessions that have no exit, annualized by √252. P&L is booked on the trade week's last session, including stops.",
};

function weekEndingFriday(ymd) {
  const [y, m, d] = ymd.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  const add = (5 - dt.getUTCDay() + 7) % 7; // Saturday rolls to the next Friday
  dt.setUTCDate(dt.getUTCDate() + add);
  return dt.toISOString().slice(0, 10);
}

function previousWeekday(ymd) {
  const [y, m, d] = ymd.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  do { dt.setUTCDate(dt.getUTCDate() - 1); } while (dt.getUTCDay() === 0 || dt.getUTCDay() === 6);
  return dt.toISOString().slice(0, 10);
}

function buildWeeks(dates) {
  const map = new Map();
  for (const date of dates) {
    const friday = weekEndingFriday(date);
    if (!map.has(friday)) map.set(friday, []);
    map.get(friday).push(date);
  }
  return [...map.keys()].sort().map((friday) => ({ friday, dates: map.get(friday) }));
}

function weekComplete(week, today, sessionComplete) {
  if (!week) return false;
  return week.friday < today || (week.friday === today && !!sessionComplete);
}

function prepareSymbol(bars) {
  const byDate = new Map();
  const sma20 = new Map();
  const sma50 = new Map();
  const sma200 = new Map();
  let s20 = 0, s50 = 0, s200 = 0;
  for (let i = 0; i < bars.length; i++) {
    const c = bars[i].c;
    s20 += c; s50 += c; s200 += c;
    if (i >= 20) s20 -= bars[i - 20].c;
    if (i >= 50) s50 -= bars[i - 50].c;
    if (i >= 200) s200 -= bars[i - 200].c;
    byDate.set(bars[i].date, bars[i]);
    if (i >= 19) sma20.set(bars[i].date, s20 / 20);
    if (i >= 49) sma50.set(bars[i].date, s50 / 50);
    if (i >= 199) sma200.set(bars[i].date, s200 / 200);
  }
  return { byDate, sma20, sma50, sma200 };
}

function prepareAll(seriesMap) {
  const out = {};
  for (const sym of Object.keys(seriesMap)) out[sym] = prepareSymbol(seriesMap[sym] || []);
  return out;
}

function unionDates(seriesMap) {
  const set = new Set();
  for (const bars of Object.values(seriesMap)) for (const b of bars) set.add(b.date);
  return [...set].sort();
}

// Week ends follow SPY's sessions once SPY exists, and the longest series before that.
// A one-off print on a name that traded when the market did not cannot move Friday.
function marketDates(seriesMap) {
  const spy = seriesMap.SPY || [];
  const spy0 = spy[0]?.date || "9999-99-99";
  const set = new Set(spy.map((b) => b.date));
  let best = [];
  for (const bars of Object.values(seriesMap)) if ((bars?.length || 0) > best.length) best = bars;
  for (const b of best) if (b.date < spy0) set.add(b.date);
  if (!set.size) return unionDates(seriesMap);
  return [...set].sort();
}

function weekOhlc(prep, dates) {
  let o = null, h = -Infinity, l = Infinity, c = null, n = 0;
  for (const date of dates) {
    const b = prep.byDate.get(date);
    if (!b) continue;
    if (o == null) o = b.o;
    if (b.h > h) h = b.h;
    if (b.l < l) l = b.l;
    n++;
  }
  const last = prep.byDate.get(dates[dates.length - 1]);
  if (last) c = last.c;
  if (!n || c == null || !(c > 0) || !(h >= l)) return null;
  const range = (h - l) / c;
  const closePos = h === l ? null : (c - l) / (h - l);
  return { o, h, l, c, range, closePos };
}

function passes({ sma20, sma50, sma200, range, prevRanges, closePos }) {
  if (!(sma50 > sma200)) return false;
  if (!(sma20 < sma50)) return false;
  if (!(range >= 0) || prevRanges.length < 2) return false;
  if (!(range < prevRanges[0] && range < prevRanges[1])) return false;
  if (!(closePos >= 0.7)) return false;
  return true;
}

/** Indices of an even spread across the list. Matches np.linspace(0, n-1, k).astype(int). */
function spreadIndices(n, max = MAXPOS) {
  if (n <= max) return [...Array(n).keys()];
  const idx = [];
  for (let i = 0; i < max; i++) idx.push(Math.trunc((n - 1) * i / (max - 1)));
  return idx;
}

function settleLong(entry, days, { size = SIZE, cost = COST, stopPct = STOP } = {}) {
  if (!(entry > 0)) return null;
  const stop = entry * (1 - stopPct);
  let exit = null, why = null, exitDate = null, exitOpen = null;
  for (const b of days) {
    if (!b || !(b.l > 0) || !(b.o > 0)) continue;
    if (b.l <= stop) {
      exit = Math.min(stop, b.o);
      exitOpen = b.o;
      why = "stop";
      exitDate = b.date;
      break;
    }
  }
  if (exit == null) {
    const last = [...days].reverse().find((b) => b && b.c > 0);
    if (!last) return null;
    exit = last.c;
    why = "week_close";
    exitDate = last.date;
    exitOpen = last.o;
  }
  if (!(exit > 0)) return null;
  const pnl = Math.round((size * (exit / entry - 1) - cost * 2 * size) * 100) / 100;
  return { entry, exit, stop, why, exitDate, exitOpen, pnl };
}

function signalRows(preps, weeks, k) {
  const cur = weeks[k], p1 = weeks[k - 1], p2 = weeks[k - 2];
  const asOf = cur.dates[cur.dates.length - 1];
  const qqq = preps.QQQ;
  const qBar = qqq?.byDate.get(asOf);
  const qSma = qqq?.sma50.get(asOf);
  const regime = qBar && qSma != null ? (qBar.c < qSma ? "below" : "above") : null;
  const qualifiers = [];
  for (const sym of UNIVERSE) {
    if (EXCLUDE.has(sym)) continue;
    const prep = preps[sym];
    if (!prep) continue;
    const sma20 = prep.sma20.get(asOf);
    const sma50 = prep.sma50.get(asOf);
    const sma200 = prep.sma200.get(asOf);
    const w = weekOhlc(prep, cur.dates);
    const w1 = weekOhlc(prep, p1.dates);
    const w2 = weekOhlc(prep, p2.dates);
    if (!w || !w1 || !w2) continue;
    const row = {
      sym,
      sma20, sma50, sma200,
      trend: sma50 > sma200,
      pullback: sma20 < sma50,
      range: w.range,
      priorRanges: [w1.range, w2.range],
      vc3: w.range < w1.range && w.range < w2.range,
      closePos: w.closePos,
      strongClose: w.closePos >= 0.7,
      weekClose: w.c,
      weekHigh: w.h,
      weekLow: w.l,
    };
    if (!passes({ sma20, sma50, sma200, range: w.range, prevRanges: row.priorRanges, closePos: w.closePos })) continue;
    qualifiers.push(row);
  }
  const picked = new Set(spreadIndices(qualifiers.length));
  qualifiers.forEach((row, i) => { row.selected = picked.has(i); });
  return { asOf, friday: cur.friday, regime, qqqClose: qBar ? qBar.c : null, qqqSma50: qSma ?? null, qualifiers };
}

function runBacktest(seriesMap, { today, sessionComplete = true, size = SIZE, cost = COST, capital = CAPITAL } = {}) {
  const dates = marketDates(seriesMap);
  if (!today) today = dates[dates.length - 1] || "1970-01-01";
  const weeks = buildWeeks(dates);
  const preps = prepareAll(seriesMap);
  const trades = [];
  let signals = 0;
  for (let k = 2; k < weeks.length - 1; k++) {
    const signalWeek = weeks[k];
    const tradeWeek = weeks[k + 1];
    if (!weekComplete(signalWeek, today, sessionComplete)) continue;
    if (!weekComplete(tradeWeek, today, sessionComplete)) continue;
    const read = signalRows(preps, weeks, k);
    const chosen = read.qualifiers.filter((q) => q.selected);
    if (!chosen.length) continue;
    signals++;
    const entryDate = tradeWeek.dates[0];
    const accountDate = tradeWeek.dates[tradeWeek.dates.length - 1];
    for (const q of chosen) {
      const prep = preps[q.sym];
      const entryBar = prep.byDate.get(entryDate);
      if (!entryBar || !(entryBar.o > 0)) continue;
      const days = tradeWeek.dates.map((d) => prep.byDate.get(d)).filter(Boolean);
      const settled = settleLong(entryBar.o, days, { size, cost });
      if (!settled) continue;
      trades.push({
        date: accountDate,
        exitDate: settled.exitDate,
        signal: read.asOf,
        signalFriday: read.friday,
        entryDate,
        sym: q.sym,
        side: "long",
        entry: round4(settled.entry),
        exit: round4(settled.exit),
        stop: round4(settled.stop),
        why: settled.why,
        pnl: settled.pnl,
        regime: read.regime,
      });
    }
  }
  return { trades, signals, weeks: weeks.length, capital, summary: summarize(trades, capital) };
}

function round4(x) { return Math.round(x * 10000) / 10000; }

function businessDays(start, end) {
  if (!start || !end || start > end) return [];
  const out = [];
  const [ys, ms, ds] = start.split("-").map(Number);
  const dt = new Date(Date.UTC(ys, ms - 1, ds));
  const last = end;
  while (true) {
    const ymd = dt.toISOString().slice(0, 10);
    const wd = dt.getUTCDay();
    if (wd !== 0 && wd !== 6) out.push(ymd);
    if (ymd >= last) break;
    dt.setUTCDate(dt.getUTCDate() + 1);
  }
  return out;
}

function sampleStd(xs) {
  const n = xs.length;
  if (n < 2) return 0;
  const mean = xs.reduce((a, b) => a + b, 0) / n;
  const v = xs.reduce((a, b) => a + (b - mean) ** 2, 0) / (n - 1);
  return Math.sqrt(v);
}

function metricsOf(trades, capital = CAPITAL) {
  const t = trades.slice().sort((a, b) => a.date < b.date ? -1 : a.date > b.date ? 1 : 0);
  const n = t.length;
  if (!n) return { trades: 0, winRate: null, avgWin: null, avgLoss: null, profitFactor: null, expectancy: null, totalPnl: 0, totalReturn: null, maxDrawdown: null, sharpe: null, stoppedPct: null, first: null, last: null, tradingDays: 0 };
  const wins = t.filter((x) => x.pnl > 0);
  const losses = t.filter((x) => x.pnl <= 0);
  const winSum = wins.reduce((a, x) => a + x.pnl, 0);
  const lossSum = losses.reduce((a, x) => a + x.pnl, 0);
  let equity = capital, peak = capital, maxDd = 0;
  for (const x of t) {
    equity += x.pnl;
    if (equity > peak) peak = equity;
    const dd = (equity - peak) / peak;
    if (dd < maxDd) maxDd = dd;
  }
  const byDate = new Map();
  for (const x of t) byDate.set(x.date, (byDate.get(x.date) || 0) + x.pnl);
  const days = businessDays(t[0].date, t[t.length - 1].date);
  const rets = days.map((d) => (byDate.get(d) || 0) / capital);
  const mean = rets.reduce((a, b) => a + b, 0) / rets.length;
  const sd = sampleStd(rets);
  const sharpe = sd > 0 ? mean / sd * Math.sqrt(252) : null;
  const stops = t.filter((x) => x.why === "stop").length;
  return {
    trades: n,
    winRate: wins.length / n,
    avgWin: wins.length ? winSum / wins.length : 0,
    avgLoss: losses.length ? lossSum / losses.length : 0,
    profitFactor: lossSum < 0 ? winSum / -lossSum : null,
    expectancy: t.reduce((a, x) => a + x.pnl, 0) / n,
    totalPnl: t.reduce((a, x) => a + x.pnl, 0),
    totalReturn: t.reduce((a, x) => a + x.pnl, 0) / capital,
    maxDrawdown: maxDd,
    sharpe,
    stoppedPct: stops / n,
    first: t[0].date,
    last: t[t.length - 1].date,
    tradingDays: days.length,
  };
}

function equityCurve(trades, capital = CAPITAL) {
  const t = trades.slice().sort((a, b) => a.date < b.date ? -1 : a.date > b.date ? 1 : 0);
  const byDate = new Map();
  for (const x of t) byDate.set(x.date, (byDate.get(x.date) || 0) + x.pnl);
  let cum = 0, peak = capital;
  const points = [];
  for (const date of byDate.keys()) {
    cum += byDate.get(date);
    const equity = capital + cum;
    if (equity > peak) peak = equity;
    points.push({ date, equity: round2(equity), cumPnl: round2(cum), drawdown: peak > 0 ? (equity - peak) / peak : 0 });
  }
  return points;
}

function round2(x) { return Math.round(x * 100) / 100; }

function summarize(trades, capital = CAPITAL) {
  const byYear = [];
  const years = [...new Set(trades.map((t) => t.date.slice(0, 4)))].sort();
  for (const year of years) byYear.push({ year, ...metricsOf(trades.filter((t) => t.date.startsWith(year)), capital) });
  const regimeOf = (rows) => ({
    below: metricsOf(rows.filter((t) => t.regime === "below"), capital),
    above: metricsOf(rows.filter((t) => t.regime === "above"), capital),
    unknown: rows.filter((t) => t.regime !== "below" && t.regime !== "above").length,
  });
  const regime = regimeOf(trades);
  const from2023 = trades.filter((t) => t.date >= "2023-01-01");
  return {
    overall: metricsOf(trades, capital), byYear, regime,
    since2023: { overall: metricsOf(from2023, capital), regime: regimeOf(from2023) },
    equity: equityCurve(trades, capital), capital,
  };
}

function latestRead(seriesMap, { today, sessionComplete = false, size = SIZE } = {}) {
  const dates = marketDates(seriesMap);
  const weeks = buildWeeks(dates);
  const done = weeks.filter((w) => weekComplete(w, today, sessionComplete));
  if (done.length < 3) return { ready: false, reason: "Not enough completed weeks yet.", today, sessionComplete };
  const signal = done[done.length - 1];
  const k = weeks.findIndex((w) => w.friday === signal.friday);
  if (k < 2) return { ready: false, reason: "The latest week does not have two prior weeks.", today, sessionComplete };
  const preps = prepareAll(seriesMap);
  const read = signalRows(preps, weeks, k);
  const next = weeks[k + 1] || null;
  const nextComplete = next ? weekComplete(next, today, sessionComplete) : false;
  let phase = "awaiting-entry";
  if (next && !nextComplete) phase = "in-trade";
  else if (next && nextComplete) phase = "trade-complete";

  const names = read.qualifiers.map((q) => {
    const prep = preps[q.sym];
    let entry = null, entryDate = null, status = "pending", exit = null, exitDate = null, why = null, pnl = null, stop = null;
    if (next) {
      entryDate = next.dates[0];
      const entryBar = prep.byDate.get(entryDate);
      if (!(entryBar && entryBar.o > 0)) {
        status = "skipped";
      } else if (entryBar && entryBar.o > 0) {
        entry = entryBar.o;
        const days = next.dates.map((d) => prep.byDate.get(d)).filter(Boolean);
        const settled = settleLong(entry, days, { size });
        // settleLong always finds an exit if any day has a close. For an in-progress
        // week, a week_close fill is only real once the week is complete.
        if (settled && settled.why === "stop") {
          status = "stopped";
          exit = settled.exit; exitDate = settled.exitDate; why = "stop"; pnl = settled.pnl; stop = settled.stop;
        } else if (nextComplete && settled) {
          status = "closed";
          exit = settled.exit; exitDate = settled.exitDate; why = settled.why; pnl = settled.pnl; stop = settled.stop;
        } else if (entry) {
          status = "open";
          stop = entry * (1 - STOP);
          why = null;
        }
      }
    }
    let entryPlan = entry
      ? `Entered ${entryDate} open at ${entry.toFixed(2)} for $${size.toLocaleString("en-US")}.`
      : `Buy the next session open for $${size.toLocaleString("en-US")}.`;
    let stopPlan = stop
      ? `Stop ${stop.toFixed(2)}, 6% under the open. A gap through the stop fills at the open.`
      : "Stop is 6% under the entry open. A gap through it fills at the open.";
    let state = "Waiting for the entry open.";
    if (status === "skipped") {
      entryPlan = `No print on ${entryDate}, so this name is not entered.`;
      stopPlan = "No entry, so there is no stop.";
      state = "Skipped. The trade week opened without a print for this name.";
    }
    if (status === "open") state = "Open. Exit at this week's close unless the stop is hit.";
    if (status === "stopped") state = `Stopped ${exitDate} at ${exit.toFixed(2)}.`;
    if (status === "closed") state = `Closed ${exitDate} at ${exit.toFixed(2)} (${why === "stop" ? "stop" : "week close"}).`;
    return {
      sym: q.sym,
      selected: q.selected,
      sma20: round4(q.sma20), sma50: round4(q.sma50), sma200: round4(q.sma200),
      trend: q.trend, pullback: q.pullback, vc3: q.vc3, strongClose: q.strongClose,
      range: q.range, priorRanges: q.priorRanges, closePos: q.closePos,
      weekClose: round4(q.weekClose),
      entryDate, entry: entry != null ? round4(entry) : null,
      stop: stop != null ? round4(stop) : null,
      status, exit: exit != null ? round4(exit) : null, exitDate, why, pnl,
      entryPlan, stopPlan, state,
    };
  });
  const headline = phase === "awaiting-entry"
    ? `Friday ${read.asOf} read. Entry is the next session open.`
    : phase === "in-trade"
      ? `Book from the Friday ${read.asOf} read. It is in the trade and exits at the week's close unless the 6% stop hits.`
      : `Friday ${read.asOf} read has finished its week.`;
  return {
    ready: true,
    today, sessionComplete, phase, headline,
    signal: read.asOf,
    signalFriday: read.friday,
    regime: read.regime,
    qqqClose: read.qqqClose != null ? round4(read.qqqClose) : null,
    qqqSma50: read.qqqSma50 != null ? round4(read.qqqSma50) : null,
    scanned: UNIVERSE.length - EXCLUDE.size,
    qualified: names.length,
    selected: names.filter((n) => n.selected).length,
    names,
  };
}

module.exports = {
  COHORTS, EXTRA, BENCHMARKS, EXCLUDE, UNIVERSE, SIZE, COST, STOP, MAXPOS, CAPITAL, RULES,
  weekEndingFriday, previousWeekday, buildWeeks, weekComplete, marketDates, prepareSymbol, passes,
  spreadIndices, settleLong, runBacktest, metricsOf, summarize, latestRead, businessDays,
};
