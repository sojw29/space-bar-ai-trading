"""Versioned private research rounds, persisted before any peer interaction.

The authenticated journal owns concurrency and request idempotency. These
functions only project existing events or prepare one new event payload.
"""
from dataclasses import dataclass, field
from threading import BoundedSemaphore

from agents.analysis_risk_policy import state as risk_state, trip
from agents.analysis_team import Agent, canonical, calculate, frame, first_round, identity
from agents.analysis_team_review import review
from agents.analysis_team_roles import ROLES


_CAPACITY = BoundedSemaphore(1)
MAX_ROUNDS = 4
MAX_QUESTIONS = 12
_CONTROLS = ("pause", "resume", "finish", "consult")
_REVISION_FIELDS = ("agent", "previous", "current", "old", "new", "reasons")
_QUESTION_FIELDS = ("agent", "question", "answer", "reference")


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
    opinions = [dict(o, title=ROLES[o["agent"]].title, task=ROLES[o["agent"]].assignment)
                for o in data["opinions"]]
    revisions = [{key: change[key] for key in _REVISION_FIELDS} for change in data.get("revisions", [])]
    return dict(seq=state.item["seq"], source=data["source"], close_ms=data["close_ms"],
                asof=data["asof"], opinions=opinions, review=state.result, paused=state.paused,
                finished=state.finished, questions=state.questions, revisions=revisions,
                previous_seq=state.previous_seq, round=state.round,
                policy_version=data.get("policy_version", 0),
                trip_version=state.item["seq"] if data.get("trip") else None)


def _answer(data, name, question):
    """Select existing opinion fields. Question text is never interpreted as code."""
    if (name not in ROLES or type(question) is not str or not question.strip()
            or len(question) > 80 or not question.isprintable() or "<" in question or ">" in question):
        raise ValueError("DESK_QUESTION_INVALID")
    row = next(o for o in data["opinions"] if o["agent"] == name)
    agent = Agent(name)
    explanation = agent.explain(row)
    parts = [f"{name} 규칙 기반 답변 · {explanation['summary']}"]
    if not row["verifiable"]:
        parts.append("확인 가능한 분석 근거가 없어 판단을 보류합니다.")
    else:
        for words, key in (
            (("왜", "근거", "이유", "판단"), "evidence"),
            (("반대", "반박", "반례", "약점"), "counter"),
            (("시나리오", "대안", "가정"), "scenarios"),
            (("무효", "변경", "조건", "바뀌", "재검토"), "invalid_if"),
        ):
            if any(word in question for word in words):
                parts.extend(row[key])
        if any(word in question for word in ("위험", "위기", "리스크", "거부", "불확실")):
            parts.extend(row["evidence"])
            parts.append(explanation["uncertainty"])
        if any(word in question for word in ("역할", "업무", "담당")):
            parts.append(agent.role.assignment)
        if any(word in question for word in ("계산", "지표", "수치", "값", "데이터")):
            parts.extend(f"{key} {value}" for key, value in explanation["metrics"].items()
                         if type(value) in (float, int, str))
        if any(word in question for word in ("이전", "수정", "바뀌", "변경")):
            for change in data.get("revisions", []):
                if change["agent"] == name:
                    parts.append(f"이전 판단 {change['old']} → 이번 판단 {change['new']}")
                    parts.extend(change["reasons"])
        if len(parts) == 1:
            parts.extend(row["evidence"])
            parts.append("근거, 반대 의견, 위험, 조건과 지표를 질문할 수 있습니다.")
    if explanation["missing"]:
        parts.append("추가 확인 필요 · " + ", ".join(explanation["missing"]))
    parts.append("의견 ID " + row["opinion_id"])
    return dict(question=question, answer=" ".join(dict.fromkeys(parts)), reference=row["opinion_id"])


def _stored_frame(data):
    frozen = data["frame"]
    if (frozen["id"] != identity({k: v for k, v in frozen.items() if k != "id"})
            or frozen["close_ms"] != data["close_ms"] or frozen["source"] != data["source"]
            or any(o["frame_id"] != frozen["id"] for o in data["opinions"])):
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    return frozen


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
    if (frozen["inputs"]["bars"] != report["market"]["bars"]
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
    replayed = first_round(frozen, calculate, [o["agent"] for o in valid]) if valid else []
    if canonical(replayed) != canonical(valid):
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    return review(originals)


def research(body, report, events):
    """DeskStore authorizes and serializes writes. Controls use the stored round."""
    action = body["action"]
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
            base.update(agent=body["agent"], **_answer(state.data, body["agent"], body["question"]))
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
    return dict(base, **_new_round(body, report, events, state if action == "revise" else None))
