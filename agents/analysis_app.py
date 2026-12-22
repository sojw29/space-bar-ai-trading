"""Private BTC research workspace. Public reads are opt-in and fixed to Bybit."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
from threading import Lock, Thread
from time import monotonic

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, read_history, validate_candles
from agents.ohlcv_indicators_v225 import completed_bars, fetch_public, indicators
from agents.paper_room import INITIAL_EQUITY, LOOKBACK, replay
from agents.paper_room_advisors import TRAIN_BARS, train
from agents.paper_room_checks import verify_risk
from agents.paper_room_news import collect_news
from agents.paper_room_timing import slot_ms

ROOT = Path(__file__).resolve().parents[1] / "web" / "analysis"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/app.css": ("app.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/chart.js": ("chart.js", "text/javascript"),
    "/worker.js": ("worker.js", "text/javascript"),
    "/app.webmanifest": ("app.webmanifest", "application/manifest+json"),
    "/icon-192.png": ("icon-192.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
}
SAFETY = dict(paper_only=True, orders_enabled=False, validated_edge=False,
              live_trading_approved=False)


def utc_now():
    return datetime.now(timezone.utc)


def simulation(rows, stress=False):
    result = replay(rows, stress=stress, trace=True)
    checks = verify_risk(result["timeline"], rows, stress=stress, summaries=result["summaries"])
    return dict(initial=INITIAL_EQUITY, checks=checks, summary=result["summary"],
                executions=result["executions"], costs=result["costs"],
                first=result["first_decision_bar_ms"], last=result["last_bar_ms"],
                equity=[s["marked_equity"] for s in result["summaries"]])


def market_view(rows, panel=None):
    last = replay(rows[-LOOKBACK:])["latest"]["meeting"]
    metrics = last["analysis"]["metrics"]
    discussion = None
    if panel and rows[-1]["timestamp_ms"] > panel.models[0].trained_through_ms:
        discussion = panel.discuss(rows[-LOOKBACK:], last["verdict"],
                                   last["analysis"]["commander"]["risk_veto"])
    return dict(bars=rows[-200:], meeting=last, models=discussion,
                metrics={**metrics, "sma200": sum(r["close"] for r in rows[-200:])/200},
                close_ms=rows[-1]["timestamp_ms"] + INTERVAL_MS)


class Research:
    """Publish complete immutable reports. No request can supply a URL, file or model."""

    def __init__(self, history, *, public=False, clock=utc_now):
        self.clock = clock
        self.public = public
        self.quality = validate_candles(history, now=clock(), min_bars=TRAIN_BARS)
        self.history = {r["timestamp_ms"]: r for r in history}
        self.panel = train(history)
        self.archive = market_view(history)
        self.trials = [simulation(history, stress) for stress in (False, True)]
        self.trial_bytes = json.dumps(self.trials, allow_nan=False, separators=(",", ":")).encode()
        self.trial_path = "/api/trials/" + sha256(self.trial_bytes).hexdigest()
        self.latest = None
        self.news = None
        self.lock = Lock()
        self.next_attempt = {"market": 0, "news": 0}
        self.pending = set()
        self.failed = set()

    def read_market(self):
        before = self.clock()
        raw = fetch_public("BTCUSDT", "bybit")
        bars = completed_bars("BTCUSDT", lambda _: raw, now=before, strict=True)
        validate_candles(bars, now=before, min_bars=200)
        if raw["time"] > self.clock().timestamp()*1000 + 60000:
            raise ValueError("MARKET_CLOCK_AHEAD")
        if bars[-1]["timestamp_ms"] + INTERVAL_MS != slot_ms(before):
            raise ValueError("STALE_MARKET")
        for row in bars:
            if self.history.get(row["timestamp_ms"], row) != row:
                raise ValueError("HISTORY_CONFLICT")
        view = market_view(bars, self.panel)
        view["quality"] = len(bars)
        view["technical"] = indicators("BTCUSDT", lambda _: raw, now=before)
        return view

    def update(self, key):
        try:
            result = self.read_market() if key == "market" else collect_news(clock=self.clock)
            with self.lock:
                if key == "market":
                    if result["close_ms"] != slot_ms(self.clock()):
                        raise ValueError("MARKET_WINDOW_EXPIRED")
                    if self.latest:
                        if result["close_ms"] < self.latest["close_ms"]:
                            raise ValueError("MARKET_CLOCK_ROLLBACK")
                        previous = {r["timestamp_ms"]: r for r in self.latest["bars"]}
                        if any(previous.get(r["timestamp_ms"], r) != r for r in result["bars"]):
                            raise ValueError("CLOSED_BAR_CHANGED")
                    self.latest = result
                else:
                    self.news = dict(sources=result["sources"], articles=result["articles"][:12],
                                     observed=self.clock().isoformat(), degraded=result["degraded"])
                self.failed.discard(key)
        except Exception as exc:
            logging.warning("Unavailable %s (%s)", key, type(exc).__name__)
            with self.lock:
                self.failed.add(key)
        finally:
            with self.lock:
                self.pending.discard(key)

    def report(self):
        with self.lock:
            now = self.clock()
            active = self.latest is not None and self.latest["close_ms"] == slot_ms(now)
            if self.public:
                for key, interval in (("market", 30), ("news", 300)):
                    if key == "market" and active:
                        continue
                    if key not in self.pending and monotonic() >= self.next_attempt[key]:
                        self.pending.add(key)
                        self.next_attempt[key] = monotonic() + interval
                        Thread(target=self.update, args=(key,), daemon=True).start()
            return dict(**SAFETY, symbol="BTCUSDT", source="BYBIT" if self.public else "CSV",
                        asof=now.isoformat(), status="CURRENT" if active else
                        "DELAYED" if self.latest else "HISTORY",
                        pending=sorted(self.pending), failed=sorted(self.failed),
                        market=self.latest or self.archive, news=self.news,
                        history=self.quality, trials_path=self.trial_path)


def handler(research):
    class Workspace(BaseHTTPRequestHandler):
        def reply(self, code, content=b"", mime="text/plain"):
            self.send_response(code)
            self.send_header("Content-Type", mime if mime.startswith("image/") else mime+"; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; "
                             "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(content)

        def do_GET(self):
            if self.path in ASSETS:
                name, mime = ASSETS[self.path]
                return self.reply(200, (ROOT / name).read_bytes(), mime)
            if self.path == research.trial_path:
                return self.reply(200, research.trial_bytes, "application/json")
            if self.path == "/api/analysis":
                data = json.dumps(research.report(), allow_nan=False, separators=(",", ":"))
                return self.reply(200, data.encode(), "application/json")
            self.reply(404)

        do_HEAD = do_GET

        def do_POST(self):
            self.reply(405)

    return Workspace


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", type=Path, required=True, help="BTCUSDT 5m CSV, at least 2016 bars")
    parser.add_argument("--public", action="store_true", help="Read public Bybit candles and RSS on demand")
    parser.add_argument("--port", type=int, default=3000)
    parser.add_argument("--cloud-preview", action="store_true", help="Bind for an authenticated Cloud preview")
    args = parser.parse_args()
    if args.cloud_preview and not os.environ.get("CODEX_PREVIEW_HOST"):
        parser.error("Set CODEX_PREVIEW_HOST for the private preview")
    app = Research(read_history(args.history), public=args.public)
    address = ("0.0.0.0" if args.cloud_preview else "127.0.0.1", args.port)
    with ThreadingHTTPServer(address, handler(app)) as httpd:
        httpd.serve_forever()


if __name__ == "__main__":
    main()
