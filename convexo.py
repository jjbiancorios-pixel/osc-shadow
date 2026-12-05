"""convexo.py — "CONVEXO": seguimiento de tendencia en velas DIARIAS, solo largos, con pirámide (solo observación, no opera).
Pedido de Juanjo del 04/12/2026 (ver claude/Spec_CONVEXO_Shadow_2026-12-04.md del proyecto). Bolsillo agresivo con pérdida chica y
acotada por operación y ganancias grandes posibles: el apalancamiento se agrega SOLO cuando la operación ya gana.
Reglas (todas las variantes):
  - ATR = promedio simple de 20 días del rango verdadero. Filtro general: solo se ABREN operaciones si el cierre de BTC > su SMA200.
  - Entrada al cierre diario: cierre > máximo de los N cierres anteriores. Unidad: qty = R × capital_moneda / (2 × ATR). Stop = entrada − 2 ATR.
  - Pirámide: cierre ≥ precio del último agregado + 1 ATR → +1 unidad (máx. 4). El stop pasa a máx(stop, agregado − 2 ATR); nunca baja.
  - Tope: nocional de la moneda (todas sus posiciones de la variante) ≤ 5 × capital_moneda.
  - Salidas: stop revisado con cada vela de 1 h (si abre por debajo, sale a la apertura = hueco); canal: cierre < mínimo de los 10 cierres anteriores.
  - Costos 0,07% por lado (entrada, agregados y salida) y funding 10% anual sobre el nocional, prorrateado por hora.
  - Capital virtual 1.000 USDT por variante, con interés compuesto (capital marcado a mercado para el tamaño).
Variantes: CVX_A (BTC, ETH; N=55; R=3%) · CVX_B (BTC, ETH; N=20/55/100, R=1% cada uno) · CVX_C (B + SOL, BNB, XRP, DOGE, ADA;
las 5 altcoins solo si BTC hizo un máximo de cierre de 55 días en los últimos 20 días). Señales frenadas por filtro: se registran sin posición.
Agregado 05/12 (claude/Spec_CONVEXO_Agregado_Dos_Stops_2026-12-05.md): cada variante corre 2 veces, 1.000 USDT cada una:
  _H = stop revisado cada hora (regla original).
  _X = híbrido: stop principal SOLO al cierre diario (cierre <= stop -> sale al cierre, 'stop_cierre') + stop de emergencia cada hora
       en stop_emerg = stop - 2 x ATR de entrada ('emerg'; si la vela 1h abre debajo, 'emerg_hueco'). stop_emerg sube con stop.
  Entradas, pirámide, tope, canal, costos y filtros idénticos en H y X: solo cambian las salidas.
Datos: velas 1d de BingX (respaldo Binance spot), una vez por día después de las 00:05 UTC; velas 1h del Shadow (respiro.CACHE) para el stop.
No reconstruye el pasado: arranca desde el último día cerrado. No usa claves, no opera. Todo error se registra y NO afecta al Shadow."""
import io, csv, json, time, requests, pandas as pd
from datetime import datetime, timezone, timedelta
import db, config

BINANCE_SPOT = "https://data-api.binance.vision"
CAP0 = 1000.0
FEE = 0.0007
FUND_ANUAL = 0.10
ATR_N = 20
SALIDA_N = 10
MAX_U = 4
TOPE_X = 5.0
ALTS = ("SOL", "BNB", "XRP", "DOGE", "ADA")
BASES = {
    "CVX_A": dict(monedas=("BTC", "ETH"), subs=(55,), R=0.03),
    "CVX_B": dict(monedas=("BTC", "ETH"), subs=(20, 55, 100), R=0.01),
    "CVX_C": dict(monedas=("BTC", "ETH") + ALTS, subs=(20, 55, 100), R=0.01),
}
TIPOS = ("H", "X")
VARIANTES = {f"{b}_{t}": dict(v, base=b, tipo=t) for b, v in BASES.items() for t in TIPOS}
TODAS = ("BTC", "ETH") + ALTS
HORA_MIN = (0, 5)

def init_tabla():
    with db._lock, db._con() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS cvx(id INTEGER PRIMARY KEY AUTOINCREMENT, variante TEXT, moneda TEXT, n_sub INTEGER,
            fecha_ent TEXT, px_ent REAL, atr_ent REAL, cap_moneda REAL, unidades INTEGER, lotes TEXT, stop REAL, ult_add REAL,
            estado TEXT, fecha_sal TEXT, px_sal REAL, motivo TEXT, usdt REAL, pct REAL, costos REAL, funding REAL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS cvx_eq(fecha TEXT, variante TEXT, eq REAL, PRIMARY KEY(fecha, variante))""")
        for col in ("tipo_stop TEXT", "stop_emerg REAL"):
            try: c.execute(f"ALTER TABLE cvx ADD COLUMN {col}")
            except Exception: pass
        # 05/12: las variantes del primer día (CVX_A/B/C) pasan a ser las de stop cada hora (_H)
        for b in ("CVX_A", "CVX_B", "CVX_C"):
            c.execute("UPDATE cvx SET variante=?, tipo_stop='H' WHERE variante=?", (b + "_H", b))
            c.execute("UPDATE OR IGNORE cvx_eq SET variante=? WHERE variante=?", (b + "_H", b))

# ---------------------------------------------------------------- datos (reemplazables en las pruebas)
def _get(url, params):
    return requests.get(url, params=params, timeout=20).json()

def diarias(m):
    """DataFrame (índice = fecha de apertura del día UTC) con o,h,l,c de velas 1d CERRADAS."""
    rows = []
    try:
        r = _get(f"{config.BINGX_URL}/openApi/swap/v3/quote/klines", {"symbol": f"{m}-USDT", "interval": "1d", "limit": 300})
        rows = [(int(k["time"]), float(k["open"]), float(k["high"]), float(k["low"]), float(k["close"])) if isinstance(k, dict)
                else (int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4])) for k in (r.get("data") or [])]
    except Exception: rows = []
    if len(rows) < 250:
        r = _get(f"{BINANCE_SPOT}/api/v3/klines", {"symbol": f"{m}USDT", "interval": "1d", "limit": 300})
        rows = [(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4])) for k in r] if isinstance(r, list) else []
    df = pd.DataFrame(rows, columns=["t", "o", "h", "l", "c"]).drop_duplicates("t").sort_values("t")
    df.index = pd.to_datetime(df.t, unit="ms")
    hoy = pd.Timestamp(datetime.now(timezone.utc).date())
    return df[df.index < hoy][["o", "h", "l", "c"]]

def horarias(m):
    import respiro
    return respiro.CACHE.get(m)

# ---------------------------------------------------------------- helpers
def _ind(df):
    pc = df["c"].shift()
    tr = pd.concat([df["h"] - df["l"], (df["h"] - pc).abs(), (df["l"] - pc).abs()], axis=1).max(axis=1)
    return df.assign(atr=tr.rolling(ATR_N).mean(), lo10=df["c"].rolling(SALIDA_N).min().shift())

def _abiertas(con, var=None):
    q = "SELECT * FROM cvx WHERE estado='abierta'" + (" AND variante=?" if var else "")
    out = []
    for r in con.execute(q, (var,) if var else ()).fetchall():
        d = dict(r); d["lotes"] = json.loads(d["lotes"] or "[]"); out.append(d)
    return out

def _qty(p): return sum(q for _, q in p["lotes"])
def _noc(p, px): return _qty(p) * px
def _no_real(p, px): return sum(q * (px - x) for x, q in p["lotes"])

def _capital(con, var, precios):
    real = con.execute("SELECT COALESCE(SUM(usdt),0) FROM cvx WHERE estado='cerrada' AND variante=?", (var,)).fetchone()[0]
    flot = sum(_no_real(p, precios.get(p["moneda"], p["px_ent"])) - (p["costos"] or 0) - (p["funding"] or 0) for p in _abiertas(con, var))
    return CAP0 + float(real) + flot

def _cerrar(con, p, fecha, px, motivo):
    costos = (p["costos"] or 0) + FEE * _qty(p) * px
    usdt = _no_real(p, px) - costos - (p["funding"] or 0)
    con.execute("UPDATE cvx SET estado='cerrada', fecha_sal=?, px_sal=?, motivo=?, usdt=?, pct=?, costos=? WHERE id=?",
                (fecha, px, motivo, usdt, 100 * usdt / p["cap_moneda"] if p["cap_moneda"] else None, costos, p["id"]))

# ---------------------------------------------------------------- 1) stops con velas de 1 h
def _stops_hora(con, H, desde, hasta):
    """Revisa las velas 1h cerradas con apertura en (desde, hasta]. Cobra funding por hora."""
    for p in _abiertas(con):
        df = H.get(p["moneda"])
        if df is None or not len(df): continue
        ini = max(pd.Timestamp(desde), pd.Timestamp(p["fecha_ent"]) + pd.Timedelta(days=1) - pd.Timedelta(hours=1)) if desde else pd.Timestamp(p["fecha_ent"]) + pd.Timedelta(days=1) - pd.Timedelta(hours=1)
        v = df[(df.index > ini) & (df.index <= pd.Timestamp(hasta))]
        fund = p["funding"] or 0
        X = p.get("tipo_stop") == "X"
        nivel = p["stop_emerg"] if X else p["stop"]
        for t, x in v.iterrows():
            fund += _qty(p) * float(x["c"]) * FUND_ANUAL / 8760
            if nivel is not None and float(x["l"]) <= nivel:
                hueco = float(x["o"]) < nivel
                p["funding"] = fund
                mot = ("emerg_hueco" if hueco else "emerg") if X else ("hueco" if hueco else "stop")
                _cerrar(con, p, str(t), float(x["o"]) if hueco else nivel, mot)
                break
        else:
            con.execute("UPDATE cvx SET funding=? WHERE id=?", (fund, p["id"]))

# ---------------------------------------------------------------- 2) lógica diaria
def _dia(con, D, fecha):
    """Procesa el cierre del día 'fecha' (Timestamp). D = {moneda: DataFrame diario con indicadores}."""
    btc = D["BTC"]; i = btc.index.get_loc(fecha)
    sma200 = btc["c"].rolling(200).mean().iloc[i]
    filtro200 = bool(sma200 == sma200 and btc["c"].iloc[i] > sma200)
    hi55 = btc["c"].rolling(55).max()
    filtro55 = bool((btc["c"].iloc[max(0, i - 19):i + 1] >= hi55.iloc[max(0, i - 19):i + 1]).any())
    precios = {m: float(df.loc[fecha, "c"]) for m, df in D.items() if fecha in df.index}
    fs = str(fecha.date())
    # a) salidas por canal y pirámide de las abiertas
    for p in _abiertas(con):
        df = D.get(p["moneda"])
        if df is None or fecha not in df.index or str(fecha.date()) <= p["fecha_ent"][:10]: continue
        x = df.loc[fecha]; c = float(x["c"]); a = float(x["atr"])
        if p.get("tipo_stop") == "X" and c <= p["stop"]:
            _cerrar(con, p, fs, c, "stop_cierre"); continue
        if x["lo10"] == x["lo10"] and c < float(x["lo10"]):
            _cerrar(con, p, fs, c, "canal"); continue
        if p["unidades"] < MAX_U and c >= p["ult_add"] + a:
            var = VARIANTES[p["variante"]]; cap_m = _capital(con, p["variante"], precios) / len(var["monedas"])
            q = var["R"] * cap_m / (2 * a)
            noc = sum(_noc(o, c) for o in _abiertas(con, p["variante"]) if o["moneda"] == p["moneda"])
            if noc + q * c <= TOPE_X * cap_m:
                p["lotes"].append([c, q])
                st = max(p["stop"], c - 2 * a)
                se = st - 2 * p["atr_ent"] if p.get("tipo_stop") == "X" else None
                con.execute("UPDATE cvx SET unidades=?, lotes=?, ult_add=?, stop=?, stop_emerg=?, costos=? WHERE id=?",
                            (p["unidades"] + 1, json.dumps(p["lotes"]), c, st, se, (p["costos"] or 0) + FEE * q * c, p["id"]))
    # b) entradas nuevas
    for vn, var in VARIANTES.items():
        cap = _capital(con, vn, precios); cap_m = cap / len(var["monedas"])
        ab = {(p["moneda"], p["n_sub"]) for p in _abiertas(con, vn)}
        for m in var["monedas"]:
            df = D.get(m)
            if df is None or fecha not in df.index: continue
            j = df.index.get_loc(fecha); c = float(df["c"].iloc[j]); a = float(df["atr"].iloc[j])
            if a != a: continue
            for N in var["subs"]:
                if (m, N) in ab or j < N: continue
                if not c > float(df["c"].iloc[j - N:j].max()): continue
                bloq = None if filtro200 else "filtro_btc200"
                if bloq is None and var["base"] == "CVX_C" and m in ALTS and not filtro55: bloq = "filtro_btc55"
                q = var["R"] * cap_m / (2 * a)
                if bloq is None:
                    noc = sum(_noc(o, c) for o in _abiertas(con, vn) if o["moneda"] == m)
                    if noc + q * c > TOPE_X * cap_m: bloq = "tope_5x"
                if bloq:
                    con.execute("INSERT INTO cvx(variante,moneda,n_sub,fecha_ent,px_ent,atr_ent,cap_moneda,unidades,lotes,estado,motivo,tipo_stop) VALUES(?,?,?,?,?,?,?,0,'[]','bloqueada',?,?)",
                                (vn, m, N, fs, c, a, cap_m, bloq, var["tipo"]))
                    continue
                se = c - 4 * a if var["tipo"] == "X" else None          # stop_emerg = stop − 2 × ATR de entrada
                con.execute("""INSERT INTO cvx(variante,moneda,n_sub,fecha_ent,px_ent,atr_ent,cap_moneda,unidades,lotes,stop,ult_add,estado,costos,funding,tipo_stop,stop_emerg)
                               VALUES(?,?,?,?,?,?,?,1,?,?,?,'abierta',?,0,?,?)""", (vn, m, N, fs, c, a, cap_m, json.dumps([[c, q]]), c - 2 * a, c, FEE * q * c, var["tipo"], se))
                ab.add((m, N))
    for vn in VARIANTES:
        con.execute("INSERT OR REPLACE INTO cvx_eq VALUES(?,?,?)", (fs, vn, _capital(con, vn, precios)))
    db_meta(con, "cvx_filtro", f"{int(filtro200)},{int(filtro55)},{float(btc['c'].iloc[i]):.0f},{float(sma200) if sma200 == sma200 else 0:.0f}")

def db_meta(con, k, v): con.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, str(v)))
def _meta(con, k):
    r = con.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone(); return r[0] if r else None

def actualizar(enviar=lambda m: None, ahora=None):
    """Llamar una vez por hora, después de procesar las monedas. 1) stops con las velas 1h nuevas; 2) una vez por día, el cierre diario."""
    init_tabla()
    ahora = ahora or datetime.now(timezone.utc)
    H = {m: horarias(m) for m in TODAS}
    ult_h = max((df.index[-1] for df in H.values() if df is not None and len(df)), default=None)
    with db._lock, db._con() as con:
        if ult_h is not None:
            desde = _meta(con, "cvx_ult1h")
            _stops_hora(con, H, desde, ult_h)
            db_meta(con, "cvx_ult1h", str(ult_h))
            if _meta(con, "cvx_inicio"):      # capital marcado a mercado con la última vela 1h (así /cvx y la peor caída están al día)
                ph = {m: float(df["c"].iloc[-1]) for m, df in H.items() if df is not None and len(df)}
                for vn in VARIANTES:
                    con.execute("INSERT OR REPLACE INTO cvx_eq VALUES(?,?,?)", (str(pd.Timestamp(ult_h).date()), vn, _capital(con, vn, ph)))
    if (ahora.hour, ahora.minute) < HORA_MIN: return
    ayer = pd.Timestamp((ahora - timedelta(days=1)).date())
    with db._lock, db._con() as con:
        ult = _meta(con, "cvx_ult_dia")
    if ult == str(ayer.date()): return
    D = {}
    for m in TODAS:
        try: D[m] = _ind(diarias(m))
        except Exception: pass
        time.sleep(0.2)
    if "BTC" not in D or ayer not in D["BTC"].index: return          # sin datos del día: se reintenta en la próxima pasada
    dias = [ayer] if ult is None else [t for t in D["BTC"].index if str(t.date()) > ult and t <= ayer]
    with db._lock, db._con() as con:
        for f in dias: _dia(con, D, f)
        db_meta(con, "cvx_ult_dia", str(ayer.date()))
        if ult is None: db_meta(con, "cvx_inicio", str(ayer.date()))

# ---------------------------------------------------------------- reportes
def _filas():
    init_tabla()
    with db._lock, db._con() as c:
        F = [dict(r) for r in c.execute("SELECT * FROM cvx ORDER BY fecha_ent, id").fetchall()]
        E = [dict(r) for r in c.execute("SELECT * FROM cvx_eq ORDER BY fecha").fetchall()]
        fil = _meta(c, "cvx_filtro"); ini = _meta(c, "cvx_inicio")
    return F, E, fil, ini

def _stats(F, E, vn):
    e = [x["eq"] for x in E if x["variante"] == vn]
    cap = e[-1] if e else CAP0; pk = CAP0; dd = 0.0
    for v in [CAP0] + e: pk = max(pk, v); dd = min(dd, v / pk - 1)
    return cap, dd

def _n(x): return f"{x:,.0f}".replace(",", ".")

def texto():
    F, E, fil, ini = _filas()
    if not ini: return "🚀 CONVEXO: todavía sin datos (procesa una vez por día, después de las 00:05 UTC)."
    l = [f"🚀 <b>CONVEXO</b> (tendencia diaria con pirámide, observación) · desde {ini}", "H = stop cada hora · X = stop al cierre diario + emergencia cada hora"]
    if fil:
        f200, f55, c, s = fil.split(",")
        l.append(("Filtro BTC/SMA200: ENCENDIDO" if f200 == "1" else "Filtro BTC/SMA200: APAGADO (BTC bajo su media de 200 días: no abre; normal en mercado bajista)")
                 + f" · BTC {_n(float(c))} / SMA200 {_n(float(s))}" + (" · máx. 55 d reciente: sí" if f55 == "1" else ""))
    l.append("")
    for b in BASES:
        p = []
        for t in TIPOS:
            cap, dd = _stats(F, E, f"{b}_{t}")
            p.append(f"{t}: {_n(cap)} ({100 * (cap / CAP0 - 1):+.1f}%) caída {100 * dd:.0f}%")
        l.append(f"<b>{b[-1]}</b>  " + " | ".join(p))
    for vn in VARIANTES:
        C = [x for x in F if x["variante"] == vn and x["estado"] == "cerrada"]
        A = [x for x in F if x["variante"] == vn and x["estado"] == "abierta"]
        B = [x for x in F if x["variante"] == vn and x["estado"] == "bloqueada"]
        if not (C or A or B): continue
        l.append(f"\n<b>{vn}</b>")
        if C:
            g = [x["usdt"] for x in C if x["usdt"] > 0]; q = [x["usdt"] for x in C if x["usdt"] <= 0]
            gm = sum(g) / len(g) if g else 0; pm = sum(q) / len(q) if q else 0
            mej = max(C, key=lambda x: x["usdt"])
            l.append(f"Cerradas {len(C)} · aciertos {100 * len(g) / len(C):.0f}% · ganancia media {gm:+.1f} · pérdida media {pm:+.1f}"
                     + (f" (ratio {gm / abs(pm):.1f})" if g and q and pm else "") + f" · mejor {mej['moneda']} {mej['usdt']:+.1f}")
        for x in A:
            l.append(f"  abierta {x['moneda']} N{x['n_sub']} · {x['unidades']} u. · entrada {x['px_ent']:g} · stop {x['stop']:g}"
                     + (f" · emerg {x['stop_emerg']:g}" if x.get("stop_emerg") is not None else ""))
        if B: l.append(f"Señales frenadas por filtro: {len(B)}")
    return "\n".join(l)

def texto_corto():
    F, E, _, ini = _filas()
    if not ini: return "🚀 CVX H vs X: sin datos todavía."
    return "🚀 CVX H vs X: " + " · ".join(f"{b[-1]} " + "/".join(_n(_stats(F, E, f'{b}_{t}')[0]) for t in TIPOS) for b in BASES)

COLS = ["id", "variante", "tipo_stop", "moneda", "n_sub", "fecha_ent", "px_ent", "atr_ent", "cap_moneda", "unidades", "lotes", "stop", "stop_emerg",
        "ult_add", "estado", "fecha_sal", "px_sal", "motivo", "usdt", "pct", "costos", "funding"]

def csv_todo():
    F, E, _, _ = _filas(); buf = io.StringIO(); w = csv.writer(buf)
    w.writerow([c if c != "atr_ent" else "atr_entrada" for c in COLS])
    for x in F: w.writerow([x.get(k) for k in COLS])
    w.writerow([]); w.writerow(["fecha", "variante", "capital_mtm"])
    for x in E: w.writerow([x["fecha"], x["variante"], round(x["eq"], 2)])
    return buf.getvalue().encode()
