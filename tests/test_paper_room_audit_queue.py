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
