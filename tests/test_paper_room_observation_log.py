"""Private web observer views use real locally generated books, never exchange accounts."""
from datetime import timedelta
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from agents.analysis_app import Research
from agents.analysis_observers import ObservationLog, observation_status
from agents.paper_room_observer import encode, observe
from agents.paper_room_audit import audit

if __package__:
    from .test_paper_room_advisors import history
    from .test_paper_room_observer import NOW, market, rss
    from .test_paper_room_seed import okx
else:
    from test_paper_room_advisors import history
    from test_paper_room_observer import NOW, market, rss
    from test_paper_room_seed import okx


def append(paths, record):
    with paths[1].open("a",encoding="utf-8") as log:
        log.write(encode(record)+"\n")


def observation(folder, venue, step=0):
    paths = (folder/(venue+".sqlite"), folder/(venue+".jsonl"))
    now = NOW+timedelta(minutes=step*5)
    raw = market(step)
    if venue == "okx":
        raw = okx(raw["result"]["list"][1:])
    event = observe(paths[0],provider=venue,market_fetch=lambda _:raw,
                    clock=lambda:now,news_fetch=lambda name:rss(name,published=now))
    append(paths,event)
    return paths


def failure(when, code="MARKET_RATE_LIMITED"):
    return dict(error=code,poll_utc=when.isoformat(),orders_enabled=False,strategy_approved=False)


class ObservationLogTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.paths = observation(self.root,"bybit")
        self.reader = ObservationLog("bybit",*self.paths)

    def read(self, now=NOW):
        return observation_status(self.reader.read(lambda:now),now)

    def test_clocks_recovery_and_backfill_are_separate_from_direct_observation(self):
        view = self.read()
        self.assertEqual(view["status"],"CURRENT")
        self.assertEqual(observation_status(view,NOW+timedelta(minutes=5))["status"],"DELAYED")
        self.assertEqual(observation_status(view,NOW-timedelta(seconds=1)),{"status":"UNVERIFIED"})
        lost = NOW+timedelta(minutes=5)
        append(self.paths,failure(lost))
        self.assertEqual(self.read(lost)["status"],"FAILED")
        observation(self.root,"bybit",2)
        view = self.read(NOW+timedelta(minutes=10))
        self.assertEqual((view["status"],view["observations"],view["backfilled"]),("CURRENT",2,1))
        self.assertEqual((view["attempts"],view["failures"]),(3,1))
        self.assertEqual((view["market_run"],view["news_run"],view["required_bars"]),(1,1,289))
        self.assertEqual(view["incident"]["recovery"],"LATER_SLOT")
        self.assertEqual(view["incident"]["elapsed_ms"],300000)
        self.assertFalse(view["orders_enabled"] or view["used_for_decisions"] or view["market_day"])

    def test_truncation_edits_and_wrong_source_are_rejected(self):
        log = self.paths[1]
        first = log.read_bytes()
        append(self.paths,failure(NOW))
        self.read()
        log.write_bytes(first)
        with self.assertRaisesRegex(ValueError,"SESSION_HISTORY_SHORTENED"):
            self.read()
        append(self.paths,failure(NOW,"HTTP_RATE_LIMITED"))
        with self.assertRaisesRegex(ValueError,"SESSION_HISTORY_CHANGED"):
            self.read()
        with self.assertRaisesRegex(ValueError,"SOURCE_MISMATCH"):
            ObservationLog("okx",*self.paths).read(lambda:NOW)

    def test_reject_concurrent_appends_and_future_receipts_before_advancing_prefix(self):
        def raced(*args,**kwargs):
            result = audit(*args,**kwargs)
            append(self.paths,failure(NOW+timedelta(seconds=1)))
            return result
        with patch("agents.analysis_observers.audit",side_effect=raced):
            with self.assertRaisesRegex(ValueError,"SESSION_INPUT_CHANGED"):
                self.read()
        with self.assertRaisesRegex(ValueError,"CLOCK_ROLLBACK"):
            self.read()
        self.assertEqual(self.reader.prefix,{})
        self.assertEqual(self.read(NOW+timedelta(seconds=2))["status"],"FAILED")

    def test_read_only_and_no_private_fields(self):
        append(self.paths,failure(NOW,"private error example"))
        before = [p.read_bytes() for p in self.paths]
        with patch("socket.socket",side_effect=AssertionError("network")):
            info = self.read()
        self.assertEqual([p.read_bytes() for p in self.paths],before)
        self.assertEqual(info["incident"]["last_code"],"UNCLASSIFIED")
        for token in ("private error",str(self.root),"snapshot","articles","sha256","Bitcoin ETF","room.sqlite"):
            self.assertNotIn(token,json.dumps(info))

    def test_slow_and_broken_ledger_do_not_block_the_other_venue_or_the_market(self):
        other = observation(self.root,"okx")
        app = Research(history(2016),observers=dict(bybit=self.paths,okx=other),clock=lambda:NOW)
        app.update("okx")
        app.next_attempt["okx"] = float("inf")
        waiting, release, done = Event(),Event(),Event()
        real = app.update
        def slow(key):
            waiting.set()
            release.wait(5)
            real(key)
            done.set()
        with patch.object(app,"update",side_effect=slow) as run:
            try:
                pending = app.report()
                self.assertTrue(waiting.wait(2))
                for _ in range(5):
                    views = app.report()["observations"]
                    self.assertEqual(views["bybit"],{"status":"PENDING"})
                    self.assertEqual(views["okx"]["status"],"CURRENT")
                self.assertEqual(run.call_count,1)
            finally:
                release.set()
                self.assertTrue(done.wait(3))
        self.assertEqual(app.report()["observations"]["bybit"]["status"],"CURRENT")
        self.paths[1].write_bytes(b"partial")
        with self.assertLogs(level="WARNING"):
            app.update("bybit")
        report = app.report()
        self.assertEqual(report["observations"]["bybit"],{"status":"UNVERIFIED"})
        self.assertEqual(report["observations"]["okx"]["status"],"CURRENT")
        self.assertEqual(report["market"],pending["market"])
        self.assertFalse(report["orders_enabled"])
