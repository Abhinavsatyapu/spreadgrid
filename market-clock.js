// US/Eastern session clock. No Alpaca key. Weekends closed. Holidays are not listed.
function nyParts(now = Date.now()) {
  const fmt = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York", hourCycle: "h23",
    weekday: "short", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit",
  });
  const bag = {};
  for (const p of fmt.formatToParts(new Date(now))) bag[p.type] = p.value;
  const hh = parseInt(bag.hour, 10);
  const mm = parseInt(bag.minute, 10);
  return {
    weekday: bag.weekday, date: `${bag.year}-${bag.month}-${bag.day}`,
    minutes: hh * 60 + mm, hour: hh, minute: mm,
    label: `${bag.hour}:${bag.minute}`,
  };
}
function istLabel(now = Date.now()) {
  return new Date(now).toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
}
function nyLabel(now = Date.now()) {
  return new Date(now).toLocaleTimeString("en-GB", { timeZone: "America/New_York", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
}

/** New grids may open before the close window. Closing and flatten are reduce-only. */
function canStartNewBooks(phase) {
  return phase === "preopen" || phase === "warmup" || phase === "open";
}

/** preopen | warmup | open | closing | flatten | afterclose | closed */
function marketPhase(now = Date.now()) {
  const p = nyParts(now);
  if (p.weekday === "Sat" || p.weekday === "Sun") return { phase: "closed", ...p, minsToClose: null };
  const m = p.minutes;
  const open = 9 * 60 + 30, close = 16 * 60;
  if (m >= 9 * 60 + 15 && m < open) return { phase: "preopen", ...p, minsToClose: close - m };
  if (m >= open && m < open + 5) return { phase: "warmup", ...p, minsToClose: close - m };
  if (m >= open + 5 && m < 15 * 60 + 15) return { phase: "open", ...p, minsToClose: close - m };
  if (m >= 15 * 60 + 15 && m < 15 * 60 + 55) return { phase: "closing", ...p, minsToClose: close - m };
  if (m >= 15 * 60 + 55 && m < close) return { phase: "flatten", ...p, minsToClose: close - m };
  if (m >= close && m < close + 40) return { phase: "afterclose", ...p, minsToClose: 0 };
  return { phase: "closed", ...p, minsToClose: null };
}

module.exports = { nyParts, marketPhase, nyLabel, istLabel, canStartNewBooks };
