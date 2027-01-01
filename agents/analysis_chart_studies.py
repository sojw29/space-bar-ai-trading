"""Follow-up calculations on a frozen CHART round, separate from the registered strategy."""
from decimal import Decimal, localcontext
from math import isfinite

from agents.analysis_team import Agent, calculate
from agents.atlas import calculate_atr, calculate_rsi
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import LOOKBACK


# Minimum number of complete UTC buckets for each follow-up calculation.
CLOSED_STUDIES = {"rsi": 15, "atr": 15, "sma20": 20, "sma50": 50}


def checked_bars(frozen, row):
    """A fresh question still cites the original CHART opinion."""
    # The question is a new calculation, not a stored 5m indicator. Replaying
    # checks OHLC continuity, the close, the input ID and the original metrics.
    agent = Agent("CHART")
    replay = agent.analyze(agent.observe(frozen), calculate)
    if not replay["verifiable"] or replay["opinion_id"] != row["opinion_id"]:
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    return frozen["inputs"]["bars"]


def _trendline(bars):
    """Fit a line to the latest 20 closes, evaluated at the last observed close."""
    with localcontext() as ctx:
        ctx.prec = 48
        prices = [Decimal(str(b["close"])) for b in bars[-20:]]
        mean = sum(prices) / len(prices)
        centre = Decimal(len(prices)-1) / 2
        offsets = [i-centre for i in range(len(prices))]
        slope = sum(x*(p-mean) for x, p in zip(offsets, prices)) / sum(x*x for x in offsets)
        fitted = mean + slope*centre
        gap = prices[-1] - fitted
        return (f"최근 20봉 종가 선형회귀 추세선 · 기울기 {slope.normalize():+.9g} USDT/봉 · "
                f"마지막 봉의 추세선 값 {fitted:.10g} USDT · "
                f"종가 {prices[-1]:f} USDT와 추세선의 차이(종가−추세선) {gap.normalize():+.9g} USDT. "
                "마지막 종가까지 포함한 회귀선으로 이후 가격을 예측하지 않습니다.")


def _breakout(bar, metrics):
    """Use precisely the prior boundaries in CHART's original 5m vote."""
    high, low = metrics["high20"], metrics["low20"]
    close = bar["close"]
    upper = ("종가 상단 돌파" if close > high else
             "상단 돌파 실패" if bar["high"] > high else "상단 미돌파")
    lower = ("종가 하단 이탈" if close < low else
             "하단 이탈 실패" if bar["low"] < low else "하단 미이탈")
    if close > high:
        review = f"다음 종가가 {high:.10g} 이하이면 상단 돌파가 유지되지 않습니다."
    elif close < low:
        review = f"다음 종가가 {low:.10g} 이상이면 하단 이탈이 유지되지 않습니다."
    else:
        review = "종가가 직전 범위 안에 있어 이 봉의 고가·저가만으로 돌파를 확정하지 않습니다."
    return (f"이번 봉을 뺀 직전 20봉의 지지선 {low:.10g}, 저항선 {high:.10g} USDT. "
            f"이번 봉 고가 {bar['high']:.10g}, 저가 {bar['low']:.10g}, 종가 {close:.10g} USDT. "
            f"{upper} · {lower}. {review} 봉 안에서 고가와 저가가 나타난 순서는 알 수 없습니다.")


def _average(span, value):
    if not isfinite(value) or value <= 0:
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    return f"SMA({span}) {value:.10g} USDT"


def latest_studies(frozen, row, requested):
    """Read existing studies after replay. New observations do not enter the vote."""
    bars = checked_bars(frozen, row)
    m = row["metrics"]
    values = {
        "sma20": _average(20, m["sma20"]),
        "sma50": _average(50, m["sma50"]),
        "rsi": f"rsi14 {m['rsi14']:.10g}",
        "atr": f"atr14 {m['atr14']:.10g} USDT",
        "adx": f"ADX(14) {m['adx14']:.10g} · 추세의 강도를 나타내며 방향은 알 수 없습니다.",
        "macd": f"MACD(12,26) {m['macd']:.10g} USDT · 신호선(9) {m['macd_signal9']:.10g} USDT",
        "bands": (f"볼린저밴드(20봉, 표준편차 2배) · 하단 {m['band_lower']:.10g} · "
                  f"중심 {m['sma20']:.10g} · 상단 {m['band_upper']:.10g} USDT"),
        "vwap": (f"20봉 VWAP 근삿값 {m['hlc3_vwap20_proxy']:.10g} USDT · "
                 "봉별 고가·저가·종가의 평균을 거래량으로 가중했습니다."
                 if "hlc3_vwap20_proxy" in m else "최근 20봉의 거래량 합계가 0이라 VWAP 계산을 보류합니다."),
    }
    if "trend" in requested:
        values["trend"] = _trendline(bars)
    if "breakout" in requested:
        values["breakout"] = _breakout(bars[-1], m)
    return LOOKBACK, " · ".join(values[k].rstrip(".") for k in requested)


def closed_studies(frozen, row, count, requested):
    """Read-only follow-up on CHART's original inputs. Never extend a vote's lookback."""
    bars = checked_bars(frozen, row)
    stop = len(bars) - frozen["close_ms"] // INTERVAL_MS % count
    n = min(LOOKBACK, stop // count)
    if n < max(CLOSED_STUDIES[k] for k in requested):
        return n, None
    # Anchor backwards from the last closed UTC boundary. Both ends of the
    # server window can cut through a bucket. ATR needs the entire high/low.
    window = []
    for i in range(stop - n*count, stop, count):
        part = bars[i:i+count]
        window.append(dict(close=part[-1]["close"], high=max(b["high"] for b in part),
                           low=min(b["low"] for b in part)))
    closes = [b["close"] for b in window]
    values = {}
    if "rsi" in requested:
        rsi = calculate_rsi(closes)
        if not isfinite(rsi) or not 0 <= rsi <= 100:
            raise ValueError("RESEARCH_REPLAY_MISMATCH")
        values["rsi"] = f"RSI(14) {rsi:.8g}"
    if "atr" in requested:
        atr = calculate_atr(window)
        if not isfinite(atr) or atr < 0:
            raise ValueError("RESEARCH_REPLAY_MISMATCH")
        values["atr"] = f"ATR(14) {atr:.8g} USDT"
    for key in ("sma20", "sma50"):
        if key in requested:
            # Match _trend's chronological sums, using only the bucket closes.
            span = CLOSED_STUDIES[key]
            values[key] = _average(span, sum(float(c) for c in closes[-span:]) / span)
    return n, " · ".join(values[k] for k in requested)
