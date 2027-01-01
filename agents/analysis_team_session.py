"""Versioned private research rounds, persisted before any peer interaction.

The authenticated journal owns concurrency and request idempotency. These
functions only project existing events or prepare one new event payload.
"""
from contextlib import nullcontext
from dataclasses import dataclass, field
from threading import BoundedSemaphore

from agents import analysis_committee_direction as direction
from agents.analysis_risk_policy import state as risk_state, trip
from agents.analysis_team import Agent, _ms, canonical, identity
from agents.analysis_team_activity import record_work
from agents.analysis_peer_frame import calculate, frame, first_round
from agents.analysis_meeting_purposes import meeting_purposes
from agents.analysis_team_answers import answer as _answer
from agents.analysis_team_review import confirmed_receipt, review
from agents.analysis_team_roles import ROLES
from agents.analysis_research_roles import ROLES as EXTENDED


_CAPACITY = BoundedSemaphore(1)
MAX_ROUNDS = 4
MAX_QUESTIONS = 12
_CONTROLS = ("pause", "resume", "finish", "consult")
_REVISION_FIELDS = ("agent", "previous", "current", "old", "new", "reasons")
_QUESTION_FIELDS = ("agent", "question", "answer", "reference")


def project_agenda(events, team):
    """The agenda annotates a published snapshot. It cannot inform a ballot or change the scene."""
    from agents.analysis_meeting_agenda import briefing
    from agents.analysis_meeting_purposes import review_focus

    try:
        initial = next(e["data"] for e in reversed(events) if e["kind"] == "RESEARCH")
        purposes = meeting_purposes(initial)
        if not purposes:
            return {}
        index = next(i for i in range(len(events)-1, -1, -1) if events[i]["kind"] in ("RESEARCH", "REVISE"))
        event = events[index]
        opinions = event["data"]["opinions"]
        if (type(team["seq"]) is not int or event["seq"] != team["seq"] or event["seq"] != index + 1
                or any(row["agent"] != visible["agent"] or row["opinion_id"] != visible["opinion_id"]
                       for row, visible in zip(opinions, team["opinions"], strict=True))):
            raise ValueError("AGENDA_INVALID")
        # A later audit, including one in this scheduler batch, is not an input.
        sections = briefing(purposes, event["data"], team["review"], events[:index])
        return {"agenda": sections, "focus": review_focus(purposes, sections, opinions)}
    except (ValueError, TypeError, LookupError, AttributeError, ArithmeticError, StopIteration):
        return {"agenda_error": "AGENDA_INVALID"}


@dataclass
class _Meeting:
    item: dict
    round: int = 1
    previous_seq: int | None = None
    result: dict | None = None
    questions: list = field(default_factory=list)
    paused: bool = False
    finished: bool = False

    @property
    def data(self):
        return self.item["data"]

    def check(self, action):
        if self.paused and action not in ("resume", "finish"):
            raise ValueError("RESEARCH_PAUSED")
        if action == "research":
            return
        if self.finished:
            raise ValueError("RESEARCH_FINISHED")
        if action == "resume" and not self.paused:
            raise ValueError("RESEARCH_UNCHANGED")
        if (action == "review" and self.result is not None) or (action == "revise" and self.result is None):
            raise ValueError("RESEARCH_REQUIRED")
        if ((action == "consult" and len(self.questions) >= MAX_QUESTIONS)
                or (action == "revise" and self.round >= MAX_ROUNDS)):
            raise ValueError("RESEARCH_LIMIT")

    def apply(self, event):
        action = event["kind"].lower()
        if action not in (*_CONTROLS, "review", "revise"):
            return  # Other private desk and journal records are independent.
        self.check(action)
        data = event["data"]
        revision = action == "revise"
        link = "previous_seq" if revision else "initial_seq"
        if (data.get(link) != self.item["seq"] or data["source"] != self.data["source"]
                or (data["close_ms"] <= self.data["close_ms"] if revision
                    else data["close_ms"] != self.data["close_ms"])):
            raise ValueError("RESEARCH_REPLAY_MISMATCH")
        if revision:
            self.previous_seq = self.item["seq"]
            self.item = event
            self.round += 1
            self.result = None
        elif action == "review":
            self.result = data["review"]
        elif action == "consult":
            question = {key: data[key] for key in _QUESTION_FIELDS}
            if not any(row["agent"] == question["agent"] and row["opinion_id"] == question["reference"]
                       for row in self.data["opinions"]):
                raise ValueError("RESEARCH_REPLAY_MISMATCH")
            self.questions.append(dict(question, created_ms=event["created_ms"]))
        else:
            self.paused = action == "pause"
            self.finished = action == "finish"


def _latest(events):
    for index in range(len(events) - 1, -1, -1):
        if events[index]["kind"] == "RESEARCH":
            state = _Meeting(events[index])
            for event in events[index+1:]:
                state.apply(event)
            return state
    return None


def summary(events):
    """Project explanations only. Never send the raw memory or news frame."""
    state = _latest(events)
    if state is None:
        return None
    data = state.data
    roles = EXTENDED if data["frame"]["inputs"].keys() & {"trades", "trade_gap", "depth", "perp", "rss", "treasury", "cpi", "empsit", "fx", "ecb_policy", "broad_dollar", "onchain"} else ROLES
    opinions = [dict(o, title=roles[o["agent"]].title, task=roles[o["agent"]].assignment)
                for o in data["opinions"]]
    revisions = [{key: change[key] for key in _REVISION_FIELDS} for change in data.get("revisions", [])]
    return dict(seq=state.item["seq"], source=data["source"], close_ms=data["close_ms"],
                asof=data["asof"], opinions=opinions, review=state.result, paused=state.paused,
                finished=state.finished, questions=state.questions, revisions=revisions,
                previous_seq=state.previous_seq, round=state.round,
                policy_version=data.get("policy_version", 0),
                trip_version=state.item["seq"] if data.get("trip") else None)


def _stored_frame(data):
    frozen = data["frame"]
    if (frozen["id"] != identity({k: v for k, v in frozen.items() if k != "id"})
            or frozen["close_ms"] != data["close_ms"] or frozen["source"] != data["source"]
            or any(o["frame_id"] != frozen["id"] for o in data["opinions"])):
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    confirmed_receipt(frozen, next((o for o in data["opinions"] if o["agent"] == "WHALE"), None))
    rates = {"macro", "treasury", "cpi", "empsit", "fx", "ecb_policy", "broad_dollar"}
    if rates.intersection(frozen["inputs"]) or any(
            rates.intersection(o["input_ids"]) or {"cpi", "empsit", "fx", "ecb_policy", "broad_dollar"}.intersection(o["metrics"])
            for o in data["opinions"]):
        from agents.analysis_rates import check_saved
        check_saved(frozen, {o["agent"]: o for o in data["opinions"]}["NOVA"])
    if "paired" in frozen["inputs"] or any("paired" in o["input_ids"] for o in data["opinions"]):
        from agents.analysis_correlations import check
        check(frozen, {o["agent"]: o for o in data["opinions"]})
    return frozen


def verify_saved(data, names):
    """Repeat the requested specialists on their own frozen inputs, never on today's feed.

    A reproducible calculation is not a positive investment decision. In
    particular, failure and missing data cannot be promoted into evidence.
    """
    names = tuple(names)
    if not names or len(set(names)) != len(names) or not set(names) <= ROLES.keys():
        raise ValueError("DESK_REQUEST_INVALID")
    if not _CAPACITY.acquire(blocking=False):
        raise OverflowError("RESEARCH_BUSY")
    try:
        frozen = _stored_frame(data)
        originals = {row["agent"]: row for row in data["opinions"]}
        if len(originals) != len(data["opinions"]) or not set(names) <= originals.keys():
            raise ValueError("RESEARCH_REPLAY_MISMATCH")
        for name in names:
            Agent(name).explain(originals[name])
        # Verify identities even for unavailable opinions, but do not spend a
        # worker slot retrying a timeout or trying to create missing evidence.
        results = dict.fromkeys(names, "UNAVAILABLE")
        eligible = tuple(name for name in names if originals[name]["verifiable"])
        if not eligible:
            return results
        for row in first_round(frozen, names=eligible):
            name = row["agent"]
            if row["verifiable"]:
                results[name] = "MATCH" if canonical(row) == canonical(originals[name]) else "MISMATCH"
        return results
    finally:
        _CAPACITY.release()


def _new_round(body, report, events, state):
    if not _CAPACITY.acquire(blocking=False):
        raise OverflowError("RESEARCH_BUSY")
    try:
        policy = risk_state(events)
        frozen = frame(report, events=events, policy=policy if policy["version"] else None)
        if (frozen["source"] != body["source"] or frozen["close_ms"] != body["close_ms"]
                or frozen["status"] == "DELAYED"):
            raise ValueError("DESK_MARKET_CHANGED")
        if state:
            old = _stored_frame(state.data)
            if frozen["asof_ms"] <= old["asof_ms"] or frozen["inputs"] == old["inputs"]:
                raise ValueError("RESEARCH_UNCHANGED")
            # A later close cannot silently amend any already published candle.
            # Non-overlapping valid windows may follow a long pause.
            prior = {b["timestamp_ms"]: b for b in old["inputs"]["bars"]}
            if any(prior.get(b["timestamp_ms"], b) != b for b in frozen["inputs"]["bars"]):
                raise ValueError("DESK_MARKET_CHANGED")
        # All specialists submit independently before we compare any two rounds.
        opinions = first_round(frozen)
        payload = dict(frame=frozen, opinions=opinions, policy_version=policy["version"], trip=trip(opinions))
        if state:
            originals = {o["agent"]: o for o in state.data["opinions"]}
            revisions = []
            for row in opinions:
                name = row["agent"]
                original = originals[name]
                if row["verifiable"] and row["input_ids"] != original["input_ids"]:
                    revisions.append(dict(agent=name, **Agent(name).revise(original, row)))
            payload.update(previous_seq=state.item["seq"], revisions=revisions)
        return payload
    finally:
        _CAPACITY.release()


def _review(initial, report):
    frozen = _stored_frame(initial)
    # The audit parser requires a review no earlier than its frozen round,
    # even when the candle and the observer ledger are otherwise identical.
    if (_ms(report["asof"]) < frozen["asof_ms"]
            or frozen["inputs"]["bars"] != report["market"]["bars"]
            or frozen["close_ms"] != report["market"]["close_ms"]
            or frozen["status"] != report["status"]
            or (report["status"] != "HISTORY" and frozen["source"] != report["source"])):
        raise ValueError("DESK_MARKET_CHANGED")
    # Use the recorded cutoff even if newer headlines have arrived. Reproduce
    # non-faulted opinions only. A failed analyst cannot acquire a vote on retry.
    if frozen["status"] == "CURRENT":
        policy = frozen["inputs"].get("risk", {}).get("policy")
        latest = frame(report, policy=policy)
        if any(frozen["inputs"].get(k) != latest["inputs"].get(k) for k in ("ledger", "risk")):
            raise ValueError("RESEARCH_LEDGER_CHANGED")
    originals = initial["opinions"]
    valid = [o for o in originals if o["status"] != "ERROR"]
    names = [o["agent"] for o in valid]
    replayed = record_work(frozen, calculate, names, first_round, review=True) if valid else []
    if canonical(replayed) != canonical(valid):
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    return review(originals)


def research(body, report, events, *, activity=None, scope=None):
    """DeskStore authorizes and serializes writes. Controls use the stored round."""
    action = body["action"]
    if "purpose" in body:
        if action != "research":
            raise ValueError("DESK_REQUEST_INVALID")
        meeting_purposes(body)
    state = _latest(events)
    if state:
        state.check(action)
    elif action != "research":
        raise ValueError("RESEARCH_REQUIRED")
    if action not in (*_CONTROLS, "research", "review", "revise"):
        raise ValueError("RESEARCH_REQUIRED")
    if action not in ("research", "revise"):
        if body["source"] != state.data["source"] or body["close_ms"] != state.data["close_ms"]:
            raise ValueError("DESK_MARKET_CHANGED")
    if action == "revise":
        if body["source"] != state.data["source"]:
            raise ValueError("DESK_MARKET_CHANGED")
        if body["close_ms"] <= state.data["close_ms"]:
            raise ValueError("RESEARCH_UNCHANGED")
    base = dict(agent="ALL", source=body["source"], close_ms=body["close_ms"])
    if action in _CONTROLS:
        base.update(initial_seq=state.item["seq"], asof=state.data["asof"])
        if action == "consult":
            with (activity.answering(body, [body["agent"]], scope, round_seq=state.item["seq"])
                  if activity else nullcontext()):
                base.update(agent=body["agent"], **_answer(state.data, body["agent"], body["question"],
                            review=state.result, history=direction.History(events, state.item["seq"])))
        return base
    if report is None:
        raise ValueError("DESK_MARKET_CHANGED")
    base["asof"] = report["asof"]
    if action == "review":
        policy = risk_state(events)
        own_stop = state.data.get("trip") and state.item["seq"] == policy["version"]
        if not own_stop and state.data.get("policy_version", 0) != policy["version"]:
            raise ValueError("RISK_RESEARCH_STALE")
        result = _review(state.data, report)
        # The manual latch survives a missing ledger, an unavailable SHIELD
        # worker and historical playback. No past opinion is edited.
        if policy["halted"] and result["decision"] != "HALTED":
            result.update(decision="HALTED", shield_veto=True,
                          reason="관리자 긴급 정지 중입니다. 최신 원장과 위험 한도를 검증한 뒤 직접 재개하세요.")
        return dict(base, initial_seq=state.item["seq"], review=result)
    result = dict(base, **_new_round(body, report, events, state if action == "revise" else None))
    if "purpose" in body:
        result["purpose"] = body["purpose"]
    return result
