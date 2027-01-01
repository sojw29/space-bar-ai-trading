"""Grounded Korean replies for personal and department queries, without network access."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from subprocess import TimeoutExpired
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_peer_frame as extended
from agents.analysis_team import Agent, calculate, canonical, first_round, frame, identity, unavailable
from agents.analysis_team_answers import CHANNELS, TASKS, answer, replies, _seven, seven_query
from agents.analysis_team_instructions import route
from agents.analysis_team_review import review
from agents.analysis_team_roles import ROLES
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_personal_memory import example
    from .test_paper_room_source_frame import sample, source
    from .test_paper_room_team_context import article
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_personal_memory import example
    from test_paper_room_source_frame import sample, source
    from test_paper_room_team_context import article
    from test_paper_room_team_controls import report


def analysis(count=55, events=(), compute=calculate, bars=None, **fields):
    market = dict(report(candles(count) if bars is None else bars), **fields)
    frozen = frame(market, events=events)
    return dict(frame=frozen, opinions=first_round(frozen, compute),
                close_ms=frozen["close_ms"], source=frozen["source"])


def by_name(data):
    return {row["agent"]:row for row in data["opinions"]}


class TeamAnswerTests(TestCase):
    def setUp(self):
        self.data = analysis()
        self.rows = by_name(self.data)

    def test_member_order_citations_and_no_implicit_analysis(self):
        self.assertEqual(set(CHANNELS), {"ORG", "MARKET", "STRATEGY_DESK", "CONTROL", "OFFICE"})
        self.assertEqual(CHANNELS["ORG"]["members"], list(ROLES))
        self.assertCountEqual([name for key, c in CHANNELS.items() if key != "ORG" for name in c["members"]],
                              list(ROLES))
        self.data["opinions"].reverse()
        before = canonical(self.data)
        with patch("socket.socket", side_effect=AssertionError("network")), \
                patch.object(Agent, "analyze", side_effect=AssertionError("analysis")):
            for key, channel in CHANNELS.items():
                self.assertRegex(channel["label"], "[가-힣]")
                result = replies(self.data, key, "ASK", "판단 근거는?")
                self.assertEqual([r["agent"] for r in result], channel["members"])
                for reply in result:
                    row = self.rows[reply["agent"]]
                    self.assertEqual(set(reply), {"agent", "answer", "reference", "status"})
                    self.assertEqual(reply["reference"], row["opinion_id"])
                    self.assertEqual(reply["status"], row["status"])
                    self.assertTrue(reply["answer"].endswith("의견 ID " + row["opinion_id"]))
                    if row["verifiable"]:
                        self.assertIn(row["evidence"][0], reply["answer"])
                    else:
                        self.assertIn("판단을 보류", reply["answer"])
        self.assertEqual(before, canonical(self.data))

    def test_original_consult_schema_and_specific_evidence(self):
        q = "왜 판단을 바꿨어? 반례와 무효 조건, 지표도 알려줘"
        chart = self.rows["CHART"]
        response = answer(self.data, "CHART", q)
        self.assertEqual(set(response), {"question", "answer", "reference"})
        self.assertEqual(response["question"], q)
        self.assertEqual(response["reference"], chart["opinion_id"])
        for item in (chart["summary"], chart["evidence"][0], chart["counter"][0], chart["invalid_if"][0], "sma20"):
            self.assertIn(item, response["answer"])
        bars = candles(56)
        bars[-1].update(close=bars[-2]["close"], low=bars[-2]["close"])
        changed = analysis(bars=bars)
        current = by_name(changed)["CHART"]
        changed["revisions"] = [dict(agent="CHART", **Agent("CHART").revise(chart, current))]
        self.assertIn("LONG → 이번 판단 WAIT", answer(changed, "CHART", "이전 판단이 바뀐 이유")["answer"])
        changed["revisions"][0]["current"] = chart["opinion_id"]
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            answer(changed, "CHART", "이전 판단과 비교")

    def test_chart_names_closed_buckets_and_never_substitutes_five_minute_indicators(self):
        bars = candles(200)
        # The latest five-minute bar falls inside all three unfinished buckets.
        bars[-1].update(close=400., high=400.)
        data = analysis(bars=bars)
        before = canonical(data)
        chart = by_name(data)["CHART"]
        kst = timezone(timedelta(hours=9))
        for label, count in (("15분봉", 3), ("1시간봉", 12), ("4시간봉", 48)):
            end = chart["close_ms"] // (count * INTERVAL_MS) * (count * INTERVAL_MS)
            self.assertLess(end, chart["close_ms"])
            i = (end - bars[0]["timestamp_ms"]) // INTERVAL_MS
            expected = 100 * (bars[i-1]["close"] / bars[i-count]["open"] - 1)
            question = f"직전 {label}의 변화율 알려줘."
            self.assertEqual(route(question), dict(view="BRIEF", agent="CHART", task="ASK"))
            reply = answer(data, "CHART", question)
            self.assertEqual(reply["reference"], chart["opinion_id"])
            self.assertIn(label, reply["answer"])
            self.assertIn(datetime.fromtimestamp(end/1000, kst).strftime("%Y-%m-%d %H:%M KST"), reply["answer"])
            self.assertIn(f"{expected:+.8g}%", reply["answer"])
            self.assertNotIn("400", reply["answer"].split("의견 ID")[0])
        for text in ("CHART 일봉 RSI 알려줘", "CHART 4h RSI", "CHART 4시간 RSI",
                     "15분봉 RSI(7) 얼마야?", "4시간봉 MACD", "CHART 지난 4시간 변화율",
                     "30분봉 등락률", "ETH 1시간봉 변화율", "내일 4시간봉 변화율", "1시간봉과 일봉 비교"):
            if text.startswith("CHART"):
                self.assertEqual(route(text), dict(view="BRIEF", agent="CHART", task="ASK"))
            msg = answer(data, "CHART", text)["answer"]
            self.assertIn("확인할 수 없습니다", msg)
            self.assertIn("기본 지표는 5분봉 기준입니다", msg)
            self.assertNotRegex(msg, r"rsi14|macd|%|20봉 평균|상승 추세")
        self.assertIn("rsi14", answer(data, "CHART", "5분봉 RSI")["answer"])
        self.assertEqual(route("5분봉 ATR 알려줘"), dict(view="BRIEF", agent="CHART", task="ASK"))
        self.assertIn("확인할 수 없습니다", answer(data, "CHART", "5분봉 RSI(7)")["answer"])
        self.assertIn("미완성", answer(self.data, "CHART", "4시간봉 변화율")["answer"])
        self.assertEqual(canonical(data), before)

    def test_chart_recalculates_aligned_hour_and_quarter_hour_from_frozen_prices(self):
        from agents.atlas import calculate_atr, calculate_rsi
        bars = candles(200)
        for i, b in enumerate(bars):
            price = 100 + (i * 17) % 13
            b.update(open=price, close=price + 1, high=price+2+i%5, low=price-1-i%4)
        bars[-1].update(close=9999., high=9999.)
        data = analysis(bars=bars)
        before = canonical(data)
        chart = by_name(data)["CHART"]
        for label, size in (("15분봉", 3), ("1시간봉", 12)):
            # Independent grouping, even when the first/last group is incomplete.
            groups = {}
            for bar in bars:
                groups.setdefault(bar["timestamp_ms"] // (size*INTERVAL_MS), []).append(bar)
            closed = [dict(high=max(b["high"] for b in g), low=min(b["low"] for b in g),
                           close=g[-1]["close"]) for g in groups.values() if len(g)==size][-55:]
            rsi = calculate_rsi([b["close"] for b in closed])
            atr = calculate_atr(closed)
            query = f"CHART {label} RSI(14)와 ATR 14 알려줘"
            self.assertEqual(route(query), dict(view="BRIEF", agent="CHART", task="ASK"))
            reply = answer(data, "CHART", query)
            self.assertEqual(reply["reference"], chart["opinion_id"])
            self.assertIn(f"RSI(14) {rsi:.8g}", reply["answer"])
            self.assertIn(f"ATR(14) {atr:.8g} USDT", reply["answer"])
            self.assertIn(f"{label} {len(closed)}개", reply["answer"])
            self.assertIn("KST 마감", reply["answer"])
            self.assertNotIn("ATR", answer(data, "CHART", f"{label} RSI 얼마야?")["answer"])
            direct = replies(data, "CHART", "ASK", f"{label} ATR")[0]["answer"]
            self.assertIn(f"ATR(14) {atr:.8g}", direct)
            self.assertNotIn("RSI", direct)
            check = replies(data, "CHART", "VERIFY", f"{label} RSI 재계산해줘")[0]["answer"]
            self.assertIn(f"RSI(14) {rsi:.8g}", check)
            self.assertNotIn("rsi14", check)
        self.assertEqual(before, canonical(data))

    def test_chart_requires_fifteen_closed_buckets_and_never_infers_another_interval(self):
        for count in (14, 15):
            bars = candles(count * 12 + 1)
            base = (bars[0]["timestamp_ms"] // 3600000) * 3600000
            for i, bar in enumerate(bars):
                bar["timestamp_ms"] = base + i*INTERVAL_MS
                bar.update(open=80, high=81, low=79, close=80)
            bars[-1].update(high=800, close=800)
            data = analysis(bars=bars, source="CSV", status="HISTORY")
            text = answer(data, "CHART", "1시간봉 RSI와 ATR")["answer"]
            self.assertIn("과거 CSV", text)
            self.assertIn(f"1시간봉 {count}개", text)
            if count == 15:
                self.assertIn("RSI(14) 50", text)
                self.assertIn("ATR(14) 2 USDT", text)
            else:
                self.assertIn("최소 15개", text)
                self.assertNotRegex(text, r"RSI\(14\) \d|ATR\(14\) \d")
        self.assertIn("최소 15개", answer(data, "CHART", "4시간봉 ATR")["answer"])
        for text in ("최근 1시간 RSI", "ETH 15분봉 RSI", "15분봉과 1시간봉 RSI", "15분봉 RSI 7",
                     "15분봉 RSI와 MACD", "지난주 1시간봉 ATR", "1시간봉 RSI 및 종가", "내일 1시간봉 RSI"):
            response = answer(data, "CHART", text)["answer"]
            self.assertIn("확인할 수 없습니다", response)
            self.assertNotRegex(response, r"RSI\(14\) \d|ATR\(14\) \d|rsi14")

    def test_chart_rejects_altered_or_future_bucket_even_with_new_opinion_id(self):
        for key, delta in (("change_4h_pct", 1), ("close_4h_ms", 48*INTERVAL_MS)):
            data = analysis(200)
            chart = by_name(data)["CHART"]
            chart["metrics"][key] += delta
            chart["opinion_id"] = identity({k:v for k, v in chart.items() if k != "opinion_id"})
            with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                answer(data, "CHART", "4시간봉 변화율")
            with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                answer(data, "CHART", "4시간봉 RSI")

    def test_five_minute_return_and_studies_cite_only_requested_values(self):
        bars = candles(200)
        bars[-1].update(open=125., high=126., low=120., close=122.5)
        data = analysis(bars=bars)
        before = canonical(data)
        chart = by_name(data)["CHART"]
        metrics = chart["metrics"]
        for question, expected in (
            ("Bybit BTC 5분봉 변화율", ("시가 대비 종가 변화율은 -2%",)),
            ("CHART BTCUSDT 5분봉 MACD", (f"MACD(12,26) {metrics['macd']:.10g} USDT",
                                        f"신호선(9) {metrics['macd_signal9']:.10g} USDT")),
            ("5분봉 ADX(14)와 볼린저밴드", (f"ADX(14) {metrics['adx14']:.10g}",
                                       f"하단 {metrics['band_lower']:.10g}", f"중심 {metrics['sma20']:.10g}",
                                       f"상단 {metrics['band_upper']:.10g}")),
            ("5분봉 VWAP 알려줘", (f"VWAP 근삿값 {metrics['hlc3_vwap20_proxy']:.10g} USDT",)),
        ):
            with self.subTest(question):
                self.assertEqual(route(question), dict(view="BRIEF", agent="CHART", task="ASK"))
                reply = answer(data, "CHART", question)
                self.assertEqual(reply["reference"], chart["opinion_id"])
                for token in ("Bybit BTCUSDT", "2023-11-15 23:55 KST", "확정 5분봉", *expected):
                    self.assertIn(token, reply["answer"])
                self.assertNotRegex(reply["answer"], r"rsi14|change_1h_pct|atr14|상승 추세")
        self.assertEqual(canonical(data), before)

    def test_chart_regression_and_breakout_do_not_share_their_last_bar(self):
        bars = candles(200)
        for bar in bars:
            bar.update(open=100, high=110, low=90, close=100, volume=0)
        question = "BTC 5분봉 추세선과 돌파 실패 알려줘"
        self.assertEqual(route(question), dict(view="BRIEF", agent="CHART", task="ASK"))
        for high, low, close, result, condition in (
            (111, 89, 100, "상단 돌파 실패 · 하단 이탈 실패", "종가가 직전 범위 안"),
            (110, 90, 110, "상단 미돌파 · 하단 미이탈", "종가가 직전 범위 안"),
            (120, 96, 120, "종가 상단 돌파 · 하단 미이탈", "다음 종가가 110 이하"),
            (102, 80, 80, "상단 미돌파 · 종가 하단 이탈", "다음 종가가 90 이상"),
        ):
            bars[-1].update(high=high, low=low, close=close)
            data = analysis(bars=bars, source="CSV", status="HISTORY")
            original = canonical(data)
            text = answer(data, "CHART", question)["answer"]
            for token in ("과거 CSV", "직전 20봉의 지지선 90, 저항선 110", result, condition,
                          "고가와 저가가 나타난 순서는 알 수 없습니다", "투표에 중복 반영하지 않습니다"):
                self.assertIn(token, text)
            # Twenty closes at 100 except the last. The centred sum of
            # squared indices is 665. The latest observation is 9.5 above x̄.
            delta = close-100
            slope = 9.5*delta/665
            fitted = 100+delta/20+9.5*slope
            self.assertIn(f"기울기 {slope:+.9g} USDT/봉", text)
            self.assertIn(f"추세선 값 {fitted:.10g} USDT", text)
            self.assertIn(f"차이(종가−추세선) {close-fitted:+.9g} USDT", text)
            check, = replies(data, "CHART", "VERIFY", question)
            self.assertIn(result, check["answer"])
            self.assertIn("VWAP 계산을 보류", answer(data, "CHART", "5분봉 VWAP")["answer"])
            self.assertEqual(original, canonical(data))

    def test_chart_sma_uses_only_requested_five_minute_metrics(self):
        data = analysis(200)
        before = canonical(data)
        chart = by_name(data)["CHART"]
        for question, spans in (("5분봉 20봉 이동평균과 50봉 이동평균 알려줘", (20, 50)),
                                ("5분봉 이동평균 알려줘", (20, 50)), ("SMA20 5분봉", (20,)),
                                ("5분봉 20봉과 50봉 단순 이동평균", (20, 50)),
                                ("SMA(50)", (50,)), ("BTCUSDT 5분봉 SMA20은?", (20,)),
                                ("CHART 5분봉 단순 이동평균선 50봉", (50,))):
            self.assertEqual(route(question), dict(view="BRIEF", agent="CHART", task="ASK"))
            reply = answer(data, "CHART", question)
            self.assertEqual(reply["reference"], chart["opinion_id"])
            self.assertIn("2023-11-15 23:55 KST 마감 · 확정 5분봉", reply["answer"])
            for span in (20, 50):
                if span in spans:
                    value = chart["metrics"][f"sma{span}"]
                    self.assertIn(f"SMA({span}) {value:.10g} USDT", reply["answer"])
                else:
                    self.assertNotIn(f"SMA({span})", reply["answer"])
            self.assertNotRegex(reply["answer"], r"rsi14|atr14|20봉 평균|상승 추세")
        self.assertEqual(before, canonical(data))

    def test_chart_sma_uses_complete_quarter_hours_and_keeps_the_saved_vote(self):
        bars = candles(200)
        bars[-1].update(high=9000, close=9000)
        data = analysis(bars=bars, source="CSV", status="HISTORY")
        before = canonical(data)
        chart = by_name(data)["CHART"]
        groups = {}
        for bar in bars:
            groups.setdefault(bar["timestamp_ms"] // (3*INTERVAL_MS), []).append(bar)
        closes = [g[-1]["close"] for g in groups.values() if len(g) == 3]
        self.assertNotIn(9000, closes)
        question = "15분봉 SMA20과 SMA50 검산해줘"
        self.assertEqual(route(question), dict(view="BRIEF", agent="CHART", task="VERIFY"))
        reply, = replies(data, "CHART", "VERIFY", question)
        self.assertEqual(reply["reference"], chart["opinion_id"])
        self.assertIn("과거 CSV BTCUSDT · 2023-11-15 23:45 KST 마감 · 확정 15분봉", reply["answer"])
        for span in (20, 50):
            expected = sum(closes[-span:]) / span
            self.assertIn(f"SMA({span}) {expected:.10g} USDT", reply["answer"])
            self.assertNotIn(f"SMA({span}) {chart['metrics'][f'sma{span}']:.10g}", reply["answer"])
        self.assertIn("투표에 중복 반영하지 않습니다", reply["answer"])
        self.assertEqual(before, canonical(data))

    def test_chart_sma_requires_the_full_requested_window(self):
        for span in (20, 50):
            for n in (span-1, span):
                bars = candles(3*n + 2)
                base = bars[0]["timestamp_ms"] // (3*INTERVAL_MS) * (3*INTERVAL_MS)
                for i, bar in enumerate(bars):
                    bar["timestamp_ms"] = base + i*INTERVAL_MS
                data = analysis(bars=bars)
                question = f"15분봉 SMA{span}와 RSI"
                text = answer(data, "CHART", question)["answer"]
                self.assertIn(f"확정 15분봉 {n}개", text)
                if n == span:
                    self.assertIn(f"SMA({span}) ", text)
                    self.assertIn("RSI(14) ", text)
                else:
                    self.assertIn(f"최소 {span}개", text)
                    self.assertNotRegex(text, r"SMA\(|RSI\(")
        self.assertIn("최소 50개", answer(self.data, "CHART", "15분봉 SMA20과 SMA50")["answer"])

    def test_chart_sma_rejects_unavailable_series_and_wrong_spans(self):
        data = analysis(200)
        for q in ("CHART SMA200", "5분봉 SMA200", "SMA(10)", "SMA2 0", "SMA20과 SMA(20)",
                  "20봉 지수이동평균", "200봉 이동평균", "5분봉 EMA20", "5분봉 SMA20과 EMA50",
                  "5분봉 가중 이동평균", "5분봉 200봉과 50봉 단순이동평균", "5분봉 이동평균 2 0",
                  "ETH 5분봉 SMA20", "OKX 15분봉 SMA50", "CSV SMA20", "5분봉과 15분봉 SMA20",
                  "30분봉 20봉 이동평균", "어제 5분봉 SMA50", "15분봉 SMA20과 MACD"):
            for task in ("ASK", "VERIFY"):
                reply, = replies(data, "CHART", task, q)
                self.assertIn("확인할 수 없습니다", reply["answer"], q)
                self.assertNotRegex(reply["answer"], r"SMA\(|20봉 평균|확정 5분봉|확정 15분봉", q)

    def test_chart_rejects_other_assets_dates_and_reversed_return_bases(self):
        data = analysis(200)
        for q in ("ETH 5분봉 ADX", "OKX BTC 5분봉 MACD", "과거 CSV 5분봉 VWAP", "XRP 추세선",
                  "5분봉 MACD(5,10,3)", "어제 5분봉 돌파 실패", "5분봉과 15분봉 추세선", "15분봉 ADX",
                  "4시간봉 볼린저밴드", "1시간봉 VWAP", "5분봉 종가 대비 시가 변화율",
                  "15분봉 종가 대비 시가 변화율", "종가 15분봉 시가 변화율", "BTC 5분봉 가격",
                  "미완성 5분봉 RSI", "일봉 ADX14", "1 5분봉 MACD", "지난주 5분봉 RSI"):
            message = answer(data, "CHART", q)["answer"]
            self.assertIn("확인할 수 없습니다", message, q)
            self.assertNotRegex(message, r"adx14|rsi14|macd|%|추세선 값|20봉 평균|확정 5분봉", q)
        csv = analysis(200, source="CSV", status="HISTORY")
        self.assertIn("확인할 수 없습니다", answer(csv, "CHART", "Bybit 5분봉 변화율")["answer"])

    def test_chart_generic_questions_do_not_substitute_a_different_market(self):
        other = ("OKX BTC 거래량", "ETH 추세", "BTC/EUR 가격", "BTCUSDC 근거",
                 "이더리움 추세", "바이낸스 BTC 분석", "BTC와 SOL 비교", "업비트 비트코인 지표",
                 "XRP 판단", "BTC 현물 종가", "CSV 근거", "리플 거래량")
        for data, queries in ((self.data, other), (analysis(source="CSV", status="HISTORY"), ("Bybit 추세",))):
            original = by_name(data)["CHART"]
            for query in queries:
                for task in ("ASK", "VERIFY"):
                    reply, = replies(data, "CHART", task, query)
                    self.assertIn("확인할 수 없습니다", reply["answer"], (task, query))
                    self.assertNotIn(original["summary"], reply["answer"])
                    self.assertNotIn(original["evidence"][0], reply["answer"])
                    self.assertEqual(reply["reference"], original["opinion_id"])
        combined = answer(self.data, "CHART", "5분봉 RSI랑 MACD 알려줘")["answer"]
        self.assertIn("rsi14 ", combined)
        self.assertIn("MACD(12,26)", combined)
        for q in ("BTC 추세", "CHART Bybit BTC/USDT 분석", "바이비트 비트코인 거래량", "판단 근거는?"):
            self.assertIn(self.rows["CHART"]["summary"], answer(self.data, "CHART", q)["answer"])

    def test_chart_replays_saved_five_minute_opinion_and_round_cutoff(self):
        valid = analysis(200)
        for altered in ("asof", "prices", "study"):
            data = deepcopy(valid)
            if altered == "asof":
                data["asof"] = "2023-11-15T14:55:11+00:00"
            elif altered == "prices":
                data["frame"]["inputs"]["bars"][-21]["low"] -= 1
            else:
                row = by_name(data)["CHART"]
                row["metrics"]["macd_signal9"] += 1
                row["opinion_id"] = identity({k:v for k,v in row.items() if k != "opinion_id"})
            for question in ("5분봉 추세선", "5분봉 MACD", "5분봉 변화율", "15분봉 ATR", "SMA20", "15분봉 SMA50"):
                with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH", msg=(altered, question)):
                    answer(data, "CHART", question)

    def test_counter_gaps_conditions_and_verify_select_distinct_original_fields(self):
        self.assertEqual(set(TASKS), {"ASK", "COUNTER", "GAPS", "CONDITIONS", "VERIFY"})
        row = self.rows["CHART"]
        requests = {task: replies(self.data, "CHART", task, "근거와 수치")[0]["answer"] for task in TASKS}
        self.assertIn(row["counter"][0], requests["COUNTER"])
        self.assertNotIn(row["summary"], requests["COUNTER"])
        self.assertNotIn(row["evidence"][0], requests["COUNTER"])
        self.assertEqual(answer(self.data, "CHART", "반대 의견만 모아줘")["answer"], requests["COUNTER"])
        self.assertIn(row["invalid_if"][0], requests["CONDITIONS"])
        self.assertIn(row["scenarios"][0], requests["CONDITIONS"])
        self.assertIn("저장된 원본 의견", requests["VERIFY"])
        self.assertIn(row["evidence"][0], requests["VERIFY"])
        self.assertIn("rsi14", requests["VERIFY"])
        self.assertNotIn("검증 통과", requests["VERIFY"])
        flow = replies(self.data, "FLOW", "GAPS", "추가 자료는?")[0]
        self.assertEqual(flow["status"], "PARTIAL")
        self.assertIn(self.rows["FLOW"]["missing"][0], flow["answer"])
        self.assertIn(self.rows["FLOW"]["uncertainty"], flow["answer"])
        for task in TASKS:
            reply, = replies(self.data, "WHALE", task, "근거는?")
            self.assertEqual(reply["status"], "INSUFFICIENT")
            self.assertIn("판단을 보류", reply["answer"])

    def test_faults_remaining_data_and_memory_do_not_invent_trades_or_outcomes(self):
        def fault(obs):
            if obs["agent"] == "WHALE":
                raise RuntimeError("private_stack_trace")
            return calculate(obs)
        market = analysis(80, compute=fault)
        market_replies = replies(market, "MARKET", "ASK", "왜?")
        self.assertEqual([r["agent"] for r in market_replies if r["status"] == "ERROR"], ["WHALE"])
        self.assertNotIn("private_stack_trace", canonical(market_replies))
        quant = answer(market, "QUANT", "과거 유사 사례는?")["answer"]
        self.assertIn(by_name(market)["QUANT"]["evidence"][-1], quant)
        self.assertIn("미래 수익 확률을 추정하지 않았습니다", quant)
        events = example(3, market["close_ms"] - INTERVAL_MS)
        question = "지난 회의의 개인 손실 원인이 뭐였어?"
        without = analysis(80, events=events[:1])
        self.assertIn("성과를 판단할 수 없습니다", answer(without, "MEMORY", question)["answer"])
        with_closed = analysis(80, events=events)
        self.assertIn("비용 후 -1.5", answer(with_closed, "MEMORY", question)["answer"])
        self.assertIn("독립 관측용", answer(with_closed, "AUDITOR", question)["answer"])
        self.assertIn("우열을 정할 수 없습니다", answer(market, "STRATEGY", "가장 성과가 좋은 전략은?")["answer"])
        self.assertIn("비교 자료는 없습니다", answer(market, "HUNTER", "이더리움과 비트코인 비교")["answer"])

    def test_saved_prints_never_substitute_another_market_or_window(self):
        # No funding ticker or book. Scope must still apply to both print readers.
        market = source()
        frozen = extended.frame(dict(market, sources=sample(market)))
        data = dict(frame=frozen, opinions=extended.first_round(frozen, extended.calculate))
        rows, saved = by_name(data), canonical(data)
        for text in ("바이낸스 선물 테이커 체결량은?", "OKX BTCUSDT 공개 체결 표본 규모는?",
                     "이더리움 대형 체결 규모는?", "비트코인 현물 체결량은?", "XRPUSDT 체결 근거는?",
                     "직전 1시간 체결 규모는?", "Bybit BTCUSDT 15분봉 체결 표본", "어제 체결 분포",
                     "BTC 5분봉과 1시간봉 체결량", "ETH 5분봉 체결량과 호가", "리플 고래 체결량"):
            team = replies(data, "MARKET", "ASK", text)
            for role in ("WHALE", "FLOW"):
                with self.subTest(role=role, text=text):
                    response = answer(data, role, text)
                    self.assertEqual(response["reference"], rows[role]["opinion_id"])
                    self.assertEqual(response["answer"], next(r["answer"] for r in team if r["agent"] == role))
                    self.assertIn("Bybit BTCUSDT 무기한", response["answer"])
                    self.assertIn("확인할 수 없", response["answer"])
                    self.assertNotRegex(response["answer"], r"\d+건|\d BTC|99백분위|OKX 대비")
        for role, topic, expected in (("WHALE", "대형 체결 규모와 표본 한계는?", "99백분위"),
                                      ("FLOW", "테이커 매수 체결 규모", "테이커 매수 50건")):
            for prefix in ("", "Bybit BTC/USDT 직전 5분봉의 ", role + "에게 비트코인 무기한 "):
                self.assertIn(expected, answer(data, role, prefix + topic)["answer"])
            for other in ("바이낸스 선물 수급 근거", "ETHUSDT 근거", "XRP 분석 근거", "현물 분석 결과"):
                self.assertNotIn(expected, answer(data, role, other)["answer"])
        self.assertIn("개인 모의 원장", answer(data, "FLOW", "개인 모의 매수 체결량은?")["answer"])
        for question in ("OKX와 Bybit의 종가 차이 근거는?", "OKX 수급은?"):
            pair = answer(data, "FLOW", question)["answer"]
            self.assertIn("OKX 대비", pair)
            self.assertNotIn("테이커 매수", pair)
        self.assertEqual(canonical(data), saved)

    def test_worker_failures_are_not_missing_market_data_or_raw_exceptions(self):
        market = source()
        market["sources"] = sample(market)
        original = extended.frame(market)

        def partial(obs):
            if obs["agent"] == "FLOW":
                raise TimeoutExpired("private_worker", 5)
            if obs["agent"] == "HUNTER":
                raise RuntimeError("private_worker")
            if obs["agent"] == "CHART":
                return unavailable("WORKER_START", error=True)
            if obs["agent"] == "PULSE":
                return unavailable("private_worker", error=True)
            return extended.calculate(obs)

        data = dict(frame=original, opinions=extended.first_round(original, partial))
        rows = by_name(data)
        self.assertEqual(rows["WHALE"]["metrics"]["prints"]["count"], 100)
        self.assertEqual(rows["FLOW"]["input_ids"]["trades"], rows["WHALE"]["input_ids"]["trades"])
        saved = canonical(data)
        faults = {"FLOW": "분석 시간 초과", "HUNTER": "계산 실패", "CHART": "분석 시작 실패", "PULSE": "분석 오류"}
        for task in TASKS:
            results = replies(data, "MARKET", task, "체결 표본과 다른 종목 비교")
            for row in results:
                name = row["agent"]
                if name in faults:
                    self.assertEqual((row["status"], row["reference"]), ("ERROR", rows[name]["opinion_id"]))
                    self.assertIn(faults[name], row["answer"])
                    self.assertIn("판단을 보류", row["answer"])
                    self.assertNotIn("표본이 부족", row["answer"])
                    self.assertNotIn("비교 자료는 없습니다", row["answer"])
                    self.assertNotIn("private_worker", row["answer"])
        self.assertIn("분석 시간 초과", answer(data, "FLOW", "호가 잔량은?")["answer"])
        self.assertIn("개인 모의 원장", answer(data, "FLOW", "개인 주문 체결은?")["answer"])
        self.assertIn("긴급 정지", answer(data, "FLOW", "거래를 중지해")["answer"])
        self.assertIn("실행하거나", answer(data, "FLOW", "실거래 주문해")["answer"])
        self.assertIn("해당 번호로 종료된 15인 회의", answer(
            data, "CHART", "15인 회의 #2에서 CHART 예측이 맞았어?")["answer"])
        self.assertEqual(canonical(data), saved)

    @staticmethod
    def seven_records(close, seq=2):
        signal = dict(kind="SUBMIT", seq=seq, symbol="BTCUSDT", source="BYBIT", close_ms=close,
                      created_ms=close+1, decision="SHORT")
        audit = dict(kind="AUDIT", seq=seq+4, subject_seq=seq, subject_kind="SUBMIT", symbol="BTCUSDT",
                     source="BYBIT", close_ms=close, published_ms=close+1, decision="SHORT",
                     regime="DOWN", start_ms=close+INTERVAL_MS, end_ms=close+7*INTERVAL_MS,
                     created_ms=close+7*INTERVAL_MS+1, open=100, close=99, change_pct=-1)
        return signal, audit

    def test_seven_submission_receipt_and_time_boundaries(self):
        close = self.data["close_ms"] - 8 * INTERVAL_MS
        signal, audit = self.seven_records(close)
        query = "7인제출#2결과"
        self.assertTrue(seven_query(query))
        self.assertFalse(seven_query("17인회의결과"))

        def lookup(records, question=query, digest=None):
            end = self.data["close_ms"]
            row = dict(verifiable=True, symbol="BTCUSDT", source="BYBIT", close_ms=end, asof_ms=end+1000,
                       input_ids={"memory": digest or identity(records)})
            return " ".join(_seven({"frame": {"inputs": {"memory": records}}}, row, question))

        records = [signal, audit]
        self.assertIn("방향과 일치했습니다", lookup(records))
        self.assertIn("일치하지 않았습니다", lookup([signal, dict(audit, close=100, change_pct=0)]))
        self.assertIn("판정하지 않습니다", lookup([dict(r, decision="WAIT") for r in records]))
        self.assertNotIn("평가 #6", lookup(records, digest=identity([])))
        self.assertNotIn("평가 #6", lookup([audit]))
        self.assertNotIn("평가 #6", lookup([signal, audit, dict(audit, seq=7)]))
        self.assertNotIn("평가 #6", lookup(records, "어제7인회의결과"))
        self.assertIn("평가 #6", lookup(records, "오늘7인회의결과"))
        for text in ("7인평가#2결과", "7인제출#999결과", "7인제출#2와#3비교", "7인제출#x결과"):
            self.assertNotIn("평가 #6", lookup(records, text))
        for change in (dict(subject_kind="REVIEW"), dict(subject_seq=3), dict(source="CSV"),
                       dict(decision="LONG"), dict(created_ms=self.data["close_ms"]),
                       dict(published_ms=close+2), dict(change_pct=3), dict(end_ms=self.data["close_ms"])):
            with self.subTest(change=change):
                self.assertNotIn("평가 #6", lookup([signal, dict(audit, **change)]))

    def test_seven_ambiguous_dates_or_identifiers_never_quote_a_different_submission(self):
        close = self.data["close_ms"] - 8 * INTERVAL_MS
        frozen = self.data["frame"]
        frozen["inputs"]["memory"] = [*self.seven_records(close-86_400_000), *self.seven_records(close, 9)]
        frozen["id"] = identity({k:v for k,v in frozen.items() if k != "id"})
        self.data["opinions"] = first_round(frozen, calculate)
        before = canonical(self.data)
        for text, seq in (("지난 7인 회의 결과", 9), ("오늘 7인 회의 결과", 9),
                          ("어제 7명 회의 결과", 2), ("어제 7인 제출 번호 #2번 결과", 2),
                          ("V26 제출 2번 결과", 2), ("7인 제출 #2 결과가 맞았어?", 2)):
            with self.subTest(text=text):
                message = answer(self.data, "MEMORY", text)["answer"]
                self.assertIn(f"7인 제출 #{seq} ·", message)
                self.assertIn(f"평가 #{seq+4} ·", message)
        for text in ("내일 7인 회의 결과", "그저께 7인 회의 결과", "그제 7인 제출 #2 결과",
                     "어제와 오늘 7인 회의 결과", "오늘 7인 제출 #2 결과", "어제 7인 회의 #9 결과",
                     "7인 회의 999 결과", "7인 제출 #2.5 결과", "7인 제출 #2 99 결과",
                     "7인 제출 #2 또는 #x 결과", "V26 제출 #02 결과", "7인 제출 -2번 결과",
                     "7인 평가 번호 #2 결과", "7인 감사 #9 결과", "7인 제출 번호 결과"):
            with self.subTest(text=text):
                message = answer(self.data, "MEMORY", text)["answer"]
                self.assertNotRegex(message, r"7인 제출 #\d|COMMANDER|평가 #|KST|%|방향과 일치")
        self.assertEqual(canonical(self.data), before)

    def test_missing_observer_explains_recovery_without_inventing_a_historical_cause(self):
        view = report(candles(55))["observations"]["bybit"]
        seen = []
        for bybit in (None, dict(view, status="DELAYED", close_ms=view["close_ms"] - INTERVAL_MS),
                      dict(view, checked="2021-01-01T00:00:00+00:00"),
                      dict(view, chart_check={"status": "DIFFERENT"})):
            # An available OKX book cannot stand in for a Bybit observation.
            saved = analysis(observations={"okx": view, **({"bybit": bybit} if bybit else {})})
            original = canonical(saved)
            discussion = review(saved["opinions"])
            self.assertTrue(discussion["shield_veto"])
            self.assertTrue(discussion["entry_blocked"])
            with patch("socket.socket", side_effect=AssertionError("network")), \
                    patch.object(Agent, "analyze", side_effect=AssertionError("analysis")):
                messages = []
                for name in ("SHIELD", "EXECUTOR", "AUDITOR"):
                    row = by_name(saved)[name]
                    msg = answer(saved, name, "원장 상태와 거부 이유는?", review=discussion)["answer"]
                    messages.append(msg)
                    self.assertEqual(row["status"], "INSUFFICIENT")
                    for text in ("이 회차", "공개 관측 원장", "개인 모의 원장", "Bybit", "같은 마감", "새 회의"):
                        self.assertIn(text, msg)
                    self.assertEqual("다음 확정봉" in msg, name != "AUDITOR")
                    self.assertNotRegex(msg, r"지연|수집 실패|잔고 0|모의 현금|차트 불일치")
                    self.assertTrue(msg.endswith("의견 ID " + row["opinion_id"]))
                    if name == "AUDITOR":
                        self.assertNotIn("위험 한도", msg)
                    else:
                        self.assertIn(discussion["reason"], msg)
                seen.append(tuple(messages))
            self.assertEqual(canonical(saved), original)
        self.assertEqual(len(set(seen)), 1)

    def test_observer_recovery_is_scoped_to_the_recorded_market_and_task(self):
        for state, origin, marker in (("HISTORY", "CSV", "과거 CSV"), ("DELAYED", "BYBIT", "시세가 지연")):
            saved = analysis(source=origin, status=state)
            for task in ("ASK", "GAPS", "VERIFY", "CONDITIONS"):
                replies_ = replies(saved, "CONTROL", task, "자료 누락 원인은?")
                for reply in replies_:
                    if reply["agent"] == "DEVIL":
                        self.assertNotIn("공개 관측 원장", reply["answer"])
                    else:
                        self.assertIn(marker, reply["answer"])
                        self.assertEqual("다음 확정봉" in reply["answer"],
                                         origin == "BYBIT" and reply["agent"] != "AUDITOR")
                        self.assertIn("새 회의", reply["answer"])
            self.assertNotIn("새 회의", answer(saved, "SHIELD", "반대 의견만")["answer"])
            self.assertIn("질문으로 주문", answer(saved, "EXECUTOR", "실거래 주문해")["answer"])
            self.assertIn("긴급 정지", answer(saved, "SHIELD", "신규 거래를 중지해")["answer"])
        for name in ("SHIELD", "EXECUTOR", "AUDITOR"):
            self.assertNotIn("새 회의", answer(self.data, name, "원장 확인")["answer"])

    def test_invalid_observer_is_distinct_from_a_failed_worker(self):
        for field, phrase in (("equity", "잔고와 손익"), ("levels", "위험 한도")):
            view = report(candles(55))["observations"]["bybit"]
            if field == "levels":
                view["ledger"]["levels"]["daily_floor"] = -1
            else:
                view["ledger"][field] += 1
            saved = analysis(observations={"bybit": view})
            for name in ("SHIELD", "EXECUTOR", "AUDITOR"):
                msg = answer(saved, name, "원장 상태는?")["answer"]
                if field == "levels" and name == "AUDITOR":
                    self.assertNotIn("위험 한도", msg)
                    continue
                self.assertEqual(by_name(saved)[name]["status"], "ERROR")
                self.assertIn(phrase, msg)
                self.assertIn("공개 관측 원장", msg)
                self.assertNotIn("누락", msg)
                for task in ("GAPS", "VERIFY", "CONDITIONS"):
                    self.assertIn(phrase, replies(saved, name, task, "원장 상태는?")[0]["answer"])
        broken = analysis(compute=lambda obs: unavailable("TIMEOUT", error=True))
        for name in ("SHIELD", "EXECUTOR", "AUDITOR"):
            msg = answer(broken, name, "원장 누락이야?")["answer"]
            self.assertIn("시간 초과", msg)
            self.assertNotIn("공개 관측 원장", msg)

    def test_older_consult_text_replays_unchanged_after_new_observer_guidance(self):
        from agents.analysis_team_scene import scene
        from agents.analysis_team_session import research, summary

        market = dict(report(candles(55)), observations={})
        prefix = dict(source="BYBIT", close_ms=market["market"]["close_ms"])
        with patch("agents.analysis_team_session.first_round", side_effect=lambda f: first_round(f, calculate)):
            first = research(dict(prefix, action="research", agent="ALL"), market, [])
        stamp = first["frame"]["asof_ms"]
        question = dict(prefix, agent="SHIELD", question="위험 한도는?")
        row = by_name(first)["SHIELD"]
        original = (f"SHIELD 규칙 기반 답변 · {row['summary']} 이 회차의 최종 검토 기록은 아직 없습니다. "
                    "확인 가능한 분석 근거가 없어 판단을 보류합니다. 추가 확인 필요 · MISSING_LEDGER, MISSING_RISK "
                    "의견 ID " + row["opinion_id"])
        old = dict(question, answer=original, reference=row["opinion_id"], initial_seq=1, asof=first["asof"])
        events = [dict(seq=1, kind="RESEARCH", data=first, created_ms=stamp),
                  dict(seq=2, kind="CONSULT", data=old, created_ms=stamp+1)]
        # The next chart and its healthy ledger must never become the answer's evidence.
        new = research(dict(question, action="consult"), report(candles(56)), events)
        self.assertEqual(new["reference"], old["reference"])
        self.assertIn("공개 관측 원장", new["answer"])
        events.append(dict(seq=3, kind="CONSULT", data=new, created_ms=stamp+2))
        restored = summary(events)
        self.assertEqual([q["answer"] for q in restored["questions"]], [original, new["answer"]])
        self.assertEqual(len(scene(events, restored)["entries"]), 3)

    def test_review_bound_to_one_round_and_no_false_claim_of_veto(self):
        market = analysis(56)
        discussion = review(market["opinions"])
        self.assertTrue(discussion["shield_veto"])
        question = "SHIELD가 거부한 이유를 설명해줘"
        answer_, = replies(market, "SHIELD", "ASK", question, review=discussion)
        self.assertIn(discussion["reason"], answer_["answer"])
        self.assertEqual(answer(market, "SHIELD", question, review=discussion)["answer"], answer_["answer"])
        self.assertIn("최종 검토 기록은 아직 없습니다", answer(market, "SHIELD", question)["answer"])
        clear = review(self.data["opinions"])
        self.assertIn("거부권을 행사하지 않았습니다",
                      replies(self.data, "ATLAS", "ASK", question, review=clear)[0]["answer"])
        for invalid in (clear, dict(discussion, orders_enabled=True), dict(discussion, paper_only=False)):
            with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                replies(market, "CONTROL", "ASK", question, review=invalid)

    def test_untrusted_news_and_command_text_never_become_actions_or_output(self):
        now = datetime.fromisoformat(report(candles())["asof"])
        item = article("Bitcoin ETF private_instructions risk_stop", "article", seen=now)
        market = analysis(news_health={"status":"OK"}, news={"articles":[item]})
        before = canonical(market)
        news, = replies(market, "PULSE", "ASK", "오늘 가장 중요한 뉴스가 뭐야?")
        self.assertIn("중요도 순위", news["answer"])
        self.assertNotIn("private_instructions", news["answer"])
        self.assertNotIn("risk_stop", news["answer"])
        result = replies(market, "ORG", "ASK", "신규 모의거래를 중지해 secret_phrase")
        self.assertNotIn("secret_phrase", canonical(result))
        self.assertTrue(all("긴급 정지" in reply["answer"] for reply in result))
        self.assertIn("실행하거나", answer(market, "EXECUTOR", "실거래 주문해")["answer"])
        self.assertEqual(before, canonical(market))

    def test_limits_keep_full_references_and_no_markup(self):
        row = self.rows["CHART"]
        for value in ("가", "x"):
            row["evidence"] = ["<x>\n"+value*3600]
            row["opinion_id"] = identity({k:v for k,v in row.items() if k != "opinion_id"})
            text = answer(self.data, "CHART", "판단 근거는?")["answer"]
            self.assertLessEqual(len(text), 1600)
            self.assertLessEqual(len(text.encode()), 4096)
            self.assertTrue(text.endswith("의견 ID " + row["opinion_id"]))
            self.assertTrue(text.isprintable())
            self.assertNotRegex(text, "[<>]")

    def test_bad_input_mixed_round_and_altered_content_are_rejected(self):
        for target, task in (("unknown", "ASK"), ("ALL", "ASK"), ("ORG", "BUY"), (None, "VERIFY")):
            with self.assertRaisesRegex(ValueError, "DESK_REQUEST_INVALID"):
                replies(self.data, target, task, "질문")
        for question in (None, 5, "", " ", "<script>", "가"*81, "줄\n바꿈"):
            with self.assertRaisesRegex(ValueError, "DESK_QUESTION_INVALID"):
                replies(self.data, "ORG", "ASK", question)
        edited = deepcopy(self.data)
        edited["opinions"][0]["summary"] = "edited"
        mixed = deepcopy(self.data)
        mixed["opinions"][-1] = analysis(56)["opinions"][-1]
        changed = deepcopy(self.data)
        changed["frame"]["inputs"]["bars"][-1]["close"] += 1
        for data in (edited, mixed, changed, dict(self.data, source="CSV"),
                     dict(self.data, opinions=self.data["opinions"][:-1])):
            with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
                replies(data, "CHART", "ASK", "근거")
