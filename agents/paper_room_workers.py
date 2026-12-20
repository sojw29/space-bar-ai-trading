"""Optional local prediction workers. One process per trader per verified input batch."""
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, fields, replace
import json
from pathlib import Path
import subprocess
import sys
from types import MappingProxyType

from agents.paper_room_advisors import Advisor, FEATURES, HISTORY
from agents.paper_room_daily import DAY_MS, DailyModels
from agents.paper_room_minutes import verify_prediction


TIMEOUT_SECONDS = 5
_ROOT = Path(__file__).resolve().parents[1]
_START = ("import sys; sys.path.insert(0,sys.argv[1]); "
          "from agents.paper_room_workers import _worker; _worker()")


def _encode(data):
    return json.dumps(data,allow_nan=False,separators=(",",":")).encode()


def _worker():
    """Only this trader's coefficients and scalar OHLCV inputs cross stdin."""
    payload = json.load(sys.stdin.buffer)
    models = [Advisor(**model) for model in payload["models"]]
    rows = tuple(MappingProxyType(bar) for bar in payload["bars"])
    result = []
    for i in range(HISTORY-1,len(rows)):
        stamp = rows[i]["timestamp_ms"]
        day = (stamp-models[0].trained_through_ms-1)//DAY_MS if payload["daily"] else 0
        if not 0 <= day < len(models):
            raise ValueError("OUTSIDE_DAILY_PANEL")
        vote = models[day].predict(rows[i-HISTORY+1:i+1])
        result.append((stamp,vote))
    sys.stdout.buffer.write(_encode(result))


@dataclass(frozen=True)
class _WorkerPrediction(Advisor):
    predictions: dict
    failure: str | None
    invalid_signal_ms: int | None

    def predict(self, window):
        if self.failure:
            raise ValueError("TRADER_UNAVAILABLE")
        return self.predictions[window[-1]["timestamp_ms"]]


def _run(models, bars, daily):
    # Do not inherit environment secrets, HTTP connections or SQLite file
    # descriptors. No command argument, database or path comes from a vote.
    coefficients = [{f.name:getattr(model,f.name) for f in fields(Advisor)} for model in models]
    data = {"models":coefficients,"bars":bars,"daily":daily}
    try:
        child = subprocess.run([sys.executable,"-I","-B","-S","-c",_START,str(_ROOT)],
                               input=_encode(data),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                               env={},close_fds=True,timeout=TIMEOUT_SECONDS,check=True)
    except subprocess.TimeoutExpired:
        return {}, "TIMEOUT", None
    except (OSError,subprocess.CalledProcessError):
        return {}, "UNAVAILABLE", None
    invalid_signal = None
    try:
        from agents.paper_room_poll_health import _unique_object
        predictions = {}
        replies = json.loads(child.stdout.decode("utf-8"),object_pairs_hook=_unique_object)
        if not isinstance(replies,list) or len(replies)!=len(bars)-HISTORY+1:
            raise ValueError("INVALID_TRADER_BATCH")
        # Match the latest strictly earlier fit by cutoff, independently of
        # the child's day arithmetic. Check even unrecorded and backfilled
        # slots before making any part of this worker's response available.
        cutoffs = [model.trained_through_ms for model in models]
        rows = tuple(MappingProxyType(bar) for bar in bars)
        extract = FEATURES[models[0].name]
        for i,reply in enumerate(replies,HISTORY-1):
            # Attribute a fault only to the expected position in the audited
            # series. Never display an identifier supplied by a failed child.
            invalid_signal = rows[i]["timestamp_ms"]
            stamp,vote = reply
            if type(stamp) is not int or stamp != invalid_signal or vote["agent"] != models[0].name:
                raise ValueError("TRADER_REPLY_MISMATCH")
            if vote["features"] is not None:
                if not isinstance(vote["features"],list):
                    raise ValueError("INVALID_TRADER_FEATURES")
                vote["features"] = tuple(vote["features"])
            fit = bisect_left(cutoffs,stamp)-1
            if fit<0 or (daily and stamp-cutoffs[fit]>DAY_MS):
                raise ValueError("INVALID_TRADER_CUTOFF")
            verify_prediction(vote,extract(rows[i-HISTORY+1:i+1]),models[fit])
            predictions[stamp] = vote
        return predictions,None,None
    except (ValueError,TypeError,KeyError,RecursionError,ArithmeticError):
        return {}, "INVALID", invalid_signal


def isolated(advisory, history):
    """Return a request-local panel. Recheck every worker ballot in the parent."""
    daily = isinstance(advisory,DailyModels)
    bound = advisory.bind(history) if daily else advisory
    panels = bound.panels if daily else (bound.panel,)
    if any(tuple(m.name for m in panel.models) != tuple(FEATURES) for panel in panels):
        raise ValueError("INCOMPLETE_PANEL")
    if any(type(model) is not Advisor for panel in panels for model in panel.models):
        raise ValueError("UNSUPPORTED_TRADER_MODEL")
    fields = ("timestamp_ms","open","high","low","close","volume")
    bars = [{key:row[key] for key in fields} for row in history]
    if not daily:
        expiry = advisory.tail[-1]["timestamp_ms"] + DAY_MS
        bars = [row for row in bars if row["timestamp_ms"] <= expiry]
    try:
        with ThreadPoolExecutor(max_workers=len(FEATURES)) as pool:
            jobs = [pool.submit(_run,[p.models[i] for p in panels],bars,daily)
                    for i in range(len(FEATURES))]
            batches = [job.result() for job in jobs]
    except RuntimeError:
        raise ValueError("TRADER_WORKERS_UNAVAILABLE") from None
    ready = []
    for panel in panels:
        traders = tuple(_WorkerPrediction(**vars(model),predictions=results,failure=failure,
                                          invalid_signal_ms=invalid)
                        for model,(results,failure,invalid) in zip(panel.models,batches,strict=True))
        ready.append(replace(panel,models=traders))
    if daily:
        return replace(bound,panels=tuple(ready))
    return replace(bound,panel=ready[0])
