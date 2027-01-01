"""No outbound requests, production credentials or payment methods."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
import socket
import sqlite3
import tempfile
from threading import Event, Thread, current_thread
import unittest
from unittest.mock import Mock, call, patch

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

    def test_saved_trial_window_is_bounded_and_survives_restart_without_replacement(self):
        member,cookie = self.call("create")
        scope = dict(bars=10000,first_timestamp_ms=1700000100000,last_timestamp_ms=1702999800000,
                     desktop=dict(input_bars=105120,excluded_bars=95120,timestamp_unit="seconds"))
        report = dict(self.report(),history=dict(scope,path="private-source",
                      desktop=dict(scope["desktop"],debug="private-source")))
        doc = snapshot(report)
        self.assertEqual(doc["trial_window"],scope)
        self.assertNotIn("private-source",json.dumps(doc))
        payload = dict(action="save",account=member["id"],close_ms=self.stamp,snapshot_id=snapshot_id(doc))
        first,_ = self.store.handle(payload,cookie,lambda:report)
        self.assertEqual(first["record_snapshots"],{str(self.stamp):snapshot_id(doc)})
        self.assertNotIn("record_snapshots",first["history"][0])
        self.assertNotIn("save_conflict",first)
        reopened = Accounts(self.store.path.parent,self.store.origin,clock=lambda:self.now)
        report["asof"] = "new request time"
        self.assertEqual(reopened.handle(payload,cookie,lambda:report)[0],first)
        report["history"]["desktop"].update(input_bars=10001,excluded_bars=1)
        self.assertEqual(doc["trial_window"],scope)
        with self.assertRaises(ValueError):
            reopened.handle(payload,cookie,lambda:report)
        payload["snapshot_id"] = snapshot_id(snapshot(report))
        second,_ = reopened.handle(payload,cookie,lambda:report)
        self.assertEqual(second,dict(first,save_conflict=True))
        self.assertEqual(reopened.handle({"action":"view"},cookie,lambda:report)[0],first)

    def test_two_different_saves_at_one_close_report_one_conflict_and_preserve_the_winner(self):
        account,cookie = self.call("create")
        def save(value):
            report = self.report()
            report["market"]["bars"][-1]["close"] = value
            sid = snapshot_id(snapshot(report))
            result,_ = self.store.handle(dict(action="save",account=account["id"],
                                              close_ms=self.stamp,snapshot_id=sid),cookie,lambda:report)
            return result
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(save,[100,101]))
        self.assertEqual(sum(bool(r.get("save_conflict")) for r in results),1)
        kept = self.call("view",cookie)[0]
        self.assertEqual(len(kept["history"]),1)
        for value,row in zip([100,101],results):
            self.assertEqual(row["record_keys"],kept["record_keys"])
            self.assertEqual(row["history"],kept["history"])
            self.assertEqual(bool(row.get("save_conflict")),value!=kept["history"][0]["close"])
        other,session = self.call("create")
        self.assertEqual(other["record_snapshots"],{})
        self.assertEqual(self.call("view",session)[0]["record_snapshots"],{})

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

    def test_session_check_is_minimal_read_only_and_does_not_renew(self):
        owner,cookie = self.call("create")
        saved,_ = self.call("save",cookie,account=owner["id"],close_ms=self.stamp)
        end = self.now+SESSION_TTL
        self.assertEqual(owner["session_expires"],end)
        self.assertEqual(owner["session_remaining_ms"],SESSION_TTL*1000)
        self.now = end-1.25
        query = {"action":"check_session","account":owner["id"]}
        before = self.store.path.read_bytes()
        result,header = self.store.handle(query,cookie,lambda:self.fail("read market"))
        self.assertIsNone(header)
        self.assertEqual(result,dict(sandbox=True,charged=False,signed_in=True,
                                     archive_revision=saved["archive_revision"],
                                     session_expires=end,session_remaining_ms=1250))
        self.assertEqual(self.store.path.read_bytes(),before)
        self.assertEqual(self.call("view",cookie)[0]["session_remaining_ms"],1250)
        self.now = end
        with self.assertRaises(PermissionError):
            self.call("check_session",cookie,account=owner["id"])

    def test_late_signed_out_view_does_not_clear_a_newer_login_cookie(self):
        account,stale = self.call("create")
        _,fresh = self.call("login",code=account["code"])
        for header in ("",stale):
            result,change = self.call("view",header)
            self.assertFalse(result["signed_in"])
            self.assertIsNone(change)
        self.assertIn("Max-Age=0",self.call("logout",fresh,account=account["id"])[1])

    def test_archive_revision_tracks_replacement_plan_and_only_the_current_owner(self):
        owner,cookie = self.call("create")
        who = dict(account=owner["id"])
        def check(expected):
            reply,change = self.call("check_session",cookie,**who)
            revision = reply["archive_revision"]
            self.assertRegex(revision,r"^[0-9a-f]{64}$")
            self.assertEqual(revision,expected["archive_revision"])
            self.assertIsNone(change)
            return revision
        initial = check(owner)
        first,_ = self.call("save",cookie,close_ms=self.stamp,**who)
        original = check(first)
        self.assertNotEqual(initial,original)
        self.populated()
        duplicate,_ = self.call("save",cookie,close_ms=self.stamp,**who)
        self.assertEqual(check(duplicate),original)
        key = first["record_keys"][str(self.stamp)]
        empty,_ = self.call("remove_record",cookie,close_ms=self.stamp,record_key=key,**who)
        self.assertNotEqual(check(empty),original)
        second,_ = self.call("save",cookie,close_ms=self.stamp,**who)
        self.assertEqual(first["history"],second["history"])
        replacement = check(second)
        self.assertNotEqual(replacement,original)
        declined,_ = self.call("decline_test",cookie,version=0,**who)
        self.assertNotEqual(check(declined),replacement)
        self.assertNotIn("archive_revision",json.dumps(declined["history"]))

    def populated(self):
        profile,cookie = self.call("create")
        self.call("approve_test",cookie,account=profile["id"],version=0)
        self.call("save",cookie,account=profile["id"],close_ms=self.stamp)
        return profile,cookie

    def owners(self):
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(),[])
            return [sorted(row[0] for row in db.execute(f"SELECT {field} FROM {table}"))
                    for table,field in (("accounts","id"),("records","owner"),("receipts","owner"))]

    def sweep(self):
        stop = Mock()
        stop.wait.side_effect = [False,True]
        self.store._maintain(stop)
        self.assertEqual(stop.wait.call_args_list,[call(300),call(300)])

    def test_startup_removes_only_expired_profile_and_both_dependent_tables(self):
        old,_ = self.populated()
        self.now = old["expires"]-1
        # Login does not extend the 7-day deadline.
        _,late = self.call("login",code=old["code"])
        current,token = self.populated()
        kept = self.call("view",token)[0]
        self.sweep()
        self.assertEqual(self.owners(),[sorted([old["id"],current["id"]])]*3)
        self.now += 1
        self.store = Accounts(self.store.path.parent,self.store.origin,clock=lambda:self.now)
        self.assertEqual(self.owners(),[[current["id"]]]*3)
        self.assertFalse(self.call("view",late)[0]["signed_in"])
        self.assertEqual(self.call("view",token)[0],dict(kept,session_remaining_ms=SESSION_TTL*1000-1000))

    def test_idle_session_expiry_keeps_trial_data_and_respects_relogin(self):
        first,token = self.populated()
        second,_ = self.populated()
        self.now += SESSION_TTL-1
        _,fresh = self.call("login",code=second["code"])
        self.now += 1
        self.sweep()
        self.assertEqual(self.owners(),[sorted([first["id"],second["id"]])]*3)
        with closing(sqlite3.connect(self.store.path)) as db:
            row = db.execute("SELECT session,expires FROM accounts WHERE id=?",(first["id"],)).fetchone()
            self.assertEqual(row,(None,0))
        self.assertFalse(self.call("view",token)[0]["signed_in"])
        self.assertTrue(self.call("view",fresh)[0]["signed_in"])
        restored,_ = self.call("login",code=first["code"])
        self.assertEqual(len(restored["history"]),1)
        self.assertTrue(restored["premium"])
        self.now = first["expires"]
        self.sweep()
        self.assertEqual(self.owners(),[[],[],[]])

    def test_locked_sweep_retries_without_account_traffic(self):
        old,_ = self.populated()
        self.now = old["expires"]
        with closing(sqlite3.connect(self.store.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            def ticks():
                yield False
                self.assertEqual(self.owners(),[[old["id"]]]*3)
                db.rollback()
                yield False
                yield True
            stop = Mock()
            stop.wait.side_effect = ticks()
            with self.assertLogs(level="WARNING") as logs:
                self.store._maintain(stop)
            self.assertEqual(stop.wait.call_args_list,[call(300),call(60),call(300)])
            self.assertEqual(len(logs.output),1)
            self.assertNotIn(old["id"],logs.output[0])
            self.assertNotIn(str(self.store.path),logs.output[0])
        self.assertEqual(self.owners(),[[],[],[]])

    def test_maintenance_runs_without_http_requests_and_joins_on_shutdown(self):
        old,_ = self.populated()
        self.now = old["expires"]
        ran = Event()
        workers = set()
        def clock():
            workers.add(current_thread())
            ran.set()
            return self.now
        self.store.clock = clock
        with patch("agents.analysis_accounts.SWEEP_INTERVAL",.01), self.store.maintenance():
            self.assertTrue(ran.wait(3))
        self.assertEqual(len(workers),1)
        self.assertFalse(workers.pop().is_alive())
        self.assertEqual(self.owners(),[[],[],[]])

    def test_unavailable_store_is_not_recreated(self):
        self.store.path.unlink()
        stop = Mock()
        stop.wait.side_effect = [False,True]
        with self.assertLogs(level="WARNING"):
            self.store._maintain(stop)
        with self.assertRaises(sqlite3.Error):
            self.call("view")
        self.assertFalse(self.store.path.exists())

    def test_mid_delete_error_rolls_back_then_retries_without_partial_history(self):
        old,_ = self.populated()
        self.now = old["expires"]
        with closing(sqlite3.connect(self.store.path)) as db,db:
            db.execute("""CREATE TRIGGER interrupt AFTER DELETE ON accounts
                          BEGIN SELECT RAISE(ABORT,'forced failure'); END""")
        stop = Mock()
        stop.wait.side_effect = [False,True]
        with self.assertLogs(level="WARNING"):
            self.store._maintain(stop)
        self.assertEqual(self.owners(),[[old["id"]]]*3)
        with closing(sqlite3.connect(self.store.path)) as db,db:
            db.execute("DROP TRIGGER interrupt")
        self.sweep()
        self.assertEqual(self.owners(),[[],[],[]])

    def test_access_deadline_cannot_outlive_the_trial(self):
        owner,cookie = self.call("create")
        self.now += ACCOUNT_TTL-2
        signed,other = self.call("login",code=owner["code"])
        self.assertEqual(signed["session_expires"],owner["expires"])
        self.assertEqual(signed["session_remaining_ms"],2000)
        self.now += 2
        with self.assertRaises(PermissionError):
            self.call("check_session",other,account=owner["id"])
        self.assertFalse(self.call("view",other)[0]["signed_in"])

    def test_research_profile_needs_both_offers_and_explicit_new_signup(self):
        self.assertNotIn("research_days",self.call("view")[0])
        with self.assertRaises(PermissionError):
            self.call("create_research")
        self.store = Accounts(self.store.path.parent,self.store.origin,clock=lambda:self.now,offer_research=True)
        self.assertEqual(self.call("view")[0]["research_days"],90)
        trial,trial_cookie = self.call("create")
        self.assertEqual(trial["expires"],self.now+7*86400)
        with self.assertRaises(PermissionError):
            self.call("create_research",trial_cookie)
        for action in ("create","create_research","login","approve_test"):
            with self.assertRaises(ValueError):
                self.call(action,trial_cookie,retention_days=90)
        with self.assertRaises(ValueError):
            self.call("create_research",account=trial["id"])
        member,cookie = self.call("create_research")
        self.assertFalse(member["charged"] or member["premium"])
        self.assertEqual((member["expires"],member["retention_days"]),(self.now+90*86400,90))
        self.assertEqual(member["session_expires"],self.now+SESSION_TTL)
        self.assertNotEqual(member["id"],trial["id"])
        self.call("save",cookie,account=member["id"],close_ms=self.stamp)
        self.call("approve_test",cookie,account=member["id"],version=0)
        self.now += SESSION_TTL
        self.assertFalse(self.call("view",cookie)[0]["signed_in"])
        self.now = trial["expires"]
        self.store = Accounts(self.store.path.parent,self.store.origin,clock=lambda:self.now)
        self.assertNotIn("research_days",self.call("view")[0])
        self.assertEqual(self.owners(),[[member["id"]]]*3)
        with self.assertRaises(PermissionError):
            self.call("login",code=trial["code"])
        self.now = member["expires"]-1
        restored,late = self.call("login",code=member["code"])
        self.assertEqual(len(restored["history"]),1)
        self.assertEqual(restored["session_remaining_ms"],1000)
        self.assertEqual(restored["session_expires"],member["expires"])
        self.now += 1
        with self.assertRaises(PermissionError):
            self.call("check_session",late,account=member["id"])
        self.sweep()
        self.assertEqual(self.owners(),[[],[],[]])
        with self.assertRaises(PermissionError):
            self.call("login",code=member["code"])

    def test_legacy_schema_reopens_without_extending_or_changing_old_records(self):
        member,cookie = self.populated()
        before = self.call("view",cookie)[0]
        with closing(sqlite3.connect(self.store.path)) as db, db:
            db.execute("DROP VIEW account_access")
            db.execute("DROP TABLE research_profiles")
        for offer in (True,False,True):
            self.store = Accounts(self.store.path.parent,self.store.origin,clock=lambda:self.now,offer_research=offer)
            self.assertEqual(self.call("view",cookie)[0],before)
        self.now = member["expires"]
        self.sweep()
        self.assertEqual(self.owners(),[[],[],[]])

    def test_research_membership_blocks_old_sweep_and_is_removed_atomically(self):
        self.store = Accounts(self.store.path.parent,self.store.origin,clock=lambda:self.now,offer_research=True)
        member,cookie = self.call("create_research")
        self.call("save",cookie,account=member["id"],close_ms=self.stamp)
        self.now += 8*86400
        with closing(sqlite3.connect(self.store.path)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            with self.assertRaises(sqlite3.IntegrityError), db:
                # Exact cleanup from the pre-research-profile server.
                db.execute("DELETE FROM accounts WHERE created<=?",(self.now-ACCOUNT_TTL,))
            self.assertEqual(db.execute("SELECT owner FROM research_profiles").fetchall(),[(member["id"],)])
            restored,cookie = self.call("login",code=member["code"])
            self.assertEqual(len(restored["history"]),1)
            db.execute("""CREATE TRIGGER fail_cleanup BEFORE DELETE ON accounts
                          BEGIN SELECT RAISE(ABORT,'failed'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                self.call("delete",cookie,account=member["id"])
            self.assertEqual(self.call("view",cookie)[0]["retention_days"],90)
            db.execute("DROP TRIGGER fail_cleanup")
            self.call("delete",cookie,account=member["id"])
            self.assertEqual(db.execute("SELECT count(*) FROM research_profiles").fetchone(),(0,))
        self.assertEqual(self.owners(),[[],[],[]])

    def test_session_must_have_been_issued_and_clock_cannot_predate_creation(self):
        from agents.analysis_team_store import TeamStore
        self.store = Accounts(self.store.path.parent,self.store.origin,clock=lambda:self.now,offer_research=True)
        journal = TeamStore(self.store)
        for action in ("create","create_research"):
            start = self.now
            member,token = self.call(action)
            self.now = start-1
            with self.assertRaises(PermissionError):
                self.call("login",code=member["code"])
            self.now = member["expires"]-1
            _,token = self.call("login",code=member["code"])
            self.now -= 1
            for action in ("view","check_session","delete","logout"):
                with self.assertRaises(PermissionError):
                    self.call(action,token,**({} if action=="view" else dict(account=member["id"])))
            with self.assertRaises(PermissionError):
                journal.watch(token,member["id"])
            with self.assertRaises(PermissionError):
                self.call("login",code=member["code"])
            self.now += 1
            self.assertEqual(journal.watch(token,member["id"])["session_remaining_ms"],1000)
            self.call("delete",token,account=member["id"])

    def test_ambiguous_cookie_cannot_read_or_remove_either_profile(self):
        one,a = self.populated()
        two,b = self.populated()
        both = a.split(";")[0]+"; "+b.split(";")[0]
        with self.assertRaises(PermissionError):
            self.call("view",both)
        with self.assertRaises(PermissionError):
            self.call("delete",both,account=two["id"])
        self.assertEqual(self.owners(),[sorted([one["id"],two["id"]])]*3)

    def test_session_check_rejects_other_accounts_replaced_sessions_and_extra_fields(self):
        owner,cookie = self.call("create")
        second,other = self.call("create")
        with self.assertRaises(ValueError):
            self.call("check_session",cookie,account=owner["id"],code=owner["code"])
        with self.assertRaises(ValueError):
            self.call("check_session",cookie)
        active,new = self.call("login",code=owner["code"])
        for token in ("",cookie,other):
            with self.assertRaises(PermissionError):
                self.call("check_session",token,account=owner["id"])
        self.call("logout",new,account=owner["id"])
        with self.assertRaises(PermissionError):
            self.call("check_session",new,account=owner["id"])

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

    def test_remove_requires_exact_owner_save_and_active_session(self):
        first,a = self.call("create")
        second,b = self.call("create")
        stamp = self.stamp
        saved,_ = self.call("save",a,account=first["id"],close_ms=stamp)
        other,_ = self.call("save",b,account=second["id"],close_ms=stamp)
        key = saved["record_keys"][str(stamp)]
        self.assertNotIn(key,json.dumps(saved["history"]))
        self.assertNotEqual(other["record_keys"],saved["record_keys"])
        self.stamp+=1
        both,_ = self.call("save",a,account=first["id"],close_ms=self.stamp)
        request = dict(account=first["id"],close_ms=stamp,record_key=key)
        with self.assertRaises(PermissionError):
            self.call("remove_record",b,**request)
        with self.assertRaises(ValueError):
            self.call("remove_record",b,**dict(request,account=second["id"]))
        for fields in ({"close_ms":self.stamp},{"close_ms":True},{"close_ms":float(stamp)},
                       {"record_key":None},{"record_key":"invalid"},{"extra":1}):
            with self.subTest(fields=fields),self.assertRaises(ValueError):
                self.call("remove_record",a,**dict(request,**fields))
        self.assertEqual(self.call("view",a)[0],both)
        after,_ = self.call("remove_record",a,**request)
        self.assertEqual(after["history"],both["history"][:1])
        self.assertNotIn(str(stamp),after["record_keys"])
        self.assertEqual(self.call("view",b)[0],other)
        self.now+=SESSION_TTL
        with self.assertRaises(PermissionError):
            self.call("remove_record",a,account=first["id"],close_ms=self.stamp,
                      record_key=after["record_keys"][str(self.stamp)])

    def test_concurrent_removal_and_late_replay_do_not_delete_a_replacement(self):
        first,token = self.call("create")
        target = dict(account=first["id"],close_ms=self.stamp)
        saved,_ = self.call("save",token,**target)
        self.assertEqual(self.call("save",token,**target)[0],saved)
        key = saved["record_keys"][str(self.stamp)]
        def remove(_):
            try:
                return self.call("remove_record",token,record_key=key,**target)[0]
            except ValueError:
                return None
        with ThreadPoolExecutor(2) as pool:
            results = list(filter(None,pool.map(remove,range(2))))
        self.assertEqual(len(results),1)
        self.assertEqual(results[0]["history"],[])
        replacement,_ = self.call("save",token,**target)
        self.assertEqual(replacement["history"],saved["history"])
        self.assertNotEqual(replacement["record_keys"],saved["record_keys"])
        self.assertIsNone(remove(None))
        self.assertEqual(self.call("view",token)[0],replacement)

    def test_existing_records_gain_stable_keys_without_rewriting_documents(self):
        first,token = self.call("create")
        old = '{"close_ms":10, "orders_enabled":false}'
        with closing(sqlite3.connect(self.store.path)) as db,db:
            db.execute("DROP TABLE records")
            db.execute("""CREATE TABLE records(id INTEGER PRIMARY KEY,
                       owner TEXT REFERENCES accounts(id) ON DELETE CASCADE, stamp INTEGER NOT NULL,
                       document TEXT NOT NULL, UNIQUE(owner,stamp))""")
            db.execute("INSERT INTO records(owner,stamp,document) VALUES(?,?,?)",(first["id"],10,old))
        def reopen(_):
            store = Accounts(self.store.path.parent,self.store.origin,clock=lambda:self.now)
            return store.handle({"action":"view"},token,self.report)[0]
        with ThreadPoolExecutor(2) as pool:
            a,b = pool.map(reopen,range(2))
        self.assertEqual(a,b)
        self.assertEqual(a["history"],[json.loads(old)])
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute("SELECT document FROM records").fetchone(),(old,))
        self.call("remove_record",token,account=first["id"],close_ms=10,record_key=a["record_keys"]["10"])
        self.assertEqual(reopen(None)["history"],[])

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
        # A retry does not use another slot, even above the downgraded cap.
        retry,_ = self.call("save",a,account=owner,close_ms=self.stamp)
        self.assertEqual(retry,cancelled)
        self.assertFalse(cancelled["premium"] or cancelled["charged"])
        self.assertEqual([r["result"] for r in cancelled["receipts"]],
                         ["cancel_test","approve_test","decline_test"])
        self.stamp+=1
        with self.assertRaises(OverflowError):
            self.call("save",a,account=owner,close_ms=self.stamp)
        self.assertEqual(self.call("view",a)[0]["history"],cancelled["history"])
        for remaining,doc in zip((5,4),cancelled["history"]):
            stamp = doc["close_ms"]
            current,_ = self.call("remove_record",a,account=owner,close_ms=stamp,
                                  record_key=cancelled["record_keys"][str(stamp)])
            self.assertEqual(len(current["history"]),remaining)
            self.assertEqual(current["receipts"],cancelled["receipts"])
            self.assertEqual(current["version"],cancelled["version"])
            if remaining==5:
                with self.assertRaises(OverflowError):
                    self.call("save",a,account=owner,close_ms=self.stamp)
        self.assertEqual(len(self.call("save",a,account=owner,close_ms=self.stamp)[0]["history"]),5)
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
                        client.request("POST","/api/sandbox",body,{"Origin":origin,"Content-Type":mime,
                                                                 "Accept-Encoding":"gzip, br"})
                        res=client.getresponse()
                        self.assertEqual(res.status,status)
                        self.assertEqual(res.getheader("Cache-Control"),"no-store")
                        self.assertIsNone(res.getheader("Content-Encoding"))
                        if status==200:
                            self.assertIn("Secure",res.getheader("Set-Cookie"))
                            self.assertFalse(json.loads(res.read())["charged"])
            finally:
                server.shutdown()
                thread.join(3)
