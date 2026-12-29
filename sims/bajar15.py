"""bajar15.py — baja velas de 15 m de futuros USDT-M de Binance (data.binance.vision) para las monedas del OSC y las convierte.
Uso: python3 bajar15.py 2025-11 2026-11      (meses completos; el mes en curso se baja por días hasta ayer)"""
import os, sys, urllib.request, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
AQUI = os.path.dirname(os.path.abspath(__file__)); RAW = os.path.join(AQUI, 'datos', 'raw'); os.makedirs(RAW, exist_ok=True)
URL = 'https://data.binance.vision/data/futures/um'
def meses(a, b):
    y, m = map(int, a.split('-')); Y, M = map(int, b.split('-'))
    while (y, m) <= (Y, M):
        yield f'{y}-{m:02d}'; m += 1
        if m == 13: y, m = y + 1, 1
def traer(u):
    f = os.path.join(RAW, u.rsplit('/', 1)[1])
    if os.path.exists(f): return
    try: urllib.request.urlretrieve(u, f)
    except Exception: pass   # moneda que todavía no cotizaba ese mes
hoy = dt.date.today()
for c in [m for m in config.MONEDAS if m != 'ETH']:
    s = c + 'USDT'
    for ym in meses(sys.argv[1], sys.argv[2]): traer(f'{URL}/monthly/klines/{s}/15m/{s}-15m-{ym}.zip')
    d = dt.date(hoy.year, hoy.month, 1)
    while d < hoy:
        traer(f'{URL}/daily/klines/{s}/15m/{s}-15m-{d}.zip'); d += dt.timedelta(days=1)
    print(c, flush=True)
os.system(f'{sys.executable} -I {os.path.join(AQUI, "conv15.py")} {RAW} {os.path.join(AQUI, "datos", "d15")}')
