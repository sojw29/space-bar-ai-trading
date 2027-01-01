"""Read-only, current-round scene for an already authenticated journal.

The server publishes opinions in roster order, and all exchanges of a review
share one commit. These offsets describe stored order, not live activity.
"""
from agents.analysis_audit_score import parse
from agents.analysis_team import canonical
from agents.analysis_team_review import review
from agents.analysis_team_roles import ROLES
from agents.analysis_team_session import _Meeting, summary


_PUBLISH = ("RESEARCH", "REVISE")
_ACTIONS = (*_PUBLISH, "REVIEW", "CONSULT", "PAUSE", "RESUME", "FINISH")


def _require(condition):
    if not condition:
        raise ValueError("SCENE_MISMATCH")


def _current(events):
    """Use the meeting engine's transitions, including pause across a new call."""
    indexed, selected, state = {}, [], None
    last_seq, last_time = 0, 0
    for event in events:
        seq, stamp, kind = event["seq"], event["created_ms"], event["kind"]
        _require(type(seq) is int and last_seq < seq < 2**53
                 and type(stamp) is int and last_time <= stamp < 2**53 and stamp > 0
                 and type(kind) is str and kind.isupper())
        last_seq, last_time = seq, stamp
        indexed[seq] = event
        if kind not in _ACTIONS:
            continue
        if kind == "RESEARCH":
            if state:
                state.check("research")
            state = _Meeting(event)
        else:
            _require(state is not None)
            state.apply(event)
        if kind in _PUBLISH:
            selected = []
        selected.append(event)
    return indexed, selected


def _turns(event, initial, rows):
    kind, data = event["kind"], event["data"]
    _require(data["agent"] == "ALL" if kind != "CONSULT" else data["agent"] in rows)
    if kind in _PUBLISH:
        _require([r["agent"] for r in data["opinions"]] == list(rows))
        return [dict(speaker=name, target=None, reference=row["opinion_id"]) for name, row in rows.items()]
    _require(type(data["initial_seq"]) is int and data["initial_seq"] == initial["seq"]
             and type(data["close_ms"]) is int)
    if kind == "REVIEW":
        # Rebuild only the exchange links and wording from published opinions.
        # This catches reordered, omitted or redirected pairs. Both turns cite
        # the same target opinion, even when the respondent becomes the speaker.
        exchanges = data["review"]["exchanges"]
        _require(canonical(exchanges) == canonical(review(initial["data"]["opinions"])["exchanges"]))
        return [dict(speaker=t["speaker"], target=t["target"], reference=t["reference"]) for t in exchanges]
    _require(data["asof"] == initial["data"]["asof"])
    if kind == "CONSULT":
        name = data["agent"]
        # All published replies end in the original opinion citation. Check
        # that link without re-answering a historical question with new rules.
        suffix = " 의견 ID " + rows[name]["opinion_id"]
        answer = data["answer"]
        _require(data["reference"] == rows[name]["opinion_id"]
                 and type(data["question"]) is str and data["question"].strip()
                 and type(answer) is str and answer.endswith(suffix) and answer[:-len(suffix)].strip())
        return [dict(speaker=name, target="OWNER", reference=data["reference"])]
    return []


def _project(events, team):
    _require(type(events) in (list, tuple))
    indexed, selected = _current(events)
    _require(canonical(team) == canonical(summary(events)))
    if not selected:
        return None

    initial = selected[0]
    reviewed = next((e for e in selected if e["kind"] == "REVIEW"), None)
    # The existing audit parser checks frozen evidence, roster, revision links,
    # original votes and risk controls as of this review. Never run agents here.
    meta, bars, rows, _, previous = parse(reviewed or initial, indexed)
    _require(meta["status"] != "INVALID" and team["seq"] == initial["seq"])
    if reviewed:
        rows = previous
    _require(list(rows) == list(ROLES))
    agents = []
    for name, row in rows.items():
        eligible = row["verifiable"] and row["status"] == "OBSERVED"
        agents.append(dict(agent=name, agent_id=row["agent_id"], reference=row["opinion_id"],
                           status=row["status"], verifiable=row["verifiable"],
                           vote=team["review"]["votes"][name] if reviewed and eligible else None))
    entries = [dict(seq=e["seq"], kind=e["kind"], created_ms=e["created_ms"],
                    turns=_turns(e, initial, rows)) for e in selected]
    phase = ("FINISHED" if team["finished"] else "PAUSED" if team["paused"]
             else "REVIEWED" if reviewed else "PUBLISHED")
    return dict(seq=initial["seq"], round=team["round"], source=meta["source"],
                close_ms=meta["close_ms"], frame_id=initial["data"]["frame"]["id"],
                closes=[bar["close"] for bar in bars[-45:]], phase=phase, agents=agents, entries=entries)


def scene(events, team):
    """Project references, status and closing prices. TeamStore handles owner and chain checks."""
    try:
        return _project(events, team)
    except (ValueError, LookupError, TypeError, ArithmeticError, AttributeError, RecursionError, OSError):
        raise ValueError("SCENE_MISMATCH") from None
