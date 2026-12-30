"""Prepare one private, research-only batch for coincident KST triggers.

The scheduler owns the authenticated journal, slot claim and atomic commit.
Never sync the owner's book or turn a committee conclusion into an order.
"""
from datetime import timedelta
from decimal import Decimal, ROUND_DOWN
from math import fsum

from agents.analysis_audit import conflicts_with_history, recorded, validated_market
from agents.analysis_audit_stats import statistics
from agents.analysis_desk_store import _active
from agents.analysis_paper_session import Personal
from agents.analysis_risk_policy import state as risk_state
from agents.analysis_schedule_timing import _kst
from agents.analysis_team_session import research, summary


_DECISIONS = {"HALTED": "거래 중지", "RISK_LIMIT": "위험 한도 초과", "WAIT": "관망",
              "INSUFFICIENT": "자료 부족", "MORE_ANALYSIS": "추가 분석 필요"}
_PERIODS = {"evening": "오늘 마감", "weekly": "이번 주", "monthly": "지난달"}
_TOPICS = {"interval", "morning", "movement", "positions", *_PERIODS}


def _position(s, policy, close):
    limits = policy["limits"]
    value = s["quantity"] * s["price"]
    equity = s["equity"]
    warnings = []
    if s["close_ms"] != close:
        warnings.append(f'미정산 · {_kst(s["close_ms"]):%m/%d %H:%M} 원장 기준')
    if value > equity * (limits["exposure_bps"] / 10000):
        warnings.append("노출 한도 초과")
    if s["daily_stopped"] or equity <= s["day_open"] * (1 - limits["daily_bps"] / 10000):
        warnings.append("일일 손실 제한")
    if s["drawdown_halted"] or equity <= s["peak"] * (1 - limits["drawdown_bps"] / 10000):
        warnings.append("낙폭 제한")
    if policy["halted"]:
        warnings.append("신규 진입 정지")
    if s["pending"] and s["pending"]["side"] == "SELL":
        warnings.append("매도 대기")
    return " · ".join(["개인 모의 보유", *warnings,
                       f'노출 {value/equity:.2%} / 한도 {limits["exposure_bps"]/100:.2f}%',
                       f'미실현 {s["unrealized"]:+.2f} USDT'])


def _performance(topics, events, close):
    """Limit knowledge to before the close, then group by the actual end time."""
    if not _PERIODS.keys() & set(topics):
        return []
    # Personal replay already checked these receipts. Its display list only
    # retains the latest 30 closes, so do not aggregate the display projection.
    # Match the agenda's cutoff without hiding later orders, risk changes
    # or invalid audit receipts from the normal live checks.
    outcomes = [e["data"]["outcome"] for e in events
                if e["kind"] == "PAPER_SYNC" and e["created_ms"] < close and e["data"]["outcome"]]
    records = [r for r in recorded(events) if r["recorded_ms"] < close]
    local = _kst(close)
    midnight = local.replace(hour=0, minute=0)
    month = midnight.replace(day=1)
    periods = {"evening": (midnight, local),
               "weekly": (midnight - timedelta(days=midnight.weekday()), local),
               "monthly": ((month - timedelta(days=1)).replace(day=1), month)}
    lines = ["성과는 기준봉 마감 전에 저장된 기록만 평가 종료·청산 시각별로 집계합니다."]
    for key, label in _PERIODS.items():
        if key not in topics:
            continue
        start, end = periods[key]
        totals = statistics(r for r in records if start <= _kst(r["end_ms"]) < end)
        net = [o["net"] for o in outcomes if start <= _kst(o["closed_ms"]) < end]
        if not totals["windows"]:
            score = "평가 기록 없음"
        else:
            samples = sum(a["samples"] for a in totals["agents"])
            hits = sum(a["hits"] for a in totals["agents"])
            votes = f"방향 적중 {hits}/{samples}표" if samples else "방향 표본 없음"
            score = f'평가 {totals["windows"]}구간(중첩 {totals["overlaps"]}) · {votes}'
        pnl = f" {fsum(net):+.2f} USDT" if net else ""
        lines.append(f"{label} · {score} · 개인 모의 청산 {len(net)}건{pnl}")
    return lines


def _skip(events, close, pending):
    if _active(events):
        return "7인 회의 진행 중"
    team = summary(events)
    if team and not team["finished"]:
        return "15인 회의 일시정지 중" if team["paused"] else "15인 회의 진행 중"
    if any(e["kind"] in ("RESEARCH", "REVISE") and e["data"]["close_ms"] >= close for e in events):
        return "같은 시각 또는 더 최근 확정봉 연구 완료"
    # Personal.apply would cancel an outstanding BUY if SHIELD vetoed.
    if pending and pending["side"] == "BUY":
        return "개인 모의 매수 잔량 대기 중"
    return None


def prepare(config, candidates, report, events, now_ms):
    """Return triggered topics, a bounded Korean digest and an uncommitted batch."""
    close, _, bars = validated_market(report, now_ms)
    if not set(candidates) <= _TOPICS or (events and events[-1]["created_ms"] > now_ms):
        raise ValueError("SCHEDULE_INVALID")
    previous, price = (Decimal(str(bar["close"])) for bar in bars[-2:])
    move = (price - previous) * 10000
    threshold = config["movement_bps"]
    emergency = threshold and abs(move) >= previous * threshold
    snapshot = Personal(events).book.snapshot()
    holding = config["positions"] and snapshot["quantity"] > 0
    topics = [k for k in dict.fromkeys(candidates) if (k != "movement" or emergency)
              and (k != "positions" or holding)]
    # Do not round 0.24999% up to the displayed 0.25% trigger on a skipped slot.
    percent = (move/previous/100).quantize(Decimal(".001"), rounding=ROUND_DOWN)
    change = f"5분 {percent:+.3f}%"
    if not topics:
        reasons = []
        if "movement" in candidates and threshold:
            reasons.append(f"{change} · 변동 기준 {threshold/100:.2f}% 미만")
        if "positions" in candidates and config["positions"]:
            reasons.append("개인 모의 보유 없음")
        return [], " · ".join(reasons) or "실행 조건 없음", []

    if conflicts_with_history(events, bars):
        return topics, "시세 불일치로 회의 보류 · 저장된 기록과 Bybit 확정봉을 대조하세요.", []

    lines = [f"KST {_kst(close):%m/%d %H:%M} · BTC {price:.2f} USDT · {change}"]
    if "movement" in topics:
        lines.insert(0, f"긴급 변동 감지 · 기준 ±{threshold/100:.2f}%")
    if "morning" in topics:
        lines.insert(0, "아침 브리핑")
    if "positions" in topics:
        lines.append(_position(snapshot, risk_state(events), close))
    lines.extend(_performance(topics, events, close))
    reason = _skip(events, close, snapshot["pending"])
    if reason:
        return topics, " · ".join([*lines, f"회의 생략 · {reason}"]), []

    # Use the normal session transitions and vote replay. The surrounding
    # transaction appends the batch in exactly this order with no prefix.
    pending, batch = list(events), []
    for action in ("research", "review", "finish"):
        body = dict(action=action, source="BYBIT", close_ms=close, agent="ALL")
        data = research(body, report if action != "finish" else None, pending)
        if action == "research":
            # Bind only fired triggers to the original event, not the mutable schedule.
            data["schedule_topics"] = list(topics)
        batch.append((action.upper(), data))
        pending.append(dict(seq=len(pending)+1, kind=action.upper(), data=data, created_ms=now_ms))
    verdict = batch[1][1]["review"]
    lines.append(f'15인 검토 · {_DECISIONS[verdict["decision"]]}')
    if verdict["shield_veto"]:
        lines.append("SHIELD 차단")
    return topics, " · ".join(lines), batch
