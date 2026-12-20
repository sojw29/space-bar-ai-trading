"""Overlap two independent large book audits in the local monitor."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

from agents.paper_room_audit import audit, watch_inputs
from agents.paper_room_checkpoint import SessionPrefix, encode_reference_checkpoint
from agents.paper_room_outbox import MAX_LINE

_ROOT = Path(__file__).resolve().parents[1]
_START = ("import sys; sys.path.insert(0,sys.argv[1]); "
          "from agents.paper_room_peer_read import _worker; _worker()")
_MIN_LOG = 4 * 1024 * 1024


def _worker():
    # Only local paths arrive on stdin. No journal, models or server token.
    book, log = json.load(sys.stdin.buffer)
    news = {}
    prefix = SessionPrefix({})
    with watch_inputs(book,log) as check:
        report = audit(book,poll_log=log,with_evidence=True,prefix=prefix,news_window=news)
        check()
    bars,steps,receipts = report["_evidence"]
    # Keep every verified step for the parent's independent vote replay.
    # Only the overlap window needs headline identity and title fingerprints.
    samples = [[stamp,list(healthy),[[source,uid,digest.hex(),(source,uid) in btc]
                  for (source,uid),digest in titles.items()]]
               for stamp,(healthy,titles,btc) in news.items()]
    result = [encode_reference_checkpoint(prefix.checkpoint()),report["source"],
              report["poll_health"],bars,steps,
              [[i,t.isoformat(),d] for i,(t,d) in receipts.items()],
              [[t.isoformat(),ok] for t,ok in report["_poll_timeline"]],samples]
    sys.stdout.buffer.write(json.dumps(result,allow_nan=False,separators=(",",":")).encode())


def _read(reference):
    child = subprocess.run([sys.executable,"-I","-B","-S","-c",_START,str(_ROOT)],
                           input=json.dumps([str(p) for p in reference]).encode(),
                           stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                           env={},close_fds=True,timeout=25,check=True)
    pin,source,health,bars,steps,rows,timeline,samples = json.loads(child.stdout)
    news = {}
    for stamp,healthy,items in samples:
        titles = {(key,uid):bytes.fromhex(digest) for key,uid,digest,_ in items}
        btc = frozenset((key,uid) for key,uid,_,mentioned in items if mentioned)
        news[stamp] = frozenset(healthy),titles,btc
    receipts = {i:(datetime.fromisoformat(t),d) for i,t,d in rows}
    report = {"source":source,"poll_health":health,"_evidence":(bars,steps,receipts),
              "_poll_timeline":[(datetime.fromisoformat(t),ok) for t,ok in timeline]}
    return pin,report,news


def start_peer_read(reads, primary_log, reference):
    """Hold a parent watch from before launch through the last comparison."""
    try:
        if min(Path(p).stat().st_size for p in (primary_log,reference[1])) < _MIN_LOG:
            return None
        check = reads.enter_context(watch_inputs(*reference))
        pool = reads.enter_context(ThreadPoolExecutor(max_workers=1))
        return pool.submit(_read,reference),check
    except (OSError,RuntimeError,ValueError,TypeError,IndexError,sqlite3.Error):
        return None


def finish_peer_read(job, log, prefix):
    future,check = job
    try:
        pin,report,news = future.result()
    except (OSError,subprocess.SubprocessError,ValueError,TypeError,KeyError,RecursionError):
        # Launch, transport or audit failure. Fall back to a full local
        # audit only if the reference stayed stable since launch.
        check()
        return None
    check()
    # Bind the exact returned observation sequence and raw local poll lines
    # to the worker's complete audit and any earlier operator checkpoint.
    # The helper saw one read. A caller may reuse its prefix across retries,
    # so its cumulative streams cannot stand in for this read's digest.
    state = SessionPrefix({})
    def append(name, content):
        state.append(name,content)
        if prefix is not None:
            prefix.append(name,content)

    for _,digest in report["_evidence"][2].values():
        append("observations",digest.encode("ascii"))
    with Path(log).open("rb") as stream:
        for _ in report["_poll_timeline"]:
            line = stream.readline(MAX_LINE+1)
            if not line.endswith(b"\n") or len(line)>MAX_LINE:
                raise ValueError("REFERENCE_LOG_CHANGED")
            append("polls",line)
        if stream.read(1):
            raise ValueError("REFERENCE_LOG_CHANGED")
    if encode_reference_checkpoint(state.checkpoint())!=pin:
        raise ValueError("REFERENCE_PREFIX_CHANGED")
    check()
    return report,news
