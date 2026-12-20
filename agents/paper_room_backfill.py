"""Bounded same-venue recovery for a single explicitly requested public poll."""
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room_observer import encode
from agents.paper_room_seed import PAGE, _fetch, _page, _url

OVERLAP = 8
STRIDE = PAGE - OVERLAP
MAX_PAGES = 2


def missing_prefix(bars, provider, check_window, *, anchor_ms):
    """Walk back from the current response until the existing book overlaps.

    The caller still verifies every shared candle against the locked book
    before committing. No page alone can establish a new observation.
    """
    distance = (bars[0]["timestamp_ms"]-anchor_ms)//INTERVAL_MS
    if distance<=0:
        return []
    # Include the anchor and seven earlier candles in the oldest page.
    required = distance+OVERLAP-1
    pages = (required+STRIDE-1)//STRIDE
    if pages>MAX_PAGES:
        raise ValueError("NO_RECOVERY_OVERLAP")
    live_count = len(bars)
    for _ in range(pages):
        end = bars[OVERLAP-1]["timestamp_ms"]+INTERVAL_MS
        start = end-PAGE*INTERVAL_MS
        check_window()
        raw = _fetch(_url(provider,start,end))
        check_window()
        try:
            older = _page(raw,provider,start,end,end)
        except (ValueError, TypeError, OverflowError, RecursionError):
            raise ValueError("INVALID_RECOVERY_PAGE") from None
        if encode(older[-OVERLAP:])!=encode(bars[:OVERLAP]):
            raise ValueError("REVISED_CLOSED_CANDLE")
        bars = older[:-OVERLAP]+bars
    return bars[:-live_count]
