"""Check the large benchmark's generated receipts against the actual observer."""
from datetime import timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agents.paper_room_audit import audit
from agents.paper_room_daily import DailyModels
from agents.paper_room_observer import observe

if __package__:
    from . import paper_room_capacity as capacity
else:
    import paper_room_capacity as capacity


class CapacityReceiptTests(unittest.TestCase):
    def test_consecutive_fixture_receipts_match_direct_observation_on_both_venues(self):
        for provider, seed, feed in (("bybit", capacity.seed_data, capacity.market),
                                     ("okx", capacity.reference_seed, capacity.reference_market)):
            with self.subTest(provider=provider), TemporaryDirectory() as folder, patch.object(capacity, "COUNT", 3):
                root = Path(folder)
                book, log = root/"bench.sqlite", root/"poll.jsonl"
                rows = seed()
                capacity.build_fixture(book, log, root/"votes.sqlite", DailyModels.from_history(rows),
                                       rows, peer=provider == "okx")
                generated = [json.loads(line)["snapshot"] for line in log.read_text(encoding="utf-8").splitlines()]
                self.assertEqual(len(generated), 3)
                for i, receipt in enumerate(generated):
                    now = capacity.NOW + timedelta(minutes=5*i)
                    actual = observe(root/"direct.sqlite", provider=provider, clock=lambda: now,
                                     market_fetch=lambda _: feed(i),
                                     news_fetch=lambda name: capacity.rss(name, published=now))
                    self.assertEqual(receipt, actual["snapshot"])
                self.assertEqual(audit(book, poll_log=log)["observations"], 3)
