"""Read-only explanation of a directional proposal from a replayed vote journal."""
from math import fsum, isclose, log
from sys import float_info

from agents.paper_room_advisors import CLASSES

# In the same order as the frozen model inputs, after scaling and clipping.
_INPUTS = {
    "ATLAS": ("return_5", "close_vs_sma20", "sma20_vs_sma50"),
    "ORBIT": ("volume_ratio_minus_one", "body", "body_times_volume_ratio"),
    "ECHO": ("range_position", "above_high", "below_low"),
}


def _contrast(model, vote, proposal):
    probabilities = vote["probabilities"]
    if probabilities is None:
        return None
    # Match the ballot's stable class ordering even after sorted JSON encoding.
    rival = max((side for side in CLASSES if side != proposal), key=probabilities.get)
    p, q = probabilities[proposal], probabilities[rival]
    result = {"probability":p, "rival":rival, "rival_probability":q,
              "probability_shortfall_pp":100*max(0., .50-p),
              "margin_shortfall_pp":100*max(0., .10-(p-q)),
              "terms":None, "log_ratio":None}
    # Do not infer log ratios from rounded subnormal or zero probabilities.
    if min(p,q) < float_info.min:
        return result
    left, right = (model.weights[CLASSES.index(side)] for side in (proposal,rival))
    terms = {name:x*(a-b) for name,x,a,b in
             zip(("intercept",*_INPUTS[model.name]), (1.,*vote["features"]), left, right, strict=True)}
    total = fsum(terms.values())
    if isclose(total,log(p)-log(q),rel_tol=1e-12,abs_tol=1e-12):
        result.update(terms=terms,log_ratio=total)
    return result


def explain_proposal(panel, signal_ms, issued, proposal, discussion):
    """Use only the verified ballot inputs and that meeting's fitted weights."""
    if proposal not in ("LONG","SHORT") or panel.training_sha256 != discussion["training_sha256"]:
        raise ValueError("INVALID_PROPOSAL_FIT")
    traders = []
    for model,vote in zip(panel.models,discussion["votes"],strict=True):
        if model.name != vote["agent"] or model.trained_through_ms != vote["trained_through_ms"]:
            raise ValueError("INVALID_PROPOSAL_FIT")
        traders.append({"agent":model.name, "decision":vote["decision"], "reason":vote["reason"],
                        "contrast":_contrast(model,vote,proposal)})
    return {"signal_ms":signal_ms, "recorded_utc":issued.isoformat(), "proposal":proposal,
            "decision":discussion["decision"], "reason":discussion["reason"],
            "training_sha256":panel.training_sha256, "traders":traders,
            "orders_enabled":False, "used_for_book":False, "used_for_screen":False}
