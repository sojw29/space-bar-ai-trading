"""Time-ordered comparison of the unchanged rule book with a local model veto."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from agents.historical_ohlcv_quality_v244 import read_history, validate_candles
from agents.paper_room import LOOKBACK, replay
from agents.paper_room_advisors import CLASSES, EXIT_OFFSET, TRAIN_BARS, label, train
from agents.paper_room_attribution import diagnostics, signal_regimes
from agents.paper_room_research import FOLDS, _failures

MIN_TEST_BARS = 288


def _scores(panel, sample):
    # Non-overlapping forward intervals. Training-only class frequencies
    # are a better comparator than assuming three equally likely outcomes.
    totals = {m.name: Counter() for m in panel.models}
    for i in range(LOOKBACK-1,len(sample)-EXIT_OFFSET,EXIT_OFFSET):
        actual = label(sample,i)
        for model in panel.models:
            vote = model.predict(sample[i-LOOKBACK+1:i+1])
            result = totals[model.name]
            result["windows"] += 1
            if vote["probabilities"] is None:
                continue
            result["scored"] += 1
            if vote["decision"] != "WAIT":
                result["directional"] += 1
                result["correct_direction"] += int(vote["decision"] == actual)
            result["brier_sum"] += sum((prob-int(actual == key))**2
                                       for key,prob in vote["probabilities"].items())
    return {name: {"windows": r["windows"], "scored": r["scored"],
                   "directional": r["directional"], "correct_direction": r["correct_direction"],
                   "brier": r["brier_sum"]/r["scored"] if r["scored"] else None}
            for name,r in totals.items()}


def study(rows):
    validate_candles(rows, min_bars=TRAIN_BARS + MIN_TEST_BARS*FOLDS)
    regimes = signal_regimes(rows)
    boundaries = [TRAIN_BARS+(len(rows)-TRAIN_BARS)*i//FOLDS for i in range(FOLDS+1)]
    folds, failures = [], []
    inferred = False
    for index,(start,end) in enumerate(zip(boundaries,boundaries[1:]),1):
        training = rows[start-TRAIN_BARS:start]
        panel = train(training)
        sample = rows[start-LOOKBACK+1:end]
        scores = _scores(panel,sample)
        counts = Counter(label(training,i) for i in range(LOOKBACK-1,TRAIN_BARS-EXIT_OFFSET))
        frequencies = {k: counts[k]/counts.total() for k in CLASSES}
        labels = [label(sample,i) for i in range(LOOKBACK-1,len(sample)-EXIT_OFFSET,EXIT_OFFSET)]
        baseline = sum(sum((frequencies[k]-int(actual==k))**2 for k in CLASSES)
                       for actual in labels)/len(labels)
        fold = {"index": index, "training_first_ms":training[0]["timestamp_ms"],
                "training_last_ms":training[-1]["timestamp_ms"],
                "test_first_ms":rows[start]["timestamp_ms"], "test_last_ms":rows[end-1]["timestamp_ms"],
                "training_sha256": panel.training_sha256, "scores": scores,
                "frequency_brier":baseline}
        for name,score in scores.items():
            if score["scored"] != score["windows"] or score["brier"] >= baseline:
                failures.append({"fold":index,"agent":name,"reasons":["UNPROVEN_FORECAST"]})
        for scenario,stress in (("base",False),("double_cost",True)):
            rules = replay(sample,stress=stress)
            reference = rules["summary"]
            tested = replay(sample,stress=stress,panel=panel)
            inferred |= tested["model_inference_performed"]
            summary = tested["summary"]
            fold[scenario] = {"rules": reference, "reviewed": summary,
                              "rules_diagnostics": diagnostics(sample, rules, regimes),
                              "reviewed_diagnostics": diagnostics(sample, tested, regimes),
                              "vetoes": tested["decisions"].get("MODEL_ABSTENTION",0)}
            reasons = _failures(summary)
            if summary["return_pct"] <= reference["return_pct"]:
                reasons.append("NO_INCREMENTAL_RETURN")
            if reasons:
                failures.append({"fold":index,"scenario":scenario,"reasons":reasons})
        folds.append(fold)
    return {"version":"PAPER_WALK_FORWARD_1","folds":folds,"failures":failures,
            "input_sha256": sha256(json.dumps(rows,sort_keys=True,allow_nan=False).encode()).hexdigest(),
            "screen":"BLOCKED" if failures else "REVIEW_REQUIRED",
            "model_inference_performed":inferred,"external_model_calls":0,
            "paper_only":True,"orders_enabled":False,"live_trading_approved":False,
            "independent_oos_verified":False,"validated_edge":False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Local model walk-forward evaluation")
    parser.add_argument("history", type=Path)
    report = study(read_history(parser.parse_args().history))
    print(json.dumps(report,indent=2,allow_nan=False))
    raise SystemExit(2 if report["failures"] else 0)
