"""Read V26 evidence at the cutoff of an authenticated research round."""
from datetime import datetime, timedelta, timezone

from agents.analysis_audit_score import _hit, parse
from agents.analysis_desk_evidence import NAMES


_ABSENT = "이 회차의 기억에서 해당 7인 제출을 확인할 수 없습니다."
_ARCHIVE_ABSENT = "당시 보관함에서 해당 7인 제출을 확인할 수 없습니다."
_SKIPPED = {"ABSTAIN": "판단 보류", "INSUFFICIENT": "자료 부족", "ERROR": "분석 오류", "COMPLETE": "관망"}


def _describe(name, row, receipt):
    label = "COMMANDER(최종 판단)" if name == "COMMANDER" else name
    # Same eligibility as score_parsed. An abstention is never a missed call.
    side = row["decision"] if row["status"] == "COMPLETE" else "WAIT"
    if side == "WAIT":
        return f'{label} · {_SKIPPED[row["status"]]} · 방향 평가 제외.'
    result = ""
    if receipt is not None:
        result = " · 방향 일치" if _hit(side, receipt["change_pct"]) else " · 방향 불일치"
    direction = "상승" if side == "LONG" else "하락"
    return f"{label} · {direction} 예상{result}."


def _selected(events, round_seq, original):
    if (type(events) not in (list, tuple) or type(round_seq) is not int
            or not 0 < round_seq <= len(events)):
        raise ValueError()
    selected = events[round_seq-1]
    if selected["data"] is not original or selected["seq"] != round_seq:
        raise ValueError()
    return selected


def _archived(events, round_seq, original, number):
    """An explicit lookup is bound to the same authenticated, published round."""
    from agents.analysis_audit_stats import valid_memory
    from agents.analysis_committee_archive import recall_submission

    try:
        selected = _selected(events, round_seq, original)
        if number >= round_seq:
            return None, None
        event, receipt = recall_submission(events[:round_seq], selected["created_ms"], round_seq, number)
        if event is None:
            return None, None
        frame = original["frame"]
        cutoff = min(frame["close_ms"], frame["asof_ms"])
        if (event["kind"] != "SUBMIT" or event["seq"] != number or event["created_ms"] >= cutoff
                or receipt is not None and (
                    not valid_memory(receipt, cutoff) or receipt["subject_kind"] != "SUBMIT"
                    or receipt["subject_seq"] != number or receipt["seq"] >= round_seq
                    or receipt["published_ms"] != event["created_ms"]
                    or receipt["close_ms"] != event["data"]["close_ms"]
                    or receipt["decision"] != event["data"]["rows"]["COMMANDER"]["decision"])):
            raise ValueError()
        return event, receipt
    except (ValueError, LookupError, TypeError, AttributeError, ArithmeticError) as exc:
        if str(exc) == "RECALL_UNAVAILABLE":
            return None, None
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None


def read(events, round_seq, original, number, role, *, archive=False):
    """Use only the requested evidence scope, never a same-close sibling."""
    if type(number) is not int or number < 1 or role not in (*NAMES, "ALL") or type(archive) is not bool:
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    if archive:
        event, receipt = _archived(events, round_seq, original, number)
        if event is None:
            return _ARCHIVE_ABSENT
    else:
        from agents.analysis_submission_memory import validated

        memory = validated(events, round_seq, original)
        subject = next((r for r in memory if r["kind"] == "SUBMIT" and r["seq"] == number), None)
        if subject is None:
            return _ABSENT
        event = events[number-1]
        receipt = next((r for r in memory if r["kind"] == "AUDIT" and r["subject_kind"] == "SUBMIT"
                        and r["subject_seq"] == number), None)
    # A publication can have no assessment yet. Always replay the original
    # ballot before naming individual analysts, in either evidence scope.
    meta, _, rows, _, _ = parse(event, {number: event})
    if meta["status"] == "INVALID":
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    if meta["status"] != "ELIGIBLE" or meta["source"] != "BYBIT":
        return _ARCHIVE_ABSENT if archive else _ABSENT
    if receipt is None:
        scope = "" if archive else "이 회차의 기억에 "
        title = f"7인 제출 #{number} · {scope}해당 제출의 사후 평가가 없어 적중 여부를 확인할 수 없습니다."
    else:
        title = (f'7인 제출 #{number} · 평가 #{receipt["seq"]} · 발표 다음 봉부터 확정 5분봉 6개에서 '
                 f'BTC 가격이 {receipt["change_pct"]:+.6g}% 변했습니다.')
        if archive:
            title += f' 시가 {receipt["open"]:.12g} → 종가 {receipt["close"]:.12g} USDT.'
        # Both paths replay this exact receipt inside the selected
        # round. Cite only the later quote source of this particular subject.
        records = events[receipt["seq"]-1]["data"]["records"]
        source = next(r for r in records if r["seq"] == number).get("quote_submission_seq")
        if source is not None:
            title += f" 후속 7인 제출 #{source}에 저장된 시세로 확인했습니다."
    names = NAMES if role == "ALL" else (role,)
    if archive:
        title = "당시 보관함 기준 · " + title
    elif subject not in original["frame"]["inputs"]["memory"]:
        title += " 저장된 평가와 당시 보관함의 원본 제출을 대조했습니다."
    lines = [_describe(name, rows[name], receipt) for name in names]
    return " ".join([title, *lines, "개인 모의 매매 손익과 비용은 모의 원장에서 별도로 확인하세요."])


def _citation(sample):
    return (f'제출 #{sample["seq"]} · 평가 #{sample["audit_seq"]} '
            f'({sample["change_pct"]:+.6g}%)')


def _summary(role, cutoff, regime, result):
    at = datetime.fromtimestamp(cutoff // 1000, timezone(timedelta(hours=9)))
    state = {"UP": "상승장", "DOWN": "하락장", "RANGE": "횡보장"}[regime]
    samples = result["samples"]
    hits = [r for r in samples if r["hit"]]
    lines = [
        f'당시 보관함 기준 · 7인 {role} · {state} · {at:%Y-%m-%d %H:%M} KST 이전.',
        'BTCUSDT 5분봉의 종가와 20·50봉 이동평균 순서로 국면을 구분합니다.',
        f'같은 국면 평가 {result["same"]}건 중 비교 {len(samples)}건. '
        f'제외한 평가 · 무방향 {result["neutral"]}건, 동일 구간 {result["duplicates"]}건, '
        f'겹친 구간 {result["overlaps"]}건, 다른 국면 {result["other"]}건.',
    ]
    if not samples:
        lines.append("비교할 방향 예측이 없습니다. 다음 연구 회차에서 평가가 쌓인 뒤 다시 확인하세요.")
    else:
        lines.append(f'최근 제출부터 겹치지 않는 30분 구간을 골랐습니다. '
                     f'방향 일치 {len(hits)}건, 불일치 {len(samples)-len(hits)}건.')
        for side, label in (("LONG", "상승"), ("SHORT", "하락")):
            calls = [r for r in samples if r["direction"] == side]
            if not calls:
                continue
            misses = [r for r in calls if not r["hit"]]
            lines.append(f'{label} 예상 {len(calls)}건 중 불일치 {len(misses)}건.')
            if len(misses) >= 2:
                lines.append(f'{label} 예상 반복 불일치 최근 두 건 · ' + ', '.join(map(_citation, misses[:2])) + '.')
            elif misses:
                lines.append(f'단일 불일치 · {_citation(misses[0])}.')
        if hits:
            lines.append('최근 일치 사례 · ' + _citation(hits[0]) + '.')
        lines.append('같은 방향의 불일치가 두 번 이상이면 반복으로 표시합니다. 연속 실패나 원인을 단정할 수 없습니다.')
    lines.append('발표 다음 6개 확정봉의 가격 방향만 비교하며 모의 손익과 판단 가중치는 변경하지 않습니다.')
    return " ".join(lines)


def patterns(events, round_seq, original, role):
    """Question-only retrospective. Never extend a saved meeting's original memory."""
    from agents.analysis_committee_archive import recall_patterns

    try:
        selected = _selected(events, round_seq, original)
        result = recall_patterns(events, selected["created_ms"], round_seq, role)
        return _summary(role, *result)
    except (ValueError, LookupError, TypeError, AttributeError, ArithmeticError, OSError) as exc:
        if str(exc) == "RECALL_UNAVAILABLE":
            return "당시 보관함에서 확인할 수 없습니다. 제때 기록된 Bybit 연구 회차를 선택하세요."
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None
