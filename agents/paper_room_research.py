"""Fixed-policy chronological diagnostics. Invoke with python -m agents.paper_room_research."""
import argparse
import hashlib
import json
from pathlib import Path

from agents.historical_ohlcv_quality_v244 import read_history, validate_candles
from agents.paper_room import INITIAL_EQUITY, LOOKBACK, POLICY, replay
from agents.paper_room_attribution import diagnostics, signal_regimes

FOLDS = 3
MIN_TRADES = 30


def _failures(summary):
    reasons = []
    if summary["closed_trades"] < MIN_TRADES:
        reasons.append("LOW_SAMPLE")
    if summary["realized_pnl"] <= 0 or summary["return_pct"] <= 0:
        reasons.append("NONPOSITIVE_RESULT")
    if summary["halted"]:
        reasons.append("RISK_HALT")
    if summary["open_quantity"]:
        reasons.append("OPEN_EXPOSURE")
    if summary["rejections"]:
        reasons.append("REJECTED_FILL")
    return reasons


def evaluate(rows):
    quality = validate_candles(rows)
    regimes = signal_regimes(rows)
    # Only the preceding 54 bars are shared for indicator warm-up. Each
    # evaluation starts with a clean book and ends without a fictitious fill.
    first = LOOKBACK - 1
    edges = [first + (len(rows)-first)*i//FOLDS for i in range(FOLDS+1)]
    folds = []
    failures = []
    for index, (start, stop) in enumerate(zip(edges, edges[1:]), 1):
        sample = rows[start-first:stop]
        fold = {"index": index, "start_ms": rows[start]["timestamp_ms"],
                "end_ms": rows[stop-1]["timestamp_ms"], "bars": stop-start}
        for scenario in ("base", "double_cost"):
            result = replay(sample, stress=scenario == "double_cost")
            summary = result["summary"]
            fold[scenario] = summary
            fold[scenario + "_diagnostics"] = diagnostics(sample, result, regimes)
            reasons = _failures(summary)
            if reasons:
                failures.append({"fold": index, "scenario": scenario, "reasons": reasons})
        folds.append(fold)
    continuous = replay(rows)
    reasons = _failures(continuous["summary"])
    if reasons:
        failures.append({"fold": None, "scenario": "continuous", "reasons": reasons})
    canonical = json.dumps(rows, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return {
        "version": "PAPER_ROOM_RESEARCH_1", "symbol_assumed": "BTCUSDT",
        "input_sha256": hashlib.sha256(canonical.encode()).hexdigest(),
        "quality": quality, "policy": dict(POLICY), "initial_equity": INITIAL_EQUITY,
        "folds": folds, "minimum_closed_trades_per_fold": MIN_TRADES,
        "screen": "BLOCKED" if failures else "REVIEW_REQUIRED", "failures": failures,
        "continuous_diagnostics": diagnostics(rows, continuous, regimes),
        "continuous": continuous, "independent_oos_verified": False,
        "validated_edge": False, "orders_enabled": False, "live_trading_approved": False,
        "paper_only": True, "model_inference_performed": False,
    }


def main():
    parser = argparse.ArgumentParser(description="Offline BTCUSDT paper diagnostics")
    parser.add_argument("history", type=Path, help="V244 five-minute CSV with timestamp_ms")
    args = parser.parse_args()
    report = evaluate(read_history(args.history))
    print(json.dumps(report, allow_nan=False, ensure_ascii=False, indent=2))
    return 2 if report["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
