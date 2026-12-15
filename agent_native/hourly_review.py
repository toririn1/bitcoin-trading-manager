"""Point-in-time hourly review and immutable forecast lineage. No LLM calls."""
import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path
import btc_cli as core
import btc_v2 as v2

HOUR=3600000
STEP=v2.STEP
PROTOCOL="hourly-review-v1"
SIDES=("long","short","neutral","unavailable")
DISPOSITIONS=("maintain","strengthen","weaken","retire","replace","new")


def checked_rows(rows,start,end):
    first=((start+STEP-1)//STEP)*STEP
    data=[r for r in rows if first<=r[0] and r[0]+STEP<=end]
    if [r[0] for r in data]!=list(range(first,end-STEP+1,STEP)):
        raise ValueError("checkpoint candle gap")
    for r in data:
        if len(r)!=6 or not all(isinstance(x,(float,int)) and math.isfinite(x) for x in r) or not 0<r[3]<=min(r[1],r[4])<=max(r[1],r[4])<=r[2] or r[5]<0:
            raise ValueError("invalid checkpoint candle")
    return data


def trajectory(rows,issued,end):
    try:
        data=checked_rows(rows,issued,end)
    except ValueError as exc:
        return {"status":"data_gap","reason":str(exc)}
    if not data:
        return {"status":"no_full_bar"}
    start=data[0][1]
    close=data[-1][4]
    high=max(r[2] for r in data)
    low=min(r[3] for r in data)
    return {"status":"observed","first_open_ms":data[0][0],
            "last_close_ms":data[-1][0]+STEP,"full_bars":len(data),
            "open":start,"close":close,"high":high,"low":low,
            "return_pct":(close/start-1)*100,
            "up_excursion_pct":(high/start-1)*100,
            "down_excursion_pct":(low/start-1)*100,
            "excluded_initial_ms":data[0][0]-issued,
            "excluded_final_ms":end-(data[-1][0]+STEP)}


def assess(view,path,complete):
    exp=view.get("next_hour")
    out={"prior_direction":view["direction"],"prior_score":view.get("score"),
         "prior_horizon_hours":view["horizon_hours"],"prior_evidence":view.get("evidence",[]),
         "prior_invalidation":view.get("invalidation")}
    if view["direction"] in ("long","short") and path["status"]=="observed":
        sign=1 if view["direction"]=="long" else -1
        out["direction_progress_pct"]=sign*path["return_pct"]
        out["direction_progress"]="aligned" if out["direction_progress_pct"]>0 else "opposed" if out["direction_progress_pct"]<0 else "flat"
    # Never retrospectively invent a one-hour forecast.
    if exp is None:
        out["hourly_grade"]="not_forecast"
        return out
    out["next_hour"]=exp
    if not complete or path["status"]!="observed":
        out["hourly_grade"]="pending" if not complete else "unavailable"
        return out
    change=path["return_pct"]
    band=exp.get("neutral_band_pct",0.1)
    actual="long" if change>band else "short" if change<-band else "neutral"
    out["actual_hourly_direction"]=actual
    out["hourly_grade"]="correct" if exp["direction"]==actual else "incorrect" if exp["direction"]!="unavailable" else "unavailable"
    if exp.get("close_range") is not None:
        lo,hi=exp["close_range"]
        out["close_range_hit"]=lo<=path["close"]<=hi
        out["close_range_miss_usd"]=max(lo-path["close"],path["close"]-hi,0)
    return out


def persistence_baseline(rec,path,complete):
    frame=rec["snapshot"].get("frames",{}).get("1h",{})
    bars=frame.get("recent_ohlcv",[])
    if not bars or frame.get("closed_at",float("inf"))>rec["issued_at_ms"]:
        return {"status":"unavailable"}
    last=bars[-1]
    if len(last)!=6 or last[1]<=0 or last[4]<=0:
        return {"status":"unavailable"}
    change=(last[4]/last[1]-1)*100
    expected="long" if change>0.1 else "short" if change<-0.1 else "neutral"
    result={"direction":expected,"prior_1h_return_pct":change,"status":"pending"}
    if complete and path["status"]=="observed":
        actual=path["return_pct"]
        direction="long" if actual>0.1 else "short" if actual<-0.1 else "neutral"
        result["status"]="correct" if direction==expected else "incorrect"
    elif complete:
        result["status"]="unavailable"
    return result


def checkpoint(rec,asof,rows=None):
    v2.verify(rec)
    issued=rec["issued_at_ms"]
    if asof<issued:
        raise ValueError("checkpoint precedes forecast")
    r=rec["report"]
    horizon=max([r["horizon_hours"]]+[x.get("horizon_hours",r["horizon_hours"]) for x in r.get("views",{}).values()])
    if rows is None:
        proxy={"issued_at_ms":issued,"report":{"horizon_hours":max(1,horizon)}}
        rows=core.fetch_evaluation_candles(proxy,asof)
        source="OKX closed 5m"
    else:
        source="offline supplied"
    end=min(asof,issued+HOUR)
    path=trajectory(rows,issued,end)
    outcomes=v2.evaluate_record(rec,asof,rows)
    states=outcomes["outcomes"] if outcomes["schema"]==2 else {"combined":outcomes["combined"]}
    views={"combined":r}
    if rec["schema"]==2:
        views.update(r["views"])
    assessment={}
    for name,view in views.items():
        score=assess(view,path,asof>=issued+HOUR)
        score["plan_state"]=states[name]
        assessment[name]=score
    return {"protocol":PROTOCOL,"record_sha256":core.digest(rec),"issued_at_ms":issued,
            "review_asof_ms":asof,"hourly_cutoff_ms":issued+HOUR,"hourly_complete":asof>=issued+HOUR,
            "market_path":path,"assessment":assessment,"data_source":source,
            "persistence_baseline":persistence_baseline(rec,path,asof>=issued+HOUR),
            "note":"Partial progress is not final horizon accuracy or trade PnL. First/last incomplete bars excluded."}


def plan_signature(view):
    return core.digest({"direction":view["direction"],"plan":view.get("plan"),"horizon_hours":view["horizon_hours"]})


def link(previous,current,review,reflection,prior_link=None):
    v2.verify(previous)
    v2.verify(current)
    ph,ch=core.digest(previous),core.digest(current)
    if review.get("protocol")!=PROTOCOL or review.get("record_sha256")!=ph:
        raise ValueError("review belongs to another forecast")
    if not previous["issued_at_ms"]<=review["review_asof_ms"]<=current["issued_at_ms"] or current["issued_at_ms"]<=previous["issued_at_ms"]:
        raise ValueError("review and issuance order invalid")
    if current["schema"]!=2:
        raise ValueError("new forecast must be v2")
    for k in ("what_worked","what_missed","new_evidence","reason"):
        if not isinstance(reflection.get(k),str) or not reflection[k].strip():
            raise ValueError("reflection missing "+k)
    state=reflection.get("disposition")
    if state not in DISPOSITIONS:
        raise ValueError("invalid disposition")
    p,c=previous["report"],current["report"]
    if state in ("maintain","strengthen","weaken") and p["direction"]!=c["direction"]:
        raise ValueError("direction reversal requires new/replace/retire")
    if prior_link is not None and (prior_link.get("protocol")!=PROTOCOL or prior_link.get("current_sha256")!=ph):
        raise ValueError("prior lineage does not match")
    group=(prior_link["hypothesis_id"] if prior_link else ph) if state in ("maintain","strengthen","weaken","retire") else ch
    changed={}
    for name,view in {"combined":c,**c["views"]}.items():
        old=p if name=="combined" else p.get("views",{}).get(name)
        if old and "plan" in old:
            changed[name]={"direction_before":old["direction"],"direction_after":view["direction"],
                           "score_before":old.get("score"),"score_after":view["score"],
                           "plan_changed":plan_signature(old)!=plan_signature(view)}
    return {"protocol":PROTOCOL,"previous_sha256":ph,"current_sha256":ch,
            "review_sha256":core.digest(review),"review_asof_ms":review["review_asof_ms"],
            "hypothesis_id":group,"disposition":state,"reflection":reflection,"changes":changed,
            "note":"Semantic grouping is agent-proposed, not proof of independence. Original records never modified."}


def scorecard(reviews):
    # Each issued forecast counted once; ignore early pending checkpoints.
    # Choose the earliest valid completed observation, not the most favorable.
    chosen={}
    for doc in sorted(reviews,key=lambda d:d["review_asof_ms"]):
        if doc.get("protocol")!=PROTOCOL:
            raise ValueError("unknown review protocol")
        if doc["hourly_complete"] and doc["market_path"]["status"]=="observed":
            key=doc["record_sha256"]
            if key in chosen and core.digest(chosen[key]["market_path"])!=core.digest(doc["market_path"]):
                raise ValueError("conflicting completed market path for "+key)
            chosen.setdefault(key,doc)
    groups={}
    for doc in chosen.values():
        baseline=doc.get("persistence_baseline",{}).get("status")
        for name,row in doc["assessment"].items():
            g=groups.setdefault(name,{"grades":Counter(),"matched_baseline":Counter(),"range_hits":0,"range_n":0})
            grade=row["hourly_grade"]
            g["grades"][grade]+=1
            if grade in ("correct","incorrect") and baseline in ("correct","incorrect"):
                g["matched_baseline"]["n"]+=1
                g["matched_baseline"]["agent_correct"]+=int(grade=="correct")
                g["matched_baseline"]["baseline_correct"]+=int(baseline=="correct")
            if "close_range_hit" in row:
                g["range_n"]+=1
                g["range_hits"]+=int(row["close_range_hit"])
    return {"protocol":PROTOCOL,"completed_unique_forecasts":len(chosen),"by_role":groups,
            "note":"Descriptive hourly forecast metrics only; overlapping hypotheses and serial dependence remain. Baseline repeats previous closed 1h return sign with same ±0.1% band. No calibrated win probability or automatic reweighting."}


def status(out):
    if out.get("schema")==1:
        return {"combined":out.get("combined",{}).get("status","unknown")}
    if out.get("schema")==2:
        return {name:value.get("status","unknown") for name,value in out.get("outcomes",{}).items()}
    raise ValueError("unknown evaluation schema")


def self_test():
    bars=[[i*STEP,100-i,101-i,98-i,99-i,1] for i in range(12)]
    path=trajectory(bars,0,HOUR)
    assert path["full_bars"]==12 and path["close"]==88
    assert trajectory(bars[:-1],0,HOUR)["status"]=="data_gap"
    view={"direction":"short","horizon_hours":24,"next_hour":{"direction":"short","close_range":[87,89]}}
    assert assess(view,path,True)["hourly_grade"]=="correct"
    assert assess(view,path,True)["close_range_hit"]
    assert assess(view,path,False)["hourly_grade"]=="pending"
    assert assess({"direction":"short","horizon_hours":24},path,True)["hourly_grade"]=="not_forecast"
    assert status({"schema":1,"combined":{"status":"pending"}})=={"combined":"pending"}
    assert status({"schema":2,"outcomes":{"combined":{"status":"t1"}}})=={"combined":"t1"}
    assert trajectory(bars,1,HOUR)["full_bars"]==11
    sample={"protocol":PROTOCOL,"record_sha256":"fixture","review_asof_ms":HOUR,
            "hourly_complete":True,"market_path":path,"assessment":{"combined":assess(view,path,True)},
            "persistence_baseline":{"status":"incorrect"}}
    stats=scorecard([sample,sample])
    assert stats["completed_unique_forecasts"]==1
    assert stats["by_role"]["combined"]["matched_baseline"]["agent_correct"]==1
    print("hourly review self-test passed")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="cmd",required=True)
    sub.add_parser("self-test")
    a=sub.add_parser("checkpoint")
    a.add_argument("--previous",required=True);a.add_argument("--asof-ms",type=int);a.add_argument("--candles");a.add_argument("--out")
    b=sub.add_parser("link")
    for name in ("previous","current","review","reflection"):
        b.add_argument("--"+name,required=True)
    b.add_argument("--prior-link");b.add_argument("--out")
    s=sub.add_parser("status");s.add_argument("--outcome",required=True)
    g=sub.add_parser("scorecard");g.add_argument("reviews",nargs="+")
    args=p.parse_args()
    if args.cmd=="self-test":
        self_test();return
    if args.cmd=="checkpoint":
        asof=core.now_ms() if args.asof_ms is None else args.asof_ms
        if asof>core.now_ms(): raise ValueError("future review")
        result=checkpoint(core.read(args.previous),asof,core.read(args.candles) if args.candles else None)
    elif args.cmd=="link":
        result=link(core.read(args.previous),core.read(args.current),core.read(args.review),core.read(args.reflection),
                    core.read(args.prior_link) if args.prior_link else None)
    elif args.cmd=="scorecard":
        result=scorecard([core.read(x) for x in args.reviews])
    else:
        result=status(core.read(args.outcome))
    if getattr(args,"out",None):
        v2.write_new(args.out,result)
    print(json.dumps(result,ensure_ascii=False,separators=(",",":"),allow_nan=False))


if __name__=="__main__":
    try:
        main()
    except (ValueError,KeyError,OSError,TypeError) as exc:
        print(str(exc),file=sys.stderr);sys.exit(2)
