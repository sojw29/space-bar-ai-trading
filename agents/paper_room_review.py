"""Explain the existing model panel against the unchanged base-cost rule book."""
import argparse
from collections import Counter
import json
from pathlib import Path

from agents.historical_ohlcv_quality_v244 import read_history
from agents.paper_room import LOOKBACK, replay
from agents.paper_room_advisors import CLASSES, EXIT_OFFSET, FEATURES, TRAIN_BARS, label, train
from agents.paper_room_walkforward import study


def _agent():
    return {"votes": Counter(), "entry_reasons": Counter(), "entry_votes": Counter(),
            "max_entry_long_probability": None, "scored": 0, "directional": 0,
            "correct_direction": 0, "brier": None}


def _outcomes():
    return {"closed": 0, "wins": 0, "losses": 0, "realized_pnl": 0.}


def review_window(rows, steps, panel, *, observed=None):
    """Replay opinions on rule intents. Scores use completed, disjoint label windows."""
    if len(steps) != len(rows)-LOOKBACK+1 or not steps:
        raise ValueError("REVIEW_LENGTH_MISMATCH")
    agents = {key: _agent() for key in FEATURES}
    losses = Counter()
    reasons = Counter()
    outcomes = {key: _outcomes() for key in ("confirmed", "unconfirmed", "gap")}
    seen = set(range(len(steps))) if observed is None else observed
    samples = skipped = 0
    pending = holding = None
    interrupted = False
    for j, step in enumerate(steps):
        i = j + LOOKBACK-1
        if rows[i]["timestamp_ms"] != step["bar_open_ms"] or "local_panel" in step["meeting"]:
            raise ValueError("EXPECTED_ALIGNED_RULE_TRACE")
        # An execution precedes this bar's decision. Keep the entry's original
        # review even if an exit is delayed by a participation rejection.
        execution = step["execution"]
        if j not in seen:
            interrupted = True
        if execution and execution["status"] == "FILLED":
            if execution["fill"]["side"] == "BUY":
                if pending is None or holding is not None:
                    raise ValueError("UNMATCHED_RULE_ENTRY")
                holding = pending
            else:
                if holding is None:
                    raise ValueError("UNMATCHED_RULE_EXIT")
                bucket = outcomes["gap" if interrupted else holding]
                pnl = execution["realized_pnl"]
                bucket["closed"] += 1
                bucket["wins"] += int(pnl > 0)
                bucket["losses"] += int(pnl < 0)
                bucket["realized_pnl"] += pnl
                holding = None
        pending = None
        intent = step["next_intent"]
        entry = intent is not None and intent["side"] == "BUY"
        if entry:
            interrupted = j not in seen
            pending = "gap"

        matured = j % EXIT_OFFSET == 0 and j + EXIT_OFFSET < len(steps)
        if matured and not all(k in seen for k in range(j, j+EXIT_OFFSET+1)):
            skipped += 1
            matured = False
        if j not in seen:
            continue
        meeting = step["meeting"]
        discussion = panel.discuss(rows[i-LOOKBACK+1:i+1], meeting["verdict"],
                                   meeting["analysis"]["commander"]["risk_veto"])
        if entry:
            reasons[discussion["reason"]] += 1
            pending = "confirmed" if discussion["decision"] == "LONG" else "unconfirmed"
        # Read a future outcome only after the forecast has been computed.
        if matured:
            target = label(rows, i)
            samples += 1
        for vote in discussion["votes"]:
            key = vote["agent"]
            stats = agents[key]
            decision = vote["decision"]
            stats["votes"][decision] += 1
            probs = vote["probabilities"]
            if entry:
                stats["entry_votes"][decision] += 1
                stats["entry_reasons"][vote["reason"]] += 1
                if probs is not None:
                    stats["max_entry_long_probability"] = max(
                        stats["max_entry_long_probability"] or 0., probs["LONG"])
            if matured and probs is not None:
                stats["scored"] += 1
                if decision != "WAIT":
                    stats["directional"] += 1
                    stats["correct_direction"] += int(decision == target)
                losses[key] += sum((probs[k]-int(target == k))**2 for k in CLASSES)

    for key, stats in agents.items():
        if stats["scored"]:
            stats["brier"] = losses[key] / stats["scored"]
    return {"agents": agents, "training_sha256": panel.training_sha256,
            "decisions": len(seen), "skipped_bars": len(steps)-len(seen),
            "windows": samples, "skipped_windows": skipped,
            "entry_intents": reasons.total(), "entry_reviews": reasons,
            "rule_outcomes": outcomes, "used_for_book": False, "retrospective": True}


def totals(reviews):
    """Count events across disjoint test windows without compounding reset books."""
    result = {field: sum(f[field] for f in reviews)
              for field in ("entry_intents", "reviewed_book_vetoes")}
    result["confirmations"] = sum(f["entry_reviews"].get("CONFIRMED", 0) for f in reviews)
    result["rule_outcomes"] = {
        group: {field: sum(f["rule_outcomes"][group][field] for f in reviews)
                for field in ("closed", "wins", "losses")}
        for group in ("confirmed", "unconfirmed", "gap")}
    result["max_entry_long_probability"] = max(
        (a["max_entry_long_probability"] for f in reviews for a in f["agents"].values()
         if a["max_entry_long_probability"] is not None), default=None)
    return result


def explain(rows):
    """Match training, score windows and ledger totals to the existing study."""
    baseline = study(rows)
    index = {row["timestamp_ms"]: i for i, row in enumerate(rows)}
    reviews = []
    for fold in baseline["folds"]:
        start, end = index[fold["test_first_ms"]], index[fold["test_last_ms"]]+1
        panel = train(rows[start-TRAIN_BARS:start])
        sample = rows[start-LOOKBACK+1:end]
        book = replay(sample, trace=True)
        review = review_window(sample, book["timeline"], panel)
        if (review["training_sha256"] != fold["training_sha256"]
                or book["summary"] != fold["base"]["rules"]):
            raise ValueError("RULE_REVIEW_DIVERGENCE")
        for key, expected in fold["scores"].items():
            actual = review["agents"][key]
            if (expected["windows"] != review["windows"]
                    or any(expected[k] != actual[k] for k in ("scored", "directional",
                                                             "correct_direction", "brier"))):
                raise ValueError("FORECAST_REVIEW_DIVERGENCE")
        reviews.append({"index": fold["index"], "start_ms": fold["test_first_ms"],
                        "end_ms": fold["test_last_ms"], "reviewed_book_vetoes": fold["base"]["vetoes"],
                        "frequency_brier": fold["frequency_brier"], **review})
    return {"version": "PAPER_REVIEW_1", "input_sha256": baseline["input_sha256"],
            "totals": totals(reviews), "folds": reviews, "walk_forward_screen": baseline["screen"], "paper_only": True,
            "orders_enabled": False, "strategy_approved": False, "validated_edge": False,
            "live_trading_approved": False, "independent_oos_verified": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Explain historical model votes without changing the policy")
    parser.add_argument("history", type=Path)
    args = parser.parse_args()
    print(json.dumps(explain(read_history(args.history)), indent=2, allow_nan=False))
