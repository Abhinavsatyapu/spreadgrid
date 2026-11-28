"""Build the standalone strategy dashboard (portal style) from results/ -> dashboards/portfolio/index.html"""
import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
R = ROOT / "results"


def j(x):
    return json.dumps(x, default=float).replace("</", "<\\/").replace("NaN", "null")


def main():
    t = (ROOT / "research/portfolio_dashboard_template.html").read_text()
    sig = pd.read_csv(R / "signal_checks.csv").to_dict("records")
    pairs = pd.read_csv(R / "pairs_study.csv").to_dict("records")
    html = (t.replace("__STUDY__", j(json.load(open(R / "portfolio_study.json"))))
             .replace("__BOOK__", j(json.load(open(R / "portfolio_book.json"))))
             .replace("__SIGNALS__", j(sig)).replace("__PAIRS__", j(pairs))
             .replace("__GRID__", j(pd.read_csv(R / "portfolio_grid.csv").head(20).to_dict("records"))))
    out = ROOT / "dashboards/portfolio/index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html)
    print("dashboard ->", out, len(html))


if __name__ == "__main__":
    main()
