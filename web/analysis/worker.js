// No cached application shell, credentials, reports or API responses.
const offline=`<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SPACE BAR · 연결 확인</title>
<style>
body{margin:0;background:#f4f6fa;color:#151f32;font:15px/1.7 system-ui,sans-serif;word-break:keep-all}
main{max-width:360px;margin:12vh auto;padding:26px}
strong{color:#315ff6;font-size:14px;letter-spacing:.07em}
h1{font-size:23px;line-height:1.4;margin:12px 0}
p{color:#50617a}a{display:inline-block;color:white;background:#315ff6;padding:11px 20px;border-radius:10px;font-weight:600;text-decoration:none}
</style></head>
<body><main><strong>SPACE BAR</strong><h1>프리뷰에 연결할 수 없습니다</h1>
<p>인터넷 연결과 프리뷰 실행 상태를 확인하세요. 비공개 분석 자료는 오프라인에서 열 수 없습니다.</p>
<a href="/">다시 연결</a></main></body></html>`

self.addEventListener('activate',event=>event.waitUntil(self.clients.claim()))
self.addEventListener('fetch',event=>{
  const request=event.request
  if (request.mode!=='navigate' || request.method!=='GET') return
  const url=new URL(request.url)
  if (url.origin!==self.location.origin || url.pathname!=='/' || url.search) return
  event.respondWith(fetch(request).catch(()=>new Response(offline,{
    status:503,headers:{
      'Content-Type':'text/html; charset=utf-8','Cache-Control':'no-store',
      'Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
      'Referrer-Policy':'no-referrer','X-Content-Type-Options':'nosniff'
    }
  })))
})
