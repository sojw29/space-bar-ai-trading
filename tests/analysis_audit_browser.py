"""Exercise the private forward audit with a local synthetic Bybit observer."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from agents import analysis_audit, analysis_committee_archive, analysis_trade_review
from agents.analysis_accounts import Accounts
from agents.analysis_app import Research, WorkspaceServer, handler
from agents import analysis_desk_store, analysis_team_store
from agents.analysis_desk_evidence import NAMES
from agents.analysis_desk_store import DeskStore
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.ohlcv_indicators_v225 import completed_bars
from agents.paper_room_advisors import TRAIN_BARS
from test_paper_room import candles
from test_paper_room_advisors import history
from test_paper_room_audit_history import _committee
from test_paper_room_observation_log import observation
from test_paper_room_observer import NOW, market
from test_paper_room_review_memory import _append as append_research
from test_paper_room_team_controls import report


def submission_reader(browser, mobile, base, payload, target, committees, capture):
    """Only the standalone reader document may load. This context has no account cookie."""
    viewport = {"width": 320, "height": 688} if mobile else {"width": 1320, "height": 880}
    page = browser.new_page(viewport=viewport, is_mobile=mobile, has_touch=True, service_workers="block",
                            timezone_id="America/New_York")
    q = page.locator
    entry = base + "/reader"
    requests, errors = [], []

    def local(route):
        if not requests and route.request.url == entry and route.request.method == "GET":
            requests.append("reader")
            return route.continue_()
        requests.append("unexpected")
        route.abort()

    page.route("**/*", local)
    page.on("websocket", lambda _: requests.append("socket"))
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    picker, status = q("#reader-seven-file"), q("#reader-seven-status")
    cards, number = q("#reader-seven-items > li"), q("#reader-seven-number")
    agent, summary = q("#reader-seven-agent"), q("#reader-seven-summary")

    def load(data, field=picker):
        field.set_input_files(dict(name="saved.json", mimeType="application/json", buffer=data))

    def at(delta):
        ms = target["recorded_ms"] + delta
        kst = datetime.fromtimestamp(ms/1000, timezone(timedelta(hours=9))).replace(tzinfo=None)
        q("#reader-seven-asof").evaluate("""(field,value)=>{
            field.value=value
            if (!field.value) throw new Error('Invalid datetime-local value')
            field.dispatchEvent(new Event('input',{bubbles:true}))
        }""", kst.isoformat(timespec="milliseconds"))

    def cleared():
        expect(q("#reader-seven-result")).to_be_hidden()
        expect(cards).to_have_count(0)
        expect(agent).to_have_value("all")
        expect(summary).to_be_empty()
        for node in (picker, number, q("#reader-seven-asof")):
            expect(node).to_have_value("")

    try:
        response = page.goto(entry)
        assert response.ok and "connect-src 'none'" in response.headers["content-security-policy"]
        assert not page.context.cookies(base)
        # WebKit offline mode blocks File.arrayBuffer(). Keep its network guard instead.
        if not mobile:
            page.context.set_offline(True)
        load(payload)
        expect(status).to_contain_text("파일을 열었습니다")
        expect(cards).to_have_count(1)
        expect(cards).to_have_attribute("data-seq", str(target["seq"]))
        votes = cards.locator(".reader-seven-vote")
        expect(votes).to_have_count(7)
        actual = votes.evaluate_all("xs=>xs.map(x=>[x.dataset.agent,x.dataset.hit,x.lastElementChild.textContent])")
        result = {None: ("excluded", "방향 평가 제외"), True: ("hit", "방향 일치"), False: ("miss", "방향 불일치")}
        assert actual == [[row["agent"], *result[row["hit"]]] for row in target["rows"]]
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        if capture:
            cards.evaluate("n=>n.scrollIntoView({block:'start'})")
            page.screenshot(path=capture / f"submission-library-{viewport['width']}.png")

        agent.select_option("QUANT")
        expect(cards).to_have_attribute("data-reason", "UNOBSERVED")
        expect(votes).to_have_count(1)
        expect(votes).to_have_attribute("data-hit", "excluded")
        # Use a non-Korean browser zone and require a strictly later cutoff, down to 1 ms.
        for delta, count in ((-1, 0), (0, 0), (1, 1)):
            at(delta)
            expect(cards).to_have_count(count)
            expect(q("#reader-seven-count")).to_contain_text(f"조건 일치 {count}건")
            expect(summary).to_contain_text(f"비교 제외 {count}건")
        number.fill("4")
        expect(cards).to_have_count(0)
        number.fill(str(target["seq"]))
        expect(cards).to_have_count(1)
        q("#reader-seven-clear").tap()
        expect(status).to_contain_text("화면에서 자료를 지웠습니다")
        cleared()

        # Separate synthetic V1 file: 11 adjacent half-hours with the two
        # COMMANDER misses on different pages. Exercise jumps, not just totals.
        sample = json.loads(payload)
        doc = sample["document"]
        start = 1_800_000_000_000
        end = start + 67 * INTERVAL_MS
        rows = [dict(agent=v["agent"], status="ABSTAIN" if v["agent"] == "QUANT" else "COMPLETE",
                     direction="LONG" if v["agent"] in ("ATLAS", "ORBIT", "PULSE", "COMMANDER") else "WAIT")
                for v in target["rows"]]
        doc.update(version=23, asof_ms=end, items=[])
        for i in reversed(range(11)):
            close = start + i * 6 * INTERVAL_MS
            doc["items"].append(dict(seq=2*i+2, close_ms=close, published_ms=close+10000,
                                     start_ms=close+INTERVAL_MS, end_ms=close+7*INTERVAL_MS,
                                     audit_seq=23, recorded_ms=end, open=100, close=99 if i in (0, 10) else 101,
                                     rows=rows))
        sample["sha256"] = sha256(json.dumps(doc, separators=(",", ":")).encode()).hexdigest()
        load(json.dumps(sample, separators=(",", ":")).encode())
        expect(cards).to_have_count(10)
        agent.select_option("COMMANDER")
        expect(summary).to_contain_text("방향 일치 9건")
        expect(summary).to_contain_text("상승 예상 반복 불일치 2건")
        jumps = summary.locator(".pattern button")
        expect(jumps).to_have_text(["제출 #22", "제출 #2"])
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        if capture:
            summary.evaluate("n=>n.scrollIntoView({block:'start'})")
            page.screenshot(path=capture / f"submission-patterns-{viewport['width']}.png")
        jumps.last.tap()
        expect(cards).to_have_count(1)
        expect(cards).to_have_attribute("data-seq", "2")
        expect(cards).to_be_focused()
        expect(votes).to_have_attribute("data-hit", "miss")
        expect(q("#reader-seven-page")).to_have_text("2 / 2쪽")
        q("#reader-seven-prev").tap()
        expect(cards).to_have_count(10)
        number.fill("2")
        expect(summary).to_contain_text("방향 불일치 1건")
        expect(jumps).to_have_count(0)
        q("#reader-seven-reset").tap()
        expect(agent).to_have_value("all")
        expect(number).to_have_value("")
        expect(summary.locator(".stats")).to_have_count(0)
        expect(cards.first.locator(".reader-seven-vote")).to_have_count(7)
        agent.select_option("COMMANDER")
        q("#reader-seven-clear").tap()
        cleared()

        # Without recalculating the digest, a different sequence must fail. A
        # matching checksum cannot authorize an extra flag or a different file type.
        envelope = json.loads(payload)
        content = payload.split(b'"document":', 1)[1][:-1]
        assert sha256(content).hexdigest() == envelope["sha256"]
        altered = content[:-1] + b',"orders_enabled":true}'
        forged = payload.replace(content, altered).replace(envelope["sha256"].encode(),
                                                           sha256(altered).hexdigest().encode())
        damaged = payload.replace(b'"seq":2,', b'"seq":1,')
        assert damaged != payload
        for invalid in (damaged, forged):
            load(payload)
            expect(cards).to_have_count(1)
            load(invalid)
            expect(status).to_contain_text("파일을 열 수 없습니다")
            cleared()
        load(payload, q("#reader-file"))
        expect(q("#reader-status")).to_contain_text("파일을 열 수 없습니다")
        expect(q("#reader-items > li")).to_have_count(0)
        if committees:
            load(committees, q("#reader-file"))
            expect(q("#reader-status")).to_contain_text("파일을 열었습니다")
            load(committees)
            expect(status).to_contain_text("파일을 열 수 없습니다")
            expect(q("#reader-items > li")).to_have_count(0)
            cleared()
        assert requests == ["reader"] and not errors, (requests, errors)
    finally:
        page.close()


def exercise(browser, mobile, folder, capture=None, *, submission_only=False, final_only=False, all_final_only=False,
             ungraded_only=False):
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
        archive_read = q("#archive-read")
        archive_status = q("#archive-status")
        archive_rows = q("#archive-items > li")
        filtered_save = q("#archive-filtered-save")
        history_button = q("#audit-history")
        history_items = q("#history-items > details")
        history_status = q("#history-status")
        history_export = q("#history-export")
        summary_counts = q("#history-summary")
        diagnosis = q("#history-diagnosis")
        unsaved = diagnosis.locator("#history-preview")

        def filter_history(name, key):
            with page.expect_response(lambda r: r.url.endswith("/api/sandbox") and
                                      r.request.post_data_json["action"] == "check_session") as checked:
                q("#history-" + name).select_option(key)
            assert checked.value.ok and checked.value.json()["signed_in"] is True

        def hold_page_check(button):
            # Hold only the user gesture's real authorization request.
            # No replacement responses or mocked cookies.
            button.evaluate("""button => {
              button.addEventListener('click', () => {
                const send = window.fetch
                window.fetch = (url, init) => {
                  window.fetch = send
                  if (url !== '/api/sandbox' || JSON.parse(init.body).action !== 'check_session')
                    throw Error('expected a session check before paging')
                  return new Promise(resolve => {
                    window.releasePageCheck = () => resolve(send.call(window, url, init))
                  })
                }
              }, {capture: true, once: true})
            }""")
            button.tap()
            assert page.evaluate("typeof window.releasePageCheck === 'function'")

        def revoke_during_paging(selector, revoke):
            # The passive watch can close the dialog before Playwright taps.
            hold_page_check(q(selector))
            revoke()
            with page.expect_response(lambda r: r.url.endswith("/api/sandbox") and r.status == 403 and
                                      r.request.post_data_json.get("action") == "check_session"):
                page.evaluate("() => {window.releasePageCheck(); delete window.releasePageCheck}")
            expect(q("#research-desk")).to_be_hidden()

        def read_archive(current, button=archive_read):
            with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                      r.request.post_data_json["action"] == "archive") as reply:
                button.tap()
            response = reply.value
            owner, version = current["owner"], current["version"]
            assert response.ok and response.headers["cache-control"] == "no-store"
            assert response.request.post_data_json == dict(action="archive", owner=owner, expected=version, coverage=True)
            body = response.json()
            assert body["owner"] == owner and body["version"] == version
            assert body["paper_only"] and not body["orders_enabled"]
            doc = body["archive"]
            assert doc["format"] == "SPACE_BAR_COMMITTEE_V1" and doc["asof_ms"] == int(clock[0].timestamp()*1000)
            assert len(body["coverage"]) == doc["total"]
            return doc

        def read_history(current, button):
            with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                      r.request.post_data_json["action"] == "audit_history") as reply:
                button.tap()
            result = reply.value
            assert result.ok and result.headers["cache-control"] == "no-store"
            owner, version = current["owner"], current["version"]
            assert result.request.post_data_json == dict(action="audit_history", owner=owner, expected=version,
                                                         calls=True, anchors=True)
            body = result.json()
            assert body["owner"] == owner and body["version"] == version
            assert body["paper_only"] and not body["orders_enabled"]
            document = body["audit_history"]
            assert document["asof_ms"] == int(clock[0].timestamp() * 1000)
            assert [a["seq"] for a in body["anchors"]] == [
                e["seq"] for e in document["audit"]["items"] if e["kind"] == "SUBMIT" and e["source"] == "BYBIT"
                and e["status"] in ("PENDING", "READY", "SCORED")]
            return document["audit"]

        def inspect_prices(current, states, *, blocked=False, turn=None, prefix_count=None, page_states=None,
                           final=False, all_final=False):
            button = "#preview-all-final" if all_final else {
                None: "#history-check", 1: "#preview-next", 0: "#preview-previous"}[turn]
            with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                      r.request.post_data_json["action"] == "audit_check") as reply:
                q(button).tap()
            response = reply.value
            assert response.ok and response.headers["cache-control"] == "no-store"
            request = dict(action="audit_check", owner=current["owner"], expected=current["version"], preview=True)
            if all_final:
                assert final and turn is None
                request["offer_final"] = True
            elif turn:
                request["preview_page"] = turn
            else:
                request["offer_prefix"] = True
            assert response.request.post_data_json == request
            check = response.json()["audit_check"]
            rows = check["items"]
            assert [r["state"] for r in rows] == states
            if turn:
                ids = [r["seq"] for r in rows if r["state"] == "QUEUED"]
                queued = [dict(seq=n, state=s) for n, s in zip(ids, page_states or ["DIRECT"]*len(ids), strict=True)]
                assert check["page"] == dict(number=turn, items=queued)
            else:
                assert "page" not in check
            expect(q("#history-check-status")).to_contain_text("미저장")
            if final:
                expect(q("#risk-stop")).to_be_hidden()
            else:
                expect(q("#risk-stop")).to_be_enabled()
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            save_prefix = unsaved.locator("#preview-save")
            if prefix_count is None:
                assert "prefix" not in check
                expect(save_prefix).to_have_count(0)
            if not blocked:
                assert "preview" not in check and "save_blocked" not in check
                expect(unsaved).to_have_count(0)
                return rows
            assert check["save_blocked"] == "TEAM_CAPACITY"
            batch = check["page"]["items"] if turn else rows
            selected = [r["seq"] for r in batch if r["state"] not in ("GAP", "CONFLICT", "QUEUED")]
            assert [s["seq"] for s in check["preview"]] == selected
            summary = q("#history-preview > summary")
            expect(summary).to_have_text(f"미저장 평가 {len(selected)}건")
            if turn is None and not all_final:
                summary.tap()
            expect(unsaved).to_have_js_property("open", True)
            if "QUEUED" in states:
                assert unsaved.evaluate("""node=>{
                  const {left,right}=node.getBoundingClientRect()
                  return ['previous','count','next'].every(id=>{
                    const box=node.querySelector('#preview-'+id).getBoundingClientRect()
                    return box.width>0 && box.left>=left && box.right<=right
                  })
                }""")
            cards = unsaved.locator("details[data-preview-seq]")
            assert cards.evaluate_all("xs=>xs.map(x=>+x.dataset.previewSeq)") == selected
            expect(run).to_be_disabled()
            if prefix_count is not None:
                offer = check["prefix"]
                fields = {"count", "token", "final"} if final else {"count", "token"}
                if all_final:
                    fields.add("all")
                    assert offer["all"] is True
                assert not turn and set(offer) == fields and offer["count"] == prefix_count
                if final:
                    assert offer["final"] is True
                token = offer["token"]
                assert len(token) == 64 and all(c in "0123456789abcdef" for c in token)
                expect(save_prefix).to_have_text(f"마지막 평가 {prefix_count}건 저장" if final else
                                                 f"앞 {prefix_count}건 평가 저장")
                expect(save_prefix).to_be_visible()
                if all_final:
                    expect(save_prefix).to_be_disabled()
                else:
                    expect(q("#preview-confirm-final, #preview-all-final")).to_have_count(0)
                    expect(save_prefix).to_be_enabled()
                assert save_prefix.bounding_box()["height"] >= 44
                assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                return offer
            return check["preview"]

        def open_preview(score, source, count):
            box = unsaved.locator(f'details[data-preview-seq="{score["seq"]}"]')
            box.locator("summary").tap()
            for label in ("Bybit BTCUSDT", source, "30분 가격 변화", "시가", "종가"):
                expect(box).to_contain_text(label)
            move = box.locator(".audit-move")
            expect(move).to_be_visible()
            assert abs(float(move.inner_text().strip().removesuffix("%")) - score["change_pct"]) < 1e-7
            rows = box.locator(".audit-row")
            expect(rows).to_have_count(count)
            grades = {True: "적중", False: "오판", None: "방향 평가 제외"}
            actual = rows.evaluate_all("xs=>xs.map(x=>[x.dataset.agent,x.querySelector('b').textContent])")
            assert [name for name, _ in actual] == [r["agent"] for r in score["rows"]]
            for (name, text), row in zip(actual, score["rows"]):
                assert name in text and grades[row["hit"]] in text
            assert box.evaluate("""n=>[n,...n.querySelectorAll('.audit-row')].every(
                x=>x.clientWidth>0 && x.scrollWidth<=x.clientWidth)""")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            return box

        def capture_history(name, node):
            if capture:
                assert not q("#sandbox").is_visible() and not q("#account-body code").is_visible()
                node.evaluate("""node=>{
                    const body=document.getElementById('desk-body')
                    body.scrollTop+=node.getBoundingClientRect().top-body.getBoundingClientRect().top-8
                }""")
                page.screenshot(path=str(capture / f"{name}-{page.viewport_size['width']}.png"))

        def check_history(earlier):
            # Exercise the real account, commit and replay paths without 60 extra UI actions.
            # Keep one frozen close: repeated submissions are not independent price windows.
            session, = [c for c in page.context.cookies(base) if c["name"] == accounts.name]
            cookie = accounts.name + "=" + session["value"]
            store = DeskStore(accounts)
            current, snapshot = earlier, app.report()
            for _ in range(30):
                for action in ("convene", "submit"):
                    version = current["version"]
                    body = dict(action=action, owner=earlier["owner"], expected=version, request_id=f"{version+1:032x}",
                                agent="ALL", source="BYBIT", close_ms=snapshot["market"]["close_ms"])
                    current = store.handle(cookie, body, lambda: snapshot)
            recent = current["audit"]
            assert (recent["total"], recent["pending"], recent["scored"]) == (36, 30, 6)
            assert not current["paper"]["history"] and recent["statistics"] == earlier["audit"]["statistics"]
            reopen()
            expect(items).to_have_count(30)
            expected = dict(recent, items=recent["items"] + earlier["audit"]["items"])
            all_records = read_history(current, history_button)
            assert all_records == expected
            assert len({e["seq"] for e in all_records["items"]}) == 36
            calls = q("#history-calls")
            expect(calls).to_contain_text("7인 소집 31건 · 제출 31건 · 미제출 0건")
            calls.locator("summary").tap()
            calls.locator("select").select_option(index=30)
            first_submit = all_records["items"][-1]["seq"]
            expect(calls.locator("button")).to_contain_text(f"제출 #{first_submit} 보기")
            calls.locator("button").tap()
            expect(history_status).to_contain_text("2 / 2")
            expect(q(f'#history-items details[open][data-seq="{first_submit}"]')).to_be_visible()
            coverage = analysis_desk_store.meeting_coverage

            def broken_link(events, now):
                trace = coverage(events, now)
                trace[-1]["submit_seq"] = trace[-2]["submit_seq"]
                return trace

            with patch.object(analysis_desk_store, "meeting_coverage", side_effect=broken_link):
                history_button.tap()
                expect(history_status).to_contain_text("조회 실패")
                expect(calls).to_be_empty()
                expect(history_export).to_be_hidden()
            assert read_history(current, history_button) == expected
            print("WebKit 320" if mobile else "Chromium desktop",
                  "7-seat open, oldest call jump and broken submission link blocked OK", flush=True)
            expect(history_status).to_contain_text("전체 36건")
            expect(history_status).to_contain_text("1 / 2")
            expect(history_items).to_have_count(30)
            assert history_items.evaluate_all("a=>a.map(e=>+e.dataset.seq)") == [e["seq"] for e in recent["items"]]
            expect(q("#history-prev")).to_be_disabled()
            expect(q("#history-check")).to_be_disabled()
            capture_history("recent", history_status)
            for key, size in (("submission", 31), ("analysis", 3), ("review", 2),
                              ("pending", 30), ("scored", 6), ("ready", 0), ("excluded", 0)):
                expect(summary_counts.locator(f'[data-key="{key}"]')).to_contain_text(f" {size}건")
            filter_history("kind", "analysis")
            expect(history_items).to_have_count(3)
            expect(q("#history-nav")).to_be_hidden()
            filter_history("state", "pending")
            expect(history_items).to_have_count(0)
            expect(history_status).to_contain_text("조건에 맞는 기록이 없습니다")
            filter_history("state", "scored")
            expect(history_items).to_have_count(3)
            filter_history("origin", "direct")
            expect(q("#history-items [data-origin=direct]")).to_have_count(3)
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            capture_history("filtered-analysis", history_status)
            with page.expect_download() as complete:
                assert read_history(current, history_export) == expected
            assert json.loads(complete.value.path().read_text(encoding="utf-8")) == expected
            # The only graded submission is off page and excluded by the current analysis filter.
            with page.expect_download() as submissions:
                assert read_history(current, q("#history-library")) == expected
            submitted, = json.loads(submissions.value.path().read_bytes())["document"]["items"]
            assert submitted["seq"] == expected["items"][-1]["seq"]
            expect(history_items).to_have_count(3)
            expect(q("#history-kind")).to_have_value("analysis")
            expect(q("#history-state")).to_have_value("scored")
            expect(q("#history-origin")).to_have_value("direct")
            assert read_history(current, history_button) == expected
            expect(history_items).to_have_count(30)
            q("#history-next").tap()
            expect(history_status).to_contain_text("2 / 2")
            expect(q("#history-next")).to_be_disabled()
            expect(history_items).to_have_count(6)
            for i, item in enumerate(earlier["audit"]["items"]):
                box = history_items.nth(i)
                expect(box).to_have_attribute("data-seq", str(item["seq"]))
                expect(box).to_have_attribute("data-status", "SCORED")
                expect(box.locator(".audit-row")).to_have_count(len(item["rows"]))
            assert all_records["items"][-1]["kind"] == "SUBMIT"
            expect(history_items.last.locator(".audit-row")).to_have_count(7)
            expect(q("#history-items details .audit-row[data-agent=SHIELD]").first).to_be_attached()
            capture_history("older", history_status)
            history_items.last.locator("summary").tap()
            expect(history_items.last).to_contain_text("시가")
            expect(history_items.last.locator(".audit-row").first).to_be_visible()
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            capture_history("seven", history_items.last)

            # Jump by the submission sequence, not its index in the mixed audit.
            signals = [e for e in all_records["items"] if e["kind"] == "SUBMIT"]
            oldest = signals[-1]
            assert oldest["status"] == "SCORED" and oldest not in recent["items"]
            # The underlying submission has also left the thirty-event desk.
            assert oldest["seq"] not in {e["seq"] for e in current["events"]}
            box = history_items.last
            original = box.locator(".submission-open")
            panel = box.locator(".submission-evidence")
            action = analysis_audit.submission_evidence

            def invalid_original(events, now, seq):
                doc = action(events, now, seq)
                # Equivalent JSON, different bytes from the graded reference.
                doc["rows"]["ATLAS"] += " "
                return doc

            def invalid_target(events, now, seq):
                doc = action(events, now, seq)
                doc["discussion"][6]["target"] = "COMMANDER"
                return doc

            def invalid_question(events, now, seq):
                doc = action(events, now, seq)
                doc["discussion"][6]["text"] += " 바뀐 질문"
                return doc

            for altered in (invalid_original, invalid_target, invalid_question):
                with patch.object(analysis_audit, "submission_evidence", side_effect=altered):
                    with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                              r.request.post_data_json["action"] == "submission_evidence"):
                        original.tap()
                    expect(original).to_contain_text("다시 조회")
                    expect(panel).to_be_empty()
                    expect(box).to_contain_text("조회 실패")
            with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                      r.request.post_data_json["action"] == "submission_evidence") as lookup:
                original.tap()
            response = lookup.value
            assert response.ok and response.headers["cache-control"] == "no-store"
            assert response.request.post_data_json == dict(action="submission_evidence", owner=current["owner"],
                                                           expected=current["version"], submission_seq=oldest["seq"])
            doc = response.json()["submission_evidence"]
            assert len(doc["rows"]) == 7 and doc["audit_seq"] == oldest["audit_seq"]
            expect(original).to_have_attribute("aria-expanded", "true")
            select = panel.locator("select")
            expect(select.locator("option")).to_have_count(8)
            for vote in oldest["rows"]:
                name = vote["agent"]
                row = doc["rows"][name]
                assert sha256(row.encode()).hexdigest() == vote["reference"]
                detail = json.loads(row)
                select.select_option(name)
                expect(panel.locator(".desk-heading b")).to_contain_text(name)
                expect(panel.locator(".desk-line span")).to_have_text(
                    [detail[k] for k in ("evidence", "counter", "risk", "invalid_if")])
                expect(panel.locator(".desk-values dt")).to_have_text(list(detail["metrics"]))
                expect(panel.locator(".submission-grade")).to_contain_text(
                    "방향 평가 제외" if vote["hit"] is None else "적중" if vote["hit"] else "오판")
                assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            capture_history("seven-original", panel)
            select.select_option("discussion")
            assert len(doc["discussion"]) == 13
            expect(panel.locator(".desk-speech p")).to_have_text([line["text"] for line in doc["discussion"]])
            expect(panel).not_to_contain_text("CHART")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            box.locator("summary").tap()
            expect(panel).to_be_empty()
            box.locator("summary").tap()
            expect(original).to_have_attribute("aria-expanded", "false")

            # A completed HTTP response can still be waiting for JSON decoding
            # when the user retracts the lookup. It must not reopen the panel.
            page.evaluate("""() => {
              const decode = Response.prototype.json
              Response.prototype.json = async function() {
                const result = await decode.call(this)
                if (!result.submission_evidence) return result
                Response.prototype.json = decode
                return new Promise(resolve => {
                  window.finishEvidence = () => resolve(result)
                  document.body.dataset.decoded = 'waiting'
                })
              }
            }""")
            original.tap()
            expect(q("body")).to_have_attribute("data-decoded", "waiting")
            original.tap()
            page.evaluate("() => {window.finishEvidence(); delete window.finishEvidence; delete document.body.dataset.decoded}")
            expect(history_export).to_be_enabled()
            expect(panel).to_be_empty()
            expect(original).to_have_attribute("aria-expanded", "false")
            print("WebKit 320" if mobile else "Chromium desktop",
                  "archived submission: seven original reports, debate, tamper block and close reset OK", flush=True)

            cards = q("#outcome-items > details")
            count_label = q("#outcome-count")
            history_items.last.locator("button.recall-link").tap()
            expect(count_label).to_contain_text("4 / 4")
            assert cards.evaluate_all("a=>a.map(e=>+e.dataset.seq)") == [r["seq"] for r in signals[30:]]
            expect(cards.last).to_have_js_property("open", True)
            expect(cards.last).to_have_attribute("data-state", "NO_ORDER")
            expect(cards.last).to_contain_text(f'평가 #{oldest["audit_seq"]}')
            expect(cards.last.locator("summary")).to_be_in_viewport()
            expect(q("#outcome-next")).to_be_disabled()
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            capture_history("outcome-oldest", cards.last)
            q("#outcome-prev").tap()
            expect(count_label).to_contain_text("3 / 4")
            assert cards.evaluate_all("a=>a.map(e=>+e.dataset.seq)") == [r["seq"] for r in signals[20:30]]
            with page.expect_download() as download:
                assert read_history(current, history_export) == expected
            assert download.value.suggested_filename == f'space-bar-audit-all-v{current["version"]}.json'
            raw = download.value.path().read_text(encoding="utf-8")
            assert json.loads(raw) == expected
            assert not any(key in raw for key in (current["owner"], "request_id", "meeting_id", "question", "bars"))
            expect(history_status).to_contain_text("2 / 2")
            q("#history-prev").tap()
            expect(history_status).to_contain_text("1 / 2")
            expect(history_items).to_have_count(30)
            q("#history-close").tap()
            expect(history_items).to_have_count(0)
            expect(items).to_have_count(30)

            # An older verdict must agree with its own scored COMMANDER row
            # even when it is outside the current report page and the desk's recent 30.
            outcomes = analysis_trade_review.outcomes

            def wrong_direction(events, now):
                doc = outcomes(events, now)
                target = doc["audit"]["items"][-1]
                assert target == oldest
                target["decision"] = "SHORT" if target["decision"] == "LONG" else "LONG"
                return doc

            count = len(downloads)
            with patch.object(analysis_trade_review, "outcomes", side_effect=wrong_direction) as changed:
                for button, failure in (("#outcome-export", "저장 실패"), ("#outcome-review", "조회 실패")):
                    q(button).tap()
                    expect(q("#outcome-status")).to_contain_text(failure)
                    expect(cards).to_have_count(0)
                    expect(q("#outcome-export")).to_be_hidden()
                    expect(q("#outcome-nav")).to_be_hidden()
                    expect(q("#risk-stop")).to_be_enabled()
                assert changed.call_count == 2
            with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                      r.request.post_data_json["action"] == "view") as view:
                q("#outcome-refresh").tap()
            assert view.value.json()["audit"] == recent
            q("#outcome-review").tap()
            expect(count_label).to_contain_text("1 / 4")
            expect(cards).to_have_count(10)
            assert len(downloads) == count
            print("WebKit 320" if mobile else "Chromium desktop",
                  "oldest submission jump, 4 pages, direction mismatch blocked and refreshed OK", flush=True)

            # A bad old record must also invalidate an export from page one.
            assert read_history(current, history_button) == expected
            expect(history_export).to_be_enabled()
            original = analysis_audit.audit_history

            def tamper(events, now):
                doc = original(events, now)
                doc["audit"]["items"][-1]["rows"][0]["reference"] = '<img src=x onerror="window.injected=true">'
                return doc

            # Synthetic projections of two verified, same-close rows below
            # the recent 30. Both were recorded by different audit batches.
            def reused(events, now, wrong=False):
                doc = original(events, now)
                rows = doc["audit"]["items"]
                source, target = rows[-1], rows[-2]
                assert source["close_ms"] == target["close_ms"] and source["audit_seq"] < target["audit_seq"]
                target.update(reused_audit_seq=source["audit_seq"],
                              reused_subject_seq=target["seq"] if wrong else source["seq"])
                return doc

            with patch.object(analysis_audit, "audit_history", side_effect=reused):
                read_history(current, history_button)
                expect(summary_counts.locator("[data-key=reused]")).to_contain_text("이전 감사 1건")
                filter_history("origin", "reused")
                expect(history_items).to_have_count(1)
                history_items.first.locator("summary").tap()
                expect(history_items.first).to_contain_text(f'이전 감사 #{oldest["audit_seq"]}')
                expect(history_items.first).to_contain_text(f'대상 #{oldest["seq"]}')
            with patch.object(analysis_audit, "audit_history", side_effect=lambda *args: reused(*args, wrong=True)):
                history_button.tap()
                expect(history_status).to_contain_text("조회 실패")
                expect(summary_counts).to_be_empty()
                expect(history_items).to_have_count(0)
                expect(q("#risk-stop")).to_be_enabled()
            assert read_history(current, history_button) == expected
            expect(history_export).to_be_enabled()
            count = len(downloads)
            with patch.object(analysis_audit, "audit_history", side_effect=tamper):
                history_export.tap()
                expect(history_status).to_contain_text("저장 실패")
                expect(history_export).to_be_hidden()
                expect(history_items).to_have_count(0)
                expect(q("#history-nav")).to_be_hidden()
                expect(q("#risk-stop")).to_be_enabled()
            with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                      r.request.post_data_json["action"] == "view") as view:
                q("#history-refresh").tap()
            assert view.value.json()["audit"] == recent
            assert read_history(current, history_button) == expected
            expect(history_items).to_have_count(30)
            assert len(downloads) == count and not page.evaluate("window.injected")
            page.evaluate("window.dispatchEvent(new Event('offline'))")
            expect(panel).to_be_hidden()
            expect(history_items).to_have_count(0)
            expect(history_status).to_be_empty()
            expect(summary_counts).to_be_empty()
            expect(q("#history-controls")).to_be_hidden()
            expect(history_export).to_be_hidden()
            expect(q("#history-nav")).to_be_hidden()
            # The 31st ungraded submission is also immature. A recent-only
            # projection cannot tell, but the full report can rule it out.
            for action in ("convene", "submit"):
                version = current["version"]
                body = dict(action=action, owner=earlier["owner"], expected=version, request_id=f"{version+1:032x}",
                            agent="ALL", source="BYBIT", close_ms=snapshot["market"]["close_ms"])
                current = store.handle(cookie, body, lambda: snapshot)
            assert current["audit"]["pending"] == 31
            reopen()
            expect(q("#audit-guide")).to_contain_text("최근 30건보다 앞선")
            read_history(current, history_button)
            expect(summary_counts.locator("[data-key=pending]")).to_contain_text("31건")
            expect(q("#audit-guide")).to_contain_text("아직 평가 구간이 마감되지 않았습니다")
            expect(run).to_be_disabled()
            return current

        def check_recall(earlier, revision, reviewed, audit_seq):
            session, = [c for c in page.context.cookies(base) if c["name"] == accounts.name]
            cookie = accounts.name + "=" + session["value"]
            owner = earlier["owner"]
            store = DeskStore(accounts)
            events = store.journal.read(cookie, owner)
            first = len(events) + 1
            snapshot = app.report()
            # Compute ten same-close committees in-process, then persist each
            # event through the authenticated ledger at the original clock.
            for _ in range(10):
                append_research(events, snapshot, "research", "review", "finish")
            for event in events[first-1:]:
                seq = event["seq"]
                store.journal.append(cookie, owner, expected=seq-1, request_id=f"{seq:032x}",
                                     kind=event["kind"], data=event["data"])
            advance(17)
            latest = len(events) + 1
            current = store.handle(cookie, dict(action="research", owner=owner, expected=latest-1,
                                   request_id=f"{latest:032x}", agent="ALL", source="BYBIT",
                                   close_ms=app.report()["market"]["close_ms"]), app.report)
            frozen = store.journal.read(cookie, owner)
            assert current["version"] == len(frozen) == latest
            field, read = q("#recall-round"), q("#recall-read")
            status, rows = q("#recall-status"), q("#recall-items > li")
            filters, export = q("#recall-filter"), q("#recall-save")
            purpose = q("#recall-purpose")

            def select_filter(value, control=filters):
                with page.expect_response(lambda r: r.url.endswith("/api/sandbox") and
                                          r.request.post_data_json["action"] == "check_session") as checked:
                    control.select_option(value)
                response = checked.value
                assert response.request.post_data_json == dict(action="check_session", account=owner)
                assert response.ok and response.json()["signed_in"] is True

            def lookup(seq, button=read, code=200):
                with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                          r.request.post_data_json["action"] == "recall") as reply:
                    button.tap()
                response = reply.value
                assert response.request.post_data_json == dict(action="recall", owner=owner,
                                                               expected=latest, round_seq=seq)
                assert response.status == code and response.headers["cache-control"] == "no-store"
                if code == 400:
                    assert response.json() == dict(reason="RECALL_UNAVAILABLE")
                    return
                body = response.json()
                assert body["owner"] == owner and body["version"] == latest
                assert body["paper_only"] and not body["orders_enabled"]
                doc = body["recall"]
                assert doc["format"] == "SPACE_BAR_RECALL_V1" and doc["round_seq"] == seq
                assert doc["asof_ms"] == int(clock[0].timestamp()*1000)
                cutoff = frozen[seq-1]["data"]["frame"]["close_ms"]
                assert doc["cutoff_ms"] == cutoff == doc["archive"]["asof_ms"] + 1
                for row in doc["archive"]["items"]:
                    assert row["seq"] < seq and row["finished_ms"] < cutoff
                    assert not row["assessment"] or row["assessment"]["recorded_ms"] < cutoff
                return doc

            ballots = q("#recall-ballots")
            chooser = q("#recall-role")

            def directions(seq, original):
                with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                          r.request.post_data_json["action"] == "recall_library") as reply:
                    ballots.tap()
                response = reply.value
                assert response.request.post_data_json == dict(action="recall_library", owner=owner,
                                                               expected=latest, round_seq=seq)
                assert response.ok and response.headers["cache-control"] == "no-store"
                comparison = response.json()["recall_library"]
                assert comparison["recall"] == original
                assert [r["seq"] for r in comparison["details"]] == [r["seq"] for r in original["archive"]["items"]]
                expect(chooser).to_be_visible()
                expect(chooser.locator("option[value]:not([value=''])")).to_have_count(15)
                expect(chooser).to_have_value("")
                expect(ballots).to_be_hidden()
                return comparison["details"][-1]

            reopen()
            # This is the whole current journal, not a frozen round's recall.
            # The open round and the unreviewed revision count as exclusions.
            ids = [first+1+3*i for i in reversed(range(10))] + [reviewed]
            archive = read_archive(current)
            assert archive["total"] == 13 and [r["seq"] for r in archive["items"]] == ids
            omitted = q("#archive-excluded > li")
            q("#archive-omissions summary").tap()
            expect(omitted).to_have_count(2)
            expect(omitted.first).to_contain_text(f"시작 #{latest}")
            expect(omitted.first).to_have_attribute("data-state", "ACTIVE")
            expect(omitted.last).to_contain_text(f"마지막 재분석 #{revision}")
            expect(omitted.last).to_have_attribute("data-state", "UNREVIEWED")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            capture_history("excluded", q("#archive-omissions"))
            q("#archive-omissions summary").tap()
            report = q("#archive-summary")
            page_count = q("#archive-count")
            state, topic = q("#archive-filter"), q("#archive-purpose")
            expect(report).to_contain_text("전체 시작 13건 · 수록 11건 · 제외 2건")
            expect(report).to_contain_text("평가 완료 1건 · 평가 확인 필요 0건 · 마감 대기 10건")
            expect(page_count).to_contain_text("조건 일치 11건 · 1 / 2쪽")
            expect(filtered_save).to_be_hidden()
            expect(q("#archive-prev")).to_be_disabled()
            assert archive_rows.evaluate_all("a=>a.map(n=>+n.dataset.seq)") == ids[:10]
            expect(q('#archive-items > li[data-state="pending"]')).to_have_count(10)
            capture_history("archive", report)
            q("#archive-next").tap()
            expect(page_count).to_contain_text("2 / 2쪽")
            expect(q("#archive-next")).to_be_disabled()
            expect(archive_rows).to_have_count(1)
            expect(archive_rows.first).to_have_attribute("data-state", "scored")
            expect(archive_rows.first).to_have_attribute("data-seq", str(reviewed))
            expect(archive_rows.first).to_contain_text(f"검토 #{reviewed}")
            expect(archive_rows.first).to_contain_text(f"평가 #{audit_seq}")
            q("#archive-prev").tap()
            expect(page_count).to_contain_text("1 / 2쪽")
            select_filter("unassigned", topic)
            expect(q("#archive-nav")).to_be_hidden()
            expect(archive_rows).to_have_count(10)
            select_filter("scored", state)
            expect(archive_rows).to_have_count(0)
            select_filter("ASSET", topic)
            expect(archive_rows).to_have_count(1)
            expect(archive_rows.first).to_have_attribute("data-seq", str(reviewed))
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            capture_history("archive-filtered", state)
            # Each download reauthenticates and fetches a fresh snapshot.
            # The original unfiltered TXT must include both pages.
            for button, suffix, expected in ((filtered_save, "-filtered", [reviewed]), (save, "", ids)):
                with page.expect_download() as download:
                    assert read_archive(current, button) == archive
                assert download.value.suggested_filename == f"space-bar-committee{suffix}-v{latest}.txt"
                raw = download.value.path().read_text(encoding="utf-8")
                assert raw.count("검토 #") == len(expected) and all(f"검토 #{seq} ·" in raw for seq in expected)
                assert f"평가 #{audit_seq}" in raw and raw.count("회의 목적 · 특정 종목 분석") == 1
                assert not any(s in raw for s in (owner, "request_id", "meeting_id", "question", "frame"))
                if suffix:
                    assert "저장 조건 · 평가 완료 · 특정 종목 분석" in raw and "조건 일치 1건" in raw
            q("#archive-close").tap()
            expect(q("#archive-excluded")).to_be_empty()
            expect(q("#archive-omissions")).to_be_hidden()
            expect(archive_rows).to_have_count(0)
            expect(q("#archive-result")).to_be_hidden()
            expect(filtered_save).to_be_hidden()

            q("#recall-panel > summary").tap()
            expect(field).to_have_value(str(latest))
            doc = lookup(latest)
            assert [row["seq"] for row in doc["archive"]["items"]] == ids
            assert doc["archive"]["items"][-1]["purposes"] == ["ASSET"]
            assert all("purposes" not in item for item in doc["archive"]["items"][:-1])
            assert sorted(doc["included"]) == sorted(ids) and doc["assessed"] == [reviewed]
            coverage = "당시 전체 · 평가 완료 1건 · 마감 후 미저장 0건 · 마감 대기 10건"
            expect(status).to_contain_text(coverage)
            expect(q('#recall-items > li[data-state="pending"]')).to_have_count(10)
            expect(rows.first).to_contain_text("평가 구간 종료 예정")
            expect(rows).to_have_count(10)
            expect(q("#recall-items .recall-prediction")).to_have_count(0)
            expect(q("#recall-prev")).to_be_disabled()
            expect(q("#recall-count")).to_contain_text("11건 · 1 / 2")
            for i, seq in enumerate(ids[:10]):
                expect(rows.nth(i)).to_contain_text(f"회의 #{seq} ·")
                expect(rows.nth(i)).to_contain_text("당시 입력 포함")
            capture_history("recall", status)
            select_filter("outside")
            expect(rows).to_have_count(0)
            expect(q("#recall-nav")).to_be_hidden()
            # Filtering must intersect with the frozen-input scope. Only
            # the reviewed meeting on page two was assigned an explicit purpose.
            select_filter("ASSET", purpose)
            expect(rows).to_have_count(0)
            select_filter("all")
            expect(rows).to_have_count(1)
            expect(rows.first).to_contain_text(f"회의 #{reviewed} ·")
            expect(rows.first).to_contain_text("회의 목적 · 특정 종목 분석")
            expect(rows.first).to_contain_text(f"평가 #{audit_seq} ·")
            expect(rows.first).to_have_attribute("data-state", "scored")
            expect(status).to_contain_text(coverage)  # Across both pages, independent of the purpose filter.
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            capture_history("recall-purpose", purpose)
            select_filter("unassigned", purpose)
            expect(rows).to_have_count(10)
            expect(q("#recall-nav")).to_be_hidden()
            select_filter("all", purpose)
            expect(q("#recall-count")).to_contain_text("11건 · 1 / 2")
            select_filter("regime")
            matched = [r for r in doc["archive"]["items"] if r["regime"] == doc["regime"]]
            expect(rows).to_have_count(min(10, len(matched)))
            select_filter("input")
            q("#recall-next").tap()
            expect(rows).to_have_count(1)
            expect(rows.first).to_contain_text(f"회의 #{reviewed} ·")
            expect(rows.first).to_contain_text(f"평가 #{audit_seq} ·")
            expect(q("#recall-next")).to_be_disabled()
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            capture_history("recall-assessed", status)
            detail = directions(latest, doc)
            expect(q("#recall-count")).to_contain_text("11건 · 2 / 2")
            assert detail["opening"] > 0 and detail["closing"] > 0
            select_filter("CHART", chooser)
            opinion = rows.first.locator(".recall-opinion")
            chart, = [row for row in detail["opinions"] if row["agent"] == "CHART"]
            if chart["direction"] == "WAIT":
                verdict = "비교 제외"
            else:
                change = detail["closing"] / detail["opening"] - 1
                hit = change > 0 if chart["direction"] == "LONG" else change < 0
                verdict = "방향 일치" if hit else "방향 불일치"
            expect(opinion).to_contain_text("CHART")
            expect(opinion).to_contain_text(verdict)
            origin = doc["archive"]["items"][-1]["initial_seq"]
            assert origin == new_round["team"]["seq"] and origin != revision
            expect(rows.first).to_contain_text(f"최종 검토 근거 #{origin}")
            expect(rows.first).to_contain_text("USDT")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            capture_history("recall-ballots", chooser)
            select_filter("SECRETARY", chooser)
            expect(opinion).to_contain_text("SECRETARY")
            expect(opinion).to_contain_text("비교 제외")
            expect(opinion).not_to_contain_text("CHART")

            # A saved assessment can prepare a MEMORY question, but only
            # for the selected cutoff. Do not overwrite a draft or send it.
            prediction = rows.first.locator(".recall-prediction")
            prediction.locator("summary").tap()
            source = prediction.locator(".recall-source")
            expect(source).to_have_value("memory")
            ask = prediction.locator(".recall-ask")
            expect(ask).to_be_disabled()
            role = prediction.locator(".recall-agent")
            expect(role.locator("option[value]:not([value=''])")).to_have_count(15)
            role.select_option("CHART")
            expect(ask).to_be_enabled()
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            q("#team-question").fill("작성 중인 질문")
            ask.tap()
            expect(prediction.locator("[role=status]")).to_contain_text("작성 중인 질문")
            expect(q("#team-question")).to_have_value("작성 중인 질문")
            q("#team-question").fill("")
            ask.tap()
            expect(q("#brief-form")).to_be_visible()
            expect(q("#brief-round")).to_have_value(str(latest))
            expect(q("#brief-agent")).to_have_value("MEMORY")
            expect(q("#brief-task")).to_have_value("ASK")
            expect(q("#brief-question")).to_have_value(f"지난 15인 회의 #{reviewed}에서 CHART 예측이 맞았어?")
            expect(q("#brief-send")).to_be_enabled()
            assert store.journal.read(cookie, owner) == frozen
            q("#brief-direct").tap()
            source.select_option("archive")
            expect(role).to_have_value("CHART")
            ask.tap()
            expect(q("#brief-question")).to_have_value(f"당시 보관함 기준 지난 15인 회의 #{reviewed}에서 CHART 예측이 맞았어?")
            expect(q("#brief-round")).to_have_value(str(latest))
            assert store.journal.read(cookie, owner) == frozen
            q("#brief-direct").tap()
            conclusion = prediction.locator(".recall-subject")
            conclusion.tap()
            expect(q("#brief-question")).to_have_value(f"당시 보관함 기준 15인 회의 #{reviewed} 결과가 맞았어?")
            expect(q("#brief-round")).to_have_value(str(latest))
            expect(q("#brief-agent")).to_have_value("MEMORY")
            q("#brief-direct").tap()
            source.select_option("memory")
            conclusion.tap()
            expect(q("#brief-question")).to_have_value(f"15인 회의 #{reviewed} 결과가 맞았어?")
            assert store.journal.read(cookie, owner) == frozen
            q("#brief-direct").tap()
            with page.expect_download() as download:
                assert lookup(latest, export) == doc
            assert download.value.suggested_filename == f"space-bar-recall-{latest}-v{latest}.txt"
            raw = download.value.path().read_text(encoding="utf-8")
            assert f"분석 #{latest}" in raw and f"평가 #{audit_seq}" in raw and "당시 입력 포함" in raw
            assert coverage in raw and raw.count("평가 구간 종료 예정") == 10
            assert raw.count("회의 목적 · 특정 종목 분석") == 1
            assert raw.count("검토 #") == 11 and not any(s in raw for s in (owner, "request_id", "question", "frame"))
            q("#recall-prev").tap()
            expect(rows).to_have_count(10)

            # Even an audit already committed before this analysis was unknown
            # at its cutoff. Later same-close meetings must stay absent too.
            read_history(current, history_button)
            card = q(f'#history-items > details[data-seq="{first}"]')
            card.locator("summary").tap()
            past = lookup(first, card.locator(".recall-link"))
            prior, = past["archive"]["items"]
            assert prior["seq"] == reviewed and prior["assessment"] is None and not past["assessed"]
            # At the exact end of the window, recall still stops one millisecond
            # earlier. Do not copy the current audit's price or completion state.
            assert prior["close_ms"] + 7 * INTERVAL_MS == past["cutoff_ms"]
            assert prior["purposes"] == ["ASSET"]
            expect(field).to_have_value(str(first))
            expect(rows).to_have_count(1)
            expect(status).to_contain_text("평가 완료 0건 · 마감 후 미저장 0건 · 마감 대기 1건")
            expect(rows.first).to_have_attribute("data-state", "pending")
            expect(rows.first).to_contain_text("평가 구간 종료 예정")
            expect(rows.first).not_to_contain_text("평가 #")
            expect(rows.first).to_contain_text("회의 목적 · 특정 종목 분석")
            expect(q("#recall-items .recall-prediction")).to_have_count(0)
            expect(q("#recall-items .recall-archive-prediction")).to_have_count(0)
            capture_history("recall-cutoff", status)
            detail = directions(first, past)
            assert detail["opening"] is None and detail["closing"] is None
            select_filter("CHART", chooser)
            expect(opinion).to_contain_text("당시 평가 없음 · 마감 대기")
            expect(rows.first).not_to_contain_text("USDT")
            expect(rows.first).not_to_contain_text("평가 #")
            expect(q("#recall-items .recall-prediction")).to_have_count(0)
            expect(q("#recall-items .recall-archive-prediction")).to_have_count(0)
            capture_history("recall-withheld", chooser)
            # The latest archive already has prices. A response that reveals
            # even just one of them at this earlier cutoff must be rejected.
            saved_library = analysis_committee_archive.recall_library

            def leaked_price(events, now, round_seq):
                snapshot = saved_library(events, now, round_seq)
                snapshot["details"][0]["opening"] = 123.4
                return snapshot

            assert lookup(first) == past
            with patch.object(analysis_committee_archive, "recall_library", side_effect=leaked_price):
                ballots.tap()
                expect(status).to_contain_text("조회 실패")
                expect(chooser).to_be_hidden()
                expect(rows).to_have_count(0)
                expect(q("#risk-stop")).to_be_enabled()
            print("WebKit 320" if mobile else "Chromium desktop",
                  "15 historical opinions, cutoff prices withheld, scored review, filters, tamper and paging OK")
            field.fill(str(revision))
            expect(rows).to_have_count(0)
            assert not lookup(revision)["archive"]["items"]
            expect(status).to_contain_text("종료 회의 0건")
            expect(export).to_be_hidden()
            field.fill("0")
            read.tap()
            expect(status).to_contain_text("기록 번호를 확인하세요")
            field.fill(str(reviewed))
            lookup(reviewed, code=400)
            expect(status).to_contain_text("이 번호로는 당시 기록을 조회할 수 없습니다")
            field.fill(str(latest))

            # Exercise only the shortcut's response gates here. The actual
            # 100-row cutoff and same-close sibling checks use the journal
            # in test_paper_room_committee_direction.
            retained = [n for n in doc["included"] if n != reviewed]
            archive_only = rows.first.locator(".recall-archive-prediction")
            for size, receipts in ((99, [reviewed]), (100, []), (100, [reviewed])):
                projection = dict(doc, included=retained, memory_count=size, assessed=receipts)
                with patch.object(analysis_committee_archive, "recall", return_value=projection):
                    assert lookup(latest) == projection
                expect(status).to_contain_text(f"당시 기억 {size}행")
                select_filter("outside")
                expect(rows).to_have_count(1)
                expect(rows.first).to_contain_text(f"회의 #{reviewed} ·")
                expect(rows.first).to_contain_text("당시 입력 제외")
                expect(prediction).to_have_count(int(size == 100 and bool(receipts)))
                expect(archive_only).to_have_count(int(size != 100 or not receipts))
                if not receipts:
                    archive_only.locator("summary").tap()
                    expect(archive_only.locator(".recall-source")).to_have_value("archive")
                    expect(archive_only.locator(".recall-source")).to_be_disabled()
                    archive_only.locator(".recall-agent").select_option("CHART")
                    q("#team-question").fill("작성 중인 질문")
                    archive_only.locator(".recall-ask").tap()
                    expect(archive_only.locator("[role=status]")).to_contain_text("작성 중인 질문")
                    expect(q("#team-question")).to_have_value("작성 중인 질문")
                    q("#team-question").fill("")
                    archive_only.locator(".recall-ask").tap()
                    expect(q("#brief-agent")).to_have_value("MEMORY")
                    expect(q("#brief-round")).to_have_value(str(latest))
                    expect(q("#brief-question")).to_have_value(
                        f"당시 보관함 기준 지난 15인 회의 #{reviewed}에서 CHART 예측이 맞았어?")
                    assert store.journal.read(cookie, owner) == frozen
                    q("#brief-direct").tap()
            prediction.locator("summary").tap()
            expect(source).to_have_value("memory")
            expect(prediction).to_contain_text("서버가 당시 보관함의 회의 원본과 평가를 대조")
            role.select_option("QUANT")
            ask.tap()
            expect(q("#brief-agent")).to_have_value("MEMORY")
            expect(q("#brief-round")).to_have_value(str(latest))
            expect(q("#brief-question")).to_have_value(f"지난 15인 회의 #{reviewed}에서 QUANT 예측이 맞았어?")
            assert store.journal.read(cookie, owner) == frozen
            q("#brief-direct").tap()

            assert lookup(latest) == doc
            expect(rows).to_have_count(10)
            count = len(downloads)
            original = analysis_committee_archive.recall

            def tamper(events, now, round_seq):
                data = original(events, now, round_seq)
                data["archive"]["items"][-1]["assessment"]["recorded_ms"] = data["cutoff_ms"]
                return data

            with patch.object(analysis_committee_archive, "recall", side_effect=tamper):
                export.tap()
                expect(status).to_contain_text("저장 실패")
                expect(rows).to_have_count(0)
                expect(export).to_be_hidden()
                expect(q("#risk-stop")).to_be_enabled()
            assert len(downloads) == count

            # A Korean navigation request must open the exact earlier cutoff,
            # without carrying the question to the protected recall endpoint.
            q("#desk-tabs [value=detail]").tap()
            question = f"분석 #{first} 당시 회의 기록을 보여줘"
            q("#desk-question").fill(question)
            with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                      r.request.post_data_json["action"] == "assist") as route:
                assert lookup(first, q("#desk-assist")) == past
            assert route.value.request.post_data_json == dict(action="assist", owner=owner,
                                                              expected=latest, question=question)
            assert route.value.json()["suggestion"] == dict(view="RECALL", seq=first)
            expect(field).to_have_value(str(first))
            expect(rows.first).to_be_visible()
            expect(rows.first).to_contain_text(f"회의 #{reviewed} ·")
            expect(rows.first).not_to_contain_text("평가 #")
            assert len(downloads) == count
            assert read_archive(current) == archive
            expect(archive_rows).to_have_count(10)
            page.evaluate("window.dispatchEvent(new Event('offline'))")
            expect(panel).to_be_hidden()
            expect(archive_rows).to_have_count(0)
            expect(report).to_be_empty()
            expect(archive_status).to_be_empty()
            expect(q("#archive-result")).to_be_hidden()
            expect(status).to_be_empty()
            expect(field).to_have_value("")
            expect(rows).to_have_count(0)
            # Even a local page change rechecks the owner. Drop only this
            # isolated browser's cookie after loading an authenticated report.
            reopen()
            assert read_archive(current) == archive
            expect(archive_rows).to_have_count(10)
            revoke_during_paging("#archive-next", page.context.clear_cookies)
            expect(archive_rows).to_have_count(0)
            expect(report).to_be_empty()
            expect(archive_status).to_be_empty()
            assert len(downloads) == count
            assert store.journal.read(cookie, owner) == frozen
            print("WebKit 320" if mobile else "Chromium desktop",
                  "11 eligible committees, paging, status and purpose, both TXT scopes, prior mismatch and session loss OK")
            print("WebKit 320" if mobile else "Chromium desktop",
                  "11 committee recalls, cutoff, session-checked filters, paging, TXT, tamper, assist, no writes and offline OK")

        def export_summary(current, *, assessed):
            version = current["version"]
            with page.expect_download() as download:
                record, = read_archive(current, save)["items"]
            assert record["purposes"] == ["ASSET"]
            expect(archive_status).to_contain_text("종료 회의 1건 · 제외 1건")
            assert download.value.suggested_filename == f"space-bar-committee-v{version}.txt"
            text = download.value.path().read_text(encoding="utf-8")
            assert current["owner"] not in text and "request_id" not in text and "frame" not in text
            assert "SHIELD" in text and "손익" in text and "적중" in text
            assert f'검토 #{record["seq"]} · 종료 #{record["finish_seq"]}' in text
            assert text.count("회의 목적 · 특정 종목 분석") == 1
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

        def check_submission_questions():
            # A completed 7-person forecast and a later research round in
            # their own journal. The chart on screen has already moved on.
            from test_paper_room_review_memory import _local
            then = clock[0] - timedelta(days=1)
            past = Accounts(folder / "private", base, clock=lambda: then.timestamp())
            store = DeskStore(past)
            bars = candles(63)
            shift = int(then.timestamp() // 300) * INTERVAL_MS - bars[55]["timestamp_ms"]
            for bar in bars:
                bar["timestamp_ms"] += shift
            then = then.replace(second=10, microsecond=0) - timedelta(minutes=then.minute % 5)
            start = then

            def open_journal(*actions):
                nonlocal then
                then = start
                account, cookie = past.handle({"action": "create"}, "", None)
                with patch("agents.analysis_team_session.first_round", new=_local):
                    for n, (action, count) in enumerate(actions):
                        market_data = report(bars[:count])
                        close = market_data["market"]["close_ms"]
                        then = then.fromtimestamp(close / 1000 + 10, then.tzinfo)
                        request = dict(action=action, owner=account["id"], expected=n, request_id=f"{n+1:032x}")
                        if action != "audit":
                            request.update(agent="ALL", source="BYBIT", close_ms=close)
                        current = store.handle(cookie, request, lambda: market_data)
                _, session = accounts.handle(dict(action="login", code=account["code"]), "", None)
                page.context.add_cookies([dict(name=accounts.name, value=session.split(";", 1)[0].split("=", 1)[1],
                                               url=base, httpOnly=True, sameSite="Strict")])
                return account, session, current

            initial = (("convene", 55), ("submit", 55))
            _, _, current = open_journal(*initial, ("research", 56))
            reopen()
            assert read_history(current, history_button)["scored"] == 0
            early = q('#history-items > details[data-seq="2"]')
            early.locator("summary").first.tap()
            expect(early.locator(".recall-subject")).to_be_visible()
            expect(early.locator(".recall-screening")).to_be_visible()
            expect(early.locator(".recall-agent")).to_have_count(0)
            expect(early.locator(".recall-ask")).to_have_count(0)
            early.locator(".recall-source").select_option("archive")
            expect(early).to_contain_text("이 분석 시점에는 가격 평가가 없습니다")
            early.locator(".recall-screening").tap()
            expect(q("#brief-round")).to_have_value("3")
            expect(q("#brief-question")).to_have_value("당시 보관함 기준 7인 제출 #2의 주문 심사 결과는?")
            early_answer = command("brief", "#brief-send")
            assert early_answer["paper"] == current["paper"] and early_answer["audit"]["scored"] == 0
            expect(q('#brief-items .brief-answer[data-agent="MEMORY"]').first).to_contain_text("제출 당시 사전 심사")

            # The same submission has two valid research cutoffs. Only the
            # later one could see its grade, even on today's full audit page.
            _, token, split = open_journal(*initial, ("research", 56), ("audit", 62), ("research", 63))
            reopen()
            audit = read_history(split, history_button)
            submission = next(row for row in audit["items"] if row["seq"] == 2)
            assert submission["audit_seq"] == 4
            early.locator(":scope > summary").tap()
            cutoffs = early.locator("select.recall-round")
            expect(cutoffs).to_have_value("5")
            expect(early.locator(".recall-agent")).to_be_visible()
            # Switching rounds during authorization must invalidate a
            # previously clicked forecast question and its old agent.
            early.locator(".recall-agent").select_option("QUANT")
            hold_page_check(early.locator(".recall-ask"))
            cutoffs.select_option("3")
            with page.expect_response(lambda r: r.url.endswith("/api/sandbox") and
                                      r.request.post_data_json["action"] == "check_session") as checked:
                page.evaluate("() => {window.releasePageCheck(); delete window.releasePageCheck}")
            assert checked.value.ok and checked.value.json()["signed_in"]
            expect(q("#brief-question")).to_be_hidden()
            expect(q("#brief-question")).to_have_value("")
            expect(early.locator(".recall-agent")).to_have_count(0)
            expect(early.locator(".recall-ask")).to_have_count(0)
            expect(early.locator(".recall-subject")).to_be_visible()
            expect(early).to_contain_text("이 분석 시점에는 가격 평가가 없습니다")
            early.locator(".recall-source").select_option("archive")
            early.locator(".recall-screening").tap()
            expect(q("#brief-agent")).to_have_value("MEMORY")
            expect(q("#brief-round")).to_have_value("3")
            expect(q("#brief-question")).to_have_value("당시 보관함 기준 7인 제출 #2의 주문 심사 결과는?")
            earlier = command("brief", "#brief-send")
            assert earlier["dialogue"]["items"][-1]["round_seq"] == 3
            assert all(earlier[k] == split[k] for k in ("team", "risk", "paper"))
            assert earlier["audit"] == audit
            cutoff = next(r["close_ms"] for r in split["dialogue"]["rounds"] if r["seq"] == 3)
            assert cutoff < submission["recorded_ms"]
            at = datetime.fromtimestamp(cutoff/1000, timezone(timedelta(hours=9)))
            reply = q('#brief-items .brief-answer[data-agent="MEMORY"]').first
            expect(reply).to_contain_text(f"{at:%Y-%m-%d %H:%M} KST 마감 전 기록 기준")
            expect(reply).to_contain_text("제출 당시 사전 심사")
            expect(reply).not_to_contain_text("평가 #4")

            # A spent newest round must not erase a usable earlier one.
            live = DeskStore(accounts)
            exhausted = earlier
            for _ in range(12):
                n = exhausted["version"]
                body = dict(action="brief", owner=split["owner"], expected=n, request_id=f"{n+1:032x}",
                            agent="CHART", task="ASK", question="판단 근거는?", round_seq=5, reply_seq=0)
                exhausted = live.handle(token, body, None)
            assert exhausted["dialogue"]["rounds"][0]["remaining"] == 0
            reopen()
            assert read_history(exhausted, history_button) == audit
            early.locator(":scope > summary").tap()
            expect(cutoffs).to_have_value("5")
            expect(cutoffs.locator("option:checked")).to_contain_text("질문 소진")
            expect(early.locator(".recall-prediction")).to_have_count(0)
            cutoffs.select_option("3")
            expect(early.locator(".recall-screening")).to_be_visible()
            expect(early.locator(".recall-agent")).to_have_count(0)

            account, session, current = open_journal(*initial, ("audit", 62), ("research", 63))
            reopen()
            card = q('#audit-items > details[data-seq="2"]')
            card.locator("summary").tap()
            chooser = card.locator(".recall-agent")
            source = card.locator(".recall-source")
            fill = card.locator(".recall-ask")
            expect(fill).to_be_disabled()
            expect(chooser.locator("option")).to_have_count(9)
            expect(source).to_have_value("memory")
            profit = card.locator(".recall-subject")
            expect(profit).to_be_visible()
            screening = card.locator(".recall-screening")
            expect(screening).to_be_visible()
            assert screening.bounding_box()["height"] >= 44
            source.select_option("archive")
            expect(screening).to_be_visible()
            expect(profit).to_be_visible()
            chooser.select_option("ALL")
            fill.tap()
            expect(q("#brief-agent")).to_have_value("MEMORY")
            expect(q("#brief-round")).to_have_value("4")
            expect(q("#brief-question")).to_have_value("당시 보관함 기준 7인 제출 #2에서 누가 맞았어?")
            assert len(DeskStore(accounts).journal.read(session, account["id"])) == 4
            q("#brief-direct").tap()
            source.select_option("memory")
            chooser.select_option("QUANT")
            q("#team-question").fill("임시 질문")
            profit.tap()
            expect(card.locator(".recall-prediction [role=status]")).to_contain_text("작성 중인 질문")
            fill.tap()
            expect(card.locator(".recall-prediction [role=status]")).to_contain_text("작성 중인 질문")
            expect(q("#team-question")).to_have_value("임시 질문")
            q("#team-question").fill("")
            capture_history("submission-choice", card.locator(".recall-prediction"))
            fill.tap()
            expect(q("#brief-round")).to_have_value("4")
            expect(q("#brief-agent")).to_have_value("MEMORY")
            expect(q("#brief-question")).to_have_value("7인 제출 #2에서 QUANT 예측이 맞았어?")
            # Filling a question cannot append a journal event.
            assert len(DeskStore(accounts).journal.read(session, account["id"])) == 4
            with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                      r.request.post_data_json["action"] == "brief") as reply:
                q("#brief-send").tap()
            sent = reply.value.json()
            assert sent["version"] == 5 and not sent["orders_enabled"] and sent["paper_only"]
            assert all(sent[k] == current[k] for k in ("events", "team", "risk", "paper"))
            answer = q('#brief-items .brief-answer[data-agent="MEMORY"]').first
            expect(answer).to_contain_text("QUANT · 판단 보류 · 방향 평가 제외")
            expect(answer).not_to_contain_text("COMMANDER")
            reopen()
            q("#brief-open").tap()
            expect(answer).to_contain_text("7인 제출 #2 · 평가 #3")
            capture_history("submission-answer", answer)
            card.locator("summary").tap()
            expect(source).to_have_value("memory")
            source.select_option("archive")
            chooser.select_option("ALL")
            fill.tap()
            expect(q("#brief-question")).to_have_value("당시 보관함 기준 7인 제출 #2에서 누가 맞았어?")
            expect(q("#brief-send")).to_be_enabled()
            assert len(DeskStore(accounts).journal.read(session, account["id"])) == 5
            with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                      r.request.post_data_json["action"] == "brief") as second:
                q("#brief-send").tap()
            response = second.value.json()
            assert response["version"] == 6 and response["paper"] == current["paper"]
            original = response["dialogue"]["items"][-1]["replies"][0]
            expect(answer.locator(".answer-pattern")).to_have_count(0)
            expect(answer.locator(".answer-ballot")).to_have_count(7)
            assert answer.locator("p").text_content() == original["answer"].removesuffix(" 의견 ID "+original["reference"])
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")

            q("#brief-direct").tap()
            q("#team-question").fill("1대1 초안")
            q("#brief-open").tap()
            q("#brief-question").fill("업무 초안")
            q("#brief-direct").tap()
            expect(q("#brief-question")).to_be_visible()
            expect(q("#brief-question")).to_have_value("업무 초안")
            q("#brief-question").fill("")
            q("#brief-direct").tap()
            expect(q("#team-question")).to_have_value("1대1 초안")
            q("#team-question").fill("")

            reopen()
            card.locator("summary").tap()
            profit.tap()
            expect(q("#brief-round")).to_have_value("4")
            expect(q("#brief-agent")).to_have_value("MEMORY")
            expect(q("#brief-question")).to_have_value("7인 제출 #2의 청산 손익은?")
            assert len(DeskStore(accounts).journal.read(session, account["id"])) == 6
            response = command("brief", "#brief-send")
            assert response["version"] == 7 and response["paper"] == current["paper"]
            expect(answer).to_contain_text("제출 #2에는 연결된 주문이 없어")
            expect(answer).not_to_contain_text("USDT")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            capture_history("submission-no-order", answer)
            q("#brief-direct").tap()

            reopen()
            card.locator("summary").tap()
            screening.tap()
            expect(q("#brief-round")).to_have_value("4")
            expect(q("#brief-agent")).to_have_value("MEMORY")
            expect(q("#brief-question")).to_have_value("7인 제출 #2의 주문 심사 결과는?")
            assert len(DeskStore(accounts).journal.read(session, account["id"])) == 7
            checked = command("brief", "#brief-send")
            assert checked["version"] == 8
            assert all(checked[k] == response[k] for k in ("team", "paper", "risk", "audit"))
            expect(answer).to_contain_text("제출 당시 사전 심사")
            verified_answer = answer.text_content()
            reopen()
            q("#brief-open").tap()
            expect(answer).to_have_text(verified_answer)
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            print("MEMORY submission screening, frozen cutoff, no order and restored answer OK", flush=True)
            q("#brief-direct").tap()

            for button, subject, detail in ((screening, "주문 심사 결과는?", "제출 당시 사전 심사"),
                                             (profit, "청산 손익은?", "제출 #2에는 연결된 주문이 없어")):
                reopen()
                card.locator("summary").tap()
                source.select_option("archive")
                button.tap()
                expect(q("#brief-agent")).to_have_value("MEMORY")
                expect(q("#brief-round")).to_have_value("4")
                expect(q("#brief-question")).to_have_value("당시 보관함 기준 7인 제출 #2의 " + subject)
                sent = command("brief", "#brief-send")
                assert all(sent[k] == checked[k] for k in ("team", "paper", "risk", "audit"))
                expect(answer).to_contain_text("당시 보관함 기준 · 개인 모의 원장")
                expect(answer).to_contain_text(detail)
                assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                q("#brief-direct").tap()
            print("archived screening and settlement with separate pre-assessment controls OK", flush=True)

            # Select the original research round while a newer one is paused.
            # Its seven-person review must not fall back to the new meeting.
            with patch("agents.analysis_team_session.first_round", new=_local):
                latest = command("research")["team"]["seq"]
            q("#brief-open").tap()
            expect(q("#brief-round")).to_have_value(str(latest))
            paused = command("pause", "#team-pause")
            q("#brief-errors > summary").tap()
            prepare = q("#brief-error-ask")
            role = q("#brief-error-role")
            expect(prepare).to_be_disabled()
            q("#brief-round").select_option("4")
            expect(prepare).to_be_enabled()
            expect(role.locator("option")).to_have_count(7)
            q("#brief-question").fill("이전 회차의 질문 초안")
            role.select_option("PULSE")
            prepare.tap()
            expect(q("#brief-error-note")).to_contain_text("작성 중인 질문")
            expect(q("#brief-question")).to_have_value("이전 회차의 질문 초안")
            q("#brief-question").fill("")
            capture_history("error-review", q("#brief-form"))
            prepare.tap()
            prompt = "당시 보관함 기준 7인 PULSE의 같은 국면 반복 오류를 알려줘"
            expect(q("#brief-question")).to_have_value(prompt)
            expect(q("#brief-round")).to_have_value("4")
            expect(q("#brief-agent")).to_have_value("MEMORY")
            expect(q("#brief-task")).to_have_value("ASK")
            assert len(DeskStore(accounts).journal.read(session, account["id"])) == paused["version"]
            result = command("brief", "#brief-send")
            assert result["version"] == paused["version"] + 1
            assert all(result[k] == paused[k] for k in ("team", "risk", "paper", "audit"))
            item = result["dialogue"]["items"][-1]
            assert item["round_seq"] == 4 and item["question"] == prompt and not item["reply_seq"]
            entry = q(f'#brief-items > details[data-seq="{item["seq"]}"]')
            expect(entry).to_contain_text("당시 보관함 기준 · 7인 PULSE")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            reopen()
            q("#brief-open").tap()
            expect(entry).to_contain_text("기록 #4 · BYBIT")
            expect(entry).to_contain_text("당시 보관함 기준 · 7인 PULSE")
            expect(entry.locator(".answer-pattern").first).to_be_visible()
            original = item["replies"][0]
            assert entry.locator(".brief-answer p").text_content() == original["answer"].removesuffix(
                " 의견 ID "+original["reference"])
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            capture_history("error-answer", entry)
            print("WebKit 320" if mobile else "Chromium desktop", "7-agent submission question, draft, cutoff and restore OK")

            # The newest round remains paused. The submission card should
            # offer an explicit older cutoff without resuming that meeting.
            reopen()
            card.locator(":scope > summary").tap()
            cutoffs = card.locator("select.recall-round")
            expect(cutoffs).to_have_value(str(latest))
            expect(cutoffs.locator("option:checked")).to_contain_text("일시정지")
            expect(card.locator(".recall-prediction")).to_have_count(0)
            cutoffs.select_option("4")
            expect(chooser).to_be_visible()
            # The native select can clip the last minutes even when the
            # surrounding panel has no horizontal scroll. Reserve its arrow.
            assert cutoffs.evaluate("""select=>{
                const style=getComputedStyle(select)
                const ctx=document.createElement('canvas').getContext('2d')
                ctx.font=style.fontWeight+' '+style.fontSize+' '+style.fontFamily
                return Array.from(select.options).every(option=>
                    ctx.measureText(option.textContent).width+parseFloat(style.paddingLeft)+32<=select.clientWidth)
            }""")
            # Prior scenarios can advance the market clock. Use the selected
            # stored close, never the current chart time or the test start.
            saved_close = next(r["close_ms"] for r in paused["dialogue"]["rounds"] if r["seq"] == 4)
            selected_at = datetime.fromtimestamp(saved_close/1000, timezone(timedelta(hours=9)))
            option = cutoffs.locator("option:checked")
            expect(option).to_have_text(f"#4 {selected_at:%m/%d %H:%M} 평가 후")
            expect(option).to_have_attribute("aria-label", f"#4 · {selected_at:%Y-%m-%d %H:%M} KST · 평가 후")
            expect(card.locator("[role=status]").filter(has_text="분석 #4")).to_contain_text(
                f"{selected_at:%Y-%m-%d %H:%M:%S} KST")
            source.select_option("archive")
            chooser.select_option("QUANT")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            capture_history("submission-cutoff", cutoffs)
            fill.tap()
            prompt = "당시 보관함 기준 7인 제출 #2에서 QUANT 예측이 맞았어?"
            expect(q("#brief-question")).to_have_value(prompt)
            expect(q("#brief-round")).to_have_value("4")
            expect(q("#brief-agent")).to_have_value("MEMORY")
            assert len(DeskStore(accounts).journal.read(session, account["id"])) == result["version"]
            selected = command("brief", "#brief-send")
            assert selected["version"] == result["version"] + 1
            assert all(selected[k] == paused[k] for k in ("team", "risk", "paper", "audit"))
            item = selected["dialogue"]["items"][-1]
            assert item["round_seq"] == 4 and item["question"] == prompt and not item["reply_seq"]
            expect(answer).to_contain_text("7인 제출 #2 · 평가 #3")
            expect(answer).to_contain_text("QUANT · 판단 보류 · 방향 평가 제외")
            reopen()
            q("#brief-open").tap()
            entry = q(f'#brief-items > details[data-seq="{item["seq"]}"]')
            expect(entry).to_contain_text("기록 #4 · BYBIT")
            original = item["replies"][0]
            expect(entry.locator(".brief-answer p")).to_have_text(
                original["answer"].removesuffix(" 의견 ID "+original["reference"]))
            print("7-agent recall round selection, earlier cutoff, paused latest and restored reply OK", flush=True)

        def research_windows(windows, *, last_unreviewed=False):
            # Real meeting pairs in a separate journal for each scenario.
            step = (clock[0] - NOW) // timedelta(minutes=5)
            then = clock[0] - timedelta(minutes=windows[0][0]*5)
            past = Accounts(folder / "private", base, clock=lambda: then.timestamp())
            account, cookie = past.handle({"action": "create"}, "", None)
            store = DeskStore(past)
            events = []
            for index, (age, count) in enumerate(windows):
                then = clock[0] - timedelta(minutes=age*5)
                bars = completed_bars("BTCUSDT", lambda _: market(step-age), now=then, strict=True)
                snapshot = report(bars[-55:])
                for i in range(count):
                    skip_review = last_unreviewed and index == len(windows)-1 and i == count-1
                    actions = ("research", "finish") if skip_review else ("research", "review", "finish")
                    append_research(events, snapshot, *actions)
                    for e in events[-len(actions):]:
                        store.journal.append(cookie, account["id"], expected=e["seq"]-1, request_id=f'{e["seq"]:032x}',
                                             kind=e["kind"], data=e["data"])
            _, session = accounts.handle(dict(action="login", code=account["code"]), "", None)
            page.context.add_cookies([dict(name=accounts.name, value=session.split(";", 1)[0].split("=", 1)[1],
                                           url=base, httpOnly=True, sameSite="Strict")])
            current = dict(owner=account["id"], version=len(events))
            reopen()
            expect(diagnosis).to_be_empty()
            rows = read_history(current, history_button)
            return current, rows, events, session, account

        def check_queued_windows():
            # The first 24 opinions use a 55-bar witness ten bars later.
            # The witness itself has no future prices until the rolling
            # chart, which separately covers the final two meeting pairs.
            current, rows, events, session, account = research_windows(((280, 12), (270, 1), (188, 1), (187, 1)))
            assert rows["pending"] == rows["total"] == 30
            states = ["WITNESS"]*24 + ["QUEUED"]*6
            journal = DeskStore(accounts).journal
            frozen = journal.read(session, account["id"])
            with patch("agents.analysis_team_store.MAX_EVENTS", len(events)):
                first = inspect_prices(current, states, blocked=True)
                expect(diagnosis.locator("article")).to_have_count(0)
                tail = inspect_prices(current, states, blocked=True, turn=1, page_states=["GAP"]*2 + ["DIRECT"]*4)
                assert [s["seq"] for s in tail] == [40, 41, 43, 44]
                expect(history_items.locator("[data-check=QUEUED]")).to_have_count(6)
                expect(q("#history-gaps, #history-urgent")).to_have_count(0)
                expect(diagnosis.locator("article")).to_have_count(2)
                for seq, selector, title, attr in ((37, "#preview-gaps", "시세 공백", "gap"),
                                                  (40, "#preview-urgent", "직접 시세 만료 임박", "direct")):
                    block = unsaved.locator(selector)
                    expect(block.locator("summary")).to_have_text(f"현재 페이지 · {title} 1구간 · 2건")
                    block.locator("summary").tap()
                    start = events[seq-1]["data"]["close_ms"]
                    group = block.locator(f'article[data-{attr}="{start}"]')
                    expect(group.locator("li")).to_have_text([f"#{seq} · 15인 독립 분석", f"#{seq+1} · 15인 최종 검토"])
                    times = group.locator("time").evaluate_all("xs=>xs.map(t=>Date.parse(t.dateTime))")
                    assert times == [start+n*INTERVAL_MS for n in (0, 7, 1, 7)]
                expect(q("#preview-urgent article")).to_have_attribute("data-remaining", "12")
                assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                assert inspect_prices(current, states, blocked=True, turn=0) == first
                expect(diagnosis.locator("article")).to_have_count(0)
                assert journal.read(session, account["id"]) == frozen
            print("WebKit 320" if mobile else "Chromium desktop",
                  "queued preview: separate missing and expiring windows, queue intact and warnings cleared OK", flush=True)

        def check_final_limits():
            check_final_audit(by_bytes=False)
            if mobile:
                check_final_audit(by_bytes=True)
            check_all_final_audit()

        def check_final_audit(*, by_bytes):
            # One complete research/review pair fills the ordinary journal.
            # Only the explicit emergency stop can open a final audit offer.
            current, rows, events, session, account = research_windows(((188, 1),))
            assert len(events) == 3 and rows["total"] == rows["pending"] == 2
            journal = DeskStore(accounts).journal
            before = len(audits)
            readiness = analysis_audit.readiness

            def reject_offer(count):
                def altered(*args, **kwargs):
                    doc = readiness(*args, **kwargs)
                    doc["prefix"] = dict(final=True, count=count, token="0"*64)
                    return doc

                with patch.object(analysis_audit, "readiness", side_effect=altered):
                    q("#history-check").tap()
                    expect(q("#history-check-status")).to_contain_text("조회 실패")
                    expect(unsaved).to_have_count(0)
                    expect(q("#preview-save")).to_have_count(0)
                    assert len(audits) == before

            # Leave one byte free before storing the two-byte stop payload.
            # The byte case must never reach the usual event limit.
            def journal_bytes(records):
                return sum(analysis_team_store._encode(row["data"])[1] for row in records)

            limit = journal_bytes(events) + 1
            boundary = (patch.object(analysis_team_store, "MAX_TOTAL_BYTES", limit) if by_bytes
                        else patch.object(analysis_team_store, "MAX_EVENTS", len(events)))
            with boundary:
                reject_offer(2)  # The journal has not been stopped yet.
                stopped = command("risk_stop", "#risk-stop")
                assert stopped["risk"]["halted"] and stopped["version"] == 4
                assert "audit_sealed" not in stopped
                assert read_history(stopped, history_button) == rows
                frozen = journal.read(session, account["id"])
                assert frozen[-1]["kind"] == "RISK_STOP"
                if by_bytes:
                    assert len(frozen)+1 < analysis_team_store.MAX_EVENTS and journal_bytes(frozen) == limit+1
                offer = inspect_prices(stopped, ["DIRECT"]*2, blocked=True, prefix_count=2, final=True)
                for phrase in ("SHIELD 긴급 정지는 유지", "모의 주문을 만들지 않습니다", "저장 공간은 별도"):
                    expect(unsaved).to_contain_text(phrase)
                expect(unsaved).not_to_contain_text("앞 2건")
                expect(history_items.locator("[data-check=DIRECT]")).to_have_text(
                    ["마지막 평가 저장 가능 · 현재 차트"]*2)
                reject_offer(1)  # A final offer must cover every pending subject.
                reopen()
                expect(q("#preview-save")).to_have_count(0)
                assert read_history(stopped, history_button) == rows
                assert inspect_prices(stopped, ["DIRECT"]*2, blocked=True, prefix_count=2, final=True) == offer
                assert len(audits) == before and journal.read(session, account["id"]) == frozen
                saved = command("audit", "#preview-save")
                assert len(audits) == before+1 and audits[-1]["prefix"] == offer
                assert saved["version"] == 5 and saved["audit_sealed"] is True
                assert saved["risk"] == stopped["risk"] and saved["paper"] == stopped["paper"]
                assert saved["audit"]["scored"] == 2 and saved["audit"]["pending"] == 0
                updated = journal.read(session, account["id"])
                assert updated[:-1] == frozen and updated[-1]["kind"] == "AUDIT"
                assert updated[-1]["data"]["prefix"] == offer
                expect(q("#audit-guide")).to_contain_text("마지막 평가 저장 완료")
                reopen()
                for phrase in ("마지막 평가 저장 완료", "긴급 정지 유지", "읽기 전용"):
                    expect(q("#audit-guide")).to_contain_text(phrase)
                for selector in ("#risk-resume", "#desk-research", "#audit-run"):
                    expect(q(selector)).to_be_disabled()
                expect(q("#preview-save")).to_have_count(0)
                assert read_history(saved, history_button) == saved["audit"]
                assert len(audits) == before+1 and journal.read(session, account["id"]) == updated
                assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            if by_bytes:
                print("WebKit 320 one-byte stop overflow, both scores sealed and read-only reload OK", flush=True)
                return
            print("WebKit 320" if mobile else "Chromium desktop",
                  "two final assessments, untrusted offers rejected, stop and read-only reload OK", flush=True)

        def check_all_final_audit():
            # Twelve research/review pairs and one meeting closed without a
            # review leave one mature score beyond the ordinary batch.
            current, rows, events, session, account = research_windows(((188, 13),), last_unreviewed=True)
            assert rows["pending"] == rows["total"] == 25 and all(r["status"] == "READY" for r in rows["items"])
            ids = [r["seq"] for r in reversed(rows["items"])]
            states = ["DIRECT"]*24 + ["QUEUED"]
            journal = DeskStore(accounts).journal
            before = len(audits)
            offer_all = q("#preview-all-final")
            confirm, submit = q("#preview-confirm-final"), q("#preview-save")
            with patch.object(analysis_team_store, "MAX_EVENTS", len(events)):
                first = inspect_prices(current, states, blocked=True)
                expect(offer_all).to_have_count(0)
                stopped = command("risk_stop", "#risk-stop")
                assert stopped["version"] == len(events)+1 and stopped["risk"]["halted"]
                assert "audit_sealed" not in stopped
                assert not any(stopped["paper"][k] for k in ("pending", "quantity", "history", "closed", "fees"))
                assert read_history(stopped, history_button) == rows
                frozen = journal.read(session, account["id"])
                assert frozen[-1]["kind"] == "RISK_STOP" and frozen[-1]["data"] == {}
                assert inspect_prices(stopped, states, blocked=True, final=True) == first
                tail = inspect_prices(stopped, states, blocked=True, turn=1, final=True)
                assert [s["seq"] for s in first+tail] == ids
                expect(history_items.locator("[data-check=QUEUED]")).to_have_count(1)
                assert inspect_prices(stopped, states, blocked=True, turn=0, final=True) == first
                expect(offer_all).to_be_enabled()
                assert offer_all.bounding_box()["height"] >= 44
                expect(confirm).to_have_count(0)

                # A server refusal must leave the ordinary pages readable.
                # A malformed success must expose no actionable offer.
                with patch.object(analysis_audit, "readiness", side_effect=ValueError("AUDIT_FINAL_UNAVAILABLE")):
                    offer_all.tap()
                    expect(q("#history-check-status")).to_contain_text("마지막 평가 불가")
                    expect(unsaved.locator("details[data-preview-seq]")).to_have_count(24)
                    expect(submit).to_have_count(0)
                readiness = analysis_audit.readiness

                for damage in ("missing_marker", "wrong_source"):
                    def damaged(*args, **kwargs):
                        doc = readiness(*args, **kwargs)
                        if damage == "missing_marker":
                            del doc["prefix"]["all"]
                        else:
                            doc["items"][-1]["state"] = "WITNESS"
                        return doc

                    with patch.object(analysis_audit, "readiness", side_effect=damaged):
                        with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                                  r.request.post_data_json.get("offer_final")) as reply:
                            offer_all.tap()
                        assert reply.value.ok
                        expect(q("#history-check-status")).to_contain_text("조회 실패")
                        expect(unsaved).to_have_count(0)
                        expect(submit).to_have_count(0)
                    assert inspect_prices(stopped, states, blocked=True, final=True) == first

                offer = inspect_prices(stopped, ["DIRECT"]*25, blocked=True, final=True, all_final=True,
                                       prefix_count=25)
                expect(q("#preview-next, #preview-previous, #preview-all-final")).to_have_count(0)
                expect(history_items.locator("[data-check=DIRECT]")).to_have_count(25)
                expect(unsaved).to_contain_text("SHIELD 긴급 정지는 유지")
                groups = q("#history-preview > details")
                expect(groups.first.locator("details[data-preview-seq]")).to_have_count(24)
                expect(groups.nth(1).locator("details[data-preview-seq]")).to_have_count(1)
                groups.nth(1).locator(":scope > summary").tap()
                open_preview(tail[0], "현재 차트", 15)
                expect(confirm).not_to_be_checked()
                expect(confirm).to_be_enabled()
                confirm.evaluate("node=>node.click()")
                expect(confirm).not_to_be_checked()
                expect(submit).to_be_disabled()
                confirm.tap()
                expect(submit).to_be_enabled()
                confirm.tap()
                expect(submit).to_be_disabled()
                confirm.tap()
                expect(submit).to_be_enabled()
                assert len(audits) == before and journal.read(session, account["id"]) == frozen
                saved = command("audit", "#preview-save")
                assert len(audits) == before+1 and audits[-1]["prefix"] == offer
                assert audits[-1]["expected"] == stopped["version"] and audits[-1]["owner"] == stopped["owner"]
                assert saved["version"] == stopped["version"]+1 and saved["audit_sealed"] is True
                assert saved["risk"] == stopped["risk"] and saved["paper"] == stopped["paper"]
                assert saved["audit"]["scored"] == 25 and saved["audit"]["pending"] == 0
                updated = journal.read(session, account["id"])
                assert updated[:-1] == frozen and updated[-1]["kind"] == "AUDIT"
                receipt = updated[-1]["data"]
                assert receipt["prefix"] == offer and [r["seq"] for r in receipt["records"]] == ids
                reopen()
                for phrase in ("마지막 평가 저장 완료", "긴급 정지 유지", "읽기 전용"):
                    expect(q("#audit-guide")).to_contain_text(phrase)
                for selector in ("#risk-resume", "#desk-research", "#audit-run"):
                    expect(q(selector)).to_be_disabled()
                expect(q("#preview-save, #preview-confirm-final, #preview-all-final")).to_have_count(0)
                restored = read_history(saved, history_button)
                assert restored == saved["audit"] and not restored["used_for_book"]
                for item, score in zip(reversed(restored["items"]), first+tail, strict=True):
                    assert item["audit_seq"] == saved["version"] and item["status"] == "SCORED"
                    assert {k: item[k] for k in score} == score
                with page.expect_download() as export:
                    history_export.tap()
                assert json.loads(export.value.path().read_text(encoding="utf-8")) == restored
                assert len(audits) == before+1 and journal.read(session, account["id"]) == updated
                assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            print("WebKit 320" if mobile else "Chromium desktop",
                  "24 + 1 pages, refusal and tamper, explicit final 25, stop, sealed reload and JSON OK", flush=True)

        def check_windows():
            # The first two windows precede the chart and any later 55-bar witnesses.
            current, rows, events, session, account = research_windows(((280, 1), (279, 1), (200, 1), (188, 1), (187, 12)))
            assert rows["pending"] == rows["total"] == 32
            states = ["GAP"]*4 + ["DIRECT"]*24 + ["QUEUED"]*4
            # Price availability is independent of space for the next verified
            # receipt. Leave the emergency reserve and historical exports intact.
            journal = DeskStore(accounts).journal
            frozen = journal.read(session, account["id"])
            with patch("agents.analysis_team_store.MAX_EVENTS", len(events)):
                scores = inspect_prices(current, states, blocked=True)
                assert len(scores) == 24
                first, review = scores[:2]
                assert first["seq"] == 7 and review["seq"] == 8
                # Skip the publication candle, then price exactly six closed bars.
                chart = app.report()["market"]["bars"]
                assert (first["open"], first["close"]) == (chart[1]["open"], chart[6]["close"])
                assert first["change_pct"] == (first["close"] / first["open"] - 1) * 100
                card = open_preview(first, "현재 차트", 15)
                expect(card.locator("[data-agent=CHART] b")).to_have_text("CHART · 상승 · 적중")
                expect(card.locator("[data-agent=ATLAS] b")).to_have_text("ATLAS · 관망 · 방향 평가 제외")
                capture_history("unsaved", card)
                expect(open_preview(review, "현재 차트", 0)).to_contain_text("담당자 표본에 다시 포함하지 않습니다")
                expect(q("#history-check-status")).to_contain_text("시세 확인 24건 · 미저장")
                expect(q("#history-check-status")).to_contain_text("개인 기록 한도 초과")
                expect(q("#history-check-status")).not_to_contain_text("성과 평가를 누르면")
                expect(q("#audit-guide")).to_contain_text("내보내도 저장 공간은 늘지 않습니다")
                expect(q("#history-urgent summary")).to_have_text("직접 시세 만료 임박 2구간 · 4건")
                expect(q("#history-urgent")).not_to_contain_text("지금 다시 검증하세요")
                expect(history_items.locator("[data-check=DIRECT]")).to_have_count(24)
                expect(history_items.locator("[data-check=DIRECT]").first).to_have_text("저장 불가 · 현재 차트")
                expect(run).to_be_disabled()
                expect(history_export).to_be_enabled()
                expect(q("#risk-stop")).to_be_enabled()
                # The queued subjects require another authenticated read. The
                # original batch remains unchanged, including its QUEUED badges.
                previous, following = unsaved.locator("#preview-previous"), unsaved.locator("#preview-next")
                counter = unsaved.locator("#preview-count")
                expect(counter).to_have_text("1 / 2쪽")
                expect(previous).to_be_disabled()
                expect(following).to_be_enabled()
                tail = inspect_prices(current, states, blocked=True, turn=1)
                assert [s["seq"] for s in tail] == [43, 44, 46, 47]
                expect(counter).to_have_text("2 / 2쪽")
                expect(previous).to_be_enabled()
                expect(following).to_be_disabled()
                expect(history_items.locator("[data-check=QUEUED]")).to_have_count(4)
                open_preview(tail[0], "현재 차트", 15)
                assert inspect_prices(current, states, blocked=True, turn=0) == scores
                expect(counter).to_have_text("1 / 2쪽")
                expect(previous).to_be_disabled()
                expect(following).to_be_enabled()
                assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                print("WebKit 320" if mobile else "Chromium desktop",
                      "unsaved preview 24 + 4, queued IDs and return to first page OK", flush=True)
                # A changed hit contradicts the direction and six-bar return.
                # Drop all old cards on failure, not just the changed row.
                original = analysis_audit.readiness

                def altered(*args, **kwargs):
                    doc = original(*args, **kwargs)
                    vote = next(r for r in doc["preview"][0]["rows"] if r["agent"] == "CHART")
                    vote["hit"] = False
                    return doc

                with patch.object(analysis_audit, "readiness", side_effect=altered):
                    with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                              r.request.post_data_json["action"] == "audit_check") as reply:
                        q("#history-check").tap()
                    assert reply.value.ok
                    expect(q("#history-check-status")).to_contain_text("조회 실패")
                    expect(diagnosis).to_be_empty()
                    expect(history_items.locator("[data-check]")).to_have_count(0)
                    expect(run).to_be_disabled()
                assert inspect_prices(current, states, blocked=True) == scores
                with page.expect_download() as preview:
                    history_export.tap()
                assert json.loads(preview.value.path().read_text(encoding="utf-8")) == rows
                expect(run).to_be_disabled()
            assert journal.read(session, account["id"]) == frozen
            # Rechecking the same prices with available storage clears the block.
            inspect_prices(current, states)
            expect(diagnosis).to_contain_text("전체 대조 기준 · Bybit BTCUSDT · 5분봉 · KST · 대기 목록 제외")
            expect(q("#history-check-status")).to_contain_text("다음 평가 대기 4건")
            expect(run).to_be_enabled()
            expect(q("#audit-guide")).not_to_contain_text("개인 기록 한도 초과")
            print("WebKit 320" if mobile else "Chromium desktop",
                  "24 checked prices, full journal held, export, stop and recheck OK", flush=True)
            print("WebKit 320" if mobile else "Chromium desktop",
                  "24 unsaved previews, 15 votes, review exclusion, tamper reset and unchanged journal OK", flush=True)
            gaps, urgent = q("#history-gaps"), q("#history-urgent")
            expect(gaps.locator("summary")).to_have_text("시세 공백 2구간 · 4건")
            expect(urgent.locator("summary")).to_have_text("직접 평가 우선 2구간 · 4건")
            gaps.locator("summary").tap()
            urgent.locator("summary").tap()
            assert diagnosis.evaluate("node=>getComputedStyle(node).backgroundColor") == "rgba(0, 0, 0, 0)"
            # At 200 bars no direct grace remains. 12 qualifies, 13 does not.
            expect(diagnosis.locator("article")).to_have_count(4)
            for seq, remaining in ((1, None), (4, None), (7, 0), (10, 12)):
                base_ms = events[seq-1]["data"]["close_ms"]
                if remaining is None:
                    group = gaps.locator(f'[data-gap="{base_ms}"]')
                else:
                    group = urgent.locator(f'[data-direct="{base_ms}"][data-remaining="{remaining}"]')
                    expect(group).to_contain_text("200봉 기준 " + ("12봉 남음" if remaining else "마지막 봉"))
                expect(group.locator("li")).to_have_text([f"#{seq} · 15인 독립 분석", f"#{seq+1} · 15인 최종 검토"])
                expect(group).to_contain_text("필요 7봉")
                expect(group).to_contain_text("평가 6봉")
                stamps = [datetime.fromtimestamp((base_ms+n*INTERVAL_MS)/1000, timezone.utc) for n in (0, 7, 1, 7)]
                times = group.locator("time")
                expect(times).to_have_text([(t+timedelta(hours=9)).strftime("%Y-%m-%d %H:%M") for t in stamps])
                assert times.evaluate_all("xs=>xs.map(t=>Date.parse(t.dateTime))") == [int(t.timestamp()*1000) for t in stamps]
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            capture_history("urgent", urgent)
            capture_history("gaps", gaps)
            # Diagnosis always covers the whole validated snapshot, never the
            # visible subset. Losing access must drop even off-page numbers.
            text = diagnosis.inner_text()
            assert account["id"] not in text and "PRIVATE_" not in text
            q("#history-next").tap()
            expect(history_items).to_have_count(2)
            expect(history_items.locator("[data-check=GAP]")).to_have_count(2)
            assert diagnosis.inner_text() == text
            filter_history("kind", "submission")
            expect(history_items).to_have_count(0)
            assert diagnosis.inner_text() == text
            q("#history-close").tap()
            expect(diagnosis).to_be_hidden()
            expect(diagnosis).to_be_empty()
            assert read_history(current, history_button) == rows
            inspect_prices(current, states)
            # The current price diagnosis knows two GAP windows. The archive
            # before analysis #13 knows only that three windows had already
            # ended unscored and that #11 was not due at the time.
            q("#recall-panel > summary").tap()
            q("#recall-round").fill("13")
            q("#recall-read").tap()
            coverage = "당시 전체 · 평가 완료 0건 · 마감 후 미저장 3건 · 마감 대기 1건"
            expect(q("#recall-status")).to_contain_text(coverage)
            expect(q("#recall-status")).to_contain_text("미저장 사유는 당시 기록으로 확인할 수 없습니다")
            expired = q('#recall-items > li[data-state="due"]')
            expect(expired).to_have_count(3)
            expect(expired.first).to_contain_text("회의 #8")
            expect(q('#recall-items > li[data-state="pending"]')).to_contain_text("회의 #11")
            q("#recall-ballots").tap()
            expect(q("#recall-role")).to_be_visible()
            q("#recall-role").select_option("CHART")
            expect(expired.first.locator(".recall-opinion")).to_contain_text("당시 평가 없음 · 마감 후 미저장")
            expect(q("#recall-items")).not_to_contain_text("시세 공백")
            expect(q("#recall-items")).not_to_contain_text("USDT")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            capture_history("recall-due", q("#recall-status"))
            with page.expect_download() as download:
                q("#recall-save").tap()
            text = download.value.path().read_text(encoding="utf-8")
            assert coverage in text and text.count("평가 구간 종료 예정") == 1
            assert text.count("당시 평가 없음 · 마감 후 미저장") == 3
            assert not any(label in text for label in ("평가 #", "시세 공백", account["id"]))
            q("#recall-panel > summary").tap()

            # Set the storage cap one byte below the full receipt. The owner
            # must explicitly accept the first 23 eligible subjects.
            batch = analysis_audit.prepare(frozen, app.report(), int(clock[0].timestamp()*1000))
            assert [r["seq"] for r in batch["records"]] == [r["seq"] for r in scores]

            def size(data):
                return len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

            exact = sum(size(e["data"]) for e in frozen) + size(batch)
            before = len(audits)
            with patch("agents.analysis_team_store.MAX_TOTAL_BYTES", exact-1):
                offer = inspect_prices(current, states, blocked=True, prefix_count=23)
                ids = [s["seq"] for s in scores]
                badges = history_items.locator("[data-check=DIRECT]")
                assert badges.evaluate_all("xs=>xs.map(x=>+x.closest('[data-seq]').dataset.seq)") == ids[::-1]
                expect(badges).to_have_text(["저장 불가 · 현재 차트"] + ["앞 23건 묶음 저장 가능 · 현재 차트"]*23)
                expect(history_items.locator("[data-check=DIRECT][data-blocked]")).to_have_count(1)
                expect(unsaved.locator("details[data-preview-seq] summary small:first-child")).to_have_text(
                    ["앞 23건에 포함"]*23 + ["이번 저장에서 제외"])
                inspect_prices(current, states, blocked=True, turn=1)
                expect(badges).to_have_text(["전체 묶음 저장 불가 · 현재 차트"]*24)
                expect(unsaved).to_contain_text("일부 저장 가능 여부는 첫 쪽에서 확인하세요")
                assert inspect_prices(current, states, blocked=True, turn=0, prefix_count=23) == offer
                expect(badges).to_have_text(["저장 불가 · 현재 차트"] + ["앞 23건 묶음 저장 가능 · 현재 차트"]*23)
                print("WebKit 320" if mobile else "Chromium desktop",
                      "partial save badges match 23 exact IDs and clear on queue navigation OK", flush=True)
                assert journal.read(session, account["id"]) == frozen and len(audits) == before
                saved = command("audit", "#preview-save")
                assert len(audits) == before+1 and audits[-1]["prefix"] == offer
                assert saved["version"] == current["version"]+1
                assert saved["audit_queue"] == dict(scored=23, missing=4, conflicts=0, remaining=5)
                expect(q("#audit-queue")).to_contain_text("이번 평가 23건 저장 · 확정봉 누락 4건 보류 · 다음 평가 5건 대기")
                expect(diagnosis).to_be_empty()
                updated = journal.read(session, account["id"])
                assert updated[:-1] == frozen and updated[-1]["kind"] == "AUDIT"
                assert updated[-1]["data"] == dict(batch, records=batch["records"][:23], prefix=offer)
                reopen()
                restored = read_history(saved, history_button)
                assert restored["scored"] == 23 and restored["pending"] == 9
                scored = [r["seq"] for r in restored["items"] if r["status"] == "SCORED"]
                assert sorted(scored) == [r["seq"] for r in scores[:23]]
                expect(summary_counts.locator("[data-key=ready]")).to_have_text("마감 후 미평가 9건")
                expect(q("#risk-stop")).to_be_enabled()
            print("WebKit 320" if mobile else "Chromium desktop",
                  "one-byte short, explicit 23-score prefix, five queued and four gaps restored OK", flush=True)
            revoke_during_paging("#history-next", lambda: accounts.handle(
                dict(action="logout", account=account["id"]), session, None))
            expect(diagnosis).to_be_empty()
            expect(history_items).to_have_count(0)
            print("WebKit 320" if mobile else "Chromium desktop",
                  "two missing windows, direct 0/12/13, queue, KST, filter, paging and logout OK")

        def check_ungraded():
            # Both the ready and pending submissions have left the 30-event desk.
            # Repeated calls at the second close have identical reports, but different IDs.
            step = (clock[0] - NOW) // timedelta(minutes=5)
            then = clock[0] - timedelta(minutes=35)
            past = Accounts(folder / "private", base, clock=lambda: then.timestamp())
            account, cookie = past.handle({"action": "create"}, "", None)
            store = DeskStore(past)
            events = []
            for age, count in ((7, 1), (0, 16)):
                then = clock[0] - timedelta(minutes=age*5)
                bars = completed_bars("BTCUSDT", lambda _: market(step-age), now=then, strict=True)
                snapshot = report(bars[-55:])
                for _ in range(count):
                    _committee(events, snapshot)
                    for e in events[-2:]:
                        store.journal.append(cookie, account["id"], expected=e["seq"]-1, request_id=f'{e["seq"]:032x}',
                                             kind=e["kind"], data=e["data"])
            _, session = accounts.handle(dict(action="login", code=account["code"]), "", None)
            page.context.add_cookies([dict(name=accounts.name, value=session.split(";", 1)[0].split("=", 1)[1],
                                           url=base, httpOnly=True, sameSite="Strict")])
            current = dict(owner=account["id"], version=len(events))
            with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                      r.request.post_data_json["action"] == "view") as view:
                reopen()
            assert view.value.json()["events"][0]["seq"] == 5
            with patch.object(analysis_audit, "submission_anchors", return_value=[]):
                history_button.tap()
                expect(history_status).to_contain_text("조회 실패")
                expect(history_items).to_have_count(0)
                expect(history_export).to_be_hidden()
            audit = read_history(current, history_button)
            assert audit["total"] == audit["pending"] == 17 and audit["scored"] == 0
            assert [(e["seq"], e["status"]) for e in audit["items"][-2:]] == [(4, "PENDING"), (2, "READY")]
            evidence = analysis_audit.submission_evidence

            def damaged(events, now, seq, *, ungraded):
                doc = evidence(events, now, seq, ungraded=ungraded)
                if seq == 2:
                    doc["discussion"][6]["text"] += " 바뀐 질문"
                else:
                    doc["rows"]["ATLAS"] += " "
                return doc

            for seq, status in ((4, "평가 구간 마감 대기"), (2, "마감 후 평가 미저장")):
                box = q(f'#history-items details[data-seq="{seq}"]')
                box.locator("summary").tap()
                original, report_box = box.locator(".submission-open"), box.locator(".submission-evidence")
                with patch.object(analysis_audit, "submission_evidence", side_effect=damaged):
                    original.tap()
                    expect(original).to_contain_text("다시 조회")
                    expect(box).to_contain_text("조회 실패")
                    expect(report_box).to_be_empty()
                with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                          r.request.post_data_json["action"] == "submission_evidence") as lookup:
                    original.tap()
                reply = lookup.value
                assert reply.ok and reply.headers["cache-control"] == "no-store"
                assert reply.request.post_data_json == dict(action="submission_evidence", owner=current["owner"],
                                                            expected=current["version"], submission_seq=seq, ungraded=True)
                doc = reply.json()["submission_evidence"]
                assert doc["audit_seq"] is None and doc["seq"] == seq
                source = events[seq-1]["data"]
                assert len(doc["rows"]) == 7 and len(doc["discussion"]) == 13
                assert doc["discussion"] == source["discussion"]
                expect(box).to_contain_text("7명 원본 대조 완료 · 조회 당시 " + status)
                expect(report_box).to_contain_text("Bybit BTCUSDT 5분봉")
                select = report_box.locator("select")
                expect(select.locator("option")).to_have_count(8)
                for name in NAMES:
                    row = source["rows"][name]
                    assert json.loads(doc["rows"][name]) == row
                    select.select_option(name)
                    expect(report_box.locator(".desk-heading b")).to_contain_text(name)
                    expect(report_box.locator(".desk-line span")).to_have_text(
                        [row[k] for k in ("evidence", "counter", "risk", "invalid_if")])
                    expect(report_box.locator(".desk-values dt")).to_have_text(sorted(row["metrics"]))
                    expect(report_box.locator(".submission-grade")).to_have_count(0)
                select.select_option("discussion")
                expect(report_box.locator(".desk-speech p")).to_have_text([line["text"] for line in doc["discussion"]])
                assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                box.locator("summary").tap()
                expect(report_box).to_be_empty()
            assert len(store.journal.read(session, account["id"])) == len(events)
            print("WebKit 320" if mobile else "Chromium desktop",
                  "pending and ready submissions: seven reports, full debate and digest checks OK", flush=True)

        def check_submission_prices(committees=None):
            # An isolated owner submitted twice, seven bars apart, without
            # buying or running a 15-person round. The dashboard and local
            # observer now start well after both decision windows.
            then = clock[0] - timedelta(hours=36)
            past = Accounts(folder / "private", base, clock=lambda: then.timestamp())
            store = DeskStore(past)
            account, cookie = past.handle({"action": "create"}, "", None)
            bars = candles(62)
            # The later submission witnesses a decline after the first LONG.
            bars[-1].update(low=bars[56]["open"]-.30, close=bars[56]["open"]-.25)
            shift = int(then.timestamp() // 300) * INTERVAL_MS - bars[55]["timestamp_ms"]
            for bar in bars:
                bar["timestamp_ms"] += shift
            chart = app.report()["market"]["bars"]
            assert len(chart) == 200 and bars[-1]["timestamp_ms"] + 8 * INTERVAL_MS < chart[0]["timestamp_ms"]
            for count, version in ((55, 0), (62, 2)):
                snapshot = report(bars[:count])
                close = snapshot["market"]["close_ms"]
                then = then.fromtimestamp(close / 1000 + 10, then.tzinfo)
                for i, action in enumerate(("convene", "submit"), version):
                    request = dict(action=action, agent="ALL", source="BYBIT", close_ms=close,
                                   owner=account["id"], expected=i, request_id=f"{i+1:032x}")
                    current = store.handle(cookie, request, lambda: snapshot)
            assert current["version"] == 4 and not current["paper"]["history"]
            _, session = accounts.handle(dict(action="login", code=account["code"]), "", None)
            page.context.add_cookies([dict(name=accounts.name, value=session.split(";", 1)[0].split("=", 1)[1],
                                           url=base, httpOnly=True, sameSite="Strict")])
            reopen()
            before = read_history(current, history_button)
            assert [(r["seq"], r["status"]) for r in before["items"]] == [(4, "READY"), (2, "READY")]
            library = q("#history-library")
            premature = []

            def track_download(item):
                premature.append(item)

            page.on("download", track_download)
            assert read_history(current, library) == before
            expect(history_status).to_contain_text("저장할 7인 평가가 없습니다.")
            page.remove_listener("download", track_download)
            assert not premature
            with patch("agents.analysis_team_store.MAX_EVENTS", current["version"]):
                score, = inspect_prices(current, ["SUBMISSION", "GAP"], blocked=True)
                assert score["seq"] == 2 and score["change_pct"] < 0
                card = open_preview(score, "후속 7인 제출 시세", 7)
                expect(card.locator("[data-agent=COMMANDER] b")).to_have_text("COMMANDER · 상승 · 오판")
            assert inspect_prices(current, ["SUBMISSION", "GAP"]) == [
                {"seq": 2, "state": "SUBMISSION"}, {"seq": 4, "state": "GAP"}]
            expect(diagnosis.locator("li")).to_have_text(["#4 · 7인 최종 의견"])
            expect(q("#history-check-status")).to_contain_text("후속 7인 제출 시세 1건")
            expect(history_items.first.locator("[data-check=GAP]")).to_have_count(1)
            expect(history_items.last.locator("[data-check=SUBMISSION]")).to_have_text("평가 가능 · 후속 7인 제출 시세")
            history_items.last.locator("summary").tap()
            expect(history_items.last.locator("[data-check-info=SUBMISSION]")).to_contain_text(
                "후속 7인 제출에 저장된 Bybit 확정봉")
            capture_history("submission-check", history_items.last)
            graded = command("audit", "#audit-run")
            expect(diagnosis).to_be_empty()
            assert graded["version"] == 5 and graded["audit_queue"] == dict(scored=1, missing=1, conflicts=0, remaining=0)
            assert graded["risk"] == current["risk"] and graded["team"] is None
            assert all(not {"audit_quote_id", "audit_bars"}.intersection(e["data"]) for e in graded["events"])
            assert not any(graded["paper"][key] for key in ("history", "pending", "quantity", "closed", "fees"))
            audit = graded["audit"]
            source, target = audit["items"]
            assert score == {key: target[key] for key in ("seq", "open", "close", "change_pct", "rows")}
            assert source == before["items"][0] and audit["pending"] == audit["scored"] == 1
            assert (target["seq"], target["quote_submission_seq"], target["audit_seq"]) == (2, 4, 5)
            assert target["status"] == "SCORED" and target["end_ms"] == source["close_ms"]
            assert (target["open"], target["close"]) == (bars[56]["open"], bars[61]["close"])
            assert not target["bridged"] and not target["indirect"]
            assert not {"witness_seq", "reused_audit_seq", "paper_buy_seq"}.intersection(target)
            expect(items.last).to_have_attribute("data-origin", "quote")
            reopen()
            assert read_history(graded, history_button) == audit
            expect(summary_counts.locator("[data-key=quote]")).to_have_text("후속 7인 제출 1건")
            for key in ("direct", "bridge", "witness", "reused", "paper"):
                expect(summary_counts.locator(f"[data-key={key}]")).to_contain_text(" 0건")
            filter_history("origin", "quote")
            expect(history_items).to_have_count(1)
            expect(history_items.first).to_have_attribute("data-seq", "2")
            history_items.first.locator("summary").tap()
            for text in ("후속 7인 제출 #4", "Bybit 확정봉 7개", "발표 중 1개 제외"):
                expect(history_items.first).to_contain_text(text)
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            capture_history("submission-prices", history_items.first)
            with page.expect_download() as download:
                assert read_history(graded, history_export) == audit
            raw = download.value.path().read_text(encoding="utf-8")
            assert json.loads(raw) == audit
            private = (account["id"], account["code"], "request_id", "meeting_id", "audit_bars",
                       "audit_quote_id", '"bars"', "paper_check")
            assert not any(key in raw for key in private)
            expect(q("#history-origin")).to_have_value("quote")
            with page.expect_download() as download:
                assert read_history(graded, library) == audit
            expect(history_status).to_contain_text("7인 평가 파일 저장 요청 완료")
            assert download.value.suggested_filename == f'space-bar-submissions-v{graded["version"]}.json'
            payload = download.value.path().read_bytes()
            envelope = json.loads(payload)
            assert set(envelope) == {"format", "document", "sha256"}
            assert envelope["format"] == "SPACE_BAR_SUBMISSION_FILE_V1"
            fields = ("seq", "close_ms", "published_ms", "start_ms", "end_ms", "audit_seq", "recorded_ms", "open", "close")
            item = {key: target[key] for key in fields}
            item["rows"] = [{key: row[key] for key in ("agent", "status", "direction")} for row in target["rows"]]
            assert envelope["document"] == dict(source="BYBIT", symbol="BTCUSDT", version=graded["version"],
                                                 asof_ms=int(clock[0].timestamp()*1000), items=[item])
            assert not any(key.encode() in payload for key in private)
            expect(q("#history-origin")).to_have_value("quote")
            q("#outcome-review").tap()
            cards = q("#outcome-items > details[data-state=NO_ORDER]")
            expect(cards).to_have_count(2)
            expect(cards.last).to_contain_text("후속 7인 제출 #4")
            expect(cards.first).not_to_contain_text("후속 7인 제출 #4")
            with page.expect_download() as download:
                q("#outcome-export").tap()
            text = download.value.path().read_text(encoding="utf-8")
            assert text.count("후속 7인 제출 #4") == 1 and not any(key in text for key in private)
            assert [e["kind"] for e in DeskStore(accounts).journal.read(session, account["id"])] == [
                "CONVENE", "SUBMIT", "CONVENE", "SUBMIT", "AUDIT"]

            # Isolate the client-side checks on the recent projection itself.
            # #3 is a convene, and a six-bar separation lacks the last close.
            original = analysis_audit.summary

            def damaged(events, now):
                value = original(events, now)
                later, earlier = value["items"]
                if wrong_link:
                    earlier["quote_submission_seq"] = 3
                else:
                    for key in ("close_ms", "published_ms", "start_ms", "end_ms"):
                        later[key] -= INTERVAL_MS
                return value

            for wrong_link in (True, False):
                q("#desk-close").tap()
                with patch.object(analysis_audit, "summary", side_effect=damaged):
                    opener.tap()
                    team.tap()
                    expect(q("#audit-status")).to_have_text("기록 검증 실패")
                    expect(history_button).to_be_disabled()
                    expect(q("#audit-export")).to_be_disabled()
                    expect(items).to_have_count(0)
                    expect(q("#risk-stop")).to_be_enabled()
            submission_reader(browser, mobile, base, payload, target, committees, capture)
            print("WebKit 320" if mobile else "Chromium desktop",
                  "scored submission library, isolated reader, millisecond cutoff and tamper OK", flush=True)
            print("WebKit 320" if mobile else "Chromium desktop",
                  "later submission prices, source isolation, JSON/TXT and damaged references blocked OK", flush=True)

        def check_paper_prices():
            # Another temporary owner saved a simulated buy and the following
            # seven bars two days ago. Neither the chart nor the public observer
            # covers this window. Log in afresh after the original session ends.
            then = clock[0] - timedelta(days=2)
            past = Accounts(folder / "private", base, clock=lambda: then.timestamp())
            store = DeskStore(past)
            account, cookie = past.handle({"action": "create"}, "", None)
            bars = candles(62)
            shift = int(then.timestamp() // 300) * INTERVAL_MS - bars[55]["timestamp_ms"]
            for bar in bars:
                bar["timestamp_ms"] += shift
            assert bars[-1]["timestamp_ms"] < app.report()["market"]["bars"][0]["timestamp_ms"]
            market_data = report(bars[:55])
            for version, action in enumerate(("convene", "submit", "paper_buy", "paper_sync")):
                request = dict(action=action, owner=account["id"], expected=version, request_id=f"{version+1:032x}")
                if action in ("convene", "submit"):
                    request.update(agent="ALL", source="BYBIT", close_ms=market_data["market"]["close_ms"])
                elif action == "paper_buy":
                    request.update(mode="MARKET", submission=2)
                else:
                    then += timedelta(minutes=35)
                    market_data = report(bars)
                current = store.handle(cookie, request, lambda: market_data)
            assert current["version"] == 4 and current["paper"]["quantity"] > 0
            _, session = accounts.handle(dict(action="login", code=account["code"]), "", None)
            page.context.add_cookies([dict(name=accounts.name, value=session.split(";", 1)[0].split("=", 1)[1],
                                           url=base, httpOnly=True, sameSite="Strict")])
            reopen()
            pending, = read_history(current, history_button)["items"]
            assert pending["seq"] == 2 and pending["status"] == "READY"
            inspect_prices(current, ["PAPER"])
            expect(history_items.locator("[data-check=PAPER]")).to_have_text("평가 가능 · 개인 모의 원장 시세")
            history_items.first.locator("summary").tap()
            expect(history_items.first).to_contain_text("체결 손익은 사용하지 않습니다")
            graded = command("audit", "#audit-run")
            assert graded["version"] == 5 and graded["paper"] == current["paper"]
            record, = graded["audit"]["items"]
            assert record["kind"] == "SUBMIT" and record["seq"] == 2 and record["status"] == "SCORED"
            assert (record["paper_buy_seq"], record["paper_sync_seq"], record["audit_seq"]) == (3, 4, 5)
            assert record["open"] == bars[56]["open"] and record["close"] == bars[61]["close"]
            assert not record["bridged"] and not record["indirect"]
            expect(items.first).to_have_attribute("data-origin", "paper")
            assert read_history(graded, history_button) == graded["audit"]
            expect(summary_counts.locator("[data-key=paper]")).to_contain_text("개인 모의 원장 1건")
            filter_history("origin", "direct")
            expect(history_items).to_have_count(0)
            filter_history("origin", "paper")
            expect(history_items).to_have_count(1)
            history_items.first.locator("summary").tap()
            for text in ("개인 모의 원장 · 매수 #3 · 동기화 #4", "Bybit 확정봉 7개", "발표 중 1개 제외", "모의 체결 손익과 별개"):
                expect(history_items.first).to_contain_text(text)
            expect(history_items.first).not_to_contain_text("직접 확인")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            capture_history("paper-prices", history_items.first)
            with page.expect_download() as download:
                assert read_history(graded, history_export) == graded["audit"]
            assert json.loads(download.value.path().read_bytes()) == graded["audit"]

            # Mutate the recent projection itself, without relying on a
            # full-vs-recent comparison to catch forged source references.
            original = analysis_audit.summary
            def invalid_prices(events, now):
                data = original(events, now)
                data["items"][0].update(damage)
                return data
            for damage in ({"paper_sync_seq": 3}, {"bridged": 1}, {"witness_seq": 4}):
                q("#desk-close").tap()
                with patch.object(analysis_audit, "summary", side_effect=invalid_prices):
                    opener.tap()
                    team.tap()
                    expect(q("#audit-status")).to_have_text("기록 검증 실패")
                    expect(history_button).to_be_disabled()
                    expect(q("#audit-export")).to_be_disabled()
                    expect(items).to_have_count(0)
                    expect(q("#risk-stop")).to_be_enabled()
            print("WebKit 320" if mobile else "Chromium desktop",
                  "personal paper quotes only, skipped publication bar, filter, JSON and corrupted sources blocked OK")

        try:
            page.on("request", monitor)
            page.goto(base + "/dashboard")
            if ungraded_only:
                check_ungraded()
                assert not errors, errors
                return
            if all_final_only:
                check_all_final_audit()
                assert not errors, errors
                return
            if final_only:
                check_final_limits()
                assert not errors, errors
                return
            if submission_only:
                check_submission_prices()
                assert not errors, errors
                return
            opener.tap()
            team.tap()
            expect(panel).to_be_hidden()
            expect(archive_read).to_be_hidden()
            expect(history_button).to_be_hidden()
            q("#desk-login").tap()
            page.get_by_text("체험 계정 생성", exact=True).tap()
            q("#account-body code").wait_for()
            q("#close-account").tap()
            opener.tap()
            opened = command("convene")
            team.tap()
            q("#team-audit > summary").tap()
            assert not read_history(opened, history_button)["items"]
            expect(history_status).to_contain_text("감사 기록이 없습니다")
            expect(q("#history-calls > summary")).to_contain_text("7인 소집 1건 · 제출 0건 · 미제출 1건")
            q("#history-calls > summary").tap()
            expect(q("#history-calls div")).to_contain_text("미제출 · 진행 중")
            expect(q("#history-calls div")).to_contain_text("평가와 모의 주문 대상에서 제외")
            expect(q("#history-calls button")).to_have_count(0)
            expect(history_export).to_be_hidden()
            q("#desk-tabs [value=meeting]").tap()
            expect(q("#history-calls")).to_be_empty()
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
            items.first.locator("summary").tap()
            advance(8)
            # A dashboard refresh can mature a window with no new journal
            # version. The reader's expanded detail must stay open.
            page.evaluate("document.getElementById('refresh').click()")
            expect(q("#audit-items > details[data-status=READY]")).to_have_count(4)
            expect(items.first).to_have_js_property("open", True)
            expect(run).to_be_enabled()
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
            # Change only a copy, at a timestamp shared by the three long
            # research inputs but outside the V26 submission's 55 bars.
            amended = deepcopy(app.report())
            amended["market"]["bars"][80]["volume"] += 1
            queue = q("#audit-queue")
            with patch.object(app, "report", return_value=amended):
                partial = command("audit", "#audit-run")
                counts = dict(scored=1, missing=0, conflicts=3, remaining=0)
                assert partial["audit_queue"] == counts
                assert partial["audit"]["items"][-1]["kind"] == "SUBMIT"
                assert partial["audit"]["items"][-1]["status"] == "SCORED"
                expect(queue).to_contain_text("이번 평가 1건 저장")
                expect(queue).to_contain_text("시세 불일치 3건 보류")
                expect(queue).to_contain_text("Bybit 확정봉")
                expect(q("#risk-stop")).to_be_enabled()
                capture_history("conflict-partial", q("#audit-status"))
                with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                          r.request.post_data_json["action"] == "audit") as reply:
                    run.tap()
                assert reply.value.status == 400 and reply.value.json() == dict(
                    reason="AUDIT_CONFLICT", audit_queue=dict(counts, scored=0))
                expect(queue).to_contain_text("이번 평가 0건 저장")
                expect(queue).to_contain_text("시세 불일치 3건 보류")
                expect(q("#desk-notice")).to_contain_text("시세 불일치")
                expect(q("#risk-stop")).to_be_enabled()
                assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                capture_history("conflict-held", q("#audit-status"))
                read_history(partial, history_button)
                inspect_prices(partial, ["CONFLICT"]*3)
                expect(diagnosis).to_be_empty()
                expect(q("#history-check-status")).to_contain_text("시세 대조 실패 3건")
                expect(history_items.locator("[data-check=CONFLICT]")).to_have_count(3)
                capture_history("check-held", q("#history-check"))
            inspect_prices(partial, ["DIRECT"]*3)
            expect(history_items.locator("[data-check=DIRECT]")).to_have_count(3)
            expect(q("#history-items")).not_to_contain_text("평가 가능 여부 확인 필요")
            capture_history("check-ready", q("#history-check"))
            original_check = analysis_audit.readiness

            def wrong_check(*args, **kwargs):
                doc = original_check(*args, **kwargs)
                if invalid_state == "WRONG_BLOCK":
                    doc["save_blocked"] = "INSUFFICIENT"
                else:
                    doc["items"][0]["state"] = invalid_state
                return doc

            for invalid_state in ("QUEUED", "PAPER", "WRONG_BLOCK"):
                with patch.object(analysis_audit, "readiness", side_effect=wrong_check):
                    q("#history-check").tap()
                    expect(q("#history-check-status")).to_contain_text("조회 실패")
                    expect(history_items.locator("[data-check]")).to_have_count(0)
                    expect(history_items).to_have_count(4)
                    expect(q("#risk-stop")).to_be_enabled()
            reopen()
            expect(queue).to_be_empty()
            expect(q("#audit-items > details[data-status=READY]")).to_have_count(3)
            read_history(partial, history_button)
            expect(summary_counts.locator("[data-key=ready]")).to_contain_text("마감 후 미평가 3건")
            filter_history("state", "ready")
            expect(history_items).to_have_count(3)
            data = command("audit", "#audit-run")
            audit = data["audit"]
            assert "audit_queue" not in data
            expect(queue).to_be_empty()
            capture_history("conflict-recovered", q("#audit-status"))
            assert audit["items"][-1] == partial["audit"]["items"][-1]
            assert len(audits) == 4 and all(set(r) == {"action", "owner", "expected", "request_id"} for r in audits)
            assert audits[0]["expected"] == audits[1]["expected"] == revised["version"]
            assert audits[2]["expected"] == audits[3]["expected"] == partial["version"] == revised["version"]+1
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
            assert len(audits) == 4

            # An earlier scored review cannot stand in for the unreviewed revision.
            finished_revision = command("finish", "#team-finish")
            reopen()
            save.tap()
            expect(archive_status).to_contain_text("저장할 종료 회의가 없습니다")
            expect(q("#archive-result")).to_be_hidden()
            q("#archive-omissions summary").tap()
            omitted = q("#archive-excluded > li")
            expect(omitted).to_have_count(1)
            expect(omitted).to_have_attribute("data-state", "UNREVIEWED")
            expect(omitted).to_contain_text(f"마지막 재분석 #{revised['team']['seq']}")
            expect(omitted).to_contain_text(f"종료 #{finished_revision['version']}")
            expect(omitted).to_contain_text(f"분석 평가 #{data['version']}")
            expect(omitted).not_to_contain_text("검토 평가 #")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            # Refuse a publication that would make the recovered chart
            # conflict permanent. A rejection refreshes only the snapshot.
            with patch.object(app, "report", return_value=amended):
                with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                          r.request.post_data_json["action"] == "research") as reply:
                    q("#desk-research").tap()
                assert reply.value.status == 400 and reply.value.json() == dict(reason="DESK_PRICE_CONFLICT")
                expect(q("#desk-notice")).to_contain_text("원래 시세가 복구되면")
                expect(q("#risk-stop")).to_be_enabled()
                expect(queue).to_be_empty()
            q("#team-purpose").select_option("ASSET")
            new_round = command("research")
            item, = new_round["team"]["agenda"]
            assert item["purpose"] == "ASSET" and item["agent"] == "CHART"
            assert item["reference"] == next(r["opinion_id"] for r in new_round["team"]["opinions"]
                                              if r["agent"] == "CHART")
            assert new_round["version"] == finished_revision["version"] + 1
            command("review")
            finished = command("finish", "#team-finish")
            reopen()
            export_summary(finished, assessed=False)
            advance(16)
            reopen()
            due, = read_archive(finished)["items"]
            assert due["seq"] == finished["version"]-1 and due["assessment"] is None
            expect(archive_rows.first).to_have_attribute("data-state", "due")
            expect(archive_rows.first).to_contain_text("평가 확인 필요")
            expect(q("#archive-summary")).to_contain_text("시세와 저장 한도를 함께 검사합니다")
            final = command("audit", "#audit-run")
            expect(archive_rows).to_have_count(0)
            reopen()
            export_summary(final, assessed=True)
            downloads = []
            page.on("download", lambda item: downloads.append(item))
            original = analysis_committee_archive.archive_with_coverage

            # A genuine earlier analysis is still the wrong source for this
            # grade. The newest review and audit receipt themselves are intact.
            def wrong_origin(events, stamp):
                result, coverage = original(events, stamp)
                row, = result["items"]
                grade = next(e for e in final["audit"]["items"] if e["seq"] == row["seq"])
                assert grade["status"] == "SCORED" and grade["prior_seq"] == row["initial_seq"]
                row["initial_seq"] = revised["team"]["seq"]
                assert row["initial_seq"] < grade["prior_seq"]
                return result, coverage

            with patch.object(analysis_committee_archive, "archive_with_coverage", side_effect=wrong_origin) as changed:
                for button, failure in ((archive_read, "조회 실패"), (save, "저장 실패")):
                    read_archive(final, button)
                    expect(archive_status).to_contain_text(failure)
                    expect(archive_rows).to_have_count(0)
                    expect(filtered_save).to_be_hidden()
                    expect(q("#risk-stop")).to_be_enabled()
                assert changed.call_count == 2 and not downloads

            def mismatched_coverage(events, stamp):
                result, coverage = original(events, stamp)
                omitted = coverage[-1]
                assert omitted["state"] == "UNREVIEWED" and omitted["round_audit_seq"]
                omitted["round_audit_seq"] = coverage[0]["review_audit_seq"]
                return result, coverage

            with patch.object(analysis_committee_archive, "archive_with_coverage", side_effect=mismatched_coverage):
                read_archive(final)
                expect(archive_status).to_contain_text("조회 실패")
                expect(q("#archive-excluded")).to_be_empty()
                expect(q("#archive-omissions")).to_be_hidden()
                expect(q("#risk-stop")).to_be_enabled()
            print("Committee coverage, unreviewed revisions, independent grade and substituted receipt checks OK")

            def damaged_archive(events, stamp):
                result, coverage = original(events, stamp)
                result["items"][0]["assessment"]["end_ms"] += 1
                return result, coverage

            with patch.object(analysis_committee_archive, "archive_with_coverage", side_effect=damaged_archive):
                save.tap()
                expect(archive_status).to_contain_text("저장 실패")
                expect(q("#risk-stop")).to_be_enabled()

            def damaged_purpose(events, stamp):
                result, coverage = original(events, stamp)
                result["items"][0]["purposes"] = ["UNKNOWN"]
                return result, coverage

            with patch.object(analysis_committee_archive, "archive_with_coverage", side_effect=damaged_purpose) as broken:
                expect(save).to_be_enabled()
                with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                          r.request.post_data_json["action"] == "archive"):
                    save.tap()
                expect(archive_status).to_contain_text("저장 실패")
                broken.assert_called_once()
            with patch.object(analysis_committee_archive, "archive_with_coverage", side_effect=OverflowError("TEAM_VERSION_CONFLICT")):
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
                expect(archive_read).to_be_disabled()
                expect(history_button).to_be_disabled()
                expect(q("#risk-stop")).to_be_enabled()
                expect(items).to_have_count(0)
                q("#desk-close").tap()
            current = check_history(final)
            with page.expect_download() as committees:
                q("#library-save").tap()
            committee_bytes = committees.value.path().read_bytes()
            check_recall(current, revised["team"]["seq"], finished["version"]-1, final["version"])
            check_windows()
            check_queued_windows()
            check_paper_prices()
            check_submission_prices(committee_bytes)
            check_submission_questions()
            check_final_limits()
            check_ungraded()
            assert not page.evaluate("window.injected") and not errors, errors
            print("WebKit 320" if mobile else "Chromium desktop", "audit readiness, filters, quote reuse and isolation OK")
            print("WebKit 320" if mobile else "Chromium desktop",
                  "audit, revisions, overlap, stale, conflict isolation and recovery, committee TXT, 36 records, paging, full JSON, tamper and offline OK")
        finally:
            page.close()
            server.shutdown()


if __name__ == "__main__":
    capture = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if capture:
        capture.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw, patch("agents.analysis_app.fetch_public", side_effect=AssertionError):
        for engine, path, mobile in ((pw.chromium, "CHROMIUM_PATH", False), (pw.webkit, "WEBKIT_PATH", True)):
            browser = engine.launch(executable_path=os.environ.get(path))
            try:
                with TemporaryDirectory() as folder:
                    exercise(browser, mobile, Path(folder), capture,
                             ungraded_only=os.environ.get("AUDIT_UNGRADED_ONLY") == "1",
                             all_final_only=os.environ.get("AUDIT_ALL_FINAL_ONLY") == "1")
            finally:
                browser.close()
