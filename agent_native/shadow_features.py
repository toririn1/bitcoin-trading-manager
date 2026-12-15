"""Optional research sidecar: no changes to the live engine, reports or schedules.
Run: python agent_native/shadow_features.py --snapshot SNAPSHOT.json [--live] [--out NEW.json]
Run: python agent_native/shadow_features.py --self-test
Live mode uses three public OKX GET calls. No credentials, orders or paid APIs.
"""
import argparse
import math
import sys
import json
from statistics import mean
from pathlib import Path
import btc_cli as core

STEP=300000
VERSION="shadow-features-v1"

def divergence(frame,step):
    end=frame["closed_at"]
    result=[]
    for kind in ("low","high"):
        pivots=sorted((p for p in frame.get("confirmed_pivots",[]) if p["type"]==kind and p["confirmed_at"]<=end),key=lambda p:p["ts"])
        if len(pivots)<2:
            continue
        a,b=pivots[-2:]
        if end-b["confirmed_at"]>12*step or b["ts"]-a["ts"]>60*step:
            continue
        dp=b["price"]/a["price"]-1
        dr=b["rsi"]-a["rsi"]
        # Fixed research thresholds, not empirically optimized.
        if abs(dp)<.001 or abs(dr)<2 or dp*dr>=0:
            continue
        signal=("regular_bullish" if dp<0 else "hidden_bullish") if kind=="low" else ("regular_bearish" if dp>0 else "hidden_bearish")
        result.append({"signal":signal,"pivots":[a,b],"price_change_pct":dp*100,"rsi_change":dr,"confirmation_age_bars":(end-b["confirmed_at"])//step})
    return result

def regime(frame):
    bars=frame.get("recent_ohlcv",[])
    if len(bars)<21:
        return {"status":"insufficient_data"}
    closes=[r[4] for r in bars[-21:]]
    travel=sum(abs(b-a) for a,b in zip(closes,closes[1:]))
    er=abs(closes[-1]-closes[0])/travel if travel else 0
    atr=frame["atr14"]
    ranges=[max(b[2]-b[3],abs(b[2]-a[4]),abs(b[3]-a[4])) for a,b in zip(bars,bars[1:])]
    e=frame.get("ema",{})
    alignment="mixed"
    if all(k in e for k in ("20","50","200")):
        alignment="bullish" if e["20"]>e["50"]>e["200"] else "bearish" if e["20"]<e["50"]<e["200"] else "mixed"
    return {"efficiency_ratio20":er,"directional_efficiency_label":"directional" if er>=.5 else "choppy" if er<=.25 else "mixed",
            "net_return_pct":(closes[-1]/closes[0]-1)*100,"ema_alignment":alignment,
            "atr14_pct":100*atr/closes[-1],"last_true_range_over_atr":ranges[-1]/atr if atr>0 else None,
            "note":"Heuristic regime, not a calibrated forecast. ATR percentile unavailable from this snapshot."}

def volume_profile(rows,width=50):
    if not rows or width<=0: raise ValueError("profile requires bars and positive bin width")
    bins={}
    total=sum(r[5] for r in rows)
    if total<=0: raise ValueError("zero profile volume")
    for _,o,h,l,c,v in rows:
        if h==l:
            k=math.floor(l/width);bins[k]=bins.get(k,0)+v
            continue
        lo=math.floor(l/width);hi=math.ceil(h/width)-1
        if hi-lo>2000: raise ValueError("profile range too large")
        for k in range(lo,hi+1):
            portion=max(0,min(h,(k+1)*width)-max(l,k*width))/(h-l)
            bins[k]=bins.get(k,0)+v*portion
    poc=max(sorted(bins),key=bins.get)
    lo=hi=poc; covered=bins[poc]
    while covered<.7*total and (lo>min(bins) or hi<max(bins)):
        left=bins.get(lo-1,0) if lo>min(bins) else -1
        right=bins.get(hi+1,0) if hi<max(bins) else -1
        if left>=right:
            lo-=1;covered+=max(left,0)
        else:
            hi+=1;covered+=max(right,0)
    return {"poc_zone":[poc*width,(poc+1)*width],"val":lo*width,"vah":(hi+1)*width,"value_area_fraction":covered/total,
            "bin_width_usdt":width,"volume_btc":total,"bars":len(rows),"from_ms":rows[0][0],"to_ms":rows[-1][0]+STEP,
            "typical_price_vwap_approx":sum((r[2]+r[3]+r[4])/3*r[5] for r in rows)/total,
            "method":"Uniform base-volume allocation across each 5m high-low; approximate, not trade-level volume profile."}

def flow(raw,cutoff,source,unit):
    by={}
    for r in raw:
        if len(r)!=3: raise ValueError("unexpected taker schema")
        ts=int(r[0]);s,b=map(core.finite,r[1:])
        if s<0 or b<0 or ts%STEP: raise ValueError("invalid taker row")
        # Conservatively drop latest interval plus one additional interval
        # until source timestamp convention is validated on the agent host.
        if ts+2*STEP>cutoff: continue
        if ts in by and by[ts]!=(s,b): raise ValueError("conflicting taker rows")
        by[ts]=(s,b)
    if not by: raise ValueError("no complete taker observations")
    end=max(by)
    if cutoff-end>4*STEP: raise ValueError("stale taker data")
    out={"source":source,"unit":unit,"last_source_ts":end,"timestamp_convention":"unverified; extra interval excluded","windows":{}}
    for n in (12,48):
        keys=list(range(end-(n-1)*STEP,end+STEP,STEP))
        if not all(k in by for k in keys):
            out["windows"][str(n*5)+"m"]={"status":"data_gap"};continue
        s=sum(by[k][0] for k in keys);b=sum(by[k][1] for k in keys)
        out["windows"][str(n*5)+"m"]={"status":"observed","buy":b,"sell":s,"delta":b-s,"imbalance_pct":100*(b-s)/(b+s) if b+s else None,"first_source_ts":keys[0]}
    return out

def analyze(snap,live=False):
    if snap.get("instrument")!=core.INST or not snap.get("ready"):
        raise ValueError("ready BTC snapshot required")
    out={"version":VERSION,"shadow_only":True,"snapshot_sha256":core.digest(snap),"asof_ms":snap["asof_ms"],"frames":{},"errors":{}}
    for tf,frame in snap["frames"].items():
        if tf in core.BARS:
            out["frames"][tf]={"divergence":divergence(frame,core.BARS[tf][1]),"regime":regime(frame)}
    if not live:return out
    cutoff=snap["asof_ms"]
    age=core.now_ms()-snap.get("local_asof_ms",cutoff)
    if not 0<=age<=900000: raise ValueError("live sidecar requires fresh snapshot")
    for name,path,params,unit in [
        ("spot_btc_aggregate","/api/v5/rubik/stat/taker-volume",{"ccy":"BTC","instType":"SPOT","period":"5m"},"native unit not yet verified"),
        ("perp_btc_usdt","/api/v5/rubik/stat/taker-volume-contract",{"instId":core.INST,"period":"5m","unit":"0","limit":100},"BTC (requested crypto unit)")]:
        try:out[name]=flow(core.get(path,**params),cutoff,name,unit)
        except Exception as exc:out["errors"][name]=str(exc)
    try:
        rows=core.parse_candles(core.get("/api/v5/market/candles",instId=core.INST,bar="5m",limit=300),STEP,cutoff)[-288:]
        expected=(cutoff//STEP)*STEP
        if len(rows)!=288 or rows[-1][0]+STEP!=expected or any(b[0]-a[0]!=STEP for a,b in zip(rows,rows[1:])):
            raise ValueError("incomplete 24h profile")
        out["profile_24h"]=volume_profile(rows)
    except Exception as exc:out["errors"]["profile_24h"]=str(exc)
    out["note"]="Separate spot aggregate and single perpetual; do not sum or treat imbalance as opening-position flow. No live strategy or votes changed."
    return out

def self_test():
    rows=[[i*STEP,100,110,90,100,10] for i in range(24)]
    p=volume_profile(rows,10)
    assert p["poc_zone"]==[90,100] and abs(p["volume_btc"]-240)<1e-9
    assert .7<=p["value_area_fraction"]<=1.000001
    f=flow([[str(i*STEP),"1","3"] for i in range(50)],51*STEP,"test","test")
    assert f["windows"]["240m"]["delta"]==96
    assert f["windows"]["60m"]["imbalance_pct"]==50
    d=divergence({"closed_at":10*STEP,"confirmed_pivots":[{"type":"low","ts":0,"confirmed_at":4*STEP,"price":100,"rsi":20},{"type":"low","ts":5*STEP,"confirmed_at":9*STEP,"price":99,"rsi":24}]},STEP)
    assert d[0]["signal"]=="regular_bullish"
    assert regime({"recent_ohlcv":rows,"atr14":20})["efficiency_ratio20"]==0
    print("shadow-features self-test passed")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--snapshot");p.add_argument("--live",action="store_true");p.add_argument("--out");p.add_argument("--self-test",action="store_true")
    a=p.parse_args()
    if a.self_test:self_test();return
    if not a.snapshot:p.error("--snapshot required")
    doc=analyze(core.read(a.snapshot),a.live)
    if a.out:
        with Path(a.out).open("x",encoding="utf-8") as f:json.dump(doc,f,ensure_ascii=False,allow_nan=False)
    print(json.dumps(doc,ensure_ascii=False,separators=(",",":"),allow_nan=False))

if __name__=="__main__":
    main()
