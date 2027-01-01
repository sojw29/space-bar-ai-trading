"""Private rates, trades, order-book and perpetuals in a real browser with local fixtures."""
from datetime import timedelta
from itertools import product
import json
from math import isclose
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from agents import analysis_prints, analysis_rates, analysis_treasury
from agents.analysis_accounts import Accounts
from agents.analysis_app import Research, WorkspaceServer, handler
from agents.analysis_schedule import Scheduler
from agents.paper_room_advisors import TRAIN_BARS
from agents.paper_room_news import PRIMARY
from analysis_peers_browser import supplements
from test_paper_room_advisors import history
from test_paper_room_bls import CPI, JOBS, read as read_bls
from test_paper_room_chain import receipt as chain_receipt
from test_paper_room_fx import receipt as fx_receipt
from test_paper_room_observation_log import observation
from test_paper_room_observer import NOW, market
from test_paper_room_policy_rates import receipt as policy_receipt
from test_paper_room_treasury import sample as treasury_feed


def depth(close):
    """Local prices straddling the fixture's 99.9 close, using Bybit's wire format."""
    from agents.analysis_depth import parse
    raw = dict(retCode=0, time=close+9480, result=dict(
        s="BTCUSDT", ts=close+9321,
        b=[["99.89", "2.280"], ["99.88", "0.001"], ["99.87", "0.001"], ["99.86", "0.097"], ["99.85", "0.001"]],
        a=[["99.91", "5.575"], ["99.92", "0.002"], ["99.93", "0.655"], ["99.94", "0.004"], ["99.95", "0.002"]]))
    return parse(raw, close+9568)


def check_depth(value, close):
    fields = dict(source="BYBIT", symbol="BTCUSDT", levels=5, snapshot_ms=close+9321,
                  provider_ms=close+9480, received_ms=close+9568)
    measures = dict(best_bid=99.89, best_ask=99.91, spread=.02, spread_bps=.02/99.9*10000,
                    bid_btc=2.38, ask_btc=6.238, imbalance_pct=(2.38-6.238)/(2.38+6.238)*100)
    assert value.keys() == fields.keys() | measures.keys()
    assert all(value[k] == v for k, v in fields.items())
    assert all(isclose(value[k], v, rel_tol=1e-11) for k, v in measures.items())
    return measures


def perp(close):
    """A single linear ticker at the local price, without fetching any venue."""
    from agents.analysis_perp import parse
    period = 8 * 3600 * 1000
    ticker = dict(symbol="BTCUSDT", markPrice="99.9", indexPrice="100",
                  openInterest="20.003", openInterestValue="1998.30",
                  fundingRate="0.00000683", fundingCap="0.00333", fundingIntervalHour="8",
                  nextFundingTime=str((close//period + 1)*period))
    raw = dict(retCode=0, time=close+1500, result=dict(category="linear", list=[ticker]))
    return parse(raw, close+1880)


def check_perp(value, close):
    # The first fixture closes at noon UTC. The next eight-hour boundary
    # is 16:00 UTC, already the following date in Korea.
    fields = dict(source="BYBIT", symbol="BTCUSDT", provider_ms=close+1500, received_ms=close+1880,
                  next_funding_ms=close+4*3600*1000, funding_rate=.00000683, funding_cap=.00333)
    measures = dict(mark_price=99.9, index_price=100., oi_btc=20.003, oi_value_usdt=1998.30,
                    interval_hours=8, funding_pct=.000683, basis_bps=-10.)
    assert value.keys() == fields.keys() | measures.keys()
    assert all(value[k] == v for k, v in fields.items())
    assert all(isclose(value[k], v, rel_tol=1e-11) for k, v in measures.items())
    return measures


def trade_page(until, price, count):
    trades = [dict(execId=f"private-test-{i}", symbol="BTCUSDT", time=str(until-1-i),
                   price=str(price), size=f"{(i+1)/1000:.3f}", side="Buy" if i % 2 == 0 else "Sell",
                   isBlockTrade=False) for i in range(count)]
    trades.append(dict(trades[-1], execId="excluded-block", size="100", isBlockTrade=True))
    return dict(retCode=0, time=until+1000, result=dict(category="linear", list=trades))


def confirmed_sample(close, price):
    # The first page contains fills from the then-open candle. The second
    # returned only newer fills, so it supplies confirmation, not more volume.
    old, provisional = analysis_prints.split_page(trade_page(close-6000, price, 100), close-4000)
    after = trade_page(close+1000, price, 100)
    closed, _ = analysis_prints.split_page(after, close+3000)
    assert old is None and provisional is not None and closed is None
    sample = analysis_prints.confirm(provisional, close, after["time"], close+3000)
    assert sample is not None
    return sample


def rates_at(close, effr="2024-12-30", sofr="2024-12-30"):
    rates = {"refRates": [
        dict(type="EFFR", effectiveDate=effr, percentRate=4.14,
             targetRateFrom=4.0, targetRateTo=4.25, revisionIndicator=""),
        dict(type="SOFR", effectiveDate=sofr, percentRate=4.22, revisionIndicator="*"),
    ]}
    try:
        result = analysis_rates.parse(rates, close+9000)
    except analysis_rates.RateDateGap as exc:
        assert effr != sofr and analysis_rates.valid_gap(exc.receipt, close, close+10000)
        return exc.receipt
    assert effr == sofr
    return result


def sources(close, price, count=100):
    raw = trade_page(close, price, count)
    return dict(macro=rates_at(close), trades=analysis_prints.parse(raw, close+2000))


def bls_sources(close):
    # Synthetic release calendar to match this browser fixture's 2025-01-01 clock.
    def parse(body, key):
        body = (body.replace(b"2026", b"2024").replace(b"2027", b"2025")
                .replace(b"USDL-26-", b"USDL-24-").replace(b"Thursday, December", b"Tuesday, December")
                .replace(b"Friday, December", b"Wednesday, December")
                .replace(b"Wednesday, January", b"Monday, January").replace(b"Friday, January", b"Wednesday, January"))
        return read_bls(body, key, at=close+9000)
    return {"cpi": parse(CPI, "cpi"), "empsit": parse(JOBS, "empsit")}


def exercise(browser, mobile, folder):
    clock = [NOW]
    app = Research(history(TRAIN_BARS), public=True, observers={"bybit": observation(folder, "bybit")},
                   clock=lambda: clock[0])
    for key in app.next_attempt:
        app.next_attempt[key] = float("inf")
    with patch("agents.analysis_app.fetch_public", return_value=market()):
        app.update("market")
        app.update("bybit")
    snapshot_report = app.report
    report = snapshot_report()
    assert report["news_health"] == {"status": "PENDING"}
    close = report["market"]["close_ms"]
    coverage = dict(close_ms=close, collecting=False, macro="READY", trades="READY")
    report.update(sources=dict(sources(close, report["market"]["bars"][-1]["close"]),
                               depth=depth(close), perp=perp(close)),
                  source_coverage=dict(coverage, depth="READY", perp="READY"), peers=supplements(report["market"]))
    questions = {"NOVA": "뉴욕 연은의 EFFR와 SOFR 금리를 비교해줘", "WHALE": "대형 체결 규모와 표본 한계는?",
                 "FLOW": "현재 기록의 호가 잔량과 매수·매도 호가 차이가 어떻게 돼? 펀딩비·미결제약정도 알려줘."}
    with patch.object(app, "report", return_value=report), WorkspaceServer(("127.0.0.1", 0), handler(app)) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        assets = None if mobile else Path(os.environ["THREE_DIR"])
        server.RequestHandlerClass = handler(app, Accounts(folder / "private", base, clock=lambda: clock[0].timestamp()),
                                             three_dir=assets)
        Thread(target=server.serve_forever, daemon=True).start()
        page = browser.new_page(viewport={"width": 320, "height": 688} if mobile else {"width": 1320, "height": 880},
                                has_touch=True, is_mobile=mobile)
        page.set_default_timeout(15000)
        errors = []
        graphics = []
        tasks = []
        page.on("request", lambda r: tasks.append(r.post_data_json["action"]) if r.url.endswith("/api/desk") else None)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("request", lambda r: graphics.append(r.url) if
                ("/three/" in r.url or r.url.endswith("/research-office.js")) else None)
        if not mobile:
            # Inspect each recorded turn at its settled seat. Suppress only
            # the interpolated walk, keeping the actual WebGL scene and draws.
            page.emulate_media(reduced_motion="reduce")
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
        orderbook = flow.locator(".source-depth")
        depth_feed = q("#team-sources [data-feed=depth]")
        ticker = flow.locator(".source-perp")
        perp_feed = q("#team-sources [data-feed=perp]")
        panel = q("#team-evidence")
        receipts = q("#evidence-rows > article")
        samples = q("#evidence-rows [data-agent=WHALE]")

        def evidence(data):
            saved = data["team"]
            doc = saved["evidence"]
            assert doc["round_seq"] == saved["seq"]
            expect(q("#evidence-round")).to_contain_text(f'#{saved["seq"]}')
            if panel.get_attribute("open") is None:
                panel.locator("summary").tap()
            expect(receipts).to_have_count(15)
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            for opinion in saved["opinions"]:
                assert opinion["frame_id"] == doc["frame_id"] and opinion["asof_ms"] == doc["asof_ms"]
                for key, ref in opinion["input_ids"].items():
                    assert ref == doc["inputs"][key]["id"]
            assert not any(x in panel.text_content() for x in (data["owner"], "private-test-", doc["frame_id"]))
            return doc["inputs"]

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

        def measured(panel, key, values, **units):
            for field, expected in values.items():
                node = panel.locator(f"dd[data-{key}={field}]")
                text = node.inner_text().strip().replace(",", "")
                unit = units.get(field, "USDT")
                assert text.endswith(unit) and isclose(float(text[:-len(unit)]), expected, rel_tol=1e-11), text
            assert panel.evaluate("n=>n.scrollWidth<=n.clientWidth")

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
            expect(orderbook).to_be_visible()
            for value in ("Bybit BTCUSDT · 5단계 호가", "호가 시각 · 2025-01-01 21:00:09.321 KST",
                          "거래소 응답 · 2025-01-01 21:00:09.480 KST", "Bybit 수신 · 2025-01-01 21:00:09.568 KST",
                          "최우선 매수", "최우선 매도", "가격 차이", "매수 잔량", "매도 잔량", "잔량 불균형",
                          "단일 시점", "체결"):
                expect(orderbook).to_contain_text(value)
            measured(orderbook, "depth", measures, spread_bps="bp", bid_btc="BTC", ask_btc="BTC", imbalance_pct="%")
            expect(ticker).to_be_visible()
            for value in ("Bybit BTCUSDT · 펀딩과 미결제약정", "거래소 시각 · 2025-01-01 21:00:01.500 KST",
                          "Bybit 수신 · 2025-01-01 21:00:01.880 KST", "다음 정산 예정 · 2025-01-02 01:00:00.000 KST",
                          "기준가", "지수가", "괴리", "미결제약정", "펀딩비율", "단일 시점", "확정 비용"):
                expect(ticker).to_contain_text(value)
            measured(ticker, "perp", perp_values, basis_bps="bp", oi_btc="BTC", funding_pct="%", interval_hours="시간")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")

        def replay(meeting, roles):
            scene = meeting["scene"]
            assert not meeting["scene_error"] and scene["phase"] == "REVIEWED"
            turns = meeting["team"]["review"]["exchanges"]
            assert len(turns) == 12 and len(scene["entries"][-1]["turns"]) == len(turns)
            answer, = [turn for turn in turns if turn["speaker"] == "FLOW" and turn["target"] == "ATLAS"]
            assert "5단계 호가" in answer["text"] and answer["reference"] == roles["FLOW"]["opinion_id"]
            assert "펀딩비율" in answer["text"] and "미결제약정" in answer["text"]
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
                    # Flush this turn before the next one. Otherwise SwiftShader
                    # can queue all 12 GPU renders until the room is closed.
                    board = q("#research-view canvas").evaluate("""async el=>{
                        await new Promise(resolve=>requestAnimationFrame(resolve))
                        const gl=el.getContext("webgl2")
                        if (!gl || gl.isContextLost()) throw Error("Lost research scene")
                        gl.finish()
                        return window.board
                    }""")
                    assert state in board[0] and f"{speaker} → {target}" in board
                    assert citation in board and tally in board
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            q("#floor-index").select_option(index=23)  # ATLAS asks NOVA about the two rates.
            q("#floor-source").tap()
            expect(nova).to_have_attribute("open", "")
            nova.locator("summary").tap()
            expect(nova).to_have_js_property("open", False)
            # The citation moved the scrolling dialog several screens below
            # the room. Finish that return scroll before delivering the touch
            # so a compositor scroll cannot consume the summary's tap.
            room = q("#research-floor")
            heading = q("#research-floor > summary")
            expect(room).to_have_js_property("open", True)
            # Align the heading at the bottom, leaving the offscreen WebGL
            # canvas asleep until the close action disposes it.
            heading.evaluate("el=>el.scrollIntoView({block:'end',behavior:'instant'})")
            expect(heading).to_be_in_viewport(ratio=1)
            assert heading.evaluate("""el=>{
                const box=el.getBoundingClientRect()
                return el.contains(document.elementFromPoint(box.x+box.width/2,box.y+box.height/2))
            }"""), "Room summary touch point is obscured"
            heading.tap()
            expect(room).to_have_js_property("open", False)
            expect(q("#research-view canvas, #floor-turn")).to_have_count(0)
            if mobile:
                assert not graphics

        def ask(row, round_seq=None):
            name = row["agent"]
            q("#brief-agent").select_option(name)
            q("#brief-question").fill(questions[name])
            data = command("#brief-send", "brief")
            item = data["dialogue"]["items"][-1]
            assert item["question"] == questions[name] and item["round_seq"] == (round_seq or data["team"]["seq"])
            reply, = item["replies"]
            assert reply["reference"] == row["opinion_id"] and reply["agent"] == name
            expect(latest).to_have_attribute("data-seq", str(item["seq"]))
            expect(latest).to_contain_text(row["opinion_id"][:12])
            if name == "FLOW":
                expect(latest).to_contain_text("호가")
                if "depth" in row["metrics"]:
                    for value in ("5단계 호가", "잔량", "bp", "99.89", "99.91", "2.38", "6.238"):
                        expect(latest).to_contain_text(value)
                else:
                    expect(latest).not_to_contain_text("6.238")
                if "perp" in row["metrics"]:
                    for value in ("펀딩비율", "미결제약정", "0.000683%", "20.003"):
                        expect(latest).to_contain_text(value)
                else:
                    expect(latest).not_to_contain_text("0.000683%")
                    expect(latest).not_to_contain_text("20.003")
            elif row["verifiable"]:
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
            assert "sources" not in snapshot and "peers" not in snapshot
            assert snapshot["source_coverage"] == dict(coverage, depth="READY", perp="READY")
            q(opener).tap()
            q("#desk-login").tap()
            page.get_by_text("체험 계정 생성", exact=True).tap()
            q("#account-body code").wait_for()
            q("#close-account").tap()
            q(opener).tap()
            team.tap()
            expect(q("#team-sources [data-feed=macro]")).to_contain_text("수신 완료")
            expect(q("#team-sources [data-feed=trades]")).to_contain_text("일부 수신")
            expect(depth_feed).to_have_text("Bybit 5단계 호가 · 수신 완료")
            expect(perp_feed).to_have_text("Bybit 펀딩·미결제약정 · 수신 완료")
            meeting = command("#desk-research", "research")
            roles = {o["agent"]: o for o in meeting["team"]["opinions"]}
            for name in ("NOVA", "WHALE", "FLOW"):
                row = roles[name]
                assert row["status"] == "PARTIAL" and row["verifiable"] and row["direction"] == "WAIT"
            assert roles["NOVA"]["metrics"]["spread_bps"] == 8
            assert roles["WHALE"]["metrics"]["prints"]["count"] == 100
            measures = check_depth(roles["FLOW"]["metrics"]["depth"], close)
            perp_values = check_perp(roles["FLOW"]["metrics"]["perp"], close)
            for role, opinion in roles.items():
                for key in ("depth", "perp"):
                    assert (key in opinion["metrics"]) == (key in opinion["input_ids"]) == (role == "FLOW")
            assert not any(k in json.dumps(meeting["team"]) for k in ('"bids"', '"asks"', '"fundingRate"'))
            meeting = command("#desk-review", "review")
            replay(meeting, roles)
            cards()
            # No more receipts are available, even before the first question.
            report.update(sources={}, peers={},
                          source_coverage=dict(coverage, macro="EXPIRED", trades="RATE_LIMIT",
                                               depth="EXPIRED", perp="EXPIRED"))
            q("#brief-open").tap()
            answer = ask(roles["NOVA"])
            page.reload()
            restored = command(opener, "view")
            assert restored["team"] == meeting["team"] and restored["dialogue"] == answer["dialogue"]
            team.tap()
            expect(q("#team-sources [data-feed=macro]")).to_contain_text("자료 만료")
            expect(q("#team-sources [data-feed=trades]")).to_contain_text("요청 제한")
            expect(depth_feed).to_have_text("Bybit 5단계 호가 · 자료 만료")
            expect(perp_feed).to_have_text("Bybit 펀딩·미결제약정 · 자료 만료")
            expect(q("#team-sources")).to_contain_text("요청 제한이 풀리고")
            expect(q("#team-sources")).not_to_contain_text("거래량이 0")
            saved = evidence(restored)
            for key, count in (("depth", 5), ("perp", 1)):
                assert saved[key]["count"] == count and saved[key]["status"] == "READY"
                expect(q(f"#evidence-rows [data-input={key}]")).to_have_count(1)
                line = q(f"#evidence-rows [data-agent=FLOW] [data-input={key}]")
                expect(line).to_contain_text(saved[key]["label"])
                expect(line).to_contain_text(saved[key]["id"][:12])
            assert saved["trades"]["count"] == 100 and saved["news"]["status"] == "EMPTY"
            assert saved["rss"]["status"] == "UNAVAILABLE"
            pulse = q("#evidence-rows [data-agent=PULSE]")
            expect(pulse.locator("[data-input=news]")).to_contain_text("기사 0건")
            expect(pulse.locator("[data-input=rss]")).to_contain_text("RSS 수신 대기")
            expect(pulse).to_contain_text("최초 수집 확인 필요")
            assert roles["PULSE"]["status"] == "INSUFFICIENT" and roles["PULSE"]["metrics"] == {}
            for name in ("NOVA", "SECRETARY"):
                metrics = roles[name]["metrics"]
                assert {k: v for k, v in metrics.items() if k.startswith("rss_")} == {"rss_status":"PENDING"}
                detail = q(f"#desk-team details[data-agent={name}] .desk-values")
                expect(detail).to_contain_text("수신 대기")
                expect(detail).not_to_contain_text("RSS 확인 시각")
            q("#evidence-filter").select_option("partial")
            expect(samples.locator("[data-input=trades]")).to_contain_text(saved["trades"]["label"])
            expect(samples).to_contain_text(saved["trades"]["id"][:12])
            expect(samples).not_to_contain_text(saved["trades"]["id"])
            expect(q("#evidence-rows [data-agent=CHART]")).to_be_hidden()
            samples.locator(".evidence-details").tap()
            expect(whale).to_have_attribute("open", "")
            whale.locator("summary").tap()
            panel.locator("summary").tap()
            cards()
            q("#brief-open").tap()
            expect(latest).to_contain_text(roles["NOVA"]["opinion_id"][:12])
            ask(roles["WHALE"])
            reply = ask(roles["FLOW"])
            with page.expect_download() as out:
                q("#team-export").tap()
            raw = out.value.path().read_bytes()
            metrics = {o["agent"]: o["metrics"] for o in json.loads(raw)["opinions"]}
            assert all(metrics[name] == roles[name]["metrics"] for name in ("NOVA", "WHALE", "FLOW"))
            assert not any(k in raw for k in (b'"rows"', b'"bars"', b'"bids"', b'"asks"', b'"owner"',
                                              b'"fundingRate"', b'"openInterest"', b"private-test-", b"excluded-block"))
            # Corrupt only the displayed aggregate. The original history, trade
            # sample and emergency stop must remain available.
            original = Scheduler.handle

            def wrong_aggregate(self, cookie, body):
                data = original(self, cookie, body)
                if body["action"] == "view":
                    row = next(o for o in data["team"]["opinions"] if o["agent"] == "FLOW")
                    row["metrics"][damaged][field] = 12.34
                return data

            for damaged, field, intact in (("depth", "spread", "perp"), ("perp", "oi_value_usdt", "depth")):
                q("#desk-close").tap()
                with patch.object(Scheduler, "handle", new=wrong_aggregate):
                    command(opener, "view")
                    team.tap()
                    flow.locator("summary").tap()
                    expect(flow.locator(".source-"+damaged)).to_have_count(0)
                    expect(flow.locator(".source-"+intact)).to_be_visible()
                    expect(flow.locator(".source-prints")).to_contain_text("100건")
                    expect(flow.locator(".peer-row")).to_contain_text("OKX")
                    expect(q("#risk-stop")).to_be_visible()
                    with page.expect_download() as sanitized:
                        q("#team-export").tap()
                    exported = json.loads(sanitized.value.path().read_bytes())
                    row = next(o for o in exported["opinions"] if o["agent"] == "FLOW")
                    assert row["metrics"] == {k:v for k,v in metrics["FLOW"].items() if k != damaged}

            report["source_coverage"] = dict(coverage, macro="EXPIRED", trades="EMPTY")
            page.reload()
            reopened = command(opener, "view")
            assert reopened["team"] == meeting["team"] and reopened["dialogue"] == reply["dialogue"]
            team.tap()
            expect(depth_feed).to_have_count(0)
            expect(perp_feed).to_have_count(0)
            expect(q("#team-sources [data-feed=trades]")).to_contain_text("표본 없음")
            for text in ("최근 최대 1,000건", "거래량이 0", "다음 5분봉"):
                expect(q("#team-sources")).to_contain_text(text)
            expect(q("#team-sources")).not_to_contain_text("요청 제한")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            cards()
            # Current public page diagnostics must never overwrite the
            # WHALE/FLOW sample retained in the selected private meeting.
            missing = report["source_coverage"]
            gap = dict(source="BYBIT", symbol="BTCUSDT", status="NO_CLOSED_PRINTS",
                       provider_ms=close+8000, received_ms=close+9000,
                       page_count=1000, first_ms=close, last_ms=close+7999)
            note = q("#team-trade-gap")
            expect(note).to_have_count(0)  # Older reports omit the page receipt.
            for live, expected in (
                    (dict(missing, trade_gap=gap), "1000행이 모두 다음 봉"),
                    (dict(missing, trade_gap=dict(gap, page_count=0, first_ms=None, last_ms=None)), "조회 목록이 비었습니다"),
                    (dict(missing, trade_gap=dict(gap, first_ms=close-300002, last_ms=close-300001)), "모두 대상 봉보다 앞"),
                    (dict(missing, trade_gap=dict(gap, first_ms=close-300000)), "직전 봉의 일반 체결이 없습니다"),
                    (dict(missing, trade_gap=dict(gap, received_ms=close+10001)), None),
                    (dict(missing, trade_gap=dict(gap, symbol="ETHUSDT")), None),
                    (dict(missing, trades="INVALID", trades_error="CHART_CONFLICT"), None),
                    (dict(missing, trade_gap=gap), "1000행이 모두 다음 봉")):
                report["source_coverage"] = live
                expect(q("#refresh")).to_be_enabled()
                with page.expect_response(lambda r: r.url.endswith("/api/analysis")) as refreshed:
                    q("#refresh").evaluate("button=>button.click()")
                assert refreshed.value.ok and refreshed.value.json()["source_coverage"] == live
                if expected:
                    expect(note).to_contain_text(expected)
                    expect(note).to_contain_text("거래량이 0이라는 뜻은 아닙니다")
                    expect(note.locator("time")).to_have_text("2025-01-01 21:00:09.000 KST")
                    expect(note.locator("time")).to_have_attribute("datetime", "2025-01-01T12:00:09.000Z")
                else:
                    expect(q("#team-sources [data-feed=trades]")).to_contain_text("검증 실패")
                    expect(note).to_have_count(0)
                    expect(q("#team-sources")).not_to_contain_text("내 회의에 저장한 표본")
                    reason = "차트와 관측 기록" if "trades_error" in live else "체결 조회 기록"
                    expect(q("#team-sources")).to_contain_text(reason)
                expect(whale.locator(".source-prints")).to_contain_text("100건")
                expect(flow.locator(".source-prints")).to_contain_text("테이커 매수 · 50건")
                assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            report["source_coverage"] = missing
            print("Bybit empty-page reasons, invalid receipts, chart conflict and saved prints isolated OK", flush=True)
            # The current chart no longer includes depth. Use only the cited
            # opinion's saved levels, not the latest tape or a simulated trade.
            q("#team-agent").select_option("FLOW")
            flow_prompt = q('#flow-prompts input[value="1 BTC 호가 평균가"]')
            expect(flow_prompt).to_be_visible()
            assert flow_prompt.evaluate("n=>n.offsetHeight>=44 && n.scrollWidth<=n.clientWidth+1")
            flow_prompt.tap()
            expect(q("#team-question")).to_have_value("5단계 호가에서 1 BTC 매수·매도 평균가는?")
            expect(flow_prompt).to_be_hidden()
            quote = command("#team-ask button", "consult")
            saved_quote = quote["team"]["questions"][-1]
            assert saved_quote["reference"] == roles["FLOW"]["opinion_id"]
            assert quote["team"]["opinions"] == meeting["team"]["opinions"] and quote["paper"] == reopened["paper"]
            for fragment in ("매수 평균가 99.91 USDT", "매도 평균가 99.89 USDT", "주문하지 않습니다"):
                assert fragment in saved_quote["answer"]
                expect(q("#team-questions")).to_contain_text(fragment)
            flow_prompt.tap()
            q("#team-question").fill("5단계 호가에서 3 BTC 매수·매도 평균가는?")
            short_book = command("#team-ask button", "consult")
            held = short_book["team"]["questions"][-1]
            assert held["reference"] == roles["FLOW"]["opinion_id"] and "0.62 BTC 부족" in held["answer"]
            assert "평균가 99" not in held["answer"] and short_book["paper"] == quote["paper"]
            page.reload()
            assert command(opener, "view")["team"] == short_book["team"]
            team.tap()
            expect(q("#team-questions")).to_contain_text("0.62 BTC 부족")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            print("FLOW saved 1 BTC depth, held 3 BTC, no fills, unchanged ballot and reload OK", flush=True)
            # The live feed cannot fill in absent RSS for the saved PULSE statement.
            q("#team-agent").select_option("PULSE")
            today = q("#pulse-prompts input").first
            yesterday = q('#pulse-prompts input[value="어제 뉴스"]')
            expect(today).to_be_visible()
            for button in (today, yesterday):
                assert button.evaluate("n=>n.offsetHeight>=44 && n.scrollWidth<=n.clientWidth+1")
            for symbol in ("ETH", "SOL"):
                prompt = q(f'#pulse-prompts input[value="{symbol} 뉴스"]')
                assert prompt.evaluate("n=>n.offsetHeight>=44 && n.scrollWidth<=n.clientWidth+1")
                prompt.tap()
                expect(q("#team-question")).to_have_value(f"오늘 {symbol} 뉴스 몇 건이야?")
                q("#team-question").fill("")
            yesterday.tap()
            expect(q("#team-question")).to_have_value("어제 뉴스는 몇 건이야?")
            expect(today).to_be_hidden()
            q("#team-question").fill("")
            today.tap()
            expect(q("#team-question")).to_have_value("오늘 가장 중요한 뉴스가 뭐야?")
            reported = command("#team-ask button", "consult")
            news = reported["team"]["questions"][-1]
            assert news["reference"] == roles["PULSE"]["opinion_id"]
            assert "날짜별 집계를 보류합니다" in news["answer"] and "기사 0건" not in news["answer"]
            assert reported["team"]["opinions"] == short_book["team"]["opinions"]
            assert reported["paper"] == short_book["paper"]
            page.reload()
            assert command(opener, "view")["team"] == reported["team"]
            team.tap()
            expect(q("#team-questions")).to_contain_text("날짜별 집계를 보류합니다")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            print("PULSE day prompts, missing RSS held, unchanged ballots and reload OK", flush=True)
            q("#team-agent").select_option("PULSE")
            q('#pulse-prompts input[value="ETH 뉴스"]').tap()
            scoped = command("#team-ask button", "consult")
            asset = scoped["team"]["questions"][-1]
            assert asset["reference"] == roles["PULSE"]["opinion_id"]
            assert "보류" in asset["answer"] and "0건" not in asset["answer"]
            assert scoped["team"]["opinions"] == reported["team"]["opinions"] and scoped["paper"] == reported["paper"]
            page.reload()
            assert command(opener, "view")["team"]["questions"][-1] == asset
            team.tap()
            print("PULSE ETH and SOL prompts and missing-feed hold after reload OK", flush=True)
            # A successful but empty later page can reuse the same owner's
            # checked same-close sample. Other supplements remain missing.
            reused = command("#desk-research", "research")
            for name in ("FLOW", "WHALE"):
                row = next(o for o in reused["team"]["opinions"] if o["agent"] == name)
                assert row["metrics"]["prints"] == roles[name]["metrics"]["prints"]
                assert row["input_ids"]["trades"] == roles[name]["input_ids"]["trades"]
            expect(q("#desk-team .source-prints")).to_have_count(2)
            # A provider refusal is not an empty page and cannot authorize reuse.
            report["source_coverage"]["trades"] = "RATE_LIMIT"
            page.reload()
            assert command(opener, "view")["team"] == reused["team"]
            team.tap()
            expect(q("#team-sources [data-feed=trades]")).to_contain_text("요청 제한")
            new = command("#desk-research", "research")
            plain = {o["agent"]: o for o in new["team"]["opinions"]}
            expect(q("#desk-team .source-report")).to_have_count(0)
            assert "prints" not in plain["FLOW"]["metrics"]
            assert "depth" not in plain["FLOW"]["metrics"]
            assert "perp" not in plain["FLOW"]["metrics"]
            assert {"trades", "depth", "perp"}.isdisjoint(evidence(new))
            expect(samples).to_contain_text("전달된 자료 없음")
            panel.locator("summary").tap()
            q("#brief-open").tap()
            expect(q("#brief-round")).to_have_value(str(new["team"]["seq"]))
            for role in questions:
                if role != "FLOW":
                    assert plain[role]["status"] == "INSUFFICIENT" and not plain[role]["verifiable"], (
                        role, plain[role]["status"], plain[role]["missing"])
                ask(plain[role])
            # Use a new candle rather than replacing the saved 100-trade sample
            # with a shorter overlapping page from the same candle.
            clock[0] += timedelta(minutes=5)
            observation(folder, "bybit", 1)
            with patch("agents.analysis_app.fetch_public", return_value=market(1)):
                app.update("market")
                app.update("bybit")
            report.update(snapshot_report())
            bar = report["market"]["bars"][-1]
            end = report["market"]["close_ms"]
            assert end == close + 300000
            bad = depth(end)
            bad["bids"][0][0] = bad["asks"][0][0]  # Locked book, not a usable spread.
            late = perp(end)
            late["received_ms"] = int(clock[0].timestamp()*1000)+1  # After the frozen cutoff.
            report.update(sources=dict(sources(end, bar["close"], 99), depth=bad, perp=late),
                          source_coverage=dict(coverage, close_ms=end, depth="INVALID", perp="INVALID"))
            report["news_health"] = dict(status="UNAVAILABLE", checked=clock[0].isoformat(),
                                         sources={k: "UNAVAILABLE" for k in PRIMARY}, accepted={k: 0 for k in PRIMARY})
            page.reload()
            assert command(opener, "view")["team"] == new["team"]
            team.tap()
            expect(orderbook).to_have_count(0)
            expect(ticker).to_have_count(0)
            expect(depth_feed).to_have_text("Bybit 5단계 호가 · 검증 실패")
            expect(perp_feed).to_have_text("Bybit 펀딩·미결제약정 · 검증 실패")
            short = command("#desk-research", "research")
            saved = evidence(short)
            assert "depth" not in saved and "perp" not in saved
            flow_row = next(o for o in short["team"]["opinions"] if o["agent"] == "FLOW")
            assert "depth" not in flow_row["metrics"] and flow_row["metrics"]["prints"]["count"] == 99
            assert "perp" not in flow_row["metrics"]
            expect(orderbook).to_have_count(0)
            expect(ticker).to_have_count(0)
            assert saved["trades"]["count"] == 99 and saved["rss"]["status"] == "UNAVAILABLE"
            for role in ("NOVA", "PULSE", "SECRETARY"):
                expect(q(f"#evidence-rows [data-agent={role}] [data-input=rss]")).to_contain_text("RSS 수신 실패")
            expect(q("#evidence-rows [data-input=rss]")).to_have_count(3)
            expect(nova.locator(".desk-values")).to_contain_text("수신 실패")
            expect(samples).to_have_attribute("data-status", "INSUFFICIENT")
            expect(samples).to_contain_text("100건 이상")
            expect(q("#evidence-rows [data-agent=FLOW] [data-input=trades]")).to_contain_text("99건")
            q("#evidence-filter").select_option("attention")
            expect(q("#evidence-rows [data-agent=FLOW]")).to_be_hidden()
            gaps = samples.locator(".evidence-gaps")
            before = len(tasks)
            q("#team-question").fill("작성 중인 질문")
            gaps.tap()
            expect(q("#evidence-notice")).to_contain_text("작성 중인 질문")
            expect(q("#team-question")).to_have_value("작성 중인 질문")
            q("#team-question").fill("")
            with page.expect_response(lambda r: r.url.endswith("/api/sandbox") and
                                      r.request.post_data_json["action"] == "check_session") as checked:
                gaps.tap()
            assert checked.value.ok
            expect(q("#brief-round")).to_have_value(str(short["team"]["seq"]))
            expect(q("#brief-agent")).to_have_value("WHALE")
            expect(q("#brief-task")).to_have_value("GAPS")
            expect(q("#brief-question")).to_have_value("")
            assert set(tasks[before:]) <= {"watch"}
            result = command("#brief-send", "brief")
            item = result["dialogue"]["items"][-1]
            assert item["task"] == "GAPS" and item["round_seq"] == short["team"]["seq"]
            assert result["version"] == short["version"] + 1
            page.reload()
            resumed = command(opener, "view")
            team.tap()
            evidence(resumed)
            expect(samples).to_contain_text(f'누락 확인 답변 #{item["seq"]}')

            def exhausted(self, cookie, body):
                data = original(self, cookie, body)
                if body["action"] == "view":
                    data["dialogue"]["rounds"][0]["remaining"] = 0
                return data

            q("#desk-close").tap()
            with patch.object(Scheduler, "handle", new=exhausted):
                command(opener, "view")
                team.tap()
                panel.locator("summary").tap()
                expect(gaps).to_be_disabled()
                expect(q("#evidence-notice")).to_contain_text("요청 한도")
            command("#team-pause", "pause")
            expect(gaps).to_be_disabled()
            expect(q("#evidence-notice")).to_contain_text("재개")
            q("#desk-close").tap()
            expect(receipts).to_have_count(0)

            def broken(self, cookie, body):
                data = original(self, cookie, body)
                if body["action"] == "view":
                    data["team"]["evidence"]["inputs"]["trades"]["id"] = "0"*64
                return data

            with patch.object(Scheduler, "handle", new=broken):
                command(opener, "view")
                team.tap()
                panel.locator("summary").tap()
                expect(q("#evidence-notice")).to_contain_text("연결할 수 없습니다")
                expect(receipts).to_have_count(0)
                expect(q("#risk-stop")).to_be_visible()
            # Same owner's immediately preceding close has one saved quote.
            # A later same-close report had no ticker. It cannot replace it.
            fresh = perp(end)
            fresh.update(oi_btc="20", oi_value_usdt="1998.00", funding_rate="0.000008", index_price="99.9",
                         provider_ms=end+6500, received_ms=end+6880)
            report["sources"] = {"perp": fresh, "depth": depth(end)}
            report["source_coverage"].update(perp="READY", depth="READY", trades="EMPTY")
            page.reload()
            command(opener, "view")
            team.tap()
            command("#team-resume", "resume")
            updated = command("#desk-research", "research")
            row = next(o for o in updated["team"]["opinions"] if o["agent"] == "FLOW")
            change = row["metrics"]["oi_change"]
            assert change["previous_seq"] == meeting["team"]["seq"]
            assert change["elapsed_ms"] == 305000 and change["delta_btc"] == -.003
            assert "receipt" not in change and "receipt" not in json.dumps(updated["team"]["evidence"])
            proof = evidence(updated)
            assert proof["oi_change"]["status"] == "READY"
            expect(q("#evidence-rows [data-input=oi_change]")).to_have_count(1)
            panel.locator("summary").tap()
            flow.locator("summary").tap()
            card = flow.locator(".source-oi-change")
            expect(card).to_be_visible()
            for value in ("직전 분석 #", "21:00:01.500 KST", "21:05:06.500 KST", "변화량", "관측 간격"):
                expect(card).to_contain_text(value)
            measured(card, "change", dict(oi_btc=20.003, current_oi_btc=20, delta_btc=-.003,
                                          delta_pct=float(format(-.3/20.003, ".8g")), elapsed_ms=305),
                     oi_btc="BTC", current_oi_btc="BTC", delta_btc="BTC", delta_pct="%", elapsed_ms="초")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            reviewed = command("#desk-review", "review")
            turn, = [v for v in reviewed["team"]["review"]["exchanges"] if v["speaker"] == "FLOW"]
            assert turn["reference"] == row["opinion_id"] and "-0.003 BTC" in turn["text"]
            report["sources"] = {}
            page.reload()
            restored = command(opener, "view")
            assert restored["team"] == reviewed["team"]
            team.tap()
            # The feed has been removed. A draft must only use this round's
            # two saved observations, and never change its vote or ledger.
            q("#team-agent").select_option("FLOW")
            funding_prompt = q('#flow-prompts input[value="펀딩비율 변화"]')
            expect(funding_prompt).to_be_visible()
            assert funding_prompt.evaluate("n=>n.offsetHeight>=44 && n.scrollWidth<=n.clientWidth+1")
            funding_prompt.tap()
            expect(q("#team-question")).to_have_value("직전 관측 대비 펀딩비율 변화")
            expect(funding_prompt).to_be_hidden()
            queried = command("#team-ask button", "consult")
            reply = queried["team"]["questions"][-1]
            assert reply["reference"] == row["opinion_id"]
            assert queried["paper"] == restored["paper"] and queried["team"]["opinions"] == restored["team"]["opinions"]
            for phrase in ("+0.000683%", "+0.0008%", "305.000초", "펀딩비율 증감 +0.000117%p"):
                assert phrase in reply["answer"]
                expect(q("#team-questions")).to_contain_text(phrase)
            page.reload()
            assert command(opener, "view")["team"]["questions"][-1] == reply
            team.tap()
            expect(q("#team-questions")).to_contain_text("펀딩비율 증감 +0.000117%p")
            citations = q("#team-questions .answer-citation")
            for token in ("21:00:01.500 KST", "21:05:06.500 KST", "+0.000117%p", "305.000초"):
                citation = citations.filter(has_text=token)
                expect(citation).to_have_text(token)
                assert citation.evaluate("""el=>{
                    const r = document.createRange()
                    r.selectNodeContents(el)
                    return r.getClientRects().length===1
                }""")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            print("FLOW funding change from saved observations / reply after reload / paper unchanged OK", flush=True)
            q("#team-agent").select_option("FLOW")
            basis = q('#flow-prompts input[value="괴리율 변화"]')
            expect(basis).to_be_visible()
            assert basis.evaluate("n=>n.offsetHeight>=44 && n.scrollWidth<=n.clientWidth+1")
            basis.tap()
            expect(q("#team-question")).to_have_value("직전 관측 대비 괴리율 변화")
            asked = command("#team-ask button", "consult")
            last = asked["team"]["questions"][-1]
            assert last["reference"] == row["opinion_id"] and asked["paper"] == restored["paper"]
            assert asked["team"]["opinions"] == reviewed["team"]["opinions"]
            for value in ("-10 bp", "+0 bp", "괴리율 증감 +10 bp", "305.000초"):
                assert value in last["answer"]
            page.reload()
            assert command(opener, "view")["team"]["questions"][-1] == last
            team.tap()
            expect(q("#team-questions")).to_contain_text("괴리율 증감 +10 bp")
            expect(q("#team-questions .answer-citation").filter(has_text="+10 bp")).to_have_text("+10 bp")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            print("FLOW saved signed basis change, paper and original ballots unchanged OK", flush=True)
            with page.expect_download() as out:
                q("#team-export").tap()
            doc = json.loads(out.value.path().read_bytes())
            item = next(o for o in doc["opinions"] if o["agent"] == "FLOW")
            assert item["metrics"]["oi_change"] == change and "receipt" not in item["metrics"]
            damaged, field = "oi_change", "delta_btc"
            q("#desk-close").tap()
            with patch.object(Scheduler, "handle", new=wrong_aggregate):
                command(opener, "view")
                team.tap()
                flow.locator("summary").tap()
                expect(card).to_have_count(0)
                expect(ticker).to_be_visible()
                with page.expect_download() as out:
                    q("#team-export").tap()
                doc = json.loads(out.value.path().read_bytes())
                item = next(o for o in doc["opinions"] if o["agent"] == "FLOW")
                assert "oi_change" not in item["metrics"] and item["metrics"]["perp"] == row["metrics"]["perp"]
            assert updated["paper"] == new["paper"] == meeting["paper"] and not errors, errors
            # Keep the previous rounds intact. Only a fresh candle can use
            # its own pre-close sample, even when the latest page is empty.
            clock[0] += timedelta(minutes=5)
            observation(folder, "bybit", 2)
            with patch("agents.analysis_app.fetch_public", return_value=market(2)):
                app.update("market")
                app.update("bybit")
            report.update(snapshot_report())
            close2 = report["market"]["close_ms"]
            assert close2 == end+300000
            book = depth(close2)
            book["bids"][0][1] = "3.280"
            book["asks"][0] = ["99.905", "4.575"]
            book["snapshot_ms"] -= 1000
            report["sources"] = {"trades": confirmed_sample(close2, report["market"]["bars"][-1]["close"]),
                                 "depth": book}
            report["source_coverage"] = dict(close_ms=close2, collecting=False, trades="READY",
                                             depth="READY", trades_origin="PRE_CLOSE")
            page.reload()
            command(opener, "view")
            team.tap()
            note = "마감 후 조회에 해당 봉의 일반 체결 없음"
            expect(q("#team-sources")).to_contain_text(note)
            early = command("#desk-research", "research")
            receipt = evidence(early)["trades"]
            assert receipt["status"] == "PARTIAL" and receipt["count"] == 100
            assert "마감 전 수신" in receipt["label"]
            panel.locator("summary").tap()
            expected = {}
            for person, detail in (("WHALE", whale), ("FLOW", flow)):
                opinion = next(o for o in early["team"]["opinions"] if o["agent"] == person)
                assert opinion["input_ids"]["trades"] == receipt["id"]
                p = opinion["metrics"]["prints"]
                expected[person] = p
                assert (p["provider_ms"], p["received_ms"]) == (close2-5000, close2-4000)
                assert (p["confirm_provider_ms"], p["confirm_received_ms"]) == (close2+2000, close2+3000)
                detail.locator("summary").tap()
                card = detail.locator(".source-prints")
                for text in ("직전 5분봉 일부", "100건", "5.05 BTC", "21:09:55.000 KST", "마감 전 수신",
                             "21:09:56.000 KST", "21:10:02.000 KST", "마감 후 재확인", "21:10:03.000 KST", note):
                    expect(card).to_contain_text(text)
                assert card.evaluate("n=>n.scrollWidth<=n.clientWidth")
            report.update(sources={}, source_coverage=dict(close_ms=close2, collecting=False, trades="EMPTY"))
            page.reload()
            assert command(opener, "view")["team"] == early["team"]
            team.tap()
            expect(q("#team-sources")).not_to_contain_text(note)
            expect(q("#desk-team .source-prints")).to_have_count(2)
            expect(whale.locator(".source-prints")).to_contain_text("마감 전 수신")

            # Both post-close books are gone from the live response. Reuse only the
            # immediately preceding meeting and this meeting, with actual sample times.
            q("#team-agent").select_option("FLOW")
            depth_prompt = q('#flow-prompts input[value="직전 봉과 호가 비교"]')
            expect(depth_prompt).to_be_visible()
            assert depth_prompt.evaluate("n=>n.offsetHeight>=44 && n.scrollWidth<=n.clientWidth+1")
            depth_prompt.tap()
            expect(q("#team-question")).to_have_value("직전 5분봉과 이번 5분봉의 호가 불균형과 스프레드를 비교해줘.")
            expect(depth_prompt).to_be_hidden()
            adjacent = command("#team-ask button", "consult")
            comparison = adjacent["team"]["questions"][-1]
            current_flow = next(o for o in early["team"]["opinions"] if o["agent"] == "FLOW")
            assert comparison["reference"] == current_flow["opinion_id"]
            assert adjacent["team"]["opinions"] == early["team"]["opinions"] and adjacent["paper"] == early["paper"]
            for text in ("5단계 호가 비교", f'직전 분석 #{updated["team"]["seq"]}', f'이번 분석 #{early["team"]["seq"]}',
                         "관측 간격 299.000초", "매수 잔량 증감 +1 BTC", "매도 잔량 증감 -1 BTC",
                         "불균형 증감 +", "스프레드 증감 -", "주문 의도"):
                assert text in comparison["answer"], (text, comparison["answer"])
                expect(q("#team-questions")).to_contain_text(text)
            page.reload()
            assert command(opener, "view")["team"] == adjacent["team"]
            team.tap()
            expect(q("#team-questions")).to_contain_text("관측 간격 299.000초")
            expect(q("#team-questions .answer-citation").filter(has_text="299.000초")).to_have_text("299.000초")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            print("FLOW adjacent depth, elapsed time, immutable ballots, absent feed and reload OK", flush=True)

            # With no current feed, only the sealed round's quantity and
            # matching volume may be used. Switching recipients preserves drafts.
            prompt = q("#whale-prompts")
            block_prompt = q("#whale-block-prompts input")
            block_question = "직전 5분봉과 이번 5분봉의 BTC 블록을 비교해줘"
            q("#team-question").fill("작성 중인 질문")
            q("#team-agent").select_option("WHALE")
            expect(prompt).to_be_hidden()
            expect(q("#team-question")).to_have_value("작성 중인 질문")
            q("#team-question").fill("")
            expect(prompt).to_be_visible()
            expect(q("#chart-prompts")).to_be_hidden()
            expect(prompt.locator("input")).to_have_count(3)
            expect(block_prompt).to_be_hidden()
            assert prompt.locator("input").evaluate_all("xs=>xs.every(n=>n.offsetHeight>=44 && n.scrollWidth<=n.clientWidth+1)")
            prompt.locator("input").first.tap()
            expect(prompt).to_be_hidden()
            expect(q("#team-question")).to_have_value("5분봉 거래량 중 체결 표본 비중은?")
            sampled = command("#team-ask button", "consult")
            whale_reply = sampled["team"]["questions"][-1]
            whale_opinion = next(o for o in early["team"]["opinions"] if o["agent"] == "WHALE")
            assert whale_reply["reference"] == whale_opinion["opinion_id"]
            assert sampled["team"]["opinions"] == early["team"]["opinions"] and sampled["paper"] == early["paper"]
            assert "0.4590909%" in whale_reply["answer"] and "마감 전 수신" in whale_reply["answer"]
            page.reload()
            assert command(opener, "view")["team"] == sampled["team"]
            team.tap()
            expect(q("#team-questions")).to_contain_text("0.4590909%")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            print("WHALE closed volume share, no current tape, saved reply, unchanged ballot and reload OK")
            q("#team-agent").select_option("WHALE")
            prompt.locator('input[value="직전 5분봉과 체결 크기 비교"]').tap()
            expect(q("#team-question")).to_have_value("직전 5분봉과 이번 5분봉의 체결 크기 분포를 비교해줘.")
            held_pair = command("#team-ask button", "consult")
            pair_reply = held_pair["team"]["questions"][-1]
            assert "체결 크기 비교를 보류" in pair_reply["answer"] and "100건 이상" in pair_reply["answer"]
            assert pair_reply["reference"] == whale_opinion["opinion_id"]
            assert held_pair["team"]["opinions"] == early["team"]["opinions"] and held_pair["paper"] == early["paper"]
            expect(q("#team-questions")).to_contain_text("체결 크기 비교를 보류")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            print("WHALE adjacent-sample prompt held on missing prior tape, original ballot preserved OK")

            def export_prints():
                with page.expect_download() as download:
                    q("#team-export").tap()
                raw = download.value.path().read_bytes()
                assert not any(k in raw for k in (b'"rows"', b'"owner"', b'private-test-', b'excluded-block'))
                return {o["agent"]: o["metrics"]["prints"] for o in json.loads(raw)["opinions"]
                        if "prints" in o["metrics"]}

            assert export_prints() == expected

            def corrupt_sample(self, cookie, body):
                data = original(self, cookie, body)
                if body["action"] != "view":
                    return data
                proof = data["team"]["evidence"]["inputs"]["trades"]
                prints = {o["agent"]: o["metrics"]["prints"] for o in data["team"]["opinions"]
                          if "prints" in o["metrics"]}
                if corruption == "label":
                    proof["label"] = "Bybit 일반 체결 표본 100건"
                elif corruption == "id":
                    proof["id"] = "0"*64
                elif corruption == "clock":
                    prints["WHALE"]["provider_ms"] = prints["WHALE"]["last_ms"]-1
                    prints["FLOW"]["confirm_received_ms"] = close2+1000
                else:
                    # Neither a single confirmation field nor relabelling
                    # a fallback as an ordinary post-close sample is valid.
                    prints["WHALE"].pop("confirm_received_ms")
                    other = prints["FLOW"]
                    other["provider_ms"] = other.pop("confirm_provider_ms")
                    other["received_ms"] = other.pop("confirm_received_ms")
                return data

            for corruption in ("label", "id", "clock", "missing"):
                q("#desk-close").tap()
                with patch.object(Scheduler, "handle", new=corrupt_sample):
                    command(opener, "view")
                    team.tap()
                    expect(q("#desk-team .source-prints")).to_have_count(0)
                    expect(q("#risk-stop")).to_be_visible()
                    assert export_prints() == {}, corruption
            assert early["paper"] == updated["paper"] and not errors, errors
            # A rejected rate pair may explain a gap. Its rates must never
            # become a spread or overwrite a different meeting's evidence.
            macro = q("#team-sources [data-feed=macro]")
            notice = q("#team-rate-gap")
            dates = ("2024-12-31", "2024-12-30")
            gap = rates_at(close2, *dates)
            report["source_coverage"] = dict(close_ms=close2, collecting=False, macro="INVALID",
                                             rate_gap=dict(gap, spread_bps=8))
            page.reload()
            command(opener, "view")
            team.tap()
            expect(macro).to_contain_text("검증 실패")
            expect(notice).to_have_count(0)
            for date in dates:
                expect(q("#team-sources")).not_to_contain_text(date)
            expect(q("#risk-stop")).to_be_visible()
            report["source_coverage"]["rate_gap"] = gap
            page.reload()
            command(opener, "view")
            team.tap()
            expect(macro).to_contain_text("적용일 불일치")
            for phrase in ("뉴욕 기준", "EFFR "+dates[0], "SOFR "+dates[1], "다음 5분봉 마감 15초", "데이터 새로고침"):
                expect(notice).to_contain_text(phrase)
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            mismatch = command("#desk-research", "research")
            saved = mismatch["team"]
            row = next(o for o in saved["opinions"] if o["agent"] == "NOVA")
            proof = evidence(mismatch)["macro"]
            assert proof["id"] == row["input_ids"]["macro"] and proof["status"] == "UNAVAILABLE"
            assert all("macro" not in o["input_ids"] for o in saved["opinions"] if o["agent"] != "NOVA")
            assert not {"effr_pct", "sofr_pct", "spread_bps"}.intersection(row["metrics"])
            for date in dates:
                expect(q("#evidence-rows [data-agent=NOVA]")).to_contain_text(date)
            panel.locator("summary").tap()
            # Another live receipt appears before the direct question.
            changed = ("2024-12-28", "2024-12-27")
            report["source_coverage"]["rate_gap"] = rates_at(close2, *changed)
            page.reload()
            assert command(opener, "view")["team"] == saved
            team.tap()
            nova.locator("summary").tap()
            expect(nova.locator(".desk-verdict")).to_contain_text("금리 적용일")
            expect(nova.locator(".source-rates")).to_have_count(0)
            for date in changed:
                expect(notice).to_contain_text(date)
                expect(nova).not_to_contain_text(date)
            q("#team-agent").select_option("NOVA")
            q("#team-question").fill(questions["NOVA"])
            direct = command("#team-ask button", "consult")["team"]["questions"][-1]
            assert direct["reference"] == row["opinion_id"]
            for date in dates:
                expect(nova).to_contain_text(date)
                expect(q("#team-questions")).to_contain_text(date)
            newer = command("#desk-research", "research")
            assert newer["team"]["seq"] > saved["seq"]
            q("#brief-open").tap()
            q("#brief-round").select_option(str(saved["seq"]))
            previous = ask(row, saved["seq"])
            for date in dates:
                expect(latest).to_contain_text(date)
            for phrase in (*changed, "4.14%", "4.22%", "8 bp", "8bp"):
                assert phrase not in direct["answer"]
                expect(latest).not_to_contain_text(phrase)
            assert previous["paper"] == early["paper"] and not errors, errors
            # Synthetic daily rates for the existing test clock. The US
            # Treasury comparison remains usable during a NY Fed date gap.
            raw = treasury_feed("2025-01-01", "2025-01-01T12:09:57Z")
            receipt = analysis_treasury.parse(raw.replace(b"4.85", b"4.32").replace(b"5.07", b"4.20"),
                                              close2+7620)
            report.update(sources={"treasury": receipt})
            report["source_coverage"]["treasury"] = "READY"
            feed = q("#team-sources [data-feed=treasury]")
            curve = nova.locator(".source-treasury")
            page.reload()
            command(opener, "view")
            team.tap()
            expect(feed).to_have_text("미국 국채 2년·10년 · 수신 완료")
            expect(macro).to_contain_text("적용일 불일치")
            expect(curve).to_have_count(0)
            active = command("#desk-research", "research")
            proof = evidence(active)
            assert proof["treasury"]["count"] == 2 and proof["treasury"]["status"] == "READY"
            assert proof["macro"]["status"] == "UNAVAILABLE"
            expect(q("#evidence-rows [data-input=treasury]")).to_have_count(1)
            expected = dict(receipt, slope_bps=-12.)
            for item in active["team"]["opinions"]:
                assert ("treasury" in item["input_ids"]) == ("treasury" in item["metrics"]) == (item["agent"] == "NOVA")
            row = next(item for item in active["team"]["opinions"] if item["agent"] == "NOVA")
            assert row["family"] == "MACRO" and row["status"] == "PARTIAL" and row["direction"] == "WAIT"
            assert row["input_ids"]["treasury"] == proof["treasury"]["id"] and row["metrics"]["treasury"] == expected
            assert "spread_bps" not in row["metrics"]
            line = q("#evidence-rows [data-agent=NOVA] [data-input=treasury]")
            expect(line).to_contain_text(proof["treasury"]["label"])
            expect(line).to_contain_text(row["input_ids"]["treasury"][:12])
            panel.locator("summary").tap()
            nova.locator("summary").tap()
            expect(curve).to_be_visible()
            expect(nova.locator(".source-rates")).to_have_count(0)
            for value in ("미국 재무부", "2025-01-01 뉴욕 기준", "4.32%", "4.20%", "10년물 − 2년물",
                          "-12 bp", "장단기 역전", "21:09:57.000 KST", "21:10:07.620 KST", "실제 발표 시각"):
                expect(curve).to_contain_text(value)
            measured(curve, "treasury", dict(two_pct=4.32, ten_pct=4.2, slope_bps=-12),
                     two_pct="%", ten_pct="%", slope_bps="bp")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            reviewed = command("#desk-review", "review")
            assert any(t["speaker"] == "DEVIL" and t["target"] == "NOVA" and
                       t["reference"] == row["opinion_id"] and "-12bp" in t["text"]
                       for t in reviewed["team"]["review"]["exchanges"])
            # Change only the next meeting's feed at the same market close.
            # A newly available +22 bp curve cannot replace NOVA's saved -12 bp.
            warning = q("#team-treasury-error")
            history_note = q("#team-treasury-history")
            # The dashboard clock is January 1 in New York. This is a fresh
            # request for December's XML, not a cached response from that month.
            prior_curve = analysis_treasury.parse_previous(
                treasury_feed("2024-12-31", "2024-12-31T20:47:00Z"), close2+8000)
            recovered = analysis_treasury.parse(raw, close2+9000)
            invalid = (dict(prior_curve, source="OTHER"), dict(prior_curve, date="2024-12-26"),
                       dict(prior_curve, received_ms=close2-1), dict(prior_curve, received_ms=close2+10001),
                       dict(prior_curve, updated_ms=close2+8001), dict(prior_curve, updated_ms=close2-2*86400000),
                       dict(prior_curve, two_pct="4.85"), dict(prior_curve, slope_bps=22), recovered)
            for state, reason, label, prior in (
                    ("FAILED", None, "수집 실패", None),
                    ("FAILED", "HTTP_404", "수집 실패", None),
                    ("FAILED", "HTTP_404", "수집 실패", prior_curve),
                    ("READY", None, "수신 완료", None),
                    ("READY", "HTTP_404", "수신 완료", prior_curve),
                    ("FAILED", None, "수집 실패", prior_curve),
                    *(("FAILED", "HTTP_404", "수집 실패", item) for item in invalid),
                    ("FAILED", "HTTP_404", "수집 실패", prior_curve),
                    ("EMPTY", "HTTP_404", "이번 달 자료 없음", prior_curve),
                    ("FAILED", "HTTP_503", "수집 실패", prior_curve)):
                live = dict(close_ms=close2, collecting=False, treasury=state)
                if reason:
                    live["treasury_error"] = reason
                if prior:
                    live["treasury_history"] = prior
                report.update(sources={"treasury": recovered} if state == "READY" else {}, source_coverage=live)
                expect(q("#refresh")).to_be_enabled()
                with page.expect_response(lambda r: r.url.endswith("/api/analysis")) as reply:
                    q("#refresh").evaluate("button=>button.click()")
                assert reply.value.ok and reply.value.json()["source_coverage"] == live
                # Consecutive malformed responses have the same failure label.
                # Wait for the new render before testing that the note is absent.
                expect(q("#refresh")).to_be_enabled()
                expect(feed).to_have_text("미국 국채 2년·10년 · " + label)
                if state == "FAILED" and reason == "HTTP_404":
                    expect(warning).to_be_visible()
                    for phrase in ("HTTP 404", "다음 5분봉", "데이터 새로고침"):
                        expect(warning).to_contain_text(phrase)
                    assert warning.evaluate("n=>n.scrollWidth<=n.clientWidth")
                else:
                    expect(warning).to_have_count(0)
                if state == "FAILED" and reason == "HTTP_404" and prior is prior_curve:
                    expect(history_note).to_be_visible()
                    for phrase in ("전월 참고용", "2024-12-31", "2년물 4.85%", "10년물 5.07%", "회의 입력 제외"):
                        expect(history_note).to_contain_text(phrase)
                    assert history_note.evaluate("n=>n.scrollWidth<=n.clientWidth")
                else:
                    expect(history_note).to_have_count(0)
                    expect(q("#team-sources")).not_to_contain_text("4.85%")
                expect(curve).to_contain_text("-12 bp")
                expect(curve).not_to_contain_text("4.85%")
                assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            print("NOVA Treasury HTTP 404, recovery, stale error exclusion and frozen curve OK", flush=True)
            report.update(sources={}, source_coverage=dict(close_ms=close2, collecting=False, treasury="EMPTY"))
            page.reload()
            assert command(opener, "view")["team"] == reviewed["team"]
            team.tap()
            expect(feed).to_contain_text("이번 달 자료 없음")
            expect(curve).to_have_count(1)
            q("#team-agent").select_option("NOVA")
            q("#team-question").fill("미국 국채 2년물과 10년물 차이 알려줘")
            answered = command("#team-ask button", "consult")
            direct = answered["team"]["questions"][-1]
            assert direct["reference"] == row["opinion_id"]
            for fact in row["evidence"][-2:]:
                assert fact in direct["answer"]
                expect(q("#team-questions")).to_contain_text(fact)

            def export_metrics(name):
                with page.expect_download() as download:
                    q("#team-export").tap()
                doc = json.loads(download.value.path().read_bytes())
                return next(o["metrics"] for o in doc["opinions"] if o["agent"] == name)

            exported = export_metrics("NOVA")
            assert exported["treasury"] == expected and "spread_bps" not in exported

            # The page was reloaded with supplementary feeds unavailable.
            # All consultations must cite the frozen CHART opinion.
            chart = next(o for o in answered["team"]["opinions"] if o["agent"] == "CHART")
            change = chart["metrics"]["change_4h_pct"]
            prompts = q("#chart-prompts")
            expect(prompts).to_be_hidden()
            q("#team-question").fill("작성 중인 질문")
            q("#team-agent").select_option("CHART")
            expect(q("#team-question")).to_have_value("작성 중인 질문")
            expect(prompts).to_be_hidden()
            q("#team-question").fill("")
            # Drafting a question must not auto-submit an opinion or replace
            # a draft, and every shortcut remains reachable on a phone.
            for i,study in enumerate(("추세선과 돌파 실패", "MACD와 ADX", "볼린저밴드와 VWAP", "시가 대비 종가 변화율"), 2):
                expect(prompts).to_be_visible()
                assert prompts.locator("input").evaluate_all("""nodes=>nodes.length===8 && nodes.every(n=>
                    n.getBoundingClientRect().height>=44 && n.scrollWidth<=n.clientWidth)""")
                prompts.locator("input").nth(i).tap()
                expect(q("#team-question")).to_have_value(f"BTC 5분봉 {study} 알려줘")
                expect(prompts).to_be_hidden()
                posted = command("#team-ask button", "consult")
                entry = posted["team"]["questions"][-1]
                assert entry["reference"] == chart["opinion_id"] and posted["team"]["opinions"] == answered["team"]["opinions"]
                assert posted["team"]["review"] == reviewed["team"]["review"] and posted["paper"] == answered["paper"]
                message = entry["answer"].removesuffix(" 의견 ID " + chart["opinion_id"])
                label = ("선형회귀 추세선", "MACD(12,26)", "VWAP 근삿값", "시가 대비 종가 변화율은")[i-2]
                assert label in message
                body = q("#team-questions .desk-speech p").last
                expect(body).to_contain_text(label)
                assert body.text_content() == message
                numbers = body.locator(".answer-amount")
                assert numbers.evaluate_all("xs=>xs.length>=2 && xs.every(n=>n.scrollWidth<=n.clientWidth && "
                                            "n.clientHeight<=parseFloat(getComputedStyle(n).lineHeight)+1)")
                if i == 2:
                    assert any(t.endswith(" USDT/봉") for t in numbers.all_text_contents())
            print("CHART 5m trend, breakout, MACD, ADX, bands, VWAP and return, frozen opinions OK")
            # A rising test market advances 0.10 each 5m with a high 0.02
            # above the last close. TR includes the gap to the previous close.
            for i, (interval, atr) in enumerate((("15분봉", "0.32"), ("1시간봉", "1.22"))):
                expect(prompts).to_be_visible()
                assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                chip = prompts.locator("input").nth(i)
                chip.tap()
                expect(q("#team-question")).to_have_value(interval+" RSI와 ATR 알려줘")
                expect(prompts).to_be_hidden()
                saved = command("#team-ask button", "consult")
                direct = saved["team"]["questions"][-1]
                assert direct["reference"] == chart["opinion_id"] and "RSI(14) 100" in direct["answer"]
                assert f"ATR(14) {atr} USDT" in direct["answer"] and interval in direct["answer"]
                assert saved["team"]["review"] == reviewed["team"]["review"] and saved["paper"] == answered["paper"]
                expect(q("#team-questions")).to_contain_text(f"ATR(14) {atr} USDT")
                body = q("#team-questions .desk-speech p").last
                assert body.text_content() == direct["answer"].removesuffix(" 의견 ID " + chart["opinion_id"])
                units = body.locator(".answer-amount")
                stamp, strength, distance = units.all_text_contents()
                assert stamp.endswith(" KST") and ":" in stamp
                assert strength == "RSI(14) 100" and distance == f"ATR(14) {atr} USDT"
                assert units.evaluate_all("xs=>xs.every(n=>n.scrollWidth<=n.clientWidth && "
                                          "n.clientHeight<=parseFloat(getComputedStyle(n).lineHeight)+1)")
            for prompt, fragment in (("CHART 4시간봉 변화율 알려줘", f"시가 대비 종가 변화율은 {change:+.8g}%"),
                                     ("CHART 일봉 RSI 알려줘", "기본 지표는 5분봉 기준입니다")):
                q("#team-agent").select_option("CHART")
                q("#team-question").fill(prompt)
                saved = command("#team-ask button", "consult")
                direct = saved["team"]["questions"][-1]
                assert direct["reference"] == chart["opinion_id"] and fragment in direct["answer"]
                assert saved["team"]["review"] == reviewed["team"]["review"] and saved["paper"] == answered["paper"]
                expect(q("#team-questions")).to_contain_text(fragment)
            page.reload()
            assert command(opener, "view")["team"] == saved["team"]
            team.tap()
            expect(q("#team-questions")).to_contain_text("KST 마감")
            expect(q("#team-questions")).to_contain_text(fragment)
            for value in ("0.32", "1.22"):
                expect(q("#team-questions")).to_contain_text(f"ATR(14) {value} USDT")
            print("CHART frozen 15m and hourly RSI/ATR, drafts, verdict and reload OK")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            print("CHART closed four-hour candle and unavailable daily RSI, consultation and reload OK")

            # Verify the two averages from the raw closes independently of CHART.
            # Require a whole UTC bucket at both ends of the 15-minute series.
            bars = report["market"]["bars"]
            q("#team-agent").select_option("CHART")
            for i, minutes in enumerate((5, 15), 6):
                closes = [bar["close"] for j, bar in enumerate(bars)
                          if j >= minutes//5-1 and (bar["timestamp_ms"]+300000) % (minutes*60000) == 0]
                assert len(closes) >= 50
                expect(prompts).to_be_visible()
                prompts.locator("input").nth(i).tap()
                assert q("#team-question").input_value().startswith(f"{minutes}분봉 ")
                saved = command("#team-ask button", "consult")
                direct = saved["team"]["questions"][-1]
                assert direct["reference"] == chart["opinion_id"]
                assert saved["team"]["opinions"] == answered["team"]["opinions"]
                assert saved["team"]["review"] == reviewed["team"]["review"] and saved["paper"] == answered["paper"]
                amounts = q("#team-questions .desk-speech p").last.locator(".answer-amount")
                for span in (20, 50):
                    expected_sma = f"SMA({span}) {sum(closes[-span:])/span:.10g} USDT"
                    assert expected_sma in direct["answer"] and expected_sma in amounts.all_text_contents()
                assert amounts.evaluate_all("xs=>xs.every(n=>n.scrollWidth<=n.clientWidth && "
                                            "n.clientHeight<=parseFloat(getComputedStyle(n).lineHeight)+1)")
            page.reload()
            assert command(opener, "view")["team"] == saved["team"]
            team.tap()
            expect(q("#team-questions")).to_contain_text(expected_sma)
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            print("CHART 5m and 15m SMA, stored opinion and reload OK")

            def damaged_curve(self, cookie, body):
                data = original(self, cookie, body)
                if body["action"] == "view":
                    proof = data["team"]["evidence"]["inputs"]["treasury"]
                    nova = next(o for o in data["team"]["opinions"] if o["agent"] == "NOVA")
                    item = nova["metrics"]["treasury"]
                    if damage == "id":
                        proof["id"] = "0"*64
                    elif damage == "month":
                        # Within five calendar days but outside the NY query month.
                        item["date"] = "2024-12-31"
                        proof["label"] = proof["label"].replace("2025-01-01", item["date"])
                    elif damage == "future":
                        item["received_ms"] = nova["asof_ms"]+1
                    elif damage == "stale":
                        item["received_ms"] = item["updated_ms"] = close2-7200000
                    else:
                        item["slope_bps"] *= -1
                return data

            with patch.object(Scheduler, "handle", new=damaged_curve):
                for damage in ("slope", "id", "month", "future", "stale"):
                    q("#desk-close").tap()
                    command(opener, "view")
                    team.tap()
                    expect(curve).to_have_count(0)
                    expect(nova).to_contain_text("저장된 근거를 대조할 수 없습니다")
                    expect(q("#risk-stop")).to_be_visible()
                    assert "treasury" not in export_metrics("NOVA"), damage
            assert answered["paper"] == previous["paper"] and not errors, errors
            print("NOVA Treasury curve during NY Fed date mismatch, saved question, export and tamper guards OK")
            print("NOVA separate NY Fed dates, malformed receipt, frozen direct and older questions OK")

            # Only a new meeting may use these BLS releases and ECB observations.
            releases = bls_sources(close2)
            assert releases["cpi"]["previous_period"] == "2024-10"
            assert releases["cpi"]["previous_monthly_sa_pct"] == 0.4
            comparison = "2024-10 전월비 +0.4% · 전월비 차이 -0.5%p"
            policy = policy_receipt(close2+9000)
            policy_card = nova.locator(".source-policy")
            policy_prompts = q("#policy-prompts")
            fx = fx_receipt(close2+9000)
            nova_sources = dict(releases, fx=fx, ecb_policy=policy)
            fx_card = nova.locator(".source-fx")
            fx_prompts = q("#fx-prompts")
            chain = chain_receipt(close2+9000)
            tape = confirmed_sample(close2, report["market"]["bars"][-1]["close"])
            report.update(sources=dict(nova_sources, onchain=chain, trades=tape), source_coverage=dict(
                close_ms=close2, collecting=False, cpi="READY", empsit="READY", fx="READY", ecb_policy="READY",
                treasury="FAILED", treasury_error="HTTP_404", treasury_history=prior_curve,
                onchain="READY", trades="READY", trades_origin="PRE_CLOSE"))
            page.reload()
            command(opener, "view")
            team.tap()
            expect(q("#team-sources [data-feed=ecb_policy]")).to_have_text("ECB 정책금리 · 수신 완료")
            expect(policy_card).to_have_count(0)
            expect(q("#team-sources [data-feed=fx]")).to_have_text("ECB 원달러 기준환율 · 수신 완료")
            expect(fx_card).to_have_count(0)
            q("#team-agent").select_option("NOVA")
            expect(fx_prompts).to_be_hidden()
            expect(policy_prompts).to_be_hidden()
            expect(q("#team-sources [data-feed=cpi]")).to_have_text("미국 CPI-U · 수신 완료")
            expect(q("#team-sources [data-feed=empsit]")).to_have_text("미국 고용 · 수신 완료")
            expect(nova.locator(".source-bls")).to_have_count(0)
            chain_card = whale.locator(".source-onchain")
            expect(q("#team-sources [data-feed=onchain]")).to_contain_text("수신 완료")
            expect(chain_card).to_have_count(0)
            q("#team-agent").select_option("WHALE")
            expect(block_prompt).to_be_hidden()
            expect(history_note).to_be_visible()
            meeting = command("#desk-research", "research")
            proof = evidence(meeting)
            row = next(o for o in meeting["team"]["opinions"] if o["agent"] == "NOVA")
            for key in ("treasury", "treasury_history"):
                assert key not in proof and key not in row["input_ids"] and key not in row["metrics"]
            expect(curve).to_have_count(0)
            expect(nova).not_to_contain_text("4.85%")
            print("Treasury prior-month 404 reference, tamper guards and new meeting exclusion OK", flush=True)
            for key, release in nova_sources.items():
                assert proof[key]["id"] == row["input_ids"][key] and proof[key]["count"] == (3 if key == "cpi" else 2)
                assert proof[key]["status"] == "READY" and row["metrics"][key] == release
                expect(q(f"#evidence-rows [data-input={key}]")).to_have_count(1)
            panel.locator("summary").tap()
            nova.locator("summary").tap()
            expect(policy_card).to_be_visible()
            for text in ("유럽중앙은행 (ECB) · 정책금리", "적용일 · 2024-09-18 → 2024-12-18", "직전 변경 대비",
                         "예금금리", "주요 재융자금리", "한계대출금리", "2025-01-01 21:10:09.000 KST"):
                expect(policy_card).to_contain_text(text)
            measured(policy_card, "policy", dict(deposit=2.75, refinancing=2.90, lending=3.15),
                     deposit="%", refinancing="%", lending="%")
            for key in ("deposit", "refinancing", "lending"):
                expect(policy_card.locator(f"dd[data-policy={key}]")).to_have_text(policy["current"][key]+"%")
                expect(policy_card).to_contain_text("직전 "+policy["previous"][key]+"%")
                expect(policy_card.locator(f"[data-bp={key}]")).to_have_text("+25bp")
            expect(fx_card).to_be_visible()
            for text in ("유럽중앙은행 (ECB)", "1 USD", "2024-12-30", "2024-12-31", "1 EUR = 1.0597 USD = 1413 KRW",
                         "1 EUR = 1.0585 USD = 1406.06 KRW", "직전 고시 대비", "2025-01-01 21:10:09.000 KST", "실시간 거래"):
                expect(fx_card).to_contain_text(text)
            measured(fx_card, "fx", dict(previous=1333.3962, current=1328.3514, change=-0.3783),
                     previous="원", current="원", change="%")
            cpi, jobs = nova.locator(".source-cpi"), nova.locator(".source-empsit")
            for card in (cpi, jobs):
                expect(card).to_be_visible()
                expect(card).to_contain_text("2024-11")
                expect(card).to_contain_text("2025-01-01 21:10:09.000 KST")
            measured(cpi, "bls", dict(monthly_sa_pct=-0.1, yearly_nsa_pct=3.7, previous_monthly_sa_pct=0.4,
                                     monthly_sa_change_pp=-0.5), monthly_sa_pct="%", yearly_nsa_pct="%",
                     previous_monthly_sa_pct="%", monthly_sa_change_pp="%p")
            expect(cpi).to_contain_text("2024-10 전월비")
            expect(cpi.locator("[data-bls=previous_monthly_sa_pct]")).to_have_text("+0.4%")
            expect(cpi.locator("[data-bls=monthly_sa_change_pp]")).to_have_text("-0.5%p")
            expect(cpi).to_contain_text("퍼센트포인트")
            expect(jobs.locator("[data-bls=monthly_sa_change_pp]")).to_have_count(0)
            measured(jobs, "bls", dict(nonfarm_change=-6000, unemployment_pct=4), nonfarm_change="명", unemployment_pct="%")
            expect(cpi).to_contain_text("2025-01-13 22:30:00.000 KST")
            expect(jobs).to_contain_text("2025-01-08 22:30:00.000 KST")
            block_row = next(o for o in meeting["team"]["opinions"] if o["agent"] == "WHALE")
            assert proof["onchain"]["id"] == block_row["input_ids"]["onchain"]
            assert block_row["metrics"]["onchain"] == chain
            whale.locator("summary").tap()
            expect(whale.locator(".source-prints")).to_be_visible()
            expect(chain_card).to_be_visible()
            for text in ("mempool.space", "899995~900000", "21:10:09.000 KST", "거스름돈"):
                expect(chain_card).to_contain_text(text)
            totals = {k: sum(b[k] for b in chain["blocks"]) for k in ("tx_count", "fees_sat", "output_sat")}
            measured(chain_card, "onchain", totals, tx_count="건", fees_sat="sat", output_sat="sat")
            reviewed = command("#desk-review", "review")
            assert any(t["speaker"] == "DEVIL" and t["target"] == "NOVA" and t["reference"] == row["opinion_id"]
                       and "CPI-U" in t["text"] and comparison in t["text"] and "-6,000명" in t["text"]
                       for t in reviewed["team"]["review"]["exchanges"])
            assert any(t["speaker"] == "DEVIL" and t["target"] == "NOVA" and t["reference"] == row["opinion_id"]
                       and all(s in t["text"] for s in ("1 USD = 1328.3514 KRW", "-0.3783%", "달러지수"))
                       for t in reviewed["team"]["review"]["exchanges"])
            assert any(t["speaker"] == "DEVIL" and t["target"] == "NOVA" and t["reference"] == row["opinion_id"]
                       and all(s in t["text"] for s in ("ECB 적용일 2024-12-18", "예금금리 2.75%", "주요 재융자 +25bp",
                                                        "한계대출 +25bp", "달러지수"))
                       for t in reviewed["team"]["review"]["exchanges"])
            fact = block_row["evidence"][-1]
            assert any(t["speaker"] == "DEVIL" and t["target"] == "WHALE" and fact in t["text"]
                       and t["reference"] == block_row["opinion_id"] for t in reviewed["team"]["review"]["exchanges"])
            report.update(sources={}, source_coverage=dict(close_ms=close2, collecting=False, ecb_policy="EXPIRED",
                                                          cpi="EXPIRED", empsit="INVALID", fx="EXPIRED", onchain="EXPIRED"))
            page.reload()
            assert command(opener, "view")["team"] == reviewed["team"]
            team.tap()
            expect(q("#team-sources [data-feed=cpi]")).to_contain_text("자료 만료")
            expect(q("#team-sources [data-feed=empsit]")).to_contain_text("검증 실패")
            expect(q("#team-bls-gap")).to_contain_text("데이터 새로고침")
            expect(q("#team-sources [data-feed=fx]")).to_contain_text("자료 만료")
            expect(q("#team-fx-gap")).to_contain_text("데이터 새로고침")
            expect(q("#team-sources [data-feed=ecb_policy]")).to_contain_text("자료 만료")
            expect(q("#team-policy-gap")).to_contain_text("데이터 새로고침")
            expect(policy_card).to_have_count(1)
            expect(fx_card).to_have_count(1)
            expect(q("#team-sources [data-feed=onchain]")).to_contain_text("자료 만료")
            q("#team-agent").select_option("WHALE")
            expect(fx_prompts).to_be_hidden()
            expect(policy_prompts).to_be_hidden()
            q('#whale-prompts input[value="BTC 블록 집계"]').tap()
            expect(q("#team-question")).to_have_value("BTC 블록 집계")
            block_answer = command("#team-ask button", "consult")["team"]["questions"][-1]
            assert fact in block_answer["answer"] and block_answer["reference"] == block_row["opinion_id"]
            expect(q("#team-questions")).to_contain_text(fact)
            # A valid current receipt makes comparison available, even if
            # the server has no corresponding sample at the previous close.
            expect(block_prompt).to_be_visible()
            expect(block_prompt).to_have_value(block_question)
            assert block_prompt.evaluate("n=>n.offsetHeight>=44 && n.scrollWidth<=n.clientWidth+1")
            expect(q("#team-count")).to_have_text("1/12")
            block_prompt.tap()
            expect(q("#team-question")).to_have_value(block_question)
            expect(block_prompt).to_be_hidden()
            expect(q("#team-count")).to_have_text("1/12")
            held = command("#team-ask button", "consult")
            held_block = held["team"]["questions"][-1]
            held_reason = "직전 5분봉과 이번 5분봉의 BTC 블록 비교를 보류합니다."
            assert held_block["reference"] == block_row["opinion_id"] and held_reason in held_block["answer"]
            assert held_block["question"] == block_question and "새로 관측한 블록" not in held_block["answer"]
            assert held["team"]["opinions"] == meeting["team"]["opinions"] and held["team"]["review"] == reviewed["team"]["review"]
            assert held["team"]["questions"][0] == block_answer and held["paper"] == previous["paper"]
            expect(q("#team-questions .desk-speech").last).to_contain_text(held_reason)
            expect(q("#team-count")).to_have_text("2/12")
            q("#team-agent").select_option("NOVA")
            expect(block_prompt).to_be_hidden()
            prompts = q("#nova-prompts")
            for label, snippet in (("미국 CPI", "전월 대비 -0.1%"), ("비농업 고용·실업률", "실업률 4.0%"),
                                   ("다음 BLS 발표 일정", "다음 발표 예정 2025-01-08")):
                expect(prompts).to_be_visible()
                assert prompts.locator("input").evaluate_all(
                    "xs=>xs.length===3 && xs.every(n=>n.offsetHeight>=44 && n.scrollWidth<=n.clientWidth+1)")
                prompts.locator(f'input[value="{label}"]').tap()
                expect(q("#team-question")).to_have_value(label)
                expect(prompts).to_be_hidden()
                reply = command("#team-ask button", "consult")
                message = reply["team"]["questions"][-1]
                assert message["reference"] == row["opinion_id"] and snippet in message["answer"]
                assert reply["team"]["opinions"] == meeting["team"]["opinions"]
                assert reply["team"]["review"] == reviewed["team"]["review"] and reply["paper"] == previous["paper"]
                expect(q("#team-questions")).to_contain_text(snippet)
            compare_question = "미국 CPI 전월비를 직전 달과 비교해줘"
            q("#team-question").fill(compare_question)
            reply = command("#team-ask button", "consult")
            message = reply["team"]["questions"][-1]
            assert message["question"] == compare_question and message["reference"] == row["opinion_id"]
            assert comparison in message["answer"] and "전월 대비 -0.1%" in message["answer"]
            assert reply["team"]["opinions"] == meeting["team"]["opinions"]
            assert reply["team"]["review"] == reviewed["team"]["review"] and reply["paper"] == previous["paper"]
            expect(q("#team-questions .desk-speech").last).to_contain_text(comparison)
            fx_answer = ("ECB 2024-12-30", "1333.3962 KRW", "ECB 2024-12-31", "1328.3514 KRW", "-0.3783%")
            policy_answer = ("ECB 적용일 2024-09-18", "예금금리 2.50%", "ECB 적용일 2024-12-18", "예금금리 2.75%",
                             "주요 재융자금리 2.90%", "한계대출금리 3.15%", "예금 +25bp", "주요 재융자 +25bp", "한계대출 +25bp")
            for group, label, facts, unrelated in (
                (fx_prompts, "원달러 기준환율", fx_answer, "ECB 적용일"),
                (fx_prompts, "직전 고시 대비 원달러 변화율", fx_answer, "ECB 적용일"),
                (policy_prompts, "ECB 정책금리", policy_answer, "1328.3514 KRW"),
                (policy_prompts, "직전 변경 대비 ECB 금리 차이", policy_answer, "1328.3514 KRW"),
            ):
                expect(group).to_be_visible()
                assert group.locator("input").evaluate_all(
                    "xs=>xs.length===2 && xs.every(n=>n.offsetHeight>=44 && n.scrollWidth<=n.clientWidth+1)")
                group.locator(f'input[value="{label}"]').tap()
                expect(q("#team-question")).to_have_value(label)
                expect(fx_prompts).to_be_hidden()
                expect(policy_prompts).to_be_hidden()
                reply = command("#team-ask button", "consult")
                message = reply["team"]["questions"][-1]
                assert message["reference"] == row["opinion_id"]
                assert all(s in message["answer"] for s in (*facts, "21:10:09.000 KST"))
                assert unrelated not in message["answer"] and "CPI-U" not in message["answer"]
                assert reply["team"]["opinions"] == meeting["team"]["opinions"]
                assert reply["team"]["review"] == reviewed["team"]["review"] and reply["paper"] == previous["paper"]
                expect(q("#team-questions")).to_contain_text(facts[-1])
            page.reload()
            assert command(opener, "view")["team"] == reply["team"]
            team.tap()
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            exported = export_metrics("NOVA")
            assert all(exported[k] == r for k, r in releases.items())
            assert exported["fx"] == fx and exported["ecb_policy"] == policy
            expect(q("#team-questions")).to_contain_text("1328.3514 KRW")
            expect(q("#team-questions")).to_contain_text("예금 +25bp")
            expect(q("#team-count")).to_have_text("10/12")
            expect(q("#team-questions .desk-speech").nth(5)).to_contain_text(comparison)
            expect(cpi.locator("[data-bls=monthly_sa_change_pp]")).to_have_text("-0.5%p")
            expect(q("#team-questions .desk-speech").nth(1)).to_contain_text(held_reason)
            expect(q("#team-questions .desk-speech").nth(1)).to_contain_text(block_question)
            q("#team-agent").select_option("WHALE")
            expect(block_prompt).to_be_visible()
            expect(q("#team-question")).to_have_value("")

            expect(q("#team-questions")).to_contain_text(fact)
            exported = export_metrics("WHALE")
            assert exported["onchain"] == dict(totals, source="MEMPOOL", first_height=899995, last_height=900000,
                                               received_ms=close2+9000)
            assert exported["prints"] == block_row["metrics"]["prints"]

            def damaged_sources(self, cookie, body):
                data = original(self, cookie, body)
                if body["action"] == "view":
                    item = next(o for o in data["team"]["opinions"] if o["agent"] == "NOVA")
                    # Policy, FX and one shared BLS counter end this saved opinion.
                    if damage == "swap":
                        lines = item["evidence"]
                        lines[-10:-4] = lines[-7:-4] + lines[-10:-7]
                        return data
                    if damage == "remove_policy":
                        del item["counter"][-3]
                        return data
                    if damage in ("replace_policy", "replace_fx"):
                        item["counter"][-3 if damage == "replace_policy" else -2] = item["counter"][-1]
                        return data
                    metrics = item["metrics"]
                    if damage == "gap":
                        # Even a matching line cannot justify comparing non-adjacent months.
                        metrics["cpi"]["previous_period"] = "2024-09"
                        item["evidence"] = [s.replace("2024-10 전월비", "2024-09 전월비") for s in item["evidence"]]
                        return data
                    if damage == "precision":
                        metrics["cpi"]["previous_monthly_sa_pct"] = 0.41  # same displayed tenths
                        return data
                    if damage == "incomplete":
                        del metrics["cpi"]["previous_monthly_sa_pct"]
                        return data
                    if damage == "count":
                        data["team"]["evidence"]["inputs"]["cpi"]["count"] = 2
                        return data
                    if damage == "difference":
                        item["evidence"] = [s.replace("-0.5%p", "+0.5%p") for s in item["evidence"]]
                        return data
                    if damage == "jobs":
                        metrics["empsit"].update(previous_period="2024-10", previous_monthly_sa_pct=0.4)
                        return data
                    metrics["ecb_policy"]["current"]["deposit"] = "2.74"
                    metrics["fx"]["current"]["krw"] = "1407"
                    metrics["cpi"]["monthly_sa_pct"] = 0.1
                    metrics["empsit"]["received_ms"] = close2+11000
                    blocks = next(o["metrics"]["onchain"]["blocks"] for o in data["team"]["opinions"]
                                  if o["agent"] == "WHALE")
                    blocks[1]["fees_sat"] += 1
                return data

            q("#desk-close").tap()
            damage = "metrics"
            with patch.object(Scheduler, "handle", new=damaged_sources):
                command(opener, "view")
                team.tap()
                expect(nova.locator(".source-bls")).to_have_count(0)
                expect(q("#risk-stop")).to_be_visible()
                expect(fx_card).to_have_count(0)
                q("#team-agent").select_option("NOVA")
                expect(fx_prompts).to_be_hidden()
                expect(policy_card).to_have_count(0)
                expect(policy_prompts).to_be_hidden()
                assert not nova_sources.keys() & export_metrics("NOVA").keys()
                expect(chain_card).to_have_count(0)
                q("#team-agent").select_option("WHALE")
                expect(block_prompt).to_be_hidden()
                assert export_metrics("WHALE") == {"prints": block_row["metrics"]["prints"]}
                for damage in ("gap", "precision", "incomplete", "count", "difference", "jobs"):
                    q("#desk-close").tap()
                    command(opener, "view")
                    team.tap()
                    expect(cpi).to_have_count(int(damage == "jobs"))
                    expect(jobs).to_have_count(int(damage != "jobs"))
                    expect(q("#risk-stop")).to_be_visible()
                    saved_nova = export_metrics("NOVA")
                    missing = "empsit" if damage == "jobs" else "cpi"
                    assert missing not in saved_nova
                    assert all(saved_nova.get(k) == v for k, v in nova_sources.items() if k != missing)
                for damage, rejected in (("swap", {"ecb_policy", "fx"}), ("remove_policy", {"ecb_policy"}),
                                         ("replace_policy", {"ecb_policy"}), ("replace_fx", {"fx"})):
                    q("#desk-close").tap()
                    command(opener, "view")
                    team.tap()
                    expect(nova.locator(".source-bls")).to_have_count(2)
                    expect(q("#risk-stop")).to_be_visible()
                    saved_nova = export_metrics("NOVA")
                    assert all(saved_nova.get(k) == v for k, v in releases.items())
                    q("#team-agent").select_option("NOVA")
                    for key, card, drafts in (("fx", fx_card, fx_prompts), ("ecb_policy", policy_card, policy_prompts)):
                        expected = key not in rejected
                        expect(card).to_have_count(int(expected))
                        assert drafts.is_visible() == expected
                        assert saved_nova.get(key) == (nova_sources[key] if expected else None), (damage, key)
            assert not errors, errors

            def broken_optional_link(self, cookie, body):
                data = original(self, cookie, body)
                if body["action"] == "view":
                    inputs = data["team"]["evidence"]["inputs"]
                    if damage.startswith("opinion_"):
                        role = "WHALE" if broken == "onchain" else "NOVA"
                        ids = next(o["input_ids"] for o in data["team"]["opinions"] if o["agent"] == role)
                        if damage == "opinion_missing":
                            del ids[broken]
                        else:
                            ids[broken] = None if damage == "opinion_null" else "bad"
                    elif damage == "missing":
                        del inputs[broken]
                    else:
                        inputs[broken]["id"] = "0"*64
                return data

            with patch.object(Scheduler, "handle", new=broken_optional_link):
                damage_types = ("missing", "id", "opinion_missing", "opinion_null", "opinion_invalid")
                for broken, damage in product(("onchain", "fx", "ecb_policy"), damage_types):
                    q("#desk-close").tap()
                    command(opener, "view")
                    team.tap()
                    expect(q("#evidence-notice")).to_contain_text("연결할 수 없습니다")
                    expect(q("#evidence-rows [data-input]")).to_have_count(0)
                    expect(chain_card).to_have_count(int(broken != "onchain"))
                    expect(fx_card).to_have_count(int(broken != "fx"))
                    expect(policy_card).to_have_count(int(broken != "ecb_policy"))
                    expect(whale.locator(".source-prints")).to_have_count(1)
                    expect(flow.locator(".source-prints")).to_have_count(1)
                    expect(nova.locator(".source-bls")).to_have_count(2)
                    expect(q("#risk-stop")).to_be_visible()
                    saved_whale = export_metrics("WHALE")
                    assert saved_whale == ({"prints": block_row["metrics"]["prints"]} if broken == "onchain" else exported)
                    saved_nova = export_metrics("NOVA")
                    assert releases.keys() <= saved_nova.keys()
                    assert saved_nova.get("fx") == (None if broken == "fx" else fx)
                    assert saved_nova.get("ecb_policy") == (None if broken == "ecb_policy" else policy)
                    q("#team-agent").select_option("NOVA")
                    assert fx_prompts.is_visible() == (broken != "fx")
                    assert policy_prompts.is_visible() == (broken != "ecb_policy")
                    q("#team-agent").select_option("WHALE")
                    assert block_prompt.is_visible() == (broken != "onchain")
            assert not errors, errors
            # A fresh H.10 receipt must not be projected into the earlier meeting.
            dollar = dict(provider="FRED", series="DTWEXBGS", received_ms=close2+9000,
                          previous=dict(date="2024-12-26", value="125.7082"),
                          current=dict(date="2024-12-27", value="125.3748"))
            report.update(sources=dict(nova_sources, broad_dollar=dollar), source_coverage=dict(
                close_ms=close2, collecting=False, cpi="READY", empsit="READY", fx="READY", ecb_policy="READY",
                broad_dollar="READY"))
            page.reload()
            command(opener, "view")
            team.tap()
            dollar_feed = q("#team-sources [data-feed=broad_dollar]")
            dollar_card = nova.locator(".source-dollar")
            dollar_prompts = q("#dollar-prompts")
            expect(dollar_feed).to_have_text("연준 광의 달러지수 · 수신 완료")
            expect(dollar_card).to_have_count(0)
            q("#team-agent").select_option("NOVA")
            expect(dollar_prompts).to_be_hidden()
            meeting = command("#desk-research", "research")
            proof = evidence(meeting)["broad_dollar"]
            row = next(o for o in meeting["team"]["opinions"] if o["agent"] == "NOVA")
            assert proof["status"] == "READY" and proof["count"] == 2
            assert proof["id"] == row["input_ids"]["broad_dollar"] and row["metrics"]["broad_dollar"] == dollar
            assert row["direction"] == "WAIT" and row["status"] == "PARTIAL"
            expect(q("#evidence-rows [data-input=broad_dollar]")).to_have_count(1)
            panel.locator("summary").tap()
            nova.locator("summary").tap()
            for card in (dollar_card, policy_card, fx_card, cpi, jobs):
                expect(card).to_be_visible()
            for text in ("명목 광의 달러지수", "연준 H.10 · FRED DTWEXBGS", "2024-12-26", "2024-12-27",
                         "2025-01-01 21:10:09.000 KST", "DXY"):
                expect(dollar_card).to_contain_text(text)
            for key, value in (("previous", "125.7082"), ("current", "125.3748"), ("change", "-0.2652%")):
                expect(dollar_card.locator(f"dd[data-dollar={key}]")).to_have_text(value)
            assert dollar_card.evaluate("n=>n.scrollWidth<=n.clientWidth")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            reviewed = command("#desk-review", "review")
            turns = reviewed["team"]["review"]["exchanges"]
            assert any(t["speaker"] == "DEVIL" and t["target"] == "NOVA" and t["reference"] == row["opinion_id"]
                       and "FRED DTWEXBGS" in t["text"] and "125.7082 → 125.3748" in t["text"] for t in turns)
            assert any(t["speaker"] == "NOVA" and t["target"] == "DEVIL" and t["reference"] == row["opinion_id"]
                       and "-0.2652%" in t["text"] and "DXY" in t["text"] for t in turns)
            q("#team-agent").select_option("NOVA")
            question = "광의 달러지수 변화율"
            prompt = dollar_prompts.locator("input")
            expect(prompt).to_have_count(1)
            expect(prompt).to_be_visible()
            expect(prompt).to_have_attribute("data-question", question)
            assert prompt.evaluate("n=>n.offsetHeight>=44 && n.scrollWidth<=n.clientWidth+1")
            prompt.tap()
            expect(q("#team-question")).to_have_value(question)
            expect(dollar_prompts).to_be_hidden()
            reply = command("#team-ask button", "consult")
            message = reply["team"]["questions"][-1]
            assert message["question"] == question and message["reference"] == row["opinion_id"]
            assert all(s in message["answer"] for s in ("FRED DTWEXBGS", "125.7082 → 125.3748", "-0.2652%",
                                                         "21:10:09.000 KST", "DXY"))
            assert "ECB 적용일" not in message["answer"] and "1328.3514 KRW" not in message["answer"]
            assert reply["team"]["opinions"] == meeting["team"]["opinions"]
            assert reply["team"]["review"] == reviewed["team"]["review"] and reply["paper"] == meeting["paper"]
            report.update(sources={}, source_coverage=dict(close_ms=close2, collecting=False, broad_dollar="EXPIRED"))
            page.reload()
            assert command(opener, "view")["team"] == reply["team"]
            team.tap()
            expect(dollar_feed).to_contain_text("자료 만료")
            expect(q("#team-dollar-gap")).to_contain_text("새로고침")
            expect(dollar_card).to_have_count(1)
            expect(q("#team-questions")).to_contain_text("-0.2652%")
            assert export_metrics("NOVA")["broad_dollar"] == dollar

            def damaged_dollar(self, cookie, body):
                data = original(self, cookie, body)
                if body["action"] == "view":
                    item = next(o for o in data["team"]["opinions"] if o["agent"] == "NOVA")
                    item["metrics"]["broad_dollar"]["current"]["value"] = "125.3749"
                return data

            broken, damage = "broad_dollar", "id"
            for test_handler in (damaged_dollar, broken_optional_link):
                with patch.object(Scheduler, "handle", new=test_handler):
                    q("#desk-close").tap()
                    command(opener, "view")
                    team.tap()
                    expect(dollar_card).to_have_count(0)
                    q("#team-agent").select_option("NOVA")
                    expect(dollar_prompts).to_be_hidden()
                    expect(fx_prompts).to_be_visible()
                    expect(policy_prompts).to_be_visible()
                    for card in (fx_card, policy_card, cpi, jobs):
                        expect(card).to_have_count(1)
                    saved_nova = export_metrics("NOVA")
                    assert "broad_dollar" not in saved_nova
                    assert all(saved_nova.get(k) == v for k, v in nova_sources.items())
                    expect(q("#risk-stop")).to_be_visible()
            # A separate round keeps the earlier consultation within its 12-turn limit.
            page.reload()
            current = command(opener, "view")
            team.tap()
            chart = next(o for o in current["team"]["opinions"] if o["agent"] == "CHART")
            q("#team-agent").select_option("CHART")
            q("#team-question").fill("5분봉 SMA200 알려줘")
            saved = command("#team-ask button", "consult")
            direct = saved["team"]["questions"][-1]
            assert direct["reference"] == chart["opinion_id"] and "확인할 수 없습니다" in direct["answer"]
            assert "SMA(" not in direct["answer"]
            assert saved["team"]["review"] == current["team"]["review"] and saved["paper"] == current["paper"]
            expect(q("#team-questions")).to_contain_text("확인할 수 없습니다")
            assert not errors, errors
            print("CHART unsupported SMA span held without a substitute value OK")
            print("NOVA FRED DTWEXBGS, DEVIL, saved answer, reload and export OK")
            print("NOVA ECB policy rates, effective dates, basis points, DEVIL, two questions, reload and export OK")
            print("NOVA ECB USD/KRW fixings, DEVIL, two questions, reload, export and isolated damage OK")
            print("WHALE missing or mismatched block receipt isolated from prints and two US releases OK")
            print("NOVA BLS CPI monthly comparison and jobs, schedule, answers, DEVIL, reload, export and tamper guards OK")
            print("WHALE adjacent BTC block draft, missing previous receipt, held answer, count and reload OK")
            print("WHALE BTC block totals, preserved prints, DEVIL, prompt, reload, export and mismatch OK")
            print("WHALE + FLOW pre-close sample, receipt and confirmation, replay, export and tamper guards OK")
            print("FLOW adjacent OI, actual elapsed time, replay, read-only export and isolated damage OK")
            print("WebKit 320 text only" if mobile else "Chromium desktop WebGL",
                  "12 review turns, NY Fed, trades, FLOW 5-level depth, invalid input, saved citations and export OK")
            print("FLOW perpetual funding, open interest, paired question, replay, isolated invalid metrics and export OK")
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
