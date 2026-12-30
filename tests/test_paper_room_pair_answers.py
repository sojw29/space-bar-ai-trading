"""The desk, research channel and saved correlation observations remain distinct."""
from copy import deepcopy
from unittest import TestCase

from agents import analysis_peer_frame as research
from agents.analysis_committee_direction import REVISION_GUIDE
from agents.analysis_desk_store import _answer
from agents.analysis_team_answers import answer, replies
from agents.analysis_team_instructions import route

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_peer_frame import source
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_peer_frame import source
    from test_paper_room_team_controls import report


def round_with(*, symbols=("ETHUSDT", "SOLUSDT"), flat=False, legacy=False):
    data = source()
    peers = data["peers"]["universe"]
    data["peers"]["universe"] = {s: peers[s] for s in symbols}
    if not flat:
        data.update(report(candles()))
    frozen = research.frame(data)
    if legacy:
        frozen["inputs"].pop("paired")
        frozen["id"] = research.team.identity({k: v for k, v in frozen.items() if k != "id"})
    return dict(source=frozen["source"], close_ms=frozen["close_ms"], frame=frozen,
                opinions=research.first_round(frozen, research.calculate))


class CorrelationAnswers(TestCase):
    def test_desk_routes_only_observations_and_preserves_market_restrictions(self):
        for text in ("BTC와 ETH의 상관계수는?", "QUANT에게 BTCUSDT·SOLUSDT 상관관계를 물어봐.",
                     "비트코인과 이더리움의 상관 관계", "BTC/USDT SOL/USDT correlation"):
            self.assertEqual(route(text), dict(view="BRIEF", agent="QUANT", task="ASK"))
        self.assertEqual(route("이더리움과 비트코인을 비교해줘.")["agent"], "HUNTER")
        self.assertEqual(route("ETH 상관계수 회의 소집")["view"], "NO_MARKET")
        self.assertEqual(route("SOL 상관관계 보고 매수해")["view"], "LOCKED")
        self.assertEqual(route("7인 QUANT에게 BTC ETH 상관계수"), dict(view="LEGACY", agent="QUANT"))
        self.assertIn("15인 QUANT", _answer({}, "BTC 상관계수"))
        self.assertEqual(_answer({}, "당시 보관함 기준 15인 회의 #4에서 CHART 의견 변경이 맞았어?"), REVISION_GUIDE)

    def test_fixed_end_time_and_specific_symbol_answers(self):
        data = round_with()
        before = deepcopy(data)
        row = next(r for r in data["opinions"] if r["agent"] == "QUANT")
        for q, symbol, other, expected in (
            ("비트코인과 이더리움의 5분 수익률 상관 관계는?", "ETH", "SOL", "-0.3754"),
            ("QUANT에게 BTC와 솔라나의 상관계수를 물어봐.", "SOL", "ETH", "+0.3754"),
            ("Bybit BTC/USDT SOL/USDT correlation", "SOL", "ETH", "+0.3754"),
        ):
            result = answer(data, "QUANT", q)
            self.assertEqual(result["reference"], row["opinion_id"])
            self.assertTrue(result["answer"].endswith(result["reference"]))
            for label in ("2023-11-15 10:10 ~ 2023-11-15 11:50 KST", "5분 단순 수익률 20쌍",
                          f"{symbol}USDT r = {expected}", "인과관계"):
                self.assertIn(label, result["answer"])
            self.assertNotIn(other+"USDT", result["answer"])
        values = replies(data, "STRATEGY_DESK", "ASK", "이번 회차 BTC의 5분 수익률 상관계수를 알려줘.")
        self.assertEqual([r["agent"] for r in values], ["QUANT", "STRATEGY"])
        self.assertEqual(values[0]["answer"].count(" r = "), 2)
        self.assertNotIn(" r = ", values[1]["answer"])
        self.assertEqual(data, before)

    def test_no_other_asset_pair_period_or_source_substitution(self):
        data = round_with()
        for q in ("ETH와 SOL의 상관계수", "어제 BTC ETH 상관관계", "BTC XRP 상관계수",
                  "BTC ETH 15분봉 상관관계", "BTC와 금리의 상관계수", "OKX BTC와 ETH 상관계수",
                  "BTC와 ETH 거래량 상관계수", "이번 달 ETH 상관계수", "1 5분 상관계수"):
            reply = answer(data, "QUANT", q)["answer"]
            self.assertIn("요청한 조건", reply)
            self.assertNotIn(" r = ", reply)
            self.assertNotIn("표본 표준편차", reply)

    def test_no_fallback_to_other_asset_or_current_feed(self):
        for data in (round_with(symbols=()), round_with(legacy=True)):
            text = answer(data, "QUANT", "ETH 상관관계?")["answer"]
            self.assertIn("저장된 상관계수가 없습니다", text)
            self.assertNotIn(" r = ", text)
        one = round_with(symbols=("ETHUSDT",))
        text = answer(one, "QUANT", "BTC와 SOL의 상관계수")["answer"]
        self.assertIn("SOLUSDT · 같은 시각의 비교 자료가 없습니다", text)
        self.assertNotIn(" r = ", text)
        flat = answer(round_with(flat=True), "QUANT", "BTC 상관계수")["answer"]
        self.assertIn("수익률 변동이 부족", flat)
        self.assertNotIn(" r = ", flat)

    def test_rehashed_or_substituted_private_input_cannot_be_quoted(self):
        data = round_with()
        data["frame"]["inputs"]["paired"]["ETHUSDT"]["closes"][-1] = 300.
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            answer(data, "QUANT", "BTC와 ETH 상관계수")
