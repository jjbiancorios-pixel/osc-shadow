"""eventos.py — "EVENTOS": P2-35 + PISO + FUND30 sobre el MISMO capital virtual de 1.000 USDT (solo observación, no opera).
Pedido de Juanjo del 24/12/2026 (candidato 1 del paquete inicial, acordado por programador e investigador; buzón 77–84).
Réplica histórica del programador (23/12): 9,9%/mes 2018–26, 6,9%/mes 2022–26, caída −49% (claude/Informe_Auditor_19-22_12_y_OSC_2026-12-23.md).
Reglas (las de Cartera_Eventos del investigador):
  - Pata P2: el motor de p2.py sin cambios (riesgo 1,5%, 2 partes, tope 3x, freno al 80% del máximo), con UNA diferencia:
    no abre cortos nuevos mientras el MVRV de BTC del día anterior sea < 1.
  - Pata PISO: largo BTC = 1 × capital al primer día con MVRV < 1 después de 180 días con MVRV ≥ 1. Sale cuando MVRV ≥ 2.
    EV_PISO_ARRANQUE = True: si al arrancar el PISO ya está encendido (hoy: desde el 4/12), entra al arrancar.
  - Pata FUND30: largo BTC = 2 × capital cuando la suma del funding de 30 días de BTC (de MERCADO, BingX) del día anterior es < 0.
    Sale a los 90 días. Un episodio nuevo solo si pasaron más de 60 días desde el anterior.
  - Las patas PISO y FUND30 van ENCIMA del capital de P2 (el capital de las tres es el mismo y se marca a mercado).
  - Costos: 0,07% por lado; funding 10% anual sobre el nocional en todas las patas (pesimista).
  - Registro de margen concurrente: apalancamiento total máximo (nocional total / capital) y su fecha.
  - Quiebra: si el capital marcado con el mínimo de la vela 1h de BTC toca 0, la variante se detiene y avisa.
  - MVRV diario de Coin Metrics (community-api, gratis, sin clave), una consulta por día. Si falla, no abre patas nuevas ese día.
Dos versiones en paralelo (24/12): EV (completa) y EV_MITAD (todas las patas a la mitad).
Comandos: /ev y /ev_csv. Línea en el resumen diario. Todo error se registra y NO afecta al Shadow."""
import io, csv, json, requests, pandas as pd
from datetime import datetime, timezone
import p2

CAP0 = 1000.0
FEE = p2.FEE
FUND_ANUAL = p2.FUND_ANUAL
VAR_P2 = dict(R=0.015, max_p=2, tope=3.0, freno=True)
K_PISO, K_FUND = 1.0, 2.0
# 24/12/2026 (OK de Juanjo): dos versiones en paralelo, cada una con sus 1.000 virtuales.
# EV_MITAD = todas las patas a la mitad (historia 2018–26: 6,0%/mes, caída −31%; ver claude/EVENTOS_Bajar_Caida_2026-12-24.md)
VARIANTES = {"EV": dict(R=0.015, k_piso=1.0, k_fund=2.0), "EV_MITAD": dict(R=0.0075, k_piso=0.5, k_fund=1.0)}
FUND_DIAS, FUND_ESPACIO_D = 90, 60
PISO_DIAS_ARRIBA, PISO_SALIDA = 180, 2.0
EV_PISO_ARRANQUE = True
CM_URL = "https://community-api.coinmetrics.io/v4/timeseries/asset-metrics"


# ================================================================ motor (sin I/O)
class MotorEv(p2.Motor):
    def __init__(self, st=None, var="EV"):
        cfg = VARIANTES[var] if isinstance(var, str) else var
        self.k_piso, self.k_fund = cfg["k_piso"], cfg["k_fund"]
        st = st or dict(cap=CAP0, peak=CAP0, freno=False, pos={}, bloq={}, eq=CAP0, ov=[], fund_ult=None, piso_ult_bajo=None,
                        piso_hecho=False, lev_max=0.0, lev_max_t=None, quiebra=False, mv=None)
        super().__init__(dict(VAR_P2, R=cfg["R"]), st)
        self.ov_cerradas = []

    # capital = P2 + patas extra
    def _ov_valor(self, px):
        return sum(o["qty"] * (px - o["px"]) - o["costos"] - o["funding"] for o in self.s["ov"])

    def equity(self, precios):
        e = super().equity(precios)
        px = precios.get("BTC")
        return e + (self._ov_valor(px) if (px and self.s["ov"]) else 0.0)

    def _lev(self, precios, t):
        noc = sum(self._qty(x) * precios.get(k, x["partes"][-1][0]) for k, x in self.s["pos"].items())
        noc += sum(o["qty"] * precios.get("BTC", o["px"]) for o in self.s["ov"])
        eq = self.s.get("eq") or CAP0
        if eq > 0 and noc / eq > self.s["lev_max"]: self.s["lev_max"] = round(noc / eq, 2); self.s["lev_max_t"] = str(t)

    def _cerrar_ov(self, i, t, px, motivo):
        o = self.s["ov"].pop(i)
        costos = o["costos"] + FEE * o["qty"] * px
        usdt = o["qty"] * (px - o["px"]) - costos - o["funding"]
        self.s["cap"] += usdt
        self.ov_cerradas.append(dict(pata=o["pata"], fecha_ent=o["t"], px_ent=o["px"], qty=o["qty"], fecha_sal=str(t), px_sal=px,
                                     motivo=motivo, usdt=usdt, costos=costos, funding=o["funding"]))

    def hora(self, t, velas):
        if self.s["quiebra"]: return self.s["eq"]
        b = velas.get("BTC")
        if b and self.s["ov"]:
            for o in self.s["ov"]: o["funding"] += o["qty"] * b[3] * FUND_ANUAL / 8760
            if self.equity({"BTC": b[2]}) <= 0:                    # quiebra con el mínimo de la hora
                self.s["quiebra"] = True; self.eventos.append(("quiebra", 0.0)); return 0.0
            for i in range(len(self.s["ov"]) - 1, -1, -1):        # FUND30: salida a los 90 días
                o = self.s["ov"][i]
                if o["pata"] == "FUND30" and pd.Timestamp(t) >= pd.Timestamp(o["t"]) + pd.Timedelta(days=FUND_DIAS):
                    self._cerrar_ov(i, t, b[0], "90_dias")
        e = super().hora(t, velas)
        self._lev({m: v[3] for m, v in velas.items()}, t)
        return e

    def cuatro(self, t_cierre, filas, reg):
        """Igual que P2, pero sin cortos NUEVOS con MVRV < 1 (las posiciones abiertas siguen sus reglas)."""
        if self.s["quiebra"]: return self.s["eq"]
        tmp = []
        if reg == "C" and self.s.get("mv") is not None and self.s["mv"] < 1:
            for m in filas:
                if m not in self.s["pos"] and m not in self.s["bloq"]: self.s["bloq"][m] = "C"; tmp.append(m)
        e = super().cuatro(t_cierre, filas, reg)
        for m in tmp: self.s["bloq"].pop(m, None)
        return e

    def diario(self, t, px_btc, mv, f30):
        """Una vez por día UTC, con los datos del día anterior: mv = MVRV de BTC, f30 = suma del funding de 30 días de BTC."""
        s = self.s
        if s["quiebra"]: return
        s["mv"] = mv
        precios = {"BTC": px_btc}
        if mv is not None:
            piso_on = any(o["pata"] == "PISO" for o in s["ov"])
            if piso_on and mv >= PISO_SALIDA:
                i = next(i for i, o in enumerate(s["ov"]) if o["pata"] == "PISO"); self._cerrar_ov(i, t, px_btc, "mvrv_2")
            elif not piso_on and mv < 1:
                ult = s["piso_ult_bajo"]
                nuevo = ult is None or (pd.Timestamp(t) - pd.Timestamp(ult)).days > PISO_DIAS_ARRIBA
                if nuevo and not s["piso_hecho"]:
                    self._abrir_ov("PISO", self.k_piso, t, px_btc, precios)
                    s["piso_hecho"] = True
            if mv < 1: s["piso_ult_bajo"] = str(t)
            if mv >= PISO_SALIDA: s["piso_hecho"] = False            # nuevo ciclo de PISO recién después de salir con MVRV ≥ 2
        if f30 is not None and f30 < 0 and not any(o["pata"] == "FUND30" for o in s["ov"]):
            if s["fund_ult"] is None or (pd.Timestamp(t) - pd.Timestamp(s["fund_ult"])).days > FUND_ESPACIO_D:
                self._abrir_ov("FUND30", self.k_fund, t, px_btc, precios); s["fund_ult"] = str(t)
        self._marcar(precios)

    def _abrir_ov(self, pata, k, t, px, precios):
        eq = self.equity(precios)
        if eq <= 0: return
        q = k * eq / px
        self.s["ov"].append(dict(pata=pata, qty=q, px=px, t=str(t), costos=FEE * q * px, funding=0.0))
        self.eventos.append((f"abre_{pata}", eq))


def correr(H, mv, f30, desde=None, var="EV"):
    """Réplica: H = {moneda: 1h o,h,l,c}; mv y f30 = Series diarias (índice = día UTC). Usa el dato del día ANTERIOR."""
    D1 = H["BTC"].resample("1D").agg({"o": "first", "h": "max", "l": "min", "c": "last"}).dropna()
    reg = p2.regimen_por_dia(D1)
    Q = {m: p2.indicadores_4h(df.resample("4h").agg({"o": "first", "h": "max", "l": "min", "c": "last"}).dropna()) for m, df in H.items()}
    mot = MotorEv(var=var); eq = {}
    idx = H["BTC"].index
    if desde is not None: idx = idx[idx >= pd.Timestamp(desde)]
    arr = {m: df[["o", "h", "l", "c"]].to_numpy() for m, df in H.items()}
    pos = {m: {t: i for i, t in enumerate(df.index)} for m, df in H.items()}
    for t in idx:
        velas = {m: tuple(arr[m][pos[m][t]]) for m in H if t in pos[m]}
        if t.hour == 0 and "BTC" in velas:
            d = t.normalize() - pd.Timedelta(days=1)
            mot.diario(t, velas["BTC"][0], mv.get(d), f30.get(d))
        e = mot.hora(t, velas)
        tc = t + pd.Timedelta(hours=1)
        if tc.hour % 4 == 0:
            ab = tc - pd.Timedelta(hours=4)
            filas = {m: q.loc[ab] for m, q in Q.items() if ab in q.index}
            if filas: e = mot.cuatro(tc, filas, p2.regimen_en(reg, tc))
        eq[tc] = e
    return mot, pd.Series(eq)


# ================================================================ Shadow (datos, base, reportes)
def _db():
    import db; return db

def init_tabla():
    db = _db()
    with db._lock, db._con() as c:
        # 24/12: si quedó la tabla de la primera versión (una sola variante, sin columna "variante"), se rehace: eran solo horas de datos
        cols = [r[1] for r in c.execute("PRAGMA table_info(ev_eq)").fetchall()]
        if cols and "variante" not in cols:
            c.execute("DROP TABLE ev_eq"); c.execute("DROP TABLE IF EXISTS ev_ops")
            c.execute("DELETE FROM meta WHERE k IN ('ev_st','ev_ult1h','ev_dia','ev_inicio')")
        c.execute("""CREATE TABLE IF NOT EXISTS ev_ops(id INTEGER PRIMARY KEY AUTOINCREMENT, variante TEXT, pata TEXT, moneda TEXT, lado TEXT,
            fecha_ent TEXT, detalle TEXT, fecha_sal TEXT, px_sal REAL, motivo TEXT, usdt REAL, costos REAL, funding REAL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS ev_eq(fecha TEXT, variante TEXT, eq REAL, mvrv_btc REAL, mvrv_eth REAL, fund30_btc REAL,
            piso INTEGER, fund30 INTEGER, lev REAL, PRIMARY KEY(fecha, variante))""")

def mvrv(dias=400):
    """MVRV diario de BTC y ETH (Coin Metrics community). Devuelve {'BTC': Series, 'ETH': Series} con índice = día UTC."""
    ini = (datetime.now(timezone.utc) - pd.Timedelta(days=dias)).strftime("%Y-%m-%d")
    r = requests.get(CM_URL, params={"assets": "btc,eth", "metrics": "CapMVRVCur", "frequency": "1d", "start_time": ini, "page_size": 10000},
                     timeout=30).json()
    out = {"BTC": {}, "ETH": {}}
    for x in r.get("data", []):
        if x.get("CapMVRVCur") is None: continue
        out[x["asset"].upper()][pd.Timestamp(x["time"][:10])] = float(x["CapMVRVCur"])
    return {k: pd.Series(v).sort_index() for k, v in out.items()}

def _fund30_btc(dia):
    """Suma del funding de 30 días de BTC registrada por MERCADO para el día UTC `dia` (o el último anterior)."""
    db = _db()
    try:
        with db._lock, db._con() as c:
            r = c.execute("SELECT btc_fund_30d_suma FROM mercado_diario WHERE fecha<=? ORDER BY fecha DESC LIMIT 1", (str(dia.date()),)).fetchone()
        return float(r[0]) if r and r[0] is not None else None
    except Exception: return None

def _st_get(vn):
    v = _db().meta_get("ev_st_" + vn); return json.loads(v) if v else None

def _st_set(vn, st): _db().meta_set("ev_st_" + vn, json.dumps(st))

def _piso_arranque(b, ayer, mvb):
    """Último día con MVRV < 1 que cuenta para la regla de 180 días, al arrancar una variante."""
    bajos = b[(b < 1) & (b.index < ayer)]
    ult = str(bajos.index[-1]) if len(bajos) else None
    if mvb is not None and mvb < 1:
        if not EV_PISO_ARRANQUE: return str(ayer)                   # no entra tarde
        previos = b[b.index < ayer]; arriba = previos[previos >= 1]     # PISO ya encendido: entra (decisión documentada)
        u_arr = arriba.index[-1] if len(arriba) else None
        tramo = previos[previos.index > u_arr] if u_arr is not None else previos
        ini_bajo = tramo.index[0] if len(tramo) else ayer
        antes = b[b.index < ini_bajo]; a1 = antes[antes < 1]
        return str(a1.index[-1]) if len(a1) else None
    return ult

TXT_EV = {"freno_on": "FRENO de P2 (riesgo a la mitad)", "freno_off": "fin del freno de P2", "quiebra": "QUIEBRA: capital en 0, variante detenida",
          "abre_PISO": "abre PISO: largo BTC (MVRV < 1)", "abre_FUND30": "abre FUND30: largo BTC por 90 días (funding 30 d < 0)"}

def actualizar(enviar=lambda m: None, H=None, Q=None, D1=None, MV=None):
    """Llamar una vez por hora, después de p2.actualizar."""
    db = _db(); init_tabla()
    H = H if H is not None else {m: p2.horarias(m) for m in p2.MONEDAS}
    if any(H.get(m) is None or not len(H[m]) for m in p2.MONEDAS): return
    ult = min(H[m].index[-1] for m in p2.MONEDAS)
    prev = db.meta_get("ev_ult1h")
    if prev and pd.Timestamp(prev) >= ult: return
    hay_4h = prev is None or any((t + pd.Timedelta(hours=1)).hour % 4 == 0 for t in pd.date_range(pd.Timestamp(prev) + pd.Timedelta(hours=1), ult, freq="h"))
    if hay_4h:
        Q = Q if Q is not None else {m: p2.indicadores_4h(p2.velas_4h(m)) for m in p2.MONEDAS}
        D1 = D1 if D1 is not None else p2.diarias_btc()
    reg = p2.regimen_por_dia(D1) if D1 is not None else {}
    horas = [t for t in H["BTC"].index if t <= ult and (prev is None or t > pd.Timestamp(prev))]
    if prev is None: horas = horas[-1:]
    hoy = pd.Timestamp(ult.date()); ayer = hoy - pd.Timedelta(days=1)
    nuevo_dia = db.meta_get("ev_dia") != str(hoy.date())
    mvb = mve = f30 = None; b = None; err = None
    if nuevo_dia or prev is None:
        try:
            MV = MV if MV is not None else mvrv()
            b = MV["BTC"]; x = b[b.index <= ayer]; mvb = float(x.iloc[-1]) if len(x) else None
            e = MV["ETH"]; y = e[e.index <= ayer]; mve = float(y.iloc[-1]) if len(y) else None
        except Exception as ex: err = str(ex)[:80]
        f30 = _fund30_btc(ayer)
        if err: enviar(f"⚠️ EVENTOS: no pude leer el MVRV de hoy ({err}). Hoy no se abren patas nuevas.")
    px = float(H["BTC"].loc[ult, "c"])
    for vn in VARIANTES:
        st = _st_get(vn); mot = MotorEv(st, vn); arranque = st is None
        if arranque and Q:
            ab = max(q.index[-1] for q in Q.values())
            mot.armar_bloqueos({m: q.iloc[-1] for m, q in Q.items()}, p2.regimen_en(reg, ab + pd.Timedelta(hours=4)))
        if (nuevo_dia or arranque) and not err and mvb is not None:
            if arranque: mot.s["piso_ult_bajo"] = _piso_arranque(b, ayer, mvb)
            mot.diario(ult + pd.Timedelta(hours=1), px, mvb, f30)
            piso = int(any(o["pata"] == "PISO" for o in mot.s["ov"])); fund = int(any(o["pata"] == "FUND30" for o in mot.s["ov"]))
            with db._lock, db._con() as con:
                con.execute("INSERT OR REPLACE INTO ev_eq VALUES(?,?,?,?,?,?,?,?,?)", (str(ayer.date()), vn, mot.s["eq"], mvb, mve, f30, piso, fund, mot.s["lev_max"]))
        for t in horas:
            velas = {m: tuple(float(H[m].loc[t, k]) for k in ("o", "h", "l", "c")) for m in p2.MONEDAS if t in H[m].index}
            mot.hora(t, velas)
            tc = t + pd.Timedelta(hours=1)
            if Q and tc.hour % 4 == 0 and not arranque:
                ab = tc - pd.Timedelta(hours=4)
                filas = {m: q.loc[ab] for m, q in Q.items() if ab in q.index}
                if filas: mot.cuatro(tc, filas, p2.regimen_en(reg, tc))
        with db._lock, db._con() as con:
            for o in mot.cerradas:
                con.execute("INSERT INTO ev_ops(variante,pata,moneda,lado,fecha_ent,detalle,fecha_sal,px_sal,motivo,usdt,costos,funding) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                            (vn, "P2", o["moneda"], o["lado"], o["fecha_ent"], json.dumps(o["partes"]), o["fecha_sal"], o["px_sal"], o["motivo"], o["usdt"], o["costos"], o["funding"]))
            for o in mot.ov_cerradas:
                con.execute("INSERT INTO ev_ops(variante,pata,moneda,lado,fecha_ent,detalle,fecha_sal,px_sal,motivo,usdt,costos,funding) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                            (vn, o["pata"], "BTC", "L", o["fecha_ent"], json.dumps(dict(px=o["px_ent"], qty=o["qty"])), o["fecha_sal"], o["px_sal"], o["motivo"], o["usdt"], o["costos"], o["funding"]))
        for o in mot.cerradas:
            enviar(f"🎯 {vn} (P2): {o['moneda']} {'LARGO' if o['lado']=='L' else 'CORTO'} cerró por {o['motivo']}: {o['usdt']:+.1f} USDT")
        for o in mot.ov_cerradas:
            enviar(f"🎯 {vn} ({o['pata']}): largo BTC cerró por {o['motivo']}: {o['usdt']:+.1f} USDT")
        for e_, eq in mot.eventos:
            enviar(f"🎯 {vn}: {TXT_EV.get(e_, e_)} · capital {eq:.0f}")
        _st_set(vn, mot.s)
    if nuevo_dia: db.meta_set("ev_dia", str(hoy.date()))
    if prev is None: db.meta_set("ev_inicio", str(ult + pd.Timedelta(hours=1)))
    db.meta_set("ev_ult1h", str(ult))


# ---------------------------------------------------------------- reportes
def _datos():
    db = _db(); init_tabla()
    with db._lock, db._con() as c:
        O = [dict(r) for r in c.execute("SELECT * FROM ev_ops ORDER BY id").fetchall()]
        E = [dict(r) for r in c.execute("SELECT * FROM ev_eq ORDER BY fecha").fetchall()]
    return O, E, db.meta_get("ev_inicio")

def _r(x, n=3): return "s/d" if x is None else round(float(x), n)

def texto():
    O, E, ini = _datos()
    if not ini: return "🎯 EVENTOS: todavía sin datos."
    u = E[-1] if E else {}
    l = [f"🎯 <b>EVENTOS</b> (P2 + PISO + FUND30, 1.000 virtuales por versión, observación) · desde {ini[:16]} UTC",
         f"MVRV BTC {_r(u.get('mvrv_btc'))} · ETH {_r(u.get('mvrv_eth'))} · funding 30 d BTC {_r(u.get('fund30_btc'), 4)}"]
    for vn in VARIANTES:
        st = _st_get(vn)
        if not st: continue
        eq = st["eq"]; pk = CAP0; dd = 0.0
        for x in [CAP0] + [x["eq"] for x in E if x["variante"] == vn] + [eq]: pk = max(pk, x); dd = min(dd, x / pk - 1)
        l.append(f"\n<b>{vn}</b> capital {eq:.0f} ({100 * (eq / CAP0 - 1):+.1f}%) · caída máx {100 * dd:.1f}% · apalancamiento máx {st['lev_max']:.1f}x"
                 + (f" ({str(st['lev_max_t'])[:10]})" if st.get("lev_max_t") else "") + (" · QUIEBRA" if st.get("quiebra") else "") + (" · FRENO P2" if st.get("freno") else ""))
        for o in st["ov"]:
            l.append(f"  abierta {o['pata']} BTC L · desde {o['t'][:10]} @ {o['px']:.0f} · {o['qty']:.4f} BTC")
        for m, p in st["pos"].items():
            l.append(f"  abierta P2 {m} {p['lado']} · {len(p['partes'])} partes · stop {p['stop']:.6g}")
        for pata in ("P2", "PISO", "FUND30"):
            C = [x for x in O if x["variante"] == vn and x["pata"] == pata]
            if C: l.append(f"  {pata}: {len(C)} ops · {sum(x['usdt'] for x in C):+.1f} USDT")
    return "\n".join(l)

def texto_corto():
    out = []
    for vn in VARIANTES:
        st = _st_get(vn)
        if st: out.append(f"{vn} {st['eq']:.0f} ({100 * (st['eq'] / CAP0 - 1):+.1f}%, {'+'.join(o['pata'] for o in st['ov']) or 'sin patas extra'})")
    return "🎯 EVENTOS: " + (" · ".join(out) if out else "sin datos")

def csv_todo():
    O, E, _ = _datos(); b = io.StringIO(); w = csv.writer(b)
    cols = ["id", "variante", "pata", "moneda", "lado", "fecha_ent", "detalle", "fecha_sal", "px_sal", "motivo", "usdt", "costos", "funding"]
    w.writerow(cols)
    for x in O: w.writerow([x[k] for k in cols])
    w.writerow([]); w.writerow(["fecha", "variante", "capital_mtm", "mvrv_btc", "mvrv_eth", "fund30_btc", "piso", "fund30", "apal_max"])
    for x in E: w.writerow([x["fecha"], x["variante"], round(x["eq"], 2), x["mvrv_btc"], x["mvrv_eth"], x["fund30_btc"], x["piso"], x["fund30"], x["lev"]])
    return b.getvalue().encode()
