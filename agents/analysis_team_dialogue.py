"""Bounded, private questions about published research. No live data or commands."""
from copy import deepcopy
from contextlib import nullcontext
from dataclasses import dataclass

from agents import analysis_committee_direction as direction
from agents.analysis_team import Agent
from agents.analysis_team_answers import CHANNELS, TASKS, replies
from agents.analysis_team_instructions import validate_text
from agents.analysis_team_roles import ROLES
from agents.analysis_team_session import _Meeting


_REQUEST = {"agent", "task", "question", "round_seq", "reply_seq"}
_STORED = _REQUEST | {"depth", "source", "close_ms", "replies"}
_REPLY = {"agent", "answer", "reference", "status", "verification"}
_VERDICTS = ("MATCH", "MISMATCH", "UNAVAILABLE")
_WINDOW = 12
_PER_ROUND = 12
_MAX_DEPTH = 3


def _text(value):
    return (type(value) is str and value.strip() and value.isprintable()
            and "<" not in value and ">" not in value)


def _fields(body):
    if (type(body.get("agent")) is not str or body["agent"] not in (*ROLES, *CHANNELS)
            or body.get("task") not in TASKS
            or type(body.get("round_seq")) is not int or not 0 < body["round_seq"] < 2**53
            or type(body.get("reply_seq")) is not int or not 0 <= body["reply_seq"] < 2**53):
        raise ValueError("DESK_REQUEST_INVALID")
    validate_text(body.get("question"))


def validate(body, base_fields):
    if type(body) is not dict or body.keys() != base_fields | _REQUEST or body.get("action") != "brief":
        raise ValueError("DESK_REQUEST_INVALID")
    _fields(body)


def _members(agent):
    return CHANNELS[agent]["members"] if agent in CHANNELS else [agent]


def _require(condition):
    if not condition:
        raise ValueError("RESEARCH_REPLAY_MISMATCH")


@dataclass
class _Round:
    data: dict
    number: int
    seq: int
    review: dict | None = None
    remaining: int = _PER_ROUND


def _depth(body, prior):
    if not body["reply_seq"]:
        return 0
    parent = prior.get(body["reply_seq"])
    if not parent or any(parent[k] != body[k] for k in ("round_seq", "agent")):
        raise ValueError("RESEARCH_REQUIRED")
    if parent["depth"] >= _MAX_DEPTH:
        raise ValueError("RESEARCH_LIMIT")
    return parent["depth"] + 1


def _checked(data, original):
    """Only return the fixed projection. Neither frames nor reply context are copied."""
    _require(data.keys() == _STORED and data["source"] == original["source"]
             and type(data["close_ms"]) is int and data["close_ms"] == original["close_ms"])
    names = _members(data["agent"])
    answers = data["replies"]
    _require(type(answers) is list and len(answers) == len(names))
    rows = {row["agent"]: row for row in original["opinions"]}
    _require(len(rows) == len(original["opinions"]) and rows.keys() == ROLES.keys())
    verdicts = _VERDICTS if data["task"] == "VERIFY" else ("NONE",)
    for name, answer in zip(names, answers, strict=True):
        row = rows[name]
        _require(type(answer) is dict and answer.keys() == _REPLY
                 and answer["agent"] == name and answer["reference"] == row["opinion_id"]
                 and row["agent_id"] == ROLES[name].id and row["frame_id"] == original["frame"]["id"]
                 and all(row[key] == original["frame"][key] for key in ("asof_ms", "source", "close_ms"))
                 and answer["status"] == row["status"] and answer["verification"] in verdicts
                 and _text(answer["answer"]) and len(answer["answer"].encode()) <= 4096)
        Agent(name).review(row)
    return deepcopy(data)


def _index(events):
    """Read a bounded window. Include its first meeting's earlier controls
    so round numbers and pause state remain stable when the window rolls.
    """
    positions = [i for i, e in enumerate(events) if e["kind"] in ("RESEARCH", "REVISE")]
    if not positions:
        _require(not any(e["kind"] == "BRIEF" for e in events))
        return {}, {}, None
    _require(not any(e["kind"] == "BRIEF" for e in events[:positions[0]]))
    earlier = {events[i]["seq"] for i in positions[:-_WINDOW]}
    start = positions[-_WINDOW:][0]
    oldest = events[start]["seq"]
    while start and events[start]["kind"] != "RESEARCH":
        start -= 1
    rounds, items, current = {}, {}, None
    last_seq, last_ms = 0, 0
    for event in events[start:]:
        kind, data = event["kind"], event["data"]
        seq, stamp = event["seq"], event["created_ms"]
        _require(type(seq) is int and seq > last_seq and type(stamp) is int and stamp >= last_ms)
        last_seq, last_ms = seq, stamp
        if kind == "RESEARCH":
            if current:
                current.check("research")
            current = _Meeting(event)
        elif kind == "BRIEF":
            _fields(data)
            target = data["round_seq"]
            if target < oldest:
                _require(target in earlier and target < seq)
                continue
            record = rounds[target]
            _require(record.remaining > 0 and type(data["depth"]) is int
                     and not (current.paused and current.item["seq"] == target)
                     and data["depth"] == _depth(data, items))
            items[seq] = dict(_checked(data, record.data), seq=seq, created_ms=stamp)
            record.remaining -= 1
            continue
        else:
            _require(current is not None)
            current.apply(event)
        if seq >= oldest and kind in ("RESEARCH", "REVISE"):
            frozen = data["frame"]
            _require(frozen["source"] == data["source"] and frozen["close_ms"] == data["close_ms"]
                     and 0 < data["close_ms"] <= frozen["asof_ms"] <= stamp)
            rounds[seq] = _Round(data, current.round, seq)
        elif kind == "REVIEW" and data["initial_seq"] >= oldest:
            record = rounds[data["initial_seq"]]
            _require(data["review"]["frame_id"] == record.data["frame"]["id"])
            record.review = data["review"]
    return rounds, items, current


def _read(events):
    try:
        return _index(events)
    except (ValueError, TypeError, LookupError, AttributeError):
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None


def prepare(body, events, *, activity=None, scope=None):
    _fields(body)
    rounds, items, current = _read(events)
    selected = rounds.get(body["round_seq"])
    if not selected:
        raise ValueError("RESEARCH_REQUIRED")
    if current.paused and current.item["seq"] == body["round_seq"]:
        raise ValueError("RESEARCH_PAUSED")
    if not selected.remaining:
        raise ValueError("RESEARCH_LIMIT")
    depth = _depth(body, items)
    original, agent, task = selected.data, body["agent"], body["task"]
    names = _members(agent)
    with (activity.answering(body, names, scope, round_seq=selected.seq)
          if activity and task != "VERIFY" else nullcontext()):
        result = replies(original, agent, task, body["question"], review=selected.review,
                         parent=items.get(body["reply_seq"]), history=direction.History(events, body["round_seq"]))
    if task == "VERIFY":
        from agents.analysis_team_session import verify_saved
        # The authenticated journal selects the frame and the recipients.
        # The client never supplies a source or a close for this operation.
        with activity.verifying(body, original, names, scope=scope) if activity else nullcontext():
            verification = verify_saved(original, names)
    else:
        verification = dict.fromkeys(names, "NONE")
    _require(type(verification) is dict and verification.keys() == set(names)
             and type(result) is list and len(result) == len(names)
             and all(type(row) is dict and row.keys() == _REPLY - {"verification"} for row in result))
    payload = {key: body[key] for key in _REQUEST}
    payload.update(depth=depth, source=original["source"], close_ms=original["close_ms"],
                   replies=[dict(row, verification=verification[name])
                            for name, row in zip(names, result, strict=True)])
    return _checked(payload, original)


def summary(events):
    rounds, items, _ = _read(events)
    return dict(channels=deepcopy(CHANNELS),
                rounds=[dict(seq=seq, source=r.data["source"], close_ms=r.data["close_ms"],
                             round=r.number, remaining=r.remaining)
                        for seq, r in reversed(rounds.items())],
                items=list(items.values())[-_WINDOW:])
