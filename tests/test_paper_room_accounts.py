"""No outbound requests, production credentials or payment methods."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
import socket
import sqlite3
import tempfile
from threading import Thread
import unittest

from agents.analysis_accounts import Accounts, ACCOUNT_TTL, SESSION_TTL, snapshot, snapshot_id
from agents.analysis_app import handler, WorkspaceServer


class AccountTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.now = 1000000
        self.store = Accounts(Path(temp.name),"https://preview.example",clock=lambda:self.now)
        self.stamp = 10

    def report(self):
        market = dict(close_ms=self.stamp,bars=[{"close":100}],meeting={"verdict":"WAIT"},models=None)
        return dict(market=market,status="HISTORY",source="BYBIT",symbol="BTCUSDT",asof="fixture",
                    trials_path="/api/trials/fixture")

    def call(self, action, cookie="", **params):
        if action == "save":
            params.setdefault("snapshot_id",snapshot_id(snapshot(self.report())))
        return self.store.handle({"action":action,**params},cookie,self.report)

    def test_save_rechecks_the_reviewed_snapshot_even_for_the_same_close(self):
        account,token = self.call("create")
        payload = dict(action="save",account=account["id"],close_ms=self.stamp)
        with self.assertRaises(ValueError):
            self.store.handle(payload,token,self.report)
        payload["snapshot_id"] = snapshot_id(snapshot(self.report()))
        for change in ({"status":"DELAYED"}, {"trials_path":"/api/trials/other"},
                       {"market":dict(self.report()["market"],models={"decision":"WAIT"})}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.store.handle(payload,token,lambda:dict(self.report(),**change))
        self.assertFalse(self.call("view",token)[0]["history"])
        result,_ = self.store.handle(payload,token,lambda:dict(self.report(),asof="later"))
        self.assertEqual(result["history"][0]["asof"],"later")

    def test_saved_rule_inputs_are_bounded_and_verified_before_save(self):
        owner, token = self.call("create")
        report = self.report()
        report["news"] = {"articles": ["excluded headline"]}
        bars = [dict(close=100+i, low=90+i, high=110+i) for i in range(22)]
        bars[0]["low"] = 1
        bars[-1]["high"] = 1000
        report["market"]["bars"] = bars
        doc = snapshot(report)
        self.assertEqual(doc["rule_inputs"], dict(low_20=91, high_20=130, close_5_ago=116))
        payload = dict(action="save", account=owner["id"], close_ms=self.stamp,
                       snapshot_id=snapshot_id(doc))
        for i, key, value in [(1, "low", 89), (-2, "high", 150), (-6, "close", 117)]:
            with self.subTest(key=key):
                previous = bars[i][key]
                bars[i][key] = value
                with self.assertRaises(ValueError):
                    self.store.handle(payload, token, lambda:report)
                bars[i][key] = previous
        self.assertEqual(self.call("view", token)[0]["history"], [])
        saved, _ = self.store.handle(payload, token, lambda:report)
        self.assertEqual(saved["history"], [doc])
        self.assertNotIn("bars", doc)
        self.assertNotIn("news", doc)
        bars[-6]["close"] = 117
        payload["snapshot_id"] = snapshot_id(snapshot(report))
        self.store.handle(payload, token, lambda:report)
        self.assertEqual(self.call("view", token)[0]["history"], [doc])

    def test_generated_credentials_rotate_are_hashed_and_expire(self):
        account,token = self.call("create")
        for flag in ("Secure","HttpOnly","SameSite=Strict","__Host-","Path=/"):
            self.assertIn(flag,token)
        self.assertNotIn(account["code"].encode(),self.store.path.read_bytes())
        raw = token.split(";")[0].split("=")[1]
        self.assertNotIn(raw.encode(),self.store.path.read_bytes())
        self.assertTrue(self.call("view",token)[0]["signed_in"])
        current,new = self.call("login",code=account["code"])
        self.assertNotIn("code",current)
        self.assertFalse(self.call("view",token)[0]["signed_in"])
        self.now+=SESSION_TTL
        self.assertFalse(self.call("view",new)[0]["signed_in"])
        self.now+=ACCOUNT_TTL-SESSION_TTL
        self.assertFalse(self.call("view",new)[0]["signed_in"])
        with self.assertRaises(PermissionError):
            self.call("login",code=account["code"])

    def test_server_owned_documents_and_account_isolation(self):
        first,a = self.call("create")
        second,b = self.call("create")
        for i in range(2):
            doc,_ = self.call("save",a,account=first["id"],close_ms=self.stamp)
            self.assertEqual(len(doc["history"]),1)
            self.assertFalse(doc["history"][0]["orders_enabled"])
            self.assertEqual(doc["history"][0]["source"],"CSV")
        self.assertFalse(self.call("view",b)[0]["history"])
        with self.assertRaises(ValueError):
            self.call("save",a,account=first["id"],close_ms=9)
        with self.assertRaises(PermissionError):
            self.call("delete",b,account=first["id"])
        with self.assertRaises(ValueError):
            self.call("save",a,account=first["id"],close_ms=self.stamp,meeting="fake")
        self.call("logout",a,account=first["id"])
        self.assertFalse(self.call("view",a)[0]["signed_in"])
        restored,c = self.call("login",code=first["code"])
        self.assertEqual(restored["history"],doc["history"])
        self.call("delete",c,account=first["id"])
        self.assertFalse(self.call("view",c)[0]["signed_in"])
        self.assertEqual(self.call("view",b)[0]["id"],second["id"])
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertFalse(db.execute("SELECT 1 FROM records").fetchone())

    def test_test_plan_receipts_are_serialized_and_never_bill(self):
        first,a = self.call("create")
        owner = first["id"]
        rejected,_ = self.call("decline_test",a,account=owner,version=0)
        self.assertFalse(rejected["premium"] or rejected["charged"])
        def approve(_):
            try:
                return self.call("approve_test",a,account=owner,version=1)[0]
            except ValueError:
                return None
        with ThreadPoolExecutor(2) as pool:
            results=list(filter(None,pool.map(approve,range(2))))
        self.assertEqual(len(results),1)
        self.assertTrue(results[0]["premium"])
        self.assertFalse(results[0]["charged"])
        for i in range(6):
            self.stamp+=1
            self.call("save",a,account=owner,close_ms=self.stamp)
        cancelled,_ = self.call("cancel_test",a,account=owner,version=2)
        self.assertEqual(len(cancelled["history"]),6)
        self.assertFalse(cancelled["premium"] or cancelled["charged"])
        self.assertEqual([r["result"] for r in cancelled["receipts"]],
                         ["cancel_test","approve_test","decline_test"])
        self.stamp+=1
        with self.assertRaises(OverflowError):
            self.call("save",a,account=owner,close_ms=self.stamp)
        self.assertEqual(self.call("view",a)[0]["history"],cancelled["history"])
        with self.assertRaises(ValueError):
            self.call("approve_test",a,account=owner,version=3,amount=100)

    def test_incomplete_or_expired_body_cannot_create_a_profile(self):
        class Reader(handler(self,self.store)):
            timeout = 3
            read_budget = .4

        with WorkspaceServer(("127.0.0.1",0),Reader) as server:
            thread = Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                body = b'{"action":"create"}'
                for finish, expected in ((True,400),(False,408)):
                    with self.subTest(finish=finish), closing(HTTPConnection(
                            *server.server_address,timeout=2)) as client:
                        client.request("POST","/api/sandbox",body,{"Origin":self.store.origin,
                            "Content-Type":"application/json","Content-Length":str(len(body)+1)})
                        if finish:
                            client.sock.shutdown(socket.SHUT_WR)
                        response = client.getresponse()
                        self.assertEqual(response.status,expected)
                        self.assertIsNone(response.getheader("Set-Cookie"))
                        self.assertEqual(response.read(),b"")
                with closing(sqlite3.connect(self.store.path)) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM accounts").fetchone(),(0,))
            finally:
                server.shutdown()
                thread.join(3)

    def test_exact_origin_no_credentials_in_requests_and_bounded_input(self):
        with WorkspaceServer(("127.0.0.1",0),handler(self,self.store)) as server:
            thread = Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                for origin,mime,body,status in [
                    ("https://unrelated.example","application/json",'{"action":"create"}',403),
                    (self.store.origin,"text/plain",'{"action":"create"}',403),
                    (self.store.origin,"application/json","x"*513,413),
                    (self.store.origin,"application/json",'{"action":"pay"}',400),
                    (self.store.origin,"application/json",'{"action":"create"}',200)]:
                    with closing(HTTPConnection(*server.server_address,timeout=5)) as client:
                        client.request("POST","/api/sandbox",body,{"Origin":origin,"Content-Type":mime})
                        res=client.getresponse()
                        self.assertEqual(res.status,status)
                        self.assertEqual(res.getheader("Cache-Control"),"no-store")
                        if status==200:
                            self.assertIn("Secure",res.getheader("Set-Cookie"))
                            self.assertFalse(json.loads(res.read())["charged"])
            finally:
                server.shutdown()
                thread.join(3)
