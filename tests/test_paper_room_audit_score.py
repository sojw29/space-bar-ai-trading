"""Private forward-window attribution over local BTCUSDT fixtures only."""
from copy import deepcopy
from datetime import datetime, timezone
from unittest import TestCase

from agents.analysis_audit_score import parse, prior_bars, score, score_parsed, target
from agents.analysis_desk_evidence import NAMES, run
from agents.analysis_risk_policy import state as risk_state
from agents.analysis_team import Agent, calculate, canonical, first_round, frame, identity
from agents.analysis_team_review import review
from agents.analysis_team_roles import ROLES
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room import candles
    from .test_paper_room_rule_evidence import flat
    from .test_paper_room_team_controls import report
else:
    from test_paper_room import candles
    from test_paper_room_rule_evidence import flat
    from test_paper_room_team_controls import report


def clock(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


def fixture(bars, *, source="BYBIT", compute=calculate):
    market = report(bars)
    if source == "CSV":
        market.update(status="HISTORY", source="CSV")
    frozen = frame(market)
    opinions = first_round(frozen, compute)
    common = dict(agent="ALL", source=source, close_ms=frozen["close_ms"], asof=market["asof"])
    team = dict(common, frame=frozen, opinions=opinions)
    sub = dict(common, symbol="BTCUSDT", status=frozen["status"], rows=run(market["market"], "ALL"))
    if source == "BYBIT":
        sub["audit_bars"] = bars[-55:]
    chair = dict(common, initial_seq=2, review=review(opinions))
    return {seq:dict(seq=seq, kind=kind, created_ms=frozen["asof_ms"]+seq, data=data)
            for seq, (kind, data) in enumerate((("SUBMIT", sub), ("RESEARCH", team), ("REVIEW", chair)), 1)}


def rows(receipt):
    return {row["agent"]: row for row in receipt["rows"]}


class AuditScoreTests(TestCase):
    def setUp(self):
        self.events = fixture(candles())
        self.close = self.events[1]["data"]["close_ms"]
        self.future = candles(62)[56:]
        self.now = clock(self.close + 7*I)

    def denied(self, event, category="INVALID"):
        self.assertEqual(target(event, self.events)["status"], category)
        with self.assertRaisesRegex(ValueError, "AUDIT_TARGET_INVALID"):
            prior_bars(event, self.events)
        with self.assertRaisesRegex(ValueError, "AUDIT_TARGET_INVALID"):
            score(event, self.events, self.future, now=self.now)

    def test_complete_rosters_abstentions_and_chair_opportunity_only(self):
        before = canonical(self.events)
        legacy, team, chair = [score(e, self.events, self.future, now=self.now) for e in self.events.values()]
        self.assertEqual(before, canonical(self.events))
        self.assertEqual(tuple(rows(legacy)), NAMES)
        self.assertEqual(tuple(rows(team)), tuple(ROLES))
        self.assertEqual(chair["rows"], [])
        self.assertEqual(chair["prior_seq"], 2)
        self.assertEqual(chair["decision"], self.events[3]["data"]["review"]["decision"])
        self.assertEqual(legacy["decision"], "LONG")
        self.assertEqual(team["decision"], "OPINIONS")
        self.assertEqual(rows(legacy)["QUANT"]["status"], "ABSTAIN")
        self.assertEqual(rows(team)["QUANT"]["status"], "PARTIAL")
        self.assertEqual(rows(team)["WHALE"]["status"], "INSUFFICIENT")
        self.assertIsNone(rows(legacy)["APEX"]["hit"])
        self.assertTrue(rows(team)["CHART"]["hit"])
        for record in (legacy, team, chair):
            self.assertEqual(record["status"], "SCORED")
            self.assertEqual(record["regime"], "UP")
            self.assertEqual(record["reference_price"], candles()[-1]["close"])
            self.assertEqual((record["start_ms"], record["end_ms"]), (self.close+I, self.close+7*I))
            self.assertEqual(record["open"], self.future[0]["open"])
            self.assertEqual(record["close"], self.future[-1]["close"])
            self.assertAlmostEqual(record["change_pct"], 100*(record["close"]/record["open"]-1))
            for row in record["rows"]:
                self.assertEqual(set(row), {"agent", "status", "direction", "hit", "reference", "previous", "previous_hit"})
                self.assertEqual(row["hit"] is None, row["direction"] == "WAIT")
                self.assertIsNone(row["previous_hit"])
                self.assertRegex(row["reference"], r"^[a-f0-9]{64}$")
        self.assertEqual(rows(legacy)["ATLAS"]["reference"], identity(self.events[1]["data"]["rows"]["ATLAS"]))
        self.assertEqual(rows(team)["ATLAS"]["reference"], self.events[2]["data"]["opinions"][0]["opinion_id"])

    def test_publication_boundaries_archive_missing_provenance_and_no_repricing(self):
        for event in self.events.values():
            checked = target(event, self.events)
            self.assertEqual(set(checked), {"seq", "kind", "source", "close_ms", "published_ms",
                                            "start_ms", "end_ms", "decision", "status"})
            self.assertEqual(checked["status"], "ELIGIBLE")
            self.assertEqual(target(dict(event, created_ms=self.close+I-1), self.events)["status"], "ELIGIBLE")
            self.denied(dict(event, created_ms=self.close+I), "LATE")
            self.denied(dict(event, created_ms=self.close))
        archive = fixture(candles(), source="CSV")
        for event in archive.values():
            self.assertEqual(target(event, archive)["status"], "ARCHIVE")
        old = deepcopy(self.events[1])
        del old["data"]["audit_bars"]
        self.denied(old, "UNPINNED")
        large = fixture(candles(90))
        self.assertEqual(len(prior_bars(large[1], large)), 55)
        self.assertEqual(len(prior_bars(large[2], large)), 90)
        prior_bars(large[3], large)[-1]["close"] += 1
        self.assertEqual(target(large[2], large)["status"], "ELIGIBLE")

    def test_request_local_parse_matches_full_revalidation_and_refuses_ineligible_data(self):
        for event in self.events.values():
            parsed = parse(event, self.events)
            self.assertEqual(parsed[0], target(event, self.events))
            self.assertEqual(parsed[1], prior_bars(event, self.events))
            self.assertEqual(score_parsed(parsed, self.future, now=self.now),
                             score(event, self.events, self.future, now=self.now))
        for event in (None, dict(self.events[2], created_ms=self.close+I)):
            with self.assertRaisesRegex(ValueError, "AUDIT_TARGET_INVALID"):
                score_parsed(parse(event, self.events), self.future, now=self.now)

    def test_missing_observer_does_not_hide_admin_stop_or_inherit_a_future_policy(self):
        stop = dict(seq=1, created_ms=self.close-I, kind="RISK_STOP", data={})
        policy = risk_state([stop])
        market = report(candles())
        del market["observations"]
        frozen = frame(market, policy=policy)
        self.assertNotIn("risk", frozen["inputs"])
        opinions = first_round(frozen, calculate)
        initial = deepcopy(self.events[2])
        initial["data"].update(frame=frozen, opinions=opinions, policy_version=1)
        original = review(opinions)
        self.assertEqual(original["decision"], "INSUFFICIENT")
        final = deepcopy(self.events[3])
        final["data"]["review"] = dict(original, decision="HALTED", shield_veto=True)
        resume = dict(seq=4, created_ms=self.close+I, kind="RISK_RESUME", data={})
        timeline = {1:stop, 2:initial, 3:final, 4:resume}
        result = score(final, timeline, self.future, now=self.now)
        self.assertEqual((result["decision"], result["rows"]), ("HALTED", []))
        self.assertEqual(target(final, {2:initial, 3:final})["status"], "INVALID")
        final["data"]["review"] = original
        self.assertEqual(target(final, timeline)["status"], "INVALID")

    def test_future_is_exactly_six_complete_contiguous_bars_after_one_skipped_bar(self):
        changed = deepcopy(self.future)
        changed[1]["timestamp_ms"] += I
        for future, now in ((self.future, clock(self.close+7*I-1)), (self.future, self.now.replace(tzinfo=None)),
                            (self.future, None), (self.future[:-1], self.now), (changed, self.now),
                            (candles(61)[55:], self.now), (candles(63)[56:], clock(self.close+8*I))):
            with self.assertRaisesRegex(ValueError, "AUDIT_WINDOW_INVALID"):
                score(self.events[2], self.events, future, now=now)
        future = [dict(bar, open=100., close=100., low=100., high=100.) for bar in self.future]
        result = score(self.events[1], self.events, future, now=self.now)
        self.assertEqual(result["change_pct"], 0.)
        self.assertFalse(rows(result)["COMMANDER"]["hit"])
        self.assertIsNone(rows(result)["APEX"]["hit"])

    def test_failed_role_is_retained_and_range_uses_signal_time_only(self):
        def fault(obs):
            if obs["agent"] == "CHART":
                raise ValueError("temporary")
            return calculate(obs)
        events = fixture(flat(), compute=fault)
        result = score(events[2], events, self.future, now=self.now)
        self.assertEqual(result["regime"], "RANGE")
        self.assertEqual(len(result["rows"]), 15)
        self.assertEqual(rows(result)["CHART"]["status"], "ERROR")
        self.assertIsNone(rows(result)["CHART"]["hit"])
        self.assertEqual(score(events[3], events, self.future, now=self.now)["rows"], [])

    def test_revision_compares_both_directions_on_new_window_only(self):
        bars = candles(80)
        for index, row in enumerate(bars[55:]):
            p = 106 - index*.4
            row.update(open=p+.1, high=p+.2, low=p-.2, close=p)
        event = fixture(bars)[2]
        data = event["data"]
        event.update(seq=4, kind="REVISE")
        old = {o["agent"]:o for o in self.events[2]["data"]["opinions"]}
        data.update(previous_seq=2, revisions=[
            dict(agent=o["agent"], **Agent(o["agent"]).revise(old[o["agent"]], o))
            for o in data["opinions"] if o["verifiable"] and old[o["agent"]]["input_ids"] != o["input_ids"]])
        self.events[4] = event
        future = [dict(bar, open=95., low=90., high=95., close=90.) for bar in candles(87)[81:]]
        result = score(event, self.events, future, now=clock(data["close_ms"]+7*I))
        self.assertEqual((result["regime"], result["prior_seq"]), ("DOWN", 2))
        chart = rows(result)["CHART"]
        self.assertEqual((chart["previous"], chart["direction"]), ("LONG", "SHORT"))
        self.assertIs(chart["previous_hit"], False)
        self.assertIs(chart["hit"], True)
        self.assertIsNone(rows(result)["QUANT"]["previous_hit"])
        self.assertTrue(rows(score(self.events[2], self.events, self.future, now=self.now))["CHART"]["hit"])
        data["revisions"][0]["previous"] = "f"*64
        self.denied(event)

    def test_reject_stale_corrupt_unscoped_and_cross_round_events(self):
        for bad in (None, {}, dict(self.events[1], seq=True), dict(self.events[2], created_ms=-1)):
            self.denied(bad)
        for key, invalid in (("symbol", "ETHUSDT"), ("source", "CSV"), ("status", "DELAYED"),
                             ("close_ms", self.close+1), ("asof", "2026-01-01T00:00:00")):
            original = self.events[1]
            self.denied(dict(original, data=dict(original["data"], **{key:invalid})))
        sub = deepcopy(self.events[1])
        sub["data"]["audit_bars"][-1]["volume"] = 1.
        self.denied(sub)
        forged = deepcopy(self.events[2])
        for row in forged["data"]["opinions"]:
            if "bars" in row["input_ids"]:
                row["input_ids"]["bars"] = "1"*64
                row["opinion_id"] = identity({k:v for k,v in row.items() if k != "opinion_id"})
        self.denied(forged)
        for key, value in (("decision", "WAIT"), ("frame_id", "0"*64), ("used_for_book", True)):
            review_event = deepcopy(self.events[3])
            review_event["data"]["review"][key] = value
            self.denied(review_event)
        review_event = deepcopy(self.events[3])
        review_event["data"]["initial_seq"] = 1
        self.denied(review_event)
