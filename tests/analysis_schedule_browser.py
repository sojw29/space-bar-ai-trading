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
from analysis_research_browser import hold_workers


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
        # CI supplies the same local Three package as the research room suite.
        graphics = not mobile and bool(os.environ.get("THREE_DIR"))
        workspace = handler(app, accounts, three_dir=Path(os.environ["THREE_DIR"]) if graphics else None)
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

        def advance(step):
            clock[0] = NOW + timedelta(minutes=5*step)
            observation(folder, "bybit", step)
            with patch("agents.analysis_app.fetch_public", return_value=market(step)):
                app.update("market")
                app.update("bybit")

        def meeting(index, analysis, assessment, previous=None):
            row = q("#schedule-history li").nth(index)
            text = f"분석 #{analysis} · 회의 #{analysis+1}"
            if previous:
                text += f" · 이전 의견 평가 #{previous}"
            expect(row.locator(".schedule-records")).to_have_text(text)
            expect(row.locator(".schedule-assessment")).to_have_text("이번 회의 평가 "+assessment)
            assert row.evaluate("n=>n.scrollWidth<=n.clientWidth")
            return row

        def scored(review, receipt):
            assert review["kind"] == "REVIEW" and review["status"] == "SCORED"
            assert review["prior_seq"] == review["seq"]-1 and review["audit_seq"] == receipt
            return f'#{receipt} · BTC 6봉 {review["change_pct"]:+.4f}%'

        def screenshot(label, anchor=None):
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            if capture:
                assert not q("#sandbox").is_visible() and not q("#account-body code").is_visible()
                (anchor or q("#schedule-assessment")).evaluate("""node=>{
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
                meeting(0, 1, "대기")
                expect(q("#schedule-history")).to_contain_text("15인 검토")
                expect(q("#schedule-history")).to_contain_text("아침 브리핑")
                expect(q("#schedule-history")).to_contain_text("일일 마감")
                screenshot("meeting-pending", q("#schedule-history"))
                q("#schedule-movement").fill("0.01")
                paused = save("pause")
                assert paused["schedule"]["status"] == "PAUSED"
                assert paused["schedule"]["config"] == first["schedule"]["config"]
                assert paused["team"]["finished"] and len(paused["team"]["opinions"]) == 15
                assert not paused["paper"]["history"] and not paused["orders_enabled"]
                assert paused["version"] == 3 and paused["scene"]["phase"] == "FINISHED"
                run, = paused["schedule"]["history"]
                assert run["seq"] == 1 and run["review_seq"] == 2 and run.get("audit_seq") is None
                assert [(a["seq"], a["status"]) for a in paused["audit"]["items"]] == [(2, "PENDING"), (1, "PENDING")]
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
                meeting(0, 1, "대기")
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
                    advance(step)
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
                assert all(r["review_seq"] is None for r in runs[:7]) and runs[-1]["review_seq"] == 2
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
                expect(latest.locator(".schedule-assessment")).to_have_count(0)
                expect(q("#schedule-history .schedule-assessment")).to_have_count(1)
                review = result["audit"]["items"][0]
                assert review["seq"] == 2
                row = meeting(-1, 1, scored(review, 4))
                screenshot("meeting-scored", row)
                expect(q("#schedule-audit")).to_be_checked()
                screenshot("audit-done")
                # A lost pointer on a read-only response must never let the
                # receipt for the analysis substitute for the chair's own.
                original = workspace.scheduler.handle

                def orphan(cookie, body):
                    projection = original(cookie, body)
                    if body["action"] == "view":
                        projection["audit"]["items"][0]["prior_seq"] = None
                    return projection

                with patch.object(workspace.scheduler, "handle", orphan):
                    q("#schedule-refresh").tap()
                    assessment = row.locator(".schedule-assessment")
                    expect(assessment).to_contain_text("이번 회의 평가 확인 불가")
                    expect(assessment).not_to_contain_text("#4")
                    expect(assessment).not_to_contain_text("%")
                q("#schedule-refresh").tap()
                meeting(-1, 1, scored(review, 4))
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
                q("#research-floor>summary").tap()
                expect(q("#floor-round")).to_contain_text("기록 #1")
                recorded = q("#floor-turn").inner_text()
                if graphics:
                    q("#research-3d").tap()
                    expect(q("#research-view canvas")).to_be_visible()
                    expect(q("#research-caption")).to_contain_text("ATLAS")
                    # Observe the monitor texture without altering text or data.
                    monitor = page.evaluate_handle("""()=>{
                        const proto=CanvasRenderingContext2D.prototype, draw=proto.fillText
                        const probe={lines:[],restore(){proto.fillText=draw}}
                        proto.fillText=function(label,...args){
                            if(this.canvas.width===768 && this.canvas.height===512){
                                if(String(label).startsWith('기록 · ')) probe.lines=[]
                                probe.lines.push(String(label))
                            }
                            return draw.call(this,label,...args)
                        }
                        return probe
                    }""")
                else:
                    expect(q("#research-view canvas")).to_have_count(0)
                for step in (8, 9):
                    advance(step)
                clock[0] += timedelta(seconds=20)
                # Both phases share one unpublished batch. Even when the same
                # four roles are RUNNING the desk must change the work label.
                prior = q("#team-conclusion").inner_text()

                def scheduled_work(action):
                    reviewing = action == "review"
                    title = "의견 검산" if reviewing else "15명 독립 분석"
                    label = "저장 전 · " + ("의견 검산" if reviewing else "새 분석") + " · 예약 실행"
                    expect(q("#work-title")).to_contain_text(title+" · 예약 실행 · BYBIT", timeout=16000)
                    expect(q("#desk-state")).to_have_text("검산 중" if reviewing else "분석 중")
                    expect(q("#team-work [data-state=RUNNING]")).to_have_count(4)
                    # Research may already have completed specialist jobs using
                    # a separate worker. Review holds all four calculators.
                    idle = "[data-state=WAITING]" if reviewing else ":is([data-state=WAITING],[data-state=RETURNED])"
                    expect(q("#team-work "+idle)).to_have_count(11)
                    with page.expect_response(lambda r: r.url.endswith("/api/desk")
                                              and r.request.post_data_json["action"] == "watch") as poll:
                        screenshot("scheduled-"+action, q("#team-work"))
                    head = poll.value.json()
                    assert poll.value.ok and head["version"] == enabled["version"]
                    assert not {"team", "scene", "votes", "events", "schedule"}.intersection(head)
                    work = head["activity"]
                    assert set(work) == {"action", "source", "close_ms", "roles", "scheduled"}
                    assert work["scheduled"] is True and work["action"] == action and work["source"] == "BYBIT"
                    assert work["close_ms"] == app.report()["market"]["close_ms"]
                    assert work["roles"] == dict(q("#work-roles [data-agent]").evaluate_all(
                        "nodes=>nodes.map(n=>[n.dataset.agent,n.dataset.state])"))
                    # The worker is on a different Bybit candle, not a
                    # replay of #1. No provisional meeting number exists.
                    assert work["close_ms"]-enabled["team"]["close_ms"] == 45*60_000
                    active = "2025-01-01 21:45:00 KST"
                    shown = "열어 둔 기록 · 분석 #1 · BYBIT · 2025-01-01 21:00:00 KST 마감"
                    expect(q("#floor-work")).to_contain_text(label)
                    expect(q("#floor-work")).to_contain_text(active)
                    expect(q("#floor-work")).to_contain_text(shown)
                    stamps = q("#floor-work .work-stamp")
                    expect(stamps).to_have_text([active, "2025-01-01 21:00:00 KST"])
                    assert stamps.evaluate_all("""nodes=>nodes.every(node=>{
                        const range=document.createRange()
                        range.selectNodeContents(node)
                        return range.getClientRects().length===1 && node.scrollWidth<=node.clientWidth+1
                    })""")
                    assert q("#floor-turn").inner_text() == recorded
                    if graphics:
                        expect(q("#research-work")).to_contain_text(label)
                        expect(q("#research-scope-work")).to_contain_text(label)
                        expect(q("#research-work-close")).to_have_text("업무 기준 · BYBIT · "+active+" 마감")
                        expect(q("#research-record-close")).to_have_text(shown)
                        expect(q("#research-scope-closes")).to_have_text("업무 21:45 · 기록 #1 21:00 KST")
                        lines = monitor.evaluate("p=>p.lines")
                        assert any(label in s and "21:45 KST" in s for s in lines)
                        assert any("BTC 5분 차트 21:00 KST" in s for s in lines)
                    if reviewing:
                        screenshot("scheduled-closes", q("#research-scope" if graphics else "#floor-work"))
                    assert q("#team-conclusion").inner_text() == prior
                    expect(q("#schedule-history")).not_to_contain_text("회의 #6")

                watched = []

                def remember_watch(response):
                    if response.url.endswith("/api/desk") and response.request.post_data_json["action"] == "watch":
                        watched.append(response)

                page.on("response", remember_watch)
                with page.expect_response(lambda r: r.url.endswith("/api/desk")
                                          and r.request.post_data_json["action"] == "view", timeout=32000) as synced:
                    worker = Thread(target=workspace.scheduler.tick)
                    with hold_workers(review=True):
                        with hold_workers():
                            worker.start()
                            scheduled_work("research")
                        scheduled_work("review")
                    worker.join(timeout=10)
                    assert not worker.is_alive()
                    workspace.scheduler.tick()
                page.remove_listener("response", remember_watch)
                latest = synced.value.json()
                assert latest["version"] == 7 and latest["team"]["seq"] == 5
                committed = watched[-1].json()
                assert committed["version"] == latest["version"] and "activity" not in committed
                assert latest["team"]["finished"] and latest["scene"]["phase"] == "FINISHED"
                assert latest["paper"] == saved["paper"] and latest["orders_enabled"] is False
                assert latest["schedule"]["history"][0]["review_seq"] == 6
                meeting(0, 5, "대기")
                expect(q("#floor-phase")).to_contain_text("회의 종료")
                expect(q("#team-work")).to_be_hidden()
                expect(q("#work-title")).to_be_empty()
                expect(q("#work-roles")).to_be_empty()
                expect(q("#desk-state")).to_have_text("회의 종료")
                expect(q("#floor-work,#research-work-close,#research-record-close,#research-scope-closes")).to_have_count(0)
                expect(q("#research-floor")).not_to_contain_text("예약 실행")
                assert "activity" not in latest and "scheduled" not in latest
                if graphics:
                    # The replacement recording starts closed. Inspect its own
                    # monitor, not the retained lines from the disposed canvas.
                    expect(q("#research-view canvas")).to_have_count(0)
                    q("#research-floor>summary").tap()
                    expect(q("#floor-round")).to_contain_text("기록 #5")
                    q("#research-3d").tap()
                    expect(q("#research-view canvas")).to_be_visible()
                    expect(q("#research-caption")).to_contain_text("ATLAS")
                    expect(q("#research-caption")).not_to_contain_text("예약 실행")
                    lines = monitor.evaluate("p=>p.lines")
                    monitor.evaluate("p=>p.restore()")
                    monitor.dispose()
                    assert "ATLAS" in lines and not any("예약 실행" in s for s in lines)
                print("WebGL" if graphics else "Text", "scheduled research and review markers / cleared OK", flush=True)
                print("WebGL" if graphics else "Text", "scheduled 21:45 KST vs saved #1 21:00 KST / cleared OK", flush=True)
                assert set(requests) == {"watch", "view"} and requests.count("view") == 1, requests
                print("Visible tab followed analysis #5 and meeting #6 without writing", flush=True)
                page.evaluate("window.dispatchEvent(new Event('offline'))")
                expect(q("#team-schedule")).to_be_hidden()
                expect(q("#schedule-history li")).to_have_count(0)
                expect(q("#schedule-mode")).to_be_empty()
                assert not errors and set(requests) == {"watch", "view"}, (errors, requests)
                page.close()

                # The next closing report and independently opted-in audit
                # coincide. Its receipt belongs to #6, never the new #9.
                page = open_tab()
                q = page.locator
                panel("ACTIVE")
                q("#schedule-evening").fill("22:20")
                q("#schedule-interval").select_option("0")
                q("#schedule-audit").tap()
                assert save()["schedule"]["config"]["audit"]
                page.close()
                for step in range(10, 17):
                    advance(step)
                    if step < 16:
                        clock[0] += timedelta(seconds=20)
                        workspace.scheduler.tick()
                # The candles have matured but this slot's 30 s lag has not.
                page = open_tab()
                q = page.locator
                panel("ACTIVE")
                meeting(6, 5, "시점 도달")
                page.close()
                clock[0] += timedelta(seconds=20)
                workspace.scheduler.tick()
                workspace.scheduler.tick()
                page = open_tab()
                q = page.locator
                with page.expect_response(lambda r: r.url.endswith("/api/desk")
                                          and r.request.post_data_json["action"] == "view") as view:
                    panel("ACTIVE")
                mixed = view.value.json()
                current = mixed["schedule"]["history"][0]
                assert current["topics"] == ["evening", "audit"]
                assert (current["seq"], current["review_seq"], current["audit_seq"]) == (8, 9, 11)
                assert mixed["version"] == 11 and mixed["paper"] == saved["paper"] and not mixed["orders_enabled"]
                subjects = {item["seq"]: item for item in mixed["audit"]["items"]}
                assert subjects[9]["status"] == "PENDING" and "audit_seq" not in subjects[9]
                row = meeting(0, 8, "대기", previous=11)
                meeting(7, 5, scored(subjects[6], 11))
                screenshot("meeting-mixed", row)
                assert not errors and set(requests) <= {"schedule", "watch", "view"}, (errors, requests)
                print("WebKit 320" if mobile else "Chromium 1320",
                      "KST / no tab / 15 / pause / conflict / reload / audit-only +7 / opt-out / offline")

                # #6 is the oldest visible subject, but its paired analysis #5
                # falls just outside the recent 30. Do not infer the result from
                # a matching timestamp or the receipt printed for meeting #9.
                session, = [c for c in context.cookies(base) if c["name"] == accounts.name]
                cookie = accounts.name + "=" + session["value"]
                page.close()
                store, snapshot = workspace.scheduler.desk, app.report()
                version = mixed["version"]
                for _ in range(27):
                    for action in ("convene", "submit"):
                        body = dict(action=action, owner=mixed["owner"], expected=version,
                                    request_id=f"{version+1:032x}", agent="ALL", source="BYBIT",
                                    close_ms=snapshot["market"]["close_ms"])
                        extended = store.handle(cookie, body, lambda: snapshot)
                        version = extended["version"]
                recent = extended["audit"]
                assert (version, recent["total"], recent["scored"], recent["pending"]) == (65, 33, 4, 29)
                assert len(recent["items"]) == 30 and recent["items"][-3:] == [subjects[n] for n in (9, 8, 6)]
                # The new proposal is allowed to change, the book is not.
                assert dict(extended["paper"], proposal=None) == dict(mixed["paper"], proposal=None)
                assert not extended["orders_enabled"] and not extended["paper"]["history"]

                requests.clear()
                page = open_tab()
                q = page.locator
                panel("ACTIVE")
                meeting(7, 5, "확인 불가")
                q("#schedule-interval").select_option("30")
                q("#team-audit > summary").tap()
                button, status = q("#audit-history"), q("#history-status")

                def check_history(opened):
                    row = meeting(7, 5, scored(subjects[6], 11) if opened else "확인 불가")
                    meeting(0, 8, "대기", previous=11)
                    expect(q("#schedule-interval")).to_have_value("30")
                    expect(q("#schedule-notice")).to_contain_text("저장하지 않은 변경")
                    expect(q("#schedule-save")).to_be_enabled()
                    if opened:
                        expect(row.locator("small").filter(has_text="전체 감사").first).to_be_visible()
                    else:
                        expect(row.locator(".schedule-assessment")).not_to_contain_text("#11")
                        expect(q("#history-items > details")).to_have_count(0)
                    return row

                def read_all(jump=False):
                    with page.expect_response(lambda r: r.url.endswith("/api/desk")
                                              and r.request.post_data_json["action"] == "audit_history") as reply:
                        if jump:
                            q("#schedule-history li").nth(7).get_by_role("button", name="회의 #6 평가 기록 열기").tap()
                        else:
                            button.tap()
                    assert reply.value.ok
                    doc = reply.value.json()
                    assert doc["owner"] == mixed["owner"] and doc["version"] == version
                    assert doc["audit_history"]["audit"]["items"] == recent["items"] + [subjects[n] for n in (5, 2, 1)]
                    expect(status).to_contain_text("전체 33건")
                    expect(q("#history-items > details")).to_have_count(30)
                    if jump:
                        review = q('#history-items details[data-seq="6"]')
                        expect(review).to_have_js_property("open", True)
                        expect(review).to_contain_text("감사 #11")
                        expect(q('#history-items details[open]')).to_have_count(1)
                        screenshot("schedule-review", review)
                    return check_history(True)

                check_history(False)
                screenshot("meeting-full-history", read_all())
                q("#history-close").tap()
                check_history(False)
                q("#team-audit > summary").tap()
                read_all(jump=True)

                # Damage only the older analysis in the read-only response.
                # A failed re-read must also retract the earlier valid display.
                def broken_link(cookie, body):
                    doc = original(cookie, body)
                    if body["action"] == "audit_history":
                        older = doc["audit_history"]["audit"]["items"][30]
                        assert older == subjects[5]
                        older["rows"][0]["reference"] = ""
                    return doc

                with patch.object(workspace.scheduler, "handle", broken_link):
                    button.tap()
                    expect(status).to_contain_text("조회 실패")
                check_history(False)
                read_all()
                assert store.handle(cookie, dict(action="view"), None)["version"] == version
                assert set(requests) <= {"view", "watch", "audit_history"} and requests.count("audit_history") == 4

                # Revocation in another client must clear both the history
                # and the restored schedule assessment on the next page check.
                expect(q("#history-next")).to_be_enabled()
                accounts.handle(dict(action="logout", account=mixed["owner"]), cookie, None)
                q("#history-next").tap()
                expect(q("#team-schedule")).to_be_hidden()
                expect(q("#schedule-history li")).to_have_count(0)
                expect(q("#history-items > details")).to_have_count(0)
                expect(status).to_be_empty()
                assert not errors, errors
                print("WebKit 320" if mobile else "Chromium 1320",
                      "33 subjects / #5 outside recent 30 / #6 receipt #11 / draft / close / invalid / logout")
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
                args = [] if mobile else ["--enable-webgl", "--use-gl=angle", "--use-angle=swiftshader", "--disable-gpu-sandbox"]
                browser = engine.launch(executable_path=os.environ.get(path), args=args)
                try:
                    exercise(browser, mobile, Path(folder), capture)
                finally:
                    browser.close()
