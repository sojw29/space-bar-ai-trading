"""Write-free reading of a real download from a disposable, local trial."""
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from agents import analysis_committee_archive as committees, analysis_team_session as session
from agents.analysis_accounts import Accounts, ACCOUNT_TTL, SESSION_TTL
from agents.analysis_app import Research, WorkspaceServer, handler
from agents.analysis_desk_store import DeskStore
from agents.analysis_team_roles import ROLES
from agents.paper_room_advisors import TRAIN_BARS
from test_paper_room import candles
from test_paper_room_advisors import history
from test_paper_room_observer import NOW
from test_paper_room_review_memory import _local
from test_paper_room_team_controls import report


KST = timezone(timedelta(hours=9))
START = NOW.replace(hour=14, minute=50)  # 23:50:10 KST. The assessment lands the following day.


def market_bars(start):
    bars = candles(74)
    for i, row in enumerate(bars):
        row["timestamp_ms"] = int(start.timestamp()-10)*1000 + (i-65)*300000
    return bars


def seed(accounts, owner, cookie, clock):
    """Use the actual desk, audit and session checks. Only worker spawning is replaced."""
    store = DeskStore(accounts)
    bars = market_bars(START)
    with patch.object(session, "first_round", _local):
        for seq, (n, action) in enumerate(((65, "research"), (65, "consult"), (65, "review"), (65, "finish"),
                                           (72, "audit"), (72, "research"), (72, "review"),
                                           (74, "revise"), (74, "review"), (74, "finish")), 1):
            snapshot = report(bars[:n])
            clock[0] = datetime.fromisoformat(snapshot["asof"])
            body = dict(owner=owner, request_id=f"{seq:032x}", action=action, expected=seq-1)
            if action != "audit":
                body.update(source="BYBIT", agent="ALL", close_ms=snapshot["market"]["close_ms"])
            if seq == 1:
                body["purpose"] = "ASSET"
            if action == "consult":
                body.update(agent="CHART", question="PRIVATE_QUESTION")
            view = store.handle(cookie, body, lambda: snapshot)
            assert view["version"] == seq and not view["orders_enabled"]
    events = store.journal.read(cookie, owner)
    expected = committees.library(events, int(clock[0].timestamp()*1000))
    recent, original = expected["archive"]["items"]
    assert recent["seq"] == 9 and recent["assessment"] is None
    assert recent["initial_seq"] == 8 and events[7]["kind"] == "REVISE"
    assert original["seq"] == 3 and original["assessment"]["audit_seq"] == 5
    assert original["purposes"] == ["ASSET"] and "PRIVATE_QUESTION" in json.dumps(events)
    return store, events, expected


def assert_private(raw, secrets):
    # Check exact fields as well as the absence of sensitive values in this particular download.
    for value in (*secrets, "PRIVATE_QUESTION", "request_id", "meeting_id", "snapshot_id", "opinion_id",
                  "owner", "session", "question", "answer", "memory", "position", "ledger", "bars"):
        assert value.encode() not in raw


def verify_schema(doc):
    assert set(doc) == {"format", "symbol", "source", "interval_ms", "paper_only", "orders_enabled",
                        "used_for_book", "archive", "details"}
    assert doc["format"] == "SPACE_BAR_LIBRARY_V1" and doc["symbol"] == "BTCUSDT"
    assert doc["source"] == "BYBIT" and doc["interval_ms"] == 300000 and doc["paper_only"] is True
    assert doc["orders_enabled"] is doc["used_for_book"] is False
    archive = doc["archive"]
    assert set(archive) == {"format", "asof_ms", "total", "items"} and archive["total"] == 2
    for record, details in zip(archive["items"], doc["details"], strict=True):
        assert set(record) - {"purposes"} == {"seq", "initial_seq", "finish_seq", "created_ms", "finished_ms",
                                              "close_ms", "regime", "decision", "shield_veto", "assessment"}
        assert set(details) == {"seq", "opening", "closing", "opinions"} and details["seq"] == record["seq"]
        assert [r["agent"] for r in details["opinions"]] == list(ROLES)
        assert all(set(r) == {"agent", "status", "direction"} for r in details["opinions"])
        audit = record["assessment"]
        if audit is None:
            assert details["opening"] is details["closing"] is None
        else:
            assert set(audit) == {"audit_seq", "recorded_ms", "start_ms", "end_ms", "change_pct"}
            assert abs((details["closing"]/details["opening"]-1)*100-audit["change_pct"]) < 1e-10


def expire(accounts, clock, post, body, code):
    """Use the original lifetime even after real session rotation, then sweep the temporary store."""
    clock[0] = START + timedelta(seconds=SESSION_TTL)
    assert post(body).status == 403
    clock[0] = START + timedelta(seconds=ACCOUNT_TTL-1)
    login = dict(action="login", code=code)
    assert post(login, "sandbox").ok
    assert post(body).ok
    clock[0] += timedelta(seconds=1)
    assert post(body).status == 403
    with accounts._writer():
        pass
    with closing(sqlite3.connect(accounts.path.as_uri()+"?mode=ro", uri=True)) as db:
        for table in ("accounts", "team_events", "team_heads"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
    assert post(login, "sandbox").status == 403
    assert post(body).status == 403


def envelope(raw, doc):
    # Hash the exact JS-encoded document. Serializing with Python instead
    # would silently change e.g. integral floats or exponent spellings.
    obj = json.loads(raw)
    assert set(obj) == {"format", "sha256", "document"} and obj["document"] == doc
    prefix = b'{"format":"SPACE_BAR_LIBRARY_FILE_V1","sha256":"' + obj["sha256"].encode() + b'","document":'
    assert raw.startswith(prefix) and raw.endswith(b"}}") and len(raw) <= 2*1024*1024
    source = raw[len(prefix):-1]
    assert sha256(source).hexdigest() == obj["sha256"]
    return source


def open_audit(page):
    q = page.locator
    q("#ballots [data-inspect=COMMANDER]").tap()
    q("#desk-tabs [value=team]").tap()
    q("#team-audit > summary").tap()


def leave_desk(page):
    # Stop authenticated watch polling before switching origins or owners.
    # A pending WebKit fetch can otherwise be aborted by navigation and
    # reported as an access-control error on the next document.
    dialog = page.locator("#research-desk")
    if dialog.is_visible():
        page.locator("#desk-close").tap()
        expect(dialog).to_be_hidden()


def reference(page, base, owner, version, seq, folder, secrets, *, stale=False):
    """The authenticated re-read must reproduce the selected round before downloading."""
    q = page.locator
    field, status, button = q("#recall-round"), q("#recall-status"), q("#recall-reference")
    if not q("#recall-panel").evaluate("el=>el.open"):
        q("#recall-panel > summary").tap()

    def read(control, code=200):
        with page.expect_response(lambda r: r.url == base+"/api/desk" and
                                  r.request.post_data_json["action"] == "recall") as reply:
            control.tap()
        res = reply.value
        assert res.request.post_data_json == dict(action="recall", owner=owner, expected=version, round_seq=seq)
        assert res.status == code and res.headers["cache-control"] == "no-store"
        if code == 200:
            return res.json()["recall"]

    field.fill(str(seq))
    doc = read(q("#recall-read"))
    expect(button).to_be_enabled()
    with page.expect_download() as saving:
        assert read(button) == doc
    expect(status).to_contain_text("분석 기준 파일 저장 요청 완료")
    assert saving.value.suggested_filename == "space-bar-reference.json"
    path = folder / f"ref-{version}-{seq}.json"
    saving.value.save_as(path)
    raw = path.read_bytes()
    assert_private(raw, secrets)
    key = dict(source="BYBIT", symbol="BTCUSDT", interval_ms=300000, cutoff_ms=doc["cutoff_ms"],
               regime=doc["regime"])
    assert doc["round_seq"] == seq and key["cutoff_ms"] == doc["archive"]["asof_ms"]+1
    digest = sha256(json.dumps(key, separators=(",", ":")).encode()).hexdigest()
    expected = dict(format="SPACE_BAR_REFERENCE_FILE_V1", sha256=digest, document=key)
    assert len(raw) <= 512 and raw == json.dumps(expected, separators=(",", ":")).encode()
    if stale:
        with patch.object(committees, "recall", return_value=dict(doc, regime="DOWN")):
            assert read(button) != doc
            expect(status).to_contain_text("저장 실패")
        assert read(q("#recall-read")) == doc
        with patch.object(committees, "recall", side_effect=OverflowError("TEAM_VERSION_CONFLICT")):
            read(button, 409)
            expect(status).to_contain_text("저장 중단")
    return path


def download(page, base, owner, events, expected, folder, secrets):
    q = page.locator
    save, note = q("#library-save"), q("#archive-status")
    request = dict(action="library", owner=owner, expected=len(events))
    downloads = []
    page.on("download", lambda item: downloads.append(item.suggested_filename))

    def load():
        leave_desk(page)
        page.reload()
        open_audit(page)
        expect(save).to_be_enabled()
        assert q("#desk-body").evaluate("el => el.scrollWidth<=el.clientWidth")

    def click():
        with page.expect_response(lambda r: r.url == base+"/api/desk" and
                                  r.request.post_data_json["action"] == "library") as reply:
            save.tap()
        result = reply.value
        assert result.request.post_data_json == request
        assert result.headers["cache-control"] == "no-store" and "set-cookie" not in result.headers
        return result

    load()
    expect(q("#library-open")).to_have_attribute("href", "/reader")
    expect(q("#library-open")).to_have_attribute("target", "_blank")
    with page.expect_download() as reader:
        q("#library-download").tap()
    html = folder / "space-bar-reader.html"
    assert reader.value.suggested_filename == html.name
    reader.value.save_as(html)
    assert html.read_bytes() == page.request.get(base+"/reader").body()
    for value in secrets:
        assert value.encode() not in html.read_bytes()

    saved = folder / f"space-bar-library-v{len(events)}.json"
    with page.expect_download() as recording:
        result = click()
    assert result.ok and recording.value.suggested_filename == saved.name
    assert result.json() == dict(library=expected, owner=owner, version=len(events),
                                orders_enabled=False, paper_only=True)
    expect(note).to_contain_text("저장 요청 완료")
    recording.value.save_as(saved)
    raw = saved.read_bytes()
    source = envelope(raw, expected)
    verify_schema(expected)
    assert_private(raw, secrets)
    assert raw.decode() == page.evaluate("doc => JSON.stringify(JSON.parse(doc))", raw.decode())
    load()
    expect(note).to_be_empty()

    # The response shape can be damaged even though the HTTP request succeeded.
    invalid = deepcopy(expected)
    invalid["details"][0]["opinions"][1]["agent"] = "ATLAS"
    with patch.object(committees, "library", return_value=invalid):
        assert click().ok
        expect(note).to_contain_text("저장 실패")
    # REVIEW #3 has no per-person grades. Verify against the scored
    # RESEARCH #1 instead of accepting a plausible but altered direction.
    invalid = deepcopy(expected)
    chart = next(r for r in invalid["details"][1]["opinions"] if r["agent"] == "CHART")
    assert chart["status"] == "OBSERVED"
    chart["direction"] = "LONG" if chart["direction"] == "WAIT" else "WAIT"
    with patch.object(committees, "library", return_value=invalid):
        assert click().ok
        expect(note).to_contain_text("저장 실패")
    with patch.object(committees, "library", side_effect=OverflowError("TEAM_VERSION_CONFLICT")):
        assert click().status == 409
        expect(note).to_contain_text("저장 중단")
    assert downloads == [html.name, saved.name]
    # Three real cutoffs. #6 precedes the recording of the grade by ten seconds.
    load()
    refs = {seq: reference(page, base, owner, len(events), seq, folder, secrets, stale=seq == 8)
            for seq in (1, 6, 8)}
    assert downloads[2:] == ["space-bar-reference.json"]*3
    return html, saved, source, refs


def public_reader(page, base, html, saved, refs):
    """The standalone reader still works after the trial and its journal have been deleted."""
    entry = base+"/reader"
    attempted = []

    def allowed(route):
        if route.request.url == entry and route.request.method == "GET":
            return route.continue_()
        attempted.append(route.request.method)
        route.abort()

    page.route("**/*", allowed)
    response = page.goto(entry)
    assert response.ok and response.body() == html.read_bytes()
    assert response.headers["cache-control"] == "no-store" and "set-cookie" not in response.headers
    policy = response.headers["content-security-policy"]
    for value in ("default-src 'none'", "form-action 'none'", "connect-src 'none'", "script-src 'sha256-"):
        assert value in policy
    page.locator("#reader-file").set_input_files(saved)
    expect(page.locator("#reader-status")).to_contain_text("파일을 열었습니다")
    page.locator("#reader-number").fill("3")
    rows = page.locator("#reader-items > li")
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("평가 #5")
    page.locator("#reader-reference").set_input_files(refs["later"])
    expect(page.locator("#reader-memory-items > li")).to_have_count(2)
    page.locator("#reader-back").tap()
    expect(page.locator("#reader-number")).to_have_value("3")
    expect(rows).to_have_count(1)
    page.locator("#reader-clear").tap()
    expect(rows).to_have_count(0)
    assert not attempted


def online(browser, options, folder):
    clock = [START]
    app = Research(history(TRAIN_BARS), clock=lambda: clock[0])
    with WorkspaceServer(("127.0.0.1", 0), handler(app)) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        accounts = Accounts(folder / "private", base, clock=lambda: clock[0].timestamp())
        server.RequestHandlerClass = handler(app, accounts)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        page = browser.new_page(**options)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base+"/") else r.abort())

        def post(body, service="desk"):
            return page.request.post(base+"/api/"+service, headers={"Origin": base}, data=body)

        try:
            page.goto(base+"/dashboard")
            expect(page.locator("#library-public")).to_have_attribute("href", "/reader")
            page.locator("#profile").tap()
            expect(page.locator("#login-code")).to_be_visible()
            expect(page.locator("#research-profile")).to_have_count(0)
            assert post(dict(action="create_research"), "sandbox").status == 403
            page.locator("#close-account").tap()
            response = post(dict(action="create"), "sandbox")
            assert response.ok
            account = response.json()
            owner = account["id"]
            session_cookie, = [c for c in page.context.cookies(base) if c["name"] == accounts.name]
            token = session_cookie["value"]
            cookie = accounts.name+"="+token
            store, events, doc = seed(accounts, owner, cookie, clock)
            body = dict(action="library", owner=owner, expected=len(events))
            assert post(dict(body, expected=0)).status == 409
            assert post(dict(body, owner=owner+"x")).status == 403
            assert post(dict(body, document={})).status == 400
            secrets = (owner, token, account["code"])
            html, saved, source, refs = download(page, base, owner, events, doc, folder, secrets)
            assert store.journal.read(cookie, owner) == events
            leave_desk(page)
            page.goto("about:blank")
            expire(accounts, clock, post, body, account["code"])
            # Another trial supplies a later search key, never another opinion or price.
            second = post(dict(action="create"), "sandbox").json()
            assert second["id"] != owner and post(body).status == 403
            cookie, = [c["value"] for c in page.context.cookies(base) if c["name"] == accounts.name]
            snapshot = report(market_bars(clock[0])[:65])
            request = dict(action="research", owner=second["id"], expected=0, request_id="1"*32,
                           source="BYBIT", agent="ALL", close_ms=snapshot["market"]["close_ms"])
            with patch.object(session, "first_round", _local):
                assert store.handle(accounts.name+"="+cookie, request, lambda: snapshot)["version"] == 1
            page.goto(base+"/dashboard")
            open_audit(page)
            refs["later"] = reference(page, base, second["id"], 1, 1, folder,
                                      (*secrets, second["id"], second["code"], cookie))
            assert json.loads(refs["later"].read_bytes())["document"]["cutoff_ms"] > doc["archive"]["asof_ms"]
            leave_desk(page)
            page.goto("about:blank")
            assert post(dict(action="delete", account=second["id"]), "sandbox").ok
            public_reader(page, base, html, saved, refs)
            assert not errors, errors
            return html, saved, source, doc, refs
        finally:
            page.close()
            server.shutdown()
            worker.join()


def research_profile(browser, options, folder, capture):
    """An explicit 90-day choice keeps its own journal, never a longer session."""
    clock = [START]
    app = Research(history(TRAIN_BARS), clock=lambda: clock[0])
    with WorkspaceServer(("127.0.0.1", 0), handler(app)) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        accounts = Accounts(folder / "research", base, clock=lambda: clock[0].timestamp(), offer_research=True)
        server.RequestHandlerClass = handler(app, accounts)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        page = browser.new_page(**options, service_workers="block")
        page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base+"/") else r.abort())
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        q = page.locator
        choice, body = q("#research-profile"), q("#account-body")

        def post(payload, service="desk"):
            return page.request.post(base+"/api/"+service, headers={"Origin": base}, data=payload)

        def tap(action, button):
            with page.expect_response(lambda r: r.url == base+"/api/sandbox" and
                                      r.request.post_data_json["action"] == action) as result:
                button.tap()
            assert result.value.ok, (action, result.value.status)
            data = result.value.json()
            assert data["charged"] is False
            return data

        def create():
            result = tap("create_research", choice.locator("button"))
            expect(q("#new-code")).to_be_visible()
            expect(body).to_contain_text("연구 계정 코드를 별도로 보관하세요")
            expect(body).to_contain_text("90일 연구 계정")
            assert result["retention_days"] == 90 and not result["premium"]
            assert result["expires"] == int(clock[0].timestamp()) + 90*86400
            assert result["session_remaining_ms"] == SESSION_TTL*1000 == 8*3600000
            assert q("#sandbox").evaluate("n=>n.scrollWidth<=n.clientWidth")
            return result

        try:
            page.goto(base+"/dashboard")
            q("#profile").tap()
            expect(body).to_contain_text("생성 7일 후")
            expect(body).to_contain_text("SPACE BAR 로그인 코드")
            expect(choice).to_have_js_property("open", False)
            expect(choice.locator("button")).to_be_hidden()
            choice.locator("summary").tap()
            expect(choice).to_contain_text("8시간 세션")
            expect(choice).to_contain_text("옮기거나 연장하지 않습니다")
            choice.evaluate("n=>n.scrollIntoView({block:'center'})")
            assert q("#sandbox").evaluate("n=>n.scrollWidth<=n.clientWidth")
            assert choice.evaluate("""n=>[...n.querySelectorAll('summary,button')].every(b=>
                b.clientHeight>=42 && b.scrollWidth<=b.clientWidth && b.scrollHeight<=b.clientHeight)""")
            if capture:
                assert not q("#new-code").count() and not q("#login-code").input_value()
                q("#sandbox").screenshot(path=str(capture / f'research-offer-{options["viewport"]["width"]}.png'))
            account = create()
            q("#close-account").tap()
            cookie, = [c["value"] for c in page.context.cookies(base) if c["name"] == accounts.name]
            _, events, saved = seed(accounts, account["id"], accounts.name+"="+cookie, clock)
            request = dict(action="library", owner=account["id"], expected=len(events))
            clock[0] = START + timedelta(hours=8) - timedelta(seconds=1)
            assert post(request).ok
            clock[0] += timedelta(seconds=1)
            assert post(request).status == 403
            clock[0] = START + timedelta(days=8)
            q("#profile").tap()
            q("#login-code").fill(account["code"])
            restored = tap("login", body.get_by_role("button", name="로그인", exact=True))
            expect(body).to_contain_text("90일 연구 계정")
            expect(q("#new-code")).to_have_count(0)
            assert restored["id"] == account["id"] and restored["expires"] == account["expires"]
            assert restored["session_remaining_ms"] == SESSION_TTL*1000
            returned = post(request).json()["library"]
            assert returned["details"] == saved["details"] and returned["archive"]["items"] == saved["archive"]["items"]
            tap("logout", body.get_by_role("button", name="로그아웃"))
            choice.locator("summary").tap()
            second = create()
            assert second["id"] != account["id"] and post(request).status == 403
            page.once("dialog", lambda dialog: dialog.accept())
            tap("delete", body.get_by_role("button", name="계정 삭제"))
            expect(q("#account-status")).to_contain_text("삭제했습니다")
            expect(q("#new-code")).to_have_count(0)
            q("#login-code").fill(second["code"])
            with page.expect_response(lambda r: r.url == base+"/api/sandbox" and
                                      r.request.post_data_json["action"] == "login") as refused:
                body.get_by_role("button", name="로그인", exact=True).tap()
            assert refused.value.status == 403
            expect(q("#account-status")).to_contain_text("로그인 코드를 확인하세요")
            expect(q("#login-code")).to_have_value("")
            expect(choice).to_be_visible()
            clock[0] = START + timedelta(days=90) - timedelta(seconds=1)
            login = dict(action="login", code=account["code"])
            assert post(login, "sandbox").json()["session_remaining_ms"] == 1000
            assert post(request).ok
            clock[0] += timedelta(seconds=1)
            assert post(request).status == 403
            assert post(dict(action="view"), "sandbox").json()["signed_in"] is False
            assert post(login, "sandbox").status == 403
            with closing(sqlite3.connect(accounts.path.as_uri()+"?mode=ro", uri=True)) as db:
                for table in ("accounts", "team_events", "team_heads"):
                    assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
            assert not errors, errors
            print(options["viewport"]["width"], "opt-in 90 days, 8-hour session, day 8 restore, isolated delete and expiry OK")
        finally:
            page.close()
            server.shutdown()
            worker.join()


def compare_references(page, refs, read, cleared, shot):
    q = page.locator
    picker, summary = q("#reader-reference"), q("#reader-memory-summary")
    rows, cases = q("#reader-items > li"), q("#reader-memory-items > li")

    def compare(key, expected):
        if key in refs:
            picker.set_input_files(refs[key])
        else:
            rows.locator("button.reader-before").first.tap()
        expect(q("#reader-memory")).to_be_visible()
        expect(summary).to_contain_text(f"동일 국면 종료 {len(expected)}건")
        expect(q("#reader-result")).to_be_hidden()
        expect(q("#reader-summary")).to_be_empty()
        expect(rows).to_have_count(0)
        assert cases.evaluate_all("xs=>xs.map(x=>[Number(x.dataset.seq),x.dataset.reason])") == expected
        if key != "later":
            expect(q("body")).not_to_contain_text("검토 #9")
        if key in (1, 6):
            expect(q("body")).not_to_contain_text("평가 #5")
            expect(q(".amount,.change")).to_have_count(0)
        else:
            expect(summary).to_contain_text("방향 일치 1건")
            expect(cases.last).to_contain_text("평가 #5")
        assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth")

    read()
    compare(1, [])
    q("#reader-back").tap()
    compare(6, [[3, "UNSCORED"]])
    expect(cases.first).to_contain_text("당시 평가 기록 없음")
    shot("before-grade")
    q("#reader-back").tap()
    compare(8, [[3, "INCLUDED"]])
    expect(summary).to_contain_text("SHIELD 거부권 발동 1건")
    shot("comparison")
    q("#reader-memory-agent").select_option("WHALE")
    expect(cases.first).to_have_attribute("data-reason", "UNOBSERVED")
    expect(summary).to_contain_text("방향 일치 0건")
    q("#reader-back").tap()
    compare("row", [[3, "INCLUDED"]])  # The revision behind review #9 uses cutoff #8.
    q("#reader-back").tap()
    compare("later", [[9, "UNSCORED"], [3, "INCLUDED"]])
    q("#reader-memory-clear").tap()
    cleared()

    # Even a correctly checksummed file cannot add an instruction or account ID.
    raw = refs[8].read_bytes()
    extra = json.loads(raw)
    extra["document"]["owner"] = "forbidden"
    extra["sha256"] = sha256(json.dumps(extra["document"], separators=(",", ":")).encode()).hexdigest()
    for bad in (raw.replace(b'"UP"', b'"DOWN"'), json.dumps(extra, separators=(",", ":")).encode()):
        read()
        picker.set_input_files(dict(name="invalid.json", mimeType="application/json", buffer=bad))
        expect(q("#reader-status")).to_contain_text("열 수 없습니다")
        cleared()

    # Hold a genuine file's last asynchronous step across pagehide and a later selection.
    read()
    page.evaluate("""() => {
        const proto = Object.getPrototypeOf(crypto.subtle), digest = proto.digest
        proto.digest = async function(...args) {
            proto.digest = digest
            const hash = await digest.apply(this, args)
            await new Promise(resolve => {
                window.releaseDigest = resolve
                document.body.dataset.digestState = 'waiting'
            })
            return hash
        }
    }""")
    picker.set_input_files(refs["later"])
    # WebKit may enforce the document's no-eval CSP during Playwright polling.
    expect(q("body")).to_have_attribute("data-digest-state", "waiting")
    expect(rows).to_have_count(0)
    page.evaluate("window.dispatchEvent(new Event('pagehide'))")
    cleared()
    read()
    compare(1, [])
    page.evaluate("() => { window.releaseDigest(); delete window.releaseDigest }")
    expect(summary).to_contain_text("동일 국면 종료 0건")
    expect(cases).to_have_count(0)
    page.evaluate("window.dispatchEvent(new Event('pagehide'))")
    cleared()


def offline(browser, options, html, saved, source, doc, refs, capture):
    # This new context has neither the trial cookie nor a running server.
    # Managed Chromium may disallow file: navigation. Only replay the actual
    # downloaded document bytes in memory, without serving or fetching assets.
    local_file = options["is_mobile"]
    entry = html.as_uri() if local_file else "http://127.0.0.1/space-bar-reader.html"
    # WebKit's offline simulation blocks even file: and File.arrayBuffer().
    # Reject every network request there, allowing only this exact local file.
    page = browser.new_page(**options, offline=not local_file, service_workers="block", timezone_id="America/New_York")
    errors, requests = [], []

    def intercept(route):
        if route.request.url != entry or route.request.method != "GET":
            return route.abort()
        if local_file:
            return route.continue_()
        route.fulfill(content_type="text/html; charset=utf-8", body=html.read_bytes())

    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("request", lambda r: requests.append(r.method) if r.url != entry or r.method != "GET" else None)
    page.on("websocket", lambda _: requests.append("socket"))
    page.route("**/*", intercept)
    q = page.locator
    rows, status, picker = q("#reader-items > li"), q("#reader-status"), q("#reader-file")
    recent, first = doc["archive"]["items"]
    audit = first["assessment"]

    def shot(label):
        assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth")
        if capture:
            page.screenshot(path=capture/f'library-{options["viewport"]["width"]}-{label}.png')

    def read():
        picker.set_input_files(saved)
        expect(status).to_contain_text("파일을 열었습니다")
        expect(rows).to_have_count(2)
        assert rows.evaluate_all("xs=>xs.map(x=>x.dataset.state)") == ["pending", "scored"]

    def at(stamp):
        date = datetime.fromtimestamp(stamp/1000, KST).replace(tzinfo=None)
        q("#reader-asof").evaluate("""(field,value)=>{
            field.value=value
            if (!field.value) throw new Error('Invalid datetime-local value')
            field.dispatchEvent(new Event('input', {bubbles:true}))
        }""", date.isoformat(timespec="milliseconds"))

    def cleared():
        expect(q("#reader-result")).to_be_hidden()
        expect(q("#reader-memory")).to_be_hidden()
        expect(q("#reader-memory-summary")).to_be_empty()
        expect(q("#reader-memory-items")).to_be_empty()
        expect(q("#reader-reference")).to_have_value("")
        expect(rows).to_have_count(0)
        expect(q("#reader-summary")).to_be_empty()
        expect(q("#reader-number")).to_have_value("")
        expect(picker).to_have_value("")

    try:
        page.goto(entry)
        cleared()
        shot("empty")
        read()
        expect(rows.last).to_contain_text("평가 #5")
        expect(rows.first).not_to_contain_text("평가 #5")
        expect(rows.last.locator(".opinion")).to_have_count(15)
        # V1 retains the final review's input number but not the type of
        # that input. In the newer meeting it points to a revision.
        expect(rows.first.locator("details")).to_contain_text("최종 검토 근거 #8 · 종료 #10")
        expect(rows.first.locator("details")).not_to_contain_text("독립 분석 #8")
        expect(rows.last.locator("details")).to_contain_text("최종 검토 근거 #1 · 종료 #4")
        rows.first.locator("details > summary").tap()
        rows.first.evaluate("el=>el.scrollIntoView({block:'start'})")
        shot("revision")
        rows.first.locator("details > summary").tap()
        q("#reader-filters > summary").tap()
        shot("results")
        q("#reader-filters > summary").tap()
        at(first["finished_ms"]-1)
        expect(rows).to_have_count(0)
        at(first["finished_ms"])
        expect(rows).to_have_count(1)
        expect(rows.first).to_have_attribute("data-seq", "3")
        expect(rows.first).to_have_attribute("data-state", "pending")
        at(audit["end_ms"])
        expect(rows.first).to_have_attribute("data-state", "due")
        at(audit["recorded_ms"]-1)
        expect(rows.first).to_have_attribute("data-state", "due")
        expect(rows.first).not_to_contain_text("평가 #5")
        expect(rows.first.locator(".amount,.change")).to_have_count(0)
        q("#reader-agent").select_option("CHART")
        expect(q("#reader-summary")).to_contain_text("방향을 비교할 수 있는 평가 없음")
        at(audit["recorded_ms"])
        expect(rows.first).to_have_attribute("data-state", "scored")
        expect(rows.first).to_contain_text("평가 #5")
        expect(rows.first.locator(".amount")).to_have_count(2)
        expect(rows.first.locator(".opinion[data-agent=CHART]")).to_be_visible()
        q("#reader-reset").tap()
        q("#reader-purpose").select_option("ASSET")
        q("#reader-state").select_option("scored")
        q("#reader-veto").select_option("yes" if first["shield_veto"] else "no")
        q("#reader-regime").select_option(first["regime"])
        q("#reader-agent").select_option("WHALE")
        q("#reader-finding").select_option("INSUFFICIENT")
        expect(rows).to_have_count(1)
        expect(rows.first.locator(".opinion")).to_have_count(1)
        expect(rows.first.locator(".opinion[data-agent=WHALE]")).to_contain_text("비교 제외")
        q("#reader-number").fill(str(recent["seq"]))
        expect(rows).to_have_count(0)
        q("#reader-number").fill(str(first["seq"]))
        expect(rows.first).to_have_attribute("data-seq", "3")
        q("#reader-clear").tap()
        expect(status).to_contain_text("지웠습니다")
        cleared()
        read()
        page.reload()
        cleared()

        raw = saved.read_bytes()
        altered = source.replace(b'"orders_enabled":false', b'"orders_enabled":true', 1)
        assert altered != source
        tampered = raw.replace(source, altered)
        unsafe = tampered.replace(sha256(source).hexdigest().encode(), sha256(altered).hexdigest().encode())
        # A matching digest cannot authorize another schema or unsafe flags.
        tests = (tampered, unsafe, raw.replace(b"LIBRARY_FILE_V1", b"LIBRARY_FILE_V2"),
                 b'{"format":"SPACE_BAR_LIBRARY_FILE_V1",'+raw[1:], b"\xef\xbb\xbf"+raw,
                 raw+b" ", b"not JSON", b"x"*(2*1024*1024+1))
        read()
        for data in tests:
            picker.set_input_files(dict(name="invalid.json", mimeType="application/json", buffer=data))
            expect(status).to_contain_text("열 수 없습니다")
            cleared()
        read()
        q("#reader-number").fill("3")
        page.evaluate("window.dispatchEvent(new Event('pagehide'))")
        cleared()
        compare_references(page, refs, read, cleared, shot)
        assert not requests and not errors, (requests, errors)
    finally:
        page.close()


if __name__ == "__main__":
    capture = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if capture:
        capture.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw, patch("agents.analysis_app.fetch_public", side_effect=AssertionError):
        for engine, path, mobile in ((pw.chromium, "CHROMIUM_PATH", False), (pw.webkit, "WEBKIT_PATH", True)):
            browser = engine.launch(executable_path=os.environ.get(path))
            options = dict(viewport={"width": 320, "height": 688} if mobile else {"width": 1320, "height": 880},
                           has_touch=True, is_mobile=mobile)
            try:
                with TemporaryDirectory() as folder:
                    files = online(browser, options, Path(folder))
                    offline(browser, options, *files, capture)
                    research_profile(browser, options, Path(folder), capture)
                print("WebKit 320" if mobile else "Chromium desktop",
                      "library download, trial expiry, offline KST cutoff, role search, tamper and teardown OK")
            finally:
                browser.close()
