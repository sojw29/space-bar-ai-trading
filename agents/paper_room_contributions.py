"""Attribute verified meeting decisions and compare probabilities on common outcomes."""
from collections import Counter
from math import fsum

from agents.paper_room_advisors import CLASSES, FEATURES


def _loss(forecast, target):
    return fsum((p-int(side==target))**2 for side,p in zip(CLASSES,forecast,strict=True))


def _average(vectors):
    return tuple(fsum(column)/len(vectors) for column in zip(*vectors,strict=True))


class Contributions:
    """All ballots for decision counts, only complete scored triples for loss comparisons."""

    def __init__(self):
        self.decisions = Counter()
        self.ballots = {name:Counter() for name in FEATURES}
        self.losses = []
        self.gains = {name:[] for name in FEATURES}
        self.baseline = []
        self.incomplete = 0

    def record(self, proposal, discussion):
        # Retain the already verified precedence of risk, missing inputs and
        # opposition. Only NO_CONFIRMATION combines two different outcomes.
        reason = discussion["reason"]
        if reason=="NO_CONFIRMATION":
            reason = "NO_PROPOSAL" if proposal=="WAIT" else "TOO_FEW_SUPPORTERS"
        elif reason=="CONFIRMED":
            reason = discussion["decision"]
        self.decisions[reason] += 1
        for vote in discussion["votes"]:
            key = vote["reason"] if vote["decision"]=="WAIT" else vote["decision"]
            self.ballots[vote["agent"]][key] += 1

    def score(self, discussion, target, references):
        forecasts = {v["agent"]:v["probabilities"] for v in discussion["votes"]}
        if forecasts.keys()!=self.ballots.keys() or len(discussion["votes"])!=len(self.ballots):
            raise ValueError("INVALID_TRADER_SET")
        if any(p is None for p in forecasts.values()):
            self.incomplete += 1
            return
        vectors = {name:tuple(p[k] for k in CLASSES) for name,p in forecasts.items()}
        loss = _loss(_average(vectors.values()),target)
        self.losses.append(loss)
        if references is not None:
            self.baseline.append(_loss(references[discussion["training_sha256"]],target))
        for name,gains in self.gains.items():
            pair = [p for trader,p in vectors.items() if trader!=name]
            gains.append(_loss(_average(pair),target)-loss)

    def report(self):
        n = len(self.losses)
        return {"decisions":dict(self.decisions),"ballots":{k:dict(v) for k,v in self.ballots.items()},
                "scored":n,"incomplete":self.incomplete,
                "mean_probability_brier":fsum(self.losses)/n if n else None,
                "frequency_brier":fsum(self.baseline)/n if n and len(self.baseline)==n else None,
                "without_minus_all":{name:fsum(gains)/n if n else None for name,gains in self.gains.items()},
                "used_for_book":False,"used_for_screen":False}
