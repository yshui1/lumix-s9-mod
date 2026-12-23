import os
import sys, numpy as np
from pathlib import Path
sys.path.insert(0,'.')
from experimental_gyro_untested import ibis_calibration as ic, tick_anchor_analysis as ta, calibration_fit as cf, ibis_log
clip,a,b,lim=sys.argv[1],float(sys.argv[2]),float(sys.argv[3]),float(sys.argv[4])
F=Path(os.environ.get("S9_CLIPS", "clips")); An=Path('experimental_gyro_untested/analysis')
gyro=ta.load_gcsv(F/f'{clip}.GCSV')*ic.GSCALE_DEG
_,rows=ibis_log.parse((F/f'{clip}.IBS').read_bytes())
ib=np.array([[r.t_s-ibis_log.LEAD_S[b"S9IBIS1\0"],r.x_nm/1e3,r.y_nm/1e3,r.roll_deg] for r in rows])   # undo the applied lead
fl=np.load(An/f'{clip}_affine1200.npy')[:,:3]; n=len(fl); tt=np.arange(n)/ta.FPS
T=np.arange(-.048,.0481,.004); S=np.arange(-.072,.0481,.004)
G={t:cf.integrate_per_frame(gyro,t,ta.FPS,n)/ta.FPS for t in T}; I={s:ic.ibis_delta(ib,n,s) for s in S}
mag=np.max([np.abs(g).max(1) for g in (G[T[0]],G[T[12]],G[T[-1]])],0)
B=np.isfinite(fl).all(1)&(mag<lim)&(tt>=a)&(tt<b)&np.all([np.isfinite(g).all(1) for g in G.values()],0)&np.all([np.isfinite(i).all(1) for i in I.values()],0)
print(clip,(a,b),'frames',B.sum())
for j,l in enumerate(('rot','dx','dy')):
    Y=fl[B,j]; best=[]
    for t in T:
        for s in S:
            X=np.column_stack([G[t][B],I[s][B],np.ones(B.sum())]); k=np.ones(len(Y),bool)
            for _ in range(3):
                c=np.linalg.lstsq(X[k],Y[k],rcond=None)[0]; r=Y-X@c; k=np.abs(r)<5*1.4826*np.median(np.abs(r))+1e-9
            best.append((np.median(np.abs(r)),t*1e3,s*1e3,c,k.mean()))
    best.sort(key=lambda v:v[0]); m=best[0]
    near=[v for v in best if v[0]<m[0]*1.05]
    print(' ',l,'median|res| %.4f (0/0: %.4f) gyro_t0 %+.0f log shift %+.0f; within 5%%: t0 %+.0f..%+.0f shift %+.0f..%+.0f'%(m[0],[v for v in best if abs(v[1])<1 and abs(v[2])<1][0][0],m[1],m[2],min(v[1] for v in near),max(v[1] for v in near),min(v[2] for v in near),max(v[2] for v in near)),np.round(m[3],4),'used %.2f'%m[4])
