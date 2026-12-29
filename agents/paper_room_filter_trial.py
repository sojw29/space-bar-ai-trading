"""Pin, replay and restore an offline filter comparison on a paper-room capture."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from agents import paper_room_trial as trial
from agents.paper_room_filter_study import study


# This supplements the parent registration, never edits its candidate or its files.
EXTRA = ("paper_room_filter_trial", "paper_room_filter_study", "paper_room_minutes",
         "paper_room_daily", "paper_room_rule_evidence", "analysis_team_signals",
         "analysis_team", "analysis_team_roles", "analysis_risk_policy", "atlas", "tester")


def _protocol(parent, digest, registered):
    expected = trial._plan(parent["test_start_utc"], parent["registered_ms"])
    if trial._json(parent) != trial._json(expected):
        raise ValueError("TRIAL_PROTOCOL_CHANGED")
    if type(registered) is not int or not parent["registered_ms"] <= registered <= trial._now_ms():
        raise ValueError("INVALID_FILTER_REGISTRATION")
    if parent["timing"] == "FUTURE_TEST_WINDOW" and registered >= parent["training_start_ms"]:
        raise ValueError("LATE_FILTER_REGISTRATION")
    hashes = {name: sha256(Path(__file__).with_name(name+".py").read_bytes()).hexdigest()
              for name in EXTRA}
    return dict(version="PAPER_FILTER_TRIAL_1", registered_ms=registered, plan_sha256=digest,
                additional_source_sha256=hashes, timing=parent["timing"], baseline="V26_LONG",
                filters=["CHART_LONG", "HUNTER_POSITIVE_CANDIDATE", "ORBIT_LONG"],
                entry_offset=2, exit_offset=8, price="OPEN", volume_lag_bars=2,
                shared_opportunities=True, reserve_skipped_windows=True, reset_cash_per_pair=True,
                require_complete_pairs=True, require_positive_both_arms=True,
                require_improvement_each_fold=True, minimum_per_fold=trial.MIN_TRADES,
                minimum_total=trial.MIN_TOTAL, scenarios=list(trial.SCENARIOS),
                used_for_book=False, weights_changed=False, **trial.SAFETY)


def register(plan, digest, output):
    parent = trial._read(plan, digest, 32768)
    return trial._write_new(output, _protocol(parent, digest, trial._now_ms()))


def score(plan, plan_digest, protocol, protocol_digest, capture, capture_digest):
    """Compare on the identical series admitted by the pre-existing parent protocol."""
    saved = trial._read(protocol, protocol_digest, 32768)
    parent = trial._read(plan, plan_digest, 32768)
    if trial._json(saved) != trial._json(_protocol(parent, plan_digest, saved["registered_ms"])):
        raise ValueError("FILTER_PROTOCOL_CHANGED")
    # Parent enforces maturity, venue, shape, time, page count and exact file hashes.
    # Keep its different strategy and execution model out of the paired comparison.
    original = trial.score(plan, plan_digest, capture, capture_digest)
    source = trial._read(capture, capture_digest, 8*1024*1024)
    rows = []
    for (start, end), page in zip(trial._pages(parent), source["pages"], strict=True):
        rows.extend(trial._decode(page.encode(), start, end, parent["end_exclusive_ms"], source["captured_ms"]))
    actual = sha256(json.dumps(rows, sort_keys=True, allow_nan=False).encode()).hexdigest()
    if actual != original["walk_forward"]["input_sha256"]:
        raise ValueError("UNPAIRED_FILTER_CAPTURE")
    result = study(rows)
    return dict(version="PAPER_FILTER_RESULT_1", plan_sha256=plan_digest,
                protocol_sha256=protocol_digest, capture_sha256=capture_digest, input_sha256=actual,
                timing=saved["timing"], source=parent["source"], symbol=parent["symbol"],
                test_start_ms=parent["test_start_ms"], end_exclusive_ms=parent["end_exclusive_ms"],
                captured_ms=source["captured_ms"], parent_screen=original["screen"],
                screen=result["screen"], comparison=result, used_for_book=False, weights_changed=False,
                observed_forecasts=False, **trial.SAFETY)


def restore(backup, expected_digest, destination, *inputs):
    """Restore a prior research report only if the pinned calculation still reproduces it."""
    saved = trial._read(backup, expected_digest, 8*1024*1024)
    if destination.exists():
        raise FileExistsError(destination)
    rebuilt = score(*inputs)
    if trial._json(saved) != trial._json(rebuilt):
        raise ValueError("FILTER_REPLAY_MISMATCH")
    return trial._write_new(destination, rebuilt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("register", "score", "restore"):
        sub = commands.add_parser(name)
        sub.add_argument("plan", type=Path)
        sub.add_argument("plan_sha256")
        sub.add_argument("protocol", type=Path)
        if name != "register":
            sub.add_argument("protocol_sha256")
            sub.add_argument("capture", type=Path)
            sub.add_argument("capture_sha256")
            if name == "restore":
                sub.add_argument("backup", type=Path)
                sub.add_argument("backup_sha256")
            sub.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "register":
            print(register(args.plan, args.plan_sha256, args.protocol))
            return 0
        inputs = (args.plan, args.plan_sha256, args.protocol, args.protocol_sha256,
                  args.capture, args.capture_sha256)
        if args.command == "restore":
            print(restore(args.backup, args.backup_sha256, args.destination, *inputs))
            return 0
        if args.destination.exists():
            raise FileExistsError(args.destination)
        report = score(*inputs)
        digest = trial._write_new(args.destination, report)
        print(digest, report["timing"], report["screen"])
        return 2 if report["screen"] == "BLOCKED" else 0
    except (ValueError, OSError, LookupError, TypeError, ArithmeticError, RecursionError) as exc:
        parser.error(str(exc) if isinstance(exc, ValueError) and str(exc).isidentifier()
                     and str(exc).isupper() else "INVALID_FILTER_TRIAL")


if __name__ == "__main__":
    raise SystemExit(main())
