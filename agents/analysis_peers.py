"""Optional, read-only five-minute comparisons for HUNTER and FLOW.

One worker per public research workspace. It cannot poll BTC, update the
primary chart, issue orders, or make a request while reading a snapshot.
"""
from datetime import datetime, timezone
from http.client import HTTPException
from threading import Lock, Thread
from time import monotonic
from urllib.error import HTTPError

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I, validate_candles
from agents.ohlcv_indicators_v225 import completed_bars, fetch_public
from agents.paper_room_http import _retry_seconds
from agents.paper_room_observer import POLL_OFFSET, check_market_status
from agents.paper_room_timing import slot_ms


_SYMBOLS = ("ETHUSDT", "SOLUSDT")
_FIELDS = {"source", "symbol", "received_ms", "provider_ms", "bars"}
_INVALID = (ValueError, TypeError, LookupError, ArithmeticError, AttributeError, OSError, RecursionError)
_TRANSPORT = _INVALID + (HTTPException, RuntimeError)
_TIMEOUT_MS = 15_000  # V225 transport timeout. Leave the slot boundary to BTC.


def _ms(stamp):
    if stamp.utcoffset() is None:
        raise ValueError("NAIVE_PEER_TIME")
    return int(stamp.timestamp()*1000)


def valid(peer, source, symbol, close_ms, asof_ms):
    """Revalidate the exact compact evidence at its original meeting cutoff."""
    try:
        if (type(peer) is not dict or peer.keys() != _FIELDS
                or source != peer["source"] or symbol != peer["symbol"]
                or type(close_ms) is not int or type(asof_ms) is not int
                or type(peer["received_ms"]) is not int
                or not 0 < close_ms <= peer["received_ms"] <= asof_ms < close_ms + I):
            return False
        provider = peer["provider_ms"]
        if source == "BYBIT":
            if (symbol not in _SYMBOLS or type(provider) is not int
                    or not close_ms <= provider <= min(asof_ms, peer["received_ms"]+1000)):
                return False
        elif source != "OKX" or symbol != "BTCUSDT" or provider is not None:
            return False
        bars = peer["bars"]
        if type(bars) is not list or len(bars) != 21 or bars[-1]["timestamp_ms"] + I != close_ms:
            return False
        validate_candles(bars, now=datetime.fromtimestamp(close_ms//1000, timezone.utc), min_bars=21)
        return True
    except _INVALID:
        return False


def _chart(view, close, now):
    """Research.publish_market has already excluded amended BTC or reference bars."""
    checked = _ms(datetime.fromisoformat(view["checked"]))
    received = _ms(datetime.fromisoformat(view["observed_utc"])) if "observed_utc" in view else checked
    bars = view["bars"]
    if (type(view["close_ms"]) is not int or view["close_ms"] != close
            or not close <= received <= checked <= _ms(now)
            or len(bars) != 200 or bars[-1]["timestamp_ms"] + I != close):
        raise ValueError("UNALIGNED_PEER")
    validate_candles(bars, now=now, min_bars=200)
    return received


class Peers:
    def __init__(self, clock):
        self.clock = clock
        self._lock = Lock()
        self._latest = {}
        self._attempted = 0
        self._blocked = False
        self._wait = (0, None)
        self._worker = None

    @property
    def pending(self):
        with self._lock:
            return self._worker is not None and self._worker.is_alive()

    @property
    def wait(self):
        """Atomic (monotonic deadline, reason) for the shared Bybit admission check."""
        with self._lock:
            return self._wait

    def start(self, now, blocked):
        """At most one sequential ETH/SOL pass per slot. Never wait for I/O."""
        with self._lock:
            if blocked is not False:
                self._blocked = True
                return
            try:
                close, start = slot_ms(now), _ms(now)
            except _INVALID:
                return
            if (close <= self._attempted or monotonic() < self._wait[0]
                    or not close + POLL_OFFSET*1000 <= start < close+I-_TIMEOUT_MS
                    or (self._worker and self._worker.is_alive())):
                return
            self._blocked = False
            self._attempted = close
            try:
                self._worker = Thread(target=self._collect, args=(close, start),
                                      name="bybit-peers", daemon=True)
                self._worker.start()
            except (RuntimeError, OSError):
                self._worker = None

    def _defer(self, seconds, reason):
        with self._lock:
            self._wait = monotonic() + seconds, reason

    def _collect(self, close, last):
        for symbol in _SYMBOLS:
            try:
                before = _ms(self.clock())
                with self._lock:
                    if self._blocked or not last <= before < close + I - _TIMEOUT_MS:
                        return
                raw = fetch_public(symbol, "bybit")
                check_market_status(raw, "bybit")
                received = self.clock()
                last = _ms(received)
                if not before <= last < close + I:
                    return
            except HTTPError as exc:
                # Honor provider-wide waits for *both* symbols even across a
                # wall-clock jump. A 429 always costs at least one full slot.
                with exc:
                    hint = (exc.headers or {}).get("Retry-After")
                    delay = _retry_seconds(hint, datetime.fromtimestamp(before/1000, timezone.utc)) or 0
                    if exc.code == 429:
                        self._defer(max(delay, I//1000), "HTTP_RATE_LIMITED")
                    elif delay:
                        self._defer(delay, "HTTP_UNAVAILABLE")
                return
            except ValueError as exc:
                if str(exc) == "MARKET_RATE_LIMITED":
                    self._defer(I//1000, "MARKET_RATE_LIMITED")
                return
            except _TRANSPORT:
                return

            try:
                bars = completed_bars(symbol, lambda _: raw, provider="bybit", now=received, strict=True)[-200:]
                validate_candles(bars, now=received, min_bars=200)
                provider = raw["time"]
                if not close <= provider <= last+1000 or bars[-1]["timestamp_ms"]+I != close:
                    continue
                with self._lock:
                    old = self._latest.get(symbol)
                    if old:
                        prior = {b["timestamp_ms"]: b for b in old["bars"]}
                        if any(prior.get(b["timestamp_ms"], b) != b for b in bars):
                            continue
                    self._latest[symbol] = dict(source="BYBIT", symbol=symbol, received_ms=last,
                                                provider_ms=provider, bars=bars)
            except _INVALID:
                continue  # A malformed symbol must not enter the other symbol's calculation.

    def snapshot(self, now, primary, reference):
        """Select only matching, already received prices. Never copy meeting conclusions."""
        try:
            close, cutoff = slot_ms(now), _ms(now)
            _chart(primary, close, now)
        except _INVALID:
            return {}
        result, universe = {}, {}
        with self._lock:
            if close < self._attempted:
                return {}  # A clock rollback cannot revive an earlier receipt.
            available = self._latest.copy()
        for symbol, item in available.items():
            row = dict(item, bars=[b.copy() for b in item["bars"][-21:]])
            if valid(row, "BYBIT", symbol, close, cutoff):
                universe[symbol] = row
        if universe:
            result["universe"] = universe
        if reference is not None:
            try:
                received = _chart(reference, close, now)
                peer = dict(source="OKX", symbol="BTCUSDT", received_ms=received,
                            provider_ms=None, bars=[b.copy() for b in reference["bars"][-21:]])
                if valid(peer, "OKX", "BTCUSDT", close, cutoff):
                    result["flow"] = peer
            except _INVALID:
                pass
        return result
