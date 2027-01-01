"""Compare WHALE's saved samples on adjacent BTC bars in one private journal."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re
from statistics import median

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


_KST = timezone(timedelta(hours=9))
_ROUNDS = ("RESEARCH", "REVISE")
_QUESTION = re.compile(
    r"(?:whale(?:에게|한테)?)?(?:(?:bybit|바이비트)(?:의|에서)?)?"
    r"(?:(?:btc(?:/?usdt)?|비트코인)(?:무기한)?(?:의)?)?"
    r"(?:직전|이전)5분봉(?:과|대비)(?:이번|현재)5분봉(?:의)?"
    r"(?:일반)?체결(?:표본(?:의)?)?(?:크기|규모)(?:분포)?(?:를|차이를?)?"
    r"(?:비교(?:해(?:줘|주세요))?|알려줘)[?？!.]*"
)


def _comparison_question(text):
    """Keep simple one-sample answers and requests about other subjects intact."""
    return ("체결" in text and any(k in text for k in ("크기", "규모", "분포", "표본"))
            and any(k in text for k in ("비교", "차이", "변화", "증감"))
            and any(k in text for k in ("봉", "직전", "이전", "시점", "어제")))


def _sample(event, prefix):
    from agents.analysis_audit_score import parse
    from agents.analysis_peer_frame import _reproduces
    from agents.analysis_sources import accepted

    meta, bars, rows, _, _ = parse(event, prefix)
    if meta["status"] == "INVALID" or event["data"]["agent"] != "ALL":
        raise ValueError()
    if meta["source"] != "BYBIT" or meta["status"] != "ELIGIBLE":
        return None
    frame = event["data"]["frame"]
    row = rows["WHALE"]
    page = frame["inputs"].get("trades")
    if row["status"] == "ERROR" or page is None:
        return None
    if not accepted("trades", page, meta["close_ms"], frame["asof_ms"], bars[-1]):
        raise ValueError()
    if "min_price" not in page or len(page["rows"]) < 100:
        return None
    if "prints" not in row["metrics"] or not _reproduces("WHALE", frame, row):
        raise ValueError()
    return row, page


def _pair(data, history, *, sample=_sample):
    from agents.analysis_peer_frame import _unchanged

    seq = history.round_seq
    if type(seq) is not int or not 0 < seq <= len(history.events):
        raise ValueError()
    prefix = dict(enumerate(history.events[:seq], 1))
    selected = prefix[seq]
    if selected["data"] is not data or selected["kind"] not in _ROUNDS:
        raise ValueError()
    # Keep the most recent publication for the preceding bar. A failed
    # specialist there must not make us search for a more convenient answer.
    prior, stamp = None, 0
    close = data["close_ms"]
    for number, event in prefix.items():
        if (type(event["seq"]) is not int or event["seq"] != number
                or type(event["created_ms"]) is not int or event["created_ms"] < stamp):
            raise ValueError()
        stamp = event["created_ms"]
        if (number < seq and stamp < close and event["kind"] in _ROUNDS
                and event["data"]["close_ms"] == close - INTERVAL_MS):
            prior = event
    if prior is None:
        return None
    current = sample(selected, prefix)
    earlier = sample(prior, prefix)
    if not current or not earlier:
        return None
    if not _unchanged(data["frame"]["inputs"], prior["data"]["frame"]["inputs"]):
        raise ValueError()
    return (prior["seq"], *earlier), (seq, *current)


def _time(ms):
    stamp = datetime.fromtimestamp(ms // 1000, _KST)
    return f"{stamp:%H:%M:%S}.{ms % 1000:03d}"


def _describe(seq, row, page):
    close = datetime.fromtimestamp(row["close_ms"] // 1000, _KST)
    sample = row["metrics"]["prints"]
    timing = "마감 전 수신 후 대조" if "confirm_received_ms" in page else "마감 후 수신"
    return (f"분석 #{seq} · {close:%Y-%m-%d %H:%M} 마감 · {sample['count']}건 "
            f"({_time(sample['first_ms'])}~{_time(sample['last_ms'])}, {timing}).")


def _size(page):
    # Same nearest-rank p99 as analysis_prints._whale. Subtract the original
    # fixed-point amounts, as the float projection may lose a small difference.
    sizes = sorted(Decimal(item[2]) for item in page["rows"])
    return median(sizes), sizes[(99 * len(sizes) - 1) // 100], sizes[-1]


def compare(data, history, text):
    if not _comparison_question(text):
        return None
    if not _QUESTION.fullmatch(text):
        return ("요청한 범위는 비교할 수 없습니다. Bybit BTCUSDT 무기한 기준으로 "
                "‘직전 5분봉과 이번 5분봉의 체결 크기 분포를 비교해줘.’처럼 물어보세요.")
    try:
        pair = _pair(data, history) if history is not None else None
    except (LookupError, ValueError, TypeError, AttributeError, ArithmeticError, OSError):
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None
    if not pair:
        return ("직전 5분봉과 이번 5분봉의 WHALE 체결 크기 비교를 보류합니다. 두 봉 각각 마감 후 "
                "다음 봉이 닫히기 전에 저장한 Bybit BTCUSDT 분석과 가격을 대조한 일반 체결 표본 "
                "100건 이상이 필요합니다.")
    old, new = pair
    changes = []
    for name, before, after in zip(("중앙값", "99백분위", "최대"), _size(old[2]), _size(new[2]), strict=True):
        delta = after - before
        change = f"{delta.normalize():+f} BTC" if delta else "동일"
        changes.append(f"{name} {before.normalize():f} → {after.normalize():f} BTC ({change})")
    return (f"Bybit BTCUSDT 무기한 일반 체결 크기 · 직전 → 이번 (KST). "
            f"{_describe(*old)} {_describe(*new)} {' · '.join(changes)}. "
            "블록 거래를 제외한 부분 표본으로, 건수와 관측 구간이 다를 수 있습니다. "
            "시장 전체의 변화나 투자자의 매매 의도는 알 수 없습니다. "
            f"직전 WHALE 의견 ID {old[1]['opinion_id']}.")
