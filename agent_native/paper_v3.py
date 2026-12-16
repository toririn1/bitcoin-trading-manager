"""Deterministic, offline, one-position USDT-linear paper account. No order APIs.
All records and complete 5m bars are replayed prospectively. Cash is realized
equity, not free collateral. Prices use last-trade bars; liquidation/funding
mark prices are approximations, never actual exchange liquidation estimates.
"""
import math
from collections import Counter
from statistics import mean
import btc_cli as core
import btc_v2 as v2

STEP=300000
CONFIG={"initial_usdt":10000.0,"max_risk_fraction":0.05,"max_leverage":125.0,
        "max_margin_fraction":0.95,"fee_rate":0.0005,"slippage_rate":0.0002,
        "qty_step_btc":0.0001,"maintenance_proxy_rate":0.005,
        "fee_basis":"OKX published Lv1 taker example 0.05%; all fills taker (not account-specific)",
        "funding_basis":"Known settled rates, candle open mark proxy; incomplete coverage not silently zero"}
ACTIONS=("new_plan","replace_pending","keep","wait","cancel_pending","exit_open")
STOP_POLICIES=("fixed","breakeven_after_tp1","trail_after_tp1")


def numeric(x):
    return v2.number(x)


def config_checked(c):
    c=dict(c)
    for k,lo,hi in (("initial_usdt",1,1e9),("max_risk_fraction",.0001,1),
                    ("max_leverage",1,125),("max_margin_fraction",.01,1),
                    ("fee_rate",0,.01),("slippage_rate",0,.01),
                    ("qty_step_btc",.000001,1),("maintenance_proxy_rate",0,.1)):
        if not lo<=numeric(c[k])<=hi:raise ValueError("invalid config "+k)
    if c["maintenance_proxy_rate"]>=1/c["max_leverage"]:
        raise ValueError("invalid maintenance proxy")
    return c


def validate_plan(plan,side,hours,c=CONFIG):
    # Reuse the tested geometry and legacy trigger checks; new market-at-open
    # trigger is geometry-checked via a copy, not by modifying original plan.
    leverage=numeric(plan["leverage"])
    if type(plan["leverage"]) is not int or not 1<=leverage<=c["max_leverage"]:
        raise ValueError("plan leverage must be integer within configured research limits")
    if not v2.nonempty(plan.get("leverage_reason")):
        raise ValueError("leverage choice requires reason")
    risk=numeric(plan["risk_fraction"])
    if not .0001<=risk<=c["max_risk_fraction"]:
        raise ValueError("trade risk fraction outside configured research limits")
    if not v2.nonempty(plan.get("risk_reason")):
        raise ValueError("risk choice requires reason")
    p=dict(plan)
    if p["trigger"]["type"]=="next_open":
        p["trigger"]={"type":"midpoint_touch"}
    v2.check_plan(p,side,hours)
    targets=plan["targets"]
    if not isinstance(targets,list) or not 1<=len(targets)<=4:
        raise ValueError("one to four targets required")
    sign=1 if side=="long" else -1
    last=plan["entry"][1 if sign==1 else 0]
    fractions=[]
    for t in targets:
        px=v2.price(t["price"]); frac=numeric(t["fraction"])
        if sign*(px-last)<=0 or not 0<frac<=1:
            raise ValueError("invalid target sequence/fraction")
        last=px;fractions.append(frac)
    if abs(sum(fractions)-1)>1e-9 or targets[0]["price"]!=plan["t1"]:
        raise ValueError("target fractions must sum to one; t1 must match first target")
    policy=plan["stop_policy"]
    if policy["type"] not in STOP_POLICIES:raise ValueError("invalid stop policy")
    if policy["type"]=="trail_after_tp1" and not .001<=numeric(policy["distance_pct"])<=20:
        raise ValueError("invalid trail distance percent")
    # Explicitly reject the structurally improbable legacy next-open trigger
    # unless the close level is inside the permissible entry range.
    if p["trigger"]["type"]=="close_confirm":
        lo,hi=p["entry"];level=p["trigger"]["close_level"]
        if not lo<=level<=hi:
            raise ValueError("close_confirm outside entry zone; use bounded confirm_retest")
    # Reject a plan whose entry zone can place the liquidation proxy ahead
    # of its initial stop. This is a conservative last-price approximation.
    for raw in plan["entry"]:
        e=raw*(1+sign*c["slippage_rate"])
        stop_exec=plan["stop"]*(1-sign*c["slippage_rate"])
        proxy=e*(1-sign*(1/leverage-c["maintenance_proxy_rate"]))
        if sign*(stop_exec-proxy)<=0 or sign*(targets[0]["price"]-e)<=0:
            raise ValueError("entry zone incompatible with stop/target or leverage proxy")
    return targets


def size_preview(plan,side,c,cash,raw=None):
    """Same deterministic sizing used at fill and in advisory preview."""
    s=1 if side=="long" else -1
    raw=mean(plan["entry"]) if raw is None else raw
    entry=raw*(1+s*c["slippage_rate"])
    stop_exec=plan["stop"]*(1-s*c["slippage_rate"])
    risk_per_btc=s*(entry-stop_exec)+c["fee_rate"]*(entry+stop_exec)
    leverage=plan["leverage"]
    proxy=entry*(1-s*(1/leverage-c["maintenance_proxy_rate"]))
    if cash<=0 or risk_per_btc<=0 or s*(stop_exec-proxy)<=0 or any(s*(t["price"]-entry)<=0 for t in plan["targets"]):
        return {"status":"sizing_rejected"}
    budget=cash*plan["risk_fraction"]
    cap=cash*c["max_margin_fraction"]/(entry/leverage+entry*c["fee_rate"])
    step=c["qty_step_btc"]
    qty=math.floor(min(budget/risk_per_btc,cap)/step+1e-12)*step
    if qty<=0:return {"status":"sizing_rejected"}
    allocations=[];remaining=qty
    for j,t in enumerate(plan["targets"]):
        amount=remaining if j==len(plan["targets"])-1 else math.floor(qty*t["fraction"]/step+1e-12)*step
        allocations.append({"price":t["price"],"qty_btc":amount,"fraction":t["fraction"],"hit":False})
        remaining-=amount
    if any(a["qty_btc"]<=0 for a in allocations):return {"status":"target_lot_size_rejected"}
    return {"status":"ok","entry":entry,"qty_btc":qty,"notional_usdt":qty*entry,
            "margin_usdt":qty*entry/leverage,"risk_usdt":qty*risk_per_btc,
            "requested_risk_usdt":budget,"fee_usdt":qty*entry*c["fee_rate"],
            "liquidation_proxy":proxy,"targets":allocations,
            "margin_capped":cap<budget/risk_per_btc}


def plan_rr(plan,side,c=CONFIG):
    validate_plan(plan,side,1,c)
    s=1 if side=="long" else -1
    e=mean(plan["entry"]);stop=plan["stop"]
    risk=abs(e-stop)
    targets=plan["targets"]
    weighted=sum(t["fraction"]*s*(t["price"]-e) for t in targets)
    entry=e*(1+s*c["slippage_rate"])
    exitstop=stop*(1-s*c["slippage_rate"])
    loss=s*(entry-exitstop)+c["fee_rate"]*(entry+exitstop)
    net=sum(t["fraction"]*(s*(t["price"]*(1-s*c["slippage_rate"])-entry)-c["fee_rate"]*(entry+t["price"]*(1-s*c["slippage_rate"]))) for t in targets)
    return {"gross_rr_each":[s*(t["price"]-e)/risk for t in targets],
            "gross_rr_weighted":weighted/risk,"net_rr_all_targets":net/loss if loss>0 else None,
            "basis":"midpoint, all targets filled, original stop risk including assumed costs for net; not expected return"}


def checked_bars(rows,start,asof):
    first=((start+STEP-1)//STEP)*STEP
    data=[r for r in rows if first<=r[0] and r[0]+STEP<=asof]
    if [r[0] for r in data]!=list(range(first,asof-STEP+1,STEP)):
        raise ValueError("paper replay missing/duplicate/out-of-order 5m candles")
    for r in data:
        if len(r)!=6 or not all(math.isfinite(x) for x in r) or not 0<r[3]<=min(r[1],r[4])<=max(r[1],r[4])<=r[2] or r[5]<0:
            raise ValueError("invalid replay candle")
    return data


def fetch_bars(start,asof):
    """Public history in bounded pages; no future or incomplete bars."""
    first=((start+STEP-1)//STEP)*STEP
    cursor=(asof//STEP)*STEP
    rows={}
    while cursor>first:
        batch=core.parse_candles(core.get("/api/v5/market/history-candles",instId=core.INST,bar="5m",limit=100,after=cursor),STEP,asof)
        if not batch or batch[0][0]>=cursor:raise ValueError("history pagination stopped")
        for r in batch:
            if first<=r[0] and r[0]+STEP<=asof:
                if r[0] in rows and rows[r[0]]!=r:raise ValueError("conflicting bars")
                rows[r[0]]=r
        cursor=batch[0][0]
    return checked_bars([rows[t] for t in sorted(rows)],start,asof)


def funding_events(records,extra=()):
    found={}
    for rec in records:
        for r in rec.get("snapshot",{}).get("derivatives",{}).get("funding_history",{}).get("rows",[]):
            if r["ts"]<=rec["issued_at_ms"]:
                t=int(r["ts"]);rate=numeric(r["realized_rate"])
                if t in found and found[t]!=rate:raise ValueError("conflicting funding rate")
                found[t]=rate
    for r in extra:
        t=int(r["ts"]);rate=numeric(r["realized_rate"])
        if t in found and found[t]!=rate:raise ValueError("conflicting funding rate")
        found[t]=rate
    return found


def replay(records,rows,asof,config=CONFIG,extra_funding=(),*,record_ids=None):
    c=config_checked(config)
    records=sorted(records,key=lambda r:r["issued_at_ms"])
    if not records:raise ValueError("no forecasts")
    if any(r.get("schema")!=3 or r["instrument"]!=core.INST for r in records):
        raise ValueError("paper account requires new schema-3 BTC records")
    if any(a["issued_at_ms"]>=b["issued_at_ms"] for a,b in zip(records,records[1:])) or records[-1]["issued_at_ms"]>asof:
        raise ValueError("record chronology")
    ids={r["issued_at_ms"]:core.digest(r) for r in records} if record_ids is None else record_ids
    if set(ids)!={r["issued_at_ms"] for r in records} or len(set(ids.values()))!=len(records):
        raise ValueError("invalid replay identities")
    data=checked_bars(rows,records[0]["issued_at_ms"],asof)
    rates=funding_events(records,extra_funding)
    cash=c["initial_usdt"];active=None;pending=None
    events=[];trades=[];equity_curve=[];i=0;last_mark=None;peak=cash;drawdown=0
    fees=funding_total=0.0
    def event(kind,ts,**kw):
        events.append({"type":kind,"ts":ts,**kw})
    def mark(px):
        return cash+(active["sign"]*active["remaining"]*(px-active["entry"]) if active else 0)
    def end_pending(kind,ts):
        nonlocal pending
        event(kind,ts,id=pending["id"]);pending=None
    def close_qty(px,qty,ts,reason):
        nonlocal cash,fees,active
        p=active;side=p["sign"]
        execution=px*(1-side*c["slippage_rate"])
        fee=qty*execution*c["fee_rate"]
        gross=side*qty*(execution-p["entry"])
        cash+=gross-fee;fees+=fee
        p["gross_usdt"]+=gross;p["fees_usdt"]+=fee;p["remaining"]-=qty
        event(reason,ts,id=p["id"],qty_btc=qty,execution=execution,fee_usdt=fee,gross_usdt=gross,remaining_btc=max(0,p["remaining"]))
        if p["remaining"]<=1e-10:
            net=p["gross_usdt"]-p["fees_usdt"]+p["funding_usdt"]
            trades.append({**p,"remaining":0,"exit_ts":ts,"exit_reason":reason,"net_usdt":net,"net_r":net/p["planned_risk_usdt"]})
            active=None
    def fill(raw,ts,known_open):
        nonlocal active,pending,cash,fees
        q=pending;plan=q["plan"];side=q["sign"]
        sizing=size_preview(plan,q["side"],c,cash,raw)
        if sizing["status"]!="ok":
            end_pending(sizing["status"],ts);return False
        entry=sizing["entry"];qty=sizing["qty_btc"];fee=sizing["fee_usdt"]
        stop=plan["stop"];leverage=plan["leverage"]
        cash-=fee;fees+=fee
        allocations=sizing["targets"]
        active={"id":q["id"],"issued_at_ms":q["issued_at_ms"],"expiry_ms":q["expiry_ms"],
                "side":q["side"],"sign":side,"entry":entry,"raw_entry":raw,"entry_ts":ts,
                "initial_stop":stop,"stop":stop,"liquidation_proxy":sizing["liquidation_proxy"],"qty_btc":qty,"remaining":qty,
                "leverage":leverage,"leverage_reason":plan["leverage_reason"],"risk_fraction":plan["risk_fraction"],"risk_reason":plan["risk_reason"],"initial_margin_usdt":sizing["margin_usdt"],"planned_risk_usdt":sizing["risk_usdt"],
                "targets":allocations,"stop_policy":plan["stop_policy"],"gross_usdt":0.0,"fees_usdt":fee,
                "funding_usdt":0.0,"mfe_pct":0.0,"mae_pct":0.0,"best_price":entry,
                "entry_known_at_open":known_open}
        event("fill",ts,id=q["id"],entry=entry,qty_btc=qty,fee_usdt=fee,margin_usdt=active["initial_margin_usdt"],risk_usdt=active["planned_risk_usdt"],leverage=leverage)
        pending=None
        return True
    def accept(rec,ts,open_px):
        nonlocal pending
        r=rec["report"];action=r["paper_action"];ident=ids[rec["issued_at_ms"]]
        target=r.get("paper_reference")
        if action in ("keep","wait"):
            return
        if action=="exit_open":
            if active and active["id"]==target and open_px is not None:
                close_qty(open_px,active["remaining"],ts,"manual_model_exit")
            else:event("exit_not_applied",ts,id=ident,reference=target)
            return
        if action in ("cancel_pending","replace_pending"):
            if not pending or pending["id"]!=target:
                event("pending_reference_mismatch",ts,id=ident,reference=target);return
            end_pending("cancelled_by_new_record",ts)
            if action=="cancel_pending":return
        if active or pending:
            event("blocked_existing_position_or_order",ts,id=ident);return
        if cash<=0:
            event("blocked_nonpositive_equity",ts,id=ident);return
        plan=r["plan"];validate_plan(plan,r["direction"],r["horizon_hours"],c)
        pending={"id":ident,"side":r["direction"],"sign":1 if r["direction"]=="long" else -1,
                 "plan":plan,"issued_at_ms":rec["issued_at_ms"],"expiry_ms":rec["issued_at_ms"]+r["horizon_hours"]*3600000,
                 "touched":False,"confirmed":False,"waited":0}
        event("plan_accepted",ts,id=ident)
    for ts,o,h,l,cl,v in data:
        # Funding settlement at the opening boundary, before new orders.
        if active and ts in rates:
            amount=-active["sign"]*active["remaining"]*o*rates[ts]
            cash+=amount;funding_total+=amount;active["funding_usdt"]+=amount
            event("funding_proxy",ts,id=active["id"],rate=rates[ts],cash_flow_usdt=amount,mark_proxy=o)
        # Standing stop/target orders at the known opening price precede new
        # discretionary actions. Only subsequent within-bar order is unknown.
        if active:
            p=active;s=p["sign"]
            if s*(o-p["liquidation_proxy"])<=0:
                event("liquidation_proxy_gap",ts,id=p["id"],note="last-trade proxy, not venue liquidation")
                close_qty(o,p["remaining"],ts,"liquidation_proxy_exit")
            elif s*(o-p["stop"])<=0:
                close_qty(o,p["remaining"],ts,"stop")
            elif ts>=p["expiry_ms"]:
                close_qty(o,p["remaining"],ts,"time_exit")
            else:
                for t in p["targets"]:
                    if not t["hit"] and s*(o-t["price"])>=0:
                        t["hit"]=True
                        # Do not assume price improvement on a resting target.
                        close_qty(t["price"],min(t["qty_btc"],p["remaining"]),ts,"target")
                        if not active:break
        if pending and ts+STEP>pending["expiry_ms"]:
            end_pending("expired_unfilled",ts)
        while i<len(records) and records[i]["issued_at_ms"]<=ts:
            accept(records[i],ts,o);i+=1
        just_filled=False;known_open=False
        if pending:
            q=pending;p=q["plan"];s=q["sign"];lo,hi=p["entry"];mid=mean((lo,hi));mode=p["trigger"]["type"]
            hs=l<=p["stop"] if s==1 else h>=p["stop"]
            ht=h>=p["t1"] if s==1 else l<=p["t1"]
            inv=p.get("pre_entry_invalidation")
            invalid=inv and (cl>inv["level"] if inv["op"]=="above" else cl<inv["level"])
            if ts+STEP>q["expiry_ms"]:
                end_pending("expired_unfilled",ts)
            elif s*(o-p["stop"])<=0 or s*(o-p["t1"])>=0:
                end_pending("stop_before_fill" if s*(o-p["stop"])<=0 else "target_before_fill",ts)
            elif mode=="next_open" or (mode=="close_confirm" and q["confirmed"]):
                if lo<=o<=hi:
                    just_filled=fill(o,ts,True);known_open=True
                else:end_pending("next_open_outside_zone",ts)
            elif mode=="midpoint_touch" or (mode=="confirm_retest" and q["confirmed"]):
                if l<=mid<=h:
                    if hs or ht or invalid:
                        event("intrabar_entry_order_uncertain",ts,id=q["id"],stop_touched=hs,target_touched=ht,invalidation_touched=bool(invalid))
                    just_filled=fill(mid,ts,False)
                elif hs or ht or invalid:
                    end_pending("stop_before_fill" if hs else "target_before_fill" if ht else "invalidated_before_fill",ts)
                elif mode=="confirm_retest":
                    q["waited"]+=1
                    if q["waited"]>=p["trigger"]["max_wait_bars"]:end_pending("retest_expired",ts)
            elif hs or ht or invalid:
                end_pending("stop_before_fill" if hs else "target_before_fill" if ht else "invalidated_before_fill",ts)
            else:
                zl,zh=p["trigger"]["zone"]
                q["touched"]=q["touched"] or (l<=zh and h>=zl)
                if q["touched"] and s*(cl-p["trigger"]["close_level"])>0:
                    q["confirmed"]=True;event("confirmation",ts+STEP,id=q["id"])
        if active:
            p=active;s=p["sign"];stop=p["stop"]
            # MFE/MAE is approximate from eligible full bars. Intrabar entry
            # bar extremes cannot be assigned to post-fill time.
            if not just_filled or known_open:
                p["mfe_pct"]=max(p["mfe_pct"],s*((h if s==1 else l)/p["entry"]-1)*100)
                p["mae_pct"]=min(p["mae_pct"],s*((l if s==1 else h)/p["entry"]-1)*100)
            hs=l<=stop if s==1 else h>=stop
            hits=[t for t in p["targets"] if not t["hit"] and (h>=t["price"] if s==1 else l<=t["price"])]
            if hs:
                if hits:event("ambiguous_stop_target_stop_first",ts,id=p["id"])
                gap_px=(min(o,stop) if s==1 else max(o,stop)) if not just_filled or known_open else stop
                close_qty(gap_px,p["remaining"],ts,"stop")
            elif just_filled and not known_open and hits:
                event("same_bar_targets_not_credited",ts,id=p["id"])
            else:
                for t in hits:
                    t["hit"]=True
                    close_qty(t["price"],min(t["qty_btc"],p["remaining"]),ts,"target")
                    if not active:break
                if active and any(t["hit"] for t in p["targets"]):
                    policy=p["stop_policy"]["type"]
                    if policy in ("breakeven_after_tp1","trail_after_tp1"):
                        # Fee/slippage-aware break-even on the residual leg.
                        be=p["entry"]*(1+s*c["fee_rate"])/(1-s*c["fee_rate"])/(1-s*c["slippage_rate"])
                        new=max(stop,be) if s==1 else min(stop,be)
                        if policy=="trail_after_tp1":
                            p["best_price"]=max(p["best_price"],cl) if s==1 else min(p["best_price"],cl)
                            tr=p["best_price"]*(1-s*p["stop_policy"]["distance_pct"]/100)
                            new=max(new,tr) if s==1 else min(new,tr)
                        # New stop becomes active on the NEXT complete bar,
                        # never retrospectively on the target-hit candle.
                        if new!=stop:
                            p["stop"]=new;event("stop_updated_next_bar",ts+STEP,id=p["id"],stop=new)
        last_mark=cl
        eq=mark(cl);peak=max(peak,eq);drawdown=max(drawdown,(peak-eq)/peak if peak>0 else 0)
        equity_curve.append([ts+STEP,eq])
    # No execution using a partial/future bar. Recent records are queued.
    queued=[{"id":ids[r["issued_at_ms"]],"issued_at_ms":r["issued_at_ms"],"action":r["report"]["paper_action"]} for r in records[i:]]
    eq=mark(last_mark) if last_mark is not None else cash
    reserved=active["remaining"]*active["entry"]/active["leverage"] if active else 0
    open_pnl=eq-cash
    wins=sum(t["net_usdt"]>0 for t in trades)
    return {"protocol":"paper-v3.0","asof_ms":asof,"config":c,"initial_usdt":c["initial_usdt"],
            "cash_realized_usdt":cash,"equity_usdt":eq,"unrealized_usdt":open_pnl,
            "realized_change_usdt":cash-c["initial_usdt"],"reserved_margin_usdt":reserved,
            "free_cash_proxy_usdt":cash-reserved,"total_fees_usdt":fees,"known_funding_usdt":funding_total,
            "funding_complete":False,"funding_note":"Known settlement rates only, last-trade opening price proxy; missing settlements/mark prices not verified. PnL is conditional on known funding.",
            "max_close_equity_drawdown_pct":100*drawdown,"closed_trades":trades,"wins":wins,
            "active":active,"pending":pending,"queued":queued,"last_closed_price":last_mark,"last_closed_at_ms":data[-1][0]+STEP if data else None,
            "event_counts":dict(Counter(x["type"] for x in events)),"events":events,"equity_curve":equity_curve,
            "note":"Single isolated-style research position; no real orders. Known opening gap orders precede new actions. Unknown intrabar order uses pessimistic convention, not verified fills. Event timestamps denote candle boundaries, not exact exchange fill times. No exact venue mark liquidation, order book, queue or intrabar equity."}


def self_test():
    def rec(ts,action="new_plan",side="long",policy="breakeven_after_tp1",ref=None,leverage=3,risk=.01):
        p={"entry":[99,101],"stop":95,"t1":105,"targets":[{"price":105,"fraction":.5},{"price":110,"fraction":.25},{"price":115,"fraction":.25}],
           "trigger":{"type":"next_open"},"stop_policy":{"type":policy},"leverage":leverage,"leverage_reason":"synthetic fixture","risk_fraction":risk,"risk_reason":"synthetic fixture"}
        return {"schema":3,"instrument":core.INST,"issued_at_ms":ts,"report":{"direction":side,"paper_action":action,"paper_reference":ref,"horizon_hours":1,"plan":p if action in ("new_plan","replace_pending") else None}}
    a=rec(0)
    rows=[[0,100,106,99,105,1],[STEP,105,111,104,110,1],[2*STEP,110,116,109,115,1]]
    x=replay([a],rows,3*STEP)
    assert len(x["closed_trades"])==1 and x["equity_usdt"]>10000 and x["event_counts"]["target"]==3
    assert x["total_fees_usdt"]>0 and not x["funding_complete"]
    y=replay([a],[[0,100,106,94,100,1]],STEP)
    assert y["closed_trades"][0]["exit_reason"]=="stop" and abs(y["closed_trades"][0]["net_r"]+1)<1e-8
    assert y["event_counts"]["ambiguous_stop_target_stop_first"]==1
    z=replay([a],rows[:1],STEP)
    assert z["active"]["remaining"]<z["active"]["qty_btc"] and z["active"]["stop"]>z["active"]["entry"]
    low=replay([rec(0,leverage=1)],rows[:1],STEP)["active"]
    high=replay([rec(0,leverage=5)],rows[:1],STEP)["active"]
    assert low["leverage"]==1 and high["leverage"]==5
    assert abs(low["qty_btc"]-high["qty_btc"])<1e-10
    assert abs(low["initial_margin_usdt"]/high["initial_margin_usdt"]-5)<1e-9
    larger=replay([rec(0,risk=.02)],rows[:1],STEP)["active"]
    assert abs(larger["qty_btc"]/low["qty_btc"]-2)<.001
    assert size_preview(a["report"]["plan"],"long",CONFIG,10000)["status"]=="ok"
    gap=replay([a],[[0,106,107,99,101,1]],STEP)
    assert gap["event_counts"]["target_before_fill"]==1 and not gap["active"]
    try:validate_plan(rec(0,leverage=126)["report"]["plan"],"long",1)
    except ValueError:pass
    else:raise AssertionError("accepted leverage outside cap")
    # 125x is selectable, not guaranteed compatible with every stop.
    for side in ("long","short"):
        r=rec(0,side=side,leverage=125,risk=.01)
        p=r["report"]["plan"];p["entry"]=[100,100]
        p["stop"]=99.9 if side=="long" else 100.1
        p["targets"]=[{"price":101 if side=="long" else 99,"fraction":1.0}]
        p["t1"]=p["targets"][0]["price"]
        p["stop_policy"]={"type":"fixed"}
        validate_plan(p,side,1)
        preview=size_preview(p,side,CONFIG,10000)
        assert preview["status"]=="ok"
        assert preview["risk_usdt"]<=100.000001
        assert preview["margin_usdt"]+preview["fee_usdt"]<=9500.000001
        q=replay([r],[[0,100,100.05,99.95,100,1]],STEP)
        assert q["active"]["leverage"]==125 and q["active"]["qty_btc"]==preview["qty_btc"]
    try:validate_plan(rec(0,leverage=125)["report"]["plan"],"long",1)
    except ValueError:pass
    else:raise AssertionError("accepted wide stop beyond 125x liquidation proxy")
    b=rec(STEP)
    z=replay([a,b],rows[:2],2*STEP)
    assert z["event_counts"]["blocked_existing_position_or_order"]==1
    try:replay([a],rows[1:],3*STEP)
    except ValueError:pass
    else:raise AssertionError("accepted missing candles")
    print("paper v3 self-test passed")
