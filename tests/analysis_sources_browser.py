"""Private rate and trade receipts in a real browser, with deterministic local data."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from agents import analysis_prints, analysis_rates
from agents.analysis_accounts import Accounts
from agents.analysis_app import Research, WorkspaceServer, handler
from agents.paper_room_advisors import TRAIN_BARS
from analysis_peers_browser import supplements
from test_paper_room_advisors import history
from test_paper_room_observation_log import observation
from test_paper_room_observer import NOW, market


def sources(close):
    rates = {"refRates": [
        dict(type="EFFR", effectiveDate="2024-12-30", percentRate=4.14,
             targetRateFrom=4.0, targetRateTo=4.25, revisionIndicator=""),
        dict(type="SOFR", effectiveDate="2024-12-30", percentRate=4.22, revisionIndicator="*"),
    ]}
    trades = [dict(execId=f"private-test-{i}", symbol="BTCUSDT", time=str(close-1-i),
                   price="100", size=f"{(i+1)/1000:.3f}", side="Buy" if i % 2 == 0 else "Sell",
                   isBlockTrade=False) for i in range(100)]
    trades.append(dict(trades[-1], execId="excluded-block", size="100", isBlockTrade=True))
    raw = dict(retCode=0, time=close+1000, result=dict(category="linear", list=trades))
    return dict(macro=analysis_rates.parse(rates, close+9000), trades=analysis_prints.parse(raw, close+2000))


def exercise(browser, mobile, folder):
    app = Research(history(TRAIN_BARS), public=True, observers={"bybit": observation(folder, "bybit")},
                   clock=lambda: NOW)
    for key in app.next_attempt:
        app.next_attempt[key] = float("inf")
    with patch("agents.analysis_app.fetch_public", return_value=market()):
        app.update("market")
        app.update("bybit")
    report = app.report()
    close = report["market"]["close_ms"]
    coverage = dict(close_ms=close, collecting=False, macro="READY", trades="READY")
    report.update(sources=sources(close), source_coverage=coverage, peers=supplements(report["market"]))
    questions = {"NOVA": "뉴욕 연은의 EFFR와 SOFR 금리를 비교해줘", "WHALE": "대형 체결 규모와 표본 한계는?"}
    with patch.object(app, "report", return_value=report), WorkspaceServer(("127.0.0.1", 0), handler(app)) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        assets = None if mobile else Path(os.environ["THREE_DIR"])
        server.RequestHandlerClass = handler(app, Accounts(folder / "private", base, clock=NOW.timestamp),
                                             three_dir=assets)
        Thread(target=server.serve_forever, daemon=True).start()
        page = browser.new_page(viewport={"width": 320, "height": 688} if mobile else {"width": 1320, "height": 880},
                                has_touch=True, is_mobile=mobile)
        page.set_default_timeout(15000)
        errors = []
        graphics = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("request", lambda r: graphics.append(r.url) if
                ("/three/" in r.url or r.url.endswith("/research-office.js")) else None)
        if not mobile:
            # Capture the labels sent to the offscreen Three.js monitor texture.
            # No journal text, questions or server identifiers should be drawn.
            page.add_init_script("""{
              const context=CanvasRenderingContext2D.prototype, draw=context.fillText
              context.fillText=function(label,...args){
                if(!this.canvas.isConnected && this.canvas.width===768 && this.canvas.height===512){
                  if(label.startsWith('기록 · ')) window.board=[]
                  if(window.board) window.board.push(label)
                }
                return draw.call(this,label,...args)
              }
            }""")
        q = page.locator
        opener = "#ballots [data-inspect=COMMANDER]"
        team = q("#desk-tabs [value=team]")
        latest = q("#brief-items > details").first
        nova = q("#desk-team details[data-agent=NOVA]")
        whale = q("#desk-team details[data-agent=WHALE]")
        flow = q("#desk-team details[data-agent=FLOW]")

        def command(selector, action):
            with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                      r.request.post_data_json["action"] == action, timeout=32000) as res:
                q(selector).tap()
            response = res.value
            assert response.ok, (action, response.status)
            data = response.json()
            assert data["paper_only"] and not data["orders_enabled"]
            assert "sources" not in response.request.post_data_json and "sources" not in data
            return data

        def cards():
            nova.locator("summary").tap()
            rates = nova.locator(".source-rates")
            for value in ("2024-12-30", "4.14%", "4.22%", "+8 bp", "4.00% ~ 4.25%",
                          "SOFR 수정 표시", "NYFED 수신 · 2025-01-01 21:00:09 KST"):
                expect(rates).to_contain_text(value)
            whale.locator("summary").tap()
            prints = whale.locator(".source-prints")
            for value in ("직전 5분봉 일부", "100건", "5.05 BTC", "0.0505 BTC", "0.099 BTC", "0.1 BTC",
                          "20:59:59.900 KST", "20:59:59.999 KST", "21:00:02.000 KST", "온체인"):
                expect(prints).to_contain_text(value)
            flow.locator("summary").tap()
            expect(flow.locator(".peer-row")).to_contain_text("OKX")
            for value in ("테이커 매수 · 50건", "2.5 BTC", "테이커 매도 · 50건", "2.55 BTC"):
                expect(flow.locator(".source-prints")).to_contain_text(value)
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")

        def replay(meeting, roles):
            scene = meeting["scene"]
            assert not meeting["scene_error"] and scene["phase"] == "REVIEWED"
            turns = meeting["team"]["review"]["exchanges"]
            assert len(turns) == 12 and len(scene["entries"][-1]["turns"]) == len(turns)
            votes = [o["direction"] if o["status"] == "OBSERVED" and o["verifiable"] else None
                     for o in roles.values()]
            assert [a["vote"] for a in scene["agents"]] == votes
            tally = " · ".join(f"{label} {votes.count(value)}" for value, label in
                               (("LONG", "상승"), ("SHORT", "하락"), ("WAIT", "관망"), (None, "집계 제외")))
            q("#research-floor > summary").tap()
            expect(q("#floor-index option")).to_have_count(27)
            expect(q("#floor-votes")).to_contain_text(tally)
            assert not graphics
            if mobile:
                expect(q("#floor-text-only")).to_be_visible()
                expect(q("#research-3d")).to_have_count(0)
            else:
                q("#research-3d").tap()
                expect(q("#research-view canvas")).to_be_visible()
                expect(q("#research-caption")).to_contain_text(tally)
            labels = {"OBSERVED":"관측 완료", "PARTIAL":"부분 확인"}
            for i, turn in enumerate(turns):
                q("#floor-index").select_option(index=15+i)
                speaker, target = turn["speaker"], turn["target"]
                respondent = turns[i-i%2]["target"]
                cited = roles[respondent]
                assert turn["reference"] == cited["opinion_id"]
                citation = f'참조 {respondent} · {labels[cited["status"]]}'
                expect(q("#floor-turn")).to_contain_text(turn["text"])
                expect(q("#floor-reference")).to_contain_text(citation)
                expect(q("#floor-reference")).to_contain_text(turn["reference"][:12])
                expect(q("#floor-agents [aria-pressed=true]")).to_have_attribute("data-agent", speaker)
                expect(q("#floor-agents [data-target]")).to_have_attribute("data-agent", target)
                state = labels[roles[speaker]["status"]]
                if speaker != respondent:
                    expect(q("#floor-speaker")).to_have_text(f"발언 {speaker} · {state}")
                    expect(q("#floor-source")).to_have_text(f"{respondent} 근거 보기")
                else:
                    expect(q("#floor-source")).to_be_hidden()
                if not mobile:
                    expect(q("#research-caption")).to_contain_text(citation)
                    board = page.evaluate("window.board")
                    assert state in board[0] and f"{speaker} → {target}" in board
                    assert citation in board and tally in board
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            q("#floor-index").select_option(index=23)  # ATLAS asks NOVA about the two rates.
            q("#floor-source").tap()
            expect(nova).to_have_attribute("open", "")
            nova.locator("summary").tap()
            q("#research-floor > summary").tap()
            expect(q("#research-view canvas, #floor-turn")).to_have_count(0)
            if mobile:
                assert not graphics

        def ask(row):
            name = row["agent"]
            q("#brief-agent").select_option(name)
            q("#brief-question").fill(questions[name])
            data = command("#brief-send", "brief")
            item = data["dialogue"]["items"][-1]
            assert item["question"] == questions[name] and item["round_seq"] == data["team"]["seq"]
            reply, = item["replies"]
            assert reply["reference"] == row["opinion_id"] and reply["agent"] == name
            expect(latest).to_have_attribute("data-seq", str(item["seq"]))
            expect(latest).to_contain_text(row["opinion_id"][:12])
            if row["verifiable"]:
                for fact in row["evidence"]:
                    expect(latest).to_contain_text(fact)
            else:
                for value in ("4.14%", "4.22%", "0.099 BTC", "5.05 BTC"):
                    expect(latest).not_to_contain_text(value)
            return data

        try:
            with page.expect_response(lambda r: r.url.endswith("/api/analysis")) as public:
                page.goto(base+"/dashboard")
            snapshot = public.value.json()
            assert "sources" not in snapshot and "peers" not in snapshot and snapshot["source_coverage"] == coverage
            q(opener).tap()
            q("#desk-login").tap()
            page.get_by_text("체험 계정 생성", exact=True).tap()
            q("#account-body code").wait_for()
            q("#close-account").tap()
            q(opener).tap()
            team.tap()
            expect(q("#team-sources [data-feed=macro]")).to_contain_text("수신 완료")
            expect(q("#team-sources [data-feed=trades]")).to_contain_text("일부 수신")
            meeting = command("#desk-research", "research")
            roles = {o["agent"]: o for o in meeting["team"]["opinions"]}
            for name in ("NOVA", "WHALE", "FLOW"):
                row = roles[name]
                assert row["status"] == "PARTIAL" and row["verifiable"] and row["direction"] == "WAIT"
            assert roles["NOVA"]["metrics"]["spread_bps"] == 8
            assert roles["WHALE"]["metrics"]["prints"]["count"] == 100
            meeting = command("#desk-review", "review")
            replay(meeting, roles)
            cards()
            # No more receipts are available, even before the first question.
            report.update(sources={}, peers={}, source_coverage=dict(coverage, macro="EXPIRED", trades="RATE_LIMIT"))
            q("#brief-open").tap()
            answer = ask(roles["NOVA"])
            page.reload()
            restored = command(opener, "view")
            assert restored["team"] == meeting["team"] and restored["dialogue"] == answer["dialogue"]
            team.tap()
            expect(q("#team-sources [data-feed=macro]")).to_contain_text("자료 만료")
            expect(q("#team-sources [data-feed=trades]")).to_contain_text("요청 제한")
            expect(q("#team-sources")).to_contain_text("요청 제한이 풀리고")
            expect(q("#team-sources")).not_to_contain_text("거래량이 0")
            cards()
            q("#brief-open").tap()
            expect(latest).to_contain_text(roles["NOVA"]["opinion_id"][:12])
            ask(roles["WHALE"])
            with page.expect_download() as out:
                q("#team-export").tap()
            raw = out.value.path().read_bytes()
            metrics = {o["agent"]: o["metrics"] for o in json.loads(raw)["opinions"]}
            assert all(metrics[name] == roles[name]["metrics"] for name in ("NOVA", "WHALE", "FLOW"))
            assert not any(k in raw for k in (b'"rows"', b'"bars"', b'"owner"', b"private-test-", b"excluded-block"))
            report["source_coverage"] = dict(coverage, macro="EXPIRED", trades="EMPTY")
            page.reload()
            assert command(opener, "view")["team"] == meeting["team"]
            team.tap()
            expect(q("#team-sources [data-feed=trades]")).to_contain_text("표본 없음")
            for text in ("최근 최대 1,000건", "거래량이 0", "다음 5분봉"):
                expect(q("#team-sources")).to_contain_text(text)
            expect(q("#team-sources")).not_to_contain_text("요청 제한")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            cards()
            new = command("#desk-research", "research")
            plain = {o["agent"]: o for o in new["team"]["opinions"]}
            expect(q("#desk-team .source-report")).to_have_count(0)
            assert "prints" not in plain["FLOW"]["metrics"]
            q("#brief-open").tap()
            expect(q("#brief-round")).to_have_value(str(new["team"]["seq"]))
            for role in questions:
                assert plain[role]["status"] == "INSUFFICIENT" and not plain[role]["verifiable"]
                ask(plain[role])
            assert new["paper"] == meeting["paper"] and not errors, errors
            print("WebKit 320 text only" if mobile else "Chromium desktop WebGL",
                  "12 review turns, vote exclusions, NY Fed rates, partial trades, empty vs rate limit, saved citations and export OK")
        finally:
            page.close()
            server.shutdown()


if __name__ == "__main__":
    with sync_playwright() as pw, patch("agents.analysis_app.fetch_public", side_effect=AssertionError):
        for engine, path, mobile in ((pw.chromium, "CHROMIUM_PATH", False), (pw.webkit, "WEBKIT_PATH", True)):
            args = [] if mobile else ["--enable-webgl", "--use-gl=angle", "--use-angle=swiftshader", "--disable-gpu-sandbox"]
            browser = engine.launch(executable_path=os.environ.get(path), args=args)
            try:
                with TemporaryDirectory() as folder:
                    exercise(browser, mobile, Path(folder))
            finally:
                browser.close()
