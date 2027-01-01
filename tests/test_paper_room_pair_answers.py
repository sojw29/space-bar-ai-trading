"""The desk, research channel and saved correlation observations remain distinct."""
from copy import deepcopy
from unittest import TestCase

from agents import analysis_peer_frame as research
from agents import analysis_team_session as session
from agents.analysis_committee_direction import REVISION_GUIDE
from agents.analysis_desk_store import _answer
from agents.analysis_team_answers import answer, replies
from agents.analysis_team_instructions import route
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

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


class HunterAnswers(TestCase):
    def test_relative_strength_compares_both_five_bar_returns_against_moving_btc(self):
        current = source()
        bars, universe = current["market"]["bars"], current["peers"]["universe"]
        # All three markets rose in both windows. The relative signs flip
        # only if the BTC return for each window is subtracted separately.
        for series, middle, end in ((bars, 104., 106.08),
                                    (universe["ETHUSDT"]["bars"], 101., 104.03),
                                    (universe["SOLUSDT"]["bars"], 106., 107.06)):
            series[-6].update(high=middle, close=middle)
            series[-1].update(high=end, close=end)
        frozen = research.frame(dict(report(bars), peers=current["peers"]))
        data = dict(frame=frozen, opinions=research.first_round(frozen, research.calculate))
        original = deepcopy(data)
        hunter = next(r for r in data["opinions"] if r["agent"] == "HUNTER")
        question = "BTC 대비 ETH, SOL 5봉 상대강도 전환 비교해줘"
        self.assertEqual(route(question), dict(view="BRIEF", agent="HUNTER", task="ASK"))
        reply = answer(data, "HUNTER", question)
        self.assertEqual(reply["reference"], hunter["opinion_id"])
        for phrase in ("BTC 대비 5봉 상대강도", "이전 2023-11-15 11:00~2023-11-15 11:25 KST",
                       "최근 2023-11-15 11:25~2023-11-15 11:50 KST",
                       "ETHUSDT -3%p → +1%p · 증감 +4%p · 열위 → 우위",
                       "SOLUSDT +2%p → -1%p · 증감 -3%p · 우위 → 열위",
                       "후보 순위와 투표는 유지"):
            self.assertIn(phrase, reply["answer"])
        self.assertNotIn("1위", reply["answer"])
        group = replies(data, "MARKET", "ASK", question)
        self.assertEqual([r["answer"] for r in group if "증감" in r["answer"]], [reply["answer"]])
        self.assertEqual(data, original)

    @staticmethod
    def _scaled_prices():
        current = source()
        btc = current["market"]["bars"]
        eth = current["peers"]["universe"]["ETHUSDT"]["bars"]
        # Both rise exactly 1% twice. The final binary float quotients differ.
        for bars, closes in ((btc, (100., 101., 102.01)), (eth, (93., 93.93, 94.8693))):
            for index, value in zip((-11, -6, -1), closes):
                bars[index].update(open=value, high=value, low=value, close=value)
        return dict(report(btc), peers=current["peers"])

    def test_equal_decimal_returns_at_different_price_scales_do_not_imply_a_lead(self):
        current = self._scaled_prices()
        frozen = research.frame(current)
        data = dict(frame=frozen, opinions=research.first_round(frozen, research.calculate))
        table = next(r for r in data["opinions"] if r["agent"] == "HUNTER")["metrics"]["universe"]
        self.assertEqual([r["rank"] for r in table], [1, 1, 3])
        self.assertEqual([r["candidate"] for r in table], [False, True, False])
        self.assertEqual([r["relative_pct"] for r in table], [0., 0., -4.])
        self.assertEqual([r["change5_pct"] for r in table], [1., 1., -3.])
        self.assertEqual([r["previous5_pct"] for r in table[:2]], [1., 1.])
        ranking = answer(data, "HUNTER", "BTC와 ETH 순위")["answer"]
        self.assertIn("ETHUSDT 5봉 +1.0000% · BTC 대비 +0.0000%p · 1위", ranking)
        reply = answer(data, "HUNTER", "BTC 대비 ETH 5봉 상대강도 변화")
        self.assertIn("ETHUSDT +0%p → +0%p · 증감 +0%p · 동률 → 동률", reply["answer"])

    def test_different_closes_with_identical_binary_returns_keep_distinct_ranks(self):
        current = self._scaled_prices()
        end = 94.86930000000001
        self.assertEqual(end / 93.93, 102.01 / 101.)
        current["peers"]["universe"]["ETHUSDT"]["bars"][-1].update(high=end, close=end)
        frozen = research.frame(current)
        data = dict(frame=frozen, opinions=research.first_round(frozen, research.calculate))
        row = next(r for r in data["opinions"] if r["agent"] == "HUNTER")
        table = row["metrics"]["universe"]
        self.assertEqual([(r["symbol"], r["rank"]) for r in table],
                         [("ETHUSDT", 1), ("BTCUSDT", 2), ("SOLUSDT", 3)])
        self.assertGreater(table[0]["relative_pct"], 0.)
        self.assertIn("BTC 대비 +1.065e-14%p · 1위", answer(data, "HUNTER", "BTC와 ETH 순위")["answer"])

    def test_rank_version_preserves_saved_reviews_and_isolated_verification(self):
        current = self._scaled_prices()
        frozen = research.frame(current)
        previous = deepcopy(frozen)
        previous.pop("hunter_ranking")
        previous["id"] = research.team.identity({k: v for k, v in previous.items() if k != "id"})
        votes = []
        for frame, rank in ((previous, 2), (frozen, 1)):
            data = dict(frame=frame, opinions=research.first_round(frame, research.calculate),
                        source=frame["source"], close_ms=frame["close_ms"])
            original = deepcopy(data)
            saved = answer(data, "HUNTER", "BTC와 ETH 순위")["answer"]
            self.assertIn(f"{rank}위 · 재검토", saved)
            self.assertIn("BTC 대비 -0.0000%p" if rank == 2 else "BTC 대비 +0.0000%p", saved)
            self.assertIn("동률 → 동률", answer(data, "HUNTER", "BTC 대비 ETH 5봉 상대강도 변화")["answer"])
            self.assertEqual(session.verify_saved(data, ["HUNTER"]), {"HUNTER": "MATCH"})
            votes.append(session._review(data, current)["votes"])
            self.assertEqual(data, original)
        self.assertEqual(votes[0], votes[1])
        frozen["hunter_ranking"] = "UNKNOWN"
        frozen["id"] = research.team.identity({k: v for k, v in frozen.items() if k != "id"})
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            research.first_round(frozen, research.calculate, names=["HUNTER"])

    def test_relative_strength_handles_ties_single_peer_and_legacy_inputs(self):
        data = round_with(flat=True, legacy=True)
        for q in ("상대강도 전환", "비트코인 대비 이더리움과 솔라나 5분봉 상대강도 변화"):
            response = answer(data, "HUNTER", q)["answer"]
            self.assertIn("ETHUSDT +0%p → +2%p · 증감 +2%p · 동률 → 우위", response)
            self.assertIn("SOLUSDT +0%p → -3%p · 증감 -3%p · 동률 → 열위", response)
        data = round_with(symbols=("ETHUSDT",), flat=True)
        q = "Bybit BTC/USDT 대비 ETH/USDT 5봉 상대강도 전환 검산"
        self.assertEqual(route(q), dict(view="BRIEF", agent="HUNTER", task="VERIFY"))
        reply, = replies(data, "HUNTER", "VERIFY", q)
        self.assertIn("ETHUSDT +0%p → +2%p", reply["answer"])
        self.assertNotIn("SOLUSDT", reply["answer"])
        self.assertIn("ETHUSDT 5봉 +2.0000%", answer(data, "HUNTER", "BTC와 ETH 5봉 상대강도")["answer"])

    def test_relative_strength_rejects_foreign_mixed_or_incomplete_scopes(self):
        data = round_with(symbols=("ETHUSDT",))
        for q in ("BTC 대비 SOL 5봉 상대강도 전환", "BTC 대비 ETH, SOL 5봉 상대강도 전환 비교해줘",
                  "ETH와 SOL 상대강도 전환", "ETH 대비 BTC 상대강도 변화", "ETH/BTC 상대강도 전환",
                  "BTC 대비 ETH, 이더리움 상대강도 증감", "OKX BTC 대비 ETH 5봉 상대강도 전환",
                  "BTC 대비 ETH 15분봉 상대강도 전환", "BTC 대비 XRP 상대강도 전환",
                  "Bybit 현물 상대강도 전환", "거래량과 상대강도 전환", "10봉 상대강도 전환",
                  "어제 5봉 상대강도 전환", "변동성과 상대강도 전환"):
            text = answer(data, "HUNTER", q)["answer"]
            self.assertIn("보류", text, q)
            self.assertNotIn("%", text, q)
            self.assertNotIn("1위", text, q)
        self.assertIn("보류", answer(round_with(symbols=()), "HUNTER", "상대강도 전환")["answer"])
        self.assertEqual(route("BTC 대비 ETH 상대강도 전환 회의 열어줘")["view"], "NO_MARKET")
        self.assertEqual(route("BTC 대비 ETH 상대강도 전환 보고 매수해")["view"], "LOCKED")

    def test_volatility_uses_returns_not_rank_or_the_five_bar_move(self):
        data = round_with(flat=True, legacy=True)
        original = deepcopy(data)
        question = "BTC와 ETH, SOL 5분봉 변동성 변화 비교해줘"
        for q in (question, "변동성 변화", "최근 10봉 변동성 변화"):
            self.assertEqual(route(q), dict(view="BRIEF", agent="HUNTER", task="ASK"))
            result = answer(data, "HUNTER", q)
            row = next(r for r in data["opinions"] if r["agent"] == "HUNTER")
            self.assertEqual(result["reference"], row["opinion_id"])
            # Each peer has nine zero returns and one last move (+2%, -3%).
            for phrase in ("변동성(RMS)", "이전 2023-11-15 10:10~2023-11-15 11:00 KST",
                           "최근 2023-11-15 11:00~2023-11-15 11:50 KST",
                           "BTCUSDT 0% → 0% · 증감 +0%p", "ETHUSDT 0% → 0.63245553% · 증감 +0.63245553%p",
                           "SOLUSDT 0% → 0.94868330% · 증감 +0.94868330%p", "후보 순위와 투표는 유지"):
                self.assertIn(phrase, result["answer"])
            self.assertNotIn("1위", result["answer"])
        group = replies(data, "MARKET", "ASK", question)
        self.assertEqual([r["answer"] for r in group if "변동성(RMS)" in r["answer"]], [result["answer"]])
        self.assertEqual(data, original)
        self.assertIn("ETHUSDT 5봉 +2.0000%", answer(data, "HUNTER", "BTC와 ETH 5봉 상대강도")["answer"])

    def test_earliest_close_and_the_window_boundary_are_not_skipped(self):
        current = source()
        eth = current["peers"]["universe"]["ETHUSDT"]["bars"]
        eth[0].update(close=50., low=50.)
        eth[-1].update(close=100.)
        frozen = research.frame(current)
        data = dict(frame=frozen, opinions=research.first_round(frozen, research.calculate))
        question = "Bybit ETHUSDT 5분봉 변동성 증감 검산"
        self.assertEqual(route(question), dict(view="BRIEF", agent="HUNTER", task="VERIFY"))
        reply, = replies(data, "HUNTER", "VERIFY", question)
        self.assertIn("ETHUSDT 31.622777% → 0% · 증감 -31.622777%p", reply["answer"])
        self.assertNotIn("SOLUSDT", reply["answer"])
        self.assertNotIn("BTCUSDT", reply["answer"])

    def test_volatility_never_substitutes_a_foreign_or_missing_series(self):
        data = round_with(symbols=("ETHUSDT",))
        for q in ("BTC와 SOL 5분봉 변동성 변화", "BTC와 ETH, SOL 변동성 변화", "어제 이더리움 변동성",
                  "BTC와 ETH 15분봉 변동성", "XRP 변동성", "ETH/BTC 변동성", "BTC와 비트코인 변동성",
                  "OKX BTC 변동성", "Bybit 현물 BTC와 ETH 변동성", "ETH 수익률과 변동성 변화",
                  "BTC 1 0봉 변동성", "ETH 연율화 변동성", "5분봉 표준편차", "5봉 변동성 순위"):
            text = answer(data, "HUNTER", q)["answer"]
            self.assertIn("보류", text, q)
            self.assertNotIn("%", text, q)
            self.assertNotIn("1위", text, q)
        self.assertIn("ETHUSDT", answer(data, "HUNTER", "이더리움 변동성 변화")["answer"])
        self.assertEqual(route("이더리움 변동성 회의 열어줘")["view"], "NO_MARKET")
        self.assertEqual(route("ETH 변동성 보고 매수해")["view"], "LOCKED")
        data = round_with(symbols=())
        self.assertIn("보류", answer(data, "HUNTER", "변동성 변화")["answer"])
        self.assertIn("BTCUSDT", answer(data, "HUNTER", "BTC 변동성 변화")["answer"])

    def test_volatility_rejects_a_mismatched_round_cutoff(self):
        data = round_with()
        data["asof"] = "2023-11-15T02:50:11+00:00"
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            answer(data, "HUNTER", "비트코인과 이더리움 변동성 변화")

    def test_hour_uses_same_closed_bar_for_open_close_and_relative_change(self):
        # At 11:45 KST exactly 12 of the 21 peer bars form the previous
        # complete hour. The latest ETH close at 11:45 is outside that hour.
        current = source()
        bars, peers = current["market"]["bars"], current["peers"]["universe"]
        for peer in peers.values():
            peer["received_ms"] -= I
            peer["provider_ms"] -= I
            for bar in peer["bars"]:
                bar["timestamp_ms"] -= I
        for bar in bars:
            bar["timestamp_ms"] -= I
        bars[-21].update(open=80., low=80.)
        eth = peers["ETHUSDT"]["bars"]
        eth[0].update(open=80., low=80.)
        eth[11].update(close=90., low=90.)
        frozen = research.frame(dict(report(bars), peers=dict(universe=peers)))
        data = dict(frame=frozen, opinions=research.first_round(frozen, research.calculate))
        before = deepcopy(data)
        q = "HUNTER 이더리움과 비트코인 1시간봉 수익률 비교해줘"
        self.assertEqual(route(q), dict(view="BRIEF", agent="HUNTER", task="ASK"))
        reply = answer(data, "HUNTER", q)
        row = next(r for r in data["opinions"] if r["agent"] == "HUNTER")
        self.assertEqual(reply["reference"], row["opinion_id"])
        for value in ("2023-11-15 11:00 KST", "확정 1시간봉", "BTCUSDT +25%",
                      "ETHUSDT +12.5% · BTC 대비 -12.5%p"):
            self.assertIn(value, reply["answer"])
        self.assertNotIn("SOLUSDT", reply["answer"])
        self.assertNotIn("5봉", reply["answer"])
        group = replies(data, "MARKET", "ASK", q)
        member = next(r for r in group if r["agent"] == "HUNTER")
        self.assertEqual(member["answer"], reply["answer"])
        self.assertEqual(member["reference"], reply["reference"])
        self.assertEqual(data, before)

    def test_explicit_candles_do_not_change_legacy_rankings(self):
        data = round_with(flat=True, legacy=True)
        for q in ("이더리움과 비트코인을 비교해줘.", "BTC와 ETH 5봉 상대강도"):
            self.assertIn("ETHUSDT 5봉 +2.0000%", answer(data, "HUNTER", q)["answer"])
        last = answer(data, "HUNTER", "Bybit BTC와 ETH, SOL 5분봉 비교")["answer"]
        self.assertIn("11:50 KST", last)
        self.assertIn("ETHUSDT +2%", last)
        self.assertIn("SOLUSDT -3%", last)
        check, = replies(data, "HUNTER", "VERIFY", "BTC와 ETH 15분봉 등락률 검산")
        self.assertIn("11:45 KST", check["answer"])
        self.assertIn("ETHUSDT +0%", check["answer"])
        self.assertNotIn("5봉", check["answer"])

    def test_no_substitute_for_missing_market_interval_or_unverified_peer(self):
        data = round_with()
        for q in ("BTC와 ETH 1시간봉 비교", "BTC와 ETH 1 5분봉 비교", "BTC ETH 15분 비교",
                  "BTC와 ETH 5분봉과 15분봉 비교", "1일봉 비교", "OKX BTC와 ETH 비교",
                  "XRP와 BTC 비교", "어제 ETH와 비교", "Bybit 현물 BTC ETH 15분봉 비교"):
            text = answer(data, "HUNTER", q)["answer"]
            self.assertNotIn("%", text)
            self.assertNotIn("1위", text)
            self.assertRegex(text, "보류|요청한 조건")
        for subset in ((), ("ETHUSDT",)):
            text = answer(round_with(symbols=subset), "HUNTER", "BTC와 SOL 15분봉 비교")["answer"]
            self.assertIn("보류", text)
            self.assertNotIn("%", text)

    def test_modified_frame_or_rehashed_opinion_cannot_be_quoted(self):
        data = round_with()
        bad = deepcopy(data)
        bad["frame"]["inputs"]["universe"]["ETHUSDT"]["bars"][-1]["open"] = 101.
        row = next(r for r in data["opinions"] if r["agent"] == "HUNTER")
        row["metrics"]["universe"][0]["rank"] = 9
        row["opinion_id"] = research.team.identity({k: v for k, v in row.items() if k != "opinion_id"})
        for original in (bad, data):
            for q in ("BTC와 ETH 15분봉 비교", "BTC와 ETH 변동성 변화", "BTC 대비 ETH 5봉 상대강도 전환",
                      "BTC와 ETH 순위", "후보 선정 근거"):
                with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                    answer(original, "HUNTER", q)

    def test_generic_questions_and_group_briefings_must_verify_ranking_evidence(self):
        data = round_with()
        row = next(r for r in data["opinions"] if r["agent"] == "HUNTER")
        row["evidence"][0] = "99위 ETHUSDT"
        row["opinion_id"] = research.team.identity({k: v for k, v in row.items() if k != "opinion_id"})
        for channel, task, question in (("HUNTER", "ASK", "근거"), ("HUNTER", "VERIFY", "검산"),
                                        ("MARKET", "ASK", "이유"), ("ORG", "ASK", "오늘 업무 보고해줘")):
            with self.subTest(channel=channel, task=task), self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                replies(data, channel, task, question)

    def test_failed_hunter_does_not_block_market_briefing_or_retain_a_rank(self):
        data = round_with()
        row = next(r for r in data["opinions"] if r["agent"] == "HUNTER")
        row.update(research.team.unavailable("TIMEOUT", error=True), verifiable=False)
        row["opinion_id"] = research.team.identity({k: v for k, v in row.items() if k != "opinion_id"})
        group = replies(data, "MARKET", "ASK", "근거")
        self.assertEqual(len(group), 6)
        failed = next(r for r in group if r["agent"] == "HUNTER")
        self.assertEqual(failed["status"], "ERROR")
        self.assertNotIn("1위", failed["answer"])
        row["evidence"] = ["1위 ETHUSDT"]
        row["opinion_id"] = research.team.identity({k: v for k, v in row.items() if k != "opinion_id"})
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            answer(data, "HUNTER", "근거")

    def test_rejects_other_return_bases_and_cross_prices_before_quoting(self):
        data = round_with(flat=True, legacy=True)
        for text in ("BTC와 ETH 5분봉 종가 대비 시가 변화율 비교", "BTC와 ETH 5분봉 가격 차이",
                     "ETH 대비 SOL 5분봉 수익률 차이", "ETH/SOL 5분봉 수익률 비교",
                     "BTC와 ETH 5분봉 종가 차이", "BTC와 ETH 5분봉 시가 비교",
                     "이더리움 기준 BTC 5분봉 변화율", "ETH 대비 SOL 수익률 비교",
                     "ETH와 SOL 5분봉 수익률 차이", "BTC와 ETH 5분봉 마감가 차이", "BTC와 ETH 마감가 차이",
                     "ETH가 기준 BTC와 ETH 5분봉 변화율 차이", "이더리움이 기준 BTC 5분봉 등락률",
                     "솔라나가 기준 BTC 15분봉 변화율 비교", "ETH/USDT가 기준 BTC 5분봉 수익률 비교"):
            with self.subTest(text):
                held = answer(data, "HUNTER", text)["answer"]
                self.assertNotIn("%", held)
                self.assertIn("요청한 조건", held)
        for text in ("BTC/USDT 대비 ETH/USDT 5분봉 시가 대비 종가 변화율",
                     "BTC와 ETH 5분봉 마감 기준 변화율 비교", "BTC가 기준 ETH 5분봉 수익률 비교",
                     "BTC와 ETH, SOL 5분봉 변화율 비교해줘", "비트코인 기준 이더리움 5분봉 등락률"):
            self.assertIn("ETHUSDT +2%", answer(data, "HUNTER", text)["answer"])
