"""Compare independently audited BTC perpetual closes. Never substitute a price."""
from datetime import datetime
from math import isfinite
import sqlite3

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import LOOKBACK
from agents.paper_room_audit import audit, watch_inputs
from agents.paper_room_news_health import news_overlap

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


def _disagreement(stamp, main, ref):
    # Both replays already checked the complete six-person meeting. Match by
    # voter identity and expose only the decisions that differ at this bar.
    def votes(observation):
        meeting = observation[1]["meeting"]
        return {v["agent"]:v["decision"] for v in meeting["analysis"]["agents"]}

    left, right = votes(main), votes(ref)
    return {"bar_open_ms":stamp,
            "primary":_rule_summary(*main), "reference":_rule_summary(*ref),
            "vote_differences":[{"agent":name, "primary":vote, "reference":right[name]}
                                for name,vote in left.items() if vote!=right[name]]}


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
    disagreements = 0
    last_difference = None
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
            disagreements += 1
            last_difference = stamp
        matched.append(stamp)
    detail = None
    if last_difference is not None:
        detail = _disagreement(last_difference,main[last_difference],ref[last_difference])
    # Both latest direct timestamps matched, so the final iteration is current.
    result = {"status":"PAIRED", "source":source, "bar_open_ms":latest,
            "reference_close":reference, "difference_bps":difference,
            "primary_verdict":verdict, "reference_verdict":peer,
            "window_start_ms":start, "paired_bars":len(matched), "excluded_bars":slots-len(matched),
            "max_absolute_bps":maximum, "different_verdicts":disagreements,
            "last_disagreement":detail, "paper_positions":_compare_books(matched,main,ref)}
    if news is not None:
        result["news_overlap"] = news_overlap(matched,*news)
    return result


def cross_check(primary, reference, now, prefix, primary_news=None):
    """An optional second book must not break the independent primary audit."""
    try:
        book, log = reference
        with watch_inputs(book,log) as ensure_current:
            peer_news = {} if primary_news is not None else None
            other = audit(book,poll_log=log,with_evidence=True,prefix=prefix,news_window=peer_news)
            if prefix is not None:
                prefix.checkpoint()
            news = (primary_news,peer_news) if primary_news is not None else None
            result = _paired(primary,other,now,news)
            ensure_current()
    except (sqlite3.Error, ValueError, KeyError, TypeError, IndexError,
            ArithmeticError, AttributeError, OSError, RecursionError):
        result = {"status":"UNVERIFIED"}
    return {**result, "used_for_decisions":False, "orders_enabled":False}
