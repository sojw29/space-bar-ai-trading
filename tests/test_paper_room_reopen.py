"""Check private handoff inputs before any new public attempt."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from io import StringIO
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch

from agents import paper_room_reopen as handoff
from agents.paper_room_observer import encode, observe
from agents.paper_room_start import start

if __package__:
    from .test_paper_room_observer import NOW, market, rss
    from .test_paper_room_seed import fetch
else:
    from test_paper_room_observer import NOW, market, rss
    from test_paper_room_seed import fetch


@unittest.skipUnless(os.name=="posix","local private startup directory")
class ReopenTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)/"one"
        self.room = self.root/"room"
        self.initial = self.root.with_name("start.json")
        self.latest = self.root.with_name("last.jsonl")
        self.now = NOW
        self.requests = []
        self.enterContext(patch("socket.socket",side_effect=AssertionError("unexpected request")))
        self.result = start(self.root,session="private",provider="bybit",clock=self.clock,
                            sleep=self.sleep,collect=self.collect,fetch=fetch)
        self.initial.write_text(encode(self.result)+"\n")
        self.requests.clear()

    def clock(self):
        return self.now

    def sleep(self,seconds):
        self.now += timedelta(seconds=seconds)

    def collect(self,path,*,provider,clock,stage_poll=None):
        self.requests.append(clock())
        self.assertEqual(provider,"bybit")
        i = int((clock()-NOW).total_seconds()//300)
        return observe(path,provider=provider,clock=clock,market_fetch=lambda _:market(i),
                       news_fetch=rss,stage_poll=stage_poll)

    def read(self,**opts):
        defaults = dict(clock=self.clock,sleep=self.sleep,collect=self.collect)
        return list(handoff.reopen(self.root,self.initial,**{**defaults,**opts}))

    def save(self,rows):
        self.latest.write_text("".join(encode(row)+"\n" for row in rows))

    def content(self):
        return {p.name:p.read_bytes() for p in self.room.iterdir()}

    def cli_failure(self, *options):
        out, err = StringIO(), StringIO()
        args = ["reopen", str(self.root), "--initial", str(self.initial), *options]
        with patch("sys.argv", args), redirect_stdout(out), redirect_stderr(err), self.assertRaises(SystemExit) as stopped:
            handoff.main()
        self.assertEqual(stopped.exception.code, 1)
        self.assertNotIn(str(self.root.parent), err.getvalue())
        self.assertEqual(err.getvalue().count("\n"), 1)
        return out.getvalue(), err.getvalue()

    def test_cli_rejects_incomplete_retained_file_without_logging_contents_or_modifying_room(self):
        before = self.content()
        self.latest.write_bytes(b'{"session":"secret-id"')
        out, err = self.cli_failure("--latest", str(self.latest))
        self.assertEqual(out, "")
        self.assertIn("INCOMPLETE_HANDOFF", err)
        self.assertNotIn("secret-id", err)
        self.assertEqual(self.content(), before)
        self.assertFalse(self.requests)

    def test_cli_stop_preserves_complete_receipts_and_redacts_untrusted_failures(self):
        first, = self.read(cycles=1)
        before = self.content()
        for error, code in (
            (RuntimeError("MISSED_SESSION_PHASE"), "MISSED_SESSION_PHASE"),
            (ValueError("ADVISORY_NOT_CURRENT"), "ADVISORY_NOT_CURRENT"),
            (ValueError("VOTE_MISMATCH"), "VOTE_MISMATCH"),
            (ValueError("SESSION_FILE_CHANGED"), "SESSION_FILE_CHANGED"),
            (OSError("secret-path\n"), "LOCAL_IO"),
            (handoff.sqlite3.OperationalError("secret-table"), "LOCAL_DB"),
            (ValueError("MISSED_SESSION_PHASE\nsecret"), "UNCLASSIFIED"),
            (RuntimeError("SECRET_CAPITALIZED_CODE"), "UNCLASSIFIED"),
            (KeyError("secret"), "UNCLASSIFIED"),
        ):
            with self.subTest(code=code):
                def interrupted():
                    yield first
                    raise error
                with patch.object(handoff, "reopen", return_value=interrupted()):
                    out, err = self.cli_failure("--first", "--public", "--cycles", "2")
                self.assertEqual(out, encode(first) + "\n")
                self.assertIn("[" + code + "]", err)
                self.assertIn("--public", err)
                self.assertNotIn("secret", err.lower())
                self.assertNotIn(first["checkpoint"], err)
        self.assertEqual(self.content(), before)

    def blocked(self,**kwargs):
        before = self.content()
        forbidden = Mock(side_effect=AssertionError("attempted continuation"))
        with self.assertRaises((ValueError,RuntimeError,OSError)):
            self.read(cycles=1,sleep=forbidden,collect=forbidden,**kwargs)
        self.assertEqual(before,self.content())
        forbidden.assert_not_called()

    def test_first_review_redacts_pins_and_remains_read_only_when_stale(self):
        before = self.content()
        result, = self.read()
        self.assertEqual(result["checks"]["market"],"CURRENT")
        self.assertEqual(result["evidence_screen"],"BLOCKED")
        self.assertTrue(result["paper_only"])
        for sensitive in ("private","sb1.","sup1.",str(self.root),self.result["training"]["csv_sha256"]):
            self.assertNotIn(sensitive,encode(result))
        self.sleep(610)
        stale, = self.read()
        self.assertEqual(stale["checks"]["supervision"],"STALE")
        self.assertEqual(result["recovery_capacity"]["backfill_bars"],0)
        self.assertEqual(stale["recovery_capacity"]["backfill_bars"],1)
        self.assertEqual(stale["recovery_capacity"]["remaining_supervision_rows"],39999)
        self.assertFalse(stale["orders_enabled"] or stale["unattended_approved"])
        self.assertEqual(before,self.content())
        self.assertFalse(self.requests)

    def test_all_retained_rows_verified_and_latest_state_pinned_for_next_run(self):
        rows = self.read(cycles=2)
        self.save(rows)
        review, = self.read(latest=self.latest)
        self.assertEqual(review["verified_cycle_results"],2)
        self.assertEqual(review["supervision"]["verified"],3)
        with patch.object(handoff,"run",wraps=handoff.run) as runner:
            event, = self.read(latest=self.latest,cycles=1)
        for key in ("checkpoint","supervision_checkpoint"):
            self.assertEqual(runner.call_args.kwargs[key],rows[-1][key])
        self.assertEqual(event["consecutive_checks"],4)
        self.assertEqual(len(self.requests),3)
        # A receipt committed before loss of stdout must still be replayed.
        with patch.object(handoff,"run",wraps=handoff.run) as runner:
            event2, = self.read(latest=self.latest,cycles=1)
        self.assertEqual(runner.call_args.kwargs["checkpoint"],event["checkpoint"])
        self.assertEqual(event2["consecutive_checks"],5)

    def test_long_outage_preserves_missing_forecasts_and_supervision_slots(self):
        if __package__:
            from .test_paper_room_backfill import historical
        else:
            from test_paper_room_backfill import historical
        def collect(path,**kwargs):
            return observe(path,market_fetch=lambda _:market(576),
                           news_fetch=lambda name:rss(name,published=self.now),**kwargs)
        self.sleep(576*300)
        with patch("agents.paper_room_backfill._fetch",side_effect=lambda url:encode(historical(url)).encode()) as fetch:
            for options in ({},{"cycles":2},{"cycles":1,"retry_once":True}):
                with self.assertRaisesRegex(ValueError,"INVALID_GAP_RECOVERY_OPTIONS"):
                    self.read(bridge_gap=True,**options)
            fetch.assert_not_called()
            row, = self.read(cycles=1,bridge_gap=True,collect=collect)
            self.assertEqual(fetch.call_count,2)
        self.assertEqual((row["new_polls"],row["new_forecast"],row["missing_slots"]),(1,True,575))
        self.save([row])
        review, = self.read(latest=self.latest)
        self.assertEqual(review["observations"],2)
        self.assertEqual(review["supervision"]["consecutive_checks"],1)
        self.assertEqual(review["forecast_counts"]["recorded"],2)
        self.assertEqual(review["forecast_counts"]["matured"],0)
        self.assertEqual(review["evidence_screen"],"BLOCKED")
        self.assertFalse(review["orders_enabled"])

    def test_failed_poll_checkpoint_and_later_recovery(self):
        failure, = self.read(collect=Mock(side_effect=TimeoutError),cycles=1)
        self.assertEqual(failure["status"],"UNVERIFIED")
        self.save([failure])
        review, = self.read(latest=self.latest)
        self.assertEqual(review["supervision"]["unsuccessful"],1)
        recovered, = self.read(latest=self.latest,cycles=1)
        self.assertEqual(recovered["status"],"VERIFIED")
        self.assertEqual(recovered["consecutive_checks"],1)
        self.save([failure,recovered])
        self.assertEqual(self.read(latest=self.latest)[0]["verified_cycle_results"],2)

    def test_reject_valid_earlier_room_with_newer_retained_results(self):
        backup = self.root.with_name("earlier")
        shutil.copytree(self.root,backup)
        self.save(self.read(cycles=2))
        self.root = backup
        self.room = self.root/"room"
        self.blocked(latest=self.latest)

    def test_changed_anchor_or_wrong_csv_bytes_do_not_fetch(self):
        local = self.room/"initial.json"
        raw = self.initial.read_bytes()
        self.initial.write_bytes(b" "+raw)
        self.blocked()
        for bad in (dict(self.result,orders_enabled=True),dict(self.result,slot=self.result["slot"]+300),
                    dict(self.result,training=dict(self.result["training"],first_observation_sha256="0"*64))):
            for p in (self.initial,local):
                p.write_text(encode(bad)+"\n")
            self.blocked()
        for p in (self.initial,local):
            p.write_bytes(raw)
        seed = self.room/"training.csv"
        seed.write_bytes(seed.read_bytes().replace(b"\r\n",b"\n"))
        self.blocked()

    def test_reject_torn_duplicate_reordered_and_mixed_pins_in_batch(self):
        a,b,c = self.read(cycles=3)
        for rows in ([a,c],[b,a],[a,a],[self.result],[dict(a,orders_enabled=True)],
                     [dict(a,status="UNVERIFIED"),b,c],[a,dict(b,checkpoint=c["checkpoint"]),c],
                     [a,dict(b,supervision_checkpoint=a["supervision_checkpoint"]),c]):
            self.save(rows)
            self.blocked(latest=self.latest)
        for raw in (b"",b"{}" ,b"x"*(handoff.MAX_LINE+1),b'{"slot":1,"slot":2}\n'):
            self.latest.write_bytes(raw)
            self.blocked(latest=self.latest)

    def test_separate_evidence_required_and_late_substitution_stops(self):
        trusted = self.initial
        self.initial = self.room/"initial.json"
        self.blocked()
        self.initial = trusted
        self.latest.symlink_to(self.initial)
        self.blocked(latest=self.latest)
        original = handoff._verify_batch
        def race(*args):
            original(*args)
            self.initial.write_bytes(b"")
        with patch.object(handoff,"_verify_batch",side_effect=race),patch.object(handoff,"run") as runner:
            self.blocked()
        runner.assert_not_called()

    def test_torn_poll_preview_and_pinned_recovery_before_next_observation(self):
        rows = self.read(cycles=1)
        self.save(rows)
        def interrupt(fd,data):
            os.write(fd,data[:41])
            raise OSError("stop")
        with patch("agents.paper_room_resume.append_synced",side_effect=interrupt):
            with self.assertRaises(OSError):
                self.read(latest=self.latest,cycles=1)
        before = self.content()
        review, = self.read(latest=self.latest)
        self.assertGreater(review["pending_poll_bytes"],0)
        self.assertEqual(self.content(),before)
        self.save([dict(rows[0],checkpoint=self.result["checkpoint"])])
        self.blocked(latest=self.latest)
        self.save(rows)
        result, = self.read(latest=self.latest,cycles=1)
        self.assertEqual(result["restored_poll_bytes"],review["pending_poll_bytes"])
        self.assertEqual(len(self.requests),2)
        self.assertEqual((result["new_polls"],result["new_forecast"]),(0,True))
        self.assertIsNone(self.read(latest=self.latest)[0]["pending_poll_bytes"])
        self.assertTrue((self.room/"polls.jsonl").read_bytes().startswith(before["polls.jsonl"]))

    def test_failed_observation_with_full_unacknowledged_log_never_refetches(self):
        with patch("agents.paper_room_resume.acknowledge",side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.read(collect=Mock(side_effect=TimeoutError),cycles=1)
        before = self.content()
        self.assertEqual(self.read()[0]["pending_poll_bytes"],0)
        self.assertEqual(self.content(),before)
        event, = self.read(cycles=1)
        self.assertEqual((event["status"],event["restored_poll_bytes"]),("UNVERIFIED",0))
        self.assertFalse(self.requests)
