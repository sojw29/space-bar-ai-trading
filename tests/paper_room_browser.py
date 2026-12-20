"""Optional browser check. Run from the repository root with PYTHONPATH=.:tests."""
from pathlib import Path
import os
import tempfile
from threading import Thread

from playwright.sync_api import sync_playwright

from agents.paper_room_monitor import server
from agents.paper_room_observer import observe
from test_paper_room_observer import NOW, market, rss


def run(path):
    clock = [NOW.timestamp()]
    observe(path,provider="bybit",market_fetch=lambda _:market(),
            news_fetch=rss,clock=lambda:NOW)
    httpd,token = server(path,clock=lambda:clock[0])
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
            page.goto(url+"#"+token)
            page.locator("#content").wait_for()
            assert "#" not in page.url
            assert page.locator("#votes li").count()==6
            assert page.locator("#decision").inner_text()=="모의 진입 대기"
            for width in (1280,390,320):
                page.set_viewport_size({"width":width,"height":940})
                page.wait_for_function("document.querySelector('#chart').clientWidth > 0")
                assert page.evaluate("document.documentElement.scrollWidth")<=width
            clock[0]+=600
            page.click("#refresh")
            page.get_by_text("과거 판단 · 시세 지연",exact=True).wait_for()
            page.route("**/api/room",lambda route:route.fulfill(status=503,body=""))
            page.click("#refresh")
            page.locator("#content").wait_for(state="hidden")
            assert not errors,errors
            browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder)/"observer.sqlite")
