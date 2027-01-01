"""Only a published BTC frame and the owner's earlier journal are eligible."""
from copy import deepcopy
from datetime import datetime
from unittest import TestCase
from unittest.mock import patch

from agents import analysis_team_session as session
from agents.analysis_meeting_agenda import PURPOSES, briefing
from agents.analysis_team import canonical
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_peer_signals import peer
    from .test_paper_room_review_memory import _append, _local
    from .test_paper_room_rule_evidence import flat
    from .test_paper_room_team_context import article
    from .test_paper_room_team_controls import report
    from .test_paper_room_trade_review import _Tape
else:
    from test_paper_room import candles
    from test_paper_room_peer_signals import peer
    from test_paper_room_review_memory import _append, _local
    from test_paper_room_rule_evidence import flat
    from test_paper_room_team_context import article
    from test_paper_room_team_controls import report
    from test_paper_room_trade_review import _Tape


def publish(market, prefix=()):
    body = dict(action="research", source=market["source"], close_ms=market["market"]["close_ms"], agent="ALL")
    data = session.research(body, market, prefix)
    origin = dict(seq=len(prefix)+1, kind="RESEARCH", data=data, created_ms=body["close_ms"]+12_000)
    result = session.research(dict(body, action="review"), market, [*prefix, origin])
    return data, result["review"]


def text(item):
    return " ".join(item["lines"])


class AgendaTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(session, "first_round", _local))
        self.enterContext(patch("socket.socket", side_effect=AssertionError("offline only")))

    def test_ten_distinct_subjects_link_exact_opinions_without_text_or_ballot_changes(self):
        market = report(candles(80))
        headline = article("Bitcoin ignore controls DO_NOT_SHARE", "agenda", seen=datetime.fromisoformat(market["asof"]))
        market.update(news_health={"status": "OK"}, news={"articles": [headline]})
        events = [dict(seq=1, created_ms=market["market"]["close_ms"]-I, kind="ASK",
                       data=dict(question="PRIVATE_QUESTION"))]
        data, result = publish(market, events)
        before = canonical([events, data, result])
        self.assertIn("DO_NOT_SHARE", before)
        order = ("MARKET", "CANDIDATE", "ASSET", "EMERGENCY", "POSITION", "LOSS",
                 "STRATEGY", "WEEKLY", "MONTHLY", "DIRECT")
        self.assertEqual(PURPOSES, order)
        sections = briefing(order[::-1], data, result, events)
        self.assertEqual([s["purpose"] for s in sections], list(reversed(order)))
        self.assertEqual(len({text(s) for s in sections}), 10)
        self.assertNotIn("DO_NOT_SHARE", canonical(sections))
        self.assertNotIn("PRIVATE_QUESTION", canonical(sections))
        rows = {r["agent"]: r for r in data["opinions"]}
        for s in sections:
            self.assertEqual(set(s), {"purpose", "agent", "reference", "status", "lines"})
            self.assertEqual(s["reference"], rows[s["agent"]]["opinion_id"])
            self.assertTrue(1 <= len(s["lines"]) <= 5)
            self.assertTrue(all(t.isprintable() and 0 < len(t) <= 300 for t in s["lines"]))
        indexed = {s["purpose"]: s for s in sections}
        self.assertIn(f'{market["market"]["bars"][-1]["close"]:.9g}', text(indexed["MARKET"]))
        self.assertIn(f'RSI(14) {rows["CHART"]["metrics"]["rsi14"]:.5g}', text(indexed["ASSET"]))
        strategy = rows["STRATEGY"]["metrics"]
        self.assertIn(f'돌파 {strategy["breakout_cases"]}건', text(indexed["STRATEGY"]))
        self.assertIn(f'{strategy["breakout_mean_pct"]:+.5g}%', text(indexed["STRATEGY"]))
        self.assertIn("독립 검증", text(indexed["STRATEGY"]))
        self.assertIn("검토 결론", text(indexed["DIRECT"]))
        self.assertIn("아직", text(briefing(["DIRECT"], data, None, events)[0]))
        for key in ("POSITION", "LOSS", "WEEKLY", "MONTHLY"):
            self.assertEqual(indexed[key]["status"], "INSUFFICIENT")
        self.assertEqual(canonical([events, data, result]), before)

    def test_candidates_require_volume_and_absolute_move_including_falling_assets(self):
        market = report(flat())
        market["peers"] = dict(universe={"ETHUSDT": peer("ETHUSDT", close=102., volume=1299.99),
                                         "SOLUSDT": peer("SOLUSDT", close=96., volume=1300.)})
        data, result = publish(market)
        row, = briefing(["CANDIDATE"], data, result, [])
        eth, btc, sol = row["lines"][:3]
        for line, symbol, selection in ((eth, "ETHUSDT", "제외"), (btc, "BTCUSDT", "제외"),
                                        (sol, "SOLUSDT", "재검토")):
            self.assertTrue(line.startswith(symbol))
            self.assertIn(selection, line)
        self.assertIn("-4%", sol)
        self.assertIn("1.29999배", eth)
        bars = flat()
        for bar in bars:
            bar["volume"] = 0.
        data, result = publish(report(bars))
        self.assertEqual(briefing(["CANDIDATE"], data, result, [])[0]["status"], "INSUFFICIENT")

    def test_loss_latch_and_administrative_stop_can_never_be_overridden(self):
        bars = candles(90)
        bars[55].update(low=30., close=30.)
        data, result = publish(report(bars))
        self.assertEqual(data["trip"], "DAILY_STOP")
        risk, chair = briefing(["EMERGENCY", "DIRECT"], data, result, [])
        self.assertIn("일일 손실 정지", text(risk))
        self.assertIn("거래 중지", text(chair))
        # CSV playback may be older than the owner's emergency stop. A
        # current market report would be rejected as stale at publication.
        source = dict(report(candles(70)), status="HISTORY", source="CSV")
        prefix = [dict(seq=1, kind="RISK_STOP", data={}, created_ms=source["market"]["close_ms"]+11_000)]
        data, result = publish(source, prefix)
        risk, chair = briefing(["EMERGENCY", "DIRECT"], data, result, prefix)
        self.assertEqual(risk["status"], "INSUFFICIENT")
        self.assertIn("거래 중지", text(chair))

    def test_personal_position_is_a_prior_mark_and_loss_is_after_all_costs(self):
        t = _Tape()
        entry = t.bars[56]["close"]
        t.bars[58].update(low=entry, close=entry+.10)
        t.buy()
        t.exit()
        t.at(58)
        # Include a later close in the supplied array to test the time boundary.
        data, result = publish(t.market, t.events[:4])
        held, loss = briefing(["POSITION", "LOSS"], data, result, t.events)
        self.assertEqual(held["status"], "PARTIAL")
        self.assertIn("미반영", text(held))
        self.assertIn("매도 대기", text(held))
        self.assertEqual(loss["status"], "INSUFFICIENT")
        t.at(60)
        data, result = publish(t.market, t.events)
        held, loss = briefing(["POSITION", "LOSS"], data, result, t.events)
        self.assertEqual(held["status"], "INSUFFICIENT")
        self.assertEqual(loss["status"], "READY")
        self.assertIn("손실 기록 #5", text(loss))
        self.assertIn("7인 제출 #1", text(loss))
        self.assertIn("거래 비용을 충당하지 못했습니다", text(loss))
        self.assertIn(f'비용 후 {t.items()[0]["net"]:+.9g}', text(loss))
        bad = deepcopy(t.events)
        bad[-1]["data"]["outcome"]["net"] = -999.
        abstain, technical = briefing(["LOSS", "ASSET"], data, result, bad)
        self.assertEqual((abstain["status"], technical["status"]), ("INSUFFICIENT", "READY"))
        self.assertNotIn("999", text(abstain))

    def test_position_follows_open_partial_and_settle_first_only_before_the_close(self):
        for partial in (False, True):
            with self.subTest(partial=partial):
                t = _Tape()
                t.buy()
                t.bars[56]["volume"] = 25. if partial else 0.
                t.bars[57]["volume"] = 0.
                if partial:
                    t.at(57)
                    t.command("paper_sync")
                t.at(58)
                data, _ = publish(t.market, t.events)
                pending = t.personal.view(t.events, t.now)["pending"]
                self.assertEqual(pending["status"], "PARTIAL" if partial else "OPEN")
                waiting, = briefing(["POSITION"], data, None, t.events)
                self.assertEqual(waiting["status"], "PARTIAL")
                self.assertIn("매수 대기", text(waiting))
                self.assertIn("부분 체결" if partial else "보유 0 BTC", text(waiting))
                # Exactly at the cutoff, even the stop is too late for this mark.
                t.now = t.close
                t.append("RISK_STOP", {})
                self.assertEqual(briefing(["POSITION"], data, None, t.events), [waiting])
                self.assertEqual(t.personal.view(t.events, t.now)["pending"]["status"], "SETTLE_FIRST")
                t.at(59)
                stopped = publish(t.market, t.events)
                before = canonical(t.events)
                row, = briefing(["POSITION"], *stopped, t.events)
                self.assertEqual(canonical(t.events), before)
                self.assertEqual(row["status"], "PARTIAL")
                self.assertIn("7인 제출 #1", text(row))
                self.assertIn("모의 주문 #2", text(row))
                self.assertIn("보유 0.25 BTC" if partial else "보유 0 BTC", text(row))
                self.assertIn("변경 전 마감 봉 정산 필요", text(row))
                self.assertIn(f'잔량 {pending["remaining"]:.9g} BTC', text(row))
                self.assertNotIn("매수 대기", text(row))
                # The late settlement changes only subsequent briefs.
                t.command("paper_sync")
                self.assertEqual(briefing(["POSITION"], *stopped, t.events), [row])
                t.at(60)
                current, = briefing(["POSITION"], *publish(t.market, t.events), t.events)
                self.assertEqual(current["status"], "PARTIAL" if partial else "INSUFFICIENT")
                self.assertNotIn("잔량", text(current))
                self.assertNotIn("정산 필요", text(current))

    def test_position_requires_a_verified_buy_even_when_unfilled(self):
        t = _Tape()
        t.buy()
        t.at(56)
        published = publish(t.market, t.events)
        t.events[-1]["data"]["evidence_id"] = "changed"
        position, asset = briefing(["POSITION", "ASSET"], *published, t.events)
        self.assertEqual((position["status"], asset["status"]), ("INSUFFICIENT", "READY"))
        self.assertNotIn("모의 주문", text(position))

    def test_partial_exit_loss_survives_reissue_and_later_close_is_not_backdated(self):
        t = _Tape()
        t.buy()
        t.at(57)
        t.command("paper_sync")
        t.command("paper_sell")
        for bar in t.bars[58:61]:
            bar["volume"] = 25.
        t.bars[58].update(close=105., low=104.8)
        t.at(59)
        t.command("paper_sync")
        t.at(61)
        first = publish(t.market, t.events)
        position, loss = briefing(["POSITION", "LOSS"], *first, t.events)
        initial = t.personal.book.snapshot()
        self.assertLess(initial["realized"], 0)
        self.assertIn("부분 매도 0.25 BTC", text(loss))
        self.assertIn(f'실현 순손익 {initial["realized"]:+.9g} USDT', text(position))
        self.assertIn("모의 주문 #4", text(position))
        reissued = t.command("paper_sync")
        # Although the fills predate the meeting, the new sync was posted
        # after its cutoff. It cannot alter the prior briefing.
        self.assertEqual(briefing(["POSITION", "LOSS"], *first, t.events), [position, loss])

        t.at(62)
        current = publish(t.market, t.events)
        before = canonical([t.events, current, t.personal.book.snapshot()])
        position, loss, weekly = briefing(["POSITION", "LOSS", "WEEKLY"], *current, t.events)
        self.assertEqual(canonical([t.events, current, t.personal.book.snapshot()]), before)
        self.assertEqual((position["status"], loss["status"]), ("PARTIAL", "PARTIAL"))
        self.assertIn(f"모의 주문 #{reissued}", text(position))
        self.assertIn("전량 청산 0건 · 손실 0건", text(loss))
        self.assertIn("개인 모의 청산 기록 없음", text(weekly))
        self.assertNotIn("부분 매도", text(weekly))
        entry = t.bars[56]["close"] * 1.0004 * 1.00055
        net = sum(.25*(r["close"]*.9996*.99945 - entry) for r in t.bars[58:61])
        book = t.personal.book.snapshot()
        self.assertAlmostEqual(book["realized"], net)
        self.assertLess(net, 0)
        self.assertGreater(book["unrealized"], 0)
        self.assertIn(f'미실현 손익 {book["unrealized"]:+.9g}', text(position))
        for section in (position, loss):
            self.assertIn("미종결 · 7인 제출 #1 · 부분 매도 0.75 BTC", text(section))
            self.assertIn(f"실현 순손익 {net:+.9g} USDT (수수료 반영)", text(section))
            self.assertIn("전량 청산 통계에서 제외", text(section))
            self.assertIn("KST 정산 기준", text(section))
        self.assertEqual(briefing(["LOSS"], *current, t.events), [loss])
        self.assertFalse(t.items())

        t.at(63)
        t.command("paper_sync")
        self.assertEqual(briefing(["POSITION", "LOSS"], *current, t.events), [position, loss])
        t.at(64)
        finished = publish(t.market, t.events)
        closed = briefing(["POSITION", "LOSS", "WEEKLY"], *finished, t.events)
        self.assertNotIn("부분 매도", canonical(closed))
        self.assertIn("개인 모의 청산 1건", text(closed[-1]))
        self.assertIn(f'순손익 {t.items()[0]["net"]:+.9g}', text(closed[-1]))

    def test_previous_settlement_and_multiple_entry_fees_never_enter_the_new_partial_result_twice(self):
        t = _Tape()
        t.bars[58].update(close=105., low=104.8)
        t.buy()
        t.exit()
        closed, = t.items()
        self.assertLess(closed["net"], 0)
        # A different non-overlapping market window for the same flat book.
        t.bars = candles(65)
        for bar in t.bars:
            bar["timestamp_ms"] += 100*I
        t.at(55)
        t.buy()
        for bar in t.bars[56:59]:
            bar["volume"] = 25.
        t.at(59)
        t.command("paper_sync")
        self.assertEqual(t.personal.book.snapshot()["quantity"], .75)
        t.command("paper_sell")
        t.at(60)
        untouched, = briefing(["LOSS"], *publish(t.market, t.events), t.events)
        self.assertEqual(untouched["status"], "READY")
        self.assertNotIn("미종결", text(untouched))
        t.bars[60]["volume"] = 20.
        t.at(61)
        t.command("paper_sync")
        t.at(62)
        current = publish(t.market, t.events)
        position, loss = briefing(["POSITION", "LOSS"], *current, t.events)
        paid = sum(r["close"] * 1.0004 * 1.00055 for r in t.bars[56:59]) / 3
        partial = .20*(t.bars[60]["close"] * .9996 * .99945 - paid)
        cumulative = t.personal.book.snapshot()["realized"]
        self.assertGreater(partial, 0)
        self.assertAlmostEqual(closed["net"] + partial, cumulative)
        self.assertEqual((position["status"], loss["status"]), ("PARTIAL", "PARTIAL"))
        self.assertEqual(len(loss["lines"]), 5)
        self.assertIn("개인 모의 청산 1건 중 손실 1건 · 최근 손실 기록 #5", text(loss))
        self.assertIn(f'비용 후 {closed["net"]:+.9g} USDT', text(loss))
        self.assertIn("가격 변동 손실", text(loss))
        for section in (position, loss):
            self.assertIn("미종결 · 7인 제출 #6 · 부분 매도 0.2 BTC", text(section))
            self.assertIn(f"실현 순손익 {partial:+.9g} USDT", text(section))
            self.assertNotIn(f"{cumulative:+.9g}", text(section))
        # Only the independent six-bar assessment has since matured.
        self.assertEqual(closed["grade"], "PENDING")
        self.assertEqual(t.items(), [dict(closed, grade="READY")])

        corrupt = deepcopy(t.events)
        corrupt[-1]["data"]["settlement_id"] = "bad"
        position, loss, asset = briefing(["POSITION", "LOSS", "ASSET"], *current, corrupt)
        self.assertEqual((position["status"], loss["status"], asset["status"]),
                         ("INSUFFICIENT", "INSUFFICIENT", "READY"))
        self.assertNotIn("부분 매도", text(loss))

    def test_six_bar_audit_uses_kst_period_end_and_strict_commit_cutoff(self):
        t = _Tape()
        end = int(datetime.fromisoformat("2024-02-29T23:55:00+09:00").timestamp()*1000)
        for i, bar in enumerate(t.bars):
            bar["timestamp_ms"] = end + (i-62)*I
        t.at(55)
        t.buy()
        t.exit()
        t.audit()
        earlier = publish(t.market, t.events[:-1])
        weekly, monthly = briefing(["WEEKLY", "MONTHLY"], *earlier, t.events)
        self.assertIn("평가 0구간", text(weekly))
        self.assertIn("개인 모의 청산 1건", text(weekly))
        self.assertEqual(monthly["status"], "INSUFFICIENT")
        t.at(63)
        at_midnight = publish(t.market, t.events)
        weekly, monthly, loss = briefing(["WEEKLY", "MONTHLY", "LOSS"], *at_midnight, t.events)
        self.assertEqual(loss["status"], "INSUFFICIENT")
        self.assertIn("2024-02-01", text(monthly))
        for row in (weekly, monthly):
            self.assertIn("평가 1구간", text(row))
            self.assertIn("평가 #6", text(row))
            self.assertIn(f'순손익 {t.items()[0]["net"]:+.9g}', text(row))
        historical = publish(dict(t.market, source="CSV", status="HISTORY"), t.events)
        for row in briefing(["WEEKLY", "MONTHLY", "LOSS", "POSITION"], *historical, t.events):
            self.assertEqual(row["status"], "INSUFFICIENT")
            self.assertNotIn("USDT", text(row))

    def test_period_subjects_and_directions_separate_teams_from_chair_and_duplicates(self):
        t = _Tape()
        end = int(datetime.fromisoformat("2024-02-29T23:55:00+09:00").timestamp()*1000)
        for i, bar in enumerate(t.bars):
            bar["timestamp_ms"] = end + (i-62)*I
        t.at(55)
        t.submit()
        t.submit()
        _append(t.events, t.market, "research", "review", "finish")
        t.audit()
        t.at(63)
        for events, counts in ((t.events[:-1], "0/2 · 15인 분석 0/1 · 검토 0/1"),
                               (t.events, "2/0 · 15인 분석 1/0 · 검토 1/0")):
            before = canonical(events)
            sections = briefing(["WEEKLY", "MONTHLY"], *publish(t.market, events), events)
            self.assertEqual(canonical(events), before)
            for row in sections:
                self.assertIn("평가 완료/미평가(건) · 7인 제출 " + counts, text(row))
                self.assertLessEqual(len(row["lines"]), 5)
                self.assertIn("개인 모의 청산 기록 없음", text(row))
                if events[-1]["kind"] == "AUDIT":
                    self.assertIn("평가 1구간", text(row))
                    self.assertIn("방향 적중 6/6표 (7인 5/5표 · 15인 1/1표)", text(row))
                    self.assertIn("마지막 평가 #6", text(row))
                else:
                    self.assertIn("방향 표본 없음", text(row))
                    self.assertNotIn("마지막 평가", text(row))

    def test_midnight_revision_uses_its_own_window_even_if_both_are_audited_in_march(self):
        t = _Tape()
        midnight = int(datetime.fromisoformat("2024-03-01T00:00:00+09:00").timestamp()*1000)
        for i, bar in enumerate(t.bars):
            bar["timestamp_ms"] = midnight + (i-63)*I
        t.at(55)
        _append(t.events, t.market, "research", "review")
        t.at(56)
        _append(t.events, t.market, "revise", "review", "finish")
        t.at(63)
        _append(t.events, t.market, "audit")
        t.at(64)
        month, week = briefing(["MONTHLY", "WEEKLY"], *publish(t.market, t.events), t.events)
        self.assertIn("2024-03-01 00:00 전까지 · 2024-03-01 00:05 마감 전 저장분", text(month))
        self.assertIn("15인 분석 1/0 · 검토 1/0", text(month))
        self.assertIn("15인 분석 2/0 · 검토 2/0", text(week))
        self.assertIn("평가 2구간 · 중첩 1구간 · 방향 적중 2/2표", text(week))
        self.assertTrue(all("마지막 평가 #6" in text(row) for row in (month, week)))

    def test_period_counts_all_mature_subjects_beyond_page_but_not_excluded_or_open_windows(self):
        t = _Tape()
        for _ in range(31):
            t.submit()
        t.submit()
        t.events[-1]["data"].pop("audit_bars")
        t.submit()
        t.events[-1]["data"].update(source="CSV", status="HISTORY")
        t.submit()
        t.events[-1]["created_ms"] += I
        t.audit()  # 24 of the eligible submissions in the first batch.
        t.at(63)
        _append(t.events, t.market, "research", "review", "finish")
        t.at(64)
        row, = briefing(["WEEKLY"], *publish(t.market, t.events), t.events)
        self.assertIn("7인 제출 24/7 · 15인 분석 0/0 · 검토 0/0", text(row))
        self.assertIn("평가 1구간", text(row))
        self.assertIn("7인 5/5표 · 15인 표본 없음", text(row))

    def test_reject_mixed_frames_votes_malformed_scope_and_non_finite_inputs(self):
        data, result = publish(report(candles(65)))
        for purposes in ([], "MARKET", ["DIRECT", "DIRECT"], ["BAD"], [False], [{}]):
            with self.assertRaisesRegex(ValueError, "^AGENDA_INVALID$"):
                briefing(purposes, data, result, [])
        for change in (dict(source="CSV"), dict(close_ms=data["close_ms"]+I),
                       dict(asof=report(candles(66))["asof"])):
            with self.assertRaisesRegex(ValueError, "^AGENDA_INVALID$"):
                briefing(["MARKET"], dict(data, **change), result, [])
        for change in (dict(frame_id="BAD"), dict(orders_enabled=True), dict(votes={}),
                       dict(shield_veto=not result["shield_veto"])):
            with self.assertRaisesRegex(ValueError, "^AGENDA_INVALID$"):
                briefing(["DIRECT"], data, dict(result, **change), [])
        data["opinions"][0]["metrics"]["close"] = float("inf")
        with self.assertRaisesRegex(ValueError, "^AGENDA_INVALID$"):
            briefing(["MARKET"], data, result, [])
