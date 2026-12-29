"""bajar_eventos.py — datos para eventos_replica.py y p235.py (todo público, huso UTC).
- Velas spot de 1 h de Binance BTCUSDT y ETHUSDT (data.binance.vision), desde 2017-08 hasta ayer.
- Funding de BTCUSDT USDT-M (data.binance.vision, mensual; desde 2019-09).
- MVRV diario de BTC (Coin Metrics community API, sin clave).
Guarda en datos/ev/: btc.pkl, eth.pkl (o,h,l,c), fund.pkl (Series por cobro), mvrv.csv.
Uso: python3 bajar_eventos.py"""
import os, io, zipfile, urllib.request, datetime as dt, json
import pandas as pd
AQUI = os.path.dirname(os.path.abspath(__file__)); OUT = os.path.join(AQUI, 'datos', 'ev'); os.makedirs(OUT, exist_ok=True)
B = 'https://data.binance.vision/data'
def zcsv(u):
    try: raw = urllib.request.urlopen(u, timeout=60).read()
    except Exception: return None
    z = zipfile.ZipFile(io.BytesIO(raw)); return z.read(z.namelist()[0]).decode()
def meses(a, b):
    y, m = a
    while (y, m) <= b:
        yield f'{y}-{m:02d}'; m += 1
        if m == 13: y, m = y + 1, 1
hoy = dt.date.today(); fin = (hoy.year, hoy.month - 1) if hoy.month > 1 else (hoy.year - 1, 12)
def velas(sym):
    filas = []
    for ym in meses((2017, 8), fin):
        t = zcsv(f'{B}/spot/monthly/klines/{sym}/1h/{sym}-1h-{ym}.zip')
        if t: filas += [l.split(',')[:5] for l in t.splitlines() if l and l[0].isdigit()]
    d = dt.date(hoy.year, hoy.month, 1)
    while d < hoy:
        t = zcsv(f'{B}/spot/daily/klines/{sym}/1h/{sym}-1h-{d}.zip')
        if t: filas += [l.split(',')[:5] for l in t.splitlines() if l and l[0].isdigit()]
        d += dt.timedelta(days=1)
    df = pd.DataFrame(filas, columns=['t', 'o', 'h', 'l', 'c']).astype(float)
    t = df.t.astype('int64'); t = t.where(t < 1e14, t // 1000)          # desde 2025 spot viene en microsegundos
    df.index = pd.to_datetime(t, unit='ms'); df.index.name = 't'
    return df[['o', 'h', 'l', 'c']][~df.index.duplicated()].sort_index()
for s, n in [('BTCUSDT', 'btc'), ('ETHUSDT', 'eth')]:
    v = velas(s); v.to_pickle(f'{OUT}/{n}.pkl'); print(n, len(v), v.index[0], v.index[-1], flush=True)
fr = []
for ym in meses((2019, 9), fin):
    t = zcsv(f'{B}/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-{ym}.zip')
    if t: fr += [l.split(',') for l in t.splitlines() if l and l[0].isdigit()]
g = pd.DataFrame(fr).iloc[:, [0, 2]]; g.columns = ['t', 'r']
f = pd.Series(g.r.astype(float).values, index=pd.to_datetime(g.t.astype('int64'), unit='ms').dt.floor('h')).sort_index()
f.to_pickle(f'{OUT}/fund.pkl'); print('funding', len(f), f.index[0], f.index[-1])
u = ('https://community-api.coinmetrics.io/v4/timeseries/asset-metrics?assets=btc&metrics=CapMVRVCur,PriceUSD'
     '&frequency=1d&page_size=10000&start_time=2017-01-01')
rows = []
while u:
    j = json.load(urllib.request.urlopen(u, timeout=60)); rows += j['data']; u = j.get('next_page_url')
pd.DataFrame(rows).to_csv(f'{OUT}/mvrv.csv', index=False); print('mvrv', len(rows), rows[-1]['time'][:10])
