"""NOVA's point-in-time release questions use the original, validated opinion."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_team_session as session
from agents.analysis_rates import parse as rates
from agents.analysis_team import canonical
from agents.analysis_team_answers import answer, replies
from agents.analysis_team_instructions import route
from agents.analysis_treasury import parse as yields
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_bls import CPI, JOBS, ms, read
    from .test_paper_room_rates import sample as fed
    from .test_paper_room_team_controls import report
    from .test_paper_room_treasury import CLOSE, sample
else:
    from test_paper_room import candles
    from test_paper_room_bls import CPI, JOBS, ms, read
    from test_paper_room_rates import sample as fed
    from test_paper_room_team_controls import report
    from test_paper_room_treasury import CLOSE, sample


class ReleaseQuestions(TestCase):
    @classmethod
    def setUpClass(cls):
        bars = candles(200)
        for i, bar in enumerate(bars):
            bar["timestamp_ms"] = CLOSE - (len(bars)-i)*I
        cls.view = report(bars)
        cls.receipts = dict(cpi=read(CPI, "cpi", at=CLOSE+8000), empsit=read(JOBS, "empsit", at=CLOSE+9000),
                            treasury=yields(sample(), CLOSE+7000), macro=rates(fed(), CLOSE+5000))
        cls.both = cls.round(*cls.receipts)

    @classmethod
    def round(cls, *keys):
        coverage = dict(close_ms=CLOSE, collecting=False, **dict.fromkeys(keys, "READY"))
        view = dict(cls.view, sources={k: cls.receipts[k] for k in keys}, source_coverage=coverage)
        frozen = session.frame(view)
        return dict(frame=frozen, opinions=session.first_round(frozen, session.calculate))

    def ask(self, text, data=None):
        data = self.both if data is None else data
        row = next(r for r in data["opinions"] if r["agent"] == "NOVA")
        reply = answer(data, "NOVA", text)
        self.assertEqual(reply["reference"], row["opinion_id"])
        self.assertTrue(reply["answer"].endswith(row["opinion_id"]))
        return reply["answer"]

    def test_korean_questions_select_the_requested_receipt(self):
        before = canonical(self.both)
        with patch("agents.analysis_sources._fetch", side_effect=AssertionError):
            for text, terms, absent in (
                ("미국 CPI", ("2026-11", "전월 대비 -0.1% (계절조정)", "전년 대비 +3.7% (계절조정 전)"), "4.0%"),
                ("미국 CPI 전월 대비와 전년 대비 변화", ("USDL-26-1764", "KST", "서버 수신"), "USDL-26-1747"),
                ("NOVA에게 미국 소비자물가지수 알려줘", ("CPI-U", "공개 가능", "2026-12-10 22:30"), "실업률"),
                ("비농업 고용·실업률", ("2026-11", "증감 -6,000명", "실업률 4.0%"), "3.7%"),
                ("미국 비농업 고용 증감과 실업률", ("USDL-26-1747", "증감 -6,000명", "실업률 4.0%"), "CPI-U"),
                ("미국 NFP", ("2026-12-04 22:30", "-6,000명"), "USDL-26-1764"),
                ("미국 물가 근거와 출처", ("USDL-26-1764", "전년 대비 +3.7%"), "실업률"),
                ("미국 CPI와 고용 지표", ("-0.1%", "-6,000명"), "SOFR"),
            ):
                with self.subTest(text=text):
                    self.assertEqual(route(text), dict(view="BRIEF", agent="NOVA", task="ASK"))
                    body = self.ask(text)
                    for term in terms:
                        self.assertIn(term, body)
                    self.assertNotIn(absent, body)
                    self.assertNotRegex(body, "8bp|22bp|5.07%|4.14%")
        self.assertEqual(canonical(self.both), before)

    def test_kst_schedule_is_chronological_and_not_a_forecast(self):
        for text in ("다음 BLS 발표 일정", "미국 CPI와 고용 다음 발표 일정", "미국 노동통계국 발표 일정"):
            self.assertEqual(route(text), dict(view="BRIEF", agent="NOVA", task="ASK"))
            body = self.ask(text)
            self.assertLess(body.index("2027-01-08 22:30"), body.index("2027-01-13 22:30"))
            self.assertIn("실제 공표 시각", body)
            self.assertNotRegex(body, "%|6,000명")
        body = self.ask("미국 CPI 다음 발표일이 언제야?")
        self.assertIn("2027-01-13 22:30", body)
        self.assertNotIn("USDL-26-1747", body)

    def test_only_same_release_monthly_changes_are_compared(self):
        before = canonical(self.both)
        with patch("agents.analysis_sources._fetch", side_effect=AssertionError):
            for text in ("미국 CPI 전월비를 직전 달과 비교해줘", "미국 CPI 전월비 차이",
                         "NOVA에게 미국 소비자물가지수 전월 대비 차이 알려줘", "미국 CPI-U MoM 비교",
                         "미국 CPI 전월비 차이 검산해줘"):
                with self.subTest(text=text):
                    task = "VERIFY" if "검산" in text else "ASK"
                    self.assertEqual(route(text), dict(view="BRIEF", agent="NOVA", task=task))
                    reply, = replies(self.both, "NOVA", task, text)
                    body = reply["answer"]
                    self.assertIn("2026-11 CPI-U · 전월 대비 -0.1% (계절조정)", body)
                    self.assertIn("2026-10 전월비 +0.4% · 전월비 차이 -0.5%p", body)
                    self.assertIn("USDL-26-1764", body)
                    self.assertIn("서버 수신", body)
                    self.assertIn("판단할 수 없습니다", body)
                    self.assertNotRegex(body, r"실업률|SOFR|bp|2026-09")
                    self.assertTrue(body.endswith(reply["reference"]))
        self.assertEqual(canonical(self.both), before)

    def test_old_receipt_keeps_original_claim_and_withholds_unrecorded_comparison(self):
        old = {k: v for k, v in self.receipts["cpi"].items() if not k.startswith("previous_")}
        with patch.dict(self.receipts, cpi=old):
            data = self.round(*self.receipts)
        normal = self.ask("미국 CPI", data)
        self.assertIn("전월 대비 -0.1% (계절조정) · 전년 대비 +3.7% (계절조정 전) USDL-26-1764", normal)
        self.assertNotIn("전월비 차이", normal)
        for saved in (data, self.round("empsit")):
            body = self.ask("미국 CPI 전월비를 직전 달과 비교해줘", saved)
            self.assertIn("직전 달과의 차이를 확인할 수 없습니다", body)
            self.assertNotRegex(body, r"[0-9]%|USDL-|[0-9]bp|6,000명")

    def test_no_other_country_month_series_or_forecast_substitution(self):
        for text in ("한국 CPI", "독일 실업률", "2025년 CPI", "어제 NFP", "지난달 미국 비농업 고용",
                     "CPI와 FOMC 일정", "다음 CPI 수치", "근원 CPI", "고용 예상치",
                     "한국 CPI 전월비 차이", "근원 CPI 전월비 차이", "미국 CPI 전년비 차이",
                     "미국 CPI 전월비와 전년비 차이", "미국 CPI 전월비와 실업률 차이",
                     "미국 CPI 전월비를 다음 달과 비교해줘", "미국 CPI 전월비를 9월과 비교해줘",
                     "미국 CPI 전월비 차이 예상치", "비농업 고용 전월비 차이",
                     "CPI BTC 가격 영향", "실업률 변화", "CPI와 PCE 비교", "일본 물가", "미국 CPI 매수해"):
            with self.subTest(text=text):
                body = self.ask(text)
                self.assertIn("확인할 수 없습니다", body)
                self.assertNotRegex(body, r"[0-9]%|USDL-|[0-9]bp|6,000명")
        self.assertEqual(route("미국 CPI 매수해"), dict(view="LOCKED"))

    def test_partial_receipts_and_old_rounds_do_not_use_unrelated_figures(self):
        for saved, query, label in (("cpi", "미국 실업률", "고용 지표"), ("empsit", "미국 CPI", "물가 지표")):
            data = self.round(saved)
            body = self.ask(query, data)
            self.assertIn(label + " 자료가 없어", body)
            self.assertNotRegex(body, r"[0-9]%|USDL-|[0-9]bp|6,000명")
            mixed = self.ask("다음 BLS 발표 일정", data)
            self.assertIn(self.receipts[saved]["issue"], mixed)
            self.assertIn(label + " 자료가 없어", mixed)
            self.assertNotRegex(self.ask("뉴욕 연은 금리", data), r"[0-9]%|USDL-|[0-9]bp|6,000명")
        old = self.round("macro", "treasury")
        for text in ("미국 CPI", "비농업 고용·실업률", "다음 BLS 발표 일정", "미국 물가", "BLS 보고서"):
            body = self.ask(text, old)
            self.assertIn("수치와 방향을 판단할 수 없습니다", body)
            self.assertNotRegex(body, r"[0-9]%|USDL-|[0-9]bp")
        self.assertIn("+8bp", self.ask("뉴욕 연은 금리"))
        self.assertIn("+22bp", self.ask("미국 국채 10년물"))
        self.assertNotIn("CPI-U", self.ask("미국 국채 10년물"))

    def test_unequal_months_remain_separate_when_employment_updates_first(self):
        # Synthetic rollover, not an observed October CPI release.
        close = ms("2026-12-07T16:10")
        bars = candles(200)
        for i, bar in enumerate(bars):
            bar["timestamp_ms"] = close - (len(bars)-i)*I
        earlier = CPI.replace(b"NOVEMBER", b"OCTOBER").replace(b"in November", b"in October")
        earlier = earlier.replace(b"for December 2026", b"for November 2026")
        earlier = earlier.replace(b"Thursday, December 10, 2026", b"Tuesday, November 10, 2026")
        earlier = earlier.replace(b"Wednesday, January 13, 2027", b"Thursday, December 10, 2026")
        earlier = earlier.replace(b" after rising 0.4 percent in October and 0.6 percent in September", b"")
        inputs = dict(cpi=read(earlier, "cpi", at=close+8000), empsit=read(JOBS, "empsit", at=close+9000))
        coverage = dict(close_ms=close, collecting=False, cpi="READY", empsit="READY")
        frame = session.frame(dict(report(bars), sources=inputs, source_coverage=coverage))
        data = dict(frame=frame, opinions=session.first_round(frame, session.calculate))
        joint = self.ask("미국 CPI와 실업률", data)
        for part in ("2026-10 CPI-U", "2026-11 고용", "기준월이 달라"):
            self.assertIn(part, joint)
        self.assertNotIn("기준월이 달라", self.ask("미국 CPI", data))
        self.assertNotIn("기준월이 달라", self.ask("미국 CPI와 실업률"))

    def test_brief_and_tamper_guards(self):
        body, = replies(self.both, "NOVA", "ASK", "미국 CPI")
        self.assertEqual(body["answer"], self.ask("미국 CPI"))
        for target in ("frame", "receipt", "metrics"):
            with self.subTest(target=target):
                data = deepcopy(self.both)
                if target == "frame":
                    del data["frame"]
                elif target == "receipt":
                    data["frame"]["inputs"]["cpi"]["yearly_nsa_pct"] = 98.0
                else:
                    row = next(r for r in data["opinions"] if r["agent"] == "NOVA")
                    row["metrics"]["cpi"]["yearly_nsa_pct"] = 98.0
                with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                    self.ask("미국 CPI", data)
