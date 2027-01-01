"""Full owner audit history over independently calculated local committee records."""
from copy import deepcopy
from hashlib import sha256
import json
from unittest import TestCase
from unittest.mock import patch

from agents.analysis_audit import audit_history, prepare, recorded, submission_anchors, submission_evidence, summary
from agents.analysis_desk_evidence import NAMES
from agents.analysis_desk_store import _active, _analyze
from agents.analysis_paper_session import attach_check
from agents.analysis_team import canonical, identity
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_audit_score import fixture
    from .test_paper_room_review_memory import _append
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_audit_score import fixture
    from test_paper_room_review_memory import _append
    from test_paper_room_team_controls import report


def _committee(events, market):
    close = market["market"]["close_ms"]
    for action in ("convene", "submit"):
        seq = len(events)+1
        body = dict(action=action, source="BYBIT", agent="ALL", close_ms=close, request_id=f"{seq:032x}")
        data = _analyze(body, market, _active(events))
        if action == "submit":
            attach_check(data, market, events, close+10_000)
            data["audit_bars"] = deepcopy(market["market"]["bars"][-55:])
        events.append(dict(seq=seq, kind=action.upper(), created_ms=close+10_000, data=data,
                           request_id="PRIVATE_REQUEST", digest="PRIVATE_JOURNAL"))


def _grade(events, market):
    now = market["market"]["close_ms"]+10_000
    receipt = prepare(events, market, now)
    events.append(dict(seq=len(events)+1, kind="AUDIT", created_ms=now, data=deepcopy(receipt)))
    return len(receipt["records"])


class AuditHistoryTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(patch("socket.socket", side_effect=AssertionError("offline only")))
        cls.enterClassContext(patch("subprocess.Popen", side_effect=AssertionError("local calculations only")))
        cls.bars = candles(92)
        cls.no_orders = []
        for count in range(55, 86):
            _committee(cls.no_orders, report(cls.bars[:count]))
        cls.final = report(cls.bars)
        cls.now = cls.final["market"]["close_ms"]+10_000
        cls.scored = deepcopy(cls.no_orders)
        cls.batches = [_grade(cls.scored, cls.final) for _ in range(2)]

    def document(self, events, now):
        before = canonical(events)
        result = audit_history(events, now)
        self.assertEqual(canonical(events), before)
        self.assertEqual(result.keys(), {"asof_ms", "audit"})
        self.assertEqual(result["asof_ms"], now)
        audit = result["audit"]
        self.assertTrue(audit["paper_only"])
        self.assertFalse(audit["orders_enabled"] or audit["used_for_book"])
        self.assertEqual(audit["total"], len(audit["items"]))
        self.assertEqual(dict(audit, items=audit["items"][:30]), summary(events, now))
        text = canonical(result)
        for private in ("PRIVATE_", "request_id", "digest", "audit_bars", "discussion", "paper_check",
                        "meeting_id", "question", "input_ids", "opinions", "settlement_id"):
            self.assertNotIn(private, text)
        return audit

    def rejected(self, events, now):
        for read in (audit_history, summary):
            with self.subTest(read=read.__name__), self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                read(events, now)

    def test_thirty_one_unentered_meetings_recover_every_signal_and_price_window(self):
        self.assertEqual(self.batches, [24, 7])
        self.assertEqual({e["kind"] for e in self.scored}, {"CONVENE", "SUBMIT", "AUDIT"})
        audit = self.document(self.scored, self.now)
        self.assertEqual((audit["total"], audit["scored"], audit["pending"]), (31, 31, 0))
        self.assertEqual([r["seq"] for r in audit["items"]], list(range(62, 0, -2)))
        self.assertEqual(audit["items"], list(reversed(recorded(self.scored))))
        self.assertEqual((audit["statistics"]["windows"], audit["statistics"]["overlaps"]), (31, 30))
        self.assertEqual({a["agent"] for a in audit["statistics"]["agents"]}, set(NAMES))
        for idx, result in enumerate(reversed(audit["items"])):
            self.assertEqual(result["audit_seq"], 63 if idx < 24 else 64)
            self.assertEqual([r["agent"] for r in result["rows"]], list(NAMES))
            self.assertEqual(result["open"], self.bars[idx+56]["open"])
            self.assertEqual(result["close"], self.bars[idx+61]["close"])
            original = self.scored[result["seq"]-1]["data"]["rows"]
            for row in result["rows"]:
                self.assertEqual(row["reference"], identity(original[row["agent"]]))
                if row["direction"] == "WAIT":
                    self.assertIsNone(row["hit"])
        self.assertEqual(audit["items"][-1]["decision"], "LONG")
        self.assertIn("WAIT", {r["decision"] for r in audit["items"]})

    def test_first_batch_does_not_hide_ungraded_rows_or_remaining_ready_work(self):
        first = self.document(self.scored[:-1], self.now)
        self.assertEqual((first["scored"], first["pending"]), (24, 7))
        self.assertEqual([r["status"] for r in first["items"]], ["READY"]*7+["SCORED"]*24)
        self.assertEqual(first["items"][-1]["seq"], 2)
        self.assertNotIn("rows", first["items"][0])
        self.assertNotIn("change_pct", first["items"][0])

    def test_submission_evidence_reopens_the_original_seven_beyond_recent_history(self):
        before = canonical(self.scored)
        oldest = audit_history(self.scored, self.now)["audit"]["items"][-1]
        doc = submission_evidence(self.scored, self.now, 2)
        data = self.scored[1]["data"]
        self.assertEqual(doc.keys(), {"seq", "audit_seq", "asof_ms", "close_ms", "published_ms", "rows", "discussion"})
        self.assertEqual(doc["asof_ms"], self.now)
        for k in ("seq", "audit_seq", "close_ms", "published_ms"):
            self.assertEqual(doc[k], oldest[k])
        self.assertEqual(doc["discussion"], data["discussion"])
        self.assertEqual(list(doc["rows"]), list(NAMES))
        for vote in oldest["rows"]:
            name = vote["agent"]
            raw = doc["rows"][name]
            self.assertEqual(json.loads(raw), data["rows"][name])
            self.assertEqual(sha256(raw.encode()).hexdigest(), vote["reference"])
        for private in ("PRIVATE_", "request_id", "meeting_id", "audit_bars", "paper_check", "digest",
                        "question", "answer", "timestamp_ms", "quote_id", "settlement_id"):
            self.assertNotIn(private, canonical(doc))
        doc["discussion"][0]["text"] = "local edit"
        self.assertEqual(canonical(self.scored), before)

    def test_ungraded_original_survives_paging_maturity_and_price_gaps(self):
        events = self.no_orders
        before = canonical(events)
        history = audit_history(events, self.now)
        self.assertNotIn(2, [r["seq"] for r in summary(events, self.now)["items"]])
        self.assertEqual(history["audit"]["items"][-1]["status"], "READY")
        anchors = submission_anchors(events, history)
        self.assertEqual([a["seq"] for a in anchors], list(range(62, 0, -2)))
        self.assertEqual(anchors, submission_anchors(self.scored, audit_history(self.scored, self.now)))
        pending = submission_evidence(events[:2], events[1]["created_ms"], 2, ungraded=True)
        ready = submission_evidence(events, self.now, 2, ungraded=True)
        scored = submission_evidence(self.scored, self.now, 2)
        self.assertEqual(ready, dict(pending, asof_ms=self.now))
        self.assertEqual(ready, dict(scored, audit_seq=None))
        self.assertEqual(len(ready["rows"]), 7)
        self.assertEqual(len(ready["discussion"]), 13)
        values = [2, ready["close_ms"], ready["published_ms"], *ready["rows"].values()]
        values.extend([line["agent"], line["target"], line["text"]] for line in ready["discussion"])
        self.assertEqual(anchors[-1], dict(seq=2, digest=identity(values)))
        self.assertEqual(canonical(events), before)
        self.assertNotIn("change_pct", ready)
        for invalid, flag in ((events, False), (self.scored, True), (events, 1), (events, None)):
            with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                submission_evidence(invalid, self.now, 2, ungraded=flag)

    def test_ungraded_original_checks_saved_bars_rows_and_full_challenge(self):
        events = []
        for _ in range(2):
            _committee(events, report(self.bars[:55]))
        doc = submission_evidence(events, self.now, 4, ungraded=True)
        refs = submission_anchors(events, audit_history(events, self.now))
        self.assertNotEqual(refs[0]["digest"], refs[1]["digest"])
        for seq in (1, 3, 5, True, 2.0, "2", 0, -1):
            with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                submission_evidence(events, self.now, seq, ungraded=True)
        for mutate in (lambda e: e["data"].pop("audit_bars"),
                       lambda e: e["data"]["discussion"][6].update(text=e["data"]["discussion"][6]["text"]+"?"),
                       lambda e: e["data"]["rows"]["ECHO"]["metrics"].update(private="injected"),
                       lambda e: e["data"].update(source="CSV", status="HISTORY"),
                       lambda e: e.update(created_ms=e["data"]["close_ms"]+I)):
            damaged = deepcopy(events)
            mutate(damaged[1])
            with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                submission_evidence(damaged[:2], self.now, 2, ungraded=True)
            if damaged[1]["created_ms"] <= damaged[2]["created_ms"]:
                self.assertEqual(submission_evidence(damaged, self.now, 4, ungraded=True), doc)

    def test_submission_evidence_requires_exact_scored_sequence_and_matching_debate(self):
        events = []
        for _ in range(2):
            _committee(events, report(self.bars[:55]))
        self.assertEqual(_grade(events, self.final), 2)
        first, second = [submission_evidence(events, self.now, seq) for seq in (2, 4)]
        self.assertEqual(second, dict(first, seq=4))

        def reject(rows, seq=2, now=self.now):
            with self.assertRaisesRegex(ValueError, "^AUDIT_MISMATCH$"):
                submission_evidence(rows, now, seq)

        for bad in (0, True, -1, 1, "2", 2.0, 5, 6):
            reject(events, bad)
        reject(events[:-1])
        reject(events, now=self.now-1)
        damaged = deepcopy(events)
        damaged[1]["data"]["discussion"][0]["text"] = "PRIVATE_INJECTED"
        reject(damaged)
        self.assertEqual(submission_evidence(damaged, self.now, 4), second)
        damaged = deepcopy(events)
        damaged[1]["data"]["rows"]["ORBIT"]["metrics"]["private"] = "PRIVATE_INJECTED"
        reject(damaged)
        damaged = deepcopy(events)
        damaged[-1]["data"]["records"][1]["digest"] = "0"*64
        reject(damaged)

    def test_team_original_revision_both_reviews_and_questions_are_separated(self):
        events = []
        _append(events, report(self.bars[:55]), "research", "consult", "review")
        _append(events, report(self.bars[:56]), "revise", "review", "finish")
        _committee(events, report(self.bars[:56]))
        self.assertEqual(_grade(events, self.final), 5)
        audit = self.document(events, self.now)
        self.assertEqual([r["seq"] for r in audit["items"]], [8, 5, 4, 3, 1])
        legacy, second, revision, first, original = audit["items"]
        self.assertEqual([r["kind"] for r in audit["items"]],
                         ["SUBMIT", "REVIEW", "REVISE", "REVIEW", "RESEARCH"])
        self.assertEqual([len(r["rows"]) for r in audit["items"]], [7, 0, 15, 0, 15])
        self.assertEqual((first["prior_seq"], revision["prior_seq"], second["prior_seq"]), (1, 1, 4))
        self.assertEqual(legacy["end_ms"], revision["end_ms"])
        self.assertEqual(revision["start_ms"], original["start_ms"]+I)
        self.assertEqual((audit["statistics"]["windows"], audit["statistics"]["overlaps"]), (2, 1))
        for item in (original, revision):
            rows = events[item["seq"]-1]["data"]["opinions"]
            self.assertEqual({r["agent"]: r["reference"] for r in item["rows"]},
                             {r["agent"]: r["opinion_id"] for r in rows})
        self.assertEqual({r["agent"]: r["previous"] for r in revision["rows"]},
                         {r["agent"]: r["direction"] for r in original["rows"]})

    def test_before_and_at_maturity_and_recording_millisecond(self):
        empty = self.document([], self.now)
        self.assertEqual((empty["items"], empty["pending"], empty["scored"]), ([], 0, 0))
        end = self.final["market"]["close_ms"]
        early = self.document(self.no_orders, end-1)
        self.assertEqual(early["pending"], 31)
        self.assertEqual([r["status"] for r in early["items"]], ["PENDING"]+["READY"]*30)
        ready = self.document(self.no_orders, end)
        self.assertEqual({r["status"] for r in ready["items"]}, {"READY"})
        self.assertTrue(all("audit_seq" not in r for r in ready["items"]))
        self.rejected(self.scored, self.now-1)
        self.assertEqual(audit_history(self.scored, self.now)["audit"]["scored"], 31)

    def test_shared_window_matures_before_its_score_becomes_knowable(self):
        events = []
        market = report(self.bars[:55])
        _committee(events, market)
        _append(events, market, "research", "review", "finish")
        self.assertEqual(_grade(events, report(self.bars[:62])), 3)
        saved = events[-1]["created_ms"]
        before = self.document(events[:-1], saved-1)
        self.assertEqual([item["status"] for item in before["items"]], ["READY"]*3)
        self.assertEqual(before["statistics"], dict(agents=[], windows=0, overlaps=0))
        self.rejected(events, saved-1)
        at = self.document(events, saved)
        self.assertEqual([item["kind"] for item in at["items"]], ["REVIEW", "RESEARCH", "SUBMIT"])
        self.assertEqual([item["recorded_ms"] for item in at["items"]], [saved]*3)
        self.assertEqual((at["scored"], at["pending"], at["statistics"]["windows"]), (3, 0, 1))
        self.assertEqual(summary(events, saved+1), at)

    def test_legacy_and_ineligible_signals_have_reasons_without_invented_grades(self):
        current = fixture(candles())[1]
        archived = fixture(candles(), source="CSV")[1]
        older = deepcopy(current)
        del older["data"]["audit_bars"]
        invalid = deepcopy(current)
        invalid["data"]["rows"]["COMMANDER"]["result"] = "PRIVATE_FORGED"
        late = dict(current, created_ms=current["data"]["close_ms"]+I)
        events = [dict(event, seq=i) for i, event in enumerate((archived, older, invalid, late), 1)]
        audit = self.document(events, self.now)
        self.assertEqual([r["status"] for r in audit["items"]], ["LATE", "INVALID", "UNPINNED", "ARCHIVE"])
        self.assertEqual((audit["total"], audit["pending"], audit["scored"]), (4, 0, 0))
        self.assertEqual(audit["statistics"]["windows"], 0)
        self.assertTrue(all({"audit_seq", "rows", "change_pct"}.isdisjoint(r) for r in audit["items"]))

    def test_future_or_impossible_journal_order_and_invalid_clock_rejected(self):
        for now in (False, None, "now", 0, -1, float(self.now), 2**53):
            with self.subTest(now=now):
                self.rejected([], now)
        first, second = self.no_orders[:2]
        self.rejected([dict(first, created_ms=self.now+1)], self.now)
        self.rejected([first, dict(second, created_ms=first["created_ms"]-1)], self.now)
        for bad in (dict(first, seq=True), dict(first, seq=2), dict(first, created_ms=False)):
            self.rejected([bad], self.now)
        self.rejected([first, first], self.now)
        # Even a future non-subject must not be silently skipped.
        self.rejected([first, second, dict(seq=3, kind="ASK", created_ms=self.now+1, data={})], self.now)

    def test_corrupt_oldest_receipt_and_duplicate_assessment_reject_entire_history(self):
        changed = deepcopy(self.scored)
        changed[-2]["data"]["records"][0]["digest"] = "0"*64
        self.rejected(changed, self.now)
        changed = deepcopy(self.scored)
        changed[1]["data"]["audit_bars"][0]["volume"] += 1
        changed[1]["data"]["rows"]["COMMANDER"]["result"] = "PRIVATE_FORGED"
        self.rejected(changed, self.now)
        self.rejected([*self.scored, dict(self.scored[-1], seq=65)], self.now)
