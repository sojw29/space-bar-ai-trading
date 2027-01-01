"""Private dialogue over recorded research, using synthetic CSV and temporary accounts."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from agents.analysis_accounts import Accounts
from agents.analysis_app import Research, WorkspaceServer, handler
from agents.analysis_team_answers import replies
from agents.paper_room_advisors import TRAIN_BARS
from analysis_research_browser import hold_workers
from test_paper_room_advisors import history


def concurrent_stop(browser, base, mobile):
    """One authenticated session, two concurrent requests, one successful stop."""
    width = 320 if mobile else 1320
    page = browser.new_page(viewport=dict(width=width, height=688 if mobile else 880),
                            has_touch=True, is_mobile=mobile)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    q = page.locator
    gate = Event()

    def hold(*args, **kwargs):
        if args[1] == "MEMORY" and not gate.wait(18):
            raise TimeoutError()
        return replies(*args, **kwargs)

    def response(action, task=None):
        return page.expect_response(lambda r: r.url == base+"/api/desk" and
                                    r.request.post_data_json["action"] == action and
                                    (not task or r.request.post_data_json.get("task") == task), timeout=32000)

    try:
        page.goto(base+"/dashboard")
        q("#profile").tap()
        page.get_by_text("체험 계정 생성", exact=True).tap()
        expect(q("#new-code")).to_be_visible()
        q("#close-account").tap()
        opener = q("#ballots [data-inspect=COMMANDER]")
        opener.tap()
        q("#desk-tabs [value=team]").tap()
        with response("research") as start:
            q("#desk-research").tap()
        view = start.value.json()
        assert view["version"] == 1 and not view["risk"]["halted"]
        q("#research-floor > summary").tap()
        turn = q("#floor-turn").text_content()
        q("#brief-open").tap()
        q("#brief-agent").select_option("MEMORY")
        q("#brief-task").select_option("ASK")
        q("#brief-question").fill("과거 유사 사례를 확인해줘.")
        # Use the same authenticated API for the second client. The server
        # runs both implementations, delaying only the compute boundaries.
        other = dict(action="brief", agent="CHART", expected=1, owner=view["owner"],
                     request_id="a"*32, task="VERIFY", question="원래 근거를 재계산해줘.",
                     round_seq=view["team"]["seq"], reply_seq=0)
        with response("brief","ASK") as reply, response("brief","VERIFY") as check:
            with patch("agents.analysis_team_dialogue.replies", new=hold), hold_workers():
                try:
                    page.evaluate("""body => { fetch('/api/desk',{method:'POST',
                        headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}) }""", other)
                    q("#brief-send").tap()
                    expect(q("#team-answering")).to_contain_text("MEMORY", timeout=8000)
                    expect(q("#work-roles [data-agent=CHART]")).to_contain_text("재계산 중", timeout=8000)
                    expect(q("#floor-agents [data-answering]")).to_have_count(1)
                    seat = q("#floor-agents [data-agent=MEMORY]")
                    expect(seat).to_have_attribute("data-answering","true")
                    expect(seat).to_contain_text("재계산 대상 아님")
                    expect(q("#floor-turn")).to_have_text(turn)
                    expect(seat).to_contain_text("현재 분석 #1")
                    # Reopen within the same watch, before a later poll can
                    # hide the loss of the current answer assignment.
                    restored = page.evaluate("""async () => {
                        const panel=document.querySelector('#research-floor')
                        for (const next of [false,true]) {
                            const changed=new Promise(done=>panel.addEventListener('toggle',done,{once:true}))
                            panel.open=next
                            await changed
                        }
                        const seat=name=>document.querySelector('#floor-agents [data-agent='+name+']')
                        return [seat('CHART').dataset.work,seat('MEMORY').dataset.answering,
                                document.querySelector('#floor-answering').textContent]
                    }""")
                    assert restored==["RUNNING","true","답변 처리 중 · 현재 분석 #1 · 담당 MEMORY"],restored
                    expect(q("#risk-stop")).to_be_enabled()
                    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                    with response("risk_stop") as stop:
                        q("#risk-stop").tap()
                    saved = stop.value.json()
                    assert saved["risk"]["halted"] and saved["version"] == 2
                    assert saved["dialogue"] == view["dialogue"] and saved["paper"] == view["paper"]
                    expect(q("#team-work")).to_be_hidden()
                    expect(q("#team-answering")).to_be_empty()
                    expect(q("#floor-agents [data-answering]")).to_have_count(0)
                finally:
                    gate.set()
        assert check.value.status == reply.value.status == 409
        expect(q("#desk-notice")).to_contain_text("긴급 정지")
        page.reload()
        opener.tap()
        q("#desk-tabs [value=team]").tap()
        expect(q("#risk-resume")).to_be_visible()
        expect(q("#team-answering")).to_be_empty()
        assert not errors, errors
        print(width,"VERIFY + independent MEMORY answer, emergency stop, two conflicts and reload OK",flush=True)
    finally:
        page.close()


def exercise(browser, base, mobile):
    concurrent_stop(browser, base, mobile)
    page = browser.new_page(viewport={"width": 320, "height": 688} if mobile else {"width": 1320, "height": 880},
                            has_touch=True, is_mobile=mobile)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_default_timeout(15000)
    q = page.locator
    opener = q("#ballots [data-inspect=COMMANDER]")
    team = q("#desk-tabs [value=team]")
    latest = q("#brief-items > details").first
    seats = q("#floor-agents button[data-receipt]")
    seat = q("#floor-agents button[data-agent=CHART]")
    receipt = q("#floor-receipt")
    actions = []
    page.on("request", lambda r: actions.append(r.post_data_json["action"]) if r.url.endswith("/api/desk") else None)

    def command(selector, action, during=None):
        with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                  r.request.post_data_json["action"] == action, timeout=32000) as event:
            if during:
                with hold_workers():
                    q(selector).tap()
                    during()
            else:
                q(selector).tap()
        response = event.value
        assert response.ok, (action, response.status, response.text()[:80])
        data = response.json()
        assert data["paper_only"] and not data["orders_enabled"]
        expect(q("#desk-notice")).to_contain_text("저장했습니다")
        if action == "brief":
            sent = response.request.post_data_json
            assert set(sent) == {"owner", "action", "expected", "request_id", "agent", "task", "question",
                                 "round_seq", "reply_seq"}
            item = data["dialogue"]["items"][-1]
            assert all(item[k] == sent[k] for k in ("agent", "task", "question", "round_seq", "reply_seq"))
            expect(latest).to_have_attribute("data-seq", str(item["seq"]))
            expect(latest.locator(".brief-answer")).to_have_count(len(item["replies"]))
            answer = item["replies"][0]
            rendered = latest.locator(f'.brief-answer[data-agent="{answer["agent"]}"]')
            expect(rendered).to_contain_text(answer["answer"].removesuffix("의견 ID " + answer["reference"]).rstrip())
            expect(rendered).not_to_contain_text(answer["reference"])
            expect(rendered).to_contain_text(answer["reference"][:12])
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
        return data

    try:
        page.goto(base + "/dashboard")
        expect(q("#office-link")).to_be_hidden()
        opener.tap()
        q("#desk-login").tap()
        page.get_by_text("체험 계정 생성", exact=True).tap()
        q("#account-body code").wait_for()
        q("#close-account").tap()
        opener.tap()
        expect(q("#desk-run")).to_be_enabled()
        q("#desk-question").fill("반대 근거는?")
        command("#desk-ask button", "ask")
        expect(q("#desk-answer")).to_be_visible()
        team.tap()
        expect(q("#brief-modes")).to_be_hidden()
        first = command("#desk-research", "research")
        saved = first["team"]
        original = next(o for o in saved["opinions"] if o["agent"] == "CHART")
        expect(q("#desk-ask")).to_be_hidden()
        expect(q("#brief-panel")).to_be_hidden()
        q("#team-agent").select_option("CHART")
        q("#team-question").fill("추세 판단의 반대 근거는?")
        consulted = command("#team-ask button", "consult")["team"]
        assert consulted["questions"][-1]["reference"] == original["opinion_id"]
        # A meeting consultation is not an individual saved BRIEF reply.
        q("#research-floor > summary").tap()
        expect(seat).to_be_visible()
        expect(seats).to_have_count(0)
        expect(q("#desk-team .brief-role")).to_have_count(15)
        chart = q("#desk-team details[data-agent=CHART]")
        chart.locator("summary").tap()
        chart.locator(".brief-role").tap()
        expect(q("#team-ask")).to_be_hidden()
        expect(q("#brief-agent")).to_have_value("CHART")
        q("#brief-question").fill("분석의 근거는?")
        data = command("#brief-send", "brief")
        item = data["dialogue"]["items"][-1]
        assert item["round_seq"] == saved["seq"] and item["depth"] == 0
        assert item["replies"][0]["reference"] == original["opinion_id"]
        expect(seat).to_have_attribute("data-receipt", str(item["seq"]))
        for depth, task in enumerate(("COUNTER", "CONDITIONS", "VERIFY"), 1):
            latest.locator(".brief-follow").tap()
            expect(q("#brief-agent")).to_be_disabled()
            expect(q("#brief-round")).to_be_disabled()
            expect(q("#brief-parent")).to_contain_text(item["question"])
            q("#brief-task").select_option(task)
            data = command("#brief-send", "brief")
            parent, item = data["dialogue"]["items"][-2:]
            assert item["depth"] == depth and item["reply_seq"] == parent["seq"]
            assert item["task"] == task and item["question"]
        assert item["replies"][0]["verification"] == "MATCH"
        individual = item["seq"]
        expect(seat).to_have_attribute("data-receipt", str(individual))
        expect(latest.locator(".brief-follow")).to_be_disabled()
        expect(latest).to_contain_text("재계산 일치")
        exact=item["replies"][0]["answer"].removesuffix(" 의견 ID "+original["opinion_id"])
        assert latest.locator(".brief-answer p").text_content()==exact
        atr=latest.locator(".answer-metric").filter(has=q('abbr[title="ATR 14"]'))
        assert atr.text_content()==f'atr14 {original["metrics"]["atr14"]:.10g}'
        assert atr.locator(".answer-amount").evaluate(
            "n=>n.scrollWidth<=n.clientWidth && n.clientHeight<=parseFloat(getComputedStyle(n).lineHeight)+1")
        for target, task, count in (("MARKET", "GAPS", 6), ("ORG", "CONDITIONS", 15)):
            q("#brief-agent").select_option(target)
            q("#brief-task").select_option(task)
            expect(q("#brief-members")).to_contain_text("CHART")
            data = command("#brief-send", "brief")
            item = data["dialogue"]["items"][-1]
            members = data["dialogue"]["channels"][target]["members"]
            assert len(members) == count and set(members) == {r["agent"] for r in item["replies"]}
            assert data["team"] == consulted and data["paper"] == first["paper"] and data["risk"] == first["risk"]
        # Both newer group replies include CHART. Neither can replace the
        # personal reply or mark other seats as individually answered.
        expect(seats).to_have_count(1)
        expect(seat).to_have_attribute("data-receipt", str(individual))
        target = q(f'#brief-items > details[data-seq="{individual}"]')
        expect(target).to_have_js_property("open", False)
        draft = "아직 보내지 않은 질문입니다."
        q("#brief-agent").select_option("SHIELD")
        q("#brief-task").select_option("ASK")
        q("#brief-question").fill(draft)
        before = len(actions)
        seat.tap()
        expect(receipt).to_contain_text(f"답변 #{individual}")
        # Switch seats while the original link is awaiting a real session
        # check. Its eventual success may not open the old person's reply.
        # Hold the actual response at the page boundary. A service worker
        # can bypass Playwright request routing in mobile WebKit.
        gate = page.evaluate_handle("""()=>{
            const original = window.fetch
            let release
            const wait = new Promise(done=>{release=done})
            window.fetch = async (url,options)=>{
                const response = await original.call(window,url,options)
                if (url==='/api/sandbox' && JSON.parse(options.body).action==='check_session') await wait
                return response
            }
            return ()=>{window.fetch=original; release()}
        }""")
        try:
            with page.expect_response(lambda r: r.url.endswith("/api/sandbox") and
                                      r.request.post_data_json["action"] == "check_session") as check:
                receipt.tap()
            assert check.value.ok
            q("#floor-agents button[data-agent=ATLAS]").tap()
            expect(receipt).to_be_hidden()
            expect(q("#floor-turn")).to_contain_text("ATLAS")
        finally:
            gate.evaluate("release => release()")
            gate.dispose()
        expect(target).to_have_js_property("open", False)
        seat.tap()
        stale = receipt.element_handle()
        receipt.tap()
        expect(target).to_have_js_property("open", True)
        expect(target.locator(".brief-answer[data-agent=CHART]")).to_be_visible()
        expect(target).to_contain_text("재계산 일치")
        expect(q("#brief-question")).to_have_value(draft)
        expect(q("#brief-agent")).to_have_value("SHIELD")
        expect(q("#brief-task")).to_have_value("ASK")
        expect(q("#brief-round")).to_have_value(str(saved["seq"]))
        assert set(actions[before:]) <= {"view", "watch"}
        if not latest.evaluate("n => n.open"):
            latest.locator("summary").tap()
        latest.locator(".brief-follow").tap()
        q("#brief-clear").tap()
        expect(q("#brief-agent")).to_be_enabled()
        q("#brief-direct").tap()
        expect(q("#team-ask")).to_be_visible()
        expect(q("#brief-form")).to_be_hidden()
        q("#brief-open").tap()
        paused = command("#team-pause", "pause")
        assert paused["version"] == data["version"] + 1
        expect(q("#brief-send")).to_be_disabled()
        command("#team-resume", "resume")
        expect(q("#brief-send")).to_be_enabled()
        command("#team-finish", "finish")
        expect(q("#brief-direct")).to_be_disabled()
        expect(q("#brief-send")).to_be_enabled()
        next_team = command("#desk-research", "research")["team"]
        assert next_team["seq"] > saved["seq"]
        expect(q("#team-round")).to_contain_text(f'기록 {next_team["seq"]}번')
        # Repeating the same CSV can reproduce the same opinion ID. The
        # round sequence must still invalidate the previous seat's link.
        assert not stale.evaluate("b => b.isConnected")
        stale.evaluate("b => b.click()")
        expect(q("#brief-panel")).to_be_hidden()
        q("#research-floor > summary").tap()
        seat.tap()
        expect(seats).to_have_count(0)
        expect(receipt).to_be_hidden()
        q("#brief-open").tap()
        expect(q("#brief-round")).to_have_value(str(next_team["seq"]))
        paused = command("#team-pause", "pause")
        q("#brief-round").select_option(str(saved["seq"]))
        # The two CSV rounds share a price, close and opinion identities.
        # Verify the *older* assignment while the new recording stays paused.
        assert saved["close_ms"] == next_team["close_ms"]
        q("#brief-agent").select_option("MARKET")
        q("#brief-task").select_option("VERIFY")
        members = paused["dialogue"]["channels"]["MARKET"]["members"]
        submitted = {o["agent"]: o for o in saved["opinions"]}
        expect(q("#floor-phase")).to_have_text("회의 일시정지")
        turn = q("#floor-turn").text_content()
        last_answer = latest.get_attribute("data-seq")
        before = len(actions)

        def during_assignment():
            expect(q("#desk-state")).to_have_text("재계산 중", timeout=10000)
            title = f'독립 재계산 · 분석 #{saved["seq"]}'
            kst = datetime.fromtimestamp(saved["close_ms"]/1000, timezone(timedelta(hours=9)))
            expect(q("#work-title")).to_contain_text(title)
            expect(q("#work-title")).to_contain_text(kst.strftime("%Y-%m-%d %H:%M:%S KST"))
            expect(q("#floor-work")).to_contain_text(title)
            expect(q("#floor-work")).to_contain_text(f'열어 둔 기록 · 분석 #{next_team["seq"]}')
            expect(q("#work-roles [data-state=UNASSIGNED]")).to_have_count(15-len(members))
            expect(q("#work-roles [data-agent=CHART]")).to_contain_text("재계산 중")
            expect(q("#floor-agents [data-agent=WHALE]")).to_contain_text("비교 불가")
            expect(q("#floor-agents [data-agent=ATLAS]")).to_contain_text("대상 아님")
            expect(q("#floor-turn")).to_have_text(turn)
            expect(latest).to_have_attribute("data-seq", last_answer)
            expect(q("#brief-send")).to_be_disabled()
            expect(q("#risk-stop")).to_be_enabled()
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                      r.request.post_data_json["action"] == "watch", timeout=6000) as event:
                expect(q("#floor-phase")).to_have_text("회의 일시정지")
            head = event.value.json()
            assert head["version"] == paused["version"] and head["owner"] == paused["owner"]
            work = head["activity"]
            assert work == dict(action="verify", round_seq=saved["seq"], source="CSV",
                                close_ms=saved["close_ms"], roles=work["roles"])
            assert set(work["roles"]) == set(submitted)
            for name, role in work["roles"].items():
                if name not in members:
                    assert role == "UNASSIGNED"
                elif not submitted[name]["verifiable"]:
                    assert role == "UNAVAILABLE"
                else:
                    assert role in ("WAITING", "RUNNING", "RETURNED")
            assert work["roles"]["CHART"] == "RUNNING"
            assert not {"team","events","scene","dialogue","replies","opinions","votes"} & head.keys()

        checked = command("#brief-send", "brief", during_assignment)
        assert actions[before:].count("brief") == 1 and set(actions[before:]) == {"brief", "watch"}
        assert checked["team"] == paused["team"] and checked["scene"] == paused["scene"]
        item = checked["dialogue"]["items"][-1]
        assert item["round_seq"] == saved["seq"] and item["task"] == "VERIFY"
        assert {r["agent"]:r["verification"] for r in item["replies"]} == {
            name:"MATCH" if submitted[name]["verifiable"] else "UNAVAILABLE" for name in members}
        expect(q("#team-work")).to_be_hidden()
        expect(q("#work-title, #work-note, #work-progress")).to_have_text(["", "", ""])
        expect(q("#floor-work")).to_be_hidden()
        expect(q("#work-roles [data-state], #floor-agents [data-work], #research-work")).to_have_count(0)
        expect(q("#desk-state")).to_have_text("일시정지")
        expect(q("#floor-turn")).to_have_text(turn)
        expect(seats).to_have_count(0)
        expect(q("#brief-round")).to_have_value(str(saved["seq"]))
        q("#brief-agent").select_option("QUANT")
        q("#brief-task").select_option("ASK")
        q("#brief-question").fill("이전 회의의 통계 근거를 확인해줘.")
        release = Event()
        def delay_answer(*args, **kwargs):
            if not release.wait(15):
                raise TimeoutError()
            return replies(*args, **kwargs)

        def older_answer():
            title = f'이전 분석 #{saved["seq"]}'
            for selector in ("#team-answering","#floor-answering","#floor-agents [data-agent=QUANT]"):
                expect(q(selector)).to_contain_text(title, timeout=8000)
                expect(q(selector)).not_to_contain_text(f'현재 분석 #{next_team["seq"]}')
            expect(q("#floor-agents [data-answering]")).to_have_count(1)
            expect(q("#floor-phase")).to_have_text("회의 일시정지")
            expect(q("#floor-turn")).to_have_text(turn)
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            release.set()

        try:
            with patch("agents.analysis_team_dialogue.replies",new=delay_answer):
                data = command("#brief-send", "brief", older_answer)
        finally:
            release.set()
        expect(q("#floor-agents [data-answering]")).to_have_count(0)
        print("WebKit 320" if mobile else "Chromium desktop",
              "older answer scope, paused scene and simultaneous task remount OK",flush=True)
        assert data["dialogue"]["items"][-1]["round_seq"] == saved["seq"]
        assert data["team"]["paused"]
        expect(seats).to_have_count(0)
        page.reload()
        opener.tap()
        team.tap()
        q("#brief-open").tap()
        expect(latest).to_contain_text(data["dialogue"]["items"][-1]["question"])
        q("#research-floor > summary").tap()
        expect(seat).to_be_visible()
        expect(seats).to_have_count(0)
        with page.expect_download() as download:
            q("#brief-export").tap()
        doc = json.loads(download.value.path().read_bytes())
        assert doc == dict(items=data["dialogue"]["items"], rounds=data["dialogue"]["rounds"],
                           paper_only=True, orders_enabled=False, used_for_book=False)
        assert data["owner"] not in json.dumps(doc)
        # The emergency control must stay usable even while all selected
        # workers are busy. The older request may finish, but cannot commit.
        q("#brief-round").select_option(str(saved["seq"]))
        q("#brief-agent").select_option("CHART")
        q("#brief-task").select_option("VERIFY")
        before = len(actions)
        with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                  r.request.post_data_json["action"] == "brief", timeout=32000) as stale:
            with hold_workers():
                q("#brief-send").tap()
                expect(q("#desk-state")).to_have_text("재계산 중", timeout=10000)
                expect(q("#risk-stop")).to_be_enabled()
                stopped = command("#risk-stop", "risk_stop")
                assert stopped["risk"]["halted"] and stopped["version"] == data["version"] + 1
                assert stopped["dialogue"] == data["dialogue"]
                expect(q("#team-work")).to_be_hidden()
        assert stale.value.status == 409
        expect(q("#risk-stop")).to_be_hidden()
        expect(q("#risk-resume")).to_be_visible()
        expect(q("#desk-notice")).to_contain_text("긴급 정지")
        assert actions[before:].count("risk_stop") == actions[before:].count("brief") == 1
        page.reload()
        opener.tap()
        team.tap()
        expect(q("#risk-resume")).to_be_visible()
        q("#brief-open").tap()
        expect(latest).to_have_attribute("data-seq", str(data["dialogue"]["items"][-1]["seq"]))
        print("WebKit 320" if mobile else "Chromium desktop", "older VERIFY and emergency stop / 409 / reload OK")
        page.evaluate("window.dispatchEvent(new Event('offline'))")
        expect(q("#brief-panel")).to_be_hidden()
        expect(q("#brief-items > details")).to_have_count(0)
        expect(q("#brief-round option")).to_have_count(0)
        expect(q("#floor-receipt, #floor-agents [data-receipt]")).to_have_count(0)
        expect(q("#team-work [data-agent], #floor-work, #research-work")).to_have_count(0)
        assert not errors, errors
        print("WebKit 320" if mobile else "Chromium desktop", "private dialogue, follow-ups, replay, archive and export OK")
    finally:
        page.close()


def run():
    research = Research(history(TRAIN_BARS))
    with TemporaryDirectory() as folder, sync_playwright() as pw:
        with WorkspaceServer(("127.0.0.1", 0), handler(research)) as server:
            base = f"http://127.0.0.1:{server.server_port}"
            accounts = Accounts(Path(folder), base)
            server.RequestHandlerClass = handler(research, accounts)
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                for mobile, engine, path in ((False, pw.chromium, "CHROMIUM_PATH"), (True, pw.webkit, "WEBKIT_PATH")):
                    browser = engine.launch(executable_path=os.environ.get(path))
                    try:
                        exercise(browser, base, mobile)
                    finally:
                        browser.close()
            finally:
                server.shutdown()


if __name__ == "__main__":
    run()
