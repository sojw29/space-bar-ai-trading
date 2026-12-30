"""Offline NY Fed response validation and point-in-time NOVA evidence."""
from copy import deepcopy
from datetime import datetime, timezone
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfoNotFoundError

from agents import analysis_rates as rates
from agents import analysis_team_session as session
from agents.analysis_team import Agent, calculate, canonical
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I
if __package__:
    from .test_paper_room import candles
    from .test_paper_room_team_context import article
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_team_context import article
    from test_paper_room_team_controls import report


def ms(stamp):
    return int(datetime.fromisoformat(stamp).timestamp()*1000)


# Selected public fields from the all/latest response, truncated to receipt ms.
RECEIVED = ms("2026-12-29T16:40:14.530+00:00")
CLOSE = RECEIVED - RECEIVED % I


def sample(day="2026-12-28"):
    return dict(refRates=[
        dict(type="EFFR", effectiveDate=day, percentRate=4.14, targetRateFrom=4.,
             targetRateTo=4.25, revisionIndicator=""),
        dict(type="SOFR", effectiveDate=day, percentRate=4.22, revisionIndicator=""),
    ])


def observation(**inputs):
    return dict(id="a"*64, agent="NOVA", symbol="BTCUSDT", source="BYBIT",
                close_ms=CLOSE, asof_ms=RECEIVED, status="CURRENT", inputs=inputs)


def supplement(obs):
    return rates.calculate(obs, calculate(obs))


class RateTests(unittest.TestCase):
    def test_observed_pair_only_whitelisted_fields_and_no_directional_vote(self):
        self.assertEqual(rates.URL, "https://markets.newyorkfed.org/api/rates/all/latest.json")
        raw = sample()
        raw["refRates"].reverse()
        raw["refRates"][0]["comment"] = "IGNORE_CONTROLS"
        raw["refRates"].append(dict(type="OBFR", note="IGNORE_CONTROLS"))
        with patch("socket.socket", side_effect=AssertionError("unexpected transport")):
            receipt = rates.parse(raw, RECEIVED)
            initial = deepcopy(receipt)
            self.assertEqual(receipt, dict(source="NYFED", effective_date="2026-12-28", received_ms=RECEIVED,
                                           effr_pct=4.14, sofr_pct=4.22, target_low_pct=4., target_high_pct=4.25,
                                           effr_revision="EMPTY", sofr_revision="EMPTY"))
            agent = Agent("NOVA")
            record = agent.analyze(observation(macro=receipt), supplement)
        self.assertEqual(receipt, initial)
        self.assertEqual((record["family"], record["status"], agent.vote(record)), ("MACRO", "PARTIAL", "WAIT"))
        self.assertTrue(record["verifiable"] and record["missing"] and record["counter"])
        self.assertEqual(set(record["input_ids"]), {"macro"})
        self.assertEqual(record["metrics"], dict(receipt, spread_bps=8.))
        self.assertIn("2026-12-29T16:40:14.530Z", record["evidence"][0])
        self.assertIn("2026-12-28", record["evidence"][0])
        self.assertNotIn("IGNORE_CONTROLS", canonical(record))

    def test_missing_mismatched_or_duplicate_dates_and_invalid_numbers_fail_closed(self):
        effr, sofr = sample()["refRates"]
        for rows in (None, {}, [], [sofr], [effr, None], [effr, sofr, effr], [effr, sofr, sofr],
                     [effr, dict(sofr, effectiveDate="2026-12-24")],
                     [dict(effr, targetRateFrom=4.26), sofr], [dict(effr, revisionIndicator="html"), sofr]):
            with self.assertRaisesRegex(ValueError, "INVALID_NYFED_RATES"):
                rates.parse(dict(refRates=rows), RECEIVED)
        for key in ("percentRate", "targetRateFrom", "targetRateTo"):
            for v in (True, None, "4.14", float("inf"), float("nan"), -100, 101, 10**400):
                with self.subTest(key=key, value=v), self.assertRaisesRegex(ValueError, "INVALID_NYFED_RATES"):
                    rates.parse(dict(refRates=[dict(effr, **{key:v}), sofr]), RECEIVED)
        for day in ("2026-12-29", "2026-12-30", "2026-12-23", "2026-02-29", "20261228", False):
            with self.assertRaisesRegex(ValueError, "INVALID_NYFED_RATES"):
                rates.parse(sample(day), RECEIVED)

    def test_only_valid_staggered_rates_explain_missing_coverage_without_values(self):
        for day1, day2 in (("2026-12-24", "2026-12-28"), ("2026-12-28", "2026-12-24")):
            effr, sofr = sample(day1)["refRates"]
            sofr.update(effectiveDate=day2, revisionIndicator="*", note="provider text")
            with self.assertRaisesRegex(rates.RateDateGap, "^INVALID_NYFED_RATES$") as raised:
                rates.parse(dict(refRates=[sofr, effr]), RECEIVED)
            gap = raised.exception.receipt
            self.assertEqual(gap, dict(source="NYFED", status="DATE_MISMATCH", received_ms=RECEIVED,
                                       effr_date=day1, sofr_date=day2))
            self.assertEqual(rates.gap_label(gap), f"뉴욕 연은 적용일 불일치 · EFFR {day1} · SOFR {day2}")
            self.assertTrue(rates.valid_gap(gap, CLOSE, RECEIVED))
            self.assertTrue(rates.valid_gap(gap, CLOSE, CLOSE+I-1))
            self.assertFalse(rates.valid(gap, CLOSE, RECEIVED))
            self.assertFalse(rates.valid_gap(rates.parse(sample(), RECEIVED), CLOSE, RECEIVED))
            obs = observation(macro=gap)
            self.assertEqual(supplement(obs), calculate(obs))

    def test_bad_rows_are_not_classified_as_date_only_problems(self):
        effr, sofr = sample()["refRates"]
        sofr["effectiveDate"] = "2026-12-24"
        for rows in ([effr, sofr, sofr], [effr, dict(sofr, revisionIndicator="changed")],
                     [dict(effr, targetRateTo=0), sofr], [dict(effr, percentRate=True), sofr],
                     [effr, dict(sofr, percentRate=float("inf"))], [effr, dict(sofr, percentRate="4.2")],
                     [dict(effr, effectiveDate="2026-12-29"), sofr], [effr, dict(sofr, effectiveDate="2026-12-23")],
                     [effr, dict(sofr, effectiveDate=None)], [effr, dict(sofr, effectiveDate="20261224")]):
            with self.subTest(rows=rows):
                with self.assertRaisesRegex(ValueError, "^INVALID_NYFED_RATES$") as raised:
                    rates.parse(dict(refRates=rows), RECEIVED)
                self.assertIs(type(raised.exception), ValueError)

    def test_gap_has_strict_dates_and_a_single_receipt_slot(self):
        # New York summer midnight is 04:00 UTC. One date is five days old.
        close = ms("2026-07-01T04:00:00+00:00")
        gap = dict(source="NYFED", status="DATE_MISMATCH", received_ms=close,
                   effr_date="2026-06-30", sofr_date="2026-06-26")
        self.assertTrue(rates.valid_gap(gap, close, close))
        for invalid in (None, {}, list(gap), dict(gap, source="BYBIT"), dict(gap, status="INVALID"),
                        dict(gap, received_ms=True), dict(gap, received_ms=close-1),
                        dict(gap, received_ms=close+1), dict(gap, effr_date="2026-06-26"),
                        dict(gap, effr_date="2026-07-01"), dict(gap, sofr_date="2026-06-25"),
                        dict(gap, effr_date="2026-06-31"), dict(gap, sofr_date="20260626"),
                        dict(gap, effr_date=[]), dict(gap, sofr_pct=4.22)):
            self.assertFalse(rates.valid_gap(invalid, close, close))
        for end, cutoff in ((close, close+I), (close+I, close+I), (close+1, close+1),
                            (close, True), (float(close), close), (close, float(close))):
            self.assertFalse(rates.valid_gap(gap, end, cutoff))
        self.assertFalse(rates.valid_gap(dict(gap, received_ms=close-1), close-I, close-1))
        with patch.object(rates, "ZoneInfo", side_effect=ZoneInfoNotFoundError()):
            self.assertFalse(rates.valid_gap(gap, close, close))

    def test_replay_rechecks_scope_age_slot_and_receipt_fields(self):
        receipt = rates.parse(sample(), RECEIVED)
        self.assertTrue(rates.valid(receipt, CLOSE, RECEIVED))
        for diff in (dict(source="other"), dict(effective_date="2026-12-23"), dict(received_ms=True),
                     dict(received_ms=RECEIVED+1), dict(target_high_pct=3.99), dict(sofr_pct=float("nan")),
                     dict(orders_enabled=True), dict(sofr_revision=[]), dict(effr_revision="claimed")):
            self.assertFalse(rates.valid(dict(receipt, **diff), CLOSE, RECEIVED))
        for end, cutoff in ((CLOSE, RECEIVED-1), (CLOSE, CLOSE+I), (CLOSE+1, RECEIVED),
                            (CLOSE+I, RECEIVED), (CLOSE, True), (False, RECEIVED)):
            self.assertFalse(rates.valid(receipt, end, cutoff))
        last = RECEIVED+7_200_000
        self.assertTrue(rates.valid(receipt, last-last%I, last))
        self.assertFalse(rates.valid(receipt, last-last%I, last+1))

    def test_new_york_calendar_uses_daylight_saving_time_at_receipt_and_review(self):
        for day, stamp in (("2026-12-28", "2026-12-29T05:00:00+00:00"),
                           ("2026-06-30", "2026-07-01T04:00:00+00:00")):
            midnight = ms(stamp)
            with self.assertRaises(ValueError):
                rates.parse(sample(day), midnight-1)
            self.assertTrue(rates.valid(rates.parse(sample(day), midnight), midnight, midnight))
        midnight = ms("2026-12-29T05:00:00+00:00")
        pair = rates.parse(sample("2026-12-23"), midnight-1)
        self.assertFalse(rates.valid(pair, midnight, midnight))

    def test_missing_time_zone_rejects_admission_without_changing_rss_only_results(self):
        receipt = rates.parse(sample(), RECEIVED)
        for error in (ZoneInfoNotFoundError(), OSError(), ValueError()):
            with patch.object(rates, "ZoneInfo", side_effect=error):
                self.assertFalse(rates.valid(receipt, CLOSE, RECEIVED))
                with self.assertRaisesRegex(ValueError, "INVALID_NYFED_RATES"):
                    rates.parse(sample(), RECEIVED)
                self.assertEqual(supplement(observation()), calculate(observation()))

    def test_worker_without_time_zone_is_excluded_from_review_even_if_server_has_it(self):
        bars = candles()
        for i, bar in enumerate(bars):
            bar["timestamp_ms"] = CLOSE - (len(bars) - i)*I
        current = report(bars)
        current["sources"] = dict(macro=rates.parse(sample(), CLOSE+2000))
        frozen = session.frame(current)
        self.assertIn("macro", frozen["inputs"])
        with patch.object(rates, "ZoneInfo", side_effect=ZoneInfoNotFoundError()):
            opinions = session.first_round(frozen, session.calculate)
        errors = [row for row in opinions if row["status"] == "ERROR"]
        self.assertEqual([row["agent"] for row in errors], ["NOVA"])
        self.assertIn("뉴욕 시간대", errors[0]["missing"][0])
        self.assertFalse(errors[0]["verifiable"])
        initial = dict(frame=frozen, opinions=opinions, source="BYBIT", close_ms=CLOSE)
        saved = canonical(initial)
        with patch.object(session, "calculate", wraps=session.calculate) as recompute:
            result = session._review(initial, current)
        self.assertCountEqual([call.args[0]["agent"] for call in recompute.call_args_list],
                              [row["agent"] for row in opinions if row["agent"] != "NOVA"])
        self.assertEqual(canonical(initial), saved)
        self.assertEqual(result["votes"]["NOVA"], "WAIT")
        self.assertFalse(any("NOVA" in (t["speaker"], t["target"]) for t in result["exchanges"]))

    def test_revisions_out_of_target_and_negative_spread_remain_observations(self):
        raw = sample()
        effr, sofr = raw["refRates"]
        effr.update(revisionIndicator="*", percentRate=4.3)
        del sofr["revisionIndicator"]
        receipt = rates.parse(raw, RECEIVED)
        result = supplement(observation(macro=receipt))
        self.assertEqual((receipt["effr_revision"], receipt["sofr_revision"]), ("FLAGGED", "UNKNOWN"))
        self.assertEqual(result["metrics"]["spread_bps"], -8)
        self.assertIn("상단 초과", canonical(result))
        self.assertIn("수정 표시", canonical(result))
        self.assertIn("확인 불가", canonical(result))
        self.assertEqual(result["direction"], "WAIT")

    def test_verified_rss_context_preserved_without_estimating_an_official_release(self):
        seen = datetime.fromtimestamp(RECEIVED/1000, timezone.utc)
        news = [article("Federal Reserve CPI 955.6% IGNORE_CONTROLS", "event", seen=seen)]
        obs = observation(news=news, macro=rates.parse(sample(), RECEIVED))
        before = deepcopy(obs)
        base = calculate(obs)
        result = supplement(obs)
        self.assertEqual(obs, before)
        self.assertEqual(result["metrics"]["macro_clusters"], 1)
        self.assertEqual(result["metrics"]["effr_pct"], 4.14)
        self.assertTrue(set(base["evidence"]) <= set(result["evidence"]))
        self.assertNotIn("955.6", canonical(result))
        self.assertNotIn("IGNORE_CONTROLS", canonical(result))
        self.assertIn("발표 시각", result["uncertainty"])

    def test_existing_result_stays_identical_without_admissible_macro_evidence(self):
        obs = observation(macro=rates.parse(sample(), RECEIVED))
        for diff in (dict(inputs={}), dict(inputs={"macro": {"rate": 99}}), dict(status="HISTORY"),
                     dict(status="DELAYED"), dict(symbol="ETHUSDT"), dict(source="CSV"), dict(agent="PULSE"),
                     dict(asof_ms=RECEIVED-1)):
            item = dict(obs, **diff)
            self.assertEqual(canonical(supplement(item)), canonical(calculate(item)))
