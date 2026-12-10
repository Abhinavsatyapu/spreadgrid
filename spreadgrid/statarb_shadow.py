"""PAPER shadow books for the stat-arb engine: rule variants run side by side with the live paper book.

Each ShadowBook sees exactly what the live book sees (same bars, beta/z, half-life, bond filter, scanner
universe, quotes) and decides on its own positions with its own overrides:
  z_stop / tk   exit structure (e.g. A: z stop 5, time stop 6x half-life)
  follow_live   use Live's current universe (scanner.live_entries) for new entries
  earnings_skip no new entries ±N sessions around either stock leg's earnings (fail-open)
  ml_min        meta-label gate: enter only if p(target hit) >= ml_min (e.g. B: 0.5). If no probability can be
                computed (no model file, too little bar history, feature error) the decision falls back to
                ml_fallback: "rule" = take the trade as the plain rule would (logged as 'fallback'), "skip" = no entry.
Everything else is the live rule and risk layer: level entry z_in, exit z_out, largest |z| first, max_open,
max_gross, $ stop, daily loss kill, cool-down after stops, stale-quote / slippage checks, PaperBroker fills
(mid +/- slippage, taker fee), funding accrual. Own journal (state/statarb_shadow_<id>.db, same 4-table layout,
mirrored to Postgres as ns statarb_shadow_<id>). Read-only with respect to the live book: it never writes to the
live journal, never changes a live PairBook and never sends real orders.
"""
from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from . import statarb2 as S
from . import statarb_ml as ML
from . import earnings_cal as EC
from .statarb_live import (NY, BarStore, BrokerReject, Journal, Order, PairBook, PaperBroker, RiskManager,
                            _clean, _now, closes30_on, label30, last_close30)

log = logging.getLogger("spreadgrid.statarb_shadow")
ROOT = Path(__file__).resolve().parents[1]
from .statarb_shadow_cfg import CFG_PATH, load_cfg, stats_from_journal  # noqa: F401,E402


def shadow_db(main_db: str, vid: str) -> str:
    p = Path(main_db)
    return str(p.with_name(f"statarb_shadow_{vid}.db"))


class ShadowBook:
    def __init__(self, eng, cfg: dict, db: str):
        self.eng, self.cfg = eng, dict(cfg)
        self.id, self.label = cfg["id"], cfg.get("label", cfg["id"])
        self.ns = f"statarb_shadow_{self.id}"
        self.db_path = db
        self.j = Journal(db)
        c = eng.rules["costs"]
        self.broker = PaperBroker(c["taker_bps"], c["slip_bps"])
        rk = dict(eng.rules["risk"])
        for k in ("max_open", "max_gross"):
            if cfg.get(k) is not None:
                rk[k] = type(rk[k])(cfg[k])
        self.risk = RiskManager(rk)
        self.pos: dict[str, PairBook] = {}
        self.oid = 0
        self.day, self.day_start_equity = "", 0.0
        self.recent: list[dict] = []
        self.ml_log: list[dict] = []
        self.last_recon: dict = {}
        self._mid_ts = 0.0
        self.model, self.model_mtime = None, None
        self.ml_counts = {"take": 0, "veto": 0, "fallback": 0, "skip": 0}

    # ------------------------------------------------------------ risk-manager interface (RiskManager.pre_trade)
    @property
    def bar_px(self):
        return self.eng.bar_px

    def stale(self):
        return self.eng.stale()

    def quote_age(self):
        return self.eng.quote_age()

    def ny_day(self):
        return self.eng.ny_day()

    def open_count(self):
        return sum(1 for b in self.pos.values() if b.side)

    def gross(self):
        px = self.eng.px
        return sum(b.gross(px(b.a), px(b.b)) for b in self.pos.values() if b.side)

    def equity(self):
        px = self.eng.px
        return sum(b.realized + b.upnl(px(b.a), px(b.b)) for b in self.pos.values())

    def day_pnl(self):
        return self.equity() - self.day_start_equity

    # ------------------------------------------------------------ books
    def params(self, live: PairBook) -> dict:
        p = dict(live.p)
        for k in ("z_stop", "tk"):
            if self.cfg.get(k) is not None:
                p[k] = float(self.cfg[k])
        return p

    def book(self, live: PairBook) -> PairBook:
        b = self.pos.get(live.key)
        if b is None:
            b = PairBook(live.key, live.a, live.b, live.coin_a, live.coin_b, self.params(live), status=live.status,
                         sizing=live.sizing)
            self.pos[live.key] = b
        b.p = self.params(live)
        return b

    def _earn_cfg(self):
        es = self.cfg.get("earnings_skip")
        if not es:
            return None
        if es is True:
            return dict(before=1, after=1)
        if isinstance(es, (int, float)):
            return dict(before=int(es), after=int(es))
        return dict(before=int(es.get("before", 1)), after=int(es.get("after", 1)))

    def earnings_cal(self):
        if not hasattr(self, "_earn"):
            self._earn = EC.get()
        return self._earn

    def _session_day(self):
        """NY session date of the last completed bar (or today if the store is empty)."""
        lab = self.eng.bars.labels[-1] if self.eng.bars.labels else None
        if lab:
            return datetime.fromisoformat(lab).astimezone(NY).date()
        return EC.ny_today()

    def gate_block(self, lv) -> str:
        """Entry gates that only this shadow book applies (Live is never consulted):

        follow_live  this book uses whatever universe Live is configured to trade (scanner.live_entries).
                     When Live is core-17 only, E does not open new scanner pairs either; already-open
                     scanner positions are still managed to their exits.
        earnings_skip  no new entries from `before` sessions before to `after` sessions after either
                     stock leg's earnings. Fail-open if the calendar is unavailable. ETFs (QQQ/TLT/…) are ignored.
        Book-D style gates, for scanner pairs only (core pairs are exempt, as in research/statarb_expand.py):
        liq_gate "strict" = both legs pass statarb_live.LIQ_STRICT (volume, open interest, spread, depth);
        q_* = the scanner's latest stats for the pair must pass the stricter quality bar."""
        c = self.cfg
        if c.get("universe") == "core+extra":
            # book G: the core pairs plus the configured extra pairs, never scanner pairs
            if lv.key not in self.eng.core and lv.key not in getattr(self.eng, "extra", ()):
                return "G trades core + extra pairs only"
        elif lv.status == "extra":
            return "extra pair (book G only)"
        if c.get("follow_live") and getattr(self.eng, "live_entries", "all") == "core" and lv.key not in self.eng.core:
            return "follows Live: core-17 only (open scanner positions run to their exits)"
        es = self._earn_cfg()
        if es:
            why = self.earnings_cal().pair_block(lv.a, lv.b, self._session_day(), es["before"], es["after"])
            if why:
                return why
        if not (c.get("liq_gate") or c.get("q_max_p") is not None) or lv.key in self.eng.core:
            return ""
        if c.get("liq_gate") == "strict":
            g = self.eng.pair_liq(lv).get("grade")
            if g != "ok":
                return f"liquidity gate ({g})"
        if c.get("q_max_p") is not None:
            st = (self.eng.scan.get("active") or {}).get(lv.key) or {}
            if not st:
                return "quality gate (no scanner stats)"
            if not (st.get("p", 1.0) <= float(c["q_max_p"]) and st.get("hl", 1e9) <= float(c.get("q_max_hl", 1e9))
                    and st.get("hurst", 1.0) < float(c.get("q_max_hurst", 1.0)) and st.get("corr", 0.0) >= float(c.get("q_min_corr", 0.0))):
                return "quality gate (p / HL / Hurst / corr)"
        return ""

    # ------------------------------------------------------------ state
    def save(self):
        self.j.kv("sh_state", {"asof": _now(), "id": self.id, "label": self.label, "cfg": self.cfg, "oid": self.oid,
                               "day": self.day, "day_start_equity": self.day_start_equity,
                               "risk": {"kill": self.risk.kill, "kill_reason": self.risk.kill_reason,
                                        "halt_day": self.risk.halt_day},
                               "ml_counts": self.ml_counts,
                               "books": {k: b.state() for k, b in self.pos.items()}})

    def restore(self) -> bool:
        st = self.j.kv("sh_state")
        with self.j.lock:
            r = self.j.db.execute("SELECT data FROM trades WHERE data LIKE '{\"type\": \"order\"%' ORDER BY id DESC LIMIT 1").fetchone()
        self.oid = max(int(json.loads(r[0]).get("id", 0)) if r else 0, (st or {}).get("oid", 0))
        if not st:
            self.j.event("shadow", ts=_now(), action="start", id=self.id, label=self.label, cfg=self.cfg)
            return False
        self.day, self.day_start_equity = st.get("day", ""), st.get("day_start_equity", 0.0)
        rk = st.get("risk", {})
        self.risk.kill, self.risk.kill_reason, self.risk.halt_day = rk.get("kill", False), rk.get("kill_reason", ""), rk.get("halt_day", "")
        self.ml_counts.update(st.get("ml_counts") or {})
        for k, d in st.get("books", {}).items():
            live = self.eng.books.get(k)
            if live is None:
                if d.get("side"):
                    log.error("shadow %s: restored position %s has no live pair book: shadow kill", self.id, k)
                    self.risk.kill, self.risk.kill_reason = True, f"orphan position {k}"
                continue
            b = self.book(live)
            for f in ("side", "qa", "qb", "entry_a", "entry_b", "entry_ts", "entry_bar", "entry_z", "tmax", "hl", "cool", "armed",
                      "realized", "fees", "funding", "open_fee", "funding_total", "trades", "wins", "ml_p", "ml_note"):
                if f in d and d[f] is not None:
                    setattr(b, f, d[f])
        log.info("shadow %s restored: %d open, equity $%.2f", self.id, self.open_count(), self.equity())
        return True

    # ------------------------------------------------------------ ML gate (independent of the live model mode)
    def ml_prob(self, live: PairBook, side: int) -> tuple[float, str, dict]:
        f = ML.MODEL_DIR / "current.json"
        m = f.stat().st_mtime if f.exists() else None
        if m != self.model_mtime or self.model is None:
            self.model, self.model_mtime = ML.MetaModel.load(), m
        if self.model is None:
            return math.nan, "no model file", {}
        e = self.eng
        try:
            A, B = e.bars.arr(live.a), e.bars.arr(live.b)
            if len(A) < 950:
                return math.nan, f"only {len(A)} bars of history (features need 950)", {}
            x, y = np.log(A), np.log(B)
            beta = S.BETA_FN[live.p["beta"]](x, y, e._W(live.p))
            z = S.zscore(x, y, beta, int(live.p["L"]))
            ny = datetime.fromisoformat(e.bars.labels[-1]).astimezone(NY)
            c = e.rules["costs"]
            feats = ML.features_at(len(A) - 1, A, B, e.bars.arr("QQQ"), e.bars.arr("TLT"), beta, z, side,
                                   ny.hour, ny.weekday(), live.b == "QQQ", c["fund_long"], c["fund_short"])
            p = self.model.prob(feats)
            if not math.isfinite(p):
                return math.nan, "model returned no probability", feats
            return p, "", feats
        except Exception as ex:  # noqa: BLE001
            return math.nan, f"feature error {type(ex).__name__}", {}

    # ------------------------------------------------------------ orders (same path as the live book)
    def _order(self, b: PairBook, live: PairBook, intent: str, reason: str, z):
        self.oid += 1
        e = self.eng
        if intent == "close":
            legs = [dict(sym=b.a, coin=b.coin_a, qty=-b.qa), dict(sym=b.b, coin=b.coin_b, qty=-b.qb)]
        else:
            s = 1 if intent == "open_long" else -1
            qa, qb = S.shares_for(b.sizing, np.array([e.px(b.a)]), np.array([e.px(b.b)]),
                                  np.array([live.last_beta]), float(e.rules.get("gross_per_pair", 1000.0)))
            legs = [dict(sym=b.a, coin=b.coin_a, qty=s * float(qa[0])), dict(sym=b.b, coin=b.coin_b, qty=-s * float(qb[0]))]
        return Order(self.oid, _now(), b.key, intent, reason, legs, z)

    def execute(self, b: PairBook, live: PairBook, intent: str, reason: str, z=None, extra: dict | None = None) -> bool:
        o = self._order(b, live, intent, reason, z)
        self.j.event("order", **asdict(o))
        why = self.risk.pre_trade(self, o, self.eng.mids)
        if why:
            o.state, o.note = "RISK_REJECTED", why
            self.j.event("order", **asdict(o))
            b.block = why
            return False
        o.state = "SUBMITTED"
        self.j.event("order", **asdict(o))
        try:
            fills = self.broker.submit(o, self.eng.mids)
        except BrokerReject as ex:
            o.state, o.note = "REJECTED", str(ex)
            self.j.event("order", **asdict(o))
            b.block = str(ex)
            return False
        for f in fills:
            self.j.event("fill", **asdict(f))
        o.state = "FILLED"
        self.j.event("order", **asdict(o))
        self._apply(b, live, o, fills, reason, extra or {})
        b.block = ""
        self.save()
        return True

    def _apply(self, b, live, o, fills, reason, extra):
        e = self.eng
        fa = next(f for f in fills if f.sym == b.a)
        fb = next(f for f in fills if f.sym == b.b)
        fee = fa.fee + fb.fee
        if o.intent == "close":
            gross_pnl = b.qa * (fa.px - b.entry_a) + b.qb * (fb.px - b.entry_b)
            net = gross_pnl + b.funding - fee - b.open_fee
            b.realized += gross_pnl + b.funding - fee
            b.fees += fee
            b.trades += 1
            b.wins += 1 if net > 0 else 0
            ev = dict(ts=_now(), variant=self.id, pair=b.key, side=b.side, reason=reason, entry_ts=b.entry_ts,
                      bars=e.bar_count - b.entry_bar, entry_z=b.entry_z, exit_z=o.z, qa=b.qa, qb=b.qb,
                      entry_a=b.entry_a, entry_b=b.entry_b, exit_a=fa.px, exit_b=fb.px, funding=b.funding,
                      fees=fee + b.open_fee, pnl=net)
            self.j.event("close", **ev)
            self._recent(dict(kind="close", **ev))
            log.info("shadow %s CLOSE %s pnl $%.2f (%s)", self.id, b.key, net, reason)
            b.side, b.qa, b.qb, b.funding, b.open_fee = 0, 0.0, 0.0, 0.0, 0.0
            if reason in ("z stop", "$ stop", "kill"):
                b.cool = True
        else:
            b.side = 1 if o.intent == "open_long" else -1
            b.qa, b.qb = fa.qty, fb.qty
            b.entry_a, b.entry_b = fa.px, fb.px
            b.entry_ts, b.entry_bar, b.entry_z = _now(), e.bar_count, o.z or 0.0
            b.realized -= fee
            b.fees += fee
            b.open_fee = fee
            b.funding = 0.0
            ev = dict(ts=_now(), variant=self.id, pair=b.key, side=b.side, qa=b.qa, qb=b.qb, px_a=fa.px, px_b=fb.px,
                      z=o.z, beta=live.last_beta, tmax=b.tmax, hl=b.hl, fee=fee, status=live.status, **extra)
            self.j.event("open", **ev)
            self._recent(dict(kind="open", **ev))
            log.info("shadow %s OPEN %s %s z=%.2f", self.id, b.key, "long" if b.side > 0 else "short", o.z or 0)

    def _recent(self, d):
        self.recent.append(_clean(d))
        del self.recent[:-60]

    # ------------------------------------------------------------ bar close (called after the live decisions)
    def on_bar(self):
        e = self.eng
        lives = [lv for lv in e.books.values() if math.isfinite(lv.last_z)]
        for lv in lives:
            b = self.book(lv)
            p, z = b.p, lv.last_z
            b.status = lv.status
            if b.cool and abs(z) < p["z_in"]:
                b.cool = False
            if b.side:
                r = None
                if (b.side == 1 and z >= -p["z_out"]) or (b.side == -1 and z <= p["z_out"]):
                    r = "target (z back)"
                elif p["z_stop"] > 0 and abs(z) >= p["z_stop"]:
                    r = "z stop"
                elif b.tmax > 0 and e.bar_count - b.entry_bar >= b.tmax:
                    r = "time stop"
                if r:
                    self.execute(b, lv, "close", r, z)
        for lv in sorted((lv for lv in lives if not self.book(lv).side), key=lambda lv: -abs(lv.last_z)):
            b = self.book(lv)
            p, z = b.p, lv.last_z
            want = 1 if z <= -p["z_in"] else (-1 if z >= p["z_in"] else 0)
            if b.armed and b.armed != want:      # ML veto lasts for the whole signal episode (as in the research)
                b.armed = 0
            if not want:
                b.block = ""
                continue
            if b.armed == want:
                b.block = "ML veto (this signal episode)"; continue
            if not lv.enabled:
                b.block = "pair disabled"; continue
            if lv.status == "retired":
                b.block = "retired by the scanner (no new entries)"; continue
            why = self.gate_block(lv)
            if why:
                b.block = why; continue
            if b.cool:
                b.block = "cool-down after stop"; continue
            if not lv.allow:
                b.block = "bond filter"; continue
            if self.open_count() >= self.risk.cfg["max_open"]:
                b.block = f"max open pairs {self.risk.cfg['max_open']}"; continue
            hl = getattr(lv, "hl_now", math.nan)
            b.hl = hl if math.isfinite(hl) else lv.hl
            b.tmax = int(S.tmax_from_hl(np.array([b.hl]), p["tk"], p["L"])[0])
            extra = {}
            if self.cfg.get("ml_min") is not None:
                pr, why, feats = self.ml_prob(lv, want)
                thr = float(self.cfg["ml_min"])
                ver = self.model.meta.get("version") if self.model else None
                if not math.isfinite(pr):
                    fb = self.cfg.get("ml_fallback", "rule")
                    dec = "fallback" if fb == "rule" else "skip"
                    note = f"no ML probability ({why}): " + ("rule fallback, trade taken" if dec == "fallback" else "skipped")
                else:
                    dec = "take" if pr >= thr else "veto"
                    note = f"p={pr:.2f} {'>=' if dec == 'take' else '<'} {thr:.2f}"
                self.ml_counts[dec] = self.ml_counts.get(dec, 0) + 1
                self.ml_log.append(dict(ts=_now(), pair=lv.key, side=want, p=pr, decision=dec, note=note, version=ver))
                del self.ml_log[:-60]
                self.j.event("ml", ts=_now(), pair=lv.key, side=want, p=pr, decision=dec, note=note, version=ver,
                             threshold=thr, features=feats or None)
                b.ml_p, b.ml_note = pr, note
                if dec in ("veto", "skip"):
                    b.block = "ML " + note
                    b.armed = want
                    continue
                extra = dict(ml_p=pr, ml_decision=dec, ml_version=ver, features=feats or None)
            else:
                # no ML gate on this book (A): record the entry-time features anyway so the weekly retrain can learn from
                # its closed trades. Logging only - it never changes a decision. Failures are swallowed.
                try:
                    _, _, feats = self.ml_prob(lv, want)
                    if feats:
                        extra = dict(features=feats)
                except Exception:  # noqa: BLE001
                    pass
            self.execute(b, lv, "open_long" if want > 0 else "open_short", "z entry", z, extra)
        self.reconcile()
        with self.j.lock:
            self.j.db.execute("INSERT INTO equity VALUES(?,?,?)", (_now(), "total", self.equity()))
            self.j.db.commit()
        self.save()

    def reconcile(self) -> dict:
        pos: dict[tuple, float] = {}
        for f in self.j.fills():
            pos[(f["pair"], f["sym"])] = pos.get((f["pair"], f["sym"]), 0.0) + f["qty"]
        bad = []
        for k, b in self.pos.items():
            for sym, q in ((b.a, b.qa), (b.b, b.qb)):
                fq = pos.get((k, sym), 0.0)
                if abs(fq - (q if b.side else 0.0)) > 1e-6:
                    bad.append(dict(pair=k, sym=sym, book=q if b.side else 0.0, fills=fq))
        for (k, sym), fq in pos.items():
            if k not in self.pos and abs(fq) > 1e-6:
                bad.append(dict(pair=k, sym=sym, book=0.0, fills=fq))
        self.last_recon = dict(ts=_now(), ok=not bad, mismatches=bad, positions=self.open_count())
        if bad:
            self.j.event("recon", **self.last_recon)
            if not self.risk.kill:
                self.risk.kill, self.risk.kill_reason = True, "reconciliation mismatch"
                log.error("shadow %s reconciliation mismatch %s: shadow kill", self.id, bad)
        return self.last_recon

    # ------------------------------------------------------------ every poll (called after the live tick)
    def tick(self):
        e = self.eng
        d = self.ny_day()
        if d != self.day:
            self.day, self.day_start_equity = d, self.equity()
            if self._earn_cfg():
                try:
                    names = sorted({b.a for b in e.books.values()} | {b.b for b in e.books.values()})
                    self.earnings_cal().ensure(tickers=names)
                except Exception:  # noqa: BLE001
                    pass
        # funding accrual on calendar time, same formula as the live book
        if e.mid_ts and e.mid_ts != self._mid_ts:
            dt = min((e.mid_ts - self._mid_ts) / (365.25 * 86400), 3 / 365) if self._mid_ts else 0.0
            self._mid_ts = e.mid_ts
            fl, fs = e.rules["costs"]["fund_long"], e.rules["costs"]["fund_short"]
            for b in self.pos.values():
                if b.side and dt > 0:
                    f = 0.0
                    for qty, sym in ((b.qa, b.a), (b.qb, b.b)):
                        f -= (fl if qty > 0 else -fs) * abs(qty) * e.px(sym) * dt
                    b.funding += f
                    b.funding_total += f
        # the operator's manual kill switch on /statarb applies to every paper book
        if e.risk.kill and e.risk.kill_reason.startswith("manual") and not self.risk.kill:
            self.risk.kill, self.risk.kill_reason = True, "manual (dashboard, live book)"
        elif not e.risk.kill and self.risk.kill_reason.startswith("manual"):
            self.risk.kill, self.risk.kill_reason = False, ""
        if self.stale():
            return
        for b in self.pos.values():
            if b.side:
                u = b.upnl(e.px(b.a), e.px(b.b)) - b.open_fee
                if self.risk.cfg["usd_stop"] > 0 and u <= -self.risk.cfg["usd_stop"]:
                    z = b.last_z if isinstance(self, MidFreqShadow) else (e.books[b.key].last_z if b.key in e.books else None)
                    self.execute(b, e.books.get(b.key, b) if not isinstance(self, MidFreqShadow) else b, "close", "$ stop", z)
        if self.day_pnl() <= -self.risk.cfg["daily_loss_kill"] and self.risk.halt_day != d:
            self.risk.halt_day = d
            self.j.event("risk", ts=_now(), action="daily loss kill", day_pnl=self.day_pnl())
            self.flatten("daily loss kill")
        if self.risk.kill and self.open_count() and self.risk.kill_reason != "reconciliation mismatch":
            self.flatten("kill")

    def flatten(self, why):
        for b in self.pos.values():
            if b.side:
                lv = self.eng.books.get(b.key, b)
                self.execute(b, lv, "close", "kill" if why != "daily loss kill" else why, getattr(lv, "last_z", None))

    # ------------------------------------------------------------ dashboard
    def publish(self):
        e = self.eng
        if self.cfg.get("ml_min") is not None and self.model is None and not getattr(self, "_model_tried", False):
            self._model_tried = True                 # show the model version before the first signal
            self.model = ML.MetaModel.load()
            f = ML.MODEL_DIR / "current.json"
            self.model_mtime = f.stat().st_mtime if f.exists() else None
        px = e.px
        st = stats_from_journal(self.j.db, self.j.lock, self.equity())
        pos = [dict(key=b.key, side=b.side, qa=b.qa, qb=b.qb, entry_z=b.entry_z, entry_ts=b.entry_ts,
                    z=e.books[b.key].last_z if b.key in e.books else None, bars_held=e.bar_count - b.entry_bar,
                    tmax=b.tmax, upnl=b.upnl(px(b.a), px(b.b)), funding=b.funding, ml_p=b.ml_p)
               for b in self.pos.values() if b.side]
        if not getattr(self, "_started", None):
            with self.j.lock:
                r = self.j.db.execute("SELECT ts FROM trades ORDER BY id LIMIT 1").fetchone()
            self._started = r[0] if r else _now()
        live = dict(asof=_now(), id=self.id, label=self.label, cfg=self.cfg, paper_only=True, started=self._started,
                    equity=self.equity(), day_pnl=self.day_pnl(), open=self.open_count(),
                    gross=self.gross(), positions=pos, stats=st,
                    risk=dict(kill=self.risk.kill, kill_reason=self.risk.kill_reason,
                              halt_day=self.risk.halt_day),
                    recon=self.last_recon, recent=self.recent[-30:], ml=dict(counts=self.ml_counts,
                    recent=self.ml_log[-30:], model_version=self.model.meta.get("version") if self.model else None))
        es = self._earn_cfg()
        if es:
            names = sorted({b.a for b in self.pos.values()} | {b.b for b in e.books.values()}
                           | {b.b for b in self.pos.values()} | {b.a for b in e.books.values()})
            self.earnings_cal().ensure(tickers=names)
            live["earnings"] = self.earnings_cal().status_payload(names, self._session_day(), es["before"], es["after"])
        self.j.kv("sh_live", live)




class MidFreqShadow(ShadowBook):
    """PAPER book C: same universe, costs and risk caps as the live book, but 30m session bars with the
    lookbacks scaled to the same clock time as the live hourly rule (L=140, Kalman W=280, bond 280) and
    the A-stop overlay (z stop 5, time stop 6x half-life). Decisions at 30m close only; the live book is
    unchanged. Research: docs/statarb_midfreq.md."""

    def __init__(self, eng, cfg: dict, db: str):
        super().__init__(eng, cfg, db)
        self.bar_minutes = int(cfg.get("bar_minutes") or 30)
        self.L = int(cfg.get("L") or 140)
        self.W = int(cfg.get("beta_w") or 280)
        self.bond_n = int(cfg.get("bond_bars") or 280)
        self.bars = BarStore(sorted(eng.coins), keep=max(2500, self.W + self.L + 50))
        self.bar_count = 0
        self.last_close_iso = ""
        self._bar_px: dict[str, float] = {}
        self.scale = 60 // self.bar_minutes

    @property
    def bar_px(self):
        return self._bar_px

    def on_bar(self):
        return                                          # hourly hook is a no-op; we decide on 30m closes only

    def warmup_bars(self):
        """Load 30m bars from this book's journal, then back-fill missing history from 30m candles (paced).
        Uses the engine's fetch function; first start can take a few minutes (one candleSnapshot per coin)."""
        e = self.eng
        with self.j.lock:
            rows = self.j.db.execute("SELECT ts, data FROM bars ORDER BY ts").fetchall()
        for ts, d in rows:
            self.bars.add(ts, json.loads(d).get("px", {}))
        self.bar_count = len(self.bars.labels)
        if self.bars.labels:
            self.last_close_iso = self.bars.labels[-1]
        if self.bar_count >= self.W:
            log.info("shadow %s: %d 30m bars restored, last %s", self.id, self.bar_count, self.last_close_iso)
            return
        self._fetch_30m(days=100)
        self.bar_count = len(self.bars.labels)
        if self.bars.labels:
            self.last_close_iso = (datetime.fromisoformat(self.bars.labels[-1]) + timedelta(minutes=30)).isoformat()
        log.info("shadow %s: %d 30m bars after warmup, last %s", self.id, self.bar_count, self.last_close_iso)

    def _ingest_candles(self, got: dict, fac: dict):
        if not got:
            return
        # span of candle timestamps
        times = [t for g in got.values() for t in g]
        if not times:
            return
        start = datetime.fromtimestamp(min(times) / 1000, timezone.utc).astimezone(NY).date()
        end = datetime.fromtimestamp(max(times) / 1000, timezone.utc).astimezone(NY).date()
        d = start
        n = 0
        while d <= end:
            for c in closes30_on(d):
                key = int((c - timedelta(minutes=30)).timestamp() * 1000)
                lab = label30(c).astimezone(timezone.utc).isoformat()
                px = {s: got[s][key] * fac.get(s, 1.0) for s in got if key in got[s]}
                if len(px) >= 2 and self.bars.add(lab, px):
                    self._write_bar(lab, px)
                    n += 1
            d += timedelta(days=1)
        return n

    def _fetch_30m(self, days=100):
        import os, time as _t
        e = self.eng
        now = datetime.now(timezone.utc)
        s_ms = int((now - timedelta(days=days)).timestamp() * 1000)
        e_ms = int(now.timestamp() * 1000) + 1
        got = {}
        for i, (sym, coin) in enumerate(e.coins.items()):
            if i and e.fetch_candles is not None:
                _t.sleep(float(os.environ.get("SG_BACKFILL_PACE_S", "0.6")))
            try:
                got[sym] = e.fetch_candles(coin, s_ms, e_ms)
            except Exception as ex:  # noqa: BLE001
                log.warning("shadow %s 30m backfill %s failed: %r", self.id, coin, ex)
                got[sym] = {}
        self.bars.last_candles = got
        self._ingest_candles(got, e.fac)

    def _write_bar(self, lab, px):
        with self.j.lock:
            self.j.db.execute("INSERT OR REPLACE INTO bars VALUES(?,?)",
                              (lab, json.dumps(_clean({"px": px}))))
            self.j.db.commit()

    def maybe_on_close30(self, close: datetime, now: datetime):
        iso = close.astimezone(timezone.utc).isoformat()
        if self.last_close_iso and iso <= self.last_close_iso:
            return
        gap = self.risk.cfg.get("max_bar_gap_s", 300)
        if (now - close).total_seconds() > gap:
            # catch up the bar from current mids only if we have them; do not trade a late signal
            self._record_bar(close, trade=False)
            return
        self._record_bar(close, trade=True)

    def _record_bar(self, close, trade: bool):
        e = self.eng
        lab = label30(close).astimezone(timezone.utc).isoformat()
        px = {s: e.mids[s] for s in e.coins if s in e.mids}
        if not self.bars.add(lab, px):
            self.last_close_iso = close.astimezone(timezone.utc).isoformat()
            return
        self._write_bar(lab, px)
        self.bar_count = len(self.bars.labels)
        self._bar_px = dict(px)
        self.last_close_iso = close.astimezone(timezone.utc).isoformat()
        if trade:
            self._decide()
            with self.j.lock:
                self.j.db.execute("INSERT INTO equity VALUES(?,?,?)", (_now(), "total", self.equity()))
                self.j.db.commit()
            self.save()

    def _bond_ok(self) -> bool:
        if "QQQ" not in self.bars.px or "TLT" not in self.bars.px:
            return False
        q, t = self.bars.arr("QQQ"), self.bars.arr("TLT")
        n = self.bond_n
        if len(q) < n:
            return False
        rq, rt = np.diff(np.log(q[-n:])), np.diff(np.log(t[-n:]))
        m = np.isfinite(rq) & np.isfinite(rt)
        if m.sum() < n // 2:
            return False
        c = float(np.corrcoef(rq[m], rt[m])[0, 1])
        return c < 0

    def _signal(self, a, b):
        xa, xb = self.bars.arr(a), self.bars.arr(b)
        if len(xa) < self.W or not (np.isfinite(xa[-self.W:]).sum() >= self.W // 2):
            return math.nan, math.nan
        x, y = np.log(xa), np.log(xb)
        beta = S.BETA_FN["ret_kalman"](x, y, self.W)
        z = S.zscore(x, y, beta, self.L)
        return float(beta[-1]), float(z[-1])

    def _ensure(self, key) -> PairBook | None:
        if key in self.pos:
            return self.pos[key]
        lv = self.eng.books.get(key)
        if lv is None:
            return None
        p = dict(lv.p)
        p.update(L=self.L, z_stop=self.cfg.get("z_stop", p.get("z_stop", 5.0)),
                 tk=self.cfg.get("tk", p.get("tk", 6.0)))
        b = PairBook(lv.key, lv.a, lv.b, lv.coin_a, lv.coin_b, p, enabled=lv.enabled, status=lv.status, sizing=lv.sizing)
        self.pos[key] = b
        return b

    def _decide(self):
        e = self.eng
        if len(self.bars.labels) < self.W:
            return
        bond = self._bond_ok()
        rows = []
        for lv in e.books.values():
            b = self._ensure(lv.key)
            if b is None:
                continue
            b.status = lv.status
            try:
                beta, z = self._signal(b.a, b.b)
            except Exception:  # noqa: BLE001
                beta, z = math.nan, math.nan
            b.last_beta, b.last_z = beta, z
            # time-stop in 30m bars: 6x the hourly half-life, converted to 30m bars (research mapping)
            hl = lv.hl if math.isfinite(getattr(lv, "hl", math.nan)) and lv.hl > 0 else math.nan
            b.hl = hl
            b.tmax = int(np.clip(round(b.p["tk"] * hl * self.scale), 5, 4 * self.L)) if math.isfinite(hl) else 4 * self.L
            b.allow = bond and math.isfinite(z) and (lv.status not in ("retired", "extra"))
            rows.append(b)
        # exits
        for b in rows:
            z = b.last_z
            if not math.isfinite(z):
                continue
            if b.cool and abs(z) < b.p["z_in"]:
                b.cool = False
            if not b.side:
                continue
            r = None
            if (b.side == 1 and z >= -b.p["z_out"]) or (b.side == -1 and z <= b.p["z_out"]):
                r = "target (z back)"
            elif b.p["z_stop"] > 0 and abs(z) >= b.p["z_stop"]:
                r = "z stop"
            elif b.tmax > 0 and self.bar_count - b.entry_bar >= b.tmax:
                r = "time stop"
            if r:
                self.execute(b, b, "close", r, z)
        # entries, largest |z| first, same cap as live
        for b in sorted((x for x in rows if not x.side and math.isfinite(x.last_z)), key=lambda x: -abs(x.last_z)):
            z = b.last_z
            want = 1 if z <= -b.p["z_in"] else (-1 if z >= b.p["z_in"] else 0)
            if not want:
                b.block = ""
                continue
            if not b.allow:
                b.block = "bond filter" if not self._bond_ok() else (b.status or "blocked")
                continue
            if b.cool:
                continue
            if self.execute(b, b, "open_long" if want > 0 else "open_short", "z entry", z):
                b.entry_bar = self.bar_count

    def publish(self):
        e = self.eng
        px = e.px
        st = stats_from_journal(self.j.db, self.j.lock, self.equity())
        pos = [dict(key=b.key, side=b.side, qa=b.qa, qb=b.qb, entry_z=b.entry_z, entry_ts=b.entry_ts,
                    z=b.last_z, bars_held=self.bar_count - b.entry_bar if b.side else 0,
                    tmax=b.tmax, upnl=b.upnl(px(b.a), px(b.b)), funding=b.funding, ml_p=b.ml_p)
               for b in self.pos.values() if b.side]
        if not getattr(self, "_started", None):
            with self.j.lock:
                r = self.j.db.execute("SELECT ts FROM trades ORDER BY id LIMIT 1").fetchone()
            self._started = r[0] if r else _now()
        self.j.kv("sh_live", dict(asof=_now(), id=self.id, label=self.label, cfg=self.cfg, paper_only=True,
                                  started=self._started, bar_minutes=self.bar_minutes, bars=self.bar_count,
                                  equity=self.equity(), day_pnl=self.day_pnl(), open=self.open_count(),
                                  gross=self.gross(), positions=pos, stats=st,
                                  risk=dict(kill=self.risk.kill, kill_reason=self.risk.kill_reason,
                                            halt_day=self.risk.halt_day),
                                  recon=self.last_recon, recent=self.recent[-30:],
                                  ml=dict(counts=self.ml_counts, recent=self.ml_log[-30:], model_version=None)))

    def flatten(self, why):
        for b in self.pos.values():
            if b.side:
                self.execute(b, b, "close", "kill" if why != "daily loss kill" else why, b.last_z)

    def tick(self):
        # $ stop should use this book's z, not the live hourly z
        e = self.eng
        # temporarily point missing live books at self for the inherited $ stop path
        super().tick()


def attach(eng, main_db: str, mirror=None, cfgs: list[dict] | None = None) -> list[ShadowBook]:
    """Create the configured shadow books on an engine (each restored from Postgres first when mirrored)."""
    out = []
    for c in (cfgs if cfgs is not None else load_cfg()):
        try:
            db = shadow_db(main_db, c["id"])
            m = None
            if mirror is not None:
                from .statarb_live import SAPgMirror
                try:
                    m = SAPgMirror(mirror.url, ns=f"statarb_shadow_{c['id']}", every_s=mirror.every_s)
                    m.restore(db)
                except Exception as ex:  # noqa: BLE001
                    log.error("shadow %s Postgres restore failed (%s); local journal only", c["id"], type(ex).__name__)
                    m = None
            cls = MidFreqShadow if int(c.get('bar_minutes') or 60) != 60 else ShadowBook
            sb = cls(eng, c, db)
            sb.mirror = m
            out.append(sb)
        except Exception as ex:  # noqa: BLE001
            log.exception("shadow book %s not started: %r", c.get("id"), ex)
    eng.shadows = out
    return out
