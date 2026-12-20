"""Offline paired test of training-only feature standardization for the paper panel."""
import argparse
from dataclasses import replace
from hashlib import sha256
import json
from math import fsum, isfinite, sqrt
from pathlib import Path

from agents.historical_ohlcv_quality_v244 import read_history
from agents.paper_room_advisors import (CLASSES, EXIT_OFFSET, FEATURES, HISTORY, Panel,
                                       TRAIN_BARS, label, train)
from agents.paper_room_alignment import _evaluate_pair, _train


def _standardized(name, samples, cutoff):
    """Return an ordinary raw-feature Advisor so forecast checks stay unchanged."""
    if not samples:
        return _train(name, [], cutoff), None
    columns = list(zip(*(x for x,_ in samples),strict=True))
    means = [fsum(column)/len(column) for column in columns]
    spreads = [sqrt(fsum((v-m)**2 for v in col)/len(col)) for col,m in zip(columns,means)]
    # Ignore near-constant training columns rather than magnifying roundoff.
    scales = [s if s>=1e-8 else 0. for s in spreads]
    def transform(x):
        return (1., *((v-m)/s if s else 0. for v,m,s in zip(x,means,scales,strict=True)))

    model = _train(name, [(transform(x),target) for x,target in samples], cutoff)
    raw = []
    for row in model.weights:
        slopes = tuple(w/s if s else 0. for w,s in zip(row[1:],scales,strict=True))
        intercept = row[0]-fsum(w*m for w,m in zip(slopes,means))
        if not all(isfinite(w) for w in (intercept,*slopes)):
            raise ValueError("INVALID_MODEL")
        raw.append((intercept,*slopes))
    return replace(model,weights=tuple(raw)), {"means":means,"scales":scales}


def _fit_pair(training):
    if len(training)!=TRAIN_BARS:
        raise ValueError("INVALID_TRAINING_LENGTH")
    original = train(training)
    cutoff = training[-1]["timestamp_ms"]
    models, transforms = [], {}
    for control in original.models:
        name = control.name
        samples = []
        for i in range(HISTORY-1,TRAIN_BARS-EXIT_OFFSET):
            x = FEATURES[name](training[i-HISTORY+1:i+1])
            if x is not None:
                samples.append((x,CLASSES.index(label(training,i))))
        if len(samples)!=control.observations:
            raise ValueError("UNPAIRED_TRAINING")
        model, transforms[name] = _standardized(name,samples,cutoff)
        models.append(model)
    digest = original.training_sha256
    candidate = Panel(tuple(models),sha256(f"scaling-1/{digest}".encode()).hexdigest())
    return {"original":original,"scaled":candidate}, {
        "training_sha256":digest, "cutoff_ms":cutoff, "transforms":transforms,
        "samples":{model.name:model.observations for model in models}}


def evaluate(rows):
    return _evaluate_pair(rows,("original","scaled"),_fit_pair,"PAPER_FEATURE_SCALING_1","NO_SCALING_GAIN")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare fixed raw and training-standardized inputs offline")
    parser.add_argument("history",type=Path)
    result = evaluate(read_history(parser.parse_args().history))
    print(json.dumps(result,sort_keys=True,allow_nan=False))
    raise SystemExit(2 if result["failures"] else 0)
