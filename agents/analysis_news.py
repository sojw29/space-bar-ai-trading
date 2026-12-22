"""Workspace-only RSS transport diagnostics. Never change paper observer evidence."""
from http.client import HTTPException
from math import ceil, inf
from socket import gaierror
from ssl import SSLError
from time import monotonic
from urllib.error import HTTPError, URLError

from agents.analysis_market_waits import http_wait
from agents.paper_room_news import fetch_rss


def _reason(error):
    if isinstance(error, HTTPError):
        if error.code == 429:
            return "RATE_LIMIT"
        if error.code in (401, 403):
            return "ACCESS_DENIED"
        if 300 <= error.code < 400:
            return "REDIRECT"
        return "SERVER" if 500 <= error.code < 600 else "HTTP"
    if isinstance(error, URLError):
        error = error.reason
    if isinstance(error, TimeoutError):
        return "TIMEOUT"
    if isinstance(error, gaierror):
        return "DNS"
    if isinstance(error, SSLError):
        return "TLS"
    return "NETWORK"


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
            reason = _reason(error)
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
