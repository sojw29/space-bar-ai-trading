"""Check the evidence for each V26 ballot independently of the vote producer."""
from datetime import datetime, timezone
from math import isfinite, sqrt

from agents.paper_room import LOOKBACK


def verify_rule_evidence(analysis, window):
    """Use only the validated 55 bars ending at this decision, before rounding."""
    if len(window) != LOOKBACK:
        raise ValueError("INVALID_RULE_WINDOW")
    current = window[-1]
    # V26 identifies the completed candle by its UTC opening timestamp.
    stamp = datetime.fromtimestamp(current["timestamp_ms"] // 1000, timezone.utc).isoformat()
    if (analysis.get("schema_version") != "26.0" or analysis.get("symbol") != "BTCUSDT"
            or analysis.get("timeframe") != "5m" or analysis.get("last_closed_candle_utc") != stamp
            or analysis.get("paper_only") is not True or analysis.get("orders_enabled") is not False
            or analysis.get("independent_oos_verified") is not False
            or analysis.get("live_trading_approved") is not False):
        raise ValueError("INVALID_RULE_SCOPE")

    # Trend includes the current close. Breakout and volume use the preceding
    # 20 bars only. Keep V26's chronological float sums at the boundaries.
    prior = window[-21:-1]
    closes = [float(bar["close"]) for bar in window[-50:]]
    close = closes[-1]
    fast, slow = sum(closes[-20:])/20, sum(closes)/50
    average = sum(float(bar["volume"]) for bar in prior)/20
    volume = float(current["volume"])
    high = max(float(bar["high"]) for bar in prior)
    low = min(float(bar["low"]) for bar in prior)
    change = close/closes[-6] - 1
    moves = (end/start - 1 for start,end in zip(closes[-21:-1],closes[-20:],strict=True))
    rms = sqrt(sum(move*move for move in moves)/20)
    metrics = {"sma20":round(fast,8), "sma50":round(slow,8),
               "volume_ratio":round(volume/average,4) if average else None,
               "realized_volatility":round(rms,6)}
    if (analysis.get("metrics") != metrics
            or any(value is not None and (type(value) is not float or not isfinite(value))
                   for value in analysis["metrics"].values())):
        raise ValueError("RULE_METRIC_MISMATCH")

    veto = rms > .02
    commander = analysis["commander"]
    if (commander.get("risk_veto") is not veto
            or commander.get("reason") != "Deterministic consensus; no execution"):
        raise ValueError("RULE_COMMAND_MISMATCH")
    ballots = analysis["agents"]
    by_name = {ballot["agent"]:ballot for ballot in ballots}
    if len(ballots) != 6 or len(by_name) != 6:
        raise ValueError("INVALID_RULE_VOTES")

    def check(name, direction, reason, confidence=0.):
        ballot = by_name.get(name)
        if (not ballot or ballot.get("decision") != direction or ballot.get("reason") != reason
                or type(ballot.get("confidence")) is not float or ballot["confidence"] != confidence):
            raise ValueError("RULE_BALLOT_MISMATCH")

    if slow < fast < close:
        check("ATLAS","LONG","Price > SMA20 > SMA50",.55)
    elif slow > fast > close:
        check("ATLAS","SHORT","Price < SMA20 < SMA50",.55)
    else:
        check("ATLAS","WAIT","Moving averages not aligned")

    opening = float(current["open"])
    if average and volume >= average*1.3 and close != opening:
        check("ORBIT","LONG" if close > opening else "SHORT",
              "Volume expansion with candle direction",.45)
    else:
        check("ORBIT","WAIT","No volume expansion confirmation")

    if low <= close <= high:
        check("ECHO","WAIT","Inside previous 20-bar range")
    elif close > high:
        check("ECHO","LONG","Closed above previous 20-bar high",.5)
    else:
        check("ECHO","SHORT","Closed below previous 20-bar low",.5)

    if -.003 <= change <= .003:
        check("PULSE","WAIT","Five-bar momentum below threshold")
    else:
        check("PULSE","SHORT" if change < 0 else "LONG","Five-bar momentum threshold",.4)
    check("QUANT","WAIT","No independently validated statistical model; abstaining")
    check("APEX","WAIT","Volatility exceeds paper risk gate" if veto
          else "No risk veto; not a trade approval")
