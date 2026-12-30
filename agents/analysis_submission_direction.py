"""Read a specific V26 ballot at the cutoff of an authenticated research round."""
from agents.analysis_audit_score import _hit, parse
from agents.analysis_desk_evidence import NAMES


_ABSENT = "이 회차의 기억에서 해당 7인 제출을 확인할 수 없습니다."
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


def read(events, round_seq, original, number, role):
    """Resolve the submission and its own remembered score, never a same-close sibling."""
    from agents.analysis_submission_memory import validated

    if type(number) is not int or number < 1 or role not in (*NAMES, "ALL"):
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    memory = validated(events, round_seq, original)
    subject = next((r for r in memory if r["kind"] == "SUBMIT" and r["seq"] == number), None)
    if subject is None:
        return _ABSENT
    # The frozen memory contains only the chair's verdict. Verify all original
    # rows against the submitted candles before naming any individual analyst.
    event = events[number-1]
    meta, _, rows, _, _ = parse(event, {number: event})
    if meta["status"] == "INVALID":
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    if meta["status"] != "ELIGIBLE":
        return _ABSENT
    receipt = next((r for r in memory if r["kind"] == "AUDIT" and r["subject_kind"] == "SUBMIT"
                    and r["subject_seq"] == number), None)
    if receipt is None:
        title = f"7인 제출 #{number} · 이 회차의 기억에 해당 제출의 사후 평가가 없어 적중 여부를 확인할 수 없습니다."
    else:
        title = (f'7인 제출 #{number} · 평가 #{receipt["seq"]} · 발표 다음 봉부터 확정 5분봉 6개에서 '
                 f'BTC 가격이 {receipt["change_pct"]:+.6g}% 변했습니다.')
        # validated() has replayed this exact receipt inside the selected
        # round. Cite only the later quote source of this particular subject.
        records = events[receipt["seq"]-1]["data"]["records"]
        source = next(r for r in records if r["seq"] == number).get("quote_submission_seq")
        if source is not None:
            title += f" 후속 7인 제출 #{source}에 저장된 시세로 확인했습니다."
    names = NAMES if role == "ALL" else (role,)
    if subject not in original["frame"]["inputs"]["memory"]:
        title += " 저장된 평가와 당시 보관함의 원본 제출을 대조했습니다."
    lines = [_describe(name, rows[name], receipt) for name in names]
    return " ".join([title, *lines, "개인 모의 매매 손익과 비용은 모의 원장에서 별도로 확인하세요."])
