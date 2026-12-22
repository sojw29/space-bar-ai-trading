"""Workspace-only RSS transport diagnostics. Never change paper observer evidence."""
from http.client import HTTPException
from math import ceil, inf
from time import monotonic
from urllib.error import HTTPError

from agents.analysis_market_waits import http_wait, transport_reason
from agents.paper_room_news import fetch_rss


class NewsRequests:
    """One collection per instance. Only the single news worker owns the deadlines."""

    def __init__(self, deadlines, clock):
        self.deadlines = deadlines
        self.clock = clock
        self.failures = {}

    def fetch(self, source):
        if source in self.deadlines:
            until, reason = self.deadlines[source]
            if monotonic() < until:
                self.failures[source] = dict(reason=reason, attempted=False)
                # Let the existing collector handle fallbacks and source accounting.
                raise OSError("RSS_WAIT")
            del self.deadlines[source]
        try:
            return fetch_rss(source)
        except (OSError, HTTPException) as error:
            reason = transport_reason(error)
            self.failures[source] = dict(reason=reason, attempted=True)
            if isinstance(error, HTTPError):
                with error:
                    delay = http_wait(error, self.clock)
                    if delay:
                        self.deadlines[source] = monotonic()+delay, reason
            raise

    def diagnostics(self):
        tick = monotonic()
        result = {}
        for source, details in self.failures.items():
            result[source] = dict(details)
            if source in self.deadlines:
                until, _ = self.deadlines[source]
                result[source]["remaining_seconds"] = None if until == inf else max(0, ceil(until-tick))
        return result
