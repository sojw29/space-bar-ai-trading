"""FRED transport, NOVA boundaries, meetings and stored replies. No external calls."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import localcontext
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from agents import analysis_bls, analysis_broad_dollar as index, analysis_rates, analysis_sources as sources
from agents import analysis_team as team, analysis_team_session as session, analysis_treasury
from agents.analysis_accounts import Accounts
from agents.analysis_app import _analysis_response
from agents.analysis_audit_score import target
from agents.analysis_desk_store import DeskStore
from agents.analysis_dollar_evidence import lines
from agents.analysis_research_evidence import project
from agents.analysis_team_answers import answer, replies
from agents.analysis_team_instructions import route
from agents.analysis_team_review import review
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_bls import CPI, JOBS
    from .test_paper_room_bls_sources import response
    from .test_paper_room_broad_dollar import AT, WEEK, ms
    from .test_paper_room_fx import receipt as fx
    from .test_paper_room_policy_rates import receipt as policy
    from .test_paper_room_rates import sample as fed
    from .test_paper_room_team_controls import report
    from .test_paper_room_treasury import CLOSE, sample
else:
    from test_paper_room import candles
    from test_paper_room_bls import CPI, JOBS
    from test_paper_room_bls_sources import response
    from test_paper_room_broad_dollar import AT, WEEK, ms
    from test_paper_room_fx import receipt as fx
    from test_paper_room_policy_rates import receipt as policy
    from test_paper_room_rates import sample as fed
    from test_paper_room_team_controls import report
    from test_paper_room_treasury import CLOSE, sample


KEY = "broad_dollar"


class DollarSource(TestCase):
    def test_fixed_bounded_csv_transport_only(self):
        opener = self.enterContext(patch.object(sources, "build_opener"))
        get = opener.return_value.open
        url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DTWEXBGS"
        for mime in ("application/csv", "text/csv; charset=UTF-8"):
            get.return_value = response(url, WEEK, mime)
            self.assertEqual(sources._fetch(KEY), WEEK)
            self.assertTrue(get.return_value.closed)
        request, = get.call_args.args
        self.assertEqual((request.full_url, request.get_method(), request.data), (url, "GET", None))
        self.assertEqual(request.header_items(), [("Accept", "application/csv,text/csv")])
        self.assertEqual(get.call_args.kwargs["timeout"], 6)
        handler, = opener.call_args.args
        self.assertIsNone(handler.redirect_request(request, None, 302, "", {}, "https://invalid.test"))
        ambiguous = response(url, WEEK, mime)
        ambiguous.headers["Content-Type"] = "text/csv"
        for bad in (ambiguous, response(url, WEEK, None), response(url, WEEK, "text/html"),
                    response(url, WEEK, "text/csv; charset=UTF-16"), response(url, WEEK, mime, 206),
                    response(url + "&cosd=2006-01-01", WEEK, mime),
                    response(url, WEEK.ljust(index.SIZE_LIMIT+1), mime)):
            get.return_value = bad
            with self.assertRaises(ValueError):
                sources._fetch(KEY)
            self.assertTrue(bad.closed)


class DollarPoll(TestCase):
    def setUp(self):
        self.now = AT
        self.thread = self.enterContext(patch.object(sources, "Thread"))
        self.fetch = self.enterContext(patch.object(sources, "_fetch"))
        self.enterContext(patch.object(sources, "monotonic", side_effect=lambda: self.now/1000))
        self.reader = sources.Sources(self.clock, broad_dollar=True)

    def clock(self):
        return datetime.fromtimestamp(self.now/1000, timezone.utc)

    def poll(self):
        return self.reader.poll(self.clock(), {}, blocked=True)

    def work(self, raw):
        worker, = [c.kwargs for c in self.thread.call_args_list if c.kwargs["args"][0] == KEY]
        self.thread.reset_mock()
        self.fetch.reset_mock()
        self.fetch.side_effect = raw if isinstance(raw, Exception) or callable(raw) else None
        self.fetch.return_value = raw
        worker["target"](*worker["args"])
        self.fetch.assert_called_once_with(KEY)
        return self.poll()

    def test_opt_in_cache_uses_original_timestamp_and_rejects_malformed_refresh(self):
        old = sources.Sources(self.clock).poll(self.clock(), {}, blocked=True)
        self.assertNotIn(KEY, old["source_coverage"])
        self.thread.reset_mock()
        for _ in range(2):
            self.assertEqual(self.poll()["source_coverage"][KEY], "COLLECTING")
        fresh = self.work(WEEK)
        self.assertEqual(fresh["source_coverage"][KEY], "READY")
        fresh["sources"][KEY]["current"]["value"] = "-2"
        for age in (0, I, index.MAX_AGE_MS):
            self.now = AT+age
            self.assertEqual(self.poll()["sources"][KEY], index.parse(WEEK, AT))
        self.thread.assert_not_called()
        self.now += 1
        self.assertEqual(self.poll()["source_coverage"][KEY], "COLLECTING")
        bad = self.work(WEEK[:-1])
        self.assertEqual(bad["source_coverage"][KEY], "INVALID")
        self.assertNotIn(KEY, bad["sources"])

    def test_fred_rate_limit_does_not_block_other_venues(self):
        self.reader = sources.Sources(self.clock, fx=True, broad_dollar=True)
        self.assertEqual(self.poll()["source_coverage"]["fx"], "COLLECTING")
        limited = self.work(HTTPError(index.URL, 429, "private", {"Retry-After":"600"}, BytesIO(b"private")))
        self.assertNotIn("private", str(limited))
        self.assertEqual(limited["source_coverage"][KEY], "RATE_LIMIT")
        self.assertEqual(self.reader.wait, (0, None))
        self.assertNotIn("ecb", self.reader._wait)
        self.now += I
        self.assertEqual(self.poll()["source_coverage"][KEY], "RATE_LIMIT")
        self.thread.assert_not_called()
        self.now += I
        self.assertEqual(self.poll()["source_coverage"][KEY], "COLLECTING")
        self.assertEqual(self.work(WEEK)["sources"][KEY], index.parse(WEEK, self.now))

    def test_expired_observation_at_new_york_day_change(self):
        self.now = ms("2006-01-18T04:55:20")
        self.poll()
        self.assertEqual(self.work(WEEK)["source_coverage"][KEY], "READY")
        self.now = ms("2006-01-18T05:00:00")
        self.assertEqual(self.poll()["source_coverage"][KEY], "EXPIRED")
        self.now += 20_000
        self.poll()
        expired = self.work(WEEK)
        self.assertEqual(expired["source_coverage"][KEY], "EXPIRED")
        self.assertNotIn(KEY, expired["sources"])

    def test_mid_request_close_and_timeout(self):
        self.poll()

        def delayed(key):
            self.now = AT//I*I + I
            return WEEK

        result = self.work(delayed)
        self.assertNotIn(KEY, result["sources"])
        self.assertEqual(self.reader._status[KEY], "EXPIRED")
        self.now += 20_000
        self.poll()
        failed = self.work(TimeoutError())
        self.assertEqual(failed["source_coverage"][KEY], "FAILED")
        self.assertNotIn(KEY, failed["sources"])


def nova(data):
    return next(row for row in data["opinions"] if row["agent"] == "NOVA")


_LABEL = "연준 H.10 · FRED DTWEXBGS · 2026-12-23 → 2026-12-24"
_LINES = [_LABEL + " · 125.7082 → 125.3748",
          "명목 광의 달러지수 · 직전 관측 대비 -0.2652% · 서버 수신 2026-12-30 22:40:05.017 KST"]


class DollarResearch(TestCase):
    def setUp(self):
        bars = candles(200)
        for i, bar in enumerate(bars):
            bar["timestamp_ms"] = CLOSE-(len(bars)-i)*I
        self.old = report(bars)
        # Real FRED observations, synthetic meeting clock and other inputs.
        self.index = dict(provider="FRED", series="DTWEXBGS", received_ms=CLOSE+5017,
                          current=dict(date="2026-12-24", value="125.3748"),
                          previous=dict(date="2026-12-23", value="125.7082"))
        self.coverage = dict(close_ms=CLOSE, collecting=False, broad_dollar="READY")
        self.current = dict(self.old, sources={KEY:self.index}, source_coverage=self.coverage)
        self.body = dict(action="research", agent="ALL", source="BYBIT", close_ms=CLOSE)
        first = session.first_round
        self.enterContext(patch.object(session, "first_round",
                                      lambda frozen, compute=session.calculate, names=None: first(frozen, compute, names)))
        self.enterContext(patch.object(sources, "_fetch", side_effect=AssertionError("unexpected fetch")))

    def research(self, market):
        return session.research(self.body, market, [])

    def test_frame_requires_same_close_explicit_ready_and_available_observations(self):
        old = session.frame(self.old)
        for header in (None, {}, dict(broad_dollar="READY"), dict(self.coverage, close_ms=CLOSE-I),
                       dict(self.coverage, collecting=1), dict(self.coverage, broad_dollar="FAILED")):
            self.assertEqual(session.frame(dict(self.current, source_coverage=header)), old)
        for change in (dict(received_ms=CLOSE+10_001), dict(received_ms=CLOSE-7_200_000),
                       dict(provider="other"), dict(series="DXY"), dict(previous=self.index["current"])):
            bad = dict(self.current, sources={KEY:dict(self.index, **change)})
            self.assertEqual(session.frame(bad), old)
        for status in ("HISTORY", "DELAYED"):
            self.assertNotIn(KEY, session.frame(dict(self.current, status=status))["inputs"])
        self.coverage.update(collecting=True, fx="COLLECTING")
        self.assertEqual(session.frame(self.current)["inputs"][KEY], self.index)

    def test_isolated_nova_signed_change_and_no_vote(self):
        baseline = review(self.research(self.old)["opinions"])
        data = self.research(self.current)
        row = nova(data)
        self.assertEqual([o["agent"] for o in data["opinions"] if KEY in o["input_ids"]], ["NOVA"])
        self.assertEqual((row["status"], row["family"], row["direction"]), ("PARTIAL", "MACRO", "WAIT"))
        self.assertEqual(row["metrics"], {KEY:self.index})
        self.assertEqual(row["evidence"], _LINES)
        with localcontext() as context:
            context.prec = 4
            self.assertEqual(lines(self.index), _LINES)
        self.assertNotIn("125.3748", _analysis_response(self.current, None)[0].decode())
        self.assertEqual(row["input_ids"][KEY], team.identity(self.index))
        verdict = review(data["opinions"])
        for key in ("decision", "votes", "shield_veto", "entry_blocked", "orders_enabled"):
            self.assertEqual(verdict[key], baseline[key])
        turns = [e for e in verdict["exchanges"] if e["reference"] == row["opinion_id"]]
        self.assertEqual([(e["speaker"], e["target"]) for e in turns], [("DEVIL","NOVA"), ("NOVA","DEVIL")])
        self.assertIn(_LINES[0], turns[0]["text"])
        self.assertIn(_LINES[1], turns[1]["text"])
        self.assertIn("DXY", turns[1]["text"])

    def test_specific_index_asks_do_not_quote_dxy_or_other_dates(self):
        data = self.research(self.current)
        for prompt in ("광의 달러지수", "광의 달러 인덱스 변화율", "NOVA 연준 명목 광의 달러지수", "FRED DTWEXBGS", "직전 관측 대비 달러지수 변화율"):
            for task in ("ASK", "VERIFY"):
                q = prompt + (" 검산" if task == "VERIFY" else "")
                with self.subTest(q=q):
                    self.assertEqual(route(q), dict(view="BRIEF", agent="NOVA", task=task))
                    response, = replies(data, "NOVA", task, q)
                    self.assertEqual(response["reference"], nova(data)["opinion_id"])
                    self.assertIn(" ".join(_LINES), response["answer"])
                    self.assertIn("DXY", response["answer"])
        old = self.research(self.old)
        for task in ("ASK", "VERIFY"):
            for q in ("어제 광의 달러지수", "달러지수 실시간", "지난달 DTWEXBGS", "DXY", "달러인덱스",
                      "2026-12-24 달러지수", "달러지수와 원달러 환율"):
                with self.subTest(q=q, task=task):
                    held, = replies(data, "NOVA", task, q)
                    self.assertNotRegex(held["answer"], r"125\.3748|0\.2652")
                    self.assertIn("확인할 수 없습니다", held["answer"])
            historical, = replies(old, "NOVA", task, "광의 달러지수")
            self.assertIn("자료가 없어", historical["answer"])
            self.assertNotIn("125.3748", historical["answer"])

    def test_seven_macro_feeds_are_scoped_and_replay_their_own_values(self):
        src = self.current["sources"]
        src.update(macro=analysis_rates.parse(fed(), CLOSE+6000), treasury=analysis_treasury.parse(sample(), CLOSE+7000),
                   fx=fx(CLOSE+5020), ecb_policy=policy(CLOSE+6030))
        for key, body in (("cpi", CPI), ("empsit", JOBS)):
            src[key] = analysis_bls.parse(key, body, received_ms=CLOSE+5000, close_ms=CLOSE, asof_ms=CLOSE+10_000)
        self.coverage.update(dict.fromkeys(src, "READY"))
        data = self.research(self.current)
        row = nova(data)
        self.assertIn(_LINES[0], row["evidence"])
        self.assertNotIn("고시와 같은 시각의 BTC 가격 반응 및 달러지수", row["missing"])
        events = [dict(seq=1, kind="RESEARCH", data=data, created_ms=CLOSE+11_000)]
        projected = project(events, session.summary(events))["evidence"]["inputs"]
        self.assertEqual(projected[KEY], dict(id=team.identity(self.index), status="READY", count=2, label=_LABEL))
        saved = team.canonical(data)
        self.index["current"]["value"] = "50.0000"
        src.clear()
        self.assertEqual(session.verify_saved(data, ["NOVA"]), {"NOVA":"MATCH"})
        checks = {"광의 달러지수":"-0.2652%", "미국 CPI":"-0.1%", "비농업 고용·실업률":"-6,000명",
                  "미국 국채 10년물":"+22bp", "원달러 기준환율":"1328.3514", "SOFR 금리":"+8bp", "ECB 정책금리":"+25bp"}
        for prompt, token in checks.items():
            for task in ("ASK", "VERIFY"):
                q = prompt + (" 검산" if task == "VERIFY" else "")
                with self.subTest(q=q):
                    result, = replies(data, "NOVA", task, q)
                    self.assertEqual([t for t in checks.values() if t in result["answer"]], [token])
        result = session.research(dict(self.body, action="review"), self.current, events)
        events.append(dict(seq=2, kind="REVIEW", data=result, created_ms=CLOSE+12_000))
        self.assertEqual(target(events[1], {1:events[0]})["status"], "ELIGIBLE")
        self.assertEqual(team.canonical(data), saved)

    def test_rehashed_evidence_rejected_for_review_replies_and_verification(self):
        original = self.research(self.current)
        for field in ("value", "time", "counter", "summary", "evidence", "id", "invalid_if", "removed"):
            data = deepcopy(original)
            row = nova(data)
            if field == "value":
                row["metrics"][KEY]["current"]["value"] = "199.0000"
            elif field == "time":
                row["metrics"][KEY]["received_ms"] += 1
            elif field == "id":
                row["input_ids"].pop(KEY)
            elif field == "removed":
                row["metrics"].pop(KEY)
            elif field == "summary":
                row["summary"] = "변조"
            else:
                row[field][-1] = "변조"
            row["opinion_id"] = team.identity({k:v for k,v in row.items() if k != "opinion_id"})
            for read in (lambda:review(data["opinions"]), lambda:answer(data, "NOVA", "광의 달러지수"),
                         lambda:session.verify_saved(data, ["NOVA"])):
                with self.subTest(field=field), self.assertRaises(ValueError):
                    read()

    def test_owner_reopens_verified_answer_without_recapturing_data(self):
        with TemporaryDirectory() as folder:
            def reopen():
                return DeskStore(Accounts(Path(folder), "https://preview.example", clock=lambda:CLOSE/1000+10))

            store = reopen()
            user, cookie = store.accounts.handle({"action":"create"}, "", None)

            def command(seq, **values):
                return dict(owner=user["id"], request_id=f"{seq:032x}", expected=seq-1, **values)

            original = store.handle(cookie, command(1, **self.body), lambda:self.current)
            reference = nova(original["team"])["opinion_id"]
            self.current["sources"].clear()
            for seq, task, q in ((2, "ASK", "광의 달러지수"), (3, "VERIFY", "광의 달러지수 검산")):
                request = command(seq, action="brief", task=task, agent="NOVA", round_seq=1,
                                  question=q, reply_seq=2 if seq == 3 else 0)
                result = reopen().handle(cookie, request, None)
                reply, = result["dialogue"]["items"][-1]["replies"]
                self.assertEqual(reply["reference"], reference)
                self.assertEqual(reply["verification"], "MATCH" if seq == 3 else "NONE")
                self.assertIn(" ".join(_LINES), reply["answer"])
            restored = reopen().handle(cookie, {"action":"view"}, None)
            self.assertEqual(restored["dialogue"], result["dialogue"])
            self.assertEqual(restored["team"]["evidence"], original["team"]["evidence"])
            self.assertEqual(restored["paper"], original["paper"])
            self.assertEqual(restored["risk"], original["risk"])
            self.assertFalse(restored["orders_enabled"])

    def test_mismatched_fed_rate_dates_remain_unavailable_beside_a_verified_index(self):
        self.coverage.update(macro="INVALID", rate_gap=dict(
            source="NYFED", status="DATE_MISMATCH", received_ms=CLOSE+6000,
            effr_date="2026-12-28", sofr_date="2026-12-29"))
        data = self.research(self.current)
        self.assertNotIn("spread_bps", nova(data)["metrics"])
        self.assertEqual(session.verify_saved(data, ["NOVA"]), {"NOVA":"MATCH"})
        for task, series, rate in (("ASK", "FRED DTWEXBGS", "SOFR 금리"),
                                   ("VERIFY", "달러지수 검산", "뉴욕연은 금리 검산")):
            observed, = replies(data, "NOVA", task, series)
            self.assertIn(" ".join(_LINES), observed["answer"])
            held, = replies(data, "NOVA", task, rate)
            self.assertIn("EFFR 2026-12-28", held["answer"])
            self.assertIn("SOFR 2026-12-29", held["answer"])
            self.assertNotRegex(held["answer"], r"125\.3748|0\.2652|[+-]\d+bp")
