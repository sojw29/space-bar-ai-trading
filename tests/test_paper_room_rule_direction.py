"""The rule desk is graded from real observer receipts, never backfilled endpoints."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from agents.analysis_desk_evidence import NAMES, run
from agents.analysis_observers import ObservationLog
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
from agents.paper_room import LOOKBACK, replay

if __package__:
    from .test_paper_room_observation_log import observation, NOW
else:
    from test_paper_room_observation_log import observation, NOW


def sample(count, *, skip=(), fall=False, flat=False):
    candles = []
    for n in range(LOOKBACK-1+count):
        price = 100 + n * (-.1 if fall else .1)
        opening = price + (.01 if fall else -.01)
        if flat and n == LOOKBACK+6:
            price = candles[LOOKBACK+1]["open"]
            opening = price
        candles.append(dict(timestamp_ms=1704067200000+n*I, open=opening, close=price,
                            low=price-.02, high=price+.02, volume=2500 if n==LOOKBACK-1 else 1000))
    receipts = {i:(datetime.fromtimestamp((b["timestamp_ms"]+I)/1000, timezone.utc)+timedelta(seconds=15), "secret")
                for i,b in enumerate(candles) if i>=LOOKBACK-1 and i-LOOKBACK+1 not in skip}
    return candles, replay(candles, trace=True)["timeline"], receipts


class DirectionTests(unittest.TestCase):
    def grade(self, args):
        from agents.analysis_rule_direction import rule_direction
        return rule_direction(args)

    def test_both_venues_without_journal_or_closed_trades(self):
        with TemporaryDirectory() as tmp:
            for venue in ("bybit","okx"):
                for i in range(9):
                    paths = observation(Path(tmp),venue,i)
                report = ObservationLog(venue,*paths).read(lambda:NOW+timedelta(minutes=40))
                result = report["rule_direction"]
                self.assertEqual(result["end_ms"],report["close_ms"])
                self.assertEqual(result["observed"],report["observations"])
                self.assertEqual((result["pending"],result["gaps"]),(7,0))
                self.assertEqual(result["followed"]["count"],2)
                self.assertEqual(result["followed"]["agents"]["ATLAS"]["hits"],2)
                self.assertEqual(result["followed"]["agents"]["COMMANDER"]["long"],1)
                self.assertEqual(result["strict"]["count"],0)
                self.assertFalse(result["used_for_book"])

    def test_one_step_short_is_pending_and_same_price_is_not_a_hit(self):
        result = self.grade(sample(7))
        self.assertEqual((result["pending"],result["followed"]["count"]),(7,0))
        for fall,flat in ((False,False),(True,False),(False,True)):
            bars,steps,observed = sample(8, fall=fall, flat=flat)
            result = self.grade((bars,steps,observed))
            table = result["followed"]["agents"]
            self.assertEqual(tuple(table), NAMES)
            for name in ("ATLAS","ORBIT","PULSE","ECHO","COMMANDER"):
                row = table[name]
                self.assertEqual(row["short" if fall else "long"],1)
                self.assertEqual(row["hits"],int(not flat))
                self.assertEqual(row["misses"],int(flat))
                if flat:
                    miss = row["last_miss"]
                    self.assertEqual(miss,dict(close_ms=bars[-7]["timestamp_ms"],direction="LONG",
                                              open=bars[-6]["open"],close=bars[-1]["close"]))
                else:
                    self.assertIsNone(row["last_miss"])
            for name in ("QUANT","APEX"):
                self.assertEqual(table[name]["wait"],1)
                self.assertEqual(table[name]["misses"]+table[name]["hits"],0)
            self.assertNotIn("secret",json.dumps(result))

    def test_every_missing_direct_close_including_skipped_bar_disqualifies(self):
        for i in range(1,8):
            audit = self.grade(sample(9,skip=(i,)))
            self.assertEqual(audit["gaps"],1 if i==1 else 2)
            self.assertEqual(audit["followed"]["count"],0)
        # A late gap after grading cannot retroactively erase an earlier valid result.
        result = self.grade(sample(10,skip=(8,)))
        self.assertEqual(result["followed"]["count"],1)
        self.assertEqual(result["gaps"],2)

    def test_grid_is_time_based_and_strict_needs_all_history(self):
        for skip in ((),(2,10,58)):
            bars,steps,receipts = sample(130,skip=skip,fall=True)
            audit = self.grade((bars,steps,receipts))
            for key in ("followed","strict","half_hour"):
                targets=[]
                for i in receipts:
                    if not all(j in receipts for j in range(i+1,i+8)):
                        continue
                    if key=="strict" and not all(j in receipts for j in range(i-54,i+1)):
                        continue
                    if key=="half_hour" and (bars[i]["timestamp_ms"]+I)%(6*I):
                        continue
                    targets.append(i)
                self.assertEqual(audit[key]["count"],len(targets))
                for name in NAMES:
                    cell = audit[key]["agents"][name]
                    expected = []
                    for i in targets:
                        market = dict(close_ms=bars[i]["timestamp_ms"]+I,bars=bars[i-LOOKBACK+1:i+1])
                        expected.append(run(market,name)["decision"])
                    self.assertEqual([cell[x.lower()] for x in ("LONG","SHORT","WAIT")],
                                     [expected.count(x) for x in ("LONG","SHORT","WAIT")])
                    self.assertEqual(cell["hits"],expected.count("SHORT"))
            self.assertEqual(audit["observed"],len(receipts))
            self.assertEqual(audit["followed"]["count"]+audit["gaps"]+audit["pending"],len(receipts))

    def test_misaligned_or_duplicate_ballots_cannot_be_scored(self):
        for key in ("clock","vote","step"):
            args=sample(8)
            if key=="clock":
                args[2][54]=args[2][55]
            elif key=="vote":
                args[1][0]["meeting"]["analysis"]["agents"].pop()
            else:
                args[1][0]["bar_open_ms"]+=I
            with self.assertRaises(ValueError):
                self.grade(args)
