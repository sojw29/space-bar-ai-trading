"""Time-uniform bounds for verified journal forecasts, never a release gate."""
from math import fsum, log, log1p, sqrt

from agents.paper_room_advisors import CLASSES, FEATURES


# One preselected journal for each of two venues, three traders, two
# alternating streams. The normal mixture already covers both tails.
ALPHA = .05
STREAMS = 2
COMPARISONS = 2 * len(FEATURES) * STREAMS


def _gains(reference, forecast, target):
    """Possible Brier gains are known at issue, before the outcome arrives."""
    p = tuple(forecast[key] for key in CLASSES)
    common = fsum((q-x)*(q+x) for q,x in zip(reference,p,strict=True))
    values = [common+2*(x-q) for q,x in zip(reference,p)]
    return min(values), values[CLASSES.index(target)], max(values)


def _sum_bounds(rows):
    """Bound the sum of conditional expected gains along one stream."""
    observed = fsum(x for _,x,_ in rows)
    # Hoeffding's variance proxy for each predictable gain range. A
    # constant contributes no uncertainty. Set the mixture precision at
    # the first varying forecast, before observing that window's result.
    proxies = [((high-low)/2)**2 for low,_,high in rows if high>low]
    if not proxies:
        return observed, observed, observed
    rho = max(proxies[0],1e-12)
    v = fsum(proxies)
    radius = sqrt((rho+v)*(2*log(COMPARISONS/ALPHA)+log1p(v/rho)))
    # Intersect with the attainable range of the sum, separately per stream.
    return (max(observed-radius,fsum(low for low,_,_ in rows)), observed,
            min(observed+radius,fsum(high for _,_,high in rows)))


def _bounds(rows):
    parts = [_sum_bounds(rows[i::STREAMS]) for i in range(STREAMS)]
    lower,mean,upper = (fsum(values)/len(rows) for values in zip(*parts))
    return {"lower":lower,"observed":mean,"upper":upper}


def gain_uncertainty(samples, expected, references):
    """Use the whole elapsed grid or withhold the comparison for everyone."""
    def report(status, bounds=None):
        return {"status":status,"elapsed_windows":expected,"bounds":bounds,
                "method":"HOEFFDING_NORMAL_MIXTURE_1","family_coverage":1-ALPHA,
                "comparisons":COMPARISONS,"streams":STREAMS,
                "used_for_book":False,"used_for_screen":False}

    if not expected:
        return report("AWAITING_OUTCOME")
    if len(samples)!=expected:
        return report("MISSING_WINDOWS")
    if references is None:
        return report("NO_REFERENCE")
    paired = {name:[] for name in FEATURES}
    for i,(issued,resolved,discussion,target) in enumerate(samples):
        # The next signal may already have been recorded before the last
        # outcome candle closed. Only require ordering within each stream.
        if issued>=resolved or (i>=STREAMS and samples[i-STREAMS][1]>=issued):
            return report("UNORDERED_OUTCOMES")
        ref = references[discussion["training_sha256"]]
        for vote in discussion["votes"]:
            if vote["probabilities"] is None:
                return report("INCOMPLETE_PROBABILITIES")
            paired[vote["agent"]].append(_gains(ref,vote["probabilities"],target))
    return report("AVAILABLE",{name:_bounds(rows) for name,rows in paired.items()})
