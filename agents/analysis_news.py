"""Workspace-only RSS display and transport. Never change paper observer evidence."""
import re
from http.client import HTTPException
from math import ceil, inf
from time import monotonic
from urllib.error import HTTPError

from agents.analysis_market_waits import http_wait, transport_reason
from agents.paper_room_news import fetch_rss


# Extract literal headline evidence only. A question, denial or proposed
# restriction can mention the same words as a confirmed event.
_PAUSE = r"(?:halt(?:s|ed|ing)?|paus(?:e[ds]?|ing)|suspend(?:s|ed|ing)?|freez(?:es?|ing)|froze[n]?)"
_RISK_PATTERNS = {
    "WITHDRAWAL_PAUSE": re.compile(
        rf"\b(?:{_PAUSE} (?:deposits (?:and|&) )?(?:(?:btc|bitcoin|eth|crypto|all) )?withdrawals?"
        rf"|withdrawals? (?:are |were |have been )?(?:temporarily )?{_PAUSE})\b", re.I),
    "WALLET_INCIDENT": re.compile(
        r"\b(?:(?:hot|cold)[ -])?wallets?[ -](?:(?:was |were )?(?:drained|compromised)"
        r"|theft|breach|incident)\b", re.I),
    "BREACH": re.compile(r"\b(?:security|data)[ -]breach(?:es)?\b", re.I),
    "PHISHING": re.compile(r"\bphishing\b", re.I),
}


def headline_lists(articles, limit=12):
    """Build the general list and the union of extra titles needed for each filter.

    Input is already verified, deduplicated and sorted newest first. An older
    omitted item will expire before any newer item it could displace.
    """
    btc = risk = 0
    general, extra = [], []
    for index, article in enumerate(articles):
        mentions = {key:match.group() for key, pattern in _RISK_PATTERNS.items()
                    if (match := pattern.search(article["title"]))}
        if mentions:
            article = dict(article, risk_mentions=mentions)
        if index < limit:
            general.append(article)
        bitcoin = btc < limit and "BTC" in article["assets"]
        security = risk < limit and (bool(mentions) or any(
            label in ("REGULATION","EXCHANGE_SECURITY") for label in article["categories"]))
        if bitcoin or security:
            btc += bitcoin
            risk += security
            if index >= limit:
                extra.append(article)
        if btc == risk == limit:
            break
    return general, extra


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
