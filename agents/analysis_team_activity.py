"""Transient worker states for an authenticated, same-version desk watch.

First rounds, committee reviews and assigned recalculations publish activity.
Reply recipients are counted separately from the calculation worker slot.
No worker observations, answers, request IDs or credentials are retained.
"""
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from threading import Lock, get_ident

from agents.analysis_team_roles import ROLES


_request = ContextVar("research_request", default=None)


@dataclass(eq=False, repr=False)
class _Work:
    # Keep visibility separate from the public fields and the owner/version
    # execution gate. A login change must neither expose nor free a manual job.
    item: dict
    scheduled: bool
    scope: str | None

    def snapshot(self):
        return dict(self.item, roles=self.item["roles"].copy())


class Activity:
    def __init__(self):
        self._lock = Lock()
        self._active = {}
        self._answers = {}

    @contextmanager
    def answering(self, body, names, scope=None, *, round_seq):
        """Bind recipients to a validated journal round, even on a shared close."""
        version = body["expected"]
        assigned = frozenset(names)
        if (type(version) is not int or type(round_seq) is not int or not 0 < round_seq <= version < 2**53
                or not assigned or not assigned <= ROLES.keys()
                or not (body["action"] == "consult" or body["action"] == "brief"
                        and body["round_seq"] == round_seq
                        and body["task"] in ("ASK", "COUNTER", "GAPS", "CONDITIONS"))):
            raise ValueError("DESK_REQUEST_INVALID")
        key = body["owner"], version, scope
        with self._lock:
            rounds = self._answers.setdefault(key, {})
            counts = rounds.setdefault(round_seq, Counter())
            counts.update(assigned)
        try:
            yield
        finally:
            with self._lock:
                counts.subtract(assigned)
                if not any(counts.values()):
                    del rounds[round_seq]
                    if not rounds:
                        del self._answers[key]

    def track(self, owner, body, *, scheduled=False, scope=None):
        """Bind the request locally. Admission and data checks may still fail."""
        action, source = body["action"], body["source"]
        version, close = body["expected"], body["close_ms"]
        # Only the scheduler starts a live batch. Its review stays under
        # the same binding and enters through record_work's transition.
        if (action not in ("research", "revise", "review") or source not in ("BYBIT", "CSV")
                or type(scheduled) is not bool or (scheduled and (action != "research" or source != "BYBIT"))
                or type(version) is not int or version < 0
                or type(close) is not int or not 0 < close < 2**53):
            raise ValueError("DESK_REQUEST_INVALID")
        item = dict(action=action, source=source, close_ms=close)
        return self._bind((owner, version), _Work(item, scheduled, scope))

    def verifying(self, body, original, names, *, scope=None):
        """Bind a validated BRIEF to one saved round, including older meetings."""
        version, seq = body["expected"], body["round_seq"]
        if (body["action"] != "brief" or body["task"] != "VERIFY"
                or type(seq) is not int or type(version) is not int or not 0 < seq <= version
                or not names or not set(names) <= ROLES.keys()):
            raise ValueError("DESK_REQUEST_INVALID")
        item = dict(action="verify", source=original["source"], close_ms=original["close_ms"], round_seq=seq)
        return self._bind((body["owner"], version), _Work(item, False, scope), frozenset(names))

    @contextmanager
    def _bind(self, key, work, assigned=None):
        token = _request.set((self, key, work, get_ident(), assigned))
        try:
            yield
        finally:
            _request.reset(token)
            with self._lock:
                # A second attempt rejected by the session's capacity gate
                # must not erase an already running analysis.
                if self._active.get(key) is work:
                    del self._active[key]
                # A context copied during the request cannot revive its hint.
                work.item.clear()
                work.scope = None

    def hints(self, owner, version, scope=None):
        """Copy both signals at one instant without retaining a question or reply."""
        if type(version) is not int:
            return {}
        with self._lock:
            result = {}
            work = self._active.get((owner, version))
            if work is not None and (work.scheduled or work.scope == scope):
                result["activity"] = work.snapshot()
                if work.scheduled:
                    result["activity"]["scheduled"] = True
            rounds = self._answers.get((owner, version, scope))
            if rounds:
                # Copy both views under the same lock. Never expose counts,
                # request identifiers or the questions being answered.
                groups = [dict(round_seq=seq, roles=[name for name in ROLES if counts[name]])
                          for seq, counts in sorted(rounds.items())]
                assigned = {name for group in groups for name in group["roles"]}
                result["answering"] = [name for name in ROLES if name in assigned]
                result["answering_rounds"] = groups
            return result

    def snapshot(self, owner, version):
        """Internal capacity probe. Authenticated watches must use hints()."""
        if type(version) is not int:
            return None
        with self._lock:
            work = self._active.get((owner, version))
            return work.snapshot() if work is not None else None


def record_work(frozen, compute, names, dispatch, *, review=False):
    """Observe the real compute boundary for both pinned and extended rosters."""
    context = _request.get()
    if context is None:
        return dispatch(frozen, compute, names)
    activity, key, work, thread, assigned = context
    item = work.item
    # Explicit rosters are not sufficient to identify a review or an assignment.
    verify = assigned is not None
    if (names is not None) != (review or verify):
        return dispatch(frozen, compute, names)
    if (get_ident() != thread or not item or frozen["source"] != item["source"]
            or frozen["close_ms"] != item["close_ms"]):
        return dispatch(frozen, compute, names)
    # A scheduled research/review batch has just one committed journal head.
    # Replace the first phase's states together, keeping that owner/version.
    transition = review and work.scheduled and item["action"] == "research"
    if not transition and (item["action"] == "review") != review:
        return dispatch(frozen, compute, names)
    if (review or verify) and (not names or len(set(names)) != len(names)
                               or not set(names) <= (assigned if verify else ROLES.keys())):
        raise ValueError("INVALID_ROSTER")
    with activity._lock:
        active = activity._active.get(key)
        if active is not None and not (transition and active is work):
            raise OverflowError("RESEARCH_BUSY")
        if verify:
            roles = {name: "UNAVAILABLE" if name in assigned else "UNASSIGNED" for name in ROLES}
            roles.update(dict.fromkeys(names, "WAITING"))
        else:
            roles = {name: "WAITING" if not review or name in names else "EXCLUDED" for name in ROLES}
        if review:
            item["action"] = "review"
        item["roles"] = roles
        activity._active[key] = work

    # ThreadPoolExecutor does not have to propagate the request context.
    # The calculator receives the original observation and no extra inputs.
    def observed(observation):
        name = observation["agent"]
        with activity._lock:
            roles[name] = "RUNNING"
        state = "ERROR"
        try:
            result = compute(observation)
            if isinstance(result, dict) and result.get("status") in ("OBSERVED", "PARTIAL", "INSUFFICIENT"):
                state = "RETURNED"
            return result
        finally:
            with activity._lock:
                roles[name] = state

    rows = dispatch(frozen, observed, names)
    # Submission failures and validation errors can arise outside compute().
    with activity._lock:
        for row in rows:
            if row["status"] == "ERROR":
                roles[row["agent"]] = "ERROR"
    return rows
