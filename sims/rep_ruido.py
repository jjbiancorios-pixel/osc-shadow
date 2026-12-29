"""rep_ruido.py — banda de ruido (regla del 15/12): ATR 1,75% vs sin filtro sacando 2 monedas al azar (4 sorteos), con sim5.py."""
import sys, os; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sim5, numpy as np
from multiprocessing import Pool
mon = [m for m in sim5.config.MONEDAS if m not in ('ETH', 'BTC')]; B = sim5.BASE
T = {'t12': ('2025-12-08', '2026-12-08', '2025-11-01', '2026-12-24'), 't2425': ('2024-01-01', '2025-12-01', '2023-11-01', '2025-12-08')}
def go(a):
    tag, s, k = a; ini, fin, l0, l1 = T[tag]; rng = np.random.default_rng(100 + s)
    fuera = set(rng.choice(mon, 2, replace=False)); usar = [m for m in mon if m not in fuera] + ['BTC']
    Pd = sim5.cargar(usar, l0, l1); v = B if k == 'sin' else dict(B, atr_min=1.75)
    eq, cyc, _ = sim5.correr(Pd, v, 1000.0, ini, fin); r = sim5.resumen(eq, cyc, 1000.0)
    return tag, k, s, sorted(fuera), r['final'], r['caida']
if __name__ == '__main__':
    with Pool(2) as p:
        for x in p.imap_unordered(go, [(t, s, k) for t in T for s in range(4) for k in ('sin', 'atr')]): print(x, flush=True)
