"""Private KST scheduler via HTTP, simulated market clock and a closed tab."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
import os

from playwright.sync_api import expect, sync_playwright

from agents.analysis_accounts import Accounts
from agents.analysis_app import Research, WorkspaceServer, handler
from agents.paper_room_advisors import TRAIN_BARS
from test_paper_room_advisors import history
from test_paper_room_observation_log import observation
from test_paper_room_observer import NOW, market


def exercise(browser, mobile, folder):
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
            return res.value.json()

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
                alt = dict(first["schedule"]["config"], interval=120)
                response = context.request.post(base+"/api/desk", headers={"Origin": base},
                    data=dict(action="schedule", expected=3, owner=first["owner"], enabled=True, config=alt))
                assert response.ok
                q("#schedule-interval").select_option("30")
                assert save(status=409)["reason"] == "SCHEDULE_CONFLICT"
                expect(q("#schedule-conflict")).to_be_visible()
                expect(q("#schedule-save")).to_be_disabled()
                expect(q("#schedule-interval")).to_have_value("30")
                q("#schedule-reset").tap()
                expect(q("#schedule-interval")).to_have_value("120")
                save("pause")
                page.reload()
                panel("PAUSED")
                expect(q("#schedule-history li")).to_have_count(1)
                assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                page.evaluate("window.dispatchEvent(new Event('offline'))")
                expect(q("#team-schedule")).to_be_hidden()
                expect(q("#schedule-history li")).to_have_count(0)
                assert not errors and set(requests) == {"schedule", "view"}, (errors, requests)
                print("WebKit 320" if mobile else "Chromium 1320", "KST / no tab / 15 / pause / conflict / reload / offline")
        finally:
            context.close()
            server.shutdown()


if __name__ == "__main__":
    with sync_playwright() as play:
        for mobile, engine, path in ((False, play.chromium, "CHROMIUM_PATH"), (True, play.webkit, "WEBKIT_PATH")):
            with TemporaryDirectory() as folder:
                browser = engine.launch(executable_path=os.environ.get(path))
                try:
                    exercise(browser, mobile, Path(folder))
                finally:
                    browser.close()
