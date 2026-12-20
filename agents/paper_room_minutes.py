"""Cross-check decisions from the recorded votes before using a paper discussion."""
from math import copysign, exp, fsum, isclose, isfinite
from types import MappingProxyType

from agents.paper_room import LOOKBACK
from agents.paper_room_advisors import CLASSES, FEATURES, HISTORY, TRAIN_BARS, _probabilities
from agents.paper_room_daily import DAY_MS, _DailyReview


def _same_number(value, expected):
    # Equal Python numbers can encode different journal bytes (True, 1,
    # 1.0, or opposite signs on zero). Only accept the original form.
    return (type(value) is type(expected) and value == expected
            and (value != 0 or copysign(1,value) == copysign(1,expected)))


def _decision(vote, features):
    probabilities = vote["probabilities"]
    samples = vote["training_samples"]
    if type(samples) is not int or not 0 <= samples <= TRAIN_BARS:
        raise ValueError("INVALID_TRAINING_COUNT")
    if features is None:
        if vote["features"] is not None or probabilities is not None:
            raise ValueError("UNSUPPORTED_MODEL_VOTE")
        return "WAIT", "MISSING_FEATURE"
    supplied = vote["features"]
    if (not isinstance(supplied,(tuple,list)) or len(supplied)!=len(features)
            or any(not _same_number(a,b) for a,b in zip(supplied,features))):
        raise ValueError("MODEL_FEATURE_MISMATCH")
    if probabilities is None:
        return "WAIT", "INSUFFICIENT_TRAINING"
    if (samples < 500 or not isinstance(probabilities,dict) or set(probabilities) != set(CLASSES)
            or any(type(p) not in (int,float) or not isfinite(p) or not 0 <= p <= 1
                   for p in probabilities.values())
            or not isclose(sum(probabilities.values()),1.,rel_tol=0.,abs_tol=1e-12)):
        raise ValueError("INVALID_MODEL_DISTRIBUTION")
    first, second, _ = sorted(CLASSES,key=probabilities.get,reverse=True)
    if first == "WAIT":
        return "WAIT", "NEUTRAL_CLASS"
    if probabilities[first] < .5 or probabilities[first] - probabilities[second] < .1:
        return "WAIT", "WEAK_MARGIN"
    return first, "DIRECTIONAL"


def _readonly(rows):
    # Candle fields are scalar. No trader can alter another trader's input
    # or the bar objects shared by the chart, receipt journal and rule audit.
    return tuple(MappingProxyType(row) for row in rows)


def _verify_model(vote, model, features):
    """Reconstruct softmax from fitted coefficients independently of predict()."""
    if (set(vote) != {"agent","features","probabilities","trained_through_ms",
                      "training_samples","decision","reason"}
            or model.name != vote["agent"] or model.observations != vote["training_samples"]
            or type(vote["trained_through_ms"]) is not int
            or model.trained_through_ms != vote["trained_through_ms"]):
        raise ValueError("MODEL_IDENTITY_MISMATCH")
    reported = vote["probabilities"]
    if features is None or not model.weights:
        if reported is not None:
            raise ValueError("UNSUPPORTED_MODEL_VOTE")
        return
    if reported is None or len(model.weights) != len(CLASSES):
        raise ValueError("MODEL_PROBABILITY_MISMATCH")
    x = (1., *features)
    logits = [fsum(w*v for w,v in zip(row,x,strict=True)) for row in model.weights]
    peak = max(logits)
    scores = [exp(z-peak) for z in logits]
    total = fsum(scores)
    expected = {key:score/total for key,score in zip(CLASSES,scores,strict=True)}
    # Independently check the math above, and require exact replay with
    # the original summation order before the journal commits these values.
    replay = _probabilities(model.weights,x)
    if (any(not _same_number(reported[key],p) for key,p in zip(CLASSES,replay,strict=True))
            or any(not isclose(reported[key],p,abs_tol=1e-12,rel_tol=0) for key,p in expected.items())
            or _decision(dict(vote,probabilities=expected),features) != (vote["decision"],vote["reason"])):
        raise ValueError("MODEL_PROBABILITY_MISMATCH")


def verify_prediction(vote, features, model=None):
    """Check one ballot before it can support a meeting or batch."""
    choice, reason = _decision(vote,features)
    if model is not None:
        _verify_model(vote,model,features)
    if choice != vote["decision"] or reason != vote["reason"]:
        raise ValueError("MODEL_VOTE_MISMATCH")
    return choice


def _panel_at(panel, window):
    if isinstance(panel,_DailyReview):
        stamp = window[-1]["timestamp_ms"]
        fitted = panel.panel_for(stamp)
        if any(not 0 < stamp-model.trained_through_ms <= DAY_MS for model in fitted.models):
            raise ValueError("INVALID_DAILY_MODEL_CUTOFF")
        return fitted
    return panel


def _invoke(method, *args):
    # Contain exceptions at the model call boundary only. Keep failures
    # out of the journal and do not relay arbitrary trader error text.
    try:
        return method(*args)
    except MemoryError:
        raise
    except Exception:
        raise ValueError("INVALID_MODEL_REVIEW") from None


def checked_review(advisory, history, index, meeting):
    """Bound daily panels need only their own window. Fixed panels also verify seed overlap."""
    daily = isinstance(advisory,_DailyReview)
    start = index-HISTORY+1 if daily else 0
    rows = _readonly(history[start:index+1])
    proposal = {"verdict":meeting["verdict"],
                "analysis":{"commander":{"risk_veto":meeting["analysis"]["commander"]["risk_veto"]}}}
    result = _invoke(advisory.review,rows,proposal)
    if result["status"] == "OBSERVATION_ONLY":
        if result["used_for_book"] is not False:
            raise ValueError("INVALID_ADVISORY_SCOPE")
        panel = advisory if daily else advisory.panel
        verify_discussion(rows[-HISTORY:],meeting,result["discussion"],panel=panel)
    return result


def checked_discussion(panel, window, meeting):
    """Use the same isolation and checks for the retrospective read paths."""
    rows = _readonly(window)
    result = _invoke(panel.discuss,rows,meeting["verdict"],meeting["analysis"]["commander"]["risk_veto"])
    verify_discussion(rows,meeting,result,panel=panel)
    return result


def diagnose_traders(panel, window):
    """Probe each participant independently. Never issue a fallback forecast."""
    rows = _readonly(window)
    models = _panel_at(panel,rows).models
    statuses = []
    for name, extract in FEATURES.items():
        matches = [m for m in models if m.name == name]
        if len(matches) != 1:
            status = "MISSING" if not matches else "INVALID"
        else:
            model = matches[0]
            if getattr(model,"failure",None) in ("TIMEOUT","UNAVAILABLE","INVALID"):
                item = {"agent":name,"status":model.failure,"scope":"BATCH"}
                if model.failure=="INVALID" and model.invalid_signal_ms is not None:
                    item["invalid_signal_ms"] = model.invalid_signal_ms
                statuses.append(item)
                continue
            try:
                vote = _invoke(model.predict,rows)
            except ValueError:
                statuses.append({"agent":name,"status":"UNAVAILABLE"})
                continue
            try:
                verify_prediction(vote,extract(rows),model)
                if model.trained_through_ms >= rows[-1]["timestamp_ms"]:
                    raise ValueError("MODEL_VOTE_MISMATCH")
                status = "CHECKED" if vote["probabilities"] is not None else "NO_EVIDENCE"
            except (ValueError, ArithmeticError, IndexError, KeyError, AttributeError):
                status = "INVALID"
            except (RuntimeError, OSError, TypeError):
                status = "UNAVAILABLE"
        statuses.append({"agent":name,"status":status})
    return statuses


def verify_discussion(window, meeting, discussion, *, panel=None):
    """Validate the panel contract independently of Panel.discuss and its peer loop."""
    votes, reviews = discussion["votes"], discussion["peer_reviews"]
    proposal = meeting["verdict"]
    risk = meeting["analysis"]["commander"]["risk_veto"]
    if (len(window) != HISTORY or proposal not in CLASSES or type(risk) is not bool
            or discussion["orders_enabled"] is not False
            or tuple(v["agent"] for v in votes) != tuple(FEATURES)
            or tuple(r["agent"] for r in reviews) != tuple(FEATURES)):
        raise ValueError("INVALID_DISCUSSION")
    cutoff = votes[0]["trained_through_ms"]
    if type(cutoff) is not int or cutoff >= window[-1]["timestamp_ms"]:
        raise ValueError("INVALID_DISCUSSION_CUTOFF")
    positions = {direction:[] for direction in CLASSES}
    incomplete = False
    if panel is not None:
        fitted = _panel_at(panel,window)
        if (set(discussion) != {"votes","peer_reviews","training_sha256","reason","decision","orders_enabled"}
                or discussion["training_sha256"] != fitted.training_sha256
                or tuple(model.name for model in fitted.models) != tuple(FEATURES)):
            raise ValueError("MODEL_IDENTITY_MISMATCH")
    for i,vote in enumerate(votes):
        name = vote["agent"]
        features = FEATURES[name](window)
        choice = verify_prediction(vote,features,fitted.models[i] if panel is not None else None)
        if type(vote["trained_through_ms"]) is not int or vote["trained_through_ms"] != cutoff:
            raise ValueError("MODEL_VOTE_MISMATCH")
        positions[choice].append(name)
        incomplete |= vote["probabilities"] is None

    for vote, review in zip(votes,reviews,strict=True):
        choice, name = vote["decision"], vote["agent"]
        support, opposition = [], []
        if choice != "WAIT":
            support = [peer for peer in positions[choice] if peer != name]
            opposition = positions["SHORT" if choice == "LONG" else "LONG"]
        if review != {"agent":name,"support":support,"opposition":opposition}:
            raise ValueError("INVALID_PEER_REVIEW")

    if risk:
        reason = "RISK_VETO"
    elif incomplete:
        reason = "INCOMPLETE_EVIDENCE"
    elif positions["LONG"] and positions["SHORT"]:
        reason = "DISAGREEMENT"
    elif proposal != "WAIT" and len(positions[proposal]) >= 2:
        reason = "CONFIRMED"
    else:
        reason = "NO_CONFIRMATION"
    expected = proposal if reason == "CONFIRMED" else "WAIT"
    if discussion["decision"] != expected or discussion["reason"] != reason:
        raise ValueError("INVALID_PANEL_VERDICT")


def rule_tally(votes, risk):
    """Recount validated V26 directions and the separate veto, before model review."""
    longs = sum(choice == "LONG" for choice in votes.values())
    shorts = sum(choice == "SHORT" for choice in votes.values())
    proposal = "WAIT"
    if not risk and max(longs,shorts) >= 3 and min(longs,shorts) == 0:
        proposal = "LONG" if longs else "SHORT"
    verdict = proposal
    reason = "CONSENSUS"
    if risk:
        reason = "VOLATILITY_VETO"
    elif proposal == "WAIT":
        reason = "NO_CONSENSUS"
    elif proposal == "LONG" and votes["ORBIT"] != "LONG":
        verdict, reason = "WAIT", "VOLUME_UNCONFIRMED"
    return longs,shorts,proposal,verdict,reason


def verify_rule_meeting(meeting, panel_window=None):
    """Recount V26 votes and validate the rule review before using its verdict."""
    analysis = meeting["analysis"]
    commander = analysis["commander"]
    agents = analysis["agents"]
    votes = {v["agent"]:v["decision"] for v in agents}
    expected = {"ATLAS","ORBIT","ECHO","PULSE","QUANT","APEX"}
    risk = commander["risk_veto"]
    if (len(agents) != len(expected) or set(votes) != expected
            or any(choice not in CLASSES for choice in votes.values())
            or votes["QUANT"] != "WAIT" or votes["APEX"] != "WAIT"
            or type(risk) is not bool):
        raise ValueError("INVALID_RULE_VOTES")
    longs,shorts,proposal,verdict,reason = rule_tally(votes,risk)
    if (commander["decision"] != proposal
            or any(type(commander[k]) is not int or commander[k] != n for k,n in
                   (("long_votes",longs),("short_votes",shorts)))):
        raise ValueError("INVALID_RULE_CONSENSUS")

    if panel_window is not None and "local_panel" not in meeting:
        raise ValueError("MISSING_RULE_PANEL")
    if "local_panel" in meeting:
        # Only an explicitly reviewed replay may embed a panel. The
        # receipt-timed comparison applies its journal veto separately.
        if panel_window is None:
            raise ValueError("UNEXPECTED_RULE_PANEL")
        panel = meeting["local_panel"]
        verify_discussion(panel_window,dict(meeting,verdict=verdict),panel)
        if verdict == "LONG" and panel["decision"] != "LONG":
            verdict, reason = "WAIT", "MODEL_ABSTENTION"
    if meeting["verdict"] != verdict or meeting["review"] != reason:
        raise ValueError("INVALID_RULE_REVIEW")


def minutes(evidence, index, record):
    """Summarize a verified vote payload against its own recorded rule meeting."""
    history, steps, receipts = evidence
    issued, discussion = record
    meeting = steps[index-LOOKBACK+1]["meeting"]
    observed, _ = receipts[index]
    return {"signal_ms":history[index]["timestamp_ms"],"observed_utc":observed.isoformat(),
            "recorded_utc":issued.isoformat(),"proposal":meeting["verdict"],
            "risk_veto":meeting["analysis"]["commander"]["risk_veto"],
            "decision":discussion["decision"],"reason":discussion["reason"],
            "participants":[{"agent":vote["agent"],"decision":vote["decision"],
                             "reason":vote["reason"],"support":review["support"],
                             "opposition":review["opposition"]}
                            for vote,review in zip(discussion["votes"],discussion["peer_reviews"],strict=True)],
            "used_for_book":False,"orders_enabled":False}
