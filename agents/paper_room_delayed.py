"""Receipt-timed paper diagnostics on a previously verified forecast journal."""
from dataclasses import dataclass, replace
from math import isclose

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import INITIAL_EQUITY, LOOKBACK, POLICY, Intent, _Book
from agents.paper_room_checks import _verify_execution
from agents.paper_room_research import MIN_TRADES, _failures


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
    cash, quantity = INITIAL_EQUITY, 0.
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
        book.pending = replace(due.intent,decided_at_ms=ts) if due else None
        previous_mark = book.mark
        step = book.close_bar(bar,meeting)
        event = step["execution"]
        candidate = book.pending
        if bool(event) != bool(due):
            raise ValueError("DELAYED_EXECUTION_MISMATCH")
        if due:
            if event["timestamp_ms"] != ts or due.evidence_ms >= ts:
                raise ValueError("EARLY_PAPER_FILL")
            cash += _verify_execution(event,vars(due.intent),bar["open"],previous_mark,2 if stress else 1)
            if event["status"] == "FILLED":
                quantity = due.intent.quantity if due.intent.side == "BUY" else 0.
            if i not in receipts:
                recovered_prices += 1
            last_execution = {**due.describe(), "status":event["status"],
                              "price":event.get("fill",{}).get("fill_price"),
                              "backfilled":i not in receipts}
            scheduled = None
        if (step["quantity"] != quantity or
                not isclose(cash+quantity*bar["close"],book.mark,rel_tol=1e-12,abs_tol=1e-8)):
            raise ValueError("DELAYED_CASH_MISMATCH")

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
            if (quantity or step["guard"] or meeting["verdict"] != "LONG"
                    or meeting["analysis"]["commander"]["risk_veto"]
                    or not isclose(candidate.quantity*bar["close"],book.mark*POLICY["allocation"],
                                   rel_tol=1e-12)):
                raise ValueError("UNSAFE_DELAYED_ENTRY")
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
    failures = _failures(summary)
    if scheduled:
        failures.append("PENDING_ACTION")
    if step["guard"] and "RISK_HALT" not in failures:
        failures.append("ACTIVE_GUARD")
    return {"summary":summary, "guard":step["guard"], "candidates":candidates,
            "model_vetoes":vetoes, "unrecorded_candidates":missed,
            "reconstructed_attempts":recovered_prices, "last_execution":last_execution,
            "pending":scheduled.describe() if scheduled else None, "failures":failures}


def compare(evidence,votes,now):
    """Use the same entry receipts for the rule control and the model-veto book."""
    history, _, receipts = evidence
    if not votes or not votes.keys() <= receipts.keys():
        raise ValueError("INVALID_DELAYED_INPUT")
    first = min(votes)
    gaps = missing = awaiting = 0
    for i in range(first,len(history)):
        if i not in receipts:
            gaps += 1
        elif i not in votes:
            if now.timestamp()*1000 < history[i]["timestamp_ms"]+2*INTERVAL_MS:
                awaiting += 1
            else:
                missing += 1
    cases = {}
    for scenario in ("base","double_cost"):
        control, tested = (_simulate(evidence,votes,reviewed=reviewed,stress=scenario=="double_cost")
                           for reviewed in (False,True))
        increment = tested["summary"]["return_pct"] - control["summary"]["return_pct"]
        if increment <= 0:
            tested["failures"].append("NO_INCREMENTAL_RETURN")
        cases[scenario] = {"rules":control,"reviewed":tested,"increment_pct_points":increment}
    blocked = gaps or missing or awaiting or any(c["reviewed"]["failures"] for c in cases.values())
    return {"first_signal_ms":history[first]["timestamp_ms"], "bars":len(history)-first,
            "market_gaps":gaps, "missing_records":missing, "awaiting_record":awaiting,
            "minimum_closed_trades":MIN_TRADES, "scenarios":cases,
            "screen":"BLOCKED" if blocked else "REVIEW_REQUIRED", "paper_only":True,
            "orders_enabled":False, "used_for_book":False, "validated_edge":False}


def historical(rows):
    """Counterfactual delay sensitivity only. Never write to an observer or a journal."""
    from datetime import datetime, timedelta, timezone
    from hashlib import sha256
    import json
    from agents.historical_ohlcv_quality_v244 import validate_candles
    from agents.paper_room import replay
    from agents.paper_room_advisors import TRAIN_BARS
    from agents.paper_room_daily import DailyModels

    validate_candles(rows,min_bars=TRAIN_BARS+1)
    sample = rows[TRAIN_BARS-LOOKBACK+1:]
    panels = DailyModels.from_history(rows[:TRAIN_BARS]).bind(sample)
    baseline = replay(sample,trace=True)
    steps = baseline["timeline"]
    receipts, votes = {}, {}
    for i,step in enumerate(steps,LOOKBACK-1):
        close = datetime.fromtimestamp((step["bar_open_ms"]+INTERVAL_MS)/1000,timezone.utc)
        receipts[i] = (close+timedelta(seconds=15),None)
        issued = close+timedelta(seconds=60)
        meeting = step["meeting"]
        votes[i] = (issued,panels.discuss(sample[i-LOOKBACK+1:i+1],meeting["verdict"],
                                         meeting["analysis"]["commander"]["risk_veto"]))
    delayed = compare((sample,steps,receipts),votes,issued)
    return {"mode":"HYPOTHETICAL_TIMING", "observed_forecasts":False,
            "input_sha256":sha256(json.dumps(rows,sort_keys=True,allow_nan=False).encode()).hexdigest(),
            "daily_fits":len(panels.panels), "delayed":delayed,
            "immediate_rules":{"base":baseline["summary"],
                               "double_cost":replay(sample,stress=True)["summary"]},
            "paper_only":True, "orders_enabled":False, "strategy_approved":False,
            "validated_edge":False, "live_trading_approved":False}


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
