"""Exercise private paper requests with a real local observer and synthetic BTC bars."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from math import fsum, isclose
import json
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
from agents.analysis_desk_store import DeskStore
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS
from agents.paper_room_advisors import TRAIN_BARS
from test_paper_room_advisors import history
from test_paper_room_observation_log import observation
from test_paper_room_observer import NOW, END, market
from test_paper_room_review_memory import _local


SAME_CLOSE_SHIELD = "주문 없는 상승 제출 중 SHIELD 기록 1건 · 공개 관측 심사 0건 · 같은 봉 15인 진입 제한 1건"
SHIELD_NOTE = "주문하지 않은 이유나 가상 손익은 추정하지 않습니다."


def check_ready_screen(card, block=None):
    expect(card).to_contain_text("제출 당시 사전 심사")
    expect(card).to_contain_text("사전 심사 통과")
    expect(card).not_to_contain_text("진입 검토 가능")
    if not block:
        expect(card).not_to_contain_text("같은 마감 봉의 진입 제한")
        return
    label = {"USED":"선행 매수", "SHIELD_VETO":"SHIELD 거부 기록"}[block["reason"]]
    text = f'같은 마감 봉의 진입 제한 · {label} #{block["seq"]}'
    expect(card).to_contain_text(text)
    return text


def check_periods(target, seq=None, settlement=None):
    panel = target.locator(".paper-periods")
    if not settlement:
        expect(panel).to_have_count(0)
        return
    expect(panel).to_have_count(1)
    panel.locator(":scope > summary").tap()
    when = datetime.fromtimestamp(settlement["closed_ms"]/1000, timezone(timedelta(hours=9)))
    monday = when-timedelta(days=when.weekday())
    for kind,label in (("month",f"월간 {when:%Y-%m}"),("week",f"주간 {monday:%Y-%m-%d} 시작")):
        card = panel.locator(f'[data-period="{kind}"]')
        title = card.locator("summary")
        expect(title).to_contain_text(label+" · 1건 · 순손익")
        amount = title.locator(".period-value").text_content().removesuffix(" USDT").replace(",","")
        assert abs(float(amount)-settlement["net"])<1e-7
        expect(title.locator(".period-value")).to_have_count(1)
        title.tap()
        assert card.locator(".period-value").evaluate_all("""ns=>ns.length>=5 && ns.every(n=>{
          const r=document.createRange()
          r.selectNodeContents(n)
          return r.getClientRects().length===1
        })""")
        for text in ("수수료", "슬리피지", "스프레드", f'제출 #{seq} · 청산 기록 #{settlement["sync_seq"]}',
                     f'{when:%Y-%m-%d %H:%M} KST', "최대 손실" if settlement["net"]<0 else "최근 청산"):
            expect(card).to_contain_text(text)
        assert card.evaluate("n=>n.scrollWidth<=n.clientWidth+1")


def check_fills(target, seq, orders, realized=None):
    panel = target.locator(".paper-fills")
    sales = [h for o in orders if o["side"]=="SELL" for h in o["history"] if h["quantity"]]
    if not sales:
        expect(panel).to_have_count(0)
        return []
    sale, = sales  # Both test accounts have a single sell fill, one remains open.
    buys = [h for o in orders if o["side"]=="BUY" for h in o["history"] if h["quantity"]]
    bought = fsum(h["quantity"] for h in buys)
    average = fsum(h["price"]*h["quantity"] for h in buys)/bought
    allocated = fsum(h["fee"] for h in buys)*sale["quantity"]/bought
    net = (sale["price"]-average)*sale["quantity"]-allocated-sale["fee"]
    if realized is not None:
        assert isclose(net,realized,abs_tol=1e-8)
    when = datetime.fromtimestamp(sale["at_ms"]/1000, timezone(timedelta(hours=9)))
    monday = when-timedelta(days=when.weekday())
    panel.locator(":scope > summary").tap()
    expect(panel).to_contain_text("매도 체결 기준 · 부분 매도 포함")
    for kind,label in (("month",f"월간 {when:%Y-%m}"),("week",f"주간 {monday:%Y-%m-%d} 시작")):
        card = panel.locator(f'[data-fill-period="{kind}"]')
        title = card.locator("summary")
        expect(title).to_contain_text(label+" · 매도 체결 1건 · 실현 순손익")
        title.tap()
        for text in ("배분 매수 수수료", "매도 수수료", "스프레드와 슬리피지",
                     f'최근 체결 · 제출 #{seq} · 매도 #{sale["seq"]} · {when:%Y-%m-%d %H:%M} KST'):
            expect(card).to_contain_text(text)
        values = card.locator(".period-value")
        amounts = [net,sale["quantity"],allocated,sale["fee"],sale["quantity"],net]
        for text,value in zip(values.all_text_contents(),amounts,strict=True):
            assert isclose(float(text.split()[0].replace(",","")),value,rel_tol=1e-8,abs_tol=1e-12)
        assert card.evaluate("n=>n.scrollWidth<=n.clientWidth+1")
    return panel.locator("summary, p").all_text_contents()[1:]


def paper_reader(browser, mobile, base, files, capture):
    """Reopen the actual downloads without a session or a network data source."""
    viewport = {"width":320,"height":688} if mobile else {"width":1320,"height":880}
    page = browser.new_page(viewport=viewport, is_mobile=mobile, has_touch=True, service_workers="block")
    entry = base+"/reader"
    requests, errors = [], []

    def guard(route):
        if not requests and route.request.url==entry and route.request.method=="GET":
            requests.append("reader")
            return route.continue_()
        requests.append("unexpected")
        route.abort()

    page.route("**/*",guard)
    page.on("websocket",lambda _: requests.append("socket"))
    page.on("pageerror",lambda exc: errors.append(str(exc)))
    q = page.locator
    picker, status, cards = q("#paper-file"), q("#paper-status"), q("#paper-items > li")
    state, number = q("#paper-filter"), q("#paper-number")
    comparison = q("#paper-summary [data-cross-summary]")
    scored = "miss_profit" if mobile else "hit_loss"

    def load(raw):
        picker.set_input_files(dict(name="paper.json", mimeType="application/json", buffer=raw))

    def cleared():
        expect(cards).to_have_count(0)
        expect(q("#paper-summary")).to_be_empty()
        expect(q("#paper-result")).to_be_hidden()
        expect(picker).to_have_value("")

    def check_cross(row):
        waiting = row["signal"]["status"]=="PENDING"
        assert waiting or row["signal"]["status"]=="SCORED"
        code = "waiting" if waiting else "miss_profit" if mobile else "hit_cost_loss"
        card = q(f'#paper-items > li[data-seq="{row["seq"]}"]')
        expect(card).to_have_attribute("data-cross",code)
        expect(card).to_contain_text("정산 후 방향 평가 대기" if waiting else
                                     "6봉 방향 오판 · 순이익" if mobile else "6봉 방향 적중 · 순손실")
        expect(comparison).to_be_visible()
        expect(comparison).to_contain_text("저장 가격으로 재계산")
        loss, profit = int(not waiting and not mobile), int(not waiting and mobile)
        for text in (f"적중 후 순손실 {loss}건", f"비용 손실 {loss}건",
                     f"오판 후 순이익 {profit}건", f"정산 후 방향 평가 대기 {int(waiting)}건"):
            expect(comparison).to_contain_text(text)
        assert comparison.evaluate("n=>n.scrollWidth<=n.clientWidth+1")

    try:
        response = page.goto(entry)
        assert response.ok and "connect-src 'none'" in response.headers["content-security-policy"]
        assert not page.context.cookies(base)
        if not mobile:  # WebKit offline mode blocks File.arrayBuffer(). Keep the route guard there.
            page.context.set_offline(True)
        assert len(files)==10
        blocks = []
        compared = []
        for raw in files:
            load(raw)
            rows = json.loads(raw)["document"]["items"]
            expect(cards).to_have_count(len(rows))
            expect(state).to_have_value("all")
            expect(number).to_have_value("")
            totals=q("#paper-summary")
            check_periods(totals,rows[-1]["seq"],rows[-1]["settlement"])
            check_fills(totals,rows[-1]["seq"],rows[-1]["orders"])
            if any(row["settlement"] for row in rows):
                expect(totals).to_contain_text("청산 1건 · 순손익")
                expect(totals).to_contain_text("청산 거래 총비용")
                check_cross(rows[-1])
            else:
                if rows[-1]["sold"]:
                    expect(totals).to_contain_text("실현 순손익")
                    expect(totals).not_to_contain_text("주별·월별 청산 손익")
                else:
                    expect(totals).not_to_contain_text("순손익")
                expect(comparison).to_have_count(0)
            for i,row in enumerate(rows):
                card = cards.nth(i)
                expect(card).to_have_attribute("data-seq",str(row["seq"]))
                expect(card).to_have_attribute("data-state",row["state"])
                expect(card.locator(".paper-order")).to_have_count(len(row["orders"]))
                signal = row["signal"]
                if row.get("screening",{}).get("reason")=="READY":
                    block = row["screening"].get("block")
                    check_ready_screen(card,block)
                    if block:
                        blocks.append((block["reason"],block["seq"]))
                elif row.get("screening"):
                    expect(card).to_contain_text("제출 당시 사전 심사")
                direction = card.locator(".paper-direction")
                expect(direction).to_have_attribute("data-grade",signal["status"])
                if signal["status"]=="SCORED":
                    expect(direction).to_contain_text(f'평가 #{signal["audit_seq"]}')
                    expect(direction).to_contain_text("방향 적중" if signal["change_pct"]>0 else "방향 오판")
                else:
                    expect(direction).to_contain_text("마감 대기")
                if row["settlement"] is None:
                    expect(card).not_to_contain_text("순손익")
                    assert card.get_attribute("data-cross") is None
                else:
                    settled = card.locator(".paper-settlement")
                    for text in (f'정산 #{row["settlement"]["sync_seq"]}',"순손익","비용 전 손익","수수료","스프레드","슬리피지"):
                        expect(settled).to_contain_text(text)
                    net = settled.locator(".paper-entry b").first.text_content()
                    assert abs(float(net.removesuffix(" USDT").replace(",",""))-row["settlement"]["net"])<1e-7
            expect(status).to_contain_text("파일을 열었습니다")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            veto = rows[0].get("screening",{}).get("block",{}).get("reason")=="SHIELD_VETO"
            state.select_option("shield")
            expect(cards).to_have_count(int(veto))
            expect(totals).not_to_contain_text("순손익")
            if veto:
                expect(totals).to_contain_text(SAME_CLOSE_SHIELD)
                expect(totals).to_contain_text(SHIELD_NOTE)
                expect(cards).to_contain_text("거부 기록을 대조할 15인 회의 원본이 없습니다")
                assert totals.evaluate("n=>n.scrollWidth<=n.clientWidth+1")
            else:
                expect(totals).not_to_contain_text("SHIELD 기록")
            state.select_option("all")
            if rows[-1]["settlement"]:
                match = "waiting" if rows[-1]["signal"]["status"]=="PENDING" else scored
                compared.append(match)
                if match=="waiting":
                    state.select_option("due")
                    expect(cards).to_have_count(0)
                    expect(totals).not_to_contain_text("순손익")
                    state.select_option("pending_grade")
                    expect(totals).to_contain_text("평가 마감 대기 · 청산 1건 · 순손익")
                    expect(totals).not_to_contain_text("가장 이른 마감")
                for value in ("hit_loss","miss_profit","waiting"):
                    state.select_option(value)
                    expect(cards).to_have_count(int(value==match))
                    if value==match:
                        check_cross(rows[-1])
                        expect(totals).to_contain_text("청산 1건 · 순손익")
                    else:
                        expect(comparison).to_have_count(0)
                        expect(totals).not_to_contain_text("순손익")

        assert blocks==[("USED",3),("SHIELD_VETO",1)]
        assert compared==["waiting",scored]
        state.select_option("NO_ORDER")
        expect(cards).to_have_count(1)
        expect(totals).not_to_contain_text("순손익")
        expect(comparison).to_have_count(0)
        check_periods(totals)
        state.select_option("CLOSED")
        check_periods(totals,rows[-1]["seq"],rows[-1]["settlement"])
        if capture:
            totals.locator(".paper-periods").evaluate("n=>n.scrollIntoView({block:'start'})")
            page.screenshot(path=capture/f"paper-periods-{viewport['width']}.png")
        print("KST paper periods verified online, TXT and offline",viewport["width"])
        expect(totals).to_contain_text("청산 1건 · 순손익")
        expect(cards).to_have_count(1)
        expect(cards).to_have_attribute("data-state","CLOSED")
        if capture:
            cards.evaluate("n=>n.scrollIntoView({block:'start'})")
            page.screenshot(path=capture/f"paper-library-{viewport['width']}.png")
        # Even with a new checksum, changed net P&L must fail reconciliation.
        content = page.evaluate("""raw=>{
            const doc=JSON.parse(raw).document
            doc.items.at(-1).settlement.net+=1
            return JSON.stringify(doc)
        }""", files[-1].decode()).encode()
        load(b'{"format":"SPACE_BAR_PAPER_FILE_V1","sha256":"'+sha256(content).hexdigest().encode()+
             b'","document":'+content+b'}')
        expect(status).to_contain_text("파일을 열 수 없습니다")
        cleared()
        load(files[-1])
        expect(cards).to_have_count(2)
        check_cross(rows[-1])
        # A later orderless submission and a different file cannot inherit the trade.
        state.select_option(scored)
        number.fill(str(rows[0]["seq"]))
        expect(cards).to_have_count(0)
        expect(comparison).to_have_count(0)
        number.fill(str(rows[-1]["seq"]))
        check_cross(rows[-1])
        load(files[0])
        expect(status).to_contain_text("파일을 열었습니다")
        expect(state).to_have_value("all")
        expect(number).to_have_value("")
        expect(cards).to_have_attribute("data-state","NO_ORDER")
        expect(comparison).to_have_count(0)
        expect(totals).not_to_contain_text("순손익")
        # The first submission has no preceding BUY. Rebuild the envelope
        # for both variants so that only the reason's scope can differ.
        for reason in ("ORDER_PENDING", "POSITION_OPEN"):
            content = page.evaluate("""([raw,reason])=>{
                const doc=JSON.parse(raw).document
                doc.items[0].screening={reason,reasons:[reason]}
                return JSON.stringify(doc)
            }""", [files[0].decode(),reason]).encode()
            load(b'{"format":"SPACE_BAR_PAPER_FILE_V1","sha256":"'+sha256(content).hexdigest().encode()+
                 b'","document":'+content+b'}')
            expect(status).to_contain_text("파일을 열 수 없습니다")
            cleared()
            load(files[0])
            expect(status).to_contain_text("파일을 열었습니다")
            expect(cards).to_have_count(1)
            check_ready_screen(cards)
        print("Paper reader: impossible personal order and position rejected, valid history reopened OK",
              viewport["width"], flush=True)
        # Synthetic V1 edge case. Keep the measured 30-minute window and
        # model two rejected preflights with NO fills for that same window.
        content = page.evaluate("""raw=>{
            const doc=JSON.parse(raw).document
            const {seq,signal}=doc.items.at(-1)
            const row={seq,signal,state:'NO_ORDER',bought:0,sold:0,held:0,fees:0,duplicate:null,
                orders:[],settlement:null,screening:{reason:'SHIELD_VETO',reasons:['POSITION_OPEN']}}
            doc.items=[{...row,seq:seq+1,duplicate:seq},row]
            return JSON.stringify(doc)
        }""", files[-1].decode()).encode()
        load(b'{"format":"SPACE_BAR_PAPER_FILE_V1","sha256":"'+sha256(content).hexdigest().encode()+
             b'","document":'+content+b'}')
        expect(cards).to_have_count(2)
        state.select_option("shield")
        expect(cards).to_have_count(2)
        expect(totals).to_contain_text("SHIELD 기록 2건 · 공개 관측 심사 2건 · 같은 봉 15인 진입 제한 0건")
        expect(totals).to_contain_text("상승 0건 · 보합 0건 · 하락 1건" if mobile else "상승 1건 · 보합 0건 · 하락 0건")
        expect(totals).to_contain_text("미평가 0건 · 중복 제외 1건")
        expect(totals).not_to_contain_text("순손익")
        number.fill(str(json.loads(content)["items"][0]["seq"]))
        expect(cards).to_have_count(1)
        expect(totals).to_contain_text("공개 관측 심사 1건")
        expect(totals).to_contain_text("BTC 30분 · 미평가 0건 · 중복 제외 1건")
        q("#paper-clear").tap()
        expect(status).to_contain_text("화면에서 자료를 지웠습니다")
        cleared()
        assert requests==["reader"] and not errors, (requests,errors)
        print("Paper library",viewport["width"],"offline states, grades, reconciliation, tamper and clear PASS",flush=True)
    finally:
        page.close()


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
            if int(row[0]) == END + 3*INTERVAL_MS:
                row[5] = 10.  # A separate account can sell only 0.10 of its 0.25 BTC.
            # Two deterministic paths with opposite mismatches. Change only
            # synthetic OHLC, never the ledger, ballot or calculated grade.
            if not mobile and int(row[0]) == END + 4*INTERVAL_MS:
                row[1:5] = [100.24, 100.27, 100.23, 100.25]  # Fees erase the gain.
            if mobile and int(row[0]) == END + 6*INTERVAL_MS:
                row[1:5] = [99.99, 100.02, 99.98, 100.]  # Reversal after the sale.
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
    paper_files = []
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

                def screenshot(name, anchor):
                    if capture:
                        assert not q("#sandbox").is_visible() and not q("#account-body code").is_visible()
                        anchor.evaluate("""node=>{
                            const body=document.getElementById('desk-body')
                            body.scrollTop+=node.getBoundingClientRect().top-body.getBoundingClientRect().top-8
                        }""")
                        page.screenshot(path=str(capture / f"{name}-{page.viewport_size['width']}.png"))

                def review(button="review", *, kind="trade", surface=page):
                    action = "outcomes" if kind=="outcome" else kind+"_review"
                    with surface.expect_response(lambda r:r.url.endswith("/api/desk") and
                                              r.request.post_data_json["action"]==action) as reply:
                        surface.locator("#"+kind+"-"+button).tap()
                    res = reply.value
                    assert res.ok and res.headers["cache-control"]=="no-store"
                    body = res.json()
                    assert res.request.post_data_json == dict(action=action,owner=body["owner"],
                                                             expected=body["version"])
                    assert body["paper_only"] and not body["orders_enabled"]
                    return body

                outcome_cards = q("#outcome-items > details")
                cross_summary = q("#outcome-summary [data-cross-summary] > small")

                def compare_lines(scored, waiting):
                    hit_loss, miss_profit = int(scored and not mobile), int(scored and mobile)
                    return [f"6봉 방향과 청산 손익 비교 {int(scored)}건 · 중복 구간 0건 포함",
                            f"적중 후 순손실 {hit_loss}건 · 가격 하락 0건 · 비용 손실 {hit_loss}건",
                            f"오판 후 순이익 {miss_profit}건 · 정산 후 방향 평가 대기 {int(waiting)}건 · 비교 제외 0건",
                            "6봉 평가 기간과 보유 기간은 다를 수 있습니다. 중복 제출은 적중률에서 제외하고 실제 모의 청산은 제출별로 비교합니다."]

                def outcome_filter(owner, value, state):
                    with page.expect_response(lambda r:r.url.endswith("/api/sandbox") and
                                              r.request.post_data_json["action"]=="check_session") as session_check:
                        q("#outcome-filter").select_option(value)
                    assert session_check.value.request.post_data_json==dict(action="check_session",account=owner)
                    assert session_check.value.ok and session_check.value.json()["signed_in"] is True
                    expect(outcome_cards).to_have_count(int(state is not None))
                    expect(q("#outcome-periods .paper-periods")).to_have_count(int(state=="CLOSED"))
                    if state:
                        expect(outcome_cards).to_have_attribute("data-state",state)
                    else:
                        expect(q("#outcome-count")).to_contain_text("해당하는 제출이 없습니다")

                def save_library(current, surface=page):
                    with surface.expect_download() as download:
                        assert review("library",kind="outcome",surface=surface)==current
                    assert download.value.suggested_filename==f'space-bar-paper-v{current["version"]}.json'
                    raw = download.value.path().read_bytes()
                    envelope = json.loads(raw)
                    assert set(envelope)=={"format","sha256","document"}
                    assert envelope["format"]=="SPACE_BAR_PAPER_FILE_V1"
                    assert envelope["sha256"]==sha256(raw.split(b'"document":',1)[1][:-1]).hexdigest()
                    assert not any(key.encode() in raw for key in (
                        current["owner"],"request_id","meeting_id","question","reference","opinion_id","frame_id"))
                    doc, source = envelope["document"], current["outcomes"]
                    assert doc==dict(source="BYBIT",symbol="BTCUSDT",version=current["version"],
                                     asof_ms=source["asof_ms"],items=doc["items"])
                    signals = {r["seq"]:r for r in source["audit"]["items"] if r["kind"]=="SUBMIT"}
                    for row,actual in zip(doc["items"],source["items"],strict=True):
                        for key in ("seq","state","bought","sold","held","fees"):
                            assert row[key]==actual[key]
                        assert row.get("screening")==actual.get("screening")
                        signal = signals[row["seq"]]
                        for key in ("status","decision","close_ms","published_ms","start_ms","end_ms",
                                    "change_pct","open","close","audit_seq","recorded_ms"):
                            assert row["signal"][key]==signal.get(key)
                        orders = [o for o in reversed(source["orders"]) if o["submission"]==row["seq"]]
                        for order,original in zip(row["orders"],orders,strict=True):
                            assert order["seq"]==original["seq"] and order["history"]==original["history"]
                        if actual["settlement_seq"] is None:
                            assert row["settlement"] is None
                        else:
                            settlement, = source["settlements"]
                            for key in ("sync_seq","reason","gross","net","fees","spread","slippage"):
                                assert row["settlement"][key]==settlement[key]
                    paper_files.append(raw)

                def ballot_lines(signal):
                    directions={"LONG":"상승","SHORT":"하락","WAIT":"관망"}
                    labels={"COMPLETE":"분석 완료","ABSTAIN":"판단 유보","INSUFFICIENT":"데이터 부족","ERROR":"분석 오류"}
                    for row in signal["rows"]:
                        direction=row["direction"]
                        eligible=row["status"]=="COMPLETE"
                        hit=None if not eligible or direction=="WAIT" else (
                            signal["change_pct"]>0 if direction=="LONG" else signal["change_pct"]<0)
                        assert row["hit"] is hit
                        result=labels[row["status"]]
                        if eligible:
                            result+=" · "+directions[direction]
                        result+=" · "+("방향 평가 제외" if hit is None else "적중" if hit else "오판")
                        yield [row["agent"],result,"참조 "+row["reference"][:12]]

                def check_outcome(state, book, *orders, settlement=None, latest=None):
                    current = review(kind="outcome")
                    doc = current["outcomes"]
                    assert doc["format"]=="SPACE_BAR_OUTCOMES_V1" and doc["asof_ms"]==int(clock[0].timestamp()*1000)
                    assert len(doc["audit"]["items"])==doc["audit"]["total"]
                    submissions = [r for r in doc["audit"]["items"] if r["kind"]=="SUBMIT"]
                    seq = submitted["proposal"]["seq"]
                    ids = ([latest["version"]] if latest else [])+[seq]
                    assert [r["seq"] for r in submissions]==[r["seq"] for r in doc["items"]]==ids
                    assert [o["seq"] for o in doc["orders"]]==[o["seq"] for o in orders]
                    assert all(o["submission"]==seq for o in doc["orders"])
                    assert doc["settlements"]==([settlement] if settlement else [])
                    if latest:
                        assert current["owner"]==latest["owner"] and current["version"]==latest["version"]
                        assert doc["audit"]==latest["audit"] and doc["items"][0]["state"]=="NO_ORDER"
                    counts = doc["items"][-1]
                    assert counts["state"]==state and counts["buy_seq"]==(orders[-1]["seq"] if orders else None)
                    assert counts["sell_seqs"]==[o["seq"] for o in orders if o["side"]=="SELL"]
                    assert counts["settlement_seq"]==(settlement["sync_seq"] if settlement else None)
                    for side,key in (("BUY","bought"),("SELL","sold")):
                        assert abs(counts[key]-sum(r["quantity"] for r in book["history"] if r["side"]==side))<1e-10
                    assert abs(counts["held"]-book["quantity"])<1e-10 and abs(counts["fees"]-book["fees"])<1e-10
                    labels = {"NO_ORDER":"주문 없음","PENDING":"체결 대기","UNFILLED":"미체결 종료",
                              "HELD":"보유 중","EXITING":"청산 진행","CLOSED":"청산 완료"}
                    expect(outcome_cards).to_have_count(len(ids))
                    scored = bool(settlement and settlement["grade"]=="SCORED")
                    waiting = bool(settlement and not scored)
                    expect(cross_summary).to_have_text(compare_lines(scored, waiting))
                    check_periods(q("#outcome-periods"),seq,settlement)
                    check_fills(q("#outcome-periods"),seq,doc["orders"],book["realized"])
                    if latest:
                        screenshot("outcome-periods",q("#outcome-periods"))
                    for i,row in enumerate(doc["items"]):
                        card = outcome_cards.nth(i)
                        expect(card).to_have_attribute("data-state",row["state"])
                        expect(card).to_have_attribute("data-seq",str(row["seq"]))
                        expect(card.locator("summary")).to_contain_text(f'제출 #{row["seq"]}')
                        expect(card.locator("summary")).to_contain_text(labels[row["state"]])
                        if not card.evaluate("n=>n.open"):
                            card.locator("summary").tap()
                        assert ("순손익" in card.inner_text())==(row["state"]=="CLOSED")
                        if state=="NO_ORDER":
                            assert row["screening"]=={"reason":"READY","reasons":[]}
                            check_ready_screen(card)
                        elif row["state"]!="NO_ORDER":
                            assert "screening" not in row
                        signal=submissions[i]
                        ballots=card.locator(".line[data-agent]")
                        if row["state"]!="CLOSED":
                            assert card.get_attribute("data-cross") is None
                            expect(card).not_to_contain_text("6봉 방향")
                            expect(card).not_to_contain_text("정산 후 방향 평가 대기")
                        elif waiting:
                            expect(card).to_have_attribute("data-cross","waiting")
                            expect(card).to_contain_text("정산 후 방향 평가 대기")
                            expect(card).not_to_contain_text("6봉 방향 적중")
                            expect(card).not_to_contain_text("6봉 방향 오판")
                        else:
                            assert signal["status"]=="SCORED" and signal["decision"]=="LONG"
                            assert signal["change_pct"]<0 if mobile else signal["change_pct"]>0
                            assert settlement["gross"]>0 and (settlement["net"]>0 if mobile else settlement["net"]<0)
                            expect(card).to_have_attribute("data-cross","miss_profit" if mobile else "hit_cost_loss")
                            expect(card).to_contain_text("6봉 방향 오판 · 순이익" if mobile else "6봉 방향 적중 · 순손실")
                        if signal["status"]!="SCORED":
                            expect(ballots).to_have_count(0)
                            continue
                        expect(card.locator("summary")).to_contain_text("COMMANDER")
                        expect(ballots).to_have_count(7)
                        assert ballots.evaluate_all("""nodes=>nodes.map(n=>{
                            const parts=[...n.children].map(c=>c.textContent)
                            return n.dataset.agent===parts[0]?parts:null
                        })""")==list(ballot_lines(signal))
                        # A legacy abstention has no directional vote. APEX
                        # completed a risk check with a genuine WAIT.
                        audit=q(f'#audit-items details[data-seq="{signal["seq"]}"]')
                        for container in (audit,card):
                            quant=container.locator('[data-agent=QUANT]')
                            expect(quant).to_contain_text("판단 유보")
                            expect(quant).not_to_contain_text("관망")
                            expect(quant).to_contain_text("방향 평가 제외")
                            expect(container.locator('[data-agent=APEX]')).to_contain_text("관망")
                        screenshot("outcome-roles",ballots.first)
                    for order in orders:
                        label = "매수" if order["side"]=="BUY" else "매도"
                        expect(outcome_cards.last).to_contain_text(f'{label} #{order["seq"]}')
                    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                    assert outcome_cards.evaluate_all("ns=>ns.every(n=>n.scrollWidth<=n.clientWidth+1)")
                    if latest:
                        screenshot("outcome-comparison",q("#outcome-status"))
                    else:
                        screenshot("outcome-"+state.lower(),outcome_cards.last)
                        if waiting:
                            expect(q("#outcome-summary")).to_contain_text("평가 마감 대기 · 청산 1건 · 순손익")
                            outcome_filter(current["owner"],"pending_grade","CLOSED")
                            outcome_filter(current["owner"],"due",None)
                            for value in ("hit_loss","miss_profit","waiting"):
                                outcome_filter(current["owner"],value,"CLOSED" if value=="waiting" else None)
                            expect(outcome_cards).to_have_attribute("data-cross","waiting")
                        save_library(current)
                        if waiting:
                            expect(q("#outcome-filter")).to_have_value("waiting")
                    return current

                def check_same_close(latest, reason, seq):
                    # The observer can pass a fresh preflight without clearing
                    # either the earlier buy or the first control veto.
                    proposal = latest["paper"]["proposal"]
                    assert proposal["reason"]==reason and not proposal["eligible"]
                    assert proposal["decision"]=="LONG" and proposal["seq"]==latest["version"]
                    reopen()
                    expect(q("#paper-buy")).to_be_disabled()
                    if reason=="SHIELD_VETO":
                        veto = proposal["slot_veto"]
                        assert veto["seq"]==seq and veto["agent"]=="SHIELD"
                        assert set(veto["reasons"])=={"MISSING_LEDGER","MISSING_RISK"}
                        for note in (f"같은 봉의 15인 회의 #{seq}", "모의 원장 누락", "위험 한도 누락",
                                     "다음 확정봉에서 위험을 다시 검토하세요."):
                            expect(q("#paper-block")).to_contain_text(note)
                    else:
                        assert "slot_veto" not in proposal
                        expect(q("#paper-block")).not_to_contain_text("같은 봉의 15인 회의")
                    q("#team-audit > summary").tap()
                    current = review(kind="outcome")
                    assert (current["owner"],current["version"])==(latest["owner"],latest["version"])
                    doc = current["outcomes"]
                    row = doc["items"][0]
                    assert row["state"]=="NO_ORDER" and row["seq"]==latest["version"]
                    block = dict(reason=reason,seq=seq)
                    assert row["screening"]==dict(reason="READY",reasons=[],block=block)
                    assert not doc["settlements"]
                    if reason=="USED":
                        prior, = doc["orders"]
                        assert prior["seq"]==seq and prior["status"]=="CANCELLED"
                    else:
                        assert not doc["orders"]
                    card = outcome_cards.first
                    expect(card).to_have_attribute("data-seq",str(row["seq"]))
                    text = check_ready_screen(card,block)
                    assert card.evaluate("n=>n.scrollWidth<=n.clientWidth+1")
                    veto = reason=="SHIELD_VETO"
                    outcome_filter(current["owner"],"shield","NO_ORDER" if veto else None)
                    totals = q("#outcome-summary")
                    if veto:
                        expect(totals).to_contain_text(SAME_CLOSE_SHIELD)
                        expect(totals).to_contain_text("BTC 30분 · 미평가 1건 · 중복 제외 0건")
                        expect(totals).to_contain_text(SHIELD_NOTE)
                        assert totals.evaluate("n=>n.scrollWidth<=n.clientWidth+1")
                        expect(card).to_have_attribute("data-seq",str(row["seq"]))
                    else:
                        expect(totals).not_to_contain_text("SHIELD 기록")
                        outcome_filter(current["owner"],"no_order","NO_ORDER")
                    if mobile:
                        screenshot("outcome-"+reason.lower(),card)
                    with page.expect_download() as file:
                        assert review("export",kind="outcome")==current
                    transcript = file.value.path().read_text(encoding="utf-8")
                    assert text in transcript and "진입 검토 가능" not in transcript
                    assert (SAME_CLOSE_SHIELD in transcript)==veto and (SHIELD_NOTE in transcript)==veto
                    expect(q("#outcome-filter")).to_have_value("shield" if veto else "no_order")
                    save_library(current)

                def vetoed_submission():
                    # Separate session. Record the missing observer during
                    # research, then restore it for the seven-person meeting.
                    account, header = accounts.handle({"action":"create"},"",None)
                    cookie = header.split(";",1)[0]
                    store = DeskStore(accounts)
                    missing = dict(app.report(),observations={})
                    with patch("agents.analysis_team_session.first_round",new=_local):
                        for i,action in enumerate(("research","review","finish","convene","submit")):
                            body = dict(action=action,owner=account["id"],expected=i,request_id=f"{i+1:032x}",
                                        agent="ALL",source="BYBIT",close_ms=missing["market"]["close_ms"])
                            latest = store.handle(cookie,body,(lambda:missing) if i<3 else app.report)
                            if action=="review":
                                assert latest["team"]["review"]["shield_veto"] is True
                    page.context.add_cookies([dict(name=accounts.name,value=cookie.split("=",1)[1],
                                                   url=base,httpOnly=True,sameSite="Strict")])
                    return latest

                def partial_account():
                    # Separate journal so the existing full-exit and MEMORY
                    # scenarios continue to use their own, later sell order.
                    account, header = accounts.handle({"action":"create"},"",None)
                    cookie = header.split(";",1)[0]
                    store = DeskStore(accounts)
                    version = 0

                    def run(action,**fields):
                        nonlocal version
                        body = dict(action=action,owner=account["id"],expected=version,
                                    request_id=f"{version+1:032x}",**fields)
                        result = store.handle(cookie,body,app.report)
                        version = result["version"]
                        return result["paper"]

                    for action in ("convene","submit"):
                        run(action,agent="ALL",source="BYBIT",close_ms=END)
                    run("paper_buy",submission=2,mode="MARKET")
                    return run,cookie.split("=",1)[1]

                def check_partial_sale(book,session):
                    assert book["pending"]["side"]=="SELL" and book["pending"]["status"]=="PARTIAL"
                    assert isclose(book["quantity"],.15) and not book["closed"]
                    other = browser.new_page(viewport=page.viewport_size,has_touch=True,is_mobile=mobile)
                    other.on("pageerror",lambda exc:errors.append(str(exc)))
                    try:
                        other.context.add_cookies([dict(name=accounts.name,value=session,url=base,
                                                        httpOnly=True,sameSite="Strict")])
                        other.goto(base+"/dashboard")
                        other.locator("#ballots [data-inspect=COMMANDER]").tap()
                        other.locator("#desk-tabs [value=team]").tap()
                        other.locator("#team-audit > summary").tap()
                        current = review(kind="outcome",surface=other)
                        doc = current["outcomes"]
                        row, = doc["items"]
                        assert row["state"]=="EXITING" and isclose(row["sold"],.1)
                        periods = other.locator("#outcome-periods")
                        check_periods(periods)
                        lines = check_fills(periods,row["seq"],doc["orders"],book["realized"])
                        assert lines
                        with other.expect_download() as download:
                            assert review("export",kind="outcome",surface=other)==current
                        text = download.value.path().read_text(encoding="utf-8")
                        assert "주별·월별 청산 손익" not in text and "주별·월별 실현 손익" in text
                        assert all(line in text for line in lines)
                        save_library(current,other)
                        print("Open partial sale, KST fee allocation, live totals, TXT and JSON OK", flush=True)
                    finally:
                        other.close()

                def check_comparison(latest, settlement):
                    # A newer, orderless submission must never inherit the older settlement.
                    session, = [c for c in page.context.cookies(base) if c["name"]==accounts.name]
                    cookie = accounts.name+"="+session["value"]
                    journal = DeskStore(accounts).journal
                    before = journal.read(cookie,latest["owner"])
                    current = check_outcome("CLOSED",closed,sale,buy,settlement=settlement,latest=latest)
                    fill_lines = q("#outcome-periods .paper-fills").locator("summary, p").all_text_contents()[1:]
                    version, owner = current["version"], current["owner"]
                    fields = dict(owner=owner,expected=version)
                    for value,state in (("closed","CLOSED"),("active",None),("waiting",None),
                                        ("hit_loss",None if mobile else "CLOSED"),
                                        ("miss_profit","CLOSED" if mobile else None),("no_order","NO_ORDER")):
                        outcome_filter(owner,value,state)
                        if state=="CLOSED":
                            expect(outcome_cards).to_have_attribute("data-seq",str(settlement["submission"]))
                            expect(outcome_cards).to_have_attribute("data-cross","miss_profit" if mobile else "hit_cost_loss")
                        expect(cross_summary).to_have_text(compare_lines(True,False))
                    with page.expect_download() as download:
                        assert review("export",kind="outcome")==current
                    assert download.value.suggested_filename==f"space-bar-outcomes-v{version}.txt"
                    raw = download.value.path().read_text(encoding="utf-8")
                    for line in compare_lines(True,False):
                        assert raw.count(line)==1
                    cross = "6봉 방향 오판 · 순이익" if mobile else "6봉 방향 적중 · 순손실"
                    assert raw.count(cross)==1 and cross in raw.partition(f'제출 #{settlement["submission"]} · COMMANDER')[-1]
                    assert "주별·월별 청산 손익" in raw and raw.count(f'청산 기록 #{settlement["sync_seq"]} · ')==2
                    assert "주별·월별 실현 손익" in raw and fill_lines and all(line in raw for line in fill_lines)
                    seq = settlement["submission"]
                    for value in (f"제출 #{version}",f"제출 #{seq}","주문 없음","청산 완료",str(settlement["net"])+" USDT"):
                        assert value in raw
                    signal,=[r for r in current["outcomes"]["audit"]["items"] if r["seq"]==seq]
                    assert signal["status"]=="SCORED" and raw.count("7인 담당자별 방향")==1
                    for line in ballot_lines(signal):
                        assert " ".join(line) in raw
                    assert all(r["reference"] not in raw for r in signal["rows"])
                    assert not any(k in raw for k in (owner,"request_id","frame_id","question","meeting_id"))

                    save_library(current)
                    expect(q("#outcome-filter")).to_have_value("no_order")
                    count = len(downloads)
                    original = analysis_trade_review.outcomes
                    def forged_abstention(events,now):
                        result=original(events,now)
                        scored=next(r for r in result["audit"]["items"] if r["seq"]==seq)
                        quant=next(r for r in scored["rows"] if r["agent"]=="QUANT")
                        quant.update(direction="LONG",hit=scored["change_pct"]>0)
                        return result
                    for button in ("#outcome-export","#outcome-library"):
                        with patch.object(analysis_trade_review,"outcomes",side_effect=forged_abstention):
                            q(button).tap()
                            expect(q("#outcome-status")).to_contain_text("저장 실패")
                            expect(outcome_cards).to_have_count(0)
                            expect(q("#outcome-library")).to_be_hidden()
                        assert review(kind="outcome")==current
                        expect(outcome_cards).to_have_count(2)
                    def tamper(events,now):
                        result = original(events,now)
                        result["items"][0]["settlement_seq"] = settlement["sync_seq"]
                        return result
                    with patch.object(analysis_trade_review,"outcomes",side_effect=tamper):
                        q("#outcome-export").tap()
                        expect(q("#outcome-status")).to_contain_text("저장 실패")
                        expect(outcome_cards).to_have_count(0)
                        expect(q("#outcome-export")).to_be_hidden()
                        # Mobile explicitly halted after the first partial fill.
                        assert latest["risk"]["halted"] is mobile
                        if mobile:
                            expect(q("#risk-stop")).to_be_hidden()
                            expect(q("#risk-status")).to_contain_text("긴급 정지")
                        else:
                            expect(q("#risk-stop")).to_be_enabled()
                    with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                                              r.request.post_data_json["action"]=="view") as refresh:
                        q("#outcome-refresh").tap()
                    assert refresh.value.json()["paper"]==latest["paper"]
                    for question,target in ((f"7인 제출 #{seq} 체결 결과 보여줘",seq),("7인 제출 결과 비교",None)):
                        q("#desk-tabs [value=detail]").tap()
                        expect(outcome_cards).to_have_count(0)
                        q("#desk-question").fill(question)
                        with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                                                  r.request.post_data_json["action"]=="assist") as route, \
                             page.expect_response(lambda r:r.url.endswith("/api/desk") and
                                                  r.request.post_data_json["action"]=="outcomes") as result:
                            q("#desk-assist").tap()
                        assert route.value.request.post_data_json==dict(action="assist",question=question,**fields)
                        assert route.value.json()["suggestion"]==dict(view="OUTCOMES",seq=target)
                        assert result.value.request.post_data_json==dict(action="outcomes",**fields)
                        assert result.value.json()==current
                        expect(outcome_cards).to_have_count(2)
                        if target:
                            expect(outcome_cards.last).to_have_attribute("data-seq",str(target))
                            expect(outcome_cards.last).to_have_js_property("open",True)
                            expect(outcome_cards.last.locator("summary")).to_be_in_viewport()
                            screenshot("outcome-lookup",outcome_cards.last)
                    assert len(downloads)==count and journal.read(cookie,owner)==before

                def orders(book, *requests, grade="PENDING"):
                    body = review(kind="order")
                    report = body["order_review"]
                    assert report["source"]=="BYBIT" and report["symbol"]=="BTCUSDT"
                    assert report["asof_ms"]==int(clock[0].timestamp()*1000)
                    rows = report["items"]
                    cards = q("#order-items details")
                    expect(cards).to_have_count(len(requests))
                    for i,(row,order) in enumerate(zip(rows,requests,strict=True)):
                        assert all(row[k]==order[k] for k in order if k not in ("status","remaining"))
                        history = [r for r in reversed(book["history"]) if r["seq"]==order["seq"]]
                        assert row["history"]==history and row["grade"]==grade
                        assert row["submission"]==submitted["proposal"]["seq"]
                        assert abs(row["quantity"]-sum(r["quantity"] for r in history)-row["remaining"])<1e-10
                        expected = (book["pending"]["status"] if book["pending"] and
                                    book["pending"]["seq"]==row["seq"] else history[-1]["status"])
                        assert row["status"]==expected
                        card = cards.nth(i)
                        expect(card).to_have_attribute("data-grade",grade)
                        expect(card).to_have_attribute("data-status",expected)
                        expect(card).to_have_attribute("data-side",order["side"])
                        label = "매수" if order["side"]=="BUY" else "매도"
                        expect(card.locator("summary")).to_contain_text(
                            f'{label} #{order["seq"]} · 7인 제출 #{row["submission"]}')
                    if rows:
                        expect(q("#order-status")).to_contain_text(f"모의 주문 {len(rows)}건")
                        expect(q("#order-export")).to_be_enabled()
                        assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                    return body

                def export_orders(current):
                    with page.expect_download() as download:
                        assert review("export",kind="order")==current
                    assert download.value.suggested_filename==f'space-bar-orders-v{current["version"]}.txt'
                    text = download.value.path().read_text(encoding="utf-8")
                    for private in (current["owner"],"request_id","meeting_id","frame_id"):
                        assert private not in text
                    for row in current["order_review"]["items"]:
                        assert f'주문 수량 {row["quantity"]} BTC' in text
                        assert f'7인 제출 #{row["submission"]}' in text
                        for fill in row["history"]:
                            if fill["quantity"]:
                                assert f'체결가 {fill["price"]} USDT' in text
                                assert f'수수료 {fill["fee"]} USDT' in text
                    return text

                def ask_orders(question, current, seq):
                    q("#desk-tabs [value=detail]").tap()
                    expect(q("#order-items")).to_be_empty()
                    q("#desk-question").fill(question)
                    # A lookup must not submit an order, persist the question or
                    # forward its text to the journal export.
                    calls = []
                    def record(response):
                        if response.url.endswith("/api/desk"):
                            calls.append(response)
                    page.on("response",record)
                    try:
                        q("#desk-assist").tap()
                        expect(q("#order-status")).to_contain_text(
                            f"주문 #{seq}" if seq is not None else "모의 주문 2건")
                        expect(q("#order-review")).to_be_enabled()
                    finally:
                        page.remove_listener("response",record)
                    route, response = calls
                    fields = dict(owner=current["owner"],expected=current["version"])
                    assert route.request.post_data_json==dict(action="assist",question=question,**fields)
                    assert route.json()["suggestion"]==dict(view="ORDERS",seq=seq)
                    assert response.request.post_data_json==dict(action="order_review",**fields)
                    assert response.json()==current
                    expect(q("#team-audit")).to_have_js_property("open",True)
                    if seq is not None:
                        expect(q("#order-export")).to_be_hidden()

                def request(action, *, full=False):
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
                    response = result.json()
                    book = response["paper"]
                    assert book["paper_only"] and not book["orders_enabled"]
                    return response if full else book

                def check_observer_gate(proposal):
                    # A previously approved proposal may still match the public
                    # candle after the independent observer becomes unavailable.
                    feed = q("#risk-feed")
                    expect(feed).to_have_attribute("data-state","MATCHED")
                    expect(q("#paper-buy")).to_be_enabled()
                    if not feed.evaluate("n=>n.open"):
                        feed.locator("summary").tap()
                    actions = []

                    def track(req):
                        if req.url.endswith("/api/desk"):
                            actions.append(req.post_data_json["action"])

                    def poll(state):
                        with page.expect_response("**/api/analysis") as reply:
                            q("#risk-feed-refresh").tap()
                        response = reply.value
                        assert response.ok and response.request.method=="GET"
                        report = response.json()
                        assert report["market"]["close_ms"]==proposal["close_ms"]
                        assert report["desk"]["observer"]["state"]==state
                        expect(q("#refresh:enabled")).to_have_count(1)
                        expect(feed).to_have_attribute("data-state",state)
                        expect(q("#paper-mode")).to_have_value(mode)

                    page.on("request",track)
                    try:
                        with app.lock:
                            saved = app.observations.pop("bybit")
                        try:
                            poll("PENDING")
                            expect(q("#paper-buy")).to_be_disabled()
                            expect(q("#paper-mode")).to_be_disabled()
                        finally:
                            with app.lock:
                                app.observations["bybit"] = saved
                        poll("MATCHED")
                        expect(q("#paper-buy")).to_be_enabled()
                        expect(q("#paper-mode")).to_be_enabled()
                        assert set(actions) <= {"watch"}, actions
                    finally:
                        page.remove_listener("request",track)
                    feed.locator("summary").tap()

                def question_about_entry(research, order, event_seq):
                    team = research["team"]
                    opinion, = [r for r in team["opinions"] if r["agent"]=="MEMORY"]
                    assert opinion["metrics"]["entry_count"]==1
                    entry = opinion["metrics"]["entry_last"]
                    for key in ("seq","submission","signal_ms","created_ms","status","quantity","remaining"):
                        assert entry[key]==order[key]
                    assert entry["mode"]==mode and entry["event_seq"]==event_seq
                    assert entry["at_ms"]==order["history"][-1]["at_ms"]<=entry["recorded_ms"]<team["close_ms"]
                    assert entry["filled"]==sum(f["quantity"] for f in order["history"])
                    assert entry["fees"]==sum(f["fee"] for f in order["history"])
                    assert all("entry_last" not in r["metrics"] for r in team["opinions"] if r!=opinion)
                    card = q("#memory-entry")
                    expect(card).to_have_attribute("data-status",entry["status"])
                    reason = "관리자 긴급 정지" if mobile else "전량 체결"
                    for text in ("매수 #3 · 7인 제출 #2",reason,"시장가","주문 수량","체결 수량","매수 수수료",
                                 "취소 잔량" if mobile else "미체결 잔량"):
                        expect(card).to_contain_text(text)
                    if mobile:
                        expect(card).to_contain_text("부분 체결 후 잔량 취소")
                        expect(card).to_contain_text("0.25 BTC")
                    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                    screenshot("memory-entry",card)

                    question = "이 회의 이전의 마지막 모의 매수 주문은 어떻게 처리됐어?"
                    calls = []
                    def monitor(req):
                        if req.url.endswith("/api/desk"):
                            # Auto-sync checks the journal version independently
                            # of the form, including while a screenshot is taken.
                            if req.post_data_json["action"] != "watch":
                                calls.append(req.post_data_json["action"])
                    page.on("request",monitor)
                    try:
                        q("#memory-entry-ask").tap()
                        for key,value in (("round",str(team["seq"])),("agent","MEMORY"),
                                          ("task","ASK"),("question",question)):
                            expect(q("#brief-"+key)).to_have_value(value)
                        assert not calls
                        with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                                                  r.request.post_data_json["action"]=="brief") as reply:
                            q("#brief-send").tap()
                        assert reply.value.ok and reply.value.headers["cache-control"]=="no-store"
                        saved = reply.value.json()
                        assert saved["version"]==research["version"]+1
                        assert saved["paper_only"] and not saved["orders_enabled"]
                        assert all(saved[k]==research[k] for k in ("owner","team","events","paper","risk","audit"))
                        item, = saved["dialogue"]["items"]
                        assert item["round_seq"]==team["seq"] and item["seq"]==saved["version"]
                        assert item["question"]==question and item["task"]=="ASK" and item["agent"]=="MEMORY"
                        answer, = item["replies"]
                        assert answer["reference"]==opinion["opinion_id"] and answer["agent"]=="MEMORY"
                        rendered = q('#brief-items .brief-answer[data-agent=MEMORY]')
                        for text in ("매수 #3","7인 제출 #2",reason,f'체결량 {entry["filled"]:.10g} BTC',
                                     f'잔량 {entry["remaining"]:.10g} BTC',f'매수 수수료 {entry["fees"]:.10g} USDT',
                                     f'기록 #{event_seq}',answer["reference"][:12]):
                            expect(rendered).to_contain_text(text)
                        expect(rendered).not_to_contain_text(answer["reference"])
                        expect(rendered).not_to_contain_text(saved["owner"])
                        screenshot("memory-answer",q("#brief-items details"))
                        assert calls==["brief"], calls
                    finally:
                        page.remove_listener("request",monitor)
                    return answer

                def ask_memory(research, latest, question):
                    q("#desk-tabs [value=detail]").tap()
                    q("#desk-question").fill(question)
                    with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                                              r.request.post_data_json["action"]=="assist") as route:
                        q("#desk-assist").tap()
                    assert route.value.json()["suggestion"]==dict(view="BRIEF",agent="MEMORY",task="ASK")
                    expect(q("#brief-round")).to_have_value(str(research["team"]["seq"]))
                    expect(q("#brief-agent")).to_have_value("MEMORY")
                    expect(q("#brief-task")).to_have_value("ASK")
                    expect(q("#brief-question")).to_have_value(question)
                    with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                                              r.request.post_data_json["action"]=="brief") as response:
                        q("#brief-send").tap()
                    assert response.value.ok and response.value.headers["cache-control"]=="no-store"
                    assert response.value.request.post_data_json["expected"]==latest["version"]
                    saved = response.value.json()
                    assert saved["version"]==latest["version"]+1 and not saved["orders_enabled"]
                    assert saved["paper_only"] and all(saved[k]==latest[k] for k in
                                                       ("owner","team","events","paper","risk","audit"))
                    assert saved["dialogue"]["items"][:-1]==latest["dialogue"]["items"]
                    item = saved["dialogue"]["items"][-1]
                    assert item["question"]==question and item["round_seq"]==research["team"]["seq"]
                    assert item["seq"]==saved["version"] and item["agent"]=="MEMORY" and item["task"]=="ASK"
                    reply, = item["replies"]
                    assert reply["reference"]==next(o["opinion_id"] for o in research["team"]["opinions"]
                                                   if o["agent"]=="MEMORY")
                    node = q(f'#brief-items details[data-seq="{item["seq"]}"] .brief-answer')
                    expect(node).to_have_attribute("data-agent","MEMORY")
                    return saved, reply, node

                def ask_about_sale(research, settled, latest):
                    # The market data and a newer submission have moved on.
                    # The reply still has to use the original round's SELL.
                    sale, buy = settled["order_review"]["items"]
                    assert sale["side"]=="SELL" and buy["side"]=="BUY"
                    quantity = sum(f["quantity"] for f in sale["history"])
                    fees = sum(f["fee"] for f in sale["history"])
                    question = f'7인 제출 #{sale["submission"]} 매도 수수료'
                    saved, reply, node = ask_memory(research, latest, question)
                    for text in (f'최근 매도 #{sale["seq"]}',f'체결량 {quantity:.10g} BTC',"잔량 0 BTC",
                                 f'매도 수수료 {fees:.10g} USDT',f'전량 청산 기록 #{sale["settled_seq"]}'):
                        expect(node).to_contain_text(text)
                    if buy["remaining"]:
                        expect(node).not_to_contain_text(f'잔량 {buy["remaining"]:.10g} BTC')
                    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                    screenshot("memory-sale",node)
                    reopen()
                    q("#brief-open").tap()
                    expect(node).to_contain_text(reply["answer"].removesuffix("의견 ID "+reply["reference"]).strip())
                    print("WebKit 320" if mobile else "Chromium 1320",
                          "MEMORY sell fees, remaining quantity, original round and reload OK",flush=True)
                    return saved

                overview = "당시 개인 원장 기준 전체 제출 결과는?"

                def consult_overview(research, settlement):
                    q("#brief-direct").tap()
                    q("#team-agent").select_option("MEMORY")
                    chip = q("#memory-prompts input").nth(2)
                    expect(chip).to_have_value("전체 제출")
                    expect(chip).to_be_visible()
                    assert chip.evaluate("n=>n.offsetHeight>=44 && n.scrollWidth<=n.clientWidth+1")
                    chip.tap()
                    expect(q("#team-question")).to_have_value(overview)
                    expect(q("#memory-prompts")).to_be_hidden()
                    with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                                              r.request.post_data_json["action"]=="consult") as response:
                        q("#team-ask button").tap()
                    assert response.value.ok and response.value.headers["cache-control"]=="no-store"
                    saved = response.value.json()
                    assert saved["team"]["seq"]==research["team"]["seq"]
                    assert saved["team"]["opinions"]==research["team"]["opinions"]
                    assert saved["paper_only"] and not saved["orders_enabled"] and saved["paper"]==research["paper"]
                    item, = saved["team"]["questions"]
                    assert item["agent"]=="MEMORY" and item["question"]==overview
                    assert item["reference"]==next(o["opinion_id"] for o in research["team"]["opinions"]
                                                   if o["agent"]=="MEMORY")
                    node = q("#team-questions .desk-speech")
                    cutoff = datetime.fromtimestamp(research["team"]["close_ms"]/1000, timezone(timedelta(hours=9)))
                    net = f'{settlement["net"]:+.9g} USDT'
                    for text in (f"전체 7인 제출 1건 · {cutoff:%Y-%m-%d %H:%M} KST 마감 전 기록 기준",
                                 "출처 · Bybit 1건 · CSV 0건", "주문 없음 0건", "매도 중 0건 · 청산 완료 1건",
                                 "가격 평가 · 완료 0건 · 기간 대기 1건", "방향 표본 없음",
                                 f'7인 제출 #{settlement["submission"]} · 청산 기록 #{settlement["sync_seq"]}',
                                 "실현 순손익 "+net):
                        expect(node).to_contain_text(text)
                    expect(node).not_to_contain_text(saved["owner"])
                    assert net in node.locator(".answer-citation").all_text_contents()
                    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                    screenshot("ledger-overview",node)
                    return item["answer"]

                def ask_about_period(research, settlement, latest):
                    saved, reply, node = ask_memory(research, latest, "이번 달 손실 원인을 분석해줘.")
                    # Use the verified paper settlement, never the later six-bar price result.
                    kst = timezone(timedelta(hours=9))
                    cutoff = datetime.fromtimestamp(research["team"]["close_ms"]/1000, kst)
                    closed = datetime.fromtimestamp(settlement["closed_ms"]/1000, kst)
                    assert closed < cutoff and closed.date().replace(day=1)==cutoff.date().replace(day=1)
                    loss = settlement["net"]<0
                    for text in (f"이번 달 · {cutoff:%Y-%m-%d %H:%M} KST 마감 전 기록 기준",
                                 f"{cutoff:%Y-%m}-01부터 {cutoff:%Y-%m-%d %H:%M} KST 전까지 청산 기준",
                                 f"개인 모의 전량 청산 1건 중 손실 {int(loss)}건",
                                 f'비용 전 {settlement["gross"]:+.9g} USDT',
                                 f'실현 순손익 {settlement["net"]:+.9g} USDT',
                                 f'수수료 {settlement["fees"]:.9g} · 스프레드 {settlement["spread"]:.9g}',
                                 f'슬리피지 {settlement["slippage"]:.9g} USDT',
                                 "최대 손실은" if loss else "최근 청산은",
                                 f'7인 제출 #{settlement["submission"]} · 청산 기록 #{settlement["sync_seq"]}',
                                 f"({closed:%Y-%m-%d %H:%M} KST)", "미체결·보유·부분 매도는 제외합니다."):
                        assert text in reply["answer"]
                        expect(node).to_contain_text(text)
                    expect(node).to_contain_text(reply["reference"][:12])
                    expect(node).not_to_contain_text(saved["owner"])
                    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                    assert f'{settlement["net"]:+.9g} USDT' in node.locator(".answer-citation").all_text_contents()
                    screenshot("memory-period",node)
                    with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                                              r.request.post_data_json["action"]=="view") as restored:
                        reopen()
                    snapshot = restored.value.json()
                    assert all(snapshot[k]==saved[k] for k in ("version","dialogue","paper","team","risk","audit"))
                    q("#brief-open").tap()
                    expect(node).to_contain_text(reply["answer"].removesuffix("의견 ID "+reply["reference"]).strip())
                    print("WebKit 320" if mobile else "Chromium 1320",
                          "MEMORY monthly KST settlement, costs, citations and reload PASS", flush=True)
                    # The only settlement belongs to this month. An alias for
                    # the previous month must never fall back to that sale.
                    prior, prior_reply, prior_node = ask_memory(research, saved, "전월 개인 모의 손익")
                    expect(prior_node).to_contain_text("지난달 ·")
                    expect(prior_node).to_contain_text("이 기간에 확인된 개인 모의 전량 청산이 없습니다")
                    assert not any(k in prior_reply["answer"] for k in ("USDT", "주문 #", "청산 기록"))
                    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                    # The latest journal already has a price grade. This earlier
                    # round knows the settlement but cannot know that grade.
                    full, receipt, node = ask_memory(research, prior, "당시 개인 원장 기준 금월 손실 원인을 분석해줘.")
                    for text in ("당시 개인 원장 기준", "최근 기억 밖 0건", "평가 전 1건",
                                 f'실현 순손익 {settlement["net"]:+.9g} USDT'):
                        expect(node).to_contain_text(text)
                    expect(node).not_to_contain_text("평가 #")
                    expect(node).not_to_contain_text(full["owner"])
                    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                    screenshot("ledger-period",node)
                    reopen()
                    q("#brief-open").tap()
                    expect(prior_node).to_contain_text("이 기간에 확인된 개인 모의 전량 청산이 없습니다")
                    print("MEMORY previous and current KST month aliases, no unrelated sale after reload OK", flush=True)
                    expect(node).to_contain_text(receipt["answer"].removesuffix("의견 ID "+receipt["reference"]).strip())
                    print("WebKit 320" if mobile else "Chromium 1320",
                          "MEMORY ledger period draft, verified settlement, later grade excluded and reload OK", flush=True)
                    return full

                def review_entry(research, reference):
                    reviewed = request("review",full=True)
                    assert reviewed["version"]==research["version"]+2  # One BRIEF and one REVIEW.
                    assert reviewed["paper"]==research["paper"] and reviewed["risk"]==research["risk"]
                    team = reviewed["team"]
                    assert team["opinions"]==research["team"]["opinions"]
                    result = team["review"]
                    assert result["entry_blocked"] and not result["orders_enabled"] and not result["used_for_book"]
                    scene = reviewed["scene"]
                    assert scene["phase"]=="REVIEWED" and scene["seq"]==team["seq"]
                    event, = [e for e in scene["entries"] if e["kind"]=="REVIEW"]
                    assert event["seq"]==reviewed["version"]
                    turns = result["exchanges"]
                    i,j = [k for k,t in enumerate(turns) if t["reference"]==reference]
                    assert j==i+1
                    debate = q("#team-conclusion + details")
                    debate.locator("summary").tap()
                    for index,speaker,target in ((i,"AUDITOR","MEMORY"),(j,"MEMORY","AUDITOR")):
                        assert event["turns"][index]==dict(speaker=speaker,target=target,reference=reference)
                        speech = debate.locator(".desk-speech").nth(index)
                        expect(speech).to_contain_text(speaker+" → "+target)
                        expect(speech).to_contain_text(turns[index]["text"])
                        expect(speech).to_contain_text("매수 #3")
                        expect(speech).to_contain_text(reference[:12])
                    expect(speech).to_contain_text("관리자 긴급 정지" if mobile else "전량 체결")
                    screenshot("memory-exchange",debate.locator(".desk-speech").nth(i))
                    with page.expect_download() as file:
                        q("#team-export").tap()
                    raw = file.value.path().read_text(encoding="utf-8")
                    minutes = json.loads(raw)
                    assert minutes["review"]["exchanges"]==turns and minutes["seq"]==team["seq"]
                    assert minutes["paper_only"] and not minutes["orders_enabled"] and not minutes["used_for_book"]
                    assert reviewed["owner"] not in raw and "request_id" not in raw
                    # Jump from the seat to a recorded reply and back to the
                    # exact question. Neither navigation is a new consultation.
                    q("#research-floor>summary").tap()
                    seat = q("#floor-agents [data-agent=MEMORY]")
                    seat.tap()
                    expect(q("#floor-latest")).to_contain_text("답변 → AUDITOR")
                    expect(q("#floor-pair")).to_be_hidden()
                    q("#floor-latest").tap()
                    for step,(index,action) in enumerate(((j,"답변"),(i,"질문"),(j,"답변"))):
                        if step:
                            q("#floor-pair").tap()
                        expect(q("#floor-activity")).to_contain_text(f'{action} · 기록 #{event["seq"]}')
                        expect(q("#floor-turn")).to_contain_text(turns[index]["text"])
                        assert q("#floor-turn p").text_content()==turns[index]["text"]
                        if index==j:
                            units=q("#floor-turn .answer-amount")
                            expect(units).to_have_count(4)
                            assert all(part in token for token,part in zip(
                                units.all_text_contents(),("체결량","잔량","매수 수수료","KST"),strict=True))
                            assert units.evaluate_all("ns=>ns.every(n=>n.scrollWidth<=n.clientWidth)")
                        expect(q("#floor-reference")).to_contain_text(reference[:12])
                        expect(q("#floor-pair")).to_contain_text(turns[index]["target"])
                        assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                    screenshot("memory-floor",q("#floor-turn"))
                    q("#research-floor>summary").tap()

                page.goto(base+"/dashboard")
                open_team()
                expect(q("#desk-login")).to_be_visible()
                expect(q("#team-paper")).to_be_hidden()
                expect(q("#trade-review")).to_be_hidden()
                expect(q("#order-review")).to_be_hidden()
                expect(q("#outcome-review")).to_be_hidden()
                expect(q("#outcome-library")).to_be_hidden()
                expect(q("#memory-entry")).to_have_count(0)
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
                if mode=="LIMIT":
                    q("#team-audit > summary").tap()
                    assert not orders(submitted)["order_review"]["items"]
                    expect(q("#order-status")).to_contain_text("모의 주문이 없습니다")
                    expect(q("#order-export")).to_be_hidden()
                    check_outcome("NO_ORDER",submitted)
                    q("#team-audit > summary").tap()
                expect(q("#paper-performance")).to_contain_text("전량 매도까지 완료한 모의 거래가 없습니다.")
                q("#paper-terms summary").tap()
                expect(q("#paper-terms")).to_contain_text("200봉 이내 갱신을 권장합니다.")
                expect(q("#paper-terms")).to_contain_text("전량 보호 매도를 예약합니다.")
                q("#paper-terms summary").tap()
                q("#paper-mode").select_option(mode)
                if mode=="LIMIT":
                    check_observer_gate(submitted["proposal"])
                    print("Observer MATCHED to PENDING and back on unchanged close, preserved LIMIT OK",
                          "mobile" if mobile else "desktop", flush=True)
                pending = request("paper_buy")
                assert pending["pending"]["side"]=="BUY" and not pending["quantity"]
                assert pending["pending"]["limit"]==(submitted["proposal"]["price"] if mode=="LIMIT" else None)
                expect(q("#paper-buy")).to_be_hidden()
                expect(q("#paper-sync")).to_be_disabled()
                reopen()
                expect(q("#paper-pending")).to_contain_text("체결 대기")
                assert app.report()["observations"]["bybit"]["ledger"]==initial
                buy = pending["pending"]
                if mode=="LIMIT":
                    q("#team-audit > summary").tap()
                    placed, = orders(pending,buy)["order_review"]["items"]
                    assert not placed["history"] and placed["settled_seq"] is None
                    expect(q("#order-items")).to_contain_text("미체결 잔량")
                    check_outcome("PENDING",pending,buy)
                    cancelled = request("paper_cancel")
                    assert not cancelled["pending"] and cancelled["cash"]==submitted["cash"]
                    assert not cancelled["closed"]
                    expect(q("#paper-history")).to_contain_text("취소")
                    expect(q("#paper-buy")).to_be_disabled()
                    expect(q("#order-items")).to_be_empty()
                    expect(outcome_cards).to_have_count(0)
                    assert not review()["trade_review"]["items"]
                    expect(q("#trade-status")).to_contain_text("거래가 없습니다")
                    expect(q("#trade-export")).to_be_hidden()
                    report = orders(cancelled,buy)
                    expect(q("#order-items")).to_contain_text("사용자 취소")
                    assert report["order_review"]["items"][0]["settled_seq"] is None
                    screenshot("cancel",q("#order-items details"))
                    exported = export_orders(report)
                    assert "사용자 취소" in exported and f'취소 잔량 {buy["quantity"]} BTC' in exported
                    ask_orders("내 주문 3번은 왜 취소됐어?",report,buy["seq"])
                    expect(q("#order-items")).to_contain_text("사용자 취소")
                    expect(q("#order-items")).to_contain_text("취소 잔량")
                    check_outcome("UNFILLED",cancelled,buy)
                    q("#outcome-filter").select_option("unfilled")
                    expect(outcome_cards).to_have_attribute("data-state","UNFILLED")
                    q("#desk-tabs [value=meeting]").tap()
                    request("convene")
                    check_same_close(request("submit",full=True),"USED",buy["seq"])
                    check_same_close(vetoed_submission(),"SHIELD_VETO",1)
                    print("Same-close screening, cancelled buy, SHIELD veto, TXT and JSON PASS",flush=True)
                else:
                    split, session = partial_account()
                    advance(1)
                    advance(2)
                    split("paper_sync")
                    split("paper_cancel")
                    split("paper_sell")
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
                        q("#team-audit > summary").tap()
                        orders(stopped,buy)
                        expect(q("#order-items")).to_contain_text("변경 전 마감 봉 정산 필요")
                    first_sync = request("paper_sync",full=True)
                    partial = first_sync["paper"]
                    assert partial["quantity"]==.25
                    assert partial["fees"]>0 and partial["spread"]>0 and partial["slippage"]>0
                    if mobile:
                        assert partial["pending"] is None and partial["history"][0]["status"]=="CANCELLED"
                        expect(q("#paper-history")).to_contain_text("부분 체결")
                    else:
                        assert partial["pending"]["status"]=="PARTIAL"
                        expect(q("#paper-pending")).to_contain_text("부분 체결")
                    if not mobile:
                        q("#team-audit > summary").tap()
                    in_progress, = orders(partial,buy)["order_review"]["items"]
                    assert in_progress["settled_seq"] is None
                    expect(q("#order-items")).to_contain_text("부분 체결")
                    expect(q("#order-items")).to_contain_text("관리자 긴급 정지" if mobile else "미체결 잔량")
                    screenshot("partial",q("#order-items details"))
                    check_outcome("HELD",partial,buy)
                    advance(3)
                    reopen()
                    next_sync = request("paper_sync",full=True)
                    filled = next_sync["paper"]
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
                    q("#team-audit > summary").tap()
                    check_outcome("EXITING",sell,sell["pending"],buy)
                    advance(4)
                    check_partial_sale(split("paper_sync"),session)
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
                    sale = sell["pending"]
                    settled = orders(closed,sale,buy)
                    for order in settled["order_review"]["items"]:
                        assert order["settled_seq"]==settled["version"] and order["change_pct"] is None
                    check_outcome("CLOSED",closed,sale,buy,settlement=pending_review)
                    advance(6)
                    reopen()
                    expect(result).to_be_visible()
                    research = request("research",full=True)
                    q("#team-agent").select_option("MEMORY")
                    chips = q("#memory-prompts input")
                    expect(chips).to_have_count(6)
                    realized = "당시 개인 원장 기준 누적 실현 순손익은?"
                    monthly = "당시 개인 원장 기준 이번 달 부분 매도 포함 실현 순손익은?"
                    previous = "당시 개인 원장 기준 지난달 부분 매도 포함 실현 순손익은?"
                    for index, prompt in enumerate(("당시 개인 원장 기준 이번 주 손익은?",
                                                    "당시 개인 원장 기준 이번 달 손실 원인을 분석해줘.",
                                                    overview, realized, monthly, previous)):
                        chip = chips.nth(index)
                        assert chip.evaluate("n=>n.offsetHeight>=44 && n.scrollWidth<=n.clientWidth+1")
                        assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                        chip.tap()
                        expect(q("#team-question")).to_have_value(prompt)
                        expect(q("#memory-prompts")).to_be_hidden()
                        q("#team-question").fill("")
                    q("#team-agent").select_option("ATLAS")
                    expect(q("#memory-prompts")).to_be_hidden()
                    memory = q('#desk-team details[data-agent="MEMORY"]')
                    memory.locator("summary").tap()
                    for text in ("유효한 개인 모의 성과 수", "최근 모의 성과", "손익 원인", "전량 매도 요청", "총비용"):
                        expect(memory.locator(".desk-values")).to_contain_text(text)
                    answer = question_about_entry(research,settled["order_review"]["items"][-1],
                                                  (first_sync if mobile else next_sync)["version"])
                    review_entry(research,answer["reference"])
                    frozen_overview = consult_overview(research,pending_review)
                    advance(7)
                    reopen()
                    expect(q("#team-questions")).to_contain_text(frozen_overview.split(" 의견 ID ")[0])
                    q("#brief-open").tap()
                    expect(q("#brief-items .brief-answer")).to_contain_text(
                        answer["answer"].removesuffix("의견 ID "+answer["reference"]).strip())
                    q("#team-audit > summary").tap()
                    expect(q("#trade-items")).to_be_empty()
                    expect(q("#order-items")).to_be_empty()
                    ready = review()
                    expect(q("#trade-items")).to_contain_text("평가 가능")
                    assert ready["trade_review"]["items"][0]["grade"]=="READY"
                    assert orders(closed,sale,buy,grade="READY")["version"]==ready["version"]
                    mature = review(kind="outcome")
                    assert mature["version"]==ready["version"]
                    due_note = "마감 후 미평가 · 청산 1건 · 순손익"
                    totals = q("#outcome-summary")
                    expect(totals).to_contain_text(due_note)
                    expect(totals).to_contain_text("마감 후 미평가 · 가장 이른 마감")
                    expect(totals).not_to_contain_text("평가 마감 대기 · 청산")
                    outcome_filter(mature["owner"],"pending_grade",None)
                    outcome_filter(mature["owner"],"due","CLOSED")
                    value = totals.locator(".period-value")
                    expect(value).to_have_count(1)
                    assert value.evaluate("""node=>{
                        const r=document.createRange()
                        r.selectNodeContents(node)
                        return r.getClientRects().length===1 && node.scrollWidth<=node.clientWidth+1
                    }""")
                    screenshot("outcome-due",totals)
                    with page.expect_download() as file:
                        assert review("export",kind="outcome")["outcomes"]==mature["outcomes"]
                    lines = file.value.path().read_text(encoding="utf-8")
                    assert due_note in lines and "마감 후 미평가 · 가장 이른 마감" in lines
                    expect(q("#outcome-filter")).to_have_value("due")
                    print("Frozen deadlines before scoring, personal exit, saved TXT and filters OK",flush=True)
                    with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                                              r.request.post_data_json["action"]=="audit") as audited:
                        q("#audit-run").tap()
                    saved = audited.value.json()
                    assert saved["version"]==ready["version"]+1 and saved["paper"]==closed
                    expect(q("#trade-items")).to_be_empty()
                    expect(q("#order-items")).to_be_empty()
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
                    screenshot("review",q("#trade-status"))
                    if capture and mobile:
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
                    report = orders(closed,sale,buy,grade="SCORED")
                    assert report["version"]==saved["version"]
                    for order in report["order_review"]["items"]:
                        assert order["settled_seq"]==row["sync_seq"]
                        assert all(order[k]==row[k] for k in ("audit_seq","change_pct","start_ms","end_ms"))
                    cards = q("#order-items details")
                    expect(cards.first).to_contain_text("전량 매도 요청")
                    cards.last.locator("summary").tap()
                    for text in ("부분 체결",f'전량 청산 · 정산 #{row["sync_seq"]}',f'평가 #{row["audit_seq"]}'):
                        expect(cards.last).to_contain_text(text)
                    assert cards.locator(".trade-pair span:last-child").evaluate_all(
                        "nodes=>nodes.length>0 && nodes.every(n=>n.scrollWidth<=n.clientWidth+1)")
                    screenshot("orders",q("#order-status"))
                    screenshot("buy",cards.last)
                    text = export_orders(report)
                    assert str(row["change_pct"])+"%" in text and "부분 체결" in text
                    assert ("관리자 긴급 정지" in text)==mobile
                    # Reject tampered evidence and a stale version on the fresh export read.
                    original_orders = analysis_trade_review.order_review
                    def invalid_history(events,now):
                        data = original_orders(events,now)
                        data["items"][-1]["history"][0]["quantity"]+=1
                        return data
                    downloads = []
                    page.on("download",lambda file: downloads.append(file))
                    for error,notice in ((invalid_history,"저장 실패"),
                                         (OverflowError("TEAM_VERSION_CONFLICT"),"개인 기록이 변경"),
                                         (OverflowError("RESEARCH_BUSY"),"다른 조회가 진행 중"),
                                         (ValueError("ORDER_REVIEW_INVALID"),"기록 검증에 실패")):
                        with patch.object(analysis_trade_review,"order_review",side_effect=error):
                            q("#order-export").tap()
                            expect(q("#order-status")).to_contain_text(notice)
                            expect(q("#order-items")).to_be_empty()
                            expect(q("#order-export")).to_be_hidden()
                        with page.expect_response(lambda r:r.url.endswith("/api/desk") and
                                                  r.request.post_data_json["action"]=="view") as refresh:
                            q("#order-refresh").tap()
                        assert refresh.value.json()["paper"]==closed
                        assert review(kind="order")==report
                        expect(cards).to_have_count(2)
                    ask_orders("내 주문 3번 체결량",report,buy["seq"])
                    expect(cards).to_have_count(1)
                    expect(cards).to_have_attribute("data-seq",str(buy["seq"]))
                    expect(cards).to_have_js_property("open",True)
                    expect(cards).to_contain_text("부분 체결")
                    expect(cards).to_contain_text("0.25 BTC")
                    screenshot("lookup",q("#order-status"))
                    ask_orders("내 주문 99번은 왜 취소됐어?",report,99)
                    expect(q("#order-status")).to_contain_text("찾을 수 없습니다")
                    expect(q("#order-items")).to_be_empty()
                    ask_orders("모의 주문 회고 보여줘",report,None)
                    expect(cards).to_have_count(2)
                    expect(q("#order-export")).to_be_visible()
                    assert not downloads
                    q("#desk-tabs [value=meeting]").tap()
                    request("convene")
                    latest = request("submit",full=True)
                    assert latest["version"]==saved["version"]+2 and latest["paper"]["history"]==closed["history"]
                    q("#desk-tabs [value=team]").tap()
                    q("#team-audit > summary").tap()
                    check_comparison(latest,row)
                    after_sale = ask_about_sale(research,settled,latest)
                    after_period = ask_about_period(research,row,after_sale)
                    # An intervening price assessment and a second submission must
                    # not alter a new question addressed to the earlier round.
                    saved, reply, node = ask_memory(research,after_period,overview)
                    assert reply["answer"]==frozen_overview
                    reopen()
                    q("#brief-open").tap()
                    expect(node).to_contain_text(frozen_overview.split(" 의견 ID ")[0])
                    expect(node).not_to_contain_text(saved["owner"])
                    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                    print("WebKit 320" if mobile else "Chromium 1320",
                          "MEMORY overview chip, frozen price and order counts, reask and reload OK",flush=True)
                    # The selected round contains one complete exit. A later
                    # assessment cannot change realized cash at its cutoff.
                    updated, total, item = ask_memory(research, saved, realized)
                    net = f'{row["net"]:+.9g} USDT'
                    for text in ("전량 청산 1건", "누적 실현 순손익 "+net, "미실현 손익은 제외"):
                        expect(item).to_contain_text(text)
                    assert net in item.locator(".answer-citation").all_text_contents()
                    assert updated["paper"]==saved["paper"] and updated["risk"]==saved["risk"]
                    reopen()
                    q("#brief-open").tap()
                    expect(item).to_contain_text(total["answer"].removesuffix("의견 ID "+total["reference"]).strip())
                    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                    screenshot("ledger-realized",item)
                    print("MEMORY realized P&L from the earlier round, citations and reload OK",flush=True)
                    # The sale belongs to the execution month, even when queried
                    # from an earlier round after a later submission and score.
                    current, fill_reply, fill_item = ask_memory(research,updated,monthly)
                    sell_order, buy_order = settled["order_review"]["items"]
                    entry_cost = sum(h["fee"] for h in buy_order["history"])
                    exit_cost = sum(h["fee"] for h in sell_order["history"])
                    for text in ("매도 체결 기준 · 부분 매도 포함", "매도 체결 1건", "실현 순손익 "+net,
                                 f"배분 매수 수수료 {entry_cost:.9g} USDT", f"매도 수수료 {exit_cost:.9g} USDT",
                                 f'최근 체결 · 7인 제출 #{row["submission"]} · 매도 #{sell_order["seq"]}',
                                 f'정산 기록 #{row["sync_seq"]}', "미실현 손익은 제외"):
                        expect(fill_item).to_contain_text(text)
                    citations = fill_item.locator(".answer-citation").all_text_contents()
                    assert net in citations and f'정산 기록 #{row["sync_seq"]}' in citations
                    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                    screenshot("memory-fill-month",fill_item)
                    _, empty, empty_item = ask_memory(research,current,previous)
                    assert "USDT" not in empty["answer"] and "정산 기록" not in empty["answer"]
                    reopen()
                    q("#brief-open").tap()
                    expect(empty_item).to_contain_text("이 기간에 확인된 개인 모의 매도 체결이 없습니다.")
                    expect(fill_item).to_contain_text(fill_reply["answer"].split(" 의견 ID ")[0])
                    expect(fill_item).not_to_contain_text(current["owner"])
                    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                    print("MEMORY monthly sale fees, no ghost sale in previous month, reload OK",flush=True)
                    # Only a subsequent research round can include the later
                    # no-order submission. It cannot inherit the first exit.
                    advance(8)
                    reopen()
                    newer = request("research",full=True)
                    checked, answer, details = ask_memory(newer,newer,overview)
                    assert "미주문 내역" not in frozen_overview
                    assert checked["paper"]["history"] == updated["paper"]["history"]
                    for phrase in ("전체 7인 제출 2건", "주문 없음 1건", "청산 완료 1건",
                                   "미주문 내역 · 과거 CSV 0건", "실현 순손익 "+net):
                        expect(details).to_contain_text(phrase)
                    expect(details.locator(".answer-pattern").filter(has_text="미주문 내역")).to_have_count(1)
                    assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
                    reopen()
                    q("#brief-open").tap()
                    expect(details).to_contain_text(answer["answer"].split(" 의견 ID ")[0])
                    print("MEMORY later no-order submission isolated from prior exit after reload OK",flush=True)
                page.evaluate("window.dispatchEvent(new Event('offline'))")
                expect(q("#team-paper")).to_be_hidden()
                expect(q("#paper-history li")).to_have_count(0)
                expect(q("#paper-balance dd")).to_have_count(0)
                expect(q("#paper-performance")).to_be_empty()
                expect(q("#trade-items")).to_be_empty()
                expect(q("#trade-status")).to_be_empty()
                expect(q("#trade-export")).to_be_hidden()
                expect(q("#order-items")).to_be_empty()
                expect(q("#order-status")).to_be_empty()
                expect(q("#order-export")).to_be_hidden()
                expect(q("#order-refresh")).to_be_hidden()
                expect(q("#outcome-items")).to_be_empty()
                expect(q("#outcome-status")).to_be_empty()
                expect(q("#outcome-summary")).to_be_empty()
                expect(q("#outcome-periods")).to_be_empty()
                expect(q("#outcome-export")).to_be_hidden()
                expect(q("#outcome-library")).to_be_hidden()
                expect(q("#outcome-refresh")).to_be_hidden()
                expect(q("#memory-entry")).to_have_count(0)
                expect(q("#brief-items")).to_be_empty()
                page.close()
                assert not errors, errors
                print("Submission outcomes", "WebKit 320" if mobile else "Chromium 1320",
                      "NO_ORDER, PENDING, UNFILLED" if mode=="LIMIT" else
                      "HELD, EXITING, CLOSED, session filters, TXT, tamper, assist and no writes", "PASS", flush=True)
                print("Personal paper", mode, "WebKit 320" if mobile else "Chromium 1320",
                      "order review, TXT, Korean lookup, offline",
                      "cancel" if mode=="LIMIT" else "partial, settlement, MEMORY, AUDITOR, minutes, scoring, tamper and recovery",
                      "PASS", flush=True)
            paper_reader(browser,mobile,base,paper_files,capture)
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
