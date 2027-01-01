"""Read-only differences between two saved WHALE observations of BTC blocks."""
from datetime import datetime
import re

from agents import analysis_whale_comparison as whale
from agents.analysis_chain_delta import difference


_BARS = r"(?:직전|이전)5분봉(?:과|대비)(?:이번|현재)5분봉(?:의)?"
_BTC = r"(?:btc|비트코인)(?:의)?"
_QUESTION = re.compile(
    rf"(?:whale(?:에게|한테)?)?(?:{_BARS}{_BTC}|{_BTC}{_BARS})"
    r"(?:온체인)?블록(?:집계|표본)?(?:을|를)?"
    r"(?:비교|검산|재계산|다시계산)(?:해(?:줘|주세요))?[?？!.。]*"
)
_HOLD = "직전 5분봉과 이번 5분봉의 BTC 블록 비교를 보류합니다."


def requested(text):
    """Only explicit BTC block pairs. A block trade is a Bybit question."""
    return bool(_QUESTION.fullmatch(text))


def _sample(event, prefix):
    from agents.analysis_audit_score import parse

    # parse -> _stored_frame -> check_saved checks the original cutoff,
    # input identity and WHALE's full calculation, including mixed samples.
    meta, _, rows, _, _ = parse(event, prefix)
    if meta["status"] == "INVALID" or event["data"]["agent"] != "ALL":
        raise ValueError()
    if meta["source"] != "BYBIT" or meta["status"] != "ELIGIBLE":
        return None
    row = rows["WHALE"]
    if row["status"] == "ERROR" or "onchain" not in row["metrics"]:
        return None
    return row, row["metrics"]["onchain"]


def _describe(seq, row, receipt):
    close = datetime.fromtimestamp(row["close_ms"] // 1000, whale._KST)
    blocks = receipt["blocks"]
    return (f"분석 #{seq} · {close:%Y-%m-%d %H:%M} 마감 · 서버 수신 {whale._time(receipt['received_ms'])} "
            f"· 분석 기준 {whale._time(row['asof_ms'])} · 블록 {blocks[-1]['height']}~{blocks[0]['height']}.")


def compare(data, history, text):
    if not requested(text):
        return None
    try:
        pair = whale._pair(data, history, sample=_sample) if history is not None else None
    except (LookupError, ValueError, TypeError, AttributeError, ArithmeticError, OSError):
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None
    if not pair:
        return (_HOLD + " 연속된 Bybit BTCUSDT 5분봉마다 마감 후 다음 봉이 닫히기 전에 "
                "mempool.space 블록 6개를 확인한 WHALE 분석을 저장해야 합니다.")
    old, new = pair
    try:
        delta = difference(old[2], new[2])
    except ValueError:
        # Individually verified snapshots need not be on the same branch.
        return (_HOLD + " 두 표본의 공통 기록이나 블록 연결을 확인할 수 없습니다. "
                "다음 마감 후 연속된 표본을 다시 확인하세요.")
    if delta["new"]:
        heights = str(delta["first_height"])
        if delta["new"] > 1:
            heights += f"~{delta['last_height']}"
        totals = (f"새 블록 {heights}만 합산 · 거래 {delta['tx_count']:,}건(채굴 보상 거래 포함) · "
                  f"수수료 {delta['fees_sat']:,} sat · 출력액 {delta['output_sat']:,} sat. "
                  "출력액에는 거스름돈이 포함될 수 있습니다.")
    else:
        totals = "두 표본이 같습니다. 새로 관측한 블록이 없어도 네트워크 거래가 없었다는 뜻은 아닙니다."
    return (f"mempool.space BTC 블록 · 직전 → 이번 (KST). {_describe(*old)} {_describe(*new)} "
            f"공통 {delta['common']}개 · 새로 관측한 블록 {delta['new']}개 · 표본에서 빠진 블록 {delta['removed']}개. "
            f"{totals} 두 수신 시점의 블록 기록만 비교합니다. 5분간의 거래량이나 "
            f"순이체액, 특정 투자자의 의도는 알 수 없습니다. 직전 WHALE 의견 ID {old[1]['opinion_id']}.")
