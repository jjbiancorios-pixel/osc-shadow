"""rep_prog.py — réplica del programador (24/12) de exp1.py: 3 variantes x 2 tramos con sim5.py, sin cambios."""
import sys, os, time, json; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sim5
from multiprocessing import Pool
mon = [m for m in sim5.config.MONEDAS if m != 'ETH']; B = sim5.BASE
V = {'sin_filtro': B, 'ATR175': dict(B, atr_min=1.75), 'ATR175+D1.0': dict(B, atr_min=1.75, dist_min=1.0)}
T = {'t12': ('2025-12-08', '2026-12-08', '2025-11-01', '2026-12-24'), 't2425': ('2024-01-01', '2025-12-01', '2023-11-01', '2025-12-08')}
def go(a):
    tag, k = a; ini, fin, l0, l1 = T[tag]; t = time.time()
    Pd = sim5.cargar(mon, l0, l1); eq, cyc, car = sim5.correr(Pd, V[k], 1000.0, ini, fin)
    r = sim5.resumen(eq, cyc, 1000.0); return tag, k, {a: float(b) for a, b in r.items()}, round(time.time() - t)
if __name__ == '__main__':
    with Pool(2) as p:
        for tag, k, r, s in p.imap_unordered(go, [(t, k) for t in T for k in V]):
            print(tag, k, {a: r[a] for a in ('final', 'caida', 'ciclos', 'peor_mes')}, f'{s}s', flush=True)
