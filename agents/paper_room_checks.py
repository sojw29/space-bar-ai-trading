"""Operational checks derived from an audited local observation, never a trading approval."""
from math import isclose

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import INITIAL_EQUITY, LOOKBACK, POLICY
from agents.paper_room_news import BACKUP


def _verify_execution(event, pending, opening, mark, multiplier):
    """Derive capacity, price and fees from the previous intent and current open."""
    size = pending["quantity"]
    buying = pending["side"] == "BUY"
    impact = multiplier * (POLICY["spread_bps"]/2 + POLICY["slippage_bps"]) / 10000
    price = opening * (1 + impact if buying else 1 - impact)
    gross = price * size
    fee = gross * (multiplier * POLICY["fee_bps"]) / 10000
    expected = "FILLED"
    if size > pending["volume"] * POLICY["max_participation"]:
        expected = "CAPACITY_REJECTED"
    elif buying and gross + fee > mark * POLICY["entry_cost_cap"]:
        expected = "EXPOSURE_REJECTED"
    if event["status"] != expected or ("fill" in event) != (expected == "FILLED"):
        raise ValueError("INVALID_PAPER_FILL_STATUS")
    if expected != "FILLED":
        return 0.
    fill = event["fill"]
    if (fill["side"] != pending["side"] or fill["quantity"] != size
            or fill["reference_price"] != opening or fill["fill_price"] != price
            or fill["notional"] != gross or fill["fee"] != fee):
        raise ValueError("INVALID_PAPER_FILL_COST")
    return (-gross if buying else gross) - fee


def verify_risk(steps, history, *, stress=False):
    """Check the reconstructed trace against policy independently of decision labels."""
    pending = None
    quantity = 0.
    cash = mark = peak = day_open = INITIAL_EQUITY
    held = entry = 0
    day = None
    stopped = halted = False
    buys = sells = rejected = guarded = 0
    if not steps or len(steps) != len(history)-LOOKBACK+1:
        raise ValueError("INCOMPLETE_RISK_TRACE")
    for step, bar in zip(steps,history[LOOKBACK-1:],strict=True):
        ts = step["bar_open_ms"]
        if ts != bar["timestamp_ms"]:
            raise ValueError("RISK_TIMESTAMP_MISMATCH")
        event = step["execution"]
        if bool(event) != bool(pending):
            raise ValueError("UNMATCHED_PAPER_EXECUTION")
        if event:
            if (event["intent"] != pending or event["timestamp_ms"] != ts
                    or pending["decided_at_ms"] != ts):
                raise ValueError("MISALIGNED_PAPER_EXECUTION")
            cash += _verify_execution(event, pending, bar["open"], mark, 2 if stress else 1)
            if event["status"] != "FILLED":
                rejected += 1
            elif pending["side"] == "BUY":
                buys += 1
                quantity = pending["quantity"]
                entry = event["fill"]["fill_price"]
            else:
                sells += 1
                quantity = held = 0
        if quantity != step["quantity"]:
            raise ValueError("PAPER_POSITION_MISMATCH")
        today = ts // 86400000
        if day != today:
            day, day_open, stopped = today, mark, False
        mark = step["equity"]
        if not isclose(mark, cash + quantity * bar["close"], rel_tol=1e-12, abs_tol=1e-8):
            raise ValueError("PAPER_EQUITY_MISMATCH")
        peak = max(peak,mark)
        stopped |= mark <= day_open*(1-POLICY["daily_loss"])
        halted |= 1-mark/peak >= POLICY["drawdown"]
        guard = "DRAWDOWN_HALT" if halted else "DAILY_STOP" if stopped else None
        if guard != step["guard"]:
            raise ValueError("PAPER_GUARD_MISMATCH")
        meeting = step["meeting"]
        veto = meeting["analysis"]["commander"]["risk_veto"]
        must_exit = False
        if quantity:
            held += 1
            move = bar["close"] / entry - 1
            must_exit = (guard or veto or (pending and pending["side"] == "SELL")
                         or move <= -POLICY["stop"] or move >= POLICY["take"]
                         or held >= POLICY["max_holding_bars"] or meeting["verdict"] == "SHORT")
        intent = step["next_intent"]
        if guard:
            guarded += 1
        if must_exit and (not intent or intent["side"] != "SELL"):
            raise ValueError("MISSING_PROTECTIVE_EXIT")
        if intent:
            if (intent["decided_at_ms"] != ts + INTERVAL_MS or intent["quantity"] <= 0
                    or intent["volume"] != bar["volume"]):
                raise ValueError("INVALID_PAPER_INTENT")
            if intent["side"] == "BUY":
                if (guard or veto or quantity or meeting["verdict"] != "LONG"
                        or not isclose(intent["quantity"]*bar["close"],mark*POLICY["allocation"], rel_tol=1e-12)
                        or (event and event["status"] == "FILLED")):
                    raise ValueError("UNSAFE_PAPER_ENTRY")
            elif intent["side"] != "SELL" or not must_exit or intent["quantity"] != quantity:
                raise ValueError("INVALID_PAPER_EXIT")
        pending = intent
    return {"checked_bars":len(steps), "buys":buys,"sells":sells,"rejected":rejected,
            "guarded_bars":guarded,"active_guard":guard,"exits_pending":bool(
                pending and pending["side"]=="SELL")}


def assess(report, trial=None):
    """Summarize current evidence and explicitly retain unverified release conditions."""
    if (report["reconciled"] is not True or report["paper_only"] is not True
            or report["orders_enabled"] is not False or report["strategy_approved"] is not False):
        raise ValueError("UNSAFE_ROOM_REPORT")
    health = report.get("poll_health")
    risk = report["risk_checks"]
    votes = report["monitor"].get("forward_votes")
    checks = {}
    checks["market"] = "STALE" if report["stale"] else "CURRENT"
    checks["continuity"] = ("NO_LOG" if not health else "DAY_RECORDED"
                            if health["uninterrupted_day"] else "IN_PROGRESS")
    if not health:
        checks["news"] = "NO_LOG"
    elif health["market_status"] == "FAILED":
        checks["news"] = "UNKNOWN"
    elif not health["news_covered_bars"]:
        checks["news"] = "NO_COVERAGE"
    elif health["latest_news_status"].get(BACKUP) == "OK":
        checks["news"] = "BACKUP"
    elif any(v != "OK" for v in health["latest_news_status"].values()):
        checks["news"] = "PARTIAL"
    else:
        checks["news"] = "COVERED"
    checks["news_day"] = ("NO_LOG" if not health else "DAY_RECORDED"
                          if health["news_covered_day"] else "IN_PROGRESS")
    checks["risk"] = risk["active_guard"] or ("EXIT_PENDING" if risk["exits_pending"] else "CHECKED")
    if votes is None:
        checks["forecasts"] = "NO_JOURNAL"
    elif votes["status"] != "VERIFIED":
        checks["forecasts"] = "UNVERIFIED"
    elif votes["expired"]:
        checks["forecasts"] = "EXPIRED"
    elif votes["gap"] or votes["missing"]:
        checks["forecasts"] = "GAPS"
    elif report["monitor"]["latest"]["bar_open_ms"] - votes["latest_bar_open_ms"] > INTERVAL_MS:
        checks["forecasts"] = "RECORDER_LATE"
    elif votes.get("active_records") == 0:
        checks["forecasts"] = "RECORDER_LATE"
    elif not votes["matured"] or votes.get("active_matured") == 0:
        checks["forecasts"] = "AWAITING_OUTCOME"
    elif any(a["scored"] != votes["matured"] for a in votes["agents"].values()):
        checks["forecasts"] = "INCOMPLETE_SCORES"
    else:
        checks["forecasts"] = "SCORED"
    delayed = votes.get("delayed") if votes and votes["status"]=="VERIFIED" else None
    if not delayed:
        checks["execution"] = "NO_JOURNAL" if votes is None else "UNVERIFIED"
    elif delayed["market_gaps"] or delayed["missing_records"]:
        checks["execution"] = "GAPS"
    elif delayed["awaiting_record"]:
        checks["execution"] = "AWAITING_RECORD"
    elif any("LOW_SAMPLE" in c["reviewed"]["failures"] for c in delayed["scenarios"].values()):
        checks["execution"] = "LOW_SAMPLE"
    else:
        checks["execution"] = delayed["screen"]
    if trial is None:
        checks["strategy"] = "NO_TRIAL"
    elif trial["source"] != report["source"]:
        checks["strategy"] = "WRONG_VENUE"
    elif trial["screen"] != "REVIEW_REQUIRED":
        checks["strategy"] = "BLOCKED"
    elif trial["timing"] != "FUTURE_TEST_WINDOW":
        checks["strategy"] = "HISTORICAL_ONLY"
    else:
        checks["strategy"] = "REVIEW_REQUIRED"
    gates = {"market":"CURRENT", "continuity":"DAY_RECORDED", "news_day":"DAY_RECORDED",
             "risk":"CHECKED", "forecasts":"SCORED", "execution":"REVIEW_REQUIRED", "strategy":"REVIEW_REQUIRED"}
    outstanding = [key for key, expected in gates.items() if checks[key] != expected]
    trial_summary = None
    if trial:
        trial_summary = {k: trial[k] for k in ("source","timing","screen","plan_sha256","capture_sha256")}
    return {"version":"PAPER_SESSION_CHECKS_2","checks":checks,
            "trial":trial_summary, "observations":report["observations"], "backfilled":report["backfilled"],
            "failures":health["failures"] if health else None,
            "last_failure_code":health["last_failure_code"] if health else None,
            "forecast_counts":({k:votes[k] for k in ("recorded","matured","missing","gap","pending")}
                               if votes and votes["status"]=="VERIFIED" else None),
            "outstanding":outstanding, "evidence_screen":"BLOCKED" if outstanding else "REVIEW_REQUIRED",
            "decision_id":report["monitor"]["decision_id"],"source":report["source"],
            "last_observation_utc":report["latest_utc"],"risk_checks":risk,"delayed":delayed,
            "seconds_to_market_day":max(0,86400-health["uninterrupted_seconds"]) if health else None,
            "seconds_to_news_day":max(0,86400-health["news_covered_seconds"]) if health else None,
            "unverified":["INDEPENDENT_EDGE","PHYSICAL_DEVICE_RECOVERY","OPERATOR_REVIEW"],
            "unattended_approved":False,"strategy_approved":False,"paper_only":True,
            "orders_enabled":False,"live_trading_approved":False}
