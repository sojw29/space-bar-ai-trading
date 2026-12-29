"""Private paper entry evidence available to MEMORY only after the journal commit."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from agents.analysis_desk_evidence import run
from agents.analysis_peer_frame import calculate, first_round, frame
from agents.analysis_risk_policy import state
from agents.analysis_team import Agent, canonical, frame as original_frame, identity
from agents.analysis_team_answers import answer
from agents.analysis_team_review import review
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_team_controls import report
    from .test_paper_room_trade_review import _Tape
else:
    from test_paper_room_team_controls import report
    from test_paper_room_trade_review import _Tape


def _memory(frozen):
    return first_round(frozen, calculate, ["MEMORY"])[0]


def _sync(tape, count):
    tape.at(count)
    return tape.command("paper_sync")


class EntryMemoryTests(TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket", side_effect=AssertionError("offline only")))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("in-process calculators only")))
        self.t = _Tape()

    def snapshot(self, n):
        return frame(report(self.t.bars[:n]), events=self.t.events)

    def entry(self, n, status, event_seq, *, sub=1, count=1):
        t = self.t
        before = canonical(t.events)
        frozen = self.snapshot(n)
        self.assertEqual(canonical(t.events), before)
        rows = [r for r in frozen["inputs"]["memory"] if "entry_order" in r]
        self.assertEqual(len(rows), count)
        row = rows[-1]
        self.assertEqual((row["seq"], row["kind"], row["decision"]), (sub, "SUBMIT", "LONG"))
        buy = next(e for e in t.events if e["kind"] == "PAPER_BUY" and e["data"]["submission"] == sub)
        saved = t.events[event_seq-1]
        history = [r for r in t.personal.book.snapshot()["history"] if r["seq"] == buy["seq"]]
        filled = sum(r["quantity"] for r in history)
        entry = row["entry_order"]
        self.assertEqual({k: v for k, v in entry.items() if k not in ("filled", "remaining", "fees")},
                         dict(seq=buy["seq"], created_ms=buy["created_ms"], mode=buy["data"]["mode"],
                              quantity=buy["data"]["quantity"], status=status,
                              reason=history[0]["reason"] if history else None,
                              at_ms=history[0]["at_ms"] if history else buy["created_ms"],
                              event_seq=event_seq, recorded_ms=saved["created_ms"]))
        self.assertAlmostEqual(entry["filled"], filled)
        self.assertAlmostEqual(entry["remaining"], entry["quantity"]-filled)
        self.assertAlmostEqual(entry["fees"], sum(r["fee"] for r in history))
        self.assertLess(entry["recorded_ms"], min(frozen["close_ms"], frozen["asof_ms"]))
        opinion = _memory(frozen)
        self.assertTrue(opinion["verifiable"])
        self.assertEqual((opinion["direction"], Agent("MEMORY").vote(opinion)), ("WAIT", "WAIT"))
        self.assertEqual(opinion["metrics"]["entry_count"], count)
        self.assertEqual(opinion["metrics"]["entry_last"], dict(entry, submission=sub, signal_ms=row["close_ms"]))
        return entry

    def test_no_entry_baseline_and_strict_boundary_for_cancel_at_close(self):
        t = self.t
        t.submit()
        page = report(t.bars[:56])
        before = original_frame(page, events=t.events)
        self.assertEqual(frame(page, events=t.events), before)
        self.assertNotIn("entry_count", _memory(before)["metrics"])
        t.command("paper_buy", submission=1, mode="MARKET")
        self.assertNotIn("memory", self.snapshot(55)["inputs"])
        self.entry(56, "OPEN", 2)
        pending = self.snapshot(56)
        t.now = page["market"]["close_ms"]
        t.command("paper_cancel")
        self.assertEqual(self.snapshot(56), pending)
        entry = self.entry(57, "CANCELLED", 3)
        self.assertEqual((entry["reason"], entry["fees"], entry["at_ms"]), ("USER_CANCEL", 0, t.now))
        self.assertNotIn("paper_outcomes", _memory(self.snapshot(57))["metrics"])

    def test_delayed_sync_never_backdates_a_fill_or_counts_an_unchanged_mark(self):
        t = self.t
        t.buy()
        _sync(t, 56)
        self.entry(57, "OPEN", 2)
        before = self.snapshot(59)
        _sync(t, 59)
        self.assertEqual(self.snapshot(59), before)
        entry = self.entry(60, "FILLED", 4)
        self.assertEqual(entry["at_ms"], t.bars[57]["timestamp_ms"])
        self.assertGreater(entry["recorded_ms"], entry["at_ms"])
        self.assertAlmostEqual(entry["fees"], entry["quantity"]*t.bars[56]["close"]*1.0004*.00055)
        t.command("paper_sell")
        _sync(t, 61)
        self.assertEqual(self.entry(62, "FILLED", 4), entry)
        metrics = _memory(self.snapshot(62))["metrics"]
        self.assertGreater(metrics["paper_last"]["fees"], entry["fees"])
        self.assertEqual(metrics["paper_last"]["sync_seq"], 6)
        self.assertEqual(metrics["paper_last"]["submission"], metrics["entry_last"]["submission"])

    def test_partial_fill_then_user_cancel_and_later_sale_do_not_erase_entry(self):
        t = self.t
        t.buy()
        t.bars[56]["volume"] = 25.
        _sync(t, 57)
        partial = self.entry(58, "PARTIAL", 3)
        self.assertEqual((partial["filled"], partial["reason"]), (.25, "MARKET"))
        t.command("paper_cancel")
        cancelled = self.entry(58, "CANCELLED", 4)
        self.assertEqual(cancelled["reason"], "USER_CANCEL")
        for key in ("filled", "remaining", "fees"):
            self.assertEqual(partial[key], cancelled[key])
        t.command("paper_sell")
        _sync(t, 59)
        self.assertEqual(self.entry(60, "CANCELLED", 4), cancelled)
        self.assertEqual(_memory(self.snapshot(60))["metrics"]["paper_outcomes"], 1)

    def test_risk_halt_pending_settlement_and_cancellation_are_separate_events(self):
        t = self.t
        t.buy()
        t.bars[56]["volume"] = 25.
        t.at(57)
        t.append("RISK_STOP", {})
        halt = t.now
        waiting = self.entry(58, "SETTLE_FIRST", 3)
        self.assertEqual((waiting["reason"], waiting["filled"], waiting["fees"]), (None, 0, 0))
        self.assertEqual(waiting["at_ms"], waiting["created_ms"])
        _sync(t, 59)
        self.assertEqual(_memory(self.snapshot(59))["metrics"]["entry_last"]["status"], "SETTLE_FIRST")
        cancelled = self.entry(60, "CANCELLED", 4)
        self.assertEqual((cancelled["reason"], cancelled["filled"], cancelled["at_ms"]),
                         ("ADMIN_STOP", .25, halt))
        self.assertEqual(cancelled["recorded_ms"], t.now)
        self.assertNotIn("paper_last", _memory(self.snapshot(60))["metrics"])

    def test_expiry_empty_limit_and_multiple_partial_fills_at_same_deadline(self):
        t = self.t
        t.command("paper_buy", submission=t.submit(), mode="LIMIT")
        _sync(t, 59)
        empty = self.entry(60, "EXPIRED", 3)
        self.assertEqual((empty["mode"], empty["reason"], empty["filled"]), ("LIMIT", "TTL", 0))
        self.assertEqual(empty["remaining"], empty["quantity"])
        self.t = t = _Tape()
        t.buy()
        for bar in t.bars[56:59]:
            bar["volume"] = 25.
        _sync(t, 59)
        expired = self.entry(60, "EXPIRED", 3)
        self.assertEqual((expired["filled"], expired["at_ms"]), (.75, t.close))
        self.assertAlmostEqual(expired["fees"], sum(b["close"]*.25*1.0004*.00055 for b in t.bars[56:59]))

    def test_rejection_after_repricing_is_not_a_fill(self):
        t = self.t
        t.append("RISK_SET", dict(limits=dict(state([])["limits"], exposure_bps=1001)))
        t.buy()
        _sync(t, 57)
        rejected = self.entry(58, "REJECTED", 4, sub=2)
        self.assertEqual((rejected["reason"], rejected["filled"], rejected["fees"]), ("EXPOSURE_REJECTED", 0, 0))

    def test_multiple_submissions_only_their_actual_buy_and_latest_are_linked(self):
        t = self.t
        t.submit()
        t.buy()
        t.command("paper_cancel")
        t.submit()
        self.entry(56, "CANCELLED", 4, sub=2)
        t.bars = [dict(bar, timestamp_ms=bar["timestamp_ms"]+65*I) for bar in t.bars]
        t.at(55)
        t.buy()
        t.append("RISK_STOP", {})
        self.entry(56, "CANCELLED", 8, sub=6, count=2)
        memory = self.snapshot(56)["inputs"]["memory"]
        self.assertEqual([r["seq"] for r in memory if "entry_order" in r], [2, 6])

    def test_removed_submission_cannot_leave_an_orphan_order_in_the_memory_tail(self):
        t = self.t
        t.buy()
        t.command("paper_cancel")
        for _ in range(99):
            t.submit()
        retained = self.snapshot(56)
        self.assertEqual(len(retained["inputs"]["memory"]), 100)
        self.assertEqual(_memory(retained)["metrics"]["entry_last"]["submission"], 1)
        t.submit()
        removed = self.snapshot(56)
        self.assertEqual(len(removed["inputs"]["memory"]), 100)
        self.assertEqual(removed, original_frame(report(t.bars[:56]), events=t.events))
        self.assertNotIn("entry_count", _memory(removed)["metrics"])

    def test_actual_fill_change_updates_reference_even_when_status_stays_partial(self):
        t = self.t
        t.buy()
        for bar in t.bars[56:58]:
            bar["volume"] = 25.
        _sync(t, 57)
        first = self.entry(58, "PARTIAL", 3)
        _sync(t, 58)
        second = self.entry(59, "PARTIAL", 4)
        self.assertEqual((first["filled"], second["filled"]), (.25, .5))
        self.assertGreater(second["fees"], first["fees"])
        self.assertEqual(second["at_ms"], first["at_ms"]+I)

    def test_three_leg_full_fill_is_not_rejected_for_binary_roundoff(self):
        t = self.t
        t.buy()
        t.bars[56]["volume"] = 1.
        t.bars[57]["volume"] = 4.
        _sync(t, 59)
        # The final residual is computed by sequential subtraction. Summing
        # the three independently recorded lots can differ by one float step.
        history = t.personal.book.snapshot()["history"]
        self.assertEqual([h["status"] for h in history], ["FILLED", "PARTIAL", "PARTIAL"])
        entry = self.entry(60, "FILLED", 3)
        self.assertEqual(entry["remaining"], 0)
        self.assertAlmostEqual(entry["filled"], entry["quantity"], places=12)

    def test_active_buy_cannot_already_have_a_completed_sale_in_the_same_receipt(self):
        t = self.t
        t.buy()
        t.exit()
        obs = Agent("MEMORY").observe(self.snapshot(60))
        self.assertIn("outcome", obs["inputs"]["memory"][0])
        for status in ("PARTIAL", "SETTLE_FIRST"):
            with self.subTest(status=status):
                changed = deepcopy(obs)
                entry = changed["inputs"]["memory"][0]["entry_order"]
                entry.update(status=status, filled=.5, remaining=entry["quantity"]-.5)
                if status == "SETTLE_FIRST":
                    entry["recorded_ms"] = t.bars[58]["timestamp_ms"]
                self.assertEqual(calculate(changed)["status"], "ERROR")

    def test_compact_memory_rejects_impossible_clocks_and_borrowed_event_ids(self):
        t = self.t
        t.buy()
        t.exit()
        t.audit()
        obs = Agent("MEMORY").observe(self.snapshot(64))
        row, audit = obs["inputs"]["memory"]
        self.assertEqual(audit["kind"], "AUDIT")
        self.assertIn("entry_last", calculate(obs)["metrics"])
        expiry = row["close_ms"] + 4*I
        closed = row["outcome"]["closed_ms"]
        for label, changes in (
                ("too late to sell", dict(recorded_ms=closed-I)),
                ("buy on sale", dict(at_ms=closed, recorded_ms=closed)),
                ("audit", dict(seq=audit["seq"], event_seq=audit["seq"]+1)),
                ("expired", dict(status="PARTIAL", filled=.5, remaining=row["entry_order"]["quantity"]-.5,
                                 at_ms=expiry, recorded_ms=expiry))):
            with self.subTest(label=label):
                changed = deepcopy(obs)
                evidence = changed["inputs"]["memory"][0]
                if label in ("audit", "expired"):
                    del evidence["outcome"]
                evidence["entry_order"].update(changes)
                self.assertEqual(calculate(changed)["status"], "ERROR")

    def test_research_only_projection_preserves_legacy_agenda_and_other_fourteen_inputs(self):
        t = self.t
        t.buy()
        t.exit()
        t.audit()
        for e in t.events:
            e.update(request_id="PRIVATE_REQUEST", digest="PRIVATE_JOURNAL")
        page = report(t.bars[:63])
        t.events[0]["data"]["question"] = "PRIVATE_QUESTION"
        base = original_frame(page, events=t.events)
        frozen = frame(page, events=t.events)
        self.assertNotIn("PRIVATE", canonical(frozen))
        self.assertNotIn("entry_order", canonical(base))
        restored = deepcopy(frozen)
        del restored["inputs"]["memory"][0]["entry_order"]
        restored["id"] = identity({k: v for k, v in restored.items() if k != "id"})
        self.assertEqual(restored, base)
        self.assertEqual(run(report(t.bars[:55])["market"], "ALL"), t.events[0]["data"]["rows"])
        before = {r["agent"]: r for r in first_round(base, calculate)}
        after = first_round(frozen, calculate)
        self.assertEqual(len(after), 15)
        for result in after:
            name = result["agent"]
            if name == "MEMORY":
                self.assertEqual(result["metrics"]["entry_count"], 1)
                for key in ("paper_last", "audit_last", "reference_seq"):
                    self.assertEqual(result["metrics"][key], before[name]["metrics"][key])
                continue
            self.assertNotIn("memory", Agent(name).observe(frozen)["inputs"])
            for key in ("input_ids", "metrics", "status", "direction"):
                self.assertEqual(result[key], before[name][key], (name, key))
        for status in ("HISTORY", "DELAYED"):
            market = dict(page, status=status, source="CSV" if status == "HISTORY" else "BYBIT")
            self.assertNotIn("entry_order", canonical(frame(market, events=t.events)))

    def test_mislabelled_answer_is_rejected_even_with_an_internally_consistent_opinion(self):
        self.t.buy()
        self.t.command("paper_cancel")
        frozen = self.snapshot(56)
        rows = first_round(frozen, calculate)
        memory = next(r for r in rows if r["agent"] == "MEMORY")
        prompt = "이 회의 이전의 마지막 모의 매수 주문은 어떻게 처리됐어?"
        data = dict(frame=frozen, opinions=rows)
        self.assertIn("사용자 취소", answer(data, "MEMORY", prompt)["answer"])
        memory["metrics"]["entry_last"]["seq"] = 92
        memory["evidence"] = [s.replace("매수 #2", "매수 #92") for s in memory["evidence"]]
        memory["opinion_id"] = identity({k:v for k,v in memory.items() if k != "opinion_id"})
        with self.assertRaisesRegex(ValueError, "RESEARCH_REPLAY_MISMATCH"):
            answer(data, "MEMORY", prompt)

    def test_order_debate_reuses_the_prior_vote_and_never_changes_execution_authority(self):
        t = self.t
        t.buy()
        t.command("paper_cancel")
        prior = original_frame(report(t.bars[:56]), events=t.events)
        before = review(first_round(prior, calculate))
        now = review(first_round(self.snapshot(56), calculate))
        for key in ("votes", "decision", "shield_veto", "entry_blocked", "used_for_book", "orders_enabled"):
            self.assertEqual(now[key], before[key])
        self.assertEqual(len(now["exchanges"]), len(before["exchanges"]) + 2)
        self.assertIn("사용자 취소", now["exchanges"][-1]["text"])

    def test_damaged_past_or_future_private_event_cannot_produce_a_fabricated_order(self):
        t = self.t
        t.buy()
        t.command("paper_cancel")
        page = report(t.bars[:56])
        for index, key, bad in ((1, "submission", True), (1, "source", "CSV"), (1, "symbol", "ETHUSDT"),
                                (1, "evidence_id", "PRIVATE_FORGED"), (2, "order", 1),
                                (2, "deadline_ms", t.now+I)):
            with self.subTest(field=key):
                events = deepcopy(t.events)
                events[index]["data"][key] = bad
                frozen = frame(page, events=events)
                self.assertNotIn("entry_order", canonical(frozen))
                self.assertNotIn("entry_last", _memory(frozen)["metrics"])
        accepted = frame(page, events=t.events[:2])
        future = dict(t.events[2], created_ms=page["market"]["close_ms"], data={"order": "PRIVATE_FORGED"})
        self.assertEqual(frame(page, events=[*t.events[:2], future]), accepted)

    def test_corrupt_compact_order_fails_the_memory_role_without_echoing_input(self):
        t = self.t
        t.buy()
        _sync(t, 57)
        obs = Agent("MEMORY").observe(self.snapshot(58))
        good = obs["inputs"]["memory"][0]["entry_order"]
        self.assertEqual(calculate(dict(obs, asof_ms=good["recorded_ms"]))["status"], "ERROR")
        for patch_data in (dict(seq=True), dict(seq=1), dict(created_ms=good["at_ms"]+1),
                           dict(mode="PRIVATE_PAYLOAD"), dict(status="OPEN"), dict(status="PRIVATE_PAYLOAD"),
                           dict(quantity=0), dict(filled=-1), dict(remaining=1), dict(fees=-1),
                           dict(reason="PRIVATE_PAYLOAD"), dict(at_ms=good["recorded_ms"]+1),
                           dict(event_seq=1), dict(recorded_ms=obs["close_ms"]), dict(extra="PRIVATE_PAYLOAD")):
            with self.subTest(keys=list(patch_data)):
                changed = deepcopy(obs)
                changed["inputs"]["memory"][0]["entry_order"].update(patch_data)
                failed = calculate(changed)
                self.assertEqual((failed["status"], failed["direction"]), ("ERROR", "WAIT"))
                self.assertFalse(failed["metrics"] or failed["evidence"])
                self.assertNotIn("PRIVATE_PAYLOAD", canonical(failed))
