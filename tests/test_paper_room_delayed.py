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
    def test_overlap_distinguishes_support_opposition_and_final_confirmation(self):
        rows = candles(60)
        for i in (55,56,57,58):
            rows[i]["volume"] = 3000.
        evidence,votes,now = sample(rows,decision="WAIT")
        for i,n in ((54,3),(55,1),(56,2),(57,2),(59,2)):
            ballot = votes[i][1]
            for v in ballot["votes"][:n]:
                v.update(decision="LONG",reason="DIRECTIONAL")
            if i in (54,57):
                ballot.update(decision="LONG",reason="CONFIRMED")
            if i==56:
                ballot["votes"][2].update(decision="SHORT",reason="DIRECTIONAL")
                ballot["reason"] = "DISAGREEMENT"
        delayed = compare(evidence,dict(reversed(votes.items())),now)
        x = delayed["signal_overlap"]
        self.assertEqual(x["paired"],6)
        self.assertEqual(x["on_rule_long"],[1,1,2,1])
        self.assertEqual(x["outside_rule_long"],[0,0,1,0])
        self.assertEqual(x["agents_on_rule_long"]["ECHO"],{"LONG":1,"WAIT":3,"SHORT":1})
        self.assertEqual(x["confirmed"],2)
        self.assertEqual(x["panel_blocks"],{"DISAGREEMENT":1,"NO_CONFIRMATION":2})
        self.assertEqual(x["rule_blocks"],{"VOLUME_UNCONFIRMED":1})
        self.assertEqual(x["last_rule_long"]["signal_ms"],rows[58]["timestamp_ms"])
        self.assertEqual(x["last_outside_majority"]["signal_ms"],rows[59]["timestamp_ms"])
        self.assertEqual(x["last_outside_majority"]["rule_votes"]["ORBIT"],"WAIT")
        for pair in delayed["scenarios"].values():
            self.assertEqual(pair["reviewed"]["candidates"],1)
        votes[58][1]["votes"][0]["decision"] = "SHORT"
        self.assertEqual(x["last_rule_long"]["panel"]["votes"][0]["decision"],"WAIT")

    def test_overlap_excludes_missing_forecasts_even_when_rule_would_buy(self):
        rows = candles(59)
        rows[55]["volume"] = rows[56]["volume"] = 3000.
        evidence,votes,now = sample(rows,gaps=(55,),missing=(56,58),decision="WAIT")
        delayed = compare(evidence,votes,now)
        self.assertEqual((delayed["market_gaps"],delayed["missing_records"],delayed["awaiting_record"]),(1,1,1))
        x = delayed["signal_overlap"]
        self.assertEqual(x["paired"],2)
        self.assertEqual(x["on_rule_long"],[1,0,0,0])
        self.assertEqual(x["outside_rule_long"],[1,0,0,0])
        self.assertIsNone(x["last_outside_majority"])
        self.assertEqual(x["last_rule_long"]["signal_ms"],rows[54]["timestamp_ms"])

    def test_two_long_votes_cannot_override_a_bearish_or_risk_verdict(self):
        rows = candles(56)
        # A large fall rolls out of the 20-return risk window at bar 55.
        for i,row in enumerate(rows):
            price = 120.-.12*i-(15 if i>=35 else 0)
            row.update(open=price+.04,close=price,high=price+.05,low=price-.05)
        evidence,votes,now = sample(rows)
        for i,reason in ((54,"RISK_VETO"),(55,"NO_CONFIRMATION")):
            votes[i][1].update(decision="WAIT",reason=reason)
        delayed = compare(evidence,votes,now)
        x = delayed["signal_overlap"]
        self.assertEqual(x["outside_rule_long"],[0,0,0,2])
        self.assertEqual(x["rule_blocks"],{"VOLATILITY_VETO":1,"LONG_ONLY":1})
        self.assertEqual(x["last_outside_majority"]["verdict"],"SHORT")
        self.assertIsNone(x["last_rule_long"])
        self.assertEqual(delayed["scenarios"]["base"]["reviewed"]["candidates"],0)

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

    def test_closed_attribution_uses_raw_prices_and_both_legs(self):
        rows = candles(70)
        for scenario,scale in (("base",1),("double_cost",2)):
            for name in ("rules","reviewed"):
                run = case(rows,name,scenario)
                result = run["closed_attribution"]
                self.assertEqual((result["closed"],result["with_gaps"]),(1,0))
                trade = result["latest"]
                parts = trade["parts"]
                self.assertEqual(parts,result["totals"])
                q = INITIAL_EQUITY*POLICY["allocation"]/rows[54]["close"]
                self.assertEqual(trade["quantity"],q)
                self.assertEqual(trade["entry_signal_ms"],rows[54]["timestamp_ms"])
                self.assertEqual(trade["first_exit_signal_ms"],rows[67]["timestamp_ms"])
                self.assertEqual(trade["exit_open_ms"],rows[69]["timestamp_ms"])
                self.assertEqual(parts["retry_move"],0.)
                self.assertAlmostEqual(parts["signal_move"],q*(rows[67]["close"]-rows[54]["close"]))
                self.assertAlmostEqual(parts["entry_wait"],q*(rows[54]["close"]-rows[56]["open"]))
                self.assertAlmostEqual(parts["exit_wait"],q*(rows[69]["open"]-rows[67]["close"]))
                gross = q*(rows[69]["open"]+rows[56]["open"])
                self.assertAlmostEqual(parts["spread"],gross*.0001*scale)
                self.assertAlmostEqual(parts["slippage"],gross*.0003*scale)
                self.assertAlmostEqual(parts["fees"],run["summary"]["total_fees"])
                self.assertAlmostEqual(parts["net_pnl"],run["summary"]["realized_pnl"])

    def test_mark_open_entry_uses_signal_votes_and_only_filled_costs(self):
        rows = candles(63)
        rows[56].update(open=106.4,low=106.4)
        evidence,votes,now = sample(rows,decision="WAIT")
        votes[54] = sample(rows)[1][54]
        cases = compare(evidence,votes,now)["scenarios"]
        for scenario,scale in (("base",1),("double_cost",2)):
            pair = cases[scenario]
            for name in ("rules","reviewed"):
                p = pair["open_positions"][name]
                self.assertEqual(p["decision"],"LONG")
                self.assertEqual(p["votes"],votes[54][1]["votes"])
                self.assertEqual(p["evidence_ms"],int(votes[54][0].timestamp()*1000))
                self.assertEqual(p["entry_signal_ms"],rows[54]["timestamp_ms"])
                self.assertEqual(p["entry_open_ms"],rows[56]["timestamp_ms"])
                self.assertEqual(p["mark_bar_ms"],rows[-1]["timestamp_ms"])
                self.assertFalse(p["gap"])
                q = pair[name]["summary"]["open_quantity"]
                parts = p["parts"]
                self.assertAlmostEqual(parts["entry_wait"],q*(rows[54]["close"]-106.4))
                self.assertAlmostEqual(parts["signal_move"],q*(rows[-1]["close"]-rows[54]["close"]))
                self.assertAlmostEqual(parts["spread"],q*106.4*.0001*scale)
                self.assertAlmostEqual(parts["slippage"],q*106.4*.0003*scale)
                fill = 106.4*(1+.0004*scale)
                self.assertAlmostEqual(parts["fees"],fill*q*.00055*scale)
                self.assertAlmostEqual(parts["net_pnl"],q*(rows[-1]["close"]-fill*(1+.00055*scale)))
                self.assertAlmostEqual(parts["net_pnl"],pair[name]["settlement"]["unrealized"])
        votes[54][1]["votes"][0]["reason"] = "changed"
        self.assertEqual(cases["base"]["open_positions"]["rules"]["votes"][0]["reason"],"DIRECTIONAL")

    def test_open_review_is_separate_from_control_and_excludes_pending_or_rejected_buys(self):
        rows = candles(57)
        def pair(data,**kw):
            return compare(*sample(data,**kw))["scenarios"]["base"]
        empty = {"rules":None,"reviewed":None}
        self.assertEqual(pair(rows[:-1])["open_positions"],empty)
        refused = pair(rows,decision="WAIT")
        self.assertEqual(refused["rules"],pair(rows)["rules"])
        self.assertIsNone(refused["open_positions"]["reviewed"])
        self.assertEqual(refused["open_positions"]["rules"]["decision"],"WAIT")
        self.assertTrue(pair(rows,gaps=(55,))["open_positions"]["rules"]["gap"])
        rows[56].update(open=400.,high=400.)
        self.assertEqual(pair(rows)["open_positions"],empty)

    def test_open_result_must_reconcile_even_when_book_is_flat(self):
        from agents.paper_room_checks import Settlement
        original = Settlement.costs
        def altered(ledger):
            costs = original(ledger)
            costs["unrealized"] += 1.
            return costs
        with patch.object(Settlement,"costs",altered):
            for count in (57,70):
                with self.assertRaisesRegex(ValueError,"DELAYED_ATTRIBUTION_MISMATCH"):
                    case(candles(count))

    def test_exit_rejections_keep_first_signal_and_never_book_a_fee(self):
        rows = candles(63)
        rows[56].update(low=80.,close=80.,volume=0.)
        rows[58].update(open=82.,low=82.,volume=0.)
        rows[62].update(open=79.,low=79.)
        before = case(rows[:-1])
        self.assertEqual(before["summary"]["rejections"],2)
        self.assertIsNone(before["closed_attribution"]["latest"])
        self.assertEqual(before["closed_attribution"]["totals"]["fees"],0.)
        position = compare(*sample(rows[:-1]))["scenarios"]["base"]["open_positions"]["rules"]
        self.assertEqual(position["exit_rejections"],2)
        self.assertEqual(position["parts"]["fees"],before["settlement"]["fees"])
        self.assertEqual(position["entry_signal_ms"],rows[54]["timestamp_ms"])
        self.assertIsNone(compare(*sample(rows))["scenarios"]["base"]["open_positions"]["rules"])
        run = case(rows)
        trade = run["closed_attribution"]["latest"]
        self.assertEqual(trade["exit_rejections"],2)
        self.assertEqual(trade["first_exit_signal_ms"],rows[56]["timestamp_ms"])
        self.assertEqual(trade["first_exit_open"],82.)
        self.assertEqual(trade["exit_open"],79.)
        self.assertAlmostEqual(trade["parts"]["exit_wait"],2*trade["quantity"])
        self.assertAlmostEqual(trade["parts"]["retry_move"],-3*trade["quantity"])
        self.assertEqual(trade["parts"]["fees"],run["settlement"]["fees"])

    def test_new_entry_does_not_rewrite_closed_results(self):
        rows = candles(90)
        rows[72]["volume"] = 2000.
        first = case(rows[:70])["closed_attribution"]
        open_run = case(rows[:75])
        self.assertNotEqual(open_run["summary"]["open_quantity"],first["latest"]["quantity"])
        self.assertGreater(open_run["settlement"]["fees"],first["totals"]["fees"])
        self.assertEqual(open_run["closed_attribution"],first)
        final = case(rows)["closed_attribution"]
        self.assertEqual(final["closed"],2)
        for key,value in final["totals"].items():
            self.assertAlmostEqual(value,first["totals"][key]+final["latest"]["parts"][key])

    def test_closed_reviews_follow_signal_votes_across_later_trades_and_chart_expiry(self):
        rows = candles(149)
        rows[72]["volume"] = 2000.
        def review(n):
            evidence,votes,now = sample(rows[:n])
            votes[54] = sample(rows[:n],decision="WAIT")[1][54]
            return compare(evidence,votes,now)["scenarios"]["base"]
        def results(n):
            return review(n)["closed_reviews"]["rules"]
        self.assertEqual(results(69),[])
        first, = results(70)
        self.assertEqual(first["entry"]["decision"],"WAIT")
        self.assertEqual([v["reason"] for v in first["entry"]["votes"]],["WEAK_MARGIN"]*3)
        self.assertEqual(first["first_reason"],"TIME_LIMIT")
        self.assertIsNone(first["threshold_close"])
        self.assertEqual(results(75),[first])
        pair = review(88)
        second,prior = pair["closed_reviews"]["rules"]
        self.assertEqual(prior,first)
        self.assertEqual(second["entry"]["decision"],"LONG")
        self.assertEqual(second["number"],2)
        self.assertEqual(second["trade"],pair["rules"]["closed_attribution"]["latest"])
        reviewed, = pair["closed_reviews"]["reviewed"]
        self.assertEqual(reviewed["number"],1)
        self.assertEqual(reviewed["entry"],second["entry"])
        self.assertEqual(results(117),[second,first])
        self.assertEqual(results(118),[second])
        self.assertEqual(results(149),[second])

    def test_closed_review_preserves_first_stop_and_separate_recovery_exit(self):
        rows = candles(64)
        rows[56].update(low=103.,close=103.,volume=0.)
        evidence,votes,now = sample(rows,gaps=(58,))
        result = compare(evidence,votes,now)
        for cost,k in (("base",1),("double_cost",2)):
            for name in ("rules","reviewed"):
                review, = result["scenarios"][cost]["closed_reviews"][name]
                self.assertEqual(review["first_reason"],"STOP")
                self.assertEqual(review["final_reason"],"OBSERVATION_GAP")
                self.assertTrue(review["trade"]["gap"])
                self.assertEqual(review["trade"]["exit_rejections"],1)
                self.assertEqual(review["trade"]["first_exit_signal_ms"],rows[56]["timestamp_ms"])
                self.assertEqual(review["final_signal_ms"],rows[59]["timestamp_ms"])
                self.assertEqual(review["first_evidence_ms"],int(evidence[2][56][0].timestamp()*1000))
                self.assertEqual(review["final_evidence_ms"],int(evidence[2][59][0].timestamp()*1000))
                self.assertEqual(review["entry"]["evidence_ms"],int(votes[54][0].timestamp()*1000))
                self.assertAlmostEqual(review["entry_price"],rows[56]["open"]*(1+k*.0004))
                self.assertAlmostEqual(review["threshold_close"],review["entry_price"]*.994)
                self.assertAlmostEqual(review["exit_price"],rows[61]["open"]*(1-k*.0004))

    def test_take_uses_actual_entry_price_and_rejected_buy_has_no_review(self):
        rows = candles(60)
        rows[56].update(high=111.,close=111.)
        pair = compare(*sample(rows))["scenarios"]["base"]
        review, = pair["closed_reviews"]["rules"]
        self.assertEqual(review["first_reason"],"TAKE")
        self.assertAlmostEqual(review["threshold_close"],review["entry_price"]*1.018)
        rows[56].update(open=400.,high=400.)
        rejected = compare(*sample(rows))["scenarios"]["base"]
        self.assertEqual(rejected["closed_reviews"],{"rules":[],"reviewed":[]})

    def test_gap_flags_cover_entry_wait_and_final_open_only_through_exit(self):
        for gap in (55,56,57,69,70):
            result = case(candles(71),gaps=(gap,))["closed_attribution"]
            self.assertEqual(result["with_gaps"],int(gap<=69))
            self.assertIs(result["latest"]["gap"],gap<=69)
        rejected = candles(57)
        rejected[56].update(open=400.,high=400.)
        self.assertIsNone(case(rejected)["closed_attribution"]["latest"])

    def test_receipt_coverage_partitions_full_history_even_after_chart_expiry(self):
        rows = candles(180)
        for i in range(54,162,18):
            rows[i]["volume"] = 2000.
        # First trade misses the intervening bar. Both fills of the second
        # trade are reconstructed, so it still contributes only one trade.
        gaps = (55,74,77)
        report = compare(*sample(rows,gaps=gaps))
        self.assertEqual(report["screen"],"BLOCKED")
        for cost,pair in report["scenarios"].items():
            for mode in ("rules","reviewed"):
                run = pair[mode]
                coverage = run["closed_attribution"]["coverage"]
                self.assertEqual({k:g["closed"] for k,g in coverage.items()},
                                 dict(direct=4,other_gap=1,recovered_fill=1))
                self.assertEqual(run["reconstructed_attempts"],2)
                self.assertLess(len(pair["closed_reviews"][mode]),6)
                first = case(rows[:70],mode,cost,gaps=(55,))["settlement"]["realized"]
                both = case(rows[:88],mode,cost,gaps=gaps)["settlement"]["realized"]
                self.assertAlmostEqual(coverage["other_gap"]["realized_pnl"],first)
                self.assertAlmostEqual(coverage["recovered_fill"]["realized_pnl"],both-first)
                self.assertAlmostEqual(coverage["direct"]["realized_pnl"],run["settlement"]["realized"]-both)

    def test_only_filled_prices_count_as_recovered_fills(self):
        for gap,key in ((55,"other_gap"),(56,"recovered_fill"),(57,"other_gap"),
                        (69,"recovered_fill"),(70,"direct")):
            run = case(candles(71),gaps=(gap,))
            self.assertEqual(run["closed_attribution"]["coverage"][key]["closed"],1)
        rows = candles(64)
        rows[56].update(low=103.,close=103.,volume=0.)
        run = case(rows,gaps=(58,))
        self.assertEqual((run["reconstructed_attempts"],run["summary"]["rejections"]),(1,1))
        self.assertEqual(run["closed_attribution"]["coverage"]["other_gap"]["closed"],1)
        pending = case(rows[:57])
        self.assertTrue(pending["summary"]["open_quantity"])
        self.assertTrue(all(g=={"closed":0,"realized_pnl":0.}
                            for g in pending["closed_attribution"]["coverage"].values()))

    def test_missing_attribution_attempt_invalidates_ledger_comparison(self):
        from agents.paper_room_outcomes import DelayedAttribution
        with patch.object(DelayedAttribution,"attempt"):
            for n in (57,70):
                with self.assertRaisesRegex(ValueError,"DELAYED_ATTRIBUTION_MISMATCH"):
                    case(candles(n))


class SettledComparisonTests(unittest.TestCase):
    """Thirty identical completed trades, followed by a rule-only candidate."""

    signal = 54 + 30*18

    def run_pair(self, extra, *, rejected=False, pending=False, final_price=165.):
        k = self.signal
        rows = candles(k+extra)
        for i in range(54,k+1,18):
            rows[i]["volume"] = 2000.
        if extra>=4:
            rows[k+2].update(close=165.,low=165.)
        if rejected:
            rows[k+2]["volume"] = 0.
            rows[k+6].update(open=final_price,low=final_price)
        if extra>=5:
            rows[k+4].update(open=final_price,low=final_price)
        if pending:
            rows[-1]["volume"] = 2000.
        evidence,votes,now = sample(rows)
        veto = sample(rows,decision="WAIT")[1]
        votes[k] = veto[k]
        if pending:
            votes[len(rows)-1] = veto[len(rows)-1]
        return compare(evidence,votes,now)

    def test_rule_position_cannot_create_advantage_on_identical_realized_pnl(self):
        for extra in (3,4):
            report = self.run_pair(extra)
            self.assertEqual(report["screen"],"BLOCKED")
            for pair in report["scenarios"].values():
                self.assertGreater(pair["increment_pct_points"],0.)
                self.assertEqual(pair["realized_increment_usdt"],0.)
                self.assertEqual(pair["reviewed"]["summary"]["closed_trades"],30)
                self.assertIn("NO_INCREMENTAL_RETURN",pair["reviewed"]["failures"])
                self.assertIn("OPEN_EXPOSURE",pair["control_blockers"])
                self.assertEqual("PENDING_ACTION" in pair["control_blockers"],extra==4)

    def test_review_only_after_settlement_in_both_cost_scenarios(self):
        report = self.run_pair(6)
        self.assertEqual(report["screen"],"REVIEW_REQUIRED")
        self.assertFalse(report["orders_enabled"])
        self.assertFalse(report["validated_edge"])
        for pair in report["scenarios"].values():
            self.assertEqual(pair["control_blockers"],[])
            self.assertEqual(pair["reviewed"]["failures"],[])
            realized = (pair["reviewed"]["summary"]["realized_pnl"]
                        - pair["rules"]["summary"]["realized_pnl"])
            self.assertGreater(realized,0.)
            self.assertEqual(pair["realized_increment_usdt"],realized)

    def test_pending_control_buy_and_rejected_control_exit_each_block_review(self):
        for options,reason in (({"pending":True},"PENDING_ACTION"),({"rejected":True},"REJECTED_FILL")):
            report = self.run_pair(9,**options)
            self.assertEqual(report["screen"],"BLOCKED")
            for pair in report["scenarios"].values():
                self.assertEqual(pair["reviewed"]["failures"],[])
                self.assertEqual(pair["rules"]["summary"]["open_quantity"],0.)
                self.assertEqual(pair["control_blockers"],[reason])

    def test_active_guard_on_only_one_control_blocks_both_scenarios(self):
        # Place the sale just above the base daily stop and below it after double costs.
        report = self.run_pair(6,final_price=131.10)
        self.assertEqual(report["screen"],"BLOCKED")
        cases = report["scenarios"]
        self.assertEqual(cases["base"]["control_blockers"],[])
        self.assertEqual(cases["double_cost"]["control_blockers"],["ACTIVE_GUARD"])
        self.assertEqual(cases["double_cost"]["reviewed"]["failures"],[])

    def test_settled_losing_control_is_still_a_valid_benchmark(self):
        report = self.run_pair(6,final_price=132.)
        case = report["scenarios"]["double_cost"]
        self.assertEqual(case["rules"]["failures"],["NONPOSITIVE_RESULT"])
        self.assertEqual(case["control_blockers"],[])
        self.assertEqual(report["screen"],"REVIEW_REQUIRED")
