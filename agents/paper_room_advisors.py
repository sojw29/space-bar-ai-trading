"""Three offline multiclass logistic models. No model service, credentials or orders."""
from dataclasses import dataclass
from hashlib import sha256
import json
from math import exp, isfinite

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, validate_candles

HISTORY = 55
TRAIN_BARS = 2016
EXIT_OFFSET = 7
CLASSES = ("LONG", "SHORT", "WAIT")
LABEL_BAND = .0019
EPOCHS = 24
SHRINKAGE = .02


def _scale(change):
    return max(-3., min(3., 100 * change))


def trend(window):
    prices = [bar["close"] for bar in window]
    return (_scale(prices[-1]/prices[-6]-1),
            _scale(prices[-1]/(sum(prices[-20:])/20)-1),
            _scale((sum(prices[-20:])/20)/(sum(prices[-50:])/50)-1))


def flow(window):
    last = window[-1]
    mean = sum(bar["volume"] for bar in window[-21:-1])/20
    if not mean or not last["volume"]:
        return None
    ratio = min(4., last["volume"]/mean)
    body = _scale(last["close"]/last["open"]-1)
    return (ratio-1, body, body*ratio)


def breakout(window):
    high = max(bar["high"] for bar in window[-21:-1])
    low = min(bar["low"] for bar in window[-21:-1])
    price = window[-1]["close"]
    if high == low:
        return None
    return (max(-2., min(2., 2*(price-low)/(high-low)-1)),
            float(price > high), float(price < low))


FEATURES = {"ATLAS": trend, "ORBIT": flow, "ECHO": breakout}


def _probabilities(weights, x):
    scores = [sum(a*b for a,b in zip(w,x)) for w in weights]
    peak = max(scores)
    numerators = [exp(score-peak) for score in scores]
    total = sum(numerators)
    return tuple(value/total for value in numerators)


def label(bars, i):
    """A decision at i can enter at i+1 open and exit at i+7 open."""
    move = bars[i+EXIT_OFFSET]["open"]/bars[i+1]["open"] - 1
    return "LONG" if move > LABEL_BAND else "SHORT" if move < -LABEL_BAND else "WAIT"


@dataclass(frozen=True)
class Advisor:
    name: str
    weights: tuple
    observations: int
    trained_through_ms: int

    def predict(self, window):
        if window[-1]["timestamp_ms"] <= self.trained_through_ms:
            raise ValueError("TRAINING_OVERLAP")
        features = FEATURES[self.name](window)
        decision, probabilities = "WAIT", None
        if features is None:
            reason = "MISSING_FEATURE"
        elif not self.weights:
            reason = "INSUFFICIENT_TRAINING"
        else:
            scores = _probabilities(self.weights, (1., *features))
            probabilities = dict(zip(CLASSES, scores))
            best, other, _ = sorted(range(3), key=scores.__getitem__, reverse=True)
            if best == 2:
                reason = "NEUTRAL_CLASS"
            elif scores[best] < .50 or scores[best]-scores[other] < .10:
                reason = "WEAK_MARGIN"
            else:
                decision, reason = CLASSES[best], "DIRECTIONAL"
        return {"agent": self.name, "decision": decision, "reason": reason,
                "probabilities": probabilities, "features": features,
                "training_samples": self.observations, "trained_through_ms": self.trained_through_ms}


def _fit(name, bars):
    # Labels of the final seven candidate windows are unavailable at the cutoff.
    samples = []
    for i in range(HISTORY-1,len(bars)-EXIT_OFFSET):
        values = FEATURES[name](bars[i-HISTORY+1:i+1])
        if values is not None:
            samples.append(((1., *values), CLASSES.index(label(bars,i))))
    cutoff = bars[-1]["timestamp_ms"]
    if len(samples) < 500 or len({y for _,y in samples}) < 2:
        return Advisor(name, (), len(samples), cutoff)
    weights = [[0.]*4 for _ in CLASSES]
    for _ in range(EPOCHS):
        gradient = [[0.]*4 for _ in CLASSES]
        for x, target in samples:
            for k, probability in enumerate(_probabilities(weights,x)):
                residual = probability - (k == target)
                for j, value in enumerate(x):
                    gradient[k][j] += residual * value
        for k, line in enumerate(weights):
            for j, weight in enumerate(line):
                penalty = SHRINKAGE * weight if j else 0.
                line[j] -= .2 * (gradient[k][j]/len(samples) + penalty)
                if not isfinite(line[j]):
                    raise ValueError("INVALID_MODEL")
    return Advisor(name, tuple(tuple(line) for line in weights), len(samples), cutoff)


@dataclass(frozen=True)
class Panel:
    models: tuple
    training_sha256: str

    def discuss(self, window, proposal, risk_veto):
        if len(window) != HISTORY or tuple(m.name for m in self.models) != tuple(FEATURES):
            raise ValueError("INCOMPLETE_PANEL")
        votes = [model.predict(window) for model in self.models]
        # All first-round outputs exist before cross-review. An explicit
        # opposing view or missing input cannot be outvoted.
        reviews = []
        for vote in votes:
            peers = [v for v in votes if v is not vote and v["decision"] != "WAIT"]
            counter = [v["agent"] for v in peers if v["decision"] != vote["decision"]]
            support = [v["agent"] for v in peers if v["decision"] == vote["decision"]]
            reviews.append({"agent": vote["agent"], "support": support,
                            "opposition": counter if vote["decision"] != "WAIT" else []})
        if risk_veto:
            reason = "RISK_VETO"
        elif any(v["probabilities"] is None for v in votes):
            reason = "INCOMPLETE_EVIDENCE"
        elif any(review["opposition"] for review in reviews):
            reason = "DISAGREEMENT"
        elif proposal == "WAIT" or sum(v["decision"]==proposal for v in votes) < 2:
            reason = "NO_CONFIRMATION"
        else:
            reason = "CONFIRMED"
        return {"votes": votes, "peer_reviews": reviews, "reason": reason,
                "decision": proposal if reason == "CONFIRMED" else "WAIT",
                "training_sha256": self.training_sha256, "orders_enabled": False}


def train(history):
    validate_candles(history, min_bars=TRAIN_BARS)
    bars = history[-TRAIN_BARS:]
    digest = sha256(json.dumps(bars,sort_keys=True,allow_nan=False).encode()).hexdigest()
    return Panel(tuple(_fit(name,bars) for name in FEATURES),digest)


@dataclass(frozen=True)
class Advisory:
    """Optional shadow opinion. Verify the entire overlap with the local book."""
    panel: Panel
    tail: tuple

    @classmethod
    def from_history(cls, history):
        return cls(train(history), tuple(dict(bar) for bar in history[-HISTORY:]))

    def review(self, history, meeting):
        cutoff = self.tail[-1]["timestamp_ms"]
        decision = history[-1]["timestamp_ms"]
        # The training cutoff must be in indicator warm-up, before the very
        # first logged decision. A CSV on its own cannot authenticate a venue.
        offset = (cutoff - history[0]["timestamp_ms"]) // INTERVAL_MS
        if (not 0 <= offset < HISTORY-1 or
                tuple(history[:offset+1]) != self.tail[-offset-1:]):
            return {"status":"UNMATCHED_HISTORY"}
        if decision-cutoff > 86_400_000:
            return {"status":"EXPIRED"}
        result = self.panel.discuss(history[-HISTORY:],meeting["verdict"],
                                    meeting["analysis"]["commander"]["risk_veto"])
        return {"status":"OBSERVATION_ONLY", "used_for_book":False, "discussion":result,
                "model_inference_performed":any(v["probabilities"] is not None for v in result["votes"])}
