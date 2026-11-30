"""Long-running PAPER anchored grid on live Hyperliquid trades: each ticker is its own grid vs QQQ,
1 share ticker : 1 share QQQ per level, both legs in and out together (the user's original rule).

Paper only: no keys, no signing, no orders leave this process (config/grid_rules.json enabled_live=false).

Clock: 100-trade bars of xyz:XYZ100 (QQQ). On each bar close every grid book runs exactly the
decision logic of anchored_grid.grid_sim (trend mode, maker QQQ leg at the level when the bar closes
through it by through_bp, taker ticker leg, taker exits, perps costs and funding).
State (anchors, open pairs, P&L) is saved to the journal every bar and restored on restart, so a
crash or reboot does not lose open pairs. Journal: state/grid_paper.db (trades, equity, bars, kv).

    python -m spreadgrid grid-live [--db state/grid_paper.db] [--pairs MU,AMD,...]
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from .vector import Costs

log = logging.getLogger("spreadgrid.grid_live")
ROOT = Path(__file__).resolve().parents[1]
WS = "wss://api.hyperliquid.xyz/ws"
CLOCK_COIN, BOND_COIN = "xyz:XYZ100", "xyz:TLT"
PAIRS = {"MU": "xyz:MU", "AMD": "xyz:AMD", "SNDK": "xyz:SNDK", "CRWV": "xyz:CRWV", "DELL": "xyz:DELL",
         "LITE": "xyz:LITE", "NVDA": "xyz:NVDA", "AVGO": "xyz:AVGO", "WDC": "xyz:WDC", "STX": "para:STX"}
# the user's rule with the two walk-forward parameter sets that were positive for QQQ/MU
PARAM_SETS = {"rule_60m": dict(step=0.02, target=16.0, max_levels=8, stop=0.0),
              "rule_fast": dict(step=0.005, target=4.0, max_levels=4, stop=8.0)}
BAR_N = 100
REASON = {1: "target", 2: "stop", 3: "grid_reset"}


class GridBook:
    """One QQQ-vs-ticker trend grid (mode "trend"; mode "revert" books are revert_grid.RevertBook). Mirrors anchored_grid.grid_sim (pct or usd step, $ target) and adds
    the live controls of config/grid_pairs.json: per-pair params hot-reloaded, enable/disable,
    re-anchor, and per-pair targets/stops stored on each open pair (new params apply to new levels)."""

    mode = "trend"

    def __init__(self, ticker, pset, step, target, max_levels, stop, through_bp=1.0, costs: Costs | None = None,
                 step_mode="pct", **_ignored):
        self.ticker, self.pset = ticker, pset
        self.step, self.step_mode, self.target, self.K, self.stop = step, step_mode, target, max_levels, stop
        self.enabled = True
        self.through = through_bp * 1e-4
        c = costs or Costs.perps()
        self.mk, self.tk = getattr(c, "maker_bps", 1.5) * 1e-4, (c.fee_bps + c.slippage_bps) * 1e-4
        self.fl_y, self.fs_y = c.funding_long_annual, c.funding_short_annual
        self.A = None
        self.slots: dict = {}            # level k -> pair dict (pe, qe, tp, side, tg, sl, ts)
        self.carry: list = []            # pairs carried over from before a re-anchor / ladder change
        self.realized = 0.0
        self.n_closed = self.n_wins = 0
        self.bars = 0
        self.reanchor_seq = self.apply_open_seq = 0
        self.pending_reanchor = False
        self.mark = {"equity": 0.0, "ts": None, "version": None}     # P&L since the last param change
        self.last_fill = None

    @property
    def key(self):
        return f"{self.ticker}|{self.pset}"

    def params(self):
        return {"enabled": self.enabled, "step": self.step, "step_mode": self.step_mode, "target": self.target,
                "stop": self.stop, "max_levels": self.K}

    def level_px(self, k):
        return self.A * (1.0 + k * self.step) if self.step_mode == "pct" else self.A + k * self.step

    def open_pairs(self):
        return list(self.slots.values()) + self.carry

    def open_pnl(self):
        return sum(s["tp"] for s in self.open_pairs())

    def equity(self):
        return self.realized + self.open_pnl()

    def configure(self, cfg: dict, version=None, ts=None) -> list[str]:
        """Hot-reload one pair's params. Returns a list of what changed (empty = nothing)."""
        changed = []
        old_ladder = (self.step, self.step_mode, self.K)
        for k, attr in (("enabled", "enabled"), ("step", "step"), ("step_mode", "step_mode"), ("target", "target"),
                        ("stop", "stop"), ("max_levels", "K")):
            if k in cfg and cfg[k] is not None and getattr(self, attr) != cfg[k]:
                setattr(self, attr, cfg[k]); changed.append(k)
        if (self.step, self.step_mode, self.K) != old_ladder and self.slots:
            self.carry += list(self.slots.values()); self.slots = {}      # ladder redrawn; open pairs carried
        if cfg.get("apply_open_seq", 0) > self.apply_open_seq:
            self.apply_open_seq = cfg["apply_open_seq"]
            for s in self.open_pairs():
                s["tg"], s["sl"] = self.target, self.stop
            changed.append("apply_to_open")
        if cfg.get("reanchor_seq", 0) > self.reanchor_seq:
            self.reanchor_seq = cfg["reanchor_seq"]
            self.pending_reanchor = True
            changed.append("reanchor")
        if changed:
            self.mark = {"equity": self.equity(), "ts": ts, "version": version}
        return changed

    def _close(self, s, p, q, ts, why, out, level):
        cc = (p + q) * self.tk
        s["tp"] -= cc
        self.realized += s["tp"]
        self.n_closed += 1; self.n_wins += s["tp"] > 0
        self.last_fill = ts
        out.append({"book": self.key, "ticker": self.ticker, "pset": self.pset, "level": level, "side": s["side"],
                    "opened": s["ts"], "closed": ts, "entry_px": s["pe"], "entry_qqq": s["qe"], "exit_px": p,
                    "exit_qqq": q, "pnl": s["tp"], "reason": REASON[why], "anchor": self.A,
                    "target": s.get("tg", self.target), "stop": s.get("sl", self.stop)})

    def on_bar(self, p, q, p0, q0, dt_years, ts) -> list:
        """p, q: bar-close ticker / QQQ (stock-equivalent); p0, q0: previous bar closes."""
        out = []
        self.bars += 1
        if not (p == p and q == q and p > 0 and q > 0):
            return out
        if self.A is None:
            self.A = q
            return out
        fl, fs = self.fl_y * dt_years, self.fs_y * dt_years
        for s in self.open_pairs():               # mark + funding
            d = s["side"] * ((p - p0) - (q - q0)) if p0 == p0 and q0 == q0 else 0.0
            d += -p * fl if s["side"] > 0 else p * fs
            d += q * fs if s["side"] > 0 else -q * fl
            s["tp"] += d
        lvl = (q / self.A - 1.0) / self.step if self.step_mode == "pct" else (q - self.A) / self.step
        reset = abs(lvl) >= self.K + 1
        for k in list(self.slots):
            s = self.slots[k]
            why = self._why(s, p, q, reset)
            if why:
                self._close(s, p, q, ts, why, out, k)
                del self.slots[k]
        keep = []
        for s in self.carry:
            why = self._why(s, p, q, reset)
            if why:
                self._close(s, p, q, ts, why, out, s.get("level", 0))
            else:
                keep.append(s)
        self.carry = keep
        if reset or self.pending_reanchor:
            if self.pending_reanchor and self.slots:
                self.carry += list(self.slots.values()); self.slots = {}
            self.A = q
            self.pending_reanchor = False
            return out
        if not (q0 == q0) or not self.enabled:
            return out
        for k in range(1, self.K + 1):
            for sgn in (1, -1):
                L = self.level_px(sgn * k)
                crossed = (q0 < L and q >= L * (1 + self.through)) if sgn > 0 else (q0 > L and q <= L * (1 - self.through))
                lk = sgn * k
                if not crossed or lk in self.slots:
                    continue
                side = sgn                          # trend: above the anchor -> long ticker / short QQQ
                cc = p * self.tk + L * self.mk
                d0 = -side * (q - L)
                self.slots[lk] = {"side": side, "pe": p, "qe": L, "tp": d0 - cc, "g0": p + L, "ts": ts,
                                  "tg": self.target, "sl": self.stop, "level": lk}
                self.last_fill = ts
                out.append({"book": self.key, "ticker": self.ticker, "pset": self.pset, "level": lk, "side": side,
                            "opened": ts, "entry_px": p, "entry_qqq": L, "action": "open", "anchor": self.A})
        return out

    def _why(self, s, p, q, reset):
        spread = s["side"] * ((p - s["pe"]) - (q - s["qe"]))
        tg, sl = s.get("tg", self.target), s.get("sl", self.stop)
        return 1 if spread >= tg else 2 if (sl > 0 and spread <= -sl) else 3 if reset else 0

    def state(self):
        return {"mode": "trend", "A": self.A, "slots": {str(k): v for k, v in self.slots.items()}, "carry": self.carry,
                "realized": self.realized, "n_closed": self.n_closed, "n_wins": self.n_wins, "bars": self.bars,
                "params": self.params(), "reanchor_seq": self.reanchor_seq, "apply_open_seq": self.apply_open_seq,
                "pending_reanchor": self.pending_reanchor, "mark": self.mark, "last_fill": self.last_fill}

    def restore(self, st):
        if st.get("mode", "trend") != "trend":
            return                                    # a revert book's state is not reused
        self.A = st.get("A"); self.realized = st.get("realized", 0.0)
        self.n_closed, self.n_wins, self.bars = st.get("n_closed", 0), st.get("n_wins", 0), st.get("bars", 0)
        self.slots = {int(k): v for k, v in (st.get("slots") or {}).items()}
        for k, v in self.slots.items():           # pairs opened before per-pair targets existed
            v.setdefault("tg", self.target); v.setdefault("sl", self.stop); v.setdefault("level", k)
        self.carry = st.get("carry") or []
        self.reanchor_seq, self.apply_open_seq = st.get("reanchor_seq", 0), st.get("apply_open_seq", 0)
        self.pending_reanchor = st.get("pending_reanchor", False)
        self.mark = st.get("mark") or self.mark
        self.last_fill = st.get("last_fill")
        pr = st.get("params")
        if pr:
            self.enabled, self.step, self.step_mode = pr["enabled"], pr["step"], pr["step_mode"]
            self.target, self.stop, self.K = pr["target"], pr["stop"], pr["max_levels"]

    def view(self, p, q):
        lv = None
        if self.A and q == q:
            lv = (q / self.A - 1) / self.step if self.step_mode == "pct" else (q - self.A) / self.step
        return {"book": self.key, "ticker": self.ticker, "pset": self.pset, "anchor": self.A, **self.params(),
                "equity": self.equity(), "realized": self.realized, "unrealized": self.open_pnl(),
                "open_pairs": len(self.slots) + len(self.carry), "closed": self.n_closed,
                "win_rate": self.n_wins / self.n_closed if self.n_closed else None, "level_now": lv,
                "since_change": self.equity() - self.mark["equity"], "changed_at": self.mark["ts"],
                "config_version": self.mark["version"], "last_fill": self.last_fill,
                "levels": [{"k": k, "px": self.level_px(k)} for k in range(-self.K, self.K + 1)] if self.A else [],
                "slots": [dict(v, carried=False) for _, v in sorted(self.slots.items())] + [dict(v, carried=True) for v in self.carry],
                "px": p}


class Journal:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS trades(id INTEGER PRIMARY KEY, ts TEXT, data TEXT);
            CREATE TABLE IF NOT EXISTS equity(ts TEXT, book TEXT, equity REAL);
            CREATE TABLE IF NOT EXISTS bars(ts TEXT PRIMARY KEY, data TEXT);
            CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);""")

    def kv(self, k, v=None):
        if v is None:
            r = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
            return json.loads(r[0]) if r else None
        self.db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, json.dumps(v, default=str)))


class GridLive:
    def __init__(self, db: str, pairs: list[str], factors: dict, bar_n: int = BAR_N, equity_every: int = 10):
        self.j = Journal(db)
        self.pairs = [t for t in pairs if t in PAIRS]
        self.coin_t = {PAIRS[t]: t for t in self.pairs}
        self.fac = {t: (factors.get(t, 1.0) if PAIRS[t].startswith("xyz:") else 1.0) for t in self.pairs}
        self.fq, self.fb = factors.get("QQQ", 1.0), factors.get("TLT", 1.0)
        self.books = [make_book(t, ps, _cfg_mode(t, ps), **kw) for t in self.pairs for ps, kw in PARAM_SETS.items()]
        self.pending_mode: dict = {}            # book key -> mode waiting for the old book to go flat
        self.px = {t: math.nan for t in self.pairs}
        self.prev = {t: math.nan for t in self.pairs}
        self.q = self.q0 = self.bond = math.nan
        self.count = 0
        self.bar_n, self.equity_every = bar_n, equity_every
        self.last_bar = None
        self.last_msg = time.time()
        self.msgs = self.trades_seen = 0
        self.t0 = time.time()
        self.cfg_mtime = None
        self.cfg_version = None
        st = self.j.kv("grid_state") or {}
        from .bars60 import Bars60
        self.h60 = Bars60(self.fq, self.fb)
        self.h60.restore(st.get("h60"))
        self.epoch = _cfg_epoch()
        if st and st.get("books") and int(st.get("epoch", 1)) != self.epoch:
            self._archive_switched(st, force=f"config epoch {st.get('epoch', 1)} -> {self.epoch}")
            st = {**st, "books": {}, "epoch": self.epoch}
            self.j.kv("grid_state", st)            # archived once: a restart before the first bar does not re-archive
            self.j.db.commit()
        else:
            self._archive_switched(st)
        for b in self.books:
            if b.key in st.get("books", {}):
                b.restore(st["books"][b.key])
        self.tlt_hist = self._load_bond_hist()
        if st:
            self.count = st.get("count", 0)
            self.last_bar = st.get("last_bar")
            # last bar closes, so open pairs are marked from where the journal left them
            self.prev.update({k: (v if v is not None else math.nan) for k, v in (st.get("prev") or {}).items() if k in self.prev})
            self.q0 = st.get("q0") if st.get("q0") is not None else math.nan
            log.info("restored state from %s (%d books)", st.get("asof"), len(st.get("books", {})))
        self.reload_config(_now())
        self.j.kv("meta", {"engine": "grid_live", "paper_only": True, "enabled_live": False, "pairs": self.pairs,
                           "param_sets": PARAM_SETS, "bar_n": bar_n, "clock": CLOCK_COIN, "started": _now()})
        self.j.db.commit()

    def _archive_switched(self, st, force: str | None = None):
        """A book whose saved state is another mode than its config (e.g. trend -> revert at a restart) is not
        reused: its last state and last marked P&L go to kv 'archived_books' (journal trades stay as they are)."""
        saved = st.get("books", {}) if st else {}
        snap = {b["book"]: b for b in (self.j.kv("grid_live") or {}).get("books", [])}
        arch = self.j.kv("archived_books") or {"archives": []}
        moved = {}
        for b in self.books:
            old = saved.get(b.key)
            if old is None or (not force and old.get("mode", "trend") == b.mode):
                continue
            v = snap.get(b.key, {})
            moved[b.key] = {"mode": old.get("mode", "trend"), "realized": v.get("realized"), "unrealized": v.get("unrealized"),
                            "equity": v.get("equity"), "open_pairs": v.get("open_pairs"), "closed": v.get("closed"),
                            "state": old}
        if moved:
            arch["archives"].append({"ts": _now(), "reason": force or "mode switch at start-up", "books": moved})
            self.j.kv("archived_books", arch)
            log.info("archived %d books (%s) before the mode switch", len(moved), ",".join(moved))
        self.archived = arch

    def archived_summary(self):
        out = {"n_archives": len(self.archived.get("archives", [])), "books": 0, "realized": 0.0, "unrealized_at_archive": 0.0,
               "closed": 0, "open_pairs_abandoned": 0, "last_ts": None}
        for a in self.archived.get("archives", []):
            out["last_ts"] = a["ts"]
            for v in a["books"].values():
                out["books"] += 1
                out["realized"] += v.get("realized") or 0.0
                out["unrealized_at_archive"] += v.get("unrealized") or 0.0
                out["closed"] += v.get("closed") or 0
                out["open_pairs_abandoned"] += v.get("open_pairs") or 0
        out["total"] = out["realized"] + out["unrealized_at_archive"]
        return out

    def _load_bond_hist(self, n=600):
        try:
            rows = self.j.db.execute("SELECT data FROM bars ORDER BY ts DESC LIMIT ?", (n,)).fetchall()
            h = [(d.get("QQQ"), d.get("TLT")) for d in (json.loads(r[0]) for r in reversed(rows))]
            return [(a, b) for a, b in h if a and b and a == a and b == b]
        except Exception:  # noqa: BLE001
            return []

    def bond_readout(self):
        """TLT vs QQQ on the engine's own 100-trade bars (analysis only, TLT is never traded)."""
        import numpy as np
        h = self.tlt_hist[-600:]
        out = {"bars": len(h), "tlt": self.bond, "note": "analysis only, bonds are never traded"}
        if len(h) < 31:
            return out
        a = np.array(h, float)
        r = np.diff(np.log(a), axis=0)
        r = r[np.isfinite(r).all(1)]
        for w in (60, 300):
            x = r[-w:]
            if len(x) >= 30 and x[:, 0].std() > 0 and x[:, 1].std() > 0:
                c = float(np.corrcoef(x[:, 0], x[:, 1])[0, 1])
                out[f"corr_{w}"] = c
                out[f"beta_{w}"] = float(np.cov(x[:, 1], x[:, 0])[0, 1] / x[:, 0].var(ddof=1))
        c = out.get("corr_300", out.get("corr_60"))
        out["bonds_opposite_qqq_now"] = None if c is None else bool(c < 0)
        return out

    def reload_config(self, ts) -> bool:
        """Hot reload config/grid_pairs.json when its mtime changes (checked once per bar, ~1 stat call)."""
        from . import grid_config
        try:
            m = grid_config.PATH.stat().st_mtime if grid_config.PATH.exists() else None
            if m is not None and m == self.cfg_mtime:
                return False
            cfg = grid_config.load()
            self.cfg_mtime = grid_config.PATH.stat().st_mtime
        except Exception as e:  # noqa: BLE001  (a bad file never stops the engine; last good params stay)
            log.warning("grid config not loaded: %r", e)
            return False
        ver = cfg.get("version")
        for b in self.books:
            pc = (cfg.get("pairs", {}).get(b.ticker) or {}).get(b.pset)
            if not pc:
                continue
            clean, errs = grid_config.validate(b.ticker, b.pset, {k: pc[k] for k in grid_config.FIELDS if k in pc})
            if errs:
                log.warning("config v%s %s rejected: %s", ver, b.key, errs); continue
            want = clean.get("mode", "trend")
            if want != b.mode:
                self.pending_mode[b.key] = want
                clean["enabled"] = False             # old book: no new entries, open pairs run to their exits
                log.info("config v%s %s: mode %s -> %s once the book is flat", ver, b.key, b.mode, want)
            else:
                self.pending_mode.pop(b.key, None)
            ch = b.configure({**clean, "reanchor_seq": pc.get("reanchor_seq", 0), "apply_open_seq": pc.get("apply_open_seq", 0)},
                             version=ver, ts=ts)
            if ch and self.cfg_version is not None:
                log.info("config v%s applied to %s: %s", ver, b.key, ch)
        self.cfg_version = ver
        self.j.kv("grid_config_applied", {"version": ver, "ts": ts, "file_updated": cfg.get("updated")})
        return True

    def _switch_modes(self, ts):
        """Replace a book by the other mode's book once it holds no open pairs (paper only)."""
        from . import grid_config
        for i, b in enumerate(self.books):
            want = self.pending_mode.get(b.key)
            if not want or want == b.mode or b.open_pairs():
                continue
            nb = make_book(b.ticker, b.pset, want, **PARAM_SETS[b.pset])
            pc = (grid_config.load().get("pairs", {}).get(b.ticker) or {}).get(b.pset) or {}
            clean, errs = grid_config.validate(b.ticker, b.pset, {k: pc[k] for k in grid_config.FIELDS if k in pc})
            if not errs:
                nb.configure({**clean, "reanchor_seq": pc.get("reanchor_seq", 0)}, version=self.cfg_version, ts=ts)
            nb.realized = b.realized                   # keep the pair's running P&L
            nb.n_closed, nb.n_wins = b.n_closed, b.n_wins
            self.books[i] = nb
            self.pending_mode.pop(b.key, None)
            log.info("%s switched to mode %s", b.key, want)

    def on_trades(self, data):
        self.msgs += 1
        self.last_msg = time.time()
        for tr in data:
            c, px = tr["coin"], float(tr["px"])
            self.trades_seen += 1
            if c == CLOCK_COIN:
                self.q = px * self.fq
                self.h60.on_price(tr.get("time") or time.time() * 1000, q=self.q)
                self.count += 1
                if self.count % self.bar_n == 0:
                    self._bar()
            elif c == BOND_COIN:
                self.bond = px * self.fb
                self.h60.on_price(tr.get("time") or time.time() * 1000, b=self.bond)
            elif c in self.coin_t:
                t = self.coin_t[c]
                self.px[t] = px * self.fac[t]

    def _bar(self):
        now = time.time()
        dt = (now - self.last_bar) / (365 * 86400) if self.last_bar else 0.0
        dt = min(dt, 3 / 365)                       # cap funding across a long outage
        ts = _now()
        self.reload_config(ts)
        self._switch_modes(ts)
        events = []
        ctx = self.h60.filters()
        for b in self.books:
            b.ctx = ctx
            t = b.ticker
            events += b.on_bar(self.px[t], self.q, self.prev[t], self.q0, dt, ts)
        self.prev = dict(self.px); self.q0 = self.q
        if self.q == self.q and self.bond == self.bond:
            self.tlt_hist.append((self.q, self.bond)); del self.tlt_hist[:-600]
        self.last_bar = now
        cur = self.j.db.cursor()
        cur.execute("INSERT OR REPLACE INTO bars VALUES(?,?)",
                    (ts, json.dumps({"QQQ": self.q, "TLT": self.bond, **self.px, "n": self.bar_n})))
        for e in events:
            if "pnl" in e:
                cur.execute("INSERT INTO trades(ts, data) VALUES(?,?)", (ts, json.dumps(e)))
                log.info("close %s L%+d %s pnl $%.2f", e["book"], e["level"], e["reason"], e["pnl"])
            else:
                log.info("open  %s L%+d side %+d px %.2f qqq@%.2f", e["book"], e["level"], e["side"], e["entry_px"], e["entry_qqq"])
        if (self.count // self.bar_n) % self.equity_every == 0:
            cur.executemany("INSERT INTO equity VALUES(?,?,?)", [(ts, b.key, b.equity()) for b in self.books])
        self.j.kv("grid_state", {"asof": ts, "count": self.count, "last_bar": now, "prev": self.prev, "q0": self.q0,
                                 "epoch": self.epoch, "h60": self.h60.state(),
                                 "books": {b.key: b.state() for b in self.books}})
        self.j.kv("grid_live", self.snapshot())
        self.j.db.commit()

    def snapshot(self):
        return {"strategy": "anchored_grid_paper", "asof": _now(), "qqq": self.q, "tlt": self.bond,
                "config_version": self.cfg_version,
                "bars": self.count // self.bar_n, "in_bar": self.count % self.bar_n,
                "feed": {"msgs": self.msgs, "trades": self.trades_seen, "uptime_s": time.time() - self.t0},
                "books": [b.view(self.px[b.ticker], self.q) for b in self.books],
                "total_equity": sum(b.equity() for b in self.books), "paper_only": True,
                "modes": sorted({b.mode for b in self.books}), "archived": self.archived_summary(),
                "bond": self.bond_readout(), "filters60": self.h60.filters(), "epoch": self.epoch,
                "sizing": "1 share ticker : 1 share QQQ per pair, each ticker its own grid"}

    async def run(self, stale_s: float = 120.0):
        import websockets
        coins = [CLOCK_COIN, BOND_COIN] + [PAIRS[t] for t in self.pairs]
        backoff = 1
        while True:
            try:
                async with websockets.connect(WS, ping_interval=20, ping_timeout=20, max_queue=None) as ws:
                    for c in coins:
                        await ws.send(json.dumps({"method": "subscribe", "subscription": {"type": "trades", "coin": c}}))
                    log.info("subscribed %s", coins)
                    backoff = 1
                    first = {c: True for c in coins}
                    while True:
                        msg = await asyncio.wait_for(ws.recv(), timeout=stale_s)
                        d = json.loads(msg)
                        if d.get("channel") != "trades" or not d.get("data"):
                            continue
                        c = d["data"][0]["coin"]
                        if first.get(c):                 # the first message is a snapshot of recent trades
                            first[c] = False
                            last = d["data"][-1] if d["data"][-1]["time"] >= d["data"][0]["time"] else d["data"][0]
                            if c != CLOCK_COIN:
                                self.on_trades([last])
                            continue
                        self.on_trades(d["data"])
            except asyncio.TimeoutError:
                log.warning("feed stale for %ss, reconnecting", stale_s)
            except Exception as e:  # noqa: BLE001
                log.warning("ws error %r, reconnect in %ss", e, backoff)
            await asyncio.sleep(backoff)
            backoff = min(60, backoff * 2)


    def run_rest(self, hub, stop=None, tick_s: float = 1.0):
        """Feed loop without websockets (Render: Hyperliquid's 15-websocket-per-IP limit on a shared IP).
        Same on_trades() path as run(): marks for TLT and the tickers from the hub's allMids, and the clock coin's
        new trades from 1m candle trade counts (exact count, priced at the minute's last trade). The bar logic,
        books and config are untouched."""
        coins = [BOND_COIN] + [PAIRS[t] for t in self.pairs]
        self.feed_source = hub.source
        log.info("grid feed: %s (no websocket)", hub.source)
        while not (stop and stop.is_set()):
            try:
                with hub.lock:
                    fresh = hub.mids_ts and hub.now() - hub.mids_ts < 60
                    marks = [{"coin": c, "px": hub.mids[c], "time": int(hub.mids_ts * 1000)} for c in coins
                             if fresh and c in hub.mids]
                if marks:
                    self.on_trades(marks)          # non-clock coins: price update only (never a bar)
                q = hub.drain()
                if q:
                    self.on_trades(q)
            except Exception as e:  # noqa: BLE001
                log.exception("grid rest feed: %r", e)
            time.sleep(tick_s)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def make_book(ticker, pset, mode="trend", **kw):
    if mode == "revert":
        from .grid_config import REVERT_DEFAULTS
        from .revert_grid import RevertBook
        return RevertBook(ticker, pset, **{**REVERT_DEFAULTS, **kw})
    return GridBook(ticker, pset, **kw)


def _cfg_mode(ticker, pset) -> str:
    """Mode of one book in config/grid_pairs.json at start-up ("trend" when absent or unreadable)."""
    try:
        from . import grid_config
        m = ((grid_config.load().get("pairs", {}).get(ticker) or {}).get(pset) or {}).get("mode", "trend")
        return m if m in ("trend", "revert") else "trend"
    except Exception:  # noqa: BLE001
        return "trend"


def _cfg_epoch() -> int:
    """config/grid_pairs.json 'epoch': raising it archives every book's state at the next start (fresh books)."""
    try:
        from . import grid_config
        return int(grid_config.load().get("epoch", 1))
    except Exception:  # noqa: BLE001
        return 1


def main(db="state/grid_paper.db", pairs=None, mirror=None, restored=False, feed=None):
    fac = json.load(open(ROOT / "data/ticks/factors.json"))["factors"]
    if mirror is None:                           # disk-less host (Render free): restore from Postgres first
        from .persist import GridPgMirror
        mirror = GridPgMirror.from_env()
    if mirror and not restored:
        mirror.restore(db)
    g = GridLive(db, pairs or list(PAIRS), fac)
    g.h60.backfill()                             # 60m filter history from public 1h candles (read-only)
    if mirror:
        mirror.start(db)
    log.info("grid-live PAPER ONLY: %d books (%s x %s), clock %d-trade %s bars, postgres mirror %s",
             len(g.books), ",".join(g.pairs), ",".join(PARAM_SETS), g.bar_n, CLOCK_COIN, bool(mirror))
    if feed is not None:                         # shared REST hub (grid-serve on Render)
        g.run_rest(feed)
    else:
        asyncio.run(g.run())
