"""Exercise the optional workspace renderer and its failure modes entirely offline."""
from datetime import timedelta
from math import isclose
import os
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from analysis_viewport_browser import resize

from agents.analysis_app import Research, WorkspaceServer, handler
from agents.paper_room_advisors import TRAIN_BARS
from test_paper_room_advisors import history
from test_paper_room_observer import NOW, market


def inspect_station(page, name, row):
    page.locator(f'#stations button[data-id="{name}"]').tap()
    opener=page.locator("#focus-inspect")
    expect(opener).to_have_attribute("data-inspect",name)
    expect(opener).to_contain_text(name)
    opener.tap()
    desk=page.locator("#research-desk")
    expect(desk).to_be_visible()
    expect(desk.locator("#desk-name")).to_have_value(name)
    expect(desk.locator("#desk-state")).to_have_text("판단 유보" if name=="QUANT" else "분석 완료")
    expect(desk.locator(".desk-heading b")).to_have_text(name+" · "+row["task"])
    expect(desk.locator(".desk-heading strong")).to_have_class(row["decision"])
    expect(desk.locator(".desk-verdict")).to_have_text(row["result"])
    expect(desk.locator(".desk-line b")).to_have_text(["판단 근거","반대 근거","위험 요소","재검토 조건"])
    expect(desk.locator(".desk-line span")).to_have_text(
        [row[key] for key in ("evidence","counter","risk","invalid_if")])
    metrics=row["metrics"]
    assert metrics and desk.locator(".desk-values dt").all_inner_texts()==list(metrics)
    for shown,value in zip(desk.locator(".desk-values dd").all_inner_texts(),metrics.values(),strict=True):
        if isinstance(value,str):
            assert shown==value,(name,shown,value)
        else:
            assert isclose(float(shown.replace(",","")),value,rel_tol=1e-8),(name,shown,value)
    assert desk.evaluate("d=>[d,d.querySelector('#desk-body')].every(n=>n.scrollWidth<=n.clientWidth)")
    expect(desk.locator("#desk-ask")).to_be_hidden()
    desk.locator("#desk-close").tap()
    expect(desk).to_be_hidden()


def run():
    clock=[NOW]
    research=Research(history(TRAIN_BARS),clock=lambda:clock[0])
    with patch("agents.analysis_app.fetch_public",return_value=market()):
        research.update("market")
    package=Path(os.environ.get("THREE_DIR","web/e2e/node_modules/three"))
    with WorkspaceServer(("127.0.0.1",0),handler(research,three_dir=package)) as server, sync_playwright() as pw:
        thread=Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            base=f"http://127.0.0.1:{server.server_port}/"
            browser=pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"),args=[
                "--enable-webgl","--use-gl=angle","--use-angle=swiftshader","--disable-gpu-sandbox"])
            page=browser.new_page(has_touch=True)
            errors,resources=[],[]
            page.on("pageerror",lambda exc:errors.append(str(exc)))
            page.on("request",lambda request:resources.append(request.url))
            page.set_default_timeout(9000)
            page.add_init_script("""{
              window.draws=0;
              const gl=WebGL2RenderingContext.prototype,clear=gl.clear;
              gl.clear=function(...args){window.draws++;return clear.apply(this,args)}
            }""")
            with page.expect_response(base+"api/analysis") as first:
                page.goto(base)
            desk=first.value.json()["desk"]
            assert desk["status"]=="READY"
            page.locator("#health.good").wait_for()
            assert not any("/three/" in url or url.endswith("office.js") for url in resources)
            votes=page.locator("#agents .signal").all_inner_texts()
            result=page.locator("#outcome strong").inner_text()
            page.locator("#office-link").tap()
            page.locator('#floor[data-ready="true"]').wait_for()
            assert page.locator("#stations .signal").all_inner_texts()==votes
            assert page.locator("#focus-note strong").inner_text().endswith(result)
            assert all(u.startswith(base) for u in resources)
            assert len([u for u in resources if "/three/" in u])==2
            for width in (320,390,768,851,1440):
                resize(page,{"width":width,"height":900})
                assert page.locator(".desk-label").evaluate_all("""nodes=>{
                  const boxes=nodes.map(n=>n.getBoundingClientRect())
                  const frame=document.querySelector('#floor').getBoundingClientRect()
                  return boxes.length===7&&boxes.every((b,i)=>
                    b.left>=frame.left&&b.right<=frame.right&&b.top>=frame.top&&b.bottom<=frame.bottom&&
                    boxes.every((a,j)=>i===j||b.right<=a.left||b.left>=a.right||b.top>=a.bottom||b.bottom<=a.top))
                }"""),width
            for name in ("ECHO","PULSE","QUANT","APEX","ORBIT","ATLAS"):
                page.locator(f'.desk-label[data-id="{name}"]').tap()
                assert page.locator("#focus-note strong").inner_text().startswith(name+" ")
                assert page.locator(f'#stations button[data-id="{name}"]').get_attribute("aria-pressed")=="true"
            resize(page,{"width":390,"height":844})
            for name in ("COMMANDER","ECHO","PULSE","QUANT","APEX","ORBIT","ATLAS"):
                inspect_station(page,name,desk["rows"][name])
            resize(page,{"width":1440,"height":900})
            for index in (1,2,0):
                before=page.evaluate("draws")
                page.locator("#camera button").nth(index).click()
                page.wait_for_function("n=>draws>n",arg=before)
                expect(page.locator(".desk-label:visible")).to_have_count(1 if index==2 else 7)
            page.locator("#floor canvas").evaluate("""el=>{
              window.testLoss=el.getContext('webgl2').getExtension('WEBGL_lose_context')
              testLoss.loseContext()
            }""")
            page.locator("#floor.interrupted").wait_for()
            assert page.locator("#scene-note").is_visible()
            before=page.evaluate("draws")
            page.evaluate("testLoss.restoreContext()")
            page.wait_for_function("n=>draws>n",arg=before)
            page.locator("#scene-note").wait_for(state="hidden")
            # A fetch begun before pagehide may finish after pageshow. Hold
            # both bodies independently, even if AbortController fires.
            page.evaluate("""()=>{
              const original=window.fetch
              window.held=[]
              window.fetch=async (...args)=>{
                const res=await original(...args)
                if(args[0]!='/api/analysis') return res
                // Buffer independently of abort, preserving status and ballot headers.
                const copy=new Response(await res.arrayBuffer(),{status:res.status,headers:res.headers})
                return new Promise(resolve=>held.push(()=>resolve(copy)))
              }
              window.resumeFetch=()=>window.fetch=original
            }""")
            page.locator("#refresh").click()
            page.wait_for_function("()=>held.length===1")
            page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}))")
            assert page.locator('.desk-label[data-side="OFFLINE"]').count()==7
            assert page.locator("#reissue").is_disabled()
            page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))")
            page.wait_for_function("()=>held.length===2")
            page.evaluate("held[0]()")
            assert page.locator("#refresh").is_disabled()
            assert not page.locator("#health.good").count()
            assert page.locator('.desk-label[data-side="OFFLINE"]').count()==7
            page.evaluate("held[1]()")
            page.locator("#health.good").wait_for()
            assert not page.locator('.desk-label[data-side="OFFLINE"]').count()
            # Simulate an OS sleep that moves wall time but not performance.now.
            page.locator("#refresh").click()
            page.wait_for_function("()=>held.length===3")
            page.evaluate("""()=>{
              window.originalNow=Date.now
              Date.now=()=>originalNow()+301000
              held[2]()
              resumeFetch()
            }""")
            page.get_by_text("연결 끊김",exact=True).wait_for()
            assert page.locator('.desk-label[data-side="OFFLINE"]').count()==7
            page.evaluate("()=>{Date.now=originalNow}")
            page.locator("#refresh").click()
            page.locator("#health.good").wait_for()
            clock[0]+=timedelta(minutes=5)
            page.locator("#refresh").click()
            page.get_by_text("수집 지연",exact=True).wait_for()
            assert page.locator('.desk-label[data-side="OFFLINE"]').count()==7
            raw=market(1)
            raw["result"]["list"][2][5]=2000
            with patch("agents.analysis_app.fetch_public",return_value=raw):
                research.update("market")
            page.locator("#refresh").click()
            page.locator("#health.good").wait_for()
            assert not page.locator('.desk-label[data-side="OFFLINE"]').count()
            page.locator('nav a[href="#home"]').click()
            page.locator("#chart").wait_for()
            before=page.evaluate("draws")
            page.locator("#zone").click()
            assert page.evaluate("draws")==before
            assert not errors,errors
            page.close()

            fallback=browser.new_page()
            fallback.add_init_script("""{
              const context=HTMLCanvasElement.prototype.getContext
              HTMLCanvasElement.prototype.getContext=function(type,...args){
                return type.startsWith('webgl')?null:context.call(this,type,...args)
              }
            }""")
            fallback.goto(base+"#office")
            fallback.get_by_text("WebGL 2 지원",exact=False).wait_for(timeout=7000)
            fallback.locator('.room-info a').click()
            fallback.locator('#chart').wait_for()
            browser.close()
        finally:
            server.shutdown()
            thread.join(3)


if __name__=="__main__":
    run()
