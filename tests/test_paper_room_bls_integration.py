"""US monthly releases enter only the research round that received them."""
from copy import deepcopy
import json
from subprocess import TimeoutExpired
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_bls, analysis_rates, analysis_team as team
from agents import analysis_team_session as session, analysis_treasury
from agents.analysis_app import _analysis_response
from agents.analysis_audit_score import target
from agents.analysis_bls_evidence import fact
from agents.analysis_research_evidence import project
from agents.analysis_team_answers import answer
from agents.analysis_team_review import review
from agents.analysis_team_scene import scene
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_bls import CPI, JOBS
    from .test_paper_room_rates import sample as fed
    from .test_paper_room_team_controls import report
    from .test_paper_room_treasury import CLOSE, sample
else:
    from test_paper_room import candles
    from test_paper_room_bls import CPI, JOBS
    from test_paper_room_rates import sample as fed
    from test_paper_room_team_controls import report
    from test_paper_room_treasury import CLOSE, sample


def nova(data):
    return next(r for r in data["opinions"] if r["agent"] == "NOVA")


class ReleaseRound(TestCase):
    def setUp(self):
        bars = candles(200)
        for i, bar in enumerate(bars):
            bar["timestamp_ms"] = CLOSE - (len(bars)-i)*I
        self.old = report(bars)
        self.sources = {key: analysis_bls.parse(key, body, received_ms=CLOSE+5_000,
                                                close_ms=CLOSE, asof_ms=CLOSE+10_000)
                        for key, body in (("cpi", CPI), ("empsit", JOBS))}
        self.coverage = dict(close_ms=CLOSE, collecting=False, cpi="READY", empsit="READY")
        self.current = dict(self.old, sources=self.sources, source_coverage=self.coverage)
        self.body = dict(action="research", agent="ALL", source="BYBIT", close_ms=CLOSE)

    def test_unchanged_legacy_frame_and_optional_strict_clock(self):
        before = session.frame(self.old)
        for header in ({}, None, dict(cpi="READY", empsit="READY"), dict(self.coverage, close_ms=CLOSE-I),
                       dict(self.coverage, collecting=1), dict(self.coverage, cpi="INVALID", empsit="FAILED")):
            view = dict(self.current, source_coverage=header)
            self.assertEqual(before, session.frame(view))
        for key, other in (("cpi","empsit"), ("empsit","cpi")):
            for replacement in (dict(self.sources[key], received_ms=CLOSE+10_001),
                                dict(self.sources[key], received_ms=CLOSE-7_200_000),
                                self.sources[other], dict(self.sources[key], unknown="secret")):
                view = dict(self.current, sources={**self.sources, key: replacement})
                saved = session.frame(view)["inputs"]
                self.assertNotIn(key, saved)
                self.assertEqual(saved[other], self.sources[other])
        for status in ("DELAYED", "HISTORY"):
            v = dict(self.current, status=status)
            self.assertTrue({"cpi","empsit"}.isdisjoint(session.frame(v)["inputs"]))
        # One completed receipt may be used while the other worker is still running.
        self.coverage.update(collecting=True, empsit="COLLECTING")
        current = session.frame(self.current)
        self.assertIn("cpi", current["inputs"])
        self.assertNotIn("empsit", current["inputs"])
        row, = session.first_round(current, session.calculate, ["NOVA"])
        self.assertEqual(row["status"], "PARTIAL")
        self.assertIn("고용", " ".join(row["missing"]))

    def test_verified_combination_review_replay_and_boundary(self):
        self.sources.update(macro=analysis_rates.parse(fed(), CLOSE+6000),
                            treasury=analysis_treasury.parse(sample(), CLOSE+7000))
        self.coverage.update(macro="READY", treasury="READY")
        base = dict(self.current, sources={k:self.sources[k] for k in ("macro","treasury")})
        standard = review(session.first_round(session.frame(base), session.calculate))
        public = json.loads(_analysis_response(self.current, None)[0])
        self.assertNotIn("sources", public)
        for token in ("nonfarm_change", "USDL-", "monthly_sa_pct"):
            self.assertNotIn(token, team.canonical(public))
        with patch("agents.analysis_sources._fetch", side_effect=AssertionError):
            data = session.research(self.body, self.current, [])
        row = nova(data)
        self.assertEqual([r["agent"] for r in data["opinions"] if {"cpi","empsit"}.intersection(r["input_ids"])],
                         ["NOVA"])
        self.assertEqual((row["status"], row["direction"], row["family"]), ("PARTIAL","WAIT","MACRO"))
        self.assertEqual(row["metrics"]["spread_bps"], 8.)
        self.assertEqual(row["metrics"]["treasury"]["slope_bps"], 22.)
        events = [dict(seq=1, kind="RESEARCH", data=data, created_ms=CLOSE+11_000)]
        evidence = project(events, session.summary(events))["evidence"]["inputs"]
        for k, label, count in (("cpi","CPI-U",3),("empsit","고용",2)):
            self.assertEqual(row["metrics"][k], self.sources[k])
            self.assertEqual(evidence[k], dict(id=team.identity(self.sources[k]), status="READY", count=count,
                             label=f"미국 노동통계국 · {label} · 기준월 2026-11"))
        saved = team.canonical(data)
        self.sources["cpi"]["monthly_sa_pct"] = 9.9
        self.sources.clear()
        self.assertEqual(session.verify_saved(data, ["NOVA"]), {"NOVA": "MATCH"})
        for question, fragment in (("미국 CPI", "-0.1%"), ("비농업 고용·실업률", "-6,000명"),
                                   ("미국 국채 2년물과 10년물 차이", "+22bp"), ("SOFR 금리", "+8bp")):
            reply = answer(data, "NOVA", question)
            self.assertEqual(reply["reference"], row["opinion_id"])
            self.assertIn(fragment, reply["answer"])
        result = session.research(dict(self.body, action="review"), self.current, events)
        verdict = result["review"]
        for key in ("votes", "decision", "entry_blocked", "orders_enabled", "shield_veto"):
            self.assertEqual(verdict[key], standard[key])
        turns = [x for x in verdict["exchanges"] if x["reference"] == row["opinion_id"]]
        self.assertEqual([t["speaker"] for t in turns], ["ATLAS","NOVA","DEVIL","NOVA","DEVIL","NOVA"])
        self.assertIn("전년 대비 +3.7%", turns[2]["text"])
        self.assertIn("2026-10 전월비 +0.4% · 전월비 차이 -0.5%p", turns[2]["text"])
        self.assertIn("-6,000명", turns[2]["text"])
        self.assertIn("예상치", turns[3]["text"])
        self.assertIn("+22bp", turns[4]["text"])
        events.append(dict(seq=2, kind="REVIEW", data=result, created_ms=CLOSE+12_000))
        self.assertEqual(scene(events, session.summary(events))["phase"], "REVIEWED")
        self.assertEqual(target(events[1], {1:events[0]})["status"], "ELIGIBLE")
        self.assertEqual(team.canonical(data), saved)

    def test_legacy_release_replays_without_reconstructing_the_previous_month(self):
        old = self.sources["cpi"]
        old.pop("previous_period")
        old.pop("previous_monthly_sa_pct")
        first = session.first_round
        with patch.object(session, "first_round", lambda frozen: first(frozen, session.calculate)):
            data = session.research(self.body, self.current, [])
        row = nova(data)
        self.assertEqual(row["metrics"]["cpi"], old)
        self.assertEqual(row["summary"], "미국 노동통계국 · 2026-11 CPI-U · 전월 대비 -0.1% (계절조정) · "
                         "전년 대비 +3.7% (계절조정 전)")
        events = [dict(seq=1, kind="RESEARCH", data=data, created_ms=CLOSE+11_000)]
        evidence = project(events, session.summary(events))["evidence"]["inputs"]["cpi"]
        self.assertEqual((evidence["id"], evidence["count"]), (team.identity(old), 2))
        self.assertNotIn("전월비 차이", team.canonical(review(data["opinions"])))
        self.assertEqual(session.verify_saved(data, ["NOVA"]), {"NOVA": "MATCH"})

    def test_signed_percentage_points_use_monthly_rates_only(self):
        for current, previous, delta in ((0.1, -0.2, "+0.3"), (-0.3, -0.2, "-0.1"),
                                          (-0.0, 0.0, "+0.0"), (0.3, 0.3, "+0.0")):
            with self.subTest(current=current, previous=previous):
                self.sources["cpi"].update(monthly_sa_pct=current, previous_monthly_sa_pct=previous)
                row, = session.first_round(session.frame(self.current), session.calculate, ["NOVA"])
                self.assertTrue(row["summary"].endswith(f"전월비 차이 {delta}%p"))
                self.assertEqual(row["direction"], "WAIT")

    def test_timed_out_nova_has_no_release_answers_or_challenge(self):
        def fail_one(observation):
            if observation["agent"] == "NOVA":
                raise TimeoutExpired("NOVA", 5)
            return session.calculate(observation)

        rows = session.first_round(session.frame(self.current), fail_one)
        row = nova(dict(opinions=rows))
        self.assertEqual([o["agent"] for o in rows if o["status"] == "ERROR"], ["NOVA"])
        self.assertEqual(row["missing"], ["TIMEOUT"])
        self.assertEqual(row["metrics"], {})
        self.assertFalse(row["verifiable"])
        verdict = review(rows)
        self.assertNotIn("USDL-", team.canonical(verdict))
        self.assertNotIn("CPI-U", team.canonical(verdict))
        self.assertFalse(verdict["orders_enabled"])

    def test_rehashed_claim_or_removed_receipt_cannot_be_reused(self):
        # Start with a calculated ballot. Process isolation is exercised in the
        # combination test, and an unsuccessful worker has its own contract above.
        first = session.first_round
        with patch.object(session, "first_round", lambda frozen: first(frozen, session.calculate)):
            data = session.research(self.body, self.current, [])
        self.assertEqual(nova(data)["status"], "PARTIAL")
        for kind in ("value","time","id","quote","counter","removed","previous","delta","unpaired"):
            item = deepcopy(data)
            row = nova(item)
            if kind == "value":
                row["metrics"]["cpi"]["yearly_nsa_pct"] = 4.9
            elif kind == "time":
                row["metrics"]["empsit"]["received_ms"] += 1
            elif kind == "id":
                row["input_ids"].pop("cpi")
            elif kind == "quote":
                row["evidence"][-2] = "변경한 고용 수치"
            elif kind == "counter":
                row["counter"][-1] = "변경한 판단"
            elif kind == "previous":
                # Even a rewritten claim and matching opinion ID must still
                # reference the exact release that the server originally saw.
                row["metrics"]["cpi"]["previous_monthly_sa_pct"] = -0.4
                row["summary"] = row["evidence"][0] = fact(row["metrics"]["cpi"])
            elif kind == "delta":
                row["evidence"][0] = row["evidence"][0].replace("-0.5%p", "+0.5%p")
            elif kind == "unpaired":
                del row["metrics"]["cpi"]["previous_period"]
            else:
                row["metrics"].pop("empsit")
            row["opinion_id"] = team.identity({k:v for k,v in row.items() if k!="opinion_id"})
            with self.subTest(kind=kind):
                for read in (lambda:review(item["opinions"]), lambda:answer(item,"NOVA","미국 CPI"),
                             lambda:session.verify_saved(item, ["NOVA"])):
                    with self.assertRaises(ValueError):
                        read()
