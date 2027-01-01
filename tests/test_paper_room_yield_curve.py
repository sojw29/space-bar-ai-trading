"""Same-slot US Treasury observations on an independent NOVA research input."""
from copy import deepcopy
from datetime import datetime, timezone
from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from agents import analysis_sources as sources, analysis_team as team
from agents import analysis_team_session as session, analysis_treasury as ust
from agents.analysis_app import _analysis_response
from agents.analysis_audit_score import target
from agents.analysis_rates import parse as rates
from agents.analysis_research_evidence import project
from agents.analysis_team_answers import answer
from agents.analysis_team_instructions import route
from agents.analysis_team_review import review
from agents.analysis_team_scene import scene
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_rates import sample as matched
    from .test_paper_room_sources import response
    from .test_paper_room_team_controls import report
    from .test_paper_room_treasury import CLOSE, RECEIVED, _feed, sample
else:
    from test_paper_room import candles
    from test_paper_room_rates import sample as matched
    from test_paper_room_sources import response
    from test_paper_room_team_controls import report
    from test_paper_room_treasury import CLOSE, RECEIVED, _feed, sample


class CurveCollector(TestCase):
    def test_fixed_month_request_without_json_conversion_or_redirect(self):
        url = ust.url(RECEIVED)
        with patch.object(sources, "build_opener") as builder:
            fetch = builder.return_value.open
            fetch.return_value = response(url, sample())
            raw = sources._fetch("treasury", at_ms=RECEIVED)
            req, = fetch.call_args.args
            self.assertEqual((req.get_method(), req.full_url, req.data), ("GET", url, None))
            self.assertEqual(raw, sample())
            self.assertEqual(ust.metrics(ust.parse(raw, RECEIVED))["slope_bps"], 22.)
            for stream in (response(url, b"x"*(ust.SIZE_LIMIT+1)), response(url, b"", 204),
                           response("https://invalid.test/", raw)):
                fetch.return_value = stream
                with self.assertRaises(ValueError):
                    sources._fetch("treasury", at_ms=RECEIVED)
                self.assertTrue(stream.closed)

    def test_one_worker_per_close_hourly_cache_and_no_bybit_dependency(self):
        clock = lambda: datetime.fromtimestamp(self.stamp/1000, timezone.utc)
        reader = sources.Sources(clock, treasury=True)
        def poll():
            return reader.poll(clock(), {}, blocked=True)
        self.stamp = RECEIVED
        with patch.object(sources, "Thread") as workers, patch.object(sources, "_fetch") as fetch:
            def drain():
                first = poll()
                self.assertEqual(first["source_coverage"]["treasury"], "COLLECTING")
                count = workers.call_count
                poll()
                self.assertEqual(workers.call_count, count)
                task, = [c.kwargs for c in workers.call_args_list if c.kwargs["args"][0]=="treasury"]
                workers.reset_mock()
                task["target"](*task["args"])
                return poll()
            fetch.return_value = sample()
            first = drain()
            fetch.assert_called_once_with("treasury", at_ms=RECEIVED)
            self.assertEqual(first["source_coverage"]["trades"], "RATE_LIMIT")
            self.assertEqual(first["source_coverage"]["treasury"], "READY")
            self.stamp += I
            self.assertEqual(poll()["sources"]["treasury"], first["sources"]["treasury"])
            self.stamp = RECEIVED+3600000
            fetch.return_value = b"<invalid>"
            failed = drain()
            self.assertEqual(failed["source_coverage"]["treasury"], "INVALID")
            self.assertNotIn("treasury", failed["sources"])
            self.stamp += I
            fetch.return_value = sample()
            self.assertEqual(drain()["sources"]["treasury"]["received_ms"], self.stamp)


class CurveAvailability(TestCase):
    def setUp(self):
        # January 1, 00:00 EST. The UTC year has already changed at the last December close.
        self.midnight = int(datetime(2027, 1, 1, 5, tzinfo=timezone.utc).timestamp()*1000)
        self.stamp = self.midnight+20_000
        self.workers = self.enterContext(patch.object(sources, "Thread"))
        self.read = self.enterContext(patch.object(sources, "build_opener")).return_value.open
        self.enterContext(patch.object(sources, "monotonic", side_effect=lambda: self.stamp/1000))
        self.reader = sources.Sources(self.clock, treasury=True)

    def clock(self):
        return datetime.fromtimestamp(self.stamp/1000, timezone.utc)

    def poll(self):
        return self.reader.poll(self.clock(), {}, blocked=True)

    def collect(self, result, *, key="treasury"):
        first = self.poll()["source_coverage"]
        self.assertEqual(first[key], "COLLECTING")
        self.assertNotIn("treasury_error", first)
        task, = [c.kwargs for c in self.workers.call_args_list if c.kwargs["args"][0] == key]
        self.workers.reset_mock()
        if type(result) is int:
            stream = BytesIO(b"private body")
            self.read.side_effect = HTTPError("https://invalid.test", result, "untrusted", {}, stream)
        else:
            self.read.side_effect = None
            stream = self.read.return_value = response(ust.url(self.stamp), result)
        task["target"](*task["args"])
        self.assertTrue(stream.closed)
        return self.poll()

    def test_new_york_month_rollover_404_expires_before_retry_and_recovery(self):
        self.stamp -= I
        previous = self.collect(sample("2026-12-31", "2026-12-31T20:46:01Z"))
        self.assertEqual(previous["sources"]["treasury"]["date"], "2026-12-31")
        self.assertTrue(self.read.call_args.args[0].full_url.endswith("=202612"))
        self.stamp += I
        missing = self.collect(404)
        self.assertTrue(self.read.call_args.args[0].full_url.endswith("=202701"))
        self.assertNotIn("treasury", missing["sources"])
        coverage = missing["source_coverage"]
        self.assertEqual((coverage["close_ms"], coverage["treasury"]), (self.midnight, "FAILED"))
        self.assertEqual(coverage.get("treasury_error"), "HTTP_404")
        public = json.loads(_analysis_response(dict(missing, observations={}), None)[0])
        self.assertEqual(public, dict(source_coverage=coverage, observations={}))
        self.assertNotRegex(json.dumps(public), "invalid.test|untrusted|private body|treasury.gov|two_pct")
        self.assertEqual(self.poll(), missing)
        self.assertEqual(self.read.call_count, 2)
        self.stamp = self.midnight+I  # The next worker has not started yet.
        self.assertNotIn("treasury_error", self.poll()["source_coverage"])
        self.stamp += 20_000
        empty = self.collect(_feed("2027-01-01T05:00:00Z"))
        self.assertEqual(empty["source_coverage"]["treasury"], "EMPTY")
        self.assertNotIn("treasury_error", empty["source_coverage"])
        self.assertNotIn("treasury", empty["sources"])
        self.stamp += I
        self.assertEqual(self.collect(404)["source_coverage"]["treasury_error"], "HTTP_404")
        self.stamp = int(datetime(2027, 1, 4, 22, 0, 20, tzinfo=timezone.utc).timestamp()*1000)
        ready = self.collect(sample("2027-01-04", "2027-01-04T21:45:00Z"))
        self.assertEqual(ready["source_coverage"]["treasury"], "READY")
        self.assertNotIn("treasury_error", ready["source_coverage"])
        self.assertEqual(ready["sources"]["treasury"]["date"], "2027-01-04")

    def test_treasury_diagnostic_never_describes_other_failures(self):
        cases = ((429, "RATE_LIMIT"), (503, "FAILED"), (b"<bad>", "INVALID"))
        for index, (result, expected) in enumerate(cases):
            with self.subTest(result=result):
                self.stamp = self.midnight+2*index*I+20_000
                self.assertEqual(self.collect(404)["source_coverage"].get("treasury_error"), "HTTP_404")
                self.stamp += I
                failed = self.collect(result)
                self.assertEqual(failed["source_coverage"]["treasury"], expected)
                self.assertNotIn("treasury_error", failed["source_coverage"])
                self.assertNotIn("treasury", failed["sources"])

    def test_macro_not_found_cannot_be_reported_as_a_treasury_failure(self):
        other = self.collect(404, key="macro")
        self.assertEqual(other["source_coverage"]["macro"], "FAILED")
        self.assertNotIn("treasury_error", other["source_coverage"])


class YieldRound(TestCase):
    def setUp(self):
        bars = candles(200)
        for i, bar in enumerate(bars):
            bar["timestamp_ms"] = CLOSE - (len(bars)-i)*I
        self.receipt = ust.parse(sample(), CLOSE+5000)
        self.coverage = dict(close_ms=CLOSE, collecting=False, treasury="READY")
        self.view = dict(report(bars), sources=dict(treasury=self.receipt), source_coverage=self.coverage)
        self.body = dict(action="research", agent="ALL", source="BYBIT", close_ms=CLOSE)
        self.question = "미국 국채 2년물과 10년물 차이 알려줘"

    def start(self):
        with patch.object(sources, "_fetch", side_effect=AssertionError):
            data = session.research(self.body, self.view, [])
        self.assertEqual([o["agent"] for o in data["opinions"] if "treasury" in o["input_ids"]], ["NOVA"])
        row = next(o for o in data["opinions"] if o["agent"]=="NOVA")
        self.assertEqual((row["status"], row["family"], row["direction"]), ("PARTIAL", "MACRO", "WAIT"))
        self.assertEqual(row["metrics"]["treasury"], ust.metrics(self.receipt))
        return data, row

    def test_date_mismatch_is_separate_from_us_par_curve_challenge_and_audit(self):
        self.coverage.update(macro="INVALID", rate_gap=dict(source="NYFED", status="DATE_MISMATCH",
                             received_ms=CLOSE+8000, effr_date="2026-12-28", sofr_date="2026-12-29"))
        self.view["news_health"] = dict(status="PENDING")
        baseline = review(session.first_round(session.frame(dict(self.view, sources={})), session.calculate))
        public = json.loads(_analysis_response(self.view, None)[0])
        self.assertNotIn("sources", public)
        self.assertNotIn("two_pct", team.canonical(public))
        data, row = self.start()
        self.assertNotIn("spread_bps", row["metrics"])
        self.assertIn("적용일 불일치", team.canonical(row["missing"]))
        frozen = team.canonical(data)
        events = [dict(seq=1, kind="RESEARCH", data=data, created_ms=CLOSE+11000)]
        inputs = project(events, session.summary(events))["evidence"]["inputs"]
        self.assertEqual((inputs["macro"]["count"], inputs["treasury"]["count"]), (0, 2))
        self.assertEqual(inputs["treasury"]["id"], team.identity(self.receipt))
        self.view["sources"].clear()
        self.receipt["two_pct"] = 99.
        self.assertEqual(route(self.question), dict(view="BRIEF", agent="NOVA", task="ASK"))
        reply = answer(data, "NOVA", self.question)
        self.assertEqual(reply["reference"], row["opinion_id"])
        for text in ("4.85%", "5.07%", "+22bp", "재무부 자료 갱신", "2026-12-29"):
            self.assertIn(text, reply["answer"])
        self.assertNotIn("99%", reply["answer"])
        rejected = answer(data, "NOVA", "EFFR와 SOFR의 금리 차이는?")["answer"]
        self.assertIn("적용일 불일치", rejected)
        self.assertNotIn("bp", rejected)
        self.assertNotIn("4.85%", rejected)
        self.assertEqual(session.verify_saved(data, ["NOVA"]), {"NOVA": "MATCH"})
        checked = session.research(dict(self.body, action="review"), self.view, events)
        verdict = checked["review"]
        for key in ("votes", "decision", "entry_blocked", "orders_enabled", "shield_veto"):
            self.assertEqual(baseline[key], verdict[key])
        turns = [t for t in verdict["exchanges"] if t["reference"] == row["opinion_id"]]
        self.assertEqual([t["speaker"] for t in turns], ["DEVIL", "NOVA"])
        self.assertIn("+22bp", turns[0]["text"])
        self.assertIn("예측할 수 없습니다", turns[1]["text"])
        events.append(dict(seq=2, kind="REVIEW", data=checked, created_ms=CLOSE+12000))
        self.assertEqual(scene(events, session.summary(events))["phase"], "REVIEWED")
        self.assertEqual(target(events[1], {1:events[0]})["status"], "ELIGIBLE")
        self.assertEqual(team.canonical(data), frozen)

    def test_do_not_answer_another_country_tenor_or_date_with_current_us_rates(self):
        self.view["sources"]["macro"] = rates(matched(), CLOSE+6000)
        data, row = self.start()
        self.assertEqual(row["metrics"]["spread_bps"], 8.)
        for q in ("한국 국채 10년 금리", "미국 국채 12년물", "30년 국채 수익률", "어제 미국 국채 수익률",
                  "미국 30년물 금리는?", "독일 10년물 금리", "오늘 미 재무부 금리", "회사채 2년물 금리"):
            reply = answer(data, "NOVA", q)["answer"]
            self.assertNotIn("4.85%", reply)
            self.assertNotIn("+8bp", reply)
            self.assertIn("확인할 수 없습니다", reply)
        for q in ("미국 재무부 2년물과 10년물 금리 차이는?", "미국 10년물 금리 알려줘",
                  "10년물 금리는?", "미국 국채 10년물과 2년물 금리차이가 몇 bp야?", "UST 2Y 10Y"):
            self.assertEqual(route(q), dict(view="BRIEF", agent="NOVA", task="ASK"))
            reply = answer(data, "NOVA", q)["answer"]
            self.assertNotIn("+8bp", reply)
            self.assertIn("+22bp", reply)
        fed = answer(data, "NOVA", "SOFR 금리")["answer"]
        self.assertIn("+8bp", fed)
        self.assertNotIn("+22bp", fed)
        self.assertIn("+22bp", answer(data, "NOVA", self.question)["answer"])
        self.assertEqual(session.verify_saved(data, ["NOVA"]), {"NOVA":"MATCH"})

    def test_discard_future_expired_offline_and_inconsistent_inputs(self):
        for diff in (dict(treasury="INVALID"), dict(close_ms=CLOSE-I), dict(treasury="WAITING"),
                     dict(treasury="FAILED", treasury_error="HTTP_404")):
            view = dict(self.view, source_coverage=dict(self.coverage, **diff))
            inputs = session.frame(view)["inputs"]
            self.assertNotIn("treasury", inputs)
            self.assertNotIn("treasury_error", inputs)
        for state in ("HISTORY", "DELAYED"):
            self.assertNotIn("treasury", session.frame(dict(self.view, status=state))["inputs"])
        for receipt in (dict(self.receipt, received_ms=CLOSE+10001), dict(self.receipt, url="untrusted")):
            view = dict(self.view, sources=dict(treasury=receipt))
            self.assertNotIn("treasury", session.frame(view)["inputs"])

    def test_modified_curve_and_rehashed_claim_rejected(self):
        data, row = self.start()
        for field in ("slope_bps", "two_pct", "received_ms"):
            changed = deepcopy(data)
            nova = next(r for r in changed["opinions"] if r["agent"]=="NOVA")
            nova["metrics"]["treasury"][field] += 1
            nova["opinion_id"] = team.identity({k:v for k,v in nova.items() if k!="opinion_id"})
            for read in (lambda: review(changed["opinions"]), lambda: answer(changed,"NOVA",self.question),
                         lambda: session.verify_saved(changed, ["NOVA"])):
                with self.assertRaises(ValueError):
                    read()
