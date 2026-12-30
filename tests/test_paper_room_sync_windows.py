"""Direct candle evidence from a replayed personal ledger. No network or orders."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from agents.analysis_trade_review import paper_windows
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_team_controls import report
    from .test_paper_room_trade_review import _Tape
else:
    from test_paper_room import candles
    from test_paper_room_team_controls import report
    from test_paper_room_trade_review import _Tape


class PaperWindowsTests(TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket", side_effect=AssertionError("offline only")))
        self.t = _Tape()

    def sync(self, n):
        self.t.at(n)
        return self.t.command("paper_sync")

    def windows(self):
        return paper_windows(self.t.events, self.t.now)

    def reject(self, events, now=None):
        with self.assertRaisesRegex(ValueError, "^TRADE_REVIEW_INVALID$"):
            paper_windows(events, self.t.now if now is None else now)

    def test_exact_buy_and_first_covering_sync_no_price_or_return_alias(self):
        t = self.t
        t.submit()
        buy = t.buy()
        t.submit()  # A later same-close opinion did not authorize this buy.
        for n in (56, 58, 61):
            self.sync(n)
            self.assertEqual(self.windows(), {})
        sync = self.sync(63)
        self.sync(65)
        self.assertGreater(t.personal.book.snapshot()["quantity"], 0)
        expected = {2: dict(paper_buy_seq=buy, paper_sync_seq=sync, bars=t.bars[55:62])}
        before = deepcopy(t.events)
        result = self.windows()
        self.assertEqual(result, expected)
        result[2]["bars"][0]["volume"] += 1
        result[2]["bars"].pop()
        self.assertEqual(t.events, before)
        self.assertEqual(self.windows(), expected)
        t.events[buy-1]["data"]["submission"] = 1
        self.reject(t.events)

    def test_audit_cannot_supply_prices_or_reenter_grading(self):
        t = self.t
        buy = t.buy()
        self.sync(57)
        t.audit()  # Real price receipt, but only two bars in the ledger.
        with patch("agents.analysis_trade_review.recorded", side_effect=AssertionError("recursive audit")):
            self.assertEqual(self.windows(), {})
            sync = self.sync(62)
            self.assertEqual(self.windows(), {1: dict(paper_buy_seq=buy, paper_sync_seq=sync,
                                                      bars=t.bars[55:62])})
            del t.events[0]["data"]["audit_bars"]
            self.assertEqual(self.windows(), {})

    def test_early_exit_and_later_buy_do_not_join_unrelated_bars(self):
        t = self.t
        self.assertEqual(self.windows(), {})
        t.buy()
        t.exit()
        self.assertEqual(self.windows(), {})
        t.bars = [dict(bar, timestamp_ms=bar["timestamp_ms"] + 65*I) for bar in t.bars]
        t.at(55)
        buy = t.buy()
        self.sync(58)
        self.assertEqual(self.windows(), {})
        sync = self.sync(62)
        self.assertEqual(self.windows(), {6: dict(paper_buy_seq=buy, paper_sync_seq=sync, bars=t.bars[55:62])})

    def test_cancellation_and_bridges_never_supply_a_direct_window(self):
        t = self.t
        t.buy()
        t.command("paper_cancel")
        self.assertEqual(self.windows(), {})
        self.t = t = _Tape()
        t.buy()
        first = self.sync(57)
        last = self.sync(62)
        later = self.sync(65)
        expected = self.windows()
        for seq in (first, last, later):
            for counts in (dict(bridged=1, indirect=0), dict(bridged=1, indirect=1)):
                with self.subTest(seq=seq, counts=counts):
                    events = deepcopy(t.events)
                    events[seq-1]["data"].update(counts)
                    self.assertEqual(paper_windows(events, t.now), expected if seq == later else {})
        for bad in (False, -1, 0., None, 99):
            events = deepcopy(t.events)
            events[first-1]["data"]["bridged"] = bad
            self.reject(events)

    def test_whole_journal_must_reconcile_even_after_prices_are_complete(self):
        t = self.t
        t.buy()
        self.sync(62)
        t.command("paper_sell")
        self.sync(65)
        self.assertEqual(self.windows()[1]["paper_sync_seq"], 3)
        self.reject(t.events, t.now-1)
        self.reject(t.events, float(t.now))
        self.reject(t.events[1:])
        self.reject(t.events + [t.events[-1]])
        for i, key, value in ((0, "symbol", "ETHUSDT"), (1, "evidence_id", "changed"),
                              (1, "source", "CSV"), (2, "asof_ms", t.now), (2, "symbol", "ETHUSDT"),
                              (2, "close_ms", t.close), (4, "settlement_id", "changed")):
            with self.subTest(i=i, key=key):
                events = deepcopy(t.events)
                events[i]["data"][key] = value
                self.reject(events)
        for key in ("fees", "net", "closed_ms", "submission"):
            events = deepcopy(t.events)
            events[-1]["data"]["outcome"][key] += 1
            self.reject(events)
        events = deepcopy(t.events)
        events[0]["data"]["audit_bars"][-1]["volume"] += 1
        self.reject(events)
        for key, bad in (("timestamp_ms", t.close), ("open", -1), ("volume", float("inf"))):
            events = deepcopy(t.events)
            events[2]["data"]["bars"][1][key] = bad
            self.reject(events)

    def test_real_observer_bridge_invalidates_even_a_single_skipped_publication_bar(self):
        t = self.t
        t.bars = candles(111)
        t.at(55)
        t.buy()
        # The live chart starts at the first measured open. The paper ledger
        # can bridge its earlier missing bar but the helper cannot reuse it.
        t.market = report(t.bars[56:])
        t.now = t.market["market"]["close_ms"] + 10_000

        def history(tail, bars):
            self.assertEqual(tail[-1], t.bars[54])
            self.assertEqual(bars[0], t.bars[56])
            return [t.bars[55]], 0

        sync = t.personal.prepare(dict(action="paper_sync"), t.events, t.market, t.now, history)
        self.assertEqual((sync["bridged"], sync["indirect"]), (1, 0))
        t.append("PAPER_SYNC", sync)
        self.assertEqual(self.windows(), {})

    def test_complete_sync_with_an_exit_still_requires_a_contiguous_price_path(self):
        t = self.t
        t.buy()
        self.sync(57)
        t.command("paper_sell")
        sync = self.sync(64)  # Sale fills before this read's last candle.
        self.assertEqual(self.windows(), {1: dict(paper_buy_seq=2, paper_sync_seq=sync, bars=t.bars[55:62])})
        # A flat book may skip this candle and still have the same balance.
        # A seven-bar price record cannot.
        del t.events[-1]["data"]["bars"][3]
        self.reject(t.events)
