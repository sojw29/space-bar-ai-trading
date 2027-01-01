"""Read-only intent routing and independent frozen evidence verification."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

from agents.analysis_team import canonical, first_round, calculate, identity
from agents import analysis_team_session as session
from agents.analysis_team_instructions import route
from agents.analysis_team_answers import answer

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_review_memory import completed, _append
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_review_memory import completed, _append
    from test_paper_room_team_controls import report


class Instructions(TestCase):
    def test_owner_requests_choose_a_target_without_executing_anything(self):
        for text, name, task in (
            ("이더리움과 비트코인을 비교해줘.", "HUNTER", "ASK"),
            ("BTC와 SOL 상대 강도 검산", "HUNTER", "VERIFY"),
            ("SOLUSDT ETHUSDT 후보 순위", "HUNTER", "ASK"),
            ("OKX와 Bybit의 종가 차이는?", "FLOW", "ASK"),
            ("QUANT에게 과거 유사 사례를 물어봐.", "QUANT", "ASK"),
            ("반대 의견만 모아서 보여줘.", "ORG", "COUNTER"),
            ("오늘 가장 중요한 뉴스가 뭐야?", "PULSE", "ASK"),
            ("PULSE 오늘 ETH 뉴스 몇 건이야?", "PULSE", "ASK"),
            ("어제 이더리움 관련 기사는?", "PULSE", "ASK"),
            ("오늘 SOL RSS 언급 수", "PULSE", "ASK"),
            ("PULSE 어제 솔라나 기사 언급은 몇 건이야?", "PULSE", "ASK"),
            ("지난 회의 예측이 맞았어?", "MEMORY", "ASK"),
            ("7인 제출 #2 결과가 맞았어?", "MEMORY", "ASK"),
            ("당시 보관함 기준 7인 제출 #2의 청산 손익은?", "MEMORY", "ASK"),
            ("당시 보관함 기준 7인 제출 #2의 주문 심사 결과는?", "MEMORY", "ASK"),
            ("7명 회의 결과", "MEMORY", "ASK"),
            ("V26 적중 여부", "MEMORY", "ASK"),
            ("이전 회의 결과 알려줘", "MEMORY", "ASK"),
            ("유사 회의에서의 결론은?", "MEMORY", "ASK"),
            ("5번 회의 결과", "MEMORY", "ASK"),
            ("회의 #6 결과가 맞았어?", "MEMORY", "ASK"),
            ("회의 6번 결과", "MEMORY", "ASK"),
            ("15인 회의 결과", "MEMORY", "ASK"),
            ("오늘 회의 결과", "MEMORY", "ASK"),
            ("테이커 매수 체결", "FLOW", "ASK"),
            ("5분봉 거래량 중 체결 표본 비중은?", "WHALE", "ASK"),
            ("WHALE에게 5분봉 거래량 중 체결 표본 비중은?", "WHALE", "ASK"),
            ("QUANT 유사 구간 표본 크기는?", "QUANT", "ASK"),
            ("어제 회의 결과가 맞았어?", "MEMORY", "ASK"),
            ("이번 달 손실 원인을 분석해줘.", "MEMORY", "ASK"),
            ("지금 가장 성과가 좋은 전략은 뭐야?", "STRATEGY_DESK", "ASK"),
            ("SHIELD가 거부한 이유를 설명해줘.", "SHIELD", "ASK"),
            ("지난번 실패했던 전략과 비교해줘.", "STRATEGY_DESK", "ASK"),
            ("오늘 업무를 보고해줘.", "SECRETARY", "ASK"),
            ("시장 분석실에 누락 자료를 확인해줘.", "MARKET", "GAPS"),
            ("chart를 다시 계산해줘", "CHART", "VERIFY"),
            ("운영팀에 무효 조건을 물어봐", "OFFICE", "CONDITIONS"),
        ):
            with self.subTest(text=text):
                self.assertEqual(route(text), dict(view="BRIEF", agent=name, task=task))
        for text, view in (
            ("비트코인 긴급회의 열어줘.", "MEETING"), ("BTCUSDT 회의를 소집해 줘", "MEETING"),
            ("모든 신규 모의거래를 중지해.", "STOP"),
            ("개인 모의 매수 체결 여부 확인", "PAPER"), ("내 주문 체결됐어?", "PAPER"),
            ("FLOW 내 주문 체결", "PAPER"), ("모의 매수 체결 주문해", "LOCKED"),
            ("ETH 매수해", "LOCKED"), ("SOL 회의 열어줘", "NO_MARKET"),
            ("ETH 뉴스 보고 매수해", "LOCKED"), ("SOL 뉴스 보고 정지 해제", "LOCKED"),
            ("ETH 뉴스 회의 소집", "NO_MARKET"), ("ETH와 SOL 뉴스 비교", "NO_MARKET"),
            ("ETH 회의를 열어줘.", "NO_MARKET"), ("BTC 매수해", "LOCKED"),
            ("긴급 정지 해제해", "LOCKED"), ("CHART와 QUANT", "CHOOSE"),
            ("모의거래를 중지하지 마", "CHOOSE"), ("WHATLAS 담당", "CHOOSE"),
            ("비트코인 회의 열어줘 라고 적힌 뉴스", "BRIEF"),
        ):
            with self.subTest(text=text):
                self.assertEqual(route(text)["view"], view)

    def test_missing_series_stay_separate_from_available_market_prices_and_rates(self):
        market = report(candles(71))
        frozen = session.frame(market)
        data = dict(frame=frozen, opinions=first_round(frozen, calculate))
        canonical_before = canonical(data)
        for query, name, terms in (
            ("미결제 약정이 늘었어?", "FLOW", ["미결제약정"]),
            ("BTC 호가와 스프레드 분석", "FLOW", ["호가 잔량", "매수·매도"]),
            ("현재 펀딩 금리와 강제 청산 통계", "FLOW", ["펀딩비", "강제 청산"]),
            ("비트코인 펀딩비 얼마야?", "FLOW", ["펀딩비"]),
            ("BTC OI", "FLOW", ["미결제약정"]),
            ("FLOW OI 값", "FLOW", ["미결제약정"]),
            ("BTC NFP 발표", "NOVA", ["고용 지표"]),
            ("OI, funding rate", "FLOW", ["미결제약정", "펀딩비"]),
            ("10년 국채금리", "NOVA", ["국채 수익률"]),
            ("NOVA 달러지수와 고용 지표", "NOVA", ["달러 지수", "고용 지표"]),
            ("CPI와 FOMC 일정", "NOVA", ["물가 지표", "공식 발표 일정"]),
            ("환율 알려줘", "NOVA", ["환율"]),
            ("온체인 자금 이동과 거래소 순유입", "WHALE", ["지갑 이동"]),
        ):
            with self.subTest(query=query):
                self.assertEqual(route(query), dict(view="BRIEF", agent=name, task="ASK"))
                item = answer(data, name, query)
                self.assertIn("자료가 없어", item["answer"])
                self.assertIn("필요합니다", item["answer"])
                for word in terms:
                    self.assertIn(word, item["answer"])
                self.assertTrue(item["answer"].endswith(item["reference"]))
        self.assertEqual(canonical(data), canonical_before)
        self.assertEqual(route("COIN")["view"], "CHOOSE")
        self.assertEqual(route("BTC 코인 차트 신호가 어때?")["agent"], "CHART")
        self.assertEqual(route("펀딩비 보고 매수해")["view"], "LOCKED")
        self.assertEqual(route("FLOW 내 주문 체결 호가 알려줘")["view"], "PAPER")
        self.assertEqual(route("비트코인 호가를 QUANT에게")["agent"], "QUANT")

    def test_recall_distinguishes_future_boundary_and_no_linked_assessment(self):
        events = completed(n=65)
        for n, expected in ((66, "마감되는"), (71, "마감되는"), (72, "기준 봉에서 끝났습니다"),
                            (73, "검토 번호의 기록")):
            frozen = session.frame(report(candles(n)), events=events)
            data = dict(frame=frozen, opinions=first_round(frozen, calculate))
            text = answer(data, "MEMORY", "회의 #2 결과")["answer"]
            self.assertIn(expected, text)
            self.assertNotIn("%", text)

    def test_pending_committee_never_borrows_another_assessment_or_a_private_transcript(self):
        events = completed(audited=True)
        _append(events, report(candles(74)), "research", "review", "finish")
        frozen = session.frame(report(candles(80)), events=events)
        data = dict(frame=frozen, opinions=first_round(frozen, calculate))
        def ask(text):
            return answer(data, "MEMORY", text)["answer"]
        last = ask("지난 회의 예측이 맞았어?")
        self.assertIn("연구 검토 6번", last)
        self.assertIn("사후 평가가 아직 없어", last)
        self.assertNotIn("평가 기록 4번", last)
        self.assertNotIn("%", last)
        similar = ask("유사 회의 결과와 예측은?")
        self.assertIn("같은 국면의 종료 기록은 2건", similar)
        self.assertIn("SHIELD", similar)
        prior = ask("2번 회의 결과 알려줘")
        self.assertIn("연구 검토 2번", prior)
        self.assertIn("연결된 평가 기록 4번", prior)
        self.assertIn("%", prior)
        for q in ("회의 #2 결과", "15인 회의 2번", "지난 회의 #2 결과", "회의 번호 2번 결과"):
            self.assertEqual(ask(q), prior, q)
        for q in ("회의 #6 결과가 맞았어?", "15인 회의 #6", "회의 6번 결과"):
            self.assertEqual(ask(q), last, q)
        for q in ("지난 회의 #2와 #6", "회의 #2x", "어제 오늘 회의", "회의 #02", "회의 #2.5",
                  "지난 회의 #2 #오류", "회의 #2 6 결과", "평가 #4의 회의 결과", "15인 회의 #",
                  "지난달 회의 결과", "회의 #999", "회의 #٠٢"):
            reply = ask(q)
            self.assertNotIn("연구 검토", reply, q)
            self.assertNotIn("평가 기록", reply, q)
            self.assertNotIn("%", reply, q)
        for question in ("어제 회의 결과", "1번 회의 결과", "9번 회의 결론"):
            self.assertIn("찾지 못했습니다", ask(question))
        self.assertNotIn("PRIVATE_", last + prior + similar)
        self.assertEqual(session.verify_saved(dict(data, source="BYBIT", close_ms=frozen["close_ms"]),
                                              ["MEMORY"]), {"MEMORY":"MATCH"})

    def test_korean_particle_after_hash_seven_is_not_the_legacy_seven_person_desk(self):
        events = completed(audited=True)
        _append(events, report(candles(74)), "research", "consult", "review", "finish")
        _append(events, report(candles(80)), "research")
        for question in ("회의 #7인데 결과는?", "지난 15인 회의 #7인가?", "회의 #7 결과"):
            reply = answer(events[-1]["data"], "MEMORY", question)["answer"]
            self.assertIn("연구 검토 7번", reply)
            self.assertNotIn("7인 제출", reply)
            self.assertNotIn("평가 기록 4번", reply)

    def test_legacy_names_remain_distinct_from_new_analysts(self):
        for name in ("COMMANDER", "APEX", "ORBIT", "ECHO", "ATLAS", "QUANT", "PULSE"):
            self.assertEqual(route(f"7인 {name}의 근거는?"), dict(view="LEGACY", agent=name))
            expected = "BRIEF" if name in ("ATLAS", "QUANT", "PULSE") else "LEGACY"
            self.assertEqual(route(f"{name}의 근거는?")["view"], expected)

    def test_order_lookup_is_an_explicit_read_only_request_for_one_number_or_history(self):
        provider = Mock()
        for question, seq in (("모의 주문 회고 보여줘.", None), ("내 주문 이력을 확인해줘", None),
                              ("내 주문 3번은 왜 취소됐어?", 3), ("주문 #1", 1),
                              ("모의 매도 주문 22번의 남은 수량 알려줘", 22),
                              ("개인 모의 주문 번호 #999번 만료 사유", 999)):
            with self.subTest(question=question):
                self.assertEqual(route(question, provider=provider), dict(view="ORDERS", seq=seq))
        provider.classify.assert_not_called()
        for question in ("주문 1번 취소해줘", "주문 #3 매도해", "주문 3번을 취소하고 새 주문해",
                         "주문 2번과 3번", "주문 0번", "주문 1.2번", "주문 #001", "주문 -1번",
                         "주문 1번에 대한 뉴스", "ETH 주문 2번", "주문 회고를 파일로 저장"):
            self.assertNotEqual(route(question)["view"], "ORDERS")
        provider.classify.return_value = {"view": "ORDERS", "seq": 3}
        self.assertEqual(route("자료를 찾아줘", provider=provider), dict(view="CHOOSE"))

    def test_outcomes_distinguish_paper_execution_from_directional_accuracy_and_order_ids(self):
        provider = Mock()
        for question, seq in (("7인 제출 결과 비교", None), ("무주문 포함 7인 성과", None),
                              ("7인 제출 #7 체결 결과 보여줘", 7), ("제출 7번 모의 손익", 7),
                              ("7인 제출별 모의 손익 비교해 주세요.", None), ("7인 제출 체결 결과", None),
                              ("7인 제출 번호 19의 모의 손익을 알려줘", 19),
                              ("제출 #999999999 체결 결과 확인", 999999999)):
            with self.subTest(question=question):
                self.assertEqual(route(question, provider=provider), dict(view="OUTCOMES", seq=seq))
        provider.classify.assert_not_called()
        self.assertEqual(route("7인 제출 #2 결과가 맞았어?"), dict(view="BRIEF", agent="MEMORY", task="ASK"))
        self.assertEqual(route("내 주문 7번 체결량"), dict(view="ORDERS", seq=7))
        self.assertEqual(route("7인 제출 #7 체결 결과 보고 매수해"), dict(view="LOCKED"))
        self.assertEqual(route("ETH 제출 7번 모의 손익"), dict(view="NO_MARKET"))
        for question in ("제출 결과 비교", "7인 성과", "7인 제출 #7", "7인 제출 7 모의 손익",
                         "제출 #0 체결 결과", "제출 #03 모의 손익", "제출 1000000000번 모의 손익",
                         "제출 #7 1 체결 결과", "제출 #7과 #8 체결 결과 비교", "7인 제출 #7.5 체결 결과",
                         "주문 #7 체결 결과", "15인 제출 #7 체결 결과", "7인 제출 결과 비교 파일 저장",
                         "7인 제출 #7 모의 손익과 내 주문 #2", "7인 제출 결과 비교 후 정지"):
            with self.subTest(question=question):
                self.assertNotEqual(route(question)["view"], "OUTCOMES")
        provider.classify.return_value = dict(view="OUTCOMES", seq=7)
        self.assertEqual(route("자료를 보여줘", provider=provider), dict(view="CHOOSE"))

    def test_optional_classifier_has_no_account_context_or_command_authority(self):
        classifier = Mock()
        text = "이 숫자는 뭐지?"
        self.assertEqual(route(text), dict(view="CHOOSE"))
        classifier.classify.return_value = ("CHART", "ASK")
        self.assertEqual(route(text, provider=classifier), dict(view="BRIEF", agent="CHART", task="ASK"))
        classifier.classify.assert_called_once_with(text)
        for instruction in ("risk_stop", {"view": "STOP"}, ("EXECUTOR", "PAPER_BUY"), ("user", "ASK")):
            classifier.classify.return_value = instruction
            self.assertEqual(route(text, provider=classifier), dict(view="CHOOSE"))
        classifier.classify.side_effect = TimeoutError("do not log")
        self.assertEqual(route(text, provider=classifier), dict(view="CHOOSE"))
        classifier.reset_mock()
        for secret in ("a"*43, "API_KEY=example", "복구 코드 = example"):
            with self.assertRaisesRegex(ValueError, "DESK_QUESTION_PRIVATE"):
                route(secret, provider=classifier)
        route("시장을 분석하는 CHART에게 물어봐.", provider=classifier)
        classifier.classify.assert_not_called()

    def test_recall_requires_one_explicit_research_number_and_a_historical_request(self):
        provider = Mock()
        for question, seq in (("분석 #7 당시 회의 보여줘", 7), ("독립 분석 7번 당시 회의", 7),
                              ("재분석 #9 당시 기억 알려줘", 9), ("15인 분석 #7 당시 회의 기록", 7),
                              ("15인 독립 분석 번호 18 당시의 회의 기록을 보여 주세요.", 18),
                              ("재분석 번호 #22번 당시 기억을 확인해줘?", 22),
                              ("분석#999999999당시회의", 999999999)):
            with self.subTest(question=question):
                self.assertEqual(route(question, provider=provider), dict(view="RECALL", seq=seq))
        provider.classify.assert_not_called()
        for question in ("분석 당시 회의", "분석 7 당시 회의", "분석 #0 당시 회의", "분석 07번 당시 기억",
                         "분석 #7.1 당시 회의", "분석 #-7 당시 회의", "분석 #٧ 당시 회의",
                         "분석 #1000000000 당시 회의", "분석 #7 2 당시 회의", "분석 #7과 #9 당시 회의",
                         "분석 #7 회의", "분석 #7 당시 회의 열어줘", "분석 #7 당시 회의 저장",
                         "7인 제출 #7 당시 회의", "7인 분석 #7 당시 회의", "모의 주문 #7 당시 회의",
                         "내 주문 #2 및 분석 #7 당시 회의", "분석 #7 당시 기억과 BTC 주문", "XRP 분석 #7 당시 회의"):
            with self.subTest(question=question):
                self.assertNotEqual(route(question)["view"], "RECALL")
        self.assertEqual(route("분석 #7 당시 회의 보여주고 매수해"), dict(view="LOCKED"))
        self.assertEqual(route("ETH 분석 #7 당시 회의"), dict(view="NO_MARKET"))
        self.assertEqual(route("주문 #7"), dict(view="ORDERS", seq=7))
        provider.classify.return_value = dict(view="RECALL", seq=7)
        self.assertEqual(route("자료를 보여줘", provider=provider), dict(view="CHOOSE"))


class VerifySaved(TestCase):
    def setUp(self):
        market = report(candles(64))
        frozen = session.frame(market)
        opinions = first_round(frozen, calculate)
        self.data = dict(frame=frozen, opinions=opinions, source=frozen["source"], close_ms=frozen["close_ms"])

    def test_only_selected_verifiable_agents_repeat_on_the_same_frame(self):
        before = canonical(self.data)
        with patch.object(session, "first_round", wraps=first_round) as run:
            results = session.verify_saved(self.data, ("CHART", "WHALE"))
            run.assert_called_once_with(self.data["frame"], names=("CHART",))
        with patch.object(session, "first_round") as run:
            self.assertEqual(session.verify_saved(self.data, ("WHALE",)), {"WHALE": "UNAVAILABLE"})
            run.assert_not_called()
        self.assertEqual(results, dict(CHART="MATCH", WHALE="UNAVAILABLE"))
        self.assertEqual(before, canonical(self.data))

    def test_a_changed_algorithm_cannot_overwrite_previous_evidence(self):
        old = deepcopy(self.data)
        chart = next(o for o in old["opinions"] if o["agent"] == "CHART")
        chart["summary"] += " · 이전 버전"
        chart["opinion_id"] = identity({k:v for k,v in chart.items() if k != "opinion_id"})
        before = canonical(old)
        self.assertEqual(session.verify_saved(old, ["CHART"]), {"CHART":"MISMATCH"})
        self.assertEqual(before, canonical(old))
        old["frame"]["inputs"]["bars"][0]["volume"] = -1
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            session.verify_saved(old, ["CHART"])

    def test_replay_is_bounded_and_shares_research_worker_capacity(self):
        for names in ([], ["CHART", "CHART"], ["UNKNOWN"]):
            with self.assertRaisesRegex(ValueError, "DESK_REQUEST_INVALID"):
                session.verify_saved(self.data, names)
        with session._CAPACITY:
            with self.assertRaisesRegex(OverflowError, "RESEARCH_BUSY"):
                session.verify_saved(self.data, ["CHART"])
