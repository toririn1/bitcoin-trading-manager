"""Optional public cross-venue BTC observations, no credentials or orders."""
import json
import math
import time
import urllib.parse
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from statistics import median

VENUES=("binance","bybit","gate","bitget","hyperliquid","coinbase","kraken")
MAX_AGE=120000


def now():
    return int(time.time()*1000)


def num(x,positive=False):
    x=float(x)
    if not math.isfinite(x) or (positive and x<=0):
        raise ValueError("invalid number")
    return x


def request(url,params=None,body=None):
    if params:
        url+="?"+urllib.parse.urlencode(params)
    headers={"User-Agent":"agent-native-btc/2.1","Accept":"application/json"}
    data=None
    if body is not None:
        headers["Content-Type"]="application/json"
        data=json.dumps(body).encode()
    start=now()
    with urllib.request.urlopen(urllib.request.Request(url,data=data,headers=headers),timeout=8) as resp:
        raw=resp.read(4*1024*1024+1)
    end=now()
    if len(raw)>4*1024*1024:
        raise ValueError("oversize response")
    return json.loads(raw),start,end


def observation(venue,kind,instrument,quote,start,end,ts=None,**fields):
    row={"venue":venue,"kind":kind,"instrument":instrument,"quote":quote,
         "request_start_ms":start,"collected_at_ms":end,"source_ts":ts,
         "timestamp_quality":"source" if ts is not None else "receipt_only"}
    if end-start>15000:
        raise ValueError("slow response")
    if ts is not None and not -5000<=end-ts<=MAX_AGE:
        raise ValueError("source timestamp stale or future")
    for key,value in fields.items():
        if value is not None:
            row[key]=num(value,key in ("last","mark","index","funding_hours"))
            if key=="oi_btc" and row[key]<0:
                raise ValueError("negative OI")
    return row


def binance():
    base="https://fapi.binance.com"
    p,a,b=request(base+"/fapi/v1/premiumIndex",{"symbol":"BTCUSDT"})
    if p.get("symbol")!="BTCUSDT": raise ValueError("wrong symbol")
    out=observation("binance","perp","BTCUSDT","USDT",a,b,int(p["time"]),
                    mark=p["markPrice"],index=p["indexPrice"],funding=p["lastFundingRate"])
    out["funding_kind"]="last published rate"
    errors={}
    # Optional subrequests; no retry on restricted IP or rate limit.
    try:
        o,a,b=request(base+"/fapi/v1/openInterest",{"symbol":"BTCUSDT"})
        if o.get("symbol")!="BTCUSDT": raise ValueError("wrong OI symbol")
        r=observation("binance","perp","BTCUSDT","USDT",a,b,int(o["time"]),oi_btc=o["openInterest"])
        out.update(oi_btc=r["oi_btc"],oi_source_ts=r["source_ts"])
    except Exception as exc: errors["oi"]=error(exc)
    try:
        # Derive observed settlement cadence; never assume 8h.
        hist,_,_=request(base+"/fapi/v1/fundingRate",{"symbol":"BTCUSDT","limit":4})
        times=sorted({int(x["fundingTime"]) for x in hist if x["symbol"]=="BTCUSDT"})
        ds=[(y-x)/3600000 for x,y in zip(times,times[1:])]
        if ds and all(abs(d-ds[-1])<0.01 for d in ds) and 0<ds[-1]<=24:
            out["funding_hours_observed"]=round(ds[-1],3)
        else: errors["funding_interval"]="irregular or insufficient settlement history"
    except Exception as exc: errors["funding_interval"]=error(exc)
    try:
        raw,_,_=request(base+"/futures/data/openInterestHist",{"symbol":"BTCUSDT","period":"1h","limit":80})
        out["oi_history"]=oi_history([(int(r["timestamp"]),num(r["sumOpenInterest"])) for r in raw if r["symbol"]=="BTCUSDT"])
    except Exception as exc: errors["oi_history"]=error(exc)
    out["field_errors"]=errors
    return out


def oi_history(rows):
    by={}
    t=now()
    for ts,v in rows:
        if ts<=t and v>=0:
            if ts in by and by[ts]!=v: raise ValueError("conflicting history")
            by[ts]=v
    if not by: raise ValueError("empty history")
    latest=max(by)
    if t-latest>10800000: raise ValueError("stale history")
    change={}
    for h in (1,4,24,72):
        prev=by.get(latest-h*3600000)
        if prev is not None and prev>0:
            change[str(h)]=round((by[latest]/prev-1)*100,4)
    return {"latest_ts":latest,"count":len(by),"change_pct":change,"unit":"BTC",
            "note":"provider hourly sample times; exact offsets only"}


def bybit():
    base="https://api.bybit.com"
    d,a,b=request(base+"/v5/market/tickers",{"category":"linear","symbol":"BTCUSDT"})
    if d["retCode"]!=0 or d["result"]["category"]!="linear": raise ValueError("Bybit ticker error")
    r=d["result"]["list"][0]
    if r["symbol"]!="BTCUSDT": raise ValueError("wrong symbol")
    out=observation("bybit","perp","BTCUSDT","USDT",a,b,int(d["time"]),last=r["lastPrice"],
                    mark=r["markPrice"],index=r["indexPrice"],oi_btc=r["openInterest"],
                    funding=r["fundingRate"],funding_hours=r.get("fundingIntervalHour") or None)
    out.update(oi_source_ts=out["source_ts"],funding_kind="current published rate")
    try:
        h,_,_=request(base+"/v5/market/open-interest",{"category":"linear","symbol":"BTCUSDT","intervalTime":"1h","limit":80})
        if h["retCode"]!=0 or h["result"]["symbol"]!="BTCUSDT": raise ValueError("OI history error")
        out["oi_history"]=oi_history([(int(x["timestamp"]),num(x["openInterest"])) for x in h["result"]["list"]])
    except Exception as exc: out["field_errors"]={"oi_history":error(exc)}
    return out


def gate():
    base="https://api.gateio.ws/api/v4/futures/usdt"
    c,_,_=request(base+"/contracts/BTC_USDT")
    if c["name"]!="BTC_USDT" or c["type"]!="direct": raise ValueError("not linear BTC contract")
    data,a,b=request(base+"/tickers",{"contract":"BTC_USDT"})
    r=next(x for x in data if x["contract"]=="BTC_USDT")
    out=observation("gate","perp","BTC_USDT","USDT",a,b,last=r["last"],mark=r["mark_price"],
                    index=r["index_price"],oi_btc=num(r["total_size"])*num(c["quanto_multiplier"],True),
                    funding=r["funding_rate"],funding_hours=num(c["funding_interval"],True)/3600)
    out["funding_kind"]="current published rate"
    return out


def bitget():
    base="https://api.bitget.com"
    d,a,b=request(base+"/api/v2/mix/market/ticker",{"productType":"usdt-futures","symbol":"BTCUSDT"})
    if d["code"]!="00000": raise ValueError("Bitget ticker error")
    r=next(x for x in d["data"] if x["symbol"]=="BTCUSDT")
    out=observation("bitget","perp","BTCUSDT","USDT",a,b,int(r["ts"]),last=r["lastPr"],
                    mark=r["markPrice"],index=r["indexPrice"])
    # Verify position units against provider docs before using holdingAmount.
    out["funding_raw_ticker"]=num(r["fundingRate"])
    try:
        f,a,b=request(base+"/api/v2/mix/market/current-fund-rate",{"productType":"usdt-futures","symbol":"BTCUSDT"})
        if f["code"]!="00000": raise ValueError("funding error")
        row=next(x for x in f["data"] if x["symbol"]=="BTCUSDT")
        out.update(funding=num(row["fundingRate"]),funding_hours=num(row["fundingRateInterval"],True),
                   funding_kind="current published rate",funding_received_ms=b)
    except Exception as exc: out["field_errors"]={"funding":error(exc)}
    return out


def hyperliquid():
    d,a,b=request("https://api.hyperliquid.xyz/info",body={"type":"metaAndAssetCtxs"})
    i=next(i for i,x in enumerate(d[0]["universe"]) if x["name"]=="BTC")
    r=d[1][i]
    out=observation("hyperliquid","perp","BTC","USD_oracle",a,b,mark=r["markPx"],index=r["oraclePx"],
                    oi_btc=r["openInterest"],funding=r["funding"],funding_hours=1)
    out["funding_kind"]="current hourly rate"
    return out


def coinbase():
    d,a,b=request("https://api.exchange.coinbase.com/products/BTC-USD/ticker")
    ts=int(datetime.fromisoformat(d["time"].replace("Z","+00:00")).timestamp()*1000)
    return observation("coinbase","spot","BTC-USD","USD",a,b,ts,last=d["price"])


def kraken():
    d,a,b=request("https://api.kraken.com/0/public/Ticker",{"pair":"XBTUSD"})
    if d["error"] or len(d["result"])!=1: raise ValueError("Kraken ticker error")
    r=next(iter(d["result"].values()))
    return observation("kraken","spot","XBTUSD","USD",a,b,last=r["c"][0])


def error(exc):
    if isinstance(exc,urllib.error.HTTPError):
        code=exc.code
        return {"status":"restricted" if code in (401,403,451) else "rate_limited" if code==429 else "http_error","http_status":code}
    return {"status":"error","message":str(exc)[:160]}


def okx_row(snap):
    ds=snap["derivatives"]
    t=ds.get("ticker")
    if not t: return None
    row={"venue":"okx","kind":"perp","quote":"USDT","instrument":"BTC-USDT-SWAP",
         "last":num(t["last"],True),"source_ts":t["source_ts"],"collected_at_ms":t["collected_at"],
         "timestamp_quality":"source"}
    oi=ds.get("open_interest")
    if oi and oi.get("oiCcy") not in (None,""):
        row.update(oi_btc=num(oi["oiCcy"]),oi_source_ts=oi["source_ts"])
    fund=ds.get("funding")
    if fund:
        row["funding"]=num(fund["fundingRate"])
        row["funding_kind"]="current published rate"
        if fund.get("nextFundingTime") and fund.get("fundingTime"):
            interval=(int(fund["nextFundingTime"])-int(fund["fundingTime"]))/3600000
            if 0<interval<=24: row["funding_hours"]=interval
    h=ds.get("oi_history")
    if h and h.get("rows"):
        row["oi_history"]={"latest_ts":h["rows"][-1]["ts"],"count":len(h["rows"]),
                           "unit":"BTC","change_pct":h.get("oi_btc_change_pct",{})}
    return row


def summarize(rows,at):
    fresh=[r for r in rows if -5000<=at-r["collected_at_ms"]<=MAX_AGE
           and (r.get("source_ts") is None or -5000<=at-r["source_ts"]<=MAX_AGE)]
    result={"fresh_venues":[r["venue"] for r in fresh],"excluded_stale":[r["venue"] for r in rows if r not in fresh],
            "price_groups":{},"oi_btc_by_venue":{},"funding_8h_equivalent_pct":{}}
    for kind,quote,field in (("perp","USDT","last"),("perp","USDT","mark"),("spot","USD","last")):
        group=[r for r in fresh if r["kind"]==kind and r["quote"]==quote and field in r and r["timestamp_quality"]=="source"]
        vals={r["venue"]:r[field] for r in group}
        item={"prices":vals,"n":len(vals)}
        if len(vals)>=2:
            m=median(vals.values())
            item.update(median=m,range_bps=round((max(vals.values())-min(vals.values()))/m*10000,3))
        result["price_groups"][kind+"_"+quote+"_"+field]=item
    for r in fresh:
        oi_ts=r.get("oi_source_ts")
        if "oi_btc" in r and oi_ts is not None and -5000<=at-oi_ts<=MAX_AGE:
            result["oi_btc_by_venue"][r["venue"]]=r["oi_btc"]
        if r.get("funding_kind") in ("current published rate","current hourly rate") and r.get("funding_hours") and "funding" in r and r["timestamp_quality"]=="source":
            if -5000<=at-r.get("funding_received_ms",r["collected_at_ms"])<=MAX_AGE:
                result["funding_8h_equivalent_pct"][r["venue"]]=round(r["funding"]*8/r["funding_hours"]*100,6)
    o=result["oi_btc_by_venue"]
    result["covered_timestamped_oi_btc"]=sum(o.values()) if len(o)>=2 else None
    result["oi_coverage_count"]=len(o)
    result["note"]="Partial BTC-linear perp coverage only; receipt-only observations excluded from strict aggregates. No global OI, CVD, liquidation or funding forecast. Funding rates normalized for comparison, not realized or compounded."
    return result


def collect(snap,venues=VENUES):
    adapters={k:globals()[k] for k in VENUES}
    rows=[]; errors={}
    try:
        row=okx_row(snap)
        if row: rows.append(row)
    except Exception as exc: errors["okx"]=error(exc)
    def run(name):
        try: return name,adapters[name](),None
        except Exception as exc: return name,None,error(exc)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for name,row,err in pool.map(run,venues):
            if row is not None: rows.append(row)
            else: errors[name]=err
    at=now()
    return {"schema":1,"requested":list(venues),"collected_at_ms":at,"rows":rows,
            "errors":errors,"summary":summarize(rows,at)}


def self_test():
    t=now()
    a=observation("a","perp","BTCUSDT","USDT",t-10,t,t,last=100,oi_btc=10,funding=.0001,funding_hours=8)
    a.update(oi_source_ts=t,funding_kind="current published rate")
    b=observation("b","perp","BTCUSDT","USDT",t-10,t,t,last=101,oi_btc=20,funding=.000025,funding_hours=2)
    b.update(oi_source_ts=t,funding_kind="current published rate")
    c=observation("c","spot","BTCUSD","USD",t-10,t,t,last=110)
    d=observation("d","perp","BTC","USD_oracle",t-10,t,mark=100,oi_btc=99)
    s=summarize([a,b,c,d],t)
    assert s["covered_timestamped_oi_btc"]==30
    assert s["price_groups"]["perp_USDT_last"]["median"]==100.5
    assert s["price_groups"]["spot_USD_last"]["n"]==1
    assert s["funding_8h_equivalent_pct"]=={"a":.01,"b":.01}
    assert summarize([a,b],t+MAX_AGE+1)["oi_coverage_count"]==0
    assert error(urllib.error.HTTPError("https://example.com",451,"blocked",{},None))["status"]=="restricted"
    h=oi_history([(t-3600000,100),(t,110)])
    assert h["change_pct"]["1"]==10.0
    print("cross-venue offline self-test passed")
