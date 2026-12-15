"""Agent-facing BTC research workflow v2. Stdlib only. No order endpoints."""
import argparse
import json
import math
import sys
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path
from statistics import mean
import btc_cli as core
import cross_venue as cross

VERSION="2.0"
STEP=300000
KST=timezone(timedelta(hours=9))
LABELS=dict(zip(core.ROLES,("ICT / SMC","와이코프","엘리어트","모멘텀","추세","파생상품")))
DIRECTIONS={"long":"▲ 롱","short":"▼ 숏","neutral":"— 중립","unavailable":"— 자료 부족"}
COMMON=("closed_at","count","close","atr14")
INPUTS={
    "ict_smc":("confirmed_pivots","three_candle_gaps","recent_ohlcv","range20"),
    "wyckoff":("recent_ohlcv","range20","volume_base","volume_ratio_20","confirmed_pivots"),
    "elliott":("confirmed_pivots","range20","recent_ohlcv"),
    "momentum":("rsi14","rsi_recent","macd_hist_recent","confirmed_pivots"),
    "trend":("ema","ema200_warmup_bars","warmup_warning","confirmed_pivots","range20"),
    "derivatives":(),
}


def packet(snap,role):
    if role not in core.ROLES:
        raise ValueError("unknown role")
    out={k:snap.get(k) for k in ("instrument","asof_ms","ready","errors","clock")}
    out.update(role=role,version=VERSION)
    out["ticker"]=snap.get("derivatives",{}).get("ticker")
    if role=="derivatives":
        out["derivatives"]=snap.get("derivatives",{})
        if "cross_venue" in snap:
            out["cross_venue"]=snap["cross_venue"]
        out["frames"]={tf:{k:v[k] for k in ("closed_at","close","recent_ohlcv") if k in v}
                       for tf,v in snap["frames"].items() if tf in ("1h","4h","1d")}
    else:
        out["frames"]={tf:{k:v[k] for k in COMMON+INPUTS[role] if k in v}
                       for tf,v in snap["frames"].items()}
        if role!="momentum":
            for frame in out["frames"].values():
                if "confirmed_pivots" in frame:
                    frame["confirmed_pivots"]=[{k:v for k,v in p.items() if k!="rsi"} for p in frame["confirmed_pivots"]]
    return out


def brief(snap):
    """Shared compact factual input; full role packets remain available."""
    out={k:snap.get(k) for k in ("instrument","asof_ms","ready","errors","clock")}
    out.update(version=VERSION,input_profile="brief-v1",
               note="Selected facts; request full role packet when evidence is insufficient. Not six independent model calls.")
    out["ticker"]=snap.get("derivatives",{}).get("ticker")
    out["frames"]={}
    for tf,v in snap["frames"].items():
        frame={k:v[k] for k in ("closed_at","count","close","range20","ema200_warmup_bars","warmup_warning") if k in v}
        for k in ("rsi14","atr14","volume_ratio_20"):
            if k in v:
                frame[k]=round(v[k],4) if v[k] is not None else None
        if "ema" in v:
            frame["ema"]={k:round(x,4) for k,x in v["ema"].items()}
        for k in ("rsi_recent","macd_hist_recent"):
            if k in v:
                frame[k]=[round(x,4) for x in v[k][-8:]]
        # Keep the original confirmed pivot price and confirmation time.
        frame["pivots"]=[[p["ts"],p["confirmed_at"],p["type"],p["price"],round(p["rsi"],3)] for p in v.get("confirmed_pivots",[])]
        frame["gaps"]=[[g["ts"],g["side"],*g["zone"],g["touched"],g["fully_filled"]] for g in v.get("three_candle_gaps",[]) if not g["fully_filled"]]
        frame["ohlcv"]=v.get("recent_ohlcv",[])[-10:]
        out["frames"][tf]=frame
    out["columns"]={"pivots":["open_ms","confirmed_ms","type","price","rsi"],
                    "gaps":["open_ms","side","low","high","touched","fully_filled"],
                    "ohlcv":["open_ms","open","high","low","close","volume_base"]}
    ds=snap.get("derivatives",{})
    out["derivatives"]={k:ds[k] for k in ("open_interest","funding") if k in ds}
    for key in ("oi_history","funding_history","long_short_history"):
        if key not in ds:
            continue
        src=ds[key]
        rows=src["rows"]
        fields=src["fields"]
        result={k:src[k] for k in ("instrument","period_ms","fields","oi_btc_change_pct","note") if k in src}
        result["count"]=len(rows)
        if rows:
            result["latest"]=rows[-1]
            result["oldest_ts"]=rows[0]["ts"]
            result["recent"]=[[r["ts"],*[r[k] for k in fields]] for r in rows[-8:]]
            if src["period_ms"]:
                by={r["ts"]:r for r in rows}
                result["exact_hour_offsets"]={str(h):by[rows[-1]["ts"]-h*3600000]
                    for h in (1,4,24,72) if rows[-1]["ts"]-h*3600000 in by}
            result["sample_range"]={k:[min(r[k] for r in rows),max(r[k] for r in rows)] for k in fields}
        out["derivatives"][key]=result
    if "cross_venue" in snap:
        out["cross_venue"]=snap["cross_venue"]
    return out


def nonempty(value):
    return isinstance(value,str) and bool(value.strip())


def number(value):
    if isinstance(value,bool) or not isinstance(value,(int,float)):
        raise ValueError("JSON numeric value required")
    return core.finite(value)


def price(value):
    v=number(value)
    if v<=0:
        raise ValueError("price must be positive")
    return v


def costs_valid(costs):
    if costs is None:
        return
    if not isinstance(costs,dict) or not nonempty(costs.get("basis")):
        raise ValueError("cost assumptions need basis")
    for k in ("entry_bps","exit_bps"):
        if not 0<=number(costs[k])<=1000:
            raise ValueError("cost bps out of range")


def check_plan(plan,side,horizon):
    if not isinstance(plan,dict):
        raise ValueError("plan object required")
    if not isinstance(horizon,int) or isinstance(horizon,bool) or not 1<=horizon<=72:
        raise ValueError("horizon_hours must be integer 1..72")
    lo,hi=map(price,plan["entry"])
    stop,target=map(price,(plan["stop"],plan["t1"]))
    sign=1 if side=="long" else -1
    if lo>hi or any(sign*(e-stop)<=0 or sign*(target-e)<=0 for e in (lo,hi)):
        raise ValueError("invalid entry/stop/T1 geometry")
    trigger=plan["trigger"]
    mode=trigger["type"]
    if mode not in ("midpoint_touch","close_confirm","confirm_retest"):
        raise ValueError("unsupported trigger")
    if mode in ("close_confirm","confirm_retest"):
        zl,zh=map(price,trigger["zone"])
        if zl>zh:
            raise ValueError("invalid confirmation zone")
        level=price(trigger["close_level"])
        if not min(stop,target)<level<max(stop,target):
            raise ValueError("confirmation level outside plan boundaries")
        if mode=="confirm_retest":
            wait=trigger.get("max_wait_bars")
            if isinstance(wait,bool) or not isinstance(wait,int) or not 1<=wait<=12:
                raise ValueError("max_wait_bars must be integer 1..12")
    inv=plan.get("pre_entry_invalidation")
    if inv is not None:
        if inv["op"] not in ("above","below"):
            raise ValueError("invalidation op")
        price(inv["level"])
    costs_valid(plan.get("costs"))
    return {"gross_rr_mid":(sign*(target-mean((lo,hi))))/(sign*(mean((lo,hi))-stop)),
            "gross_rr_range":sorted(sign*(target-e)/(sign*(e-stop)) for e in (lo,hi))}


def check_next_hour(exp):
    if not isinstance(exp,dict) or exp.get("direction") not in DIRECTIONS:
        raise ValueError("invalid next_hour direction")
    if "neutral_band_pct" in exp and number(exp["neutral_band_pct"])!=0.1:
        raise ValueError("fixed hourly neutral band is 0.1 percent")
    if exp.get("close_range") is not None:
        lo,hi=map(price,exp["close_range"])
        if lo>hi:
            raise ValueError("invalid next_hour close_range")
    if not nonempty(exp.get("reason")):
        raise ValueError("next_hour reason required")


def validate(report,snap,check_age=True):
    if snap.get("instrument")!=core.INST or snap.get("mode")!="live" or not snap.get("ready"):
        raise ValueError("ready live BTC snapshot required")
    if check_age:
        age=core.now_ms()-snap.get("local_asof_ms",snap["asof_ms"])
        if not 0<=age<=900000:
            raise ValueError("snapshot older than 15m; refresh rather than relabel old forecast")
    if report.get("input_profile","full") not in ("full","brief-v1","brief-v1+full"):
        raise ValueError("unknown input profile")
    if report.get("cross_venue_profile","not_recorded") not in ("not_recorded","none","available","partial"):
        raise ValueError("unknown cross-venue profile")
    if report.get("analysis_version")!=VERSION:
        raise ValueError("analysis_version must be "+VERSION)
    if set(report["views"])!=set(core.ROLES):
        raise ValueError("six named views required")
    if not nonempty(report.get("counter_scenario")):
        raise ValueError("counter_scenario required")
    if not isinstance(report.get("risks"),list) or not all(nonempty(x) for x in report["risks"]):
        raise ValueError("risks list required")
    metrics={}
    for name,view in [("combined",report)]+list(report["views"].items()):
        side=view["direction"]
        if side not in DIRECTIONS or (name=="combined" and side=="unavailable"):
            raise ValueError("invalid direction: "+name)
        if not 0<=number(view["score"])<=100:
            raise ValueError("invalid research score")
        evidence=view["evidence"]
        if not isinstance(evidence,list) or not evidence or not all(nonempty(x) for x in evidence):
            raise ValueError("evidence required: "+name)
        if not nonempty(view.get("invalidation")):
            raise ValueError("invalidation explanation required")
        h=view["horizon_hours"]
        if not isinstance(h,int) or isinstance(h,bool) or not 1<=h<=72:
            raise ValueError("invalid horizon")
        if view.get("next_hour") is not None:
            check_next_hour(view["next_hour"])
        plan=view.get("plan")
        if plan is None:
            if side in ("long","short") and not nonempty(view.get("no_plan_reason")):
                raise ValueError("direction without plan requires reason")
            metrics[name]=None
        elif side in ("long","short"):
            metrics[name]=check_plan(plan,side,h)
        else:
            raise ValueError("neutral/unavailable cannot have a plan")
    outlook=report.get("timeframe_outlook")
    if outlook is not None:
        if set(outlook)!=set(("1h","4h","24h")):
            raise ValueError("timeframe outlook must have 1h, 4h, 24h")
        for horizon,view in outlook.items():
            if view.get("direction") not in DIRECTIONS or not nonempty(view.get("reason")):
                raise ValueError("invalid timeframe outlook")
        if report.get("next_hour") and outlook["1h"]["direction"]!=report["next_hour"]["direction"]:
            raise ValueError("1h outlook must match next_hour")
    return metrics


def evaluate_plan(view,issued,rows,asof):
    side=view["direction"]
    plan=view.get("plan")
    if side not in ("long","short"):
        return {"status":side}
    if plan is None:
        return {"status":"direction_only"}
    check_plan(plan,side,view["horizon_hours"])
    if asof<issued:
        raise ValueError("evaluation before issue")
    expiry=issued+view["horizon_hours"]*3600000
    first=((issued+STEP-1)//STEP)*STEP
    end=min(asof,expiry)
    data=[r for r in rows if first<=r[0] and r[0]+STEP<=end]
    if [r[0] for r in data]!=list(range(first,end-STEP+1,STEP)):
        return {"status":"data_gap"}
    for r in data:
        if len(r)!=6 or not 0<r[3]<=min(r[1],r[4])<=max(r[1],r[4])<=r[2] or r[5]<0 or not all(math.isfinite(x) for x in r):
            raise ValueError("invalid evaluation candle")
    sign=1 if side=="long" else -1
    lo,hi=plan["entry"]
    stop,target=plan["stop"],plan["t1"]
    mode=plan["trigger"]["type"]
    confirmed=False
    retest_waited=0
    touched=False
    entry=None
    fill_ts=None

    def settled(status,ts,exit_price):
        gross=sign*(exit_price-entry)/abs(entry-stop)
        out={"status":status,"fill_ts":fill_ts,"entry":entry,"exit":exit_price,"exit_ts":ts,"gross_r":gross}
        costs=plan.get("costs")
        if costs is not None:
            out["fee_slippage_adjusted_r"]=(sign*(exit_price-entry)-(entry*costs["entry_bps"]+exit_price*costs["exit_bps"])/10000)/abs(entry-stop)
            out["cost_basis"]=costs["basis"]
            out["funding_included"]=False
        return out

    for ts,o,h,l,c,v in data:
        hs=l<=stop if sign==1 else h>=stop
        ht=h>=target if sign==1 else l<=target
        if entry is None and confirmed and mode=="close_confirm":
            confirmed=False
            if lo<=o<=hi:
                entry,fill_ts=o,ts
            else:
                return {"status":"confirmation_entry_missed","ts":ts,"next_open":o}
        if entry is None:
            midpoint=mean((lo,hi))
            retest_active=mode=="confirm_retest" and confirmed
            if retest_active:
                retest_waited+=1
            if (mode=="midpoint_touch" or retest_active) and l<=midpoint<=h:
                if hs or ht:
                    return {"status":"ambiguous_fill_bar","ts":ts}
                # A pre-entry close rule cannot invalidate a previously filled touch
                # on the same bar; ordering is uncertain if the rule also fires.
                inv=plan.get("pre_entry_invalidation")
                if inv and ((c>inv["level"]) if inv["op"]=="above" else (c<inv["level"])):
                    return {"status":"ambiguous_invalidation_fill","ts":ts}
                entry,fill_ts=midpoint,ts
                continue
            if hs and ht:
                return {"status":"ambiguous_pre_entry_bar","ts":ts}
            if hs or ht:
                return {"status":"stop_before_fill" if hs else "target_before_fill","ts":ts}
            inv=plan.get("pre_entry_invalidation")
            if inv and ((c>inv["level"]) if inv["op"]=="above" else (c<inv["level"])):
                return {"status":"invalidated_before_fill","ts":ts}
            if retest_active:
                if retest_waited>=plan["trigger"]["max_wait_bars"]:
                    return {"status":"confirmation_retest_expired","ts":ts}
                continue
            if mode in ("close_confirm","confirm_retest"):
                zl,zh=plan["trigger"]["zone"]
                touched=touched or (l<=zh and h>=zl)
                level=plan["trigger"]["close_level"]
                if touched and sign*(c-level)>0:
                    confirmed=True
            continue
        if sign*(o-stop)<=0:
            return settled("stop",ts,o)
        if sign*(o-target)>=0:
            return settled("t1",ts,target)
        if hs and ht:
            return {"status":"ambiguous_exit_bar","ts":ts,"entry":entry,"fill_ts":fill_ts}
        if hs or ht:
            return settled("stop" if hs else "t1",ts,stop if hs else target)
    status=("expired_open" if entry is not None else "expired_unfilled") if asof>=expiry else ("open" if entry is not None else "pending")
    return {"status":status,"entry":entry,"fill_ts":fill_ts,"confirmation_pending":confirmed,
            "excluded_partial_start_ms":first-issued,"excluded_partial_end_ms":max(0,end-first)%STEP}


def save(report,snap,root):
    report=dict(report)
    cv=snap.get("cross_venue")
    report["cross_venue_profile"]=("partial" if cv["errors"] or any(x.get("field_errors") for x in cv["rows"]) else "available") if cv and cv["requested"] else "none"
    metrics=validate(report,snap)
    issued=core.now_ms()
    rec={"schema":2,"analysis_version":VERSION,"instrument":core.INST,"issued_at_ms":issued,
         "snapshot":snap,"snapshot_sha256":core.digest(snap),"report":report,"metrics":metrics}
    root=Path(root)
    root.mkdir(parents=True,exist_ok=True)
    path=root/(core.digest(rec)+".json")
    with path.open("x",encoding="utf-8") as f:
        json.dump(rec,f,ensure_ascii=False,indent=2,allow_nan=False)
    return path,rec


def verify(rec):
    if rec.get("instrument")!=core.INST or core.digest(rec["snapshot"])!=rec.get("snapshot_sha256"):
        raise ValueError("record snapshot integrity mismatch")


def directional_outcome(view,issued,rows,asof):
    if view["direction"] not in ("long","short"):
        return {"status":view["direction"]}
    expiry=issued+view["horizon_hours"]*3600000
    if asof<expiry:
        return {"status":"pending"}
    first=((issued+STEP-1)//STEP)*STEP
    data=[r for r in rows if first<=r[0] and r[0]+STEP<=expiry]
    if not data or [r[0] for r in data]!=list(range(first,expiry-STEP+1,STEP)):
        return {"status":"data_gap"}
    change=(data[-1][4]/data[0][1]-1)*100
    signed=change if view["direction"]=="long" else -change
    return {"status":"correct" if signed>0 else "incorrect" if signed<0 else "flat",
            "market_return_pct":change,"reference_start":data[0][1],"reference_end":data[-1][4],
            "note":"Full 5m bars, first open to final close; not execution PnL."}


def evaluate_record(rec,asof,rows=None):
    verify(rec)
    if rec.get("schema")==1:
        data=rows if rows is not None else ([] if rec["report"]["direction"]=="neutral" else core.fetch_evaluation_candles(rec,asof))
        return {"schema":1,"combined":core.evaluate(rec,data,STEP,asof),"note":"legacy midpoint-only model; do not mix with v2"}
    if rec.get("schema")!=2:
        raise ValueError("unknown schema")
    report=rec["report"]
    validate(report,rec["snapshot"],False)
    views={"combined":report,**report["views"]}
    if rows is None:
        maxh=max(v["horizon_hours"] for v in views.values())
        proxy={"issued_at_ms":rec["issued_at_ms"],"report":{"horizon_hours":maxh}}
        rows=core.fetch_evaluation_candles(proxy,asof) if any(v["direction"] in ("long","short") for v in views.values()) else []
    return {"schema":2,"analysis_version":rec["analysis_version"],"record_sha256":core.digest(rec),
            "input_profile":report.get("input_profile","full"),
            "cross_venue_profile":report.get("cross_venue_profile","not_recorded"),
            "evaluated_at_ms":asof,"data_source":"offline supplied or OKX closed 5m (see CLI metadata)",
            "outcomes":{k:{**evaluate_plan(v,rec["issued_at_ms"],rows,asof),
                          "direction_outcome":directional_outcome(v,rec["issued_at_ms"],rows,asof)} for k,v in views.items()}}


def fmt(x):
    return f"{x:,.2f}".rstrip("0").rstrip(".") if x is not None else "—"


def cell(s):
    return str(s).replace("|"," / ").replace("\n"," ").replace("\r"," ")


def stamp(ms):
    return datetime.fromtimestamp(ms/1000,KST).strftime("%m/%d %H:%M KST")


def plan_cells(v,metric):
    p=v.get("plan")
    if not p:
        return ["—"]*4
    return [f"{fmt(p['entry'][0])}–{fmt(p['entry'][1])}",fmt(p["stop"]),fmt(p["t1"]),f"{metric['gross_rr_mid']:.2f}"]


def trigger_text(p):
    if not p:
        return "진입 계획 없음"
    t=p["trigger"]
    if t["type"]=="midpoint_touch":
        out="진입존 중간값 접촉"
    else:
        lo,hi=t["zone"]
        out=f"{fmt(lo)}–{fmt(hi)} 접촉 후 5m 종가 {fmt(t['close_level'])} 방향 확인"
        if t["type"]=="confirm_retest":
            out+=f", 이후 {t['max_wait_bars']}개 5m봉 이내 진입존 중간값 재접촉 시"
        else:
            out+=", 다음 5m 시가가 진입존 내부일 때만"
    inv=p.get("pre_entry_invalidation")
    if inv:
        out+=f"; 진입 전 5m 종가 {fmt(inv['level'])} {'상회' if inv['op']=='above' else '하회'} 시 폐기"
    return out


def render(rec,detail=False):
    r=rec["report"]
    m=rec["metrics"]
    snap=rec["snapshot"]
    ticker=snap["derivatives"]["ticker"]
    e,s,t,rr=plan_cells(r,m["combined"])
    count=Counter(v["direction"] for v in r["views"].values())
    lines=[f"## BTC / USDT · {stamp(ticker['source_ts'])}",
           f"**{DIRECTIONS[r['direction']]} 우위** · 현재가 ${fmt(float(ticker['last']))} · 점수 {r['score']}/100 (미보정)",
           f"**진입 {e} | SL {s} | TP1 {t} | R:R {rr}**",
           f"유효 {r['horizon_hours']}h · 발행 {stamp(rec['issued_at_ms'])} · {trigger_text(r.get('plan'))}",
           f"무효화: {r['invalidation']}",
           "",
           f"**기법별: 롱 {count['long']} / 숏 {count['short']} / 중립 {count['neutral']} / 자료 부족 {count['unavailable']}**",
           "",
           "| 기법 | 방향 | 진입 | SL | TP1 | R:R |",
           "|---|---|---:|---:|---:|---:|"]
    for k in core.ROLES:
        v=r["views"][k]
        lines.append("| "+" | ".join([LABELS[k],DIRECTIONS[v["direction"]],*plan_cells(v,m[k])])+" |")
    if r.get("timeframe_outlook"):
        lines+=["","**시간축:** "+" / ".join(h+" "+DIRECTIONS[r["timeframe_outlook"][h]["direction"]] for h in ("1h","4h","24h"))]
    if r.get("next_hour"):
        exp=r["next_hour"]
        span=exp.get("close_range")
        lines.append("**다음 1시간 전망:** "+DIRECTIONS[exp["direction"]]+(" · 예상 종가 "+fmt(span[0])+"–"+fmt(span[1]) if span else "")+" · "+cell(exp["reason"]))
    lines+=["","**기법별 진입 조건 (계획 있는 경우)**"]
    for k in core.ROLES:
        v=r["views"][k]
        if v.get("plan"):
            lines.append(f"- {LABELS[k]}: {trigger_text(v['plan'])}")
    lines+=["","**핵심 위험**: "+(" / ".join(r["risks"]) if r["risks"] else "보고된 항목 없음"),
            "**반대 시나리오**: "+r["counter_scenario"],
            "", "R:R은 중간값 기준 비용 전 수치. 점수는 승률이 아님. 각 기법은 동일 가격 데이터에 의존할 수 있음."]
    cv=snap.get("cross_venue")
    if cv and cv["requested"]:
        ok=[r["venue"] for r in cv["rows"] if r["venue"]!="okx"]
        missing=[f"{k}({v['status']})" for k,v in cv["errors"].items()]
        partial=[r["venue"] for r in cv["rows"] if r.get("field_errors")]
        lines+=["",f"**거래소 교차검증:** OKX 기준 · 외부 응답 {len(ok)}/{len(cv['requested'])}곳"
                +(" · 누락 "+", ".join(missing) if missing else "")
                +(" · 일부 필드 누락 "+", ".join(partial) if partial else "")]
        groups=cv["summary"]["price_groups"]
        if groups["perp_USDT_last"].get("range_bps") is not None:
            lines.append(f"USDT 선물 최근 체결가 괴리 {groups['perp_USDT_last']['range_bps']:.1f}bp (출처 시각 확인된 표본만)")
    if detail:
        lines+=["","## 상세 근거"]
        for k,v in [("combined",r)]+list(r["views"].items()):
            lines += ["",f"### {LABELS.get(k,'종합')} · {DIRECTIONS[v['direction']]} · {v['score']}/100",
                      *["- "+cell(x) for x in v["evidence"]],"- "+trigger_text(v.get("plan")),
                      "- 무효화: "+v["invalidation"]]
            if v.get("no_plan_reason"):
                lines.append("- 계획 없음: "+v["no_plan_reason"])
        lines+=["","## 데이터 품질",json.dumps(snap.get("errors",{}),ensure_ascii=False)]
    return "\n".join(lines)


def summary(documents):
    groups={}
    seen=set()
    for doc in documents:
        if doc.get("schema")!=2:
            continue
        # Deduplicate identical forecasts; use latest evaluation in caller.
        key=doc["record_sha256"]
        if key in seen:
            raise ValueError("duplicate record outcome: "+key)
        seen.add(key)
        for name,out in doc["outcomes"].items():
            group=groups.setdefault((doc["analysis_version"],doc.get("input_profile","full"),doc.get("cross_venue_profile","not_recorded"),name),{"status":Counter(),"direction":Counter(),"gross":[],"adjusted":[]})
            group["status"][out["status"]]+=1
            group["direction"][out.get("direction_outcome",{}).get("status","unavailable")]+=1
            if "gross_r" in out:
                group["gross"].append(out["gross_r"])
            if "fee_slippage_adjusted_r" in out:
                group["adjusted"].append(out["fee_slippage_adjusted_r"])
    result={}
    for (ver,profile,venue_profile,name),g in groups.items():
        n=len(g["gross"])
        result[f"{ver}/{profile}/{venue_profile}/{name}"]={"counts":dict(g["status"]),"direction_counts":dict(g["direction"]),"resolved_r_count":n,
            "mean_gross_r":mean(g["gross"]) if n else None,
            "mean_fee_slippage_adjusted_r":mean(g["adjusted"]) if g["adjusted"] else None,
            "cost_assumption_count":len(g["adjusted"]),"calibration":"insufficient_sample" if n<100 else "descriptive_only"}
    return result


def self_test():
    core.self_test()
    cross.self_test()
    check_next_hour({"direction":"short","close_range":[90,100],"reason":"fixture"})
    try:
        check_next_hour({"direction":"short","neutral_band_pct":10,"reason":"fixture"})
    except ValueError:
        pass
    else:
        raise AssertionError("variable hourly neutral band accepted")
    base={"direction":"short","horizon_hours":1,"plan":{"entry":[100,110],"stop":120,"t1":75,
          "trigger":{"type":"close_confirm","zone":[100,112],"close_level":108},
          "pre_entry_invalidation":{"op":"above","level":115},"costs":{"entry_bps":5,"exit_bps":5,"basis":"synthetic"}}}
    bars=[[0,95,110,94,106,1],[STEP,105,106,90,95,1],[2*STEP,95,98,74,80,1]]
    out=evaluate_plan(base,0,bars,3*STEP)
    assert out["status"]=="t1" and out["entry"]==105 and out["gross_r"]==2
    assert out["fee_slippage_adjusted_r"]<2
    assert evaluate_plan(base,0,bars[:1],STEP)["confirmation_pending"]
    bad=[bars[0],[STEP,115,116,110,112,1]]
    assert evaluate_plan(base,0,bad,2*STEP)["status"]=="confirmation_entry_missed"
    assert evaluate_plan(base,0,[[0,95,116,94,116,1]],STEP)["status"]=="invalidated_before_fill"
    assert evaluate_plan(base,0,[[0,95,99,70,80,1]],STEP)["status"]=="target_before_fill"
    assert evaluate_plan(base,0,[bars[1]],2*STEP)["status"]=="data_gap"
    assert evaluate_plan(base,0,[bars[0],[STEP,105,121,74,100,1]],2*STEP)["status"]=="ambiguous_exit_bar"
    assert directional_outcome(base,0,bars,3*STEP)["status"]=="pending"
    flatbars=[[i*STEP,100,101,99,100,1] for i in range(12)]
    assert directional_outcome(base,0,flatbars,12*STEP)["status"]=="flat"
    assert directional_outcome(base,0,flatbars[:-1],12*STEP)["status"]=="data_gap"
    fixture={"instrument":core.INST,"ready":True,"asof_ms":300*STEP,"errors":{},"clock":{},
             "frames":{"5m":core.features([[i*STEP,100,102,98,100,2] for i in range(300)],STEP,300*STEP)},
             "derivatives":{"ticker":{"last":"100"}}}
    compact=brief(fixture)
    assert compact["frames"]["5m"]["close"]==100
    assert len(compact["frames"]["5m"]["ohlcv"])==10
    assert len(compact["frames"]["5m"]["rsi_recent"])==8
    assert compact["input_profile"]=="brief-v1"
    assert len(core.canonical(compact))<sum(len(core.canonical(packet(fixture,r))) for r in core.ROLES)
    retest={**base,"plan":{**base["plan"],"trigger":{**base["plan"]["trigger"],"type":"confirm_retest","max_wait_bars":2}}}
    retest_bars=[bars[0],[STEP,99,103,95,98,1],[2*STEP,98,106,95,104,1],[3*STEP,104,105,74,80,1]]
    assert evaluate_plan(retest,0,retest_bars,4*STEP)["status"]=="t1"
    assert evaluate_plan(retest,0,retest_bars[:2]+[[2*STEP,98,104,95,98,1]],3*STEP)["status"]=="confirmation_retest_expired"
    print("agent v2 self-test passed")


def write_new(path,doc):
    with Path(path).open("x",encoding="utf-8") as f:
        json.dump(doc,f,ensure_ascii=False,indent=2,allow_nan=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="cmd",required=True)
    sub.add_parser("self-test")
    b=sub.add_parser("brief");b.add_argument("--snapshot",required=True)
    s=sub.add_parser("snapshot");s.add_argument("--out",required=True);s.add_argument("--venues",nargs="*",choices=cross.VENUES,default=list(cross.VENUES),help="External venues; empty --venues disables them")
    q=sub.add_parser("packet");q.add_argument("--snapshot",required=True);q.add_argument("--role",choices=core.ROLES,required=True)
    r=sub.add_parser("record");r.add_argument("--snapshot",required=True);r.add_argument("--report",required=True);r.add_argument("--dir",default="local_agent_records")
    d=sub.add_parser("render");d.add_argument("--record",required=True);d.add_argument("--detail",action="store_true")
    e=sub.add_parser("evaluate");e.add_argument("--record",required=True);e.add_argument("--candles");e.add_argument("--asof-ms",type=int);e.add_argument("--out")
    a=sub.add_parser("summary");a.add_argument("outcomes",nargs="+")
    args=p.parse_args()
    if args.cmd=="self-test": self_test()
    elif args.cmd=="snapshot":
        doc=core.snapshot()
        if doc["ready"] and args.venues:
            doc["cross_venue"]=cross.collect(doc,tuple(dict.fromkeys(args.venues)))
        write_new(args.out,doc)
        print(json.dumps({"ready":doc["ready"],"errors":doc["errors"],"path":args.out,
                          "cross_venue_errors":doc.get("cross_venue",{}).get("errors",{}),
                          "cross_venue_count":len(doc.get("cross_venue",{}).get("rows",[]))},ensure_ascii=False))
        return 0 if doc["ready"] else 2
    elif args.cmd=="brief":
        print(json.dumps(brief(core.read(args.snapshot)),ensure_ascii=False,separators=(",",":"),allow_nan=False))
    elif args.cmd=="packet":
        print(json.dumps(packet(core.read(args.snapshot),args.role),ensure_ascii=False,allow_nan=False))
    elif args.cmd=="record":
        path,rec=save(core.read(args.report),core.read(args.snapshot),args.dir)
        print(path);print(render(rec))
    elif args.cmd=="render":
        rec=core.read(args.record);verify(rec)
        if rec.get("schema")!=2: raise ValueError("render v2 records only; legacy evaluator remains available")
        print(render(rec,args.detail))
    elif args.cmd=="evaluate":
        asof=core.now_ms() if args.asof_ms is None else args.asof_ms
        if asof>core.now_ms(): raise ValueError("future evaluation")
        out=evaluate_record(core.read(args.record),asof,core.read(args.candles) if args.candles else None)
        out["data_source"]="offline user-supplied" if args.candles else "OKX public REST"
        if args.out: write_new(args.out,out)
        print(json.dumps(out,ensure_ascii=False,allow_nan=False))
    else:
        print(json.dumps(summary([core.read(x) for x in args.outcomes]),ensure_ascii=False,indent=2,allow_nan=False))
    return 0


if __name__=="__main__":
    try:
        sys.exit(main())
    except (ValueError,KeyError,OSError,TypeError) as exc:
        print(str(exc),file=sys.stderr);sys.exit(2)
