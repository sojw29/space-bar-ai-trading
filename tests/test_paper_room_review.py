from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agents.paper_room import replay
from agents.paper_room_advisors import Advisory
from agents.paper_room_audit import audit
from agents.paper_room_observer import observe
from agents.paper_room_review import explain, review_window, totals
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_advisors import forced_panel, history
    from .test_paper_room_observer import NOW, market, rss
else:
    from test_paper_room import candles
    from test_paper_room_advisors import forced_panel, history
    from test_paper_room_observer import NOW, market, rss


def review(rows, panel, observed=None):
    return review_window(rows, replay(rows, trace=True)["timeline"], panel, observed=observed)


class DecisionReviewTests(unittest.TestCase):
    def test_one_entry_is_distinct_from_repeated_unconfirmed_bars(self):
        rows = candles(68)
        rows[55]["volume"] = 4000
        panel = forced_panel(2,2,2)
        baseline = replay(rows)
        self.assertEqual(replay(rows,panel=panel)["decisions"]["MODEL_ABSTENTION"], 2)
        result = review(rows, panel)
        self.assertEqual(result["entry_intents"], 1)
        self.assertEqual(result["entry_reviews"], {"NO_CONFIRMATION":1})
        self.assertEqual(result["agents"]["ATLAS"]["entry_reasons"], {"NEUTRAL_CLASS":1})
        closed = result["rule_outcomes"]["unconfirmed"]
        self.assertEqual(closed["wins"], 1)
        self.assertEqual(closed["realized_pnl"], baseline["summary"]["realized_pnl"])
        self.assertEqual(review(rows, forced_panel(0,0,2))["rule_outcomes"]["confirmed"], closed)

    def test_only_closed_separate_windows_receive_outcomes(self):
        panel = forced_panel(0,1,2)
        for n, expected in ((55,0),(61,0),(62,1),(68,1),(69,2)):
            result = review(candles(n),panel)
            self.assertEqual(result["windows"], expected)
            self.assertEqual(result["agents"]["ATLAS"]["directional"], expected)
            self.assertEqual(result["agents"]["ATLAS"]["correct_direction"], expected)
            self.assertEqual(result["agents"]["ECHO"]["directional"], 0)
            self.assertEqual(result["agents"]["ORBIT"]["brier"] is None, expected==0)
        result = review(candles(69),panel)
        self.assertEqual(result["entry_reviews"], {"DISAGREEMENT":1})
        self.assertLess(result["agents"]["ATLAS"]["brier"],result["agents"]["ORBIT"]["brier"])

    def test_gaps_exclude_whole_scoring_interval_and_isolate_reconstructed_trades(self):
        rows = candles(69)
        panel = forced_panel(0,0,0)
        for missing in (0,1,4):
            result = review(rows,panel,set(range(15))-{missing})
            self.assertEqual(result["decisions"], 14)
            self.assertEqual(result["skipped_windows"], 1)
            self.assertEqual(result["windows"], 1)
            self.assertEqual(result["rule_outcomes"]["gap"]["closed"], 1)
            self.assertEqual(result["rule_outcomes"]["confirmed"]["closed"], 0)
            self.assertEqual(result["entry_intents"], int(missing != 0))

    def test_missing_input_abstains_without_a_fabricated_score(self):
        rows = candles(62)
        rows[54]["volume"] = 0.
        result = review(rows,forced_panel(0,0,0))
        self.assertIsNone(result["agents"]["ORBIT"]["brier"])
        self.assertEqual(result["agents"]["ORBIT"]["scored"], 0)
        self.assertEqual(result["agents"]["ATLAS"]["scored"], 1)
        self.assertIsNone(result["agents"]["ECHO"]["max_entry_long_probability"])

    def test_rejection_and_open_trade_cannot_create_closed_profit(self):
        rows = candles(56)
        for price in (107.,300.):
            rows[-1].update(open=price,high=price)
            result = review(rows,forced_panel(2,2,2))
            self.assertEqual(result["entry_intents"], 1)
            self.assertEqual(result["rule_outcomes"]["unconfirmed"]["closed"], 0)
        rows = candles(58)
        rows[55].update(low=80., close=80., volume=0)
        result = review(rows,forced_panel(2,2,2))
        self.assertEqual(result["rule_outcomes"]["unconfirmed"]["closed"], 1)

    def test_refuse_mixed_book_and_misaligned_traces(self):
        rows = candles(60)
        panel = forced_panel(0,0,0)
        for timeline in (replay(rows,trace=True,panel=panel)["timeline"],
                         replay(rows,trace=True)["timeline"][::-1]):
            with self.assertRaisesRegex(ValueError,"ALIGNED_RULE_TRACE"):
                review_window(rows,timeline,panel)

    def test_count_closed_trades_separately_from_proposals(self):
        folds = [dict(review(candles(n),forced_panel(2,2,2)), reviewed_book_vetoes=1)
                 for n in (56,68,69)]
        result = totals(folds)
        self.assertEqual(result["entry_intents"],3)
        self.assertEqual(result["confirmations"],0)
        self.assertEqual(result["rule_outcomes"]["unconfirmed"],
                         {"closed":2,"wins":2,"losses":0})
        self.assertIsNone(totals([])["max_entry_long_probability"])

    def test_walk_forward_review_reproduces_existing_metrics(self):
        with patch("socket.socket",side_effect=AssertionError):
            result = explain(history(2880))
        self.assertEqual(len(result["folds"]), 3)
        self.assertFalse(result["orders_enabled"])
        for fold in result["folds"]:
            self.assertEqual(fold["windows"], 41)
            self.assertEqual(fold["agents"]["ATLAS"]["scored"], 41)
            self.assertFalse(fold["used_for_book"])
        json.dumps(result, allow_nan=False)

    def test_missing_agent_disables_only_the_optional_opinion(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp)/"book.sqlite"
            for i in (0,1,3):
                observe(db,provider="bybit",market_fetch=lambda _:market(i),news_fetch=rss,
                        clock=lambda:NOW+timedelta(minutes=5*i))
            # End the advisory training tail before the first observed decision.
            from agents.ohlcv_indicators_v225 import completed_bars
            tail = tuple(completed_bars("BTCUSDT",lambda _:market(),now=NOW)[-56:-1])
            panel = forced_panel(0,0,2)
            valid = Advisory(panel, tail)
            baseline = audit(db,with_monitor=True)
            report = audit(db,with_monitor=True,advisory=valid)
            evidence = report["monitor"]["advisory"]["history"]
            self.assertEqual(evidence["decisions"], 3)
            self.assertEqual(evidence["skipped_bars"], 1)
            incomplete = replace(valid,panel=replace(panel,models=panel.models[:2]))
            unavailable = audit(db,with_monitor=True,advisory=incomplete)
            self.assertEqual(unavailable["monitor"]["advisory"]["status"],"MODEL_UNAVAILABLE")
            self.assertEqual(unavailable["monitor"]["advisory"]["diagnostics"][-1],
                             {"agent":"ECHO","status":"MISSING"})
            for result in (report, unavailable):
                self.assertEqual(result["summary"],baseline["summary"])
                self.assertEqual(result["monitor"]["latest"],baseline["monitor"]["latest"])
