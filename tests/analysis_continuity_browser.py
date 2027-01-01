"""Recover a long authenticated seven-seat call, then replay research questions offline."""
import os
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from agents import analysis_desk_store
from agents.analysis_accounts import Accounts
from agents.analysis_app import Research, WorkspaceServer, handler
from agents.analysis_desk_store import DeskStore
from agents.paper_room_advisors import TRAIN_BARS
from test_paper_room_advisors import history


def exercise(browser, app, server, folder, width):
    base = f"http://127.0.0.1:{server.server_port}"
    db = Accounts(folder, base)
    profile, cookie = db.handle(dict(action="create"), "", None)
    server.RequestHandlerClass = handler(app, db)
    store = DeskStore(db)
    report = app.report()
    close = report["market"]["close_ms"]

    def seed(action, expected, agent="ALL", **fields):
        body = dict(action=action, agent=agent, owner=profile["id"], source="CSV", close_ms=close,
                    expected=expected, request_id=f"{expected:032x}", **fields)
        return store.handle(cookie, body, lambda: report)

    opening = seed("convene", 0)["events"][0]
    for i in range(1, 43):
        if i == 4:
            seed("run", i, "ATLAS")
        else:
            seed("ask", i, "ATLAS", question=f"질문 {i}번 판단 근거는?")
    context = browser.new_context(viewport=dict(width=width, height=735 if width == 320 else 890),
                                  has_touch=True, is_mobile=width == 320, reduced_motion="reduce")
    context.add_cookies([dict(name=db.name, value=cookie.split(";")[0].split("=", 1)[1],
                              url=base, httpOnly=True, sameSite="Strict")])
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    q = page.locator

    def request(selector, action):
        with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                  r.request.post_data_json["action"] == action) as response:
            q(selector).tap()
        r = response.value
        assert r.ok and r.headers["cache-control"] == "no-store", (action, r.status)
        result = r.json()
        assert result["owner"] == profile["id"] and result["paper_only"] and not result["orders_enabled"]
        return result

    def reopen():
        page.goto(base + "/dashboard")
        state = request("#ballots [data-tab=meeting]", "view")
        assert len(state["events"]) == 30
        return state

    def shot(name, selector):
        if not os.environ.get("DESK_CAPTURE"):
            return
        folder = Path(os.environ["DESK_CAPTURE"])
        folder.mkdir(exist_ok=True, parents=True)
        q(selector).last.evaluate("""node=>{
            const b=document.getElementById('desk-body')
            b.scrollTop+=node.getBoundingClientRect().top-b.getBoundingClientRect().top-8
        }""")
        page.wait_for_timeout(220)
        assert not q("#account-body code").is_visible() and not q("#sandbox").is_visible()
        page.screenshot(path=folder / f"{name}-{width}.png")

    state = reopen()
    expect(q("#desk-meeting-status")).to_contain_text("7명 참석 중")
    print("Active meeting after 42 questions and analyses", width, "speech count",
          q("#desk-content .desk-speech").count(), flush=True)
    expect(q("#desk-content .desk-speech")).to_have_count(13)
    assert state["meeting_history"]["opening"] == opening
    expect(q("#desk-opening")).to_contain_text(opening["data"]["discussion"][0]["text"])
    expect(q("#desk-earlier")).to_contain_text("12건")
    shot("active", "#desk-meeting-status")

    # A page from a different meeting must not be appended. A retry uses
    # the same cursor and never resubmits a prior question or analysis.
    # WebKit can hand the request to an active service worker before
    # page.route sees it. Corrupt a copy of the real server response
    # instead, and verify the exact page delivered to the browser.
    fetch_entries = analysis_desk_store._meeting_entries

    def damaged_page(*args):
        entries = deepcopy(fetch_entries(*args))
        item = entries["items"][0]
        if mutation == "link":
            item["data"]["meeting_id"] = "f"*32
        elif mutation == "transcript":
            recalculation = next(e for e in entries["items"] if e["kind"] == "RUN")
            recalculation["data"]["discussion"].pop()
        else:
            item["created_ms"] = state["events"][0]["created_ms"] + 1
        return entries

    q("[aria-controls=desk-earlier]").tap()
    for mutation in ("transcript", "time", "link"):
        with patch.object(analysis_desk_store, "_meeting_entries", wraps=damaged_page) as fetch:
            delivered = request("#desk-earlier", "meeting_entries")["meeting_entries"]
            fetch.assert_called_once()
        first = delivered["items"][0]
        if mutation == "transcript":
            run = next(e for e in delivered["items"] if e["kind"] == "RUN")
            assert len(run["data"]["discussion"]) == 12
        elif mutation == "time":
            assert first["created_ms"] > state["events"][0]["created_ms"]
        else:
            assert first["data"]["meeting_id"] != opening["request_id"]
        expect(q("#desk-content [role=status]")).to_contain_text("다시 시도")
        expect(q("#desk-older-entries details")).to_have_count(0)
    print("Rejected all three damaged meeting pages delivered over HTTP", width, flush=True)
    result = request("#desk-earlier", "meeting_entries")
    assert result["version"] == state["version"] and result["meeting_entries"]["remaining"] == 2
    expect(q("#desk-earlier")).to_contain_text("2건")
    expect(q("#desk-older-entries details")).to_have_count(10)
    expect(q("#desk-older-entries .desk-speech")).to_have_count(13)
    request("#desk-earlier", "meeting_entries")
    expect(q("#desk-earlier")).to_be_hidden()
    expect(q("#desk-older-entries")).to_contain_text("질문 1번 판단 근거는?")
    expect(q("#desk-content details")).to_have_count(43)
    assert q("#desk-content details[data-turn]").evaluate_all(
        "xs=>xs.map(x=>Number(x.dataset.turn))") == [1, *range(43, 1, -1)]
    shot("complete", "#desk-older-entries")
    final = request("#desk-submit", "submit")
    assert final["version"] == 44
    expect(q("#desk-meeting-status")).to_contain_text("최종 의견 제출 완료")
    expect(q("#desk-content .desk-verdict")).to_have_count(1)
    # Standalone commands from a closed meeting must reveal their own results.
    q("#desk-question").fill("판단 근거는?")
    response = request("#desk-ask button", "ask")
    assert response["events"][-1]["data"]["meeting_id"] is None
    expect(q("#desk-answer")).to_be_visible()
    expect(q("#desk-answer")).to_contain_text(response["events"][-1]["data"]["answer"])
    q("#desk-tabs [value=meeting]").tap()
    request("#desk-all", "run")
    expect(q("#desk-content .desk-compare")).to_have_count(7)
    q("#desk-close").tap()
    for i in range(46, 75):
        seed("run", i, "ORBIT")
    restored = reopen()
    assert restored["version"] == 75 and not restored["active"]
    assert restored["meeting_history"]["final"] == final["events"][-1]
    expect(q("#desk-meeting-status")).to_contain_text("최종 의견 제출 완료")
    expect(q("#desk-meta")).to_contain_text("회의 종료")
    expect(q("#desk-content .desk-verdict")).to_contain_text(final["events"][-1]["data"]["rows"]["COMMANDER"]["result"])
    expect(q("#desk-content .desk-speech")).to_have_count(26)
    expect(q("#desk-earlier")).to_contain_text("42건")
    expect(q("#desk-submit")).to_be_hidden()
    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth+1")
    shot("closed", "#desk-meeting-status")
    assert not errors, errors
    print("Seven seats: 42 linked actions, original, older reanalysis, standalone answer and closed call recovered OK", flush=True)
    q("#desk-tabs [value=team]").tap()
    receipt = request("#desk-research", "research")
    team = receipt["team"]
    seen = []
    for name, label in (("QUANT", "같은 이동평균 배열"), ("STRATEGY", "하단 이탈 후 복귀")):
        q("#team-agent").select_option(name)
        prompt = q("#"+name.lower()+"-cost-prompts input")
        expect(prompt).to_be_visible()
        assert prompt.evaluate("n=>n.clientHeight>=42 && n.scrollWidth<=n.clientWidth+1")
        prompt.tap()
        expect(q("#team-question")).to_have_value(prompt.get_attribute("data-question"))
        response = request("#team-ask button", "consult")
        assert response["team"]["opinions"] == team["opinions"]
        assert response["paper"] == receipt["paper"] and response["risk"] == receipt["risk"]
        reply = response["team"]["questions"][-1]
        opinion = next(x for x in team["opinions"] if x["agent"] == name)
        assert reply["reference"] == opinion["opinion_id"] and label in reply["answer"]
        assert "기본 비용 후 평균" in reply["answer"] or "표본 0건" in reply["answer"]
        expect(q("#team-questions .desk-speech").last).to_contain_text(label)
        assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth+1")
        shot("cost-"+name, "#team-questions .desk-speech")
        seen.append(reply)
    current = reopen()
    assert current["team"]["questions"] == seen
    q("#desk-tabs [value=team]").tap()
    expect(q("#team-questions")).to_contain_text("같은 이동평균 배열")
    expect(q("#team-questions")).to_contain_text("하단 이탈 후 복귀")
    assert not errors, errors
    print("Saved QUANT and STRATEGY cost prompts, references, ballots, paper state and reload OK", flush=True)
    context.close()


def run():
    app = Research(history(TRAIN_BARS))
    with TemporaryDirectory() as tmp, sync_playwright() as pw, WorkspaceServer(("127.0.0.1", 0), handler(app)) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            for engine, width in ((pw.webkit, 320), (pw.chromium, 1320)):
                with engine.launch(executable_path=os.environ.get(engine.name.upper()+"_PATH")) as browser:
                    exercise(browser, app, server, Path(tmp)/engine.name, width)
        finally:
            server.shutdown()


if __name__ == "__main__":
    run()
