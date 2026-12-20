"""Offline diagnostic. Estimate nested 30-minute events without proposing entries."""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import fsum
from pathlib import Path
from statistics import median

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, read_history, validate_candles
from agents.offline_paper_execution_v145 import simulate_fill
from agents.offline_trade_session_v149 import OfflineTradeSession
from agents.paper_room import INITIAL_EQUITY, LOOKBACK, POLICY
from agents.paper_room_advisors import EXIT_OFFSET, FEATURES, TRAIN_BARS
from agents.paper_room_research import FOLDS
from agents.paper_room_walkforward import MIN_TEST_BARS

TARGETS = ("up", "net_positive", "double_cost_positive")
PRIOR_WINDOWS = 30
MIN_TRAIN_WINDOWS = 100
COST_KEYS = ("fee_bps", "slippage_bps", "spread_bps")


def _digest(rows):
    return sha256(json.dumps(rows, sort_keys=True, allow_nan=False).encode()).hexdigest()


def outcome(rows, i):
    """A single paper round trip, using only the volume known before each open."""
    if i < 0 or i+EXIT_OFFSET >= len(rows):
        raise ValueError("UNFINISHED_OUTCOME")
    entry, exit_bar = rows[i+1], rows[i+EXIT_OFFSET]
    quantity = INITIAL_EQUITY * POLICY["allocation"] / rows[i]["close"]
    result = {"up": int(exit_bar["open"] > entry["open"])}
    for multiplier, target in enumerate(TARGETS[1:], 1):
        session = OfflineTradeSession(INITIAL_EQUITY)
        costs = {name: POLICY[name]*multiplier for name in COST_KEYS}
        for side, bar, previous in (("BUY", entry, rows[i]), ("SELL", exit_bar, rows[i+EXIT_OFFSET-1])):
            fill = simulate_fill(side=side, reference_price=bar["open"], quantity=quantity,
                                 available_volume=previous["volume"],
                                 max_participation=POLICY["max_participation"], **costs)
            if fill is None:
                return None, side+"_CAPACITY_REJECTED"
            if side == "BUY" and fill.notional+fill.fee > INITIAL_EQUITY*POLICY["entry_cost_cap"]:
                return None, "EXPOSURE_REJECTED"
            session.apply_fill(fill)
        result[target] = int(session.ledger.realized_pnl > 0)
    if not result["up"] >= result["net_positive"] >= result["double_cost_positive"]:
        raise ValueError("INCONSISTENT_COST_EVENTS")
    return result, None


def _inputs(name, window):
    """Each trader gets a directional feature and its own activity measure."""
    features = FEATURES[name](window)
    if features is None:
        return None
    if name == "ATLAS":
        last = window[-21:]
        activity = fsum(abs(b["close"]/a["close"]-1) for a,b in zip(last,last[1:]))
        return features[1] > 0, activity
    if name == "ORBIT":
        return features[1] > 0, features[0]
    prior = window[-21:-1]
    width = max(b["high"] for b in prior)/min(b["low"] for b in prior)-1
    return features[0] > 0, width


def _frequencies(labels):
    if not labels:
        return None
    return {key: sum(item[key] for item in labels)/len(labels) for key in TARGETS}


@dataclass(frozen=True)
class Forecaster:
    name: str
    cutoff_ms: int
    threshold: float | None
    cells: dict
    training_windows: int

    def predict(self, window):
        if len(window) != LOOKBACK or window[-1]["timestamp_ms"] <= self.cutoff_ms:
            raise ValueError("INVALID_FORECAST_WINDOW")
        inputs = _inputs(self.name, window)
        cell = None
        if inputs is None:
            status = "MISSING_FEATURE"
        elif self.threshold is None:
            status = "INSUFFICIENT_TRAINING"
        else:
            cell = self.cells.get((inputs[0], inputs[1] > self.threshold))
            status = "ESTIMATED" if cell else "UNSEEN_STATE"
        return {"status": status, "training_windows": self.training_windows,
                "state_windows": cell[0] if cell else 0,
                "probabilities": dict(cell[1]) if cell else None}


def _fit(name, training, examples):
    pairs = [(_inputs(name, training[i-LOOKBACK+1:i+1]), target) for i,target in examples]
    valid = [(inputs,target) for inputs,target in pairs if inputs is not None]
    cutoff = training[-1]["timestamp_ms"]
    if len(valid) < MIN_TRAIN_WINDOWS:
        return Forecaster(name, cutoff, None, {}, len(valid))
    threshold = median(inputs[1] for inputs,_ in valid)
    prior = _frequencies([target for _,target in valid])
    groups = defaultdict(list)
    for (direction, activity), target in valid:
        groups[direction, activity > threshold].append(target)
    cells = {}
    for state, targets in groups.items():
        # Identical weights preserve P(double cost) <= P(base) <= P(up).
        probabilities = {key: (sum(t[key] for t in targets)+PRIOR_WINDOWS*prior[key])
                          / (len(targets)+PRIOR_WINDOWS) for key in TARGETS}
        cells[state] = (len(targets), probabilities)
    return Forecaster(name, cutoff, threshold, cells, len(valid))


def _indices(start, end):
    return range(start, end-EXIT_OFFSET, EXIT_OFFSET)


def fit(training):
    if len(training) != TRAIN_BARS:
        raise ValueError("INVALID_TRAINING_LENGTH")
    validate_candles(training, min_bars=TRAIN_BARS)
    examples, excluded = [], Counter()
    for i in _indices(LOOKBACK-1,len(training)):
        target, reason = outcome(training,i)
        if reason:
            excluded[reason] += 1
        else:
            examples.append((i,target))
    models = tuple(_fit(name,training,examples) for name in FEATURES)
    return models, _frequencies([t for _,t in examples]), excluded


def forecast(models, window):
    if tuple(m.name for m in models) != tuple(FEATURES) or len({m.cutoff_ms for m in models}) != 1:
        raise ValueError("INCONSISTENT_TEAM")
    validate_candles(window, min_bars=LOOKBACK)
    agents = {model.name:model.predict(window) for model in models}
    combined = None
    if all(a["probabilities"] is not None for a in agents.values()):
        combined = {k: fsum(a["probabilities"][k] for a in agents.values())/len(agents)
                    for k in TARGETS}
    return {"decision_close_ms": window[-1]["timestamp_ms"]+INTERVAL_MS,
            "training_last_open_ms": models[0].cutoff_ms, "agents": agents,
            "equal_weight": combined, "orders_enabled": False, "used_for_book": False}


def _scores(records, prior):
    if not records or prior is None:
        return None
    result = {}
    for key in TARGETS:
        n = len(records)
        score = fsum((pred[key]-actual[key])**2 for pred,actual in records)/n
        reference = fsum((prior[key]-actual[key])**2 for _,actual in records)/n
        result[key] = {"event_rate": sum(t[key] for _,t in records)/n,
                       "mean_probability": fsum(p[key] for p,_ in records)/n,
                       "brier": score, "frequency_brier": reference,
                       "improvement": reference-score}
    return result


def _day_sensitivity(records, days, prior):
    """Omit each UTC forecast day in turn. Never refit or change the screen."""
    groups = defaultdict(list)
    for day, record in zip(days, records, strict=True):
        groups[day].append(record)
    result = {"utc_days": len(groups), "targets": None}
    if len(groups) < 2 or prior is None:
        return result
    scores = {}
    for omitted in groups:
        retained = [record for day, group in groups.items() if day != omitted for record in group]
        scores[omitted] = _scores(retained, prior)
    result["targets"] = {}
    for key in TARGETS:
        deltas = {day:score[key]["improvement"] for day,score in scores.items()}
        weakest = min(deltas, key=deltas.get)
        result["targets"][key] = {"min_improvement": deltas[weakest],
                                  "max_improvement": max(deltas.values()),
                                  "weakest_when_omitting": weakest,
                                  "nonpositive_count": sum(v <= 0 for v in deltas.values())}
    return result


def evaluate(rows):
    validate_candles(rows, min_bars=TRAIN_BARS+FOLDS*MIN_TEST_BARS)
    edges = [TRAIN_BARS+(len(rows)-TRAIN_BARS)*i//FOLDS for i in range(FOLDS+1)]
    folds, failures = [], []
    for index,(start,end) in enumerate(zip(edges,edges[1:]),1):
        training = rows[start-TRAIN_BARS:start]
        models, prior, excluded = fit(training)
        records = {name: [] for name in (*FEATURES, "equal_weight")}
        skipped = Counter()
        days = []
        indices = _indices(start,end)
        for i in indices:
            prediction = forecast(models, rows[i-LOOKBACK+1:i+1])
            target, reason = outcome(rows,i)
            if reason:
                skipped[reason] += 1
                continue
            for key, agent in prediction["agents"].items():
                if agent["probabilities"] is not None:
                    records[key].append((agent["probabilities"],target))
            if prediction["equal_weight"] is not None:
                records["equal_weight"].append((prediction["equal_weight"],target))
                stamp = datetime.fromtimestamp(prediction["decision_close_ms"]/1000, timezone.utc)
                days.append(stamp.date().isoformat())
        scores = {key: {"scored": len(items), "targets": _scores(items,prior)}
                  for key,items in records.items()}
        combined = scores["equal_weight"]
        if combined["scored"] != len(indices) or excluded:
            failures.append({"fold": index, "reason": "INCOMPLETE_COVERAGE"})
        for key in TARGETS:
            if not combined["targets"] or combined["targets"][key]["improvement"] <= 0:
                failures.append({"fold": index, "reason": "NO_BRIER_IMPROVEMENT", "target": key})
        folds.append({"index":index,"training_sha256":_digest(training),
                      "training_last_ms":training[-1]["timestamp_ms"],
                      "test_first_ms":rows[start]["timestamp_ms"], "test_last_ms":rows[end-1]["timestamp_ms"],
                      "windows":len(indices),"training_exclusions":excluded,"test_exclusions":skipped,
                      "training_rates":prior,"scores":scores,
                      "day_sensitivity": _day_sensitivity(records["equal_weight"],days,prior)})
    return {"version":"PAPER_COST_FORECAST_1","input_sha256":_digest(rows), "folds":folds,
            "candidate":"equal_weight", "failures":failures, "screen":"BLOCKED" if failures else "REVIEW_REQUIRED",
            "paper_only":True,"orders_enabled":False,"live_trading_approved":False,
            "independent_oos_verified":False,"validated_edge":False,"used_for_book":False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Offline BTCUSDT conditional event forecasts")
    parser.add_argument("history",type=Path)
    result = evaluate(read_history(parser.parse_args().history))
    print(json.dumps(result,indent=2,allow_nan=False))
    raise SystemExit(2 if result["failures"] else 0)
