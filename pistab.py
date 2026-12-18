"""pistab.py — PISTA B en el Shadow (OK de Juanjo del 18/12/2026, 15:43). Solo observación: no opera, no usa claves.
Reglas (las del informe conjunto, claude/Informe_Conjunto_2026-12-17.md, replicadas por los dos con códigos distintos):
  - Universo: monedas del Shadow (MONEDAS + CANDIDATAS). Elegible: promedio 30 días >= 10 M USD/día (volumen en USDT de Binance
    futuros) y >= 90 días cotizando. Se recalcula una vez por día UTC.
  - Régimen: retorno de 30 días de BTC con cierres diarios, conocido el día anterior: cierre(D-1)/cierre(D-31) - 1 < -10%.
  - Señal al cierre de cada vela de 4 h (00, 04, ..., 20 UTC): cierre > banda superior (SMA 20 + 2 desvíos) y RSI 14 > 70.
  - CORTO en la apertura de la hora siguiente. Objetivo: la SMA 20 de la vela de la señal. Stop: entrada + 2 ATR 14 (Wilder, 4 h).
    Máximo 192 h (8 días): sale al cierre de la última hora. Recorrido en velas de 1 h: si la hora toca stop y objetivo, gana el stop;
    si abre pasando el stop, sale a la apertura (hueco).
  - Una operación por moneda a la vez. Costos: 0,05% por lado + 0,05% de deslizamiento en stop y tiempo. Funding real (BingX;
    si falla, Binance), sumado al cerrar.
  - Cartera virtual 1.000 USDT: 10 cupos, cada uno 1/10 del capital realizado al entrar (1x), en orden de llegada.
  - Control: cada señal se compara con 20 monedas elegibles al azar, en la misma hora y del mismo lado, con stop de 2 ATR y objetivo
    a la misma distancia en ATR (cada una con su ATR). Sin funding (se mide el exceso de la regla sobre el mercado).
  - Vara (fijada el 17/12, antes de ver datos en vivo): 60 operaciones Y 3 meses solo sirven para DESCARTAR
    (neto <= 0 con funding, o sin exceso sobre el control, o caída de la cartera peor que -30%); 150 operaciones para discutir real.
  - Arranque: no reconstruye el pasado; empieza en el próximo cierre de 4 h.
Todo error se registra y NO afecta al Shadow."""
import io, csv, json, random, time, requests, pandas as pd, numpy as np
from datetime import datetime, timezone

CAP0 = 1000.0
FEE = 0.0005
SLIP = 0.0005
MAXH = 192
CUPOS = 10
N_CTL = 20
RSI_MIN = 70.0
BB_K = 2.0
STOP_ATR = 2.0
REG_MAX = -0.10
VOL_MIN = 10e6
DIAS_MIN = 90
VARA_DESCARTE = (60, 90)   # operaciones, días
VARA_REAL = 150

CACHE = {}   # moneda -> DataFrame 1h cerrado (lo llena main.procesar_moneda en cada pasada)
def registrar(m, df): CACHE[m] = df


# ================================================================ indicadores (iguales a la réplica /home/claude/ab/base.py)
def barras_4h(df):
    """1h (índice = apertura UTC) -> 4h alineadas a 00:00 UTC, solo barras completas (4 horas)."""
    g = df.index.floor("4h")
    a = df.groupby(g).agg(o=("o", "first"), h=("h", "max"), l=("l", "min"), c=("c", "last"))
    n = df.groupby(g).size()
    return a[n == 4]

def _wilder(x, n=14): return x.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()

def indicadores(b):
    c = b["c"]; pc = c.shift()
    tr = pd.concat([b["h"] - b["l"], (b["h"] - pc).abs(), (b["l"] - pc).abs()], axis=1).max(axis=1)
    d = c.diff()
    up = d.where(d.isna(), d.clip(lower=0)); dn = d.where(d.isna(), (-d).clip(lower=0))
    rsi = 100 - 100 / (1 + _wilder(up) / _wilder(dn))
    return b.assign(atr=_wilder(tr), sma=c.rolling(20).mean(), sd=c.rolling(20).std(ddof=0), rsi=rsi)

def r30_btc(d1, dia):
    """Retorno 30 d de BTC conocido el día anterior al día 'dia' (índice de d1 = apertura del día UTC, días cerrados)."""
    a = d1["c"].get(dia - pd.Timedelta(days=1)); b = d1["c"].get(dia - pd.Timedelta(days=31))
    return None if a is None or b is None else float(a) / float(b) - 1


# ================================================================ motor puro (sin I/O): el mismo para el Shadow y la réplica
def _ret(e, px, tipo): return -(px / e - 1) - 2 * FEE - (SLIP if tipo != "objetivo" else 0.0)

class Motor:
    def __init__(self, st=None):
        self.s = st or dict(cap=CAP0, eq=CAP0, peak=CAP0, dd=0.0, abiertas=[], pend=[], nid=1, n_senales=0, n_sin_cupo=0)
        self.cerradas = []; self.salidas = []; self.nuevas = []

    # ---- una hora (velas: moneda -> (o, h, l, c) de la hora t)
    def hora(self, t, velas):
        t = str(t); s = self.s
        # 1) entradas pendientes con apertura en esta hora
        quedan = []
        for p in s["pend"]:
            if p["h0"] != t: quedan.append(p); continue
            v = velas.get(p["m"])
            if not v or not v[0] > 0: continue
            e = v[0]; d = e - p["sma"]
            if d <= 0: continue                                  # el objetivo ya no está por debajo de la entrada
            tr = dict(id=s["nid"], m=p["m"], t_senal=p["t_senal"], h0=t, e=e, stop=e + STOP_ATR * p["atr"], tgt=e - d,
                      dA=d / p["atr"], rsi=p["rsi"], horas=0, ult=e, cartera=False, nocional=0.0, ctl=[])
            s["nid"] += 1
            for c in p["ctl"]:
                vc = velas.get(c["m"])
                if vc and vc[0] > 0:
                    ec = vc[0]; tr["ctl"].append(dict(m=c["m"], e=ec, stop=ec + STOP_ATR * c["atr"], tgt=ec - tr["dA"] * c["atr"], horas=0, ult=ec, ret=None))
            # cartera: cupo libre y capital positivo (capital realizado al entrar, como la réplica)
            if sum(1 for x in s["abiertas"] if x["cartera"] and "t_sal" not in x) < CUPOS and s["cap"] > 0:
                tr["cartera"] = True; tr["nocional"] = s["cap"] / CUPOS
            else:
                s["n_sin_cupo"] += 1
            s["abiertas"].append(tr); self.nuevas.append(tr)
        s["pend"] = quedan
        # 2) recorrer la hora: operaciones de la señal y sus controles
        # la operación de la señal y sus controles siguen por separado: la fila se registra cuando terminaron todos
        siguen = []
        for tr in s["abiertas"]:
            for c in tr["ctl"]:
                if c["ret"] is None: self._paso(c, velas.get(c["m"]))
            if "t_sal" not in tr and self._paso(tr, velas.get(tr["m"])):
                tr["t_sal"] = t; self.salidas.append(tr)
                if tr["cartera"]: s["cap"] += tr["nocional"] * tr["ret"]
            if "t_sal" in tr and all(c["ret"] is not None for c in tr["ctl"]): self.cerradas.append(tr)
            else: siguen.append(tr)
        s["abiertas"] = siguen
        # 3) capital marcado al cierre y caída
        u = sum(x["nocional"] * _ret(x["e"], x["ult"], "x") for x in siguen if x["cartera"] and "t_sal" not in x)
        s["eq"] = s["cap"] + u; s["peak"] = max(s["peak"], s["eq"]); s["dd"] = min(s["dd"], s["eq"] / s["peak"] - 1)

    @staticmethod
    def _paso(x, v):
        """Una hora de una operación corta. Devuelve True si cerró (deja x['ret'], x['px'], x['tipo'])."""
        x["horas"] += 1
        if v:
            o, h, l, c = v
            if h >= x["stop"]:
                x["px"] = max(x["stop"], o); x["tipo"] = "stop"
            elif l <= x["tgt"]:
                x["px"] = x["tgt"]; x["tipo"] = "objetivo"
            x["ult"] = c
        if "tipo" not in x and x["horas"] >= MAXH:
            x["px"] = x["ult"]; x["tipo"] = "tiempo"
        if "tipo" in x:
            x["ret"] = _ret(x["e"], x["px"], x["tipo"]); return True
        return False

    # ---- cierre de una vela de 4 h: info = moneda -> fila con c, sma, sd, rsi, atr; elig = monedas elegibles; reg = r30 de BTC
    def cuatro(self, tc, info, elig, reg, semilla=None):
        tc = pd.Timestamp(tc); s = self.s
        if reg is None or reg >= REG_MAX: return
        ocupadas = {x["m"] for x in s["abiertas"] if "t_sal" not in x} | {p["m"] for p in s["pend"]}
        validas = [m for m in elig if m in info and info[m]["atr"] == info[m]["atr"] and info[m]["atr"] > 0]
        for m in sorted(validas):
            f = info[m]
            if not (f["c"] > f["sma"] + BB_K * f["sd"] and f["rsi"] > RSI_MIN): continue
            s["n_senales"] += 1
            if m in ocupadas: continue
            rng = random.Random(f"{tc}{m}{semilla}")
            otras = [k for k in validas if k != m]
            ctl = [dict(m=k, atr=float(info[k]["atr"])) for k in rng.sample(otras, min(N_CTL, len(otras)))]
            s["pend"].append(dict(m=m, t_senal=str(tc), h0=str(tc), sma=float(f["sma"]), atr=float(f["atr"]), rsi=float(f["rsi"]), ctl=ctl))
            ocupadas.add(m)


# ================================================================ I/O del Shadow
def _db():
    import db; return db

def _get(url, params):
    return requests.get(url, params=params, timeout=20).json()

def _monedas():
    import config; return list(dict.fromkeys(list(config.MONEDAS) + list(config.CANDIDATAS)))

def elegibles(dia):
    """Una vez por día UTC: volumen en USDT de Binance futuros (30 días cerrados) y antigüedad. Respaldo: BingX (volumen x cierre)."""
    db = _db(); k = "pb_elig_" + str(dia.date())
    v = db.meta_get(k)
    if v: return json.loads(v)
    import config
    out = {}
    for m in _monedas():
        try:
            r = _get(f"{config.BINANCE_URL}/fapi/v1/klines", {"symbol": f"{m}USDT", "interval": "1d", "limit": 120})
            rows = [(int(x[0]), float(x[7])) for x in r] if isinstance(r, list) else []
            if not rows:
                r = _get(f"{config.BINGX_URL}/openApi/swap/v3/quote/klines", {"symbol": f"{m}-USDT", "interval": "1d", "limit": 120})
                rows = [(int(x["time"]), float(x["volume"]) * float(x["close"])) if isinstance(x, dict) else (int(x[0]), float(x[5]) * float(x[4]))
                        for x in (r.get("data") or [])]
            d = pd.Series({pd.Timestamp(t, unit="ms"): q for t, q in rows}).sort_index()
            d = d[d.index < dia]
            out[m] = bool(len(d) >= DIAS_MIN and d.iloc[-30:].mean() >= VOL_MIN)
        except Exception:
            out[m] = False
        time.sleep(0.25)
    db.meta_set(k, json.dumps(out))
    return out

def funding(m, desde, hasta):
    """Suma de las tasas de funding liquidadas en (desde, hasta]. Corto: cobra si es positiva. BingX y, si falla, Binance."""
    import config
    t0 = int(pd.Timestamp(desde).timestamp() * 1000); t1 = int(pd.Timestamp(hasta).timestamp() * 1000)
    try:
        r = _get(f"{config.BINGX_URL}/openApi/swap/v2/quote/fundingRate", {"symbol": f"{m}-USDT", "startTime": t0, "endTime": t1, "limit": 1000})
        x = r.get("data") or []
        if x: return sum(float(z["fundingRate"]) for z in x if t0 < int(z["fundingTime"]) <= t1), "bingx"
    except Exception: pass
    try:
        r = _get(f"{config.BINANCE_URL}/fapi/v1/fundingRate", {"symbol": f"{m}USDT", "startTime": t0 + 1, "endTime": t1, "limit": 1000})
        if isinstance(r, list): return sum(float(z["fundingRate"]) for z in r), "binance"
    except Exception: pass
    return 0.0, "sin_dato"

def init_tabla():
    db = _db()
    with db._lock, db._con() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS pb_ops(id INTEGER PRIMARY KEY, moneda TEXT, t_senal TEXT, entrada TEXT, px_ent REAL,
            stop REAL, objetivo REAL, rsi REAL, salida TEXT, px_sal REAL, motivo TEXT, horas INTEGER, ret REAL, funding REAL,
            fuente_fund TEXT, neto REAL, ctl_media REAL, ctl_n INTEGER, cartera INTEGER, usdt REAL)""")
        c.execute("CREATE TABLE IF NOT EXISTS pb_eq(fecha TEXT PRIMARY KEY, eq REAL, cap REAL, abiertas INTEGER)")

def _st_get():
    v = _db().meta_get("pb_st"); return json.loads(v) if v else None

def actualizar(enviar=lambda m: None):
    """Llamar una vez por hora, después de procesar las monedas."""
    db = _db(); init_tabla()
    btc = CACHE.get("BTC")
    if btc is None or not len(btc): return
    ult = btc.index[-1]; prev = db.meta_get("pb_ult1h")
    if prev is None:                                       # arranque: sin pasado
        db.meta_set("pb_ult1h", str(ult)); db.meta_set("pb_inicio", str(ult + pd.Timedelta(hours=1)))
        db.meta_set("pb_st", json.dumps(Motor().s)); return
    if pd.Timestamp(prev) >= ult: return
    mot = Motor(_st_get())
    horas = [t for t in btc.index if t > pd.Timestamp(prev)]
    d1 = None
    for t in horas:
        velas = {}
        for m, df in CACHE.items():
            if t in df.index:
                r = df.loc[t]; velas[m] = (float(r["o"]), float(r["h"]), float(r["l"]), float(r["c"]))
        mot.hora(t, velas)
        tc = t + pd.Timedelta(hours=1)
        if tc.hour % 4 == 0:
            if d1 is None:
                import convexo; d1 = convexo.diarias("BTC")
            ab = tc - pd.Timedelta(hours=4); info = {}
            for m, df in CACHE.items():
                q = indicadores(barras_4h(df[df.index < tc]))
                if ab in q.index: info[m] = q.loc[ab].to_dict()
            reg = r30_btc(d1, ab.normalize())
            el = elegibles(ab.normalize()); elig = [m for m, ok in el.items() if ok]
            mot.cuatro(tc, info, elig, reg)
            db.meta_set("pb_regimen", f"{reg if reg is not None else ''},{ab.normalize().date()}")
    # registrar cerradas (con funding real) y avisos
    with db._lock, db._con() as con:
        for x in mot.salidas:
            f, fu = funding(x["m"], x["h0"], pd.Timestamp(x["t_sal"]) + pd.Timedelta(hours=1))
            x["fund"] = f; x["fuente_fund"] = fu
            if x["cartera"]: mot.s["cap"] += x["nocional"] * f          # el capital ya sumó el retorno sin funding
        for x in mot.cerradas:
            f = x.get("fund", 0.0); fu = x.get("fuente_fund", "sin_dato"); neto = x["ret"] + f
            cr = [c["ret"] for c in x["ctl"] if c.get("ret") is not None and c["ret"] == c["ret"]]
            con.execute("INSERT OR REPLACE INTO pb_ops VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (x["id"], x["m"], x["t_senal"], x["h0"], x["e"], x["stop"], x["tgt"], x["rsi"], x["t_sal"], x["px"], x["tipo"],
                         x["horas"], x["ret"], f, fu, neto, float(np.mean(cr)) if cr else None, len(cr), int(x["cartera"]),
                         x["nocional"] * neto if x["cartera"] else None))
        dia = str((ult + pd.Timedelta(hours=1)).date())
        con.execute("INSERT OR REPLACE INTO pb_eq VALUES(?,?,?,?)", (dia, mot.s["eq"], mot.s["cap"], sum(1 for x in mot.s["abiertas"] if "t_sal" not in x)))
    if mot.nuevas:
        enviar("🅱️ PISTA B (Shadow): " + ", ".join(f"{x['m']} CORTO {x['e']:.6g} (obj {x['tgt']:.6g}, stop {x['stop']:.6g})"
                                                   + ("" if x["cartera"] else " · sin cupo") for x in mot.nuevas))
    for x in mot.salidas:
        enviar(f"🅱️ PISTA B {x['m']} cerró por {x['tipo']}: {100 * x['ret']:+.2f}% sin funding" + (" (en cartera)" if x["cartera"] else ""))
    db.meta_set("pb_st", json.dumps(mot.s)); db.meta_set("pb_ult1h", str(ult))


# ---------------------------------------------------------------- reportes
def _ops():
    db = _db(); init_tabla()
    with db._lock, db._con() as c:
        O = [dict(r) for r in c.execute("SELECT * FROM pb_ops ORDER BY id").fetchall()]
        E = [dict(r) for r in c.execute("SELECT * FROM pb_eq ORDER BY fecha").fetchall()]
    return O, E

def texto():
    db = _db(); ini = db.meta_get("pb_inicio"); st = _st_get()
    if not ini or not st: return "🅱️ PISTA B: todavía sin datos."
    O, E = _ops()
    dias = max((pd.Timestamp(datetime.now(timezone.utc).replace(tzinfo=None)) - pd.Timestamp(ini)).total_seconds() / 86400, 0)
    l = [f"🅱️ <b>PISTA B</b> (vender rebotes con BTC −10% en 30 d · observación) · desde {ini[:16]} UTC ({dias:.0f} días)"]
    rg = db.meta_get("pb_regimen")
    if rg and rg.split(",")[0]:
        r = float(rg.split(",")[0]); l.append(f"BTC 30 d: {100 * r:+.1f}% → {'ACTIVA (baja)' if r < REG_MAX else 'apagada (no hay baja)'}")
    l.append(f"Cartera: {st['eq']:.0f} ({100 * (st['eq'] / CAP0 - 1):+.1f}%) · caída máx {100 * st['dd']:.1f}% · abiertas {sum(1 for x in st['abiertas'] if 't_sal' not in x)} · señales {st['n_senales']} · sin cupo {st['n_sin_cupo']}")
    for x in [x for x in st["abiertas"] if "t_sal" not in x]:
        l.append(f"  {x['m']} corto {x['e']:.6g} · {x['horas']} h · obj {x['tgt']:.6g} · stop {x['stop']:.6g}" + ("" if x["cartera"] else " (fuera de cartera)"))
    if O:
        n = len(O); neto = np.mean([o["neto"] for o in O]) * 100
        ex = [o["ret"] - o["ctl_media"] for o in O if o["ctl_media"] is not None]
        l.append(f"Operaciones cerradas: {n} · acierto {100 * np.mean([o['neto'] > 0 for o in O]):.0f}% · neto medio {neto:+.2f}% (con funding)"
                 + (f" · exceso sobre el control {100 * np.mean(ex):+.2f}%" if ex else ""))
    n = len(O)
    l.append(f"Vara: descartar con {VARA_DESCARTE[0]} operaciones y {VARA_DESCARTE[1]} días ({n}/{VARA_DESCARTE[0]}, {dias:.0f}/{VARA_DESCARTE[1]}) · discutir real con {VARA_REAL}")
    return "\n".join(l)

def texto_corto():
    st = _st_get()
    if not st: return "🅱️ PISTA B: sin datos"
    O, _ = _ops()
    return f"🅱️ PISTA B: cartera {st['eq']:.0f} ({100 * (st['eq'] / CAP0 - 1):+.1f}%) · {len(O)} cerradas · {sum(1 for x in st['abiertas'] if 't_sal' not in x)} abiertas"

def csv_todo():
    O, E = _ops(); b = io.StringIO(); w = csv.writer(b)
    cols = ["id", "moneda", "t_senal", "entrada", "px_ent", "stop", "objetivo", "rsi", "salida", "px_sal", "motivo", "horas", "ret", "funding",
            "fuente_fund", "neto", "ctl_media", "ctl_n", "cartera", "usdt"]
    w.writerow(cols)
    for x in O: w.writerow([x[k] for k in cols])
    w.writerow([]); w.writerow(["fecha", "capital_mtm", "capital_realizado", "abiertas"])
    for x in E: w.writerow([x["fecha"], round(x["eq"], 2), round(x["cap"], 2), x["abiertas"]])
    return b.getvalue().encode()
