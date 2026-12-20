"""Register fixed paper research windows, capture public prices, then score offline."""
import argparse
from datetime import date, datetime, time, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from urllib.parse import urlencode
from urllib.request import Request

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, validate_candles
from agents.ohlcv_indicators_v225 import API, PROVIDERS, completed_bars, urlopen
from agents.paper_room import INITIAL_EQUITY, LOOKBACK, POLICY
from agents.paper_room_advisors import TRAIN_BARS
from agents.paper_room_research import FOLDS, MIN_TRADES, _failures
from agents.paper_room_walkforward import study

BARS = TRAIN_BARS * (1 + FOLDS)
PAGE = 896  # Nine equal requests, all within the venue and V225 size bounds.
PAGE_BYTES = 262144
MIN_TOTAL = 100
SCENARIOS = ("base", "double_cost")
SAFETY = {"paper_only": True, "orders_enabled": False, "live_trading_approved": False,
          "strategy_approved": False, "independent_oos_verified": False, "validated_edge": False}
# Include signal logic, fills, ledger, numerical helpers, models and scoring code.
MODULES = (
    "paper_room_trial", "paper_room_walkforward", "paper_room_research",
    "paper_room_attribution", "paper_room_advisors", "paper_room", "multi_agent_v26",
    "offline_paper_execution_v145", "offline_position_ledger_v147",
    "offline_performance_tracker_v148", "offline_trade_session_v149",
    "historical_ohlcv_quality_v244", "ohlcv_indicators_v225", "market_source_provenance",
    "market_regime_v107", "ema_holdout_pipeline_v104", "chronological_holdout_v102",
    "holdout_comparison_v103", "holdout_evidence_adapter_v193", "backtest_evidence_gate_v192",
)


def _now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def _json(value):
    return (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def _write_new(path, value):
    """Expose only complete files, without overwriting an earlier experiment."""
    raw = _json(value)
    with tempfile.TemporaryDirectory(dir=path.parent) as staging:
        temp = Path(staging)/"artifact"
        with temp.open("xb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temp, path)
    return sha256(raw).hexdigest()


def _read(path, expected, limit):
    with path.open("rb") as stream:
        raw = stream.read(limit+1)
    if len(raw) > limit or sha256(raw).hexdigest() != expected:
        raise ValueError("ARTIFACT_DIGEST_MISMATCH")
    value = json.loads(raw)
    if not isinstance(value, dict) or raw != _json(value):
        raise ValueError("INVALID_ARTIFACT")
    return value


def _plan(first_test, registered_ms):
    if type(registered_ms) is not int or registered_ms <= 0:
        raise ValueError("INVALID_REGISTRATION_TIME")
    start = datetime.combine(date.fromisoformat(first_test), time.min, timezone.utc)
    test_ms = int(start.timestamp()*1000)
    train_ms = test_ms - TRAIN_BARS * INTERVAL_MS
    end_ms = train_ms + BARS * INTERVAL_MS
    if train_ms <= 0 or test_ms <= registered_ms < end_ms:
        raise ValueError("PARTIAL_TEST_WINDOW")
    return {
        "version": "PAPER_TRIAL_1", "registered_ms": registered_ms,
        "timing": "FUTURE_TEST_WINDOW" if test_ms > registered_ms else "HISTORICAL",
        "test_start_utc": start.date().isoformat(), "training_start_ms": train_ms,
        "test_start_ms": test_ms, "end_exclusive_ms": end_ms,
        "source": PROVIDERS["bybit"], "symbol": "BTCUSDT", "interval_ms": INTERVAL_MS,
        "training_bars": TRAIN_BARS, "folds": FOLDS, "test_bars_per_fold": TRAIN_BARS,
        "lookback": LOOKBACK, "initial_equity": INITIAL_EQUITY, "policy": dict(POLICY),
        "scenarios": list(SCENARIOS), "minimum_trades_per_fold": MIN_TRADES,
        "minimum_total_per_scenario": MIN_TOTAL, "candidate": "reviewed",
        "require_positive_excess_over_passive_each_fold": True,
        "require_improvement_over_rules_each_fold": True,
        "require_each_model_beats_frequency_brier_each_fold": True,
        "source_sha256": {name: sha256(Path(__file__).with_name(name+".py").read_bytes()).hexdigest()
                          for name in MODULES}, **SAFETY,
    }


def register(path, first_test):
    return _write_new(path, _plan(first_test, _now_ms()))


def _verified(path, digest):
    plan = _read(path, digest, 32768)
    expected = _plan(plan["test_start_utc"], plan["registered_ms"])
    if _json(plan) != _json(expected):
        raise ValueError("TRIAL_PROTOCOL_CHANGED")
    if max(plan["registered_ms"], plan["end_exclusive_ms"]) > _now_ms():
        raise ValueError("TRIAL_NOT_FINISHED")
    return plan


def _fetch(start, end):
    query = urlencode({"category": "linear", "symbol": "BTCUSDT", "interval": "5",
                       "start": start, "end": end-1, "limit": PAGE})
    request = Request(API+query, headers={"User-Agent": "SPACE-BAR-Research/1.0"})
    with urlopen(request, timeout=15) as response:
        return response.read(PAGE_BYTES+1)


def _decode(raw, start, end, cutoff, received):
    if len(raw) > PAGE_BYTES:
        raise ValueError("OVERSIZED_TRIAL_PAGE")
    response = json.loads(raw)
    if (not isinstance(response, dict) or type(response.get("retCode")) is not int
            or type(response.get("time")) is not int or not cutoff <= response["time"] <= received + 60000
            or not isinstance(response.get("result"), dict)
            or not isinstance(response["result"].get("list"), list)
            or len(response["result"]["list"]) != PAGE):
        raise ValueError("INVALID_TRIAL_PAGE")
    # Historical completion is relative to the page's exclusive end. The
    # entire test window must already be closed on both local and venue clocks.
    rows = completed_bars("BTCUSDT", lambda _: response, provider="bybit", strict=True,
                          now=datetime.fromtimestamp(end/1000, timezone.utc))
    if len(rows) != PAGE or rows[0]["timestamp_ms"] != start or rows[-1]["timestamp_ms"] != end-INTERVAL_MS:
        raise ValueError("TRIAL_WINDOW_MISMATCH")
    return rows


def _pages(plan):
    for start in range(plan["training_start_ms"], plan["end_exclusive_ms"], PAGE*INTERVAL_MS):
        yield start, start+PAGE*INTERVAL_MS


def capture(path, digest, archive, *, fetch=_fetch):
    plan = _verified(path, digest)
    if archive.exists():
        raise FileExistsError(archive)
    pages = []
    for start, end in _pages(plan):
        raw = fetch(start, end)
        _decode(raw, start, end, plan["end_exclusive_ms"], _now_ms())
        pages.append(raw.decode("utf-8"))
    captured = _now_ms()
    if captured < max(plan["end_exclusive_ms"], plan["registered_ms"]):
        raise ValueError("TRIAL_CLOCK_ROLLBACK")
    return _write_new(archive, {"plan_sha256": digest, "captured_ms": captured, "pages": pages})


def _screens(report):
    # Preserve all walk-forward failures including missing forecasts and zero
    # activity. A profitable comparator cannot replace the preselected model.
    failed = {"rules": [], "reviewed": list(report["failures"])}
    for name, failures in failed.items():
        for scenario in SCENARIOS:
            total = 0
            for fold in report["folds"]:
                case = fold[scenario]
                total += case[name]["closed_trades"]
                reasons = _failures(case[name]) if name == "rules" else []
                excess = case[name+"_diagnostics"]["passive"]["excess_pct_points"]
                if excess is None or excess <= 0:
                    reasons.append("PASSIVE_NOT_BEATEN")
                if reasons:
                    failures.append({"fold": fold["index"], "scenario": scenario, "reasons": reasons})
            if total < MIN_TOTAL:
                failures.append({"fold": None, "scenario": scenario, "reasons": ["LOW_TOTAL_SAMPLE"]})
    return failed


def score(path, digest, archive, archive_digest):
    plan = _verified(path, digest)
    source = _read(archive, archive_digest, 8*1024*1024)
    if (source["plan_sha256"] != digest or type(source["captured_ms"]) is not int
            or not max(plan["end_exclusive_ms"], plan["registered_ms"]) <= source["captured_ms"] <= _now_ms()
            or not isinstance(source["pages"], list) or len(source["pages"]) != BARS//PAGE):
        raise ValueError("INVALID_TRIAL_CAPTURE")
    rows = []
    for (start, end), page in zip(_pages(plan), source["pages"], strict=True):
        rows.extend(_decode(page.encode(), start, end, plan["end_exclusive_ms"], source["captured_ms"]))
    validate_candles(rows, min_bars=BARS)
    if len(rows) != BARS:
        raise ValueError("TRIAL_WINDOW_MISMATCH")
    report = study(rows)
    failures = _screens(report)
    return {"version": "PAPER_TRIAL_RESULT_1", "plan_sha256": digest,
            "capture_sha256": archive_digest, "captured_ms": source["captured_ms"],
            "timing": plan["timing"], "source": plan["source"], "candidate": plan["candidate"],
            "screen": "BLOCKED" if failures[plan["candidate"]] else "REVIEW_REQUIRED",
            "failures": failures, "walk_forward": report, **SAFETY}


def main():
    parser = argparse.ArgumentParser(description="Fixed-window BTCUSDT paper experiment")
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("register", "capture", "score"):
        sub = actions.add_parser(name)
        sub.add_argument("plan", type=Path)
        if name == "register":
            sub.add_argument("first_test", help="First evaluation day YYYY-MM-DD UTC")
        else:
            sub.add_argument("plan_sha256")
            sub.add_argument("archive", type=Path)
            if name == "capture":
                sub.add_argument("--public", action="store_true", required=True)
            else:
                sub.add_argument("archive_sha256")
    args = parser.parse_args()
    if args.action == "register":
        print(register(args.plan, args.first_test))
    elif args.action == "capture":
        print(capture(args.plan, args.plan_sha256, args.archive))
    else:
        report = score(args.plan, args.plan_sha256, args.archive, args.archive_sha256)
        print(_json(report).decode(), end="")
        return 2 if report["screen"] == "BLOCKED" else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
