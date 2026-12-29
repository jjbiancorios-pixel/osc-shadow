"""eventos_replica.py — réplica consolidada de EVENTOS (P2-35 + PISO + FUND30 sobre el mismo capital) con el MISMO motor del Shadow.
Usa eventos.py y p2.py de la carpeta de arriba (actualización del 24/12/2026) sin cambios: MotorEv, correr().
Origen: réplica del programador del 23/12 (buzón 82) y estudio de caída del 24/12 (claude/EVENTOS_Bajar_Caida_2026-12-24.md).
Agrega (pedido de Juanjo 28/12, marco de auditoría):
  - desglose por pata (P2, PISO, FUND30) en USDT, con episodios;
  - apalancamiento y nocional máximos concurrentes (total y por pata);
  - tramos 2018-21 / 2022-26 y total;
  - placebo pareado de FUND30 (mismo número de episodios, días al azar con el mismo régimen de BTC: sobre/bajo su SMA 200 diaria);
  - sin los 3 mejores meses;
  - retraso de 1, 2 y 3 días en las señales diarias (MVRV y funding).
Costos: los del motor del Shadow (comisión FEE de p2.py, funding 10% anual en contra en las patas extra; quiebra con el mínimo de la hora).
Datos: python3 bajar_eventos.py (datos/ev/). Huso UTC.
Uso: python3 eventos_replica.py [EV|EV_MITAD|ambas] [sorteos_placebo=20]"""
import sys, os
import numpy as np, pandas as pd
AQUI = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.dirname(AQUI))
import eventos, p2
DEV = os.environ.get('SIMS_EV', os.path.join(AQUI, 'datos', 'ev'))
DESDE = '2018-08-01'          # P2 necesita la SMA 200 diaria: primeros meses de 2018 quedan de calentamiento


def datos():
    H = {'BTC': pd.read_pickle(f'{DEV}/btc.pkl'), 'ETH': pd.read_pickle(f'{DEV}/eth.pkl')}
    f = pd.read_pickle(f'{DEV}/fund.pkl'); fd = f.resample('D').sum(); F30 = fd.rolling(30).sum()[fd.rolling(30).count() >= 25]
    cm = pd.read_csv(f'{DEV}/mvrv.csv'); cm['d'] = pd.to_datetime(cm.time.str[:10]); MV = cm.set_index('d').CapMVRVCur.astype(float)
    return H, MV, F30


class MotorReg(eventos.MotorEv):
    """MotorEv + registro horario del nocional por pata (solo medición; no cambia ninguna regla)."""
    def __init__(self, var):
        super().__init__(var=var); self.reg = []
    def hora(self, t, velas):
        e = super().hora(t, velas)
        px = {m: v[3] for m, v in velas.items()}
        n_p2 = sum(self._qty(x) * px.get(k, x['partes'][-1][0]) for k, x in self.s['pos'].items())
        n_pi = sum(o['qty'] * px.get('BTC', o['px']) for o in self.s['ov'] if o['pata'] == 'PISO')
        n_fu = sum(o['qty'] * px.get('BTC', o['px']) for o in self.s['ov'] if o['pata'] == 'FUND30')
        self.reg.append((t, n_p2, n_pi, n_fu, self.s.get('eq') or e))
        return e


def correr(H, MV, F30, var, desde=DESDE):
    """Copia de eventos.correr con MotorReg (mismo orden: diario a las 00 UTC con datos del día anterior, hora, cierre de 4 h)."""
    D1 = H['BTC'].resample('1D').agg({'o': 'first', 'h': 'max', 'l': 'min', 'c': 'last'}).dropna()
    reg = p2.regimen_por_dia(D1)
    Q = {m: p2.indicadores_4h(df.resample('4h').agg({'o': 'first', 'h': 'max', 'l': 'min', 'c': 'last'}).dropna()) for m, df in H.items()}
    mot = MotorReg(var); eq = {}
    idx = H['BTC'].index; idx = idx[idx >= pd.Timestamp(desde)]
    arr = {m: df[['o', 'h', 'l', 'c']].to_numpy() for m, df in H.items()}
    pos = {m: {t: i for i, t in enumerate(df.index)} for m, df in H.items()}
    for t in idx:
        velas = {m: tuple(arr[m][pos[m][t]]) for m in H if t in pos[m]}
        if t.hour == 0 and 'BTC' in velas:
            d = t.normalize() - pd.Timedelta(days=1)
            mot.diario(t, velas['BTC'][0], MV.get(d), F30.get(d))
        e = mot.hora(t, velas)
        tc = t + pd.Timedelta(hours=1)
        if tc.hour % 4 == 0:
            ab = tc - pd.Timedelta(hours=4)
            filas = {m: q.loc[ab] for m, q in Q.items() if ab in q.index}
            if filas: e = mot.cuatro(tc, filas, p2.regimen_en(reg, tc))
        eq[tc] = e
    return mot, pd.Series(eq)


def stats(s, cap0=None):
    s = s[s > 0]
    if len(s) < 48: return dict(mens=float('nan'), dd=float('nan'), peor_mes=float('nan'))
    x = s / (cap0 or s.iloc[0]); n = (x.index[-1] - x.index[0]).days / 30.44
    m = x.resample('ME').last().pct_change().dropna()
    return dict(mens=round((x.iloc[-1] ** (1 / n) - 1) * 100, 2), dd=round((x / x.cummax() - 1).min() * 100, 1),
                peor_mes=round(m.min() * 100, 1), m10=round((m >= .10).mean() * 100), m20=round((m >= .20).mean() * 100))


def sin_top3(s):
    m = s.resample('ME').last().pct_change().dropna(); m = m.drop(m.nlargest(3).index)
    return round(((1 + m).prod() ** (1 / len(m)) - 1) * 100, 2), list(s.resample('ME').last().pct_change().dropna().nlargest(3).index.strftime('%Y-%m'))


def desglose(mot, eq):
    ov = pd.DataFrame(mot.ov_cerradas)
    last_px = None
    abiertas = mot.s['ov']
    tot = eq.iloc[-1] - eventos.CAP0
    filas = {}
    for pata in ('PISO', 'FUND30'):
        c = ov[ov.pata == pata] if len(ov) else ov
        filas[pata] = dict(episodios=len(c) + sum(o['pata'] == pata for o in abiertas), usdt_cerrado=round(float(c.usdt.sum()) if len(c) else 0.0, 1),
                           abiertas=sum(o['pata'] == pata for o in abiertas))
    filas['P2 (resto)'] = dict(usdt=round(tot - sum(v['usdt_cerrado'] for v in filas.values()), 1))
    for v in filas.values():
        u = v.get('usdt', v.get('usdt_cerrado')); v['%_de_la_ganancia'] = round(100 * u / tot, 1) if tot else None
    if len(ov):   # resultado de cada episodio en % del capital al entrar (comparable entre años; el USDT crece por el compuesto)
        ov['pct_cap'] = [100 * u / float(eq[eq.index <= pd.Timestamp(t)].iloc[-1]) if (eq.index <= pd.Timestamp(t)).any() else np.nan
                         for u, t in zip(ov.usdt, ov.fecha_ent)]
    return filas, ov


def apal(mot):
    r = pd.DataFrame(mot.reg, columns=['t', 'p2', 'piso', 'fund', 'cap']).set_index('t')
    r['tot'] = r[['p2', 'piso', 'fund']].sum(axis=1); lev = r.tot / r['cap']
    i = lev.idxmax()
    return dict(lev_max=round(float(lev.max()), 2), cuando=str(i), p2=round(r.p2[i] / r['cap'][i], 2), piso=round(r.piso[i] / r['cap'][i], 2),
                fund=round(r.fund[i] / r['cap'][i], 2), p99=round(float(lev.quantile(.99)), 2))


def placebo_fund(H, MV, F30, var, mot_base, n=20, seed=1):
    """FUND30 en fechas al azar: mismo número de episodios, mismo régimen (BTC sobre/bajo SMA 200 diaria el día de la señal), espaciado ≥60 d."""
    d1 = H['BTC'].c.resample('1D').last(); sma = d1.rolling(200).mean(); bajo = (d1 < sma)
    reales = [pd.Timestamp(o['fecha_ent']).normalize() - pd.Timedelta(days=1) for o in mot_base.ov_cerradas if o['pata'] == 'FUND30']
    reales += [pd.Timestamp(o['t']).normalize() - pd.Timedelta(days=1) for o in mot_base.s['ov'] if o['pata'] == 'FUND30']
    cand = {True: [d for d in bajo.index if d >= pd.Timestamp('2020-02-01') and d <= d1.index[-91] and bajo[d]],
            False: [d for d in bajo.index if d >= pd.Timestamp('2020-02-01') and d <= d1.index[-91] and not bajo[d] and sma[d] == sma[d]]}
    rng = np.random.default_rng(seed); out = []
    for k in range(n):
        dias = []
        for r in reales:
            pool = [d for d in cand[bool(bajo.get(r, False))] if all(abs((d - x).days) > 90 for x in dias)]
            dias.append(pool[rng.integers(len(pool))])
        f = pd.Series(1.0, index=F30.index); f.loc[[d for d in dias if d in f.index]] = -1.0
        _, e = correr(H, MV, f, var); out.append(stats(e)['mens'])
    return reales, out


def main():
    var_arg = sys.argv[1] if len(sys.argv) > 1 else 'ambas'; nplac = int(sys.argv[2]) if len(sys.argv) > 2 else 20
    H, MV, F30 = datos()
    print(f'Datos: BTC/ETH 1 h {H["BTC"].index[0]} → {H["BTC"].index[-1]} UTC · funding hasta {F30.index[-1].date()} · MVRV hasta {MV.index[-1].date()}')
    for var in (['EV', 'EV_MITAD'] if var_arg == 'ambas' else [var_arg]):
        print(f'\n===== {var} {eventos.VARIANTES[var]} =====', flush=True)
        mot, eq = correr(H, MV, F30, var)
        a, b, c = stats(eq), stats(eq[:'2021-12-31']), stats(eq['2022-01-01':])
        print(f'Total 2018-08→hoy: {a} | 2018-21: {b} | 2022-26: {c}')
        st3, top = sin_top3(eq); print(f'Sin los 3 mejores meses {top}: {st3}%/mes')
        fil, ov = desglose(mot, eq); print('Por pata:', fil)
        if len(ov): print(ov[['pata', 'fecha_ent', 'px_ent', 'fecha_sal', 'px_sal', 'motivo', 'usdt', 'pct_cap']].round(1).to_string(index=False))
        print('Abiertas al final:', [(o['pata'], o['t'][:10], round(o['px'])) for o in mot.s['ov']])
        print('Apalancamiento concurrente (nocional/capital):', apal(mot))
        for k in (1, 2, 3):
            m2, e2 = correr(H, MV.shift(k, freq='D'), F30.shift(k, freq='D'), var)
            print(f'Retraso {k} d: {stats(e2)}', flush=True)
        if nplac:
            reales, pl = placebo_fund(H, MV, F30, var, mot, nplac)
            pl = np.array(pl); real = a['mens']
            print(f'Placebo pareado FUND30 ({len(reales)} episodios, {nplac} sorteos): real {real}%/mes · mediana {np.nanmedian(pl):.2f} · '
                  f'máx {np.nanmax(pl):.2f} · sorteos ≥ real: {(pl >= real).sum()}/{nplac}', flush=True)


if __name__ == '__main__':
    main()
