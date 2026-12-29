"""osc1v.py — modelo del OSC con velas de 15 m (rehecho el 28/12/2026; reemplaza al osc1v.py del 14/12 que se perdió).
Mismo motor que sim5.py (GEMELO de osc1.py, sin cambios de reglas): cada hora se recorre en 4 velas de 15 m en vez de 12 de 5 m.
Dentro de la hora: recompras y stops primero, TP después; el TP nuevo rige desde la vela siguiente; trailing solo si la hora cierra 1 ATR
más allá del TP. Sirve para comparar con sim5 (mismas variantes) y para estudios que solo tienen velas de 15 m.
Datos: python3 bajar15.py AAAA-MM AAAA-MM  (datos/d15/). Huso UTC.
Uso: python3 osc1v.py INI FIN CARGA_INI CARGA_FIN      p. ej. 2025-12-08 2026-12-08 2025-11-01 2026-12-24"""
import sys, os
import numpy as np, pandas as pd
AQUI = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, AQUI)
import sim5
D15 = os.environ.get('SIMS_D15', os.path.join(AQUI, 'datos', 'd15'))

def cargar(monedas, ini, fin):
    """Igual que sim5.cargar pero con 4 sub-velas de 15 m por hora (las 8 posiciones restantes quedan vacías y sim5 las saltea)."""
    Pd = {}
    for m in monedas:
        f = f'{D15}/{m}.pkl'
        if not os.path.exists(f): continue
        d = pd.read_pickle(f); d = d[(d.index >= ini) & (d.index < fin)]
        if len(d) < 4 * 24 * 40: continue
        h = d.resample('1h').agg({'o': 'first', 'h': 'max', 'l': 'min', 'c': 'last', 'v': 'sum'}).dropna()
        P = sim5.engine.prep(h); P['pos'] = {str(t): i for i, t in enumerate(P['idx'])}
        g = d.index.floor('1h'); hi = h.index.get_indexer(g); k = ((d.index - g) / pd.Timedelta(minutes=15)).astype(int)
        S = np.full((len(h), 12, 4), np.nan); ok = hi >= 0
        S[hi[ok], k[ok]] = d[['o', 'h', 'l', 'c']].values[ok]
        P['s5'] = S; Pd[m] = P
    return Pd

if __name__ == '__main__':
    ini, fin, l0, l1 = sys.argv[1:5]
    mon = [m for m in sim5.config.MONEDAS if m != 'ETH']; B = sim5.BASE
    Pd = cargar(mon, l0, l1)
    for k, v in {'sin_filtro': B, 'ATR175': dict(B, atr_min=1.75)}.items():
        eq, cyc, car = sim5.correr(Pd, v, 1000.0, ini, fin)
        print(k, sim5.resumen(eq, cyc, 1000.0), flush=True)
