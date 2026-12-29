"""Owner-scoped SHIELD overrides. The public V26 observer always keeps its own policy."""
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import POLICY


ACTIONS = ("risk_set", "risk_stop", "risk_resume")


class ReleaseDenied(ValueError):
    """Expose only bounded reason codes on a rejected authenticated release."""

    def __init__(self, reasons, *, recorded=False):
        super().__init__("RISK_RESUME_BLOCKED")
        self.recorded = recorded
        self.checks = [r for r in reasons if r in {
            "DAILY_STOP", "DRAWDOWN_HALT", "POSITION_OPEN", "VOLATILITY_VETO",
            "CAPACITY_REJECTED", "EXPOSURE_REJECTED", "MISSING_LEDGER", "MISSING_RISK",
            "INVALID_RISK", "INVALID_LEDGER", "CALCULATION_FAILED", "INVALID_POLICY"
        }]


_MAXIMA = {
    "daily_bps": round(10_000 * POLICY["daily_loss"]),
    "drawdown_bps": round(10_000 * POLICY["drawdown"]),
    "volatility_bps": 200,  # V26 APEX veto
    "exposure_bps": round(10_000 * POLICY["entry_cost_cap"]),
    "participation_bps": round(10_000 * POLICY["max_participation"]),
}


def validate_limits(limits):
    if (type(limits) is not dict or limits.keys() != _MAXIMA.keys()
            or any(type(v) is not int or not 1 <= v <= _MAXIMA[k] for k, v in limits.items())):
        raise ValueError("RISK_INVALID")


def validate_policy(policy):
    if (type(policy) is not dict or set(policy) != {"version", "effective_ms", "limits", "halted"}
            or type(policy["halted"]) is not bool
            or any(type(policy[k]) is not int or not 0 < policy[k] < 2**53
                   for k in ("version", "effective_ms"))):
        raise ValueError("RISK_INVALID")
    validate_limits(policy["limits"])


def trip(opinions):
    """A verified loss breach latches with the analysis, before review or a UI refresh."""
    for row in opinions:
        if (row["agent"] == "SHIELD" and row["status"] == "OBSERVED"
                and row["verifiable"] and row["metrics"].get("veto") is True):
            for reason in ("DAILY_STOP", "DRAWDOWN_HALT"):
                if reason in row["metrics"]["reasons"]:
                    return reason
    return None


def state(events, *, history=False):
    """The journal commit supplies the version and time, never the caller."""
    current = dict(version=0, effective_ms=None, halted=False, limits=dict(_MAXIMA))
    changes = []
    for event in events:
        action = event["kind"].lower()
        triggered = action in ("research", "revise", "risk_trip") and event["data"].get("trip")
        if not triggered and action not in ACTIONS:
            continue
        data = event["data"]
        halted = current["halted"]
        if triggered:
            if (data.get("policy_version") != current["version"] or triggered != trip(data["opinions"])):
                raise ValueError("RISK_INVALID")
            action, halted, limits = "risk_trip", True, current["limits"]
        elif action == "risk_set":
            validate_limits(data.get("limits"))
            limits = data["limits"].copy()
        else:
            if halted == (action == "risk_stop"):
                raise ValueError("RISK_INVALID")
            halted = not halted
            limits = current["limits"]
        current = dict(version=event["seq"], effective_ms=event["created_ms"], halted=halted, limits=limits)
        validate_policy(current)
        if history:
            changes.append(dict(current, action=action, **({"reason": triggered} if triggered else {})))
    if history:
        current["history"] = changes[:-21:-1]
    return current


def _clearance(report, current, clock):
    """Check the hypothetical release against the latest independently reconciled ledger.

    This checks only the owner's latch, and cannot reset an observer stop
    or alter the underlying ledger.
    """
    from agents.analysis_team import frame, first_round, calculate
    try:
        snapshot = frame(report(), policy=dict(current, halted=False))
        now = int(clock() * 1000)
        if (snapshot["status"] != "CURRENT" or snapshot["source"] != "BYBIT"
                or not snapshot["asof_ms"] <= now < snapshot["close_ms"] + INTERVAL_MS):
            raise ValueError()
        shield, executor = first_round(snapshot, calculate, ("SHIELD", "EXECUTOR"))
        breach = trip([shield])
        if breach:
            # A verified loss first seen while checking a release is still
            # evidence. Commit it as a stop, never as a successful release.
            return dict(close_ms=snapshot["close_ms"], asof_ms=snapshot["asof_ms"],
                        policy_version=current["version"], trip=breach, opinions=[shield])
        for row, key in ((shield, "veto"), (executor, "entry_blocked")):
            if row["metrics"].get("reasons"):
                raise ReleaseDenied(row["metrics"]["reasons"])
            if (row["status"] != "OBSERVED" or not row["verifiable"] or row["missing"]
                    or row["metrics"].get(key) is not False or row["metrics"].get("reasons") != []
                    or row["metrics"].get("policy_version") != current["version"]):
                raise ValueError()
        return dict(close_ms=snapshot["close_ms"], asof_ms=snapshot["asof_ms"],
                    policy_version=current["version"], frame_id=snapshot["id"],
                    evidence=[shield["opinion_id"], executor["opinion_id"]])
    except ReleaseDenied:
        raise
    except (ValueError, LookupError, TypeError, ArithmeticError, AttributeError, OSError):
        raise ValueError("RISK_RESUME_BLOCKED") from None


def change(body, events, report, clock):
    current = state(events)
    action = body["action"]
    if action == "risk_set":
        validate_limits(body["limits"])
        if current["limits"] == body["limits"]:
            raise ValueError("RISK_UNCHANGED")
        return dict(limits=body["limits"].copy())
    if current["halted"] == (action == "risk_stop"):
        raise ValueError("RISK_UNCHANGED")
    if action == "risk_stop":
        return {}
    if action == "risk_resume":
        evidence = _clearance(report, current, clock)
        # The V26 ledger groups observations by UTC candle open. A looser
        # policy, price rebound or browser restart cannot erase today's stop.
        for event in reversed(events):
            if event["kind"] == "RISK_RESUME":
                break
            if event["kind"] not in ("RESEARCH", "REVISE", "RISK_TRIP"):
                continue
            prior = event["data"]
            if prior.get("trip") == "DAILY_STOP":
                day = (prior["close_ms"] - INTERVAL_MS) // 86_400_000
                if (evidence["close_ms"] - INTERVAL_MS) // 86_400_000 <= day:
                    raise ReleaseDenied(["DAILY_STOP"])
                break
            if prior.get("trip") == evidence.get("trip") == "DRAWDOWN_HALT":
                raise ReleaseDenied(["DRAWDOWN_HALT"])
        return evidence
    raise ValueError("RISK_INVALID")
