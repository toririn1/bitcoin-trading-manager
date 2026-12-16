"""Agent-native BTC research CLI. Public reads only; no orders or LLM calls."""
import argparse
import hashlib
import json
import math
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

BASE = "https://www.okx.com"
INST = "BTC-USDT-SWAP"
BARS = {"5m": ("5m", 300000), "15m": ("15m", 900000),
        "1h": ("1H", 3600000), "4h": ("4H", 14400000),
        "12h": ("12Hutc", 43200000), "1d": ("1Dutc", 86400000)}
ROLES = ("ict_smc", "wyckoff", "elliott", "momentum", "trend", "derivatives")
SCHEMA = 1


def now_ms():
    return int(time.time() * 1000)


def get(path, **params):
    url = BASE + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "agent-native-btc/0.1", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=12) as response:
        doc = json.load(response)
    if doc.get("code") != "0" or not isinstance(doc.get("data"), list) or not doc["data"]:
        raise ValueError("OKX error or empty data: " + str(doc.get("msg")))
    return doc["data"]


def finite(x):
    x = float(x)
    if not math.isfinite(x):
        raise ValueError("non-finite number")
    return x


def parse_candles(rows, step, asof):
    by_ts = {}
    for row in rows:
        if len(row) < 9 or row[8] != "1":
            continue
        ts = int(row[0])
        if ts + step > asof:
            continue
        if ts % step:
            raise ValueError("unaligned UTC candle")
        o, h, l, c, v = map(finite, (row[1], row[2], row[3], row[4], row[6]))
        if not (0 < l <= min(o, c) <= max(o, c) <= h and v >= 0):
            raise ValueError("invalid OHLCV")
        item = [ts, o, h, l, c, v]
        if ts in by_ts and by_ts[ts] != item:
            raise ValueError("conflicting duplicate candle")
        by_ts[ts] = item
    return [by_ts[t] for t in sorted(by_ts)]


def ema(xs, n):
    out = [mean(xs[:n])]
    for x in xs[n:]:
        out.append(out[-1] + (x - out[-1]) * 2 / (n + 1))
    return out


def wilder(xs, n):
    if len(xs) < n:
        raise ValueError("insufficient history")
    out = [mean(xs[:n])]
    for x in xs[n:]:
        out.append((out[-1] * (n - 1) + x) / n)
    return out


def features(rows, step, asof):
    if len(rows) < 250:
        raise ValueError("need at least 250 closed candles")
    if any(b[0] - a[0] != step for a, b in zip(rows, rows[1:])):
        raise ValueError("candle gap")
    if not 0 <= asof - (rows[-1][0] + step) <= step + 120000:
        raise ValueError("stale closed candles")
    c = [r[4] for r in rows]
    tr = [max(b[2] - b[3], abs(b[2] - a[4]), abs(b[3] - a[4])) for a, b in zip(rows, rows[1:])]
    d = [b-a for a,b in zip(c,c[1:])]
    g = wilder([max(x,0) for x in d],14)
    l = wilder([max(-x,0) for x in d],14)
    rsi = [50 if a == b == 0 else 100 if b == 0 else 100 - 100/(1+a/b) for a,b in zip(g,l)]
    f,s = ema(c,12),ema(c,26)
    macd = [a-b for a,b in zip(f[14:],s)]
    sig = ema(macd,9)
    hist = [a-b for a,b in zip(macd[8:],sig)]
    pivots = []
    for i in range(max(3,len(rows)-120),len(rows)-3):
        r = rows[i]
        w = rows[i-3:i+4]
        if r[2] == max(x[2] for x in w) and sum(x[2]==r[2] for x in w)==1:
            pivots.append({"ts":r[0],"confirmed_at":rows[i+3][0]+step,"type":"high","price":r[2],"rsi":rsi[i-14]})
        if r[3] == min(x[3] for x in w) and sum(x[3]==r[3] for x in w)==1:
            pivots.append({"ts":r[0],"confirmed_at":rows[i+3][0]+step,"type":"low","price":r[3],"rsi":rsi[i-14]})
    gaps = []
    for i in range(max(2,len(rows)-80),len(rows)):
        a,_,b=rows[i-2:i+1]
        if b[3]>a[2]:
            lo,hi,side=a[2],b[3],"bull"
        elif b[2]<a[3]:
            lo,hi,side=b[2],a[3],"bear"
        else:
            continue
        later=rows[i+1:]
        touched=any(x[3]<=hi and x[2]>=lo for x in later)
        filled=any(x[3]<=lo for x in later) if side=="bull" else any(x[2]>=hi for x in later)
        gaps.append({"ts":b[0],"side":side,"zone":[lo,hi],"touched":touched,"fully_filled":filled})
    return {"closed_at":rows[-1][0]+step,"count":len(rows),"close":c[-1],
            "ema":{str(n):ema(c,n)[-1] for n in (20,50,200)},
            "rsi14":rsi[-1],"rsi_recent":rsi[-12:],"atr14":wilder(tr,14)[-1],
            "macd_hist_recent":hist[-12:],"volume_base":rows[-1][5],
            "volume_ratio_20":rows[-1][5]/mean(r[5] for r in rows[-21:-1]) if sum(r[5] for r in rows[-21:-1]) else None,
            "range20":[min(r[3] for r in rows[-20:]),max(r[2] for r in rows[-20:])],
            "confirmed_pivots":pivots[-16:],"three_candle_gaps":gaps[-12:],
            "recent_ohlcv":rows[-24:]}


def clock_offset():
    start=now_ms()
    remote=int(get("/api/v5/public/time")[0]["ts"])
    end=now_ms()
    if end-start>5000 or abs(remote-(start+end)//2)>120000:
        raise ValueError("clock measurement unreliable")
    return remote-(start+end)//2, end-start


def candle_history(bar,step,asof):
    rows=parse_candles(get("/api/v5/market/candles",instId=INST,bar=bar,limit=300),step,asof)
    # Additional pages improve EMA200 convergence; failure remains explicit.
    warning=None
    for _ in range(3):
        if len(rows)>=550:
            break
        try:
            older=parse_candles(get("/api/v5/market/history-candles",instId=INST,bar=bar,limit=100,after=rows[0][0]),step,asof)
            older=[r for r in older if r[0]<rows[0][0]]
            if not older or older[-1][0]+step!=rows[0][0]:
                raise ValueError("history gap or no older candles")
            rows=older+rows
        except Exception as exc:
            warning=str(exc)
            break
    return rows,warning


def history_rows(kind,asof):
    base="/api/v5/rubik/stat/contracts/"
    if kind=="funding_history":
        raw=get("/api/v5/public/funding-rate-history",instId=INST,limit=40)
        items=[{"ts":int(r["fundingTime"]),"realized_rate":finite(r["realizedRate"])} for r in raw if r.get("realizedRate") not in ("",None) and r.get("instId")==INST]
        fields=["realized_rate"]
        period=None
    elif kind=="oi_history":
        raw=get(base+"open-interest-history",instId=INST,period="1H",limit=100)
        items=[{"ts":int(r[0]),"contracts":finite(r[1]),"btc":finite(r[2]),"usd":finite(r[3])} for r in raw]
        fields=["contracts","btc","usd"]
        period=3600000
    else:
        raw=get(base+"long-short-account-ratio-contract",instId=INST,period="1H",limit=100)
        items=[{"ts":int(r[0]),"account_ratio":finite(r[1])} for r in raw]
        fields=["account_ratio"]
        period=3600000
    by={}
    for r in items:
        # For hourly bars conservatively exclude the current hour.
        if r["ts"]+(period or 0)>asof:
            continue
        if r["ts"] in by and by[r["ts"]]!=r:
            raise ValueError("conflicting history timestamps")
        by[r["ts"]]=r
    rows=[by[t] for t in sorted(by)]
    if not rows or asof-rows[-1]["ts"]>(10800000 if period else 86400000):
        raise ValueError("missing or stale history")
    changes={}
    if kind=="oi_history":
        for h in (1,4,24,72):
            old=by.get(rows[-1]["ts"]-h*3600000)
            if old and old["btc"]>0:
                changes[str(h)]=(rows[-1]["btc"]/old["btc"]-1)*100
    return {"instrument":INST,"period_ms":period,"fields":fields,"rows":rows,
            "oi_btc_change_pct":changes,"note":"OI coin units, account count ratio, or settled funding; not CVD or liquidation."}


def snapshot(include_history=False):
    local_asof=now_ms()
    clock_warning=None
    try:
        offset,rtt=clock_offset()
    except Exception as exc:
        offset,rtt=0,None
        clock_warning=str(exc)
    asof=now_ms()+offset
    result={"schema":SCHEMA,"source":"OKX public REST","instrument":INST,
            "asof_ms":asof,"mode":"live","frames":{},"errors":{},"derivatives":{},
            "notes":["OHLCV timestamps are candle opens in UTC ms; volume is base currency.",
                     "Indicators use closed candles only; EMA seed is finite-history SMA.",
                     "Gaps and pivots are candidates, not confirmed ICT setups.",
                     "OI/funding histories are optional; no CVD or liquidation coverage."]}
    result["clock"]={"offset_ms":offset,"round_trip_ms":rtt,"error":clock_warning}
    result["local_asof_ms"]=local_asof
    if include_history:
        result["history"]={}
    for tf,(bar,step) in BARS.items():
        try:
            rows,warning=candle_history(bar,step,asof)
            result["frames"][tf]=features(rows,step,asof)
            if include_history:
                result["history"][tf]=rows
            result["frames"][tf]["ema200_warmup_bars"]=len(rows)-200
            if warning:
                result["frames"][tf]["warmup_warning"]=warning
        except Exception as e:
            result["errors"][tf]=str(e)
    for key,path,params in [
        ("ticker","/api/v5/market/ticker",{"instId":INST}),
        ("open_interest","/api/v5/public/open-interest",{"instType":"SWAP","instId":INST}),
        ("funding","/api/v5/public/funding-rate",{"instId":INST})]:
        try:
            row=get(path,**params)[0]
            ts=int(row["ts"])
            received=now_ms()
            age=received+offset-ts
            tolerance=max(2000,(rtt or 0)//2+1000) if rtt is not None else 2000
            if not -tolerance<=age<=(60000 if key=="ticker" else 600000):
                raise ValueError("stale or future source timestamp")
            fields={"ticker":("last","bidPx","askPx"),"open_interest":("oi","oiCcy","oiUsd"),"funding":("fundingRate","fundingTime","nextFundingTime")}[key]
            result["derivatives"][key]={"source_ts":ts,"collected_at":now_ms(),**{k:row[k] for k in fields if k in row}}
        except Exception as e:
            result["errors"][key]=str(e)
    for key in ("oi_history","funding_history","long_short_history"):
        try:
            result["derivatives"][key]=history_rows(key,asof)
        except Exception as exc:
            result["errors"][key]=str(exc)
    result["ready"]=all(tf in result["frames"] for tf in ("15m","1h","4h","12h","1d")) and "ticker" in result["derivatives"]
    result["completed_at_ms"]=now_ms()
    return result


def canonical(doc):
    return json.dumps(doc,sort_keys=True,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()


def digest(doc):
    return hashlib.sha256(canonical(doc)).hexdigest()


def validate_report(report,snap):
    if snap.get("mode")!="live" or not snap.get("ready"):
        raise ValueError("research report needs ready live snapshot")
    if not 0 <= now_ms()-snap.get("local_asof_ms",snap["completed_at_ms"]) <= 900000:
        raise ValueError("snapshot older than 15 minutes")
    side=report["direction"]
    if side not in ("long","short","neutral"):
        raise ValueError("invalid direction")
    roles=report["views"]
    if set(roles)!=set(ROLES):
        raise ValueError("six distinct required views")
    for role,v in roles.items():
        if v["direction"] not in ("long","short","neutral","unavailable"):
            raise ValueError("invalid view direction: "+role)
        if not isinstance(v.get("evidence"),list) or not v["evidence"] or not all(isinstance(x,str) and x.strip() for x in v["evidence"]):
            raise ValueError("missing evidence: "+role)
    for k in ("rationale","invalidation"):
        if not isinstance(report.get(k),str) or not report[k].strip():
            raise ValueError("missing "+k)
    if not isinstance(report.get("horizon_hours"),int) or not 1<=report["horizon_hours"]<=72:
        raise ValueError("horizon must be 1..72 hours")
    if not 0<=finite(report["score"])<=100:
        raise ValueError("invalid uncalibrated score")
    if side=="neutral":
        if any(report.get(k) is not None for k in ("entry","stop","t1")):
            raise ValueError("neutral must not have trade levels")
        return None
    lo,hi=map(finite,report["entry"])
    stop,target=map(finite,(report["stop"],report["t1"]))
    if not 0<lo<=hi or not 0<min(stop,target):
        raise ValueError("invalid prices")
    sign=1 if side=="long" else -1
    if any(sign*(e-stop)<=0 or sign*(target-e)<=0 for e in (lo,hi)):
        raise ValueError("levels do not bracket entry")
    e=(lo+hi)/2
    rr=lambda x: sign*(target-x)/(sign*(x-stop))
    return {"entry_midpoint":e,"gross_rr_t1":rr(e),"gross_rr_range":sorted([rr(lo),rr(hi)]),
            "note":"Gross R:R excludes all costs; score is not probability."}


def save_report(report,snap,root):
    metrics=validate_report(report,snap)
    record={"schema":SCHEMA,"instrument":INST,"issued_at_ms":now_ms(),
            "snapshot_sha256":digest(snap),"snapshot":snap,"report":report,"metrics":metrics}
    root=Path(root)
    root.mkdir(parents=True,exist_ok=True)
    path=root/(digest(record)+".json")
    with path.open("x",encoding="utf-8") as f:
        json.dump(record,f,ensure_ascii=False,indent=2,allow_nan=False)
    return str(path)


def fetch_evaluation_candles(record, asof):
    step = 300000
    issued = record["issued_at_ms"]
    first = ((issued + step - 1) // step) * step
    end = min(asof, issued + record["report"]["horizon_hours"] * 3600000)
    cursor = (end // step) * step
    found = {}
    for _ in range(12):  # 72h = at most 864 bars; 100 per page
        if cursor <= first:
            break
        raw = get("/api/v5/market/history-candles", instId=INST, bar="5m", limit=100, after=cursor)
        batch = parse_candles(raw, step, end)
        if not batch:
            raise ValueError("empty closed history page")
        earlier = min(r[0] for r in batch)
        if earlier >= cursor:
            raise ValueError("history pagination did not advance")
        for r in batch:
            if first <= r[0] and r[0] + step <= end:
                if r[0] in found and found[r[0]] != r:
                    raise ValueError("conflicting history candle")
                found[r[0]] = r
        cursor = earlier
    return [found[t] for t in sorted(found)]


def evaluate(record,rows,step,asof):
    # Fixed midpoint limit, no extrapolation across missing or partial bars.
    report=record["report"]
    if report["direction"]=="neutral":
        return {"status":"neutral"}
    issued=record["issued_at_ms"]
    if asof < issued:
        raise ValueError("evaluation before issue")
    expiry=issued+report["horizon_hours"]*3600000
    first=((issued+step-1)//step)*step
    end=min(expiry,asof)
    data=[r for r in rows if r[0]>=first and r[0]+step<=end]
    if [r[0] for r in data] != list(range(first,end-step+1,step)):
        return {"status":"data_gap"}
    if not data:
        return {"status":"expired_without_full_bar" if asof>=expiry else "pending_partial_interval"}
    sign=1 if report["direction"]=="long" else -1
    entry=mean(report["entry"])
    stop,target=report["stop"],report["t1"]
    filled=False
    for ts,o,h,l,c,v in data:
        hit_entry=l<=entry<=h
        hit_stop=l<=stop if sign==1 else h>=stop
        hit_target=h>=target if sign==1 else l<=target
        if not filled:
            if hit_entry:
                if hit_stop or hit_target:
                    return {"status":"ambiguous_fill_bar","ts":ts}
                filled=True
            elif hit_target:
                return {"status":"target_before_fill","ts":ts}
            elif hit_stop:
                return {"status":"stop_before_fill","ts":ts}
            continue
        if hit_stop and hit_target:
            return {"status":"ambiguous_exit_bar","ts":ts}
        if hit_stop or hit_target:
            exit_price=stop if hit_stop else target
            if sign*(o-stop)<0 and hit_stop:
                exit_price=o
            return {"status":"stop" if hit_stop else "t1","ts":ts,
                    "gross_r":sign*(exit_price-entry)/abs(entry-stop)}
    # No expiry settlement from partial time intervals.
    return {"status":("expired_open" if filled else "expired_unfilled") if asof>=expiry else ("open" if filled else "pending"),
            "excluded_partial_start_ms":first-issued,"excluded_partial_end_ms":max(0,end-first)%step}


def self_test():
    step=300000
    rows=[[i*step,100,102,98,100,2] for i in range(300)]
    f=features(rows,step,300*step)
    assert f["rsi14"]==50 and f["atr14"]==4 and f["ema"]["200"]==100
    assert max(map(abs,f["macd_hist_recent"]))==0
    raw=[["0","100","102","98","100","1","2","200","1"],[str(step),"100","102","98","100","1","2","200","0"]]
    assert len(parse_candles(raw,step,2*step))==1
    try:
        features(rows[:150]+rows[151:],step,300*step)
    except ValueError:
        pass
    else:
        raise AssertionError("gap accepted")
    report={"direction":"short","entry":[100,110],"stop":120,"t1":75,"horizon_hours":1}
    rec={"report":report,"issued_at_ms":0}
    candles=[[0,110,112,104,108,1],[step,108,110,74,80,1]]
    assert evaluate(rec,candles,step,2*step)["gross_r"]==2
    assert evaluate(rec,[[0,110,112,70,80,1]],step,step)["status"]=="ambiguous_fill_bar"
    assert evaluate(rec,[[step,110,112,104,108,1]],step,2*step)["status"]=="data_gap"
    print("self-test passed")


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="cmd",required=True)
    s=sub.add_parser("snapshot")
    s.add_argument("--out",required=True)
    r=sub.add_parser("record")
    r.add_argument("--snapshot",required=True)
    r.add_argument("--report",required=True)
    r.add_argument("--dir",default="local_agent_records")
    e=sub.add_parser("evaluate")
    e.add_argument("--record",required=True)
    e.add_argument("--candles",help="Optional offline JSON array of complete UTC 5m OHLCV rows from same instrument")
    e.add_argument("--asof-ms",type=int,help="Defaults to current UTC time")
    sub.add_parser("self-test")
    a=p.parse_args()
    if a.cmd=="self-test":
        self_test()
    elif a.cmd=="snapshot":
        doc=snapshot()
        with Path(a.out).open("x",encoding="utf-8") as f:
            json.dump(doc,f,ensure_ascii=False,indent=2,allow_nan=False)
        print(json.dumps({"ready":doc["ready"],"errors":doc["errors"],"path":a.out}))
        return 0 if doc["ready"] else 2
    elif a.cmd=="record":
        print(save_report(read(a.report),read(a.snapshot),a.dir))
    elif a.cmd=="evaluate":
        rec=read(a.record)
        if rec.get("instrument")!=INST or digest(rec["snapshot"])!=rec.get("snapshot_sha256"):
            raise ValueError("invalid record provenance")
        asof=now_ms() if a.asof_ms is None else a.asof_ms
        if asof>now_ms():
            raise ValueError("future evaluation time")
        rows=read(a.candles) if a.candles else ([] if rec["report"]["direction"]=="neutral" else fetch_evaluation_candles(rec,asof))
        result=evaluate(rec,rows,300000,asof)
        result.update({"model":"midpoint touch, starts next full 5m bar, no costs",
                       "data_source":"user-supplied offline candles" if a.candles else "OKX public REST",
                       "evaluated_at_ms":asof})
        print(json.dumps(result,allow_nan=False))
    return 0


if __name__=="__main__":
    try:
        sys.exit(main())
    except (ValueError,KeyError,OSError,TypeError) as exc:
        print(str(exc),file=sys.stderr)
        sys.exit(2)
