"""p235.py — réplica de P2-35 (tendencia 4 h en BTC y ETH) con el MISMO motor del Shadow (p2.py de la carpeta de arriba, sin cambios).
Rehecho el 28/12/2026; reemplaza al p235.py del 18/12 que se perdió (resultados de entonces: claude/Replica_P2_35_Programador_2026-12-18.md).
Costos: FEE de p2.py (0,07% por lado) + deslizamiento en stops (slip, por defecto 0,3% como el marco de auditoría). Huso UTC.
Mide: total y por tramo (2018-21 / 2022-26), por año, sin los 3 mejores meses y con 0,05% de deslizamiento.
Datos: python3 bajar_eventos.py (datos/ev/btc.pkl, eth.pkl).
Uso: python3 p235.py [variante=P2_35]"""
import sys, os
import pandas as pd
AQUI = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.dirname(AQUI)); sys.path.insert(0, AQUI)
import p2
from eventos_replica import stats, sin_top3, DEV
DESDE = '2018-08-01'

if __name__ == '__main__':
    var = p2.VARIANTES[sys.argv[1] if len(sys.argv) > 1 else 'P2_35']
    H = {'BTC': pd.read_pickle(f'{DEV}/btc.pkl'), 'ETH': pd.read_pickle(f'{DEV}/eth.pkl')}
    print('Variante', var, '· datos hasta', H['BTC'].index[-1])
    for slip in (0.003, 0.0005):
        mot, eq = p2.correr(H, var, slip=slip, desde=DESDE)
        print(f'\n-- deslizamiento en stops {slip:.2%} --')
        print('Total:', stats(eq), '| 2018-21:', stats(eq[:'2021-12-31']), '| 2022-26:', stats(eq['2022-01-01':]))
        y = eq.resample('YE').last(); y = pd.concat([pd.Series([eq.iloc[0]]), y]).pct_change().dropna() * 100
        print('Por año %:', {str(k.year): round(v, 1) for k, v in y.items()})
        print('Sin los 3 mejores meses: %s %%/mes, meses %s' % sin_top3(eq))
