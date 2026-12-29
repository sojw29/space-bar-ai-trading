"""Exercise the private legacy analyst desk with real HTTP, cookies and SQLite."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from playwright.sync_api import expect, sync_playwright

from agents.analysis_accounts import Accounts
from agents.analysis_app import Research, WorkspaceServer, handler
from agents.analysis_desk_evidence import NAMES
from agents.paper_room_advisors import TRAIN_BARS
from test_paper_room_advisors import history


def exercise(browser, base, mobile, *, online=False, capture=None):
    page = browser.new_page(viewport={"width":390,"height":844} if mobile else {"width":1320,"height":880},
                            has_touch=True, is_mobile=mobile)
    errors = []
    page.on("pageerror",lambda exc:errors.append(str(exc)))
    page.set_default_timeout(15000)
    page.goto(base + "/dashboard")
    q = page.locator
    q("#agents details").first.wait_for()
    if online:
        q("#health.good").wait_for(timeout=45000)
    if not online:
        expect(q("#office-link")).to_be_hidden()
    q("#agents details").first.locator("summary").tap()
    expect(q("#agents details").first).to_contain_text("반대 근거")
    q("#agents .inspect").first.tap()
    expect(q("#desk-login")).to_be_visible()
    expect(q("#desk-content")).to_contain_text("20봉 이동평균")
    expect(q("#desk-content")).to_contain_text("재검토 조건")
    q("#desk-login").tap()
    page.get_by_text("체험 계정 생성",exact=True).tap()
    q("#account-body code").wait_for()
    q("#close-account").tap()
    q("#agents .inspect").first.tap()
    expect(q("#desk-run")).to_be_enabled()
    expect(q("#desk-meta")).to_contain_text("Bybit" if online else "과거 CSV")

    def request(button):
        with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                  r.request.post_data_json["action"]!="view") as res:
            q(button).tap()
        assert res.value.ok, (button,res.value.status,res.value.text()[:80])
        result = res.value.json()
        expect(q("#desk-notice")).to_contain_text("저장했습니다")
        assert result["orders_enabled"] is False and result["paper_only"] is True
        return result["events"][-1]["data"]

    for name in NAMES:
        q("#desk-name").select_option(name)
        expect(q("#desk-content .desk-heading")).to_contain_text(name)
        expect(q("#desk-state")).to_have_text("판단 유보" if name=="QUANT" else "분석 완료")
        event = request("#desk-run")
        assert list(event["rows"])==[name]
        row = event["rows"][name]
        for key in ("evidence","counter","risk","result","invalid_if"):
            expect(q("#desk-content")).to_contain_text(row[key])
        assert row["metrics"]
        if capture and name=="ATLAS":
            page.screenshot(path=str(capture/"desk.png"))
        assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
        expect(q("#desk-run")).to_have_text("재분석 요청")
    assert request("#desk-run")["rows"]==event["rows"]
    full = request("#desk-all")
    assert set(full["rows"])==set(NAMES)
    expect(q("#desk-content .desk-compare")).to_have_count(7)
    q("#desk-content .desk-compare").first.tap()
    q("#desk-question").fill("반대 근거와 위험은?")
    response = request("#desk-ask button")
    for key in ("counter","risk"):
        expect(q("#desk-answer")).to_contain_text(response["rows"]["ATLAS"][key])
    start = request("#desk-convene")
    lines = start["discussion"]
    assert {s["agent"] for s in lines}==set(NAMES)
    assert any(s["target"] and s["agent"]!=s["target"] for s in lines)
    expect(q(".desk-speech")).to_have_count(len(lines))
    expect(q("#desk-content")).to_contain_text("참석 중")
    if capture:
        page.screenshot(path=str(capture/"committee.png"))
    page.reload()
    q("#ballots [data-tab=meeting]").tap()
    expect(q("#desk-submit")).to_be_enabled()
    expect(q(".desk-speech")).to_have_count(len(lines))
    expect(q("#desk-run")).to_have_text("추가 분석")
    update = request("#desk-run")
    assert update["meeting_id"]==start["meeting_id"] and update["discussion"]==lines
    q("#desk-question").fill("판단 변경 조건")
    assert request("#desk-ask button")["meeting_id"]==start["meeting_id"]
    final = request("#desk-submit")
    assert final["rows"]==full["rows"] and final["meeting_id"]==start["meeting_id"]
    expect(q("#desk-content")).to_contain_text("최종 의견 제출 완료")
    expect(q("#desk-content")).to_contain_text(final["rows"]["COMMANDER"]["result"])
    expect(q("#desk-submit")).to_be_hidden()
    page.reload()
    q("#ballots [data-inspect=COMMANDER]").tap()
    expect(q("#desk-run")).to_be_enabled()
    q("#desk-tabs [value=history]").tap()
    expect(q("#desk-content")).to_contain_text("최종 의견 제출")
    q("#desk-content details summary").first.tap()
    expect(q("#desk-content details").first).to_contain_text(final["rows"]["COMMANDER"]["evidence"])
    if mobile:
        for width,height in ((844,390),(320,688),(390,844)):
            page.set_viewport_size({"width":width,"height":height})
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            assert page.evaluate("document.body.scrollWidth<=innerWidth")
    page.evaluate("window.dispatchEvent(new Event('offline'))")
    expect(q("#desk-state")).to_have_text("서버 연결 실패")
    expect(q("#desk-run")).to_be_hidden()
    assert not q(".desk-speech").count()
    page.evaluate("window.dispatchEvent(new Event('online'))")
    q("#desk-retry").tap()
    expect(q("#desk-run")).to_be_enabled()
    expect(q("#desk-content")).to_contain_text("최종 의견 제출")
    q("#desk-tabs [value=team]").tap()
    expect(q("#desk-research")).to_be_enabled()
    expect(q("#desk-ask")).to_be_hidden()
    with page.expect_response(lambda r:r.url.endswith("/api/desk"), timeout=32000) as response:
        q("#desk-research").tap()
    assert response.value.ok
    team=response.value.json()["team"]
    assert team["review"] is None and len(team["opinions"])==15
    assert all(o["status"]!="ERROR" for o in team["opinions"])
    expect(q("#desk-team details")).to_have_count(15)
    expect(q("#desk-team")).to_contain_text("WHALE")
    expect(q("#desk-team")).to_contain_text("SHIELD")
    if capture:
        page.screenshot(path=str(capture/"research.png"))
    page.reload()
    q("#ballots [data-inspect=COMMANDER]").tap()
    q("#desk-tabs [value=team]").tap()
    expect(q("#desk-review")).to_be_enabled()
    with page.expect_response(lambda r:r.url.endswith("/api/desk")) as response:
        q("#desk-review").tap()
    assert response.value.ok
    reviewed=response.value.json()["team"]
    assert reviewed["opinions"]==team["opinions"]
    verdict=reviewed["review"]
    assert verdict["entry_blocked"] and not verdict["orders_enabled"]
    expect(q("#team-conclusion")).to_contain_text(verdict["reason"])
    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
    q("#desk-tabs [value=history]").tap()
    expect(q("#desk-content")).to_contain_text("최종 의견 제출")
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}))")
    expect(q("#research-desk")).to_be_hidden()
    assert not q("#desk-content").inner_html()
    assert not errors,errors
    print("WebKit mobile" if mobile else "Chromium desktop",final["source"],final["close_ms"],
          len(lines),"speeches,",final["rows"]["COMMANDER"]["result"],"research",verdict["decision"],flush=True)
    page.close()


def run():
    research = Research(history(TRAIN_BARS))
    with TemporaryDirectory() as folder, sync_playwright() as pw:
        with WorkspaceServer(("127.0.0.1",0),handler(research)) as server:
            base=f"http://127.0.0.1:{server.server_port}"
            accounts=Accounts(Path(folder),base)
            server.RequestHandlerClass=handler(research,accounts)
            Thread(target=server.serve_forever,daemon=True).start()
            try:
                for mobile,engine,path in ((False,pw.chromium,"CHROMIUM_PATH"),(True,pw.webkit,"WEBKIT_PATH")):
                    browser=engine.launch(executable_path=os.environ.get(path))
                    try:
                        exercise(browser,base,mobile)
                    finally:
                        browser.close()
            finally:
                server.shutdown()


if __name__=="__main__":
    run()
