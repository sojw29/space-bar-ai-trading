from copy import deepcopy
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import INITIAL_EQUITY, LOOKBACK, POLICY, replay
from agents.paper_room_delayed import compare, historical
from agents.paper_room_outcomes import ControlOutcomes

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_advisors import history
else:
    from test_paper_room import candles
    from test_paper_room_advisors import history


def sample(rows, *, decision="LONG", gaps=(), missing=()):
    steps = replay(rows,trace=True)["timeline"]
    receipts = {}
    votes = {}
    for i in range(LOOKBACK-1,len(rows)):
        if i in gaps:
            continue
        close = datetime.fromtimestamp((rows[i]["timestamp_ms"]+INTERVAL_MS)/1000,timezone.utc)
        receipts[i] = close+timedelta(seconds=16), str(i)
        if i not in missing:
            choices = [{"agent":name, "decision":decision,
                        "reason":"DIRECTIONAL" if decision=="LONG" else "WEAK_MARGIN"}
                       for name in ("ATLAS","ORBIT","ECHO")]
            votes[i] = close+timedelta(seconds=60), {
                "decision":decision, "reason":"CONFIRMED" if decision=="LONG" else "NO_CONFIRMATION",
                "votes":choices}
    return (rows,steps,receipts),votes,close+timedelta(seconds=70)


def case(rows, mode="reviewed", cost="base", **options):
    return compare(*sample(rows,**options))["scenarios"][cost][mode]


class DelayedTests(unittest.TestCase):
    def test_historical_control_keeps_identical_test_range_and_is_not_field_evidence(self):
        rows = history(2040)
        result = historical(rows)
        self.assertEqual(result["mode"],"HYPOTHETICAL_TIMING")
        self.assertFalse(result["observed_forecasts"])
        self.assertFalse(result["live_trading_approved"])
        self.assertEqual(result["delayed"]["first_signal_ms"],rows[2016]["timestamp_ms"])
        self.assertEqual(result["delayed"]["bars"],24)
        self.assertEqual(result["immediate_rules"]["base"],replay(rows[-78:])["summary"])
        self.assertEqual(result["delayed"]["screen"],"BLOCKED")
        with self.assertRaises(ValueError):
            historical(rows[:2016])

    def test_first_possible_open_is_after_recording_and_uses_signal_volume(self):
        rows = candles(57)
        rows[55]["volume"] = 0
        original = case(rows[:55])
        intervening = case(rows[:56])
        self.assertEqual(intervening["pending"],original["pending"])
        self.assertIsNone(intervening["last_execution"])
        self.assertEqual(intervening["summary"]["open_quantity"],0)
        after = case(rows)
        event = after["last_execution"]
        self.assertEqual(event["signal_ms"],rows[54]["timestamp_ms"])
        self.assertLess(rows[55]["timestamp_ms"],event["evidence_ms"])
        self.assertLess(event["evidence_ms"],event["open_ms"])
        self.assertEqual(event["open_ms"],rows[56]["timestamp_ms"])
        self.assertEqual(event["status"],"FILLED")
        self.assertAlmostEqual(event["price"],rows[56]["open"]*1.0004)
        self.assertAlmostEqual(event["quantity"],INITIAL_EQUITY*POLICY["allocation"]/rows[54]["close"])
        self.assertEqual(after["summary"]["open_quantity"],event["quantity"])

    def test_realized_cash_costs_and_no_double_entry(self):
        rows=candles(70)
        entry=case(rows[:57])["last_execution"]
        before=case(rows[:-1])
        self.assertEqual(before["pending"]["reason"],"TIME_LIMIT")
        self.assertEqual(before["summary"]["closed_trades"],0)
        result=case(rows)
        exit_event=result["last_execution"]
        self.assertEqual(exit_event["open_ms"],rows[69]["timestamp_ms"])
        self.assertEqual(exit_event["side"],"SELL")
        self.assertEqual(result["summary"]["closed_trades"],1)
        self.assertAlmostEqual(result["summary"]["realized_pnl"],
            (exit_event["price"]*.99945-entry["price"]*1.00055)*entry["quantity"])
        self.assertLess(case(rows,cost="double_cost")["summary"]["return_pct"],result["summary"]["return_pct"])
        self.assertIsNone(result["pending"])

    def test_delayed_costs_apply_only_to_fills_and_reconcile_with_net_cash(self):
        for scenario in ("base","double_cost"):
            rows=candles(70)
            control=case(rows,mode="rules",cost=scenario,decision="WAIT")
            reviewed=case(rows,cost=scenario,decision="WAIT")
            self.assertEqual(reviewed["settlement"]["total"],0.)
            self.assertGreater(control["settlement"]["total"],0.)
            self.assertEqual(control["settlement"]["unrealized"],0.)
            self.assertAlmostEqual(control["settlement"]["realized"],control["summary"]["realized_pnl"])
            self.assertAlmostEqual(control["settlement"]["fees"],control["summary"]["total_fees"])

    def test_delayed_screen_rejects_inconsistent_engine_results(self):
        from agents.paper_room import _Book
        args=sample(candles(70))
        close_bar,summary=_Book.close_bar,_Book.summary
        def corrupt(book,*args):
            step=close_bar(book,*args)
            if step["execution"]:
                step["execution"]["realized_pnl"]+=1.
            return step
        def corrupt_summary(book):
            return {**summary(book),"realized_pnl":1000.}
        with patch.object(_Book,"close_bar",corrupt):
            with self.assertRaisesRegex(ValueError,"PAPER_REALIZED_MISMATCH"):
                compare(*args)
        with patch.object(_Book,"summary",corrupt_summary):
            with self.assertRaisesRegex(ValueError,"PAPER_SUMMARY_MISMATCH"):
                compare(*args)

    def test_veto_cannot_create_an_entry_and_never_changes_control(self):
        rows=candles(71)
        allowed=compare(*sample(rows))
        refused=compare(*sample(rows,decision="WAIT"))
        for key in ("base","double_cost"):
            a,b=allowed["scenarios"][key],refused["scenarios"][key]
            self.assertEqual(a["rules"],b["rules"])
            self.assertEqual(b["reviewed"]["model_vetoes"],1)
            self.assertEqual(b["reviewed"]["candidates"],1)
            self.assertEqual(b["reviewed"]["summary"]["open_quantity"],0)
            self.assertIsNone(b["reviewed"]["last_execution"])
            self.assertIn("LOW_SAMPLE",b["reviewed"]["failures"])
        rows[54]["volume"]=1000.
        self.assertIsNone(case(rows)["last_execution"])
        self.assertFalse(allowed["orders_enabled"])
        self.assertFalse(allowed["used_for_book"])
        self.assertEqual(allowed["screen"],"BLOCKED")

    def test_count_closed_control_positions_once_using_signal_votes(self):
        rows = candles(90)
        rows[57]["volume"] = rows[72]["volume"] = 2000.
        evidence, votes, now = sample(rows,decision="WAIT")
        votes[54][1]["votes"][1]["reason"] = "NEUTRAL_CLASS"
        result = compare(evidence,votes,now)
        for pair in result["scenarios"].values():
            stats = pair["control_outcomes"]
            vetoed = stats["vetoed"]
            self.assertEqual(pair["reviewed"]["model_vetoes"],3)
            self.assertEqual(vetoed["closed"],2)
            self.assertEqual(vetoed["wins"],2)
            self.assertEqual(vetoed["losing_pnl"],0.)
            self.assertEqual(vetoed["winning_pnl"],pair["rules"]["summary"]["realized_pnl"])
            self.assertEqual(stats["veto_reasons"]["NO_CONFIRMATION"],vetoed)
            self.assertEqual(stats["veto_votes"]["ORBIT"]["WAIT"]["NEUTRAL_CLASS"]["wins"],1)
            self.assertEqual(stats["veto_votes"]["ECHO"]["WAIT"]["WEAK_MARGIN"],vetoed)
        votes[54] = sample(rows)[1][54]
        mixed = compare(evidence,votes,now)["scenarios"]["base"]["control_outcomes"]
        self.assertEqual(mixed["confirmed"]["wins"],1)
        self.assertEqual(mixed["vetoed"]["wins"],1)
        self.assertNotIn("NEUTRAL_CLASS",mixed["veto_votes"]["ORBIT"]["WAIT"])

    def test_rejected_exit_preserves_review_and_costs_on_realized_loss(self):
        rows = candles(61)
        rows[56].update(low=80.,close=80.,volume=0)
        rows[60].update(low=80.,open=80.)
        for n in (55,57,59,60,61):
            evidence,votes,now = sample(rows[:n])
            votes[54] = sample(rows[:n],decision="WAIT")[1][54]
            pair = compare(evidence,votes,now)["scenarios"]["base"]
            stats = pair["control_outcomes"]
            self.assertEqual(stats["confirmed"]["closed"],0)
            if n < 61:
                self.assertEqual(stats["vetoed"]["closed"],0)
                self.assertFalse(stats["veto_votes"])
            else:
                self.assertEqual(stats["vetoed"]["losses"],1)
                self.assertEqual(stats["vetoed"]["losing_pnl"],pair["rules"]["summary"]["realized_pnl"])
        rows[56].update(open=400.,high=400.)
        pair = compare(*sample(rows,decision="WAIT"))["scenarios"]["base"]
        self.assertEqual(pair["rules"]["summary"]["rejections"],1)
        self.assertEqual(pair["control_outcomes"]["vetoed"]["closed"],0)

    def test_missing_prices_from_signal_to_exit_are_isolated(self):
        for gap in (55,56,57,68,69,70):
            pair = compare(*sample(candles(71),decision="WAIT",gaps=(gap,)))["scenarios"]["base"]
            stats = pair["control_outcomes"]
            self.assertEqual(stats["gap"]["closed"],int(gap<=69))
            self.assertEqual(stats["vetoed"]["closed"],int(gap>69))
            if gap <= 69:
                self.assertEqual(stats["gap"]["realized_pnl"],pair["rules"]["summary"]["realized_pnl"])
                self.assertFalse(stats["veto_reasons"])
                self.assertFalse(stats["veto_votes"])

    def test_control_outcome_mismatch_blocks_the_comparison(self):
        with patch.object(ControlOutcomes,"fill"):
            for n in (57,70):
                with self.assertRaisesRegex(ValueError,"CONTROL_OUTCOMES_MISMATCH"):
                    compare(*sample(candles(n)))

    def test_missing_journal_entry_cannot_open_but_does_not_block_exit(self):
        rows=candles(71)
        report=compare(*sample(rows,missing=range(57,70)))
        self.assertEqual(report["missing_records"],13)
        self.assertEqual(report["scenarios"]["base"]["reviewed"]["summary"]["closed_trades"],1)
        self.assertEqual(report["screen"],"BLOCKED")
        rows[54]["volume"]=1000.
        rows[55]["volume"]=2000.
        for name in ("rules","reviewed"):
            book=case(rows,mode=name,missing=(55,))
            self.assertIsNone(book["last_execution"])
            self.assertEqual(book["unrecorded_candidates"],1)

    def test_capacity_rejected_exit_stays_pending_across_recovery(self):
        rows=candles(61)
        rows[56].update(low=80.,close=80.,volume=0)
        original=case(rows[:57])
        self.assertEqual(original["guard"],"DAILY_STOP")
        self.assertEqual(original["pending"]["reason"],"DAILY_STOP")
        failed=case(rows[:59])
        self.assertEqual(failed["last_execution"]["status"],"CAPACITY_REJECTED")
        self.assertEqual(failed["pending"]["side"],"SELL")
        self.assertEqual(failed["pending"]["open_ms"],rows[60]["timestamp_ms"])
        completed=case(rows,missing=(56,58))
        self.assertEqual(completed["summary"]["closed_trades"],1)
        self.assertEqual(completed["summary"]["rejections"],1)
        self.assertIn("REJECTED_FILL",completed["failures"])
        self.assertEqual(completed["guard"],"DAILY_STOP")

    def test_drawdown_stop_and_oversized_fill(self):
        rows=candles(62)
        rows[56].update(low=10.,close=10.)
        result=case(rows)
        self.assertEqual(result["guard"],"DRAWDOWN_HALT")
        self.assertEqual(result["summary"]["closed_trades"],1)
        self.assertIn("RISK_HALT",result["failures"])
        rows=candles(57)
        rows[56].update(high=400.,open=400.)
        blocked=case(rows)
        self.assertEqual(blocked["last_execution"]["status"],"EXPOSURE_REJECTED")
        self.assertEqual(blocked["summary"]["open_quantity"],0)

    def test_gap_prices_are_explicit_and_never_trigger_a_backdated_action(self):
        rows=candles(60)
        result=compare(*sample(rows,gaps=(56,)))
        self.assertEqual(result["market_gaps"],1)
        self.assertEqual(result["screen"],"BLOCKED")
        book=result["scenarios"]["base"]["reviewed"]
        self.assertEqual(book["reconstructed_attempts"],1)
        self.assertTrue(case(rows[:57],gaps=(56,))["last_execution"]["backfilled"])
        self.assertEqual(book["last_execution"]["reason"],"OBSERVATION_GAP")
        self.assertEqual(book["last_execution"]["signal_ms"],rows[57]["timestamp_ms"])
        self.assertEqual(book["last_execution"]["open_ms"],rows[59]["timestamp_ms"])
        self.assertEqual(book["summary"]["open_quantity"],0)

    def test_no_late_or_unobserved_vote_and_no_mutation_of_verified_inputs(self):
        evidence,votes,now=sample(candles(60))
        original=deepcopy((evidence,votes))
        compare(evidence,votes,now)
        self.assertEqual(original,(evidence,votes))
        votes[54]=(votes[54][0]+timedelta(seconds=240),votes[54][1])
        with self.assertRaisesRegex(ValueError,"INVALID_DELAYED_EVIDENCE"):
            compare(evidence,votes,now)
        del evidence[2][54]
        with self.assertRaisesRegex(ValueError,"INVALID_DELAYED_INPUT"):
            compare(evidence,votes,now)
