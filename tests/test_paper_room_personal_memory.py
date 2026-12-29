"""Only settled, matching, earlier private V26 results become MEMORY evidence."""
from copy import deepcopy
from unittest import TestCase

from agents.analysis_team import Agent, calculate, canonical, frame
from agents.analysis_team_context import analyze
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_team_controls import report


def example(seq, end, gross=.5):
    signal = end - 4*I
    sub = dict(seq=seq, kind="SUBMIT", created_ms=signal+5000, data=dict(
        close_ms=signal, status="CURRENT", source="BYBIT", symbol="BTCUSDT",
        rows={"COMMANDER": {"decision":"LONG"}}, question="private question"))
    outcome = dict(submission=seq, signal_ms=signal, opened_ms=signal+2*I, closed_ms=end,
                   gross=gross, net=gross-2., fees=1., spread=.25, slippage=.75, reason="USER_EXIT")
    sale = dict(seq=seq+4, kind="PAPER_SYNC", created_ms=end+8000, data=dict(
        source="BYBIT", symbol="BTCUSDT", close_ms=end, asof_ms=end+6000, outcome=outcome,
        bars=["private candles"], settlement_id="private ledger"))
    return sub, sale


def memory(frozen):
    agent = Agent("MEMORY")
    return agent.analyze(agent.observe(frozen), calculate)


class PersonalMemoryTests(TestCase):
    def setUp(self):
        self.report = report(candles(80))
        self.close = self.report["market"]["close_ms"]
        self.sub, self.sync = example(2, self.close-I)
        self.before = frame(self.report, events=[self.sub])

    def test_debit_turns_gain_into_loss_only_memory_sees_it(self):
        events = [self.sub, self.sync]
        saved = deepcopy(events)
        frozen = frame(self.report, events=events)
        self.assertEqual(saved, events)
        self.assertNotIn("private", canonical(frozen))
        for name in ("CHART", "ATLAS", "SHIELD", "AUDITOR", "EXECUTOR", "SECRETARY"):
            self.assertNotIn("memory", Agent(name).observe(frozen)["inputs"])
        result = memory(frozen)
        self.assertEqual(result["direction"], "WAIT")
        self.assertEqual(result["metrics"]["paper_outcomes"], 1)
        detail = result["metrics"]["paper_last"]
        self.assertEqual(detail, dict(self.sync["data"]["outcome"], cost=2., driver="COST_LOSS",
                                      sync_seq=6, created_ms=self.sync["created_ms"]))
        for phrase in ("회의 제출 2번", "비용 전 +0.5", "비용 후 -1.5", "손실"):
            self.assertIn(phrase, result["evidence"][-1])
        self.assertNotIn("confidence", canonical(result))

    def test_latest_mature_result_is_distinct_from_latest_opinion(self):
        events = []
        for seq, offset, gross, driver in ((2, 20, 2., "FLAT"), (8, 12, 3., "PRICE_GAIN"), (14, 6, -5., "PRICE_LOSS")):
            events.extend(example(seq, self.close-offset*I, gross))
            metrics = memory(frame(self.report, events=events))["metrics"]
            self.assertEqual(metrics["paper_last"]["driver"], driver)
        events.append(self.sub | {"seq": 20})
        latest = memory(frame(self.report, events=events))["metrics"]
        self.assertEqual(latest["reference_seq"], 20)
        self.assertEqual(latest["paper_last"]["submission"], 14)
        self.assertEqual(latest["paper_outcomes"], 3)

    def test_absent_delayed_or_unmatched_outcome_preserves_existing_opinion_bytes(self):
        original = canonical(memory(self.before))
        variants = [dict(self.sync, kind="PAPER_BUY"), dict(self.sync, created_ms=self.close),
                    dict(self.sync, created_ms=self.close+1), dict(self.sync, seq=1),
                    dict(self.sync, created_ms=self.close-I-1), dict(self.sync, seq=True)]
        record = self.sync["data"]
        for update in (dict(source="CSV"), dict(symbol="ETHUSDT"), dict(asof_ms=self.close),
                       dict(close_ms=self.close), dict(close_ms=self.close-2*I), dict(outcome=None)):
            variants.append(dict(self.sync, data=dict(record, **update)))
        for update in (dict(submission=5), dict(submission=True), dict(signal_ms=self.close-7*I),
                       dict(opened_ms=self.close-4*I), dict(closed_ms=self.close-I+1),
                       dict(reason="private"), dict(extra="private"), dict(fees=False), dict(spread=-1.),
                       dict(slippage=float("inf")), dict(gross=float("nan")), dict(net=.5)):
            outcome = dict(record["outcome"], **update)
            variants.append(dict(self.sync, data=dict(record, outcome=outcome)))
        for event in variants:
            frozen = frame(self.report, events=[self.sub, event])
            self.assertEqual(frozen, self.before)
            self.assertEqual(canonical(memory(frozen)), original)
        self.assertEqual(frame(self.report, events=[self.sub, self.sync, self.sync]), self.before)
        self.assertNotIn("memory", frame(self.report, events=[self.sync])["inputs"])

    def test_only_exact_matching_real_long_can_be_linked(self):
        for change in (dict(status="HISTORY"), dict(rows={"COMMANDER":{"decision":"WAIT"}}),
                       dict(rows={"COMMANDER":{"decision":"SHORT"}}), dict(source="CSV"),
                       dict(symbol="ETHUSDT"), dict(rows={}), dict(close_ms=self.close-6*I)):
            sub = dict(self.sub, data=dict(self.sub["data"], **change))
            self.assertEqual(frame(self.report, events=[sub, self.sync]), frame(self.report, events=[sub]))
        self.assertNotIn("memory", frame(dict(self.report, status="HISTORY"), events=[self.sub, self.sync])["inputs"])

    def test_recheck_stored_memory_before_replay_even_if_sync_was_delayed(self):
        early, late = example(3, self.close-3*I)
        late["data"].update(close_ms=self.close-I, asof_ms=self.close-I+6000)
        late["created_ms"] = self.close-I+8000
        obs = Agent("MEMORY").observe(frame(self.report, events=[early, late]))
        self.assertEqual(analyze(obs)["metrics"]["paper_outcomes"], 1)
        self.assertNotIn("paper_last", analyze(dict(obs, asof_ms=late["created_ms"]))["metrics"])
        obs["inputs"]["memory"][0]["outcome"]["net"] += .01
        self.assertNotIn("paper_last", analyze(obs)["metrics"])
