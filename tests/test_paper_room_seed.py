from hashlib import sha256
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS,read_history
from agents.paper_room_observer import encode,observe
from agents.paper_room_seed import capture, MAX_BYTES, OKX
if __package__:
    from .test_paper_room_observer import NOW, END, market, rss
else:
    from test_paper_room_observer import NOW, END, market, rss


def bars(end,n):
    rows=[]
    for i in range(1,n+1):
        stamp=end-i*INTERVAL_MS
        step=(stamp-END)//INTERVAL_MS
        price=100+step*.1 if step>=-219 else 85.
        rows.append([str(stamp),price-.01,price+.02,price-.02,price,1100])
    return rows


def okx(rows):
    return {"code":"0","data":[row[:5]+[98765,row[5],100,"1"] for row in rows]}


def response(url):
    parsed=urlparse(url)
    params=parse_qs(parsed.query)
    n=int(params["limit"][0])
    if url.startswith(OKX):
        assert params["instId"]==["BTC-USDT-SWAP"] and params["bar"]==["5m"]
        return okx(bars(int(params["after"][0]),n))
    assert parsed.hostname=="api.bybit.com" and parsed.path=="/v5/market/kline"
    assert params["category"]==["linear"] and params["symbol"]==["BTCUSDT"]
    end=int(params["end"][0])+1
    assert int(params["start"][0])==end-n*INTERVAL_MS
    return {"retCode":0,"time":END,"result":{"symbol":"BTCUSDT","category":"linear","list":bars(end,n)}}


def fetch(url):
    return encode(response(url)).encode()


class SeedTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root=Path(folder.name)
        self.db,self.log,self.dest = (root/path for path in ("book.sqlite","polls.jsonl","seed.csv"))

    def start(self,provider):
        page = market() if provider=="bybit" else okx(bars(END,219))
        poll=observe(self.db,provider=provider,market_fetch=lambda _:page,news_fetch=rss,clock=lambda:NOW)
        self.log.write_text(encode(poll)+"\n")

    def check(self,provider):
        self.start(provider)
        before=self.db.read_bytes()
        requests=Mock(side_effect=fetch)
        result=capture(self.db,self.log,self.dest,fetch=requests)
        self.assertEqual(requests.call_count,9)
        self.assertEqual(self.db.read_bytes(),before)
        self.assertEqual(self.dest.stat().st_mode & 0o777,0o600)
        self.assertEqual(sha256(self.dest.read_bytes()).hexdigest(),result["csv_sha256"])
        self.assertEqual(result["overlap"],54)
        self.assertFalse(result["orders_enabled"])
        rows=read_history(self.dest)
        self.assertEqual(len(rows),2016)
        self.assertEqual(rows[-1]["timestamp_ms"],END-2*INTERVAL_MS)
        self.assertEqual(rows[-1]["volume"],1100)
        self.assertEqual(rows[0]["timestamp_ms"],END-2017*INTERVAL_MS)

    def test_okx_uses_base_volume_not_contracts(self):
        self.check("okx")

    def test_bybit_ends_strictly_before_first_decision(self):
        self.check("bybit")

    def test_reject_unconfirmed_wrong_overlap_and_oversized_pages(self):
        self.start("okx")
        for field in ("confirmation","volume","size","shift","short"):
            def bad(url):
                page=response(url)
                row=page["data"][0]
                if field=="confirmation":
                    row[-1]="0"
                elif field=="volume":
                    row[6]=1.
                elif field=="size":
                    return b"x"*(MAX_BYTES+1)
                elif field=="shift":
                    for item in page["data"]:
                        item[0]=str(int(item[0])-INTERVAL_MS)
                else:
                    page["data"].pop()
                return encode(page).encode()
            with self.subTest(field=field),self.assertRaises(ValueError):
                capture(self.db,self.log,self.dest,fetch=bad)
            self.assertFalse(self.dest.exists())

    def test_log_mismatch_existing_paths_and_symlink_do_not_fetch(self):
        self.start("bybit")
        self.dest.symlink_to(self.dest.with_suffix(".missing"))
        request=Mock(side_effect=AssertionError("unexpected request"))
        for path in (self.db,self.log,self.dest):
            with self.assertRaises(FileExistsError):
                capture(self.db,self.log,path,fetch=request)
        self.dest.unlink()
        self.log.write_text("")
        with self.assertRaises(ValueError):
            capture(self.db,self.log,self.dest,fetch=request)

    def test_no_partial_output_on_network_failure_or_racing_creator(self):
        self.start("bybit")
        with self.assertRaises(OSError):
            capture(self.db,self.log,self.dest,fetch=Mock(side_effect=OSError))
        self.assertFalse(self.dest.exists())
        def race(url):
            if not self.dest.exists():
                self.dest.write_bytes(b"preserve")
            return fetch(url)
        with self.assertRaises(FileExistsError):
            capture(self.db,self.log,self.dest,fetch=race)
        self.assertEqual(self.dest.read_bytes(),b"preserve")
