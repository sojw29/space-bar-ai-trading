"""Local, offline backup and restore for a stopped paper_room_start directory."""
import argparse
from contextlib import ExitStack, closing
import csv
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile

from agents.paper_room_audit import watch_inputs
from agents.paper_room_observer import encode, file_identity, utc_now, writer_lock
from agents.paper_room_outbox import prefix_digest
from agents.paper_room_reopen import reopen
from agents.paper_room_start import _sync

DATABASES = ("votes.sqlite","room.sqlite")
FILES = DATABASES+("checks.jsonl","polls.jsonl","training.csv","initial.json")


def _identities(paths):
    return {path:file_identity(path) for path in paths}


def _digest(folder, *, original=None):
    # Never open an untrusted archive with SQLite. Hash the six standalone
    # files, including boundaries and names, before any restore replay.
    if {p.name for p in folder.iterdir()}!=set(FILES):
        raise ValueError("UNEXPECTED_BACKUP_CONTENT")
    records = []
    for name in FILES:
        path = folder/name
        checksum = prefix_digest(path).hexdigest()
        if original is not None and name not in DATABASES:
            if checksum!=prefix_digest(original/name).hexdigest():
                raise ValueError("BACKUP_COPY_MISMATCH")
        records.append((name,file_identity(path)[2],checksum))
    return sha256(encode(["PAPER_BACKUP_1",records]).encode()).hexdigest()


def _copy_database(source, target):
    # Include any committed WAL frames. Refuse contention instead of
    # waiting indefinitely on an uncoordinated SQLite writer.
    def progress(status, remaining, total):
        if status not in (sqlite3.SQLITE_OK,sqlite3.SQLITE_DONE):
            raise sqlite3.OperationalError("BACKUP_BUSY")

    with closing(sqlite3.connect(source.as_uri()+"?mode=ro",uri=True,timeout=0)) as db, \
         closing(sqlite3.connect(target,timeout=0)) as out:
        # A read snapshot prevents repeated restarts of the online backup
        # if another process appends to the WAL. The outer guard still
        # rejects any commit that overlaps the multi-file operation.
        db.execute("BEGIN")
        db.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        db.backup(out,pages=256,progress=progress)
        if out.execute("PRAGMA journal_mode=DELETE").fetchone()!=("delete",):
            raise ValueError("NONPORTABLE_BACKUP")
        if out.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:
            raise ValueError("DAMAGED_BACKUP_DATABASE")


def _copy(source, folder, restoring):
    for name in FILES:
        path = folder/name
        path.touch(mode=0o600,exist_ok=False)
        if name in DATABASES and not restoring:
            _copy_database(source/name,path)
        else:
            with (source/name).open("rb") as src,path.open("wb") as out:
                shutil.copyfileobj(src,out,1024*1024)
        with path.open("rb") as stream:
            os.fsync(stream.fileno())
    _sync(folder)


def _review(root, initial, latest, at):
    result, = reopen(root,initial,latest=latest,clock=lambda:at)
    return result


def _transfer(source, destination, initial, latest, expected, clock):
    restoring = expected is not None
    root = Path(destination)
    parent = Path(source).resolve()
    folder = parent/("backup" if restoring else "room")
    retained = [Path(initial)] if latest is None else [Path(initial),Path(latest)]
    if (os.name!="posix" or folder.is_symlink() or root.resolve().is_relative_to(parent)
            or any(p.resolve().is_relative_to(parent) for p in retained)):
        raise ValueError("REQUIRE_SEPARATE_PATHS")
    before = _identities([folder/name for name in FILES]+retained)
    with ExitStack() as stack:
        guards = []
        if restoring:
            if _digest(folder)!=expected:
                raise ValueError("BACKUP_DIGEST_MISMATCH")
        else:
            for name in FILES:
                stack.enter_context(writer_lock(folder/name,os.O_RDONLY))
            for name in DATABASES:
                for suffix in ("-wal","-shm","-journal"):
                    sidecar = folder/(name+suffix)
                    if sidecar.exists() or sidecar.is_symlink():
                        file_identity(sidecar)
                guards.append(stack.enter_context(watch_inputs(folder/name)))
        at = clock()
        previous = None if restoring else _review(parent,initial,latest,at)
        # Reserve an unused name. Only a final atomic rename publishes
        # the room, and a failed or interrupted reservation is never reused.
        root.mkdir(mode=0o700)
        _sync(root.parent)
        with tempfile.TemporaryDirectory(dir=root) as temp:
            staged = Path(temp)/"room"
            staged.mkdir(mode=0o700)
            _copy(folder,staged,restoring)
            digest = _digest(staged,original=None if restoring else folder)
            if restoring and digest!=expected:
                raise ValueError("BACKUP_COPY_MISMATCH")
            review = _review(Path(temp),initial,latest,at)
            if previous is not None and previous!=review:
                raise ValueError("BACKUP_REPLAY_MISMATCH")
            if _digest(staged)!=digest:
                raise ValueError("BACKUP_STAGING_CHANGED")
            for guard in guards:
                guard()
            if _identities(before)!=before or (restoring and _digest(folder)!=expected):
                raise ValueError("BACKUP_INPUT_CHANGED")
            ready = root/("room" if restoring else "backup")
            if ready.exists() or ready.is_symlink():
                raise FileExistsError(ready)
            staged.rename(ready)
            _sync(root)
    return {"status":"RESTORED" if restoring else "BACKED_UP","backup_sha256":digest,
            "source":review["source"],"observations":review["observations"],
            "verified_cycle_results":review["verified_cycle_results"],
            "pending_poll_bytes":review["pending_poll_bytes"],
            "paper_only":True,"orders_enabled":False,"live_trading_approved":False,
            "strategy_approved":False,"unattended_approved":False}


def backup(source, destination, initial, *, latest=None, clock=utc_now):
    return _transfer(source,destination,initial,latest,None,clock)


def restore(source, destination, initial, *, expected, latest=None, clock=utc_now):
    if not isinstance(expected,str) or not re.fullmatch("[0-9a-f]{64}",expected):
        raise ValueError("INVALID_BACKUP_DIGEST")
    return _transfer(source,destination,initial,latest,expected,clock)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action",required=True)
    for name in ("backup","restore"):
        sub = actions.add_parser(name)
        sub.add_argument("source",type=Path)
        sub.add_argument("destination",type=Path)
        sub.add_argument("--initial",type=Path,required=True)
        retained = sub.add_mutually_exclusive_group(required=True)
        retained.add_argument("--first",action="store_true",help="Only the startup receipt is retained")
        retained.add_argument("--latest",type=Path,help="Latest retained continuation results")
        if name=="restore":
            sub.add_argument("--expect-sha256",required=True)
    args = parser.parse_args()
    try:
        paths = args.source,args.destination,args.initial
        if args.action=="backup":
            result = backup(*paths,latest=args.latest)
        else:
            result = restore(*paths,expected=args.expect_sha256,latest=args.latest)
    except (ValueError,KeyError,TypeError,RuntimeError,ArithmeticError,IndexError,
            AttributeError,sqlite3.Error,OSError,csv.Error):
        parser.exit(1,"Stopped. Check the destination, private handoff files and writer state.\n")
    print(encode(result))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
