"""Opt-in queue checks against local, reproducible research and V26 fixtures."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

from agents import analysis_audit as audit
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_audit_score import fixture
    from .test_paper_room_review_memory import _append
    from .test_paper_room_source_frame import sample
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_audit_score import fixture
    from test_paper_room_review_memory import _append
    from test_paper_room_source_frame import sample
    from test_paper_room_team_controls import report


def _commit(events, data, stamp):
    audit.verify_pending(events, data, stamp)
    events.append(dict(kind="AUDIT", seq=len(events)+1, created_ms=stamp, data=data))


class AuditQueueTests(TestCase):
    def setUp(self):
        self.events = list(fixture(candles(55)).values())
        self.market = report(candles(62))
        self.close = self.market["market"]["close_ms"]
        self.now = self.close + 10_000

    def test_chart_only_bridge_requires_independent_observer_at_the_snapshot_cutoff(self):
        bars = candles(260)
        market = report(bars[-200:])
        now = market["market"]["close_ms"] + 10_000
        bridge = Mock(return_value=(bars[55:60], 4))
        verify = Mock(return_value=True)
        original = deepcopy(self.events)
        view = market["observations"]["bybit"]
        for observations in ({}, {"bybit": dict(view, status="DELAYED")},
                             {"bybit": dict(view, checked="2500-01-01T00:00:00+00:00")},
                             {"bybit": {k:v for k, v in view.items() if k != "chart_check"}}):
            snap = dict(market, observations=observations)
            with self.assertRaisesRegex(ValueError, "AUDIT_GAP"):
                audit.plan(self.events, snap, now, audit_bridge=bridge, reconcile=verify)
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            disputed = dict(market, observations={"bybit": dict(view, chart_check={})})
            audit.plan(self.events, disputed, now, audit_bridge=bridge, reconcile=verify)
        with self.assertRaisesRegex(ValueError, "AUDIT_GAP"):
            audit.plan(self.events, market, now, audit_bridge=bridge)
        bridge.assert_not_called()
        verify.assert_not_called()
        args = dict(audit_bridge=bridge, reconcile=verify)
        self.assertEqual(audit.readiness(self.events, market, now, **args)["items"],
                         [dict(seq=k, state="BRIDGE") for k in (1, 2, 3)])
        # The second check must still see an amendment after the read-only check.
        verify.return_value = False
        with self.assertRaises(audit.AuditConflict):
            audit.plan(self.events, market, now, **args)
        verify.return_value = True
        receipt = audit.plan(self.events, market, now, **args).receipt
        self.assertEqual(self.events, original)
        self.assertTrue(all(r["bars"] == bars[55:62] and r["indirect"] == 4 for r in receipt["records"]))
        _commit(self.events, receipt, now)
        self.assertEqual([row["open"] for row in audit.recorded(self.events)], [bars[56]["open"]]*3)

    def test_missing_bridge_does_not_mask_an_observed_publication_price_conflict(self):
        market = report(candles(260)[-200:])
        now = market["market"]["close_ms"] + 10_000
        no_bridge = lambda *_: None
        with self.assertRaises(audit.AuditConflict) as failure:
            audit.plan(self.events, market, now, no_bridge, reconcile=lambda *_: False)
        self.assertEqual(failure.exception.counts, dict(scored=0, missing=0, conflicts=3, remaining=0))
        checks = audit.readiness(self.events, market, now, no_bridge, reconcile=lambda *_: True)
        self.assertEqual(checks["items"], [dict(seq=k, state="GAP") for k in (1, 2, 3)])

    def test_only_mature_ungraded_and_recheck_even_after_manual_audit(self):
        self.assertFalse(audit.has_due([], self.close))
        self.assertFalse(audit.has_due(self.events, self.close-I))
        self.assertTrue(audit.has_due(self.events, self.close))
        for close in (None, 0, True, float(self.close), self.close+1):
            with self.assertRaisesRegex(ValueError, "AUDIT_STALE"):
                audit.has_due(self.events, close)
        for prepare in (audit.prepare, audit.prepare_queue):
            with self.assertRaisesRegex(ValueError, "AUDIT_NOT_DUE"):
                prepare(self.events, report(candles(61)), self.now-I)
        receipt = audit.prepare(self.events, self.market, self.now)
        self.assertEqual(audit.prepare_queue(self.events, self.market, self.now), (receipt, 0, 0))
        _commit(self.events, receipt, self.now+1)
        self.assertFalse(audit.has_due(self.events, self.close))
        self.assertFalse(audit.has_due(self.events, self.close+I))
        with self.assertRaisesRegex(ValueError, "AUDIT_STALE"):
            audit.has_due(self.events, self.close-I)
        with self.assertRaisesRegex(ValueError, "AUDIT_NOT_DUE"):
            audit.prepare_queue(self.events, self.market, self.now+1)
        self.events[-1]["data"]["records"][-1]["digest"] = "0" * 64
        for call in (lambda: audit.has_due(self.events, self.close),
                     lambda: audit.prepare_queue(self.events, self.market, self.now+1)):
            with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
                call()

    def test_no_archive_late_unpinned_or_invalid_targets(self):
        archive = list(fixture(candles(55), source="CSV").values())
        late = [dict(e, created_ms=e["created_ms"]+I) for e in self.events]
        old = deepcopy(self.events[:1])
        del old[0]["data"]["audit_bars"]
        self.events[0]["data"]["rows"]["COMMANDER"]["decision"] = "SHORT"
        self.events[1]["data"]["opinions"][0]["opinion_id"] = "0" * 64
        for events in (archive, late, old, self.events):
            self.assertFalse(audit.has_due(events, self.close))
            with self.assertRaisesRegex(ValueError, "AUDIT_NOT_DUE"):
                audit.prepare_queue(events, self.market, self.now)

    def test_frozen_sources_revision_and_chair_without_refresh(self):
        events = []
        original = report(candles(55))
        original["sources"] = sample(original)
        with patch("agents.analysis_sources._fetch", side_effect=AssertionError):
            _append(events, original, "research", "review")
            _append(events, report(candles(56)), "revise", "review", "finish")
            self.assertIn("trades", events[0]["data"]["frame"]["inputs"])
            self.assertIn("macro", events[0]["data"]["frame"]["inputs"])
            self.assertTrue(audit.has_due(events, self.close))
            self.market["sources"] = sample(self.market)
            receipt, missing, remaining = audit.prepare_queue(events, self.market, self.now)
            self.assertEqual((missing, remaining), (0, 0))
            self.assertEqual([r["seq"] for r in receipt["records"]], [1, 2])
            _commit(events, receipt, self.now)
            self.assertFalse(audit.has_due(events, self.close))
            self.assertTrue(audit.has_due(events, self.close+I))
            second, _, _ = audit.prepare_queue(events, report(candles(63)), self.now+I)
            self.assertEqual([r["seq"] for r in second["records"]], [3, 4])
            _commit(events, second, self.now+I)
            self.assertFalse(audit.has_due(events, self.close+I))
            self.assertEqual([r["prior_seq"] for r in audit.recorded(events)], [None, 1, 1, 3])
            events[0]["data"]["frame"]["inputs"]["trades"]["rows"][0][2] = "0.002"
            with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
                audit.has_due(events, self.close+I)

    def test_count_gaps_separately_from_unpriced_tail_and_catch_up(self):
        bars = candles(260)
        market = report(bars[60:])
        close = market["market"]["close_ms"]
        now = close+10_000
        old = self.events[0]
        newer = fixture(bars[:56])[1]
        current = fixture(bars[53:253])[1]
        immature = fixture(bars[54:254])[1]
        entries = [old]*2 + [newer]*26 + [current, immature]
        events = [dict(e, seq=i) for i, e in enumerate(entries, 1)]
        history = Mock(side_effect=lambda prior, chart:
                       None if prior[-1] == bars[54] else (bars[56:60], 2))
        with patch.object(audit, "score_parsed", wraps=audit.score_parsed) as score:
            first, missing, remaining = audit.prepare_queue(events, market, now, history)
            self.assertEqual(score.call_count, 24)
        self.assertEqual(history.call_count, 26)
        self.assertEqual([r["seq"] for r in first["records"]], list(range(3, 27)))
        self.assertEqual((missing, remaining), (2, 3))
        self.assertEqual(first, audit.prepare(events, market, now, history))
        _commit(events, first, now)
        self.assertTrue(audit.has_due(events, close))
        second, missing, remaining = audit.prepare_queue(events, market, now, history)
        self.assertEqual([r["seq"] for r in second["records"]], [27, 28, 29])
        self.assertEqual((missing, remaining), (2, 0))
        with patch.object(audit, "score_parsed", wraps=audit.score_parsed) as score:
            _commit(events, second, now)
            self.assertEqual(score.call_count, 3)
        for prepare in (audit.prepare, audit.prepare_queue):
            with self.assertRaisesRegex(ValueError, "AUDIT_GAP"):
                prepare(events, market, now, history)
        final, missing, remaining = audit.prepare_queue(events, market, now, lambda *_: (bars[55:60], 0))
        self.assertEqual([r["seq"] for r in final["records"]], [1, 2])
        self.assertEqual((missing, remaining), (0, 0))
        _commit(events, final, now)
        self.assertFalse(audit.has_due(events, close))
        self.assertTrue(audit.has_due(events, close+I))

    def test_pending_rechecks_clock_order_prices_and_duplicates(self):
        receipt = audit.prepare(self.events, self.market, self.now)
        self.assertIsNone(audit.verify_pending(self.events, receipt, self.close+I-1))
        for stamp in (self.now-1, self.close+I, float(self.now), None):
            with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
                audit.verify_pending(self.events, receipt, stamp)
        rows = receipt["records"]
        bad_price = deepcopy(rows[0])
        bad_price["bars"][-1]["close"] -= 0.01
        for invalid in ([], rows*9, rows[::-1], [rows[0]]*2, [bad_price],
                        [dict(rows[0], seq=4)], [dict(rows[0], digest="invalid")]):
            with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
                audit.verify_pending(self.events, dict(receipt, records=invalid), self.now)
        _commit(self.events, dict(receipt, records=rows[:1]), self.now)
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            audit.verify_pending(self.events, receipt, self.now)
        altered = deepcopy(rows[1])
        altered["bars"][0]["volume"] += 1
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            audit.verify_pending(self.events, dict(receipt, records=[altered]), self.now)
        self.assertTrue(audit.has_due(self.events, self.close))
        self.events[-1]["data"]["records"][0]["digest"] = "invalid"
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            audit.has_due(self.events, self.close)

    def test_later_checked_frame_recovers_aged_out_window_without_repricing_it(self):
        bars = candles(262)
        # The later research includes the publication bar and all six
        # observation bars. Neither the live chart nor a bridge does.
        witness = dict(fixture(bars[:62])[2], seq=4)
        events = self.events + [witness]
        market, now = report(bars[62:]), self.now+200*I
        direct = audit.prepare(self.events, self.market, self.now)
        plan = audit.plan(events, market, now)
        self.assertEqual(plan.counts(), dict(scored=4, missing=0, conflicts=0, remaining=0))
        rows = plan.receipt["records"]
        for row, expected in zip(rows[:3], direct["records"], strict=True):
            self.assertEqual(row, dict(expected, witness_seq=4, digest=row["digest"]))
            self.assertNotEqual(row["digest"], expected["digest"])
        stripped = dict(rows[0])
        stripped.pop("witness_seq")
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            audit.verify_pending(events, dict(plan.receipt, records=[stripped]), now)
        self.assertNotIn("witness_seq", rows[-1])
        bridge = audit.prepare(events, market, now, lambda *_: (bars[55:62], 3))
        self.assertEqual(bridge["records"][0], dict(direct["records"][0], bridged=7, indirect=3))
        for patch_data in (dict(witness_seq=2), dict(witness_seq=4.0), dict(witness_seq=5), dict(bridged=1)):
            forged = dict(plan.receipt, records=[dict(rows[0], **patch_data)])
            with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
                audit.verify_pending(events, forged, now)
        # A previously graded frame must remain usable on a later batch.
        _commit(events, dict(plan.receipt, records=rows[-1:]), now)
        retry = audit.prepare(events, market, now)
        self.assertEqual(retry["records"], rows[:3])
        _commit(events, retry, now)
        direct_events = deepcopy(self.events)
        _commit(direct_events, direct, self.now)
        for old, saved in zip(audit.recorded(direct_events), audit.recorded(events)[1:], strict=True):
            self.assertEqual(saved, dict(old, witness_seq=4, recorded_ms=now, audit_seq=6))
        self.assertFalse(audit.has_due(events, market["market"]["close_ms"]))
        self.assertEqual([r.get("witness_seq") for r in audit.recorded(events)], [None, 4, 4, 4])
        events[-1]["data"]["records"][0]["witness_seq"] = 3
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            audit.recorded(events)

    def test_no_archive_recovery_from_missing_unchecked_or_disputed_evidence(self):
        bars = candles(263)
        witness = dict(fixture(bars[:62])[2], seq=4)
        market, now = report(bars[63:]), self.now+201*I
        broken = deepcopy(witness)
        broken["data"]["frame"]["inputs"]["bars"][-1]["volume"] += 1
        for bad in (broken, dict(witness, created_ms=witness["created_ms"]+I),
                    dict(fixture(bars[:62], source="CSV")[2], seq=4)):
            with self.assertRaisesRegex(ValueError, "AUDIT_GAP"):
                audit.prepare(self.events+[bad], market, now)
        # No piecing together a partial window, or bypassing a provider
        # that cannot independently check local overlap.
        partial = dict(fixture(bars[:61])[2], seq=4)
        with self.assertRaisesRegex(ValueError, "AUDIT_GAP"):
            audit.prepare(self.events+[partial], market, now)
        with self.assertRaisesRegex(ValueError, "AUDIT_GAP"):
            audit.prepare(self.events+[witness], market, now, lambda *_: None)
        with self.assertRaisesRegex(ValueError, "AUDIT_GAP"):
            audit.prepare(self.events+[witness], dict(market, observations={}), now)
        for change in (dict(orders_enabled=True), dict(paper_only=False), dict(checked="not a date"),
                       dict(checked="2500-01-01T00:00:00+00:00"), dict(status="FAILED")):
            view = dict(market["observations"]["bybit"], **change)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "AUDIT_GAP"):
                audit.prepare(self.events+[witness], dict(market, observations={"bybit": view}), now)
        with self.assertRaises(audit.AuditConflict):
            audit.plan(self.events+[witness], market, now, lambda *_: None, reconcile=lambda *_: False)
        # A contradiction confined to one of the seven saved bars blocks
        # both snapshots even when their own historical frames are valid.
        altered = deepcopy(bars[:62])
        altered[-1]["volume"] += 1
        with self.assertRaises(audit.AuditConflict):
            audit.plan(self.events+[witness, dict(fixture(altered)[2], seq=5)], market, now)

    def test_refuse_stale_or_divergent_market_and_incomplete_bridge(self):
        for now in (self.now-1, self.close+I):
            with self.assertRaisesRegex(ValueError, "AUDIT_STALE"):
                audit.prepare_queue(self.events, self.market, now)
        for patch_data in (dict(status="HISTORY"), dict(source="CSV"), dict(symbol="ETHUSDT"),
                           dict(orders_enabled=True)):
            with self.assertRaisesRegex(ValueError, "AUDIT_STALE"):
                audit.prepare_queue(self.events, dict(self.market, **patch_data), self.now)
        self.market["observations"]["bybit"]["chart_check"]["status"] = "DIFFERENT"
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            audit.prepare_queue(self.events, self.market, self.now)
        bars = candles(120)
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            audit.prepare_queue(self.events, report(bars[60:]), self.now+58*I, lambda *_: (bars[56:60], 0))

    def test_unmatured_input_prevents_early_conflicting_grade_and_recovers(self):
        bars = candles(67)
        original = fixture(bars[:55])[1]
        later = dict(fixture(bars[:60])[1], seq=2)
        events = [original, later]
        amended = report(deepcopy(bars[:62]))
        amended["market"]["bars"][56]["volume"] += .001
        one = audit.prepare([original], amended, self.now)
        # The later ballot has no outcome yet, but had already observed bar 56.
        with patch.object(audit, "score_parsed", wraps=audit.score_parsed) as score:
            with self.assertRaises(audit.AuditConflict) as failure:
                audit.prepare(events, amended, self.now)
            self.assertEqual(failure.exception.counts, dict(scored=0, conflicts=1, missing=0, remaining=0))
            score.assert_not_called()
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            audit.verify_pending(events, one, self.now)
        first = audit.prepare(events, self.market, self.now)
        self.assertEqual([r["seq"] for r in first["records"]], [1])
        _commit(events, first, self.now)
        second = audit.prepare(events, report(bars), self.now+5*I)
        self.assertEqual([r["seq"] for r in second["records"]], [2])
        _commit(events, second, self.now+5*I)
        self.assertEqual([r["seq"] for r in audit.recorded(events)], [1, 2])

    def test_committed_prior_conflict_does_not_poison_unrelated_input(self):
        bars = candles(130)
        events = self.events
        _commit(events, audit.prepare(events, self.market, self.now), self.now)
        known = deepcopy(audit.recorded(events))
        # Amend a published input of a previously scored meeting, outside
        # both the seven recorded outcome candles and the later input.
        events.append(dict(fixture(bars[68:123])[1], seq=5))
        current = report(deepcopy(bars))
        current["market"]["bars"][24]["high"] += .001
        later = audit.plan(events, current, self.now+68*I)
        self.assertEqual(later.counts(), dict(scored=1, conflicts=0, missing=0, remaining=0))
        _commit(events, later.receipt, self.now+68*I)
        self.assertEqual(audit.recorded(events)[:3], known)
        # Existing receipts must still fail closed, even with disjoint windows.
        events[3]["data"]["records"][0]["digest"] = "f"*64
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH") as failure:
            audit.plan(events, current, self.now+68*I)
        self.assertNotIsInstance(failure.exception, audit.AuditConflict)

    def test_scheduled_commit_checks_older_graded_inputs_as_well_as_its_seven_bars(self):
        bars = candles(70)
        events = self.events
        _commit(events, audit.prepare(events, self.market, self.now), self.now)
        # A later saved input diverges only in the previously graded prior.
        bars[22]["volume"] += 1
        other = fixture(bars[:63])[1]
        current = report(bars)
        forged = audit.prepare([other], current, self.now+8*I)
        events.append(dict(other, seq=5))
        parsed = audit.parse(events[-1], {e["seq"]:e for e in events})
        result = audit.score_parsed(parsed, bars[64:], now=audit._time(self.now+8*I))
        forged["records"][0].update(seq=5, digest=audit.identity(result))
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            audit.verify_pending(events, forged, self.now+8*I)

    def test_two_contradictory_bridges_reject_the_batch_without_picking_a_winner(self):
        bars = candles(120)
        market = report(bars[60:])
        amended = deepcopy(bars[55:60])
        amended[1]["volume"] += .001
        history = Mock(side_effect=[(bars[55:60], 0), (amended, 0)])
        before = deepcopy(self.events)
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH") as failure:
            audit.plan(self.events, market, self.now+58*I, history)
        self.assertNotIsInstance(failure.exception, audit.AuditConflict)
        self.assertEqual(self.events, before)

    def test_consider_evidence_beyond_the_first_twenty_four_before_pricing(self):
        bars = candles(67)
        later = fixture(bars[:60])[1]
        events = [dict(self.events[0], seq=i) for i in range(1, 25)] + [dict(later, seq=25)]
        market = report(deepcopy(bars))
        market["market"]["bars"][56]["high"] += .01
        with self.assertRaises(audit.AuditConflict) as error:
            audit.plan(events, market, self.now+5*I)
        self.assertEqual(error.exception.counts, dict(scored=0, conflicts=25, missing=0, remaining=0))
        batch = audit.plan(events, report(bars), self.now+5*I)
        self.assertEqual(batch.counts(), dict(scored=24, conflicts=0, missing=0, remaining=1))
        _commit(events, batch.receipt, self.now+5*I)
        self.assertEqual(audit.prepare(events, report(bars), self.now+5*I)["records"][0]["seq"], 25)
