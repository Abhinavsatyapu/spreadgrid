"""Live comparison of ALL stat-arb paper books as if they had started at the same moment as Live.

Why this exists: the shadow books (A, B, C, D, E) were switched on after Live. To put them on one clock, each
book that started later is REPLAYED on Live's recorded bars, with exactly the rules in config/statarb_shadow.json,
from Live's first decision bar (t0) up to the moment the book really started; from there its real forward
journal is used. Everything here is read-only: it opens the journals with mode=ro, never writes to them, and
caches the payload in memory and rebuilds it whenever a journal bar, trade or equity mark changes.

What the replay uses (all recorded, nothing invented):
  * Live's `bars` table: the bar-close prices of every symbol, the z / beta / spread of every pair that was a
    book at that bar, and the bond correlation. Live fills at these prices (+- slippage, + taker fee), so
    replaying Live's own rules on them reproduces Live's journal (see tests/test_statarb_compare.py).
  * Live's journal events: when scanner pairs were added / retired, the scanner stats at that time, the ML
    probability Live computed for its own entries (book B's gate), the half-life at entry.
  * book C (30m bars): the 30m bars of C's own journal; z / beta are recomputed with C's rule (Kalman W=280, L=140).
Approximations (listed in every book's `replay.approx`): decisions are taken at bar closes only (intrabar $ stops
and the daily-loss kill are checked at bar closes); book D's liquidity gate uses the CURRENT liquidity grade (no
liquidity history is recorded); a candidate Live did not trade has no recorded ML probability, so B falls back to
the plain rule for it (B's own configured fallback); time stops need the entry half-life, taken from Live's
entry or the scanner stats (time stops are >= 80 bars, so they cannot trigger inside the replay windows).
Positions still open at the handoff are settled at the last replayed bar (costs charged) and reported as `carried`,
because the real book started flat. If recorded bars are missing the gap is listed and the engine's own rule is
applied (no orders on a missing bar); if C lacks the history it needs, C starts later and says so.
"""
from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
NY = ZoneInfo("America/New_York")
UTC = timezone.utc
CFG_PATH = ROOT / "config/statarb_compare.json"
RANK_PATH = ROOT / "results/statarb_rank.json"
CACHE_PATH = ROOT / "state/statarb_compare.json"

APPROX_COMMON = ["bar-close decisions only (intrabar $ stops / daily-loss kill are checked at bar closes)",
                 "time stops cannot trigger inside the replay window (>= 80 bars)"]


# ------------------------------------------------------------------------------------------------ helpers
def _dt(s) -> datetime:
    d = datetime.fromisoformat(str(s).replace(" ", "T"))
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _iso(d: datetime) -> str:
    return d.astimezone(UTC).isoformat(timespec="seconds")


def _ist(d: datetime) -> str:
    return d.astimezone(timezone(timedelta(hours=5, minutes=30))).strftime("%b %d %H:%M IST")


def _ro(path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5, check_same_thread=False)


def _kv(c, k):
    r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return json.loads(r[0]) if r else None


def close_for_label(label_iso: str, minutes: int = 60) -> datetime:
    """Bar close time (UTC) for a bar label (= bar start)."""
    from .statarb_live import closes_on, label_of
    lab = _dt(label_iso).astimezone(NY)
    if minutes == 60:
        for c in closes_on(lab.date()):
            if label_of(c) == lab:
                return c.astimezone(UTC)
    return (lab + timedelta(minutes=minutes)).astimezone(UTC)


def expected_closes(t_from: datetime, t_to: datetime, minutes: int = 60) -> list[datetime]:
    from .statarb_live import closes30_on, closes_on
    out, d = [], t_from.astimezone(NY).date()
    while d <= t_to.astimezone(NY).date():
        out += [c.astimezone(UTC) for c in (closes_on(d) if minutes == 60 else closes30_on(d))
                if t_from <= c.astimezone(UTC) <= t_to]
        d += timedelta(days=1)
    return out


def load_cfg() -> dict:
    try:
        return json.load(open(CFG_PATH))
    except Exception:  # noqa: BLE001
        return {"capital": 12000.0, "min_sharpe_days": 5, "live_entries_changes": [], "live_entries_before": "all"}


# ------------------------------------------------------------------------------------------------ recorded Live data
class LiveData:
    """Everything the replay may use, read from Live's journal (+ rules / scanner stats)."""

    def __init__(self, rules: dict, cmp_cfg: dict, bars: list[dict], events: list[dict], liq: dict | None = None):
        self.rules, self.cfg = rules, cmp_cfg
        self.bars = bars                       # [{label, t (close, UTC), px, sig, bond}] ascending
        self.events = events                   # Live journal events (dict with ts, type, ...)
        self.liq = liq or {}                   # current per-pair liquidity grade (no history is recorded)
        self.core = {f"{p['a']}/{p['b']}" for p in rules["pairs"]}
        self.extra = {f"{p['a']}/{p['b']}" for p in rules.get("extra_pairs") or []} - self.core
        self.extra_hl: dict[tuple[str, str], float] = {}
        self.extra_filled = 0
        base = dict(rules.get("scanner_rule") or {k: rules["pairs"][0][k] for k in
                                                  ("beta", "L", "z_in", "z_out", "z_stop", "filt", "tk", "entry")})
        self.params = {f"{p['a']}/{p['b']}": {k: p[k] for k in base} for p in rules["pairs"]}
        self.default_p = base
        self._scan = sorted((e for e in events if e.get("type") == "scan"), key=lambda e: e["ts"])
        self._open = [e for e in events if e.get("type") == "open"]
        self._ml = [e for e in events if e.get("type") == "ml"]
        self._earn = None

    @staticmethod
    def from_journal(c, rules: dict, cmp_cfg: dict, liq: dict | None = None, t_max: datetime | None = None) -> "LiveData":
        """Recorded bars (and events) up to t_max only: later bars are never needed for a replay and the table grows."""
        bars = []
        lim = _iso(t_max + timedelta(hours=1)) if t_max else "9999"
        for ts, d in c.execute("SELECT ts, data FROM bars WHERE ts <= ? ORDER BY ts", (lim,)).fetchall():
            j = json.loads(d)
            if not j.get("sig"):
                continue
            bars.append(dict(label=ts, t=close_for_label(ts, 60), px=j.get("px") or {}, sig=j["sig"],
                             bond=j.get("bond_corr")))
        ev = []
        for _id, ts, d in c.execute("SELECT id, ts, data FROM trades WHERE data NOT LIKE '{\"type\": \"order\"%' "
                                    "AND data NOT LIKE '{\"type\": \"fill\"%' ORDER BY id").fetchall():
            try:
                j = json.loads(d)
            except ValueError:
                continue
            j["ts"], j["_id"] = j.get("ts") or ts, _id
            j.pop("features", None)
            if t_max is None or _dt(j["ts"]) <= t_max + timedelta(hours=1):
                ev.append(j)
        d = LiveData(rules, cmp_cfg, bars, ev, liq)
        d.fill_extra()
        return d

    def fill_extra(self, seed_csv: Path | None = None):
        """Signals for the extra pairs (book G) on bars recorded before Live started computing them: the same
        Kalman beta / z (and half-life) the engine uses, rebuilt from the research seed + Live's recorded prices."""
        if not self.extra or not self.bars:
            return
        need = [k for k in sorted(self.extra) if any(k not in b["sig"] for b in self.bars)]
        if not need:
            return
        import numpy as np
        import pandas as pd
        from . import statarb2 as S
        from .statarb_live import KEEP_BARS
        syms = sorted({s for k in need for s in k.split("/")})
        seed_csv = seed_csv or ROOT / "data/intraday/close_60m.csv.gz"
        first = self.bars[0]["label"]
        rows: list[tuple[str, dict]] = []
        try:
            df = pd.read_csv(seed_csv, index_col=0, parse_dates=True)
            df = df[[c for c in syms if c in df.columns]]
            for ts, r in df.iterrows():
                lab = ts.tz_convert("UTC").isoformat()
                if lab < first:
                    rows.append((lab, {c: r[c] for c in df.columns}))
        except Exception:  # noqa: BLE001  (no seed: only recorded bars)
            pass
        rows = rows[-KEEP_BARS:]
        n0 = len(rows)
        rows += [(b["label"], b["px"]) for b in self.bars]

        def ffill(a):
            last, gap = math.nan, 0
            for i in range(len(a)):
                if math.isfinite(a[i]):
                    last, gap = a[i], 0
                elif gap < 3:
                    a[i] = last
                    gap += 1
            return a
        arr = {s: ffill(np.array([float(px.get(s)) if isinstance(px.get(s), (int, float)) and px.get(s) > 0 else math.nan
                                  for _, px in rows], float)) for s in syms}
        p = self.default_p
        W = int(self.rules.get("beta_window", 140)) if p["beta"].startswith("ret") else S.BETA_W[p["beta"]]
        win = int(self.rules.get("half_life_window", 450))
        for k in need:
            a, b = k.split("/")
            x, y = np.log(arr[a]), np.log(arr[b])
            beta = S.BETA_FN[p["beta"]](x, y, W)
            z = S.zscore(x, y, beta, int(p["L"]))
            for i, bar in enumerate(self.bars):
                j = n0 + i
                if k in bar["sig"] or not (math.isfinite(z[j]) and math.isfinite(beta[j])):
                    continue
                bar["sig"][k] = [float(z[j]), float(beta[j]), float(x[j] - beta[j] * y[j])]
                self.extra_filled += 1
                if j + 1 >= win:
                    try:
                        self.extra_hl[(k, _iso(bar["t"]))] = float(S.half_life(x[j + 1 - win:j + 1] - beta[j] * y[j + 1 - win:j + 1]))
                    except Exception:  # noqa: BLE001
                        pass

    # ---- per-pair facts at a time
    def params_for(self, key: str) -> dict:
        return self.params.get(key) or self.default_p

    def status(self, key: str, t: datetime) -> str:
        if key in self.core:
            return "core"
        st = "extra" if key in self.extra else "active"
        for e in self._scan:
            if e.get("key") == key and _dt(e["ts"]) <= t:
                st = ("extra" if key in self.extra else "retired") if e.get("action") == "retired" else "active"
        return st

    def scan_stats(self, key: str, t: datetime) -> dict:
        out = {}
        for e in self._scan:
            if e.get("key") == key and e.get("action") == "added" and _dt(e["ts"]) <= t and e.get("stats"):
                out = e["stats"]
        return out

    def live_entries(self, t: datetime) -> str:
        cur = str(self.cfg.get("live_entries_before", "all"))
        for ch in sorted(self.cfg.get("live_entries_changes") or [], key=lambda c: c["from"]):
            if _dt(ch["from"]) <= t:
                cur = str(ch["live_entries"])
        return cur

    def _near(self, rows, key, side, t, win=300):
        for e in rows:
            if e.get("pair") == key or e.get("key") == key:
                if side is not None and e.get("side") not in (None, side):
                    continue
                dt = (_dt(e["ts"]) - t).total_seconds()
                if 0 <= dt <= win:
                    return e
        return None

    def ml_p(self, key: str, side: int, t: datetime) -> float:
        """The probability Live's own model produced for this candidate at this bar (recorded on Live's entry /
        ML events). NaN if Live never evaluated it."""
        for rows in (self._open, self._ml):
            e = self._near(rows, key, side, t)
            if e is not None and isinstance(e.get("ml_p", e.get("p")), (int, float)):
                return float(e.get("ml_p", e.get("p")))
        return math.nan

    def hl(self, key: str, t: datetime) -> float:
        h = self.extra_hl.get((key, _iso(t)))
        if h is not None and math.isfinite(h):
            return h
        e = self._near(self._open, key, None, t)
        if e is not None and isinstance(e.get("hl"), (int, float)):
            return float(e["hl"])
        st = self.scan_stats(key, t)
        return float(st["hl"]) if isinstance(st.get("hl"), (int, float)) else math.nan

    def liq_grade(self, key: str) -> str:
        return (self.liq.get(key) or "?")

    def earn_block(self, a: str, b: str, day: date, before: int, after: int) -> str:
        try:
            from . import earnings_cal as EC
            return EC.get().pair_block(a, b, day, before, after)
        except Exception:  # noqa: BLE001  (fail-open like book E)
            return ""


# ------------------------------------------------------------------------------------------------ the rules engine
class Sim:
    """Replays one book's rules on recorded bars. Mirrors ShadowBook.on_bar / MidFreqShadow._decide / PaperBroker."""

    def __init__(self, cfg: dict, data: LiveData, bar_minutes: int = 60):
        r = data.rules
        self.cfg, self.data, self.bar_minutes = cfg, data, bar_minutes
        c = r["costs"]
        self.slip, self.taker = c["slip_bps"] * 1e-4, c["taker_bps"] * 1e-4
        self.fl, self.fs = c["fund_long"], c["fund_short"]
        self.risk = dict(r["risk"])
        for k in ("max_open", "max_gross"):
            if cfg.get(k) is not None:
                self.risk[k] = type(self.risk[k])(cfg[k])
        self.gross_pp = float(r.get("gross_per_pair") or 1000.0)
        self.pos: dict[str, dict] = {}
        self.realized = 0.0
        self.cool: set[str] = set()
        self.armed: dict[str, int] = {}
        self.trades: list[dict] = []
        self.eq: list[tuple[datetime, float]] = []
        self.day, self.day_start, self.halt_day = "", 0.0, ""
        self.last_t: datetime | None = None
        self.idx = 0
        self.ml_unknown = 0
        self.gate_log: dict[str, int] = {}

    # ---- accounting
    def upnl(self, p: dict, px) -> float:
        a, b = p["a"], p["b"]
        return p["qa"] * (px[a] - p["ea"]) + p["qb"] * (px[b] - p["eb"]) + p["funding"]

    def gross(self, px) -> float:
        return sum(abs(p["qa"]) * px[p["a"]] + abs(p["qb"]) * px[p["b"]] for p in self.pos.values())

    def equity(self, px) -> float:
        return self.realized + sum(self.upnl(p, px) for p in self.pos.values())

    def _fill(self, mid: float, qty: float) -> float:
        return mid * (1 + self.slip) if qty > 0 else mid * (1 - self.slip)

    # ---- orders
    def _open(self, key, a, b, sizing, side, z, beta, px, t, hl, tk, L, extra=None) -> bool:
        from . import statarb2 as S
        import numpy as np
        qa, qb = S.shares_for(sizing, np.array([px[a]]), np.array([px[b]]), np.array([beta]), self.gross_pp)
        qa, qb = side * float(qa[0]), -side * float(qb[0])
        d = _iso(t)
        ny = t.astimezone(NY).date().isoformat()
        if self.halt_day == ny:
            return False
        if len(self.pos) >= self.risk["max_open"]:
            self.gate_log["max open"] = self.gate_log.get("max open", 0) + 1
            return False
        if self.gross(px) + abs(qa) * px[a] + abs(qb) * px[b] > self.risk["max_gross"]:
            self.gate_log["max gross"] = self.gate_log.get("max gross", 0) + 1
            return False
        fa, fb = self._fill(px[a], qa), self._fill(px[b], qb)
        fee = abs(qa) * fa * self.taker + abs(qb) * fb * self.taker
        self.realized -= fee
        tm = int(S.tmax_from_hl(np.array([hl]), tk, L)[0]) if self.bar_minutes == 60 else self._tmax30(hl, tk, L)
        self.pos[key] = dict(a=a, b=b, side=side, qa=qa, qb=qb, ea=fa, eb=fb, t=t, z=z, idx=self.idx, tmax=tm,
                             funding=0.0, open_fee=fee, extra=extra or {})
        return True

    def _tmax30(self, hl, tk, L) -> int:
        import numpy as np
        if not (isinstance(hl, float) and math.isfinite(hl) and hl > 0):
            return 4 * L
        return int(np.clip(round(tk * hl * (60 // self.bar_minutes)), 5, 4 * L))

    def _close(self, key, reason, z, px, t, count=True) -> float:
        p = self.pos.pop(key)
        qa, qb = -p["qa"], -p["qb"]
        fa, fb = self._fill(px[p["a"]], qa), self._fill(px[p["b"]], qb)
        fee = abs(qa) * fa * self.taker + abs(qb) * fb * self.taker
        gross = p["qa"] * (fa - p["ea"]) + p["qb"] * (fb - p["eb"])
        net = gross + p["funding"] - fee - p["open_fee"]
        self.realized += gross + p["funding"] - fee
        if count:
            self.trades.append(dict(t=_iso(t), pair=key, side=p["side"], reason=reason, pnl=round(net, 4),
                                    entry_t=_iso(p["t"]), entry_z=round(p["z"], 3), exit_z=None if z is None else round(z, 3),
                                    bars=self.idx - p["idx"], fees=round(fee + p["open_fee"], 4), rp=True))
        else:
            self.trades.append(dict(t=_iso(t), pair=key, side=p["side"], reason=reason, pnl=round(net, 4),
                                    entry_t=_iso(p["t"]), entry_z=round(p["z"], 3), exit_z=None, bars=self.idx - p["idx"],
                                    fees=round(fee + p["open_fee"], 4), rp=True, carried=True))
        if reason in ("z stop", "$ stop", "kill", "daily loss kill") and count:
            self.cool.add(key)
        return net

    # ---- one bar
    def step(self, bar: dict):
        """bar: t (close, UTC), px {sym: price}, sig {key: (z, beta)}, bond_ok bool, label, status(key)->str."""
        t, px, sig = bar["t"], bar["px"], bar["sig"]
        self.idx += 1
        ny = t.astimezone(NY).date().isoformat()
        if ny != self.day:
            self.day, self.day_start = ny, self.equity(px)
        # funding accrues on calendar time since the last bar (the engine accrues at every poll)
        if self.last_t is not None:
            dt = max(0.0, (t - self.last_t).total_seconds()) / (365.25 * 86400)
            for p in self.pos.values():
                for qty, sym in ((p["qa"], p["a"]), (p["qb"], p["b"])):
                    p["funding"] -= (self.fl if qty > 0 else -self.fs) * abs(qty) * px[sym] * dt
        self.last_t = t
        # $ stop and daily loss kill (the engine checks them at every poll; here at the bar close)
        for key in list(self.pos):
            u = self.upnl(self.pos[key], px) - self.pos[key]["open_fee"]
            if self.risk["usd_stop"] > 0 and u <= -self.risk["usd_stop"]:
                self._close(key, "$ stop", None, px, t)
        if self.pos and self.equity(px) - self.day_start <= -self.risk["daily_loss_kill"] and self.halt_day != ny:
            self.halt_day = ny
            for key in list(self.pos):
                self._close(key, "daily loss kill", None, px, t)
        keys = [k for k, v in sig.items() if v is not None and math.isfinite(v[0])]
        # exits
        for key in keys:
            z = sig[key][0]
            p0 = self.data.params_for(key)
            z_in, z_out = p0["z_in"], p0["z_out"]
            z_stop = float(self.cfg["z_stop"]) if self.cfg.get("z_stop") is not None else p0["z_stop"]
            if key in self.cool and abs(z) < z_in:
                self.cool.discard(key)
            p = self.pos.get(key)
            if not p:
                continue
            r = None
            if (p["side"] == 1 and z >= -z_out) or (p["side"] == -1 and z <= z_out):
                r = "target (z back)"
            elif z_stop > 0 and abs(z) >= z_stop:
                r = "z stop"
            elif p["tmax"] > 0 and self.idx - p["idx"] >= p["tmax"]:
                r = "time stop"
            if r:
                self._close(key, r, z, px, t)
        # entries, largest |z| first
        for key in sorted((k for k in keys if k not in self.pos), key=lambda k: -abs(sig[k][0])):
            z, beta = sig[key][0], sig[key][1]
            p0 = self.data.params_for(key)
            z_in = p0["z_in"]
            want = 1 if z <= -z_in else (-1 if z >= z_in else 0)
            if self.armed.get(key) and self.armed.get(key) != want:
                self.armed.pop(key, None)
            if not want:
                continue
            a, b = key.split("/")
            if self.armed.get(key) == want:
                continue
            st = bar["status"](key)
            if st == "retired":
                continue
            if self.cfg.get("universe") == "core+extra":
                if key not in self.data.core and key not in self.data.extra:
                    self.gate_log["G: core + extra only"] = self.gate_log.get("G: core + extra only", 0) + 1
                    continue
            elif st == "extra":
                continue
            why = self._gate(key, a, b, bar)
            if why:
                self.gate_log[why] = self.gate_log.get(why, 0) + 1
                continue
            if key in self.cool:
                continue
            if p0.get("filt") == "bond" and not bar["bond_ok"]:
                continue
            tk = float(self.cfg["tk"]) if self.cfg.get("tk") is not None else p0["tk"]
            L = int(self.cfg.get("L") or p0["L"])
            hl = self.data.hl(key, t)
            extra = {}
            if self.cfg.get("ml_min") is not None:
                pr = self.data.ml_p(key, want, t)
                thr = float(self.cfg["ml_min"])
                if not math.isfinite(pr):
                    self.ml_unknown += 1            # Live never scored this candidate: no probability on record -> no trade
                    self.gate_log["ML p unknown"] = self.gate_log.get("ML p unknown", 0) + 1
                    continue
                elif pr < thr:
                    self.armed[key] = want
                    self.gate_log["ML veto"] = self.gate_log.get("ML veto", 0) + 1
                    continue
                else:
                    extra = dict(ml_p=pr)
            sizing = "shares" if b == "QQQ" else "dollar"
            self._open(key, a, b, sizing, want, z, beta, px, t, hl, tk, L, extra)
        self.eq.append((t, self.equity(px)))

    def _gate(self, key, a, b, bar) -> str:
        c, d, t = self.cfg, self.data, bar["t"]
        if c.get("follow_live") and d.live_entries(t) == "core" and key not in d.core:
            return "follows Live: core-17 only"
        es = c.get("earnings_skip")
        if es:
            bf = af = 1
            if isinstance(es, dict):
                bf, af = int(es.get("before", 1)), int(es.get("after", 1))
            why = d.earn_block(a, b, bar["session_day"], bf, af)
            if why:
                return "earnings skip"
        if not (c.get("liq_gate") or c.get("q_max_p") is not None) or key in d.core:
            return ""
        if c.get("liq_gate") == "strict" and d.liq_grade(key) != "ok":
            return "liquidity gate"
        if c.get("q_max_p") is not None:
            st = d.scan_stats(key, t)
            if not st:
                return "quality gate (no stats)"
            if not (st.get("p", 1.0) <= float(c["q_max_p"]) and st.get("hl", 1e9) <= float(c.get("q_max_hl", 1e9))
                    and st.get("hurst", 1.0) < float(c.get("q_max_hurst", 1.0))
                    and st.get("corr", 0.0) >= float(c.get("q_min_corr", 0.0))):
                return "quality gate"
        return ""

    def settle(self, px, t):
        """Handoff: close what is still open at the last replayed bar (the real book starts flat)."""
        n = 0
        for key in list(self.pos):
            self._close(key, "handoff (settled at last replayed bar)", None, px, t, count=False)
            n += 1
        if self.eq:
            self.eq[-1] = (t, self.equity(px))
        return n


# ------------------------------------------------------------------------------------------------ replay drivers
def _hourly_bars(data: LiveData, t_from: datetime, t_to: datetime):
    for b in data.bars:
        if t_from <= b["t"] <= t_to:
            yield b


def replay_hourly(cfg: dict, data: LiveData, t0: datetime, t_to: datetime) -> dict:
    sim = Sim(cfg, data, 60)
    used, last = [], None
    for b in _hourly_bars(data, t0, t_to):
        bond_ok = b["bond"] is not None and b["bond"] < 0
        lab = _dt(b["label"]).astimezone(NY).date()
        sig = {k: (v[0], v[1]) for k, v in b["sig"].items()}
        sim.step(dict(t=b["t"], px=b["px"], sig=sig, bond_ok=bond_ok, session_day=lab,
                      status=lambda k, _t=b["t"]: data.status(k, _t)))
        used.append(b["t"]); last = b
    carried = sim.settle(last["px"], last["t"]) if last else 0
    exp = expected_closes(t0, t_to, 60)
    miss = [_iso(c) for c in exp if c not in set(used)]
    return _pack(sim, data, t0, t_to, used, exp, miss, carried, 60, [])


def replay_c30(cfg: dict, data: LiveData, c_rows: list[tuple[str, dict]], t0: datetime, t_to: datetime) -> dict:
    """Book C: 30m bars of C's own journal; z/beta recomputed with C's rule (Kalman W, L)."""
    import numpy as np
    from . import statarb2 as S
    from .statarb_live import BarStore
    L, W, bn = int(cfg.get("L") or 140), int(cfg.get("beta_w") or 280), int(cfg.get("bond_bars") or 280)
    bm = int(cfg.get("bar_minutes") or 30)
    rows = [(lab, close_for_label(lab, bm), px) for lab, px in c_rows]
    rows = [r for r in rows if r[1] <= t_to]
    pairs = sorted({k for b in data.bars for k in b["sig"]})
    syms = sorted({s for k in pairs for s in k.split("/")} | {"QQQ", "TLT"})
    store = BarStore(syms, keep=max(2500, W + L + 50))
    for lab, _t, px in rows:
        store.add(lab, px)
    labels, closes = store.labels, [r[1] for r in rows if r[0] in set(store.labels)]
    n = len(labels)
    res = dict(z={}, beta={})
    notes, start_i = [], None
    for k in pairs:
        a, b = k.split("/")
        if a not in store.px or b not in store.px or n < W + 5:
            continue
        x, y = np.log(store.arr(a)), np.log(store.arr(b))
        beta = S.BETA_FN["ret_kalman"](x, y, W)
        z = S.zscore(x, y, beta, L)
        res["z"][k], res["beta"][k] = z, beta
    q, tl = store.arr("QQQ"), store.arr("TLT")

    def bond_at(i):
        if i + 1 < bn:
            return False
        rq, rt = np.diff(np.log(q[i + 1 - bn:i + 1])), np.diff(np.log(tl[i + 1 - bn:i + 1]))
        m = np.isfinite(rq) & np.isfinite(rt)
        return bool(m.sum() >= bn // 2 and np.corrcoef(rq[m], rt[m])[0, 1] < 0)

    sim = Sim(cfg, data, bm)
    used, last = [], None
    for i, (lab, t) in enumerate(zip(labels, closes)):
        if t < t0 or t > t_to:
            continue
        if i + 1 < W:                      # C's rule needs W bars before it can decide
            continue
        if start_i is None:
            start_i = i
        sig = {}
        for k, z in res["z"].items():
            if data.status(k, t) is None:
                continue
            exists = any(k in b["sig"] for b in data.bars if b["t"] <= t) or k in data.core
            if exists and math.isfinite(z[i]):
                sig[k] = (float(z[i]), float(res["beta"][k][i]))
        px = {s: store.px[s][i] for s in syms if math.isfinite(store.px[s][i])}
        sig = {k: v for k, v in sig.items() if all(s in px for s in k.split("/"))}
        sim.step(dict(t=t, px=px, sig=sig, bond_ok=bond_at(i), session_day=_dt(lab).astimezone(NY).date(),
                      status=lambda k, _t=t: data.status(k, _t)))
        used.append(t); last = dict(px=px, t=t)
    carried = sim.settle(last["px"], last["t"]) if last else 0
    exp = expected_closes(t0, t_to, bm)
    uset = set(used)
    miss = [_iso(c) for c in exp if c not in uset]
    first = used[0] if used else None
    extra = ["30m prices are the stored bars of book C's journal (Hyperliquid 30m candle closes before C started, quotes after)",
             "z / beta recomputed with C's rule (Kalman W=%d, L=%d) on those bars" % (W, L)]
    return _pack(sim, data, t0, t_to, used, exp, miss, carried, bm, extra, first=first)


def _pack(sim: Sim, data: LiveData, t0, t_to, used, exp, miss, carried, bm, extra, first=None) -> dict:
    t_first = first or (used[0] if used else None)
    approx = list(APPROX_COMMON) + list(extra)
    cfg = sim.cfg
    if cfg.get("liq_gate") or cfg.get("q_max_p") is not None:
        approx.append("liquidity gate uses the CURRENT liquidity grade (liquidity history is not recorded); "
                      "quality gate uses the scanner stats recorded when each pair was added")
    if cfg.get("ml_min") is not None:
        approx.append("ML gate uses the probability Live's model recorded for its own entries; "
                      f"{sim.ml_unknown} candidate(s) Live never scored are skipped (no probability on record)")
    if cfg.get("universe") == "core+extra" and data.extra_filled:
        approx.append(f"{data.extra_filled} extra-pair signals rebuilt from recorded prices (Live did not compute the "
                      "12 extra pairs before G was added); same Kalman beta / z-score / half-life code as the engine")
    if cfg.get("earnings_skip"):
        approx.append("earnings blackout from the cached Nasdaq calendar (fail-open if unavailable)")
    eq = [(_iso(t0), 0.0)] + [(_iso(t), round(v, 4)) for t, v in sim.eq]
    return dict(from_t=_iso(t_first) if t_first else None, to_t=_iso(t_to), bars_used=len(used), bars_expected=len(exp),
                missing=miss, trades=[x for x in sim.trades if not x.get("carried")], carried=[x for x in sim.trades if x.get("carried")],
                eq=eq, n_carried=carried,
                bar_minutes=bm, approx=approx, gates=sim.gate_log)


# ------------------------------------------------------------------------------------------------ real journals
def read_real(path: Path | str, live: bool = False) -> dict | None:
    p = Path(path)
    if not p.exists():
        return None
    c = _ro(p)
    try:
        closes = [json.loads(r[0]) for r in c.execute(
            "SELECT data FROM trades WHERE data LIKE '{\"type\": \"close\"%' ORDER BY id").fetchall()]
        eq = [(r[0], float(r[1])) for r in c.execute("SELECT ts, equity FROM equity WHERE book='total' ORDER BY ts").fetchall()]
        mx = c.execute("SELECT max(id) FROM trades").fetchone()[0] or 0
        start = None
        r = c.execute("SELECT ts FROM trades WHERE data LIKE '{\"type\": \"shadow\"%' ORDER BY id LIMIT 1").fetchone()
        if r:
            start = r[0]
        sl = _kv(c, "sa_live" if live else "sh_live") or {}
        if not start and not live:
            start = sl.get("started")
    finally:
        c.close()
    return dict(closes=closes, eq=eq, max_id=mx, start=start, live_kv=sl)


# ------------------------------------------------------------------------------------------------ metrics
def metrics(trades: list[dict], eq: list[tuple[float, float]], capital: float, min_days: int, open_n: int | None,
            carried_n: int = 0) -> dict:
    pn = [float(t["pnl"]) for t in trades]
    w = [x for x in pn if x > 0]
    lo = [x for x in pn if x <= 0]
    pk, dd = 0.0, 0.0
    for _, v in eq:
        pk = max(pk, v)
        dd = min(dd, v - pk)
    net = eq[-1][1] if eq else 0.0
    # Sharpe from daily P&L (NY days), shown only with enough days
    days: dict[str, float] = {}
    for ts, v in eq:
        days[datetime.fromtimestamp(ts, UTC).astimezone(NY).date().isoformat()] = v
    ds = sorted(days)
    dp, prev = [], 0.0
    for d in ds:
        dp.append(days[d] - prev)
        prev = days[d]
    sharpe = None
    if len(dp) >= min_days:
        m = sum(dp) / len(dp)
        sd = (sum((x - m) ** 2 for x in dp) / (len(dp) - 1)) ** 0.5
        sharpe = round(m / sd * 252 ** 0.5, 2) if sd > 0 else None
    return dict(trades=len(pn), wins=len(w), win_pct=round(100 * len(w) / len(pn), 1) if pn else None,
                net=round(net, 2), ret_pct=round(100 * net / capital, 3), max_dd=round(dd, 2),
                pf=round(sum(w) / -sum(lo), 2) if lo and sum(lo) < 0 else None,
                sharpe=sharpe, sharpe_days=len(dp), avg_trade=round(sum(pn) / len(pn), 2) if pn else None,
                realized=round(sum(pn), 2), open=open_n, carried=carried_n)


def rank_books(rows: list[dict]) -> str:
    """Average rank (1 = best) over: net, max DD (shallower better) and, once EVERY book has a closed trade,
    win %, profit factor and average trade (+ Sharpe once every book has enough days). A book with no closed trade
    yet cannot be fairly judged on trade statistics, so they are left out of everybody's score until then.
    Ties share the average rank. Sorts `rows` best-first and returns the basis used."""
    meas = ["net", "max_dd"]
    if rows and all((r["stats"].get("trades") or 0) >= 1 for r in rows):
        meas += ["win_pct", "pf", "avg_trade"]
    if rows and all(r["stats"].get("sharpe") is not None for r in rows):
        meas.insert(1, "sharpe")

    def val(r, m):
        v = r["stats"].get(m)
        if m == "pf" and v is None and (r["stats"].get("wins") or 0) > 0:
            return math.inf                      # winners and no loser: best possible
        return v

    def rk(m):
        vals = [val(r, m) for r in rows]
        order = sorted(range(len(rows)), key=lambda i: (vals[i] is None, -(vals[i] if vals[i] is not None else 0)))
        ranks = [0.0] * len(rows)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and vals[order[j + 1]] == vals[order[i]]:
                j += 1
            for k in range(i, j + 1):
                ranks[order[k]] = (i + j) / 2 + 1
            i = j + 1
        return ranks

    allr = {m: rk(m) for m in meas}
    for i, r in enumerate(rows):
        r["score"] = round(sum(allr[m][i] for m in meas) / len(meas), 2)
    order = sorted(range(len(rows)), key=lambda i: (rows[i]["score"], -(rows[i]["stats"].get("net") or 0)))
    for place, i in enumerate(order, 1):
        rows[i]["place"] = place
    rows.sort(key=lambda r: r["place"])
    return ", ".join({"net": "net $", "max_dd": "max drawdown", "sharpe": "Sharpe", "win_pct": "win %", "pf": "profit factor",
                      "avg_trade": "avg trade"}[m] for m in meas)


def backtest_section() -> dict | None:
    try:
        d = json.load(open(RANK_PATH))
    except Exception:  # noqa: BLE001
        return None
    ids = {"Live \u00b7 core 17": "live", "Live-29 (core+scanner)": "live29"}

    def bid(name):
        return ids.get(name) or (name.split(" ")[0] if name[:1] in "ABCDE" and name[1:2] in (" ", "") else name)

    wins = {}
    for k, label in (("oos", "Full out-of-sample"), ("last12", "Last 12 months"), ("common", "Common window (incl. C)")):
        s = d.get(k) or {}
        rows = []
        for name in s.get("order") or []:
            r = (s.get("rows") or {}).get(name) or {}
            rk = ((s.get("rank") or {}).get(name)) or {}
            rows.append(dict(id=bid(name), name=name, place=rk.get("place"), score=rk.get("avg"),
                             **{m: r.get(m) for m in ("trades", "win_pct", "net", "ret_pct", "max_dd", "pf", "sharpe",
                                                      "avg_trade", "calmar")}))
        days = r.get("oos_days") if rows else None
        wins[k] = dict(label=label, days=days, rows=rows)
    v = d.get("verdict") or []
    return dict(generated=d.get("generated"), window=d.get("window"), capital=d.get("capital"), windows=wins,
                method=d.get("rank_method"), verdict=[x for x in v if x][:1])


# ------------------------------------------------------------------------------------------------ assembly
_LOCK = threading.Lock()
_STATE: dict = {"replay": {}, "payload": None, "built": 0.0, "key": None}


def reset_cache() -> None:
    """Drop the in-memory comparison cache (tests, or after a rules/config swap)."""
    with _LOCK:
        _STATE.clear()
        _STATE.update(replay={}, payload=None, built=0.0, key=None)


def _stamp(path: Path) -> tuple:
    """Cheap journal fingerprint: bar count / last bar, last trade id, last equity, live mark."""
    p = Path(path)
    if not p.exists():
        return (p.name, None)
    try:
        c = _ro(p)
        try:
            n_bars, mx_bar = c.execute("SELECT count(*), max(ts) FROM bars").fetchone()
            mx_tr = c.execute("SELECT max(id) FROM trades").fetchone()[0] or 0
            mx_eq = c.execute("SELECT ts, equity FROM equity WHERE book='total' ORDER BY ts DESC LIMIT 1").fetchone()
            sl = _kv(c, "sa_live") or _kv(c, "sh_live") or {}
            asof = sl.get("asof")
            eq_now = (sl.get("totals") or {}).get("equity") if isinstance(sl.get("totals"), dict) else sl.get("equity")
        finally:
            c.close()
        return (p.name, n_bars, mx_bar, mx_tr, tuple(mx_eq) if mx_eq else None, asof, eq_now)
    except sqlite3.Error:
        try:
            return (p.name, "busy", p.stat().st_mtime)
        except OSError:
            return (p.name, "busy", None)


def _freshness(db_path: Path | str, shadow_cfgs: list[dict]) -> tuple:
    """Changes whenever a new bar, trade or equity mark lands in Live or any shadow journal, or a config file is written."""
    db_path = Path(db_path)
    stamps = [_stamp(db_path)]
    for cfg in shadow_cfgs:
        stamps.append((cfg["id"], _stamp(db_path.with_name(f"statarb_shadow_{cfg['id']}.db"))))
    files = (CFG_PATH, ROOT / "config/statarb_shadow.json", ROOT / "config/statarb_rules.json", RANK_PATH)
    cfgs = tuple((f.name, f.stat().st_mtime if f.exists() else 0) for f in files)
    return (tuple(stamps), cfgs)


def _load_rules() -> dict:
    from .statarb_live import RULES_PATH
    return json.load(open(RULES_PATH))


def _thin(pts: list, n: int = 360) -> list:
    if len(pts) <= n:
        return pts
    st = (len(pts) - 1) / (n - 1)
    return [pts[int(round(i * st))] for i in range(n)]


def _c_rows(path: Path) -> list[tuple[str, dict]]:
    c = _ro(path)
    try:
        return [(ts, json.loads(d).get("px") or {}) for ts, d in c.execute("SELECT ts, data FROM bars ORDER BY ts").fetchall()]
    finally:
        c.close()


def _first_bar_label(c) -> str | None:
    r = c.execute("SELECT ts FROM bars WHERE data LIKE '%\"sig\"%' ORDER BY ts LIMIT 1").fetchone()
    return r[0] if r else None


def build(db_path: str | Path, shadow_cfgs: list[dict], now: float | None = None) -> dict:
    """The comparison payload. db_path = Live journal (state/statarb_paper.db); shadows sit beside it."""
    cmpc = load_cfg()
    cap = float(cmpc.get("capital", 12000.0))
    rules = _load_rules()
    db_path = Path(db_path)
    now_dt = datetime.fromtimestamp(now or time.time(), UTC)
    lc = _ro(db_path)
    try:
        first = _first_bar_label(lc)
        sa_live = _kv(lc, "sa_live") or {}
    finally:
        lc.close()
    if not first:
        return dict(error="Live has no recorded bars yet", asof=_iso(now_dt))
    t0 = close_for_label(first, 60)
    liq = {p["key"]: (p.get("liq") or {}).get("grade") for p in sa_live.get("pairs", []) if p.get("key")}
    # which shadow books exist and when each really started
    reals, pending = {}, []
    for cfg in shadow_cfgs:
        real = read_real(db_path.with_name(f"statarb_shadow_{cfg['id']}.db"))
        if real and real.get("start"):
            reals[cfg["id"]] = real
        else:
            pending.append(cfg["id"])
    t_max = max([_dt(r["start"]) for r in reals.values()] + [t0])
    lkey = (str(db_path), _iso(t_max))
    lc = _ro(db_path)
    try:
        n_bars = lc.execute("SELECT count(*) FROM bars WHERE ts <= ?", (_iso(t_max + timedelta(hours=1)),)).fetchone()[0]
        n_ev = lc.execute("SELECT max(id) FROM trades").fetchone()[0] or 0
        hit = _STATE.get("data")
        if hit and hit[0] == lkey and hit[1] == n_bars and (hit[2] == n_ev or t_max < now_dt - timedelta(hours=2)):
            data = hit[3]
            data.liq = liq
        else:
            data = LiveData.from_journal(lc, rules, cmpc, liq, t_max)
            _STATE["data"] = (lkey, n_bars, n_ev, data)
    finally:
        lc.close()
    if not data.bars:
        return dict(error="Live has no recorded bars yet", asof=_iso(now_dt))
    real_live = read_real(db_path, live=True)
    books = []

    def combine(bid, label, kind, real, replay, start_real, cfg):
        base = float(replay["eq"][-1][1]) if replay else 0.0
        pts = [(_dt(t).timestamp(), v) for t, v in (replay["eq"] if replay else [(_iso(t0), 0.0)])]
        rp_until = pts[-1][0] if replay and len(pts) > 1 else None
        trades = list(replay["trades"]) if replay else []
        real_eq = [(_dt(ts).timestamp(), base + v) for ts, v in (real["eq"] if real else [])]
        real_eq = [p for p in real_eq if p[0] > pts[-1][0]]
        pts += real_eq
        trades += [dict(t=c.get("ts"), pair=c.get("pair"), pnl=c.get("pnl"), reason=c.get("reason"), side=c.get("side"))
                   for c in (real["closes"] if real else [])]
        kv = (real or {}).get("live_kv") or {}
        if kind == "live":
            eq_now, asof = (kv.get("totals") or {}).get("equity"), kv.get("asof")
            open_n = sum(1 for p in kv.get("pairs", []) if p.get("side"))
        else:
            eq_now, asof, open_n = kv.get("equity"), kv.get("asof"), kv.get("open")
        now_pt = None
        mk = list(pts)
        if eq_now is not None and asof and _dt(asof).timestamp() > pts[-1][0]:
            now_pt = [int(_dt(asof).timestamp()), round(base + float(eq_now), 2)]
            mk = pts + [(now_pt[0], now_pt[1])]
        st = metrics(trades, mk, cap, int(cmpc.get("min_sharpe_days", 5)), open_n, (replay or {}).get("n_carried", 0))
        rep = None
        if replay:
            rep = dict(from_t=replay["from_t"], to_t=replay["to_t"], bars_used=replay["bars_used"],
                       bars_expected=replay["bars_expected"], missing=replay["missing"], n_trades=len(replay["trades"]),
                       n_carried=replay["n_carried"], carried_pnl=round(sum(x["pnl"] for x in replay["carried"]), 2),
                       approx=replay["approx"], gates=replay["gates"], bar_minutes=replay["bar_minutes"],
                       base=round(base, 2))
        return dict(id=bid, label=label, kind=kind, start=start_real, stats=st, replay=rep, rp_until=rp_until,
                    eq=[[int(a), round(b, 2)] for a, b in _thin(pts)], now=now_pt, asof=asof)

    books.append(combine("live", "Live \u00b7 core 17" if data.live_entries(now_dt) == "core" else "Live",
                         "live", real_live, None, _iso(t0), None))
    for cfg in shadow_cfgs:
        bid = cfg["id"]
        real = reals.get(bid)
        if not real:
            continue
        start = _dt(real["start"])
        bm = int(cfg.get("bar_minutes") or 60)
        key = (bid, _iso(start), sum(1 for b in data.bars if b["t"] <= start), json.dumps(cfg, sort_keys=True), bm, _iso(t0))
        rp = _STATE["replay"].get(bid)
        if not rp or rp[0] != key:
            try:
                if bm == 60:
                    res = replay_hourly(cfg, data, t0, start)
                else:
                    res = replay_c30(cfg, data, _c_rows(db_path.with_name(f"statarb_shadow_{bid}.db")), t0, start)
            except Exception as e:  # noqa: BLE001
                res = dict(error=f"{type(e).__name__}: {e}")
            rp = (key, res)
            _STATE["replay"][bid] = rp
        res = rp[1]
        if res.get("error") or res.get("from_t") is None:
            b = combine(bid, cfg.get("label", bid), "shadow", real, None, _iso(start), cfg)
            b["replay"] = dict(error=res.get("error") or "no recorded bars before this book started", bars_used=0,
                               from_t=None, to_t=_iso(start), approx=[])
            books.append(b)
            continue
        books.append(combine(bid, cfg.get("label", bid), "shadow", real, res, _iso(start), cfg))
    for b in books:
        b["start_ist"] = _ist(_dt(b["start"])) if b.get("start") else None
        r = b.get("replay")
        if r and r.get("from_t"):
            r["from_ist"], r["to_ist"] = _ist(_dt(r["from_t"])), _ist(_dt(r["to_t"]))
    basis = rank_books(books)
    return dict(rank_basis=basis, asof=_iso(now_dt), t0=_iso(t0), t0_ist=_ist(t0), capital=cap, books=books, pending=pending,
                min_sharpe_days=int(cmpc.get("min_sharpe_days", 5)), backtest=backtest_section())


def payload(db_path, shadow_cfgs, have: str | None = None, ttl: float = 60.0) -> dict:
    """Cached, versioned payload for the page. Rebuilt when a journal bar, trade or equity mark changes (and at
    least every `ttl` seconds as a safety net). The full payload (curves, replay notes, backtest) is only sent
    when its structure changed (`v`); between those changes the page gets the light block: stats, rank and the live point."""
    with _LOCK:
        key = _freshness(db_path, shadow_cfgs)
        stale = _STATE["payload"] is None or _STATE.get("key") != key
        if not stale and ttl and (time.time() - _STATE["built"] > ttl):
            stale = True
        if stale:
            p = build(db_path, shadow_cfgs)
            p["v"] = _ver(p)
            _STATE.update(payload=p, built=time.time(), key=key)
        p = _STATE["payload"]
    if have and p.get("v") == have and not p.get("error"):
        return dict(same=True, v=p["v"], asof=p.get("asof"),
                    books=[dict(id=b["id"], place=b.get("place"), score=b.get("score"), stats=b["stats"], now=b.get("now"),
                                asof=b.get("asof")) for b in p.get("books", [])])
    return p


def _ver(p: dict) -> str:
    import hashlib
    h = hashlib.sha1()
    for b in p.get("books", []):
        h.update(json.dumps([b["id"], len(b["eq"]), b["eq"][-1] if b["eq"] else None, b.get("start"), b.get("label")],
                            default=str).encode())
    h.update(json.dumps([p.get("t0"), p.get("pending"), (p.get("backtest") or {}).get("generated")]).encode())
    return h.hexdigest()[:12]
