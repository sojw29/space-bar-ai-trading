from datetime import timedelta
from pathlib import Path
import tempfile
import unittest

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.ohlcv_indicators_v225 import completed_bars
from agents.paper_room_advisors import CLASSES, TRAIN_BARS, train
from agents.paper_room_daily import DailyModels, DAY_BARS, load_advisory
from agents.paper_room_forward_votes import inspect, record
from agents.paper_room_monitor import snapshot
from agents.paper_room_observer import observe, encode
from agents.paper_room_scoring import vote_limits
from agents.paper_room_vote_bounds import joint_vote_limits

if __package__:
    from .test_paper_room_advisors import history
    from .test_paper_room_observer import NOW, market, rss
else:
    from test_paper_room_advisors import history
    from test_paper_room_observer import NOW, market, rss


def seed_data():
    tail = completed_bars("BTCUSDT",lambda _:market(),now=NOW)[-55:-1]
    rows = history(TRAIN_BARS)
    for i, row in enumerate(rows):
        row["timestamp_ms"] = tail[-1]["timestamp_ms"] - (TRAIN_BARS-1-i)*INTERVAL_MS
    rows[-54:] = tail
    return rows


class DailyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = seed_data()
        cls.fixed = load_advisory(cls.rows,False)
        cls.daily = load_advisory(cls.rows,True)

    def test_benchmark_uses_only_delayed_prices_in_the_seed(self):
        frequencies = self.fixed.references[self.fixed.panel.training_sha256]
        targets = []
        for i in range(54,2016-8):
            move = self.rows[i+8]["open"]/self.rows[i+2]["open"] - 1
            targets.append("LONG" if move > 0.0019 else "SHORT" if move < -0.0019 else "WAIT")
        self.assertEqual(len(targets),1954)
        self.assertEqual(frequencies,tuple(targets.count(k)/1954 for k in CLASSES))

    def test_completed_windows_are_identical_to_independent_seven_day_fits(self):
        data = history(TRAIN_BARS + 2*DAY_BARS + 1)
        seed = data[:TRAIN_BARS]
        models = DailyModels.from_history(seed)
        session = data[TRAIN_BARS-54:]
        before = models.bind(session[:54+DAY_BARS])
        self.assertEqual(len(before.panels),1)
        full = models.bind(session)
        self.assertEqual(len(full.panels),3)
        self.assertEqual(before.active,full.panels[0])
        self.assertIsNone(full.training_sha256)
        for day,panel in enumerate(full.panels):
            offset = day*DAY_BARS
            self.assertEqual(panel,train(data[offset:offset+TRAIN_BARS]))
            for i in (offset+54,min(offset+54+DAY_BARS-1,len(session)-1)):
                window = session[i-54:i+1]
                self.assertEqual(full.discuss(window,"WAIT",False),panel.discuss(window,"WAIT",False))
        # Price changes on and after a new panel's first signal cannot affect its fit.
        last = session[-1]
        last.update(close=200.,high=200.)
        self.assertEqual(models.bind(session).panels,full.panels)
        session[-2].update(volume=81234.)
        changed = models.bind(session)
        self.assertNotEqual(changed.active.training_sha256,full.active.training_sha256)
        self.assertEqual(changed.panels[:-1],full.panels[:-1])

    def test_reject_gaps_and_mismatched_seed_overlap(self):
        rows = history(TRAIN_BARS + 55)
        models = DailyModels.from_history(rows[:TRAIN_BARS])
        session = rows[TRAIN_BARS-54:]
        with self.assertRaisesRegex(ValueError,"NONCONTIGUOUS"):
            models.bind(session[:60]+session[61:])
        session[0]["volume"] += 1
        with self.assertRaisesRegex(ValueError,"UNMATCHED_HISTORY"):
            models.bind(session)

    def test_last_directional_vote_keeps_its_original_fit_across_rollover(self):
        with tempfile.TemporaryDirectory() as folder:
            db,log,journal = (Path(folder)/name for name in ("room.sqlite","polls.jsonl","votes.sqlite"))
            args = db,log,journal,self.daily
            for i in (0,140,281,288):
                now = NOW + timedelta(minutes=i*5)
                event = observe(db,provider="bybit",market_fetch=lambda _:market(i),
                                clock=lambda:now,news_fetch=lambda name:rss(name,published=now))
                with log.open("a",encoding="utf-8") as out:
                    out.write(encode(event)+"\n")
                if i in (0,288):
                    record(*args,clock=lambda:now)
                    report = inspect(*args,clock=lambda:now,isolate_traders=True)
                    if i==0:
                        first = report["last_proposal"]
                        self.assertEqual(first["proposal"],"LONG")
            old,current = report["fit_scores"]
            self.assertEqual(report["last_meeting"]["proposal"],"WAIT")
            self.assertEqual(report["last_proposal"],first)
            self.assertEqual(old["last_proposal"],first)
            self.assertNotEqual(first["training_sha256"],current["training_sha256"])
            self.assertIsNone(current["last_proposal"])

    def test_existing_journal_rolls_without_rewriting_scores_or_resetting_the_book(self):
        with tempfile.TemporaryDirectory() as folder:
            self.exercise(Path(folder))

    def exercise(self,root):
        db,log,journal = (root/name for name in ("room.sqlite","polls.jsonl","votes.sqlite"))
        def poll(i):
            now = NOW + timedelta(minutes=i*5)
            event = observe(db,provider="bybit",market_fetch=lambda _: market(i),
                            clock=lambda:now,news_fetch=lambda name:rss(name,published=now))
            with log.open("a",encoding="utf-8") as out:
                out.write(encode(event)+"\n")
            return now

        def view():
            return snapshot(db,clock=now.timestamp,advisory=self.daily,poll_log=log,vote_journal=journal)

        for i in (0,140,281):
            now = poll(i)
        args = db,log,journal
        self.assertTrue(record(*args,self.fixed,clock=lambda:now))
        original = journal.read_bytes()
        first = inspect(*args,self.fixed,clock=lambda:now)
        daily = inspect(*args,self.daily,clock=lambda:now)
        self.assertEqual(first["head_sha256"],daily["head_sha256"])
        self.assertEqual(first["fit_scores"],daily["fit_scores"])
        self.assertEqual(journal.read_bytes(),original)
        self.assertIsNone(first["last_outcome"])
        self.assertEqual(first["next_outcome"],daily["next_outcome"])
        self.assertIsNone(first["agents"]["ATLAS"]["frequency_brier"])
        next_window = first["next_outcome"]
        self.assertEqual(next_window["available_after_ms"]-next_window["signal_ms"],9*INTERVAL_MS)
        for i in range(282,288):
            now = poll(i)
        self.assertEqual(view()["monitor"]["advisory"]["daily_fits"],1)
        now = poll(288)
        self.assertTrue(inspect(*args,self.fixed,clock=lambda:now)["expired"])
        with self.assertRaisesRegex(ValueError,"ADVISORY_NOT_CURRENT"):
            record(*args,self.fixed,clock=lambda:now)
        late = view()
        self.assertEqual(late["readiness"]["checks"]["forecasts"],"RECORDER_LATE")
        old,active = late["monitor"]["forward_votes"]["fit_scores"]
        self.assertEqual((old["recorded"],old["pending"],active["recorded"],active["awaiting_record"]),(1,1,0,1))
        ticks = iter([now,now+timedelta(seconds=290)])
        overdue = inspect(*args,self.daily,clock=ticks.__next__)
        previous,current = overdue["fit_scores"]
        self.assertEqual(previous,old)
        self.assertEqual((current["awaiting_record"],current["missing"]),(0,1))
        self.assertEqual((overdue["awaiting_record"],overdue["missing"]),(0,1))
        self.assertEqual(overdue["delayed"]["missing_records"],7)
        self.assertIsNone(active["agents"]["ORBIT"]["brier"])
        for i in range(288,297):
            if i>288:
                now = poll(i)
            self.assertTrue(record(*args,self.daily,clock=lambda:now))
            if i == 289:
                status = view()
                journal_status = status["monitor"]["forward_votes"]
                self.assertEqual((journal_status["matured"],journal_status["active_matured"]),(1,0))
                self.assertEqual(status["readiness"]["checks"]["forecasts"],"AWAITING_OUTCOME")
                settled,active = journal_status["fit_scores"]
                self.assertEqual((settled["matured"],active["matured"],active["pending"]),(1,0,1))
                self.assertEqual(settled["training_sha256"],first["training_sha256"])
                self.assertEqual(settled["agents"],journal_status["agents"])
                self.assertEqual(active["training_sha256"],journal_status["training_sha256"])
                self.assertEqual(active["trained_through_ms"]-settled["trained_through_ms"],24*3600*1000)
                self.assertIsNone(active["agents"]["ORBIT"]["frequency_brier"])
                latest = journal_status["last_outcome"]
                self.assertEqual({k:latest[k] for k in next_window},next_window)
                self.assertEqual(latest["target"],"LONG")
                self.assertNotEqual(latest["training_sha256"],journal_status["training_sha256"])
                freq = self.fixed.references[latest["training_sha256"]]
                old_loss = sum((p-int(k=="LONG"))**2 for k,p in zip(CLASSES,freq))
                for agent in journal_status["agents"].values():
                    self.assertAlmostEqual(agent["frequency_brier"],old_loss)
        report = view()
        self.assertEqual(report["monitor"]["advisory"]["daily_fits"],2)
        votes = report["monitor"]["forward_votes"]
        self.assertEqual((votes["matured"],votes["active_matured"],votes["missing"],votes["gap"]),(2,1,0,0))
        self.assertEqual(votes["gain_uncertainty"]["elapsed_windows"],2)
        self.assertTrue(all("gain_uncertainty" not in f for f in votes["fit_scores"]))
        self.assertEqual(report["readiness"]["checks"]["forecasts"],"SCORED")
        self.assertEqual(votes["class_counts"],{"LONG":2,"SHORT":0,"WAIT":0})
        self.assertEqual(votes["last_outcome"]["training_sha256"],votes["training_sha256"])
        second = completed_bars("BTCUSDT",lambda _:market(288),now=NOW+timedelta(days=1))
        # Rebuild the new seed using a pair of overlapping 219-bar public fixture pages.
        first_page = completed_bars("BTCUSDT",lambda _:market(),now=NOW)
        bridge = completed_bars("BTCUSDT",lambda _:market(140),now=NOW+timedelta(minutes=700))
        joined = first_page[-55:] + bridge[-140:] + second[-148:]
        active = self.daily.bind(joined)
        freq = active.references[votes["training_sha256"]]
        new_loss = sum((p-int(k=="LONG"))**2 for k,p in zip(CLASSES,freq))
        self.assertNotAlmostEqual(old_loss,new_loss)
        previous,current = votes["fit_scores"]
        self.assertEqual(previous,settled)
        self.assertEqual(previous["vote_limits"],vote_limits(active.panels[0]))
        self.assertEqual(current["vote_limits"],vote_limits(active.panels[1]))
        self.assertNotEqual(previous["vote_limits"],current["vote_limits"])
        self.assertEqual(previous["joint_vote_limits"],joint_vote_limits(active.panels[0]))
        self.assertEqual(current["joint_vote_limits"],joint_vote_limits(active.panels[1]))
        self.assertEqual((current["recorded"],current["matured"],current["pending"]),(9,1,1))
        for name,agent in votes["agents"].items():
            self.assertAlmostEqual(previous["agents"][name]["frequency_brier"],old_loss)
            self.assertAlmostEqual(current["agents"][name]["frequency_brier"],new_loss)
            self.assertAlmostEqual(agent["frequency_brier"],(old_loss+new_loss)/2)
            band = votes["gain_uncertainty"]["bounds"][name]
            self.assertAlmostEqual(band["observed"],agent["frequency_minus_model"])
            self.assertAlmostEqual(agent["frequency_minus_model"],agent["frequency_brier"]-agent["brier"])
            gains = [fit["agents"][name]["frequency_minus_model"] for fit in (previous,current)]
            self.assertEqual(previous["agents"][name]["omission_ranges"],[])
            self.assertEqual(current["agents"][name]["omission_ranges"],[])
            self.assertEqual(agent["omission_ranges"],[dict(omitted=1,retained=1,
                             min_improvement=min(gains),max_improvement=max(gains))])
        self.assertFalse(report["orders_enabled"])
        self.assertEqual(snapshot(db,clock=now.timestamp)["summary"],report["summary"])
        self.assertFalse(report["poll_health"]["uninterrupted_day"])
        self.assertEqual(report["readiness"]["evidence_screen"],"BLOCKED")
        with self.assertRaisesRegex(ValueError,"ADVISORY_NOT_CURRENT"):
            inspect(*args,self.fixed,clock=lambda:now)
