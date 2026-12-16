"""Deterministic Korean report; mandatory full method table and actionable context."""
import json
import btc_v2 as v2
import paper_v3 as paper
import btc_cli as core

ACTIONS={"new_plan":"신규 계획","replace_pending":"기존 미체결 계획 교체","keep":"기존 계획/포지션 유지","wait":"신규 거래 관망","cancel_pending":"미체결 계획 취소","exit_open":"보유 포지션 종료 요청"}
DIR={"long":"▲ 롱","short":"▼ 숏","neutral":"— 횡보 예측","unavailable":"— 판단 유보"}

def p(x):return f"{x:,.1f}"
def signed(x):return f"{x:+,.2f}"
def targets(plan):return " / ".join(f"{p(t['price'])} ({t['fraction']:.1%})" for t in plan["targets"])
def trigger(plan):
    t=plan["trigger"]
    if t["type"]=="next_open":return "다음 완전한 5분봉 시가가 진입존 안이면 진입"
    if t["type"]=="midpoint_touch":return "진입존 중앙값 접촉 시 모의 체결"
    z=t["zone"]
    return f"{p(z[0])}–{p(z[1])} 접촉 및 5분 종가 {p(t['close_level'])} 방향 확인; "+(f"이후 {t['max_wait_bars']}봉 내 중앙값 리테스트" if t["type"]=="confirm_retest" else "다음 봉 시가 진입존 확인")
def rr_text(pl,side,c):
    rr=paper.plan_rr(pl,side,c)
    return f"{rr['net_rr_all_targets']:.2f}" if rr["net_rr_all_targets"] is not None else "—"
def plan_line(v,c):
    pl=v.get("plan")
    if not pl:return "계획 없음 — "+v2.cell(v["no_plan_reason"])
    rr=rr_text(pl,v["direction"],c)
    pol=pl["stop_policy"];pt={"fixed":"SL 고정","breakeven_after_tp1":"TP1 후 비용 고려 본절","trail_after_tp1":"TP1 후 본절 및 추적 SL"}[pol["type"]]
    if pol["type"]=="trail_after_tp1":pt+=f" ({pol['distance_pct']}%)"
    inv=pl.get("pre_entry_invalidation")
    iv=f"; 진입 전 5분 종가 {p(inv['level'])} {'상회' if inv['op']=='above' else '하회'} 폐기" if inv else ""
    return f"레버리지 {pl['leverage']}배 · 목표 위험 {pl['risk_fraction']:.1%} · 진입 {p(pl['entry'][0])}–{p(pl['entry'][1])} | SL {p(pl['stop'])} | TP {targets(pl)} | 순 R:R {rr} (전 목표 도달 가정)\n- 조건: {trigger(pl)}{iv}; {pt} · 레버리지 근거: {v2.cell(pl['leverage_reason'])} · 위험 비중 근거: {v2.cell(pl['risk_reason'])}"
def forecast(exp):
    rng=exp.get("close_range")
    return DIR[exp["direction"]]+(f" / {p(rng[0])}–{p(rng[1])}" if rng else " / 범위 유보")+" · "+exp["reason"]

def render(rec,account=None,score=None,role_accounts=None):
    r=rec["report"];c=rec["account_config"];s=rec["snapshot"];tk=s["derivatives"]["ticker"]
    lines=[f"## BTC / USDT · {v2.stamp(tk['source_ts'])} 수집 · {v2.stamp(rec['issued_at_ms'])} 발행",
           f"**{DIR[r['direction']]} · {p(float(tk['last']))} USDT · {r['score']}/100 (미보정)**",
           f"**모의 계좌 행동: {ACTIONS[r['paper_action']]} · 가설 유효 {r['horizon_hours']}h**",
           plan_line(r,c),f"**무효화:** {r['invalidation']}",f"모의 계좌 행동 근거: {r['paper_action_reason']}",
           "**시간축:** "+" / ".join(f"{k} {DIR[r['timeframe_outlook'][k]['direction']]}" for k in ("1h","4h","24h")),
           "**1시간 전망:** "+forecast(r["next_hour"]),"",
           "| 기법 | 방향/점수 | 레버리지/위험 | 진입 | SL | TP (비중) | 순 R:R |","|---|---|---|---|---|---|---|"]
    if r.get("plan"):
        # A plan is a hypothetical reference, not an additional order.
        capital=account["cash_realized_usdt"] if account else c["initial_usdt"]
        z=paper.size_preview(r["plan"],r["direction"],c,capital)
        if z["status"]=="ok":
            line=(f"중앙값 기준 모의 규모: {z['qty_btc']:.6f} BTC · 명목 {p(z['notional_usdt'])} USDT · "
                  f"필요 증거금 {p(z['margin_usdt'])} · 초기 SL 위험 {p(z['risk_usdt'])} USDT"
                  +(" · 증거금 상한으로 규모 축소" if z["margin_capped"] else ""))
            if account and (account["active"] or account["pending"]):line+=" · 기존 포지션/계획과 별개인 참고치"
            if not account:line+=" · 초기 자본 가정"
            lines.insert(4,line)
        else:lines.insert(4,"모의 규모 산정 불가: "+z["status"])
    for k in core.ROLES:
        x=r["views"][k];pl=x.get("plan")
        cells=[v2.LABELS[k],DIR[x["direction"]]+f" {x['score']}",f"{pl['leverage']}배 / {pl['risk_fraction']:.1%}" if pl else "—",f"{p(pl['entry'][0])}–{p(pl['entry'][1])}" if pl else "—",p(pl["stop"]) if pl else "—",targets(pl) if pl else "—",rr_text(pl,x["direction"],c) if pl else "—"]
        lines.append("| "+" | ".join(v2.cell(a) for a in cells)+" |")
    lines+=["","### 시장 판단",*["- "+x for x in r["evidence"]],"- 반대 시나리오: "+r["counter_scenario"],"- 위험: "+(" / ".join(r["risks"]) or "명시된 위험 없음")]
    for k in ("1h","4h","24h"):lines.append(f"- {k}: {r['timeframe_outlook'][k]['reason']}")
    lag=max(0,(rec["issued_at_ms"]+s.get("clock",{}).get("offset_ms",0)-tk["source_ts"])/1000)
    lines.append(f"- 기준 시세: OKX BTC-USDT-SWAP, 발행 시점 기준 시세 경과 {lag:.0f}초")
    if lag>180:lines.append("- 주의: 발행 시 기준 시세가 3분 이상 오래됨. 현재가와 진입 조건을 다시 확인해야 함.")
    lines+=["","### 기법별 근거와 실행 조건"]
    for k in core.ROLES:
        x=r["views"][k]
        lines += [f"**{v2.LABELS[k]} · {DIR[x['direction']]} {x['score']}**",*["- "+a for a in x["evidence"]],
                  f"- 유효 {x['horizon_hours']}h · 무효화: {x['invalidation']}",
                  "- 1h "+forecast(x["next_hour"]),"- "+plan_line(x,c)]
    lines+=["",f"### {c['initial_usdt']:,.0f} USDT 연구용 모의 계좌",
            f"가정: 거래별 레버리지 선택 (1–{c['max_leverage']:g}배) · 거래별 위험 선택 (상한 {c['max_risk_fraction']:.1%}) · 증거금 상한 {c['max_margin_fraction']:.0%} · 편도 비용 수수료 {c['fee_rate']:.3%}, 슬리피지 {c['slippage_rate']:.3%}"]
    if account:
        lines += [f"평가 {v2.stamp(account['asof_ms'])} · 실현 기준 잔고 {p(account['cash_realized_usdt'])} · 평가자산 {p(account['equity_usdt'])} USDT",
                  f"실현 변화 {signed(account['realized_change_usdt'])} · 미실현 {signed(account['unrealized_usdt'])} · 누적 수수료 {p(account['total_fees_usdt'])} · 확인된 펀딩 {signed(account['known_funding_usdt'])} USDT",
                  f"종료 {len(account['closed_trades'])}건 / 순수익 {account['wins']}건 · 종가 기준 최대 낙폭 {account['max_close_equity_drawdown_pct']:.2f}%"]
        a=account["active"];q=account["pending"]
        if a:
            lines.append(f"보유 {DIR[a['side']]} {a['id'][:12]} · 진입 {p(a['entry'])} · {a['leverage']}배 · 잔여 {a['remaining']:.6f}/{a['qty_btc']:.6f} BTC · SL {p(a['stop'])} · 남은 TP "+(" / ".join(f"{p(t['price'])} ({t['qty_btc']:.6f} BTC)" for t in a["targets"] if not t["hit"]) or "—"))
            lines.append(f"포지션 기실현(비용·확인된 펀딩 포함) {signed(a['gross_usdt']-a['fees_usdt']+a['funding_usdt'])} USDT · 초기 위험 {p(a['planned_risk_usdt'])} USDT · 초기 증거금 {p(a['initial_margin_usdt'])} USDT")
        if q:lines.append(f"미체결 {DIR[q['side']]} {q['id'][:12]} · "+plan_line({"plan":q["plan"],"direction":q["side"]},c))
        if not a and not q:lines.append("기존 보유/대기 없음")
        if account["queued"]:lines.append("다음 완전한 5분봉 평가 대기: "+", ".join(x["id"][:12]+":"+ACTIONS[x["action"]] for x in account["queued"]))
        if account["closed_trades"]:
            t=account["closed_trades"][-1]
            lines.append(f"최근 종료 {t['id'][:12]} · {t['exit_reason']} · {signed(t['net_usdt'])} USDT / {t['net_r']:+.2f}R")
        lines.append("확인된 펀딩만 포함, 미확인 펀딩은 0으로 확정하지 않음. 강제청산은 근사. 실거래 아님.")
    else:lines.append("계좌 평가 미첨부 — 기존 포지션 없음으로 해석하지 않음.")
    review=r.get("reflection")
    if review:
        lines+=["","### 직전 판단 검토",f"이전 기록: {(review.get('previous_record_id') or '첫 V3 기록')[:12]} · {review['disposition']}",
                f"- 유지된 근거: {review['what_worked']}",f"- 틀렸거나 불확실한 근거: {review['what_missed']}",
                f"- 신규 근거: {review['new_evidence']}"]
    if score:
        a=score["all"]["combined"];m=a["matched_persistence"]
        latest=next((x for x in reversed(score["checkpoints"]) if x["status"]=="complete"),None)
        lines+=["","### 자기평가",f"완료 {a['completed']} · 방향 {a['correct']}/{a['scored']} · 판단 유보 {a['abstentions']} · 동일 표본 베이스라인 {m['agent']}/{m['n']} vs {m['baseline']}/{m['n']}",
                f"범위 {a['range']['hits']}/{a['range']['n']} · 평균 폭 {a['range']['mean_width']} · 평가 상태 {score['status_counts']}"]
        if latest:lines.append(f"최근 완료 {latest['record_id'][:12]} ({v2.stamp(latest['issued_at_ms'])}) · 실제 {DIR[latest['actual']]} {latest['change_pct']:+.2f}% · {latest['views']['combined']['grade']}")
        lines+=["","| 기법 | 방향 적중/채점 | 유보 | 단순 기준 |","|---|---:|---:|---:|"]
        for k in core.ROLES:
            x=score["all"][k];b=x["matched_persistence"]
            lines.append(f"| {v2.LABELS[k]} | {x['correct']}/{x['scored']} | {x['abstentions']} | {b['baseline']}/{b['n']} |")
        n=score["nonoverlap"]["combined"];lines.append(f"비중첩 표본: 방향 {n['correct']}/{n['scored']} · 유보 {n['abstentions']} (중첩 표본과 별도)")
        for k,x in score.get("long_horizons",{}).items():
            lines.append(f"{k}: 방향 {x['correct']}/{x['scored']} · 유보 {x['abstentions']} · {x['status_counts']} (중첩 표본)")
        same=a["same_width_price_baseline"];atr=a["matched_atr"]
        lines.append(f"범위 비교: 동일 폭·현재가 중심 {same['hits']}/{same['n']} · ATR 기준 {atr['baseline']['hits']}/{atr['baseline']['n']} vs 분석 {atr['agent']['hits']}/{atr['agent']['n']} (동일 표본)")
    if role_accounts:
        lines+=["","기법별 독립 모의 계좌(실제 거래와 별도, 자동 신규 후보 규칙):"]
        for k in core.ROLES:
            x=role_accounts[k];lines.append(f"- {v2.LABELS[k]}: 평가 {p(x['equity_usdt'])} USDT / 종료 {x['closed_count']}건")
    lines += ["","### 데이터 제한",f"스냅샷 오류: {json.dumps(s.get('errors',{}),ensure_ascii=False)}",
              f"거래소 교차검증 오류: {json.dumps(s.get('cross_venue',{}).get('errors',{}),ensure_ascii=False)}",
              f"추가 연구 데이터 오류: {json.dumps(s.get('research_features',{}).get('errors',{}),ensure_ascii=False)}",
              "연구용. 방향 점수는 승률 아님. 순 R:R은 모든 목표 도달 시 비용 가정 결과로 기대수익률 아님."]
    return "\n".join(lines)
