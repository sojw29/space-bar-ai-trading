"""Cross-check decisions from the recorded votes before using a paper discussion."""
from math import isclose, isfinite

from agents.paper_room import LOOKBACK
from agents.paper_room_advisors import CLASSES, FEATURES, HISTORY, TRAIN_BARS


def _decision(vote, features):
    probabilities = vote["probabilities"]
    samples = vote["training_samples"]
    if type(samples) is not int or not 0 <= samples <= TRAIN_BARS:
        raise ValueError("INVALID_TRAINING_COUNT")
    if features is None:
        if vote["features"] is not None or probabilities is not None:
            raise ValueError("UNSUPPORTED_MODEL_VOTE")
        return "WAIT", "MISSING_FEATURE"
    if tuple(vote["features"]) != features:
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


def verify_discussion(window, meeting, discussion):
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
    for vote in votes:
        name = vote["agent"]
        choice, reason = _decision(vote, FEATURES[name](window))
        if (choice != vote["decision"] or reason != vote["reason"]
                or vote["trained_through_ms"] != cutoff):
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
    longs = sum(choice == "LONG" for choice in votes.values())
    shorts = sum(choice == "SHORT" for choice in votes.values())
    proposal = "WAIT"
    if not risk and max(longs,shorts) >= 3 and min(longs,shorts) == 0:
        proposal = "LONG" if longs else "SHORT"
    if (commander["decision"] != proposal
            or any(type(commander[k]) is not int or commander[k] != n for k,n in
                   (("long_votes",longs),("short_votes",shorts)))):
        raise ValueError("INVALID_RULE_CONSENSUS")

    verdict = proposal
    reason = "CONSENSUS"
    if risk:
        reason = "VOLATILITY_VETO"
    elif proposal == "WAIT":
        reason = "NO_CONSENSUS"
    elif proposal == "LONG" and votes["ORBIT"] != "LONG":
        verdict, reason = "WAIT", "VOLUME_UNCONFIRMED"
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
