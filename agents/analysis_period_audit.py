"""KST price reports over the full, verified audit history. No ledger or trading access."""
from collections import Counter

from agents.analysis_audit_stats import statistics
from agents.analysis_schedule_timing import _kst


def period_summary(records, start, end, cutoff):
    """Count matured subjects separately from windows and directional ballots.

    A scheduler run must validate even a receipt committed after the cutoff.
    Its earlier forecast was already due, but its result cannot enter this report.
    """
    graded = []
    complete, due = Counter(), Counter()
    for row in records:
        if (row["status"] not in ("SCORED", "READY") or row["end_ms"] >= cutoff
                or not start <= _kst(row["end_ms"]) < end):
            continue
        kind = "RESEARCH" if row["kind"] == "REVISE" else row["kind"]
        if row["status"] == "SCORED" and row["recorded_ms"] < cutoff:
            graded.append(row)
            complete[kind] += 1
        else:
            due[kind] += 1

    counts = ""
    if complete or due:
        groups = (("SUBMIT", "7인 제출"), ("RESEARCH", "15인 분석"), ("REVIEW", "검토"))
        counts = "평가 완료/미평가(건) · " + " · ".join(
            f"{label} {complete[key]}/{due[key]}" for key, label in groups)

    # statistics() keeps the first ballot per role and window, with REVIEW
    # contributing a price interval but no second vote from its participants.
    stats = statistics(graded)
    hits, samples = Counter(), Counter()
    for agent in stats["agents"]:
        hits[agent["group"]] += agent["hits"]
        samples[agent["group"]] += agent["samples"]
    votes = "방향 표본 없음"
    if samples.total():
        split = " · ".join(f"{label} {hits[key]}/{samples[key]}표" if samples[key] else f"{label} 표본 없음"
                           for key, label in (("V26", "7인"), ("TEAM", "15인")))
        votes = f"방향 적중 {hits.total()}/{samples.total()}표 ({split})"
    return dict(windows=stats["windows"], overlaps=stats["overlaps"], counts=counts, votes=votes,
                last=max((r["audit_seq"] for r in graded), default=None))
