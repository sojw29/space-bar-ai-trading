"""Compare independently audited BTC perpetual closes. Never substitute a price."""
from datetime import datetime, timedelta
from itertools import combinations
from math import isfinite
import sqlite3

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import LOOKBACK
from agents.paper_room_advisors import CLASSES, FEATURES
from agents.paper_room_audit import audit, watch_inputs
from agents.paper_room_minutes import rule_tally
from agents.paper_room_news_health import news_overlap
from agents.paper_room_peer_read import finish_peer_read

DAY = 86_400_000


def _observations(report):
    bars, steps, receipts = report["_evidence"]
    return {bars[i]["timestamp_ms"]:(bars[i]["close"],steps[i-LOOKBACK+1])
            for i in receipts}


def _rule_summary(price, step):
    meeting = step["meeting"]
    analysis = meeting["analysis"]
    commander = analysis["commander"]
    return {"close":price, "verdict":meeting["verdict"], "review":meeting["review"],
            "long_votes":commander["long_votes"], "short_votes":commander["short_votes"],
            "risk_veto":commander["risk_veto"], "volume_ratio":analysis["metrics"]["volume_ratio"]}


def _minimum_changes(origin, other, target):
    """All smallest sets of other-venue inputs sufficient to reproduce its verdict."""
    names = [key for key in origin if origin[key]!=other[key]]
    for size in range(1,len(names)+1):
        matches = []
        for group in combinations(names,size):
            trial = dict(origin)
            trial.update((key,other[key]) for key in group)
            risk = trial.pop("APEX")
            _,_,_,verdict,_ = rule_tally(trial,risk)
            if verdict==target:
                matches.append(list(group))
        if matches:
            return matches
    raise ValueError("UNREPRODUCIBLE_RULE_DIFFERENCE")


def _indicator_evidence(stamp, bars, step, changed):
    """Expose the inputs behind differing ballots at their original signal time."""
    i = (stamp-bars[0]["timestamp_ms"])//INTERVAL_MS
    if i<LOOKBACK-1 or bars[i]["timestamp_ms"]!=stamp:
        raise ValueError("UNMATCHED_RULE_HISTORY")
    metrics = step["meeting"]["analysis"]["metrics"]
    inputs = {}
    if "ATLAS" in changed:
        inputs.update(sma20=metrics["sma20"],sma50=metrics["sma50"])
    if "ORBIT" in changed:
        inputs["open"] = bars[i]["open"]
    if "ECHO" in changed:
        prior = bars[i-20:i]
        inputs.update(high20=max(bar["high"] for bar in prior),low20=min(bar["low"] for bar in prior))
    if "PULSE" in changed:
        inputs["momentum_pct"] = 100*(bars[i]["close"]/bars[i-5]["close"]-1)
    if "APEX" in changed:
        inputs["volatility_pct"] = 100*metrics["realized_volatility"]
    return inputs


def compare_rule_inputs(stamp, main, ref, primary_bars, reference_bars):
    """Explain two verified meetings at one open time without changing either ballot."""
    def inputs(observation):
        meeting = observation[1]["meeting"]
        analysis = meeting["analysis"]
        votes = {v["agent"]:v["decision"] for v in analysis["agents"]}
        # APEX always abstains on direction. Its risk flag is a separate input.
        result = {name:votes[name] for name in ("ATLAS","ORBIT","ECHO","PULSE")}
        result["APEX"] = analysis["commander"]["risk_veto"]
        return result

    left,right = inputs(main),inputs(ref)
    primary,reference = _rule_summary(*main),_rule_summary(*ref)
    changed = {name for name in left if left[name]!=right[name]}
    different = primary["verdict"] != reference["verdict"]
    return {"bar_open_ms":stamp,"primary":primary,"reference":reference,
            "vote_differences":[{"agent":name,"primary":vote,"reference":right[name]}
                                for name,vote in left.items() if name!="APEX" and vote!=right[name]],
            "indicators":{"primary":_indicator_evidence(stamp,primary_bars,main[1],changed),
                          "reference":_indicator_evidence(stamp,reference_bars,ref[1],changed)},
            "minimum_changes":{
                "to_reference":_minimum_changes(left,right,reference["verdict"]) if different else [],
                "to_primary":_minimum_changes(right,left,primary["verdict"]) if different else []}}


def _book_state(step):
    # The quantity includes this bar's simulated fill. The next intent
    # may be rejected or retried and cannot affect that quantity yet.
    intent = step["next_intent"]
    return {"holding":step["quantity"] > 0, "next_side":intent["side"] if intent else None,
            "verdict":step["meeting"]["verdict"], "reason":step["reason"]}


def _compare_books(stamps, main, ref):
    counts = {"both_flat":0, "both_long":0, "primary_only":0, "reference_only":0}
    different = same_verdict = 0
    last = None
    for stamp in stamps:
        left = _book_state(main[stamp][1])
        right = _book_state(ref[stamp][1])
        if left["holding"]:
            counts["both_long" if right["holding"] else "primary_only"] += 1
        else:
            counts["reference_only" if right["holding"] else "both_flat"] += 1
        if left["next_side"] != right["next_side"]:
            different += 1
            same_verdict += int(left["verdict"] == right["verdict"])
            last = {"bar_open_ms":stamp, "primary":left, "reference":right}
    # The two latest direct observations are always in a paired window.
    return {**counts, "different_intents":different, "different_intents_on_agreement":same_verdict,
            "last_intent_difference":last, "latest":{"primary":left, "reference":right}}


def _paired(primary, other, now, news=None):
    source = other["source"]
    if source == primary["source"]:
        raise ValueError("SAME_MARKET_SOURCE")
    if now < datetime.fromisoformat(other["poll_health"]["last_poll_utc"]).timestamp():
        raise ValueError("REFERENCE_CLOCK_ROLLBACK")
    if other["poll_health"]["market_status"] != "OK":
        return {"status":"REFERENCE_FAILED","source":source}
    main, ref = _observations(primary), _observations(other)
    latest = max(main)
    if latest != max(ref):
        return {"status":"DIFFERENT_BARS","source":source,"reference_ms":max(ref)}
    # The overlapping part of the last 24h, after both first direct reads.
    start = max(min(main), min(ref), latest-DAY+INTERVAL_MS)
    slots = (latest-start)//INTERVAL_MS+1
    matched = []
    differences = []
    maximum = 0.
    for stamp in range(start,latest+1,INTERVAL_MS):
        if stamp not in main or stamp not in ref:
            continue
        price, step = main[stamp]
        reference, other_step = ref[stamp]
        verdict, peer = step["meeting"]["verdict"], other_step["meeting"]["verdict"]
        difference = 10_000 * (price/reference - 1)
        if not isfinite(difference):
            raise ValueError("INVALID_CLOSE_COMPARISON")
        maximum = max(maximum,abs(difference))
        if verdict != peer:
            differences.append(compare_rule_inputs(stamp,main[stamp],ref[stamp],
                                                   primary["_evidence"][0],other["_evidence"][0]))
        matched.append(stamp)
    # Both latest direct timestamps matched, so the final iteration is current.
    result = {"status":"PAIRED", "source":source, "bar_open_ms":latest,
            "reference_close":reference, "difference_bps":difference,
            "primary_verdict":verdict, "reference_verdict":peer,
            "window_start_ms":start, "paired_bars":len(matched), "excluded_bars":slots-len(matched),
            "max_absolute_bps":maximum, "different_verdicts":len(differences),
            "last_disagreement":differences[-1] if differences else None,
            "earlier_disagreements":differences[:-1],"paper_positions":_compare_books(matched,main,ref)}
    if news is not None:
        result["news_overlap"] = news_overlap(matched,*news)
    return result


def _by_signal(report, votes):
    history = report["_evidence"][0]
    return {history[i]["timestamp_ms"]:value for i,value in votes.items()}


def _panel_summary(record):
    issued,discussion = record
    return {"recorded_utc":issued.isoformat(),"decision":discussion["decision"],
            "reason":discussion["reason"],
            "votes":{v["agent"]:{"decision":v["decision"],"reason":v["reason"],
                                 "probabilities":v["probabilities"]} for v in discussion["votes"]}}


def _runs(report, votes, skip):
    # Only the latest, still-open issuance slot may be set aside. Poll
    # failures, backfill and failed feed retries already reset coverage_runs.
    end = len(report["_evidence"][0])-1-skip
    runs = report["poll_health"]["coverage_runs"]
    counts = {key:max(0,runs[key]["bars"]-skip) for key in ("market","news")}
    n = 0
    while end-n in votes:
        n += 1
    return dict(counts,forecasts=n)


def shared_day(primary, votes, other, peer_votes):
    """Intersect the current audited runs, independent of the 288-bar price view."""
    books = ((primary,votes),(other,peer_votes))
    latest = [len(report["_evidence"][0])-1 for report,_ in books]
    stamp = primary["_evidence"][0][-1]["timestamp_ms"]
    if other["_evidence"][0][-1]["timestamp_ms"] != stamp:
        raise ValueError("PANEL_WINDOW_MISMATCH")
    recorded = [index in journal for index,(_,journal) in zip(latest,books)]
    skip = int(not all(recorded))
    runs = [_runs(report,journal,skip) for report,journal in books]
    bars = min(min(row.values()) for row in runs)
    first = last = None
    seconds = complete = 0
    if bars:
        # At the first shared bar, the later issuance is the last stream
        # to start. At the last bar the earlier direct read ends the overlap.
        starts, ends = [], []
        missing = set()
        for index,(report,journal) in zip(latest,books):
            receipts = report["_evidence"][2]
            end = index-skip
            starts.append(journal[end-bars+1][0])
            ends.append(receipts[end][0])
            for offset in range(bars):
                if any(v["probabilities"] is None for v in journal[end-offset][1]["votes"]):
                    missing.add(offset)
        complete = bars-len(missing)
        seconds = max(0,(min(ends)-max(starts))//timedelta(seconds=1))
        last = stamp-skip*INTERVAL_MS
        first = last-(bars-1)*INTERVAL_MS
    minimum = DAY//INTERVAL_MS+1
    return {"bars":bars, "elapsed_seconds":seconds, "complete_probability_bars":complete,
            "first_bar_ms":first, "last_bar_ms":last, "required_bars":minimum,
            "primary":dict(runs[0],latest_recorded=recorded[0]),
            "reference":dict(runs[1],latest_recorded=recorded[1]),
            "covered":not skip and bars>=minimum and seconds>=DAY//1000,
            "used_for_screen":False}


def recorded_panels(comparison, primary, votes, other, peer_votes):
    """Compare only contemporaneous journal entries on directly observed pairs."""
    left,right = _by_signal(primary,votes),_by_signal(other,peer_votes)
    observed = _observations(primary).keys() & _observations(other).keys()
    start,end = comparison["window_start_ms"],comparison["bar_open_ms"]
    stamps = {t for t in observed if start<=t<=end}
    if len(stamps)!=comparison["paired_bars"]:
        raise ValueError("PANEL_WINDOW_MISMATCH")
    paired = stamps & left.keys() & right.keys()
    counts = {name:0 for name in FEATURES}
    gaps = {name:{"samples":0,"max_pp":None,"signal_ms":None,"direction":None} for name in FEATURES}
    decisions = 0
    details = []
    for stamp in sorted(paired):
        a,b = _panel_summary(left[stamp]),_panel_summary(right[stamp])
        decisions += int(a["decision"]!=b["decision"])
        for name in counts:
            x,y = a["votes"][name],b["votes"][name]
            counts[name] += int(x["decision"]!=y["decision"])
            if x["probabilities"] is None or y["probabilities"] is None:
                continue
            gap = gaps[name]
            gap["samples"] += 1
            for direction in CLASSES:
                pp = abs(x["probabilities"][direction]-y["probabilities"][direction])*100
                if gap["max_pp"] is None or pp>gap["max_pp"]:
                    gap.update(max_pp=pp,signal_ms=stamp,direction=direction)
    if comparison["last_disagreement"]:
        for item in comparison["earlier_disagreements"]+[comparison["last_disagreement"]]:
            stamp = item["bar_open_ms"]
            row = {"bar_open_ms":stamp,"primary_recorded":stamp in left,"reference_recorded":stamp in right}
            if stamp in paired:
                row.update(primary=_panel_summary(left[stamp]),reference=_panel_summary(right[stamp]))
            details.append(row)
    return {"status":"VERIFIED","paired":len(paired),"probability_gaps":gaps,
            "primary_only":len((stamps & left.keys())-right.keys()),
            "reference_only":len((stamps & right.keys())-left.keys()),"neither":len(stamps-left.keys()-right.keys()),
            "different_decisions":decisions,"different_votes":counts,"rule_disagreements":details,
            "orders_enabled":False,"used_for_decisions":False}


def cross_check(primary, reference, now, prefix, primary_news=None, paired_evidence=None, job=None):
    """An optional second book must not break the independent primary audit."""
    try:
        book, log = reference
        with watch_inputs(book,log) as ensure_current:
            ready = finish_peer_read(job,log,prefix) if job is not None else None
            if ready is None:
                peer_news = {} if primary_news is not None else None
                other = audit(book,poll_log=log,with_evidence=True,prefix=prefix,news_window=peer_news)
            else:
                other,peer_news = ready
            if prefix is not None:
                prefix.checkpoint()
            news = (primary_news,peer_news) if primary_news is not None else None
            result = _paired(primary,other,now,news)
            ensure_current()
            if paired_evidence is not None and result["status"]=="PAIRED":
                paired_evidence.update(other)
    except (sqlite3.Error, ValueError, KeyError, TypeError, IndexError,
            ArithmeticError, AttributeError, OSError, RecursionError):
        result = {"status":"UNVERIFIED"}
    return {**result, "used_for_decisions":False, "orders_enabled":False}
