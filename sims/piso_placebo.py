"""piso_placebo.py — réplica del programador del pre-filtro de PISO del investigador (buzón 94, 29/12/2026). Regla fijada antes:
  - Entrada: primer cierre diario con MVRV < 1 después de ≥180 días seguidos con MVRV ≥ 1; se compra al cierre del día siguiente.
  - Salida: primer cierre con MVRV ≥ 2; se vende al cierre del día siguiente. Largo BTC a 1x (y 1,5x).
  - Costos: 0,07% por lado + 10% anual de funding sobre el nocional.
  - Caída dentro de la operación: con el mínimo diario de Binance spot desde 2017-08 (antes, solo cierres de Coin Metrics).
  - Placebos pareados (2.000 sorteos): cada episodio real se reemplaza por una entrada al azar con la misma duración,
    (a) con BTC bajo su SMA 200 diaria, (b) además con BTC ≥50% abajo de su máximo histórico. Se compara el múltiplo total.
  - Retraso de 1–3 días; bloques 2011–17 y 2018–26.
Vara del investigador: percentil ≥95 contra los dos placebos y caída ≤ −40% a 1x en los dos bloques.
Datos: Coin Metrics community (PriceUSD, CapMVRVCur diarios, sin clave) y datos/ev/btc.pkl de bajar_eventos.py. Huso UTC.
Uso: python3 piso_placebo.py"""
import os, json, urllib.request
import numpy as np, pandas as pd
AQUI = os.path.dirname(os.path.abspath(__file__))
FEE, FUND, N = 0.0007, 0.10, 2000

def datos():
    u = ('https://community-api.coinmetrics.io/v4/timeseries/asset-metrics?assets=btc&metrics=CapMVRVCur,PriceUSD'
         '&frequency=1d&page_size=10000&start_time=2010-01-01')
    f = os.path.join(AQUI, 'datos', 'cm_btc.json')
    if not os.path.exists(f):
        os.makedirs(os.path.dirname(f), exist_ok=True); open(f, 'wb').write(urllib.request.urlopen(u, timeout=60).read())
    d = pd.DataFrame(json.load(open(f))['data']); d.index = pd.to_datetime(d.time.str[:10])
    d = d[['PriceUSD', 'CapMVRVCur']].astype(float).rename(columns={'PriceUSD': 'c', 'CapMVRVCur': 'mv'})
    d['lo'] = d.c
    b = os.path.join(AQUI, 'datos', 'ev', 'btc.pkl')
    if os.path.exists(b):
        lo = pd.read_pickle(b)['l'].resample('1D').min(); d.loc[d.index.isin(lo.index), 'lo'] = lo.reindex(d.index).dropna()
    d['sma'] = d.c.rolling(200).mean(); d['dd'] = d.c / d.c.cummax() - 1
    return d

def episodios(d, retraso=0):
    ep = []; arriba = 0; i = 0; mv = d.mv.values; n = len(d)
    while i < n:
        if mv[i] >= 1: arriba += 1; i += 1; continue
        if arriba >= 180:
            e = i + 1 + retraso
            j = next((k for k in range(i, n) if mv[k] >= 2), None)
            s = None if j is None else min(j + 1 + retraso, n - 1)
            if e < n: ep.append((e, s)); i = (s if s is not None else n)
            arriba = 0; continue
        arriba = 0; i += 1
    return ep

def resultado(d, e, s, k=1.0):
    s = s if s is not None else len(d) - 1
    c = d.c.values; px0, px1 = c[e], c[s]; dias = s - e
    r = k * (px1 / px0 - 1) - 2 * FEE * k - FUND * k * dias / 365
    peor = k * (d.lo.values[e:s + 1].min() / px0 - 1)
    return r, peor, dias

def main():
    d = datos(); ep = episodios(d)
    print(f'Datos {d.index[0].date()} → {d.index[-1].date()} UTC')
    print('Episodios (1x):')
    for e, s in ep:
        r, p, dd = resultado(d, e, s)
        print(f'  {d.index[e].date()} → {d.index[s].date() if s else "abierto"}  {dd} d  {100*r:+.0f}%  peor {100*p:.0f}%'
              f'  (1,5x: {100*resultado(d, e, s, 1.5)[0]:+.0f}%, peor {100*resultado(d, e, s, 1.5)[1]:.0f}%)')
    cerr = [(e, s) for e, s in ep if s is not None]
    mult = np.prod([1 + resultado(d, e, s)[0] for e, s in cerr])
    print(f'Múltiplo de los {len(cerr)} cerrados: ×{mult:.2f}')
    for k in (1, 2, 3):
        m = np.prod([1 + resultado(d, e, s)[0] for e, s in episodios(d, k) if s is not None])
        print(f'  retraso {k} d: ×{m:.2f}')
    for nom, lo_, hi_ in (('2011-17', '2011-01-01', '2017-12-31'), ('2018-26', '2018-01-01', '2026-12-31')):
        b = [(e, s) for e, s in cerr if lo_ <= str(d.index[e].date()) <= hi_]
        if b: print(f'  bloque {nom}: {len(b)} episodios, ×{np.prod([1 + resultado(d, e, s)[0] for e, s in b]):.2f}, peor {100*min(resultado(d, e, s)[1] for e, s in b):.0f}%')
    rng = np.random.default_rng(7); c = d.c.values; nmax = len(d) - 1
    for nom, cond in (('SMA 200', (d.c < d.sma).values), ('SMA 200 y caída ≥50%', ((d.c < d.sma) & (d.dd <= -0.5)).values)):
        pool = np.where(cond)[0]; out = []
        for _ in range(N):
            m = 1.0
            for e, s in cerr:
                dur = s - e; cand = pool[pool + dur <= nmax]
                x = cand[rng.integers(len(cand))]; m *= 1 + resultado(d, x, x + dur)[0]
            out.append(m)
        out = np.array(out); pct = 100 * (out < mult).mean()
        print(f'Placebo pareado ({nom}, {N} sorteos): mediana ×{np.median(out):.2f} · real ×{mult:.2f} · percentil {pct:.0f}')

if __name__ == '__main__':
    main()
