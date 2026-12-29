"""Exercise private paper requests with a real local observer and synthetic BTC bars."""
from datetime import timedelta
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from agents import analysis_trade_review
from agents.analysis_accounts import Accounts
from agents.analysis_app import Research, WorkspaceServer, handler
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room_advisors import TRAIN_BARS
from test_paper_room_advisors import history
from test_paper_room_observation_log import observation
from test_paper_room_observer import NOW, END, market


def exercise(browser, mobile, folder, capture=None):
    clock = [NOW]
    paths = observation(folder, "bybit")
    app = Research(history(TRAIN_BARS), public=True, observers={"bybit": paths}, clock=lambda: clock[0])
    for key in app.next_attempt:
        app.next_attempt[key] = float("inf")

    def advance(step):
        raw = market(step)
        # The first complete bar after submission can fill only 0.25 BTC.
        # Keep overlapping candles identical in every subsequent snapshot.
        for row in raw["result"]["list"]:
            if int(row[0]) == END + INTERVAL_MS:
                row[5] = 25.
        clock[0] = NOW + timedelta(minutes=5*step)
        if step:
            with patch("test_paper_room_observation_log.market", return_value=raw):
                observation(folder, "bybit", step)
        with patch("agents.analysis_app.fetch_public", return_value=raw):
            app.update("market")
            app.update("bybit")

    advance(0)
    initial = app.report()["observations"]["bybit"]["ledger"]
    errors = []
    with WorkspaceServer(("127.0.0.1", 0), handler(app)) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        accounts = Accounts(folder/"private", base, clock=lambda: clock[0].timestamp())
        server.RequestHandlerClass = handler(app, accounts)
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            for mode in ("LIMIT", "MARKET"):
                page = browser.new_page(viewport={"width":320,"height":688} if mobile else {"width":1320,"height":880},
                                        has_touch=True, is_mobile=mobile)
                page.set_default_timeout(15000)
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                q = page.locator

                def open_team():
                    q("#ballots [data-inspect=COMMANDER]").tap()
                    q("#desk-tabs [value=team]").tap()

                def reopen():
                    page.reload()
                    open_team()
                    q("#team-paper > summary").tap()
                    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")

                def review(button="review"):
                    with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                                              r.request.post_data_json["action"]=="trade_review") as reply:
                        q("#trade-"+button).tap()
                    res = reply.value
                    assert res.ok and res.headers["cache-control"]=="no-store"
                    body = res.json()
                    assert res.request.post_data_json == dict(action="trade_review",owner=body["owner"],
                                                             expected=body["version"])
                    assert body["paper_only"] and not body["orders_enabled"]
                    return body

                def request(action):
                    selector = "#"+action.replace("_","-") if action.startswith(("paper_","risk_")) else "#desk-"+action
                    with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                                              r.request.post_data_json["action"]==action, timeout=32000) as reply:
                        q(selector).tap()
                    result = reply.value
                    assert result.ok, (action,result.status,result.text()[:80])
                    expect(q("#desk-notice")).to_contain_text("저장했습니다")
                    if action.startswith("paper_"):
                        fields = {"action","request_id","expected","owner"}
                        if action=="paper_buy":
                            fields.update(("submission","mode"))
                            assert result.request.post_data_json["mode"]==mode
                        assert set(result.request.post_data_json)==fields
                    book = result.json()["paper"]
                    assert book["paper_only"] and not book["orders_enabled"]
                    return book

                page.goto(base+"/dashboard")
                open_team()
                expect(q("#desk-login")).to_be_visible()
                expect(q("#team-paper")).to_be_hidden()
                expect(q("#trade-review")).to_be_hidden()
                q("#desk-login").tap()
                page.get_by_text("체험 계정 생성", exact=True).tap()
                q("#account-body code").wait_for()
                q("#close-account").tap()
                open_team()
                q("#team-paper > summary").tap()
                expect(q("#paper-buy")).to_be_disabled()
                expect(q("#paper-history")).to_contain_text("이력이 없습니다")
                q("#desk-tabs [value=meeting]").tap()
                expect(q("#team-paper")).to_be_hidden()
                request("convene")
                submitted = request("submit")
                assert submitted["proposal"]["decision"]=="LONG" and submitted["proposal"]["eligible"]
                assert submitted["pending"] is None and not submitted["history"]
                q("#paper-open").tap()
                expect(q("#paper-proposal")).to_contain_text("비용 포함 예상액")
                expect(q("#paper-performance")).to_contain_text("전량 매도까지 완료한 모의 거래가 없습니다.")
                q("#paper-terms summary").tap()
                expect(q("#paper-terms")).to_contain_text("200봉 이내 갱신을 권장합니다.")
                expect(q("#paper-terms")).to_contain_text("전량 보호 매도를 예약합니다.")
                q("#paper-terms summary").tap()
                q("#paper-mode").select_option(mode)
                pending = request("paper_buy")
                assert pending["pending"]["side"]=="BUY" and not pending["quantity"]
                assert pending["pending"]["limit"]==(submitted["proposal"]["price"] if mode=="LIMIT" else None)
                expect(q("#paper-buy")).to_be_hidden()
                expect(q("#paper-sync")).to_be_disabled()
                reopen()
                expect(q("#paper-pending")).to_contain_text("체결 대기")
                assert app.report()["observations"]["bybit"]["ledger"]==initial
                if mode=="LIMIT":
                    cancelled = request("paper_cancel")
                    assert not cancelled["pending"] and cancelled["cash"]==submitted["cash"]
                    assert not cancelled["closed"]
                    expect(q("#paper-history")).to_contain_text("취소")
                    expect(q("#paper-buy")).to_be_disabled()
                    q("#team-audit > summary").tap()
                    assert not review()["trade_review"]["items"]
                    expect(q("#trade-status")).to_contain_text("거래가 없습니다")
                    expect(q("#trade-export")).to_be_hidden()
                else:
                    advance(1)
                    advance(2)
                    reopen()
                    expect(q("#paper-cancel")).to_be_disabled()
                    if mobile:
                        # A stop after the first eligible bar cannot erase
                        # that bar's partial fill or allow retroactive cancel.
                        stopped = request("risk_stop")
                        assert stopped["pending"]["status"]=="SETTLE_FIRST"
                        expect(q("#paper-pending")).to_contain_text("변경 전 마감 봉 정산 필요")
                        expect(q("#paper-cancel")).to_be_disabled()
                        expect(q("#paper-sync")).to_be_enabled()
                    partial = request("paper_sync")
                    assert partial["quantity"]==.25
                    assert partial["fees"]>0 and partial["spread"]>0 and partial["slippage"]>0
                    if mobile:
                        assert partial["pending"] is None and partial["history"][0]["status"]=="CANCELLED"
                        expect(q("#paper-history")).to_contain_text("부분 체결")
                    else:
                        assert partial["pending"]["status"]=="PARTIAL"
                        expect(q("#paper-pending")).to_contain_text("부분 체결")
                    advance(3)
                    reopen()
                    filled = request("paper_sync")
                    assert not filled["pending"]
                    if mobile:
                        assert filled["quantity"]==.25 and filled["cash"]==partial["cash"]
                        expect(q("#risk-status")).to_contain_text("긴급 정지")
                    else:
                        assert filled["quantity"]==pending["pending"]["quantity"]
                        assert filled["cash"]<partial["cash"] and filled["fees"]>partial["fees"]
                    expect(q("#paper-history")).to_contain_text("체결")
                    sell = request("paper_sell")
                    assert sell["pending"]["side"]=="SELL" and sell["pending"]["quantity"]==filled["quantity"]
                    expect(q("#paper-cancel")).to_be_hidden()
                    expect(q("#paper-pending")).to_contain_text("보호 매도")
                    advance(4)
                    advance(5)
                    reopen()
                    closed = request("paper_sync")
                    assert not closed["quantity"] and not closed["pending"] and closed["fees"]>filled["fees"]
                    assert abs(closed["cash"]-submitted["cash"]-closed["realized"])<1e-7
                    expect(q("#paper-history")).to_contain_text("매도")
                    outcome, = closed["closed"]
                    assert outcome["submission"] == submitted["proposal"]["seq"]
                    assert outcome["net"] == closed["realized"]
                    assert abs(outcome["gross"]-sum(outcome[k] for k in ("fees","spread","slippage"))-
                               outcome["net"]) < 1e-7
                    result = q("#paper-performance .paper-result")
                    expect(result).to_contain_text("최종 의견 #"+str(outcome["submission"]))
                    for text in ("비용 전 손익", "총비용", "전량 매도 요청", "신호 봉 마감", "첫 매수 체결", "전량 매도 체결"):
                        expect(result).to_contain_text(text)
                    displayed = float(result.locator("strong").inner_text().split()[1].replace(",",""))
                    assert abs(displayed-outcome["net"]) < 1e-7
                    q("#team-audit > summary").tap()
                    pending_review, = review()["trade_review"]["items"]
                    assert pending_review["grade"]=="PENDING" and pending_review["change_pct"] is None
                    expect(q("#trade-items")).to_contain_text("마감 대기")
                    advance(6)
                    reopen()
                    expect(result).to_be_visible()
                    request("research")
                    memory = q('#desk-team details[data-agent="MEMORY"]')
                    memory.locator("summary").tap()
                    for text in ("유효한 개인 모의 성과 수", "최근 모의 성과", "손익 원인", "전량 매도 요청", "총비용"):
                        expect(memory.locator(".desk-values")).to_contain_text(text)
                    advance(7)
                    reopen()
                    q("#team-audit > summary").tap()
                    expect(q("#trade-items")).to_be_empty()
                    ready = review()
                    expect(q("#trade-items")).to_contain_text("평가 가능")
                    assert ready["trade_review"]["items"][0]["grade"]=="READY"
                    with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                                              r.request.post_data_json["action"]=="audit") as audited:
                        q("#audit-run").tap()
                    saved = audited.value.json()
                    assert saved["version"]==ready["version"]+1 and saved["paper"]==closed
                    expect(q("#trade-items")).to_be_empty()
                    scored = review()
                    assert scored["version"]==saved["version"]
                    row, = scored["trade_review"]["items"]
                    assert row["grade"]=="SCORED" and row["audit_seq"]==saved["version"]
                    assert all(row[k]==v for k,v in outcome.items())
                    item = q("#trade-items details")
                    expect(item).to_have_attribute("data-grade","SCORED")
                    driver = ("가격 하락 손실" if row["gross"]<0 else "비용 손실" if row["net"]<0
                              else "비용 차감 후 이익" if row["net"]>0 else "손익 없음")
                    for text in (driver,"전량 매도 요청","수수료","스프레드","슬리피지","30분 방향 평가",
                                 "7인 제출 #"+str(row["submission"]),"평가 #"+str(row["audit_seq"])):
                        expect(item).to_contain_text(text)
                    assert abs(float(item.locator("strong").first.inner_text().split()[1].replace(",",""))-row["net"])<1e-7
                    values = item.locator(".trade-pair span:last-child")
                    expect(values).to_have_count(11)
                    assert values.evaluate_all("""nodes=>nodes.every(el=>
                        el.getBoundingClientRect().height <= parseFloat(getComputedStyle(el).lineHeight)+1
                        && el.scrollWidth<=el.clientWidth+1)""")
                    if capture:
                        assert not q("#sandbox").is_visible() and not q("#account-body code").is_visible()
                        q("#trade-status").evaluate("""node=>{
                            const body=document.getElementById('desk-body')
                            body.scrollTop+=node.getBoundingClientRect().top-body.getBoundingClientRect().top-8
                        }""")
                        page.screenshot(path=str(capture / f"review-{page.viewport_size['width']}.png"))
                        if mobile:
                            item.locator("section").last.evaluate("el=>el.scrollIntoView({block:'end'})")
                            page.screenshot(path=str(capture / "direction-320.png"))
                    with page.expect_download() as file:
                        assert review("export")==scored
                    txt = file.value.path().read_text(encoding="utf-8")
                    assert scored["owner"] not in txt and "15인" not in txt and "request_id" not in txt
                    assert str(row["net"])+" USDT" in txt and str(row["change_pct"])+"%" in txt
                    original = analysis_trade_review.review
                    def damage(events,now):
                        value = original(events,now)
                        value["items"][0]["net"]+=1
                        return value
                    with patch.object(analysis_trade_review,"review",side_effect=damage):
                        review()
                        expect(q("#trade-status")).to_contain_text("조회 실패")
                        expect(q("#trade-items")).to_be_empty()
                        expect(q("#trade-export")).to_be_hidden()
                    assert review()==scored
                    expect(item).to_be_visible()
                    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                page.evaluate("window.dispatchEvent(new Event('offline'))")
                expect(q("#team-paper")).to_be_hidden()
                expect(q("#paper-history li")).to_have_count(0)
                expect(q("#paper-balance dd")).to_have_count(0)
                expect(q("#paper-performance")).to_be_empty()
                expect(q("#trade-items")).to_be_empty()
                expect(q("#trade-status")).to_be_empty()
                expect(q("#trade-export")).to_be_hidden()
                page.close()
                assert not errors, errors
                print("Personal paper", mode, "mobile" if mobile else "desktop", "PASS", flush=True)
        finally:
            server.shutdown()


if __name__ == "__main__":
    capture = Path(sys.argv[1]) if len(sys.argv)>1 else None
    if capture:
        capture.mkdir(parents=True,exist_ok=True)
    with sync_playwright() as pw, patch("agents.analysis_app.fetch_public", side_effect=AssertionError):
        for engine, path, mobile in ((pw.chromium, "CHROMIUM_PATH", False), (pw.webkit, "WEBKIT_PATH", True)):
            browser = engine.launch(executable_path=os.environ.get(path))
            try:
                with TemporaryDirectory() as folder:
                    exercise(browser, mobile, Path(folder), capture)
            finally:
                browser.close()
