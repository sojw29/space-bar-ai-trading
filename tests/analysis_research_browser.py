"""Optional private WebGL replay with the same authenticated API as the desk."""
from pathlib import Path
import os
import sys
from threading import Thread
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from agents.analysis_accounts import Accounts
from agents.analysis_app import Research, WorkspaceServer, handler
from agents.historical_ohlcv_quality_v244 import read_history
from agents.paper_room_advisors import TRAIN_BARS
from agents.analysis_team_scene import scene
from test_paper_room_advisors import history
from analysis_viewport_browser import resize


def check_watch(page, base, saved, mobile):
    """Only a second client writes. The open desk follows committed changes."""
    q = page.locator
    endpoint = base + "/api/desk"
    calls = []

    def record(request):
        if request.url == endpoint:
            calls.append(request.post_data_json["action"])

    def incoming(action):
        return page.expect_response(lambda r: r.url == endpoint and
                                    r.request.post_data_json["action"] == action, timeout=16000)

    owner, version = saved["owner"], saved["version"]
    team = saved["team"]
    page.on("request", record)
    try:
        expect(q("#team-question")).to_have_value("")
        q("#team-question").blur()
        q("#floor-index").select_option(index=0)
        q("#floor-play").tap()
        with incoming("watch") as poll:
            expect(q("#floor-play")).to_have_text("재생 멈춤")
        assert poll.value.ok and poll.value.request.post_data_json == dict(action="watch", owner=owner)
        head = poll.value.json()
        assert set(head) == {"owner", "version", "session_expires", "session_remaining_ms",
                             "paper_only", "orders_enabled"}
        assert head["owner"] == owner and head["version"] == version
        assert head["session_expires"] == saved["session_expires"] and head["session_remaining_ms"] > 0
        assert head["paper_only"] is True and head["orders_enabled"] is False
        # A same-version check must not replace the room or stop the 5s replay.
        expect(q("#floor-index")).not_to_have_value("0", timeout=12000)
        expect(q("#floor-play")).to_have_text("재생 멈춤")
        assert "view" not in calls
        q("#floor-play").tap()
        q("#floor-index").select_option(index=15+len(team["review"]["exchanges"]))
        q("#floor-index").blur()
        if mobile:
            q("#research-floor > summary").tap()
            expect(q("#floor-agents")).to_have_count(0)
            resize(page, dict(width=320, height=568))
        else:
            canvas = q("#research-view canvas").element_handle()

        for action, phase, label, button in (("pause","PAUSED","일시정지","#team-resume"),
                                             ("resume","REVIEWED","검토 완료","#team-pause")):
            # This shares the session cookie, but cannot send a tab message
            # or directly update the page's optimistic state.
            with incoming("view") as updated:
                response = page.context.request.post(endpoint, headers={"Origin":base}, data=dict(
                    action=action, owner=owner, expected=version, request_id=os.urandom(16).hex(),
                    agent="ALL", source=team["source"], close_ms=team["close_ms"]))
                assert response.ok
                committed = response.json()
                version += 1
                assert committed["version"] == version and committed["scene"]["phase"] == phase
            assert updated.value.ok
            current = updated.value.json()
            assert current["owner"] == owner and current["version"] == version
            assert current["scene"] == committed["scene"] and current["team"]["questions"] == team["questions"]
            assert current["scene"]["entries"][-1]["kind"] == action.upper()
            expect(q("#floor-phase")).to_contain_text(label)
            expect(q(button)).to_be_enabled()
            expect(q("#team-sync-status")).not_to_be_empty()
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            if mobile:
                expect(q("#floor-agents,#research-view canvas")).to_have_count(0)
            else:
                assert canvas.evaluate("n=>n.isConnected && n===document.querySelector('#research-view canvas')")
                expect(q("#research-caption")).to_contain_text(label)
                expect(q("#floor-turn")).to_contain_text(team["questions"][-1]["question"])
        assert set(calls) == {"watch","view"} and calls.count("view") == 2
        if mobile:
            resize(page, dict(width=390, height=844))
            q("#research-floor > summary").tap()
            expect(q("#floor-turn")).to_contain_text(team["questions"][-1]["question"])
    finally:
        page.remove_listener("request", record)


def exercise(browser, base, samples, mobile, capture):
    width, height = (390,844) if mobile else (1320,960)
    page = browser.new_page(viewport=dict(width=width,height=height),has_touch=True,
                            is_mobile=mobile, reduced_motion="reduce" if mobile else "no-preference")
    q = page.locator
    errors, scripts = [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("request", lambda r: scripts.append(r.url) if r.url.endswith("research-office.js") else None)
    page.set_default_timeout(20000)
    page.goto(base+"/dashboard")
    q("#agents details").first.locator("summary").tap()
    q("#agents .inspect").first.tap()
    q("#desk-login").tap()
    page.get_by_text("체험 계정 생성",exact=True).tap()
    q("#account-body code").wait_for()
    q("#close-account").tap()

    def open_team():
        q("#ballots [data-inspect=COMMANDER]").tap()
        q("#desk-tabs [value=team]").tap()

    def command(button,action,phase):
        with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                                  r.request.post_data_json["action"]==action,timeout=32000) as response:
            q(button).tap()
        assert response.value.ok
        body=response.value.json()
        assert not body["orders_enabled"] and body["paper_only"]
        assert not body["scene_error"] and body["scene"]["phase"]==phase
        assert body["scene"]["closes"]==[item["close"] for item in samples[-45:]]
        expect(q("#desk-notice")).to_contain_text("저장했습니다")
        return body

    def screenshot(name,selector):
        assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
        q(selector).evaluate("""n=>{
            const body=document.getElementById('desk-body')
            body.scrollTop+=n.getBoundingClientRect().top-body.getBoundingClientRect().top-8
        }""")
        if not mobile:
            assert canvas.evaluate("""n=>{
                const box=n.getBoundingClientRect(), parent=n.parentElement.getBoundingClientRect()
                return ['left','right','top','bottom'].every(k=>Math.abs(box[k]-parent[k])<1)
            }"""),"The chart canvas CSS must not displace the 3D scene"
        assert q('#research-desk').evaluate("n=>n.scrollTop===0")
        if capture:
            page.screenshot(path=str(capture/(name+'-'+str(width)+'.png')))

    open_team()
    first=command("#desk-research","research","PUBLISHED")
    q("#research-floor>summary").tap()
    expect(q("#floor-agents button")).to_have_count(15)
    assert q("#floor-agents button").evaluate_all(
        "seats=>seats.every(b=>b.scrollWidth<=b.clientWidth && b.scrollHeight<=b.clientHeight)")
    assert not scripts
    # The team label is shorter than the analyst picker. In landscape the
    # close button must not steal touches from the rightmost tab.
    for w,h in [(844,390),(568,320),(320,568),(width,height)]:
        resize(page,dict(width=w,height=h))
        assert q("#research-desk").evaluate("""dialog=>{
            const team=dialog.querySelector('#desk-tabs [value=team]')
            const tab=team.getBoundingClientRect()
            const close=dialog.querySelector('#desk-close').getBoundingClientRect()
            const body=dialog.querySelector('#desk-body')
            const corner=document.elementFromPoint(tab.right-7,tab.top+5)
            return Math.min(close.width,close.height,tab.width,tab.height)>=44 &&
                close.bottom<=tab.top && team.contains(corner) &&
                dialog.scrollWidth<=dialog.clientWidth && body.scrollWidth<=body.clientWidth &&
                body.clientHeight>100
        }"""),(w,h)
    canvas=q("#research-view canvas")
    if not mobile:
        q("#research-3d").tap()
        expect(canvas).to_be_visible()
        expect(q("#research-caption")).to_contain_text("ATLAS")
    reviewed=command("#desk-review","review","REVIEWED")
    assert reviewed["team"]["opinions"]==first["team"]["opinions"]
    expect(q("#floor-phase")).to_contain_text("검토 완료")
    expect(q("#floor-votes")).to_contain_text("저장된 투표")
    turns=reviewed["team"]["review"]["exchanges"]
    if turns:
        q("#floor-index").select_option(index=15)
        expect(q("#floor-turn")).to_contain_text(turns[0]["text"])
        q("#floor-pair").tap()
        expect(q("#floor-turn")).to_contain_text(turns[1]["text"])
        expect(q("#floor-reference")).to_contain_text(turns[0]["reference"][:12])
        if not mobile:
            expect(q("#research-caption")).to_contain_text(turns[1]["speaker"]+" → "+turns[1]["target"])
        q("#floor-pair").tap()
        expect(q("#floor-turn")).to_contain_text(turns[0]["text"])
    if not mobile:
        expect(canvas).to_have_count(1)
        if turns:
            expect(q("#research-caption")).to_contain_text(turns[0]["speaker"]+" → "+turns[0]["target"])
        q("#research-table").tap()
        expect(q("#research-table")).to_have_attribute("aria-pressed","true")
        page.wait_for_timeout(2600)
        screenshot("review","#research-graphics")
    else:
        screenshot("review","#research-floor")
    q("#team-agent").select_option("CHART")
    question="추세 판단의 반대 근거는?"
    q("#team-question").fill(question)
    asked=command("#team-ask button","consult","REVIEWED")
    def latest_answer():
        seat=q("#floor-agents [data-agent=CHART]")
        seat.tap()
        expect(seat.locator("small")).to_have_count(2)
        expect(seat.locator("small").last).to_contain_text("투표")
        expect(q("#floor-latest")).to_contain_text("사용자 질문 답변")
        q("#floor-latest").press("Enter")
        expect(q("#floor-turn")).to_be_focused()
        expect(q("#floor-index")).to_have_value(str(15+len(turns)))
        expect(q("#floor-turn")).to_contain_text(question)
        expect(q("#floor-activity")).to_contain_text(f'기록 #{asked["scene"]["entries"][-1]["seq"]}')
        expect(q("#floor-pair")).to_be_hidden()
        expect(q("#floor-latest")).to_be_hidden()
        if not mobile and canvas.count():
            expect(q("#research-caption")).to_contain_text("CHART")
    latest_answer()
    assert asked["scene"]["entries"][-1]["turns"][0]["target"]=="OWNER"
    screenshot("answer","#floor-position")
    check_watch(page, base, asked, mobile)
    command("#team-pause","pause","PAUSED")
    expect(q("#floor-phase")).to_contain_text("일시정지")
    command("#team-resume","resume","REVIEWED")
    command("#team-finish","finish","FINISHED")
    expect(q("#floor-phase")).to_contain_text("회의 종료")
    if not mobile:
        expect(canvas).to_be_visible()
        q("#research-wide").tap()
        page.wait_for_timeout(2700)
        screenshot("finished","#research-graphics")
        canvas.evaluate("c=>c.getContext('webgl2').getExtension('WEBGL_lose_context').loseContext()")
        expect(q("#research-graphics-status")).to_contain_text("열 수 없습니다")
        expect(canvas).to_have_count(0)
        q("#research-3d").tap()
        expect(canvas).to_be_visible()
    else:
        assert not scripts
    q("#floor-agents [data-agent=CHART]").tap()
    q("#floor-detail").tap()
    expect(q("#desk-team details[data-agent=CHART]")).to_have_attribute("open","")
    q("#desk-tabs [value=detail]").tap()
    expect(q("#private-floor")).to_be_empty()
    page.reload()
    open_team()
    q("#research-floor>summary").tap()
    expect(q("#floor-phase")).to_contain_text("회의 종료")
    expect(canvas).to_have_count(0)
    latest_answer()
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}))")
    expect(q("#private-floor")).to_be_empty()
    # A malformed presentation must leave the authenticated minutes and
    # protective controls available. A fresh valid read clears the error.
    def damage(events, team):
        partial=scene(events,team)
        partial["closes"].pop()
        return partial

    page.reload()
    # Inject the incomplete response at the server boundary. Routing at the
    # page did not reliably intercept this desk read in mobile WebKit.
    with patch("agents.analysis_desk_store.scene", side_effect=damage) as damaged:
        open_team()
        expect(q("#private-floor")).to_contain_text("대조할 수 없습니다")
        assert damaged.called
        expect(q("#research-floor")).to_have_count(0)
        expect(q("#team-questions")).to_contain_text(question)
        expect(q("#risk-stop")).to_be_visible()
        q("#desk-close").tap()
    open_team()
    expect(q("#research-floor")).to_have_count(1)
    expect(q("#private-floor")).not_to_contain_text("대조할 수 없습니다")
    assert not errors,errors
    print(width, 'private HTTP / 15 seats /',len(turns),'exchanges / question / pause / resume / finish / reload / clear',
          'WebKit text only' if mobile else 'WebGL loss and retry',flush=True)
    page.close()


def run(csv=None, capture=None):
    samples=read_history(csv)[-TRAIN_BARS:] if csv else history(TRAIN_BARS)
    research=Research(samples)
    with TemporaryDirectory() as folder, sync_playwright() as pw:
        with WorkspaceServer(("127.0.0.1",0),handler(research)) as server:
            base=f"http://127.0.0.1:{server.server_port}"
            accounts=Accounts(Path(folder),base)
            server.RequestHandlerClass=handler(research,accounts,three_dir=Path(os.environ["THREE_DIR"]))
            Thread(target=server.serve_forever,daemon=True).start()
            try:
                for mobile,engine,path in ((False,pw.chromium,"CHROMIUM_PATH"),(True,pw.webkit,"WEBKIT_PATH")):
                    args=[] if mobile else ["--enable-webgl","--use-gl=angle","--use-angle=swiftshader","--disable-gpu-sandbox"]
                    browser=engine.launch(executable_path=os.environ.get(path),args=args)
                    try:
                        exercise(browser,base,samples,mobile,capture)
                    finally:
                        browser.close()
            finally:
                server.shutdown()


if __name__=="__main__":
    run(*map(Path,sys.argv[1:]))
