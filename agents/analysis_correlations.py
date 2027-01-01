"""Research-only QUANT comparison of contemporaneous Bybit return series.

The worker receives closes, never HUNTER's ranking or opinion. An independently
verified full receipt stays in the saved frame for subsequent reconciliation.
"""
from decimal import Context, Decimal, localcontext
from math import isfinite
import re

from agents.analysis_peer_receipt import SYMBOLS, valid
from agents.analysis_team import canonical, identity
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I


_COUNT = 20
_FIELDS = {"provider_ms", "received_ms", "source_id", "closes"}
_ERRORS = (ValueError, LookupError, ArithmeticError, AttributeError, TypeError, OSError)


def paired(universe, close, asof):
    """Project just the closes of the admitted, fully closed 21-bar series."""
    if type(universe) is not dict or not universe or not universe.keys() <= set(SYMBOLS):
        raise ValueError("INVALID_PAIR")
    result = {}
    for symbol, peer in universe.items():
        if not valid(peer, "BYBIT", symbol, close, asof):
            raise ValueError("INVALID_PAIR")
        result[symbol] = dict(provider_ms=peer["provider_ms"], received_ms=peer["received_ms"],
                              source_id=identity(peer), closes=[b["close"] for b in peer["bars"]])
    return result


def _centered(closes):
    if (type(closes) is not list or len(closes) != _COUNT + 1
            or not all(type(x) in (int, float) and isfinite(x) and x > 0 for x in closes)):
        raise ValueError("INVALID_PRICES")
    values = [Decimal(str(x)) for x in closes]
    # Subtracting 1 from each ratio leaves Pearson r unchanged. Center on the
    # first ratio before averaging to preserve tiny differences and exact ties.
    ratios = [b/a for a, b in zip(values, values[1:])]
    shifted = [x-ratios[0] for x in ratios]
    mean = sum(shifted) / _COUNT
    return [x-mean for x in shifted]


def _coefficient(left, right):
    product = sum(x*x for x in left) * sum(y*y for y in right)
    if not product:
        return None
    covariance = sum(x*y for x, y in zip(left, right, strict=True))
    value = float(covariance / product.sqrt())
    if not -1 <= value <= 1:
        raise ArithmeticError("INVALID_CORRELATION")
    return value


def _timely(peer, close, asof):
    return (type(peer["received_ms"]) is int and type(peer["provider_ms"]) is int
            and close <= peer["received_ms"] <= asof < close + I
            and close <= peer["provider_ms"] <= min(asof, peer["received_ms"]+1000))


def valid_opinion(row):
    """Check the public result even when the reviewer lacks a private frame."""
    if (row["agent"] != "QUANT" or not {"paired", "bars"} <= row["input_ids"].keys()
            or row["market_status"] != "CURRENT" or row["source"] != "BYBIT" or row["direction"] != "WAIT"):
        return False
    if row["status"] == "ERROR":
        return not row["metrics"]
    items = row["metrics"].get("correlations")
    if (row["status"] != "PARTIAL" or row["family"] != "PRICE"
            or type(items) is not list or not 1 <= len(items) <= len(SYMBOLS)):
        return False
    close, asof = row["close_ms"], row["asof_ms"]
    for item in items:
        if (type(item) is not dict or item.keys() != {
                "symbol", "provider_ms", "received_ms", "start_ms", "end_ms", "samples", "r"}
                or not _timely(item, close, asof)
                or type(item["start_ms"]) is not int or item["start_ms"] != close-_COUNT*I
                or type(item["end_ms"]) is not int or item["end_ms"] != close
                or type(item["samples"]) is not int or item["samples"] != _COUNT
                or item["r"] is not None and (type(item["r"]) is not float or not -1 <= item["r"] <= 1)):
            return False
    names = [item["symbol"] for item in items]
    return names == [s for s in SYMBOLS if s in names]


def calculate(obs, base):
    """Supplement a valid BTC finding, retaining its vote, family and limitations."""
    if (obs["agent"] != "QUANT" or "paired" not in obs["inputs"] or base["status"] != "PARTIAL"
            or obs["status"] != "CURRENT" or obs["source"] != "BYBIT" or obs["symbol"] != "BTCUSDT"):
        return base
    close, asof = obs["close_ms"], obs["asof_ms"]
    pairs = obs["inputs"]["paired"]
    if (type(pairs) is not dict or not pairs or not pairs.keys() <= set(SYMBOLS)
            or type(close) is not int or type(asof) is not int or not close <= asof < close + I):
        raise ValueError("INVALID_PAIR")
    rows, facts, missing = [], [], []
    with localcontext(Context(prec=48)):
        btc = _centered([b["close"] for b in obs["inputs"]["bars"][-(_COUNT+1):]])
        for symbol in SYMBOLS:
            if symbol not in pairs:
                missing.append(f"{symbol} 동시점 5분봉 21개")
                continue
            peer = pairs[symbol]
            if (type(peer) is not dict or peer.keys() != _FIELDS or type(peer["source_id"]) is not str
                    or not re.fullmatch("[a-f0-9]{64}", peer["source_id"])
                    or not _timely(peer, close, asof)):
                raise ValueError("INVALID_PAIR")
            r = _coefficient(btc, _centered(peer["closes"]))
            rows.append(dict(symbol=symbol, provider_ms=peer["provider_ms"], received_ms=peer["received_ms"],
                             start_ms=close-_COUNT*I, end_ms=close, samples=_COUNT, r=r))
            if r is None:
                reason = f"BTCUSDT·{symbol} 중 한쪽 이상의 수익률이 일정해 상관계수를 계산할 수 없습니다."
                missing.append(reason)
                facts.append(reason)
            else:
                facts.append(f"Bybit BTCUSDT·{symbol}의 같은 시각 5분 수익률 20쌍에서 피어슨 상관계수는 {r:+.6g}입니다.")
    return dict(base, metrics=dict(base["metrics"], correlations=rows),
                evidence=[*base["evidence"], *facts], missing=[*base["missing"], *missing],
                counter=[*base["counter"], "최근 100분의 상관계수만으로 인과관계나 다음 가격 방향을 판단할 수 없습니다."],
                invalid_if=[*base["invalid_if"], "마감 시각이 다르거나 확정 종가가 정정되면 상관계수를 다시 검증합니다."])


def check(frame, rows):
    """Link the frozen QUANT projection, observations and published answer.

    Legacy frames can contain a HUNTER universe without a QUANT projection.
    The absence of the new key must never trigger a retrospective calculation.
    """
    try:
        quant = rows["QUANT"]
        inputs = frame["inputs"] if frame is not None else {}
        if "paired" not in inputs:
            if "paired" in quant["input_ids"] or "correlations" in quant["metrics"]:
                raise ValueError()
            return
        digest = identity(inputs["paired"])
        if (frame["source"] != "BYBIT" or frame["symbol"] != "BTCUSDT" or frame["status"] != "CURRENT"
                or quant["frame_id"] != frame["id"] or quant["close_ms"] != frame["close_ms"]
                or quant["asof_ms"] != frame["asof_ms"]
                or rows["HUNTER"]["input_ids"]["universe"] != identity(inputs["universe"])
                or quant["input_ids"]["bars"] != identity(inputs["bars"])
                or quant["input_ids"]["paired"] != digest
                or digest != identity(paired(inputs["universe"], frame["close_ms"], frame["asof_ms"]))):
            raise ValueError()
        if quant["status"] == "ERROR":
            # A timed-out analyst retains references, but cannot gain a result on replay.
            if quant["metrics"] or quant["verifiable"]:
                raise ValueError()
            return
        from agents.analysis_peer_frame import calculate as compute
        from agents.analysis_research_roles import ResearchAgent
        agent = ResearchAgent("QUANT")
        expected = agent.analyze(agent.observe(frame), compute)
        if not expected["verifiable"] or canonical(expected) != canonical(quant):
            raise ValueError()
    except _ERRORS:
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None
