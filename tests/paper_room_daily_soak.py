"""Optional accelerated full-day integration check, local fixtures only."""
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
import tempfile

from agents.paper_room_audit import audit
from agents.paper_room_daily import DAY_BARS, DailyModels
from agents.paper_room_forward_votes import record
from agents.paper_room_monitor import snapshot
from agents.paper_room_supervision import archive as review_archive, check, sample
from agents.paper_room_observer import observe, encode
from test_paper_room_daily import seed_data
from test_paper_room_observer import NOW, market, rss


def run(folder):
    db, log, journal = (folder / name for name in ("room.sqlite","polls.jsonl","votes.sqlite"))
    model = DailyModels.from_history(seed_data())
    archive = folder/"checks.jsonl"
    inputs = db,log,journal,model
    checkpoint = None
    # The first scoring slot after the 288-bar rollover is 294. Its outcome
    # becomes available eight candles later, at index 302.
    for i in range(DAY_BARS+15):
        now = NOW + timedelta(minutes=5*i)
        event = observe(db,provider="bybit",market_fetch=lambda _:market(i),
                        news_fetch=lambda name:rss(name,published=now),clock=lambda:now)
        with log.open("a", encoding="utf-8") as stream:
            stream.write(encode(event)+"\n")
        inserted = record(db,log,journal,model,clock=lambda:now)
        assert inserted
        receipt = sample(*inputs,session="fixture",clock=now.timestamp,checkpoint=checkpoint)
        checkpoint = receipt["checkpoint"]
        with archive.open("a",encoding="utf-8") as stream:
            stream.write(encode(receipt)+"\n")
        if i in (287,288,301,302):
            report = snapshot(db,clock=now.timestamp,advisory=model,poll_log=log,vote_journal=journal)
            coverage = check(*inputs,archive,session="fixture",clock=now.timestamp,checkpoint=checkpoint)
            assert coverage["consecutive_checks"] == i+1 and coverage["elapsed_seconds"] == 300*i
            assert coverage["coverage"] == ("DAY_RECORDED" if i>=288 else "INCOMPLETE")
            assert not coverage["strategy_approved"] and not coverage["unattended_approved"]
            if i==288:
                # One second late at the start leaves 289 checks short of a day.
                short = folder/"short.jsonl"
                short.write_text(archive.read_text().replace(NOW.isoformat(),
                                 (NOW+timedelta(seconds=1)).isoformat(),1))
                partial = check(*inputs,short,session="fixture",clock=now.timestamp)
                assert partial["elapsed_seconds"] == 86399 and partial["outstanding"] == ["cadence"]
                # A successful same-slot retry after the final check is
                # still missing from its prefix, even with a full day.
                late = now+timedelta(seconds=1)
                more = folder/"extra.jsonl"
                retry = dict(event,inserted=False,poll_utc=late.isoformat())
                more.write_bytes(log.read_bytes()+(encode(retry)+"\n").encode())
                pending = check(db,more,journal,model,archive,session="fixture",clock=late.timestamp)
                assert pending["coverage"]=="INCOMPLETE" and pending["outstanding"]==["tail"]
                assert pending["current_slot_verified"] and not pending["tail_verified"]
                assert pending["consecutive_checks"]==289 and pending["elapsed_seconds"]==86400
                changed = snapshot(db,clock=late.timestamp,advisory=model,poll_log=more,
                                   vote_journal=journal,supervision=(archive,"fixture"))["readiness"]
                assert changed["checks"]["supervision"]=="TAIL_CHANGED"
                assert "supervision" in changed["outstanding"] and changed["evidence_screen"]=="BLOCKED"
            watched = snapshot(db,clock=now.timestamp,advisory=model,poll_log=log,vote_journal=journal,
                               supervision=(archive,"fixture"))["readiness"]
            assert watched["checks"]["supervision"] == ("DAY_RECORDED" if i>=288 else "IN_PROGRESS")
            assert watched["supervision"]["elapsed_seconds"] == 300*i
            assert ("supervision" in watched["outstanding"]) == (i<288)
            assert watched["evidence_screen"] == "BLOCKED" and not watched["unattended_approved"]
            status = report["readiness"]
            votes = report["monitor"]["forward_votes"]
            assert report["summary"] == event["snapshot"]["summary"]
            assert votes["recorded"] == i+1 and votes["gap"] == votes["missing"] == 0
            for timing in (votes["forecast_timing"],coverage["check_timing"]):
                assert timing["samples"] == i+1
                assert timing["tightest"]["signal_ms"] == votes["latest_bar_open_ms"]-i*300000
                assert timing["latest"]["remaining_us"] == 290000000
            assert votes["daily_fits"] == (1 if i<288 else 2)
            fits = votes["fit_scores"]
            assert len(fits)==votes["daily_fits"]
            pooled = votes["contributions"]
            bands = votes["gain_uncertainty"]
            assert bands["status"]=="AVAILABLE" and bands["elapsed_windows"]==votes["matured"]
            assert not bands["used_for_book"] and not bands["used_for_screen"]
            for name,band in bands["bounds"].items():
                assert band["lower"]<=band["observed"]<=band["upper"]
                assert abs(band["observed"]-votes["agents"][name]["frequency_minus_model"])<1e-12
            pieces = [fit["contributions"] for fit in fits]
            for scope in [votes,*fits]:
                panel = scope["contributions"]
                assert sum(panel["decisions"].values())==scope["recorded"]
                assert all(sum(row.values())==scope["recorded"] for row in panel["ballots"].values())
                assert panel["scored"]+panel["incomplete"]==scope["matured"]
            assert sum(p["scored"] for p in pieces)==pooled["scored"]
            if pooled["scored"]:
                for name in pooled["without_minus_all"]:
                    diff = sum(p["scored"]*p["without_minus_all"][name] for p in pieces if p["scored"])
                    assert abs(diff/pooled["scored"]-pooled["without_minus_all"][name])<1e-12
            assert fits[-1]["matured"]==votes["active_matured"]
            assert fits[0]["recorded"]==288
            assert fits[0]["matured"]=={287:40,288:41,301:42,302:42}[i]
            for field in ("recorded","matured","pending","gap","missing","awaiting_record"):
                assert sum(fit[field] for fit in fits)==votes[field]
            for name,pooled in votes["agents"].items():
                parts = [fit["agents"][name] for fit in fits if fit["matured"]]
                for field in ("brier","frequency_brier","frequency_minus_model"):
                    combined = sum(part[field]*part["scored"] for part in parts)/pooled["scored"]
                    assert abs(combined-pooled[field])<1e-12
                profile = pooled["forecast_profile"]
                assert profile["fits"]==len(parts)
                assert profile["within_fit_samples"]==fits[0]["matured"]
                for field in ("fit_mean_brier","frequency_minus_fit_mean","fit_mean_minus_model"):
                    weighted = sum(p["forecast_profile"][field]*p["scored"] for p in parts)
                    assert abs(weighted/pooled["scored"]-profile[field])<1e-12
                assert abs(profile["frequency_minus_fit_mean"]+profile["fit_mean_minus_model"]
                           -pooled["frequency_minus_model"])<1e-12
            assert report["poll_health"]["uninterrupted_day"] == (i>=288)
            assert report["poll_health"]["news_covered_day"] == (i>=288)
            assert status["checks"]["forecasts"] == ("AWAITING_OUTCOME" if 288<=i<302 else "SCORED")
            assert status["evidence_screen"] == "BLOCKED"
            assert not report["orders_enabled"] and not status["unattended_approved"]
            print(i, votes["recorded"], votes["matured"], votes["active_matured"], status["outstanding"],flush=True)
    assert status["outstanding"] == ["execution","strategy"]
    # The paired-news comparison only needs the last day. Its private
    # fingerprints must remain outside the serializable audit report.
    window = {}
    summary = audit(db,poll_log=log,news_window=window)
    assert len(window)==DAY_BARS
    assert max(window)==report["monitor"]["latest"]["bar_open_ms"]
    assert max(window)-min(window)==(DAY_BARS-1)*300000
    assert summary==audit(db,poll_log=log)
    assert status["checks"]["execution"] == "LOW_SAMPLE"
    later = (now+timedelta(days=7)).timestamp
    stale = check(*inputs,archive,session="fixture",clock=later)
    assert stale["coverage"] == "INCOMPLETE" and not stale["current_slot_verified"]
    frozen = review_archive(*inputs,archive,session="fixture",clock=later,
                            log_sha256=sha256(archive.read_bytes()).hexdigest())
    assert frozen["scope"] == "HISTORICAL_ONLY" and frozen["archive_coverage"] == "DAY_RECORDED"
    assert frozen["at_close"]["consecutive_checks"] == DAY_BARS+15
    assert frozen["at_close"]["risk_checks"] == report["risk_checks"]
    assert frozen["at_close"]["forecast_counts"] == status["forecast_counts"]
    assert not frozen["orders_enabled"] and not frozen["unattended_approved"]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder))
