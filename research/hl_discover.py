"""List Hyperliquid perp markets (main dex + HIP-3 dexes) with live mids and 1d candle history length.
    python research/hl_discover.py  -> results/hl_markets.json"""
import json, time, urllib.request
from pathlib import Path
API = "https://api.hyperliquid.xyz/info"
def post(body):
    req = urllib.request.Request(API, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())
dexes = post({"type": "perpDexs"})
out = {"ts": time.time(), "dexes": [d["name"] if d else "" for d in dexes], "markets": {}}
for d in out["dexes"]:
    try:
        meta = post({"type": "meta", "dex": d}) if d else post({"type": "meta"})
        mids = post({"type": "allMids", "dex": d}) if d else post({"type": "allMids"})
    except Exception as e:
        print("!!", d, e); continue
    names = [u["name"] for u in meta.get("universe", []) if not u.get("isDelisted")]
    out["markets"][d or "main"] = {n: float(mids[n]) if n in mids else None for n in names}
    print(d or "main", len(names))
want = ["MU", "AMD", "NVDA", "WDC", "STX", "AMAT", "AMKR", "ASML", "SNDK", "INTC", "TSM", "AVGO", "MRVL", "LRCX",
        "AAPL", "MSFT", "GOOGL", "META", "AMZN", "ORCL", "TSLA", "QQQ", "XYZ100", "SPX", "SMH", "DRAM"]
found = {}
for d, mk in out["markets"].items():
    for n, px in mk.items():
        base = n.split(":")[-1]
        if base in want:
            found.setdefault(base, []).append({"coin": n, "dex": d, "mid": px})
end = int(time.time() * 1000)
for base, lst in found.items():
    for m in lst:
        try:
            c = post({"type": "candleSnapshot", "req": {"coin": m["coin"], "interval": "1d", "startTime": end - 400 * 86400000, "endTime": end}})
            m["days_history"] = len(c); m["first_day"] = time.strftime("%Y-%m-%d", time.gmtime(c[0]["t"] / 1000)) if c else None
        except Exception as e:
            m["days_history"] = None; m["err"] = str(e)[:80]
out["wanted"] = found
Path("results").mkdir(exist_ok=True)
json.dump(out, open("results/hl_markets.json", "w"), indent=1)
print(json.dumps(found, indent=1))
