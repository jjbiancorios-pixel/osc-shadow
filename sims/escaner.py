"""escaner.py — escáner de rupturas en futuros USDT-M de Binance (programador, 27/12/2026; resultado en claude/Escaner_Rupturas_Binance_2026-12-27.md).
Señal fijada ANTES de medir:
  - largo: cierre de 1 h > máximo de las 120 h previas, con BTC (cierre diario de AYER) sobre su EMA 20 diaria;
  - corto: cierre de 1 h < mínimo de las 120 h previas, con BTC debajo de su EMA 20 diaria.
Salidas: (pct) stop −3,8% / TP +5,5%, o (atr) stop 2 ATR / TP 3 ATR (ATR ≈ 4 h); máximo 168 h; dentro de la hora, stop primero.
Filtros: volumen de 24 h ≥ 5 M USDT; una operación por moneda a la vez. Costos: 0,1% ida y vuelta + 0,05% en stop; sin funding.
Medición: media por operación y t con error agrupado por día, por año y por lado (regla del 16/12).
Universo: escaner_monedas.txt (armado a mano, incluye algunas muertas; no es el listado completo de Binance).
Uso: python3 escaner.py bajar   (≈380 MB en datos/esc/)   ·   python3 escaner.py medir"""
import sys, os, io, zipfile, urllib.request
import numpy as np, pandas as pd
from concurrent.futures import ThreadPoolExecutor
AQUI = os.path.dirname(os.path.abspath(__file__)); RAW = os.path.join(AQUI, 'datos', 'esc'); os.makedirs(RAW, exist_ok=True)
URL = 'https://data.binance.vision/data/futures/um/monthly/klines'
MESES = [p.strftime('%Y-%m') for p in pd.period_range('2023-01', '2026-11', freq='M')]
COST, SLIP = 0.001, 0.0005

def bajar():
    syms = [l.strip() for l in open(os.path.join(AQUI, 'escaner_monedas.txt')) if l.strip()]
    def uno(a):
        s, m = a; f = f'{RAW}/{s}_{m}.zip'
        if os.path.exists(f): return
        try: urllib.request.urlretrieve(f'{URL}/{s}USDT/1h/{s}USDT-1h-{m}.zip', f)
        except Exception: pass
    with ThreadPoolExecutor(16) as ex: list(ex.map(uno, [(s, m) for s in syms for m in MESES]))

def cargar():
    out = {}
    for s in sorted({f.split('_')[0] for f in os.listdir(RAW) if f.endswith('.zip')}):
        ds = []
        for m in MESES:
            f = f'{RAW}/{s}_{m}.zip'
            if not os.path.exists(f): continue
            d = pd.read_csv(f, header=None, usecols=range(6))
            if not str(d.iloc[0, 0]).isdigit(): d = d.iloc[1:]
            ds.append(d)
        if not ds: continue
        d = pd.concat(ds).astype(float); d.columns = ['t', 'o', 'h', 'l', 'c', 'v']
        d['t'] = pd.to_datetime(d.t, unit='ms'); d = d.drop_duplicates('t').set_index('t').sort_index()
        if len(d) > 500: out[s] = d
    return out

def run(D, var):
    btc = D['BTC']; bd = btc.c.resample('1D').last(); be = bd.ewm(span=20).mean()
    reg = (bd > be).shift(1).reindex(btc.index, method='ffill'); idx = btc.index; rows = []
    for s, d in D.items():
        if s == 'BTC': continue
        d = d.reindex(idx); H = d.h.values; L = d.l.values; C = d.c.values
        vol = (d.c * d.v).rolling(24).sum().values
        hh = d.h.rolling(120).max().shift(1).values; ll = d.l.rolling(120).min().shift(1).values
        tr = np.maximum(H - L, np.maximum(abs(H - np.roll(C, 1)), abs(L - np.roll(C, 1))))
        atr = pd.Series(tr).ewm(alpha=1 / 56).mean().values
        r = reg.values; n = len(C); i = 200; busy = -1
        while i < n - 1:
            if i <= busy or np.isnan(C[i]) or np.isnan(hh[i]) or not (vol[i] >= 5e6): i += 1; continue
            side = 1 if (C[i] > hh[i] and r[i] == True) else (-1 if (C[i] < ll[i] and r[i] == False) else 0)
            if side == 0: i += 1; continue
            e = C[i]
            sl, tp = (0.038, 0.055) if var == 'pct' else (2 * atr[i] / e, 3 * atr[i] / e)
            S = e * (1 - side * sl); T = e * (1 + side * tp); res = None
            for j in range(i + 1, min(i + 169, n)):
                if np.isnan(H[j]): break
                if (side == 1 and L[j] <= S) or (side == -1 and H[j] >= S): res = -sl - SLIP; break
                if (side == 1 and H[j] >= T) or (side == -1 and L[j] <= T): res = tp; break
            if res is None: res = side * (C[j] / e - 1)
            rows.append((s, idx[i], side, res - COST, j - i)); busy = j; i = j + 1
    return pd.DataFrame(rows, columns=['s', 't', 'side', 'r', 'h'])

def informe(df, name):
    df['y'] = df.t.dt.year; df['d'] = df.t.dt.floor('D')
    print(f'== {name}: {len(df)} operaciones, {df.s.nunique()} monedas · largo {100*df[df.side==1].r.mean():+.3f}% · corto {100*df[df.side==-1].r.mean():+.3f}%')
    for (y, sd), g in df.groupby(['y', 'side']):
        dd = g.groupby('d').r.sum(); n = len(g); t = g.r.mean() / (dd.std() * np.sqrt(len(dd)) / n + 1e-12)
        print(f" {y} {'L' if sd == 1 else 'C'} n={n:5d} media={100*g.r.mean():+.2f}% gana={100*(g.r>0).mean():.0f}% t_dia={t:+.1f}")

if __name__ == '__main__':
    if sys.argv[1:2] == ['bajar']: bajar()
    else:
        D = cargar()
        for v in ('pct', 'atr'): informe(run(D, v), v)
