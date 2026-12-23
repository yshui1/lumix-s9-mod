import os
import sys, numpy as np
from pathlib import Path
sys.path.insert(0,'.')
from experimental_gyro_untested import ibis_calibration as ic, tick_anchor_analysis as ta, ibis_log
F=Path(os.environ.get("S9_CLIPS", "clips"))
for clip,wins in (('P1037725',((0.3,3),(3,8),(8,14),(14,20.9),(16,20.9))),('P1037727',((1,8),(8,14),(14,20),(20,27),(27,32),(32,38),(38,42),(41,46)))):
    gyro=ta.load_gcsv(F/f'{clip}.GCSV')*ic.GSCALE_DEG; _,rows=ibis_log.parse((F/f'{clip}.IBS').read_bytes())
    ib=np.array([[r.t_s-ibis_log.LEAD_S[b"S9IBIS1\0"],r.x_nm/1e3,r.y_nm/1e3,r.roll_deg] for r in rows])
    t=np.arange(len(gyro))*.002; R=np.column_stack([np.interp(t,ib[:,0],ib[:,c]) for c in (1,2,3)])
    box=lambda x: np.column_stack([np.convolve(x[:,i],np.ones(5)/5,'same') for i in range(3)])
    V=box(np.gradient(R,.002,axis=0)); G=box(gyro)
    sat=np.zeros(len(t),bool)
    for c,l in ((0,1470),(1,1590),(2,2.0)): sat|=np.abs(R[:,c])>l*.97
    for w in wins:
        o=[]
        for c in range(3):
            best=(-1,0,0)
            for d in range(0,41):      # gyro sample i matches IBIS at t-2d ms
                g=np.roll(G,-d,0); m=(t>=w[0])&(t<w[1]-.1)&~sat
                X=np.column_stack([g,R,np.ones(len(t))])[m]; y=V[m,c]; q=np.linalg.lstsq(X,y,rcond=None)[0]; r=y-X@q
                k=np.abs(r)<4*1.4826*np.median(np.abs(r)); q=np.linalg.lstsq(X[k],y[k],rcond=None)[0]; r=y[k]-X[k]@q
                r2=1-r.var()/y[k].var()
                if r2>best[0]: best=(r2,2*d,q[c])
            o.append('%s lead %d ms R2 %.2f gain %.2f'%('XYR'[c],best[1],best[0],best[2]))
        print(clip,w,' | '.join(o))
