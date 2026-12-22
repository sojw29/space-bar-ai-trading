"""Compact, offline forecast diagnostics for the private analysis workspace."""
from math import fsum

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, validate_candles
from agents.paper_room_advisors import CLASSES, EXIT_OFFSET, FEATURES, TRAIN_BARS
from agents.paper_room_delayed import historical


def _pool(groups, name):
    """The seven offsets partition the sample. Weight by scored predictions, not grids."""
    samples = [g["agents"][name] for g in groups]
    n = sum(s["scored"] for s in samples)

    def mean(key):
        if not n:
            return None
        return fsum(s["scored"] * s[key] for s in samples if s["scored"]) / n

    return dict(scored=n, directional=sum(s["directional"] for s in samples),
                brier=mean("brier"), frequency_brier=mean("frequency_brier"))


def evaluate(rows, *, now):
    # A delayed forecast uses the opens at i+2 and i+8. Require a mature
    # observation at every offset, including the last one.
    pending = EXIT_OFFSET + 1
    validate_candles(rows, now=now, min_bars=TRAIN_BARS + pending + EXIT_OFFSET)
    run = historical(rows)
    timing = run["timing_sensitivity"]
    groups = timing["grids"]
    count = len(rows) - TRAIN_BARS - pending
    if (timing["stride_bars"] != EXIT_OFFSET or len(groups) != EXIT_OFFSET
            or any(g["offset_bars"] != i or g["windows"] != len(range(i, count, EXIT_OFFSET))
                   for i, g in enumerate(groups))):
        raise ValueError("INVALID_FORECAST_GRID")
    pooled = {name: _pool(groups, name) for name in FEATURES}
    for name, result in pooled.items():
        result["positive_grids"] = timing["sensitivity"][name]["positive_grids"]
    # Retain per-offset pairs for inspection. No account data, weights or raw bars.
    offsets = [
        dict(offset=g["offset_bars"], windows=g["windows"],
             agents={name: {key: g["agents"][name][key]
                            for key in ("scored", "brier", "frequency_brier")}
                     for name in FEATURES})
        for g in groups
    ]
    return dict(input_sha256=run["input_sha256"], bars=len(rows), daily_fits=run["daily_fits"],
                first_close_ms=rows[TRAIN_BARS]["timestamp_ms"] + INTERVAL_MS,
                last_close_ms=rows[-pending-1]["timestamp_ms"] + INTERVAL_MS,
                windows=count, pending=pending, agents=pooled, offsets=offsets,
                outcomes={k: sum(g["class_counts"][k] for g in groups) for k in CLASSES},
                historical_only=True, validated_edge=False, used_for_book=False, orders_enabled=False)
