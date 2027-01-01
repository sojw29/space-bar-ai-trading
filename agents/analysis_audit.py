"""Private forward observations, kept separate from orders and their P&L.

Only the server selects the window and prices. Keep the skipped bar for
continuity and six full subsequent candles to reproduce each measurement.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import re

from agents.analysis_audit_score import parse, score_parsed
from agents.analysis_audit_stats import statistics
from agents.analysis_desk_evidence import NAMES, discussion
from agents.analysis_sources import chart_conflict
from agents.analysis_team import _ms, _paper, canonical, identity
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I, validate_candles
from agents.paper_room import LOOKBACK


_SUBJECTS = ("SUBMIT", "RESEARCH", "REVISE", "REVIEW")
_BATCH = 24
_FINAL_LIMIT = 1000  # At most one subject per ordinary journal entry.
_ERRORS = (ValueError, TypeError, LookupError, ArithmeticError, AttributeError, OSError)


def _time(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


def _check(condition):
    if not condition:
        raise ValueError("AUDIT_MISMATCH")


def _merge(prices, bars):
    for bar in bars:
        _check(prices.setdefault(bar["timestamp_ms"], bar) == bar)


def _observe(prices, bars):
    """Keep a disagreement local to its timestamp. Never choose a winner."""
    for bar in bars:
        stamp = bar["timestamp_ms"]
        if prices.setdefault(stamp, bar) != bar:
            prices[stamp] = None


def _pin_orders(events, prices):
    """An amended fill cannot be committed through a different ballot.

    Pin only the publication bar and the six measured bars of each order.
    A later sale is independent and never has to wait for an assessment.
    """
    start, signals = None, {}
    for event in events:
        if event["kind"] == "SUBMIT":
            signals[event["seq"]] = event["data"]
        elif event["kind"] == "PAPER_BUY":
            buy = event["data"]
            _check(type(buy["submission"]) is int)
            signal = signals[buy["submission"]]
            start = signal["close_ms"]
            _check(signal["source"] == "BYBIT" and start == buy["close_ms"]
                   and signal.get("audit_bars", buy["bars"]) == buy["bars"])
            _observe(prices, buy["bars"])
        elif start is not None and event["kind"] == "PAPER_SYNC":
            _observe(prices, (bar for bar in event["data"]["bars"]
                              if start <= bar["timestamp_ms"] < start + 7*I))


@dataclass(frozen=True)
class AuditPlan:
    receipt: dict
    missing: int
    conflicts: int
    remaining: int

    def counts(self):
        return dict(scored=len(self.receipt["records"]), missing=self.missing,
                    conflicts=self.conflicts, remaining=self.remaining)


class AuditConflict(ValueError):
    """Recoverable quote conflict only. No receipt was written."""
    def __init__(self, missing, conflicts):
        super().__init__("AUDIT_MISMATCH")
        self.counts = dict(scored=0, missing=missing, conflicts=conflicts, remaining=0)


def _can_recover(report, close, stamp):
    """Use the same observer checks as the original research snapshot."""
    try:
        return "ledger" in _paper(report, close, stamp)
    except _ERRORS:
        # A missing optional ledger must not prevent direct chart scores.
        return False


def _quote_id(data):
    # The journal authenticates the event. This ID also binds the observer
    # match at submission to its precise price series and original ballot.
    return identity(dict(version=1, observer="MATCHED", meeting_id=data.get("meeting_id"),
                         **{key: data[key] for key in ("symbol", "source", "status", "close_ms",
                                                      "asof", "rows", "audit_bars")}))


def submission_quote(data, report):
    """Only mark a fresh, independently matched chart when the server stores it.

    A missing observer never prevents publishing. Do not infer this marker
    from a later check of a legacy submission or accept it from a client.
    """
    try:
        asof = _ms(data["asof"])
        close, stamp, bars = validated_market(report, asof)
        if (data["status"] == "CURRENT" and data["source"] == "BYBIT" and data["symbol"] == "BTCUSDT"
                and data["close_ms"] == close and asof == stamp
                and data["audit_bars"] == bars[-LOOKBACK:] and _can_recover(report, close, stamp)):
            return _quote_id(data)
    except _ERRORS:
        pass
    return None


def _agrees(prices, bars):
    return all(prices.get(bar["timestamp_ms"], bar) == bar for bar in bars)


def _quote_window(event, subject, cutoff, prices):
    """Read one later verified SUBMIT. Its own evaluation never supplies prices."""
    # The caller already ran parse, including replay of all seven analysts.
    data = event["data"]
    if (event["kind"] != "SUBMIT" or event["seq"] <= subject["seq"]
            or not subject["end_ms"] <= event["created_ms"] <= cutoff
            or "audit_quote_id" not in data):
        return None
    window = _window(data["audit_bars"], subject["close_ms"])
    # A disputed submission cannot serve as a witness for another ballot,
    # even when its disputed candle is outside the seven measured bars.
    if not window or not _agrees(prices, data["audit_bars"]):
        return None
    return window if data["audit_quote_id"] == _quote_id(data) else None


def _window(bars, close):
    offset = (close - bars[0]["timestamp_ms"]) // I
    if offset < 1 or offset+7 > len(bars):
        return None
    # Include the signal's last closed bar as a common boundary.
    return bars[offset-1:offset+7]


def _witness_window(event, subject, cutoff):
    """One authenticated, later research frame, never a splice of unrelated bars.

    Call only after parse() verifies this frame. A frozen observer ledger is
    attached only for a contemporaneous matched chart. Its balances and the
    later opinions play no part in scoring the earlier decision.
    """
    if (event["kind"] not in ("RESEARCH", "REVISE") or event["seq"] <= subject["seq"]
            or not subject["end_ms"] <= event["created_ms"] <= cutoff):
        return None
    inputs = event["data"]["frame"]["inputs"]
    bars = inputs["bars"]
    if "ledger" not in inputs or inputs["ledger"]["close"] != bars[-1]["close"]:
        return None
    return _window(bars, subject["close_ms"])


@dataclass(frozen=True)
class _Prices:
    """A verified, first-hand receipt. Never carries a ballot or a hit."""
    audit: int
    subject: int
    published: int
    recorded: int
    close: int
    _window: tuple

    @property
    def window(self):
        # A staged result must not share mutable price rows with the journal.
        return [dict(bar) for bar in self._window]

    def available(self, meta, cutoff):
        return (self.subject < meta["seq"] < self.audit and self.close == meta["close_ms"]
                and self.published <= meta["published_ms"] < meta["start_ms"] == self.close + I
                and meta["end_ms"] == self.close + 7*I <= self.recorded <= cutoff)


def _digest(outcome, origin, boundary, bars):
    # Preserve earlier digests. Bind recovered prices, including volume and
    # the publication candle, to this assessment and its exact source.
    value = {**outcome, **origin}
    if "reused_audit_seq" in origin:
        value["reused_window"] = [boundary, *bars]
    if "paper_sync_seq" in origin:
        value["paper_window"] = [boundary, *bars]
    if "quote_submission_seq" in origin:
        value["submission_window"] = [boundary, *bars]
    return identity(value)


def _paper_sources(events, records):
    """Replay once, only through the last cited sync in this journal prefix."""
    end = 0
    for entry in records:
        if "paper_sync_seq" in entry:
            seq = entry["paper_sync_seq"]
            _check(type(seq) is int and 0 < seq <= len(events))
            end = max(end, seq)
    if not end:
        return {}
    from agents.analysis_trade_review import paper_windows

    _check(events[end-1]["kind"] == "PAPER_SYNC")
    return paper_windows(events[:end], events[end-1]["created_ms"])


def valid_prefix(value):
    if type(value) is not dict:
        return False
    final = value.get("final") is True
    fields = {"count", "token", "final"} if final else {"count", "token"}
    low, high = 1, _BATCH if final else _BATCH-1
    if final and value.get("all") is True:
        fields.add("all")
        low, high = _BATCH+1, _FINAL_LIMIT
    return (value.keys() == fields and type(value["count"]) is int and low <= value["count"] <= high
            and type(value["token"]) is str and re.fullmatch("[0-9a-f]{64}", value["token"]) is not None)


def final_receipt(data):
    offer = data.get("prefix")
    return type(offer) is dict and offer.get("final") is True


def _prefix_offer(head, data, *, final=False):
    # Bind the confirmation to these exact prices, sources and outcomes. A
    # refresh within the same closed candle can change only the report time.
    marker = {"final": True} if final else {}
    if final and len(data["records"]) > _BATCH:
        marker["all"] = True
    token = identity(dict(head=head, close_ms=data["close_ms"], records=data["records"], **marker))
    return dict(count=len(data["records"]), token=token, **marker)


def _check_prefix(event, by_seq):
    data = event["data"]
    previous = by_seq[event["seq"]-1]
    final = final_receipt(data)
    if final:
        _check(previous["kind"] == "RISK_STOP" and previous["data"] == {})
    _check(valid_prefix(data["prefix"])
           and data["prefix"] == _prefix_offer(previous["digest"], data, final=final))


def _valid_size(data):
    records = data["records"]
    if type(records) is not list or not records:
        return False
    # Full marker, count, digest and preceding stop are checked in _check_prefix.
    return len(records) <= _BATCH or (len(records) <= _FINAL_LIMIT and final_receipt(data))


def _receipt(event, by_seq, prices, results, roots, paper=None):
    data, stamp = event["data"], event["created_ms"]
    _check(type(stamp) is int and type(event["seq"]) is int
           and data.keys() - {"prefix"} == {"version", "source", "symbol", "close_ms", "asof_ms", "records"}
           and type(data["version"]) is int and data["version"] == 1
           and data["source"] == "BYBIT" and data["symbol"] == "BTCUSDT"
           and type(data["close_ms"]) is int and type(data["asof_ms"]) is int
           and data["close_ms"] % I == 0
           and data["close_ms"] <= data["asof_ms"] <= stamp < data["close_ms"] + I
           and _valid_size(data))
    if "prefix" in data:
        _check_prefix(event, by_seq)
    cutoff = _time(data["asof_ms"])
    checked = set()
    for entry in data["records"]:
        seq, bars = entry["seq"], entry["bars"]
        origin = {}
        if "witness_seq" in entry or "quote_submission_seq" in entry:
            field = "witness_seq" if "witness_seq" in entry else "quote_submission_seq"
            witness = entry[field]
            _check(type(witness) is int and type(seq) is int and seq < witness < event["seq"]
                   and entry["bridged"] == 0)
            origin[field] = witness
        elif "reused_audit_seq" in entry:
            receipt, subject = entry["reused_audit_seq"], entry["reused_subject_seq"]
            _check(type(receipt) is int and type(subject) is int and type(seq) is int
                   and 0 < subject < seq < receipt < event["seq"] and entry["bridged"] == 0)
            origin.update(reused_audit_seq=receipt, reused_subject_seq=subject)
        elif "paper_sync_seq" in entry:
            buy, sync = entry["paper_buy_seq"], entry["paper_sync_seq"]
            _check(type(seq) is int and type(buy) is int and type(sync) is int
                   and 0 < seq < buy < sync < event["seq"] and entry["bridged"] == 0
                   and by_seq[seq]["kind"] == "SUBMIT"
                   and by_seq[sync]["created_ms"] <= data["asof_ms"])
            origin.update(paper_buy_seq=buy, paper_sync_seq=sync)
            _check(paper is not None and paper.get(seq) == dict(origin, bars=bars))
        _check(entry.keys() == {"seq", "bars", "digest", "bridged", "indirect", *origin}
               and type(seq) is int and 0 < seq < event["seq"] and seq not in results
               and type(entry["bridged"]) is int and type(entry["indirect"]) is int
               and 0 <= entry["indirect"] <= entry["bridged"] and len(bars) == 7)
        validate_candles(bars, now=cutoff, min_bars=7)
        parsed = parse(by_seq[seq], by_seq)
        _check(parsed[0]["status"] == "ELIGIBLE")
        if "witness_seq" in origin or "quote_submission_seq" in origin:
            frame = by_seq[witness]
            _check(type(frame["seq"]) is int and frame["seq"] == witness)
            if witness not in checked:
                _check(parse(frame, by_seq)[0]["status"] == "ELIGIBLE")
                checked.add(witness)
            window = (_quote_window(frame, parsed[0], data["asof_ms"], prices)
                      if "quote_submission_seq" in origin else _witness_window(frame, parsed[0], data["asof_ms"]))
            _check(window == [parsed[1][-1], *bars])
        elif "reused_audit_seq" in origin:
            root = roots[receipt, subject]
            _check(root.available(parsed[0], data["asof_ms"]) and root.window == [parsed[1][-1], *bars])
        _merge(prices, parsed[1])
        _merge(prices, bars)
        outcome = score_parsed(parsed, bars[1:], now=cutoff)
        # Bind recovery provenance to the calculation. Legacy/direct receipts
        # retain their exact digest, but a saved-frame link cannot be stripped.
        _check(outcome["end_ms"] <= data["close_ms"]
               and _digest(outcome, origin, parsed[1][-1], bars) == entry["digest"])
        if not origin:
            roots[event["seq"], seq] = _Prices(event["seq"], seq, outcome["published_ms"], stamp,
                                               outcome["close_ms"], (parsed[1][-1], *bars))
        results[seq] = dict(outcome, audit_seq=event["seq"], recorded_ms=stamp,
                            bridged=entry["bridged"], indirect=entry["indirect"], **origin)


def _verified(events, *, before=None, roots=None):
    by_seq, prices, results = {}, {}, {}
    paper = None
    if roots is None:
        roots = {}
    if not isinstance(events, (list, tuple)):
        events = list(events)
    for event in events:
        if before is not None and type(event.get("created_ms")) is int and event["created_ms"] >= before:
            raise ValueError("AUDIT_STALE")
        by_seq[event["seq"]] = event
        if event["kind"] == "AUDIT":
            try:
                if final_receipt(event["data"]):
                    _check(event is events[-1])
                    # Rebuild the entire outstanding set on replay as well.
                    # An immature subject cannot be omitted from a sealed book.
                    _check(_covers_all(by_seq, results, event["data"]))
                if paper is None and any("paper_sync_seq" in r for r in event["data"]["records"]):
                    paper = _paper_sources(events, (r for e in events if e["kind"] == "AUDIT"
                                                     for r in e["data"]["records"]))
                _receipt(event, by_seq, prices, results, roots, paper)
            except _ERRORS:
                raise ValueError("AUDIT_MISMATCH") from None
    return by_seq, prices, results


def recorded(events):
    """Recheck persisted evidence and calculation before using results as memory."""
    return list(_verified(events)[2].values())


def _project(by_seq, graded, now, *, complete):
    total, pending, items = 0, 0, []
    for seq, event in reversed(by_seq.items()):
        if event["kind"] not in _SUBJECTS:
            continue
        total += 1
        item = graded.get(seq) or parse(event, by_seq)[0]
        if item["status"] == "ELIGIBLE":
            pending += 1
            item["status"] = "READY" if item["end_ms"] <= now else "PENDING"
        if complete or len(items) < 30:
            items.append(item)
    return dict(items=items, total=total, scored=len(graded), pending=pending,
                statistics=statistics(graded.values()), paper_only=True, orders_enabled=False, used_for_book=False)


def _snapshot(events, now):
    """Check the entire journal against one inclusive read timestamp."""
    _check(type(now) is int and 0 < now < 2**53 and type(events) in (list, tuple))
    last = 0
    for seq, event in enumerate(events, 1):
        stamp = event["created_ms"]
        _check(type(event["seq"]) is int and event["seq"] == seq and type(stamp) is int
               and 0 < stamp <= now and last <= stamp)
        last = stamp
    return _verified(events)


def _summary(events, now, *, complete):
    # Both views count every saved score, even outside the latest 30 items.
    try:
        by_seq, _, graded = _snapshot(events, now)
        return _project(by_seq, graded, now, complete=complete)
    except _ERRORS:
        raise ValueError("AUDIT_MISMATCH") from None


def summary(events, now):
    return _summary(events, now, complete=False)


def audit_history(events, now):
    """Project every subject from a verified owner snapshot, without fetching prices."""
    return dict(asof_ms=now, audit=_summary(events, now, complete=True))


def submission_anchors(events, history):
    """Bind a later original to this verified, owner-scoped audit page.

    Keep the order of the audit, including when two submissions have the same
    prices and publication time. No candles, forecasts or grades are added to
    the unscored rows. The full transcript is checked again when it is opened.
    """
    anchors = []
    for item in history["audit"]["items"]:
        if (item["kind"] != "SUBMIT" or item["source"] != "BYBIT"
                or item["status"] not in ("PENDING", "READY", "SCORED")):
            continue
        seq = item["seq"]
        rows = events[seq-1]["data"]["rows"]
        # Row strings keep the server's exact floating-point representation.
        # A positional encoding also binds the full challenge and reply text.
        values = [seq, item["close_ms"], item["published_ms"]]
        values.extend(canonical(rows[name]) for name in NAMES)
        values.extend([line["agent"], line["target"], line["text"]] for line in discussion(rows))
        anchors.append(dict(seq=seq, digest=identity(values)))
    return anchors


def submission_evidence(events, now, seq, *, ungraded=False):
    """Open an authenticated original, even if its later prices are not yet available."""
    try:
        _check(type(seq) is int and 0 < seq <= len(events) and events[seq-1]["kind"] == "SUBMIT")
        by_seq, _, graded = _snapshot(events, now)
        data = by_seq[seq]["data"]
        _check(type(ungraded) is bool and ungraded == (seq not in graded))
        if ungraded:
            # Recompute from the original pinned bars only. A CSV, late
            # submission, failed replay or unpinned legacy row cannot qualify.
            meta = parse(by_seq[seq], by_seq)[0]
            _check(meta["source"] == "BYBIT" and meta["status"] == "ELIGIBLE")
        else:
            meta = graded[seq]
            _check(meta["kind"] == "SUBMIT" and meta["source"] == "BYBIT" and meta["status"] == "SCORED")
        # Preserve the exact UTF-8 input to each reference across JSON clients
        # that would otherwise reformat floating-point values.
        fields = {"agent", "task", "decision", "status", "metrics", "result", "evidence",
                  "counter", "risk", "invalid_if"}
        rows = {}
        if not ungraded:
            for name, vote in zip(NAMES, meta["rows"], strict=True):
                _check(vote["agent"] == name and identity(data["rows"][name]) == vote["reference"])
        for name in NAMES:
            row = data["rows"][name]
            _check(row.keys() == fields)
            rows[name] = canonical(row)
        # A row digest does not authenticate the transcript. Only return the
        # fixed-format debate if it exactly matches what was recorded.
        lines = discussion(data["rows"])
        _check(lines == data["discussion"])
        return dict(seq=seq, audit_seq=None if ungraded else meta["audit_seq"], asof_ms=now,
                    close_ms=meta["close_ms"], published_ms=meta["published_ms"], rows=rows, discussion=lines)
    except _ERRORS:
        raise ValueError("AUDIT_MISMATCH") from None


def validated_market(report, now):
    try:
        market = report["market"]
        close, stamp, bars = market["close_ms"], _ms(report["asof"]), market["bars"]
        if (report["status"] != "CURRENT" or report["source"] != "BYBIT" or report["symbol"] != "BTCUSDT"
                or report["paper_only"] is not True or report["orders_enabled"] is not False
                or report.get("live_trading_approved", False) is not False
                or type(close) is not int or not close <= stamp <= now < close+I
                or len(bars) > 200 or bars[-1]["timestamp_ms"]+I != close):
            raise ValueError()
        validate_candles(bars, now=_time(stamp), min_bars=LOOKBACK)
    except _ERRORS:
        raise ValueError("AUDIT_STALE") from None
    _check(not chart_conflict(report.get("observations", {})))
    return close, stamp, bars


def _join(prior, chart, history):
    """Use a reconciled local observer bridge for gaps. The caller checks prices."""
    start = prior[-1]["timestamp_ms"] + I
    gap = chart[0]["timestamp_ms"] - start
    bridge, indirect = [], 0
    if gap > 0:
        resolved = history(prior, chart) if history else None
        if resolved is None:
            return None
        bridge, indirect = resolved
        _check(type(indirect) is int and 0 <= indirect <= len(bridge)
               and len(bridge)*I == gap and bridge[0]["timestamp_ms"] == start)
        validate_candles(bridge, now=_time(chart[0]["timestamp_ms"]), min_bars=1)
    offset = max(0, -gap // I)
    return (bridge[:7] + chart[offset:offset+7])[:7], len(bridge), indirect


def _due(by_seq, done, close, *, prices=None, frames=None, quotes=None):
    """Yield validated, mature subjects in journal order, without looking up prices."""
    for seq, event in by_seq.items():
        if event["kind"] not in _SUBJECTS:
            continue
        if seq not in done:
            parsed = parse(event, by_seq)
            meta = parsed[0]
            if meta["status"] != "ELIGIBLE":
                continue
        # _verified already checked every scored subject, including frames
        # graded in an earlier batch while an older gap was still open.
        if frames is not None and event["kind"] in ("RESEARCH", "REVISE"):
            frames.append(event)
        if quotes is not None and event["kind"] == "SUBMIT" and "audit_quote_id" in event["data"]:
            quotes.append(event)
        if seq in done:
            continue
        if prices is not None:
            # A newer opinion may already have seen a bar an older score
            # is about to pin. Do not wait until that opinion can be scored.
            _observe(prices, parsed[1])
        if meta["end_ms"] <= close:
            yield parsed


def has_due(events, close):
    """Recheck all stored scores, including any manual audit in this same slot."""
    if type(close) is not int or not 0 < close < 2**53 or close % I:
        raise ValueError("AUDIT_STALE")
    by_seq, _, done = _verified(events, before=close+I)
    return next(_due(by_seq, done, close), None) is not None


@dataclass
class _Preview:
    page: int
    scores: list = field(default_factory=list)
    items: list = field(default_factory=list)


def valid_preview_page(page, expected):
    # Even if every journal event were eligible, it must take at least
    # 24 earlier subjects to have a second page. Never accept subject IDs.
    return type(page) is int and type(expected) is int and 0 < page * _BATCH < expected


def _batch(events, report, now, history, reconcile, audit_bridge, *, preview=None, can_save=None,
           all_pending=False):
    """Keep damaged receipts fatal and quarantine only ambiguous observations.

    Index every published input before selecting up to 24 scores for the
    receipt. A later subject can supply a conflicting pinned candle. When
    storage is full, a requested slice of the queue uses the same index and
    checks. Only an explicit final review can span all pages in a single receipt.
    """
    close, stamp, chart = validated_market(report, now)
    roots = {}
    by_seq, prices, done = _verified(events, before=now+1, roots=roots)
    records, checks = [], []
    receipt = dict(version=1, source="BYBIT", symbol="BTCUSDT", close_ms=close, asof_ms=stamp, records=records)
    queued = 0
    try:
        _observe(prices, chart)
        _pin_orders(by_seq.values(), prices)
        frames = [] if ((history is None or reconcile is not None)
                        and _can_recover(report, close, stamp)) else None
        # A chart-only observer must have matched at the report cutoff, and
        # must still agree when the exact prices are checked for this batch.
        bridge = audit_bridge if frames is not None and reconcile is not None and audit_bridge else history
        quotes = [] if frames is not None else None
        due = list(_due(by_seq, done, close, prices=prices, frames=frames, quotes=quotes))
        selected = {}
        matches = {}

        def eligible_source(event, bars):
            # A price outside the target window may disqualify a whole
            # source. Only reconcile a source with the observer once.
            # SUBMIT has already passed the pinned-price check in _quote_window.
            seq = event["seq"]
            if seq not in matches:
                matches[seq] = ((event["kind"] == "SUBMIT" or _agrees(prices, bars))
                                and (reconcile is None or reconcile(close, bars) is True))
            return matches[seq]

        recovered = {}
        disputed = set()
        saved = {}
        paper = None
        bought = {e["data"]["submission"] for e in by_seq.values() if e["kind"] == "PAPER_BUY"}
        for root in roots.values():
            saved.setdefault(root.close, []).append(root)
        for parsed in due:
            meta, prior = parsed[:2]
            item = dict(seq=meta["seq"], state="QUEUED")
            checks.append(item)
            beyond = not all_pending and len(records) == _BATCH
            if beyond:
                # Always leave the first batch and its queue untouched. A
                # blocked owner can inspect one additional slice per read.
                queued += 1
                if not preview or not (preview.page-1)*_BATCH < queued <= preview.page*_BATCH:
                    continue
                if not preview.items and (can_save is None or can_save(receipt)):
                    preview = None
                    continue
                item = dict(seq=meta["seq"])
                preview.items.append(item)
            if any(prices[bar["timestamp_ms"]] is None for bar in prior):
                item["state"] = "CONFLICT"
                continue
            joined = _join(prior, chart, bridge)
            origin = {}
            if joined is None and frames is not None:
                start = meta["close_ms"]
                if start not in recovered:
                    recovered[start] = None
                    for frame in frames:
                        window = _witness_window(frame, meta, stamp)
                        if not window:
                            continue
                        if not eligible_source(frame, frame["data"]["frame"]["inputs"]["bars"]):
                            disputed.add(start)
                            continue
                        recovered[start] = (frame["seq"], window)
                        break
                if recovered[start]:
                    witness, window = recovered[start]
                    origin["witness_seq"] = witness
                else:
                    root = next((r for r in saved.get(start, ()) if r.available(meta, stamp)), None)
                    if root:
                        window = root.window
                        origin.update(reused_audit_seq=root.audit, reused_subject_seq=root.subject)
                if origin:
                    if window[0] != prior[-1]:
                        item["state"] = "CONFLICT"
                        continue
                    joined = window[1:], 0, 0
                elif meta["kind"] == "SUBMIT" and meta["seq"] in bought:
                    # Do not stitch partial fills, interpolate or borrow another
                    # submission's prices, even if its publication time matches.
                    if paper is None:
                        from agents.analysis_trade_review import paper_windows

                        try:
                            paper = paper_windows(list(by_seq.values()), now)
                        except ValueError:
                            paper = False
                    if paper is False:
                        item["state"] = "CONFLICT"
                        continue
                    source = paper.get(meta["seq"])
                    if source and by_seq[source["paper_sync_seq"]]["created_ms"] <= stamp:
                        origin.update(paper_buy_seq=source["paper_buy_seq"], paper_sync_seq=source["paper_sync_seq"])
                        joined = source["bars"], 0, 0
                # Last resort only. Preserve every existing price source's
                # precedence and never work around a detected conflict.
                if joined is None:
                    for quote in quotes:
                        # An ineligible quote cannot fill a missing candle.
                        # Attribute its chart conflict to its own submission.
                        window = _quote_window(quote, meta, stamp, prices)
                        if not window:
                            continue
                        if not eligible_source(quote, quote["data"]["audit_bars"]):
                            disputed.add(start)
                            continue
                        origin["quote_submission_seq"] = quote["seq"]
                        joined = window[1:], 0, 0
                        break
                    if joined is None and start in disputed:
                        item["state"] = "CONFLICT"
                        continue
            if joined is None:
                # A missing bridge can also mean its overlap with the
                # published bars failed. Do not advise waiting for a gap
                # to fill if the original boundary is already disputed.
                mismatch = frames is not None and reconcile is not None and reconcile(close, prior) is not True
                item["state"] = "CONFLICT" if mismatch else "GAP"
                continue
            bars, bridged, indirect = joined
            # A recent chart may start exactly one candle after the decision.
            # Check its pinned boundary too, even without a bridge or witness.
            # If the optional observer is absent, a direct chart still suffices.
            if (not _agrees(prices, bars)
                    or (frames is not None and reconcile is not None
                        and reconcile(close, prior + bars) is not True)):
                item["state"] = "CONFLICT"
                continue
            outcome = score_parsed(parsed, bars[1:], now=_time(stamp))
            # A bridge contradicting another bridge in this very read
            # indicates an inconsistent source, not a local amendment.
            _merge(selected, bars)
            if preview and (not preview.page or beyond):
                # A read-only check may return this projection when storage is
                # full. Never give it a receipt, a recorded time or a score ID.
                preview.scores.append({k: outcome[k] for k in ("seq", "open", "close", "change_pct", "rows")})
            # A staged receipt must not alias the current chart or another
            # subject's bars, even when they share the exact same window.
            if not beyond:
                records.append(dict(seq=meta["seq"], bars=[dict(bar) for bar in bars],
                                    digest=_digest(outcome, origin, prior[-1], bars),
                                    bridged=bridged, indirect=indirect, **origin))
            item["state"] = ("SUBMISSION" if "quote_submission_seq" in origin else
                             "PAPER" if "paper_sync_seq" in origin else
                             "REUSED" if "reused_audit_seq" in origin else
                             "WITNESS" if "witness_seq" in origin else
                             "BRIDGE" if bridged else "DIRECT")
    except _ERRORS:
        raise ValueError("AUDIT_MISMATCH") from None
    return receipt, checks


def _covers_all(indexed, graded, data):
    pending = [meta["seq"] for meta, *_ in _due(indexed, graded, 2**53)]
    return bool(pending) and pending == [r["seq"] for r in data["records"]]


def can_finalize(events, data):
    """A last receipt must not strand immature, missing or conflicting prices."""
    # These projections must finish before taking the SQLite writer lock.
    from agents.analysis_paper_session import Personal
    from agents.analysis_risk_policy import state

    if not events or events[-1]["kind"] != "RISK_STOP" or events[-1]["data"] != {}:
        return False
    book = Personal(events).book.snapshot()
    if book["quantity"] != 0 or book["pending"] is not None or not state(events)["halted"]:
        return False
    indexed = {e["seq"]: e for e in events}
    graded = {r["seq"] for e in events if e["kind"] == "AUDIT" for r in e["data"]["records"]}
    return _covers_all(indexed, graded, data)


def _fitting_prefix(events, receipt, can_save):
    """Only split a blocked batch. Never skip over a larger record to fit a later one."""
    records = receipt["records"]
    # A stopped, exhausted journal may have a separate, single-use slot.
    # Unlike a partial offer it must cover every outstanding subject.
    if events and events[-1]["kind"] == "RISK_STOP":
        candidate = dict(receipt, prefix=_prefix_offer(events[-1]["digest"], receipt, final=True))
        if can_save(candidate):
            return candidate
    low, high = 1, len(records)-1
    best = None
    while low <= high:
        count = (low+high)//2
        candidate = dict(receipt, records=records[:count])
        candidate["prefix"] = _prefix_offer(events[-1]["digest"], candidate)
        if can_save(candidate):
            best = candidate
            low = count+1
        else:
            high = count-1
    return best


def _all_final(events, report, now, history, reconcile, audit_bridge, can_save, *, preview=None):
    """Read and confirm through the same price selection and capacity preflight."""
    error = "AUDIT_FINAL_UNAVAILABLE" if preview is not None else "AUDIT_STALE"
    if (can_save is None or not events or events[-1]["kind"] != "RISK_STOP"
            or events[-1]["data"] != {}):
        raise ValueError(error)
    data, checks = _batch(events, report, now, history, reconcile, audit_bridge,
                          preview=preview, all_pending=True)
    count = len(data["records"])
    if not _BATCH < count <= _FINAL_LIMIT or count != len(checks):
        raise ValueError(error)
    data["prefix"] = _prefix_offer(events[-1]["digest"], data, final=True)
    # The authenticated snapshot must already be over capacity, flat and
    # halted. Its only remaining slot must fit every subject, including those
    # too young to have appeared in checks.
    if not can_save(data):
        raise ValueError(error)
    return data, checks


def readiness(events, report, now, history=None, *, reconcile=None, audit_bridge=None, can_save=None,
              preview=False, preview_page=0, offer_prefix=False, offer_final=False):
    """Read-only, same rules and limit as the next audit. Keep raw bars and receipts private."""
    projected = _Preview(preview_page) if preview else None
    if offer_final:
        if not preview or preview_page or offer_prefix:
            raise ValueError("DESK_REQUEST_INVALID")
        receipt, checks = _all_final(events, report, now, history, reconcile, audit_bridge,
                                     can_save, preview=projected)
        return dict(close_ms=receipt["close_ms"], asof_ms=now, items=checks,
                    save_blocked="TEAM_CAPACITY", preview=projected.scores, prefix=receipt["prefix"])
    receipt, checks = _batch(events, report, now, history, reconcile, audit_bridge,
                             preview=projected, can_save=can_save)
    result = dict(close_ms=receipt["close_ms"], asof_ms=now, items=checks)
    if receipt["records"] and can_save is not None and not can_save(receipt):
        result["save_blocked"] = "TEAM_CAPACITY"
        if projected is not None:
            if preview_page:
                if not projected.items:
                    raise ValueError("DESK_REQUEST_INVALID")
                result["page"] = dict(number=preview_page, items=projected.items)
            result["preview"] = projected.scores
            if offer_prefix and not preview_page:
                part = _fitting_prefix(events, receipt, can_save)
                if part:
                    result["prefix"] = part["prefix"]
    return result


def plan(events, report, now, history=None, *, reconcile=None, audit_bridge=None, prefix=None, can_save=None):
    if valid_prefix(prefix) and prefix.get("all") is True:
        receipt, _ = _all_final(events, report, now, history, reconcile, audit_bridge, can_save)
        if receipt["prefix"] != prefix:
            raise ValueError("AUDIT_STALE")
        return AuditPlan(receipt, 0, 0, 0)
    receipt, checks = _batch(events, report, now, history, reconcile, audit_bridge)
    states = [item["state"] for item in checks]
    missing, conflicts = states.count("GAP"), states.count("CONFLICT")
    if prefix is not None:
        part = None
        if receipt["records"] and can_save is not None and not can_save(receipt):
            part = _fitting_prefix(events, receipt, can_save)
        if not part or part["prefix"] != prefix:
            raise ValueError("AUDIT_STALE")
        remaining = states.count("QUEUED") + len(receipt["records"]) - len(part["records"])
        return AuditPlan(part, missing, conflicts, remaining)
    if not receipt["records"]:
        if conflicts:
            raise AuditConflict(missing, conflicts)
        raise ValueError("AUDIT_GAP" if missing else "AUDIT_NOT_DUE")
    return AuditPlan(receipt, missing, conflicts, states.count("QUEUED"))


def prepare(events, report, now, history=None):
    return plan(events, report, now, history).receipt


def prepare_queue(events, report, now, history=None):
    """Existing three-field API. Use plan() for separate conflict counts."""
    batch = plan(events, report, now, history)
    return batch.receipt, batch.missing, batch.remaining


def _pin_published(event, prices):
    # Reuse the authenticated inputs checked during planning, including
    # previously graded and still immature ones. A REVIEW uses the frame of
    # the original round. Never recompute old analyses under the writer lock.
    if event["kind"] not in ("SUBMIT", "RESEARCH", "REVISE"):
        return
    data = event["data"]
    if data.get("source") != "BYBIT" or event["created_ms"] >= data["close_ms"] + I:
        return
    prior = data.get("audit_bars", ()) if event["kind"] == "SUBMIT" else data["frame"]["inputs"]["bars"]
    _observe(prices, prior)


def _fixed_prices(events):
    # Index authenticated server records without recalculating any signal.
    # Committed receipts must still agree with one another unconditionally.
    prices = {}
    for event in events:
        if event["kind"] == "AUDIT":
            for entry in event["data"]["records"]:
                _merge(prices, entry["bars"])
    for event in events:
        _pin_published(event, prices)
    _pin_orders(events, prices)
    return prices


def conflicts_with_history(events, bars):
    """Do not let a new opinion permanently pin a disputed candle.

    Used before publication and new paper entry only. Never gate a stop,
    cancellation, protective sale or settlement on the audit journal.
    """
    try:
        prices = _fixed_prices(events)
        return not _agrees(prices, bars)
    except _ERRORS:
        raise ValueError("AUDIT_MISMATCH") from None


def verify_pending(events, data, stamp):
    """Recheck the new batch and only the earlier price receipts it cites."""
    try:
        _check(type(stamp) is int and 0 < stamp < 2**53)
        by_seq, done = {}, {}
        for seq, event in enumerate(events, 1):
            _check(type(event["seq"]) is int and event["seq"] == seq and event["created_ms"] <= stamp)
            by_seq[seq] = event
            if event["kind"] == "AUDIT":
                for entry in event["data"]["records"]:
                    _check(entry["seq"] not in done)
                    done[entry["seq"]] = None
        prices = _fixed_prices(by_seq.values())
        _check(_valid_size(data))
        subjects = [record["seq"] for record in data["records"]]
        _check(subjects == sorted(subjects))
        roots = {}
        for entry in data["records"]:
            # Apply full-frame checks to new links only. Retain the original
            # measurement and provenance of historical receipts on replay.
            if "witness_seq" in entry:
                frame = by_seq[entry["witness_seq"]]
                _check(_agrees(prices, frame["data"]["frame"]["inputs"]["bars"]))
            if "reused_audit_seq" not in entry:
                continue
            audit, subject = entry["reused_audit_seq"], entry["reused_subject_seq"]
            _check(type(audit) is int and type(subject) is int)
            if (audit, subject) in roots:
                continue
            earlier = by_seq[audit]
            _check(earlier["kind"] == "AUDIT")
            entries = earlier["data"]["records"]
            _check(type(entries) is list and 0 < len(entries) <= _BATCH)
            source, = (r for r in entries if r["seq"] == subject)
            _check(not {"reused_audit_seq", "witness_seq", "paper_sync_seq",
                         "quote_submission_seq"}.intersection(source))
            subset = dict(earlier, data=dict(earlier["data"], records=[source]))
            if "prefix" in subset["data"]:
                # The confirmation covers the original group, not this single citation.
                _check_prefix(earlier, by_seq)
                del subset["data"]["prefix"]
            _receipt(subset, by_seq, {}, {}, roots)
        pending = dict(seq=len(by_seq)+1, kind="AUDIT", created_ms=stamp, data=data)
        _receipt(pending, by_seq, prices, done, roots, _paper_sources(events, data["records"]))
    except _ERRORS:
        raise ValueError("AUDIT_MISMATCH") from None


@dataclass(frozen=True)
class CheckedAudit:
    """Server-only preflight bound to an authenticated owner prefix and exact receipt."""
    head: str
    receipt: str

    def __init__(self, events, data, stamp):
        # Paper replay may cover many orders. Never run it under the scheduler's
        # SQLite writer lock, which emergency controls must be able to acquire.
        verify_pending(events, data, stamp)
        if final_receipt(data):
            _check(can_finalize(events, data))
        object.__setattr__(self, "head", events[-1]["digest"])
        object.__setattr__(self, "receipt", identity(data))

    def confirm(self, events, data, stamp):
        _check(events and self.head == events[-1]["digest"] and self.receipt == identity(data))
        validate_commit(dict(data=data, created_ms=stamp))


def validate_commit(event):
    data = event["data"]
    if not data["asof_ms"] <= event["created_ms"] < data["close_ms"]+I:
        raise ValueError("AUDIT_STALE")
