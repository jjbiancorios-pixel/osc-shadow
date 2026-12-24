"""osc1.py — variantes OSC1, OSC1S, OSC1M y OSC1R: el OSC simulado como CARTERA (capital, tope de ciclos, margen, frenos), solo observación.
Lineamientos: claude/Spec_OSC1_Shadow_2026-12-08.md + respuestas de Juanjo del 08/12 (margen 80%, cascada del real, escalones de a uno,
freno sobre el capital con flotante, tope OSC1R 10/12). No toca engine.py ni las configs J/J7/JR: usa sus funciones sin modificarlas.

Reglas comunes:
  - 6x, comisión 0,05% por lado, funding 10% anual sobre el nocional (por hora). Capital virtual 1.000 USDT, interés compuesto.
  - Margen por entrada = % × capital marcado a mercado al abrir el ciclo (fijo para todas las entradas del ciclo).
  - Margen comprometido <= 80% del capital: si una entrada nueva o un DCA lo superan, no se hacen.
  - Hasta 6 entradas (DCA cada 2 ATR), SL 5% desde el promedio después de la 6ª (con el "stop cruzado" del real).
  - TP con piso y trailing (0,5 ATR en OSC1/S/M; 1 ATR en OSC1R, como el real).
  - Cierre a mercado a las 72 h si no tocó el TP. Corte en cascada igual al real (bot.py): un ciclo que cierra con pérdida por stop
    sin haber tocado el TP -> durante 24 h se cierran a mercado los ciclos del mismo lado con >= 3 entradas que no tocaron el TP.
Por variante:
  OSC1  : reglas JR (por estado de BTC), protección de JR SIN modo stop, 2% con escalones, freno diario −4%, OSC + candidatas, tope 12.
  OSC1S : OSC1 con la protección del OSC REAL (sin largos con BTC −6%/7d y modo stop).
  OSC1M : OSC1 con 1% fijo, sin escalones ni freno.
  OSC1R : gemelo del real: reglas J7 (sin estado de BTC), protección del real, 1% fijo, solo monedas del real, tope 10 (12 con BTC
          alcista), máx. 2 aperturas por hora por potencial, filtro anti-impulso, stop de emergencia 12% y freno diario del real (−6%).
No reconstruye el pasado. Todo error se registra y NO afecta al Shadow."""
import io, csv, json
import numpy as np, pandas as pd
from datetime import timezone, timedelta
import engine, config

CAP0 = 1000.0
LEV = 6.0
FEE = 0.0005
FUND_ANUAL = 0.10
MAX_MARGEN = 0.80
CASCADA_H = 24
CASCADA_ENT = 3
TIEMPO_H = 72
ESCALONES = (0.02, 0.015, 0.01)
TZ_ARG = timezone(timedelta(hours=-3))

_COMUN = dict(sl_dist=5.0, tp_off=0.5, tp_min=0.25, tp_fixed=1.0, fee=FEE, dca=2.0, max_e=6, adx_th=25, rl=38, rs=62)
_JR = {"baj": dict(largos=False, rs=58), "rango": dict(rl=42), "alc": dict(rl=42, adx_th=30)}
PROT_JR = (7.0, 6.0)      # sin largos con BTC −7% desde el máx. 7d (se libera a −6%), como J7/JR
PROT_REAL = (6.0, 5.0)    # OSC REAL (config.BTC_PROT del real)
VARIANTES = {
    "OSC1":  dict(_COMUN, por_estado=_JR, trail_x=0.5, prot=PROT_JR, usa_stop=False, escalones=True, freno=0.04, monedas="todas", tope=12),
    "OSC1S": dict(_COMUN, por_estado=_JR, trail_x=0.5, prot=PROT_REAL, usa_stop=True, escalones=True, freno=0.04, monedas="todas", tope=12),
    "OSC1M": dict(_COMUN, por_estado=_JR, trail_x=0.5, prot=PROT_JR, usa_stop=False, escalones=False, freno=None, monedas="todas", tope=12),
    "OSC1R": dict(_COMUN, por_estado=None, trail_x=1.0, prot=PROT_REAL, usa_stop=True, escalones=False, freno=0.06, monedas="real",
                  tope=10, tope_alza=12, aperturas_hora=2, impulso=0.5, emerg=12.0),
    # 11/12 GEMELO calibrado del OSC REAL (opción B). Calibración 2/11-4/12 con las reglas de cada fecha: 768,0 contra 756,6 real (+1,5%),
    # 17 ciclos de 6 entradas -190,4 contra -190,9, caída realizada -14,4 contra -13,5. Ver claude/Gemelo_Calibrado_OSC_2026-12-11.md.
    # Reglas vigentes del real (6/12): SL 5% tras la 6ª, sin largos con BTC flojo, 72 h, cascada, freno de hondos, pausas, deslizamiento medido.
    "GEMELO": dict(_COMUN, por_estado=None, trail_x=1.0, prot=PROT_REAL, usa_stop=True, escalones=False, freno=0.06, monedas="real",
                   tope=10, tope_alza=12, aperturas_hora=2, impulso=0.5, emerg=12.0, fac_flojo=0.0, hondos=(3, 4),
                   pausa_total=0.25, pausa_real=0.15, trail_k=1.0, slip_sl=0.45, slip_mkt=0.05, cap0=1939.25),
}
# 11/12 #18: gemelo + freno por shock de BTC (>=4% en 4 h -> 12 h sin aperturas ni DCA de ese lado; simétrico).
# Histórico 2024-2026 con el gemelo: +989% / caída -37,6% contra +909% / -39,9%; -1,3% de ciclos. Ver claude/Frenos_Cola_2024_con_Gemelo_2026-12-11.md
VARIANTES["GEMELO_SHOCK"] = dict(VARIANTES["GEMELO"], shock=0.04, shock_h=12)
_STOP_BTC = dict(btc_stop_rel=0.8, btc_stop_dd=20.0, btc_stop_up=27.0, btc_stop_r24=7.5, btc_stop_r24_up=12.0)

CACHE = {}     # moneda -> P (engine.prep) de la pasada actual; lo llena main.procesar_moneda

def registrar(m, P):
    CACHE[m] = P


# ================================================================ contexto de BTC
def contexto_btc(P_btc):
    """{(dd, rel): {ts: (dd, up, r24, sin_largos, stop)}} para las dos protecciones, y {ts: alza} (BTC +3% sobre su mín. 7d, se libera < +2%)."""
    c = pd.Series(P_btc["c"], index=P_btc["idx"])
    dd = (c / c.rolling(168).max() - 1) * 100; up = (c / c.rolling(168).min() - 1) * 100; r24 = c.pct_change(24) * 100
    ctx = {k: engine.btc_contexto(c.index, dd, up, r24, dict(_STOP_BTC, btc_dd=k[0], btc_dd_rel=k[1])) for k in (PROT_JR, PROT_REAL)}
    alza = {}; a = False
    for t, v in zip(c.index, up.values):
        if v != v: continue
        if v >= 3.0: a = True
        elif a and v < 2.0: a = False
        alza[str(t)] = a
    return ctx, alza


def estado_btc(ctx, ts, var):
    x = ctx[var["prot"]].get(str(ts))
    if x is None: return "ok"
    if var["usa_stop"] and x[4]: return "stop"
    return "sin_largos" if x[3] else "ok"


# ================================================================ cartera
def nuevo(var):
    k = float(var.get("cap0", CAP0))
    return dict(cap=k, peak=k, eq=k, esc=0, dia=None, eq_dia=k, freno_dia=None, n_frenos=0, casc={}, coins={},
                horas_stop=0, ult_ts=None, eventos=[])


def _avgp(ent): return len(ent) / sum(1 / p for p in ent)

def _pnl_pct(ent, ex, sd): return float(engine.pnl_puntos(ent, ex, sd, LEV, FEE))

def _margen_usado(s): return sum(len(c["ent"] or [0]) * c["m"] for c in s["coins"].values() if c["fase"] in ("open", "pending"))

def _unreal(c, px):
    if c["fase"] != "open": return 0.0
    return _pnl_pct(c["ent"], px, c["side"]) / 100 * len(c["ent"]) * c["m"] - c["fund"]


def equity(s, precios):
    return s["cap"] + sum(_unreal(c, precios.get(m)) for m, c in s["coins"].items() if c["fase"] == "open" and precios.get(m))


class Cartera:
    """Una variante. paso_hora(ts, Pd, ctx, alza) procesa la vela 1h con apertura ts de todas las monedas disponibles."""

    def __init__(self, nombre, s=None):
        self.n = nombre; self.v = VARIANTES[nombre]; self.s = s or nuevo(self.v)
        self.cerrados = []; self.eventos = []

    def _shock(self, sd):
        x = self.s.get("shock", {}).get(str(sd))
        return bool(x) and getattr(self, "_t", None) is not None and self._t < pd.Timestamp(x)
    def _ev(self, ts, tipo, det): self.eventos.append((str(ts), tipo, det))

    # ---- un ciclo abierto en la vela j
    def _paso_ciclo(self, m, c, P, j, eq):
        v = self.v; o, h, l, cl = P["o"], P["h"], P["l"], P["c"]
        if c["fase"] == "pending":
            c.update(fase="open", ent=[float(o[j])], t0=str(P["idx"][j]), mae1=0.0, trail=False, peak=None, stop=None, fund=0.0)
            c["tp"] = float(engine._tp_price(P, j, c["ent"], c["side"], v))
        sd = c["side"]; ent = c["ent"]; atr = P["atr"][j - 1]; tx = v["trail_x"]
        c["fund"] += len(ent) * c["m"] * LEV * FUND_ANUAL / 8760
        if c["trail"]:
            if (sd == 1 and l[j] <= c["stop"]) or (sd == -1 and h[j] >= c["stop"]):
                # 08/12: el real mueve el stop del trailing al cierre de cada hora; si la vela abre pasándolo, sale a mercado (stop cruzado).
                # El stop en el TP se coloca al instante del toque: ese nivel no tiene hueco.
                hueco = c["stop"] != c["tp"] and ((sd == 1 and o[j] < c["stop"]) or (sd == -1 and o[j] > c["stop"]))
                return float(o[j] if hueco else c["stop"]), "trail"
            c["peak"] = float(max(c["peak"], h[j]) if sd == 1 else min(c["peak"], l[j]))
            c["stop"] = float(max(c["tp"], c["peak"] - tx * atr) if sd == 1 else min(c["tp"], c["peak"] + tx * atr))
            return None
        changed = False
        while len(ent) < v["max_e"]:
            lvl = ent[-1] - sd * v["dca"] * atr
            if not ((sd == 1 and l[j] <= lvl) or (sd == -1 and h[j] >= lvl)): break
            if self._shock(sd): break   # #18: sin DCA de ese lado durante el shock de BTC
            if _margen_usado(self.s) + c["m"] > MAX_MARGEN * eq:
                if not c.get("aviso_margen"): c["aviso_margen"] = 1; self._ev(P["idx"][j], "dca_sin_margen", f"{m} entrada {len(ent)+1} sin margen (80%)")
                break
            ent.append(float(lvl)); changed = True
        if changed: c["tp"] = float(engine._tp_price(P, j, ent, sd, v))
        ap = _avgp(ent); worst = l[j] if sd == 1 else h[j]
        w1 = float(np.mean([(worst / p - 1) * sd for p in ent]) * 100); c["mae1"] = min(c["mae1"], w1)
        if len(ent) >= v["max_e"]:
            slp = ap * (1 - sd * v["sl_dist"] / 100)
            if (sd == 1 and l[j] <= slp) or (sd == -1 and h[j] >= slp):
                ex = slp
                if changed and ((sd == 1 and slp >= ent[-1]) or (sd == -1 and slp <= ent[-1])): ex = float(ent[-1])   # stop ya cruzado
                return float(ex), "sl"
        elif v.get("emerg"):
            ep = ap * (1 - sd * v["emerg"] / 100)
            if (sd == 1 and l[j] <= ep) or (sd == -1 and h[j] >= ep): return float(ep), "sl_emerg"
        if LEV * w1 <= -95: return None, "liq"
        # 24/12/2026 (medición realista): sin TP en la vela de la recompra (igual que engine.py; config.TP_NO_EN_VELA_DCA)
        if changed and getattr(config, "TP_NO_EN_VELA_DCA", True): return None
        if (sd == 1 and h[j] >= c["tp"]) or (sd == -1 and l[j] <= c["tp"]):
            kk = v.get("trail_k", 0.0) * atr
            if not v.get("tp_fijo") and ((sd == 1 and cl[j] > c["tp"] + kk) or (sd == -1 and cl[j] < c["tp"] - kk)):
                c.update(trail=True, peak=float(cl[j]))
                c["stop"] = float(max(c["tp"], c["peak"] - tx * atr) if sd == 1 else min(c["tp"], c["peak"] + tx * atr))
                return None
            return float(c["tp"]), "tp"
        return None

    def _cerrar(self, m, c, ts, ex, res):
        n = len(c["ent"]); sd = c["side"]
        sl_slip = self.v.get("slip_sl", 0.0) if res in ("sl", "sl_emerg") else self.v.get("slip_mkt", 0.0) if res in ("tiempo", "corte_cascada", "trail") else 0.0
        if ex is not None: ex = ex * (1 - sd * sl_slip / 100)
        pct = -100.0 if res == "liq" else _pnl_pct(c["ent"], ex, sd)
        usdt = pct / 100 * n * c["m"] - (0.0 if res == "liq" else c["fund"])
        self.s["cap"] += usdt
        cyc = dict(side=sd, ini=c["t0"], fin=str(ts), ent=list(c["ent"]), n_ent=n, salida=ex, res=res, mae1=c["mae1"], L=None,
                   m=c["m"], usdt=usdt, pct6=pct, fund=c["fund"], tocado=bool(c["trail"]))
        self.cerrados.append((m, cyc))
        self.s["coins"][m] = dict(fase="idle")
        return cyc

    def _casc_vigente(self, sd, ts):
        t = self.s["casc"].get("L" if sd == 1 else "C")
        return bool(t) and (pd.Timestamp(ts) - pd.Timestamp(t)) / pd.Timedelta(hours=1) < CASCADA_H

    # ---- una hora completa
    def paso_hora(self, ts, Pd, ctx, alza):
        s = self.s; v = self.v; t_cierre = pd.Timestamp(ts) + pd.Timedelta(hours=1)
        self._t = pd.Timestamp(ts)
        if v.get("shock") and "BTC" in Pd:   # #18: BTC se mueve >= shock en 4 h (velas ya cerradas)
            jb = Pd["BTC"]["pos"].get(str(ts))
            if jb is not None and jb >= 5:
                cb = Pd["BTC"]["c"]; r4 = float(cb[jb - 1]) / float(cb[jb - 5]) - 1
                hasta = str(pd.Timestamp(ts) + pd.Timedelta(hours=v.get("shock_h", 12)))
                sh = s.setdefault("shock", {})
                if r4 <= -v["shock"]:
                    if not self._shock(1): self._ev(ts, "shock_btc", f"largos frenados {100*r4:+.1f}% en 4 h hasta {hasta[:16]}")
                    sh["1"] = hasta
                if r4 >= v["shock"]:
                    if not self._shock(-1): self._ev(ts, "shock_btc", f"cortos frenados {100*r4:+.1f}% en 4 h hasta {hasta[:16]}")
                    sh["-1"] = hasta
            if self._shock(1) or self._shock(-1): s["horas_shock"] = s.get("horas_shock", 0) + 1
        J = {m: P["pos"].get(str(ts)) for m, P in Pd.items()}
        J = {m: j for m, j in J.items() if j is not None and j >= 1}
        precios = {m: float(Pd[m]["c"][j]) for m, j in J.items()}
        eq0 = equity(s, precios)
        # 1) ciclos abiertos
        cerro = set()
        for m, c in list(s["coins"].items()):
            if c["fase"] not in ("open", "pending") or m not in J: continue
            r = self._paso_ciclo(m, c, Pd[m], J[m], eq0)
            if r:
                cyc = self._cerrar(m, c, ts, r[0], r[1]); cerro.add(m)
                if r[1] in ("sl", "sl_emerg", "liq") and cyc["pct6"] < 0 and not cyc["tocado"]:
                    s["casc"]["L" if c["side"] == 1 else "C"] = str(t_cierre)
                    self._ev(t_cierre, "cascada_activa", f"{m} cerró por {r[1]}: {CASCADA_H} h de corte para {'largos' if c['side'] == 1 else 'cortos'}")
        # 2) cierre por tiempo y corte en cascada (al cierre de la vela, a mercado)
        for m, c in list(s["coins"].items()):
            if c["fase"] != "open" or m not in J or c["trail"]: continue
            px = precios[m]
            if (t_cierre - pd.Timestamp(c["t0"])) / pd.Timedelta(hours=1) >= TIEMPO_H and c["t0"] >= v.get("tiempo_desde", ""):
                self._cerrar(m, c, ts, px, "tiempo"); cerro.add(m); continue
            if len(c["ent"]) >= CASCADA_ENT and self._casc_vigente(c["side"], t_cierre):
                self._cerrar(m, c, ts, px, "corte_cascada"); cerro.add(m)
        # 3) capital, escalones y freno diario
        eq = equity(s, precios); s["eq"] = eq
        if eq > s["peak"]: s["peak"] = eq
        dd = eq / s["peak"] - 1
        if v["escalones"]:
            e0 = s["esc"]
            if dd <= -0.25: s["esc"] = 2
            elif dd <= -0.15: s["esc"] = max(s["esc"], 1)
            if s["esc"] == 2 and dd > -0.15: s["esc"] = 1
            elif s["esc"] == 1 and eq >= s["peak"]: s["esc"] = 0
            if s["esc"] != e0:
                self._ev(t_cierre, "escalon_baja" if s["esc"] > e0 else "escalon_sube",
                         f"margen por entrada {100*ESCALONES[e0]:g}% -> {100*ESCALONES[s['esc']]:g}% (caída {100*dd:.1f}%)")
        dia = str((t_cierre.tz_localize("UTC").tz_convert(TZ_ARG) - pd.Timedelta(seconds=1)).date())
        if s["dia"] != dia:
            s["dia"] = dia; s["eq_dia"] = s.get("eq_prev", eq)
        s["eq_prev"] = eq
        if v["freno"] and s["freno_dia"] != dia and eq <= s["eq_dia"] * (1 - v["freno"]):
            s["freno_dia"] = dia; s["n_frenos"] += 1
            self._ev(t_cierre, "freno_diario", f"día {100*(eq/s['eq_dia']-1):.1f}%: no abre ciclos hasta las 00:00 ART")
        # 4) modo stop por BTC (horas) y señales nuevas
        bs_any = estado_btc(ctx, ts, v)
        if v["usa_stop"] and bs_any == "stop": s["horas_stop"] += 1
        if s["freno_dia"] == dia: return eq
        # pausas del real (25/11-28/11: 18% del total; desde 28/11: 25% del total o 15% del realizado). Se levantan a mano (/reanudar).
        s["cap_pk"] = max(s.get("cap_pk", s["cap"]), s["cap"])
        if not s.get("pausado"):
            if v.get("pausa_total") and dd <= -v["pausa_total"]: s["pausado"] = f"total {100*dd:.1f}%"
            elif v.get("pausa_real") and s["cap"] < s["cap_pk"] * (1 - v["pausa_real"]): s["pausado"] = f"realizado {100*(s['cap']/s['cap_pk']-1):.1f}%"
            if s.get("pausado"): self._ev(t_cierre, "pausa", s["pausado"])
        if s.get("pausado"): return eq
        cands = []
        for m, j in J.items():
            c = s["coins"].get(m) or {"fase": "idle"}
            if c["fase"] != "idle" or m in cerro: continue
            side = self._senal(Pd[m], j, ts, ctx)
            if side: cands.append((Pd[m]["atr"][j] / Pd[m]["c"][j] * 100 * abs(Pd[m]["rsi4"][j] - 50), m, side))
        cands.sort(key=lambda x: -x[0])
        tope = v["tope"] if not (v.get("tope_alza") and alza.get(str(ts))) else v["tope_alza"]
        mpct = ESCALONES[s["esc"]] if v["escalones"] else 0.01
        abiertas = 0
        for pot, m, side in cands:
            n_ab = sum(1 for c in s["coins"].values() if c["fase"] in ("open", "pending"))
            if n_ab >= tope: break
            if v.get("aperturas_hora") and abiertas >= v["aperturas_hora"]: break
            mm = mpct * eq
            if side == 1 and v.get("fac_flojo", 0.0) > 0 and estado_btc(ctx, ts, v) == "sin_largos": mm *= v["fac_flojo"]
            if _margen_usado(s) + mm > MAX_MARGEN * eq: break
            s["coins"][m] = dict(fase="pending", side=side, m=mm, ent=[], fund=0.0, trail=False)
            abiertas += 1
        return eq

    def _senal(self, P, j, ts, ctx):
        v = self.v; a = P["adx"][j]; r = P["rsi4"][j]
        adx_th, rl, rs, largos, cortos = v["adx_th"], v["rl"], v["rs"], True, True
        if v["por_estado"]:
            q = v["por_estado"].get(engine.estado_btc_de(P["idx"][j])) or {}
            adx_th = q.get("adx_th", adx_th); rl = q.get("rl", rl); rs = q.get("rs", rs); largos = q.get("largos", True)
        if not (a == a and r == r and a < adx_th): return 0
        bs = estado_btc(ctx, ts, v)
        if bs == "stop": return 0
        side = 0
        fac = v.get("fac_flojo", 0.0)
        if r <= rl and largos and (bs != "sin_largos" or fac > 0): side = 1
        elif r >= rs and cortos: side = -1
        if side == 1 and v.get("hondos"):
            N, E = v["hondos"]
            if sum(1 for c in self.s["coins"].values() if c["fase"] == "open" and c["side"] == 1 and len(c["ent"]) >= E) >= N: return 0
        if side and self._shock(side): return 0   # #18: sin aperturas de ese lado durante el shock
        if side and v.get("impulso") and j >= 15:
            h, l, c = P["h"], P["l"], P["c"]
            tr = [max(h[k] - l[k], abs(h[k] - c[k - 1]), abs(l[k] - c[k - 1])) for k in range(j - 13, j + 1)]
            atrp = (sum(tr) / 14) / c[j]
            if atrp > 0 and -side * (c[j] / c[j - 1] - 1) / atrp >= v["impulso"]: return 0
        return side


# ================================================================ Shadow: base, ciclo horario y reportes
def _db():
    import db; return db

def monedas_de(var):
    import config
    real = [m for m in config.MONEDAS if m != "ETH"]          # el OSC REAL excluye ETH
    if var["monedas"] == "real": return real
    return real + [m for m in config.CANDIDATAS if m not in real]

def init_tabla():
    db = _db()
    with db._lock, db._con() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS osc1_ciclos(id INTEGER PRIMARY KEY AUTOINCREMENT, variante TEXT, sym TEXT, side INTEGER, ini TEXT,
            fin TEXT, n_ent INTEGER, salida REAL, res TEXT, margen_ent REAL, pct_margen REAL, usdt REAL, funding REAL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS osc1_dia(fecha TEXT, variante TEXT, capital REAL, pct_dia REAL, caida REAL, escalon REAL,
            freno INTEGER, horas_stop INTEGER, PRIMARY KEY(fecha, variante))""")
        c.execute("CREATE TABLE IF NOT EXISTS osc1_ev(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, variante TEXT, tipo TEXT, detalle TEXT)")

def _st_get(vn):
    v = _db().meta_get("osc1_st_" + vn); return json.loads(v) if v else None

def _st_set(vn, s): _db().meta_set("osc1_st_" + vn, json.dumps(s))

def _con_pos(P):
    if "pos" not in P: P["pos"] = {str(t): i for i, t in enumerate(P["idx"])}
    return P

def actualizar(enviar=lambda m: None, Pd=None):
    """Llamar una vez por hora, después de procesar las monedas (CACHE lleno)."""
    db = _db(); init_tabla()
    Pd = {m: _con_pos(P) for m, P in (Pd if Pd is not None else CACHE).items()}
    if "BTC" not in Pd: return
    ctx, alza = contexto_btc(Pd["BTC"])
    ult = str(Pd["BTC"]["idx"][-1])
    for vn, var in VARIANTES.items():
        s = _st_get(vn)
        if s is None:                                   # arranque: sin pasado, desde la vela siguiente
            s = nuevo(var); s["ult_ts"] = ult; s["inicio"] = str(pd.Timestamp(ult) + pd.Timedelta(hours=1)); _st_set(vn, s); continue
        horas = [str(t) for t in Pd["BTC"]["idx"] if str(t) > s["ult_ts"]]
        if not horas: continue
        car = Cartera(vn, s); mon = set(monedas_de(var))
        P_var = {m: P for m, P in Pd.items() if m in mon}
        for ts in horas: car.paso_hora(pd.Timestamp(ts), P_var, ctx, alza)
        s["ult_ts"] = horas[-1]
        with db._lock, db._con() as con:
            for m, c in car.cerrados:
                con.execute("INSERT INTO osc1_ciclos(variante,sym,side,ini,fin,n_ent,salida,res,margen_ent,pct_margen,usdt,funding) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                            (vn, m, c["side"], c["ini"], str(pd.Timestamp(c["fin"]) + pd.Timedelta(hours=1)), c["n_ent"], c["salida"], c["res"],
                             c["m"], c["pct6"], c["usdt"], c["fund"]))
            for ts, tipo, det in car.eventos:
                con.execute("INSERT INTO osc1_ev(ts,variante,tipo,detalle) VALUES(?,?,?,?)", (ts, vn, tipo, det))
            dd = s["eq"] / s["peak"] - 1
            con.execute("INSERT OR REPLACE INTO osc1_dia VALUES(?,?,?,?,?,?,?,?)",
                        (s["dia"], vn, s["eq"], 100 * (s["eq"] / s["eq_dia"] - 1), 100 * dd, 100 * (ESCALONES[s["esc"]] if var["escalones"] else 0.01),
                         int(s["freno_dia"] == s["dia"]), s["horas_stop"]))
        for m, c in car.cerrados:      # mismos ciclos en el /csv de siempre (pnl3/pnl5 = % del margen a 3x/5x, como las demás configs)
            try:
                pn = {L: (-100.0 if c["res"] == "liq" else float(engine.pnl_puntos(c["ent"], c["salida"], c["side"], L, FEE))) for L in (3, 5)}
                db.guardar_ciclo(vn, m, c, pn[3], pn[5])
            except Exception: pass
        for ts, tipo, det in car.eventos:
            if tipo in ("escalon_baja", "escalon_sube", "freno_diario"): enviar(f"🟡 SHADOW {vn}: {tipo} · {det}")
        _st_set(vn, s)


def _filas():
    db = _db(); init_tabla()
    with db._lock, db._con() as c:
        C = [dict(r) for r in c.execute("SELECT * FROM osc1_ciclos ORDER BY id").fetchall()]
        D = [dict(r) for r in c.execute("SELECT * FROM osc1_dia ORDER BY fecha, variante").fetchall()]
    return C, D

def texto():
    C, D = _filas(); l = ["🧪 <b>OSC1</b> (OSC como cartera, 1.000 USDT virtuales por variante, 6x)"]
    for vn, var in VARIANTES.items():
        s = _st_get(vn)
        if not s: continue
        ini = pd.Timestamp(s.get("inicio") or s["ult_ts"]); fin = pd.Timestamp(s["ult_ts"]) + pd.Timedelta(hours=1)
        dias = max((fin - ini).total_seconds() / 86400, 1 / 24)
        k0 = float(var.get("cap0", CAP0)); g = (s["eq"] / k0) ** (1 / dias) - 1
        dmax = min([d["caida"] for d in D if d["variante"] == vn] + [100 * (s["eq"] / s["peak"] - 1)])
        filas = [d for d in D if d["variante"] == vn]
        hoy = filas[-1]["pct_dia"] if filas else 0.0; ayer = filas[-2]["pct_dia"] if len(filas) > 1 else None
        cs = [c for c in C if c["variante"] == vn]; n = len(cs)
        w = sum(1 for c in cs if c["usdt"] > 0); sl = sum(1 for c in cs if c["res"] in ("sl", "sl_emerg", "liq"))
        t72 = sum(1 for c in cs if c["res"] == "tiempo"); cc = sum(1 for c in cs if c["res"] == "corte_cascada")
        ab = sum(1 for c in s["coins"].values() if c.get("fase") in ("open", "pending"))
        l.append(f"\n<b>{vn}</b> capital {s['eq']:.0f} ({100*(s['eq']/k0-1):+.1f}%) · {100*g:+.2f}%/día · hoy {hoy:+.2f}%"
                 + (f" · ayer {ayer:+.2f}%" if ayer is not None else "") + f" · caída máx {dmax:.1f}%")
        l.append(f"ciclos {n} · ganados {100*w/n if n else 0:.0f}% · SL {sl} · 72 h {t72} · cascada {cc} · abiertos {ab}"
                 + (f" · escalón {100*ESCALONES[s['esc']]:g}%" if var["escalones"] else " · margen 1%")
                 + (f" · frenos {s['n_frenos']}" if var["freno"] else "")
                 + (f" · horas en stop BTC {s['horas_stop']}" if var["usa_stop"] else "")
                 + (f" · ⛔ PAUSADO ({s['pausado']}): /gemelo_reanudar" if s.get("pausado") else ""))
    return "\n".join(l)

def texto_corto():
    C, D = _filas(); out = []
    for vn in VARIANTES:
        s = _st_get(vn)
        if not s: continue
        k0 = float(VARIANTES[vn].get("cap0", CAP0))
        filas = [d for d in D if d["variante"] == vn]
        ini = pd.Timestamp(s.get("inicio") or s["ult_ts"]); dias = max((pd.Timestamp(s["ult_ts"]) + pd.Timedelta(hours=1) - ini).total_seconds() / 86400, 1 / 24)
        g = (s["eq"] / k0) ** (1 / dias) - 1
        out.append(f"{vn} hoy {filas[-1]['pct_dia'] if filas else 0:+.2f}% · {100*g:+.2f}%/día · caída {100*(s['eq']/s['peak']-1):.1f}%")
    return "🧪 OSC1: " + (" | ".join(out) if out else "sin datos")

def texto_gemelo(vn="GEMELO"):
    """GEMELO (o GEMELO_SHOCK): capital, % desde el arranque, caída, ciclos por resultado y por cantidad de entradas."""
    C, D = _filas(); s = _st_get(vn); var = VARIANTES[vn]
    if not s: return f"🧪 {vn}: todavía sin datos (arranca en la próxima vela)."
    k0 = float(var["cap0"]); cs = [c for c in C if c["variante"] == vn]
    filas = [d for d in D if d["variante"] == vn]; dmax = min([d["caida"] for d in filas] + [100 * (s["eq"] / s["peak"] - 1)])
    l = [f"🧪 <b>{vn}</b>" + (" del OSC REAL" if vn == "GEMELO" else " (gemelo + freno shock BTC 4%/4 h)") + f" (desde {str(s.get('inicio',''))[:16]} UTC, capital inicial {k0:.2f})",
         f"Capital {s['eq']:.2f} ({100*(s['eq']/k0-1):+.2f}%) · realizado {s['cap']:.2f} · caída máx {dmax:.1f}%"
         + (f" · ⛔ PAUSADO ({s['pausado']})" if s.get("pausado") else "")
         + (f" · horas con shock {s.get('horas_shock', 0)}" if var.get("shock") else "")]
    if cs:
        n = len(cs); w = sum(1 for c in cs if c["usdt"] > 0)
        l.append(f"Ciclos {n} · ganados {100*w/n:.0f}% · USDT {sum(c['usdt'] for c in cs):+.2f}")
        for k in range(1, 7):
            x = [c for c in cs if c["n_ent"] == k]
            if x: l.append(f"  {k} entr.: {len(x)} · {sum(c['usdt'] for c in x):+.2f}")
        res = {}
        for c in cs: res[c["res"]] = res.get(c["res"], 0) + 1
        l.append("Salidas: " + ", ".join(f"{k} {v}" for k, v in sorted(res.items())))
    ab = [(m, c) for m, c in s["coins"].items() if c.get("fase") == "open"]
    l.append(f"Abiertos {len(ab)}" + (": " + ", ".join(f"{m} {'L' if c['side']==1 else 'C'}{len(c['ent'])}" for m, c in ab) if ab else ""))
    return "\n".join(l)

def reanudar_gemelo():
    out = []
    for vn in ("GEMELO", "GEMELO_SHOCK"):
        s = _st_get(vn)
        if s and s.get("pausado"):
            s["pausado"] = False; s["peak"] = s["eq"]; s["cap_pk"] = s["cap"]; _st_set(vn, s); out.append(vn)
    return ("Reanudado: " + ", ".join(out) + " (como /reanudar en el real).") if out else "Ningún gemelo está pausado."

def csv_dias():
    C, D = _filas(); b = io.StringIO(); w = csv.writer(b)
    w.writerow(["fecha_art", "variante", "capital", "pct_dia", "caida_pct", "margen_entrada_pct", "freno", "horas_stop_acum"])
    for d in D: w.writerow([d["fecha"], d["variante"], round(d["capital"], 2), round(d["pct_dia"], 3), round(d["caida"], 2), d["escalon"], d["freno"], d["horas_stop"]])
    w.writerow([]); w.writerow(["id", "variante", "sym", "side", "ini_utc", "fin_utc", "n_ent", "salida", "res", "margen_ent", "pct_margen", "usdt", "funding"])
    for c in C: w.writerow([c[k] for k in ("id", "variante", "sym", "side", "ini", "fin", "n_ent", "salida", "res", "margen_ent", "pct_margen", "usdt", "funding")])
    return b.getvalue().encode()
