"""Evidence boundary and independent first opinions for the private research team."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
from math import isclose, isfinite
from pathlib import Path
import subprocess
import sys

from agents.analysis_risk_policy import validate_policy
from agents.analysis_team_roles import ROLES
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, validate_candles


def canonical(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def identity(value):
    return sha256(canonical(value).encode()).hexdigest()


def _ms(stamp):
    t = datetime.fromisoformat(stamp)
    if t.utcoffset() is None:
        raise ValueError("NAIVE_TIME")
    return int(t.timestamp() * 1000)


def _pick(row, *keys):
    return {key: row[key] for key in keys}


def _headlines(report, cutoff):
    feed = report.get("news")
    if not feed or report.get("news_health", {}).get("status") not in ("OK", "PARTIAL"):
        return []
    seen, rows = set(), []
    for item in feed["articles"][:12]:
        published = _ms(item["published_claim_utc"])
        received = _ms(item["observed_at_utc"])
        if (item["article_id"] not in seen and cutoff-86400000 <= published <= received <= cutoff
                and isinstance(item["title"], str) and len(item["title"]) <= 512):
            seen.add(item["article_id"])
            # No URLs, HTML, retrieved documents, or procedural instructions.
            rows.append(_pick(item, "source", "title", "article_id", "assets", "categories",
                              "published_claim_utc", "observed_at_utc"))
    return rows


def _paper(report, close, asof):
    view = report.get("observations", {}).get("bybit", {})
    if (view.get("status") != "CURRENT" or view.get("orders_enabled") is not False
            or view.get("paper_only") is not True or view.get("close_ms") != close
            or not close <= _ms(view["checked"]) <= asof
            or view.get("chart_check", {}).get("status") != "MATCHED"):
        return {}
    book = view["ledger"]
    if book["close"] != report["market"]["bars"][-1]["close"]:
        return {}
    # Do not pass a previous verdict, a pending signal, or any peer's opinion.
    ledger = _pick(book, "initial", "equity", "quantity", "close", "buys", "sells", "rejected")
    ledger["costs"] = _pick(book["costs"], "fees", "slippage", "spread", "total", "realized", "unrealized")
    ledger["closed"] = _pick(book["closed"]["totals"], "closed_trades", "net_pnl", "net_wins")
    risk = _pick(book["levels"], "daily_stopped", "drawdown_halted", "daily_floor",
                 "drawdown_floor", "day_pnl", "current_drawdown_pct")
    inputs = dict(ledger=ledger, risk=risk)
    f = view.get("forecasts", {})
    if (f.get("status") == "VERIFIED" and f.get("orders_enabled") is False
            and close <= _ms(f["checked"]) <= asof):
        inputs["outcomes"] = {k: _pick(v, "scored", "brier", "frequency_brier")
                              for k, v in f["agents"].items() if k in ("ATLAS", "ECHO", "ORBIT")}
    return inputs


_EXIT_REASONS = ("USER_EXIT", "STOP", "TAKE", "TIME_LIMIT", "DAILY_STOP", "DRAWDOWN_HALT",
                 "VOLATILITY_VETO", "OPPOSING_CONSENSUS")
_TRADE_FIELDS = {"submission", "signal_ms", "opened_ms", "closed_ms", "reason",
                 "gross", "net", "fees", "spread", "slippage"}


def verified_outcome(submission, outcome, cutoff):
    """Verify the compact journal projection again when reading a stored frame."""
    if not isinstance(outcome, dict) or outcome.keys() != _TRADE_FIELDS | {"sync_seq", "created_ms"}:
        return False
    if (submission["kind"] != "SUBMIT" or submission["decision"] != "LONG"
            or submission["source"] != "BYBIT" or submission["symbol"] != "BTCUSDT"
            or outcome["reason"] not in _EXIT_REASONS
            or not all(type(outcome[k]) is int and 0 < outcome[k] < 2**53 for k in
                       ("submission", "sync_seq", "signal_ms", "opened_ms", "closed_ms", "created_ms"))
            or not submission["seq"] == outcome["submission"] < outcome["sync_seq"]):
        return False
    signal, opened, closed = outcome["signal_ms"], outcome["opened_ms"], outcome["closed_ms"]
    # One already-open candle is skipped on both sides. A later manual sync
    # must never make the result visible before its actual journal commit.
    if (any(stamp % INTERVAL_MS for stamp in (signal, opened, closed))
            or not signal == submission["close_ms"] <= submission["created_ms"] < signal+INTERVAL_MS
            or opened < signal + 2*INTERVAL_MS or closed < opened + 2*INTERVAL_MS
            or not closed <= outcome["created_ms"] < cutoff):
        return False
    try:
        if not all(type(outcome[k]) in (int, float) and isfinite(outcome[k])
                   for k in ("gross", "net", "fees", "spread", "slippage")):
            return False
        costs = (outcome["fees"], outcome["spread"], outcome["slippage"])
        return min(costs) >= 0 and isclose(outcome["gross"] - sum(costs), outcome["net"],
                                          rel_tol=1e-12, abs_tol=1e-8)
    except OverflowError:
        return False


def _attach_outcome(event, submitted, cutoff):
    item = event["data"]
    value = item.get("outcome")
    if (not isinstance(value, dict) or value.keys() != _TRADE_FIELDS
            or type(value["submission"]) is not int or value["submission"] not in submitted):
        return
    row = submitted[value["submission"]]
    if row is None:
        return
    result = dict(value, sync_seq=event["seq"], created_ms=event["created_ms"])
    if not verified_outcome(row, result, cutoff):
        return
    close, asof = item.get("close_ms"), item.get("asof_ms")
    if (item.get("source") != row["source"] or item.get("symbol") != row["symbol"]
            or type(close) is not int or close % INTERVAL_MS or type(asof) is not int
            or not result["closed_ms"] <= close <= asof <= event["created_ms"] < close + INTERVAL_MS):
        return
    if "outcome" in row:
        # Two settlements for the same submission cannot be independent.
        row.pop("outcome")
        submitted[row["seq"]] = None
    else:
        row["outcome"] = result


def frame(report, *, events=(), policy=None):
    """Freeze server-validated BTC candles. No client data or analyst conclusions."""
    if (report["orders_enabled"] is not False or report["paper_only"] is not True
            or report["live_trading_approved"] is not False or report["symbol"] != "BTCUSDT"):
        raise ValueError("INVALID_SCOPE")
    market = report["market"]
    asof = _ms(report["asof"])
    bars = market["bars"]
    validate_candles(bars, now=datetime.fromisoformat(report["asof"]), min_bars=55)
    close = bars[-1]["timestamp_ms"] + INTERVAL_MS
    state = report["status"]
    if (state not in ("HISTORY", "CURRENT", "DELAYED") or close != market["close_ms"]
            or report["source"] not in ("BYBIT", "CSV")
            or len(bars) > 200 or (state != "HISTORY" and report["source"] != "BYBIT")
            or (state == "CURRENT" and not close <= asof < close+INTERVAL_MS)):
        raise ValueError("INVALID_WINDOW")
    inputs = {"bars": bars}
    if state == "CURRENT":
        for read in (lambda: _paper(report, close, asof), lambda: {"news": _headlines(report, asof)}):
            try:
                extra = read()
                canonical(extra)
                inputs.update(extra)
            except (KeyError, ValueError, TypeError, OverflowError, AttributeError, IndexError):
                # Independent evidence is optional. Never reuse an older ledger.
                continue
    source = "CSV" if state == "HISTORY" else "BYBIT"
    # Only a journal-derived policy may enter the control roles. A missing
    # ledger must remain missing; policy settings cannot serve as evidence.
    if policy is not None:
        validate_policy(policy)
        if state == "CURRENT" and policy["effective_ms"] > asof:
            raise ValueError("RISK_REPORT_STALE")
        if "risk" in inputs:
            inputs["risk"]["policy"] = policy
    # Project only a completed earlier committee's verdict for MEMORY. Never
    # disclose questions, identifiers of accounts, or a current peer's analysis.
    memory, submitted, prior = [], {}, []
    for event in events:
        if type(event.get("created_ms")) is not int or not 0 < event["created_ms"] < close:
            continue
        if state == "CURRENT":
            prior.append(event)
        if (event["kind"] not in ("SUBMIT", "PAPER_SYNC")
                or type(event.get("seq")) is not int or not isinstance(event.get("data"), dict)):
            continue
        if event["kind"] == "PAPER_SYNC":
            _attach_outcome(event, submitted, min(close, asof))
            continue
        item = event["data"]
        if (item.get("source") == source and item.get("symbol") == report["symbol"]
                and type(item.get("close_ms")) is int and 0 < item["close_ms"] <= event["created_ms"]
                and isinstance(item.get("rows"), dict) and isinstance(item["rows"].get("COMMANDER"), dict)
                and item["rows"]["COMMANDER"].get("decision") in ("LONG", "SHORT", "WAIT")):
            memory.append(dict(**_pick(event, "seq", "created_ms", "kind"),
                               **_pick(item, "symbol", "source", "close_ms"),
                               decision=item["rows"]["COMMANDER"]["decision"]))
            if item.get("status") == "CURRENT":
                submitted[event["seq"]] = memory[-1]
    if any(e["kind"] == "AUDIT" for e in prior):
        # Replay only the earlier journal prefix. A later assessment is not
        # observable just because its price window was already complete.
        from agents.analysis_audit import recorded
        from agents.analysis_audit_stats import project
        memory.extend(project(recorded(prior), min(close, asof)))
        memory.sort(key=lambda r: (r["created_ms"], r["seq"], r.get("subject_seq", 0)))
    if memory:
        inputs["memory"] = memory[-100:]
    frozen = dict(symbol=report["symbol"], source=source,
                  close_ms=close, asof_ms=asof, status=state, inputs=inputs)
    return json.loads(canonical(dict(frozen, id=identity(frozen))))


def finding(summary, *, metrics, evidence, counter, scenarios, invalid_if, uncertainty,
            missing=(), direction="WAIT", family, status="OBSERVED"):
    """No free-form confidence score or execution instruction in the contract."""
    return dict(summary=summary, metrics=metrics, evidence=list(evidence), counter=list(counter),
                scenarios=list(scenarios), invalid_if=list(invalid_if), uncertainty=uncertainty,
                missing=list(missing), direction=direction, family=family, status=status)


def unavailable(reason, *, error=False):
    return finding("분석 작업을 완료하지 못했습니다." if error else "판단에 필요한 자료가 없습니다.",
                   metrics={}, evidence=[], counter=[], scenarios=[], invalid_if=[],
                   uncertainty="판단 보류", missing=[reason], family="NONE",
                   status="ERROR" if error else "INSUFFICIENT")


def _validated(row):
    if not isinstance(row, dict) or row.keys() != unavailable("x").keys():
        raise ValueError("INVALID_FINDING")
    if (row["direction"] not in ("LONG", "SHORT", "WAIT") or row["status"] not in
            ("OBSERVED", "PARTIAL", "INSUFFICIENT", "ERROR") or not isinstance(row["metrics"], dict)
            or len(canonical(row).encode()) > 16384):
        raise ValueError("INVALID_FINDING")
    for key in ("summary", "family", "uncertainty"):
        if not isinstance(row[key], str) or not row[key].strip():
            raise ValueError("INVALID_DESCRIPTION")
    for key in ("evidence", "counter", "scenarios", "invalid_if", "missing"):
        if not isinstance(row[key], list) or not all(isinstance(x, str) and x.strip() for x in row[key]):
            raise ValueError("INVALID_EVIDENCE")
    if row["status"] in ("OBSERVED", "PARTIAL"):
        if not all(row[k] for k in ("evidence", "counter", "scenarios", "invalid_if", "metrics")):
            raise ValueError("NO_SUPPORT")
    if row["status"] != "OBSERVED" and (not row["missing"] or row["direction"] != "WAIT"):
        raise ValueError("UNSUPPORTED_VOTE")
    return row


@dataclass(frozen=True)
class Agent:
    name: str

    @property
    def role(self):
        return ROLES[self.name]

    def observe(self, frozen):
        if frozen["id"] != identity({k: v for k, v in frozen.items() if k != "id"}):
            raise ValueError("FRAME_CHANGED")
        data = {k: v for k, v in frozen["inputs"].items() if k in self.role.sources}
        meta = _pick(frozen, "id", "asof_ms", "symbol", "close_ms", "source", "status")
        return json.loads(canonical(dict(meta, inputs=data, agent=self.name)))

    def analyze(self, observation, compute):
        if observation["agent"] != self.name or not set(observation["inputs"]) <= set(self.role.sources):
            raise ValueError("UNAUTHORIZED_INPUT")
        try:
            value = _validated(compute(json.loads(canonical(observation))))
            if value["evidence"] and not any(observation["inputs"].values()):
                raise ValueError("NO_INPUTS")
            if observation["status"] == "DELAYED" and value["direction"] != "WAIT":
                raise ValueError("STALE_SIGNAL")
        except subprocess.TimeoutExpired:
            value = unavailable("TIMEOUT", error=True)
        except Exception:
            value = unavailable("ANALYSIS_FAILED", error=True)
        result = dict(agent=self.name, agent_id=self.role.id, frame_id=observation["id"],
                      source=observation["source"], asof_ms=observation["asof_ms"],
                      market_status=observation["status"],
                      close_ms=observation["close_ms"], symbol=observation["symbol"],
                      input_ids={k: identity(v) for k, v in observation["inputs"].items()},
                      verifiable=bool(value["status"] in ("OBSERVED","PARTIAL") and value["evidence"]), **value)
        return dict(result, opinion_id=identity(result))

    def explain(self, opinion):
        self._check(opinion)
        return _pick(opinion, "summary", "metrics", "evidence", "uncertainty", "missing", "invalid_if")

    def _check(self, row):
        if row["agent"] != self.name or row["opinion_id"] != identity({k:v for k,v in row.items() if k!="opinion_id"}):
            raise ValueError("OPINION_CHANGED")

    def vote(self, opinion):
        self._check(opinion)
        return opinion["direction"] if opinion["verifiable"] and opinion["status"] == "OBSERVED" else "WAIT"

    def propose(self, opinion):
        return dict(direction=self.vote(opinion), conditions=opinion["scenarios"],
                    invalid_if=opinion["invalid_if"], reference=opinion["opinion_id"])

    def question(self, target):
        Agent(target["agent"])._check(target)
        return dict(speaker=self.name, to=target["agent"], reference=target["opinion_id"],
                    subject=target["evidence"][:1] or target["missing"][:1], frame_id=target["frame_id"])

    def challenge(self, target):
        return dict(self.question(target), objections=target["counter"], missing=target["missing"])

    def respond(self, question, opinion):
        self._check(opinion)
        if (question["to"] != self.name or question["reference"] != opinion["opinion_id"]
                or question["frame_id"] != opinion["frame_id"] or question["speaker"] not in ROLES):
            raise ValueError("WRONG_TARGET")
        return dict(self.explain(opinion), speaker=self.name, to=question["speaker"],
                    reference=opinion["opinion_id"], counter=opinion["counter"])

    def revise(self, original, revised):
        self._check(original)
        self._check(revised)
        if (revised["asof_ms"] <= original["asof_ms"] or original["symbol"] != revised["symbol"]
                or revised["close_ms"] < original["close_ms"] or original["source"] != revised["source"]
                or revised["input_ids"] == original["input_ids"] or not revised["verifiable"]):
            raise ValueError("NO_NEW_EVIDENCE")
        return dict(previous=original["opinion_id"], current=revised["opinion_id"],
                    old=self.vote(original), new=self.vote(revised), reasons=revised["evidence"])

    def review(self, opinion):
        self._check(opinion)
        return _pick(opinion, "opinion_id", "direction", "counter", "missing", "invalid_if")

    def remember(self, opinion, store, cookie, owner, **version):
        self._check(opinion)
        return store.append(cookie, owner, kind="OPINION", data=opinion, **version)

    def evaluate(self, opinion, future, *, now):
        """Six full forward bars after publication. No same-bar execution assumption."""
        vote = self.vote(opinion)
        validate_candles(future, now=now, min_bars=6)
        start = (opinion["asof_ms"]//INTERVAL_MS + 1)*INTERVAL_MS
        if len(future) != 6 or future[0]["timestamp_ms"] != start:
            raise ValueError("EVALUATION_WINDOW")
        move = future[-1]["close"]/future[0]["open"]-1
        if not -1 < move < float("inf"):
            raise ValueError("INVALID_RETURN")
        return dict(reference=opinion["opinion_id"], start_ms=start, end_ms=start+6*INTERVAL_MS,
                    change=move, directional_hit=None if vote=="WAIT" else
                    (move>0 if vote=="LONG" else move<0), used_for_book=False)


def calculate(obs):
    name = obs["agent"]
    if name in ("CHART", "QUANT", "STRATEGY", "FLOW", "HUNTER"):
        from agents.analysis_team_signals import analyze
    elif name in ("ATLAS", "DEVIL", "SHIELD", "EXECUTOR", "AUDITOR"):
        from agents.analysis_team_controls import analyze
    else:
        from agents.analysis_team_context import analyze
    return analyze(obs)


def isolated(obs):
    """Run only trusted, fixed local code. Input crosses stdin as JSON."""
    start = ("import json,sys;sys.path.insert(0,sys.argv[1]);"
             "from agents.analysis_team import calculate,canonical;"
             "sys.stdout.buffer.write(canonical(calculate(json.load(sys.stdin.buffer))).encode())")
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", start, str(Path(__file__).resolve().parents[1])],
        input=canonical(obs).encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={}, close_fds=True, timeout=5, check=True)
    return json.loads(result.stdout)


def first_round(frozen, compute=isolated, names=None):
    """Prepare every restricted input before starting any analyst. Publish in roster order."""
    names = tuple(ROLES if names is None else names)
    if not names or len(set(names)) != len(names) or not set(names) <= ROLES.keys():
        raise ValueError("INVALID_ROSTER")
    work = [(Agent(k), Agent(k).observe(frozen)) for k in names]
    jobs = []
    with ThreadPoolExecutor(max_workers=min(4,len(work))) as pool:
        for agent,data in work:
            try:
                jobs.append(pool.submit(agent.analyze, data, compute))
            except (RuntimeError, OSError):
                jobs.append(None)
        return [job.result() if job else agent.analyze(data, lambda _: unavailable("WORKER_START", error=True))
                for job,(agent,data) in zip(jobs,work)]
