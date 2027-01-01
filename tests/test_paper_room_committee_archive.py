"""Read-only committee export from a local journal, with no live data requests."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from agents import analysis_team_session as session
from agents.analysis_audit import recorded
from agents.analysis_audit_stats import revision_effects
from agents.analysis_committee_archive import archive, archive_with_coverage, library, recall, recall_library, recall_revisions
from agents.analysis_team import frame as base_frame, identity
from agents.analysis_team_roles import ROLES
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_review_memory import _append, _local, completed
    from .test_paper_room_team_controls import report
    from .test_paper_room_trade_review import _Tape
else:
    from test_paper_room import candles
    from test_paper_room_review_memory import _append, _local, completed
    from test_paper_room_team_controls import report
    from test_paper_room_trade_review import _Tape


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

    def test_coverage_distinguishes_replacement_from_finish_without_review(self):
        original = []
        for action, state, finish in (("finish", "UNREVIEWED", 2), ("consult", "REPLACED", None)):
            events = []
            _append(events, report(candles(65)), "research", action)
            _append(events, report(candles(66)), "research", "review", "finish")
            _append(events, report(candles(73)), "audit")
            now, copy = events[-1]["created_ms"], deepcopy(events)
            with patch("agents.analysis_committee_archive.recorded", wraps=recorded) as replay:
                doc, rows = archive_with_coverage(events, now)
                replay.assert_called_once_with(events)
            self.assertEqual(events, copy)
            self.assertEqual(doc, archive(events, now))
            original.append(doc)
            self.assertEqual(rows, [
                dict(seq=3, round_seq=3, review_seq=4, finish_seq=5, state="INCLUDED",
                     round_audit_seq=6, review_audit_seq=6),
                dict(seq=1, round_seq=1, review_seq=None, finish_seq=finish, state=state,
                     round_audit_seq=6, review_audit_seq=None)])
            self.assertNotIn("PRIVATE", json.dumps(rows))
        self.assertEqual(original[0], original[1])

    def test_coverage_of_open_and_revised_meetings_has_no_borrowed_grade(self):
        events = deepcopy(self.closed[:2])
        _append(events, report(candles(66)), "revise")
        _append(events, report(candles(73)), "audit")
        expected = dict(seq=1, round_seq=3, review_seq=None, finish_seq=None,
                        state="ACTIVE", round_audit_seq=4, review_audit_seq=None)
        self.assertEqual(archive_with_coverage(events, events[-1]["created_ms"])[1], [expected])
        _append(events, report(candles(66)), "finish")
        events[-1]["created_ms"] = events[-2]["created_ms"]
        self.assertEqual(archive_with_coverage(events, events[-1]["created_ms"])[1],
                         [dict(expected, finish_seq=5, state="UNREVIEWED")])
        events = deepcopy(self.closed[:2])
        _append(events, report(candles(66)), "revise", "review", "pause")
        _append(events, report(candles(73)), "audit")
        records = events[-1]["data"]["records"]
        records[:] = [r for r in records if r["seq"] != 4]
        self.assertEqual(archive_with_coverage(events, events[-1]["created_ms"])[1],
                         [dict(expected, review_seq=4, round_audit_seq=6)])

    def test_coverage_rejects_damaged_incomplete_round_and_audit(self):
        events = deepcopy(self.closed[:2])
        _append(events, report(candles(66)), "revise", "consult", "pause")
        broken = []
        for index, key, value in ((0, "agent", "NOVA"), (1, "initial_seq", True),
                                  (2, "previous_seq", 2), (3, "reference", "PRIVATE"),
                                  (4, "asof", "PRIVATE")):
            replica = deepcopy(events)
            replica[index]["data"][key] = value
            broken.append(replica)
        damaged = deepcopy(events)
        damaged[2]["data"]["opinions"][0]["opinion_id"] = "0"*64
        broken.append(damaged)
        damaged = deepcopy(events)
        damaged[1]["data"]["review"]["exchanges"] = []
        broken.append(damaged)
        # A paused group cannot be silently displaced.
        repeat(events, completed(67))
        broken.append(events)
        damaged = deepcopy(self.audited)
        damaged[-1]["data"]["records"][0]["digest"] = "0"*64
        broken.append(damaged)
        for i, replica in enumerate(broken):
            with self.subTest(case=i), self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                archive_with_coverage(replica, self.now)
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            archive_with_coverage(self.audited, self.now-1)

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

    def test_library_has_only_the_final_ballot_and_that_reviews_verified_prices(self):
        events = deepcopy(self.closed[:2])
        market = report(candles(66))
        market["observations"] = {}  # Revised SHIELD lacks the first round's verified ledger.
        _append(events, market, "revise", "consult", "review", "finish")
        _append(events, report(candles(73)), "audit")
        now, original = events[-1]["created_ms"], deepcopy(events)
        saved = archive(events, now)
        votes = events[4]["data"]["review"]["votes"]
        statuses = {r["agent"]: r["status"] for r in events[2]["data"]["opinions"]}
        self.assertEqual(statuses["SHIELD"], "INSUFFICIENT")
        self.assertNotEqual(statuses, {r["agent"]: r["status"] for r in events[0]["data"]["opinions"]})
        expected = [dict(agent=n, status=statuses[n], direction=votes[n]) for n in ROLES]
        bars = candles(73)
        doc = library(events, now)
        self.assertEqual(doc, dict(format="SPACE_BAR_LIBRARY_V1", source="BYBIT", symbol="BTCUSDT",
                                   interval_ms=I, paper_only=True, orders_enabled=False, used_for_book=False,
                                   archive=saved, details=[dict(seq=5, opening=bars[-6]["open"],
                                                                closing=bars[-1]["close"], opinions=expected)]))
        self.assertEqual(len(expected), 15)
        self.assertTrue(all(item["direction"] == "WAIT" for item in expected if item["status"] != "OBSERVED"))
        self.assertEqual(doc, library(json.loads(json.dumps(events)), now))
        self.assertIn("PRIVATE_QUESTION", json.dumps(events))
        for secret in ("PRIVATE", "question", "opinion_id", "digest", "request_id", "owner", "summary",
                       "bars", "reason", "session", "evidence", "metrics", "exchange", "agent_id"):
            self.assertNotIn(secret, json.dumps(doc))
        doc["details"][0]["opinions"][0]["direction"] = "PRIVATE"
        self.assertEqual(events, original)
        self.assertEqual(archive(events, now), saved)

        # The later lookup must identify the revised ballot (#3) behind #5.
        _append(events, report(candles(74)), "research")
        prior = recall_library(events, events[-1]["created_ms"], 8)
        self.assertEqual(prior["recall"]["archive"]["items"], saved["items"])
        self.assertEqual(prior["details"], library(original, now)["details"])
        self.assertNotIn("PRIVATE", json.dumps(prior))

    def test_library_never_borrows_same_candle_prices_or_a_sibling_assessment(self):
        events = deepcopy(self.closed)
        repeat(events, self.closed)
        _append(events, report(candles(72)), "audit")
        # Keep the first review and both research assessments, not the second review.
        receipts = events[-1]["data"]["records"]
        self.assertEqual({r["seq"] for r in receipts}, {1, 2, 4, 5})
        receipts[:] = [r for r in receipts if r["seq"] != 5]
        doc = library(events, self.now)
        self.assertEqual(doc["archive"], archive(events, self.now))
        self.assertEqual([item["seq"] for item in doc["archive"]["items"]], [5, 2])
        same, coverage = archive_with_coverage(events, self.now)
        self.assertEqual(same, doc["archive"])
        self.assertEqual([(r["review_seq"], r["round_audit_seq"], r["review_audit_seq"]) for r in coverage],
                         [(5, 7, None), (2, 7, 7)])
        pending, scored = doc["details"]
        self.assertEqual((pending["seq"], pending["opening"], pending["closing"]), (5, None, None))
        self.assertEqual((scored["seq"], scored["opening"], scored["closing"]),
                         (2, candles(72)[-6]["open"], candles(72)[-1]["close"]))
        # Refuse the whole report when the older review's opinion or receipt is altered.
        for field in ("status", "direction", "agent"):
            broken = deepcopy(events)
            broken[0]["data"]["opinions"][0][field] = "PRIVATE"
            with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                library(broken, self.now)
        receipts[1]["bars"][1]["open"] += .01
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            library(events, self.now)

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
        self.assertEqual(library(events, self.now)["details"], [])
        doc, rows = archive_with_coverage(events, self.now)
        self.assertEqual(doc, archive(events, self.now))
        self.assertEqual([(r["seq"], r["state"], r["review_seq"], r["finish_seq"]) for r in rows],
                         [(7, "ARCHIVE", 8, 9), (4, "LATE", 5, 6), (2, "UNREVIEWED", None, 3)])
        self.assertTrue(all(not r["review_audit_seq"] and not r["round_audit_seq"] for r in rows))

    def test_final_revision_only_and_no_untrusted_text_or_raw_votes(self):
        events = deepcopy(self.closed[:2])
        _append(events, report(candles(66)), "revise", "consult", "review", "pause", "resume", "finish")
        _append(events, report(candles(73)), "audit")
        result = archive(events, events[-1]["created_ms"])
        self.assertEqual(result["total"], 1)
        self.assertEqual(archive_with_coverage(events, events[-1]["created_ms"]), (result, [
            dict(seq=1, round_seq=3, review_seq=5, finish_seq=8, state="INCLUDED",
                 round_audit_seq=9, review_audit_seq=9)]))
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
        _append(events, report(candles(66)), "research")
        prior = recall(events, self.now, 304)
        self.assertEqual(prior["memory_count"], 100)
        self.assertEqual(prior["included"], list(range(302, 2, -3)))
        self.assertEqual(prior["assessed"], [])
        self.assertEqual(prior["archive"]["items"], output["items"])

    def test_recall_library_retains_verified_ballots_beyond_frozen_memory(self):
        events = []
        for _ in range(34):
            repeat(events, self.closed)
        # 34 reviews + 68 assessments. Memory drops the two oldest reviews
        # while retaining their later receipts. The archive keeps both.
        _append(events, report(candles(72)), "audit", "audit", "audit")
        expected = library(events, self.now)
        _append(events, report(candles(73)), "research")
        now, seq = events[-1]["created_ms"], events[-1]["seq"]
        saved = deepcopy(events[-1])
        prior = recall(events, now, seq)
        doc = recall_library(events, now, seq)
        self.assertEqual(doc, dict(recall=prior, details=expected["details"]))
        self.assertEqual(prior["memory_count"], 100)
        self.assertEqual(set(prior["assessed"]) - set(prior["included"]), {2, 5})
        self.assertEqual([d["seq"] for d in doc["details"]], list(range(101, 1, -3)))
        self.assertEqual([r["agent"] for r in doc["details"][-1]["opinions"]], list(ROLES))
        self.assertEqual(doc["details"][-1]["closing"], candles(72)[-1]["close"])
        doc["details"][-1]["opinions"].clear()
        self.assertEqual(events[-1], saved)
        self.assertEqual(recall(events, now, seq), prior)

    def test_recall_library_never_borrows_the_same_close_or_later_receipts(self):
        events = deepcopy(self.closed)
        repeat(events, self.closed)
        _append(events, report(candles(72)), "audit")
        # The second research was scored but its REVIEW was not.
        records = events[-1]["data"]["records"]
        records[:] = [r for r in records if r["seq"] != 5]
        _append(events, report(candles(73)), "research", "review", "finish")
        original = deepcopy(events)
        _append(events, report(candles(80)), "audit")
        now = events[-1]["created_ms"]
        selected = recall_library(events, now, 8)
        self.assertEqual(selected, dict(recall=recall(events, now, 8),
                                        details=library(original[:7], self.now)["details"]))
        latest, older = selected["details"]
        self.assertEqual((latest["seq"], latest["opening"], latest["closing"]), (5, None, None))
        self.assertEqual((older["seq"], older["closing"]), (2, candles(72)[-1]["close"]))
        self.assertEqual(library(events, now)["details"][1]["closing"], older["closing"])
        self.assertEqual(recall_library(events[:8] + [None], now, 8), selected)
        self.assertEqual(events[:-1], original)
        for change in ("opinion", "vote", "receipt"):
            broken = deepcopy(events)
            if change == "opinion":
                broken[0]["data"]["opinions"][0]["opinion_id"] = "0"*64
            elif change == "vote":
                broken[1]["data"]["review"]["votes"]["CHART"] = "SHORT"
            else:
                broken[6]["data"]["records"][1]["digest"] = "0"*64
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                recall_library(broken, now, 8)

    def test_recall_frozen_membership_at_research_and_revision_without_later_results(self):
        events = deepcopy(self.closed)
        _append(events, report(candles(66)), "research", "review")
        _append(events, report(candles(72)), "audit")
        _append(events, report(candles(73)), "revise", "consult", "review", "finish")
        now = events[-1]["created_ms"]
        saved = deepcopy(events)
        cutoff = events[3]["data"]["close_ms"]
        initial = recall(events, now, 4)
        self.assertEqual(initial, dict(format="SPACE_BAR_RECALL_V1", asof_ms=now, round_seq=4,
                         cutoff_ms=cutoff, regime="UP", memory_count=1, included=[2], assessed=[],
                         archive=archive(self.closed, cutoff-1)))
        revised = recall(events, now, 7)
        self.assertEqual((revised["included"], revised["assessed"], revised["memory_count"]), ([2], [2], 3))
        self.assertEqual(revised["archive"], archive(events[:6], revised["cutoff_ms"]-1))
        self.assertEqual(revised["archive"]["items"][0]["assessment"]["audit_seq"], 6)
        self.assertEqual(recall_library(events, now, 4),
                         dict(recall=initial, details=library(self.closed, cutoff-1)["details"]))
        self.assertEqual(recall_library(events, now, 7),
                         dict(recall=revised, details=library(events[:6], revised["cutoff_ms"]-1)["details"]))
        self.assertEqual(events, saved)
        self.assertEqual(recall(events[:4]+[None], now, 4), initial)
        revised["archive"]["items"][0]["assessment"]["change_pct"] += 1
        self.assertEqual(events, saved)
        public = json.dumps(initial, ensure_ascii=False) + json.dumps(revised, ensure_ascii=False)
        for secret in ("PRIVATE", "question", "owner", "request_id", "opinions", "digest", "bars", "votes"):
            self.assertNotIn(secret, public)

    def test_recall_strictly_before_finish_or_assessment_cutoff(self):
        market = report(candles(72))
        cutoff = market["market"]["close_ms"]
        for offset in (0, 1):
            events = deepcopy(self.audited)
            events[-1]["created_ms"] = events[-1]["data"]["asof_ms"] = cutoff + offset
            _append(events, market, "research")
            prior = recall(events, self.now, 5)
            self.assertEqual((prior["included"], prior["assessed"]), ([2], []))
            self.assertIsNone(prior["archive"]["items"][0]["assessment"])
            row, = recall_library(events, self.now, 5)["details"]
            self.assertEqual((row["seq"], row["opening"], row["closing"]), (2, None, None))
            events = deepcopy(self.closed)
            events[-1]["created_ms"] = cutoff + offset
            _append(events, market, "research")
            prior = recall(events, self.now, 4)
            self.assertEqual((prior["memory_count"], prior["included"], prior["archive"]["items"]), (0, [], []))
            self.assertEqual(recall_library(events, self.now, 4), dict(recall=prior, details=[]))

    def test_recall_no_retroactive_membership_and_no_substitute_for_exact_audit(self):
        for prefix, count in ((self.closed, 0), (self.audited, 2)):
            events = deepcopy(prefix)
            with patch.object(session, "frame", new=base_frame):
                _append(events, report(candles(74)), "research")
            prior = recall(events, events[-1]["created_ms"], len(events))
            self.assertEqual((prior["memory_count"], prior["included"]), (count, []))
            # A saved price audit does not prove the review itself was in memory.
            self.assertEqual(prior["assessed"], [2] if count else [])
            self.assertEqual(prior["archive"]["items"][0]["seq"], 2)
        events = deepcopy(self.audited)
        events[-1]["data"]["records"] = events[-1]["data"]["records"][:1]
        _append(events, report(candles(74)), "research")
        prior = recall(events, events[-1]["created_ms"], 5)
        self.assertEqual((prior["memory_count"], prior["included"], prior["assessed"]), (2, [2], []))

    def test_recall_preserves_older_review_without_audit_input(self):
        events = deepcopy(self.closed)
        _append(events, report(candles(73)), "research")
        # An older publication can have the review but no audit projection.
        frozen = events[-1]
        newer = [*self.audited, dict(frozen, seq=5)]
        prior = recall(newer, frozen["created_ms"], 5)
        self.assertEqual((prior["memory_count"], prior["included"], prior["assessed"]), (1, [2], []))
        self.assertEqual(prior["archive"]["items"][0]["assessment"]["audit_seq"], 4)

    def test_recall_counts_but_never_exports_private_order_or_settlement(self):
        from agents import analysis_audit, analysis_trade_review

        tape = _Tape()
        tape.buy()
        tape.exit()
        tape.audit()
        _append(tape.events, report(candles(65)), "research", "review", "finish")
        _append(tape.events, report(candles(66)), "research")
        now = tape.events[-1]["created_ms"]
        with patch.object(analysis_audit, "_verified", wraps=analysis_audit._verified) as audit, \
                patch.object(analysis_trade_review, "_replay", wraps=analysis_trade_review._replay) as ledger:
            prior = recall(tape.events, now, 10)
            audit.assert_called_once_with(tape.events[:9])
            ledger.assert_called_once()
            prefix, stamp = ledger.call_args.args
            self.assertIs(prefix, audit.call_args.args[0])
            self.assertEqual(stamp, prior["cutoff_ms"] - 1)
        self.assertEqual((prior["memory_count"], prior["included"], prior["assessed"]), (3, [8], []))
        for secret in ("PAPER", "quantity", "fees", "net", "submission", "entry_order", "outcome"):
            self.assertNotIn(secret, json.dumps(prior))
        # A second request at the same cutoff must still check both sources.
        for kind in ("AUDIT", "PAPER_BUY"):
            broken = deepcopy(tape.events)
            data = next(e["data"] for e in broken if e["kind"] == kind)
            if kind == "AUDIT":
                data["records"][0]["digest"] = "0"*64
            else:
                data["quantity"] += .25
            with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                recall(broken, now, 10)
        for path, key in (("outcome", "net"), ("entry_order", "fees")):
            broken = deepcopy(tape.events)
            data = broken[-1]["data"]
            frozen = data["frame"]
            frozen["inputs"]["memory"][0][path][key] += .25
            frozen["id"] = identity({k: v for k, v in frozen.items() if k != "id"})
            data["opinions"] = _local(frozen)
            with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                recall(broken, now, 10)

    def test_same_price_round_trip_is_cost_loss_without_repricing_old_rounds(self):
        tape = _Tape()
        tape.buy()
        for i in (56, 58):
            tape.bars[i].update(open=106., close=106., high=106.01, low=105.99)
        tape.exit()
        raw = deepcopy(tape.events[-1]["data"]["outcome"])
        self.assertTrue(-1e-8 < raw["gross"] < 0 and raw["net"] < -1.)
        _append(tape.events, report(tape.bars), "research")
        initial = tape.events[-1]
        data = initial["data"]
        frozen = data["frame"]
        row = frozen["inputs"]["memory"][0]
        self.assertIs(row["flat_before_cost"], True)
        self.assertEqual({key: row["outcome"][key] for key in raw}, raw)

        def result():
            return next(o for o in data["opinions"] if o["agent"] == "MEMORY")

        def refresh():
            frozen["id"] = identity({k: v for k, v in frozen.items() if k != "id"})
            data["opinions"] = _local(frozen)

        self.assertEqual(result()["metrics"]["paper_last"]["driver"], "COST_LOSS")
        self.assertEqual(recall(tape.events, initial["created_ms"], initial["seq"])["memory_count"], 1)
        row["flat_before_cost"] = False
        refresh()
        self.assertEqual(result()["status"], "ERROR")
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            recall(tape.events, initial["created_ms"], initial["seq"])
        # A pre-upgrade input must still reproduce its original classification.
        del row["flat_before_cost"]
        refresh()
        self.assertEqual(result()["metrics"]["paper_last"]["driver"], "PRICE_LOSS")
        self.assertEqual(recall(tape.events, initial["created_ms"], initial["seq"])["memory_count"], 1)
        self.assertEqual(tape.events[-2]["data"]["outcome"], raw)

    def test_recall_ineligible_invalid_and_unavailable_ids(self):
        for seq in (True, 0, -1, 1.0, "1", 2, 3, 4, 5):
            with self.subTest(seq=seq), self.assertRaisesRegex(ValueError, "^RECALL_UNAVAILABLE$"):
                recall(self.audited, self.now, seq)
            with self.subTest(seq=seq), self.assertRaisesRegex(ValueError, "^RECALL_UNAVAILABLE$"):
                recall_library(self.audited, self.now, seq)
        event = deepcopy(self.closed[0])
        event["created_ms"] += I
        with self.assertRaisesRegex(ValueError, "^RECALL_UNAVAILABLE$"):
            recall([event], self.now, 1)
        other = dict(report(candles(65)), status="HISTORY", source="CSV")
        body = dict(action="research", agent="ALL", source="CSV", close_ms=other["market"]["close_ms"])
        with patch.object(session, "first_round", new=_local):
            event["data"] = session.research(body, other, [])
        with self.assertRaisesRegex(ValueError, "^RECALL_UNAVAILABLE$"):
            recall([event], self.now, 1)
        for now in (True, 0, self.closed[0]["created_ms"] - 1):
            with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                recall(self.closed, now, 1)
        broken = deepcopy(self.closed)
        broken[0]["data"]["frame"]["id"] = "wrong"
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            recall(broken, self.now, 1)

    def test_recall_rechecks_sealed_memory_against_authoritative_receipts(self):
        events = deepcopy(self.audited)
        _append(events, report(candles(74)), "research")
        now = events[-1]["created_ms"]
        for mutation in (lambda rows: rows[0].update(current_regime="DOWN"),
                         lambda rows: rows[0].update(shield_veto=False),
                         lambda rows: rows[0].update(finish_seq=4),
                         lambda rows: rows[2].update(subject_seq=1),
                         lambda rows: rows[2].update(change_pct=20.),
                         lambda rows: rows.insert(0, rows[0]),
                         lambda rows: rows.reverse()):
            broken = deepcopy(events)
            data = broken[-1]["data"]
            frozen = data["frame"]
            mutation(frozen["inputs"]["memory"])
            # Valid local IDs alone cannot prove the represented membership.
            frozen["id"] = identity({k: v for k, v in frozen.items() if k != "id"})
            data["opinions"] = _local(frozen)
            with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                recall(broken, now, 5)
        events[-2]["data"]["records"][-1]["digest"] = "wrong"
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            recall(events, now, 5)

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


class RevisionSeriesTests(unittest.TestCase):
    """Compare the last reviewed pair per closed meeting, not every audit target."""
    @classmethod
    def setUpClass(cls):
        for name in ("socket.socket", "socket.getaddrinfo", "subprocess.Popen"):
            cls.enterClassContext(patch(name, side_effect=AssertionError(name)))
        bars = candles(123)
        for i in range(55, len(bars)):
            price = (106 - (i-55)*.4 if i < 85 else
                     94 + (i-85)*.5 if i < 115 else 109 - (i-115)*.6)
            bars[i].update(open=price+.1, high=price+.2, low=price-.2, close=price)
        cls.bars, cls.events = bars, []
        # Both final opinions change direction. The first one improves,
        # the second worsens. One saved evaluation covers all eight subjects.
        for a, b in ((55, 80), (80, 115)):
            _append(cls.events, report(bars[:a]), "research", "review")
            _append(cls.events, report(bars[:b]), "revise", "review", "finish")
        _append(cls.events, report(bars[:122]), "audit")
        _append(cls.events, report(bars), "research")

    def read(self, events, seq=None):
        before = deepcopy(events)
        with patch("agents.analysis_committee_archive.recorded", wraps=recorded) as calls:
            result = recall_revisions(events, events[-1]["created_ms"], seq or len(events))
        calls.assert_called_once()
        self.assertEqual(before, events)
        self.assertEqual(set(result["agents"]), set(ROLES))
        self.assertNotRegex(json.dumps(result), "PRIVATE_|request_id|digest|opinion_id|evidence|orders|owner")
        for counts in result["agents"].values():
            samples = counts["samples"]
            self.assertEqual(counts["improved"] + counts["worsened"] + counts["tied"], len(samples))
            self.assertEqual(len(samples) + result["unscored"] + counts["neutral"] + counts["unchanged"] +
                             counts["duplicates"] + counts["overlaps"], result["revisions"])
            self.assertEqual(counts["misses"], sum(not x["hit"] for x in samples))
            self.assertTrue(all(x["end_ms"] < result["cutoff_ms"] for x in samples))
        return result

    def test_actual_improvement_and_harm_on_own_publication_windows_with_one_replay(self):
        data = self.read(self.events)
        self.assertEqual((data["meetings"], data["revisions"], data["unscored"]), (2, 2, 0))
        chart = data["agents"]["CHART"]
        self.assertEqual((chart["improved"], chart["worsened"], chart["misses"]), (1, 1, 1))
        self.assertEqual([(r["review_seq"], r["seq"], r["prior_seq"], r["audit_seq"],
                           r["previous"], r["direction"], r["hit"]) for r in chart["samples"]],
                         [(9, 8, 6, 11, "SHORT", "LONG", False), (4, 3, 1, 11, "LONG", "SHORT", True)])
        self.assertEqual([r["start_ms"] for r in chart["samples"]],
                         [self.bars[n]["timestamp_ms"] for n in (116, 81)])
        for name in ("SHIELD", "MEMORY", "QUANT"):
            self.assertEqual(data["agents"][name]["neutral"], 2)
            self.assertEqual(data["agents"][name]["samples"], [])

    def test_cutoff_excludes_same_close_grades_and_later_corruption(self):
        events = deepcopy(self.events[:-1])
        _append(events, report(self.bars[:122]), "research")
        _append(events, report(self.bars), "research")
        early = self.read(events, 12)
        self.assertEqual((early["meetings"], early["unscored"]), (2, 2))
        self.assertFalse(early["agents"]["CHART"]["samples"])
        self.assertEqual(self.read(events)["unscored"], 0)
        events[10]["data"]["records"][0]["digest"] = "0"*64
        self.assertEqual(self.read(events, 12), early)
        with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
            self.read(events)

    def test_missing_revision_cannot_use_review_or_another_grade_and_unfinished_is_excluded(self):
        events = deepcopy(self.events[:-1])
        records = events[-1]["data"]["records"]
        records[:] = [r for r in records if r["seq"] != 3]
        _append(events, report(self.bars), "research")
        doc = self.read(events)
        self.assertEqual(doc["unscored"], 1)
        self.assertEqual([s["seq"] for s in doc["agents"]["CHART"]["samples"]], [8])
        # A second meeting with a scored REVISE and REVIEW but no FINISH.
        events = deepcopy(self.events[:9])
        _append(events, report(self.bars[:122]), "audit")
        _append(events, report(self.bars), "research")
        doc = self.read(events)
        self.assertEqual((doc["meetings"], doc["revisions"], doc["unscored"]), (1, 1, 0))
        self.assertEqual([s["seq"] for s in doc["agents"]["CHART"]["samples"]], [3])

    def test_only_the_immediate_prior_opinion_counts_after_two_revisions(self):
        events = deepcopy(self.events[:4])
        _append(events, report(self.bars[:81]), "revise", "review", "finish")
        _append(events, report(self.bars[:110]), "research", "review", "finish")
        _append(events, report(self.bars[:122]), "audit")
        _append(events, report(self.bars), "research")
        doc = self.read(events)
        self.assertEqual((doc["meetings"], doc["revisions"]), (2, 1))
        chart = doc["agents"]["CHART"]
        self.assertEqual(chart["unchanged"], 1)  # SHORT → SHORT, excluding earlier LONG → SHORT
        self.assertFalse(chart["samples"])

    def test_only_latest_changed_vote_per_role_survives_duplicated_and_overlapping_periods(self):
        # Unit check of the post-verification projection. Prices and eligible
        # votes in the other tests come from full signal and receipt replay.
        def pair(seq, start, role, before, after, move):
            def hit(side):
                return None if side == "WAIT" else move > 0 if side == "LONG" else move < 0
            vote = dict(agent=role, direction=after, hit=hit(after), previous=before, previous_hit=hit(before))
            return seq+1, dict(seq=seq, prior_seq=seq-2, audit_seq=100-seq, rows=[vote], start_ms=start*I,
                               end_ms=(start+6)*I, published_ms=start*I-1, change_pct=move, regime="UP")
        pairs = [pair(3, 55, "CHART", "SHORT", "LONG", 2),
                 pair(8, 61, "CHART", "LONG", "SHORT", 0),
                 pair(13, 64, "CHART", "SHORT", "LONG", 3),
                 pair(18, 67, "CHART", "LONG", "SHORT", 1),
                 pair(23, 67, "CHART", "SHORT", "LONG", 1),
                 pair(28, 68, "CHART", "WAIT", "LONG", 2),
                 pair(33, 69, "CHART", "LONG", "LONG", -1),
                 pair(38, 70, "FLOW", "LONG", "SHORT", 2)]
        doc = revision_effects(reversed(pairs))
        self.assertEqual(doc, revision_effects(pairs))
        chart = doc["CHART"]
        self.assertEqual([row["seq"] for row in chart["samples"]], [23, 8, 3])
        self.assertEqual([chart[k] for k in ("duplicates", "overlaps", "neutral", "unchanged")], [1]*4)
        self.assertEqual([chart[k] for k in ("improved", "worsened", "tied", "misses")], [2, 0, 1, 1])
        self.assertEqual([row["seq"] for row in doc["FLOW"]["samples"]], [38])
        self.assertEqual(doc["FLOW"]["worsened"], 1)


if __name__ == "__main__":
    unittest.main()
