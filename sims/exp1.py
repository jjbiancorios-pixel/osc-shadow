import sys; import os; sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
import sim5, numpy as np, pandas as pd, json
from multiprocessing import Pool
ini,fin,load0,load1=sys.argv[1:5]; tag=sys.argv[5]
OUT=os.path.join(os.path.dirname(os.path.abspath(__file__)),'out')
mon=[m for m in sim5.config.MONEDAS if m!='ETH']
Pd=sim5.cargar(mon,load0,load1)
B=sim5.BASE
V={'sin_filtro':B,'ATR175':dict(B,atr_min=1.75)}
for d in (0.5,1.0,1.25,1.5):
    V[f'D{d}']=dict(B,dist_min=d); V[f'ATR175+D{d}']=dict(B,atr_min=1.75,dist_min=d)
for p in (0.5,0.7,0.8,0.9,0.95):
    for s in range(6): V[f'plac{p}_s{s}']=dict(B,p_rej=p,_seed=s)
def go(k):
    v=dict(V[k]); seed=v.pop('_seed',0)
    eq,cyc,car=sim5.correr(Pd,v,1000.0,ini,fin,seed=seed)
    r=sim5.resumen(eq,cyc,1000.0); r={a:float(b) for a,b in r.items()}
    if len(cyc):
        r['por_ent']={int(a):round(float(b),1) for a,b in cyc.groupby('n_ent').usdt.sum().items()}
        r['salidas']={a:int(b) for a,b in cyc.res.value_counts().items()}
    eq.resample('D').last().to_csv(f'{OUT}/{tag}_{k}.csv')
    cyc.to_csv(f'{OUT}/{tag}_{k}_cyc.csv',index=False)
    return k,r
os.makedirs(OUT,exist_ok=True)
with Pool(8) as pl: R=dict(pl.map(go,list(V)))
json.dump(R,open(f'{OUT}/{tag}.json','w'),indent=1)
for k,r in R.items():
    if not k.startswith('plac'): print(k,{a:r[a] for a in ('final','caida','ciclos','peor_mes','meses_pos','meses')},r.get('por_ent'))
for p in (0.5,0.7,0.8,0.9,0.95):
    xs=[R[f'plac{p}_s{s}'] for s in range(6)]
    print('placebo',p,'ciclos',int(np.mean([x['ciclos'] for x in xs])),'final',sorted(round(x['final']) for x in xs),'caida',sorted(round(x['caida']) for x in xs))
