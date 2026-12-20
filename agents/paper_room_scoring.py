"""Score delayed probability forecasts against the training distribution at issuance."""
from collections import Counter, defaultdict
from heapq import nlargest, nsmallest
from itertools import chain
from math import ceil, exp, fsum, isfinite

from agents.paper_room_advisors import CLASSES, EXIT_OFFSET, FEATURES, HISTORY, label


# Supersets of the frozen feature domains. In particular, ORBIT's third
# feature uses the original volume ratio in [0,4], before subtracting one.
_DOMAINS = {"ATLAS": ((-3,3),)*3,
            "ORBIT": ((-1,3),(-3,3),(-12,12)),
            "ECHO": ((-2,2),(0,1),(0,1))}


def _upper_bp(model, target):
    """Bound a softmax probability without needing any test candles."""
    weights = model.weights
    if (not weights or len(weights)!=3 or any(len(row)!=4 for row in weights)
            or any(not isfinite(w) or abs(w)>100 for row in weights for w in row)):
        return None
    # Each rival minus target logit is affine. Minimize separately over
    # the box, even if the two minima cannot hold simultaneously.
    limits = []
    for k,row in enumerate(weights):
        if k==target:
            continue
        diff = [a-b for a,b in zip(row,weights[target])]
        low = diff[0]+fsum(min(w*l,w*h) for w,(l,h) in zip(diff[1:],_DOMAINS[model.name]))
        # Lowering a large positive difference only loosens the bound.
        limits.append(exp(min(low,700.)))
    upper = 1/(1+fsum(limits))
    # Pad for floating point arithmetic and round UP to whole basis points.
    return min(10000,ceil((upper+1e-10)*10000))


def vote_limits(panel):
    """A one-sided test. Passing the bound cannot establish a feasible vote."""
    bounds = {model.name:{side:_upper_bp(model,CLASSES.index(side)) for side in ("LONG","SHORT")}
              for model in panel.models}
    excluded = [side for side in ("LONG","SHORT")
                if sum(b[side] is not None and b[side]<5000 for b in bounds.values())>=2]
    return {"upper_bp":bounds, "excluded_consensus":excluded}


def _omission_ranges(gains, windows):
    """Exact extrema over every single and pair of omitted scored windows."""
    if len(gains)!=windows or windows<2:
        return []
    # The smallest remaining mean loses the largest gains. Keep duplicate
    # gains as distinct observations. Cancel them inside fsum so rounding
    # the full mean first cannot swamp a small remaining difference.
    best = nlargest(2,gains)
    worst = nsmallest(2,gains)
    results = []
    for k in range(1,min(windows,3)):
        remaining = windows-k
        results.append({"omitted":k, "retained":remaining,
                        "min_improvement":fsum(chain(gains,(-x for x in best[:k])))/remaining,
                        "max_improvement":fsum(chain(gains,(-x for x in worst[:k])))/remaining})
    return results


def _scores(stats, gains, windows):
    count = stats["scored"]
    paired = count and stats["paired"] == count
    return {"scored":count, "directional":stats["directional"],
            "correct_direction":stats["correct_direction"],
            "brier":stats["loss"]/count if count else None,
            "frequency_brier":stats["frequency_loss"]/count if paired else None,
            "frequency_minus_model":(stats["frequency_loss"]-stats["loss"])/count if paired else None,
            "omission_ranges":_omission_ranges(gains,windows)}


def _forecast_profile(groups, references):
    """Retrospective only. Replace each forecast by its own fit's sample mean."""
    if not groups:
        return None
    count = sum(map(len,groups.values()))
    observed = Counter()
    model_totals = Counter()
    reference_totals = Counter()
    losses,levels,changes = [],[],[]
    comparable = 0
    for digest,samples in groups.items():
        n = len(samples)
        if n>1:
            comparable += n
        for key,ref in zip(CLASSES,references[digest],strict=True):
            total = fsum(probs[key] for _,probs in samples)
            avg = total/n
            model_totals[key] += total
            reference_totals[key] += ref*n
            for target,probs in samples:
                y = int(key==target)
                observed[key] += y
                # Subtract losses on identical windows. A singleton fit
                # contributes exactly zero to the within-fit difference.
                fixed_loss = (avg-y)**2
                losses.append(fixed_loss)
                levels.append((ref-y)**2-fixed_loss)
                changes.append(fixed_loss-(probs[key]-y)**2)

    def means(totals):
        return {key:totals[key]/count for key in CLASSES}

    return {"fits":len(groups),"within_fit_samples":comparable,
            "mean_reference":means(reference_totals),"mean_probabilities":means(model_totals),
            "observed_frequencies":means(observed),"fit_mean_brier":fsum(losses)/count,
            "frequency_minus_fit_mean":fsum(levels)/count,"fit_mean_minus_model":fsum(changes)/count}


class PairedScores:
    def __init__(self, references):
        self.references = references
        self.totals = {name: Counter() for name in FEATURES}
        self.gains = {name: [] for name in FEATURES}
        self.samples = {name: defaultdict(list) for name in FEATURES}
        self.windows = 0

    def add(self, discussion, target):
        self.windows += 1
        if self.references is not None:
            # Select the seed in force when the opinion was recorded. A
            # later refit may include the outcome and cannot serve as a control.
            reference = self.references[discussion["training_sha256"]]
            frequency_loss = sum((p-int(k == target))**2 for k,p in zip(CLASSES,reference,strict=True))
        for vote in discussion["votes"]:
            probabilities = vote["probabilities"]
            if probabilities is None:
                continue
            stats = self.totals[vote["agent"]]
            stats["scored"] += 1
            loss = sum((probabilities[k]-int(k==target))**2 for k in CLASSES)
            stats["loss"] += loss
            if self.references is not None:
                stats["paired"] += 1
                stats["frequency_loss"] += frequency_loss
                self.gains[vote["agent"]].append(frequency_loss-loss)
                group = self.samples[vote["agent"]][discussion["training_sha256"]]
                group.append((target,dict(probabilities)))
            if vote["decision"] != "WAIT":
                stats["directional"] += 1
                stats["correct_direction"] += int(vote["decision"] == target)

    def report(self):
        return {name:{**_scores(stats,self.gains[name],self.windows),
                      "forecast_profile":_forecast_profile(self.samples[name],self.references)}
                for name,stats in self.totals.items()}


def timing_sensitivity(history, votes, references):
    """Historical only. Keep each seven-bar scoring grid separate, with no selection."""
    grids = []
    # At i the move starts at i+2, with its final open at i+8.
    stop = len(history) - EXIT_OFFSET - 1
    for offset in range(EXIT_OFFSET):
        scores = PairedScores(references)
        classes = Counter()
        indices = range(HISTORY-1+offset, stop, EXIT_OFFSET)
        for i in indices:
            target = label(history,i+1)
            scores.add(votes[i][1],target)
            classes[target] += 1
        grids.append({"offset_bars":offset, "windows":len(indices),
                      "class_counts":{k:classes[k] for k in CLASSES},
                      "agents":scores.report()})

    sensitivity = {}
    for name in FEATURES:
        paired = []
        for grid in grids:
            result = grid["agents"][name]
            delta = result["frequency_minus_model"]
            if result["scored"] == grid["windows"] and delta is not None:
                paired.append(delta)
        complete = len(paired) == EXIT_OFFSET
        sensitivity[name] = {"complete_grids":len(paired),
                             "positive_grids":sum(x > 0 for x in paired) if complete else None,
                             "min_improvement":min(paired) if complete else None,
                             "max_improvement":max(paired) if complete else None}
    return {"reference":"TRAINING_DELAYED_FREQUENCY", "stride_bars":EXIT_OFFSET,
            "grids":grids, "sensitivity":sensitivity, "used_for_book":False,
            "used_for_screen":False}
