"""Versioned private research rounds, persisted before any peer interaction."""
from threading import BoundedSemaphore

from agents.analysis_team import canonical, calculate, frame, first_round, identity
from agents.analysis_team_roles import ROLES


_CAPACITY = BoundedSemaphore(1)


def _latest(events):
    result = None
    for event in reversed(events):
        if event["kind"] == "REVIEW" and result is None:
            result = event["data"]
        if event["kind"] == "RESEARCH":
            if result and result["initial_seq"] != event["seq"]:
                raise ValueError("RESEARCH_LINK_INVALID")
            return event, result
    return None, None


def summary(events):
    """Project explanations only. Never send the raw memory or news frame."""
    item, result = _latest(events)
    if item is None:
        return None
    data = item["data"]
    opinions = [dict(o, title=ROLES[o["agent"]].title, task=ROLES[o["agent"]].assignment)
                for o in data["opinions"]]
    return dict(seq=item["seq"], source=data["source"], close_ms=data["close_ms"],
                asof=data["asof"], opinions=opinions, review=result["review"] if result else None)


def research(body, report, events):
    """Calls are authorized and checked against the current market by DeskStore."""
    base = dict(agent="ALL", source=body["source"], close_ms=body["close_ms"], asof=report["asof"])
    if body["action"] == "research":
        if not _CAPACITY.acquire(blocking=False):
            raise OverflowError("RESEARCH_BUSY")
        try:
            frozen = frame(report, events=events)
            return dict(base, frame=frozen, opinions=first_round(frozen))
        finally:
            _CAPACITY.release()

    from agents.analysis_team_review import review
    item, result = _latest(events)
    if not item or result:
        raise ValueError("RESEARCH_REQUIRED")
    initial = item["data"]
    frozen = initial["frame"]
    if (initial["source"] != body["source"] or initial["close_ms"] != body["close_ms"]
            or frozen["inputs"]["bars"] != report["market"]["bars"]
            or frozen["id"] != identity({k:v for k,v in frozen.items() if k != "id"})):
        raise ValueError("DESK_MARKET_CHANGED")
    # Use the recorded publication cutoff even if newer headlines have arrived.
    # Reproduce non-faulted opinions before any questions are exchanged. A
    # failed analyst remains unavailable and cannot acquire a vote on retry.
    originals = initial["opinions"]
    names = [o["agent"] for o in originals if o["status"] != "ERROR"]
    replayed = first_round(frozen, calculate, names) if names else []
    if canonical(replayed) != canonical([o for o in originals if o["status"] != "ERROR"]):
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    return dict(base, initial_seq=item["seq"], review=review(originals))
