from copy import copy
from datetime import timedelta
from hashlib import sha256
from http.client import HTTPConnection
import json
import socket
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from agents.analysis_app import Research, WorkspaceServer, handler, ASSETS, THREE_FILES, three_assets
from agents.paper_room_advisors import TRAIN_BARS

if __package__:
    from .test_paper_room_observer import NOW, market
    from .test_paper_room_advisors import history
else:
    from test_paper_room_observer import NOW, market
    from test_paper_room_advisors import history


class WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = Research(history(TRAIN_BARS), clock=lambda: NOW)

    def setUp(self):
        self.now = NOW
        self.app = copy(self.archive)
        self.app.clock = lambda:self.now
        self.app.failed = set()
        self.app.pending = set()
        self.app.next_attempt = dict(market=0, news=0)

    def update(self, raw):
        with patch("agents.analysis_app.fetch_public", return_value=raw) as read:
            self.app.update("market")
            read.assert_called_once_with("BTCUSDT","bybit")

    def test_offline_uses_csv_only_and_verifies_both_costs(self):
        with patch("agents.analysis_app.Thread",side_effect=AssertionError("offline")):
            report = self.app.report()
        self.assertEqual(report["status"],"HISTORY")
        self.assertIsNone(report["market"]["models"])
        self.assertFalse(report["orders_enabled"] or report["validated_edge"])
        self.assertEqual(report["trials_path"],"/api/trials/"+sha256(self.app.trial_bytes).hexdigest())
        base, stress = json.loads(self.app.trial_bytes)
        for trial in (base,stress):
            self.assertEqual(trial["checks"]["checked_bars"],TRAIN_BARS-54)
            self.assertEqual(len(trial["equity"]),TRAIN_BARS-54)
            self.assertEqual(trial["equity"][-1],trial["summary"]["marked_equity"])
        self.assertEqual({k:v*2 for k,v in base["costs"].items()},stress["costs"])

    def test_strict_completed_bars_and_independent_panel(self):
        self.update(market())
        view = self.app.report()["market"]
        self.assertEqual(len(view["bars"]),200)
        self.assertEqual(view["bars"][-1]["close"],99.9)
        self.assertEqual(view["technical"]["close"],99.9)
        self.assertEqual(len(view["meeting"]["analysis"]["agents"]),6)
        self.assertEqual(len(view["models"]["peer_reviews"]),3)
        self.assertFalse(view["models"]["orders_enabled"])
        self.assertEqual(self.app.report()["status"],"CURRENT")
        self.now += timedelta(minutes=5)
        self.assertEqual(self.app.report()["status"],"DELAYED")
        with self.assertLogs(level="WARNING"):
            self.update(market())
        self.assertIs(self.app.latest,view)
        changed = market(1)
        changed["result"]["list"][2][5] += 1
        with self.assertLogs(level="WARNING"):
            self.update(changed)
        self.assertIs(self.app.latest,view)
        self.assertIn("market",self.app.failed)
        corrected = market(1)
        corrected["result"]["list"][2][5] = 2000
        self.update(corrected)
        self.assertFalse(self.app.failed)
        self.assertEqual(self.app.report()["status"],"CURRENT")

    def test_metadata_quality_and_expired_response_fail_closed(self):
        for cause in ("wrong","gap","expired","future"):
            self.app.clock = lambda:self.now
            raw = market()
            if cause=="wrong":
                raw["result"]["symbol"]="ETHUSDT"
            elif cause=="gap":
                raw["result"]["list"].pop(5)
            elif cause=="future":
                raw["time"]+=1000000
            else:
                self.app.clock = iter([NOW,NOW,NOW+timedelta(minutes=5)]).__next__
            with self.subTest(cause=cause),self.assertLogs(level="WARNING"):
                self.update(raw)
                self.assertIsNone(self.app.latest)

    def test_requests_coalesce_and_throttle_upstream_failures(self):
        self.app.public = True
        with patch("agents.analysis_app.Thread") as worker:
            for _ in range(5):
                self.app.report()
            self.assertEqual(worker.call_count,2)
            self.app.pending.clear()
            self.app.report()
            self.assertEqual(worker.call_count,2)

    def test_optional_renderer_is_local_and_integrity_checked(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            with self.assertRaises(FileNotFoundError):
                handler(self.app,three_dir=root)
            payloads={name:name.encode() for name in THREE_FILES}
            for path,raw in payloads.items():
                (root/path).parent.mkdir(exist_ok=True)
                (root/path).write_bytes(raw)
            with self.assertRaisesRegex(ValueError,"UNVERIFIED_THREE_ASSET"):
                handler(self.app,three_dir=root)
            with patch.dict(THREE_FILES,{k:sha256(v).hexdigest() for k,v in payloads.items()}):
                files=three_assets(root)
                self.assertEqual(set(files),{"/three/three.core.min.js","/three/three.module.min.js",
                                             "/three/LICENSE"})
                (root/"LICENSE").write_bytes(b"changed")
                self.assertEqual(files["/three/LICENSE"],(b"LICENSE","text/plain"))
                with self.assertRaisesRegex(ValueError,"UNVERIFIED_THREE_ASSET"):
                    three_assets(root)

    def test_idle_reader_releases_capacity_for_queued_request(self):
        admitted = threading.Event()
        queued = threading.Event()

        class SingleReader(WorkspaceServer):
            worker_limit = 1

            def get_request(self):
                try:
                    return super().get_request()
                except BlockingIOError:
                    queued.set()
                    raise

        class Reader(handler(self.app)):
            timeout = .7

            def setup(self):
                super().setup()
                admitted.set()

        with SingleReader(("127.0.0.1",0),Reader) as server:
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                with socket.create_connection(server.server_address,timeout=4) as idle:
                    self.assertTrue(admitted.wait(2))
                    client=HTTPConnection(*server.server_address,timeout=4)
                    try:
                        client.request("GET","/api/analysis")
                        self.assertTrue(queued.wait(2))
                        response=client.getresponse()
                        self.assertEqual(response.status,200)
                        self.assertFalse(json.loads(response.read())["orders_enabled"])
                        self.assertEqual(idle.recv(1),b"")
                    finally:
                        client.close()
            finally:
                server.shutdown()
                thread.join(2)
                self.assertFalse(thread.is_alive())

    def test_failed_accept_returns_the_reserved_worker(self):
        with WorkspaceServer(("127.0.0.1",0),handler(self.app)) as server:
            with patch("socket.socket.accept",side_effect=ConnectionAbortedError()):
                for _ in range(server.worker_limit+1):
                    with self.assertRaises(ConnectionAbortedError):
                        server.get_request()

    def test_http_allowlist_and_security_headers(self):
        with WorkspaceServer(("127.0.0.1",0),handler(self.app)) as server:
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                for path in [*ASSETS,"/api/analysis",self.app.trial_path,"/.git/config","/../README.md",
                             "/three/three.module.min.js","/three/../account.js","/api/v1/orders","/api/analysis?symbol=ETH","/api/trials/bad"]:
                    with self.subTest(path=path):
                        client=HTTPConnection(*server.server_address,timeout=3)
                        client.request("GET",path)
                        res=client.getresponse()
                        expected=path in ASSETS or path in ("/api/analysis",self.app.trial_path)
                        self.assertEqual(res.status,200 if expected else 404)
                        self.assertEqual(res.getheader("Cache-Control"),"no-store")
                        self.assertIn("frame-ancestors 'none'",res.getheader("Content-Security-Policy"))
                        self.assertFalse(res.getheader("Access-Control-Allow-Origin"))
                        self.assertEqual(bool(res.read()),expected)
                        client.close()
                client=HTTPConnection(*server.server_address,timeout=3)
                client.request("POST","/api/analysis")
                self.assertEqual(client.getresponse().status,405)
                client.close()
            finally:
                server.shutdown()
                thread.join(timeout=3)
