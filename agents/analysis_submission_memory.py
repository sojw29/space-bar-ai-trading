"""Read-only V26 lookups in a single authenticated research round.

Only a price receipt already in this analyst's memory can identify an
evicted submission. Never attach a later price, a paper order or an outcome.
"""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone

from agents.analysis_audit_score import parse
from agents.analysis_committee_archive import _groups, _submission, recall
from agents.analysis_review_memory import _LIMIT


_KST = timezone(timedelta(hours=9))
_ERRORS = (ValueError, LookupError, TypeError, AttributeError, ArithmeticError, OSError, RecursionError)


def _require(condition):
    if not condition:
        raise ValueError("RESEARCH_REPLAY_MISMATCH")


def _scope(events, round_seq, original, *, explicit_ledger=False):
    _require(type(events) in (list, tuple) and type(round_seq) is int and 0 < round_seq <= len(events))
    event = events[round_seq-1]
    _require(event["kind"] in ("RESEARCH", "REVISE") and event["data"] is original
             and original["agent"] == "ALL")
    indexed, _ = _groups(events[:round_seq], event["created_ms"])
    # parse checks the saved frame, the 15 opinion IDs, their exact input
    # projections (including MEMORY) and the chain of any revised opinions.
    meta, _, rows, _, _ = parse(event, indexed)
    _require(meta["status"] != "INVALID")
    if meta["status"] != "ELIGIBLE" or meta["source"] != "BYBIT":
        return [], {}
    frozen = original["frame"]
    memory = frozen["inputs"].get("memory", [])
    _require(type(memory) is list and len(memory) <= _LIMIT)
    # Old frames can lack an attachment. Only a direct ledger request can
    # consult the preceding journal in that case. A worker error never qualifies.
    if not rows["MEMORY"]["verifiable"] and not (
            explicit_ledger and not memory and rows["MEMORY"]["status"] == "INSUFFICIENT"):
        return [], {}
    cutoff = min(frozen["close_ms"], frozen["asof_ms"])
    return memory, {seq: e for seq, e in indexed.items() if e["created_ms"] < cutoff}


def _read(events, round_seq, original):
    try:
        memory, prefix = _scope(events, round_seq, original)
        if not memory:
            return [], []
        # recall verifies each retained row against the journal prefix. In
        # particular it replays the actual price windows and requires the
        # entire AUDIT projection to match, not just its batch number.
        doc = recall(events[:round_seq], events[round_seq-1]["created_ms"], round_seq)
        retained = {row["seq"] for row in memory if row["kind"] == "SUBMIT"}
        first = memory[0]
        boundary = first.get("finished_ms", first["created_ms"]), first.get("finish_seq", first["seq"])
        restored, prior = [], list(prefix.values())
        for row in memory:
            if row["kind"] != "AUDIT" or row["subject_kind"] != "SUBMIT" or row["subject_seq"] in retained:
                continue
            seq = row["subject_seq"]
            _require(len(memory) == _LIMIT and (row["published_ms"], seq) < boundary)
            # Recover the same minimal row as a plain SUBMIT. An old purchase
            # or closure is not evidence carried by this price receipt.
            item = _submission({"seq": seq}, prior, doc["cutoff_ms"], {})
            _require(item["created_ms"] == row["published_ms"]
                     and all(item[k] == row[k] for k in ("symbol", "source", "decision", "close_ms")))
            restored.append(item)
        # Multiple audits may arrive out of publication order.
        restored.sort(key=lambda item: item["seq"])
        return restored, memory
    except _ERRORS:
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None


def recover(events, round_seq, original):
    """Return only evicted submissions whose own price receipt survived the cap."""
    return _read(events, round_seq, original)[0]


def validated(events, round_seq, original):
    """Return a detached read projection. Neither the saved frame nor its IDs change."""
    restored, memory = _read(events, round_seq, original)
    return restored + deepcopy(memory)


def latest(events, round_seq, original, day):
    """Guard a generic lookup after validated(). A newer pending call takes precedence."""
    try:
        _require(day is None or type(day) is date)
        memory, prefix = _scope(events, round_seq, original)
        if not memory:
            return None
        for event in reversed(prefix.values()):
            if event["kind"] != "SUBMIT":
                continue
            if day is not None and datetime.fromtimestamp(event["created_ms"] // 1000, _KST).date() != day:
                continue
            meta = parse(event, prefix)[0]
            if meta["status"] == "ARCHIVE":
                continue
            _require(meta["status"] != "INVALID" and meta["source"] == "BYBIT")
            # Never move backwards to another verdict if the actual latest
            # submission was late or predates storage of its price history.
            return meta["seq"] if meta["status"] == "ELIGIBLE" else None
        return None
    except _ERRORS:
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None
