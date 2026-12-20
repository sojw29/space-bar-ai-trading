"""Cross-check historical grid diagnostics against seven independently anchored journals."""
from datetime import timedelta
from pathlib import Path
import tempfile
import unittest

from agents.ohlcv_indicators_v225 import completed_bars
from agents.paper_room_daily import DailyModels
from agents.paper_room_delayed import historical
from agents.paper_room_forward_votes import inspect, record
from agents.paper_room_observer import encode, observe
from agents.paper_room_scoring import timing_sensitivity

if __package__:
    from .test_paper_room_daily import seed_data
    from .test_paper_room_observer import NOW, market, rss
else:
    from test_paper_room_daily import seed_data
    from test_paper_room_observer import NOW, market, rss


class TimingTests(unittest.TestCase):
    def test_each_grid_matches_a_separate_journal_with_its_own_first_vote(self):
        training = seed_data()
        daily = DailyModels.from_history(training)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            db, log = root/"room.sqlite", root/"room.jsonl"
            journals = [root/f"grid-{offset}.sqlite" for offset in range(7)]
            rows = list(training)
            for i in range(24):
                now = NOW + timedelta(minutes=i*5)
                poll = observe(db,provider="bybit",market_fetch=lambda _:market(i),
                               news_fetch=rss,clock=lambda:now)
                with log.open("a") as stream:
                    stream.write(encode(poll)+"\n")
                rows.append(completed_bars("BTCUSDT",lambda _:market(i),now=now)[-1])
                self.assertTrue(record(db,log,journals[i%7],daily,clock=lambda:now))
            result = historical(rows)
            check = result["timing_sensitivity"]
            self.assertFalse(check["used_for_book"])
            self.assertFalse(check["used_for_screen"])
            self.assertEqual([g["windows"] for g in check["grids"]],[3,3,2,2,2,2,2])
            for offset, journal in enumerate(journals):
                live = inspect(db,log,journal,daily,clock=lambda:now)
                grid = check["grids"][offset]
                self.assertEqual(grid["offset_bars"],offset)
                self.assertEqual(grid["windows"],live["matured"])
                self.assertEqual(grid["agents"],live["agents"])
                self.assertEqual(grid["class_counts"],live["class_counts"])

    def test_delayed_prices_pair_with_signal_training_and_never_select_a_grid(self):
        history = [{"open":100.} for _ in range(70)]
        history[55]["open"] = 200.  # i+1 is already in the past.
        history[62]["open"] = 101.
        history[63]["open"] = 98.
        # These exits double as the entry opens on two later windows.
        history[68]["open"] = history[62]["open"]
        history[69]["open"] = history[63]["open"]
        references = {"old":(1.,0.,0.),"new":(0.,0.,1.)}
        votes = {}
        for i in range(54,62):
            votes[i] = None, {"training_sha256":"old" if i==54 else "new",
                              "votes":[{"agent":"ATLAS","decision":"SHORT",
                                        "probabilities":{"SHORT":1.,"LONG":0.,"WAIT":0.}}]}
        q = timing_sensitivity(history,votes,references)
        a,b = q["grids"][:2]
        self.assertEqual(a["class_counts"],{"LONG":1,"SHORT":0,"WAIT":1})
        self.assertEqual(a["agents"]["ATLAS"]["frequency_brier"],0.)
        self.assertEqual(a["agents"]["ATLAS"]["brier"],2.)
        self.assertEqual(b["class_counts"]["SHORT"],1)
        self.assertEqual(b["agents"]["ATLAS"]["frequency_minus_model"],2.)
        self.assertEqual(q["sensitivity"]["ATLAS"],
                         {"complete_grids":7,"positive_grids":1,"min_improvement":-2.,"max_improvement":2.})
        self.assertIsNone(q["sensitivity"]["ORBIT"]["positive_grids"])
        votes[54][1]["votes"][0]["probabilities"] = None
        partial = timing_sensitivity(history,votes,references)
        self.assertEqual(partial["grids"][0]["agents"]["ATLAS"]["scored"],1)
        self.assertEqual(partial["sensitivity"]["ATLAS"]["complete_grids"],6)
        self.assertIsNone(partial["sensitivity"]["ATLAS"]["max_improvement"])
        empty = timing_sensitivity(history[:62],{},references)
        self.assertEqual(empty["sensitivity"]["ATLAS"]["complete_grids"],0)
