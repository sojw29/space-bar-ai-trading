"""Local, deterministic scheduler reports over the real meeting and paper engines."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

from agents import analysis_audit as audit
from agents.analysis_desk_store import _active, _analyze
from agents.analysis_paper_session import Personal, attach_check
from agents.analysis_risk_policy import state as risk_state
from agents.analysis_schedule_reports import prepare
from agents.analysis_schedule_timing import DEFAULTS, due
from agents.analysis_team import calculate, first_round
from agents.analysis_team_scene import scene
from agents.analysis_team_session import project_agenda, research, summary
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_team_controls import report


def _now(data):
    return data["market"]["close_ms"] + 30_000


def _append(events, batch, data):
    for kind, payload in batch:
        events.append(dict(seq=len(events)+1, kind=kind, created_ms=_now(data), data=payload))


def _order(events, count, action):
    data = report(candles(count))
    body = dict(action=action, mode="MARKET", submission=2)
    payload = Personal(events).prepare(body, events, data, _now(data))
    _append(events, [(action.upper(), payload)], data)


def _pending():
    events = []
    data = report(candles(55))
    for action in ("convene", "submit"):
        body = dict(action=action, agent="ALL", source="BYBIT", request_id="a"*32,
                    close_ms=data["market"]["close_ms"])
        payload = _analyze(body, data, _active(events))
        if action == "submit":
            attach_check(payload, data, events, _now(data))
            payload["audit_bars"] = data["market"]["bars"]
        _append(events, [(action.upper(), payload)], data)
    _order(events, 55, "paper_buy")
    return events


class ReportTests(unittest.TestCase):
    def setUp(self):
        # Exercise the same actual calculations without subprocess timing.
        workers = patch("agents.analysis_team_session.first_round",
                        new=lambda frozen, compute=calculate, names=None: first_round(frozen, compute, names))
        workers.start()
        self.addCleanup(workers.stop)

    def test_coincident_tasks_publish_one_replayable_round_and_no_orders(self):
        data = report(candles(68))
        close = data["market"]["close_ms"]
        time = datetime.fromtimestamp(close/1000, timezone(timedelta(hours=9)))
        config = dict(DEFAULTS, morning=time.strftime("%H:%M"), evening=time.strftime("%H:%M"))
        events = [dict(seq=1, kind="ASK", created_ms=close-I, data={"question": "owner-private"})]
        original = deepcopy((data, events))
        topics, text, batch = prepare(config, due(config, close), data, events, _now(data))
        self.assertEqual(topics, ["morning", "evening"])
        self.assertEqual((data, events), original)
        for label in ("아침 브리핑", "오늘 마감", "평가 기록 없음", "개인 모의 청산 0건",
                      "15인 검토", time.strftime("KST %m/%d %H:%M")):
            self.assertIn(label, text)
        self.assertNotIn("owner-private", text)
        self.assertEqual([kind for kind, _ in batch], ["RESEARCH", "REVIEW", "FINISH"])
        _append(events, batch, data)
        team = summary(events)
        self.assertEqual(team["seq"], 2)
        self.assertEqual(len(team["opinions"]), 15)
        self.assertEqual(len(team["review"]["votes"]), 15)
        self.assertTrue(team["review"]["paper_only"] and team["review"]["entry_blocked"])
        self.assertFalse(team["review"]["orders_enabled"])
        self.assertEqual(scene(events, team)["phase"], "FINISHED")
        self.assertEqual(Personal(events).book.snapshot(), Personal([]).book.snapshot())
        self.assertEqual(prepare(config, ["morning"], data, events, _now(data))[2], [])

    def test_absolute_move_is_inclusive_in_both_directions(self):
        for close in (100.25, 99.75, 100.24999, 99.75001):
            with self.subTest(close=close):
                bars = candles(65)
                for b, price in zip(bars[-2:], (100., close)):
                    b.update(open=price, high=price, low=price, close=price)
                data = report(bars)
                config = dict(DEFAULTS, movement_bps=25)
                topics, text, batch = prepare(config, ["movement", "positions"], data, [], _now(data))
                if close in (100.25, 99.75):
                    self.assertEqual(topics, ["movement"])
                    self.assertEqual(len(batch), 3)
                    self.assertIn("긴급", text)
                    self.assertIn(f"{close-100:+.3f}%", text)
                else:
                    self.assertEqual((topics, batch), ([], []))
                    self.assertIn("기준", text)
                    self.assertIn("0.249%", text)
                    self.assertIn("보유 없음", text)
                disabled = dict(config, movement_bps=0)
                self.assertEqual(prepare(disabled, ["movement"], data, [], _now(data))[0], [])

    def test_never_replace_open_or_paused_meetings(self):
        data = report(candles(60))
        newer = report(candles(61))
        batch = prepare(DEFAULTS, ["interval"], data, [], _now(data))[2]
        legacy = _pending()[:1]
        events = []
        _append(events, batch[:1], data)
        for current, reason in ((legacy, "7인"), (events, "15인")):
            topics, text, skipped = prepare(DEFAULTS, ["interval"], newer, current, _now(newer))
            self.assertEqual((topics, skipped), (["interval"], []))
            self.assertIn(reason, text)
        pause = research(dict(action="pause", source="BYBIT", close_ms=data["market"]["close_ms"]), None, events)
        _append(events, [("PAUSE", pause)], data)
        _, text, skipped = prepare(DEFAULTS, ["interval"], newer, events, _now(newer))
        self.assertIn("일시정지", text)
        self.assertFalse(skipped)
        self.assertTrue(summary(events)["paused"])

    def test_buy_remainder_must_not_be_cancelled_by_an_automatic_veto(self):
        events = _pending()
        data = report(candles(56))
        data["observations"] = {}
        topics, text, batch = prepare(DEFAULTS, ["interval", "positions"], data, events, _now(data))
        self.assertEqual((topics, batch), (["interval"], []))
        self.assertIn("매수 잔량", text)
        self.assertEqual(Personal(events).book.snapshot()["pending"]["side"], "BUY")

    def test_partial_buy_reports_held_risk_without_touching_the_remainder(self):
        events = _pending()
        bars = candles(57)
        bars[-1]["volume"] = 25.
        data = report(bars)
        fill = Personal(events).prepare(dict(action="paper_sync"), events, data, _now(data))
        _append(events, [("PAPER_SYNC", fill)], data)
        before = Personal(events).book.snapshot()
        self.assertEqual(before["pending"]["status"], "PARTIAL")
        topics, text, batch = prepare(DEFAULTS, ["positions"], data, events, _now(data))
        self.assertEqual((topics, batch), (["positions"], []))
        self.assertIn("매수 잔량", text)
        self.assertIn("노출", text)
        self.assertEqual(Personal(events).book.snapshot(), before)

    def test_position_uses_actual_mark_and_policy_an_expired_mark_is_disclosed(self):
        events = _pending()
        _order(events, 57, "paper_sync")
        data = report(candles(57))
        limits = dict(risk_state(events)["limits"], exposure_bps=500)
        _append(events, [("RISK_SET", dict(limits=limits))], data)
        newer = report(candles(58))
        snapshot = Personal(events).book.snapshot()
        topics, text, batch = prepare(DEFAULTS, ["positions"], newer, events, _now(newer))
        self.assertEqual(topics, ["positions"])
        self.assertEqual(len(batch), 3)
        for expected in ("미정산", "노출 한도 초과", "한도 5.00%", f'{snapshot["unrealized"]:+.2f} USDT'):
            self.assertIn(expected, text)
        self.assertEqual(Personal(events).book.snapshot(), snapshot)
        self.assertEqual(prepare(dict(DEFAULTS, positions=False), ["positions"], newer, events, _now(newer))[0], [])

    def test_queued_sell_survives_veto_and_net_round_trip_enters_daily_report(self):
        events = _pending()
        _order(events, 57, "paper_sync")
        _order(events, 57, "paper_sell")
        data = report(candles(57))
        data["observations"] = {}
        snapshot = Personal(events).book.snapshot()
        _, text, batch = prepare(DEFAULTS, ["positions"], data, events, _now(data))
        self.assertIn("매도 대기", text)
        self.assertNotIn("미정산", text)
        self.assertIn("SHIELD 차단", text)
        self.assertTrue(batch[1][1]["review"]["shield_veto"])
        _append(events, batch, data)
        self.assertEqual(Personal(events).book.snapshot(), snapshot)
        _order(events, 59, "paper_sync")
        trip, = Personal(events).closed
        later = report(candles(60))
        topics, text, _ = prepare(DEFAULTS, ["evening", "positions"], later, events, _now(later))
        self.assertEqual(topics, ["evening"])
        self.assertIn(f'청산 1건 {trip["net"]:+.2f} USDT', text)

    def test_kst_previous_month_and_current_week_use_verified_outcomes(self):
        # Sunday 00:10 KST. The prior price window ends on Saturday 23:55.
        close = int(datetime.fromisoformat("2026-03-01T00:10:00+09:00").timestamp()*1000)
        bars = candles(75)
        for i, b in enumerate(bars):
            b["timestamp_ms"] = close - (75-i)*I
        data, graded, now = (report(bars[:n]) for n in (65, 72, 75))
        events = []
        _append(events, prepare(DEFAULTS, ["interval"], data, events, _now(data))[2], data)
        receipt = audit.prepare(events, graded, _now(graded))
        _append(events, [("AUDIT", receipt)], graded)
        config = dict(DEFAULTS, evening="00:10", weekly="00:10", monthly="00:10")
        topics, text, batch = prepare(config, due(config, close), now, events, _now(now))
        self.assertEqual(topics, ["evening", "weekly", "monthly"])
        self.assertIn("오늘 마감 · 평가 기록 없음", text)
        self.assertIn("이번 주 · 평가 1구간", text)
        self.assertIn("지난달 · 평가 1구간", text)
        self.assertEqual(text.count("방향 적중"), 2)
        self.assertEqual(text.count("7인 제출 0/0 · 15인 분석 1/0 · 검토 1/0"), 2)
        self.assertEqual(text.count("7인 표본 없음 · 15인 1/1표"), 2)
        self.assertEqual(len(batch), 3)
        self.assertLessEqual(len(text), 500)
        receipt["records"][0]["digest"] = "invalid"
        with self.assertRaisesRegex(ValueError, "AUDIT_MISMATCH"):
            prepare(config, due(config, close), now, events, _now(now))

    def test_report_and_agenda_use_only_assessments_saved_before_the_close(self):
        # The window ended on Saturday at 23:55. Its assessment arrives
        # either side of Sunday's 00:10 report, after the month changed.
        close = int(datetime.fromisoformat("2026-03-01T00:10:00+09:00").timestamp()*1000)
        bars = candles(76)
        for i, bar in enumerate(bars):
            bar["timestamp_ms"] = close - (75-i)*I
        initial = report(bars[:65])
        prior = []
        _append(prior, prepare(DEFAULTS, ["interval"], initial, prior, _now(initial))[2], initial)
        for offset in (-1, 0, 1):
            with self.subTest(offset=offset):
                events = prior.copy()
                stamp = close+offset
                source = report(bars[:74 if offset < 0 else 75])
                source["asof"] = datetime.fromtimestamp(stamp/1000, timezone.utc).isoformat()
                source["observations"]["bybit"]["checked"] = source["asof"]
                receipt = audit.prepare(events, source, stamp)
                events.append(dict(seq=4, kind="AUDIT", data=receipt, created_ms=stamp))
                for n, clock in ((75, "00:10"), (76, "00:15")):
                    data = report(bars[:n])
                    config = dict(DEFAULTS, weekly=clock, monthly=clock)
                    topics = due(config, data["market"]["close_ms"])
                    _, text, batch = prepare(config, topics, data, events, _now(data))
                    self.assertIn("기준봉 마감 전", text)
                    self.assertIn("평가 종료·청산 시각", text)
                    _append(events, batch, data)
                    sections = project_agenda(events, summary(events))["agenda"]
                    self.assertEqual([s["purpose"] for s in sections], ["WEEKLY", "MONTHLY"])
                    known = stamp < data["market"]["close_ms"]
                    counts = "1/0" if known else "0/1"
                    detail = f"7인 제출 0/0 · 15인 분석 {counts} · 검토 {counts}"
                    self.assertEqual(text.count(detail), 2)
                    for label, section in zip(("이번 주", "지난달"), sections):
                        score = "평가 1구간" if known else "평가 기록 없음"
                        self.assertIn(f"{label} · {score}", text)
                        self.assertIn(f"평가 {int(known)}구간", section["lines"][1])
                        self.assertIn(detail, " ".join(section["lines"]))
                        self.assertEqual("마지막 평가 #4" in " ".join(section["lines"]), known)

    def test_late_sync_updates_exposure_now_but_closed_profit_only_next_report(self):
        events = _pending()
        _order(events, 57, "paper_sync")
        _order(events, 57, "paper_sell")
        # The sale filled on candle 59, but it was only recorded at 60.
        _order(events, 60, "paper_sync")
        trip, = Personal(events).closed
        self.assertLess(trip["closed_ms"], events[-1]["data"]["close_ms"])
        for n, expected in ((60, "청산 0건"), (61, f'청산 1건 {trip["net"]:+.2f} USDT')):
            data = report(candles(n))
            topics, text, batch = prepare(DEFAULTS, ["evening", "positions"], data, events, _now(data))
            self.assertEqual(topics, ["evening"])
            self.assertIn(expected, text)
            self.assertNotIn("매도 대기", text)
            _append(events, batch, data)

    def test_no_scheduled_action_on_invalid_or_future_market(self):
        data = report(candles(60))
        for invalid in (dict(data, status="DELAYED"), dict(data, source="CSV"),
                        dict(data, orders_enabled=True), dict(data, live_trading_approved=True)):
            with self.assertRaises(ValueError):
                prepare(DEFAULTS, ["interval"], invalid, [], _now(data))
        for stamp in (data["market"]["close_ms"], _now(data)+I):
            with self.assertRaises(ValueError):
                prepare(DEFAULTS, ["interval"], data, [], stamp)
        with self.assertRaises(ValueError):
            prepare(DEFAULTS, ["paper_buy"], data, [], _now(data))
