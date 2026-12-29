"""Read-only intent routing and independent frozen evidence verification."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

from agents.analysis_team import canonical, first_round, calculate, identity
from agents import analysis_team_session as session
from agents.analysis_team_instructions import route

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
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
            ("ETH 매수해", "LOCKED"), ("SOL 회의 열어줘", "NO_MARKET"),
            ("ETH 회의를 열어줘.", "NO_MARKET"), ("BTC 매수해", "LOCKED"),
            ("긴급 정지 해제해", "LOCKED"), ("CHART와 QUANT", "CHOOSE"),
            ("모의거래를 중지하지 마", "CHOOSE"), ("WHATLAS 담당", "CHOOSE"),
            ("비트코인 회의 열어줘 라고 적힌 뉴스", "BRIEF"),
        ):
            with self.subTest(text=text):
                self.assertEqual(route(text)["view"], view)

    def test_legacy_names_remain_distinct_from_new_analysts(self):
        for name in ("COMMANDER", "APEX", "ORBIT", "ECHO", "ATLAS", "QUANT", "PULSE"):
            self.assertEqual(route(f"7인 {name}의 근거는?"), dict(view="LEGACY", agent=name))
            expected = "BRIEF" if name in ("ATLAS", "QUANT", "PULSE") else "LEGACY"
            self.assertEqual(route(f"{name}의 근거는?")["view"], expected)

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


class VerifySaved(TestCase):
    def setUp(self):
        market = report(candles(64))
        frozen = session.frame(market)
        opinions = first_round(frozen, calculate)
        self.data = dict(frame=frozen, opinions=opinions, source=frozen["source"], close_ms=frozen["close_ms"])

    def test_only_selected_agents_repeat_on_the_same_frame(self):
        before = canonical(self.data)
        with patch.object(session, "first_round", wraps=first_round) as run:
            results = session.verify_saved(self.data, ("CHART", "WHALE"))
            run.assert_called_once_with(self.data["frame"], names=("CHART", "WHALE"))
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
