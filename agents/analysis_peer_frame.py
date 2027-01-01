"""Bounded meeting-only evidence outside the registered BTC strategy modules."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

from agents.analysis_research_roles import ROLES, ResearchAgent
from agents.analysis_team_activity import record_work
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents import analysis_team as team


def _unchanged(peer, old):
    if not old:
        return True
    previous = {r["timestamp_ms"]: r for r in old["bars"]}
    return all(previous.get(b["timestamp_ms"], b) == b for b in peer["bars"])


def _coverage(report, close):
    """Admit a new feed batch only for the chart it explicitly names.

    Legacy reports can omit the header or individual fields. A malformed
    shared clock or collection flag is not an omission. A true flag describes
    the batch, so a ready sibling can still be used while another feed waits.
    Stored rounds replay their frozen inputs without consulting this header.
    """
    header = report.get("source_coverage", {})
    if (type(header) is not dict or type(header.get("collecting", False)) is not bool
            or type(header.get("close_ms", close)) is not int or header.get("close_ms", close) != close):
        return None
    return header


_HUNTER_RANKING = "DECIMAL_CLOSE_V1"


def _ranked_compute(frozen, compute):
    """The frame identity binds the ranking rule, never a prior opinion."""
    if "universe" not in frozen["inputs"] or frozen.get("hunter_ranking") == _HUNTER_RANKING:
        return compute
    if "hunter_ranking" in frozen:
        raise ValueError("RESEARCH_REPLAY_MISMATCH")

    # Only pre-versioned snapshots used binary ratios. Pass that option
    # through the same JSON boundary for both in-process and isolated replay.
    def legacy(obs):
        return compute(dict(obs, legacy_ranking=True) if obs["agent"] == "HUNTER" else obs)
    return legacy


def _reproduces(name, frozen, row):
    """Match the actual specialist calculation, including its quoted evidence."""
    agent = ResearchAgent(name)
    replay = agent.analyze(agent.observe(frozen), _ranked_compute(frozen, calculate))
    return replay["verifiable"] and replay["opinion_id"] == row["opinion_id"]


def reproduces_flow(frozen, row):
    return _reproduces("FLOW", frozen, row)


def _proves_trades(frozen, rows):
    """parse() has bound both input IDs to this exact page and saved cutoff."""
    flow = rows["FLOW"]
    if flow["status"] != "ERROR":
        # Never substitute another opinion for a missing or mismatched result.
        return "prints" in flow["metrics"] and reproduces_flow(frozen, flow)
    # Only a standard worker failure permits the independent size analysis.
    # A partial result relabelled as an error must not bypass FLOW's replay.
    failure = team.unavailable(flow["missing"][0], error=True)
    if any(flow[key] != value for key, value in failure.items()):
        return False
    whale = rows["WHALE"]
    return "prints" in whale["metrics"] and _reproduces("WHALE", frozen, whale)


def _saved_trades(report, frozen, events):
    """An empty later page may have rolled past the close. Reuse one proven
    page from this owner's verified prefix, never a different candle or ledger.
    """
    from agents.analysis_audit_score import parse
    from agents.analysis_sources import accepted, chart_conflict
    from agents.analysis_team_controls import _check_book

    close, asof = frozen["close_ms"], frozen["asof_ms"]
    coverage = report.get("source_coverage")
    if (type(coverage) is not dict or coverage.get("trades") != "EMPTY"
            or type(coverage.get("close_ms")) is not int or coverage["close_ms"] != close
            or coverage.get("collecting") is not False or "trades_origin" in coverage
            or "ledger" not in frozen["inputs"]
            or chart_conflict(report.get("observations"))):
        return None
    try:
        if ("bybit" in report.get("market_waits", {})
                or any(key in report.get(state, ()) for state in ("pending", "failed", "refresh_deferred")
                       for key in ("market", "bybit"))):
            return None
        # team.frame retains the ledger only for a CURRENT, explicitly
        # MATCHED observer with a checked time and price at this close.
        for i in range(len(events)-1, -1, -1):
            event = events[i]
            if event.get("kind") not in ("RESEARCH", "REVISE"):
                continue
            old = event["data"]["frame"]
            inputs = old["inputs"]
            if old["close_ms"] != close or "trades" not in inputs:
                continue
            # Do not look past an invalid receipt to find a preferable sample.
            meta, bars, rows, _, _ = parse(event, dict(enumerate(events, 1)))
            receipt = inputs["trades"]
            if (meta["status"] != "ELIGIBLE" or meta["source"] != "BYBIT" or meta["seq"] != i+1
                    or meta["published_ms"] > asof or event["data"]["agent"] != "ALL"
                    or not _unchanged(frozen["inputs"], inputs)
                    or "min_price" not in receipt
                    or not accepted("trades", receipt, close, old["asof_ms"], bars[-1])
                    or not accepted("trades", receipt, close, asof, frozen["inputs"]["bars"][-1])
                    or not _proves_trades(old, rows)):
                return None
            _check_book(inputs["ledger"])
            _check_book(frozen["inputs"]["ledger"])
            return deepcopy(receipt)
    except (ValueError, TypeError, LookupError, AttributeError, ArithmeticError, OSError):
        return None
    return None


def prior_perp(frozen, events):
    """Recheck one adjacent observation in this owner's authenticated journal.

    Only a stored public receipt and its provenance cross into the next round.
    Never follow a chain of prior comparisons, use a current peer's opinion or
    reach past a damaged candidate to cherry-pick a different change.
    """
    from agents.analysis_audit_score import _round
    from agents import analysis_perp

    close = frozen["close_ms"]
    for index in range(len(events)-1, -1, -1):
        event = events[index]
        if (event.get("kind") not in ("RESEARCH", "REVISE")
                or type(event.get("created_ms")) is not int or event["created_ms"] >= close):
            continue
        try:
            data = event["data"]
            prior = data["frame"]
            if prior["close_ms"] != close - INTERVAL_MS or "perp" not in prior["inputs"]:
                continue
            item = dict(previous_seq=event["seq"], close_ms=prior["close_ms"], asof_ms=prior["asof_ms"],
                        created_ms=event["created_ms"], receipt=prior["inputs"]["perp"])
            if (event["seq"] != index+1 or data["source"] != "BYBIT"
                    or not analysis_perp.valid_previous(item, close)
                    or not _unchanged(frozen["inputs"], prior["inputs"])):
                return None
            _, rows = _round(data, team._ms(data["asof"]), "CURRENT")
            flow = rows["FLOW"]
            if not flow["verifiable"] or "perp" not in flow["metrics"]:
                return None
            if not reproduces_flow(prior, flow):
                return None
            return deepcopy(item)
        except (ValueError, TypeError, LookupError, AttributeError, ArithmeticError, OSError):
            return None
    return None


def frame(report, *, events=(), policy=None):
    """Extend just this research snapshot before any opinions have been read.

    Drop individual sources on receipt, schema, clock or overlap mismatch.
    An absent supplement must reproduce the existing BTC-only snapshot exactly.
    """
    from agents.analysis_sources import accepted, chart_conflict, checked_peers, ledger_report

    frozen = team.frame(ledger_report(report), events=events, policy=policy)
    peers = report.get("peers")
    sources = report.get("sources")
    if frozen["status"] != "CURRENT":
        return frozen
    # Isolated analysts import calculate() from this module. Keep the
    # collection stack on the server side of the JSON boundary.
    from agents import analysis_research_news
    from agents.analysis_peer_receipt import valid

    analysis_research_news.attach(frozen, report)
    if events:
        from agents.analysis_review_memory import attach
        attach(frozen, events)
        retained = {r["seq"]: r for r in frozen["inputs"].get("memory", ())
                    if r["kind"] == "SUBMIT" and r["decision"] == "LONG"}
        if retained:
            from agents.analysis_entry_memory import flat_before_cost
            from agents.analysis_trade_review import entry_receipts
            for seq, order in entry_receipts(events, min(frozen["close_ms"], frozen["asof_ms"])).items():
                if seq in retained:
                    row = retained[seq]
                    row["entry_order"] = order
                    # Mark only newly frozen inputs. Never rewrite a previous
                    # opinion or round a monetary value in the private journal.
                    if "outcome" in row and flat_before_cost(row["outcome"]):
                        row["flat_before_cost"] = True
    peers = checked_peers(peers, report.get("observations", {}))
    close, asof = frozen["close_ms"], frozen["asof_ms"]
    previous = {}
    # A fresh collector after restart cannot detect a prior amendment on
    # its own. Check each participant's earlier windows in this journal.
    for event in reversed(events):
        if (event.get("kind") not in ("RESEARCH", "REVISE")
                or type(event.get("created_ms")) is not int or event["created_ms"] > asof):
            continue
        old = event["data"]["frame"]
        if (type(old.get("close_ms")) is not int or type(old.get("asof_ms")) is not int
                or not close - 21*INTERVAL_MS < old["close_ms"] <= close or old["asof_ms"] > asof):
            continue
        inputs = old["inputs"]
        if ("bars" in inputs and old.get("source") == "BYBIT" and peers
                and not _unchanged(dict(bars=frozen["inputs"]["bars"][-21:]), inputs)):
            peers = {}
        if old["close_ms"] == close and "trades" in inputs:
            previous.setdefault("trades", inputs["trades"])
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
    if "universe" in frozen["inputs"]:
        from agents.analysis_correlations import paired
        frozen["hunter_ranking"] = _HUNTER_RANKING
        frozen["inputs"]["paired"] = paired(frozen["inputs"]["universe"], close, asof)
    flow = peers.get("flow")
    if valid(flow, "OKX", "BTCUSDT", close, asof) and _unchanged(flow, previous.get("OKX")):
        frozen["inputs"]["flow"] = deepcopy(flow)
    coverage = _coverage(report, close)
    if type(sources) is dict and coverage is not None:
        if coverage.get("macro") == "INVALID" and "macro" not in sources:
            # Bind the date-only diagnostic to NOVA's original observation.
            # Never treat it as a usable rate pair, or search older meetings.
            from agents.analysis_rates import valid_gap
            gap = coverage.get("rate_gap")
            if "close_ms" in coverage and valid_gap(gap, close, asof):
                frozen["inputs"]["macro"] = deepcopy(gap)
        if coverage.get("trades") == "EMPTY" and "trades" not in sources:
            # A proven same-close receipt still outranks an empty subsequent
            # page. Never treat a diagnostic as a sample in a later round.
            from agents.analysis_prints import valid_gap
            if "trade_gap" not in coverage or valid_gap(coverage["trade_gap"], close, asof):
                saved = _saved_trades(report, frozen, events) if "trades" in previous else None
                if saved is not None:
                    frozen["inputs"]["trades"] = saved
                elif ("trade_gap" in coverage and "close_ms" in coverage and "trades_origin" not in coverage
                      and not chart_conflict(report.get("observations", {}))):
                    frozen["inputs"]["trade_gap"] = deepcopy(coverage["trade_gap"])
        for key in ("macro", "treasury", "cpi", "empsit", "fx", "ecb_policy", "broad_dollar", "onchain", "trades", "depth", "perp"):
            # Explicit failures override even a well-formed cached receipt.
            # Require explicit, slot-bound READY markers on newer feeds.
            if (coverage.get(key, "READY") != "READY" or key == "macro" and "rate_gap" in coverage
                    or key == "trades" and "trade_gap" in coverage):
                continue
            if key in ("treasury", "cpi", "empsit", "fx", "ecb_policy", "broad_dollar", "onchain") and (key not in coverage or "close_ms" not in coverage):
                continue
            if key in ("trades", "depth", "perp") and chart_conflict(report.get("observations", {})):
                continue
            if not accepted(key, sources.get(key), close, asof, frozen["inputs"]["bars"][-1]):
                continue
            # Validate the incoming page's provenance before preferring the
            # first same-close sample. Never splice two pages together.
            if key == "trades" and "trades_origin" in coverage and (
                    coverage["trades_origin"] != "PRE_CLOSE" or "confirm_received_ms" not in sources[key]):
                continue
            row = previous.get(key, sources[key])
            if accepted(key, row, close, asof, frozen["inputs"]["bars"][-1]):
                frozen["inputs"][key] = deepcopy(row)
    if "perp" in frozen["inputs"]:
        prior = prior_perp(frozen, events)
        if prior is not None:
            frozen["inputs"]["oi_change"] = prior
    frozen["id"] = team.identity({k: v for k, v in frozen.items() if k != "id"})
    return frozen


def calculate(obs):
    if obs["inputs"].keys() & {"flow", "universe"}:
        from agents.analysis_peer_signals import calculate as supplemental
        base = supplemental(obs)
    else:
        base = team.calculate(obs)
    if "paired" in obs["inputs"]:
        from agents.analysis_correlations import calculate as correlations
        return correlations(obs, base)
    if "macro" in obs["inputs"]:
        from agents import analysis_rates
        base = analysis_rates.calculate(obs, base)
    if "rss" in obs["inputs"]:
        from agents.analysis_research_news import calculate as news
        base = news(obs, base)
    if "macro" in obs["inputs"]:
        base = analysis_rates.annotate_gap(obs, base)
    if "broad_dollar" in obs["inputs"]:
        from agents.analysis_dollar_evidence import calculate as broad_dollar
        base = broad_dollar(obs, base)
    if "ecb_policy" in obs["inputs"]:
        from agents.analysis_policy_evidence import calculate as policy_rates
        base = policy_rates(obs, base)
    if "fx" in obs["inputs"]:
        from agents.analysis_fx_evidence import calculate as cross_rate
        base = cross_rate(obs, base)
    if obs["inputs"].keys() & {"cpi", "empsit"}:
        from agents.analysis_bls_evidence import calculate as releases
        base = releases(obs, base)
    if "treasury" in obs["inputs"]:
        from agents.analysis_yield_curve import calculate as yield_curve
        return yield_curve(obs, base)
    if "trades" in obs["inputs"] or "trade_gap" in obs["inputs"]:
        from agents.analysis_prints import calculate as prints
        base = prints(obs, base)
    if "onchain" in obs["inputs"]:
        from agents.analysis_chain_evidence import calculate as blocks
        base = blocks(obs, base)
    if "depth" in obs["inputs"]:
        from agents.analysis_depth import calculate as depth
        base = depth(obs, base)
    if "perp" in obs["inputs"]:
        from agents.analysis_perp import calculate as perp
        return perp(obs, base)
    return base


def _worker(obs):
    if not obs["inputs"].keys() & {"flow", "universe", "macro", "trades", "trade_gap", "depth", "perp", "rss", "paired", "treasury", "cpi", "empsit", "fx", "ecb_policy", "broad_dollar", "onchain"}:
        return team.isolated(obs)
    # Pinned trials retain their own unmodified worker and calculation.
    # Only the allowlisted specialists can receive these projections.
    start = ("import json,sys;sys.path.insert(0,sys.argv[1]);"
             "from agents.analysis_peer_frame import calculate,team;"
             "sys.stdout.buffer.write(team.canonical(calculate(json.load(sys.stdin.buffer))).encode())")
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", start, str(Path(__file__).resolve().parents[1])],
        input=team.canonical(obs).encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={}, close_fds=True, timeout=5, check=True)
    return json.loads(result.stdout)


def first_round(frozen, compute=_worker, names=None):
    return record_work(frozen, _ranked_compute(frozen, compute), names, _dispatch)


def _dispatch(frozen, compute, names):
    if not frozen["inputs"].keys() & {"trades", "trade_gap", "depth", "perp", "rss", "paired", "treasury", "cpi", "empsit", "fx", "ecb_policy", "broad_dollar", "onchain"}:
        return team.first_round(frozen, compute, names)
    # The registered runner cannot authorize new sources. Keep its pinned
    # permissions and execution model, extending only the research projection.
    names = tuple(ROLES if names is None else names)
    if not names or len(set(names)) != len(names) or not set(names) <= ROLES.keys():
        raise ValueError("INVALID_ROSTER")
    agents = [ResearchAgent(k) for k in names]
    work = [(agent, agent.observe(frozen)) for agent in agents]
    jobs = []
    with ThreadPoolExecutor(max_workers=min(4, len(work))) as pool:
        for agent, data in work:
            try:
                jobs.append(pool.submit(agent.analyze, data, compute))
            except (RuntimeError, OSError):
                jobs.append(None)
        return [job.result() if job else agent.analyze(data, lambda _: team.unavailable("WORKER_START", error=True))
                for job, (agent, data) in zip(jobs, work)]
