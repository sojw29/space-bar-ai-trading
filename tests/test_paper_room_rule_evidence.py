"""Regression checks for independent V26 evidence, including shared producer faults."""
from copy import deepcopy
from datetime import timedelta
from math import sqrt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from agents.multi_agent_v26 import analyze
from agents.paper_room import replay
from agents.paper_room_audit import audit
from agents.paper_room_checks import verify_risk
from agents.paper_room_delayed import compare
from agents.paper_room_observer import observe
from agents.paper_room_rule_evidence import verify_rule_evidence

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_delayed import sample
    from .test_paper_room_observer import END, NOW, market, rss
else:
    from test_paper_room import candles
    from test_paper_room_delayed import sample
    from test_paper_room_observer import END, NOW, market, rss


def flat():
    rows = candles()
    for bar in rows:
        bar.update(open=100.,low=100.,close=100.,high=100.,volume=1000.)
    return rows


class RuleEvidenceTests(TestCase):
    def test_swapped_ballots_with_unchanged_totals_and_equity(self):
        rows = candles()
        rows[-2]["high"] = rows[-1]["close"]
        run = replay(rows,trace=True)
        votes = run["latest"]["meeting"]["analysis"]["agents"]
        self.assertEqual((votes[0]["decision"],votes[2]["decision"]),("LONG","WAIT"))
        for key in ("decision","reason","confidence"):
            votes[0][key],votes[2][key] = votes[2][key],votes[0][key]
        with self.assertRaisesRegex(ValueError,"RULE_BALLOT_MISMATCH"):
            verify_risk(run["timeline"],rows,summaries=run["summaries"])

    def test_scope_metrics_reasons_and_weights_are_checked_without_the_producer(self):
        rows = candles()
        steps = replay(rows,trace=True)["timeline"]
        with patch("agents.paper_room.analyze",side_effect=AssertionError("producer called")):
            verify_risk(steps,rows)
            for key,value in (("schema_version","25.0"),("symbol","ETHUSDT"),("timeframe","1m"),
                              ("last_closed_candle_utc",NOW.isoformat()),("paper_only",1),
                              ("orders_enabled",0),("live_trading_approved",True),
                              ("independent_oos_verified",True)):
                bad = deepcopy(steps)
                bad[0]["meeting"]["analysis"][key] = value
                with self.subTest(key=key),self.assertRaisesRegex(ValueError,"INVALID_RULE_SCOPE"):
                    verify_risk(bad,rows)
            for key in ("volume_ratio","sma20","sma50","realized_volatility"):
                bad = deepcopy(steps)
                bad[0]["meeting"]["analysis"]["metrics"][key] += .000001
                with self.subTest(key=key),self.assertRaisesRegex(ValueError,"RULE_METRIC_MISMATCH"):
                    verify_risk(bad,rows)
            for i in range(6):
                for key,value in (("reason","incorrect"),("confidence",False)):
                    bad = deepcopy(steps)
                    bad[0]["meeting"]["analysis"]["agents"][i][key] = value
                    with self.subTest(i=i,key=key),self.assertRaisesRegex(ValueError,"RULE_BALLOT_MISMATCH"):
                        verify_risk(bad,rows)

    def test_veto_uses_unrounded_moves_even_when_the_display_matches(self):
        for offset in (-1e-8,1e-8):
            rows = flat()
            value = 100*(1+.02*sqrt(20)+offset)
            rows[-1].update(close=value,high=value)
            analysis = replay(rows)["latest"]["meeting"]["analysis"]
            self.assertEqual(analysis["metrics"]["realized_volatility"],.02)
            self.assertIs(analysis["commander"]["risk_veto"],offset>0)
            verify_rule_evidence(analysis,rows)
            analysis["commander"]["risk_veto"] = offset<0
            with self.assertRaisesRegex(ValueError,"RULE_COMMAND_MISMATCH"):
                verify_rule_evidence(analysis,rows)

    def test_volume_uses_prior_bars_and_price_thresholds_use_full_precision(self):
        for volume,close,orbit,pulse in ((1299.9999,100.299999,"WAIT","WAIT"),
                                         (1300.,100.300001,"LONG","LONG"),
                                         (1300.,99.699999,"SHORT","SHORT"),
                                         (2000.,100.,"WAIT","WAIT")):
            rows = flat()
            rows[-1].update(close=close,low=min(100.,close),high=max(100.,close),volume=volume)
            analysis = replay(rows)["latest"]["meeting"]["analysis"]
            self.assertEqual(analysis["metrics"]["volume_ratio"],round(volume/1000,4))
            votes = analysis["agents"]
            self.assertEqual((votes[1]["decision"],votes[3]["decision"]),(orbit,pulse))
            verify_rule_evidence(analysis,rows)
            votes[1]["decision"] = "WAIT" if orbit!="WAIT" else "LONG"
            with self.assertRaisesRegex(ValueError,"RULE_BALLOT_MISMATCH"):
                verify_rule_evidence(analysis,rows)
        rows = flat()
        for bar in rows[:-1]:
            bar["volume"] = 0
        analysis = replay(rows)["latest"]["meeting"]["analysis"]
        self.assertIsNone(analysis["metrics"]["volume_ratio"])
        verify_rule_evidence(analysis,rows)

    def test_delayed_path_checks_missing_votes_and_recovered_bars(self):
        for options in ({"gaps":[55]}, {"missing":[55]}, {}):
            evidence,votes,now = sample(candles(60),**options)
            evidence[1][1]["meeting"]["analysis"]["metrics"]["volume_ratio"] = 999.
            with self.subTest(options=options), self.assertRaisesRegex(ValueError,"RULE_METRIC_MISMATCH"):
                compare(evidence,votes,now)

    def test_observer_rejects_corrupt_backfill_before_commit_or_staging(self):
        def corrupt(window):
            analysis = analyze(window)
            if window[-1]["timestamp"] == END//1000:
                analysis["metrics"]["volume_ratio"] = 999.
            return analysis

        with TemporaryDirectory() as folder:
            path = Path(folder)/"room.db"
            def insert(i,stage=None):
                return observe(path,provider="bybit",market_fetch=lambda _:market(i),news_fetch=rss,
                               clock=lambda:NOW+timedelta(minutes=i*5),stage_poll=stage)
            insert(0)
            prior = audit(path)
            with patch("agents.paper_room.analyze",side_effect=corrupt):
                with self.assertRaisesRegex(ValueError,"RULE_METRIC_MISMATCH"):
                    insert(2,lambda *_:self.fail("bad observation staged"))
            self.assertEqual(audit(path),prior)
            self.assertTrue(insert(2)["inserted"])
            self.assertEqual(audit(path)["backfilled"],1)

    def test_audit_rejects_same_fault_in_legacy_record_and_replay(self):
        def corrupt(window):
            analysis = analyze(window)
            del analysis["paper_only"]
            return analysis

        with TemporaryDirectory() as folder,patch("agents.paper_room.analyze",side_effect=corrupt):
            path = Path(folder)/"old.db"
            # Reproduce the former write path. Stored bytes match the faulty
            # replay, so only the independent evidence check can reject it.
            with patch("agents.paper_room_observer.verify_risk"):
                observe(path,provider="bybit",market_fetch=lambda _:market(),news_fetch=rss,clock=lambda:NOW)
            with self.assertRaisesRegex(ValueError,"INVALID_RULE_SCOPE"):
                audit(path)
