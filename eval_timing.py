"""Break-timing evaluation on a verified real broadcast (broadcasts/tv_2008.json + tv_2008.npz from breaks.py score).
None = plain AdGate, {} = TimedGate defaults; "your case" = a live log where a clear break should black out at once."""
import json, sys, numpy as np
sys.path.insert(0, ".")
from common import AdGate, TimedGate
L = json.load(open("broadcasts/tv_2008.json")); d = np.load("broadcasts/tv_2008.npz")
pv = np.nan_to_num(d["pv"]); S, E = L["start"], L["end"]
truth = np.zeros(len(pv), bool)
for a, b in L["breaks"]: truth[a:b] = True
valid = np.zeros(len(pv), bool); valid[S:E] = True
for a, b in L.get("exclude", []): valid[a:b] = False
rows=[(0,.78,.8)]*240+[(.99,.81,.7),(.99,.87,.6),(.89,.97,.9),(1,1,1),(1,1,1),(1,1,1),(.99,1,1),(1,1,1),(1,1,1)]
def mk(kw): 
    g = AdGate(on=0.85, off=0.35, window_s=2.0, min_ad_s=10, min_game_s=6)
    return TimedGate(g, **kw) if kw is not None else g
def pasted(kw):
    g = mk(kw); g.force(False, 0)
    for k,(v,a,i) in enumerate(rows):
        for s in range(8):
            t=k+s/8; w=0.3*(0.25+0.75*i); pf=(1-w)*v+w*a
            if g.update(pf,t,fast_p=v): return t-240
def run(kw):
    g = mk(kw); out = np.zeros(len(pv), bool)
    for t in range(S, E):
        for k in range(8): g.update(float(pv[t]), t + k / 8, fast_p=float(pv[t]))
        out[t] = g.ad
    v = valid
    cov = (out & truth & v).sum() / (truth & v).sum(); bl = (out & ~truth & v).sum() / (~truth & v).sum()
    on = np.flatnonzero(np.diff(out.astype(int)) == 1) + 1
    fb = sum(1 for o in on if v[o] and not truth[o:o+10].any())
    print(f"{kw}: ads covered {cov:.1%}  game blacked {bl:.2%}  false blackouts {fb}  | your case: blacks out {pasted(kw):.1f}s after video jumps", flush=True)
for kw in [None, {}, dict(down=4.5)]:
    run(kw)
