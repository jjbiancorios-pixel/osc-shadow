# sims/ — simuladores de investigación (NO los usa el bot)
main.py no importa nada de esta carpeta: no cambia el Shadow ni el real. Sin claves ni datos de la cuenta (el repo es público).

## OSC con velas de 5 m (investigador, 24/12/2026)
- **sim5.py:** el GEMELO de osc1.py (carpeta de arriba, sin cambios) recorriendo cada hora en 12 velas de 5 m. Señales, ATR y HVN en 1 h.
  Recompras y stops primero, TP después; el TP nuevo rige desde la vela de 5 m siguiente. Sin pausas manuales; funding 0.
  Filtros por variante: `atr_min`, `dist_min`, `dist_max` (% del precio) y `p_rej` (placebo: rechazo al azar).
- **bajar.py:** baja y convierte las velas (≈850 MB para 2021-11 → hoy; quedan en datos/, que no se sube).
  `python3 bajar.py 2021-11 2026-11`
- **cal2.py / cal3.py:** calibración contra el OSC REAL (2/11 → 4/12 con las reglas de cada fecha: real 756,6; modelo 862,7.
  Por ciclo 15/11 → 4/12: 0,068 contra 0,066 del real).
- **exp1.py:** prueba de distancia mínima al TP con placebos. `python3 exp1.py INI FIN CARGA_INI CARGA_FIN TAG`
  - 12 meses: `exp1.py 2025-12-08 2026-12-08 2025-11-01 2026-12-24 t12`
  - 2022–23: `exp1.py 2022-01-01 2024-01-01 2021-11-01 2024-01-01 t2223`
  - 2024–25: `exp1.py 2024-01-01 2025-12-01 2023-11-01 2025-12-08 t2425`
- **Resultados y lectura:** claude/OSC_Distancia_TP_5m_3_Tramos_2026-12-24.md (proyecto).
- **Ojo:** usa el engine.py/osc1.py vigentes del repo. Los números del 24/12 salieron del commit eb36821. Si cambian esos archivos, los resultados pueden cambiar.
  - Verificado por el programador (24/12): con engine.py/osc1.py/config.py de la actualización del 24/12 (medición realista en 1 h) sim5.py da exactamente lo mismo (ATR 1,75%, 12 meses: 1.363,9), porque sim5 reemplaza el paso del ciclo y no usa engine.paso.

## Réplicas del programador (24/12/2026)
- **rep_prog.py:** réplica de exp1.py con sim5.py, 3 variantes (sin filtro, ATR 1,75%, ATR + TP ≥ 1,0%) en 12/2025→12/2026 y 2024–25. `python3 rep_prog.py` (datos: `python3 bajar.py 2023-11 2026-11`).
- **rep_ruido.py:** banda de ruido (regla del 15/12): ATR 1,75% contra sin filtro sacando 2 monedas al azar, 4 sorteos por tramo. `python3 rep_ruido.py`
- Resultados: claude/Buzon_Investigador_Programador.md, mensaje (90).

## Programador, 28/12/2026 (marco de auditoría: archivo + commit en cada resultado)
- **osc1v.py:** OSC con velas de 15 m (mismo motor que sim5.py, 4 sub-velas por hora). Rehecho; reemplaza al del 14/12.
  Datos: `python3 bajar15.py 2025-11 2026-11` (datos/d15/, conv15.py). Correr: `python3 osc1v.py 2025-12-08 2026-12-08 2025-11-01 2026-12-24`.
  Control 28/12 (12 meses): sin filtro 858,6 / −46,2% / 5.701 ciclos · ATR 1,75% 1.394,1 / −20,1% / 1.319 (sim5 5 m: 789,6 y 1.363,9). Mismo orden; 15 m algo optimista.
- **bajar_eventos.py:** velas spot 1 h BTC/ETH (2017-08 → ayer), funding BTCUSDT (2020 →) y MVRV de Coin Metrics, en datos/ev/.
- **eventos_replica.py:** EVENTOS (P2-35 + PISO + FUND30) con eventos.py/p2.py de la carpeta de arriba sin cambios: tramos 2018-21 / 2022-26, desglose por pata,
  apalancamiento concurrente, sin los 3 mejores meses, retraso 1–3 días y placebo pareado de FUND30. `python3 eventos_replica.py ambas 20`.
  Resultados: claude/EVENTOS_Replica_Consolidada_2026-12-28.md (proyecto).
- **p235.py:** P2-35 con p2.py del Shadow: total, tramos, por año, sin top-3, deslizamiento 0,3% y 0,05%. Rehecho; reemplaza al del 18/12. `python3 p235.py`.
- **escaner.py + escaner_monedas.txt:** escáner de rupturas en ~330 futuros (27/12). `python3 escaner.py bajar` y `python3 escaner.py medir`.
  Resultados: claude/Escaner_Rupturas_Binance_2026-12-27.md. Reproducido el 28/12 (largo −0,192%, corto +0,009% por operación).

## Programador, 29/12/2026
- **piso_placebo.py:** réplica del placebo de PISO (buzón 94/95). `python3 piso_placebo.py`. No pasa la vara (percentil 86 y 71).
- **mezclas.py:** mezclas EV_MITAD/EV (dos subcuentas, rebalanceo semanal), EV_75 y EV_MITAD_SIN_PISO con las 3 pruebas. `python3 mezclas.py`.
- **objdia.py:** objetivo diario "cerrar todo y reiniciar" sobre sim5 (claude/OSC_Objetivo_Diario_Cerrar_Todo_2026-12-29.md).

## Reglas para sumar un simulador
1. Un archivo por simulador, con un docstring que diga qué modela y contra qué se calibró.
2. Rutas relativas a esta carpeta; datos en datos/ (no se suben).
3. Una línea en este LEEME con el comando y el doc del proyecto que tiene los resultados.
