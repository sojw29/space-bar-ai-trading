"""Optional, contemporaneous comparisons for two research-only roles.

The original BTC findings and signal thresholds are pinned by historical
studies. Never give a supplemental feed a vote or a second evidence family.
"""
from math import isfinite

from agents.analysis_hunter_returns import five_bar_ratios
from agents.analysis_peer_receipt import SYMBOLS as _SYMBOLS, valid
from agents.analysis_team import calculate as original
from agents.analysis_team_signals import _hunter
from agents.atlas import analyze_volume


_INVALID = (ValueError, ArithmeticError, TypeError, KeyError, IndexError, AttributeError, OSError)


def _mean_volume(bars):
    return sum(b["volume"] for b in bars[-21:-1]) / 20


def _peer(obs, peer, source, symbol):
    if not valid(peer, source, symbol, obs["close_ms"], obs["asof_ms"]):
        raise ValueError("INVALID_PEER")
    bars = peer["bars"]
    if not 0 < _mean_volume(bars) < float("inf"):
        raise ValueError("INVALID_VOLUME")
    return bars


def _row(symbol, bars, metrics, btc_change, peer=None):
    """Use V26's existing, unrounded volume and absolute-momentum screen."""
    change = metrics["change5_pct"]
    relative = change - btc_change  # percentage points, not a ratio of returns
    if not all(map(isfinite, (relative, change, metrics["previous5_pct"], metrics["volume_ratio"]))):
        raise ValueError("INVALID_COMPARISON")
    if metrics["candidate"]:
        reason = "재검토 · 거래량과 변동 폭 기준 충족"
    else:
        activity = bars[-1]["volume"] >= 1.3 * _mean_volume(bars)
        if activity:
            reason = "제외 · 5봉 변동 폭 기준 미달"
        elif abs(bars[-1]["close"]/bars[-6]["close"] - 1) > .003:
            reason = "제외 · 거래량 기준 미달"
        else:
            reason = "제외 · 거래량과 5봉 변동 폭 기준 미달"
    # The primary observation has no independent venue receipt timestamp.
    return dict(symbol=symbol, source="BYBIT", change5_pct=change, relative_pct=relative,
                previous5_pct=metrics["previous5_pct"], volume_ratio=metrics["volume_ratio"],
                candidate=metrics["candidate"], reason=reason,
                received_ms=peer["received_ms"] if peer else None,
                provider_ms=peer["provider_ms"] if peer else None)


def _universe(obs, base):
    inputs = obs["inputs"]
    universe = inputs["universe"]
    if (type(universe) is not dict or not universe.keys() <= set(_SYMBOLS)
            or not isfinite(_mean_volume(inputs["bars"]))):
        return base
    metrics = base["metrics"]
    btc = metrics["change5_pct"]
    rows = [_row("BTCUSDT", inputs["bars"], metrics, btc)]
    missing = []
    for symbol in _SYMBOLS:
        try:
            peer = universe[symbol]
            bars = _peer(obs, peer, "BYBIT", symbol)
            rows.append(_row(symbol, bars, _hunter(bars)["metrics"], btc, peer))
        except _INVALID:
            missing.append(f"{symbol} 동시점 21봉 및 거래량 비교 기준")
    if len(rows) == 1:
        return dict(base, missing=missing)

    changes = {r["symbol"]: r["change5_pct"] for r in rows}
    if not obs.get("legacy_ranking"):
        # Rank the quoted decimal returns, not binary quotients rounded
        # separately at each price scale. Leave V26 candidate flags alone.
        for row in rows:
            symbol = row["symbol"]
            bars = inputs["bars"] if symbol == "BTCUSDT" else universe[symbol]["bars"]
            earlier, latest = five_bar_ratios(bars)
            changes[symbol] = 100 * (latest - 1)
            row.update(previous5_pct=float(100 * (earlier - 1)), change5_pct=float(changes[symbol]),
                       relative_pct=float(changes[symbol] - changes["BTCUSDT"]))
    rows.sort(key=lambda r: (-changes[r["symbol"]], r["symbol"]))
    evidence, selected = [], []
    for i, row in enumerate(rows):
        # A tie shares a rank. Alphabetical display order has no bearing on selection.
        row["rank"] = (rows[i-1]["rank"] if i and changes[row["symbol"]] == changes[rows[i-1]["symbol"]]
                       else i+1)
        if row["candidate"]:
            selected.append(row["symbol"])
        evidence.append(f'{row["rank"]}위 {row["symbol"]} · 최근 5봉 {row["change5_pct"]:+.5g}%, '
                        f'직전 5봉 {row["previous5_pct"]:+.5g}%, BTC 대비 {row["relative_pct"]:+.5g}%p, '
                        f'거래량 {row["volume_ratio"]:.5g}배 · {row["reason"]}')
    summary = f'Bybit {len(rows)}종목 중 재검토 후보 {", ".join(selected) if selected else "없음"}'
    return dict(base, summary=summary, evidence=evidence,
                metrics=dict(metrics, observed_symbols=len(rows), universe=rows),
                counter=["최근 5봉 변화율 순위와 재검토 조건은 다릅니다. 하락 폭이 큰 종목도 후보가 될 수 있습니다."],
                invalid_if=[*base["invalid_if"], "한 종목이라도 마감 시각이나 거래량 단위가 바뀌면 다시 비교합니다."],
                uncertainty="확인된 Bybit 종목만 비교했습니다. 시장 전체 순위나 미래 수익을 의미하지 않습니다.",
                missing=[*missing, "후보의 독립 검증 성과"])


def _flow(obs, base):
    peer = obs["inputs"]["flow"]
    try:
        bars = _peer(obs, peer, "OKX", "BTCUSDT")
        multiple = analyze_volume(bars)
        primary, reference = obs["inputs"]["bars"][-1]["close"], bars[-1]["close"]
        # Same reference denominator and sign as analysis_app.compare_venues.
        ratio = primary/reference
        difference = 10000 * (ratio - 1)
        if multiple is None or not isfinite(multiple) or ratio <= 0 or not isfinite(difference):
            raise ValueError("INVALID_COMPARISON")
    except _INVALID:
        return dict(base, missing=[*base["missing"], "OKX BTCUSDT 동시점 21봉 및 거래량 비교 기준"])
    comparison = dict(source="OKX", symbol="BTCUSDT", close=reference, volume_ratio=multiple,
                      price_diff_bps=difference, received_ms=peer["received_ms"], provider_ms=None)
    base_multiple = base["metrics"]["volume_ratio"]
    return dict(base, summary="BTCUSDT 두 거래소의 종가와 거래량 배수 비교",
                metrics=dict(base["metrics"], close=primary, peer=comparison),
                evidence=[f"동일 5분봉 종가는 Bybit {primary:.9g}, OKX {reference:.9g}입니다. "
                          f"OKX 대비 Bybit 종가 차이는 {difference:+.6g}bp입니다.",
                          f"각 거래소의 직전 20봉 평균 대비 거래량은 Bybit {base_multiple:.6g}배, OKX {multiple:.6g}배입니다."],
                counter=["거래소 간 종가 차이로 호가 스프레드를 측정하거나 매매 의도를 판정할 수 없습니다.",
                         *base["counter"]],
                uncertainty="거래소별 거래량 단위가 다를 수 있어 각 시장의 자체 평균 대비 배수만 비교했습니다.")


def calculate(obs):
    base = original(obs)
    if (base["status"] != "PARTIAL" or obs.get("status") != "CURRENT"
            or obs.get("symbol") != "BTCUSDT" or obs.get("source") != "BYBIT"):
        return base
    if obs["agent"] == "HUNTER" and "universe" in obs["inputs"]:
        return _universe(obs, base)
    if obs["agent"] == "FLOW" and "flow" in obs["inputs"]:
        return _flow(obs, base)
    return base
