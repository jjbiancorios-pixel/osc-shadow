"""objdia.py — prueba del "objetivo diario" pedido por Juanjo (29/12/2026): si el capital (con lo flotante) sube X% desde el
inicio del día (00:00 ART), se cierran TODOS los ciclos abiertos a mercado y el bot sigue operando sin pausa (los ciclos nuevos
se abren con 1% del capital ya agrandado). Tras cada disparo, la referencia del día pasa a ser el capital nuevo (puede volver a
dispararse el mismo día). Motor: sim5.py (5 m) sin cambios en las reglas del OSC. Cierre al precio de apertura de la hora siguiente
al disparo, con 0,05% de deslizamiento (las comisiones las aplica _pnl_pct de osc1)."""
import sys, os
AQUI = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, AQUI)
import sim5, osc1, numpy as np, pandas as pd

class C5T(sim5.C5):
    def paso_hora(self, ts, Pd, ctx, alza):
        s = self.s; X = self.v.get('obj_dia')
        if X and s.get('eq_dia') and s.get('eq_prev') and s['eq_prev'] >= s['eq_dia'] * (1 + X):
            n = 0
            for m, c in list(s['coins'].items()):
                if c.get('fase') == 'pending': s['coins'][m] = dict(fase='idle'); continue
                if c.get('fase') != 'open' or m not in Pd: continue
                j = Pd[m]['pos'].get(str(ts))
                if j is None: continue
                px = float(Pd[m]['o'][j]) * (1 - c['side'] * 0.0005)
                self._cerrar(m, c, ts, px, 'objetivo_dia'); n += 1
            s['n_obj'] = s.get('n_obj', 0) + 1; s['eq_dia'] = s['cap']   # nueva referencia: capital ya realizado
        return super().paso_hora(ts, Pd, ctx, alza)

def correr(Pd, var, cap0, ini, fin):
    var = dict(var, cap0=cap0); car = C5T('T', var, np.random.default_rng(0))
    Pv = {m: P for m, P in Pd.items() if m != 'ETH'}; ctx, alza = osc1.contexto_btc(Pd['BTC'])
    horas = [t for t in Pd['BTC']['idx'] if t >= pd.Timestamp(ini) and t < pd.Timestamp(fin)]
    eq = pd.Series([car.paso_hora(pd.Timestamp(t), Pv, ctx, alza) for t in horas], index=pd.DatetimeIndex(horas))
    return eq, pd.DataFrame([c for _, c in car.cerrados]), car

if __name__ == '__main__':
    from multiprocessing import Pool
    mon = [m for m in sim5.config.MONEDAS if m != 'ETH']; B = sim5.BASE
    T = {'t12': ('2025-12-08', '2026-12-08', '2025-11-01', '2026-12-24'), 't2425': ('2024-01-01', '2025-12-01', '2023-11-01', '2025-12-08')}
    jobs = [(t, f, x) for t in T for f in ('sin_filtro', 'ATR175') for x in (0.03, 0.05, 0.10)]
    def go(a):
        t, f, x = a; ini, fin, l0, l1 = T[t]; v = dict(B, obj_dia=x, **({'atr_min': 1.75} if f == 'ATR175' else {}))
        Pd = sim5.cargar(mon, l0, l1); eq, cyc, car = correr(Pd, v, 1000.0, ini, fin)
        r = sim5.resumen(eq, cyc, 1000.0); return t, f, x, {k: float(w) for k, w in r.items()}, car.s.get('n_obj', 0), int((cyc.res == 'objetivo_dia').sum()), round(float(cyc[cyc.res == 'objetivo_dia'].usdt.sum()), 1)
    with Pool(2) as p:
        for r in p.imap_unordered(go, jobs): print(r, flush=True)
