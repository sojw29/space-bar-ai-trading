"""Read-only comparison of a saved WHALE sample with its meeting's closed bar."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, localcontext
import re

_RATIO = r"(?:비중|비율|몇(?:%|퍼센트))"
_QUESTION = re.compile(
    r"(?:whale(?:에게|한테)?)?(?:(?:bybit|바이비트)(?:의|에서)?)?"
    r"(?:(?:btc(?:/?usdt)?|비트코인)(?:무기한)?(?:의)?)?"
    r"(?:직전|저장된|마감된|확정된?)?5분봉(?:의)?(?:전체)?거래량(?:중|대비|에서)"
    r"(?:일반)?체결표본(?:의|이차지하는)?"
    + _RATIO + r"(?:은|는|을|를)?(?:얼마야?|알려줘|알려주세요|보여줘|인가요|야|이야)?[?？!.]*"
)


def whale_share_question(text):
    """Recognise the topic broadly enough to decline out-of-scope comparisons."""
    text = "".join(text.split())
    return ("거래량" in text and "체결표본" in text and re.search(_RATIO, text) is not None)


def describe_share(data, row, text):
    """Only the answer joins bar and sample. WHALE's own inputs and vote stay frozen."""
    if not _QUESTION.fullmatch(text):
        return ("요청한 조건의 표본 비중은 확인할 수 없습니다. 저장된 Bybit BTCUSDT 무기한 "
                "기준으로 ‘5분봉 거래량 중 체결 표본 비중은?’처럼 물어보세요.")
    frozen = data.get("frame")
    retry = " 다음 5분봉 마감 후 수집 상태를 확인하고 재분석하세요."
    if row["status"] == "ERROR":
        return "이 회차의 WHALE 분석 오류로 비중 계산을 보류합니다." + retry
    if (not frozen or row["source"] != "BYBIT" or row["symbol"] != "BTCUSDT"
            or row["market_status"] != "CURRENT"):
        return "해당 시점의 Bybit BTCUSDT 확정봉을 확인할 수 없어 비중 계산을 보류합니다." + retry
    if "trade_gap" in row["input_ids"]:
        # _opinions has verified the absence diagnostic against the original frame.
        return row["missing"][0] + " 비중 계산을 보류합니다." + retry
    if "trades" not in row["input_ids"]:
        return "이 회차에 저장된 WHALE 체결 표본이 없습니다. 비중 계산을 보류합니다." + retry

    # Reuse the audit's frame and per-role input binding, including the price
    # series. A plausible aggregate or an unrelated FLOW result is insufficient.
    from agents.analysis_audit_score import _round
    from agents.analysis_peer_frame import _reproduces
    from agents.analysis_sources import accepted
    try:
        original = {"source": row["source"], "close_ms": row["close_ms"], **data}
        bars, _ = _round(original, row["asof_ms"], "CURRENT")
        receipt = frozen["inputs"]["trades"]
        close = row["close_ms"]
        if not accepted("trades", receipt, close, row["asof_ms"], bars[-1]):
            raise ValueError()
        count = len(receipt["rows"])
        if count < 100 and (row["status"] == "INSUFFICIENT" or "onchain" in row["metrics"]):
            return (f"일반 체결 표본이 {count}건으로 WHALE 분석 기준인 100건에 미달해 "
                    "비중 계산을 보류합니다." + retry)
        if (row["status"] != "PARTIAL" or not row["verifiable"] or "prints" not in row["metrics"]
                or not _reproduces("WHALE", frozen, row)):
            raise ValueError()
    except (LookupError, TypeError, ValueError, ArithmeticError, OSError) as exc:
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from exc
    if "min_price" not in receipt:
        return "과거 표본에 체결 가격 범위가 없어 같은 확정봉과 대조할 수 없습니다. 비중 계산을 보류합니다." + retry
    with localcontext() as ctx:
        ctx.prec = 48
        sample = sum(Decimal(item[2]) for item in receipt["rows"]).normalize()
        total = Decimal(str(bars[-1]["volume"])).normalize()
        # Keep a tiny positive fraction visible and never round a partial
        # sample up to 100 percent.
        ctx.rounding = ROUND_DOWN
        ctx.prec = 8
        percent = (sample / total * 100).normalize()
    stamp = datetime.fromtimestamp(close // 1000, timezone(timedelta(hours=9)))
    timing = "마감 전 수신 후 확정봉과 대조한" if "confirm_received_ms" in receipt else "마감 후 수신한"
    return (f"저장된 Bybit BTCUSDT 무기한 {stamp:%Y-%m-%d %H:%M} KST 마감 5분봉 거래량 "
            f"{total:f} BTC 중 {timing} 일반 체결 표본 {len(receipt['rows'])}건의 합계는 "
            f"{sample:f} BTC로, 거래량 비중은 약 {percent:f}%입니다. 블록 거래를 제외한 단일 표본입니다. "
            "전체 체결 건수 비중이나 특정 투자자의 점유율, 매매 의도는 알 수 없습니다.")
