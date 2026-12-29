"""Read-only Korean answers drawn from one private, already published round."""
from agents.analysis_team import Agent, identity
from agents.analysis_team_review import _validated_round
from agents.analysis_team_roles import ROLES
from agents.analysis_research_roles import ResearchAgent


CHANNELS = {
    "ORG": dict(label="전체 연구팀", members=list(ROLES)),
    "MARKET": dict(label="시장 분석실", members=["NOVA", "CHART", "WHALE", "PULSE", "FLOW", "HUNTER"]),
    "STRATEGY_DESK": dict(label="전략 연구실", members=["QUANT", "STRATEGY"]),
    "CONTROL": dict(label="리스크·감사실", members=["SHIELD", "DEVIL", "EXECUTOR", "AUDITOR"]),
    "OFFICE": dict(label="운영실", members=["ATLAS", "MEMORY", "SECRETARY"]),
}
TASKS = ("ASK", "COUNTER", "GAPS", "CONDITIONS", "VERIFY")


def _opinions(data, review):
    """Check references without re-running research, revealing inputs or calling a service."""
    try:
        rows = _validated_round(data["opinions"])
        sample = rows["ATLAS"]
        if any(data.get(key, sample[key]) != sample[key] for key in ("source", "symbol", "close_ms")):
            raise ValueError()
        if "frame" in data:
            frame = data["frame"]
            if (frame["id"] != sample["frame_id"]
                    or frame["id"] != identity({k:v for k,v in frame.items() if k != "id"})):
                raise ValueError()
        if review is not None and (
                review["frame_id"] != sample["frame_id"] or review["orders_enabled"] is not False
                or review["paper_only"] is not True or review["used_for_book"] is not False
                or review["entry_blocked"] is not True or type(review["reason"]) is not str
                or review["decision"] not in ("WAIT", "MORE_ANALYSIS", "INSUFFICIENT", "RISK_LIMIT", "HALTED")):
            raise ValueError()
        return rows
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None


def _bounded(parts, reference):
    suffix = " 의견 ID " + reference
    text = " ".join(dict.fromkeys(parts)).replace("<", "＜").replace(">", "＞")
    text = "".join(ch if ch.isprintable() else " " for ch in text)
    room = 4096 - len(suffix.encode()) - len("…".encode())
    if len(text) + len(suffix) > 1600 or len(text.encode()) + len(suffix.encode()) > 4096:
        text = text[:1599-len(suffix)].encode()[:room].decode(errors="ignore").rstrip() + "…"
    return text + suffix


def _metrics(row):
    # Nested objects include records for other periods. The analyst's written
    # evidence already covers them. Never stringify the frame or raw headlines.
    for key, value in sorted(row["metrics"].items()):
        if type(value) in (int, float):
            yield f"{key} {value:.10g}" if type(value) is float else f"{key} {value}"
        elif key == "basis" and value in ("ENTRY", "EXIT"):
            yield "비용 기준은 신규 모의 진입입니다." if value == "ENTRY" else "비용 기준은 보유분 청산입니다."


def _ask(data, agent, row, text, review):
    """Match topics only. No question, article or generated text becomes a command."""
    def has(*words):
        return any(word in text for word in words)

    name = agent.name
    if has("중지", "중단", "정지", "멈춰", "멈추", "risk_stop"):
        yield "질문으로 정지 상태를 바꾸지 않았습니다. 신규 모의 진입을 중지하려면 SHIELD의 ‘긴급 정지’를 사용하세요."
    elif has("주문해", "매수해", "매도해", "송금", "출금", "실거래", "재개해", "해제해"):
        yield "질문으로 주문을 실행하거나 계좌와 위험 설정을 변경할 수 없습니다."
    if has("역할", "업무", "담당"):
        yield agent.role.assignment
    wanted = [symbol for symbol, aliases in (("ETHUSDT", ("이더리움", "eth")), ("SOLUSDT", ("솔라나", "sol")))
              if has(*aliases)]
    if name == "HUNTER" and (wanted or has("다른종목", "상대강도", "후보", "순위", "비교")):
        peers = row["metrics"].get("universe", []) if row["verifiable"] else []
        if peers:
            yield "Bybit 5분봉 기준입니다."
            for item in peers:
                change = f'{item["symbol"]} 5봉 {item["change5_pct"]:+.4f}%'
                if item["symbol"] != "BTCUSDT":
                    change += f' · BTC 대비 {item["relative_pct"]:+.4f}%p'
                yield change + f' · {item["rank"]}위 · {item["reason"]}'
        else:
            yield "이 회차에는 BTCUSDT와 같은 시각에 검증된 비교 자료는 없습니다."
        for symbol in wanted:
            if not any(item["symbol"] == symbol for item in peers):
                yield f"{symbol}은 이 회차의 순위에서 제외했습니다. 비교 자료 수신 후 새 회의를 시작하세요."
    elif wanted or has("다른종목"):
        yield "제 분석 대상은 BTCUSDT입니다. 같은 회차의 종목 간 비교는 HUNTER에게 문의하세요."
    if name == "NOVA" and has("금리", "연방기금", "뉴욕연은", "effr", "sofr"):
        if row["verifiable"] and "spread_bps" in row["metrics"]:
            yield from row["evidence"][:4]
            yield from row["counter"][:2]
        else:
            yield "이 회차에는 같은 적용일의 뉴욕 연은 금리 두 건을 확인할 수 없습니다."
    if (name in ("WHALE", "FLOW") and has("체결", "테이커", "고래", "온체인", "표본")
            or name == "FLOW" and has("수급") and "prints" in row["metrics"]):
        if row["verifiable"] and "prints" in row["metrics"]:
            yield row["evidence"][-1]
            yield row["counter"][0]
            yield row["uncertainty"]
        else:
            yield "직전 5분봉의 공개 체결 표본이 부족합니다. 다음 마감 후 자료 수신 상태를 확인하세요."
    if name == "FLOW" and has("okx", "거래소", "종가차이", "스프레드", "수급"):
        if row["verifiable"] and "peer" in row["metrics"]:
            yield from row["evidence"]
            yield from row["counter"]
        else:
            yield "같은 시각의 OKX 거래량과 종가를 검증한 기록이 없습니다."
    if has("어제", "이번달", "지난달", "이번주", "지난주"):
        yield "요청한 기간 전체의 집계는 없습니다. 저장된 회차 기준으로 답합니다."
    if has("거부", "정지", "위험", "결론", "투표", "결정", "검토결과", "보류", "관망", "차단") and name in (
            "ATLAS", "SHIELD", "EXECUTOR", "SECRETARY"):
        if review is None:
            yield "이 회차의 최종 검토 기록은 아직 없습니다."
        else:
            if has("거부") and review.get("shield_veto") is False:
                yield "해당 회차에서 SHIELD는 거부권을 행사하지 않았습니다."
            yield "해당 회차의 검토 사유 · " + review["reason"]
    if not row["verifiable"]:
        return
    if name in ("AUDITOR", "EXECUTOR", "SHIELD") and has(
            "개인", "손실", "손익", "성과", "잔고", "비용", "거부", "보유", "위험", "리스크", "이유", "왜"):
        yield "입력 원장은 독립 관측용입니다. 개인 모의 청산 기록은 MEMORY에서 확인하세요."
        if "POSITION_OPEN" in row["metrics"].get("reasons", []):
            yield f'관측 원장에 {row["metrics"]["held"]:.8g} BTC를 보유해 추가 매수를 거부했습니다.'
    evidence = row["evidence"]
    if name == "MEMORY":
        personal = has("개인", "손실", "손익", "청산", "비용", "수수료", "슬리피지")
        last = row["metrics"].get("audit_last")
        if has("맞았", "맞아", "적중", "틀렸", "사후평가", "예측결과") or (
                not personal and has("평가", "회의결과", "성과")):
            if last:
                # MEMORY cites the latest assessment after any personal ledger entries.
                yield evidence[-1]
                side, move = last["decision"], last["change_pct"]
                if side in ("LONG", "SHORT"):
                    hit = move > 0 if side == "LONG" else move < 0
                    yield ("해당 구간의 가격 방향과 일치했습니다." if hit else
                           "해당 구간의 가격 방향과 일치하지 않았습니다.")
                else:
                    yield "한 방향으로 결론 내린 기록이 없어 회의의 적중 여부를 판정하지 않습니다."
                yield from row["counter"]
            else:
                yield "이 회차 이전에 검증된 사후 평가가 없어 방향 적중 여부를 판단할 수 없습니다."
        elif personal and last:
            evidence = evidence[:-1]  # Forward price movement cannot explain ledger costs.
        if personal and not row["metrics"].get("paper_outcomes"):
            yield "연결된 개인 모의 청산 결과가 없어 해당 회의의 성과를 판단할 수 없습니다."
    if name in ("QUANT", "STRATEGY", "HUNTER") and has("성과", "순위", "최고", "가장", "비교", "우열"):
        yield from row["counter"]
        yield row["uncertainty"]
    if name in ("PULSE", "NOVA") and has("뉴스", "기사", "중요", "발표"):
        yield row["uncertainty"]
        if has("중요", "순위"):
            yield "제목 집계만으로 중요도 순위를 정할 수 없습니다."
    if has("수정", "바뀌", "변경", "이전"):
        for change in data.get("revisions", []):
            if change["agent"] == name:
                if (change["current"] != row["opinion_id"] or change["new"] != agent.vote(row)
                        or change["old"] not in ("LONG", "SHORT", "WAIT")):
                    raise ValueError("RESEARCH_REPLAY_MISMATCH")
                yield f"이전 판단 {change['old']} → 이번 판단 {change['new']}"
                yield from row["evidence"]
    for words, key in (
        (("왜", "근거", "이유", "판단", "과거", "유사", "사례", "비교", "거부", "위험", "리스크",
          "손실", "손익", "비용", "성과", "뉴스", "기사", "브리핑", "보고", "업무"), "evidence"),
        (("반대", "반박", "반례", "약점"), "counter"),
        (("시나리오", "대안", "가정"), "scenarios"),
        (("무효", "변경", "조건", "바뀌", "재검토"), "invalid_if"),
    ):
        if has(*words):
            yield from (evidence if key == "evidence" else row[key])
    if has("위험", "위기", "리스크", "거부", "불확실", "누락", "부족", "한계", "유사", "과거"):
        yield row["uncertainty"]
    if has("계산", "지표", "수치", "값", "데이터", "rsi", "macd", "atr", "adx", "vwap", "수수료", "슬리피지"):
        yield from _metrics(row)


def _context(row, parent):
    # Carry the prior task and its recorded outcome, never its free-form text.
    # A follow-up is about the same original evidence even after a revision.
    task = parent["task"]
    match = next(r for r in parent["replies"] if r["agent"] == row["agent"])
    if match["reference"] != row["opinion_id"]:
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    if task == "VERIFY":
        yield {
            "MATCH": "앞선 재계산은 원본과 일치했습니다. 수익성은 별도 검증이 필요합니다.",
            "MISMATCH": "앞선 재계산이 원본과 다릅니다. 저장된 의견을 수정하지 않고 원인을 확인해야 합니다.",
            "UNAVAILABLE": "앞선 요청에서는 근거를 재검증할 수 없었습니다.",
        }[match["verification"]]
    elif task == "COUNTER" and row["verifiable"]:
        yield from row["counter"]
    elif task == "GAPS":
        yield row["uncertainty"]
    elif task == "CONDITIONS" and row["verifiable"]:
        yield from row["invalid_if"]


def _reply(data, row, task, text, review, parent):
    name = row["agent"]
    agent = ResearchAgent(name) if "trades" in row["input_ids"] else Agent(name)
    explanation = agent.explain(row)
    parts = [f"{name} 규칙 기반 답변 ·"]
    if task == "COUNTER":
        if row["verifiable"]:
            parts.extend(row["counter"])
        else:
            parts.append("확인 가능한 반대 근거가 없어 판단을 보류합니다.")
    elif task == "GAPS":
        if not explanation["missing"]:
            parts.append("기록된 누락 항목은 없습니다.")
        parts.append(explanation["uncertainty"])
    elif task == "CONDITIONS":
        if row["verifiable"]:
            proposal = agent.propose(row)
            parts.extend(proposal["invalid_if"])
            parts.extend(proposal["conditions"])
    elif task == "VERIFY":
        parts.extend(("저장된 원본 의견", explanation["summary"]))
        if row["verifiable"]:
            parts.extend(explanation["evidence"])
            parts.extend(_metrics(row))
    else:
        if parent is not None:
            parts.extend(_context(row, parent))
        parts.append(explanation["summary"])
        before = len(parts)
        parts.extend(_ask(data, agent, row, text, review))
        if len(parts) == before and row["verifiable"]:
            parts.extend(explanation["evidence"])
            parts.append("근거, 반대 의견, 위험, 조건과 지표를 질문할 수 있습니다.")
    if task != "COUNTER":
        if not row["verifiable"]:
            parts.append("확인 가능한 분석 근거가 없어 판단을 보류합니다.")
        if explanation["missing"]:
            parts.append("추가 확인 필요 · " + ", ".join(explanation["missing"]))
    return dict(agent=name, status=row["status"], reference=row["opinion_id"],
                answer=_bounded(parts, row["opinion_id"]))


def replies(data, agent, task, question, *, review=None, parent=None):
    """One request produces one ordered set of independently cited answers."""
    if type(agent) is not str or (agent not in ROLES and agent not in CHANNELS) or task not in TASKS:
        raise ValueError("DESK_REQUEST_INVALID")
    if (type(question) is not str or not question.strip() or len(question) > 80
            or not question.isprintable() or "<" in question or ">" in question):
        raise ValueError("DESK_QUESTION_INVALID")
    text = "".join(question.casefold().split())
    if task == "ASK" and any(word in text for word in ("반대의견만", "반대만", "반박만", "반례만")):
        task = "COUNTER"
    rows = _opinions(data, review)
    targets = [agent] if agent in ROLES else CHANNELS[agent]["members"]
    return [_reply(data, rows[name], task, text, review, parent) for name in targets]


def answer(data, name, question, *, review=None):
    """Preserve the single-specialist CONSULT payload."""
    if type(name) is not str or name not in ROLES:
        raise ValueError("DESK_QUESTION_INVALID")
    reply, = replies(data, name, "ASK", question, review=review)
    return dict(question=question, answer=reply["answer"], reference=reply["reference"])
