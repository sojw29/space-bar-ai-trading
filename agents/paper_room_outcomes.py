"""Compare verified meetings and match delayed positions to their original votes."""
from collections import Counter
from math import isclose

from agents.paper_room import LOOKBACK, POLICY
from agents.paper_room_advisors import CLASSES, FEATURES
from agents.paper_room_audit import CHART_BARS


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


def _reconcile(actual, expected):
    if not isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-8):
        raise ValueError("DELAYED_ATTRIBUTION_MISMATCH")


def _net(parts):
    return (parts["signal_move"] + parts["entry_wait"] + parts["exit_wait"] + parts["retry_move"]
            - parts["fees"] - parts["spread"] - parts["slippage"])


def _entry_review(record):
    issued,discussion = record
    return {"evidence_ms":int(issued.timestamp()*1000),
            "decision":discussion["decision"],"reason":discussion["reason"],
            "votes":[{k:v[k] for k in ("agent","decision","reason")} for v in discussion["votes"]]}


def signal_overlap(evidence, votes):
    """Count matching signal bars before any position, scheduling or cost filters."""
    history, steps, _ = evidence
    on_rule, off_rule = [0]*4, [0]*4
    agents = {name:dict.fromkeys(CLASSES,0) for name in FEATURES}
    rule_blocks, panel_blocks = Counter(), Counter()
    last_rule = last_outside = None
    confirmed = 0
    for i in range(min(votes),len(history)):
        if i not in votes:
            continue
        meeting = steps[i-LOOKBACK+1]["meeting"]
        discussion = votes[i][1]
        ballot = discussion["votes"]
        count = sum(v["decision"]=="LONG" for v in ballot)
        if meeting["verdict"]=="LONG":
            on_rule[count] += 1
            last_rule = i
            for vote in ballot:
                agents[vote["agent"]][vote["decision"]] += 1
            if discussion["decision"]=="LONG":
                confirmed += 1
            else:
                panel_blocks[discussion["reason"]] += 1
        else:
            off_rule[count] += 1
            if count>=2:
                reason = "LONG_ONLY" if meeting["verdict"]=="SHORT" else meeting["review"]
                rule_blocks[reason] += 1
                last_outside = i

    def detail(index):
        if index is None:
            return None
        meeting = steps[index-LOOKBACK+1]["meeting"]
        return {"signal_ms":history[index]["timestamp_ms"],
                "verdict":meeting["verdict"],"review":meeting["review"],
                "rule_votes":{v["agent"]:v["decision"] for v in meeting["analysis"]["agents"]},
                "panel":_entry_review(votes[index])}

    if (sum(on_rule)+sum(off_rule)!=len(votes) or
            any(sum(counts.values())!=sum(on_rule) for counts in agents.values())):
        raise ValueError("UNPAIRED_SIGNAL_COUNTS")
    return {"paired":len(votes),"on_rule_long":on_rule,"outside_rule_long":off_rule,
            "agents_on_rule_long":agents,"confirmed":confirmed,"panel_blocks":dict(panel_blocks),
            "rule_blocks":dict(rule_blocks),"last_rule_long":detail(last_rule),
            "last_outside_majority":detail(last_outside)}


class DelayedAttribution:
    """Decompose closed P&L using actual sizes and the first scheduled exit signal."""

    def __init__(self, history, receipts):
        self.history = history
        self.receipts = receipts
        self.entry = self.first_exit = self.latest = None
        self.first_reason = None
        self.reviews = []
        self.rejections = self.closed = self.with_gaps = 0
        self.coverage = {key:{"closed":0, "realized_pnl":0.}
                         for key in ("direct","other_gap","recovered_fill")}
        self.totals = {k:0. for k in ("signal_move","entry_wait","exit_wait","retry_move",
                                     "fees","spread","slippage","net_pnl")}

    def attempt(self, index, signal_ms, event):
        signal = index-2
        if (signal not in self.receipts or self.history[signal]["timestamp_ms"]!=signal_ms
                or self.history[index]["timestamp_ms"]!=event["timestamp_ms"]):
            raise ValueError("MISALIGNED_DELAYED_SIGNAL")
        if event["intent"]["side"]=="BUY":
            if self.entry is not None:
                raise ValueError("UNMATCHED_DELAYED_ENTRY")
            if event["status"]=="FILLED":
                self.entry = signal,event["fill"]
            return
        if self.entry is None:
            raise ValueError("UNMATCHED_DELAYED_EXIT")
        if self.first_exit is None:
            self.first_exit = signal
            self.first_reason = event["intent"]["reason"]
        if event["status"]!="FILLED":
            self.rejections += 1
            return

        start,buy = self.entry
        sell = event["fill"]
        qty = buy["quantity"]
        if qty!=sell["quantity"]:
            raise ValueError("UNMATCHED_DELAYED_SIZE")
        entry_close = self.history[start]["close"]
        exit_close = self.history[self.first_exit]["close"]
        # A rejected attempt has an observable opening price but no fill or fee.
        first_open = self.history[self.first_exit+2]["open"]
        parts = {"signal_move":qty*(exit_close-entry_close),
                 "entry_wait":qty*(entry_close-buy["reference_price"]),
                 "exit_wait":qty*(first_open-exit_close),
                 "retry_move":qty*(sell["reference_price"]-first_open),
                 "fees":buy["fee"]+sell["fee"],
                 "spread":buy["spread_cost"]+sell["spread_cost"],
                 "slippage":buy["slippage_cost"]+sell["slippage_cost"],
                 "net_pnl":event["realized_pnl"]}
        _reconcile(_net(parts),parts["net_pnl"])
        # These intervals never overlap. Check gaps even between signal and fill.
        gap = any(i not in self.receipts for i in range(start,index+1))
        self.latest = {"entry_signal_ms":self.history[start]["timestamp_ms"],
                       "first_exit_signal_ms":self.history[self.first_exit]["timestamp_ms"],
                       "exit_open_ms":event["timestamp_ms"], "exit_rejections":self.rejections,
                       "quantity":qty, "entry_close":entry_close, "exit_close":exit_close,
                       "entry_open":buy["reference_price"], "first_exit_open":first_open,
                       "exit_open":sell["reference_price"], "gap":gap, "parts":parts}
        self.closed += 1
        # A newer attempt can displace the last execution before the next
        # sale. Retain exits in the chart window, or the latest older sale
        # when all exits precede the window.
        if self.reviews and self.reviews[-1][0]<len(self.history)-CHART_BARS:
            self.reviews.clear()
        threshold = None
        if self.first_reason=="STOP":
            threshold = buy["fill_price"]*(1-POLICY["stop"])
        elif self.first_reason=="TAKE":
            threshold = buy["fill_price"]*(1+POLICY["take"])
        detail = {"number":self.closed, "trade":self.latest,
                  "entry_price":buy["fill_price"], "exit_price":sell["fill_price"],
                  "first_reason":self.first_reason, "threshold_close":threshold,
                  "first_evidence_ms":int(self.receipts[self.first_exit][0].timestamp()*1000),
                  "final_reason":event["intent"]["reason"],"final_signal_ms":signal_ms,
                  "final_evidence_ms":int(self.receipts[signal][0].timestamp()*1000)}
        self.reviews.append((index,start,detail))
        self.with_gaps += int(gap)
        # Only successful fill bars determine price provenance. A rejected
        # attempt may fall in a gap, but its opening price was never booked.
        if start+2 not in self.receipts or index not in self.receipts:
            source = "recovered_fill"
        else:
            source = "other_gap" if gap else "direct"
        self.coverage[source]["closed"] += 1
        self.coverage[source]["realized_pnl"] += parts["net_pnl"]
        for key,value in parts.items():
            self.totals[key] += value
        self.entry = self.first_exit = None
        self.first_reason = None
        self.rejections = 0

    def closed_reviews(self, votes):
        """Attach only the original entry votes, separately from the rule ledger."""
        return [{**detail,"entry":_entry_review(votes[start])}
                for _,start,detail in reversed(self.reviews)]

    def open_position(self, costs, votes):
        """Mark a filled entry against the latest close without inventing an exit."""
        if self.entry is None:
            _reconcile(costs["unrealized"],0.)
            return None
        start,buy = self.entry
        signal,opening,mark = self.history[start],self.history[start+2],self.history[-1]
        qty = buy["quantity"]
        _reconcile(buy["reference_price"],opening["open"])
        move = qty*(mark["close"]-signal["close"])
        wait = qty*(signal["close"]-opening["open"])
        net = move+wait-buy["fee"]-buy["spread_cost"]-buy["slippage_cost"]
        _reconcile(net,costs["unrealized"])
        # Keep the original discussion even if a newer fit or an unsuccessful
        # sale has replaced the latest meeting or execution on the monitor.
        return {**_entry_review(votes[start]),
                "entry_signal_ms":signal["timestamp_ms"],"entry_close":signal["close"],
                "entry_open_ms":opening["timestamp_ms"],"entry_open":opening["open"],
                "mark_bar_ms":mark["timestamp_ms"],"mark_close":mark["close"],
                "quantity":qty,"exit_rejections":self.rejections,
                "gap":any(i not in self.receipts for i in range(start,len(self.history))),
                "parts":{"signal_move":move,"entry_wait":wait,"fees":buy["fee"],
                         "spread":buy["spread_cost"],"slippage":buy["slippage_cost"],"net_pnl":net}}

    def report(self, summary, costs):
        if self.closed!=summary["closed_trades"]:
            raise ValueError("DELAYED_ATTRIBUTION_MISMATCH")
        _reconcile(_net(self.totals),summary["realized_pnl"])
        _reconcile(self.totals["net_pnl"],summary["realized_pnl"])
        pending = self.entry[1] if self.entry else {}
        _reconcile(pending.get("quantity",0.),summary["open_quantity"])
        for key,field in (("fees","fee"),("spread","spread_cost"),("slippage","slippage_cost")):
            _reconcile(self.totals[key]+pending.get(field,0.),costs[key])
        if (sum(group["closed"] for group in self.coverage.values()) != self.closed
                or self.coverage["direct"]["closed"] != self.closed-self.with_gaps):
            raise ValueError("DELAYED_COVERAGE_MISMATCH")
        _reconcile(sum(group["realized_pnl"] for group in self.coverage.values()), summary["realized_pnl"])
        return {"closed":self.closed, "with_gaps":self.with_gaps, "coverage":self.coverage,
                "totals":self.totals, "latest":self.latest}
