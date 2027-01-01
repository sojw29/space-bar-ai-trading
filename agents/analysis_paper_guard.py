"""Read-only preflight for an explicitly requested personal V26 paper exercise.

The caller binds the owner's SUBMIT and clock to this result inside its journal
transaction. A positive result is a close-price estimate, never a fill.
"""
from agents.analysis_desk_evidence import inspect_market, run
from agents.analysis_paper_book import _DAY, _DUST
from agents.analysis_risk_policy import state, validate_policy
from agents.analysis_sources import chart_conflict, ledger_report
from agents.analysis_team import Agent, _ms, calculate, first_round, frame, identity
from agents.analysis_team_controls import _check_book, _guards, _number
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, validate_candles
from agents.offline_paper_execution_v145 import simulate_fill
from agents.paper_room import INITIAL_EQUITY, LOOKBACK, POLICY
from agents.paper_room_checks import _matches


class _Denied(ValueError):
    """Only local, bounded reason codes may be returned from a failed check."""


def _policy(policy):
    try:
        if identity(policy) != identity(state([])):
            validate_policy(policy)
    except (ValueError, TypeError, OverflowError) as exc:
        raise _Denied("INVALID_POLICY") from exc
    if policy["halted"]:
        raise _Denied("ADMIN_STOP")


def _current(report, policy):
    _policy(policy)
    if report.get("source") != "BYBIT" or report.get("status") != "CURRENT":
        raise _Denied("STALE_MARKET")
    try:
        frozen = frame(ledger_report(report), policy=policy if policy["version"] else None)
    except ValueError as exc:
        raise _Denied("INVALID_POLICY" if str(exc) == "RISK_REPORT_STALE" else "INVALID_BARS") from exc
    if not {"risk", "ledger"} <= frozen["inputs"].keys():
        raise _Denied("MISSING_LEDGER")
    return frozen


def check_feed(report: dict, policy: dict) -> str | None:
    """Reconcile the observer and check its stops before advancing a pending buy.

    V26 may already hold its own position by the next close. Its position and
    hypothetical exit quote say nothing about this owner's remaining quantity.
    """
    try:
        inputs = _current(report, policy)["inputs"]
        try:
            _check_book(inputs["ledger"])
        except ValueError:
            return "INVALID_LEDGER"
        try:
            reasons = _guards(inputs["risk"], inputs["ledger"]["equity"])
        except ValueError:
            return "INVALID_RISK"
        return reasons[0] if reasons else None
    except _Denied as exc:
        return str(exc)
    except Exception:
        return "CALCULATION_FAILED"


def observer_readiness(report: dict) -> dict:
    """Public V26 input diagnostics only. Never authorize an action or change an opinion.

    Compare closes, not the time at which a stopped file was rechecked. The
    offset includes the current close. It is not a count of backfilled bars.
    """
    unknown = {"state": "UNVERIFIED"}
    try:
        if (report["orders_enabled"] is not False or report["paper_only"] is not True
                or report["live_trading_approved"] is not False or report["symbol"] != "BTCUSDT"):
            return unknown
        if report["source"] == "CSV" and report["status"] == "HISTORY":
            return {"state": "HISTORY"}
        if report["source"] != "BYBIT" or report["status"] != "CURRENT":
            return {"state": "STALE_MARKET"}
        close = report["market"]["close_ms"]
        asof = _ms(report["asof"])
        if (type(close) is not int or close <= 0 or close % INTERVAL_MS
                or not close <= asof < close + INTERVAL_MS
                or report["market"]["bars"][-1]["timestamp_ms"] + INTERVAL_MS != close):
            return unknown
        observations = report.get("observations", {})
        if not isinstance(observations, dict):
            return unknown
        if "bybit" not in observations:
            return {"state": "MISSING"}
        view = observations["bybit"]
        status = view["status"]
        if status == "PENDING":
            return {"state": "PENDING"}
        if status not in ("CURRENT", "DELAYED", "FAILED"):
            return unknown
        seen = view["close_ms"]
        if (type(seen) is not int or not 0 < seen <= close or seen % INTERVAL_MS
                or view["paper_only"] is not True or view["orders_enabled"] is not False
                or not seen <= _ms(view["checked"]) <= asof):
            return unknown
        timing = dict(close_ms=seen, gap_bars=(close - seen) // INTERVAL_MS)
        if status == "FAILED":
            return dict(state="FAILED", **timing)
        if (status == "DELAYED") != (seen != close):
            return unknown
        if seen != close:
            return dict(state="DELAYED", **timing)
        check = view.get("chart_check", {})
        if check.get("status") == "DIFFERENT":
            return dict(state="PRICE_CONFLICT", **timing)
        if check.get("status") != "MATCHED":
            return dict(state="NO_COMPARISON", **timing)
        if chart_conflict(observations):
            return unknown
        if view["ledger"]["close"] != report["market"]["bars"][-1]["close"]:
            return dict(state="PRICE_CONFLICT", **timing)
        # Invoke the same ledger reconciliation and public risk checks as
        # the paper guard. No private policy, balance or pending order here.
        reason = check_feed(report, state([]))
        if reason is not None:
            if reason not in ("DAILY_STOP", "DRAWDOWN_HALT", "INVALID_LEDGER", "INVALID_RISK"):
                return unknown
            return dict(state=reason, **timing)
        return dict(state="POSITION_OPEN" if view["ledger"]["quantity"] else "MATCHED", **timing)
    except (ArithmeticError, LookupError, TypeError, ValueError, AttributeError, OSError):
        return unknown


def check_bar(bars: list, policy: dict) -> str | None:
    """Recheck raw APEX at one completed pending-buy bar, without later bars."""
    try:
        _policy(policy)
        validate_candles(bars, min_bars=LOOKBACK)
        market = dict(bars=bars[-LOOKBACK:], close_ms=bars[-1]["timestamp_ms"] + INTERVAL_MS)
        # A policy committed exactly at a close applies from the next bar.
        if policy["version"] and policy["effective_ms"] >= market["close_ms"]:
            return "INVALID_POLICY"
        apex = run(market, "APEX")
        veto, rms = apex["metrics"]["거부권"], apex["metrics"]["20봉 변동성(%)"]
        if (apex["status"] != "COMPLETE" or veto not in ("미발동", "발동")
                or not _number(rms) or rms < 0):
            return "CALCULATION_FAILED"
        if veto == "발동" or rms > policy["limits"]["volatility_bps"] / 100:
            return "VOLATILITY_VETO"
        return None
    except _Denied as exc:
        return str(exc)
    except ValueError:
        return "INVALID_BARS"
    except Exception:
        return "CALCULATION_FAILED"


def _controls(frozen, evidence):
    names = ("SHIELD", "EXECUTOR")
    rows = first_round(frozen, calculate, names)
    ids = {k: evidence[k + "_id"] for k in ("bars", "ledger", "risk")}
    if len(rows) != len(names):
        raise _Denied("CALCULATION_FAILED")
    for name, row, flag in zip(names, rows, ("veto", "entry_blocked")):
        Agent(name).review(row)
        if row["frame_id"] != frozen["id"] or row["input_ids"] != ids:
            raise _Denied("CALCULATION_FAILED")
        metrics = row["metrics"]
        # Bind each assessment to its actual inputs, excluding poll timestamps.
        evidence[name.lower() + "_id"] = identity(dict(agent=name, inputs=ids, metrics=metrics))
        for reason in metrics.get("reasons", []):
            if reason not in evidence["reasons"]:
                evidence["reasons"].append(reason)
        if (row["status"] != "OBSERVED" or row["verifiable"] is not True
                or row["missing"] or metrics.get(flag) is not False
                or metrics.get("reasons") != [] or metrics.get("basis") != "ENTRY"
                or metrics.get("held") != 0 or metrics.get("close") != frozen["inputs"]["bars"][-1]["close"]):
            if not evidence["reasons"]:
                evidence["reasons"].append("CALCULATION_FAILED")
    if evidence["reasons"]:
        raise _Denied("SHIELD_VETO")


def _personal(book, bars, limits):
    """Reconcile a flat private book without borrowing any observer balances."""
    if book["pending"] is not None:
        raise _Denied("ORDER_PENDING")
    if _number(book["quantity"]) and book["quantity"] > 0:
        raise _Denied("POSITION_OPEN")
    amounts = ("cash", "equity", "quantity", "average_entry", "realized", "unrealized",
               "fees", "spread", "slippage", "day_open", "peak")
    equity, peak, opening = book["equity"], book["peak"], book["day_open"]
    if (not all(_number(book[k]) for k in amounts)
            or not all(type(book[k]) is bool for k in ("daily_stopped", "drawdown_halted"))
            or not isinstance(book["history"], list) or book["cash"] != equity or min(equity, opening) <= 0
            or peak < max(INITIAL_EQUITY, equity, opening)
            or any(book[k] != 0 for k in ("quantity", "average_entry", "unrealized"))
            or min(book["fees"], book["slippage"], book["spread"]) < 0
            or not _matches(equity, INITIAL_EQUITY + book["realized"])):
        raise _Denied("INVALID_LEDGER")
    drawdown_floor = peak * (1 - limits["drawdown_bps"]/10000)
    if book["drawdown_halted"] or equity <= drawdown_floor:
        raise _Denied("DRAWDOWN_HALT")
    close, price = book["close_ms"], book["price"]
    # Book.mark rolls its UTC day on the bar's open, including the first
    # mark after an idle gap. A 00:00 close still belongs to yesterday.
    new_day = type(close) is int and (close - INTERVAL_MS) // _DAY < bars[-1]["timestamp_ms"] // _DAY
    daily_floor = (equity if new_day else opening) * (1 - limits["daily_bps"]/10000)
    if (book["daily_stopped"] and not new_day) or equity <= daily_floor:
        raise _Denied("DAILY_STOP")
    if close is None:
        if (price is not None or book["history"] or equity != INITIAL_EQUITY
                or peak != equity or opening != equity
                or any(book[k] for k in ("fees", "slippage", "spread", "realized"))):
            raise _Denied("INVALID_LEDGER")
    elif (type(close) is not int or close % INTERVAL_MS or not 0 < close <= bars[-1]["timestamp_ms"] + INTERVAL_MS
          or not _number(price) or price <= 0
          or any(b["timestamp_ms"] + INTERVAL_MS == close and b["close"] != price for b in bars)):
        raise _Denied("INVALID_LEDGER")

    # Same cost model as the observer, evaluated on the owner's capital.
    price = bars[-1]["close"]
    quantity = equity * POLICY["allocation"] / price
    quote = simulate_fill(side="BUY", quantity=quantity, reference_price=price,
                          available_volume=bars[-1]["volume"],
                          max_participation=limits["participation_bps"]/10000,
                          **{k: POLICY[k] for k in ("spread_bps", "slippage_bps", "fee_bps")})
    if quote is None:
        raise _Denied("CAPACITY_REJECTED")
    estimate = quote.notional + quote.fee
    if not all(_number(n) and n > 0 for n in (estimate, quantity)) or quantity <= _DUST:
        raise _Denied("CALCULATION_FAILED")
    # A full entry immediately consumes the spread, slippage and fee. Check
    # both the gross debit and the resulting mark at the known close, just
    # as the book does on order creation and again before each pending fill.
    exposure = limits["exposure_bps"]/10000
    position = quote.quantity * price
    projected = book["cash"] - estimate + position
    if (not _number(projected) or projected <= 0 or estimate > min(book["cash"], equity * exposure)
            or position > projected * exposure):
        raise _Denied("EXPOSURE_REJECTED")
    if projected <= drawdown_floor:
        raise _Denied("DRAWDOWN_HALT")
    if projected <= daily_floor:
        raise _Denied("DAILY_STOP")
    return float(quantity), float(estimate)


def check_entry(report: dict, policy: dict, book: dict) -> dict:
    """Recalculate V26, both independent vetoes and a separate personal quote."""
    evidence = dict(reasons=[])
    price = 0.
    try:
        frozen = _current(report, policy)
        inputs = frozen["inputs"]
        bars = inputs["bars"]
        price = float(bars[-1]["close"])
        evidence.update(close_ms=frozen["close_ms"], policy_version=policy["version"],
                        market_id=identity(dict(source=frozen["source"], symbol=frozen["symbol"], bars=bars)),
                        policy_id=identity(policy), book_id=identity(book),
                        **{k+"_id": identity(inputs[k]) for k in ("bars", "ledger", "risk")})
        market = dict(bars=bars, close_ms=frozen["close_ms"])
        rows = run(market, "ALL")
        if "meeting" in report["market"] and inspect_market(report["market"]) != rows:
            raise _Denied("CALCULATION_FAILED")
        evidence.update(verdict=rows["COMMANDER"]["decision"], rows_id=identity(rows))
        _controls(frozen, evidence)
        if rows["COMMANDER"]["status"] != "COMPLETE":
            raise _Denied("CALCULATION_FAILED")
        if evidence["verdict"] != "LONG":
            raise _Denied("NO_LONG")
        quantity, estimate = _personal(book, bars, policy["limits"])
        return dict(eligible=True, reason="READY", quantity=quantity, estimate=estimate,
                    price=price, evidence=evidence)
    except _Denied as exc:
        reason = str(exc)
    except Exception:
        reason = "CALCULATION_FAILED"
    if not evidence["reasons"]:
        evidence["reasons"].append(reason)
    return dict(eligible=False, reason=reason, quantity=0., estimate=0., price=price, evidence=evidence)
