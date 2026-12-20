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


def _train(name, samples, column, cutoff):
    """Fit the same softmax objective on either column of a common sample table."""
    # The registered trainer has a fixed label function. Keep that source frozen.
    # For each class, the observed feature sum is constant across optimizer steps.
    counts = Counter(row[column] for row in samples)
    if len(samples) < 500 or len(counts) < 2:
        return Advisor(name, (), len(samples), cutoff)
    observed = [[0.] * 4 for _ in CLASSES]
    for row in samples:
        sums = observed[row[column]]
        for j, value in enumerate(row[0]):
            sums[j] += value
    weights = [[0.] * 4 for _ in CLASSES]
    for _ in range(EPOCHS):
        gradient = [[-x for x in sums] for sums in observed]
        for x, _, _ in samples:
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
            models[key].append(_train(name, samples, column, cutoff))
    digest = sha256(json.dumps(training,sort_keys=True,allow_nan=False).encode()).hexdigest()
    panels = {key: Panel(tuple(models[key]), sha256(f"alignment-1/{key}/{digest}".encode()).hexdigest())
              for key in TARGETS}
    fit = {"training_sha256":digest, "cutoff_ms":cutoff, "windows":len(pairs),
           "changed_labels":sum(a != b for a,b in pairs),
           "samples":{model.name:model.observations for model in panels["aligned"].models}}
    return panels, fit


def _compare_scores(control, aligned):
    comparisons = []
    for left, right in zip(control["grids"], aligned["grids"], strict=True):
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
            row["agents"][name] = {"immediate_minus_aligned":delta,
                                   "frequency_minus_aligned":b["frequency_minus_model"] if delta is not None else None}
        comparisons.append(row)
    return comparisons


def evaluate(rows):
    validate_candles(rows,min_bars=TRAIN_BARS+1)
    fits, references = [], {}
    panels = {key: [] for key in TARGETS}
    for start in range(0,len(rows)-TRAIN_BARS,DAY_BARS):
        training = rows[start:start+TRAIN_BARS]
        pair, fit = _fit_pair(training)
        fits.append(fit)
        reference = _frequency(training)
        for key, panel in pair.items():
            panels[key].append(panel)
            references[panel.training_sha256] = reference

    sample = rows[TRAIN_BARS-HISTORY+1:]
    results = {}
    for key in TARGETS:
        daily = _DailyReview(fits[0]["cutoff_ms"],tuple(panels[key]),references)
        results[key] = _historical_replay(rows,sample,daily)
    control, aligned = (results[key] for key in TARGETS)
    for cost, scenario in aligned["delayed"]["scenarios"].items():
        if scenario["rules"] != control["delayed"]["scenarios"][cost]["rules"]:
            raise ValueError("UNPAIRED_RULE_BOOK")
    comparisons = _compare_scores(control["timing_sensitivity"],aligned["timing_sensitivity"])
    failures = []
    if any(score["immediate_minus_aligned"] is None for row in comparisons for score in row["agents"].values()):
        failures.append("INCOMPLETE_PAIRING")
    for field, reason in (("immediate_minus_aligned","NO_ALIGNMENT_GAIN"),
                          ("frequency_minus_aligned","NO_FREQUENCY_GAIN")):
        if any(score[field] is not None and score[field] <= SCORE_TOLERANCE
               for row in comparisons for score in row["agents"].values()):
            failures.append(reason)
    if aligned["delayed"]["screen"] != "REVIEW_REQUIRED":
        failures.append("DELAYED_EXECUTION_BLOCKED")
    return {"version":"PAPER_LABEL_ALIGNMENT_1", "input_sha256":aligned["input_sha256"],
            "fits":fits, "comparisons":comparisons, "arms":results, "failures":failures,
            "screen":"BLOCKED" if failures else "REVIEW_REQUIRED", "paper_only":True,
            "observed_forecasts":False, "independent_oos_verified":False, "orders_enabled":False,
            "live_trading_approved":False, "validated_edge":False, "strategy_approved":False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Offline matched comparison of training labels")
    parser.add_argument("history",type=Path)
    result = evaluate(read_history(parser.parse_args().history))
    print(json.dumps(result,sort_keys=True,allow_nan=False))
    raise SystemExit(2 if result["failures"] else 0)
