"""Read-only, venue-specific summaries of local paper observer evidence."""
from datetime import datetime

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.ohlcv_indicators_v225 import PROVIDERS
from agents.paper_room import INITIAL_EQUITY, LOOKBACK, POLICY
from agents.paper_room_audit import audit, watch_inputs
from agents.paper_room_checkpoint import SessionPrefix
from agents.paper_room_timing import slot_ms


def _recent_closes(result):
    """Last two hours of reconciled closes, omitting warm-up and future slots."""
    history, _, receipts = result["_evidence"]
    start = max(LOOKBACK - 1, len(history) - 24)
    return [dict(close_ms=history[i]["timestamp_ms"] + INTERVAL_MS, direct=i in receipts)
            for i in range(start, len(history))]


def _ledger(result):
    """Project only reconciled simulation totals and bounded fill details."""
    history, steps, receipts = result["_evidence"]
    summary, risk = result["summary"], result["risk_checks"]
    latest = steps[-1]
    # A price can come from a recovery even if the preceding signal was
    # observed directly, and vice versa. Flag both cases separately.
    recent = []
    entry = None
    for i in range(len(steps)-1, -1, -1):
        event = steps[i]["execution"]
        if event is None:
            continue
        intent, fill = event["intent"], event.get("fill")
        if len(recent) < 8:
            index = i + LOOKBACK - 1
            recent.append(dict(open_ms=event["timestamp_ms"], side=intent["side"],
                               reason=intent["reason"], status=event["status"],
                               signal_recovered=index-1 not in receipts,
                               price_recovered=index not in receipts,
                               price=fill["fill_price"] if fill else None,
                               quantity=fill["quantity"] if fill else None,
                               fee=fill["fee"] if fill else None))
        if summary["open_quantity"] and entry is None and fill:
            if fill["side"] != "BUY" or fill["quantity"] != summary["open_quantity"]:
                raise ValueError("UNRECONCILED_ENTRY")
            entry = dict(open_ms=event["timestamp_ms"], price=fill["fill_price"],
                         held_bars=len(steps)-i)
        if len(recent) == 8 and (entry or not summary["open_quantity"]):
            break
    if summary["open_quantity"] and entry is None:
        raise ValueError("MISSING_ENTRY")
    pending = latest["next_intent"]
    return dict(initial=INITIAL_EQUITY, equity=summary["marked_equity"],
                quantity=summary["open_quantity"], entry=entry, close=history[-1]["close"],
                costs=risk["settlement"], drawdown_pct=summary["max_drawdown_pct"],
                buys=risk["buys"], sells=risk["sells"], rejected=risk["rejected"],
                guard=risk["active_guard"], guarded_bars=risk["guarded_bars"],
                checked_bars=risk["checked_bars"], pending=pending["side"] if pending else None,
                reason=latest["reason"], recent=recent,
                limits={k:POLICY[k] for k in ("drawdown","daily_loss","max_holding_bars","stop","take")})


class ObservationLog:
    """Remember the last accepted observation and poll history for this process."""

    def __init__(self, venue, database, polls):
        self.source = PROVIDERS[venue]
        self.database = database
        self.polls = polls
        self.prefix = {}
        self.checked = None

    def read(self, clock):
        # One in-flight audit per venue, outside the web application's report lock.
        started = clock()
        prefix = SessionPrefix(self.prefix)
        with watch_inputs(self.database, self.polls) as unchanged:
            result = audit(self.database, poll_log=self.polls, prefix=prefix, with_evidence=True)
            if result["source"] != self.source or not result["reconciled"]:
                raise ValueError("OBSERVER_SOURCE_MISMATCH")
            state = prefix.checkpoint()
            health = result["poll_health"]
            latest = datetime.fromisoformat(health["last_poll_utc"])
            checked = clock()
            if checked < max(latest, started) or (self.checked and checked < self.checked):
                raise ValueError("OBSERVER_CLOCK_ROLLBACK")
            # Never forward log lines, headlines, file paths, account details or raw ledger rows.
            coverage = health["coverage_runs"]
            view = dict(checked=checked.isoformat(), last_poll=health["last_poll_utc"],
                        close_ms=slot_ms(datetime.fromisoformat(result["latest_utc"])),
                        observations=result["observations"], backfilled=result["backfilled"],
                        attempts=health["attempts"], failures=health["failures"],
                        incident=health["failure_runs"]["latest"],
                        market_run=coverage["market"]["bars"], news_run=coverage["news"]["bars"],
                        required_bars=coverage["required_bars"],
                        recent_closes=_recent_closes(result),
                        coverage={key: coverage[key] for key in ("market", "news")},
                        market_day=health["uninterrupted_day"], news_day=health["news_covered_day"],
                        ledger=_ledger(result), paper_only=True, orders_enabled=False, used_for_decisions=False)
            unchanged()
        self.prefix, self.checked = state, checked
        return view


def observation_status(view, now):
    """A successful historical audit cannot establish current feed availability."""
    if now < datetime.fromisoformat(view["checked"]):
        return {"status":"UNVERIFIED"}
    if view["incident"] and view["incident"]["recovery"] == "PENDING":
        return dict(view, status="FAILED")
    return dict(view, status="CURRENT" if view["close_ms"] == slot_ms(now) else "DELAYED")
