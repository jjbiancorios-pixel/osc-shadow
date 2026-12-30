"""mezclas.py — EVENTOS: mezclas EV/EV_MITAD y variante sin PISO (pedido de Juanjo, 29/12/2026). Sobre eventos_replica.py (commit e47fa6b).
1) Mezclas EV_MITAD/EV como dos subcuentas con rebalanceo semanal (regla del buzón 28: nunca suma de retornos diarios).
   Se comparan con una sola cartera de tamaño intermedio (EV_75: P2 1,125% · PISO 0,75x · FUND30 1,5x) para ver si la mezcla
   es solo un promedio lineal de las dos.
2) EV_MITAD_SIN_PISO: P2 0,75% + FUND30 1x (PISO 0x), con las 3 pruebas del marco: sin top-3, retraso 1–3 d, placebo FUND30 (20).
Uso: python3 mezclas.py"""
import sys, os
import numpy as np, pandas as pd
AQUI = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, AQUI); sys.path.insert(0, os.path.dirname(AQUI))
import eventos
from eventos_replica import datos, correr, stats, sin_top3, apal, placebo_fund

eventos.VARIANTES.setdefault('EV_75', dict(R=0.01125, k_piso=0.75, k_fund=1.5))
eventos.VARIANTES.setdefault('EV_MITAD_SIN_PISO', dict(R=0.0075, k_piso=0.0, k_fund=1.0))

def mezcla(a, b, wa):
    """Dos subcuentas (a con peso wa) con rebalanceo semanal (lunes 00 UTC)."""
    ra, rb = (a / a.shift(1)).fillna(1), (b / b.shift(1)).fillna(1)
    va, vb = wa * 1000.0, (1 - wa) * 1000.0; out = []; sem = None
    for t, x, y in zip(a.index, ra.values, rb.values):
        va *= x; vb *= y; tot = va + vb
        w = t.isocalendar()[1]
        if sem is not None and w != sem and t.weekday() == 0 and t.hour == 0:
            va, vb = wa * tot, (1 - wa) * tot
        sem = w; out.append(tot)
    return pd.Series(out, index=a.index)

def fila(nom, eq, mot=None):
    a, c = stats(eq), stats(eq['2022-01-01':])
    t3 = sin_top3(eq)[0]
    ap = apal(mot)['lev_max'] if mot is not None else None
    return dict(variante=nom, mes_18_26=a['mens'], dd_18_26=a['dd'], mes_22_26=c['mens'], dd_22_26=c['dd'], peor_mes=a['peor_mes'],
                m10=a['m10'], sin_top3=t3, lev_max=ap)

if __name__ == '__main__':
    H, MV, F30 = datos(); R = {}; M = {}
    for v in ('EV', 'EV_MITAD', 'EV_75', 'EV_MITAD_SIN_PISO'):
        M[v], R[v] = correr(H, MV, F30, v)
    filas = [fila(v, R[v], M[v]) for v in ('EV', 'EV_75', 'EV_MITAD', 'EV_MITAD_SIN_PISO')]
    idx = R['EV'].index.intersection(R['EV_MITAD'].index)
    for wa in (0.5, 0.7):
        filas.append(fila(f'MEZCLA {int(wa*100)}/{int(100-wa*100)} MITAD/EV', mezcla(R['EV_MITAD'][idx], R['EV'][idx], wa)))
    df = pd.DataFrame(filas); pd.set_option('display.width', 250); print(df.to_string(index=False))
    v = 'EV_MITAD_SIN_PISO'
    for k in (1, 2, 3):
        _, e = correr(H, MV.shift(k, freq='D'), F30.shift(k, freq='D'), v); print(f'{v} retraso {k} d:', stats(e))
    reales, pl = placebo_fund(H, MV, F30, v, M[v], 20); pl = np.array(pl); real = stats(R[v])['mens']
    print(f'{v} placebo FUND30 ({len(reales)} episodios, 20): real {real} · mediana {np.median(pl):.2f} · máx {pl.max():.2f} · ≥ real {(pl >= real).sum()}/20')
    print('apalancamiento', v, apal(M[v]))
