"""Score delayed probability forecasts against the training distribution at issuance."""
from collections import Counter

from agents.paper_room_advisors import CLASSES, EXIT_OFFSET, FEATURES, HISTORY, label


def _scores(stats):
    count = stats["scored"]
    paired = count and stats["paired"] == count
    return {"scored":count, "directional":stats["directional"],
            "correct_direction":stats["correct_direction"],
            "brier":stats["loss"]/count if count else None,
            "frequency_brier":stats["frequency_loss"]/count if paired else None,
            "frequency_minus_model":(stats["frequency_loss"]-stats["loss"])/count if paired else None}


class PairedScores:
    def __init__(self, references):
        self.references = references
        self.totals = {name: Counter() for name in FEATURES}

    def add(self, discussion, target):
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
            if self.references is not None:
                stats["paired"] += 1
                stats["frequency_loss"] += frequency_loss
            stats["loss"] += sum((probabilities[k]-int(k==target))**2 for k in CLASSES)
            if vote["decision"] != "WAIT":
                stats["directional"] += 1
                stats["correct_direction"] += int(vote["decision"] == target)

    def report(self):
        return {name:_scores(stats) for name,stats in self.totals.items()}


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
