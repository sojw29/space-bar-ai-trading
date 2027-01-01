"""Offline USD/KRW calculations, specialist boundaries and frozen meeting replay."""
from copy import deepcopy
from decimal import localcontext
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from subprocess import TimeoutExpired
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_bls, analysis_rates, analysis_team as team
from agents import analysis_team_session as session, analysis_treasury
from agents.analysis_accounts import Accounts
from agents.analysis_app import _analysis_response
from agents.analysis_desk_store import DeskStore
from agents.analysis_audit_score import target
from agents.analysis_fx_evidence import lines
from agents.analysis_research_evidence import project
from agents.analysis_team_answers import answer, replies
from agents.analysis_team_instructions import route
from agents.analysis_team_review import review
from agents.analysis_team_scene import scene
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_bls import CPI, JOBS
    from .test_paper_room_fx import receipt
    from .test_paper_room_rates import sample as fed
    from .test_paper_room_team_controls import report
    from .test_paper_room_treasury import CLOSE, sample
else:
    from test_paper_room import candles
    from test_paper_room_bls import CPI, JOBS
    from test_paper_room_fx import receipt
    from test_paper_room_rates import sample as fed
    from test_paper_room_team_controls import report
    from test_paper_room_treasury import CLOSE, sample


def nova(data):
    return next(row for row in data["opinions"] if row["agent"] == "NOVA")


_QUOTES = ["ECB 2026-12-28 · 1 EUR = 1.0597 USD = 1413 KRW · 1 USD = 1333.3962 KRW",
           "ECB 2026-12-29 · 1 EUR = 1.0585 USD = 1406.06 KRW · 1 USD = 1328.3514 KRW",
           "원달러 기준환율 · 직전 고시 대비 -0.3783% · 서버 수신 2026-12-30 22:40:05.017 KST"]


class FxRound(TestCase):
    def setUp(self):
        bars = candles(200)
        for i, bar in enumerate(bars):
            bar["timestamp_ms"] = CLOSE - (len(bars)-i)*I
        self.old = report(bars)
        self.fx = receipt(CLOSE+5017)
        self.coverage = dict(close_ms=CLOSE, collecting=False, fx="READY")
        self.current = dict(self.old, sources=dict(fx=self.fx), source_coverage=self.coverage)
        self.body = dict(action="research", agent="ALL", source="BYBIT", close_ms=CLOSE)

    def fast(self, market):
        first = session.first_round
        with patch.object(session, "first_round", lambda frozen: first(frozen, session.calculate)):
            return session.research(self.body, market, [])

    def test_cross_precision_and_change_before_rounding(self):
        with localcontext() as ctx:
            ctx.prec = 4
            self.assertEqual(lines(self.fx), _QUOTES)
            self.fx["previous"].update(usd="1", krw="1")
            self.fx["current"].update(usd="1", krw="1.00005")
            _, current, change = lines(self.fx)
            self.assertIn("1 USD = 1.0001 KRW", current)
            self.assertIn("+0.0050%", change)
            self.fx["current"].update(usd="3", krw="3")
            self.assertIn("+0.0000%", lines(self.fx)[2])
            self.fx["current"].update(krw="2.999999")
            self.assertIn("-0.0000%", lines(self.fx)[2])

    def test_requires_current_explicit_ready_and_same_close(self):
        original = session.frame(self.old)
        for header in ({}, None, dict(fx="READY"), dict(self.coverage, close_ms=CLOSE-I),
                       dict(self.coverage, collecting=1), dict(self.coverage, fx="EXPIRED")):
            self.assertEqual(original, session.frame(dict(self.current, source_coverage=header)))
        for changed in (dict(received_ms=CLOSE+10_001), dict(received_ms=CLOSE-7_200_000),
                        dict(current=self.fx["previous"]), dict(provider="other"), dict(unknown=1)):
            bad = dict(self.current, sources=dict(fx=dict(self.fx, **changed)))
            self.assertEqual(original, session.frame(bad))
        for status in ("DELAYED", "HISTORY"):
            self.assertNotIn("fx", session.frame(dict(self.current, status=status))["inputs"])
        self.coverage.update(collecting=True, cpi="COLLECTING")
        self.assertEqual(session.frame(self.current)["inputs"]["fx"], self.fx)
        data = self.fast(self.old)
        self.assertIn("환율 자료가 없어", answer(data, "NOVA", "원달러 기준환율")["answer"])

    def test_only_verified_pair_and_publication_interval_answered(self):
        data = self.fast(self.current)
        row = nova(data)
        self.assertEqual(row["evidence"], _QUOTES)
        self.assertEqual(row["metrics"], {"fx": self.fx})
        for q in ("원달러 기준환율", "직전 고시 대비 원달러 변화율", "NOVA 원/달러 환율 알려줘",
                  "USD/KRW", "ECB 달러원 환율", "NOVA 원달러 기준환율 검산"):
            with self.subTest(q=q):
                task = "VERIFY" if "검산" in q else "ASK"
                self.assertEqual(route(q), dict(view="BRIEF", agent="NOVA", task=task))
                result, = replies(data, "NOVA", task, q)
                self.assertEqual(result["reference"], row["opinion_id"])
                for token in (" ".join(_QUOTES), "실시간", "달러지수", "수신 시각", "예측할 수 없습니다"):
                    self.assertIn(token, result["answer"])
        for q in ("오늘 원달러 환율", "이달 원달러 변화율", "전일 대비 원달러 변화율", "원달러 실시간",
                  "원달러 전망", "엔화 환율", "원달러와 금리", "KRW/USD", "EURUSD", "USD/JPY",
                  "원달러와 DXY", "달러엔", "원유로", "USD-CAD", "달러인덱스", "중국 위안화",
                  "USDT/KRW", "BTC/USD", "일본 엔 시세", "어제 원화 강세였어?", "한 달 원화 추세"):
            with self.subTest(q=q):
                text = answer(data, "NOVA", q)["answer"]
                self.assertIn("확인할 수 없습니다", text)
                self.assertNotIn(" KRW", text)
        for q in ("SOFR 금리", "달러지수", "미국 CPI", "국채 수익률"):
            self.assertNotIn(" KRW", answer(data, "NOVA", q)["answer"])

    def test_named_series_do_not_borrow_other_figures_when_rechecking(self):
        isolated = self.fast(self.current)
        for q in ("달러지수 검산", "금리 검산", "미국 CPI 검산", "미국 국채 검산", "SOFR 재계산"):
            with self.subTest(q=q):
                row, = replies(isolated, "NOVA", "VERIFY", q)
                self.assertNotRegex(row["answer"], "1328|KRW|0.3783")
                self.assertRegex(row["answer"], "없|못")
        self.current["sources"].update(macro=analysis_rates.parse(fed(), CLOSE+6000),
                                       treasury=analysis_treasury.parse(sample(), CLOSE+7000),
                                       cpi=analysis_bls.parse("cpi", CPI, received_ms=CLOSE+5000,
                                                              close_ms=CLOSE, asof_ms=CLOSE+10_000))
        self.coverage.update(macro="READY", treasury="READY", cpi="READY")
        combined = self.fast(self.current)
        for q, expected in (("미국 CPI 검산", "-0.1%"), ("미국 국채 10년물 검산", "+22bp"),
                            ("뉴욕연은 금리 다시 계산", "+8bp"), ("원달러 기준환율 검산", "1328.3514")):
            with self.subTest(q=q):
                row, = replies(combined, "NOVA", "VERIFY", q)
                for token in ("1328.3514", "-0.1%", "+22bp", "+8bp"):
                    self.assertEqual(token == expected, token in row["answer"])
        self.current["sources"].pop("fx")
        previous = self.fast(self.current)
        for data in (previous, combined):
            for task in ("ASK", "VERIFY"):
                for q in ("ECB 정책금리", "유럽중앙은행 금리", "한국은행 기준금리", "일본은행 정책금리",
                          "달러인덱스", "일본 엔 시세", "중국 위안화 시세"):
                    with self.subTest(q=q, task=task):
                        row, = replies(data, "NOVA", task, q)
                        self.assertIn("확인할 수 없습니다", row["answer"])
                        self.assertNotRegex(row["answer"], "1328|KRW|8bp|22bp|0.1%")

    def test_combined_research_review_replay_and_source_isolation(self):
        src = self.current["sources"]
        src.update(macro=analysis_rates.parse(fed(), CLOSE+6000), treasury=analysis_treasury.parse(sample(), CLOSE+7000))
        for key, body in (("cpi", CPI), ("empsit", JOBS)):
            src[key] = analysis_bls.parse(key, body, received_ms=CLOSE+5000, close_ms=CLOSE, asof_ms=CLOSE+10_000)
        self.coverage.update(macro="READY", treasury="READY", cpi="READY", empsit="READY")
        without = dict(self.current, sources={k:v for k,v in src.items() if k != "fx"})
        baseline = review(self.fast(without)["opinions"])
        public = json.loads(_analysis_response(self.current, None)[0])
        self.assertNotIn("sources", public)
        self.assertNotIn("1406.06", team.canonical(public))
        with patch("agents.analysis_sources._fetch", side_effect=AssertionError):
            data = session.research(self.body, self.current, [])
        row = nova(data)
        self.assertEqual([r["agent"] for r in data["opinions"] if "fx" in r["input_ids"]], ["NOVA"])
        self.assertEqual((row["status"], row["direction"], row["family"]), ("PARTIAL", "WAIT", "MACRO"))
        self.assertEqual(row["metrics"]["fx"], self.fx)
        self.assertEqual(row["evidence"][-9:-6], _QUOTES)
        events = [dict(seq=1, kind="RESEARCH", data=data, created_ms=CLOSE+11_000)]
        evidence = project(events, session.summary(events))["evidence"]["inputs"]
        self.assertEqual(evidence["fx"], dict(id=team.identity(self.fx), status="READY", count=2,
                         label="유럽중앙은행 · 원달러 기준환율 · 2026-12-28 → 2026-12-29"))
        saved = team.canonical(data)
        self.fx["current"]["usd"] = "9"
        src.clear()
        self.assertEqual(session.verify_saved(data, ["NOVA"]), {"NOVA": "MATCH"})
        for q, fragment in (("미국 CPI", "-0.1%"), ("비농업 고용·실업률", "-6,000명"),
                            ("미국 국채 2년물과 10년물 차이", "+22bp"), ("SOFR 금리", "+8bp"),
                            ("SOFR-EFFR 금리", "+8bp"), ("SOFR 반대 근거", "+8bp"), ("무슨 이유로 금리를 확인해?", "+8bp"),
                            ("직전 고시 대비 원달러 변화율", "-0.3783%")):
            text = answer(data, "NOVA", q)["answer"]
            self.assertIn(fragment, text)
            self.assertEqual(" KRW" in text, "원달러" in q)
        for q in ("ECB 정책금리", "유럽중앙은행 금리", "유로 금리"):
            text = answer(data, "NOVA", q)["answer"]
            self.assertIn("확인할 수 없습니다", text)
            self.assertNotIn("+8bp", text)
            self.assertNotIn(" KRW", text)
        result = session.research(dict(self.body, action="review"), self.current, events)
        verdict = result["review"]
        for key in ("votes", "decision", "entry_blocked", "orders_enabled", "shield_veto"):
            self.assertEqual(verdict[key], baseline[key])
        turns = [x for x in verdict["exchanges"] if x["reference"] == row["opinion_id"]]
        self.assertEqual([x["speaker"] for x in turns], ["ATLAS","NOVA","DEVIL","NOVA","DEVIL","NOVA","DEVIL","NOVA"])
        for token in (*_QUOTES[1:], "달러지수"):
            self.assertIn(token, turns[2]["text"])
        self.assertIn(_QUOTES[0], turns[3]["text"])
        self.assertIn("-6,000명", turns[4]["text"])
        self.assertIn("+22bp", turns[6]["text"])
        events.append(dict(seq=2, kind="REVIEW", data=result, created_ms=CLOSE+12_000))
        self.assertEqual(scene(events, session.summary(events))["phase"], "REVIEWED")
        self.assertEqual(target(events[1], {1:events[0]})["status"], "ELIGIBLE")
        self.assertEqual(team.canonical(data), saved)

    def test_authenticated_reopen_and_verify_without_network(self):
        first = session.first_round
        with TemporaryDirectory() as folder, patch.object(
                session, "first_round", lambda frozen, names=None: first(frozen, session.calculate, names)):
            def reopen():
                return DeskStore(Accounts(Path(folder), "https://preview.example", clock=lambda: CLOSE/1000+10))

            store = reopen()
            user, cookie = store.accounts.handle({"action": "create"}, "", None)

            def command(seq, **values):
                return dict(owner=user["id"], request_id=f"{seq:032x}", expected=seq-1, **values)

            published = store.handle(cookie, command(1, **self.body), lambda: self.current)
            reference = nova(published["team"])["opinion_id"]
            self.current["sources"].clear()
            with patch("agents.analysis_sources._fetch", side_effect=AssertionError):
                for seq, task, q in ((2, "ASK", "원달러 기준환율"), (3, "VERIFY", "직전 고시 대비 원달러 변화율")):
                    request = command(seq, action="brief", task=task, question=q, agent="NOVA",
                                      round_seq=1, reply_seq=0 if seq == 2 else 2)
                    result = reopen().handle(cookie, request, None)
                    reply, = result["dialogue"]["items"][-1]["replies"]
                    self.assertEqual(reply["reference"], reference)
                    self.assertEqual(reply["verification"], "MATCH" if seq == 3 else "NONE")
                    self.assertIn(" ".join(_QUOTES), reply["answer"])
                result = reopen().handle(cookie, command(4, action="brief", task="VERIFY", agent="NOVA",
                                         round_seq=1, reply_seq=2, question="달러지수 검산"), None)
                item = result["dialogue"]["items"][-1]
                self.assertEqual(item["task"], "VERIFY")
                self.assertEqual(item["replies"][0]["verification"], "MATCH")
                self.assertIn("달러 지수 자료가 없어", item["replies"][0]["answer"])
                self.assertNotIn(" KRW", item["replies"][0]["answer"])
                saved = reopen().handle(cookie, {"action":"view"}, None)
                self.assertEqual(saved["dialogue"], result["dialogue"])
                self.assertEqual(saved["team"]["evidence"], published["team"]["evidence"])
                self.assertEqual(nova(saved["team"])["evidence"], _QUOTES)
                self.assertFalse(saved["orders_enabled"])

    def test_nova_timeout_has_no_claim_or_ballot(self):
        def fail(obs):
            if obs["agent"] == "NOVA":
                raise TimeoutExpired("NOVA", 5)
            return session.calculate(obs)

        rows = session.first_round(session.frame(self.current), fail)
        self.assertEqual([row["agent"] for row in rows if row["status"] == "ERROR"], ["NOVA"])
        self.assertNotIn(" KRW", team.canonical(review(rows)))

    def test_rehashed_receipt_quote_or_counter_is_rejected(self):
        original = self.fast(self.current)
        for key in ("rate", "time", "id", "quote", "summary", "counter", "removed"):
            data = deepcopy(original)
            row = nova(data)
            if key == "rate":
                row["metrics"]["fx"]["current"]["usd"] = "1.05"
            elif key == "time":
                row["metrics"]["fx"]["received_ms"] += 1
            elif key == "id":
                row["input_ids"].pop("fx")
            elif key == "quote":
                row["evidence"][-1] = "변경한 증감률"
            elif key == "summary":
                row["summary"] = "변경한 요약"
            elif key == "counter":
                row["counter"][-1] = "변경한 반론"
            else:
                row["metrics"].pop("fx")
            row["opinion_id"] = team.identity({k:v for k,v in row.items() if k != "opinion_id"})
            with self.subTest(key=key):
                for read in (lambda:review(data["opinions"]), lambda:answer(data, "NOVA", "원달러 기준환율"),
                             lambda:session.verify_saved(data, ["NOVA"])):
                    with self.assertRaises(ValueError):
                        read()
