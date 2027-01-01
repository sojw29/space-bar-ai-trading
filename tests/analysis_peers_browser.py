"""Authenticated peer comparisons at a frozen cutoff, with no network data provider."""
from decimal import Decimal
import json
from math import isclose, sqrt
import os
from pathlib import Path
import re
from statistics import correlation
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from agents.analysis_accounts import Accounts
from agents.analysis_app import Research, WorkspaceServer, handler
from agents.analysis_peers import valid
from agents.paper_room_advisors import TRAIN_BARS
from test_paper_room_advisors import history
from test_paper_room_observation_log import observation
from test_paper_room_observer import NOW, market


def supplements(primary):
    close = primary["close_ms"]

    def peer(source, symbol, initial, slope, volume):
        bars = []
        for i, row in enumerate(primary["bars"][-21:]):
            price = initial + slope * i
            bars.append(dict(timestamp_ms=row["timestamp_ms"], open=price, high=price+.02,
                             low=price-.02, close=price, volume=volume if i == 20 else 1000))
        value = dict(source=source, symbol=symbol, received_ms=close+8000,
                     provider_ms=close+7000 if source == "BYBIT" else None, bars=bars)
        assert valid(value, source, symbol, close, int(NOW.timestamp()*1000))
        return value

    return dict(universe={"ETHUSDT": peer("BYBIT", "ETHUSDT", 200, 1, 1700),
                          "SOLUSDT": peer("BYBIT", "SOLUSDT", 50, -.05, 900)},
                flow=peer("OKX", "BTCUSDT", 98, .1, 1500))


def exercise(browser, mobile, folder):
    app = Research(history(TRAIN_BARS), public=True, observers={"bybit": observation(folder, "bybit")},
                   clock=lambda: NOW)
    for key in app.next_attempt:
        app.next_attempt[key] = float("inf")
    with patch("agents.analysis_app.fetch_public", return_value=market()):
        app.update("market")
        app.update("bybit")
    report = app.report()
    primary = report["market"]
    peers = supplements(primary)
    pending = dict(symbols=[], okx=False, collecting=True, close_ms=primary["close_ms"])
    coverage = dict(symbols=list(peers["universe"]), okx=True, collecting=False, close_ms=primary["close_ms"])
    report.update(peers={}, peer_coverage=pending)
    prompt = "이더리움과 비트코인을 비교해줘."
    shift = "BTC 대비 ETH, SOL 5봉 상대강도 전환 비교해줘"
    volatility = "BTC와 ETH, SOL 5분봉 변동성 변화 비교해줘"

    def change(rows):
        return (rows[-1]["close"]/rows[-6]["close"] - 1) * 100

    def bucket_return(bars, n):
        return 100 * (Decimal(str(bars[-1]["close"])) / Decimal(str(bars[-n]["open"])) - 1)

    btc = change(primary["bars"])
    # A small but genuine gap must survive the four-decimal display.
    sol = peers["universe"]["SOLUSDT"]["bars"]
    last = sol[-6]["close"] * (1 + (btc - 0.00001234) / 100)
    sol[-1].update(open=last, close=last, high=last+.02, low=last-.02)
    eth = change(peers["universe"]["ETHUSDT"]["bars"])
    okx = peers["flow"]["bars"][-1]["close"]
    spread = (primary["bars"][-1]["close"]/okx - 1) * 10000

    def returns(bars):
        closes = [b["close"] for b in bars[-21:]]
        return [b/a-1 for a, b in zip(closes, closes[1:])]

    paired = {s: correlation(returns(primary["bars"]), returns(p["bars"]))
              for s, p in peers["universe"].items()}

    with patch.object(app, "report", return_value=report), WorkspaceServer(("127.0.0.1", 0), handler(app)) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        accounts = Accounts(folder / "private", base, clock=NOW.timestamp)
        server.RequestHandlerClass = handler(app, accounts)
        Thread(target=server.serve_forever, daemon=True).start()
        page = browser.new_page(viewport={"width": 320, "height": 688} if mobile else {"width": 1320, "height": 880},
                                has_touch=True, is_mobile=mobile)
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        q = page.locator
        opener = q("#ballots [data-inspect=COMMANDER]")
        hunter = q("#desk-team details[data-agent=HUNTER]")
        flow = q("#desk-team details[data-agent=FLOW]")
        quant = q("#desk-team details[data-agent=QUANT]")
        latest = q("#brief-items > details").first

        def command(selector, action):
            with page.expect_response(lambda r: r.url.endswith("/api/desk") and
                                      r.request.post_data_json["action"] == action, timeout=32000) as res:
                q(selector).tap()
            response = res.value
            assert response.ok, (action, response.status)
            data = response.json()
            assert data["paper_only"] and not data["orders_enabled"]
            assert "peers" not in data and "peers" not in response.request.post_data_json
            return data

        def cards(rows):
            hunter.locator("summary").tap()
            expect(hunter.locator(".peer-row")).to_have_count(3)
            for row in rows:
                card = hunter.locator(f'.peer-row[data-symbol="{row["symbol"]}"]')
                expect(card).to_contain_text(f'{row["rank"]}위')
                expect(card).to_contain_text(f'{row["change5_pct"]:+.4f}%')
                expect(card).to_contain_text(row["reason"])
                expect(card).to_have_attribute("data-candidate", str(row["candidate"]).lower())
                if row["symbol"] != "BTCUSDT":
                    expect(card).to_contain_text("BYBIT 수신 · 2025-01-01 21:00:08 KST")
                    expect(card).to_contain_text("거래소 시각 · 2025-01-01 21:00:07 KST")
            expect(hunter).to_contain_text(f"BTC 대비 {eth-btc:+.4f}%p")
            expect(hunter.locator('.peer-row[data-symbol="SOLUSDT"]')).to_contain_text("BTC 대비 -0.00001234%p")
            flow.locator("summary").tap()
            card = flow.locator('.peer-row[data-source="OKX"]')
            expect(card).to_contain_text(f"{okx:g} USDT")
            expect(card).to_contain_text(f"OKX 대비 BYBIT 종가 차이 {spread:+.4f} bp")
            expect(card).to_contain_text("OKX 거래량 1.5배")
            expect(card).to_contain_text("OKX 수신 · 2025-01-01 21:00:08 KST")
            expect(card).not_to_contain_text("거래소 시각")
            quant.locator("summary").tap()
            expect(quant.locator(".pair-report")).to_contain_text("5분 수익률 20쌍")
            for symbol, r in paired.items():
                card = quant.locator(f'.peer-row[data-symbol="{symbol}"]')
                expect(card).to_contain_text(f"r = {r:+.4f}")
                expect(card).to_contain_text("Bybit 수신 · 2025-01-01 21:00:08 KST")
                expect(card.locator(".pair-scale")).to_be_visible()
            expect(quant).not_to_contain_text("[object Object]")
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")

        try:
            with page.expect_response(lambda r:r.url.endswith("/api/analysis")) as public:
                page.goto(base+"/dashboard")
            snapshot = public.value.json()
            assert "peers" not in snapshot and snapshot["peer_coverage"] == pending
            opener.tap()
            q("#desk-login").tap()
            page.get_by_text("체험 계정 생성", exact=True).tap()
            q("#account-body code").wait_for()
            q("#close-account").tap()
            opener.tap()
            q("#desk-question").fill("ETH 회의를 열어줘.")
            unsupported = command("#desk-assist", "assist")
            assert unsupported["suggestion"]["view"] == "NO_MARKET"
            expect(q("#desk-notice")).to_contain_text("신규 회의는 BTCUSDT만 지원합니다")
            q("#desk-question").fill(prompt)
            routed = command("#desk-assist", "assist")
            assert routed["suggestion"]["agent"] == "HUNTER" and routed["version"] == unsupported["version"]
            expect(q("#team-coverage")).to_contain_text("비교 자료를 수집하고 있습니다")
            # The pending poll must update this still-open desk without a new candle or a reload.
            polls = []
            page.on("response", lambda r: polls.append(r) if r.url.endswith("/api/analysis") else None)
            report.update(peers=peers, peer_coverage=coverage)
            expect(q("#team-coverage")).to_contain_text("ETHUSDT · SOLUSDT · OKX BTC", timeout=15000)
            ready = polls[-1].json()
            assert "peers" not in ready and ready["peer_coverage"] == coverage
            first = command("#desk-research", "research")
            rows = {o["agent"]:o for o in first["team"]["opinions"]}
            assert all(rows[k]["status"] == "PARTIAL" and rows[k]["direction"] == "WAIT" for k in ("HUNTER", "FLOW"))
            ranked = rows["HUNTER"]["metrics"]["universe"]
            assert [p["symbol"] for p in ranked] == ["ETHUSDT", "BTCUSDT", "SOLUSDT"]
            assert ranked[0]["candidate"] and not ranked[-1]["candidate"]
            assert isclose(ranked[0]["change5_pct"], eth) and isclose(ranked[0]["relative_pct"], eth-btc)
            assert isclose(rows["FLOW"]["metrics"]["peer"]["price_diff_bps"], spread)
            pairs = rows["QUANT"]["metrics"]["correlations"]
            assert len(pairs) == 2 and all(isclose(p["r"], paired[p["symbol"]], abs_tol=1e-10) for p in pairs)
            assert first["team"]["evidence"]["inputs"]["paired"]["count"] == 2
            cards(ranked)
            # Withdraw every supplemental input. Replies and reloads must use the saved evidence.
            report.update(peers={}, peer_coverage=dict(symbols=[], okx=False, close_ms=primary["close_ms"]))
            quant.locator(".pair-ask").tap()
            expect(quant).to_contain_text("작성 중인 질문")
            expect(q("#brief-agent")).to_have_value("HUNTER")
            expect(q("#brief-question")).to_have_value(prompt)
            # This cutoff is the hour boundary. No current peer feed remains.
            saved = {}
            for label, n in (("5분봉", 1), ("15분봉", 3), ("1시간봉", 12), ("4시간봉", None)):
                q("#brief-question").fill(f"HUNTER 이더리움과 비트코인 {label} 수익률 비교해줘")
                result = command("#brief-send", "brief")
                item = result["dialogue"]["items"][-1]
                response, = item["replies"]
                assert response["reference"] == rows["HUNTER"]["opinion_id"]
                body = response["answer"].split(" 의견 ID ")[0]
                assert "5봉" not in body and "SOLUSDT" not in body
                if n:
                    base_return = bucket_return(primary["bars"], n)
                    peer_return = bucket_return(peers["universe"]["ETHUSDT"]["bars"], n)
                    assert f"21:00 KST 마감 · 확정 {label}" in body and f"BTCUSDT {base_return:+.8g}%" in body
                    assert f"ETHUSDT {peer_return:+.8g}% · BTC 대비 {peer_return-base_return:+.8g}%p" in body
                else:
                    assert "요청한 조건" in body and "%" not in body
                expect(latest.locator(".brief-answer p")).to_have_text(body)
                saved[item["seq"]] = body
            q("#brief-question").fill(volatility)
            result = command("#brief-send", "brief")
            assert result["team"] == first["team"] and result["paper"] == first["paper"]
            item = result["dialogue"]["items"][-1]
            response, = item["replies"]
            assert response["reference"] == rows["HUNTER"]["opinion_id"]
            body = response["answer"].split(" 의견 ID ")[0]
            assert "변동성(RMS)" in body and "최근 2025-01-01 20:10~2025-01-01 21:00 KST" in body
            for symbol, receipt in {"BTCUSDT": primary, **peers["universe"]}.items():
                moves = returns(receipt["bars"])
                before, after = (100*sqrt(sum(x*x for x in part)/10) for part in (moves[:10], moves[10:]))
                match = re.search(symbol + r" (\S+)% → (\S+)% · 증감 (\S+)%p", body)
                assert match and all(isclose(float(v), expected, rel_tol=1e-7, abs_tol=1e-12)
                                     for v, expected in zip(match.groups(), (before, after, after-before)))
            expect(latest.locator(".brief-answer p")).to_have_text(body)
            assert latest.locator(".brief-answer p").text_content() == body
            expect(latest.locator(".answer-pattern").filter(has_text="증감 ")).to_have_count(3)
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            saved[item["seq"]] = body
            q("#brief-question").fill(shift)
            result = command("#brief-send", "brief")
            assert result["team"] == first["team"] and result["paper"] == first["paper"]
            item = result["dialogue"]["items"][-1]
            response, = item["replies"]
            assert response["reference"] == rows["HUNTER"]["opinion_id"]
            body = response["answer"].split(" 의견 ID ")[0]
            for fact in ("BTC 대비 5봉 상대강도", "이전 2025-01-01 20:10~2025-01-01 20:35 KST",
                         "최근 2025-01-01 20:35~2025-01-01 21:00 KST", "후보 순위와 투표는 유지"):
                assert fact in body
            for symbol, receipt in peers["universe"].items():
                before = change(receipt["bars"][:-5]) - change(primary["bars"][:-5])
                after = change(receipt["bars"]) - btc
                found = re.search(symbol + r" (\S+)%p → (\S+)%p · 증감 (\S+)%p · (\S+) → (\S+)\.", body)
                assert found and all(isclose(float(v), want, rel_tol=1e-7, abs_tol=1e-12)
                                     for v, want in zip(found.groups()[:3], (before, after, after-before)))
                assert found.groups()[3:] == tuple("우위" if n>0 else "열위" if n<0 else "동률"
                                                    for n in (before, after))
            assert latest.locator(".brief-answer p").text_content() == body
            expect(latest.locator(".answer-pattern").filter(has_text="증감 ")).to_have_count(2)
            assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            saved[item["seq"]] = body
            q("#brief-question").fill(prompt)
            answer = command("#brief-send", "brief")
            reply = answer["dialogue"]["items"][-1]["replies"][0]
            assert reply["reference"] == rows["HUNTER"]["opinion_id"]
            for fact in (f"ETHUSDT 5봉 {eth:+.4f}%", f"BTC 대비 {eth-btc:+.4f}%p", f"BTCUSDT 5봉 {btc:+.4f}%"):
                expect(latest).to_contain_text(fact)
            page.reload()
            restored = command("#ballots [data-inspect=COMMANDER]", "view")
            assert restored["team"] == first["team"] and restored["dialogue"] == answer["dialogue"]
            q("#desk-tabs [value=team]").tap()
            expect(q("#team-coverage")).to_contain_text("비교 자료 미수신")
            cards(ranked)
            q("#team-agent").select_option("HUNTER")
            chips=q("#hunter-prompts")
            question=q("#team-question")
            for index, label in enumerate(("5분봉", "15분봉", "1시간봉")):
                expect(chips).to_be_visible()
                assert chips.evaluate("e=>e.scrollWidth<=e.clientWidth")
                chips.locator("input").nth(index).tap()
                expect(question).to_have_value(f"BTC와 ETH, SOL {label} 변화율 비교해줘")
                expect(chips).to_be_hidden()
                question.fill("")
            chips.locator("input").nth(3).tap()
            expect(question).to_have_value(volatility)
            question.fill("")
            compare = chips.locator("input").nth(4)
            assert compare.evaluate("n=>n.offsetHeight>=44 && n.scrollWidth<=n.clientWidth+1")
            compare.tap()
            expect(question).to_have_value(shift)
            expect(chips).to_be_hidden()
            question.fill("")
            q("#team-agent").select_option("FLOW")
            expect(chips).to_be_hidden()
            q("#brief-open").tap()
            expect(latest).to_contain_text(f"ETHUSDT 5봉 {eth:+.4f}%")
            assert len(saved) == 6
            for seq, body in saved.items():
                expect(q(f'#brief-items details[data-seq="{seq}"] .brief-answer p')).to_have_text(body)
            print("HUNTER 5m, 15m, 1h, unavailable 4h and stored replies after reload OK")
            print("HUNTER RMS change across two ten-return windows and three saved markets after reload OK")
            q("#brief-agent").select_option("FLOW")
            q("#brief-question").fill("OKX 거래소와 종가 차이가 얼마야?")
            flow_data = command("#brief-send", "brief")
            flow_reply = flow_data["dialogue"]["items"][-1]["replies"][0]
            assert flow_reply["reference"] == rows["FLOW"]["opinion_id"]
            for evidence in rows["FLOW"]["evidence"]:
                expect(latest).to_contain_text(evidence)
            # A new saved journal entry rebuilds the team's collapsed cards.
            if not quant.evaluate("n=>n.open"):
                quant.locator("summary").tap()
            quant.locator(".pair-ask").tap()
            expect(q("#brief-agent")).to_have_value("QUANT")
            expect(q("#brief-question")).to_have_value("이번 회차 BTC의 5분 수익률 상관계수를 알려줘.")
            quant_data = command("#brief-send", "brief")
            quant_reply = quant_data["dialogue"]["items"][-1]["replies"][0]
            assert quant_reply["reference"] == rows["QUANT"]["opinion_id"]
            assert quant_data["paper"] == first["paper"] and quant_data["team"] == first["team"]
            for symbol, r in paired.items():
                number = latest.locator(".answer-citation").filter(has_text=f"{symbol} r = {r:+.4f}")
                expect(number).to_have_count(1)
                assert number.evaluate("n=>n.clientHeight<=parseFloat(getComputedStyle(n).lineHeight)+1")
            expect(latest).to_contain_text("피어슨 상관계수")
            assert latest.locator(".brief-answer p").text_content() == quant_reply["answer"].split(" 의견 ID ")[0]
            reviewed = command("#desk-review", "review")
            assert any(e["target"] == "HUNTER" for e in reviewed["team"]["review"]["exchanges"])
            assert reviewed["paper"] == first["paper"]
            with page.expect_download() as out:
                q("#team-export").tap()
            minutes = json.loads(out.value.path().read_bytes())
            metrics = {o["agent"]:o["metrics"] for o in minutes["opinions"]}
            assert metrics["HUNTER"]["universe"] == ranked
            assert metrics["FLOW"]["peer"] == rows["FLOW"]["metrics"]["peer"]
            assert metrics["QUANT"]["correlations"] == pairs
            assert '"closes"' not in json.dumps(minutes) and '"source_id"' not in json.dumps(minutes)
            assert '"bars"' not in json.dumps(metrics)
            no_peers = command("#desk-research", "research")
            plain = {o["agent"]:o["metrics"] for o in no_peers["team"]["opinions"]}
            assert "universe" not in plain["HUNTER"] and "peer" not in plain["FLOW"]
            assert "correlations" not in plain["QUANT"]
            expect(quant.locator(".pair-report")).to_have_count(0)
            expect(q("#desk-team .peer-row")).to_have_count(0)
            q("#brief-open").tap()
            expect(q("#brief-round")).to_have_value(str(no_peers["team"]["seq"]))
            q("#brief-agent").select_option("HUNTER")
            q("#brief-question").fill(prompt)
            command("#brief-send", "brief")
            expect(latest).to_contain_text("검증된 비교 자료")
            expect(latest).to_contain_text("순위에서 제외했습니다")
            expect(latest).not_to_contain_text(f"ETHUSDT 5봉 {eth:+.4f}%")
            for unavailable in (volatility, shift):
                q("#brief-question").fill(unavailable)
                command("#brief-send", "brief")
                expect(latest).to_contain_text("비교를 보류합니다")
                expect(latest.locator(".brief-answer p")).not_to_contain_text("%")
            print("HUNTER relative strength across two 25-minute windows, saved values and missing peers OK")
            q("#brief-agent").select_option("QUANT")
            q("#brief-question").fill("BTC와 ETH의 상관관계는?")
            command("#brief-send", "brief")
            expect(latest).to_contain_text("저장된 상관계수가 없습니다")
            expect(latest).not_to_contain_text("r =")
            for venue, label in (("bybit", "Bybit"), ("okx", "OKX")):
                report["peer_coverage"].update(blocked_chart=venue, symbols=["ETHUSDT"] if venue == "okx" else [])
                page.reload()
                loaded = command("#ballots [data-inspect=COMMANDER]", "view")
                assert loaded["team"] == no_peers["team"]
                q("#desk-tabs [value=team]").tap()
                expect(q("#team-coverage")).to_contain_text(label+" 차트 검증 실패")
                expect(q("#team-coverage")).to_contain_text("다시 확인")
                expect(q("#desk-meta")).not_to_contain_text("비교 자료 미수신")
                if venue == "okx":
                    expect(q("#desk-meta")).to_contain_text("새 회의 비교 가능 · ETHUSDT")
                assert q("#desk-body").evaluate("n=>n.scrollWidth<=n.clientWidth")
            print("Bybit and OKX comparison exclusions, recovery instructions and preserved round OK")
            assert not errors, errors
            print("WebKit 320" if mobile else "Chromium desktop",
                  "private HUNTER ranking, FLOW venue spread, QUANT correlations, cutoff replay, export and absent inputs OK")
        finally:
            page.close()
            server.shutdown()


if __name__ == "__main__":
    with sync_playwright() as pw, patch("agents.analysis_app.fetch_public", side_effect=AssertionError), \
            patch("agents.analysis_peers.Peers.start", return_value=None):
        for engine, path, mobile in ((pw.chromium, "CHROMIUM_PATH", False), (pw.webkit, "WEBKIT_PATH", True)):
            browser = engine.launch(executable_path=os.environ.get(path))
            try:
                with TemporaryDirectory() as folder:
                    exercise(browser, mobile, Path(folder))
            finally:
                browser.close()
