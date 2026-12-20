"""Descriptive probability losses at non-overlapping directional V26 proposals."""
from collections import Counter
from hashlib import sha256
import json
from math import fsum

from agents.historical_ohlcv_quality_v244 import validate_candles
from agents.paper_room import LOOKBACK, replay
from agents.paper_room_advisors import CLASSES, EXIT_OFFSET, FEATURES, TRAIN_BARS, label
from agents.paper_room_daily import DailyModels
from agents.paper_room_minutes import checked_discussion, verify_rule_meeting

SPAN = EXIT_OFFSET + 2  # Signal through the delayed exit, inclusive.
EXCLUSIONS = ("indirect", "overlap", "unrecorded", "pending", "gap", "incomplete", "no_reference")


class _Side:
    def __init__(self):
        self.counts = Counter()
        self.losses = {key:[] for key in (*FEATURES, "mean", "frequency", "prior")}

    def score(self, side, discussion, references, hit):
        votes = discussion["votes"]
        forecasts = {v["agent"]:v["probabilities"] for v in votes}
        if forecasts.keys() != FEATURES.keys() or len(votes) != len(FEATURES):
            raise ValueError("INVALID_TRADER_SET")
        if None in forecasts.values():
            self.counts["incomplete"] += 1
            return
        if references is None:
            self.counts["no_reference"] += 1
            return
        probabilities = {name:p[side] for name,p in forecasts.items()}
        probabilities["mean"] = fsum(probabilities.values()) / len(probabilities)
        freq = references[discussion["training_sha256"]][CLASSES.index(side)]
        probabilities["frequency"] = freq
        probabilities["prior"] = (self.counts["hits"] + freq) / (self.counts["scored"] + 1)
        for name,p in probabilities.items():
            self.losses[name].append((p - hit)**2)
        self.counts["scored"] += 1
        self.counts["hits"] += hit

    def report(self):
        n = self.counts["scored"]
        scores = None
        if n:
            loss = {key:fsum(values)/n for key,values in self.losses.items()}
            scores = {"frequency_brier":loss["frequency"], "prior_brier":loss["prior"],
                      "forecasts":{key:{"brier":loss[key],
                                        "frequency_minus_model":loss["frequency"]-loss[key],
                                        "prior_minus_model":loss["prior"]-loss[key]}
                                   for key in (*FEATURES,"mean")}}
        return {"proposals":self.counts["proposals"], "scored":n, "hits":self.counts["hits"],
                "excluded":{key:self.counts[key] for key in EXCLUSIONS}, "scores":scores}


def _compare(evidence, first, limit, discussion_at, references):
    history, steps, receipts = evidence
    sides = {side:_Side() for side in ("LONG","SHORT")}
    eligible = first
    for i in range(first,limit+1):
        side = steps[i-LOOKBACK+1]["meeting"]["verdict"]
        if side == "WAIT":
            continue
        sample = sides[side]
        counts = sample.counts
        counts["proposals"] += 1
        if i not in receipts:
            counts["indirect"] += 1
            continue
        if i < eligible:
            counts["overlap"] += 1
            continue
        # Reserve before testing forecast availability or reading future bars.
        eligible = i + SPAN
        discussion = discussion_at(i)
        if discussion is None:
            counts["unrecorded"] += 1
        elif eligible > len(history):
            counts["pending"] += 1
        elif any(j not in receipts for j in range(i+1,eligible)):
            counts["gap"] += 1
        else:
            sample.score(side,discussion,references,int(label(history,i+1)==side))
    return {"span_bars":SPAN, "sides":{key:value.report() for key,value in sides.items()},
            "used_for_book":False, "used_for_screen":False}


def signal_skill(evidence, votes, limit, references):
    """Use only the already audited timeline and replay-verified journal."""
    return _compare(evidence,min(votes),limit,lambda i:votes[i][1] if i in votes else None,references)


def historical(rows):
    """Use the unchanged daily trainer on a continuous historical series."""
    validate_candles(rows,min_bars=TRAIN_BARS+1)
    sample = rows[TRAIN_BARS-LOOKBACK+1:]
    panels = DailyModels.from_history(rows[:TRAIN_BARS]).bind(sample)
    steps = replay(sample,trace=True)["timeline"]
    for step in steps:
        verify_rule_meeting(step["meeting"])

    def discussion_at(i):
        start = i-LOOKBACK+1
        return checked_discussion(panels,sample[start:i+1],steps[start]["meeting"])

    first = LOOKBACK-1
    evidence = sample,steps,range(first,len(sample))
    return {"mode":"HYPOTHETICAL_TIMING", "observed_forecasts":False,
            "input_sha256":sha256(json.dumps(rows,sort_keys=True,allow_nan=False).encode()).hexdigest(),
            "daily_fits":len(panels.panels),
            "signal_skill":_compare(evidence,first,len(sample)-1,discussion_at,panels.references),
            "paper_only":True, "orders_enabled":False, "validated_edge":False,
            "independent_oos_verified":False}


if __name__ == "__main__":
    import argparse
    from pathlib import Path
    from agents.historical_ohlcv_quality_v244 import read_history

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("history",type=Path)
    print(json.dumps(historical(read_history(parser.parse_args().history)),sort_keys=True,allow_nan=False))
