"""Receipt-timed paper diagnostics on a previously verified forecast journal."""
from dataclasses import dataclass, replace

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import LOOKBACK, Intent, _Book
from agents.paper_room_checks import Settlement
from agents.paper_room_outcomes import ControlOutcomes, DelayedAttribution, signal_overlap
from agents.paper_room_research import MIN_TRADES, _failures
from agents.paper_room_rule_evidence import verify_rule_evidence


@dataclass(frozen=True)
class _Scheduled:
    intent: Intent
    signal_ms: int
    evidence_ms: int
    open_ms: int

    def describe(self):
        return {"side":self.intent.side, "reason":self.intent.reason,
                "signal_ms":self.signal_ms, "evidence_ms":self.evidence_ms,
                "open_ms":self.open_ms, "quantity":self.intent.quantity}


def _simulate(evidence, votes, *, reviewed, stress):
    history, steps, receipts = evidence
    book = _Book(stress)
    ledger = Settlement(stress)
    attribution = DelayedAttribution(history,receipts)
    outcomes = None if reviewed else ControlOutcomes(receipts, votes)
    scheduled = last_execution = recovery = None
    candidates = vetoes = missed = recovered_prices = 0
    for i in range(min(votes),len(history)):
        bar = history[i]
        ts = bar["timestamp_ms"]
        meeting = steps[i-LOOKBACK+1]["meeting"]
        if steps[i-LOOKBACK+1]["bar_open_ms"] != ts:
            raise ValueError("DELAYED_TRACE_MISMATCH")
        due = scheduled if scheduled and scheduled.open_ms == ts else None
        # The frozen engine checks the execution slot in decided_at_ms.
        # Keep the true evidence time separate and never expose this adapter
        # timestamp as an issued forecast.
        execution_slot = replace(due.intent,decided_at_ms=ts) if due else None
        book.pending = execution_slot
        step = book.close_bar(bar,meeting)
        event = step["execution"]
        candidate = book.pending
        if step["bar_open_ms"] != ts or step["meeting"] != meeting:
            raise ValueError("DELAYED_TRACE_MISMATCH")
        if bool(event) != bool(due):
            raise ValueError("DELAYED_EXECUTION_MISMATCH")
        if due:
            if event["timestamp_ms"] != ts or due.evidence_ms >= ts:
                raise ValueError("EARLY_PAPER_FILL")
            if event["intent"] != vars(execution_slot):
                raise ValueError("DELAYED_EXECUTION_MISMATCH")
            ledger.execute(event,vars(due.intent),bar["open"])
            attribution.attempt(i,due.signal_ms,event)
            if outcomes and event["status"] == "FILLED":
                outcomes.fill(i, i-2, event)
            if i not in receipts:
                recovered_prices += 1
            last_execution = {**due.describe(), "status":event["status"],
                              "price":event.get("fill",{}).get("fill_price"),
                              "backfilled":i not in receipts}
            scheduled = None
        ledger.close(step,bar)
        if step["next_intent"] != (vars(candidate) if candidate else None):
            raise ValueError("DELAYED_INTENT_MISMATCH")
        quantity = ledger.quantity

        # Decisions on the intervening candle arrive after the scheduled
        # open. They cannot replace or cancel that action retroactively.
        if scheduled:
            if scheduled.open_ms != ts+INTERVAL_MS:
                raise ValueError("INVALID_PAPER_SLOT")
            continue
        if i not in receipts:
            # A previously scheduled fill can be reconstructed, but there
            # was no decision here. Reduce exposure on the next direct read.
            if quantity:
                recovery = "OBSERVATION_GAP"
            continue
        if recovery:
            candidate = Intent("SELL",quantity,recovery,ts+INTERVAL_MS,bar["volume"])
            recovery = None
        if not candidate:
            continue
        observed = receipts[i][0]
        issued = observed
        if candidate.side == "BUY":
            if i not in votes:
                missed += 1
                continue
            issued, discussion = votes[i]
            candidates += 1
            if reviewed and discussion["decision"] != "LONG":
                vetoes += 1
                continue
        elif candidate.side != "SELL" or not quantity or candidate.quantity != quantity:
            raise ValueError("UNSAFE_DELAYED_EXIT")
        open_ms = ts+2*INTERVAL_MS
        if (issued < observed or observed.timestamp()*1000 < ts+INTERVAL_MS
                or issued.timestamp()*1000 >= open_ms or candidate.volume != bar["volume"]):
            raise ValueError("INVALID_DELAYED_EVIDENCE")
        scheduled = _Scheduled(candidate,ts,int(issued.timestamp()*1000),open_ms)

    summary = book.summary()
    ledger.reconcile(summary)
    failures = _failures(summary)
    if scheduled:
        failures.append("PENDING_ACTION")
    if step["guard"] and "RISK_HALT" not in failures:
        failures.append("ACTIVE_GUARD")
    costs = ledger.costs()
    run = {"protection":ledger.protection(), "summary":summary,"settlement":costs,
            "closed_attribution":attribution.report(summary,costs),
            "guard":step["guard"], "candidates":candidates,
            "model_vetoes":vetoes, "unrecorded_candidates":missed,
            "reconstructed_attempts":recovered_prices, "last_execution":last_execution,
            "pending":scheduled.describe() if scheduled else None, "failures":failures}
    return (run, outcomes.report(summary) if outcomes else None,
            attribution.open_position(costs,votes), attribution.closed_reviews(votes))


def compare(evidence,votes,now):
    """Use the same entry receipts for the rule control and the model-veto book."""
    history, steps, receipts = evidence
    if not votes or not votes.keys() <= receipts.keys():
        raise ValueError("INVALID_DELAYED_INPUT")
    first = min(votes)
    gaps = missing = awaiting = 0
    for i in range(first,len(history)):
        # The same rule inputs feed all four simulations, including exits
        # during gaps and bars without a learned forecast.
        start = i-LOOKBACK+1
        verify_rule_evidence(steps[start]["meeting"]["analysis"],history[start:i+1])
        if i not in receipts:
            gaps += 1
        elif i not in votes:
            if now.timestamp()*1000 < history[i]["timestamp_ms"]+2*INTERVAL_MS:
                awaiting += 1
            else:
                missing += 1
    cases = {}
    for scenario in ("base","double_cost"):
        stress = scenario == "double_cost"
        control, outcomes, rules_open, rules_closed = _simulate(evidence,votes,reviewed=False,stress=stress)
        tested, _, reviewed_open, reviewed_closed = _simulate(evidence,votes,reviewed=True,stress=stress)
        increment = tested["summary"]["return_pct"] - control["summary"]["return_pct"]
        realized = tested["summary"]["realized_pnl"] - control["summary"]["realized_pnl"]
        # Ignore differences inside the settlement tolerance. An open loss
        # in the rule book cannot establish an advantage for a panel veto.
        if increment <= 0 or realized <= 1e-8:
            tested["failures"].append("NO_INCREMENTAL_RETURN")
        # A fully settled benchmark may lose money. Its sample, risk and
        # execution requirements still apply independently in each scenario.
        blockers = [reason for reason in control["failures"] if reason!="NONPOSITIVE_RESULT"]
        cases[scenario] = {"rules":control,"reviewed":tested,"increment_pct_points":increment,
                           "realized_increment_usdt":realized, "control_blockers":blockers,
                           "control_outcomes":outcomes,
                           "closed_reviews":{"rules":rules_closed,"reviewed":reviewed_closed},
                           "open_positions":{"rules":rules_open,"reviewed":reviewed_open}}
    blocked = gaps or missing or awaiting or any(
        c["control_blockers"] or c["reviewed"]["failures"] for c in cases.values())
    return {"first_signal_ms":history[first]["timestamp_ms"], "bars":len(history)-first,
            "signal_overlap":signal_overlap(evidence,votes),
            "market_gaps":gaps, "missing_records":missing, "awaiting_record":awaiting,
            "minimum_closed_trades":MIN_TRADES, "scenarios":cases,
            "screen":"BLOCKED" if blocked else "REVIEW_REQUIRED", "paper_only":True,
            "orders_enabled":False, "used_for_book":False, "validated_edge":False}


def historical(rows, *, include_meetings=False):
    """Counterfactual delay sensitivity only. Never write to an observer or a journal."""
    from agents.historical_ohlcv_quality_v244 import validate_candles
    from agents.paper_room_advisors import TRAIN_BARS
    from agents.paper_room_daily import DailyModels

    validate_candles(rows,min_bars=TRAIN_BARS+1)
    sample = rows[TRAIN_BARS-LOOKBACK+1:]
    panels = DailyModels.from_history(rows[:TRAIN_BARS]).bind(sample)
    return _historical_replay(rows, sample, panels, include_meetings=include_meetings)


def _historical_replay(rows, sample, panels, *, include_meetings=False):
    """Shared offline schedule for the original and matched-label experiments."""
    from datetime import datetime, timedelta, timezone
    from hashlib import sha256
    import json
    from agents.paper_room import replay
    from agents.paper_room_minutes import checked_discussion
    from agents.paper_room_scoring import timing_sensitivity, vote_limits

    baseline = replay(sample,trace=True)
    steps = baseline["timeline"]
    receipts, votes = {}, {}
    for i,step in enumerate(steps,LOOKBACK-1):
        close = datetime.fromtimestamp((step["bar_open_ms"]+INTERVAL_MS)/1000,timezone.utc)
        receipts[i] = (close+timedelta(seconds=15),None)
        issued = close+timedelta(seconds=60)
        meeting = step["meeting"]
        window = sample[i-LOOKBACK+1:i+1]
        discussion = checked_discussion(panels,window,meeting)
        votes[i] = (issued,discussion)
    delayed = compare((sample,steps,receipts),votes,issued)
    result = {"mode":"HYPOTHETICAL_TIMING", "observed_forecasts":False,
            "input_sha256":sha256(json.dumps(rows,sort_keys=True,allow_nan=False).encode()).hexdigest(),
            "daily_fits":len(panels.panels), "delayed":delayed,
            "fit_limits":[{"training_sha256":panel.training_sha256,
                           "trained_through_ms":panel.models[0].trained_through_ms,
                           "vote_limits":vote_limits(panel)} for panel in panels.panels],
            "timing_sensitivity":timing_sensitivity(sample,votes,panels.references),
            "immediate_rules":{"base":baseline["summary"],
                               "double_cost":replay(sample,stress=True)["summary"]},
            "paper_only":True, "orders_enabled":False, "strategy_approved":False,
            "validated_edge":False, "live_trading_approved":False}
    if include_meetings:
        # Optional in-memory evidence for the analysis workspace only.
        # Keep the CLI, matched experiments and default report unchanged.
        result["meetings"] = [(step["bar_open_ms"], step["meeting"], votes[i][1])
                              for i,step in enumerate(steps,LOOKBACK-1)]
    return result


if __name__ == "__main__":
    import argparse
    import json
    from pathlib import Path
    from agents.historical_ohlcv_quality_v244 import read_history

    parser = argparse.ArgumentParser(description="Offline historical comparison using hypothetical receipt times")
    parser.add_argument("history",type=Path)
    result = historical(read_history(parser.parse_args().history))
    print(json.dumps(result,sort_keys=True,allow_nan=False))
    raise SystemExit(2 if result["delayed"]["screen"]=="BLOCKED" else 0)
