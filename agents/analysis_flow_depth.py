"""Read-only size and adjacent snapshot comparisons for FLOW. No order simulation."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
import re


_MARKET = (
    r"(?:flow(?:에게|한테)?)?(?:(?:bybit|바이비트)(?:의|에서)?)?"
    r"(?:(?:btc(?:/?usdt)?|비트코인)(?:무기한)?(?:의)?)?"
)
_QUESTION = re.compile(
    _MARKET +
    r"(?:저장된)?(?:5단계)?호가(?:에서|기준(?:으로)?)?"
    r"(?P<size>(?:0|[1-9][0-9]{0,7})(?:\.[0-9]{1,6})?)btc(?:의|기준)?"
    r"(?P<side>매수(?:·|와|및|/)?매도|양방향|매수|매도)"
    r"(?:의)?(?:수량)?(?:가중)?평균(?:가|가격|단가)(?:는|은|를|을)?"
    r"(?:얼마(?:야|인가요)?|알려줘|알려주세요|보여줘)?[.?？!]*"
)
_MISSING = ("검증된 5단계 호가 자료가 없어 평균가 계산을 보류합니다. "
            "다음 마감 후 호가 수신 상태를 확인하고 재분석하세요.")
_ADJACENT = re.compile(
    _MARKET +
    r"(?:직전|이전)5분봉(?:과|대비)(?:이번|현재)5분봉(?:의)?"
    r"(?:5단계)?호가(?:잔량|불균형(?:(?:과|및|·)스프레드)?|스프레드)?"
    r"(?:증감|변화|차이)?(?:를|을)?(?:비교|검산|재계산|다시계산)(?:해(?:줘|주세요))?[.?？!。]*"
)
_HOLD = ("연속된 두 마감봉에서 검증된 FLOW 호가를 모두 확인할 수 없어 비교를 보류합니다. "
         "Bybit BTCUSDT 5분봉마다 마감 후 다음 마감 전에 5단계 호가를 수신하고 전체 분석을 저장하세요.")


def _verified_book(frozen, row):
    from agents.analysis_depth import valid
    from agents.analysis_peer_frame import reproduces_flow

    book = frozen["inputs"]["depth"]
    if (not valid(book, row["close_ms"], row["asof_ms"]) or not row["verifiable"]
            or "depth" not in row["metrics"] or not reproduces_flow(frozen, row)):
        raise ValueError()
    return book


def _book(data, row):
    """A digest and summary are insufficient to price the last partial level."""
    from agents.analysis_audit_score import _round
    from agents.analysis_team import _ms

    if (not data.get("frame") or row["source"] != "BYBIT" or row["symbol"] != "BTCUSDT"
            or row["market_status"] != "CURRENT" or "depth" not in row["input_ids"]):
        return None
    try:
        original = {"source": row["source"], "close_ms": row["close_ms"], **data}
        asof = _ms(data["asof"]) if "asof" in data else row["asof_ms"]
        _round(original, asof, "CURRENT")
        return _verified_book(data["frame"], row)
    except (LookupError, TypeError, ValueError, ArithmeticError, OSError, AttributeError):
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None


def _weighted(side, opposing, levels, size):
    remaining = size
    total = Decimal(0)
    for n, (price, available) in enumerate(levels, 1):
        take = min(available, remaining)
        total += take * price
        remaining -= take
        if not remaining:
            best = levels[0][0]
            # Compare exact notionals before rounding either displayed number.
            impact = abs(total - size * best) * 10_000 / (size * best)
            mean = total / size
            with localcontext() as ctx:
                ctx.prec = 16
                average = mean.normalize()
                ctx.prec = 8
                bps = impact.normalize()
            return (f"{side} 평균가 {average:f} USDT · {opposing}호가 {n}단계 사용 · "
                    f"최우선 {opposing} {best.normalize():f} USDT 대비 {bps:f}bp.")
    raise ValueError("RESEARCH_REPLAY_MISMATCH")


def _describe(book, size, side):
    bids, asks = ([(Decimal(p), Decimal(q)) for p, q in book[k]] for k in ("bids", "asks"))
    depth = (("매수", "매도", asks), ("매도", "매수", bids))
    wanted = [group for group in depth if side == "양방향" or group[0] in side]
    stamp = book["snapshot_ms"]
    at = datetime.fromtimestamp(stamp // 1000, timezone(timedelta(hours=9)))
    parts = [
        f"Bybit BTCUSDT 무기한 · {at:%Y-%m-%d %H:%M:%S}.{stamp % 1000:03d} KST 저장 호가 · {size.normalize():f} BTC 기준.",
        f"5단계 호가 잔량 · 매수 {sum(q for _, q in bids).normalize():f} BTC, 매도 {sum(q for _, q in asks).normalize():f} BTC.",
    ]
    shortages = []
    for action, opposing, levels in wanted:
        missing = size - sum(q for _, q in levels)
        if missing > 0:
            shortages.append(f"{action} 기준 {opposing}호가 잔량이 {missing.normalize():f} BTC 부족합니다.")
    if shortages:
        parts.extend(shortages)
        parts.append("5단계 밖의 가격을 추정하지 않고 요청한 평균가와 차이 계산을 보류합니다.")
    else:
        parts.extend(_weighted(*group, size) for group in wanted)
        parts.append("호가가 그대로일 때의 수량 가중 평균과 최우선 호가보다 불리한 폭입니다. 수수료는 제외했습니다.")
    parts.append("현재가나 실제 체결가를 보장하지 않으며 주문하지 않습니다.")
    return " ".join(parts)


def describe(data, row, question):
    """Recognise a narrow, unit-bearing request. Never join split decimal digits."""
    text = "".join(question.casefold().split())
    if not (re.search(r"호가|오더북|orderbook", text)
            and re.search(r"평균(?:가|단가)|가중평균|vwap", text)):
        return None
    match = _QUESTION.fullmatch(text)
    if not match or re.search(r"[0-9.]\s+[0-9.]", question) or Decimal(match["size"]) <= 0:
        return ("지원하는 시장·수량·방향을 확인할 수 없습니다. 저장된 Bybit BTCUSDT 무기한 호가 기준으로 "
                "‘5단계 호가에서 1 BTC 매수·매도 평균가는?’처럼 양수 BTC 수량을 소수 여섯 자리까지 입력하세요.")
    if row["status"] == "ERROR":
        return "이 회차의 FLOW 분석 오류로 호가 평균가 계산을 보류합니다. 새 분석을 요청하세요."
    book = _book(data, row)
    if book is None:
        return _MISSING
    with localcontext() as ctx:
        ctx.prec = 48
        return _describe(book, Decimal(match["size"]), match["side"])


def _sample(event, prefix):
    from agents.analysis_audit_score import parse

    meta, _, rows, _, _ = parse(event, prefix)
    if meta["status"] == "INVALID" or event["data"]["agent"] != "ALL":
        raise ValueError()
    if meta["source"] != "BYBIT" or meta["status"] != "ELIGIBLE":
        return None
    row = rows["FLOW"]
    if row["status"] == "ERROR" or "depth" not in row["input_ids"]:
        return None
    return row, _verified_book(event["data"]["frame"], row)


def _ratios(book):
    # Subtract ratios exactly, even when both would round to the same float.
    bids, asks = book["bids"], book["asks"]
    bid, ask = Decimal(bids[0][0]), Decimal(asks[0][0])
    buy, sell = (sum(Decimal(q) for _, q in side) for side in (bids, asks))
    imbalance = 100 * Fraction(buy - sell) / Fraction(buy + sell)
    spread = 20_000 * Fraction(ask - bid) / Fraction(ask + bid)
    return buy, sell, imbalance, spread


def _display(value):
    with localcontext() as ctx:
        ctx.prec = 10
        return (Decimal(value.numerator) / value.denominator).normalize()


def _quote(seq, row, book, metrics):
    from agents.analysis_whale_comparison import _KST, _time

    close = datetime.fromtimestamp(row["close_ms"] // 1000, _KST)
    buy, sell, imbalance, spread = metrics
    return (f"분석 #{seq} · {close:%Y-%m-%d %H:%M} 마감 · {_time(book['snapshot_ms'])} 관측 · "
            f"최우선 매수 {book['bids'][0][0]}, 매도 {book['asks'][0][0]} USDT · "
            f"매수 잔량 {buy.normalize():f} BTC, 매도 잔량 {sell.normalize():f} BTC · "
            f"불균형 {_display(imbalance):+f}%, 중간가 대비 스프레드 {_display(spread):f} bp.")


def compare(data, history, text):
    """Use the selected publication and its exact predecessor, never later quotes."""
    from agents.analysis_whale_comparison import _pair

    # A single book's bid/ask difference (호가 차이) and a verification
    # of that observation remain ordinary single-round questions.
    if not re.search(r"(?<![신번선암기])호가|오더북|orderbook|스프레드|spread", text):
        return None
    if not (re.search(r"비교|증감|변화|변동|추이", text)
            or re.search(r"차이|검산|재계산|다시계산", text)
            and re.search(r"봉|직전|이전|시점|어제|전날|전주|분전|시간전", text)):
        return None
    if not _ADJACENT.fullmatch(text):
        return ("요청한 범위는 비교할 수 없습니다. Bybit BTCUSDT 무기한 기준으로 "
                "‘직전 5분봉과 이번 5분봉의 호가 불균형과 스프레드를 비교해줘.’처럼 물어보세요.")
    try:
        pair = _pair(data, history, sample=_sample) if history is not None else None
    except (LookupError, ValueError, TypeError, AttributeError, ArithmeticError, OSError):
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None
    if not pair:
        return _HOLD
    old, new = pair
    with localcontext() as ctx:
        ctx.prec = 48
        elapsed = Decimal(new[2]["snapshot_ms"] - old[2]["snapshot_ms"]) / 1000
        before, after = _ratios(old[2]), _ratios(new[2])
        buy, sell, imbalance, spread = (b - a for a, b in zip(before, after))
        return (f"Bybit BTCUSDT 무기한 · 5단계 호가 비교 (KST). 직전 {_quote(*old, before)} "
                f"이번 {_quote(*new, after)} 관측 간격 {elapsed:.3f}초. "
                f"매수 잔량 증감 {buy.normalize():+f} BTC, 매도 잔량 증감 {sell.normalize():+f} BTC, "
                f"불균형 증감 {_display(imbalance):+f}%p, 스프레드 증감 {_display(spread):+f} bp. "
                "불균형은 양쪽 잔량 합계 대비 매수와 매도 잔량의 차이입니다. "
                "마감 후 두 시점의 호가만으로 중간 체결·취소나 주문 의도를 알 수 없습니다. "
                f"직전 의견 ID {old[1]['opinion_id']}.")
