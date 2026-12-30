// The server owns the clock, the session grant and the work queue.
const times=['morning','evening','weekly','monthly']
const keys=['interval',...times,'movement_bps','positions']
const labels={interval:'정기 분석',morning:'아침 브리핑',evening:'일일 마감',weekly:'주간 평가 · 일요일',
  monthly:'월간 위원회 · 매월 1일',movement:'급변 감지',positions:'보유 위험 검토',audit:'사후 평가'}
const states={DONE:'완료',SKIPPED:'건너뜀',RETRY:'재시도 대기',FAILED:'실패',RUNNING:'확인 중',CANCELLED:'취소'}
const statuses={OFF:'사용 안 함',ACTIVE:'예약 중',PAUSED:'일시정지',REAUTHORIZE:'재승인 필요',OFFLINE:'서버 중지'}
// Older schedules have no audit key. Only explicit opt-in is sent.
const same=(a,b)=>keys.every(k=>a[k]===b[k]) && (a.audit===true)===(b.audit===true)
const meetings=c=>keys.some(k=>c[k])
const count=n=>Number.isSafeInteger(n) && n>=0
const seq=n=>count(n) && n>0
const instant=n=>count(n) && n<253402268400000
const stamp=n=>new Date(n+9*3600000).toISOString().slice(0,19).replace('T',' ')+' KST'
const known=(obj,k)=>typeof k==='string' && Object.hasOwn(obj,k)
function invalid(c) {
  if (!c || ![0,15,30,60,120,240].includes(c.interval) || typeof c.positions!=='boolean' ||
      (Object.hasOwn(c,'audit') && typeof c.audit!=='boolean'))
    return '실행 기준을 확인하세요.'
  if (times.some(k=>typeof c[k]!=='string' || (c[k] && !/^(?:[01]\d|2[0-3]):[0-5][05]$/.test(c[k]))))
    return '예약 시각은 5분 단위로 입력하거나 비워 두세요.'
  const n=c.movement_bps
  if (n!==0 && (!count(n) || n<25 || n>3000)) return '변동 폭은 0 또는 0.25~30%로 소수 둘째 자리까지 입력하세요.'
  return meetings(c) || c.audit===true?'':'실행 조건을 하나 이상 선택하세요.'
}
function valid(s) {
  return s && known(statuses,s.status) && s.available===(s.status!=='OFFLINE') &&
    count(s.revision) && !invalid(s.config) && instant(s.expires_ms) &&
    (s.next_ms===null || (s.status==='ACTIVE' && instant(s.next_ms) && s.next_ms<s.expires_ms)) &&
    Array.isArray(s.history) && s.history.every(h=>h && instant(h.close_ms) && count(h.attempts) &&
      known(states,h.state) && Array.isArray(h.topics) && h.topics.every(k=>known(labels,k)) &&
      typeof h.message==='string' && (h.seq===null || seq(h.seq)) &&
      (h.audit_seq==null || seq(h.audit_seq)))
}
function add(parent,kind,text='') {
  const node=document.createElement(kind)
  node.textContent=text
  parent.append(node)
  return node
}
// The same scheduled batch may grade earlier opinions. Only the REVIEW's
// own later receipt in this authenticated audit snapshot grades this meeting.
function assessment(h,journal,full) {
  const rows=(full || journal.audit)?.items
  // desk.validAudit checks individual prices and score calculations. Match
  // only adjacent subjects in the newest-first projection, never by time alone.
  if (journal.audit_error || !Array.isArray(rows) ||
      (full?rows.length!==journal.audit.total:rows.length>30) ||
      !rows.every((r,i)=>seq(r?.seq) && r.seq<=journal.version && (!i || r.seq<rows[i-1].seq) &&
        r.seq!==h.review_seq+1 && r.seq!==h.audit_seq)) return null
  const i=rows.findIndex(r=>r.seq===h.review_seq)
  const review=rows[i], initial=rows[i+1]
  if (review?.kind!=='REVIEW' || initial?.kind!=='RESEARCH' || initial.seq!==h.seq ||
      !instant(review.published_ms) || !h.close_ms || h.close_ms%300000 ||
      review.published_ms!==initial.published_ms || review.published_ms<h.close_ms ||
      review.published_ms>=h.close_ms+300000 ||
      ![review,initial].every(r=>r.source==='BYBIT' && r.close_ms===h.close_ms &&
        r.start_ms===h.close_ms+300000 && r.end_ms===r.start_ms+1800000 &&
        ['PENDING','READY','SCORED'].includes(r.status))) return null
  if (review.status==='SCORED') {
    if (review.prior_seq!==h.seq || !seq(review.audit_seq) || review.audit_seq>journal.version ||
        review.audit_seq<=h.review_seq+1 || review.audit_seq===h.audit_seq ||
        !instant(review.recorded_ms) || review.recorded_ms<review.end_ms ||
        !Number.isFinite(review.change_pct) || review.change_pct<=-100 ||
        rows.some(r=>r.seq===review.audit_seq ||
          (r.audit_seq===review.audit_seq && r.recorded_ms!==review.recorded_ms) ||
          (r.status==='SCORED' && r.start_ms===review.start_ms &&
            (r.open!==review.open || r.close!==review.close || r.change_pct!==review.change_pct)))) return null
  }
  return review
}
function records(li,h,journal,full,inspect) {
  if (h.state!=='DONE' || !count(journal.version)) return
  const graded=seq(h.audit_seq) && h.audit_seq<=journal.version
  const hint='회의 성과 감사 → 전체 감사 조회에서 확인하세요.'
  if (!h.topics.some(k=>k!=='audit' && known(labels,k))) {
    if (graded && !h.seq && !h.review_seq && h.topics.length===1 && h.topics[0]==='audit')
      add(li,'div','평가 #'+h.audit_seq).className='schedule-records'
    else add(li,'small','기록 번호 확인 불가 · '+hint)
    return
  }
  const analysis=seq(h.seq) && h.seq+2<=journal.version
  const linked=analysis && h.review_seq===h.seq+1
  const ids=analysis?['분석 #'+h.seq]:[]
  if (linked) ids.push('회의 #'+h.review_seq)
  if (analysis && graded && h.audit_seq===h.seq+3) ids.push('이전 의견 평가 #'+h.audit_seq)
  if (ids.length) add(li,'div',ids.join(' · ')).className='schedule-records'
  const review=linked && assessment(h,journal,full)
  const line=add(li,'div')
  line.className='schedule-assessment'
  if (!review) {
    line.textContent='이번 회의 평가 확인 불가'
    add(li,'small',full?'전체 감사의 분석과 회의가 일치하지 않습니다. 개인 기록을 새로고침하세요.':
      '최근 감사 30건에서 대조하지 못했습니다. '+hint)
  } else if (review.status==='SCORED') {
    line.textContent='이번 회의 평가 #'+review.audit_seq+' · BTC 6봉 '
    const move=(review.change_pct>=0?'+':'')+review.change_pct.toFixed(4)+'%'
    add(line,'span',move).className='audit-move'
    add(li,'small','게시 다음 5분 경계부터 30분간 가격 변화입니다. 개인 손익이나 적중률을 뜻하지 않습니다.')
  } else {
    line.textContent=review.status==='READY'?'이번 회의 평가 시점 도달':'이번 회의 평가 대기'
    add(li,'small',stamp(review.end_ms)+' 평가 구간 종료')
  }
  if (full && review) add(li,'small','전체 감사 기록과 대조함')
  // A missing partner beyond the 30-row projection can only be
  // resolved by explicitly reading the authenticated complete history.
  const recent=journal.audit
  if (linked && inspect && (review || (!full && !journal.audit_error && recent?.total>30 &&
      h.seq<recent.items.at(-1)?.seq))) {
    const see=add(li,'button','회의 #'+h.review_seq+' 평가 기록 열기')
    see.type='button'
    see.onclick=event=>{
      if (event.isTrusted && see.isConnected) inspect(h)
    }
  }
}
export function createSchedule({submit,refresh,inspect}) {
  const panel=document.getElementById('team-schedule')
  const $=key=>document.getElementById('schedule-'+key)
  let latest, owner, base, busy, feedback='', success=false
  for (const k of times) {
    const row=add($('times'),'div')
    const id='schedule-'+k
    add(row,'label',labels[k]).htmlFor=id
    const slot=add(row,'div')
    slot.className='schedule-slot'
    const input=Object.assign(add(slot,'input'),{id,type:'time',step:'300'})
    const off=add(slot,'button','끄기')
    off.type='button'
    off.setAttribute('aria-label',labels[k]+' 끄기')
    off.onclick=()=>{input.value='';edit()}
  }
  function read() {
    const n=$('movement').valueAsNumber, bps=Math.round(n*100)
    const config={interval:Number($('interval').value),movement_bps:bps/100===n?bps:null,
      positions:$('positions').checked}
    if ($('audit').checked) config.audit=true
    for (const k of times) {
      const input=$(k)
      config[k]=input.validity.badInput?null:input.value.replace(/^(\d\d:\d\d):00$/,'$1')
    }
    return config
  }
  function reset() {
    base=latest
    const c=base.config
    $('interval').value=String(c.interval)
    for (const k of times) $(k).value=c[k]
    $('movement').value=(c.movement_bps/100).toFixed(2)
    $('positions').checked=c.positions
    $('audit').checked=c.audit===true
    feedback=''
    success=false
  }
  function controls() {
    if (!latest) return
    const c=read(), error=invalid(c), stored=latest.config
    const dirty=!same(c,stored), conflict=dirty && base.revision!==latest.revision
    const active=latest.status==='ACTIVE'
    $('fields').disabled=busy || !latest.available
    $('refresh').disabled=busy
    $('pause').hidden=!active && !(!latest.available && latest.revision)
    $('pause').disabled=busy || $('pause').hidden
    $('save').textContent=active?'변경 저장':latest.revision?'예약 재개':'예약 시작'
    $('save').disabled=$('fields').disabled || !!error || conflict || (active && !dirty)
    $('reset').disabled=busy || !dirty
    $('conflict').hidden=!conflict
    $('keep').disabled=busy || !latest.available
    $('current').textContent=conflict?'서버 저장값 · '+[
      stored.interval?stored.interval+'분 간격':'정기 꺼짐',...times.map(k=>labels[k]+' '+(stored[k]||'꺼짐')),
      '변동 '+(stored.movement_bps?stored.movement_bps/100+'%':'꺼짐'),'보유 검토 '+(stored.positions?'켬':'꺼짐'),
      '5분마다 사후 평가 '+(stored.audit?'켬':'꺼짐')
    ].join(' · '):''
    $('notice').textContent=conflict?'다른 화면에서 예약이 바뀌었습니다. 저장값을 확인하고 사용할 설정을 선택하세요.':
      [feedback,error || (dirty?'저장하지 않은 변경이 있습니다.':'')].filter(Boolean).join(' ')
    $('notice').toggleAttribute('data-success',success && !dirty)
  }
  function edit() {
    feedback=''
    success=false
    controls()
  }
  function clear() {
    if (!latest) return
    panel.open=false
    panel.hidden=true
    delete panel.dataset.status
    latest=owner=base=null
    feedback=''
    success=false
    $('form').reset()
    for (const key of ['status','mode','next','expiry','condition','notice','current','history']) $(key).replaceChildren()
    for (const key of ['fields','refresh','pause','save','reset','keep']) $(key).disabled=true
    $('conflict').hidden=$('pause').hidden=true
    $('save').textContent='예약 시작'
  }
  // Only the schedule projection is redrawn. Never reset an unsaved
  // draft when the verified full audit is opened, withdrawn or refreshed.
  function historyRows(journal,full=null) {
    if (!latest || journal?.schedule!==latest || journal.owner!==owner) return
    const s=latest
    const history=$('history')
    history.replaceChildren()
    if (!s.history.length) add(history,'li','아직 실행 기록이 없습니다.')
    for (const h of s.history) {
      const li=add(history,'li')
      li.dataset.state=h.state
      add(li,'b',states[h.state]+' · '+h.attempts+'회 시도')
      records(li,h,journal,full,inspect)
      add(li,'small',stamp(h.close_ms)+' 마감')
      if (h.topics.length) add(li,'div',h.topics.map(k=>labels[k]).join(' / '))
      if (h.message) add(li,'small',h.message)
    }
  }
  function show(journal,locked,current) {
    const s=journal?.schedule
    if (!valid(s)) return clear()
    if (owner!==journal.owner) clear()
    if (latest!==s) {
      const untouched=!base || same(read(),base.config)
      owner=journal.owner
      latest=s
      if (untouched || same(read(),s.config)) reset()
      panel.hidden=false
      panel.dataset.status=s.status
      $('status').textContent=statuses[s.status]
      $('mode').textContent=s.revision?'저장값 · '+(!s.config.audit?'예약 회의 때 사후 평가':
        meetings(s.config)?'회의 조건과 별도로 5분마다 사후 평가 확인':'5분마다 사후 평가만 확인'):''
      $('next').textContent=s.next_ms!==null?'다음 확인 · '+stamp(s.next_ms):
        s.status==='ACTIVE'?'로그인 만료 전 남은 일정 없음':s.status==='REAUTHORIZE'?
          '이전 세션 종료 · 예약 재개가 필요합니다.':!s.available?'자동 회의 서버를 사용할 수 없습니다.':'다음 일정 없음'
      $('expiry').textContent='로그인 만료 · '+stamp(s.expires_ms)
      historyRows(journal)
    }
    $('condition').textContent=!s.available?'서버에서 자동 회의를 켜야 예약할 수 있습니다.':
      '5분봉 마감 30초 후 일정 확인'+(current?'':' · Bybit 최신 시세 확인 필요')
    busy=locked
    controls()
  }
  function request(enabled,account) {
    if (!latest || !panel.open || busy || owner!==account || typeof enabled!=='boolean') return
    controls()
    if ($(enabled?'save':'pause').disabled) return
    // An invalid or unfinished draft must never prevent a pause.
    const c=enabled?read():latest.config
    const config=Object.fromEntries(keys.map(k=>[k,c[k]]))
    if (c.audit===true) config.audit=true
    return {action:'schedule',owner,expected:latest.revision,enabled,config}
  }
  function notice(message,ok=false) {
    feedback=message
    success=ok
    controls()
    return message
  }
  function saved(journal,payload,current) {
    const s=journal.schedule
    if (!valid(s) || s.revision!==payload.expected+1 || !same(s.config,payload.config) ||
        !(payload.enabled?['ACTIVE']:['PAUSED','OFFLINE']).includes(s.status))
      return notice('저장 결과를 대조하지 못했습니다. 상태를 갱신하세요.')
    if (latest && owner===payload.owner) {
      base=s
      show(journal,true,current)
    }
    return notice(payload.enabled?'예약을 저장했습니다.':'예약을 일시정지했습니다.',true)
  }
  $('form').oninput=$('form').onchange=edit
  $('form').onsubmit=e=>{e.preventDefault();submit(true)}
  $('pause').onclick=()=>submit(false)
  $('refresh').onclick=refresh
  $('reset').onclick=()=>{reset();controls()}
  $('keep').onclick=()=>{base=latest;edit()}
  return {show,clear,request,saved,notice,historyRows,assessment}
}
