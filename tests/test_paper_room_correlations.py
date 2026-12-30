"""Reproducible, private QUANT contemporaneous-return comparisons."""
from copy import deepcopy
from decimal import localcontext
import json
from statistics import correlation
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_correlations as pairs, analysis_peer_frame as peer
from agents import analysis_team as team, analysis_team_session as session
from agents.analysis_audit_score import parse
from agents.analysis_research_evidence import project
from agents.analysis_research_roles import ResearchAgent
from agents.analysis_team_answers import _opinions
from agents.analysis_team_review import review
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_peer_frame import source
    from .test_paper_room_team_controls import report
else:
    from test_paper_room_peer_frame import source
    from test_paper_room_team_controls import report


def _set(bars, values):
    for bar, price in zip(bars[-21:], values, strict=True):
        bar.update(open=price, high=price, low=price, close=price)


def _market():
    data = source()
    btc, universe = data["market"]["bars"], data["peers"]["universe"]
    _set(btc, [100., 110.]*10 + [100.])
    _set(universe["ETHUSDT"]["bars"], [200., 220.]*10 + [200.])
    _set(universe["SOLUSDT"]["bars"], [220., 200.]*10 + [220.])
    return dict(report(btc), peers=data["peers"])


def _quant(frozen):
    return peer.first_round(frozen, peer.calculate, ("QUANT",))[0]


def _published(data, frozen):
    opinions = peer.first_round(frozen, peer.calculate)
    item = dict(frame=frozen, opinions=opinions, agent="ALL", source=frozen["source"],
                close_ms=frozen["close_ms"], asof=data["asof"])
    return dict(seq=1, kind="RESEARCH", created_ms=frozen["asof_ms"], data=item)


class CorrelationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(patch("socket.socket", side_effect=AssertionError("offline only")))

    def test_only_quant_receives_aligned_closes_without_hunter_votes_or_market_depth(self):
        market = _market()
        before = deepcopy(market)
        frozen = peer.frame(market)
        close, inputs = frozen["close_ms"], frozen["inputs"]
        original = team.frame(market)
        baseline = team.first_round(original, team.calculate)
        rows = peer.first_round(frozen, peer.calculate)
        self.assertEqual(before, market)
        for row in rows:
            self.assertEqual("paired" in row["input_ids"], row["agent"] == "QUANT")
            self.assertEqual("universe" in row["input_ids"], row["agent"] == "HUNTER")
        quant = next(r for r in rows if r["agent"] == "QUANT")
        self.assertEqual(set(quant["input_ids"]), {"bars", "paired"})
        self.assertEqual(quant["input_ids"]["paired"], team.identity(inputs["paired"]))
        self.assertEqual((quant["status"], quant["direction"], quant["family"]), ("PARTIAL", "WAIT", "PRICE"))
        results = quant["metrics"]["correlations"]
        self.assertEqual([r["r"] for r in results], [1., -1.])
        for symbol, row in zip(("ETHUSDT", "SOLUSDT"), results, strict=True):
            raw = inputs["universe"][symbol]
            self.assertEqual(inputs["paired"][symbol],
                             dict(source_id=team.identity(raw), closes=[b["close"] for b in raw["bars"]],
                                  received_ms=raw["received_ms"], provider_ms=raw["provider_ms"]))
            self.assertEqual(row, dict(symbol=symbol, r=row["r"], provider_ms=raw["provider_ms"],
                                       received_ms=raw["received_ms"], start_ms=close-20*I, end_ms=close, samples=20))
        before_review, after_review = review(baseline), review(rows)
        for key in ("decision", "votes", "families", "shield_veto", "orders_enabled", "entry_blocked"):
            self.assertEqual(after_review[key], before_review[key])
        self.assertNotIn("source_id", team.canonical(quant))
        self.assertNotIn("paired", team.Agent("QUANT").observe(frozen)["inputs"])

    def test_simple_returns_not_price_levels_and_no_partial_or_future_series(self):
        market = _market()
        universe = market["peers"]["universe"]
        prices = [100 + i*i/10 for i in range(21)]
        _set(universe["ETHUSDT"]["bars"], prices)
        del universe["SOLUSDT"]
        frozen = peer.frame(market)
        quant = _quant(frozen)
        item, = quant["metrics"]["correlations"]
        btc = [r["close"] for r in market["market"]["bars"][-21:]]
        def returns(xs):
            return [b/a-1 for a, b in zip(xs, xs[1:])]
        self.assertAlmostEqual(item["r"], correlation(returns(btc), returns(prices)), places=12)
        self.assertNotAlmostEqual(item["r"], correlation(btc, prices), places=4)
        self.assertIn("SOLUSDT", " ".join(quant["missing"]))
        close = frozen["close_ms"]
        for change in (lambda p: p.update(provider_ms=close-1),
                       lambda p: p.update(received_ms=close+10001),
                       lambda p: p.update(provider_ms=close+10001),
                       lambda p: p["bars"].pop(), lambda p: p["bars"][1].update(timestamp_ms=close),
                       lambda p: p.update(source="OKX"), lambda p: p.update(symbol="BTCUSDT")):
            bad = deepcopy(market)
            change(bad["peers"]["universe"]["ETHUSDT"])
            self.assertNotIn("paired", peer.frame(bad)["inputs"])
        for status in ("HISTORY", "DELAYED"):
            self.assertNotIn("paired", peer.frame(dict(market, status=status))["inputs"])

    def test_constant_returns_are_undefined_and_tiny_real_differences_are_preserved(self):
        market = _market()
        for prices in ([18.]*21, [2**i for i in range(21)]):
            _set(market["peers"]["universe"]["ETHUSDT"]["bars"], prices)
            row = _quant(peer.frame(market))
            eth, sol = row["metrics"]["correlations"]
            self.assertIsNone(eth["r"])
            self.assertEqual(sol["r"], -1.)
            self.assertIn("수익률이 일정", " ".join(row["missing"]))
        # BTC constant. Even a nonconstant peer cannot give a coefficient.
        self.assertEqual([r["r"] for r in _quant(peer.frame(source()))["metrics"]["correlations"]], [None, None])
        # Ordinary binary floating-point subtraction collapses all these moves.
        values = [10**15 + i for i in range(21)]
        self.assertEqual(len({b/a-1 for a, b in zip(values, values[1:])}), 1)
        with localcontext() as context:
            context.prec = 6
            _set(market["peers"]["universe"]["ETHUSDT"]["bars"], values)
            actual = _quant(peer.frame(market))["metrics"]["correlations"][0]["r"]
        self.assertIsNotNone(actual)
        self.assertAlmostEqual(actual, (3/399)**.5, places=12)

    def test_btc_or_peer_conflicts_do_not_replace_original_inputs(self):
        market = _market()
        saved = _published(market, peer.frame(market))
        original = team.canonical(saved)
        amended = deepcopy(market)
        _set(amended["peers"]["universe"]["ETHUSDT"]["bars"], [99.]*21)
        later = peer.frame(amended, events=[saved])
        self.assertEqual(set(later["inputs"]["paired"]), {"SOLUSDT"})
        conflict = deepcopy(market)
        conflict["observations"]["bybit"]["chart_check"]["differences"] = 1
        self.assertNotIn("paired", peer.frame(conflict)["inputs"])
        altered = deepcopy(market)
        altered["market"]["bars"][-10]["volume"] += 1
        self.assertNotIn("paired", peer.frame(altered, events=[saved])["inputs"])
        self.assertEqual(peer.frame(market, events=[saved]), saved["data"]["frame"])
        # Later public observations cannot replace saved analyst inputs at review.
        decision = session._review(saved["data"], amended)
        self.assertEqual(decision["votes"]["QUANT"], "WAIT")
        self.assertEqual(team.canonical(saved), original)

    def test_old_peer_frame_replays_unchanged_and_new_snapshot_rechecks_saved_evidence(self):
        market = _market()
        frozen = peer.frame(market)
        saved = _published(market, frozen)
        restored = json.loads(team.canonical(saved))
        self.assertEqual(parse(restored, {1: restored})[0]["status"], "ELIGIBLE")
        evidence = project([restored], session.summary([restored]))["evidence"]["inputs"]["paired"]
        self.assertEqual((evidence["count"], evidence["status"]), (2, "READY"))
        self.assertEqual(evidence["id"], team.identity(frozen["inputs"]["paired"]))
        self.assertEqual(session.verify_saved(saved["data"], ["QUANT"]), {"QUANT": "MATCH"})
        previous = deepcopy(frozen)
        del previous["inputs"]["paired"]
        previous["id"] = team.identity({k:v for k,v in previous.items() if k != "id"})
        old = _published(market, previous)
        self.assertEqual(parse(old, {1: old})[0]["status"], "ELIGIBLE")
        old_quant = _opinions(old["data"], None)["QUANT"]
        self.assertNotIn("correlations", old_quant["metrics"])
        self.assertEqual(old_quant, team.first_round(previous, team.calculate, ["QUANT"])[0])
        self.assertEqual(session.verify_saved(old["data"], ["QUANT"]), {"QUANT": "MATCH"})
        self.assertEqual(session._review(old["data"], market)["votes"]["QUANT"], "WAIT")

    def test_rehashed_values_without_matching_underlying_peer_are_rejected(self):
        market = _market()
        frozen = peer.frame(market)
        for change in (lambda p: p.update(source_id="0"*64), lambda p: p.update(provider_ms=p["provider_ms"]-1),
                       lambda p: p["closes"].pop(),
                       lambda p: p.update(closes=[101., *p["closes"][1:]])):
            # Recompute the frame, agent observations and resulting IDs to
            # check independent linkage to the original HUNTER input.
            copy = deepcopy(frozen)
            change(copy["inputs"]["paired"]["ETHUSDT"])
            copy["id"] = team.identity({k:v for k,v in copy.items() if k != "id"})
            event = _published(market, copy)
            self.rejected(event, market)
        for field in ("coefficient", "time", "evidence", "metrics", "permission"):
            event = _published(market, frozen)
            quant = next(r for r in event["data"]["opinions"] if r["agent"] == "QUANT")
            if field == "coefficient":
                quant["metrics"]["correlations"][0]["r"] = 0.25
            elif field == "time":
                quant["metrics"]["correlations"][0]["end_ms"] += I
            elif field == "evidence":
                quant["evidence"][-1] = "잘못된 인용"
            elif field == "metrics":
                del quant["metrics"]["correlations"]
            else:
                del quant["input_ids"]["paired"]
            quant["opinion_id"] = team.identity({k:v for k,v in quant.items() if k != "opinion_id"})
            self.rejected(event, market)

    def rejected(self, event, market):
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            _opinions(event["data"], None)
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            session._review(event["data"], market)
        self.assertEqual(parse(event, {1:event})[0]["status"], "INVALID")
        self.assertEqual(project([event], session.summary([event])), {})

    def test_review_rejects_unbound_windows_and_invalid_coefficients_without_frame(self):
        frozen = peer.frame(_market())
        saved = peer.first_round(frozen, peer.calculate)
        for change in (dict(r=1.01), dict(r=False), dict(samples=19), dict(symbol="SOLUSDT"),
                       dict(received_ms=frozen["asof_ms"]+1), dict(end_ms=frozen["close_ms"]+I)):
            rows = deepcopy(saved)
            quant = next(r for r in rows if r["agent"] == "QUANT")
            quant["metrics"]["correlations"][0].update(change)
            quant["opinion_id"] = team.identity({k:v for k,v in quant.items() if k != "opinion_id"})
            with self.assertRaisesRegex(ValueError, "INCONSISTENT_EVIDENCE"):
                review(rows)

    def test_worker_error_isolated_and_no_hidden_retry(self):
        market = _market()
        frozen = peer.frame(market)
        def compute(obs):
            if obs["agent"] == "QUANT":
                raise RuntimeError()
            return peer.calculate(obs)
        rows = {r["agent"]:r for r in peer.first_round(frozen, compute)}
        self.assertEqual(rows["QUANT"]["status"], "ERROR")
        self.assertIn("universe", rows["HUNTER"]["metrics"])
        with patch.object(ResearchAgent, "analyze", side_effect=AssertionError("no retry")):
            self.assertIsNone(pairs.check(frozen, rows))
        self.assertEqual(review(list(rows.values()))["votes"]["QUANT"], "WAIT")
