"""A post-close quote is FLOW evidence only, never an order or an extra vote."""
from copy import deepcopy
from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_peer_frame as peer, analysis_team as btc, analysis_team_session as session
from agents.analysis_audit_score import target
from agents.analysis_depth import parse
from agents.analysis_prints import confirm, parse as parse_prints, split_page
from agents.analysis_research_evidence import project
from agents.analysis_team_answers import answer
from agents.analysis_team_instructions import route
from agents.analysis_team_review import review
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_depth import book
    from .test_paper_room_prints import page
    from .test_paper_room_review_memory import _append
    from .test_paper_room_source_frame import sample, source
else:
    from test_paper_room_depth import book
    from test_paper_room_prints import page
    from test_paper_room_review_memory import _append
    from test_paper_room_source_frame import sample, source


def observation(*, extras=True):
    data = source()
    close = data["market"]["close_ms"]
    raw = book()
    raw.update(time=close+5100)
    raw["result"].update(ts=close+5000, cts=close+4999)
    data["sources"] = sample(data) if extras else {}
    data["sources"]["depth"] = parse(raw, close+5200)
    return data


def meeting(current):
    close = current["market"]["close_ms"]
    return session.research(dict(action="research", agent="ALL", source="BYBIT", close_ms=close), current, [])


class SameCloseReceipt(TestCase):
    def setUp(self):
        current = observation()
        self.close = current["market"]["close_ms"]
        current["sources"]["trades"] = parse_prints(page(), self.close+2000)
        self.events = []
        _append(self.events, current, "research")
        self.sample = current["sources"].pop("trades")
        current["source_coverage"] = dict(close_ms=self.close, trades="EMPTY", collecting=False)
        current["asof"] = (datetime.fromisoformat(current["asof"])+timedelta(seconds=1)).isoformat()
        self.empty = current

    def first_sample(self, *, count=100, before=False, failed=("FLOW",), insufficient=False):
        current = observation()
        if before:
            _, active = split_page(dict(page(count), time=self.close-1), self.close-1)
            sample = confirm(active, self.close, self.close+1000, self.close+2000)
        else:
            sample = parse_prints(page(count), self.close+2000)
        current["sources"]["trades"] = sample

        def worker(obs):
            if obs["agent"] in failed:
                if insufficient:
                    return btc.unavailable("자료 부족")
                raise RuntimeError("worker failed")
            return session.calculate(obs)

        with patch.object(session, "first_round", lambda frozen: peer.first_round(frozen, worker)):
            data = meeting(current)
        return [dict(seq=1, kind="RESEARCH", data=data, created_ms=data["frame"]["asof_ms"])]

    def test_whale_can_prove_the_same_page_after_a_flow_error_only(self):
        for before in (False, True):
            with self.subTest(before=before):
                events = self.first_sample(before=before)
                original = btc.canonical(events)
                data = events[0]["data"]
                sample = data["frame"]["inputs"]["trades"]
                prior = {row["agent"]: row for row in data["opinions"]}
                self.assertEqual(prior["FLOW"]["status"], "ERROR")
                self.assertEqual(prior["WHALE"]["metrics"]["prints"]["count"], 100)
                with patch.object(peer, "calculate", wraps=session.calculate) as replay:
                    current = session.frame(self.empty, events=events)
                self.assertEqual(current["inputs"]["trades"], sample)
                # Other specialists (e.g. QUANT) may independently verify their inputs.
                observed = [c.args[0] for c in replay.call_args_list]
                self.assertNotIn("FLOW", [o["agent"] for o in observed])
                self.assertEqual([(o["agent"], o["inputs"]) for o in observed if "trades" in o["inputs"]],
                                 [("WHALE", {"trades": sample})])
                with patch("agents.analysis_sources._fetch", side_effect=AssertionError):
                    _append(events, self.empty, "research", "review")
                self.assertEqual(btc.canonical(events[:1]), original)
                self.assertNotIn("trades", self.empty["sources"])
                rows = {row["agent"]: row for row in events[1]["data"]["opinions"]}
                for role in ("WHALE", "FLOW"):
                    self.assertEqual(rows[role]["input_ids"]["trades"], btc.identity(sample))
                    self.assertEqual(rows[role]["metrics"]["prints"]["count"], 100)
                    self.assertEqual((rows[role]["status"], rows[role]["direction"]), ("PARTIAL", "WAIT"))
                self.assertEqual(rows["WHALE"]["metrics"], prior["WHALE"]["metrics"])
                self.assertFalse(events[2]["data"]["review"]["used_for_book"])

    def test_saved_trades_precede_a_later_verified_page_gap_but_not_a_future_response(self):
        c = self.close
        gap = dict(source="BYBIT", symbol="BTCUSDT", status="NO_CLOSED_PRINTS", provider_ms=c+10500,
                   received_ms=c+11000, page_count=1000, first_ms=c+10, last_ms=c+10200)
        self.empty["source_coverage"]["trade_gap"] = gap
        for before in (True, False):
            events = self.first_sample(before=before)
            inputs = session.frame(self.empty, events=events)["inputs"]
            self.assertEqual(inputs["trades"], events[0]["data"]["frame"]["inputs"]["trades"])
            self.assertNotIn("trade_gap", inputs)
        gap["received_ms"] += 1
        inputs = session.frame(self.empty, events=self.events)["inputs"]
        self.assertNotIn("trades", inputs)
        self.assertNotIn("trade_gap", inputs)

    def test_insufficient_or_failed_witness_is_not_replaced_by_an_older_page(self):
        for options in (dict(count=99), dict(count=99, before=True), dict(insufficient=True),
                        dict(failed=("FLOW", "WHALE"))):
            with self.subTest(options=options):
                events = self.first_sample(**options)
                self.assertEqual(target(events[0], {1: events[0]})["status"], "ELIGIBLE")
                self.assertNotIn("trades", session.frame(self.empty, events=events)["inputs"])
                events = [self.events[0], dict(events[0], seq=2)]
                self.assertNotIn("trades", session.frame(self.empty, events=events)["inputs"])
        # FLOW's own proof is still sufficient even below WHALE's threshold.
        events = self.first_sample(count=99, failed=("WHALE",))
        self.assertEqual(len(session.frame(self.empty, events=events)["inputs"]["trades"]["rows"]), 99)

    def test_error_path_requires_replay_not_just_a_rehashed_opinion(self):
        failed = self.first_sample()
        for base, name, key in ((failed, "WHALE", "evidence"), (failed, "FLOW", "evidence"),
                                (failed, "WHALE", "input_ids"), (failed, "FLOW", "agent_id"),
                                (self.events, "FLOW", "evidence")):
            with self.subTest(name=name, key=key):
                events = deepcopy(base)
                row = next(r for r in events[0]["data"]["opinions"] if r["agent"] == name)
                if key == "input_ids":
                    row[key]["trades"] = "0"*64
                elif key == "agent_id":
                    row[key] = "organization:WHALE"
                else:
                    row["evidence"] = ["일치하지 않는 근거"]
                row["opinion_id"] = btc.identity({k: v for k, v in row.items() if k != "opinion_id"})
                self.assertNotIn("trades", session.frame(self.empty, events=events)["inputs"])
        for key in ("high", "volume"):
            changed = deepcopy(self.empty)
            changed["market"]["bars"][-1][key] += 1
            self.assertNotIn("trades", session.frame(changed, events=failed)["inputs"])
        future = [dict(failed[0], created_ms=self.close+11001)]
        self.assertNotIn("trades", session.frame(self.empty, events=future)["inputs"])

    def test_empty_after_restart_reproduces_the_original_sample_not_a_combined_page(self):
        saved = btc.canonical(self.events)
        self.assertNotIn("trades", session.frame(self.empty)["inputs"])
        events = deepcopy(self.events)
        with patch("agents.analysis_sources._fetch", side_effect=AssertionError):
            _append(events, self.empty, "research", "review")
        self.assertEqual(btc.canonical(events[:1]), saved)
        new = events[1]["data"]
        self.assertEqual(new["frame"]["inputs"]["trades"], self.sample)
        self.assertNotIn("trades", self.empty["sources"])
        for old, row in zip(self.events[0]["data"]["opinions"], new["opinions"], strict=True):
            self.assertEqual(old["direction"], row["direction"])
            if row["agent"] in ("WHALE", "FLOW"):
                self.assertEqual(row["input_ids"]["trades"], btc.identity(self.sample))
                self.assertEqual(row["metrics"]["prints"], old["metrics"]["prints"])
                self.assertEqual(row["metrics"]["prints"]["count"], 100)
            else:
                self.assertNotIn("trades", row["input_ids"])
        self.assertFalse(events[2]["data"]["review"]["used_for_book"])
        later = deepcopy(self.empty)
        later["source_coverage"]["trades"] = "READY"
        later["sources"]["trades"] = parse_prints(page(99), self.close+3000)
        self.assertEqual(session.frame(later, events=self.events)["inputs"]["trades"], self.sample)

    def test_reconfirmed_pre_close_page_keeps_both_clocks_and_never_replaces_saved_prints(self):
        raw = page(99)
        raw["time"] = self.close-1
        closed, provisional = split_page(raw, self.close-1)
        self.assertIsNone(closed)
        reported = deepcopy(self.empty)
        reported["source_coverage"].update(trades="READY", trades_origin="PRE_CLOSE")
        pair = confirm(provisional, self.close, self.close+1000, self.close+2000)
        reported["sources"]["trades"] = pair
        self.assertEqual(session.frame(reported, events=self.events)["inputs"]["trades"], self.sample)
        events = []
        _append(events, reported, "research")
        _append(events, self.empty, "research", "review")
        data = events[1]["data"]
        self.assertEqual(data["frame"]["inputs"]["trades"], pair)
        rows = {row["agent"]: row for row in data["opinions"]}
        self.assertEqual(rows["WHALE"]["status"], "INSUFFICIENT")
        prints = rows["FLOW"]["metrics"]["prints"]
        self.assertEqual((prints["count"], prints["received_ms"], prints["confirm_received_ms"]),
                         (99, self.close-1, self.close+2000))

    def test_recovery_requires_an_explicit_empty_and_a_confirmed_identical_market(self):
        coverage = self.empty["source_coverage"]
        for change in (None, {}, dict(coverage, close_ms=self.close-I), dict(coverage, collecting=True),
                       *(dict(coverage, trades=s) for s in ("READY", "EXPIRED", "FAILED", "INVALID",
                                                            "COLLECTING", "RATE_LIMIT", "WAITING"))):
            with self.subTest(change=change):
                self.assertNotIn("trades", session.frame(dict(self.empty, source_coverage=change),
                                                         events=self.events)["inputs"])
        observer = self.empty["observations"]["bybit"]
        for update in (dict(observations={}), dict(pending=["market"]), dict(failed=["bybit"]),
                       dict(market_waits={"bybit": {"reason": "HTTP_RATE_LIMITED"}}),
                       dict(sources=dict(self.empty["sources"], trades=None)),
                       dict(sources=dict(self.empty["sources"], trades=self.sample)),
                       *(dict(observations=dict(bybit=dict(observer, **change))) for change in (
                           dict(chart_check={}), dict(chart_check=dict(status="MATCHED", differences=1)),
                           dict(status="PENDING"), dict(close_ms=self.close-I)))):
            self.assertNotIn("trades", session.frame(dict(self.empty, **update), events=self.events)["inputs"])
        for index in (-1, -2):
            changed = deepcopy(self.empty)
            changed["market"]["bars"][index]["volume"] += 1
            self.assertNotIn("trades", session.frame(changed, events=self.events)["inputs"])

    def test_no_lookahead_no_unverified_source_and_no_fallback_past_a_broken_link(self):
        events = deepcopy(self.events)
        _append(events, self.empty, "research")
        for alter in (lambda e: e.update(seq=1), lambda e: e.update(created_ms=self.close+12000),
                      lambda e: e.update(created_ms=self.close+9000),
                      lambda e: e["data"]["frame"].update(id="broken"),
                      lambda e: e["data"]["opinions"][0].update(opinion_id="broken"),
                      lambda e: e["data"]["frame"]["inputs"]["trades"].update(received_ms=self.close+12000)):
            broken = deepcopy(events)
            alter(broken[-1])
            self.assertNotIn("trades", session.frame(self.empty, events=broken)["inputs"])
        original = observation()
        original["sources"]["trades"] = self.sample
        original.pop("observations")
        no_observer = []
        _append(no_observer, original, "research")
        self.assertNotIn("trades", session.frame(self.empty, events=no_observer)["inputs"])


class DepthRound(TestCase):
    def test_only_flow_receives_the_book_without_extra_votes_or_execution_authority(self):
        current = observation()
        before = deepcopy(current)
        receipt = before["sources"].pop("depth")
        baseline = session.first_round(session.frame(before), session.calculate)
        data = meeting(current)
        for old, new in zip(baseline, data["opinions"], strict=True):
            self.assertEqual(new["agent_id"], old["agent_id"])
            if new["agent"] != "FLOW":
                for key in ("input_ids", "metrics", "direction", "evidence", "counter", "status"):
                    self.assertEqual(old[key], new[key], (key, old["agent"]))
                continue
            self.assertEqual(new["input_ids"]["depth"], btc.identity(receipt))
            self.assertEqual(new["metrics"], dict(old["metrics"], depth=new["metrics"]["depth"]))
            self.assertTrue({"prints", "depth", "peer"} <= new["metrics"].keys())
            self.assertEqual((new["status"], new["direction"]), ("PARTIAL", "WAIT"))
            self.assertNotIn("호가와 스프레드", new["missing"])
        self.assertNotIn("depth", btc.ROLES["FLOW"].sources)
        close = data["close_ms"]
        initial = dict(seq=1, kind="RESEARCH", created_ms=close+11000, data=data)
        sequence = [initial]
        frozen = btc.canonical(data)
        current.pop("sources")
        with patch("agents.analysis_sources._fetch", side_effect=AssertionError):
            verdict = session.research(dict(action="review", agent="ALL", source="BYBIT", close_ms=close),
                                       current, sequence)
            self.assertEqual(session.verify_saved(data, ["FLOW"]), {"FLOW": "MATCH"})
        self.assertEqual(frozen, btc.canonical(data))
        result, prior = verdict["review"], review(baseline)
        for key in ("votes", "decision", "shield_veto", "families", "entry_blocked"):
            self.assertEqual(result[key], prior[key])
        self.assertFalse(result["orders_enabled"] or result["used_for_book"])
        self.assertEqual(len(result["exchanges"]), len(prior["exchanges"]))
        turns = [r for r in result["exchanges"] if "FLOW" in (r["speaker"], r["target"])]
        self.assertEqual([r["speaker"] for r in turns[:2]], ["ATLAS", "FLOW"])
        self.assertIn("5단계 호가", turns[0]["text"])
        self.assertIn("잔량", turns[1]["text"])
        self.assertIn("취소", turns[1]["text"])
        sequence.append(dict(seq=2, kind="REVIEW", created_ms=close+12000, data=verdict))
        self.assertEqual(target(sequence[1], {1: initial})["status"], "ELIGIBLE")
        ui = project(sequence, session.summary(sequence))["evidence"]["inputs"]["depth"]
        self.assertEqual((ui["count"], ui["status"], ui["id"]), (5, "READY", btc.identity(receipt)))
        self.assertNotIn("bids", ui)
        data["frame"]["inputs"]["depth"]["asks"][2][1] = "1"
        self.assertEqual(project(sequence, session.summary(sequence)), {})
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            session.verify_saved(data, ["FLOW"])

    def test_mixed_topics_cite_the_correct_sample_and_keep_unknowns_explicit(self):
        data = meeting(observation())
        def ask(text):
            return answer(data, "FLOW", text)["answer"]
        question = "호가 잔량과 펀딩비 및 OI는?"
        self.assertEqual(route(question)["agent"], "FLOW")
        text = ask(question)
        self.assertIn("5단계 호가", text)
        self.assertIn("펀딩비·미결제약정 자료가 없어", text)
        self.assertEqual(route("BTC 스프레드")["agent"], "FLOW")
        self.assertIn("5단계 호가", ask("스프레드"))
        combined = ask("BTC 호가와 체결량")
        self.assertIn("Bybit BTCUSDT 무기한", combined)
        self.assertIn("테이커 매수 50건", combined)
        self.assertIn("최우선 매수", combined)
        self.assertIn("테이커 매수 50건", ask("체결 표본"))
        self.assertNotIn("5단계 호가", ask("체결 표본"))
        for query in ("OKX 호가", "이더리움 잔량과 호가", "SOLUSDT 오더북", "바이낸스 호가", "펀딩비와 OI",
                      "XRP 호가 보여줘", "빗썸 호가가 어때?", "코인베이스 매수 호가", "BTC 현물 호가", "ETH 스프레드"):
            self.assertNotIn("5단계 호가", ask(query))
            self.assertIn("자료가 없어", ask(query))
        peer = ask("OKX와 Bybit의 종가 차이는?")
        self.assertIn("OKX 대비", peer)
        self.assertNotIn("최우선 매수", peer)
        self.assertIn("개인 모의 원장", ask("개인 매수 체결과 호가 내역"))

    def test_no_book_on_disputed_stale_future_or_malformed_data(self):
        current = observation()
        close = current["market"]["close_ms"]
        old = deepcopy(current)
        old["sources"].pop("depth")
        for shift in (I, -I, 6000):
            report = deepcopy(current)
            for field in ("snapshot_ms", "provider_ms", "received_ms"):
                report["sources"]["depth"][field] += shift
            self.assertEqual(session.frame(report), session.frame(old))
        current["sources"]["depth"]["asks"][0][0] = "99.9"
        self.assertEqual(session.frame(current), session.frame(old))
        disputed = observation()
        disputed["observations"]["bybit"]["chart_check"]["differences"] = 1
        inputs = session.frame(disputed)["inputs"]
        self.assertFalse({"depth", "trades"} & inputs.keys())
        self.assertIn("macro", inputs)
        no_book = meeting(old)
        self.assertIn("자료가 없어", answer(no_book, "FLOW", "호가")["answer"])
        self.assertEqual(no_book["close_ms"], close)

    def test_book_alone_has_no_prints_and_is_not_inherited_by_a_later_frame(self):
        current = observation(extras=False)
        current.pop("peers")
        data = meeting(current)
        flow = next(row for row in data["opinions"] if row["agent"] == "FLOW")
        self.assertEqual(flow["input_ids"].keys(), {"bars", "depth"})
        self.assertIn("5단계 호가", answer(data, "FLOW", "호가")["answer"])
        self.assertIn("표본이 부족", answer(data, "FLOW", "체결 표본")["answer"])
        events = [dict(seq=1, kind="RESEARCH", created_ms=data["frame"]["asof_ms"], data=data)]
        current["sources"].clear()
        self.assertNotIn("depth", session.frame(current, events=events)["inputs"])
        self.assertEqual(session.verify_saved(data, ["FLOW"]), {"FLOW": "MATCH"})
