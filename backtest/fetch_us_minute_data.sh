#!/usr/bin/env bash
# Downloads 2023 S&P 500 1-minute bars (public dataset: github.com/MapleFrogStudio/DATASETS, DAILY/SP500-*.csv)
# and keeps only the tickers below. ~1 minute, ~250 MB.  Then: python3 build_dataset.py
set -e
TICKERS="AAPL|MSFT|NVDA|TSLA|AMZN|META|GOOGL|JPM|XOM|KO|PFE|AMD|NFLX|BA|INTC|F|DIS|WMT"
mkdir -p sp && cd sp
git clone -q --depth 1 --filter=blob:none --no-checkout https://github.com/MapleFrogStudio/DATASETS repo
(cd repo && git ls-tree -r --name-only HEAD | grep "DAILY/SP500") > files.txt
cat files.txt | xargs -P 6 -I{} sh -c 'f={}; o=$(basename $f); [ -s $o ] || curl -s "https://raw.githubusercontent.com/MapleFrogStudio/DATASETS/main/$f" | awk -F, -v T="^('"$TICKERS"')$" "NR==1 || \$2 ~ T" > $o'
