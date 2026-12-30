"""Follow-up calculations on a frozen CHART round, separate from the registered strategy."""
from math import isfinite

from agents.analysis_team import Agent, calculate
from agents.atlas import calculate_atr, calculate_rsi
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import LOOKBACK


def closed_studies(frozen, row, count):
    """Read-only follow-up on CHART's original inputs. Never extend a vote's lookback."""
    # The question is a new calculation, not a stored 5m indicator. Replaying
    # checks OHLC continuity, the close, the input ID and the original metrics.
    agent = Agent("CHART")
    replay = agent.analyze(agent.observe(frozen), calculate)
    if not replay["verifiable"] or replay["opinion_id"] != row["opinion_id"]:
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    bars = frozen["inputs"]["bars"]
    stop = len(bars) - frozen["close_ms"] // INTERVAL_MS % count
    n = min(LOOKBACK, stop // count)
    if n < 15:
        return n, None, None
    # Anchor backwards from the last closed UTC boundary. Both ends of the
    # server window can cut through a bucket. ATR needs the entire high/low.
    window = []
    for i in range(stop - n*count, stop, count):
        part = bars[i:i+count]
        window.append(dict(close=part[-1]["close"], high=max(b["high"] for b in part),
                           low=min(b["low"] for b in part)))
    rsi = calculate_rsi([b["close"] for b in window])
    atr = calculate_atr(window)
    if not (isfinite(rsi) and 0 <= rsi <= 100 and isfinite(atr) and atr >= 0):
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    return n, rsi, atr
