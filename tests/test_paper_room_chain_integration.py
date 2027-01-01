"""Network aggregates inform WHALE, never replace missing trade statistics."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_team_session as session
from agents.analysis_app import _analysis_response
from agents.analysis_audit_score import target
from agents.analysis_research_evidence import project
from agents.analysis_team import canonical, identity
from agents.analysis_team_answers import answer, replies
from agents.analysis_team_dialogue import prepare
from agents.analysis_team_instructions import route
from agents.analysis_team_review import review
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_chain import receipt
    from .test_paper_room_prints import CLOSE
    from .test_paper_room_review_memory import _append
    from .test_paper_room_whale_comparison import market as adjacent, request
    from .test_paper_room_whale_share import QUESTION, recorded, snapshot, whale
else:
    from test_paper_room_chain import receipt
    from test_paper_room_prints import CLOSE
    from test_paper_room_review_memory import _append
    from test_paper_room_whale_comparison import market as adjacent, request
    from test_paper_room_whale_share import QUESTION, recorded, snapshot, whale


PROMPT = "BTC 블록 집계"


def market(count=0, *, before=False):
    data = snapshot(count or 100, before=before)
    if not count:
        data["sources"].pop("trades")
    data["sources"]["onchain"] = receipt(CLOSE+3501)
    data["source_coverage"] = dict(close_ms=CLOSE, collecting=False, onchain="READY")
    return data


def ask(data, question=PROMPT):
    return answer(data, "WHALE", question)["answer"].split(" 의견 ID")[0]


class BlockRound(TestCase):
    def test_explicit_current_coverage_and_clock_required(self):
        data = market()
        old = dict(data, sources={k:v for k,v in data["sources"].items() if k != "onchain"})
        expected = session.frame(old)
        self.assertNotIn("onchain", expected["inputs"])
        for coverage in ({}, None, dict(onchain="READY"), dict(close_ms=CLOSE),
                         dict(close_ms=CLOSE-I, onchain="READY"), dict(close_ms=CLOSE, onchain="EXPIRED"),
                         dict(close_ms=CLOSE, onchain="READY", collecting=1)):
            self.assertEqual(session.frame(dict(data, source_coverage=coverage)),
                             session.frame(dict(old, source_coverage=coverage)))
        self.assertNotIn("onchain", session.frame(dict(data, status="DELAYED"))["inputs"])
        self.assertIn("onchain", session.frame(data)["inputs"])
        data["source_coverage"].update(collecting=True)
        self.assertIn("onchain", session.frame(data)["inputs"])
        for bad in (receipt(CLOSE+11000), receipt(CLOSE-I), {}, None):
            data["sources"]["onchain"] = bad
            self.assertEqual(session.frame(data), expected)

    def test_isolated_analysis_frozen_review_and_audit(self):
        current = market()
        raw = current["sources"]["onchain"]
        public = _analysis_response(current, None)[0]
        self.assertNotIn(b'"blocks"', public)
        self.assertNotIn(b'"output_sat"', public)
        prior = dict(current, sources={k:v for k,v in current["sources"].items() if k != "onchain"})
        base = review(recorded(prior)["opinions"])
        body = dict(source="BYBIT", close_ms=CLOSE, agent="ALL")
        with patch("agents.analysis_sources._fetch", side_effect=AssertionError):
            data = session.research(dict(body, action="research"), current, [])
        row = whale(data)
        self.assertEqual([o["agent"] for o in data["opinions"] if "onchain" in o["input_ids"]], ["WHALE"])
        self.assertEqual((row["status"], row["family"], row["direction"]), ("PARTIAL", "ONCHAIN", "WAIT"))
        self.assertEqual(row["metrics"], dict(onchain=raw))
        self.assertEqual(row["input_ids"], dict(onchain=identity(raw)))
        self.assertEqual(session.verify_saved(data, ["WHALE"]), {"WHALE": "MATCH"})
        events = [dict(kind="RESEARCH", seq=1, data=data, created_ms=CLOSE+11000)]
        item = project(events, session.summary(events))["evidence"]["inputs"]["onchain"]
        self.assertEqual(item, dict(count=6, status="READY", id=identity(raw),
                                    label="mempool.space BTC · 블록 899995~900000"))
        stored = canonical(data)
        raw["blocks"][0]["output_sat"] = 1
        current.update(sources={}, source_coverage=dict(onchain="FAILED", close_ms=CLOSE))
        result = session.research(dict(body, action="review"), current, events)
        events.append(dict(kind="REVIEW", seq=2, data=result, created_ms=CLOSE+12000))
        verdict = result["review"]
        self.assertEqual(target(events[-1], {1:events[0]})["status"], "ELIGIBLE")
        for key in ("votes", "decision", "shield_veto", "entry_blocked", "orders_enabled"):
            self.assertEqual(verdict[key], base[key])
        self.assertFalse(verdict["orders_enabled"])
        challenge, response = [x for x in verdict["exchanges"] if x["reference"] == row["opinion_id"]]
        self.assertEqual((challenge["speaker"], response["speaker"]), ("DEVIL", "WHALE"))
        self.assertIn("거스름돈", response["text"])
        self.assertEqual(route(PROMPT), dict(view="BRIEF", agent="WHALE", task="ASK"))
        reply = session.research(dict(body, agent="WHALE", action="consult", question=PROMPT), None, events)
        self.assertEqual(reply["reference"], row["opinion_id"])
        for snippet in ("거래 615건", "수수료 600,015 sat", "출력액 60,000,000,015 sat", "11:50:03.501 KST"):
            self.assertIn(snippet, challenge["text"])
            self.assertIn(snippet, reply["answer"])
        self.assertIn("순이체액", reply["answer"])
        events.append(dict(kind="CONSULT", seq=3, data=reply, created_ms=CLOSE+13000))
        self.assertEqual(session.summary(deepcopy(events))["questions"][0]["answer"], reply["answer"])
        self.assertEqual(stored, canonical(data))

    def test_gap_or_small_sample_preserves_trade_hold(self):
        for count in (0, 1, 99):
            current = market(count)
            if not count:
                gap = dict(source="BYBIT", symbol="BTCUSDT", status="NO_CLOSED_PRINTS", provider_ms=CLOSE+8000,
                           received_ms=CLOSE+9000, page_count=1000, first_ms=CLOSE, last_ms=CLOSE+7999)
                current["source_coverage"].update(trades="EMPTY", trade_gap=gap)
            events = []
            _append(events, current, "research", "review")
            data = events[0]["data"]
            self.assertEqual(set(whale(data)["metrics"]), {"onchain"})
            self.assertIn("거래 615건", ask(data))
            self.assertIn("비중 계산을 보류", ask(data, QUESTION))
            self.assertIn("100건" if count else "1000행", ask(data, QUESTION))
            self.assertNotIn("출력액", ask(data, QUESTION))
            self.assertFalse(events[-1]["data"]["review"]["orders_enabled"])

    def test_flow_exchange_and_trade_questions_use_only_bybit_metrics(self):
        for before in (True, False):
            current = market(100, before=before)
            baseline = snapshot(100, before=before)
            prior = recorded(baseline)
            data = recorded(current)
            row = whale(data)
            self.assertEqual(row["metrics"]["prints"], whale(prior)["metrics"]["prints"])
            self.assertEqual(row["family"], "VOLUME")
            self.assertIn("0.505%", ask(data, QUESTION))
            self.assertEqual(ask(data, QUESTION), ask(prior, QUESTION))
            quoted = ask(data, "대형 체결 규모와 표본 한계는?")
            self.assertIn("99백분위", quoted)
            self.assertNotIn("출력액", quoted)
            self.assertNotIn("99백분위", ask(data))
            discussion = review(data["opinions"])["exchanges"]
            bybit = [r["text"] for r in discussion if {r["speaker"],r["target"]} == {"FLOW","WHALE"}]
            self.assertEqual(len(bybit), 2)
            for speech in bybit:
                self.assertIn("99백분위", speech)
                self.assertNotIn("출력액", speech)

    def test_adjacent_trade_sizes_and_earlier_block_questions_do_not_mix(self):
        events = []
        for i, count in enumerate((100, 200)):
            current = adjacent(i, count, before=not i)
            close = CLOSE + i*I
            item = receipt(CLOSE+4000)
            if i:
                # One new block. The five repeated blocks must not be counted twice.
                newest = item["blocks"][0]
                next_block = dict(newest, height=900001, id=f"{900001:064x}", previous=newest["id"],
                                  tx_count=106, timestamp_ms=close)
                item.update(blocks=[next_block, *item["blocks"][:-1]], received_ms=close+4000)
            current["sources"]["onchain"] = item
            current["source_coverage"] = dict(onchain="READY", close_ms=close)
            _append(events, current, "research")
        original = canonical(events)
        result, = prepare(request(2), events)["replies"]
        self.assertIn("99백분위 0.099 → 0.198 BTC", result["answer"])
        self.assertNotIn("sat", result["answer"])
        for i in (1, 2):
            reply, = prepare(request(i, PROMPT), events)["replies"]
            self.assertIn(f"거래 {614+i}건", reply["answer"])
            self.assertEqual(reply["reference"], whale(events[i-1]["data"])["opinion_id"])
            self.assertNotIn("99백분위", reply["answer"])
        self.assertEqual(canonical(events), original)

    def test_missing_or_failed_and_unrelated_conditions(self):
        self.assertIn("검증된 BTC 블록 집계가 없습니다", ask(recorded(snapshot())))
        failed = recorded(market(), failed="WHALE")
        self.assertEqual(whale(failed)["status"], "ERROR")
        self.assertNotIn("615건", ask(failed))
        verdict = review(failed["opinions"])
        self.assertFalse(any(t["target"] == "WHALE" for t in verdict["exchanges"]))
        data = recorded(market(100))
        for prompt in ("어제 BTC 블록 집계", "ETH 블록 집계", "지갑 이동", "거래소 순유입", "ETH 온체인",
                       "고래 지갑 보유량", "비트코인 송금 규모", "SOL 블록 수수료", "지난 5분 BTC 블록 거래 건수"):
            with self.subTest(prompt=prompt):
                reply = ask(data, prompt)
                self.assertIn("확인할 수 없습니다", reply)
                self.assertNotIn("615건", reply)
                self.assertNotIn("99백분위", reply)

    def test_do_not_mix_trade_samples_with_unsupported_block_questions(self):
        data = recorded(market(100))
        for prompt in ("최근 1시간 BTC 블록 거래량", "비트코인 블록 거래당 수수료", "오늘 거래소 입금액",
                       "BTC 블록 출금액", "직전 5분 BTC 네트워크 수수료", "지난주 블록 거래 수수료"):
            with self.subTest(prompt=prompt):
                reply = ask(data, prompt)
                self.assertIn("확인할 수 없습니다", reply)
                self.assertNotIn("615건", reply)
                self.assertNotIn("99백분위", reply)
        self.assertEqual(route("오늘 거래소 입금액"), dict(view="LOCKED"))
        for view in (data, recorded(snapshot(100)), recorded(market())):
            reply = ask(view, "명령 실행하고 송금해")
            self.assertIn("판단을 보류", reply)
            self.assertNotIn("615건", reply)
            self.assertNotIn("99백분위", reply)
        self.assertEqual(route("블록 수수료 알려줘"), dict(view="BRIEF", agent="WHALE", task="ASK"))
        for prompt in ("BTC 블록 집계 검산", "BTC 블록 집계 재계산해줘", "비트코인 블록의 수수료 알려줘"):
            reply = replies(data, "WHALE", route(prompt)["task"], prompt)[0]["answer"]
            self.assertIn("615건", reply)
            self.assertNotIn("99백분위", reply)
        reply = ask(data, "블록 거래 제외 일반 체결 규모")
        self.assertIn("99백분위", reply)
        self.assertNotIn("615건", reply)

    def test_satoshi_totals_at_browser_safe_integer_boundary(self):
        current = market()
        blocks = current["sources"]["onchain"]["blocks"]
        for block in blocks:
            block["output_sat"] = (2**53-1) // len(blocks)
        blocks[0]["output_sat"] += (2**53-1) % len(blocks)
        self.assertIn("출력액 9,007,199,254,740,991 sat", ask(recorded(current)))
        blocks[0]["output_sat"] += 1
        self.assertNotIn("onchain", session.frame(current)["inputs"])

    def test_rehashed_statements_and_detached_receipts_are_rejected(self):
        original = recorded(market())
        for kind in ("fact", "missing", "counter", "id", "value", "time"):
            data = deepcopy(original)
            row = whale(data)
            if kind == "fact":
                row["evidence"][-1] += " 의도 확인"
            elif kind == "missing":
                row["metrics"].pop("onchain")
            elif kind == "counter":
                row["counter"][-1] = "확정"
            elif kind == "id":
                row["input_ids"].pop("onchain")
            elif kind == "value":
                row["metrics"]["onchain"]["blocks"][0]["tx_count"] += 1
            else:
                row["metrics"]["onchain"]["received_ms"] += 1
            row["opinion_id"] = identity({k:v for k,v in row.items() if k != "opinion_id"})
            data.update(source="BYBIT", close_ms=CLOSE)
            for read in (lambda:review(data["opinions"]), lambda:ask(data),
                         lambda:session.verify_saved(data, ["WHALE"])):
                with self.subTest(kind=kind), self.assertRaises(ValueError):
                    read()
        for key in ("frame", "blocks"):
            data = deepcopy(original)
            if key == "frame":
                data.pop(key)
            else:
                data["frame"]["inputs"]["onchain"]["blocks"].clear()
            with self.assertRaises(ValueError):
                ask(data)
