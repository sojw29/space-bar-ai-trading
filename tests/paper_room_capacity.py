"""Optional local read benchmark. Synthetic data lives only in a temporary folder."""
import argparse
from contextlib import closing
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
import sqlite3
import tempfile
from time import perf_counter
from unittest.mock import patch

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, MAX_BARS
from agents.paper_room import LOOKBACK, replay
from agents.paper_room_daily import DailyModels, _fit_window
from agents.paper_room_forward_votes import _opinion, _payload
from agents.paper_room_monitor import snapshot
from agents import paper_room_refits as refits
from agents.paper_room_refits import _CACHE
from agents.paper_room_news import collect_news
from agents.paper_room_observer import encode, observe
if __package__:
    from .test_paper_room_daily import seed_data
    from .test_paper_room_observer import END, NOW, market, rss
    from .test_paper_room_paired_panels import reference_seed
    from .test_paper_room_venues import reference_market
else:
    from test_paper_room_daily import seed_data
    from test_paper_room_observer import END, NOW, market, rss
    from test_paper_room_paired_panels import reference_seed
    from test_paper_room_venues import reference_market

COUNT = MAX_BARS - LOOKBACK + 1


def build_fixture(book, log, journal, advisory, seed, *, peer=False):
    # Use the real first receipt and replay once. Calling the observer and
    # recorder 9,946 times would benchmark repeated writes instead of reads.
    first = observe(book,provider="okx" if peer else "bybit",
                    market_fetch=lambda _:reference_market(0) if peer else market(),
                    news_fetch=rss,clock=lambda:NOW)["snapshot"]
    scale = 1.01 if peer else 1.
    rows = seed[-(LOOKBACK-1):]
    for i in range(COUNT):
        price = 100 + (i-1)*.1
        rows.append(dict(timestamp_ms=END+(i-1)*INTERVAL_MS,open=(price-.01)*scale,
                         high=(price+.02)*scale,low=(price-.02)*scale,close=price*scale,
                         volume=1100. if i or peer else 2000.))
    trace = replay(rows,trace=True)
    receipts = {}
    digest = sha256(b"[")
    with closing(sqlite3.connect(book)) as db, db, log.open("x",encoding="utf-8") as stream:
        for j,bar in enumerate(rows):
            record = (bar["timestamp_ms"],encode(bar))
            if j:
                digest.update(b",")
            digest.update(encode(record).encode())
            i = j-LOOKBACK+1
            if i < 0:
                continue
            observed = NOW+timedelta(minutes=5*i)
            news = collect_news(fetch=lambda name:rss(name,published=observed),clock=lambda:observed)
            prefix = digest.copy()
            prefix.update(b"]")
            entry = dict(first,bar_open_ms=record[0],observed_at_utc=observed.isoformat(),
                         news=news,history_bars=j+1,history_sha256=prefix.hexdigest(),
                         latest=trace["timeline"][i],summary=trace["summaries"][i])
            # Bybit saves the exchange clock with each observation. Keep
            # its offset from the completed candle, not the first timestamp.
            if not peer:
                entry["market_time_ms"] = first["market_time_ms"] + i*INTERVAL_MS
            payload = encode(entry)
            receipts[j] = observed,sha256(payload.encode()).hexdigest()
            if i == 0:
                assert entry == first
            else:
                db.execute("INSERT INTO bars VALUES (?,?)",record)
                db.execute("INSERT INTO observations VALUES (?,?,?)",(record[0],payload,receipts[j][1]))
            stream.write(encode(dict(inserted=True,snapshot=entry,poll_utc=entry["observed_at_utc"],
                                     news_status=news["sources"]))+"\n")

    models = advisory.bind(rows)
    evidence = rows, trace["timeline"], receipts
    with closing(sqlite3.connect(journal)) as db, db:
        db.execute("CREATE TABLE votes (stamp INTEGER PRIMARY KEY, recorded TEXT, payload TEXT)")
        db.execute("CREATE TABLE vote_head (id INTEGER PRIMARY KEY, n INTEGER, digest TEXT)")
        previous = ""
        for j,(observed,_) in receipts.items():
            issued = observed+timedelta(seconds=5)
            opinion = _opinion(models,evidence,j)
            payload = _payload(evidence,j,first["source"],issued,opinion,previous)
            previous = sha256(payload.encode()).hexdigest()
            db.execute("INSERT INTO votes VALUES (?,?,?)",(rows[j]["timestamp_ms"],issued.isoformat(),payload))
        db.execute("INSERT INTO vote_head VALUES (1,?,?)",(COUNT,previous))
    return issued+timedelta(seconds=7)


def run():
    with tempfile.TemporaryDirectory() as folder:
        book,log,journal = (Path(folder)/name for name in ("book.db","poll.jsonl","votes.db"))
        seed = seed_data()
        advisory = DailyModels.from_history(seed)
        now = build_fixture(book,log,journal,advisory,seed)
        # Time a true cold serial replay on the same inputs. Clear both
        # caches before measuring the monitor, including on repeated runs.
        _fit_window.cache_clear()
        with patch("agents.paper_room_monitor.MonitorDaily",DailyModels):
            start = perf_counter()
            expected = encode(snapshot(book,clock=now.timestamp,advisory=advisory,
                                       poll_log=log,vote_journal=journal)).encode()
            print("synthetic serial",COUNT,"records",round(perf_counter()-start,3),"seconds",flush=True)
        _fit_window.cache_clear()
        _CACHE.clear()
        for label in ("cold","warm"):
            start = perf_counter()
            result = snapshot(book,clock=now.timestamp,advisory=advisory,poll_log=log,vote_journal=journal)
            raw = encode(result).encode()
            elapsed = perf_counter()-start
            votes = result["monitor"]["forward_votes"]
            assert votes["status"] == "VERIFIED" and votes["recorded"] == COUNT
            assert votes["gap"] == votes["missing"] == 0
            fits = votes["fit_scores"]
            assert len(fits) == votes["daily_fits"] == 35
            assert sum(fit["recorded"] for fit in fits)==COUNT
            assert sum(fit["matured"] for fit in fits)==votes["matured"]==1420
            assert fits[-1]["matured"]==21
            # The final training window has one class. A mature label
            # without a prediction must never borrow an earlier score.
            assert all(row["scored"]==0 and row["brier"] is None and row["frequency_brier"] is None
                       for row in fits[-1]["agents"].values())
            assert result["bars"] == MAX_BARS and result["observations"] == COUNT
            assert not result["orders_enabled"] and result["readiness"]["evidence_screen"] == "BLOCKED"
            assert raw == expected
            print("synthetic",label,COUNT,"records",votes["daily_fits"],"fits",
                  len(raw),"bytes",round(elapsed,3),"seconds",flush=True)


def paired(*, compare_audits=False):
    from agents import paper_room_peer_read as worker
    from agents.paper_room_checkpoint import SessionPrefix

    with tempfile.TemporaryDirectory() as folder:
        def build(name,seed,peer):
            paths = [Path(folder)/(name+suffix) for suffix in (".db",".jsonl","-votes.db")]
            model = DailyModels.from_history(seed)
            now = build_fixture(*paths,model,seed,peer=peer)
            return paths,model,now

        primary,model,now = build("main",seed_data(),False)
        reference,other,then = build("other",reference_seed(),True)
        assert now==then
        _fit_window.cache_clear()
        _CACHE.clear()
        baseline = None
        pins = {},{}
        modes = ("cold","serial","warm","warm","serial") if compare_audits else ("cold","warm")
        for label in modes:
            left,right = (SessionPrefix(pin) for pin in pins)
            threshold = primary[1].stat().st_size+1 if label=="serial" else worker._MIN_LOG
            with patch.object(refits,"_train_missing",wraps=refits._train_missing) as fit, \
                 patch.object(worker,"_MIN_LOG",threshold), \
                 patch("agents.paper_room_venues.audit",wraps=worker.audit) as local:
                start = perf_counter()
                result = snapshot(primary[0],clock=now.timestamp,poll_log=primary[1],advisory=model,
                                  vote_journal=primary[2],reference=reference[:2],
                                  reference_panel=(reference[2],other),prefix=left,reference_prefix=right)
                raw = encode(result).encode()
                elapsed = perf_counter()-start
                assert local.call_count==int(label=="serial")
                missed = sum(len(call.args[0]) for call in fit.call_args_list)
            comparison = result["readiness"]["venue_comparison"]
            assert comparison["recorded_panels"]["paired"]==comparison["paired_bars"]==288
            day = comparison["recorded_panels"]["shared_day"]
            assert day["covered"] and day["bars"]==COUNT
            assert day["elapsed_seconds"]==300*(COUNT-1)-5
            assert 0<day["complete_probability_bars"]<COUNT
            assert not result["orders_enabled"] and not comparison["recorded_panels"]["used_for_decisions"]
            print("paired",label,COUNT,"records each",missed,"misses",len(raw),"bytes",
                  round(elapsed,3),"seconds",flush=True)
            if baseline is None:
                assert missed==70
                baseline = raw
                pins = left.checkpoint(),right.checkpoint()
                assert all(pin["votes"][0]==COUNT for pin in pins)
            else:
                assert missed==0 and raw==baseline
                assert pins==(left.checkpoint(),right.checkpoint())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paired",action="store_true",help="Verify two full books and both model caches")
    parser.add_argument("--compare-audits",action="store_true",help="Time serial and overlapping reads on identical paired inputs")
    args = parser.parse_args()
    if args.paired or args.compare_audits:
        paired(compare_audits=args.compare_audits)
    else:
        run()
