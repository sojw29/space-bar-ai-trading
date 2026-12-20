"""Optional local Chromium test for network loss, resume and token rotation."""
from contextlib import contextmanager
from datetime import timedelta
import os
from pathlib import Path
import tempfile
from threading import Event, Thread
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from agents import paper_room_monitor as room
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


def slow_audit(page):
    """Hold a real response and trigger the two browser deadlines deterministically."""
    button = page.locator("#refresh")
    page.evaluate("""() => {
        const fetchRoom = window.fetch;
        const schedule = window.setTimeout;
        window.holdResponse = () => {
            const timers = {};
            let ready;
            window.slowReady = new Promise(resolve => { ready = resolve; });
            window.setTimeout = (fn, ms, ...rest) => {
                if (ms===12000 || ms===60000) {
                    timers[ms]=fn;
                    return;
                }
                return schedule(fn,ms,...rest);
            };
            window.deadline = ms => timers[ms]();
            window.fetch = async (url,opts) => {
                window.setTimeout = schedule;
                window.fetch = fetchRoom;
                window.auditSignal = opts.signal;
                const response = await fetchRoom(url,opts);
                const body = await response.text();
                return new Promise(resolve => {
                    window.releaseAudit = () => resolve(new Response(body));
                    ready();
                });
            };
            window.slowDone = refresh();
        };
    }""")
    for timeout in (False,True):
        page.evaluate("window.holdResponse()")
        page.evaluate("""() => Promise.race([window.slowReady,
            new Promise((_,reject) => setTimeout(()=>reject(Error("slow response missing")),4000))
        ])""")
        assert page.locator("#content").is_visible()
        assert button.is_disabled() and button.inner_text()=="검증 중…"
        assert page.evaluate("document.documentElement.scrollWidth")<=320
        page.evaluate("document.getElementById('refresh').click()")
        page.evaluate("window.deadline(12000)")
        assert button.is_disabled()
        assert "검증이 길어져" in page.locator("#status").inner_text()
        assert not page.locator("#content").is_visible()
        assert not page.locator("#chart *").count()
        assert page.evaluate("active.signal===window.auditSignal && !window.auditSignal.aborted")
        page.evaluate("refresh()")
        assert page.evaluate("active.signal===window.auditSignal")
        if timeout:
            page.evaluate("window.deadline(60000)")
            assert button.is_enabled()
            assert page.evaluate("active===null && window.auditSignal.aborted")
            assert "초과" in page.locator("#status").inner_text()
        page.evaluate("window.releaseAudit()")
        page.evaluate("window.slowDone")
        if timeout:
            assert not page.locator("#content").is_visible()
            assert "초과" in page.locator("#status").inner_text()
            page.evaluate("refresh()")
        page.locator("#content").wait_for()
        assert button.is_enabled() and button.inner_text()=="새로고침"
        assert page.locator("#chart *").count()>0

    # The HTTP promise can resume before a suspended timeout callback.
    page.evaluate("window.holdResponse()")
    page.evaluate("window.slowReady")
    page.evaluate("""async ()=>{
      const real = Date.now;
      Date.now = ()=>real()+61000;
      try {
        window.releaseAudit();
        await window.slowDone;
      } finally { Date.now = real; }
    }""")
    assert "초과" in page.locator("#status").inner_text()
    assert not page.locator("#content").is_visible()
    assert not page.locator("#chart *").count()
    assert page.evaluate("active===null && window.auditSignal.aborted")
    page.evaluate("refresh()")
    page.locator("#content").wait_for()


def check_server_elapsed(browser, path):
    """Fresh storage must not discard time observed by a different reader."""
    clock = [NOW.timestamp()]
    observe(path,provider="bybit",market_fetch=lambda _:market(),news_fetch=rss,clock=lambda:NOW)
    with patch.object(room,"_elapsed_ns",return_value=0) as timer, monitor(path,clock) as (port,token):
        url = f"http://127.0.0.1:{port}/#"+token
        first = browser.new_page()
        first.goto(url)
        first.locator("#content").wait_for()
        assert "장부 확인 완료" in first.locator("#status").inner_text()
        first.close()
        for elapsed in (100,200,290):
            timer.return_value = elapsed*1_000_000_000
            page = browser.new_page(viewport={"width":320,"height":740},is_mobile=True)
            page.set_default_timeout(5000)
            page.goto(url)
            page.locator("#content").wait_for()
            age = page.locator("#age").inner_text()
            assert elapsed+10<=int(age.split("후 ")[1].split("초")[0])<elapsed+15
            assert ("과거 판단" in page.locator("#decision").inner_text())==(elapsed==290)
            if elapsed<290:
                page.close()
        assert "서버 경과 시간 반영" in age
        assert "과거 기록" in page.locator("#checks").inner_text()
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        later = NOW+timedelta(minutes=5)
        observe(path,provider="bybit",market_fetch=lambda _:market(1),news_fetch=rss,clock=lambda:later)
        page.evaluate("refresh()")
        assert not page.locator("#content").is_visible()
        clock[0] = later.timestamp()
        page.evaluate("refresh()")
        assert "장부 확인 완료" in page.locator("#status").inner_text()
        assert "서버 경과 시간 반영" not in page.locator("#age").inner_text()
        page.close()


def check_mobile_age(browser, path):
    """A frozen server and a tab reload must not renew an old decision."""
    clock = [NOW.timestamp()]
    def add(i):
        now = NOW+timedelta(minutes=5*i)
        clock[0] = now.timestamp()
        observe(path,provider="bybit",market_fetch=lambda _:market(i),news_fetch=rss,clock=lambda:now)

    add(0)
    with monitor(path,clock) as (port,token):
        url = f"http://127.0.0.1:{port}/#"+token
        context = browser.new_context(viewport={"width":320,"height":740},is_mobile=True)
        page = context.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror",lambda exc:errors.append(str(exc)))
        page.goto(url)
        content = page.locator("#content")
        content.wait_for()
        def age():
            return int(page.locator("#age").inner_text().split("후 ")[1].split("초")[0])
        def jump(ms):
            page.evaluate("""ms=>{
              const real = Date.now;
              Date.now = ()=>real()+ms;
              status();
              Date.now = real;
              status();
            }""",ms)
        historical = page.get_by_text("과거 판단 · 시세 지연",exact=True)
        jump(180000)
        assert age()>=190 and not historical.is_visible()
        jump(630000)
        historical.wait_for()
        assert age()>=640
        stored = page.evaluate("JSON.parse(sessionStorage.getItem('monitor-clock-v1'))")
        assert set(stored)=={"asOf","steady","wall"}
        page.reload()
        historical.wait_for()
        assert age()>=640
        add(1)
        page.evaluate("refresh()")
        assert historical.is_visible() and age()>=340
        assert "과거 기록" in page.locator("#checks").inner_text()
        assert "12:05 UTC" in page.locator("#age").inner_text()
        add(2)
        page.evaluate("refresh()")
        assert not historical.is_visible() and 40<=age()<300
        assert page.locator("#decision").inner_text()=="모의 보유"
        assert page.evaluate("document.documentElement.scrollWidth")<=320
        # Simulate a later time recorded by another document in this tab
        # while the old page is in the back-forward cache.
        page.evaluate("""()=>{
          window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}));
          const point=JSON.parse(sessionStorage.getItem('monitor-clock-v1'));
          point.asOf+=310000;
          sessionStorage.setItem('monitor-clock-v1',JSON.stringify(point));
          window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}));
        }""")
        historical.wait_for()
        assert age()>=350
        # Simulate time spent away from the page. The device wall clock
        # alone advances, leaving the browser's monotonic reading unchanged.
        page.add_init_script("""
          if (sessionStorage.getItem('test-broken')){
            sessionStorage.setItem('monitor-clock-v1','{}');
          } else {
            const real=Date.now;
            Date.now=()=>real()+310000;
          }
        """)
        page.reload()
        historical.wait_for()
        assert age()>=660
        page.evaluate("sessionStorage.setItem('test-broken','1')")
        page.reload()
        page.get_by_text("저장된 시각을 확인할 수 없습니다.",exact=False).wait_for()
        assert not content.is_visible() and not page.locator("#chart *").count()
        assert not errors, errors
        context.close()

        # A private URL still works with storage disabled. In-memory checks
        # must cover the whole outage even if the next bar is different.
        context = browser.new_context(viewport={"width":320,"height":740},is_mobile=True)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.add_init_script("""Object.defineProperty(window,'sessionStorage',{
          get(){throw new DOMException('Blocked','SecurityError');}
        });""")
        page.goto(url)
        page.locator("#content").wait_for()
        page.evaluate("document.dispatchEvent(new Event('freeze'))")
        assert not page.locator("#content").is_visible()
        page.evaluate("window.dispatchEvent(new Event('online'))")
        page.evaluate("refresh()")
        assert page.evaluate("active===null")
        assert not page.locator("#content").is_visible()
        page.evaluate("document.dispatchEvent(new Event('resume'))")
        page.locator("#content").wait_for()
        jump(630000)
        add(3)
        page.evaluate("refresh()")
        assert "과거 판단" in page.locator("#decision").inner_text() and age()>=340
        page.reload()
        page.get_by_text("접근이 제한됩니다.",exact=False).wait_for()
        assert not page.locator("#content").is_visible()
        context.close()


def simultaneous_views(browser,path,clock):
    """Start one local audit on desktop, then let the mobile page join it."""
    desktop = browser.new_page(viewport={"width":1440,"height":900})
    mobile = browser.new_page(viewport={"width":320,"height":740},is_mobile=True,has_touch=True)
    errors = []
    for page in (desktop,mobile):
        page.set_default_timeout(5000)
        page.on("pageerror",lambda exc:errors.append(str(exc)))
    started, joined = Event(), Event()
    audit, wait = room.audit, room._SharedAudit.wait

    def paused(*args,**kwargs):
        result = audit(*args,**kwargs)
        started.set()
        if not joined.wait(5):
            raise TimeoutError()
        return result

    def waiting(batch):
        joined.set()
        return wait(batch)

    with monitor(path,clock) as (port,token):
        url = f"http://127.0.0.1:{port}/#"+token
        with patch.object(room,"audit",side_effect=paused) as reads, \
                patch.object(room._SharedAudit,"wait",waiting), \
                desktop.expect_response("**/api/room") as first, mobile.expect_response("**/api/room") as second:
            desktop.goto(url,wait_until="domcontentloaded")
            assert started.wait(3)
            mobile.goto(url,wait_until="domcontentloaded")
        assert first.value.status==second.value.status==200
        assert reads.call_count==1 and joined.is_set()
        assert first.value.body()==second.value.body()
        for page in (desktop,mobile):
            page.locator("#content").wait_for()
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        for selector in ("#identity","#decision"):
            assert desktop.locator(selector).inner_text()==mobile.locator(selector).inner_text()
        assert not errors, errors
        desktop.close()
        mobile.close()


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
        simultaneous_views(browser,path,clock)
        check_mobile_age(browser,path.with_name("mobile-age.sqlite"))
        check_server_elapsed(browser,path.with_name("server-elapsed.sqlite"))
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
            slow_audit(page)
            slider = page.locator("#candle-range")
            assert "직접 관측" in slider.get_attribute("aria-valuetext")
            assert "초기 계산용 47봉" in page.locator("#candle-legend").inner_text()
            plot = page.locator("#chart").bounding_box()
            assert 0 < slider.bounding_box()["width"] < plot["width"]
            assert page.locator("#last").inner_text()=="11:55 UTC"
            page.touchscreen.tap(plot["x"]+8,plot["y"]+50)
            assert "초기 계산용" in slider.get_attribute("aria-valuetext")
            page.locator("#candle-reset").tap()
            assert "직접 관측" in slider.get_attribute("aria-valuetext")
            context.set_offline(True)
            content.wait_for(state="hidden")
            assert "연결" in page.locator("#status").inner_text()
            assert not page.locator("#candle-values dd").count()
            assert not page.locator("#chart *").count()
            second = add(1)
            context.set_offline(False)
            page.locator("#identity").get_by_text(str(second),exact=False).wait_for()
            assert page.locator("#decision").inner_text() == "모의 보유"
            assert page.evaluate("document.documentElement.scrollWidth") <= 320

            # Simulate device sleep with a frozen server clock. Advance the
            # page's wall clock only. Reverting the device time or receiving
            # another response for this bar cannot make the bar live again.
            page.evaluate("""() => {
              const prior = Date.now;
              window.undoSleep = () => { Date.now = prior; };
              window.advanceSleep = ms => { Date.now = () => prior()+ms; };
            }""")
            # Small gaps must accumulate across several successful refreshes
            # returning identical (frozen) server timestamps.
            for delta in (105000,210000,315000):
                page.evaluate("ms => window.advanceSleep(ms)",delta)
                with page.expect_response("**/api/room") as response:
                    page.click("#refresh")
                assert not response.value.json()["stale"]
                page.wait_for_function("() => active===null")
            historical = page.get_by_text("과거 판단 · 시세 지연",exact=True)
            historical.wait_for()
            page.evaluate("window.undoSleep()")
            with page.expect_response("**/api/room") as response:
                page.click("#refresh")
            assert not response.value.json()["stale"]
            page.wait_for_function("() => active===null")
            assert historical.is_visible()
            assert "과거 기록" in page.locator("#checks").inner_text()
            assert "시세 지연" in page.locator("#status").inner_text()
            context.set_offline(True)
            content.wait_for(state="hidden")
            context.set_offline(False)
            historical.wait_for()
            third = add(2)
            page.click("#refresh")
            page.locator("#identity").get_by_text(str(third),exact=False).wait_for()
            assert not historical.is_visible()
            assert "장부 확인 완료" in page.locator("#status").inner_text()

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
            assert page.locator("#refresh").is_enabled()
            page.evaluate("refresh()")
            assert page.evaluate("active===null")
            page.evaluate("window.finishRequest()")
            page.evaluate("() => new Promise(resolve=>requestAnimationFrame(()=>resolve()))")
            assert not content.is_visible()
            page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))")
            content.wait_for()
            page.reload()
            content.wait_for()
            # The next two candles are reconstructed at the same later receipt.
            last = add(5)
            page.click("#refresh")
            page.locator("#identity").get_by_text(str(last),exact=False).wait_for()
            assert page.locator("#chart [data-recovered]").count()==2
            slider.press("ArrowLeft")
            origin = page.locator("#candle-origin").inner_text()
            assert "누락 후 복구" in origin and "12:25:10 UTC 수신" in origin
            selected = slider.get_attribute("aria-valuetext")
            assert "12:15 UTC 시작" in selected
            assert page.locator("#candle-values dd").all_text_contents()==["100.29","100.32","100.28","100.30"]
            next_stamp = add(6)
            page.click("#refresh")
            page.locator("#identity").get_by_text(str(next_stamp),exact=False).wait_for()
            assert slider.get_attribute("aria-valuetext")==selected
            assert slider.input_value()=="45"
            assert page.evaluate("document.documentElement.scrollWidth")<=320
            third = add(55)
            page.click("#refresh")
            page.locator("#identity").get_by_text(str(third),exact=False).wait_for()
            assert slider.input_value()=="47"
            assert "직접 관측" in slider.get_attribute("aria-valuetext")
            assert page.locator("#candle-reset").is_disabled()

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
            assert str(third) in page.locator("#identity").inner_text()
            page.reload()
            content.wait_for()
            assert not errors, errors
        browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder)/"room.sqlite")
