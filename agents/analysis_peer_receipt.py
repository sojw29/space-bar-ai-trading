"""Validate compact peer snapshots in both the collector and isolated analysts.

No market client, observer, storage or scheduling code is needed for replay.
"""
from datetime import datetime, timezone

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I, validate_candles


SYMBOLS = ("ETHUSDT", "SOLUSDT")
_FIELDS = {"source", "symbol", "received_ms", "provider_ms", "bars"}
INVALID = (ValueError, TypeError, LookupError, ArithmeticError, AttributeError, OSError, RecursionError)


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
            if (symbol not in SYMBOLS or type(provider) is not int
                    or not close_ms <= provider <= min(asof_ms, peer["received_ms"]+1000)):
                return False
        elif source != "OKX" or symbol != "BTCUSDT" or provider is not None:
            return False
        bars = peer["bars"]
        if type(bars) is not list or len(bars) != 21 or bars[-1]["timestamp_ms"] + I != close_ms:
            return False
        validate_candles(bars, now=datetime.fromtimestamp(close_ms//1000, timezone.utc), min_bars=21)
        return True
    except INVALID:
        return False
