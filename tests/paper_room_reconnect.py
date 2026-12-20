"""Optional local Chromium test for network loss, resume and token rotation."""
from contextlib import contextmanager
from datetime import timedelta
import os
from pathlib import Path
import tempfile
from threading import Thread

from playwright.sync_api import sync_playwright

from agents.paper_room_monitor import server
from agents.paper_room_observer import observe
from test_paper_room_observer import NOW, market, rss


@contextmanager
def monitor(path, clock, port=0):
    httpd, token = server(path, clock=lambda: clock[0], port=port)
    thread = Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd.server_port, token
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def run(path):
    clock = [NOW.timestamp()]
    def add(i):
        now = NOW + timedelta(minutes=5*i)
        clock[0] = now.timestamp()
        return observe(path, provider="bybit", market_fetch=lambda _: market(i),
                       news_fetch=rss, clock=lambda: now)["snapshot"]["bar_open_ms"]

    first = add(0)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
        context = browser.new_context(viewport={"width":320,"height":740}, is_mobile=True, has_touch=True)
        page = context.new_page()
        page.set_default_timeout(4000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        content = page.locator("#content")
        with monitor(path, clock) as (port, original):
            url = f"http://127.0.0.1:{port}/"
            page.goto(url+"#"+original)
            page.locator("#identity").get_by_text(str(first),exact=False).wait_for()
            assert page.url == url
            context.set_offline(True)
            content.wait_for(state="hidden")
            assert "연결" in page.locator("#status").inner_text()
            second = add(1)
            context.set_offline(False)
            page.locator("#identity").get_by_text(str(second),exact=False).wait_for()
            assert page.locator("#decision").inner_text() == "모의 보유"
            assert page.evaluate("document.documentElement.scrollWidth") <= 320

            # Simulate a late successful response racing with page suspension.
            page.evaluate("""() => {
              const actual = window.fetch;
              let received;
              window.responseReady = new Promise(resolve => { received = resolve; });
              window.fetch = async (url,init) => {
                window.fetch = actual;
                const result = await actual(url,init);
                const body = await result.text();
                return new Promise(resolve => {
                  window.finishRequest = () => resolve(new Response(body));
                  received();
                });
              };
            }""")
            page.click("#refresh")
            page.evaluate("""() => Promise.race([window.responseReady,
                new Promise((_,reject) => setTimeout(()=>reject(Error("no response")),4000))
            ])""")
            page.evaluate("window.dispatchEvent(new Event('pagehide'))")
            content.wait_for(state="hidden")
            page.evaluate("window.finishRequest()")
            page.evaluate("() => new Promise(resolve=>requestAnimationFrame(()=>resolve()))")
            assert not content.is_visible()
            page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))")
            content.wait_for()
            page.reload()
            content.wait_for()

        # New process, same local address, old access token must be rejected.
        with monitor(path,clock,port) as (_, fresh):
            assert original != fresh
            page.click("#refresh")
            page.get_by_text("접근이 제한됩니다.",exact=False).wait_for()
            assert not content.is_visible()
            assert page.evaluate("sessionStorage.getItem('monitor-token')") is None
            # Opening a new fragment in the existing tab does not reload the page.
            page.evaluate("fragment => location.hash=fragment", fresh)
            content.wait_for()
            assert page.url == url
            assert str(second) in page.locator("#identity").inner_text()
            page.reload()
            content.wait_for()
            assert not errors, errors
        browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder)/"room.sqlite")
