"""Rebuild independent daily fits for the read-only monitor on up to two CPUs."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import subprocess
import sys
from threading import Lock
import zlib

from agents.historical_ohlcv_quality_v244 import MAX_BARS
from agents.paper_room_advisors import (Advisor, CLASSES, EXIT_OFFSET, FEATURES, HISTORY,
                                      Panel, TRAIN_BARS, label, train)
from agents.paper_room_daily import DAY_BARS, DailyModels, _fit_window, _frequency

_START = ("import sys; sys.path.insert(0,sys.argv[1]); "
          "from agents.paper_room_refits import _worker; _worker()")
_ROOT = Path(__file__).resolve().parents[1]
# Each venue can start a fit on the first signal and every DAY_BARS
# thereafter. A paired refresh must retain both complete sets. Continue
# to key by every input byte so an overlap or correction cannot alias.
_CACHE_LIMIT = 2 * (1 + (MAX_BARS - 1) // DAY_BARS)
_CACHE = OrderedDict()
_LOCK = Lock()


def _worker():
    # Each line is one complete seven-day window. No database, journal,
    # session identifiers, environment secrets or serialized Python objects.
    for line in zlib.decompress(sys.stdin.buffer.read()).splitlines():
        panel = train(json.loads(line))
        print(json.dumps(asdict(panel),allow_nan=False))


def _unpack(encoded, response):
    rows = json.loads(encoded)
    digest = sha256(encoded.encode()).hexdigest()
    if set(response) != {"training_sha256","models"} or response["training_sha256"] != digest:
        raise ValueError("WRONG_TRAINING_WINDOW")
    models = []
    for name, data in zip(FEATURES,response["models"],strict=True):
        count, weights = data["observations"],data["weights"]
        # A correctly shaped empty response cannot turn trained traders
        # into silent abstentions, or hide missing features.
        labels = [label(rows,i) for i in range(HISTORY-1,TRAIN_BARS-EXIT_OFFSET)
                  if FEATURES[name](rows[i-HISTORY+1:i+1]) is not None]
        size = len(CLASSES) if len(labels)>=500 and len(set(labels))>=2 else 0
        if (set(data)!={"name","trained_through_ms","observations","weights"}
                or data["name"] != name or type(data["trained_through_ms"]) is not int
                or data["trained_through_ms"] != rows[-1]["timestamp_ms"]
                or type(count) is not int or count != len(labels)
                or not isinstance(weights,list) or len(weights)!=size
                or any(not isinstance(w,list) or len(w)!=4 or
                       any(type(x) is not float or not isfinite(x) for x in w) for w in weights)):
            raise ValueError("INVALID_FITTED_MODEL")
        models.append(Advisor(name,tuple(map(tuple,weights)),count,rows[-1]["timestamp_ms"]))
    return Panel(tuple(models),digest),_frequency(rows)


def _batch(windows):
    from agents.paper_room_poll_health import _unique_object
    # Adjacent fits share most candles. Keep pipe traffic small while
    # the main thread is fitting its own windows.
    payload = zlib.compress("\n".join(windows).encode(),level=1)
    child = subprocess.run([sys.executable,"-I","-B","-S","-c",_START,str(_ROOT)],
                           input=payload,stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL,env={},close_fds=True,timeout=25,check=True)
    return {key:_unpack(key,json.loads(line.decode("utf-8"),object_pairs_hook=_unique_object))
            for key,line in zip(windows,child.stdout.splitlines(),strict=True)}


def _train_missing(windows):
    if len(windows)<4:
        return {key:_fit_window(key) for key in windows}
    # Alternate days so a run of single-class windows is shared too.
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            pending = pool.submit(_batch,windows[1::2])
        except RuntimeError:
            return {key:_fit_window(key) for key in windows}
        local = {key:_fit_window(key) for key in windows[::2]}
        try:
            return local | pending.result()
        except (OSError,subprocess.SubprocessError,RuntimeError,ValueError,TypeError,KeyError,OverflowError):
            # Discard the entire helper response. The ordinary trainer still
            # has to succeed, and the journal still verifies every prediction.
            return local | {key:_fit_window(key) for key in windows[1::2]}


class MonitorDaily(DailyModels):
    def _fits(self, windows):
        # Cache immutable fits only. Keep worker results out of the recorder's
        # in-process cache. Never hold the lock while fitting or doing I/O.
        with _LOCK:
            found = {key:_CACHE[key] for key in windows if key in _CACHE}
        found.update(_train_missing([key for key in windows if key not in found]))
        with _LOCK:
            for key in windows:
                _CACHE[key] = found[key]
                _CACHE.move_to_end(key)
            while len(_CACHE)>_CACHE_LIMIT:
                _CACHE.popitem(last=False)
        return [found[key] for key in windows]
