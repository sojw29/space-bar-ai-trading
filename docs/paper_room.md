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

## Release evidence still required

| Area | Acceptance evidence for paper operation | Current gap |
| --- | --- | --- |
| Trader isolation and meeting | Independent inputs and attributable statements, recorded cross-review, reproducible final decision, veto survives a failed or missing participant | V26 rule votes and volume check only. The separate model meeting has no verified integration with this book. |
| Market and news | Completed bars with source, UTC and freshness checks. Reject stale, duplicate and conflicting observations. Show collection failures and prevent news backdating. | Historical input only. Public feeds need integration and outage tests. |
| Strategy | Freeze configuration and data cutoff before a new evaluation. Require positive net results and adequate activity under base and doubled costs on disjoint unseen data, with benchmark and regime checks. | Initial screen blocked. No independent test set certified. |
| Risk and recovery | Zero broker writes, bounded exposure, daily and lifetime stops. Replay after interrupted writes and duplicate delivery must match uninterrupted state. | Offline risk checks available. Persistent restart evidence pending. |
| Operator view | Desktop and mobile show the same decision ID, source age, veto, pending actions and ledger as the engine. Stale views and unauthorized access must fail closed. | Integrated read-only monitor pending. |
| Sustained run | At least 24 hours of supervised paper-only collection with a reconciliation report, no unexplained gaps, duplicate fills or safety violations, plus full regression and recovery tests. | Pending. |
