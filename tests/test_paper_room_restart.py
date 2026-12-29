"""Restart real loopback workspace processes over one disposable trial database.

Only the market fixture, clock, poll interval and analyst process boundary are
substituted. The HTTP handler, scheduler worker, calculations and journal run
in the child interpreter. No browser, exchange or existing account is used.
"""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve()


def _serve(folder, stage):
    # The isolated child ignores PYTHONPATH. Load only this checkout and the
    # shared candle and paper ledger fixtures used by the other desk tests.
    sys.path[:0] = [str(HERE.parents[1]), str(HERE.parent)]
    from agents.analysis_accounts import Accounts
    from agents.analysis_app import WorkspaceServer, handler
    from agents.analysis_schedule import RETRY_MS
    from agents.analysis_schedule_timing import INTERVAL_MS, LAG_MS
    from agents.analysis_team import calculate, first_round
    from test_paper_room import candles
    from test_paper_room_team_controls import report

    bars = candles(201)
    first = bars[199]["timestamp_ms"] + INTERVAL_MS
    due = first+INTERVAL_MS+LAG_MS
    retry = due+RETRY_MS
    now = {"initial": first+LAG_MS, "late": due, "early": retry-1, "recover": retry,
           "repeat": retry+1}[stage]
    snapshot = report(bars[:200] if stage in ("initial", "late") else bars[1:])
    if stage == "late":
        snapshot["status"] = "DELAYED"
    research = SimpleNamespace(public=True, report=lambda: snapshot)
    accounts = Accounts(folder, "http://127.0.0.1", clock=lambda: now/1000)
    workspace = handler(research, accounts)

    def local(frozen, compute=calculate, names=None):
        return first_round(frozen, compute, names)

    with (WorkspaceServer(("127.0.0.1", 0), workspace) as server,
          patch("agents.analysis_team_session.first_round", local),
          patch("agents.analysis_schedule.POLL_SECONDS", .05),
          accounts.maintenance(), workspace.scheduler.running()):
        accounts.origin = f"http://127.0.0.1:{server.server_port}"
        # Observe the two no-op boundaries after a real pass, even if the
        # client connects before the background thread's initial wait ends.
        # Only the normal background loop can run the late and recovery jobs.
        if stage in ("early", "repeat"):
            workspace.scheduler.tick()
        marker = folder / "starting"
        marker.write_text(json.dumps(dict(port=server.server_port, first=first, due=due, retry=retry)),
                          encoding="ascii")
        marker.replace(folder / "ready")
        server.serve_forever()


class WorkspaceRestartTests(unittest.TestCase):
    @contextmanager
    def server(self, stage):
        ready = self.folder / "ready"
        ready.unlink(missing_ok=True)
        # A fresh interpreter and ephemeral port per boot. Never signal a PID
        # obtained from the environment, a port scan or the readiness marker.
        command = [sys.executable, "-I", "-B", str(HERE), "--serve", str(self.folder), stage]
        child = subprocess.Popen(command, cwd=HERE.parents[1], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = monotonic()+8
            while not ready.exists():
                self.assertIsNone(child.poll(), f"{stage} server exited during startup")
                self.assertLess(monotonic(), deadline, f"{stage} server startup timed out")
                sleep(.02)
            info = json.loads(ready.read_text(encoding="ascii"))
            self.port = info["port"]
            yield info
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=2)

    def post(self, body, cookie=None, *, expected=200, path="/api/desk"):
        headers = {"Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json",
                   "Sec-Fetch-Site": "same-origin"}
        if cookie:
            headers["Cookie"] = cookie
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as client:
            client.request("POST", path, json.dumps(body).encode(), headers)
            response = client.getresponse()
            raw = response.read()
            self.assertEqual(response.status, expected)
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            if path == "/api/sandbox":
                return json.loads(raw)["id"], response.getheader("Set-Cookie").split(";")[0]
            self.assertIsNone(response.getheader("Set-Cookie"))
            if expected == 403:
                self.assertEqual(raw, b"")
                return
            return json.loads(raw)

    def view(self, cookie, wait_for=None):
        deadline = monotonic()+6
        while True:
            desk = self.post(dict(action="view"), cookie)
            self.assertTrue(desk["paper_only"])
            self.assertFalse(desk["orders_enabled"])
            self.assertEqual(desk["paper"]["history"], [])
            runs = desk["schedule"]["history"]
            if not wait_for or (runs and runs[0]["state"] == wait_for):
                return desk
            self.assertLess(monotonic(), deadline, f"scheduled state {wait_for} timed out")
            sleep(.05)

    def test_private_meetings_and_pending_retry_survive_process_restarts(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        with self.server("initial") as clock:
            owner, cookie = self.post(dict(action="create"), path="/api/sandbox")
            other, second = self.post(dict(action="create"), path="/api/sandbox")
            self.assertNotEqual(owner, other)

            def command(account, action, version):
                return dict(owner=account, action=action, agent="ALL", source="BYBIT", expected=version,
                            close_ms=clock["first"], request_id=f"{version+1:032x}")

            # Same request IDs on different accounts must stay independent.
            for index, action in enumerate(("research", "review", "finish")):
                original = self.post(command(owner, action, index), cookie)
            self.assertEqual(original["version"], 3)
            self.assertEqual(len(original["team"]["opinions"]), 15)
            self.assertTrue(original["team"]["finished"])
            self.post(command(other, "research", 0), second)
            paused = self.post(command(other, "pause", 1), second)
            self.assertTrue(paused["team"]["paused"])

            local = datetime.fromtimestamp(clock["due"]/1000, timezone(timedelta(hours=9)))
            config = dict(interval=0, morning=local.strftime("%H:%M"), evening="", monthly="",
                          weekly="", positions=False, movement_bps=0)
            save = dict(owner=owner, action="schedule", enabled=True, expected=0, config=config)
            active = self.post(save, cookie)["schedule"]
            self.assertEqual(active["next_ms"], clock["due"])
            self.assertEqual(active["history"], [])

        with self.server("late"):
            delayed = self.view(cookie, "RETRY")
            self.assertEqual(delayed["owner"], owner)
            self.assertEqual(delayed["team"], original["team"])
            self.assertEqual(delayed["version"], 3)
            pending = delayed["schedule"]
            self.assertEqual(pending["next_ms"], clock["retry"])
            self.assertEqual(pending["config"], config)
            run, = pending["history"]
            self.assertEqual((run["attempts"], run["seq"]), (1, None))
            self.assertEqual(run["close_ms"], clock["first"]+300_000)

        # The feed is healthy again, but the persisted deadline is still 1 ms away.
        with self.server("early"):
            self.post(dict(action="view"), expected=403)
            self.post(save, second, expected=403)
            self.assertEqual(self.view(cookie)["schedule"], pending)
            self.assertEqual(self.view(second)["team"], paused["team"])

        with self.server("recover"):
            restored = self.view(cookie, "DONE")
            self.assertEqual(restored["owner"], owner)
            self.assertEqual(restored["version"], 6)
            self.assertEqual(restored["team"]["seq"], 4)
            self.assertEqual(restored["team"]["close_ms"], clock["first"]+300_000)
            self.assertEqual(len(restored["team"]["opinions"]), 15)
            self.assertTrue(restored["team"]["finished"])
            self.assertEqual(restored["scene"]["phase"], "FINISHED")
            self.assertEqual(restored["schedule"]["expires_ms"], active["expires_ms"])
            done, = restored["schedule"]["history"]
            self.assertEqual((done["attempts"], done["seq"], done["close_ms"]), (2, 4, run["close_ms"]))

        with self.server("repeat"):
            final = self.view(cookie)
            self.assertEqual(final["version"], 6)
            self.assertEqual(final["team"], restored["team"])
            self.assertEqual(final["schedule"], restored["schedule"])
            # Transport replay of the original manual command cannot duplicate it.
            self.assertEqual(self.post(command(owner, "research", 0), cookie)["version"], 6)
            separated = self.view(second)
            self.assertEqual(separated["owner"], other)
            self.assertEqual(separated["version"], 2)
            self.assertEqual(separated["team"], paused["team"])
            self.assertEqual(separated["scene"]["phase"], "PAUSED")
            self.assertEqual(separated["schedule"]["history"], [])
            self.assertEqual(separated["schedule"]["status"], "OFF")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--serve":
        _serve(Path(sys.argv[2]), sys.argv[3])
    else:
        unittest.main()
