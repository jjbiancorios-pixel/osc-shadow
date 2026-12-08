"""p2.py — "P2 Moderado": tendencia en velas de 4 h en BTC y ETH, largos y cortos según BTC vs su SMA200 diaria, con pirámide.
Solo observación (no opera, no usa claves). Lineamientos: claude/Spec_P2_Moderado_Shadow_2026-12-08.md y respuestas del 08/12.
Reglas:
  - Capital virtual 1.000 USDT por variante, interés compuesto (capital marcado a mercado). Riesgo de cada parte sobre el capital
    TOTAL de la variante; tope de apalancamiento sobre el nocional TOTAL (BTC + ETH).
  - Régimen: cierre diario de BTC del último día CERRADO antes del cierre de la vela 4h: sobre su SMA200 -> solo largos; debajo -> solo cortos.
  - ATR = media simple de 20 velas 4h del rango verdadero.
  - Entrada al cierre 4h: largo si cierre > máx. de los 120 o de los 330 cierres anteriores; corto si cierre < mín. de 120 o de 330.
  - Parte: qty = riesgo × capital / (2 × ATR). Stop inicial a 2 ATR. Pirámide: cierre a +1 ATR del último agregado -> +1 parte
    (máx. MAX_P); el stop pasa a 2 ATR de la parte nueva y nunca retrocede. Tope: nocional total <= TOPE × capital.
  - Salidas: stop con cada vela 1h (si abre pasando el stop, sale a la apertura = hueco); canal de 60 velas 4h en contra al cierre 4h;
    cambio de régimen en contra (se cierra al cierre 4h siguiente al cierre diario que cambió el régimen).
  - Freno (P2_35, P2_40): capital <= 80% del máximo -> riesgo a la mitad en entradas y pirámide, hasta recuperar el máximo.
  - Costos: 0,07% por lado sobre el nocional; funding 10% anual sobre el nocional, por hora.
  - Arranque: no entra tarde. Si al arrancar ya hay ruptura vigente en una moneda, espera a que se apague y aparezca una nueva.
El motor (clase Motor) es el mismo para el Shadow y para la réplica 2020-2026 (replica_p2.py). Todo error se registra y NO afecta al Shadow."""
import io, csv, json, time, requests, pandas as pd
from datetime import datetime, timezone

CAP0 = 1000.0
FEE = 0.0007
FUND_ANUAL = 0.10
ATR_N = 20
N_ENT = (120, 330)
N_SAL = 60
MONEDAS = ("BTC", "ETH")
CAPITAL = "total"   # 08/12: "total" es lo que pide la spec y lo que replica la investigación (P2_35 +63%/−37% vs +68%/−35%).
# "mitad": cada moneda usa capital/2 (como CONVEXO) · "total": riesgo sobre el capital total y tope sobre el nocional total
VARIANTES = {
    "P2_35":   dict(R=0.015, max_p=2, tope=3.0, freno=True),
    "P2_40":   dict(R=0.020, max_p=2, tope=3.0, freno=True),
    "P2_ORIG": dict(R=0.030, max_p=4, tope=5.0, freno=False),
}


# ================================================================ motor puro (sin I/O)
def indicadores_4h(df):
    """df 4h (índice = apertura de la vela, UTC) con o,h,l,c -> agrega atr, máximos/mínimos de cierres ANTERIORES."""
    pc = df["c"].shift()
    tr = pd.concat([df["h"] - df["l"], (df["h"] - pc).abs(), (df["l"] - pc).abs()], axis=1).max(axis=1)
    out = df.assign(atr=tr.rolling(ATR_N).mean())
    for n in N_ENT + (N_SAL,):
        out[f"hi{n}"] = df["c"].rolling(n).max().shift()
        out[f"lo{n}"] = df["c"].rolling(n).min().shift()
    return out


def regimen_por_dia(d1):
    """d1 = velas diarias de BTC (índice = apertura del día UTC). Devuelve {fecha de apertura del día: 'L'|'C'} (None si falta SMA200)."""
    s = d1["c"].rolling(200).mean()
    return {t: ("L" if c > m else "C") for t, c, m in zip(d1.index, d1["c"], s) if m == m}


def regimen_en(reg, cierre_4h):
    """Régimen vigente al cierre de una vela 4h: el del último día cuyo cierre es ANTERIOR (estricto) a ese momento."""
    dia = (pd.Timestamp(cierre_4h) - pd.Timedelta(seconds=1)).normalize() - pd.Timedelta(days=1)
    return reg.get(dia)


class Motor:
    def __init__(self, var, st=None, slip=0.0):
        self.v = VARIANTES[var] if isinstance(var, str) else var
        self.slip = slip            # deslizamiento en los stops (0 en el Shadow; la réplica prueba 0,3%)
        self.s = st or dict(cap=CAP0, peak=CAP0, freno=False, pos={}, bloq={}, eq=CAP0)
        self.cerradas = []          # operaciones cerradas en esta corrida (el Shadow las guarda en la base)
        self.eventos = []

    # ---- capital
    @staticmethod
    def _qty(p): return sum(q for _, q in p["partes"])

    @staticmethod
    def _no_real(p, px):
        sd = 1 if p["lado"] == "L" else -1
        return sum(sd * q * (px - x) for x, q in p["partes"])

    def _noc_tope(self, m, precios, p):
        """Nocional que cuenta para el tope: el de la moneda ("mitad") o el de todas las posiciones ("total")."""
        if CAPITAL == "mitad": return self._qty(p) * precios[m] if p else 0.0
        return sum(self._qty(x) * precios.get(k, x["partes"][-1][0]) for k, x in self.s["pos"].items())

    def equity(self, precios):
        return self.s["cap"] + sum(self._no_real(p, precios.get(m, p["partes"][-1][0])) - p["costos"] - p["funding"]
                                   for m, p in self.s["pos"].items())

    def _marcar(self, precios):
        eq = self.equity(precios); s = self.s; s["eq"] = eq
        if eq > s["peak"]: s["peak"] = eq
        if self.v["freno"]:
            if not s["freno"] and eq <= 0.8 * s["peak"]: s["freno"] = True; self.eventos.append(("freno_on", eq))
            elif s["freno"] and eq >= s["peak"]: s["freno"] = False; self.eventos.append(("freno_off", eq))
        return eq

    def _cerrar(self, m, t, px, motivo):
        p = self.s["pos"].pop(m)
        costos = p["costos"] + FEE * self._qty(p) * px
        usdt = self._no_real(p, px) - costos - p["funding"]
        self.s["cap"] += usdt
        self.cerradas.append(dict(moneda=m, lado=p["lado"], fecha_ent=p["fecha"], partes=p["partes"], fecha_sal=str(t), px_sal=px,
                                  motivo=motivo, usdt=usdt, costos=costos, funding=p["funding"], cap_m=p["cap_m"]))

    # ---- 1) cada vela 1h: funding y stop
    def hora(self, t, velas):
        """velas = {moneda: (o, h, l, c)} de la vela 1h con apertura t."""
        for m in list(self.s["pos"]):
            if m not in velas: continue
            o, h, l, c = velas[m]; p = self.s["pos"][m]; st = p["stop"]
            p["funding"] += self._qty(p) * c * FUND_ANUAL / 8760
            if p["lado"] == "L":
                if o <= st: self._cerrar(m, t, o * (1 - self.slip), "hueco")
                elif l <= st: self._cerrar(m, t, st * (1 - self.slip), "stop")
            else:
                if o >= st: self._cerrar(m, t, o * (1 + self.slip), "hueco")
                elif h >= st: self._cerrar(m, t, st * (1 + self.slip), "stop")
        return self._marcar({m: v[3] for m, v in velas.items()})

    # ---- 2) cierre de cada vela 4h
    def cuatro(self, t_cierre, filas, reg):
        """filas = {moneda: fila de indicadores_4h de la vela que cierra en t_cierre}; reg = 'L' | 'C' | None."""
        s = self.s; v = self.v
        precios = {m: float(x["c"]) for m, x in filas.items()}
        eq = self.equity(precios)
        cap_m = eq / len(MONEDAS) if CAPITAL == "mitad" else eq
        R = v["R"] * (0.5 if s["freno"] else 1.0)
        # a) salidas y pirámide
        for m in list(s["pos"]):
            if m not in filas: continue
            x = filas[m]; p = s["pos"][m]; c = float(x["c"]); a = float(x["atr"]); L = p["lado"] == "L"
            if (L and x["lo60"] == x["lo60"] and c < x["lo60"]) or (not L and x["hi60"] == x["hi60"] and c > x["hi60"]):
                self._cerrar(m, t_cierre, c, "canal"); continue
            if reg is not None and reg != p["lado"]:
                self._cerrar(m, t_cierre, c, "regimen"); continue
            if len(p["partes"]) < v["max_p"] and a == a and ((L and c >= p["ult_add"] + a) or (not L and c <= p["ult_add"] - a)):
                q = R * cap_m / (2 * a)
                if self._noc_tope(m, precios, p) + q * c <= v["tope"] * cap_m:
                    p["partes"].append([c, q]); p["ult_add"] = c; p["costos"] += FEE * q * c
                    p["stop"] = max(p["stop"], c - 2 * a) if L else min(p["stop"], c + 2 * a)
        # b) entradas
        for m, x in filas.items():
            c = float(x["c"]); a = float(x["atr"])
            sl = "L" if any(x[f"hi{n}"] == x[f"hi{n}"] and c > x[f"hi{n}"] for n in N_ENT) else None
            sc = "C" if any(x[f"lo{n}"] == x[f"lo{n}"] and c < x[f"lo{n}"] for n in N_ENT) else None
            senal = sl if reg == "L" else (sc if reg == "C" else None)
            b = s["bloq"].get(m)
            if b and senal != b: s["bloq"].pop(m, None); b = None       # la ruptura vigente al arrancar se apagó: desde ahora sí
            if m in s["pos"] or not senal or b or not a == a or a <= 0: continue
            q = R * cap_m / (2 * a)
            if self._noc_tope(m, precios, None) + q * c > v["tope"] * cap_m: continue
            s["pos"][m] = dict(lado=senal, fecha=str(t_cierre), partes=[[c, q]], ult_add=c, costos=FEE * q * c, funding=0.0, cap_m=cap_m,
                               stop=c - 2 * a if senal == "L" else c + 2 * a)
        return self._marcar(precios)

    def armar_bloqueos(self, filas, reg):
        """Arranque: marca las monedas que YA están en ruptura a favor del régimen (no se entra tarde)."""
        for m, x in filas.items():
            c = float(x["c"])
            if reg == "L" and any(x[f"hi{n}"] == x[f"hi{n}"] and c > x[f"hi{n}"] for n in N_ENT): self.s["bloq"][m] = "L"
            if reg == "C" and any(x[f"lo{n}"] == x[f"lo{n}"] and c < x[f"lo{n}"] for n in N_ENT): self.s["bloq"][m] = "C"


def correr(H, var, slip=0.0, desde=None):
    """Réplica/prueba: H = {moneda: DataFrame 1h (índice = apertura UTC, columnas o,h,l,c)}. Devuelve (motor, serie de capital por hora)."""
    D1 = H["BTC"].resample("1D").agg({"o": "first", "h": "max", "l": "min", "c": "last"}).dropna()
    reg = regimen_por_dia(D1)
    Q = {m: indicadores_4h(df.resample("4h").agg({"o": "first", "h": "max", "l": "min", "c": "last"}).dropna()) for m, df in H.items()}
    mot = Motor(var, slip=slip); eq = {}
    idx = H["BTC"].index
    if desde is not None: idx = idx[idx >= pd.Timestamp(desde)]
    arr = {m: df[["o", "h", "l", "c"]].to_numpy() for m, df in H.items()}
    pos = {m: {t: i for i, t in enumerate(df.index)} for m, df in H.items()}
    for t in idx:
        velas = {m: tuple(arr[m][pos[m][t]]) for m in H if t in pos[m]}
        e = mot.hora(t, velas)
        tc = t + pd.Timedelta(hours=1)
        if tc.hour % 4 == 0:
            ab = tc - pd.Timedelta(hours=4)
            filas = {m: q.loc[ab] for m, q in Q.items() if ab in q.index}
            if filas: e = mot.cuatro(tc, filas, regimen_en(reg, tc))
        eq[tc] = e
    return mot, pd.Series(eq)


# ================================================================ Shadow (datos, base, reportes)
def _db():
    import db; return db

def _get(url, params):
    return requests.get(url, params=params, timeout=20).json()

def velas_4h(m):
    """Velas 4h CERRADAS (índice = apertura UTC). BingX y, si falla, Binance fapi."""
    import config
    rows = []
    try:
        r = _get(f"{config.BINGX_URL}/openApi/swap/v3/quote/klines", {"symbol": f"{m}-USDT", "interval": "4h", "limit": 400})
        rows = [(int(k["time"]), float(k["open"]), float(k["high"]), float(k["low"]), float(k["close"])) if isinstance(k, dict)
                else (int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4])) for k in (r.get("data") or [])]
    except Exception: rows = []
    if len(rows) < N_ENT[-1] + ATR_N + 5:
        r = _get(f"{config.BINANCE_URL}/fapi/v1/klines", {"symbol": f"{m}USDT", "interval": "4h", "limit": 400})
        rows = [(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4])) for k in r] if isinstance(r, list) else []
    df = pd.DataFrame(rows, columns=["t", "o", "h", "l", "c"]).drop_duplicates("t").sort_values("t")
    df.index = pd.to_datetime(df.t, unit="ms")
    ahora = pd.Timestamp(datetime.now(timezone.utc).replace(tzinfo=None))
    return df[df.index + pd.Timedelta(hours=4) <= ahora][["o", "h", "l", "c"]]

def diarias_btc():
    import convexo; return convexo.diarias("BTC")

def horarias(m):
    import respiro; return respiro.CACHE.get(m)

def init_tabla():
    db = _db()
    with db._lock, db._con() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS p2_ops(id INTEGER PRIMARY KEY AUTOINCREMENT, variante TEXT, moneda TEXT, lado TEXT,
            fecha_ent TEXT, partes TEXT, fecha_sal TEXT, px_sal REAL, motivo TEXT, usdt REAL, costos REAL, funding REAL, cap_m REAL)""")
        c.execute("CREATE TABLE IF NOT EXISTS p2_eq(fecha TEXT, variante TEXT, eq REAL, PRIMARY KEY(fecha, variante))")

def _st_get(vn):
    v = _db().meta_get("p2_st_" + vn); return json.loads(v) if v else None

def _st_set(vn, st): _db().meta_set("p2_st_" + vn, json.dumps(st))

def actualizar(enviar=lambda m: None, ahora=None, H=None, Q=None, D1=None):
    """Llamar una vez por hora, después de procesar las monedas. H, Q y D1 se pueden pasar en las pruebas."""
    db = _db(); init_tabla()
    H = H if H is not None else {m: horarias(m) for m in MONEDAS}
    if any(H.get(m) is None or not len(H[m]) for m in MONEDAS): return
    ult = min(H[m].index[-1] for m in MONEDAS)
    prev = db.meta_get("p2_ult1h")
    if prev and pd.Timestamp(prev) >= ult: return
    hay_4h = prev is None or any((t + pd.Timedelta(hours=1)).hour % 4 == 0 for t in pd.date_range(pd.Timestamp(prev) + pd.Timedelta(hours=1), ult, freq="h"))
    if hay_4h:
        Q = Q if Q is not None else {m: indicadores_4h(velas_4h(m)) for m in MONEDAS}
        D1 = D1 if D1 is not None else diarias_btc()
    reg = regimen_por_dia(D1) if D1 is not None else {}
    horas = [t for t in H["BTC"].index if t <= ult and (prev is None or t > pd.Timestamp(prev))]
    if prev is None: horas = horas[-1:]
    for vn in VARIANTES:
        st = _st_get(vn); mot = Motor(vn, st)
        if st is None and Q:                         # arranque: no entra tarde en una ruptura que ya está en curso
            tc = ult + pd.Timedelta(hours=1); ab = max(q.index[-1] for q in Q.values())
            mot.armar_bloqueos({m: q.iloc[-1] for m, q in Q.items()}, regimen_en(reg, ab + pd.Timedelta(hours=4)))
        for t in horas:
            velas = {m: tuple(float(H[m].loc[t, k]) for k in ("o", "h", "l", "c")) for m in MONEDAS if t in H[m].index}
            mot.hora(t, velas)
            tc = t + pd.Timedelta(hours=1)
            if Q and tc.hour % 4 == 0 and st is not None:
                ab = tc - pd.Timedelta(hours=4)
                filas = {m: q.loc[ab] for m, q in Q.items() if ab in q.index}
                if filas: mot.cuatro(tc, filas, regimen_en(reg, tc))
        with db._lock, db._con() as con:
            for o in mot.cerradas:
                con.execute("INSERT INTO p2_ops(variante,moneda,lado,fecha_ent,partes,fecha_sal,px_sal,motivo,usdt,costos,funding,cap_m) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                            (vn, o["moneda"], o["lado"], o["fecha_ent"], json.dumps(o["partes"]), o["fecha_sal"], o["px_sal"], o["motivo"],
                             o["usdt"], o["costos"], o["funding"], o["cap_m"]))
            con.execute("INSERT OR REPLACE INTO p2_eq VALUES(?,?,?)", (str((ult + pd.Timedelta(hours=1)).date()), vn, mot.s["eq"]))
        for o in mot.cerradas:
            enviar(f"📈 P2 {vn}: {o['moneda']} {'LARGO' if o['lado']=='L' else 'CORTO'} cerró por {o['motivo']}: {o['usdt']:+.1f} USDT")
        for e, eq in mot.eventos:
            enviar(f"🟡 P2 {vn}: {'FRENO (riesgo a la mitad)' if e == 'freno_on' else 'fin del freno'} · capital {eq:.0f}")
        _st_set(vn, mot.s)
    if prev is None: db.meta_set("p2_inicio", str(ult + pd.Timedelta(hours=1)))
    db.meta_set("p2_ult1h", str(ult))
    if reg:
        u = max(reg); db.meta_set("p2_regimen", f"{reg[u]},{u.date()}")


# ---------------------------------------------------------------- reportes
def _datos():
    db = _db(); init_tabla()
    with db._lock, db._con() as c:
        O = [dict(r) for r in c.execute("SELECT * FROM p2_ops ORDER BY id").fetchall()]
        E = [dict(r) for r in c.execute("SELECT * FROM p2_eq ORDER BY fecha").fetchall()]
    return O, E, db.meta_get("p2_inicio"), db.meta_get("p2_regimen")

def texto():
    O, E, ini, reg = _datos()
    if not ini: return "📈 P2: todavía sin datos."
    dias = max((pd.Timestamp(datetime.now(timezone.utc).replace(tzinfo=None)) - pd.Timestamp(ini)).total_seconds() / 86400, 1 / 24)
    l = [f"📈 <b>P2</b> (tendencia 4h BTC/ETH, observación) · desde {ini[:16]} UTC"]
    if reg:
        r, f = reg.split(","); l.append(f"Régimen: {'LARGOS (BTC sobre SMA200)' if r == 'L' else 'CORTOS (BTC bajo SMA200)'} · cierre del {f}")
    for vn in VARIANTES:
        st = _st_get(vn)
        if not st: continue
        eq = st["eq"]; pk = CAP0; dd = 0.0
        for x in [CAP0] + [x["eq"] for x in E if x["variante"] == vn] + [eq]: pk = max(pk, x); dd = min(dd, x / pk - 1)
        dd = min(dd, eq / st["peak"] - 1)
        g = (eq / CAP0) ** (1 / dias) - 1
        l.append(f"\n<b>{vn}</b> capital {eq:.0f} ({100 * (eq / CAP0 - 1):+.1f}%) · {100 * g:+.2f}%/día · {100 * ((1 + g) ** 30 - 1):+.1f}%/mes · caída máx {100 * dd:.1f}%"
                 + (" · FRENO" if st.get("freno") else ""))
        for m, p in st["pos"].items():
            l.append(f"  abierta {m} {'L' if p['lado']=='L' else 'C'} · {len(p['partes'])} partes · stop {p['stop']:.6g} · desde {p['fecha'][:16]}")
        C = [x for x in O if x["variante"] == vn]
        if C:
            g_ = [x["usdt"] for x in C if x["usdt"] > 0]; q_ = [x["usdt"] for x in C if x["usdt"] <= 0]
            l.append(f"  ops {len(C)} · aciertos {100 * len(g_) / len(C):.0f}% · gan. media {sum(g_)/len(g_) if g_ else 0:+.1f} · pérd. media {sum(q_)/len(q_) if q_ else 0:+.1f}")
        if st.get("bloq"): l.append(f"  esperando ruptura nueva: {', '.join(st['bloq'])}")
    return "\n".join(l)

def texto_corto():
    out = []
    for vn in VARIANTES:
        st = _st_get(vn)
        if st: out.append(f"{vn} {st['eq']:.0f} ({100 * (st['eq'] / CAP0 - 1):+.1f}%, caída {100 * (st['eq'] / st['peak'] - 1):.1f}%)")
    return "📈 P2: " + (" · ".join(out) if out else "sin datos")

def csv_todo():
    O, E, _, _ = _datos(); b = io.StringIO(); w = csv.writer(b)
    cols = ["id", "variante", "moneda", "lado", "fecha_ent", "partes", "fecha_sal", "px_sal", "motivo", "usdt", "costos", "funding", "cap_m"]
    w.writerow(cols)
    for x in O: w.writerow([x[k] for k in cols])
    w.writerow([]); w.writerow(["fecha", "variante", "capital_mtm"])
    for x in E: w.writerow([x["fecha"], x["variante"], round(x["eq"], 2)])
    return b.getvalue().encode()
