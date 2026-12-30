"""Compare a reviewed revision through the selected historical MEMORY cutoff."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from playwright.sync_api import expect, sync_playwright

from agents.analysis_accounts import Accounts
from agents.analysis_app import Research, WorkspaceServer, handler
from agents.analysis_team_store import TeamStore
from agents.paper_room_advisors import TRAIN_BARS
from test_paper_room_advisors import history
from test_paper_room_committee_direction import REVISION, report, revision_bars
from test_paper_room_review_memory import _append


def seed(accounts, clock, mobile):
    bars = revision_bars()
    events = []
    _append(events, report(bars[:55]), "research", "review")
    _append(events, report(bars[:80]), "revise", "review", "finish")
    _append(events, report(bars[:87]), "audit")
    if mobile:
        # Simulate a partial audit batch. The assessment of REVISE #3 is
        # sufficient even if the separate REVIEW #4 has not been assessed.
        assert events[-1]["data"]["records"].pop()["seq"] == 4
    _append(events, report(bars), "research", "research")
    clock[0] = events[0]["created_ms"] / 1000
    account, cookie = accounts.handle({"action": "create"}, "", None)
    journal = TeamStore(accounts)
    for event in events:
        clock[0] = event["created_ms"] / 1000
        journal.append(cookie, account["id"], expected=event["seq"] - 1, request_id=os.urandom(16).hex(),
                       kind=event["kind"], data=event["data"])
    return account["id"], cookie, journal


def exercise(browser, mobile, base, accounts, clock, capture):
    owner, cookie, journal = seed(accounts, clock, mobile)
    saved = journal.read(cookie, owner)
    reference = next(o["opinion_id"] for o in saved[6]["data"]["opinions"] if o["agent"] == "MEMORY")
    width = 320 if mobile else 1320
    page = browser.new_page(viewport={"width": width, "height": 688 if mobile else 880},
                            has_touch=True, is_mobile=mobile)
    page.set_default_timeout(20000)
    token = cookie.split(";", 1)[0].split("=", 1)[1]
    page.context.add_cookies([dict(name=accounts.name, value=token, url=base, httpOnly=True, sameSite="Strict")])
    q = page.locator
    errors, actions = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda r: actions.append(r.post_data_json["action"]) if r.url == base + "/api/desk" else None)
    panel = q("#recall-items .recall-revision")
    chooser = panel.locator(".recall-revision-agent")
    ask = panel.locator(".recall-revision-ask")

    def screen(name, locator):
        assert q("#desk-body").evaluate("b=>b.scrollWidth<=b.clientWidth")
        assert locator.evaluate("el=>el.scrollWidth<=el.clientWidth")
        if capture:
            assert all(s not in locator.inner_text() for s in (owner, token))
            locator.evaluate("el=>el.scrollIntoView({block:'center'})")
            expect(locator).to_be_in_viewport(ratio=0.99)
            locator.screenshot(path=capture / f"revision-{name}-{width}.png",
                               mask=[locator.locator("small").filter(has_text=reference[:12])], mask_color="#192d45")

    def read(selector, action):
        with page.expect_response(lambda r: r.url == base + "/api/desk" and
                                  r.request.post_data_json["action"] == action) as call:
            q(selector).tap()
        response = call.value
        assert response.ok and response.headers["cache-control"] == "no-store"
        data = response.json()
        assert data["owner"] == owner and data["paper_only"] and not data["orders_enabled"]
        return data

    def open_team():
        page.goto(base + "/dashboard")
        data = read("#ballots [data-inspect=COMMANDER]", "view")
        q("#desk-tabs [value=team]").tap()
        return data

    def compare():
        q("#team-audit > summary").tap()
        q("#recall-panel > summary").tap()
        q("#recall-round").fill("7")
        doc = read("#recall-read", "recall")["recall"]
        row, = doc["archive"]["items"]
        assert doc["round_seq"] == 7 and row["initial_seq"] == 3 and row["seq"] == 4
        assert (row["assessment"] is None) == mobile
        panel.locator("summary").tap()
        expect(panel).to_contain_text("재분석 #3")
        expect(ask).to_be_disabled()
        expect(chooser.locator("option:not([value=''])")).to_have_count(15)
        chooser.select_option("CHART")
        expect(ask).to_be_enabled()
        assert ask.evaluate("b=>b.getBoundingClientRect().height>=44")

    def prepare():
        with page.expect_response(lambda r: r.url == base + "/api/sandbox" and
                                  r.request.post_data_json["action"] == "check_session") as check:
            ask.tap()
        return check.value

    try:
        initial = open_team()
        assert initial["version"] == initial["team"]["seq"] == 8
        compare()
        screen("choice", panel)
        q("#team-question").fill("아직 보내지 않은 질문")
        assert prepare().ok
        expect(panel.locator("[role=status]")).to_contain_text("작성 중인 질문")
        expect(q("#team-question")).to_have_value("아직 보내지 않은 질문")
        q("#team-question").fill("")
        assert prepare().ok
        for field, expected in (("round", "7"), ("agent", "MEMORY"), ("task", "ASK"), ("question", REVISION)):
            expect(q("#brief-" + field)).to_have_value(expected)
        assert journal.read(cookie, owner) == saved and "brief" not in actions
        data = read("#brief-send", "brief")
        assert data["version"] == 9 and all(data[k] == initial[k] for k in ("paper", "team", "risk", "scene"))
        item, = data["dialogue"]["items"]
        assert item["seq"] == 9 and item["round_seq"] == 7 and not item["reply_seq"] and item["question"] == REVISION
        answer, = item["replies"]
        assert answer["agent"] == "MEMORY" and answer["reference"] == reference
        card = q('#brief-items > details[data-seq="9"]')
        result = card.locator(".brief-answer")
        for word in ("15인 회의 #4 · 재분석 #3 · CHART", "직전 분석 #1", "평가 #6", "95.7 → 93.6 USDT",
                     "수정 전 상승 · 불일치", "수정 후 하락 · 일치", "방향 일치 개선", "개인 모의 매매 손익"):
            expect(result).to_contain_text(word)
        expect(result).to_contain_text(reference[:12])
        expect(result).not_to_contain_text(reference)
        assert result.locator("p").text_content() == answer["answer"].removesuffix(" 의견 ID " + reference)
        change = result.locator(".answer-citation").filter(has_text="-2.19436%")
        expect(change).to_have_count(1)
        assert change.evaluate("n=>n.clientHeight<=parseFloat(getComputedStyle(n).lineHeight)+1")
        # The question and answer together can be taller than the mobile
        # dialog. Frame the answer rather than the dashboard behind it.
        screen("answer", result if mobile else card)
        restored = open_team()
        assert restored["dialogue"] == data["dialogue"]
        q("#brief-open").tap()
        expect(result).to_contain_text("방향 일치 개선")
        compare()
        page.context.clear_cookies()
        assert not prepare().ok
        expect(q("#research-desk")).to_be_hidden()
        expect(panel).to_have_count(0)
        expect(card).to_have_count(0)
        events = journal.read(cookie, owner)
        assert len(events) == 9 and events[:-1] == saved and events[-1]["kind"] == "BRIEF"
        assert not errors and actions.count("brief") == 1 and set(actions) <= {"view", "watch", "recall", "brief"}
        print("WebKit" if mobile else "Chromium", width, "15-role MEMORY revision #1 → #3 / review #4 / audit #6 /",
              "selected #7 / draft / explicit send / reload / session loss PASS", flush=True)
    finally:
        page.close()


def run(capture=None):
    if capture:
        capture.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        app = Research(history(TRAIN_BARS))
        clock = [0]
        with WorkspaceServer(("127.0.0.1", 0), handler(app)) as server:
            base = f"http://127.0.0.1:{server.server_port}"
            accounts = Accounts(Path(tmp), base, clock=lambda: clock[0])
            server.RequestHandlerClass = handler(app, accounts)
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                for mobile, engine, path in ((False, pw.chromium, "CHROMIUM_PATH"), (True, pw.webkit, "WEBKIT_PATH")):
                    browser = engine.launch(executable_path=os.environ.get(path))
                    try:
                        exercise(browser, mobile, base, accounts, clock, capture)
                    finally:
                        browser.close()
            finally:
                server.shutdown()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--capture", type=Path)
    run(parser.parse_args().capture)
