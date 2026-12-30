"""Historical BTC direction checks, scoped to the asking round."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re

from agents.analysis_desk_evidence import NAMES
from agents.analysis_team import Agent
from agents.analysis_team_roles import ROLES


_NUMBER = r"[1-9][0-9]{0,8}"
_ROLE = "|".join(ROLES)
# This is a REVIEW number. A new round or an audit on the same candle
# must never stand in for the requested finished committee.
_REVIEW_TARGET = (
    rf"(?:지난|이전|과거)?15(?:인|명)(?:(?:회의|검토)(?:번호)?"
    rf"(?:#({_NUMBER})번?|({_NUMBER})번)|({_NUMBER})번(?:회의|검토))"
    rf"(?:에서|의|때|당시)?({_ROLE})(?:이|가|의|은|는)?(?:낸|한)?"
)
_QUERY = re.compile(
    _REVIEW_TARGET +
    r"(?:가격)?(?:방향)?(?:예측|전망|판단|방향|의견)(?:이|은|는|을|의)?"
    r"(?:(?:맞았|맞혔|틀렸|적중했)(?:어|나요|니|는지|습니까)|"
    r"적중(?:여부|결과)?|결과|방향일치여부)(?:를|을)?(?:알려줘|보여줘|확인해줘|알려주세요)?"
)
_REVISION = re.compile(
    _REVIEW_TARGET +
    r"(?:(?:의견|판단|예측|방향)?(?:수정|변경)(?:이|은|의|으로)?|"
    r"(?:의견|판단|예측|방향)(?:을|를)?바꾼(?:게|것이|것은))"
    r"(?:(?:맞았|틀렸|도움이됐|나아졌)(?:어|나요|니|는지|습니까)|"
    r"효과|결과|전후(?:를)?비교(?:해줘|해주세요)?)(?:를|을)?(?:알려줘|보여줘|확인해줘|알려주세요)?"
)
REVISION_GUIDE = ("MEMORY에게 ‘당시 보관함 기준 15인 회의 #4에서 CHART 의견 변경이 맞았어?’처럼 "
                  "종료된 회의 번호와 담당자 한 명을 지정하세요.")
_REVISIONS = re.compile(
    rf"15[인명](?:({_ROLE})(?:의)?여러회의(?:에서)?(?:의견|판단)(?:수정|변경)효과"
    r"|여러회의(?:에서)?(?:의견|판단)(?:수정|변경)후반복(?:오류|실수))"
    r"(?:를|을)?(?:알려줘|알려주세요|보여줘|확인해줘)?"
)
REVISIONS_GUIDE = ("MEMORY에게 ‘당시 보관함 기준 15인 CHART의 여러 회의 의견 수정 효과를 알려줘.’처럼 "
                   "담당자 한 명을 지정하거나 ‘당시 보관함 기준 15인 여러 회의에서 의견 수정 후 반복 오류를 알려줘.’라고 질문하세요.")
_GUIDE = "15인 회의 번호와 담당자 한 명을 ‘15인 회의 #2에서 CHART 예측이 맞았어?’처럼 지정하세요."
_ABSENT = "이 회차의 기억에서 해당 번호로 종료된 15인 회의를 확인할 수 없습니다."
_ARCHIVE_ABSENT = "당시 보관함에서 해당 번호의 종료된 15인 회의를 확인할 수 없습니다."
_ARCHIVE_PREFIX = "당시보관함기준"
_SEPARATE = "BTC 가격 방향만 비교합니다. 개인 모의 매매 손익이나 비용 차감 후 수익률이 아닙니다."
_VERDICT = re.compile(
    rf"(?:지난|이전|과거)?15[인명](?:회의(?:번호)?(?:#({_NUMBER})번?|({_NUMBER})번)|({_NUMBER})번회의)"
    r"(?:의)?(?:(?:전체)?(?:결과|결론)|사후평가)(?:이|가|를|을|은|는)?"
    r"(?:맞았어|맞았나요|알려줘|보여줘|확인해줘|알려주세요)?"
)


# A 7-person submission sequence is different from a meeting ID and
# from the sequence of the subsequent price assessment.
SEVEN_TEAM = re.compile(r"(?<![#0-9])7[인명]|(?<![A-Z0-9])V26(?![A-Z0-9])", re.IGNORECASE)
_BALLOT = "|".join(NAMES)
_TARGET = rf"{_BALLOT}|누가|누구|전원|전체|모두|담당자별|분석가별|에이전트별"
_SUBMISSION = re.compile(
    rf"(?:지난|이전|과거)?(?:7[인명]|V26)제출(?:번호)?(?:#({_NUMBER})번?|({_NUMBER})번)"
    rf"(?:에서|의|때|당시)?({_TARGET})"
    r"(?:이|가|의|은|는)?(?:낸|한)?(?:가격)?(?:방향)?(?:예측|전망|판단|방향|의견)?(?:이|은|는|을|의)?"
    r"(?:(?:맞았|맞혔|틀렸|적중했)(?:어|나요|니|는지|습니까)|적중(?:여부|결과)?|결과|방향일치여부)"
    r"(?:를|을)?(?:알려줘|보여줘|확인해줘|알려주세요)?"
)
SUBMISSION_GUIDE = ("7인 제출 번호로 조회하세요. ‘7인 제출 #번호에서 QUANT 예측이 맞았어?’ 또는 "
                    "‘7인 제출 #번호에서 누가 맞았어?’처럼 질문할 수 있습니다.")


_PATTERNS = re.compile(
    rf"(?:7[인명]|V26)(?:제출)?({_BALLOT})(?:의|가|이)?같은(?:시장)?국면(?:에서)?"
    r"(?:반복(?:된|한)?(?:예측)?(?:오류|실수|오판)|예측회고)(?:를|을)?"
    r"(?:알려줘|알려주세요|보여줘|확인해줘)?"
)
PATTERN_GUIDE = ("연구 탭의 MEMORY에게 ‘당시 보관함 기준 7인 PULSE의 같은 국면 반복 오류를 알려줘’처럼 "
                 "담당자 한 명을 지정해 질문하세요.")


@dataclass(frozen=True)
class Lookup:
    kind: str
    number: int | None = None
    role: str | None = None
    archive: bool = False


def query(question, *, route=False):
    """Return None for another intent. A missing number requires clarification."""
    upper = question.strip().upper()
    text = "".join(upper.split()).rstrip("?!。？.")
    # Explicit source only. A generic question must keep the original memory
    # limits, even when a broader historical export is available.
    archive = text.startswith(_ARCHIVE_PREFIX)
    if archive:
        text = text.removeprefix(_ARCHIVE_PREFIX)
    # In a named meeting's '전체 결과', 전체 describes the result, not an
    # instruction to forward the question to every member of the organization.
    if archive or re.search(r"전체(?:결과|결론)", text):
        verdict = _VERDICT.fullmatch(text)
        if verdict and not re.search(r"\d\s+\d", upper):
            return Lookup("VERDICT", int(verdict[1] or verdict[2] or verdict[3]), archive=archive)
    if "여러회의" in text and (archive or re.search(r"수정|변경|바꾼|반복오류", text)):
        match = _REVISIONS.fullmatch(text) if archive else None
        if not match or re.search(r"\d\s+\d|[A-Z]\s+[A-Z]", upper):
            return Lookup("REVISIONS")
        return Lookup("REVISIONS", role=match[1] or "ALL", archive=True)
    if (re.search(r"수정|변경|바꾼", text)
            and (archive or (re.search(r"회의|검토", text) and re.search(r"15[인명]|#|번", text)))):
        match = _REVISION.fullmatch(text) if archive else None
        if not match or re.search(r"\d\s+\d|[A-Z]\s+[A-Z]", upper):
            return Lookup("REVISION")
        return Lookup("REVISION", int(match[1] or match[2] or match[3]), match[4], True)
    # Never switch a malformed comparison to a numbered lookup or a live
    # analysis. Without explicit archive permission, only offer guidance.
    if ((SEVEN_TEAM.search(text) or SEVEN_TEAM.search(upper))
            and (archive or "같은국면" in text or "같은시장국면" in text)
            and ("반복" in text or "예측회고" in text)):
        match = _PATTERNS.fullmatch(text) if archive else None
        role = match[1] if match and not re.search(r"\d\s+\d|[A-Z]\s+[A-Z]", upper) else None
        return Lookup("PATTERNS", role=role, archive=archive)
    if (SEVEN_TEAM.search(text)
            and ("제출" in text or ("회의" in text and re.search(r"#|[0-9]번|예측|맞았|적중|지난|어제|결과", text)))
            and (re.search(_TARGET, text) or re.search(r"[A-Z]", text.replace("V26", ""))
                 or re.search(r"예측|전망|방향|적중|담당자|분석가|에이전트|맞혔|틀렸", text))):
        # Keep the original desk shortcut for a meeting without an explicit
        # submission. A legacy desk cannot answer with today's analysis.
        if route and not archive and "제출" not in text and "15인" not in text and "15명" not in text:
            return None
        match = _SUBMISSION.fullmatch(text)
        if not match or re.search(r"\d\s+\d|[A-Z]\s+[A-Z]", upper):
            return Lookup("SUBMIT")
        return Lookup("SUBMIT", int(match[1] or match[2]), match[3] if match[3] in NAMES else "ALL", archive)
    if not archive:
        if (not re.search(r"회의|검토", text) or not re.search(r"15[인명]|#|번|지난|이전|과거|어제", text)
                or not re.search(r"예측|전망|방향|적중|맞았|맞혔|틀렸|판단결과|의견결과", text)):
            return None
        if not re.search(_ROLE, text) and not ("15인" in text and re.search(r"예측|적중", text)):
            return None
        if "15인" not in text and "15명" not in text and re.search(r"(?<![#\d])7[인명]|V26", text):
            return None
    match = _QUERY.fullmatch(text)
    if not match or re.search(r"\d\s+\d|[A-Z]\s+[A-Z]", upper):
        return Lookup("REVIEW")
    return Lookup("REVIEW", int(match[1] or match[2] or match[3]), match[4], archive)


@dataclass(frozen=True, repr=False)
class History:
    """Bind reads to the selected round in the authenticated owner's journal."""
    events: list
    round_seq: int

    def retained_review(self, original, number, *, archive=False):
        """An exact retained REVIEW audit can identify an evicted final verdict.

        Revalidate the authenticated prefix before joining. Never infer an
        omitted vote from another assessment in the same batch or candle.
        """
        from agents.analysis_committee_archive import _read_recall
        from agents.analysis_review_memory import _LIMIT

        try:
            seq = self.round_seq
            if type(seq) is not int or seq < 1:
                raise ValueError()
            selected = self.events[seq-1]
            if selected["data"] is not original or selected["seq"] != seq:
                raise ValueError()
            if type(number) is not int or not 0 < number < seq:
                return None, None, False
            doc, _, audits, _ = _read_recall(self.events[:seq], selected["created_ms"], seq)
            recovered = not archive and number not in doc["included"]
            if recovered and (number not in doc["assessed"] or doc["memory_count"] != _LIMIT):
                return None, None, False
            item = next((r for r in doc["archive"]["items"] if r["seq"] == number), None)
            if item is None:
                return None, None, False
            if recovered:
                first = original["frame"]["inputs"]["memory"][0]
                boundary = first.get("finished_ms", first["created_ms"]), first.get("finish_seq", first["seq"])
                if item["assessment"] is None or (item["finished_ms"], item["finish_seq"]) >= boundary:
                    return None, None, False
            # Older frames can contain a review without its assessment.
            # Never add the latter to an ordinary memory answer.
            score = audits.get(number) if archive or number in doc["assessed"] else None
            row = dict(item, kind="REVIEW", source="BYBIT", symbol="BTCUSDT", current_regime=doc["regime"])
            del row["assessment"]
            return row, score, recovered
        except (LookupError, ValueError, TypeError, StopIteration, AttributeError) as exc:
            if str(exc) == "RECALL_UNAVAILABLE":
                return None, None, False
            raise ValueError("RESEARCH_REPLAY_MISMATCH") from None

    def submission(self, original, number, role, *, archive=False):
        from agents.analysis_submission_direction import read
        return read(self.events, self.round_seq, original, number, role, archive=archive)

    def submissions(self, original, number, day):
        from agents.analysis_review_memory import _LIMIT
        from agents.analysis_submission_memory import latest, validated
        records = validated(self.events, self.round_seq, original)
        if number is None and len(records) >= _LIMIT:
            # Even a more recent, unassessed submission may have been evicted.
            # Do not substitute an older, still-remembered price assessment.
            number = latest(self.events, self.round_seq, original, day)
            if number is None:
                return [], None
        return records, number

    def revisions(self, original, role):
        from agents.analysis_committee_archive import recall_revisions

        try:
            seq = self.round_seq
            if type(seq) is not int or seq < 1:
                raise ValueError()
            selected = self.events[seq-1]
            if selected["data"] is not original or selected["seq"] != seq:
                raise ValueError()
            report = recall_revisions(self.events[:seq], selected["created_ms"], seq)
            frozen = original["frame"]
            if report["cutoff_ms"] != min(frozen["close_ms"], frozen["asof_ms"]):
                raise ValueError()
            return _effects(report, role)
        except (LookupError, ValueError, TypeError, AttributeError, OverflowError, OSError) as exc:
            if str(exc) == "RECALL_UNAVAILABLE":
                return "당시 보관함에서 이 분석에 앞선 15인 회의 기록을 확인할 수 없습니다."
            raise ValueError("RESEARCH_REPLAY_MISMATCH") from None

    def review(self, original, number, role, *, archive=False, revision=False):
        from agents.analysis_committee_archive import recall_revision

        events, round_seq = self.events, self.round_seq
        absent = _ARCHIVE_ABSENT if archive else _ABSENT
        try:
            selected = events[round_seq-1]
            if selected["data"] is not original or selected["seq"] != round_seq:
                raise ValueError()
            if number >= round_seq:
                return absent
            if archive and revision:
                item, result = recall_revision(events[:round_seq], selected["created_ms"], round_seq, number)
                return _compare(events, item, role, result) if item else absent
            item, prices, recovered = self.retained_review(original, number, archive=archive)
            if item is None:
                return absent
            score = dict(prices, audit_seq=prices["seq"]) if prices else None
            # recall validated the entire roster, the finish and the review
            # against the original or revised opinion which produced this vote.
            origin = events[item["initial_seq"]-1]["data"]
            row = next(r for r in origin["opinions"] if r["agent"] == role)
            vote = Agent(role).vote(row)
            text = _describe(item, role, row["status"], vote, score, archive=archive)
            if archive:
                if prices and vote != "WAIT":
                    text += f' 시가 {prices["open"]:.12g} → 종가 {prices["close"]:.12g} USDT.'
                return "당시 보관함 기준 · " + text
            if recovered:
                text += " 저장된 평가와 당시 보관함의 회의 원본을 대조했습니다."
            return text
        except (LookupError, ValueError, TypeError, StopIteration, AttributeError) as exc:
            if str(exc) == "RECALL_UNAVAILABLE":
                return absent
            raise ValueError("RESEARCH_REPLAY_MISMATCH") from None


def _effects(report, role):
    """Quote only the assessed final revision of each finished committee."""
    cutoff = datetime.fromtimestamp(report["cutoff_ms"] / 1000, timezone(timedelta(hours=9)))
    topic = ("여러 회의에서 의견 수정 후 반복 오류" if role == "ALL"
             else f"{role} · 여러 회의 의견 수정 효과")
    parts = [f"당시 보관함 기준 · 15인 {topic}.",
             f'{cutoff:%Y-%m-%d %H:%M} KST 이전 종료 회의 {report["meetings"]}건 중 '
             f'최종 재분석 {report["revisions"]}건, 그중 미평가 {report["unscored"]}건.']
    if not report["meetings"]:
        parts.append("당시 종료된 회의가 없습니다.")
    elif not report["revisions"]:
        parts.append("최종 검토에 연결된 재분석이 없습니다.")
    elif report["revisions"] == report["unscored"]:
        parts.append("당시 재분석의 사후 평가가 없어 비교할 수 없습니다.")
    else:
        parts.append("방향을 바꾼 경우만 담당자별로 최신순으로 살핍니다. 재분석 발표 다음 봉부터 "
                     "겹치지 않는 30분씩 직전 의견과 비교하며, 보합은 양쪽 다 불일치입니다.")
        if role == "ALL":
            parts.extend(_repeated(report["agents"]))
        else:
            parts.extend(_changes(report["agents"][role]))
    return " ".join([*parts, _SEPARATE])


def _repeated(agents):
    if not any(row["samples"] for row in agents.values()):
        return ["비교할 수 있는 방향 변경이 없습니다."]
    lines = []
    for name in ROLES:
        stats = agents[name]
        if stats["misses"] >= 2:
            misses = [s["review_seq"] for s in stats["samples"] if not s["hit"]]
            lines.append(f'{name} · 비교 {len(stats["samples"])}건 중 불일치 {stats["misses"]}건 '
                         f'(최근 불일치 회의 #{misses[0]}, #{misses[1]}).')
    if not lines:
        return ["수정 후 방향이 두 번 이상 빗나간 담당자가 없습니다."]
    lines.append("연속 오류를 뜻하지 않습니다. 담당자 간 구간이 겹칠 수 있어 합산하지 않습니다.")
    return lines


def _changes(stats):
    samples = stats["samples"]
    yield (f'제외 · 방향 예측 부족 {stats["neutral"]}건, 방향 유지 {stats["unchanged"]}건, '
           f'동일 구간 {stats["duplicates"]}건, 일부 겹침 {stats["overlaps"]}건.')
    if not samples:
        yield "비교할 수 있는 방향 변경이 없습니다."
        return
    yield (f'비교 {len(samples)}건 · 방향 일치 개선 {stats["improved"]}건, '
           f'악화 {stats["worsened"]}건, 일치 여부 동일 {stats["tied"]}건.')
    sides = {"LONG": "상승", "SHORT": "하락"}
    seen = set()
    for row in samples:
        effect = ("동일" if row["previous_hit"] == row["hit"] else
                  "개선" if row["hit"] else "악화")
        if effect in seen:
            continue
        seen.add(effect)
        yield (f'최근 {effect} · 회의 #{row["review_seq"]} · 재분석 #{row["seq"]} · '
               f'평가 #{row["audit_seq"]} · 직전 분석 #{row["prior_seq"]}의 '
               f'{sides[row["previous"]]}에서 {sides[row["direction"]]}으로 수정, '
               f'BTC {row["change_pct"]:+.6g}%.')


def _compare(events, item, role, result):
    seq = item["initial_seq"]
    origin = events[seq-1]
    title = f'당시 보관함 기준 · 15인 회의 #{item["seq"]}'
    if origin["kind"] != "REVISE":
        return f"{title} · {role}. 최종 검토에 연결된 재분석이 없습니다."
    prior = origin["data"]["previous_seq"]
    title += f' · 재분석 #{seq} · {role} · 직전 분석 #{prior}.'
    if result is None:
        return f"{title} 이 시점에는 해당 재분석의 사후 평가를 확인할 수 없습니다."
    row = next(r for r in result["rows"] if r["agent"] == role)
    old, new = row["previous_hit"], row["hit"]
    if old is None or new is None:
        reasons = {"PARTIAL": "부분 관측", "INSUFFICIENT": "자료 부족", "ERROR": "분석 오류", "OBSERVED": "관망"}
        excluded = []
        for label, index, hit in (("수정 전", prior, old), ("수정 후", seq, new)):
            if hit is None:
                opinion = next(o for o in events[index-1]["data"]["opinions"] if o["agent"] == role)
                excluded.append(label + " " + reasons[opinion["status"]])
        return (f'{title} 평가 #{result["audit_seq"]} · ' + ", ".join(excluded) +
                ". 두 방향 예측이 모두 있어야 수정 효과를 비교할 수 있습니다.")
    sides = {"LONG": "상승", "SHORT": "하락"}
    verdict = {True: "일치", False: "불일치"}
    effect = "방향 일치 여부 동일" if old == new else "방향 일치 개선" if new else "방향 일치 악화"
    opening, closing = f'{result["open"]:.12g}', f'{result["close"]:.12g}'
    if opening == closing and result["open"] != result["close"]:
        opening, closing = str(result["open"]), str(result["close"])
    return (f'{title} 평가 #{result["audit_seq"]} · 재분석 발표 다음 봉부터 같은 5분봉 6개에서 '
            f'BTC 가격이 {opening} → {closing} USDT로 '
            f'{result["change_pct"]:+.6g}% 변했습니다. '
            f'수정 전 {sides[row["previous"]]} · {verdict[old]}, 수정 후 {sides[row["direction"]]} · {verdict[new]}. '
            f'{effect}. 이 구간에서만 직전 의견을 유지한 경우와 비교했습니다. {_SEPARATE}')


def _describe(item, role, status, vote, score, *, archive=False):
    label = f'15인 회의 #{item["seq"]} · 분석 #{item["initial_seq"]} · {role}'
    if vote == "WAIT":
        reason = {"PARTIAL": "부분 관측", "INSUFFICIENT": "자료 부족", "ERROR": "분석 오류",
                  "OBSERVED": "관망"}[status]
        return f"{label} · {reason}. 방향 예측이 없어 방향 적중 여부를 판정하지 않습니다."
    side = "상승" if vote == "LONG" else "하락"
    if score is None:
        source = "당시 보관함" if archive else "이 회차의 기억"
        return f"{label} · {side} 예상. {source}에는 해당 검토의 사후 평가가 없어 적중 여부를 확인할 수 없습니다."
    change = score["change_pct"]
    hit = change > 0 if vote == "LONG" else change < 0
    verdict = "일치했습니다" if hit else "일치하지 않았습니다"
    return (f'{label} · {side} 예상. 평가 #{score["audit_seq"]} · 검토 게시 다음 봉부터 '
            f'확정 5분봉 6개에서 BTC 가격이 {change:+.6g}% 변했습니다. '
            f'예상은 해당 구간의 가격 방향과 {verdict}. {_SEPARATE}')


def respond(request, agent, data, history):
    if request.kind == "VERDICT":
        if agent != "MEMORY" or request.number is None:
            return "회의 결과는 MEMORY에게 종료된 15인 회의 번호 하나를 지정해 질문하세요."
        if request.archive and history is None:
            return _ARCHIVE_ABSENT
        from agents.analysis_team_answers import _committee
        row = next(r for r in data["opinions"] if r["agent"] == "MEMORY")
        return " ".join(_committee(data, row, f"15인회의#{request.number}", history, archive=request.archive))
    if request.kind == "REVISIONS":
        if (agent != "MEMORY" or not request.archive or request.number is not None
                or (request.role != "ALL" and request.role not in ROLES)):
            return REVISIONS_GUIDE
        if history is None:
            return "당시 보관함 기록을 확인할 수 없습니다."
        return history.revisions(data, request.role)
    if request.kind == "REVISION":
        if (agent != "MEMORY" or not request.archive or request.role not in ROLES
                or request.number is None):
            return REVISION_GUIDE
        if history is None:
            return "당시 보관함 기록을 확인할 수 없습니다."
        return history.review(data, request.number, request.role, archive=True, revision=True)
    if request.kind == "PATTERNS":
        from agents.analysis_submission_direction import patterns

        if agent != "MEMORY" or not request.archive or request.role not in NAMES:
            return PATTERN_GUIDE
        if history is None:
            return "당시 보관함 기록을 확인할 수 없습니다."
        return patterns(history.events, history.round_seq, data, request.role)
    submission = request.kind == "SUBMIT"
    if request.number is None or agent not in ("MEMORY", request.role):
        return SUBMISSION_GUIDE if submission else _GUIDE
    if history is None:
        if request.archive:
            return "당시 보관함 기록을 확인할 수 없습니다."
        return "해당 7인 제출의 개인 기록을 확인할 수 없습니다." if submission else _ABSENT
    read = history.submission if submission else history.review
    return read(data, request.number, request.role, archive=request.archive)
