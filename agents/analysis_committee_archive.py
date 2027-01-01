"""Read-only, text-free export of one authenticated owner's closed BTC committees.

The caller has already verified the journal chain and owner via TeamStore.
This is a report, not an importable ledger or an authorization document.
"""
from agents.analysis_audit import recorded
from agents.analysis_audit_score import parse
from agents.analysis_audit_stats import project, revision_effects
from agents.analysis_review_memory import _ACTIONS, _LIMIT, _completed, _positive, _regime, matches
from agents.analysis_team import Agent, _attach_outcome, canonical
from agents.analysis_team_review import _validated_round, review
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


_FIELDS = ("seq", "initial_seq", "finish_seq", "created_ms", "finished_ms",
           "close_ms", "regime", "decision", "shield_veto")
_ERRORS = (LookupError, ValueError, TypeError, AttributeError, ArithmeticError, OSError, RecursionError)


def _require(condition):
    if not condition:
        raise ValueError("AUDIT_MISMATCH")


def _groups(events, now):
    indexed, groups = {}, []
    last_ms = 0
    for index, event in enumerate(events, 1):
        seq, stamp, kind = event["seq"], event["created_ms"], event["kind"]
        _require(_positive(seq) and seq == index and _positive(stamp) and last_ms <= stamp <= now)
        indexed[seq] = event
        last_ms = stamp
        if kind == "RESEARCH":
            groups.append([])
        if kind in _ACTIONS:
            _require(groups)
            groups[-1].append(event)
    return indexed, groups


def _check_minutes(event, indexed):
    # Also verify discussion links and the rest of the chair summary.
    saved = event["data"]["review"]
    expected = review(indexed[event["data"]["initial_seq"]]["data"]["opinions"])
    if saved["decision"] == "HALTED" and expected["decision"] != "HALTED":
        # An account stop may supersede a meeting with no observer ledger.
        _require(type(saved["reason"]) is str and saved["reason"].strip())
        expected.update(decision="HALTED", shield_veto=True, reason=saved["reason"])
    _require(canonical(saved) == canonical(expected))


def _item(row, audit):
    item = {key: row[key] for key in _FIELDS}
    if "purposes" in row:
        item["purposes"] = list(row["purposes"])
    item["assessment"] = None
    if audit is not None:
        _require(matches(row, audit))
        item["assessment"] = dict(audit_seq=audit["seq"], recorded_ms=audit["created_ms"],
                                  start_ms=audit["start_ms"], end_ms=audit["end_ms"],
                                  change_pct=audit["change_pct"])
    return item


def _coverage(group, indexed, audits, included, latest):
    """Explain one start, even if its final round never became a completed review."""
    from agents.analysis_meeting_purposes import meeting_purposes
    from agents.analysis_team_session import _Meeting

    origin = group[0]
    finish = group[-1] if group[-1]["kind"] == "FINISH" else None
    # _completed already applied every transition of finished groups. Open
    # groups need the same checks, including whether they could be replaced.
    pending = None if finish else _Meeting(origin)
    _require(origin["data"]["agent"] == "ALL")
    meeting_purposes(origin["data"])
    current, ballot = origin, None
    for event in group[1:]:
        kind, data = event["kind"], event["data"]
        if pending:
            _require(kind == "CONSULT" or data["agent"] == "ALL")
            _require(_positive(data["close_ms"]) and
                     _positive(data["previous_seq" if kind == "REVISE" else "initial_seq"]))
            pending.apply(event)
        if kind == "REVISE":
            current, ballot = event, None
        elif kind == "REVIEW":
            ballot = event
        else:
            _require(data["asof"] == current["data"]["asof"])
    if pending and not latest:
        pending.check("research")
    if not ballot:
        # Parsing a review checks its entire revision chain. Without one,
        # verify the final frame directly, including its original opinions.
        _require(parse(current, indexed)[0]["status"] != "INVALID")

    if not finish:
        state = "ACTIVE" if latest else "REPLACED"
    elif not ballot:
        state = "UNREVIEWED"
    elif included:
        state = "INCLUDED"
    elif ballot["data"]["source"] == "CSV":
        state = "ARCHIVE"
    else:
        _require(ballot["created_ms"] >= ballot["data"]["close_ms"] + INTERVAL_MS)
        state = "LATE"

    def receipt(target):
        if not target:
            return None
        item = audits.get(target["seq"])
        if item is None:
            return None
        # recorded() replayed the audit. Never borrow a sibling's receipt.
        _require(item["subject_kind"] == target["kind"] and item["published_ms"] == target["created_ms"]
                 and item["close_ms"] == target["data"]["close_ms"])
        return item["seq"]

    return dict(seq=origin["seq"], round_seq=current["seq"], review_seq=ballot and ballot["seq"],
                finish_seq=finish and finish["seq"], state=state,
                round_audit_seq=receipt(current), review_audit_seq=receipt(ballot))


def _archive(events, now, *, coverage=None):
    try:
        _require(type(events) in (list, tuple) and _positive(now))
        indexed, groups = _groups(events, now)
        # Both compact validators expect an exclusive upper bound. Include
        # records written in this very millisecond, even in atomic batches.
        cutoff = now + 1
        scored = recorded(events)
        audits = {r["subject_seq"]: r for r in project(scored, cutoff)}
        _require(len(audits) == len(scored))
        items, reviews = [], {}
        for group in reversed(groups):
            row = _completed(group, indexed, cutoff)
            checked = row["seq"] if row else None
            if coverage is not None:
                detail = _coverage(group, indexed, audits, row is not None, group is groups[-1])
                coverage.append(detail)
                # _completed parsed the final ballot of any finished group,
                # even when CSV or lateness excluded it from the archive.
                if detail["finish_seq"]:
                    checked = detail["review_seq"]
            if row is not None or coverage is not None:
                for event in group:
                    if event["kind"] == "REVIEW":
                        # _completed checks the final ballot. A revision must
                        # not conceal a broken earlier vote in the same meeting.
                        if event["seq"] != checked:
                            _require(parse(event, indexed)[0]["status"] != "INVALID")
                        _check_minutes(event, indexed)
            if row is not None:
                items.append(_item(row, audits.get(row["seq"])))
                reviews[row["seq"]] = row
        result = dict(format="SPACE_BAR_COMMITTEE_V1", asof_ms=now, total=len(groups), items=items)
        return result, reviews, audits, scored
    except _ERRORS:
        raise ValueError("AUDIT_MISMATCH") from None


def archive(events, now):
    """Export all verified current Bybit reviews as of now (inclusive UTC ms)."""
    return _archive(events, now)[0]


def archive_with_coverage(events, now):
    """Opt-in owner report. The V1 archive and its exclusions remain unchanged."""
    coverage = []
    return _archive(events, now, coverage=coverage)[0], coverage


def _details(events, doc, audits):
    """Use the exact event prefix and verified receipts that produced doc."""
    details = []
    for item in doc["items"]:
        # A revision can replace the first ballot. Keep final roster order.
        origin = events[item["initial_seq"]-1]["data"]
        rows = _validated_round(origin["opinions"])
        opinions = [dict(agent=name, status=row["status"], direction=Agent(name).vote(row))
                    for name, row in rows.items()]
        # Never substitute a sibling's price assessment on the same candle.
        audit = audits.get(item["seq"])
        details.append(dict(seq=item["seq"], opening=audit["open"] if audit else None,
                            closing=audit["close"] if audit else None, opinions=opinions))
    return details


def library(events, now):
    """One text-free snapshot for local reading. No raw journal or account identifiers."""
    try:
        doc, _, audits, _ = _archive(events, now)
        return dict(format="SPACE_BAR_LIBRARY_V1", source="BYBIT", symbol="BTCUSDT",
                    interval_ms=INTERVAL_MS, paper_only=True, orders_enabled=False,
                    used_for_book=False, archive=doc, details=_details(events, doc, audits))
    except _ERRORS:
        raise ValueError("AUDIT_MISMATCH") from None


def _submission(row, prefix, cutoff, entries):
    """Match optional paper context without adding fields to pre-upgrade memories."""
    event = prefix[row["seq"]-1]
    data = event["data"]
    decision = data["rows"]["COMMANDER"]["decision"]
    _require(event["kind"] == "SUBMIT" and data["symbol"] == "BTCUSDT" and data["source"] == "BYBIT"
             and _positive(data["close_ms"]) and data["close_ms"] <= event["created_ms"]
             and decision in ("LONG", "SHORT", "WAIT"))
    expected = dict(kind="SUBMIT", seq=event["seq"], created_ms=event["created_ms"],
                    symbol="BTCUSDT", source="BYBIT", close_ms=data["close_ms"], decision=decision)
    if "entry_order" in row:
        expected["entry_order"] = entries[event["seq"]]
    if "outcome" in row:
        seq = row["outcome"]["sync_seq"]
        _require(_positive(seq) and data["status"] == "CURRENT" and prefix[seq-1]["kind"] == "PAPER_SYNC")
        _attach_outcome(prefix[seq-1], {event["seq"]: expected}, cutoff)
        if "flat_before_cost" in row:
            from agents.analysis_entry_memory import flat_before_cost
            _require("entry_order" in expected and flat_before_cost(expected["outcome"]))
            expected["flat_before_cost"] = True
    return expected


def _membership(memory, prefix, cutoff, regime, reviews, audits, scored):
    _require(type(memory) is list and len(memory) <= _LIMIT)
    entries = {}
    if any("entry_order" in row for row in memory):
        from agents.analysis_trade_review import _entry_receipts
        # _archive just verified these price receipts against this strict prefix.
        # Replay the orders and their risk checks for every request.
        entries = _entry_receipts(prefix, cutoff, scored=scored)
    included, assessed = set(), set()
    last = (0, 0, 0)
    for row in memory:
        _require(type(row) is dict and _positive(row["seq"]))
        if row["kind"] == "REVIEW":
            expected = dict(reviews[row["seq"]], current_regime=regime)
            included.add(row["seq"])
        elif row["kind"] == "AUDIT":
            expected = audits[row["subject_seq"]]
            if expected["subject_kind"] == "REVIEW":
                assessed.add(expected["subject_seq"])
        else:
            _require(row["kind"] == "SUBMIT")
            expected = _submission(row, prefix, cutoff, entries)
        _require(canonical(row) == canonical(expected))
        # attach() orders completed reviews at their finish, not their vote.
        key = (row.get("finished_ms", row["created_ms"]), row.get("finish_seq", row["seq"]),
               row.get("subject_seq", 0))
        _require(last < key)
        last = key
    # A later audit can survive the 100-row cap after the review itself has
    # fallen out. Keep the two memberships independent. _item has verified
    # that each audit belongs to that exact review, not a same-close sibling.
    return ([seq for seq in reviews if seq in included],
            [seq for seq in reviews if seq in assessed])


def _recall(events, now, round_seq):
    _require(type(events) in (list, tuple) and _positive(now))
    if not _positive(round_seq) or round_seq > len(events):
        return None
    event = events[round_seq-1]
    if event["kind"] not in ("RESEARCH", "REVISE"):
        return None
    indexed, groups = _groups(events[:round_seq], now)
    meta, bars, _, _, _ = parse(event, indexed)
    _require(meta["status"] != "INVALID" and event["data"]["agent"] == "ALL")
    if meta["status"] != "ELIGIBLE" or meta["source"] != "BYBIT":
        return None
    if event["kind"] == "REVISE":
        # An open meeting is absent from the archive. Check the preceding
        # ballot and the revision transition independently of its later finish.
        from agents.analysis_team_session import _Meeting
        state = _Meeting(groups[-1][0])
        for link in groups[-1][1:]:
            state.apply(link)
            if link["kind"] == "REVIEW":
                _require(parse(link, indexed)[0]["status"] != "INVALID")
                _check_minutes(link, indexed)
    frozen = event["data"]["frame"]
    cutoff = min(frozen["close_ms"], frozen["asof_ms"])
    prefix = [e for e in events[:round_seq-1] if e["created_ms"] < cutoff]
    result, reviews, audits, scored = _archive(prefix, cutoff-1)
    regime = _regime(bars)
    memory = frozen["inputs"].get("memory", [])
    included, assessed = _membership(memory, prefix, cutoff, regime, reviews, audits, scored)
    doc = dict(format="SPACE_BAR_RECALL_V1", asof_ms=now, round_seq=round_seq,
               cutoff_ms=cutoff, regime=regime, memory_count=len(memory),
               included=included, assessed=assessed, archive=result)
    return doc, prefix, audits, scored


def _read_recall(events, now, round_seq):
    """All projections share the same validated, strictly earlier journal prefix."""
    try:
        result = _recall(events, now, round_seq)
    except _ERRORS:
        raise ValueError("AUDIT_MISMATCH") from None
    if result is None:
        raise ValueError("RECALL_UNAVAILABLE")
    return result


def recall(events, now, round_seq):
    """Reconstruct what was available before a saved round's cutoff, not its later results."""
    return _read_recall(events, now, round_seq)[0]


def recall_library(events, now, round_seq):
    """Read earlier final ballots and only prices verified before the selected cutoff."""
    doc, prefix, audits, _ = _read_recall(events, now, round_seq)
    try:
        return dict(recall=doc, details=_details(prefix, doc["archive"], audits))
    except _ERRORS:
        raise ValueError("AUDIT_MISMATCH") from None


def recall_patterns(events, now, round_seq, role):
    """Only the server sees the individual ballots from this single verified replay."""
    from agents.analysis_submission_patterns import summarize

    doc, _, _, scored = _read_recall(events, now, round_seq)
    return doc["cutoff_ms"], doc["regime"], summarize(scored, doc["regime"], role)


def recall_submission(events, now, round_seq, number):
    """Server-only. Resolve an exact V26 publication, not a same-close sibling."""
    _, prefix, audits, _ = _read_recall(events, now, round_seq)
    if not _positive(number) or number > len(prefix):
        return None, None
    event = prefix[number-1]
    if event["kind"] != "SUBMIT":
        return None, None
    # The direction reader checks eligibility and recomputes all seven
    # analyst rows via parse() before displaying this publication.
    return event, audits.get(number)


def recall_review(events, now, round_seq, number):
    """Server-only. Resolve a completed final review and the prices of its own audit."""
    doc, _, audits, _ = _read_recall(events, now, round_seq)
    if _positive(number):
        for item in doc["archive"]["items"]:
            if item["seq"] == number:
                return item, audits.get(number)
    return None, None


def recall_revision(events, now, round_seq, number):
    """Only the final review names the revision. Only its REVISE audit scores both votes."""
    doc, prefix, _, scored = _read_recall(events, now, round_seq)
    if not _positive(number):
        return None, None
    item = next((r for r in doc["archive"]["items"] if r["seq"] == number), None)
    if item is None:
        return None, None
    origin = prefix[item["initial_seq"]-1]
    if origin["kind"] != "REVISE":
        return item, None
    return item, _revision_score(item, origin, {r["seq"]: r for r in scored})


def _revision_score(item, origin, scores):
    # _completed has validated the revision chain. recorded() replayed each
    # scored ballot. An ungraded revision cannot borrow a same-bar receipt.
    record = scores.get(origin["seq"])
    if record is not None:
        _require(record["kind"] == "REVISE" and record["prior_seq"] == origin["data"]["previous_seq"]
                 and record["close_ms"] == item["close_ms"] and record["published_ms"] == origin["created_ms"])
    return record


def recall_revisions(events, now, round_seq):
    """Rebuild the asking round's archive once, then index only final reviewed revisions."""
    doc, prefix, _, scored = _read_recall(events, now, round_seq)
    items = doc["archive"]["items"]
    scores = {r["seq"]: r for r in scored}
    assessed, unscored = [], 0
    for item in items:
        origin = prefix[item["initial_seq"]-1]
        if origin["kind"] == "REVISE":
            score = _revision_score(item, origin, scores)
            if score is None:
                unscored += 1
            else:
                assessed.append((item["seq"], score))
    return dict(cutoff_ms=doc["cutoff_ms"], meetings=len(items), revisions=len(assessed)+unscored,
                unscored=unscored, agents=revision_effects(assessed))
