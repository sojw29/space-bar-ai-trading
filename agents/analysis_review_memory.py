"""Finished private committee verdicts at the next meeting's candle cutoff.

The caller supplies one owner's authenticated, ordered journal and an already
validated market frame. No transcript, individual vote or account key becomes
an analyst input. A review does not imply a successful price prediction.
"""
from math import isfinite

from agents.analysis_meeting_purposes import PURPOSES, meeting_purposes
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I


_LIMIT = 100
_ACTIONS = {"RESEARCH", "REVISE", "REVIEW", "PAUSE", "RESUME", "CONSULT", "FINISH"}
_REGIMES = {"LONG": "UP", "SHORT": "DOWN", "WAIT": "RANGE"}
_DECISIONS = {"HALTED": "거래 중지", "RISK_LIMIT": "위험 한도 초과", "WAIT": "관망",
              "MORE_ANALYSIS": "추가 분석 필요", "INSUFFICIENT": "자료 부족"}
_NUMBERS = {"seq", "initial_seq", "finish_seq", "close_ms", "created_ms", "finished_ms"}
_FIELDS = _NUMBERS | {"kind", "source", "symbol", "regime", "current_regime", "decision", "shield_veto"}


def _positive(number):
    return type(number) is int and 0 < number < 2**53


def _valid_review(row, cutoff):
    return (row["kind"] == "REVIEW" and row["source"] == "BYBIT" and row["symbol"] == "BTCUSDT"
            and all(_positive(row[k]) for k in _NUMBERS)
            and row["initial_seq"] < row["seq"] < row["finish_seq"]
            and row["close_ms"] % I == 0
            and row["close_ms"] <= row["created_ms"] < row["close_ms"] + I
            and row["created_ms"] <= row["finished_ms"] < cutoff
            and row["regime"] in _REGIMES.values()
            and type(row["decision"]) is str and row["decision"] in _DECISIONS
            and type(row["shield_veto"]) is bool
            and (row["decision"] != "RISK_LIMIT" or row["shield_veto"])
            and (row["decision"] not in ("WAIT", "MORE_ANALYSIS") or not row["shield_veto"]))


def valid(row, cutoff):
    """Recheck the compact shape independently on replay in the MEMORY worker."""
    if type(row) is not dict:
        return False
    if "purposes" in row:
        keys = row["purposes"]
        if (type(keys) is not list or not 1 <= len(keys) <= len(PURPOSES)
                or keys != [k for k in PURPOSES if k in keys]):
            return False
    return (row.keys() - {"purposes"} == _FIELDS
            and row["current_regime"] in _REGIMES.values() and _valid_review(row, cutoff))


def matches(row, audit):
    """A six-candle result for another decision on the same bar is unrelated."""
    return (audit["subject_kind"] == "REVIEW" and audit["subject_seq"] == row["seq"]
            and audit["published_ms"] == row["created_ms"]
            and all(row[k] == audit[k] for k in ("symbol", "source", "close_ms", "decision", "regime")))


def _regime(bars):
    from agents.analysis_team_signals import _trend

    fast, slow, direction = _trend(bars)
    if not isfinite(fast) or not isfinite(slow):
        raise ValueError("INVALID_TREND")
    return _REGIMES[direction]


def _completed(group, indexed, cutoff):
    """Return the last reviewed round, distinguishing omissions from broken links.

    Ordinary research skips unusable context. An export needs to reject the
    entire request on corrupt evidence instead of returning a partial file.
    """
    from agents.analysis_audit_score import parse
    from agents.analysis_team_session import _Meeting

    if group[-1]["kind"] != "FINISH":
        if any(e["kind"] == "FINISH" for e in group):
            raise ValueError("AUDIT_MISMATCH")
        return None
    if group[0]["data"]["agent"] != "ALL":
        raise ValueError("AUDIT_MISMATCH")
    state, review = _Meeting(group[0]), None
    for event in group[1:]:
        kind, data = event["kind"], event["data"]
        if kind != "CONSULT" and data["agent"] != "ALL":
            raise ValueError("AUDIT_MISMATCH")
        if (not _positive(data["close_ms"])
                or not _positive(data["previous_seq" if kind == "REVISE" else "initial_seq"])):
            raise ValueError("AUDIT_MISMATCH")
        state.apply(event)
        if kind == "REVIEW":
            review = event
        elif kind == "REVISE":
            review = None
    finish = group[-1]
    if not state.finished or finish["data"]["asof"] != state.data["asof"]:
        raise ValueError("AUDIT_MISMATCH")
    if review is None:
        return None
    # The audit parser validates the saved frame, every original reference,
    # any revision chain, the recorded votes and the policy at review time.
    meta, bars, _, origin, _ = parse(review, indexed)
    if meta["status"] in ("ARCHIVE", "LATE"):
        return None
    if meta["status"] != "ELIGIBLE" or meta["source"] != "BYBIT" or origin != state.item["seq"]:
        raise ValueError("AUDIT_MISMATCH")
    row = dict(kind="REVIEW", seq=review["seq"], initial_seq=origin, finish_seq=finish["seq"],
               created_ms=review["created_ms"], finished_ms=finish["created_ms"],
               source=meta["source"], symbol="BTCUSDT", close_ms=meta["close_ms"],
               regime=_regime(bars), decision=meta["decision"],
               shield_veto=state.result["shield_veto"])
    purposes = meeting_purposes(group[0]["data"])
    if purposes:
        row["purposes"] = purposes
    if not _valid_review(row, cutoff):
        raise ValueError("AUDIT_MISMATCH")
    return row


def attach(frozen, events):
    """Add final reviews only. The caller seals the full frame afterwards."""
    if (frozen["status"] != "CURRENT" or frozen["source"] != "BYBIT"
            or frozen["symbol"] != "BTCUSDT"):
        return
    cutoff = min(frozen["asof_ms"], frozen["close_ms"])
    indexed, groups = {}, []
    last_seq = last_ms = 0
    for event in events:
        seq, stamp = event.get("seq"), event.get("created_ms")
        if not _positive(stamp) or stamp >= cutoff:
            break
        if not _positive(seq) or seq <= last_seq or stamp < last_ms:
            return
        last_seq, last_ms = seq, stamp
        indexed[seq] = event
        if event["kind"] == "RESEARCH":
            groups.append([])
        if groups and event["kind"] in _ACTIONS:
            groups[-1].append(event)
    if not groups:
        return
    try:
        current = _regime(frozen["inputs"]["bars"])
    except (ArithmeticError, ValueError):
        return
    reviews = []
    for group in reversed(groups):
        try:
            row = _completed(group, indexed, cutoff)
        except (KeyError, ValueError, TypeError, AttributeError, ArithmeticError):
            continue
        if row:
            reviews.append(dict(row, current_regime=current))
            if len(reviews) == _LIMIT:
                break
    if reviews:
        # Completion, not an earlier vote, makes a committee observable.
        prior = [r for r in frozen["inputs"].get("memory", ()) if r["kind"] != "REVIEW"]
        records = prior + reviews
        records.sort(key=lambda r: (r.get("finished_ms", r["created_ms"]), r.get("finish_seq", r["seq"]),
                                    r.get("subject_seq", 0)))
        frozen["inputs"]["memory"] = records[-_LIMIT:]


def describe(reviews, audits):
    """Join by the reviewed event itself, never by time or a nearby vote."""
    ordered = sorted(reviews.values(), key=lambda r: r["finish_seq"])
    latest = ordered[-1]
    current = latest["current_regime"]
    similar = [r for r in ordered if r["regime"] == current]

    def detail(row):
        item = {k: row[k] for k in ("seq", "initial_seq", "finish_seq", "close_ms", "decision",
                                    "regime", "current_regime", "shield_veto", "finished_ms")}
        audit = audits.get(row["seq"])
        item["audit_seq"] = None
        if audit and matches(row, audit):
            item["audit_seq"] = audit["seq"]
            item.update({k: audit[k] for k in ("start_ms", "end_ms", "change_pct")})
        return item

    metrics = dict(committee_count=len(ordered), similar_count=len(similar), committee_last=detail(latest))
    labels = {"UP": "상승", "DOWN": "하락", "RANGE": "횡보"}
    evidence = [f'15인 검토 {latest["seq"]}번 · 종료 기록 {latest["finish_seq"]}번 · '
                f'{labels[latest["regime"]]} 국면 · {_DECISIONS[latest["decision"]]} · '
                f'SHIELD 거부권 {"발동" if latest["shield_veto"] else "미발동"}']
    if similar:
        recent = similar[-1]
        metrics["committee_similar"] = detail(recent)
        evidence.append(f'현재와 같은 {labels[current]} 국면은 {len(similar)}건입니다. '
                        f'가장 최근 검토 {recent["seq"]}번의 결론은 {_DECISIONS[recent["decision"]]}입니다.')
    else:
        evidence.append(f'현재와 같은 {labels[current]} 국면에서 종료한 검토를 찾지 못했습니다.')
    return metrics, evidence
