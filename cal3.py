import sys; import os; sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
import sim5, osc1, engine, numpy as np, pandas as pd
mon=[m for m in sim5.config.MONEDAS if m!='ETH']
Pd=sim5.cargar(mon,'2026-09-15','2026-12-24')
P=Pd['BTC']; c=pd.Series(P['c'],index=P['idx'])
dd=(c/c.rolling(168).max()-1)*100; up=(c/c.rolling(168).min()-1)*100; r24=c.pct_change(24)*100
ctx,alza=osc1.contexto_btc(P); ctx[(5.0,4.0)]=engine.btc_contexto(c.index,dd,up,r24,dict(osc1._STOP_BTC,btc_dd=5.0,btc_dd_rel=4.0))
T=lambda s:pd.Timestamp(s)
plan=[(T('2026-11-02'),dict(prot=(5.0,4.0),fac_flojo=0.0,hondos=None,sl_dist=3.0,tiempo_desde='9999',casc=False)),
      (T('2026-11-09 15:00'),dict(prot=(6.0,5.0),fac_flojo=0.5,hondos=(3,4))),
      (T('2026-11-11 16:00'),dict(sl_dist=8.0)),
      (T('2026-11-20 17:00'),dict(fac_flojo=0.0)),
      (T('2026-11-28 20:00'),dict(tiempo_desde='2026-11-28 20:00')),
      (T('2026-12-03 22:00'),dict(casc=True)),(T('2026-12-06 12:00'),dict(sl_dist=5.0))]
def run(base,seed=0):
    var=dict(base,cap0=702.0); car=sim5.C5('cal',var,np.random.default_rng(seed))
    Pv={m:p for m,p in Pd.items()}; eqs=[];hs=[]
    pi=0
    for ts in P['idx']:
        if ts<T('2026-11-02 12:00') or ts>=T('2026-12-24'): continue
        while pi<len(plan) and ts>=plan[pi][0]:
            ch=dict(plan[pi][1]); casc=ch.pop('casc',None)
            if casc is not None: osc1.CASCADA_ENT=3 if casc else 99
            car.v.update(ch); pi+=1
        eqs.append(car.paso_hora(ts,Pv,ctx,alza)); hs.append(ts)
    eq=pd.Series(eqs,index=hs); cyc=pd.DataFrame([c for _,c in car.cerrados])
    return eq,cyc,car
eq,cyc,car=run(sim5.BASE)
print('final',round(eq.iloc[-1],1),'realizado',round(car.s['cap'],1),'caida',round((eq/eq.cummax()-1).min()*100,1),'ciclos',len(cyc))
print(cyc.groupby('n_ent').usdt.agg(['count','sum']).round(1).T.to_string()); print(cyc.res.value_counts().to_dict())
osc1.CASCADA_ENT=3
cyc['ini']=pd.to_datetime(cyc.ini); x=cyc[(cyc.ini>='2026-11-15')&(cyc.ini<'2026-12-24')]
u=x.usdt/x.m
print('ciclos',len(x),'margenes de 1 entrada',round(u.sum(),1),'por ciclo',round(u.mean(),3))
for a,b in [('2026-11-15','2026-12-04'),('2026-12-04','2026-12-24')]:
    y=x[(x.ini>=a)&(x.ini<b)]; print(a,b,len(y),round((y.usdt/y.m).mean(),3))
