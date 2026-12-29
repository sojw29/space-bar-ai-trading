"""Bounded meeting-only evidence outside the registered BTC strategy modules."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

from agents.analysis_peers import valid
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents import analysis_team as team


def _unchanged(peer, old):
    if not old:
        return True
    previous = {r["timestamp_ms"]: r for r in old["bars"]}
    return all(previous.get(b["timestamp_ms"], b) == b for b in peer["bars"])


def frame(report, *, events=(), policy=None):
    """Extend just this research snapshot before any opinions have been read.

    Drop individual sources on receipt, schema, clock or overlap mismatch.
    An absent supplement must reproduce the existing BTC-only snapshot exactly.
    """
    frozen = team.frame(report, events=events, policy=policy)
    peers = report.get("peers")
    if frozen["status"] != "CURRENT" or type(peers) is not dict:
        return frozen
    close, asof = frozen["close_ms"], frozen["asof_ms"]
    previous = {}
    # A fresh collector after restart cannot detect a prior amendment on
    # its own. Check each participant's earlier windows in this journal.
    for event in reversed(events):
        if (event.get("kind") not in ("RESEARCH", "REVISE")
                or type(event.get("created_ms")) is not int or event["created_ms"] > asof):
            continue
        old = event["data"]["frame"]
        if not close - 21*INTERVAL_MS < old["close_ms"] <= close or old["asof_ms"] > asof:
            continue
        inputs = old["inputs"]
        if "flow" in inputs:
            previous.setdefault("OKX", inputs["flow"])
        for symbol, item in inputs.get("universe", {}).items():
            previous.setdefault(symbol, item)
    universe = peers.get("universe")
    if type(universe) is dict:
        for symbol in ("ETHUSDT", "SOLUSDT"):
            row = universe.get(symbol)
            if valid(row, "BYBIT", symbol, close, asof) and _unchanged(row, previous.get(symbol)):
                frozen["inputs"].setdefault("universe", {})[symbol] = deepcopy(row)
    flow = peers.get("flow")
    if valid(flow, "OKX", "BTCUSDT", close, asof) and _unchanged(flow, previous.get("OKX")):
        frozen["inputs"]["flow"] = deepcopy(flow)
    frozen["id"] = team.identity({k: v for k, v in frozen.items() if k != "id"})
    return frozen


def calculate(obs):
    if obs["inputs"].keys() & {"flow", "universe"}:
        from agents.analysis_peer_signals import calculate as supplemental
        return supplemental(obs)
    return team.calculate(obs)


def _worker(obs):
    if not obs["inputs"].keys() & {"flow", "universe"}:
        return team.isolated(obs)
    # Pinned trials retain their own unmodified worker and calculation.
    # Only the two allowlisted specialists can receive these projections.
    start = ("import json,sys;sys.path.insert(0,sys.argv[1]);"
             "from agents.analysis_peer_frame import calculate,team;"
             "sys.stdout.buffer.write(team.canonical(calculate(json.load(sys.stdin.buffer))).encode())")
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", start, str(Path(__file__).resolve().parents[1])],
        input=team.canonical(obs).encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={}, close_fds=True, timeout=5, check=True)
    return json.loads(result.stdout)


def first_round(frozen, compute=_worker, names=None):
    return team.first_round(frozen, compute, names)
