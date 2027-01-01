"""Offline Chromium and mobile WebKit regression. See docs/analysis_workspace.md."""
import argparse
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import tempfile
from threading import Thread
from unittest.mock import patch
from urllib.error import HTTPError

from playwright.sync_api import expect, sync_playwright
from analysis_viewport_browser import resize

from agents.analysis_accounts import Accounts
from agents.analysis_app import Research, WorkspaceServer, handler
from agents.analysis_desk_evidence import NAMES
from agents.analysis_observers import ObservationLog
from agents.paper_room_observer import observe
from agents.paper_room_advisors import TRAIN_BARS
from agents.paper_room_daily import DailyModels
from agents.paper_room_forward_votes import record
from agents.historical_ohlcv_quality_v244 import read_history
from test_paper_room_workspace import workspace_seed
from test_paper_room_advisors import forced_panel, history
from test_paper_room_observer import NOW, market, rss
from test_paper_room_seed import okx
from test_paper_room_observation_log import observation, append, failure, journal_fixture


def check_cost_impact(browser, mobile):
    """Real replays with no fills, a single open entry, then resized exposure."""
    for length, expected, label in (
        (300,"NO_FILLS","두 조건 모두 체결이 없습니다"),
        (303,"SAME","체결 시각·방향·수량이 같습니다"),
        (352,"DIFFERENT_QUANTITY","시각 0건 · 방향 0건 · 수량 1건"),
    ):
        # Pad the fixture with complete 350-bar price/volume cycles to
        # retain its tail and meet the web workspace's training minimum.
        bars = history(1750+length)
        for bar in bars if length==300 else bars[:1950]:
            bar["volume"] = 800
        # Exercise the calendar without capturing prices or scoring a future trial.
        day, phase = {300:("2026-12-30","WAITING"), 303:("2027-01-18","TESTING"),
                      352:("2027-02-08","ENDED")}[length]
        asof = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
        with patch("agents.paper_room_trial._now_ms", return_value=int(asof.timestamp()*1000)):
            app = Research(bars,clock=lambda:asof)
        with WorkspaceServer(("127.0.0.1",0),handler(app)) as server:
            thread = Thread(target=server.serve_forever,daemon=True)
            thread.start()
            page = browser.new_page(has_touch=True,is_mobile=mobile,viewport={"width":320,"height":720})
            try:
                page.set_default_timeout(12000)
                if length==352:
                    page.goto(f"http://127.0.0.1:{server.server_port}/#home")
                    expect(page.locator("#summary")).to_contain_text("기본 비용 적용 수익률")
                    for key in ("trial", "fills", "drawdown"):
                        expect(page.locator("#"+key)).to_be_empty()
                    page.locator('#home a[href="#test"]').click()
                    expect(page.locator("#trial")).to_contain_text("과거 CSV")
                    executions = app.trials[0]["executions"]
                    assert executions
                    expect(page.locator("#fills tbody tr")).to_have_count(len(executions))
                else:
                    page.goto(f"http://127.0.0.1:{server.server_port}/#test")
                panel = page.locator("#cost-impact")
                expect(panel).to_contain_text(label)
                registry = page.locator("#filter-registration")
                forward = registry.locator('[data-registration="forward-2027-01"]')
                expect(forward).to_have_attribute("data-state", phase)
                expect(forward).to_contain_text("등록 원본과 소스 31개 일치")
                expect(registry).to_contain_text("평가 2027-01-18 ~ 2027-02-08 미포함 (UTC)")
                if phase=="ENDED":
                    expect(forward).to_contain_text("기간 종료 · 결과 미확인")
                expect(page.locator("#filter-study")).to_be_hidden()
                assert registry.evaluate("n=>n.scrollWidth<=n.clientWidth")
                print("Filter registration 320", "WebKit" if mobile else "Chromium", phase, "OK", flush=True)
                assert panel.locator("th,td,.impact-note").evaluate_all(
                    "nodes=>nodes.every(e=>e.scrollWidth<=e.clientWidth)")
                page.locator("#export").click()
                expect(page.locator("#report-trials")).to_contain_text(label)
                with page.expect_download() as download:
                    page.locator("#json").click()
                report = json.loads(download.value.path().read_bytes())
                impact = report["cost_impact"]
                assert impact["fill_comparison"]==expected
                for key,trial in zip(("base","double_cost"),report["trials"]):
                    summary = trial["summary"]
                    assert bool(summary["open_quantity"])==(length!=300)
                    gross = 0
                    for event in trial["executions"]:
                        if event["status"]=="FILLED":
                            fill = event["fill"]
                            gross += (1 if fill["side"]=="SELL" else -1)*fill["quantity"]*fill["reference_price"]
                    gross += summary["open_quantity"]*bars[-1]["close"]
                    assert abs(impact[key]["gross"]-gross)<1e-8
                    assert abs(impact[key]["net"]-(gross-impact[key]["total"]))<1e-8
            finally:
                page.close()
                server.shutdown()
                thread.join(3)
    check_filter_clock(browser, mobile)


def check_filter_clock(browser, mobile):
    """A rejected clock cannot keep an optional study live or create a new export."""
    from agents import paper_room_filter_trial as filters, paper_room_trial as trial
    from test_paper_room_filter_trial import _parent
    from test_paper_room_trial import page as prices, stamp

    # Independent fixture with a closed 2024 window and synthetic pages only.
    receipt = stamp("2024-09-29") + 1000
    captured = now = datetime.fromtimestamp(receipt/1000, timezone.utc)
    with tempfile.TemporaryDirectory() as temp, patch.object(trial, "_now_ms", return_value=receipt):
        root = Path(temp)
        plan = root/"plan.json"
        digest = trial.register(plan, "2024-09-08")
        protocol = filters.register(plan, digest, root/"protocol.json")
        archive = trial.capture(plan, digest, root/"archive.json", fetch=prices)
        with patch.object(trial, "study", side_effect=_parent), \
                patch.object(trial, "_screens", return_value={"reviewed":["LOW_SAMPLE"]}), \
                patch("agents.paper_room_filter_study._period", return_value=[]):
            app = Research(history(TRAIN_BARS), clock=lambda:now, filter_trial=(root, protocol, archive))
    with WorkspaceServer(("127.0.0.1",0), handler(app)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        page = browser.new_page(has_touch=True, is_mobile=mobile, viewport={"width":320,"height":720})
        try:
            def download():
                with page.expect_download() as saved:
                    page.locator("#json").click()
                return json.loads(saved.value.path().read_bytes())

            page.goto(f"http://127.0.0.1:{server.server_port}/#test")
            study = page.locator("#filter-study")
            expect(study).to_be_visible()
            identity = study.locator("#filter-identity")
            identity.locator("summary").tap()
            values = identity.locator("code").all_text_contents()
            assert len(values) == 4 and identity.evaluate("n=>n.scrollWidth<=n.clientWidth+1")
            page.locator("#export").click()
            frozen = download()
            assert frozen["trials"][0]["filter_study"]["captured_ms"] == receipt
            for key, value in zip(("version", "report", "capture", "input"), values, strict=True):
                field = key+"_sha256"
                assert value == frozen["trials"][0]["filter_study"][field] == frozen["filter_registration"]["artifact"][field]
            assert frozen["trial_digest"] == app.trial_path.split("/")[-1]
            now = captured - timedelta(milliseconds=1)
            page.locator("#refresh").click()
            expect(page.locator("#notice")).to_contain_text("마감 시각과 조회 시각")
            expect(page.locator("#reissue")).to_be_disabled()
            assert download() == frozen
            page.locator('nav [href="#test"]').click()
            expect(page.locator("#filter-registration")).to_contain_text("서버 시각")
            expect(study).to_be_empty()
            expect(study).to_be_hidden()
            expect(page.locator("#cost-impact")).to_be_visible()
            page.locator("#export").click()
            expect(page.locator("#sheet")).to_contain_text("새 보고서 작성을 보류")
            expect(page.locator("#json")).to_be_disabled()
            expect(page.locator("#print")).to_be_disabled()
            now = captured
            with page.expect_response("**"+app.trial_path):
                page.locator("#refresh").click()
            expect(page.locator("#json")).to_be_enabled()
            restored = download()
            assert restored["trial_digest"] == frozen["trial_digest"]
            assert restored["trials"] == frozen["trials"]
            page.locator('nav [href="#test"]').click()
            expect(study).to_be_visible()
            now = captured - timedelta(milliseconds=1)
            page.locator("#refresh").click()
            expect(study).to_be_hidden()
            expect(study).to_be_empty()
            print("Filter clock rollback and recheck 320", "WebKit" if mobile else "Chromium", "OK", flush=True)
        finally:
            page.close()
            server.shutdown()
            thread.join(3)


def check_desktop_history(browser, mobile):
    """A change outside the replay window changes context, not the frozen report."""
    app = Research(history(10000),clock=lambda:NOW)
    app.quality["desktop"] = dict(input_bars=10000,excluded_bars=0,timestamp_unit="seconds")
    with tempfile.TemporaryDirectory() as folder, WorkspaceServer(("127.0.0.1",0),handler(app)) as server:
        accounts = Accounts(Path(folder),f"http://127.0.0.1:{server.server_port}")
        server.RequestHandlerClass = handler(app,accounts)
        thread = Thread(target=server.serve_forever,daemon=True)
        thread.start()
        page = browser.new_page(has_touch=True,is_mobile=mobile,viewport={"width":320,"height":700})
        try:
            page.set_default_timeout(12000)
            page.goto(f"http://127.0.0.1:{server.server_port}/")
            page.locator("#quality summary").click()
            whole = "데스크톱 CSV · 10,000개 봉 검증 · 전체 분석"
            tail = "데스크톱 CSV · 105,120개 봉 검증 · 최근 10,000개 분석 · 앞쪽 95,120개 제외"
            expect(page.locator("#primary-check")).to_contain_text(whole)
            page.locator("#export").click()
            report = page.locator("#report-trials")
            expect(report).to_contain_text(whole)
            profile = page.locator("#profile")
            save = page.get_by_text("현재 분석 저장",exact=True)
            profile.click()
            page.get_by_text("체험 계정 생성",exact=True).click()
            save.click()
            expect(page.locator("#sandbox .archive-match")).to_contain_text("일치하는 회의록")
            expect(save).to_be_disabled()
            page.locator("#close-account").click()
            with app.lock:
                app.quality = dict(app.quality,desktop=dict(input_bars=105120,excluded_bars=95120,timestamp_unit="seconds"))
            page.locator("#refresh").evaluate("button=>button.click()")
            expect(page.locator("#report-state-title")).to_contain_text("CSV 분석 범위")
            expect(report).to_contain_text(whole)
            profile.click()
            expect(save).to_be_disabled()
            expect(page.locator("#account-body")).to_contain_text("보고서와 최신 분석이 일치하는지 확인할 수 없습니다")
            page.locator("#close-account").click()
            page.locator("#reissue").click()
            expect(report).to_contain_text(tail)
            profile.click()
            expect(save).to_be_disabled()
            expect(page.locator("#sandbox .archive-warning")).to_contain_text("다른 분석이 저장돼 있습니다")
            page.locator("#sandbox details summary").click()
            original = page.locator("#sandbox .saved-meeting")
            expect(original).to_contain_text(whole)
            expect(original).not_to_contain_text(tail)
            assert original.evaluate("el=>el.scrollWidth<=el.clientWidth")
            with page.expect_download() as exported:
                original.get_by_text("저장한 회의록 JSON").click()
            saved = json.loads(exported.value.path().read_bytes())
            assert saved["trial_window"]["desktop"]["excluded_bars"]==0
            assert not set(saved).intersection({"record_keys","record_snapshots","history","bars","account","receipts"})
            page.locator("#close-account").click()
            assert report.evaluate("el=>el.scrollWidth<=el.clientWidth")
            page.locator('nav [href="#test"]').click()
            expect(page.locator("#trial")).to_contain_text(tail)
            assert page.evaluate("document.body.scrollWidth<=innerWidth")
        finally:
            page.close()
            server.shutdown()
            thread.join(3)


def safe_insets(page, values=None):
    page.evaluate("""v=>['top','right','bottom','left'].forEach((k,i)=>{
        const style=document.documentElement.style
        if (v) style.setProperty('--safe-'+k,v[i]+'px')
        else style.removeProperty('--safe-'+k)
    })""",values)


def check_modal_rotation(page, dialog):
    original = page.viewport_size
    safe_insets(page,[0,44,34,44])
    resize(page,{"width":667,"height":320})
    assert dialog.evaluate("""el=>{
        const b=el.getBoundingClientRect()
        return b.width>0 && b.height>0 && b.top>=0 && b.bottom<=innerHeight-34 &&
            b.left>=44 && b.right<=innerWidth-44 && el.scrollWidth<=el.clientWidth
    }""")
    safe_insets(page)
    resize(page,original)


def check_preview_startup(browser, app, mobile):
    """A launcher can connect before the account and research engines are ready."""
    with WorkspaceServer(("127.0.0.1", 0), handler(None)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}"
        page = browser.new_page(has_touch=True, is_mobile=mobile, viewport={"width":320,"height":688})
        errors, writes = [], []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("request", lambda req: writes.append(req.method) if req.method == "POST" else None)
        try:
            response = page.goto(url + "/#office")
            assert response.status == 503 and response.headers.get("retry-after") == "3"
            expect(page.locator("h1")).to_contain_text("트레이딩룸을 준비")
            assert page.evaluate("document.body.scrollWidth<=innerWidth")
            assert not writes and not errors
            # An unrelated gateway's 200 is insufficient to reload.
            class Gateway(handler(None)):
                def do_HEAD(self):
                    self.send_response(200)
                    self.end_headers()

            server.RequestHandlerClass = Gateway
            with page.expect_response(lambda r: r.request.method == "HEAD" and r.status == 200):
                page.get_by_role("button", name="지금 다시 확인").tap()
            expect(page.locator("[role=status]")).to_contain_text("/ 12")
            expect(page.locator("h1")).to_contain_text("트레이딩룸을 준비")
            assert not writes and not errors
            server.RequestHandlerClass = handler(app)
            expect(page.locator("#ballots [data-inspect=COMMANDER]")).to_have_count(1, timeout=18000)
            assert page.url == url + "/#office" and not errors, errors
            print("WebKit" if mobile else "Chromium", "startup 503, gateway held, workspace marker and office route restored OK")
        finally:
            page.close()
            server.shutdown()
            thread.join(3)


def check_installation(browser, app, mobile):
    """A fresh origin enforces a synthetic owner cookie on the manifest."""
    requests = []
    probes = []
    state = {"root":"ok"}

    class PrivatePreview(handler(app)):
        def do_HEAD(self):
            probes.append((self.path,state["root"]))
            if state["root"]=="login":
                return self.reply(401)
            if state["root"]=="portal":
                # Successful gateway HTML without the application marker.
                self.send_response(200)
                self.send_header("Content-Type","text/html")
                self.end_headers()
                return
            if state["root"]=="redirect":
                self.send_response(302)
                self.send_header("Location","/login")
                self.end_headers()
                return
            super().do_HEAD()

        def do_GET(self):
            if self.path == "/app.webmanifest":
                authorized = self.headers.get("Cookie") == "owner=fixture"
                requests.append(authorized)
                if not authorized:
                    return self.reply(401)
            if self.path == "/":
                if state["root"] == "disconnect":
                    self.close_connection = True
                    return
                if state["root"] == "login":
                    return self.reply(401,b"login required")
            super().do_GET()

    with WorkspaceServer(("127.0.0.1",0),PrivatePreview) as server:
        thread = Thread(target=server.serve_forever,daemon=True)
        thread.start()
        context = browser.new_context(has_touch=True,is_mobile=mobile,viewport={"width":320,"height":680})
        try:
            url = f"http://127.0.0.1:{server.server_port}/"
            context.add_cookies([dict(name="owner",value="fixture",url=url,httpOnly=True)])
            page = context.new_page()
            page.set_default_timeout(12000)
            errors = []
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.goto(url+"#news")
            page.locator("#news").wait_for()
            assert page.evaluate("""() => new Promise(resolve=>{
                const worker=navigator.serviceWorker
                if (worker.controller) return resolve(true)
                worker.addEventListener('controllerchange',()=>resolve(!!worker.controller),{once:true})
                setTimeout(()=>resolve(false),10000)
            })""")
            assert page.locator('link[rel="manifest"]').get_attribute("crossorigin")=="use-credentials"
            if not mobile:
                info = context.new_cdp_session(page).send("Page.getAppManifest")
                assert requests and all(requests) and not info["errors"]
                manifest = json.loads(info["data"])
                assert manifest["display"]=="standalone" and manifest["start_url"]=="/"
            page.locator("#install").tap()
            guide = page.locator("#guide")
            check_modal_rotation(page,guide)
            assert guide.evaluate("el=>el.scrollWidth<=el.clientWidth")
            assert "소유자 로그인" in guide.inner_text()
            button = page.locator("#install-app")
            status = page.locator("#install-status")
            # Simulated events test application behavior, never an OS installation.
            page.evaluate("""() => {
                window.attempts=0
                window.offerInstall = outcome => {
                    const event=new Event('beforeinstallprompt',{cancelable:true})
                    event.prompt=async ()=>{
                        attempts++
                        if (outcome==='error') throw Error()
                        return {outcome}
                    }
                    return !window.dispatchEvent(event)
                }
            }""")
            for i,(outcome,expected) in enumerate([("dismissed","취소"),("error","열 수 없습니다"),
                                                    ("accepted","요청했습니다")],1):
                assert page.evaluate("v=>offerInstall(v)",outcome)
                button.tap()
                expect(status).to_contain_text(expected)
                assert button.is_hidden() and page.evaluate("attempts")==i
            page.evaluate("window.dispatchEvent(new Event('appinstalled'))")
            expect(status).to_contain_text("설치를 확인")
            assert page.locator("#install-steps").is_hidden()
            page.locator("#close-guide").tap()
            assert guide.is_hidden()
            # Drop the HTTP connection instead of emulating an OS network switch.
            state["root"]="disconnect"
            response = page.reload(wait_until="domcontentloaded")
            assert response.status==503 and response.from_service_worker
            assert response.headers["cache-control"]=="no-store"
            assert "default-src 'none'" in response.headers["content-security-policy"]
            assert "오프라인" in page.locator("body").inner_text()
            policy = response.headers["content-security-policy"]
            assert "unsafe-inline" not in policy and "connect-src 'self'" in policy
            assert "script-src 'nonce-" in policy and "style-src 'nonce-" in policy
            assert not page.locator("script[src], #pages, #sandbox").count()
            expect(page.locator("strong")).to_have_text("SPACE BAR · 시장 뉴스")
            assert page.evaluate("document.body.scrollWidth<=innerWidth")
            assert not page.evaluate("caches.keys()")
            assert not probes
            for mode in ("portal","login","redirect"):
                state["root"]=mode
                page.evaluate("""()=>{
                    for (let i=0;i<3;i++) window.dispatchEvent(new Event('online'))
                }""")
                expect(page.get_by_role("status")).to_contain_text("소유자 로그인")
                assert probes==[("/",mode)],probes
                probes.clear()
                assert page.url.endswith("#news")
            state["root"]="ok"
            page.evaluate("window.dispatchEvent(new Event('online'))")
            page.locator("#news").wait_for()
            assert probes==[("/","ok")]
            page.locator('nav [href="#meeting"]').tap()
            page.locator("#meeting").wait_for()
            state["root"]="disconnect"
            again = page.reload(wait_until="domcontentloaded")
            assert again.status==503 and again.headers["content-security-policy"]!=policy
            expect(page.locator("strong")).to_have_text("SPACE BAR · AI 회의록")
            state["root"]="ok"
            page.get_by_role("link",name="다시 연결").tap()
            page.locator("#meeting").wait_for()
            assert probes==[("/","ok")] and not page.evaluate("caches.keys()")
            state["root"]="login"
            response = page.reload(wait_until="domcontentloaded")
            assert response.status==401 and "login required" in page.locator("body").inner_text()
            assert all(requests) and not errors, errors
        finally:
            context.close()
            server.shutdown()
            thread.join(3)


def check_archive_lock(browser, app, mobile):
    """Use a temporary server clock and accelerated browser time for open dialogs."""
    now = [1800000000]
    with tempfile.TemporaryDirectory() as private, WorkspaceServer(
            ("127.0.0.1",0),handler(app)) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        store = Accounts(Path(private),url.rstrip("/"),clock=lambda:now[0])
        server.RequestHandlerClass = handler(app,store)
        thread = Thread(target=server.serve_forever,daemon=True)
        thread.start()
        context = browser.new_context(has_touch=True,is_mobile=mobile,viewport={"width":320,"height":700})
        try:
            page = context.new_page()
            page.set_default_timeout(12000)
            errors = []
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.clock.install()
            page.goto(url)
            profile = page.locator("#profile")
            profile.tap()
            expect(page.locator("#account-body")).to_contain_text("계정 생성 7일 후")
            expect(page.locator("#account-body")).to_contain_text("5분마다")
            check_modal_rotation(page,page.locator("#sandbox"))
            assert page.locator("#sandbox").evaluate("d=>d.scrollWidth<=d.clientWidth")
            page.get_by_text("체험 계정 생성",exact=True).tap()
            code = page.locator("#new-code").inner_text()
            expect(page.locator("#account-body")).to_contain_text("종료 전에 내려받으세요")
            expect(page.locator("#session-limit")).to_contain_text("세션 종료")
            assert page.locator("#sandbox").evaluate("d=>d.scrollWidth<=d.clientWidth")
            with page.expect_response(lambda r:r.url.endswith("/api/sandbox") and
                                      r.request.post_data_json["action"]=="check_session") as checked:
                page.clock.fast_forward(31000)
            assert checked.value.ok and "history" not in checked.value.json()
            assert page.locator("#new-code").inner_text()==code
            # Another client signs in. No cross-tab notification is available.
            store.handle({"action":"login","code":code},"",app.report)
            page.clock.fast_forward(31000)
            status = page.locator("#account-status")
            expect(status).to_contain_text("잠갔습니다")
            body = page.locator("#account-body")
            assert not body.inner_html() and code not in page.content()
            page.locator("#close-account").tap()
            profile.tap()
            page.locator("#login-code").fill(code)
            page.get_by_text("로그인",exact=True).tap()
            page.get_by_text("현재 분석 저장",exact=True).tap()
            saved = page.locator("#sandbox details summary")
            saved.wait_for()
            page.context.set_offline(True)
            expect(status).to_contain_text("잠갔습니다")
            assert not body.inner_html()
            page.context.set_offline(False)
            page.locator("#close-account").tap()
            # A second client sharing the cookie can commit changes without
            # a BroadcastChannel message. Neither export may use a stale view.
            def other(action, **fields):
                response = context.request.post(url+"api/sandbox",
                    headers={"Origin":url.rstrip("/")},data=dict(action=action,**fields))
                assert response.ok
                return response.json()

            downloads = []
            page.on("download",lambda item:downloads.append(item))
            for label in ("저장한 회의록 JSON","전체 회의록 JSON"):
                profile.tap()
                saved.tap()
                current = other("view")
                stamp = current["history"][0]["close_ms"]
                account = current["id"]
                other("remove_record",account=account,close_ms=stamp,
                      record_key=current["record_keys"][str(stamp)])
                # Replacing exactly the same contents must not revive a deleted save.
                other("save",account=account,close_ms=stamp,
                      snapshot_id=current["record_snapshots"][str(stamp)])
                page.get_by_text(label,exact=True).tap()
                expect(status).to_contain_text("잠갔습니다")
                assert not body.inner_html() and not downloads
                page.locator("#close-account").tap()
            profile.tap()
            saved.wait_for()
            other("approve_test",account=account,version=current["version"])
            page.clock.fast_forward(31000)
            expect(status).to_contain_text("잠갔습니다")
            assert not body.inner_html()
            page.locator("#close-account").tap()
            # The remaining session lifetime is shorter than the next check.
            now[0] += 8*3600-10
            profile.tap()
            saved.wait_for()
            page.clock.fast_forward(11000)
            expect(status).to_contain_text("잠갔습니다")
            assert not body.inner_html()
            now[0] += 11
            page.locator("#close-account").tap()
            profile.tap()
            page.locator("#login-code").wait_for()
            assert not saved.count() and not errors, errors
        finally:
            context.close()
            server.shutdown()
            thread.join(3)


def check_idle_clock(page):
    """An unchanged clock tick must leave the live region alone. Age an article
    across the 24h boundary before the feed or the five-minute bar expires."""
    brief = page.locator("#brief .story")
    expect(brief).to_have_count(3)
    page.evaluate("""() => {
      window.savedNow=Date.now
      window.healthWrites=0
      window.statusObserver=new MutationObserver(rows=>window.healthWrites+=rows.length)
      statusObserver.observe(document.getElementById('health'),{childList:true,subtree:true,characterData:true})
      Date.now=()=>window.savedNow()+125000
    }""")
    try:
        expect(brief).to_have_count(2)
        expect(page.locator("#health")).to_have_text("확정봉 확인")
        page.evaluate("() => {Date.now=window.savedNow}")
        expect(brief).to_have_count(3)
        assert page.evaluate("window.healthWrites")==0
    finally:
        page.evaluate("""() => {
          Date.now=window.savedNow
          statusObserver.disconnect()
          delete window.statusObserver
          delete window.healthWrites
          delete window.savedNow
        }""")


def check_chart_outcome(page, app, original):
    """Match the two delayed opens to the original ballot, including abstentions."""
    response = deepcopy(original)
    book = response["observations"]["bybit"]
    bars = response["market"]["bars"]
    end = book["close_ms"]
    close = end-8*300000
    older,current = book["chart_ballots"]
    issued = (NOW-timedelta(minutes=40)).isoformat()
    observed = (NOW-timedelta(seconds=2)).isoformat()
    ballot = dict(older,close_ms=close,recorded_utc=issued)
    book.update(observations=9,backfilled=0,chart_coverage=dict(bars=9,recovered_close_ms=[]),
                chart_ballots=[ballot,older,current],chart_gaps=[],
                recent_closes=[dict(close_ms=close+i*300000,direct=True) for i in range(9)])
    book["delayed"] = dict(response["observations"]["okx"]["delayed"],first_signal_ms=close-300000)
    decisions = {k:v["decision"] for k,v in ballot["votes"].items()}
    start,stop = bars[-7]["open"],bars[-1]["open"]
    move = stop/start-1
    target = "LONG" if move>.0019 else "SHORT" if move<-.0019 else "WAIT"
    window = dict(start_ms=close+300000,end_ms=end-300000,start_open=start,end_open=stop,
                  target=target,move_pct=100*move)
    details = dict(recorded_utc=issued,observed_utc=observed,decisions=decisions)
    row = dict(close_ms=close,scored=window,training=window,**details)
    f = book["forecasts"]
    f.update(matured=1,last=dict(signal_ms=close-300000,**window,**details),
             window_comparison=dict(changed=0,reversals=0,recent=[row]))
    refresh = page.locator("#refresh")
    jump = page.locator("#jump-scored")
    outcome = page.locator("#candle-outcome")
    def reload_chart():
        with page.expect_response("**/api/analysis"):
            refresh.click()
        expect(refresh).to_be_enabled()
    with patch.object(app,"report",return_value=response):
        reload_chart()
        expect(jump).to_have_text("최근 채점 1건")
        jump.tap()
        expect(page.locator("#candle-values")).to_contain_text("20:20 마감")
        expect(outcome).to_contain_text("시가 20:25")
        expect(outcome).to_contain_text("20:55")
        expect(outcome.locator("p span")).to_have_text(
            [f"시가 20:25 {start:,.2f}",f"→ 20:55 {stop:,.2f} USDT"])
        expect(outcome).to_contain_text("결과 확인 21:00")
        expect(outcome).to_contain_text(f"{100*move:+.4f}%" if move else "0.0000%")
        for name,vote in ballot["votes"].items():
            p = vote["probabilities"]
            loss = sum((value-int(k==target))**2 for k,value in p.items())
            cells = outcome.locator("tbody tr").filter(has_text=name).locator("td")
            expect(cells).to_have_text([f"{100*p[target]:.1f}%",f"{loss:.4f}"])
        page.locator("#later").tap()
        expect(outcome).to_be_hidden()
        jump.press("Enter")
        expect(outcome).to_be_visible()
        # Prices and ballot version stay unchanged while the assessment changes.
        for field,bad in (("start_open",start+1),("end_ms",end),("move_pct",100*move+1)):
            value = window[field]
            window[field] = bad
            reload_chart()
            expect(jump).to_be_hidden()
            expect(page.locator("#jump-proposal")).to_be_visible()
            window[field] = value
        reload_chart()
        expect(jump).to_be_visible()
        row["recorded_utc"] = observed
        reload_chart()
        expect(jump).to_be_hidden()
        expect(page.locator("#chart-counts")).to_be_visible()
    reload_chart()


def check_exclusion_links(page, app, original):
    """The 20:05 gap covers both 19:25 and 20:00 on the seven-bar grid."""
    response = deepcopy(original)
    book = response["observations"]["bybit"]
    end = book["close_ms"]
    close = lambda offset:end-offset*300000
    stamp = lambda offset:(NOW-timedelta(minutes=offset*5)).isoformat()
    gap = dict(close_ms=close(11),failures=1,last_code="MARKET_RATE_LIMITED",
               last_failure_utc=stamp(11),received_utc=stamp(10),
               excluded_signals_ms=[close(19),close(12)])
    older,current = book["chart_ballots"]
    book.update(observations=19,backfilled=1,failures=1,chart_gaps=[gap],
                chart_coverage=dict(bars=20,recovered_close_ms=[close(11)]),
                recent_closes=[dict(close_ms=close(i),direct=i!=11) for i in range(19,-1,-1)],
                chart_ballots=[dict(older,close_ms=close(i),recorded_utc=stamp(i))
                               for i in (19,12)]+[older,current])
    book["delayed"] = dict(response["observations"]["okx"]["delayed"],first_signal_ms=close(20))
    book["forecasts"]["exclusions"]["total"] = 2
    refresh = page.locator("#refresh")
    def reload_chart():
        with page.expect_response("**/api/analysis"):
            refresh.click()
        expect(refresh).to_be_enabled()
    links = page.locator("#candle-links")
    buttons = links.get_by_role("button")
    source = page.locator("#candle-values .bar-source")
    with patch.object(app,"report",return_value=response):
        reload_chart()
        page.locator('[data-hours="1"]').tap()
        page.locator("#jump-recovered").tap()
        expect(links).to_contain_text("채점 제외 2구간")
        expect(buttons).to_have_count(2)
        expect(buttons.first).to_contain_text("19:25 판단 봉")
        expect(buttons.last).to_contain_text("확인 마감 20:40")
        buttons.first.tap()
        expect(page.locator("#candle-time")).to_be_focused()
        expect(page.locator("#period")).to_have_text("3시간 전 대비")
        expect(source).to_have_text("19:25 마감 · 직접 관측")
        expect(links).to_contain_text("시가 비교 19:30 → 20:00 · 확인 마감 20:05")
        expect(page.locator(".candle-scores")).to_have_count(3)
        buttons.first.press("Enter")
        expect(source).to_have_text("20:05 마감 · 사후 복구")
        expect(page.locator(".candle-scores")).to_have_count(0)
        buttons.last.tap()
        expect(source).to_have_text("20:00 마감 · 직접 관측")
        expect(links).to_contain_text("20:05 복구 봉")
        buttons.first.tap()
        expect(buttons).to_have_count(2)
        # A missing overlapping window invalidates navigation, not the chart.
        gap["excluded_signals_ms"].pop()
        reload_chart()
        page.locator("#jump-recovered").tap()
        expect(links).to_be_hidden()
        expect(page.locator("#chart-counts")).to_be_visible()
        page.locator('[data-hours="6"]').tap()
    reload_chart()


def check_refresh_recovery(page, app):
    response = deepcopy(app.report())
    assert not response["pending"]
    response.update(refresh_deferred=["bybit","news","unknown"],refresh_retry_ms=2500)
    notice = page.locator("#notice")
    with patch.object(app,"report",return_value=response):
        page.locator("#refresh").click()
        expect(notice).to_contain_text("서버 갱신 지연 · 뉴스, Bybit 원장")
        expect(notice).not_to_contain_text("unknown")
        expect(page.locator("#health")).to_have_text("확정봉 확인")
        response.update(refresh_deferred=[],refresh_retry_ms=None)
        expect(notice).not_to_contain_text("서버 갱신 지연",timeout=8000)
        expect(page.locator("#health")).to_have_text("확정봉 확인")


def check_source_refresh(browser, app, url):
    """A warm paired chart can miss the early page by polling one second too soon."""
    report = deepcopy(app.report())
    close = report["market"]["close_ms"]
    target = datetime.fromtimestamp(close // 1000, timezone.utc) + timedelta(minutes=5)
    report.update(source="BYBIT", asof=(target-timedelta(seconds=59)).isoformat(),
                  pending=[], refresh_deferred=[], journal_refresh_ms=None, market_waits={},
                  source_coverage=dict(close_ms=close, collecting=False, trades="READY", macro="READY"),
                  source_refresh_ms=62000)
    book = report["observations"]["bybit"]
    book.update(status="CURRENT", close_ms=close)
    page = browser.new_page(service_workers="block")
    calls, errors = [], []
    page.on("request", lambda req: calls.append(req))
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    refresh = page.locator("#refresh")

    def read(ms=None):
        with page.expect_response("**/api/analysis", timeout=6000) as reply:
            if ms is None:
                refresh.evaluate("b=>b.click()")
            else:
                page.clock.fast_forward(ms)
        assert reply.value.ok
        expect(refresh).to_be_enabled()

    def idle(ms):
        count = sum(r.url.endswith("/api/analysis") for r in calls)
        page.clock.fast_forward(ms)
        assert page.evaluate("!document.getElementById('refresh').disabled")
        assert sum(r.url.endswith("/api/analysis") for r in calls) == count

    try:
        page.clock.install(time=NOW)
        page.clock.pause_at(NOW+timedelta(seconds=60))
        with patch.object(app, "report", return_value=report):
            page.goto(url)
            expect(page.locator("#health")).to_have_text("확정봉 확인")
            expect(refresh).to_be_enabled()
            idle(59999)
            # The ordinary one-minute timer arrives at close + 1s. The
            # observer is scheduled at +22s, before which no source data
            # is published. No opt-in hint means no new early poll.
            wait = dict(source="SCHEDULE", reason="POLL_SCHEDULE", remaining_seconds=21)
            report.update(status="DELAYED", asof=(target+timedelta(seconds=1)).isoformat(),
                          market_waits={"bybit":wait})
            del report["source_coverage"], report["source_refresh_ms"]
            book["status"] = "DELAYED"
            read(1)
            idle(20999)
            report["source_refresh_ms"] = 2000
            report["market_waits"]["bybit"] = dict(source="OBSERVER", reason="MARKET_RATE_LIMITED",
                                                    remaining_seconds=120)
            read(1)
            idle(6000)
            report["market_waits"]["bybit"] = wait
            for invalid in ("2000", 1000, 1600, 63001):
                report["source_refresh_ms"] = invalid
                read()
                idle(6000)
            report["source_refresh_ms"] = 2000
            read()
            idle(2499)
            read(1)
            # The exact same successful response cannot cause a fast loop.
            idle(20999)
            report.pop("source_refresh_ms")
            read(1)
        assert not errors, errors
        for r in calls:
            expected = "dashboard" if r.url.endswith("/api/analysis") else None
            assert r.headers.get("x-research-page") == expected
    finally:
        page.close()


def check_journal_refresh(page, app):
    """Only the audit changes. Keep the current meeting and any issued report intact."""
    response = deepcopy(app.report())
    bybit = response["observations"]["bybit"]
    market = response["market"]
    end = market["close_ms"]
    market["model_check"].update(daily=True,overlap=218,recovery=dict(
        previous_ms=end-222*300000,through_ms=end-600000,bars=220,indirect=2,history_overlap=54,
        chart_checked_utc=(NOW-timedelta(seconds=1)).isoformat()))
    for view in (response["market"],response["comparison"]):
        view["observed_utc"] = (NOW-timedelta(seconds=2)).isoformat()
    forecasts = deepcopy(response["observations"]["okx"]["forecasts"])
    bybit.update(status="CURRENT", incident=None, recovery=None, failures=0,
                 forecasts=forecasts, chart_review="MATCHED")
    response["source"] = "BYBIT"
    covered = dict(bars=3,recovered_close_ms=[end-300000])
    bybit["chart_coverage"] = covered
    bybit["failures"] = 2
    gap = dict(close_ms=end-300000,received_utc=(NOW-timedelta(seconds=2)).isoformat(),
               last_failure_utc=(NOW-timedelta(minutes=5)).isoformat(),last_code="MARKET_RATE_LIMITED",failures=2)
    bybit["chart_gaps"] = [gap]
    latest = forecasts["forecast_timing"]["latest"]
    signal = latest["signal_ms"]
    home = page.locator("#ballot-window")
    meeting = page.locator("#model-review .model-window")
    sheet = page.locator("#report-models .model-window")
    matched = "Bybit 예측 기록 21:00:10 · 55봉·AI 회의 일치"
    receipts = page.locator("#home-receipts .receipt-card")
    bybit_card = receipts.filter(has_text="Bybit")
    okx_card = receipts.filter(has_text="OKX")
    refresh = page.locator("#refresh")
    with patch.object(app,"report",return_value=response):
        latest["signal_ms"] -= 300000
        response["journal_refresh_ms"] = 2500
        assert not response["pending"]
        refresh.click()
        expect(home).to_contain_text("이 봉의 기록 대기 중")
        expect(bybit_card).to_contain_text("AI 기록 대기")
        expect(bybit_card.locator("dd").last).to_have_text("—")
        expect(okx_card).to_contain_text("AI 기록 확인")
        expect(okx_card.locator("dd").last).to_have_text("21:00:10")
        # The chart identity is unchanged. A single timer should pick up
        # the new vote without clicking Refresh or replacing the meeting.
        latest["signal_ms"] = signal
        response["journal_refresh_ms"] = None
        panel=market["models"]
        older = dict(close_ms=end-600000,recorded_utc=(NOW-timedelta(minutes=10)).isoformat(),
                     proposal="SHORT",review="CONSENSUS",decision="WAIT",reason="DISAGREEMENT",
                     votes=dict(ATLAS=dict(decision="SHORT",reason="DIRECTIONAL",
                                           probabilities=dict(LONG=.18,WAIT=.21,SHORT=.61)),
                                ORBIT=dict(decision="LONG",reason="DIRECTIONAL",
                                           probabilities=dict(LONG=.6,WAIT=.3,SHORT=.1)),
                                ECHO=dict(decision="WAIT",reason="NEUTRAL_CLASS",
                                          probabilities=dict(LONG=.2,WAIT=.52,SHORT=.28))))
        current = dict(close_ms=end,recorded_utc=forecasts["latest_record_utc"],
                       proposal=market["meeting"]["verdict"],review=market["meeting"]["review"],
                       decision=panel["decision"],reason=panel["reason"],
                       votes={v["agent"]:dict(decision=v["decision"],reason=v["reason"],
                                              probabilities=v["probabilities"]) for v in panel["votes"]})
        bybit["chart_ballots"] = [older,current]
        expect(home).to_contain_text(matched+" · 시세 자료 공유",timeout=10000)
        counts = page.locator("#chart-counts")
        expect(counts).to_have_text("직접 관측 2개 · 복구 1개 · 대조 전 69개")
        page.locator("#jump-recovered").tap()
        expect(page.locator("#candle-time")).to_have_text("2025-01-01 20:50 KST")
        source = page.locator("#candle-values .bar-source")
        ballot = page.locator("#candle-ballot")
        expect(source).to_have_text("20:55 마감 · 사후 복구")
        expect(ballot).to_contain_text("사후 복구한 봉에는 AI 투표가 없습니다.")
        expect(ballot).to_contain_text("요청 실패 2회 · 마지막 실패 20:55:10 (요청 제한)")
        expect(ballot).to_contain_text("가격 복구 확인 2025-01-01 21:00:08 · 마감 후 308.0초")
        expect(ballot.locator(".candle-scores")).to_have_count(0)
        page.locator("#later").tap()
        expect(source).to_have_text("21:00 마감 · 직접 관측")
        expect(ballot).to_contain_text("21:00:10 기록")
        expect(ballot).not_to_contain_text("가격 복구 확인")
        jump = page.locator("#jump-proposal")
        jump.tap()
        expect(source).to_have_text("20:50 마감 · 직접 관측")
        expect(ballot).to_contain_text("규칙 하락 · AI 관망 · 20:50:10 기록")
        expect(ballot).to_contain_text("분석가 의견 충돌")
        expect(ballot).to_contain_text("ATLAS · 하락")
        expect(ballot).to_contain_text("ORBIT · 상승")
        expect(ballot).to_contain_text("ECHO · 관망")
        expect(ballot.locator(".candle-scores strong")).to_have_text(["하락 61.0%","상승 60.0%","중립 52.0%"])
        expect(ballot).to_contain_text("10%p")
        with page.expect_response("**/api/analysis") as check:
            refresh.tap()
        unchanged = check.value.json()["observations"]["bybit"]
        assert unchanged["chart_ballots_unchanged"] and "chart_ballots" not in unchanged
        expect(refresh).to_be_enabled()
        expect(ballot).to_be_visible()
        expect(source).to_have_text("20:50 마감 · 직접 관측")
        expect(ballot).to_contain_text("분석가 의견 충돌")
        page.locator("#dismiss").tap()
        page.locator("#jump-recovered").tap()
        page.locator("#earlier").tap()
        expect(source).to_have_text("20:50 마감 · 직접 관측")
        expect(ballot.locator(".candle-scores strong")).to_have_text(["하락 61.0%","상승 60.0%","중립 52.0%"])
        page.locator("#dismiss").tap()
        check_chart_outcome(page,app,response)
        check_exclusion_links(page,app,response)
        # A retry at the next close is unrelated. Drop only the optional detail.
        original_time = gap["last_failure_utc"]
        gap["last_failure_utc"] = (NOW-timedelta(seconds=10)).isoformat()
        refresh.click()
        expect(refresh).to_be_enabled()
        page.locator("#jump-recovered").tap()
        expect(ballot).to_have_text("사후 복구한 봉에는 AI 투표가 없습니다.")
        expect(jump).to_be_visible()
        page.locator("#dismiss").tap()
        gap["last_failure_utc"] = original_time
        atlas = older["votes"]["ATLAS"]
        original = atlas["probabilities"]
        # Below 50% even though the displayed score rounds up to 50.0%.
        atlas["probabilities"] = dict(LONG=.2,WAIT=.30001,SHORT=.49999)
        refresh.click()
        expect(jump).to_be_hidden()
        expect(counts).to_be_visible()
        atlas["probabilities"] = original
        refresh.click()
        expect(jump).to_be_visible()
        older["decision"] = "SHORT"
        refresh.click()
        expect(jump).to_be_hidden()
        expect(counts).to_be_visible()
        older["decision"] = "WAIT"
        # Reject an inconsistent receipt even if the price snapshot is unchanged.
        bybit["chart_coverage"] = dict(bars=3,recovered_close_ms=[end-600000])
        refresh.click()
        expect(page.locator("#chart-coverage")).to_be_hidden()
        bybit["chart_coverage"] = covered
        refresh.click()
        expect(counts).to_be_visible()
        expect(bybit_card).to_contain_text("차트와 기록 일치")
        expect(bybit_card.locator("dd").last).to_have_text("21:00:10")
        expect(home).to_contain_text("Bybit 원장으로 누적 자료 220봉 복구 · 직접 관측 외 2봉")
        expect(home).to_contain_text("시세 확인 21:00:09 → AI 재검토 21:00:10")
        for selector in ("#primary-check","#pair-method"):
            expect(page.locator(selector)).to_contain_text("모의 원장 시세 재사용 · 관측 21:00:08")
        response["market_waits"] = dict(
            bybit=dict(source="CHART",reason="HTTP_RATE_LIMITED",remaining_seconds=715),
            okx=dict(source="CHART",reason="HTTP_UNAVAILABLE",remaining_seconds=None))
        refresh.click()
        reused = "원장 시세 표시 · 거래소 직접 조회 대기"
        notice = page.locator("#notice")
        expect(notice.locator("strong")).to_have_text(["Bybit 차트 · 요청 제한","OKX 차트 · 거래소 일시 중단"])
        expect(notice.locator(".wait-action")).to_have_text([reused,reused])
        expect(notice.locator(".wait-time").last).to_have_text("자동 요청 중지")
        # A countdown tick must leave the other venue and the receipt evidence intact.
        first = notice.locator(".wait-time").first
        initial = first.inner_text()
        title = notice.locator("strong").first.element_handle()
        peer = notice.locator(".wait-time").last.element_handle()
        expect(first).not_to_have_text(initial)
        assert title.evaluate("el=>el.isConnected") and peer.evaluate("el=>el.isConnected")
        expect(page.locator("#health")).to_have_text("확정봉 확인")
        page.locator('nav [href="#meeting"]').click()
        expect(meeting).to_contain_text(matched)
        expect(meeting).to_contain_text("기존 자료 54봉 · 차트 218봉 대조")
        page.locator("#zone").click()
        expect(meeting).to_contain_text("Bybit 예측 기록 12:00:10")
        expect(meeting).to_contain_text("시세 확인 12:00:09 → AI 재검토 12:00:10")
        page.locator("#zone").click()
        bybit["chart_review"] = "DIFFERENT"
        # Pending jobs and a new RSS collection can arrive while reading a
        # model's reasons. Simulate a poll without moving focus to refresh.
        details = page.locator("#meeting .vote-diagnostics").first
        details.evaluate("d=>{d.open=true;d.querySelector('summary').focus({preventScroll:true})}")
        response["pending"] = ["bybit","news"]
        refresh.evaluate("b=>b.click()")
        expect(meeting).to_contain_text("55봉 또는 AI 회의 불일치")
        assert details.evaluate("d=>d.open && d.contains(document.activeElement)")
        response["pending"] = []
        response["news"]["observed"] = (NOW-timedelta(seconds=1)).isoformat()
        with page.expect_response("**/api/analysis"):
            refresh.evaluate("b=>b.click()")
        expect(refresh).to_be_enabled()
        assert details.evaluate("d=>d.open && d.contains(document.activeElement)")
        page.locator("#export").click()
        expect(sheet).to_contain_text("55봉 또는 AI 회의 불일치")
        waits = page.locator("#report-waits")
        expect(waits.locator(".wait-time")).to_have_text(["약 715초 후 요청 가능","자동 요청 중지"])
        expect(waits.locator(".wait-action")).to_have_text([reused,reused])
        response["market_waits"] = {}
        receipt = page.locator("#report-polls article").filter(has_text="Bybit").locator(".receipt-summary")
        expect(receipt).to_contain_text("차트와 기록 불일치")
        trend = page.locator(".report-chart .trend-coverage")
        expect(trend).to_have_text("종가 73개 · 직접 관측 2개 · 복구 1개 · 대조 전 70개")
        recovery = page.locator(".report-chart .trend-gap")
        expect(recovery).to_contain_text("최근 복구 봉 · 2025-01-01 20:55 마감")
        expect(recovery).to_contain_text("마감 후 308.0초")
        del bybit["chart_coverage"]
        bybit["chart_review"] = "MATCHED"
        refresh.click()
        expect(page.locator("#report-state-title")).to_contain_text("Bybit 모의 원장")
        expect(sheet).to_contain_text("55봉 또는 AI 회의 불일치")
        expect(receipt).to_contain_text("차트와 기록 불일치")
        expect(trend).to_be_visible()
        expect(waits).to_contain_text(reused)
        page.locator("#reissue").click()
        expect(waits).to_be_hidden()
        expect(trend).to_have_count(0)
        expect(recovery).to_have_count(0)
        expect(sheet).to_contain_text(matched)
        expect(receipt).to_contain_text("차트와 기록 일치")
        expect(sheet).to_contain_text("Bybit 원장으로 누적 자료 220봉 복구")
        expect(sheet).to_contain_text("시세 확인 21:00:09 → AI 재검토 21:00:10")
        expect(page.locator("#report-venues")).to_contain_text("모의 원장 시세 재사용 · 관측 21:00:08")
        page.locator('nav [href="#home"]').click()
        forecasts["latest_record_utc"] = (NOW+timedelta(minutes=5)).isoformat()
        refresh.click()
        expect(home).to_contain_text("대조 불가")
        expect(bybit_card).to_contain_text("AI 기록 검증 불가")
        expect(bybit_card.locator("dd").last).to_have_text("—")
        forecasts["latest_record_utc"] = NOW.isoformat()
        refresh.click()
        expect(home).to_contain_text(matched)
        response["market"]["studies"]["points"][0]["rsi14"] = 55.
        refresh.click()
        expect(home).to_contain_text("대조 불가")
        page.locator("#export").click()
        expect(sheet).to_contain_text("대조 불가")
        with page.expect_download() as saved:
            page.locator("#json").click()
        frozen = json.loads(saved.value.path().read_bytes())
        assert "chart_review" not in frozen["observations"]["bybit"]
        assert "chart_coverage" not in frozen["observations"]["bybit"]
        assert "chart_ballots" not in frozen["observations"]["bybit"]
        assert "chart_gaps" not in frozen["observations"]["bybit"]
        page.locator('nav [href="#home"]').click()
    refresh.click()
    expect(home).not_to_contain_text("Bybit 예측")


def check_display_times(browser, app, url, mobile):
    """Missing presentation clocks cannot hide the verified rule meeting."""
    report = deepcopy(app.report())
    report.update(source="BYBIT", journal_refresh_ms=None)
    primary, peer = report["market"], report["comparison"]
    assert report["status"] == "CURRENT" and peer["status"] == "PAIRED"
    # Only a rules-only chart without reused quotes permits absent check
    # times. Keep the server's original 200 bars, votes and risk review.
    primary.update(models=None, model_check=dict(status="UNVERIFIED", used_for_book=False))
    for view in (primary, peer):
        view.pop("observed_utc", None)
    bybit_time, okx_time = primary.pop("checked"), peer.pop("checked")
    viewport = {"width":320, "height":688} if mobile else {"width":1320, "height":880}
    page = browser.new_page(has_touch=True, is_mobile=mobile, viewport=viewport, service_workers="block")
    errors, actions = [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("request", lambda r: actions.append(r.post_data_json["action"])
            if r.url.endswith("/api/desk") else None)
    q = page.locator
    missing = "시각 미상 · 새로고침하세요."

    def read(first=False, *, reconnect=False, retry=False, status="READY"):
        with page.expect_response("**/api/analysis") as response:
            if first:
                page.goto(url)
            elif retry:
                q("#desk-retry").tap()
            elif reconnect:
                # A reconnect refresh can finish while the modal covers the refresh button.
                page.evaluate("window.dispatchEvent(new Event('online'))")
            else:
                q("#refresh").tap()
        assert response.value.ok
        expect(q("#refresh")).to_be_enabled()
        body = response.value.json()
        assert body["paper_only"] and not body["orders_enabled"] and body["desk"]["status"] == status
        return body

    try:
        with patch.object(app, "report", return_value=report):
            body = read(first=True)
            rows = body["desk"]["rows"]
            assert set(rows) == set(NAMES) and len(rows) == 7
            expect(q("#health.good")).to_have_text("확정봉 확인")
            expect(q("#loading")).to_be_hidden()
            expect(q("#agents details")).to_have_count(6)
            q("#quality summary").tap()
            expect(q("#primary-check")).to_contain_text("확인 "+missing)
            expect(q("#pair-method")).to_contain_text("OKX 확인 "+missing)
            q("#ballots [data-inspect=COMMANDER]").tap()
            expect(q("#desk-login")).to_be_visible()
            expect(q("#desk-meta")).to_contain_text("마지막 분석 "+missing)
            for name in NAMES:
                q("#desk-name").select_option(name)
                expect(q("#desk-content .desk-heading")).to_contain_text(name)
                expect(q("#desk-content .desk-values dd")).to_have_count(len(rows[name]["metrics"]))
                for key in ("result", "evidence", "counter", "risk"):
                    expect(q("#desk-content")).to_contain_text(rows[name][key])
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            q("#desk-close").tap()

            # Only the independent evidence audit fails. Neither the candle
            # snapshot nor the (absent) display clock changes on recovery.
            home = q("#agents details[data-agent=ATLAS]")
            home.locator("summary").tap()
            home.locator(".inspect").tap()
            for tab in ("detail", "compare"):
                if tab == "compare":
                    q("#desk-tabs [value=compare]").tap()
                with patch("agents.analysis_app.inspect_market", side_effect=ValueError):
                    failed = read(reconnect=True, status="ERROR")
                assert failed["snapshot_id"] == body["snapshot_id"] and not failed["desk"]["rows"]
                assert failed["desk"]["checked"] is body["desk"]["checked"] is None
                expect(q("#desk-state")).to_have_text("분석 오류")
                expect(q("#desk-notice")).to_contain_text("분석 근거를 검증하지 못했습니다")
                expect(q("#desk-notice")).not_to_contain_text("근거는 바로")
                expect(q("#desk-notice")).to_contain_text("다시 확인")
                expect(q("#desk-content .desk-values, #desk-content .desk-compare")).to_have_count(0)
                for name in NAMES[:-1]:
                    expect(q(f"#agents [data-agent={name}]")).not_to_contain_text(rows[name]["counter"])
                restored = read(reconnect=tab=="detail", retry=tab=="compare")
                assert restored["snapshot_id"] == body["snapshot_id"] and restored["desk"]["rows"] == rows
                expect(q("#desk-state")).to_have_text("분석 완료")
                expect(q("#desk-notice")).not_to_contain_text("검증하지 못했습니다")
                expect(q("#desk-content")).to_contain_text(rows["ATLAS"]["evidence"])
                if tab == "compare":
                    expect(q("#desk-content .desk-compare")).to_have_count(7)
                else:
                    expect(q("#desk-content .desk-values dd")).to_have_count(len(rows["ATLAS"]["metrics"]))
                for name in NAMES[:-1]:
                    expect(q(f"#agents [data-agent={name}]")).to_contain_text(rows[name]["counter"])
                assert home.evaluate("el=>el.open")
            q("#desk-close").tap()
            home.locator("summary").tap()
            print("Same-snapshot desk audit failure and recovery, inline evidence, detail and comparison OK")

            # A changed display clock alone does not change the snapshot.
            # A truthy malformed value is also copied into the public desk.
            primary["checked"], peer["checked"] = "bad-clock", okx_time
            assert read()["snapshot_id"] == body["snapshot_id"]
            expect(q("#pair-method")).to_contain_text("OKX 확인 21:00")
            expect(q("#primary-check")).to_contain_text("확인 "+missing)
            q("#agents details").first.locator("summary").tap()
            q("#agents .inspect").first.tap()
            expect(q("#desk-state")).to_have_text("분석 완료")
            expect(q("#desk-meta")).to_contain_text("마지막 분석 "+missing)
            expect(q("#desk-content")).to_contain_text(rows["ATLAS"]["evidence"])
            q("#desk-close").tap()
            primary["checked"], peer["checked"] = bybit_time, None
            assert read()["snapshot_id"] == body["snapshot_id"]
            expect(q("#primary-check")).to_contain_text("확인 21:00")
            expect(q("#pair-method")).to_contain_text("OKX 확인 "+missing)
            peer["checked"] = okx_time
            assert read()["snapshot_id"] == body["snapshot_id"]
            expect(q("#pair-method")).to_contain_text("OKX 확인 21:00")
            expect(q("#quality")).not_to_contain_text(missing)

            # A reused price needs its actual check time even on this chart.
            peer["observed_utc"] = peer.pop("checked")
            read()
            expect(q("#health")).to_have_text("차트 검증 실패")
            expect(q("#notice")).to_contain_text("모의 원장 시세의 관측 시각")
            assert not errors and set(actions) <= {"view"}, (errors, actions)
            print("WebKit 320" if mobile else "Chromium desktop",
                  "missing and malformed display clocks, seven verified desk results, recovery and receipt guard OK")
    finally:
        page.close()


def check_price_comparison(page, app):
    """Only the comparison changes while the chart and issued report stay fixed."""
    response = deepcopy(app.report())
    response["source"] = "BYBIT"
    peer = response["observations"]["okx"]
    peer["chart_reuse_blocker"] = "SHORT_HISTORY"
    check = dict(bars=55, direct=1, backfilled=0, warmup=54, source="PUBLIC",
                 status="DIFFERENT", differences=2, fields=["high","volume"],
                 first_close_ms=peer["close_ms"]-54*300000)
    peer["chart_check"] = check
    evidence = page.locator("#price-checks")
    sheet = page.locator("#report-price-checks")
    refresh = page.locator("#refresh")
    with patch.object(app,"report",return_value=response):
        refresh.click()
        expect(page.locator("#notice")).to_contain_text("OKX 시세 불일치")
        page.locator("#quality summary").tap()
        expect(evidence).to_be_visible()
        expect(evidence).to_contain_text("55봉 중 2개 불일치")
        expect(evidence).to_contain_text("16:30 KST 마감 · 고가, 거래량")
        expect(evidence).to_contain_text("별도 조회 · 직접 관측 1개 · 복구 0개 · 초기 자료 54개")
        expect(evidence).to_contain_text("최소 200봉 필요")
        page.locator("#zone").click()
        expect(evidence).to_contain_text("07:30 UTC")
        page.locator("#zone").click()
        page.locator("#quality summary").tap()
        page.locator("#export").click()
        expect(sheet).to_contain_text("16:30 KST")
        peer["chart_check"] = dict(check,fields=["bad"])
        refresh.click()
        expect(page.locator("#report-state-title")).to_contain_text("OKX 모의 원장")
        expect(sheet).to_contain_text("55봉 중 2개 불일치")
        page.locator("#reissue").click()
        expect(sheet).to_be_hidden()
        peer["chart_check"] = dict(bars=55, direct=1, backfilled=0, warmup=54,
                                   source="PUBLIC", status="MATCHED", differences=0)
        refresh.click()
        expect(page.locator("#report-state-title")).to_contain_text("OKX 모의 원장")
        page.locator("#reissue").click()
        expect(sheet).to_contain_text("55봉 일치")
        page.locator('nav [href="#home"]').click()
        expect(evidence).to_contain_text("55봉 일치")
        peer["status"] = "DELAYED"
        refresh.click()
        expect(evidence).to_have_text("")
    refresh.click()
    expect(refresh).to_be_enabled()


def check_received_chart(page, app):
    """A malformed chart must never replace the previous report or price."""
    original = app.report()
    price = page.locator("#price").inner_text()
    for key in ("market","comparison"):
        early = deepcopy(original)
        early[key]["observed_utc"] = (NOW-timedelta(minutes=5)).isoformat()
        with patch.object(app,"report",return_value=early):
            page.locator("#refresh").click()
            expect(page.locator("#notice")).to_contain_text("모의 원장 시세의 관측 시각")
            assert page.locator("#price").inner_text()==price
        page.locator("#refresh").click()
        page.locator("#health.good").wait_for()
    bad = deepcopy(original)
    bad["market"]["studies"]["points"][0]["rsi14"] = 55.
    with patch.object(app,"report",return_value=bad):
        page.locator("#refresh").click()
        expect(page.locator("#health")).to_have_text("차트 검증 실패")
        expect(page.locator("#notice")).to_contain_text("RSI 또는 ATR")
        expect(page.locator("#jump-ballots")).to_have_text("이전 판단 보기")
        expect(page.locator("#comparison")).to_be_hidden()
        page.locator("#export").click()
        expect(page.locator("#reissue")).to_be_disabled()
        expect(page.locator("#sheet")).to_contain_text("차트 검증 실패 · 이전 자료")
        with page.expect_download() as saved:
            page.locator("#json").click()
        frozen = json.loads(saved.value.path().read_bytes())
        assert frozen["status"]=="UNVERIFIED" and frozen["market"]["studies"]==original["market"]["studies"]
    page.locator("#refresh").click()
    expect(page.locator("#reissue")).to_be_enabled()
    expect(page.locator("#report-state")).to_have_attribute("data-state","changed")
    page.locator("#reissue").click()
    sheet = page.locator("#sheet").inner_text()
    for field,reason in (("rule","판단 봉"),("model","분류 구간"),("check","검산 시각"),
                         ("fit","학습 기준"),("input","모델 입력값"),("recovery","복구 구간"),
                         ("late","재검토의 순서"),("tally","규칙 투표 집계"),("scope","모의 분석 전용"),
                         ("probability","모델 확률과 투표 사유"),("peer","동료 검토"),
                         ("margin","판단 기준과 확률 근거"),("verdict","회의 결론")):
        bad = deepcopy(original)
        view = bad["market"]
        if field=="rule":
            view["meeting"]["analysis"]["last_closed_candle_utc"] = original["asof"]
        elif field=="model":
            view["model_check"]["target"]["end_ms"] += 300000
        elif field=="check":
            view["model_check"]["target"]["checked_utc"] = (NOW-timedelta(minutes=5)).isoformat()
        elif field=="late":
            end = view["close_ms"]
            view["model_check"].update(daily=True,overlap=218,recovery=dict(
                previous_ms=end-222*300000,through_ms=end-600000,bars=220,indirect=2,history_overlap=54,
                chart_checked_utc=(NOW+timedelta(seconds=1)).isoformat()))
        elif field=="recovery":
            end = view["close_ms"]
            view["model_check"].update(daily=True,overlap=219,recovery=dict(
                previous_ms=end-222*300000,through_ms=end-300000,bars=221,indirect=2,history_overlap=54))
        elif field=="input":
            view["models"]["votes"][0]["features"] = [1.,1.,1.]
        elif field=="fit":
            view["models"]["votes"][1]["trained_through_ms"] += 300000
        elif field=="tally":
            view["meeting"]["analysis"]["commander"]["long_votes"] += 1
        elif field=="scope":
            view["meeting"]["analysis"]["orders_enabled"] = True
        elif field=="probability":
            view["models"]["votes"][0]["probabilities"]["LONG"] = 1.1
        elif field=="peer":
            view["models"]["peer_reviews"][0]["support"] = ["ATLAS"]
        elif field=="margin":
            view["model_check"]["diagnostics"]["ORBIT"]["LONG"]["margin_shortfall_pp"] += 1
        elif field=="verdict":
            view["models"].update(decision="LONG",reason="CONFIRMED")
        with patch.object(app,"report",return_value=bad):
            page.locator("#refresh").click()
            expect(page.locator("#notice")).to_contain_text(reason)
            expect(page.locator("#refresh")).to_be_enabled()
            expect(page.locator("#reissue")).to_be_disabled()
            assert page.locator("#sheet").inner_text()==sheet
    with page.expect_download() as saved:
        page.locator("#json").click()
    unchanged = json.loads(saved.value.path().read_bytes())["market"]
    for key in ("meeting","models","model_check"):
        assert unchanged[key]==json.loads(json.dumps(original["market"][key])),key
    for field,value,reason in (("timestamp_ms",0,"5분봉 시각"),("volume",-1,"거래량"),
                               ("close",0,"가격"),("high",1,"가격"),("volume",777,"확정봉의 값이 변경")):
        bad = deepcopy(original)
        bad["market"]["bars"][-1][field] = value
        with patch.object(app,"report",return_value=bad):
            page.locator("#refresh").click()
            expect(page.locator("#notice")).to_contain_text(reason)
            expect(page.locator("#refresh")).to_be_enabled()
            expect(page.locator("#reissue")).to_be_disabled()
            assert page.locator("#sheet").inner_text()==sheet
    page.locator('nav [href="#home"]').click()
    expect(page.locator("#price")).to_have_text(price)
    page.locator("#refresh").click()
    page.locator("#health.good").wait_for()
    expect(page.locator("#ballot-clock")).to_contain_text("확정봉")


def check_csv_interruption(page, app):
    """A server startup CSV must not erase the tab's last live comparison."""
    live = dict(app.report(),source="BYBIT")
    archive = dict(live,market=app.archive,status="HISTORY",observations={},
                   comparison={"status":"PRIMARY_UNAVAILABLE"})
    revised = deepcopy(live)
    # This old volume is outside the meeting inputs and indicator windows.
    revised["market"]["bars"][0]["volume"] += 1
    end = live["market"]["close_ms"]
    def receive(response):
        with patch.object(app,"report",return_value=response):
            with page.expect_response("**/api/analysis"):
                page.locator("#refresh").click()
            expect(page.locator("#refresh")).to_be_enabled()
    def download():
        with page.expect_download() as saved:
            page.locator("#json").click()
        return json.loads(saved.value.path().read_bytes())

    receive(archive)
    expect(page.locator("#health")).to_have_text("과거 데이터")
    receive(archive)
    page.locator("#export").click()
    frozen = download()
    assert frozen["source"]=="CSV" and frozen["status"]=="HISTORY"
    receive(revised)
    expect(page.locator("#notice")).to_contain_text("확정봉의 값이 변경")
    expect(page.locator("#reissue")).to_be_disabled()
    assert frozen["chart_continuity"]==dict(status="CSV_FALLBACK",previous_close_ms=end)
    assert download()==frozen
    receive(dict(archive,status="DELAYED"))
    expect(page.locator("#notice")).to_contain_text("이전보다 오래된 차트")
    expect(page.locator("#reissue")).to_be_disabled()
    receive(dict(revised,status="DELAYED"))
    expect(page.locator("#notice")).to_contain_text("확정봉의 값이 변경")
    receive(live)
    expect(page.locator("#health")).to_have_text("확정봉 확인")
    assert download()==frozen
    page.locator("#reissue").click()
    expect(page.locator("#report-continuity")).to_contain_text("공통 봉 200개 일치")
    assert download()["chart_continuity"]==dict(status="MATCHED",previous_close_ms=end,overlap_bars=200)
    page.locator('nav [href="#home"]').click()
    receive(live)
    expect(page.locator("#chart-continuity")).to_contain_text("공통 봉 200개 일치")
    page.locator("#zone").click()
    expect(page.locator("#chart-continuity")).to_contain_text("UTC")
    page.locator("#zone").click()


def check_chart_reload(original, app):
    """An independent tab must verify the first live response after reload."""
    page = original.context.browser.new_page(viewport=original.viewport_size, has_touch=True,
                                             is_mobile=original.viewport_size["width"]<500)
    page.set_default_timeout(10000)
    key = "space-bar.bybit.BTCUSDT.5m.v1"
    live = app.report()
    end = live["market"]["close_ms"]
    revised = deepcopy(live)
    revised["market"]["bars"][0]["volume"] += 1
    archive = dict(live,market=app.archive,status="HISTORY",observations={},
                   comparison={"status":"PRIMARY_UNAVAILABLE"})
    def load(response):
        with patch.object(app,"report",return_value=response):
            with page.expect_response("**/api/analysis"):
                page.reload()
            expect(page.locator("#refresh")).to_be_enabled()
    def saved():
        return page.evaluate("key=>JSON.parse(sessionStorage.getItem(key))",key)
    try:
        page.goto(original.url)
        expect(page.locator("#health")).to_have_text("확정봉 확인")
        expect(page.locator("#chart-continuity")).to_be_empty()
        load(revised)
        expect(page.locator("#notice")).to_contain_text("확정봉의 값이 변경")
        expect(page.locator("#pages")).to_be_hidden()
        prior = saved()
        assert set(prior)=={"asof_ms","close_ms","hashes"} and prior["close_ms"]==end
        assert len(prior["hashes"])==200 and all(len(d)==64 for d in prior["hashes"])
        assert page.evaluate("key=>localStorage.getItem(key)",key) is None
        load(dict(archive,asof=(NOW-timedelta(seconds=1)).isoformat()))
        expect(page.locator("#notice")).to_contain_text("마감 시각과 조회 시각")
        assert saved()==prior
        load(archive)
        expect(page.locator("#chart-continuity")).to_contain_text("별도 CSV")
        load(dict(archive,status="DELAYED"))
        expect(page.locator("#notice")).to_contain_text("이전보다 오래된 차트")
        assert saved()==prior
        load(live)
        expect(page.locator("#chart-continuity")).to_contain_text("공통 봉 200개 일치")
        expect(page.locator("#chart-continuity")).to_contain_text("다시 열기 전")
        page.locator("#export").click()
        with page.expect_download() as result:
            page.locator("#json").click()
        report = json.loads(result.value.path().read_bytes())
        assert report["chart_continuity"]==dict(status="MATCHED",previous_close_ms=end,
                                               overlap_bars=200,restored=True)
        assert prior["hashes"][0] not in json.dumps(report)
        page.locator('nav [href="#home"]').click()
        page.evaluate("key=>sessionStorage.setItem(key,'{}')",key)
        load(live)
        expect(page.locator("#notice")).to_contain_text("비교 기록을 읽을 수 없어")
        assert saved()==prior
        page.add_init_script("""Object.defineProperty(window,'sessionStorage',{
          get(){throw new DOMException('blocked','SecurityError')}
        })""")
        load(live)
        expect(page.locator("#health")).to_have_text("확정봉 확인")
        expect(page.locator("#notice")).to_contain_text("현재 화면에서만")
        with patch.object(app,"report",return_value=revised):
            page.locator("#refresh").click()
            expect(page.locator("#notice")).to_contain_text("확정봉의 값이 변경")
    finally:
        page.close()


def check_chart_recovery(page, app, clock):
    """Keep the meeting and its incident frozen until explicitly reissued."""
    previous = app.latest
    clock[0] += timedelta(minutes=5)
    revised = market(290)
    revised["result"]["list"][2][5] += 20
    with patch("agents.analysis_app.fetch_public",return_value=revised):
        app.update("market")
    assert app.latest is previous
    page.locator("#refresh").click()
    expect(page.locator("#notice")).to_contain_text("기존 확정봉 값 변경")
    expect(page.locator("#ballot-clock")).to_contain_text("갱신 지연")
    expect(page.locator("#jump-ballots")).to_have_text("이전 판단 보기")
    records = page.locator("#chart-incidents")
    page.locator("#quality").evaluate("el=>el.open=true")
    expect(records).to_contain_text("복구 미확인")
    expect(records).to_contain_text("당시 유지한 봉 마감")
    assert page.evaluate("document.body.scrollWidth<=innerWidth")
    before = records.inner_text()
    page.locator("#zone").click()
    assert before!=records.inner_text()
    page.locator("#zone").click()
    assert before==records.inner_text()
    clock[0] += timedelta(seconds=30)
    with patch("agents.analysis_app.fetch_public",return_value=market(289)):
        app.update("market")
    page.locator("#refresh").click()
    expect(records).to_contain_text("2회 실패")
    expect(records).to_contain_text("최신 확정봉 누락")
    page.locator("#export").click()
    report = page.locator("#report-incidents")
    expect(report).to_contain_text("복구 미확인")
    original = report.inner_text()
    clock[0] += timedelta(seconds=30)
    recovered = market(290)
    recovered["result"]["list"][1][5] = 0  # No current volume for ORBIT.
    with patch("agents.analysis_app.fetch_public",return_value=recovered):
        app.update("market")
    page.locator("#refresh").click()
    page.locator("#health.good").wait_for()
    assert report.inner_text()==original
    expect(page.locator("#report-state-title")).to_contain_text("차트 수집 상태")
    expect(page.locator("#report-state-title")).to_contain_text("시세·분석")
    assert "입력값 없음" not in page.locator("#report-models").inner_text()
    with page.expect_download() as out:
        page.locator("#json").click()
    frozen=json.loads(out.value.path().read_bytes())
    assert frozen["chart_incidents"]["bybit"]["status"]=="OPEN"
    assert frozen["market"]["close_ms"]==previous["close_ms"]
    page.locator("#reissue").click()
    expect(page.locator("#report-state")).to_have_attribute("data-state","fixed")
    expect(report).to_contain_text("재검증 성공")
    expect(report).to_contain_text("복구 봉 마감")
    orbit = page.locator("#report-models .saved-model").nth(1)
    expect(orbit).to_contain_text("입력값 없음")
    assert "중립 " not in orbit.inner_text()
    assert orbit.locator(".vote-explanation").count()==0
    expect(page.locator("#report-models .model-alignment")).to_contain_text("규칙 방향 제안 없음")
    page.locator('nav [href="#meeting"]').click()
    card = page.locator(".model-cards article").nth(1)
    expect(card).to_contain_text("입력값 없음")
    assert card.locator(".model-inputs,.probability,.vote-diagnostics").count()==0
    page.locator('nav [href="#home"]').click()
    expect(records.locator(".recovered")).to_have_count(1)
    assert "복구 미확인" not in page.locator("#notice").inner_text()


def check_home_ballots(page):
    resize(page,{"width":320,"height":740})
    shortcut=page.locator("#jump-ballots")
    expect(shortcut).to_have_text("규칙 상승 · AI 관망")
    shortcut.tap()
    expect(page.locator("#ballot-title")).to_be_focused()
    expect(page.locator("#ballot-clock")).to_contain_text("2025-01-01 21:00 KST")
    expect(page.locator("#ballot-window")).to_contain_text("21:00 → 21:30 KST")
    expect(page.locator("#ballot-window")).to_contain_text("서버 검산 21:00:10 · 시작 10초 후")
    expect(page.locator("#outcome strong")).to_have_text("상승")
    expect(page.locator("#outcome b")).to_have_text("관망")
    expect(page.locator("#outcome")).to_contain_text("모델 간 방향 충돌")
    rows=page.locator("#agents details")
    assert rows.locator(".model-side").all_text_contents()==["하락","관망","상승","—","—","—"]
    expect(rows.locator(".signal")).to_have_count(6)
    atlas=rows.first
    atlas.locator("summary").tap()
    expect(atlas).to_contain_text("MA 50 대비 MA 20 +1.5393%")
    expect(atlas).to_contain_text("반대 ECHO")
    expect(atlas).to_contain_text("확률은 거래 승률이 아닙니다.")
    assert page.evaluate("document.body.scrollWidth<=innerWidth")
    page.locator("#zone").click()
    expect(page.locator("#ballot-clock")).to_contain_text("12:00 UTC")
    expect(page.locator("#ballot-window")).to_contain_text("12:00 → 12:30 UTC")
    expect(atlas.locator(".ballot-detail")).to_be_visible()
    page.locator("#zone").click()
    pulse=rows.nth(3)
    pulse.locator("summary").press("Enter")
    expect(atlas.locator(".ballot-detail")).to_be_hidden()
    expect(pulse.locator(".ballot-detail")).to_contain_text("5개 봉 가격 변화")
    expect(pulse.locator(".ballot-probability")).to_have_count(0)
    pulse.locator("summary").press("Enter")


def check_rotation(page):
    """Keep the chosen candle and controls usable around simulated display cutouts."""
    original = page.viewport_size
    candle = page.locator("#candle")
    values = candle.inner_text()
    for width,height,insets in (
        (390,844,[54,0,34,0]), (851,390,[0,59,21,59]),
        # Insets can change without another viewport resize, e.g. when
        # returning to an already landscape application.
        (851,390,[0,44,21,44]),
        (812,375,[0,0,21,44]), (320,740,[0,0,0,0]),
    ):
        safe_insets(page,insets)
        resize(page,{"width":width,"height":height})
        expect(candle).to_be_visible()
        assert candle.inner_text()==values
        assert page.evaluate("""([top,right,bottom,left])=>{
            const bounds=e=>e.getBoundingClientRect()
            const controls=[...document.querySelectorAll('.bar a,.tools button,#refresh,#ranges button,.legend button')]
            const canvas=document.querySelector('#chart')
            const ratio=Math.min(devicePixelRatio,2)
            return controls.filter(e=>!e.hidden).every(e=>{
                const b=bounds(e)
                return b.left>=left && b.right<=innerWidth-right && b.top+scrollY>=top &&
                    b.width>=24 && (innerWidth>850 || b.height>=44) &&
                    e.scrollWidth<=e.clientWidth && e.scrollHeight<=e.clientHeight+1
            }) && bounds(document.querySelector('main')).left>=left &&
                bounds(document.querySelector('main')).right<=innerWidth-right &&
                parseFloat(getComputedStyle(document.body).paddingBottom)>=bottom &&
                canvas.width===Math.floor(canvas.clientWidth*ratio) &&
                canvas.height===Math.floor(canvas.clientHeight*ratio)
        }""",insets),width
    safe_insets(page)
    resize(page,original)


def check_touch_chart(page):
    resize(page,{"width":320,"height":740})
    chart = page.locator("#chart")
    card = page.locator("#candle")
    stamp = page.locator("#candle-time")
    previous, following = page.locator("#earlier"), page.locator("#later")
    page.locator('[data-hours="1"]').tap()
    chart.tap(position={"x":6,"y":80})
    expect(stamp).to_have_text("2025-01-01 20:00 KST")
    expect(previous).to_be_disabled()
    assert "98.80" in card.inner_text()
    assert page.locator("#tip").is_hidden()
    assert card.evaluate("el=>el.scrollWidth<=el.clientWidth && el.getBoundingClientRect().top>=document.querySelector('#chart').getBoundingClientRect().bottom")
    following.tap()
    expect(stamp).to_have_text("2025-01-01 20:05 KST")
    previous.tap()
    expect(previous).to_be_disabled()
    chart.tap(position={"x":chart.evaluate("el=>el.clientWidth-69"),"y":80})
    expect(stamp).to_have_text("2025-01-01 20:55 KST")
    expect(following).to_be_disabled()
    assert "2,000.00 BTC" in card.inner_text()
    assert "RSI 14" in card.inner_text() and "100.00" in card.inner_text()
    assert "ATR 14" in card.inner_text() and "0.12 USDT" in card.inner_text()
    check_rotation(page)
    page.locator("#dismiss").tap()
    expect(card).to_be_hidden()
    chart.tap(position={"x":55,"y":80})
    expect(card).to_be_visible()
    page.locator("#price").tap()
    expect(card).to_be_hidden()
    chart.tap(position={"x":61,"y":80})
    expect(card).to_be_visible()
    page.locator('[data-hours="6"]').tap()
    expect(card).to_be_hidden()
    assert page.evaluate("document.body.scrollWidth<=innerWidth")


def check_meeting_review(container, scope):
    data = scope["meeting_review"]
    n = sum(data["stops"].values())
    expect(container).to_contain_text(f'{scope["windows"]:,}건 중 방향 제안 {scope["windows"]-n:,}건')
    for i,side in enumerate(("LONG","SHORT")):
        panel = container.locator(".proposal-pair>div").nth(i)
        item = data["proposals"][side]
        rows = []
        for reason in ("CONFIRMED","ZERO_SUPPORT","ONE_SUPPORT","DISAGREEMENT","INCOMPLETE_EVIDENCE"):
            values = [item["reviews"][reason][k] for k in ("LONG","WAIT","SHORT")]
            if sum(values):
                rows.append(values+[sum(values)])
        if not rows:
            expect(panel).to_contain_text("검토할 제안이 없습니다")
            continue
        expect(panel).to_contain_text(f'합의 불가 {item["excluded"]:,}건')
        actual = panel.locator("tbody tr").evaluate_all("""rows=>rows.map(row=>
            [...row.querySelectorAll('td')].map(c=>Number(c.textContent.replaceAll(',',''))))""")
        assert actual==rows
        assert panel.locator("th,td,caption").evaluate_all("cells=>cells.every(c=>c.scrollWidth<=c.clientWidth)")


def check_ballot_table(container, name, agent, *, compact=False):
    table = container.locator(".ballot-results").filter(has_text=name)
    result = agent["vote_outcomes"]
    if result is None:
        expect(table).to_have_count(0)
        return
    expected = []
    for kind in ("LONG","SHORT","NEUTRAL_CLASS","WEAK_LONG","WEAK_SHORT"):
        row = result["rows"][kind]
        values = [row[k] for k in ("LONG","WAIT","SHORT")]
        if not compact or sum(values):
            expected.append(values+[sum(values)])
    actual = table.locator("tbody tr").evaluate_all("""rows=>rows.map(row=>
        [...row.querySelectorAll('td')].filter(c=>c.clientWidth>0).map(c=>Number(c.textContent.replaceAll(',',''))))""")
    assert actual==expected and sum(row[-1] for row in actual)==agent["scored"]
    assert table.locator("th,td").evaluate_all("cells=>cells.every(c=>c.scrollWidth<=c.clientWidth)")


def check_report_layout(page, report):
    prices = report["closes_6h"]
    zone = page.locator("#zone").inner_text()
    tz = timezone(timedelta(hours=9 if zone=="KST" else 0))

    def stamp(index):
        close = report["market"]["close_ms"]-(72-index)*300000
        return datetime.fromtimestamp(close/1000,tz).strftime("%m-%d %H:%M")

    chart = page.locator("#sheet .report-chart")
    label = chart.get_by_role("img").get_attribute("aria-label")
    assert "BTC / USDT · 6시간 종가 추이" in label and "모의 자산" not in label
    assert f'{prices[0]:,.2f} → {prices[-1]:,.2f} USDT' in label
    assert chart.locator(".trend-times span").all_text_contents()==[stamp(0),stamp(72)]
    for key,value in [("최저 종가",min(prices)),("최고 종가",max(prices))]:
        expect(chart.locator(".trend-range")).to_contain_text(
            f'{key} {value:,.2f} · {stamp(prices.index(value))}')
    table = page.get_by_role("table",name="과거 전략 비용 비교")
    assert table.get_by_role("columnheader").all_text_contents()==["지표","기본 비용","비용 2배"]
    assert table.get_by_role("rowheader").all_text_contents()==[
        "순손익","비용 전 손익","총비용","수수료","스프레드","슬리피지","체결",
        "순수익률","최대 낙폭","실현 손익","미실현 손익","청산","체결 거절"]
    impact = report["cost_impact"]
    paths = []
    for i,trial in enumerate(report["trials"]):
        s,amounts = trial["summary"],trial["checks"]["settlement"]
        fills = [e for e in trial["executions"] if e["status"]=="FILLED"]
        paths.append([(e["timestamp_ms"],e["fill"]["side"],e["fill"]["quantity"]) for e in fills])
        part = impact[("base","double_cost")[i]]
        assert part["fills"]==len(fills)
        for k,field in (("fees","fee"),("spread","spread_cost"),("slippage","slippage_cost")):
            assert abs(part[k]-sum(e["fill"][field] for e in fills))<1e-8
        assert abs(part["net"]-amounts["realized"]-amounts["unrealized"])<1e-8
        assert abs(part["gross"]-part["net"]-part["fees"]-part["spread"]-part["slippage"])<1e-8
        cells = table.locator(f"tbody td:nth-child({i+2})").all_text_contents()
        assert cells[:2]==[("+" if part[k]>0 else "")+f'{part[k]:,.4f}' for k in ("net","gross")]
        assert cells[2:6]==[f'{amounts[k]:,.4f}' for k in ("total","fees","spread","slippage")]
        assert cells[6]==f'{len(fills):,}건'
        cells = cells[7:]
        assert cells[:2]==[("+" if s["return_pct"]>0 else "")+f'{s["return_pct"]:,.2f}%',
                           f'{s["max_drawdown_pct"]:,.2f}%']
        assert cells[2:4]==[("+" if amounts[k]>0 else "")+f'{amounts[k]:,.4f}' for k in ("realized","unrealized")]
        assert cells[4:]==[f'{s["closed_trades"]:,}건',f'{s["rejections"]:,}건']
    expected = None
    if len(paths[0])==len(paths[1]):
        expected = {k:sum(a[i]!=b[i] for a,b in zip(*paths))
                    for i,k in enumerate(("time","side","quantity"))}
    assert impact["fill_differences"]==expected
    if [e[:2] for e in paths[0]]!=[e[:2] for e in paths[1]]:
        assert impact["fill_comparison"]=="DIFFERENT_FILLS"
    elif paths[0]!=paths[1]:
        assert impact["fill_comparison"]=="DIFFERENT_QUANTITY"
    else:
        assert impact["fill_comparison"]==("SAME" if paths[0] else "NO_FILLS")
    diff = impact["change"]
    assert abs(diff["net"]-diff["gross"]+diff["total"])<1e-8
    for field in ("net","gross","total"):
        assert diff[field]==impact["double_cost"][field]-impact["base"][field]
    size = page.viewport_size
    for width in (320,390,540,541,1024):
        resize(page,{"width":width,"height":820})
        assert page.locator("#report-trials, #report-trials :is(th,td), #report-ballots :is(th,td), .report-chart, .trend-range, "
                            "#report-journal-news, #report-journal-news .journal-news, "
                            "#report-risk, #report-risk article, #report-venues, #report-polls, "
                            "#report-polls :is(article,.poll-summary,.forecast-clock), "
                            "#report-venues :is(th,td,.recount), #report-delayed, "
                            "#report-delayed :is(article,th,td,.delay-breakdown)").evaluate_all(
            "nodes=>nodes.every(e=>e.scrollWidth<=e.clientWidth)"),width
    resize(page,size)


def check_rejected_exit(page, app):
    """Equity recovered but the daily stop and rejected sale are still active."""
    with tempfile.TemporaryDirectory() as folder:
        paths = observation(Path(folder),"bybit")
        raw = market(2)
        raw["result"]["list"][2][3:6] = [70.,70.,0.]
        append(paths,observe(paths[0],provider="bybit",market_fetch=lambda _:raw,
                             clock=app.clock,news_fetch=rss))
        view = ObservationLog("bybit",*paths).read(app.clock)
    book = view["ledger"]
    assert book["levels"]["daily_stopped"] and book["equity"]>book["levels"]["daily_floor"]
    assert book["pending"]=="SELL" and book["entry"]["rejected_exits"]==1
    with app.lock:
        previous = app.observations["bybit"]
        app.observations["bybit"] = view
    try:
        page.locator('nav [href="#home"]').click()
        page.locator("#refresh").click()
        expect(page.locator("#paper-alert")).to_contain_text("일일 손실 한도 도달 · 청산 대기 · 청산 거절 1회")
        page.locator("#export").click()
        card = page.locator("#report-risk article").filter(has_text="Bybit")
        expect(card).to_contain_text("청산 대기 · 일일 손실 한도 도달")
        expect(card).to_contain_text("복구 봉 1개 · 청산 거절 1회")
        expect(card.locator(".fill-leg")).to_contain_text("시가보다 약 10.000초 늦음")
        expect(card.locator(".fill-leg")).to_contain_text("가격 봉 복구 · 직접 관측 시각 없음")
        assert "가격 봉 수집" not in card.inner_text()
        pending = card.locator(".exit-review.awaiting")
        expect(pending).to_contain_text("모의 청산 대기 · 일일 손실 한도 도달 · 거절 1회")
        expect(pending).to_contain_text("마감 · 복구 봉")
        review = book["entry"]["exit_review"]
        assert pending.locator("dd").all_text_contents()==[
            f'{review["unrealized"]:+,.4f}', f'{review["price_move"]:+,.4f}',
            "미확정", f'{book["costs"]["unrealized"]:+,.4f}']
        expect(card).to_contain_text(f'보유 {book["quantity"]:.6f} BTC')
        expect(card).to_contain_text(f'미실현 손익 {book["costs"]["unrealized"]:+,.4f}')
        expect(card.locator(".risk-limit").first).to_contain_text("중단 유지")
        expect(card.locator(".risk-limit").last).to_contain_text("미작동")
        expect(page.locator("#sheet")).to_contain_text("변동성 한도 이내")
        with page.expect_download() as download:
            page.locator("#json").click()
        assert json.loads(download.value.path().read_bytes())["observations"]["bybit"]["ledger"]==book
        with app.lock:
            app.failed.add("bybit")
        page.locator("#refresh").click()
        expect(page.locator("#report-state-title")).to_contain_text("Bybit 모의 원장")
        expect(card).to_contain_text("청산 거절 1회")
        page.locator("#reissue").click()
        expect(card).to_contain_text("검증된 한도 자료가 없습니다")
        expect(pending).to_have_count(0)
        assert "BTC" not in card.inner_text() and not card.locator(".risk-limit").count()
    finally:
        with app.lock:
            app.failed.discard("bybit")
            app.observations["bybit"] = previous
    page.locator('nav [href="#meeting"]').click()


def check_headline_receipt(page,app):
    response = app.report()
    feed = response["news"]
    row = dict(feed["articles"][0],article_id="a"*64,change="REVISED",
               published_claim_utc=(NOW-timedelta(hours=2)).isoformat(),
               first_seen_utc=(NOW-timedelta(hours=1)).isoformat(),
               observed_at_utc=NOW.isoformat(),title_since_utc=NOW.isoformat())
    feed["articles"] = [row]
    refresh = page.locator("#refresh")
    story = page.locator("#articles details")
    with patch.object(app,"report",return_value=response):
        refresh.tap()
        expect(story.locator("summary b")).to_have_text("제목 변경")
        story.locator("summary").tap()
        expect(story.locator("dd")).to_have_text([
            "2025-01-01 19:00:10 KST","2025-01-01 20:00:10 KST",
            "2025-01-01 21:00:10 KST","2025-01-01 21:00:10 KST"])
        expect(page.locator("#articles img")).to_have_count(0)
        page.locator("#zone").tap()
        expect(story.locator("dd").first).to_have_text("2025-01-01 10:00:10 UTC")
        expect(story.locator("dl")).to_be_visible()
        page.locator("#zone").tap()
        page.locator("#export").click()
        expect(page.locator("#report-news")).to_contain_text("수집 당시 제목 변경 1건")
        row["change"] = "REPEATED"
        row["title_since_utc"] = (NOW-timedelta(minutes=5)).isoformat()
        refresh.tap()
        expect(page.locator("#report-state-title")).to_contain_text("뉴스")
        expect(page.locator("#report-news")).to_contain_text("수집 당시 제목 변경 1건")
        with page.expect_download() as download:
            page.locator("#json").click()
        saved = json.loads(download.value.path().read_bytes())["news"]["articles"][0]
        assert saved["change"]=="REVISED" and saved["title_since_utc"]==NOW.isoformat()
        page.locator('nav [href="#news"]').click()
        expect(story.locator(".story-receipt")).to_contain_text("제목 유지")
        expect(story.locator("dl")).to_be_visible()
        row["first_seen_utc"] = (NOW+timedelta(seconds=1)).isoformat()
        refresh.tap()
        expect(story).to_have_count(0)
        expect(page.locator("#articles .story")).to_have_count(1)


def check_news_risk_mentions(page,app):
    response = app.report()
    feed = response["news"]
    row = dict(feed["articles"][0],article_id="b"*64,change="NEW",assets=[],
               title="Crypto exchange halts withdrawals after hot wallet incident",
               risk_mentions={"WITHDRAWAL_PAUSE":"halts withdrawals","WALLET_INCIDENT":"hot wallet incident"},
               categories=["OTHER_UNCLASSIFIED"],first_seen_utc=NOW.isoformat(),
               observed_at_utc=NOW.isoformat(),title_since_utc=NOW.isoformat())
    feed["articles"] = [row]
    refresh = page.locator("#refresh")
    tabs = page.locator("#topics button")
    story = page.locator("#articles details")
    note = page.locator("#news-risk-note")
    with patch.object(app,"report",return_value=response):
        refresh.tap()
        expect(story.locator(".tags")).to_have_text("출금 중단 언급 · 지갑 사고 언급")
        expect(note).to_be_hidden()
        tabs.nth(2).tap()
        expect(note).to_be_visible()
        expect(page.locator("#news-count")).to_have_text("규제·보안 1건")
        story.locator("summary").tap()
        expect(story.locator(".risk-mentions div")).to_have_text([
            "출금 중단 언급 · “halts withdrawals”","지갑 사고 언급 · “hot wallet incident”"])
        page.locator("#export").click()
        row.update(title="Exchange resumes withdrawals",change="REVISED")
        # Stale evidence or an unknown label cannot put this title in the risk tab.
        row["risk_mentions"] = {"WITHDRAWAL_PAUSE":"halts withdrawals","UNKNOWN":"Exchange"}
        refresh.tap()
        expect(page.locator("#report-state-title")).to_contain_text("뉴스")
        with page.expect_download() as download:
            page.locator("#json").click()
        saved = json.loads(download.value.path().read_bytes())["news"]["articles"][0]
        assert saved["risk_mentions"]["WALLET_INCIDENT"]=="hot wallet incident"
        page.locator('nav [href="#news"]').click()
        expect(story).to_have_count(0)
        tabs.first.tap()
        expect(note).to_be_hidden()
        expect(story.locator(".tags")).to_have_count(0)
        expect(story.locator(".risk-mentions")).to_have_count(0)


def check_news_topics(page,app):
    """A title beyond the general cap belongs in both topics, not the report."""
    response = app.report()
    news = response["news"]
    story = news["articles"][0]
    news["articles"] = [dict(story,title=f"Market {n}",assets=[],categories=[]) for n in range(12)]
    extra = dict(story,title="Bitcoin exchange hack",assets=["BTC"],categories=["EXCHANGE_SECURITY"],
                 source="theblock",published_claim_utc=(NOW-timedelta(hours=23,minutes=59)).isoformat())
    news["topic_articles"] = [extra]
    tabs = page.locator("#topics button")
    selection = page.locator("#news-selection")
    rows = page.locator("#articles .story")
    with patch.object(app,"report",return_value=response):
        page.locator("#refresh").click()
        expect(selection).to_contain_text("전체 12건")
        expect(rows).to_have_count(12)
        for i in (1,2):
            tabs.nth(i).tap()
            expect(rows).to_have_count(1)
            expect(rows).to_contain_text(extra["title"])
            expect(selection).to_contain_text("The Block 1건")
        expect(page.locator("#brief .story")).to_have_count(3)
        expect(page.locator("#brief")).not_to_contain_text(extra["title"])
        page.locator("#export").click()
        expect(page.locator("#report-news")).to_contain_text("전체 목록 기준 · CoinDesk 12건")
        with page.expect_download() as download:
            page.locator("#json").click()
        report = json.loads(download.value.path().read_bytes())
        assert report["news"]["articles"]==news["articles"] and "topic_articles" not in report["news"]
        page.locator('nav [href="#news"]').click()
        page.evaluate("() => {window.wall=Date.now;Date.now=()=>window.wall()+65000}")
        try:
            expect(rows).to_have_count(0)
            expect(selection).to_contain_text("규제·보안 0건")
            expect(page.locator("#news-mix")).to_be_empty()
        finally:
            page.evaluate("() => {Date.now=window.wall;delete window.wall}")
        expect(rows).to_have_count(1)
        tabs.first.tap()
    page.locator("#refresh").click()
    expect(rows).to_have_count(3)


def check_news_report(page):
    def download_report():
        with page.expect_download() as download:
            page.locator("#json").click()
        return json.loads(download.value.path().read_bytes())

    page.get_by_role("button",name="BTC 언급").click()
    # Wall time can advance while a sleeping device pauses performance.now().
    page.evaluate("() => {window.originalWall=Date.now;Date.now=()=>window.originalWall()+305000}")
    expect(page.locator("#news-detail")).to_contain_text("갱신 지연 · 이전 수집")
    expect(page.locator("#news-count")).to_have_text("BTC 언급 1건")
    expect(page.locator("#news-mix")).to_have_text("CoinDesk 1건")
    expect(page.locator("#sources .warning")).to_contain_text("CoinDesk 이전 확인")
    expect(page.locator("#articles .story")).to_have_count(1)
    page.locator("#export").click()
    summary = page.locator("#report-news")
    state = page.locator("#report-state")
    expect(state).to_have_attribute("data-state","fixed")
    expect(page.locator("#sheet")).to_contain_text("보고서 작성 기준")
    assert page.locator("#report-state-detail").inner_text().split(" 기준입니다")[0].split("내보내기는 ")[1] in page.locator("#sheet").inner_text()
    expect(summary).to_contain_text("뉴스 · 갱신 지연 · 2건")
    report = download_report()
    assert report["news_health"]["status"]=="DELAYED"
    assert report["news_health"]["server_status"]=="OK"
    assert report["status"]=="DELAYED" and report["comparison"]["status"]=="EXPIRED"
    assert datetime.fromisoformat(report["display_asof"].replace("Z","+00:00"))-NOW >= timedelta(seconds=305)
    assert [item["source"] for item in report["news"]["articles"]]==["coindesk","theblock"]
    page.evaluate("() => {Date.now=window.originalWall;delete window.originalWall}")
    page.locator("#refresh").click()
    page.locator("#health.good").wait_for()
    expect(state).to_have_attribute("data-state","changed")
    for label in ("시세·분석","뉴스","거래소 비교","OKX 모의 원장"):
        expect(state).to_contain_text(label)
    assert download_report()==report
    page.locator("#reissue").click()
    expect(state).to_have_attribute("data-state","fixed")
    fresh = download_report()
    page.evaluate("() => {window.previousNow=Date.now;Date.now=()=>window.previousNow()+305000}")
    expect(state).to_have_attribute("data-state","changed")
    expect(state).to_contain_text("뉴스")
    assert download_report()==fresh
    page.evaluate("() => {Date.now=window.previousNow;delete window.previousNow}")
    expect(state).to_have_attribute("data-state","fixed")
    expect(summary).to_contain_text("뉴스 · 수집 완료 · 3건")

    page.locator('nav [href="#news"]').click()
    page.locator("#topics button").first.click()
    page.context.set_offline(True)
    expect(page.locator("#health")).to_have_text("연결 끊김")
    expect(page.locator("#sources .warning")).to_contain_text("이전 확인")
    page.locator("#export").click()
    expect(summary).to_contain_text("뉴스 · 연결 확인 대기 · 3건")
    expect(state).to_have_attribute("data-state","unavailable")
    expect(state).to_contain_text("연결 끊김")
    expect(page.locator("#reissue")).to_be_disabled()
    offline = download_report()
    assert offline["news_health"]["status"]=="OFFLINE"
    assert offline["news_health"]["server_status"]=="OK"
    page.context.set_offline(False)
    page.locator("#health.good").wait_for()
    expect(state).to_have_attribute("data-state","changed")
    assert download_report()==offline
    page.locator("#reissue").click()
    expect(state).to_have_attribute("data-state","fixed")
    page.locator('nav [href="#news"]').click()
    expect(page.locator("#articles .story")).to_have_count(3)


def check_resolved_forecast(page, app, paths):
    database,polls,journal,seed = paths
    model = DailyModels.from_history(read_history(seed))
    for step in range(1,14):
        observation(database.parent,"okx",step)
        now = NOW+timedelta(minutes=step*5)
        record(database,polls,journal,model,clock=lambda:now)
    app.update("okx")
    verified = app.observations["okx"]["forecasts"]
    assert verified["matured"]==1 and verified["uncertainty"]["status"]=="AVAILABLE"
    page.locator('nav [href="#home"]').click()
    page.locator('#observation-panel a[href="#paper"]').click()
    page.locator('#paper-venue button[data-venue="okx"]').click()
    page.locator("#refresh").click()
    expect(page.locator("#forward-stamp")).to_contain_text("이전 검산 기록")
    windows = page.locator("#forward-windows")
    times = windows.locator(".window-pair>div")
    expect(windows).to_contain_text("채점한 1구간 중 분류가 달라진 구간 0개")
    expect(times.first).to_contain_text("2025-01-01 12:00 → 12:30")
    expect(times.first).to_contain_text("99.99 → 100.59 USDT")
    expect(times.last).to_contain_text("2025-01-01 12:05 → 12:35")
    expect(times.last).to_contain_text("100.09 → 100.69 USDT")
    expect(windows).to_contain_text("예측 기록 12:00:10")
    expect(windows).to_contain_text("결과 관측 2025-01-01 12:40:10 UTC")
    study = page.locator("#proposal-study")
    expect(study).to_contain_text("이전 검산 기록 · OKX · 중복 제외 평가")
    expected = verified["signal_skill"]["sides"]["LONG"]
    assert expected["scored"]==1
    losses = study.locator("tbody").last.locator("tr")
    assert losses.count()==7
    for i,key in enumerate(("ATLAS","ORBIT","ECHO","mean"),1):
        assert losses.nth(i).locator("td").first.inner_text()==f'{expected["scores"]["forecasts"][key]["brier"]:.6f}'
    assert study.locator("td,th").evaluate_all("cells=>cells.every(c=>c.scrollWidth<=c.clientWidth)")
    study_cells = study.locator("th,td").all_inner_texts()
    trade, = app.observations["okx"]["ledger"]["closed"]["recent"]
    detail = page.locator("#closed-detail")
    entry_review = detail.locator(".entry-review")
    expect(entry_review).to_contain_text("AI 관망 · 모델 간 방향 충돌")
    expect(page.locator("#zone")).to_have_text("UTC")
    expect(entry_review).to_contain_text("규칙 매수 판단 · 2025-01-01 12:00 UTC")
    expect(entry_review.locator(".signal-result")).to_contain_text("매수 제안 · 30분 가격 변화")
    expect(entry_review.locator(".signal-result")).to_contain_text("100.09 → 100.69 USDT · 제안 방향과 일치")
    expect(entry_review.locator(".signal-result")).to_contain_text("결과 관측 2025-01-01 12:40:10 UTC")
    expect(detail).to_contain_text("60분 보유")
    review = trade["exit_review"]
    bridge = detail.locator(".exit-review")
    expect(bridge).to_contain_text("모의 청산 완료 · 보유 기한 도달")
    expect(bridge).to_contain_text("마감 · 직접 관측")
    assert bridge.locator("dd").all_text_contents()==[
        f'{review["unrealized"]:+,.4f}', f'{review["price_move"]:+,.4f}',
        f'−{review["exit_cost"]:,.4f}', f'{trade["net_pnl"]:+,.4f}']
    expect(detail).to_contain_text("진입 판단부터 청산까지 직접 관측")
    expect(detail.locator(".receipt-times")).to_have_count(2)
    for leg in detail.locator(".receipt-times").all():
        expect(leg).to_contain_text("시가보다 약 10.000초 늦음")
        expect(leg).to_contain_text("가격 봉 수집")
    expect(page.locator("#closed-summary")).to_contain_text("이전 검산 기록 · 전체 청산 1건")
    assert f'{trade["net_pnl"]:+,.4f} USDT' in detail.inner_text()
    groups = page.locator("#closed-summary .exit-groups")
    page.locator("#closed-summary summary").tap()
    expect(groups).to_be_visible()
    expect(groups.locator("li")).to_have_count(1)
    expect(groups).to_contain_text("보유 기한 도달")
    expect(groups).to_contain_text("직접 관측")
    expect(groups).to_contain_text(f'{trade["net_pnl"]:+,.4f} USDT')
    grouped_text = groups.text_content()
    scope = page.locator("#rule-scope")
    scores = page.locator("#rule-results")
    table = scores.locator(".rule-table")
    expect(page.locator("#rule-coverage")).to_contain_text("이전 검산 기록 · 직접 관측 14건")
    expect(page.locator("#rule-coverage")).to_contain_text("후속 봉 누락 0건 · 평가 대기 7건")
    expect(scores).to_contain_text("7건 평가")
    expect(table.locator("tbody tr")).to_have_count(7)
    assert table.locator("tbody tr").first.locator("td").all_text_contents()==["7 / 7","0","0"]
    assert table.locator("tbody tr").last.locator("td").all_text_contents()==["1 / 1","0","6"]
    assert page.locator("#rule-direction").evaluate("n=>n.scrollWidth<=n.clientWidth")
    score_text = table.text_content()
    scope.select_option("strict")
    expect(scores).to_contain_text("조건을 충족하는 평가 구간이 없습니다")
    expect(table).to_have_count(0)
    scope.select_option("half_hour")
    expect(scores).to_contain_text("2건 평가")
    expect(table.locator("tbody tr")).to_have_count(7)
    assert not page.locator("#closed-select").is_visible()
    assert page.locator("#paper-closed").evaluate("e=>e.scrollWidth<=e.clientWidth")
    page.locator('#paper-venue button[data-venue="bybit"]').click()
    expect(detail).to_be_empty()
    expect(groups).to_have_count(0)
    expect(scope).to_have_value("followed")
    page.locator('#paper-venue button[data-venue="okx"]').click()
    expect(groups).to_be_hidden()
    expect(detail).to_contain_text("60분 보유")
    expect(page.locator("#forward-classes .class-result")).to_have_count(3)
    for name,agent in verified["agents"].items():
        page.locator('#forward-agent button[value="'+name+'"]').click()
        expect(page.locator("#forward-coverage")).to_contain_text(name+" · 완료 1구간 중 1구간 채점")
        assert "기대 오차 차이 범위" in page.locator("#forward-interval").inner_text()
        expected = agent["class_errors"]["LONG"]
        assert page.locator("#forward-classes .class-result").first.locator(".class-bar b").all_text_contents()==[
            f'{100*expected[k]:.2f}%' for k in ("mean_probability","observed_frequency","mean_reference")]
    page.locator("#export").click()
    expect(page.locator("#report-closed")).to_contain_text(f'실현 손익 {trade["net_pnl"]:+,.4f} USDT')
    expect(page.locator("#report-closed")).to_contain_text(f'최근 청산 1건 · {trade["net_pnl"]:+,.4f} USDT')
    assert page.locator("#report-closed .fill-leg").all_text_contents()==detail.locator(".fill-leg").all_text_contents()
    assert page.locator("#report-closed .entry-review").text_content()==entry_review.text_content()
    assert page.locator("#report-closed .exit-review").text_content()==bridge.text_content()
    assert "Bybit" not in page.locator("#report-closed").inner_text()
    assert page.locator("#report-closed .exit-groups").text_content()==grouped_text
    print("Full exit attribution on paper and frozen report, cleared on venue change OK")
    report_scores = page.locator("#report-directions article").filter(has_text="OKX")
    assert report_scores.locator(".rule-table").text_content()==score_text
    expect(report_scores).to_contain_text("정각과 30분 판단 2건")
    print("Observer seven-rule grades, strict coverage, fixed windows and frozen report OK")
    expect(page.locator("#report-forward")).to_contain_text("OKX")
    # The paper page is hidden while the report is open. Compare visible
    # cells on each page without relying on hidden-table whitespace.
    assert page.locator("#report-consensus .signal-study :is(th,td)").all_inner_texts()==study_cells
    expect(page.locator("#report-forward .report-windows")).to_contain_text("채점한 1구간")
    assert "Bybit" not in page.locator("#report-forward").inner_text()
    # The regular book has closed. Its delayed counterpart settles two bars later.
    sources = page.locator("#report-delayed .delay-sources")
    costs = page.locator("#report-delayed .closed-costs")
    expect(sources).to_have_count(0)
    expect(costs).to_have_count(0)
    for step in (14,15):
        observation(database.parent,"okx",step)
        now = NOW+timedelta(minutes=step*5)
        record(database,polls,journal,model,clock=lambda:now)
    app.update("okx")
    page.locator("#refresh").click()
    expect(page.locator("#report-state-title")).to_contain_text("OKX 모의 원장")
    expect(sources).to_have_count(0)
    expect(costs).to_have_count(0)
    page.locator("#reissue").click()
    expect(sources).to_have_count(2)
    expect(costs.locator(".cost-book")).to_have_count(1)
    delayed = app.observations["okx"]["delayed"]
    change = delayed["closed_cost_change"]["rules"]
    assert delayed["closed_cost_change"]["reviewed"] is None
    assert abs(change["gross"]-change["costs"]-change["realized"])<1e-8
    expect(costs.locator("dd").last).to_have_text(f'{change["realized"]:+,.4f}')
    expect(costs).to_contain_text(f'왕복 비용 변화 {change["costs"]:+,.4f}')
    for i,key in enumerate(("base","double_cost")):
        pair = app.observations["okx"]["delayed"]["scenarios"][key]
        amount = pair["rules"]["closed_coverage"]["direct"]["realized_pnl"]
        assert sources.nth(i).locator("td").all_text_contents()==[f"1건 +{amount:.4f}"]+["0건 —"]*5
    expect(page.locator("#report-delayed .delay-difference").first).to_contain_text(
        "모델 확인 조건의 청산 기록이 없습니다")

    # The 14th signal's outcome overlaps the recovered 21st signal.
    # The 28th signal was observed directly but no prediction was issued.
    for step in (22,28,37):
        observation(database.parent,"okx",step)
    app.update("okx")
    excluded = app.observations["okx"]["forecasts"]["exclusions"]
    assert excluded["total"]==3 and excluded["early_missing"]==1
    page.locator("#refresh").click()
    expect(page.locator("#report-state-title")).to_contain_text("OKX 모의 원장")
    report = page.locator("#report-forward .report-exclusions")
    expect(report).to_have_count(0)
    page.locator("#reissue").click()
    expect(report).to_contain_text("채점 제외 3구간")
    expect(report).to_contain_text("최근 제외 판단 봉 마감 2025-01-01 14:20 UTC")
    with page.expect_download() as download:
        page.locator("#json").click()
    doc = json.loads(download.value.path().read_bytes())
    assert doc["observations"]["okx"]["forecasts"]["exclusions"]==excluded
    assert doc["observations"]["okx"]["delayed"]["closed_cost_change"]==(
        app.observations["okx"]["delayed"]["closed_cost_change"])
    frozen_costs = costs.text_content()
    assert doc["observations"]["okx"]["forecasts"]["window_comparison"]==(
        app.observations["okx"]["forecasts"]["window_comparison"])
    expect(page.locator("#report-forward .report-windows")).to_contain_text("채점한 2구간")
    page.locator('nav [href="#home"]').click()
    page.locator('#observation-panel a[href="#paper"]').click()
    resize(page,{"width":320,"height":740})
    live_costs = page.locator("#delay-results .closed-costs")
    expect(live_costs).to_be_visible()
    assert live_costs.text_content()==frozen_costs
    assert live_costs.evaluate("e=>e.scrollWidth<=e.clientWidth")
    page.locator("#delay-cost button").first.tap()
    assert live_costs.text_content()==frozen_costs
    select = windows.locator("#window-select")
    expect(select.locator("option")).to_have_count(3)
    expect(times.first).to_contain_text("12:35 → 13:05")
    select.select_option(index=2)
    expect(times.first).to_contain_text("12:00 → 12:30")
    expect(times.last).to_contain_text("12:05 → 12:35")
    assert windows.evaluate("e=>e.scrollWidth<=e.clientWidth")
    assert select.evaluate("e=>e.scrollWidth<=e.clientWidth")
    panel = page.locator("#forward-exclusions")
    expect(panel.locator("summary")).to_contain_text("5구간 중 3구간 제외")
    panel.locator("summary").tap()
    expect(panel).to_contain_text("중복을 뺀 19개")
    expect(page.locator("#forward-body")).to_contain_text("결과 확인 시점 전 예측 미기록 1구간")
    cards = panel.locator("li")
    assert cards.locator("b").all_text_contents()==["직접 관측 후 예측 미기록","판단 봉 복구","예측 기록 후 관측 공백"]
    expect(cards.first).to_contain_text("예측 기록 없음")
    expect(cards.nth(1)).to_contain_text("복구 봉 마감 13:45")
    expect(cards.last).to_contain_text("예측 기록 13:10:10")
    page.locator("#zone").click()
    expect(cards.first).to_be_visible()
    expect(cards.first).to_contain_text("비교 시가 23:25 → 23:55")
    expect(times.last).to_contain_text("21:05 → 21:35")
    expect(cards.first).to_contain_text("2025-01-02 00:00")
    assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth")
    page.locator('#paper-venue button[data-venue="bybit"]').click()
    expect(live_costs).to_have_count(0)
    expect(panel).to_have_count(0)
    expect(windows).to_have_count(0)
    page.locator('#paper-venue button[data-venue="okx"]').click()
    expect(cards.first).to_be_visible()
    expect(times.last).to_contain_text("21:05 → 21:35")


def run(*, mobile_webkit=False, check_times_only=False):
    with tempfile.TemporaryDirectory() as folder:
        observation(Path(folder), "bybit", -2)  # One recovered close before the current slot.
        observers = {v:observation(Path(folder),v) for v in ("bybit","okx")}
        observers["okx"] += journal_fixture(Path(folder),observers["okx"])
        append(observers["bybit"],failure(NOW))
        run_workspace(observers,mobile_webkit,check_times_only)


def run_workspace(observers,mobile_webkit,check_times_only=False):
    clock = [NOW]
    evaluation = history(TRAIN_BARS+288+24)
    evaluation[TRAIN_BARS+290]["volume"] = 0.
    app = Research(history(TRAIN_BARS),training=workspace_seed(),daily=True,
                   evaluation=evaluation,observers=observers,clock=lambda:clock[0])
    for key in observers:
        app.update(key)
        app.next_attempt[key]=float("inf")
    with patch("agents.analysis_app.fetch_public",return_value=market()):
        app.update("market")
    app.compare_okx=True
    peer=market()["result"]["list"][1:]
    for i,row in enumerate(peer):
        price=100+i*.05
        row[1:5]=[price+.01,price+.02,price-.02,price]
    with patch("agents.analysis_app.fetch_public",return_value=okx(peer)):
        app.update("reference")
    app.news = dict(observed=NOW.isoformat(),sources={},degraded=False,articles=[
        dict(source="coindesk",title="<img src=x onerror=alert(1)>",published_claim_utc=NOW.isoformat(),
             categories=["ETF"],assets=["BTC"]),
        dict(source="theblock",title="A test regulation",published_claim_utc=NOW.isoformat(),
             categories=["REGULATION"],assets=[]),
        dict(source="cointelegraph",title="Other headline",
             published_claim_utc=(NOW-timedelta(hours=23,minutes=58)).isoformat(),
             categories=["OTHER_UNCLASSIFIED"],assets=[])])
    with tempfile.TemporaryDirectory() as private, WorkspaceServer(
            ("127.0.0.1",0),handler(app)) as server, sync_playwright() as pw:
        accounts = Accounts(Path(private),f"http://127.0.0.1:{server.server_port}")
        server.RequestHandlerClass = handler(app,accounts)
        thread = Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            if mobile_webkit:
                browser = pw.webkit.launch(executable_path=os.environ.get("WEBKIT_PATH"))
                page = browser.new_page(has_touch=True,is_mobile=True,device_scale_factor=2,
                                        viewport={"width":390,"height":844})
            else:
                browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
                page = browser.new_page(has_touch=True)
            page.set_default_timeout(12000)
            errors, resources = [], []
            page.on("pageerror",lambda exc:errors.append(str(exc)))
            page.on("request",lambda request:resources.append(request.url))
            check_display_times(browser, app, f"http://127.0.0.1:{server.server_port}/dashboard", mobile_webkit)
            if check_times_only:
                browser.close()
                return
            check_source_refresh(browser, app, f"http://127.0.0.1:{server.server_port}/")
            page.goto(f"http://127.0.0.1:{server.server_port}/")
            page.locator("#health.good").wait_for()
            assert page.evaluate("navigator.serviceWorker.ready.then(r=>Boolean(r.active))")
            assert page.locator("#agents .analyst").count()==6
            check_idle_clock(page)
            check_refresh_recovery(page,app)
            check_price_comparison(page,app)
            check_journal_refresh(page,app)
            check_received_chart(page,app)
            check_csv_interruption(page,app)
            check_chart_reload(page,app)
            check_home_ballots(page)
            check_touch_chart(page)
            page.locator("#studies summary").tap()
            label = page.locator("#study-label").inner_text()
            assert "RSI 14 · 100.00" in label and "ATR 14 · 0.12 USDT" in label
            for period in (1,3,12,6):
                page.locator(f'[data-hours="{period}"]').tap()
                assert page.locator("#study-label").inner_text()==label
                assert f"최근 {period}시간" in page.locator("#study-window").inner_text()
                assert page.locator("#study-lines polyline").evaluate_all(
                    "lines=>lines.map(el=>el.points.length)")==[period*12]*2
                assert "NaN" not in page.locator("#study-lines").inner_html()
            page.locator("#observation-log summary").tap()
            assert "Bybit · 수집 실패" in page.locator("#observation-label").inner_text()
            assert "OKX · 최근 봉 확인" in page.locator("#observation-label").inner_text()
            assert "요청 제한" in page.locator("#venue-logs .incident").inner_text()
            expect(page.locator("#venue-logs .incident")).to_contain_text("첫 실패 2025-01-01 21:00:10")
            expect(page.locator("#venue-logs .incident")).to_contain_text("복구 대기")
            expect(page.locator("#venue-logs .forecast-clock")).to_contain_text("기록 기한까지 최소 여유 290.000초")
            assert page.locator("#venue-logs .recovered").count()==1
            assert "복구한 봉 마감 · 20:55" in page.locator("#venue-logs").inner_text()
            gap = page.locator("#venue-logs .backfill-summary")
            expect(gap).to_have_count(1)
            expect(gap).to_contain_text("직접 관측 공백 · 1개 구간")
            expect(gap).to_contain_text("요청 실패 기록 있음 0개 · 기록 없음 1개")
            expect(gap).to_contain_text("최근 · 최장 · 1개 봉")
            expect(gap).to_contain_text("마감 2025-01-01 20:55")
            expect(gap).to_contain_text("복구 확인 2025-01-01 21:00:10")
            assert "시세 0 / 289개" in page.locator("#venue-logs").inner_text()
            assert "뉴스 1 / 289개" in page.locator("#venue-logs").inner_text()
            streaks = page.locator("#venue-logs .coverage")
            expect(streaks.first.locator("progress, .day-left")).to_have_count(0)
            expect(streaks.last.locator("progress")).to_have_count(2)
            expect(streaks.last.locator("progress").first).to_have_attribute("max","289")
            expect(streaks.last.locator("progress").first).to_have_attribute("value","1")
            expect(streaks.last).to_contain_text("남은 조건 · 봉 288개 · 24시간")
            # Long source warnings can wrap below the summary on narrow tablets.
            screen = page.viewport_size
            resize(page,{"width":621,"height":850})
            assert page.locator("#observation-log").evaluate("""log=>{
                const label=log.querySelector('#observation-label')
                const original=label.textContent
                label.textContent='Bybit · 최근 봉 확인 · 뉴스 일부 출처 정상　OKX · 최근 봉 확인 · 뉴스 일부 출처 정상'
                const cards=log.querySelector('#venue-logs')
                const fits=cards.clientWidth===log.clientWidth &&
                    cards.getBoundingClientRect().top>=label.getBoundingClientRect().bottom &&
                    [...cards.querySelectorAll('.coverage')].every(e=>e.scrollWidth<=e.clientWidth)
                label.textContent=original
                return fits
            }""")
            resize(page,screen)
            feeds = page.locator("#venue-logs .journal-news")
            expect(feeds).to_have_count(2)
            expect(feeds.first).to_contain_text("시세 수집 실패로 미확인")
            expect(feeds.last).to_contain_text("기본 출처 정상")
            page.locator('#observation-panel a[href="#paper"]').tap()
            page.locator("#paper-message.warning").wait_for()
            assert "마지막 검산" in page.locator("#paper-message").inner_text()
            assert "수집 실패" in page.locator("#health").inner_text()
            page.locator("#paper-polls summary").tap()
            polls = page.locator("#paper-poll-detail")
            expect(polls).to_contain_text("장애 1건")
            expect(polls).to_contain_text("복구 대기")
            expect(polls.locator(".backfill-summary")).to_contain_text("마감 2025-01-01 20:55")
            expect(polls.locator(".day-left")).to_have_count(0)
            expect(polls.locator(".forecast-clock")).to_have_count(0)
            journal = page.locator("#paper-news")
            expect(journal).to_contain_text("과거 기록")
            expect(journal).to_contain_text("시세 수집 실패로 미확인")
            assert "CoinDesk 정상" not in journal.inner_text()
            expect(page.locator("#delayed")).to_be_hidden()
            proposal = page.locator("#proposal-review")
            expect(proposal).to_be_hidden()
            forward = page.locator("#forward")
            expect(forward).to_be_hidden()
            page.locator('#paper-venue button[data-venue="okx"]').tap()
            page.locator("#health.good").wait_for()
            assert "OKX" in page.locator("#paper-name").inner_text()
            expect(polls).to_contain_text("기록된 요청 실패가 없습니다")
            expect(polls.locator(".backfill-summary")).to_have_count(0)
            expect(polls.locator(".coverage")).to_contain_text("남은 조건 · 봉 288개 · 24시간")
            expect(polls).to_contain_text("마감 → 기록 10.000초 · 95백분위 10.000초")
            receipt = page.locator("#paper-receipt")
            expect(receipt).to_contain_text("AI 기록 확인")
            expect(receipt.locator("dd")).to_have_text(["21:00","21:00:10","21:00:10"])
            expect(polls.locator(".incident")).to_have_count(0)
            page.locator("#paper-polls summary").tap()
            expect(journal).to_contain_text("마지막 요청 및 저장 2025-01-01 21:00:10 KST")
            expect(journal).to_contain_text("총 2건 · 최초 관측 2건 · 제목 변경 0건")
            expect(journal).to_contain_text("CoinDesk 정상 / Cointelegraph 정상")
            assert "매수 대기" in page.locator("#paper-risk").inner_text()
            assert "10,000" in page.locator("#paper-equity").inner_text()
            assert "체결 시도가 없습니다" in page.locator("#paper-trades").inner_text()
            levels = page.locator("#paper-levels")
            assert "2025-01-01 UTC" in levels.inner_text()
            assert levels.locator(".stats b").all_text_contents()==[
                "10,000.00","0.0000","9,800.00","+200.0000",
                "10,000.00","0.0000%","9,500.00","+500.0000"]
            assert not page.locator("#paper-risk .exit-levels").count()
            expect(forward).to_contain_text("예측 기록 1회 · 채점 완료 0구간 · 결과 대기 1구간")
            expect(forward).to_contain_text("2025-01-01 21:40 KST")
            expect(page.locator("#forward-interval")).to_contain_text("첫 결과 대기")
            assert not forward.locator(".class-result").count()
            page.locator('#forward-agent button[value="ORBIT"]').tap()
            entry_review = page.locator("#paper-risk .entry-review")
            expect(entry_review).to_contain_text("규칙 매수 판단 · 2025-01-01 21:00 KST")
            expect(entry_review).to_contain_text("AI 관망 · 모델 간 방향 충돌")
            expect(entry_review).to_contain_text("가정 시가보다 약 10.000초 늦음")
            expect(entry_review.locator("time")).to_have_attribute("datetime","PT10.000000S")
            assert entry_review.locator("span").all_text_contents()==["ATLAS 하락","ORBIT 관망","ECHO 상승"]
            cards = entry_review.locator(".entry-votes>div")
            expect(cards).to_have_count(3)
            for index in (0,2):
                expect(cards.nth(index)).to_contain_text("방향 판단 기준 충족")
            for card in cards.all():
                assert re.fullmatch(r"상승 \d+\.\d% · 중립 \d+\.\d% · 하락 \d+\.\d%",card.locator("small").last.inner_text())
            expect(entry_review.locator(".signal-result")).to_contain_text("2025-01-01 21:40 KST 마감")
            expect(proposal).to_contain_text("규칙 상승 → AI 검토 관망 · 모델 간 방향 충돌")
            expect(proposal.locator(".signal-result")).to_contain_text("2025-01-01 21:40 KST 마감")
            expect(page.locator("#proposal-study")).to_contain_text("규칙 제안 1건 중 0건 채점")
            expect(page.locator("#proposal-study")).to_contain_text("확률 오차를 표시하지 않습니다")
            summary = proposal.locator("#proposal-summary")
            expect(summary).to_contain_text("OKX · 전체 기록 1건")
            expect(summary).to_contain_text("규칙 관망 0건 · 방향 제안 1건")
            assert summary.locator("tbody td").all_text_contents()==["1","0","0","0","0","0","1","0","0","0"]
            assert summary.locator("tfoot td").all_text_contents()==["0","0"]
            assert proposal.locator(".proposal-votes span").count()==6
            assert proposal.locator("article strong").all_text_contents()==["하락","관망","상승"]
            assert proposal.locator(".stats b").all_text_contents()==[
                "5.96%","86.14%","44.36%","42.63%","56.69%","30.93%"]
            assert "격차 기준 부족분 90.19%p" in proposal.inner_text()
            assert "확률 상한 99.20%" in proposal.inner_text()
            assert not proposal.locator(".proposal-warning").count()
            selector = page.locator("#proposal-select")
            selector.select_option(index=1)
            stamp = selector.input_value()
            assert stamp=="1735732800000"
            assert forward.locator(".stats b").all_text_contents()==["—"]*6
            assert forward.locator("article .row b").all_text_contents()==["ATLAS","ORBIT","ECHO"]
            page.locator("#zone").click()
            expect(forward).to_contain_text("2025-01-01 12:40 UTC")
            expect(journal).to_contain_text("마지막 요청 및 저장 2025-01-01 12:00:10 UTC")
            expect(page.locator("#forward-coverage")).to_contain_text("OKX · ORBIT")
            expect(proposal).to_contain_text("2025-01-01 12:00 UTC 마감")
            expect(proposal.locator(".signal-result")).to_contain_text("2025-01-01 12:40 UTC 마감")
            expect(entry_review).to_contain_text("AI 기록 2025-01-01 12:00:10 UTC")
            expect(receipt.locator("dd")).to_have_text(["12:00","12:00:10","12:00:10"])
            expect(entry_review.locator(".signal-result")).to_contain_text("2025-01-01 12:40 UTC 마감")
            assert selector.input_value()==stamp
            expect(proposal).to_contain_text("예측 기록 2025-01-01 12:00:10 UTC")
            page.locator("#zone").click()
            comparison = page.locator("#delay-results")
            status = page.locator("#delay-status")
            expect(status).to_contain_text("성과 판단 보류")
            expect(comparison.locator("article")).to_have_count(2)
            assert "체결 대기" in comparison.locator("article").first.inner_text()
            expect(comparison.locator("caption")).to_have_text("기본 비용 · 청산 손익 분석")
            expect(comparison.locator(".delay-difference")).to_contain_text("실현 손익 차이 0.0000 USDT")
            expect(comparison.locator(".delay-difference")).to_contain_text("두 조건 모두 청산 기록이 없습니다")
            expect(comparison.locator(".delay-sources")).to_have_count(0)
            expect(comparison.locator(".closed-costs")).to_have_count(0)
            assert "진입 대기" not in comparison.locator("table").inner_text()
            original = page.locator("#paper-equity").inner_text()
            page.locator("#delay-cost button").last.tap()
            expect(page.locator("#delay-cost button").last).to_have_attribute("aria-pressed","true")
            expect(comparison.locator("caption")).to_have_text("비용 2배 · 청산 손익 분석")
            assert page.locator("#paper-equity").inner_text()==original
            with app.lock:
                previous = app.observations["okx"]
                app.observations["okx"] = dict(previous,delayed={"status":"UNVERIFIED"},
                                               forecasts={"status":"UNVERIFIED"})
            page.locator("#refresh").click()
            expect(status).to_contain_text("예측 기록을 검산할 수 없어")
            expect(forward).to_be_hidden()
            assert not page.locator("#forward-body").inner_html()
            expect(proposal).to_be_hidden()
            assert not summary.inner_html()
            expect(page.locator("#proposal-study")).to_be_empty()
            expect(entry_review).to_contain_text("AI 기록 검증 불가")
            expect(receipt).to_contain_text("AI 기록 검증 불가")
            expect(receipt.locator("dd").last).to_have_text("—")
            assert not entry_review.locator("span").count()
            assert not entry_review.locator(".entry-votes,.signal-result").count()
            assert not page.locator("#proposal-body").inner_html() and not selector.inner_html()
            assert not comparison.inner_html() and page.locator("#delay-cost").is_hidden()
            assert page.locator("#paper-equity").inner_text()==original
            with app.lock:
                app.observations["okx"] = previous
            page.locator("#refresh").click()
            expect(status).to_contain_text("성과 판단 보류")
            for width in (320,390,768,851,1024,1440):
                resize(page,{"width":width,"height":850})
                assert page.evaluate("document.body.scrollWidth<=innerWidth")
                assert page.locator("#paper-ledger section").evaluate_all(
                    "cards=>cards.every(c=>c.scrollWidth<=c.clientWidth)")
            page.context.set_offline(True)
            page.locator("#paper-message.warning").wait_for()
            assert "연결 끊김" in page.locator("#health").inner_text()
            expect(receipt).to_contain_text("연결 끊김")
            expect(receipt.locator("dd")).to_have_count(0)
            assert "이전 검산 기록" in levels.inner_text()
            expect(journal).to_contain_text("과거 기록")
            assert "이전 검산 기록" in status.inner_text()
            assert "이전 검산 기록" in forward.inner_text()
            assert "이전 검산 기록" in proposal.inner_text() and selector.input_value()==stamp
            page.context.set_offline(False)
            page.locator("#health.good").wait_for()
            page.locator('nav [href="#home"]').click()
            page.locator("#quality summary").click()
            assert "OKX 대비 -10.00 bp" in page.locator("#quality-label").inner_text()
            assert "200개 마감 시각 일치" in page.locator("#pair-method").inner_text()
            assert "ATLAS" in page.locator("#pair-votes").inner_text()
            expect(page.locator("#pair-votes .changed")).to_have_count(4)
            expect(page.locator("#pair-votes .recount")).to_contain_text("Bybit → OKX · ATLAS + ORBIT + ECHO + PULSE")
            assert page.locator("#pair-votes .recount span").last.inner_text()=="OKX → Bybit · ATLAS + ORBIT + ECHO"
            assert "ORBIT 기준 1.3배" in page.locator("#pair-volume").inner_text()
            # Simulate an audited day at the presentation boundary only.
            with app.lock:
                previous = app.observations["okx"]
                market_run = dict(previous["coverage"]["market"], bars=289, elapsed_seconds=86399)
                app.observations["okx"] = dict(previous, market_run=289,
                                               coverage=dict(previous["coverage"], market=market_run))
            page.locator("#refresh").click()
            expect(streaks.last.locator(".day-left")).to_have_text(["남은 조건 · 1초","남은 조건 · 봉 288개 · 24시간"])
            expect(streaks.last.locator("strong")).to_have_count(0)
            with app.lock:
                market_run = dict(market_run,elapsed_seconds=86400)
                app.observations["okx"] = dict(previous, market_day=True, market_run=289,
                                               coverage=dict(previous["coverage"], market=market_run))
            page.locator("#refresh").click()
            page.locator("#venue-logs strong").filter(has_text="24시간 충족").wait_for()
            assert "24시간 0분 0초" in page.locator("#venue-logs").inner_text()
            with app.lock:
                app.observations["okx"] = previous
            page.context.set_offline(True)
            page.locator("#comparison").wait_for(state="hidden")
            expect(page.locator("#pair-votes")).to_be_empty()
            assert "최근 봉 확인" not in page.locator("#observation-label").inner_text()
            expect(page.locator("#ballot-clock")).to_contain_text("연결 끊김")
            expect(page.locator("#jump-ballots")).to_have_text("이전 판단 보기")
            assert "24시간 충족" not in page.locator("#venue-logs").inner_text()
            expect(streaks.locator("progress, .day-left")).to_have_count(0)
            assert page.locator("#venue-logs").inner_text().count("이전 검산 기록")==2
            assert "bp" not in page.locator("#quality-label").inner_text()
            page.context.set_offline(False)
            page.locator("#comparison").wait_for()
            assert not page.locator("#brief img").count()
            assert "onerror" in page.locator("#brief").inner_text()
            # An outage must not re-date earlier headlines or masquerade as an empty feed.
            with app.lock:
                app.failed.add("news")
                app.news_check = dict(checked=NOW.isoformat(),sources={"coindesk":"UNAVAILABLE"})
            page.locator("#refresh").click()
            expect(page.locator("#news-status")).to_contain_text("수집 실패")
            expect(page.locator("#news-status")).to_contain_text("이전 수집")
            assert "onerror" in page.locator("#brief").inner_text()
            page.locator('nav [href="#news"]').click()
            assert "CoinDesk 응답 없음" in page.locator("#sources .warning").inner_text()
            # The latest attempt can fail without changing the older collection.
            wait = dict(reason="RATE_LIMIT",attempted=False,remaining_seconds=420)
            with app.lock:
                app.news_check = dict(checked=(NOW+timedelta(seconds=2)).isoformat(),
                                      sources={"coindesk":"UNAVAILABLE"},failures={"coindesk":wait})
            page.locator("#refresh").click()
            expect(page.locator("#sources .warning")).to_contain_text("CoinDesk 요청 제한 · 요청 생략")
            expect(page.locator("#news-detail")).to_contain_text("출처 확인")
            page.locator("#export").click()
            source_note = page.locator("#report-feeds")
            expect(source_note).to_contain_text("확인 당시 420초 대기")
            expect(page.locator("#report-journal-news")).to_contain_text("CoinDesk 정상")
            with page.expect_download() as news_file:
                page.locator("#json").click()
            outage = json.loads(news_file.value.path().read_bytes())
            assert outage["news_health"]["failures"]=={"coindesk":wait}
            assert outage["news"]["observed"]!=outage["news_health"]["checked"]
            with app.lock:
                app.news_check = dict(checked=NOW.isoformat(),sources={"coindesk":"UNAVAILABLE"},
                                      failures={"coindesk":dict(reason="TIMEOUT",attempted=True)})
            with page.expect_response("**/api/analysis"):
                page.locator("#refresh").click()
            page.locator("#health.good").wait_for()
            expect(source_note).to_contain_text("확인 당시 420초 대기")
            expect(page.locator("#report-state-title")).to_have_text("작성 후 변경된 항목 · 뉴스")
            page.locator('nav [href="#news"]').click()
            expect(page.locator("#sources .warning")).to_contain_text("응답 시간 초과")
            assert "OTHER_UNCLASSIFIED" not in page.locator("#articles").inner_text()
            page.get_by_role("button",name="BTC 언급").click()
            assert page.locator("#articles .story").count()==1
            assert "BTC · ETF" in page.locator("#articles").inner_text()
            page.get_by_role("button",name="규제·보안").click()
            assert page.locator("#articles .story").count()==1
            assert page.locator("#articles .tags").inner_text()=="규제"
            with app.lock:
                app.failed.clear()
                app.news_check = dict(checked=NOW.isoformat(),sources={"coindesk":"OK"},accepted={"coindesk":1})
            page.locator("#refresh").click()
            expect(page.locator("#sources")).to_contain_text("CoinDesk 정상")
            expect(page.locator("#sources")).to_contain_text("검증 1건")
            assert page.locator("#articles .story").count()==1
            page.locator("#topics button").first.click()
            assert page.locator("#articles .story").count()==3
            check_headline_receipt(page,app)
            check_news_risk_mentions(page,app)
            check_news_topics(page,app)
            check_news_report(page)
            for width in (320,390,768,851,1024,1440):
                resize(page,{"width":width,"height":850})
                for key in ("meeting","news","test","home"):
                    page.locator(f'nav [href="#{key}"]').click()
                    page.locator("#"+key).wait_for()
                    assert page.evaluate("document.body.scrollWidth<=innerWidth"),(key,width)
                    if key=="home":
                        assert page.locator("#studies").evaluate("el=>el.scrollWidth<=el.clientWidth")
                        assert page.locator("#venue-logs article").evaluate_all(
                            "cards=>cards.length===2 && cards.every(el=>el.scrollWidth===el.clientWidth)")
                        assert page.locator("#pair-prices").evaluate("""el=>
                            el.querySelector('.stats').clientWidth===el.clientWidth &&
                            [...el.querySelectorAll('b')].every(n=>n.clientHeight<24)"""),width
                    if key=="test":
                        cards = page.locator("#folds article")
                        assert cards.count()==3
                        assert cards.evaluate_all("els=>els.every(e=>e.scrollWidth<=e.clientWidth)"),width
                        assert "검증 기준 미달" in page.locator("#folds").inner_text()
                        assert "보유 기준 매수 거절" in cards.first.inner_text()
                        assert "미청산 잔량" in cards.first.inner_text()
                        assert cards.first.locator("tbody tr").last.locator("td").all_inner_texts()==["—","—"]
                        assert page.locator("#evaluation article").count()==3
                        assert "결과 확인 304개" in page.locator("#evaluation-body").inner_text()
                        check_meeting_review(page.locator("#fit-review"),app.evaluation)
                        select = page.locator("#fit-select")
                        assert select.locator("option").count()==3
                        fit_buttons = page.locator("#fit-map button")
                        assert fit_buttons.count()==2
                        assert page.locator("#fit-cards .fit-direction").count()==6
                        assert page.locator("#fit-cards dl").count()==0
                        fit_buttons.nth(1).click()
                        assert select.evaluate("el=>el.selectedIndex")==2
                        check_meeting_review(page.locator("#fit-review"),app.evaluation["periods"][1])
                        assert fit_buttons.nth(1).get_attribute("aria-pressed")=="true"
                        orbit = page.locator("#fit-cards article").nth(1)
                        assert orbit.locator(".fit-direction").first.locator("dd").all_text_contents()==[
                            "관측 최고","학습 상한","43.55%","47.02%","0.23%p","0.67%p"]
                        page.locator('#class-agent button[value="ORBIT"]').click()
                        class_panel=page.locator("#class-comparison")
                        assert class_panel.locator(".class-result").count()==3
                        assert "16개 중 15개 채점" in page.locator("#class-coverage").inner_text()
                        panel = page.locator("#ballot-outcomes")
                        check_ballot_table(panel,"ORBIT",app.evaluation["periods"][1]["agents"]["ORBIT"])
                        assert class_panel.locator(".class-result").first.locator(".class-bar b").all_text_contents()==[
                            "43.53%", "0.00%", "48.06%"]
                        assert class_panel.locator(".class-result").first.locator("dd").all_text_contents()==[
                            "0.18951", "0.23093", "-0.04142"]
                        assert class_panel.locator(".class-result,.class-bar").evaluate_all(
                            "els=>els.every(el=>el.scrollWidth<=el.clientWidth)")
                        assert "입력 부족 1개" in orbit.inner_text() and "채점 15개" in orbit.inner_text()
                        assert "표본 부족" in orbit.inner_text()
                        assert page.locator("#fit-cards article").evaluate_all(
                            "cards=>cards.every(n=>n.scrollWidth<=n.clientWidth)")
                        select.select_option(index=1)
                        assert "채점 288개" in orbit.inner_text()
                        assert "구간 1 · ORBIT · 288개 중 288개 채점" in page.locator("#class-coverage").inner_text()
                        assert "50.00%" in class_panel.locator(".observed").first.inner_text()
                        assert fit_buttons.first.get_attribute("aria-pressed")=="true"
                        assert fit_buttons.nth(1).get_attribute("aria-pressed")=="false"
                        assert "-0.21%p" in orbit.inner_text()
                        assert "46.92%" in orbit.inner_text()
                        assert "입력 부족" not in orbit.inner_text()
                        assert "중립 우세" in orbit.inner_text() and "확신 부족" in orbit.inner_text()
                        fit_buttons.first.click()
                        assert select.evaluate("el=>el.selectedIndex")==0
                        assert "투표 불가 2 / 2구간" in orbit.inner_text()
                        assert "채점 303개" in orbit.inner_text()
                        assert "전체 · ORBIT · 304개 중 303개 채점" in page.locator("#class-coverage").inner_text()
                        check_ballot_table(panel,"ORBIT",app.evaluation["agents"]["ORBIT"])
                        assert "47.52%" in class_panel.locator(".observed").first.inner_text()
                        page.locator("#evaluation summary").click()
                        assert page.locator("#evaluation .scroll tbody tr").count()==7
                        table = page.locator("#evaluation .scroll")
                        for font in (["","DejaVu Sans"] if width==851 else [""]):
                            table.evaluate("(el,font)=>el.style.fontFamily=font",font)
                            bounds = table.evaluate("el=>[el.scrollWidth,el.clientWidth]")
                            assert bounds[0]<=bounds[1],(width,font,bounds)
                            assert table.locator("th,td").evaluate_all(
                                "cells=>cells.every(c=>c.scrollWidth<=c.clientWidth)"),(width,font)
                        table.evaluate("el=>el.style.removeProperty('font-family')")
                        assert page.evaluate("document.body.scrollWidth<=innerWidth")
                        page.locator("#evaluation summary").click()
                    if key=="meeting":
                        assert page.locator("#meeting .analyst").count()==9
                        assert page.locator("#rounds li").count()==3
                        assert page.locator(".model-cards .probability b").count()==9
                        alignment="규칙 상승 제안 · 지지 ECHO · 반대 ATLAS · 관망 ORBIT"
                        assert page.locator("#model-review .model-alignment").inner_text()==alignment
                        expect(page.locator("#model-review .model-window")).to_contain_text("시작 10초 후")
                        assert page.locator(".model-inputs dd").all_text_contents()==[
                            "+0.5030%","+0.9601%","+1.5393%","+0.8182","+0.0100%","+0.0182",
                            "+1.0825","예","아니요"]
                        details=page.locator("#model-review .vote-diagnostics")
                        assert details.count()==3
                        details.evaluate_all("items=>items.forEach(d=>d.open=true)")
                        assert details.locator(".vote-explanation").count()==6
                        assert "주요 입력 MA 50 대비 MA 20 → 하락" in details.first.inner_text()
                        assert "하락 표 · 기준 충족" in details.first.inner_text()
                        assert "확률 1.53%p / 격차 0.29%p 부족" in details.nth(1).inner_text()
                        assert "이 학습 상태에서 상승 표 불가" in details.nth(1).inner_text()
                        assert "218개 대조" in page.locator("#model-review").inner_text()
                        assert page.locator(".model-cards article").evaluate_all(
                            "cards=>cards.every(el=>el.scrollWidth===el.clientWidth)")
            page.locator('[data-hours="1"]').click()
            assert "1시간" in page.locator("#period").inner_text()
            page.locator("#chart").press("ArrowLeft")
            page.locator("#tip").wait_for()
            assert "거래량" in page.locator("#tip").inner_text()
            assert "ATR 14" in page.locator("#tip").inner_text()
            page.locator("#chart").press("Enter")
            expect(page.locator("#candle")).to_be_visible()
            page.locator("#chart").press("Escape")
            expect(page.locator("#candle")).to_be_hidden()
            page.locator("#chart").click()
            expect(page.locator("#candle")).to_be_visible()
            page.locator("#chart").press("Escape")
            page.locator("#tip").wait_for(state="hidden")
            page.locator("#ma20").click()
            assert page.locator("#ma20").get_attribute("aria-pressed")=="false"
            page.locator("#zone").click()
            assert "UTC" in page.locator("#stamp").inner_text()
            page.locator('nav [href="#test"]').click()
            page.locator("#fit-select").select_option(index=2)
            trials=json.loads(app.trial_bytes)
            study=trials[0]["research"]
            folds=page.locator("#folds")
            assert "UTC" in folds.inner_text() and "undefined" not in folds.inner_text()
            for i,f in enumerate(study["folds"]):
                row=folds.locator("article").nth(i).locator("tbody tr").first
                assert row.locator("td").all_inner_texts()==[
                    f'{f[k]["summary"]["return_pct"]:+.4f}%' for k in ("base","double_cost")]
            page.locator("#review-dip").click()
            impact_panel = page.locator("#cost-impact")
            expect(impact_panel).to_contain_text("비용 2배 적용 시 순손익 변화")
            expected_table = impact_panel.inner_text()
            for i,trial in enumerate(trials):
                if i:
                    page.locator("#costs button").last.click()
                window=trial["drawdown"]
                review=page.locator("#drawdown")
                assert "종료까지 미회복" in review.inner_text()
                assert "UTC" in review.inner_text()
                assert f'{window["change"]:,.4f}' in review.inner_text()
                assert f'{window["costs"]["total"]:,.4f}' in review.inner_text()
                assert page.locator("#trial .dip-band").count()==1
                assert page.locator("#dip-only").is_checked()
                assert impact_panel.inner_text()==expected_table
                subset=[e for e in trial["executions"]
                        if window["peak_close_ms"]<=e["timestamp_ms"]<window["trough_close_ms"]]
                assert page.locator("#fills tbody tr").count()==len(subset)
                assert "거래량 한도 초과" in page.locator("#fills").inner_text()
                assert "undefined" not in page.locator("#fills").inner_text()
            page.locator("#zone").click()
            expect(review).to_contain_text("KST")
            expect(folds).to_contain_text("KST")
            assert page.locator("#fills tbody tr").count()==len(subset)
            page.locator("#zone").click()
            page.locator("#dip-only").uncheck()
            assert page.locator("#fills tbody tr").count()==len(trial["executions"])
            assert page.locator("#fit-select").evaluate("el=>el.selectedIndex")==2
            assert "채점 15개" in page.locator("#fit-cards").inner_text()
            assert "구간 2 · ORBIT" in page.locator("#class-coverage").inner_text()
            assert "11bp" in page.locator("#trial").inner_text()
            assert "UTC" in page.locator("#evaluation-period").inner_text()
            assert "결과 확인 304개" in page.locator("#evaluation-body").inner_text()
            page.locator("#export").click()
            page.locator("#sheet h2").wait_for()
            with page.expect_download() as download:
                page.locator("#json").click()
            report = json.loads(download.value.path().read_bytes())
            assert report["orders_enabled"] is False and len(report["trials"])==2
            assert page.locator("#report-trials .impact-note").text_content()==impact_panel.locator(".impact-note").text_content()
            assert [t["drawdown"] for t in report["trials"]]==[t["drawdown"] for t in trials]
            assert page.locator("#report-drawdown p").count()==2
            assert "종료까지 미회복" in page.locator("#report-drawdown").inner_text()
            assert report["trials"][0]["research"]==study
            expect(page.locator("#report-folds")).to_contain_text("검증 기준 미달")
            expect(page.locator("#report-folds")).to_contain_text("표본 외 검증")
            assert sum("/api/trials/" in url for url in resources)==1
            assert label in page.locator("#report-studies").inner_text()
            assert report["market"]["studies"]==app.latest["studies"]
            assert report["market"]["model_check"]["status"]=="VERIFIED"
            assert report["market"]["model_check"]["target"]==app.latest["model_check"]["target"]
            expect(page.locator("#report-models .model-window")).to_contain_text("시작 10초 후")
            assert page.locator("#report-models .model-alignment").inner_text()==alignment
            assert "모델 간 방향 충돌" in page.locator("#report-models").inner_text()
            assert page.locator("#report-models .vote-explanation").count()==6
            assert "확률 1.53%p / 격차 0.29%p 부족" in page.locator("#report-models").inner_text()
            assert report["market"]["model_check"]["diagnostics"]==app.latest["model_check"]["diagnostics"]
            assert "거래량 가중값 +0.0182" in page.locator("#report-models").inner_text()
            assert "5개 봉 가격 변화" in page.locator("#report-rule-inputs").inner_text()
            assert report["market"]["rule_inputs"]["close_5_ago"]==app.latest["bars"][-6]["close"]
            assert "bars" not in report["market"]
            assert report["market"]["model_check"]["limits"]["excluded_consensus"]==[]
            assert "합의 불가" not in page.locator("#report-models").inner_text()
            assert report["market"]["model_check"]["used_for_book"] is False
            assert report["evaluation"]==app.evaluation
            check_meeting_review(page.locator("#report-review"),app.evaluation)
            for name,agent in report["evaluation"]["agents"].items():
                check_ballot_table(page.locator("#report-ballots"),name,agent,compact=True)
            assert "결과 확인 304개" in page.locator("#report-evaluation").inner_text()
            assert "ORBIT · 303개 채점 · 상승 +0.00175" in page.locator("#report-class-errors").inner_text()
            assert "상승 합의 불가 0 / 2구간" in page.locator("#report-evaluation").inner_text()
            assert report["observations"]["bybit"]["status"]=="FAILED"
            recorded_polls = page.locator("#report-polls")
            expect(recorded_polls.locator("article")).to_have_count(2)
            expect(recorded_polls.locator("article").first.locator(".day-left")).to_have_count(0)
            expect(recorded_polls.locator("article").last).to_contain_text("남은 조건 · 봉 288개 · 24시간")
            assert report["observations"]["okx"]["coverage"]["market"]["remaining_seconds"]==86400
            assert report["observations"]["okx"]["coverage"]["news"]["remaining_bars"]==288
            expect(recorded_polls).to_contain_text("첫 실패 2025-01-01 12:00:10")
            expect(recorded_polls).to_contain_text("수집 기록 · UTC")
            expect(recorded_polls.locator(".backfill-summary")).to_contain_text("마감 2025-01-01 11:55")
            expect(recorded_polls.locator(".backfill-summary")).to_contain_text("복구 확인 2025-01-01 12:00:10")
            restored = report["observations"]["bybit"]["backfill_summary"]
            assert restored==app.observations["bybit"]["backfill_summary"]
            assert restored["without_failure"]==1 and restored["with_failure"]==0
            expect(recorded_polls.locator(".forecast-clock")).to_contain_text("수집 → 기록 0.000초")
            assert report["observations"]["bybit"]["recovery"]==app.observations["bybit"]["recovery"]
            recorded_news = page.locator("#report-journal-news")
            expect(recorded_news).to_contain_text("시세 수집 실패로 미확인")
            expect(recorded_news).to_contain_text("마지막 요청 및 저장 2025-01-01 12:00:10 UTC")
            for venue in ("okx","bybit"):
                assert report["observations"][venue]["news_evidence"]==app.observations[venue]["news_evidence"]
            assert (report["observations"]["bybit"]["ledger"]["recent"]==
                    app.observations["bybit"]["ledger"]["recent"])
            assert [b["direct"] for b in report["observations"]["bybit"]["recent_closes"]]==[True,False,True]
            assert report["observations"]["okx"]["coverage"]["market"]["bars"]==1
            assert report["observations"]["okx"]["status"]=="CURRENT"
            assert report["observations"]["okx"]["ledger"]["pending"]=="BUY"
            risk = page.locator("#report-risk article")
            expect(risk.filter(has_text="Bybit")).to_contain_text("이전 검산 기록")
            expect(risk.filter(has_text="OKX")).to_contain_text("매수 대기")
            expect(risk.filter(has_text="OKX")).to_contain_text("일일 손실 · 2025-01-01 UTC")
            assert report["observations"]["okx"]["delayed"]==app.observations["okx"]["delayed"]
            assert "delayed" not in report["observations"]["bybit"]
            delay_panel=page.locator("#report-delayed")
            expect(delay_panel.locator("article")).to_have_count(1)
            expect(delay_panel).to_contain_text("OKX · 최근 봉 확인")
            expect(delay_panel).to_contain_text("성과 판단 보류")
            expect(delay_panel.locator(".delay-difference .delay-flag")).to_have_count(2)
            expect(delay_panel.locator(".delay-sources")).to_have_count(0)
            assert delay_panel.locator("caption").all_text_contents()==[
                "기본 비용 · 청산 손익 분석","비용 2배 · 청산 손익 분석"]
            assert "Bybit" not in delay_panel.inner_text()
            assert "체결 대기" in delay_panel.inner_text()
            assert report["observations"]["okx"]["forecasts"]==app.observations["okx"]["forecasts"]
            assert "forecasts" not in report["observations"]["bybit"]
            summary = page.locator("#report-consensus .consensus")
            expect(summary).to_have_count(1)
            expect(summary).to_contain_text("OKX · 최근 봉 확인")
            expect(summary).to_contain_text("방향 제안 1건")
            expect(page.locator("#report-consensus .signal-study")).to_contain_text("규칙 제안 1건 중 0건 채점")
            assert summary.locator("tbody td").all_text_contents()==["1","0","0","0","0","0","1","0","0","0"]
            for venue in ("okx","bybit"):
                assert (report["observations"][venue]["ledger"]["levels"]==
                        app.observations[venue]["ledger"]["levels"])
            assert report["news_health"]["status"]=="OK"
            assert report["comparison"]["paired_bars"]==200
            assert not report["comparison"]["used_for_decisions"]
            assert report["comparison"]["rules"]["minimum_changes"]["to_primary"]==[["ATLAS","ORBIT","ECHO"]]
            assert page.locator("#report-venues .pair-evidence").text_content()==page.locator("#pair-votes .pair-evidence").text_content()
            assert "OKX 종가 100.00" in page.locator("#sheet").inner_text()
            assert len(report["closes_6h"])==73
            check_report_layout(page,report)
            assert report["closes_6h"][-1]==report["close"]
            before=page.locator("#sheet").inner_text()
            clock[0]+=timedelta(minutes=5)
            observation(observers["okx"][0].parent,"okx",1)
            app.update("okx")
            page.locator("#refresh").click()
            page.get_by_text("수집 지연",exact=True).wait_for()
            assert sum("/api/trials/" in url for url in resources)==1
            assert page.locator("#sheet").inner_text()==before
            expect(page.locator("#report-state-title")).to_contain_text("OKX 모의 원장")
            page.emulate_media(media="print")
            expect(page.locator("#report-state")).to_be_hidden()
            expect(page.locator("#sheet")).to_be_visible()
            page.emulate_media(media="screen")
            expect(page.locator("#report-state")).to_be_visible()
            page.locator("#profile").click()
            page.get_by_text("체험 계정 생성",exact=True).click()
            save = page.get_by_text("현재 분석 저장",exact=True)
            expect(save).to_be_disabled()
            assert "보고서를 다시 작성" in page.locator("#sandbox").inner_text()
            page.once("dialog",lambda dialog:dialog.accept())
            page.get_by_text("계정 삭제",exact=True).click()
            page.locator("#login-code").wait_for()
            page.locator("#close-account").click()
            page.locator("#reissue").click()
            assert "수집 지연" in page.locator("#sheet").inner_text()
            expect(risk.filter(has_text="OKX")).to_contain_text("보유분 청산 기준")
            entry = risk.filter(has_text="OKX").locator(".fill-leg")
            expect(entry).to_contain_text("판단 봉 수집 2025-01-01 12:00:10 UTC")
            expect(entry).to_contain_text("가격 봉 수집 2025-01-01 12:05:10 UTC")
            expect(entry).to_contain_text("시가 99.9900")
            assert "OKX 종가" not in page.locator("#sheet").inner_text()
            expect(page.locator("#report-venues")).to_have_count(0)
            page.context.set_offline(True)
            page.locator("#health").filter(has_text="연결 끊김").wait_for()
            assert page.locator("#reissue").is_disabled()
            page.context.set_offline(False)
            page.get_by_text("수집 지연",exact=True).wait_for()
            resize(page,{"width":320,"height":720})
            page.locator('nav [href="#home"]').click()
            page.locator('#observation-panel a[href="#paper"]').tap()
            page.locator("#paper-trades li").wait_for()
            assert "매수 · 체결" in page.locator("#paper-trades li").inner_text()
            assert "직접 관측" in page.locator("#paper-trades li").inner_text()
            assert "시가보다 약 10.000초 늦음" in page.locator("#paper-trades li").inner_text()
            assert "체결할 수 있었는지는 검증되지 않았습니다" in page.locator(".fill-note").inner_text()
            assert "보유 중" in page.locator("#paper-risk").inner_text()
            assert "청산이 완료된 거래가 없습니다" in page.locator("#closed-summary").inner_text()
            expect(page.locator("#closed-detail")).to_be_empty()
            expect(comparison).to_contain_text("검산 당시 기록 대기 1건")
            book = app.observations["okx"]["ledger"]
            protection = book["levels"]["protection"]
            exits = page.locator("#paper-risk .exit-levels")
            assert f'{protection["stop_close"]:.4f}' in exits.inner_text()
            assert f'{protection["take_close"]:.4f}' in exits.inner_text()
            assert "2025-01-01 13:00 UTC" in exits.inner_text()
            assert f'{book["equity"]-book["initial"]:.4f}' in levels.inner_text()
            day = levels.inner_text()
            page.locator("#zone").click()
            assert "2025-01-01 22:00 KST" in exits.inner_text()
            expect(page.locator("#paper-risk .fill-leg")).to_contain_text("가격 봉 수집 2025-01-01 21:05:10 KST")
            assert levels.inner_text()==day
            page.locator("#zone").click()
            assert page.locator("#health.good").is_visible()
            assert page.evaluate("document.body.scrollWidth<=innerWidth")
            page.locator('nav [href="#home"]').click()
            page.locator("#profile").click()
            create = page.get_by_text("체험 계정 생성",exact=True)
            create.wait_for()
            # A controlled WebKit page can bypass page.route. Fail the real
            # loopback POST before it reaches the temporary account store.
            received = []
            def timeout(request):
                body = request.rfile.read(int(request.headers["Content-Length"]))
                received.append((request.path,json.loads(body)))
                request.reply(408)
            with patch.object(server.RequestHandlerClass,"do_POST",timeout):
                create.click()
                expect(page.locator("#account-status")).to_contain_text("요청 수신 시간")
            assert received==[("/api/sandbox",{"action":"create"})]
            assert not page.locator("#new-code").count()
            create.click()
            code=page.locator("#new-code").inner_text()
            assert len(code)==43 and code not in page.url
            assert page.evaluate("document.body.scrollWidth<=innerWidth")
            assert page.locator("#sandbox").evaluate("el=>el.scrollWidth<=el.clientWidth")
            # An open dialog must not silently follow a different bar.
            with patch("agents.analysis_app.fetch_public",return_value=market(1)):
                app.update("market")
            page.evaluate("document.querySelector('#refresh').click()")
            page.locator("#health.good").wait_for()
            page.get_by_text("현재 분석 저장",exact=True).click()
            page.get_by_text("분석이 바뀌었거나",exact=False).wait_for()
            assert not page.locator("#sandbox details").count()
            page.locator("#close-account").click()
            page.locator("#profile").click()
            page.get_by_text("현재 분석 저장",exact=True).click()
            page.locator("#sandbox details summary").click()
            archive = page.locator("#sandbox .saved-meeting")
            archive.wait_for()
            assert archive.locator(".saved-rule").count()==6
            assert archive.locator(".saved-model").count()==3
            assert archive.locator(".saved-model").filter(has_text="중립 ").count()==3
            assert "5개 봉 가격 변화" in archive.inner_text()
            assert "직전 20개 봉 범위" in archive.inner_text()
            assert "UTC" in archive.inner_text()
            assert "저장되지 않았습니다" not in archive.inner_text()
            assert page.locator("#sandbox").evaluate("el=>el.scrollWidth<=el.clientWidth")
            saved_text = archive.inner_text()
            with page.expect_download() as downloaded:
                archive.get_by_text("저장한 회의록 JSON").click()
            saved = json.loads(downloaded.value.path().read_bytes())
            assert saved["meeting"]==app.latest["meeting"]
            assert saved["model_check"]["target"]==app.latest["model_check"]["target"]
            expect(archive.locator(".model-window")).to_contain_text("12:05 → 12:35 UTC")
            # Tuples of model features are arrays on the wire.
            assert saved["models"]==json.loads(json.dumps(app.latest["models"],allow_nan=False))
            assert archive.locator(".model-values").count()==3
            assert archive.locator(".vote-explanation").count()==6
            assert saved["model_check"]["diagnostics"]==app.latest["model_check"]["diagnostics"]
            trend = saved["models"]["votes"][0]["features"][0]
            assert f"5봉 전 대비 {trend:+.4f}%" in saved_text
            assert "규칙 방향 제안 없음" in saved_text
            assert saved["rule_inputs"]["close_5_ago"]==app.latest["bars"][-6]["close"]
            assert saved["orders_enabled"] is False and code not in json.dumps(saved)
            assert not set(saved).intersection({"news","account","history","receipts","bars","observations",
                                                "archive_revision"})
            page.get_by_text("거절 테스트",exact=True).click()
            page.get_by_text("거절 처리했습니다.",exact=True).wait_for()
            page.get_by_text("승인 테스트",exact=True).click()
            page.get_by_text("프리미엄 체험",exact=True).wait_for()
            page.get_by_text("해지 테스트",exact=True).click()
            page.get_by_text("해지했습니다.",exact=True).wait_for()
            page.get_by_text("로그아웃",exact=True).click()
            page.locator("#login-code").wait_for()
            assert page.locator("#sandbox details").count()==0
            assert code not in page.content()
            # Keep reading the saved meeting after the market has moved.
            clock[0] = NOW + timedelta(minutes=10)
            with patch("agents.analysis_app.fetch_public",return_value=market(2)):
                app.update("market")
            assert app.latest["close_ms"]!=saved["close_ms"]
            with page.expect_response("**/api/analysis"):
                page.evaluate("document.querySelector('#refresh').click()")
            page.locator("#login-code").fill(code)
            page.get_by_text("로그인",exact=True).click()
            page.locator("#sandbox details summary").click()
            archive.wait_for()
            assert archive.inner_text()==saved_text
            assert code not in page.content()
            # Archive export includes only saved evidence, never removal keys or receipts.
            save.click()
            summaries = page.locator("#sandbox details summary")
            expect(summaries).to_have_count(2)
            with page.expect_download() as downloaded:
                page.get_by_text("전체 회의록 JSON",exact=True).click()
            bundle = json.loads(downloaded.value.path().read_bytes())
            assert set(bundle)=={"paper_only","orders_enabled","history"}
            assert bundle["paper_only"] and not bundle["orders_enabled"]
            assert bundle["history"][1]==saved
            assert bundle["history"][0]["close_ms"]==app.latest["close_ms"]
            assert code not in json.dumps(bundle) and "record_key" not in json.dumps(bundle)
            summaries.last.click()
            remove = page.get_by_text("이 회의록 삭제",exact=True)
            assert page.locator("#sandbox").evaluate("el=>el.scrollWidth<=el.clientWidth")
            removed_label = summaries.last.inner_text().split(" · ")[0]
            page.once("dialog",lambda dialog:dialog.dismiss())
            remove.click()
            expect(summaries).to_have_count(2)
            def confirm_one(dialog):
                assert removed_label in dialog.message
                dialog.accept()
            page.once("dialog",confirm_one)
            remove.click()
            expect(page.locator("#account-status")).to_contain_text("한 건을 삭제")
            expect(summaries).to_have_count(1)
            expect(save).to_be_disabled()
            page.locator("#close-account").click()
            page.locator("#profile").click()
            expect(summaries).to_have_count(1)
            assert removed_label not in summaries.inner_text()
            summaries.click()
            page.once("dialog",lambda dialog:dialog.accept())
            remove.click()
            expect(save).to_be_enabled()
            expect(summaries).to_have_count(0)
            expect(page.get_by_text("전체 회의록 JSON",exact=True)).to_have_count(0)
            warnings = []
            def cancel_delete(dialog):
                warnings.append(dialog.message)
                dialog.dismiss()
            page.once("dialog",cancel_delete)
            page.get_by_text("계정 삭제",exact=True).click()
            assert len(warnings)==1 and "모의 결제 내역" in warnings[0] and "기기에 남습니다" in warnings[0]
            expect(save).to_be_enabled()
            page.once("dialog",lambda dialog:dialog.accept())
            page.get_by_text("계정 삭제",exact=True).click()
            page.locator("#login-code").wait_for()
            assert not page.evaluate("document.cookie")
            page.locator("#close-account").click()
            # A failed worker suppresses all panel claims without losing the rules.
            with patch("agents.analysis_app.isolated",side_effect=ValueError("test")), \
                    patch("agents.analysis_app.fetch_public",return_value=market(2)):
                app.update("market")
            page.locator('nav [href="#meeting"]').click()
            page.locator("#refresh").click()
            page.get_by_text("모델 교차 검토 · 미제공",exact=True).wait_for()
            assert page.locator("#meeting .analyst").count()==6
            assert page.locator("#health.good").is_visible()
            assert "보류" in page.locator("#rounds").inner_text()
            assert page.locator("#meeting .model-alignment,#meeting .model-inputs,#meeting .vote-diagnostics").count()==0
            page.locator('nav [href="#home"]').click()
            expect(page.locator("#outcome b")).to_have_text("미제공")
            expect(page.locator("#ballot-window")).to_be_hidden()
            expect(page.locator("#ballot-window")).to_be_empty()
            assert page.locator("#agents .model-side").all_text_contents()==["미제공"]*3+["—"]*3
            expect(page.locator("#agents .ballot-probability")).to_have_count(0)
            expect(page.locator("#agents .signal")).to_have_count(6)
            check_rejected_exit(page,app)
            # A later verified window permits recovery and a strictly prior daily refit.
            for i in (155,288):
                clock[0] = NOW + timedelta(minutes=5*i)
                with patch("agents.analysis_app.fetch_public",return_value=market(i)):
                    app.update("market")
            page.locator("#refresh").click()
            page.locator("#model-review").wait_for()
            assert "288봉마다 갱신" in page.locator("#model-review").inner_text()
            assert "86개 대조" in page.locator("#model-review").inner_text()
            expect(page.locator("#notice")).to_contain_text("공통 봉이 없어")
            clock[0] += timedelta(minutes=5)
            # Exercise real diagnostics and bounds for a neutral-only fixture.
            panel = app.advisory.panel
            neutral = tuple(replace(model,weights=fixture.weights) for model,fixture in
                            zip(panel.models,forced_panel(2,2,2).models,strict=True))
            advisory = replace(app.advisory,panel=replace(panel,models=neutral))
            with patch.object(app,"advisory",advisory), \
                    patch("agents.analysis_app.fetch_public",return_value=market(289)):
                app.update("market")
            assert app.latest["model_check"]["limits"]["excluded_consensus"]==["LONG","SHORT"]
            page.locator("#refresh").click()
            page.locator(".fit-warning").wait_for()
            expect(page.locator("#chart-continuity")).to_be_empty()
            assert "상승·하락 합의 불가" in page.locator("#rounds").inner_text()
            assert page.evaluate("document.body.scrollWidth<=innerWidth")
            page.locator("#export").click()
            page.locator("#report-models").filter(has_text="상승·하락 합의 불가").wait_for()
            assert page.evaluate("document.body.scrollWidth<=innerWidth")
            page.locator('nav [href="#home"]').click()
            check_chart_recovery(page,app,clock)
            # Keep the prior verified chart and publish only safe waiting metadata.
            clock[0] += timedelta(minutes=5)
            scheduled=app.report()
            scheduled["market_waits"]={"bybit":dict(
                reason="POLL_SCHEDULE",source="SCHEDULE",remaining_seconds=2)}
            notice=page.locator("#notice")
            with patch.object(app,"report",return_value=scheduled):
                page.locator("#refresh").click()
                expect(notice).to_contain_text("Bybit 차트 · 모의 원장 대기")
                assert "요청 제한" not in notice.inner_text()
                page.locator("#export").click()
                expect(page.locator("#report-waits")).to_contain_text("약 2초 후 확인")
            # The scheduled refresh must happen before the ordinary delayed
            # chart retry. The open report keeps its original wait estimate.
            expect(notice).not_to_contain_text("모의 원장 대기",timeout=8000)
            expect(page.locator("#report-waits")).to_contain_text("약 2초 후 확인")
            page.locator('nav [href="#home"]').click()
            with patch("agents.analysis_app.fetch_public",return_value={"retCode":10006,"retMsg":"private-message"}):
                app.update("market")
            blocked = HTTPError("private-url",503,"private-message",{"Retry-After":"620"},None)
            with patch("agents.analysis_app.fetch_public",side_effect=blocked):
                app.update("reference")
            page.locator("#refresh").click()
            notice=page.locator("#notice")
            expect(notice).to_contain_text("Bybit 차트 · 요청 제한")
            expect(notice).to_contain_text("OKX 차트 · 거래소 일시 중단")
            assert "초 후 요청 가능" in notice.inner_text()
            assert "시세 검증 실패" not in notice.inner_text()
            assert "수집 지연" in page.locator("#health").inner_text()
            assert page.evaluate("document.body.scrollWidth<=innerWidth")
            page.locator("#export").click()
            expect(page.locator("#report-waits")).to_contain_text("조회 당시 Bybit 차트")
            with page.expect_download() as out:
                page.locator("#json").click()
            raw=out.value.path().read_bytes()
            saved=json.loads(raw)
            assert saved["status"]=="DELAYED" and saved["orders_enabled"] is False
            assert saved["chart_incidents"]["bybit"]["attempts"]==1
            assert saved["chart_incidents"]["okx"]["reason"]=="SERVER"
            assert saved["market_waits"]["bybit"]["reason"]=="MARKET_RATE_LIMITED"
            assert 300<saved["market_waits"]["okx"]["remaining_seconds"]<=620
            assert b"private-message" not in raw and b"private-url" not in raw
            assert not errors, errors
            check_archive_lock(browser,app,mobile_webkit)
            check_preview_startup(browser,app,mobile_webkit)
            check_installation(browser,app,mobile_webkit)
            check_cost_impact(browser,mobile_webkit)
            check_desktop_history(browser,mobile_webkit)
            check_resolved_forecast(page,app,observers["okx"])
            assert not errors,errors
            browser.close()
        finally:
            server.shutdown()
            thread.join(3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mobile-webkit", action="store_true", help="emulate a touch phone in WebKit")
    parser.add_argument("--check-times-only", action="store_true", help="exercise optional display clocks in isolation")
    run(**vars(parser.parse_args()))
