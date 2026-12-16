"""V3 data collection and role inputs. Public reads only, no model calls."""
import math
from statistics import mean
import btc_cli as core
import btc_v2 as v2
import cross_venue as cross
import shadow_features as sf

PROFILE="v3-full-history"
STEP=300000

def enriched(rows):
    if len(rows)<50:raise ValueError("need 50 bars")
    tr=[];plus=[];minus=[]
    for a,b in zip(rows,rows[1:]):
        tr.append(max(b[2]-b[3],abs(b[2]-a[4]),abs(b[3]-a[4])))
        u=b[2]-a[2];d=a[3]-b[3]
        plus.append(u if u>max(d,0) else 0)
        minus.append(d if d>max(u,0) else 0)
    at=core.wilder(tr,14);ps=core.wilder(plus,14);ms=core.wilder(minus,14)
    dx=[100*abs(p-m)/(p+m) if p+m else 0 for p,m in zip(ps,ms)]
    closes=[r[4] for r in rows]
    f,s=core.ema(closes,12),core.ema(closes,26)
    macd=[a-b for a,b in zip(f[14:],s)]
    sig=core.ema(macd,9);hist=[a-b for a,b in zip(macd[8:],sig)]
    atrp=[100*a/closes[i+14] for i,a in enumerate(at)]
    ref=atrp[-101:-1]
    rv=[math.log(b/a) for a,b in zip(closes[-21:-1],closes[-20:])]
    rmean=mean(rv)
    out={"adx14":core.wilder(dx,14)[-1],"di_plus":100*ps[-1]/at[-1] if at[-1] else 0,
         "di_minus":100*ms[-1]/at[-1] if at[-1] else 0,
         "atr_pct":atrp[-1],"atr_percentile_prior100":100*sum(x<=atrp[-1] for x in ref)/len(ref),
         "atr_percentile_sample":len(ref),"realized_volatility20_pct":100*math.sqrt(sum(x*x for x in rv)),
         "return_std20_pct":100*math.sqrt(mean((x-rmean)**2 for x in rv)),
         "macd_hist_by_pivot_time":{str(rows[i][0]):hist[i-33] for i in range(max(33,len(rows)-120),len(rows))},
         "note":"ADX/ATR from closed bars; percentile vs preceding up to 100 bars; volatility is unannualized."}
    return out

def collect(venues=(),live_flow=False):
    snap=core.snapshot(include_history=True)
    snap["market_profile"]=PROFILE
    if not snap.get("ready") or not all(tf in snap["frames"] and tf in snap["history"] for tf in core.BARS):
        snap["ready"]=False
        return snap
    if venues:snap["cross_venue"]=cross.collect(snap,tuple(dict.fromkeys(venues)))
    extra=sf.analyze(snap,False)
    for tf,rows in snap["history"].items():
        info=enriched(rows)
        pivots=snap["frames"][tf]["confirmed_pivots"]
        hist=info.pop("macd_hist_by_pivot_time")
        info["macd_pivots"]=[{**p,"macd_hist":hist[str(p["ts"])]} for p in pivots if str(p["ts"]) in hist]
        extra["frames"][tf]["indicators"]=info
    rows=snap["history"]["5m"][-288:]
    if len(rows)==288:
        extra["profile_24h"]=sf.volume_profile(rows)
    else:extra["errors"]["profile_24h"]="not enough complete 5m bars"
    if live_flow:
        for name,path,params,unit in [
            ("spot_btc_aggregate","/api/v5/rubik/stat/taker-volume",{"ccy":"BTC","instType":"SPOT","period":"5m"},"native unit not yet verified"),
            ("perp_btc_usdt","/api/v5/rubik/stat/taker-volume-contract",{"instId":core.INST,"period":"5m","unit":"0","limit":100},"BTC (requested crypto unit)")]:
            try:extra[name]=sf.flow(core.get(path,**params),snap["asof_ms"],name,unit)
            except Exception as e:extra["errors"][name]=str(e)
    extra["collection_completed_ms"]=core.now_ms()
    extra["note"]="Derived indicators and approximate profile. Flow opt-in; timestamp convention and live units require validation. Never equate trade flow with position opening or sum spot and perpetual."
    snap["research_features"]=extra
    snap["completed_at_ms"]=core.now_ms()
    return snap

def packet(snap,role=None,full=False):
    """No prior role opinions. Raw history is selectable, not discarded."""
    if role is not None and role not in core.ROLES:raise ValueError("invalid role")
    out=v2.packet(snap,role) if role else v2.brief(snap)
    out["snapshot_sha256"]=core.digest(snap)
    out["market_profile"]=snap.get("market_profile","legacy")
    out["research_features"]=snap.get("research_features",{})
    if "history" in snap:
        n=120 if role in ("ict_smc","wyckoff","elliott") else 60
        out["history"]={k:v if full else v[-n:] for k,v in snap["history"].items()}
        out["history_limit"]="all collected" if full else n
    out["note"]="Analyze only this role before synthesis; request full raw history when needed. Research features are not extra votes. Missing data stays unavailable."
    return out

def self_test():
    rows=[[i*STEP,100+i,101+i,99+i,100.5+i,1] for i in range(300)]
    r=enriched(rows)
    assert 99<r["adx14"]<=100 and r["di_plus"]>r["di_minus"]
    assert len(r["macd_hist_by_pivot_time"])==120
    assert 0<=r["atr_percentile_prior100"]<=100
    print("market v3 self-test passed")
