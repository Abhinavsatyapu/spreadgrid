"""
Run SpreadGrid (grid engine + stat-arb engine + dashboard) inside a GitHub Actions job — free hosting for a
public repo, used since Render's free hours ran out (Dec 2026).

* Exits at once if another engine run is already active (two engines must never trade the same journal).
* Starts `python -m spreadgrid perp --serve` on :8080 plus a Cloudflare quick tunnel, and publishes the
  tunnel address to GitHub Pages (branch gh-pages), so https://abhinavsatyapu.github.io/spreadgrid/ always
  forwards to the live dashboard.
* State lives in the Postgres mirror (DATABASE_URL): every restart restores positions, bars and P&L.
* GitHub stops a job at 6 h. After ~5h15m the run waits for a quiet minute (38-48 past the hour UTC, well
  away from the :30 bar closes and the 21:00 close), stops the engine cleanly and chains the next run, which
  waits for this one to finish (never two engines at once). New engine code on main also triggers a hand-off
  in the same quiet window.
Outputs (GITHUB_OUTPUT): ran=true|false, chain=true|false
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "state"
PAGES = Path("/tmp/gh-pages")
SOFT_MAX_S = int(os.getenv("SOFT_MAX_S", str(5 * 3600 + 15 * 60)))     # start looking for a quiet hand-off minute
HARD_MAX_S = int(os.getenv("HARD_MAX_S", str(5 * 3600 + 40 * 60)))     # hand off regardless (GitHub kills at 6 h)
QUIET_MIN = range(38, 49)                                              # minutes past the hour (UTC) safe for a hand-off
CODE_PATHS = ["spreadgrid", "requirements.txt", "config", "ops/actions_engine.py"]
PORT = 8080


def out(**kw):
    p = os.getenv("GITHUB_OUTPUT")
    line = "\n".join(f"{k}={v}" for k, v in kw.items()) + "\n"
    if p:
        with open(p, "a") as f:
            f.write(line)
    print("OUTPUT", line.strip(), flush=True)


def gh(*args) -> str:
    return subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60).stdout


def other_active_run() -> bool:
    me, prev = os.getenv("GITHUB_RUN_ID", "0"), os.getenv("PREV_RUN", "")
    try:
        runs = json.loads(gh("run", "list", "--workflow", os.getenv("WORKFLOW_FILE", "run-engine.yml"),
                             "--json", "databaseId,status", "-L", "20") or "[]")
    except Exception:  # noqa: BLE001
        return False
    for r in runs:
        rid = str(r["databaseId"])
        if rid in (me, prev):
            continue
        if r["status"] in ("in_progress", "queued", "waiting", "requested", "pending") and int(rid) < int(me):
            return True
    return False


# ---------------------------------------------------------------------------- GitHub Pages (gh-pages branch)
PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>SpreadGrid · Stat-Arb</title><style>body{{background:#07090e;color:#dfe6f3;font:16px -apple-system,sans-serif;padding:40px}}
a{{color:#4da3ff}}.mu{{color:#7d8aa5;font-size:14px}}</style></head><body><h2>SpreadGrid · Stat-Arb</h2>
<p id="st">Opening the live dashboard…</p><p class="mu">Hosted on GitHub Actions. Updated {now}.</p>
<script>fetch('live.json?t='+Date.now(),{{cache:'no-store'}}).then(r=>r.json()).then(j=>{{
 const path=location.hash==='#grid'?'/':'/statarb';
 if(j.url){{location.replace(j.url+path);}}else{{document.getElementById('st').textContent=
 'Restarting (a run hands over every ~5.5 hours and takes 2-4 minutes). This page retries every 30 seconds.';
 setTimeout(()=>location.reload(),30000)}}}}).catch(()=>setTimeout(()=>location.reload(),5000))</script></body></html>"""


def publish(url: str | None, note: str):
    if os.getenv("NO_PUBLISH") == "1":
        print("PUBLISH", url, note, flush=True)
        return
    now = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d %H:%M IST")
    run = lambda *a, **k: subprocess.run(list(a), cwd=PAGES, capture_output=True, text=True, **k)  # noqa: E731
    if not (PAGES / ".git").exists():
        subprocess.run(["rm", "-rf", str(PAGES)])
        subprocess.run(["git", "init", "-q", str(PAGES)])
        remote = subprocess.run(["git", "remote", "get-url", "origin"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        run("git", "remote", "add", "origin", remote)
        hdr = subprocess.run(["git", "config", "--get-regexp", r"http\..*\.extraheader"], cwd=ROOT,
                             capture_output=True, text=True).stdout.split(None, 1)
        if len(hdr) == 2:                                   # reuse actions/checkout's token for this worktree
            run("git", "config", hdr[0], hdr[1].strip())
        run("git", "config", "user.name", "engine-bot")
        run("git", "config", "user.email", "engine-bot@users.noreply.github.com")
        run("git", "checkout", "-q", "--orphan", "gh-pages")
    (PAGES / "index.html").write_text(PAGE.format(now=now))
    (PAGES / "live.json").write_text(json.dumps({"url": url, "updated": now, "note": note}))
    (PAGES / ".nojekyll").write_text("")
    run("git", "add", "-A")
    run("git", "commit", "-qm", f"engine: {'live ' + url if url else 'offline'}")
    for _ in range(4):                                      # this branch only ever holds the latest pointer
        if run("git", "push", "-q", "-f", "origin", "HEAD:gh-pages").returncode == 0:
            print("published", url, flush=True)
            return
        time.sleep(3)
    print("publish failed", flush=True)


# ---------------------------------------------------------------------------- tunnel
def _one_tunnel():
    log = open(STATE / "cloudflared.log", "w+")
    p = subprocess.Popen(["cloudflared", "tunnel", "--no-autoupdate", "--protocol", "http2", "--url", f"http://localhost:{PORT}"],
                         stdout=log, stderr=subprocess.STDOUT)
    for _ in range(45):
        time.sleep(1)
        m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", (STATE / "cloudflared.log").read_text())
        if m:
            time.sleep(3)
            return p, m.group(0)
        if p.poll() is not None:
            break
    p.kill()
    print("tunnel attempt failed:", (STATE / "cloudflared.log").read_text()[-400:], flush=True)
    return None, None


def start_tunnel():
    if os.getenv("NO_TUNNEL") == "1":
        return subprocess.Popen(["sleep", "100000"]), "http://local-test"
    for attempt in range(8):
        p, url = _one_tunnel()
        if url:
            return p, url
        time.sleep(min(60, 5 * (attempt + 1)))
    return subprocess.Popen(["sleep", "5"]), None


def code_changed() -> bool:
    try:
        subprocess.run(["git", "fetch", "-q", "origin", "main"], cwd=ROOT, timeout=60)
        diff = subprocess.run(["git", "diff", "--name-only", "HEAD", "origin/main", "--", *CODE_PATHS],
                              cwd=ROOT, capture_output=True, text=True, timeout=30).stdout.strip()
        return bool(diff)
    except Exception:  # noqa: BLE001
        return False


def quiet_now() -> bool:
    return datetime.now(timezone.utc).minute in QUIET_MIN


def main():
    STATE.mkdir(exist_ok=True)
    if other_active_run():
        print("Another engine run is active — exiting.", flush=True)
        out(ran="false", chain="false")
        return
    if not os.getenv("DATABASE_URL") and os.getenv("ALLOW_NO_DB") != "1":
        # without the Postgres journal the engine would start empty and block the real start for ~5 h
        print("DATABASE_URL secret is not set — not starting. Add it under Settings > Secrets and variables > "
              "Actions; the next scheduled run (every 15 min) starts the engine.", flush=True)
        out(ran="false", chain="false")
        return
    env = dict(os.environ, PORT=str(PORT), RENDER_SERVICE_NAME="github-actions")
    app = subprocess.Popen([sys.executable, "-m", "spreadgrid", "perp", "--serve"], cwd=ROOT, env=env)
    for _ in range(60):                                     # wait for the dashboard to answer
        time.sleep(2)
        if subprocess.run(["curl", "-fs", "-o", "/dev/null", f"http://127.0.0.1:{PORT}/healthz"]).returncode == 0:
            break
    if not (os.getenv("SG_ADMIN_PW_HASH") or os.getenv("DASH_PASSWORD")):
        # never expose an unauthenticated dashboard on a public address: engines run, no tunnel
        print("No dashboard login secret (SG_ADMIN_PW_HASH / DASH_PASSWORD) — engines run, but the dashboard "
              "is NOT published until a login is set.", flush=True)
        os.environ["NO_TUNNEL_REAL"] = "1"
    tun, url = (subprocess.Popen(["sleep", "100000"]), None) if os.getenv("NO_TUNNEL_REAL") == "1" else start_tunnel()
    print("TUNNEL", url, flush=True)
    if url:
        publish(url, "Run " + os.getenv("GITHUB_RUN_ID", "local"))
    t0, chain, last_check, want_handoff = time.time(), False, 0.0, False
    while True:
        time.sleep(15)
        if app.poll() is not None:
            print("engine exited — restarting", flush=True)
            app = subprocess.Popen(app.args, cwd=ROOT, env=env)
        if os.getenv("NO_TUNNEL_REAL") != "1" and (tun.poll() is not None or not url):
            print("tunnel down — restarting", flush=True)
            tun, url = start_tunnel()
            if url:
                publish(url, "Tunnel restarted")
        el = time.time() - t0
        if time.time() - last_check > 180:
            last_check = time.time()
            if not want_handoff and code_changed():
                print("new engine code on main — will hand off at the next quiet minute", flush=True)
                want_handoff = True
        if el > SOFT_MAX_S:
            want_handoff = True
        if (want_handoff and quiet_now()) or el > HARD_MAX_S:
            chain = True
            break
    publish(None, "Handing over to the next run")
    app.send_signal(signal.SIGTERM)                         # engine saves to Postgres continuously; SIGTERM is clean
    try:
        app.wait(timeout=40)
    except subprocess.TimeoutExpired:
        app.kill()
    tun.terminate()
    out(ran="true", chain="true" if chain else "false")


if __name__ == "__main__":
    main()
