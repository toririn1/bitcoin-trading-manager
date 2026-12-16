# Agent-native BTC V3 — operating contract

Status: research candidate; offline CI is not a live-host validation.
No real orders, account credentials, paid APIs or automatic changes to schedules.
Keep V1/V2 and their records intact. Do not mix V3 records with legacy records.

## Account model

The new combined account starts at 10,000 USDT. Six isolated comparison
accounts use the same starting capital and independent positions; they do
not represent simultaneous trades on the combined account. The comparison
accounts use automatic new-plan admission while idle; the combined account
can explicitly cancel, replace or exit, so these results are not a controlled
comparison of identical management policies.

The agent chooses each plan's integer leverage (1–125), risk_fraction,
entry method, stop, targets and target fractions. Defaults are research
limits, not a trading recommendation: max_risk_fraction=0.05,
max_margin_fraction=0.95, max_leverage=125. The account configuration is
immutable within one experiment. Changing it starts a new record directory.
No fixed leverage, fixed per-trade risk or compulsory number of targets.

Python sizes the position from equity while flat, stop distance, estimated
entry/stop slippage and fees, rounded to an assumed BTC quantity step.
The margin cap can reduce actual risk below the requested risk.
All fills use a 0.05% one-way taker fee and 0.02% adverse price slippage
assumption. Funding includes observed settled rates only, with a candle-open
price proxy. Missing funding is not verified zero. These are deliberately
simplified execution assumptions, not an exchange-account simulation.
125x is a research cap, not an assertion that OKX or another venue supports
it at every position size. The constant maintenance proxy is not a venue
risk-tier model. Stops incompatible with the proxy are rejected; gaps can
exceed planned risk. No precise mark-price liquidation, isolated margin
insurance, queue priority, order-book impact, tiered fees or intra-bar fills.
Do not use the proxy as a real liquidation calculator.

## Data and workflow

Use one fresh snapshot, then six role packets from that same snapshot.
Do not discard full candles: packet --full exposes them when required.
Derived RSI/MACD, ADX, ATR percentile, efficiency, volatility and approximate
volume profile are supporting evidence, not new votes. Flow collection is
opt-in; verify live endpoint schemas, units and timestamp alignment before
quantitative reliance. No private Telegram automation; user-provided data
must be identified by its observation time and limitations.

First verify on the actual agent host:
```sh
python agent_native/btc_v3.py self-test
python agent_native/test_v3_integration.py
python agent_native/btc_v3.py --help
```

Store runtime files only inside a private directory (for example under
local_agent_records/v3/). Create directories beforehand. Records directory
contains only immutable schema-3 forecast JSONs; snapshots, role files,
evaluations and cache belong elsewhere. Never commit runtime files.
Serialize execution: no overlapping writers for records or the market cache.

```sh
python agent_native/btc_v3.py snapshot --out local_agent_records/v3/snapshot-RUN.json --venues gate bitget hyperliquid coinbase kraken
python agent_native/btc_v3.py packet --snapshot local_agent_records/v3/snapshot-RUN.json --role trend --full
```

Optional --live-flow adds two public OKX calls; do not enable regular use
until host validation passes. Drop consistently rate-limited or restricted
venues, do not bypass restrictions. Missing optional sources must not stop
the report. Missing mandatory candle/ticker data blocks issuance.

Before new synthesis, evaluate existing records to the current time:
```sh
python agent_native/btc_v3.py evaluate --dir local_agent_records/v3/records --cache local_agent_records/v3/candles.json --out local_agent_records/v3/evaluation-PRE-RUN.json
```
Skip this only for an empty new experiment. Read compact score/account
state and the immediately preceding forecast; do not give every role the
previous combined conclusion. Use isolated model contexts if actually
available; otherwise record shared-context operation honestly. Frozen role
artifacts enforce order/content preservation, not genuine model isolation.

Each role receives its role packet (roles: ict_smc, wyckoff, elliott,
momentum, trend, derivatives). Generate a view JSON with:
```json
{
  "direction":"long",
  "score":55,
  "horizon_hours":4,
  "evidence":["Synthetic example; replace with observed evidence"],
  "invalidation":"Synthetic example",
  "next_hour":{"direction":"unavailable","close_range":null,"reason":"Insufficient directional evidence"},
  "plan":{
    "entry":[99,101],"stop":95,"t1":105,
    "targets":[{"price":105,"fraction":0.5},{"price":110,"fraction":0.5}],
    "trigger":{"type":"next_open"},
    "stop_policy":{"type":"breakeven_after_tp1"},
    "leverage":3,"leverage_reason":"Synthetic example",
    "risk_fraction":0.01,"risk_reason":"Synthetic example"
  }
}
```
If no plan, use plan:null and explicit no_plan_reason. Directional
forecasts do not require a trade. "unavailable" abstains (give the reason:
uncertainty or missing data); "neutral" explicitly forecasts a small
return, not merely no trade. Never invent prices to fill empty cells.

Supported triggers: next_open, midpoint_touch, close_confirm,
confirm_retest. Confirm-retest requires zone, close_level, max_wait_bars
(1–12); confirmation close is directional and the later midpoint must
be touched. For close_confirm the confirmation level must be inside
entry zone. Targets 1–4, fractions sum to 1, t1 equals first target.
Supported stop policies: fixed, breakeven_after_tp1, trail_after_tp1
(distance_pct required). Trailing changes use completed candle closes
and become effective on the next bar, not retroactively. A sole target
is a full exit, not necessarily a partial exit.

Freeze each role before synthesis:
```sh
python agent_native/btc_v3.py freeze --snapshot SNAPSHOT.json --role trend --view TREND.json --out TREND-FROZEN.json
```
Run for all six distinct roles, using unique paths. Then synthesize the
combined JSON with the same view fields and additionally:
- timeframe_outlook: exactly 1h, 4h, 24h; direction and reason each.
  1h must match next_hour.
- counter_scenario, risks (list of observed risks).
- paper_action, paper_action_reason. Actions: new_plan, replace_pending,
  keep, wait, cancel_pending, exit_open. Reference exact existing record
  hash for replace/cancel/exit. A research plan can exist even if no new
  paper order is appropriate. Do not imply new_plan means already filled.
- reflection after the first record: previous_record_id (exact previous
  hash), disposition (new/maintain/strengthen/weaken/retire/replace),
  what_worked, what_missed, new_evidence. Do not invent or claim causal
  validation from one correct direction.

```sh
python agent_native/btc_v3.py assemble --snapshot SNAPSHOT.json --roles ICT-FROZEN.json WYCKOFF-FROZEN.json ELLIOTT-FROZEN.json MOMENTUM-FROZEN.json TREND-FROZEN.json DERIVATIVES-FROZEN.json --combined COMBINED.json --dir local_agent_records/v3/records
python agent_native/btc_v3.py evaluate --dir local_agent_records/v3/records --cache local_agent_records/v3/candles.json --out local_agent_records/v3/evaluation-POST-RUN.json
python agent_native/btc_v3.py render --record RECORD.json --evaluation local_agent_records/v3/evaluation-POST-RUN.json
```

Deliver the renderer output without deleting the method-specific price
table, trade/no-trade reasons, triggers, stops, target allocations, risk,
opposing scenario, timestamp or existing account state. Put trading
reference first; research/account results lower down. Keep data freshness
visible; if prices changed materially after collection, do not present the
old plan as current without revalidation. Missing evaluation is unknown,
not a flat account.

## Evaluation and rollout

Forecast evaluation uses the first full 5m candle after publication and
exactly 60 minutes thereafter. It can finish up to five minutes after the
nominal 1h mark. The 4h/24h combined outlook uses the same definition.
Fixed neutral bands: 1h +/-0.1%, 4h +/-0.2%, 24h +/-0.5%. These are
research definitions, not empirical calibration. Report abstention and
coverage separately. 30-minute issuance overlaps; non-overlap score is
shown alongside all-window score. Compare identical samples to persistence,
flat and price-centered/ATR range baselines. Do not change old forecasts
or scores. Direction prediction, entry selection, account PnL and reasoning
quality are distinct. Single-position replay handles ambiguous intrabar
events conservatively but cannot recover actual trade ordering.

The evaluator validates the full closed-candle sequence, caches new bars,
and replays seven accounts locally without model calls. It does not yet
maintain incremental replay checkpoints; benchmark full-history growth
before adding that complexity. Weekly review should examine sample coverage,
net USDT and R, drawdown, entry failures, overlapping forecasts, source
health, usage and actual role-context isolation before proposing changes.
No automatic weight tuning from short samples.

Do not replace the active V2 job solely because CI is green. Run a
one-shot V3 host smoke test, including live data, real record creation,
paper evaluation and complete rendered output; check quota and runtime.
If that passes, switch only the BTC analysis job after explicit user
approval, preserving V2 results and unrelated jobs. Do not run both every
30 minutes by default. Existing actual trading account stays untouched.
