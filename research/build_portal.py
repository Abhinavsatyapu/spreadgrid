"""Portal index in the Dashboard Portal style (same as the Sigma Ladder research index).
    python research/build_portal.py  -> dashboards/index.html"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
R = ROOT / "results"
CSS = """:root{--bg:#111217;--card:#1b1d25;--bd:#2a2d37;--tx:#ecedf0;--mut:#a7abb5;--sec:#9b9fa9;--link:#6f9cff;color-scheme:dark}
*{box-sizing:border-box}html{background:var(--bg)}body{margin:0;background:var(--bg);color:var(--tx);font:16px/1.5 -apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI",Roboto,"Helvetica Neue",sans-serif;-webkit-font-smoothing:antialiased;padding-bottom:env(safe-area-inset-bottom,0px)}
header{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:calc(22px + env(safe-area-inset-top,0px)) 28px 22px;border-bottom:1px solid var(--bd)}
header h1{font-size:21px;font-weight:600;margin:0;letter-spacing:.005em}header .right{display:flex;gap:18px;align-items:center;font-size:15px;color:var(--mut)}header a{color:var(--link);text-decoration:none;font-size:16px}
main{max-width:1100px;margin:0 auto;padding:64px 0 72px}
.sec{font-size:13px;font-weight:500;letter-spacing:.1em;text-transform:uppercase;color:var(--sec);margin:0 0 18px}
.grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:15px;margin-bottom:44px}
.card{display:block;background:var(--card);border:1px solid var(--bd);border-radius:11px;padding:22px 20px 24px;color:inherit;text-decoration:none;min-height:165px;transition:border-color .15s,background .15s}
a.card:hover,a.card:focus-visible{border-color:#3a3e4b;background:#1f2129;outline:none}
.card h3{font-size:16.5px;font-weight:600;margin:0 0 9px;line-height:1.3}.card p{margin:0;color:var(--mut);font-size:13.5px;line-height:1.6}
.card b{color:var(--tx);font-weight:600}
@media(max-width:1180px){main{padding:56px 28px 64px}}
@media(max-width:900px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:560px){header{padding-left:16px;padding-right:16px}header .right span{display:none}main{padding:36px 16px}.grid{grid-template-columns:1fr}}"""


def money(v):
    return ("+" if v >= 0 else "−") + "$" + f"{abs(round(v)):,}"


def main():
    mb = json.load(open(R / "multi_book.json"))
    pm = json.load(open(R / "paper_mu_qqq.json"))
    ps = json.load(open(R / "portfolio_study.json"))
    s15 = mb["since_2015"]
    m26 = sum(v for _, v in mb["monthly_2026"])
    t = pm["today"]
    cards = {
        "SpreadGrid — live &amp; daily": [
            ("https://spreadgrid-live.onrender.com/live", "Live on Hyperliquid perps",
             "Running now: every stock/ETF perp on Hyperliquid vs QQQ (XYZ100 hedge), z-scores on every price, "
             "entries at z ≥ +1.0, exits at z ≤ +0.5, open pairs with live P&amp;L, closed trades, kill switch. Paper."),
            ("multi/index.html", "Every ticker vs QQQ",
             f"Daily-close version of the same rules on 48 tickers, one netted QQQ hedge. "
             f"Gate allows <b>{', '.join(mb['allowed_now'])}</b>. Backtest 2015 → now: <b>{money(s15['pnl'])}</b> on $100k, "
             f"Sharpe {s15['sharpe']:.2f}, worst drop {money(s15['max_dd'])}. 2026: {money(m26)}."),
            ("paper/index.html", "MU vs QQQ · daily",
             f"Last close {pm['last_close']}: z <b>{t['z']:+.2f}</b>, beta {t['beta']:.2f} → <b>{t['action']}</b>. "
             f"Backtest since 2015: {money(pm['backtest']['pnl_2015'])}, Sharpe {pm['backtest']['sharpe_2015']:.2f}."),
            ("desk/index.html", "SpreadGrid desk",
             "Engine desk view: equity, z-score with bands, positions, risk limits, IEF regime, blotter, scanner. "
             "Backtest replays of the MU and AMD books and the fixed 1:1 pair."),
        ],
        "Research": [
            ("portfolio/index.html", "Semis stat-arb book",
             f"{ps['trials']} rule combinations, 50 stocks, 2004 → 2026. Walk-forward Sharpe "
             f"<b>{ps['walk_forward']['sharpe']:.2f}</b>; deflated Sharpe {ps['deflated_sharpe_best']['dsr'] * 100:.0f}%. No edge: paper-track only."),
            ("report/index.html", "Grid study · weekly + intraday",
             "1:1 leg grid wipes out the account from every start date; beta-hedged spread survives weekly; "
             "no intraday (5/15/60-min) edge after costs."),
            ("https://github.com/Abhinavsatyapu/spreadgrid", "Code &amp; data",
             "Engine, configs, tests and every result file. GitHub Actions refresh the data and these dashboards after each US close. Read only"),
        ],
    }
    body = "".join(f'<div class="sec">{sec}</div><div class="grid">' + "".join(
        f'<a class="card" href="{href}"><h3>{title}</h3><p>{text}</p></a>' for href, title, text in items) + "</div>"
        for sec, items in cards.items())
    html = (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1,viewport-fit=cover"><title>Dashboard Portal — SpreadGrid</title>'
            f'<style>{CSS}</style></head><body><header><h1>Dashboard Portal</h1><div class="right"><span>SpreadGrid · paper research</span>'
            f'<span>updated {pm["last_close"]}</span></div></header><main>{body}</main></body></html>')
    (ROOT / "dashboards/index.html").write_text(html)
    print("portal ->", len(html))


if __name__ == "__main__":
    main()
