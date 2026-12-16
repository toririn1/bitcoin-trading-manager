"""Offline V3 acceptance tests. Synthetic prices; no network or real orders."""
import copy
import tempfile
import unittest
from pathlib import Path
import btc_cli as core
import btc_v3 as v3
import paper_v3 as paper
import score_v3 as score
import render_v3 as render
import market_v3 as market

STEP=paper.STEP
T=600*STEP

def make_snapshot(ts):
    frames={}
    history={}
    for tf,(_,step) in core.BARS.items():
        end=(ts//step)*step
        rows=[[end-(300-i)*step,100,101,99,100,10] for i in range(300)]
        frames[tf]=core.features(rows,step,end)
        history[tf]=rows
    return {"instrument":core.INST,"ready":True,"mode":"live","asof_ms":ts,
            "local_asof_ms":ts,"clock":{"offset_ms":0,"round_trip_ms":0},
            "derivatives":{"ticker":{"last":"100","source_ts":ts}},
            "frames":frames,"history":history,"market_profile":market.PROFILE,"errors":{}}

def make_plan():
    return {"entry":[99,101],"stop":95,"t1":105,
            "targets":[{"price":105,"fraction":.5},{"price":110,"fraction":.5}],
            "trigger":{"type":"next_open"},"stop_policy":{"type":"breakeven_after_tp1"},
            "leverage":5,"leverage_reason":"fixture","risk_fraction":.01,"risk_reason":"fixture"}

def record(ts,previous=None,action="new_plan",forecast="long"):
    snap=make_snapshot(ts)
    view={"direction":"long","score":55,"horizon_hours":4,"evidence":["fixture evidence"],
          "invalidation":"fixture invalidation","next_hour":{"direction":forecast,"close_range":[99,106],"reason":"fixture"},
          "plan":make_plan()}
    roles=[v3.freeze(snap,k,copy.deepcopy(view),ts) for k in v3.ROLES]
    combined={**view,"paper_action":action,"paper_action_reason":"fixture",
              "timeframe_outlook":{k:{"direction":forecast,"reason":"fixture"} for k in ("1h","4h","24h")},
              "counter_scenario":"fixture counter","risks":["fixture risk"]}
    if previous:
        combined["reflection"]={"previous_record_id":core.digest(previous),"disposition":"maintain",
                                "what_worked":"fixture","what_missed":"fixture","new_evidence":"fixture"}
    return v3.assemble(snap,roles,combined,ts)

class Acceptance(unittest.TestCase):
    def test_plan_report_and_replay(self):
        r=record(T)
        bars=[[T,100,106,99,105,1],[T+STEP,105,111,104,110,1]]
        e=v3.evaluate([r],bars,T+2*STEP)
        a=e["account"]
        self.assertEqual(len(a["closed_trades"]),1)
        self.assertEqual(a["event_counts"]["target"],2)
        self.assertGreater(a["equity_usdt"],10000)
        self.assertAlmostEqual(a["equity_usdt"]-10000,a["closed_trades"][0]["net_usdt"],places=7)
        self.assertEqual(len(e["role_accounts"]),6)
        out=render.render(r,a,e["scorecard"],e["role_accounts"])
        self.assertIn("5배",out)
        self.assertIn("50.0%",out)
        self.assertIn("모의 규모",out)
        self.assertIn("비중첩 표본",out)
        self.assertIn("4h:",out)
        self.assertIn("24h:",out)
        self.assertIn("fixture counter",out)
        self.assertEqual(sum(line.startswith("| "+v) for line in out.splitlines() for v in render.v2.LABELS.values()),12)

    def test_record_chain_and_tamper(self):
        r=record(T);second=record(T+STEP,r,"keep")
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            path=v3.save(r,root);v3.save(second,root)
            self.assertEqual(v3.load_records(root),[r,second])
            with self.assertRaises(ValueError):v3.save(second,root)
            bad=copy.deepcopy(second);bad["report"]["views"]["trend"]["score"]=1
            with self.assertRaises(ValueError):v3.verify(bad)
            self.assertEqual(path.stem,core.digest(r))

    def test_exact_window_and_abstention(self):
        r=record(T+1000,forecast="unavailable")
        bars=[[T+i*STEP,100,101,99,100,1] for i in range(1,13)]
        due=T+13*STEP
        self.assertEqual(score.checkpoint(r,bars,due-1)["status"],"pending")
        x=score.checkpoint(r,bars,due)
        self.assertEqual(x["status"],"complete")
        self.assertEqual(x["last_bar_close_ms"]-x["first_bar_ms"],3600000)
        self.assertEqual(x["views"]["combined"]["grade"],"abstain")
        self.assertEqual(score.checkpoint(r,bars[:-1],due)["status"],"data_gap")
        y=score.scorecard([r],bars,due)
        self.assertEqual(y["all"]["combined"]["scored"],0)
        self.assertEqual(y["all"]["combined"]["abstentions"],1)

    def test_packet_and_staleness(self):
        r=record(T);snap=r["snapshot"]
        for k in v3.ROLES:
            x=market.packet(snap,k,full=True)
            self.assertEqual(x["snapshot_sha256"],core.digest(snap))
            self.assertEqual(len(x["history"]["5m"]),300)
            self.assertNotIn("views",x)
        with self.assertRaises(ValueError):v3.snapshot_check(snap,T+900001)
        self.assertTrue(v3.ROLES)

if __name__=="__main__":
    unittest.main(verbosity=2)
