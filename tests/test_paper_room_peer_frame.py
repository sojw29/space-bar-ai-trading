"""Research source admission, old-session replay, isolation and public/private boundary."""
from copy import deepcopy
from datetime import timedelta
import json
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_team as btc
from agents import analysis_team_session as session
from agents.analysis_app import Research, _analysis_response, market_view
from agents.analysis_team_answers import answer
from agents.analysis_team_scene import scene
from agents.analysis_team_review import review
from agents.ohlcv_indicators_v225 import completed_bars
from agents.paper_room_advisors import TRAIN_BARS

if __package__:
    from .test_paper_room_observer import NOW, market
    from .test_paper_room_peer_signals import peer
    from .test_paper_room_rule_evidence import flat
    from .test_paper_room_team_controls import report
    from .test_paper_room_workspace import history, workspace_seed
else:
    from test_paper_room_observer import NOW, market
    from test_paper_room_peer_signals import peer
    from test_paper_room_rule_evidence import flat
    from test_paper_room_team_controls import report
    from test_paper_room_workspace import history, workspace_seed


def source():
    return dict(report(flat()), peers=dict(universe={"ETHUSDT": peer("ETHUSDT", close=102., volume=1400.),
                                                     "SOLUSDT": peer("SOLUSDT", close=97.)},
                                           flow=peer("BTCUSDT", close=99.)))


class PeerRound(TestCase):
    def test_chart_dispute_withholds_only_affected_comparisons_on_new_rounds(self):
        current = source()
        before = session.frame(current)
        initial = session.first_round(before, session.calculate)
        original = btc.canonical(initial)
        difference = dict(status="DIFFERENT", differences=1, fields=["close"],
                          first_close_ms=current["market"]["close_ms"])
        for venue in ("bybit", "okx"):
            changed = deepcopy(current)
            changed["observations"].setdefault(venue, {})["chart_check"] = difference
            frozen = session.frame(changed)
            inputs = frozen["inputs"]
            self.assertNotIn("flow", inputs)
            for key in ("paired", "universe"):
                self.assertEqual(key in inputs, venue == "okx")
            rows = session.first_round(frozen, session.calculate)
            data = dict(frame=frozen, opinions=rows)
            flow = answer(data, "FLOW", "OKX와 Bybit의 종가 차이는?")["answer"]
            self.assertNotIn("101.01bp", flow)
            self.assertIn("검증한 기록이 없습니다", flow)
            hunter = answer(data, "HUNTER", "이더리움과 비트코인을 비교해줘.")["answer"]
            self.assertEqual("ETHUSDT 5봉" in hunter, venue == "okx")
            self.assertEqual(review(rows)["votes"], review(initial)["votes"])
        self.assertEqual(session.frame(current), before)
        self.assertEqual(btc.canonical(initial), original)

    def test_research_replay_is_independent_of_later_feeds_and_cannot_change_votes(self):
        current = source()
        close = current["market"]["close_ms"]
        request = dict(action="research", agent="ALL", source="BYBIT", close_ms=close)
        prior = review(btc.first_round(btc.frame(current), btc.calculate))
        history = []
        with patch("agents.analysis_peers.fetch_public", side_effect=AssertionError):
            initial = session.research(request, current, history)
            history.append(dict(seq=1, kind="RESEARCH", created_ms=close+11000, data=initial))
            before = btc.canonical(history)
            current["peers"]["universe"]["ETHUSDT"]["bars"][-1]["close"] = 100.
            del current["peers"]
            rows = initial["opinions"]
            for row in rows:
                self.assertEqual("universe" in row["input_ids"], row["agent"] == "HUNTER")
                self.assertEqual("flow" in row["input_ids"], row["agent"] == "FLOW")
            self.assertEqual(session.verify_saved(initial, ["HUNTER", "FLOW"]), {"HUNTER":"MATCH","FLOW":"MATCH"})
            reply = answer(initial, "HUNTER", "이더리움과 비트코인을 비교해줘.")
            self.assertIn("ETHUSDT 5봉 +2.0000% · BTC 대비 +2.0000%p · 1위", reply["answer"])
            self.assertNotIn("비교 자료는 없습니다", reply["answer"])
            flow = answer(initial, "FLOW", "OKX와 Bybit의 종가 차이는?")
            self.assertIn("OKX 99", flow["answer"])
            self.assertIn("스프레드", flow["answer"])
            verdict = session.research(dict(request, action="review"), current, history)
            self.assertEqual(before, btc.canonical(history))
        history.append(dict(seq=2, kind="REVIEW", created_ms=close+12000, data=verdict))
        decision = verdict["review"]
        for key in ("votes", "decision", "entry_blocked", "orders_enabled", "families", "shield_veto"):
            self.assertEqual(prior[key], decision[key], key)
        self.assertFalse(decision["orders_enabled"] or decision["used_for_book"])
        for item in decision["exchanges"][-2:]:
            self.assertEqual(item["reference"], reply["reference"])
        rebuilt = scene(json.loads(btc.canonical(history)), session.summary(history))
        self.assertEqual(rebuilt["phase"], "REVIEWED")
        self.assertEqual(rebuilt["entries"][-1]["turns"][-1]["speaker"], "HUNTER")

    def test_malformed_role_data_cannot_cross_the_boundary_or_modify_old_opinions(self):
        current = source()
        invalid = current["peers"]
        invalid["universe"]["ETHUSDT"]["peer_verdict"] = "LONG"
        invalid["universe"]["SOLUSDT"]["received_ms"] = current["market"]["close_ms"]+10001
        invalid["universe"]["XRPUSDT"] = peer("SOLUSDT")
        invalid["flow"]["bars"][-1]["next"] = "BUY"
        self.assertEqual(btc.frame(current), session.frame(current))
        for state in ("DELAYED", "HISTORY"):
            old = dict(source(), status=state)
            self.assertEqual(btc.frame(old), session.frame(old))
        old = btc.frame(current)
        original = dict(frame=old, opinions=btc.first_round(old, btc.calculate),
                        source=old["source"], close_ms=old["close_ms"])
        self.assertEqual(session.verify_saved(original, ["HUNTER", "FLOW"]), {"HUNTER":"MATCH","FLOW":"MATCH"})
        self.assertIn("비교 자료는 없습니다", answer(original, "HUNTER", "이더리움과 비교")["answer"])

    def test_restarted_collector_cannot_rewrite_an_overlapping_close(self):
        current = source()
        before = session.frame(current)
        prior = [dict(seq=1, kind="RESEARCH", created_ms=before["asof_ms"], data=dict(frame=before))]
        changed = deepcopy(current)
        changed["peers"]["universe"]["ETHUSDT"]["bars"][0]["volume"] *= 2
        changed["peers"]["flow"]["bars"][-1]["low"] = 97.
        actual = session.frame(changed, events=prior)
        self.assertNotIn("flow", actual["inputs"])
        self.assertEqual(list(actual["inputs"]["universe"]), ["SOLUSDT"])
        self.assertEqual(session.frame(current, events=prior), before)
        future = [dict(prior[0], created_ms=before["asof_ms"]+1)]
        self.assertEqual(session.frame(changed, events=future), session.frame(changed))


class PublicBoundary(TestCase):
    def test_source_requires_public_reads(self):
        with self.assertRaisesRegex(ValueError, "PUBLIC_READS_REQUIRED"):
            Research([], compare_peers=True)

    def test_supplement_is_internal_and_rate_limit_reaches_existing_chart_guard(self):
        now = NOW + timedelta(seconds=20)
        app = Research(history(TRAIN_BARS), training=workspace_seed(), clock=lambda: now,
                       public=True, compare_peers=True, compare_okx=True)
        bars = completed_bars("BTCUSDT", lambda _:market(), now=now, strict=True)
        app.publish_market("market", market_view(bars))
        app.publish_market("reference", market_view(bars))
        app.next_attempt["news"] = float("inf")
        with patch.object(app.peers, "start") as launch, patch("agents.analysis_app.monotonic", return_value=2):
            app.peers._wait = (52, "HTTP_RATE_LIMITED")
            internal = app.report()
            launch.assert_called_once_with(now, blocked=True)
        self.assertEqual(internal["market_waits"]["bybit"]["remaining_seconds"], 50)
        self.assertEqual(internal["peers"]["flow"]["bars"], bars[-21:])
        public = json.loads(_analysis_response(internal, None)[0])
        self.assertNotIn("peers", public)
        self.assertTrue(public["peer_coverage"]["okx"])
        self.assertEqual(public["peer_coverage"]["symbols"], [])
        self.assertFalse(public["orders_enabled"])
        self.assertIn("peers", internal)

    def test_public_coverage_tracks_comparisons_after_observer_check(self):
        now = NOW + timedelta(seconds=20)
        app = Research(history(TRAIN_BARS), training=workspace_seed(), clock=lambda: now,
                       public=True, compare_peers=True, compare_okx=True)
        bars = completed_bars("BTCUSDT", lambda _:market(), now=now, strict=True)
        for key in ("market", "reference"):
            app.publish_market(key, market_view(bars))
        close = app.latest["close_ms"]
        app.observers = dict(bybit=None, okx=None)
        app.next_attempt.update(news=float("inf"), bybit=float("inf"), okx=float("inf"))
        app.peers._latest["ETHUSDT"] = dict(source="BYBIT", symbol="ETHUSDT", bars=bars,
                                             provider_ms=close+1000, received_ms=close+2000)
        with patch.object(app.peers, "start"), patch("socket.socket", side_effect=AssertionError):
            for venue, symbols, okx in (("bybit", [], False), ("okx", ["ETHUSDT"], False),
                                        (None, ["ETHUSDT"], True)):
                altered = dict(bars[-1], volume=bars[-1]["volume"]+1)
                app.observations = {} if not venue else {
                    venue: dict(checked=now.isoformat(), incident=None, close_ms=close,
                                _price_window=([altered], 1, 0))}
                data = app.report()
                if venue:
                    self.assertEqual(data["observations"][venue]["chart_check"]["status"], "DIFFERENT")
                self.assertEqual(sorted(data["peers"].get("universe", {})), symbols)
                self.assertEqual("flow" in data["peers"], okx)
                public = json.loads(_analysis_response(data, None)[0])
                self.assertNotIn("peers", public)
                self.assertEqual(public["peer_coverage"]["symbols"], symbols)
                self.assertEqual(public["peer_coverage"]["okx"], okx)
                self.assertEqual(public["peer_coverage"].get("blocked_chart"), venue)
