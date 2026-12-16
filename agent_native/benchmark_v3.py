"""Offline evaluator benchmark. Synthetic input; no network/model calls."""
import time
import btc_v3 as v3
import paper_v3 as paper
from test_v3_integration import record,T

def main():
    records=[]
    start=time.perf_counter()
    for i in range(336):
        records.append(record(T+i*6*paper.STEP,records[-1] if records else None))
    print(f"benchmark fixture generation: {time.perf_counter()-start:.3f}s")
    for n in (48,336):
        asof=T+n*6*paper.STEP
        bars=[[T+i*paper.STEP,100,101,99,100,1] for i in range(n*6)]
        begin=time.perf_counter()
        e=v3.evaluate(records[:n],bars,asof)
        elapsed=time.perf_counter()-begin
        assert len(e["record_ids"])==n and len(e["role_accounts"])==6
        print(f"V3 benchmark: records={n}, bars={len(bars)}, accounts=7, evaluate_seconds={elapsed:.3f}",flush=True)

if __name__=="__main__":
    main()
