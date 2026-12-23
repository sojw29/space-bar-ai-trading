# Paper room integration and release checks

**Current decision: BLOCKED for unattended paper operation.** This integration
runs a deterministic research simulation. All releases in this plan remain
paper-only. Order submission, account credentials and paid inference are
outside the integration.

## Run the research screen

From the repository root, use Python 3.11 or newer.

```sh
python -m agents.paper_room_research path/to/btc.csv > research.json
python -m unittest discover -s tests -p 'test_paper_room*.py'
```

Supply 300–10,000 contiguous, completed BTCUSDT five-minute bars with the
V244 header `timestamp_ms,open,high,low,close,volume`. Timestamps are UTC bar
opens in milliseconds. Volume must be BTC. The CSV does not attest to symbol
or venue. Record the provider, acquisition time and original response hashes
outside the report. The report identifies the parsed values by SHA-256.

A valid report exits 2 for a blocked screen or 0 for further review. Invalid
data produces an error and no report. No outcome authorizes trading. The
continuous book and each of three chronological segments start flat with
10,000 simulated USDT. Adjacent segments reuse only the preceding 54 bars
for indicators. No parameters are selected on the evaluated segments.

## Causal sequence and assumptions

1. V26 evaluates each 55-bar window ending at a completed candle. The six
   role votes, reasons, raw consensus and risk veto remain inspectable.
   QUANT abstains. The second check requires ORBIT volume confirmation to
   open, because the other three directional votes all use price.
2. A confirmed long targets 10% of marked equity. Shorts only close a long.
   No pyramiding or reversal on the exit bar is allowed. Pending actions
   can first fill at the following bar's open. The final action remains
   pending. V150 now also uses the prior closed volume as a proxy for
   capacity. This changes historical replay results where bar volumes vary.
3. V145 caps participation at 1% of that volume and charges 2 bps full
   spread, 3 bps slippage and 5.5 bps fee per side. Stress doubles all
   three costs. Reject an entry costing over 20% of marked equity after
   an opening gap. Retry capacity-blocked exits on the next bar.
4. A 0.6% close stop, 1.8% take threshold, 12-bar limit, opposite consensus
   or volatility veto requests an exit. A 2% UTC day loss blocks entries
   through the day. A 5% peak drawdown latches for the run. Stops cannot
   guarantee prices. The model omits funding, depth, latency and intrabar
   paths. Equity includes entry fees and marks open positions to the last
   close without booking a fictional exit.
5. Block on any segment/scenario or continuous run with fewer than 30 closed
   trades, nonpositive realized or marked results, rejected fills, residual
   exposure or a drawdown halt. These are initial engineering thresholds.
   Passing only permits review. Reusing these bars for design makes them
   development data.

## Initial development sample

Public Bybit linear BTCUSDT five-minute kline responses, 2026-11-29 06:50
through 2026-12-20 02:40 UTC by candle open. Excluded the still-open candle
at collection. The 5,999 parsed rows have digest
`ad0322669d807b5d565926797fa950cc9936de0def7ea0f2e00f46e0daf7f44e`.
These results describe the captured inputs only.

| Segment | Closed trades, base | Base marked return | Double-cost marked return |
| --- | ---: | ---: | ---: |
| 1 | 46 | −1.181% | −2.041% |
| 2 | 48 | −0.872% | −1.762% |
| 3 | 38 | −1.004% | −1.610% |

The continuous run closed 133 trades, realized −304.10 USDT after fees
and had 3.069% maximum marked drawdown. Segment 2 retained open exposure.
The segmented books reset at boundaries so their counts need not sum to
the continuous book. All three segments lost money under both cost scenarios.

## Explain realized returns

The research and walk-forward reports include separate `*_diagnostics`
objects for each book and cost scenario. They use V107 defaults and the
full preceding history for the descriptive EMA series. A trade takes its
label from the candle that triggered the entry, before the fill candle.
These labels never enter training, votes, execution or the release screen.

Gross P&L uses the difference between simulated exit and entry reference
opens times the actual quantity. It holds sizes and decisions fixed. It
does not describe a rerun with costs disabled. Each round trip must match
net realized P&L after both legs' fees, half spreads and slippage. Rejected
attempts are excluded. An open entry's fee is reported separately and
reconciled against total fees without counting a closed trade.

Continuous development sample, in USDT with rounding for display.

| Entry signal | Trades | Gross | Fees | Spread | Slippage | Net | Gross wins lost to costs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Uptrend | 35 | −46.30 | 37.93 | 6.90 | 20.69 | −111.82 | 5 |
| Downtrend | 10 | 40.92 | 10.91 | 1.98 | 5.95 | 22.08 | 0 |
| Sideways | 81 | −21.19 | 87.72 | 15.95 | 47.85 | −172.70 | 17 |
| High volatility | 7 | −28.55 | 7.59 | 1.38 | 4.14 | −41.66 | 0 |
| All | 133 | −55.12 | 144.15 | 26.21 | 78.62 | −304.10 | 22 |

The passive comparator holds a single 10% long and leaves the rest in
cash. It sizes at the first decision close, buys at the next open and
sells at the scheduled final open using the same V145 capacity, entry cap
and scenario costs. It has no tactical exits or risk stops. Excess return
is unavailable if either reference fill fails or the active book ends
with exposure. This is a constant initial allocation comparison, with
different time in market and no adjustment for risk.

The continuous book returned −3.041% versus −2.057% passive. In the
October walk-forward check the rules lagged passive by 1.044, 0.734 and
0.123 percentage points in the three base windows. Model review abstained
throughout. Ten downtrend trades in the development sample cannot justify
selecting a regime. Both datasets have now been inspected.

### Reconcile cash and execution costs

The private ledger shows an expandable USDT breakdown. The four delayed
books also report total costs and the split between realized and unrealized
P&L. These are cumulative figures for each book. Spread and slippage are
already in the fill price. Fees are already in cash. Do not subtract the
displayed total again. Rejected intents cannot produce realized P&L or
costs. Only actual simulated fills count.

The audit prices each leg from the reference open and the original
intent, checks spread and slippage separately and balances cash after
fees. While a long is open, its unrealized result is marked equity less
the last flat cash balance, including costs already paid. A full exit
must report the change in cash from the previous flat balance. Each
rule-book summary and the final summary of each delayed scenario must
match the independent cash, fee, trade count, rejection, exposure, return,
drawdown and halt checks. A disagreement blocks that report. An invalid
optional delayed comparison also withholds its journal view. The rule
ledger retains its own independent checks.

For an accounting regression we replayed each previously inspected file
as **one continuous rule book**, starting flat with 10,000 USDT. This
uses every bar after the 54-bar warm-up. Results differ from the shorter
evaluation windows and reset books in the registered experiments.

| Input bars | Cost scenario | Closed trades | Total costs (USDT) | Realized P&L (USDT) |
| --- | --- | ---: | ---: | ---: |
| September, 8,064 | Base | 138 | 258.0455 | −310.3498 |
| September, 8,064 | Double | 125 | 462.6458 | −501.5850 |
| October, 8,928 | Base | 147 | 274.5939 | −328.4941 |
| October, 8,928 | Double | 118 | 437.4675 | −501.8146 |
| Development, 5,999 | Base | 133 | 248.9786 | −304.0996 |
| Development, 5,999 | Double | 126 | 466.7123 | −500.0202 |

All six ended flat. The 45,658 bar checks and 787 round trips across
scenarios reconciled against the existing execution attribution totals.
All six books lost money. These repeated histories supply accounting
evidence only. They do not contribute independent strategy trials.

## Release evidence still required

| Area | Acceptance evidence for paper operation | Current gap |
| --- | --- | --- |
| Trader isolation and meeting | Independent inputs and attributable statements, recorded cross-review, reproducible final decision, veto survives a failed or missing participant | V26 rules and separate local classifier review tested. The model experiment remains blocked. |
| Market and news | Completed bars with source, UTC and freshness checks. Reject stale, duplicate and conflicting observations. Show collection failures and prevent news backdating. | Public RSS fallback, revision tracking, replay and outage tests available. Sustained feed health pending. |
| Strategy | Freeze configuration and data cutoff before a new evaluation. Require positive net results and adequate activity under base and doubled costs on disjoint unseen data, with benchmark and regime checks. | Initial screen blocked. No independent test set certified. |
| Risk and recovery | Zero broker writes, bounded exposure, daily and lifetime stops. Replay after interrupted writes and duplicate delivery must match uninterrupted state. | Local restart, rollback and recovery tested. Sustained reconciliation pending. |
| Operator view | Desktop and mobile show the same decision ID, source age, veto, pending actions and ledger as the engine. Stale views and unauthorized access must fail closed. | Three widths and loopback SSH reconnection tested. Physical device and cross-host recovery pending. |
| Sustained run | At least 24 hours of supervised paper-only collection with a reconciliation report, no unexplained gaps, duplicate fills or safety violations, plus full regression and recovery tests. | Live receipt checks, restart verification and offline archive replay tested. Continuous field evidence pending. |

## Cross-check a second local venue

Run two separate public shadow observers using the setup below. To
compare completed BTCUSDT perpetual candles, provide the other venue's
database and full poll log. Keep both sessions private.

```sh
python -m agents.paper_room_monitor ../bybit.sqlite --poll-log ../bybit.jsonl \
  --reference ../okx.sqlite ../okx.jsonl
```

The optional comparison appears below the price and under
`readiness.venue_comparison` in the API. Add `--check` for the same
comparison in the CLI report. The monitor reads both local histories.
It never requests market data, replaces a missing candle with a different
venue's price or changes trading decisions or the primary release checks.

- Compare the latest close only when both independently audited books
  have a direct receipt at the same open timestamp and both latest polls
  succeeded. The signed difference in basis points is
  `10000 * (primary close / reference close − 1)`. Reversing venues
  changes the denominator. This compares five-minute closing prices and
  does not measure an executable spread.
- Count matching timestamps over the common history up to 288 five-minute
  slots. Start at the later first observation or the beginning of that
  rolling window. Exclude a slot if either venue lacks a direct receipt.
  Report the largest absolute closing difference and disagreements between
  the two rule verdicts after volume review. These verdicts precede the
  separate model panel and any portfolio constraints.
- `DIFFERENT_BARS`, `REFERENCE_FAILED`, `UNVERIFIED` and `PRIMARY_STALE`
  withhold price differences. The monitor hides comparisons when its
  local age limit expires. A failed reference leaves the primary book
  available. A second copy of the same venue cannot act as a reference.
  The HTTP server retains a separate reference history checkpoint in
  memory, including failed polls. To carry this history across a restart,
  save the separate reference checkpoint described below.

At the 2026-12-20 06:05 UTC candle, 32 direct timestamps overlapped
and all 32 rule verdicts agreed. With Bybit as primary and OKX as
reference, the last difference was −0.6659 bp and the largest absolute
difference was 1.5079 bp. A separate decimal calculation using the
stored bars and direct observation timestamps reproduced both directions.
The sample does not establish long-term feed reliability or profitability.

### Compare what the two collectors received

Expand the venue comparison and look for **뉴스 수집 비교**. The
`news_overlap` section uses the same directly observed pairs as the
price comparison. It excludes backfilled bars and retains at most
288 slots. A retry can change the live poll status while the comparison
still uses the article list and source states committed for that bar.

- `both_covered` counts pairs where each collector had at least one
  source marked OK. The two sources can differ. `both_backup_only`
  counts pairs where the backup was the sole OK source on both sides.
  `different_healthy_sources` compares sets of OK sources.
- `matching_lists`, `different_lists` and `both_empty` partition the
  paired bars. Two empty lists do not count as a match. Valid titles
  from a partial feed count toward list comparisons even if the
  source did not qualify as OK.
- Match the source, canonical article ID and stored title. Ignore item
  order, publication claims and the collectors' individual receipt
  times within the slot. `different_btc_lists` repeats the comparison
  for titles with an explicit BTC mention. `last_difference_ms` is the
  open timestamp of the last bar with different lists, or null.
- For the latest pair, a shared ID with different titles counts once
  under `different_titles`. IDs found on only one side count under
  `primary_only` or `reference_only`. Matching BTC titles are a subset
  of matching articles. The comparison sends counts and the last
  difference timestamp. The reference titles and IDs stay local.

Through the 09:20 UTC opening candle on 2026-12-20, 71 direct pairs
had 43 matching lists, 28 different lists and no jointly empty lists.
Both collectors had at least one OK source on 69 pairs. On five of
those pairs both relied solely on the same backup. At the final
pair, two articles matched, each side had three additional articles,
and the Bybit and OKX collectors saw zero and two BTC titles respectively.
Reading both poll logs and both SQLite histories independently reproduced
the counts in either direction.

Both observers request the same public feeds. Overlap cannot establish
independent corroboration, and differences alone cannot identify a
faulty collector. No comparison changes the news coverage clock, the
traders' votes or the release checks.

### Inspect the rule disagreements in a paired day

Expand the venue comparison under the price. It initially follows the
latest disagreement. With multiple disagreements, select an earlier
UTC candle opening time to inspect that pair. The selection survives
refresh while the candle remains in the comparison. The latest option
follows new disagreements. A stale or unavailable comparison clears the
table. The chart button selects the matching direct primary candle
while it remains among the latest 48 bars.

The paired API keeps the latest detail in
`readiness.venue_comparison.last_disagreement` and earlier details in
`earlier_disagreements`, oldest first. With no differences the values
are null and an empty list. Together they cover at most 288 direct
pairs. Gaps and backfilled observations do not count as direct pairs.
Each side retains its own validated price history for indicators.

For the selected candle, the table compares both closes, reviewed
verdicts, vote counts, vetoes and volume ratios. Each ratio uses the
venue's own preceding 20 bars and can be unavailable. Individual rows
show only differing directional votes. The `indicators` object adds
the evidence for those differences at the time of the signal.

| Input | Compared evidence |
| --- | --- |
| ATLAS | 20- and 50-close averages including this candle |
| ORBIT | Opening price alongside the close and volume ratio |
| ECHO | Maximum high and minimum low over the preceding 20 candles |
| PULSE | Percentage change from five closes earlier |
| APEX | Recorded 20-return root mean square volatility as a percentage when vetoes differ |

The original votes use unrounded inputs. Rounded figures in the table
can coincide near a threshold. APEX can change a verdict with identical
directional votes. QUANT always abstains in this rule book.

#### Read the two directional recounts

`minimum_changes.to_reference` starts with the primary meeting and
substitutes selected reference votes or the APEX flag. The reverse
recount uses `to_primary`. Each returns every smallest group that gives
the other reviewed verdict, including ties. Within a group all listed
inputs change together. Groups are alternatives. The recount uses the
same consensus, veto and LONG volume confirmation checks as the rule
audit. It never changes an actual ballot or veto, runs a learned model,
replays a hypothetical order or identifies a cause in the market.

For example, from four LONG votes to four abstentions with no veto,
switching ORBIT alone removes volume confirmation. In reverse, matching
the LONG verdict requires ORBIT plus any two other directional voters.
The results can differ in each direction.

In a later field check, 58 direct pairs through the 08:15 UTC candle
on 2026-12-20 included one disagreement. On the 07:45 UTC candle
ATLAS and PULSE voted long on both venues. Bybit volume was 0.9360
times its previous average and ORBIT waited. OKX volume was 1.7323
times its average on a rising candle and ORBIT voted long. The latter
met the 1.3 volume threshold and brought the OKX count to three long
votes. The Bybit rule book waited. The separately recorded learned
reviews both waited. This comparison does not assess profitability.

The 10:05 UTC candle on the same date showed a second case. ATLAS and
ORBIT voted SHORT at both venues. The five-bar move was −0.3075% at
Bybit and −0.2970% at OKX. Only the former was below −0.3%. Exchanging
PULSE alone reproduced the other verdict in both directions. The two
original verdicts were SHORT and WAIT. A SHORT verdict cannot open a
short position in this long-only paper book.

### Compare two recorded model panels

Add `--reference-panel JOURNAL TRAINING_CSV` to the venue check. Use the
training history from each journal's own run. The refit policy applies
to both models. Omit `--check` to open the loopback monitor.

```sh
python -m agents.paper_room_monitor ../primary.sqlite --check \
  --poll-log ../primary.jsonl --training-btc ../primary.csv \
  --vote-journal ../primary-votes.sqlite \
  --reference ../other.sqlite ../other.jsonl \
  --reference-panel ../other-votes.sqlite ../other.csv \
  --daily-refit --isolate-traders
```

In this mode a successful comparison exports a full `sb1`
`reference_checkpoint` in the CLI report. Keep it separately from the
primary checkpoint. On restart add `--expect-checkpoint "$PIN"` and
`--expect-reference-checkpoint "$PEER_PIN"`. A market-only `ref1` pin
cannot verify a journal. The server retains the last verified vote
prefix for each side, including through a failed read.

Open **저장된 모델 판단 비교** or inspect
`readiness.venue_comparison.recorded_panels`. Each journal is replayed
against its own inputs. Only signals from shared direct observations
in the rolling 24-hour window count. The monitor groups them by records
on both sides, primary only, reference only or neither. It never fills
missing forecasts. An unpaired market hides the comparison. Failed
journal verification withholds model results and the new reference
pin while leaving the market comparison available.

* `different_decisions` counts differing model verdicts among signals
  recorded on both sides. `different_votes` counts differing individual
  ballots. A change in confidence alone affects neither count.
* `probability_gaps` reports each trader's largest absolute probability
  difference in percentage points across LONG, SHORT and WAIT, with the
  signal time and number of pairs with probabilities. Equal maxima use
  the earliest signal and then class order. A missing maximum means no
  comparable probabilities.
* Select a rule disagreement to see the original model votes, reasons,
  probabilities and issue times for that signal. An absent journal entry
  is identified separately from a WAIT vote.

A frozen sample through 14:10 UTC on 2026-12-20 had 129 direct pairs.
119 had both forecasts, seven had Bybit only and three had neither.
All 119 model verdicts matched, though ORBIT's SHORT probability
differed by up to 2.37 percentage points. This comparison measures
agreement only. It has no effect on orders, risk checks or release gates.

### Check continuous recording on both venues

Use the same two journals and poll logs as above. Read **공통 연속 기록**
in the private venue comparison or inspect
`readiness.venue_comparison.recorded_panels.shared_day` with `--check`.
The rolling price comparison keeps at most 288 pairs. Even 288 consecutive
five-minute records span just 23 hours and 55 minutes between bar opens.
The following check uses the full audited histories.

- Align the latest directly observed bar on both venues. For each side,
  count the current uninterrupted market and usable-news runs and work
  backward through consecutive verified forecasts. The six counts share
  the same end bar. Their minimum is `bars`. A failed poll or backfill
  restarts market and news coverage. A same-bar retry without a usable
  feed can reset news alone. An absent forecast ends the backward scan.
- A fresh observer can be one bar ahead of either journal. Show which
  venue lacks the current forecast with `latest_recorded`. In that case
  report the suffix ending one bar earlier and withhold `covered`.
  A newly broken feed still resets its run. Never skip a second missing
  bar or borrow an earlier record. Missing or unverified journals, stale
  books and different latest bars suppress this measurement.
- The later forecast issuance on the first common bar starts the shared
  interval. The earlier direct observation on the last common bar ends
  it. Each forecast follows its own market and news observation. Floor
  the overlap to whole seconds and use zero for a single bar or no
  overlap. Duplicate polls, file modification times and time spent
  looking at the page cannot extend the interval.
- `covered` requires current forecasts on both sides, at least 289 bars
  and 86,400 common seconds. A recorded abstention counts as a meeting.
  `complete_probability_bars` separately counts bars with all three
  probability vectors on both sides. A missing estimate on either side
  excludes a bar from that count once.

This optional diagnostic covers recording continuity only. The primary
checks for supervision, model results, strategy and operational readiness
remain separate. No coverage result enables an order.

Through the 18:00 UTC poll on 2026-12-20, the rolling view contained
174 common observations and 164 pairs of forecasts. The uninterrupted
run was 61 bars following a Bybit poll failure. The later first issuance
was 13:01:00.131016 UTC and the earlier last observation was
18:00:16.107018 UTC, giving 17,955 common seconds. All 61 bars had
complete probability vectors. Rebuilding the intersection from the
two raw poll logs and journal copies reproduced the counts and duration
in either venue order.

Synthetic paired replays with a five-second delay from each receipt
to its forecast illustrate the boundary. Reversing the venues and
replaying from saved checkpoints with isolated traders gave identical
results. The strategy screen stayed blocked throughout.

| Consecutive records per venue | Rolling price pairs | Shared seconds | Day covered |
| ---: | ---: | ---: | --- |
| 288 | 288 | 86,095 | No |
| 289 | 288 | 86,395 | No |
| 290 | 288 | 86,695 | Yes |

### Compare the two paper portfolios

Expand the venue comparison and read **모의 보유 비교**. The two
independently replayed rule books may start at different times. At each
paired close, the current position includes any simulated fill at the
open. An entry or exit marked as pending can first fill at the next
open and can still be rejected. The panel never submits an order.

`readiness.venue_comparison.paper_positions` uses the same direct pairs
as the price comparison. The four counts `both_flat`, `both_long`,
`primary_only` and `reference_only` sum to `paired_bars`. A backfilled
candle can affect a book's replay but cannot add a comparison slot.
`different_intents` counts differing next sides (buy, sell or none).
`different_intents_on_agreement` counts the subset where the two rule
verdicts agreed. The same side with a different size or reason counts
as agreement on the next action. No quantities leave the reference book.

`latest` shows both books at the newest paired close. The separate
`last_intent_difference` includes the bar open, verdict, position flag,
next side and reason on each venue. It is null when the next sides always
matched. The chart button selects the primary candle if still visible.
A stale or unpaired view clears these details. Neither the learned panel
nor the delayed execution experiment contributes to these fields.

On 2026-12-20 from 03:30 through 11:40 UTC by bar open, 99 direct pairs
included 67 with both books flat, 18 with both long and 14 with only
OKX long. The verdicts differed twice. Four next actions differed,
including two on matching verdicts. Summing the stored simulated fills
and checking each pending side reproduced the counts in both directions.

- Following the 07:45 volume disagreement, only OKX held BTC from
  07:50 through 08:45. At 08:45 both verdicts were WAIT. The OKX book
  requested a time exit, filled at 08:50.
- At 10:05 the five-bar returns were −30.7475 bp on Bybit and −29.6964 bp
  on OKX. PULSE voted short only on Bybit. Bybit's opposing consensus
  triggered an exit at 10:10. At 10:15 both verdicts were SHORT. Bybit
  was already flat and OKX requested a stop exit, filled at 10:20.

These diagnostics describe how the recorded paths differed. They
cannot establish an advantage for either venue or isolate an effect
of venue choice from differences in prices, volumes and prior positions.

### Verify a reference after restarting the monitor

Use the local `--check` command before shutdown and retain the
`reference_checkpoint` field privately, separately from the databases.
It covers the reference observation digests and exact poll lines, including
errors and retries. No forecast journal is required for this check.
The primary session's `checkpoint` still includes its own forecast journal.
The two values have distinct formats and neither is sent to the browser.

```sh
umask 077
python -m agents.paper_room_monitor ../bybit.sqlite --poll-log ../bybit.jsonl \
  --reference ../okx.sqlite ../okx.jsonl --check
# On restart, use the saved reference_checkpoint as REF_PIN.
python -m agents.paper_room_monitor ../bybit.sqlite --poll-log ../bybit.jsonl \
  --reference ../okx.sqlite ../okx.jsonl --expect-reference-checkpoint "$REF_PIN"
```

To update the saved value, repeat the second command with `--check`.
Check `venue_comparison.status` separately from the primary readiness
exit code. A reconciled failed poll, mismatched bar or stale primary
can still yield a reference checkpoint. A changed or shortened history
returns `UNVERIFIED` without prices or a replacement checkpoint. Keep
the last trusted value until the full history is restored. The primary
report remains available. An invalid checkpoint format stops startup.

A restart without the saved value begins a fresh comparison. The check
protects only the retained prefix. Changes after the last saved check
or replacement of both the checkpoint and the files are outside its
scope. A verified history cannot establish current price agreement.

## Public shadow observer

The observer uses the V225 read-only market transport and V128 headline
classification. It works independently of publication workflows. Store the
database and poll logs outside the repository and outside any web directory.

```sh
python -m agents.paper_room_observer ../room.sqlite --provider bybit --public
python -m agents.paper_room_audit ../room.sqlite
```

Choose `okx` for a separate OKX database. The CLI requires explicit public
access and does one poll by default. For a bounded observation run add
`--polls 289` and capture stdout as private JSON Lines. Subsequent polls
target 15 seconds after a new five-minute boundary. Market failures emit an
error record without a stale snapshot, and a failed poll makes the process
exit nonzero after the last attempt. A service interruption can shorten the run.
For an existing book with a complete log, use the checked resume command below. There is no order transport.

The next scheduled read follows the last logged attempt, including a
failure. If persisting a 12:00 UTC poll takes until 12:05:02, the next
poll remains due at 12:05:15. At 12:05:20 it can run immediately. If
a request itself fails at 12:05:02, that failure already counts as an
attempt in the 12:05 slot. The next regular poll is due at 12:10:15.
This also applies to the checked resume command. A suspension can skip
whole slots. The collector never sends a burst of requests to make up
for them. It realigns once if it wakes before a later slot's offset
and stops on a second such suspension or an early clock reading.

After a Bybit or OKX rate limit or HTTP 429, the next scheduled read
waits at least 300 seconds from the failure receipt. For example, a
limit received at 12:00:17.250 UTC postpones the 12:05:15 request until
12:05:17.250. A later HTTP 429 or 503 `Retry-After` deadline also applies.
Both HTTP dates and delay seconds are supported. If a deadline crosses
slots, the next eligible slot still starts at the usual 15-second offset
or the deadline, whichever is later. Skipped slots consume backfill
capacity. They do not generate poll attempts, forecasts or supervision
receipts. A successful retry cannot erase a prior failure.

A verified resume or supervised session recovers the delay from the
latest pending failure, including a restored outbox record. Only an
additional HTTP wait uses the optional `retry_after_seconds` field.
It is a positive integer (greater than 300 for HTTP 429) or null for a
numeric hint exceeding twelve significant digits. No raw headers are
recorded. Readers reject new attempts before an explicit deadline.
Legacy failure rows remain readable. Older readers with a strict
four-field failure schema cannot read the extended rows. Upgrade readers
and writers together. A fresh standalone observer has no prior poll log.

A remaining delay longer than the 24-hour observation horizon stops
the writer with `POLL_RETRY_DEFERRED` before the next request. Resume
a finite delay when it is within that horizon. A null delay suspends
this log indefinitely. The monitor can still audit the data and show
storage limits. Do not edit the receipt to shorten the delay.

Use `--retry-once` to allow a single extra attempt after at least ten seconds for a
late candle, temporary source failure, timeout, connection failure or HTTP
408/500/502/503/504 response. The retry can only start inside the original
five-minute interval, with the same provider. It cannot bypass an identity
check, candle conflict, rate limit, credential requirement or failed ledger
verification. A request can still finish after the interval. The ordinary
freshness checks remain in effect.

The observer rechecks the scheduled UTC slot at the market cutoff,
after any file checks or pause between waking and dispatch. If a
retry misses its slot, only the original failed request appears in
the log. The next scheduled poll keeps its own slot and capacity.
A missed initial request raises `MISSED_POLL_SLOT` before transport.
A backward clock step during dispatch raises `CLOCK_ROLLBACK`. A
failed clock read at the cutoff raises `POLL_CLOCK_UNAVAILABLE`.
These local scheduling errors leave the poll log untouched. Inspect
the last committed poll before resuming. A supervised writer that
misses its check cannot fill it later.

For example, a timeout at 12:00:10 UTC permits a retry at 12:00:20.
If execution resumes at 12:05:00 just before the retry reads its cutoff,
the observer skips the retry. With another poll scheduled it waits until
12:05:15. The audit counts a successful recovery then as `LATER_SLOT`.
A request already dispatched at 12:04:59.999999 that returns across
the boundary still counts as an attempt and its result must pass the
existing response deadline checks.

In an offline test on private copies of both venues, a simulated
timeout at 18:05:15 UTC was followed by a pause before retry dispatch.
The next market read occurred at 18:10:15. Each session kept one
failed poll, one missed supervision slot and one extra backfilled bar.
With the same historical prices, both final account summaries and
decision IDs matched their uninterrupted replays. The simulated
recovery contributed no field time.

Each failure is flushed before recovery, counts as an attempt and resets
the uninterrupted timer. A successful retry cannot erase that failure or
restore a successful CLI exit status for the run. The schedule still counts
`--polls` in scheduled polls. The attempt log may contain more lines.
The audit groups failures under `poll_health.failures_by_code`. Unknown
and older exception names appear as `UNCLASSIFIED`. The monitor shows the
most recent failure reason even after a later success. Original error text,
URLs and provider payloads never appear in these diagnostic labels.

The public candle reader checks the provider status before handing the
same response to the unchanged V225 validator. A successful Bybit status
must be the integer zero. OKX requires the string `"0"`. Normal identity,
sequence and freshness checks still apply. Transport failures take
precedence over application codes in an unread HTTP error body.

| Recorded error | [Bybit status](https://bybit-exchange.github.io/docs/v5/error) | [OKX status](https://www.okx.com/docs-v5/en/#error-code) | Eligible for `--retry-once` |
| --- | --- | --- | --- |
| `MARKET_TIMEOUT` | 10000 | 50004 | Yes |
| `MARKET_SERVER_ERROR` | 10016 | 50001, 50013 | Yes |
| `MARKET_RATE_LIMITED` | 10006 | 50011 | No |
| `HTTP_RATE_LIMITED` | HTTP 429 | HTTP 429 | No |
| `MARKET_REJECTED` | Other nonzero status | Other nonzero status | No |
| `MARKET_STATUS_INVALID` | Missing or malformed status | Missing or malformed status | No |
| `MARKET_INVALID_JSON` | Unreadable JSON | Unreadable JSON | No |

The previous generic `OHLCV_SOURCE_UNAVAILABLE` remains readable.
Earlier logs have insufficient detail to infer whether a rate limit,
server error or invalid response caused any one failure. That generic
code no longer triggers a retry. Running collectors retain their loaded
code until their next start.

### Distinguish a stale response from a missed collection window

The observer checks the last completed candle against the UTC slot in
which the market request started. It checks again after market validation,
before each RSS request (including fallback), at each RSS receipt and
before writing the observation. A request already in flight may run past
the deadline. The observer discards the expired result and skips remaining
feeds. It never moves the original observation into the next slot.

| Poll failure | Meaning | Eligible for `--retry-once` |
| --- | --- | --- |
| `STALE_MARKET` | The validated series already lacked the expected closed candle at the initial cutoff. No RSS call is needed. | Yes, within the original slot |
| `MARKET_WINDOW_EXPIRED` | The expected candle was present but the next close was reached by the end of market validation. | No |
| `NEWS_WINDOW_EXPIRED` | The deadline was reached during the news phase, including a failed fetch or fallback. | No |
| `INVALID_OHLCV_VALUE` | A price or volume was invalid or too large to represent as a float. | No |
| `INVALID_CANDLE_TIMESTAMP`, `INVALID_OHLCV_ROW`, `INVALID_OKX_CANDLE` | A timestamp, row or OKX confirmation field was malformed. | No |
| `INSUFFICIENT_OHLCV`, `OHLCV_RESPONSE_TOO_LARGE` | Too few provider rows or a response above the transport limit. | No |

These failures preserve the existing coverage reset. In a supervised
cycle, an expired phase stops the writer. On restart the missed receipt
stays missing and a logged failure consumes its own slot. A later
successful observation can recover price history only. Older
`STALE_MARKET` or `DATA_INVALID` records cannot distinguish all of
these causes.

In an offline timing check against `fa30c8b`, a stale response preceded
a current response with one retry allowed. Each of two synthetic feeds
took three seconds, market requests took zero simulated time and start
times ranged from 275 through 299 seconds after close in one-second
steps. For each venue the observer recovered 9 of 25 cases in the same
slot, up from 3. Skipping late feeds reduced RSS calls from 68 to 27.
Earlier failure detection allowed more retries, raising market requests
from 34 to 40 across the 25 cases. These counts depend on the fixture.
They do not measure exchange uptime or predict a field recovery rate.

Separately, reconstructing 161 Bybit and 153 OKX observations through
the 2026-12-20 16:15 UTC poll preserved every recorded price history
digest, paper decision and book summary. With synthetic feeds and
fixed receipt times, successful poll outputs matched the parent byte
for byte, including fallback and unavailable feeds.

### Inspect recovery after a failed poll

In **수집 상태**, the recovery panel groups consecutive failed reads
until the first reconciled success. `poll_health.failure_runs` and the
monitor's `--check` output give the number of runs, recoveries within
the first failure's UTC five-minute slot and recoveries in a later slot.
The latest run includes the first and last error categories, number of
failures and time to the next successful poll in whole milliseconds.
An open run stays `PENDING` with no duration or success timestamp.
`inserted` distinguishes a new observation from a verified duplicate.
A duplicate can end the failure run but cannot restart either coverage
clock. The timing describes the polling record. It cannot establish
the duration of a venue outage or whether the next read was automatic.

Through 12:05:26 UTC on 2026-12-20, four Bybit failure runs were
recorded. One ended in a later slot. The three generic errors at
10:05, 12:00 and 12:05 recovered in their original slots after
10.920, 10.938 and 10.942 seconds respectively. The OKX log had
no failures at that cutoff. Each recovery left the original failure
in the log and the uninterrupted day requirement outstanding.

The first poll seeds 54 bars and records one decision. Each poll accepts
only a current completed candle. A duplicate returns the first snapshot and
separate current news health. Once a bar has been stored its values cannot
change. If previous bars overlap, missed intervals are replayed from price
data and counted as backfill. When the current response no longer overlaps
the book, see [Recover a longer price gap](#recover-a-longer-price-gap).
A changed provider or risk policy, a price conflict or a 10,000-bar capacity
breach requires investigation. Use another database for a separate
experiment. Do not discard the original to clear a risk stop.

The collector checks fixed public CoinDesk and Cointelegraph RSS feeds.
When either feed is unavailable, invalid, partial, stale or empty it also
checks The Block's public RSS feed once. A successful backup keeps the
original degradation visible. There are no article requests or redirects.
A headline must have an HTTPS link on the source's domain and a claimed
publication time within 24 hours before receipt. Publisher times remain
unverified. News is recorded when received and never attached to missed
decisions. It does not drive simulated actions. A simulated next-open fill
reconstructed after bar completion is a historical approximation. It makes
no latency or liquidity guarantee.

Each new observation and its associated candles commit in one SQLite
transaction. The read-only audit compares stored observations with the
reconstructed decision stream, checks content digests, verifies news timing
and reconciles the final ledger. Checksums detect accidental changes. They
do not authenticate the provider or defend against a writer replacing both
data and hashes. A continuous market day requires 24 hours of bar timestamps
with no backfilled bars. Review the poll log and news degradation separately.
Passing reconciliation does not approve a strategy.

## Interpret news coverage

The read-only audit supports earlier two-feed sessions and observations
with a backup attempt. Use an updated reader for new backup records. The
`news_health` summary counts committed observations, including observations
with no usable headlines. Each source's denominator counts its own attempts
on committed observations. Backup coverage can have a smaller denominator.
`poll_health` separately includes retries when a log is supplied. A retry
can report a different feed status while retaining the original article list.

The monitor's news history and the local `--check` field
`news_coverage` distinguish observations with zero, one or multiple OK
sources. The three counts sum to committed observations. The count with
only the backup OK is a subset of the one-source count. An OK backup
alongside an OK primary counts as multiple sources. A PARTIAL feed can
contribute valid titles but does not count as an OK source. These counts
do not estimate the number of independent stories, fill missing
observations or override a failed poll.

The last observed new URL or title revision and the newest claimed
publication time in the most recent article list are separate fields.
An unchanged headline with an updated publication claim cannot refresh
the first measure. An empty list clears the publication time and retains
the last observed change. The latest retry state stays separate from
the recorded article list and counts. The monitor never treats a
publisher timestamp as proof that a story was available earlier.

In the field snapshot at 05:35 UTC on 2026-12-20, only the backup was
OK for both sessions. Bybit had 3 observations with no OK source, 22
with one and 8 with multiple sources. The backup was the sole OK source
in 2 of 33 observations, including the older two-source period in the
denominator. OKX had 0, 7 and 18 respectively, with the backup alone
in 7 of 25 observations. The latest claimed publication time in both
lists was 23:08:53 UTC the previous day. These observations overlap and
use the same public feeds.

### Check for repeated headline lists

Under **뉴스 관측**, each currently OK source shows its article count,
how many consecutive observations carried the same list and how old
the newest claimed publication was at the last committed observation.
One observation starts a baseline. The audit exposes the same data in
`news_health.coverage.source_runs` and the monitor's local `--check`
in `news_coverage.source_runs`. The following rules apply per source.

- Compare all stored canonical article IDs and titles, including items
  outside the five displayed headlines. Ignore ordering. A new or
  removed URL, or a changed title, starts a new run.
- Count one `claim_changes` per transition with at least one changed
  publication timestamp on an otherwise identical list. A timestamp
  update alone preserves the run. `newest_claim_age_seconds` is the
  observation time minus the maximum claimed timestamp.
- Count only consecutive directly observed five-minute bars. Missing
  bars, a skipped backup, partial results or any other non-OK status
  break that source's run. Same-bar retries cannot change the list.
  `elapsed_seconds` measures the actual interval from `start_utc`
  through the last observation, rounded down to whole seconds.

For example, at the 15:35 UTC poll on 2026-12-20 both collectors saw
the same five Cointelegraph items for 19 observations. Those spans
were 5,399 seconds on Bybit and 5,400 on OKX. The Block's four items
had runs of eight and nine observations respectively. CoinDesk had
no active run because its articles exceeded the age limit.
Recounting each list backwards from all 298 stored observations
matched all 894 source checks. A quiet feed and a cached response can
look identical. No repeat count changes coverage gates or trades.

Article identity uses the canonical source domain and path, ignoring query
strings and fragments. A new URL is new to this session. For the same URL,
the audit tracks the first receipt and when the current title was first
seen, even after a temporary absence. The monitor orders up to five titles
by the time of the last title change or first sighting. It shows explicit
asset mentions and keyword categories. A refreshed publication claim alone
does not reset the first sighting. Similar stories from different URLs
remain distinct. None of these counts establishes independent reporting,
impact, sentiment or a trading signal.

On every audit, each article's receipt must fall between the relevant bar
close and the committed observation. The audit checks claimed age, unique
IDs within each snapshot, per-source status, V128 labels, category totals
and degradation flags. A valid checksum alone cannot make inconsistent
metadata pass. Raw publisher responses and original links are not stored,
so the audit cannot independently verify the publisher or recompute a URL
from its digest.

### BTC price changes after observed headlines

Open the BTC section under news in the private monitor. It lists the
three latest groups of first explicit Bitcoin or BTC mentions, grouped
by committed observation. The count covers distinct canonical URLs over
the whole session. A title revision can introduce the first mention.
Later revisions or a reappearing URL cannot restart the measurement.
Each group shows one original sample headline, its source, the number
of URLs and the UTC observation and measurement times. Stories already
on the feed at startup or newly visible through a backup count as first
sightings in this session. The publication claim is never the start time.

The display uses V129's 5, 15 and 60 minute horizons. For a snapshot of
closed bar i, the measurement starts at the open of i+2, the first full
bar after receipt. For h five-minute bars, the change in percent is
`100 * (close[i+1+h] / open[i+2] - 1)`. Each horizon waits for its final
closed candle. A missing direct observation anywhere from i through
that close excludes the entire horizon, even if a later poll reconstructs
the price. Shorter completed measurements survive a later gap. A failed
attempt with a successful same-bar retry still has a direct observation.

The prices belong to the observed venue. Groups can overlap and the
same story can appear under different URLs. The display makes no causal
claim, estimates no trade return and has no effect on votes or execution.

On 2026-12-20 at 05:05 UTC, the first Bybit group showed two completed
horizons and one excluded 60-minute window. The next group showed one
completed and two pending windows. OKX had all three horizons for its
initial group. Local Chromium checks compared the rendered values and
statuses with the audited session and checked layout at 320, 390 and
1280 pixels. These checks did not exercise a physical phone.

## Inspect a reconciled session

Run `python -m agents.paper_room_monitor ../room.sqlite` on the observer host.
Open the private session URL printed in your terminal. A restart changes the
access token. Keep the terminal and link private. The page removes the
fragment after loading and uses tab storage for subsequent requests. It
refreshes every 20 seconds and labels results historical when the most
recent candle close is five minutes old. The API rebuilds the ledger on
each request and hides results on integrity, access or clock failures.

The service binds to 127.0.0.1 only and serves three static assets and one
authenticated read endpoint. It never serves the SQLite file. For mobile
access use a private SSH tunnel on a trusted device with the same local port,
for example `ssh -N -L 127.0.0.1:8787:127.0.0.1:8787 user@observer-host`.
Open the session link on the device while the tunnel is active. Never
publish the port, token, database or logs to a public web host. Responsive
browser tests do not establish real-device tunnel connectivity.

### Inspect individual candles

Tap a candle or use the slider and arrow keys to inspect a five-minute
bar's open, high, low and close in USDT. The start of the bar and the
time the observer first recorded it are separate UTC times. The latest
price and verdict always refer to the newest verified close. Selecting a
bar only changes the chart detail. A selection follows its timestamp
through refreshes until it leaves the 48-bar window. Choose 최근 봉 to
return to the latest bar immediately.

The legend counts three sources in the visible window. Dim candles are
history loaded for initial calculations. Gold markers indicate gaps filled
by a later observation. Only the last candle of each recorded observation
counts as directly observed. A same-bar retry preserves the original receipt.
Recovered data cannot establish uninterrupted monitoring or a timely vote.

### Recovery during a monitor session

The browser hides the book and cancels its current request on an offline
event, page suspension or tab hide. A tunnel can fail without a browser
offline event. In that case the next failed read hides the result. The
foreground refresh interval is 20 seconds. After 12 seconds without a
complete response the browser hides the prior book and clears the chart.
The same request can finish a slow replay for up to 60 seconds in total.
Refreshes do not queue additional requests while it runs. At the deadline
the browser aborts the request and ignores late responses. It also
checks elapsed time after reading the response, since a suspended
timer can run after the response handler. While the page is frozen
or in the back-forward cache, reconnect events cannot reopen the book.
Resuming a visible page requests a fresh snapshot. Returning to the tab
or coming online can overlap another request. A superseded response
cannot restore the display. HTTP 401 clears the tab's cached token. A new session URL
also works in the existing tab when only the fragment changes. The tab
caches the new token only after a successful read.

For one local server, up to four authenticated requests can share an
audit in progress. Each request passes the same host, origin and bearer
checks before joining. The first request runs the audit. Admission ends
just before the server reads the clock for the final freshness check,
including when supervision supplies that reading. A fifth request or
one arriving after that cutoff while verification is still running
gets an empty HTTP 503. Each joining request waits at most 60 seconds.
Its timeout leaves the original audit running.

All admitted readers still waiting receive the same verified response.
A failed primary audit withholds the book from all of them. Optional
inputs retain their separate checks below. The server advances the
checkpoints once and stops sharing before sending any bytes. A later
request repeats verification from disk even if another client is
still receiving its response. Each browser applies its own elapsed
time and stale-data checks.

During one server lifetime, every successful read pins the length and
digest of the observation history and optional poll log. Later reads must
preserve that prefix, including the exact bytes of failure and retry
lines. Older backups, rewrites or a missing suffix return HTTP 503 even
if the files pass standalone verification. Restoring the original history
and appending new observations allows recovery. The optional vote journal
uses its own prior chain head. A changed or truncated journal hides the
forecast scores while preserving the separately verified book.

The monitor watches optional files through the final readiness check.
For example, if the recorder appends a new vote during a long comparison
with another venue, the report omits the old votes and delayed books.
It retains the previous verified vote checkpoint. A concurrent change to
the reference book or its poll log withholds the price comparison only.
The next refresh verifies the changed input from disk. A change to the
primary observation database or poll log still invalidates the whole read.

#### Expire decisions across readers

The HTTP server remembers both the wall time and an elapsed-time
reading from the last successful audit. This protects a new tab or a
second device that has no browser clock history. A five-minute candle
can expire even if the server wall clock stops advancing.

* `age_ms` measures the difference between the sampled server wall time
  and the latest candle close. The offline snapshot keeps this contract.
* HTTP responses also carry `freshness_age_ms`. Advance the previous
  time estimate by elapsed nanoseconds and take the later of that value
  and the current wall time. Subtract the current candle close, converting
  to whole milliseconds only at the output. A new candle may legitimately
  lower age. A single late candle cannot erase a longer outage.
* At 300,000 ms the market check becomes historical. The server withholds
  paired comparisons and marks verified supervision stale. The browser
  includes the elapsed age when estimating its own clock. **서버 경과 시간
  반영** identifies a candle that expired on the server's elapsed clock
  while its wall-clock age was still below five minutes.
* Only wall time can establish that an observation, forecast or supervision
  receipt has already arrived. The estimate cannot make future records
  eligible, add coverage or advance a recording deadline. A wall-clock
  rollback at millisecond precision, a decreasing elapsed clock or a
  failed clock read returns an empty HTTP 503. Clock state and history
  checkpoints advance together after a successful audit.

Linux uses the boot clock including system suspend when available. The
monotonic fallback can exclude sleep on some systems. One shared audit
takes one elapsed sample for all readers. By default each server starts
without a prior sample. No reader can infer time lost before the first
verified snapshot or while both time sources are frozen.

For a replay of copied Bybit and OKX sessions with both journals and
supervision connected, hold the wall clock fixed. At 299,999 ms the
original checks remained unchanged. At 300,000 ms both venue orders
returned a stale market and stale supervision, withheld the comparison
and retained the same historical book and model votes. Moving the test
elapsed clock back one nanosecond produced HTTP 503. Restoring it
recovered the historical response.

#### Resume a private monitor on the same Linux boot

To count downtime across server restarts, choose a new directory on a
trusted local filesystem outside the session handoff. The parent must
already exist. For example, start the observer host's monitor with

```sh
python -m agents.paper_room_monitor ../room.sqlite --poll-log ../room.jsonl \
  --init-monitor-state ../private-monitor
```

Open the private session link and wait for a verified room response.
Initialization creates an owner-only directory. Its first successful
authenticated audit creates the owner-only file `monitor.json`. If no
audit succeeded, there is no established baseline to resume. Investigate
the failure before choosing a new directory for a fresh baseline.

After stopping the monitor, resume with

```sh
python -m agents.paper_room_monitor ../room.sqlite --poll-log ../room.jsonl \
  --monitor-state ../private-monitor
```

Use the newly printed URL. Every start rotates the token. Keep the same
resolved paths for the books, poll logs, forecast journals and supervision
log, including the same selected supervision session. Keep the same model
and trial options for comparable results. Those options are outside the
path check. If using external `--expect-*` checkpoints, supply them at
initialization. On resume, omit them or supply the exact corresponding
saved prefixes. Both state options are incompatible with `--check`.

The server saves clock readings and verified history prefixes in one
bounded record before releasing the response. It syncs a private file,
atomically replaces the prior record and syncs the directory. A stale
writer or failed save returns an empty HTTP 503. After a storage error,
inspect the directory and restart with the last complete record.
A missing, damaged or mismatched record or a changed boot prevents
startup in resume mode. A wall or boot clock regression during an audit
withholds the report. Continue keeping separate trusted checkpoints for
recovery after reboot.

The record contains no URL, token, raw paths or trade data. Its checksum
helps detect accidental corruption. An operator who can replace both the
state and the source files can roll them back together. Keep the directory
private and separate from exported session files. Without either option,
the server keeps all its checkpoints in memory.

In a local replay of copied Bybit and OKX sessions, each venue served as
the primary across four process starts. Replacing just the other journal
with an older copy withheld the paired forecast comparison. Restoring
the journal recovered the original report. With a fixed wall clock and
300 seconds of simulated downtime, freshness age advanced from 146,455
to 446,455 ms. Both views expired the decision and supervision. A separate
Chromium check verified the historical display after restart at 320, 390,
768 and 1440 pixels. These checks used the same host throughout.

#### Carry freshness through browser suspension

The page estimates the latest verified time from the candle close,
server-reported age and request duration. It also advances its prior
estimate by the larger of elapsed wall time and elapsed monotonic time.
The later estimate wins. Subtracting the actual close prevents a single
late candle from erasing a longer outage. For example, if a candle is
640 seconds old and only the next five-minute candle arrives, that
decision is at least 340 seconds old and remains historical. A successful
same-bar retry can clear a feed failure if the candle has not expired.

For same-tab reloads and history restores, the page saves three numbers
in session storage under `monitor-clock-v1`. They are the estimated time
and the two device clock readings. The token is stored separately.
A malformed timing record hides the book. With storage blocked the
estimate survives only in the current document and reopening requires
the private URL. A new independent tab has no prior estimate. A large
forward clock jump can conservatively expire several candles until the
feed catches up. A default server restart clears its time checkpoint.
Neither clock nor browser storage is authenticated by these checks.

The monitor and recorder remember their last verified prefixes in memory.
Restarting rotates the monitor access token. By default a new process
has no comparison point. For a session with all three histories, retain
a trusted checkpoint separately to continue verification across restarts.
See the forecast journal instructions below.

Run the optional local browser tests with Playwright and Chromium installed.
Set `CHROMIUM_PATH` if using a system Chromium executable.

```sh
PYTHONPATH=.:tests python tests/paper_room_browser.py
PYTHONPATH=.:tests python tests/paper_room_reconnect.py
```

The second test opens 1440 px desktop and 320 px mobile views during
one audit and compares the response bytes, decision ID and displayed
decision. It also exercises network loss during a candle change, late
responses, simulated freeze and history events, tab reload, clock
changes, unavailable or damaged storage and monitor restart at 320 px.
A separate local headless Chromium check switched tabs and used
`Page.setWebLifecycleState` to freeze and resume the background page.
At 320, 390 and 1280 px the book stayed hidden while frozen and one
request loaded the new decision on returning to the tab. A separate
local smoke test used an ephemeral OpenSSH forward between two loopback
addresses. Disconnecting it hid the book on refresh. Reconnecting restored
the same decision ID. This covers a local tunnel only. A physical phone,
a second host and recovery across a mobile network change are still
unverified.

An offline check used private copies through the 2026-12-20 16:15 UTC
poll with 132 supervision checks per venue. Bybit and OKX each served
as the primary with isolated trader workers and 143 paired forecasts.
Four simultaneous local HTTP reads shared one supervision replay. Their
responses and a subsequent independent refresh matched the single-reader
output of `48f25f7` byte for byte in both directions. This exercises
consistency under simultaneous access. It contributes no additional
observations to the supervised day.

In a separate local HTTP test, four simultaneous clients requested the
paired synthetic fixture with 9,946 forecasts per venue. The cold read
took 26.851 seconds, and repeated reads took 11.318 and 10.596 seconds.
Each group ran one snapshot. All 12 responses matched at 122,603 bytes
with a fixed clock. These are single-host measurements under concurrent
test load. The cold read still crosses the 12-second display cutoff.

## Local classifier review

Use `python -m agents.paper_room_walkforward ../btc.csv` for a separate
offline experiment with 2,880–10,000 V244 candles. The unchanged observer
continues to record rule-based decisions. Neither the experiment nor the
monitor approves a strategy or sends trades.

ATLAS fits trend and momentum features, ORBIT fits volume expansion and
candle direction, and ECHO fits location within the preceding range and
breakouts. Each model independently fits a three-class logistic regression
on CPU with the standard library. All models share a market and target,
so their errors may be correlated. Each training window has 2,016 bars.
The label uses the move from the next open to the open six bars later,
with a neutral band of ±19 bps. The last seven candidate decisions are
excluded from training so no label crosses its cutoff. The label is a
forecast target separate from the variable holding period in the simulator.

A directional vote requires an estimated class probability of at least
50% and a ten percentage point margin. Record the other models supporting
or opposing each vote. An opposing vote, insufficient evidence or a risk
veto prevents confirmation. Two matching votes can confirm a proposal.
In the experiment, the panel can only block long entries. A protective
exit never requires confirmation.

Compare three successive test windows against the unchanged policy at both
cost assumptions. Report multiclass Brier scores on non-overlapping horizons
and compare with training class frequencies. Lower is better. Missing forecasts,
scores no better than the frequency benchmark, lack of incremental return, or
any of the original sample and risk blockers prevent promotion. These metrics
are descriptive. They cannot establish statistical independence or profitability.

**Separate historical check.** The evaluation code was frozen at
`55eeac6` before obtaining 8,928 Bybit linear BTCUSDT candles for October
2026 UTC. Parsed input digest
`baa3fab7de747f2eb3868cd4be29367e607780af98ffa42ddc190e79a7a74db5`.
Each segment had 329 non-overlapping forecast windows. This is a different
historical period, earlier than the development data. It is not a prospective
trial.

| Window | Class frequency | ATLAS | ORBIT | ECHO | Reviewed trades |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 0.4922 | 0.4853 | 0.4857 | 0.4823 | 0 |
| 2 | 0.4166 | 0.4308 | 0.4309 | 0.4306 | 0 |
| 3 | 0.4568 | 0.4585 | 0.4575 | 0.4580 | 0 |

All three models lost to the benchmark in two windows. Zero reviewed trades
means no evidence of an executable advantage. Both screens remain blocked.

For an advisory display only, add `--training-btc ../btc.csv` to the monitor
command. Supply same-venue data ending within the first 54 warm-up bars of
the observer database. Overlapping bars must match exactly. The review
expires 24 hours after the training cutoff by market time. The monitor
computes the opinion separately from the audited book. It performs no model
service calls. Retraining or changing the dataset can change this opinion.

## Check collector health against the ledger

Keep the observer's complete JSON Lines output next to the private database.
Choose unused paths for a new session. Always retain the original log,
including attempts that failed.

```sh
umask 077
python -m agents.paper_room_observer ../room.sqlite --provider bybit --public --polls 289 >> ../room.jsonl
python -m agents.paper_room_audit ../room.sqlite --poll-log ../room.jsonl
python -m agents.paper_room_monitor ../room.sqlite --poll-log ../room.jsonl
```

The read-only audit and monitor can also run while the collector runs.
Each inserted snapshot in the log must match the next committed observation.
A duplicate references the same decision and can update the displayed feed
health. An error invalidates the current decision immediately. Any truncated,
missing or conflicting insertion prevents verification. During the short
interval between a database commit and the log flush, the monitor may hide
the result until its next successful refresh. Preserve both files to
investigate persistent discrepancies.

The audit independently recomputes every recorded position, realized P&L,
fee total, drawdown and rejection count. It exposes two time measurements.

- `continuous_market_day` checks coverage by five-minute candle timestamps.
- `poll_health.uninterrupted_day` requires 86,400 elapsed seconds between
  successful polls in the current uninterrupted streak. A failure or
  backfilled gap restarts the clock at the next new observation. An initial
  poll late in a bar can leave 289 polls short of 24 hours. In that case
  append a further poll after the remaining time has elapsed.

News degradation is counted separately. The log cannot prove that an
unrecorded failure never happened. Without `--poll-log`, only book and
bar checks are available. Neither flag authorizes a strategy or an order.

### Distinguish a recovered poll from uninterrupted coverage

Expand **수집 상태** to compare the separate market and news runs.
The audit's `poll_health.coverage_runs` and the monitor's `--check`
field `coverage_runs` report the last poll time in UTC, the minimum
bar count and each run's start, number of new observations, elapsed
seconds and last interruption. Without a poll log the monitor returns
null here. Elapsed time ends at the last recorded poll, never the time
at which the operator opens the page.

- `MARKET_FAILURE` resets both runs. A successful duplicate alone
  cannot restart either. The next inserted bar can begin new runs.
- `BACKFILL` resets both runs when a new observation includes a
  recovered gap. Only the newly observed bar counts toward the new run.
- `NO_USABLE_FEED` resets news independently, even on a duplicate.
  A usable fallback preserves news continuity. The latest interruption
  for each run stays visible after recovery.

For example, Bybit collection failed at 10:05:15 UTC on 2026-12-20.
The retry at 10:05:26 inserted the same scheduled candle before the
forecast and supervision checks. All five-minute supervision slots
remained accounted for. At 10:15:15 the two collection runs had only
three bars and 589 elapsed seconds each. Recovering a price within its
slot does not restore the earlier uninterrupted collection time.

## Verify a supervised paper day

After the observer and forecast recorder have finished each five-minute
cycle, take one private sample for that session. Use one writer and a
separate local JSONL file. Choose a stable label per session. Use the
same training data and refit mode as the recorder. For both commands,
`--expect-checkpoint` can pin a previous verified observer, poll and
forecast prefix saved separately. Keep that pin private.

```sh
umask 077
python -m agents.paper_room_supervision sample ../room.sqlite ../room.jsonl ../votes.sqlite ../btc.csv --daily-refit --session primary >> ../checks.jsonl
python -m agents.paper_room_supervision check ../room.sqlite ../room.jsonl ../votes.sqlite ../btc.csv --daily-refit --session primary --log ../checks.jsonl
```

`sample` prints a single receipt. Exit 0 means the current closed bar
and its vote reconciled. Exit 2 records an unsuccessful check. Exit 1
leaves no sample on stdout when inputs cannot be read or validated.
Preserve failures and gaps. Do not append another receipt for the same
slot or reconstruct missing supervision from later observations.

The sampler watches the book, poll log and forecast journal until it
has taken the receipt timestamp. A poll retry, a collection failure
appended to the log or a database commit during this read can change
which records existed at that instant. In that case the command exits
1 without emitting a receipt. Retry with stable inputs only if the same
slot is still open and has no receipt. An exit 2 already produced one.
Sampling, checking and archive replay reject clock reversals even within
one millisecond. These checks cannot detect a later backdated write at
issuance. Reconcile the receipts again against the completed logs.

`check` replays the current session once. For each successful receipt it
checks the decision ID and the three history prefixes at the recorded
UTC time, including failed polls and retries. It also reads the earlier
`5050d09` field format. Interleaved sessions are filtered by label.
Historical performance and readiness claims in those rows are ignored.
A missing completed slot or unsuccessful check resets the streak. A
torn log, duplicate slot, invalid timestamp, changed input or inconsistent
prefix prevents verification.

Exit 0 and `DAY_RECORDED` require all of the following.

- At least 289 consecutive five-minute checks over at least 86,400
  elapsed seconds, including the current slot.
- Independent uninterrupted market and news coverage for a day.
- A current observation and verified, unexpired forecast journal.
- A final successful receipt covering the complete observation, poll and
  forecast histories, including retries after the initial observation.

The live summary separates cadence from coverage of the latest inputs.
`current_slot_verified` means a check succeeded in the current slot.
`supervised_day` measures the duration and count of those checks.
`tail_verified` means the last selected receipt succeeded and its three
checkpoints still match the complete inputs. A healthy duplicate poll
after the check can leave the first two true and the third false. In this
case `check` adds `tail` to `outstanding` and reports `INCOMPLETE`. Keep
the extra poll. Let the next scheduled check verify the extended history.
Never replace the earlier receipt or issue another in its slot.

Exit 2 reports incomplete coverage and lists outstanding conditions.
A new slot remains incomplete until its own check. Invalid evidence
exits 1. The summary omits the private checkpoints and label. The local
clock, receipt times and log writer require trust. Agreement with the
ledgers cannot establish human attendance or detect a wholly rewritten
set of files. Synthetic tests only validate the verifier. Review the
separate risk, strategy, recovery and operator evidence before drawing
any readiness conclusion. Neither command approves unattended operation
or enables orders.

### Start a new supervised paper room

Use a **new** name under a trusted private directory on a local Unix
filesystem. The parent must exist. Choose one venue, `bybit` or `okx`.
Keep the label and the returned checkpoints private. Save the printed
result separately in a private location.

```sh
umask 077
python -m agents.paper_room_start ../day-one --provider okx --session primary --public
```

The command reserves the destination before any network request. It
waits for the next 15-second poll offset on a UTC five-minute boundary.
If that offset has passed, it waits for the next interval. It reads
public BTCUSDT candles and RSS once, then obtains nine historical pages
from the same venue. It validates 2,016 training bars and matches the
last 54 against the warm-up bars in the first book. Training ends before
the signal.
There is no fallback to a different venue or implicit retry.

Three isolated local traders produce the first advisory forecast at or
after 60 seconds. The first supervision receipt is due at 120 seconds.
The command refuses to move either action to another interval. A slow
history request can leave insufficient time for a valid forecast. The
initial receipt requires a reproducible journal and a current market
observation. News availability remains a separate coverage check.

On success the command renames the checked directory into
`../day-one/room` as one operation. It contains the book, poll log,
training CSV, vote journal, supervision log and a copy of the initial
result in `initial.json`. Exit 0 and `VERIFIED` mean exactly one cycle
was checked. They do not establish day coverage or trading readiness.
Retain both printed checkpoints independently of this directory.
To continue immediately, set `BOOK_PIN` and `CHECKS_PIN` from
`checkpoint` and `supervision_checkpoint` respectively.

```sh
r=../day-one/room
python -m agents.paper_room_session "$r/room.sqlite" "$r/polls.jsonl" \
  "$r/votes.sqlite" "$r/training.csv" --public --provider okx \
  --session primary --log "$r/checks.jsonl" --cycles 12 \
  --expect-checkpoint "$BOOK_PIN" --expect-supervision-checkpoint "$CHECKS_PIN"
```

Use the newest independently retained pins on subsequent restarts.
Startup never reuses a destination. If interrupted, look for the final
`room` directory before trying again. It can exist even if the process
stopped before reporting success. In that case run the local monitor
with `--check`, both journals, daily refits, supervision and the matching
checkpoints. An initial result recovered from the same disk cannot
authenticate that disk. If the final directory is absent, leave the
reserved directory and any private staging files unused. Start a fresh
session at a new path. Never join two attempts into one coverage run.

#### Startup verification

On 2026-12-20 a separate single-cycle OKX public check recorded a WAIT
forecast 60.780 seconds after the 13:55 UTC close. Its receipt verified
at 120.056 seconds. All 2,016 training candles, the 55 book candles
and the first rule meeting agreed with the existing OKX session. Both
sessions use the same data provider. A local replay of those prices
with synthetic RSS reproduced the CSV bytes and advisory discussion.
This short session ended after the first receipt, before its forecast
could be scored. It contributes no time to the longer session.

Separate local tests killed the startup process after polling, training
capture, voting, sampling, before the staging directory sync and after
rename. Only the last case left a published room. All six reserved names
rejected a second startup. These process interruptions do not simulate
physical storage failure.

### Reopen a stopped room from saved results

For rooms created with `paper_room_start`, keep the original single
JSON line outside the startup directory. Save the output of **each**
subsequent writer invocation in a new private file. The commands below
assume an existing trusted results directory, a new startup destination
and unused filenames. Shell noclobber protects earlier results from
accidental truncation.

```sh
umask 077
set -C
python -m agents.paper_room_start ../day-two --public --provider okx \
  --session primary > ../results/start.json
python -m agents.paper_room_reopen ../day-two --initial ../results/start.json --first
```

The second command is a local read-only inspection. It issues no public
requests. It checks the exact startup result, CSV digest and cutoff,
first observation, first vote and first receipt. It derives the venue
and session label from those records and replays the full journals.
Its output omits paths, labels and checkpoint values. The check
normally exits 2 because no registered strategy trial is attached.
A blocked strategy or stale book remains blocked even when the
histories agree. This command cannot grant trading approval.

To continue one stopped writer after the first inspection and then
inspect the new results, run these commands separately.

```sh
python -m agents.paper_room_reopen ../day-two --initial ../results/start.json \
  --first --public --cycles 12 > ../results/cycles-01.jsonl
python -m agents.paper_room_reopen ../day-two --initial ../results/start.json \
  --latest ../results/cycles-01.jsonl
```

For the next continuation add `--public --cycles 12` to the last
command and redirect to a **new** file. The default public run is one
cycle. The normal limit of 289 cycles and optional `--retry-once`
apply. Keep any other writers stopped. The existing session runner
locks and rechecks the reconciled prefixes before continuing. Its
output includes private checkpoints. Exit 2 in public mode means a
new poll failed or a receipt was unsuccessful. Exit 1 can follow a
partial run. Inspect both the stored histories and the retained output.

Use `--first` only when the initial result is the latest trusted record.
Otherwise pass `--latest` with one intact batch from `paper_room_session`
or a public `paper_room_reopen` invocation. Every supplied pair of
checkpoints must match the histories available at its receipt time.
Receipt slots must match in order, including unsuccessful checks. This
protects against rollback to an older internally valid directory.
A committed tail can exist after the last printed result. It is replayed
and included in the writer's starting checkpoints. No check can detect
a rollback that removes only an independently unrecorded tail or a
replacement of all trusted records. Keep the latest results separately.
A torn or empty batch is refused. Preserve the original for diagnosis.

If a poll committed before its JSON line was fully appended, inspection
reconstructs a temporary candidate from the saved pending row. The
reported checks then describe that candidate. `pending_poll_bytes` is
null for a clean handoff, zero for a full line awaiting acknowledgement
or the number of missing bytes. Only explicit continuation can append
the missing suffix or acknowledge it, after the locked writer repeats
validation. A conflicting tail stops the run before any new poll.

### Back up and restore a stopped room offline

Stop all writers and use trusted private directories on a local Unix
filesystem. Keep the original startup result and latest intact batch
separate from both the room and the backup. Use fresh destination
names with existing parents. The commands below continue the example
above. If startup is still the latest trusted result, replace
`--latest ../results/cycles-01.jsonl` with `--first` throughout.

```sh
umask 077
set -C
python -m agents.paper_room_backup backup ../day-two ../backup-01 \
  --initial ../results/start.json --latest ../results/cycles-01.jsonl \
  > ../results/backup-01.json
```

Check for exit 0 and `BACKED_UP`. Retain this receipt separately.
The backup is private plaintext. The command locks the six room files,
copies committed SQLite state including WAL transactions into two
standalone databases, and copies the training CSV, initial record,
polls and supervision log. It compares source and staged replays at
the same instant, checks for changed inputs and publishes the set in
`../backup-01/backup` by renaming a synced directory. Keep it offline.
Other files in the original room are outside this backup.

To restore, use the digest from the trusted receipt. Never regenerate
it from the backup under review.

```sh
BACKUP_SHA=$(python -c 'import json, sys
print(json.load(sys.stdin)["backup_sha256"])' < ../results/backup-01.json)
python -m agents.paper_room_backup restore ../backup-01 ../replacement \
  --expect-sha256 "$BACKUP_SHA" --initial ../results/start.json \
  --latest ../results/cycles-01.jsonl
```

Restore checks the exact names, sizes and contents against the digest
before opening the copied databases. Replay against the latest retained
results rejects a snapshot that predates those results. As with reopen,
protection depends on retaining trustworthy records outside the backup.
The digest cannot detect replacement of both copies of the evidence.

After exit 0 and `RESTORED`, inspect the replacement offline.

```sh
python -m agents.paper_room_reopen ../replacement --initial ../results/start.json \
  --latest ../results/cycles-01.jsonl
```

Transfer success confirms the copy only. The freshness, strategy and
supervision checks still apply. A torn poll stays torn until explicit
continuation repairs it. Continue only one copy using the preceding
procedure. Neither transfer command starts a writer or requests data.

On transfer errors (exit 1) or invalid arguments (exit 2), stop and
inspect the inputs. An interruption can leave a reserved directory,
partial staging files or a published directory without a receipt. Keep
the original, retry with fresh names and use only confirmed results.
These checks assume cooperative locking and trusted parent directories.
Local process interruption tests do not cover device loss, power cuts,
network filesystems or recovery on another host.

### Run observation, voting and supervision together

`paper_room_session` continues one **stopped** daily-refit session on a
local Unix filesystem. It needs the observer database and complete poll
log, a matching journal with at least one forecast, the original training
CSV and a private supervision log. Use the same session label. Stop the
separate collector, recorder and sample writers before using it. The
read-only monitor may stay open.

For an existing session, supply the two trusted checkpoints from the
monitor's local `--check` output or the previous cycle. For a first
supervision run, create an empty private file with a new name and omit
`--expect-supervision-checkpoint`. Both pins are optional. Omitting one
means trusting the corresponding internally consistent starting history.
Never truncate an existing log. The command preserves interleaved rows
for other sessions, but a nonempty log must already include the selected
session. Use separate files for concurrent writers.

```sh
umask 077
python -m agents.paper_room_session ../room.sqlite ../room.jsonl ../votes.sqlite ../btc.csv \
  --provider bybit --public --session primary --log ../checks.jsonl \
  --expect-checkpoint "$BOOK_PIN" --expect-supervision-checkpoint "$CHECKS_PIN" \
  --cycles 12 --retry-once >> ../cycle-results.jsonl
```

Keep the output private and separate from all inputs. Each result includes
both new checkpoints. Retain trusted copies separately. The default is
one cycle with no extra public attempt. The range is 1–289 cycles. Each
cycle targets three times after a UTC five-minute boundary.

| Offset | Action |
| --- | --- |
| 15 seconds | Reuse a poll already logged in this slot or run one checked public observation. The existing bounded retry policy applies only with `--retry-once`. |
| 60 seconds | After a successful observation, run three isolated local traders for that candle. A previously committed forecast is checked and reused. |
| 120 seconds | Replay the book and votes, take one receipt and verify the proposed complete log before replacing the file. |

A late start uses the still-open slot. A completed receipt, including
an unsuccessful check, consumes its slot. Expired slots stay missing.
A market failure without recovery skips the forecast and produces an
unsuccessful check. An invalid journal or failed trader stops the cycle.
The command does not give old observations a new timestamp or allow a
late forecast to move to another signal.

If interrupted, restart with the last retained pins. The writer checks
a pending poll against the observer, journal and receipt histories before
repairing a torn append. The result's `restored_poll_bytes` is null when
there was no pending poll, zero for a complete pending line, or the
number of bytes restored. The writer syncs a private candidate receipt
file, checks that inputs stayed fixed, replaces the log atomically and
syncs the parent directory. A hard stop can leave an unused temporary
file. Only the configured log counts. Locks coordinate cooperating
writers and cannot prevent another program from editing these files.

Exit 1 means the run stopped before reporting all requested cycles.
Inspect the files since a stage may already have committed. Exit 2
means at least one new poll failed or a receipt was unsuccessful. Exit
0 means all requested cycles finished without those failures. Run the
separate supervision `check` for day coverage. None of these exit codes
establishes profitability, human attendance or unattended readiness.

#### Integrated restart and public-read checks

On 2026-12-20 a local process was terminated at six boundaries, including
a partial poll append and immediately before and after replacing the
receipt log. Restart reproduced the existing forecast where present,
restored the partial poll and left exactly one simulated entry in each
fixture. An abrupt stop before replacement can leave a private temporary
copy next to the receipt log.

A synthetic day in three invocations of 101, 101 and 87 cycles preserved
both checkpoints across restarts and covered a daily model refit. All 289
forecasts and checks reconciled across 86,400 simulated seconds. Both
the current and archived verifiers reported day coverage. This accelerated
test contributes no elapsed field time.

At 13:30 UTC a single new cycle ran on separate private copies of both
ongoing sessions, using public market and news reads. The original
collectors continued independently. On each venue the new candle, price
history digest, rule decision, simulated account summary and three
traders' discussion agreed with that venue's running session.

| Venue | Seconds from close to forecast | Seconds from close to check | Usable news feeds |
| --- | ---: | ---: | --- |
| Bybit | 60.772 | 120.453 | Cointelegraph and The Block. CoinDesk unavailable. |
| OKX | 60.571 | 120.386 | CoinDesk and Cointelegraph |

Both receipts verified. These two parallel checks add no elapsed time
to the original sessions and establish no trading advantage.

### Follow supervision in the private monitor

To follow the same checks in the local UI, omit `--check` from this
command. Keep the existing sample writer running. The monitor only reads
receipts and uses its existing ledger replay to verify their inputs.

```sh
python -m agents.paper_room_monitor ../room.sqlite --check \
  --poll-log ../room.jsonl --training-btc ../btc.csv --vote-journal ../votes.sqlite \
  --daily-refit --supervision ../checks.jsonl primary
```

The five-minute panel shows consecutive checks, elapsed time, last
successful UTC time and totals for missed and unsuccessful checks.
`checks.supervision` moves from `IN_PROGRESS` to `DAY_RECORDED` once the
current streak meets **both** the count and duration thresholds and
the latest receipt covers the entire input history. Market, news and
journal checks stay independent. Use the standalone `check` above for
combined day coverage.

If the current check succeeded but a later poll extended the log,
`TAIL_CHANGED` shows **점검 후 수집 기록 변경**. The operator can still
inspect the historical check count and timing. A stale market takes
precedence and hides progress. In a simulated day, a healthy retry after
the 289th check left all 86,400 seconds of cadence intact. The monitor
withheld completion and archive verification refused the unmatched log.
The next scheduled receipt covered the extra poll and both checks passed
with 290 receipts across 86,700 simulated seconds.

An open slot awaiting a receipt shows `AWAITING_CHECK` while the prior
streak survives. A failed check or missed completed slot interrupts
the streak. Stale data or unverifiable receipts hide current progress.
Only `DAY_RECORDED` clears this item from the local outstanding checks.
When `--supervision` is omitted, the monitor skips this item and gives
no evidence of supervision.

Each running server remembers the verified prefix of the entire file,
including other sessions and unsuccessful rows. A rewrite or truncation
blocks supervision while leaving an independently verified ledger
available. The browser receives no private session label, file path,
raw receipt or checkpoint.

### Resume supervision checks after a restart

The running server holds its log prefix in memory. To preserve a
comparison point, run the local `--check` command above while the
files are trusted. Retain `checkpoint` and `supervision_checkpoint`
privately, separately from the session files. An incomplete day can
still yield both values with exit 2. The first covers the observer,
poll log and forecasts. The second binds the selected label and the
complete shared log through the verified read, including failed checks.

On restart, pass the saved fields as `BOOK_PIN` and `CHECKS_PIN`.

```sh
python -m agents.paper_room_monitor ../room.sqlite \
  --poll-log ../room.jsonl --training-btc ../btc.csv --vote-journal ../votes.sqlite \
  --daily-refit --supervision ../checks.jsonl primary \
  --expect-checkpoint "$BOOK_PIN" --expect-supervision-checkpoint "$CHECKS_PIN"
```

Repeat with `--check` to verify growth and obtain updated values.
An invalid format or mismatched session label stops startup. A changed
or shortened receipt history returns `UNVERIFIED` for supervision and
omits the replacement supervision checkpoint. Preserve the trusted
values and investigate the files before resuming. The browser and
server never save these fields for later restarts.

Without the saved supervision checkpoint a new server accepts any
internally consistent receipt history. A checkpoint cannot detect
edits beyond its recorded prefix or replacement of both the saved value
and the log. For a finished session, keep the separate digest below.

### Recheck a completed session offline

A stopped observer will go stale in `check`. To preserve evidence at
shutdown, finish the last sample, stop all writers, and keep consistent
backups of both SQLite databases, the poll log, training data and the
complete supervision log. At that time, use `sha256sum ../checks.jsonl`
and retain the first field separately with the session label. The digest
covers every byte including newlines and other sessions in a shared log.
Keep it private. Computing a fresh digest from an untrusted copy cannot
tell you whether the original receipts changed.

For later review, pass the saved 64-character lowercase digest in
`CHECKS_SHA256`. Use the same session, files and training mode.

```sh
python -m agents.paper_room_supervision archive ../room.sqlite ../room.jsonl ../votes.sqlite ../btc.csv --daily-refit --session primary --log ../checks.jsonl --expect-log-sha256 "$CHECKS_SHA256"
```

The final receipt for this session must be successful and match the
entire observation, poll and forecast histories. Even one subsequent
retry would leave the receipt short of the end. An unsuccessful final
check or future timestamp also prevents verification. There is no
operator-selected cutoff. The optional `--expect-checkpoint` checks an
earlier trusted prefix independently.

Only `archive_coverage` describes the recorded day. The result is
`HISTORICAL_ONLY` and has no live coverage or freshness flag. Its
`at_close` section reports the last verified time, decision, supervision
streak, market and news coverage, and full-session counts and settlement
recomputed from the ledgers. The last 24 hours can meet the coverage
criteria even if older failures are visible in these totals. Exit 0
means the day was covered at the last check, 2 means the evidence is
consistent but short of coverage, and 1 indicates unverifiable inputs.
Review outstanding strategy and safety conditions separately.

## Resume a stopped observer

On a local Unix filesystem, use this command when continuing an existing
book after a restart or changing the collector version. Stop any earlier
collector between polls and verify its final output was flushed. Keep
the forecast recorder and read-only monitors separate. Do not redirect
the resume command to the poll log. It appends internally.

```sh
python -m agents.paper_room_resume ../room.sqlite ../room.jsonl --provider bybit --public --polls 12 --retry-once
```

The command takes nonblocking advisory locks on both existing files and
reconciles the complete history before a public read. Use regular files
with distinct paths, no symlinks or hard links. A different venue, a
clock rollback or an incomplete log fails the preflight. If the current
poll slot has already been attempted, wait for the next five-minute
boundary plus 15 seconds. A later restart can collect the current slot.
Missed market bars remain marked as backfill. Unobserved news and votes
are never reconstructed. Each attempt is appended with a newline and
synced to disk. A final audit checks the attempt count. The command
prints a summary and returns nonzero if any attempts failed.

The standard Unix observer CLI also takes the book lock when the database
exists or after first creation. Start only one collector on a new path.
The locks coordinate cooperating processes. Older collectors, programs
writing to stdout via shell redirection and direct library callers can
still modify the files. Do not run two writers. File identity, size and
modification time are checked between attempts. These checks do not
authenticate history or protect against an untrusted local operator.

### Detect a rolled-back observer before resuming

An older database and its matching older poll log can pass an ordinary
audit together. To detect this across restarts, retain a checkpoint
separately from those two files. Both resume modes accept the same
`ref1` observation and poll checkpoint as the monitor's reference book.
Use a previously trusted checkpoint for that exact venue and session.
For an initial verified baseline on a stopped observer, run

```sh
python -m agents.paper_room_resume ../room.sqlite ../room.jsonl \
  --provider bybit --recover-only --emit-observer-checkpoint
```

This may complete a pending append. It cannot establish what happened
before the first retained baseline. Store the JSON field
`observer_checkpoint` privately. With its value in `OBSERVER_CHECKPOINT`,
verify the next handover before allowing any public fetch.

```sh
python -m agents.paper_room_resume ../room.sqlite ../room.jsonl \
  --provider bybit --public --polls 12 --retry-once \
  --expect-observer-checkpoint "$OBSERVER_CHECKPOINT" --emit-observer-checkpoint
```

The expectation also works with `--recover-only`. A mismatch or shortened
history blocks both modes before appending a missing suffix, clearing
a staged record or waiting to fetch. A valid pending line can complete
the expected history. The check includes failed polls and exact log
bytes. Dropping a failure can change coverage even when the database
is unchanged. After collection, the final audit rechecks the entire
starting prefix and the digest of all appended lines.

Only `--emit-observer-checkpoint` includes a checkpoint in the summary.
Retain the latest reconciled value even when the summary reports a
failed poll. With a verification error and no summary, preserve the
previous value and both files for investigation. A retained checkpoint
can only detect loss within its own prefix. Keep the full `sb1` vote
checkpoint and the separate supervision checkpoint for their respective
monitor checks. Neither is accepted as an observer checkpoint.

On independent copies of the 2026-12-20 sessions, 101 Bybit observations
and 103 attempts, and 93 OKX observations and 93 attempts, reproduced
the stored histories. Removing the final observation and matching log
suffix passed ordinary reconciliation on each copy. Both protected
restarts refused the rollback without modifying either file.

### Interrupted append recovery

For attempts made by this version of the resume command, the observer
stores one pending JSONL line in the same SQLite transaction as the
observation. Failed fetches have their own transaction with a sanitized
failure code. The pending row binds the line to the previous byte count
and SHA-256 hashes before and after append. The command checks the
committed line, appends it, calls fsync, then clears the row. While a
row is pending, an audit requires the exact completed log, even if the
pending line is only a failed attempt. A direct observer cannot advance
the book until resume has acknowledged the row. Before acknowledgement
the writer reads back the exact appended suffix. A silent short write
leaves the pending row available for recovery. A conflicting suffix
requires investigation and is never overwritten automatically.

#### Check storage before resuming

Open **복구 후 남는 수집 한도** in the private monitor. With a verified
poll log, the same `recovery_capacity` object appears in the monitor's
`--check` output and in an offline `paper_room_reopen` inspection.
The numbers describe row limits at verification time. They cannot
establish free disk space, provider overlap, forecast eligibility or
permission to operate. Refresh after a pause or before a restart.

* `next_poll_slot_ms` is the UTC start of the later of the current
  five-minute slot and the slot following the last attempt. A failed
  poll advances the attempt time while the last observed close stays
  fixed. A same-slot retry consumes an additional log row.
* `backfill_bars` counts missing candles strictly between that last
  close and the next eligible close. Each needs a row in addition to
  the next observation. No historical news or votes are added.
* `remaining_bars` includes space needed for backfill. The limit is
  10,000 candles including warm-up. `remaining_attempts` counts unused
  rows in the 40,000-line poll log.
* `poll_slots` is the smaller of unused log rows and remaining candle
  space after backfill, floored at zero. `retry_slots` reserves two
  log rows per scheduled poll. The 289-poll invocation limit still applies.
* `remaining_supervision_rows` is separate. All rows across sessions
  consume space in the shared 40,000-line log. A null value means this
  log was absent or could not be verified. A full log stops the session
  writer even when the observer has space.

The resume writer checks the requested batch before a public read and
rechecks candle space before each attempt after waiting. The integrated
session invokes resume one poll at a time. A capacity stop keeps earlier
commits and adds no failure for a request never sent. The observer also
enforces the hard limit in its transaction. A market response still
has to overlap the stored history and pass the normal integrity checks.
Never truncate a history to make space.

For example, with 9,998 stored candles and one missed close, a single
new observation can fill both remaining rows. Two scheduled polls would
need three rows. If a second close is missed, even one new poll no
longer fits. Save the stopped session and use a fresh book for any new
run. Keep the histories separate.

#### Recover a longer price gap

The normal poll asks for 220 recent BTCUSDT candles. With a forming
candle in the response, only 219 may be closed. The observer requires
overlap with the last stored candle. A longer outage can leave enough
book space but no overlap. Default collection still stops the append
with `NO_RECOVERY_OVERLAP`.

For a stopped room, inspect it offline and retain a backup and its
independent checkpoints first. To request a single public recovery
cycle using the existing venue and session, use the normal reopen
arguments with `--bridge-gap`. Keep the new output private and separate.

```sh
umask 077
set -C
python -m agents.paper_room_reopen ../day-two --initial ../results/start.json \
  --latest ../results/cycles-01.jsonl --public --cycles 1 --bridge-gap \
  > ../results/recovery-01.jsonl
```

Use `--first` only if startup is still the latest trusted result.
The same option works with `paper_room_session` for one public cycle
and `paper_room_resume` for one observer-only public poll. Do not mix
writers. The option cannot run with `--retry-once`, a multi-cycle
request or offline repair. A poll that already overlaps requires no
additional pages. The option does not persist across commands.

1. Check capacity, the current completed candle and its UTC window.
2. If the current page does not overlap, request at most two earlier
   pages of 224 five-minute candles from the same public venue. Reuse
   the seed reader's fixed URLs, response limits and candle validation.
   Each page overlaps its newer neighbor by eight identical normalized
   candles and contributes 216 older candles. Require at least eight
   candles of overlap with the book for this extended read.
3. Recheck the deadline before and after each request and after assembly.
   Reject malformed or incomplete pages with `INVALID_RECOVERY_PAGE`.
   Reject a disagreement at either join or anywhere in the stored
   overlap with `REVISED_CLOSED_CANDLE`. All stored prices must agree
   in the final transaction before committing.
4. Replay the existing paper rules and risk checks. Only the newest
   candle receives an observation. Earlier prices can change simulated
   fills during replay. These fills cannot demonstrate timely execution.
   Missed news, forecasts and supervision receipts remain missing.
   Inspect the saved result and the new coverage counts before continuing.

With 219 closed candles, up to 643 five-minute steps between the old
and new close fit this bound. At 644 steps the observer records a
failed poll without requesting older pages. Smaller responses reduce
this range. A failure never authorizes replacement of a stored candle.

Offline replay used saved Bybit and OKX candles with reconstructed
responses and synthetic news. At 219, 300, 427, 428, 576 and 643 steps,
each recovered history matched its input and each final observation
matched a single wide response byte for byte. Both 644-step tests
refused recovery. A separate supervised 576-step restart recorded
one new forecast, 575 missed checks and one consecutive check. These
tests do not measure live historical endpoint availability.

#### Finish a pending write without a new poll

After an interruption, use the same files and venue. To finish a
committed local write and stop without making new requests, run

```sh
python -m agents.paper_room_resume ../room.sqlite ../room.jsonl --provider bybit --recover-only
```

This mode works at the 10,000-candle or 40,000-attempt limit. It
reserves no new slots. It does not wait for a candle, query a feed,
append a new observation or issue a vote. Stop the existing collector
before using it. The file locks, venue, audit, capacity and clock checks
still apply. The CLI rejects `--public`, `--polls` and `--retry-once` in
combination with `--recover-only`.

| Recovery result | Meaning |
| --- | --- |
| `RESTORED` | The exact missing suffix was appended, synced and acknowledged. |
| `ACKNOWLEDGED` | The full line was already present. No bytes were appended. |
| `NO_PENDING` | The files reconciled with no staged write to finish. |

Read the JSON result together with the exit code. A verified recovery
summary with exit 2 means the last poll failed. Both coverage counters
remain reset. With exit 0 the last poll succeeded at its recorded time.
Neither establishes that prices are current. Missing output or a
validation error requires investigation. Recheck session readiness
and any forecast journal separately with the monitor and its saved
checkpoint. This command only reconciles the book and poll log.

Use the original `--public` mode when collecting more observations. It
reserves space for new polls before performing repairs. Both modes
check the original bytes and any partial line against the pending row,
build a temporary candidate in a private directory beside the log, and
run the full audit, venue, capacity and clock checks before appending
only missing bytes. Allow free space for one copy of the log.
The summary field `restored_bytes` is null when no row was pending,
zero when the line was already complete, or the number of bytes added.
In public mode, restored attempts count toward `prior_attempts`, separate
from new polls. Offline mode reports the total `attempts` after repair
and always reports zero `new_polls`.

A local drill forced a process exit at six points in the append of a
successful observation and again for a failed request. The stops covered
zero bytes, one byte, 31 bytes, half the line, the missing final newline
and a completed sync before acknowledgement. All twelve repaired logs
and audit reports matched uninterrupted runs. Repeating offline recovery
left both files unchanged in every case.

A synthetic 10,000-candle session retained 31 bytes of its final line.
Online resume stopped at the capacity check. Offline recovery restored
the remaining 2,877 bytes. A second recovery left both files identical.
Replaying the 9,946 recorded forecasts reproduced the original monitor
response byte for byte. A separate fixture with 40,000 attempts ended
in a failed poll. Repair preserved that failure, the stale market state
and zero uninterrupted market and news coverage.

This cannot recover attempts lost before a commit or missing lines from
older versions or stdout collectors. On any conflict preserve both files
and investigate. Tests cover process interruption on a local filesystem.
Power loss, damaged storage and hostile modification are outside that
evidence.

### Field handover check

On 2026-12-20 the older two-source Bybit session lost news coverage at
04:45 UTC. The collector stopped between polls after 24 attempts.
Its successor preserved the exact first 24 lines. The next poll at
04:50 UTC recorded both CoinDesk and the backup feed as usable, with
Cointelegraph still stale. The audit showed 24 observations, one old
failure, one previously backfilled candle, zero duplicates and 16
uninterrupted market observations. News coverage restarted at one.
This checks a handover only. It does not establish a continuous day.

## Register a fixed-window experiment

The trial CLI locks the existing three-model review against the rule book
and passive allocation. Both books use the existing walk-forward procedure.
The first seven days train the models. Each of three successive seven-day
test windows uses only its preceding seven days for training. No bars after
the training cutoff enter that fit. The first evaluation day is specified
at UTC midnight. Register before it begins or after the entire window has
closed. In the latter case the plan is permanently labeled historical.

```sh
umask 077
python -m agents.paper_room_trial register ../trial.json 2026-12-21
# Retain the printed digest and plan in a separate, dated review record.
# After the last test bar closes, run with that recorded PLAN_SHA.
python -m agents.paper_room_trial capture ../trial.json "$PLAN_SHA" ../prices.json --public
# Retain the first capture's printed ARCHIVE_SHA before examining results.
python -m agents.paper_room_trial score ../trial.json "$PLAN_SHA" ../prices.json "$ARCHIVE_SHA"
```

Each artifact must use a new path. Keep raw prices outside the repository.
Capture is the only network step. It reads nine fixed Bybit linear BTCUSDT
pages of 896 five-minute candles. V225 checks the source and exact time
intervals are enforced across all 8,064 completed bars. The archive retains
raw responses and capture time. Offline scoring checks both file digests,
the complete registered settings and source hashes, the archive binding and
the candle windows again. Replay with the original source revision and file
line endings. Record any replacement experiment separately.

The model-reviewed book is the preselected candidate. Each base and
double-cost window must meet the existing performance and risk checks,
beat passive exposure and improve on the rules. Every model must beat
training-frequency Brier scores on all windows with complete coverage.
Require 30 closed trades per window and at least 100 total per cost scenario.
The latter matches the minimum sample size in the V192 evidence gate.
Different scenarios may not pool counts. Comparator failures are separately
reported. A comparator cannot replace a failed candidate.

Exit 2 indicates a completed, blocked screen. Exit 0 permits further review.
Neither the file hashes nor local timestamps prove the data's origin,
uniqueness of experiments or that no one previously inspected these prices.
The future-window test also replays historical opens after collection.
Separate real-time observation and independent review remain necessary.
No result grants execution permissions.

### Registered periods

Day ranges include the first date and exclude the last date, in UTC.

| Plan | Training begins | Evaluation | Plan SHA-256 |
| --- | --- | --- | --- |
| [Historical](paper_room_trials/historical-2026-09.json) | 2026-09-01 | 2026-09-08 to 2026-09-29 | `cc407211636903f1d17b76cba4d8f665db74d50d0bd5af6dc6a173f1067903ff` |
| [Future window](paper_room_trials/forward-2026-12.json) | 2026-12-14 | 2026-12-21 to 2027-01-11 | `23168ffeb2e3b6cca69d45663ce45849b11729ac0ef4d96f484912113e924798` |

### September historical result

The plan and evaluator were pushed in `07cb6d4` before the September
capture on 2026-12-20 at 03:30:51 UTC. Archive SHA-256
`4bba0244e67324e7dec5d5754a1451403a1e4d02a8bd40cefd79f3ff3721d843`.
Parsed walk-forward input SHA-256
`7018a76de16d7af33669510971d38b3d23075ce43ddac8ececd6ef0e838db940`.
Two offline runs on the same capture produced byte-identical reports
with SHA-256 `6dd84fa594b4202c4b46f411d585140befafe666a3231bd8cb6e6965dcae618a`.

| Test week starting UTC | Rules trades | Rules base | Rules double cost | Passive base | Reviewed trades |
| --- | ---: | ---: | ---: | ---: | ---: |
| Sep 8 | 33 | −0.854% | −1.507% | −0.128% | 0 |
| Sep 15 | 38 | −0.272% | −0.955% | +1.057% | 0 |
| Sep 22 | 31 | −1.133% | −1.725% | −0.348% | 0 |

**Blocked.** Every baseline window lost money and trailed passive exposure
under both cost assumptions. Each model scored 287 non-overlapping
forecasts per week. ORBIT alone beat the class-frequency benchmark in
week one, all three did in week two, and none did in week three. None
issued a directional vote on the scored windows. The candidate stayed
flat and failed the sample and return requirements. These prices have now
been inspected. The registered future window remains unevaluated.

### Registered daily refits and delayed execution

The parent study refits weekly and uses the open immediately following
the signal candle. A real observer receives that candle after this open.
The optional delay supplement checks the same captured series under
the daily refit schedule and the delayed simulator. Both protocols
evaluate the same candidate. These are paired checks on one sample.

Commit `22671b2` fixed both supplements on 2026-12-20 UTC before the
forward test and before running the supplemental September replay.
The supplements reference the original plan digests above and pin nine
additional source files. Keep the registration commit available for
replay if code later changes. The score command checks both protocols,
the capture digest and the decoded candle series against the parent's
result. It has no download path. A new supplement to a future plan
must be registered before the first test candle.

| Supplement | SHA-256 |
| --- | --- |
| [September historical](paper_room_trials/delayed/historical-2026-09.json) | `5116f67e9b018ea917e81bdebeae6abdd167817d31f3ae80b54d2b70c390e66d` |
| [December forward](paper_room_trials/delayed/forward-2026-12.json) | `06d0ca7dc6ca913e10e1b12286c6fdd36b63e23de194d95faee7f703b105bb1a` |

For the forward study, wait for 2027-01-11 00:00 UTC and use the exact
archive and digest retained by the parent capture procedure. The
following commands assume the parent archive path is in `ARCHIVE`
and its independently saved digest is in `ARCHIVE_SHA`.

```sh
PLAN=docs/paper_room_trials/forward-2026-12.json
PLAN_SHA=23168ffeb2e3b6cca69d45663ce45849b11729ac0ef4d96f484912113e924798
EXTRA=docs/paper_room_trials/delayed/forward-2026-12.json
EXTRA_SHA=06d0ca7dc6ca913e10e1b12286c6fdd36b63e23de194d95faee7f703b105bb1a
python -m agents.paper_room_delay_trial score "$PLAN" "$PLAN_SHA" \
  "$EXTRA" "$EXTRA_SHA" "$ARCHIVE" "$ARCHIVE_SHA"
python -m agents.paper_room_monitor ../bybit.sqlite --check \
  --trial "$PLAN" "$PLAN_SHA" "$ARCHIVE" "$ARCHIVE_SHA" \
  --delay-supplement "$EXTRA" "$EXTRA_SHA"
```

Omit `--check` for the local monitor. Open **등록 전략 · 일별 재학습과
체결 지연 검증**. The monitor recomputes the study once at startup,
reports the original screen separately and uses the combined screen
for the strategy check. A different venue hides the period tables and
fails that check. Without the supplement, `--trial` retains the original
weekly study. Neither command approves operation. The study CLI exits
2 for a blocked report or invalid inputs. Only a completed evaluation
prints a JSON report. Exit 0 still requires review.

#### Conditions fixed before the forward window

- Begin flat in each of three weekly simulations and in a separate
  continuous 21-day simulation. Each daily fit uses the preceding
  2,016 bars. Require the 21 fit digests in both paths to match and
  the first fit each week to match the parent study.
- Assume market receipts 15 seconds and votes 60 seconds after close.
  A decision on candle i uses the open at i+2. No terminal liquidation
  is added to the active books. Apply the full delayed execution check
  in each period under standard and doubled costs, including improvement
  over the rule control and at least 30 closed trades per book per week.
  Require 100 reviewed closes across weeks and 100 in the continuous
  run for each cost scenario. Never combine these sample counts.
- The passive control sizes 10% of starting equity at the first
  signal close, buys at the third candle's open and sells at the last
  open. Capacity uses the volumes two candles before each fill.
  A rejected purchase or sale, an unsettled candidate or nonpositive
  excess return blocks that comparison.
- Require each trader's Brier score to beat its own training frequency
  by more than 1e−12 on all seven starting offsets in every period.
  Use complete scored windows only, from open i+2 to open i+8.
  A missing forecast for any eligible window fails its offset.
  The offsets overlap and do not supply seven independent trials.
- Historical timing or a blocked parent study always blocks the
  combined screen. Hypothetical receipt times cannot establish
  actual feed reliability or exchange fills.

#### September delay replay

Same capture and input digests as the parent. Delay report SHA-256
`ecf0bcb68e14c5789166eeebdc73581b487957174c83de3d63129bb539cfd1a7`.
Each return pair gives standard and doubled costs. The last column
counts starting offsets that failed the forecasting requirement.

| Period UTC | Rule closes | Rules | Passive | Reviewed closes | Failed offsets ATLAS / ORBIT / ECHO |
| --- | ---: | ---: | ---: | ---: | ---: |
| Sep 8–14 | 31 | −0.662% / −1.245% | −0.128% / −0.147% | 0 | 5 / 3 / 3 |
| Sep 15–21 | 36 | −0.359% / −1.038% | +1.047% / +1.027% | 0 | 2 / 1 / 2 |
| Sep 22–28 | 29 | −1.053% / −1.615% | −0.339% / −0.358% | 0 | 7 / 7 / 7 |
| Continuous | 96 | −2.061% / −3.848% | +0.553% / +0.534% | 0 | 4 / 3 / 6 |

**Blocked.** All reviewed books stayed flat. The third week's rule
control also missed the sample minimum. Recomputing the eight passive
returns from CSV prices with decimal arithmetic matched within 1e−12.
A separate calculation of all 84 loss differences from daily model
outputs and training labels matched within 3e−15.

## Explain the panel's abstentions

Run `python -m agents.paper_room_review path/to/btc.csv` with the same V244
input as the walk-forward study. This offline analysis reproduces the
existing training digests, base-cost rule summaries, forecast counts and
Brier scores before reporting the reasons for model votes. It does not
change either registered plan. The CLI exit status indicates whether the
analysis ran. Check `walk_forward_screen` separately for the study result.

- `entry_intents` counts actual BUY intents in the base-cost rule book
  after position, cooldown and risk checks. The last intent may still be
  pending and a subsequent fill may be rejected.
- `reviewed_book_vetoes` counts model abstentions in the separate reviewed
  simulation. Its position can differ from the rule book. A long signal
  during a rule position can trigger another abstention in a flat book.
- `rule_outcomes` groups the rule book's realized P&L by whether the panel
  agreed at the original entry decision. Rejected, pending and open entries
  do not contribute to closed results. These groups describe the original
  trades. Their sums cannot predict how a different policy would perform.

| Inspected window | Rule intents | Reviewed book vetoes | Model confirmations | Closed rule wins / losses | Highest estimated LONG probability at entry |
| --- | ---: | ---: | ---: | ---: | ---: |
| September trial | 102 | 234 | 0 | 25 / 77 | 28.54% |
| October study | 113 | 224 | 0 | 23 / 90 | 20.73% |
| 5,999-bar development study | 88 | 167 | 0 | 21 / 66 | 34.32% |

Each study uses its own training week and three windows. September and
October had a neutral top class for every model at every rule entry.
On the development study, ORBIT issued five SHORT votes at entry intents.
One intent in that study did not yield a closed round trip. None of these
results supports threshold changes or a claim that the models selectively
avoid losing trades.

With `--training-btc`, expand the monitor's model history to see a
retrospective reconstruction using the supplied panel. A missing participant
disables the advisory display while the separately verified book remains
available. Every vote uses candles available through its own decision.
The score compares probabilities with the observed class over a 30-minute
interval from the next open to the seventh open. The first scoring window
starts at the first logged decision. The window advances by seven bars.
Only completed windows count. Missing forecast inputs have no score.
Backfilled decisions are excluded, any scoring window touching a missing
observation is skipped and trades spanning missing observations are grouped
separately. The display is not an archive of forecasts actually made in
real time. The ledger never consumes these opinions.

## Independent cost forecasts

Run `python -m agents.paper_room_cost_forecast path/to/btc.csv` to evaluate
a separate CPU-only diagnostic using the same three chronological windows
and the preceding 2,016 bars of training for each. This analysis never
proposes a position. It leaves the registered model, risk policy, future
trial and operator decisions unchanged.

At each sampled candle close, ask three binary questions for a fixed
30-minute holding period. Did price rise from the next open to the
seventh open? Would selling at that open have realized positive P&L
after both legs' simulated costs? Would P&L still be positive after
doubling those costs? Price ties and zero P&L are not positive.

Use V145 fills and V149 accounting for a separate 10% allocation from
10,000 USDT per example. Apply the entry cap and the prior-volume limit
on both scenarios. Reject the whole example on a failed fill. Report
exclusions for training and testing separately. The resulting scores
describe fillable examples only. These examples have no tactical exits
or portfolio state and cannot measure strategy returns.

Each trader partitions its training examples by direction and above-median
activity. Thresholds come exclusively from that trader's valid inputs.

| Trader | Direction | Activity |
| --- | --- | --- |
| ATLAS | Close relative to its 20-bar average | Sum of absolute fractional returns over 20 bars |
| ORBIT | Candle body sign | Capped volume relative to the preceding 20-bar average |
| ECHO | Close relative to prior channel midpoint | Prior 20-bar high/low range as a fraction of the low |

A state estimate uses observed event counts plus 30 observations at the
trader's overall training frequencies. Shared weights preserve the nested
event probabilities. Require 100 valid training examples and a previously
seen state. A missing estimate withholds the equal-weight panel. Use one
example every seven bars for both training and scoring, with all outcomes
contained in their respective windows. Overlapping indicator histories
and changing market conditions can still induce dependence.

**Fixed screen before evaluating the inspected histories.** The sole
candidate is the equal-weight mean of the three traders. Each of the
three binary Brier scores must be strictly lower than that of the
corresponding training event rate in every fold. Require no training
fill exclusions and complete test coverage. Individual results use the
same realized outcomes for the forecast and benchmark within each score.
Exit 2 indicates a blocked screen. Exit 0 permits further research only.
Previously inspected September, October and development inputs remain
development evidence. No thresholds are selected on the test windows.

### Cost forecast development results

The estimator and screen were committed as `89f6d81` before running the
three previously inspected datasets. There were 2,415 scored windows
with no test or training fill exclusions. Counts below refer to folds
with a strictly better binary Brier score than the training frequency.
Each column has three comparisons per dataset.

| Data | Windows | Price rise | Base net positive | Double-cost net positive | Screen |
| --- | ---: | ---: | ---: | ---: | --- |
| September | 861 | 3/3 | 3/3 | 3/3 | Review required |
| October | 987 | 2/3 | 3/3 | 3/3 | Blocked |
| Development | 567 | 2/3 | 2/3 | 2/3 | Blocked |

**Post hoc sensitivity check.** After seeing these scores, we added
`day_sensitivity` to omit each UTC decision day in turn, retaining the
original probabilities and training baseline. All earlier result fields
were identical on rerun. Of 27 target-by-fold comparisons, 23 favored the
panel. Only 19 remained positive after every single-day omission. For
example, in the third September fold the price-rise improvement was
0.001510 before omission and fell to −0.000567 in the weakest omission.
This diagnostic is undefined with fewer than two scored days. It does
not affect the screen or provide a statistical confidence interval.

The three targets share prices, and adjacent folds reuse past observations
for training. Do not interpret the counts as independent trials, trading
win rates or profitability. The candidate remains offline and blocked
from promotion. No new thresholds were selected from these results.

## Save local forecasts before the scored interval

The optional forecast journal records the three original advisory models'
votes, probabilities and peer reviews in a separate SQLite file. The
observer keeps running independently. Use the observer's complete private
poll log and the same venue's V244 training CSV, with the overlap and
24-hour model lifetime described above. Keep all four files private and
use distinct paths. No command here requests market data or sends orders.

```sh
umask 077
python -m agents.paper_room_forward_votes record ../room.sqlite ../room.jsonl ../votes.sqlite ../btc.csv --samples 12
python -m agents.paper_room_forward_votes inspect ../room.sqlite ../room.jsonl ../votes.sqlite ../btc.csv
python -m agents.paper_room_monitor ../room.sqlite --poll-log ../room.jsonl --training-btc ../btc.csv --vote-journal ../votes.sqlite
```

Run the monitor in another terminal if recording is still underway.
Record attempts run immediately and then target 60 seconds after each
UTC five-minute boundary. A delay writing the previous result can
leave the current slot open. The recorder uses it once, provided the
60-second offset has passed. Otherwise it waits until the offset.
Each invocation accepts 1–288 scheduled samples. Choose a count that
fits the remaining model lifetime. A failed sample prints
`UNVERIFIED` and makes the recorder exit nonzero after the run. It cannot
fill in missed forecasts. Repeating a current record is idempotent.
Inspection opens both databases read-only.

If the collector sometimes finishes after the recorder starts, add
`--wait-for-poll` to `record`. When the verified market log ends with
a success and the last observed candle is exactly one slot behind,
the recorder can wait ten seconds for the local files to advance. It
then rechecks the same signal once. Both reads must match the trusted
history, including the observer prefix read before waiting. The recorder
uses the actual issuance time. It never requests prices or revises
a prior forecast. The option leaves the public collector retry policy
unchanged.

The recorder emits one result per scheduled sample. A wait adds
`waited_for_poll: true` to that result. No second read starts if the
slot has closed, the clock regressed or ten seconds did not elapse.
An unsuccessful market poll, a larger gap or an audit error does not
trigger a wait. A failure yields no new checkpoint. Keep the last
successful checkpoint for the next attempt.

On 2026-12-20 an offline test withheld the latest successful observation
and its corresponding vote on private copies of the Bybit and OKX sessions.
With a simulated clock, the first read ran ten seconds before the original
issuance time. Restoring the original observation during the wait reproduced
the exact saved vote and checkpoint on both copies. Another read yielded
a duplicate and left the totals at 114 and 107 forecasts respectively.
The original sessions were untouched. This test supplies no additional
elapsed collection time.

A successful write requires an audited observation, a successful latest
poll and matching training history. For signal candle index i, the
observer reads the completed candle after open i+1 has already passed.
Record before open i+2. Evaluate the existing probabilities against
the move from open i+2 to open i+8. This is a delayed-start test of the
original model, which was trained for opens i+1 to i+7. The journal uses
the original ±0.19% classification band. It reports forecast quality only.
Wait for candle i+8 to close before scoring, and exclude the window if
any observation from i through i+8 was missing.

The recorder can save opinions every bar. Score only every seventh
signal starting with the first saved forecast. This keeps the 30-minute
target intervals disjoint. A missed slot never moves the grid. A slot
still open for recording is reported separately. Missing predictions
do not receive a fabricated score. The monitor separates the recorded
series from the retrospective analysis and hides unverifiable journal
results without changing the independently audited book.

Each payload links to the prior payload and its observer snapshot. The
journal head and row count update in the same transaction. Verification
replays each opinion using its original history prefix and checks that it
matches before scoring stored probabilities. These local consistency
checks cannot authenticate wall clocks, prevent replacement of an entire
database or prove independent out-of-sample performance.

### Forecast consistency during concurrent collection

The recorder keeps a separate read-only SQLite connection to compare
the observer's data version before and after analysis, including commits
to a write-ahead log. It also checks the identities, sizes and modification
times of the book and JSONL file. The observer can continue to commit.
If the inputs changed, a new vote and journal head roll back together.
A duplicate attempt also needs the same inputs. Any such conflict reports
`UNVERIFIED`. Re-evaluate only while the original time window is still
open. The issue time must be at least the time sampled for journal
verification. The recorder checks the clock again after the final input
check, including when confirming a duplicate.

A reader can hold a shared lock even after the recorder begins its
write transaction. At commit the recorder disables SQLite's internal
lock wait. If a reader blocks that commit with `SQLITE_BUSY`, the
recorder retries the same pending transaction with a three-second wait
budget. Each retry checks the observer, poll log and clock again. The
issue time and payload stay fixed. A clock rollback, reaching the next
entry open, an input change or a persistent lock aborts the write.
Only a successful commit publishes the verified vote head to the
session checkpoint.

During replay the latest logged market attempt at or before the stored
forecast time must have succeeded. Equal timestamps follow poll log
order. A later recovery cannot validate a vote issued during a failure.
An outage after a valid issue time does not invalidate that earlier vote.
The full timeline stays local and is excluded from the monitor response.
An unverifiable existing vote blocks further appends. Preserve the files
for inspection instead of rewriting that vote.

The private monitor (including `--check`) and journal inspection also
watch the observer inputs through replay. A changed book or poll log
invalidates the whole read. The HTTP endpoint returns an empty 503
without advancing its verified checkpoint. On retry, a recorded market
outage marks the last known decision stale. A change limited to the
journal during scoring invalidates only the forecasts in the monitor.
The independent market ledger remains visible, and the delayed comparison
is hidden until the next successful read. Journal inspection fails in
either case. Retry against the complete files. Use regular, single-link
files for all watched inputs. The monitor measures the age again after
journal replay to cover expiry while scoring.

The recording window closes exactly five minutes after the signal bar
closes (UTC). Journal inspection and the monitor use the time at the end
of replay, even if the read began just before that deadline. A market
poll failure alone does not close the window early. A retry in the same
slot can still record the forecast. If the slot stays empty through the
deadline, the delayed comparison counts a missing record and stays
blocked. Only slots on the seven-bar scoring grid also count as missing
in the pooled results and the corresponding daily fit. Previously saved
forecasts still need observed prices to settle. No score is imputed.

A stale browser asks for another check instead of deciding locally
whether a pending write succeeded. Refresh to confirm the journal state.
If the server clock moves backwards during replay, the read fails even
when the same clock reading invalidates a supervision receipt. The
monitor does not advance the verified vote checkpoint on that failure.

A local stress run interleaved HTTP reads with 41 synthetic observations,
41 votes and ten injected market failures. After the final failure, all
41 votes reconciled and the server reported stale market data. Concurrent
HTTP reads included empty 503 responses. This accelerated test supplies
no elapsed field time.

These are optimistic checks across separate files. They do not make
the observer and recorder a single atomic transaction or prove the
clock at durable commit. Recheck the journal against the latest complete
log after interruptions. A new commit after the last verification can
only be observed by a subsequent read.

### Audit the time left in each five-minute window

Forecast inspection and monitor `--check` report `forecast_timing`. A
supervised monitor and the standalone supervision checker also report
`check_timing` inside the supervision summary. An independently pinned
archive replay includes both under `at_close`.

| Summary | First stage | Second stage | Population |
| --- | --- | --- | --- |
| `forecast_timing` | Signal close to original observation | Observation to forecast issuance | Every verified journal record across all fits, including off-grid signals |
| `check_timing` | Signal close to issuance | Issuance to successful check | Every verified receipt for this session, including successes before interruptions |

These populations can start at different times. Never subtract one
distribution from the other. Each row uses timestamps from the same
signal. The observation follows the public data and news reads. Issuance
precedes the SQLite write. Scheduled waits, processing and retries can
contribute to these intervals. They cannot isolate model runtime, measure
durable commit time or establish execution speed.

`latest` and `tightest` identify signal opens in milliseconds and give
both stages, total elapsed time and remaining time in integer microseconds.
Both use the same deadline five minutes after signal close. Equal minimum
margins retain the earliest signal. `p95_elapsed_us` is the value at rank
ceil(0.95 × samples) in ascending order. A single sample supplies its own
percentile. The private monitor links the tightest signal to the chart
when that candle is still visible.

Backfills, skipped or still-open recording slots and failed checks supply
no timing samples. Read the every-bar delayed comparison and supervision
gap counts alongside the timings. An empty verified subset gives no timing
summary. A failed journal check withholds both summaries. A failed receipt
check leaves independently verified forecast times available. The display
hides supervision timing on stale data. These historical diagnostics do
not change any approval condition.

### Inspect the last recorded meeting

Journal inspection and the private monitor now include `last_meeting`.
The monitor's saved meeting section shows the rule proposal, three votes,
the basis of each vote, peer support and opposition, and the panel's
conclusion. It uses the original recorded signal bar, observation and
issuance times. If a newer bar has arrived, the section labels the meeting
as earlier. The separate current advisory section uses the latest bar.
Neither view changes an existing receipt or the rule ledger.

The monitor, recorder and delayed research comparison give the local
classifiers a read-only sequence of candle mappings. No classifier can
edit the OHLCV fields through this interface. The panel receives only
the rule proposal and veto flag from the meeting. Daily predictions use
the 55-bar window ending at the signal and the fit in effect at that
time. Fixed panels still verify overlap with their original training tail.

A separate check recomputes the three softmax probabilities from each
trader's fitted coefficients and features, using accurate summation and
an absolute tolerance of 1e-12. It also requires the same vote and reason
from the recomputed probabilities. The trader name, sample count,
training cutoff and panel digest must match the fitted model. It groups
votes by direction, then verifies all peer lists, veto precedence and
the final decision. These checks run before journal insertion, during
journal verification and on current and historical monitor opinions.
They share the feature functions and fitted weights. They detect an
inconsistent prediction but cannot establish training quality, statistical
independence or out-of-sample performance. The frozen trial code is
unchanged.

Under the existing panel policy a risk veto, unavailable evidence or
opposing directional votes prevents confirmation. A neutral vote supplies
no directional support. Two matching votes can confirm a directional
proposal only when no higher-priority restriction applies. The model
review can withhold entries in the separate delayed simulation. It
cannot create a new trade or cancel an exit. On model failure or a
disputed result, the recorder cannot advance with that result. A failed
journal verification clears the displayed minutes and scores. The
separately audited rule ledger remains visible. This UI shows structured
votes and cross-reviews, with no generated dialogue or external inference.

### Explain abstentions and compare trader contributions

In the monitor, expand **저장한 회의 결과와 트레이더별 기여도** under
**사전 기록한 예측**. The fit selector switches between the full journal
and one training period. The same `contributions` object is available
in the verified forecast inspection report and its `fit_scores` entries.

* `decisions` counts each recorded meeting once. Confirmations retain
  their direction. Risk veto, incomplete evidence and disagreement retain
  their priority. Only the remaining unconfirmed meetings are split by
  the audited rule proposal. `NO_PROPOSAL` means the rule chose WAIT.
  `TOO_FEW_SUPPORTERS` means fewer than two traders backed the proposed
  direction. The latter count includes both zero and one supporter.
* `ballots` counts each trader's directional votes and individual reasons
  for waiting. Missing count keys mean zero. Each trader's counts sum
  to `recorded`, including meetings without a mature outcome.
* `scored` is the number of mature delayed outcomes with all three
  probability vectors. A WAIT ballot can still supply probabilities.
  `incomplete` counts other mature outcomes. The scoring grid and its
  gap checks apply across refits. Pending outcomes contribute no loss.

For each complete window, average the three probability vectors and
sum the squared differences from the observed three-class indicator.
`mean_probability_brier` averages this loss over windows with equal
weight per observation. `frequency_brier` uses training frequencies
from the fit that issued each forecast on exactly those windows, when
available. For each trader, `without_minus_all` averages the Brier loss
of the remaining pair's mean forecast minus the loss of the full mean.
A positive difference indicates lower error with that trader included.
An empty comparison yields null scores. This calculation never retrains
models, changes votes, updates the paper book or affects screening.

Offline cross-check of BTCUSDT five-minute journals through the
2026-12-20 16:00 UTC poll, with differences rounded to six decimals

| Venue | Recorded | No proposal | Too few supporters | Scored | ATLAS | ORBIT | ECHO |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Bybit | 147 | 137 | 10 | 20 | -0.000034 | -0.001208 | +0.001369 |
| OKX | 140 | 130 | 10 | 19 | -0.000089 | -0.001214 | +0.001508 |

All 861 ballots were abstentions in this snapshot. The 20 directional
proposals received zero supporting votes. These short, overlapping
venue histories and complete-case comparisons cannot establish model
superiority, profitability or release readiness.

### Trace the last recorded directional proposal

Open **마지막 상승·하락 원안의 판단 근거** under **사전 기록한 예측**.
The same `last_proposal` appears in the verified inspection report and
each `fit_scores` entry. Select the full journal or an individual fit.
Only the latest saved LONG or SHORT rule verdict in that scope counts.
A later WAIT meeting leaves it intact. No qualifying record yields null
and hides the section. Each result carries the original signal time,
issue time, training digest, panel decision and individual ballots.
Use **차트** when the signal is still in the chart window.

Each trader compares the proposal probability p to the highest other
probability q. Break ties in LONG, SHORT, WAIT order. WAIT here is the
neutral price class. A trader can also abstain when a directional class
leads. The two shortfalls, in percentage points, are
`100 max(0, 0.50 − p)` and `100 max(0, 0.10 − (p − q))`. Read each
separately. A trader backing the opposite direction can still meet
both thresholds for that opposite vote.

For each stored input x, multiply x by the difference between the
proposal and rival coefficients from the issuing fit. Add the intercept
difference. The sum must match `ln(p) − ln(q)` within 1e-12 absolute
or relative tolerance. Positive terms favor the proposal. These are
model contributions on the log scale. They cannot establish causality
or estimate returns. Missing predictions have a null contrast. Zero or
subnormal probabilities and unresolved numerical differences suppress
the terms and total. The existing ballots, scores, screening and paper
book are unchanged.

Offline comparison of 158 Bybit and 151 OKX BTCUSDT records through the
2026-12-20 16:55 UTC poll found 11 directional proposals per venue. Both
last proposed LONG on the candle opening at 16:50 UTC. All three traders
abstained on each venue. Values below use the stored probabilities.

| Venue | Trader | LONG | Strongest alternative | Probability shortfall (pp) | Margin shortfall (pp) | Log ratio |
| --- | --- | ---: | --- | ---: | ---: | ---: |
| Bybit | ATLAS | 28.49% | Neutral 39.97% | 21.51 | 21.48 | −0.3386 |
| Bybit | ORBIT | 27.34% | SHORT 36.39% | 22.66 | 19.06 | −0.2861 |
| Bybit | ECHO | 27.35% | Neutral 42.44% | 22.65 | 25.09 | −0.4394 |
| OKX | ATLAS | 28.35% | Neutral 40.16% | 21.65 | 21.81 | −0.3484 |
| OKX | ORBIT | 27.52% | SHORT 37.46% | 22.48 | 19.95 | −0.3085 |
| OKX | ECHO | 27.46% | Neutral 42.70% | 22.54 | 25.24 | −0.4415 |

For example, Bybit ORBIT's volume ratio contributed −0.1361, the
largest individual drag on the LONG comparison. Its leading SHORT
probability also fell below 50%. The final vote was WAIT.

### Isolate a failed local trader

If the optional review fails with a loaded panel, the monitor checks
ATLAS, ORBIT and ECHO individually. A failed worker batch may point to
an earlier candle. The remaining probes use the latest candle. An
unavailable panel can prevent these checks entirely. The probes cannot issue votes, supply a majority,
append forecasts or change paper positions. A successful recheck on the
latest candle cannot validate a previously disputed forecast.

| Diagnostic | Interpretation |
| --- | --- |
| CHECKED | This individual prediction agreed with the fitted model. |
| NO_EVIDENCE | A feature or fitted distribution was unavailable. |
| MISSING | The expected participant was absent. |
| INVALID | Duplicate participant or inconsistent model output. |
| UNAVAILABLE | The prediction could not finish. |
| TIMEOUT | The separate prediction process exceeded its five-second batch timeout. |

In one synthetic test, changing ORBIT's probabilities and vote turned
a disagreement into unanimous LONG support under the previous checks.
Another injected fault changed a chart candle's volume from 2,000 to
zero. Both now block forecast insertion. The chart retains its original
value and the other two traders can still be checked. The default mode handles ordinary
exceptions inside the same Python process.

### Run each local trader in its own process

Add `--isolate-traders` to the monitor (including `--check`) or the
forecast recorder and inspector. The monitor requires `--training-btc`.
This works with both fixed models and daily refits. Keep a single recorder
per journal. For example, to recheck a daily session without appending
anything, run

```sh
python -m agents.paper_room_forward_votes inspect ../room.sqlite ../room.jsonl ../votes.sqlite ../btc.csv --daily-refit --isolate-traders --expect-checkpoint "$PIN"
python -m agents.paper_room_monitor ../room.sqlite --poll-log ../room.jsonl --training-btc ../btc.csv --vote-journal ../votes.sqlite --daily-refit --isolate-traders --expect-checkpoint "$PIN" --check
```

The prediction phase starts three local Python processes concurrently. Each
receives its own models and the audited BTC candle series via stdin.
For each signal the worker selects the fit available at that time and
passes a read-only 55-bar window ending on the signal to the predictor.
Before accepting any part of a trader's response the parent checks the
entire batch, including signals with no journal entry and candles restored
after a gap. Checking a prediction on a recovered candle creates no
observation, vote record or score. The parent matches each signal to the
most recent training cutoff strictly before its open. A signal exactly on
the next cutoff still belongs to the earlier fit. A fixed model can
continue to verify its original records after expiry.

Each local response must be UTF-8 JSON with unique object keys, including
nested probability and coefficient records. Refit replies must use the
original model fields and integer cutoffs. Each prediction must match
the expected trader, timestamp, inputs, training count, probabilities,
decision and explanation. The parent checks both the independent softmax
calculation and the exact values produced by the original arithmetic.
The independent tolerance alone can admit tiny changes that break the
next journal replay. Numeric type and the sign of zero also matter when
encoding the journal. These checks also apply to inline meetings with a
fitted model. Only verified predictions reach peer review in isolated
mode. Each recorded discussion is checked again during journal replay.

A failed isolated trader has diagnostic scope `BATCH`. If the response
has the expected length and a particular row fails, `invalid_signal_ms`
identifies the expected candle from the audited input. The UI links it
to the chart when visible. A missing row, unreadable response, duplicate
key or timeout cannot reliably identify one candle. These failures carry
no candle link. Other traders still have their own latest-candle checks.
The report contains no raw worker output or exception text.

A timeout kills and reaps that child. A missing or corrupt result blocks
a new vote and leaves the observer book independent. The monitor hides
unverified scores and can show individual checks. A fresh request starts
fresh workers. There is no inline retry or partial vote. Forecast write
deadlines and checks for concurrent book changes still apply.

Use only trusted local code. The processes share the user's OS permissions.
The timeout applies to communication and execution after child creation.
The parent audits inputs and checks predictions independently. A long
daily monitor replay may also use the separate fitting helper described
below before prediction starts. The full request can take longer than five
seconds. The optional Chromium test uses `PAPER_TEST_WORKERS=1` to exercise
the timeout display and recovery.

### Verify a session after restart

Successful recorder events, journal inspections and monitor `--check`
reports with verified forecasts include a `checkpoint` string. It encodes
counts and digests for the ordered observations, exact poll log bytes and
vote chain. Keep the most recent verified value separately from the
session backups. It contains no access token and grants no permission.
The browser endpoint does not return this string.

Use the saved value as `PIN` with the original venue and training inputs.
For sessions using daily refits, keep `--daily-refit` on every invocation.

```sh
python -m agents.paper_room_forward_votes inspect ../room.sqlite ../room.jsonl ../votes.sqlite ../btc.csv --expect-checkpoint "$PIN"
python -m agents.paper_room_monitor ../room.sqlite --poll-log ../room.jsonl --training-btc ../btc.csv --vote-journal ../votes.sqlite --check --expect-checkpoint "$PIN"
```

The same flag works on `record` and the private monitor server. Histories
may grow. A recorder checks the previous successful checkpoint on each
subsequent attempt, even if an intervening attempt failed. A shortened
book, changed poll prefix or replaced vote chain blocks the new write.
A missing pinned journal is never created. The monitor rejects book or
poll conflicts and withholds unverifiable forecasts. Investigate before
restarting with different inputs. Only history through the trusted
checkpoint is protected across restarts. An operator who replaces the
checkpoint along with the backup can defeat this comparison. A valid
checkpoint makes no assertion about freshness or strategy performance.

## Check one paper session without serving a page

Use the same observer, log, training CSV and journal as the private monitor.
The optional four trial arguments are the original registration, its pinned
SHA-256, the local capture and its pinned SHA-256. Use the hashes recorded
at registration and capture. Scoring runs offline once at startup.

```sh
python -m agents.paper_room_monitor ../room.sqlite --check \
  --poll-log ../room.jsonl --training-btc ../btc.csv --vote-journal ../votes.sqlite \
  --trial "$PLAN" "$PLAN_SHA" "$ARCHIVE" "$ARCHIVE_SHA"
```

The command prints a JSON summary without raw candles, titles, predictions,
private URLs or file paths. Exit 2 means checks are outstanding. Exit 0
means the evidence is ready for human review only. Treat any other error
as unverified. Omit the trial or journal if unavailable. The corresponding
checks stay open. Omit `--check` to view the same checks in the local UI.
To include five-minute receipts, add
[`--supervision LOG SESSION`](#follow-supervision-in-the-private-monitor)
with a vote journal.

- Verify a current market observation. Count at least 289 distinct
  observations and 86,400 elapsed seconds in the current uninterrupted
  market streak. Backfill and failed polls reset both streaks.
- Track news separately. Require at least one usable feed on every poll
  for the same minimum duration and bar count. A healthy fallback counts.
  The UI still identifies partial coverage and fallback use. A same-bar
  retry can break coverage but only an insertion can restart it.
- Derive fill eligibility, cost, position and marked equity from the
  preceding intent, prior volume, next open and cash flows. Check protective
  exits, cooldown, exposure, daily stop and drawdown on every replayed bar,
  including backfill. Active loss limits and unfilled exits remain visible.
- Require a verified, unexpired journal within one bar of the observer,
  no missing scoring slots or market gaps and at least one completed
  interval scored by each model. This checks recording and scoring only.
- Require a matching venue and a registered future test that reaches
  review. Historical or failed screens cannot satisfy this condition.

Independent performance, physical-device recovery and operator review
remain separate requirements even if every local check passes. No result
authorizes unattended operation, strategy promotion or live orders.

### Continuous risk replay on inspected data

These are diagnostic runs of the existing rule book from the first
eligible decision to the end of each file. Each starts with 10,000 units.
There is no weekly reset or model veto. They do not change the registered
walk-forward experiment. Reproduce with `read_history` on each V244 file,
then `replay(rows, stress=stress, trace=True)` and
`verify_risk(run["timeline"], rows, stress=stress)` for both cost settings.

| File | Decision bars | Base return | Base max drawdown | Double-cost return | Double-cost max drawdown | First halted bar open (UTC) | Guarded bars |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| September | 8,010 | −3.103% | 3.164% | −5.016% | 5.023% | 2026-09-25 08:30 | 1,050 |
| October | 8,874 | −3.285% | 3.301% | −5.018% | 5.023% | 2026-10-25 16:55 | 1,813 |
| Development | 5,945 | −3.041% | 3.069% | −5.000% | 5.019% | 2026-12-19 00:35 | 314 |

All six cash and position traces reconciled. None of the base runs halted.
All three doubled-cost runs latched the 5% drawdown stop, generated no
further entry intents and finished flat. The threshold acts on a completed
bar and cannot guarantee a loss ceiling. All six net returns were negative.

## Refit advisory models across a day boundary

The initial training cutoff must precede the first observer decision.
A single 24-hour model therefore expires before a full uninterrupted day
can be demonstrated. To continue recording on the same book, opt into
`--daily-refit` on the recorder, inspector and monitor. Use the original
training CSV throughout. Wait for any existing recorder to finish before
starting another one on the same journal.

```sh
python -m agents.paper_room_forward_votes record ../room.sqlite ../room.jsonl ../votes.sqlite ../btc.csv --daily-refit --samples 12
python -m agents.paper_room_forward_votes inspect ../room.sqlite ../room.jsonl ../votes.sqlite ../btc.csv --daily-refit
python -m agents.paper_room_monitor ../room.sqlite --poll-log ../room.jsonl --training-btc ../btc.csv --vote-journal ../votes.sqlite --daily-refit
```

Each fit uses the most recent 2,016 completed candles through the fixed
cutoff. Cutoffs advance by 288 bars from the original training end,
regardless of outcomes, collection times or restarts. The signal one day
after the prior cutoff still uses that prior fit. The following signal
uses a fresh fit trained through the previous candle. Training still
excludes labels crossing the cutoff. Fit inputs may include reconciled
historical backfill. Forecasts require an actual observation and scoring
skips intervals with missing observations.

The first fit reproduces the original training digest. Each later
discussion retains its own training digest and per-agent cutoff. Reading
the journal replays each prediction with the fit available at that time.
The retrospective view selects the same chronological fits. A retrospective
spanning multiple fits has no single training digest. After the first new
fit is recorded, the fixed-only reader cannot verify the whole journal.

The invocation limit remains 288 attempts. A daily journal can extend
to the observer's finite history capacity of 10,000 candles including
54 warm-up bars. Full verification cost grows with the session. Cold
reconstruction of long sessions can exceed the browser timeout. Model
caching is process-local and keyed by the entire training window.

The score grid stays anchored to the first saved prediction. Aggregate
scores cover all valid windows across fits. The monitor also reports
the number of completed outcomes from the current fit. Until the new fit
has a stored prediction and a mature score, prior scores alone cannot
satisfy the recording check. Refits neither reset the paper book nor
change the registered weekly strategy evaluation.

### Check forecasts by the model in force at issuance

In **사전 기록한 예측**, use **트레이더 성적** to compare the pooled period
with an individual fit. Each option identifies the last training candle
by its UTC open. Refresh retains the selection by training digest, even
when a new fit appears. The meeting, last outcome and next scheduled
outcome above the selector continue to describe the full journal.
Unverified journals clear both the selector and the scores.

The monitor and journal inspector return `fit_scores` in chronological
order. Fixed models have one entry. Each entry reports all recorded
forecasts, while outcomes, gaps, pending results and missed forecasts
refer to the original seven-bar grid. A missing slot belongs to the
model that would have scored that signal. A result that matures after
a rollover belongs to the older model if it made the forecast. Periods
before the first vote have no scheduled scores. A newly fitted model
may have zero records.

**결과 확정** counts eligible realized labels. Individual score counts
also require a probability estimate. **채점 불가** identifies a fit with
realized labels but no estimates. **채점 대기** means no eligible label
has matured. A positive displayed improvement means lower Brier loss
than the delayed training frequencies on the same scored examples.
Pooled scores weight individual examples equally across refits. Training
windows overlap, so the fit breakdown supplies no independent performance
trials. It cannot choose a model, change a vote or release a strategy.

### Check whether a fit can produce two directional votes

In **트레이더 성적**, the pooled view labels the latest model separately
from the pooled scores. Selecting a training cutoff shows that fit's
limits. **상승 합의 불가** means at least two traders cannot meet
the LONG voting requirements anywhere in their input ranges. The SHORT
check is separate. A new fit can change either result.

#### Original probability bounds

The inspector exposes `fit_scores[].vote_limits`. For historical data,
run `python -m agents.paper_room_delayed history.csv` and inspect
`fit_limits[].vote_limits` in training order. Each fit is keyed by
the training digest and cutoff. No test prices enter this calculation.

For target class t, the softmax probability is
`1 / (1 + sum(exp(z_j - z_t) for j != t))`, with z the fitted logits.
Minimize each affine logit difference separately, using its intercept
and the less favorable endpoint of each input interval for that rival.
Substitution gives an upper bound because each exponential increases
with its argument. The input intervals include every clipped input
and may also include impossible combinations.

| Trader | Input 1 | Input 2 | Input 3 |
| --- | --- | --- | --- |
| ATLAS | [−3, 3] | [−3, 3] | [−3, 3] |
| ORBIT | [−1, 3] | [−3, 3] | [−12, 12] |
| ECHO | [−2, 2] | [0, 1] | [0, 1] |

`upper_bp` rounds upward after a 1e−10 probability allowance.
An unavailable bound or a bound of at least 5,000 basis points cannot
exclude that vote. The test never certifies a feasible vote. The two
minima may require different inputs, and votes still need the 10-point
margin, agreement with the rule proposal and the existing safety checks.
`excluded_consensus` has no effect on inference, scoring or orders.

Through the 2026-12-20 10:40 UTC collection cycle, 83 Bybit and 76 OKX
saved meetings contained 477 WAIT votes. The following bounds explain why
additional signals under those same fits cannot yield a confirmation.

| Fit | ATLAS LONG / SHORT | ORBIT LONG / SHORT | ECHO LONG / SHORT |
| --- | --- | --- | --- |
| Bybit | 35.05% / 38.51% | 41.43% / 40.48% | 30.86% / 34.75% |
| OKX | 35.10% / 39.25% | 40.38% / 42.27% | 30.95% / 35.23% |

On previously inspected September, October and development data,
the bound excluded LONG consensus in 21/21, 24/24 and 14/14 daily
fits respectively. It excluded SHORT consensus in 21/21, 24/24 and
12/14. Independent decimal evaluation at all eight box corners matched
each rounded limit on these 59 fits and the two field fits. All 50,829
historical trader forecasts stayed within those limits. The absence
of reviewed buys under these fits cannot demonstrate good timing or
effective loss avoidance. Keep the registered experiment unchanged.

#### Bound probability and the lead over both rivals

The monitor now shows two upper bounds for each trader and direction.
Yellow marks a bound below the 50% probability or 10 percentage point
lead requirement. Each trader counts at most once toward exclusion,
even when both bounds fall short. An unknown bound cannot exclude a vote.
Reaching either upper bound or reaching both at once may be impossible.

The journal inspector returns `fit_scores[].joint_vote_limits`. Its
`bounds` entries give `probability_bp` and `lead_bp` in basis points,
or null for unavailable fits. Use the following offline command to
inspect the same bounds on rolling daily fits from a local V244 CSV.

```sh
python -m agents.paper_room_vote_bounds history.csv
```

The calculation uses the fitted weights alone. It does not read future
outcomes to set limits. The original `vote_limits` fields remain available
for comparison. The separately registered delayed experiment, ballot
thresholds, paper positions and release screen are unchanged.

For a target direction, let u and v denote the rival logits minus the
target logit. Define S = exp(u) + exp(v) and M = max(u, v). Then

* The target probability is `1 / (1 + S)`.
* Its positive lead over the strongest rival is
  `max(0, 1 − exp(M)) / (1 + S)`.

To bound both from above, find lower bounds on log(S) and M. Start with
separate minima of u and v. For each t in 0, 1/64, …, 1, minimize the
affine function `t u + (1 − t) v` at the vertices of the same input
region. Its minimum bounds M from below. Adding binary entropy
`−t ln(t) − (1 − t) ln(1 − t)` gives a lower bound on log(S) by the
weighted arithmetic–geometric mean inequality. Use zero for endpoint
entropy. Keep the largest lower bound for each quantity. A coarser grid
can only weaken this test.

ATLAS uses the original box. ORBIT uses four corners with capped
volume ratio r in {0, 4} and clipped body b in {−3, 3}. The vector
`(r − 1, b, b r)` lies in their convex hull by bilinear interpolation.
ECHO uses separate segments for the two breakout flags and neither
flag. The position ranges are [1, 2] above, [−2, −1] below and
[−1, 2] inside. The inside upper endpoint also covers overflow while
doubling an extreme price difference. Take the largest upper bound
across segments. Add 1e−10 to each final bound before rounding upward
to basis points. A reported lead of 0.01 pp can result from padding zero.

Offline checks on the initial BTCUSDT field fits gave these upper bounds.
A lead is measured in percentage points (pp).

| Venue | Trader | LONG probability | LONG lead | SHORT probability | SHORT lead |
| --- | --- | ---: | ---: | ---: | ---: |
| Bybit | ATLAS | 33.49% | 0.01 pp | 37.43% | 5.80 pp |
| Bybit | ORBIT | 39.32% | 8.59 pp | 39.86% | 0.67 pp |
| Bybit | ECHO | 30.25% | 0.01 pp | 34.48% | 0.01 pp |
| OKX | ATLAS | 32.46% | 0.01 pp | 38.26% | 7.28 pp |
| OKX | ORBIT | 38.03% | 6.94 pp | 42.17% | 4.99 pp |
| OKX | ECHO | 29.70% | 0.01 pp | 34.90% | 0.01 pp |

Across the same 59 previously inspected daily fits, 283 of 354
directional probability bounds tightened. All 59 still excluded LONG.
The SHORT exclusion count rose from 57 to 58. In the first development
fit, the ATLAS SHORT upper bound fell to 49.88% and ECHO was already
below 50%. The one remaining fit has no feasibility guarantee. All
50,829 historical trader forecasts respected both bounds. Independent
46-digit decimal calculations using weighted geometric means matched
the 732 rounded bounds across these fits and the two field fits. In
3,000 synthetic panels, none of 485 actual confirmations was excluded.
The 165 Bybit and 158 OKX records through the 2026-12-20 17:30 UTC
poll respected all available bounds. These diagnostics provide no
evidence of profitability.

### Accelerated boundary test

Run `PYTHONPATH=.:tests python tests/paper_room_daily_soak.py` for a local
fixture with 303 consecutive observations and forecasts. At observation
289 both simulated 24-hour checks passed. All 41 completed intervals
belonged to the previous fit and the forecast check remained outstanding.
At observation 303, 43 intervals had matured including one for the new
fit. The strategy check remained open. This fixture does not count as
elapsed real-world observation or evidence of a profitable strategy.

### Rebuild daily fits for the read-only monitor

When four or more daily fits are missing from the monitor cache, the
monitor alternates windows between the ordinary trainer and one local
Python helper. Each fit uses the same seven days, feature extraction,
labels and training order as the recorder. The parent restores signal
order. This applies to snapshots including supervision and monitor
`--check`. Fixed models, the recorder, standalone journal inspection and
the registered strategy trial retain their existing training paths.

The helper runs trusted repository code in an isolated interpreter with
an empty environment and closed inherited descriptors. It receives
compressed OHLCV windows through standard input. It gets no access tokens,
database handles or journal contents from the parent. Like the prediction
workers, it runs with the user's OS permissions. The parent checks the
window digest, model order, cutoff, eligible sample counts, class support,
coefficient dimensions and finite values. It computes the frequency
benchmark locally. Correct coefficients still depend on the trusted
trainer. Each stored forecast must independently match its full
reconstructed payload and chain.

A failed launch, 25-second helper timeout or malformed batch discards
the helper results and runs those windows through the ordinary trainer.
A slow fallback may still exceed the UI timeout. This fallback applies
only to rebuilding historical fits. Failed prediction workers cannot
vote through this path.

The separate monitor cache retains at most 36 fits indexed by full
window content. Helper results never populate the ordinary trainer's
cache. Every read rechecks the observation ledger, journal and any
attached supervision log. No prior readiness decision is reused.

### Monitor at the history limit

Run `PYTHONPATH=.:tests python tests/paper_room_capacity.py` locally.
The fixture uses a temporary directory, a single synthetic replay and
bulk inserts for 10,000 candles including 54 initialization bars. It
checks real read paths for 9,946 observations and forecasts across 35
model fits. The benchmark runs the serial trainer first, clears the fit
caches and then runs cold and cached monitor reads. Each read must
verify every forecast and produce an identical encoded report. This
measures read latency, excludes collection and write throughput, and
produces no field evidence.

A separate run used one set of inputs and a two-CPU quota. It measured
a cold read followed by a warm read for each row in the order shown.

| Training path | Cold seconds | Warm seconds |
| --- | ---: | ---: |
| Serial | 15.572 | 6.700 |
| Split | 12.320 | 7.103 |
| Split | 12.211 | 6.641 |
| Serial | 14.983 | 6.760 |

All eight 85,060-byte reports matched. The split path used 18 ordinary
fits and 17 helper fits on each cold read. Mean cold time decreased by
19.7% on this fixture. Warm times were similar. Both split cold reads
still exceeded the 12-second UI threshold for hiding old data. A host
with less CPU capacity or a different class mix can give different
results.

On one development run, rebuilding the 31,508-byte report took 15.41
seconds after clearing the fit cache and 5.99 seconds on a repeat read.
A separate 320 px Chromium run hid the previous view at the 12-second
threshold and displayed a byte-identical verified result at 16.51 seconds
over loopback in a single request. Timings depend on the host and feed
contents. A physical mobile connection still needs separate testing.

With the 35 fit summaries included, the synthetic report grew to 55,563
bytes. In a repeat run cold and warm reads took 17.37 and 7.46 seconds
and agreed byte for byte. Removing only `fit_scores` reproduced the
earlier report. The 1,420 eligible windows included 21 in the last fit.
That fit's training sample had one class, so all three models lacked
estimates and all three scores were unavailable. A separate calculation
using the stored probability vectors and original candle opens reproduced
all 105 trader and fit combinations, including the unavailable results.
The largest absolute difference among the 84 numeric model and baseline
losses was below 2e-15.

### Compare two full journals at the history limit

Run `PYTHONPATH=.:tests python tests/paper_room_capacity.py --paired`
for a synthetic Bybit and OKX read with 9,946 forecasts per side.
Both books use the same signal times and different OHLCV histories.
Each read verifies all stored decisions and compares the latest 288
shared signals. The test requires identical encoded reports on the
first and repeat reads. It uses a fixed clock, so this test measures
computation time only.

The monitor retains up to 70 daily fits in memory, enough for two
sets of 35 at the current history limit. Every training window is
keyed by its complete encoded inputs. Changed windows need new fits.
The monitor still audits both books, poll logs and vote histories on
every request. Neither previous verification results nor previously
displayed data bypass the next audit.

| Fit capacity | Cold seconds | Repeat seconds | Training windows missing from cache on repeat |
| --- | ---: | ---: | ---: |
| 36 | 24.917 | 20.236 | 68 |
| 70 | 25.877 | 12.546 | 0 |

These separate two-CPU runs produced 86,664-byte reports. Times vary
with system load. The 12-second threshold still hides the old book
on a slow read. The monitor keeps only one refresh in flight and stops
waiting after 60 seconds.

### Overlap the two monitor audits

When both poll logs are at least 4 MiB, the monitor can audit the
reference book in a separate local Python process while it checks
the primary book. The size cutoff avoids process startup costs on
small inputs. Single-book checks and small pairs keep the serial path.
No prior audit result is reused.

The helper receives only the reference database and poll-log paths
on standard input. It starts with an empty environment and closed
unrelated file descriptors. Both processes run trusted local code
with the same OS permissions. The private JSON result includes the
reference trace, receipt and poll times, and article fingerprints
for the comparison window. The parent checks the observation digest
sequence and exact local poll lines against the returned checkpoint
and any prior prefixes. It still verifies the vote journals, compares
the two venues and checks for concurrent writes before publication.

If the helper cannot start, times out after 25 seconds of communication
or fails to return a readable result, a serial audit can still verify
stable inputs. An observed change during the read or a conflicting
checkpoint withholds the comparison. A failed reference vote check
withholds the model comparison while the verified book comparison
remains available. The monitor's existing display deadlines still apply.

Run this local benchmark to compare the two paths on one fixture.

```sh
PYTHONPATH=.:tests python tests/paper_room_capacity.py --compare-audits
```

After a cold read with overlapping audits, the benchmark measures
serial, overlapping, overlapping and serial reads with the same daily
fits. It requires identical encoded reports and both checkpoints
across all five reads. Times include output encoding and exclude
fixture creation, browser rendering and network transport.

One two-CPU run with 9,946 forecasts per venue produced five identical
108,669-byte reports. The cold read took 22.696 seconds. Repeat reads
took 12.295 and 12.761 seconds in serial order, and 10.048 and 9.573
seconds with overlapping audits. The mean fell from 12.528 to 9.811
seconds (21.7%). The cold read still exceeded the threshold for hiding
the previous view. These local timings depend on CPU load and data
size and do not establish a response-time guarantee.

## Compare stored probabilities with historical class frequencies

The recorder's existing opinion bytes, scoring grid and target remain
unchanged. The CLI and monitor also compute a frequency-only prediction
from each model's own 2,016 training candles. Use the same delayed move
as the recorded forecast, from open i+2 to open i+8. Count labels at
signal indices 54 through 2,007 inclusive. All 1,954 training outcomes
end inside the training window. A rise over 0.19% is LONG, a fall over
0.19% is SHORT and the remainder are neutral. These overlapping training
labels estimate the class distribution. They do not increase the number
of scored forward observations.

For each eligible outcome and trader with probabilities, compute the sum
of squared probability errors across the three classes twice, once with
the saved probabilities and once with the training frequencies. Include
the same intervals in both averages. Look up the frequencies by the
training digest in the original discussion, even if a new fit is active
by the time the outcome arrives. No score is assigned to a missing
forecast, an unfinished outcome or a window with missing market receipts.

- `frequency_brier` is the mean reference loss for that trader.
- `frequency_minus_model` is positive when the model has lower mean loss.
- `class_counts` describes the completed outcomes, including neutral moves.
- `last_outcome` identifies the most recent valid interval, when it was
  recorded and observed, its price move and the original individual votes.
  WAIT as a vote is an abstention. WAIT as a price outcome means neutral.
- `next_outcome` gives the earliest pending interval and the earliest time
  at which its final candle may be observed. A delay or outage may prevent
  scoring then.

The reference and paired scores are unavailable when the caller only has
a fitted panel and short overlap, without the training distribution.
Smaller Brier losses indicate better probability estimates on the measured
sample. They do not demonstrate profitability or change the risk, readiness
or strategy rules. This is an additional diagnostic for the local journal.
The frozen weekly trial retains its own original target and comparator.

### Separate average probability levels from changes between forecasts

Open **평균 확률과 시점별 예측 비교** under recorded predictions.
Select a fit or use the full history. For each trader and outcome,
compare the average training frequency, mean predicted probability and
fraction of actual outcomes. Neutral describes a price interval. A WAIT
vote can still supply three probabilities for scoring.

Each trader's `forecast_profile` uses only its own scored windows with
a reference. Missing probabilities never supply a neutral forecast.
With no usable pairs the profile is absent (null). In the historical
delay study each of the seven starting offsets gets a separate profile.

For each fit in force at issuance, replace each probability vector by
the mean of that trader's scored vectors within that fit. Compute the
Brier loss of these constant predictions on the same outcomes. Pool by
window count across fits. This gives `fit_mean_brier`. Two differences
add to the reported improvement over training frequency before rounding.

| Difference | Interpretation when positive |
| --- | --- |
| `frequency_minus_fit_mean` | The fit's average probabilities reduced loss relative to its training frequencies. |
| `fit_mean_minus_model` | Using the individual forecasts reduced loss further relative to the fit mean. |

A fit with only one scored vector contributes zero to the second term.
Both terms use the full scored denominator. `within_fit_samples` counts
windows belonging to fits with at least two usable forecasts. The
monitor marks the second comparison pending if that count is zero.
The sample mean includes later predictions and can change as outcomes
arrive. Use it only to explain past scores. It cannot serve as a
tradable predictor, statistical test, model selector or release gate.

On a frozen sample through the 14:10 UTC candle on 2026-12-20, Bybit
had 17 scored windows (5 up, 2 down, 10 neutral) and OKX had 16
(5 up, 2 down, 9 neutral). These windows overlap across venues.

| Venue | Trader | Mean effect | Within-fit effect | Overall gain |
| --- | --- | ---: | ---: | ---: |
| Bybit | ATLAS | −0.004747 | +0.001209 | −0.003538 |
| Bybit | ORBIT | −0.006565 | +0.000896 | −0.005668 |
| Bybit | ECHO | −0.002072 | +0.001873 | −0.000199 |
| OKX | ATLAS | −0.003644 | +0.001994 | −0.001651 |
| OKX | ORBIT | −0.006478 | +0.002069 | −0.004409 |
| OKX | ECHO | −0.000717 | +0.002592 | +0.001875 |

All six within-fit differences were positive. Only OKX ECHO beat the
frequency baseline on this small sample. In the inspected October
history, ATLAS improved over its own fit means at all seven offsets
and over training frequency at only one. The offsets share data.
An independent calculation using the reduction in squared mean error
and twice the within-fit forecast/outcome covariance less forecast
variance reproduced both terms within 1e−12 on these two journals
and all 63 trader and offset combinations across the September,
October and development histories. All three historical delayed
execution screens remained blocked.

### Repeated checks of the expected Brier improvement

Expand **예측 개선폭의 불확실성 · 전체 기간** in the private monitor.
The same `gain_uncertainty` field is available in the verified journal
inspection. It covers the entire journal regardless of the fit selector.
The target for each trader is the average of its conditional expected
Brier gains given the information available at each issue time. A
positive gain means lower probability error than the training frequency
baseline in force at issuance. It gives no estimate of future returns.

Keep the first recorded signal and the seven-bar stride fixed. Count
every elapsed target, including ones with no corresponding forecast.
A target for signal i requires the observation at i+8. Pending targets
do not enter the calculation. An elapsed target with a missing forecast,
a price gap or missing probabilities withholds all three intervals.
The same applies when the reference is unavailable. A WAIT vote with
probabilities still counts. No gap can shift the grid or restart the
comparison. The separate descriptive scores retain their usual counts.

#### Construction and assumptions

1. Split the grid into alternating streams. The next forecast can arrive
   before the previous target candle closes. Within each stream, require
   the previous outcome receipt strictly before the next forecast, even
   across refits. The order check also requires issue before resolution.
2. For training frequencies q and trader probabilities p, the gain for
   class y is `g(y) = sum(q² − p²) + 2(p[y] − q[y])`. Its minimum L and
   maximum U over the three outcomes are known when the forecast is
   issued. Hoeffding's lemma bounds the conditional exponential moment
   of the centered gain by `exp(λ² v / 2)` with `v = (U − L)² / 4`.
3. For each stream, let S be the cumulative gain minus the sum of
   conditional means, and V the sum of v. Use a normal mixture over λ
   with mean zero and precision ρ equal to the first nonzero v, floored
   at 1e−12. The choice uses only the predictions before that outcome.
   Until then the centered gains are identically zero. Integrating the
   nonnegative exponential supermartingale gives
   `sqrt(ρ/(ρ+V)) exp(S²/(2(ρ+V)))`.
4. By Ville's inequality, the probability of ever reaching 240 is at
   most 1/240 per stream. The two-sided radius on the sum is therefore
   `sqrt((ρ+V) (2 log(240) + log(1+V/ρ)))`. Intersect the observed
   sum plus or minus this radius with `[sum L, sum U]`. For a constant
   stream use its exact sum. Add stream endpoints and divide by the
   total observation count. The monitor rounds bounds outward.

This gives at least 95% simultaneous coverage over repeated looks at
two preselected venue journals, three traders and two streams each,
by a union bound over 12 comparisons. Independence between streams,
venues and traders is unnecessary. Conditional means can change over
time. This requires genuine records made before outcomes, stable
outcome definitions, and a comparison plan fixed before examining the
results. It does not cover searching over journals, time offsets,
model variants, fit subsets or repeated restarts with new baselines.
The calculation cannot establish the provenance of the operator's files.
It never changes votes, orders, the book or any strategy screen.

#### Exploratory journal check

Through the 2026-12-20 16:40 UTC poll, all six intervals included zero.
The journals were already under inspection when this diagnostic was
introduced. Treat these figures as a retrospective check only.

| Venue | Windows | Trader | Observed gain | Lower | Upper |
| --- | ---: | --- | ---: | ---: | ---: |
| Bybit | 21 | ATLAS | −0.002475 | −0.028299 | +0.027589 |
| Bybit | 21 | ORBIT | −0.003519 | −0.025724 | +0.030492 |
| Bybit | 21 | ECHO | +0.000343 | −0.023128 | +0.023762 |
| OKX | 20 | ATLAS | −0.001217 | −0.028401 | +0.027035 |
| OKX | 20 | ORBIT | −0.002037 | −0.026518 | +0.033353 |
| OKX | 20 | ECHO | +0.001883 | −0.024687 | +0.023812 |

An independent decimal calculation reconstructed labels from candle
opens and frequencies from the training rows. It computed losses for
each possible class and solved for the mixture threshold by bisection.
All observed gains and endpoints agreed within 1e−12. All prior
inspection fields matched commit `e66fa5d` byte for byte.

### Check whether a few outcomes change the ranking

The monitor shows the range of improvements over the training-frequency
baseline after omitting one or two scored windows. A gold **우열 변동 가능**
label means the displayed range contains both positive and negative
improvements at six decimal places. Read the sample count and missing
observations alongside the range. The selected fit and the pooled history
are calculated separately.

Each trader's `omission_ranges` uses only completed, directly observed
outcomes on the existing seven-bar grid. Each result first pairs the
forecast with its own training reference. Keep both predictions fixed.
For each omission count, removing the largest individual improvements
gives the smallest remaining mean. Removing the smallest gives the
largest. This covers every combination without refitting, shifting
signals or enumerating all pairs. Equal values from different windows
count separately. The output includes the number omitted and retained.

At least one window must remain. An unavailable reference or any missing
probability among that trader's completed outcomes suppresses the ranges
for that trader. Missing, pending and gapped windows never supply an
imputed gain. Each historical timing grid also has its own ranges.
These are descriptive sensitivity checks. They cannot measure sampling
uncertainty, account for dependence, or establish profitability. No
book, strategy screen, order permission or trial criterion uses them.

At 10:06 UTC on 2026-12-20 there were ten scored windows on Bybit and
nine on OKX. The following ECHO improvements are rounded to six decimals.

| Venue | All scored windows | Omit one | Omit two |
| --- | ---: | ---: | ---: |
| Bybit | −0.002550 | −0.006195 to +0.000473 | −0.010442 to +0.003686 |
| OKX | +0.000637 | −0.002913 to +0.003849 | −0.007255 to +0.007486 |

An independent decimal calculation enumerated all 300 trader and
omission combinations across the two venues. All bounds matched within
1e-12. All three traders on both venues could change rank against their
own reference after two omissions. The two venues shared market periods.

## Build the initial training CSV for an existing observer

Use the observer's own database and complete poll log. Select a new,
private CSV path for each venue. The command is opt-in and reads public
market data only.

```sh
umask 077
python -m agents.paper_room_seed ../room.sqlite ../room.jsonl ../training.csv --public
python -m agents.paper_room_forward_votes record ../room.sqlite ../room.jsonl ../votes.sqlite ../training.csv --daily-refit --samples 12
python -m agents.paper_room_monitor ../room.sqlite --poll-log ../room.jsonl --training-btc ../training.csv --vote-journal ../votes.sqlite --daily-refit
```

After reconciling the book and log, the command selects the venue from
that book and requests nine fixed pages of 224 BTCUSDT five-minute
candles. The first recorded signal's open is the exclusive end of the
training period. The same cutoff applies if capture is requested later.
Data from the first decision and subsequent observations are excluded.
For OKX swaps the base volume comes from volCcy. Contract count would
give different capacity and feature values.

V225 parses each page relative to its historical end, and V244 checks
the resulting continuous series. The final 54 bars must match every
warm-up candle in the audited book. Only then does the command publish
a new owner-only CSV in the destination directory. No existing path is
replaced. Retain the returned source, time bounds, first observation digest
and CSV digest with the private data. A later refetch may fail if history
has been revised. The overlap check cannot authenticate the rest of an
arbitrary CSV. This seed is for the advisory journal only. It does not
create earlier predictions or change registered trial inputs.

### First field check, 2026-12-20 UTC

Both venue-specific public captures produced 2,016 candles and matched
54 audited warm-up candles each. The new Bybit capture reproduced all
2,016 parsed rows in the earlier training window. Its first saved forecast
at 03:53 UTC preceded the 03:55 entry reference. The 04:25 exit reference
was scored after the 04:30 close was observed. The move was +0.06981%,
inside the neutral band. All three agents abstained on direction.

| Probability source | Brier loss, one interval |
| --- | ---: |
| Training frequency | 0.532969 |
| ATLAS | 0.573837 |
| ORBIT | 0.539966 |
| ECHO | 0.562731 |

The reference had the lowest loss on this interval. A separate decimal
calculation from stored probabilities and open prices matched the fixed
and daily readers. The dashboard displayed the same rounded figures.
One outcome checks the pipeline and cannot establish an edge. A separate
OKX journal began after its own capture. No earlier votes were inferred.

## Compare paper fills after evidence arrives

The historical rule ledger fills a signal at the next candle's open.
In an observer session, the completed signal candle is received after
that open. The monitor labels this original assumption explicitly.
Its separate delayed comparison is available with a verified journal
through `paper_room_forward_votes inspect`, the monitor and `--check`.
It never rewrites an existing decision, forecast, book or registered trial.

Both comparison books start flat at the first saved forecast. Only a
directly observed rule entry with a verified forecast can open either
book. This controls for when the recorder was available. The reviewed
book additionally requires the panel to confirm LONG. The panel cannot
initiate a trade, veto an exit or override a loss limit.

- For a signal at index i, use the saved forecast time for entry eligibility
  and the direct market receipt time for exit eligibility. Use the first
  subsequent opening price at i+2. Retain i's position size and base
  volume for capacity checks. The open is a price proxy observed later.
  No quotes, actual fill reports or exchange transactions are involved.
- Keep one scheduled action. The i+1 receipt comes after the i+2 open
  and cannot cancel the earlier action. Show a pending price until the
  corresponding bar is available. Do not liquidate at the end of the file.
- Reuse the rule engine's risk stops, V145 costs, rejection handling
  and V149 session. Check fill eligibility and reconcile cash plus marked
  positions on each bar. Rejected exits retry from later observations.
  Compare continuous books under both standard and doubled costs.
- Do not initiate actions on backfilled bars. Report a reconstructed
  attempt separately if a previously scheduled action used a recovered
  price. If an unobserved bar leaves an open position without an exit
  in flight, schedule a protective exit on the next direct observation.
- Assess every bar since the first forecast, including intervening bars
  outside the probability scoring grid. Gaps, missing or still pending
  records keep this check open. Expiry and forecast scores remain
  separate checks.

### Match rule signals with model votes on the same bar

Expand **같은 봉의 규칙 판단과 모델 상승표** in the delayed comparison.
The command-line reports and monitor expose `delayed.signal_overlap`
once across both cost cases. A row enters this comparison only if a
model discussion exists for that exact rule signal bar. Gaps, missing
forecasts and records still due are excluded. Each bar has one vote
per model. The retrospective commands use their hypothetical meetings.
This comparison includes bars outside the seven-bar probability grid.

- `on_rule_long` and `outside_rule_long` each count bars with zero,
  one, two and three LONG votes in that order. The first group requires
  a LONG rule verdict after the volume and volatility checks. The
  second includes SHORT and WAIT. Both groups together cover `paired`.
- `agents_on_rule_long` counts each model's opinions on the first group.
  `confirmed` counts final LONG discussions. `panel_blocks` explains
  the remainder. A third trader's opposition or missing evidence can
  still block two LONG votes.
- For bars outside the first group with two or more LONG votes,
  `rule_blocks` explains the rule result. A bearish consensus is
  labeled `LONG_ONLY`. Inspect `last_outside_majority` for the six
  rule ballots and the separate three-model discussion. The same name
  can identify a rule and a model making different assessments.
  `last_rule_long` retains the latest matched buy signal independently.
  Chart links use signal bar opens, even when forecasts were saved later.

These counts precede holdings, exits in progress, cooldowns and book
risk checks. A rule signal need not be an eligible entry or a fill.
No opinion carries forward to another bar. The counts never change
the strategy, entry timing or execution screen.

Through the 2026-12-20 11:05 UTC collection cycle, Bybit had three
rule buy signals in 88 paired bars and OKX had four in 81. All three
models voted WAIT on each of those signals. A separate replay of the
feature scaling experiment reproduced the previous reports after
removing the new field. Its 625 rule buy signals across 16,943 test
bars had zero model LONG votes. The only two bars with two LONG votes
were 2026-10-29 01:45 and 20:40 UTC. In both cases the scaled ATLAS
and ORBIT models voted LONG, ECHO abstained, and the ATLAS, ORBIT,
ECHO and PULSE rules all voted SHORT. This describes disagreement on
inspected data. It cannot justify moving votes in time or trading
against the rules.

### Check both sides of the delayed comparison

For each cost scenario the two differences shown in the monitor use
the reviewed book minus the delayed rule book.

- `realized_increment_usdt` compares net realized P&L on closed trades.
- `increment_pct_points` compares marked returns and includes open
  positions. It can be positive even when realized P&L is identical.

The execution check now requires **each book** to close at least 30
trades, finish flat without pending actions, record no rejected fills
and have no active loss guard or drawdown halt. These checks apply
independently at base and doubled costs. A losing rule book remains
a valid benchmark when it meets these requirements. The rule book's
`failures` still describes its own performance. `control_blockers`
lists the reasons it cannot serve as a benchmark.

The reviewed book must also have positive realized P&L and marked
return, a positive difference in marked returns, and a realized
advantage exceeding the settlement tolerance of 0.00000001 USDT.
The monitor lists obstacles for each book. After checking data gaps
and pending forecasts, `checks.execution` reports `LOW_SAMPLE` for
either undersized book or `CONTROL_BLOCKED` for other benchmark
problems. The combined screen remains blocked if either cost scenario
fails. Existing market, journal and strategy checks still apply.

In a synthetic regression both books closed 30 identical trades.
After an additional rule-only entry the reviewed book led by 0.007388
percentage points at base costs, with zero realized difference. The
old comparison allowed review. The current comparison blocks it until
the position settles and checks the resulting difference again.
This diagnostic never forces a sale at the end of the history.

The best possible result remains review only. A stored forecast dates
the input to this reconstruction. It cannot establish that a delayed
fill or a separate trading decision was recorded live.

### Reconcile rule votes and missing paper entries

A flat ledger can balance even when the engine silently drops every
eligible entry. In an injected failure on 64 synthetic bars, both
schedules accepted zero candidates after the engine removed the one
confirmed long and labeled it a lack of consensus. Both checks now
raise `MISSING_PAPER_ENTRY`.

For every bar, the check recounts the six distinct V26 participants.
QUANT and APEX must abstain. A direction needs three or more votes,
no opposing vote and no risk veto. An upward proposal needs a LONG
vote from ORBIT. The declared totals, proposal, review and verdict
must agree. A recount alone can miss two traders exchanging their votes.

The observer now runs the settlement and evidence checks before writing
a new snapshot. The audit repeats them on the rebuilt history, including
recovered bars. The delayed comparison checks the rule evidence from its
first recorded forecast through the end, even on bars without a forecast.
It checks once before the four simulations share these inputs.

`verify_rule_evidence` derives each vote from the 55 completed candles
ending at the decision without calling the V26 producer. It checks the
name, direction, explanation and confidence for each role, the reported
metrics, the veto, the instrument and the paper-only flags. The V26
`last_closed_candle_utc` field identifies the completed bar by its open.

| Role | Evidence used in the check |
| --- | --- |
| ATLAS | Close and 20- and 50-bar means through the current close |
| ORBIT | Candle direction and volume of at least 1.3 times the positive mean of the prior 20 volumes |
| ECHO | Strict break of the high or low of the prior 20 bars |
| PULSE | Absolute five-bar return above 0.3% and its direction |
| QUANT | Abstention under the fixed V26 policy |
| APEX | Veto when the root mean square of the last 20 simple returns exceeds 2% |

Thresholds use unrounded values. The verifier preserves the producer's
chronological floating-point summation and checks the displayed rounding
separately. It shares the stored candles and rule definitions. It cannot
verify the original feed independently or establish forecasting skill.

In a local fault injection, the old recount accepted an ATLAS and ECHO
vote swap with the same totals and portfolio. Separate changes to
reported volume, volatility, explanation, confidence and the paper-only
flag also passed. All six now fail. Replaying five inspected histories
at both cost levels gave identical settlement and risk reports on
53,506 decision steps across the ten runs. These include overlapping
periods and repeated bars across scenarios.

When flat, a loss guard takes priority, followed by the one-bar
cooldown after a filled sale. A rejection does not start a cooldown.
Otherwise a confirmed long requires the configured allocation at the
signal close. Check the reason, size, decision time and signal volume
before the delayed scheduler considers an existing action, a gap,
an absent forecast or a separate journal veto. These scheduling
conditions can still prevent an entry.

For a replay that explicitly used a local panel, pass `reviewed=True`
to `verify_risk`. Each embedded discussion must agree with its own
55-bar window and the rule proposal before any veto. Plain observer
and delayed rule traces reject embedded panels.

### Verify protective exits and interpret a pending sale

The settlement check tracks each filled entry price, its opening
timestamp and the number of completed holding bars. It independently
checks the UTC daily loss latch against the previous day's final mark,
and the lifetime drawdown latch against the peak. Both the original
ledger and all delayed books must agree with these checks on every bar.

For a held position, a rejected exit keeps its original reason. Otherwise
the priority is a loss guard, volatility veto, 0.6% stop, 1.8% take-profit,
opposing consensus and finally the 12-bar time limit. The check uses
the **close** relative to the simulated entry price. It requires a full
exit with the correct reason. Suppressing a stop while leaving cash and
quantity intact used to pass delayed accounting. The same injected fault
now raises `MISSING_PROTECTIVE_EXIT`. Altered reasons, guards and execution
slots also invalidate the comparison.

The monitor shows each open delayed position's `protection` thresholds
and time limit, separately by book and cost scenario. The entry bar
counts as bar one. A limit at 07:10 UTC means the close that triggers
the time check. With a timely receipt, an exit prompted by that close
uses the 07:15 opening price, available after its candle is collected.
The check covers the engine's intent **before** applying receipt timing.
An action already in flight retains its slot. A missing observation cannot
schedule an exit retroactively. The existing next-observation recovery
rule still applies. Rejections and observation gaps can prolong exposure.
No displayed price or deadline guarantees a fill.

In each delayed book, expand **진입 근거** or **청산 근거** to trace the
pending action and most recent attempt. Each shows the signal bar, the
forecast save time for entries or observation receipt for exits, the
reference opening time and simulated quantity. The pending time in the
summary is the earliest close after which that opening price can be
collected. Pending and rejected actions have no fill price.

Use **차트** to pin the signal or opening candle within the last 48 bars.
Even a link to the latest candle stays on that timestamp as new bars
arrive. Reset to the latest candle to resume following the chart.
For an opening candle in view, the detail shows its raw opening price,
receipt time and whether the price was reconstructed after a gap.
The simulated execution price includes spread and slippage. Fees are
accounted for in the separate cost totals. Older attempts retain their
outcome and provenance without a chart link to an unrelated bar.

In the field sessions on 2026-12-20 UTC, the 06:00 signal bar produced a
LONG rule verdict on both venues. Both saved discussions at 06:06 recorded
three neutral-class abstentions. The delayed rule books used the 06:10
open after that bar was received at 06:15. The verified 06:15 bar close
at 06:20 brought the holding count to two and left the time limit at
07:10. Both venues reported the twelfth bar at 07:10:16. The rule
books scheduled a time-limit exit. At 07:15:16 the reference candle
was still incomplete. Its 07:15 opening price became available to the
observer at 07:20. Both reviewed books remained flat.

An independent decimal calculation from the public candles matched both
legs, fees, spread, slippage and realized P&L within 0.00000001 USDT.
Each row below represents the same signal, with the two cost scenarios
reusing the same market observations.

| Rule book | Base total cost (USDT) | Base net P&L (USDT) | Doubled total cost (USDT) | Doubled net P&L (USDT) |
| --- | ---: | ---: | ---: | ---: |
| Bybit | 1.897662 | -4.350806 | 3.795325 | -6.248469 |
| OKX | 1.897664 | -4.408710 | 3.795329 | -6.306375 |

This single paired paper episode checks timing and accounting.
It cannot establish an advantage from model review.

### Review an open delayed position

Expand **보유 손익** in a delayed book. Each cost scenario exposes
`open_positions.rules` and `open_positions.reviewed` separately.
An unfilled or rejected purchase has no position. After a simulated
purchase, the panel decision and each trader's vote and reason come
from that entry's signal record. A rule position can show a panel veto.
A subsequent meeting, daily refit or rejected sale cannot replace those
votes. Use the chart buttons to inspect the signal and reference open
and the mark when those candles are in the rolling chart.

The mark uses the latest available close, including while a sale is
pending. Multiply the change from the signal close to that mark by the
actual quantity. Add the signal close minus the entry reference open
times quantity, then subtract the entry fee, spread and slippage once.
This must reconcile to the book's unrealized P&L. The calculation
includes no hypothetical exit price or sale cost. Rejected sales
retain the position and count as attempts. The view flags gaps from
the signal through the mark. Only a filled sale moves a trade into
closed results. A new entry has its own expandable detail.

On the 2026-12-20 09:35 UTC signal both venues recorded three WAIT
votes. The delayed rule books entered at the 09:45 reference open.
The reviewed books stayed flat. At the close of the 09:50 bar, a
separate decimal calculation using the quantities saved before the
entry bar was collected matched all four open marks within 1e-8 USDT.
The base and doubled marks were −1.811696 and −2.760630 USDT on Bybit,
and −1.753436 and −2.701669 USDT on OKX. These are interim values from
the same interval, with no realized advantage established.

### Explain closed delayed trades

Expand **청산 손익 분석** in a delayed book to inspect a sale and the
book's cumulative result. Each scenario lists `closed_reviews.rules`
and `closed_reviews.reviewed` newest first. Select any sale whose
reference open falls within the chart's last 48 bars. If all sales
precede that window, only the last sale is retained for inspection.
The default follows new sales. A selection of an earlier sale survives
refresh by exit timestamp within that book. When it expires, the monitor
announces the change and returns to the latest sale. Chart links are
available only for signals still in view.

Each sale links to the saved entry decision, the three traders' votes
and reasons, and the first exit trigger and its observation time.
A rejected sale can lead to a different final trigger. In that case
inspect both signals and receipt times. For a first STOP or TAKE signal,
`threshold_close` uses the simulated entry fill including spread and
slippage, with fees accounted for separately. It is the threshold for
the signal bar close, not a guaranteed execution price.

For each closed trade, multiply these price differences by its actual
simulated BTC quantity to obtain the signed contributions in USDT.

| Field in `closed_attribution` | Price difference |
| --- | --- |
| `signal_move` | First scheduled exit signal close minus entry signal close |
| `entry_wait` | Entry signal close minus entry reference open |
| `exit_wait` | First attempted exit open minus first exit signal close |
| `retry_move` | Filled exit open minus first attempted exit open |

The sum is gross P&L at the raw reference prices. Subtract the fees,
spread and slippage on the two filled legs once to obtain realized P&L.
The JSON reports positive costs and the display shows their negative
contributions. A rejected sale retains the first attempt's reference
price and incurs no fee. A later sale can improve or worsen the result.
The signal closes are accounting benchmarks. Neither was necessarily
available for a fill when the decision was received.

An open entry contributes costs to the overall settlement. Its costs
stay outside closed results until sale. Each replay verifies the sum of
closed and open costs, remaining quantity, closed count and realized
P&L. The totals include reconstructed trades. `with_gaps` counts closed
trades missing any direct observation from entry signal through sale.
The monitor flags these gaps and they continue to block review.

For the 06:00 UTC rule signal above, independent decimal calculations
gave the following base results. Rounding is for display only.

| Venue | Signal move | Entry wait | Exit wait | Retry | Costs | Net USDT |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Bybit | −2.644326 | +0.004296 | +0.186886 | 0 | 1.897662 | −4.350806 |
| OKX | −2.665704 | −0.025776 | +0.180434 | 0 | 1.897664 | −4.408710 |

The 09:35 UTC entries above had different exit triggers. The Bybit
rule book acted on opposing consensus on the 10:05 bar, observed at
10:10, and used the 10:15 reference open received at 10:20. The OKX
10:15 bar closed at 46,276.60 USDT, below both stop thresholds
(46,276.77831 base and 46,295.28162 doubled). This was observed at
10:20. The 10:25 reference open of 46,319.30 arrived at 10:30.
Independent decimal checks matched the two rule books' realized results
within 1e-8 USDT. Bybit recorded −5.422208 and −7.315069 USDT and OKX
recorded −6.574542 and −8.464084 USDT at base and doubled costs,
respectively. Both reviewed books stayed flat. These paired observations
check the accounting and supply no evidence of reviewed execution quality.

### Historical delay sensitivity

Run `python -m agents.paper_room_delayed ../btc.csv` for an offline
comparison. The first 2,016 bars are the initial training window.
Remaining decisions use daily fits, continuous accounting, assumed
market receipt 15 seconds after each close and assumed model availability
60 seconds after each close. The immediate and delayed rule books use
identical test dates. These are hypothetical timings on previously
inspected files. They do not supply field observations or scores to
the operational checklist. Exit 2 means the screen is blocked.

| Data | Test bars | Immediate / delayed rule closes | Base return, immediate / delayed | Double-cost return, immediate / delayed | Reviewed closes |
| --- | ---: | ---: | ---: | ---: | ---: |
| September | 6,048 | 102 / 96 | −2.244% / −2.061% | −4.130% / −3.848% | 0 |
| October | 6,912 | 113 / 111 | −2.632% / −2.128% | −4.701% / −4.170% | 0 |
| Development | 3,983 | 87 / 81 | −1.882% / −0.959% | −3.367% / −2.450% | 0 |

All six delayed rule scenarios lost money. The three daily model panels
withheld all 234, 224 and 167 entry candidates respectively under both
cost settings. The resulting flat equity cannot demonstrate an edge.

The base delayed rule books closed 288 simulated positions across
these replays. Each ended flat with no exit retries. Amounts below
are USDT, rounded after aggregation.

| Data | Signal move | Entry wait | Exit wait | Gross | Costs | Net |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| September | −29.86 | +5.68 | −1.33 | −25.50 | 180.62 | −206.12 |
| October | −63.45 | +38.33 | +20.52 | −4.61 | 208.18 | −212.79 |
| Development | +23.36 | +38.03 | −3.99 | +57.40 | 153.32 | −95.92 |

September and October lost money before modeled costs. Only the
development replay had positive gross P&L. These differences describe
the executed sequence. Changing the timing or cost assumptions could
also change entries, sizing and exit signals.

### Match panel abstentions to delayed rule trades

Each delayed scenario includes `control_outcomes`. The comparison uses
the panel at the **rule entry signal** for each filled and fully closed
rule position. The panel may have made a different decision by the
time the price was available. A rejected entry contributes nothing.
A rejected exit retains the original vote until a successful exit.
An open position has no realized result yet.

The three groups `confirmed`, `vetoed` and `gap` reconcile to the
control's realized P&L and closed count. A missing market receipt
anywhere from signal through exit places the whole trade in `gap`.
A missing intermediate vote does not erase a valid entry review, but
the separate completeness check still blocks the session. For vetoed
positions only, `veto_reasons` groups trades by the panel's reason.
`veto_votes` groups the same positions by each participant's vote and
reason. Each trader sees the same outcomes, so never add their counts
together. The private monitor shows these figures under the delayed books.

Rerunning the historical comparison above produced the following rule
results on positions the panel declined. Amounts are USDT after costs.
The two cost cases reuse the same market history.

| Data | Costs | Winners | Losers | Sum on winners | Sum on losers | Net |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| September | Base | 22 | 74 | 114.63 | −320.75 | −206.12 |
| September | Double | 14 | 82 | 75.29 | −460.12 | −384.82 |
| October | Base | 26 | 85 | 79.82 | −292.61 | −212.79 |
| October | Double | 11 | 100 | 46.11 | −463.13 | −417.02 |
| Development | Base | 29 | 52 | 169.51 | −265.43 | −95.92 |
| Development | Double | 20 | 61 | 124.01 | −369.04 | −245.03 |

All 288 closed positions per cost setting lacked confirmation. Neutral
was the leading class for all three models on all 207 September and
October entries. On the development file, ATLAS had 46 neutral and 35
weak-margin votes. ORBIT had 34 neutral, 45 weak-margin and two SHORT
votes. ECHO had 37 neutral and 44 weak-margin votes. No participant
voted LONG at those entries. A veto can change subsequent entry
opportunities and position sizes. Only the separate book comparison
accounts for those differences. These historical totals do not establish
selectivity, independent forward performance or a reason to relax the
existing screen.

### Sensitivity to the first scored bar

The historical delay command also returns `timing_sensitivity`. A paper
journal fixes its seven-bar scoring schedule at the first saved opinion.
To test whether that start time changes the historical result, evaluate
the daily fits separately at offsets zero through six from the first
post-training bar. Keep the fit schedule, voting criteria and prices
unchanged. Each forecast uses open i+2 through open i+8 and the delayed
class frequencies of the training window in effect at signal i. The
classifiers retain their original training labels at i+1 through i+7.
The historical and prospective comparisons share the same Brier calculation.

Each grid reports the number of completed windows, observed class counts,
directional votes, accuracy counts and paired probability losses for
each trader. A positive difference means a lower model loss than the
training frequencies. Report the range and number of positive differences
only when all seven grids have at least one outcome and full paired
coverage for that trader. End-of-file windows without an exit price are
excluded.

| Previously inspected data | Windows per start | ATLAS positive | ORBIT positive | ECHO positive |
| --- | ---: | ---: | ---: | ---: |
| September | 862–863 | 3/7 | 4/7 | 1/7 |
| October | 986–987 | 1/7 | 1/7 | 1/7 |
| Development | 567–568 | 7/7 | 6/7 | 7/7 |

In September all three models beat the frequency baseline at offset
zero. In October all three beat it only at offset five. A conclusion
based on a favorable starting point would therefore be misleading.
Different grids reuse prices and training windows. These post hoc
comparisons are dependent and provide no independent tests of profitability.
The diagnostic selects no offset and has no effect on journal timing,
the execution screen or the registered trial.

For verification, seven synthetic journals with different first signals
reproduced every count and trader score on their respective grids.
On all three historical inputs, a separate calculation reconstructed
each daily reference from its preceding 2,016 bars. Using the identity
`1 − 2p(actual) + sum(p²)`, it matched all 63 model and frequency score
pairs within 1e−12. All pre-existing historical result fields matched
the prior implementation.

### Matched training labels for delayed paper forecasts

Run `python -m agents.paper_room_alignment history.csv` offline. This
exploratory experiment follows the timing analysis above and leaves
the observer, recorder and registered trial unchanged. It evaluates
one candidate, the panel trained on delayed labels.

- Every 288 signals, train both arms on the preceding 2,016 completed
  candles. Use the same signals at indices 54 through 2,007, identical
  features and matching feature exclusions per trader. Both arms
  withhold the final eight signals. This deliberately removes the
  immediate trainer's extra eligible example.
- The matched control labels the move from open i+1 to open i+7. The
  candidate labels open i+2 to open i+8. Both forecast the delayed
  move on the same seven grids. Keep the 0.19% band, softmax objective,
  optimizer settings, vote thresholds, peer review and risk limits.
  Compare the shared optimizer with the frozen implementation in tests.
- Count training label changes separately for each overlapping fit.
  Bind each arm to a separate model identifier and the same delayed
  training frequencies. Compute model differences only on fully paired
  grids. Positive differences favor the aligned candidate.
- Before running the comparison on the previously inspected histories,
  fix the screen. Require all three traders to beat both the matched
  control and the training frequencies by more than 1e−12 in mean Brier
  loss at every offset. Require the aligned panel to pass the existing
  delayed paper execution screen under both costs. A missing comparison
  blocks the screen. Exit 2 indicates a block. Exit 0 permits review only.

The two arms share the same hypothetical receipt times and trading
opportunities in the rule control. A change to the training labels can
alter votes, so their reviewed positions may diverge. Neither arm can
write a forecast or authorize a trade. These histories were already
inspected. No result can qualify as independent release evidence.

#### Matched experiment results

Commit `67127ce` fixed the comparison before the first evaluation on
these three inputs. The label-change column gives the range per daily
fit out of 1,954 shared signal indices. Each trader column gives two
counts out of seven starts. The first counts improvements over the
matched immediate-label model. The second counts improvements over the
training frequency.

| History | Daily fits | Changed labels | ATLAS | ORBIT | ECHO | Entry candidates withheld by each panel, per cost case |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| September | 21 | 339–501 | 1 / 3 | 4 / 4 | 3 / 1 | 234 of 234 |
| October | 24 | 318–415 | 0 / 1 | 3 / 1 | 3 / 1 | 224 of 224 |
| Development | 14 | 563–647 | 3 / 7 | 2 / 6 | 4 / 7 | 167 of 167 |

Across the 63 dependent trader, history and offset comparisons, 23
favored alignment over the matched control, 31 favored alignment over
frequency, and only 13 favored it over both. All three screens were
blocked. Both reviewed books stayed flat at both cost levels. Changing
the target alone did not resolve inactivity. Retain the existing field
models. No threshold adjustments follow from this experiment.

A separate calculation from open prices reproduced training label
changes, the reference losses and all paired differences. The two
rule controls matched under each cost assumption. Tests compared the
two experimental fits with the frozen optimizer using independent
target calculations, including a feature exclusion and a last-open
change that affects only the delayed label.

### Paired experiment on training-only feature scaling

Run `python -m agents.paper_room_scaling history.csv` offline. Under the
current softmax optimizer, a one-unit input change can be large relative
to a typical ATLAS trend move and small relative to an ORBIT volume spike.
The regularization and fixed gradient steps act on these different
scales. Test one candidate with standardized features to determine
whether it improves probability quality and yields usable consensus.

- Use the exact original daily panel as the control. Both arms use
  the last 2,016 candles before each 288-bar test block. Keep the
  original open i+1 to i+7 training labels, all 1,955 eligible indices
  before per-trader feature exclusions, and delayed i+2 to i+8 scoring.
- For each trader, compute the mean and population standard deviation
  of each feature over its valid training examples only. Subtract
  the mean and divide by the deviation. Map deviations below 1e−8
  to a constant zero input. Keep the intercept, optimizer settings,
  probability and margin requirements, peer checks and execution rules.
- Convert the fitted coefficients back to raw input units. Divide
  each slope by its scale and subtract the dot product of the new
  slopes and training means from the intercept. An ignored column
  has zero slope. The existing raw-feature verifier checks every vote.
  Training statistics are listed in `fits[].transforms`.
- Freeze the screen before evaluating the inspected histories. Require
  all three traders at all seven offsets to beat both the original
  model and the delayed training frequencies by more than 1e−12 in
  mean Brier loss. Require complete pairing and the existing delayed
  execution screen under both cost assumptions. It requires at least
  30 closed trades per book, positive reviewed results and an improvement
  over the control rule book. Report every offset. No offset selection
  or adjustment of the 50% vote requirement is permitted in this study.

Exit 2 means blocked. Exit 0 only allows review. A larger probability
upper bound cannot demonstrate better forecasts. These data were
already inspected, and the seven grids reuse market observations.
The experiment never writes to the observer or changes the registered
trial, field models or trading permissions.

#### Feature scaling results

Commit `4ac034f` fixed the method and screen before running the three
inspected histories. The exclusion column counts daily fits where the
upper bounds ruled out two LONG votes. The next column counts individual
directional predictions across all seven grids, with correct predictions
in parentheses. The last three columns count lower Brier loss in the 21
trader-by-offset comparisons per history.

| History | LONG excluded, original → scaled | Scaled directional (correct) | Beat original | Beat frequency | Beat both |
| --- | ---: | ---: | ---: | ---: | ---: |
| September | 21 → 6 | 1 (0) | 8 | 9 | 6 |
| October | 24 → 3 | 14 (7) | 11 | 5 | 4 |
| Development | 14 → 10 | 13 (4) | 5 | 18 | 5 |

All three comparisons were blocked. Across 50,757 individual scored
forecasts, the original panel issued eight directional votes and the
scaled panel issued 28. Only 15 of 63 dependent comparisons favored
scaling against both benchmarks. Both panels withheld every delayed
entry candidate (234, 224 and 167 respectively) in each cost scenario.
The looser bounds did not translate into a single reviewed purchase.
Retain the original field models. Neither panel has demonstrated
profitable execution.

A separate check used population deviations computed with Python's
statistics module and the frozen optimizer on directly transformed
inputs. It reproduced the directional counts and both Brier scores
within 1e−12 on all 63 comparisons. The original rule books matched
between arms. Standalone delayed replays reproduced the complete
original control reports on all three histories.

### Does stopping after 24 updates explain the panel's abstentions?

Run `python -m agents.paper_room_convergence history.csv` offline. Test
whether ending optimization early suppresses directional probabilities
or hurts delayed forecast quality. The sole candidate continues training
from each original fit on exactly the same examples. Keep the raw inputs,
immediate training labels, 2,016-bar rolling windows, daily refits,
regularization, voting rules and all execution assumptions fixed.

The objective is mean three-class cross entropy plus half the original
shrinkage coefficient times the sum of squared slopes. Intercepts have
no penalty. Use inverse BFGS starting from the identity, with Armijo
backtracking from step size one, halving at most 23 times per update.
Require the largest absolute gradient component to be at most 1e−7
within 100 additional updates. Record initial and final objective values,
gradient maxima, update counts and training class counts per trader.
Without a class there is no finite optimal intercept for that class.
An unavailable control, absent class, failed line search or unfinished
fit leaves the candidate weights empty and blocks the screen.

The comparison uses the same seven delayed scoring offsets and paired
execution replay as the earlier experiments. Require every trader on
every offset to beat both the frozen control and delayed training
frequencies by more than 1e−12 in mean Brier loss, with complete pairs.
The candidate must also pass the existing delayed execution screen at
base and doubled cost. These rules apply even when the training loss
falls or directional votes increase. No offset, optimizer setting or
vote threshold is selected from the results.

Exit 2 means blocked. Exit 0 permits further review only. The three
histories have already been examined and the offsets share observations.
This experiment supplies no independent release evidence. It has no
collector, journal or order interface. The registered trial and field
models remain unchanged.

#### Convergence results on the same inspected histories

The protocol and implementation were fixed in `f218eb8` before this run.
The first two columns of counts show the original panel followed by the
refined panel. Parentheses count correct directions. A win means lower
Brier loss by more than the specified margin. Each history contributes
21 comparisons from three traders and seven offsets.

| History | Daily fits excluding LONG consensus | Directional votes (correct) | Wins vs original | Wins vs frequency | Wins vs both |
| --- | ---: | ---: | ---: | ---: | ---: |
| September | 21 → 10 | 0 (0) → 0 (0) | 17 | 12 | 10 |
| October | 24 → 17 | 0 (0) → 2 (2) | 18 | 15 | 12 |
| Development | 14 → 10 | 8 (2) → 18 (7) | 0 | 6 | 0 |

All 177 trader fits converged after 20 to 40 additional updates.
Training loss fell in every fit. Across 50,757 scored individual votes,
only 20 were directional after refinement. The candidate beat both
benchmarks in 22 of 63 comparisons and lost to the original on every
development comparison. Both panels vetoed all 234, 224 and 167 delayed
entry candidates respectively at each cost level. Neither panel closed
a trade. All three screens returned `BLOCKED`.

Early stopping affects the fitted probabilities. Continuing to convergence
alone did not establish an executable advantage. Retain the frozen models.

A separate local calculation started from zero with SciPy L-BFGS-B,
reusing the feature extractors and reconstructing targets from opens.
The largest absolute discrepancies were below 8e−13 for training loss
and 3.2e−8 for delayed Brier loss. All directional counts, correct counts
and benchmark comparisons agreed. SciPy is not a runtime dependency.

Recomputing the objective and gradient maximum at the returned weights
agreed within 4e−15 on all 177 fits. Standalone delayed replay reproduced
the original reports. Both arms had identical rule books. The breakdown
of vetoes by trader changed for ECHO and ORBIT on the development set.

### Predict the net result of delayed rule entries

Run `python -m agents.paper_room_net_outcomes history.csv` offline.
Test one alternative veto panel. The earlier classifiers predict price
direction over a fixed horizon. Here the target is realized USDT after a
simulated purchase and the existing tactical exit, with **doubled** spread,
slippage and fees. Keep the rule signals, position sizing, execution
schedule, account protection and exits unchanged. No output is passed to
the field recorder, registered trial or operating book.

#### Observation and training protocol

- Use only candles where V26, including the volume and volatility checks,
  proposes LONG. Independently verify every underlying rule ballot.
- Measure each proposal separately from a flat 10,000 USDT account with
  the existing 10% allocation. Use the delayed simulator for one entry,
  without further purchases. Assume observation 15 seconds after candle
  close and a decision 60 seconds after close. A signal at i enters at
  open i+2. Stops, takes, risk exits, opposite consensus and the 12-bar
  holding limit all use the existing delayed exit logic.
- Require the full span through i+15, including for early exits. A
  rejection or an unsettled probe is unusable and blocks review. The
  last 15 bars can still generate decisions for the continuous replay.
  Report their incomplete targets as pending and exclude them from
  prediction scores.
- Refit every 288 bars on the previous 2,016 bars, starting after the
  first training week. Both the complete 55-bar feature history and
  the full outcome span must lie within that training window. Use all
  qualified proposals. These can overlap, so their count is not an
  effective independent sample size. Require at least 30 complete
  training examples in every fit. Missing required features or fewer
  than 30 examples produce no estimate for the affected prediction.

#### Three independent estimates and one veto rule

For n complete training cases let k be the ceiling of the square root
of n. Each trader estimates the conditional mean of the same net result
from its existing features alone.

| Trader | Fixed estimator |
| --- | --- |
| ATLAS | Fit a straight line on the 20 versus 50 moving-average spread. Clip the prediction input to the observed range. Shrink the slope by multiplying by n/(n+k). A constant input returns the training mean. |
| ORBIT | Average the k nearest volume expansion and candle body pairs by squared Euclidean distance on the original scaled features. Include every tie at the boundary. |
| ECHO | Average outcomes with the same breakout flags, adding k observations at the overall training mean. An unseen state uses that mean. |

Issue LONG for a strictly positive estimated net result and WAIT
otherwise. A nonpositive net estimate does not predict a price decline.
Require all inputs and at least two LONG votes to confirm a rule entry.
The same decisions govern both cost scenarios. A missing estimate
withholds the entry. No vote can create a new proposal or block an exit.

#### Fixed review conditions

Require all three estimates to improve on the applicable training mean
by more than 1e−12 USDT² in mean squared error. Apply this test twice,
on all scored cases and on the chronological subset that takes the first
proposal and skips the next 15 bars. The subset is chosen before checking
outcomes, with no reset when a fit changes. Each score needs at least
30 cases. A missing estimate blocks review. The disjoint spans still
share training data and market conditions.

The actual performance comparison runs a separate continuous book, with
the normal capital, exposure, cooldown and drawdown checks. Isolated
probe returns cannot be summed to estimate portfolio returns. Require
the complete delayed execution screen under both cost settings, including
at least 30 closed trades, positive realized and marked results, no open
exposure and improvement over the paired rules. No fitting or screening
parameter is selected from the results. Exit 2 is blocked and exit 0
only warrants further research. The three previously inspected histories
provide no independent validation.

#### Net-outcome results on inspected histories

The method and review gates were frozen in `9fbf9ef` before running
the three files. All 59 rolling fits had 49–109 complete proposals.
No forecast input or target was missing on these histories. Each
probe starts from the same flat account, so its outcome is an example
for prediction. Overlapping probes are not portfolio trades.

| History | Proposals | Positive probes | Mean net USDT | Positive estimates, ATLAS / ORBIT / ECHO | Positive probes among ORBIT selections |
| --- | ---: | ---: | ---: | ---: | ---: |
| September | 234 | 35 | −3.875 | 0 / 8 / 0 | 0 of 8 |
| October | 224 | 27 | −3.924 | 0 / 0 / 0 | None selected |
| Development | 167 | 41 | −3.082 | 0 / 17 / 0 | 3 of 17 |

The following gains subtract each trader's mean squared error from that
of the rolling training mean. Positive values favor the trader. Units
are USDT² per prediction, rounded after averaging.

| History | Scoring set | Cases | ATLAS | ORBIT | ECHO |
| --- | --- | ---: | ---: | ---: | ---: |
| September | All | 234 | +0.076 | −3.291 | −0.098 |
| September | Disjoint | 96 | +0.513 | −3.907 | +0.314 |
| October | All | 224 | −0.296 | −1.516 | +0.011 |
| October | Disjoint | 111 | −0.068 | −3.184 | −0.341 |
| Development | All | 167 | −0.758 | −8.431 | −0.657 |
| Development | Disjoint | 80 | −1.678 | −7.588 | −0.866 |

Only 103 of 625 isolated probes were profitable, including 43 of the
287 disjoint probes. ORBIT's 25 positive estimates corresponded to a
mean loss of 5.405 USDT per probe. No proposal obtained a second vote.
The continuous reviewed books closed zero trades at either cost level.
All six rule controls matched the earlier delayed simulation. All three
screens returned `BLOCKED`. Retain the current field models and veto
criteria. This experiment did not demonstrate a profitable selection rule.

A separate calculation from the CSV columns reconstructed the signal
set, entry and exit prices, fees and exit reasons. It used an augmented
least-squares fit, a distance partition including ties and a pooled
group average. All 625 exit timestamps, reasons and vote signs matched.
The maximum absolute discrepancy across outcomes, predictions and mean
squared errors was below 3e−13. Replaying four truncated inputs per
history, including both sides of the first refit, reproduced all earlier
fits and estimates. Unfinished targets remained unavailable.

### Do the traders add information when V26 proposes a direction?

This exploratory comparison concerns the existing traders, including
their probabilities when they abstain. The historical files and some
journal entries have already been inspected for other experiments. Fix
the following protocol before computing this comparison. Do not use
it for threshold selection, trade decisions or release approval.

- Start at the first stored meeting and stop at the last eligible
  forecast bar, including gaps in recording. Count each audited LONG
  or SHORT separately. Exclude reconstructed signal bars without a
  direct receipt. Take the first directly observed direction and skip
  the next eight bars across both sides, including across daily refits.
  Reserve the span before checking for a forecast or outcome. A missing
  vote, missing future receipt or incomplete model cannot free the slot.
- For a proposal at i, require direct receipts throughout i through i+8.
  Use the existing delayed label on opens i+2 and i+8. Score 1 if the
  move exceeds 0.19% in the proposed direction, otherwise 0. A neutral
  move and a reversal both count as misses. SHORT describes a decline,
  with no simulation of a short position.
- Compare each trader's probability of the proposed class and their
  arithmetic mean on identical complete triples. Use binary Brier loss
  (p − outcome)². The first comparator is the delayed training frequency
  for that class from the fit at issuance. The second is the running
  rate for earlier scored proposals on the same side, with one
  pseudo-observation at the current training frequency. For h prior
  hits in n such proposals it predicts (h + frequency) / (n + 1).
  The first comparator and second coincide on the first case per side.
  The next selection can occur only at i+9 or later, after the prior
  outcome was observable. Keep the running counts across refits.
- Report mean losses and comparator minus forecast separately for
  LONG and SHORT. A positive difference indicates smaller sample loss.
  Report missing data and empty groups explicitly. These descriptive
  results share market conditions and training data. They do not carry
  the uncertainty guarantees of the separate fixed-grid analysis.

#### Reproduction and interpretation

Run `python -m agents.paper_room_signal_skill history.csv` on each of
the three histories above. The first 2,016 bars seed the unchanged
daily models. Assume complete hypothetical records starting on the
next bar. For recorded forecasts use the existing journal inspection
command or open **규칙 원안별 예측 성적 · 전체 기간** in the private
monitor. The journal result covers all fits from the first record,
regardless of the fit selector. A fixed panel supplied without its
training distribution cannot produce paired scores.

In `signal_skill.sides` the scored count plus all exclusions equals
the proposal count on each side. Classification follows this order.

1. Exclude indirect bars, then proposals overlapping an earlier selection.
2. Reserve the full span. Count an absent record as `unrecorded`, even
   if the current recording window is still open. This is a snapshot
   count and does not indicate a missed deadline.
3. Count a pending outcome before checking for receipt gaps. Once
   mature, exclude any gap, incomplete probability triple or missing
   reference, in that order. No exclusion changes the prior hit rate.

The following table gives the improvement over training frequency for
each model and for their mean probability. The final column compares
the same mean probability against the running same-side rate. Hits
measure the price outcome of V26 proposals, including those on which
all three traders abstained.

| History | Side | Hits / scored | ATLAS | ORBIT | ECHO | Mean | Mean vs prior |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| September | LONG | 22 / 114 | +0.000105 | +0.000161 | +0.000590 | +0.000757 | +0.003932 |
| September | SHORT | 20 / 115 | +0.000308 | −0.000107 | +0.001512 | +0.000709 | +0.009169 |
| October | LONG | 17 / 117 | −0.000034 | −0.001703 | −0.000734 | −0.000603 | +0.002049 |
| October | SHORT | 21 / 134 | +0.000043 | −0.000150 | −0.001285 | −0.000360 | +0.001330 |
| Development | LONG | 28 / 91 | −0.000274 | −0.001540 | +0.000287 | −0.000427 | +0.010383 |
| Development | SHORT | 28 / 88 | +0.002261 | +0.002621 | +0.002344 | +0.002528 | +0.008678 |

Of 1,331 proposals, 671 overlapped a selected span and one final
development SHORT was pending. Across the 659 scored cases the
mean probability beat the running rate in all six groups but beat
training frequency in only three. No trader improved on training
frequency in every group. The running rate can be especially noisy
early in a sample. These results offer no consistent advantage over
the training baseline and leave the existing voting policy unchanged.

A separate replay of the full histories selected proposals from the
rule timeline, fitted the models at each applicable daily cutoff and
recomputed both references, binary losses and gains using decimal
arithmetic on the open prices and forecast probabilities. All proposal,
scored and hit counts matched. The largest absolute loss or gain
difference was below 5 × 10⁻¹⁷.
