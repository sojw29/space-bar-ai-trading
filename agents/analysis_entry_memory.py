"""Bounded BTC paper buy receipts for MEMORY, with no order authority."""
from datetime import datetime, timedelta, timezone
from math import isclose, isfinite
import re

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I


_FIELDS = {"seq", "created_ms", "event_seq", "recorded_ms", "at_ms", "mode", "status",
           "quantity", "filled", "remaining", "fees", "reason"}
_KST = timezone(timedelta(hours=9))
_STATUS = {"OPEN": "체결 대기", "PARTIAL": "부분 체결", "SETTLE_FIRST": "변경 전 마감 봉 정산 필요",
           "CANCELLED": "취소", "EXPIRED": "기한 만료", "REJECTED": "거절", "FILLED": "전량 체결"}
_CANCEL = {
    "ADMIN_STOP": "관리자 긴급 정지", "USER_CANCEL": "사용자 취소", "SHIELD_VETO": "SHIELD 거부",
    "POLICY_CHANGED": "위험 정책 변경", "INVALID_BARS": "봉 검증 실패", "INVALID_POLICY": "정책 검증 실패",
    "CALCULATION_FAILED": "계산 실패", "STOP": "손실 제한", "TAKE": "목표 수익 도달",
    "TIME_LIMIT": "보유 기간 도달", "DAILY_STOP": "일일 손실 정지", "DRAWDOWN_HALT": "낙폭 정지",
    "VOLATILITY_VETO": "변동성 제한", "OPPOSING_CONSENSUS": "반대 방향 합의",
}
_REJECT = {"EXPOSURE_REJECTED": "노출 한도 초과", "DAILY_STOP": "일일 손실 정지",
           "DRAWDOWN_HALT": "낙폭 정지"}


def flat_before_cost(outcome):
    """Use the reconciliation tolerance only for a material net loss."""
    return abs(outcome["gross"]) <= 1e-8 and outcome["net"] < -1e-8


def valid(row, cutoff):
    """Check the compact worker input independently of the authenticated full replay."""
    order = row["entry_order"]
    if (type(order) is not dict or order.keys() != _FIELDS or row.get("kind") != "SUBMIT"
            or row.get("decision") != "LONG" or row.get("source") != "BYBIT"
            or row.get("symbol") != "BTCUSDT"):
        return False
    signal = row.get("close_ms")
    stamps = (row.get("seq"), row.get("created_ms"), signal, order["seq"], order["event_seq"],
              order["created_ms"], order["at_ms"], order["recorded_ms"])
    if not all(type(v) is int and 0 < v < 2**53 for v in stamps):
        return False
    created, at, stamp = order["created_ms"], order["at_ms"], order["recorded_ms"]
    if not (signal % I == 0 and row["seq"] < order["seq"] <= order["event_seq"]
            and signal <= row["created_ms"] <= created < signal+I
            and created <= at <= stamp < cutoff and at <= signal+4*I):
        return False
    qty, filled, left, fees = (order[k] for k in ("quantity", "filled", "remaining", "fees"))
    if not all(type(v) in (int, float) and 0 <= v < 1e308 and isfinite(v)
               for v in (qty, filled, left, fees)):
        return False
    if (not qty or filled > qty or left > qty or not isclose(filled+left, qty, rel_tol=1e-12)
            or bool(filled) != bool(fees) or (filled and at < signal+2*I)):
        return False
    mode, status, reason = order["mode"], order["status"], order["reason"]
    if (mode not in ("LIMIT", "MARKET") or type(status) is not str or status not in _STATUS
            or (reason is not None and type(reason) is not str)
            or (left == 0) != (status == "FILLED") or (filled == qty) != (status == "FILLED")):
        return False
    if (order["event_seq"] == order["seq"]) != (status == "OPEN"):
        return False
    if status == "OPEN":
        return at == stamp == created and not filled and reason is None
    if status == "CANCELLED":
        return reason in _CANCEL
    if status == "REJECTED":
        return reason in _REJECT and at >= signal+2*I and at % I == 0
    if status == "EXPIRED":
        return reason == "TTL" and at == signal+4*I
    # The last executable close immediately expires any unfilled residual.
    if status in ("PARTIAL", "SETTLE_FIRST") and at >= signal+4*I:
        return False
    if status == "SETTLE_FIRST":
        if stamp < max(signal+2*I, at+I):
            return False
        if not filled:
            return reason is None and at == created
    return bool(filled) and at % I == 0 and reason == mode


def describe(entry):
    """Describe just the buy, not the current position or an unearned profit."""
    mode = "시장가" if entry["mode"] == "MARKET" else "지정가"
    status, reason = entry["status"], entry["reason"]
    label = _STATUS[status]
    if status in ("CANCELLED", "EXPIRED", "REJECTED"):
        why = {**_CANCEL, **_REJECT, "TTL": "체결 기한 만료"}[reason]
        label = ("부분 체결 후 잔량 " if entry["filled"] else "미체결 ") + label + f" · {why}"
    when = datetime.fromtimestamp(entry["recorded_ms"]/1000, _KST)
    return (f'7인 제출 #{entry["submission"]} · 개인 모의 매수 #{entry["seq"]} · {mode} · {label}. '
            f'체결량 {entry["filled"]:.10g} BTC, 잔량 {entry["remaining"]:.10g} BTC, '
            f'매수 수수료 {entry["fees"]:.10g} USDT. '
            f'기록 #{entry["event_seq"]} · {when:%Y-%m-%d %H:%M:%S} KST.')


def matches(records, opinion):
    """Bind a saved answer to this round's most recent retained buy by ID."""
    cutoff = min(opinion["asof_ms"], opinion["close_ms"])
    buys = []
    for row in records:
        if type(row) is dict and "entry_order" in row:
            if not valid(row, cutoff):
                return False
            buys.append(dict(row["entry_order"], submission=row["seq"], signal_ms=row["close_ms"]))
    metrics = opinion["metrics"]
    return (bool(buys) and metrics.get("entry_count") == len(buys)
            and metrics["entry_last"] == max(buys, key=lambda r: r["seq"]))


def query(text):
    """Recognize past, unnumbered buys only. The live order lookup owns explicit IDs."""
    return (any(k in text for k in ("이전", "지난", "직전", "마지막", "최근", "과거"))
            and any(k in text for k in ("모의매수", "개인매수", "내매수", "내모의매수"))
            and not any(k in text for k in ("매도", "취소해줘", "정지해", "주문해", "매수해", "실거래"))
            and not re.search(r"[0-9#]", text))
