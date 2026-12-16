"""V3 immutable forecast workflow. No model API, accounts or orders."""
import argparse
import json
import os
import sys
from pathlib import Path
import btc_cli as core
import btc_v2 as v2
import paper_v3 as paper
import score_v3 as scoring
import render_v3 as renderer
import market_v3 as market
import cross_venue as cross

VERSION="3.0"
ROLES=tuple(core.ROLES)
STEP=paper.STEP

def need(x,name):
    if not isinstance(x,str) or not x.strip():raise ValueError("missing "+name)

def validate_view(v,c=paper.CONFIG):
    v2.check_next_hour(v["next_hour"])
    if v["direction"] not in v2.DIRECTIONS:raise ValueError("direction")
    if not 0<=v2.number(v["score"])<=100:raise ValueError("score")
    if type(v["horizon_hours"]) is not int or not 1<=v["horizon_hours"]<=72:raise ValueError("horizon")
    if not isinstance(v["evidence"],list) or not v["evidence"]:raise ValueError("evidence")
    for x in v["evidence"]:need(x,"evidence")
    need(v["invalidation"],"invalidation")
    if v.get("plan") is None:need(v["no_plan_reason"],"no_plan_reason")
    else:
        if v["direction"] not in ("long","short"):raise ValueError("directional plan required")
        paper.validate_plan(v["plan"],v["direction"],v["horizon_hours"],c)

def snapshot_check(snap,now):
    if snap.get("instrument")!=core.INST or not snap.get("ready") or snap.get("mode")!="live":raise ValueError("live ready snapshot required")
    if not 0<=now-snap.get("local_asof_ms",snap["asof_ms"])<=900000:raise ValueError("stale snapshot")
    ticker=snap.get("derivatives",{}).get("ticker")
    if not ticker:raise ValueError("ticker required")
    v2.price(float(ticker["last"]))
    offset=snap.get("clock",{}).get("offset_ms",0)
    source=ticker["source_ts"]
    if not -max(2000,(snap.get("clock",{}).get("round_trip_ms") or 0)//2+1000)<=now+offset-source<=900000:
        raise ValueError("stale or future ticker at issuance")
    if snap.get("market_profile")==market.PROFILE and not all(tf in snap["history"] and tf in snap["frames"] for tf in core.BARS):
        raise ValueError("V3 snapshot missing required closed history")

def freeze(snap,role,view,now,config=paper.CONFIG):
    snapshot_check(snap,now)
    if role not in ROLES:raise ValueError("role")
    validate_view(view,paper.config_checked(config))
    return {"schema":"v3-role","version":VERSION,"snapshot_sha256":core.digest(snap),"role":role,
            "frozen_at_ms":now,"view":view}

def assemble(snap,roles,combined,now,config=paper.CONFIG):
    snapshot_check(snap,now)
    config=paper.config_checked(config)
    if len(roles)!=len(ROLES) or {r["role"] for r in roles}!=set(ROLES):raise ValueError("six distinct roles required")
    digest=core.digest(snap)
    for r in roles:
        if r["schema"]!="v3-role" or r["version"]!=VERSION or r["snapshot_sha256"]!=digest or not snap.get("local_asof_ms",snap["asof_ms"])<=r["frozen_at_ms"]<=now:raise ValueError("role snapshot/time mismatch")
        validate_view(r["view"],config)
    if "views" in combined:raise ValueError("combined must not rewrite frozen views")
    validate_view(combined,config)
    outlook=combined["timeframe_outlook"]
    if set(outlook)!=set(("1h","4h","24h")):raise ValueError("three outlooks required")
    for x in outlook.values():
        if x["direction"] not in v2.DIRECTIONS:raise ValueError("outlook direction")
        need(x["reason"],"outlook reason")
    if outlook["1h"]["direction"]!=combined["next_hour"]["direction"]:raise ValueError("hourly outlook mismatch")
    need(combined["counter_scenario"],"counter_scenario")
    if not isinstance(combined["risks"],list):raise ValueError("risks list")
    for x in combined["risks"]:need(x,"risk")
    reflection=combined.get("reflection")
    if reflection is not None:
        if reflection["disposition"] not in ("new","maintain","strengthen","weaken","retire","replace"):
            raise ValueError("reflection disposition")
        for k in ("what_worked","what_missed","new_evidence"):need(reflection[k],k)
        ref=reflection.get("previous_record_id")
        if ref is not None and (not isinstance(ref,str) or len(ref)!=64 or any(x not in "0123456789abcdef" for x in ref)):
            raise ValueError("previous record reference")
    action=combined["paper_action"]
    if action not in paper.ACTIONS:raise ValueError("paper action")
    need(combined["paper_action_reason"],"paper action reason")
    # A research plan and account execution permission are independent.
    if action in ("new_plan","replace_pending") and combined.get("plan") is None:raise ValueError("paper action requires a plan")
    if action in ("replace_pending","cancel_pending","exit_open"):
        ref=combined.get("paper_reference")
        if not isinstance(ref,str) or len(ref)!=64 or any(ch not in "0123456789abcdef" for ch in ref):raise ValueError("explicit paper reference required")
    return {"schema":3,"analysis_version":VERSION,"instrument":core.INST,"issued_at_ms":now,
            "snapshot":snap,"snapshot_sha256":digest,"role_artifacts":roles,
            "role_sha256":{r["role"]:core.digest(r) for r in roles},
            "report":{**combined,"views":{r["role"]:r["view"] for r in roles}},"account_config":config,
            "note":"Frozen roles preserve content and sequence; not proof of isolated model contexts."}

def verify(r):
    if r.get("schema")!=3 or r.get("analysis_version")!=VERSION:raise ValueError("version")
    combined={k:v for k,v in r["report"].items() if k!="views"}
    rebuilt=assemble(r["snapshot"],r["role_artifacts"],combined,r["issued_at_ms"],r["account_config"])
    if core.digest(rebuilt)!=core.digest(r):raise ValueError("record integrity mismatch")

def save(r,root):
    root=Path(root);root.mkdir(parents=True,exist_ok=True)
    if any(root.glob("*.json")):
        previous=load_records(root)
        if r["issued_at_ms"]<=previous[-1]["issued_at_ms"]:raise ValueError("new issuance must follow previous record")
        if core.digest(r["account_config"])!=core.digest(previous[0]["account_config"]):raise ValueError("account config changed")
        if r["report"].get("reflection",{}).get("previous_record_id")!=core.digest(previous[-1]):
            raise ValueError("reflection must identify previous immutable record")
    elif r["report"].get("reflection",{}).get("previous_record_id") is not None:
        raise ValueError("first V3 record cannot refer to a prior V3 record")
    path=root/(core.digest(r)+".json")
    # An interrupted write must not leave a half-written immutable JSON.
    import tempfile
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=root,suffix=".tmp",delete=False) as tmp:
        temp=Path(tmp.name)
        json.dump(r,tmp,ensure_ascii=False,indent=2,allow_nan=False)
        tmp.flush();os.fsync(tmp.fileno())
    try:os.link(temp,path)
    finally:temp.unlink()
    return path

def load_records(root):
    records=[]
    for path in sorted(Path(root).glob("*.json")):
        r=core.read(path);verify(r)
        if path.stem!=core.digest(r):raise ValueError("filename digest mismatch")
        records.append(r)
    records.sort(key=lambda r:r["issued_at_ms"])
    if not records:raise ValueError("no V3 records")
    if any(core.digest(r["account_config"])!=core.digest(records[0]["account_config"]) for r in records):raise ValueError("account config changed")
    for i,r in enumerate(records):
        review=r["report"].get("reflection")
        if i and review is None:raise ValueError("missing reflection for continued run")
        if review is not None:
            expected=core.digest(records[i-1]) if i else None
            if review.get("previous_record_id")!=expected:raise ValueError("reflection references wrong preceding record")
    return records

def cache_bars(path,start,asof):
    path=Path(path);first=((start+STEP-1)//STEP)*STEP;end=(asof//STEP)*STEP
    old=core.read(path) if path.exists() else []
    if old:
        if old[0][0]!=first or old[-1][0]+STEP>end:raise ValueError("cache origin/cutoff mismatch")
        paper.checked_bars(old,start,old[-1][0]+STEP)
        rows=old+paper.fetch_bars(old[-1][0]+STEP,asof)
    else:rows=paper.fetch_bars(start,asof)
    paper.checked_bars(rows,start,asof)
    path.parent.mkdir(parents=True,exist_ok=True);tmp=path.with_suffix(path.suffix+".tmp")
    with tmp.open("w",encoding="utf-8") as f:
        json.dump(rows,f,allow_nan=False,separators=(",",":"));f.flush();os.fsync(f.fileno())
    os.replace(tmp,path);return rows

def role_accounts(records,bars,asof,config,funding,record_ids):
    """Separate capital per role; candidate rules identical, no six-way pooled exposure."""
    result={}
    # Preserve historical funding observations while deriving shadow-only role actions.
    for k in ROLES:
        derived=[]
        for r in records:
            view=r["report"]["views"][k]
            rr={**r,"report":{**view,"paper_action":"new_plan" if view.get("plan") else "wait"}}
            derived.append(rr)
        ids={ts:core.digest({"source_record_id":ident,"role":k}) for ts,ident in record_ids.items()}
        x=paper.replay(derived,bars,asof,config,funding,record_ids=ids)
        result[k]={"equity_usdt":x["equity_usdt"],"closed_count":len(x["closed_trades"]),
                   "wins":x["wins"],"realized_change_usdt":x["realized_change_usdt"],
                   "unrealized_usdt":x["unrealized_usdt"],"max_drawdown_pct":x["max_close_equity_drawdown_pct"],
                   "closed_trades":x["closed_trades"],"active":x["active"],"pending":x["pending"],
                   "event_counts":x["event_counts"]}
    return result

def evaluate(records,bars,asof,funding=()):
    rs=[r for r in records if r["issued_at_ms"]<=asof]
    if not rs:raise ValueError("no issued records")
    config=rs[0]["account_config"]
    ids={r["issued_at_ms"]:core.digest(r) for r in rs}
    if len(ids)!=len(rs):raise ValueError("duplicate issuance timestamp")
    return {"schema":"v3-evaluation","asof_ms":asof,"record_ids":list(ids.values()),
            "account":paper.replay(rs,bars,asof,config,funding,record_ids=ids),
            "scorecard":scoring.scorecard(rs,bars,asof,record_ids=ids),
            "role_accounts":role_accounts(rs,bars,asof,config,funding,ids)}

def self_test():
    paper.self_test()
    market.self_test()
    ts=300*STEP
    snap={"instrument":core.INST,"ready":True,"mode":"live","asof_ms":ts,"local_asof_ms":ts,
          "derivatives":{"ticker":{"last":"100","source_ts":ts}},"frames":{"1h":{"closed_at":ts,"recent_ohlcv":[[0,100,102,98,100,1]],"atr14":3}}}
    view={"direction":"long","score":55,"horizon_hours":1,"evidence":["fixture"],"invalidation":"fixture","next_hour":{"direction":"long","close_range":[100,105],"reason":"fixture"},"plan":None,"no_plan_reason":"fixture"}
    roles=[freeze(snap,k,view,ts) for k in ROLES]
    c={**view,"paper_action":"wait","paper_action_reason":"fixture","timeframe_outlook":{k:{"direction":"long","reason":"fixture"} for k in ("1h","4h","24h")},"counter_scenario":"fixture","risks":[]}
    r=assemble(snap,roles,c,ts);verify(r)
    assert len(r["report"]["views"])==6 and "| 기법 |" in renderer.render(r)
    bars=[[ts+i*STEP,100,103,99,102,1] for i in range(12)]
    x=evaluate([r],bars,ts+scoring.HOUR)["scorecard"]
    assert x["all"]["combined"]["correct"]==1 and x["all"]["combined"]["range"]["hits"]==1
    assert scoring.checkpoint(r,bars,ts+STEP)["status"]=="pending"
    assert scoring.checkpoint(r,bars[1:],ts+scoring.HOUR)["status"]=="data_gap"
    import copy
    bad=copy.deepcopy(r);bad["report"]["views"]["trend"]["score"]=1
    try:verify(bad)
    except ValueError:pass
    else:raise AssertionError("tampered role accepted")
    print("agent v3 self-test passed")

def main():
    ap=argparse.ArgumentParser(description=__doc__);sub=ap.add_subparsers(dest="cmd",required=True)
    sub.add_parser("self-test")
    s=sub.add_parser("snapshot");s.add_argument("--out",required=True);s.add_argument("--venues",nargs="*",choices=cross.VENUES,default=[]);s.add_argument("--live-flow",action="store_true")
    k=sub.add_parser("packet");k.add_argument("--snapshot",required=True);k.add_argument("--role",choices=ROLES);k.add_argument("--full",action="store_true")
    f=sub.add_parser("freeze");f.add_argument("--snapshot",required=True);f.add_argument("--role",required=True,choices=ROLES);f.add_argument("--view",required=True);f.add_argument("--out",required=True);f.add_argument("--config")
    a=sub.add_parser("assemble");a.add_argument("--snapshot",required=True);a.add_argument("--roles",nargs="+",required=True);a.add_argument("--combined",required=True);a.add_argument("--dir",required=True);a.add_argument("--config")
    e=sub.add_parser("evaluate");e.add_argument("--dir",required=True);e.add_argument("--candles");e.add_argument("--cache");e.add_argument("--funding");e.add_argument("--asof-ms",type=int);e.add_argument("--out",required=True)
    g=sub.add_parser("render");g.add_argument("--record",required=True);g.add_argument("--evaluation")
    args=ap.parse_args()
    if args.cmd=="self-test":self_test()
    elif args.cmd=="snapshot":
        snap=market.collect(args.venues,args.live_flow);v2.write_new(args.out,snap)
        print(json.dumps({"ready":snap["ready"],"errors":snap["errors"],"path":args.out,"research_errors":snap.get("research_features",{}).get("errors",{}),"cross_errors":snap.get("cross_venue",{}).get("errors",{})},ensure_ascii=False))
        if not snap["ready"]:sys.exit(2)
    elif args.cmd=="packet":
        print(json.dumps(market.packet(core.read(args.snapshot),args.role,args.full),ensure_ascii=False,allow_nan=False,separators=(",",":")))
    elif args.cmd=="freeze":v2.write_new(args.out,freeze(core.read(args.snapshot),args.role,core.read(args.view),core.now_ms(),core.read(args.config) if args.config else paper.CONFIG))
    elif args.cmd=="assemble":
        rec=assemble(core.read(args.snapshot),[core.read(x) for x in args.roles],core.read(args.combined),core.now_ms(),core.read(args.config) if args.config else paper.CONFIG)
        print(save(rec,args.dir))
    elif args.cmd=="evaluate":
        rs=load_records(args.dir);asof=args.asof_ms if args.asof_ms is not None else core.now_ms()
        if asof>core.now_ms():raise ValueError("future evaluation")
        if args.candles and args.cache:raise ValueError("choose offline candles or live cache")
        rs=[r for r in rs if r["issued_at_ms"]<=asof]
        if not rs:raise ValueError("no issued records")
        bars=core.read(args.candles) if args.candles else cache_bars(args.cache,rs[0]["issued_at_ms"],asof) if args.cache else paper.fetch_bars(rs[0]["issued_at_ms"],asof)
        out=evaluate(rs,bars,asof,core.read(args.funding) if args.funding else [])
        out["data_source"]="offline supplied" if args.candles else "OKX public 5m"
        v2.write_new(args.out,out)
        print(json.dumps({"equity":out["account"]["equity_usdt"],"status_counts":out["scorecard"]["status_counts"]},ensure_ascii=False))
    elif args.cmd=="render":
        rec=core.read(args.record);verify(rec);e=core.read(args.evaluation) if args.evaluation else {}
        if e and core.digest(rec) not in e["record_ids"]:raise ValueError("evaluation does not include record")
        print(renderer.render(rec,e.get("account"),e.get("scorecard"),e.get("role_accounts")))
if __name__=="__main__":
    try:main()
    except (ValueError,KeyError,OSError,TypeError) as exc:
        print(str(exc),file=sys.stderr);sys.exit(2)
