"""One public Bybit BTCUSDT perpetual ticker at its original observation time.

The quoted funding rate can change before settlement. This receipt neither
models a charge nor identifies a position, a trade or the direction of a flow.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
from agents.paper_room import LOOKBACK
from agents.public_market_snapshot_v223 import ENDPOINT


URL = ENDPOINT + "BTCUSDT"
_KST = timezone(timedelta(hours=9))
_WINDOW = 8 * 3600 * 1000
_LAG = 10_000
_STAMP = re.compile(r"[1-9][0-9]{12}")
_AMOUNT = re.compile(r"(?:0|[1-9][0-9]{0,7})(?:[.][0-9]{1,6})?")
_VALUE = re.compile(r"(?:0|[1-9][0-9]{0,15})(?:[.][0-9]{1,2})?")
_RATE = re.compile(r"-?0(?:[.][0-9]{1,8})?")
_NUMBERS = dict(mark_price="markPrice", index_price="indexPrice", oi_btc="openInterest",
                oi_value_usdt="openInterestValue", funding_rate="fundingRate", funding_cap="fundingCap")
_META = ("source", "symbol", "provider_ms", "received_ms", "next_funding_ms", "interval_hours")
_FIELDS = set(_META) | _NUMBERS.keys()


def valid(receipt, close_ms, asof_ms):
    """Re-check the exact fixed-point fields at the saved meeting cutoff."""
    if (type(receipt) is not dict or receipt.keys() != _FIELDS
            or receipt["source"] != "BYBIT" or receipt["symbol"] != "BTCUSDT"
            or type(receipt["interval_hours"]) is not int or receipt["interval_hours"] != 8):
        return False
    provider, received, upcoming = (receipt[k] for k in ("provider_ms", "received_ms", "next_funding_ms"))
    if (not all(type(t) is int and 10**12 <= t < 10**13 for t in (close_ms, provider, received, asof_ms, upcoming))
            or close_ms % I or not close_ms <= provider <= received <= asof_ms < close_ms + I
            or received - provider > _LAG or upcoming != (provider // _WINDOW + 1) * _WINDOW):
        return False
    for key in _NUMBERS:
        value = receipt[key]
        if key in ("funding_rate", "funding_cap"):
            if type(value) is not str or not _RATE.fullmatch(value):
                return False
        else:
            pattern = _VALUE if key == "oi_value_usdt" else _AMOUNT
            if type(value) is not str or not pattern.fullmatch(value) or Decimal(value) <= 0:
                return False
    rate, cap = Decimal(receipt["funding_rate"]), Decimal(receipt["funding_cap"])
    # The maximum product uses 28 decimal digits. Check the exact quote and
    # ensure the JSON number displayed in the dashboard preserves its cents.
    implied = Decimal(receipt["mark_price"]) * Decimal(receipt["oi_btc"])
    quoted = Decimal(receipt["oi_value_usdt"])
    return (0 < cap < 1 and abs(rate) <= cap and not (rate.is_zero() and rate.is_signed())
            and abs(implied - quoted) <= Decimal("0.01") and Decimal(str(float(quoted))) == quoted)


def parse(raw, received_ms):
    """Discard unrelated 24h statistics, alternative OI series and quote fields."""
    if (type(raw) is not dict or type(raw.get("retCode")) is not int or raw["retCode"] != 0
            or type(raw.get("result")) is not dict or type(received_ms) is not int):
        raise ValueError("INVALID_PERP")
    result = raw["result"]
    rows = result.get("list")
    if (result.get("category") != "linear" or result.get("symbol", "BTCUSDT") != "BTCUSDT"
            or type(rows) is not list or len(rows) != 1 or type(rows[0]) is not dict):
        raise ValueError("INVALID_PERP")
    row = rows[0]
    upcoming = row.get("nextFundingTime")
    if (row.get("category", "linear") != "linear" or row.get("deliveryTime", "0") != "0"
            or row.get("fundingIntervalHour") != "8" or type(upcoming) is not str or not _STAMP.fullmatch(upcoming)):
        raise ValueError("INVALID_PERP")
    receipt = dict(source="BYBIT", symbol=row.get("symbol"), provider_ms=raw.get("time"),
                   received_ms=received_ms, next_funding_ms=int(upcoming), interval_hours=8,
                   **{key: row.get(name) for key, name in _NUMBERS.items()})
    if not valid(receipt, received_ms // I * I, received_ms):
        raise ValueError("INVALID_PERP")
    return receipt


def calculate(obs, base):
    """Add one time-labelled observation to FLOW, retaining all earlier evidence."""
    if (obs.get("agent") != "FLOW" or obs.get("status") != "CURRENT" or obs.get("source") != "BYBIT"
            or obs.get("symbol") != "BTCUSDT" or base.get("direction") != "WAIT"
            or base.get("status") not in ("PARTIAL", "INSUFFICIENT")):
        return base
    data = obs["inputs"].get("perp")
    if not valid(data, obs.get("close_ms"), obs.get("asof_ms")):
        return base
    missing = [v for v in base["missing"] if v != "미결제약정·펀딩·청산"]
    if base["status"] == "INSUFFICIENT":
        # A zero 20-bar volume baseline does not prevent reading this ticker.
        bars = obs["inputs"].get("bars")
        if (type(bars) is not list or len(bars) < LOOKBACK
                or not all(b["volume"] == 0 for b in bars[-21:-1])):
            return base
        missing.extend(["매수·매도별 체결", "호가와 스프레드"])
    elif base["family"] != "VOLUME":
        return base

    mark, index = Decimal(data["mark_price"]), Decimal(data["index_price"])
    basis = 10_000 * (mark - index) / index
    pct = Decimal(data["funding_rate"]) * 100
    metrics = {k: data[k] for k in _META}
    metrics.update({k: float(data[k]) for k in _NUMBERS})
    metrics.update(funding_pct=float(pct), basis_bps=float(basis))
    stamp = data["provider_ms"]
    time = datetime.fromtimestamp(stamp // 1000, _KST).strftime("%Y-%m-%d %H:%M:%S")
    next_time = datetime.fromtimestamp(data["next_funding_ms"] // 1000, _KST).strftime("%Y-%m-%d %H:%M")
    evidence = (f"Bybit BTCUSDT 무기한 {time}.{stamp % 1000:03d} KST 관측분입니다. "
                f"미결제약정 {data['oi_btc']} BTC, 평가액 {data['oi_value_usdt']} USDT입니다. "
                f"표시가격 {mark:f} USDT의 지수가격 {index:f} USDT 대비 괴리는 {basis:+.6g}bp입니다. "
                f"8시간 펀딩비율은 {pct.normalize():+f}%이며 다음 정산 예정은 {next_time} KST입니다.")
    return dict(base, status="PARTIAL", direction="WAIT", family="VOLUME",
                summary="Bybit BTCUSDT 무기한 수급과 정산 전 펀딩비율",
                metrics=dict(base["metrics"], perp=metrics), evidence=[*base["evidence"], evidence],
                counter=["정산 전 펀딩비율은 바뀔 수 있습니다. 한 시점의 미결제약정으로 증감이나 매매 방향을 알 수 없습니다.",
                         *base["counter"]],
                scenarios=[*base["scenarios"], "다음 관측분이 생기면 미결제약정과 가격 괴리의 변화를 별도로 비교합니다."],
                invalid_if=[*base["invalid_if"], "정산 주기나 표시가격 기준의 미결제약정 평가액을 검증할 수 없으면 제외합니다."],
                uncertainty="펀딩비율은 정산 전 수치로 실제 비용이 확정되지 않았습니다. " + base["uncertainty"],
                missing=[*missing, "미결제약정 변화 이력", "확정 펀딩비율과 정산 이력", "청산 자료"])
