"""Read-only round-trip price sensitivity for already completed research cases.

The signal, sample selection and six-bar horizon belong to the original role.
Unit quotes isolate the paper cost assumptions; they do not model liquidity,
trade a position or reinterpret a directional vote.
"""
from datetime import datetime, timedelta, timezone
from math import isfinite
from statistics import fmean

from agents.analysis_audit_score import _round
from agents.analysis_peer_frame import _reproduces
from agents.analysis_team import _ms, canonical
from agents.analysis_team_signals import _completed_cases, _setup, _trend
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.offline_paper_execution_v145 import simulate_fill
from agents.paper_room import POLICY


_COSTS = {k: POLICY[k] for k in ("fee_bps", "spread_bps", "slippage_bps")}
_HOLD = ("저장한 원본 의견과 확정봉을 함께 검증할 수 없어 비용 비교를 보류합니다. "
         "자료 상태를 확인한 뒤 새 회차에서 분석하세요.")


def _net(entry, exit_price, multiplier):
    # A normalized quote, not an assertion that a BTC of volume was available.
    costs = {k: multiplier*v for k, v in _COSTS.items()}
    buy, sell = (simulate_fill(side=side, reference_price=price, quantity=1.,
                               available_volume=1., max_participation=1., **costs)
                 for side, price in (("BUY", entry), ("SELL", exit_price)))
    paid, received = buy.notional + buy.fee, sell.notional - sell.fee
    if not (0 < paid and isfinite(paid) and 0 < received and isfinite(received)):
        raise ArithmeticError("INVALID_PRICE_QUOTE")
    return 100 * ((received - paid) / paid)


def _describe(label, cases):
    title = f"{label} · 표본 {len(cases)}건"
    if not cases:
        return title + " · 마감된 해당 사례가 없어 평균을 보류합니다."
    gross, base, stress = zip(*cases)
    before, normal, doubled = (fmean(column) for column in (gross, base, stress))
    if not all(isfinite(n) for n in (before, normal, doubled)):
        raise ArithmeticError("INVALID_CASE_MEAN")
    rising = sum(x > 0 for x in gross)
    erased = [sum(g > 0 and n <= 0 for g, n in zip(gross, net)) for net in (base, stress)]
    return (f"{title} · 비용 전 평균 {before:+.8g}% · 기본 비용 후 평균 {normal:+.8g}% · "
            f"비용 2배 후 평균 {doubled:+.8g}%. 비용으로 사라진 상승은 원래 상승 {rising}건 중 "
            f"기본 {erased[0]}건, 2배 {erased[1]}건입니다.")


def answer(data, row):
    """Use only the selected saved BTC round. Never backfill missing evidence."""
    try:
        name, state, asof = row["agent"], row["market_status"], row["asof_ms"]
        if (name not in ("QUANT", "STRATEGY") or state not in ("CURRENT", "HISTORY")
                or row["source"] != ("CSV" if state == "HISTORY" else "BYBIT")
                or not row["verifiable"] or row["status"] != "PARTIAL"):
            return _HOLD
        original = {"source": row["source"], "close_ms": row["close_ms"], **data}
        bars, saved = _round(original, _ms(data["asof"]) if "asof" in data else asof, state)
        if canonical(saved[name]) != canonical(row) or not _reproduces(name, data["frame"], row):
            return _HOLD
        close = datetime.fromtimestamp(row["close_ms"]/1000, timezone(timedelta(hours=9)))
        source = "과거 CSV" if state == "HISTORY" else "Bybit"
        parts = [f"{source} BTCUSDT · {close:%Y-%m-%d %H:%M} KST 마감.",
                 "가상 매수 · 한 봉 건너뛴 뒤 6봉의 첫 시가에 사고 마지막 종가에 파는 가정입니다."]
        if name == "QUANT":
            trend = _trend(bars)[2]
            label = {"LONG": "상승", "SHORT": "하락", "WAIT": "미정렬"}[trend]
            parts.append("현재 배열의 방향과 관계없이 모두 매수로 계산합니다.")
            groups = {trend: f"같은 이동평균 배열 ({label})"}
        else:
            groups = {"breakout": "상단 돌파", "recovery": "하단 이탈 후 복귀"}
        samples = {key: [] for key in groups}
        for window, gross in _completed_cases(bars):
            key = _setup(window) if name == "STRATEGY" else _trend(window)[2]
            if key in groups:
                i = (window[-1]["timestamp_ms"] - bars[0]["timestamp_ms"]) // INTERVAL_MS
                entry, exit_price = bars[i+2]["open"], bars[i+7]["close"]
                samples[key].append((gross, _net(entry, exit_price, 1), _net(entry, exit_price, 2)))
        if not any(samples.values()):
            return " ".join(parts + [_describe(label, []) for label in groups.values()])
        parts.append(f"매수·매도 각각 수수료 {_COSTS['fee_bps']:g}bp, "
                     f"스프레드 절반 {_COSTS['spread_bps']/2:g}bp, 슬리피지 {_COSTS['slippage_bps']:g}bp를 "
                     "적용하고 세 비용을 모두 두 배로 높여 다시 계산했습니다.")
        parts.extend(_describe(label, samples[k]) for k, label in groups.items())
        parts.append("비용 후 변화율은 매수 총비용 대비 매도 순수입 기준입니다. "
                     "거래량 한도와 체결 가능성은 검증하지 않았습니다. "
                     "독립 검증과 전략 승인은 별도이며 주문하지 않습니다.")
        return " ".join(parts)
    except (ArithmeticError, AttributeError, LookupError, OSError, TypeError, ValueError):
        return _HOLD
