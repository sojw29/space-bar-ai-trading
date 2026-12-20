"""Create a private seven-day training CSV ending before this observer's first decision."""
import argparse
import csv
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from urllib.parse import urlencode
from urllib.request import Request

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, read_history, validate_candles
from agents.ohlcv_indicators_v225 import API, PROVIDERS, completed_bars, urlopen
from agents.paper_room import LOOKBACK
from agents.paper_room_advisors import TRAIN_BARS
from agents.paper_room_audit import audit
from agents.paper_room_observer import encode

PAGE = 224  # Nine equal requests, above V225's minimum and within both venue limits.
MAX_BYTES = 262144
OKX = "https://www.okx.com/api/v5/market/history-candles?"


def _url(provider,start,end):
    if provider == "okx":
        return OKX + urlencode({"instId":"BTC-USDT-SWAP","bar":"5m","after":end,"limit":PAGE})
    if provider == "bybit":
        return API + urlencode({"category":"linear","symbol":"BTCUSDT","interval":"5",
                                "start":start,"end":end-1,"limit":PAGE})
    raise ValueError("UNSUPPORTED_MARKET_SOURCE")


def _fetch(url):
    request = Request(url,headers={"User-Agent":"SPACE-BAR-Research/1.0"})
    with urlopen(request,timeout=15) as response:
        return response.read(MAX_BYTES+1)


def _page(raw,provider,start,end,cutoff):
    if len(raw)>MAX_BYTES:
        raise ValueError("OVERSIZED_SEED_PAGE")
    page = json.loads(raw)
    if not isinstance(page,dict):
        raise ValueError("INVALID_SEED_PAGE")
    if provider == "bybit":
        received = int(datetime.now(timezone.utc).timestamp()*1000)
        if (type(page.get("time")) is not int or not cutoff <= page["time"] <= received+60000
                or not isinstance(page.get("result"),dict)):
            raise ValueError("INVALID_SEED_METADATA")
        items = page["result"].get("list")
    else:
        items = page.get("data")
    if not isinstance(items,list) or len(items)!=PAGE:
        raise ValueError("INVALID_SEED_PAGE")
    rows = completed_bars("BTCUSDT",lambda _:page,provider=provider,strict=True,
                          now=datetime.fromtimestamp(end/1000,timezone.utc))
    if (len(rows)!=PAGE or rows[0]["timestamp_ms"]!=start
            or rows[-1]["timestamp_ms"]!=end-INTERVAL_MS):
        raise ValueError("SEED_WINDOW_MISMATCH")
    return rows


def capture(database,poll_log,destination,*,fetch=_fetch):
    target = Path(destination)
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    report = audit(database,poll_log=poll_log,with_evidence=True)
    source = report["source"]
    provider = next(key for key,value in PROVIDERS.items() if value==source)
    history, _, receipts = report["_evidence"]
    first = LOOKBACK-1
    cutoff = history[first]["timestamp_ms"]
    start = cutoff-TRAIN_BARS*INTERVAL_MS
    if start <= 0 or receipts[first][0] > datetime.now(timezone.utc):
        raise ValueError("INVALID_SEED_CLOCK")
    rows = []
    for stamp in range(start,cutoff,PAGE*INTERVAL_MS):
        end = stamp+PAGE*INTERVAL_MS
        raw = fetch(_url(provider,stamp,end))
        rows.extend(_page(raw,provider,stamp,end,cutoff))
    validate_candles(rows,min_bars=TRAIN_BARS)
    if len(rows)!=TRAIN_BARS or rows[-first:] != history[:first]:
        raise ValueError("SEED_OVERLAP_MISMATCH")
    # Link only the final validated file. A concurrent creator wins without
    # having its file replaced or removed, even if it created a symlink.
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        staged = Path(folder)/"seed.csv"
        with staged.open("x",encoding="utf-8",newline="") as stream:
            os.fchmod(stream.fileno(),0o600)
            writer = csv.DictWriter(stream,fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
            stream.flush()
            os.fsync(stream.fileno())
        if read_history(staged)!=rows:
            raise ValueError("SEED_WRITE_MISMATCH")
        digest = sha256(staged.read_bytes()).hexdigest()
        os.link(staged,target)
    return {"source":source,"symbol":"BTCUSDT","rows":len(rows),"overlap":first,
            "first_ms":start,"end_exclusive_ms":cutoff,"csv_sha256":digest,
            "first_observation_sha256":receipts[first][1],"paper_only":True,
            "orders_enabled":False,"strategy_approved":False}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="Read only public BTCUSDT training candles for an existing paper observer")
    cli.add_argument("database",type=Path)
    cli.add_argument("poll_log",type=Path)
    cli.add_argument("destination",type=Path)
    cli.add_argument("--public",action="store_true",required=True,help="Read nine public market pages")
    args = cli.parse_args()
    print(encode(capture(args.database,args.poll_log,args.destination)))
