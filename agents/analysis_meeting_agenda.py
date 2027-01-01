"""Read-only briefs from a published meeting and its authenticated journal prefix.

A reference names the reporting specialist's frozen opinion. Private paper
history and audited prices are separate evidence, never input to a new vote.
"""
from datetime import timedelta
from math import fsum, isclose

from agents.analysis_audit import audit_history, recorded
from agents.analysis_audit_score import _chair, _round
from agents.analysis_entry_memory import flat_before_cost
from agents.analysis_meeting_purposes import LEADS, PURPOSES
from agents.analysis_period_audit import period_summary
from agents.analysis_schedule_timing import _kst
from agents.analysis_team import _ms
from agents.analysis_team_controls import _REASONS
from agents.analysis_team_signals import _pct, _setup
from agents.analysis_trade_review import _replay
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


_PRIVATE = {"POSITION", "LOSS", "WEEKLY", "MONTHLY"}
_ERRORS = (ArithmeticError, AttributeError, LookupError, OSError, TypeError, ValueError, StopIteration)
_DECISIONS = {"HALTED": "거래 중지", "WAIT": "관망", "MORE_ANALYSIS": "추가 분석 필요",
              "INSUFFICIENT": "자료 부족", "RISK_LIMIT": "위험 한도 초과"}


def _require(ok):
    if not ok:
        raise ValueError("AGENDA_INVALID")


def _market(m):
    close, low, high = m["close"], m["prior_low"], m["prior_high"]
    position = "상단 돌파" if close > high else "하단 이탈" if close < low else "범위 안"
    return [f"BTCUSDT 종가 {close:.9g} USDT · 직전 20봉 {low:.9g}~{high:.9g} · {position}",
            f"직전 상단 대비 {_pct(high, close):+.5g}%, 하단 대비 {_pct(low, close):+.5g}%입니다."]


def _candidates(m):
    rows = m.get("universe", [dict(m, symbol="BTCUSDT")])
    _require(1 <= len(rows) == m["observed_symbols"] <= 3)
    lines = []
    for r in rows:
        _require(r["symbol"] in ("BTCUSDT", "ETHUSDT", "SOLUSDT") and type(r["candidate"]) is bool)
        label = "재검토" if r["candidate"] else "제외"
        lines.append(f'{r["symbol"]} · 5봉 {r["change5_pct"]:+.9g}% · '
                     f'직전 20봉 평균 대비 거래량 {r["volume_ratio"]:.9g}배 · {label}')
    lines.append("반올림 전 거래량 1.3배 이상과 5봉 변동 폭 0.3% 초과를 함께 확인합니다. 하락도 후보에 포함됩니다.")
    if len(rows) == 1:
        lines.append("동시점 비교 종목이 없어 상대 순위를 제공하지 않습니다.")
    return lines


def _strategy(m, bars):
    setup = {"breakout": "상단 돌파", "recovery": "하단 이탈 후 복귀", "wait": "두 가설 모두 미충족"}
    lines = [f'현재 조건 · {setup[_setup(bars)]} · 20봉 경계 {m["low20"]:.8g}~{m["high20"]:.8g} USDT']
    for key, label in (("breakout", "돌파"), ("recovery", "복귀")):
        n = m[key+"_cases"]
        _require(type(n) is int and n >= 0)
        lines.append(f'{label} {n}건 · 한 봉 뒤 6봉 평균 가격 변화 {m[key+"_mean_pct"]:+.5g}%'
                     if n else f"{label} · 평가가 끝난 사례가 없습니다.")
    return [*lines, "비용과 독립 검증이 빠진 가격 비교입니다. 전략을 승인하거나 주문하지 않습니다."]


def _brief(key, rows, bars, verdict):
    row = rows[LEADS[key]]
    m = row["metrics"]
    if key == "DIRECT":
        missing = [name for name, r in rows.items() if not r["verifiable"]]
        partial = sum(r["status"] == "PARTIAL" for r in rows.values())
        lines = [f'독립 의견 {len(rows)}건 · 검증 가능 {len(rows)-len(missing)}건 중 부분 관측 {partial}건']
        if missing:
            lines.append("근거 부족 또는 오류 · " + ", ".join(missing))
        lines.append("검토 결론 · " + _DECISIONS[verdict] if verdict else "아직 검토가 끝나지 않았습니다.")
        return ("INSUFFICIENT" if len(missing) == len(rows) else
                "PARTIAL" if missing or partial or not verdict else "READY"), lines
    if not row["verifiable"]:
        reason = "계산 오류" if row["status"] == "ERROR" else "근거 부족"
        return "INSUFFICIENT", [f'{row["agent"]} · {reason}으로 판단을 보류합니다.']
    if key == "MARKET":
        lines = _market(m)
    elif key == "CANDIDATE":
        lines = _candidates(m)
    elif key == "ASSET":
        lines = [f'BTCUSDT 종가 {m["close"]:.9g} USDT · 20봉 평균 {m["sma20"]:.9g} · 50봉 평균 {m["sma50"]:.9g}',
                 f'5봉 변화 {m["momentum5_pct"]:+.5g}% · RSI(14) {m["rsi14"]:.5g} · ATR(14) {m["atr14"]:.5g}']
    elif key == "EMERGENCY":
        move = _pct(bars[-2]["close"], bars[-1]["close"])
        reasons = ", ".join(_REASONS[r] for r in m["reasons"])
        _require(m["veto"] is bool(reasons))
        lines = [f'직전 종가 대비 {move:+.5g}% · 20봉 변동성 {m["volatility_pct"]:.5g}%',
                 f'관측 원장 · 일일 손실선 여유 {m["daily_margin"]:+.6g} USDT · 낙폭 여유 {m["drawdown_margin"]:+.6g} USDT',
                 "SHIELD 거부 · " + reasons if reasons else "SHIELD 거부 사유 없음 · 진입 승인을 뜻하지 않습니다."]
    else:
        lines = _strategy(m, bars)
    return ("READY" if row["status"] == "OBSERVED" else "PARTIAL"), lines


def _partial_sale(orders, settled, book):
    """One active cycle, including previous expiries of its protective sale."""
    submission = orders[0]["submission"]
    active = [o for o in orders if o["submission"] == submission]
    buy, *sales = reversed(active)
    _require(buy["side"] == "BUY" and all(s["side"] == "SELL" for s in sales)
             and all(o["settled_seq"] is None for o in active))
    exits = [h for order in sales for h in order["history"] if h["quantity"]]
    if not exits:
        return None
    entries = [h for h in buy["history"] if h["quantity"]]
    bought = fsum(h["quantity"] for h in entries)
    sold = fsum(h["quantity"] for h in exits)
    _require(0 < sold < bought and isclose(bought - sold, book["quantity"], abs_tol=1e-12))
    # V147 already deducted both the allocated entry fee and each exit fee.
    # Reconcile the active portion of the ledger against the actual fills.
    # Spread and slippage are in those prices, so neither is charged again.
    realized = book["realized"] - fsum(row["net"] for row in settled)
    entry_fee = fsum(h["fee"] for h in entries) * (sold / bought)
    proceeds = fsum((h["price"] - book["average_entry"]) * h["quantity"] - h["fee"] for h in exits)
    _require(isclose(realized, proceeds - entry_fee, rel_tol=1e-12, abs_tol=1e-8))
    return (f'미종결 · 7인 제출 #{submission} · 부분 매도 {sold:.9g} BTC · '
            f'실현 순손익 {realized:+.9g} USDT (수수료 반영) · 전량 청산 통계에서 제외 · '
            f'{_kst(book["close_ms"]):%Y-%m-%d %H:%M} KST 정산 기준')


def _history(events, cutoff, *, position, periods):
    # A later replay must not use a same-close sync, settlement or assessment.
    prefix = []
    for event in events:
        stamp = event["created_ms"]
        _require(type(stamp) is int)
        if stamp >= cutoff:
            break
        prefix.append(event)
    records = audit_history(prefix, cutoff-1)["audit"]["items"] if periods else recorded(prefix)
    orders, settled, book = _replay(prefix, cutoff-1, include_orders=position, audit={"items": records})
    if position and book["pending"]:
        # The raw book omits a cancellation deferred until earlier closes
        # are settled. Use the same verified order as the owner's review.
        order = orders[0]
        _require(order["seq"] == book["pending"]["seq"] and
                 order["status"] in ("OPEN", "PARTIAL", "SETTLE_FIRST"))
        book = dict(book, pending=order)
        if order["side"] == "SELL":
            book["partial_sale"] = _partial_sale(orders, settled, book)
    return records, settled, book


def _personal(key, cutoff, records, settled, book):
    partial_sale = book.get("partial_sale")
    if key == "POSITION":
        order = book["pending"]
        if not book["quantity"] and not order:
            return "INSUFFICIENT", ["마감 전 개인 모의 원장에 보유한 BTC가 없습니다."]
        lines = [f'개인 모의 원장 · {_kst(book["close_ms"]):%Y-%m-%d %H:%M} KST 정산 기준']
        if book["quantity"]:
            lines.append(f'보유 {book["quantity"]:.9g} BTC · 평가 가격 {book["price"]:.9g} USDT · '
                         f'미실현 손익 {book["unrealized"]:+.9g} USDT')
            lines.append(f'보유 비중 {100*book["quantity"]*book["price"]/book["equity"]:.5g}% · 이번 마감은 미반영입니다.')
        else:
            lines.append("보유 0 BTC · 이번 마감은 미반영입니다.")
        if order:
            side = {"BUY": "매수", "SELL": "매도"}[order["side"]]
            ref = f'7인 제출 #{order["submission"]} · 모의 주문 #{order["seq"]}'
            remaining = f'잔량 {order["remaining"]:.9g} BTC'
            if order["status"] == "SETTLE_FIRST":
                lines.append(f'{ref} · {side} · 변경 전 마감 봉 정산 필요')
                lines.append(f'갱신 전 {remaining} · 정산 후 남은 수량만 취소합니다.')
            else:
                partial = "부분 체결 후 " if order["status"] == "PARTIAL" else ""
                lines.append(f'{ref} · {partial}{side} 대기 · {remaining}')
        if partial_sale:
            lines.append(partial_sale)
        return "PARTIAL", lines
    if key == "LOSS":
        losses = [s for s in settled if s["net"] < 0]
        if not losses:
            if partial_sale:
                return "PARTIAL", [f"개인 모의 전량 청산 {len(settled)}건 · 손실 0건", partial_sale]
            return "INSUFFICIENT", [f"개인 모의 청산 {len(settled)}건 중 비용 차감 후 손실 사례가 없습니다."]
        last = losses[0]
        driver = ("가격 변동 손실에 거래 비용이 더해졌습니다." if last["gross"] < 0 and not flat_before_cost(last)
                  else "비용 전 손익이 거래 비용을 충당하지 못했습니다.")
        lines = [f'개인 모의 청산 {len(settled)}건 중 손실 {len(losses)}건 · 최근 손실 기록 #{last["sync_seq"]}',
                 f'7인 제출 #{last["submission"]} · {_kst(last["closed_ms"]):%Y-%m-%d %H:%M} KST 청산',
                 f'비용 전 {last["gross"]:+.9g} USDT · 비용 후 {last["net"]:+.9g} USDT',
                 f'수수료 {last["fees"]:.7g} · 스프레드 {last["spread"]:.7g} · 슬리피지 {last["slippage"]:.7g} USDT']
        if partial_sale:
            lines[-1] += " · " + driver
            return "PARTIAL", [*lines, partial_sale]
        return "READY", [*lines, driver]
    now = _kst(cutoff)
    today = now.replace(hour=0, minute=0)
    if key == "WEEKLY":
        start, end = today - timedelta(days=today.weekday()), now
        label = "이번 주"
    else:
        end = today.replace(day=1)
        start = (end - timedelta(days=1)).replace(day=1)
        label = "지난달"
    stats = period_summary(records, start, end, cutoff)
    pnl = [s["net"] for s in settled if start <= _kst(s["closed_ms"]) < end]
    lines = [f"{label} · 평가 종료·청산 {start:%Y-%m-%d}부터 {end:%Y-%m-%d %H:%M} 전까지"
             f" · {now:%Y-%m-%d %H:%M} 마감 전 저장분 (KST)",
             f'평가 {stats["windows"]}구간 · 중첩 {stats["overlaps"]}구간 · {stats["votes"]}']
    if stats["counts"]:
        lines.append(stats["counts"])
    lines.append(f"개인 모의 청산 {len(pnl)}건 · 순손익 {fsum(pnl):+.9g} USDT" if pnl else "개인 모의 청산 기록 없음")
    if stats["last"]:
        lines.append(f'마지막 평가 #{stats["last"]} · 방향 의견과 개인 손익은 별도 집계입니다.')
    return ("PARTIAL" if stats["windows"] or pnl else "INSUFFICIENT"), lines


def briefing(purposes, data, review, events):
    """Ordered research briefs. No computation of votes or change to the paper book."""
    try:
        _require(type(purposes) in (tuple, list) and 1 <= len(purposes) <= len(PURPOSES)
                 and len(set(purposes)) == len(purposes) and set(purposes) <= set(PURPOSES))
        frame = data["frame"]
        _require(type(events) in (list, tuple) and data.get("symbol", "BTCUSDT") == "BTCUSDT"
                 and data.get("status", frame["status"]) == frame["status"])
        asof, close = _ms(data["asof"]), frame["close_ms"]
        _require(frame["status"] == "HISTORY" or frame["status"] == "CURRENT" and close <= asof < close+INTERVAL_MS)
        bars, rows = _round(data, asof, frame["status"])
        verdict = None
        if review is not None:
            # Authority follows commit order. A policy change may postdate
            # the quote. A SHIELD loss latch takes effect at publication.
            prior = {e["seq"]: e for e in events}
            origin = len(events)+1
            if data.get("trip"):
                # The original event timestamp is not exposed to us. _chair
                # only needs the origin's policy version for its own latch.
                kind = "REVISE" if "previous_seq" in data else "RESEARCH"
                prior[origin] = dict(seq=origin, kind=kind, data=data, created_ms=asof)
            verdict = _chair(review, data, rows, prior, origin+1, origin)
        history = None
        if frame["status"] == "CURRENT" and _PRIVATE.intersection(purposes):
            try:
                history = _history(events, close, position=bool({"POSITION", "LOSS"}.intersection(purposes)),
                                   periods=bool({"WEEKLY", "MONTHLY"}.intersection(purposes)))
            except _ERRORS:
                pass  # Corrupt private inputs cannot invalidate unrelated market observations.
        output = []
        for key in purposes:
            if key not in _PRIVATE:
                status, lines = _brief(key, rows, bars, verdict)
            elif history is not None:
                status, lines = _personal(key, close, *history)
            else:
                status, lines = "INSUFFICIENT", ["이 회차에 연결할 수 있는 검증된 개인 원장과 평가 자료가 없습니다."]
            _require(1 <= len(lines) <= 5 and all(1 <= len(s) <= 300 and s.isprintable() for s in lines))
            agent = LEADS[key]
            output.append(dict(purpose=key, agent=agent, reference=rows[agent]["opinion_id"], status=status, lines=lines))
        return output
    except _ERRORS:
        raise ValueError("AGENDA_INVALID") from None
