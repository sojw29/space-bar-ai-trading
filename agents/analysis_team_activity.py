"""Transient worker states for an authenticated, same-version desk watch.

Only the request that acquired a full first round can publish activity.
No worker observations, answers, request IDs or credentials are retained.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock, get_ident

from agents.analysis_team_roles import ROLES


_request = ContextVar("research_request", default=None)


class Activity:
    def __init__(self):
        self._lock = Lock()
        self._active = {}

    @contextmanager
    def track(self, owner, body):
        """Bind the request locally. Admission and data checks may still fail."""
        action, source = body["action"], body["source"]
        version, close = body["expected"], body["close_ms"]
        if (action not in ("research", "revise") or source not in ("BYBIT", "CSV")
                or type(version) is not int or version < 0
                or type(close) is not int or not 0 < close < 2**53):
            raise ValueError("DESK_REQUEST_INVALID")
        key = owner, version
        item = dict(action=action, source=source, close_ms=close)
        token = _request.set((self, key, item, get_ident()))
        try:
            yield
        finally:
            _request.reset(token)
            with self._lock:
                # A second attempt rejected by the session's capacity gate
                # must not erase an already running analysis.
                if self._active.get(key) is item:
                    del self._active[key]
                # A context copied during the request cannot revive its hint.
                item.clear()

    def snapshot(self, owner, version):
        if type(version) is not int:
            return None
        with self._lock:
            item = self._active.get((owner, version))
            if item is not None:
                return dict(item, roles=item["roles"].copy())
        return None


def record_work(frozen, compute, names, dispatch):
    """Observe the real compute boundary for both pinned and extended rosters."""
    context = _request.get()
    # Explicit rosters belong to saved-opinion verification and review.
    if context is None or names is not None:
        return dispatch(frozen, compute, names)
    activity, key, item, thread = context
    if (get_ident() != thread or not item or frozen["source"] != item["source"]
            or frozen["close_ms"] != item["close_ms"]):
        return dispatch(frozen, compute, names)
    with activity._lock:
        if key in activity._active:
            raise OverflowError("RESEARCH_BUSY")
        roles = dict.fromkeys(ROLES, "WAITING")
        item["roles"] = roles
        activity._active[key] = item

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
