"""Optional browser check. Run from the repository root with PYTHONPATH=.:tests."""
from datetime import timedelta
import json
from pathlib import Path
import os
import tempfile
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from agents import paper_room_workers as workers
from agents.paper_room_daily import load_advisory
from agents.paper_room_advisors import Advisor
from agents.paper_room_monitor import server
from agents.paper_room_supervision import sample
from agents.paper_room_forward_votes import record
from test_paper_room_daily import seed_data
from agents.paper_room_observer import FAILURE_CODES, encode, observe
from test_paper_room_observer import NOW, market, rss
from test_paper_room_news_health import partial
from test_paper_room_venues import reference_market
from test_paper_room_paired_panels import reference_seed


def run(path):
    clock = [NOW.timestamp()]
    first = observe(path,provider="bybit",market_fetch=lambda _:market(),
                    news_fetch=rss,clock=lambda:NOW)
    log = path.with_suffix(".jsonl")
    log.write_text(encode(first)+"\n",encoding="utf-8")
    advisory = load_advisory(seed_data(),False)
    journal = path.with_name("votes.sqlite")
    record(path,log,journal,advisory,clock=lambda:NOW)
    checks = path.with_name("checks.jsonl")
    receipt = sample(path,log,journal,advisory,session="primary",clock=NOW.timestamp)
    checks.write_text(encode(receipt)+"\n",encoding="utf-8")
    peer,peer_log = path.with_name("okx.db"),path.with_name("okx.jsonl")
    initial = observe(peer,provider="okx",market_fetch=lambda _:reference_market(0),
                      news_fetch=rss,clock=lambda:NOW)
    peer_log.write_text(encode(initial)+"\n",encoding="utf-8")
    peer_model = load_advisory(reference_seed(),False)
    peer_journal = path.with_name("peer_votes.sqlite")
    record(peer,peer_log,peer_journal,peer_model,clock=lambda:NOW)
    isolated = os.environ.get("PAPER_TEST_WORKERS")=="1"
    httpd,token = server(path,isolate_traders=isolated,clock=lambda:clock[0],poll_log=log,advisory=advisory,vote_journal=journal,
                         reference=(peer,peer_log),supervision=(checks,"primary"),
                         reference_panel=(peer_journal,peer_model))
    thread = Thread(target=httpd.serve_forever,daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{httpd.server_port}/"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
            page = browser.new_page()
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror",lambda exc:errors.append(str(exc)))
            page.goto(url)
            page.get_by_text("접근이 제한됩니다.",exact=False).wait_for()
            assert not page.locator("#content").is_visible()
            page.goto("about:blank")
            # Drive the real 20 s callback only after all fixture files and
            # the simulated clock agree. Leave the age and timeout timers live.
            page.add_init_script("""{
              const schedule=window.setInterval;
              window.setInterval=(fn,ms,...args)=>{
                if (ms!==20000) return schedule(fn,ms,...args);
                window.pollRoom=()=>fn(...args);
                return 0;
              };
            }""")
            page.goto(url+"#"+token)
            page.locator("#content").wait_for()
            assert "#" not in page.url
            unknown = page.evaluate("codes=>codes.filter(code=>failureLabel(code)==='원인 미분류')",
                                    sorted(FAILURE_CODES))
            assert not unknown, unknown
            assert page.evaluate("failureLabel('NEWS_WINDOW_EXPIRED')")=="뉴스 수집 중 다음 봉 마감"
            assert page.evaluate("failureLabel('MARKET_WINDOW_EXPIRED')")=="시세 수집 중 다음 봉 마감"
            assert page.evaluate("failureLabel('private')")=="원인 미분류"
            assert page.locator("#votes li").count()==6
            counts = page.locator("#supervision-counts")
            status = page.locator("#supervision-status")
            progress = page.locator("#supervision-progress")
            capacity = page.locator("#recovery-capacity")
            capacity.locator("summary").click()
            assert "12:05 UTC 기준 · 누락 봉 0개" in capacity.inner_text()
            stored = capacity.locator("dd")
            assert stored.all_text_contents()==["9,945개","39,999줄","9,945회","9,945회","39,999줄"]
            assert status.inner_text()=="점검 중"
            page.click("#check-timing summary")
            check_time = page.locator("#check-timing div").first
            assert check_time.locator("tbody th").all_text_contents()==["마감 → 발행","발행 → 점검","총 소요","당시 여유"]
            assert check_time.locator("td").all_text_contents()==["10.000초","0.000초","10.000초","290.000초"]
            assert "연속 1회 / 최소 289회" in counts.inner_text()
            assert progress.is_visible()
            checks.write_text("incomplete",encoding="utf-8")
            page.click("#refresh")
            page.get_by_text("기록 검증 실패",exact=True).wait_for()
            assert not counts.text_content() and not progress.is_visible()
            assert not check_time.text_content() and not page.locator("#check-timing").is_visible()
            assert not progress.get_attribute("aria-valuetext")
            assert stored.last.inner_text()=="미확인"
            assert page.locator("#ledger").is_visible()
            checks.write_text(encode(receipt)+"\n",encoding="utf-8")
            page.click("#refresh")
            progress.wait_for(state="visible")
            assert stored.last.inner_text()=="39,999줄"
            page.click("#venue-status")
            assert "OKX 대비 -99.01 bp · 규칙 판단 불일치" in page.locator("#venue-status").inner_text()
            assert "상승 / 관망" in page.locator("#venue-metrics").inner_text()
            positions = page.locator("#venue-positions")
            assert positions.locator("dd").all_text_contents()==[
                "미보유 · 진입 대기","미보유","0봉","1봉","0봉","0봉","1봉","0봉"]
            assert "BYBIT · 상승 · 미보유 · 진입 대기" in positions.inner_text()
            assert "OKX · 관망 · 미보유" in positions.inner_text()
            assert "거래량 확인 조건을 충족하지 못했습니다." in positions.inner_text()
            positions.locator("button").click()
            assert page.locator("#candle-at").inner_text()=="01-01 11:55 UTC 시작"
            page.click("#candle-reset")
            shared_news = page.locator("#venue-news")
            assert shared_news.is_visible()
            assert "주소와 제목 일치 2건" in shared_news.inner_text()
            assert "BTC 언급 · BYBIT 2건 · OKX 2건 · 일치 2건" in shared_news.inner_text()
            assert "Bitcoin ETF filing" not in shared_news.inner_text()
            disagreement = page.locator("#venue-disagreement")
            assert disagreement.locator("thead th").all_text_contents()==["항목","BYBIT","OKX"]
            assert disagreement.locator(".vote-difference > *").all_text_contents()==["ORBIT","상승","관망"]
            assert disagreement.locator("tr").filter(has_text="거래량 비율").locator("td").all_text_contents()==["1.8182배","1.0000배"]
            assert "거래량 미확인" in disagreement.inner_text()
            assert disagreement.locator(".vote-recount").all_text_contents()==[
                "BYBIT → OKX · ORBIT","OKX → BYBIT · ORBIT"]
            assert not disagreement.locator("select").count()
            panels = page.locator("#venue-panels")
            assert panels.locator("dd").first.inner_text()=="1봉"
            shared = panels.locator(".shared-day")
            assert "공통 연속 기록 · 24시간 미충족" in shared.inner_text()
            assert "1봉 / 최소 289봉" in shared.inner_text()
            assert shared.locator("tbody td").all_text_contents()==["1봉"]*6
            opinions = disagreement.locator(".paired-opinions")
            assert "12:00:10 UTC 저장" in opinions.inner_text()
            assert opinions.locator("dt").count()==2
            assert opinions.inner_text().count("ATLAS")==2
            assert "중립" in opinions.inner_text()
            valid = peer_journal.read_bytes()
            peer_journal.write_bytes(b"damaged")
            page.click("#refresh")
            panels.get_by_text("예측 기록 검증 실패",exact=False).wait_for()
            assert not opinions.count() and positions.is_visible() and not shared.count()
            peer_journal.write_bytes(valid)
            page.click("#refresh")
            opinions.wait_for()
            assert shared.is_visible()
            disagreement.locator("button").click()
            assert page.locator("#candle-at").inner_text()=="01-01 11:55 UTC 시작"
            assert page.locator("#candle-reset").is_enabled()
            page.click("#candle-reset")
            assert page.locator("#decision").inner_text()=="모의 진입 대기"
            assert "신규 2건" in page.locator("#news-coverage").inner_text()
            assert page.locator("#sources .source-run").all_text_contents()==["1건 · 연속 비교 대기"]*2
            assert "최초 관측" in page.locator("#news").inner_text()
            assert "BTC · ETF" in page.locator("#news").inner_text()
            page.click("#cost-details summary")
            assert page.locator("#settlement dd").all_text_contents()==["0.000"]*6
            assert page.locator("#delayed-books .cash-flow").count()==4
            page.click("#news-history summary")
            assert "정상 출처 2곳" in page.locator("#news-dependence").inner_text()
            assert page.locator("#source-counts dd").all_text_contents()==["0회","0회","1회","0회"]
            assert "01-01 12:00 UTC" in page.locator("#news-change").inner_text()
            page.click("#btc-study summary")
            assert "누적 2건" in page.locator("#btc-count").inner_text()
            assert "5분 대기" in page.locator("#btc-windows").inner_text()
            assert page.locator("#btc-windows li").count()==1
            assert page.locator("#forward-scores li").count()==3
            assert "채점 대기" in page.locator("#forward-scores").inner_text()
            skill = page.locator("#signal-skill")
            skill.locator("summary").click()
            assert "상승 원안 1건 · 채점 0건" in skill.inner_text()
            assert "결과 대기 1건" in skill.inner_text() and not skill.locator("table").count()
            uncertainty = page.locator("#gain-uncertainty")
            uncertainty.locator("summary").click()
            assert "첫 결과 대기 중" in uncertainty.inner_text()
            contributions = page.locator("#contributions")
            contributions.locator("summary").click()
            assert "저장 회의 1회" in contributions.inner_text()
            assert "공통 채점 0개" in contributions.inner_text()
            assert contributions.inner_text().count("기여도 비교 대기")==3
            assert "모델 간 반대 의견 1회" in contributions.inner_text()
            proposal = page.locator("#proposal")
            proposal.locator("summary").click()
            cards = page.locator("#proposal-traders")
            assert "원안 상승 → 모델 결론 관망 · 모델 간 반대 의견" in proposal.inner_text()
            assert "01-01 11:50 UTC 학습 종료 · 01-01 12:00:10 UTC 저장" in proposal.inner_text()
            assert cards.locator("dd").count()==15
            assert cards.inner_text().count("로그 확률비 합계")==3
            assert all(name in cards.inner_text() for name in ("5봉 수익률","거래량 비율","고점 돌파","%p 부족"))
            first_proposal = proposal.inner_text()
            proposal.locator("button").click()
            assert page.locator("#candle-at").inner_text()=="01-01 11:55 UTC 시작"
            page.click("#candle-reset")
            profile = page.locator("#forecast-profile")
            assert not profile.is_visible() and not page.locator("#profile-traders").text_content()
            selector = page.locator("#fit-select")
            assert selector.locator("option").all_text_contents()==["전체 기간","현재 · 01-01 11:50 UTC"]
            assert not page.locator("#fit-counts").is_visible()
            limits = page.locator("#fit-limits")
            assert "현재 모델" in limits.inner_text()
            assert limits.locator("tbody th").all_text_contents()==["ATLAS","ORBIT","ECHO"]
            orbit_bounds = limits.locator("tbody tr").nth(1)
            assert orbit_bounds.locator(".warning").all_text_contents()==[
                "확률 47.15%","격차 2.41%p","확률 46.78%","격차 0.01%p"]
            assert "합의 불가" not in limits.inner_text()
            selector.select_option(index=1)
            assert "선택한 모델" in limits.inner_text()
            assert proposal.inner_text()==first_proposal
            assert "저장 회의 1회" in contributions.inner_text()
            assert "저장 1회 · 결과 확정 0개 · 결과 대기 1개" in page.locator("#fit-counts").inner_text()
            assert page.locator("#delayed-books li").count()==4
            differences = page.locator("#book-differences>div")
            assert differences.count()==2
            assert "규칙 · 청산 표본 부족, 체결 대기" in differences.first.inner_text()
            assert "실현손익 차이 0.0000 USDT" in differences.first.inner_text()
            assert "진입 가격 대기" in page.locator("#delayed-books").inner_text()
            page.click("#signal-review summary")
            signals = page.locator("#signal-overlap")
            assert "비교 1봉 · 규칙 매수 1회" in signals.inner_text()
            assert signals.locator("td").all_text_contents()==["0","1","0","0","0","0","0","0"]
            assert "ATLAS · 상승 0회 · 하락 1회" in signals.inner_text()
            assert "ECHO · 상승 1회" in signals.inner_text()
            assert "모델 간 반대 의견 1회" in signals.inner_text()
            assert "최종 매수 동의 0회" in signals.inner_text()
            assert "최근 규칙 매수 신호 01-01 11:55 UTC" in signals.inner_text()
            signals.locator("button").click()
            assert page.locator("#candle-at").inner_text()=="01-01 11:55 UTC 시작"
            page.click("#candle-reset")
            receipts = page.locator("#delayed-books li").first.locator(".fill-receipt")
            assert receipts.count()==1
            receipts.first.locator("summary").click()
            assert "진입 근거 · 01-01 12:10 UTC 이후" in receipts.first.inner_text()
            assert "예측 저장 01-01 12:00:10 UTC" in receipts.first.inner_text()
            assert "모의 체결가" not in receipts.first.inner_text()
            assert receipts.first.locator("button").count()==1
            page.click("#control-review summary")
            assert page.locator("#control-outcomes li").count()==2
            assert page.locator("#control-outcomes").inner_text().count("대조할 청산 거래가 없습니다")==2
            assert "청산 표본 부족" in page.locator("#checks").inner_text()
            assert "다음 채점" in page.locator("#forward-next").inner_text()
            assert not page.locator("#forward-outcome").inner_text()
            page.click("#minutes summary")
            assert page.locator("#minutes-votes li").count()==3
            assert "최신 관측 봉" in page.locator("#minutes-time").inner_text()
            assert "규칙 원안 상승 → 모델 결론 관망" in page.locator("#minutes-result").inner_text()
            initial_minutes=page.locator("#minutes-votes").inner_text()
            page.click("#forecast-timing summary")
            timing = page.locator("#forecast-timing div").first
            assert timing.locator("tbody th").all_text_contents()==["마감 → 관측","관측 → 발행","총 소요","당시 여유"]
            assert timing.locator("td").all_text_contents()==["10.000초","0.000초","10.000초","290.000초"]
            assert "1건 중 95% 이상" in timing.inner_text()
            assert page.evaluate('windowSeconds(1)')=='0.000001초'
            timing.locator("button").click()
            assert page.locator("#candle-at").inner_text()=="01-01 11:55 UTC 시작"
            page.click("#candle-reset")
            entry_votes = [" · ".join([v.locator("b").inner_text(),v.locator("strong").inner_text(),
                                      v.locator("span").inner_text().split(" · ")[0]])
                           for v in page.locator("#minutes-votes li").all()]
            page.click("#panel-review summary")
            assert page.locator("#model-history li").count()==3
            assert "진입 후보 1건 중 모델 동의 0건" in page.locator("#panel-coverage").inner_text()
            assert "채점 대기" in page.locator("#model-history").inner_text()
            assert "현재 시세" in page.locator("#checks").inner_text()
            assert "최신 봉 확인" in page.locator("#checks").inner_text()
            assert "결과 대기" in page.locator("#checks").inner_text()
            page.click("#polls summary")
            page.get_by_text("최근 수집 성공",exact=False).wait_for()
            failures = page.locator("#failure-runs")
            assert not failures.is_visible()
            for width in (1280,390,320):
                page.set_viewport_size({"width":width,"height":940})
                page.locator("#chart").wait_for(state="visible")
                assert page.evaluate("document.documentElement.scrollWidth")<=width
                # Range sizing must follow the plot even before the resize callback.
                assert page.locator("#candle-range").bounding_box()["width"] < page.locator("#chart").bounding_box()["width"]
            # A missing model must not leave old directions or scores on screen.
            predict = Advisor.predict
            def outage(model,window):
                if model.name=="ORBIT":
                    raise RuntimeError("private diagnostic")
                return predict(model,window)
            run_batch = workers._run
            def timed_out(models,*args):
                if models[0].name=="ORBIT":
                    return {}, "TIMEOUT", None
                return run_batch(models,*args)
            fault = (patch.object(workers,"_run",timed_out) if isolated else
                     patch.object(Advisor,"predict",outage))
            with fault:
                page.click("#refresh")
                page.get_by_text("최신 봉 개별 점검",exact=False).wait_for()
                assert page.locator("#panel-votes strong").all_text_contents()==[
                    "확률 대조 완료","응답 시간 초과" if isolated else "계산 중단","확률 대조 완료"]
                assert "ORBIT" in page.locator("#panel-votes li").nth(1).inner_text()
                assert "%" not in page.locator("#panel-votes").inner_text()
                assert not page.locator("#panel-thresholds").is_visible()
                assert not page.locator("#panel-review").is_visible()
                assert not page.locator("#forward-scores li").count()
                assert not page.locator("#fit-scope").is_visible()
                assert not limits.text_content()
                assert not selector.locator("option").count()
                assert not page.locator("#minutes").is_visible()
                assert not proposal.is_visible() and not page.locator("#proposal-report").text_content()
                assert not page.locator("#delayed").is_visible()
                assert not signals.text_content()
                assert page.locator("#decision").inner_text()=="모의 진입 대기"
                assert "private diagnostic" not in page.content()
                assert page.evaluate("document.documentElement.scrollWidth")<=320
            page.click("#refresh")
            page.locator("#panel-thresholds").wait_for()
            assert "%" in page.locator("#panel-votes").inner_text()
            assert page.locator("#minutes-votes").inner_text()==initial_minutes
            assert page.locator("#forward-scores li").count()==3
            clock[0]+=1
            with log.open("a",encoding="utf-8") as stream:
                stream.write(encode({"error":"STALE_MARKET","orders_enabled":False,
                                     "strategy_approved":False,
                                     "poll_utc":(NOW+timedelta(seconds=1)).isoformat()})+"\n")
            page.click("#refresh")
            page.get_by_text("과거 판단 · 수집 실패",exact=True).wait_for()
            assert "과거 기록" in page.locator("#checks").inner_text()
            assert not page.locator("#venue-check").is_visible()
            assert not positions.text_content()
            assert not panels.text_content() and not panels.is_visible()
            assert not shared_news.text_content()
            assert "점검 보류" in status.inner_text()
            assert not counts.text_content() and not progress.is_visible()
            assert not check_time.text_content() and not page.locator("#check-timing").is_visible()
            assert not page.locator("#venue-metrics").text_content()
            assert not disagreement.is_visible() and not disagreement.text_content()
            assert "마지막 관측" in page.locator("#check-note").inner_text()
            assert "최신 봉 미확인" in page.locator("#poll-notes").inner_text()
            assert "복구 대기 1건" in failures.inner_text()
            assert "최신 봉 미확인 1회" in failures.inner_text()
            runs = page.locator("#coverage-runs")
            assert runs.inner_text().count("새 관측 봉 대기 중")==2
            assert runs.inner_text().count("시세 수집 실패 · 01-01 12:00:11 UTC")==2
            assert page.evaluate("document.documentElement.scrollWidth")<=320
            clock[0]+=1
            retry = observe(path,provider="bybit",market_fetch=lambda _:market(),
                            news_fetch=partial,clock=lambda:NOW+timedelta(seconds=2))
            with log.open("a",encoding="utf-8") as stream:
                stream.write(encode(retry)+"\n")
            page.click("#refresh")
            page.get_by_text("모의 진입 대기",exact=True).wait_for()
            assert page.locator("#polls").get_attribute("open") is not None
            assert status.inner_text()=="점검 후 수집 기록 변경"
            assert status.inner_text() in progress.get_attribute("aria-valuetext")
            assert progress.evaluate("el=>getComputedStyle(el).accentColor") == status.evaluate(
                "el=>getComputedStyle(el).color")
            assert "다음 봉 점검" in page.locator("#supervision-note").inner_text()
            assert progress.is_visible() and "연속 1회" in counts.inner_text()
            assert page.evaluate("document.documentElement.scrollWidth")<=320
            assert "같은 봉 복구 1건" in failures.inner_text()
            assert "1.000초 후 기존 봉 재확인" in failures.inner_text()
            assert stored.all_text_contents()[:4]==["9,945개","39,997줄","9,945회","9,945회"]
            assert "복구 대기" not in failures.inner_text()
            assert runs.inner_text().count("새 관측 봉 대기 중")==2
            assert "The Block · 예비" in page.locator("#news-retry").inner_text()
            assert page.locator("#sources .source-run").all_text_contents()==["1건 · 연속 비교 대기"]*2
            assert "The Block" not in page.locator("#news").inner_text()
            assert page.locator("#source-counts dd").all_text_contents()==["0회","0회","1회","0회"]
            clock[0] = NOW.timestamp()+300
            next_bar = observe(path,provider="bybit",market_fetch=lambda _:market(1),
                               news_fetch=partial,clock=lambda:NOW+timedelta(minutes=5))
            with log.open("a",encoding="utf-8") as stream:
                stream.write(encode(next_bar)+"\n")
            page.click("#refresh")
            page.get_by_text("모의 보유",exact=True).wait_for()
            assert "이전 관측 봉" in page.locator("#minutes-time").inner_text()
            assert "최신 봉 시각이 다릅니다" in page.locator("#venue-status").inner_text()
            assert not positions.is_visible() and not positions.text_content()
            assert not shared_news.is_visible() and not shared_news.text_content()
            assert status.inner_text()=="이번 봉 점검 대기"
            assert "점검 후 수집 기록 변경" not in progress.get_attribute("aria-valuetext")
            assert not progress.evaluate("el=>el.classList.contains('pending')")
            assert "다음 봉 점검" not in page.locator("#supervision-note").inner_text()
            assert runs.inner_text().count("시작 01-01 12:05:10 UTC")==2
            assert runs.inner_text().count("1봉 / 최소 289봉")==2
            assert runs.inner_text().count("최근 중단 요인")==2
            assert not page.locator("#venue-metrics").text_content()
            assert not disagreement.is_visible() and not disagreement.text_content()
            assert page.locator("#minutes-votes").inner_text()==initial_minutes
            values=[float(v) for v in page.locator("#settlement dd").all_text_contents()]
            assert all(x>0 for x in values[:4])
            assert abs(sum(values[:3])-values[3])<.002
            assert values[4]==0 and values[5]!=0
            assert page.locator("#delayed-books .cash-flow").first.inner_text().startswith("총비용 0.000")
            # The original ledger has filled. The delayed book must still wait.
            assert "진입 가격 대기" in page.locator("#delayed-books").inner_text()
            assert not page.locator("#news-retry").is_visible()
            assert "최신 봉 미확인" in page.locator("#poll-notes").inner_text()
            assert "1.000초 후 기존 봉 재확인" in failures.inner_text()
            assert "The Block · 예비" in page.locator("#sources").inner_text()
            assert "24시간 초과" in page.locator("#sources").inner_text()
            assert page.locator("#sources .source-run").all_text_contents()==[
                "1건 · 2회 연속 동일 (0시간 5분 0초)","1건 · 연속 비교 대기"]
            assert page.locator("#sources .source-age").all_text_contents()==[
                "관측 당시 최신 기사 발행 후 0시간 5분 0초"]*2
            assert "예측 저장 대기" in page.locator("#checks").inner_text()
            assert "저장 대기 1개" in page.locator("#delayed-status").inner_text()
            assert "다음 기록 대기" not in page.locator("#forward-status").inner_text()
            assert "예비 출처 사용" in page.locator("#checks").inner_text()
            assert "최신 봉 확인" in page.locator("#checks").inner_text()
            assert "신규 1건" in page.locator("#news-coverage").inner_text()
            assert page.locator("#source-counts dd").all_text_contents()==["0회","0회","2회","0회"]
            assert "01-01 12:05 UTC" in page.locator("#news-change").inner_text()
            assert "01-01 12:00 UTC" in page.locator("#news-published").inner_text()
            assert "재관측" in page.locator("#news").inner_text()
            assert page.evaluate("document.documentElement.scrollWidth")<=320
            for i in range(2,8):
                poll = observe(path,provider="bybit",market_fetch=lambda _:market(i),
                               news_fetch=rss,clock=lambda:NOW+timedelta(minutes=i*5))
                with log.open("a",encoding="utf-8") as stream:
                    stream.write(encode(poll)+"\n")
            clock[0] = NOW.timestamp()+7*300
            # The reference observes the last candle directly after a gap.
            # Its latest ORBIT vote is now LONG while the primary waits.
            peer_market = reference_market(7)
            peer_market["data"][1][6] = 2300
            more = observe(peer,provider="okx",market_fetch=lambda _:peer_market,
                           news_fetch=rss,clock=lambda:NOW+timedelta(minutes=35))
            with peer_log.open("a",encoding="utf-8") as stream:
                stream.write(encode(more)+"\n")
            page.click("#refresh")
            page.get_by_text("채점 구간 1개",exact=False).wait_for()
            options = disagreement.locator("select")
            options.wait_for()
            assert options.locator("option").all_text_contents()==["최근 · 01-01 12:30 UTC","01-01 11:55 UTC"]
            assert disagreement.locator(".vote-difference > *").all_text_contents()==["ORBIT","관망","상승"]
            assert "예측 기록 없음" in opinions.inner_text() and not opinions.locator("dt").count()
            selected_bar = options.select_option(index=1)[0]
            assert opinions.locator("dt").count()==2 and "12:00:10 UTC 저장" in opinions.inner_text()
            assert disagreement.locator(".vote-difference > *").all_text_contents()==["ORBIT","상승","관망"]
            assert page.evaluate("document.documentElement.scrollWidth")<=320
            with page.expect_response("**/api/room"):
                page.click("#refresh")
            page.locator("#venue-difference-select").wait_for()
            assert options.input_value()==selected_bar
            disagreement.locator("button").click()
            assert "01-01 11:55 UTC" in page.locator("#candle-at").inner_text()
            options.select_option(index=0)
            disagreement.locator("button").click()
            assert "01-01 12:30 UTC" in page.locator("#candle-at").inner_text()
            page.click("#candle-reset")
            assert "브라이어" in page.locator("#model-history").inner_text()
            if isolated:
                # A bad reply on an earlier unrecorded candle must not leave
                # the latest meeting visible or trust the child's timestamp.
                launch = workers.subprocess.run
                def bad_stamp(command,**options):
                    result = launch(command,**options)
                    if json.loads(options["input"])["models"][0]["name"]=="ECHO":
                        rows = json.loads(result.stdout)
                        rows[2][0] = 1
                        result.stdout = workers._encode(rows)
                    return result
                with patch.object(workers.subprocess,"run",bad_stamp):
                    page.click("#refresh")
                    page.locator("#panel-status").get_by_text("전체 응답",exact=False).wait_for()
                    failed_row = page.locator("#panel-votes li").last
                    assert "ECHO" in failed_row.inner_text()
                    assert "01-01 12:05 UTC" in failed_row.inner_text()
                    assert not page.locator("#minutes").is_visible()
                    assert not page.locator("#forecast-timing").is_visible()
                    assert not page.locator("#forward-scores li").count()
                    assert page.evaluate("document.documentElement.scrollWidth")<=320
                    failed_row.locator("button").click()
                    assert "01-01 12:05 UTC" in page.locator("#candle-at").inner_text()
                    page.click("#candle-reset")
                page.click("#refresh")
                page.get_by_text("채점 구간 1개",exact=False).wait_for()
                assert not page.locator("#panel-votes button").count()
                assert page.locator("#minutes").is_visible()
            assert selector.input_value()==""
            selected = selector.select_option(index=1)[0]
            assert "보유 중" in page.locator("#delayed-books").inner_text()
            protection = page.locator("#delayed-books .protection")
            assert protection.count()==2
            assert "미청산 포지션" in differences.first.inner_text()
            assert "실현손익 차이 0.0000 USDT" in differences.first.inner_text()
            assert "미실현 포함 수익률 차이 -" in differences.first.inner_text()
            assert not page.locator(".pnl-breakdown").count()
            held = page.locator("#delayed-books .open-position")
            assert held.count()==2
            held.first.locator("summary").click()
            description = held.first.inner_text()
            assert "당시 모델 진입 보류" in description and "모의 진입 비용만" in description
            assert all(vote in description for vote in entry_votes)
            values = [float(value) for value in held.first.locator("dd").all_text_contents()]
            assert len(values)==6 and abs(sum(values[:-1])-values[-1])<.0004
            assert all(x<0 for x in values[2:5])
            assert held.first.locator("summary").inner_text()!=held.last.locator("summary").inner_text()
            assert page.evaluate("document.documentElement.scrollWidth")<=320
            held.first.locator("button").first.click()
            assert "01-01 11:55 UTC" in page.locator("#candle-at").inner_text()
            assert "평가 기준 봉 01-01 12:30 UTC" in held.first.inner_text()
            held.first.locator("button").last.click()
            assert "01-01 12:30 UTC" in page.locator("#candle-at").inner_text()
            page.click("#candle-reset")
            receipts.first.locator("summary").click()
            assert "가격 수신 01-01 12:10:10 UTC" in receipts.first.inner_text()
            assert "시가 100.09 USDT · 직접 관측" in receipts.first.inner_text()
            assert "모의 체결가 100.1300 USDT" in receipts.first.inner_text()
            receipts.first.locator("button").last.click()
            assert "01-01 12:05 UTC" in page.locator("#candle-at").inner_text()
            assert page.locator("#candle-values dd").first.inner_text()=="100.09"
            assert page.locator("#candle-range").evaluate("el=>el===document.activeElement")
            page.click("#candle-reset")
            assert "보유 6봉 · 12봉 기한 01-01 13:05 UTC" in protection.first.inner_text()
            assert "종가 기준 손절" in protection.first.inner_text()
            assert protection.first.inner_text()!=protection.last.inner_text()
            assert not page.locator("#delayed-books .cash-flow").first.inner_text().startswith("총비용 0.000")
            assert page.locator("#delayed-books .cash-flow").nth(1).inner_text().startswith("총비용 0.000")
            assert "기록 누락" in page.locator("#checks").inner_text()
            assert page.locator("#panel-review").get_attribute("open") is not None
            assert page.evaluate("document.documentElement.scrollWidth")<=320
            assert "채점 대기" in page.locator("#forward-scores").inner_text()
            # The tab can age out while the server still holds a valid snapshot.
            # Wait for fresh evidence before counting an absent vote as missed.
            assert "다음 기록 대기" in page.locator("#forward-status").inner_text()
            assert "저장 대기 1개" in page.locator("#fit-counts").inner_text()
            page.evaluate("""() => {
                const current = Date.now;
                Date.now = () => current()+300000;
                status();
                Date.now = current;
            }""")
            for name in ("forward-status","fit-counts","delayed-status"):
                assert "저장 여부 재확인 필요" in page.locator("#"+name).inner_text()
            assert "예측 미기록 0개" in page.locator("#fit-counts").inner_text()
            selector.select_option(index=0)
            selector.select_option(index=1)
            assert "저장 여부 재확인 필요" in page.locator("#fit-counts").inner_text()
            assert page.evaluate("document.documentElement.scrollWidth")<=320
            clock[0] = NOW.timestamp()+7*300+290
            page.click("#refresh")
            page.locator("#fit-counts").get_by_text("예측 미기록 1개",exact=False).wait_for()
            assert "저장 여부 재확인 필요" not in page.locator("#forward-status").inner_text()
            assert "예측 미기록 7개" in page.locator("#delayed-status").inner_text()
            assert "비교 1봉 · 규칙 매수 1회" in signals.inner_text()
            assert "저장 대기" not in page.locator("#delayed-status").inner_text()
            poll = observe(path,provider="bybit",market_fetch=lambda _:market(8),
                           news_fetch=rss,clock=lambda:NOW+timedelta(minutes=40))
            with log.open("a",encoding="utf-8") as stream:
                stream.write(encode(poll)+"\n")
            clock[0] = NOW.timestamp()+2400
            page.click("#refresh")
            page.locator("#forward-scores").get_by_text("브라이어",exact=False).first.wait_for()
            assert page.evaluate("document.documentElement.scrollWidth")<=320
            assert "최근 채점" in page.locator("#forward-outcome").inner_text()
            assert page.locator("#forward-scores").inner_text().count("학습 빈도 기준")==3
            assert page.locator("#forward-reference").is_visible()
            assert selector.input_value()==selected
            assert "실제 결과 · 상승 1개 · 하락 0개 · 중립 0개" in page.locator("#fit-targets").inner_text()
            assert "공통 채점 1개" in contributions.inner_text()
            assert uncertainty.inner_text().count("기대 개선폭 구간")==3
            assert uncertainty.inner_text().count("우열 판단 보류")==3
            assert "채점 1건 · 적중 1건" in skill.inner_text()
            assert skill.locator("tbody tr").count()==4
            for row in skill.locator("tbody tr").all():
                assert row.locator("td").first.inner_text()==row.locator("td").last.inner_text()
            skill_text = skill.inner_text()
            intervals = uncertainty.inner_text()
            assert "세 모델 평균 확률의 브라이어 점수" in contributions.inner_text()
            assert "기여도 비교 대기" not in contributions.inner_text()
            assert page.locator("#forward-scores").inner_text().count("개선폭")==3
            profile.locator("summary").click()
            assert profile.locator("table").count()==3
            assert profile.locator(".profile-total").count()==3
            assert profile.inner_text().count("시점별 비교 대기")==3
            assert profile.locator("table").first.locator("tbody td:last-child").all_text_contents()==[
                "100.0%","0.0%","0.0%"]
            assert page.evaluate("document.documentElement.scrollWidth")<=320
            assert "최근 채점 당시" not in page.locator("#forward-scores").inner_text()
            selector.select_option(index=0)
            assert page.locator("#forward-scores").inner_text().count("최근 채점 당시")==3
            assert uncertainty.inner_text()==intervals
            assert skill.inner_text()==skill_text
            for i in range(9,16):
                poll = observe(path,provider="bybit",market_fetch=lambda _:market(i),
                               news_fetch=rss,clock=lambda:NOW+timedelta(minutes=i*5))
                with log.open("a",encoding="utf-8") as stream:
                    stream.write(encode(poll)+"\n")
                if i == 13:
                    clock[0] = NOW.timestamp()+i*300
                    with page.expect_response("**/api/room") as result:
                        page.evaluate("window.pollRoom()")
                    assert result.value.status==200 and page.locator("#refresh").is_enabled()
                    page.locator("#delayed-books .exit-detail").first.wait_for()
                    assert receipts.count()==2
                    assert receipts.last.evaluate("el=>el.open")
                    receipts.first.locator("summary").click()
                    assert "청산 근거 · 01-01 13:15 UTC 이후" in receipts.first.inner_text()
                    assert "청산 근거 수신 01-01 13:05:10 UTC" in receipts.first.inner_text()
                    assert "모의 체결가" not in receipts.first.inner_text()
                    assert receipts.first.locator("button").count()==1
                    assert "청산 가격 대기" in page.locator("#delayed-books .exit-detail").first.inner_text()
                    assert held.first.evaluate("el=>el.open")
                    assert "당시 모델 진입 보류" in held.first.inner_text()
                    assert "평가 기준 봉 01-01 13:00 UTC" in held.first.inner_text()
                    assert float(held.first.locator("dd").last.inner_text())!=values[-1]
                    assert "기준 시가 01-01 13:10 UTC" in page.locator("#delayed-books .exit-detail").first.inner_text()
                    assert page.evaluate("document.documentElement.scrollWidth")<=320
            clock[0] = NOW.timestamp()+15*300
            page.click("#refresh")
            page.locator("#control-outcomes").get_by_text("기본 비용 · 진입 보류 1건").wait_for()
            assert "확정 구간에 예측 또는 시세 누락" in uncertainty.inner_text()
            assert not uncertainty.locator("#gain-bounds>div").count()
            assert protection.count()==0
            assert held.count()==0
            assert "미청산 포지션" not in differences.first.inner_text()
            assert "실현손익 차이 -" in differences.first.inner_text()
            assert "규칙 대비 개선 미확인" in differences.first.inner_text()
            assert receipts.count()==1 and receipts.first.evaluate("el=>el.open")
            assert "청산 근거 · 모의 체결" in receipts.first.inner_text()
            assert "가격 수신 01-01 13:15:10 UTC" in receipts.first.inner_text()
            assert "모의 체결가 101.3494 USDT" in receipts.first.inner_text()
            assert receipts.first.locator("button").count()==2
            receipts.first.locator("button").last.click()
            assert page.locator("#candle-reset").is_enabled()
            assert "01-01 13:10 UTC" in page.locator("#candle-at").inner_text()
            assert "모의 청산 완료 · 최대 보유 기간" in page.locator("#delayed-books .exit-detail").first.inner_text()
            details = page.locator("#delayed-books .pnl-breakdown")
            assert details.count()==2
            details.first.locator("summary").click()
            assert "청산 손익 분석 · 1건" in details.first.inner_text()
            assert "청산 수량" in details.first.inner_text()
            assert "당시 모델 진입 보류" in details.first.inner_text()
            assert all(vote in details.first.inner_text() for vote in entry_votes)
            assert "최대 보유 기간" in details.first.inner_text()
            assert "첫 청산 신호 봉 01-01 13:00 UTC" in details.first.inner_text()
            values = [float(text) for text in details.first.locator("dd").all_text_contents()]
            assert len(values)==8 and abs(sum(values[:-1])-values[-1])<.0005
            assert all(value<0 for value in values[4:7])
            details.first.locator("button").last.click()
            assert "01-01 13:00 UTC" in page.locator("#candle-at").inner_text()
            outcomes = page.locator("#control-outcomes").inner_text()
            assert outcomes.count("수익 1건")==2
            assert all(outcomes.count(agent)==2 for agent in ("ATLAS","ORBIT","ECHO"))
            assert page.evaluate("document.documentElement.scrollWidth")<=320
            ranges = page.locator("#forward-scores .score-range")
            assert ranges.count()==0
            # Keep the original scoring grid. Only the two newly saved
            # forecasts can join the first scored window.
            def later_market(_):
                data = market(i)
                # A second volume-confirmed signal at i=21. Keep that
                # candle unchanged on every subsequent overlapping page.
                if i>=20:
                    data["result"]["list"][i-20][5] = 2000.
                return data
            for i in range(16,64):
                at = NOW+timedelta(minutes=i*5)
                poll = observe(path,provider="bybit",market_fetch=later_market,
                               news_fetch=rss,clock=lambda:at)
                with log.open("a",encoding="utf-8") as stream:
                    stream.write(encode(poll)+"\n")
                if i in (21,28):
                    assert record(path,log,journal,advisory,clock=lambda:at)
                if i in (29,36):
                    clock[0] = at.timestamp()
                    page.click("#refresh")
                    count = 1 if i==29 else 2
                    page.locator("#forward-scores").get_by_text(str(count)+"건 제외 시",exact=False).first.wait_for()
                    assert ranges.count()==count*3
                    assert profile.evaluate("el=>el.open")
                    assert profile.locator("strong").first.inner_text()=="ATLAS · 채점 "+str(count+1)+"개"
                    assert "시점별 비교 대기" not in profile.inner_text()
                    assert profile.locator("#profile-traders").inner_text().count("시점별 효과")==3
                    assert page.evaluate("document.documentElement.scrollWidth")<=320
                if i==36:
                    choices = details.first.locator(".closed-select")
                    assert choices.locator("option").count()==2
                    assert "최근 청산 · 01-01 14:55 UTC" in details.first.inner_text()
                    choices.select_option(index=1)
                    assert "선택한 청산 · 01-01 13:10 UTC" in details.first.inner_text()
                    assert all(vote in details.first.inner_text() for vote in entry_votes)
                    assert "최근 청산 · 01-01 14:55 UTC" in details.last.text_content()
                    assert page.evaluate("document.documentElement.scrollWidth")<=320
                if i in (62,63):
                    clock[0] = at.timestamp()
                    page.click("#refresh")
                    if i==62:
                        page.locator("#last").get_by_text("17:05",exact=False).wait_for()
                        assert "선택한 청산 · 01-01 13:10 UTC" in details.first.inner_text()
                        assert not details.first.locator("button").count()
                    else:
                        details.first.get_by_text("선택한 거래가",exact=False).wait_for()
                        assert not choices.count()
                        assert "최근 청산 · 01-01 14:55 UTC" in details.first.inner_text()
            pooled = ranges.all_text_contents()
            selector.select_option(index=1)
            assert ranges.all_text_contents()==pooled
            selector.select_option(index=0)
            assert ranges.all_text_contents()==pooled
            journal.write_bytes(b"unverified")
            page.click("#refresh")
            page.get_by_text("예측 기록을 검증할 수 없어",exact=False).wait_for()
            assert not page.locator("#minutes").is_visible()
            assert page.locator("#minutes-votes li").count()==0
            assert not timing.text_content() and not page.locator("#forecast-timing").is_visible()
            assert not page.locator("#minutes-result").inner_text()
            assert page.locator("#forward-scores li").count()==0
            assert not page.locator("#forward-outcome").inner_text()
            assert not page.locator("#forward-reference").is_visible()
            assert not page.locator("#fit-targets").text_content()
            assert not profile.is_visible() and not profile.locator("table").count()
            assert not proposal.is_visible() and not page.locator("#proposal-report").text_content()
            assert not contributions.is_visible() and not page.locator("#contribution-report").text_content()
            assert not skill.is_visible() and not page.locator("#signal-report").text_content()
            assert not uncertainty.is_visible() and not page.locator("#gain-bounds").text_content()
            assert not limits.text_content()
            assert not selector.locator("option").count()
            assert not page.locator("#delayed").is_visible()
            assert not page.locator("#delayed-books").inner_text()
            assert not page.locator("#delayed-books .fill-receipt").count()
            assert differences.count()==0
            assert not page.locator("#control-outcomes").inner_text()
            assert not signals.text_content()
            assert "검증 실패" in page.locator("#checks").inner_text()
            assert page.locator("#ledger").is_visible()
            assert status.inner_text()=="기록 검증 실패"
            assert not counts.text_content() and not progress.is_visible()
            assert not check_time.text_content() and not page.locator("#check-timing").is_visible()
            clock[0]+=600
            page.click("#refresh")
            page.get_by_text("과거 판단 · 시세 지연",exact=True).wait_for()
            page.route("**/api/room",lambda route:route.fulfill(status=503,body=""))
            page.click("#refresh")
            page.locator("#content").wait_for(state="hidden")
            assert page.locator("#refresh").is_enabled()
            assert not errors,errors
            browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder)/"observer.sqlite")
