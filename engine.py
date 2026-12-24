"""engine.py — motor del ciclo de oscilación/DCA. Port EXACTO de bt/osc.py (cycle_sim), pero con estado,
para procesar vela cerrada por vela cerrada. Sin I/O."""
import numpy as np
import config, pandas as pd

def adx_series(h, l, c, p=14):
    up = h.diff(); dn = -l.diff()
    pdm = np.where((up > dn) & (up > 0), up, 0.0); mdm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1/p, adjust=False).mean()
    pdi = 100 * pd.Series(pdm, index=h.index).ewm(alpha=1/p, adjust=False).mean() / atr.replace(0, np.nan)
    mdi = 100 * pd.Series(mdm, index=h.index).ewm(alpha=1/p, adjust=False).mean() / atr.replace(0, np.nan)
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return dx.ewm(alpha=1/p, adjust=False).mean(), tr.rolling(14).mean()

def rsi_roll(c, p=14):
    d = c.diff(); g = d.clip(lower=0).rolling(p).mean(); l = (-d.clip(upper=0)).rolling(p).mean()
    return 100 - 100 / (1 + g / l.replace(0, np.nan))

def prep(d):
    """d: DataFrame 1h con columnas o,h,l,c,v e índice datetime = hora de APERTURA de cada vela (solo velas cerradas)."""
    h4 = d.resample('4h', label='left', closed='left').agg({'o':'first','h':'max','l':'min','c':'last','v':'sum'}).dropna()
    adx, atr = adx_series(d.h, d.l, d.c)
    rsi4 = rsi_roll(h4.c)
    close_t = d.index + pd.Timedelta(hours=1)
    k = h4.index.get_indexer(close_t.floor('4h') - pd.Timedelta(hours=4))
    r4 = np.where(k >= 0, rsi4.values[np.clip(k, 0, None)], np.nan)
    return dict(o=d.o.values, h=d.h.values, l=d.l.values, c=d.c.values, adx=adx.values, atr=atr.values, rsi4=r4,
                idx=d.index, h4c=h4.c.values, h4v=h4.v.values, k4=k)

def hvn(P, i, price, direccion, nb=24, look=100):
    k = P['k4'][i]
    if k < 20: return None
    c = P['h4c'][max(0, k-look+1):k+1]; v = P['h4v'][max(0, k-look+1):k+1]
    lo, hi = c.min(), c.max()
    if hi <= lo: return None
    w = (hi - lo) / nb; b = np.minimum(((c - lo) / w).astype(int), nb - 1); bins = np.bincount(b, weights=v, minlength=nb)
    left = np.r_[-1, bins[:-1]]; right = np.r_[bins[1:], -1]
    nodes = lo + (np.where((bins > left) & (bins > right) & (bins > 0))[0] + 0.5) * w
    cand = nodes[nodes > price] if direccion == 1 else nodes[nodes < price]
    if len(cand): return cand[np.argmin(np.abs(cand - price))]
    return hi if direccion == 1 else lo

def _lev_senal(P, j, cfg):
    """Apalancamiento por ciclo = min(lev_max, lev_k / ATR%) (mínimo 3x), con el ATR% de la vela de la señal. None si la config usa apalancamiento fijo."""
    k = cfg.get('lev_k')
    if not k: return None
    atrp = P['atr'][j] / P['c'][j] * 100
    if atrp != atrp or atrp <= 0: return float(cfg.get('lev_max', 20))
    return float(max(3.0, min(cfg.get('lev_max', 20), k / atrp)))

# Contexto de BTC por vela 1h (clave: apertura de la vela como str) -> (caída % desde máx. 7d, suba % desde mín. 7d, variación % 24h).
# Lo carga main.py antes de procesar las monedas. Solo lo usan las configs con btc_dd (protección BTC).
BTC_CTX = {}
# 15/11/2026: un contexto por cada par (btc_dd, btc_dd_rel) distinto, para que cada config use SU umbral (antes todas usaban el de I).
BTC_CTXS = {}

def btc_contexto(idx, dd, up, r24, cfg):
    """Arma BTC_CTX con HISTÉRESIS (evita que el filtro se prenda y apague en el umbral):
    - sin_largos: se activa con caída >= btc_dd desde el máx. 7d y se libera recién cuando la caída es < btc_dd_rel.
    - stop: se activa al superar algún extremo y se libera cuando todos vuelven por debajo de btc_stop_rel x extremo."""
    ctx = {}; sl = False; stp = False; f = cfg.get('btc_stop_rel', 0.8)
    for t, a, b, d in zip(idx, dd, up, r24):
        if a != a or b != b or d != d: continue
        extremo = a <= -cfg['btc_stop_dd'] or b >= cfg['btc_stop_up'] or d <= -cfg['btc_stop_r24'] or d >= cfg['btc_stop_r24_up']
        calma = a > -cfg['btc_stop_dd'] * f and b < cfg['btc_stop_up'] * f and d > -cfg['btc_stop_r24'] * f and d < cfg['btc_stop_r24_up'] * f
        if not stp and extremo: stp = True
        elif stp and calma: stp = False
        if not sl and a <= -cfg['btc_dd']: sl = True
        elif sl and a > -cfg.get('btc_dd_rel', cfg['btc_dd']): sl = False
        ctx[str(t)] = (float(a), float(b), float(d), sl, stp)
    return ctx

# Estado de BTC por día (22/11/2026, config JR): {"AAAA-MM-DD": "alc" | "rango" | "baj"}, vigente durante ese día UTC
# (calculado con el cierre diario del día anterior). Lo carga estado_btc.py antes de procesar las monedas.
ESTADO_BTC = {}

def estado_btc_de(ts):
    """Estado de BTC vigente al CIERRE de la vela 1h que abre en ts (sin mirar el futuro). None si no hay dato."""
    return ESTADO_BTC.get(str((pd.Timestamp(ts) + pd.Timedelta(hours=1)).date()))

def btc_estado(ts, cfg):
    """'ok' | 'sin_largos' | 'stop' según BTC en la vela ts. Sin dato: 'ok' (no bloquea)."""
    if not cfg.get('btc_dd'): return 'ok'
    ctx = BTC_CTXS.get((cfg['btc_dd'], cfg.get('btc_dd_rel', cfg['btc_dd'])), BTC_CTX)
    x = ctx.get(str(ts))
    if x is None: return 'ok'
    if x[4]: return 'stop'
    if x[3]: return 'sin_largos'
    return 'ok'

# Freno por rachas de SL (solo config JF): si hay >= freno_n SL (de cualquier moneda) dentro de freno_h horas, no se abren ciclos NUEVOS
# durante freno_h horas desde el último SL. Los ciclos abiertos siguen su curso. FRENO_SL lo carga main.py (hora de cierre de cada SL).
FRENO_SL = {}   # clave de config (p. ej. "JF") -> lista de horas de cierre de sus SL

def freno_activo(t, cfg):
    n = cfg.get('freno_n')
    if not n: return False
    h = pd.Timedelta(hours=cfg['freno_h']); t = pd.Timestamp(t); L = FRENO_SL.get(cfg.get('freno_key'), [])
    for s in L:
        if s <= t < s + h and sum(1 for x in L if s - h < x <= s) >= n: return True
    return False

def nuevo_estado():
    return {"fase": "idle", "side": 0, "ent": [], "t0": None, "mae1": 0.0, "tp": None, "trail": False, "peak": None, "stop": None, "parc": None, "bej": {}}

def _avgp(ent): return len(ent) / sum(1 / p for p in ent)

def _tp_price(P, j, ent, sd, cfg):
    ref = _avgp(ent)
    hv = hvn(P, j - 1, ref, sd)
    if hv is None: return ref * (1 + sd * cfg['tp_fixed'] / 100)
    tp = hv * (1 - sd * cfg['tp_off'] / 100)
    return max(tp, ref * (1 + cfg['tp_min'] / 100)) if sd == 1 else min(tp, ref * (1 - cfg['tp_min'] / 100))

def pnl_puntos(ent, ex, sd, L, fee):
    """PnL en puntos de % de margen (con comisión taker en entradas+salida)."""
    return L * np.mean([(ex / p - 1) * sd for p in ent]) * 100 - fee * 2 * L * 100


def _eff_exit(st, ent, ex, sd, fee):
    """Si hubo cierre PARCIAL a equilibrio, devuelve el precio de salida equivalente (único) que da el mismo PnL ponderado.
    El PnL es proporcional al apalancamiento, por eso la equivalencia vale para cualquier L."""
    pc = st.get('parc')
    if not pc: return ex
    f, h1 = pc
    m = sum(1 / p for p in ent) / len(ent)
    h2 = sd * (ex * m - 1) * 100 - fee * 200
    ht = f * h1 + (1 - f) * h2
    return ((ht + fee * 200) / (100 * sd) + 1) / m

def _h_be(ent, be, sd, fee):
    m = sum(1 / p for p in ent) / len(ent)
    return sd * (be * m - 1) * 100 - fee * 200

def paso(st, P, j, cfg, L_flujo=5):
    """Procesa la vela cerrada j. Devuelve dict del ciclo si cerró en esta vela, si no None. Muta st."""
    o, h, l = P['o'], P['h'], P['l']
    if st['fase'] == 'pending':
        sd = st['side']
        st.update(fase='open', ent=[float(o[j])], t0=str(P['idx'][j]), mae1=0.0)
        st['tp'] = float(_tp_price(P, j, st['ent'], sd, cfg))
    if st['fase'] == 'open':
        sd = st['side']; ent = st['ent']
        atr = P['atr'][j - 1]
        tx = cfg.get('trail_x')
        if st.get('trail'):
            # TP con trailing: vela posterior al disparo, orden adverso primero (igual que bt/osc4.py trail=1)
            if (sd == 1 and l[j] <= st['stop']) or (sd == -1 and h[j] >= st['stop']):
                sx = float(st['stop']) * (1 - sd * getattr(config, "SLIP_STOP_PCT", 0.0) / 100)   # 24/12: deslizamiento real en stops
                cyc = dict(side=sd, ini=st['t0'], fin=str(P['idx'][j]), ent=list(ent), n_ent=len(ent), salida=float(_eff_exit(st, ent, sx, sd, cfg['fee'])),
                           res='trail', mae1=st['mae1'], L=st.get('L'))
                st.update(fase='idle', side=0, ent=[], t0=None, mae1=0.0, tp=None, trail=False, peak=None, stop=None, L=None, parc=None, bej={})
                return cyc
            st['peak'] = float(max(st['peak'], h[j]) if sd == 1 else min(st['peak'], l[j]))
            st['stop'] = float(max(st['tp'], st['peak'] - tx * atr) if sd == 1 else min(st['tp'], st['peak'] + tx * atr))
            return None
        changed = False
        # Congela el DCA de LARGOS mientras BTC está en 'sin_largos' (config JD). Decisión con la vela anterior (como en la simulación).
        _frz = bool(cfg.get('dca_freeze')) and sd == 1 and j >= 1 and btc_estado(P['idx'][j - 1], cfg) in ('sin_largos', 'stop')
        while len(ent) < cfg['max_e'] and not _frz:
            lvl = ent[-1] - sd * cfg['dca'] * atr
            if (sd == 1 and l[j] <= lvl) or (sd == -1 and h[j] >= lvl): ent.append(float(lvl)); changed = True
            else: break
        if changed: st['tp'] = float(_tp_price(P, j, ent, sd, cfg))
        # Reducción inmediata (configs RD*): al llegar a la entrada nº red_from se cierra red_frac de la posición a mercado (al precio de esa entrada)
        if changed and cfg.get('red_from') and len(ent) >= cfg['red_from'] and not st.get('parc'):
            st['parc'] = (float(cfg['red_frac']), float(_h_be(ent, ent[-1], sd, cfg['fee'])))
        ap = _avgp(ent)
        worst = l[j] if sd == 1 else h[j]
        w1 = float(np.mean([(worst / p - 1) * sd for p in ent]) * 100)   # retorno SIN apalancar en el peor punto
        st['mae1'] = min(st['mae1'], w1)
        res = ex = None
        if len(ent) >= cfg['max_e'] and cfg['sl_dist'] is not None:
            slp = ap * (1 - sd * cfg['sl_dist'] / 100)
            if (sd == 1 and l[j] <= slp) or (sd == -1 and h[j] >= slp):
                ex, res = slp, 'sl'
                # Realismo (igual que el bot real, 7/11/2026): si el stop ya estaba CRUZADO al llenarse la última entrada (stop por encima del precio
                # de esa entrada en largos / por debajo en cortos), el real cierra a mercado ~en el precio de esa entrada (stop_cruzado), no en el del stop.
                if cfg.get('sl_real', True) and changed and ((sd == 1 and slp >= ent[-1]) or (sd == -1 and slp <= ent[-1])): ex = float(ent[-1])
                ex = ex * (1 - sd * getattr(config, "SLIP_STOP_PCT", 0.0) / 100)   # 24/12: deslizamiento real en el SL
        L_c = st.get('L') or L_flujo
        if res is None and L_c * w1 <= -95: res = 'liq'
        # --- Cierre a equilibrio (configs JE*/JP*): be_from = nº de entradas desde el que se activa; be_frac = fracción que se cierra
        #     (1 = total, 0,5 = mitad); be_off = % sobre el promedio (cubre comisiones); be2_from = desde ahí el resto cierra TODO a equilibrio.
        if res is None and cfg.get('be_from'):
            n = len(ent); pc = st.get('parc'); bej = st.setdefault('bej', {})
            etapa = None
            if cfg.get('be_frac', 1.0) >= 1.0:
                if n >= cfg['be_from']: etapa = 'total'
            elif not pc:
                if n >= cfg['be_from']: etapa = 'parcial'
            if pc and cfg.get('be2_from') and n >= cfg['be2_from']: etapa = 'total'
            if pc is None and cfg.get('be_frac', 1.0) < 1.0 and etapa is None: pass
            if etapa:
                bej.setdefault(etapa, j)
                bep = ap * (1 + sd * cfg.get('be_off', 0.15) / 100)
                tocado = (sd == 1 and h[j] >= bep) or (sd == -1 and l[j] <= bep)
                tp_tocado = (sd == 1 and h[j] >= st['tp']) or (sd == -1 and l[j] <= st['tp'])
                if tocado and bej[etapa] < j and not tp_tocado:
                    if etapa == 'parcial':
                        st['parc'] = (float(cfg['be_frac']), float(_h_be(ent, bep, sd, cfg['fee'])))
                        st['bej']['total'] = j   # el cierre total posterior no puede ocurrir en la misma vela
                    else:
                        ex, res = bep, 'be'
        # 24/12/2026 (medición realista en 1 h, OK de Juanjo): (1) no se toca el TP en la vela en que hubo recompra (DCA): dentro de la hora
        # no se sabe si el precio volvió al TP después de la recompra (contra órdenes reales: 2 casos reales contra 28 del motor viejo).
        # (2) el trailing arranca solo si la hora cierra TRAIL_K_ATR × ATR más allá del TP; si no, sale en el TP (modelo calibrado del 11/12).
        tp_ok = not (changed and getattr(config, "TP_NO_EN_VELA_DCA", True))
        kk = getattr(config, "TRAIL_K_ATR", 1.0) * atr if tx else 0.0
        if res is None and tp_ok and ((sd == 1 and h[j] >= st['tp']) or (sd == -1 and l[j] <= st['tp'])):
            if tx and ((sd == 1 and P['c'][j] > st['tp'] + kk) or (sd == -1 and P['c'][j] < st['tp'] - kk)):
                # cerró más allá del TP: no se cierra, se activa el trailing (stop nunca por debajo del TP)
                st.update(trail=True, peak=float(P['c'][j]))
                st['stop'] = float(max(st['tp'], st['peak'] - tx * atr) if sd == 1 else min(st['tp'], st['peak'] + tx * atr))
                return None
            ex, res = st['tp'], 'tp'
        if res is not None:
            cyc = dict(side=sd, ini=st['t0'], fin=str(P['idx'][j]), ent=list(ent), n_ent=len(ent), salida=None if ex is None else float(_eff_exit(st, ent, ex, sd, cfg['fee'])),
                       res=res, mae1=st['mae1'], L=st.get('L'))
            st.update(fase='idle', side=0, ent=[], t0=None, mae1=0.0, tp=None, trail=False, peak=None, stop=None, L=None, parc=None, bej={})
            return cyc
        return None
    # idle: evalúa señal al cierre de esta vela (la vela en que cerró un ciclo ya retornó arriba, igual que la sim)
    a = P['adx'][j]; r = P['rsi4'][j]
    if cfg.get('freno_n') and freno_activo(pd.Timestamp(P['idx'][j]) + pd.Timedelta(hours=1), cfg): return None
    adx_th, rl, rs, largos, cortos = cfg['adx_th'], cfg['rl'], cfg['rs'], True, True
    if cfg.get('por_estado'):
        # JR (22/11/2026): reglas según el estado de BTC (alcista / rango / bajista) del cierre diario anterior. Sin dato: reglas base.
        q = cfg['por_estado'].get(estado_btc_de(P['idx'][j])) or {}
        adx_th = q.get('adx_th', adx_th); rl = q.get('rl', rl); rs = q.get('rs', rs)
        largos = q.get('largos', True); cortos = q.get('cortos', True)
    if a == a and r == r and a < adx_th:
        bs = btc_estado(P['idx'][j], cfg)
        if bs == 'stop': return None
        if r <= rl:
            if bs == 'sin_largos' or not largos: return None
            st.update(fase='pending', side=1, L=_lev_senal(P, j, cfg))
        elif r >= rs:
            if not cortos: return None
            st.update(fase='pending', side=-1, L=_lev_senal(P, j, cfg))
    return None
