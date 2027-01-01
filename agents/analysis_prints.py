"""One observed subset of public Bybit linear BTCUSDT trades.

Each page stands alone. Do not combine overlapping pages or backdate a
receipt to the candle it describes. Only ordinary executions are retained.
The result describes trade sizes and taker sides, never wallet ownership.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from math import isclose, isfinite
import re
from statistics import median

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I, validate_candles
from agents.paper_room import LOOKBACK


URL = "https://api.bybit.com/v5/market/recent-trade?category=linear&symbol=BTCUSDT&limit=1000"
_FIELDS = {"source", "symbol", "received_ms", "provider_ms", "rows"}
_BOUNDED = _FIELDS | {"min_price", "max_price"}
_CONFIRM = {"confirm_provider_ms", "confirm_received_ms"}
_GAP = _FIELDS - {"rows"} | {"status", "page_count", "first_ms", "last_ms"}
_ID = re.compile(r"[a-zA-Z0-9_-]{1,128}")
_STAMP = re.compile(r"[1-9][0-9]{12}")
# Bounded fixed-point text. At most 1,000 quantities fit exactly in the
# default Decimal context, including fractional BTC.
_AMOUNT = re.compile(r"(?:0|[1-9][0-9]{0,11})(?:[.][0-9]{1,12})?")
_SCOPE = "직전 5분봉의 블록거래 제외 공개 체결 일부입니다. 전체 체결 내역은 확인되지 않았습니다."
_INVALID_IF = "자료의 수신 시각이 회의 기준을 넘거나 마감 봉이 달라지면 표본을 폐기합니다."


def _positive(value):
    return type(value) is str and _AMOUNT.fullmatch(value) is not None and Decimal(value) > 0


def _clock(close, provider, received, cutoff):
    return (all(type(t) is int and 10**12 <= t < 10**13 for t in (close, provider, received, cutoff))
            and close % I == 0 and close <= provider <= received <= cutoff < close + I)


def split_page(raw, received_ms):
    """Check all rows. Keep only price extrema of the actual retained sample.

    Same-millisecond fills can legitimately have identical side and size.
    Deduplicate by ephemeral execution ID only. Conflicting copies invalidate
    the entire page. Separate trades before and since the latest boundary.
    The latter are provisional, never a meeting input on their own.
    """
    if (type(raw) is not dict or type(raw.get("retCode")) is not int or raw["retCode"] != 0
            or type(raw.get("result")) is not dict or type(received_ms) is not int):
        raise ValueError("INVALID_PRINTS")
    result, provider = raw["result"], raw.get("time")
    close = received_ms // I * I
    page = result.get("list")
    if (not _clock(close, provider, received_ms, received_ms) or result.get("category") != "linear"
            or result.get("symbol", "BTCUSDT") != "BTCUSDT"
            or type(page) is not list or len(page) > 1000):
        raise ValueError("INVALID_PRINTS")
    seen, latest = {}, provider
    closed, active = [], []
    for item in page:
        if type(item) is not dict:
            raise ValueError("INVALID_PRINTS")
        key, stamp = item.get("execId"), item.get("time")
        side, size, price = item.get("side"), item.get("size"), item.get("price")
        block = item.get("isBlockTrade")
        if (item.get("symbol") != "BTCUSDT" or item.get("category", "linear") != "linear"
                or type(key) is not str or not _ID.fullmatch(key)
                or type(stamp) is not str or not _STAMP.fullmatch(stamp)
                or side not in ("Buy", "Sell") or type(block) is not bool
                or not _positive(price) or not _positive(size)):
            raise ValueError("INVALID_PRINTS")
        stamp = int(stamp)
        facts = (stamp, side, price, size, block)
        if stamp > latest or (key in seen and seen[key] != facts):
            raise ValueError("INVALID_PRINTS")
        latest = stamp
        if key not in seen and close - I <= stamp and not block:
            bucket = closed if stamp < close else active
            bucket.append(([stamp, side, size], price))
        seen[key] = facts

    def receipt(bucket):
        if not bucket:
            return None
        rows, prices = zip(*bucket)
        return dict(source="BYBIT", symbol="BTCUSDT", received_ms=received_ms, provider_ms=provider,
                    rows=list(rows), min_price=min(prices, key=Decimal), max_price=max(prices, key=Decimal))

    return receipt(closed), receipt(active)


def parse(raw, received_ms):
    """Existing callers see only trades of the already closed candle."""
    closed, _ = split_page(raw, received_ms)
    if not closed:
        raise ValueError("EMPTY_PRINTS")
    return closed


def confirm(provisional, close, provider, received):
    """Mark the later successful page check. Never change the sample clock."""
    if type(provisional) is not dict or provisional.keys() != _BOUNDED:
        return None
    row = dict(provisional, confirm_provider_ms=provider, confirm_received_ms=received)
    return row if valid(row, close, received) else None


def valid_gap(gap, close, cutoff):
    """A page range can explain a missing sample, never measure candle activity."""
    if (type(gap) is not dict or gap.keys() != _GAP or gap["status"] != "NO_CLOSED_PRINTS"
            or gap["source"] != "BYBIT" or gap["symbol"] != "BTCUSDT"
            or not _clock(close, gap["provider_ms"], gap["received_ms"], cutoff)):
        return False
    n, first, last = gap["page_count"], gap["first_ms"], gap["last_ms"]
    if type(n) is not int or not 0 <= n <= 1000:
        return False
    if not n:
        return first is None and last is None
    return (type(first) is int and type(last) is int and 10**12 <= first <= last <= gap["provider_ms"]
            and (n > 1 or first == last))


def gap_label(gap, close):
    """Format a validated response, including duplicates and block-trade rows."""
    n = gap["page_count"]
    if not n:
        reason = "조회 목록이 비었습니다"
    elif gap["first_ms"] >= close:
        reason = f"조회한 {n}행이 모두 다음 봉에 속합니다"
    elif gap["last_ms"] < close - I:
        reason = f"조회한 {n}행이 모두 대상 봉보다 앞섭니다"
    else:
        reason = f"조회한 {n}행에 직전 봉의 일반 체결이 없습니다"
    return f"Bybit BTCUSDT · {reason}"


def _gap(obs, base):
    gap, close = obs["inputs"]["trade_gap"], obs["close_ms"]
    if "trades" in obs["inputs"] or not valid_gap(gap, close, obs["asof_ms"]):
        raise ValueError("INVALID_PRINTS")
    received = datetime.fromtimestamp(gap["received_ms"]/1000, timezone(timedelta(hours=9)))
    detail = f"{gap_label(gap, close)}. 서버 수신 {received:%Y-%m-%d %H:%M:%S} KST."
    return dict(base, summary="직전 5분봉의 일반 체결 표본을 확보하지 못했습니다.",
                missing=[detail + " 해당 봉에 거래가 없었다는 뜻은 아닙니다.", *base["missing"]])


def _sample_clock(sample, close, cutoff):
    provider, received = sample["provider_ms"], sample["received_ms"]
    if "confirm_provider_ms" not in sample:
        return _clock(close, provider, received, cutoff)
    return (_clock(close, sample["confirm_provider_ms"], sample["confirm_received_ms"], cutoff)
            and _clock(close-I, provider, received, received))


def valid(receipt, close_ms, asof_ms):
    """Check the compact receipt again at the original meeting cutoff."""
    if (type(receipt) is not dict or receipt.keys() not in (_FIELDS, _BOUNDED, _BOUNDED | _CONFIRM)
            or receipt["source"] != "BYBIT" or receipt["symbol"] != "BTCUSDT"
            or not _sample_clock(receipt, close_ms, asof_ms)):
        return False
    rows = receipt["rows"]
    if type(rows) is not list or not 1 <= len(rows) <= 1000:
        return False
    if "min_price" in receipt:
        low, high = receipt["min_price"], receipt["max_price"]
        if not _positive(low) or not _positive(high) or Decimal(low) > Decimal(high):
            return False
        if len(rows) == 1 and Decimal(low) != Decimal(high):
            return False
    latest = min(close_ms - 1, receipt["provider_ms"])
    for row in rows:
        if (type(row) is not list or len(row) != 3 or type(row[0]) is not int
                or not close_ms - I <= row[0] <= latest
                or row[1] not in ("Buy", "Sell") or not _positive(row[2])):
            return False
        latest = row[0]
    return True


def valid_metrics(agent, sample, close, cutoff):
    """Check the public summary without exposing a worker's individual trades."""
    if type(sample) is not dict or agent not in ("WHALE", "FLOW"):
        return False
    fields = _FIELDS - {"rows"} | {"first_ms", "last_ms", "count", "volume_btc"}
    if agent == "WHALE":
        fields.update(("median_btc", "p99_btc", "max_btc"))
    else:
        fields.update(("buy_count", "sell_count", "buy_btc", "sell_btc"))
    if (sample.keys() not in (fields, fields | _CONFIRM)
            or sample["source"] != "BYBIT" or sample["symbol"] != "BTCUSDT"
            or not _sample_clock(sample, close, cutoff)):
        return False
    first, last, n = sample["first_ms"], sample["last_ms"], sample["count"]
    if (any(type(x) is not int for x in (first, last, n))
            or not close-I <= first <= last <= min(close-1, sample["provider_ms"])
            or not 1 <= n <= 1000 or (n == 1 and first != last)):
        return False
    for key in fields:
        if key.endswith("_btc"):
            amount = sample[key]
            if type(amount) not in (int, float) or not 0 <= amount <= 1e15:
                return False
    volume = sample["volume_btc"]
    if agent == "WHALE":
        return n >= 100 and 0 < sample["median_btc"] <= sample["p99_btc"] <= sample["max_btc"] <= volume
    buys, sells = sample["buy_count"], sample["sell_count"]
    buy, sell = sample["buy_btc"], sample["sell_btc"]
    return (type(buys) is int and type(sells) is int and buys >= 0 and sells >= 0
            and buys + sells == n and (buys == 0) == (buy == 0) and (sells == 0) == (sell == 0)
            and volume > 0 and isclose(buy + sell, volume, rel_tol=1e-10))


def matches_bar(receipt, close_ms, bar):
    """Reconcile a validated sample with the same closed BTC candle."""
    try:
        if (type(bar["timestamp_ms"]) is not int or bar["timestamp_ms"] + I != close_ms
                or type(bar["volume"]) not in (int, float) or not isfinite(bar["volume"])
                or sum(Decimal(r[2]) for r in receipt["rows"]) > Decimal(str(bar["volume"]))):
            return False
        if "min_price" not in receipt:
            # Saved compact receipts predate price bounds. Never infer them.
            return True
        validate_candles([bar], now=datetime.fromtimestamp(close_ms//1000, timezone.utc), min_bars=1)
        return (Decimal(str(bar["low"])) <= Decimal(receipt["min_price"])
                <= Decimal(receipt["max_price"]) <= Decimal(str(bar["high"])))
    except (LookupError, ArithmeticError, OSError, ValueError, TypeError):
        return False


def _whale(base, sample, sizes, evidence):
    # Below 100 observations the nearest-rank p99 is necessarily the maximum.
    n = len(sizes)
    if n < 100:
        return dict(base, missing=[f"직전 5분봉에서 {n}건만 관측했습니다. 99백분위 비교에는 100건 이상이 필요합니다.",
                                   *base["missing"]])
    ordered = sorted(sizes)
    center = median(ordered)
    p99 = ordered[(99*n - 1) // 100]  # one-based ceil(0.99*n)
    maximum = ordered[-1]
    sample.update(median_btc=float(center), p99_btc=float(p99), max_btc=float(maximum))
    return dict(base, status="PARTIAL", family="VOLUME", direction="WAIT",
                summary="Bybit BTCUSDT 체결 크기 분포 · 직전 봉 일부",
                metrics=dict(prints=sample),
                evidence=[f"{evidence} 중앙값 {center:f} BTC, 99백분위 {p99:f} BTC, 최대 {maximum:f} BTC입니다."],
                counter=["큰 체결 한 건으로 특정 투자자나 거래 의도, 거래소 입출금을 확인할 수 없습니다."],
                scenarios=["새 표본을 받으면 별도로 크기 분포를 계산합니다. 겹치는 조회 결과는 합산하지 않습니다."],
                invalid_if=[_INVALID_IF], uncertainty=_SCOPE + " 온체인 이동 자료는 없습니다.",
                missing=[*base["missing"], "5분봉 전체 체결 내역"])


def _flow(base, sample, sizes, evidence, rows):
    buys = [size for row, size in zip(rows, sizes) if row[1] == "Buy"]
    buy = sum(buys, Decimal(0))
    sell = sum(sizes) - buy
    n_buy, n_sell = len(buys), len(sizes) - len(buys)
    sample.update(buy_count=n_buy, sell_count=n_sell, buy_btc=float(buy), sell_btc=float(sell))
    missing = [k for k in base["missing"] if k != "매수·매도별 체결"]
    return dict(base, summary="BTCUSDT 거래량과 직전 봉 일부의 테이커 방향",
                metrics=dict(base["metrics"], prints=sample),
                evidence=[*base["evidence"], f"{evidence} 테이커 매수 {n_buy}건 {buy:f} BTC, "
                          f"매도 {n_sell}건 {sell:f} BTC입니다."],
                counter=["표본 밖 체결을 포함하면 수급 방향이 달라질 수 있습니다. 호가 잔량과 매매 의도는 알 수 없습니다.",
                         *base["counter"]],
                scenarios=["전체 체결과 같은 시각의 호가 자료를 확보하면 관측한 방향과 비교합니다."],
                invalid_if=[*base["invalid_if"], _INVALID_IF],
                uncertainty=_SCOPE + " " + base["uncertainty"], missing=["5분봉 전체 매수·매도별 체결", *missing])


def calculate(obs, base):
    """Enrich two roles only, preserving prior evidence and abstentions."""
    role = obs.get("agent")
    if (role not in ("WHALE", "FLOW") or obs.get("status") != "CURRENT"
            or obs.get("source") != "BYBIT" or obs.get("symbol") != "BTCUSDT"
            or base.get("direction") != "WAIT"
            or (role == "WHALE" and base["status"] != "INSUFFICIENT")
            or base["status"] == "ERROR"):
        return base
    if role == "WHALE" and "trade_gap" in obs["inputs"]:
        return _gap(obs, base)
    receipt = obs["inputs"].get("trades")
    if not valid(receipt, obs.get("close_ms"), obs.get("asof_ms")):
        return base
    if role == "FLOW":
        # Older rounds must reproduce their abstention byte for byte. New
        # samples have an independent price and size check even without a ratio.
        bounded = "min_price" in receipt
        bars = obs["inputs"].get("bars")
        if bounded and (type(bars) is not list or len(bars) < LOOKBACK
                        or not matches_bar(receipt, obs["close_ms"], bars[-1])):
            return base
        if bounded and base["status"] == "INSUFFICIENT" and all(b["volume"] == 0 for b in bars[-21:-1]):
            base = dict(base, status="PARTIAL", family="VOLUME", metrics={"volume": bars[-1]["volume"]},
                        evidence=["직전 20봉 평균 거래량이 0이어서 거래량 배수는 계산하지 않았습니다."],
                        missing=[*base["missing"], "호가와 스프레드", "미결제약정·펀딩·청산"],
                        uncertainty="표본의 매수와 매도만 구분합니다. 거래량 추세는 확인할 수 없습니다.")
        elif base["status"] != "PARTIAL" or base["family"] != "VOLUME":
            return base
    rows = receipt["rows"]
    sizes = [Decimal(row[2]) for row in rows]
    volume = sum(sizes)
    sample = dict(source="BYBIT", symbol="BTCUSDT", received_ms=receipt["received_ms"],
                  provider_ms=receipt["provider_ms"], first_ms=rows[-1][0], last_ms=rows[0][0],
                  count=len(rows), volume_btc=float(volume))
    evidence = f"Bybit BTCUSDT 직전 5분봉 일부 {len(rows)}건, {volume:f} BTC를 관측했습니다."
    if "confirm_provider_ms" in receipt:
        sample.update(confirm_provider_ms=receipt["confirm_provider_ms"],
                      confirm_received_ms=receipt["confirm_received_ms"])
        evidence += " 마감 후 조회에 해당 봉의 일반 체결이 없어 마감 전 수신한 단일 표본을 확정봉과 대조했습니다."
    if role == "WHALE":
        return _whale(base, sample, sizes, evidence)
    return _flow(base, sample, sizes, evidence, rows)
