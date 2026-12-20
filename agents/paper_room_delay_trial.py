"""Pre-register daily refits and delayed paper execution on a fixed trial capture."""
import argparse
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from agents import paper_room_trial as trial
from agents.offline_paper_execution_v145 import simulate_fill
from agents.offline_trade_session_v149 import OfflineTradeSession
from agents.paper_room import INITIAL_EQUITY, POLICY
from agents.paper_room_advisors import EXIT_OFFSET, FEATURES, TRAIN_BARS
from agents.paper_room_daily import DAY_BARS
from agents.paper_room_delayed import historical

EXTRA_MODULES = (
    "paper_room_delay_trial", "paper_room_daily", "paper_room_delayed",
    "paper_room_minutes", "paper_room_rule_evidence", "paper_room_checks",
    "paper_room_outcomes", "paper_room_scoring", "paper_room_audit",
)
MARGIN = 1e-12


def _protocol(parent, digest, registered):
    # The original register, capture and score paths remain independent.
    original = trial._plan(parent["test_start_utc"],parent["registered_ms"])
    if trial._json(parent)!=trial._json(original):
        raise ValueError("TRIAL_PROTOCOL_CHANGED")
    if type(registered) is not int or not parent["registered_ms"]<=registered<=trial._now_ms():
        raise ValueError("INVALID_DELAY_REGISTRATION")
    if parent["timing"]=="FUTURE_TEST_WINDOW" and registered>=parent["test_start_ms"]:
        raise ValueError("LATE_DELAY_REGISTRATION")
    return {"version":"PAPER_DELAY_TRIAL_1","plan_sha256":digest,"registered_ms":registered,
            "timing":parent["timing"],"candidate":"reviewed","refit_bars":DAY_BARS,
            "assumed_observation_seconds_after_close":15,"assumed_vote_seconds_after_close":60,
            "fill_offset_bars":2,"scenarios":list(trial.SCENARIOS),
            "require_original_screen":True,"require_continuous_and_weekly_screens":True,
            "minimum_weekly_trades":trial.MIN_TRADES,"minimum_total_trades":trial.MIN_TOTAL,
            "minimum_continuous_trades":trial.MIN_TOTAL,
            "require_positive_excess_over_delayed_passive":True,
            "require_all_traders_all_offsets":list(range(EXIT_OFFSET)),
            "minimum_brier_improvement_exclusive":MARGIN,
            "additional_source_sha256":{name:sha256(Path(__file__).with_name(name+".py").read_bytes()).hexdigest()
                                        for name in EXTRA_MODULES},**trial.SAFETY}


def register(plan, plan_digest, output):
    parent = trial._read(plan,plan_digest,32768)
    return trial._write_new(output,_protocol(parent,plan_digest,trial._now_ms()))


def _passive(bars, stress):
    """Schedule entry from the first close and sale from the third-last close."""
    quantity = INITIAL_EQUITY*POLICY["allocation"]/bars[0]["close"]
    costs = {k:POLICY[k]*(2 if stress else 1) for k in ("spread_bps","slippage_bps","fee_bps")}
    book = OfflineTradeSession(INITIAL_EQUITY)
    for side,signal,opening in (("BUY",bars[0],bars[2]),("SELL",bars[-3],bars[-1])):
        fill = simulate_fill(side=side,quantity=quantity,reference_price=opening["open"],
                             available_volume=signal["volume"],max_participation=POLICY["max_participation"],
                             **costs)
        if fill is None:
            return {"status":side+"_CAPACITY_REJECTED","return_pct":None}
        if side=="BUY" and fill.notional+fill.fee>INITIAL_EQUITY*POLICY["entry_cost_cap"]:
            return {"status":"EXPOSURE_REJECTED","return_pct":None}
        book.apply_fill(fill)
    return {"status":"SETTLED","return_pct":100*book.ledger.realized_pnl/INITIAL_EQUITY,
            "buy_ms":bars[2]["timestamp_ms"],"sell_ms":bars[-1]["timestamp_ms"]}


def _forecast_checks(replay, size):
    grids = replay["timing_sensitivity"]["grids"]
    if [g["offset_bars"] for g in grids]!=list(range(EXIT_OFFSET)):
        raise ValueError("INCOMPLETE_DELAY_GRIDS")
    checks = {}
    for name in FEATURES:
        gains = []
        for offset,grid in enumerate(grids):
            # At i, label from open i+2 to open i+8 inside this test period.
            expected = len(range(offset,size-EXIT_OFFSET-1,EXIT_OFFSET))
            stats = grid["agents"][name]
            if grid["windows"]!=expected:
                raise ValueError("DELAY_GRID_LENGTH_MISMATCH")
            gain = stats["frequency_minus_model"]
            gains.append(gain if stats["scored"]==expected and gain is not None and isfinite(gain) else None)
        checks[name] = {"gains_by_offset":gains,
                        "failed_offsets":[i for i,g in enumerate(gains) if g is None or g<=MARGIN]}
    return checks


def _period(rows, *, continuous):
    replay = historical(rows)
    delayed = replay["delayed"]
    bars = rows[TRAIN_BARS:]
    limits = replay["fit_limits"]
    if (len(bars)!=TRAIN_BARS*(trial.FOLDS if continuous else 1)
            or delayed["bars"]!=len(bars) or delayed["first_signal_ms"]!=bars[0]["timestamp_ms"]
            or [f["trained_through_ms"] for f in limits]!=[
                rows[i-1]["timestamp_ms"] for i in range(TRAIN_BARS,len(rows),DAY_BARS)]):
        raise ValueError("DELAY_WINDOW_MISMATCH")
    forecasts = _forecast_checks(replay,len(bars))
    failures = ["UNPROVEN_FORECAST"] if any(s["failed_offsets"] for s in forecasts.values()) else []
    if delayed["screen"]!="REVIEW_REQUIRED":
        failures.append("DELAYED_EXECUTION_BLOCKED")
    cases = {}
    for scenario in trial.SCENARIOS:
        case = delayed["scenarios"][scenario]
        rules, candidate = case["rules"]["summary"],case["reviewed"]["summary"]
        passive = _passive(bars,scenario=="double_cost")
        excess = None
        if (passive["status"]=="SETTLED" and not candidate["open_quantity"]
                and case["reviewed"]["pending"] is None):
            excess = candidate["return_pct"]-passive["return_pct"]
        if excess is None or not isfinite(excess) or excess<=0:
            failures.append(scenario+":PASSIVE_NOT_BEATEN")
        if continuous and candidate["closed_trades"]<trial.MIN_TOTAL:
            failures.append(scenario+":LOW_CONTINUOUS_SAMPLE")
        cases[scenario] = {"rules":rules,"reviewed":candidate,"passive":passive,
                           "excess_pct_points":excess,"reviewed_failures":case["reviewed"]["failures"],
                           "control_blockers":case["control_blockers"]}
    return {"test_first_ms":bars[0]["timestamp_ms"],"test_last_ms":bars[-1]["timestamp_ms"],
            "fit_digests":[f["training_sha256"] for f in limits],"forecasts":forecasts,
            "scenarios":cases,"failures":failures}


def _evaluate(rows, original):
    continuous = _period(rows,continuous=True)
    weeks = []
    for i in range(trial.FOLDS):
        weekly = _period(rows[i*TRAIN_BARS:(i+2)*TRAIN_BARS],continuous=False)
        fold = original["walk_forward"]["folds"][i]
        if (weekly["fit_digests"][0]!=fold["training_sha256"]
                or any(weekly[k]!=fold[k] for k in ("test_first_ms","test_last_ms"))):
            raise ValueError("UNPAIRED_DELAY_WEEK")
        weeks.append(weekly)
    if continuous["fit_digests"]!=[d for week in weeks for d in week["fit_digests"]]:
        raise ValueError("INCONSISTENT_DAILY_FITS")
    failures = []
    if original["screen"]!="REVIEW_REQUIRED":
        failures.append("ORIGINAL_TRIAL_BLOCKED")
    if original["timing"]!="FUTURE_TEST_WINDOW":
        failures.append("HISTORICAL_ONLY")
    for i,week in enumerate(weeks,1):
        if week["failures"]:
            failures.append(f"WEEK_{i}_BLOCKED")
    if continuous["failures"]:
        failures.append("CONTINUOUS_BLOCKED")
    for scenario in trial.SCENARIOS:
        total = sum(w["scenarios"][scenario]["reviewed"]["closed_trades"] for w in weeks)
        if total<trial.MIN_TOTAL:
            failures.append(scenario+":LOW_TOTAL_SAMPLE")
    return {"weeks":weeks,"continuous":continuous,"failures":failures,
            "screen":"BLOCKED" if failures else "REVIEW_REQUIRED"}


def score(plan, plan_digest, supplement, supplement_digest, archive, archive_digest):
    protocol = trial._read(supplement,supplement_digest,32768)
    parent = trial._read(plan,plan_digest,32768)
    expected = _protocol(parent,plan_digest,protocol["registered_ms"])
    if trial._json(protocol)!=trial._json(expected):
        raise ValueError("DELAY_PROTOCOL_CHANGED")
    # Only the parent can admit a completed capture. Verify the exact decoded
    # series again before it can reach a second simulation.
    original = trial.score(plan,plan_digest,archive,archive_digest)
    source = trial._read(archive,archive_digest,8*1024*1024)
    rows = []
    for (start,end),page in zip(trial._pages(parent),source["pages"],strict=True):
        rows.extend(trial._decode(page.encode(),start,end,parent["end_exclusive_ms"],source["captured_ms"]))
    digest = sha256(json.dumps(rows,sort_keys=True,allow_nan=False).encode()).hexdigest()
    if digest!=original["walk_forward"]["input_sha256"]:
        raise ValueError("UNPAIRED_DELAY_CAPTURE")
    return {"version":"PAPER_DELAY_RESULT_1","plan_sha256":plan_digest,"supplement_sha256":supplement_digest,
            "capture_sha256":archive_digest,"input_sha256":digest,"original_screen":original["screen"],
            "source":original["source"],"timing":original["timing"],"observed_forecasts":False,
            "unattended_approved":False,**_evaluate(rows,original),**trial.SAFETY}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command",required=True)
    for name in ("register","score"):
        sub = commands.add_parser(name)
        sub.add_argument("plan",type=Path)
        sub.add_argument("plan_sha256")
        sub.add_argument("supplement",type=Path)
        if name=="score":
            sub.add_argument("supplement_sha256")
            sub.add_argument("archive",type=Path)
            sub.add_argument("archive_sha256")
    args = parser.parse_args()
    try:
        if args.command=="register":
            print(register(args.plan,args.plan_sha256,args.supplement))
            return 0
        report = score(args.plan,args.plan_sha256,args.supplement,args.supplement_sha256,
                       args.archive,args.archive_sha256)
    except (ValueError,KeyError,TypeError,IndexError,OSError,ArithmeticError,RecursionError) as exc:
        parser.error(str(exc) if isinstance(exc,ValueError) and str(exc).isidentifier()
                     and str(exc).isupper() else "INVALID_DELAY_TRIAL")
    print(trial._json(report).decode(),end="")
    return 2 if report["screen"]=="BLOCKED" else 0


if __name__=="__main__":
    raise SystemExit(main())
