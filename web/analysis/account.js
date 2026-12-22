// Only loaded when the owner explicitly enables the isolated sandbox.
const $ = id => document.getElementById(id)
const labels = {approve_test:'승인',decline_test:'거절',cancel_test:'해지'}
const verdict = {WAIT:'관망',SHORT:'하락',LONG:'상승'}
const message = {approve_test:'승인 처리했습니다.',decline_test:'거절 처리했습니다.',cancel_test:'해지했습니다.',
  save:'해당 마감 시각의 분석이 보관함에 있습니다.',delete:'체험 계정과 저장 자료를 삭제했습니다.'}

export function attach(current, format) {
  const dialog = $('sandbox')
  const open = $('profile')
  const body = $('account-body')
  const note = $('account-status')
  let member = null, busy = false, reviewed = null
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
  function render(result) {
    member=result.signed_in ? result : null
    body.replaceChildren()
    if (!member) {
      element('h3','체험 계정 만들기')
      element('p','개인정보 없이 발급한 코드로 로그인합니다. 세션은 최대 8시간 유지되며 새 로그인은 이전 세션을 종료합니다. 계정과 기록은 생성 7일 후 접근이 만료되고 다음 계정 요청에서 삭제됩니다.')
      button('체험 계정 생성','create').className='primary'
      element('h3','기존 계정으로 로그인')
      const label=element('label','SPACE BAR 체험 코드')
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
      element('h3','체험 코드를 별도로 보관하세요')
      element('p','다시 표시되지 않습니다. 코드를 가진 사람은 보관함을 열 수 있습니다. 다른 사람과 공유하지 마세요.')
      const secret=element('code',member.code)
      secret.id='new-code'
      delete member.code
    }
    element('h3',member.premium?'프리미엄 체험':'기본 체험')
    element('p','계정 '+member.id+' · '+format(member.expires*1000)+' 만료')
    const actions=element('div','')
    button('로그아웃','logout',actions)
    const remove=button('계정 삭제','delete',actions)
    remove.onclick=()=>{
      if (confirm('체험 계정과 보관함을 영구 삭제할까요?')) request('delete')
    }
    element('h3','내 분석 보관함 · '+member.history.length+' / '+(member.premium?30:5))
    reviewed=current()
    const save=button('현재 분석 저장','save')
    save.className='primary'
    save.disabled=!reviewed || member.history.some(r=>r.close_ms===reviewed.market.close_ms)
    if (reviewed) element('p',format(reviewed.market.close_ms)+' 마감 · '+verdict[reviewed.market.meeting.verdict])
    if (!reviewed) element('p','연결 상태를 확인한 뒤 다시 열어주세요.')
    for (const doc of member.history) {
      const item=element('details','')
      const label={CURRENT:'수집',DELAYED:'지연',HISTORY:'과거'}[doc.status]
      element('summary',format(doc.close_ms)+' · '+label+' · '+verdict[doc.meeting.verdict],item)
      element('p',doc.source+' BTC / USDT · '+doc.close.toLocaleString('en-US')+' USDT',item)
      element('p',doc.meeting.analysis.agents.map(v=>v.agent+' '+verdict[v.decision]).join(' · '),item)
      if (doc.models) element('p','모델 검토 · '+verdict[doc.models.decision],item)
    }
    element('h3','구독 결제 테스트')
    element('p','실제 청구 0원 · 자동 갱신 없음. 프리미엄은 보관 한도를 5개에서 30개로 늘립니다. 해지해도 기존 기록은 유지됩니다.')
    if (member.premium) button('해지 테스트','cancel_test')
    else {
      button('승인 테스트','approve_test')
      button('거절 테스트','decline_test')
    }
    for (const item of member.receipts) element('p',format(item.stamp*1000)+' · 모의 '+labels[item.result]+' · 0원')
  }
  async function request(action) {
    if (busy) return
    const payload={action}
    if (action==='login') {
      payload.code=$('login-code').value.trim()
      $('login-code').value=''
    }
    if (member && action!=='view') payload.account=member.id
    if (action.endsWith('_test')) payload.version=member.version
    if (action==='save') {
      if (!reviewed || reviewed.snapshot_id!==current()?.snapshot_id) {
        note.textContent='분석이 바뀌었거나 연결이 끊겼습니다. 창을 닫고 다시 확인하세요.'
        return
      }
      payload.close_ms=reviewed.market.close_ms
      payload.snapshot_id=reviewed.snapshot_id
    }
    busy=true
    note.textContent='확인 중…'
    body.inert=true
    const control=new AbortController()
    const timeout=setTimeout(()=>control.abort(),10000)
    try {
      const response=await fetch('/api/sandbox',{method:'POST',cache:'no-store',signal:control.signal,
        headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})
      if (!response.ok) throw Error(String(response.status))
      const result=await response.json()
      if (!result.sandbox || result.charged!==false) throw Error()
      if (!dialog.open) return
      render(result)
      note.textContent=message[action]||''
    } catch(error) {
      if (error.message==='403') {
        render({signed_in:false})
        note.textContent='세션 또는 체험 코드를 확인하세요. 계정이 바뀐 경우 다시 열어주세요.'
      } else if (error.message==='409') note.textContent='체험 계정 또는 보관 한도에 도달했습니다.'
      else note.textContent='결과를 확인할 수 없습니다. 창을 다시 열어 상태를 확인하세요.'
    } finally {
      clearTimeout(timeout)
      busy=false
      body.inert=false
    }
  }
  open.onclick=()=>{
    if (busy) return
    dialog.showModal()
    request('view')
  }
  $('close-account').onclick=()=>dialog.close()
  dialog.oncancel=e=>{if (busy) e.preventDefault()}
  dialog.onclose=()=>{
    member=null
    reviewed=null
    body.replaceChildren()
    note.textContent=''
  }
  window.addEventListener('pagehide',()=>dialog.close())
}
