"""Fixed V26 vs CHART/HUNTER filter, offline BTCUSDT 5-minute observations.

The October exploratory run lost money after costs in all three segments.
That diagnostic exited at the i+7 close and sampled filtered signals directly.
This study uses the i+8 open and reserves every non-overlapping V26 opportunity
for both arms before testing the filter. It does not replace the earlier result.
"""
from collections import Counter
from math import fsum, isclose, isfinite

from agents.analysis_team_signals import _chart, _hunter
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I, validate_candles
from agents.offline_paper_execution_v145 import simulate_fill
from agents.offline_trade_session_v149 import OfflineTradeSession
from agents.paper_room import INITIAL_EQUITY, LOOKBACK, POLICY, meeting
from agents.paper_room_advisors import TRAIN_BARS
from agents.paper_room_minutes import verify_rule_meeting
from agents.paper_room_research import FOLDS, MIN_TRADES
from agents.paper_room_rule_evidence import verify_rule_evidence
from agents.paper_room_trial import BARS, MIN_TOTAL, SCENARIOS


_ENTRY, _EXIT = 2, 8
_COSTS = ("spread_bps", "slippage_bps", "fee_bps")


def _filters(window):
    """None means no baseline opportunity. A failed filter still reserves the interval."""
    if len(window) != LOOKBACK:
        raise ValueError("INVALID_SIGNAL_WINDOW")
    ballot = meeting([dict(b, timestamp=b["timestamp_ms"]//1000) for b in window])
    verify_rule_evidence(ballot["analysis"], window)
    verify_rule_meeting(ballot)
    if ballot["verdict"] != "LONG":
        return None
    votes = {row["agent"]: row["decision"] for row in ballot["analysis"]["agents"]}
    hunt = _hunter(window)["metrics"]
    return dict(chart_long=_chart(window)["direction"] == "LONG",
                hunter_positive=hunt["candidate"] and hunt["change5_pct"] > 0,
                orbit_long=votes["ORBIT"] == "LONG")


def _quote(case, scenario):
    """All-or-none price pair. No credit for an exit that cannot be priced in full."""
    if scenario not in SCENARIOS:
        raise ValueError("INVALID_FILTER_SCENARIO")
    costs = {k: POLICY[k] * (2 if scenario == "double_cost" else 1) for k in _COSTS}
    qty = case["quantity"]
    if not isfinite(qty) or qty <= 1e-12:  # V147 rounds smaller positions to flat.
        raise ValueError("INVALID_FILTER_QUANTITY")
    rejected, fills = [], []
    for side, leg in (("BUY", "entry"), ("SELL", "exit")):
        fill = simulate_fill(side=side, quantity=qty, reference_price=case[leg+"_open"],
                             available_volume=case[leg+"_volume"],
                             max_participation=POLICY["max_participation"], **costs)
        if fill is None:
            rejected.append(leg.upper() + "_CAPACITY_REJECTED")
        elif fill.quantity != qty:
            rejected.append(leg.upper() + "_PARTIAL_REJECTED")
        elif side == "BUY" and fill.notional+fill.fee > INITIAL_EQUITY*POLICY["entry_cost_cap"]:
            rejected.append("EXPOSURE_REJECTED")
        else:
            fills.append(fill)
    if rejected:
        return dict(reasons=rejected, net_usdt=None)

    buy, sell = fills
    book = OfflineTradeSession(INITIAL_EQUITY)
    book.apply_fill(buy)
    net = book.apply_fill(sell)
    gross = qty * (case["exit_open"] - case["entry_open"])
    fees = buy.fee + sell.fee
    spread = buy.spread_cost + sell.spread_cost
    slippage = buy.slippage_cost + sell.slippage_cost
    cost = fsum((fees, spread, slippage))
    if (book.ledger.signed_qty or len(book.performance.records) != 1 or book.ledger.realized_pnl != net
            or book.ledger.total_fees != fees or not isfinite(gross)
            or not isclose(net, gross-cost, rel_tol=1e-12, abs_tol=1e-8)
            or not isclose(net, sell.notional-buy.notional-fees, rel_tol=1e-12, abs_tol=1e-8)):
        raise ValueError("FILTER_COST_MISMATCH")
    return dict(reasons=[], gross_usdt=gross, net_usdt=net, cost_usdt=cost,
                fees_usdt=fees, spread_usdt=spread, slippage_usdt=slippage)


def _period(rows, start, stop):
    """Build one common opportunity schedule. stop is exclusive, including exits."""
    if not LOOKBACK-1 <= start < stop <= len(rows):
        raise ValueError("INVALID_FILTER_PERIOD")
    cases = []
    i = start
    while i + _EXIT < stop:
        filters = _filters(rows[i-LOOKBACK+1:i+1])
        if filters is None:
            i += 1
            continue
        signal = rows[i]
        entry, exit_bar = rows[i+_ENTRY], rows[i+_EXIT]
        # For each modeled open t, t-1 closes exactly at that open. Use the
        # already completed t-2 volume, never t-1 or the execution candle.
        case = dict(signal_ms=signal["timestamp_ms"]+I, reference_price=signal["close"],
                    start_ms=entry["timestamp_ms"], end_ms=exit_bar["timestamp_ms"],
                    entry_open=entry["open"], exit_open=exit_bar["open"],
                    entry_volume=rows[i+_ENTRY-2]["volume"], exit_volume=rows[i+_EXIT-2]["volume"],
                    quantity=INITIAL_EQUITY*POLICY["allocation"]/signal["close"],
                    filters=filters, selected=all(filters.values()))
        for scenario in SCENARIOS:
            case[scenario] = _quote(case, scenario)
        cases.append(case)
        # The exit is at the open of i+8. That bar's close may issue the next signal.
        i += _EXIT
    return cases


def _summary(quotes, opportunities):
    priced = [q for q in quotes if not q["reasons"]]
    failures = Counter(code for q in quotes for code in q["reasons"])
    n = len(priced)
    net = fsum(q["net_usdt"] for q in priced)
    losses = [q["net_usdt"] for q in priced if q["net_usdt"] < 0]
    positive = sum(q["net_usdt"] > 0 for q in priced)
    running = peak = drawdown = 0.
    for q in priced:
        running += q["net_usdt"]
        peak = max(peak, running)
        drawdown = max(drawdown, peak-running)
    return dict(opportunities=opportunities, selected=len(quotes), skipped=opportunities-len(quotes),
                closed_trades=n, rejected=len(quotes)-n, rejection_reasons=dict(failures),
                wins=positive, losses=len(losses), flat=n-positive-len(losses),
                wins_erased_by_costs=sum(q["gross_usdt"] > 0 and q["net_usdt"] <= 0 for q in priced),
                net_usdt=net, mean_net_usdt=net/n if n else None,
                loss_sum_usdt=fsum(losses), worst_loss_usdt=min(losses, default=None),
                closed_curve_max_drawdown_usdt=drawdown if n else None,
                **{key: fsum(q[key] for q in priced)
                   for key in ("gross_usdt", "fees_usdt", "spread_usdt", "slippage_usdt", "cost_usdt")})


def _compare(cases, scenario, fold, failures):
    """A skipped trade earns zero. Unpriced legs cannot masquerade as skips."""
    n = len(cases)
    baseline = _summary([c[scenario] for c in cases], n)
    filtered = _summary([c[scenario] for c in cases if c["selected"]], n)
    paired = baseline["closed_trades"]
    delta = filtered["net_usdt"]-baseline["net_usdt"] if paired == n and n else None
    for name, arm in (("rules", baseline), ("filtered", filtered)):
        reasons = sorted(arm["rejection_reasons"])
        if arm["closed_trades"] < (MIN_TOTAL if fold is None else MIN_TRADES):
            reasons.append("LOW_TOTAL_SAMPLE" if fold is None else "LOW_SAMPLE")
        if arm["net_usdt"] <= 0:
            reasons.append("NONPOSITIVE_RESULT")
        if name == "filtered":
            if delta is None:
                reasons.append("NO_COMPLETE_COMPARISON")
            elif delta <= 0:
                reasons.append("NO_INCREMENTAL_RETURN")
        if reasons:
            failures.append(dict(fold=fold, scenario=scenario, arm=name, reasons=reasons))
    return dict(rules=baseline, filtered=filtered, paired_windows=paired, delta_net_usdt=delta,
                delta_per_opportunity_usdt=delta/n if delta is not None else None)


def study(rows):
    """Compute a fixed diagnostic only. Registration and source checks are separate."""
    if not isinstance(rows, list) or len(rows) != BARS:
        raise ValueError("INVALID_FILTER_LENGTH")
    validate_candles(rows, min_bars=BARS)
    folds, all_cases, failures = [], [], []
    for index in range(1, FOLDS+1):
        start, stop = index*TRAIN_BARS, (index+1)*TRAIN_BARS
        cases = _period(rows, start, stop)
        all_cases.extend(cases)
        folds.append(dict(index=index, test_first_ms=rows[start]["timestamp_ms"],
                          test_last_ms=rows[stop-1]["timestamp_ms"], opportunities=len(cases),
                          selected=sum(c["selected"] for c in cases), cases=cases,
                          **{s: _compare(cases, s, index, failures) for s in SCENARIOS}))
    totals = {s: _compare(all_cases, s, None, failures) for s in SCENARIOS}
    return dict(version="PAPER_FILTER_STUDY_1", candidate="filtered", folds=folds, totals=totals,
                screen="BLOCKED" if failures else "REVIEW_REQUIRED", failures=failures,
                timing=dict(interval_ms=I, entry_offset_bars=_ENTRY, exit_offset_bars=_EXIT,
                            volume_lag_bars=2, price="OPEN", warmup_bars=TRAIN_BARS, lookback=LOOKBACK),
                allocation=POLICY["allocation"], initial_equity_per_case=INITIAL_EQUITY,
                minimum_trades_per_fold=MIN_TRADES, minimum_total_per_scenario=MIN_TOTAL,
                policy=dict(POLICY), independent_oos_verified=False, validated_edge=False,
                paper_only=True, used_for_book=False, orders_enabled=False, strategy_approved=False,
                live_trading_approved=False, weights_changed=False,
                limitations=[
                    "각 기회는 같은 초기 자산으로 따로 계산합니다. 손익 합계와 청산 누적 손익의 최대 낙폭은 USDT 단위입니다.",
                    "연속 운용 수익률과 장중 낙폭은 산출하지 않습니다. 일일 정지와 실제 원장의 청산 규칙은 적용하지 않습니다.",
                    "양쪽 전량의 비용을 산출할 수 없는 사례는 손익에서 제외하고 상대 성과 판정을 보류합니다.",
                    "10월 탐색에서는 세 구간 모두 비용 차감 후 손실이었습니다. 당시 i+7 종가와 이번 i+8 시가는 다른 기준입니다.",
                ])
