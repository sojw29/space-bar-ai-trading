"""Closed-bar research for five specialists. No orders, network, fitting or cost assumptions.

The server frame currently verifies only BTCUSDT five-minute candles for these
roles. It supplies no authenticated book, wider universe or independent holdout.
Price-derived observations share a family, regardless of the number of studies.
"""
from datetime import datetime, timezone
from math import isfinite
from statistics import fmean, pstdev, stdev

from agents.analysis_team import finding, unavailable
from agents.atlas import analyze_volume, calculate_atr, calculate_ema, calculate_rsi
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, validate_candles
from agents.paper_room import LOOKBACK
from agents.tester import calculate_adx, ema


def _pct(start, end):
    ratio = end / start
    if not isfinite(ratio) or ratio <= 0:
        raise ArithmeticError("INVALID_PRICE_RATIO")
    return 100 * (ratio - 1)


def _trend(bars):
    # Match V26's strict order, chronological sums and unrounded comparisons.
    prices = [float(b["close"]) for b in bars[-50:]]
    fast, slow = sum(prices[-20:]) / 20, sum(prices) / 50
    side = "LONG" if prices[-1] > fast > slow else "SHORT" if prices[-1] < fast < slow else "WAIT"
    return fast, slow, side


def _bounds(bars):
    prior = bars[-21:-1]
    return min(b["low"] for b in prior), max(b["high"] for b in prior)


def _chart(bars):
    # Seed the recursive indicators from the same 55-bar window as the UI.
    window = bars[-LOOKBACK:]
    closes = [b["close"] for b in window]
    close = closes[-1]
    fast, slow, trend = _trend(window)
    low, high = _bounds(window)
    breakout = "LONG" if close > high else "SHORT" if close < low else "WAIT"
    direction = trend if trend == breakout else "WAIT"
    fast_ema, slow_ema = ema(closes, 12), ema(closes, 26)
    macd = [fast_ema[i] - slow_ema[i] for i in range(25, len(window))]
    width = 2 * pstdev(closes[-20:])
    metrics = dict(close=close, sma20=fast, sma50=slow, low20=low, high20=high,
                   rsi14=calculate_rsi(closes), atr14=calculate_atr(window),
                   adx14=calculate_adx(window)[-1], macd=macd[-1],
                   macd_signal9=calculate_ema(macd, 9), band_lower=fast-width, band_upper=fast+width,
                   momentum5_pct=_pct(closes[-6], close))
    # OHLCV supplies no individual trade prices. Label this HLC3 proxy explicitly.
    total = sum(b["volume"] for b in window[-20:])
    if total > 0:
        metrics["hlc3_vwap20_proxy"] = sum(
            ((b["high"] + b["low"] + b["close"]) / 3) * b["volume"] for b in window[-20:]
        ) / total
    # Last fully closed UTC-aligned 15m, 1h and 4h bars only. Omit any partial bucket.
    close_ms = bars[-1]["timestamp_ms"] + INTERVAL_MS
    for count, label in ((3, "15m"), (12, "1h"), (48, "4h")):
        end = len(bars) - (close_ms // INTERVAL_MS) % count
        if end >= count:
            metrics[f"change_{label}_pct"] = _pct(bars[end-count]["open"], bars[end-1]["close"])
            metrics[f"close_{label}_ms"] = bars[end-1]["timestamp_ms"] + INTERVAL_MS
    label = {"LONG": "상승 추세와 상단 돌파 일치", "SHORT": "하락 추세와 하단 이탈 일치",
             "WAIT": "추세와 돌파의 동시 확인 보류"}[direction]
    return finding(label, family="PRICE", direction=direction, metrics=metrics,
                   evidence=[f"종가 {close:.9g}, 20봉 평균 {fast:.9g}, 50봉 평균 {slow:.9g}입니다.",
                             f"현재 봉을 제외한 직전 20봉의 범위는 {low:.9g}~{high:.9g}입니다."],
                   counter=[f"5봉 변화율은 {metrics['momentum5_pct']:+.5g}%입니다. 추세와 돌파 모두 같은 종가를 씁니다."],
                   scenarios=[f"종가가 {high:.9g} 위에서 정배열을 유지하거나 {low:.9g} 아래에서 역배열을 보이는지 확인합니다."],
                   invalid_if=["종가가 이전 범위로 돌아오거나 두 평균선의 배열이 바뀌면 재검토합니다."],
                   uncertainty="두 가격 조건은 하나의 연구 신호입니다. " +
                   ("거래량 가중가격은 봉별 고가·저가·종가 평균을 쓴 근삿값입니다." if total > 0
                    else "거래량이 0이라 거래량 가중가격은 산출하지 않았습니다."))


def _completed_cases(bars):
    """Each 55-bar signal at i skips i+1 then measures i+2 open to i+7 close.

    Match Agent.evaluate at the signal's close time. Sample every eight bars
    from the first eligible close so adding data never shifts old cases. The
    outcome windows do not overlap, although the indicator histories do.
    """
    for i in range(LOOKBACK-1, len(bars)-7, 8):
        window = bars[i-LOOKBACK+1:i+1]
        yield window, _pct(bars[i+2]["open"], bars[i+7]["close"])


def _quant(bars):
    prices = [b["close"] for b in bars]
    moves = [_pct(a, b) for a, b in zip(prices, prices[1:])]
    peak, drawdown = prices[0], 0.
    for price in prices:
        peak = max(peak, price)
        drawdown = max(drawdown, -_pct(peak, price))
    state = _trend(bars)[2]
    similar = [move for sample, move in _completed_cases(bars) if _trend(sample)[2] == state]
    metrics = dict(samples=len(moves), mean_pct=fmean(moves), sample_sd_pct=stdev(moves),
                   max_drawdown_pct=drawdown, matched_cases=len(similar))
    evidence = [f"5분 수익률 {len(moves)}개에서 평균 {metrics['mean_pct']:+.5g}%, "
                f"표본 표준편차 {metrics['sample_sd_pct']:.5g}%를 관측했습니다."]
    if similar:
        metrics.update(matched_mean_pct=fmean(similar), matched_worst_pct=min(similar))
        evidence.append(f"같은 이동평균 배열 {len(similar)}건에서 한 봉을 건너뛴 뒤 "
                        f"6봉 평균 가격 변화는 {metrics['matched_mean_pct']:+.5g}%입니다.")
    return finding(f"이동평균 배열이 같은 과거 구간 {len(similar)}건", family="PRICE", metrics=metrics,
                   evidence=evidence, counter=[f"종가 기준 최대 낙폭은 {drawdown:.5g}%입니다. 지표 계산 기간은 서로 겹칩니다."],
                   scenarios=["같은 배열에서 관측한 변화율을 별도 기간의 결과와 비교합니다."],
                   invalid_if=["평가 종료 전 자료가 포함되거나 이동평균 배열이 달라지면 표본을 다시 선정합니다."],
                   uncertainty="과거 가격 변화만 관측했으며 미래 수익 확률을 추정하지 않았습니다.",
                   missing=["독립 검증 구간", "비용 차감 성과"], status="PARTIAL")


def _setup(bars):
    """Fixed hypotheses: upper breakout, or failed lower breakout back inside the range."""
    low, high = _bounds(bars)
    last = bars[-1]
    if last["close"] > high:
        return "breakout"
    if last["low"] < low < last["close"] < high:
        return "recovery"
    return "wait"


def _strategy(bars):
    low, high = _bounds(bars)
    groups = {"breakout": [], "recovery": []}
    for window, move in _completed_cases(bars):
        setup = _setup(window)
        if setup in groups:
            groups[setup].append(move)
    metrics = dict(low20=low, high20=high, close=bars[-1]["close"], horizon_bars=6, skipped_bars=1)
    for key, changes in groups.items():
        metrics[f"{key}_cases"] = len(changes)
        if changes:
            metrics[f"{key}_mean_pct"] = fmean(changes)
    summary = {"breakout": "상단 돌파 가설 검토", "recovery": "하단 이탈 후 복귀 가설 검토",
               "wait": "두 가설 모두 조건 미충족"}[_setup(bars)]
    return finding(summary, family="PRICE", metrics=metrics, status="PARTIAL",
                   evidence=[f"직전 20봉 범위 {low:.9g}~{high:.9g}, 현재 저가 {bars[-1]['low']:.9g}, "
                             f"종가 {bars[-1]['close']:.9g}입니다."],
                   counter=[f"과거 평가 가능 구간은 돌파 {len(groups['breakout'])}건, 복귀 {len(groups['recovery'])}건입니다. "
                            "비용과 독립 검증 결과가 없어 우열을 정할 수 없습니다."],
                   scenarios=[f"종가가 {high:.9g}을 넘거나 저가가 {low:.9g} 밑으로 내려간 뒤 종가가 범위 안에 복귀하면 "
                              "한 봉을 건너뛰고 이후 6봉의 시가 대비 종가를 비교합니다."],
                   invalid_if=[f"돌파 후 종가가 {high:.9g} 이하로 돌아오거나 복귀 후 {low:.9g} 이하로 밀리면 가설을 재검토합니다.",
                               "평가가 끝나기 전에 가설을 수정하거나 지표에 평가 대상 봉을 섞으면 비교를 폐기합니다."],
                   missing=["독립 검증 구간", "수수료·슬리피지 자료"],
                   uncertainty="가설별 가격 변화를 기술하며 체결이나 전략 승격은 수행하지 않습니다.")


def _flow(bars):
    ratio = analyze_volume(bars)
    if ratio is None:
        return unavailable("직전 20봉 평균 거래량이 0이라 배수를 계산할 수 없습니다.")
    latest = bars[-1]
    mean = sum(b["volume"] for b in bars[-21:-1]) / 20
    body = _pct(latest["open"], latest["close"])
    return finding("거래량 변화만 관측 가능", family="VOLUME", status="PARTIAL",
                   metrics=dict(volume=latest["volume"], prior_mean20=mean, volume_ratio=ratio, body_pct=body),
                   evidence=[f"현재 거래량 {latest['volume']:.8g}은 직전 20봉 평균 {mean:.8g}의 {ratio:.6g}배입니다."],
                   counter=[f"시가 대비 종가 변화 {body:+.5g}%만으로 매수·매도 체결량을 나눌 수 없습니다."],
                   scenarios=["동일 시점의 체결 방향과 호가 자료가 도착하면 거래량 변화와 대조합니다."],
                   invalid_if=["거래량 단위가 바뀌거나 비교 기간에 누락된 봉이 발견되면 배수를 폐기합니다."],
                   missing=["매수·매도별 체결", "호가와 스프레드", "미결제약정·펀딩·청산"],
                   uncertainty="거래량 배수만으로 유동성이나 매수 우위를 판정할 수 없습니다.")


def _hunter(bars):
    ratio = analyze_volume(bars)
    if ratio is None:
        return unavailable("거래량 비교 기준이 없어 후보를 평가할 수 없습니다.")
    # Apply the existing V26 ORBIT and PULSE thresholds to a review agenda only.
    recent = _pct(bars[-6]["close"], bars[-1]["close"])
    prior = _pct(bars[-11]["close"], bars[-6]["close"])
    change = bars[-1]["close"] / bars[-6]["close"] - 1
    activity = bars[-1]["volume"] >= 1.3 * (sum(b["volume"] for b in bars[-21:-1]) / 20)
    candidate = activity and abs(change) > .003
    return finding("BTCUSDT 재검토 후보" if candidate else "BTCUSDT 후보 조건 미충족",
                   family="PRICE", status="PARTIAL",
                   metrics=dict(observed_symbols=1, volume_ratio=ratio, change5_pct=recent,
                                previous5_pct=prior, candidate=candidate),
                   evidence=[f"거래량은 직전 20봉 평균의 {ratio:.6g}배, 최근 5봉 변화율은 {recent:+.6g}%입니다."],
                   counter=[f"앞선 5봉 변화율은 {prior:+.6g}%입니다. 관측 종목이 하나라 상대 강도 순위를 매길 수 없습니다."],
                   scenarios=["거래량이 평균의 1.3배 이상이고 5봉 변동 폭이 0.3%를 초과하면 방향과 무관하게 검토합니다."],
                   invalid_if=["거래량이나 가격 변동 조건 중 하나라도 충족하지 않으면 후보에서 제외합니다."],
                   missing=["동시점의 비교 종목 자료"], uncertainty="BTCUSDT 한 종목의 회의 안건 후보만 평가합니다.")


_SIGNALS = dict(CHART=_chart, QUANT=_quant, STRATEGY=_strategy, FLOW=_flow, HUNTER=_hunter)


def analyze(obs):
    """Recheck the closed window at the frozen server cutoff. Ignore unverified supplements."""
    try:
        compute = _SIGNALS[obs["agent"]]
        bars = obs["inputs"].get("bars")
        if not isinstance(bars, list) or len(bars) < LOOKBACK:
            return unavailable(f"연속된 5분봉 {LOOKBACK}개가 필요합니다.")
        close, cutoff, state = obs["close_ms"], obs["asof_ms"], obs["status"]
        if (type(close) is not int or type(cutoff) is not int or obs["symbol"] != "BTCUSDT"
                or len(bars) > 200 or close != bars[-1]["timestamp_ms"] + INTERVAL_MS
                or state not in ("CURRENT", "DELAYED", "HISTORY")
                or obs["source"] != ("CSV" if state == "HISTORY" else "BYBIT")
                or (state == "CURRENT" and not close <= cutoff < close + INTERVAL_MS)):
            raise ValueError("INVALID_SIGNAL_WINDOW")
        validate_candles(bars, now=datetime.fromtimestamp(cutoff / 1000, timezone.utc), min_bars=LOOKBACK)
        result = compute(bars)
        if not all(isfinite(n) for n in result["metrics"].values()):
            raise ArithmeticError("NONFINITE_METRIC")
        if state == "DELAYED" and result["status"] in ("OBSERVED", "PARTIAL"):
            result.update(direction="WAIT", status="PARTIAL")
            result["missing"].append("최신 확정봉")
        return result
    except (ValueError, ArithmeticError, TypeError, KeyError, AttributeError, OSError):
        return unavailable("분석 기준 시각, 봉 자료 또는 계산 결과를 검증할 수 없습니다.", error=True)
