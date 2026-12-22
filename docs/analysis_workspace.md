# Private analysis workspace

Run from the repository root with Python 3.12 and a validated BTCUSDT perpetual
five-minute CSV. Use the V244 columns in [the paper guide](paper_room.md).
Supply 2,016 to 10,000 consecutive completed bars of known origin. The CSV
format does not authenticate the market, venue or source.

```sh
python -m agents.analysis_app --history /path/to/btcusdt.csv --port 3000
```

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
  The header shows the last close. Tap a candle or focus the chart and
  press the arrow keys to inspect individual bars. The clock switches
  between KST and UTC.
* While a page is open the server coalesces market requests and skips
  repeated collection within a verified five-minute slot. It bounds
  retries to one per 30 seconds. RSS refreshes at most once per five
  minutes. Closing the app does not start a continuous recording session.
  The history label stays visible until a valid response arrives.
  A delayed feed retains its last complete view. Reload the page after
  reconnecting if the local service restarted with different history.
* A symbol mismatch, missing metadata, invalid prices, gaps, stale closes,
  overlapping revisions or a response crossing the slot boundary cannot
  replace a verified current view. A gap beyond the source window cannot
  be reconciled by this display. For evidence of continuous collection,
  use the existing supervised paper journal.
* Six V26 rule votes pass through the original deterministic risk and
  volume review. Three logistic classifiers train on the last 2,016 CSV
  bars. They can review subsequent bars only. Their views and peer
  conflicts are displayed separately. The backtest never consumes these
  views or headlines. Models can age, and historical overlap checks
  cannot validate training provenance when the windows are disjoint.
* The backtest begins flat with 10,000 USDT. It uses the existing policy,
  54 warm-up bars, next-open simulated fills and a separate double-cost
  replay. Both traces are reconciled against risk, settlement and equity
  checks. An unclosed position is marked at the final close. The CSV
  period is independent of the chart range. A cost sensitivity test does
  not establish out-of-sample performance or executable returns.
* The JSON download contains the current meeting, model evidence, headline
  context, and both sets of trade records and costs. Keep downloads private.
  The browser verifies the trial resource digest and reuses it in memory.
  Neither the service worker nor a browser database retains private reports.
  The offline page only provides a reconnect link.

## Checks

```sh
python -m unittest discover -s tests -p 'test_paper_room_workspace.py'
PYTHONPATH=.:tests CHROMIUM_PATH=/usr/bin/chromium python tests/analysis_browser.py
```

The optional Playwright check uses local fixtures, six viewport widths,
keyboard input, download readback, a simulated network outage and a
reconnect. It requires Playwright and Chromium. Test on physical Android
and iOS hardware with owner sign-in before claiming PWA support there.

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
