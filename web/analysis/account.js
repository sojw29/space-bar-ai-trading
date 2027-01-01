// Only loaded when the owner explicitly enables the isolated sandbox.
const $ = id => document.getElementById(id)
const labels = {approve_test:'승인',decline_test:'거절',cancel_test:'해지'}
const message = {approve_test:'승인 처리했습니다.',decline_test:'거절 처리했습니다.',cancel_test:'해지했습니다.',
  remove_record:'선택한 회의록 한 건을 삭제했습니다.',
  save:'해당 마감 시각의 분석이 보관함에 있습니다.',delete:'계정과 저장 자료를 삭제했습니다.'}

export function attach(current, format, helpers) {
  const {analysisNotes,decision:verdict,reason,number,appendModelRecord,downloadJSON,desktopWindow}=helpers
  const stamp=ms=>format(ms)+' '+$('zone').textContent
  const dialog = $('sandbox')
  const open = $('profile')
  const body = $('account-body')
  const note = $('account-status')
  let member=null, reviewed=null, active=null, probe=null, lockTimer, checkTimer, deadline
  // Other tabs only need to know to discard their view, never who signed in.
  let changes
  try {
    changes=new BroadcastChannel('space-bar-trial')
    changes.onmessage=event=>{if (event.data==='reset' && dialog.open) lock()}
  } catch { /* A restricted browser can still check the session with the server. */ }
  open.hidden=false

  function element(tag, text, parent=body) {
    const node=document.createElement(tag)
    node.textContent=text
    parent.append(node)
    return node
  }
  function button(text, action, parent=body) {
    const node=element('button',text,parent)
    node.onclick=()=>request(action)
    return node
  }
  function savedMeeting(doc, key) {
    const {meeting,models}=doc
    const {agents,commander}=meeting.analysis
    const item=element('details','')
    const label={CURRENT:'수집',DELAYED:'지연',HISTORY:'과거'}[doc.status]
    element('summary',stamp(doc.close_ms)+' · '+label+' · '+verdict[meeting.verdict],item)
    // Build long records only when opened. No current quotes or model results
    // may replace missing evidence from an older snapshot.
    item.ontoggle=()=>{
      if (!item.open || item.childElementCount>1) return
      const sheet=element('div','',item)
      sheet.className='saved-meeting'
      element('b',doc.source+' · BTC / USDT · '+number(doc.close)+' USDT',sheet)
      element('p','저장 시점 '+stamp(doc.asof),sheet)
      const scope=doc.trial_window
      if (scope) {
        element('h4','저장 당시 백테스트 범위',sheet)
        element('p',desktopWindow(scope)||'과거 CSV · 5분봉 '+number(scope.bars,0)+'개',sheet)
        element('p','봉 시작 시각 '+stamp(scope.first_timestamp_ms)+' ~ '+stamp(scope.last_timestamp_ms),sheet)
      } else element('p','이전 회의록에는 백테스트 범위 기록이 없습니다.',sheet)
      element('h4','규칙 표결 · '+verdict[meeting.verdict],sheet)
      element('p','상승 '+commander.long_votes+' · 하락 '+commander.short_votes+' · 관망 '+
        (agents.length-commander.long_votes-commander.short_votes)+' · '+reason[meeting.review],sheet)
      element('p',commander.risk_veto?'변동성 한도 초과':'변동성 한도 이내',sheet)
      const notes=analysisNotes(doc)
      for (const vote of agents) {
        const row=element('div','',sheet)
        row.className='saved-rule'
        element('b',vote.agent+' · '+verdict[vote.decision],row)
        element('small',notes[vote.agent],row)
      }
      element('h4','모델 교차 검토 · '+(models?verdict[models.decision]:'미제공'),sheet)
      appendModelRecord(sheet,doc)
      const download=element('button','저장한 회의록 JSON',sheet)
      download.onclick=()=>checkSession(()=>downloadJSON(doc,'SPACE-BAR-MEETING-'+doc.close_ms+'.json'))
      if (key) {
        const remove=element('button','이 회의록 삭제',sheet)
        remove.className='remove-record'
        remove.onclick=()=>{
          if (confirm(stamp(doc.close_ms)+' 마감 회의록 한 건을 삭제할까요? 삭제 후 복구할 수 없습니다.')) {
            request('remove_record',{close_ms:doc.close_ms,record_key:key})
          }
        }
      }
    }
  }
  function clearPrivateView() {
    clearTimeout(lockTimer)
    clearTimeout(checkTimer)
    probe?.abort()
    probe=null
    member=null
    reviewed=null
    deadline=null
    body.replaceChildren()
    note.textContent=''
  }
  function lock() {
    active?.abort()
    active=null
    body.inert=false
    clearPrivateView()
    if (dialog.open) {
      note.textContent='보관함을 잠갔습니다. 창을 닫고 다시 열어 세션을 확인하세요.'
      dialog.scrollTop=0
    }
  }
  function dismiss() {
    dialog.close()
    lock()
  }
  const startTime=()=>({wall:Date.now(),tick:performance.now()})
  function left(limit) {
    return limit.ms-Math.max(0,Date.now()-limit.wall,performance.now()-limit.tick)
  }
  function watch(result,start) {
    const ms=result.session_remaining_ms
    if (!Number.isSafeInteger(ms) || ms<=0 || ms>8*3600000 ||
        !Number.isSafeInteger(result.session_expires) || result.session_expires<=0) return false
    // Anchor the server's remaining time to request start, never receipt.
    const next={...start,ms}
    if (!deadline || left(next)<left(deadline)) deadline=next
    const remaining=left(deadline)
    if (remaining<=0) return false
    clearTimeout(lockTimer)
    clearTimeout(checkTimer)
    lockTimer=setTimeout(lock,remaining)
    if (remaining>30000) checkTimer=setTimeout(checkSession,30000)
    return true
  }
  async function checkSession(onVerified) {
    if (!member || !dialog.open) return
    if (document.hidden || left(deadline)<=0) return lock()
    if (active) {
      if (!onVerified) checkTimer=setTimeout(checkSession,1000)
      return
    }
    // An export needs a fresh check started after the click. A periodic
    // check already in flight may predate a deletion in another tab.
    probe?.abort()
    const control=new AbortController()
    probe=control
    if (onVerified) {
      clearTimeout(checkTimer)
      active=control
      body.inert=true
    }
    const start=startTime()
    const timeout=setTimeout(()=>control.abort(),5000)
    try {
      const result=await send({action:'check_session',account:member.id},control)
      if (probe!==control) return
      if (document.hidden || !dialog.open || control.signal.aborted || left({...start,ms:5000})<=0 ||
          result.signed_in!==true || result.session_expires!==member.session_expires ||
          !watch(result,start)) return lock()
      if (result.archive_revision!==member.archive_revision) {
        lock()
        note.textContent='보관함이나 구독 내역이 바뀌어 잠갔습니다. 창을 닫고 다시 열어 확인하세요.'
        return
      }
      onVerified?.()
    } catch {
      if (probe===control) lock()
    } finally {
      clearTimeout(timeout)
      if (probe===control) probe=null
      if (active===control) {
        active=null
        body.inert=false
      }
    }
  }
  function render(result,start) {
    clearPrivateView()
    if (result.signed_in && (!/^[0-9a-f]{64}$/.test(result.archive_revision) || !watch(result,start))) return lock()
    member=result.signed_in ? result : null
    if (!member) {
      element('h3','체험 계정 만들기')
      element('p','이메일 없이 체험 코드로 로그인합니다. 세션은 최대 8시간 유지되며 새로 로그인하면 이전 세션이 종료됩니다.')
      element('p','체험 계정 생성 7일 후 접근이 만료됩니다. 서버가 실행 중이면 5분마다, 서버가 다시 시작될 때도 만료된 계정과 회의록, 모의 결제 내역을 삭제합니다.')
      element('p','분석가 데스크의 분석 요청과 질문도 계정에 저장되며 함께 삭제됩니다. 질문에 비밀번호나 개인정보를 입력하지 마세요.')
      button('체험 계정 생성','create').className='primary'
      if (result.research_days===90) {
        const option=element('details','')
        option.id='research-profile'
        element('summary','새 연구 계정으로 90일간 기록 보관',option)
        element('p','새 코드로 시작합니다. 기존 계정과 기록은 옮기거나 연장하지 않습니다. 별도 결제와 자동 갱신은 없습니다.',option)
        element('p','회의·분석·질문과 개인 모의 원장을 생성일부터 90일간 이 비공개 서버에 보관합니다. 만료 전에 직접 삭제할 수 있습니다. 기존 저장 한도와 8시간 세션 제한은 그대로입니다.',option)
        button('90일 보관에 동의하고 연구 계정 생성','create_research',option)
      }
      element('h3','기존 계정으로 로그인')
      const label=element('label','SPACE BAR 로그인 코드')
      const input=element('input','',label)
      input.autocomplete='off'
      input.type='password'
      input.maxLength=43
      input.id='login-code'
      input.onkeydown=e=>{if(e.key==='Enter')request('login')}
      button('로그인','login')
      return
    }
    if (member.code) {
      element('h3',member.retention_days===90?'연구 계정 코드를 별도로 보관하세요':'체험 코드를 별도로 보관하세요')
      element('p','이 화면을 벗어나면 코드가 사라집니다. 지금 안전한 곳에 보관하고 다른 사람과 공유하지 마세요.')
      const secret=element('code',member.code)
      secret.id='new-code'
      delete member.code
    }
    const research=member.retention_days===90
    const plan=member.premium?'프리미엄 체험':'기본 체험'
    element('h3',research?'90일 연구 계정 · '+plan:plan)
    element('p','계정 '+member.id+(research?' · 보관 종료 ':' · 체험 종료 ')+stamp(member.expires*1000))
    element('p','기한이 지나면 계정과 기록은 자동 삭제됩니다. 필요한 회의록은 종료 전에 내려받으세요.')
    element('p','세션 종료 '+stamp(member.session_expires*1000)+' · 다른 화면으로 이동하면 보관함이 닫힙니다.').id='session-limit'
    const actions=element('div','')
    button('로그아웃','logout',actions)
    const remove=button('계정 삭제','delete',actions)
    remove.onclick=()=>{
      if (confirm('계정과 저장한 분석, 질문, 회의록, 개인 모의 원장과 모의 결제 내역을 삭제할까요? 이미 내려받은 파일은 기기에 남습니다.')) request('delete')
    }
    const limit=member.premium?30:5
    const count=member.history.length
    element('h3','내 분석 보관함 · '+count+' / '+limit)
    reviewed=current()
    const save=button('현재 분석 저장','save')
    save.className='primary'
    const existing=reviewed && member.history.find(r=>r.close_ms===reviewed.market.close_ms)
    save.disabled=count>=limit || !reviewed || !!existing
    if (count) {
      const all=element('button','전체 회의록 JSON')
      all.onclick=()=>checkSession(()=>downloadJSON({paper_only:true,orders_enabled:false,history:member.history},
        'SPACE-BAR-MEETINGS-'+member.history[0].close_ms+'.json'))
    }
    if (!existing && count>=limit) element('p','새로 저장하려면 회의록을 '+(count-limit+1)+'건 삭제하세요. 보관할 자료는 먼저 내려받으세요.')
    if (reviewed) element('p',stamp(reviewed.market.close_ms)+' 마감 · '+verdict[reviewed.market.meeting.verdict])
    if (existing) {
      const id=member.record_snapshots?.[existing.close_ms]
      const comparable=existing.trial_window && id
      const same=comparable && id===reviewed.snapshot_id
      const status=element('p',same?'보관함 조회 시점의 분석과 일치하는 회의록이 있습니다.':
        (comparable?'같은 마감 시각에 다른 분석이 저장돼 있습니다.':'이전 회의록은 분석 범위를 대조할 수 없습니다.')+
        ' 기존 회의록을 유지합니다.')
      status.className=same?'archive-match':'archive-warning'
    }
    if (!reviewed) element('p',location.hash==='#report'?
      '보고서와 최신 분석이 일치하는지 확인할 수 없습니다. 연결을 확인하고 보고서를 다시 작성하세요.':
      '현재 분석을 저장할 수 없습니다. 연결 상태와 최신 봉을 확인한 뒤 다시 열어주세요.')
    element('p','마감 시점의 시세와 회의록을 저장합니다. 뉴스와 모의 원장은 포함되지 않습니다.')
    for (const doc of member.history) savedMeeting(doc,member.record_keys?.[doc.close_ms])
    element('h3','구독 결제 테스트')
    element('p','실제 청구 0원 · 자동 갱신 없음. 프리미엄은 보관 한도를 5개에서 30개로 늘립니다. 해지해도 기존 기록은 유지됩니다.')
    if (member.premium) button('해지 테스트','cancel_test')
    else {
      button('승인 테스트','approve_test')
      button('거절 테스트','decline_test')
    }
    for (const item of member.receipts) element('p',format(item.stamp*1000)+' · 모의 '+labels[item.result]+' · 0원')
  }
  async function send(payload,control) {
    const response=await fetch('/api/sandbox',{method:'POST',cache:'no-store',signal:control.signal,
      headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})
    if (!response.ok) throw Error(String(response.status))
    const result=await response.json()
    if (result.sandbox!==true || result.charged!==false || typeof result.signed_in!=='boolean') throw Error()
    return result
  }
  async function request(action, record) {
    if (active || !dialog.open) return
    if (document.hidden || (member && left(deadline)<=0)) return lock()
    const payload={action}
    if (action==='login') {
      payload.code=$('login-code').value.trim()
      $('login-code').value=''
    }
    if (member && action!=='view') payload.account=member.id
    if (action==='remove_record') {
      payload.close_ms=record.close_ms
      payload.record_key=record.record_key
    }
    if (action.endsWith('_test')) payload.version=member.version
    if (action==='save') {
      if (!reviewed || reviewed.snapshot_id!==current()?.snapshot_id) {
        note.textContent='분석이 바뀌었거나 연결이 끊겼습니다. 창을 닫고 다시 확인하세요.'
        return
      }
      payload.close_ms=reviewed.market.close_ms
      payload.snapshot_id=reviewed.snapshot_id
    }
    note.textContent='확인 중…'
    body.inert=true
    const control=new AbortController()
    active=control
    const start=startTime()
    const timeout=setTimeout(()=>control.abort(),10000)
    try {
      const result=await send(payload,control)
      if (control!==active || !dialog.open || document.hidden) return
      if (['create','create_research','login','logout','delete','remove_record'].includes(action)) changes?.postMessage('reset')
      if (action==='create_research') dialog.scrollTop=0
      if (member && left(deadline)<=0) return lock()
      render(result,start)
      if (active===control) note.textContent=result.save_conflict?
        '새로 저장하지 않았습니다. 같은 마감 시각의 기존 회의록을 유지했습니다.':message[action]||''
      if (result.save_conflict) dialog.scrollTop=0
      if (action==='remove_record') dialog.scrollTop=0
    } catch(error) {
      if (control!==active || !dialog.open) return
      if (error.message==='403') {
        // The current signed-out view already has the server's signup
        // choices. A rejected code does not invalidate those choices.
        if (action!=='login' || member) render({signed_in:false})
        note.textContent='세션 또는 로그인 코드를 확인하세요. 계정이 바뀐 경우 다시 열어주세요.'
      } else if (action==='remove_record' && error.message==='400') {
        note.textContent='삭제하지 않았습니다. 보관함을 다시 열어 해당 회의록을 확인하세요.'
        dialog.scrollTop=0
      } else if (error.message==='408') note.textContent='요청 수신 시간이 초과됐습니다. 창을 다시 열어 상태를 확인하세요.'
      else if (error.message==='409') note.textContent='체험 계정 또는 보관 한도에 도달했습니다.'
      else note.textContent='결과를 확인할 수 없습니다. 창을 다시 열어 상태를 확인하세요.'
    } finally {
      clearTimeout(timeout)
      if (control===active) {
        active=null
        body.inert=false
      }
    }
  }
  open.onclick=()=>{
    if (active || document.hidden) return
    dialog.showModal()
    request('view')
  }
  $('close-account').onclick=dismiss
  dialog.oncancel=event=>{event.preventDefault();dismiss()}
  dialog.onclose=()=>{if (!dialog.open) lock()}
  dialog.addEventListener('click',event=>{
    if (member && left(deadline)<=0) {
      event.stopImmediatePropagation()
      event.preventDefault()
      lock()
    }
  },true)
  document.addEventListener('visibilitychange',()=>{if (document.hidden) dismiss()})
  window.addEventListener('pagehide',dismiss)
  window.addEventListener('offline',()=>{if (dialog.open) lock()})
}
