// Public rule evidence is always available independently of the optional
// models and the private journal. Only a signed-in session can write minutes.
const $=id=>document.getElementById(id)
const names=['ATLAS','ORBIT','ECHO','PULSE','QUANT','APEX','COMMANDER']
const labels={COMPLETE:'분석 완료',ABSTAIN:'판단 유보',INSUFFICIENT:'데이터 부족',ERROR:'분석 오류'}
const actions={CONVENE:'회의 소집',RUN:'분석 실행',ASK:'질문',SUBMIT:'최종 의견 제출'}
const reasons={
  DESK_MEETING_OPEN:'이미 소집된 회의입니다. 기록을 다시 확인하세요.',
  DESK_MEETING_REQUIRED:'같은 마감 시각의 회의를 먼저 소집하세요.',
  DESK_MARKET_CHANGED:'기준 봉이 바뀌었습니다. 최신 근거를 확인한 뒤 다시 요청하세요.',
  DESK_DELAYED:'데이터 만료 · 최신 확정봉을 받은 뒤 다시 시도하세요.',
  DESK_QUESTION_INVALID:'질문은 꺾쇠 없이 80자 이내로 입력하세요.',
  DESK_REPORT_INVALID:'시장 검증 실패 · 차트를 다시 확인하세요.',
  400:'분석 오류 · 입력과 시장 자료를 다시 확인하세요.',
  409:'다른 화면에서 기록이 바뀌었거나 보관 한도에 도달했습니다. 기록을 다시 확인하세요.',
  413:'요청이 깁니다. 질문을 줄여주세요.',
  503:'기록 검증 또는 저장 실패 · 보관함 상태를 확인하고 다시 시도하세요.'
}

function add(parent,tag,text,cls) {
  const node=document.createElement(tag)
  if (text!=null) node.textContent=text
  if (cls) node.className=cls
  parent.append(node)
  return node
}
function id() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('')
}

export function createDesk({time,decision,refresh}) {
  const dialog=$('research-desk'), select=$('desk-name'), content=$('desk-content')
  const stamp=value=>value?time(value,true,true)+' '+$('zone').textContent:'확인 대기'
  const text=(key,value)=>{$('desk-'+key).textContent=value}
  for (const name of names) add(select,'option',name).value=name
  let data, health, journal, op, expiry, tab, message='', access='', rendered
  const source=()=>data.status==='HISTORY'?'CSV':'BYBIT'
  const matches=d=>d && d.close_ms===data.market.close_ms && d.source===source()
  const active=()=>matches(journal?.active)
  const recent=()=>journal?.events.slice().reverse()||[]
  const row=()=>data?.desk?.rows[select.value]
  const display=value=>typeof value==='number'?
    value.toLocaleString('ko-KR',{maximumSignificantDigits:9}):value
  function displayState() {
    if (health.fault) return ['분석 오류',health.fault+' · 차트를 다시 확인하세요.']
    if (health.lost || access==='offline') return ['서버 연결 실패','네트워크를 확인하고 다시 연결하세요. 기존 기록만 표시합니다.']
    if (health.checking || (data.status==='HISTORY' && data.pending.includes('market')))
      return ['데이터 수집 중','공개 시세를 확인하는 동안 이전 분석만 표시합니다.']
    if (data.status!=='HISTORY' && !health.current)
      return ['데이터 만료','최근 확정봉을 기다립니다. 만료된 근거로 새 회의를 열 수 없습니다.']
    if (!data.desk) return ['분석 대기','분석가 정보가 없는 서버 응답입니다. 프리뷰를 다시 여세요.']
    if (data.desk.status!=='READY' || !row() || access==='error')
      return ['분석 오류','근거 대조 또는 기록 확인에 실패했습니다. 다시 확인하세요.']
    if (op?.writing) return ['분석 진행 중','서버에서 같은 기준 봉으로 계산하고 있습니다.']
    if (op) return ['분석 대기','개인 기록을 확인하고 있습니다.']
    return [labels[row().status],row().status==='INSUFFICIENT'?row().invalid_if:'']
  }

  function detail(parent,r) {
    if (!r) return
    const head=add(parent,'div',null,'desk-heading')
    add(head,'b',r.agent+' · '+r.task)
    add(head,'strong',decision[r.decision],r.decision)
    add(parent,'p',r.result,'desk-verdict')
    const list=add(parent,'dl',null,'desk-values')
    for (const [key,value] of Object.entries(r.metrics)) {
      const item=add(list,'div')
      add(item,'dt',key)
      add(item,'dd',display(value))
    }
    for (const [title,key] of [['판단 근거','evidence'],['반대 근거','counter'],['위험 요소','risk'],['재검토 조건','invalid_if']]) {
      const line=add(parent,'div',null,'desk-line')
      add(line,'b',title)
      add(line,'span',r[key])
    }
  }
  function transcript(parent,d) {
    for (const line of d.discussion) {
      const block=add(parent,'div',null,'desk-speech')
      add(block,'b',line.agent+(line.target?' → '+line.target:''))
      add(block,'p',line.text)
    }
  }
  function drawContent() {
    content.replaceChildren()
    if (tab==='detail') return detail(content,row())
    if (tab==='compare') {
      add(content,'p','같은 마감 봉을 기준으로 비교합니다. 최종 판단은 표결에 더하지 않습니다.')
      for (const name of names) {
        const r=data.desk?.rows[name]
        if (!r) continue
        const item=add(content,'button',null,'desk-compare')
        add(item,'b',name+' · '+(r.status==='COMPLETE'?decision[r.decision]:labels[r.status]))
        add(item,'span',r.evidence)
        item.onclick=()=>choose(name,'detail')
      }
      return
    }
    if (tab==='history') {
      const events=recent().filter(e=>e.data.rows[select.value])
      add(content,'p',journal?'최근 '+journal.events.length+'건 중 '+select.value+' 참여 '+events.length+'건 · 체험 계정 만료 시 삭제됩니다.':
        '내 보관함에 로그인하면 분석·질문·회의 기록을 확인할 수 있습니다.')
      for (const {kind,data:d,created_ms} of events) {
        const item=add(content,'details')
        add(item,'summary',stamp(created_ms)+' · '+actions[kind]+' · '+decision[d.rows[select.value].decision])
        add(item,'p',d.source+' · '+stamp(d.close_ms)+' 마감')
        if (d.answer) add(item,'p',d.question+' — '+d.answer)
        detail(item,d.rows[select.value])
        transcript(item,d)
      }
      return
    }
    const latest=recent().find(e=>e.data.meeting_id)
    if (!latest) {
      add(content,'p','회의를 소집하면 독립 분석 6건을 발표하고 서로의 근거를 검토합니다. COMMANDER가 위험 조건을 확인한 뒤 결론을 기록합니다.')
      return
    }
    const finished=latest.kind==='SUBMIT'
    add(content,'b',finished?'최종 의견 제출 완료':active()?'7명 참석 중 · 추가 분석 가능':'기준 봉 변경 · 이전 회의')
    add(content,'p',latest.data.source+' · '+stamp(latest.data.close_ms)+' 마감')
    if (finished) add(content,'p',latest.data.rows.COMMANDER.result,'desk-verdict')
    const rounds=recent().filter(e=>e.data.meeting_id===latest.data.meeting_id)
    for (const [index,event] of rounds.entries()) {
      const item=add(content,'details')
      add(item,'summary',actions[event.kind]+' · '+stamp(event.created_ms))
      item.open=index===0
      if (event.data.answer) add(item,'p',event.data.question+' — '+event.data.answer)
      transcript(item,event.data)
    }
  }
  function draw() {
    if (!dialog.open || !data) return
    const [status,why]=displayState(), name=select.value
    text('state',status)
    const locked=!['분석 완료','판단 유보'].includes(status) || !journal || !!op
    const latest=recent().find(e=>matches(e.data) && e.data.rows[name])
    const history=data.status==='HISTORY', next=data.market.close_ms+300000
    const meta=$('desk-meta')
    meta.replaceChildren()
    const warning=data.failed.includes('market')?' · 공개 시세 수집 실패':''
    add(meta,'b',(history?'과거 CSV':'Bybit 무기한')+' · '+stamp(data.market.close_ms)+' 마감'+warning)
    add(meta,'span','마지막 분석 '+stamp(latest?.created_ms || data.desk?.checked))
    add(meta,'span',data.source==='CSV'?'다음 분석 · 직접 실행':
      '다음 분석 · '+(health.current?stamp(next)+' 마감 후':'다음 확정봉 수신 후')+' · 접속 중')
    add(meta,'span',active()?'7명 회의 참석 중 · 추가 분석은 전체 근거를 다시 대조합니다.':
      latest?.kind==='SUBMIT'?'회의 종료 · 최종 의견 저장됨':'규칙 검토 참여 · 소집 대기')
    if (history) add(meta,'span','과거 검증용 · 현재 시장과 별개입니다.')
    const prompt=!data.sandbox?'개인 명령은 보관함이 설정된 비공개 서버에서 사용할 수 있습니다.':
      access==='login'?'근거는 바로 볼 수 있습니다. 분석 요청과 회의는 내 보관함 로그인 후 자동 저장됩니다.':''
    text('notice',[why,message,prompt].filter(Boolean).join(' '))
    $('desk-login').hidden=access!=='login'
    $('desk-retry').hidden=!why && !['offline','error'].includes(access)
    $('desk-retry').disabled=!!op
    $('desk-controls').hidden=!data.sandbox && !why
    for (const k of ['run','all','submit','convene']) {
      const b=$('desk-'+k)
      b.hidden=!journal || (k==='submit' && !active()) || (k==='convene' && !!active())
      b.disabled=locked
    }
    text('run',active()?'추가 분석':latest?'재분석 요청':'개별 분석 실행')
    $('desk-ask').hidden=!journal || !['detail','meeting'].includes(tab)
    $('desk-ask').querySelector('button').disabled=locked
    $('desk-question').disabled=locked
    const answer=recent().find(e=>e.kind==='ASK' && matches(e.data) && e.data.agent===name &&
      (tab!=='meeting' || (active() && e.data.meeting_id===journal.active.meeting_id)))
    $('desk-answer').hidden=!answer || $('desk-ask').hidden
    text('answer',answer?answer.data.question+' — '+answer.data.answer:'')
    select.disabled=!!op
    for (const b of $('desk-tabs').children) b.ariaPressed=String(b.value===tab)
    const key=JSON.stringify([data.snapshot_id,data.desk?.checked,journal?.version,tab,name,$('zone').textContent])
    if (key!==rendered) {
      rendered=key
      drawContent()
    }
  }
  function choose(name,view) {
    select.value=name
    tab=view
    message=''
    $('desk-question').value=''
    $('desk-body').scrollTop=0
    draw()
  }
  function clear() {
    clearTimeout(expiry)
    op?.controller.abort()
    op=null
    journal=null
    rendered=null
    message=access=''
    $('desk-question').value=''
    for (const key of ['answer','notice','meta','content','state']) text(key,'')
  }
  function close() {
    clear()
    dialog.close()
  }
  async function send(action,agent) {
    if (op || !dialog.open || !data.sandbox || document.hidden) return
    const writing=action!=='view'
    const payload={action}
    if (writing) {
      if (!journal || !['분석 완료','판단 유보'].includes(displayState()[0])) return
      Object.assign(payload,{agent,owner:journal.owner,expected:journal.version,request_id:id(),
        source:source(),close_ms:data.market.close_ms})
      if (action==='ask') payload.question=$('desk-question').value.trim()
    }
    const controller=new AbortController()
    op={controller,writing}
    access=message=''
    draw()
    const started=performance.now()
    const timeout=setTimeout(()=>controller.abort(),10000)
    try {
      const response=await fetch('/api/desk',{method:'POST',cache:'no-store',signal:controller.signal,
        headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})
      if (!response.ok) {
        const reason=response.status===400?(await response.json().catch(()=>({}))).reason:null
        throw Error(reason||String(response.status))
      }
      const result=await response.json()
      if (op?.controller!==controller || document.hidden || !dialog.open) return
      if (result.paper_only!==true || result.orders_enabled!==false || !Array.isArray(result.events) ||
          !Number.isSafeInteger(result.version) || !Number.isSafeInteger(result.session_remaining_ms) ||
          (writing && (payload.owner!==result.owner || result.version<=payload.expected))) throw Error('503')
      const remaining=result.session_remaining_ms-(performance.now()-started)
      if (remaining<=0) throw Error('403')
      journal=result
      clearTimeout(expiry)
      expiry=setTimeout(close,remaining)
      if (writing) {
        message=actions[action.toUpperCase()]+' · 개인 기록에 저장했습니다.'
        if (!matches(payload)) message+=' 기준 봉이 바뀌었습니다. 이전 결과는 기록에서 확인하세요.'
        if (action==='ask') $('desk-question').value=''
        if (action==='submit') select.value='COMMANDER'
        if (['convene','submit'].includes(action)) tab='meeting'
        if (action==='run' && tab!=='meeting') tab=agent==='ALL'?'compare':'detail'
        $('desk-body').scrollTop=0
      }
    } catch (error) {
      if (op?.controller!==controller) return
      journal=null
      access=error.message==='403'?'login':reasons[error.message]?'error':'offline'
      message=reasons[error.message] || (access==='offline'?'저장 여부는 기록을 다시 확인하세요.':'')
      if (error.message==='DESK_MARKET_CHANGED') refresh()
    } finally {
      clearTimeout(timeout)
      if (op?.controller===controller) {op=null;draw()}
    }
  }
  document.addEventListener('click',event=>{
    const button=event.target.closest('[data-inspect]')
    if (!button || !data || !names.includes(button.dataset.inspect)) return
    clear()
    dialog.showModal()
    choose(button.dataset.inspect,button.dataset.tab||'detail')
    send('view')
  })
  $('desk-close').onclick=close
  dialog.oncancel=clear
  dialog.onclose=()=>{if (!dialog.open) clear()}
  select.onchange=()=>choose(select.value,'detail')
  for (const b of $('desk-tabs').children) b.onclick=()=>choose(select.value,b.value)
  $('desk-run').onclick=()=>send('run',select.value)
  $('desk-all').onclick=()=>send('run','ALL')
  $('desk-convene').onclick=()=>send('convene','ALL')
  $('desk-submit').onclick=()=>send('submit','ALL')
  $('desk-ask').onsubmit=e=>{e.preventDefault();send('ask',select.value)}
  $('desk-login').onclick=()=>{close();$('profile').click()}
  $('desk-retry').onclick=()=>{refresh();send('view')}
  document.addEventListener('visibilitychange',()=>{if (document.hidden) close()})
  window.addEventListener('pagehide',close)
  window.addEventListener('offline',()=>{clear();access='offline';draw()})
  // A login on another device revokes this cookie without a local broadcast.
  setInterval(async()=>{
    if (!dialog.open || !journal || document.hidden || op) return
    const current=journal
    const controller=new AbortController()
    const timer=setTimeout(()=>controller.abort(),6000)
    try {
      const response=await fetch('/api/sandbox',{method:'POST',cache:'no-store',signal:controller.signal,
        headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'check_session',account:current.owner})})
      const check=await response.json()
      if (!response.ok || check.signed_in!==true || check.session_expires!==current.session_expires) throw Error()
    } catch {
      if (journal===current) close()
    } finally {clearTimeout(timer)}
  },30000)
  try {
    const changes=new BroadcastChannel('space-bar-trial')
    changes.onmessage=event=>{if (event.data==='reset') close()}
  } catch { /* The server still authenticates every request. */ }

  return {
    update(report,state) {data=report;health=state;draw()},
    explain(list,modelMessage) {
      for (const entry of list.querySelectorAll('details')) {
        const name=entry.dataset.agent, r=data.desk?.rows[name]
        const detail=entry.querySelector('.ballot-detail')
        const button=detail.querySelector('button')
        if (r) {
          button.before(add(detail,'p',labels[r.status]+' · '+r.result))
          button.before(add(detail,'p','반대 근거 · '+r.counter))
        }
        if (!data.market.models && names.slice(0,3).includes(name))
          button.before(add(detail,'p','별도 AI 모델 · '+modelMessage))
      }
    }
  }
}
