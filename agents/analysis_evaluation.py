"""Compact, offline forecast diagnostics for the private analysis workspace."""
from collections import Counter
from math import fsum, isclose
from types import MappingProxyType

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, validate_candles
from agents.paper_room import replay
from agents.paper_room_advisors import CLASSES, EXIT_OFFSET, FEATURES, HISTORY, TRAIN_BARS, label
from agents.paper_room_daily import DAY_BARS, DailyModels
from agents.paper_room_delayed import historical
from agents.paper_room_minutes import checked_discussion, verify_rule_meeting
from agents.paper_room_rule_evidence import verify_rule_evidence
from agents.paper_room_scoring import PairedScores
from agents.paper_room_vote_bounds import joint_vote_limits


def _pool(groups, name):
    """Pool disjoint groups by scored prediction count."""
    samples = [g["agents"][name] for g in groups]
    n = sum(s["scored"] for s in samples)

    def mean(key):
        if not n:
            return None
        return fsum(s["scored"] * s[key] for s in samples if s["scored"]) / n

    return dict(scored=n, directional=sum(s["directional"] for s in samples),
                brier=mean("brier"), frequency_brier=mean("frequency_brier"))


# The three additive terms of multiclass Brier loss. Compare the model
# and its issuance-time reference on exactly the same scored observations.
def class_errors(score, groups, references):
    n = score["scored"]
    if sum(map(len, groups.values())) != n:
        raise ValueError("FORECAST_SAMPLE_MISMATCH")
    if not n:
        return None
    profile = score["forecast_profile"]
    result = {}
    for i, side in enumerate(CLASSES):
        result[side] = dict(
            mean_probability=profile["mean_probabilities"][side],
            mean_reference=profile["mean_reference"][side],
            observed_frequency=profile["observed_frequencies"][side],
            brier=fsum((p[side] - int(y == side))**2
                       for samples in groups.values() for y,p in samples) / n,
            frequency_brier=fsum((references[digest][i] - int(y == side))**2
                                 for digest,samples in groups.items() for y,_ in samples) / n,
        )
    _check_loss_terms(score, result)
    return result


def _check_loss_terms(score, errors):
    for key in ("brier", "frequency_brier"):
        if not isclose(fsum(row[key] for row in errors.values()), score[key],
                       rel_tol=0, abs_tol=1e-12):
            raise ValueError("FORECAST_CLASS_LOSS_MISMATCH")


def _pooled_errors(periods, grids, name, total):
    n = total["scored"]
    if not n:
        return None
    fits = [p["agents"][name] for p in periods if p["agents"][name]["scored"]]
    offsets = [g["agents"][name] for g in grids if g["agents"][name]["scored"]]
    result = {}
    for side in CLASSES:
        result[side] = {
            key: fsum(a["scored"] * a["class_errors"][side][key] for a in fits) / n
            for key in fits[0]["class_errors"][side]
        }
        # The delayed replay partitions the same observations by start offset.
        for key, field in (("mean_probability", "mean_probabilities"),
                           ("mean_reference", "mean_reference"),
                           ("observed_frequency", "observed_frequencies")):
            check = fsum(a["scored"] * a["forecast_profile"][field][side] for a in offsets) / n
            if not isclose(check, result[side][key], rel_tol=0, abs_tol=1e-12):
                raise ValueError("FORECAST_CLASS_MEAN_MISMATCH")
    _check_loss_terms(total, result)
    return result


def _record_directions(directions, vote):
    """Measure each direction against the strongest rival on the same bar."""
    probabilities = vote["probabilities"]
    if probabilities is None:
        return
    for side, row in directions.items():
        probability = probabilities[side]
        lead = probability - max(probabilities[k] for k in CLASSES if k != side)
        bound = row["bound"]
        if bound and (probability * 10000 > bound["probability_bp"]
                      or lead * 10000 > bound["lead_bp"]):
            raise ValueError("FORECAST_BOUND_MISMATCH")
        row["votes"] += int(vote["decision"] == side)
        if row["peak_probability"] is None or probability > row["peak_probability"]:
            row["peak_probability"] = probability
        if row["peak_lead"] is None or lead > row["peak_lead"]:
            row["peak_lead"] = lead


_BALLOTS = ("LONG", "SHORT", "NEUTRAL_CLASS", "WEAK_LONG", "WEAK_SHORT")
_SHORTFALLS = ("probability_only", "lead_only", "both")


def _ballot(vote):
    """Explain an already verified vote, before looking at its outcome."""
    if vote["probabilities"] is None:
        return None, None
    if vote["reason"] == "DIRECTIONAL":
        return vote["decision"], None
    if vote["reason"] == "NEUTRAL_CLASS":
        return "NEUTRAL_CLASS", None
    probabilities = vote["probabilities"]
    first, second, _ = sorted(CLASSES, key=probabilities.get, reverse=True)
    low = probabilities[first] < .50
    narrow = probabilities[first] - probabilities[second] < .10
    if vote["reason"] != "WEAK_MARGIN" or first == "WAIT" or not (low or narrow):
        raise ValueError("FORECAST_ABSTENTION_MISMATCH")
    reason = "both" if low and narrow else "probability_only" if low else "lead_only"
    return "WEAK_" + first, reason


def _vote_outcomes(agent, counts):
    """Reconcile the decision rows and observed classes on scored windows only."""
    n = agent["scored"]
    rows = {kind: {side: counts[kind, side] for side in CLASSES} for kind in _BALLOTS}
    shortfalls = {key: counts[key] for key in _SHORTFALLS}
    totals = {key: sum(row.values()) for key, row in rows.items()}
    if (sum(totals.values()) != n or totals["LONG"] + totals["SHORT"] != agent["directional"]
            or totals["WEAK_LONG"] + totals["WEAK_SHORT"] != sum(shortfalls.values())):
        raise ValueError("FORECAST_BALLOT_MISMATCH")
    if not n:
        return None
    for side in CLASSES:
        observed = sum(row[side] for row in rows.values()) / n
        if not isclose(observed, agent["class_errors"][side]["observed_frequency"],
                       rel_tol=0, abs_tol=1e-12):
            raise ValueError("FORECAST_BALLOT_OUTCOME_MISMATCH")
    return dict(rows=rows, shortfalls=shortfalls)


_RULE_STOPS = ("NO_CONSENSUS", "VOLATILITY_VETO", "VOLUME_UNCONFIRMED")
_REVIEWS = ("CONFIRMED", "ZERO_SUPPORT", "ONE_SUPPORT", "DISAGREEMENT", "INCOMPLETE_EVIDENCE")


def _record_review(counts, meeting, discussion, excluded, outcome):
    """Partition by the rule result first, then the verified panel reason."""
    verify_rule_meeting(meeting)
    side = meeting["verdict"]
    if side == "WAIT":
        counts[meeting["review"], outcome] += 1
        return
    reason = discussion["reason"]
    support = sum(v["decision"] == side for v in discussion["votes"])
    if side in excluded:
        if support >= 2:
            raise ValueError("FORECAST_SUPPORT_BOUND_MISMATCH")
        counts[side, "excluded"] += 1
    if reason == "NO_CONFIRMATION" and support < 2:
        reason = "ONE_SUPPORT" if support else "ZERO_SUPPORT"
    if reason not in _REVIEWS or (reason == "CONFIRMED") != (discussion["decision"] == side):
        raise ValueError("FORECAST_REVIEW_MISMATCH")
    counts[side, reason, outcome] += 1


def _review_summary(counts, outcomes):
    totals = Counter()
    stops = {}
    for key in _RULE_STOPS:
        row = {k: counts[key, k] for k in CLASSES}
        stops[key] = sum(row.values())
        totals.update(row)
    proposals = {}
    for side in ("LONG", "SHORT"):
        reviews = {reason: {k: counts[side, reason, k] for k in CLASSES} for reason in _REVIEWS}
        for row in reviews.values():
            totals.update(row)
        proposals[side] = dict(reviews=reviews, excluded=counts[side, "excluded"])
    if totals != Counter(outcomes):
        raise ValueError("FORECAST_PROPOSAL_OUTCOME_MISMATCH")
    return dict(stops=stops, proposals=proposals)


def _fit_diagnostics(rows, count, run, pooled):
    """Recheck ballots by training period against the frozen seven-grid replay."""
    # DailyModels reuses the replay's cached fits. Do not touch live models
    # or update the trading book. The final fit can be entirely pending.
    steps = replay(rows[TRAIN_BARS-HISTORY+1:TRAIN_BARS+count], trace=True)["timeline"]
    daily = DailyModels.from_history(rows[:TRAIN_BARS]).bind(rows[TRAIN_BARS-HISTORY+1:])
    if len(daily.panels) != run["daily_fits"]:
        raise ValueError("INVALID_FIT_COUNT")
    rows = tuple(MappingProxyType(row) for row in rows)
    periods = []
    combined_ballots = {name: Counter() for name in FEATURES}
    combined_reviews = Counter()
    for offset in range(0, count, DAY_BARS):
        start = TRAIN_BARS + offset
        stop = min(start + DAY_BARS, TRAIN_BARS + count)
        panel = daily.panel_for(rows[start]["timestamp_ms"])
        original = run["fit_limits"][offset//DAY_BARS]
        cutoff = rows[start-1]["timestamp_ms"]
        if (original["training_sha256"] != panel.training_sha256
                or original["trained_through_ms"] != cutoff
                or any(m.trained_through_ms != cutoff for m in panel.models)):
            raise ValueError("INVALID_FIT_WINDOW")
        limits = joint_vote_limits(panel)
        directions = {
            name: {side: dict(bound=limits["bounds"][name][side], votes=0,
                              peak_probability=None, peak_lead=None)
                   for side in ("LONG", "SHORT")}
            for name in FEATURES
        }
        outcomes = Counter()
        reviews = Counter()
        scores = PairedScores(daily.references)
        reasons = {name: Counter() for name in FEATURES}
        ballots = {name: Counter() for name in FEATURES}
        for i in range(start, stop):
            window = rows[i-HISTORY+1:i+1]
            # Reconstruct the same close through the existing checked paths.
            # The registered delayed replay and its source digests stay frozen.
            step = steps[i-TRAIN_BARS]
            if step["bar_open_ms"] != rows[i]["timestamp_ms"]:
                raise ValueError("FORECAST_MEETING_MISMATCH")
            rule = step["meeting"]
            verify_rule_evidence(rule["analysis"], window)
            discussion = checked_discussion(panel, window, rule)
            votes = discussion["votes"]
            for vote in votes:
                name = vote["agent"]
                _record_directions(directions[name], vote)
                reasons[name][vote["reason"]] += 1
            outcome = label(rows, i+1)
            _record_review(reviews, rule, discussion, limits["excluded_consensus"], outcome)
            outcomes[outcome] += 1
            for vote in votes:
                kind, shortfall = _ballot(vote)
                if kind:
                    counts = ballots[vote["agent"]]
                    counts[kind, outcome] += 1
                    if shortfall:
                        counts[shortfall] += 1
            scores.add(dict(votes=votes, training_sha256=panel.training_sha256), outcome)
        agents = {}
        for name, score in scores.report().items():
            agents[name] = {key: score[key] for key in ("scored", "directional", "brier", "frequency_brier")}
            agents[name]["reasons"] = dict(reasons[name])
            agents[name]["directions"] = directions[name]
            agents[name]["class_errors"] = class_errors(score, scores.samples[name], daily.references)
            agents[name]["vote_outcomes"] = _vote_outcomes(agents[name], ballots[name])
            combined_ballots[name].update(ballots[name])
            if score["directional"] != sum(d["votes"] for d in directions[name].values()):
                raise ValueError("FORECAST_DIRECTION_MISMATCH")
        combined_reviews.update(reviews)
        periods.append(dict(first_close_ms=rows[start]["timestamp_ms"]+INTERVAL_MS,
                            last_close_ms=rows[stop-1]["timestamp_ms"]+INTERVAL_MS,
                            trained_through_ms=cutoff, windows=stop-start, agents=agents,
                            outcomes={k: outcomes[k] for k in CLASSES},
                            meeting_review=_review_summary(reviews, outcomes),
                            excluded_consensus=limits["excluded_consensus"]))

    grids = run["timing_sensitivity"]["grids"]
    for outcome in CLASSES:
        if sum(p["outcomes"][outcome] for p in periods) != sum(g["class_counts"][outcome] for g in grids):
            raise ValueError("FORECAST_OUTCOME_MISMATCH")
    for name, total in pooled.items():
        combined = _pool(periods, name)
        for key, value in combined.items():
            if value != total[key] and (value is None or total[key] is None or
                    not isclose(value, total[key], rel_tol=0, abs_tol=1e-12)):
                raise ValueError("FORECAST_SCORE_MISMATCH")
    return periods, combined_ballots, combined_reviews


def evaluate(rows, *, now):
    # A delayed forecast uses the opens at i+2 and i+8. Require a mature
    # observation at every offset, including the last one.
    pending = EXIT_OFFSET + 1
    validate_candles(rows, now=now, min_bars=TRAIN_BARS + pending + EXIT_OFFSET)
    run = historical(rows)
    timing = run["timing_sensitivity"]
    groups = timing["grids"]
    count = len(rows) - TRAIN_BARS - pending
    if (timing["stride_bars"] != EXIT_OFFSET or len(groups) != EXIT_OFFSET
            or any(g["offset_bars"] != i or g["windows"] != len(range(i, count, EXIT_OFFSET))
                   for i, g in enumerate(groups))):
        raise ValueError("INVALID_FORECAST_GRID")
    pooled = {name: _pool(groups, name) for name in FEATURES}
    for name, result in pooled.items():
        result["positive_grids"] = timing["sensitivity"][name]["positive_grids"]
    # Retain per-offset pairs for inspection. No account data, weights or raw bars.
    offsets = [
        dict(offset=g["offset_bars"], windows=g["windows"],
             agents={name: {key: g["agents"][name][key]
                            for key in ("scored", "brier", "frequency_brier")}
                     for name in FEATURES})
        for g in groups
    ]
    periods, ballots, reviews = _fit_diagnostics(rows, count, run, pooled)
    for name, total in pooled.items():
        total["class_errors"] = _pooled_errors(periods, groups, name, total)
        total["vote_outcomes"] = _vote_outcomes(total, ballots[name])
    outcomes = {k: sum(g["class_counts"][k] for g in groups) for k in CLASSES}
    return dict(input_sha256=run["input_sha256"], bars=len(rows), daily_fits=run["daily_fits"],
                first_close_ms=rows[TRAIN_BARS]["timestamp_ms"] + INTERVAL_MS,
                last_close_ms=rows[-pending-1]["timestamp_ms"] + INTERVAL_MS,
                windows=count, pending=pending, agents=pooled, offsets=offsets,
                periods=periods,
                outcomes=outcomes, meeting_review=_review_summary(reviews, outcomes),
                historical_only=True, validated_edge=False, used_for_book=False, orders_enabled=False)
