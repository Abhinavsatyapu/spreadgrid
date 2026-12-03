"""sp/*.csv  ->  us18.pkl  (per-ticker arrays of 1-minute OHLCV, de-duplicated, sorted)"""
import pandas as pd, glob, pickle
fr = [pd.read_csv(f, usecols=['Datetime','Symbol','Close','High','Low','Open','Volume']) for f in sorted(glob.glob('sp/*.csv'))]
df = pd.concat([d for d in fr if len(d)]).drop_duplicates(['Datetime','Symbol'])
df['Datetime'] = pd.to_datetime(df['Datetime'].astype(str).str[:19]); df = df.sort_values(['Symbol','Datetime'])
out = {}
for s, g in df.groupby('Symbol'):
    g = g.dropna(subset=['Close','High','Low'])
    out[s] = dict(t=g.Datetime.values, o=g.Open.values, h=g.High.values, l=g.Low.values, c=g.Close.values, v=g.Volume.values, d=g.Datetime.dt.date.values)
pickle.dump(out, open('us18.pkl', 'wb')); print({k: len(v['c']) for k, v in out.items()})
