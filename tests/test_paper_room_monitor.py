from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest

from agents.paper_room_monitor import server
from agents.paper_room_observer import observe
if __package__:
    from .test_paper_room_observer import NOW, market, rss
else:
    from test_paper_room_observer import NOW, market, rss


class MonitorTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.path = Path(workspace.name)/"book.sqlite"
        self.initial = observe(self.path, provider="bybit", market_fetch=lambda _:market(),
                               news_fetch=rss, clock=lambda:NOW)["snapshot"]
        self.now = NOW.timestamp()
        self.httpd, self.token = server(self.path,clock=lambda:self.now)
        self.thread = Thread(target=self.httpd.serve_forever,daemon=True)
        self.thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.thread.join,5)
        self.addCleanup(self.httpd.shutdown)

    def request(self,path="/api/room",verb="GET",**extra):
        conn = HTTPConnection(*self.httpd.server_address,timeout=3)
        try:
            headers = {"Authorization":"Bearer "+self.token,**extra}
            conn.request(verb,path,headers=headers)
            response = conn.getresponse()
            return response.status,response.headers,response.read()
        finally:
            conn.close()

    def test_loopback_only_and_no_token_in_static_files(self):
        self.assertEqual(self.httpd.server_address[0],"127.0.0.1")
        for path in ("/","/room.css","/room.js"):
            code,headers,body = self.request(path)
            self.assertEqual(code,200)
            self.assertNotIn(self.token.encode(),body)
            self.assertIn("frame-ancestors 'none'",headers["Content-Security-Policy"])
            self.assertEqual(headers["Cache-Control"],"no-store")

    def test_refuse_other_hosts_origins_methods_and_paths(self):
        for headers,code in [({"Host":"other.invalid"},403),
                             ({"Origin":"https://other.invalid"},403),
                             ({"Authorization":""},401),({"Authorization":"Bearer old"},401)]:
            self.assertEqual(self.request(**headers)[0],code)
        self.assertEqual(self.request("/book.sqlite")[0],404)
        self.assertEqual(self.request("/api/room?token="+self.token)[0],404)
        self.assertEqual(self.request(verb="POST")[0],501)

    def test_reconciled_decision_matches_ledger_and_expires(self):
        original = self.path.read_bytes()
        status,headers,body = self.request()
        self.assertEqual(status,200)
        data = json.loads(body)
        self.assertFalse(data["stale"])
        self.assertFalse(data["orders_enabled"])
        self.assertEqual(data["monitor"]["latest"],self.initial["latest"])
        self.assertEqual(data["summary"],self.initial["summary"])
        self.assertEqual(len(data["monitor"]["candles"]),48)
        self.now += 290
        self.assertTrue(json.loads(self.request()[2])["stale"])
        self.assertEqual(self.path.read_bytes(),original)

    def test_clock_fault_or_unreadable_storage_hides_results(self):
        self.now -= 1
        self.assertEqual(self.request()[0],503)
        self.now += 1
        self.path.write_bytes(b"invalid")
        code,_,body = self.request()
        self.assertEqual(code,503)
        self.assertEqual(body,b"")
