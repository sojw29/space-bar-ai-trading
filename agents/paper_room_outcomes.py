"""Match closed delayed rule positions to the original panel at the entry signal."""
from math import isclose


def _empty():
    return {"closed": 0, "wins": 0, "losses": 0, "flat": 0,
            "winning_pnl": 0., "losing_pnl": 0., "realized_pnl": 0.}


def _add(bucket, pnl):
    bucket["closed"] += 1
    bucket["realized_pnl"] += pnl
    if pnl > 0:
        bucket["wins"] += 1
        bucket["winning_pnl"] += pnl
    elif pnl < 0:
        bucket["losses"] += 1
        bucket["losing_pnl"] += pnl
    else:
        bucket["flat"] += 1


class ControlOutcomes:
    """Read verified fills only. A rejected exit keeps the original entry review."""

    def __init__(self, receipts, votes):
        self.receipts = receipts
        self.votes = votes
        self.entry = None
        self.groups = {key: _empty() for key in ("confirmed", "vetoed", "gap")}
        self.reasons = {}
        self.voters = {}

    def fill(self, index, signal_index, event):
        if event["fill"]["side"] == "BUY":
            if self.entry is not None or signal_index not in self.votes:
                raise ValueError("UNMATCHED_CONTROL_ENTRY")
            self.entry = signal_index
            return
        start = self.entry
        if start is None:
            raise ValueError("UNMATCHED_CONTROL_EXIT")
        self.entry = None
        pnl = event["realized_pnl"]
        # Include the intervening bar before the entry and the exit price.
        # Positions never overlap, so the total scan stays linear.
        if any(i not in self.receipts for i in range(start, index+1)):
            _add(self.groups["gap"], pnl)
            return
        _, discussion = self.votes[start]
        if discussion["decision"] == "LONG":
            _add(self.groups["confirmed"], pnl)
            return
        _add(self.groups["vetoed"], pnl)
        _add(self.reasons.setdefault(discussion["reason"], _empty()), pnl)
        for vote in discussion["votes"]:
            choices = self.voters.setdefault(vote["agent"], {})
            reasons = choices.setdefault(vote["decision"], {})
            _add(reasons.setdefault(vote["reason"], _empty()), pnl)

    def report(self, summary):
        if ((self.entry is not None) != bool(summary["open_quantity"])
                or sum(g["closed"] for g in self.groups.values()) != summary["closed_trades"]
                or not isclose(sum(g["realized_pnl"] for g in self.groups.values()),
                               summary["realized_pnl"], rel_tol=1e-12, abs_tol=1e-8)):
            raise ValueError("CONTROL_OUTCOMES_MISMATCH")
        return {**self.groups, "veto_reasons": self.reasons, "veto_votes": self.voters}
