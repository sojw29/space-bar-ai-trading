"""Read-only, venue-specific summaries of local paper observer evidence."""
from datetime import datetime

from agents.ohlcv_indicators_v225 import PROVIDERS
from agents.paper_room_audit import audit, watch_inputs
from agents.paper_room_checkpoint import SessionPrefix
from agents.paper_room_timing import slot_ms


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
            result = audit(self.database, poll_log=self.polls, prefix=prefix)
            if result["source"] != self.source or not result["reconciled"]:
                raise ValueError("OBSERVER_SOURCE_MISMATCH")
            state = prefix.checkpoint()
            health = result["poll_health"]
            latest = datetime.fromisoformat(health["last_poll_utc"])
            checked = clock()
            if checked < max(latest, started) or (self.checked and checked < self.checked):
                raise ValueError("OBSERVER_CLOCK_ROLLBACK")
            # Never forward log lines, headlines, file paths, account or ledger contents.
            coverage = health["coverage_runs"]
            view = dict(checked=checked.isoformat(), last_poll=health["last_poll_utc"],
                        close_ms=slot_ms(datetime.fromisoformat(result["latest_utc"])),
                        observations=result["observations"], backfilled=result["backfilled"],
                        attempts=health["attempts"], failures=health["failures"],
                        incident=health["failure_runs"]["latest"],
                        market_run=coverage["market"]["bars"], news_run=coverage["news"]["bars"],
                        required_bars=coverage["required_bars"],
                        market_day=health["uninterrupted_day"], news_day=health["news_covered_day"],
                        paper_only=True, orders_enabled=False, used_for_decisions=False)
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
