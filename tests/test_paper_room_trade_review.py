"""Local V26 quotes and real paper engine replay, without a server or network."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from agents.analysis_audit import prepare
from agents.analysis_desk_evidence import run
from agents.analysis_paper_session import Personal, _check
from agents.analysis_risk_policy import state
from agents.analysis_team import canonical
from agents.analysis_trade_review import review
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
from agents.paper_room import INITIAL_EQUITY

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_team_controls import report


class _Tape:
    def __init__(self):
        self.events = []
        self.personal = Personal([])
        self.bars = candles(65)
        self.at(55)

    def at(self, n):
        self.market = report(self.bars[:n])
        self.close = self.market["market"]["close_ms"]
        self.now = self.close+10_000

    def append(self, kind, data):
        # Persist each snapshot independently, as separate JSON rows would.
        event = dict(kind=kind, data=deepcopy(data), seq=len(self.events)+1, created_ms=self.now)
        self.personal.apply(event)
        self.events.append(event)
        return event["seq"]

    def submit(self):
        quote = _check(self.market, state(self.events), self.personal.book.snapshot())
        return self.append("SUBMIT", dict(agent="ALL", source="BYBIT", symbol="BTCUSDT", status="CURRENT",
                           close_ms=self.close, asof=self.market["asof"], rows=run(self.market["market"], "ALL"),
                           audit_bars=deepcopy(self.bars[:55]), paper_check=quote))

    def command(self, name, **args):
        data = self.personal.prepare(dict(action=name, **args), self.events, self.market, self.now)
        return self.append(name.upper(), data)

    def buy(self):
        return self.command("paper_buy", submission=self.submit(), mode="MARKET")

    def exit(self):
        self.at(57)
        self.command("paper_sync")
        self.command("paper_sell")
        self.at(59)
        self.command("paper_sync")

    def audit(self):
        self.at(62)
        return self.append("AUDIT", prepare(self.events, self.market, self.now))

    def items(self):
        return review(self.events, self.now)["items"]


class TradeReviewTests(TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket", side_effect=AssertionError("offline only")))
        self.t = _Tape()

    def invalid(self, events, now=None):
        with self.assertRaisesRegex(ValueError, "^TRADE_REVIEW_INVALID$"):
            review(events, self.t.now if now is None else now)

    def test_replay_all_costs_and_independent_price_window(self):
        t = self.t
        entry = t.bars[56]["close"]
        t.bars[58].update(low=entry, close=entry+.10)
        t.buy()
        t.exit()
        before = canonical(t.events)
        result = review(t.events, t.now)
        self.assertEqual(result, dict(source="BYBIT", symbol="BTCUSDT", asof_ms=t.now, items=t.items()))
        self.assertEqual(before, canonical(t.events))
        item, = result["items"]
        self.assertEqual(item, dict(t.events[-1]["data"]["outcome"], sync_seq=5, created_ms=t.now,
                                    grade="PENDING", audit_seq=None, start_ms=t.bars[56]["timestamp_ms"],
                                    end_ms=t.bars[62]["timestamp_ms"], change_pct=None))
        self.assertEqual(len(item), 17)
        quantity = 1000 / t.bars[54]["close"]
        self.assertAlmostEqual(item["gross"], .10*quantity)
        self.assertAlmostEqual(item["net"], quantity*((entry+.10)*.9996*.99945 - entry*1.0004*1.00055))
        self.assertAlmostEqual(item["net"], item["gross"]-item["fees"]-item["spread"]-item["slippage"])
        self.assertLess(item["net"], 0)
        self.assertEqual(review(t.events, item["end_ms"]-1)["items"][0]["grade"], "PENDING")
        self.assertEqual(review(t.events, item["end_ms"])["items"], [dict(item, grade="READY")])
        seq = t.audit()
        move = 100*(t.bars[61]["close"]/t.bars[56]["open"]-1)
        self.assertGreater(move, 0)
        self.assertEqual(t.items(), [dict(item, grade="SCORED", audit_seq=seq, change_pct=move)])

    def test_only_buy_submission_not_other_same_close_opinions(self):
        t = self.t
        t.submit()
        t.buy()
        t.submit()
        t.exit()
        t.audit()
        self.assertEqual([r["seq"] for r in t.events[-1]["data"]["records"]], [1, 2, 4])
        self.assertEqual([i["submission"] for i in t.items()], [2])
        # Even a self-consistent relabelling of the outcome and buy must
        # not reassign a trade to an earlier, identical ballot.
        t.events[2]["data"]["submission"] = t.events[-2]["data"]["outcome"]["submission"] = 1
        self.invalid(t.events)

    def test_old_unpinned_submission_keeps_its_actual_outcome_only(self):
        t = self.t
        t.buy()
        t.exit()
        del t.events[0]["data"]["audit_bars"]
        t.at(65)
        item, = t.items()
        self.assertEqual(item["grade"], "UNPINNED")
        for key in ("audit_seq", "start_ms", "end_ms", "change_pct"):
            self.assertIsNone(item[key])
        self.assertEqual(item["net"], t.personal.book.snapshot()["realized"])
        self.assertNotIn("audit_bars", t.events[0]["data"])
        t.events[0]["data"]["rows"]["ATLAS"]["result"] = "changed"
        self.invalid(t.events)

    def test_empty_cancel_and_partial_exit_are_not_closed_cycles(self):
        t = self.t
        self.assertEqual(t.items(), [])
        t.buy()
        t.command("paper_cancel")
        self.assertEqual(t.items(), [])
        t = _Tape()
        t.bars[58]["volume"] = 100.
        t.buy()
        t.exit()
        self.assertGreater(t.personal.book.snapshot()["quantity"], 0)
        self.assertEqual(t.items(), [])
        t.at(60)
        t.command("paper_sync")
        result, = t.items()
        self.assertEqual(result["closed_ms"], t.close)
        self.assertEqual(result["net"], t.personal.book.snapshot()["realized"])

    def test_more_than_thirty_trades_no_display_cap_and_no_lost_costs(self):
        t = self.t
        for count in range(31):
            if count:
                t.bars = [dict(bar, timestamp_ms=bar["timestamp_ms"]+65*I) for bar in t.bars]
                t.at(55)
            t.buy()
            t.exit()
        self.assertEqual(len(t.personal.closed), 30)
        items = t.items()
        self.assertEqual([r["sync_seq"] for r in items], list(range(155, 0, -5)))
        self.assertEqual([r["submission"] for r in items], list(range(151, 0, -5)))
        snapshot = t.personal.book.snapshot()
        self.assertAlmostEqual(sum(r["net"] for r in items), snapshot["cash"]-INITIAL_EQUITY)
        for key in ("fees", "spread", "slippage"):
            self.assertAlmostEqual(sum(r[key] for r in items), snapshot[key])
        self.assertEqual([r["grade"] for r in items], ["PENDING"]+["READY"]*30)

    def test_damaged_evidence_clocks_costs_and_sequences_fail_closed(self):
        t = self.t
        t.buy()
        t.exit()
        t.audit()
        self.invalid(t.events, t.now-1)
        self.invalid(t.events, float(t.now))
        self.invalid(t.events+[t.events[-1]])
        self.invalid(t.events[1:])
        for index, key, bad in ((0, "source", "CSV"), (0, "symbol", "ETHUSDT"),
                                (1, "evidence_id", "a"*64), (2, "source", "OKX"),
                                (3, "symbol", "ETHUSDT"), (4, "settlement_id", "b"*64),
                                (4, "asof_ms", t.now), (4, "close_ms", t.now-I)):
            with self.subTest(index=index, field=key):
                events = deepcopy(t.events)
                events[index]["data"][key] = bad
                self.invalid(events)
        for key in ("submission", "fees", "spread", "slippage", "net", "gross", "closed_ms"):
            events = deepcopy(t.events)
            events[4]["data"]["outcome"][key] += 1
            self.invalid(events)
        events = deepcopy(t.events)
        events[1]["data"]["policy"]["limits"]["daily_bps"] -= 1
        self.invalid(events)
        events = deepcopy(t.events)
        events[-1]["data"]["records"][0]["digest"] = "0"*64
        self.invalid(events)
        # A changed volume can leave the price score unchanged. Contradictory
        # OHLCV for the same time in the receipt and fills still invalidates it.
        events = deepcopy(t.events)
        events[-1]["data"]["records"][0]["bars"][0]["volume"] += 1
        self.invalid(events)
