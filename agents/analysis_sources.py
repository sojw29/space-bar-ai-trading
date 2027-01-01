"""Opt-in public evidence for the private research workspace only.

Do not expose any address, retry policy or authentication input to callers.
Each venue is read on a separate worker. Reports never wait on network I/O.
"""
from copy import deepcopy
from http.client import HTTPException
import json
from math import isfinite
from threading import Lock, Thread
from time import monotonic
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from agents import analysis_bls, analysis_broad_dollar, analysis_chain, analysis_depth, analysis_perp, analysis_prints
from agents import analysis_fx, analysis_policy_rates, analysis_rates, analysis_treasury
from agents.analysis_peers import _ms
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
from agents.paper_room_http import http_wait
from agents.paper_room_observer import POLL_OFFSET, check_market_status
from agents.paper_room_timing import slot_ms


_FEEDS = {"macro": (analysis_rates, 65536), "treasury": (analysis_treasury, analysis_treasury.SIZE_LIMIT),
          "broad_dollar": (analysis_broad_dollar, analysis_broad_dollar.SIZE_LIMIT),
          "fx": (analysis_fx, analysis_fx.SIZE_LIMIT),
          "ecb_policy": (analysis_policy_rates, analysis_policy_rates.SIZE_LIMIT),
          "trades": (analysis_prints, 1048576), "onchain": (analysis_chain, analysis_chain.SIZE_LIMIT),
          "depth": (analysis_depth, 65536), "perp": (analysis_perp, 65536)}
_BLS = frozenset(analysis_bls.URLS)
_ECB = frozenset(("fx", "ecb_policy"))
_REUSABLE = _BLS | _ECB | {"broad_dollar"}
_BYBIT = frozenset(("trades", "depth", "perp"))
_TIMEOUT = 6
EARLY_START_MS = 2_000
EARLY_END_MS = (POLL_OFFSET - _TIMEOUT) * 1000


class _FixedURL(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _venue(key):
    if key in _ECB:
        return "ecb"
    return "bls" if key in _BLS else key


def _unique(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("DUPLICATE_FIELD")
    return result


def _number(s):
    n = float(s)
    if not isfinite(n):
        raise ValueError("INVALID_NUMBER")
    return n


def _fetch(key, *, at_ms=None, previous=False):
    if key in _BLS:
        url, limit, mime = analysis_bls.URLS[key], analysis_bls.SIZE_LIMIT, "text/html"
    else:
        module, limit = _FEEDS[key]
        if key == "treasury":
            url = module.previous_url(at_ms) if previous else module.url(at_ms)
        else:
            url = module.URL
        mime = {"treasury": "application/atom+xml,application/xml",
                "broad_dollar": "application/csv,text/csv",
                "fx": "application/xml,text/xml", "ecb_policy": "text/html"}.get(key, "application/json")
    request = Request(url, headers={"Accept": mime})
    with build_opener(_FixedURL()).open(request, timeout=_TIMEOUT) as response:
        if response.status != 200 or response.url != url:
            raise ValueError("SOURCE_RESPONSE_INVALID")
        if key in _REUSABLE or key == "onchain":
            if (len(response.headers.get_all("Content-Type", [])) != 1
                    or response.headers.get_content_type() not in mime.split(",")
                    or response.headers.get_content_charset("utf-8") != "utf-8"):
                raise ValueError("SOURCE_RESPONSE_INVALID")
        body = response.read(limit+1)
    if len(body) > limit:
        raise ValueError("SOURCE_TOO_LARGE")
    if key == "treasury" or key in _REUSABLE:
        return body
    return json.loads(body.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_number, parse_float=_number)


def accepted(key, receipt, close, cutoff, bar):
    """Reconcile the optional execution sample with the matching closed chart."""
    if key in _BLS:
        return analysis_bls.valid(key, receipt, close, cutoff)
    if not _FEEDS[key][0].valid(receipt, close, cutoff):
        return False
    return key != "trades" or analysis_prints.matches_bar(receipt, close, bar)


def chart_conflict(observations, venue="bybit"):
    """A missing observer is optional. An explicit chart disagreement is binding."""
    if type(observations) is not dict:
        return True
    primary = observations.get(venue, {})
    if type(primary) is not dict:
        return True
    if "chart_check" not in primary:
        return False
    check = primary["chart_check"]
    # Older comparisons recorded only MATCHED. If a count is present it
    # must be an integer zero. Even empty discrepancy fields contradict a
    # match because the observer only adds them for a DIFFERENT receipt.
    return (type(check) is not dict or check.get("status") != "MATCHED"
            or type(check.get("differences", 0)) is not int or check.get("differences", 0) != 0
            or "first_close_ms" in check or "fields" in check)


def ledger_report(report):
    """Withhold disputed Bybit inputs before the registered BTC frame is frozen.

    Keep the original report intact for independently checked evidence and
    diagnostics. The BTC frame still requires a positive, current match.
    """
    if chart_conflict(report.get("observations", {})):
        return dict(report, observations={})
    return report


def checked_peers(peers, observations):
    """The Bybit chart anchors every comparison. Only FLOW also uses OKX."""
    if type(peers) is not dict or chart_conflict(observations):
        return {}
    if "flow" in peers and chart_conflict(observations, "okx"):
        return {k: v for k, v in peers.items() if k != "flow"}
    return peers


class Sources:
    def __init__(self, clock, *, depth=False, perp=False, treasury=False, bls=False, onchain=False,
                 fx=False, ecb_policy=False, broad_dollar=False):
        self._keys = ("macro", "trades")
        if treasury:
            self._keys += ("treasury",)
        if depth:
            self._keys += ("depth",)
        if perp:
            self._keys += ("perp",)
        if bls:
            self._keys += ("cpi", "empsit")
        if onchain:
            self._keys += ("onchain",)
        if fx:
            self._keys += ("fx",)
        if ecb_policy:
            self._keys += ("ecb_policy",)
        if broad_dollar:
            self._keys += ("broad_dollar",)
        self.clock = clock
        self._lock = Lock()
        self._busy = set()
        self._blocked = False
        self._attempted = {}
        self._wait = {}
        self._status = {}
        self._latest = {}
        self._rate_gap = None
        self._treasury_history = None
        self._next_trades = None
        self._trade_gap = None

    def _bybit_wait(self):
        return max((self._wait.get(k, (0, None)) for k in _BYBIT), key=lambda pair: pair[0])

    @property
    def wait(self):
        """The chart and ETH/SOL readers share Bybit's admission deadline."""
        with self._lock:
            return self._bybit_wait()

    def _start(self, key, close, cutoff):
        if key == "macro":
            # Once a refresh starts, even a failed worker launch supersedes
            # the prior pair. A failed refresh must not resurrect old rates.
            self._latest.pop(key, None)
            self._rate_gap = None
        elif key in ("treasury", "onchain") or key in _REUSABLE:
            self._latest.pop(key, None)
            if key == "treasury":
                self._treasury_history = None
        self._attempted[key] = close
        self._busy.add(key)
        try:
            Thread(target=self._read, args=(key, close, cutoff),
                   name="research-"+key, daemon=True).start()
            return "COLLECTING"
        except (RuntimeError, OSError):
            self._busy.discard(key)
            self._status[key] = "FAILED"
            return "FAILED"

    def prime(self, now, *, blocked):
        """Keep one short-lived page before active trading displaces the last bar.

        This is a read only. Until the primary BTC close is verified, no
        trades are visible to a meeting. Leave the BTC observer its head start.
        """
        close, cutoff = slot_ms(now), _ms(now)
        with self._lock:
            self._blocked = blocked is not False
            if (not self._blocked and self._busy.isdisjoint(_BYBIT)
                    and EARLY_START_MS <= cutoff-close < EARLY_END_MS
                    and self._attempted.get("trades", 0) < close
                    and monotonic() >= self._bybit_wait()[0]):
                self._start("trades", close, cutoff)

    def _previous_curve(self, failed_url, close, before):
        """The current month's 404 stands regardless of this optional lookup."""
        try:
            start = _ms(self.clock())
            if (failed_url == analysis_treasury.url(before)
                    and before <= start < close + I - _TIMEOUT*1000):
                # previous_url rejects dates beyond the five-day window.
                raw = _fetch("treasury", at_ms=start, previous=True)
                received = _ms(self.clock())
                if start <= received < close + I:
                    return analysis_treasury.parse_previous(raw, received), 0, None
        except HTTPError as exc:
            with exc:
                reason = "HTTP_RATE_LIMITED" if exc.code == 429 else "HTTP_UNAVAILABLE"
                return None, http_wait(exc, self.clock), reason
        except (OSError, HTTPException, RuntimeError, ArithmeticError, TypeError, LookupError,
                AttributeError, ValueError):
            pass
        return None, 0, None

    def _read(self, key, close, start):
        status, receipt, delay, reason = "FAILED", None, 0, None
        gap, history = None, None
        provisional, trade_gap, missed_prime = None, None, False
        try:
            before = _ms(self.clock())
            early = start < close + EARLY_END_MS
            if not start <= before < close + (EARLY_END_MS if early else I - _TIMEOUT*1000):
                missed_prime = early and close + EARLY_END_MS <= before < close + I
                return
            with self._lock:
                if key in _BYBIT and (self._blocked or monotonic() < self._bybit_wait()[0]):
                    status = "RATE_LIMIT"
                    return
                prior = self._next_trades if key == "trades" else None
            raw = _fetch(key, at_ms=before) if key == "treasury" else _fetch(key)
            received = _ms(self.clock())
            if key in _BYBIT:
                check_market_status(raw, "bybit")
            if before <= received < close + I:
                if key == "trades":
                    # One validated page may straddle a boundary. Preserve the
                    # open side only for the next close, never combine pages.
                    receipt, provisional = analysis_prints.split_page(raw, received)
                    if receipt is None:
                        receipt = analysis_prints.confirm(prior, close, raw["time"], received)
                        if receipt is None:
                            # Only a fully validated page can explain a missing
                            # sample. Preserve the range of response rows, not
                            # trades, quantities or any per-execution fields.
                            page = raw["result"]["list"]
                            trade_gap = dict(source="BYBIT", symbol="BTCUSDT", status="NO_CLOSED_PRINTS",
                                             provider_ms=raw["time"], received_ms=received, page_count=len(page),
                                             first_ms=int(page[-1]["time"]) if page else None,
                                             last_ms=int(page[0]["time"]) if page else None)
                elif key == "onchain" or key in _ECB:
                    receipt = _FEEDS[key][0].parse(raw, received_ms=received, close_ms=close, asof_ms=received)
                elif key in _BLS:
                    receipt = analysis_bls.parse(key, raw, received_ms=received, close_ms=close, asof_ms=received)
                else:
                    receipt = _FEEDS[key][0].parse(raw, received)
                status = "READY" if receipt is not None else "EMPTY"
            else:
                status = "EXPIRED"
        except HTTPError as exc:
            with exc:
                delay = http_wait(exc, self.clock)
                reason = "HTTP_RATE_LIMITED" if exc.code == 429 else "HTTP_UNAVAILABLE"
                if exc.code == 429:
                    status = "RATE_LIMIT"
                elif key == "treasury" and exc.code == 404:
                    # A missing monthly resource is not a valid empty Atom feed.
                    # Keep only this fixed diagnostic, never the error body or URL.
                    status = "HTTP_404"
            if status == "HTTP_404":
                history, delay, reason = self._previous_curve(exc.geturl(), close, before)
        except (analysis_chain.ExpiredBlocks, analysis_fx.ExpiredRates, analysis_policy_rates.ExpiredRates,
                analysis_broad_dollar.ExpiredIndex):
            status = "EXPIRED"
        except analysis_rates.RateDateGap as exc:
            status, gap = "INVALID", exc.receipt
        except ValueError as exc:
            if str(exc) == "MARKET_RATE_LIMITED":
                delay, reason, status = I//1000, "MARKET_RATE_LIMITED", "RATE_LIMIT"
            else:
                status = "INVALID"
        except (OSError, HTTPException, RuntimeError, ArithmeticError, TypeError, LookupError, AttributeError):
            pass
        finally:
            with self._lock:
                if delay:
                    self._wait[_venue(key)] = monotonic() + delay, reason
                if missed_prime:
                    # The early worker missed its window before any network
                    # request. Permit the ordinary first read at POLL_OFFSET.
                    self._attempted.pop(key, None)
                elif key == "trades":
                    self._next_trades, self._trade_gap = provisional, trade_gap
                elif key == "macro":
                    self._rate_gap = gap
                elif key == "treasury":
                    # Never admit the historical receipt to _latest or a meeting.
                    self._treasury_history = history
                if receipt is not None:
                    self._latest[key] = receipt
                self._status[key] = status
                self._busy.discard(key)

    def poll(self, now, primary, *, blocked):
        """At most one page per Bybit or block feed per close. Refresh successful rate pairs hourly."""
        close, cutoff = slot_ms(now), _ms(now)
        rows, states = {}, {}
        try:
            bar = primary["bars"][-1]
        except (TypeError, IndexError, KeyError):
            bar = None
        with self._lock:
            self._blocked = blocked is not False
            # After a shared cooldown, give the least recently tried ECB
            # endpoint first access. Only configured readers can compete.
            keys = sorted(self._keys, key=lambda k: self._attempted.get(k, 0) if k in _ECB else 0)
            for key in keys:
                attempt = self._attempted.get(key, 0)
                if key == "macro" and attempt < close:
                    self._rate_gap = None
                old = self._latest.get(key)
                available = old.get("confirm_received_ms", old["received_ms"]) if old else None
                if close < attempt or (old and available > cutoff):
                    states[key] = "EXPIRED"
                    continue
                if key in self._busy:
                    states[key] = "COLLECTING"
                    continue
                if key == "treasury" and attempt == close and self._status.get(key) == "HTTP_404":
                    # A history request may have started a Treasury cooldown.
                    # Preserve the actual current-month result on this close.
                    states.update(treasury="FAILED", treasury_error="HTTP_404")
                    if analysis_treasury.valid_previous(self._treasury_history, close, cutoff):
                        states["treasury_history"] = deepcopy(self._treasury_history)
                    continue
                # ECB, FRED and BLS data each retain their own receipt
                # timestamp. Recheck both age and calendar before reuse.
                if key in _REUSABLE and old and accepted(key, old, close, cutoff, bar):
                    rows[key], states[key] = deepcopy(old), "READY"
                    continue
                venue = _venue(key)
                deadline, reason = self._bybit_wait() if key in _BYBIT else self._wait.get(venue, (0, None))
                # A sibling's cooldown gates new reads, not the outcome
                # of an ECB request already completed on this close.
                if (not old or available < close) and not (key in _ECB and attempt == close) and (
                        (key in _BYBIT and self._blocked) or monotonic() < deadline):
                    states[key] = "FAILED" if reason == "HTTP_UNAVAILABLE" and monotonic() < deadline else "RATE_LIMIT"
                    continue
                due = (key in _BYBIT or key in _REUSABLE or key == "onchain" or not old
                       or cutoff-old["received_ms"] >= 3600000)
                if key == "treasury" and old and not analysis_treasury.valid(old, close, cutoff):
                    due = True  # Refetch the new month's file after New York midnight.
                if (attempt < close and due and close + POLL_OFFSET*1000 <= cutoff < close + I - _TIMEOUT*1000):
                    # Preserve the short-lived trade sample first. A later
                    # poll can read the next feed once the venue is free.
                    if ((key in _BYBIT and not self._busy.isdisjoint(_BYBIT))
                            or (key in _BLS and not self._busy.isdisjoint(_BLS))
                            or (key in _ECB and not self._busy.isdisjoint(_ECB))):
                        states[key] = "WAITING"
                        continue
                    states[key] = self._start(key, close, cutoff)
                    continue
                if attempt == close and self._status.get(key) != "READY":
                    state = self._status[key]
                    if key == "trades" and state == "EMPTY":
                        if analysis_prints.valid_gap(self._trade_gap, close, cutoff):
                            states["trade_gap"] = deepcopy(self._trade_gap)
                        else:
                            state = "EXPIRED"
                    if key == "macro" and state == "INVALID" and self._rate_gap is not None:
                        if analysis_rates.valid_gap(self._rate_gap, close, cutoff):
                            states["rate_gap"] = deepcopy(self._rate_gap)
                        else:
                            state = "EXPIRED"
                    states[key] = state
                elif not old:
                    states[key] = "WAITING"
                elif key in _ECB or key == "broad_dollar" or key == "onchain" and analysis_chain.expired(old, cutoff):
                    states[key] = "EXPIRED"
                elif accepted(key, old, close, cutoff, bar):
                    rows[key] = deepcopy(old)
                    states[key] = "READY"
                else:
                    states[key] = "INVALID" if available >= close else "EXPIRED"
        if "confirm_received_ms" in rows.get("trades", {}):
            states["trades_origin"] = "PRE_CLOSE"
        return dict(sources=rows, source_coverage=dict(close_ms=close, collecting="COLLECTING" in states.values(),
                                                       **states))
