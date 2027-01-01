"""Private BTC research workspace. Bybit primary, optional read-only OKX comparison."""
import argparse
from base64 import b64encode
from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from gzip import compress
from hashlib import sha256
from http.cookies import CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BufferedReader, RawIOBase
import json
import logging
from math import ceil, isfinite
import os
import re
import sqlite3
import sys
from pathlib import Path
from secrets import token_urlsafe
from threading import BoundedSemaphore, Lock, Thread
from time import monotonic

from agents import analysis_filter_registration
from agents.atlas import calculate_atr, calculate_rsi
from agents.analysis_accounts import Accounts, snapshot, snapshot_id
from agents.analysis_desk_evidence import inspect_market
from agents.analysis_audit import AuditConflict
from agents.analysis_desk_store import DeskStore
from agents.analysis_risk_policy import ReleaseDenied
from agents.analysis_paper_guard import observer_readiness
from agents.analysis_schedule import Scheduler
from agents.analysis_drawdown import drawdown_window
from agents.analysis_evaluation import evaluate
from agents.analysis_folds import chronological_screen
from agents.analysis_history import read_desktop_history
from agents.analysis_peers import Peers
from agents.analysis_sources import EARLY_END_MS, EARLY_START_MS, Sources, chart_conflict, checked_peers
from agents.analysis_market_waits import MarketWaits, chart_failure
from agents.analysis_news import NewsRequests, headline_lists
from agents.analysis_observers import ObservationLog, ballot_version, observation_status
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, read_history, validate_candles
from agents.ohlcv_indicators_v225 import PROVIDERS, completed_bars, fetch_public, indicators_from_bars
from agents.paper_room import INITIAL_EQUITY, LOOKBACK, replay
from agents.paper_room_advisors import EXIT_OFFSET, LABEL_BAND
from agents.paper_room_advisors import Advisory, TRAIN_BARS
from agents.paper_room_daily import DAY_BARS, DAY_MS
from agents.paper_room_forward_votes import RECORD_OFFSET
from agents.paper_room_minutes import checked_discussion, verify_rule_meeting
from agents.paper_room_rule_evidence import verify_rule_evidence
from agents.paper_room_workers import isolated
from agents.paper_room_proposal import explain_proposal
from agents.paper_room_vote_bounds import joint_vote_limits
from agents.paper_room_checks import verify_risk
from agents.paper_room_news import MAX_AGE, collect_news
from agents.paper_room_news_health import NewsHistory, source_states
from agents.paper_room_observer import POLL_OFFSET, check_market_status
from agents.paper_room_timing import slot_ms
from agents.paper_room_venues import compare_rule_inputs

CHART_VENUES = {"market":"bybit", "reference":"okx"}
# Only an unavailable feed can be retried early using a local receipt.
# A rejected payload or conflicting history keeps the normal schedule.
LOCAL_RECOVERY_REASONS = {"TIMEOUT", "DNS", "TLS", "NETWORK", "SERVER", "RATE_LIMIT"}
# The collector starts at +15s. Allow time for the market and RSS receipt
# to be committed before spending the first local audit of a new close.
AUDIT_OFFSET = POLL_OFFSET + 7
# A verified, waiting journal can bring one local audit forward per close.
# Leave time for the scheduled write. Public retry deadlines are independent.
AUDIT_INTERVAL = 30
WORKER_RETRY = 15
JOURNAL_SETTLE = 8
JOURNAL_CHECK_OFFSET = RECORD_OFFSET + JOURNAL_SETTLE
logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1] / "web" / "analysis"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/app.css": ("app.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/desk.js": ("desk.js", "text/javascript"),
    "/library.js": ("library.js", "text/javascript"),
    "/schedule.js": ("schedule.js", "text/javascript"),
    "/outcomes.js": ("outcomes.js", "text/javascript"),
    "/desk.css": ("desk.css", "text/css"),
    "/office.js": ("office.js", "text/javascript"),
    "/research-floor.css": ("research-floor.css", "text/css"),
    "/research-floor.js": ("research-floor.js", "text/javascript"),
    "/research-layout.js": ("research-layout.js", "text/javascript"),
    "/research-avatar.js": ("research-avatar.js", "text/javascript"),
    "/research-office.js": ("research-office.js", "text/javascript"),
    "/office_scene.js": ("../office_scene.js", "text/javascript"),
    "/account.js": ("account.js", "text/javascript"),
    "/chart.js": ("chart.js", "text/javascript"),
    "/worker.js": ("worker.js", "text/javascript"),
    "/app.webmanifest": ("app.webmanifest", "application/manifest+json"),
    "/icon-192.png": ("icon-192.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
}
SAFETY = dict(paper_only=True, orders_enabled=False, validated_edge=False,
              live_trading_approved=False)


def utc_now():
    return datetime.now(timezone.utc)


def simulation(rows, stress=False):
    result = replay(rows, stress=stress, trace=True)
    checks = verify_risk(result["timeline"], rows, stress=stress, summaries=result["summaries"])
    return dict(initial=INITIAL_EQUITY, checks=checks, summary=result["summary"],
                drawdown=drawdown_window(result),
                executions=result["executions"], costs=result["costs"],
                first=result["first_decision_bar_ms"], last=result["last_bar_ms"],
                equity=[s["marked_equity"] for s in result["summaries"]])


def chart_studies(rows):
    """Use the same fixed, trailing seed for a close across all chart ranges."""
    point_count = 12 * 12  # Twelve five-minute closes per hour, up to twelve hours.
    if len(rows) < point_count + LOOKBACK - 1:
        raise ValueError("INCOMPLETE_CHART_WINDOW")
    points = []
    for end in range(len(rows) - point_count + 1, len(rows) + 1):
        window = rows[end-LOOKBACK:end]
        rsi = calculate_rsi([r["close"] for r in window], 14)
        atr = calculate_atr(window, 14)
        if (rsi is None or atr is None or not 0 <= rsi <= 100
                or not isfinite(atr) or atr < 0):
            raise ValueError("INVALID_CHART_INDICATOR")
        points.append(dict(open_ms=window[-1]["timestamp_ms"], rsi14=rsi, atr14=atr))
    return dict(lookback=LOOKBACK, points=points, used_for_decisions=False)


def market_view(rows):
    window = rows[-LOOKBACK:]
    last = replay(window)["latest"]["meeting"]
    verify_rule_evidence(last["analysis"], window)
    verify_rule_meeting(last)
    metrics = last["analysis"]["metrics"]
    return dict(bars=rows[-200:], meeting=last, models=None, studies=chart_studies(rows),
                model_check={"status":"NOT_REQUESTED", "used_for_book":False},
                metrics={**metrics, "sma200": sum(r["close"] for r in rows[-200:])/200},
                close_ms=rows[-1]["timestamp_ms"] + INTERVAL_MS)


def overlap_with(rows, history):
    common = [row for row in rows if row["timestamp_ms"] in history]
    return len(common), bool(common) and all(history[row["timestamp_ms"]] == row for row in common)


def restore_history(view, now, history, archive, chart):
    """Bridge only a disjoint daily window using a reconciled Bybit ledger."""
    previous = next(reversed(history))
    if (previous >= chart[0]["timestamp_ms"] or not view or "_daily_rows" not in view
            or observation_status(view, now)["status"] not in ("CURRENT", "DELAYED")):
        return history, None
    source, rows, direct = view["_daily_rows"]
    if (source != PROVIDERS["bybit"] or rows[-1]["timestamp_ms"] > chart[-1]["timestamp_ms"]
            or view["close_ms"] != rows[-1]["timestamp_ms"] + INTERVAL_MS):
        return history, None
    # Replay has already checked continuity. Check both intersections in
    # full, including the current signal, before using any earlier prices.
    validate_candles(rows, now=now, min_bars=LOOKBACK)
    common, matched = overlap_with(rows, history)
    if not matched or not overlap_with(rows, {r["timestamp_ms"]:r for r in chart})[1]:
        return history, None
    if any(archive.get(r["timestamp_ms"], r) != r for r in rows):
        return history, None
    restored = dict(history)
    indirect = 0
    for index, row in enumerate(rows):
        if previous < row["timestamp_ms"] < chart[-1]["timestamp_ms"]:
            restored[row["timestamp_ms"]] = dict(row)
            indirect += index not in direct
    # The chart's signal never enters the historical inputs to its own fit.
    through = next(reversed(restored))
    if through < chart[0]["timestamp_ms"]:
        return history, None
    return restored, dict(previous_ms=previous, through_ms=through,
                          bars=len(restored)-len(history), indirect=indirect, history_overlap=common)


def advance_training(rows, advisory, history):
    """Stage a bounded, contiguous history. Publish only with the verified Bybit slot."""
    cutoff = advisory.tail[-1]["timestamp_ms"]
    if rows[-1]["timestamp_ms"] <= cutoff or not overlap_with(rows, history)[1]:
        return advisory, history
    # Both inputs are validated, ordered five-minute series. A shared, unchanged
    # interval anchors the suffix even after the original seed leaves the feed.
    through = next(reversed(history))
    combined = list(history.values()) + [dict(r) for r in rows if r["timestamp_ms"] > through]
    # The 288th post-fit signal still belongs to the old fit. The next
    # signal is the first one eligible to use the new seven-day window.
    days = (len(combined) - TRAIN_BARS - 1) // DAY_BARS
    if days > 0:
        combined = combined[days * DAY_BARS:]
        advisory = Advisory.from_history(combined[:TRAIN_BARS])
    return advisory, {r["timestamp_ms"]:r for r in combined}


def vote_diagnostics(panel, stamp, discussion):
    """Explain both directions without issuing a forecast or exposing fitted weights."""
    result = {vote["agent"]: {} for vote in discussion["votes"]}
    now = utc_now()
    for side in ("LONG", "SHORT"):
        review = explain_proposal(panel, stamp, now, side, discussion)
        for trader in review["traders"]:
            contrast = trader["contrast"]
            if contrast is None:
                continue
            row = {key: contrast[key] for key in (
                "rival", "probability_shortfall_pp", "margin_shortfall_pp")}
            # Only attribute terms after the fitted log ratio reconciles with
            # the verified probabilities. A tied maximum has no unique winner.
            terms = contrast["terms"]
            if terms:
                bias = terms["intercept"]
                if bias:
                    row["bias_for"] = side if bias > 0 else row["rival"]
                features = {k: v for k,v in terms.items() if k != "intercept" and v}
                if features:
                    peak = max(map(abs, features.values()))
                    keys = [k for k,v in features.items() if abs(v) == peak]
                    if len(keys) == 1:
                        key = keys[0]
                        row["feature"] = key
                        row["feature_for"] = side if features[key] > 0 else row["rival"]
            result[trader["agent"]][side] = row
    return result


def model_review(rows, meeting, advisory, training):
    """Require an earlier fit and a direct match to the live window before inference."""
    cutoff = advisory.tail[-1]["timestamp_ms"]
    age = rows[-1]["timestamp_ms"] - cutoff
    overlap, matched = overlap_with(rows, training)
    check = dict(trained_through_ms=cutoff, overlap=overlap, used_for_book=False)
    if age <= 0:
        return None, dict(check, status="AWAITING_BAR")
    if age > DAY_MS:
        return None, dict(check, status="EXPIRED")
    if not matched:
        return None, dict(check, status="UNMATCHED_HISTORY")
    # Only the last signal is requested. Workers do not get the whole CSV.
    window = rows[-LOOKBACK:]
    try:
        panel = isolated(advisory, window).panel
        discussion = checked_discussion(panel, window, meeting)
        limits = joint_vote_limits(advisory.panel)
        if discussion["decision"] in limits["excluded_consensus"]:
            raise ValueError("IMPOSSIBLE_MODEL_CONSENSUS")
        diagnostics = vote_diagnostics(advisory.panel, window[-1]["timestamp_ms"], discussion)
        check.update(limits=limits, diagnostics=diagnostics)
    except (ValueError, KeyError, TypeError, IndexError, ArithmeticError, AttributeError, RuntimeError, OSError):
        # The verified rule meeting remains usable without a model quorum.
        return None, dict(check, status="UNVERIFIED")
    return discussion, dict(check, status="VERIFIED")


def compare_venues(primary, reference):
    """Compare aligned windows and preserve each venue's chart provenance."""
    left, right = primary["bars"], reference["bars"]
    if (len(left) != 200 or len(right) != 200 or primary["close_ms"] != reference["close_ms"]
            or left[-1]["timestamp_ms"] + INTERVAL_MS != primary["close_ms"]
            or any(a["timestamp_ms"] != b["timestamp_ms"] for a,b in zip(left,right))):
        raise ValueError("UNALIGNED_CANDLES")
    differences = [10000 * (a["close"]/b["close"] - 1) for a,b in zip(left,right)]
    if not all(map(isfinite, differences)):
        raise ValueError("INVALID_CLOSE_COMPARISON")
    rules = compare_rule_inputs(left[-1]["timestamp_ms"], (left[-1]["close"],primary),
                                (right[-1]["close"],reference), left, right)
    changed = rules.pop("vote_differences")
    pair = dict(status="PAIRED", source="OKX", paired_bars=len(left), close_ms=primary["close_ms"],
                checked=reference["checked"], reference_close=right[-1]["close"],
                difference_bps=differences[-1], max_absolute_bps=max(map(abs,differences)),
                primary_verdict=primary["meeting"]["verdict"],
                reference_verdict=reference["meeting"]["verdict"],
                reference_review=reference["meeting"]["review"], vote_differences=changed, rules=rules,
                reference_volume_ratio=reference["meeting"]["analysis"]["metrics"]["volume_ratio"],
                used_for_decisions=False)
    if "observed_utc" in reference:
        pair["observed_utc"] = reference["observed_utc"]
    return pair


def filter_comparison(folder, protocol_digest, capture_digest, *, now_ms=None):
    """Reproduce a server-selected study once. Never publish raw pages or local paths."""
    return _filter_comparison(folder, protocol_digest, capture_digest, now_ms)[0]


def _filter_comparison(folder, protocol_digest, capture_digest, now_ms):
    from agents import paper_room_filter_trial as filters
    from agents import paper_room_trial as trial

    folder = Path(folder)
    protocol = folder / "protocol.json"
    saved = trial._read(protocol, protocol_digest, 32768)
    plan_digest = saved["plan_sha256"]
    plan = trial._verified(folder / "plan.json", plan_digest)
    if now_ms is None:
        now_ms = trial._now_ms()
    if now_ms < max(saved["registered_ms"], plan["end_exclusive_ms"]):
        raise ValueError("TRIAL_NOT_FINISHED")
    if trial._json(saved) != trial._json(filters._protocol(plan, plan_digest, saved["registered_ms"])):
        raise ValueError("FILTER_PROTOCOL_CHANGED")
    # A supplied digest alone does not establish that pages are text, or
    # that the workspace clock has reached the receipt. Check before fitting.
    capture = trial._read(folder / "archive.json", capture_digest, 8*1024*1024)
    if (type(capture["captured_ms"]) is not int or capture["captured_ms"] > now_ms
            or not isinstance(capture["pages"], list)
            or not all(isinstance(page, str) for page in capture["pages"])):
        raise ValueError("INVALID_TRIAL_CAPTURE")
    result = filters.score(folder / "plan.json", plan_digest, protocol, protocol_digest,
                           folder / "archive.json", capture_digest)
    # Bind the small browser projection to the exact full file accepted by
    # filters.restore, before removing per-case details or adding metadata.
    result["report_sha256"] = sha256(trial._json(result)).hexdigest()
    result["version_sha256"] = analysis_filter_registration.source_version(
        plan["source_sha256"] | saved["additional_source_sha256"])
    comparison = result["comparison"]
    del comparison["limitations"]
    for fold in comparison["folds"]:
        del fold["cases"]
    return result, max(result["captured_ms"], saved["registered_ms"])


def _trial_asset(trials):
    raw = json.dumps(trials, allow_nan=False, separators=(",", ":")).encode()
    return "/api/trials/" + sha256(raw).hexdigest(), raw


class Research:
    """Publish complete immutable reports. No request can supply a URL, file or model."""

    def __init__(self, history, *, public=False, compare_okx=False, compare_peers=False, research_sources=False,
                 training=None,
                 daily=False, evaluation=None, observers=None, clock=utc_now, filter_trial=None):
        if daily and training is None:
            raise ValueError("TRAINING_SEED_REQUIRED")
        self.daily = daily
        if (compare_okx or compare_peers or research_sources) and not public:
            raise ValueError("PUBLIC_READS_REQUIRED")
        self.compare_okx = compare_okx
        self.sources = (Sources(clock, depth=True, perp=True, treasury=True, bls=True, onchain=True, fx=True,
                                ecb_policy=True, broad_dollar=True)
                        if research_sources else None)
        self.peers = Peers(clock) if compare_peers else None
        self.reference = None
        self.clock = clock
        self.public = public
        self.quality = validate_candles(history, now=clock(), min_bars=TRAIN_BARS)
        self.history = {r["timestamp_ms"]: r for r in history}
        if training is None:
            training = history
        else:
            validate_candles(training, now=clock(), min_bars=TRAIN_BARS)
        self.training = {r["timestamp_ms"]: dict(r) for r in training[-TRAIN_BARS:]}
        self.advisory = Advisory.from_history(training)
        self.evaluation = None
        if evaluation is not None:
            self.evaluation = evaluate(evaluation, now=clock())
            for row in evaluation:
                stamp = row["timestamp_ms"]
                if self.history.get(stamp, row) != row or self.training.get(stamp, row) != row:
                    raise ValueError("EVALUATION_HISTORY_CONFLICT")
        self.archive = market_view(history)
        self.archive_checked = clock().isoformat()
        self.trials = [simulation(history, stress) for stress in (False, True)]
        # Both cost settings are assessed together. Keep a single copy under
        # the same digest as the two replays, never on the polling path.
        try:
            self.trials[0]["research"] = chronological_screen(history, self.trials[0])
        except ValueError as exc:
            logging.warning("Unavailable chronological screen (%s)",type(exc).__name__)
            self.trials[0]["research"] = None
        self.filter_registry = analysis_filter_registration.load()
        self.filter_requested = filter_trial is not None
        self.plain_trial = None
        if self.filter_requested:
            try:
                study, self.study_release_ms = _filter_comparison(*filter_trial, now_ms=int(clock().timestamp()*1000))
            except (ImportError, ValueError, OSError, LookupError, TypeError, ArithmeticError, RecursionError) as exc:
                logging.warning("Unavailable filter comparison (%s)", type(exc).__name__)
            else:
                self.plain_trial = _trial_asset(self.trials)
                self.trials[0]["filter_study"] = study
        self.trial_path, self.trial_bytes = _trial_asset(self.trials)
        self.latest = None
        self.news = None
        self.news_check = None
        self.news_seen = {}
        self.news_deadlines = {}
        self.lock = Lock()
        self.next_attempt = {"market": 0, "reference": 0, "news": 0}
        self.observers = {venue: ObservationLog(venue, *paths)
                          for venue, paths in (observers or {}).items()}
        self.observations = {}
        self.next_attempt.update({venue: 0 for venue in self.observers})
        self.pending = set()
        self.deferred = {}
        self.failed = set()
        self.market_waits = MarketWaits()
        self.chart_incidents = {}
        self.late_receipts = {}
        self.audit_slot = None
        self.journal_at = 0
        self.audit_after = 0
        self.audit_until = None
        self.review_rows = None

    def paper_history(self, prior, bars):
        """Only the reconciled local Bybit journal may bridge a private paper gap."""
        return self._observer_bridge(prior, bars, audit_only=False)

    def audit_bridge(self, prior, bars):
        """Retrospective scores may also use a reconciled, chart-only observer."""
        return self._observer_bridge(prior, bars, audit_only=True)

    def _observer_bridge(self, prior, bars, *, audit_only):
        with self.lock:
            book = self.observations.get("bybit")
            now = self.clock()
        if (not self.public or not book or book.get("close_ms") != bars[-1]["timestamp_ms"] + INTERVAL_MS
                or observation_status(book, now)["status"] != "CURRENT"):
            return None
        if audit_only and "_audit_rows" in book:
            # Reuse all of restore_history's boundary, continuity and archive
            # checks on a local view. Never grant model or order access.
            if ("_daily_rows" in book or "_chart" not in book or book.get("paper_only") is not True
                    or book.get("orders_enabled") is not False or book.get("used_for_decisions") is not False):
                return None
            provider, chart, _ = book["_chart"]
            if provider != PROVIDERS["bybit"] or chart != book["_audit_rows"][1][-len(chart):]:
                return None
            book = dict(book, _daily_rows=book["_audit_rows"])
        known = {b["timestamp_ms"]: b for b in prior}
        joined, evidence = restore_history(book, now, known, self.history, bars)
        if not evidence:
            return None
        bridge = [r for t, r in joined.items() if prior[-1]["timestamp_ms"] < t < bars[0]["timestamp_ms"]]
        _, rows, direct = book["_daily_rows"]
        indirect = sum(i not in direct for i, r in enumerate(rows)
                       if prior[-1]["timestamp_ms"] < r["timestamp_ms"] < bars[0]["timestamp_ms"])
        return bridge, indirect

    def audit_prices_match(self, close, bars):
        """Check a proposed audit window against local prices, never fill a paper gap."""
        with self.lock:
            view = self.observations.get("bybit")
            training = self.training
            now = self.clock()
        if (not self.public or not view or view.get("close_ms") != close
                or observation_status(view, now)["status"] != "CURRENT"
                or any(source.get(r["timestamp_ms"], r) != r for source in (self.history, training) for r in bars)):
            return False
        known = {r["timestamp_ms"]: r for r in bars}
        if "_receipt_window" in view and any(
                known.get(r["timestamp_ms"], r) != r for r in view["_receipt_window"][0]):
            return False
        for key in ("_daily_rows", "_audit_rows", "_chart"):
            if key in view:
                source, rows, _ = view[key]
                if source != PROVIDERS["bybit"] or any(known.get(r["timestamp_ms"], r) != r for r in rows):
                    return False
        return True

    def observed_window(self, provider, now):
        with self.lock:
            return self._observed_window_locked(provider, now)

    def _observed_window_locked(self, provider, now):
        # Only the local, reconciled ledger can supply this private field.
        view = self.observations.get(provider)
        if not self.public or not view or "_chart" not in view:
            return None
        source, rows, received = view["_chart"]
        if source != PROVIDERS[provider] or observation_status(view, now)["status"] != "CURRENT":
            return None
        # During warm-up a full public response could still bridge a seed
        # that ends just before the available local candles.
        if (provider == "bybit" and len(rows) < 220
                and next(reversed(self.training)) < rows[0]["timestamp_ms"]):
            return None
        return rows, received

    def _merge_bybit_waits_locked(self, tick):
        """Use the longest live deadline from both supplementary Bybit readers."""
        for reader in (self.peers, self.sources):
            if reader is not None:
                self.market_waits.peers(*reader.wait, tick)

    def read_market(self, provider="bybit", *, before=None, book=None, local_only=False):
        before = before or self.clock()
        with self.lock:
            cached = self._observed_window_locked(provider, before)
            # Recheck admission here. A queued local job must never fall back
            # to HTTP, even if the receipt vanishes or the timer expires.
            if not cached:
                tick = monotonic()
                # A trade or ETH/SOL worker can finish after report() queued
                # the chart. Fold in that response before admitting HTTP.
                if provider == "bybit":
                    self._merge_bybit_waits_locked(tick)
                if local_only or self.market_waits.active(provider, tick):
                    return None, None
        if cached:
            bars, received = cached
        else:
            raw = check_market_status(fetch_public("BTCUSDT", provider), provider)
            bars = completed_bars("BTCUSDT", lambda _: raw, provider=provider, now=before, strict=True)
        validate_candles(bars, now=before, min_bars=200)
        if bars[-1]["timestamp_ms"] + INTERVAL_MS != slot_ms(before):
            raise ValueError("STALE_MARKET")
        if provider == "bybit":
            if not cached and raw["time"] > self.clock().timestamp()*1000 + 60000:
                raise ValueError("MARKET_CLOCK_AHEAD")
            for row in bars:
                if self.history.get(row["timestamp_ms"], row) != row:
                    raise ValueError("HISTORY_CONFLICT")
        view = market_view(bars)
        if cached:
            view["observed_utc"] = received
        if provider == "okx":
            # Never evaluate the Bybit training panel on the reference feed.
            return view, None
        fit, history = self.advisory, self.training
        staged = recovery = None
        if self.daily:
            try:
                if self.public:
                    history, recovery = restore_history(book, before, history, self.history, bars)
                staged = advance_training(bars, fit, history)
            except (ValueError, ArithmeticError, RuntimeError):
                # Do not publish partial training state or use an expired fit.
                logging.warning("Daily review refit unavailable")
        if self.daily and staged is None:
            view["model_check"] = dict(status="UNVERIFIED", used_for_book=False)
        else:
            view["models"], view["model_check"] = model_review(
                bars, view["meeting"], staged[0] if staged else fit, history)
        if recovery:
            if view["models"] is None:
                staged = None
            else:
                view["model_check"]["recovery"] = recovery
        if self.daily:
            view["model_check"]["daily"] = True
        if (self.daily and self.public and "bybit" in self.observers
                and view["model_check"]["status"] in ("EXPIRED", "UNMATCHED_HISTORY")
                and next(reversed(history)) < bars[0]["timestamp_ms"]
                and (not book or "_daily_rows" not in book or book["close_ms"] != view["close_ms"])):
            # Keep the full input until a late audit arrives. The displayed
            # 200 bars alone cannot validate the entire original overlap.
            view["_review_rows"] = bars
        view["quality"] = len(bars)
        view["technical"] = indicators_from_bars("BTCUSDT", bars)
        return view, staged

    def publish_market(self, key, result, *, earliest=None):
        now = self.clock()
        if earliest is not None and now < earliest:
            raise ValueError("MARKET_CLOCK_ROLLBACK")
        if result["close_ms"] != slot_ms(now):
            raise ValueError("MARKET_WINDOW_EXPIRED")
        if "observed_utc" in result and now < datetime.fromisoformat(result["observed_utc"]):
            raise ValueError("MARKET_CLOCK_ROLLBACK")
        prior = self.latest if key == "market" else self.reference
        if prior:
            if result["close_ms"] < prior["close_ms"]:
                raise ValueError("MARKET_CLOCK_ROLLBACK")
            previous = {r["timestamp_ms"]: r for r in prior["bars"]}
            if any(previous.get(r["timestamp_ms"], r) != r for r in result["bars"]):
                raise ValueError("CLOSED_BAR_CHANGED")
        result["checked"] = now.isoformat()
        if key == "market":
            if result["models"] is not None:
                # The model label compares opens at i+1 and i+EXIT_OFFSET.
                # Record the actual publication check, never a later page poll.
                signal = result["bars"][-1]["timestamp_ms"]
                result["model_check"]["target"] = dict(
                    start_ms=signal+INTERVAL_MS, end_ms=signal+EXIT_OFFSET*INTERVAL_MS,
                    label_band_pct=100*LABEL_BAND, checked_utc=result["checked"])
            self.review_rows = result.pop("_review_rows", None)
            self.latest = result
        else:
            self.reference = result

    def claim_review(self):
        """Called under the report lock after either half of a late pair finishes."""
        if (self.review_rows is None or self.pending.intersection(("market","bybit","review"))
                or "market" in self.failed):
            return None
        book = self.observations.get("bybit")
        if not book or "_daily_rows" not in book or book["close_ms"] != self.latest["close_ms"]:
            return None
        now = self.clock()
        if (now < datetime.fromisoformat(self.latest["checked"])
                or observation_status(book, now)["status"] != "CURRENT"):
            return None
        rows, self.review_rows = self.review_rows, None
        self.pending.add("review")
        return self.latest, rows, book, now, self.advisory, self.training

    def retry_review(self, prior, rows, book, started, fit, history):
        """One local attempt. Reject stale work without changing chart health."""
        try:
            restored, recovery = restore_history(book, started, history, self.history, rows)
            if not recovery:
                return
            staged = advance_training(rows, fit, restored)
            models, check = model_review(rows, prior["meeting"], staged[0], restored)
            if models is None:
                return
            recovery["chart_checked_utc"] = prior["checked"]
            result = dict(prior, models=models, model_check=dict(check, daily=True, recovery=recovery))
            with self.lock:
                if (self.latest is not prior or book is not self.observations.get("bybit")
                        or self.training is not history or self.advisory is not fit):
                    return
                self.publish_market("market", result, earliest=started)
                self.advisory, self.training = staged
        except Exception as exc:
            logging.warning("Late daily review unavailable (%s)", type(exc).__name__)
        finally:
            with self.lock:
                self.pending.discard("review")

    def comparison(self, active, reference_current):
        if not self.compare_okx:
            return {"status":"DISABLED"}
        if not active:
            return {"status":"PRIMARY_UNAVAILABLE"}
        if reference_current:
            try:
                return compare_venues(self.latest, self.reference)
            except ValueError:
                return {"status":"UNAVAILABLE"}
        return {"status":"PENDING" if "reference" in self.pending else "UNAVAILABLE"}

    def read_news(self):
        started = self.clock()
        history = NewsHistory()
        with self.lock:
            if self.news:
                elapsed = started-datetime.fromisoformat(self.news["observed"])
                if elapsed < timedelta(0):
                    raise ValueError("NEWS_CLOCK_REVERSED")
                if elapsed <= MAX_AGE:
                    history.seen = self.news_seen.copy()
        requests = NewsRequests(self.news_deadlines, self.clock)
        result = collect_news(fetch=requests.fetch, clock=self.clock)
        checked = self.clock()
        if not 0 <= (checked-started).total_seconds() < 300:
            raise ValueError("INVALID_NEWS_WINDOW")
        # Validate the complete collection before taking the display slice.
        history.append(result, started, checked)
        states = source_states(result["sources"])
        counts = Counter(row["source"] for row in result["articles"])
        check = dict(checked=checked.isoformat(), sources=states, failures=requests.diagnostics(),
                     accepted={source:counts[source] for source in states})
        if all(status in ("INVALID", "UNAVAILABLE") for status in states.values()):
            return check, None, {}
        # The audit sorts by title change. Keep RSS publication order for
        # all tabs, and remember only IDs in this complete verified batch.
        verified = {row["article_id"]:row for row in history.latest}
        seen = {uid:history.seen[uid] for uid in verified}
        articles, extra = headline_lists([verified[row["article_id"]] for row in result["articles"]])
        feed = dict(sources=result["sources"], articles=articles, topic_articles=extra,
                    observed=check["checked"], degraded=result["degraded"])
        return check, feed, seen

    def news_view(self, now):
        feed = self.news
        check = self.news_check or {}
        if feed:
            age = now-datetime.fromisoformat(feed["observed"])
            def eligible(rows):
                return [a for a in rows if
                        now-MAX_AGE <= datetime.fromisoformat(a["published_claim_utc"]) <= now]
            items = eligible(feed["articles"])
            feed = dict(feed, articles=items, topic_articles=eligible(feed.get("topic_articles", ()))) \
                if age >= timedelta(0) else None
        if "news" in self.failed or (self.news and not feed):
            status = "UNAVAILABLE"
        elif "news" in self.deferred:
            status = "DELAYED"
        elif not feed:
            status = "PENDING" if self.public else "DISABLED"
        elif age >= timedelta(minutes=5):
            status = "DELAYED"
        elif not items:
            status = "EMPTY"
        else:
            status = "PARTIAL" if feed["degraded"] else "OK"
        return feed, dict(check, status=status)

    def update(self, key, *, local_only=False, expected_audit=None):
        started = None
        try:
            if key in self.observers:
                chart_enabled = self.public and (key=="bybit" or self.compare_okx)
                view = self.observers[key].read(self.clock, retry_poll_append=True, with_chart=chart_enabled,
                    with_training=chart_enabled and self.daily and key=="bybit")
                with self.lock:
                    if chart_enabled:
                        tick = monotonic()
                        self.market_waits.observed(key, view, tick)
                        # An intervening reload must not postpone the scheduled
                        # vote check by a full interval. Only a successful local
                        # replay can shorten its own finite deadline.
                        if (tick < self.journal_at and isfinite(self.next_attempt[key])
                                and not (view["incident"] and view["incident"]["recovery"] == "PENDING")
                                and self._awaiting_vote(view)
                                and view.get("close_ms") == self.audit_slot
                                and slot_ms(datetime.fromisoformat(view["checked"])) == self.audit_slot):
                            due = max(self.journal_at, tick + JOURNAL_SETTLE)
                            self.next_attempt[key] = min(self.next_attempt[key], due)
                    self.observations[key] = view
                    self.failed.discard(key)
                return
            if key == "reference" and not self.compare_okx:
                raise ValueError("REFERENCE_DISABLED")
            if key in CHART_VENUES:
                venue = CHART_VENUES[key]
                with self.lock:
                    local_only = local_only or self.market_waits.active(venue, monotonic())
                    audit = self.observations.get(venue)
                    if expected_audit is not None:
                        if audit is not expected_audit:
                            return
                        local_only = True
                    book = audit if key=="market" and self.daily else None
                started = self.clock()
                result, staged = self.read_market(venue,before=started,book=book,local_only=local_only)
                if result is None:
                    return
            else:
                result = self.read_news()
            with self.lock:
                if key in ("market","reference"):
                    if local_only and audit is not self.observations.get(venue):
                        return
                    if ("recovery" in result["model_check"] and
                            book is not self.observations.get("bybit")):
                        # The audit changed during inference. Keep the rule
                        # chart, discard the proposed refit and recovered rows.
                        result["models"] = staged = None
                        result["model_check"] = dict(status="UNVERIFIED", daily=True, used_for_book=False)
                    self.publish_market(key, result)
                    issue = self.chart_incidents.get(venue)
                    if issue and issue["status"]=="OPEN":
                        self.chart_incidents[venue] = dict(issue,status="RECOVERED",
                            recovered_at=result["checked"], recovered_close_ms=result["close_ms"])
                    if key == "market" and staged is not None:
                        self.advisory, self.training = staged
                else:
                    self.news_check, feed, self.news_seen = result
                    if feed is None:
                        self.failed.add(key)
                        return
                    self.news = feed
                self.failed.discard(key)
        except Exception as exc:
            logging.warning("Unavailable %s (%s)", key, type(exc).__name__)
            with self.lock:
                self.failed.add(key)
                if key in CHART_VENUES:
                    venue = CHART_VENUES[key]
                    if started is not None:
                        prior = self.latest if key=="market" else self.reference
                        self.chart_incidents[venue] = chart_failure(self.chart_incidents.get(venue),
                            exc, started, prior["close_ms"] if prior else None)
                        if (key in self.pending and venue in self.observers and not local_only
                                and self.chart_incidents[venue]["reason"] in LOCAL_RECOVERY_REASONS):
                            self.late_receipts[key] = started
                    self.market_waits.failed(venue, exc, self.clock, monotonic())
                if key in self.observers:
                    self.observations.pop(key, None)
                if key == "news":
                    self.news_check = None
                    self.news_seen = {}
        finally:
            with self.lock:
                self.pending.discard(key)
                retry = self.claim_review() if key in ("bybit","market") else None
            if retry:
                self.retry_review(*retry)

    @staticmethod
    def _awaiting_vote(view):
        # The delayed book covers every bar. The seven-bar scoring
        # grid may show zero even while this particular vote is missing.
        book = view.get("delayed") or {}
        return (book.get("status") == "VERIFIED" and book.get("awaiting_record") == 1
                and (view.get("forecasts") or {}).get("status") == "VERIFIED")

    def journal_refresh_ms(self, observations, age, tick):
        """Coalesce the two local checks and allow a bounded follow-up for a late write."""
        if self.pending or age >= JOURNAL_CHECK_OFFSET + AUDIT_INTERVAL:
            return None
        waits = []
        for venue, view in observations.items():
            if view["status"] != "CURRENT" or not self._awaiting_vote(view):
                continue
            if age >= JOURNAL_CHECK_OFFSET:
                # Only a replay that actually checked the recording window
                # can request the follow-up. Keep its normal audit deadline.
                checked = datetime.fromisoformat(view["checked"])
                if checked.timestamp() < view["close_ms"]//1000 + RECORD_OFFSET:
                    continue
            remaining = self.next_attempt[venue] - tick
            if isfinite(remaining):
                waits.append(remaining)
        if not waits:
            return None
        delay = max(JOURNAL_CHECK_OFFSET-age, max(waits))
        return ceil(delay*1000) if 0 < delay < 60 else None

    def prime_sources(self, close):
        """An authorized upcoming KST run may read its public page early."""
        if self.sources is None:
            return
        with self.lock:
            now = self.clock()
            if slot_ms(now) == close:
                self._prime_sources_locked(now, monotonic())

    def _prime_sources_locked(self, now, tick):
        """The dashboard and scheduler share the same per-close admission."""
        if self.pending.intersection(("market", "bybit")):
            return
        if self.peers is not None:
            # A finishing ETH/SOL worker may just have learned a Retry-After.
            # Check for completion before sampling its deadline, under the
            # same Research lock used to start any subsequent peer worker.
            if self.peers.pending:
                return
        self._merge_bybit_waits_locked(tick)
        self.sources.prime(now, blocked=self.market_waits.active("bybit", tick))

    def _dashboard_sources_locked(self, now, slot, tick, book):
        """Only a warm paired dashboard can anticipate the next trade page.

        The local BTC observer still gets the first chart read. Never advance
        a chart deadline, expose a provisional sample, or start a meeting.
        """
        age_ms = int(now.timestamp()*1000) - slot
        if EARLY_END_MS <= age_ms < INTERVAL_MS - 60_000:
            return None
        target = slot if age_ms < EARLY_END_MS else slot + INTERVAL_MS
        previous = target - INTERVAL_MS
        if (not self.latest or self.latest["close_ms"] != previous
                or book.get("close_ms") != previous or book.get("status") not in ("CURRENT", "DELAYED")
                or self.pending.intersection(("market", "bybit"))
                or "market" in self.failed or "market" in self.deferred
                or self.market_waits.active("bybit", tick)):
            return None
        if target == slot and age_ms >= EARLY_START_MS:
            self._prime_sources_locked(now, tick)
            return None
        # Hint only the existing browser timer. A poll immediately before
        # +2s must not sleep through the window waiting for the +22s chart.
        return target - slot + EARLY_START_MS + 1000 - age_ms

    def trial_path_at(self, now_ms):
        if self.plain_trial and now_ms < self.study_release_ms:
            return self.plain_trial[0]
        return self.trial_path

    def report(self, *, dashboard=False):
        with self.lock:
            now = self.clock()
            slot = slot_ms(now)
            active = self.latest is not None and self.latest["close_ms"] == slot
            reference_current = self.reference is not None and self.reference["close_ms"] == slot
            jobs = [(venue, AUDIT_INTERVAL) for venue in self.observers]
            paired = set()
            if self.public:
                jobs.extend((("market", 30), ("reference", 30), ("news", 300)))
                paired = self.observers.keys() & ({"bybit","okx"} if self.compare_okx else {"bybit"})
            tick = monotonic()
            # Subtract datetimes before converting to seconds. Subtracting
            # epoch floats can push an exact +22s poll past the boundary.
            age = (now - datetime.fromtimestamp(slot//1000, timezone.utc)).total_seconds()
            if self.audit_slot != slot:
                self.audit_slot = slot
                self.audit_after = tick + max(0, AUDIT_OFFSET - age)
                self.journal_at = tick + max(0, JOURNAL_CHECK_OFFSET - age)
                self.audit_until = None
            # A suspended tab may skip the scheduled poll entirely. Start the
            # shared grace period on the first eligible report for this close.
            if tick >= self.audit_after and self.audit_until is None:
                self.audit_until = tick + 5
            self._merge_bybit_waits_locked(tick)
            waits = self.market_waits.report(tick)
            for key, interval in jobs:
                if key == "market" and active:
                    continue
                if key == "reference" and (not self.compare_okx or reference_current):
                    continue
                venue = CHART_VENUES.get(key)
                if key in paired:
                    if tick < self.audit_after:
                        continue
                    # Only shorten a local read interval near the next close.
                    # Never move a public request or a rate limit forward.
                    interval = min(interval, INTERVAL_MS/1000 - age + AUDIT_OFFSET)
                local_only = venue in waits
                if venue in paired and tick < self.audit_after:
                    if not local_only:
                        waits[venue] = dict(reason="POLL_SCHEDULE", source="SCHEDULE",
                                            remaining_seconds=ceil(self.audit_after-tick))
                    continue
                if key not in self.pending and tick >= self.deferred.get(key, 0):
                    early = tick < self.next_attempt[key]
                    if early:
                        # The audit can outlast the five-second head start.
                        # Consume at most one local attempt for this failure,
                        # without advancing or extending the HTTP deadline.
                        failed_at = self.late_receipts.get(key)
                        if failed_at is None or now < failed_at or slot_ms(failed_at) != slot:
                            continue
                        local_only = True
                    if local_only and (venue not in paired or not self._observed_window_locked(venue,now)):
                        continue
                    # Once per close, allow an in-flight audit to supply the
                    # chart or report a rate limit. Never extend this budget.
                    if venue in paired and (venue in self.pending or venue in self.deferred) and tick < self.audit_until:
                        continue
                    options = {"local_only":True} if local_only else {}
                    if early:
                        options["expected_audit"] = self.observations[venue]
                    # update() must take this same lock to publish or finish.
                    # Only a started job can consume an attempt or a late receipt.
                    try:
                        Thread(target=self.update, args=(key,), kwargs=options, daemon=True).start()
                    except (RuntimeError, OSError) as exc:
                        self.deferred[key] = tick + WORKER_RETRY
                        if key in self.observers:
                            self.observations.pop(key, None)
                        logger.warning("Refresh deferred for %s (%s)", key, type(exc).__name__)
                        continue
                    self.deferred.pop(key, None)
                    self.pending.add(key)
                    self.late_receipts.pop(key, None)
                    if not early:
                        self.next_attempt[key] = tick + interval
            comparison = self.comparison(active, reference_current)
            extra = {}
            reading_bybit = False
            if self.sources is not None and active:
                extra.update(self.sources.poll(now, self.latest, blocked="bybit" in waits))
                reading_bybit = any(extra["source_coverage"].get(k) == "COLLECTING" for k in ("trades", "depth", "perp"))
                # A Bybit page may have finished between the initial admission
                # check and poll(). Recheck before launching another Bybit read.
                self.market_waits.peers(*self.sources.wait, tick)
                if self.market_waits.active("bybit", tick):
                    waits.update(self.market_waits.report(tick))
            observations = {}
            for venue in self.observers:
                if venue in self.failed or venue in self.deferred:
                    observations[venue] = {"status":"UNVERIFIED"}
                elif venue not in self.observations:
                    observations[venue] = {"status":"PENDING"}
                else:
                    primary = self.latest if self.public and venue == "bybit" else None
                    audit = self.observations[venue]
                    reference = self.reference if venue == "okx" and comparison["status"] == "PAIRED" else None
                    observations[venue] = observation_status(audit, now, primary=primary, reference=reference)
                    if (venue in waits and waits[venue]["source"]!="SCHEDULE" and
                            not (active if venue=="bybit" else reference_current) and
                            observations[venue]["status"]=="CURRENT" and "_chart_blocker" in audit):
                        waits[venue]["local_blocker"] = audit["_chart_blocker"]
            if self.peers is not None:
                # Prioritize the primary BTC collection and its rate limits.
                self.peers.start(now, blocked=not active or reading_bybit or "bybit" in waits)
                if active:
                    reference = self.reference if comparison["status"] == "PAIRED" else None
                    collecting = self.peers.pending
                    peers = checked_peers(self.peers.snapshot(now, self.latest, reference), observations)
                    extra.update(peers=peers, peer_coverage=dict(close_ms=slot, collecting=collecting,
                                 symbols=sorted(peers.get("universe", {})), okx="flow" in peers))
                    for venue in ("bybit", "okx"):
                        if chart_conflict(observations, venue):
                            extra["peer_coverage"]["blocked_chart"] = venue
                            break
            # A chart dispute also disallows a same-close saved sample and
            # the empty-page explanation, even when no source returned data.
            if "sources" in extra and chart_conflict(observations):
                coverage = extra["source_coverage"]
                coverage.pop("trades_origin", None)
                coverage.pop("trade_gap", None)
                if coverage.get("trades") in ("READY", "EMPTY"):
                    coverage.update(trades="INVALID", trades_error="CHART_CONFLICT")
                for key in ("trades", "depth", "perp"):
                    if key in extra["sources"]:
                        extra["sources"].pop(key)
                        coverage[key] = "INVALID"
            news, news_health = self.news_view(now)
            if dashboard and self.sources is not None and "bybit" in paired:
                hint = self._dashboard_sources_locked(now, slot, tick, observations["bybit"])
                if hint is not None:
                    extra["source_refresh_ms"] = hint
            # Never accelerate a request for a missing primary or comparison chart.
            refresh = None
            if self.public and active and (not self.compare_okx or reference_current):
                refresh = self.journal_refresh_ms(observations, age, tick)
            retry_ms = min((ceil((due-tick)*1000) for due in self.deferred.values() if due > tick),
                           default=None)
            now_ms = int(now.timestamp()*1000)
            path = self.trial_path_at(now_ms)
            study = self.trials[0].get("filter_study") if path == self.trial_path else None
            return dict(**SAFETY, symbol="BTCUSDT", source="BYBIT" if self.public else "CSV",
                        asof=now.isoformat(), status="CURRENT" if active else
                        "DELAYED" if self.latest else "HISTORY",
                        pending=sorted(self.pending), failed=sorted(self.failed),
                        refresh_deferred=sorted(self.deferred), refresh_retry_ms=retry_ms,
                        market_waits=waits, journal_refresh_ms=refresh,
                        chart_incidents={k:dict(v) for k,v in self.chart_incidents.items()},
                        market=self.latest or self.archive, news=news, news_health=news_health,
                        comparison=comparison, **extra,
                        observations=observations,
                        filter_registration=analysis_filter_registration.status(
                            self.filter_registry, now_ms, study, requested=self.filter_requested),
                        history=self.quality, trials_path=path, evaluation=self.evaluation)


# Match the existing V56 browser dependency. No client CDN requests or
# directory serving. Load all three files together and keep the verified bytes.
THREE_FILES = {
    "build/three.core.min.js": "61ba0df005b05991361d040d8ff670e1aadfd0ce7aeebd1fdb0725957a8957de",
    "build/three.module.min.js": "e2b5ee6bccd38fd6d8a2428546b83c5f2426d84b152ef82be8055556e3b40eb6",
    "LICENSE": "bfe119ea4fd413f5f7ca3fcd63adb0c4a073ed39daa2fe7d3e6b769e21272601",
}


def three_assets(directory):
    assets = {}
    for name, expected in THREE_FILES.items():
        with (directory / name).open("rb") as handle:
            raw = handle.read(512_001)
        if len(raw)>512_000 or sha256(raw).hexdigest()!=expected:
            raise ValueError("UNVERIFIED_THREE_ASSET")
        mime = "text/javascript" if name.endswith(".js") else "text/plain"
        assets["/three/"+Path(name).name] = raw,mime
    return assets


class WorkspaceServer(ThreadingHTTPServer):
    """Leave bursts queued by the OS until a request worker is available."""

    request_queue_size = 32
    worker_limit = 16

    def __init__(self, address, request_handler):
        self._slots = BoundedSemaphore(self.worker_limit)
        super().__init__(address, request_handler)

    def get_request(self):
        # BaseServer retries a transient accept failure on the next selector
        # iteration. Bound the wait so shutdown still works at full capacity.
        if not self._slots.acquire(timeout=.1):
            raise BlockingIOError()
        try:
            return super().get_request()
        except BaseException:
            self._slots.release()
            raise

    def shutdown_request(self, request):
        try:
            super().shutdown_request(request)
        finally:
            self._slots.release()

    def handle_error(self, request, client_address):
        # socketserver normally prints the peer address and full exception.
        # Keep a source location for diagnosis without logging request data.
        _, error, frame = sys.exc_info()
        while frame.tb_next is not None:
            frame = frame.tb_next
        interrupted = isinstance(error, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError))
        logger.log(logging.DEBUG if interrupted else logging.ERROR,
                   "Workspace HTTP %s at %s:%d", type(error).__name__,
                   Path(frame.tb_frame.f_code.co_filename).name, frame.tb_lineno)


class _RequestInput(RawIOBase):
    """Share a single monotonic read deadline across all buffered socket reads."""

    def __init__(self, connection, budget):
        self.connection = connection
        self.deadline = monotonic() + budget

    def readable(self):
        return True

    def remaining(self):
        seconds = self.deadline - monotonic()
        if seconds <= 0:
            raise TimeoutError("Request read deadline reached")
        return seconds

    def readinto(self, buffer):
        idle = self.connection.gettimeout()
        remaining = self.remaining()
        self.connection.settimeout(min(idle, remaining) if idle is not None else remaining)
        try:
            return self.connection.recv_into(buffer)
        finally:
            # A late final read must not shorten the timeout on the response.
            self.connection.settimeout(idle)


def _response_encoding(values, *, allow_gzip=True):
    """Negotiate shared GET responses. Never infer gzip from a missing header."""
    weights = {}
    for line in values:
        for entry in line.lower().split(","):
            coding, sep, params = entry.partition(";")
            coding = coding.strip()
            if coding not in ("gzip", "identity", "*"):
                continue
            weight = 1.
            if sep:
                match = re.fullmatch(r"q\s*=\s*(0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)", params.strip())
                weight = float(match[1]) if match else 0.
            # An explicit refusal wins even across repeated field lines.
            weights[coding] = min(weight, weights.get(coding, 1.))
    gzip = weights.get("gzip", weights.get("*", 0.)) if allow_gzip else 0.
    plain = weights.get("identity")
    if gzip and (plain is None or gzip >= plain):
        return "gzip"
    if plain == 0 or (plain is None and weights.get("*") == 0):
        return None
    return "identity"


def _analysis_response(report, requested):
    """Apply the conditional ballot transport to a fresh, public report."""
    if "peers" in report or "sources" in report:
        # A poll exposes availability only, not the stored research inputs.
        report = {k: v for k, v in report.items() if k not in ("peers", "sources")}
    observations = report["observations"]
    book = observations.get("bybit", {})
    version = None
    if book.get("chart_ballots") or "chart_ballot_version" in book:
        public = dict(book)
        version = public.pop("chart_ballot_version", None)
        if not public.get("chart_ballots"):
            version = None
        elif not isinstance(version, str) or not re.fullmatch("[a-f0-9]{64}", version):
            # Standalone report providers may not have a verified publication.
            version = ballot_version(book["close_ms"], book["chart_ballots"])
        if version and requested == [version]:
            del public["chart_ballots"]
            public["chart_ballots_unchanged"] = True
        report = dict(report, observations=dict(observations, bybit=public))
    return json.dumps(report, allow_nan=False, separators=(",", ":")).encode(), version


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("DUPLICATE_REQUEST_FIELD")
    return result


def desk_summary(report, archive_checked):
    """Only public evidence belongs in a shared GET response."""
    market = report["market"]
    checked = archive_checked if report["status"] == "HISTORY" else market.get("checked")
    try:
        rows = inspect_market(market)
    except (ValueError, ArithmeticError, KeyError, TypeError, IndexError):
        # A display audit failure must not suppress chart recovery or the original minutes.
        return dict(status="ERROR", rows={}, checked=None)
    return dict(status="READY", rows=rows, checked=checked)


def _reader():
    """Build the same account-free document for private preview and offline use."""
    def read(name):
        return (ROOT / name).read_text(encoding="utf-8")

    def digest(source):
        return b64encode(sha256(source.encode()).digest()).decode("ascii")

    style = read("reader.css")
    script = read("library.js") + "\n;\n" + read("reader.js")
    policy = ("default-src 'none'; base-uri 'none'; form-action 'none'; connect-src 'none'; "
              f"script-src 'sha256-{digest(script)}'; style-src 'sha256-{digest(style)}'")
    html = read("reader.html")
    for marker, fragment in [
        ("<!--POLICY-->", f'<meta http-equiv="Content-Security-Policy" content="{policy}">'),
        ("<!--STYLE-->", f"<style>{style}</style>"),
        ("<!--SCRIPT-->", f'<script type="module">{script}</script>'),
    ]:
        if html.count(marker) != 1:
            raise ValueError("INVALID_READER_TEMPLATE")
        html = html.replace(marker, fragment)
    return html.encode(), policy + "; frame-ancestors 'none'"


def handler(research, accounts=None, *, three_dir=None, classifier=None):
    # An empty handler is only for the Cloud listener during startup. It
    # shares the request limits, privacy headers and redacted access logs.
    starting = research is None
    if starting and (accounts is not None or three_dir is not None):
        raise ValueError("INVALID_STARTUP_HANDLER")
    three = three_assets(three_dir) if three_dir else {}
    private = DeskStore(accounts, history=getattr(research, "paper_history", None),
                        audit_bridge=getattr(research, "audit_bridge", None),
                        reconcile=getattr(research, "audit_prices_match", None),
                        classifier=classifier) if accounts else None
    # Freeze both representations together. Only immutable, allowlisted
    # resources belong here. Every analysis poll still builds a fresh report.
    startup_page = (ROOT / 'starting.html').read_bytes() if starting else None
    files = {}
    if not starting:
        files = {path: ((ROOT / name).read_bytes(), mime) for path,(name,mime) in ASSETS.items()}
        reader, reader_policy = _reader()
        files["/reader"] = reader, "text/html"
        files.update(three)
    study_path = None
    if getattr(research, "trial_path", None):
        files[research.trial_path] = research.trial_bytes, "application/json"
        if getattr(research, "plain_trial", None):
            study_path = research.trial_path
            path, raw = research.plain_trial
            files[path] = raw, "application/json"
    encoded = {path:compress(raw, compresslevel=5, mtime=0)
               for path,(raw,mime) in files.items() if not mime.startswith("image/")}

    class Workspace(BaseHTTPRequestHandler):
        scheduler = Scheduler(private, research) if private else None
        timeout = 5
        read_budget = 8

        def setup(self):
            super().setup()
            # The server owns the socket. Replace only the unread input stream.
            self.rfile.close()
            self.input_stream = _RequestInput(self.connection, self.read_budget)
            self.rfile = BufferedReader(self.input_stream)

        def parse_request(self):
            if not super().parse_request():
                return False
            self.input_stream.remaining()
            if self.request_version == "HTTP/0.9":
                # A headerless response would omit the workspace privacy policy.
                self.send_error(400)
                return False
            return True

        def send_error(self, code, message=None, explain=None):
            # Parser diagnostics may quote untrusted input. Use the same empty
            # error response and security headers as the application routes.
            self.close_connection = True
            self.request_version = self.protocol_version
            self.reply(code)

        def address_string(self):
            return "workspace"

        def log_request(self, code="-", size="-"):
            method = self.command if self.command in ("GET", "HEAD", "POST") else "OTHER"
            path = getattr(self, "path", "")
            if path in ("/api/analysis", "/api/sandbox", "/api/desk"):
                route = path[5:]
            elif path in files:
                route = "trials" if path.startswith("/api/trials/") else "asset"
            else:
                route = "unknown"
            self.log_message("%s %s %s", method, route, code)

        def log_error(self, format, *args):
            # Includes idle browser preconnections. Never interpolate parser
            # arguments or network exception messages into the access log.
            self.log_message("Request interrupted")

        def reply(self, code, content=b"", mime="text/plain", cookie=None, *, encoding=None, ballots=None,
                  location=None):
            policy = ("default-src 'self'; object-src 'none'; base-uri 'none'; "
                      "frame-ancestors 'none'; form-action 'none'")
            self.send_response(code)
            if starting and code == 503:
                if mime == "text/html":
                    nonce = token_urlsafe(18)
                    policy = ("default-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                              "form-action 'none'; connect-src 'self'; "
                              f"script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'")
                    content = content.replace(b"__NONCE__", nonce.encode())
                self.send_header("Retry-After", "3")
            if location:
                self.send_header("Location", location)
            if code == 200 and self.command == "HEAD" and self.path == "/":
                self.send_header("X-Space-Bar-Workspace", "1")
            if encoding or code == 406:
                self.send_header("Vary", "Accept-Encoding, X-Chart-Ballots" if ballots else "Accept-Encoding")
            if ballots:
                self.send_header("X-Chart-Ballots", ballots)
            if encoding == "gzip":
                self.send_header("Content-Encoding", "gzip")
            if cookie:
                self.send_header("Set-Cookie",cookie)
            self.send_header("Content-Type", mime if mime.startswith("image/") else mime+"; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Referrer-Policy", "no-referrer")
            if not starting and code == 200 and self.path == "/reader":
                policy = reader_policy
            self.send_header("Content-Security-Policy", policy)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(content)

        def not_ready(self):
            self.close_connection = True
            if self.command in ("GET", "HEAD") and self.path in ("/", "/dashboard", "/office3d"):
                return self.reply(503, startup_page, "text/html")
            self.reply(503, "트레이딩룸을 준비하고 있습니다. 잠시 후 다시 연결하세요.".encode())

        def do_GET(self):
            if starting:
                return self.not_ready()
            if self.path in ("/dashboard", "/office3d"):
                return self.reply(302, location="/#office" if self.path == "/office3d" and three else "/#home")
            if self.path not in files and self.path != "/api/analysis":
                return self.reply(404)
            # A cached digest is not permission to bypass a clock rollback.
            if self.path == study_path and research.trial_path_at(int(research.clock().timestamp()*1000)) != study_path:
                return self.reply(404)
            encoding = _response_encoding(self.headers.get_all("Accept-Encoding", []),
                                          allow_gzip=self.path in encoded or self.path == "/api/analysis")
            if not encoding:
                return self.reply(406)
            version = None
            if self.path in files:
                content, mime = files[self.path]
                if encoding == "gzip":
                    content = encoded[self.path]
            else:
                # This fixed same-origin marker opts a dashboard poll into
                # public data timing only. It grants no account access.
                dashboard = (accounts is not None and self.command == "GET"
                             and self.headers.get_all("X-Research-Page") == ["dashboard"]
                             and self.headers.get_all("Sec-Fetch-Site", ["same-origin"]) == ["same-origin"]
                             and self.headers.get_all("Origin", [accounts.origin]) == [accounts.origin]
                             and getattr(research, "sources", None) is not None)
                current = research.report(dashboard=True) if dashboard else research.report()
                report = dict(current, sandbox=accounts is not None, office=bool(three))
                report["snapshot_id"] = snapshot_id(snapshot(report))
                report["desk"] = desk_summary(report, getattr(research, "archive_checked", None))
                report["desk"]["observer"] = observer_readiness(report)
                content, version = _analysis_response(report, self.headers.get_all("X-Chart-Ballots"))
                mime = "application/json"
                if encoding == "gzip":
                    content = compress(content, compresslevel=1, mtime=0)
            return self.reply(200, content, mime, encoding=encoding, ballots=version)

        do_HEAD = do_GET

        def do_POST(self):
            if starting:
                return self.not_ready()
            if not accounts or self.path not in ("/api/sandbox", "/api/desk"):
                return self.reply(405)
            if (self.headers.get_all("Origin") != [accounts.origin]
                    or self.headers.get_all("Sec-Fetch-Site", ["same-origin"]) != ["same-origin"]
                    or self.headers.get_all("Content-Type") != ["application/json"]
                    or self.headers.get("Transfer-Encoding") is not None):
                return self.reply(403)
            lengths = self.headers.get_all("Content-Length",[])
            if len(lengths)!=1 or not lengths[0].isascii() or not lengths[0].isdigit():
                return self.reply(413)
            digits = lengths[0].lstrip("0")
            if not digits or len(digits)>3:
                return self.reply(413)
            length = int(digits)
            if length > 512:
                return self.reply(413)
            try:
                body = self.rfile.read(length)
                self.input_stream.remaining()
            except TimeoutError:
                return self.reply(408)
            if len(body)!=length:
                return self.reply(400)
            try:
                request = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_fields)
                if len(self.headers.get_all("Cookie", [])) > 1:
                    return self.reply(403)
                if self.path == "/api/desk":
                    if not self.headers.get("Cookie"):
                        return self.reply(403)
                    result = self.scheduler.handle(self.headers["Cookie"], request)
                    cookie = None
                else:
                    result,cookie = accounts.handle(request,self.headers.get("Cookie",""),research.report)
                content = json.dumps(result,allow_nan=False,ensure_ascii=False).encode()
            except (PermissionError,CookieError):
                return self.reply(403)
            except AuditConflict as exc:
                content = json.dumps(dict(reason="AUDIT_CONFLICT", audit_queue=exc.counts)).encode()
                return self.reply(400, content, "application/json")
            except ReleaseDenied as exc:
                content = json.dumps(dict(reason=str(exc), checks=exc.checks, recorded=exc.recorded)).encode()
                return self.reply(400, content, "application/json")
            except (ValueError,RecursionError) as exc:
                if self.path == "/api/desk" and str(exc) in (
                    "SCHEDULE_INVALID", "SCHEDULE_OFFLINE",
                    "AUDIT_STALE", "AUDIT_MISMATCH", "AUDIT_GAP", "AUDIT_NOT_DUE", "AUDIT_FINAL_UNAVAILABLE",
                    "TRADE_REVIEW_INVALID", "ORDER_REVIEW_INVALID", "OUTCOME_INVALID", "RECALL_UNAVAILABLE",
                    "PAPER_BLOCKED", "PAPER_STALE", "PAPER_CANCEL_LATE", "PAPER_NO_CHANGE",
                    "PAPER_GAP", "PAPER_ORDER_REQUIRED", "PAPER_POSITION_REQUIRED", "PAPER_SETTLE_FIRST",
                    "DESK_MEETING_OPEN", "DESK_MEETING_REQUIRED", "DESK_MARKET_CHANGED", "DESK_PRICE_CONFLICT",
                    "DESK_DELAYED", "DESK_QUESTION_INVALID", "DESK_QUESTION_PRIVATE", "DESK_REPORT_INVALID",
                    "RESEARCH_REQUIRED", "RESEARCH_REPLAY_MISMATCH", "RESEARCH_PAUSED",
                    "RESEARCH_FINISHED", "RESEARCH_LIMIT", "RESEARCH_UNCHANGED",
                    "RISK_INVALID", "RISK_UNCHANGED", "RISK_RESUME_BLOCKED",
                    "RISK_RESEARCH_STALE", "RISK_REPORT_STALE", "RESEARCH_LEDGER_CHANGED"
                ):
                    return self.reply(400, json.dumps({"reason": str(exc)}).encode(), "application/json")
                return self.reply(400)
            except OverflowError as exc:
                if self.path == "/api/desk" and str(exc) == "SCHEDULE_CONFLICT":
                    return self.reply(409, b'{"reason":"SCHEDULE_CONFLICT"}', "application/json")
                if self.path == "/api/desk" and str(exc) == "TEAM_CAPACITY":
                    return self.reply(409, b'{"reason":"TEAM_CAPACITY"}', "application/json")
                if self.path == "/api/desk" and str(exc) == "RESEARCH_BUSY":
                    return self.reply(409, b'{"reason":"RESEARCH_BUSY"}', "application/json")
                return self.reply(409)
            except (TimeoutError,sqlite3.Error):
                return self.reply(503)
            self.reply(200,content,"application/json",cookie)

    return Workspace


def _start_jobs(stack, workspace, accounts):
    if accounts:
        stack.enter_context(accounts.maintenance())
        stack.enter_context(workspace.scheduler.running())


def _serve_preview(address, initialize):
    """Bind before replaying history. Publish the complete handler in one step."""
    with WorkspaceServer(address, handler(None)) as httpd, ExitStack() as jobs:
        listener = Thread(target=httpd.serve_forever, name="preview-http", daemon=True)
        listener.start()
        try:
            try:
                workspace, accounts = initialize()
                if not listener.is_alive():
                    return
                _start_jobs(jobs, workspace, accounts)
            except Exception:
                # Input errors can contain private filenames or account details.
                raise SystemExit("Workspace initialization failed") from None
            httpd.RequestHandlerClass = workspace
            listener.join()
        finally:
            # BaseServer.shutdown must run outside its serving thread.
            httpd.shutdown()
            listener.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--history", type=Path, help="BTCUSDT 5m V244 CSV with timestamp_ms, at least 2016 bars")
    inputs.add_argument("--desktop-history", type=Path,
                        help="Offline BTC_5m.csv with epoch seconds. Validate all rows and use up to the latest 10000 bars")
    parser.add_argument("--public", action="store_true", help="Read public Bybit candles and RSS on demand")
    parser.add_argument("--research-sources", action="store_true",
                        help="Read NY Fed rates, US Treasury yields, US BLS releases, ECB reference and policy rates, "
                             "Bitcoin block aggregates, "
                             "Bybit trades, depth, funding and open interest for private research")
    parser.add_argument("--compare-peers", action="store_true",
                        help="Compare Bybit ETH and SOL to BTC in private research, plus OKX when paired")
    parser.add_argument("--compare-okx", action="store_true",
                        help="Compare public BTC-USDT-SWAP closes without using them for decisions")
    parser.add_argument("--training-btc", type=Path,
                        help="Separate recent Bybit BTCUSDT five-minute CSV for local model review")
    parser.add_argument("--evaluation-btc", type=Path,
                        help="Offline historical evaluation on a separate BTCUSDT 5m CSV (2031+ bars)")
    parser.add_argument("--filter-trial", nargs=3, metavar=("DIRECTORY", "PROTOCOL_SHA256", "CAPTURE_SHA256"),
                        help="Reproduce an offline BTCUSDT filter study before serving its aggregate diagnostics")
    parser.add_argument("--daily-review", action="store_true",
                        help="Refit from overlapping Bybit windows in memory every 288 closed bars")
    for venue in ("bybit", "okx"):
        parser.add_argument(f"--{venue}-observer", nargs=2, type=Path, metavar=("DATABASE","POLL_LOG"),
                            help=f"Read the local {venue} paper ledger and poll log without collecting")
        parser.add_argument(f"--{venue}-journal", nargs=2, type=Path, metavar=("VOTES","TRAINING_CSV"),
                            help=f"Verify the local {venue} daily review journal for delayed paper comparisons")
    parser.add_argument("--port", type=int, default=3000)
    parser.add_argument("--cloud-preview", action="store_true", help="Bind for an authenticated Cloud preview")
    parser.add_argument("--three-dir",type=Path,help="Local three@0.180.0 package directory for the 3D office")
    parser.add_argument("--sandbox-dir",type=Path,help="Opt in to private test profiles and simulated plans")
    parser.add_argument("--offer-research-profiles", action="store_true",
                        help="Offer a separate 90-day profile at signup on a private workspace")
    args = parser.parse_args()
    if args.offer_research_profiles and not args.sandbox_dir:
        parser.error("--offer-research-profiles requires --sandbox-dir")
    if args.cloud_preview and not os.environ.get("CODEX_PREVIEW_HOST"):
        parser.error("Set CODEX_PREVIEW_HOST for the private preview")
    if args.desktop_history and args.public:
        parser.error("--desktop-history is offline only. Use --history with verified Bybit data for --public")
    if args.research_sources and not (args.public and args.sandbox_dir):
        parser.error("--research-sources requires --public and --sandbox-dir")
    if args.compare_peers and not (args.public and args.sandbox_dir):
        parser.error("--compare-peers requires --public and --sandbox-dir")
    if args.compare_okx and not args.public:
        parser.error("--compare-okx requires --public")
    if args.training_btc and not args.public:
        parser.error("--training-btc requires --public")
    if args.daily_review and not args.training_btc:
        parser.error("--daily-review requires --training-btc")
    observers = {}
    for venue in ("bybit","okx"):
        observer = getattr(args, venue+"_observer")
        journal = getattr(args, venue+"_journal")
        if journal and not observer:
            parser.error(f"--{venue}-journal requires --{venue}-observer")
        if observer:
            observers[venue] = observer + (journal or [])
    address = ("0.0.0.0" if args.cloud_preview else "127.0.0.1", args.port)
    if args.cloud_preview:
        return _serve_preview(address, lambda: _load_workspace(args, observers))
    workspace, accounts = _load_workspace(args, observers)
    with WorkspaceServer(address, workspace) as httpd, ExitStack() as jobs:
        _start_jobs(jobs, workspace, accounts)
        httpd.serve_forever()


def _load_workspace(args, observers):
    training = read_history(args.training_btc) if args.training_btc else None
    if args.desktop_history:
        history, total = read_desktop_history(args.desktop_history, now=utc_now())
    else:
        history = read_history(args.history)
    app = Research(history, public=args.public, compare_okx=args.compare_okx, compare_peers=args.compare_peers,
                   research_sources=args.research_sources,
                   training=training, daily=args.daily_review,
                   observers=observers, filter_trial=args.filter_trial,
                   evaluation=read_history(args.evaluation_btc) if args.evaluation_btc else None)
    if args.desktop_history:
        app.quality["desktop"] = dict(input_bars=total, excluded_bars=total-len(history), timestamp_unit="seconds")
    origin = ("https://"+os.environ["CODEX_PREVIEW_HOST"] if args.cloud_preview
              else f"http://127.0.0.1:{args.port}")
    accounts = Accounts(args.sandbox_dir,origin,offer_research=args.offer_research_profiles) if args.sandbox_dir else None
    workspace = handler(app, accounts, three_dir=args.three_dir)
    return workspace, accounts


if __name__ == "__main__":
    main()
