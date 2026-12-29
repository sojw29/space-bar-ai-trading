"""The optional receipts may change explanations, never paper execution."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_team as btc
from agents import analysis_team_session as session
from agents.analysis_app import Research, _analysis_response, market_view
from agents.analysis_audit_score import target
from agents.analysis_team_answers import answer
from agents.analysis_team_instructions import route
from agents.analysis_team_review import review
from agents.analysis_team_scene import scene
from agents.ohlcv_indicators_v225 import completed_bars
from agents.paper_room_advisors import TRAIN_BARS

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_observer import NOW, market
    from .test_paper_room_peer_frame import source
    from .test_paper_room_team_controls import report
    from .test_paper_room_workspace import history, workspace_seed
else:
    from test_paper_room import candles
    from test_paper_room_observer import NOW, market
    from test_paper_room_peer_frame import source
    from test_paper_room_team_controls import report
    from test_paper_room_workspace import history, workspace_seed


def sample(data):
    close = data["market"]["close_ms"]
    effective = (datetime.fromtimestamp(close/1000, timezone.utc).date()-timedelta(days=2)).isoformat()
    return dict(macro=dict(received_ms=close+2000, source="NYFED", effective_date=effective,
                           effr_pct=4.14, sofr_pct=4.22, target_low_pct=4., target_high_pct=4.25,
                           effr_revision="EMPTY", sofr_revision="FLAGGED"),
                trades=dict(received_ms=close+3000, source="BYBIT", symbol="BTCUSDT", provider_ms=close+1800,
                            rows=[[close-i, "Buy" if i % 2 else "Sell", str(i/1000)] for i in range(1, 101)]))


class SupplementaryRound(TestCase):
    def test_isolation_evidence_replay_questions_scene_and_audit(self):
        current = report(candles(200))
        close = current["market"]["close_ms"]
        body = dict(action="research", agent="ALL", source="BYBIT", close_ms=close)
        original = review(btc.first_round(btc.frame(current), btc.calculate))
        current["sources"] = sample(current)
        with patch("agents.analysis_sources._fetch", side_effect=AssertionError):
            initial = session.research(body, current, [])
            events = [dict(seq=1, kind="RESEARCH", created_ms=close+11000, data=initial)]
            saved = btc.canonical(initial)
            current.pop("sources")
            items = {o["agent"]: o for o in initial["opinions"]}
            self.assertEqual(list(items), list(btc.ROLES))
            for name, row in items.items():
                self.assertEqual("trades" in row["input_ids"], name in ("WHALE", "FLOW"))
                self.assertEqual("macro" in row["input_ids"], name == "NOVA")
                self.assertEqual(row["agent_id"], btc.ROLES[name].id)
            self.assertNotIn("trades", btc.ROLES["WHALE"].sources)
            self.assertEqual(items["FLOW"]["input_ids"]["trades"], items["WHALE"]["input_ids"]["trades"])
            questions = (("뉴욕 연은의 EFFR와 SOFR 금리를 비교해줘", "NOVA", "+8bp"),
                         ("대형 체결 규모와 표본 한계는?", "WHALE", "0.099 BTC"),
                         ("테이커 매수 체결 규모", "FLOW", "2.5"))
            for text, name, fact in questions:
                self.assertEqual(route(text)["agent"], name)
                reply = answer(initial, name, text)
                self.assertEqual(reply["reference"], items[name]["opinion_id"])
                self.assertIn(fact, reply["answer"])
                self.assertEqual(items[name]["status"], "PARTIAL")
            self.assertIn("테이커 매수", answer(initial, "FLOW", "수급은?")["answer"])
            private = answer(initial, "FLOW", "개인 모의 매수 체결 여부 확인")["answer"]
            self.assertIn("개인 모의 원장", private)
            self.assertNotIn("테이커", private)
            names = ("WHALE", "FLOW", "NOVA")
            self.assertEqual(session.verify_saved(initial, names), dict.fromkeys(names, "MATCH"))
            verdict = session.research(dict(body, action="review"), current, events)
            self.assertEqual(btc.canonical(initial), saved)
        decision = verdict["review"]
        for key in ("votes", "decision", "entry_blocked", "orders_enabled", "shield_veto", "used_for_book"):
            self.assertEqual(decision[key], original[key], key)
        self.assertFalse(decision["orders_enabled"] or decision["used_for_book"])
        self.assertIn("서버 수신", decision["exchanges"][-3]["text"])
        self.assertEqual(decision["families"]["VOLUME"], ["WHALE", "FLOW"])
        events.append(dict(seq=2, kind="REVIEW", created_ms=close+12000, data=verdict))
        for entry in events:
            self.assertEqual(target(entry, {1: events[0]})["status"], "ELIGIBLE")
        rebuilt = scene(json.loads(btc.canonical(events)), session.summary(events))
        self.assertEqual(rebuilt["phase"], "REVIEWED")
        turns = rebuilt["entries"][-1]["turns"]
        self.assertEqual([t["speaker"] for t in turns[-4:]], ["ATLAS", "NOVA", "FLOW", "WHALE"])
        for t, name in zip(turns[-4:], ("NOVA", "NOVA", "WHALE", "WHALE")):
            self.assertEqual(t["reference"], items[name]["opinion_id"])

    def test_no_future_data_oversized_subset_or_amended_same_close(self):
        current = source()
        current["sources"] = sample(current)
        first = session.frame(current)
        close = first["close_ms"]
        prior = [dict(seq=1, kind="RESEARCH", created_ms=first["asof_ms"], data=dict(frame=first))]
        updated = deepcopy(current)
        updated["sources"]["trades"]["rows"].pop()
        self.assertEqual(first, session.frame(updated, events=prior))
        self.assertNotEqual(first, session.frame(updated))
        for bad in (dict(rows=[[close, "Buy", "1"]]), dict(rows=[[close-1, "Sell", "1001"]]),
                    dict(received_ms=close+10001), dict(extra="LONG")):
            changed = deepcopy(current)
            changed["sources"]["trades"].update(bad)
            inputs = session.frame(changed, events=prior)["inputs"]
            self.assertNotIn("trades", inputs)
            self.assertIn("macro", inputs)
            self.assertIn("universe", inputs)
        updated["sources"]["macro"]["received_ms"] = close+10001
        self.assertNotIn("macro", session.frame(updated)["inputs"])
        for state in ("HISTORY", "DELAYED"):
            old = dict(current, status=state)
            self.assertEqual(session.frame(old), btc.frame(old))
        self.assertEqual(first, session.frame(current))

    def test_alongside_peers_and_an_independent_failure(self):
        current = source()
        current["sources"] = sample(current)
        frozen = session.frame(current)
        def analyst(obs):
            if obs["agent"] == "NOVA":
                raise ValueError()
            return session.calculate(obs)
        results = session.first_round(frozen, analyst)
        items = {o["agent"]:o for o in results}
        self.assertEqual(items["NOVA"]["status"], "ERROR")
        self.assertEqual(items["WHALE"]["metrics"]["prints"]["count"], 100)
        self.assertTrue({"peer", "prints"} <= items["FLOW"]["metrics"].keys())
        self.assertIn("universe", items["HUNTER"]["metrics"])
        verdict = review(results)
        self.assertEqual(verdict["votes"]["NOVA"], "WAIT")
        self.assertFalse(any(t["speaker"] == "NOVA" for t in verdict["exchanges"]))
        with self.assertRaisesRegex(ValueError, "INVALID_ROSTER"):
            session.first_round(frozen, analyst, ["FLOW", "FLOW"])

    def test_no_receipts_reproduce_the_original_opinions(self):
        current = report(candles(200))
        current["sources"] = {}
        basic = btc.frame(current)
        self.assertEqual(session.frame(current), basic)
        old = btc.first_round(basic, btc.calculate)
        self.assertEqual(session.first_round(basic, session.calculate), old)
        self.assertEqual(route("NOVA 매수해")["view"], "LOCKED")
        self.assertEqual(route("표본 검산")["agent"], "QUANT")

    def test_early_page_respects_market_admission_and_schedule_close(self):
        now = NOW + timedelta(seconds=4)
        app = Research(history(TRAIN_BARS), training=workspace_seed(), clock=lambda: now,
                       public=True, compare_peers=True, research_sources=True)
        close = int(now.timestamp())//300*300000
        with patch.object(app.sources, "prime") as prime, patch("agents.analysis_app.monotonic", return_value=2):
            app.prime_sources(close-300000)
            app.pending.add("market")
            app.prime_sources(close)
            prime.assert_not_called()
            app.pending.remove("market")
            app.prime_sources(close)
            prime.assert_called_once_with(now, blocked=False)
            app.peers._wait = (52, "HTTP_RATE_LIMITED")
            app.prime_sources(close)
            prime.assert_called_with(now, blocked=True)

    def test_opt_in_shared_cooldown_and_public_boundary(self):
        with self.assertRaisesRegex(ValueError, "PUBLIC_READS_REQUIRED"):
            Research([], research_sources=True)
        now = NOW + timedelta(seconds=20)
        app = Research(history(TRAIN_BARS), training=workspace_seed(), clock=lambda: now,
                       public=True, compare_peers=True, research_sources=True)
        bars = completed_bars("BTCUSDT", lambda _:market(), now=now, strict=True)
        app.publish_market("market", market_view(bars))
        app.next_attempt["news"] = float("inf")
        extra = dict(sources=sample({"market": app.latest}), source_coverage=dict(
            close_ms=app.latest["close_ms"], collecting=False, trades="READY", macro="READY"))
        with patch.object(app.peers, "start") as peers, patch.object(app.sources, "poll", return_value=extra) as poll, \
                patch("agents.analysis_app.monotonic", return_value=5):
            app.sources._wait["trades"] = (605, "HTTP_RATE_LIMITED")
            internal = app.report()
            self.assertEqual(internal["market_waits"]["bybit"]["remaining_seconds"], 600)
            peers.assert_called_once_with(now, blocked=True)
            poll.assert_called_once_with(now, app.latest, blocked=True)
        for data in (internal, {k:v for k,v in internal.items() if k != "peers"}):
            public = json.loads(_analysis_response(data, None)[0])
            self.assertNotIn("sources", public)
            self.assertEqual(public["source_coverage"], extra["source_coverage"])
            self.assertFalse(public["orders_enabled"])
            self.assertIn("sources", internal)
        app.market_waits.deadlines.clear()
        app.sources._wait.clear()
        def completed(now, primary, *, blocked):
            self.assertFalse(blocked)
            app.sources._wait["trades"] = (505, "HTTP_RATE_LIMITED")
            return dict(sources={}, source_coverage=dict(collecting=False, trades="RATE_LIMIT"))
        with patch.object(app.peers, "start") as peers, patch.object(app.sources, "poll", side_effect=completed), \
                patch("agents.analysis_app.monotonic", return_value=5):
            self.assertEqual(app.report()["market_waits"]["bybit"]["remaining_seconds"], 500)
            peers.assert_called_once_with(now, blocked=True)
