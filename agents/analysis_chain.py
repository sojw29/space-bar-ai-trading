"""BTC mainnet block aggregates reported by one public observer.

The six linked blocks describe the provider's view when fetched. They do
not prove settlement, identify a wallet or measure net capital movement.
"""
import re

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I


URL = "https://mempool.space/api/v1/blocks"
SIZE_LIMIT = 131_072
COUNT = 6
_FIELDS = {"source", "received_ms", "blocks"}
_BLOCK = {"height", "id", "previous", "timestamp_ms", "tx_count", "weight", "fees_sat", "output_sat"}
_ID = re.compile(r"[0-9a-f]{64}")
_HOUR = 3_600_000
_ERROR = "INVALID_BTC_BLOCKS"


class ExpiredBlocks(ValueError):
    """A structurally consistent snapshot outside the observation window."""


def _integer(n, low, high):
    return type(n) is int and low <= n <= high


def _block_id(value):
    return type(value) is str and value != "0"*64 and _ID.fullmatch(value) is not None


def _consistent(receipt, close_ms, asof_ms):
    if type(receipt) is not dict or receipt.keys() != _FIELDS or receipt["source"] != "MEMPOOL":
        return False
    received, blocks = receipt["received_ms"], receipt["blocks"]
    if (not all(_integer(t, 10**12, 10**13-1) for t in (close_ms, received, asof_ms))
            or close_ms % I or not close_ms <= received <= asof_ms < close_ms + I
            or type(blocks) is not list or len(blocks) != COUNT):
        return False
    seen = set()
    newer = None
    for block in blocks:
        if (type(block) is not dict or block.keys() != _BLOCK
                or not _block_id(block["id"]) or not _block_id(block["previous"])
                or not _integer(block["height"], 1, 2**31-1)
                or not _integer(block["tx_count"], 1, 20_000)
                # 80-byte header, count field and at least 60 stripped bytes per tx.
                or not _integer(block["weight"], 324 + 240*block["tx_count"], 4_000_000)
                or not _integer(block["fees_sat"], 0, 21_000_000*10**8)
                or not _integer(block["output_sat"], 0, 2**53-1)):
            return False
        # Miner clocks need not be monotone. Order by reported height and
        # parent IDs. Do not use a newer timestamp to excuse an old tip.
        stamp = block["timestamp_ms"]
        if not _integer(stamp, 10**12, received) or stamp % 1000:
            return False
        if newer and (newer["height"] != block["height"] + 1 or newer["previous"] != block["id"]):
            return False
        seen.add(block["id"])
        if block["previous"] in seen:
            return False
        newer = block
    # Browser recomputation also needs exact sums in satoshis.
    return len(seen) == COUNT and all(sum(b[key] for b in blocks) <= 2**53-1
                                      for key in ("fees_sat", "output_sat"))


def expired(receipt, asof_ms):
    """Called only for structurally consistent receipts."""
    blocks = receipt["blocks"]
    return (asof_ms-blocks[0]["timestamp_ms"] > 2*_HOUR
            or any(asof_ms-b["timestamp_ms"] > 24*_HOUR for b in blocks[1:]))


def valid(receipt, close_ms, asof_ms):
    """Recheck the projected values and links at the meeting's own cutoff."""
    return _consistent(receipt, close_ms, asof_ms) and not expired(receipt, asof_ms)


def parse(body, *, received_ms, close_ms, asof_ms):
    """Discard all unneeded fields, including miner text and endpoint-specific metadata."""
    if type(body) is not list or not COUNT <= len(body) <= 15:
        raise ValueError(_ERROR)
    blocks = []
    for raw in body[:COUNT]:
        if (type(raw) is not dict or raw.get("stale") is not False
                or not _integer(raw.get("timestamp"), 10**9, 10**10-1)
                or type(raw.get("extras")) is not dict):
            raise ValueError(_ERROR)
        extras = raw["extras"]
        blocks.append(dict(height=raw.get("height"), id=raw.get("id"), previous=raw.get("previousblockhash"),
                           timestamp_ms=raw["timestamp"]*1000, tx_count=raw.get("tx_count"), weight=raw.get("weight"),
                           fees_sat=extras.get("totalFees"), output_sat=extras.get("totalOutputAmt")))
    receipt = dict(source="MEMPOOL", received_ms=received_ms, blocks=blocks)
    if not _consistent(receipt, close_ms, asof_ms):
        raise ValueError(_ERROR)
    if expired(receipt, asof_ms):
        raise ExpiredBlocks("EXPIRED_BTC_BLOCKS")
    return receipt
