"""A single post-close Bybit linear BTCUSDT book, never an executable quote.

Keep the ten source pairs as fixed-point strings so the original snapshot can
be checked and the numbers recomputed at the meeting's own cutoff. Provider
update IDs and any unrelated fields stay outside the research journal.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
from agents.paper_room import LOOKBACK


URL = "https://api.bybit.com/v5/market/orderbook?category=linear&symbol=BTCUSDT&limit=5"
_FIELDS = {"source", "symbol", "snapshot_ms", "provider_ms", "received_ms", "bids", "asks"}
_KST = timezone(timedelta(hours=9))
_EXCHANGE_LAG = 5_000
_RECEIPT_LAG = 10_000
# Bounded precision keeps consecutive prices distinguishable in the JSON
# metrics too. These are input limits, not assumptions about a venue tick.
_AMOUNT = re.compile(r"(?:0|[1-9][0-9]{0,7})(?:[.][0-9]{1,6})?")


def _positive(value):
    return type(value) is str and _AMOUNT.fullmatch(value) is not None and Decimal(value) > 0


def _side(rows, *, bids):
    if type(rows) is not list or len(rows) != 5:
        return False
    previous = None
    for pair in rows:
        if type(pair) is not list or len(pair) != 2 or not all(map(_positive, pair)):
            return False
        price = Decimal(pair[0])
        if previous is not None and (price >= previous if bids else price <= previous):
            return False
        previous = price
    return True


def valid(receipt, close_ms, asof_ms):
    """Even a late-in-slot meeting may cite the first snapshot, with its actual time."""
    if (type(receipt) is not dict or receipt.keys() != _FIELDS
            or receipt["source"] != "BYBIT" or receipt["symbol"] != "BTCUSDT"):
        return False
    snapshot, provider, received = (receipt[k] for k in ("snapshot_ms", "provider_ms", "received_ms"))
    if (not all(type(t) is int and 10**12 <= t < 10**13
                for t in (close_ms, snapshot, provider, received, asof_ms))
            or close_ms % I != 0 or not close_ms <= snapshot <= provider <= received <= asof_ms < close_ms + I
            or provider - snapshot > _EXCHANGE_LAG or received - provider > _RECEIPT_LAG):
        return False
    bids, asks = receipt["bids"], receipt["asks"]
    return (_side(bids, bids=True) and _side(asks, bids=False)
            and Decimal(bids[0][0]) < Decimal(asks[0][0]))


def parse(raw, received_ms):
    """Admit only the exact linear BTC instrument from the fixed public URL."""
    if (type(raw) is not dict or type(raw.get("retCode")) is not int or raw["retCode"] != 0
            or type(raw.get("result")) is not dict or type(received_ms) is not int):
        raise ValueError("INVALID_DEPTH")
    result = raw["result"]
    close = received_ms // I * I
    receipt = dict(source="BYBIT", symbol=result.get("s"), snapshot_ms=result.get("ts"),
                   provider_ms=raw.get("time"), received_ms=received_ms,
                   bids=result.get("b"), asks=result.get("a"))
    if (result.get("category", "linear") != "linear" or result.get("symbol", "BTCUSDT") != "BTCUSDT"
            or not valid(receipt, close, received_ms)):
        raise ValueError("INVALID_DEPTH")
    # The matching engine and snapshot service need not have identical
    # timestamps. If supplied, the engine clock must corroborate the slot.
    if "cts" in result:
        engine = result["cts"]
        if (type(engine) is not int or not close <= engine <= receipt["provider_ms"]
                or abs(engine - receipt["snapshot_ms"]) > _EXCHANGE_LAG):
            raise ValueError("INVALID_DEPTH")
    for key in ("bids", "asks"):
        receipt[key] = [pair.copy() for pair in receipt[key]]
    return receipt


def calculate(obs, base):
    """Supplement verified FLOW evidence only, without changing a vote."""
    if (obs.get("agent") != "FLOW" or obs.get("status") != "CURRENT" or obs.get("source") != "BYBIT"
            or obs.get("symbol") != "BTCUSDT" or base.get("direction") != "WAIT"
            or base.get("status") not in ("PARTIAL", "INSUFFICIENT")):
        return base
    data = obs["inputs"].get("depth")
    if not valid(data, obs.get("close_ms"), obs.get("asof_ms")):
        return base
    missing = [v for v in base["missing"] if v != "호가와 스프레드"]
    if base["status"] == "INSUFFICIENT":
        # A zero historical volume average precludes a ratio, not a quote.
        # A truncated or missing frame must still abstain.
        bars = obs["inputs"].get("bars")
        if (type(bars) is not list or len(bars) < LOOKBACK
                or not all(b["volume"] == 0 for b in bars[-21:-1])):
            return base
        missing.extend(["매수·매도별 체결", "미결제약정·펀딩·청산"])
    elif base["family"] != "VOLUME":
        return base

    bids, asks = data["bids"], data["asks"]
    bid, ask = Decimal(bids[0][0]), Decimal(asks[0][0])
    spread = ask - bid
    bps = 20_000 * spread / (bid + ask)
    buy = sum(Decimal(qty) for _, qty in bids)
    sell = sum(Decimal(qty) for _, qty in asks)
    imbalance = 100 * (buy - sell) / (buy + sell)
    metrics = {k: data[k] for k in ("source", "symbol", "snapshot_ms", "provider_ms", "received_ms")}
    metrics.update(levels=5, best_bid=float(bid), best_ask=float(ask), spread=float(spread),
                   spread_bps=float(bps), bid_btc=float(buy), ask_btc=float(sell), imbalance_pct=float(imbalance))
    stamp = data["snapshot_ms"]
    time = datetime.fromtimestamp(stamp // 1000, _KST).strftime("%Y-%m-%d %H:%M:%S")
    evidence = (f"Bybit BTCUSDT 무기한 {time}.{stamp % 1000:03d} KST 한 시점의 5단계 호가에서 "
                f"최우선 매수 {bid:f}, 매도 {ask:f} USDT입니다. "
                f"스프레드는 {spread:f} USDT로 중간가 대비 {bps:.6g}bp입니다. "
                f"잔량은 매수 {buy:f} BTC, 매도 {sell:f} BTC로 양쪽 합계 대비 불균형은 {imbalance:+.6g}%입니다.")
    counters = list(base["counter"])
    if "prints" in base["metrics"]:
        counters[0] = "표본 밖 체결을 포함하면 수급 방향이 달라질 수 있습니다. 체결만으로 당시 호가 잔량은 확인할 수 없습니다."
    return dict(base, status="PARTIAL", direction="WAIT", family="VOLUME",
                summary="Bybit BTCUSDT 무기한 수급 관측",
                metrics=dict(base["metrics"], depth=metrics), evidence=[*base["evidence"], evidence],
                counter=["호가는 취소되거나 바뀔 수 있고 잔량 차이로 체결 방향이나 주문 의도를 알 수 없습니다.",
                         *counters],
                scenarios=["다른 시각의 호가와 체결 자료를 확보하면 잔량 차이가 유지되는지 비교합니다."],
                invalid_if=[*base["invalid_if"], "호가 시각과 수신 순서 또는 5단계 가격 정렬이 어긋나면 제외합니다."],
                uncertainty="마감 후 관측한 호가 한 건입니다. 봉 마감 호가나 현재가를 뜻하지 않습니다. " + base["uncertainty"],
                missing=[*missing, "5단계 밖 호가와 잔량 변화 이력"])
