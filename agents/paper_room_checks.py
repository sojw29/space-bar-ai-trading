"""Operational checks derived from an audited local observation, never a trading approval."""
from math import isclose, isfinite

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import INITIAL_EQUITY, LOOKBACK, POLICY
from agents.paper_room_minutes import verify_rule_meeting
from agents.paper_room_news import BACKUP
from agents.paper_room_rule_evidence import verify_rule_evidence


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
        if "realized_pnl" in event:
            raise ValueError("UNFILLED_PAPER_PNL")
        return 0.
    fill = event["fill"]
    if (fill["side"] != pending["side"] or fill["quantity"] != size
            or fill["reference_price"] != opening or fill["fill_price"] != price
            or fill["notional"] != gross or fill["fee"] != fee
            or fill.get("spread_cost") != size*opening*(multiplier*POLICY["spread_bps"]/2)/10000
            or fill.get("slippage_cost") != size*opening*(multiplier*POLICY["slippage_bps"])/10000):
        raise ValueError("INVALID_PAPER_FILL_COST")
    return (-gross if buying else gross) - fee


def _matches(actual, expected):
    return (type(actual) in (int,float) and isfinite(actual)
            and isclose(actual,expected,rel_tol=1e-12,abs_tol=1e-8))


class Settlement:
    """Independently balance flat-to-long cash flows for either paper fill schedule."""

    def __init__(self, stress):
        self.multiplier = 2 if stress else 1
        self.cash = self.flat_cash = self.mark = self.peak = INITIAL_EQUITY
        self.quantity = self.drawdown = 0.
        self.fees = self.spread = self.slippage = 0.
        self.closed = self.rejections = 0
        self.entry_price = self.entry_ms = self.retry = None
        self.held = 0
        self.day = None
        self.day_open = INITIAL_EQUITY
        self.stopped = False

    def execute(self, event, pending, opening):
        delta = _verify_execution(event,pending,opening,self.mark,self.multiplier)
        if event["status"] != "FILLED":
            if pending["side"] == "SELL":
                self.retry = pending["reason"]
            self.rejections += 1
            return
        buying = pending["side"] == "BUY"
        if (buying and self.quantity) or (not buying and self.quantity != pending["quantity"]):
            raise ValueError("PAPER_POSITION_MISMATCH")
        # Entry fees reduce cash at entry. The reported realized amount is
        # zero until the full exit, then includes the costs of both legs.
        cash = self.cash + delta
        if not _matches(event.get("realized_pnl"), 0. if buying else cash-self.flat_cash):
            raise ValueError("PAPER_REALIZED_MISMATCH")
        self.cash = cash
        self.quantity = pending["quantity"] if buying else 0.
        if not buying:
            self.flat_cash = cash
            self.closed += 1
        fill = event["fill"]
        self.entry_price = fill["fill_price"] if buying else None
        self.entry_ms = event["timestamp_ms"] if buying else None
        self.held = 0
        self.fees += fill["fee"]
        self.spread += fill["spread_cost"]
        self.slippage += fill["slippage_cost"]

    def close(self, step, bar, *, panel_window=None):
        close = bar["close"]
        if self.quantity != step["quantity"]:
            raise ValueError("PAPER_POSITION_MISMATCH")
        if not _matches(step["equity"], self.cash + self.quantity*close):
            raise ValueError("PAPER_EQUITY_MISMATCH")
        today = step["bar_open_ms"] // 86_400_000
        if today != self.day:
            self.day, self.day_open, self.stopped = today, self.mark, False
        self.mark = step["equity"]
        self.peak = max(self.peak,self.mark)
        self.drawdown = max(self.drawdown,1-self.mark/self.peak)

        self.stopped |= self.mark <= self.day_open * (1 - POLICY["daily_loss"])
        guard = "DRAWDOWN_HALT" if self.drawdown >= POLICY["drawdown"] else "DAILY_STOP" if self.stopped else None
        if guard != step["guard"]:
            raise ValueError("PAPER_GUARD_MISMATCH")
        intent = step["next_intent"]
        if intent is not None and (intent["decided_at_ms"] != step["bar_open_ms"] + INTERVAL_MS
                or intent["volume"] != bar["volume"] or type(intent["quantity"]) not in (float,int)
                or not isfinite(intent["quantity"]) or intent["quantity"] <= 0):
            raise ValueError("INVALID_PAPER_INTENT")
        if self.quantity:
            self._check_exit(step,close,guard)
        else:
            self._check_entry(step,close,guard)
        verify_rule_meeting(step["meeting"],panel_window)
        self.retry = None

    def _check_entry(self, step, close, guard):
        """A flat book must explain either an entry or its absence."""
        meeting, event = step["meeting"], step["execution"]
        intent = step["next_intent"]
        verdict = meeting["verdict"]
        if guard:
            reason = guard
        elif event and event["status"] == "FILLED":
            reason = "COOLDOWN"
        elif verdict == "LONG":
            if intent is None:
                raise ValueError("MISSING_PAPER_ENTRY")
            if (intent["side"] != "BUY" or meeting["analysis"]["commander"]["risk_veto"]
                    or intent["reason"] != "CONFIRMED_LONG" or step["reason"] != "CONFIRMED_LONG"
                    or not isclose(intent["quantity"]*close,self.mark*POLICY["allocation"],rel_tol=1e-12)):
                raise ValueError("UNSAFE_PAPER_ENTRY")
            return
        else:
            reason = "LONG_ONLY" if verdict == "SHORT" else meeting["review"]
        if intent is not None or step["reason"] != reason:
            raise ValueError("INVALID_FLAT_DECISION")

    def _check_exit(self, step, close, guard):
        """Check the engine's intent before any delay or gap adapter runs."""
        intent = step["next_intent"]
        self.held += 1
        meeting = step["meeting"]
        move = close / self.entry_price - 1
        reason = self.retry or guard
        if not reason:
            triggers = (
                (meeting["analysis"]["commander"]["risk_veto"], "VOLATILITY_VETO"),
                (move <= -POLICY["stop"], "STOP"),
                (move >= POLICY["take"], "TAKE"),
                (meeting["verdict"] == "SHORT", "OPPOSING_CONSENSUS"),
                (self.held >= POLICY["max_holding_bars"], "TIME_LIMIT"),
            )
            reason = next((name for active,name in triggers if active), None)
        if reason and (not intent or intent["side"] != "SELL"):
            raise ValueError("MISSING_PROTECTIVE_EXIT")
        if (step["reason"] != (reason or "HOLD")
                or (intent and (not reason or intent["reason"] != reason
                                or intent["quantity"] != self.quantity))):
            raise ValueError("INVALID_PAPER_EXIT")

    def protection(self):
        if not self.quantity:
            return None
        return {"entry_ms":self.entry_ms, "entry_price":self.entry_price,
                "stop_close":self.entry_price * (1 - POLICY["stop"]),
                "take_close":self.entry_price * (1 + POLICY["take"]),
                "held_bars":self.held, "limit_bars":POLICY["max_holding_bars"],
                "limit_close_ms":self.entry_ms + POLICY["max_holding_bars"] * INTERVAL_MS}

    def levels(self):
        """Read the same close, UTC opening day and latched stops used in close()."""
        return dict(day_start_ms=self.day * 86_400_000, day_open=self.day_open,
                    day_pnl=self.mark - self.day_open, daily_stopped=self.stopped,
                    daily_floor=self.day_open * (1 - POLICY["daily_loss"]),
                    peak=self.peak, current_drawdown_pct=100 * (1 - self.mark / self.peak),
                    drawdown_floor=self.peak * (1 - POLICY["drawdown"]),
                    drawdown_halted=self.drawdown >= POLICY["drawdown"],
                    protection=self.protection())

    def reconcile(self, summary):
        amounts = {"realized_pnl":self.flat_cash-INITIAL_EQUITY, "total_fees":self.fees,
                   "marked_equity":self.mark, "return_pct":100*(self.mark/INITIAL_EQUITY-1),
                   "max_drawdown_pct":100*self.drawdown}
        if (summary.get("halted") is not (self.drawdown >= POLICY["drawdown"])
                or summary.get("open_quantity") != self.quantity
                or any(type(summary.get(k)) is not int or summary[k] != value for k,value in
                       (("closed_trades",self.closed),("rejections",self.rejections)))
                or any(not _matches(summary.get(k),v) for k,v in amounts.items())):
            raise ValueError("PAPER_SUMMARY_MISMATCH")

    def costs(self):
        return {"fees":self.fees,"spread":self.spread,"slippage":self.slippage,
                "total":self.fees+self.spread+self.slippage,
                "realized":self.flat_cash-INITIAL_EQUITY,
                "unrealized":self.mark-self.flat_cash if self.quantity else 0.}


def verify_risk(steps, history, *, stress=False, summaries=None, reviewed=False, with_levels=False):
    """Check the reconstructed trace against policy independently of decision labels."""
    pending = None
    ledger = Settlement(stress)
    buys = guarded = 0
    if not steps or len(steps) != len(history)-LOOKBACK+1:
        raise ValueError("INCOMPLETE_RISK_TRACE")
    if summaries is not None and len(summaries) != len(steps):
        raise ValueError("INCOMPLETE_SUMMARIES")
    for i,(step,bar) in enumerate(zip(steps,history[LOOKBACK-1:],strict=True)):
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
            ledger.execute(event,pending,bar["open"])
            if event["status"] == "FILLED" and pending["side"] == "BUY":
                buys += 1
        window = history[i:i+LOOKBACK]
        ledger.close(step,bar,panel_window=window if reviewed else None)
        verify_rule_evidence(step["meeting"]["analysis"],window)
        if summaries is not None:
            ledger.reconcile(summaries[i])
        guard = step["guard"]
        if guard:
            guarded += 1
        pending = step["next_intent"]
    result = {"checked_bars":len(steps), "buys":buys,"sells":ledger.closed,"rejected":ledger.rejections,
            "settlement":ledger.costs(),
            "guarded_bars":guarded,"active_guard":guard,"exits_pending":bool(
                pending and pending["side"]=="SELL")}
    if with_levels:
        result["levels"] = ledger.levels()
    return result


def news_coverage_status(health):
    """A successful retry cannot restore the streak without a new observation."""
    if not health:
        return "NO_LOG"
    if health["market_status"] == "FAILED":
        return "UNKNOWN"
    if not health["news_covered_bars"]:
        return "NO_COVERAGE"
    if health["latest_news_status"].get(BACKUP) == "OK":
        return "BACKUP"
    if any(v != "OK" for v in health["latest_news_status"].values()):
        return "PARTIAL"
    return "COVERED"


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
    checks["news"] = news_coverage_status(health)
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
    elif any("LOW_SAMPLE" in c["reviewed"]["failures"] or "LOW_SAMPLE" in c["control_blockers"]
             for c in delayed["scenarios"].values()):
        checks["execution"] = "LOW_SAMPLE"
    elif any(c["control_blockers"] for c in delayed["scenarios"].values()):
        checks["execution"] = "CONTROL_BLOCKED"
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
            "coverage_runs":health["coverage_runs"] if health else None,
            "news_coverage":report["news_health"]["coverage"],
            "last_failure_code":health["last_failure_code"] if health else None,
            "failures_by_code":health["failures_by_code"] if health else None,
            "failure_runs":health["failure_runs"] if health else None,
            "forecast_counts":({k:votes[k] for k in ("recorded","matured","missing","gap","pending")}
                               if votes and votes["status"]=="VERIFIED" else None),
            "forecast_timing":votes.get("forecast_timing") if votes and votes["status"]=="VERIFIED" else None,
            "outstanding":outstanding, "evidence_screen":"BLOCKED" if outstanding else "REVIEW_REQUIRED",
            "decision_id":report["monitor"]["decision_id"],"source":report["source"],
            "last_observation_utc":report["latest_utc"],"risk_checks":risk,"delayed":delayed,
            "seconds_to_market_day":max(0,86400-health["uninterrupted_seconds"]) if health else None,
            "seconds_to_news_day":max(0,86400-health["news_covered_seconds"]) if health else None,
            "unverified":["INDEPENDENT_EDGE","PHYSICAL_DEVICE_RECOVERY","OPERATOR_REVIEW"],
            "unattended_approved":False,"strategy_approved":False,"paper_only":True,
            "orders_enabled":False,"live_trading_approved":False}
