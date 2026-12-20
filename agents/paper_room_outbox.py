"""One durable, unacknowledged poll, bound to an exact private log prefix."""
from contextlib import closing, contextmanager
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
import tempfile

MAX_LINE = 2 * 1024 * 1024


def pending(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pending_poll'").fetchone():
        return None
    rows = db.execute("SELECT id,offset_bytes,prior,line,complete FROM pending_poll LIMIT 2").fetchall()
    if not rows:
        return None
    if len(rows)!=1 or rows[0][0]!=1:
        raise ValueError("INVALID_PENDING_POLL")
    _, size, prior, line, complete = rows[0]
    if (type(size) is not int or size<=0 or not isinstance(line,bytes)
            or len(line)>MAX_LINE or not line.endswith(b"\n") or line.count(b"\n")!=1
            or not isinstance(prior,bytes) or len(prior)!=32
            or not isinstance(complete,bytes) or len(complete)!=32):
        raise ValueError("INVALID_PENDING_POLL")
    return size,prior,line,complete


def prefix_digest(path):
    digest = sha256()
    with Path(path).open("rb") as stream:
        while chunk := stream.read(1024*1024):
            digest.update(chunk)
    return digest


def require_complete(db,log):
    row = pending(db)
    if row:
        size, _, line, complete = row
        if (log is None or Path(log).stat().st_size != size+len(line)
                or prefix_digest(log).digest() != complete):
            raise ValueError("INCOMPLETE_POLL_LEDGER")


def stage(db, size, digest, line):
    if len(line)>MAX_LINE or line.count(b"\n")!=1 or not line.endswith(b"\n"):
        raise RuntimeError("INVALID_PENDING_LINE")
    final = digest.copy()
    final.update(line)
    db.execute("CREATE TABLE IF NOT EXISTS pending_poll (id INTEGER PRIMARY KEY CHECK(id=1), "
               "offset_bytes INTEGER NOT NULL, prior BLOB NOT NULL, line BLOB NOT NULL, complete BLOB NOT NULL)")
    db.execute("INSERT INTO pending_poll VALUES (1,?,?,?,?)",(size,digest.digest(),line,final.digest()))


def connect(book):
    return sqlite3.connect(Path(book).resolve().as_uri()+"?mode=rw",uri=True,timeout=5)


def verify_staged(book,size,digest,data):
    """Require the actual committed line, even for an injected collector."""
    final = digest.copy()
    final.update(data)
    with closing(connect(book)) as db:
        if pending(db) != (size,digest.digest(),data,final.digest()):
            raise RuntimeError("PENDING_POLL_MISMATCH")
    return final


def acknowledge(book,complete):
    with closing(connect(book)) as db, db:
        if db.execute("DELETE FROM pending_poll WHERE id=1 AND complete=?",(complete,)).rowcount != 1:
            raise RuntimeError("PENDING_POLL_CHANGED")


def append_synced(fd, data):
    if data and os.write(fd,data)!=len(data):
        raise OSError("INCOMPLETE_POLL_WRITE")
    os.fsync(fd)


@contextmanager
def recovery_candidate(book,log,*,directory=None):
    """Read a complete candidate without modifying or acknowledging the pending row."""
    from agents.paper_room_observer import file_identity

    with closing(sqlite3.connect(Path(book).resolve().as_uri()+"?mode=ro",uri=True)) as db:
        row = pending(db)
    if not row:
        yield log,None,None
        return
    size, prior, line, complete = row
    if not size <= file_identity(log)[2] <= size+len(line):
        raise ValueError("PENDING_LOG_SIZE_MISMATCH")
    # Build a separate candidate for full reconciliation before touching the log.
    with tempfile.TemporaryDirectory(dir=directory) as folder:
        candidate = Path(folder)/"polls.jsonl"
        digest = sha256()
        with log.open("rb") as source, candidate.open("xb") as output:
            remaining = size
            while remaining:
                chunk = source.read(min(remaining,1024*1024))
                if not chunk:
                    raise ValueError("INCOMPLETE_LOG_PREFIX")
                remaining -= len(chunk)
                digest.update(chunk)
                output.write(chunk)
            partial = source.read(len(line)+1)
            if digest.digest()!=prior or not line.startswith(partial):
                raise ValueError("PENDING_LOG_CONFLICT")
            output.write(line)
        yield candidate,line[len(partial):],complete


def restore_locked(book,log,fd,validate):
    """The resume and session writers hold both locks through acknowledgement."""
    from agents.paper_room_observer import file_identity

    expected = file_identity(book),file_identity(log)
    with recovery_candidate(book,log,directory=log.parent) as (candidate,tail,complete):
        if tail is None:
            return None
        validate(candidate)
        if (file_identity(book),file_identity(log))!=expected:
            raise RuntimeError("SESSION_FILE_CHANGED")
        append_synced(fd,tail)
        if prefix_digest(log).digest()!=complete:
            raise RuntimeError("PENDING_LOG_CONFLICT")
        acknowledge(book,complete)
        return len(tail)
