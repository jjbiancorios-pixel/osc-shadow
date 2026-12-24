"""main.py — Bot Oscilación SHADOW. Solo observa y registra ciclos simulados (4 configuraciones en paralelo). No opera."""
import time, traceback, threading
from datetime import datetime, timezone, timedelta
import pandas as pd
import config, db, data, engine, reporte, tg

def log(*a): print(datetime.now(db.TZ_ARG).strftime("%d/%m %H:%M:%S"), *a, flush=True)

def procesar_moneda(m):
    df, fuente = data.velas_cerradas(m)
    P = engine.prep(df)
    try:   # 08/12: OSC1 (cartera simulada) usa las mismas velas de esta pasada
        import osc1; osc1.registrar(m, P)
    except Exception: log("osc1 registrar ERROR (no afecta al Shadow):", traceback.format_exc()[-200:])
    try:   # 18/12: PISTA B usa las velas 1h de todas las monedas (MONEDAS y CANDIDATAS)
        import pistab; pistab.registrar(m, df)
    except Exception: log("pistab registrar ERROR (no afecta al Shadow):", traceback.format_exc()[-200:])
    try:
        if m in config.MONEDAS:   # 05/12: se guarda SIEMPRE (aunque el módulo respiro esté apagado): TEND, detector y CONVEXO usan estas velas
            import respiro; respiro.guardar(m, df)
    except Exception: log("respiro guardar ERROR (no afecta al Shadow):", traceback.format_exc()[-200:])
    try:
        if m in config.CANDIDATAS: raise StopIteration
        import franco
        x = engine.BTC_CTX.get(str(df.index[-1])); franco.actualizar(m, df, P['rsi4'], x[0] if x else None, tg.enviar)
    except StopIteration: pass
    except Exception: log("franco ERROR (no afecta al Shadow):", traceback.format_exc()[-300:])
    n = len(df)
    ult = db.ultima_vela(m)
    ts_last = str(df.index[-1])
    if ult is None:
        # arranque: no se reconstruye el pasado (evita ciclos falsos); se empieza desde la última vela cerrada
        db.set_ultima_vela(m, ts_last, fuente)
        for k in config.configs_de(m): db.estado_set(m, k, engine.nuevo_estado())
        return 0
    nuevas = [j for j in range(n) if str(df.index[j]) > ult]
    if not nuevas: return 0
    if str(df.index[nuevas[0]]) != str(pd.Timestamp(ult) + pd.Timedelta(hours=1)):
        log(f"⚠️ {m}: hueco entre {ult} y {df.index[nuevas[0]]} — se reinician sus ciclos abiertos sin contarlos")
        for k in config.configs_de(m): db.estado_set(m, k, engine.nuevo_estado())
    cerrados = 0
    for k, cfg in config.configs_de(m).items():
        st = db.estado_get(m, k) or engine.nuevo_estado()
        for j in nuevas:
            c = engine.paso(st, P, j, cfg, config.L_FLUJO)
            if c:
                if c.get('L'):   # apalancamiento variable: el PnL se calcula con el apalancamiento real del ciclo
                    pv = -100.0 if c['res'] == 'liq' else float(engine.pnl_puntos(c['ent'], c['salida'], c['side'], c['L'], cfg['fee']))
                    pn = {L: pv for L in config.L_REPORTE}
                else:
                    pn = {L: (-100.0 if c['res'] == 'liq' else float(engine.pnl_puntos(c['ent'], c['salida'], c['side'], L, cfg['fee']))) for L in config.L_REPORTE}
                db.guardar_ciclo(k, m, c, pn[3], pn[5]); cerrados += 1
                if cfg.get('freno_n') and c['res'] in ('sl', 'liq'):
                    try:
                        tf = pd.Timestamp(c['fin']) + pd.Timedelta(hours=1); engine.FRENO_SL.setdefault(k, []).append(tf)
                        hasta = str(tf + pd.Timedelta(hours=cfg['freno_h']))
                        if engine.freno_activo(tf, cfg) and db.meta_get("freno_hasta_" + k) != hasta:
                            db.meta_set("freno_hasta_" + k, hasta)
                            tg.enviar(f"🟡 SHADOW {k}: FRENO activado ({cfg['freno_n']} SL en {cfg['freno_h']} h). No abre ciclos nuevos hasta {hasta[5:16]} UTC (los abiertos siguen).")
                    except Exception: log("freno ERROR (no afecta al Shadow):", traceback.format_exc()[-200:])
                if c['res'] in ('sl', 'liq'):
                    tg.enviar(f"🔴 SHADOW {k} {m} {'LARGO' if c['side']==1 else 'CORTO'} cerró por {c['res'].upper()} con {c['n_ent']} entradas: {pn[5]:+.1f}% margen a {c.get('L') or 5:.0f}x")
        db.estado_set(m, k, st)
    db.set_ultima_vela(m, ts_last, fuente)
    return cerrados

def actualizar_btc():
    """Carga el contexto de BTC (caída/suba 7d, 24h) para la protección de la config I y avisa por Telegram si cambia el estado."""
    try:
        df, _ = data.velas_cerradas("BTC")
        c = df["c"]
        dd = (c / c.rolling(168).max() - 1) * 100
        up = (c / c.rolling(168).min() - 1) * 100
        r24 = c.pct_change(24) * 100
        cfg = config.CONFIGS["I"]
        engine.BTC_CTX = engine.btc_contexto(df.index, dd, up, r24, cfg)
        ctxs = {}
        for _c in config.CONFIGS.values():
            if _c.get('btc_dd'):
                _k = (_c['btc_dd'], _c.get('btc_dd_rel', _c['btc_dd']))
                if _k not in ctxs: ctxs[_k] = engine.btc_contexto(df.index, dd, up, r24, _c)
        engine.BTC_CTXS = ctxs
        est = engine.btc_estado(df.index[-1], cfg)
        prev = db.meta_get("btc_estado", "ok")
        if est != prev:
            db.meta_set("btc_estado", est)
            txt = {"ok": "✅ BTC en condiciones normales: la config I vuelve a abrir largos y cortos.",
                   "sin_largos": "🟠 BTC cayó ≥5% desde su máx. de 7 días: la config I NO abre largos nuevos (cortos sí) hasta que BTC recupere a −4% o menos de caída.",
                   "stop": "🛑 BTC en condiciones EXTREMAS (fuera de lo visto en 200 días): la config I NO abre ciclos nuevos."}[est]
            tg.enviar(f"{txt}\nBTC: {dd.iloc[-1]:+.1f}% vs máx 7d · {up.iloc[-1]:+.1f}% vs mín 7d · {r24.iloc[-1]:+.1f}% en 24h")
    except Exception as e:
        log("⚠️ no se pudo actualizar el contexto de BTC (la protección de I queda sin bloquear):", str(e)[:100])

def cargar_freno():
    """Reconstruye desde la base la lista de SL de la config con freno (JF), para que el freno sobreviva a reinicios."""
    try:
        for k, cfg in config.CONFIGS.items():
            if cfg.get('freno_n'):
                engine.FRENO_SL[k] = sorted(pd.Timestamp(r['fin']) for r in db.ciclos(k) if r['res'] in ('sl', 'liq'))
    except Exception: log("freno carga ERROR:", traceback.format_exc()[-200:])

def ciclo_horario():
    try:
        import osc1; osc1.CACHE.clear()
    except Exception: pass
    actualizar_btc(); cargar_freno()
    try:
        import estado_btc; estado_btc.actualizar(tg.enviar)
    except Exception: log("estado_btc ERROR (no afecta al Shadow; JR usa reglas de J7 sin dato):", traceback.format_exc()[-300:])
    ok = cerrados = 0; fallidas = {}
    def intentar(mon):
        nonlocal ok, cerrados
        try: cerrados += procesar_moneda(mon); ok += 1; fallidas.pop(mon, None); return True
        except Exception as e: fallidas[mon] = str(e)[:90]; return False
    for mon in config.MONEDAS:
        intentar(mon); time.sleep(config.PAUSA_ENTRE_MONEDAS_S)
    # candidatas (solo observación): nunca generan alertas ni segunda ronda; las ausentes se reintentan 1 vez por día
    cand_ok = 0; cand_ausentes = []
    for mon in config.CANDIDATAS:
        try:
            k = "cand_ausente_" + mon; t = db.meta_get(k)
            if t and (datetime.now(timezone.utc) - datetime.fromisoformat(t)).total_seconds() < config.REINTENTO_AUSENTE_H * 3600:
                cand_ausentes.append(mon); continue
            try:
                cerrados += procesar_moneda(mon); cand_ok += 1; db.meta_set(k, "")
            except Exception:
                db.meta_set(k, datetime.now(timezone.utc).isoformat()); cand_ausentes.append(mon)
        except Exception: log("candidata ERROR (no afecta al Shadow):", mon, traceback.format_exc()[-200:])
        time.sleep(config.PAUSA_ENTRE_MONEDAS_S)
    db.meta_set("cand_ok", cand_ok); db.meta_set("cand_ausentes", ",".join(cand_ausentes))
    if fallidas:
        log(f"primera ronda: {len(fallidas)} monedas con error, se reintentan en {config.PAUSA_SEGUNDA_RONDA_S}s")
        time.sleep(config.PAUSA_SEGUNDA_RONDA_S)
        for mon in list(fallidas):
            intentar(mon); time.sleep(config.PAUSA_ENTRE_MONEDAS_S)
    # contador de pasadas seguidas con fallo por moneda; aviso solo al llegar al umbral (una vez)
    nuevas_alertas = []
    for mon in config.MONEDAS:
        k = "fallos_" + mon
        if mon in fallidas:
            n = int(db.meta_get(k, 0)) + 1; db.meta_set(k, n)
            if n == config.ALERTA_FALLOS_SEGUIDOS: nuevas_alertas.append(f"{mon}: {fallidas[mon]}")
        elif int(db.meta_get(k, 0)) > 0: db.meta_set(k, 0)
    if nuevas_alertas:
        tg.enviar("⚠️ SHADOW: sin datos de BingX en %d pasadas seguidas para:\n%s" % (config.ALERTA_FALLOS_SEGUIDOS, "\n".join(nuevas_alertas[:10])))
    try:
        if "respiro" not in config.MODULOS_APAGADOS: import respiro; respiro.actualizar(tg.enviar)
    except Exception: log("respiro ERROR (no afecta al Shadow):", traceback.format_exc()[-300:])
    try:
        if "r12" not in config.MODULOS_APAGADOS: import r12; r12.actualizar()
    except Exception: log("r12 ERROR (no afecta al Shadow):", traceback.format_exc()[-300:])
    try:
        if "q5" not in config.MODULOS_APAGADOS: import q5; q5.actualizar()
    except Exception: log("q5 ERROR (no afecta al Shadow):", traceback.format_exc()[-300:])
    try:
        import tend; tend.actualizar()
    except Exception: log("tend ERROR (no afecta al Shadow):", traceback.format_exc()[-300:])
    try:
        import tend_eb; tend_eb.actualizar(tg.enviar)
    except Exception: log("tend_eb ERROR (no afecta al Shadow):", traceback.format_exc()[-300:])
    try:   # CONVEXO (05/12): tendencia diaria con pirámide, stops H y X, solo observación
        import convexo; convexo.actualizar(tg.enviar)
    except Exception as e: log(f"convexo ERROR (no afecta al Shadow): {e}", traceback.format_exc()[-300:])
    try:   # MERCADO (05/12): registro diario de funding 30 d, Fear & Greed y cierres; solo registro (después de CONVEXO)
        import mercado; mercado.actualizar(tg.enviar)
    except Exception as e: log(f"mercado ERROR (no afecta al Shadow): {e}", traceback.format_exc()[-300:])
    try:   # OSC1 (08/12): OSC1, OSC1S, OSC1M y OSC1R como cartera con capital, tope, margen y frenos; solo observación
        import osc1; osc1.actualizar(tg.enviar)
    except Exception as e: log(f"osc1 ERROR (no afecta al Shadow): {e}", traceback.format_exc()[-300:])
    try:   # P2 (08/12): tendencia 4h BTC/ETH, P2_35 / P2_40 / P2_ORIG; solo observación
        import p2; p2.actualizar(tg.enviar)
    except Exception as e: log(f"p2 ERROR (no afecta al Shadow): {e}", traceback.format_exc()[-300:])
    try:   # EVENTOS (24/12, pedido de Juanjo): P2-35 + PISO + FUND30 sobre 1.000 virtuales; solo observación
        import eventos; eventos.actualizar(tg.enviar)
    except Exception as e: log(f"eventos ERROR (no afecta al Shadow): {e}", traceback.format_exc()[-300:])
    try:   # PISTA B (18/12, OK de Juanjo): vender rebotes con BTC -10% en 30 d, 4h, cartera de 10 cupos y 20 controles; solo observación
        import pistab; pistab.actualizar(tg.enviar)
    except Exception as e: log(f"pistab ERROR (no afecta al Shadow): {e}", traceback.format_exc()[-300:])
    try:
        if "explora" not in config.MODULOS_APAGADOS: import explora; explora.actualizar(tg.enviar)
    except Exception: log("explora ERROR (no afecta al Shadow):", traceback.format_exc()[-300:])
    try:
        import deteccion; deteccion.actualizar(tg.enviar)
    except Exception: log("deteccion ERROR (no afecta al Shadow):", traceback.format_exc()[-300:])
    try:
        import regimen; regimen.actualizar()
    except Exception: log("regimen ERROR (no afecta al Shadow):", traceback.format_exc()[-300:])
    try:
        import miedo; miedo.actualizar(tg.enviar)
    except Exception: log("miedo ERROR (no afecta al Shadow):", traceback.format_exc()[-300:])
    try:
        import maker; maker.actualizar()
    except Exception: log("maker ERROR (no afecta al Shadow):", traceback.format_exc()[-300:])
    try:
        import eth_cartera; eth_cartera.actualizar()
    except Exception: log("eth_cartera ERROR (no afecta al Shadow):", traceback.format_exc()[-300:])
    try:
        import eth_cartera; eth_cartera.actualizar_btc()
    except Exception: log("btc_cartera ERROR (no afecta al Shadow):", traceback.format_exc()[-300:])
    log(f"ciclo: {ok} monedas ok, {len(fallidas)} con error, {cerrados} ciclos cerrados · candidatas: {cand_ok} ok, {len(cand_ausentes)} sin datos")
    if fallidas: log("errores:", " | ".join(f"{k}: {v}" for k, v in list(fallidas.items())[:10]))
    return ok, len(fallidas), [f"{k}: {v}" for k, v in fallidas.items()]

def recolectar_mstrx():
    """Recolector aparte (solo lectura). Cualquier error se registra y NO afecta al Shadow."""
    try:
        import mstrx_datos
        avisos = mstrx_datos.recolectar()
        try:
            import mstrx_sim
            nc = mstrx_sim.procesar()
            if nc: log(f"mstrx_sim: {nc} ciclos cerrados")
        except Exception:
            log("mstrx_sim ERROR (no afecta al Shadow):", traceback.format_exc()[-400:])
        try:
            import patrones
            patrones.actualizar()
        except Exception:
            log("patrones ERROR (no afecta al Shadow):", traceback.format_exc()[-400:])
        if avisos:
            k = "mstrx_aviso"; hoy = datetime.now(db.TZ_ARG).strftime("%Y%m%d%H")
            if db.meta_get(k) != hoy[:8]:
                db.meta_set(k, hoy[:8]); tg.enviar("⚠️ MSTRX datos: " + " | ".join(avisos[:4]))
        log("mstrx:", "ok" if not avisos else "; ".join(avisos[:3]))
    except Exception:
        log("mstrx ERROR (no afecta al Shadow):", traceback.format_exc()[-400:])

def csv_velas(df):
    """CSV sin encabezado: t (ms UTC, apertura de la vela), o, h, l, c, v. Mismo formato que usa el análisis."""
    o = pd.DataFrame({"t": ((df.index - pd.Timestamp("1970-01-01")) // pd.Timedelta(milliseconds=1)).astype("int64"), "o": df.o.values, "h": df.h.values, "l": df.l.values, "c": df.c.values, "v": df.v.values})
    return o.to_csv(index=False, header=False).encode()

def enviar_velas_todas():
    import zipfile, io
    buf = io.BytesIO(); ok = []; mal = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for m in config.MONEDAS:
            try:
                df, _ = data.velas_cerradas(m); z.writestr(f"{m}USDT-1h.csv", csv_velas(df)); ok.append(m)
            except Exception as e: mal.append(f"{m}: {str(e)[:60]}")
            time.sleep(config.PAUSA_ENTRE_MONEDAS_S)
    tg.enviar_archivo("velas_1h_todas.zip", buf.getvalue(), f"Velas 1h cerradas: {len(ok)} monedas" + (f" · fallaron: {'; '.join(mal)}" if mal else ""))

def manejar(cmd):
    p = cmd.split(); c = p[0].lower().split("@")[0]
    if c in ("/estado", "/resumen"):
        d = None
        if len(p) > 1 and p[1].isdigit(): d = str(datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=int(p[1])))
        return reporte.texto_resumen(d, f"últimos {p[1]} días" if d else "acumulado")
    if c == "/resumen_r":   # 24/12: solo los ciclos cerrados desde que rige la medición realista
        d = db.meta_get("realista_desde")
        return reporte.texto_resumen(d, f"medición realista desde {d[:16] if d else '-'} UTC")
    if c == "/abiertos": return reporte.texto_abiertos()
    if c == "/csv": tg.enviar_archivo("ciclos_shadow.csv", reporte.csv_ciclos(), "Ciclos cerrados"); return "CSV enviado."
    if c == "/mstrx":
        import mstrx_datos; return mstrx_datos.resumen()
    if c == "/patrones":
        import patrones; return patrones.texto()
    if c == "/mstrx_res":
        import mstrx_sim; return mstrx_sim.texto_resumen()
    if c == "/mstrx_ciclos":
        import mstrx_sim; tg.enviar_archivo("mstrx_ciclos.csv", mstrx_sim.csv_ciclos(), "Ciclos simulados MSTRX/BTC"); return "CSV de ciclos MSTRX enviado."
    if c == "/mstrx_csv":
        import mstrx_datos
        for par, tf in (("MSTRX_BTC", "15M"), ("MSTRX_BTC", "60M"), ("MSTRX_BTC", "4H"), ("BTC_USDT", "60M"), ("BTC_USDT", "4H")):
            tg.enviar_archivo(f"{par}_{tf}.csv", mstrx_datos.csv_velas(par, tf), f"{par} {tf}")
        return "CSV de MSTRX enviados."
    if c == "/fr":
        import franco; return franco.texto()
    if c == "/fr_abiertos":
        import franco; return franco.texto_abiertos()
    if c == "/fr_csv":
        import franco; tg.enviar_archivo("francotirador.csv", franco.csv_senales(), "Señales del Francotirador"); return "CSV del Francotirador enviado."
    if c == "/op":
        import explora; return explora.registrar_op(p)
    if c in ("/expl", "/ops"):
        import explora; return explora.texto()
    if c == "/expl_csv":
        import explora; tg.enviar_archivo("explorador_y_ops.csv", explora.csv_todo(), "Explorador y operaciones"); return "CSV del explorador enviado."
    if c == "/det":
        import deteccion; return deteccion.texto()
    if c == "/det_csv":
        import deteccion; tg.enviar_archivo("detector.csv", deteccion.csv_todo(), "Detector propio: alertas y resultados"); return "CSV del detector enviado."
    if c == "/maker":
        import maker; return maker.texto()
    if c == "/maker_csv":
        import maker; tg.enviar_archivo("maker.csv", maker.csv_todo(), "MAKER: llenado de la 1a entrada como orden límite"); return "CSV de MAKER enviado."
    if c == "/miedo":
        import miedo; return miedo.texto()
    if c == "/miedo_hist":
        import miedo; return miedo.texto_hist(p[1] if len(p) > 1 else "BTC")
    if c == "/miedo_csv":
        import miedo; tg.enviar_archivo("miedo.csv", miedo.csv_todo(), "Acumulador por miedo: compras virtuales, histórico y F&G"); return "CSV de MIEDO enviado."
    if c == "/estado_btc":
        import estado_btc; return estado_btc.texto()
    if c == "/regimen":
        import regimen; return regimen.texto(len(p) > 1 and p[1].lower() == "todas")
    if c == "/regimen_csv":
        import regimen; tg.enviar_archivo("regimen.csv", regimen.csv_todo(), "Ciclos con régimen de BTC"); return "CSV de RÉGIMEN enviado."
    if c == "/cvx":
        import convexo; return convexo.texto()
    if c == "/cvx_csv":
        import convexo; tg.enviar_archivo("convexo.csv", convexo.csv_todo(), "CONVEXO: posiciones, señales frenadas y capital diario por variante"); return "CSV de CONVEXO enviado."
    if c == "/osc1":
        import osc1; return osc1.texto()
    if c == "/gemelo":
        import osc1; return osc1.texto_gemelo("GEMELO") + "\n\n" + osc1.texto_gemelo("GEMELO_SHOCK")
    if c == "/gemelo_reanudar":
        import osc1; return osc1.reanudar_gemelo()
    if c == "/osc1_csv":
        import osc1; tg.enviar_archivo("osc1.csv", osc1.csv_dias(), "OSC1: una fila por día y variante + ciclos con USDT"); return "CSV de OSC1 enviado."
    if c == "/ev":
        import eventos; return eventos.texto()
    if c == "/ev_csv":
        import eventos; tg.enviar_archivo("eventos.csv", eventos.csv_todo(), "EVENTOS: operaciones por pata y capital diario"); return "CSV de EVENTOS enviado."
    if c == "/p2":
        import p2; return p2.texto()
    if c == "/p2_csv":
        import p2; tg.enviar_archivo("p2.csv", p2.csv_todo(), "P2: operaciones y capital diario por variante"); return "CSV de P2 enviado."
    if c == "/pistab":
        import pistab; return pistab.texto()
    if c == "/pistab_csv":
        import pistab; tg.enviar_archivo("pistab.csv", pistab.csv_todo(), "PISTA B: operaciones (con controles y funding) y capital diario"); return "CSV de PISTA B enviado."
    if c == "/mercado":
        import mercado; return mercado.texto()
    if c == "/mercado_csv":
        import mercado; tg.enviar_archivo("mercado.csv", mercado.csv_todo(), "MERCADO: funding 30 días, Fear & Greed y cierres (una fila por día UTC)"); return "CSV de MERCADO enviado."
    if c == "/tend_eb":
        import tend_eb; return tend_eb.texto()
    if c == "/tend_eb_csv":
        import tend_eb; tg.enviar_archivo("tend_eb.csv", tend_eb.csv_senales(), "Tendencia ETH/BTC"); return "CSV de tendencia ETH/BTC enviado."
    if c == "/tend":
        import tend; return tend.texto()
    if c == "/tend_csv":
        import tend; tg.enviar_archivo("tend.csv", tend.csv_senales(), "TEND tendencia"); return "CSV de TEND enviado."
    if c == "/q5":
        import q5; return q5.texto()
    if c == "/q5_csv":
        import q5; tg.enviar_archivo("q5.csv", q5.csv_senales(), "Entrar en la 5ª"); return "CSV de Entrar en la 5ª enviado."
    if c == "/r12":
        import r12; return r12.texto()
    if c == "/r12_csv":
        import r12; tg.enviar_archivo("r12.csv", r12.csv_senales(), "Señales Riesgo 1 : Ganancia 2"); return "CSV de Riesgo 1:2 enviado."
    if c == "/resp":
        import respiro; return respiro.texto()
    if c == "/resp_csv":
        import respiro; tg.enviar_archivo("respiro_btc.csv", respiro.csv_senales(), "Señales del Respiro de BTC"); return "CSV del Respiro enviado."
    if c == "/cand":
        return texto_candidatas()
    if c == "/cand_csv":
        tg.enviar_archivo("candidatas.csv", reporte.csv_ciclos_cfg("JC"), "Ciclos de las monedas candidatas (JC)"); return "CSV de candidatas enviado."
    if c == "/btc":
        import eth_cartera; return eth_cartera.texto_btc()
    if c == "/eth":
        import eth_cartera; return eth_cartera.texto()
    if c == "/velas":
        m = p[1].upper() if len(p) > 1 else "BTC"
        if m not in config.MONEDAS: return f"Moneda no reconocida: {m}. Uso: /velas BTC"
        df, fuente = data.velas_cerradas(m)
        tg.enviar_archivo(f"{m}USDT-1h.csv", csv_velas(df), f"Velas 1h cerradas de {m} ({fuente}): {df.index[0]} a {df.index[-1]} UTC, {len(df)} velas")
        return f"Velas de {m} enviadas ({len(df)})."
    if c == "/liq":
        import liquid; return liquid.texto(p[1] if len(p) > 1 else None)
    if c == "/liq_csv":
        import liquid; tg.enviar_archivo("liquidaciones.zip", liquid.zip_todo(), "Liquidaciones, OI y funding grabados"); return "ZIP de liquidaciones enviado."
    if c in ("/velas_huellas", "/velas_hist", "/velas_rey"):
        import historico; return historico.comando(p)
    if c == "/velas_todas":
        threading.Thread(target=enviar_velas_todas, daemon=True).start()
        return "Armando el ZIP con las velas 1h de todas las monedas (tarda ~1 minuto)..."
    if c == "/ayuda": return "/velas [moneda] · /velas_todas · /velas_huellas · /velas_rey · /liq [moneda] · /liq_csv · /velas_hist MONEDA AAAA-MM-DD [días] · /eth · /btc · /cand · /cand_csv · /resumen [días] · /abiertos · /csv · /mstrx · /mstrx_csv · /mstrx_res · /mstrx_ciclos · /patrones · /fr · /fr_abiertos · /fr_csv · /resp · /resp_csv · /r12 · /r12_csv · /q5 · /q5_csv · /tend · /tend_csv · /expl · /expl_csv · /op · /det · /det_csv · /maker · /maker_csv · /regimen [todas] · /regimen_csv · /miedo · /miedo_hist [BTC|ETH] · /miedo_csv · /estado_btc · /tend_eb · /tend_eb_csv · /cvx · /cvx_csv · /mercado · /mercado_csv · /osc1 · /osc1_csv · /gemelo · /gemelo_reanudar · /p2 · /p2_csv · /pistab · /pistab_csv · /ev · /ev_csv · /resumen_r"
    return None

def texto_candidatas():
    """Resultado por moneda candidata (config JC, % del margen a 5x). Solo observación."""
    cs = db.ciclos("JC")
    por = {}
    for c in cs: por.setdefault(c['sym'], []).append(c)
    l = ["🔭 <b>Monedas candidatas</b> (J simulada, solo observación)"]
    aus = [x for x in (db.meta_get("cand_ausentes", "") or "").split(",") if x]
    l.append(f"Con datos: {db.meta_get('cand_ok', 0)} de {len(config.CANDIDATAS)} · sin datos de BingX: {', '.join(aus) if aus else 'ninguna'}")
    if not por: l.append("Todavía sin ciclos cerrados."); return "\n".join(l)
    tot = len(cs); win = sum(1 for c in cs if c['pnl5'] > 0); sl = sum(1 for c in cs if c['res'] in ('sl', 'liq'))
    l.append(f"Total: {tot} ciclos · win {100*win/tot:.0f}% · SL/liq {sl} · margen prom {sum(c['pnl5'] for c in cs)/tot:+.1f}%")
    l.append("")
    for s, v in sorted(por.items(), key=lambda x: -sum(c['pnl5'] for c in x[1])):
        w = sum(1 for c in v if c['pnl5'] > 0); sls = sum(1 for c in v if c['res'] in ('sl', 'liq'))
        l.append(f"{s}: {len(v)} ciclos · win {100*w/len(v):.0f}% · SL {sls} · {sum(c['pnl5'] for c in v)/len(v):+.1f}% margen prom")
    return "\n".join(l[:60])

def resumen_diario():
    hoy = datetime.now(db.TZ_ARG).strftime("%Y%m%d")
    _n = datetime.now(db.TZ_ARG)
    if (_n.hour, _n.minute) >= tuple(config.HORA_RESUMEN_ARG) and db.meta_get("resumen_enviado") != hoy:
        d = str(datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=24))
        tg.enviar(reporte.texto_resumen(d, "últimas 24h") + "\n\n" + reporte.texto_resumen(None, "acumulado"))
        tg.enviar_archivo(f"ciclos_shadow_{hoy}.csv", reporte.csv_ciclos(), "Ciclos cerrados (acumulado)")
        try:
            import mstrx_sim; tg.enviar(mstrx_sim.texto_resumen())
        except Exception: log("resumen mstrx ERROR:", traceback.format_exc()[-300:])
        try:
            import franco; tg.enviar(franco.texto())
        except Exception: log("resumen franco ERROR:", traceback.format_exc()[-300:])
        try:
            import importlib
            for _mod in ("respiro", "r12", "q5", "tend", "tend_eb", "explora", "liquid"):
                if _mod in config.MODULOS_APAGADOS: continue
                tg.enviar(importlib.import_module(_mod).texto())
        except Exception: log("resumen respiro ERROR:", traceback.format_exc()[-300:])
        try:
            import deteccion; tg.enviar(deteccion.texto())
            import maker; tg.enviar(maker.texto())
            import regimen; tg.enviar(regimen.texto())
            import miedo; tg.enviar(miedo.texto())
            import estado_btc; tg.enviar(estado_btc.texto())
        except Exception: log("resumen maker/regimen ERROR:", traceback.format_exc()[-300:])
        try:
            import eth_cartera; tg.enviar(eth_cartera.texto()); tg.enviar(eth_cartera.texto_btc())
        except Exception: log("resumen eth_cartera ERROR:", traceback.format_exc()[-300:])
        try:
            import convexo; tg.enviar(convexo.texto_corto())
        except Exception: log("resumen convexo ERROR:", traceback.format_exc()[-300:])
        try:
            import mercado; tg.enviar(mercado.texto_corto())
        except Exception: log("resumen mercado ERROR:", traceback.format_exc()[-300:])
        try:
            import osc1; tg.enviar(osc1.texto_corto())
        except Exception: log("resumen osc1 ERROR:", traceback.format_exc()[-300:])
        try:
            import p2; tg.enviar(p2.texto_corto())
        except Exception: log("resumen p2 ERROR:", traceback.format_exc()[-300:])
        try:
            import eventos; tg.enviar(eventos.texto_corto())
        except Exception: log("resumen eventos ERROR:", traceback.format_exc()[-300:])
        try:
            import pistab; tg.enviar(pistab.texto_corto())
        except Exception: log("resumen pistab ERROR:", traceback.format_exc()[-300:])
        db.meta_set("resumen_enviado", hoy)

def main():
    db.init()
    if not db.meta_get("realista_desde"):   # 24/12: inicio de la medición realista (TP_NO_EN_VELA_DCA / TRAIL_K_ATR)
        db.meta_set("realista_desde", str(datetime.now(timezone.utc).replace(tzinfo=None)))
    log("Bot Oscilación SHADOW arrancando. DB:", config.DB_PATH)
    try:
        if "liquid" not in config.MODULOS_APAGADOS:   # 23/12/2026: apagada por decisión de Juanjo
            import liquid; liquid.arrancar(log)
    except Exception: log("liquid ERROR al arrancar (no afecta al Shadow):", traceback.format_exc()[-300:])
    ok, fallos, errores = ciclo_horario()
    tg.enviar(f"🧪 <b>Bot Oscilación SHADOW</b> arrancó (sin dinero, sin órdenes).\nMonedas leídas: {ok}/{len(config.MONEDAS)}. Candidatas (solo observación, config JC): {len(config.CANDIDATAS)} monedas en prueba, /cand para verlas.\nConfigs: A–K en paralelo (D = B + trailing; E y F = fix22 con apalancamiento variable por ATR%; G y H = F con otra salida; I, J y K = B, D y G + protección por BTC; JF = J + freno (2 SL en 24h → pausa 24h); JT = J con piso de TP 0,40%; JX = J sin las 6 monedas con más SL; JZ = freno + TP 0,40% + sin esas 6 monedas; JS = J con SL 1,5%; JE5/JE6/JP5/JP4/JQ = J + cierre a equilibrio total o parcial según la entrada; JN7/JN8 = J con 7 u 8 entradas; BT1/BT2 = bot nuevo de BTC (Binance) en seguimiento virtual, comando /btc; BX = referencia del Bot BingX en ETH (alimenta /eth: cartera virtual 50/50 vs regla EMA200); JM15/JM20 = J con tope de 15 y 20 ciclos simultáneos (el reporte ahora usa tope 10 como el real); todas en observación).\n"
              + ("Con error: " + "; ".join(errores[:8]) if errores else "")
              + ("\nComandos: /resumen [días] /abiertos /csv" if config.ACEPTA_COMANDOS else "\nSolo envía (resumen diario 21:00 + CSV). Para comandos definí OSC_TELEGRAM_TOKEN."))
    recolectar_mstrx()
    proximo = None
    while True:
        try:
            ahora = datetime.now(timezone.utc)
            objetivo = ahora.replace(minute=0, second=25, microsecond=0)
            if objetivo <= ahora: objetivo += timedelta(hours=1)
            while datetime.now(timezone.utc) < objetivo:
                for cmd in tg.comandos():
                    r = manejar(cmd)
                    if r: tg.enviar(r)
                time.sleep(3 if config.ACEPTA_COMANDOS else 20)
            ciclo_horario(); resumen_diario(); recolectar_mstrx()
        except Exception:
            log("ERROR en bucle:", traceback.format_exc()[-600:]); time.sleep(30)

if __name__ == "__main__":
    main()
