"""Descriptive forward evidence stays out of voting, private positions and earlier rounds."""
from copy import deepcopy
from datetime import datetime, timezone
import unittest
from unittest.mock import patch

from agents import analysis_team_session as session
from agents.analysis_audit import prepare, recorded
from agents.analysis_audit_score import score
from agents.analysis_audit_stats import project, statistics
from agents.analysis_desk_evidence import run
from agents.analysis_team import Agent, calculate, canonical, first_round, frame
from agents.analysis_team_answers import answer
from agents.analysis_team_context import analyze
from agents.analysis_team_review import review
from agents.analysis_team_roles import ROLES
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_personal_memory import example, memory
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_personal_memory import example, memory
    from test_paper_room_team_controls import report


def sample(seq, *, offset=0, side="LONG", hit=True, previous=None, prior_hit=None,
           kind="RESEARCH", regime="UP", agent="ATLAS"):
    start = 1_700_000_100_000 + offset * I
    row = dict(agent=agent, status="OBSERVED", direction=side, hit=hit,
               previous=previous, previous_hit=prior_hit)
    return dict(seq=seq, kind=kind, source="BYBIT", start_ms=start, end_ms=start+6*I,
                status="SCORED", regime=regime, rows=[row] if kind != "REVIEW" else [])


class AuditStatisticsTests(unittest.TestCase):
    def test_only_scored_records_contribute_and_the_chair_never_votes_twice(self):
        excluded = [dict(status=s) for s in ("LATE", "PENDING", "INVALID", "ARCHIVE", "UNPINNED")]
        self.assertEqual(statistics(excluded), dict(agents=[], windows=0, overlaps=0))
        self.assertEqual(statistics([sample(1, kind="REVIEW")]), dict(agents=[], windows=1, overlaps=0))

    def test_first_vote_including_abstention_wins_and_identical_names_stay_separate(self):
        records = [sample(3), sample(4, kind="SUBMIT"), sample(2, kind="SUBMIT", side="SHORT", hit=False),
                   sample(1, side="WAIT", hit=None), sample(5, agent="CHART")]
        before = deepcopy(records)
        results = statistics(records)
        self.assertEqual(statistics(records[::-1]), results)
        self.assertEqual(records, before)
        self.assertEqual((results["windows"], results["overlaps"]), (1, 0))
        groups = {(a["group"], a["agent"]): a for a in results["agents"]}
        team = groups["TEAM", "ATLAS"]
        legacy = groups["V26", "ATLAS"]
        self.assertEqual((team["abstained"], team["samples"], team["duplicates"]), (1, 0, 1))
        self.assertEqual((legacy["misses"], legacy["hits"], legacy["duplicates"]), (1, 0, 1))
        self.assertEqual(groups["TEAM", "CHART"]["hits"], 1)

    def test_revision_comparison_requires_two_directional_opinions_on_the_new_window(self):
        records = [
            sample(1, offset=0),
            sample(2, offset=1, kind="REVISE", previous="SHORT", prior_hit=False),
            sample(3, offset=2, kind="REVISE", previous="LONG", prior_hit=True, side="SHORT",
                   hit=False, regime="DOWN"),
            sample(4, offset=8, kind="REVISE", previous="WAIT", regime="RANGE"),
            sample(5, offset=14, kind="REVISE", previous="LONG", prior_hit=True, side="WAIT", hit=None),
            sample(6, offset=2, kind="REVIEW"),
        ]
        results = statistics(records)
        self.assertEqual((results["windows"], results["overlaps"]), (5, 2))
        agent, = results["agents"]
        self.assertEqual((agent["improved"], agent["worsened"]), (1, 1))
        self.assertEqual((agent["samples"], agent["hits"], agent["misses"], agent["abstained"]), (4, 3, 1, 1))
        self.assertEqual(agent["regimes"], {"UP": dict(samples=2, hits=2), "DOWN": dict(samples=1, hits=0),
                                            "RANGE": dict(samples=1, hits=1)})


class AuditMemoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        earlier = report(candles(65))
        frozen = frame(earlier)
        opinions = first_round(frozen, calculate)
        base = dict(agent="ALL", source="BYBIT", close_ms=frozen["close_ms"], asof=earlier["asof"])
        start = frozen["asof_ms"]
        initial = dict(seq=1, kind="RESEARCH", created_ms=start,
                       data=dict(base, frame=frozen, opinions=opinions))
        chair = dict(seq=2, kind="REVIEW", created_ms=start+1000,
                     data=dict(base, initial_seq=1, review=review(opinions)))
        future = candles(72)[66:72]
        now = datetime.fromtimestamp((future[-1]["timestamp_ms"]+I)/1000, timezone.utc)
        cls.recorded = int(now.timestamp()*1000) + 10000
        receipt = prepare([initial, chair], report(candles(72)), cls.recorded)
        cls.events = [initial, chair, dict(seq=3, kind="AUDIT", created_ms=cls.recorded, data=receipt)]
        by_seq = {e["seq"]: e for e in cls.events}
        cls.scored = [dict(score(e, by_seq, future, now=now), audit_seq=3, recorded_ms=cls.recorded)
                      for e in (initial, chair)]
        cls.report = report(candles(80))
        cls.cutoff = cls.report["market"]["close_ms"]
        cls.rows = list(project(cls.scored, cls.cutoff))

    def observed(self, records):
        obs = Agent("MEMORY").observe(frame(self.report))
        obs["inputs"]["memory"] = records
        return obs

    def round_with(self, events, market=None):
        frozen = frame(market or self.report, events=events)
        return dict(frame=frozen, opinions=first_round(frozen, calculate))

    def test_original_fifteen_votes_and_chair_outcome_share_one_price_window(self):
        results = statistics(self.scored)
        self.assertEqual((results["windows"], results["overlaps"]), (1, 0))
        self.assertEqual({r["agent"] for r in results["agents"]}, set(ROLES))
        self.assertTrue(all(a["samples"] + a["abstained"] == 1 for a in results["agents"]))
        self.assertEqual(len(self.rows), 2)
        outcome = analyze(self.observed(self.rows))
        self.assertEqual(outcome["direction"], "WAIT")
        self.assertEqual(outcome["status"], "OBSERVED")
        metrics = outcome["metrics"]
        self.assertEqual((metrics["audit_count"], metrics["audit_windows"], metrics["audit_overlaps"]), (2, 1, 0))
        self.assertNotIn("paper_last", metrics)
        latest = metrics["audit_last"]
        for field in latest:
            self.assertEqual(latest[field], self.scored[1][field])
        self.assertIn("가중치", outcome["counter"][-1])

    def test_projection_does_not_disclose_other_agents_or_untrusted_fields(self):
        noisy = [dict(r, question="비공개", bars=["private"], owner="private") for r in self.scored]
        self.assertEqual(list(project(noisy, self.cutoff)), self.rows)
        for token in ("비공개", "private", "rows", "reference", "CHART", "opinions"):
            self.assertNotIn(token, canonical(self.rows))
        for change in (dict(source="CSV"), dict(status="PENDING"), dict(kind="RUN"),
                       dict(recorded_ms=self.cutoff), dict(decision="TRADE")):
            self.assertFalse(list(project([dict(self.scored[0], **change)], self.cutoff)))

    def test_replay_rechecks_times_scope_change_and_linkage(self):
        row, chair = self.rows
        obs = self.observed([row])
        self.assertEqual(analyze(dict(obs, asof_ms=row["created_ms"]))["status"], "INSUFFICIENT")
        for change in (dict(source="CSV"), dict(status="HISTORY"), dict(symbol="ETHUSDT")):
            self.assertEqual(analyze(dict(obs, **change))["status"], "INSUFFICIENT")
        for change in (dict(subject_seq=True), dict(subject_seq=row["seq"]), dict(source="CSV"),
                       dict(created_ms=self.cutoff), dict(created_ms=row["end_ms"]-1), dict(close_ms=self.cutoff),
                       dict(start_ms=row["start_ms"]-I), dict(end_ms=row["end_ms"]+I),
                       dict(published_ms=row["start_ms"]), dict(decision="SHORT"), dict(regime="UNKNOWN"),
                       dict(change_pct=row["change_pct"] + .01), dict(open=0), dict(close=float("inf")),
                       dict(question="private")):
            with self.subTest(change=change):
                self.assertEqual(analyze(self.observed([dict(row, **change)]))["status"], "INSUFFICIENT")
        self.assertEqual(analyze(self.observed([row, chair, row])), analyze(self.observed([row, chair])))
        for conflict in (dict(chair, subject_seq=row["subject_seq"]), dict(chair, created_ms=chair["created_ms"]+1)):
            self.assertEqual(analyze(self.observed([row, conflict]))["status"], "ERROR")

    def test_frame_reads_only_the_earlier_journal_and_does_not_change_personal_pnl(self):
        sub, sync = example(4, self.cutoff-I)
        previous = frame(self.report, events=[sub, sync])
        late = dict(seq=9, kind="AUDIT", data={}, created_ms=self.cutoff)
        with patch("agents.analysis_audit.recorded", wraps=recorded) as read:
            self.assertEqual(frame(self.report, events=[sub, sync, late]), previous)
            for state in ("DELAYED", "HISTORY"):
                self.assertNotIn("memory", frame(dict(self.report, status=state), events=self.events)["inputs"])
            read.assert_not_called()
            earliest = [*self.events, sub, sync]
            frozen = frame(self.report, events=[*earliest, late])
            read.assert_called_once_with(earliest)
        self.assertEqual(frozen["inputs"]["memory"][:2], self.rows)
        self.assertEqual(memory(frozen)["metrics"]["paper_last"], memory(previous)["metrics"]["paper_last"])
        self.assertEqual(memory(frozen)["metrics"]["audit_count"], 2)
        for name in ROLES.keys() - {"MEMORY"}:
            self.assertNotIn("memory", Agent(name).observe(frozen)["inputs"])

    def test_tampered_assessment_is_never_used_and_late_receipts_do_not_affect_an_earlier_frame(self):
        changed = deepcopy(self.events)
        changed[-1]["data"]["records"][0]["bars"][-1]["close"] -= .01
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            frame(self.report, events=changed)
        earlier = report(candles(72))
        self.assertEqual(frame(earlier), frame(earlier, events=changed))

    def test_non_directional_assessment_and_personal_cost_questions_cite_distinct_outcomes(self):
        data = self.round_with(self.events)
        # A price receipt may precede FINISH. Query the next day's memory
        # about the actual KST finish day, not today's unfinished review.
        finish = session.research(dict(action="finish", source="BYBIT",
                                       close_ms=self.events[0]["data"]["close_ms"]), None, self.events)
        ended = [*self.events, dict(seq=4, kind="FINISH", created_ms=self.recorded+1000, data=finish)]
        tomorrow = candles(80)
        for bar in tomorrow:
            bar["timestamp_ms"] += 86_400_000
        frozen = session.frame(report(tomorrow), events=ended)
        later = dict(frame=frozen, opinions=first_round(frozen, calculate))
        self.assertIn("연구 검토 2번", answer(later, "MEMORY", "어제 회의 결과가 맞았어?")["answer"])
        for source, question in ((later, "어제 회의 결과가 맞았어?"), (data, "지난 회의 결과가 맞았어?"),
                                 (data, "사후 평가해줘"), (data, "적중했어?")):
            response = answer(source, "MEMORY", question)["answer"]
            self.assertIn("평가 기록 3번 · 원본 2번", response)
            self.assertIn("5분봉 6개", response)
            self.assertIn("적중 여부를 판정하지 않습니다", response)
            self.assertIn("투표 가중치", response)
            self.assertNotIn("모의 청산 결과가 없어", response)
        self.assertIn("기간 전체의 집계는 없습니다", answer(data, "MEMORY", "어제 맞았어?")["answer"])
        private = example(4, self.cutoff-I)
        legacy = self.round_with(private)
        self.assertIn("검증된 사후 평가가 없어", answer(legacy, "MEMORY", "맞았어?")["answer"])
        together = self.round_with([*self.events, *private])
        for original in (legacy, together):
            response = answer(original, "MEMORY", "개인 모의 청산 손실과 비용은?")["answer"]
            self.assertIn("비용 후 -1.5", response)
            self.assertNotIn("적중 여부", response)
            self.assertNotIn("BTC 가격이", response)

    def test_dated_meeting_requires_finish_even_when_a_price_receipt_exists(self):
        frozen = session.frame(self.report, events=self.events)
        current = dict(frame=frozen, opinions=first_round(frozen, calculate))
        self.assertIn("평가 기록 3번", answer(current, "MEMORY", "사후 평가해줘")["answer"])
        for question in ("어제 회의 결과가 맞았어?", "오늘 회의 결과는?", "회의 #2가 맞았어?"):
            response = answer(current, "MEMORY", question)["answer"]
            self.assertIn("찾지 못했습니다", response)
            self.assertNotRegex(response, "원본 2번|평가 기록 3번|%")

    def test_submitted_long_direction_checked_against_rising_and_falling_windows(self):
        signal = report(candles(55))
        close = signal["market"]["close_ms"]
        data = dict(source="BYBIT", symbol="BTCUSDT", status="CURRENT", asof=signal["asof"], close_ms=close,
                    rows=run(signal["market"], "ALL"), audit_bars=signal["market"]["bars"])
        self.assertEqual(data["rows"]["COMMANDER"]["decision"], "LONG")
        submission = dict(seq=1, kind="SUBMIT", created_ms=close+12000, data=data)
        for decline in (False, True):
            later = candles(62)
            if decline:
                later[-1].update(close=later[56]["open"]-.1, low=later[56]["open"]-.2)
            now = close + 7*I + 12000
            audit = dict(seq=2, kind="AUDIT", created_ms=now, data=prepare([submission], report(later), now))
            original = self.round_with([submission, audit], report(later + candles(80)[62:]))
            response = answer(original, "MEMORY", "예측 결과가 맞았어?")["answer"]
            self.assertIn("원본 1번(상승)", response)
            self.assertIn("일치하지 않았습니다" if decline else "일치했습니다", response)
            self.assertNotIn("개인 모의 청산", response)

    def test_only_latest_hundred_compact_records_survive_batch_projection(self):
        scored = [dict(self.scored[0], seq=i, audit_seq=110+(i-1)//24,
                       recorded_ms=self.recorded+(i-1)//24) for i in range(1, 104)]
        with patch("agents.analysis_audit.recorded", return_value=scored[::-1]):
            frozen = frame(self.report, events=self.events)
        self.assertEqual([r["subject_seq"] for r in frozen["inputs"]["memory"]], list(range(4, 104)))
        self.assertEqual(memory(frozen)["metrics"]["audit_windows"], 1)
