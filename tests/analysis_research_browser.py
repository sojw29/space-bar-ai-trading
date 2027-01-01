"""Optional private WebGL replay with the same authenticated API as the desk."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from subprocess import TimeoutExpired
import json
import os
import sys
from threading import Event, Thread
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from agents.analysis_accounts import Accounts
from agents.analysis_app import Research, WorkspaceServer, handler
from agents.analysis_schedule import Scheduler
from agents.analysis_team import isolated
from agents.analysis_team_session import calculate
from agents.analysis_team_answers import answer, replies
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
        held_detail = q("#floor-detail").element_handle()
        q("#floor-play").tap()
        # Holding the original speaker's detail through a replay tick must
        # neither pause playback nor open the next analyst's opinion.
        held_detail.focus()
        page.keyboard.down("Space")
        try:
            with incoming("watch") as poll:
                expect(q("#floor-play")).to_have_text("재생 멈춤")
            expect(q("#floor-index")).not_to_have_value("0", timeout=12000)
        finally:
            page.keyboard.up("Space")
        assert not held_detail.evaluate("n=>n.isConnected")
        assert poll.value.ok and poll.value.request.post_data_json == dict(action="watch", owner=owner)
        head = poll.value.json()
        assert set(head) == {"owner", "version", "session_expires", "session_remaining_ms",
                             "paper_only", "orders_enabled"}
        assert head["owner"] == owner and head["version"] == version
        assert head["session_expires"] == saved["session_expires"] and head["session_remaining_ms"] > 0
        assert head["paper_only"] is True and head["orders_enabled"] is False
        # A same-version check must not replace the room or stop the 5s replay.
        expect(q("#floor-play")).to_have_text("재생 멈춤")
        assert "view" not in calls
        q("#floor-play").tap()
        q("#floor-index").select_option(index=15+len(team["review"]["exchanges"]))
        q("#floor-index").blur()
        # A second client saves another reply from the same analyst at the
        # same millisecond. Releasing a press on #N cannot open unseen #N+1.
        jump = q("#floor-recent-jump")
        held = jump.element_handle()
        older = team["questions"][-1]
        reading = q("#floor-activity").element_handle()
        question = "추세가 무효가 되는 조건은?"
        if not mobile:
            jump.evaluate("n=>n.scrollIntoView({block:'center'})")
            box = jump.bounding_box()
            page.mouse.move(box["x"]+box["width"]/2,box["y"]+box["height"]/2)
            page.mouse.down()
        try:
            with incoming("view") as updated:
                response = page.context.request.post(endpoint, headers={"Origin":base}, data=dict(
                    action="consult", owner=owner, expected=version, request_id=os.urandom(16).hex(),
                    agent=older["agent"], question=question, source=team["source"], close_ms=team["close_ms"]))
                assert response.ok
                following = response.json()
                team = following["team"]
                version += 1
            assert updated.value.json()["scene"] == following["scene"]
            assert team["questions"][-1]["created_ms"] == older["created_ms"]
            expect(jump).to_contain_text(f"#{version} CHART")
            assert not held.evaluate("node=>node.isConnected")
            expect(q("#floor-recent")).to_contain_text(f"최근 저장 #{version} ·")
            if not mobile:
                expect(q("#research-caption")).to_contain_text(f"최근 저장 #{version} ·")
        finally:
            if not mobile:
                page.mouse.up()
        expect(q("#floor-turn")).to_contain_text(older["question"])
        assert reading.evaluate("n=>n.isConnected && n===document.querySelector('#floor-activity')")
        jump.tap()
        expect(q("#floor-turn")).to_contain_text(question)
        expect(q("#floor-activity")).to_contain_text(f"기록 #{version}")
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
                expect(q("#floor-recent")).to_contain_text(f"최근 저장 #{version} ·")
                expect(q("#floor-recent-jump")).to_be_hidden()
                expect(q("#research-caption")).to_contain_text(f"최근 저장 #{version} ·")
                expect(q("#research-caption")).to_contain_text(label)
                expect(q("#floor-turn")).to_contain_text(team["questions"][-1]["question"])
        assert set(calls) == {"watch","view"} and calls.count("view") == 3
        if mobile:
            resize(page, dict(width=390, height=844))
            q("#research-floor > summary").tap()
            expect(q("#floor-turn")).to_contain_text(team["questions"][-1]["question"])
        return following
    finally:
        page.remove_listener("request", record)


@contextmanager
def hold_workers(*, review=False):
    # Keep the first four real jobs at the calculator boundary until the
    # browser observes them. Never substitute opinions or worker states.
    release=Event()
    target="agents.analysis_team_session.calculate" if review else "agents.analysis_team.isolated"
    compute=calculate if review else isolated

    def gated(observation):
        if not release.wait(18):
            raise TimeoutError
        return compute(observation)

    with patch(target,new=gated):
        try:
            yield
        finally:
            release.set()


@contextmanager
def hold_consult():
    release=Event()

    def gated(*args, **kwargs):
        if not release.wait(22):
            raise TimeoutError
        return answer(*args, **kwargs)

    with patch("agents.analysis_team_session._answer", new=gated):
        try:
            yield
        finally:
            release.set()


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

    def command(button,action,phase,while_running=None):
        with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                                  r.request.post_data_json["action"]==action,timeout=32000) as response:
            if while_running:
                with hold_consult() if action=="consult" else hold_workers(review=action=="review"):
                    q(button).tap()
                    while_running()
            else:
                q(button).tap()
        assert response.value.ok
        submitted=response.value.request.post_data_json
        if action=="research":
            assert submitted["purpose"]=="STRATEGY"
        else:
            assert "purpose" not in submitted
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
            assert not q("#sandbox").is_visible() and not q("#account-body code").is_visible()
            page.screenshot(path=str(capture/(name+'-'+str(width)+'.png')))

    purpose, agenda = q("#team-purpose"), q("#team-agenda")
    reviewers = q("#team-focus")
    canvas=q("#research-view canvas")
    first_canvas=None

    def landscape_room(w,h):
        # Align the existing desk scroller to the camera controls. Every
        # corner of the 3D view must then fit without a second scroll.
        resize(page,dict(width=w,height=h))
        screenshot("landscape-"+str(w),"#research-graphics")
        metrics=canvas.evaluate("""c=>{
            const body=document.querySelector('#desk-body'), b=body.getBoundingClientRect()
            const controls=document.querySelector('#research-graphics')
            const view=c.getBoundingClientRect()
            const inside=r=>r.top>=b.top && r.bottom<=b.bottom && r.left>=b.left && r.right<=b.right
            return {desk:body.clientHeight,view:[view.width,view.height],fits:inside(view),
              controls:[...controls.querySelectorAll('button')].every(n=>{
                  const r=n.getBoundingClientRect()
                  return inside(r) && Math.min(r.width,r.height)>=44 &&
                      n.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))
              })}
        }""")
        print("WebGL landscape",w,h,metrics,flush=True)
        x,y=metrics["view"]
        assert metrics["fits"] and metrics["controls"] and y>=140 and abs(x/y-1.2)<.02,metrics

    def first_work():
        nonlocal first_canvas
        expect(q("#team-work [data-state=RUNNING]")).to_have_count(4,timeout=10000)
        expect(q("#team-work [data-state=WAITING]")).to_have_count(11)
        expect(q("#research-live-title")).to_contain_text("저장 전 · 첫 분석")
        expect(q("#research-live")).to_have_js_property("open",False)
        assert not scripts
        q("#research-live-title").tap()
        expect(q("#floor-work")).to_contain_text("저장 전 · 새 분석")
        seats=q("#research-live #floor-agents [data-agent][data-work]")
        expect(seats).to_have_count(15)
        expect(q("#floor-agents button,#research-floor,#floor-turn,#floor-index,#floor-votes,"
                 "#floor-follow,#desk-team,#team-round")).to_have_count(0)
        expect(q("#team-session")).to_be_hidden()
        expect(q("#desk-review")).to_be_disabled()
        expect(canvas).to_have_count(0)
        assert not scripts
        if not mobile:
            q("#research-3d").tap()
            expect(canvas).to_be_visible()
            expect(q("#research-caption")).to_contain_text("저장 전 · 첫 분석")
            expect(q("#research-work")).to_contain_text("저장 전 · 새 분석")
            expect(q("#research-work [data-work]")).to_have_count(4)
            expect(q("#research-wide")).to_be_hidden()
            expect(q("#research-table")).to_be_hidden()
            assert scripts
            first_canvas=canvas.element_handle()
        # The second poll must still describe the unpublished first round.
        with page.expect_response(lambda r:r.url==base+"/api/desk" and
                                  r.request.post_data_json["action"]=="watch",timeout=6000) as poll:
            screenshot("first-workers","#research-live" if mobile else "#research-graphics")
        head=poll.value.json()
        assert poll.value.ok and head["version"]==0 and head["paper_only"] and not head["orders_enabled"]
        activity=head["activity"]
        assert set(activity)=={"action","source","close_ms","roles"} and activity["action"]=="research"
        assert not {"team","scene","opinions","votes","events"}.intersection(head)
        roles=activity["roles"]
        assert len(roles)==15 and list(roles.values()).count("RUNNING")==4 and list(roles.values()).count("WAITING")==11
        assert dict(seats.evaluate_all("ns=>ns.map(n=>[n.dataset.agent,n.dataset.work])"))==roles
        if mobile:
            assert not scripts
            expect(canvas).to_have_count(0)
        else:
            assert first_canvas.evaluate("n=>n.isConnected && n===document.querySelector('#research-view canvas')")

    def review_while_watching(saved):
        team=saved["team"]
        failed={row["agent"] for row in team["opinions"] if row["status"]=="ERROR"}
        selected=q("#floor-index").input_value()
        original=q("#floor-turn").inner_text()

        def pending():
            expect(q("#work-title")).to_contain_text("의견 검산",timeout=10000)
            expect(q("#desk-state")).to_have_text("검산 중")
            expect(q("#work-note")).to_contain_text("검토 결과는 저장 후 공개")
            expect(q("#team-work [data-state=RUNNING]")).to_have_count(4)
            expect(q("#team-work [data-state=WAITING]")).to_have_count(11-len(failed))
            expect(q("#floor-work")).to_contain_text("저장 전 · 의견 검산")
            expect(q("#floor-phase")).to_have_text("의견 제출 완료")
            expect(q("#floor-votes")).to_be_empty()
            expect(q("#team-conclusion")).to_have_count(0)
            expect(q("#floor-index option")).to_have_count(15)
            expect(q("#floor-index")).to_have_value(selected)
            assert q("#floor-turn").inner_text()==original
            expect(q("#desk-review")).to_be_disabled()
            if failed:
                expect(q("#floor-agents [data-agent=CHART][data-work=EXCLUDED]")).to_contain_text("검산 제외")
                expect(q("#team-work [data-agent=CHART][data-state=EXCLUDED]")).to_contain_text("검산 제외")
            if not mobile:
                expect(q("#research-work")).to_contain_text("저장 전 · 의견 검산")
                expect(q("#research-work [data-work=RUNNING]")).to_have_text("검산 중")
                expect(q("#research-work [data-work=EXCLUDED]")).to_have_text("검산 제외")
                expect(q("#research-scope-work")).to_contain_text("저장 전 · 의견 검산")
                expect(q("#research-scope-answers")).to_be_empty()
                expect(q("#research-scope-more")).to_be_visible()
                if failed:
                    expect(q("#research-scope-more small")).to_contain_text("CHART 검산 제외")
            with page.expect_response(lambda r:r.url==base+"/api/desk" and
                                      r.request.post_data_json["action"]=="watch",timeout=6000) as poll:
                screenshot("review-exclusion" if failed else "review-workers",
                           "#team-work" if mobile else "#research-graphics")
            head=poll.value.json()
            assert poll.value.ok and head["version"]==saved["version"]
            assert set(head)=={"version","owner","paper_only","orders_enabled","session_expires",
                               "session_remaining_ms","activity"}
            roles=head["activity"]["roles"]
            assert head["activity"]==dict(action="review",source=team["source"],close_ms=team["close_ms"],roles=roles)
            assert set(roles)=={r["agent"] for r in team["opinions"]}
            assert {k for k,v in roles.items() if v=="EXCLUDED"}==failed
            for selector,attr in (("#work-roles","state"),("#floor-agents","work")):
                rendered=q(selector+" [data-agent]").evaluate_all(
                    "(nodes,key)=>nodes.map(n=>[n.dataset.agent,n.dataset[key]])",attr)
                assert dict(rendered)==roles
            if not failed:
                # A phone can sleep after the watch has left the server.
                # Advance only wall time for the response continuation, without
                # changing the authenticated payload or delaying the workers.
                expired=page.evaluate("""()=>new Promise(resolve=>{
                    const read=Response.prototype.json, now=Date.now
                    const finish=ok=>{
                        clearTimeout(timer)
                        Response.prototype.json=read
                        Date.now=now
                        resolve(ok)
                    }
                    const timer=setTimeout(()=>finish(false),6000)
                    Response.prototype.json=async function(...args) {
                        const data=await read.apply(this,args)
                        if (data.activity?.action==='review') {
                            Date.now=()=>now()+3000
                            setTimeout(()=>finish(document.querySelector('#team-work').hidden &&
                                document.querySelector('#floor-work').hidden &&
                                document.querySelector('#team-sync-status').textContent.includes('상태가 만료') &&
                                !document.querySelector('#floor-agents [data-work],#research-work')),0)
                        }
                        return data
                    }
                })""")
                assert expired, "sleeping watch published an expired calculation"
                expect(q("#team-work [data-state=RUNNING]")).to_have_count(4)
                expect(q("#team-sync-status")).not_to_contain_text("상태가 만료")
                expect(q("#floor-index")).to_have_value(selected)
                assert q("#floor-turn").inner_text()==original
                print(width,"watch expired across sleep and fresh review recovered OK",flush=True)

        result=command("#desk-review","review","REVIEWED",pending)
        assert result["version"]==saved["version"]+1
        assert result["team"]["opinions"]==team["opinions"]
        expect(q("#team-work")).to_be_hidden()
        expect(q("#work-roles [data-state],#floor-agents [data-work],#research-work")).to_have_count(0)
        expect(q("#floor-work")).to_be_hidden()
        if not mobile:
            expect(q("#research-scope")).to_be_hidden()
            expect(q("#research-scope-more small")).to_be_empty()
        expect(q("#floor-votes")).to_contain_text("저장된 투표")
        expect(q("#team-conclusion")).to_have_count(1)
        expect(q("#desk-state")).to_have_text("검토 완료")
        return result

    def check_reviewers(team):
        opinions={op["agent"]:op["opinion_id"] for op in team["opinions"]}
        rows={row["agent"]:row for row in team["focus"]}
        assert len(rows)==len(team["focus"]) and {"ATLAS","SHIELD","STRATEGY"}<=rows.keys()
        for agent,row in rows.items():
            assert set(row)=={"agent","reference","purposes","task"}
            assert row["reference"]==opinions[agent] and row["purposes"]==["STRATEGY"]
            assert row["task"] in ("GAPS","COUNTER","CONDITIONS","VERIFY")
        summary=reviewers.locator("summary")
        expect(summary).to_be_visible()
        if not summary.evaluate("s=>s.parentElement.open"):
            summary.tap()
        buttons=reviewers.locator("button[data-agent]")
        assert sorted(buttons.evaluate_all("bs=>bs.map(b=>b.dataset.agent)"))==sorted(rows)
        assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
        # Selecting a reviewer prepares the form only. No task is submitted.
        actions=[]
        def record(request):
            if request.url==base+"/api/desk":
                actions.append(request.post_data_json["action"])
        page.on("request",record)
        try:
            reviewers.locator("button[data-agent=STRATEGY]").tap()
            expect(q("#brief-round")).to_have_value(str(team["seq"]))
            expect(q("#brief-agent")).to_have_value("STRATEGY")
            expect(q("#brief-task")).to_have_value(rows["STRATEGY"]["task"])
            expect(q("#brief-question")).to_have_value("")
            expect(q("#brief-send")).to_be_enabled()
            q("#brief-direct").tap()
            expect(q("#team-ask")).to_be_visible()
            assert set(actions)<={"watch","view"}
        finally:
            page.remove_listener("request",record)
        if summary.evaluate("s=>s.parentElement.open"):
            summary.tap()

    def check_agenda():
        expect(purpose).to_have_value("")
        item=agenda.locator("[data-purpose=STRATEGY]")
        expect(item).to_be_visible()
        expect(item).to_have_attribute("data-agent",focus["agent"])
        expect(item).to_have_attribute("data-status",focus["status"])
        for text in ("전략 개발",focus["agent"],focus["reference"][:12]):
            expect(item).to_contain_text(text)
        expect(item.locator("p")).to_have_text(focus["lines"])
        amount=item.locator(".answer-amount").first
        expect(amount).to_contain_text("~")
        assert amount.evaluate("n=>n.scrollWidth<=n.clientWidth && n.clientHeight<=parseFloat(getComputedStyle(n).lineHeight)+1")
        assert item.evaluate("n=>n.scrollWidth<=n.clientWidth")

    def minutes():
        with page.expect_download() as download:
            q("#team-export").tap()
        raw=download.value.path().read_bytes()
        doc=json.loads(raw)
        assert doc["seq"]==first["team"]["seq"] and doc["finished"]
        assert doc["paper_only"] and not doc["orders_enabled"] and not doc["used_for_book"]
        assert first["owner"].encode() not in raw
        return doc

    def participation(result):
        # A written statement is already one of the 15 entries. Only actual
        # review and consultation speakers belong in the dialogue count.
        names=[o["agent"] for o in result["team"]["opinions"]]
        spoken=[turn["speaker"] for entry in result["scene"]["entries"]
                if entry["kind"] in ("REVIEW","CONSULT") for turn in entry["turns"]]
        expect(q("#floor-participation")).to_have_text(
            f"저장 기록 · 서면 15명 · 안건 보고 1명 · 문답 {len(set(spoken))}명 (중복 가능)")
        expect(q("#floor-index option")).to_have_count(15+len(spoken))
        seats=q("#floor-agents button").evaluate_all(
            "nodes=>nodes.map(n=>[n.dataset.agent,n.dataset.participation])")
        assert [seat[0] for seat in seats]==names
        for agent,role in seats:
            reporting=agent=="STRATEGY"
            assert role==(("BOTH" if reporting else "DIALOGUE") if agent in spoken
                          else ("AGENDA" if reporting else "WRITTEN"))

    open_team()
    expect(purpose).to_be_enabled()
    expect(purpose).to_have_value("")
    options=purpose.locator("option").evaluate_all("rows=>rows.map(n=>n.value)")
    assert len(options)==11 and set(options)=={"","MARKET","CANDIDATE","ASSET","EMERGENCY","POSITION",
                                               "LOSS","STRATEGY","WEEKLY","MONTHLY","DIRECT"}
    expect(agenda).to_be_hidden()
    expect(reviewers).to_be_hidden()
    # Routing can preselect a purpose. Only a separate user tap may publish.
    q("#desk-tabs [value=detail]").tap()
    q("#desk-question").fill("15인 BTC 긴급회의 열어줘")
    with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                              r.request.post_data_json["action"]=="assist") as routed:
        q("#desk-assist").tap()
    assert routed.value.ok and routed.value.json()["version"]==0
    assert routed.value.json()["suggestion"]==dict(view="RESEARCH",purpose="EMERGENCY")
    expect(purpose).to_have_value("EMERGENCY")
    expect(q("#desk-notice")).to_contain_text("아직 소집하지 않았습니다")
    expect(q("#desk-research")).to_be_focused()
    purpose.select_option("STRATEGY")
    expect(q("#private-floor")).to_be_empty()
    first=command("#desk-research","research","PUBLISHED",first_work)
    assert first["version"]==1
    assert all(o["status"]!="ERROR" for o in first["team"]["opinions"])
    expect(q("#team-work")).to_be_hidden()
    expect(q("#research-live,#team-work [data-agent],#research-work,#research-view canvas")).to_have_count(0)
    expect(q("#research-floor")).to_have_js_property("open",False)
    if not mobile:
        assert not first_canvas.evaluate("n=>n.isConnected")
    loaded=scripts.copy()
    focus,=first["team"]["agenda"]
    assert set(focus)=={"purpose","agent","reference","status","lines"}
    assert focus["purpose"]==focus["agent"]=="STRATEGY"
    source=next(o for o in first["team"]["opinions"] if o["agent"]=="STRATEGY")
    assert focus["reference"]==source["opinion_id"]
    assert focus["status"]=="PARTIAL"
    assert 1<=len(focus["lines"])<=5 and all(line.strip() for line in focus["lines"])
    bounds=source["metrics"]
    assert f'{bounds["low20"]:.8g}~{bounds["high20"]:.8g}' in focus["lines"][0]
    assert "독립 검증" in focus["lines"][-1]
    check_agenda()
    check_reviewers(first["team"])
    agenda.locator("[data-purpose=STRATEGY] button").tap()
    expect(q("#desk-team details[data-agent=STRATEGY]")).to_have_attribute("open","")
    q("#research-floor>summary").tap()
    recent, jump = q("#floor-recent"), q("#floor-recent-jump")
    expect(recent).to_have_attribute("role","status")
    expect(recent).to_contain_text("최초 서면 의견")
    expect(jump).to_be_hidden()
    expect(q("#floor-agents button")).to_have_count(15)
    participation(first)
    assert q("#floor-agents button").evaluate_all(
        "seats=>seats.every(b=>b.scrollWidth<=b.clientWidth && b.scrollHeight<=b.clientHeight)")
    assert scripts==loaded and (not scripts)==mobile
    expect(canvas).to_have_count(0)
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
    if not mobile:
        q("#research-3d").tap()
        expect(canvas).to_be_visible()
        expect(q("#research-caption")).to_contain_text("ATLAS")
    reviewed=review_while_watching(first)
    assert reviewed["team"]["agenda"]==[focus]
    check_agenda()
    screenshot("purpose","#team-agenda")
    expect(q("#floor-phase")).to_contain_text("검토 완료")
    expect(q("#floor-votes")).to_contain_text("저장된 투표")
    turns=reviewed["team"]["review"]["exchanges"]
    participation(reviewed)
    written=q("#floor-focus").get_by_role("button",name="STRATEGY 서면",exact=True)
    expect(written).to_have_attribute("aria-controls","floor-turn")
    written.tap()
    expect(q("#floor-turn")).to_be_focused()
    expect(q("#floor-index")).to_have_value(str(first["team"]["opinions"].index(source)))
    expect(q("#floor-turn b")).to_have_text("STRATEGY")
    expect(q("#floor-turn p")).to_have_text(source["summary"])
    expect(q("#floor-activity")).to_contain_text("최초 서면 의견")
    expect(q("#floor-reference")).to_contain_text(source["opinion_id"][:12])
    if mobile:
        screenshot("floor-role","#floor-participation")
    expect(recent).to_contain_text(f"상호 검토 · 발언 {len(turns)}건")
    expect(jump).to_be_hidden()
    if turns:
        q("#floor-index").select_option(index=15)
        expect(q("#floor-turn")).to_contain_text(turns[0]["text"])
        # A second challenge can keep the speaker but change the subject.
        if len(turns)>2:
            held=[q(selector).element_handle() for selector in ("#floor-detail","#floor-source")]
            q("#floor-index").select_option(index=17)
            assert all(not button.evaluate("n=>n.isConnected") for button in held)
            expect(q("#floor-detail")).to_have_text(turns[2]["speaker"]+" 분석 상세")
            expect(q("#floor-source")).to_have_text(turns[2]["target"]+" 근거 보기")
            q("#floor-index").select_option(index=15)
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
        surface=canvas.element_handle()
        cursor=q("#floor-index").input_value()
        landscape_room(844,390)
        landscape_room(568,320)
        resize(page,dict(width=width,height=height))
        assert surface.evaluate("n=>n.isConnected && n===document.querySelector('#research-view canvas')")
        expect(q("#floor-index")).to_have_value(cursor)
        expect(q("#research-table")).to_have_attribute("aria-pressed","true")
    else:
        screenshot("review","#research-floor")
    # A new commit is not the selected replay turn. Keep the cursor and
    # camera until the reader explicitly navigates to the respondent.
    selected=q("#floor-index").input_value()
    prior=q("#floor-turn").inner_text()
    q("#team-agent").select_option("CHART")
    question="추세 판단의 반대 근거는?"
    q("#team-question").fill(question)
    verify=dict(action="brief",owner=reviewed["owner"],expected=reviewed["version"],request_id=os.urandom(16).hex(),
                agent="CHART",task="VERIFY",round_seq=reviewed["team"]["seq"],reply_seq=0,question="다시 계산해 줘")
    handle=Scheduler.handle
    delayed,release=Event(),Event()

    def slow_watch(self,cookie,body):
        result=handle(self,cookie,body)
        if (body["action"]=="watch" and result.get("activity",{}).get("action")=="verify"
                and result.get("answering")==["CHART"]):
            # Deliver one real snapshot late, then withhold the next poll.
            first=not delayed.is_set()
            delayed.set()
            release.wait(1 if first else 12)
        return result

    def track_indicator(*, desk=False):
        # Observe the actual concurrent response dot and, optionally, the
        # running calculation lamp. Never inject a marker or a role index.
        return canvas.evaluate_handle("""async (canvas,desk)=>{
            const T=await import('/three/three.module.min.js')
            const proto=T.Scene.prototype, old=proto.onAfterRender, own=Object.hasOwn(proto,'onAfterRender')
            const state={point:null,clicks:0,restore(){
                canvas.removeEventListener('click',observe)
                if (own) proto.onAfterRender=old; else delete proto.onAfterRender
            }}
            const observe=e=>{if(e.isTrusted) state.clicks++}
            canvas.addEventListener('click',observe)
            proto.onAfterRender=function(renderer,scene,camera){
                old.apply(this,arguments)
                if (renderer.domElement!==canvas) return
                const dots=scene.children.find(m=>m.visible && m.isInstancedMesh &&
                    m.geometry.type==='SphereGeometry' && m.count===1)
                if (!dots) return
                let marker=dots,slot=0
                if (desk) {
                    const key=document.querySelector('#research-work [data-work=RUNNING]')
                    marker=scene.children.find(m=>m.visible && m.isInstancedMesh &&
                        m.geometry.type==='BoxGeometry' && m.count===15 && m.instanceColor)
                    if (!marker || !key) return
                    const running=new T.Color(getComputedStyle(key,'::before').backgroundColor).getHex()
                    const color=new T.Color(), matches=[]
                    for (let i=0;i<marker.count;i++) {
                        marker.getColorAt(i,color)
                        if (color.getHex()===running) matches.push(i)
                    }
                    if (matches.length!==1) return
                    slot=matches[0]
                    // Also observable in table zoom, when the desk itself lies
                    // outside the viewport. Compare actual room coordinates.
                    const ring=scene.children.find(m=>m.visible && m.geometry?.type==='RingGeometry'
                        && m.geometry.parameters.innerRadius===.51)
                    const dot=new T.Matrix4()
                    dots.getMatrixAt(0,dot)
                    if (ring && Math.hypot(ring.position.x-dot.elements[12],
                            ring.position.z-dot.elements[14])<.0001) state.speakerLamp=slot
                }
                const matrix=new T.Matrix4()
                marker.getMatrixAt(slot,matrix)
                const p=new T.Vector3().setFromMatrixPosition(matrix).applyMatrix4(marker.matrixWorld).project(camera)
                if (Math.abs(p.x)>=1 || Math.abs(p.y)>=1) return
                const r=canvas.getBoundingClientRect()
                state.point={x:(p.x+1)*r.width/2,y:(1-p.y)*r.height/2}
            }
            return state
        }""",desk)

    def tap_reply_dot():
        page.wait_for_function("probe=>!!probe.point",arg=probe,timeout=6000)
        point=probe.evaluate("probe=>probe.point")
        # A drag from the empty table to the active dot still generates
        # a native canvas click. It must not select the release target.
        canvas.hover()
        box=canvas.bounding_box()
        page.mouse.down()
        try:
            page.mouse.move(box["x"]+point["x"],box["y"]+point["y"])
        finally:
            page.mouse.up()
        assert probe.evaluate("probe=>probe.clicks") == 1
        expect(q("#floor-index")).to_have_value(selected)
        assert q("#floor-turn").inner_text()==prior
        canvas.tap(position=point)
        expect(q("#floor-turn b")).to_have_text("CHART")
        expect(q("#research-answering")).to_contain_text("CHART · 답변 담당")
        expect(q("#floor-receipt")).to_have_count(0)
        q("#floor-index").select_option(value=selected)
        assert q("#floor-turn").inner_text()==prior
        print("WebGL reply dot tap selected CHART and restored previous speech",flush=True)

    def during_consult():
        expect(q("#desk-state")).to_have_text("답변 요청 중")
        expect(q("#risk-stop")).to_be_enabled()
        expect(q("#team-answering")).to_contain_text("담당 CHART")
        expect(q("#floor-answering")).to_contain_text("CHART")
        expect(q("#floor-answering")).to_contain_text(f'현재 분석 #{reviewed["team"]["seq"]}')
        expect(q("#floor-agents [data-answering]")).to_have_count(1)
        expect(q("#floor-agents [data-agent=CHART]")).to_have_attribute("data-answering","true")
        expect(q("#floor-index")).to_have_value(selected)
        assert q("#floor-turn").inner_text()==prior and question not in q("#team-answering").inner_text()
        if not mobile:
            expect(q("#research-answering")).to_contain_text("1명")
            expect(q("#research-table")).to_have_attribute("aria-pressed","true")
            expect(q("#research-scope-answers")).to_contain_text(f'현재 분석 #{reviewed["team"]["seq"]} · 담당 CHART')
        screenshot("answering","#research-floor" if mobile else "#research-graphics")
        if not mobile:
            tap_reply_dot()
        # Observe DOM commits rather than racing two real-time assertions.
        # If work gets a fresh 2.5 s on arrival, the answering marker will
        # disappear a full second before the stale recalculation clears.
        result=page.evaluate("""body=>new Promise(resolve=>{
            const work=document.querySelector('#team-work'), answer=document.querySelector('#team-answering')
            const seat=document.querySelector('#floor-agents [data-agent=CHART]')
            let together=false
            const observer=new MutationObserver(()=>{
                if (!work.hidden && !answer.hidden) {
                    together=seat.dataset.work==='RUNNING' && seat.dataset.answering==='true'
                } else if (together) {
                    done(work.hidden && answer.hidden && !seat.dataset.work && !seat.dataset.answering &&
                         !document.querySelector('#research-work,#research-answering'))
                }
            })
            const done=ok=>{clearTimeout(timer);observer.disconnect();resolve(ok)}
            const timer=setTimeout(()=>done(false),10000)
            for (const node of [work,answer]) observer.observe(node,{attributeFilter:['hidden']})
            fetch('/api/desk',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
        })""",verify)
        assert delayed.is_set() and result, "Both indications must expire in one UI update"
        expect(q("#floor-index")).to_have_value(selected)
        assert q("#floor-turn").inner_text()==prior
        expect(q("#risk-stop")).to_be_enabled()

    if not mobile:
        page.emulate_media(reduced_motion="reduce")
        probe=track_indicator()
    # Only the consultation may commit. Keep the second client's calculation
    # gated until the journal version changes, then verify the conflict.
    try:
        with page.expect_response(lambda r:r.url==base+"/api/desk" and
                                  r.request.post_data_json.get("task")=="VERIFY",timeout=32000) as stale:
            with patch.object(Scheduler,"handle",new=slow_watch), hold_workers():
                asked=command("#team-ask button","consult","REVIEWED",during_consult)
    finally:
        release.set()
        if not mobile:
            probe.evaluate("probe=>probe.restore()")
            probe.dispose()
            page.emulate_media(reduced_motion="no-preference")
    assert stale.value.status==409 and asked["version"]==reviewed["version"]+1
    print(width,"delayed VERIFY + CONSULT watch expires together without changing replay OK",flush=True)
    expect(q("#team-answering")).to_be_empty()
    expect(q("#floor-agents [data-answering], #research-answering")).to_have_count(0)
    if not mobile:
        expect(q("#research-scope")).to_be_hidden()
        expect(q("#research-scope-answers")).to_be_empty()
    print(width,"consultation recipients, live desk, unchanged floor and stop available OK",flush=True)
    participation(asked)
    entry=asked["scene"]["entries"][-1]
    stamp=datetime.fromtimestamp(entry["created_ms"]/1000,timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    saved=f'최근 저장 #{entry["seq"]} · 사용자 질문에 CHART 답변'
    expect(recent).to_contain_text(saved)
    expect(recent).to_contain_text(asked["scene"]["source"]+" · "+stamp)
    expect(q("#floor-index")).to_have_value(selected)
    assert q("#floor-turn").inner_text()==prior
    expect(jump).to_have_attribute("aria-controls","floor-turn")
    expect(jump).to_contain_text(f'#{entry["seq"]} CHART 답변 보기')
    assert jump.evaluate("b=>b.getBoundingClientRect().height>=44 && b.scrollWidth<=b.clientWidth")
    if not mobile:
        expect(q("#research-caption")).to_contain_text(saved)
        expect(q("#research-caption")).not_to_contain_text(question)
        expect(q("#research-table")).to_have_attribute("aria-pressed","true")
    screenshot("recent","#floor-recent")
    if mobile:
        jump.tap()
    else:
        jump.press("Enter")
    expect(q("#floor-turn")).to_be_focused()
    expect(q("#floor-activity")).to_contain_text(f'기록 #{entry["seq"]}')
    expect(q("#floor-turn")).to_contain_text(question)
    expect(q("#floor-turn")).to_contain_text("CHART → 사용자")
    def latest_answer(reply):
        seat=q("#floor-agents [data-agent=CHART]")
        seat.tap()
        expect(seat.locator("small")).to_have_count(2)
        expect(seat.locator("small").last).to_contain_text("투표")
        expect(q("#floor-latest")).to_contain_text("사용자 질문 답변")
        q("#floor-latest").press("Enter")
        expect(q("#floor-turn")).to_be_focused()
        questions=reply["team"]["questions"]
        expect(q("#floor-index")).to_have_value(str(15+len(turns)+len(questions)-1))
        expect(q("#floor-turn")).to_contain_text(questions[-1]["question"])
        expect(q("#floor-activity")).to_contain_text(f'기록 #{reply["scene"]["entries"][-1]["seq"]}')
        expect(q("#floor-pair")).to_be_hidden()
        expect(q("#floor-latest")).to_be_hidden()
        if not mobile and canvas.count():
            expect(q("#research-caption")).to_contain_text("CHART")
    latest_answer(asked)
    assert asked["scene"]["entries"][-1]["turns"][0]["target"]=="OWNER"
    screenshot("answer","#floor-position")

    def monitor_text():
        # Observe the text actually written to the Three.js monitor texture.
        return page.evaluate_handle("""()=>{
            const proto=CanvasRenderingContext2D.prototype, original=proto.fillText
            const probe={frames:[],restore(){proto.fillText=original}}
            proto.fillText=function(label,...args){
                if(this.canvas.width===768 && this.canvas.height===512){
                    if(String(label).startsWith('기록 · ')) probe.frames.push([])
                    probe.frames.at(-1)?.push(String(label))
                }
                return original.call(this,label,...args)
            }
            return probe
        }""")

    if not mobile:
        # A private task changes neither the meeting nor its selected turn.
        monitor=monitor_text()
        try:
            surface=canvas.element_handle()
            turn=q("#floor-turn").inner_text()
            cursor=q("#floor-index").input_value()
            q("#brief-open").tap()
            q("#brief-agent").select_option("CHART")
            q("#brief-task").select_option("GAPS")
            q("#brief-question").fill("이번 서면 분석의 누락 자료를 확인해줘")
            result=command("#brief-send","brief","REVIEWED")
            item=result["dialogue"]["items"][-1]
            assert item["round_seq"]==asked["team"]["seq"] and item["agent"]=="CHART"
            assert result["scene"]==asked["scene"]
            expect(q("#floor-index")).to_have_value(cursor)
            assert q("#floor-turn").inner_text()==turn
            receipt=f'저장된 개인 답변 #{item["seq"]}'
            assert receipt in monitor.evaluate("p=>p.frames.at(-1) || []")
            q("#brief-direct").tap()
            q("#floor-agents [data-agent=ATLAS]").tap()
            expect(q("#research-receipt")).to_have_count(0)
            lines=monitor.evaluate("p=>p.frames.at(-1)")
            assert "ATLAS" in lines and receipt not in lines
            latest_answer(result)
            frames=monitor.evaluate("p=>p.frames")
            assert receipt in frames[-1] and "CHART → 사용자" in frames[-1]
            assert surface.evaluate("n=>n.isConnected && n===document.querySelector('#research-view canvas')")
            answer=item["replies"][0]["answer"].split(" 의견 ID ")[0]
            assert answer and all(text not in str(frames) for text in (answer,item["question"],question))
            asked=result
        finally:
            monitor.evaluate("p=>p.restore()")
            monitor.dispose()
    following=check_watch(page, base, asked, mobile)
    command("#team-pause","pause","PAUSED")
    expect(q("#floor-phase")).to_contain_text("일시정지")
    expect(recent).to_contain_text("회의 일시정지")
    expect(jump).to_be_hidden()
    command("#team-resume","resume","REVIEWED")
    expect(recent).to_contain_text("회의 재개")
    expect(jump).to_be_hidden()
    finished=command("#team-finish","finish","FINISHED")
    assert finished["team"]["agenda"]==[focus]
    check_agenda()
    expect(q("#floor-phase")).to_contain_text("회의 종료")
    expect(recent).to_contain_text("회의 종료")
    expect(jump).to_be_hidden()
    if not mobile:
        expect(canvas).to_be_visible()
        # The finished recording returns to desks, outside the table view.
        # Keep ATLAS selected while two independent real jobs run there.
        q("#research-table").tap()
        camera_hint=q("#research-graphics-status")
        expect(camera_hint).to_contain_text("개인 좌석은 ‘전체’")
        q("#floor-agents [data-agent=ATLAS]").tap()
        cursor=q("#floor-index").input_value()
        original=q("#floor-turn").inner_text()
        q("#brief-agent").select_option("CHART")
        q("#brief-task").select_option("VERIFY")
        q("#brief-question").fill("이 회의의 원래 자료로 다시 계산해줘")
        gate=Event()
        remote=dict(action="brief",task="ASK",agent="MEMORY",question="지난 회의의 판단 근거는?",
                    owner=finished["owner"],expected=finished["version"],request_id=os.urandom(16).hex(),
                    round_seq=finished["team"]["seq"],reply_seq=0)

        def wait_memory(*args,**kwargs):
            if args[1]=="MEMORY" and not gate.wait(24):
                raise TimeoutError
            return replies(*args,**kwargs)

        def show_desks():
            scope=q("#research-scope")
            expect(scope).to_be_visible(timeout=8000)
            expect(q("#research-scope-work")).to_contain_text(f'독립 재계산 · 분석 #{remote["round_seq"]}')
            expect(q("#research-scope-work")).to_contain_text("CHART 재계산 중")
            expect(q("#research-scope-answers")).to_contain_text(f'현재 분석 #{remote["round_seq"]} · 담당 MEMORY')
            expect(scope).not_to_contain_text(remote["question"])
            expect(q("#research-overview")).to_be_visible()
            roster=scope.text_content()
            expect(q("#research-table")).to_have_attribute("aria-pressed","true")
            expect(q("#risk-stop")).to_be_enabled()
            screenshot("table-assignments","#research-scope")
            landscape_room(844,390)
            lamp=track_indicator(desk=True)
            try:
                q("#research-overview").tap()
                page.wait_for_function("p=>!!p.point",arg=lamp,timeout=6000)
                desk_point=lamp.evaluate("p=>p.point")
            finally:
                lamp.evaluate("p=>p.restore()")
                lamp.dispose()
            expect(q("#research-wide")).to_have_attribute("aria-pressed","true")
            expect(camera_hint).to_be_empty()
            # Overview shows colored markers with no names. Keep the actual
            # assignments visible without changing the selected ATLAS replay.
            expect(q("#research-overview")).to_be_hidden()
            expect(scope).to_be_visible()
            expect(q("#research-scope-work")).to_contain_text(f'분석 #{remote["round_seq"]} · CHART 재계산 중')
            expect(q("#research-scope-answers")).to_have_text(f'답변 · 현재 분석 #{remote["round_seq"]} · 담당 MEMORY')
            expect(scope).not_to_contain_text(remote["question"])
            assert scope.evaluate("""n=>{
                const desk=document.querySelector('#desk-body').getBoundingClientRect()
                const r=n.getBoundingClientRect()
                return r.top>=desk.top && r.bottom<=desk.bottom && n.scrollWidth<=n.clientWidth
            }""")
            expect(q("#research-answering")).to_contain_text("1명")
            expect(q("#floor-index")).to_have_value(cursor)
            assert q("#floor-turn").inner_text()==original
            canvas.tap(position=desk_point)
            expect(q("#floor-turn b")).to_have_text("CHART")
            expect(q("#research-work")).to_contain_text("CHART 재계산 중")
            expect(q("#floor-agents [data-answering]")).to_have_attribute("data-agent","MEMORY")
            expect(q("#floor-phase")).to_have_text("회의 종료")
            q("#floor-index").select_option(value=cursor)
            assert q("#floor-turn").inner_text()==original
            print("WebGL desk lamp tap selected CHART during concurrent MEMORY answer OK",flush=True)
            q("#research-table").tap()
            expect(q("#research-overview")).to_be_visible()
            assert scope.text_content()==roster
            expect(q("#research-scope-answers")).to_contain_text("MEMORY")
            resize(page,dict(width=width,height=height))
            expect(q("#research-table")).to_have_attribute("aria-pressed","true")

        with page.expect_response(lambda r:r.url==base+"/api/desk" and
                                  r.request.post_data_json.get("request_id")==remote["request_id"]) as other:
            with patch("agents.analysis_team_dialogue.replies",new=wait_memory):
                try:
                    page.evaluate("""body=>{fetch('/api/desk',{method:'POST',
                        headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})}""",remote)
                    checked=command("#brief-send","brief","FINISHED",show_desks)
                finally:
                    gate.set()
        assert other.value.status==409 and checked["scene"]==finished["scene"]
        expect(q("#research-scope")).to_be_hidden()
        expect(q("#research-scope-answers")).to_be_empty()
        expect(q("#research-scope-work")).to_be_empty()
        print("WebGL zoom: concurrent desk roles, explicit overview and unchanged finished recording OK",flush=True)
        expect(camera_hint).to_contain_text("개인 좌석은 ‘전체’")
        q("#research-wide").tap()
        expect(camera_hint).to_be_empty()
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
    expect(q("#research-receipt")).to_have_count(0)
    page.reload()
    open_team()
    check_agenda()
    restored=minutes()
    assert restored["agenda"]==[focus] and restored["suggested_reviews"]==first["team"]["focus"]
    q("#research-floor>summary").tap()
    expect(q("#floor-phase")).to_contain_text("회의 종료")
    expect(canvas).to_have_count(0)
    latest_answer(following)
    follow=q("#floor-follow")
    expect(follow).not_to_be_checked()
    follow.tap()
    expect(follow).to_be_checked()
    purpose.select_option("LOSS")
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}))")
    expect(q("#private-floor")).to_be_empty()
    expect(agenda).to_be_empty()
    expect(reviewers.locator("button[data-agent]")).to_have_count(0)
    expect(purpose).to_have_value("")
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

    def wrong_citation(events, team):
        intact=scene(events,team)
        reply=team["questions"][-1]
        reply["answer"]="잘못 연결된 답변 의견 ID "+team["opinions"][0]["opinion_id"]
        return intact

    with patch("agents.analysis_desk_store.scene", side_effect=wrong_citation):
        open_team()
        expect(q("#private-floor")).to_contain_text("대조할 수 없습니다")
        expect(q("#team-questions")).to_contain_text("답변과 원본 의견을 대조할 수 없습니다")
        expect(q("#team-questions")).not_to_contain_text("잘못 연결된 답변")
        expect(q("#team-questions")).to_contain_text(question)
        expect(q("#risk-stop")).to_be_visible()
        q("#desk-close").tap()
    # Corrupt only the HTTP projection. A citation to another real role's
    # opinion must not leak into either the panel or the downloaded minutes.
    original_handle=Scheduler.handle
    def wrong_reviewer(self,cookie,body):
        result=original_handle(self,cookie,body)
        if body["action"]=="view":
            team=result["team"]
            reviewer=team["focus"][0]
            reviewer["reference"]=next(o["opinion_id"] for o in team["opinions"]
                                       if o["agent"]!=reviewer["agent"])
        return result

    with patch.object(Scheduler,"handle",new=wrong_reviewer):
        open_team()
        check_agenda()
        expect(reviewers.locator("button[data-agent]")).to_have_count(0)
        expect(q("#risk-stop")).to_be_visible()
        assert "suggested_reviews" not in minutes()
        q("#desk-close").tap()

    def wrong_agenda(self,cookie,body):
        result=original_handle(self,cookie,body)
        if body["action"]=="view":
            team=result["team"]
            wrong=next(o["opinion_id"] for o in team["opinions"] if o["agent"]=="CHART")
            team["agenda"][0].update(reference=wrong,lines=["잘못 연결된 안건"])
        return result

    with patch.object(Scheduler,"handle",new=wrong_agenda):
        open_team()
        expect(agenda).to_contain_text("회의 목적과 분석 근거를 확인할 수 없습니다")
        expect(agenda).not_to_contain_text("잘못 연결된 안건")
        expect(reviewers.locator("button[data-agent]")).to_have_count(0)
        expect(q("#risk-stop")).to_be_visible()
        assert "agenda" not in minutes()
    q("#team-agenda-retry").tap()
    check_agenda()
    expect(q("#research-floor")).to_have_count(1)
    expect(q("#private-floor")).not_to_contain_text("대조할 수 없습니다")
    q("#research-floor>summary").tap()
    expect(follow).not_to_be_checked()
    if not mobile:
        q("#research-3d").tap()
        expect(canvas).to_be_visible()
        original=canvas.element_handle()
    # With a previous publication, only that publication can be read.
    with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                              r.request.post_data_json["action"]=="research",timeout=32000) as posted:
        with hold_workers():
            q("#desk-research").tap()
            expect(q("#team-work [data-state=RUNNING]")).to_have_count(4,timeout=10000)
            expect(q("#team-work [data-state=WAITING]")).to_have_count(11)
            expect(q("#research-live")).to_have_count(0)
            expect(q("#floor-work")).to_contain_text("저장 전")
            expect(q("#floor-agents [data-work=RUNNING]")).to_have_count(4)
            expect(q("#floor-agents [data-work=WAITING]")).to_have_count(11)
            expect(q("#floor-recent")).to_contain_text("회의 종료")
            expect(q("#floor-round")).to_contain_text(f'기록 #{first["team"]["seq"]}')
            expect(q("#floor-turn")).to_contain_text(first["team"]["opinions"][0]["summary"])
            if not mobile:
                assert original.evaluate("n=>n.isConnected")
                expect(q("#research-work")).to_contain_text("ATLAS 분석 중")
                expect(q("#research-work [data-work]")).to_have_count(4)
                screenshot("workers","#research-graphics")
            else:
                assert not scripts
                screenshot("workers","#team-work")
    assert posted.value.ok and all(o["status"]!="ERROR" for o in posted.value.json()["team"]["opinions"])
    assert "purpose" not in posted.value.request.post_data_json
    assert "agenda" not in posted.value.json()["team"]
    expect(q("#team-work")).to_be_hidden()
    expect(agenda).to_be_hidden()
    expect(agenda).to_be_empty()
    expect(reviewers).to_be_hidden()
    expect(reviewers.locator("button[data-agent]")).to_have_count(0)
    expect(q("#team-work [data-agent],#floor-work,#research-work")).to_have_count(0)
    expect(q("#floor-phase")).to_contain_text("의견 제출 완료")
    expect(q("#research-floor")).to_have_js_property("open",False)
    expect(canvas).to_have_count(0)
    # Follow an actual publication by another client. The previous publication
    # and its playback cursor must disappear even with the same candle and clock.
    q("#research-floor>summary").tap()
    expect(follow).not_to_be_checked()
    if mobile:
        resize(page,dict(width=320,height=568))
    else:
        q("#research-3d").tap()
        expect(canvas).to_be_visible()
        old_canvas=canvas.element_handle()
    before=posted.value.json()
    if not mobile:
        # Same role, same candle, two different rounds. A live verification
        # of the older one must not displace the current round's saved answer.
        current_seq, old_seq=before["team"]["seq"], first["team"]["seq"]
        assert current_seq>old_seq and before["team"]["close_ms"]==first["team"]["close_ms"]
        q("#floor-agents [data-agent=CHART]").tap()
        expect(q("#research-receipt,#floor-receipt")).to_have_count(0)
        turn=q("#floor-turn").inner_text()
        cursor=q("#floor-index").input_value()
        q("#brief-open").tap()
        expect(q("#brief-round")).to_have_value(str(current_seq))
        q("#brief-agent").select_option("CHART")
        q("#brief-task").select_option("GAPS")
        q("#brief-question").fill("이번 회차의 누락 자료는?")
        recorded=command("#brief-send","brief","PUBLISHED")
        item=recorded["dialogue"]["items"][-1]
        assert item["round_seq"]==current_seq and item["agent"]=="CHART"
        receipt=f'저장된 개인 답변 #{item["seq"]}'
        caption=f'CHART · {receipt} · 현재 분석 #{current_seq}'
        expect(q("#research-receipt")).to_have_text(caption)
        q("#brief-round").select_option(str(old_seq))
        q("#brief-agent").select_option("CHART")
        q("#brief-task").select_option("VERIFY")
        question="직전 회차의 원본으로 다시 계산해줘"
        q("#brief-question").fill(question)
        q("#research-table").tap()
        monitor=monitor_text()
        concurrent=dict(action="consult",agent="CHART",source=recorded["team"]["source"],
                        close_ms=recorded["team"]["close_ms"],question="이번 추세의 반대 근거를 알려줘",
                        owner=recorded["owner"],expected=recorded["version"],request_id=os.urandom(16).hex())

        def during_older_verification():
            prior=f'독립 재계산 · 분석 #{old_seq}'
            expect(q("#research-work")).to_contain_text(prior,timeout=10000)
            expect(q("#research-scope-work")).to_contain_text(prior+" · CHART 재계산 중")
            expect(q("#research-receipt")).to_have_text(caption)
            expect(q("#floor-agents [data-agent=CHART]")).to_have_attribute("data-work","RUNNING")
            expect(q("#floor-receipt")).to_have_attribute("data-receipt",str(item["seq"]))
            lines=monitor.evaluate("p=>p.frames.at(-1) || []")
            assert f'현재 분석 #{current_seq} · {receipt}' in lines
            assert any(prior in line and "CHART 재계산 중" in line for line in lines)
            assert question not in str(lines) and item["question"] not in str(lines)
            assert q("#floor-turn").inner_text()==turn and q("#floor-index").input_value()==cursor

            # Now let a second client ask the same analyst about the current
            # publication. Keep both calls in flight on this journal version.
            probe=track_indicator(desk=True)
            try:
                page.evaluate("""body=>{fetch('/api/desk',{method:'POST',
                    headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})}""",concurrent)
                assignment=f'CHART · 답변 담당 · 현재 분석 #{current_seq}'
                expect(q("#research-answering")).to_contain_text(assignment)
                canvas.scroll_into_view_if_needed()
                slot=next(i for i,o in enumerate(recorded["team"]["opinions"]) if o["agent"]=="CHART")
                page.wait_for_function("([p,i])=>p.speakerLamp===i",arg=[probe,slot],timeout=6000)
                lines=monitor.evaluate("p=>p.frames.at(-1)")
                assert assignment in lines and f'현재 분석 #{current_seq} · {receipt}' in lines
                assert any(prior in line and "CHART 재계산 중" in line for line in lines)
                assert all(text not in str(lines) for text in (question,item["question"],concurrent["question"]))
                expect(q("#research-receipt")).to_have_text(caption)
                expect(q("#research-table")).to_have_attribute("aria-pressed","true")
                assert q("#floor-turn").inner_text()==turn and q("#floor-index").input_value()==cursor
            finally:
                probe.evaluate("p=>p.restore()")
                probe.dispose()

        try:
            with page.expect_response(lambda r:r.url==base+"/api/desk" and
                                      r.request.post_data_json.get("request_id")==concurrent["request_id"],
                                      timeout=32000) as other:
                with hold_consult():
                    before=command("#brief-send","brief","PUBLISHED",during_older_verification)
            assert other.value.status==409 and before["version"]==recorded["version"]+1
            assert before["team"]==recorded["team"]
            expect(q("#research-answering,#floor-agents [data-answering]")).to_have_count(0)
            expect(q("#research-work")).to_have_count(0)
            expect(q("#research-receipt")).to_have_text(caption)
            assert receipt in monitor.evaluate("p=>p.frames.at(-1)")
            assert before["scene"]==recorded["scene"]
            assert before["dialogue"]["items"][-1]["round_seq"]==old_seq
            print("3D current receipt and earlier CHART verification on one monitor OK",flush=True)
            print("3D CHART receipt, older verification lamp and current reply dot, late 409 OK",flush=True)
        finally:
            monitor.evaluate("p=>p.restore()")
            monitor.dispose()
        q("#brief-direct").tap()
    old_card=q("#floor-turn").element_handle()
    # Only CHART times out. All other workers, the journal and the authenticated
    # follow response remain real, including the original failed opinion ID.
    def one_timeout(observation):
        if observation["agent"]=="CHART":
            raise TimeoutExpired("chart-test",5)
        return isolated(observation)

    actions=[]
    def record(request):
        if request.url==base+"/api/desk":
            actions.append(request.post_data_json["action"])
    page.on("request",record)
    try:
        follow.tap()
        expect(follow).to_be_checked()
        q("#floor-index").select_option(index=2)
        q("#floor-play").tap()
        expect(q("#floor-play")).to_have_text("재생 멈춤")
        with page.expect_response(lambda r:r.url==base+"/api/desk" and
                                  r.request.post_data_json["action"]=="view") as updated:
            with patch("agents.analysis_team.isolated",new=one_timeout):
                response=page.context.request.post(base+"/api/desk",headers={"Origin":base},data=dict(
                    posted.value.request.post_data_json,expected=before["version"],request_id=os.urandom(16).hex()))
            assert response.ok
            after=response.json()
            chart,=[o for o in after["team"]["opinions"] if o["status"]=="ERROR"]
            assert chart["agent"]=="CHART" and chart["missing"]==["TIMEOUT"] and not chart["verifiable"]
            assert after["team"]["seq"]==before["version"]+1
            assert after["scene"]["entries"][0]["created_ms"]==before["scene"]["entries"][0]["created_ms"]
        assert updated.value.ok and updated.value.json()["scene"]==after["scene"]
        expect(q("#floor-round")).to_contain_text(f'기록 #{after["team"]["seq"]}')
        assert not old_card.evaluate("n=>n.isConnected")
        expect(q("#research-receipt,#floor-receipt,#floor-agents [data-receipt]")).to_have_count(0)
        expect(follow).to_be_checked()
        expect(q("#floor-index")).to_have_value("0")
        expect(q("#floor-play")).to_have_text("기록 재생")
        expect(q("#floor-turn p")).to_have_text(after["team"]["opinions"][0]["summary"])
        expect(q("#floor-reference")).to_contain_text(after["team"]["opinions"][0]["opinion_id"][:12])
        expect(q("#floor-work")).to_be_hidden()
        if mobile:
            assert not scripts
            expect(canvas).to_have_count(0)
        else:
            expect(canvas).to_have_count(1)
            expect(canvas).to_be_visible()
            assert not old_canvas.evaluate("n=>n.isConnected")
            expect(q("#research-caption")).to_contain_text(f'최근 저장 #{after["team"]["seq"]}')
        screenshot("follow","#floor-follow-label")
        failures,jump=q("#team-errors"),q("#team-error-action")
        expect(failures).to_contain_text("CHART · 분석 시간 초과")
        expect(jump).to_have_attribute("aria-controls","desk-research")
        seat=q("#floor-agents [data-agent=CHART]")
        expect(seat).to_contain_text("투표 제외")
        seat.tap()
        expect(q("#floor-reference")).to_contain_text("CHART · 분석 시간 초과 · 투표 제외")
        expect(q("#floor-reference")).to_contain_text(chart["opinion_id"][:12])
        if not mobile:
            expect(q("#research-caption")).to_contain_text("CHART · 분석 시간 초과 · 투표 제외")
        screenshot("timeout","#floor-turn")
        expect(q("#desk-team details[data-agent=CHART] .desk-verdict")).to_have_text("분석 시간 초과 · 투표 제외")
        expect(q("#evidence-rows [data-agent=CHART]")).to_contain_text("분석 시간 초과 · 투표 제외")
        jump.tap()
        expect(q("#desk-research")).to_be_in_viewport()
        assert set(actions)=={"watch","view"} and actions.count("view")==1
    finally:
        page.remove_listener("request",record)
    # Closing the room revokes follow and any permission to restore graphics.
    q("#research-floor>summary").tap()
    expect(follow).to_have_count(0)
    expect(canvas).to_have_count(0)
    command("#team-pause","pause","PAUSED")
    expect(jump).to_have_attribute("aria-controls","team-resume")
    expect(q("#desk-research")).to_be_disabled()
    resumed=command("#team-resume","resume","PUBLISHED")
    q("#research-floor>summary").tap()
    q("#floor-agents [data-agent=CHART]").tap()
    if not mobile:
        q("#research-3d").tap()
        expect(canvas).to_be_visible()
    checked=review_while_watching(resumed)
    assert next(a for a in checked["scene"]["agents"] if a["agent"]=="CHART")["vote"] is None
    q("#research-floor>summary").tap()
    expect(canvas).to_have_count(0)
    print(width,"review watch / stored opinions only / prior CHART timeout excluded / cleared",flush=True)
    command("#team-finish","finish","FINISHED")
    expect(failures).to_contain_text("종료된 회의")
    expect(jump).to_have_attribute("aria-controls","desk-research")
    purpose.select_option("STRATEGY")
    recovered=command("#desk-research","research","PUBLISHED")
    assert next(o for o in recovered["team"]["opinions"] if o["agent"]=="CHART")["status"]!="ERROR"
    expect(failures).to_have_count(0)
    expect(jump).to_have_count(0)
    q("#research-floor>summary").tap()
    expect(follow).not_to_be_checked()
    expect(canvas).to_have_count(0)
    follow.tap()
    revoked=Event()
    def changed_session(self,cookie,body):
        result=original_handle(self,cookie,body)
        if body["action"]=="watch":
            result["session_expires"]+=1
            revoked.set()
        return result
    with patch.object(Scheduler,"handle",new=changed_session):
        # The normal poll can close the dialog while a manual tap is in flight.
        expect(q("#research-desk")).not_to_be_visible(timeout=16000)
        assert revoked.is_set()
        expect(q("#private-floor")).to_be_empty()
    print(width,"saved round follow / cursor reset / session clear",flush=True)
    # A delayed authenticated desk read cannot recreate a private view after
    # its original server session would have ended. Use a real saved round.
    page.evaluate("""()=>{
        const read=Response.prototype.json, now=Date.now
        Response.prototype.json=async function(...args) {
            const data=await read.apply(this,args)
            if (data.scene && Array.isArray(data.events)) {
                Response.prototype.json=read
                Date.now=()=>now()+data.session_remaining_ms+1000
                setTimeout(()=>{
                    Date.now=now
                    const cleared=!document.querySelector('#research-desk').open &&
                        !document.querySelector('#private-floor').firstElementChild
                    document.body.dataset.sleepChecked=cleared?'closed':'visible'
                },0)
            }
            return data
        }
    }""")
    q("#ballots [data-inspect=COMMANDER]").tap()
    expect(q("body")).to_have_attribute("data-sleep-checked","closed",timeout=6000)
    print(width,"expired response after sleep discarded before private display OK",flush=True)
    assert not errors,errors
    print(width, 'private HTTP / 15 seats /',len(turns),'exchanges / question / pause / resume / finish / reload / clear',
          'same-ms reply / held button / citation checks / 4 workers + 11 waiting',
          'WebKit text only' if mobile else 'WebGL loss and retry',flush=True)
    page.close()


def run(csv=None, capture=None):
    samples=read_history(csv)[-TRAIN_BARS:] if csv else history(TRAIN_BARS)
    now=datetime.now(timezone.utc)
    research=Research(samples,clock=lambda:now)
    with TemporaryDirectory() as folder, sync_playwright() as pw:
        with WorkspaceServer(("127.0.0.1",0),handler(research)) as server:
            base=f"http://127.0.0.1:{server.server_port}"
            accounts=Accounts(Path(folder),base,clock=lambda:now.timestamp())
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
