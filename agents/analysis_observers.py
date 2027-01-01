"""Read-only, venue-specific summaries of local paper observer evidence."""
from collections import Counter, deque
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from itertools import groupby
import json
import logging
from math import isclose
from pathlib import Path
import sqlite3

from agents.analysis_evaluation import class_errors
from agents.analysis_rule_direction import rule_direction
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, read_history
from agents.ohlcv_indicators_v225 import PROVIDERS
from agents.paper_room import INITIAL_EQUITY, LOOKBACK, POLICY
from agents.paper_room_attribution import _accumulate, _bucket, closed_totals
from agents.paper_room_audit import ANALYSIS_CHART_BARS as CHART_BARS, audit, watch_inputs
from agents.paper_room_checkpoint import SessionPrefix
from agents.paper_room_checks import news_coverage_status
from agents.paper_room_daily import DailyModels
from agents.paper_room_advisors import CLASSES, EXIT_OFFSET, FEATURES, LABEL_BAND, label
from agents.paper_room_forward_votes import summarize
from agents.paper_room_observer import encode, file_identity
from agents.paper_room_poll_health import COVERAGE_SECONDS
from agents.paper_room_proposal import explain_proposal
from agents.paper_room_signal_skill import EXCLUSIONS, SPAN
from agents.paper_room_timing import slot_ms


def _news_evidence(result):
    """Keep poll availability separate from the last immutable headline list."""
    health = result["poll_health"]
    history = result["news_health"]
    committed = dict(observed_utc=result["latest_utc"],
                     healthy_sources=history["coverage"]["latest_healthy_sources"],
                     total=history["latest_articles"], new=history["latest_new"],
                     revised=history["latest_revised"])
    return dict(status=news_coverage_status(health), sources=health["latest_news_status"],
                committed=committed, used_for_decisions=False)


def _recent_closes(result):
    """Last two hours of reconciled closes, omitting warm-up and future slots."""
    history, _, receipts = result["_evidence"]
    start = max(LOOKBACK - 1, len(history) - 24)
    return [dict(close_ms=history[i]["timestamp_ms"] + INTERVAL_MS, direct=i in receipts)
            for i in range(start, len(history))]


def _backfill_summary(result):
    """Match missing direct closes to failed poll slots, without inferring a cause."""
    history, _, receipts = result["_evidence"]
    # Audit orders receipts by candle and polls by time. Consume both once.
    # Failure retries in a single slot still describe just one missing close.
    slots = (slot_ms(when) for when, ok in result["_poll_timeline"] if not ok)
    failures = (slot for slot, _ in groupby(slots))
    failed = next(failures, None)
    ranges = bars = with_failure = 0
    latest = longest = previous = None
    for index, (received, _) in receipts.items():
        if previous is not None and index > previous + 1:
            first = history[previous + 1]["timestamp_ms"] + INTERVAL_MS
            last = history[index - 1]["timestamp_ms"] + INTERVAL_MS
            size = index - previous - 1
            hits = 0
            while failed is not None and failed <= last:
                if failed >= first:
                    hits += 1
                failed = next(failures, None)
            ranges += 1
            bars += size
            with_failure += hits
            latest = dict(first_close_ms=first, last_close_ms=last, bars=size,
                          with_failure=hits, without_failure=size-hits,
                          received_utc=received.astimezone(timezone.utc).isoformat())
            if longest is None or size >= longest["bars"]:
                longest = latest
        previous = index
    if bars != result["backfilled"] or not 0 <= with_failure <= bars:
        raise ValueError("BACKFILL_COUNT_MISMATCH")
    return dict(ranges=ranges, with_failure=with_failure, without_failure=bars-with_failure,
                latest=latest, longest=longest)


def _attempt_timing(receipts, index, open_ms):
    """Compare receipt of the signal bar with the hypothetical next open."""
    signal = receipts[index-1][0] if index-1 in receipts else None
    price = receipts[index][0] if index in receipts else None
    opening = datetime.fromtimestamp(open_ms // 1000, timezone.utc)
    lag = (signal - opening) // timedelta(microseconds=1) if signal else None
    if lag is not None and not 0 <= lag < INTERVAL_MS * 1000:
        raise ValueError("MISALIGNED_SIGNAL_RECEIPT")
    # Price evidence is collected after the attempted fill bar closes.
    interval = timedelta(milliseconds=INTERVAL_MS)
    if price and not interval <= price - opening < 2 * interval:
        raise ValueError("MISALIGNED_PRICE_RECEIPT")
    return dict(signal_recovered=signal is None, price_recovered=price is None,
                signal_observed_utc=signal.astimezone(timezone.utc).isoformat() if signal else None,
                price_observed_utc=price.astimezone(timezone.utc).isoformat() if price else None,
                signal_lag_us=lag)


def _position_counts(steps, receipts, first, last):
    """Use bar indices from the entry signal through the last audited bar or sale."""
    gaps = sum(i not in receipts for i in range(first-1, last+1))
    rejected = 0
    for i in range(first+1, last+1):
        event = steps[i-LOOKBACK+1]["execution"]
        if event and event["intent"]["side"] == "SELL" and event["status"] != "FILLED":
            rejected += 1
    return dict(rejected_exits=rejected, recovered_bars=gaps)


def _exit_review(result, first, last, rejected, sale=None):
    """Reconcile the first exit signal's mark to the latest mark or actual paper sale."""
    history, steps, receipts = result["_evidence"]
    # A rejected sale retries on every following bar without replacing the
    # initial reason. A filled sale uses the open after its final signal.
    trigger = last - rejected - int(sale is not None)
    if trigger < first:
        raise ValueError("MISALIGNED_EXIT_SIGNAL")
    intent = steps[trigger-LOOKBACK+1]["next_intent"]
    final = sale["intent"] if sale else steps[-1]["next_intent"]
    if not intent or intent["side"] != "SELL" or intent["reason"] != final["reason"]:
        raise ValueError("MISALIGNED_EXIT_SIGNAL")
    buy = steps[first-LOOKBACK+1]["execution"]["fill"]
    quantity = buy["quantity"]
    close = history[trigger]["close"]
    initial = (close - buy["fill_price"]) * quantity - buy["fee"]
    if sale:
        fill = sale["fill"]
        end_price = fill["reference_price"]
        cost = fill["fee"] + fill["spread_cost"] + fill["slippage_cost"]
        expected = sale["realized_pnl"]
    else:
        end_price = history[last]["close"]
        cost = None
        expected = result["risk_checks"]["settlement"]["unrealized"]
    move = (end_price - close) * quantity
    if not isclose(initial + move - (cost or 0.), expected, rel_tol=1e-12, abs_tol=1e-8):
        raise ValueError("EXIT_RECONCILIATION_MISMATCH")
    return dict(close_ms=history[trigger]["timestamp_ms"]+INTERVAL_MS,
                recovered=trigger not in receipts, close=close, unrealized=initial,
                price_move=move, exit_cost=cost)


def _closed_trades(result):
    """Bound the displayed history, never the reconciliation or the paired entry lookup."""
    history, steps, receipts = result["_evidence"]
    start = history[0]["timestamp_ms"]
    recent = deque(maxlen=8)
    recovered = 0
    groups = {}

    def visit(entry, sale, parts):
        nonlocal recovered
        first = (entry["timestamp_ms"] - start) // INTERVAL_MS
        last = (sale["timestamp_ms"] - start) // INTERVAL_MS
        counts = _position_counts(steps, receipts, first, last)
        # One actual close per round trip, including retries. Count gaps
        # over the whole position, even when both fills had direct receipts.
        has_gap = counts["recovered_bars"] > 0
        recovered += int(has_gap)
        reason = sale["intent"]["reason"]
        if reason not in ("TIME_LIMIT", "STOP", "TAKE", "OPPOSING_CONSENSUS",
                          "VOLATILITY_VETO", "DAILY_STOP", "DRAWDOWN_HALT"):
            raise ValueError("INVALID_EXIT_REASON")
        key = (reason, has_gap)
        if key not in groups:
            groups[key] = dict(_bucket(), reason=reason, recovered=has_gap, net_losses=0)
        _accumulate(groups[key], parts)
        groups[key]["net_losses"] += int(parts["net_pnl"] < 0)
        recent.appendleft(dict(entry_ms=entry["timestamp_ms"], exit_ms=sale["timestamp_ms"],
                               entry_price=entry["fill"]["fill_price"], exit_price=sale["fill"]["fill_price"],
                               entry_open=entry["fill"]["reference_price"], exit_open=sale["fill"]["reference_price"],
                               quantity=sale["fill"]["quantity"], reason=sale["intent"]["reason"],
                               exit_review=_exit_review(result, first, last, counts["rejected_exits"], sale),
                               held_bars=last-first, **counts, **parts))

    events = (step["execution"] for step in steps if step["execution"])
    total, pending = closed_totals(events, result["summary"], visit)
    for trade in recent:
        for leg in ("entry", "exit"):
            stamp = trade[leg+"_ms"]
            trade[leg+"_timing"] = _attempt_timing(receipts, (stamp-start)//INTERVAL_MS, stamp)
    costs = result["risk_checks"]["settlement"]
    for key, field, source in (("fees","fee","fees"), ("spread_cost","spread_cost","spread"),
                               ("slippage_cost","slippage_cost","slippage")):
        if not isclose(total[key]+pending.get(field, 0.), costs[source], rel_tol=1e-12, abs_tol=1e-8):
            raise ValueError("CLOSED_TRADE_COST_MISMATCH")
    for field, amount in total.items():
        if not isclose(sum(group[field] for group in groups.values()), amount,
                       rel_tol=1e-12, abs_tol=1e-8):
            raise ValueError("CLOSED_TRADE_GROUP_MISMATCH")
    return dict(totals=total, with_recovery=recovered, recent=list(recent),
                by_exit=[groups[key] for key in sorted(groups)])


def _ledger(result):
    """Project only reconciled simulation totals and bounded fill details."""
    history, steps, receipts = result["_evidence"]
    summary, risk = result["summary"], result["risk_checks"]
    latest = steps[-1]
    # A price can come from a recovery even if the preceding signal was
    # observed directly, and vice versa. Flag both cases separately.
    recent = []
    levels = risk["levels"]
    protection = levels["protection"]
    entry = None
    if protection:
        # The entry bar counts as held. The recent attempts below may have
        # already dropped the entry and earlier rejected exits.
        first = len(history) - protection["held_bars"]
        bar = history[first]
        if bar["timestamp_ms"] != protection["entry_ms"]:
            raise ValueError("MISALIGNED_ENTRY_BAR")
        entry = dict(open_ms=protection["entry_ms"], price=protection["entry_price"],
                     reference_price=bar["open"], timing=_attempt_timing(receipts, first, bar["timestamp_ms"]),
                     held_bars=protection["held_bars"],
                     **_position_counts(steps, receipts, first, len(history)-1))
        if latest["next_intent"] and latest["next_intent"]["side"] == "SELL":
            entry["exit_review"] = _exit_review(result, first, len(history)-1, entry["rejected_exits"])
    for i in range(len(steps)-1, -1, -1):
        event = steps[i]["execution"]
        if event is None:
            continue
        intent, fill = event["intent"], event.get("fill")
        index = i + LOOKBACK - 1
        recent.append(dict(open_ms=event["timestamp_ms"], side=intent["side"],
                           reason=intent["reason"], status=event["status"],
                           **_attempt_timing(receipts, index, event["timestamp_ms"]),
                           price=fill["fill_price"] if fill else None,
                           quantity=fill["quantity"] if fill else None,
                           fee=fill["fee"] if fill else None))
        if len(recent) == 8:
            break
    pending = latest["next_intent"]
    return dict(initial=INITIAL_EQUITY, equity=summary["marked_equity"],
                quantity=summary["open_quantity"], entry=entry, close=history[-1]["close"],
                costs=risk["settlement"], levels=levels, drawdown_pct=summary["max_drawdown_pct"],
                buys=risk["buys"], sells=risk["sells"], rejected=risk["rejected"],
                guard=risk["active_guard"], guarded_bars=risk["guarded_bars"],
                checked_bars=risk["checked_bars"], pending=pending["side"] if pending else None,
                reason=latest["reason"], recent=recent, closed=_closed_trades(result),
                limits={k:POLICY[k] for k in ("drawdown","daily_loss","max_holding_bars","stop","take")})


def _delayed_run(run):
    """Only aggregate results, never individual model records or position plans."""
    summary = run["summary"]
    attribution = run["closed_attribution"]
    return dict(closed=summary["closed_trades"], open=bool(summary["open_quantity"]),
                closed_with_gaps=attribution["with_gaps"],
                closed_coverage={key:{k:attribution["coverage"][key][k] for k in ("closed","realized_pnl")}
                                 for key in ("direct","other_gap","recovered_fill")},
                closed_parts={k:attribution["totals"][k] for k in
                              ("signal_move","entry_wait","exit_wait","retry_move","fees","spread","slippage")},
                costs=run["settlement"]["total"], realized=run["settlement"]["realized"],
                unrealized=run["settlement"]["unrealized"], drawdown_pct=summary["max_drawdown_pct"],
                candidates=run["candidates"], vetoes=run["model_vetoes"],
                unrecorded_candidates=run["unrecorded_candidates"],
                recovered=run["reconstructed_attempts"], pending=bool(run["pending"]),
                failures=run["failures"])


def _closed_cost_change(base, stress):
    """Compare aggregate closed results. Cumulative costs also include open entries."""
    if not base["closed"] or not stress["closed"]:
        return None
    def settled(run):
        parts = run["closed_parts"]
        gross = sum(parts[k] for k in ("signal_move","entry_wait","exit_wait","retry_move"))
        costs = sum(parts[k] for k in ("fees","spread","slippage"))
        if not isclose(gross-costs,run["realized"],rel_tol=1e-12,abs_tol=1e-8):
            raise ValueError("CLOSED_COST_MISMATCH")
        return dict(gross=gross,costs=costs,realized=run["realized"])

    before, after = settled(base), settled(stress)
    return {key:after[key]-before[key] for key in before}


def _delayed_pair(pair):
    """Keep the original signed comparisons and partition only settled control trades."""
    rules = _delayed_run(pair["rules"])
    # ControlOutcomes independently follows the receipt span for each round trip.
    coverage = rules["closed_coverage"]
    gap = pair["control_outcomes"]["gap"]
    if (gap["closed"] != rules["closed_with_gaps"]
            or not isclose(gap["realized_pnl"], coverage["other_gap"]["realized_pnl"]
                           + coverage["recovered_fill"]["realized_pnl"], rel_tol=1e-12, abs_tol=1e-8)):
        raise ValueError("DELAYED_CONTROL_GAP_MISMATCH")
    return dict(rules=rules, reviewed=_delayed_run(pair["reviewed"]),
                realized_increment_usdt=pair["realized_increment_usdt"],
                increment_pct_points=pair["increment_pct_points"],
                control_outcomes={group:{k:pair["control_outcomes"][group][k]
                                         for k in ("closed","realized_pnl")}
                                  for group in ("confirmed","vetoed","gap")})


def _price_window(history, signal):
    first, last = history[signal+1], history[signal+EXIT_OFFSET]
    return dict(start_ms=first["timestamp_ms"], end_ms=last["timestamp_ms"],
                start_open=first["open"], end_open=last["open"],
                move_pct=100*(last["open"]/first["open"]-1), target=label(history, signal))


def _check_latest_window(recent, last):
    """Reconcile the displayed prices with the journal's original scored outcome."""
    if not recent and last is None:
        return
    if not recent or not last:
        raise ValueError("FORWARD_WINDOW_MISMATCH")
    row = recent[0]
    expected = dict(signal_ms=row["close_ms"]-INTERVAL_MS, recorded_utc=row["recorded_utc"],
                    observed_utc=row["observed_utc"], decisions=row["decisions"])
    for key in ("start_ms","end_ms","move_pct","target"):
        expected[key] = row["scored"][key]
    if any(last.get(key) != value for key,value in expected.items()):
        raise ValueError("FORWARD_WINDOW_MISMATCH")


def _matched_samples(evidence, records, review, now, gap_windows):
    """Independently match only journaled, mature, directly observed targets."""
    history, _, receipts = evidence
    groups = {name: {} for name in review["agents"]}
    counts = dict.fromkeys(review["class_counts"], 0)
    # A single missing receipt can invalidate two neighbouring score windows.
    # Count the receipt once, but retain it in each affected window's evidence.
    recovered = set()
    recent = deque(maxlen=8)
    reasons = dict(RECOVERED_SIGNAL=0, UNRECORDED_SIGNAL=0, INTERRUPTED=0)
    windows = deque(maxlen=12)
    changed = reversals = 0
    pending = awaiting = early_missing = 0
    # The first issue anchors every seventh bar, even across gaps and refits.
    for i in range(min(records), len(history), EXIT_OFFSET):
        close = history[i]["timestamp_ms"] + INTERVAL_MS
        end = i + EXIT_OFFSET + 1
        if end >= len(history):
            if i in records:
                pending += 1
            elif i == len(history)-1 and slot_ms(now) == close:
                awaiting += 1
            else:
                early_missing += 1
            continue
        gaps = [history[j]["timestamp_ms"] + INTERVAL_MS
                for j in range(i, end+1) if j not in receipts]
        if i not in records or gaps:
            reason = ("INTERRUPTED" if i in records else
                      "UNRECORDED_SIGNAL" if i in receipts else "RECOVERED_SIGNAL")
            reasons[reason] += 1
            recovered.update(gaps)
            # Capture all affected elapsed grid windows before the eight-row
            # recent list is trimmed. A price can appear in two exclusions.
            for gap in gaps:
                if gap in gap_windows:
                    gap_windows[gap].append(close)
            recent.appendleft(dict(close_ms=close, reason=reason, recovered_closes_ms=gaps,
                                   recorded_utc=records[i][0].isoformat() if i in records else None))
            continue
        issued, discussion = records[i]
        # Compare identical, fully observed samples only. The training label
        # can start before issuance and never enters the forward losses.
        training = _price_window(history, i)
        scored = _price_window(history, i+1)
        target = scored["target"]
        if training["target"] != target:
            changed += 1
            if "WAIT" not in (training["target"],target):
                reversals += 1
        windows.appendleft(dict(close_ms=close, recorded_utc=issued.isoformat(),
                                observed_utc=receipts[end][0].isoformat(),
                                decisions={v["agent"]:v["decision"] for v in discussion["votes"]},
                                training=training, scored=scored))
        counts[target] += 1
        for vote in discussion["votes"]:
            if vote["probabilities"] is not None:
                by_fit = groups[vote["agent"]]
                by_fit.setdefault(discussion["training_sha256"], []).append((target, vote["probabilities"]))
    if counts != review["class_counts"] or sum(counts.values()) != review["matured"]:
        raise ValueError("FORWARD_CLASS_MISMATCH")
    total = sum(reasons.values())
    uncertainty = review["gain_uncertainty"]
    if (review["gap"] != reasons["INTERRUPTED"]
            or review["missing"] != total - reasons["INTERRUPTED"] + early_missing
            or review["pending"] != pending or review["awaiting_record"] != awaiting
            or uncertainty["elapsed_windows"] != total + review["matured"]
            or (uncertainty["status"] == "MISSING_WINDOWS") != bool(total)):
        raise ValueError("FORWARD_COVERAGE_MISMATCH")
    _check_latest_window(windows, review["last_outcome"])
    excluded = dict(total=total, reasons=reasons, recovered_bars=len(recovered),
                    early_missing=early_missing, recent=list(recent))
    comparison = dict(changed=changed, reversals=reversals, recent=list(windows))
    return groups, excluded, comparison


def _forward_scores(review, now, evidence, records, references, gap_windows):
    """Keep the precommitted scoring grid separate from every-bar paper decisions."""
    scores = {key:review[key] for key in (
        "recorded", "matured", "pending", "gap", "missing", "awaiting_record",
        "daily_fits", "class_counts", "reference", "latest_record_utc", "forecast_timing", "orders_enabled",
        "used_for_book", "validated_edge")}
    scores.update(status="VERIFIED", checked=now.isoformat(), stride=EXIT_OFFSET,
                  label_band_pct=100*LABEL_BAND, agents={})
    samples, scores["exclusions"], scores["window_comparison"] = _matched_samples(
        evidence, records, review, now, gap_windows)
    uncertainty = review["gain_uncertainty"]
    scores["uncertainty"] = {k: uncertainty[k] for k in (
        "status", "elapsed_windows", "method", "family_coverage", "comparisons", "streams")}
    for name, agent in review["agents"].items():
        interval = None
        if uncertainty["status"] == "AVAILABLE":
            bound = uncertainty["bounds"][name]
            # The journal reports gain. The workspace consistently displays
            # model minus reference loss, so negate and reverse the endpoints.
            if (agent["scored"] != uncertainty["elapsed_windows"]
                    or not isclose(agent["frequency_brier"]-agent["brier"], bound["observed"],
                                   rel_tol=0, abs_tol=1e-12)
                    or not bound["lower"] <= bound["observed"] <= bound["upper"]):
                raise ValueError("FORWARD_INTERVAL_MISMATCH")
            interval = dict(lower=-bound["upper"], upper=-bound["lower"])
        scores["agents"][name] = dict(
            class_errors=class_errors(agent, samples[name], references), loss_interval=interval,
            scored=agent["scored"], brier=agent["brier"], frequency_brier=agent["frequency_brier"],
            ballots=review["contributions"]["ballots"][name])
    last, upcoming = review["last_outcome"], review["next_outcome"]
    scores["last"] = {k:last[k] for k in (
        "signal_ms", "recorded_utc", "start_ms", "end_ms", "observed_utc",
        "move_pct", "target", "decisions")} if last else None
    scores["next_available_ms"] = upcoming["available_after_ms"] if upcoming else None
    return scores


def _consensus_audit(evidence, records, fits):
    """Count verified meetings once, independently of the recent list and exit grid."""
    steps = evidence[1]
    limits = {fit["training_sha256"]:fit["joint_vote_limits"]["excluded_consensus"] for fit in fits}
    waits = dict(NO_CONSENSUS=0, VOLUME_UNCONFIRMED=0, VOLATILITY_VETO=0)
    sides = {side:dict(proposed=0, excluded=0, CONFIRMED=0, INCOMPLETE_EVIDENCE=0,
                       DISAGREEMENT=0, NO_CONFIRMATION=0) for side in ("LONG","SHORT")}
    for i, (_, discussion) in records.items():
        meeting = steps[i-LOOKBACK+1]["meeting"]
        side = meeting["verdict"]
        if side == "WAIT":
            waits[meeting["review"]] += 1
            continue
        # The bound can overlap any observed hold reason. Only a confirmation
        # would contradict a proven exclusion under the original fit.
        excluded = side in limits[discussion["training_sha256"]]
        reason = discussion["reason"]
        if excluded and reason == "CONFIRMED":
            raise ValueError("EXCLUDED_CONSENSUS_CONFIRMED")
        row = sides[side]
        row["proposed"] += 1
        row["excluded"] += int(excluded)
        row[reason] += 1
    return dict(WAIT=waits, **sides)


def _check_proposal_losses(scores):
    if set(scores["forecasts"]) != {*FEATURES, "mean"}:
        raise ValueError("PROPOSAL_MODEL_MISMATCH")
    for model in scores["forecasts"].values():
        loss = model["brier"]
        for key in ("frequency", "prior"):
            baseline = scores[key+"_brier"]
            if (not 0 <= loss <= 1 or not 0 <= baseline <= 1 or
                    not isclose(baseline-loss, model[key+"_minus_model"], rel_tol=0, abs_tol=1e-12)):
                raise ValueError("PROPOSAL_LOSS_MISMATCH")


def _proposal_windows(evidence, records, study, recent, entries=()):
    """Reconcile meeting details with the separate non-overlapping proposal study."""
    history, steps, receipts = evidence
    if (study["span_bars"] != SPAN or study["used_for_screen"] is not False
            or study["used_for_book"] is not False):
        raise ValueError("INVALID_PROPOSAL_STUDY")
    # Daily fits cover the full timeline. Include indirect and unrecorded
    # rule proposals after the first issue, unlike the journal-only tally.
    targets = {item["close_ms"]: item["proposal"] for item in recent}
    if len(targets) != len(recent):
        raise ValueError("PROPOSAL_WINDOW_MISMATCH")
    # Keep evolving outcomes separate from the immutable entry ballots.
    # A buy may also appear in recent. Reserve and score its window once.
    buys = [row["close_ms"] for row in entries if row["status"] == "VERIFIED"]
    for stamp in buys:
        if targets.setdefault(stamp, "LONG") != "LONG":
            raise ValueError("PROPOSAL_WINDOW_MISMATCH")
    counts = {side: Counter() for side in ("LONG", "SHORT")}
    details = {}
    reserved = None
    for i in range(min(records), len(history)):
        side = steps[i-LOOKBACK+1]["meeting"]["verdict"]
        if side == "WAIT":
            continue
        close = history[i]["timestamp_ms"] + INTERVAL_MS
        row = counts[side]
        row["proposals"] += 1
        if i not in receipts:
            row["indirect"] += 1
            continue
        # Use the close of the last reserved bar, including across a
        # change of direction or fit. A missing forecast cannot free it.
        if reserved and close <= reserved["through_ms"]:
            detail = dict(status="overlap", **reserved)
        else:
            reserved = dict(anchor_ms=close, through_ms=close+(SPAN-1)*INTERVAL_MS)
            if i not in records:
                row["unrecorded"] += 1
                continue
            if i+SPAN > len(history):
                detail = dict(status="pending", available_after_ms=reserved["through_ms"])
            elif any(j not in receipts for j in range(i+1, i+SPAN)):
                detail = dict(status="gap")
            elif any(v["probabilities"] is None for v in records[i][1]["votes"]):
                detail = dict(status="incomplete")
            else:
                # The workspace always binds training references to its daily fits.
                window = _price_window(history, i+1)
                row["hits"] += int(window["target"] == side)
                detail = dict(status="scored", window=window,
                              observed_utc=receipts[i+SPAN-1][0].isoformat())
        row[detail["status"]] += 1
        if close in targets:
            if targets[close] != side or i not in records:
                raise ValueError("PROPOSAL_WINDOW_MISMATCH")
            details[close] = detail
    for side, row in counts.items():
        result = study["sides"][side]
        if (any(row[k] != result[k] for k in ("proposals", "hits", "scored"))
                or result["excluded"] != {k: row[k] for k in EXCLUSIONS}
                or (result["scores"] is None) != (row["scored"] == 0)):
            raise ValueError("PROPOSAL_STUDY_MISMATCH")
        if row["scored"]:
            _check_proposal_losses(result["scores"])
    if len(details) != len(targets):
        raise ValueError("PROPOSAL_WINDOW_MISMATCH")
    for item in recent:
        item["assessment"] = details[item["close_ms"]]
    return [dict(close_ms=stamp, proposal="LONG", assessment=details[stamp]) for stamp in buys]


def _recent_proposals(evidence, records, models, fits):
    """Match only direct, verified directional meetings to their original daily fits."""
    history, steps, receipts = evidence
    limits = {fit["training_sha256"]:fit["joint_vote_limits"] for fit in fits}
    recent = []
    for i in reversed(records):
        meeting = steps[i-LOOKBACK+1]["meeting"]
        side = meeting["verdict"]
        if side == "WAIT":
            continue
        issued, discussion = records[i]
        stamp = history[i]["timestamp_ms"]
        panel = models.panel_for(stamp)
        review = explain_proposal(panel, stamp, issued, side, discussion)
        fit = limits[panel.training_sha256]
        traders = []
        for trader in review["traders"]:
            name, contrast = trader["agent"], trader["contrast"]
            # Only the proposal and the strongest alternative are displayed.
            # The feature vector, per-term decomposition and fit ID stay local.
            odds = {k:contrast[k] for k in ("probability","rival","rival_probability",
                    "probability_shortfall_pp","margin_shortfall_pp")} if contrast else None
            traders.append(dict(agent=name, decision=trader["decision"], reason=trader["reason"],
                                contrast=odds, bound=fit["bounds"][name][side]))
        recent.append(dict(close_ms=stamp+INTERVAL_MS, observed_utc=receipts[i][0].isoformat(),
                           recorded_utc=review["recorded_utc"], proposal=side,
                           trained_close_ms=panel.models[0].trained_through_ms+INTERVAL_MS,
                           excluded=side in fit["excluded_consensus"],
                           rules={a["agent"]:a["decision"] for a in meeting["analysis"]["agents"]},
                           decision=review["decision"], reason=review["reason"], traders=traders))
        if len(recent)==8:
            break
    return recent


def _entry_reviews(evidence, ledger, records, fits, now):
    """Join only displayed rule entries to their signal's verified, advisory vote."""
    history, steps, receipts = evidence
    # Signal close is the assumed next open, even after capacity rejection.
    # Neither the latest eight proposals nor the fill bar identifies the vote.
    stamps = {trade["entry_ms"] for trade in ledger["closed"]["recent"]}
    stamps.update(event["open_ms"] for event in ledger["recent"] if event["side"] == "BUY")
    if ledger["entry"]:
        stamps.add(ledger["entry"]["open_ms"])
    if ledger["pending"] == "BUY":
        stamps.add(history[-1]["timestamp_ms"] + INTERVAL_MS)
    limits = {fit["training_sha256"]:fit["joint_vote_limits"]["excluded_consensus"] for fit in fits}
    reviews = []
    for stamp in sorted(stamps, reverse=True):
        i = (stamp - history[0]["timestamp_ms"]) // INTERVAL_MS - 1
        if (not LOOKBACK-1 <= i < len(history) or history[i]["timestamp_ms"] + INTERVAL_MS != stamp
                or (steps[i-LOOKBACK+1]["next_intent"] or {}).get("side") != "BUY"):
            raise ValueError("MISALIGNED_ENTRY_SIGNAL")
        close = datetime.fromtimestamp(stamp//1000, timezone.utc)
        if i not in records:
            if i not in receipts:
                status = "RECOVERED"
            elif i == len(history)-1 and now < close + timedelta(milliseconds=INTERVAL_MS):
                status = "AWAITING_RECORD"
            else:
                status = "MISSING"
            reviews.append(dict(close_ms=stamp, status=status))
            continue
        issued, discussion = records[i]
        vote_details = {}
        for vote in discussion["votes"]:
            scores = vote["probabilities"]
            vote_details[vote["agent"]] = dict(reason=vote["reason"], probabilities=(
                {key: scores[key] for key in CLASSES} if scores is not None else None))
        reviews.append(dict(close_ms=stamp, status="VERIFIED", recorded_utc=issued.isoformat(),
                            lag_us=(issued-close)//timedelta(microseconds=1),
                            decision=discussion["decision"], reason=discussion["reason"],
                            vote_details=vote_details,
                            excluded="LONG" in limits[discussion["training_sha256"]],
                            votes={v["agent"]:v["decision"] for v in discussion["votes"]}))
    return reviews


def _meeting_key(history, discussion):
    # Bind the entire signed-off ballot (including the fit and peer reviews)
    # to the exact timestamped input window. Never publish a second copy.
    return sha256(encode([history[-LOOKBACK:], discussion]).encode()).hexdigest()


def ballot_version(close_ms, ballots):
    """Preserve the exact v1 wire digest, including unrounded scores and order."""
    raw = json.dumps([close_ms, ballots], allow_nan=False, separators=(",", ":")).encode()
    return sha256(raw).hexdigest()


def _ballot_window(evidence, records):
    """Keep the original rolling inputs private, including the oldest vote's seed."""
    history, steps, _ = evidence
    start = max(LOOKBACK-1, len(history)-CHART_BARS)
    ballots = []
    for i in range(start, len(history)):
        if i not in records:
            continue
        issued, discussion = records[i]
        meeting = steps[i-LOOKBACK+1]["meeting"]
        ballots.append(dict(close_ms=history[i]["timestamp_ms"]+INTERVAL_MS,
                            recorded_utc=issued.isoformat(), proposal=meeting["verdict"],
                            review=meeting["review"], decision=discussion["decision"],
                            reason=discussion["reason"], votes={
                                v["agent"]:dict(decision=v["decision"],reason=v["reason"],
                                                probabilities=v["probabilities"])
                                for v in discussion["votes"]}))
    return history[start-LOOKBACK+1:], ballots


def _journal_view(report, ledger, journal, training, now, prior_head, *, with_chart):
    # Reuse the audited bars, receipt times and poll history in this read.
    with watch_inputs(journal, training, changed="VOTE_INPUT_CHANGED") as unchanged:
        evidence = report["_evidence"]
        model = DailyModels.from_history(read_history(training)).bind(evidence[0])
        records = {}
        review = summarize(report, journal, model, now, prior_head=prior_head, records=records)
        gap_windows = {g["close_ms"]:[] for g in report.get("_chart_gaps", ())}
        scores = _forward_scores(review, now, evidence, records, model.references, gap_windows)
        current = records.get(len(evidence[0])-1)
        key = None
        if current is not None and report["source"] == PROVIDERS["bybit"]:
            key = _meeting_key(evidence[0], current[1])
        scores["entry_reviews"] = _entry_reviews(evidence, ledger, records, review["fit_scores"], now)
        scores["consensus"] = _consensus_audit(evidence, records, review["fit_scores"])
        scores["proposals"] = _recent_proposals(evidence, records, model, review["fit_scores"])
        scores["entry_assessments"] = _proposal_windows(
            evidence, records, review["signal_skill"], scores["proposals"], scores["entry_reviews"])
        scores["signal_skill"] = review["signal_skill"]
        result = review["delayed"]
        window = None
        if with_chart and report["source"] == PROVIDERS["bybit"]:
            inputs, ballots = _ballot_window(evidence, records)
            # Publish a single version with the immutable, verified window.
            # A late vote or a new close always builds a new window.
            version = ballot_version(inputs[-1]["timestamp_ms"]+INTERVAL_MS, ballots) if ballots else None
            window = inputs, ballots, gap_windows, version
        unchanged()
    view = {key:result[key] for key in (
        "first_signal_ms", "bars", "market_gaps", "missing_records", "awaiting_record",
        "minimum_closed_trades", "screen", "paper_only", "orders_enabled", "used_for_book",
        "validated_edge")}
    scenarios = {cost:_delayed_pair(result["scenarios"][cost]) for cost in ("base","double_cost")}
    view.update(status="VERIFIED", recorded=review["recorded"], checked=now.isoformat(),
                scenarios=scenarios,
                closed_cost_change={name:_closed_cost_change(scenarios["base"][name],scenarios["double_cost"][name])
                                    for name in ("rules","reviewed")})
    return view, scores, key, window, (review["recorded"], review["head_sha256"])


def _vote_tip(path):
    """Read a single committed tip for scheduling only. This never verifies a vote."""
    uri = Path(path).resolve().as_uri()+"?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
        return db.execute("SELECT n,digest,(SELECT max(stamp) FROM votes) FROM vote_head WHERE id=1").fetchone()


def _review_failure(exc):
    # Keep arbitrary payloads, exception messages and local paths out of the log.
    if isinstance(exc, ValueError) and exc.args in (
            ("VOTE_INPUT_CHANGED",), ("INVALID_VOTE_RECORD",), ("VOTE_MISMATCH",),
            ("VOTE_HISTORY_CHANGED",), ("VOTE_HISTORY_SHORTENED",), ("INCOMPLETE_VOTE_JOURNAL",)):
        return exc.args[0]
    return type(exc).__name__


class ObservationLog:
    """Remember the last accepted observation and poll history for this process."""

    def __init__(self, venue, database, polls, journal=None, training=None):
        if (journal is None) != (training is None):
            raise ValueError("INCOMPLETE_REVIEW_INPUTS")
        self.journal = journal
        self.training = training
        self.source = PROVIDERS[venue]
        self.database = database
        self.polls = polls
        self.prefix = {}
        self.checked = None

    def read(self, clock, *, with_chart=False, with_training=False, retry_poll_append=False):
        if not retry_poll_append:
            return self._read_once(clock, with_chart, with_training)

        # A collector can append between the SQLite snapshot and log replay.
        # Growth only permits a fresh audit. It never validates the first one.
        database, polls = Path(self.database), Path(self.polls)
        book = file_identity(database)
        log = file_identity(polls)
        last = self.checked

        def monotone_clock():
            nonlocal last
            now = clock()
            if last is not None and now < last:
                raise ValueError("OBSERVER_CLOCK_ROLLBACK")
            last = now
            return now

        try:
            return self._read_once(monotone_clock, with_chart, with_training, retry_vote=True)
        except ValueError as exc:
            if str(exc) not in ("POLL_LEDGER_MISMATCH", "INCOMPLETE_POLL_LEDGER",
                                "INCOMPLETE_OR_OVERSIZED_POLL", "SESSION_INPUT_CHANGED"):
                raise
            updated = file_identity(polls)
            if (updated[:2] != log[:2] or updated[2] <= log[2]
                    or file_identity(database)[:2] != book[:2]):
                raise
        return self._read_once(monotone_clock, with_chart, with_training)

    def _review(self, report, ledger, checked, prior, clock, with_chart, retry_vote):
        # The enclosing ledger and poll watches stay active through both reads.
        # Only the web monitor can retry, against a previously verified head.
        stamp = report["_evidence"][0][-1]["timestamp_ms"]
        args = report, ledger, self.journal, self.training
        eligible = (retry_vote and prior and report["poll_health"]["market_status"] == "OK"
                    and stamp + INTERVAL_MS == slot_ms(checked) and prior[0] < report["observations"])
        if eligible:
            journal = file_identity(Path(self.journal))
            training = file_identity(Path(self.training))
            before = _vote_tip(self.journal)
            eligible = before and before[:2] == prior and before[2] < stamp
        try:
            return _journal_view(*args, checked, prior, with_chart=with_chart)
        except ValueError as exc:
            # A write can invalidate an in-flight read or commit before the
            # vote snapshot with an issue time later than the initial clock.
            if not eligible or exc.args not in (("VOTE_INPUT_CHANGED",), ("INVALID_VOTE_RECORD",)):
                raise
            updated = file_identity(Path(self.journal))
            if updated[:2] != journal[:2] or file_identity(Path(self.training)) != training:
                raise
            candidate = _vote_tip(self.journal)
            if not candidate or candidate[0] != prior[0]+1 or candidate[2] != stamp:
                raise

        # Rebuild every vote, score and meeting with fresh local state. Keep
        # the old pin until the exact new head and both inputs pass all checks.
        now = clock()
        if slot_ms(now) != stamp + INTERVAL_MS:
            raise ValueError("VOTE_INPUT_CHANGED")
        result = _journal_view(*args, now, prior, with_chart=with_chart)
        if (result[-1] != candidate[:2] or file_identity(Path(self.journal)) != updated
                or file_identity(Path(self.training)) != training):
            raise ValueError("VOTE_INPUT_CHANGED")
        return result

    def _read_once(self, clock, with_chart, with_training, *, retry_vote=False):
        # One in-flight audit per venue, outside the web application's report lock.
        started = clock()
        prefix = SessionPrefix(self.prefix)
        with watch_inputs(self.database, self.polls) as unchanged:
            result = audit(self.database, poll_log=self.polls, prefix=prefix,
                           with_evidence=True, with_levels=True, with_chart=with_chart)
            if result["source"] != self.source or not result["reconciled"]:
                raise ValueError("OBSERVER_SOURCE_MISMATCH")
            health = result["poll_health"]
            latest = datetime.fromisoformat(health["last_poll_utc"])
            checked = clock()
            if checked < max(latest, started) or (self.checked and checked < self.checked):
                raise ValueError("OBSERVER_CLOCK_ROLLBACK")
            ledger = _ledger(result)
            delayed = meeting_key = ballot_window = None
            if self.journal is not None:
                try:
                    delayed, forecasts, meeting_key, ballot_window, prefix.vote_head = self._review(
                        result, ledger, checked, prefix.vote_head, clock, with_chart, retry_vote)
                except Exception as exc:
                    if isinstance(exc, ValueError) and exc.args == ("OBSERVER_CLOCK_ROLLBACK",):
                        raise
                    # A missing or invalid journal cannot replace the pinned head.
                    logging.warning("Paper forecast review unavailable (%s, %s)", self.source, _review_failure(exc))
                    delayed = {"status":"UNVERIFIED"}
                    forecasts = {"status":"UNVERIFIED"}
                finished = clock()
                if finished < checked:
                    raise ValueError("OBSERVER_CLOCK_ROLLBACK")
                checked = finished
            state = prefix.checkpoint()
            # Never forward log lines, headlines, file paths, account details or raw ledger rows.
            coverage = health["coverage_runs"]
            runs = health["failure_runs"]
            view = dict(checked=checked.isoformat(), last_poll=health["last_poll_utc"],
                        close_ms=slot_ms(datetime.fromisoformat(result["latest_utc"])),
                        observations=result["observations"], backfilled=result["backfilled"],
                        attempts=health["attempts"], failures=health["failures"],
                        incident=runs["latest"],
                        recovery=dict(total=runs["total"], same_slot=runs["same_slot"],
                                      later_slot=runs["later_slot"], last_failure_utc=health["last_failure_utc"],
                                      duplicates=health["duplicates"]),
                        market_run=coverage["market"]["bars"], news_run=coverage["news"]["bars"],
                        required_bars=coverage["required_bars"],
                        recent_closes=_recent_closes(result),
                        backfill_summary=_backfill_summary(result),
                        coverage={key: coverage[key] for key in ("market", "news")},
                        market_day=health["uninterrupted_day"], news_day=health["news_covered_day"],
                        news_evidence=_news_evidence(result),
                        rule_direction=rule_direction(result["_evidence"]),
                        ledger=ledger, paper_only=True, orders_enabled=False, used_for_decisions=False)
            if delayed is not None:
                view.update(delayed=delayed, forecasts=forecasts)
            if with_chart:
                # Compare even short and legacy books, without granting them
                # permission to supply the chart. Warm-up has no poll receipts.
                rows, _, receipts = result["_evidence"]
                start = max(0, len(rows) - 200)
                direct = sum(i in receipts for i in range(start, len(rows)))
                view["_price_window"] = (rows[start:], direct, max(0, LOOKBACK-1-start))
            if "_chart" in result:
                view["_chart"] = result["_chart"]
            elif with_chart:
                # The audit accepts old receipts for replay, but only a
                # complete Bybit window with a market clock can supply prices.
                if result["bars"] < 200:
                    view["_chart_blocker"] = "SHORT_HISTORY"
                elif self.source == PROVIDERS["bybit"]:
                    view["_chart_blocker"] = "MISSING_MARKET_CLOCK"
            if with_chart and self.source == PROVIDERS["bybit"]:
                # A short ledger can already explain part of the chart, even
                # before it has enough bars to supply prices. Exclude warm-up.
                rows = result["_evidence"][0]
                start = max(LOOKBACK - 1, len(rows) - CHART_BARS)
                view["_receipt_window"] = (rows[start:], result["_chart_gaps"])
                if ballot_window:
                    view["_ballot_window"] = ballot_window
            if ((with_training or (with_chart and "_chart" in result)) and self.source == PROVIDERS["bybit"]
                    and (delayed is None or forecasts["status"] == "VERIFIED")):
                # A clock-verified chart can support retrospective grading even
                # without daily model fitting. Keep those rows private and
                # unavailable to the fill engine and the training path.
                rows, _, receipts = result["_evidence"]
                field = "_daily_rows" if with_training else "_audit_rows"
                view[field] = (self.source, rows, dict.fromkeys(receipts))
            if meeting_key:
                view["_meeting_key"] = meeting_key
            unchanged()
        self.prefix, self.checked = state, checked
        return view


def _price_check(window, chart):
    """Check the common suffix, including pre-indicator history. Return no raw ledger rows."""
    rows, direct, warmup = window
    n = len(rows)
    candles = chart["bars"][-n:]
    if len(candles) != n:
        return None
    check = dict(bars=n, direct=direct, warmup=warmup, backfilled=n-warmup-direct,
                 source="LEDGER" if "observed_utc" in chart else "PUBLIC",
                 status="MATCHED", differences=0)
    if candles != rows:
        fields = ("timestamp_ms", "open", "high", "low", "close", "volume")
        for row, candle in zip(rows, candles):
            changed = [k for k in fields if row[k] != candle[k]]
            if changed:
                if not check["differences"]:
                    check.update(status="DIFFERENT", first_close_ms=row["timestamp_ms"] + INTERVAL_MS,
                                 fields=changed)
                check["differences"] += 1
    return check


def observation_status(view, now, *, primary=None, reference=None):
    """Publish a point-in-time comparison without changing either cached input."""
    if now < datetime.fromisoformat(view["checked"]):
        return {"status":"UNVERIFIED"}
    if view["incident"] and view["incident"]["recovery"] == "PENDING":
        status = "FAILED"
    else:
        status = "CURRENT" if view["close_ms"] == slot_ms(now) else "DELAYED"
    result = dict(view, status=status)
    # Freeze both deficits at the audited poll. Browser time and journal
    # verification time cannot extend a streak or change a day verdict.
    if "coverage" in view:
        result["coverage"] = {
            name: dict(run, remaining_bars=max(0, view["required_bars"] - run["bars"]),
                       remaining_seconds=max(0, COVERAGE_SECONDS - run["elapsed_seconds"]))
            for name, run in view["coverage"].items()
        }
    result.pop("_chart", None)
    blocker = result.pop("_chart_blocker", None)
    prices = result.pop("_price_window", None)
    if status == "CURRENT" and prices:
        if blocker:
            result["chart_reuse_blocker"] = blocker
        chart = primary if primary is not None else reference
        if chart and chart["close_ms"] == view["close_ms"]:
            check = _price_check(prices, chart)
            if check:
                result["chart_check"] = check
    result.pop("_daily_rows", None)
    result.pop("_audit_rows", None)
    window = result.pop("_receipt_window", None)
    ballot_window = result.pop("_ballot_window", None)
    if window and status == "CURRENT" and primary and primary["close_ms"] == view["close_ms"]:
        rows, gaps = window
        if rows == primary["bars"][-len(rows):]:
            result["chart_coverage"] = dict(bars=len(rows), recovered_close_ms=[g["close_ms"] for g in gaps])
            if gaps:
                result["chart_gaps"] = gaps
            if ballot_window and view["forecasts"]["status"] == "VERIFIED":
                inputs, ballots, gap_windows, version = ballot_window
                if inputs == primary["bars"][-len(inputs):]:
                    result["chart_ballots"] = ballots
                    if version:
                        result["chart_ballot_version"] = version
                    if gaps:
                        result["chart_gaps"] = [
                            dict(g, excluded_signals_ms=gap_windows[g["close_ms"]]) for g in gaps]
    key = result.pop("_meeting_key", None)
    scores = view.get("forecasts")
    if (key and status == "CURRENT" and scores and scores["status"] == "VERIFIED"
            and primary and primary["close_ms"] == view["close_ms"]
            and primary["models"] and primary["model_check"]["status"] == "VERIFIED"
            and scores["forecast_timing"]["latest"]["signal_ms"] + INTERVAL_MS == view["close_ms"]):
        same = key == _meeting_key(primary["bars"], primary["models"])
        result["chart_review"] = "MATCHED" if same else "DIFFERENT"
    return result
