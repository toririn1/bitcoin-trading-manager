# Agent-native BTC research (prototype)

This additive, standalone experiment does not replace the existing dashboard,
engine_v2, or account integration. Python 3.9+ standard library only. No LLM
API, OAuth, API key, account access, trading, paid service, or persistent server.
An agent with a Python runtime and public network access supplies the reasoning.
No claim that any Dots/Muse runtime has been tested yet.

## Quick start
```sh
python agent_native/btc_cli.py self-test
python agent_native/btc_cli.py snapshot --out btc-snapshot.json
```

Use a fresh filename on every run. Snapshot files and records are local runtime
data: **do not commit them to this public repository**. Snapshot returns exit 2
when essential data is unavailable, writes explicit error fields, and never
substitutes synthetic data. Read the JSON even when the command exits 2.
The public endpoint is OKX BTC-USDT-SWAP (see https://www.okx.com/docs-v5/en/).
Bar alignment is UTC, not local exchange-day boundaries. Indicators use up to
300 candles and a finite-history SMA seed; EMA200 can differ from a longer
warmup. Price structure and gaps are derived only from completed candles.

## Instructions for the agent

1. Run self-test once and snapshot at each research session. Use the ticker
   as an observed price, not an executable quote; check timestamps and errors.
   If ready=false, report the missing inputs and stop rather than invent data.
2. Read the same snapshot in six analytical roles independently of the other
   roles' conclusions, as far as the environment allows. A single agent may
   perform six passes, but do not claim six independently executed models.
   Each role gives long/short/neutral/unavailable and concrete evidence
   referencing the timeframe, values and timestamps. A role with insufficient
   information must remain unavailable or neutral. No forced directional vote.
3. Analyze the roles:
   - ict_smc: confirmed swing breaks, liquidity hypotheses, three-candle FVG,
     candidate retest zones. Distinguish actual prices from inferred liquidity;
     wick touches alone are not confirmed BOS.
   - wyckoff: trading range, relative volume, tests/springs/upthrusts; do not
     assert a phase or institutional accumulation without enough evidence.
   - elliott: propose a plausible count AND alternative or no valid count;
     use actual confirmed pivots, calculate Fibonacci levels, distinguish
     a valid wave count from a plausible one; state invalidation.
   - momentum: RSI14 and MACD histogram, compare RSI at confirmed pivots
     for divergence; distinguish hidden and regular divergence.
   - trend: EMA20/50/200, confirmed higher highs/lows or lower highs/lows,
     price location and multi-timeframe alignment. 5m is timing context only.
   - derivatives: OI and funding snapshots only. Without time-series OI,
     actual trade-stream CVD, liquidations or order book, do not infer them.
     Direction may be unavailable/neutral. Explicitly label source limitations.
4. Synthesize without counting correlated price-derived observations as
   independent evidence. A majority is not a win probability. Explain the
   main and counter scenario and what invalidates the research hypothesis.
   A neutral view is a valid result. Keep M2, gold, DXY, bonds and other
   macro levels out of default directional analysis. If separately requested,
   flag major imminent economic events as risk context, with source/time;
   never invent a calendar.
5. For a directional research hypothesis, give an entry zone, stop and T1
   based on actual structure. Supply a 1–72h horizon; no trade or leverage
   recommendation. The score is an uncalibrated 0–100 research score, not a
   probability. Return neutral when evidence/levels are not sufficient.
6. Save the structured report below locally as btc-report.json, then run:
```sh
python agent_native/btc_cli.py record --snapshot btc-snapshot.json --report btc-report.json --dir local_agent_records
```
   Code validates levels, directions, fields and snapshot freshness and
   calculates gross R:R at the midpoint and both ends. Record contains the
   snapshot, its hash, report, issue timestamp and metrics. Exclusive-create
   prevents overwriting an identical file; hashes are local integrity aids,
   not tamper-proof or independently timestamped evidence. Do not edit
   historical records. If persistence is not available across agent sessions,
   retain the file in an approved private persistent store; otherwise report
   that longitudinal evaluation is unavailable. Never upload to this public repo.

## Report format
Illustrative NEUTRAL schema only, not a market assessment. Replace evidence
with actual snapshot evidence, not this placeholder text.
```json
{
  "direction": "neutral",
  "score": 0,
  "horizon_hours": 24,
  "entry": null,
  "stop": null,
  "t1": null,
  "rationale": "Insufficient evidence",
  "invalidation": "Reassess when more evidence is available",
  "views": {
    "ict_smc": {"direction":"neutral","evidence":["Explain observed structure"]},
    "wyckoff": {"direction":"neutral","evidence":["Explain observed volume"]},
    "elliott": {"direction":"neutral","evidence":["Explain count uncertainty"]},
    "momentum": {"direction":"neutral","evidence":["Explain momentum"]},
    "trend": {"direction":"neutral","evidence":["Explain trend"]},
    "derivatives": {"direction":"unavailable","evidence":["Explain missing history"]}
  }
}
```

## Evaluate later
```sh
python agent_native/btc_cli.py evaluate --record local_agent_records/RECORD_HASH.json
```
Fetches public OKX 5m closed candles in the record's horizon (or accepts
explicit offline candles via --candles and --asof-ms). Research-only midpoint
touch model begins at the next full 5m bar after issue; the initial and final
partial intervals are excluded. A target hit before entry is not a win.
Simultaneous fill+exit and stop+target are ambiguous, not wins. Missing candles
are data_gap, not an assumed outcome. Expired open positions are reported
separately rather than silently counted as winners. No fees, funding,
slippage, spread, actual fills, partial take profits or limit queue modeling.
Do not report a reliable trading win rate from this prototype.

## Remaining work
- Actual end-to-end runtime smoke test against public OKX from each agent host.
- Validate indicator outputs against known reference series; improve warmup.
- OI/funding history and true trade-flow features; no fake CVD or liquidation.
- Per-view independent entry/stop/target plans, evaluation and calibration.
- Incremental persistent collection, aggregate outcomes and cost-aware replay
  (reuse existing engine_v2 after confirming its dependencies in agent host).
- Private persistence and optional scheduled operation, only with user approval.
- No change to main; no order or account interface is added.
