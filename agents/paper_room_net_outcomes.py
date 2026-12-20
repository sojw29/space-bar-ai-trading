"""Offline, prequential entry vetoes learned from isolated delayed paper round trips."""
import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from math import ceil, fsum, isfinite, sqrt
from pathlib import Path
from statistics import fmean

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, read_history, validate_candles
from agents.paper_room import LOOKBACK, POLICY, replay
from agents.paper_room_advisors import FEATURES, TRAIN_BARS
from agents.paper_room_daily import DAY_BARS
from agents.paper_room_delayed import _simulate, compare
from agents.paper_room_minutes import verify_rule_meeting
from agents.paper_room_research import MIN_TRADES
from agents.paper_room_rule_evidence import verify_rule_evidence

# Entry at i+2, last holding close at i+2+H-1, exit at i+H+3.
HORIZON = POLICY["max_holding_bars"]+3
WARMUP = LOOKBACK-1
MARGIN = 1e-12


def _receipt(bar):
    return datetime.fromtimestamp((bar["timestamp_ms"]+INTERVAL_MS)//1000,timezone.utc)+timedelta(seconds=15)


def _probe(rows, steps):
    """One eligible signal from flat. Later buys are disabled, exits are unrestricted."""
    if len(rows)!=LOOKBACK+HORIZON or len(steps)!=HORIZON+1 or steps[0]["meeting"]["verdict"]!="LONG":
        raise ValueError("INVALID_ENTRY_PROBE")
    receipts = {i:(_receipt(rows[i]),None) for i in range(WARMUP,len(rows))}
    issued = receipts[WARMUP][0]+timedelta(seconds=45)
    votes = {WARMUP:(issued,{"decision":"LONG","reason":"ISOLATED_ENTRY","votes":[]})}
    run,_,_,closed = _simulate((rows,steps,receipts),votes,reviewed=True,stress=True)
    summary = run["summary"]
    if summary["rejections"] or summary["open_quantity"] or summary["closed_trades"]!=1:
        return None
    if len(closed)!=1:
        raise ValueError("UNPAIRED_ENTRY_PROBE")
    trade = closed[0]["trade"]
    if (trade["entry_signal_ms"]!=rows[WARMUP]["timestamp_ms"]
            or trade["exit_open_ms"]>rows[-1]["timestamp_ms"] or trade["gap"]
            or not isfinite(summary["realized_pnl"])):
        raise ValueError("UNPAIRED_ENTRY_PROBE")
    return {"net_usdt":summary["realized_pnl"],"exit_ms":trade["exit_open_ms"],
            "exit_reason":closed[0]["final_reason"]}


def _inputs(window):
    values = {name:extract(window) for name,extract in FEATURES.items()}
    if any(x is None for x in values.values()):
        return None
    return {"ATLAS":values["ATLAS"][2], "ORBIT":values["ORBIT"][:2], "ECHO":values["ECHO"][1:]}


def _estimate(examples, features):
    """Three separate conditional means. Only closed training outcomes enter here."""
    if features is None or len(examples)<MIN_TRADES:
        return None
    n = len(examples)
    k = ceil(sqrt(n))
    prior = fmean(y for _,y in examples)
    # ATLAS regresses on the moving-average spread. Bound extrapolation and
    # shrink the fitted slope toward zero with weight k/(n+k).
    trend = [x["ATLAS"] for x,_ in examples]
    center = fmean(trend)
    spread = fsum((z-center)**2 for z in trend)
    delta = min(max(features["ATLAS"],min(trend)),max(trend))-center
    cov = fsum((x["ATLAS"]-center)*(y-prior) for x,y in examples)
    atlas = prior + (delta*cov/spread*n/(n+k) if spread else 0.)
    # ORBIT uses the k nearest volume/body pairs, including all boundary ties.
    a,b = features["ORBIT"]
    distances = sorted(((x["ORBIT"][0]-a)**2+(x["ORBIT"][1]-b)**2,y) for x,y in examples)
    orbit = fmean(y for d,y in distances if d<=distances[k-1][0])
    # ECHO pools outcomes for the same breakout state toward the weekly mean.
    group = [y for x,y in examples if x["ECHO"]==features["ECHO"]]
    echo = (fsum(group)+k*prior)/(len(group)+k)
    result = {"ATLAS":atlas,"ORBIT":orbit,"ECHO":echo}
    if not all(map(isfinite,result.values())):
        raise ValueError("INVALID_NET_ESTIMATE")
    return result


def _discussion(estimates):
    if estimates is not None and (set(estimates)!=set(FEATURES) or not all(map(isfinite,estimates.values()))):
        raise ValueError("INCOMPLETE_NET_PANEL")
    votes = []
    for name in FEATURES:
        value = estimates[name] if estimates is not None else None
        positive = value is not None and value>0
        reason = "NO_ESTIMATE" if value is None else "POSITIVE_NET" if positive else "NONPOSITIVE_NET"
        votes.append({"agent":name,"decision":"LONG" if positive else "WAIT","reason":reason})
    support = [v["agent"] for v in votes if v["decision"]=="LONG"]
    confirmed = len(support)>=2
    return {"votes":votes,"decision":"LONG" if confirmed else "WAIT",
            "reason":"NET_MAJORITY" if confirmed else "NO_NET_MAJORITY"}


def _forecast(rows, steps):
    """Refit daily. Cache completed probes by signal, never by future performance."""
    fits, forecasts, cache = [], {}, {}
    for cutoff in range(TRAIN_BARS,len(rows),DAY_BARS):
        start = cutoff-TRAIN_BARS
        examples = []
        excluded = 0
        for i in range(start+WARMUP,cutoff-HORIZON):
            j = i-WARMUP
            if steps[j]["meeting"]["verdict"]!="LONG":
                continue
            if i not in cache:
                window = rows[j:i+1]
                outcome = _probe(rows[j:i+HORIZON+1],steps[j:j+HORIZON+1])
                cache[i] = _inputs(window),outcome
            features,outcome = cache[i]
            if features is None or outcome is None:
                excluded += 1
            else:
                examples.append((features,outcome["net_usdt"]))
        prior = fmean(y for _,y in examples) if examples else None
        fit = {"first_ms":rows[start]["timestamp_ms"],"cutoff_ms":rows[cutoff-1]["timestamp_ms"],
               "samples":len(examples),"excluded":excluded,"mean_usdt":prior,
               "training_sha256":sha256(json.dumps(rows[start:cutoff],sort_keys=True,allow_nan=False).encode()).hexdigest()}
        fits.append(fit)
        for i in range(cutoff,min(cutoff+DAY_BARS,len(rows))):
            if steps[i-WARMUP]["meeting"]["verdict"]=="LONG":
                x = _inputs(rows[i-WARMUP:i+1])
                forecasts[i] = {"signal_ms":rows[i]["timestamp_ms"],"cutoff_ms":fit["cutoff_ms"],
                                "mean_usdt":prior,"estimates_usdt":_estimate(examples,x)}
    return fits,forecasts


def _errors(cases):
    if not cases:
        return None
    def mse(prediction):
        return fmean((prediction(c)-c["outcome"]["net_usdt"])**2 for c in cases)
    reference = mse(lambda c:c["mean_usdt"])
    losses = {name:mse(lambda c:c["estimates_usdt"][name]) for name in FEATURES}
    return {"samples":len(cases),"mean_mse":reference,"mse":losses,
            "gain":{name:reference-loss for name,loss in losses.items()}}


def _score(rows, steps, forecasts):
    scored,disjoint = [],[]
    cases = []
    next_signal = TRAIN_BARS
    pending = rejected = missing = 0
    for i,forecast in forecasts.items():
        nonoverlapping = i>=next_signal
        if nonoverlapping:
            next_signal = i+HORIZON+1
        pending_label = i+HORIZON>=len(rows)
        outcome = None if pending_label else _probe(rows[i-WARMUP:i+HORIZON+1],
                                                   steps[i-WARMUP:i-WARMUP+HORIZON+1])
        case = dict(forecast,outcome=outcome,disjoint=nonoverlapping,
                    decision=_discussion(forecast["estimates_usdt"])["decision"])
        cases.append(case)
        pending += int(pending_label)
        rejected += int(not pending_label and outcome is None)
        missing += int(forecast["estimates_usdt"] is None)
        if outcome is not None and forecast["estimates_usdt"] is not None:
            scored.append(case)
            if nonoverlapping:
                disjoint.append(case)
    return {"proposals":len(cases),"pending":pending,"unsettled_or_rejected":rejected,
            "missing_estimates":missing,"all":_errors(scored),"disjoint":_errors(disjoint),"cases":cases}


def evaluate(rows):
    validate_candles(rows,min_bars=TRAIN_BARS+1)
    steps = replay(rows,trace=True)["timeline"]
    for j,step in enumerate(steps):
        verify_rule_meeting(step["meeting"])
        verify_rule_evidence(step["meeting"]["analysis"],rows[j:j+LOOKBACK])
    fits,forecasts = _forecast(rows,steps)
    start = TRAIN_BARS-WARMUP
    receipts,votes = {},{}
    for i in range(TRAIN_BARS,len(rows)):
        observed = _receipt(rows[i])
        receipts[i-start] = observed,None
        issued = observed+timedelta(seconds=45)
        estimates = forecasts[i]["estimates_usdt"] if i in forecasts else None
        votes[i-start] = issued,_discussion(estimates)
    delayed = compare((rows[start:],steps[start:],receipts),votes,issued)
    scores = _score(rows,steps,forecasts)
    failures = []
    if any(f["excluded"] or f["samples"]<MIN_TRADES for f in fits):
        failures.append("INCOMPLETE_TRAINING")
    if scores["unsettled_or_rejected"] or scores["missing_estimates"]:
        failures.append("INCOMPLETE_FORECASTS")
    for key in ("all","disjoint"):
        result = scores[key]
        if result is None or result["samples"]<MIN_TRADES:
            failures.append(key.upper()+"_LOW_SAMPLE")
        elif min(result["gain"].values())<=MARGIN:
            failures.append(key.upper()+"_NO_GAIN")
    if delayed["screen"]!="REVIEW_REQUIRED":
        failures.append("DELAYED_EXECUTION_BLOCKED")
    return {"version":"PAPER_NET_OUTCOMES_1","target":"ISOLATED_DOUBLE_COST_USDT",
            "input_sha256":sha256(json.dumps(rows,sort_keys=True,allow_nan=False).encode()).hexdigest(),
            "horizon_bars":HORIZON,"minimum_samples":MIN_TRADES,"fits":fits,"scores":scores,
            "delayed":delayed,"failures":failures,"screen":"BLOCKED" if failures else "REVIEW_REQUIRED",
            "paper_only":True,"orders_enabled":False,"strategy_approved":False,
            "observed_forecasts":False,"independent_oos_verified":False,
            "validated_edge":False,"live_trading_approved":False}


if __name__=="__main__":
    parser = argparse.ArgumentParser(description="Offline delayed net-outcome study")
    parser.add_argument("history",type=Path)
    result = evaluate(read_history(parser.parse_args().history))
    print(json.dumps(result,sort_keys=True,allow_nan=False))
    raise SystemExit(2 if result["failures"] else 0)
