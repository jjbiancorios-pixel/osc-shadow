"""sim5.py — GEMELO del OSC REAL (usa engine.py, osc1.py y config.py de la carpeta de arriba, sin cambios) recorriendo cada hora en 12 velas de 5 m.
Señales, ATR y HVN en 1 h como el bot. Dentro de la hora: recompras y stops primero, TP después; el TP nuevo rige desde la vela de 5 m
siguiente a la recompra. Toque del TP: stop EN el TP al instante; trailing solo si la hora cierra 1 ATR más allá y no volvió al TP.
Sin pausas manuales. Funding 0 (regla común). Filtros: atr_min (%), dist_min (% del precio al TP), rechazo al azar (placebo)."""
import sys, os
import numpy as np, pandas as pd
AQUI = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.dirname(AQUI))
import engine, config, osc1
D5 = os.environ.get('SIMS_D5', os.path.join(AQUI, 'datos', 'd5'))
osc1.FUND_ANUAL = 0.0

def cargar(monedas, ini, fin):
    Pd = {}
    for m in monedas:
        f = f'{D5}/{m}.pkl'
        if not os.path.exists(f): continue
        d = pd.read_pickle(f); d = d[(d.index >= ini) & (d.index < fin)]
        if len(d) < 24 * 40: continue
        h = d.resample('1h').agg({'o': 'first', 'h': 'max', 'l': 'min', 'c': 'last', 'v': 'sum'}).dropna()
        P = engine.prep(h); P['pos'] = {str(t): i for i, t in enumerate(P['idx'])}
        # 12 sub-velas por hora
        g = d.index.floor('1h'); hi = h.index.get_indexer(g); k = ((d.index - g) / pd.Timedelta(minutes=5)).astype(int)
        S = np.full((len(h), 12, 4), np.nan)
        ok = hi >= 0
        S[hi[ok], k[ok]] = d[['o', 'h', 'l', 'c']].values[ok]
        P['s5'] = S; Pd[m] = P
    return Pd

class C5(osc1.Cartera):
    def __init__(self, nombre, var, rng=None):
        osc1.VARIANTES[nombre] = var
        super().__init__(nombre); self.rng = rng or np.random.default_rng(0)
        self.eq_h = []

    def _paso_ciclo(self, m, c, P, j, eq):
        v = self.v; S = P['s5'][j]; cl = P['c']
        if c['fase'] == 'pending':
            c.update(fase='open', ent=[float(P['o'][j])], t0=str(P['idx'][j]), mae1=0.0, trail=False, peak=None, stop=None, fund=0.0)
            c['tp'] = float(engine._tp_price(P, j, c['ent'], c['side'], v))
            c['dist0'] = abs(c['tp'] / c['ent'][0] - 1) * 100
        sd = c['side']; ent = c['ent']; atr = P['atr'][j - 1]; tx = v['trail_x']
        kk = v.get('trail_k', 0.0) * atr
        if c['trail']:
            for k in range(12):
                o_, h_, l_, c_ = S[k]
                if o_ != o_: continue
                if (sd == 1 and l_ <= c['stop']) or (sd == -1 and h_ >= c['stop']):
                    hueco = c['stop'] != c['tp'] and ((sd == 1 and o_ < c['stop']) or (sd == -1 and o_ > c['stop']))
                    return float(o_ if hueco else c['stop']), 'trail'
            c['peak'] = float(max(c['peak'], P['h'][j]) if sd == 1 else min(c['peak'], P['l'][j]))
            c['stop'] = float(max(c['tp'], c['peak'] - tx * atr) if sd == 1 else min(c['tp'], c['peak'] + tx * atr))
            return None
        toc = False
        for k in range(12):
            o_, h_, l_, c_ = S[k]
            if o_ != o_: continue
            if toc:   # stop en el TP colocado al tocar
                if (sd == 1 and l_ <= c['tp']) or (sd == -1 and h_ >= c['tp']): return float(c['tp']), 'tp'
                continue
            changed = False
            while len(ent) < v['max_e']:
                lvl = ent[-1] - sd * v['dca'] * atr
                if not ((sd == 1 and l_ <= lvl) or (sd == -1 and h_ >= lvl)): break
                if osc1._margen_usado(self.s) + c['m'] > osc1.MAX_MARGEN * eq: break
                ent.append(float(lvl)); changed = True
            ap = osc1._avgp(ent); worst = l_ if sd == 1 else h_
            w1 = float(np.mean([(worst / p - 1) * sd for p in ent]) * 100); c['mae1'] = min(c['mae1'], w1)
            if len(ent) >= v['max_e']:
                slp = ap * (1 - sd * v['sl_dist'] / 100)
                if (sd == 1 and l_ <= slp) or (sd == -1 and h_ >= slp):
                    ex = slp
                    if changed and ((sd == 1 and slp >= ent[-1]) or (sd == -1 and slp <= ent[-1])): ex = float(ent[-1])
                    return float(ex), 'sl'
            elif v.get('emerg'):
                ep = ap * (1 - sd * v['emerg'] / 100)
                if (sd == 1 and l_ <= ep) or (sd == -1 and h_ >= ep): return float(ep), 'sl_emerg'
            if osc1.LEV * w1 <= -95: return None, 'liq'
            if changed:
                c['tp'] = float(engine._tp_price(P, j, ent, sd, v)); continue   # TP nuevo desde la vela siguiente
            if (sd == 1 and h_ >= c['tp']) or (sd == -1 and l_ <= c['tp']):
                toc = True
                if (sd == 1 and c_ < c['tp']) or (sd == -1 and c_ > c['tp']): return float(c['tp']), 'tp'
        if toc:
            if (sd == 1 and cl[j] > c['tp'] + kk) or (sd == -1 and cl[j] < c['tp'] - kk):
                c.update(trail=True, peak=float(cl[j]))
                c['stop'] = float(max(c['tp'], c['peak'] - tx * atr) if sd == 1 else min(c['tp'], c['peak'] + tx * atr))
                return None
            return float(c['tp']), 'tp'
        return None

    def _senal(self, P, j, ts, ctx):
        side = super()._senal(P, j, ts, ctx)
        if not side: return 0
        v = self.v
        if v.get('atr_min') and P['atr'][j] / P['c'][j] * 100 < v['atr_min']: return 0
        if v.get('dist_min') or v.get('dist_max'):
            tp = engine._tp_price(P, j + 1, [float(P['c'][j])], side, v)   # mismo HVN que usará la apertura (hvn en j)
            dist = abs(tp / P['c'][j] - 1) * 100
            if v.get('dist_min') and dist < v['dist_min']: return 0
            if v.get('dist_max') and dist > v['dist_max']: return 0
        if v.get('p_rej') and self.rng.random() < v['p_rej']: return 0
        return side

    def _cerrar(self, m, c, ts, ex, res):
        cyc = super()._cerrar(m, c, ts, ex, res); cyc['sym'] = m; cyc['dist0'] = c.get('dist0'); return cyc

BASE = dict(osc1.VARIANTES['GEMELO']); BASE.pop('cap0'); BASE.update(pausa_total=None, pausa_real=None)

def correr(Pd, var, cap0=1000.0, ini=None, fin=None, seed=0, nombre='X'):
    var = dict(var, cap0=cap0)
    car = C5(nombre, var, np.random.default_rng(seed))
    Pv = {m: P for m, P in Pd.items() if m != 'ETH'}
    ctx, alza = osc1.contexto_btc(Pd['BTC'])
    horas = [t for t in Pd['BTC']['idx'] if (ini is None or t >= pd.Timestamp(ini)) and (fin is None or t < pd.Timestamp(fin))]
    eqs = []
    for ts in horas:
        eqs.append(car.paso_hora(pd.Timestamp(ts), Pv, ctx, alza))
    eq = pd.Series(eqs, index=pd.DatetimeIndex(horas))
    cyc = pd.DataFrame([c for _, c in car.cerrados])
    return eq, cyc, car

def resumen(eq, cyc, cap0):
    dd = (eq / eq.cummax() - 1).min() * 100
    mo = eq.resample('ME').last(); r = mo.pct_change(); r.iloc[0] = mo.iloc[0] / cap0 - 1
    return dict(final=round(eq.iloc[-1], 1), caida=round(dd, 1), ciclos=len(cyc), peor_mes=round(r.min() * 100, 1),
                meses_pos=int((r > 0).sum()), meses=len(r))
