"""Owner-specific research controls over reconciled, local-only V26 replay data."""
from copy import deepcopy
from math import sqrt
import unittest
from unittest.mock import patch

from agents.analysis_team import Agent, calculate, first_round, frame, identity, isolated
from agents.analysis_team_controls import NAMES, analyze
from agents.analysis_team_review import review
from agents.paper_room import POLICY

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_rule_evidence import flat
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_rule_evidence import flat
    from test_paper_room_team_controls import report


LIMITS = dict(daily_bps=200, drawdown_bps=500, volatility_bps=200,
              exposure_bps=2000, participation_bps=100)


def policy(data, *, halted=False, **changes):
    return dict(version=7, effective_ms=frame(data)["asof_ms"], halted=halted,
                limits=dict(LIMITS, **changes))


def opinions(data, **changes):
    return first_round(frame(data, policy=policy(data, **changes)), calculate)


def by_name(rows):
    return {r["agent"]: r for r in rows}


def marked_at(equity):
    # The 56th candle is the first held position. Solve its close for an exact
    # target mark, then replay and reconcile the book without editing the ledger.
    bars = candles(56)
    book = report(bars)["observations"]["bybit"]["ledger"]
    close = bars[-1]["close"] + (equity - book["equity"]) / book["quantity"]
    bars[-1].update(close=close, low=close)
    return report(bars)


class RiskControlTests(unittest.TestCase):
    def check(self, rows, expected):
        result = review(rows)
        self.assertEqual(result["decision"], expected)
        self.assertTrue(result["entry_blocked"])
        self.assertFalse(result["orders_enabled"] or result["used_for_book"])
        pair = by_name(rows)
        shield, executor = pair["SHIELD"]["metrics"], pair["EXECUTOR"]["metrics"]
        self.assertEqual(shield["reasons"], executor["reasons"])
        self.assertIs(shield["veto"], executor["entry_blocked"])
        self.assertIs(shield["veto"], bool(shield["reasons"]))
        for key in ("limits", "policy_version", "policy_effective_ms", "policy_halted"):
            self.assertEqual(shield[key], executor[key])
        return shield

    def test_no_policy_preserves_original_control_opinions_and_review_bytes(self):
        # Original canonical output digests on a constant 55-bar, 100 USDT input.
        frozen = frame(report(flat()))
        controls = {n: analyze(Agent(n).observe(frozen)) for n in NAMES}
        self.assertEqual(identity(controls), "e32a01a92a0ed2000bdba42a0c856a4e99a629b5dac4d992b68fd9e24fd20c95")
        self.assertEqual(identity(review(first_round(frozen, calculate))),
                         "59eedb86c7ad13d5e28280543cdda8c618b7f68a4673a259744ab111ef91bae7")

    def test_tighter_floors_include_equality_and_preserve_latched_stops(self):
        for key, kind, metric in (("daily_bps", "DAILY_STOP", "daily_margin"),
                                  ("drawdown_bps", "DRAWDOWN_HALT", "drawdown_margin")):
            for equity in (9949., 9950., 9951.):
                data = marked_at(equity)
                rows = opinions(data, **{key: 50})
                m = self.check(rows, "HALTED" if equity <= 9950 else "RISK_LIMIT")
                self.assertEqual(m[metric], equity-9950)
                self.assertEqual(kind in m["reasons"], equity <= 9950)
                for name in ("ATLAS", "DEVIL"):
                    self.assertEqual(kind in by_name(rows)[name]["metrics"]["guards"], equity <= 9950)
        crash = candles(57)
        crash[55].update(close=30., low=30.)
        resumed = report(crash)
        metrics = self.check(opinions(resumed), "HALTED")
        self.assertGreater(metrics["daily_margin"], 0)
        self.assertTrue({"DAILY_STOP", "DRAWDOWN_HALT"} <= set(metrics["reasons"]))

    def test_volatility_uses_unrounded_rms_even_when_the_display_agrees(self):
        for epsilon in (-1e-10, 1e-10):
            bars = flat()
            close = 100 * (1 + .01 * sqrt(20) + epsilon)
            bars[-1].update(close=close, high=close)
            data = report(bars)
            result = self.check(opinions(data, volatility_bps=100),
                                "RISK_LIMIT" if epsilon > 0 else "MORE_ANALYSIS")
            self.assertEqual(round(result["volatility_pct"], 6), 1.)
            self.assertEqual("VOLATILITY_VETO" in result["reasons"], epsilon > 0)
            self.assertFalse(self.check(opinions(data), "MORE_ANALYSIS")["veto"])

    def test_total_exposure_includes_spread_slippage_and_fee(self):
        data = report(flat())
        tight = self.check(opinions(data, exposure_bps=1000), "RISK_LIMIT")
        self.assertEqual(tight["quantity"] * tight["close"], tight["entry_cost_cap"])
        self.assertAlmostEqual(tight["all_in_cost"], 1000 + tight["spread"] + tight["slippage"] + tight["fee"])
        self.assertEqual(tight["reasons"], ["EXPOSURE_REJECTED"])
        self.assertFalse(self.check(opinions(data, exposure_bps=1001), "WAIT")["veto"])
        # A stricter underlying safeguard still wins over a user setting.
        with patch.dict(POLICY, entry_cost_cap=.09):
            self.assertEqual(self.check(opinions(data), "RISK_LIMIT")["entry_cost_cap"], 900.)

    def test_volume_boundary_and_policy_isolation(self):
        old = deepcopy(POLICY)
        for volume in (1999.999999, 2000.):
            bars = flat()
            bars[-1]["volume"] = volume
            data = report(bars)
            original = deepcopy(data)
            before = self.check(opinions(data), "WAIT")
            tight = self.check(opinions(data, participation_bps=50), "WAIT" if volume == 2000 else "RISK_LIMIT")
            self.assertEqual(tight["capacity"], volume * .005)
            self.assertEqual("CAPACITY_REJECTED" in tight["reasons"], volume < 2000)
            self.assertEqual(self.check(opinions(data), "WAIT"), before)
            self.assertEqual(data, original)
        self.assertEqual(POLICY, old)

    def test_emergency_halt_precedes_entry_limits_without_barring_protective_exit(self):
        data = report(candles(56))
        base = by_name(first_round(frame(data), calculate))["EXECUTOR"]["metrics"]
        rows = opinions(data, halted=True, participation_bps=1, exposure_bps=1)
        metrics = self.check(rows, "HALTED")
        self.assertEqual(metrics["reasons"], ["ADMIN_STOP", "POSITION_OPEN"])
        self.assertEqual(metrics["basis"], "EXIT")
        self.assertEqual(metrics["policy_version"], 7)
        self.assertEqual(metrics["policy_effective_ms"], frame(data)["asof_ms"])
        self.assertEqual(metrics["limits"], dict(LIMITS, participation_bps=1, exposure_bps=1))
        self.assertLess(metrics["entry_capacity"], metrics["quantity"])
        self.assertIn("긴급 정지", review(rows)["reason"])
        for name in ("SHIELD", "EXECUTOR"):
            row = by_name(rows)[name]
            self.assertIn("보호 청산", " ".join(row["evidence"]))
            for field in ("capacity", "quantity", "cost", "fee", "spread", "slippage"):
                self.assertEqual(row["metrics"][field], base[field])
        self.assertIn("ADMIN_STOP", by_name(rows)["ATLAS"]["metrics"]["guards"])

    def test_invalid_and_future_policy_never_fall_back_to_the_base_guard(self):
        data = report(candles())
        good = policy(data)
        invalid = [None, {}, dict(good, halted=1), dict(good, version=0),
                   dict(good, version=True), dict(good, extra=True),
                   dict(good, effective_ms=good["effective_ms"]+1)]
        invalid.extend(dict(good, limits=dict(LIMITS, **{k: value}))
                       for k in LIMITS for value in (0, True, LIMITS[k]+1, 1.5))
        frozen = frame(data)
        with patch("agents.analysis_team_controls.simulate_fill", side_effect=AssertionError("unexpected quote")):
            for name, flag in (("SHIELD", "veto"), ("EXECUTOR", "entry_blocked")):
                obs = Agent(name).observe(frozen)
                for bad in invalid:
                    obs["inputs"]["risk"]["policy"] = bad
                    with self.subTest(agent=name, policy=bad):
                        result = analyze(obs)
                        self.assertEqual(result["status"], "ERROR")
                        self.assertTrue(result["metrics"][flag])
                        self.assertEqual(result["metrics"]["reasons"], ["INVALID_POLICY"])

    def test_missing_ledger_does_not_clear_a_present_emergency_stop(self):
        data = report(candles())
        frozen = frame(data, policy=policy(data, halted=True))
        del frozen["inputs"]["ledger"]
        frozen["id"] = identity({k: v for k, v in frozen.items() if k != "id"})
        rows = first_round(frozen, calculate)
        self.assertEqual(self.check(rows, "HALTED")["reasons"], ["ADMIN_STOP", "MISSING_LEDGER"])
        self.assertFalse(by_name(rows)["SHIELD"]["verifiable"])

    def test_review_blocks_a_disagreement_on_effective_limits_or_time(self):
        for key, value in (("policy_version", 8), ("policy_effective_ms", 1), ("policy_halted", True),
                           ("limits", dict(LIMITS, daily_bps=1))):
            rows = opinions(report(flat()))
            row = by_name(rows)["EXECUTOR"]
            row["metrics"][key] = value
            row["opinion_id"] = identity({k: v for k, v in row.items() if k != "opinion_id"})
            self.assertEqual(review(rows)["decision"], "HALTED")

    def test_isolated_workers_observe_the_same_version_and_stricter_limits(self):
        data = report(candles())
        frozen = frame(data, policy=policy(data, volatility_bps=10))
        names = ("SHIELD", "EXECUTOR")
        rows = first_round(frozen, isolated, names)
        self.assertEqual(rows, first_round(frozen, calculate, names))
        for row in rows:
            self.assertEqual(row["metrics"]["policy_version"], 7)
            self.assertEqual(row["metrics"]["reasons"], ["VOLATILITY_VETO"])
