"""Read-only committee export from a local journal, with no live data requests."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from agents import analysis_team_session as session
from agents.analysis_committee_archive import archive
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_review_memory import _append, _local, completed
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_review_memory import _append, _local, completed
    from test_paper_room_team_controls import report


def repeat(events, group):
    """Re-convene at the same candle, with unique references for this meeting."""
    offset = len(events)
    for event in group:
        data = dict(event["data"])
        if "initial_seq" in data:
            data["initial_seq"] += offset
        events.append(dict(event, seq=offset+event["seq"], data=data))


class CommitteeArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.audited = completed(audited=True)
        cls.closed = cls.audited[:-1]
        cls.now = cls.audited[-1]["created_ms"]

    def setUp(self):
        self.enterContext(patch("socket.socket", side_effect=AssertionError("offline export only")))

    def test_allowlisted_receipt_and_inclusive_cutoff_preserve_inputs(self):
        original = deepcopy(self.audited)
        close = original[1]["data"]["close_ms"]
        later = candles(72)
        change = (later[-1]["close"] / later[-6]["open"] - 1) * 100
        entry = dict(seq=2, initial_seq=1, finish_seq=3, created_ms=original[1]["created_ms"],
                     finished_ms=original[2]["created_ms"], close_ms=close, regime="UP",
                     decision="RISK_LIMIT", shield_veto=True,
                     assessment=dict(audit_seq=4, recorded_ms=self.now, start_ms=close+I,
                                     end_ms=close+7*I, change_pct=change))
        expected = dict(format="SPACE_BAR_COMMITTEE_V1", asof_ms=self.now, total=1, items=[entry])
        result = archive(original, self.now)
        self.assertEqual(result, expected)
        self.assertEqual(archive(json.loads(json.dumps(original)), self.now), expected)
        self.assertEqual(original, self.audited)
        self.assertEqual(archive(self.closed, self.closed[-1]["created_ms"])["items"],
                         [dict(entry, assessment=None)])
        result["items"][0]["assessment"]["change_pct"] = -1
        self.assertEqual(archive(original, self.now), expected)

    def test_no_legacy_open_unreviewed_historical_or_late_reviews(self):
        self.assertEqual(archive([], self.now),
                         dict(format="SPACE_BAR_COMMITTEE_V1", asof_ms=self.now, total=0, items=[]))
        for prefix in (self.closed[:1], self.closed[:2]):
            self.assertEqual(archive(prefix, self.now)["items"], [])
        events = [dict(seq=1, kind="ASK", created_ms=self.closed[0]["created_ms"], data={})]
        market = report(candles(65))
        _append(events, market, "research", "finish")
        _append(events, market, "research", "review", "finish")
        for e in events[-2:]:
            e["created_ms"] += I
        other = dict(report(candles(68)), status="HISTORY", source="CSV")
        with patch.object(session, "first_round", new=_local):
            for action in ("research", "review", "finish"):
                body = dict(action=action, agent="ALL", source="CSV", close_ms=other["market"]["close_ms"])
                data = session.research(body, other, events)
                events.append(dict(kind=action.upper(), seq=len(events)+1, data=data,
                                   created_ms=other["market"]["close_ms"]+10000))
        self.assertEqual(archive(events, self.now),
                         dict(format="SPACE_BAR_COMMITTEE_V1", asof_ms=self.now, total=3, items=[]))

    def test_final_revision_only_and_no_untrusted_text_or_raw_votes(self):
        events = deepcopy(self.closed[:2])
        _append(events, report(candles(66)), "revise", "consult", "review", "pause", "resume", "finish")
        _append(events, report(candles(73)), "audit")
        result = archive(events, events[-1]["created_ms"])
        self.assertEqual(result["total"], 1)
        row, = result["items"]
        self.assertEqual((row["seq"], row["initial_seq"], row["finish_seq"]), (5, 3, 8))
        self.assertEqual(row["assessment"]["audit_seq"], 9)
        self.assertEqual(row["assessment"]["start_ms"], row["close_ms"]+I)
        text = json.dumps(result, ensure_ascii=False)
        for secret in ("PRIVATE", "request_id", "digest", '"asof"', "opinion", "votes", "chart",
                       "consult", "source", "bars", "reason", "체결", "agent", "owner", "session"):
            self.assertNotIn(secret, text)
        self.assertIn("PRIVATE_QUESTION", json.dumps(events))
        events[1]["data"]["review"]["exchanges"] = []
        self.reject(events, events[-1]["created_ms"])

    def test_audit_may_precede_the_actual_finish_event(self):
        events = deepcopy(self.closed[:2])
        _append(events, report(candles(72)), "audit")
        _append(events, report(candles(65)), "finish")
        events[-1]["created_ms"] = self.now + I
        row, = archive(events, self.now+I)["items"]
        self.assertEqual((row["seq"], row["assessment"]["audit_seq"], row["finish_seq"]), (2, 3, 4))
        self.assertLess(row["assessment"]["recorded_ms"], row["finished_ms"])

    def test_unrelated_audits_never_assess_another_completed_review(self):
        events = deepcopy(self.audited)
        _append(events, report(candles(73)), "research", "review", "finish")
        output = archive(events, events[-1]["created_ms"])
        self.assertEqual(output["total"], 2)
        pending, earlier = output["items"]
        self.assertEqual((pending["seq"], pending["assessment"]), (6, None))
        self.assertEqual((earlier["seq"], earlier["assessment"]["audit_seq"]), (2, 4))
        # No review may inherit its initial research record's price measurement.
        events[3]["data"]["records"] = events[3]["data"]["records"][:1]
        self.assertEqual([r["assessment"] for r in archive(events, events[-1]["created_ms"])["items"]],
                         [None, None])

    def test_all_reviews_newest_first_beyond_the_research_memory_window(self):
        events = []
        for _ in range(101):
            repeat(events, self.closed)
        output = archive(events, self.now)
        self.assertEqual(output["total"], 101)
        self.assertEqual([r["finish_seq"] for r in output["items"]], list(range(303, 0, -3)))
        frozen = session.frame(report(candles(66)), events=events)
        self.assertEqual(len(frozen["inputs"]["memory"]), 100)
        self.assertEqual(frozen["inputs"]["memory"][0]["finish_seq"], 6)

    def test_same_owner_stop_survives_missing_ledger(self):
        market = report(candles(65))
        market["observations"] = {}
        events = [dict(seq=1, kind="RISK_STOP", created_ms=market["market"]["close_ms"], data={})]
        _append(events, market, "research", "review", "finish")
        row, = archive(events, self.now)["items"]
        self.assertEqual((row["decision"], row["shield_veto"]), ("HALTED", True))

    def reject(self, events, now=None):
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            archive(events, self.now if now is None else now)

    def test_corruption_rejects_entire_export_including_newer_intact_review(self):
        events = deepcopy(self.closed)
        repeat(events, self.closed)
        for key, value in (("decision", "WAIT"), ("shield_veto", False), ("votes", {}),
                           ("frame_id", "wrong"), ("exchanges", []), ("orders_enabled", True)):
            broken = deepcopy(events)
            broken[1]["data"]["review"][key] = value
            self.reject(broken)
        for index, key, value in ((1, "initial_seq", True), (2, "initial_seq", 2),
                                  (2, "asof", "bad"), (2, "source", "CSV")):
            broken = deepcopy(events)
            broken[index]["data"][key] = value
            self.reject(broken)
        broken = deepcopy(events)
        broken[0]["data"]["frame"]["inputs"]["bars"][-1]["volume"] += 1
        self.reject(broken)
        self.reject(events + [dict(events[-1], seq=7)])
        broken = deepcopy(self.audited)
        broken[-1]["data"]["records"][-1]["digest"] = "PRIVATE_INVALID"
        self.reject(broken)
        broken = deepcopy(self.audited)
        broken[-1]["data"]["records"][-1]["bars"][-1]["close"] -= .01
        self.reject(broken)

    def test_invalid_clock_or_event_order_never_returns_a_partial_report(self):
        for now in (False, 0, float(self.now), self.now-1):
            self.reject(self.audited, now)
        for update in (dict(seq=True), dict(created_ms=False), dict(seq=3),
                       dict(created_ms=self.closed[0]["created_ms"]-1)):
            self.reject([self.closed[0], dict(self.closed[1], **update), self.closed[2]])


if __name__ == "__main__":
    unittest.main()
