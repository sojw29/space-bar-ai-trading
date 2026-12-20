"""Recover old prices without manufacturing old observations or ballots."""
from datetime import timedelta
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room_audit import audit
from agents.paper_room_observer import encode, observe
from agents.paper_room_resume import main, recover_only, resume
from agents.paper_room_seed import MAX_BYTES

if __package__:
    from .test_paper_room_observer import END, NOW, market, rss
    from .test_paper_room_seed import bars, okx, response
else:
    from test_paper_room_observer import END, NOW, market, rss
    from test_paper_room_seed import bars, okx, response


def historical(url):
    data = response(url)
    if "result" in data:
        rows = data["result"]["list"]
        for row in rows:
            if int(row[0])==END-INTERVAL_MS:
                row[5] = 2000
        data["time"] = int(rows[0][0])+INTERVAL_MS
    return data


@unittest.skipUnless(os.name=="posix","requires Unix writer locks")
class BackfillTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch("socket.socket",side_effect=AssertionError("unexpected network")))

    def start(self,provider="bybit"):
        self.provider = provider
        folder = Path(tempfile.mkdtemp(dir=self.root))
        self.db,self.log = (folder/(provider+name) for name in (".sqlite",".jsonl"))
        self.now = NOW
        self.news = Mock(side_effect=lambda name:rss(name,published=self.now))
        first = self.collect(self.db,provider=provider,clock=lambda:self.now)
        self.log.write_text(encode(first)+"\n")
        self.news.reset_mock()
        self.original = self.db.read_bytes()

    def collect(self,path,**kw):
        i = int((self.now-NOW).total_seconds()//300)
        page = market(i) if self.provider=="bybit" else okx(bars(END+i*INTERVAL_MS,219))
        return observe(path,market_fetch=lambda _:page,news_fetch=self.news,**kw)

    def poll(self,i,*,enabled=True,fetch=None):
        self.now = NOW+timedelta(minutes=5*i,seconds=10)
        with patch("agents.paper_room_backfill._fetch",side_effect=fetch or
                   (lambda url:encode(historical(url)).encode())) as requests:
            result = resume(self.db,self.log,provider=self.provider,polls=1,collect=self.collect,
                            clock=lambda:self.now,sleep=Mock(side_effect=AssertionError("unexpected wait")),
                            bridge_gap=enabled)
        return result,requests.call_count

    def review(self):
        return audit(self.db,poll_log=self.log,with_evidence=True)

    def test_exact_page_boundaries_and_unchanged_default(self):
        for i,pages in [(218,0),(219,1),(427,1),(428,2),(643,2),(644,0)]:
            with self.subTest(i=i):
                self.start()
                result,n = self.poll(i)
                self.assertEqual(n,pages)
                report = self.review()
                if i==644:
                    self.assertEqual(report["poll_health"]["last_failure_code"],"NO_RECOVERY_OVERLAP")
                    self.news.assert_not_called()
                    self.assertEqual(report["poll_health"]["failures"],1)
                    control = self.db.with_suffix(".unchanged")
                    control.write_bytes(self.original)
                    self.assertEqual(audit(self.db,with_evidence=True),audit(control,with_evidence=True))
                else:
                    self.assertEqual(result["failures"],0)
                    self.assertEqual((report["backfilled"],report["observations"]),(i-1,2))
                    self.assertEqual(report["poll_health"]["uninterrupted_bars"],1)
        self.start()
        result,n = self.poll(300,enabled=False)
        self.assertEqual((n,result["failures"]),(0,1))
        self.assertEqual(self.review()["poll_health"]["last_failure_code"],"NO_RECOVERY_OVERLAP")

    def test_same_venue_two_page_results_equal_one_wide_response(self):
        for provider in ("bybit","okx"):
            with self.subTest(provider=provider):
                self.start(provider)
                expected = self.db.with_suffix(".control")
                expected.write_bytes(self.original)
                result,n = self.poll(576)
                self.assertEqual((n,result["failures"]),(2,0))
                wide = bars(END+576*INTERVAL_MS,650)
                if provider=="bybit":
                    wide[576][5] = 2000
                    data = market(576)
                    data["result"]["list"] = wide
                else:
                    data = okx(wide)
                control = observe(expected,provider=provider,market_fetch=lambda _:data,
                                  news_fetch=self.news,clock=lambda:self.now)
                self.assertEqual(encode(control),self.log.read_text().splitlines()[-1])
                history,_,receipts = self.review()["_evidence"]
                self.assertEqual(history,audit(expected,with_evidence=True)["_evidence"][0])
                self.assertEqual(list(receipts),[54,630])
                self.assertFalse(control["snapshot"]["orders_enabled"])

    def test_reject_changed_candles_at_both_seams_and_inside_the_old_book(self):
        for target in (1,2,3):
            with self.subTest(target=target):
                self.start()
                urls = []
                def revised(url):
                    urls.append(url)
                    data = historical(url)
                    rows = data["result"]["list"]
                    if target==len(urls):
                        rows[0][5] += 1
                    if target==3 and len(urls)==2:
                        next(row for row in rows if int(row[0])==END-INTERVAL_MS)[5] += 1
                    return encode(data).encode()
                result,n = self.poll(576,fetch=revised)
                self.assertEqual((n,result["failures"]),(min(target,2),1))
                self.assertEqual(self.review()["poll_health"]["last_failure_code"],"REVISED_CLOSED_CANDLE")
                self.assertEqual(self.review()["bars"],55)

    def test_bad_history_is_sanitized_before_news_or_writes_to_the_book(self):
        self.start("okx")
        def partial(url):
            data = historical(url)
            data["data"][20][-1] = "0"
            return encode(data).encode()
        for i,fetch in enumerate((partial,lambda _:b"private-error",lambda _:b"x"*(MAX_BYTES+1))):
            result,n = self.poll(576+i,fetch=fetch)
            self.assertEqual((n,result["failures"]),(1,1))
            self.assertEqual(self.review()["poll_health"]["last_failure_code"],"INVALID_RECOVERY_PAGE")
        self.assertNotIn("private-error",self.log.read_text())
        self.news.assert_not_called()
        self.assertEqual(self.review()["observations"],1)

    def test_late_first_page_stops_second_request_and_news(self):
        self.start()
        def late(url):
            self.now += timedelta(seconds=280)
            return encode(historical(url)).encode()
        result,n = self.poll(576,fetch=late)
        self.assertEqual((n,result["failures"]),(1,1))
        self.news.assert_not_called()
        self.assertEqual(self.review()["poll_health"]["last_failure_code"],"MARKET_WINDOW_EXPIRED")

    def test_interrupted_append_replays_exactly_once_offline(self):
        self.start()
        def interrupt(fd,data):
            os.write(fd,data[:100])
            raise OSError("interrupted")
        with patch("agents.paper_room_resume.append_synced",side_effect=interrupt):
            with self.assertRaises(OSError):
                self.poll(576)
        for label in ("RESTORED","NO_PENDING"):
            result = recover_only(self.db,self.log,provider=self.provider,clock=lambda:self.now)
            self.assertEqual(result["recovery"],label)
            self.assertEqual((result["attempts"],result["observations"]),(2,2))
        self.assertEqual(self.review()["backfilled"],575)

    def test_explicit_single_public_poll_only(self):
        base = ["resume","book","log","--provider","okx","--bridge-gap"]
        with patch("agents.paper_room_resume.resume") as poll, patch("sys.stderr"):
            for extra in (["--recover-only"],["--public","--polls","2"],["--public","--retry-once"]):
                with patch("sys.argv",base+extra), self.assertRaises(SystemExit):
                    main()
            poll.assert_not_called()
            poll.return_value = {"failures":0}
            with patch("sys.argv",base+["--public"]),patch("builtins.print"):
                self.assertEqual(main(),0)
            self.assertTrue(poll.call_args.kwargs["bridge_gap"])
