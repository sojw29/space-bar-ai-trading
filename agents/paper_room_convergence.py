"""Offline paired study of the frozen softmax objective after 24 updates."""
import argparse
from dataclasses import replace
from hashlib import sha256
import json
from math import exp, fsum, isfinite, log
from pathlib import Path

from agents.historical_ohlcv_quality_v244 import read_history
from agents.paper_room_advisors import (CLASSES, EPOCHS, EXIT_OFFSET, FEATURES, HISTORY,
                                       Panel, SHRINKAGE, TRAIN_BARS, label, train)
from agents.paper_room_alignment import _evaluate_pair

GRADIENT_LIMIT = 1e-7
MAX_STEPS = 100
WIDTH = 4  # Intercept and three features per class.


def _loss_gradient(weights, samples):
    """Mean cross entropy plus the original L2 penalty on slopes only."""
    gradient = [0.] * len(weights)
    offsets = range(0,len(weights),WIDTH)
    loss = 0.
    for x, target in samples:
        _,a,b,c = x
        logits = [weights[k]+a*weights[k+1]+b*weights[k+2]+c*weights[k+3] for k in offsets]
        peak = max(logits)
        numerators = [exp(z-peak) for z in logits]
        total = sum(numerators)
        loss += log(total)+(peak-logits[target])
        for j,k in enumerate(offsets):
            residual = numerators[j]/total - (j==target)
            gradient[k] += residual
            gradient[k+1] += residual*a
            gradient[k+2] += residual*b
            gradient[k+3] += residual*c
    n = len(samples)
    loss /= n
    for i,w in enumerate(weights):
        gradient[i] /= n
        if i%WIDTH:
            loss += .5*SHRINKAGE*w*w
            gradient[i] += SHRINKAGE*w
    if not isfinite(loss) or not all(map(isfinite,gradient)):
        raise ValueError("NONFINITE_OBJECTIVE")
    return loss,gradient


def _dot(a,b):
    return fsum(x*y for x,y in zip(a,b,strict=True))


def _step(inverse, weights, loss, gradient, samples):
    """One inverse BFGS update with bounded Armijo backtracking."""
    direction = [-_dot(row,gradient) for row in inverse]
    slope = _dot(direction,gradient)
    if slope>=0:
        return None
    scale = 1.
    for _ in range(24):
        point = [w+scale*d for w,d in zip(weights,direction,strict=True)]
        value,grad = _loss_gradient(point,samples)
        if value <= loss+1e-4*scale*slope:
            break
        scale *= .5
    else:
        return None
    s = [x-y for x,y in zip(point,weights,strict=True)]
    y = [x-z for x,z in zip(grad,gradient,strict=True)]
    curvature = _dot(s,y)
    if curvature>0:
        hy = [_dot(row,y) for row in inverse]
        factor = 1+_dot(y,hy)/curvature
        for i,row in enumerate(inverse):
            for j in range(len(row)):
                row[j] += (factor*s[i]*s[j]-hy[i]*s[j]-s[i]*hy[j])/curvature
    return point,value,grad


def _refine(control, samples):
    """Start from the control. Never substitute it for a failed candidate."""
    if len(samples)!=control.observations:
        raise ValueError("UNPAIRED_TRAINING")
    counts = {key:0 for key in CLASSES}
    for _,target in samples:
        counts[CLASSES[target]] += 1
    info = {"samples":len(samples),"class_counts":counts,"steps":0}
    unavailable = replace(control,weights=())
    if not control.weights:
        return unavailable,dict(info,status="NO_CONTROL_FIT")
    # With an unpenalized intercept an absent class has no finite optimum.
    if not all(counts.values()):
        return unavailable,dict(info,status="ABSENT_CLASS")
    weights = [w for row in control.weights for w in row]
    size = len(weights)
    inverse = [[float(i==j) for j in range(size)] for i in range(size)]
    loss,gradient = _loss_gradient(weights,samples)
    info.update(initial_loss=loss,initial_gradient_max=max(map(abs,gradient)))
    for step in range(MAX_STEPS+1):
        error = max(map(abs,gradient))
        info.update(steps=step,final_loss=loss,final_gradient_max=error)
        if error<=GRADIENT_LIMIT:
            fitted = tuple(tuple(weights[i:i+WIDTH]) for i in range(0,size,WIDTH))
            return replace(control,weights=fitted),dict(info,status="CONVERGED")
        if step==MAX_STEPS:
            break
        result = _step(inverse,weights,loss,gradient,samples)
        if result is None:
            break
        weights,loss,gradient = result
    return unavailable,dict(info,status="NOT_CONVERGED")


def _fit_pair(training):
    if len(training)!=TRAIN_BARS:
        raise ValueError("INVALID_TRAINING_LENGTH")
    original = train(training)
    models, diagnostics = [], {}
    for control in original.models:
        extract = FEATURES[control.name]
        samples = []
        for i in range(HISTORY-1,TRAIN_BARS-EXIT_OFFSET):
            features = extract(training[i-HISTORY+1:i+1])
            if features is not None:
                samples.append(((1.,*features),CLASSES.index(label(training,i))))
        model,diagnostics[control.name] = _refine(control,samples)
        models.append(model)
    digest = original.training_sha256
    candidate = Panel(tuple(models),sha256(f"convergence-1/{digest}".encode()).hexdigest())
    return {"original":original,"refined":candidate}, {
        "training_sha256":digest,"cutoff_ms":training[-1]["timestamp_ms"],"traders":diagnostics}


def evaluate(rows):
    report = _evaluate_pair(rows,("original","refined"),_fit_pair,
                            "PAPER_FIT_CONVERGENCE_1","NO_REFINEMENT_GAIN")
    report["optimizer"] = {"original_steps":EPOCHS,"slope_penalty":SHRINKAGE,
                           "gradient_limit":GRADIENT_LIMIT,"max_additional_steps":MAX_STEPS}
    if any(item["status"]!="CONVERGED" for fit in report["fits"] for item in fit["traders"].values()):
        report["failures"].append("INCOMPLETE_OPTIMIZATION")
        report["screen"] = "BLOCKED"
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compare fixed and converged fits offline")
    parser.add_argument("history",type=Path)
    result = evaluate(read_history(parser.parse_args().history))
    print(json.dumps(result,sort_keys=True,allow_nan=False))
    raise SystemExit(2 if result["failures"] else 0)
