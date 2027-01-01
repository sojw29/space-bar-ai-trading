"""Descriptive V26 direction checks on an already reconciled, single-venue timeline."""
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.multi_agent_v26 import AGENTS
from agents.paper_room import LOOKBACK
from agents.paper_room_minutes import verify_rule_meeting

# Match the personal audit horizon. The candle open at receipt is excluded
# from the return, but its receipt is required to prove uninterrupted coverage.
_HORIZON = 6


def _table():
    return dict(count=0, agents={
        name: dict(long=0, short=0, wait=0, hits=0, misses=0, last_miss=None)
        for name in (*AGENTS, "COMMANDER")
    })


def _record(table, votes, signal, opening, closing):
    table["count"] += 1
    for name, side in votes.items():
        counts = table["agents"][name]
        counts[side.lower()] += 1
        if side == "WAIT":
            continue
        if (closing > opening if side == "LONG" else closing < opening):
            counts["hits"] += 1
        else:
            counts["misses"] += 1
            counts["last_miss"] = dict(close_ms=signal, direction=side, open=opening, close=closing)


def rule_direction(evidence):
    """Reuse audited rule ballots. Never fit models, place orders or read a forecast journal."""
    bars, steps, receipts = evidence
    if len(bars) != len(steps)+LOOKBACK-1 or len(bars)-1 not in receipts:
        raise ValueError("RULE_DIRECTION_TIMELINE")
    result = dict(observed=len(receipts), pending=0, gaps=0, used_for_book=False,
                  end_ms=bars[-1]["timestamp_ms"]+INTERVAL_MS,
                  followed=_table(), strict=_table(), half_hour=_table())
    previous, streak = LOOKBACK-2, 0
    for i, (received, _) in receipts.items():
        if i <= previous or i >= len(bars):
            raise ValueError("RULE_DIRECTION_RECEIPT")
        streak = streak+1 if i == previous+1 else 1
        previous = i
        signal = bars[i]["timestamp_ms"]+INTERVAL_MS
        step = steps[i-LOOKBACK+1]
        if (step["bar_open_ms"] != signal-INTERVAL_MS or received.utcoffset() is None
                or not signal <= received.timestamp()*1000 < signal+INTERVAL_MS):
            raise ValueError("RULE_DIRECTION_MISALIGNED")
        end = i+1+_HORIZON
        if end >= len(bars):
            result["pending"] += 1
            continue
        if any(j not in receipts for j in range(i+1, end+1)):
            result["gaps"] += 1
            continue
        meeting = step["meeting"]
        verify_rule_meeting(meeting)
        votes = {v["agent"]:v["decision"] for v in meeting["analysis"]["agents"]}
        votes["COMMANDER"] = meeting["verdict"]
        opening, closing = bars[i+2]["open"], bars[end]["close"]
        _record(result["followed"], votes, signal, opening, closing)
        if streak >= LOOKBACK:
            _record(result["strict"], votes, signal, opening, closing)
        if signal % (_HORIZON*INTERVAL_MS) == 0:
            _record(result["half_hour"], votes, signal, opening, closing)
    return result
