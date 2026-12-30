"""Independent control opinions. No peer opinions, order queue or ledger writes."""
from datetime import datetime, timezone
from math import isfinite

from agents.analysis_risk_policy import validate_policy
from agents.analysis_team import finding
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, validate_candles
from agents.offline_paper_execution_v145 import simulate_fill
from agents.paper_room import INITIAL_EQUITY, LOOKBACK, POLICY


NAMES = ("ATLAS", "DEVIL", "SHIELD", "EXECUTOR", "AUDITOR")
_REASONS = {
    "STALE_MARKET": "현재 확정봉과 일치하지 않음", "MISSING_BARS": "확정봉 누락",
    "INVALID_BARS": "확정봉 검증 실패", "MISSING_LEDGER": "검증된 모의 원장 누락",
    "INVALID_LEDGER": "잔고 또는 손익 불일치", "MISSING_RISK": "위험 한도 자료 누락",
    "INVALID_POLICY": "사용자 위험 설정 또는 적용 시각 검증 실패", "ADMIN_STOP": "관리자 긴급 정지",
    "INVALID_RISK": "위험 한도 검증 실패", "DAILY_STOP": "일일 손실 정지",
    "DRAWDOWN_HALT": "최대 낙폭 정지", "POSITION_OPEN": "추가 매수 금지",
    "VOLATILITY_VETO": "변동성 한도 초과", "CAPACITY_REJECTED": "거래량 한도 초과",
    "EXPOSURE_REJECTED": "진입 비용 한도 초과", "CALCULATION_FAILED": "계산 오류",
}


def _policy(risk, asof):
    """Optional per-owner limits can only tighten the existing paper guard."""
    if not isinstance(risk, dict) or "policy" not in risk:
        return None
    policy = risk["policy"]
    validate_policy(policy)
    if type(asof) is not int or policy["effective_ms"] > asof:
        raise ValueError("INVALID_POLICY_TIME")
    return policy


def _policy_metrics(policy):
    # Omit all new fields when replaying journals predating personal policies.
    if policy is None:
        return {}
    return dict(policy_version=policy["version"], policy_effective_ms=policy["effective_ms"],
                policy_halted=policy["halted"], limits=dict(policy["limits"]))


def _blocked(name, reasons, *, error=False, policy=None):
    missing = reasons
    if policy and policy["halted"]:
        reasons = ["ADMIN_STOP", *reasons]
    metrics = dict(reasons=reasons, **_policy_metrics(policy))
    if name == "SHIELD":
        metrics["veto"] = True
    if name == "EXECUTOR":
        metrics["entry_blocked"] = True
    action = "신규 모의 진입 차단" if name in ("SHIELD", "EXECUTOR") else "검토 보류"
    return finding(action + " · " + ", ".join(_REASONS[r] for r in reasons),
                   family="RISK" if name == "SHIELD" else "NONE", metrics=metrics,
                   status="ERROR" if error else "INSUFFICIENT", missing=missing, evidence=[],
                   counter=[], scenarios=[], invalid_if=["검증된 같은 시각의 자료가 필요합니다."],
                   uncertainty="입력 검증을 통과하지 못했습니다.")


def _number(value):
    return type(value) in (int, float) and isfinite(value)


def _check_book(book):
    # The full observation checks import pricing and news dependencies.
    # Missing-ledger and price-only workers do not need those modules.
    from agents.paper_room_checks import _matches

    cost, closed = book["costs"], book["closed"]
    amounts = (book["equity"], book["quantity"], book["close"], closed["net_pnl"],
               cost["realized"], cost["unrealized"], cost["fees"], cost["slippage"],
               cost["spread"], cost["total"])
    counts = (book["buys"], book["sells"], book["rejected"], closed["closed_trades"], closed["net_wins"])
    if (book["initial"] != INITIAL_EQUITY or not all(map(_number, amounts))
            or any(type(n) is not int or n < 0 for n in counts)
            or book["equity"] <= 0 or book["close"] <= 0 or book["quantity"] < 0
            or book["quantity"] * book["close"] > book["equity"]
            or book["buys"] != book["sells"] + int(book["quantity"] > 0)
            or book["sells"] != closed["closed_trades"] or closed["net_wins"] > book["sells"]
            or (not book["sells"] and cost["realized"] != 0)
            or (not book["quantity"] and cost["unrealized"] != 0)
            or min(cost["fees"], cost["spread"], cost["slippage"], cost["total"]) < 0
            or (not book["buys"] and cost["total"] != 0)
            or not _matches(cost["total"], cost["fees"] + cost["spread"] + cost["slippage"])
            or not _matches(cost["realized"], closed["net_pnl"])
            or not _matches(book["equity"], INITIAL_EQUITY + cost["realized"] + cost["unrealized"])):
        raise ValueError("INVALID_LEDGER")


def _guards(risk, equity=None, *, with_levels=False):
    from agents.paper_room_checks import _matches

    if (type(risk["daily_stopped"]) is not bool or type(risk["drawdown_halted"]) is not bool
            or not all(_number(risk[k]) for k in ("daily_floor", "day_pnl", "drawdown_floor",
                                                   "current_drawdown_pct"))
            or min(risk["daily_floor"], risk["drawdown_floor"]) <= 0
            or not 0 <= risk["current_drawdown_pct"] < 100):
        raise ValueError("INVALID_RISK")
    # The filtered input omits day_open and peak. Rebuild both from the same
    # policy that generated Settlement.levels(), including latched stops.
    day_open = risk["daily_floor"] / (1 - POLICY["daily_loss"])
    peak = risk["drawdown_floor"] / (1 - POLICY["drawdown"])
    if equity is None:
        equity = day_open + risk["day_pnl"]
    minimum_peak = max(INITIAL_EQUITY, equity, day_open)
    if (not isfinite(peak) or not _matches(equity, day_open + risk["day_pnl"])
            or not _matches(risk["current_drawdown_pct"], 100 * (1 - equity / peak))
            or (peak < minimum_peak and not _matches(peak, minimum_peak))):
        raise ValueError("INVALID_RISK")
    # Reconcile the ledger against its original policy before applying the
    # owner's stricter floors. Never clear the ledger's latched stops.
    daily, drawdown = risk["daily_floor"], risk["drawdown_floor"]
    policy = risk.get("policy")
    reasons = []
    if policy:
        limits = policy["limits"]
        if policy["halted"]:
            reasons.append("ADMIN_STOP")
        daily = max(daily, day_open * (1 - limits["daily_bps"] / 10_000))
        drawdown = max(drawdown, peak * (1 - limits["drawdown_bps"] / 10_000))
    if risk["daily_stopped"] or equity <= daily:
        reasons.append("DAILY_STOP")
    if risk["drawdown_halted"] or equity <= drawdown:
        reasons.append("DRAWDOWN_HALT")
    return (reasons, daily, drawdown) if with_levels else reasons


def _entry(name, obs, bars, book, policy, reasons, daily, drawdown):
    from agents.analysis_desk_evidence import run as desk_calculation

    price, volume = bars[-1]["close"], bars[-1]["volume"]
    mark, held = book["equity"], book["quantity"]
    if held:
        reasons.append("POSITION_OPEN")
    # Only run the isolated legacy volatility calculation on the raw bars.
    # No votes, meeting result or prior committee decision enter this guard.
    apex = desk_calculation(dict(bars=bars, close_ms=obs["close_ms"]), "APEX")
    if apex["status"] != "COMPLETE" or apex["metrics"]["거부권"] not in ("발동", "미발동"):
        raise ValueError("INVALID_VOLATILITY")
    volatility = apex["metrics"]["20봉 변동성(%)"]
    participation = POLICY["max_participation"]
    exposure = POLICY["entry_cost_cap"]
    if policy:
        limits = policy["limits"]
        exposure = min(exposure, limits["exposure_bps"] / 10_000)
        participation = min(participation, limits["participation_bps"] / 10_000)
        if not _number(volatility) or volatility < 0:
            raise ValueError("INVALID_VOLATILITY")
    if apex["metrics"]["거부권"] == "발동" or (policy and volatility > limits["volatility_bps"] / 100):
        reasons.append("VOLATILITY_VETO")
    quantity = held or mark * POLICY["allocation"] / price
    cap = mark * exposure
    # Personal entry limits must not obstruct a protective close. The existing
    # capacity constraint and paper costs still apply to an exit estimate.
    quote_participation = POLICY["max_participation"] if held else participation
    # A cost estimate at the observed close, never a same-bar simulated trade.
    quote = simulate_fill(side="SELL" if held else "BUY", quantity=quantity, reference_price=price,
                          available_volume=volume, max_participation=quote_participation,
                          **{k: POLICY[k] for k in ("spread_bps", "slippage_bps", "fee_bps")})
    if quote is None:
        reasons.append("CAPACITY_REJECTED")
    elif not held and quote.notional + quote.fee > cap:
        reasons.append("EXPOSURE_REJECTED")
    metrics = dict(reasons=reasons, equity=mark, cash=mark - held * price, held=held,
                   exposure_pct=100 * (held * price / mark), entry_cost_cap=cap,
                   basis="EXIT" if held else "ENTRY", quantity=quantity, close=price,
                   capacity=volume * quote_participation, daily_margin=mark-daily,
                   drawdown_margin=mark-drawdown, volatility_pct=volatility)
    if policy:
        metrics.update(**_policy_metrics(policy), daily_floor=daily, drawdown_floor=drawdown,
                       entry_capacity=volume * participation)
        if quote and not held:
            metrics["all_in_cost"] = quote.notional + quote.fee
    if quote:
        metrics.update(fee=quote.fee, slippage=quote.slippage_cost, spread=quote.spread_cost,
                       cost=quote.fee+quote.slippage_cost+quote.spread_cost)
    reason = ", ".join(_REASONS[r] for r in reasons) or "확인한 한도 내에 있습니다."
    shield = name == "SHIELD"
    if shield:
        metrics["veto"] = bool(reasons)
        summary = ("신규 모의 진입 거부 · " if reasons else "위험 검토 · ") + reason
        evidence = [apex["evidence"], f'일일 손실선까지 {metrics["daily_margin"]:.6g} USDT, '
                    f'낙폭 정지선까지 {metrics["drawdown_margin"]:.6g} USDT입니다.']
    else:
        metrics["entry_blocked"] = bool(reasons)
        summary = ("보유분 청산" if held else "가상 진입") + " 비용 검토 · " + reason
        evidence = [f'모의 현금 {metrics["cash"]:.8g} USDT, 보유 {held:.8g} BTC입니다.',
                    f'종가 기준 수수료·스프레드·슬리피지 합계는 {metrics["cost"]:.6g} USDT입니다.'
                    if quote else "참여 한도를 넘어서 비용을 산정하지 않습니다."]
    evidence.append(f'검토 수량은 {quantity:.8g} BTC, 거래량 기준 한도는 {metrics["capacity"]:.8g} BTC입니다.')
    if policy:
        # The legacy APEX sentence cites only its original 2% boundary.
        if shield:
            evidence[0] = (f'최근 20개 5분 수익률의 변동성은 {volatility:.10g}%입니다. '
                           f'{limits["volatility_bps"]/100:g}% 초과 시 신규 모의 진입을 거부합니다.')
        evidence.append(f'사용자 위험 설정 버전 {policy["version"]} · 일일 손실 {limits["daily_bps"]/100:g}%, '
                        f'최대 낙폭 {limits["drawdown_bps"]/100:g}%, 변동성 {limits["volatility_bps"]/100:g}%, '
                        f'비용 포함 노출 {100*exposure:g}%, 거래량 참여 {100*participation:g}%입니다.')
        if held:
            evidence.append("신규 진입 한도와 관계없이 보유분의 보호 청산 비용은 기존 모의 기준으로 검토합니다.")
        elif quote:
            evidence.append(f'수수료와 가격 영향을 포함한 진입 총액은 {metrics["all_in_cost"]:.8g} USDT, '
                            f'상한은 {cap:.8g} USDT입니다.')
    return finding(summary, family="RISK" if shield else "LEDGER", metrics=metrics, evidence=evidence,
                   counter=["한도 검토만으로 진입이 승인되지 않습니다."],
                   scenarios=["다음 시가로 다시 계산하면 허용 비용을 넘을 수 있습니다."],
                   invalid_if=["잔고, 위험 정지 상태 또는 마감 봉이 바뀌면 다시 검토합니다."],
                   uncertainty="다음 봉의 실제 시가와 주문장 유동성은 알 수 없습니다.")


def _audit(book, outcomes):
    trades, costs = book["closed"], book["costs"]
    n, wins = trades["closed_trades"], trades["net_wins"]
    missing = [] if n else ["CLOSED_TRADES"]
    scores = {}
    for name in ("ATLAS", "ECHO", "ORBIT"):
        row = outcomes.get(name)
        if (not isinstance(row, dict) or type(row.get("scored")) is not int or row["scored"] <= 0
                or not all(_number(row.get(k)) and 0 <= row[k] <= 2 for k in ("brier", "frequency_brier"))):
            missing.append("FORECAST_" + name)
            continue
        scores[name] = dict(scored=row["scored"], brier=row["brier"], frequency_brier=row["frequency_brier"],
                            difference=row["brier"]-row["frequency_brier"])
    evidence = [f'완료 {n}건, 비용 차감 후 이익 {wins}건, 실현 손익 {costs["realized"]:+.8g} USDT입니다.',
                f'미실현 손익은 {costs["unrealized"]:+.8g} USDT입니다.']
    evidence.extend(f'{name}의 채점 {row["scored"]}건에서 빈도 기준 대비 브라이어 점수 차이는 '
                    f'{row["difference"]:+.6g}입니다.' for name, row in scores.items())
    return finding("완료 거래와 모의 원장 손익이 일치합니다.", family="PERFORMANCE",
                   metrics=dict(**trades, net_win_rate=wins/n if n else None, forecast_scores=scores,
                                fees_paid=costs["fees"], costs_paid=costs["total"], rejected=book["rejected"]),
                   evidence=evidence, status="PARTIAL" if missing else "OBSERVED", missing=missing,
                   counter=["누적 비용에는 아직 닫히지 않은 보유분의 진입 비용도 포함될 수 있습니다."],
                   scenarios=["브라이어 차이가 음수이면 해당 표본에서 빈도 기준보다 오차가 작습니다."],
                   invalid_if=["완료 거래나 채점 표본이 추가되면 다시 대조합니다."],
                   uncertainty="같은 기간의 모델별 표본을 합산하지 않습니다. 수익성은 검증되지 않았습니다.")


def _review(name, bars, risk):
    close = bars[-1]["close"]
    prior = bars[-21:-1]
    high, low = max(b["high"] for b in prior), min(b["low"] for b in prior)
    guards = _guards(risk) if risk is not None else []
    missing = ["MISSING_RISK"] if risk is None else []
    metrics = dict(close=close, prior_high=high, prior_low=low, guards=guards)
    if risk is not None:
        metrics.update(_policy_metrics(risk.get("policy")))
    evidence = [f'현재 종가는 {close:.8g} USDT, 이전 20봉 범위는 {low:.8g}~{high:.8g} USDT입니다.']
    if name == "ATLAS":
        topic = ("위험 상태 자료 확인" if missing else "위험 정지 검토" if guards else
                 "상단 돌파 검증" if close > high else "하단 이탈 검증" if close < low else "범위 내 시장 점검")
        metrics["agenda"] = topic
        summary = "회의 안건 · " + topic
        evidence.extend(_REASONS[r] for r in guards)
        counter = "가격 근거가 반복돼도 독립적인 표로 합산할 수 없습니다."
    else:
        # Score only older breakouts whose next bar has already closed.
        tested = failed = 0
        for i in range(20, len(bars)-1):
            window = bars[i-20:i]
            upper, lower = max(b["high"] for b in window), min(b["low"] for b in window)
            level, after = bars[i]["close"], bars[i+1]["close"]
            if level > upper or level < lower:
                tested += 1
                failed += int((level > upper and after <= upper) or (level < lower and after >= lower))
        metrics.update(tested_breaks=tested, failed_breaks=failed)
        summary = "가격 범위 이탈 후 다음 봉의 유지 여부를 검토했습니다."
        evidence.append(f"다음 봉이 마감된 과거 이탈 {tested}건 중 {failed}건이 이탈 방향을 유지하지 못했습니다.")
        counter = (f"관측한 실패 {failed}건과 별개로 현재 종가 {close:.8g} 이후의 봉은 아직 없습니다."
                   if tested else "완료된 이탈 사례가 없어 지속 여부를 추정할 수 없습니다.")
    return finding(summary, family="PRICE", status="PARTIAL" if missing else "OBSERVED",
                   metrics=metrics, missing=missing, evidence=evidence, counter=[counter],
                   scenarios=["다음 종가가 이전 범위 안으로 돌아오면 돌파 근거가 약해집니다."],
                   invalid_if=["새 확정봉이나 위험 상태가 도착하면 재검토합니다."],
                   uncertainty="단일 종목의 연속 봉이며 독립 검증 표본이 아닙니다.")


def analyze(obs):
    name, data = obs["agent"], obs["inputs"]
    if name not in NAMES:
        raise ValueError("UNKNOWN_CONTROL_ROLE")
    review = name in ("ATLAS", "DEVIL")
    needed = ["bars"] if review else ["ledger"] if name == "AUDITOR" else ["bars", "ledger", "risk"]
    missing = ["MISSING_" + key.upper() for key in needed if not data.get(key)]
    failure = "INVALID_POLICY"
    policy = None
    try:
        policy = _policy(data.get("risk"), obs.get("asof_ms"))
        failure = "STALE_MARKET"
        if not review and (obs["symbol"] != "BTCUSDT" or obs["source"] != "BYBIT" or obs["status"] != "CURRENT"
                           or type(obs["close_ms"]) is not int or type(obs["asof_ms"]) is not int
                           or not obs["close_ms"] <= obs["asof_ms"] < obs["close_ms"] + INTERVAL_MS):
            missing.append("STALE_MARKET")
        if missing:
            return _blocked(name, missing, policy=policy)
        if name != "AUDITOR":
            failure = "INVALID_BARS"
            bars = data["bars"]
            validate_candles(bars, now=datetime.fromtimestamp(obs["asof_ms"]/1000, timezone.utc),
                             min_bars=LOOKBACK)
            if bars[-1]["timestamp_ms"] + INTERVAL_MS != obs["close_ms"]:
                raise ValueError("INVALID_CLOSE")
            if review:
                failure = "INVALID_RISK"
                return _review(name, bars, data.get("risk"))
        failure = "INVALID_LEDGER"
        book = data["ledger"]
        _check_book(book)
        if name == "AUDITOR":
            return _audit(book, data.get("outcomes", {}))
        if book["close"] != bars[-1]["close"]:
            raise ValueError("INVALID_MARK")
        failure = "INVALID_RISK"
        reasons, daily, drawdown = _guards(data["risk"], book["equity"], with_levels=True)
        failure = "CALCULATION_FAILED"
        return _entry(name, obs, bars, book, policy, reasons, daily, drawdown)
    except (ArithmeticError, ValueError, LookupError, TypeError, AttributeError, OSError):
        return _blocked(name, [failure], error=True, policy=policy)
