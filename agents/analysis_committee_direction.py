"""A single historical BTC direction check, scoped to the asking round."""
import re

from agents.analysis_team import Agent
from agents.analysis_team_roles import ROLES


_NUMBER = r"[1-9][0-9]{0,8}"
_ROLE = "|".join(ROLES)
# This is a REVIEW number. A new round or an audit on the same candle
# must never stand in for the requested finished committee.
_QUERY = re.compile(
    rf"(?:지난|이전|과거)?15(?:인|명)(?:(?:회의|검토)(?:번호)?"
    rf"(?:#({_NUMBER})번?|({_NUMBER})번)|({_NUMBER})번(?:회의|검토))"
    rf"(?:에서|의|때|당시)?({_ROLE})(?:이|가|의|은|는)?(?:낸|한)?"
    r"(?:가격)?(?:방향)?(?:예측|전망|판단|방향|의견)(?:이|은|는|을|의)?"
    r"(?:(?:맞았|맞혔|틀렸|적중했)(?:어|나요|니|는지|습니까)|"
    r"적중(?:여부|결과)?|결과|방향일치여부)(?:를|을)?(?:알려줘|보여줘|확인해줘|알려주세요)?"
)
_GUIDE = "15인 회의 번호와 담당자 한 명을 ‘15인 회의 #2에서 CHART 예측이 맞았어?’처럼 지정하세요."
_ABSENT = "이 회차의 기억에서 해당 번호로 종료된 15인 회의를 확인할 수 없습니다."
_SEPARATE = "BTC 가격 방향만 비교합니다. 개인 모의 매매 손익이나 비용 차감 후 수익률이 아닙니다."


def query(question):
    """None for another intent, () for an ambiguous or malformed direction lookup."""
    upper = question.strip().upper()
    text = "".join(upper.split()).rstrip("?!。？.")
    if (not re.search(r"회의|검토", text) or not re.search(r"15[인명]|#|번|지난|이전|과거|어제", text)
            or not re.search(r"예측|전망|방향|적중|맞았|맞혔|틀렸|판단결과|의견결과", text)):
        return None
    if not re.search(_ROLE, text) and not ("15인" in text and re.search(r"예측|적중", text)):
        return None
    if "15인" not in text and "15명" not in text and re.search(r"(?<![#\d])7[인명]|V26", text):
        return None
    match = _QUERY.fullmatch(text)
    if not match or re.search(r"\d\s+\d|[A-Z]\s+[A-Z]", upper):
        return ()
    return int(match[1] or match[2] or match[3]), match[4]


def reader(events, round_seq):
    """Bind to the owner's verified journal, never to a client timestamp or ballot."""
    def read(original, number, role):
        from agents.analysis_committee_archive import recall

        try:
            selected = events[round_seq-1]
            if selected["data"] is not original or selected["seq"] != round_seq:
                raise ValueError()
            if number >= round_seq:
                return _ABSENT
            doc = recall(events[:round_seq], selected["created_ms"], round_seq)
            if number not in doc["included"]:
                return _ABSENT
            item = next(r for r in doc["archive"]["items"] if r["seq"] == number)
            # recall validated the entire roster, the finish and the review
            # against the original or revised opinion which produced this vote.
            origin = events[item["initial_seq"]-1]["data"]
            row = next(r for r in origin["opinions"] if r["agent"] == role)
            vote = Agent(role).vote(row)
            score = item["assessment"] if number in doc["assessed"] else None
            return _describe(item, role, row["status"], vote, score)
        except (LookupError, ValueError, TypeError, StopIteration, AttributeError) as exc:
            if str(exc) == "RECALL_UNAVAILABLE":
                return _ABSENT
            raise ValueError("RESEARCH_REPLAY_MISMATCH") from None
    return read


def _describe(item, role, status, vote, score):
    label = f'15인 회의 #{item["seq"]} · 분석 #{item["initial_seq"]} · {role}'
    if vote == "WAIT":
        reason = {"PARTIAL": "부분 관측", "INSUFFICIENT": "자료 부족", "ERROR": "분석 오류",
                  "OBSERVED": "관망"}[status]
        return f"{label} · {reason}. 방향 예측이 없어 방향 적중 여부를 판정하지 않습니다."
    side = "상승" if vote == "LONG" else "하락"
    if score is None:
        return f"{label} · {side} 예상. 이 회차의 기억에는 해당 검토의 사후 평가가 없어 적중 여부를 확인할 수 없습니다."
    change = score["change_pct"]
    hit = change > 0 if vote == "LONG" else change < 0
    verdict = "일치했습니다" if hit else "일치하지 않았습니다"
    return (f'{label} · {side} 예상. 평가 #{score["audit_seq"]} · 검토 게시 다음 봉부터 '
            f'확정 5분봉 6개에서 BTC 가격이 {change:+.6g}% 변했습니다. '
            f'예상은 해당 구간의 가격 방향과 {verdict}. {_SEPARATE}')


def respond(request, agent, data, read):
    if not request or agent not in ("MEMORY", request[1]):
        return _GUIDE
    if read is None:
        return _ABSENT
    return read(data, *request)
