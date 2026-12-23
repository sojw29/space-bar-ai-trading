// No cached application shell, credentials, reports or API responses.
// This function runs in the fallback document. Keep it self-contained.
function reconnect() {
  const status=document.querySelector('[role="status"]')
  const retry=document.querySelector('#retry')
  const routes={'#home':'트레이딩룸','#news':'시장 뉴스','#paper':'모의 원장','#meeting':'AI 회의록',
    '#test':'백테스트','#office':'3D 룸','#report':'시장 보고서'}
  const route=location.hash
  const known=Object.hasOwn(routes,route)
  if (known) {
    document.querySelector('strong').textContent+=' · '+routes[route]
    document.querySelector('#report-note').hidden=route!=='#report'
  }
  let pending
  function cancel() {
    pending?.abort()
    pending=null
  }
  function resume() {
    cancel()
    if (!known || location.hash!==route) history.replaceState(null,'','/')
    location.reload()
  }
  retry.addEventListener('click',event=>{
    event.preventDefault()
    resume()
  })
  function pause() {
    cancel()
    status.textContent='연결이 돌아오거나 앱으로 복귀하면 다시 확인합니다.'
  }
  async function check() {
    if (pending || document.hidden || !navigator.onLine) return
    const controller=new AbortController()
    pending=controller
    const timer=setTimeout(()=>controller.abort(),6000)
    status.textContent='프리뷰 연결을 확인하고 있습니다.'
    try {
      const response=await fetch('/',{method:'HEAD',cache:'no-store',mode:'same-origin',
        redirect:'manual',signal:controller.signal})
      if (pending!==controller || document.hidden || controller.signal.aborted) return
      if (response.status===200 && response.headers.get('X-Space-Bar-Workspace')==='1') {
        resume()
        return
      }
    } catch {
      // A failed probe must not replace this document or trigger a retry loop.
    } finally {
      clearTimeout(timer)
      if (pending===controller) {
        pending=null
        status.textContent='프리뷰 실행 상태와 소유자 로그인을 확인한 뒤 다시 연결하세요.'
      }
    }
  }
  window.addEventListener('pagehide',cancel)
  window.addEventListener('pageshow',event=>{if (event.persisted) check()})
  document.addEventListener('visibilitychange',()=>document.hidden?pause():check())
  window.addEventListener('offline',pause)
  window.addEventListener('online',check)
  pause()
}

function offline() {
  const nonce=btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(18))))
  const html=`<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SPACE BAR · 연결 확인</title>
<style nonce="${nonce}">
body{margin:0;background:#f4f6fa;color:#151f32;font:15px/1.7 system-ui,sans-serif;word-break:keep-all}
main{max-width:360px;margin:10vh auto;padding:26px}
strong{color:#315ff6;font-size:14px;letter-spacing:.04em}
h1{font-size:23px;line-height:1.4;margin:12px 0}
p{color:#50617a}a{display:inline-block;color:white;background:#315ff6;padding:11px 20px;border-radius:10px;font-weight:600;text-decoration:none}
[role=status]{background:#e8eefb;color:#324978;padding:12px 14px;border-radius:10px;font-size:14px}
</style></head>
<body><main><strong>SPACE BAR</strong><h1>프리뷰에 연결할 수 없습니다</h1>
<p>비공개 분석 자료는 오프라인에서 열 수 없습니다.</p>
<p id="report-note" hidden>보고서를 다시 열면 최신 자료로 새로 작성합니다.</p>
<p role="status">인터넷 연결과 프리뷰 실행 상태를 확인하세요.</p>
<a id="retry" href="/">다시 연결</a></main>
<script nonce="${nonce}">(${reconnect.toString()})()</script></body></html>`
  return new Response(html,{status:503,headers:{
    'Content-Type':'text/html; charset=utf-8','Cache-Control':'no-store',
    'Content-Security-Policy':"default-src 'none'; script-src 'nonce-"+nonce+"'; style-src 'nonce-"+nonce+
      "'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
    'Referrer-Policy':'no-referrer','X-Content-Type-Options':'nosniff'
  }})
}

self.addEventListener('activate',event=>event.waitUntil(self.clients.claim()))
self.addEventListener('fetch',event=>{
  const request=event.request
  if (request.mode!=='navigate' || request.method!=='GET') return
  const url=new URL(request.url)
  if (url.origin!==self.location.origin || url.pathname!=='/' || url.search) return
  event.respondWith(fetch(request).catch(offline))
})
