"""Prospective hourly scoring; abstention is not a flat-price forecast."""
from collections import Counter
from statistics import mean
import btc_cli as core
import paper_v3 as paper

HOUR=3600000

def direction(change):
    return "long" if change>.1 else "short" if change<-.1 else "neutral"

def interval(rng,end):
    if rng is None:return None
    lo,hi=rng
    return {"hit":lo<=end<=hi,"width":hi-lo,"miss_usd":max(lo-end,end-hi,0),
            "center_abs_error":abs((lo+hi)/2-end)}

def checkpoint(r,rows,asof):
    start=r["issued_at_ms"];cutoff=start+HOUR
    out={"record_id":core.digest(r),"issued_at_ms":start,"due_ms":cutoff,"asof_ms":asof}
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

def scorecard(records,rows,asof):
    docs=[checkpoint(r,rows,asof) for r in sorted(records,key=lambda x:x["issued_at_ms"])]
    if len({x["record_id"] for x in docs})!=len(docs):raise ValueError("duplicate record")
    disjoint=[];last=-1
    for x in docs:
        if x["issued_at_ms"]>=last:
            last=x["due_ms"]
            if x["status"]=="complete":disjoint.append(x)
    return {"protocol":"hourly-v3.0","asof_ms":asof,"status_counts":dict(Counter(x["status"] for x in docs)),
            "all":summarize([x for x in docs if x["status"]=="complete"]),"nonoverlap":summarize(disjoint),"checkpoints":docs,
            "note":"Unavailable abstains; neutral predicts +/-0.1% inclusive. Complete 5m candles only; overlapping samples not independent. ATR band is a heuristic, not calibrated coverage."}
