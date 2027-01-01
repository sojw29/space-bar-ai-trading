"""Synthetic normalized BTC observation windows, independent of the current time."""
from copy import deepcopy
from unittest import TestCase

from agents import analysis_chain as chain
from agents.analysis_chain_delta import difference
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I

if __package__:
    from .test_paper_room_chain import AT, CLOSE, HOUR, receipt
else:
    from test_paper_room_chain import AT, CLOSE, HOUR, receipt


def pair(at_ms, count=2):
    previous = receipt(at_ms-I)
    blocks = deepcopy(previous["blocks"])
    for step in range(1, count+1):
        tip = blocks[0]
        height = tip["height"]+1
        blocks.insert(0, dict(height=height, id=f"{height:064x}", previous=tip["id"],
                              timestamp_ms=at_ms//1000*1000-step*1000, tx_count=200+step,
                              weight=2_000_000, fees_sat=20_000+step, output_sat=8_000_000_000+step))
    return previous, dict(source="MEMPOOL", received_ms=at_ms, blocks=blocks[:chain.COUNT])


class BlockDifference(TestCase):
    def test_adjacent_slots_count_only_new_blocks(self):
        for count in range(1, chain.COUNT+1):
            previous, current = pair(AT, count)
            untouched = deepcopy((previous, current))
            step_sum = count*(count+1)//2
            with self.subTest(count=count):
                self.assertEqual(difference(previous, current), dict(
                    common=6-count, new=count, removed=count, tx_count=200*count+step_sum,
                    fees_sat=20_000*count+step_sum, output_sat=8_000_000_000*count+step_sum,
                    first_height=900_001, last_height=900_000+count))
                self.assertEqual((previous, current), untouched)

    def test_unchanged_tip_has_no_new_range_or_sums(self):
        previous, current = pair(AT, 0)
        self.assertEqual(difference(previous, current),
                         dict(common=6, new=0, removed=0, tx_count=0, fees_sat=0, output_sat=0,
                              first_height=None, last_height=None))

    def test_slot_adjacency_uses_receiver_clock_and_each_original_cutoff(self):
        previous, current = pair(CLOSE, 1)
        previous["received_ms"] = CLOSE-1
        current["blocks"][0]["timestamp_ms"] = previous["blocks"][0]["timestamp_ms"]-1000
        self.assertEqual(difference(previous, current)["new"], 1)
        previous["received_ms"] = CLOSE-I
        current["received_ms"] = CLOSE+I-1
        self.assertEqual(difference(previous, current)["new"], 1)
        for stamp in (CLOSE-I, CLOSE-1, CLOSE+I, CLOSE+I*2):
            with self.subTest(received_ms=stamp), self.assertRaises(ValueError):
                difference(previous, dict(current, received_ms=stamp))
        with self.assertRaises(ValueError):
            difference(current, previous)

    def reject_pair(self, previous, current):
        # Each individual observation is valid. Only the comparison can reject this pair.
        self.assertTrue(chain.valid(previous, CLOSE-I, AT-I))
        self.assertTrue(chain.valid(current, CLOSE, AT))
        with self.assertRaisesRegex(ValueError, "INVALID_BTC_BLOCK_DELTA"):
            difference(previous, current)

    def test_every_shared_field_must_agree_even_with_an_identical_tip(self):
        for count in (0, 2, 5):
            for key in ("timestamp_ms", "weight", "tx_count", "fees_sat", "output_sat"):
                previous, current = pair(AT, count)
                current["blocks"][-1][key] += 1000 if key == "timestamp_ms" else 1
                with self.subTest(key=key, count=count):
                    self.reject_pair(previous, current)
        previous, current = pair(AT, 0)
        current["blocks"][-1]["previous"] = "a"*64
        self.reject_pair(previous, current)

    def test_reorg_rollback_skipped_height_and_unlinked_six_are_rejected(self):
        previous, current = pair(AT, 1)
        current["blocks"][1]["id"] = current["blocks"][0]["previous"] = "a"*64
        self.reject_pair(previous, current)
        previous, current = pair(AT, 0)
        current["blocks"][0]["id"] = "b"*64
        self.reject_pair(previous, current)
        previous, current = pair(AT, 0)
        for block in current["blocks"]:
            block["height"] -= 1
        self.reject_pair(previous, current)
        self.reject_pair(*pair(AT, 7))
        previous, current = pair(AT, 6)
        current["blocks"][-1]["previous"] = "c"*64
        self.reject_pair(previous, current)

    def test_dropped_ids_including_the_old_parent_cannot_be_reused(self):
        for count in (2, 6):
            for key in ("id", "previous"):
                previous, current = pair(AT, count)
                current["blocks"][0]["id"] = previous["blocks"][-1][key]
                with self.subTest(key=key, count=count):
                    self.reject_pair(previous, current)

    def test_malformed_expired_and_future_receipts_fail_closed(self):
        for index in (0, 1):
            for invalid in (None, {}, [], True, dict(received_ms=None), dict(received_ms=AT+0.5)):
                items = list(pair(AT))
                items[index] = invalid
                with self.assertRaises(ValueError):
                    difference(*items)
            for change in ("missing", "future", "expired", "duplicate", "unsafe", "source"):
                items = pair(AT)
                data = items[index]
                blocks = data["blocks"]
                if change == "missing":
                    blocks.pop()
                elif change == "future":
                    blocks[0]["timestamp_ms"] = data["received_ms"]+1000
                elif change == "expired":
                    blocks[0]["timestamp_ms"] = data["received_ms"]-2*HOUR-1000
                elif change == "duplicate":
                    blocks[0]["id"] = blocks[-1]["id"]
                elif change == "unsafe":
                    blocks[0]["output_sat"] = 2**53
                else:
                    data["source"] = "other"
                with self.subTest(index=index, change=change), self.assertRaises(ValueError):
                    difference(*items)
