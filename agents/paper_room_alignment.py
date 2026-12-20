"""Offline paired study of label timing. No journal, collector or order interface."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from agents.historical_ohlcv_quality_v244 import read_history, validate_candles
from agents.paper_room_advisors import (Advisor, CLASSES, EPOCHS, EXIT_OFFSET, FEATURES,
                                       HISTORY, Panel, SHRINKAGE, TRAIN_BARS, _probabilities, label)
from agents.paper_room_daily import DAY_BARS, _DailyReview, _frequency
from agents.paper_room_delayed import _historical_replay

TARGETS = ("immediate", "aligned")
SCORE_TOLERANCE = 1e-12


def _train(name, samples, cutoff):
    """Fit the frozen softmax objective on (input vector, class index) pairs."""
    # The registered trainer has a fixed label function. Keep that source frozen.
    # For each class, the observed feature sum is constant across optimizer steps.
    counts = Counter(target for _,target in samples)
    if len(samples) < 500 or len(counts) < 2:
        return Advisor(name, (), len(samples), cutoff)
    observed = [[0.] * 4 for _ in CLASSES]
    for x,target in samples:
        sums = observed[target]
        for j, value in enumerate(x):
            sums[j] += value
    weights = [[0.] * 4 for _ in CLASSES]
    for _ in range(EPOCHS):
        gradient = [[-x for x in sums] for sums in observed]
        for x, _ in samples:
            for line, probability in zip(gradient, _probabilities(weights, x), strict=True):
                for j, value in enumerate(x):
                    line[j] += probability * value
        for line, grad in zip(weights, gradient, strict=True):
            for j, weight in enumerate(line):
                penalty = SHRINKAGE * weight if j else 0.
                line[j] -= .2 * (grad[j] / len(samples) + penalty)
                if not isfinite(line[j]):
                    raise ValueError("INVALID_MODEL")
    return Advisor(name, tuple(map(tuple, weights)), len(samples), cutoff)


def _fit_pair(training):
    if len(training) != TRAIN_BARS:
        raise ValueError("INVALID_TRAINING_LENGTH")
    # Both labels must be known. The immediate arm omits its last extra example.
    indices = range(HISTORY-1, TRAIN_BARS-EXIT_OFFSET-1)
    pairs = [(CLASSES.index(label(training, i)), CLASSES.index(label(training, i+1)))
             for i in indices]
    cutoff = training[-1]["timestamp_ms"]
    models = {key: [] for key in TARGETS}
    for name, extract in FEATURES.items():
        samples = []
        for i, (before, after) in zip(indices, pairs, strict=True):
            features = extract(training[i-HISTORY+1:i+1])
            if features is not None:
                samples.append(((1., *features), before, after))
        for column, key in enumerate(TARGETS, 1):
            models[key].append(_train(name, [(row[0],row[column]) for row in samples], cutoff))
    digest = sha256(json.dumps(training,sort_keys=True,allow_nan=False).encode()).hexdigest()
    panels = {key: Panel(tuple(models[key]), sha256(f"alignment-1/{key}/{digest}".encode()).hexdigest())
              for key in TARGETS}
    fit = {"training_sha256":digest, "cutoff_ms":cutoff, "windows":len(pairs),
           "changed_labels":sum(a != b for a,b in pairs),
           "samples":{model.name:model.observations for model in panels["aligned"].models}}
    return panels, fit


def _compare_scores(control, candidate, arms=TARGETS):
    baseline, treatment = arms
    comparisons = []
    for left, right in zip(control["grids"], candidate["grids"], strict=True):
        if any(left[k] != right[k] for k in ("offset_bars","class_counts","windows")):
            raise ValueError("UNPAIRED_WINDOWS")
        row = {"offset_bars":right["offset_bars"], "windows":right["windows"], "agents":{}}
        for name in FEATURES:
            a, b = left["agents"][name], right["agents"][name]
            delta = None
            if (a["scored"] == b["scored"] == right["windows"] > 0
                    and b["frequency_brier"] is not None):
                if a["frequency_brier"] != b["frequency_brier"]:
                    raise ValueError("UNPAIRED_REFERENCE")
                delta = a["brier"] - b["brier"]
            row["agents"][name] = {f"{baseline}_minus_{treatment}":delta,
                                   f"frequency_minus_{treatment}":b["frequency_minus_model"] if delta is not None else None}
        comparisons.append(row)
    return comparisons


def _evaluate_pair(rows, arms, fit_pair, version, no_gain):
    baseline, treatment = arms
    validate_candles(rows,min_bars=TRAIN_BARS+1)
    fits, references = [], {}
    panels = {key: [] for key in arms}
    for start in range(0,len(rows)-TRAIN_BARS,DAY_BARS):
        training = rows[start:start+TRAIN_BARS]
        pair, fit = fit_pair(training)
        fits.append(fit)
        reference = _frequency(training)
        for key, panel in pair.items():
            panels[key].append(panel)
            references[panel.training_sha256] = reference

    sample = rows[TRAIN_BARS-HISTORY+1:]
    results = {}
    for key in arms:
        daily = _DailyReview(fits[0]["cutoff_ms"],tuple(panels[key]),references)
        results[key] = _historical_replay(rows,sample,daily)
    control, candidate = (results[key] for key in arms)
    for cost, scenario in candidate["delayed"]["scenarios"].items():
        if scenario["rules"] != control["delayed"]["scenarios"][cost]["rules"]:
            raise ValueError("UNPAIRED_RULE_BOOK")
    comparisons = _compare_scores(control["timing_sensitivity"],candidate["timing_sensitivity"],arms)
    failures = []
    if any(score[f"{baseline}_minus_{treatment}"] is None for row in comparisons for score in row["agents"].values()):
        failures.append("INCOMPLETE_PAIRING")
    for field, reason in ((f"{baseline}_minus_{treatment}",no_gain),
                          (f"frequency_minus_{treatment}","NO_FREQUENCY_GAIN")):
        if any(score[field] is not None and score[field] <= SCORE_TOLERANCE
               for row in comparisons for score in row["agents"].values()):
            failures.append(reason)
    if candidate["delayed"]["screen"] != "REVIEW_REQUIRED":
        failures.append("DELAYED_EXECUTION_BLOCKED")
    return {"version":version, "input_sha256":candidate["input_sha256"],
            "fits":fits, "comparisons":comparisons, "arms":results, "failures":failures,
            "screen":"BLOCKED" if failures else "REVIEW_REQUIRED", "paper_only":True,
            "observed_forecasts":False, "independent_oos_verified":False, "orders_enabled":False,
            "live_trading_approved":False, "validated_edge":False, "strategy_approved":False}


def evaluate(rows):
    return _evaluate_pair(rows,TARGETS,_fit_pair,"PAPER_LABEL_ALIGNMENT_1","NO_ALIGNMENT_GAIN")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Offline matched comparison of training labels")
    parser.add_argument("history",type=Path)
    result = evaluate(read_history(parser.parse_args().history))
    print(json.dumps(result,sort_keys=True,allow_nan=False))
    raise SystemExit(2 if result["failures"] else 0)
