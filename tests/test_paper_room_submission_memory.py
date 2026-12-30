"""A saved price audit can outlive its V26 submission in a 100-row window."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest import TestCase

from agents.analysis_submission_memory import latest, recover, validated
from agents.analysis_team import canonical, identity
from agents.analysis_team_dialogue import prepare
from agents.analysis_peer_frame import calculate, first_round
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_audit_score import fixture
    from .test_paper_room_committee_archive import repeat
    from .test_paper_room_review_memory import _append, completed
    from .test_paper_room_team_controls import report
    from .test_paper_room_trade_review import _Tape
else:
    from test_paper_room import candles
    from test_paper_room_audit_score import fixture
    from test_paper_room_committee_archive import repeat
    from test_paper_room_review_memory import _append, completed
    from test_paper_room_team_controls import report
    from test_paper_room_trade_review import _Tape


def _seal(data):
    frame = data["frame"]
    frame["id"] = identity({k:v for k,v in frame.items() if k != "id"})
    data["opinions"] = first_round(frame, calculate)


class SubmissionMemoryTests(TestCase):
    @classmethod
    def setUpClass(cls):
        tape = _Tape()
        tape.submit()
        tape.audit()
        cls.previous = tape.events
        # One original, its receipt, then 99 more recent ungraded submissions.
        # They share a timestamp, but each has a distinct journal sequence.
        fresh = fixture(candles(62)[-55:])[1]
        cls.full = [*cls.previous, *(dict(fresh, seq=n, created_ms=tape.now) for n in range(3, 102))]
        _append(cls.full, report(candles(63)), "research")

    @staticmethod
    def lookup(events, question):
        request = dict(agent="MEMORY", task="ASK", question=question, round_seq=len(events), reply_seq=0)
        return prepare(request, events)["replies"][0]["answer"]

    def test_mixed_committee_boundary_replays_only_the_original_seven_person_opinion(self):
        tape = _Tape()
        tape.submit()
        group = completed(55)
        for _ in range(33):
            repeat(tape.events, group)
        _append(tape.events, report(candles(62)), "audit", "audit", "audit")
        _append(tape.events, report(candles(63)), "research")
        original = tape.events[-1]["data"]
        before = canonical(original)
        records = original["frame"]["inputs"]["memory"]
        self.assertEqual(len(records), 100)
        self.assertFalse(any(row["kind"] == "SUBMIT" for row in records))
        audit, = [row for row in records if row.get("subject_kind") == "SUBMIT"]
        self.assertEqual((audit["seq"], audit["subject_seq"]), (101, 1))
        restored, = recover(tape.events, 104, original)
        self.assertEqual(restored, dict(kind="SUBMIT", seq=1, source="BYBIT", symbol="BTCUSDT",
                                        close_ms=tape.close, created_ms=tape.now, decision="LONG"))
        self.assertEqual(latest(tape.events, 104, original, None), 1)
        for text in ("7인 제출 #1 결과가 맞았어?", "지난 7인 회의 결과가 맞았어?", "7인 제출 #1에서 누가 맞았어?"):
            result = self.lookup(tape.events, text)
            self.assertIn("7인 제출 #1", result)
            self.assertIn("평가 #101", result)
            self.assertNotIn("평가 #103", result)
            self.assertIn("보관함의 원본 제출", result)
        self.assertEqual(canonical(original), before)

    def test_bound_to_round_ignores_suffix_and_never_replaces_newer_ungraded_submission(self):
        events = self.full
        seq, data = len(events), events[-1]["data"]
        before = canonical(data)
        rows = validated([*events, {}], seq, data)
        self.assertEqual(len(rows), 101)
        self.assertEqual([r["seq"] for r in rows], list(range(1, 102)))
        self.assertEqual(rows[1:], data["frame"]["inputs"]["memory"])
        day = datetime.fromtimestamp(events[0]["created_ms"]/1000, timezone(timedelta(hours=9))).date()
        self.assertEqual(latest(events, seq, data, None), 101)
        message = self.lookup(events, "지난 7인 회의 결과가 맞았어?")
        self.assertIn("7인 제출 #101", message)
        self.assertNotIn("평가 #2", message)
        self.assertEqual(latest(events, seq, data, day), 101)
        self.assertIsNone(latest(events, seq, data, day-timedelta(days=1)))
        rows[0].clear()
        rows[1].clear()
        self.assertEqual(canonical(data), before)

    def test_retained_origin_or_absent_audit_never_backfills_another_record(self):
        events = [*self.previous]
        _append(events, report(candles(63)), "research")
        original = events[-1]["data"]
        self.assertEqual(recover(events, 3, original), [])
        self.assertEqual(validated(events, 3, original), original["frame"]["inputs"]["memory"])
        # One more new submission discards the receipt itself.
        older = self.full[-2]
        events = [*self.full[:-1], dict(older, seq=102)]
        _append(events, report(candles(63)), "research")
        self.assertEqual(recover(events, 103, events[-1]["data"]), [])
        self.assertTrue(all(r["kind"] == "SUBMIT" for r in validated(events, 103, events[-1]["data"])))

    def test_forged_or_unproven_receipts_are_not_enough(self):
        for change in ("memory", "digest", "unbounded", "time", "price", "duplicate", "late"):
            with self.subTest(change=change):
                events = deepcopy(self.full)
                original = events[-1]["data"]
                memory = original["frame"]["inputs"]["memory"]
                if change == "memory":
                    memory[0].update(open=100., close=101., change_pct=1.)
                    _seal(original)
                elif change == "digest":
                    memory[0]["seq"] += 1
                elif change == "unbounded":
                    memory.pop()
                    _seal(original)
                elif change == "time":
                    for event in events[1:-1]:
                        event["created_ms"] = original["close_ms"]
                elif change == "price":
                    events[1]["data"]["records"][0]["bars"][-1]["close"] += .001
                elif change == "duplicate":
                    events[2]["seq"] = 2
                else:
                    events[0]["created_ms"] = events[0]["data"]["close_ms"]+I
                with self.assertRaisesRegex(ValueError, "^RESEARCH_REPLAY_MISMATCH$"):
                    validated(events, len(events), original)

    def test_detached_frame_and_unverified_latest_cannot_select_a_price(self):
        events = deepcopy(self.full)
        data = events[-1]["data"]
        for seq, original in ((True, data), (0, data), (len(events), deepcopy(data)),
                              (1, events[0]["data"]), (len(events)+1, data)):
            with self.assertRaisesRegex(ValueError, "^RESEARCH_REPLAY_MISMATCH$"):
                recover(events, seq, original)
        events[-2]["data"] = deepcopy(events[-2]["data"])
        events[-2]["data"]["source"] = "CSV"
        with self.assertRaisesRegex(ValueError, "^RESEARCH_REPLAY_MISMATCH$"):
            latest(events, len(events), data, None)
        events[-2]["data"]["source"] = "BYBIT"
        del events[-2]["data"]["audit_bars"]
        self.assertIsNone(latest(events, len(events), data, None))
        events[-2]["seq"] -= 1
        with self.assertRaisesRegex(ValueError, "^RESEARCH_REPLAY_MISMATCH$"):
            latest(events, len(events), data, None)
