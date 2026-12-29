"""Deterministic long/flat BTC paper ledger, separate from the public replay.

The caller supplies authenticated journal timestamps and *closed* candles in
order. No system clock, order routing, network or account access is used here.
"""
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from sys import float_info

from agents.analysis_risk_policy import validate_limits, validate_policy
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, validate_candles
from agents.offline_paper_execution_v145 import simulate_fill
from agents.offline_paper_orders_v146 import PaperOrder
from agents.offline_trade_session_v149 import OfflineTradeSession
from agents.paper_room import INITIAL_EQUITY, POLICY
from agents.paper_room_checks import _matches


_DAY = 86_400_000
_DUST = 1e-12  # V147 treats this quantity as flat.
_COSTS = {k: POLICY[k] for k in ("fee_bps", "spread_bps", "slippage_bps")}


def _positive(value):
    return type(value) in (float, int) and 0 < value <= float_info.max


def _integer(value):
    return type(value) is int and 0 < value < 2**53


def _policy(policy):
    if (type(policy) is not dict or type(policy.get("version")) is not int
            or type(policy.get("halted")) is not bool or "effective_ms" not in policy):
        raise ValueError("INVALID_POLICY")
    validate_limits(policy.get("limits"))
    if policy["version"] == 0:
        if policy["effective_ms"] is not None:
            raise ValueError("INVALID_POLICY")
    else:
        validate_policy({k: policy[k] for k in ("version", "effective_ms", "halted", "limits")})
    return policy["limits"]


@dataclass
class _Pending:
    seq: int
    created_ms: int
    order: PaperOrder
    limit: float | None
    version: int
    limits: dict
    budget: float
    spent: float = 0.

    def details(self):
        o = self.order
        return dict(seq=self.seq, side=o.side, quantity=o.quantity, remaining=o.remaining,
                    created_ms=self.created_ms, limit=self.limit, status=o.status,
                    first_close_ms=(o.created_bar + 2) * INTERVAL_MS,
                    expires_ms=(o.created_bar + o.ttl_bars + 1) * INTERVAL_MS)


class Book:
    """Replay one user's commands. Only an uninvested, idle book may skip bars."""

    def __init__(self):
        self._session = OfflineTradeSession(INITIAL_EQUITY)
        self._pending = self._day = None
        self._history = []
        self._last_seq = self._last_action = 0
        self.close_ms = self.price = None
        self.cash = self.equity = self.day_open = self.peak = INITIAL_EQUITY
        self.spread = self.slippage = 0.
        self.daily_stopped = self.drawdown_halted = False

    def snapshot(self):
        ledger = self._session.ledger
        return dict(cash=self.cash, quantity=ledger.signed_qty, average_entry=ledger.average_entry,
                    equity=self.equity, realized=ledger.realized_pnl,
                    unrealized=ledger.unrealized_pnl(self.price) if self.price is not None else 0.,
                    fees=ledger.total_fees, spread=self.spread, slippage=self.slippage,
                    close_ms=self.close_ms, price=self.price, daily_stopped=self.daily_stopped,
                    drawdown_halted=self.drawdown_halted, day_open=self.day_open, peak=self.peak,
                    pending=self._pending.details() if self._pending else None,
                    history=[dict(row) for row in self._history])

    def _stop(self, mark, limits):
        if self.drawdown_halted or mark <= self.peak * (1 - limits["drawdown_bps"]/10000):
            return "DRAWDOWN_HALT"
        if self.daily_stopped or mark <= self.day_open * (1 - limits["daily_bps"]/10000):
            return "DAILY_STOP"
        return None

    def _buy_block(self, fill, limits, budget, spent=0.):
        # Cost at acquisition and current marked exposure are independent
        # constraints. Earlier lots can appreciate between partial fills.
        debit = fill.notional + fill.fee
        position = (self._session.ledger.signed_qty + fill.quantity) * self.price
        equity = self.cash - debit + position
        if (not _positive(equity) or debit > self.cash or spent + debit > budget
                or position > equity * (limits["exposure_bps"]/10000)):
            return "EXPOSURE_REJECTED"
        return self._stop(equity, limits)

    def open_order(self, *, seq: int, side: str, quantity: float, created_ms: int,
                   policy: dict, limit: float | None = None):
        limits = _policy(policy)
        if (not _integer(seq) or seq <= self._last_seq or side not in ("BUY", "SELL")
                or not _positive(quantity) or quantity <= _DUST
                or (limit is not None and not _positive(limit))):
            raise ValueError("INVALID_PAPER_ORDER")
        if (not _integer(created_ms) or self.close_ms is None or created_ms < self._last_action
                or not self.close_ms <= created_ms < self.close_ms + INTERVAL_MS
                or (policy["effective_ms"] or 0) > created_ms):
            raise ValueError("STALE_PAPER_MARK")
        if self._pending:
            raise ValueError("PAPER_ORDER_PENDING")
        held = self._session.ledger.signed_qty
        budget = self.equity * (limits["exposure_bps"]/10000)
        if side == "BUY":
            if held:
                raise ValueError("POSITION_OPEN")
            stop = "ADMIN_STOP" if policy["halted"] else self._stop(self.equity, limits)
            if stop:
                raise ValueError(stop)
            if quantity > self.equity * POLICY["allocation"] / self.price:
                raise ValueError("EXPOSURE_REJECTED")
            # Quote the whole quantity at the known close, without assuming
            # future liquidity. Only advance() can use an actual bar's volume.
            estimate = simulate_fill(side="BUY", quantity=quantity, reference_price=self.price,
                                     available_volume=quantity, max_participation=1., **_COSTS)
            reason = self._buy_block(estimate, limits, budget)
            if reason:
                raise ValueError(reason)
        elif not held or quantity != held:
            # V149 rejects reversals, but would permit selling short from flat.
            raise ValueError("FULL_POSITION_REQUIRED")
        order = PaperOrder(side, float(quantity), created_ms // INTERVAL_MS, ttl_bars=3)
        self._pending = _Pending(seq, created_ms, order, limit, policy["version"], dict(limits), budget)
        self._last_seq, self._last_action = seq, created_ms

    def _record(self, status, reason, at_ms, fill=None):
        item = self._pending
        row = dict(seq=item.seq, side=item.order.side, status=status, reason=reason, at_ms=at_ms,
                   quantity=fill.quantity if fill else 0., price=fill.fill_price if fill else 0.,
                   fee=fill.fee if fill else 0.)
        self._history = [row, *self._history[:29]]
        if status != "PARTIAL":
            self._pending = None

    def cancel(self, reason: str, *, at_ms=None):
        if not self._pending:
            raise ValueError("NO_PENDING_ORDER")
        if type(reason) is not str or not reason.strip() or not reason.isprintable() or len(reason) > 96:
            raise ValueError("INVALID_CANCELLATION")
        earliest = max(self.close_ms, self._last_action)
        stamp = earliest if at_ms is None else at_ms
        if not _integer(stamp) or stamp < earliest:
            raise ValueError("INVALID_CANCEL_TIME")
        self._pending.order.cancel()
        self._record("CANCELLED", reason, stamp)
        self._last_action = stamp

    def mark(self, bar: dict, policy: dict):
        if self._pending:
            raise ValueError("PAPER_ORDER_PENDING")
        self._consume(bar, policy)

    def advance(self, bar: dict, policy: dict):
        if not self._pending:
            raise ValueError("NO_PENDING_ORDER")
        self._consume(bar, policy)

    def _consume(self, bar, policy):
        limits = _policy(policy)
        if type(bar) is not dict or not _integer(bar.get("timestamp_ms")):
            raise ValueError("INVALID_PAPER_BAR")
        start = bar["timestamp_ms"]
        try:
            end = datetime.fromtimestamp((start + INTERVAL_MS) // 1000, timezone.utc)
            validate_candles([bar], now=end, min_bars=1)
        except (OverflowError, OSError, TypeError) as exc:
            raise ValueError("INVALID_PAPER_BAR") from exc
        exposed = self._pending or self._session.ledger.signed_qty
        if self.close_ms is not None and (start < self.close_ms or (exposed and start != self.close_ms)):
            raise ValueError("PAPER_BAR_SEQUENCE")
        # V146 mutates remaining quantity and V149 mutates the ledger. Publish
        # neither until the proposed fill, balances and new mark reconcile.
        trial = deepcopy(self)
        trial._close(bar, policy, limits)
        self.__dict__.update(trial.__dict__)

    def _close(self, bar, policy, limits):
        start = bar["timestamp_ms"]
        if start // _DAY != self._day:
            self._day, self.day_open, self.daily_stopped = start // _DAY, self.equity, False
        self.close_ms, self.price = start + INTERVAL_MS, float(bar["close"])
        ledger = self._session.ledger
        if self._pending:
            self._attempt(start // INTERVAL_MS, bar["volume"], policy, limits)
        self.equity = self.cash + ledger.signed_qty * self.price
        marked = INITIAL_EQUITY + ledger.realized_pnl + ledger.unrealized_pnl(self.price)
        if (not _positive(self.equity) or not _matches(self.equity, marked)
                or not all(isfinite(x) and x >= 0 for x in
                           (self.cash, self.spread, self.slippage, ledger.signed_qty))):
            raise ValueError("PAPER_BALANCE_MISMATCH")
        self.peak = max(self.peak, self.equity)
        self.daily_stopped |= self.equity <= self.day_open * (1 - limits["daily_bps"]/10000)
        self.drawdown_halted |= self.equity <= self.peak * (1 - limits["drawdown_bps"]/10000)
        if self._pending:
            order = self._pending.order
            stop = self._stop(self.equity, limits)
            if order.side == "BUY" and stop:
                self.cancel(stop)
            elif start // INTERVAL_MS >= order.created_bar + order.ttl_bars:
                # The third eligible close is inclusive, then the remainder
                # expires immediately. No fourth candle is required.
                self._record("EXPIRED", "TTL", self.close_ms)

    def _attempt(self, index, volume, policy, limits):
        item = self._pending
        order = item.order
        buying = order.side == "BUY"
        participation = POLICY["max_participation"]
        if buying:
            prefill = self.cash + self._session.ledger.signed_qty * self.price
            stop = "ADMIN_STOP" if policy["halted"] else self._stop(prefill, limits)
            if stop or item.version != policy["version"] or item.limits != limits:
                self.cancel(stop or "POLICY_CHANGED")
                return
            participation = limits["participation_bps"]/10000
        # Never use the close or volume of a candle already in progress at
        # creation. A zero-volume or untouched bar still consumes one TTL slot.
        if index <= order.created_bar:
            return
        capacity = volume * participation
        if capacity <= _DUST or (not buying and 0 < order.remaining - capacity <= _DUST):
            return
        candidate = deepcopy(order)
        fill = candidate.advance(bar=index, close=self.price, volume=volume,
                                 participation=participation, **_COSTS)
        if fill is None:
            return
        # Limits apply to the impacted V145 price, not merely the candle close.
        if item.limit is not None and (fill.fill_price > item.limit if buying else fill.fill_price < item.limit):
            return
        if buying:
            reason = self._buy_block(fill, limits, item.budget, item.spent)
            if reason:
                self._record("REJECTED", reason, self.close_ms)
                return
        # V146 uses a relative fill tolerance, V147 an absolute one. A
        # remainder still large enough to book must stay eligible for filling.
        if candidate.remaining > _DUST:
            candidate.status = "PARTIAL"
        cost = fill.notional + fill.fee
        self._session.apply_fill(fill)
        self.cash += -cost if buying else fill.notional - fill.fee
        self.spread += fill.spread_cost
        self.slippage += fill.slippage_cost
        item.order = candidate
        if buying:
            item.spent += cost
        self._record(candidate.status, "MARKET" if item.limit is None else "LIMIT", self.close_ms, fill)
