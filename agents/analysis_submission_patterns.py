"""Describe one V26 analyst's non-overlapping forecasts from a verified archive.

The caller selects the authenticated, strictly earlier prefix and replays its
receipts once. No journal lookups, price reads, trading or model updates here.
"""
from agents.analysis_audit_score import _hit
from agents.analysis_audit_stats import project
from agents.analysis_desk_evidence import NAMES


_REGIMES = ("UP", "DOWN", "RANGE")


def _ballot(record, role):
    # Reuse the compact audit checks for status, market, publication, six-bar
    # interval and return. The archive has already enforced the query cutoff.
    if next(project((record,), record["recorded_ms"] + 1), None) is None:
        raise ValueError()
    rows = record["rows"]
    if (tuple(row["agent"] for row in rows) != NAMES or record["prior_seq"] is not None
            or rows[-1]["direction"] != record["decision"]
            or record["change_pct"] != 100 * (record["close"] / record["open"] - 1)):
        raise ValueError()
    vote = rows[NAMES.index(role)]
    side, status = vote["direction"], vote["status"]
    if (status not in ("COMPLETE", "ABSTAIN", "INSUFFICIENT", "ERROR")
            or side not in ("LONG", "SHORT", "WAIT")
            or (side != "WAIT" and (status != "COMPLETE" or role in ("APEX", "QUANT")))
            or vote["hit"] is not _hit(side, record["change_pct"])):
        raise ValueError()
    return vote


def summarize(scored, regime, role):
    """Newest directional publication wins, regardless of grading order or hit."""
    result = dict(same=0, other=0, neutral=0, duplicates=0, overlaps=0, samples=[])
    try:
        if regime not in _REGIMES or role not in NAMES:
            raise ValueError()
        seen, forecasts = set(), []
        for record in scored:
            if record["kind"] != "SUBMIT":
                continue
            vote = _ballot(record, role)
            if record["seq"] in seen:
                raise ValueError()
            seen.add(record["seq"])
            if record["regime"] != regime:
                result["other"] += 1
                continue
            result["same"] += 1
            if vote["direction"] == "WAIT":
                result["neutral"] += 1
                continue
            forecasts.append((record, vote))

        forecasts.sort(key=lambda pair: (pair[0]["published_ms"], pair[0]["seq"]), reverse=True)
        starts, next_start = set(), None
        for record, vote in forecasts:
            start, end = record["start_ms"], record["end_ms"]
            if start in starts:
                result["duplicates"] += 1
                continue
            starts.add(start)
            # Skip only if a candle is shared with an already selected window.
            # An excluded overlap never blocks an older adjacent forecast.
            if next_start is not None and end > next_start:
                result["overlaps"] += 1
                continue
            result["samples"].append(dict(seq=record["seq"], audit_seq=record["audit_seq"],
                                          start_ms=start, end_ms=end, direction=vote["direction"],
                                          change_pct=record["change_pct"], hit=vote["hit"]))
            next_start = start
        return result
    except (LookupError, ValueError, TypeError, AttributeError, ArithmeticError):
        raise ValueError("AUDIT_MISMATCH") from None
