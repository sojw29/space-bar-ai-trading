"""Read-only, text-free export of one authenticated owner's closed BTC committees.

The caller has already verified the journal chain and owner via TeamStore.
This is a report, not an importable ledger or an authorization document.
"""
from agents.analysis_audit import recorded
from agents.analysis_audit_score import parse
from agents.analysis_audit_stats import project
from agents.analysis_review_memory import _ACTIONS, _completed, _positive, matches
from agents.analysis_team import canonical
from agents.analysis_team_review import review


_FIELDS = ("seq", "initial_seq", "finish_seq", "created_ms", "finished_ms",
           "close_ms", "regime", "decision", "shield_veto")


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
    item["assessment"] = None
    if audit is not None:
        _require(matches(row, audit))
        item["assessment"] = dict(audit_seq=audit["seq"], recorded_ms=audit["created_ms"],
                                  start_ms=audit["start_ms"], end_ms=audit["end_ms"],
                                  change_pct=audit["change_pct"])
    return item


def archive(events, now):
    """Export all verified current Bybit reviews as of now (inclusive UTC ms)."""
    try:
        _require(type(events) in (list, tuple) and _positive(now))
        indexed, groups = _groups(events, now)
        # Both compact validators expect an exclusive upper bound. Include
        # records written in this very millisecond, even in atomic batches.
        cutoff = now + 1
        scored = recorded(events)
        audits = {r["subject_seq"]: r for r in project(scored, cutoff)}
        _require(len(audits) == len(scored))
        items = []
        for group in reversed(groups):
            row = _completed(group, indexed, cutoff)
            if row is not None:
                for event in group:
                    if event["kind"] == "REVIEW":
                        # _completed checks the final ballot. A revision must
                        # not conceal a broken earlier vote in the same meeting.
                        if event["seq"] != row["seq"]:
                            _require(parse(event, indexed)[0]["status"] != "INVALID")
                        _check_minutes(event, indexed)
                items.append(_item(row, audits.get(row["seq"])))
        return dict(format="SPACE_BAR_COMMITTEE_V1", asof_ms=now, total=len(groups), items=items)
    except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError, IndexError, OSError, RecursionError):
        raise ValueError("AUDIT_MISMATCH") from None
