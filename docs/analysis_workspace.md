# Private analysis workspace

Run from the repository root with Python 3.12 and a validated BTCUSDT perpetual
five-minute CSV. Use the V244 columns in [the paper guide](paper_room.md).
Supply 2,016 to 10,000 consecutive completed bars of known origin. The CSV
format does not authenticate the market, venue or source.

```sh
python -m agents.analysis_app --history /path/to/btcusdt.csv --port 3000
```

For offline analysis of the desktop collector's existing BTC export, use
the separate seconds input. The file stays on the server. No upload,
conversion step or new download is needed.

```sh
python -m agents.analysis_app --desktop-history data/history/BTC_5m.csv --port 3000
```

- Supply the six columns `timestamp,open,high,low,close,volume` in that
  order, with ten-digit UTC open times in seconds. Use a regular file
  without symlinks or hard links. The original launcher uses this format.
  The desktop collector reads Binance USDT futures. The name and CSV
  cannot authenticate the source. Verify the instrument before use.
- Every row must pass five-minute continuity, closure, OHLC and volume
  checks. A gap in the older portion also stops startup. The importer
  accepts 2,016 to 600,000 rows and files up to 200,000,000 bytes.
- The existing analysis limit is 10,000 bars. A larger desktop file uses
  its newest 10,000 bars for the chart and both backtest cost scenarios.
  With a full 365-day export, the app checks 105,120 bars and excludes the
  first 95,120 from the replay. The chart quality panel, backtest and
  frozen report show this scope. In JSON, `history.bars` is the analyzed
  count. `history.desktop` gives `input_bars`, `excluded_bars` and
  `timestamp_unit`. Stored analysis windows use milliseconds.
- The desktop option cannot be combined with `--history` or `--public`.
  Keep the original millisecond V244 format for `--history`, optional
  evaluation files, model training and journal checks. The desktop option
  does not change the existing V244 limits or silently retry a rejected file.

Open http://127.0.0.1:3000/ locally. Add `--public` only to read Bybit public
candles and the existing RSS allowlist. Use a Bybit CSV with this option.
A secure context (localhost or HTTPS) is needed for Web Crypto, installation
and the service worker. For a managed owner-only HTTPS preview use
`--cloud-preview` with the platform-provided `CODEX_PREVIEW_HOST` and an
authenticated inbound portal. This flag binds all interfaces. The HTTP
server itself has no user authentication. Keep the origin private and
isolated. Never use a public port or a shared proxy. A runtime that lacks
the outbound proxy or CA configuration may only be able to show CSV data.

## What the screen measures

* The home chart uses 200 completed bars. For each range the comparison is
  against the immediately preceding close. Tick labels identify bar opens.
  The header shows the last close. Tap a candle for the open time,
  OHLC and BTC volume below the chart. The arrows move one bar at a
  time within the visible range. The refresh button and background
  updates keep a pinned candle for the same close and range. A later
  journal response can add that candle's vote without another tap.
  Tap elsewhere, use the close control or change the range to dismiss
  the selection. A new last bar clears it.
  Mouse hover and keyboard arrows keep the floating readout. Escape
  dismisses it. The clock switches between KST and UTC.
* While a page is open the server coalesces market requests and skips
  repeated collection within a verified five-minute slot. It bounds
  retries to one per 30 seconds, with longer waits for rate limits.
  RSS refreshes at most once per five
  minutes. Closing the app does not start a continuous recording session.
  The history label stays visible until a valid response arrives.
  A delayed feed retains its last complete view. Backgrounding the
  app or leaving the page cancels the current read and suspends the
  3D directions. On return a fresh analysis request must finish before
  the workspace can mark the bar current. Elapsed wall time also counts
  toward the five-minute expiry and ten-second client deadline on devices
  where the browser clock pauses during sleep. These browser checks cannot
  establish the accuracy of the server or device clock. If the local service
  intentionally switches to a different dataset, verify its source and use
  a fresh browser session to start a separate comparison.
* The one-second clock skips display work until the next bar, ledger,
  news freshness or headline expiry boundary. Headline age includes the
  exact 24-hour mark. Active retry countdowns still update every second.
  The clock also rechecks after a backward time adjustment. Incoming
  responses, navigation and connectivity changes update independently.
  A background task or RSS refresh with unchanged analysis leaves the
  open AI voting details and keyboard focus in place. The journal match
  label can still change while the same meeting is open.
* A symbol mismatch, missing metadata, invalid prices, gaps, stale closes,
  overlapping revisions or a response crossing the slot boundary cannot
  replace a verified current view. A gap beyond the source window cannot
  be reconciled by this display. For evidence of continuous collection,
  use the existing supervised paper journal.

### Comparing live charts across a CSV interruption or reload

An open tab remembers only the last accepted live chart's close and 200
bars for overlap checking. A server can briefly return historical CSV data
after restarting. The CSV remains available and clearly labeled. It cannot
replace the live comparison window. The next live chart, even if delayed,
must still have a nondecreasing close and identical open, high, low, close
and volume on every shared bar. Response time is checked independently
against the last accepted response, including CSV. A rejected response
cannot move either reference.

**시세 검증** and the issued report show the previous live close and
comparison result. The report JSON field `chart_continuity` is normally
null. `CSV_FALLBACK` identifies an intervening archive. `MATCHED` includes
the number of common bars on return. `NO_OVERLAP` warns when the windows
are at least 200 bars apart, including after a long absence without CSV.
This is a local comparison of two windows, not proof of uninterrupted
collection. The result stays with the returning close across refreshes.
A new close starts a new comparison.

For same-tab reloads and PWA recovery, the workspace replaces a single
`sessionStorage` entry named `space-bar.bybit.BTCUSDT.5m.v1`. It contains
only the last response time, live close and 200 SHA-256 digests of
[opening time, open, high, low, close, volume]. A stored digest cannot
supply a price or restore a meeting. No bars, articles, account data or
reports go into this entry. It is never sent to the server. The service
worker and localStorage do not participate.

The first live response is checked against the saved digests after the
normal market and meeting checks. A CSV can advance only the response
clock. Older or conflicting data leaves the reference unchanged. On a
reload with no valid response yet, the analysis stays hidden. Results
based on a restored reference include `restored: true` in
`chart_continuity`. A new close reuses only hashes for bars already
compared in memory. Interrupted requests cannot advance the checkpoint.

Malformed records trigger a warning and a new baseline. If storage is
unavailable or full, the open page continues in-memory checks and warns
that they cannot carry over. Browser session restore or duplicating a
tab may copy the record. Clearing site data can remove it. This local
comparison cannot authenticate a feed or detect someone controlling
the browser. Keep using the paper journal for independent evidence.

### Analyst evidence

* Six V26 rule votes pass through the original deterministic risk and
  volume review. The app independently checks the rule inputs, tally,
  risk veto and review before publishing each market view. Three local
  logistic models review later bars separately. The backtest never
  consumes these opinions or headlines.
* On the home page, **분석가 회의** compares the final rule decision with
  the advisory AI review for the same close. The vote bar totals only
  the six rule ballots. Expand an analyst by tapping the row or pressing
  Enter to inspect the rule evidence and, when available, the matching
  model's inputs, vote, peer review and class probabilities. Probabilities
  classify price movements and do not measure the chance of a winning trade.
  A rule decision to wait supplies no directional proposal to confirm.
  The first three rows distinguish **관망** (a recorded vote to wait)
  from **미제공** (no verified review). A dash marks a rule-only analyst.
* On a narrow screen the shortcut beside BTC/USDT moves focus to the
  panel. It stops showing directional results on disconnection, during
  reconnection or when the close expires. Historical evidence remains
  available under its original close and status. An expanded row follows
  that analyst across updates. Use the frozen report for a fixed close.
* The backtest begins flat with 10,000 USDT. It uses the existing policy,
  54 warm-up bars, next-open simulated fills and a separate double-cost
  replay. Both traces are reconciled against risk, settlement and equity
  checks. An unclosed position is marked at the final close. The CSV
  period is independent of the chart range. A cost sensitivity test does
  not establish out-of-sample performance or executable returns.
* Open **분석 보고서** for a fixed snapshot. **인쇄 · PDF** opens the browser
  print dialog. The report uses 73 closes for the six-hour change and
  identifies the separate CSV test period. **다시 작성** replaces the report
  with the most recently loaded view. Check its own timestamp and status
  before sharing. Market polling can continue while reading a report.
* The report JSON contains the same meeting, model evidence, headline
  context, and both sets of trade records and costs. Keep downloads private.
  The browser verifies the trial resource digest and reuses it in memory.
  Neither the service worker nor a browser database retains private reports.
  The offline page only provides a reconnect link.

### Reading the six-hour chart and cost comparison

The report plots 73 BTC/USDT closes at five-minute intervals. The first
and last timestamps include the month and day in the selected time zone
so a midnight crossing is visible. The minimum and maximum refer to
closing prices. A repeated extreme shows its first occurrence. A flat
series has one value and a centered line.

**거래 비용 영향** compares the two full CSV replays side by side. The
cost switch above the equity curve and the drawdown filter below it
do not restrict the comparison. The report repeats the same figures
alongside returns, drawdown, realized and unrealized P&L, closed trades
and rejections. All amounts are in USDT. Print styles keep the table
and its heading together when they fit on a page.

The browser derives `cost_impact` in the report JSON from the verified
trial data. This leaves the original replay, digest and archive identity
unchanged. For `base` and `double_cost`:

- `net` is final marked equity less initial equity, including any open
  position at the final close. Fees, spread and slippage are already
  deducted. Their sum is `total`. Rejections contribute neither a fill
  nor a charge. Each entry and exit counts separately in `fills`.
- `gross` adds those costs back to net P&L for the fills in that run.
  This keeps its position sizes and timing fixed. A fresh simulation
  with zero costs could follow a different path.
- `change` subtracts the base figure from the doubled-cost figure.
  The change in net P&L equals the change in gross P&L less the change
  in total costs. The calculation uses unrounded values.
- `fill_comparison` compares only completed fills in order. `NO_FILLS`
  means both lists are empty. `DIFFERENT_FILLS` means the count, timing
  or side differs. Otherwise `DIFFERENT_QUANTITY` identifies a size
  change and `SAME` means the times, sides and sizes match. Costs can
  affect later sizing, exits and risk limits, so the difference in net
  P&L can include more than the difference in charges.
- For equal fill counts, `fill_differences` counts changes in `time`,
  `side` and `quantity` at matching ordinal positions. An execution can
  differ on several fields. The comparison does not pair signals by
  identity. If counts differ, this field is null.

### Checking for changes while reading a report

The report distinguishes the market close, server query time (`asof`)
and estimated issue time (`display_asof`). The sheet and PDF describe
conditions at issue. Changing KST/UTC changes how those instants are
displayed. The downloaded JSON keeps the same timestamps and values.

Above the sheet, **작성 시점 고정** indicates that the document stays
fixed while the workspace refreshes. **작성 후 변경된 항목** identifies
differences from the currently loaded view in primary analysis, chart
incidents or request limits, the venue comparison, news and each paper
ledger. Differences can include lost verification, a recovery or a
freshness threshold crossed while the device slept. A change does not
imply that the newer view has better coverage.

- Rechecking the same ledger without changing its status or evidence
  does not trigger a notice. A change in a nested forecast or delayed
  review's verification status does. A ticking chart retry countdown
  alone does not count as a change.
- While offline or awaiting a resume check, comparison and reissue are
  unavailable. The existing report can still be printed or downloaded.
  On reconnect the browser compares the loaded data again.
- The change notice is screen-only and never becomes part of the
  issued JSON or printout. Choose **다시 작성** to replace the report
  with a new snapshot of the loaded view. The account archive continues
  to cover the primary analysis only.

### Install from a private preview

Open the owner-only HTTPS URL in a browser, sign in, and use the phone
button in the header. The manifest is a same-origin request with
`crossorigin="use-credentials"`. A preview gateway can require an existing
login cookie even for the manifest. The manifest and launch URL contain
no credentials or account identifiers.

- In browsers offering `beforeinstallprompt`, **앱 설치** uses that offer
  once, on a user gesture. The browser owns the decision. Acceptance is
  a request. Only `appinstalled` confirms installation in this tab.
  A dismissed or failed offer returns to manual instructions.
- On iPhone and iPad, use Safari's share menu and **홈 화면에 추가**.
  Chrome and Edge may expose an install option in their menu. An app
  window reports its standalone display mode. Availability depends on
  the browser, device, gateway and OS settings. Opening from the home
  screen can require owner authentication again.
- The service worker claims clients on activation. It supplies a 503
  recovery page only for a transport failure during a same-origin GET
  navigation to the root without a query. Login responses, server errors,
  assets and API requests pass through unchanged. A fresh nonce restricts
  the page to its own style and recovery code. No application data,
  credentials or reports are cached by the worker.
- On a network reconnect, foreground return or back-forward cache restore,
  the visible recovery page checks the same-origin root with one
  uncached HEAD request. The server marks the static response with
  `X-Space-Bar-Workspace: 1` without running analysis or opening a session.
  This marker identifies the app response only. It does not authenticate
  the owner or establish that live prices are available. Gateways that
  strip the marker or disallow HEAD require manual reconnection.
- Only a marked HTTP 200 triggers a reload. The check does not follow
  redirects and stops on interruption, backgrounding or a six-second
  timeout. There is no periodic polling from the recovery page.
  **다시 연결** retries the navigation directly, including owner login if
  needed. Recognized menu fragments reopen their view. An unknown or
  changed fragment returns home. Reopening a report creates a new report
  from the latest response. Previous unsaved state cannot be restored.
- The browser regression uses an isolated local origin, a synthetic
  HttpOnly owner cookie and a protected manifest. Chromium checks that
  the browser actually retrieved and parsed it. Both engines exercise
  simulated prompt events, a dropped navigation, an empty Cache Storage,
  automatic and manual route recovery, a gateway page without the marker,
  a redirect and an unchanged 401. These checks cannot certify an OS
  installation or the production behavior of a preview login gateway.

### Public chart request limits

The preview tracks separate in-memory wait deadlines for Bybit and OKX.
A Bybit integer `retCode` of `10006`, an OKX string `code` of `50011`
or an HTTP 429 pauses new chart requests to that venue for at least five
minutes after the response. A longer HTTP `Retry-After` wins. For HTTP
503 a valid `Retry-After` also applies alongside the ordinary throttle.
Both delta seconds and HTTP dates are supported. An excessively large
numeric delay beyond twelve significant digits suspends automatic
requests to that chart for the lifetime of this process.

An enabled local observer can also report a rate limit. After verifying
its journal of poll attempts, the preview respects the remaining part of
the same five-minute wait from the last failed poll. Re-reading the
incident does not restart the timer. A verified HTTP 429 or 503
`retry_after_seconds` hint also sets a minimum from that receipt.
The chart applies only the remaining delay for its own venue. It reports
a 503 as a temporary outage and suspends requests for a null delay.
The observer and chart use the same date and delay parser. See
[paper observation timing](paper_room.md) for journal compatibility.
An HTTP request already in flight
can still finish. The web app cannot change the observer schedule or
create missing receipts.

For each enabled public chart with a matching observer, the first
22 seconds after a five-minute close are reserved for the collector.
It normally starts at +15 seconds. The extra seven seconds allow time
for the price and news receipt to reach the local ledger. During this
window, the page shows **모의 원장 대기** and schedules a refresh.
The previous close keeps its timestamp and a delayed label. A cold
start still labels historical data. Unpaired charts, offline ledgers
and the independent news feed keep their existing schedules.

The first report request for the close fixes the remaining delay using
a monotonic clock. Repeated refreshes cannot extend it. A local audit
started just before the close can run again at +22 seconds even if
less than 30 seconds have elapsed. Public request intervals are never
shortened. The first page poll at or after +22 seconds starts one shared
five-second allowance for in-flight local audits. For example, if a tab
polls at +2 seconds, sleeps and returns at +62 seconds, the audits can run
until +67 seconds before separate chart requests become eligible. Each
chart can proceed as soon as its own audit finishes. Further refreshes
cannot extend that deadline. A missing or slow receipt can still require
a public read. A verified rate limit takes priority over the scheduled wait.

When the audit has at least 200 continuous candles, the chart can use
the latest 200–220 rows from the same venue. The latest close must be
directly observed in the current slot and the audit must have no pending
failure. Earlier rows can include warm-up and recovered candles. A short
Bybit window that could lose the model training overlap falls back to
the public endpoint. The chart still validates the candles, checks
previously published prices and recomputes the indicators and meeting.
An unavailable local window leaves public reads subject to all existing
wait deadlines. A validation conflict rejects the update.

### Chart recovery during an exchange wait

If a direct chart request is on hold, a later **current** receipt from
the same venue can still restore the chart. During the wait the server admits a
chart job only with a reusable verified window. The job cannot fall back
to HTTP, even if the wait ends before it runs. A missing receipt, a
pending failure or a replaced audit during calculation prevents that
local update. Training and publication still require the usual checks.

On a cold start, the audit may finish after the five-second allowance.
If a scheduled request times out, encounters a connection, DNS, TLS or
server failure, or hits a rate limit, the next page poll with a verified
receipt can start one local chart check before the 30-second retry.
The receipt must belong to that venue and the same five-minute close.
The job is bound to the exact audit selected at admission. A replacement
while queued cancels that attempt. Repeated page polls cannot queue a
second early job. The HTTP and observer deadlines remain unchanged.
Access denial, invalid responses, price conflicts and model validation
errors do not authorize this early recovery. Without a matching current
receipt the workspace keeps its previous delayed view or the historical
CSV. The preview requires a separate running observer for this path.

The notice **원장 시세 표시 · 거래소 직접 조회 대기** can appear with
**확정봉 확인**. The chart has a verified close, while the exchange
request timer is still running. A recovered chart does not clear the
timer, prove the endpoint is available, or grant a second request.
The report retains the wait and price source at issue time. At a new
close the earlier receipt no longer qualifies. This path changes no
observer records, missing votes, forward scores or coverage streaks.

Each venue has a separate line for its request state, estimated wait and
local price source. Only the live timer counts down. When it reaches zero,
the display waits for confirmation from the server. A timer tick alone
does not refresh the chart, issue a request or change the report. The
report shows the original wait at the server observation time.

When a current ledger cannot fill a missing chart during a request
pause, the wait can include `local_blocker`. `SHORT_HISTORY` means the
ledger has fewer than 200 candles including warm-up. A longer Bybit
ledger with no exchange clock on the latest receipt reports
`MISSING_MARKET_CLOCK`. Its original observation time remains valid for
the paper audit. The server never infers the exchange clock from it.

New Bybit observers record the response clock in the immutable receipt
and reject a clock more than 60 seconds ahead. The audit checks the clock
against the close and observation time. Older Bybit receipts remain valid
for replay and require a separate chart request. OKX uses its confirmed
candle flag. In **시세 검증** and in the report, **모의 원장 시세 재사용**
shows when the observer received the latest bar. The JSON fields
`market.observed_utc` and `comparison.observed_utc` appear only on reuse.
The chart's `checked` time remains its own publication check. When prices
are shared, matching votes provide a reproducibility check, without
independent price confirmation. No reuse is counted as a new paper poll,
news check, forecast or live order.

These deadlines use elapsed time and are shared across clients of the
same running server. They do not persist across server restarts or
coordinate multiple processes. The other chart, local paper views and RSS
keep their own refresh schedules. The last verified bar keeps its original
timestamp. A wait expiring allows the next scheduled read and does not
establish that a venue has recovered.

The page notice and frozen report identify the venue, reason and approximate
remaining wait. `market_waits` in the API and JSON export is keyed by
venue and contains only active waits at the server's `asof` time.
Each entry includes `source` (chart, audited observer or schedule), a fixed reason
code and `remaining_seconds` rounded up, or null for a suspended request.
The additional `SCHEDULE` source with reason `POLL_SCHEDULE` marks the
normal wait for the collector. It does not count as a failed attempt.
The countdown changes on the live page. An open report and its JSON
retain the estimate at the time of issue.
Raw response messages, headers and URLs are excluded.

### Rejected chart reads and recovery

In **시세 검증**, the latest rejected chart request for each venue shows
its reason and the number of consecutive rejected reads. A verified price
window remains unchanged on rejection. Each venue keeps one incident in
memory, independently of the paper observer, news feed, account history
and the other venue. Nothing is written to the trading or training path.

- The API and frozen report JSON expose `chart_incidents` keyed by
  `bybit` and `okx`. A venue has no entry until its first chart failure
  in this server process. `first_attempt` and `last_attempt` are request
  start timestamps for the first and latest failures. `retained_close_ms`
  is the previous verified chart close or null. A CSV fallback is never
  counted as a previously verified public chart.
- An `OPEN` incident records actual rejected attempts only. Page views,
  skipped requests, observer failures and an expired wait add no attempts.
  The last reason replaces earlier ones. A known provider status, transport
  error, stale or revised bar, series validation issue or time boundary has
  a fixed category. Unknown errors use `UNVERIFIED`. No raw messages,
  response bodies or request URLs are included.
- Only publishing a verified chart changes the state to `RECOVERED`.
  The first successful publication time and its candle close are retained
  as `recovered_at` and `recovered_close_ms`. Later successes do not
  move them. A subsequent rejection starts a new incident. Successful
  revalidation does not certify continuous coverage of missed candles.
- The timestamped report and JSON retain the incident as seen when the
  report was issued. Reissue to check a recovery. These fields are
  independent of `market_waits`, which describes current retry limits.

### Technical indicators

Open **기술 지표** below the chart. The heading shows the latest
confirmed bar. Tap or hover over a candle or move with the keyboard
to read RSI and ATR for that candle. The two small charts follow the
selected 1, 3, 6 or 12 hours. RSI uses a 0–100 scale. ATR is in USDT
and uses the visible range, drawn flat if the displayed extrema match.

The application reuses the ATLAS 14-period Wilder calculations. For
each point the input is exactly 55 consecutive closed five-minute
bars ending with that point. The first 14 price changes and true ranges
seed their respective averages. Each new value then has weight 1/14.
RSI is 50 when prices are flat. True range includes gaps from the
previous close. The fixed seed keeps the same candle comparable when
the viewport or fetch window changes. A chart using a different seed
or a longer recursive history can differ.

The frozen report prints the latest pair. Its JSON includes all 144
points in `market.studies.points`, oldest first, keyed by `open_ms`.
The last point starts five minutes before `market.close_ms`. No
additional requests are made. Neither indicator enters the rules,
model features, account archive or backtest.

### Checking the chart on receipt

Before replacing the displayed analysis, the browser checks the server
timestamp against the previous response and the 5-minute close. A
`CURRENT` response must be in the same interval as its close. All 200
bars need consecutive times, finite positive prices, consistent highs
and lows and finite nonnegative volume. When a live window follows a
live window, its close cannot go backwards and overlapping closed bars
must agree, even across a server restart. CSV history is a separate
source and is excluded from the live overlap comparison.

The browser recalculates the three displayed moving averages and all
144 pairs of 14-period RSI and ATR from those candles, including points
outside the visible range. It checks point timestamps and accepts an
absolute numeric difference of at most 1e-8, allowing for rounding the
server's MA 20 and MA 50 to eight decimal places. These are consistency
checks on the received data. They cannot independently establish that
the exchange supplied accurate data.

The browser also checks the meeting attached to the chart before using
it in the dashboard, 3D room, minutes or a new report.

- The six V26 seats must be present in order with paper-only flags.
  The browser recomputes the volume ratio and volatility from the bars
  and recounts the directional votes. It checks the risk veto, the
  separate volume confirmation for a long proposal and the final rule
  verdict. Within 1e-12 of the volatility threshold the server's veto
  resolves floating-point ambiguity. The server still verifies each
  rule's individual signal against the original input window.
- For a verified model meeting, the three probabilities per available
  ballot must be finite, within [0,1] and sum to one within 1e-12.
  The browser checks the vote and abstention reason using the unrounded
  probabilities, including the original LONG, SHORT, WAIT tie order.
  A missing feature and insufficient training are separate reasons.
  Neither ballot can support a confirmation.
- The closest rival, probability and lead shortfalls, reported bounds
  and directions excluded by those bounds must agree. The browser rebuilds
  each support and opposition list and checks the decision in priority
  order. A risk veto precedes incomplete evidence and disagreement.
  Confirmation needs at least two votes for a directional rule verdict.
  The browser has no fitted weights. The server verifies the inference
  and calculates the bounds. The room does not use them to send orders.

On **차트 검증 실패**, the browser discards the response before publishing
any of it. The last accepted chart stays visible with a warning, or the
first load stays pending. Account saves and report reissue are disabled.
An already issued report remains unchanged. A report opened during the
failure uses the prior data with status `UNVERIFIED`. Once a valid response
arrives, use **다시 작성** to replace that report. This client warning does
not change server incident records, the journal or any trading decision.

## Inspecting the worst historical drawdown

On **백테스트**, switch the cost setting to review each CSV simulation
independently. The amber band covers the peak-to-trough decline on the
equity graph. The highest percentage loss from a previous high determines
the interval. It can occur at a different time from the largest absolute
loss. This is an explanation of the existing result, not a new strategy
input. The open positions are marked at each five-minute close. Intrabar
extremes are outside this measure.

- A tie uses the first trough at the maximum depth and the last equal
  high before that trough. Recovery is the first subsequent close at or
  above that high. If no such close exists, elapsed time ends at the
  last CSV close with **종료까지 미회복**. A flat or rising series has
  no decline interval. The display follows the KST/UTC toggle.
- **하락 구간 거래 보기** filters attempts by assumed opening timestamp,
  including the peak close and excluding the trough close. These are the
  opens affecting the marks after the peak through the trough. The filter
  follows cost changes. Uncheck **최대 낙폭 구간만 보기** to restore all
  attempts. Rejections carry no fill, fee or realized P&L.
- The signed change in marked equity equals the changes in realized and
  unrealized P&L combined. An entry before the peak can contribute to
  both. The separate fee, spread and slippage totals cover only fills
  in the selected decline and are already included. They do not describe
  the result of simulating a different fee schedule.
- The report includes both time windows. In JSON, each entry in
  `trials` includes `drawdown`, null for no decline. Window timestamps
  ending in `_close_ms` use UTC milliseconds. A null `recovery_close_ms`
  records an unrecovered window. `decline_bars` counts intervals from
  peak to trough and `observed_bars` from peak to recovery or sample end.
  The screen filter never removes attempts from the export.

## Chronological rule checks

The **규칙 전략 · 기간별 검증** panel reuses
`agents.paper_room_research.evaluate` on the backtest history. It is
independent of the optional AI evaluation CSV, live chart range, paper
journals and current cost toggle. Both cost settings stay visible.
The workspace runs the screen at startup and checks the continuous
base summary, costs and execution list against the reconciled replay.
If the screen raises a validation error, its panel says the diagnostics
are unavailable and the two original replays remain accessible.

- The 54 warm-up bars precede the first decision. The remaining bars
  are divided chronologically into three contiguous groups. Each
  starts flat with the original initial equity and uses the preceding
  54 observations for indicator warm-up. The two displayed timestamps
  are the first and last **decision closes**. Holdings and pending
  attempts never roll between groups. Residual positions are marked
  at the final close, without imposing an exit. Do not add or compound
  returns from these restarted groups to obtain the continuous result.
- The passive comparison sizes a position from the first decision close
  at the policy allocation (10% of initial capital), buys at the next
  simulated open, and sells at the final bar's open with scenario costs.
  The difference is strategy minus passive, in percentage points. A
  rejected passive trade or an open active position suppresses this
  comparison. A positive difference can accompany a loss. The number
  of gains erased by costs counts filled round trips with positive
  reference-price P&L and nonpositive realized P&L after costs.
- The existing screen checks the continuous base replay and both cost
  runs in each group. It requires at least 30 closes of positions per
  run, positive realized P&L and return, no drawdown halt, no remaining
  exposure and no rejected attempts. A failure anywhere blocks the
  joint screen. The passive comparison is descriptive. Even a clear
  screen only calls for review. The underlying history may already
  have been inspected. This is not independent out-of-sample evidence
  or the separately registered trial.
- The frozen report shows the joint result and both sets of period
  returns and trade counts. The digest-protected JSON stores the
  combined screen once at `trials[0].research`, including its canonical
  input digest, all failure reasons and both scenarios per fold.
  A null value means diagnostics were unavailable.

## Optional read-only observation logs

Pass either or both options to display **모의 관측 일지** on the home page.

```sh
--bybit-observer /private/bybit/room.sqlite /private/bybit/polls.jsonl
--okx-observer /private/okx/room.sqlite /private/okx/polls.jsonl
```

Supply local, trusted observer files from the same venue. These options
do not start an observer or enable public requests. The workspace
replays the recorded book and reconciles the complete poll log using
the existing paper audit, separately per venue. The first successful
read establishes the baseline for the process. Later reads check both
prefixes. A restart forgets that baseline. Use the full paper monitor
with separately retained checkpoints for durable evidence, including
the vote and supervision journals.

Page requests schedule a single background refresh per venue, normally
every 30 seconds, with the close-time and pending-vote exceptions
described here. The web server does not wait for that refresh. If the collector
appends between the SQLite snapshot and poll reconciliation, a mixed
read may fail. The web refresh can discard it and repeat the full local
audit once if the same poll file grew and the database file identity
is unchanged. The second pass starts from the last accepted checkpoint
and rechecks the clock, ledger, poll history and any configured vote
journal. This adds no exchange requests or writes. It does not renew
the chart's five-second allowance or reset its rate-limit deadline.

A failed repeat, static mismatch, detected file replacement or future
timestamp suppresses that venue's metrics until a successful refresh.
The underlying single-read audit still rejects concurrent changes.
A failed market request recorded in a valid
log is distinct from an unverified log. The last failure and the next
success are reported independently of the live chart. With a cached
view the check time remains visible. A close that has left the current
five-minute slot is marked delayed. An offline browser cannot attest
to the latest slot. The JSON export freezes the visible status.

Direct observations, backfilled bars and failed attempts have separate
counts. The market and news streaks require at least 289 consecutive
bars and 86,400 elapsed seconds for a full day. A backfill is not credited
as direct observation. These metrics do not certify supervision, an
investment strategy, or readiness for unattended trading. No paths,
raw poll messages, raw ledger rows or journal identifiers enter this view.

### Reading the observation log

For each venue with a forecast journal, the home page and the selected
paper ledger show the bar close, original collection time and forecast
issue time in the selected zone. Collection uses the committed receipt.
A same-bar poll retry cannot move this time. The AI timestamp appears
only for the matching, verified five-minute bar. An older signal leaves
the time blank with **AI 기록 대기**. The seven-bar scoring grid can have
zero pending records even while the latest bar is awaiting a vote.
Offline or expired views suppress these times. The issued report retains
its original status and times until reissued.

The forecast writer normally starts 60 seconds after the close. A manual
reload at second 54 could previously push the next local audit out to
second 84. The server now reserves a check at second 68 on its monotonic
clock. A successful replay of a current ledger waiting for that vote can
bring its next finite audit deadline forward to this target, with at
least eight seconds after the replay for the writer. This can advance
one local read per venue per close. An earlier existing deadline stays
earlier. Failed, expired, unverified and settled views cannot advance it.

When all enabled charts are current and no jobs are in flight,
`journal_refresh_ms` suggests a browser wake-up at the later of the
target and the waiting venues' audit deadlines. If a replay during
the recording window still found no vote, the server can suggest a
follow-up at the normal local deadline until second 98. No subsequent
deadline is shortened for a late write. The browser keeps its 2.5-second
minimum and suspends polling while hidden. The hint stays out of the
frozen report. No timers run the audit in the absence of page requests.
Neither a wake-up nor an audit guarantees a recorded vote. Exchange
request limits and the forecast deadline are independent of this check.

A vote can commit while the web observer is replaying the previous
journal. On its first pass the observer can retry the vote review once
if the journal exactly matched its previously verified head before the
review and then gained one vote for the current, successfully polled
candle. This applies both to a changed read and to a record appearing
after the original clock sample. The tip query only admits a retry.
A fresh clock and the original verified prefix are used to replay all
votes and recompute the scores and comparison. The exact new head,
journal identity, training file and enclosing ledger and poll watches
must still agree. The workspace never writes a vote.

A first read without a verified prefix, a static error, a replacement
file or a second change cannot trigger another vote replay. A failed
review hides the forecast comparison and keeps the previous vote
checkpoint. Clock rollback rejects the observation. A second full
audit after a poll append has no further vote retry. The standalone
audit retains its single-read behavior. Local warnings identify the
venue and a bounded reason such as `VOTE_INPUT_CHANGED` or
`VOTE_MISMATCH` without forwarding private exception messages.

**차트와 기록 일치** means that the Bybit chart and the journal agree
on the 55-bar input and recorded discussion. Analysts can still disagree
with each other. **AI 기록 확인** confirms a journal entry without
claiming a chart match. Each venue uses its own journal.

The strip shows up to 24 closed five-minute bars, oldest first. It ends
at the last reconciled close even when collection has since failed.
Solid marks are direct observations. Striped marks are backfilled bars,
also listed by close time in the selected zone. Warm-up bars and retries
do not add marks. A silent gap may be filled without a logged failure.
The totals above the strip cover the entire log.

**직접 관측 공백** groups consecutive backfilled candles between two
direct observations across the whole audited ledger. The home log,
selected paper ledger and frozen report show the latest and longest
intervals by number of candles. Ties go to the most recent interval.
The timestamps identify the first and last recovered closes and when
the next direct observation brought those bars into the ledger. Warm-up
history and an ongoing outage after the last receipt are excluded.

In the report JSON, each verified venue's `backfill_summary` records
`ranges`, `with_failure`, `without_failure`, `latest` and `longest`.
The two counts partition all backfilled candles. A candle is counted
once if any failed request was logged from its close up to, but
excluding, the next five-minute close. This identifies timing only.
The log cannot establish why a gap occurred. A failure followed by a
direct observation in that slot adds no backfilled candle. Each interval
includes its own counts, `bars`, `first_close_ms`, `last_close_ms` and
`received_utc`. When there are no backfills, both intervals are null.
The app does not reconstruct past gaps from an older report's strip.

Each streak shows the bar count and elapsed time at the last audited
poll. A failed market poll resets both streaks, even if a retry succeeds
in the same slot. A backfill restarts both at the recovery observation.
A poll without a usable news source interrupts news coverage alone.
A degraded feed with at least one usable source can still count. The app
keeps historical values during a connection loss or delay and suppresses
the 24-hour completion label until the observer is current again.
The report JSON includes `recent_closes` and `coverage` per verified
venue. Interpret these historical fields together with the venue status.

The home log, selected paper ledger and frozen report show the remaining
requirements separately for market data and news. Each verified venue's
`coverage.market` and `coverage.news` include `remaining_bars` and
`remaining_seconds`, clipped at zero at the last audited poll. The bars
meter measures only the count. With 289 bars but 86,399 elapsed seconds,
one second of observed time is still missing. Time spent viewing the page
does not count. Only an audited poll can change these figures. There is
no projected completion time. When the venue is no longer current, the
page shows historical counts and durations without live progress or a
completion claim. A frozen report retains the status at report creation.

### Interpreting collection failures and forecast timing

Open **수집 장애와 예측 기록** in the selected paper ledger or see the
venue cards in the frozen report. The same fields appear in the home
observation log. These figures describe the audited observer, independently
of chart refreshes, live RSS availability and the separate supervision log.

- A request either saves a new observation, confirms an existing bar
  (`recovery.duplicates`), or fails. A sequence of failures counts as one
  incident until the next reconciled success. `recovery.total` includes an
  unresolved incident. The same-slot and later-slot counts include only
  resolved incidents, classified by the five-minute UTC slots containing
  the first failure and next success. The duration runs between those two
  requests. The failure count and number of backfilled bars can differ.
- The latest incident pairs its first and last failure times with their
  respective reasons. A successful retry of an existing bar closes the
  incident without creating another direct observation or restoring a
  broken streak. An unverified ledger has no such metrics.
- With a verified vote journal, `forecasts.forecast_timing` covers all
  recorded forecasts, including those whose outcomes are still pending.
  For each signal bar, the two stages run from close to observation and
  from observation to recording. They include scheduled waits. The total
  is elapsed time since close, not network latency or inference speed.
  The recording deadline is exclusive, five minutes after close.
- The 95th percentile uses nearest rank. The minimum time remaining is
  measured at the slowest recorded forecast. Missing votes contribute no
  timing samples. Compare the last recorded signal close with the last
  direct close and check the separate missing and awaiting record counts.
  A failed vote check hides timings without removing verified poll data.
  JSON durations use microseconds for forecast timing and milliseconds
  for incident recovery. The UI rounds durations to milliseconds.

### Observer news and the workspace feed

The observation log, selected paper ledger and frozen report show each
venue's own RSS checks. These run separately from the workspace news
page. A later workspace request can fail while the earlier observer
record still shows healthy sources, or vice versa.

During a ledger replay, each venue reuses locally computed headline labels
only from its preceding accepted news snapshot. The source, article ID and
exact title must all match. A new replay starts empty. A changed title or
a return after absence triggers classification again. Every snapshot still
checks timestamps, stored labels, asset mentions, integer category counts
and source coverage before updating the history. A rejected snapshot cannot
seed the next lookup. Headlines remain outside trading decisions.

* `observations[venue].news_evidence.sources` describes the request at
  `last_poll`. A failed market poll leaves these sources unknown.
  The coverage status follows the paper monitor. A healthy backup can
  maintain coverage. A retry with healthy sources after a break still
  reports `NO_COVERAGE` until a new covered bar is committed.
* `committed` describes the most recent saved list. It includes the
  observation time, fully healthy sources, total accepted headlines,
  first sightings and revised titles for previously seen URLs. Counts
  cover the saved list, including accepted items from partial feeds.
  A retry never replaces these values. Matching times and healthy
  primary sources share a single line in the display.
* Unverified logs expose no news metrics. Delayed and disconnected
  views mark retained evidence as historical. This summary contains
  no article text, URLs, identifiers or raw errors. It has no role
  in voting, execution or strategy approval.

### Paper balances and execution attempts

Open **모의 운용 → 모의 원장** (`#paper`) to switch between the independent
BTC/USDT simulations. Each starts with 10,000 simulated USDT. The page
and the market report's JSON (`observations[venue].ledger`) project only
reconciled fields. The page's freshness label follows the selected
observer, independently of the live Bybit chart. An unavailable audit
hides the amounts. A delayed or failed feed labels the last audited
figures as historical. No observer is started from a web request.

Equity equals initial capital plus realized and unrealized P&L. Costs
are included once. Entry fees stay in unrealized P&L until exit. The
last eight attempts are newest first, including rejections without
price, fee or quantity. A rejected exit leaves the position open.
The signal and next-bar open can each come from a recovered bar. The
two flags distinguish these from direct observations. Holding time
and entry price remain available even if retries push the entry out
of that list. Limits come from the existing paper policy. Daily stops
follow UTC even if display times use KST. Model votes and news never
enter the simulation. No real funds, exchange account or orders are
involved.

### Reading risk in the frozen report

The market summary describes the rule panel's volatility test. **모의 원장 ·
보유 및 손실 한도** separately reports each venue's simulated position,
pending decision, unrealized P&L, UTC day P&L and current drawdown at its
own audited close. A failed or delayed feed retains the last verified
amounts with a historical label. An unverified ledger shows no amounts.
New observations only change the sheet and PDF after reissuing the report.

The difference beside each stop is marked equity minus that stop's
equity threshold in USDT. A positive difference after a recovery can
coexist with an active stop. The daily stop resets on the first bar
opening on the next UTC date. A drawdown halt lasts for the session.
Changing display time zones leaves the UTC accounting day unchanged.

An open position retains its stop and take-profit closing prices and
holding deadline until a simulated exit fills. The paper ledger and
report JSON include `entry.rejected_exits` and `entry.recovered_bars`.
The first counts rejected sales after entry, including a rejection
on the latest bar. The second counts reconstructed bars from the entry
signal through the latest close. Both span the whole position, even if
the entry is older than the eight most recent attempts. On sale the
closed trade includes the exit bar and the open entry disappears.

### Which AI opinion belongs to a rule entry?

The rule ledger alone decides whether to attempt a buy. For a pending
buy, an open position, a rejected recent buy or a selected closed trade,
match its original signal close to `forecasts.entry_reviews[].close_ms`
within the same venue. This is the assumed entry open, one interval
before the fill bar closes. The recorded forecast is advisory. It never
changes the book. In particular, a model opinion recorded after the
assumed open could not have been used at that open.

The web app independently matches the latest eight completed trades,
the open or pending entry, and buys in the latest eight attempts. A
signal keeps its own record even if it no longer appears in the latest
eight proposal details. Only the verified journal supplies these rows.

- `VERIFIED` includes the three model decisions, final direction, reason,
  and whether the original fit ruled out upward consensus. `recorded_utc`
  is the issue time, with `lag_us` measured from the assumed entry open.
  The `vote_details` map adds each advisor's original reason and three
  class probabilities. A missing distribution stays null. The display
  rounds the probabilities after the model has made its decision.
  Neither the probability of an upward move nor voting for one measures
  the chance of a profitable trade.
- Match `forecasts.entry_assessments` by the same close for verified
  entries. This is the rule proposal's evaluation under the existing
  non-overlapping study. It can mature independently of the immutable
  vote. Its 30-minute window runs from the open five minutes after the
  assumed entry to the open 35 minutes after it. The outcome is available
  only after the latter bar closes. Excluded windows retain their reason.
  These assessments never change trade P&L, reserve extra windows, or
  increase study counts. The printed report shows the latest closed
  trade per venue. Its JSON contains all displayed entry records.
- `RECOVERED` means the signal was reconstructed. Recovery of only the
  fill bar does not invalidate a direct signal. `AWAITING_RECORD` means
  the recording window was still open at audit time. `MISSING` means
  no vote was recorded in time. None of these states is an AI abstention.
- When journal verification fails, the rule ledger remains visible and
  the AI values disappear. A frozen report retains its original evidence
  until reissued. An installation without an advisory journal omits the
  comparison.

### Reconciling closed paper trades

Open **모의 청산 손익** to review completed long trades in the selected
venue's rule ledger. The summary covers every closed trade in this audit.
The selector follows the most recent exit by default. It also lets you
pin a specific exit by its UTC timestamp among the last eight. Changing
venue or time zone retains this choice for each venue. If a selected
exit drops out of that window, the page asks you to select another one.

- Pair each successful buy with the successful sale of the same quantity.
  Count failed exit attempts between them, even when the entry has left
  the separate eight-attempt list. Pending and rejected attempts cannot
  create realized P&L. Costs of a still-open entry remain in unrealized P&L.
- Gross P&L equals the difference between the assumed exit and entry bar
  opens times the filled BTC quantity. Subtract both legs' fees, spread
  and slippage once. Alternatively, the simulated fill prices already
  include spread and slippage, so subtract only fees from the fill-price
  difference times quantity. Net values use unrounded amounts. The
  cost-erased count requires strictly positive gross and nonpositive net.
- A recovery flag includes any missing direct receipt from the entry
  signal through the filled exit, inclusive. Even full coverage does not
  establish that execution was possible at those opens. These records
  remain separate from the delayed comparison and historical CSV tests.

The frozen report includes dated totals for each reconciled ledger with
closed trades. The JSON field `observations[venue].ledger.closed` adds
`totals`, `with_recovery` and newest-first `recent` rows with entry and
exit times, gross and net amounts, costs, holding bars, exit reason,
rejections and recovery count. A failed audit clears this view. Stale
data is labeled with its prior status.

### From the first exit decision to settlement

The ledger and frozen report retain the **first** close that called for
a sale, even if repeated capacity rejections push it outside the last
eight attempts. The exit reason remains the original one. The per-leg
receipt times describe the final attempt, which can follow a later
signal bar. The first decision has its own close time and recovery flag.

Read `entry.exit_review` only while a sale is pending. A completed
round trip carries the same fields under `closed.recent[].exit_review`.

- `close_ms`, `close` and `recovered` describe the first exit signal.
  A recovered signal has no direct receipt for that bar.
- `unrealized` uses the original signal close minus the buy fill price,
  times quantity, less the entry fee. This already includes entry impact.
- `price_move` measures the change in USDT from that close to the latest
  mark while pending, or to the sale bar's reference open once filled.
- Pending `exit_cost` is null. The sum of the first mark and price move
  must match current unrealized P&L. Once filled, subtract the sale fee,
  spread and slippage once to reconcile to realized P&L. The accounting
  check uses unrounded amounts for every trade, including older trades
  omitted from the display. A mismatch fails the ledger review.

The assumed next open can precede receipt of the signal. The change in
mark is a paper accounting measure and cannot establish executable prices.

### When a paper attempt was observed

The open time in each attempt is the **assumed** next-bar open. The
observer records the preceding signal bar after market and news reads,
usually several seconds into that slot. The calculated fill price does
not establish that execution at that price was possible. A direct
observation means there is a receipt for the bar. It does not establish
an order submission, arrival time at an exchange or a trade.

The open position in **모의 원장 · 보유 및 손실 한도** and the latest
completed trade in **모의 원장 · 청산 손익** show the assumed open,
simulated price, signal delay and observation times. The latest trade's
net result is already included in the cumulative result. Use the paper
ledger selector to review both legs of each of the last eight exits.
The two clocks can have different evidence. For example, if polling
fails after a buy signal, the next open can be reconstructed later
even when the signal itself has a known observation time.

Each of the last eight attempts in `ledger.recent`, including rejected
attempts, has the following fields in the report JSON. The same timing
fields are also available in `entry.timing` for an open position and
in `entry_timing` and `exit_timing` on each `closed.recent` row. These
come from the original audited bar indices and survive the eviction of
an attempt from the recent list.

- `open_ms` is the UTC start of the attempted fill bar. For the open
  position, `entry.open_ms` and `entry.reference_price` identify the
  candle and its original open before spread and slippage. On a closed
  trade the corresponding times are `entry_ms` and `exit_ms`.
- `signal_observed_utc` is the preceding signal bar's own observation
  timestamp. `signal_lag_us` measures its difference from `open_ms` in
  whole microseconds. Zero denotes the same recorded instant. A null
  value means the signal bar was backfilled without a direct receipt.
- `price_observed_utc` is the receipt for the attempted fill bar, recorded
  after that bar closes. It is null for a recovered price bar, independently
  of the signal bar. Later receipts never stand in for missing timestamps.
  A direct price receipt must fall in the five-minute slot beginning
  at that bar's close. The screen displays timestamps to the second
  and the JSON preserves microseconds.

This display preserves the original replay schedule. The separate delayed
execution evaluation continues to apply its own timing and gap checks.

### Reading paper loss limits

**손실 한도 점검** and `observations[venue].ledger.levels` in the JSON
report use the settlement checker from the same read-only audit as the
position and fill list. This opt-in projection leaves the default audit
and replay outputs unchanged. A failed audit clears the levels. Delayed
and disconnected views identify the last verified values.

- The date is the UTC **opening date** of the latest five-minute bar,
  even when the close falls at midnight or display times use KST.
  Starting equity is the preceding close's mark, or the initial balance
  for a new simulation. Daily P&L includes the change in open positions.
- The daily floor uses that starting equity. The drawdown floor uses
  the highest marked equity reached since the simulation began, including
  the initial balance. The displayed drawdown is measured at the latest
  audited close. Maximum drawdown remains a separate historical figure.
- Each signed difference is marked equity less the respective floor in
  simulated USDT. A positive difference can coexist with **중단 유지**.
  The daily stop persists for the rest of the UTC bar day. A drawdown
  halt persists through subsequent days. The flags come from the
  unrounded checker state, including when both limits have triggered.
- An open position shows stop and take-profit close thresholds based
  on its simulated entry fill, plus the holding limit close time.
  A pending entry has no thresholds. A rejected exit retains the
  original position and thresholds until a successful exit. These are
  simulation conditions only. They do not specify an executable price
  or guarantee that a simulated fill will occur.

## Optional delayed paper comparison

Add either pair of flags to the corresponding venue's observer configuration.

```text
--bybit-journal /private/bybit/votes.sqlite /private/bybit/training.csv
--okx-journal /private/okx/votes.sqlite /private/okx/training.csv
```

Use the vote database and frozen training history from the same session.
The server checks the journal against the audited observations and receipt
times, replays daily model votes and checks the previously accepted journal
prefix for this process. A failed check hides the comparison with
`UNVERIFIED` while keeping a separately reconciled ledger available.
Omitting the journal hides the section. The app never writes these files.

**지연 체결 비교** and `observations[venue].delayed` summarize two paper
simulations starting at the first recorded forecast. Both require a timely
forecast record for entry. Only the reviewed simulation also requires a
`LONG` consensus. Exit decisions do not need model approval. The assumed
open is five minutes after the decision candle closes. The price is known
after the fill candle closes. Neither simulation changes the original book.

Base costs use a 5.5 bp fee, 3 bp slippage and half the 2 bp spread per
side. The stress view doubles all three inputs. P&L already includes costs.
Check the audit time, gaps, overdue forecasts and records still within the
recording window. Reconstructed attempts used prices without direct receipts.
`VERIFIED` describes the record check at that time. Performance remains
`BLOCKED` if coverage or simulation checks fail, including fewer than 30
closed trades per book and cost setting. Even `REVIEW_REQUIRED` only
calls for further research. The comparison cannot establish an investable
edge or enable orders.

The ledger switches between cost settings. The frozen report includes both
settings per configured venue, preserving each journal's check time and
performance warnings. An unverified journal contributes no comparison figures.

- In each scenario, subtract the rule-only result from the model-reviewed
  result. `realized_increment_usdt` compares closed P&L in simulated USDT.
  `increment_pct_points` compares returns including open positions in
  percentage points. These comparisons do not isolate the effect of delay
  against the ordinary ledger. Entry eligibility and subsequent trades can differ.
- For each closed trade, multiply the change between entry and first exit
  decision closes by quantity. Add the signed effects of waiting for entry
  and exit and any move between the first attempted and successful exit
  opens. Subtract round-trip fees, spread and slippage once. The aggregate
  `closed_parts` reconcile to realized P&L before display rounding. The
  separate cumulative cost includes entry costs on any open position.
- `control_outcomes` partitions settled rule-only trades by entry consensus
  (confirmed or vetoed). Any missing direct observation from the entry
  decision through the successful exit places the trade in the gap group
  instead. These group results are descriptive, not returns achieved by the
  reviewed book. Missing forecasts excluded before entry are counted separately.

### Comparing costs on closed trades

**비용에 따른 실현 손익** compares the two cost settings for the same
venue and book. Changing the detail selector leaves this comparison
intact. The paper view and frozen report show each setting's realized
P&L, closed count and number of trades with gaps. A label marks a
profit-to-loss or loss-to-profit change only if both displayed amounts
are nonzero. A book with no closes in either setting has no card.

The API and report JSON store the signed differences in USDT under
`delayed.closed_cost_change.rules` and `delayed.closed_cost_change.reviewed`.
Each is null if either setting has no closed trades. Otherwise each field
is double-cost minus base, calculated before display rounding.

- `gross` includes price movement between signal closes, entry and exit
  waits, and exit retries for completed round trips.
- `costs` includes both legs' fees, spread and slippage. A positive value
  means higher expenses. The cumulative costs in the detailed cards may
  also include an open entry and must not be substituted here.
- `realized` is the difference in realized P&L. Each result is checked
  against gross less expenses before publishing the comparison.

The two simulations can have different quantities, timing and trade counts.
Even equal counts cannot establish identical trades. A change in realized
P&L can reflect both the price path of the positions and the cost changes.
The comparison does not change the trading rules or the sample threshold.

### Price provenance in the delayed comparison

The table partitions each book's **closed** trades by observation history.
The same partition appears in the report JSON under
`delayed.scenarios[scenario][book].closed_coverage`. Each row gives
`closed` and `realized_pnl` in USDT after both legs' costs. The rows
sum to the existing realized result and are not additional adjustments.

- `direct` requires direct receipts for every bar from the entry decision
  through the successful exit, including the waiting periods.
- `recovered_fill` means at least one successful fill used the opening
  price of a reconstructed bar. Two recovered fills still count as one
  trade. A rejected attempt never supplies a fill price.
- `other_gap` means both fill bars were directly observed but some other
  bar in that interval was reconstructed. A gap can affect the timing
  of a protective exit even if both prices came from direct reads.

The last two groups sum to the count of closed trades with gaps. For
the rule-only book they also reconcile to the independent gap outcome
group. The calculation covers the full journal even when older trade
details have fallen outside the chart. A dash means no closed trades
in the group. A numerical difference against a book without any closed
trades is not evidence of better performance. Removing a group does not
simulate a new trading strategy. These diagnostics leave the underlying
book, delay schedule, model review and release checks unchanged.

### Checking forecasts after observations arrive

**AI 예측 사후 검증** and `observations[venue].forecasts` use the same
verified journal read as the delayed comparison. The selected venue's
recorded predictions are evaluated on the existing forward schedule.
No missing prediction is regenerated. Changing the cost selector only
changes the paper comparison. A failed journal check clears both panels'
figures. An older verified snapshot carries its audit timestamp.

- Ballot counts cover **all recorded forecasts**. A model can abstain
  while still supplying a probability distribution. A missing distribution
  is excluded from that model's loss and matched baseline.
- The **scoring grid** starts with the first prediction and advances seven
  five-minute bars at a time across gaps and daily refits. Each outcome
  compares opens 5 and 35 minutes after the signal close. Movement within
  ±0.19% is neutral. The final open is checked after its bar closes, at
  least 40 minutes after the signal close. The earliest pending time is
  conditional on future direct observations.
- The grid distinguishes an absent forecast, a still-open recording window,
  an outcome awaiting its final bar, and a completed interval excluded for
  missing direct receipts. A single gap can affect multiple grid slots.
  These counts differ from the per-bar coverage on the delayed comparison.
- Each model's multiclass Brier score and its training-frequency baseline
  use identical scored windows and the fit available when the vote was
  issued. Lower means less probability error. The latest resolved outcome
  shows its recorded votes and underlying price move before transaction
  costs. A score difference alone cannot establish profitability.

**비교 시점에 따른 실제 변동** compares the two observed price moves
for the same signal. A model trained on the next open uses the 30
minutes from the signal close. A journal vote can arrive after that
opening price, so its probability loss uses the 30 minutes starting
five minutes later. For a 12:00 UTC close the training convention uses
12:00 and 12:30, the scored convention uses 12:05 and 12:35, and the
outcome is available only after the 12:35 bar closes. Neither pair
represents actual fills.

- Select a signal by close time from the latest 12 fully observed,
  scored windows. The two labels in the menu are realized market
  classes in training and scoring order. The analyst decisions appear
  separately. The selection is local to the venue. An expired selection
  stays marked as unavailable until another is chosen.
- In `forecasts.window_comparison`, `changed` counts different classes
  across all mature windows. The subset `reversals` counts only switches
  between rising and falling. They measure sensitivity to price timing
  and say nothing about prediction accuracy. Each item of `recent`
  includes both pairs of opens and the original decisions. The newest
  scored pair must reconcile with the journal's last outcome.
- The frozen report retains the counts and its JSON includes the same
  bounded evidence. Changing the displayed example cannot affect the
  model, scores, sample selection or paper ledger.

In **채점 제외 근거**, the denominator includes only scoring windows
whose final comparison bar has closed in the audited history. Each
excluded window gets one reason, in the following order.

1. **판단 봉 복구** means the signal candle was reconstructed later.
   It could never receive a backdated prediction.
2. **직접 관측 후 예측 미기록** means the signal was received directly
   but no timely prediction was recorded.
3. **예측 기록 후 관측 공백** means a prediction was recorded and at
   least one subsequent candle in the scoring window lacked a direct receipt.

The panel counts distinct recovered candles across excluded windows,
including signal candles. It lists the latest eight exclusions, with
signal close, issue time when recorded, comparison opens and recovered
candle closes. A candle can appear twice in these lists. The aggregate
counts cover all elapsed windows, including those outside the list.
The frozen report summarizes the reasons. The JSON includes the same
evidence under `forecasts.exclusions`. The separate `early_missing`
count covers absent predictions whose outcome windows have yet to
finish. It does not include forecasts still eligible for issuance.
Every scored interval requires a recorded vote and direct receipts
from its signal candle through the final comparison candle.

Under **기록된 예측 · 분류별 오차**, choose an analyst separately for each
venue. For each class, `agents[name].class_errors` shows the mean predicted
probability, observed share, mean training frequency and the two mean
squared errors against that class's outcome indicator. The three terms
sum to the respective Brier scores. Each sample uses its original fit,
including across daily refits. Only forecasts with direct observations
from issuance through the final bar count. Missing values are never filled.

The signed difference is **model loss minus reference loss**. Positive
means worse. The optional `loss_interval` is for the average conditional
expected difference in **total** loss, not each class or future returns.
It reverses and negates the journal's gain bounds. The journal's
[time-uniform procedure](paper_room.md) uses two alternating streams per
model and nominal 95% simultaneous coverage under its assumptions for two
preselected journals and three models. It does not cover arbitrary
restarts or model selection. See `forecasts.uncertainty` for the method,
elapsed windows and availability. If the elapsed grid has missing windows,
incomplete probabilities, no reference or unverified timing, all three
intervals are withheld for that venue. Partial scores remain descriptive.
The frozen report includes counts, total differences and interval status
for verified venues with resolved outcomes. JSON retains the class terms.

The export omits raw journal payloads, file locations and model parameters.
Historical CSV evaluation remains separate from forward observations.

### Replaying a directional meeting

Under **방향 제안 회의록**, select a paper venue and a signal close.
The default follows the latest directional rule proposal with a verified
model record. Explicit selections stay at the selected close per venue
while the app is open. A missing selection leaves the detail area empty.
Use the selector to return to the latest meeting.

The summary above the selected meeting and the frozen report use
`observations[venue].forecasts.consensus`. The three rule `WAIT` reasons
plus the two directional `proposed` counts sum to `recorded`. Each includes
only verified votes, including those still waiting for an outcome. Gaps
and unrecorded meetings never count as abstentions.

For each direction the recorded panel reason assigns one bucket per
proposal. Missing evidence takes precedence over disagreement, which
takes precedence over insufficient support. The remainder are confirmed.
The separate `excluded` count overlaps holds. It counts proposals for
which the original daily fit's joint vote bounds ruled out two supporting
votes. An inconclusive bound gives no assurance that consensus is possible.
A confirmation contradicting a proven exclusion invalidates the journal
view. These counts do not change votes, entries, scores or release criteria.

The report includes up to eight such meetings, newest first, in
`observations[venue].forecasts.proposals`. A rule vote and a model vote
with the same name belong to different stages of the review. A direction
proposal does not imply an entry, a fill or a scored outcome. The list
includes recorded disagreements and abstentions, independent of returns.

- Each record identifies the signal close, direct observation time, vote
  recording time and last training candle close. The proposal and model
  review are bound to the original fit, including across a daily refit.
- Each model compares the proposed direction with its strongest alternative.
  Probability and lead shortfalls are in percentage points relative to the
  existing 50% probability and 10 percentage point lead requirements.
  A missing distribution has no contrast. A rounded zero does not override
  the recorded vote.
- The probability and lead bounds are conservative upper limits for that
  direction under that fit. The app marks consensus impossible only when
  at least two models cannot meet a requirement. Unknown bounds and upper
  limits reaching the thresholds cannot prove a vote is attainable.
- The journal audit supplies the same evidence used by the forward score
  panel. Invalid records clear the details. The projection excludes model
  weights, feature values, training hashes and raw vote payloads. It cannot
  change the paper simulation or issue orders.

### Following a proposal through its evaluation

**선택한 제안 · 중복 제외 평가** links each of the eight recent
verified proposals to its `assessment`. The journal's existing
`signal_skill` study covers both directions from the first forecast
through the last audited bar. The study includes rule proposals without
a vote and those reconstructed after a gap. Its total can therefore
exceed the directional count in the recorded meeting summary.

The workspace checks the study counts and outcomes against the audited
timeline. An indirect signal never reserves a window. The first direct
proposal reserves its own close and the next eight closes across both
directions and daily fits. This happens before checking forecast
availability. An overlapping proposal identifies the earlier close and
the last reserved close. An unrecorded proposal can still be awaiting
issuance. A pending assessment shows the earliest possible result time.
Once mature, missing direct observations take precedence over missing
probabilities. Only scored windows show the two opens and the actual
receipt time. Invalid evidence hides the comparison and preserves the
separate rule ledger.

The venue summary and frozen report compare the three probabilities of
the proposed direction and their arithmetic mean. Binary Brier loss is
the average squared difference from 1 for a matching move and 0 otherwise.
The opens at i+2 and i+8 must move more than 0.19% in the proposed
direction to match. A neutral or opposite move counts as a mismatch.
The references are the original training frequency and the earlier
same-side match rate with one pseudo-observation at that frequency.
These observations can share market conditions and training data.
They are separate from the seven-bar forecast grid, its uncertainty
intervals and paper fills. No voting threshold or strategy gate uses
this descriptive diagnostic.

## Historical forecast evaluation

Optionally add `--evaluation-btc /path/to/history.csv` to show **AI 예측 검증**
in **백테스트**. Supply a trusted Bybit BTCUSDT five-minute CSV with
2,031–10,000 closed, contiguous bars. The server checks shared timestamps
against the strategy history and the latest training seed. Disjoint data
cannot establish source identity. Invalid inputs stop startup. The file
is evaluated locally once, independently of the live review, rule-based
backtest and fees switch. No new public requests are needed.

The existing historical delay study fits on the first 2,016 bars and
refits every 288 bars. For a decision at i, the reference move uses
opens i+2 and i+8 and the existing ±0.19% neutral band. The last eight
decisions have no complete outcome. Each earlier decision belongs to
exactly one of seven offsets. Each offset advances seven bars at a time.
Adjacent offsets overlap in market time and are not independent trials.

Each card compares multiclass Brier loss with the delayed class
frequencies from the training window active when the forecast was made.
Pool by scored forecast counts, including neutral predictions but excluding
missing probabilities. Do not count missing probabilities as abstentions.
With incomplete coverage the card withholds its overall comparison and
count of better offsets. The expandable table always shows all seven offsets for the full study.

Use **학습 구간별 평가** to inspect forecasts made under a particular
fit. The selector and JSON `periods` include only fits with at least
one mature outcome. The total fit count includes pending fits.
`trained_through_ms` identifies the last training bar by its open.
The displayed range uses the first and last scored decision times
(bar closes), including decisions missing a model probability.
The server checks the fit digest and cutoff, outcome counts and pooled
losses against the seven-offset replay before returning a report.

**규칙 제안과 AI 합의** follows the selected fit. The frozen sheet
always shows the full study. The JSON `meeting_review` under the study
and each period partitions mature decisions by final V26 review.
`stops` counts rule disagreement or insufficient votes, volatility
vetoes and missing volume confirmation. For each remaining direction,
`proposals` groups the later price labels by the checked panel result.
Missing evidence takes precedence over conflicting model votes. With
complete, unopposed evidence, two or more matching votes confirm the
proposal. The other rows distinguish zero from one matching vote.
Only nonempty rows appear. A SHORT proposal describes a direction and
does not open a short position.

The separate `excluded` count overlaps these rows. It counts proposals
where the fit in effect at the decision ruled out two matching votes
even before seeing the features. Zero exclusions cannot prove that
consensus was attainable. The analysis checks replay timestamps, fit
identity, rule tallies, votes and outcome totals. Only aggregates reach
the client. These counts precede position, scheduling and cost filters
and cannot be interpreted as fills, wins or a test of profitability.

The cards separate neutral winners from directions below 50% probability
or a 10 percentage point lead. Missing inputs and insufficient training
are reported separately. A direction is flagged as impossible for
consensus when the probability or lead bounds exclude at least two
models. Absence of a flag does not establish that consensus is possible.
Short periods can differ from the overall result and should not be used
to select a trading strategy.

Select a period under **구간별 투표 불가 모델 수** to inspect how many
of the three models are ruled out for each direction. Select it again
to return to all periods. A missing bound is reported separately.
The all-period cards count blocked periods for each model and direction.
The frozen print sheet summarizes consensus exclusions across all
mature periods regardless of the on-screen selection.

For each period, `agents.<name>.directions` holds the vote count,
observed peak probability and peak lead for LONG and SHORT, and the
joint probability and lead bounds for that fit. The lead is the
direction's probability minus the larger competing probability on the
same bar. It can be negative. The two peaks need not occur on the same
bar. Peaks stay null without scored ballots. Stored peaks use fractions
and bounds use basis points. The UI converts these to percentages and
percentage points. Reconciliation checks the unrounded observations
against the bounds before displaying the evaluation. Bounds use only
the fit available at the time. No threshold is chosen from the results.

**분류별 예측 오차** compares an analyst's mean probabilities for
up, neutral and down with the observed shares and the training
frequencies used at issuance. The model selector follows the chosen
period. Only forecasts with probabilities enter any of the three bars.
Different analysts can have different denominators. Missing all
forecasts yields no comparison. Mean gaps alone do not measure
calibration at individual probability levels.

**판단별 실제 결과** uses the same analyst and training period. Read each
row across to see the later price moves (up, neutral, down). The first
two rows count actual directional votes. The remaining rows separate
neutral-first abstentions from a leading long or short probability that
missed a voting requirement. Ties follow the existing LONG, SHORT, WAIT
order. The counts use the unrounded probabilities at issuance. The
three shortfall counts are mutually exclusive: below 50% only, below
the 10 percentage point lead only, or below both. There is no simulated
fill or profitability measure attached to these counts.

The JSON includes `vote_outcomes` for each model in `agents` and in
`periods[].agents`. A null table means no probabilities were scored.
In `rows`, the keys `LONG`, `SHORT`, `NEUTRAL_CLASS`, `WEAK_LONG` and
`WEAK_SHORT` separate those five cases. The inner keys are the observed
classes. The sum of the last two rows equals the sum of `shortfalls`
(`probability_only`, `lead_only`, `both`). The server reconciles row totals
with the scored and directional counts and column totals with the observed
frequencies. Missing inputs, insufficient training and pending outcomes
contribute no entries. The frozen report covers all models and periods
and omits empty rows in print. Selections on the backtest page do not
filter the exported JSON.

In `agents.<name>.class_errors` each class contributes its mean squared
error against a binary outcome indicator. The three terms sum to the
existing multiclass Brier score. The same calculation uses the original
training frequency at issuance as a reference. A positive difference
means higher model loss. Period means are weighted by scored counts.
The workspace checks the totals and compares all three pooled means
against the seven-offset replay before returning them. The print sheet
shows full-period loss differences for each analyst. Differences use
unrounded losses, so the displayed components can differ by rounding.

The frozen JSON includes the compact results and normalized input digest.
The sandbox record retains the digest only. The print sheet remains
focused on the selected market close. This is hypothetical replay and
does not authorize advisory use in the paper book.

## Verified local review

With `--public`, optionally pass `--training-btc /path/to/recent.csv`
for a separate Bybit BTCUSDT five-minute training history. The backtest
continues to use `--history`. Without a separate file, that history is
also the training source. Use only trusted CSVs with 2,016 to 10,000
completed contiguous candles. The fit uses the last 2,016 candles.
Never mix venues. Matching candles do not authenticate a CSV.

The rules and local models have separate roles in **AI 회의록**.
Model review requires a bar strictly after the training cutoff, at
most 24 hours later. There must also be at least one timestamp shared
with the current public window and all shared OHLCV values must match.
A fixed fit can become unavailable before 24 hours when these windows
separate. To replace a fixed fit, restart with a new verified CSV.
An overlap with conflicting backtest data still blocks the primary
market view, independently of the training file.

Add `--daily-review` to `--public --training-btc ...` to retain a
rolling window in memory. This is optional and never writes to the
seed, journal or backtest. Only checked, overlapping Bybit windows
can extend it. The count displayed is the number of candles shared
with the accumulated window, including observations after the last fit.
The app fetches no additional history. A restart discards in-memory
state. If the seed and chart have separated, an enabled Bybit observer
can restore continuity. Otherwise the model review needs a fresh seed.

### Daily review after a restart

Recovery only runs for `--daily-review` when the last retained candle
precedes the entire current chart input. The reconciled Bybit book must
overlap the retained series and the chart. Every common OHLCV field
must match on both sides and throughout any shared backtest history.
The book can end before the latest chart close if it still provides
that overlap. A pending poll failure, clock rollback, unavailable book
or invalid configured forecast journal prevents recovery. Prior books
without an exchange clock can supply historical inputs only. The public
chart still needs its own clock check in that case.

The server stages only the missing history through the candle before
the current signal at the latest. The original daily schedule and model
validation then run on the continuous series. The latest signal is never
part of its own fit. A failed review, a replaced audit during recovery
or a missed publication deadline leaves the previous fit intact. No
observer, training file, saved vote or simulated trade is rewritten.

On the recovering close, **Bybit 원장으로 누적 자료 …봉 복구** appears
on the home page, in the meeting and in reports and saved analyses.
`market.model_check.recovery` includes the prior last open
(`previous_ms`), last restored open (`through_ms`), appended five-minute
bars (`bars`), how many lacked a direct receipt (`indirect`) and how
many overlapping retained candles were checked (`history_overlap`).
The existing `model_check.overlap` counts the chart input shared with
this restored series. This can exceed the 200 displayed candles. Shared
prices do not establish independent confirmation. Recovered bars never
increase direct coverage or retroactively issue forecasts.

The public chart can finish before the local audit. If its daily fit
has expired or lacks overlap, the server retains the original validated
chart inputs privately for this close. A successful current Bybit audit
can trigger one local review after both reads finish, in either order.
This works even if the audit outlasts the five-second chart wait. It
does not fetch more candles, change a wait deadline or count another poll.
All original input rows are compared, including those before the 200
displayed candles. The rules and prices remain visible during inference.

**AI 재검토 중** marks this attempt on the home page. On success,
`market.model_check.recovery.chart_checked_utc` preserves the initial
chart check. The model's `target.checked_utc` and `market.checked` give
the later publication time. The browser checks both times against the
same close. Previously issued reports keep their original evidence.
An expired close, clock reversal, replaced audit or chart, or invalid
model output discards the attempt. A repeated read of the same audit
cannot restart it.

As in the supervised journal, signals 1 through 288 use the initial
fit. Beginning at signal 289, train on the prior 2,016 closed bars
ending at signal 288. Repeat every 288 bars. Keep at most 2,304 bars.
Only install a staged fit and history if the corresponding view is
still current at publication. An unavailable refit blocks model advice
and leaves the last accepted training history intact for the next slot.

A warning such as **상승·하락 합의 불가** applies to the current
fit. It means the existing journal's joint vote bounds rule out two
votes for each listed direction, even before looking at the latest
bar. Absence of this warning does not establish that agreement is
attainable. The same exclusions are shown in the frozen report.
The bounds do not change predictions, strategy or the paper book.

For each new eligible Bybit view, one local subprocess per trader
receives only its coefficients and the latest 55 candles. The parent
reconstructs each model input and distribution and checks the tally,
peer support, opposition and abstentions. Failure of one worker
suppresses the three-model review for that bar. There is no partial
quorum. Missing model evidence can lead to a verified abstention.
A verified calculation does not establish predictive accuracy.

The meeting, frozen report and saved records display the features from
each verified ballot. ATLAS compares the close with five bars ago and
with SMA20, then compares SMA20 with SMA50. ORBIT uses the volume
multiple over the preceding 20 bars (capped at four) minus one, the
open-to-close percent change, and that change times the capped multiple.
The price changes are clipped to ±3% before weighting. ECHO maps the
prior 20-bar low and high to −1 and +1, clips the position to ±2, and
records strict breaks above and below that range. Missing inputs stay
unavailable, including when viewing an older record. The report keeps
the three rule reference prices in `market.rule_inputs` without the bars.

The group summary compares model votes with the final rule verdict
after risk and volume checks. A WAIT verdict has no direction to
support or oppose. Model abstentions never count toward agreement.
The peer lines compare each directional vote to its fellow models.
Class probabilities refer to the move between the next open and the
open six bars later, with ±0.19% inclusive classified as neutral.
They do not measure the likelihood of a profitable trade.

### Reading the model's time window

**분류 기준 시가** gives the opening times of the two candles used to
define the return class. For a signal candle opening at 11:55 UTC and
closing at 12:00, these are 12:00 and 12:30 UTC. They are fixed timestamps,
not a countdown from when a viewer opened the page. The interface shows
both dates when the interval crosses midnight in the selected time zone.

**서버 검산** shows when the workspace server checked the completed
analysis for publication. The elapsed seconds since the first open are
rounded down. The first price can already be in the past. This check does
not document an advance forecast or an available fill. The supervised
paper journal keeps its own independent issuance and receipt times.

- A published review carries `market.model_check.target` with `start_ms`,
  `end_ms`, `label_band_pct` and `checked_utc`. There are no future prices
  in this object. It is absent when there is no verified panel.
- The browser compares the rule candle and metrics, the label interval,
  the publication window and the model training cutoffs with the chart.
  Because two bars can share a fit, it also reconstructs the three input
  vectors from the candles and checks each value within 1e-8, including
  whether a missing feature requires abstention. Matching inputs cannot
  distinguish different bars with identical features. A mismatch keeps the last accepted
  analysis and disables new saves and report reissue until recovery.
- Polling changes `asof` independently. The frozen report and personal
  archive keep the target with the original review. An older saved
  meeting without the target explicitly lacks this timing evidence.
  A later view cannot supply the missing publication timestamp.

Open **방향별 투표 근거** on a model card to see the two directional
tests, even when the rules abstain. Each direction is compared with
the highest-probability alternative, which can be neutral. A vote
requires both 50% probability and a lead of 10 percentage points.
Shortfalls are computed from unrounded probabilities. When a rival
leads, the shortfall includes that deficit. The separate fit bounds
can rule out a vote for the duration of this fit. Passing a bound
does not establish that a vote can occur.

The workspace reuses the journal's pairwise log-probability check.
It reports which class the intercept favors and the direction of
the single largest absolute market term in the score difference.
A tie or all-zero market terms produce no featured input. If the
log ratio cannot be reconciled, neither attribution is displayed.
These comparisons explain the model's score, not market causality.
They never issue a forecast or update a fit. The display stores
the limited summary in `model_check.diagnostics` with no coefficients
or raw score terms. Older saved records do not acquire explanations
from a subsequent fit.

The account snapshot and report JSON include the model check status.
The in-memory view is evaluated on demand. It never creates or extends
a forecast journal, and the separate supervised observation is unchanged.

## Direct observations on the Bybit chart

With a current public Bybit chart and a reconciled Bybit observer,
the chart shows how many visible closes were observed directly and
how many were filled in later. Amber diamonds identify recovered
prices in both candle and line mode. Use **복구 봉 보기** to inspect
a gap. When several are visible, **복구 봉 넘겨보기** starts with the
newest, cycles to older gaps and wraps. The candle header shows the
open time. The source line shows the close five minutes later.

The server compares all OHLCV fields and timestamps over the last
144 eligible bars or the shorter available ledger. Warm-up prices
before the first receipt remain **대조 전**. The API only includes
`observations.bybit.chart_coverage` when the two windows agree.
Its `bars` counts eligible closes and `recovered_close_ms` lists the
recovered close times in ascending order. The client cross-checks
the latest two hours against the observation history. Missing,
stale or inconsistent evidence suppresses the chart markers.

The six-hour report counts 73 closing prices, including the initial
comparison price. The six-hour live chart shows 72 five-minute bars.
Reports retain the evidence available at issue time. A recovered
price cannot create a missing forecast or extend a direct observation
streak. These annotations do not change the analysis, model inputs,
account snapshot, polling schedule or simulation.

### Inspecting a recovered close

Choose **복구 봉 넘겨보기** (or **복구 봉 보기** for a single gap) to
inspect the selected five-minute close. Read the time of the first
subsequent direct receipt, the delay since the missed close and the
number of failed requests in that slot. The final failure is a
sanitized diagnostic. Missing failure records leave the cause unknown.
A retry in the next slot cannot be attributed to the missed close.

The optional `observations.bybit.chart_gaps` array follows the exact
chronological recovery list in the current matched chart. Multiple
consecutive gaps share the same receipt but keep their own failures.
When forecast inputs also match, `excluded_signals_ms` lists the
decision **close** times of all elapsed forward windows containing that
gap. One gap can fall in two windows. A window may contain multiple gaps,
so adding these counts can double-count exclusions. An empty list means
no such window has elapsed. An absent field means evidence is unavailable.
The seven-bar grid remains anchored to the first recorded signal.

On the chart, **채점 제외** links a recovered close to each affected
decision close. The top timestamp says **시작** and precedes the close
by five minutes. Open a decision to see the original votes, the two
opens compared for scoring and the last required receipt. Links back
to the recovered closes identify the interruptions. For example, a
16:20 decision compares opens at 16:25 and 16:55. The latter bar closes
at 17:00, so a missing 17:00 receipt prevents scoring. At 17:35 another
window starting at 16:55 can become eligible for the same exclusion.
These times describe the required evidence, not a reconstructed outcome.

Moving to an earlier close expands the chart to the smallest suitable
range if needed. Times outside the audited chart and a reference to
the selected recovered close itself are labels only. The browser
requires consistent evidence across the gap list and counts unique
affected decisions against the verified exclusion total. An invalid
link set leaves the price chart and basic recovery markers available.

The six-hour report shows the most recent recovered close among its 73
price points at issue time. Export JSON for the full matched chart
window of up to 144 closes. These details reuse the existing read-only
audit. They never schedule a request, create a vote, restore eligibility
for scoring or count toward uninterrupted coverage.

### Recorded votes at a selected close

Select a candle to see the rule verdict and the AI review recorded for
that close. **규칙 제안** cycles through recorded directional proposals
in the visible time range, newest first. The number counts proposals
with a verified AI record, including abstentions. It does not count
orders or scored outcomes. Hover or use the arrow keys for a compact
summary. Tap a candle or use the proposal button to open the individual
ATLAS, ORBIT and ECHO ballots and reasons.

The public Bybit observer reuses the verified journal read. It joins
each vote to the original rule meeting by signal index and checks the
chart against the entire input span, including the 54 earlier bars
needed for the oldest 55-bar window. A price can still have a direct
receipt when its historical vote cannot be verified. No prediction is
made for a gap. The newest direct close can be waiting for a record.

When verified, `observations.bybit.chart_ballots` contains at most 144
chronological records. Each has a close time, original issue time,
rule verdict and review, advisory decision and reason, and the three
individual decisions, reasons and original class probabilities. Tap or
click a candle, or press Enter after moving with the arrow keys. The
detail card highlights the highest class per analyst. These are forecasts
of 30-minute price movement from the next open (neutral within ±0.19%).
They do not measure trade success. Missing inputs or insufficient training
produce a null distribution, never three zeroes. Escape closes the card.

The browser checks ordering, recording windows, direct closes, class sums,
the unrounded 50% and 10 percentage point voting thresholds, the consensus
rule and exact scores for a matched latest meeting. An invalid list is
discarded separately from price data. Report JSON keeps the list at issue
time. These records never enter the account snapshot or change the paper book.

A full GET may include an `X-Chart-Ballots` response header. A client that
still holds the verified list in memory can echo this opaque version on
the next GET. Only a single exact match covering both close time and
complete list permits `chart_ballots_unchanged: true` in place of the
list. Always check the response version, close and new receipt coverage
before reusing records. No other fields are skipped. Omit the header to
request the full response. Both forms use `Cache-Control: no-store`.

The observer computes this version once when it verifies a new journal
window. The window and its version are published together and remain
immutable until replaced. A late vote triggers a new version even at the
same close. The handler still builds each response from current evidence,
including clock, feed health, price coverage, recovery details and audit
status. It consumes the internal version before encoding the response.
Standalone report providers without this metadata use the same digest
calculation on demand.

### Reviewing a scored forecast on the chart

**최근 채점** cycles newest first through the verified Bybit decisions
visible in the selected range, drawn from the journal's latest 12 scored
windows. Try 12 hours for a wider selection. The count can be smaller
than the number of ballots or directional proposals. A vote to wait can
have a scored probability distribution.

For each decision the card compares the two opens 5 and 35 minutes
after its close, using the forward ledger and excluding the training
window. **결과 확인** gives the time of the direct receipt at or after
the final close 40 minutes after the decision. The observed class is
neutral for absolute changes up to 0.19%. The table shows the original
probability assigned to the observed class and each analyst's single
multiclass Brier score. Sum the squared differences between the three
unrounded probabilities and the one-hot outcome. Lower is better on
that observation. A missing distribution has two dashes. These numbers
do not measure profit or trade success.

The chart checks the seven-bar schedule, all nine direct closes, ballot
times and decisions, both open prices, the outcome and the latest
journal summary. Missing or inconsistent evidence hides the optional
score view. It uses the existing window comparison, chart and ballots,
without fetching data, changing the forecast or writing to the ledger.

## Optional OKX price comparison

Use `--public --compare-okx` to compare the Bybit perpetual with
OKX BTC-USDT-SWAP. The comparison checks for a reusable OKX window
before making a public request. This runs independently from
the primary read, at most once per verified five-minute slot, with
failed attempts spaced at least 30 seconds apart. The normal run
without this option makes no OKX calls.

Open **시세 검증** below the chart. The primary check shows the number
of contiguous completed bars validated, the closing time and the time
of the check. For historical data it reports the CSV length only.
The comparison requires two current windows with all 200 displayed
timestamps aligned. For every matched close the difference in basis
points is `10000 * (Bybit / OKX - 1)`. The maximum is the largest
absolute difference over those 200 closes, independent of chart zoom.
Different venue prices, volumes and even rule votes can be legitimate.
Review the two verdicts, changed votes and the volume multiple compared
with the prior 20 bars. Volume uses the base asset on both venues.

**거래소별 규칙 판단** in the frozen report uses the same comparison
as the live chart. The table shows each meeting's directional counts,
review, changed ballots and the indicators behind those differences.
APEX's volatility veto is separate from its direction vote. Displayed
inputs are rounded. For example, a volume multiple printed as 1.3000
can still be below the ORBIT threshold before rounding.

When verdicts differ, **가상 재집계** substitutes the other venue's
votes or veto in the original rule tally. It shows every smallest set
that reproduces the other verdict, in each direction. A plus sign
joins inputs that must be swapped together. These sets can differ
between directions. They explain how the rule tallies change, without
predicting how prices would respond. No swaps are applied to the
underlying meetings or the simulation. When verdicts agree, any ballot
or veto differences remain visible without a hypothetical recount.

In the exported JSON, `comparison.vote_differences` keeps the directional
changes. `comparison.rules` adds the decision candle's opening time,
two vote summaries, relevant indicator values and `minimum_changes`.
`to_reference` starts at Bybit and targets OKX. `to_primary` reverses
the comparison. Both lists are empty on agreement.

The secondary read uses only confirmed OKX candles and runs the existing
six rules. It never fills a missing Bybit price, trains or queries the
Bybit models, modifies the decision, or enters the simulated ledger.
A missing, expired or rejected input hides the comparison. The old
analysis report remains frozen. Reissue it to get the newest available
pair. Printed reports include the frozen comparison. The private
account record still stores only the
primary decision. No comparison establishes continuous coverage, venue
authenticity, settlement quality or a profitable spread.

## Headline availability

The workspace reuses the paper observer's source, timestamp, category
and evidence checks before selecting up to 12 articles per tab. The home card
shows the collection time of the displayed list. The news page also
shows the latest checked source states and a separate check time if an
outage left an older list on screen. The report freezes news, venue observations,
market freshness and cross-venue comparisons at one display time. In the
JSON export, `asof` is the server time. The browser estimates
`display_asof` by adding the greater of wall-clock and monotonic elapsed
time since the request started, so a device sleeping through a refresh
can still age out data. This estimate includes request latency.

The printed summary and JSON use the unfiltered general list of up to 12
eligible headlines. The summary counts this list by publisher. It can
differ from both the selected topic and the latest source checks.
`news_health.server_status` retains the last server result.
`news_health.status` describes availability at report creation. A lost
connection or pending resume check marks enabled news `OFFLINE`. The
page flags previous source checks while disconnected or delayed. The
browser removes expired stories even during an outage. Refreshing data
does not rewrite an open report. Use **다시 작성** after reconnection
to capture a new snapshot.

- A failed read from every source or an invalid batch leaves the last
  verified collection in memory with an unavailable warning. A valid
  empty collection can clear it. Partial coverage and an overdue refresh
  (five minutes) have separate labels.
- The API and the active page exclude headlines outside the 24 hours
  before their respective observation and display times. Headlines remain
  contextual only. These checks do not verify the truth of a story, its
  market impact or rights to redistribute it.

### Reading source checks

On the news page and in the frozen report, distinguish the check time
from the collection time of the headlines still displayed. The latest
check may have failed while an older collection remains visible.
`news_health.accepted` counts unique, validated articles per source at
the check, before the 12-story display cap, client expiry and topic
filter. Zero accepted articles from an unavailable source says nothing
about what the publisher actually posted. A degraded empty collection
is flagged separately on screen.

For transport failures, `news_health.failures` contains only a fixed
reason, whether a request was attempted and, when applicable, the
minimum remaining wait in seconds at check time. No URLs, headers or
exception text are retained here. HTTP refusal, redirects, timeouts,
DNS and TLS errors are distinguished from invalid RSS. These describe
what this client observed. They cannot identify who caused a failure
or reconstruct the cause of an earlier generic outage.

The private web worker checks sources at the existing five-minute
cadence. HTTP 429 sets a per-source wait of at least five minutes from
the failure. Longer Retry-After instructions and valid Retry-After
values on HTTP 503 are respected, using seconds or HTTP dates. A delay
with more than 12 significant decimal digits blocks that source for
the process lifetime and reports null seconds. A wait can skip a whole
collection cycle. A skipped source retains the previous reason with
`attempted: false`. This never extends its deadline. The other primary
and the existing conditional fallback remain independent. A skipped
or failed source does not contribute new headlines. The waits apply
only to this process's web reads. Paper observation evidence, trading
inputs and the news coverage gate remain unchanged.

The news page applies each topic to the whole verified collection before
the 12-title display limit. **BTC 언급** uses
explicit Bitcoin or BTC mentions from V128. **규제·보안** uses the
regulation and exchange security categories. The original headline stays
in its source language. Unclassified titles remain in the full list.
These filters have no effect on the brief, report, model or strategy.

The analysis API keeps the latest 12 titles in `news.articles` and adds
only the older matches needed for the two topic lists to
`news.topic_articles` (at most 24 more). A match for both topics appears
once in the response. Both lists retain newest-first order and expire at
the same 24-hour boundary, including after a failed refresh. Switching
topics makes no extra request. The active count and publisher breakdown
refer to the visible titles. The home brief still uses the first three
general titles. Topic-only titles stay out of report downloads.

### Headline receipt times and title changes

On **시장 뉴스**, open a title to compare four times in KST or UTC.
**게시처 표기** is the publisher's claim. **앱 첫 확인** is the first
receipt of this article ID in the current sequence of checks.
**현재 제목 첫 확인** is the first receipt of the present title in its
current run. **최근 수신** is the latest receipt from that source. The
feed check can finish later. None of these proves original publication
time, market impact or availability for trading.

The existing news audit compares canonical article IDs and normalized
titles across successful workspace collections. The comparison includes
the whole verified batch before applying topic and display limits. Only
the previous batch's source, title signature and receipt times per ID
are retained for comparison in memory. This is independent of the paper
observer's session history. The sequence restarts when a title's ID
disappears, the check fails, more than 24 hours pass between collection
completion and the next start, or the server restarts. A clock reversal
rejects that update. An outage leaves the previous display and its
original times intact, subject to expiry.

The article fields `first_seen_utc`, `title_since_utc` and
`observed_at_utc` carry the receipt times. `change` is `NEW` at the
start of a comparison, `REPEATED` for the same title, or `REVISED` for
a different title on the same ID. A change in the claimed time alone
does not count as a title change. A title change does not alter publication
order. The report counts changed titles only in the displayed general
list at issue and preserves its receipt fields in the JSON download.

### Security mentions in the workspace

The **규제·보안** filter includes the existing regulation and exchange
security categories plus literal English phrases about withdrawal pauses,
wallet incidents, data or security breaches and phishing. Selection still
precedes the 12-title cap, in publication order. A title matching several
rules appears once. Expand its row to see the original matching phrases.
The general list in the report JSON preserves those phrases at issue.

The optional `risk_mentions` map records the first matching phrase for each
of `WITHDRAWAL_PAUSE`, `WALLET_INCIDENT`, `BREACH` and `PHISHING`. It is
computed afresh from each verified title. For example, “halts withdrawals
after hot wallet incident” matches two rules. A revision to “cover losses
after hot wallet theft” only matches the wallet rule. A conditional warning
to halt withdrawals also matches. No alert establishes an ongoing outage,
verifies an incident or predicts its effect. Other phrasing, languages or
missing feeds can leave incidents out. Consult the institution's notices.

These fields are added only to display copies. They do not alter V128
categories, the paper journal, the analyst meeting or simulation decisions.

## Preview server capacity

### Response sizes and freshness

The private server supports gzip on GET and HEAD for shared text assets,
the verified Three.js modules, the fixed backtest JSON and the current
analysis JSON. It reads the allowlisted files and prepares both static
representations together when the handler is created. Restart the app
after changing those files. The backtest URL still hashes the original
JSON. The browser decodes the body before verifying the digest.

Every analysis request still checks the current market slot, updates
the observation status and computes the snapshot ID. Only then does
the server compress that response, outside the research lock. Polls
never reuse a previous response body. The report is shared across
sessions and must remain free of account or session data. Sandbox
requests and errors bypass compression. PNG files use identity.

The default is identity when the client sends no encoding preference.
Explicit gzip or a wildcard can enable compression. An explicit gzip
refusal overrides a wildcard. If all supported encodings are excluded,
a known resource returns 406. Negotiated responses include
`Vary: Accept-Encoding` and retain `Cache-Control: no-store`. The
length describes the selected representation, including on HEAD, which
has no body. A gateway may negotiate its own representation separately.

### Connections and deadlines

The private app requests a 32-connection listen backlog and accepts at
most 16 active HTTP connections per process. On saturation the accept
loop waits briefly for a free worker while connections stay in the OS
queue. The OS can clamp this backlog. Each handler allows up to five
seconds of socket inactivity. The request line, headers and any sandbox
body also share an eight-second receive deadline from handler setup.
Reading another fragment does not restart the clock. The normal socket
timeout applies again to response writes.

If input expires before the headers finish, the server closes the
connection. After accepting sandbox headers it returns 408 on a body
timeout, or 400 on early EOF. The declared body must arrive in full
(1–512 bytes) before account processing starts, even if a prefix alone
would parse as JSON. The client does not retry a mutation automatically.
If a response is lost, reopen the account dialog and check the current
state before repeating an action.

These limits address local bursts when a browser starts the app and
loads the optional room. Public market and news reads remain independently
coalesced. The receive deadline excludes OS queue time, database work,
computation and sending the response. A production service still needs
an authenticated gateway, end-to-end deadlines, per-user rate limits
and deployment-specific load testing. Keep the preview private.

### When a background refresh cannot start

If the server cannot create or start a background worker, the report
lists that job under `refresh_deferred` instead of leaving it pending.
The server waits 15 seconds per affected job before allowing another
start. An open page can use `refresh_retry_ms` to check again. Other
jobs keep their own deadlines. Only a successful start consumes a
scheduled attempt or an early local chart recovery. Exchange cooldowns
still apply. No request runs solely because a deadline elapsed.

The page names the affected charts, news or ledgers. News is marked
delayed if the initial worker could not start. An unavailable ledger
audit hides the previous receipt until a new audit succeeds. A local
start failure does not create a market incident or change the last
verified chart. This handles worker startup failures only. A blocked
running worker and an unavailable HTTP server require separate recovery.

### Private HTTP diagnostics

The workspace access log records a timestamp, a known method (or
`OTHER`), a route category and the response status. For example,
`GET trials 200` omits the trial digest. Unknown targets, including
URLs with query strings, are logged as `unknown`. The peer address,
raw request line, cookies and body are not included. A logged status
is selected before the write and does not prove delivery to the client.
Interrupted reads use a fixed message. Broken pipes, connection resets
and aborts are debug events. Unexpected handler exceptions remain
errors with the exception type and source file name and line number.
These rules cover the app's HTTP logs only. Review gateway logs and
retention separately before allowing access beyond the owner.

Parser and unsupported-method errors return an empty body with the
same no-store and security headers as application errors. The server
rejects headerless HTTP/0.9 requests so a report cannot be delivered
without those headers. A disconnected client does not trigger a retry.

## Checks

```sh
export PYTHONPATH=.:tests
python -m unittest test_paper_room_workspace test_paper_room_accounts \
  test_paper_room_evaluation test_paper_room_observation_log
python -m pip install playwright==1.62.0
python -m playwright install --only-shell chromium webkit
python tests/analysis_browser.py
python tests/analysis_browser.py --mobile-webkit
```

The analysis workspace workflow runs on pull requests touching the
app, shared scene, listed analysis dependencies or their tests. It
checks JavaScript syntax, the Python modules above, both 2D browser
runs and the Chromium WebGL check below. It has read-only repository
permissions. CI uses the official Playwright Python 1.62.0 Noble image
pinned by digest. Update that digest and the Python binding together.
Installation requires network access. The checks run
against loopback with generated candles, mock news and temporary
accounts. No market or payment credentials are needed.

Use a virtual environment with the Playwright system dependencies.
Optionally set `CHROMIUM_PATH` or `WEBKIT_PATH` to the matching executable.
Both runs exercise six main viewport widths, touch selection at the chart
boundaries, keyboard input, the frozen report download, an outage and
reconnection. Mobile WebKit uses a touch viewport and device scale
factor of two. After resizing, the dashboard and WebGL tests allow two
animation frames for layout and canvas repaint. They check the requested
width against the viewport and check both the root and body for horizontal
overflow. WebKit can return the preceding body width on the first read
after rotation.

The header, page margins and modal dialogs use the browser's safe area
insets in screen mode. Rotation tests simulate a top cutout, symmetric
and one-sided landscape cutouts and a bottom gesture area. They verify
the selected candle, canvas resolution, touch targets, installation guide
and account dialog. Test on physical Android and iOS hardware with owner
sign-in before claiming PWA support there.

## Release gates

The private workspace does not authorize real trading, exchange account
access, withdrawals, commercial publication or unattended paper operation.
The registered historical screen remains blocked. Keep the original
strategy, forward evaluation windows and costs frozen.

Before any customer release, document the following reviews with counsel
and the security owner for each intended jurisdiction, including Korea.

- Classify general research, interactive personalized recommendations,
  paid analysis and financial promotions. Confirm any registration and
  virtual-asset service obligations before enabling a product tier.
- Confirm redistribution rights for candles, headlines and derived data.
  Record permitted retention, attribution, deletion and source outage rules.
- Review performance presentations, drawdowns, fees, model limitations,
  conflicts, suitability and disclosure placement. Exclude misleading
  win rates, guaranteed outcomes and hypothetical results labeled as live.
- Verify account isolation, session expiry, consent, data minimization,
  access, export, erasure and incident handling before collecting user data.
- Validate sandbox subscription changes without billing instruments.
  Document renewal, cancellation, refund and consumer protection obligations.
  No real payment or exchange credentials belong in this preview.

## Optional private profiles

Enable the sandbox only on a private origin. Pass
`--sandbox-dir /path/outside/the/repository` to the analysis app. Use
a new directory or an existing owner-only directory (mode 0700). Omit
the option to disable the sandbox. The original desktop APIs keep their
read-only contract. The new app's exact `POST /api/sandbox` route is the
only HTTP write path for trial profiles. In loopback mode use the exact
`http://127.0.0.1:PORT` origin. In Cloud the expected origin is the
configured HTTPS portal. Use a separate test identity for each trial.

Open the profile icon and select **체험 계정 생성**. Privately retain
the one-time display of the generated login code. Anyone holding that
code can access that trial profile. Never enter a production password,
payment details or an exchange key. The login code and session token each
use 32 random bytes. The local SQLite store retains only their hashes.
A new login invalidates the previous session. Sessions expire after eight
hours. HTTPS sessions use a Secure, HttpOnly, SameSite=Strict host cookie.
The HTTP loopback test cookie lacks the Secure flag.

### Research history across weeks

The default **체험 계정 생성** keeps the seven-day limit. Add
`--offer-research-profiles` alongside `--sandbox-dir` to offer **새 연구
계정으로 90일간 기록 보관** on the signed-out profile screen. Only an explicit
**90일 보관에 동의하고 연구 계정 생성** request (`create_research`) creates
a separate profile with a fresh login code. Existing records stay with the
original profile. Save each code privately before signing out. A lost code
cannot be recovered. No payment, extension, automatic renewal or import is
involved. The offer can be turned off without affecting existing profiles.
The server refuses research signup while the offer is off.

The 90 days run from creation. **보관 종료** shows the deadline. The journal
still has a normal limit of 1,000 events and 32 MiB, with separate reserves for
protective actions. It can fill earlier. Save exports before expiry. Workspace
lifetime and disk availability may limit retention. Login expires within
eight hours. Sign in again to access past meetings. Scheduled work has its
own authorization checks. A new login does not renew the previous schedule.

On startup SQLite adds a membership table and an access view. Existing
profiles keep their original dates. Keep the upgraded account module when
disabling signup. A legacy server can fail to start when its seven-day
cleanup encounters a protected research profile. The foreign key blocks
premature deletion. Restart with the current version and leave the marker
and foreign key checks intact. The current server removes the marker and
all owned records atomically on manual deletion or expiry.

### Keeping an open archive private

**세션 종료** shows the earlier of the eight-hour session limit and
the profile deadline. **체험 종료** shows the trial expiry. Privately
retain the one-time code before switching apps. Closing or hiding the
document clears the dialog including an unsubmitted login or newly
displayed code. This does not sign the device out. An offline event or
an unverifiable session clears and locks the open archive. Reopen the
profile to ask the server for current state.

- An authenticated response supplies an effective deadline and remaining
  milliseconds. The client subtracts elapsed time from request start,
  using both wall and monotonic clocks. A local timer clears the display
  at expiry. A capture-phase check also blocks clicks after the deadline,
  including the local JSON download controls.
- While signed in with the archive open, the browser checks the session
  after 30 seconds if more time remains. A normal authenticated operation
  also rechecks the session. The check uses the existing same-origin
  sandbox POST with action `check_session` and the displayed account ID.
  A read-only SQLite transaction reads the session and creation timestamps,
  test plan version and ordered saved-record keys for this owner. It returns
  a revision digest alongside the time limits. The check sends no documents,
  record keys, login codes, renewal or Set-Cookie. A signed-out view also
  leaves cookies alone so a delayed response cannot clear a newer login.
  The browser fails closed on errors including a five-second check timeout.
- The open archive locks if the revision changes, including after another
  tab deletes and re-saves identical evidence at the same close. An unchanged
  repeat save keeps its revision. The plan version also tracks test receipt
  changes. The revision is a freshness check only. Access still requires
  a valid cookie and matching account.
- Both archive JSON controls start a new check after the click, even if a
  periodic check is in flight. Closing the dialog or losing connectivity
  cancels the pending export. The browser exports only the previously
  displayed evidence after confirmation. Revision data stays outside the
  files. This check does not affect the separate market report download.
- Other tabs supporting BroadcastChannel receive a reset signal without
  identifiers on login, signup, logout, account deletion or record removal.
  Rotation on another device and changes missed by a suspended tab are
  detected on the next server check. A change after the server's check
  can still race the browser writing the file.
  Suspension, throttled timers and requests in flight can delay detection.
  Client cleanup cannot undo a server transaction or revoke a downloaded
  file. Reopen after an interruption to verify an operation before retrying.

### Trial records and retention

- The service allows at most 32 active profiles across both options. Access
  ends seven days after trial creation or 90 days after research signup
  even if the user just signed in or upgraded
  a test plan. Export needed records before that deadline. Manual account
  deletion and expiry both remove the profile, its saved analysis
  and test receipts together in a single SQLite transaction.
- Opening the sandbox sweeps expired trials before serving traffic.
  While the analysis server runs, one maintenance thread checks every
  five minutes even without HTTP requests. It also clears expired session
  hashes without deleting the trial or its records. Successful account
  write transactions apply the same cleanup. The read-only session
  check never performs maintenance. No sandbox means no worker.
- A locked or unavailable store defers the background pass. The worker
  logs a warning without account details and retries after one minute.
  A failed transaction rolls back. No new account file is created by the
  worker. Check storage availability and permissions on recurring warnings.
  Server suspension or storage errors may delay deletion. Access checks
  still enforce expiry independently of the worker.
- SQLite secure deletion is enabled for these transactions. This is
  logical deletion from the active store. It cannot guarantee erasure
  of storage media, journals, environment backups or downloaded files.
  Backup retention and user privacy review remain release requirements.
- A save requires the close and `snapshot_id` shown by the current app.
  The ID covers the stored market and model evidence, status, source and
  trial digest and backtest window, excluding the changing query time.
  The account dialog
  pins this ID at render time. The server independently recomputes it
  before insertion. On a changed analysis, reopen the dialog to review
  the new one. Reload older clients after updating the server. At most one
  immutable record is stored for each close per account. A delayed record
  retains its source and status. Repeating an identical save keeps the
  original record and consumes no extra slot, even after a downgrade.
  If another request saved different evidence at that close first, the
  response marks `save_conflict` and the dialog explains that the original
  was kept. The dialog compares the current analysis with the saved
  evidence when loaded. Reopen it to check changes from other sessions.
  While viewing a frozen report, saving
  is disabled if the current primary analysis differs from the displayed
  one. **다시 작성** creates a report for the latest loaded analysis.
  The report JSON's `snapshot_id` refers to the primary evidence as
  supplied by the server. It does not bind later client connectivity,
  headlines, the secondary venue or observation logs.
- Expand an entry under **내 분석 보관함** to review the six votes, risk
  decision, model probabilities and peer responses at that close.
  The only additional prices stored in `rule_inputs` are the preceding
  20 bars' low and high and the close five bars earlier. Records saved
  before this change stay readable and mark the missing prices. The
  display never fills missing evidence from the current chart.
- Each new record includes `trial_window` with the number of backtest
  candles and the opening timestamps of the first and last candle.
  For desktop CSVs it also keeps the input count, excluded count and
  source timestamp unit. A change in this scope invalidates a pending
  save even if the replay results are identical. Records without this
  scope remain viewable and are marked as unavailable for comparison.
  The account API returns comparison IDs separately in `record_snapshots`.
  Neither archive download contains those IDs or the removal keys.
- **저장한 회의록 JSON** downloads one saved market and model record.
  It excludes the account identifier, login code, receipts, unrelated
  records, news, raw candle history and paper ledger. Use the separate
  analysis report JSON for the news and observation context at report
  time. Store exports privately. Account deletion cannot revoke downloads.
- **전체 회의록 JSON** exports the saved records shown in the dialog, newest
  save first, with paper-only and order-disabled flags. It contains no
  profile, receipt, login, session or record management fields. Reopen
  the dialog to include changes made elsewhere. The file cannot be
  imported to restore deleted records.
- Open a meeting and confirm **이 회의록 삭제** to remove just that record.
  The server matches the active session, account, close and a random key
  per save inside one transaction. Duplicate saves keep the original
  key. Saving again after removal uses a fresh key even for identical
  evidence. A stale removal fails without removing the replacement.
  Reopen the dialog to check current records after an error. This is
  logical deletion, with the same storage and backup limitations as
  profile deletion. It does not change plan status, receipts, paper
  observations, strategy inputs or anyone else's archive.
- On startup the sandbox adds a record key column to older stores and
  assigns any missing keys in one transaction. Saved JSON is unchanged.
  Run one preview version per store. Keys are supplied separately from
  the meeting documents in authenticated account responses.
- The three plan controls exercise success, decline and cancellation with
  zero charge and no provider. A version check rejects concurrent replays.
  The service retains the last 20 test receipts. Approval increases the
  storage limit from 5 to 30. Cancellation preserves existing records and
  blocks new saves until fewer than five remain. The dialog displays
  how many records must be removed to make space for one more.
  The plan has no renewal.
- These are temporary preview parameters. Production identity recovery,
  abuse prevention, audit retention, processor integration and a security
  review of the hosted authentication boundary remain open.

Run `python -m unittest discover -s tests -p 'test_paper_room_accounts.py'`
for isolation, credential rotation, expiry, concurrent test approvals,
deletion and origin checks. The Chromium test above creates and deletes
an account in a temporary directory and never contacts a payment service.

## Optional shared 3D room

The workspace and V56 desktop office share geometry from
`web/office_scene.js`. The desktop office still has its original data
contract. Keep the module next to `office_3d.html` when serving the legacy
page. The private app uses a local, pinned Three.js installation. To
prepare it without adding generated files to the checkout, use a private
dependency directory outside the repository.

```sh
npm install --prefix ../space-bar-webgl --no-audit --no-fund --ignore-scripts three@0.180.0
python -m agents.analysis_app --history /path/to/btcusdt.csv --three-dir ../space-bar-webgl/node_modules/three
```

The server verifies the two minified modules and MIT license before
listening. A mismatched package fails startup. Omit `--three-dir` for
2D-only operation. The workspace only loads graphics on **3D 룸**
(`/#office`). It never needs an external graphics CDN. The original
legacy page still uses its existing CDN import.

The desk labels show the six rule votes and the final reviewed verdict
from the same analysis response as the chart. Select a label or use the
keyboard-accessible list, then switch between the overview, overhead
and close-up cameras. The wall price and time identify the last
completed bar. The line uses 72 five-minute closes. Historical CSV
views are labeled separately. An expired public observation disables
the desk signals until recovery. Rule votes remain available as a
last-observation reference. WebGL loss does not block the chart,
meeting or simulated ledger.

```sh
THREE_DIR=../space-bar-webgl/node_modules/three CHROMIUM_PATH=/usr/bin/chromium PYTHONPATH=.:tests python tests/analysis_office_browser.py
```

This optional Playwright check uses local fixtures and software WebGL.
It covers lazy loading, six votes and the reviewed conclusion, label
bounds, camera changes, a lost and restored graphics context, stale
market data, recovery, and a browser without WebGL 2.

### Checking each venue's chart against its own paper ledger

**시세 검증** and the issued report show a separate comparison for
each current venue. The server checks the common suffix of up to 200
completed candles for exact timestamp, open, high, low, close and
volume equality. OKX requires a current aligned comparison. An expired
or failed observation cannot establish agreement. The response exposes
the counts of direct observations, reconstructed bars and warm-up bars
in `observations[venue].chart_check`. A difference counts once per bar.
Only the first affected ledger close and field names accompany the
count. The raw ledger window stays private.

**별도 조회** means a separate public request to the same venue.
**원장 시세 재사용** uses the ledger itself and cannot independently
corroborate those prices. Short histories and legacy Bybit receipts
without a market clock can be compared but cannot supply the chart.
A missing check is inconclusive. A match can include reconstructed
candles, so it does not certify uninterrupted collection, journal
agreement or trading performance. The display never changes the
forecast, the simulated book or the chart's admission checks.

### Comparing the chart with the paper forecast journal

When the public Bybit chart and its local forecast journal are both
current, the workspace compares all 55 timestamped OHLCV rows and
the complete AI discussion, including training identity, votes, peer
reviews and final decision. The observer uses only the exact latest
index from its existing journal replay. A previous vote cannot fill a
missing slot, even when the inputs and votes look identical.

- The home and meeting views show the journal issuance time separately
  from the chart server check. **일치** requires matching evidence.
  **불일치** can reflect a different training history or data window.
  Neither result measures predictive accuracy or changes the paper book.
- A verified journal ending one or more bars earlier shows a waiting
  message while the observed bar is current. Stale or failed checks
  cannot establish agreement. CSV, OKX and an unconfigured journal
  cannot supply the Bybit comparison.
- The response sets `observations.bybit.chart_review` to `MATCHED` or
  `DIFFERENT` only for a comparable ballot. The private digest stays
  server-side. The frozen report includes the comparison at issue time
  alongside the forecast timing. Personal meeting snapshots retain
  only the chart evidence. Later journal updates do not change their ID.
