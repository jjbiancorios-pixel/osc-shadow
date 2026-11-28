# bajar_velas_candidatas.py — baja velas de 1 hora de Binance (data.binance.vision, público y gratis, sin cuenta)
# para las monedas CANDIDATAS al OSC REAL, y arma UN solo zip: velas_candidatas.zip, en esta misma carpeta.
# Uso: python bajar_velas_candidatas.py   (no usa claves ni datos personales)
import os, io, zipfile, urllib.request, urllib.error, datetime, time

MONEDAS = ["EIGEN","JTO","JUP","RUNE","IMX","MINA","NEO","DYDX","PENDLE","GALA","RENDER","STX","ENS","LPT",
           "COMP","LDO","ZK","ORDI","ZRO","CYBER","BTC"]
DESDE = (2026, 1)
HOY = datetime.date.today()
HASTA = (HOY.year, HOY.month - 1) if HOY.month > 1 else (HOY.year - 1, 12)   # último mes completo
URL = "https://data.binance.vision/data/spot/monthly/klines/{p}/1h/{p}-1h-{y}-{m:02d}.zip"

def meses():
    y, m = DESDE
    while (y, m) <= HASTA:
        yield y, m
        m += 1
        if m == 13: y, m = y + 1, 1

def bajar(url):
    for intento in range(4):                      # reintenta si se corta la conexión
        try:
            with urllib.request.urlopen(url, timeout=60) as r: return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404: return None         # ese mes no existe (moneda no cotizaba): normal
            time.sleep(3 * (intento + 1))
        except Exception:
            time.sleep(3 * (intento + 1))
    return "ERROR"

carpeta = os.path.dirname(os.path.abspath(__file__))
salida = os.path.join(carpeta, "velas_candidatas.zip")
ok = falta = err = 0
with zipfile.ZipFile(salida, "w", zipfile.ZIP_DEFLATED) as z:
    for mon in MONEDAS:
        par = mon + "USDT"; e0 = err
        for y, m in meses():
            d = bajar(URL.format(p=par, y=y, m=m))
            if d is None: falta += 1; continue
            if d == "ERROR": err += 1; continue
            with zipfile.ZipFile(io.BytesIO(d)) as zz:
                for n in zz.namelist(): z.writestr(f"{par}/{n}", zz.read(n))
            ok += 1
            time.sleep(0.3)
        print(f"{par}: listo" + (f" ({err - e0} meses con error de conexión)" if err > e0 else ""))
print(f"\nTerminado: {ok} meses bajados, {falta} no existen, {err} con error de conexión. Archivo: {salida}")
print("Mandá ese único zip a Claude." + (" (Si hubo errores de conexión, podés volver a correrlo.)" if err else ""))
