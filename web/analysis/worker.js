// Never cache the authenticated preview, reports or API responses.
self.addEventListener('fetch', event => {
  if (event.request.mode !== 'navigate') return
  event.respondWith(fetch(event.request).catch(() => new Response(
    '<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SPACE BAR</title><h1>SPACE BAR</h1><p>연결이 끊겨 분석을 표시할 수 없습니다.</p><a href="/">다시 연결</a></html>',
    {status: 503, headers: {'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store'}}
  )))
})
