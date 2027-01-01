"""Exercise the private legacy analyst desk with real HTTP, cookies and SQLite."""
import json
import os
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from analysis_viewport_browser import resize
from analysis_dialogue_browser import exercise as exercise_dialogue

from agents.analysis_accounts import Accounts
from agents.analysis_app import Research, WorkspaceServer, handler
from agents.analysis_desk_evidence import NAMES
from agents.paper_room_advisors import TRAIN_BARS
from test_paper_room_advisors import history
from test_paper_room_observer import NOW, market


def exercise(browser, base, mobile, *, online=False, capture=None, advance=None):
    context = browser.new_context(viewport={"width":390,"height":844} if mobile else {"width":1320,"height":880},
                                  has_touch=True, is_mobile=mobile)
    page = context.new_page()
    errors = []
    stage = "dashboard"
    page.on("pageerror",lambda exc:errors.append((stage, str(exc))))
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
                                  r.request.post_data_json["action"] not in ("view","watch")) as res:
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
    # Routing never acts as a write. Both buttons must still require a tap.
    def assist(text, view):
        q("#desk-question").fill(text)
        with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                                  r.request.post_data_json["action"]=="assist") as res:
            q("#desk-assist").tap()
        assert res.value.ok
        assert res.value.json()["suggestion"]["view"] == view
        assert res.value.json()["orders_enabled"] is False
        return res.value.json()["version"]

    stage = "Korean routing"
    version = assist("개인 모의 매수 체결 여부 확인", "PAPER")
    expect(q("#team-paper")).to_have_js_property("open", True)
    expect(q("#team-paper")).to_be_visible()
    q("#desk-tabs [value=detail]").tap()
    assert version == assist("모든 신규 모의거래를 중지해.", "STOP")
    expect(q("#risk-stop")).to_be_enabled()
    expect(q("#desk-notice")).to_contain_text("아직 적용하지 않았습니다")
    q("#desk-tabs [value=detail]").tap()
    assert version == assist("비트코인 긴급회의 열어줘.", "MEETING")
    expect(q("#desk-notice")).to_contain_text("회의 소집을 누르세요")
    stage = "seven-person meeting across two tabs"
    observer = context.new_page()
    try:
        final = check_committee_sync(page, observer, base, request, capture)
    finally:
        observer.close()
    assert final["rows"]==full["rows"]
    lines = final["discussion"]
    stage = "submitted meeting reload"
    page.reload()
    with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                              r.request.post_data_json["action"]=="view") as submitted:
        q("#ballots [data-inspect=COMMANDER]").tap()
    assert submitted.value.ok and submitted.value.request.post_data_json == {"action":"view"}
    before = submitted.value.json()
    assert before["events"][-1]["data"] == final
    expect(q("#desk-run")).to_be_enabled()
    q("#desk-tabs [value=history]").tap()
    expect(q("#desk-content")).to_contain_text("최종 의견 제출")
    q("#desk-content details summary").first.tap()
    expect(q("#desk-content details").first).to_contain_text(final["rows"]["COMMANDER"]["evidence"])
    if mobile:
        for width,height in ((844,390),(320,688),(390,844)):
            stage = f"resize {width}x{height}"
            resize(page, {"width":width,"height":height})
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            # The market chart remains mounted under the modal. Check the
            # backing store after layout, not just the new viewport bounds.
            assert q("#home canvas").evaluate("""c=>{
                const scale=Math.min(devicePixelRatio||1,2)
                return c.clientWidth>0 && c.clientHeight>0 &&
                       c.width===Math.floor(c.clientWidth*scale) &&
                       c.height===Math.floor(c.clientHeight*scale)
            }""")
    stage = "offline and recovery"
    check_desk_recovery(page, before)
    stage = "research"
    q("#desk-tabs [value=detail]").tap()
    prompt = "QUANT에게 과거 유사 사례를 물어봐."
    assist(prompt, "BRIEF")
    expect(q("#desk-notice")).to_contain_text("연구팀 첫 회의")
    expect(q("#desk-tabs [value=team]")).to_have_attribute("aria-pressed", "true")
    expect(q("#desk-research")).to_be_enabled()
    expect(q("#desk-ask")).to_be_hidden()
    with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                              r.request.post_data_json["action"]=="research", timeout=32000) as response:
        q("#desk-research").tap()
    assert response.value.ok
    team=response.value.json()["team"]
    assert team["review"] is None and len(team["opinions"])==15
    assert all(o["status"]!="ERROR" for o in team["opinions"])
    expect(q("#brief-agent")).to_have_value("QUANT")
    expect(q("#brief-question")).to_have_value(prompt)
    with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                              r.request.post_data_json["action"]=="brief") as response:
        q("#brief-send").tap()
    assert response.value.ok
    item, = response.value.json()["dialogue"]["items"]
    assert item["question"] == prompt and item["round_seq"] == team["seq"]
    ref = next(o for o in team["opinions"] if o["agent"] == "QUANT")
    assert item["replies"][0]["reference"] == ref["opinion_id"]
    expect(q("#brief-items .brief-answer")).to_contain_text(ref["opinion_id"][:12])
    q("#brief-direct").tap()
    expect(q("#desk-team details")).to_have_count(15)
    expect(q("#desk-team")).to_contain_text("WHALE")
    expect(q("#desk-team")).to_contain_text("SHIELD")
    if capture:
        page.screenshot(path=str(capture/"research.png"))
    page.reload()
    q("#ballots [data-inspect=COMMANDER]").tap()
    q("#desk-tabs [value=team]").tap()
    expect(q("#desk-review")).to_be_enabled()
    with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                              r.request.post_data_json["action"]=="review") as response:
        q("#desk-review").tap()
    assert response.value.ok
    reviewed=response.value.json()["team"]
    projection=response.value.json()["scene"]
    assert projection["phase"]=="REVIEWED" and projection["seq"]==reviewed["seq"]
    assert len(projection["closes"])==45
    q("#research-floor>summary").tap()
    expect(q("#floor-agents button")).to_have_count(15)
    expect(q("#research-view canvas")).to_have_count(0)
    q("#floor-agents [data-agent=QUANT]").tap()
    expect(q("#floor-turn")).to_contain_text(ref["opinion_id"][:12])
    q("#floor-detail").tap()
    expect(q("#desk-team [data-agent=QUANT]")).to_have_attribute("open","")
    for index,exchange in enumerate(reviewed["review"]["exchanges"],15):
        q("#floor-index").select_option(index=index)
        expect(q("#floor-turn")).to_contain_text(exchange["text"])
    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
    q("#research-floor>summary").tap()
    expect(q("#floor-turn")).to_have_count(0)
    assert reviewed["opinions"]==team["opinions"]
    verdict=reviewed["review"]
    assert verdict["entry_blocked"] and not verdict["orders_enabled"]
    expect(q("#team-conclusion")).to_contain_text(verdict["reason"])
    abstained = [o["agent"] for o in team["opinions"] if o["status"]!="OBSERVED" or not o["verifiable"]]
    if abstained:
        expect(q("#team-conclusion")).to_contain_text(f"판단 유보 {len(abstained)}명 · "+", ".join(abstained))
    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
    if advance:
        stage = "research controls"
        intervene(page, reviewed, advance, capture)
    q("#desk-tabs [value=history]").tap()
    expect(q("#desk-content")).to_contain_text("최종 의견 제출")
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}))")
    expect(q("#research-desk")).to_be_hidden()
    assert not q("#desk-content").inner_html()
    assert not errors,errors
    print("WebKit mobile" if mobile else "Chromium desktop",final["source"],final["close_ms"],
          len(lines),"speeches,",final["rows"]["COMMANDER"]["result"],"research",verdict["decision"],flush=True)
    context.close()


def check_committee_sync(page, observer, base, request, capture):
    """Keep one authenticated desk open on the same candle. Only the first tab writes."""
    q, peer = page.locator, observer.locator
    errors, actions = [], []
    observer.set_default_timeout(15000)
    observer.on("pageerror", lambda exc: errors.append(str(exc)))
    observer.on("request", lambda r: actions.append(r.post_data_json["action"])
                if r.url.endswith("/api/desk") else None)
    observer.goto(base+"/dashboard")
    peer("#agents details").first.locator("summary").tap()
    peer("#agents .inspect").first.tap()
    expect(peer("#desk-convene")).to_be_enabled()
    expect(peer("#desk-tabs [value=detail]")).to_have_attribute("aria-pressed","true")
    expect(peer("#team-sync-check")).to_be_visible()

    def check_turns(record):
        latest = peer("#desk-content details").first
        lines = record["discussion"]
        assert len(lines)==13
        expect(latest.locator(".desk-speech b")).to_have_text([
            line["agent"]+(" → "+line["target"] if line["target"] else "") for line in lines])
        expect(latest.locator(".desk-speech p")).to_have_text([line["text"] for line in lines])
        for selector in ("#team-work", "#team-answering", "#research-live"):
            expect(peer(selector)).to_be_hidden()

    start = request("#desk-convene")
    lines = start["discussion"]
    assert {s["agent"] for s in lines}==set(NAMES)
    assert any(s["target"] and s["agent"]!=s["target"] for s in lines)
    expect(q(".desk-speech")).to_have_count(len(lines))
    expect(q("#desk-content")).to_contain_text("참석 중")
    if capture:
        page.screenshot(path=str(capture/"committee.png"))
    # The observer is still on the analyst detail, with no manual refresh.
    expect(peer("#desk-meta")).to_contain_text("7명 회의 참석 중",timeout=15000)
    expect(peer("#desk-submit")).to_be_enabled()
    peer("#desk-tabs [value=meeting]").tap()
    check_turns(start)
    page.reload()
    q("#ballots [data-tab=meeting]").tap()
    expect(q("#desk-submit")).to_be_enabled()
    expect(q(".desk-speech")).to_have_count(len(lines))
    expect(q("#desk-run")).to_have_text("추가 분석")
    update = request("#desk-run")
    assert update["meeting_id"]==start["meeting_id"] and update["discussion"]==lines
    expect(peer("#desk-content details summary").first).to_contain_text("분석 실행",timeout=15000)
    expect(peer("#desk-content details")).to_have_count(2)
    check_turns(update)

    # An unsent question blocks a conflicting replacement and stale writes.
    draft = "이번 회의에서 반대 근거는?"
    peer("#desk-question").fill(draft)
    q("#desk-question").fill("판단 변경 조건")
    assert request("#desk-ask button")["meeting_id"]==start["meeting_id"]
    # Wait for the passive check. A tap racing the next poll could already
    # mean "apply the new record" and bypass the pending state under test.
    expect(peer("#team-sync-status")).to_contain_text("새 기록",timeout=15000)
    expect(peer("#desk-question")).to_have_value(draft)
    expect(peer("#desk-content details")).to_have_count(2)
    for button in ("#desk-submit", "#desk-run"):
        expect(peer(button)).to_be_disabled()
    expect(peer("#team-sync-check")).to_have_text("새 기록 반영")
    peer("#team-sync-check").tap()
    expect(peer("#desk-content details")).to_have_count(3,timeout=15000)
    expect(peer("#desk-question")).to_have_value(draft)
    expect(peer("#desk-notice")).to_contain_text("질문을 보내기 전에")
    peer("#desk-question").fill("")
    expect(peer("#desk-content details").first).to_contain_text("판단 변경 조건")
    expect(peer("#desk-submit")).to_be_enabled()
    expect(peer("#desk-run")).to_be_enabled()

    final = request("#desk-submit")
    assert final["meeting_id"]==start["meeting_id"]
    for tab in (q,peer):
        expect(tab("#desk-content")).to_contain_text("최종 의견 제출 완료",timeout=15000)
        expect(tab("#desk-content")).to_contain_text(final["rows"]["COMMANDER"]["result"])
        expect(tab("#desk-submit")).to_be_hidden()
    expect(peer("#desk-meta")).to_contain_text("회의 종료")
    expect(peer("#desk-content details")).to_have_count(4)
    check_turns(final)
    assert set(actions)=={"watch","view"} and actions.count("view")>=5, actions
    assert not errors, errors
    print("Seven seats: second tab followed 13 speeches, reanalysis, draft lock and final submission",flush=True)
    return final


def check_desk_recovery(page, before):
    """A real transport failure must clear private content and never replay a write."""
    q = page.locator
    actions = []

    def track(request):
        if request.url.endswith("/api/desk"):
            actions.append(request.post_data_json["action"])

    page.on("request", track)
    try:
        page.context.set_offline(True)
        try:
            expect(q("#desk-state")).to_have_text("서버 연결 실패")
            expect(q("#desk-meta")).to_contain_text("참석 상태 확인 대기")
            expect(q("#desk-meta")).not_to_contain_text("접속 중")
            expect(q("#desk-run")).to_be_hidden()
            assert not q(".desk-speech").count()
            expect(q("#desk-content details")).to_have_count(0)
            with page.expect_event("requestfailed", predicate=lambda r: r.url.endswith("/api/desk") and
                                   r.post_data_json["action"]=="view") as failed:
                q("#desk-retry").tap()
            assert failed.value.failure and failed.value.post_data_json == {"action":"view"}
            expect(q("#desk-retry")).to_be_enabled()
            expect(q("#desk-state")).to_have_text("서버 연결 실패")
            expect(q("#desk-content details")).to_have_count(0)
        finally:
            page.context.set_offline(False)
        with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                  r.request.post_data_json["action"]=="view") as restored:
            q("#desk-retry").tap()
        assert restored.value.ok and restored.value.request.post_data_json == {"action":"view"}
        after = restored.value.json()
        for key in ("owner", "version", "events", "active"):
            assert after[key] == before[key], key
        expect(q("#desk-run")).to_be_enabled()
        expect(q("#desk-content")).to_contain_text("최종 의견 제출")
        assert [a for a in actions if a!="watch"] == ["view", "view"], actions
        print("Desk network recovery: failed read, authenticated restore, unchanged journal",
              after["version"], "no repeated writes", flush=True)
    finally:
        page.remove_listener("request", track)


def check_seven_market_recovery(browser, base, mobile, current):
    """Keep an open meeting while its public candle expires or the market endpoint fails."""
    page = browser.new_page(viewport={"width":390,"height":844} if mobile else {"width":1320,"height":880},
                            has_touch=True, is_mobile=mobile, service_workers="block")
    page.set_default_timeout(15000)
    q = page.locator
    state, meta, content = q("#desk-state"), q("#desk-meta"), q("#desk-content")
    turns = content.locator("details").first
    errors, actions = [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("request", lambda r: actions.append(r.post_data_json["action"])
            if r.url.endswith("/api/desk") else None)

    def desk(action):
        return page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                    r.request.post_data_json["action"] == action)

    def fail_market():
        page.route("**/api/analysis", lambda route: route.abort(), times=1)
        with page.expect_event("requestfailed", predicate=lambda r:r.url.endswith("/api/analysis")):
            q("#refresh").evaluate("b=>b.click()")
        meeting("서버 연결 실패", False)

    def meeting(status, opened):
        ready = status == "분석 완료"
        expect(state).to_have_text(status)
        expect(state).to_have_attribute("data-tone", "normal" if ready else "hold" if status=="데이터 만료" else "error")
        expect(content).to_contain_text("7명 참석 중 · 추가 분석 가능" if ready else "저장된 회의록 · 추가 분석 보류")
        if not ready:
            expect(content).not_to_contain_text("추가 분석 가능")
            expect(meta).not_to_contain_text("접속 중")
        for button in ("#desk-run", "#desk-submit", "#desk-ask button"):
            expect(q(button)).to_be_enabled(enabled=ready)
        expect(turns).to_have_js_property("open", opened)
        expect(turns.locator(".desk-speech p")).to_have_text([s["text"] for s in lines])

    try:
        page.goto(base+"/dashboard")
        q("#health.good").wait_for()
        opener = q("#ballots [data-inspect=COMMANDER]")
        opener.tap()
        q("#desk-login").tap()
        page.get_by_text("체험 계정 생성", exact=True).tap()
        q("#account-body code").wait_for()
        q("#close-account").tap()
        opener.tap()
        with desk("convene") as response:
            q("#desk-convene").tap()
        assert response.value.ok
        before = response.value.json()
        record = before["events"][-1]["data"]
        lines = record["discussion"]
        assert record["source"] == "BYBIT" and len(lines) == 13
        meeting("분석 완료", True)
        turns.locator("summary").tap()
        # Age only the browser's view. Leave the server, journal and cookie untouched.
        page.evaluate("() => {window.savedNow=Date.now; Date.now=()=>window.savedNow()+300001}")
        try:
            meeting("데이터 만료", False)
            turns.locator("summary").tap()
        finally:
            page.evaluate("() => {Date.now=window.savedNow; delete window.savedNow}")
        meeting("분석 완료", True)

        # A market-only failure keeps the authenticated transcript. The same
        # verified close must restore the controls without reopening details.
        turns.locator("summary").tap()
        fail_market()
        with page.expect_response("**/api/analysis") as market_read:
            q("#refresh").evaluate("b=>b.click()")
        assert market_read.value.ok
        meeting("분석 완료", False)
        fail_market()
        q("#desk-tabs [value=detail]").tap()
        expect(content).to_contain_text(record["rows"]["COMMANDER"]["evidence"])
        expect(meta).not_to_contain_text("접속 중")
        expect(q("#desk-run")).to_be_disabled()
        q("#desk-tabs [value=meeting]").tap()
        meeting("서버 연결 실패", True)

        # A failed journal read must instead remove the private record.
        def reject_view(route):
            if route.request.post_data_json["action"] == "view":
                route.fulfill(status=503, body="")
            else:
                route.continue_()

        page.route("**/api/desk", reject_view)
        with desk("view") as failed:
            q("#desk-retry").tap()
        assert failed.value.status == 503
        page.unroute("**/api/desk", reject_view)
        expect(state).to_have_text("분석 오류")
        expect(q("#desk-notice")).to_contain_text("개인 기록을 불러오지 못했습니다")
        expect(meta).to_contain_text("참석 상태 확인 대기")
        expect(meta).not_to_contain_text("접속 중")
        expect(content.locator(".desk-speech")).to_have_count(0)
        with desk("view") as restored:
            q("#desk-retry").tap()
        assert restored.value.ok
        after = restored.value.json()
        for key in ("owner", "version", "events", "active"):
            assert after[key] == before[key], key
        meeting("분석 완료", True)

        # Advance the server clock without rolling back. A delayed feed
        # changes the public snapshot even when the journal is unchanged.
        def refresh_market(expected, close):
            with page.expect_response("**/api/analysis") as response:
                q("#refresh").evaluate("b=>b.click()")
            assert response.value.ok
            view = response.value.json()
            assert view["status"] == expected and view["market"]["close_ms"] == close
            return view["snapshot_id"]

        turns.locator("summary").tap()
        close = record["close_ms"]
        with patch.object(current, "clock", return_value=NOW+timedelta(minutes=5)):
            assert refresh_market("DELAYED", close) != market_read.value.json()["snapshot_id"]
            meeting("데이터 만료", False)
            q("#desk-tabs [value=history]").tap()
            turns.locator("summary").tap()
            with patch.object(current, "latest", current.latest):
                with patch("agents.analysis_app.fetch_public", return_value=market(1)):
                    current.update("market")
                refresh_market("CURRENT", close+300000)
                expect(state).to_have_text("분석 완료")
                expect(turns).to_have_js_property("open", True)
                expect(turns.locator(".desk-speech p")).to_have_text([s["text"] for s in lines])
                q("#desk-tabs [value=meeting]").tap()
                expect(content).to_contain_text("기준 봉 변경 · 이전 회의")
                expect(q("#desk-submit")).to_be_hidden()
                expect(q("#desk-convene")).to_be_enabled()
        assert [a for a in actions if a not in ("view", "watch")] == ["convene"], actions
        assert not errors, errors
        print("Seven seats: stale candle, market failure, transcript state and journal recovery OK", flush=True)
    finally:
        page.close()


def intervene(page, reviewed, advance, capture):
    """Exercise controls across a reload and a later closed candle on the same server."""
    q = page.locator

    def command(selector, action):
        with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                  r.request.post_data_json["action"] == action, timeout=32000) as response:
            q(selector).tap()
        assert response.value.ok, (action, response.value.status, response.value.text()[:80])
        expect(q("#desk-notice")).to_contain_text("저장했습니다")
        return response.value.json()["team"]

    def reopen():
        page.reload()
        q("#ballots [data-inspect=COMMANDER]").tap()
        q("#desk-tabs [value=team]").tap()

    q("#team-agent").select_option("CHART")
    question = "추세 판단의 반대 근거는?"
    q("#team-question").fill(question)
    asked = command("#team-ask button", "consult")
    original = next(o for o in reviewed["opinions"] if o["agent"] == "CHART")
    reply = asked["questions"][-1]
    assert reply["agent"] == "CHART" and reply["reference"] == original["opinion_id"]
    assert original["counter"][0] in reply["answer"]
    expect(q("#team-questions .desk-speech").last).to_contain_text(question)
    assert command("#team-pause", "pause")["paused"]
    advance()
    reopen()
    expect(q("#team-stale")).to_be_visible()
    expect(q("#team-resume")).to_be_enabled()
    expect(q("#desk-review")).to_be_disabled()
    resumed = command("#team-resume", "resume")
    assert not resumed["paused"] and resumed["opinions"] == reviewed["opinions"]
    assert resumed["questions"] == asked["questions"]
    revised = command("#team-revise", "revise")
    assert revised["round"] == 2 and revised["previous_seq"] == reviewed["seq"]
    assert revised["close_ms"] > reviewed["close_ms"] and revised["review"] is None
    change = next(r for r in revised["revisions"] if r["agent"] == "CHART")
    assert change["previous"] == original["opinion_id"] and change["current"] != change["previous"]
    expect(q("#team-revisions details")).to_have_count(len(revised["revisions"]))
    expect(q("#team-conclusion")).to_have_count(0)
    voted = command("#desk-review", "review")
    assert voted["review"]["frame_id"] != reviewed["review"]["frame_id"]
    assert voted["review"]["entry_blocked"] and not voted["review"]["orders_enabled"]
    if capture:
        page.screenshot(path=str(capture/"revised.png"))
    assert command("#team-finish", "finish")["finished"]
    reopen()
    expect(q("#team-export")).to_be_enabled()
    with page.expect_download() as out:
        q("#team-export").tap()
    raw = out.value.path().read_bytes()
    minutes = json.loads(raw)
    assert minutes["paper_only"] and not minutes["orders_enabled"]
    assert minutes["review"] == voted["review"] and minutes["questions"] == asked["questions"]
    assert minutes["revisions"] == revised["revisions"]
    for key in ("owner", "request_id", "session", "frame", "cookie", "digest"):
        assert json.dumps(key).encode() not in raw
    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
    print("Research: question, pause, resume, revision, vote, finish, export", len(revised["revisions"]),
          "linked opinions", reviewed["close_ms"], voted["close_ms"], flush=True)


def check_trial_outage(browser, base, mobile):
    """A missing or corrupt backtest must not hide valid analyst evidence."""
    # Keep interception on the page after first load as well. WebKit may
    # otherwise send the retry through the newly installed service worker.
    page = browser.new_page(viewport={"width":390,"height":844} if mobile else {"width":1320,"height":880},
                            has_touch=True, is_mobile=mobile, service_workers="block")
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_default_timeout(15000)
    q = page.locator
    mode = "missing"

    def intercept(route):
        if mode == "missing":
            route.fulfill(status=404, body="")
        elif mode == "corrupt":
            # Whitespace keeps the real JSON parseable but changes its digest.
            response = route.fetch()
            assert response.ok
            route.fulfill(status=200, content_type="application/json", body=response.body()+b" ")
        else:
            route.continue_()

    page.route("**/api/trials/*", intercept)
    try:
        page.goto(base + "/dashboard")
        expect(q("#notice")).to_contain_text("백테스트 자료 수신 실패", timeout=15000)
        q("#agents details").first.locator("summary").tap()
        q("#agents .inspect").first.tap()
        expect(q("#desk-content .desk-values")).to_contain_text("20봉 이동평균")
        expect(q("#desk-content .desk-values dd").first).to_be_visible()
        q("#desk-close").tap()
        for attempt in ("missing", "corrupt"):
            if attempt == "corrupt":
                mode = attempt
                q("#refresh").tap()
                expect(q("#notice")).to_contain_text("백테스트 자료 검증 실패")
            q('nav [href="#test"]').tap()
            expect(q("#test")).to_be_visible()
            expect(q("#trial")).not_to_contain_text("비용 차감 수익률")
            expect(q("#trial svg, #fills tbody tr, #cost-impact table")).to_have_count(0)
            q("#export").tap()
            expect(q("#report")).to_be_visible()
            expect(q("#report-trials")).to_have_count(0)
            for button in ("json", "reissue", "print"):
                expect(q("#"+button)).to_be_disabled()
        mode = "restored"
        q("#refresh").tap()
        expect(q("#report-trials")).to_contain_text("과거 전략 검증")
        expect(q("#json")).to_be_enabled()
        expect(q("#reissue")).to_be_enabled()
        expect(q("#notice")).not_to_contain_text("백테스트 자료")
        q('nav [href="#test"]').tap()
        expect(q("#trial")).to_contain_text("비용 차감 수익률")
        expect(q("#trial svg")).to_be_visible()
        assert not errors, errors
        print("Trial recovery: 404, digest mismatch, restored", "mobile" if mobile else "desktop", flush=True)
    finally:
        page.close()


def check_research_policy(browser, base, mobile):
    """Personal SHIELD controls on historical CSV, where release must stay locked."""
    page = browser.new_page(viewport={"width":320,"height":688} if mobile else {"width":1320,"height":880},
                            has_touch=True, is_mobile=mobile)
    page.set_default_timeout(15000)
    q = page.locator
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))

    def open_team():
        q("#ballots [data-inspect=COMMANDER]").tap()
        q("#desk-tabs [value=team]").tap()

    def command(selector, action):
        with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                                  r.request.post_data_json["action"]==action, timeout=32000) as received:
            q(selector).tap()
        response = received.value
        assert response.ok, (action, response.status, response.text()[:80])
        expect(q("#desk-notice")).to_contain_text("저장했습니다")
        if action.startswith("risk_"):
            fields = {"action","expected","owner","request_id"}
            if action == "risk_set":
                fields.add("limits")
            assert set(response.request.post_data_json) == fields
        return response.json()

    try:
        page.goto(base+"/dashboard")
        open_team()
        expect(q("#desk-login")).to_be_visible()
        expect(q("#team-risk")).to_be_hidden()
        feed = q("#risk-feed")
        expect(feed).to_be_hidden()
        q("#desk-login").tap()
        page.get_by_text("체험 계정 생성", exact=True).tap()
        q("#account-body code").wait_for()
        q("#close-account").tap()
        open_team()
        expect(q("#risk-status")).to_contain_text("v0")
        first = command("#desk-research","research")
        expect(q("#desk-review")).to_be_enabled()
        q("#risk-panel summary").tap()
        expect(q("#risk-limits input")).to_have_count(5)
        daily = q("#risk-limits [name=daily_bps]")
        expect(daily).to_have_value("2.00")
        for invalid in ("0","2.01","1.001"):
            daily.fill(invalid)
            expect(q("#risk-set")).to_be_disabled()
        limits = dict(daily_bps=125, drawdown_bps=421, volatility_bps=179,
                      exposure_bps=1575, participation_bps=29)
        for key, value in limits.items():
            q(f"#risk-limits [name={key}]").fill(f"{value/100:.2f}")
        # Refresh the public evidence while all five limits have unsaved edits.
        # The normal read-only journal watch may run alongside the chart GET.
        expect(feed).to_have_attribute("data-state","HISTORY")
        expect(feed.locator("summary")).to_contain_text("관측 원장")
        if not feed.evaluate("n=>n.open"):
            feed.locator("summary").tap()
        expect(q("#risk-feed-detail")).to_be_visible()
        expect(q("#risk-feed-refresh")).to_be_visible()
        actions = []

        def track(request):
            if request.url.endswith("/api/desk"):
                actions.append(request.post_data_json["action"])

        page.on("request",track)
        try:
            with page.expect_response("**/api/analysis") as poll:
                q("#risk-feed-refresh").tap()
            response = poll.value
            assert response.ok and response.request.method == "GET"
            assert response.json()["desk"]["observer"]["state"] == "HISTORY"
            expect(q("#refresh:enabled")).to_have_count(1)
            expect(feed).to_have_attribute("data-state","HISTORY")
            expect(q("#risk-status")).to_contain_text("v0")
            expect(q("#risk-set")).to_be_enabled()
            for key, value in limits.items():
                expect(q(f"#risk-limits [name={key}]")).to_have_value(f"{value/100:.2f}")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            assert set(actions) <= {"watch"}, actions
        finally:
            page.remove_listener("request",track)
        changed = command("#risk-set","risk_set")
        assert changed["version"] == first["version"]+1
        assert changed["risk"]["limits"] == limits and changed["team"] == first["team"]
        expect(q("#risk-stale")).to_be_visible()
        expect(q("#desk-review")).to_be_disabled()
        stopped = command("#risk-stop","risk_stop")
        assert stopped["risk"]["halted"] and stopped["risk"]["version"] == stopped["version"]
        expect(q("#risk-resume")).to_be_disabled()
        page.reload()
        open_team()
        expect(q("#risk-status")).to_contain_text("긴급 정지")
        expect(q("#risk-resume")).to_be_disabled()
        expect(q("#desk-review")).to_be_disabled()
        q("#risk-panel summary").tap()
        expect(daily).to_have_value("1.25")
        history = q("#risk-history li")
        expect(history).to_have_count(2)
        expect(history.first).to_contain_text("긴급 정지")
        expect(history.first).to_contain_text("KST")
        expect(history.last).to_contain_text("0.29%")
        assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
        fresh = command("#desk-research","research")
        assert fresh["team"]["policy_version"] == stopped["risk"]["version"]
        expect(q("#risk-stale")).to_have_count(0)
        voted = command("#desk-review","review")
        assert voted["team"]["review"]["decision"] == "HALTED"
        daily.fill("1.21")
        saved = command("#risk-set","risk_set")
        assert saved["team"] == voted["team"] and saved["risk"]["halted"]
        expect(q("#team-conclusion")).to_contain_text("과거 판단")
        expect(q("#risk-resume")).to_be_disabled()
        q("#desk-tabs [value=detail]").tap()
        expect(q("#team-risk")).to_be_hidden()
        expect(q("#risk-history li")).to_have_count(0)
        expect(feed).to_be_hidden()
        expect(q("#risk-feed[data-state]")).to_have_count(0)
        for field in ("title","detail"):
            expect(q("#risk-feed-"+field)).to_have_text("")
        assert not errors, errors
        print("SHIELD observer CSV, public refresh, five unsaved limits and tab cleanup OK",
              "mobile" if mobile else "desktop", flush=True)
        print("SHIELD: tighter limits, stopped, restored, stale review, CSV lock",
              "mobile" if mobile else "desktop", flush=True)
    finally:
        page.close()


def run():
    samples = history(TRAIN_BARS+1)
    research = Research(samples[:-1])
    later = Research(samples)
    current = Research(samples[:-1], public=True, clock=lambda: NOW)
    for key in current.next_attempt:
        current.next_attempt[key] = float("inf")
    with patch("agents.analysis_app.fetch_public", return_value=market()):
        current.update("market")
    with TemporaryDirectory() as folder, sync_playwright() as pw:
        with WorkspaceServer(("127.0.0.1",0),handler(research)) as server:
            base=f"http://127.0.0.1:{server.server_port}"
            accounts=Accounts(Path(folder),base)
            server.RequestHandlerClass=handler(research,accounts)
            Thread(target=server.serve_forever,daemon=True).start()
            try:
                def advance():
                    server.RequestHandlerClass=handler(later,accounts)

                for mobile,engine,path in ((False,pw.chromium,"CHROMIUM_PATH"),(True,pw.webkit,"WEBKIT_PATH")):
                    server.RequestHandlerClass=handler(research,accounts)
                    browser=engine.launch(executable_path=os.environ.get(path))
                    try:
                        isolated = Accounts(Path(folder)/engine.name,base,clock=lambda: NOW.timestamp())
                        server.RequestHandlerClass=handler(current,isolated)
                        check_seven_market_recovery(browser,base,mobile,current)
                        server.RequestHandlerClass=handler(research,accounts)
                        check_trial_outage(browser,base,mobile)
                        exercise(browser,base,mobile,advance=advance)
                        check_research_policy(browser,base,mobile)
                        server.RequestHandlerClass=handler(research,accounts)
                        exercise_dialogue(browser,base,mobile)
                    finally:
                        browser.close()
            finally:
                server.shutdown()


if __name__=="__main__":
    run()
