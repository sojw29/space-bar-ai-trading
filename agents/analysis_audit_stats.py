"""Descriptive counts for already verified BTC rounds. No vote or weight changes."""
from math import isclose, isfinite

from agents.analysis_team_roles import ROLES
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I


_REGIMES = ("UP", "DOWN", "RANGE")
_DECISIONS = {
    "SUBMIT": ("LONG", "SHORT", "WAIT"),
    "RESEARCH": ("OPINIONS",),
    "REVISE": ("OPINIONS",),
    "REVIEW": ("WAIT", "MORE_ANALYSIS", "INSUFFICIENT", "RISK_LIMIT", "HALTED"),
}


def _window(record):
    return record["source"], record["start_ms"], record["end_ms"]


def coverage(records):
    """Each distinct window counts once. Touching endpoints share no candle."""
    windows = sorted({_window(r) for r in records})
    through, overlaps = {}, 0
    for source, start, end in windows:
        last = through.get(source, 0)
        overlaps += start < last
        through[source] = max(end, last)
    return len(windows), overlaps


def latest_disjoint(forecasts):
    """Select verified BTC windows for one role, independent of result or grading order.

    The caller first removes ineligible votes. Publication order also orders
    the windows, since all start at the next five-minute boundary.
    """
    selected, seen = [], set()
    duplicates = overlaps = 0
    for record, data in sorted(forecasts, key=lambda pair: (pair[0]["published_ms"], pair[0]["seq"]), reverse=True):
        start = record["start_ms"]
        if start in seen:
            duplicates += 1
            continue
        seen.add(start)
        # An excluded overlap never blocks an older adjacent forecast.
        if selected and record["end_ms"] > selected[-1][0]["start_ms"]:
            overlaps += 1
            continue
        selected.append((record, data))
    return selected, duplicates, overlaps


def revision_effects(assessments):
    """Compare only final changes of direction, on each REVISE's own six bars."""
    totals = {role: dict(neutral=0, unchanged=0, samples=[], improved=0, worsened=0,
                         tied=0, misses=0) for role in ROLES}
    candidates = {role: [] for role in ROLES}
    for review_seq, record in assessments:
        for vote in record["rows"]:
            role = vote["agent"]
            if vote["previous_hit"] is None or vote["hit"] is None:
                totals[role]["neutral"] += 1
            elif vote["previous"] == vote["direction"]:
                totals[role]["unchanged"] += 1
            else:
                candidates[role].append((record, (review_seq, vote)))

    for role, counts in totals.items():
        selected, counts["duplicates"], counts["overlaps"] = latest_disjoint(candidates[role])
        for record, (review_seq, vote) in selected:
            before, after = vote["previous_hit"], vote["hit"]
            # Flat BTC prices miss both directional predictions. They never
            # indicate a deterioration relative to the prior forecast.
            change = "tied" if before == after else "improved" if after else "worsened"
            counts[change] += 1
            counts["misses"] += int(not after)
            counts["samples"].append(dict(
                review_seq=review_seq, seq=record["seq"], prior_seq=record["prior_seq"],
                audit_seq=record["audit_seq"], start_ms=record["start_ms"], end_ms=record["end_ms"],
                previous=vote["previous"], direction=vote["direction"], previous_hit=before, hit=after,
                change_pct=record["change_pct"], regime=record["regime"]))
    return totals


def statistics(records):
    """First published opinion wins each agent/window, even when it abstained."""
    scored = sorted((r for r in records if r["status"] == "SCORED"), key=lambda r: r["seq"])
    agents, seen = {}, set()
    for record in scored:
        if record["kind"] == "REVIEW":
            continue  # The chair's conclusion is not another ballot.
        group = "V26" if record["kind"] == "SUBMIT" else "TEAM"
        for row in record["rows"]:
            key = group, row["agent"]
            if key not in agents:
                agents[key] = dict(group=group, agent=row["agent"], samples=0, hits=0, misses=0,
                                   abstained=0, duplicates=0, improved=0, worsened=0,
                                   regimes={k: dict(samples=0, hits=0) for k in _REGIMES})
            total = agents[key]
            sample = key, _window(record)
            if sample in seen:
                total["duplicates"] += 1
                continue
            seen.add(sample)
            hit = row["hit"]
            if row["direction"] not in ("LONG", "SHORT") or type(hit) is not bool:
                total["abstained"] += 1
                continue
            total["samples"] += 1
            total["hits" if hit else "misses"] += 1
            regime = total["regimes"][record["regime"]]
            regime["samples"] += 1
            regime["hits"] += int(hit)
            # Compare the previous direction on THIS window, never its old result.
            previous = row["previous_hit"]
            if (record["kind"] == "REVISE" and row["previous"] in ("LONG", "SHORT")
                    and type(previous) is bool and hit != previous):
                total["improved" if hit else "worsened"] += 1
    windows, overlaps = coverage(scored)
    return dict(agents=list(agents.values()), windows=windows, overlaps=overlaps)


_COPY = ("source", "close_ms", "published_ms", "decision", "regime", "start_ms", "end_ms",
         "open", "close", "change_pct")
_MEMORY = {"kind", "seq", "created_ms", "symbol", "subject_kind", "subject_seq", *_COPY}


def valid_memory(row, cutoff):
    """Recheck the compact projection on replay, even if today's clock is later."""
    if (type(row) is not dict or row.keys() != _MEMORY or row["kind"] != "AUDIT"
            or row["symbol"] != "BTCUSDT" or row["source"] != "BYBIT"
            or type(row["subject_kind"]) is not str
            or row["decision"] not in _DECISIONS.get(row["subject_kind"], ())
            or row["regime"] not in _REGIMES):
        return False
    for key in ("seq", "subject_seq", "created_ms", "close_ms", "published_ms", "start_ms", "end_ms"):
        if type(row[key]) is not int or not 0 < row[key] < 2**53:
            return False
    if (row["subject_seq"] >= row["seq"] or row["close_ms"] % I
            or row["start_ms"] != (row["published_ms"] // I + 1) * I
            or row["end_ms"] != row["start_ms"] + 6 * I
            or not row["close_ms"] <= row["published_ms"] < row["start_ms"] == row["close_ms"] + I
            or not row["end_ms"] <= row["created_ms"] < cutoff):
        return False
    try:
        return (all(type(row[k]) in (int, float) and isfinite(row[k]) for k in ("open", "close", "change_pct"))
                and min(row["open"], row["close"]) > 0 and row["change_pct"] > -100
                and isclose(row["change_pct"], 100 * (row["close"] / row["open"] - 1),
                            rel_tol=1e-12, abs_tol=1e-12))
    except OverflowError:
        return False


def project(records, cutoff):
    """Retain timing and a price comparison, never transcript, ballots or private fills."""
    for record in records:
        if record["status"] != "SCORED" or record["source"] != "BYBIT":
            continue
        row = dict(kind="AUDIT", seq=record["audit_seq"], created_ms=record["recorded_ms"],
                   symbol="BTCUSDT", subject_seq=record["seq"], subject_kind=record["kind"],
                   **{k: record[k] for k in _COPY})
        if valid_memory(row, cutoff):
            yield row
