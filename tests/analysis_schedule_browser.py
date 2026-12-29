"""Private KST scheduler via HTTP, simulated market clock and a closed tab."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
import os
import sys

from playwright.sync_api import expect, sync_playwright

from agents.analysis_accounts import Accounts
from agents.analysis_app import Research, WorkspaceServer, handler
from agents.paper_room_advisors import TRAIN_BARS
from test_paper_room_advisors import history
from test_paper_room_observation_log import observation
from test_paper_room_observer import NOW, market


def exercise(browser, mobile, folder, capture=None):
    clock = [NOW]
    app = Research(history(TRAIN_BARS), public=True, observers={"bybit": observation(folder, "bybit")},
                   clock=lambda: clock[0])
    for key in app.next_attempt:
        app.next_attempt[key] = float("inf")
    with patch("agents.analysis_app.fetch_public", return_value=market()):
        app.update("market")
        app.update("bybit")
    ledger = app.report()["observations"]["bybit"]["ledger"]
    with WorkspaceServer(("127.0.0.1", 0), handler(app)) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        accounts = Accounts(folder/"private", base, clock=lambda: clock[0].timestamp())
        workspace = handler(app, accounts)
        server.RequestHandlerClass = workspace
        Thread(target=server.serve_forever, daemon=True).start()
        context = browser.new_context(viewport=dict(width=320, height=688) if mobile else dict(width=1320, height=880),
                                      has_touch=True, is_mobile=mobile, timezone_id="America/Los_Angeles")
        errors, requests = [], []

        def open_tab():
            page = context.new_page()
            page.set_default_timeout(15000)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("request", lambda r: requests.append(r.post_data_json["action"])
                    if r.url.endswith("/api/desk") else None)
            page.goto(base + "/dashboard")
            return page

        def panel(status):
            q("#ballots [data-inspect=COMMANDER]").tap()
            q("#desk-tabs [value=team]").tap()
            expect(q("#team-schedule")).to_have_attribute("data-status", status)
            q("#team-schedule > summary").tap()
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")

        def save(button="save", status=200):
            with page.expect_response(lambda r: r.url.endswith("/api/desk")
                                      and r.request.post_data_json["action"] == "schedule") as res:
                q("#schedule-"+button).tap()
            assert res.value.status == status
            config = res.value.request.post_data_json["config"]
            assert "audit" not in config or config["audit"] is True
            return res.value.json()

        def screenshot(label):
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            if capture:
                assert not q("#sandbox").is_visible() and not q("#account-body code").is_visible()
                q("#schedule-assessment").evaluate("""node=>{
                    const body=document.getElementById('desk-body')
                    body.scrollTop+=node.getBoundingClientRect().top-body.getBoundingClientRect().top-8
                }""")
                width = page.viewport_size["width"]
                page.screenshot(path=str(capture / f"{label}-{width}.png"))

        try:
            with patch("agents.analysis_schedule.POLL_SECONDS", 3600), workspace.scheduler.running():
                page = open_tab()
                q = page.locator
                q("#ballots [data-inspect=COMMANDER]").tap()
                q("#desk-tabs [value=team]").tap()
                expect(q("#team-schedule")).to_be_hidden()
                q("#desk-login").tap()
                page.get_by_text("체험 계정 생성", exact=True).tap()
                q("#account-body code").wait_for()
                q("#close-account").tap()
                panel("OFF")
                expect(q("#schedule-audit")).not_to_be_checked()
                q("#schedule-movement").fill("0.24")
                expect(q("#schedule-save")).to_be_disabled()
                q("#schedule-movement").fill("0.25")
                q("#schedule-interval").select_option("15")
                q("#schedule-morning").fill("21:00")
                q("#schedule-evening").fill("21:00")
                q("#schedule-refresh").tap()
                expect(q("#schedule-save")).to_be_enabled()
                expect(q("#schedule-morning")).to_have_value("21:00")
                first = save()
                assert first["version"] == 0 and first["schedule"]["revision"] == 1
                assert first["schedule"]["config"]["movement_bps"] == 25
                assert "audit" not in first["schedule"]["config"]
                expect(q("#schedule-next")).to_contain_text("21:00:30 KST")
                expect(q("#schedule-pause")).to_be_visible()
                page.close()
                assert not context.pages
                # No browser fetch or timer can have caused the new journal entry.
                clock[0] += timedelta(seconds=20)
                workspace.scheduler.tick()
                workspace.scheduler.tick()
                assert app.report()["observations"]["bybit"]["ledger"] == ledger
                page = open_tab()
                q = page.locator
                panel("ACTIVE")
                expect(q("#schedule-history li")).to_have_count(1)
                expect(q("#schedule-history li")).to_have_attribute("data-state", "DONE")
                expect(q("#schedule-history")).to_contain_text("회의 #1")
                expect(q("#schedule-history")).to_contain_text("15인 검토")
                expect(q("#schedule-history")).to_contain_text("아침 브리핑")
                expect(q("#schedule-history")).to_contain_text("일일 마감")
                q("#schedule-movement").fill("0.01")
                paused = save("pause")
                assert paused["schedule"]["status"] == "PAUSED"
                assert paused["schedule"]["config"] == first["schedule"]["config"]
                assert paused["team"]["finished"] and len(paused["team"]["opinions"]) == 15
                assert not paused["paper"]["history"] and not paused["orders_enabled"]
                assert paused["version"] == 3 and paused["scene"]["phase"] == "FINISHED"
                expect(q("#schedule-save")).to_be_disabled()
                q("#schedule-reset").tap()
                resumed = save()
                assert resumed["schedule"]["status"] == "ACTIVE"
                assert resumed["schedule"]["revision"] == 3
                # Stale edit from this screen versus a different authorized client.
                alt = dict(first["schedule"]["config"], interval=120, audit=True)
                response = context.request.post(base+"/api/desk", headers={"Origin": base},
                    data=dict(action="schedule", expected=3, owner=first["owner"], enabled=True, config=alt))
                assert response.ok
                q("#schedule-interval").select_option("30")
                assert save(status=409)["reason"] == "SCHEDULE_CONFLICT"
                expect(q("#schedule-conflict")).to_be_visible()
                expect(q("#schedule-current")).to_contain_text("5분마다 사후 평가 켬")
                expect(q("#schedule-audit")).not_to_be_checked()
                expect(q("#schedule-save")).to_be_disabled()
                expect(q("#schedule-interval")).to_have_value("30")
                q("#schedule-reset").tap()
                expect(q("#schedule-interval")).to_have_value("120")
                expect(q("#schedule-audit")).to_be_checked()
                assert save("pause")["schedule"]["config"] == alt
                page.reload()
                panel("PAUSED")
                expect(q("#schedule-history li")).to_have_count(1)
                expect(q("#schedule-audit")).to_be_checked()
                q("#schedule-interval").select_option("0")
                for off in q("#schedule-times button").all():
                    off.tap()
                q("#schedule-movement").fill("0")
                q("#schedule-positions").uncheck()
                q("#schedule-audit").tap()
                expect(q("#schedule-save")).to_be_disabled()
                expect(q("#schedule-notice")).to_contain_text("실행 조건을 하나 이상")
                q("#schedule-audit").tap()
                # A rejected save must not replace a pending audit-only change with stored triggers.
                with patch.object(workspace.scheduler, "_configure", side_effect=ValueError("SCHEDULE_INVALID")):
                    assert save(status=400)["reason"] == "SCHEDULE_INVALID"
                    expect(q("#schedule-notice")).to_contain_text("실행 조건을 확인하세요")
                expect(q("#schedule-interval")).to_have_value("0")
                expect(q("#schedule-audit")).to_be_checked()
                saved = save()
                assert saved["version"] == 3 and saved["schedule"]["config"] == {
                    "interval": 0, "morning": "", "evening": "", "weekly": "", "monthly": "",
                    "movement_bps": 0, "positions": False, "audit": True}
                expect(q("#schedule-mode")).to_contain_text("5분마다 사후 평가만")
                expect(q("#schedule-notice")).to_contain_text("예약을 저장했습니다")
                screenshot("audit-only")
                page.close()
                assert not context.pages
                # The publication bar is excluded. Six full bars mature at the seventh close.
                for step in range(1, 8):
                    clock[0] = NOW + timedelta(minutes=5*step)
                    observation(folder, "bybit", step)
                    with patch("agents.analysis_app.fetch_public", return_value=market(step)):
                        app.update("market")
                        app.update("bybit")
                    clock[0] += timedelta(seconds=20)
                    before = app.report()["observations"]["bybit"]["ledger"]
                    workspace.scheduler.tick()
                    workspace.scheduler.tick()
                    assert app.report()["observations"]["bybit"]["ledger"] == before
                page = open_tab()
                q = page.locator
                with page.expect_response(lambda r: r.url.endswith("/api/desk")
                                          and r.request.post_data_json["action"] == "view") as view:
                    panel("ACTIVE")
                result = view.value.json()
                runs = result["schedule"]["history"]
                assert len(runs) == 8 and runs[0]["state"] == "DONE"
                assert runs[0]["topics"] == ["audit"] and runs[0]["seq"] is None and runs[0]["audit_seq"] == 4
                assert all(r["state"] == "SKIPPED" and r["seq"] is None and r.get("audit_seq") is None
                           for r in runs[1:7])
                assert result["version"] == 4 and result["team"] == saved["team"]
                assert result["audit"]["scored"] == 2 and result["audit"]["pending"] == 0
                assert {a["kind"]: a["audit_seq"] for a in result["audit"]["items"]} == {"RESEARCH": 4, "REVIEW": 4}
                assert result["paper"] == saved["paper"] and not result["orders_enabled"]
                latest = q("#schedule-history li").first
                expect(latest).to_have_attribute("data-state", "DONE")
                expect(latest).to_contain_text("21:35:00 KST")
                expect(latest).to_contain_text("사후 평가")
                expect(latest.locator(".schedule-records")).to_have_text("평가 #4")
                expect(q("#schedule-history li").last.locator(".schedule-records")).to_have_text("회의 #1")
                expect(q("#schedule-audit")).to_be_checked()
                screenshot("audit-done")
                # Turning off this optional check restores the original request shape.
                q("#schedule-interval").select_option("60")
                q("#schedule-audit").tap()
                reverted = save()
                assert reverted["version"] == 4 and "audit" not in reverted["schedule"]["config"]
                expect(q("#schedule-mode")).to_contain_text("예약 회의 때 사후 평가")
                expect(q("#schedule-audit")).not_to_be_checked()
                # The next committee runs with the authenticated research tab
                # still open. Only the scheduler may create these three events.
                q("#schedule-interval").select_option("15")
                enabled = save()
                assert enabled["version"] == 4
                expect(q("#schedule-next")).to_contain_text("21:45:30 KST")
                assert set(requests) - {"watch"} == {"schedule", "view"}, requests
                requests.clear()
                for step in (8, 9):
                    clock[0] = NOW + timedelta(minutes=5*step)
                    observation(folder, "bybit", step)
                    with patch("agents.analysis_app.fetch_public", return_value=market(step)):
                        app.update("market")
                        app.update("bybit")
                clock[0] += timedelta(seconds=20)
                with page.expect_response(lambda r: r.url.endswith("/api/desk")
                                          and r.request.post_data_json["action"] == "view", timeout=20000) as synced:
                    workspace.scheduler.tick()
                    workspace.scheduler.tick()
                latest = synced.value.json()
                assert latest["version"] == 7 and latest["team"]["seq"] == 5
                assert latest["team"]["finished"] and latest["scene"]["phase"] == "FINISHED"
                assert latest["paper"] == saved["paper"] and latest["orders_enabled"] is False
                expect(q("#schedule-history li").first).to_contain_text("회의 #5")
                expect(q("#floor-phase")).to_contain_text("회의 종료")
                assert set(requests) == {"watch", "view"} and requests.count("view") == 1, requests
                print("Visible tab followed scheduled meeting #5 without writing", flush=True)
                page.evaluate("window.dispatchEvent(new Event('offline'))")
                expect(q("#team-schedule")).to_be_hidden()
                expect(q("#schedule-history li")).to_have_count(0)
                expect(q("#schedule-mode")).to_be_empty()
                assert not errors and set(requests) == {"watch", "view"}, (errors, requests)
                print("WebKit 320" if mobile else "Chromium 1320",
                      "KST / no tab / 15 / pause / conflict / reload / audit-only +7 / opt-out / offline")
        finally:
            context.close()
            server.shutdown()


if __name__ == "__main__":
    capture = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if capture:
        capture.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as play:
        for mobile, engine, path in ((False, play.chromium, "CHROMIUM_PATH"), (True, play.webkit, "WEBKIT_PATH")):
            with TemporaryDirectory() as folder:
                browser = engine.launch(executable_path=os.environ.get(path))
                try:
                    exercise(browser, mobile, Path(folder), capture)
                finally:
                    browser.close()
