"""WHALE's bounded view of publicly reported blocks, separate from executions."""
from datetime import datetime, timedelta, timezone
import re

from agents import analysis_chain
from agents.analysis_team import finding, identity, unavailable


_COUNTER = ("출력액에는 거스름돈이 포함될 수 있습니다. "
            "순이체액이나 거래소 순유입, 특정 투자자의 의도를 확인할 수 없습니다.")
_SCOPE = "한 공급원의 수신 당시 블록 6개이며 5분간의 거래량이나 확정된 송금 기록으로 해석할 수 없습니다."
_RECHECK = "블록 연결이 바뀌거나 표본이 만료되면 새로 수집해 검토합니다."
_QUESTION = re.compile(
    r"(?:whale(?:에게|한테)?)?(?:(?:btc|비트코인)(?:의)?)?(?:온체인)?"
    r"(?:블록(?:6개)?(?:의)?(?:집계|거래건수|거래수|수수료|출력액|통계)?|온체인(?:집계|통계)?)"
    r"(?:은|는|이|가|을|를)?(?:얼마야?|알려줘|알려주세요|보여줘|인가요|야|이야|(?:검산|재계산|다시계산)(?:해줘|해주세요)?)?[?？!.]*"
)


def label(receipt):
    blocks = receipt["blocks"]
    return f"mempool.space BTC · 블록 {blocks[-1]['height']}~{blocks[0]['height']}"


def fact(receipt):
    """Sum integer satoshis without using floating-point prices or candle volumes."""
    blocks = receipt["blocks"]
    seconds, millis = divmod(receipt["received_ms"], 1000)
    stamp = datetime.fromtimestamp(seconds, timezone(timedelta(hours=9)))
    count = sum(b["tx_count"] for b in blocks)
    fees = sum(b["fees_sat"] for b in blocks)
    output = sum(b["output_sat"] for b in blocks)
    return (f"{label(receipt)} · 거래 {count:,}건(채굴 보상 거래 포함) · 수수료 {fees:,} sat · "
            f"출력액 {output:,} sat · 서버 수신 {stamp:%Y-%m-%d %H:%M:%S}.{millis:03d} KST")


def calculate(obs, base):
    """Append the network sample without changing any Bybit statistic or ballot."""
    if (obs["agent"] != "WHALE" or obs["status"] != "CURRENT" or obs["source"] != "BYBIT"
            or obs["symbol"] != "BTCUSDT" or base["status"] == "ERROR"):
        return base
    receipt = obs["inputs"]["onchain"]
    if not analysis_chain.valid(receipt, obs["close_ms"], obs["asof_ms"]):
        return unavailable("비트코인 블록 집계를 검증할 수 없습니다.", error=True)
    prints = "prints" in base["metrics"]
    # Preserve gap/short-page diagnostics first for the trade-only questions.
    missing = [s for s in base["missing"] if s != "출처·시각·이체량을 검증할 수 있는 온체인 자료"]
    if "trades" not in obs["inputs"] and "trade_gap" not in obs["inputs"]:
        missing.append("직전 5분봉의 일반 체결 표본")
    scope = base["uncertainty"].removesuffix(" 온체인 이동 자료는 없습니다.")+" " if prints else ""
    return finding(base["summary"] if prints else "비트코인 네트워크 · 수신한 블록 6개 집계",
                   metrics=dict(base["metrics"], onchain=receipt),
                   evidence=[*base["evidence"], fact(receipt)], counter=[*base["counter"], _COUNTER],
                   scenarios=[*base["scenarios"], "다음 관측과 블록 높이가 겹치면 수치를 합산하지 않습니다."],
                   invalid_if=[*base["invalid_if"], _RECHECK], uncertainty=scope+_SCOPE,
                   missing=[*missing, "지갑별 순이체액과 거래소 입출금 구분"],
                   family="VOLUME" if prints else "ONCHAIN", status="PARTIAL")


def check(row):
    """Do not let a rehashed value or statement become a reference for DEVIL."""
    try:
        ids, metrics = row["input_ids"], row["metrics"]
        if (row["agent"] != "WHALE" or row["market_status"] != "CURRENT" or row["source"] != "BYBIT"
                or row["symbol"] != "BTCUSDT" or row["direction"] != "WAIT" or "onchain" not in ids):
            raise ValueError()
        if row["status"] == "ERROR" and not metrics and not row["verifiable"] and not row["evidence"]:
            return
        receipt = metrics["onchain"]
        prints = "prints" in metrics
        if (row["status"] != "PARTIAL" or row["family"] != ("VOLUME" if prints else "ONCHAIN")
                or not metrics.keys() <= {"onchain", "prints"}
                or not analysis_chain.valid(receipt, row["close_ms"], row["asof_ms"])
                or ids["onchain"] != identity(receipt)
                or len(row["evidence"]) != (2 if prints else 1) or row["evidence"][-1] != fact(receipt)
                or row["counter"][-1] != _COUNTER or not row["uncertainty"].endswith(_SCOPE)
                or row["invalid_if"][-1] != _RECHECK):
            raise ValueError()
    except (LookupError, TypeError, ValueError, AttributeError, ArithmeticError):
        raise ValueError("INCONSISTENT_EVIDENCE") from None


def check_saved(frame, row):
    """Tie both the analyst's input and the displayed result to the initial frame."""
    from agents.analysis_peer_frame import _reproduces
    try:
        check(row)
        receipt = frame["inputs"]["onchain"]
        if (frame["status"] != "CURRENT" or frame["source"] != "BYBIT" or frame["symbol"] != "BTCUSDT"
                or not analysis_chain.valid(receipt, frame["close_ms"], frame["asof_ms"])
                or identity(receipt) != row["input_ids"]["onchain"]
                or (row["status"] != "ERROR" and not _reproduces("WHALE", frame, row))):
            raise ValueError()
    except (LookupError, ValueError, TypeError, AttributeError, ArithmeticError):
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None


def exchange(rows):
    from agents.analysis_research_roles import ResearchAgent
    whale = rows["WHALE"]
    if not (whale["verifiable"] and rows["DEVIL"]["verifiable"]):
        return []
    challenge = ResearchAgent("DEVIL").challenge(whale)
    reply = ResearchAgent("WHALE").respond(challenge, whale)
    return [dict(speaker="DEVIL", target="WHALE", reference=challenge["reference"],
                 text=reply["evidence"][-1]+" · 이 출력액에서 거스름돈과 거래소 유입을 구분할 수 있습니까?"),
            dict(speaker="WHALE", target="DEVIL", reference=reply["reference"],
                 text=reply["counter"][-1]+" "+_SCOPE)]


def explain(row, text):
    # "블록 거래 제외" describes the Bybit sample, not network traffic.
    # Never let an unsupported time window fall through to a mixed summary.
    topic = text.replace("블록거래제외", "") if "체결" in text else text
    if not (re.search(r"블록|mempool|네트워크", topic)
            or row["verifiable"] and re.search(r"입금|출금|송금|입출금", topic)
            or "onchain" in row["input_ids"] and re.search(
                r"온체인|이체|지갑|유입|유출|보유량|순매수|출력액|이더리움|솔라나|eth|sol", topic)):
        return None
    if not _QUESTION.fullmatch(text):
        return ("요청한 조건이나 지갑별 자료를 확인할 수 없습니다. 판단을 보류합니다. "
                "‘BTC 블록 집계’처럼 질문하세요.")
    if "onchain" not in row["metrics"]:
        return "이 회차에 검증된 BTC 블록 집계가 없습니다. 다음 5분봉 마감 후 수집 상태를 확인하고 다시 분석하세요."
    return f"{fact(row['metrics']['onchain'])} {_COUNTER} {_SCOPE}"
