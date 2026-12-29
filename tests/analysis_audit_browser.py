"""Exercise the private forward audit with a local synthetic Bybit observer."""
from datetime import timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from agents import analysis_audit, analysis_committee_archive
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

    def advance(step):
        clock[0] = NOW + timedelta(minutes=step * 5)
        if step:
            observation(folder, "bybit", step)
        with patch("agents.analysis_app.fetch_public", return_value=market(step)):
            app.update("market")
            app.update("bybit")

    advance(0)
    with WorkspaceServer(("127.0.0.1", 0), handler(app)) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        accounts = Accounts(folder / "private", base, clock=lambda: clock[0].timestamp())
        server.RequestHandlerClass = handler(app, accounts)
        Thread(target=server.serve_forever, daemon=True).start()
        page = browser.new_page(viewport={"width": 320, "height": 688} if mobile else {"width": 1320, "height": 880},
                                has_touch=True, is_mobile=mobile)
        page.set_default_timeout(15000)
        errors, audits = [], []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        q = page.locator
        opener = q("#ballots [data-inspect=COMMANDER]")
        team = q("#desk-tabs [value=team]")
        panel = q("#team-audit")
        run = q("#audit-run")
        items = q("#audit-items > details")
        save = q("#archive-save")
        archive_status = q("#archive-status")

        def export_summary(current, *, assessed):
            version = current["version"]
            with page.expect_download() as download, page.expect_response(
                    lambda r: r.url.endswith("/api/desk") and r.request.post_data_json["action"] == "archive") as reply:
                save.tap()
            assert reply.value.request.post_data_json == dict(action="archive", owner=current["owner"], expected=version)
            assert reply.value.ok and reply.value.headers["cache-control"] == "no-store"
            record, = reply.value.json()["archive"]["items"]
            expect(archive_status).to_contain_text("종료 회의 1건 · 제외 1건")
            assert download.value.suggested_filename == f"space-bar-committee-v{version}.txt"
            text = download.value.path().read_text(encoding="utf-8")
            assert current["owner"] not in text and "request_id" not in text and "frame" not in text
            assert "SHIELD" in text and "손익" in text and "적중" in text
            assert f'검토 #{record["seq"]} · 종료 #{record["finish_seq"]}' in text
            assert f'검토 #{initial_review}' not in text
            if assessed:
                score = next(e for e in current["audit"]["items"] if e["seq"] == record["seq"])
                assert score["status"] == "SCORED" and record["assessment"]["audit_seq"] == score["audit_seq"]
                assert f'평가 #{score["audit_seq"]}' in text and f'{score["change_pct"]}%' in text
            else:
                assert record["assessment"] is None and "평가 없음" in text and "평가 #" not in text
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")

        def monitor(req):
            if req.url.endswith("/api/desk") and req.post_data_json["action"] == "audit":
                audits.append(req.post_data_json)

        def reopen():
            page.reload()
            opener.tap()
            team.tap()
            expect(panel).to_be_visible()
            assert not panel.evaluate("e=>e.open")
            q("#team-audit > summary").tap()
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")

        def command(action, selector=None, stale=False):
            with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                      r.request.post_data_json["action"] == action, timeout=32000) as reply:
                q(selector or "#desk-" + action).tap()
            response = reply.value
            if stale:
                assert response.status == 400 and response.json()["reason"] == "AUDIT_STALE"
                expect(q("#desk-notice")).to_contain_text("최신 Bybit 시세")
                return
            assert response.ok, (action, response.status, response.text()[:80])
            expect(q("#desk-notice")).to_contain_text("저장했습니다")
            data = response.json()
            assert data["paper_only"] and not data["orders_enabled"]
            return data

        try:
            page.on("request", monitor)
            page.goto(base + "/dashboard")
            opener.tap()
            team.tap()
            expect(panel).to_be_hidden()
            q("#desk-login").tap()
            page.get_by_text("체험 계정 생성", exact=True).tap()
            q("#account-body code").wait_for()
            q("#close-account").tap()
            opener.tap()
            command("convene")
            initial = command("submit")
            assert initial["team"] is None and initial["audit"]["pending"] == 1
            team.tap()
            q("#team-audit > summary").tap()
            expect(items).to_have_count(1)
            expect(items.first).to_have_attribute("data-status", "PENDING")
            expect(run).to_be_disabled()
            command("research")
            initial_review = command("review")["version"]
            advance(1)
            reopen()
            revised = command("revise", "#team-revise")
            assert revised["audit"]["pending"] == 4
            expect(run).to_be_disabled()
            advance(8)
            reopen()
            expect(run).to_be_enabled()
            expect(q("#audit-items > details[data-status=READY]")).to_have_count(4)
            assert not audits

            # Expire only the server's market clock after the UI offered the action.
            clock[0] += timedelta(minutes=5)
            command("audit", "#audit-run", stale=True)
            assert len(audits) == 1
            advance(9)
            reopen()
            expect(run).to_be_enabled()
            before = app.report()["observations"]["bybit"]["ledger"]
            data = command("audit", "#audit-run")
            audit = data["audit"]
            assert len(audits) == 2 and all(set(r) == {"action", "owner", "expected", "request_id"} for r in audits)
            assert audits[0]["expected"] == audits[1]["expected"] == revised["version"]
            assert audit["scored"] == audit["total"] == 4 and not audit["pending"]
            assert not audit["used_for_book"] and not audit["orders_enabled"] and audit["paper_only"]
            stats = audit["statistics"]
            assert (stats["windows"], stats["overlaps"]) == (2, 1)
            assert data["paper"]["quantity"] == 0 and not data["paper"]["history"]
            assert data["team"] == revised["team"] and data["risk"] == revised["risk"]
            assert app.report()["observations"]["bybit"]["ledger"] == before
            expect(run).to_be_disabled()
            expect(q("#audit-statistics")).to_contain_text("이전 구간과 겹침 1개")
            expect(q("#audit-statistics")).to_contain_text("거래 손익이 아닙니다")
            q("#audit-breakdown > summary").tap()
            expect(q("#audit-agents details")).to_have_count(22)
            chart = q("#audit-agents details[data-group=TEAM][data-agent=CHART]")
            chart.locator("summary").tap()
            expect(chart).to_contain_text("오판")
            expect(chart).to_contain_text("유보")
            for item in audit["items"]:
                box = q(f'#audit-items > details[data-seq="{item["seq"]}"]')
                expect(box).to_have_attribute("data-status", "SCORED")
                box.locator("summary").tap()
                expect(box).to_contain_text("시가")
                expect(box.locator(".audit-row")).to_have_count(len(item["rows"]))
                if item["kind"] == "REVISE":
                    expect(box).to_contain_text("이전 의견")
                elif item["kind"] == "REVIEW":
                    expect(box).to_contain_text("다시 포함하지 않습니다")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            reopen()
            expect(run).to_be_disabled()
            with page.expect_download() as download:
                q("#audit-export").tap()
            doc = json.loads(download.value.path().read_bytes())
            assert doc == audit and data["owner"] not in json.dumps(doc)
            assert len(audits) == 2

            # An earlier scored review cannot stand in for the unreviewed revision.
            command("finish", "#team-finish")
            reopen()
            save.tap()
            expect(archive_status).to_contain_text("저장할 종료 회의가 없습니다")
            command("research")
            command("review")
            finished = command("finish", "#team-finish")
            reopen()
            export_summary(finished, assessed=False)
            advance(16)
            reopen()
            final = command("audit", "#audit-run")
            reopen()
            export_summary(final, assessed=True)
            downloads = []
            page.on("download", lambda item: downloads.append(item))
            original = analysis_committee_archive.archive

            def damaged_archive(events, stamp):
                result = original(events, stamp)
                result["items"][0]["assessment"]["end_ms"] += 1
                return result

            with patch.object(analysis_committee_archive, "archive", side_effect=damaged_archive):
                save.tap()
                expect(archive_status).to_contain_text("저장 실패")
                expect(q("#risk-stop")).to_be_enabled()
            with patch.object(analysis_committee_archive, "archive", side_effect=OverflowError("TEAM_VERSION_CONFLICT")):
                save.tap()
                expect(archive_status).to_contain_text("저장 중단")
                expect(q("#archive-refresh")).to_be_visible()
            assert not downloads
            page.evaluate("window.dispatchEvent(new Event('offline'))")
            expect(panel).to_be_hidden()
            expect(archive_status).to_be_empty()
            expect(items).to_have_count(0)
            expect(q("#audit-agents")).to_be_empty()

            # Inject failures at the local server. In WebKit the service worker
            # can otherwise bypass Playwright's page routing after a reload.
            summary = analysis_audit.summary

            def invalid_projection(events, now):
                result = summary(events, now)
                # A final chair review intentionally has no analyst rows.
                record = next(e for e in result["items"] if e.get("rows"))
                record["rows"][0]["reference"] = '<img src=x onerror="window.injected=true">'
                return result

            page.reload()
            for error in (invalid_projection, ValueError("AUDIT_MISMATCH")):
                with patch.object(analysis_audit, "summary", side_effect=error) as broken:
                    opener.tap()
                    team.tap()
                    expect(q("#audit-status")).to_have_text("기록 검증 실패")
                    broken.assert_called_once()
                q("#team-audit > summary").tap()
                expect(run).to_be_disabled()
                expect(q("#audit-export")).to_be_disabled()
                expect(save).to_be_disabled()
                expect(q("#risk-stop")).to_be_enabled()
                expect(items).to_have_count(0)
                q("#desk-close").tap()
            assert not page.evaluate("window.injected") and not errors, errors
            print("WebKit 320" if mobile else "Chromium desktop",
                  "audit, revisions, overlap, stale, export, committee TXT, tamper OK")
        finally:
            page.close()
            server.shutdown()


if __name__ == "__main__":
    with sync_playwright() as pw, patch("agents.analysis_app.fetch_public", side_effect=AssertionError):
        for engine, path, mobile in ((pw.chromium, "CHROMIUM_PATH", False), (pw.webkit, "WEBKIT_PATH", True)):
            browser = engine.launch(executable_path=os.environ.get(path))
            try:
                with TemporaryDirectory() as folder:
                    exercise(browser, mobile, Path(folder))
            finally:
                browser.close()
