"""mercado.py — "MERCADO": registro diario de funding de 30 días, Fear & Greed y cierre de BTC y ETH (solo registro, no opera).
Pedido de Juanjo del 05/12/2026 (ver claude/Spec_MERCADO_Shadow_2026-12-05.md del proyecto).
  - Una fila por día UTC cerrado (se registra en la primera pasada después de las 00:10 UTC).
  - Funding (perpetuos USDT): BingX (historial público); si falla, OKX; si falla, Binance Futures. Se anota la fuente.
  - FUND30_NEG (BTC y ETH por separado) = 1 si la SUMA de los cobros de funding de los últimos 30 días es < 0.
    Se usa la suma y no el promedio porque la frecuencia de cobro puede cambiar (8 h, 4 h, 1 h).
  - MIEDO_EXT = 1 si Fear & Greed (alternative.me) ≤ 10.
  - Cierres diarios de BTC y ETH: velas 1d de BingX (respaldo: Binance spot público). 2 consultas por día.
  - Al arrancar completa los últimos 30 días (solo datos) para que las marcas valgan desde el primer día.
  - Aviso por Telegram SOLO cuando una marca cambia (se enciende o se apaga).
No usa claves, no opera y no cambia ninguna regla de ningún bot. Todo error se registra y NO afecta al Shadow."""
import io, csv, time, requests, pandas as pd
from datetime import datetime, timezone, timedelta
import db, config

FNG_URL = "https://api.alternative.me/fng/"
OKX_URL = "https://www.okx.com"
BINANCE_FUT = "https://fapi.binance.com"
BINANCE_SPOT = "https://data-api.binance.vision"
MONEDAS = ("BTC", "ETH")
VENTANA_D = 30
MIEDO_UMBRAL = 10
ARRANQUE_D = 30
HORA_MIN = (0, 10)          # UTC: recién después de 00:10 se registra el día anterior
COLS = ["fecha", "btc_cierre", "eth_cierre",
        "btc_fund_ult", "btc_fund_30d_suma", "btc_fund_30d_prom", "btc_n_cobros",
        "eth_fund_ult", "eth_fund_30d_suma", "eth_fund_30d_prom", "eth_n_cobros",
        "fng_valor", "fng_texto", "btc_fund30_neg", "eth_fund30_neg", "miedo_ext", "fuente_funding"]
MARCAS = (("btc_fund30_neg", "el funding de 30 días de BTC"), ("eth_fund30_neg", "el funding de 30 días de ETH"),
          ("miedo_ext", "el miedo extremo (Fear & Greed ≤ 10)"))

def init_tabla():
    with db._lock, db._con() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS mercado_diario(fecha TEXT PRIMARY KEY, btc_cierre REAL, eth_cierre REAL,
            btc_fund_ult REAL, btc_fund_30d_suma REAL, btc_fund_30d_prom REAL, btc_n_cobros INTEGER,
            eth_fund_ult REAL, eth_fund_30d_suma REAL, eth_fund_30d_prom REAL, eth_n_cobros INTEGER,
            fng_valor INTEGER, fng_texto TEXT, btc_fund30_neg INTEGER, eth_fund30_neg INTEGER, miedo_ext INTEGER, fuente_funding TEXT)""")

def _get(url, params, timeout=20):
    return requests.get(url, params=params, timeout=timeout).json()

# ---------------------------------------------------------------- funding: lista [(ms, tasa)] ordenada por tiempo
def _fund_bingx(m, desde_ms):
    r = _get(f"{config.BINGX_URL}/openApi/swap/v2/quote/fundingRate", {"symbol": f"{m}-USDT", "startTime": desde_ms, "limit": 1000})
    data = r.get("data") or []
    out = [(int(x["fundingTime"]), float(x["fundingRate"])) for x in data if isinstance(x, dict) and x.get("fundingTime") is not None]
    if not out: raise ValueError(f"BingX sin funding {m}: {str(r)[:120]}")
    return out

def _fund_okx(m, desde_ms):
    out, after = [], None
    for _ in range(10):                      # de a 100 cobros, hacia atrás
        p = {"instId": f"{m}-USDT-SWAP", "limit": 100}
        if after: p["after"] = after
        data = _get(f"{OKX_URL}/api/v5/public/funding-rate-history", p).get("data") or []
        if not data: break
        out += [(int(x["fundingTime"]), float(x.get("realizedRate") or x["fundingRate"])) for x in data]
        after = data[-1]["fundingTime"]
        if int(after) <= desde_ms: break
    out = [x for x in out if x[0] >= desde_ms]
    if not out: raise ValueError(f"OKX sin funding {m}")
    return out

def _fund_binance(m, desde_ms):
    r = _get(f"{BINANCE_FUT}/fapi/v1/fundingRate", {"symbol": f"{m}USDT", "startTime": desde_ms, "limit": 1000})
    if not isinstance(r, list) or not r: raise ValueError(f"Binance sin funding {m}: {str(r)[:120]}")
    return [(int(x["fundingTime"]), float(x["fundingRate"])) for x in r]

def _funding(dias):
    """Devuelve ({moneda: [(ms, tasa)]}, fuente). Las dos monedas salen de la misma fuente; si ninguna anda, ({}, '')."""
    desde = int((datetime.now(timezone.utc) - timedelta(days=dias)).timestamp() * 1000)
    for fuente, f in (("bingx", _fund_bingx), ("okx", _fund_okx), ("binance", _fund_binance)):
        try:
            out = {}
            for m in MONEDAS:
                out[m] = sorted(set(f(m, desde))); time.sleep(0.3)
            return out, fuente
        except Exception:
            continue
    return {}, ""

def _calc(serie, fin_ms):
    """Sobre los cobros de los 30 días que terminan en fin_ms: (último %, suma %, promedio %, n)."""
    ini_ms = fin_ms - VENTANA_D * 86400 * 1000
    v = [t for ms, t in serie if ini_ms < ms <= fin_ms]
    if not v: return None, None, None, 0
    ult = [t for ms, t in serie if ms <= fin_ms][-1]
    return 100 * ult, 100 * sum(v), 100 * sum(v) / len(v), len(v)

# ---------------------------------------------------------------- Fear & Greed y cierres diarios
def _fng(limit):
    for _ in range(2):                       # no más de 2 intentos
        try:
            r = _get(FNG_URL, {"limit": limit, "format": "json"})
            return {datetime.fromtimestamp(int(x["timestamp"]), timezone.utc).strftime("%Y-%m-%d"): (int(x["value"]), x.get("value_classification", ""))
                    for x in r.get("data") or []}
        except Exception:
            time.sleep(2)
    return {}

def _cierres(m, limit):
    """{fecha 'AAAA-MM-DD': cierre} de velas diarias cerradas (día UTC)."""
    rows = []
    try:
        r = _get(f"{config.BINGX_URL}/openApi/swap/v3/quote/klines", {"symbol": f"{m}-USDT", "interval": "1d", "limit": limit})
        rows = [(int(k["time"]), float(k["close"])) if isinstance(k, dict) else (int(k[0]), float(k[4])) for k in (r.get("data") or [])]
    except Exception: rows = []
    if len(rows) < 2:
        try:
            r = _get(f"{BINANCE_SPOT}/api/v3/klines", {"symbol": f"{m}USDT", "interval": "1d", "limit": limit})
            rows = [(int(k[0]), float(k[4])) for k in r] if isinstance(r, list) else []
        except Exception: rows = []
    hoy = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out = {datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d"): c for ms, c in rows}
    out.pop(hoy, None)                       # la vela de hoy todavía no cerró
    return out

# ---------------------------------------------------------------- armado de filas
def _fila(fecha, F, fuente, FNG, C):
    fin_ms = int((datetime.strptime(fecha, "%Y-%m-%d").replace(tzinfo=timezone.utc) + timedelta(days=1)).timestamp() * 1000)
    d = {"fecha": fecha, "btc_cierre": C["BTC"].get(fecha), "eth_cierre": C["ETH"].get(fecha), "fuente_funding": fuente or None}
    for m in MONEDAS:
        k = m.lower()
        u, s, p, n = _calc(F.get(m) or [], fin_ms) if F else (None, None, None, 0)
        d.update({f"{k}_fund_ult": u, f"{k}_fund_30d_suma": s, f"{k}_fund_30d_prom": p, f"{k}_n_cobros": n,
                  f"{k}_fund30_neg": (None if s is None else int(s < 0))})
    v = FNG.get(fecha)
    d["fng_valor"], d["fng_texto"] = (v[0], v[1]) if v else (None, None)
    d["miedo_ext"] = None if v is None else int(v[0] <= MIEDO_UMBRAL)
    return d

def _guardar(d):
    with db._lock, db._con() as c:
        c.execute(f"INSERT OR REPLACE INTO mercado_diario({','.join(COLS)}) VALUES({','.join('?' * len(COLS))})", [d.get(k) for k in COLS])

def _filas():
    init_tabla()
    with db._lock, db._con() as c: return [dict(r) for r in c.execute("SELECT * FROM mercado_diario ORDER BY fecha").fetchall()]

def _avisos(prev, d):
    """Mensajes por cada marca que cambió entre el día anterior y hoy (si alguna de las dos no tiene dato, no avisa)."""
    out = []
    for k, nombre in MARCAS:
        a, b = (prev or {}).get(k), d.get(k)
        if a is None or b is None or a == b: continue
        if k == "miedo_ext":
            det = f"Fear & Greed {d.get('fng_valor')}"
            txt = f"se ENCENDIÓ {nombre}" if b else f"se APAGÓ {nombre}"
        else:
            m = k[:3]; s = d.get(f"{m}_fund_30d_suma")
            det = f"suma 30 días {s:+.3f}% · Fear & Greed {d.get('fng_valor') if d.get('fng_valor') is not None else 's/d'}"
            txt = f"{nombre} pasó a {'NEGATIVO' if b else 'POSITIVO'}"
        out.append(f"🌡 MERCADO ({d['fecha']}): {txt} ({det}). Solo registro: no cambia ningún bot.")
    return out

def actualizar(enviar=lambda m: None, ahora=None):
    """Llamar una vez por hora. Trabaja una vez por día (después de las 00:10 UTC) sobre el día UTC cerrado."""
    init_tabla()
    ahora = ahora or datetime.now(timezone.utc)
    if (ahora.hour, ahora.minute) < HORA_MIN: return
    ayer = (ahora - timedelta(days=1)).strftime("%Y-%m-%d")
    if db.meta_get("mercado_ult") == ayer: return
    F = _filas(); arranque = not F
    dias = ARRANQUE_D if arranque else 1
    fechas = [(ahora - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(dias, 0, -1)]
    Fund, fuente = _funding(VENTANA_D + dias + 2)
    FNG = _fng(dias + 2)
    C = {m: _cierres(m, dias + 3) for m in MONEDAS}
    nuevas = [_fila(f, Fund, fuente, FNG, C) for f in fechas]
    for d in nuevas: _guardar(d)
    db.meta_set("mercado_ult", ayer)
    if arranque:
        d = nuevas[-1]
        enviar("🌡 <b>MERCADO</b> arrancó (solo registro, no opera). Completé los últimos %d días.\n%s" % (len(nuevas), _linea_hoy(d)))
        return
    # para cada marca se compara con el último día anterior que tenga dato (un día sin dato no corta la racha)
    prev = {}
    for k, _ in MARCAS:
        for x in reversed(F):
            if x["fecha"] < nuevas[-1]["fecha"] and x.get(k) is not None: prev[k] = x[k]; break
    for msg in _avisos(prev, nuevas[-1]): enviar(msg)

# ---------------------------------------------------------------- reportes
def _f(x, nd=3):
    return "s/d" if x is None else f"{x:+.{nd}f}%"

def _si(x):
    return "s/d" if x is None else ("SÍ" if x else "no")

def _linea_hoy(d):
    fng = f"{d['fng_valor']} ({d['fng_texto']})" if d.get("fng_valor") is not None else "s/d"
    return (f"{d['fecha']} · BTC funding últ {_f(d['btc_fund_ult'], 4)}, 30 d {_f(d['btc_fund_30d_suma'])} · "
            f"ETH funding últ {_f(d['eth_fund_ult'], 4)}, 30 d {_f(d['eth_fund_30d_suma'])} · F&G {fng}"
            f"\nMarcas: FUND30_NEG BTC {_si(d['btc_fund30_neg'])} · ETH {_si(d['eth_fund30_neg'])} · MIEDO_EXT {_si(d['miedo_ext'])}"
            + (f" · fuente funding: {d['fuente_funding']}" if d.get("fuente_funding") else " · funding: sin dato"))

def _racha(F, k):
    """Si la marca está encendida en el último día: (fecha de inicio, días seguidos)."""
    n = 0
    for d in reversed(F):
        if d.get(k) == 1: n += 1
        else: break
    return (F[-n]["fecha"], n) if n else (None, 0)

def texto():
    F = _filas()
    if not F: return "🌡 MERCADO: todavía sin datos (registra una vez por día, después de las 00:10 UTC)."
    d = F[-1]
    l = [f"🌡 <b>MERCADO</b> (solo registro) · desde {F[0]['fecha']} · {len(F)} días", "Hoy: " + _linea_hoy(d), ""]
    for k, nombre in (("btc_fund30_neg", "FUND30_NEG BTC"), ("eth_fund30_neg", "FUND30_NEG ETH"), ("miedo_ext", "MIEDO_EXT")):
        ini, n = _racha(F, k); tot = sum(1 for x in F if x.get(k) == 1)
        l.append(f"{nombre}: " + (f"SÍ desde el {ini[8:10]}/{ini[5:7]} ({n} días)" if n else "no") + f" · {tot} días en total")
    l.append("\nÚltimos 7 días (BTC cierre · fund 30 d BTC/ETH · F&G):")
    for x in F[-7:]:
        c = f"{x['btc_cierre']:,.0f}" if x.get("btc_cierre") else "s/d"
        l.append(f"{x['fecha'][5:]} · {c} · {_f(x['btc_fund_30d_suma'], 2)} / {_f(x['eth_fund_30d_suma'], 2)} · {x['fng_valor'] if x.get('fng_valor') is not None else 's/d'}")
    return "\n".join(l)

def texto_corto():
    F = _filas()
    if not F: return "🌡 MERCADO: sin datos todavía."
    d = F[-1]
    return (f"🌡 MERCADO {d['fecha']}: fund 30 d BTC {_f(d['btc_fund_30d_suma'], 2)} · ETH {_f(d['eth_fund_30d_suma'], 2)} · "
            f"F&G {d['fng_valor'] if d.get('fng_valor') is not None else 's/d'} · FUND30_NEG BTC {_si(d['btc_fund30_neg'])} · MIEDO_EXT {_si(d['miedo_ext'])}")

def csv_todo():
    F = _filas(); buf = io.StringIO(); w = csv.writer(buf); w.writerow(COLS)
    for d in F: w.writerow([d.get(k) for k in COLS])
    return buf.getvalue().encode()
