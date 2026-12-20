"""One-sided checks on both voting thresholds, using only fitted coefficients."""
import argparse
from itertools import product
import json
from math import ceil, exp, expm1, fsum, isfinite, log, log1p
from pathlib import Path

from agents.historical_ohlcv_quality_v244 import read_history, validate_candles
from agents.paper_room_advisors import CLASSES, FEATURES, HISTORY, TRAIN_BARS
from agents.paper_room_daily import DailyModels

# Each group is a set of vertices. Its convex hull covers a possible
# feature region. ORBIT's interaction uses the same ratio and body as
# the other inputs. Bilinear interpolation stays inside this hull.
_REGIONS = {
    "ATLAS": (tuple(product((-3.,3.),repeat=3)),),
    "ORBIT": (tuple((r-1,b,b*r) for r,b in product((0.,4.),(-3.,3.))),),
    # Breakout flags are mutually exclusive. Allow +2 even inside the
    # range because doubling an extreme price difference can overflow.
    "ECHO": (((-1.,0.,0.),(2.,0.,0.)), ((1.,1.,0.),(2.,1.,0.)), ((-2.,0.,1.),(-1.,0.,1.))),
}


def _entropy(t):
    return -t*log(t)-(1-t)*log1p(-t) if 0<t<1 else 0.


# Every mixture supplies a valid lower bound. A finite grid can only
# weaken the exclusion test. Never use this search to select a vote.
_MIXTURES = tuple((i/64,_entropy(i/64)) for i in range(65))


def _region(differences, vertices):
    pairs = [tuple(fsum(a*b for a,b in zip(row,(1.,*x),strict=True)) for row in differences)
             for x in vertices]
    # u and v are rival logits relative to the target. Start with the
    # separate minima, then use the same feature vector for both rivals.
    a,b = sorted(map(min,zip(*pairs)))
    log_sum = b+log1p(exp(a-b))
    strongest = b
    for t,entropy in _MIXTURES:
        low = min(t*u+(1-t)*v for u,v in pairs)
        strongest = max(strongest,low)
        log_sum = max(log_sum,low+entropy)
    probability = 1/(1+exp(min(log_sum,700.)))
    lead = probability * -expm1(min(strongest,0.))
    return probability,lead


def _bp(value):
    return min(10000,ceil((value+1e-10)*10000))


def _bounds(model, target):
    weights = model.weights
    if (not weights or len(weights)!=3 or any(len(row)!=4 for row in weights)
            or any(not isfinite(w) or abs(w)>100 for row in weights for w in row)):
        return None
    differences = [tuple(a-b for a,b in zip(row,weights[target],strict=True))
                   for k,row in enumerate(weights) if k!=target]
    values = [_region(differences,vertices) for vertices in _REGIONS[model.name]]
    p,lead = map(max,zip(*values))
    return {"probability_bp":_bp(p),"lead_bp":_bp(lead)}


def joint_vote_limits(panel):
    """Exclude a side only if two distinct traders provably miss a requirement."""
    if tuple(model.name for model in panel.models)!=tuple(FEATURES):
        raise ValueError("INVALID_TRADER_SET")
    bounds = {m.name:{side:_bounds(m,k) for k,side in enumerate(CLASSES[:2])} for m in panel.models}
    excluded = []
    for side in CLASSES[:2]:
        known = [row[side] for row in bounds.values() if row[side] is not None]
        if sum(b["probability_bp"]<5000 or b["lead_bp"]<1000 for b in known)>=2:
            excluded.append(side)
    return {"bounds":bounds,"excluded_consensus":excluded,
            "used_for_book":False,"used_for_screen":False}


def historical(rows):
    """Use the same rolling fits as the delayed study without changing its protocol."""
    validate_candles(rows,min_bars=TRAIN_BARS+1)
    daily = DailyModels.from_history(rows[:TRAIN_BARS]).bind(rows[TRAIN_BARS-HISTORY+1:])
    return {"fit_limits":[{"trained_through_ms":panel.models[0].trained_through_ms,
                           "training_sha256":panel.training_sha256,
                           "joint_vote_limits":joint_vote_limits(panel)} for panel in daily.panels],
            "paper_only":True,"orders_enabled":False,"strategy_approved":False,"validated_edge":False}


if __name__=="__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("history",type=Path)
    print(json.dumps(historical(read_history(cli.parse_args().history)),indent=2,allow_nan=False))
