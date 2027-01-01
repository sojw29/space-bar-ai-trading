"""Frozen QUANT / STRATEGY price cases, checked independently of the fill code."""
from copy import deepcopy
from decimal import Decimal
import re
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_peer_frame as peer
from agents.analysis_case_costs import answer
from agents.analysis_team import canonical, identity

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_correlations import _market, _published
    from .test_paper_room_team_signals import snapshot
else:
    from test_paper_room import candles
    from test_paper_room_correlations import _market, _published
    from test_paper_room_team_signals import snapshot


def _publish(bars, state="CURRENT"):
    frozen = snapshot(bars, state)
    return dict(frame=frozen, opinions=peer.first_round(frozen, peer.calculate))


def _row(data, name):
    return next(r for r in data["opinions"] if r["agent"] == name)


def _means(text):
    return [float(n) for n in re.findall(r"평균 ([+-][0-9.e+-]+)%", text)]


def _expected(bars, indices, multiple):
    # Recompute an equal-weight price change, charging the fee on each fill.
    impact = Decimal("0.0004") * multiple
    fee = Decimal("0.00055") * multiple
    factor = ((1-impact)*(1-fee)) / ((1+impact)*(1+fee))
    changes = [Decimal(str(bars[i+7]["close"]))/Decimal(str(bars[i+2]["open"]))*factor-1
               for i in indices]
    return float(sum(changes)*100/len(changes))


class CaseCostTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(patch("socket.socket", side_effect=AssertionError("offline")))

    def test_same_completed_windows_and_two_sided_costs_with_erased_wins(self):
        bars = candles(94)
        indices = [54, 62, 70, 78, 86]
        # Positive before costs only, positive in base only, still positive,
        # unchanged, and negative. The signal must never inspect these prices.
        for i, gain in zip(indices, (.001, .0025, .005, 0, -.0004)):
            entry = bars[i+7]["close"] / (1+gain)
            start = bars[i+2]
            start.update(open=entry, high=max(start["high"], entry), low=min(start["low"], entry))
        data = _publish(bars)
        before = canonical(data)
        for name in ("QUANT", "STRATEGY"):
            row = _row(data, name)
            text = answer(data, row)
            self.assertIn("표본 5건", text)
            self.assertIn("수수료 5.5bp, 스프레드 절반 1bp, 슬리피지 3bp", text)
            self.assertIn("원래 상승 3건 중 기본 1건, 2배 2건", text)
            self.assertIn("독립 검증", text)
            self.assertIn("주문하지 않습니다", text)
            self.assertEqual((row["direction"], row["status"]), ("WAIT", "PARTIAL"))
            for m, value in enumerate(_means(text)):
                self.assertAlmostEqual(value, _expected(bars, indices, m), delta=1e-8)
            self.assertEqual(len(_means(text)), 3)
        self.assertEqual(canonical(data), before)

    def test_no_incomplete_case_or_skipped_bar_and_no_partial_quotes(self):
        bars = candles(62)
        bars[55].update(open=1., low=1., high=250.)
        early = _publish(bars[:-1])
        full = _publish(bars, "HISTORY")
        for name in ("STRATEGY", "QUANT"):
            text = answer(early, _row(early, name))
            self.assertIn("표본 0건", text)
            self.assertIn("보류", text)
            self.assertEqual(_means(text), [])
            later = answer(full, _row(full, name))
            self.assertIn("과거 CSV", later)
            self.assertIn("표본 1건", later)
            self.assertAlmostEqual(_means(later)[0], _expected(bars, [54], 0), delta=1e-8)
        with patch("agents.analysis_case_costs.simulate_fill", return_value=None):
            self.assertIn("비교를 보류", answer(full, _row(full, "STRATEGY")))

    def test_strict_lower_reentry_is_separate_from_breakout(self):
        bars = candles(70)
        low = min(bar["low"] for bar in bars[42:62])
        bars[62].update(low=low-1, close=low+.01)
        data = _publish(bars)
        text = answer(data, _row(data, "STRATEGY"))
        self.assertIn("상단 돌파 · 표본 1건", text)
        self.assertIn("하단 이탈 후 복귀 · 표본 1건", text)
        self.assertEqual(len(_means(text)), 6)
        for j, i in enumerate((54, 62)):
            for m in range(3):
                self.assertAlmostEqual(_means(text)[3*j+m], _expected(bars, [i], m), delta=1e-8)
        bars[62]["close"] = low
        data = _publish(bars)
        self.assertIn("하단 이탈 후 복귀 · 표본 0건", answer(data, _row(data, "STRATEGY")))

    def test_downtrend_is_still_a_hypothetical_buy_and_can_include_verified_peers(self):
        bars = candles(70)
        for bar in bars:
            p = 200 - bar["close"]
            bar.update(open=p+.04, close=p, low=p-.05, high=p+.05)
        data = _publish(bars)
        text = answer(data, _row(data, "QUANT"))
        self.assertIn("같은 이동평균 배열 (하락) · 표본 2건", text)
        self.assertIn("모두 매수", text)
        self.assertTrue(all(value < 0 for value in _means(text)))
        self.assertAlmostEqual(_means(text)[1], _expected(bars, [54, 62], 1), delta=1e-8)
        market = _market()
        data = _published(market, peer.frame(market))["data"]
        quant = _row(data, "QUANT")
        self.assertIn("paired", quant["input_ids"])
        self.assertIn("같은 이동평균 배열", answer(data, quant))
        del data["frame"]["inputs"]["paired"]
        self.assertIn("비용 비교를 보류", answer(data, quant))

    def test_hold_on_stale_missing_future_or_unrelated_inputs(self):
        data = _publish(candles(70))
        stale = _publish(candles(70), "DELAYED")
        row = _row(data, "QUANT")
        other = _publish(candles(78))
        for item, opinion in ((None, row), (data, None), (stale, _row(stale, "QUANT")),
                              (data, _row(data, "CHART")), (other, row),
                              (dict(data, source="CSV"), row), (dict(data, close_ms=0), row),
                              (dict(data, asof="2020-06-01T00:00:00+00:00"), row)):
            text = answer(item, opinion)
            self.assertIn("비용 비교를 보류", text)
            self.assertEqual(_means(text), [])

    def test_changed_inputs_or_rehashed_opinion_cannot_contribute(self):
        original = _publish(candles(70))
        for name, field in (("STRATEGY", "breakout_mean_pct"), ("QUANT", "matched_mean_pct")):
            item = deepcopy(original)
            row = _row(item, name)
            row["metrics"][field] = 35.
            row["opinion_id"] = identity({k: v for k, v in row.items() if k != "opinion_id"})
            self.assertIn("비용 비교를 보류", answer(item, row))
            item = deepcopy(original)
            item["frame"]["inputs"]["bars"][56]["open"] = 1.
            self.assertIn("비용 비교를 보류", answer(item, _row(item, name)))

    def test_consult_verify_and_department_reuse_the_cited_sample_without_changing_ballots(self):
        from agents.analysis_team_answers import answer as consult, replies
        data = _publish(candles(200))
        original = canonical(data)
        for name, subject in (("QUANT", "유사 사례"), ("STRATEGY", "돌파와 복귀")):
            prompt = f"이번 회차 BTC {subject}의 6봉 수익률을 기본 비용과 비용 2배로 비교해줘."
            row = _row(data, name)
            message = answer(data, row)
            self.assertIn("표본 18건", message)
            self.assertIn(message, consult(data, name, prompt)["answer"])
            for task in ("ASK", "VERIFY"):
                result = replies(data, "STRATEGY_DESK", task, prompt)
                own = next(r for r in result if r["agent"] == name)
                self.assertIn(message, own["answer"])
                self.assertEqual(own["reference"], row["opinion_id"])
                other = next(r for r in result if r["agent"] != name)
                self.assertIn(name+"에게 질문", other["answer"])
                self.assertNotIn("비용 후 평균", other["answer"])
            for other in ("ETH "+subject+" 비용 비교", subject+" 12봉 비용 비교",
                          subject+" 비용 5배로 비교해줘", subject+" 비용 비교하고 매수해"):
                held = consult(data, name, other)["answer"]
                self.assertIn("비용 비교를 보류", held)
                self.assertNotIn("비용 후 평균", held)
        self.assertEqual(canonical(data), original)
