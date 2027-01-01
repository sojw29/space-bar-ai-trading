"""Route an owner's question to an existing read-only form or manual control.

A provider is optional and not installed by the server. Even a connected
classifier can only suggest an allowlisted research target and topic. The
adapter receives no account, transcript, market data or execution tools.
"""
import re
from typing import Protocol

from agents import analysis_committee_direction as direction, analysis_entry_memory as entries
from agents.analysis_desk_evidence import NAMES
from agents.analysis_hunter_returns import volatility_assets
from agents.analysis_meeting_purposes import invitation
from agents.analysis_paper_period import requested_period, scoped as period_scope
from agents.analysis_team_answers import (CHANNELS, TASKS, correlation_question, paper_submission, personal_fill,
                                         meeting_query, seven_query, source_question, whale_share_question)
from agents.analysis_team_context import news_asset
from agents.analysis_team_roles import ROLES


class TopicClassifier(Protocol):
    def classify(self, question: str) -> tuple[str, str] | None: ...


# Includes full sandbox recovery codes, which must not become question history.
_PRIVATE = re.compile(r"(?<![a-zA-Z0-9_-])[a-zA-Z0-9_-]{43}(?![a-zA-Z0-9_-])|"
                      r"(?i:api[ _-]?key|secret|비밀번호|복구\s*코드|authorization)\s*[:=]")
_ROLES = re.compile(r"(?<![A-Z0-9_])(" + "|".join(dict.fromkeys((*ROLES, *NAMES))) + r")(?![A-Z0-9_])")
_TEAM = (
    (("전체", "모두에게", "전원"), "ORG"), (("시장분석실", "시장팀"), "MARKET"),
    (("전략연구실", "전략팀"), "STRATEGY_DESK"), (("리스크실", "감사실"), "CONTROL"),
    (("운영실", "운영팀"), "OFFICE"),
)
_TOPICS = (
    (("EFFR", "SOFR", "연방기금", "뉴욕연은", "금리"), "NOVA"),
    (("테이커", "매수체결", "매도체결", "스프레드", "SPREAD"), "FLOW"),
    (("대형체결", "체결크기", "체결규모", "고래", "온체인", "블록집계", "BTC블록", "비트코인블록",
      "블록수수료", "블록거래건수", "블록출력액", "블록통계", "BTC네트워크"), "WHALE"),
    (("유사", "표본", "퀀트"), "QUANT"), (("뉴스", "기사", "공시"), "PULSE"),
    (("BLS", "노동통계국", "인플레이션", "미국물가"), "NOVA"),
    (("거부", "위험한도", "리스크"), "SHIELD"), (("전략", "백테스트"), "STRATEGY_DESK"),
    (("개인", "과거회의", "어제회의", "손실", "손익", "실패", "청산"), "MEMORY"),
    (("성과", "감사"), "AUDITOR"), (("업무", "보고", "브리핑", "일정"), "SECRETARY"),
    (("이동평균", "차트", "지지선", "돌파"), "CHART"), (("수급", "거래량"), "FLOW"),
    (("반대", "누락", "반박", "반론", "무효", "재계산"), "ORG"),
)
_TASKS = ((("재계산", "다시계산", "검산"), "VERIFY"), (("누락", "빠진자료"), "GAPS"),
          (("반대만", "반대의견만", "반론만", "반박만"), "COUNTER"),
          (("무효", "철회조건"), "CONDITIONS"))


def _research_request(q):
    """An explicit team and an invitation verb only preselect a form."""
    if re.search(r"\d\s+\d", q):
        return None
    text = "".join(q.split()).rstrip(".!。?？")
    coin = r"(?:비트코인|BTC(?:USDT)?)"
    group = r"(?:15인|15명|연구팀)"
    match = re.fullmatch(rf"(?:{group}{coin}?|{coin}{group})(.+?)(?:을|를)?"
                         r"(?:소집(?:해)?|열어|시작해)(?:줘|주세요)?", text)
    if match and (purpose := invitation(match[1])):
        return dict(view="RESEARCH", purpose=purpose)
    return None


def validate_text(q):
    if (type(q) is not str or not q.strip() or len(q) > 80 or not q.isprintable()
            or "<" in q or ">" in q):
        raise ValueError("DESK_QUESTION_INVALID")
    if _PRIVATE.search(q):
        raise ValueError("DESK_QUESTION_PRIVATE")


def _topic(text, groups):
    return next((key for words, key in groups if any(w in text for w in words)), None)


def _brief(agent, task):
    return dict(view="BRIEF", agent=agent, task=task)


def _order_lookup(text):
    """Only an explicit private lookup, never interpret an order instruction."""
    subject = r"(?:내|내가낸|내가요청한|개인)?(?:모의)?(?:매수|매도)?주문"
    show = r"(?:보여줘|보여주세요|확인|확인해줘|알려줘|알려주세요|설명해줘)?"
    if re.fullmatch(subject + r"(?:회고|이력|처리내역)(?:를|을)?" + show, text):
        return dict(view="ORDERS", seq=None)
    query = re.fullmatch(subject + r"(?:번호)?#?([1-9][0-9]{0,8})(?:번)?(?:은|는|이|가|의)?"
                         r"(?:(?:왜)?(?:취소|만료|거절|부분체결|체결)(?:됐어|됐나요|됐지|사유|이유)|"
                         r"상태|수수료|잔량|남은수량|체결량|체결가|체결내역|이력|회고)?(?:를|을)?" + show, text)
    if query:
        return dict(view="ORDERS", seq=int(query[1]))
    return None


def _journal_lookup(question):
    """Only navigate to a stated record or a stated report. Preserve spaces between digits."""
    question = question.rstrip(".!。?？")
    show = r"(?:을|를)?\s*(?:(?:보여|알려)\s*(?:줘|주세요)|확인(?:해\s*(?:줘|주세요))?)?"
    number = r"(?:(번호\s*#?|#)\s*)?([1-9][0-9]{0,8})\s*(번)?\s*"
    attribution = r"(?:체결\s*결과|모의\s*손익)"
    comparison = r"비교(?:해\s*(?:줘|주세요))?"
    report = rf"7인\s*제출(?:별)?\s*(?:결과\s*{comparison}|{attribution}(?:\s*{comparison})?)"
    if re.fullmatch(rf"(?:{report}|무주문\s*포함\s*7인\s*성과)" + show, question):
        return dict(view="OUTCOMES", seq=None)
    for view, subject, topic in (
        ("OUTCOMES", r"(?:7인\s*)?제출\s*", r"(?:의\s*)?" + attribution),
        ("RECALL", r"(?:15인\s*)?(?:(?:독립|재)\s*)?분석\s*", r"당시(?:의)?\s*(?:회의(?:\s*기록)?|기억)"),
    ):
        query = re.fullmatch(subject + number + topic + show, question)
        if query and (query[1] or query[3]):
            return dict(view=view, seq=int(query[2]))
    return None


def route(question, *, provider: TopicClassifier | None = None):
    """Return a navigation suggestion. This function cannot submit a command."""
    validate_text(question)
    q = question.strip().upper()
    text = "".join(q.split()).rstrip(".!。")
    if re.fullmatch(r"(?:모든)?(?:신규)?모의(?:거래|매수|진입)(?:를|을)?(?:중지|정지|중단)(?:해줘|해|해주세요)?", text):
        return dict(view="STOP")
    if re.fullmatch(r"(?:비트코인|BTC(?:USDT)?)(?:의)?(?:긴급)?회의(?:를)?(?:소집|열어|소집해)(?:줘|주세요)?", text):
        return dict(view="MEETING")
    # No inferred text can start an order, change limits or release a halt.
    if any(key in text for key in ("출금", "입금", "실거래", "송금", "주문해", "매수해", "매도해",
                                    "정지해제", "한도변경", "거래재개", "정지풀어")):
        # The name of the ECB facility contains the adjacent syllables
        # 출금. Only a complete read-only question can open its brief.
        if "한계대출금리" in text:
            from agents.analysis_policy_evidence import lending_question
            if lending_question(text.casefold()):
                return _brief("NOVA", _topic(text, _TASKS) or "ASK")
        return dict(view="LOCKED")
    other = ("이더리움" in text or "솔라나" in text
             or re.search(r"(?<![A-Z])(?:ETH|SOL)(?:USDT)?(?![A-Z])", q))
    # Only a complete read-only headline query may bypass the peer-market
    # restriction. Orders, meeting requests and mixed symbols cannot match.
    asset = news_asset(text.casefold())
    if asset in ("BTC", "ETH", "SOL"):
        return _brief("PULSE", "ASK")
    if other and asset == "UNSUPPORTED":
        return dict(view="NO_MARKET")
    # A saved BTC research round may include peer observations. These are
    # never valid symbols for convening a committee or a simulated order.
    if volatility_assets(text.casefold()):
        return _brief("HUNTER", _topic(text, _TASKS) or "ASK")
    correlation = correlation_question(text)
    if other and (any(word in text for word in ("소집", "회의열", "회의를열"))
                  or not (correlation or any(word in text for word in ("비교", "상대강도", "순위", "후보", "차이", "HUNTER")))):
        return dict(view="NO_MARKET")
    lookup = _research_request(q) or _order_lookup(text.rstrip("?？")) or _journal_lookup(q)
    if lookup:
        return lookup
    if paper_submission(q) is not None or requested_period(q):
        return _brief("MEMORY", "ASK")
    past = direction.query(q, route=True)
    if past is not None:
        resolved = past.role is not None if past.kind in ("PATTERNS", "REVISIONS") else past.number is not None
        return _brief("MEMORY", "ASK") if resolved else dict(view="CHOOSE")
    named = set(_ROLES.findall(q))
    if len(named) > 1:
        return dict(view="CHOOSE")
    name = next(iter(named), None)
    # ATLAS, QUANT and PULSE also have fixed V26 duties. Never concatenate
    # their legacy ballots and research opinions into an extra vote.
    if name in NAMES and (name not in ROLES or "7인" in text or "V26" in text):
        return dict(view="LEGACY", agent=name)
    peer = "HUNTER" if other or "상대강도" in text else "FLOW" if "OKX" in text else None
    if correlation:
        peer = "QUANT"
    if name in (None, "MEMORY") and entries.query(text):
        return _brief("MEMORY", "ASK")
    # Public taker volume cannot establish the user's private order status.
    if personal_fill(text):
        return dict(view="PAPER")
    # A venue or a second coin in a BTC block comparison is unsupported.
    # Let WHALE enforce the full question grammar instead of quoting an
    # unrelated OKX close or HUNTER return. Keep trade exclusions separate.
    recipient = name or _topic(text, _TEAM)
    if (recipient in (None, "WHALE") and ("BTC" in text or "비트코인" in text)
            and "블록" in text.replace("블록거래제외", "")
            and any(k in text for k in ("비교", "차이", "변화", "증감", "검산", "재계산", "다시계산"))):
        return _brief("WHALE", _topic(text, _TASKS) or "ASK")
    earlier = "MEMORY" if meeting_query(text) or seven_query(text) else None
    series = source_question(q)
    # Resolve WHALE's volume share before the general sample-size topic.
    topic = series[0] if series else "WHALE" if whale_share_question(q) else _topic(text, _TOPICS)
    agent = recipient or peer or earlier or topic
    if agent:
        return _brief(agent, _topic(text, _TASKS) or "ASK")
    if period_scope(text):
        # Keep ambiguous financial periods local. A topic adapter must not
        # reinterpret a multi-period comparison as a supported private lookup.
        return dict(view="CHOOSE")
    if provider is not None:
        try:
            selected = provider.classify(question)
            if (type(selected) is tuple and len(selected) == 2 and all(type(k) is str for k in selected)
                    and selected[0] in (*ROLES, *CHANNELS) and selected[1] in TASKS):
                return _brief(*selected)
        except Exception:
            # Unknown text is never executed. Don't include provider errors in logs or HTTP.
            pass
    return dict(view="CHOOSE")
