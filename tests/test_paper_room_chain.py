"""Synthetic aggregates only. No lookups, addresses or wallet data."""
from unittest import TestCase

from agents import analysis_chain as chain
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I


CLOSE = 1_798_802_400_000
AT = CLOSE + 20_000
HOUR = 3_600_000


def sample(at_ms):
    # The second miner timestamp is later. Check height and linkage instead.
    return [dict(id=f"{900_000-i:064x}", previousblockhash=f"{899_999-i:064x}",
                 stale=False, height=900_000-i, timestamp=at_ms//1000-offset,
                 tx_count=100+i, weight=3_000_000+i,
                 extras=dict(totalFees=100_000+i, totalOutputAmt=10_000_000_000+i,
                             pool=dict(name="discard"), coinbaseSignatureAscii="discard"))
            for i, offset in enumerate((200, 180, 700, 900, 1_000, 1_500, 2_000))]


def receipt(at_ms):
    return chain.parse(sample(at_ms), received_ms=at_ms, close_ms=at_ms//I*I, asof_ms=at_ms)


class PublicBlocks(TestCase):
    def read(self, data):
        return chain.parse(data, received_ms=AT, close_ms=CLOSE, asof_ms=AT)

    def test_links_and_integer_values_only_in_provider_order(self):
        raw = sample(AT)
        data = self.read(raw)
        self.assertEqual(set(data), {"source", "received_ms", "blocks"})
        self.assertEqual(data["source"], "MEMPOOL")
        self.assertNotIn("discard", str(data))
        self.assertEqual([b["height"] for b in data["blocks"]], list(range(900_000, 899_994, -1)))
        self.assertEqual(data["blocks"][0], dict(height=900_000, id=raw[0]["id"], previous=raw[1]["id"],
                                                tx_count=100, weight=3_000_000, fees_sat=100_000,
                                                output_sat=10_000_000_000, timestamp_ms=AT-200_000))
        raw[0]["extras"]["totalFees"] = -1
        self.assertTrue(chain.valid(data, CLOSE, AT))

    def test_incomplete_stale_oversize_or_gapped_response(self):
        good = sample(AT)
        for bad in (None, {}, tuple(good), good[:5], good*3, good[1:3]+good,
                    good[:3]+good[4:], [None]+good[1:]):
            with self.assertRaisesRegex(ValueError, "INVALID_BTC_BLOCKS"):
                self.read(bad)
        for changes in (dict(stale=True), dict(stale=0), dict(height=True), dict(height=0),
                        dict(id=good[0]["id"]), dict(previousblockhash=good[3]["id"]),
                        dict(previousblockhash="a"*64), dict(tx_count=True), dict(tx_count=0),
                        dict(timestamp=AT//1000+1), dict(timestamp=AT), dict(timestamp=1.0), dict(weight=10_000),
                        dict(extras=[]), dict(extras={"totalFees": 1}), dict(weight=4_000_001)):
            bad = sample(AT)
            bad[3].update(changes)
            with self.subTest(fields=list(changes)), self.assertRaises(ValueError):
                self.read(bad)

    def test_untrusted_saved_fields_types_links_and_totals(self):
        for key, value in [("id", "a"*63), ("previous", "0"*64), ("previous", "A"*64),
                           ("previous", sample(AT)[0]["id"]), ("timestamp_ms", AT-1),
                           ("tx_count", 20_001), ("weight", 0), ("output_sat", 2**53-1),
                           ("fees_sat", -1), ("fees_sat", 0.0), ("fees_sat", True),
                           ("output_sat", "1"), ("height", 0), ("label", "discard")]:
            item = receipt(AT)
            item["blocks"][-1][key] = value
            with self.subTest(key=key):
                self.assertFalse(chain.valid(item, CLOSE, AT))
        item = receipt(AT)
        for b in item["blocks"]:
            b["fees_sat"] = 2_000_000_000_000_000
        self.assertFalse(chain.valid(item, CLOSE, AT))

    def test_cutoff_and_freshness_at_the_actual_meeting(self):
        item = receipt(AT)
        self.assertTrue(chain.valid(item, CLOSE, CLOSE+I-1))
        for close, cutoff in [(CLOSE, AT-1), (CLOSE, CLOSE+I), (CLOSE+I, CLOSE+I),
                              (CLOSE+1, AT), (CLOSE, float(AT)), (None, AT)]:
            self.assertFalse(chain.valid(item, close, cutoff))
        for wrong in (dict(source="BYBIT"), dict(blocks=None), dict(received_ms=CLOSE-1),
                      dict(received_ms=AT+1), dict(url="discard")):
            self.assertFalse(chain.valid(dict(item, **wrong), CLOSE, AT))
        for idx, hours in [(0, 2), (4, 24)]:
            item = receipt(AT)
            item["blocks"][idx]["timestamp_ms"] = AT-hours*HOUR
            self.assertTrue(chain.valid(item, CLOSE, AT))
            self.assertFalse(chain.valid(item, CLOSE, AT+1))
