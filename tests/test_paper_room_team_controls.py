"""Independent control opinions over reconciled, local paper replays."""
from copy import deepcopy
from datetime import datetime, timezone
import unittest
from unittest.mock import patch

from agents.analysis_observers import _ledger
from agents.analysis_team import Agent, first_round, frame
from agents.analysis_team_controls import NAMES, analyze
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room import INITIAL_EQUITY, POLICY, replay
from agents.paper_room_checks import verify_risk
if __package__:
    from .test_paper_room import candles
else:
    from test_paper_room import candles


def report(bars):
    trace = replay(bars, trace=True)
    steps = trace["timeline"]
    checks = verify_risk(steps, bars, summaries=trace["summaries"], with_levels=True)
    book = _ledger(dict(_evidence=(bars, steps, {}), summary=trace["summary"], risk_checks=checks))
    close = bars[-1]["timestamp_ms"] + INTERVAL_MS
    checked = datetime.fromtimestamp(close/1000 + 10, timezone.utc).isoformat()
    view = dict(status="CURRENT", orders_enabled=False, paper_only=True, close_ms=close, checked=checked,
                chart_check={"status": "MATCHED"}, ledger=book)
    return dict(status="CURRENT", symbol="BTCUSDT", source="BYBIT", asof=checked,
                orders_enabled=False, paper_only=True, live_trading_approved=False,
                observations={"bybit": view}, market=dict(bars=bars, close_ms=close))


def opinion(name, data):
    agent = Agent(name)
    return agent.analyze(agent.observe(frame(data)), analyze)


class ControlTests(unittest.TestCase):
    def test_first_round_reconciles_real_costs_without_orders_or_peer_inputs(self):
        data = report(candles(68))
        view = data["observations"]["bybit"]
        view["forecasts"] = dict(status="VERIFIED", orders_enabled=False, checked=view["checked"],
                                 agents={n: dict(scored=3, brier=.5, frequency_brier=.75)
                                         for n in ("ATLAS", "ECHO", "ORBIT")})
        frozen = frame(data)
        before = deepcopy(frozen)
        rows = {row["agent"]: row for row in first_round(frozen, analyze, NAMES)}
        self.assertEqual(frozen, before)
        self.assertEqual(set(rows), set(NAMES))
        for name, row in rows.items():
            self.assertEqual(row["status"], "OBSERVED", name)
            self.assertEqual(Agent(name).vote(row), "WAIT")
            self.assertTrue(row["verifiable"])
        self.assertEqual(set(rows["AUDITOR"]["input_ids"]), {"ledger", "outcomes"})
        self.assertEqual(set(rows["SHIELD"]["input_ids"]), {"ledger", "risk", "bars"})
        self.assertFalse(rows["SHIELD"]["metrics"]["veto"])
        audit = rows["AUDITOR"]["metrics"]
        self.assertEqual(audit["closed_trades"], 1)
        self.assertAlmostEqual(audit["net_pnl"], view["ledger"]["costs"]["realized"])
        self.assertEqual(audit["forecast_scores"]["ECHO"]["difference"], -.25)
        self.assertEqual(audit["forecast_scores"]["ATLAS"]["scored"], 3)
        view["forecasts"]["checked"] = "2099-01-01T00:00:00+00:00"
        self.assertNotIn("outcomes", frame(data)["inputs"])
        self.assertEqual(opinion("AUDITOR", data)["status"], "PARTIAL")

    def test_cost_estimate_only_uses_closed_data_and_policy(self):
        data = report(candles(55))
        row = opinion("EXECUTOR", data)
        quote = row["metrics"]
        self.assertFalse(quote["entry_blocked"])
        self.assertEqual(quote["cash"], INITIAL_EQUITY)
        planned = INITIAL_EQUITY * POLICY["allocation"]
        self.assertAlmostEqual(quote["quantity"] * quote["close"], planned)
        self.assertAlmostEqual(quote["spread"], planned * POLICY["spread_bps"] / 20000)
        self.assertAlmostEqual(quote["slippage"], planned * POLICY["slippage_bps"] / 10000)
        gross = planned + quote["spread"] + quote["slippage"]
        self.assertAlmostEqual(quote["fee"], gross * POLICY["fee_bps"] / 10000)
        self.assertAlmostEqual(quote["cost"], quote["fee"] + quote["spread"] + quote["slippage"])
        self.assertNotIn("pending", frame(data)["inputs"]["ledger"])
        self.assertEqual(data["observations"]["bybit"]["ledger"]["buys"], 0)

    def test_open_position_prohibits_an_additional_entry(self):
        data = report(candles(56))
        risk = opinion("SHIELD", data)["metrics"]
        self.assertTrue(risk["veto"])
        self.assertIn("POSITION_OPEN", risk["reasons"])
        execution = opinion("EXECUTOR", data)["metrics"]
        self.assertEqual(execution["basis"], "EXIT")
        self.assertEqual(execution["quantity"], execution["held"])
        self.assertAlmostEqual(execution["cash"] + execution["held"]*execution["close"], execution["equity"])
        audit = opinion("AUDITOR", data)
        self.assertEqual(audit["status"], "PARTIAL")
        self.assertIsNone(audit["metrics"]["net_win_rate"])
        self.assertEqual(audit["metrics"]["closed_trades"], 0)
        self.assertGreater(audit["metrics"]["fees_paid"], 0)

    def test_daily_and_drawdown_stop_override_price_recovery(self):
        bars = candles(57)
        bars[55].update(low=30., close=30.)
        data = report(bars)
        book = data["observations"]["bybit"]["ledger"]
        self.assertGreater(book["equity"], book["levels"]["daily_floor"])
        risk = opinion("SHIELD", data)["metrics"]
        self.assertTrue(risk["veto"])
        self.assertTrue({"DAILY_STOP", "DRAWDOWN_HALT"} <= set(risk["reasons"]))
        self.assertEqual(opinion("ATLAS", data)["metrics"]["agenda"], "위험 정지 검토")

    def test_capacity_cost_and_volatility_veto_use_existing_limits(self):
        bars = candles(55)
        bars[-1]["volume"] = 0.
        data = report(bars)
        for name in ("SHIELD", "EXECUTOR"):
            result = opinion(name, data)["metrics"]
            self.assertIn("CAPACITY_REJECTED", result["reasons"])
            self.assertNotIn("cost", result)
        noisy = candles(55)
        noisy[-1].update(close=140., high=140.)
        risk = opinion("SHIELD", report(noisy))["metrics"]
        self.assertTrue(risk["veto"])
        self.assertIn("VOLATILITY_VETO", risk["reasons"])
        normal = report(candles(55))
        with patch.dict(POLICY, entry_cost_cap=POLICY["allocation"]):
            self.assertIn("EXPOSURE_REJECTED", opinion("SHIELD", normal)["metrics"]["reasons"])

    def test_missing_delayed_or_unverified_data_never_estimates_an_entry(self):
        data = report(candles(55))
        view = data["observations"]["bybit"]
        for case in (dict(data, status="HISTORY"), dict(data, status="DELAYED"),
                     dict(data, observations={}), dict(data, observations={"bybit": dict(view, orders_enabled=True)}),
                     dict(data, observations={"bybit": dict(view, checked="2021-01-01T00:00:00+00:00")}),
                     dict(data, observations={"bybit": dict(view, chart_check={"status": "MISMATCH"})})):
            row = opinion("SHIELD", case)
            self.assertTrue(row["metrics"]["veto"])
            self.assertFalse(row["verifiable"])
            self.assertIn("MISSING_LEDGER", row["metrics"]["reasons"])
            self.assertTrue(opinion("EXECUTOR", case)["metrics"]["entry_blocked"])
        obs = Agent("SHIELD").observe(frame(data))
        obs["asof_ms"] = obs["close_ms"] + INTERVAL_MS
        self.assertIn("STALE_MARKET", analyze(obs)["metrics"]["reasons"])

    def test_malformed_numbers_inconsistent_books_and_floors_fail_closed(self):
        base = Agent("SHIELD").observe(frame(report(candles(68))))
        for path, value, reason in (
                (("ledger", "equity"), float("nan"), "INVALID_LEDGER"),
                (("ledger", "quantity"), True, "INVALID_LEDGER"),
                (("ledger", "costs", "fees"), 0., "INVALID_LEDGER"),
                (("ledger", "closed", "net_pnl"), 50., "INVALID_LEDGER"),
                (("ledger", "buys"), 12, "INVALID_LEDGER"),
                (("ledger", "close"), 32., "INVALID_LEDGER"),
                (("risk", "daily_stopped"), 0, "INVALID_RISK"),
                (("risk", "daily_floor"), 10., "INVALID_RISK"),
                (("risk", "current_drawdown_pct"), -1, "INVALID_RISK"),
                (("bars", -1, "volume"), -1, "INVALID_BARS")):
            with self.subTest(path=path):
                obs = deepcopy(base)
                target = obs["inputs"]
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
                result = analyze(obs)
                self.assertTrue(result["metrics"]["veto"])
                self.assertEqual(result["metrics"]["reasons"], [reason])
        with patch("agents.analysis_team_controls.simulate_fill", side_effect=OverflowError):
            self.assertTrue(analyze(base)["metrics"]["veto"])

    def test_agenda_and_counterexamples_are_derived_before_any_peer_ballot(self):
        bars = candles(55)
        base = report(bars)
        self.assertEqual(opinion("ATLAS", base)["metrics"]["agenda"], "상단 돌파 검증")
        prior = opinion("DEVIL", base)["metrics"]
        self.assertEqual(prior["tested_breaks"], len(bars)-21)
        self.assertEqual(prior["failed_breaks"], 0)
        bars[-1].update(low=100., close=100.)
        changed = opinion("DEVIL", report(bars))
        self.assertEqual(changed["metrics"]["failed_breaks"], 1)
        self.assertIn("1건", changed["counter"][0])
        self.assertEqual(changed["metrics"]["tested_breaks"], prior["tested_breaks"])
