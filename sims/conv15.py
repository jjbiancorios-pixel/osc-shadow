"""conv15.py — convierte los zips de 15 m (datos/raw) a datos/d15/MONEDA.pkl. Lo llama bajar15.py."""
import zipfile, glob, io, sys, os, numpy as np, pandas as pd
src, dst = sys.argv[1], sys.argv[2]
os.makedirs(dst, exist_ok=True)
coins = sorted({os.path.basename(f).split('-')[0] for f in glob.glob(src+'/*.zip')})
for s in coins:
    parts=[]
    for f in sorted(glob.glob(f'{src}/{s}-15m-*.zip')):
        with zipfile.ZipFile(f) as z:
            raw = z.read(z.namelist()[0]).decode()
        lines=[l for l in raw.splitlines() if l and l[0].isdigit()]
        a=np.array([l.split(',')[:6] for l in lines],dtype=float)
        parts.append(a)
    a=np.concatenate(parts); t=a[:,0].astype(np.int64)
    t=np.where(t>1e14,t//1000,t)
    d=pd.DataFrame(a[:,1:6],columns=['o','h','l','c','v'],index=pd.to_datetime(t,unit='ms'))
    d=d[~d.index.duplicated()].sort_index()
    d.to_pickle(f'{dst}/{s[:-4]}.pkl')
    print(s,len(d),d.index[0],d.index[-1])
