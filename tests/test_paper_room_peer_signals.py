"""Offline comparisons on aligned, closed five-minute windows."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from agents.analysis_app import compare_venues, market_view
from agents.analysis_peer_signals import calculate
from agents.analysis_team import Agent, calculate as original, canonical, first_round, frame, identity
from agents.analysis_team_review import review
from agents.analysis_team_roles import ROLES
from agents.analysis_team_signals import _hunter
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_rule_evidence import flat
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_rule_evidence import flat
    from test_paper_room_team_controls import report


def peer(symbol, *, close=100., prior=100., volume=1000.):
    bars = flat()[-21:]
    bars[-11].update(close=prior, high=max(100., prior), low=min(100., prior))
    bars[-1].update(close=close, high=max(100., close), low=min(100., close), volume=volume)
    stamp = bars[-1]["timestamp_ms"] + INTERVAL_MS
    okx = symbol == "BTCUSDT"
    return dict(source="OKX" if okx else "BYBIT", symbol=symbol, bars=bars,
                received_ms=stamp+6000, provider_ms=None if okx else stamp+5000)


def snapshot(**extra):
    frozen = frame(report(flat()))
    frozen["inputs"].update(extra)
    frozen["id"] = identity({k: v for k, v in frozen.items() if k != "id"})
    return frozen


def observation(role, **extra):
    return Agent(role).observe(snapshot(**extra))


class PeerSignalTests(TestCase):
    def test_original_payloads_remain_byte_identical_outside_current_scope(self):
        frozen = snapshot()
        for name in ROLES:
            obs = Agent(name).observe(frozen)
            self.assertEqual(canonical(calculate(obs)), canonical(original(obs)), name)
        for name in ("HUNTER", "FLOW"):
            obs = observation(name, universe={"ETHUSDT": peer("ETHUSDT")}, flow=peer("BTCUSDT"))
            for change in (dict(status="DELAYED"), dict(source="CSV", status="HISTORY"),
                           dict(symbol="ETHUSDT"), dict(source="OKX"), dict(asof_ms=obs["close_ms"]+INTERVAL_MS)):
                invalid = dict(obs, **change)
                self.assertEqual(canonical(calculate(invalid)), canonical(original(invalid)))
            for bar in obs["inputs"]["bars"]:
                bar["volume"] = 0.
            self.assertEqual(calculate(obs), original(obs))
            self.assertEqual(calculate(obs)["status"], "INSUFFICIENT")

    def test_universe_ranks_relative_changes_separately_from_selection(self):
        eth = peer("ETHUSDT", close=102., prior=98., volume=1299.99)
        sol = peer("SOLUSDT", close=96., prior=104., volume=1300.)
        obs = observation("HUNTER", universe={"SOLUSDT": sol, "ETHUSDT": eth})
        before = deepcopy(obs)
        row = calculate(obs)
        self.assertEqual(obs, before)
        self.assertEqual((row["status"], row["family"], row["direction"]), ("PARTIAL", "PRICE", "WAIT"))
        metrics = row["metrics"]
        self.assertEqual(metrics["observed_symbols"], 3)
        for key, value in original(obs)["metrics"].items():
            if key != "observed_symbols":
                self.assertEqual(metrics[key], value)
        ranking = metrics["universe"]
        self.assertEqual([(r["rank"], r["symbol"], r["candidate"]) for r in ranking],
                         [(1, "ETHUSDT", False), (2, "BTCUSDT", False), (3, "SOLUSDT", True)])
        self.assertAlmostEqual(ranking[0]["change5_pct"], 2.)
        self.assertAlmostEqual(ranking[0]["previous5_pct"], (100/98-1)*100)
        self.assertAlmostEqual(ranking[2]["relative_pct"], -4.)
        self.assertEqual(ranking[2]["volume_ratio"], 1.3)
        self.assertEqual(ranking[0]["provider_ms"], eth["provider_ms"])
        self.assertEqual(ranking[2]["received_ms"], sol["received_ms"])
        self.assertIsNone(ranking[1]["received_ms"])
        self.assertIsNone(ranking[1]["provider_ms"])
        self.assertIn("거래량 기준 미달", ranking[0]["reason"])
        self.assertIn("거래량과 5봉 변동 폭", ranking[1]["reason"])
        self.assertIn("재검토", ranking[2]["reason"])
        for r in ranking:
            self.assertTrue(any(r["symbol"] in line and r["reason"] in line for line in row["evidence"]))
        self.assertNotIn("관측 종목이 하나", canonical(row))

    def test_tied_rank_keeps_shared_place_and_unrounded_existing_thresholds(self):
        eth = peer("ETHUSDT", volume=1300.)
        sol = peer("SOLUSDT", close=98., volume=2400.)
        first = calculate(observation("HUNTER", universe={"SOLUSDT": sol, "ETHUSDT": eth}))
        again = calculate(observation("HUNTER", universe={"ETHUSDT": eth, "SOLUSDT": sol}))
        self.assertEqual(first, again)
        rows = first["metrics"]["universe"]
        self.assertEqual([r["rank"] for r in rows], [1, 1, 3])
        self.assertIn("5봉 변동 폭 기준 미달", rows[1]["reason"])
        for price in (100.299999, 100.30, 100.300001, 99.699999, 99.7, 99.700001):
            item = peer("ETHUSDT", close=price, volume=1300.)
            obs = observation("HUNTER", universe={"ETHUSDT": item})
            obs["inputs"]["bars"][-1].update(close=101., high=101.)
            findings = calculate(obs)
            rows = findings["metrics"]["universe"]
            self.assertEqual([r["symbol"] for r in rows], ["BTCUSDT", "ETHUSDT"])
            self.assertEqual(rows[1]["candidate"], _hunter(item["bars"])["metrics"]["candidate"])
            self.assertAlmostEqual(rows[1]["relative_pct"], price-101.)
            self.assertTrue(any("SOLUSDT" in m for m in findings["missing"]))

    def test_invalid_peer_never_supplies_a_rank_or_removes_a_valid_symbol(self):
        sol = peer("SOLUSDT", close=104., volume=1500.)
        stale = deepcopy(sol["bars"])
        for b in stale:
            b["timestamp_ms"] -= INTERVAL_MS
        empty = [dict(b, volume=0.) for b in sol["bars"]]
        invalid = [None, {}, dict(sol, source="OKX"), dict(sol, symbol="ETHUSDT"),
                   dict(sol, received_ms=sol["received_ms"]+5000), dict(sol, provider_ms=sol["received_ms"]+1001),
                   dict(sol, bars=stale), dict(sol, bars=empty), dict(sol, bars=sol["bars"][1:]),
                   dict(sol, instruction="UNTRUSTED_PAYLOAD")]
        for bad in invalid:
            result = calculate(observation("HUNTER", universe={"SOLUSDT": bad, "ETHUSDT": peer("ETHUSDT")}))
            self.assertEqual([r["symbol"] for r in result["metrics"]["universe"]], ["BTCUSDT", "ETHUSDT"])
            self.assertTrue(any("SOLUSDT" in m for m in result["missing"]))
            self.assertNotIn("UNTRUSTED_PAYLOAD", canonical(result))
        for raw in (None, [], {}, {"UNKNOWN": sol}, {"SOLUSDT": invalid[2]}):
            solo = calculate(observation("HUNTER", universe=raw))
            self.assertNotIn("universe", solo["metrics"])
            self.assertEqual(solo["metrics"]["observed_symbols"], 1)
            self.assertEqual(solo["status"], "PARTIAL")

    def test_flow_uses_each_venues_baseline_and_the_existing_okx_denominator(self):
        for price in (99., 100., 101.):
            okx = peer("BTCUSDT", close=price)
            for b in okx["bars"][:-1]:
                b["volume"] = 10.
            okx["bars"][-1]["volume"] = 30.
            obs = observation("FLOW", flow=okx)
            data = calculate(obs)
            metrics = data["metrics"]
            self.assertEqual((data["status"], data["direction"], data["family"]), ("PARTIAL", "WAIT", "VOLUME"))
            self.assertEqual(metrics["volume_ratio"], 1.)
            self.assertEqual(metrics["peer"]["volume_ratio"], 3.)
            self.assertEqual(metrics["peer"]["close"], price)
            self.assertEqual(metrics["peer"]["source"], "OKX")
            self.assertIsNone(metrics["peer"]["provider_ms"])
            self.assertEqual(metrics["peer"]["received_ms"], okx["received_ms"])
            self.assertEqual(metrics["peer"]["price_diff_bps"], (100./price-1)*10000)
            self.assertEqual(data["missing"], original(obs)["missing"])
            self.assertIn("스프레드", data["counter"][0])
            self.assertIn("의도", data["counter"][0])
            self.assertNotIn("spread", metrics["peer"])
            # Compare the same close against the full chart's displayed sign.
            bars = candles(200)
            for b in bars:
                b.update(open=100., close=100., high=100., low=100., volume=1000.)
            primary = market_view(bars)
            right = deepcopy(bars)
            right[-1].update(close=price, low=min(100., price), high=max(100., price))
            chart = compare_venues(primary, dict(market_view(right), checked="fixture"))
            self.assertEqual(chart["difference_bps"], metrics["peer"]["price_diff_bps"])

    def test_zero_denominator_future_and_nonfinite_peers_do_not_create_comparisons(self):
        okx = peer("BTCUSDT")
        blank = [dict(b, volume=0.) for b in okx["bars"]]
        huge = [dict(b, volume=1e308) for b in okx["bars"]]
        future = [dict(b, timestamp_ms=b["timestamp_ms"]+INTERVAL_MS) for b in okx["bars"]]
        for invalid in (None, [], dict(okx, bars=blank), dict(okx, bars=huge), dict(okx, bars=future),
                        dict(okx, provider_ms=okx["received_ms"]), dict(okx, source="BYBIT"),
                        dict(okx, received_ms=okx["received_ms"]+5000), peer("BTCUSDT", close=1e-310)):
            obs = observation("FLOW", flow=invalid)
            row = calculate(obs)
            self.assertEqual(row["metrics"], original(obs)["metrics"])
            self.assertEqual((row["direction"], row["status"]), ("WAIT", "PARTIAL"))
            self.assertTrue(any("OKX" in m for m in row["missing"]))
            canonical(row)

    def test_extreme_finite_prices_or_volumes_cannot_create_a_synthetic_rank_or_gap(self):
        eth = peer("ETHUSDT", close=1e308)
        eth["bars"][-6].update(low=1e-300, close=1e-300)
        obs = observation("HUNTER", universe={"ETHUSDT": eth})
        self.assertNotIn("universe", calculate(obs)["metrics"])
        obs = observation("HUNTER", universe={"ETHUSDT": peer("ETHUSDT")})
        for bar in obs["inputs"]["bars"][:-1]:
            bar["volume"] = 1e308
        self.assertNotIn("universe", calculate(obs)["metrics"])
        obs = observation("FLOW", flow=peer("BTCUSDT", close=1e308))
        obs["inputs"]["bars"][-1].update(low=1e-300, open=1e-300, close=1e-300)
        self.assertNotIn("peer", calculate(obs)["metrics"])

    def test_only_two_roles_observe_peers_and_no_new_vote_or_order_is_authorized(self):
        peer_frame = snapshot(universe={"ETHUSDT": peer("ETHUSDT", close=103., volume=1400.)},
                              flow=peer("BTCUSDT", close=105.))
        with patch("socket.socket", side_effect=AssertionError("unexpected network")):
            standard = review(first_round(snapshot(), original))
            opinions = first_round(peer_frame, calculate)
        result = review(opinions)
        self.assertEqual(result["families"], standard["families"])
        self.assertEqual(result["votes"], standard["votes"])
        self.assertEqual(result["decision"], standard["decision"])
        self.assertFalse(result["orders_enabled"] or result["used_for_book"])
        self.assertTrue(result["entry_blocked"])
        for row in opinions:
            observed = set(row["input_ids"]) & {"universe", "flow"}
            self.assertEqual(observed, {"HUNTER": {"universe"}, "FLOW": {"flow"}}.get(row["agent"], set()))
            if observed:
                self.assertTrue(row["verifiable"])
                self.assertEqual(Agent(row["agent"]).vote(row), "WAIT")
                for key in observed:
                    self.assertEqual(row["input_ids"][key], identity(peer_frame["inputs"][key]))
