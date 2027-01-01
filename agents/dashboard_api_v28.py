"""V28 local read-only dashboard API. Research/demo only; never places orders.

Serves deterministic V26/V27 agent events from completed historical candles.
Bind to 127.0.0.1 only; no public deployment or authentication provided.
"""
import argparse
import csv
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import agent_events_v27 as v27
from historical_ohlcv_quality_v244 import read_history, validate_candles

DEFAULT_HISTORY = Path("data/history/BTC_5m.csv")
DASHBOARD_HTML = Path(__file__).resolve().parent.parent / "web" / "command_center.html"
AUDIT_ROOM_HTML = Path(__file__).resolve().parent.parent / "web" / "audit_room_mobile_v153.html"
OFFICE_3D_HTML = Path(__file__).resolve().parent.parent / "web" / "office_3d.html"
MAX_BYTES = 1_000_000
MEETING_TRANSCRIPT_PATH = Path(__file__).resolve().parent.parent / "reports" / "ai_meeting" / "latest.json"


def load_candles(path, limit=120):
    if not path.is_file():
        raise FileNotFoundError("Missing BTC history")
    if path.stat().st_size > 200_000_000:
        raise ValueError("History file unexpectedly large")
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if "timestamp_ms" in (reader.fieldnames or []):
            # V244 rechecks the exact schema. Validate the entire input before
            # extracting the V26 window or the shorter V52 market board.
            rows = read_history(path)
            validate_candles(rows, min_bars=55)
            return [{"timestamp": row["timestamp_ms"] // 1000,
                     **{key: row[key] for key in ("open", "high", "low", "close", "volume")}}
                    for row in rows[-limit:]]
        required = {"timestamp", "open", "high", "low", "close", "volume"}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError("Missing OHLCV columns")
        from collections import deque
        tail = deque(reader, maxlen=limit)
    return [
        {"timestamp": int(row["timestamp"]),
         **{k: float(row[k]) for k in ("open", "high", "low", "close", "volume")}}
        for row in tail
    ]


def snapshot(history_path):
    candles = load_candles(history_path)
    events = v27.analyze_and_emit(candles)
    return {
        "service": "space-bar-local-research-api",
        "api_version": "28.0",
        "source": "historical_csv_snapshot",
        "realtime": False,
        "events": events,
        "paper_only": True,
        "orders_enabled": False,
        "live_trading_approved": False,
    }


def make_handler(history_path, live_store=None, paper_monitor=None, paper_journal=None, *, meeting_transcript_path=None, meeting_status_path=None, meeting_execution_id=None):
    from ai_meeting_workflow_status import WorkflowExecutionMismatch
    configured_transcript = Path(meeting_transcript_path) if meeting_transcript_path is not None else None
    configured_status = Path(meeting_status_path) if meeting_status_path is not None else None
    if meeting_execution_id is not None:
        import re
        if configured_status is None or not isinstance(meeting_execution_id, str) or not re.fullmatch('[a-f0-9]{32}', meeting_execution_id):
            raise ValueError('INVALID_WORKFLOW_EXECUTION_SELECTION')
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlsplit(self.path).path
            if path in ("/", "/dashboard", "/office3d", "/audit-room", "/office_scene.js"):
                try:
                    assets = {"/audit-room":AUDIT_ROOM_HTML, "/office3d":OFFICE_3D_HTML,
                              "/office_scene.js":OFFICE_3D_HTML.with_name("office_scene.js")}
                    content = assets.get(path,DASHBOARD_HTML).read_bytes()
                except OSError:
                    self.reply(503, {"error": "dashboard_unavailable"})
                    return
                self.send_response(200)
                mime = "text/javascript" if path == "/office_scene.js" else "text/html"
                self.send_header("Content-Type", mime+"; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(content)
            elif path == "/health":
                self.reply(200, {"service": "space-bar-local-research-api",
                                 "status": "ok", "mode": "local-paper-only",
                                 "orders_enabled": False})
            elif path == "/api/v1/research/scorecard":
                # Local static snapshot only; never computes/optimizes or trades.
                try:
                    from strategy_scorecard_html_v199 import render
                    scorecard_path = Path(__file__).resolve().parent.parent / "reports" / "strategy_scorecard_latest.json"
                    if not scorecard_path.is_file() or scorecard_path.stat().st_size > 2_000_000:
                        self.reply(404, {"error": "offline_scorecard_not_available",
                                         "orders_enabled": False})
                        return
                    payload = json.loads(scorecard_path.read_text(encoding="utf-8"))
                    render(payload)  # Strict V199 schema and safety validation.
                    from scorecard_freshness_v205 import assess
                    payload["snapshot_freshness"] = assess(payload)
                    # The shared HTTP reply cap is smaller than the input-file cap.
                    # Reject oversized JSON as unavailable, not as a 500 response.
                    if len(json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")) > MAX_BYTES:
                        raise ValueError("scorecard_response_too_large")
                    self.reply(200, payload)
                except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
                    self.reply(503, {"error": "offline_scorecard_invalid",
                                     "orders_enabled": False})
            elif path == "/api/v1/testnet/staging/status":
                # Read-only capability snapshot. No ledger is opened and no
                # intent is created, staged, or dispatched by this endpoint.
                self.reply(200, {
                    "version": "TESTNET_STAGING_STATUS_1",
                    "status": "NOT_CONNECTED",
                    "reason": "OFFLINE_STAGING_NOT_ATTACHED_TO_DASHBOARD",
                    "staging_enabled": False,
                    "orders_enabled": False,
                    "network_enabled": False,
                    "live_trading_approved": False,
                    "research_only": True,
                })
            elif path == "/api/v1/market":
                try:
                    if live_store is not None:
                        if not live_store.status()["ready"]:
                            self.reply(503, {"error": "market_feed_not_ready",
                                             "orders_enabled": False})
                            return
                        self.reply(200, live_store.market_snapshot())
                    else:
                        from market_board_v52 import market_board
                        self.reply(200, market_board(
                            load_candles(history_path, limit=60), realtime=False,
                            source="historical_csv_snapshot"))
                except (OSError, ValueError, TypeError, KeyError, RuntimeError, OverflowError, csv.Error):
                    self.reply(503, {"error": "market_chart_unavailable",
                                     "orders_enabled": False})
            elif path == "/api/v1/replay/audit":
                try:
                    from offline_replay_audit_v151 import audit_history
                    import re
                    match = re.fullmatch(r"(BTC|ETH|SOL)_(1|5|15)m[.]csv", history_path.name)
                    if match is None:
                        self.reply(503, {"error": "history_filename_must_identify_symbol_timeframe",
                                         "orders_enabled": False})
                        return
                    result = audit_history(history_path, symbol=match.group(1),
                                           timeframe_minutes=int(match.group(2)))
                    self.reply(200, {"mode": "historical_offline_audit",
                                     "realtime": False, "orders_enabled": False,
                                     "signals_enabled": False,
                                     "audit": result.as_dict()})
                except (OSError, ValueError, KeyError, OverflowError):
                    self.reply(503, {"error": "history_audit_unavailable_or_invalid",
                                     "orders_enabled": False})
            elif path == "/api/v1/paper/analytics":
                if paper_journal is None:
                    self.reply(404, {"error": "paper_journal_not_enabled", "orders_enabled": False})
                else:
                    try:
                        from paper_analytics_v44 import analyze_session
                        self.reply(200, analyze_session(paper_journal.path, paper_journal.session_id))
                    except (OSError, ValueError, KeyError) as exc:
                        self.reply(503, {"error": "paper_journal_invalid_or_unavailable",
                                         "orders_enabled": False})
            elif path == "/api/v1/paper":
                if paper_monitor is None:
                    self.reply(404, {"error": "paper_monitor_not_enabled", "orders_enabled": False})
                else:
                    self.reply(200, paper_monitor.snapshot())
            elif path == "/api/v1/feed":
                if live_store is None:
                    self.reply(200, {"state": "HISTORICAL", "ready": False, "orders_enabled": False})
                else:
                    self.reply(200, live_store.status())
            elif path == "/api/v1/meeting/workflow-status":
                if configured_status is None:
                    self.reply(404, {"error": "workflow_status_not_configured", "orders_enabled": False})
                else:
                    try:
                        from ai_meeting_workflow_status import read_status
                        value = read_status(configured_status, expected_execution_id=meeting_execution_id)
                        self.reply(200, {"version": "MEETING_WORKFLOW_STATUS_VIEW_1", "snapshot": value,
                                         "read_only": True, "orders_enabled": False,
                                         "process_liveness_verified": False})
                    except WorkflowExecutionMismatch:
                        self.reply(409, {"error": "workflow_execution_mismatch", "orders_enabled": False})
                    except (OSError, ValueError, TypeError, KeyError):
                        self.reply(503, {"error": "workflow_status_unavailable", "orders_enabled": False})
            elif path == "/api/v1/meeting/transcript":
                # Separate from the offline quality gate. Never starts inference.
                transcript_path = configured_transcript if configured_transcript is not None else MEETING_TRANSCRIPT_PATH
                try:
                    if (not transcript_path.is_file() or
                            transcript_path.stat().st_size > 65536):
                        raise ValueError("transcript_unavailable")
                    raw = json.loads(transcript_path.read_text(encoding="utf-8"))
                    if (not isinstance(raw, dict) or
                            raw.get("version") != "AI_MEETING_1" or
                            raw.get("status") != "COMPLETED" or
                            raw.get("research_only") is not True or
                            raw.get("orders_enabled") is not False or
                            raw.get("trade_authorization") != "DENIED" or
                            raw.get("ai_agents_running") is not False or
                            raw.get("execution_mode") not in
                            ("LIVE_PROVIDER", "OFFLINE_FIXTURE") or
                            type(raw.get("model_inference_performed")) is not bool or
                            raw["model_inference_performed"] !=
                            (raw["execution_mode"] == "LIVE_PROVIDER") or
                            raw.get("call_count") != 7 or
                            not isinstance(raw.get("transcript"), list) or
                            len(raw["transcript"]) != 7):
                        raise ValueError("invalid_transcript")
                    expected = [("ATLAS", "ANALYSIS"), ("QUANT", "ANALYSIS"),
                                ("GUARDIAN", "ANALYSIS"), ("ATLAS", "PEER_REVIEW"),
                                ("QUANT", "PEER_REVIEW"), ("GUARDIAN", "PEER_REVIEW"),
                                ("COMMANDER", "CONCLUSION")]
                    from ai_meeting_runtime import (meeting_final_verdict, meeting_input_refs,
                                                    validate_statement)
                    entries = []
                    for item, (agent, phase) in zip(raw["transcript"], expected):
                        if not isinstance(item, dict) or item.get("agent") != agent or item.get("phase") != phase:
                            raise ValueError("invalid_transcript_entry")
                        statement = validate_statement({k: item.get(k) for k in
                                                        ("summary", "concerns", "verdict")})
                        entries.append({"agent": agent, "phase": phase, **statement})
                    refs = raw.get("statement_refs")
                    if refs is not None:
                        if not isinstance(refs, list) or len(refs) != 7:
                            raise ValueError("invalid_statement_refs")
                        legacy_refs = isinstance(refs[-1], dict) and refs[-1].get("references") == []
                        for i, (entry, (agent, phase)) in enumerate(zip(refs, expected)):
                            expected_refs = meeting_input_refs(i, legacy=legacy_refs)
                            if (not isinstance(entry, dict) or
                                    entry.get("id") != "M%02d" % (i+1) or
                                    entry.get("agent") != agent or
                                    entry.get("phase") != phase or
                                    entry.get("references") != expected_refs):
                                raise ValueError("invalid_statement_ref")
                    else:
                        refs = [{"id": "M%02d" % (i+1), "agent": agent,
                                 "phase": phase,
                                 "references": meeting_input_refs(i, legacy=True)}
                                for i, (agent, phase) in enumerate(expected)]
                    from datetime import datetime, timezone
                    source_time = raw.get("source_generated_at_utc")
                    started_time = raw.get("started_at_utc")
                    finished_time = raw.get("generated_at_utc")
                    times = []
                    for value in (source_time, started_time, finished_time):
                        if not isinstance(value, str):
                            raise ValueError("invalid_time")
                        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                        if parsed.tzinfo is None:
                            raise ValueError("naive_time")
                        times.append(parsed.astimezone(timezone.utc))
                    now = datetime.now(timezone.utc)
                    if not (times[0] <= times[1] <= times[2] <= now and
                            (now - times[0]).total_seconds() <= 28800):
                        raise ValueError("stale_transcript")
                    if (raw.get("market_source") not in
                            ("BYBIT_USDT_PERPETUAL_5M", "OKX_USDT_PERPETUAL_5M") or
                            not isinstance(raw.get("model"), str) or
                            not 1 <= len(raw["model"].strip()) <= 120 or
                            not isinstance(raw.get("request_sha256"), str) or
                            len(raw["request_sha256"]) != 64 or
                            any(c not in "0123456789abcdef" for c in raw["request_sha256"])):
                        raise ValueError("invalid_metadata")
                    execution_id = raw.get("workflow_execution_id")
                    if "workflow_execution_id" in raw:
                        import re
                        if not isinstance(execution_id, str) or not re.fullmatch('[a-f0-9]{32}', execution_id):
                            raise ValueError("invalid_workflow_execution_id")
                    expected_final = meeting_final_verdict(entries)
                    if raw.get("final_verdict") != expected_final:
                        raise ValueError("invalid_final_verdict")
                    if meeting_execution_id is not None and execution_id != meeting_execution_id:
                        raise WorkflowExecutionMismatch("different_workflow_execution")
                    self.reply(200, {"version": "AI_MEETING_TRANSCRIPT_VIEW_1",
                                     "status": "COMPLETED", "call_count": 7,
                                     **({"workflow_execution_id": execution_id} if execution_id is not None else {}),
                                     "ai_agents_running": False,
                                     "trade_authorization": "DENIED",
                                     "execution_mode": raw["execution_mode"],
                                     "model_inference_performed": raw["model_inference_performed"],
                                     "generated_at_utc": finished_time,
                                     "source_generated_at_utc": source_time,
                                     "started_at_utc": started_time,
                                     "market_source": raw["market_source"],
                                     "model": raw["model"],
                                     "request_sha256": raw["request_sha256"],
                                     "final_verdict": raw.get("final_verdict"),
                                     "transcript": entries, "statement_refs": refs, "research_only": True,
                                     "orders_enabled": False, "live_trading_approved": False})
                except WorkflowExecutionMismatch:
                    self.reply(409, {"error": "meeting_execution_mismatch", "research_only": True,
                                     "orders_enabled": False, "live_trading_approved": False})
                except (OSError, ValueError, TypeError, KeyError):
                    self.reply(503, {"error": "meeting_transcript_unavailable_or_invalid",
                                     "research_only": True, "orders_enabled": False,
                                     "live_trading_approved": False})
            elif path == "/api/v1/meeting":
                from meeting_quality_report_v166 import build_report
                from meeting_contract_validator_v186 import validate_meeting_snapshot
                try:
                    report = build_report(Path("reports/v65/quality.json"))
                    if not isinstance(report, dict):
                        raise ValueError("invalid_meeting_snapshot")
                    report["contract_validation"] = validate_meeting_snapshot(report)
                    self.reply(200, report)
                except (OSError, ValueError, TypeError, KeyError):
                    self.reply(503, {"error": "meeting_snapshot_unavailable",
                                     "research_only": True, "orders_enabled": False,
                                     "live_trading_approved": False,
                                     "contract_validation": {
                                         "verified": False, "status": "BLOCKED",
                                         "failures": ["source_unavailable"],
                                         "orders_allowed": False, "live_trading_allowed": False}})
            elif path == "/api/v1/agents":
                try:
                    if live_store is not None:
                        if not live_store.status()["ready"]:
                            self.reply(503, {"error": "feed_not_ready", "mode": "public_market_data_research", "orders_enabled": False})
                            return
                        self.reply(200, live_store.snapshot())
                    else:
                        self.reply(200, snapshot(history_path))
                except (OSError, ValueError, TypeError, KeyError, RuntimeError, OverflowError, csv.Error) as exc:
                    failure = {"error": type(exc).__name__, "message": "Research data unavailable or stale"}
                    if live_store is None:
                        status = ("MISSING" if isinstance(exc, FileNotFoundError) else
                                  "UNREADABLE" if isinstance(exc, OSError) else "INVALID")
                        failure.update(history_status=status, realtime=False, paper_only=True,
                                       orders_enabled=False, live_trading_approved=False)
                    self.reply(503, failure)
            else:
                self.reply(404, {"error": "not_found"})

        def do_POST(self):
            self.reply(405, {"error": "read_only"})

        def reply(self, status, payload):
            data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            if len(data) > MAX_BYTES:
                self.send_error(500, "Response too large")
                return
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

    return Handler


def main():
    parser = argparse.ArgumentParser(description="Local read-only SPACE BAR research API")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--history", type=Path, default=DEFAULT_HISTORY,
                        help="BTCUSDT 5m OHLCV CSV, timestamp (seconds) or V244 timestamp_ms, at least 55 closed bars")
    parser.add_argument("--meeting-transcript", type=Path, help="Completed meeting JSON to display; default: reports/ai_meeting/latest.json")
    parser.add_argument("--meeting-status", type=Path, help="Optional local workflow status snapshot to display")
    parser.add_argument("--meeting-execution-id", help="Optional 32-character lowercase hexadecimal workflow execution ID to pin")
    parser.add_argument("--meeting-session", type=Path, help="Select latest.json, workflow_status.json and the recorded execution ID from one folder")
    args = parser.parse_args()
    if args.meeting_session is not None:
        if any(value is not None for value in (args.meeting_transcript, args.meeting_status, args.meeting_execution_id)):
            parser.error('--meeting-session cannot be combined with explicit meeting file or execution-ID options')
        try:
            from ai_meeting_workflow_status import read_status
            session = args.meeting_session.resolve()
            args.meeting_status = session / 'workflow_status.json'
            snapshot = read_status(args.meeting_status)
            args.meeting_execution_id = snapshot['execution_id']
            args.meeting_transcript = session / 'latest.json'
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            parser.error('Meeting session requires a valid recent workflow_status.json; check the session folder and run the workflow check again if needed')
    if args.meeting_execution_id is not None:
        import re
        if args.meeting_status is None or not re.fullmatch('[a-f0-9]{32}', args.meeting_execution_id):
            parser.error('--meeting-execution-id requires --meeting-status and a 32-character lowercase hexadecimal ID')
    if not 1024 <= args.port <= 65535:
        parser.error("Port must be between 1024 and 65535")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(args.history, meeting_transcript_path=args.meeting_transcript, meeting_status_path=args.meeting_status, meeting_execution_id=args.meeting_execution_id))
    print("Local paper-only API: http://127.0.0.1:%d/api/v1/agents" % args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
