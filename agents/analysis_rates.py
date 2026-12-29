"""Read-only NOVA observations from the New York Fed's latest reference rates.

An effective date is not a publication time. Only an already received pair
can be included in a frozen meeting. No retrieval or trading occurs here.
"""
from datetime import date, datetime, timezone
from decimal import Decimal
from math import isfinite
from zoneinfo import ZoneInfo

from agents.analysis_team import finding, unavailable
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


URL = "https://markets.newyorkfed.org/api/rates/all/latest.json"
MAX_AGE_MS = 2 * 60 * 60 * 1000
_RATES = ("effr_pct", "sofr_pct", "target_low_pct", "target_high_pct")
_FIELDS = {"source", "effective_date", "received_ms", "effr_revision", "sofr_revision", *_RATES}
_LABELS = {"EMPTY": "표시 없음", "FLAGGED": "수정 표시", "UNKNOWN": "확인 불가"}
_INVALID = (KeyError, TypeError, ValueError, ArithmeticError, OSError)


def valid(receipt, close_ms, asof_ms):
    """Admit only when the receipt and both New York dates were verified."""
    return _check(receipt, close_ms, asof_ms) is True


def _check(receipt, close_ms, asof_ms):
    """None distinguishes missing local timezone data from a rejected receipt."""
    try:
        if (type(receipt) is not dict or receipt.keys() != _FIELDS or receipt["source"] != "NYFED"
                or any(type(t) is not int or t <= 0 for t in (close_ms, asof_ms, receipt["received_ms"]))
                or close_ms % INTERVAL_MS or not close_ms <= asof_ms < close_ms + INTERVAL_MS
                or not 0 <= asof_ms - receipt["received_ms"] <= MAX_AGE_MS
                or any(receipt[k] not in _LABELS for k in ("effr_revision", "sofr_revision"))
                or any(type(receipt[k]) not in (int, float) or not isfinite(receipt[k])
                       or not -100 < receipt[k] <= 100 for k in _RATES)
                or receipt["target_low_pct"] > receipt["target_high_pct"]):
            return False
        effective = date.fromisoformat(receipt["effective_date"])
        try:
            ny = ZoneInfo("America/New_York")
        except _INVALID:
            return None
        return (effective.isoformat() == receipt["effective_date"]
                and all(1 <= (datetime.fromtimestamp(ms//1000, ny).date() - effective).days <= 5
                        for ms in (receipt["received_ms"], asof_ms)))
    except _INVALID:
        return False


def parse(raw, received_ms):
    """Keep exactly one same-date EFFR / SOFR pair. Never retain provider text."""
    try:
        rows = raw["refRates"]
        if type(rows) is not list or not 2 <= len(rows) <= 64 or type(received_ms) is not int:
            raise ValueError()
        selected = {}
        for row in rows:
            if type(row) is not dict or type(row["type"]) is not str:
                raise ValueError()
            name = row["type"]
            if name in ("EFFR", "SOFR"):
                if name in selected:
                    raise ValueError()
                selected[name] = row
        effr, sofr = selected["EFFR"], selected["SOFR"]
        if effr["effectiveDate"] != sofr["effectiveDate"]:
            raise ValueError()
        markers = {"": "EMPTY", "*": "FLAGGED", None: "UNKNOWN"}
        receipt = dict(source="NYFED", received_ms=received_ms, effective_date=effr["effectiveDate"],
                       effr_pct=effr["percentRate"], sofr_pct=sofr["percentRate"],
                       target_low_pct=effr["targetRateFrom"], target_high_pct=effr["targetRateTo"],
                       effr_revision=markers[effr.get("revisionIndicator")],
                       sofr_revision=markers[sofr.get("revisionIndicator")])
        if valid(receipt, received_ms - received_ms % INTERVAL_MS, received_ms):
            return receipt
    except _INVALID:
        pass
    raise ValueError("INVALID_NYFED_RATES")


def calculate(obs, base):
    """Supplement only the current NOVA result, preserving the original RSS path."""
    if (obs.get("agent") != "NOVA" or obs.get("source") != "BYBIT" or obs.get("symbol") != "BTCUSDT"
            or obs.get("status") != "CURRENT" or base["status"] == "ERROR"):
        return base
    rates = obs["inputs"].get("macro")
    checked = _check(rates, obs.get("close_ms"), obs.get("asof_ms"))
    if checked is None:
        # An isolated worker may lack the server's time zone database. Record
        # this failure so review never retries it as a different RSS opinion.
        return unavailable("뉴욕 시간대 자료를 읽지 못해 금리 적용일을 검증할 수 없습니다.", error=True)
    if not checked:
        return base
    effr, sofr, low, high = (rates[k] for k in _RATES)
    spread = float((Decimal(str(sofr)) - Decimal(str(effr))) * 100)
    position = "하단 미만" if effr < low else "상단 초과" if effr > high else "범위 안"
    received = datetime.fromtimestamp(rates["received_ms"]/1000, timezone.utc)
    stamp = received.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    metrics = dict(rates, spread_bps=spread)
    evidence = [
        f'뉴욕 연방준비은행 · 뉴욕 기준 적용일 {rates["effective_date"]} · 서버 수신 {stamp}',
        f"실효 연방기금금리(EFFR) {effr:g}% · 목표 {low:g}~{high:g}% · {position}",
        f"담보부 익일물 금리(SOFR) {sofr:g}% · SOFR에서 EFFR를 뺀 차이 {spread:+g}bp",
        f'수정 여부 · EFFR {_LABELS[rates["effr_revision"]]} · SOFR {_LABELS[rates["sofr_revision"]]}',
    ]
    counter = ["두 시장은 담보와 거래 참여자가 달라 금리 차이만으로 BTC 자금 흐름을 판정할 수 없습니다.",
               "수정 표시가 비어 있어도 향후 정정 가능성이 있습니다."]
    scenarios = [f"다음 적용일의 금리 차이가 {spread:+g}bp보다 커지면 국채 담보 수급과 거래량을 대조합니다.",
                 "EFFR가 목표 범위를 벗어나면 연준의 정책 결정과 해당 적용일의 정정 공지를 확인합니다."]
    missing = ["공식 발표 시각과 전체 수정 이력", "발표 전 시장 예상치", "같은 시점의 BTC 반응"]
    if base["family"] == "NEWS" and base["status"] == "PARTIAL":
        metrics.update(base["metrics"])
        evidence.extend(base["evidence"])
        counter.extend(base["counter"])
        scenarios.extend(base["scenarios"])
    else:
        missing.append("검증된 통화정책·물가 관련 RSS 제목")
    return finding(f'뉴욕 연은 {rates["effective_date"]} 적용 · EFFR {effr:g}% · SOFR {sofr:g}% · 차이 {spread:+g}bp',
                   metrics=metrics, evidence=evidence, counter=counter, scenarios=scenarios,
                   invalid_if=["수신 후 2시간 또는 적용일 기준 뉴욕 현지 5일이 지나면 새 자료가 필요합니다.",
                               "정정 또는 적용일 변경 시 두 금리와 목표 범위를 다시 대조합니다."],
                   uncertainty="적용일과 수신 시각만 확인했습니다. 실제 발표 시각과 BTC 가격 영향은 미확인입니다.",
                   missing=missing, family="MACRO", status="PARTIAL")
