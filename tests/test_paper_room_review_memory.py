"""Private finished-committee recall from real research and audit calculations."""
from copy import deepcopy
from datetime import datetime
import unittest
from unittest.mock import patch

from agents import analysis_team_session as session
from agents.analysis_audit import prepare
from agents.analysis_peer_frame import calculate, first_round
from agents.analysis_review_memory import attach
from agents.analysis_team import Agent, canonical, frame as base_frame
from agents.analysis_team_answers import answer
from agents.analysis_team_context import analyze
from agents.analysis_team_roles import ROLES
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_team_controls import report


def _append(events, market, *actions):
    now = int(datetime.fromisoformat(market["asof"]).timestamp()*1000)
    for action in actions:
        body = dict(action=action, source="BYBIT", close_ms=market["market"]["close_ms"], agent="ALL")
        if action == "consult":
            body.update(agent="CHART", question="PRIVATE_QUESTION")
        if action == "audit":
            data = prepare(events, market, now)
        else:
            with patch.object(session, "first_round", new=_local):
                data = session.research(body, market, events)
        events.append(dict(seq=len(events)+1, kind=action.upper(), created_ms=now, data=data,
                           request_id="PRIVATE_REQUEST", digest="PRIVATE_CHAIN"))


def _local(frozen, compute=calculate, names=None):
    return first_round(frozen, compute, names)


def completed(n=65, *, audited=False):
    events = []
    _append(events, report(candles(n)), "research", "review", "finish")
    if audited:
        _append(events, report(candles(n+7)), "audit")
    return events


def recall(events, bars=None):
    frozen = session.frame(report(candles(80) if bars is None else bars), events=events)
    return analyze(Agent("MEMORY").observe(frozen))


class ReviewMemoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.audited = completed(audited=True)
        cls.pending = cls.audited[:-1]
        cls.later = report(candles(80))

    def test_meeting_number_and_kst_finish_day_match_the_same_frozen_review(self):
        # Both reviews share a UTC date. Only #2 ended *yesterday* in KST.
        bars = candles(80)
        close = int(datetime.fromisoformat("2024-02-29T23:50:00+09:00").timestamp()*1000)
        for i, bar in enumerate(bars):
            bar["timestamp_ms"] = close + (i-65)*I
        events = []
        _append(events, report(bars[:65]), "research", "review", "finish")
        _append(events, report(bars[:72]), "audit")
        _append(events, report(bars[:74]), "research", "review", "finish")
        _append(events, report(bars), "research")
        data = events[-1]["data"]
        original = deepcopy(data)

        def ask(text):
            return answer(data, "MEMORY", text)["answer"]

        for text in ("회의 #2 결과가 맞았어?", "회의 2번 결과", "2번 회의 결과",
                     "15인 회의 #2 결과", "어제 회의 결과", "어제 15인 회의 #2 결과"):
            with self.subTest(text=text):
                reply = ask(text)
                self.assertIn("연구 검토 2번", reply)
                self.assertIn("2024-02-29 23:50:10 KST", reply)
                self.assertIn("평가 기록 4번", reply)
                self.assertIn("2024-02-29 23:55~2024-03-01 00:25 KST", reply)
                self.assertNotIn("연구 검토 6번", reply)
        for text in ("회의 #6 결과가 맞았어?", "오늘 회의 결과", "오늘 15인 회의 #6 결과"):
            with self.subTest(text=text):
                reply = ask(text)
                self.assertIn("연구 검토 6번", reply)
                self.assertIn("2024-03-01 00:35:10 KST", reply)
                self.assertIn("사후 평가가 아직 없어", reply)
                self.assertNotIn("평가 기록 4번", reply)
                self.assertNotIn("%", reply)
        for text in ("지난 회의 #999 결과", "회의 #1 결과", "회의 #4 결과", "회의 #8 결과",
                     "어제 회의 #6 결과", "오늘 회의 #2 결과", "어제 오늘 회의 결과",
                     "2024-02-31 회의 결과", "회의 #2와 #6 비교", "지난 회의 #2.5 결과"):
            with self.subTest(text=text):
                reply = ask(text)
                self.assertNotRegex(reply, r"연구 검토 [0-9]+번|평가 기록 [0-9]+번|%")
                self.assertRegex(reply, "번호|한 개|하나|찾지 못|기간|날짜|확인할 수 없")
        self.assertEqual(data, original)

    def test_first_subsequent_close_before_price_assessment_and_privacy(self):
        prior = deepcopy(self.pending)
        market = report(candles(66))
        frozen = session.frame(market, events=prior)
        self.assertEqual(prior, self.pending)
        rows = frozen["inputs"]["memory"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].keys(), {"kind", "seq", "initial_seq", "finish_seq", "created_ms",
                                         "finished_ms", "source", "symbol", "close_ms", "decision",
                                         "shield_veto", "regime", "current_regime"})
        for name in ROLES.keys() - {"MEMORY"}:
            self.assertNotIn("memory", Agent(name).observe(frozen)["inputs"])
        opinion = first_round(frozen, calculate, ["MEMORY"])[0]
        self.assertEqual((opinion["direction"], opinion["status"]), ("WAIT", "OBSERVED"))
        self.assertNotIn("PRIVATE", canonical(rows))
        self.assertNotIn("confidence", canonical(opinion))
        last = opinion["metrics"]["committee_last"]
        self.assertEqual(last, dict(seq=2, initial_seq=1, finish_seq=3, regime="UP", current_regime="UP",
                                    close_ms=prior[1]["data"]["close_ms"], finished_ms=prior[2]["created_ms"],
                                    decision=prior[1]["data"]["review"]["decision"], shield_veto=True,
                                    audit_seq=None))
        self.assertNotIn("change_pct", last)
        self.assertNotIn("audit_last", opinion["metrics"])
        self.assertEqual(session.frame(market, events=self.audited), frozen)

    def test_join_only_the_exact_review_and_preserve_the_original_measurement(self):
        metrics = recall(self.audited)["metrics"]
        self.assertEqual((metrics["committee_count"], metrics["similar_count"], metrics["closes"]), (1, 1, 1))
        self.assertEqual((metrics["records"], metrics["audit_count"], metrics["audit_windows"]), (2, 2, 1))
        self.assertEqual(metrics["committee_similar"], metrics["committee_last"])
        for key in ("seq", "audit_seq", "start_ms", "end_ms", "change_pct", "regime"):
            self.assertEqual(metrics["committee_last"][key], metrics["audit_last"][key])
        later = list(self.audited)
        _append(later, report(candles(74)), "research", "review", "finish")
        metrics = recall(later)["metrics"]
        self.assertEqual((metrics["committee_count"], metrics["similar_count"]), (2, 2))
        self.assertEqual(metrics["committee_last"]["seq"], 6)
        self.assertIsNone(metrics["committee_last"]["audit_seq"])
        self.assertNotIn("change_pct", metrics["committee_similar"])
        self.assertEqual(metrics["audit_last"]["seq"], 2)

    def test_revision_discards_superseded_review_and_unreviewed_finish(self):
        events = list(self.pending[:2])
        changed = report(candles(66))
        _append(events, changed, "revise")
        unfinished = list(events)
        _append(unfinished, changed, "finish")
        self.assertEqual(recall(unfinished)["status"], "INSUFFICIENT")
        _append(events, changed, "consult", "review", "pause", "resume", "finish")
        metrics = recall(events)["metrics"]
        self.assertEqual(metrics["committee_count"], 1)
        self.assertEqual((metrics["committee_last"]["initial_seq"], metrics["committee_last"]["seq"]), (3, 5))
        self.assertNotIn("PRIVATE", canonical(session.frame(self.later, events=events)["inputs"]["memory"]))
        # An intervening new call cannot complete the previous review.
        restarted = list(self.pending[:2])
        _append(restarted, changed, "research", "finish")
        self.assertEqual(recall(restarted)["status"], "INSUFFICIENT")

    def test_distinct_prior_and_current_regimes_use_closed_prices_only(self):
        events = list(self.audited)
        # The amended candle must not be part of the earlier price assessment.
        bars = candles(80)
        bars[74].update(close=101., low=100.)
        _append(events, report(bars[:75]), "research", "review", "finish")
        mixed = recall(self.pending, bars[:75])["metrics"]
        self.assertEqual((mixed["similar_count"], mixed["committee_last"]["current_regime"]), (0, "RANGE"))
        self.assertNotIn("committee_similar", mixed)
        result = recall(events, bars)["metrics"]
        self.assertEqual((result["committee_count"], result["similar_count"]), (2, 1))
        self.assertEqual(result["committee_last"]["regime"], "RANGE")
        self.assertEqual(result["committee_last"]["current_regime"], "UP")
        self.assertEqual(result["committee_similar"]["seq"], 2)
        self.assertEqual(result["committee_similar"]["audit_seq"], 4)

    def test_incomplete_duplicate_or_invalid_review_is_not_projected(self):
        originals = self.pending
        duplicate = dict(originals[-1], seq=4)
        for malformed in (originals[:1], originals[:2], originals + [duplicate], list(reversed(originals))):
            self.assertEqual(session.frame(self.later, events=malformed), base_frame(self.later))
        for key, value in (("decision", "WAIT"), ("shield_veto", False), ("votes", {}), ("frame_id", "altered")):
            broken = deepcopy(originals)
            broken[1]["data"]["review"][key] = value
            self.assertEqual(session.frame(self.later, events=broken), base_frame(self.later))
        for index, field, value in [(0, "source", "CSV"), (1, "initial_seq", True),
                                    (2, "source", "CSV"), (2, "initial_seq", 2), (2, "asof", "forged")]:
            broken = deepcopy(originals)
            broken[index]["data"][field] = value
            self.assertEqual(session.frame(self.later, events=broken), base_frame(self.later))
        # A late finish is valid, a late review is not eligible for grading.
        late = originals[1]["data"]["close_ms"] + I
        self.assertEqual(recall([*originals[:2], dict(originals[2], created_ms=late)])["status"], "OBSERVED")
        self.assertEqual(recall([originals[0], dict(originals[1], created_ms=late),
                                 dict(originals[2], created_ms=late)])["status"], "INSUFFICIENT")

    def test_cutoff_and_older_frames_do_not_change(self):
        cutoff = self.later["market"]["close_ms"]
        for finish in (cutoff, cutoff+1):
            events = [*self.pending[:-1], dict(self.pending[-1], created_ms=finish)]
            self.assertEqual(session.frame(self.later, events=events), base_frame(self.later))
        for state in ("HISTORY", "DELAYED"):
            self.assertNotIn("memory", session.frame(dict(self.later, status=state),
                                                     events=self.audited)["inputs"])
        old = base_frame(self.later, events=self.audited)
        before = first_round(old, calculate, ["MEMORY"])[0]
        self.assertNotIn("committee_count", before["metrics"])
        _ = session.frame(self.later, events=self.audited)
        self.assertEqual(first_round(old, calculate, ["MEMORY"])[0], before)

    def test_shape_conflicts_replay_and_single_candle_reconvening(self):
        frozen = session.frame(self.later, events=self.pending)
        obs = Agent("MEMORY").observe(frozen)
        row, = obs["inputs"]["memory"]
        def projected(*items):
            return analyze(dict(obs, inputs={"memory": list(items)}))
        for bad in (dict(extra="PRIVATE"), dict(issued=1), dict(finish_seq=2), dict(initial_seq=True),
                    dict(source="CSV"), dict(symbol="ETHUSDT"), dict(regime="FAKE"), dict(current_regime=None),
                    dict(finished_ms=obs["close_ms"]), dict(shield_veto=1), dict(shield_veto=False),
                    dict(decision="LONG")):
            self.assertEqual(projected(dict(row, **bad))["status"], "INSUFFICIENT")
        self.assertEqual(projected(row, row), projected(row))
        self.assertEqual(projected(row, dict(row, regime="DOWN"))["status"], "ERROR")
        stored = session.frame(self.later, events=self.audited)
        for index in range(3):
            audited = Agent("MEMORY").observe(stored)
            audited["inputs"]["memory"][index]["regime"] = "DOWN"
            self.assertEqual(analyze(audited)["status"], "ERROR")
        repeated = list(self.pending)
        _append(repeated, report(candles(65)), "research", "review", "finish")
        metrics = recall(repeated)["metrics"]
        self.assertEqual((metrics["committee_count"], metrics["closes"]), (2, 1))

    def test_combined_memory_is_bounded_and_attaching_does_not_change_other_fields(self):
        frozen = base_frame(self.later)
        original = deepcopy(frozen)
        seqs = list(range(1, 101))
        frozen["inputs"]["memory"] = [dict(kind="SUBMIT", seq=i, created_ms=self.pending[0]["created_ms"]-I,
                                           close_ms=self.pending[0]["data"]["close_ms"]-I, decision="WAIT",
                                           source="BYBIT", symbol="BTCUSDT") for i in seqs]
        events = deepcopy(self.pending)
        for event in events:
            event["seq"] += 100
            if "initial_seq" in event["data"]:
                event["data"]["initial_seq"] += 100
        attach(frozen, events)
        attach(frozen, events)
        rows = frozen["inputs"].pop("memory")
        self.assertEqual((len(rows), rows[0]["seq"], rows[-1]["seq"]), (100, 2, 102))
        self.assertEqual(frozen, original)


if __name__ == "__main__":
    unittest.main()
