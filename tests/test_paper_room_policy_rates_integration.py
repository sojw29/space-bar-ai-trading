"""Offline ECB policy evidence, isolated research, dialogue and meeting replay."""
from copy import deepcopy
import json
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_bls, analysis_rates, analysis_team as team
from agents import analysis_team_dialogue as dialogue, analysis_team_session as session, analysis_treasury
from agents.analysis_accounts import Accounts
from agents.analysis_app import _analysis_response
from agents.analysis_audit_score import target
from agents.analysis_desk_store import DeskStore
from agents.analysis_research_evidence import project
from agents.analysis_team_answers import answer, replies
from agents.analysis_team_instructions import route
from agents.analysis_team_review import review
from agents.analysis_team_scene import scene
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_bls import CPI, JOBS
    from .test_paper_room_fx import receipt as fx
    from .test_paper_room_policy_rates import receipt
    from .test_paper_room_rates import sample as fed
    from .test_paper_room_team_controls import report
    from .test_paper_room_treasury import CLOSE, sample
else:
    from test_paper_room import candles
    from test_paper_room_bls import CPI, JOBS
    from test_paper_room_fx import receipt as fx
    from test_paper_room_policy_rates import receipt
    from test_paper_room_rates import sample as fed
    from test_paper_room_team_controls import report
    from test_paper_room_treasury import CLOSE, sample


_QUOTES = ["ECB 적용일 2026-09-16 · 예금금리 2.50% · 주요 재융자금리 2.65% · 한계대출금리 2.90%",
           "ECB 적용일 2026-12-23 · 예금금리 2.75% · 주요 재융자금리 2.90% · 한계대출금리 3.15%",
           "ECB 정책금리 · 직전 변경 대비 예금 +25bp · 주요 재융자 +25bp · 한계대출 +25bp · 서버 수신 2026-12-30 22:40:05.017 KST"]
_PROMPTS = ("ECB 정책금리", "직전 변경 대비 ECB 금리 차이")


def nova(data):
    return next(row for row in data["opinions"] if row["agent"] == "NOVA")


class PolicyRound(TestCase):
    def setUp(self):
        bars = candles(200)
        for i, bar in enumerate(bars):
            bar["timestamp_ms"] = CLOSE - (len(bars)-i)*I
        self.old = report(bars)
        self.policy = receipt(CLOSE+5017)
        self.coverage = dict(close_ms=CLOSE, collecting=False, ecb_policy="READY")
        self.current = dict(self.old, sources=dict(ecb_policy=self.policy), source_coverage=self.coverage)
        self.body = dict(action="research", agent="ALL", source="BYBIT", close_ms=CLOSE)

    def combined(self):
        src = self.current["sources"]
        src.update(macro=analysis_rates.parse(fed(), CLOSE+6000), fx=fx(CLOSE+5020),
                   treasury=analysis_treasury.parse(sample(), CLOSE+7000))
        for key, body in (("cpi", CPI), ("empsit", JOBS)):
            src[key] = analysis_bls.parse(key, body, received_ms=CLOSE+5000, close_ms=CLOSE, asof_ms=CLOSE+10_000)
        self.coverage.update(dict.fromkeys(src, "READY"))
        return src

    def fast(self, market):
        frozen = session.frame(market)
        return dict(frame=frozen, opinions=session.first_round(frozen, session.calculate))

    def test_three_independent_signed_changes(self):
        row = nova(self.fast(self.current))
        self.assertEqual(row["evidence"], _QUOTES)
        self.assertEqual(row["metrics"], {"ecb_policy": self.policy})
        # Synthetic negative deposit rate, unchanged refinancing rate and a
        # higher lending rate guard against copying one delta into all columns.
        self.policy["previous"].update(deposit="0.01", refinancing="0.15", lending="0.25")
        self.policy["current"].update(deposit="-0.03", refinancing="0.15", lending="0.30")
        row = nova(self.fast(self.current))
        self.assertIn("예금금리 -0.03%", row["evidence"][1])
        self.assertIn("예금 -4bp · 주요 재융자 +0bp · 한계대출 +5bp", row["evidence"][2])
        self.assertEqual((row["direction"], row["status"]), ("WAIT", "PARTIAL"))

    def test_requires_ready_current_slot_and_two_effective_rows(self):
        original = session.frame(self.old)
        for header in ({}, None, dict(ecb_policy="READY"), dict(self.coverage, close_ms=CLOSE-I),
                       dict(self.coverage, collecting=1), dict(self.coverage, ecb_policy="EXPIRED")):
            self.assertEqual(original, session.frame(dict(self.current, source_coverage=header)))
        for changed in (dict(received_ms=CLOSE+10_001), dict(received_ms=CLOSE-7_200_000),
                        dict(current=self.policy["previous"]), dict(current=dict(self.policy["current"], date="2026-12-31")),
                        dict(provider="other"), dict(unknown=1)):
            bad = dict(self.current, sources=dict(ecb_policy=dict(self.policy, **changed)))
            self.assertEqual(original, session.frame(bad))
        for status in ("DELAYED", "HISTORY"):
            self.assertNotIn("ecb_policy", session.frame(dict(self.current, status=status))["inputs"])
        self.coverage.update(collecting=True, fx="COLLECTING")
        self.assertEqual(session.frame(self.current)["inputs"]["ecb_policy"], self.policy)

    def test_precise_policy_questions_and_unrelated_series(self):
        isolated = self.fast(self.current)
        for q in (*_PROMPTS, "NOVA에게 유럽중앙은행 예금금리 알려줘", "ECB 한계대출금리",
                  "ECB 주요 재융자금리 적용일", "ECB 정책금리 검산", "ECB 한계대출금리는 얼마예요?",
                  "유럽중앙은행(ECB) 한계대출금리는 몇 퍼센트인가요?", "ECB(유럽중앙은행) 기준금리는 몇 %야?",
                  "E.C.B. 정책금리"):
            with self.subTest(q=q):
                self.assertEqual(route(q), dict(view="BRIEF", agent="NOVA", task="VERIFY" if "검산" in q else "ASK"))
                for task in ("ASK", "VERIFY"):
                    reply, = replies(isolated, "NOVA", task, q)
                    self.assertEqual(reply["reference"], nova(isolated)["opinion_id"])
                    self.assertNotIn("질문으로 주문", reply["answer"])
                    for token in (" ".join(_QUOTES), "달러지수", "미국 금리", "의결일", "예측할 수 없습니다"):
                        self.assertIn(token, reply["answer"])
        for action in ("출금", "입금", "실거래", "송금", "주문해", "매수해", "매도해", "정지 해제", "한도 변경", "거래 재개"):
            for q in (f"ECB 한계대출금리 {action}", f"{action} ECB 한계대출금리"):
                self.assertEqual(route(q), dict(view="LOCKED"))
                self.assertNotIn("ECB 적용일", answer(isolated, "NOVA", q)["answer"])
        for q in ("SOFR 금리", "미국 CPI", "달러지수", "금리 근거", "원달러 기준환율", "미국 국채 10년물"):
            for task in ("ASK", "VERIFY"):
                reply, = replies(isolated, "NOVA", task, q)
                self.assertNotRegex(reply["answer"], r"2\.75%|25bp|ECB 적용일")
        self.combined()
        combined = self.fast(self.current)
        for task in ("ASK", "VERIFY"):
            for q in ("ECB 정책금리 전망", "ECB 정책금리 발표일", "ECB 금리 차이", "ECB 금리와 SOFR",
                      "어제 ECB 금리", "지난달 유럽중앙은행 금리", "예상 ECB 정책금리", "ECB 금리와 달러지수",
                      "ECB 정책금리와 원달러 환율", "ECB 금리와 미국 CPI", "ECB 금리 매수해",
                      "일본은행 정책금리", "한국은행 기준금리", "유럽의 기준금리", "유럽 주요 재융자금리",
                      "유럽연합 정책금리", "유럽 예금금리", "EU 기준금리", "캐나다 정책금리", "독일 기준금리"):
                with self.subTest(q=q, task=task):
                    reply, = replies(combined, "NOVA", task, q)
                    self.assertIn("확인할 수 없습니다", reply["answer"])
                    self.assertNotRegex(reply["answer"], r"\d+(?:bp|%| KRW)|ECB 적용일")
        for q, fragment in (("미국 CPI", "-0.1%"), ("비농업 고용·실업률", "-6,000명"),
                            ("미국 국채 2년물과 10년물 차이", "+22bp"), ("SOFR 금리", "+8bp"),
                            ("ECB 원달러 기준환율", "-0.3783%"), ("ECB 정책금리", "예금 +25bp")):
            for task in ("ASK", "VERIFY"):
                reply, = replies(combined, "NOVA", task, q)
                self.assertIn(fragment, reply["answer"])
                self.assertEqual("ECB 적용일" in reply["answer"], q == "ECB 정책금리")

    def test_missing_policy_is_not_an_fx_question_or_a_withdrawal(self):
        self.combined().pop("ecb_policy")
        for data in (self.fast(self.current), self.fast(self.old)):
            for task in ("ASK", "VERIFY"):
                for q in (*_PROMPTS, "ECB 한계대출금리", "유럽중앙은행(ECB) 한계대출금리는 얼마예요?"):
                    reply, = replies(data, "NOVA", task, q)
                    self.assertIn("유럽중앙은행 정책금리 자료가 없어", reply["answer"])
                    self.assertIn("새 회의", reply["answer"])
                    self.assertNotRegex(reply["answer"], r"통화쌍|원달러|주문|계좌|\d+(?:bp|%| KRW)")
            self.assertIn("질문으로 주문", answer(data, "NOVA", "ECB 한계대출금리 출금")["answer"])

    def test_prior_consults_and_briefs_keep_their_original_text_and_citations(self):
        self.combined().pop("ecb_policy")
        first = session.first_round
        with patch.object(session, "first_round", lambda frozen: first(frozen, session.calculate)):
            data = session.research(self.body, self.current, [])
        events = [dict(seq=1, kind="RESEARCH", data=data, created_ms=CLOSE+11_000)]

        def append(kind, payload):
            events.append(dict(seq=len(events)+1, kind=kind, data=payload, created_ms=CLOSE+11_000+len(events)))

        # Simulate the earlier answer path: without a policy receipt, even
        # a policy question used to reach the currency-pair fallback.
        queries = ("미국 CPI", "ECB 원달러 기준환율", "ECB 정책금리", "ECB 한계대출금리 출금")
        with patch("agents.analysis_policy_evidence.explain", return_value=None):
            for q in queries:
                append("CONSULT", session.research(dict(self.body, action="consult", agent="NOVA", question=q),
                                                   None, events))
                append("BRIEF", dialogue.prepare(dict(agent="NOVA", question=q, task="ASK",
                                                       round_seq=1, reply_seq=0), events))
        archived = team.canonical(events)
        with patch.object(session, "_answer", side_effect=AssertionError), patch.object(
                dialogue, "replies", side_effect=AssertionError):
            saved = session.summary(events)
            self.assertEqual(scene(events, saved)["phase"], "PUBLISHED")
            items = dialogue.summary(events)["items"]
        expected = ("CPI-U", "1328.3514 KRW", "통화쌍", "질문으로 주문")
        for entry, item, fragment in zip(saved["questions"], items, expected, strict=True):
            reply, = item["replies"]
            self.assertEqual(entry["reference"], nova(data)["opinion_id"])
            self.assertEqual(entry["answer"], reply["answer"])
            self.assertIn(fragment, entry["answer"])
        new = dialogue.prepare(dict(agent="NOVA", question="ECB 정책금리", task="ASK",
                                    round_seq=1, reply_seq=0), events)
        self.assertIn("정책금리 자료가 없어", new["replies"][0]["answer"])
        self.assertEqual(team.canonical(events), archived)

    def test_frozen_research_review_and_private_boundary(self):
        src = self.combined()
        without = dict(self.current, sources={k:v for k,v in src.items() if k != "ecb_policy"})
        baseline = review(self.fast(without)["opinions"])
        public = json.loads(_analysis_response(self.current, None)[0])
        self.assertNotIn("sources", public)
        self.assertNotIn("refinancing", team.canonical(public))
        with patch("agents.analysis_sources._fetch", side_effect=AssertionError):
            data = session.research(self.body, self.current, [])
        row = nova(data)
        self.assertEqual([r["agent"] for r in data["opinions"] if "ecb_policy" in r["input_ids"]], ["NOVA"])
        self.assertEqual((row["status"], row["direction"], row["family"]), ("PARTIAL", "WAIT", "MACRO"))
        self.assertEqual(row["metrics"]["ecb_policy"], self.policy)
        self.assertEqual(row["evidence"][-12:-9], _QUOTES)
        events = [dict(seq=1, kind="RESEARCH", data=data, created_ms=CLOSE+11_000)]
        evidence = project(events, session.summary(events))["evidence"]["inputs"]
        self.assertEqual(evidence["ecb_policy"], dict(id=team.identity(self.policy), status="READY", count=2,
                         label="유럽중앙은행 · 정책금리 · 2026-09-16 → 2026-12-23"))
        saved = team.canonical(data)
        self.policy["current"]["deposit"] = "1.00"
        src.clear()
        self.assertEqual(session.verify_saved(data, ["NOVA"]), {"NOVA": "MATCH"})
        result = session.research(dict(self.body, action="review"), self.current, events)
        verdict = result["review"]
        for key in ("votes", "decision", "entry_blocked", "orders_enabled", "shield_veto"):
            self.assertEqual(verdict[key], baseline[key])
        turns = [x for x in verdict["exchanges"] if x["reference"] == row["opinion_id"]]
        self.assertEqual([x["speaker"] for x in turns], ["ATLAS", "NOVA"] + ["DEVIL", "NOVA"]*4)
        for token in (*_QUOTES[1:], "달러지수"):
            self.assertIn(token, turns[2]["text"])
        self.assertIn(_QUOTES[0], turns[3]["text"])
        self.assertIn("-0.3783%", turns[4]["text"])
        self.assertIn("-6,000명", turns[6]["text"])
        self.assertIn("+22bp", turns[8]["text"])
        events.append(dict(seq=2, kind="REVIEW", data=result, created_ms=CLOSE+12_000))
        self.assertEqual(scene(events, session.summary(events))["phase"], "REVIEWED")
        self.assertEqual(target(events[1], {1:events[0]})["status"], "ELIGIBLE")
        self.assertEqual(team.canonical(data), saved)

    def test_authenticated_reopen_without_live_data(self):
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
                for seq, task in ((2, "ASK"), (3, "VERIFY")):
                    request = command(seq, action="brief", task=task, question=_PROMPTS[seq-2], agent="NOVA",
                                      round_seq=1, reply_seq=0 if seq == 2 else 2)
                    result = reopen().handle(cookie, request, None)
                    reply, = result["dialogue"]["items"][-1]["replies"]
                    self.assertEqual(reply["reference"], reference)
                    self.assertEqual(reply["verification"], "MATCH" if seq == 3 else "NONE")
                    self.assertIn(" ".join(_QUOTES), reply["answer"])
                saved = reopen().handle(cookie, {"action":"view"}, None)
                self.assertEqual(saved["dialogue"], result["dialogue"])
                self.assertEqual(saved["team"]["evidence"], published["team"]["evidence"])
                self.assertEqual(nova(saved["team"])["evidence"], _QUOTES)
                self.assertFalse(saved["orders_enabled"])

    def test_nova_timeout_has_no_policy_claim(self):
        def fail(obs):
            if obs["agent"] == "NOVA":
                raise TimeoutExpired("NOVA", 5)
            return session.calculate(obs)

        frozen = session.frame(self.current)
        rows = session.first_round(frozen, fail)
        self.assertEqual([row["agent"] for row in rows if row["status"] == "ERROR"], ["NOVA"])
        self.assertNotIn("ECB 적용일", team.canonical(review(rows)))
        result = answer(dict(frame=frozen, opinions=rows), "NOVA", "ECB 한계대출금리")["answer"]
        self.assertIn("분석 시간 초과", result)
        self.assertNotRegex(result, "주문|계좌|ECB 적용일")

    def test_rehashed_policy_or_rewritten_explanation_is_rejected(self):
        first = session.first_round
        with patch.object(session, "first_round", lambda frozen: first(frozen, session.calculate)):
            original = session.research(self.body, self.current, [])
        for key in ("rate", "time", "id", "quote", "summary", "counter", "removed"):
            data = deepcopy(original)
            row = nova(data)
            if key == "rate":
                row["metrics"]["ecb_policy"]["current"]["deposit"] = "2.76"
            elif key == "time":
                row["metrics"]["ecb_policy"]["received_ms"] += 1
            elif key == "id":
                row["input_ids"].pop("ecb_policy")
            elif key == "quote":
                row["evidence"][-1] = "변경한 금리 차이"
            elif key == "summary":
                row["summary"] = "변경한 요약"
            elif key == "counter":
                row["counter"][-1] = "변경한 반론"
            else:
                row["metrics"].pop("ecb_policy")
            row["opinion_id"] = team.identity({k:v for k,v in row.items() if k != "opinion_id"})
            with self.subTest(key=key):
                for read in (lambda:review(data["opinions"]), lambda:answer(data, "NOVA", _PROMPTS[0]),
                             lambda:session.verify_saved(data, ["NOVA"])):
                    with self.assertRaises(ValueError):
                        read()
