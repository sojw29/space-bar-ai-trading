"""Allowlisted meeting tags shared by invitations, reports and historical lookups."""
import re


_AGENDA = {
    "MARKET": ("ATLAS", r"(?:정기)?시장브리핑|정기시장회의"),
    "CANDIDATE": ("HUNTER", r"(?:신규)?투자후보회의"),
    "ASSET": ("CHART", r"(?:(?:특정)?종목|비트코인|btc(?:usdt)?)분석회의"),
    "EMERGENCY": ("SHIELD", r"긴급(?:시장대응)?회의"),
    "POSITION": ("EXECUTOR", r"(?:보유)?포지션검토회의"),
    "LOSS": ("MEMORY", r"손실원인(?:분석)?회의"),
    "STRATEGY": ("STRATEGY", r"전략개발회의"),
    "WEEKLY": ("AUDITOR", r"주간성과(?:평가)?회의"),
    "MONTHLY": ("AUDITOR", r"월간투자위원회"),
    "DIRECT": ("ATLAS", r"(?:사용자)?직접(?:소집)?회의"),
}
PURPOSES = tuple(_AGENDA)
LEADS = {key: lead for key, (lead, _) in _AGENDA.items()}

# In addition to the reporting specialist, chair and risk officer. These are
# suggested follow-ups to written opinions, never changes to the voter roster.
_REVIEWERS = {
    "MARKET": ("NOVA", "PULSE", "FLOW"),
    "CANDIDATE": ("CHART", "FLOW", "DEVIL"),
    "ASSET": ("FLOW", "QUANT", "DEVIL"),
    "EMERGENCY": ("FLOW", "PULSE", "WHALE", "DEVIL"),
    "POSITION": ("FLOW", "AUDITOR", "DEVIL"),
    "LOSS": ("AUDITOR", "EXECUTOR", "DEVIL"),
    "STRATEGY": ("QUANT", "CHART", "DEVIL"),
    "WEEKLY": ("QUANT", "MEMORY", "SECRETARY"),
    "MONTHLY": ("QUANT", "MEMORY", "NOVA", "DEVIL"),
    "DIRECT": ("SECRETARY", "DEVIL", "CHART"),
}


def _task(row):
    # BRIEF answers use the frozen opinion, not separate ledger / audit
    # evidence in a briefing. A partial but verifiable opinion still has gaps.
    if not row["verifiable"] or row["status"] != "OBSERVED" or row["missing"]:
        return "GAPS"
    if row["agent"] == "DEVIL":
        return "COUNTER"
    if row["agent"] in ("ATLAS", "SHIELD", "EXECUTOR", "STRATEGY"):
        return "CONDITIONS"
    return "VERIFY"


def review_focus(purposes, sections, opinions):
    """Project a single follow-up per specialist after briefing validates the round."""
    rows = {row["agent"]: row for row in opinions}
    selected = {}
    for key, section in zip(purposes, sections, strict=True):
        lead = LEADS[key]
        if (section["purpose"] != key or section["agent"] != lead
                or section["reference"] != rows[lead]["opinion_id"]):
            raise ValueError("AGENDA_INVALID")
        for name in dict.fromkeys((lead, "ATLAS", "SHIELD", *_REVIEWERS[key])):
            selected.setdefault(name, []).append(key)
    return [dict(agent=name, reference=rows[name]["opinion_id"], purposes=keys, task=_task(rows[name]))
            for name, keys in selected.items()]


def invitation(subject):
    """Only an invitation can use an unqualified 회의 to mean a direct call."""
    if subject in ("회의", "분석회의"):
        return "DIRECT" if subject == "회의" else "ASSET"
    return next((key for key, (_, pattern) in _AGENDA.items()
                 if re.fullmatch(pattern, subject.casefold())), None)


def requested(text):
    """Match explicit purpose names. A generic 회의 or 분석 is not a tag."""
    return [key for key, (_, pattern) in _AGENDA.items() if re.search(pattern, text.casefold())]


_SCHEDULE_PURPOSES = {
    "interval": "MARKET", "morning": "MARKET", "evening": "MARKET",
    "movement": "EMERGENCY", "positions": "POSITION", "weekly": "WEEKLY", "monthly": "MONTHLY",
}


def meeting_purposes(initial):
    """Read only what was recorded on the initial RESEARCH. Never infer intent from a vote."""
    if "purpose" in initial:
        key = initial["purpose"]
        if type(key) is not str or key not in PURPOSES or "schedule_topics" in initial:
            raise ValueError("AGENDA_INVALID")
        return [key]
    if "schedule_topics" not in initial:
        return []
    topics = initial["schedule_topics"]
    if (initial.get("source") != "BYBIT" or type(topics) is not list or not topics
            or any(type(k) is not str or k not in _SCHEDULE_PURPOSES for k in topics)
            or len(set(topics)) != len(topics)):
        raise ValueError("AGENDA_INVALID")
    selected = {_SCHEDULE_PURPOSES[k] for k in topics}
    return [key for key in PURPOSES if key in selected]
