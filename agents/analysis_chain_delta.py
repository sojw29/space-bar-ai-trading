"""Compare two observer windows. A block leaving the window is not evidence of a chain reversal."""
from agents import analysis_chain
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


_ERROR = "INVALID_BTC_BLOCK_DELTA"


def _slot(receipt):
    received = receipt.get("received_ms") if type(receipt) is dict else None
    if type(received) is not int:
        raise ValueError(_ERROR)
    close = received // INTERVAL_MS * INTERVAL_MS
    if not analysis_chain.valid(receipt, close, received):
        raise ValueError(_ERROR)
    return close


def difference(previous, current):
    """Count newly observed blocks once, in two consecutive five-minute receipt slots.

    Each snapshot runs newest first. The receipt clocks identify the slots.
    Miner timestamps need not increase and cannot determine which blocks overlap.
    """
    if _slot(current) - _slot(previous) != INTERVAL_MS:
        raise ValueError(_ERROR)
    old, latest = previous["blocks"], current["blocks"]
    count = latest[0]["height"] - old[0]["height"]
    if not 0 <= count <= analysis_chain.COUNT:
        raise ValueError(_ERROR)
    common = analysis_chain.COUNT - count
    # Check every field at every shared height, even when the tip ID is identical.
    if latest[count:] != old[:common]:
        raise ValueError(_ERROR)
    new = latest[:count]
    if new:
        # A six-block advance has no overlap. Require the explicit parent link.
        # The old window also names the ID immediately below its oldest block.
        known_ids = {block["id"] for block in old}
        known_ids.add(old[-1]["previous"])
        if new[-1]["previous"] != old[0]["id"] or any(b["id"] in known_ids for b in new):
            raise ValueError(_ERROR)
    return dict(common=common, new=count, removed=len(old)-common,
                tx_count=sum(b["tx_count"] for b in new),
                fees_sat=sum(b["fees_sat"] for b in new),
                output_sat=sum(b["output_sat"] for b in new),
                first_height=new[-1]["height"] if new else None,
                last_height=new[0]["height"] if new else None)
