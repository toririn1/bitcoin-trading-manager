"""Prospective hourly scoring; abstention is not a flat-price forecast."""
from collections import Counter
from bisect import bisect_left
from statistics import mean
import btc_cli as core
import paper_v3 as paper

HOUR=3600000
BANDS={1:.1,4:.2,24:.5}

def bounds(start,hours=1):
    first=((start+paper.STEP-1)//paper.STEP)*paper.STEP
    return first,first+hours*HOUR

def direction(change,band=.1):
    return "long" if change>band else "short" if change<-band else "neutral"

def interval(rng,end):
    if rng is None:return None
    lo,hi=rng
    return {"hit":lo<=end<=hi,"width":hi-lo,"miss_usd":max(lo-end,end-hi,0),
            "center_abs_error":abs((lo+hi)/2-end)}

def checkpoint(r,rows,asof,times=None,record_id=None):
    start=r["issued_at_ms"];first,cutoff=bounds(start)
    out={"record_id":record_id or core.digest(r),"issued_at_ms":start,"first_bar_ms":first,"due_ms":cutoff,"asof_ms":asof}
    if times is not None:rows=rows[bisect_left(times,first):bisect_left(times,cutoff)]
    if asof<cutoff:return {**out,"status":"pending"}
    try:data=paper.checked_bars(rows,start,cutoff)
    except ValueError as e:return {**out,"status":"data_gap","reason":str(e)}
    if not data:return {**out,"status":"data_gap"}
    begin,end=data[0][1],data[-1][4];change=100*(end/begin-1);actual=direction(change)
    snap=r["snapshot"];prior=snap.get("frames",{}).get("1h",{})
    bars=prior.get("recent_ohlcv",[]);last=bars[-1] if bars else None
    valid=prior.get("closed_at",float("inf"))<=start
    prev=direction(100*(last[4]/last[1]-1)) if last and valid else None
    center=float(snap["derivatives"]["ticker"]["last"]);atr=prior.get("atr14")
    atr_range=[max(0,center-atr),center+atr] if isinstance(atr,(int,float)) and atr>0 and valid else None
    graded={}
    for k,v in {"combined":r["report"],**r["report"]["views"]}.items():
        exp=v["next_hour"];d=exp["direction"];rng=exp.get("close_range")
        same=[center-(rng[1]-rng[0])/2,center+(rng[1]-rng[0])/2] if rng else None
        graded[k]={"forecast":d,"grade":"abstain" if d=="unavailable" else "correct" if d==actual else "incorrect",
                   "range":interval(rng,end),"same_width_price_baseline":interval(same,end)}
    return {**out,"status":"complete","actual":actual,"change_pct":change,"reference_open":begin,"reference_close":end,
            "first_bar_ms":data[0][0],"last_bar_close_ms":data[-1][0]+paper.STEP,
            "persistence_baseline":prev,"persistence_correct":None if prev is None else prev==actual,
            "flat_baseline_correct":actual=="neutral","atr_price_baseline":interval(atr_range,end),"views":graded}

def stats(z):
    return {"n":len(z),"hits":sum(a["hit"] for a in z),"mean_width":mean(a["width"] for a in z) if z else None,
            "mean_miss":mean(a["miss_usd"] for a in z) if z else None,"center_mae":mean(a["center_abs_error"] for a in z) if z else None}

def summarize(items):
    result={}
    for k in ("combined",*core.ROLES):
        g=[x["views"][k] for x in items]
        active=[(x,x["views"][k]) for x in items if x["views"][k]["grade"]!="abstain"]
        matched=[(x,y) for x,y in active if x["persistence_correct"] is not None]
        rg=[y["range"] for y in g if y["range"] is not None];same=[y["same_width_price_baseline"] for y in g if y["range"] is not None]
        pairs=[(x["views"][k]["range"],x["atr_price_baseline"]) for x in items if x["views"][k]["range"] is not None and x["atr_price_baseline"] is not None]
        result[k]={"completed":len(g),"abstentions":sum(y["grade"]=="abstain" for y in g),"correct":sum(y["grade"]=="correct" for y in g),
                   "scored":len(active),"coverage":len(active)/len(g) if g else None,
                   "matched_persistence":{"n":len(matched),"agent":sum(y["grade"]=="correct" for x,y in matched),"baseline":sum(x["persistence_correct"] for x,y in matched)},
                   "flat_baseline_hits":sum(x["flat_baseline_correct"] for x,y in active),
                   "range":stats(rg),"same_width_price_baseline":stats(same),
                   "matched_atr":{"agent":stats([a for a,b in pairs]),"baseline":stats([b for a,b in pairs])}}
    return result

def long_checkpoint(r,rows,times,asof,hours,record_id=None):
    start=r["issued_at_ms"];first,due=bounds(start,hours)
    result={"record_id":record_id or core.digest(r),"issued_at_ms":start,"first_bar_ms":first,"due_ms":due,"horizon_hours":hours}
    if asof<due:return {**result,"status":"pending"}
    try:data=paper.checked_bars(rows[bisect_left(times,first):bisect_left(times,due)],first,due)
    except ValueError as e:return {**result,"status":"data_gap","reason":str(e)}
    if not data:return {**result,"status":"data_gap"}
    change=100*(data[-1][4]/data[0][1]-1)
    actual=direction(change,BANDS[hours]);pred=r["report"]["timeframe_outlook"][str(hours)+"h"]["direction"]
    return {**result,"status":"complete","actual":actual,"forecast":pred,"change_pct":change,
            "grade":"abstain" if pred=="unavailable" else "correct" if pred==actual else "incorrect"}

def long_summary(docs):
    counts=Counter(x["status"] for x in docs)
    grades=Counter(x["grade"] for x in docs if x["status"]=="complete")
    return {"status_counts":dict(counts),"correct":grades["correct"],"scored":grades["correct"]+grades["incorrect"],"abstentions":grades["abstain"],"checkpoints":docs}

def scorecard(records,rows,asof,*,record_ids=None):
    records=sorted(records,key=lambda x:x["issued_at_ms"])
    times=[r[0] for r in rows]
    if any(a>=b for a,b in zip(times,times[1:])):raise ValueError("unordered/duplicate evaluation bars")
    ids={r["issued_at_ms"]:core.digest(r) for r in records} if record_ids is None else record_ids
    if len(ids)!=len(records) or set(ids)!={r["issued_at_ms"] for r in records}:raise ValueError("invalid score identities")
    docs=[checkpoint(r,rows,asof,times,ids[r["issued_at_ms"]]) for r in records]
    if len({x["record_id"] for x in docs})!=len(docs):raise ValueError("duplicate record")
    disjoint=[];last=-1
    for x in docs:
        if x["first_bar_ms"]>=last:
            last=x["due_ms"]
            if x["status"]=="complete":disjoint.append(x)
    return {"protocol":"hourly-v3.0","asof_ms":asof,"status_counts":dict(Counter(x["status"] for x in docs)),
            "all":summarize([x for x in docs if x["status"]=="complete"]),"nonoverlap":summarize(disjoint),"checkpoints":docs,
            "long_horizons":{str(h)+"h":long_summary([long_checkpoint(r,rows,times,asof,h,ids[r["issued_at_ms"]]) for r in records]) for h in (4,24)},
            "note":"Unavailable abstains; neutral predicts +/-0.1% inclusive. First full 5m bar after issue + exact 60m; overlapping samples not independent. 4h/24h neutral bands +/-0.2%/0.5% are fixed heuristic definitions. ATR band is not calibrated coverage."}
