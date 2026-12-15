# Agent-native BTC v2 (research / human reference)

Use **btc_v2.py** for new reports. btc_cli.py remains compatible with v1
records and supplies the public data/indicator layer. Existing dashboard,
engine_v2, main, and existing v1 records are not replaced.

Python 3.9+ standard library only. No LLM API, OAuth, paid feed, account access,
orders or server. An agent supplies the reasoning. V1 ran successfully in
the user's Dot (reported 2026-12-15); v2 needs a new runtime smoke test.

## Agent runbook

1. Run:
```sh
python agent_native/btc_v2.py self-test
python agent_native/btc_v2.py snapshot --out btc-snapshot.json
```
Use fresh filenames. Read errors even if exit code 2. If ready=false, stop
and report missing data. Never invent a live quote or fall back to fixtures.
Server clock is sampled using request midpoint; offset and RTT are recorded.
If unavailable, a narrow 2s future tolerance is used and warning recorded.
Ticker max age at fetch is 60s; derivative snapshots 10min. Snapshot age
starts at collection start, and recording must occur within 15 minutes.
If analysis takes longer, refresh data and reassess before recording.

2. For each role, read its separate packet:
```sh
python agent_native/btc_v2.py packet --snapshot btc-snapshot.json --role ict_smc
```
Repeat for wyckoff, elliott, momentum, trend, derivatives. Keep judgments
separate before synthesis. These are distinct input views, not guaranteed
independent model calls; do not exaggerate independence.

- ICT/SMC: confirmed swing breaks, liquidity hypotheses, FVG, retest zones.
  Do not equate wick touch with confirmed BOS.
- Wyckoff: range, relative volume, tests/springs/upthrusts; phase and
  institutional behavior are hypotheses, not observed facts.
- Elliott: plausible count plus alternative, actual pivots and Fibonacci;
  no valid count is acceptable.
- Momentum: RSI/MACD, confirmed pivot divergence, timing vs direction.
- Trend: EMA20/50/200, HH/HL or LH/LL, multi-timeframe alignment.
- Derivatives: same-contract OI history in contracts/BTC/USD, settled
  funding history, long/short account-count ratio. OI coin change is not
  directional by itself, USD OI includes price movement, account ratios
  are not position sizes. Do not invent CVD/actual liquidation history.

Each view returns long/short/neutral/unavailable, score, horizon, evidence,
invalidation and its own plan if independently supportable. Directional
view without a valid plan must give no_plan_reason; never fabricate prices.
Synthesize without double-counting correlated price evidence. Default
directional analysis excludes M2/DXY/bonds/gold. Major upcoming economic
events can be flagged as risk, only after checking a source and time;
no fixed macro-to-BTC direction mapping.

3. Save report locally following schema below. Record then print **compact
report first**:
```sh
python agent_native/btc_v2.py record --snapshot btc-snapshot.json --report btc-report.json
```
Return the generated Korean summary to user without burying it beneath
execution logs. Top: quote/time, overall direction, entry, SL, TP1, R:R,
horizon, condition and invalidation. Next: six-view direction and price table,
brief trigger conditions, risks, counter-scenario. Detailed evidence only
after that or on request:
```sh
python agent_native/btc_v2.py render --record local_agent_records/HASH.json --detail
```
Display data errors that affect a conclusion. Scores are uncalibrated, not
win probabilities. Direction is not a recommendation to enter immediately.

## Report schema 2.0
All JSON prices/scores/costs must be numbers. All seven views (combined +
six roles) have direction, score, horizon_hours (1..72), evidence (nonempty
strings), invalidation (text), plan (object or null). Combined additionally
requires analysis_version="2.0", counter_scenario, risks, views. A directional
view with null plan must provide no_plan_reason. Neutral/unavailable have
null plan. Do not force consensus or trades.

Example structure (synthetic, not current prices):
```json
{
  "analysis_version":"2.0",
  "direction":"short",
  "score":55,
  "horizon_hours":24,
  "evidence":["Example only"],
  "invalidation":"Example invalidation",
  "counter_scenario":"Example counter scenario",
  "risks":["Example only"],
  "plan":{
    "entry":[100,110],
    "stop":120,
    "t1":75,
    "trigger":{"type":"close_confirm","zone":[100,112],"close_level":108},
    "pre_entry_invalidation":{"op":"above","level":115},
    "costs":{"entry_bps":5,"exit_bps":5,"basis":"Hypothetical fee+slippage per side"}
  },
  "views":{
    "ict_smc":{"direction":"neutral","score":0,"horizon_hours":24,"evidence":["Example"],"invalidation":"Reassess","plan":null},
    "wyckoff":{"direction":"neutral","score":0,"horizon_hours":24,"evidence":["Example"],"invalidation":"Reassess","plan":null},
    "elliott":{"direction":"neutral","score":0,"horizon_hours":24,"evidence":["Example"],"invalidation":"Reassess","plan":null},
    "momentum":{"direction":"neutral","score":0,"horizon_hours":24,"evidence":["Example"],"invalidation":"Reassess","plan":null},
    "trend":{"direction":"neutral","score":0,"horizon_hours":24,"evidence":["Example"],"invalidation":"Reassess","plan":null},
    "derivatives":{"direction":"unavailable","score":0,"horizon_hours":24,"evidence":["Example"],"invalidation":"Reassess","plan":null}
  }
}
```

## Trigger and evaluation contract

Supported trigger types:
- midpoint_touch: fixed midpoint price touch (no rejection confirmation).
- close_confirm: after confirmation zone is touched, a completed **5m**
  candle must close strictly above close_level for long or strictly below
  for short. Only enter at the following 5m open if within entry zone;
  otherwise confirmation_entry_missed, no chasing. Touch and confirmation
  can occur in the same candle. Pre-entry stop/target or invalidation ends
  the setup. Optional pre_entry_invalidation uses strict 5m close above/below.
  Text invalidation is additional commentary, not machine-evaluated.
  If a thesis needs 15m close, multi-target, more complex order flow or any
  unsupported trigger, disclose it and don't claim automated verification.

Stop and target bracket full entry range; gross R:R shown uses midpoint,
actual modeled next-open R:R may differ. Cost model optional: estimated fee
and slippage bps on entry/exit notionals, explicit basis. Funding not included;
adjusted R is not actual net return. Never invent venue fees. If unknown use
null costs. Never claim execution occurred.

```sh
python agent_native/btc_v2.py evaluate --record local_agent_records/HASH.json --out local_agent_records/outcome-HASH.json
python agent_native/btc_v2.py summary local_agent_records/outcome-*.json
```
Evaluator retrieves closed 5m history, starts next full bar after issue and
excludes partial last bar. Same-bar ambiguous fills/exits, targets before
fill, no fill, gaps, expiry, invalidation and missing confirmation have
distinct states. Expired open positions remain unresolved R, not wins.
Offline --candles and --asof-ms supported; label offline data honestly.
Direction outcome separately compares first full bar open and last full bar
close at each view's horizon (not execution PnL). Summary counts statuses
and reports resolved-only R, cost-adjusted R and denominators by version/role.
Use latest evaluation per record; duplicates rejected. No auto-reweighting,
no reliable win-rate claim from a small or selected sample. Old v1 records
can still be evaluated under old midpoint-only semantics; not pooled with v2.

## Data details / limits
- BTC-USDT-SWAP, six UTC frames 5m to 1d. Up to roughly 600 closed candles
  via pagination (target >=550); report shorter warmup explicitly. EMA seed
  finite history. Pivot confirmation timestamps retained.
- OKX REST docs: https://www.okx.com/docs-v5/en/ . OI and account ratio
  histories hourly, up to 100 entries, conservative current-hour exclusion;
  funding settled rates up to 40. Missing/stale series reported individually.
  No complete market liquidation feed or trade-stream CVD.
- Role packets reduce input overlap but underlying OHLCV is shared.
- File hashes are local integrity aids, not external proof. Keep original
  records unchanged in private persistent storage; never upload snapshots,
  reports, outcomes or private data to this public repository.
- V2 self-test exists but runtime verification pending. Cost-aware replay is
  partial, funding and full execution semantics still missing. No scheduler,
  no existing observer integration, no live trading or account permissions.

## Low-context recurring operation (brief-v1)

For scheduled analysis, start with the shared factual digest:
```sh
python agent_native/btc_v2.py brief --snapshot btc-snapshot.json
```
This avoids repeating the same OHLCV and pivots across six packets. It retains
all selected confirmed pivots (prices unrounded), unfilled gap candidates,
recent 10 bars per timeframe, rounded indicators, and compact derivative
history with exact available 1/4/24/72h comparisons. Timestamps are UTC ms.
It is intentionally lossy: inspect the full role-specific packet when a
setup requires more context, particularly wave counts or volume structure.
Do not infer unsupported facts from omitted rows.

Set report.input_profile to "brief-v1" when using only the digest,
"brief-v1+full" when escalating to any full packet, or "full" for full input.
Evaluation summaries separate these profiles. Do not claim equivalent
analysis quality without matched tests.

Suggested operation: retain the existing collection schedule; start one
full analytical research pass every 6 hours as an experiment, with additional
user-requested runs. If the host supports inexpensive code-only checks, check
active hypotheses hourly and notify only on meaningful state changes; code
must not reinterpret the market on its own. A closed-bar check is delayed
and is not a live stop-loss or execution alert. Do not start, stop or modify
existing schedules without the user's approval.

Log run timestamp, input profile, bytes read, wall time, available usage
meter before/after, and any separate Work/Codex usage. A meter rounded to
whole percentages cannot measure a single small job precisely. Track
weekly cumulative consumption including unrelated jobs, and disclose the
confounding. Never infer exact token cost from input bytes. Preserve the
existing weekly/monthly research until the user explicitly changes it.

## Cross-venue extension (experimental)

The technical chart and all simulated executions still use OKX BTC-USDT-SWAP.
The default v2 snapshot additionally attempts seven public, unauthenticated
market-data sources: Binance, Bybit, Gate, Bitget, Hyperliquid, Coinbase
and Kraken. No orders or private endpoints. No paid APIs. A failure at an
optional venue must not block OKX analysis or cause a silent substitution.

```sh
python agent_native/btc_v2.py snapshot --out btc-snapshot.json
# Restrict to successful venues or avoid overlap with the existing collector:
python agent_native/btc_v2.py snapshot --out btc-snapshot-next.json --venues gate bitget hyperliquid coinbase kraken
# OKX-only fallback:
python agent_native/btc_v2.py snapshot --out btc-snapshot-okx.json --venues
```

- Binance and Bybit: linear USDT perpetual mark/index, available OI and
  hourly OI change, published funding. Binance funding cadence is inferred
  from past settlements and is not asserted as the current interval.
- Gate: linear contract size multiplied by contract multiplier for BTC OI.
- Bitget: mark/index/last and current funding, with interval; OI deliberately
  omitted pending unit validation.
- Hyperliquid: mark/oracle, BTC OI, hourly funding, receipt-only timestamp.
- Coinbase and Kraken: USD spot last-price references, not perpetual quotes
  or evidence of net spot buying. Kraken ticker is receipt-only.
- OKX and other verified timestamped observations are compared only within
  the same quote currency, market type and price type. No last/mark mixing,
  no USD=USDT assumption, no spot/perpetual median. Receipt-only observations
  are available separately and excluded from strict aggregates.
- BTC OI aggregate is only for covered, timestamped linear perpetuals,
  not global BTC OI. Compare changes per venue; no volume-only weights or
  imputation. Published funding rates with a known interval are expressed
  as simple 8h-equivalents; not realized returns. Do not interpret positive
  OI change alone as evidence of longs or shorts.
- Record failures explicitly. HTTP 401/403/451 means unavailable/restricted;
  429 means rate limited. Respect limits, no proxy or geographic bypass,
  no repeated attempts within the run. After the first host capability
  test use --venues with the supported sources. Recheck restricted sources
  infrequently only when appropriate. At most four venue workers.
- Cross-venue normalized rows and comparisons are included once in brief,
  and in the derivatives full packet; no duplicate technical analyses on
  each venue. Coverage and partial errors appear below the main report.
  The record and outcome include cross_venue_profile for segregated stats.
- Do not infer complete CVD or liquidation data from these endpoints.
  Deribit options, MEXC, long-term local snapshot comparisons, actual
  trade-flow and a unified observer cache remain future work. Existing
  observer jobs and files are unchanged; avoid redundant collection where
  fresh equivalent observations can be reused without changing the source.
- Test adapters on the real agent host before regular scheduling. Unit tests
  cover aggregation, stale data and restriction classification, not live
  network availability. Report actual source availability, packet bytes,
  wall time, rate-limit events and visible quota deltas separately.

## Hourly self-review and forecast continuity (hourly-review-v1)

For a user-approved 1h analysis schedule, do not generate disconnected
reports or rewrite the old forecast. At the start of each run, locate the
previous immutable record, then run:
```sh
python agent_native/hourly_review.py checkpoint --previous local_agent_records/PREVIOUS_HASH.json --out local_agent_records/review-PREVIOUS_HASH-TIME.json
```
Use a fresh output filename and run before issuing the new forecast. This
fetches completed OKX 5m history, records realized open/high/low/close,
percentage move and both excursions from the first full bar after issue
until the 1h cutoff, and evaluates all previously specified plans unchanged.
If less than one hour elapsed, hourly grade is pending. A missing or partial
interval is disclosed. An old 24h directional forecast has progress, not a
1h accuracy grade; the 24h outcome is evaluated separately. Never invent a
historical next-hour expectation or label unfilled price targets trade wins.
If the old hypothesis is still open, do not move its original stop/target.
Any new hypothesis is a separate record, not a real position instruction.

New reports should additionally specify `next_hour` at combined and each
role level where supportable. Example (synthetic):
```json
{"direction":"short","close_range":[95,99],"reason":"Example only"}
```
The neutral band is fixed at ±0.1% on the observed full-bar return. Use
direction unavailable or null close_range when uncertain. A close range
is not an intrahour high/low range. Do not equate a 1h countertrend move
with the success or failure of the 24h thesis. Optional combined
`timeframe_outlook` contains exactly "1h", "4h", "24h", each with
direction and reason. The 1h direction must match next_hour.

Review before synthesis: distinguish accurate direction from realistic
entry, timing, target/stop behavior, invalidation, and reasoning quality.
Identify which original evidence survived, which did not, and what genuinely
new information arrived. Do not rationalize a wrong forecast after the fact,
nor assume a correct forecast proves its causal explanation. If still
unresolved, say so. Keep review compact and do not reread all historical
records each hour. Retain the earlier hypothesis ID on continuation, and
separately record any new candidate; correlated forecasts are not independent
trials. Do not automatically change scores or strategy weights based on one
hour. Weekly review may propose a versioned change, evaluated prospectively.

After recording the current analysis using btc_v2.py record, save a local
reflection JSON:
```json
{"disposition":"maintain","what_worked":"Example","what_missed":"Example","new_evidence":"Example","reason":"Example"}
```
Dispositions: maintain, strengthen, weaken, retire, replace, new.
Then link the records and checkpoint without changing any of them:
```sh
python agent_native/hourly_review.py link --previous PREVIOUS.json --current CURRENT.json --review REVIEW.json --reflection REFLECTION.json --out LINK.json
```
For a continuing chain supply --prior-link PREVIOUS_LINK.json. Without it
the previous record hash starts the group; with it the ID is inherited
for maintain/strengthen/weaken/retire. Keep links and review files in
local_agent_records or other approved private storage, not in public Git.
The new report must clearly identify which plan is active for reference;
the link alone does not cancel, amend or execute any plan. Display a short
line below the main price table: previous forecast outcome, maintained/
weakened/replaced, and the reason. Show detailed reflection only on request.

For the existing code-only tracking hook, normalize v1 and v2 evaluation
status with:
```sh
python agent_native/hourly_review.py status --outcome OUTCOME.json
```
This handles v1 combined.status vs v2 outcomes.*.status. The Dot's actual
hook still needs to adopt this command or equivalent logic.

New optional trigger `confirm_retest`: same zone and directional 5m close
confirmation as close_confirm, then wait at most max_wait_bars (1..12)
subsequent complete 5m bars for the entry midpoint touch. Prior target,
stop or close invalidation cancels the setup; ambiguous same-bar fill/exit
is not counted as a win. Example:
```json
{"type":"confirm_retest","zone":[100,112],"close_level":98,"max_wait_bars":3}
```
This does not change the old close_confirm or midpoint_touch models.
Include distinct trigger type in research comparisons. Existing v1/v2
records remain valid and are not migrated.

This extension provides checkpoints, explicit short-horizon forecasts,
lineage sidecars and status normalization, not automatic model training or
a complete hypothesis-group-adjusted statistical evaluator. Remaining:
cache/incremental collection, Gate/Bitget additional data, full group-aware
statistics, simple-rule baseline tests, and authorized external data intake.

### Hourly scorecard

```sh
python agent_native/hourly_review.py scorecard local_agent_records/review-*.json
```

Complete due 1h checkpoints from earlier records as well as reviewing the
immediately preceding analysis; scheduling jitter may leave the latest
forecast a few minutes short of its 1h cutoff. Do not mark that one complete
early. The scorecard chooses the earliest valid completed observation per
record, rejects conflicting completed paths, and shows counts by role,
close-range coverage, and matched performance against a simple baseline
(repeat the last closed 1h candle's direction with the same neutral band).
This is descriptive, not group-adjusted; no automated weight changes.
