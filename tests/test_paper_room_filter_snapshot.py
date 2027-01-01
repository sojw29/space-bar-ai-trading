"""Recover the registered V26 engine privately. No market reads, promotion or live book."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from agents import analysis_filter_snapshot as snapshot
from agents import analysis_filter_registration as registration
from agents import paper_room_filter_study as study

if __package__:
    from .test_paper_room import candles
else:
    from test_paper_room import candles


HISTORICAL, FORWARD = "historical-2026-11", "forward-2027-01"

# This trusted test runs only in a just-restored, digest-verified private copy,
# independently of the importing interpreter and the development checkout.
_REPLAY = """
import json, sys
from pathlib import Path

def deny_network(event, args):
    if event.startswith(("socket.", "subprocess.")):
        raise AssertionError(event)

sys.addaudithook(deny_network)
sys.path.insert(0, str(Path.cwd()))
from agents import paper_room_filter_study as engine, paper_room_filter_trial as filters

plan = json.loads(Path("plan.json").read_bytes())
spec = json.loads(Path("protocol.json").read_bytes())
trial = filters.trial
trial._now_ms = lambda: spec["registered_ms"]
assert filters._protocol(plan, spec["plan_sha256"], spec["registered_ms"]) == spec
if spec["timing"] == "FUTURE_TEST_WINDOW":
    trial._now_ms = lambda: plan["end_exclusive_ms"] - 1
    try:
        trial._verified(Path("plan.json"), spec["plan_sha256"])
    except ValueError as exc:
        assert str(exc) == "TRIAL_NOT_FINISHED"
    else:
        raise AssertionError("early scoring")
bars = json.load(sys.stdin)
result = engine._period(bars, engine.LOOKBACK-1, len(bars))
for name, module in list(sys.modules.items()):
    if name.startswith("agents."):
        assert Path(module.__file__).resolve().parent == Path.cwd() / "agents"
print(json.dumps(result, allow_nan=False))
"""


@skipUnless(os.name == "posix", "Private source directories require POSIX file descriptors")
class FilterSnapshotTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.backup, self.restored = self.root/"backup", self.root/"restored"

    def test_private_verified_source_recovery_preserves_registration_after_drift(self):
        bars = candles(71)
        bars[34]["high"] = 110.
        bars[55]["volume"] = bars[62]["volume"] = 2000.
        expected = study._period(bars, 54, len(bars))
        self.assertEqual([row["selected"] for row in expected], [False, True])
        versions = []
        for name in (HISTORICAL, FORWARD):
            backup, destination = self.root/name, self.root/(name+"-restored")
            saved = snapshot.freeze(name, backup)
            self.assertEqual(saved["version_sha256"], registration.load()[name]["version_sha256"])
            self.assertEqual(saved["source_count"], 31)
            self.assertTrue(saved["paper_only"])
            for flag in ("orders_enabled", "live_trading_approved", "strategy_approved",
                         "used_for_book", "weights_changed", "independent_oos_verified", "validated_edge"):
                self.assertIs(saved[flag], False)
            versions.append(saved)
            active = self.root/(name+"-active")
            shutil.copytree(backup/"agents", active/"agents")
            folder = active/"docs"/"paper_room_trials"/"filters"/name
            folder.mkdir(parents=True)
            for key in ("plan.json", "protocol.json"):
                shutil.copyfile(backup/key, folder/key)
            changed = active/"agents"/"paper_room_filter_study.py"
            changed.write_bytes(b'raise AssertionError("changed engine must not load")')
            with patch.object(snapshot, "_TREE", active):
                with self.assertRaises(ValueError):
                    snapshot.freeze(name, self.root/"bad")
                self.assertFalse((self.root/"bad").exists())
                self.assertEqual(snapshot.restore(name, backup, destination), saved)
            self.assertIn(b"changed engine", changed.read_bytes())
            self.assertEqual(snapshot.verify(name, destination), saved)
            self.assertEqual({p.name for p in destination.iterdir()}, {"agents", "plan.json", "protocol.json"})
            self.assertEqual(len(list((destination/"agents").iterdir())), 31)
            for path in [destination, *destination.rglob("*")]:
                self.assertFalse(path.stat().st_mode & 0o077)
                if path.is_file():
                    source = backup/path.relative_to(destination)
                    self.assertEqual(path.read_bytes(), source.read_bytes())
                    self.assertFalse(path.samefile(source))
            proc = subprocess.run([sys.executable, "-ISB", "-c", _REPLAY], cwd=destination,
                                  input=json.dumps(bars), text=True, capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout), expected)
            self.assertEqual(snapshot.verify(name, destination), saved)
        self.assertEqual(versions[0]["version_sha256"], versions[1]["version_sha256"])
        self.assertNotEqual(versions[0]["protocol_sha256"], versions[1]["protocol_sha256"])

    def test_no_substitution_relabeling_or_injected_module(self):
        snapshot.freeze(HISTORICAL, self.backup)
        for name in (FORWARD, "../"+HISTORICAL, "custom"):
            with self.assertRaises(ValueError):
                snapshot.restore(name, self.backup, self.restored)
        for rel in ("plan.json", "protocol.json", "agents/atlas.py", "agents/__init__.py",
                    "agents/shadow.pyc", "archive.json"):
            file = self.backup/rel
            old = file.read_bytes() if file.exists() else None
            file.write_bytes((old or b"")+b'\nraise AssertionError("do not load")')
            with self.subTest(file=rel), self.assertRaises(ValueError):
                snapshot.restore(HISTORICAL, self.backup, self.restored)
            self.assertFalse(self.restored.exists())
            if old is None:
                file.unlink()
            else:
                file.write_bytes(old)
        (self.backup/"agents"/"atlas.py").unlink()
        with self.assertRaises(ValueError):
            snapshot.verify(HISTORICAL, self.backup)

    def test_file_links_special_files_and_directory_links_are_rejected(self):
        snapshot.freeze(HISTORICAL, self.backup)
        proxy = self.root/"proxy"
        proxy.symlink_to(self.backup, target_is_directory=True)
        with self.assertRaises(OSError):
            snapshot.restore(HISTORICAL, proxy, self.restored)
        target = self.backup/"agents"/"atlas.py"
        outside = self.root/"outside"
        target.rename(outside)
        target.symlink_to(outside)
        with self.assertRaises(ValueError):
            snapshot.restore(HISTORICAL, self.backup, self.restored)
        target.unlink()
        os.mkfifo(target)
        with self.assertRaises(ValueError):
            snapshot.restore(HISTORICAL, self.backup, self.restored)
        self.assertFalse(self.restored.exists())
        self.assertTrue(outside.is_file())

    def test_exclusive_destination_and_no_in_place_or_nested_writes(self):
        saved = snapshot.freeze(HISTORICAL, self.backup)
        self.restored.mkdir()
        marker = self.restored/"keep"
        marker.write_bytes(b"preserved")
        with self.assertRaises(FileExistsError):
            snapshot.restore(HISTORICAL, self.backup, self.restored)
        self.assertEqual(marker.read_bytes(), b"preserved")
        for target in (self.backup, self.backup/"nested", self.backup/".."/"elsewhere",
                       snapshot._TREE/"agents"/"nested"):
            with self.assertRaises(ValueError):
                snapshot.restore(HISTORICAL, self.backup, target)
        link = self.root/"alias"
        link.symlink_to(self.restored, target_is_directory=True)
        with self.assertRaises(OSError):
            snapshot.restore(HISTORICAL, self.backup, link/"nested")
        self.assertFalse((self.restored/"nested").exists())
        self.assertEqual(snapshot.verify(HISTORICAL, self.backup), saved)

    def test_io_failure_does_not_publish_or_damage_a_backup(self):
        saved = snapshot.freeze(HISTORICAL, self.backup)
        with patch.object(snapshot.os, "fsync", side_effect=[None, OSError("disk full")]):
            with self.assertRaises(OSError):
                snapshot.restore(HISTORICAL, self.backup, self.restored)
        self.assertFalse(self.restored.exists())
        self.assertEqual(snapshot.restore(HISTORICAL, self.backup, self.restored), saved)

    def test_partial_copy_and_corrupted_write_fail_second_verification(self):
        saved = snapshot.freeze(HISTORICAL, self.backup)
        write = snapshot._write

        def damage(folder, name, raw, cleanup):
            write(folder, name, raw + b" " if name == "atlas.py" else raw, cleanup)

        with patch.object(snapshot, "_write", side_effect=damage):
            with self.assertRaises(ValueError):
                snapshot.restore(HISTORICAL, self.backup, self.restored)
        self.assertFalse(self.restored.exists())
        self.assertEqual(snapshot.verify(HISTORICAL, self.backup), saved)

    def test_cli_emits_only_the_same_version_metadata(self):
        saved = []
        for cmd, paths in (("freeze", [self.backup]), ("verify", [self.backup]),
                           ("restore", [self.backup, self.restored])):
            stream = StringIO()
            with patch.object(sys, "argv", ["snapshot", cmd, HISTORICAL, *map(str, paths)]), redirect_stdout(stream):
                snapshot.main()
            self.assertNotIn(str(self.root), stream.getvalue())
            saved.append(json.loads(stream.getvalue()))
        self.assertEqual(saved, [snapshot.verify(HISTORICAL, self.restored)]*3)
