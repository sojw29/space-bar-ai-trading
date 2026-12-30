// Bundled after the library verifier. Nothing from the selected file leaves this page.
{
  const $=name=>document.getElementById('reader-'+name)
  const states={scored:'평가 완료',due:'평가 확인 필요',pending:'마감 대기'}
  const findings={OBSERVED:'관측 완료',PARTIAL:'부분 확인',INSUFFICIENT:'자료 부족',ERROR:'분석 오류'}
  const directions={LONG:'상승',SHORT:'하락',WAIT:'관망'}
  const filters=['asof','number','purpose','regime','state','veto','agent','finding'].map($)
  const size=10
  let library=null, ticket=0, page=0

  function add(parent,tag,text,cls) {
    const node=document.createElement(tag)
    if (text!=null) node.textContent=text
    if (cls) node.className=cls
    parent.append(node)
    return node
  }
  for (const [key,options] of [['purpose',libraryPurposes],['regime',libraryRegimes],['state',states],['finding',findings]])
    for (const [value,label] of Object.entries(options)) add($(key),'option',label).value=value
  for (const agent of libraryRoles) add($('agent'),'option',agent).value=agent

  function clearRows() {
    $('items').replaceChildren()
    $('summary').replaceChildren()
    $('count').textContent=$('page').textContent=''
    $('count').removeAttribute('data-error')
    $('pages').hidden=true
    $('prev').disabled=$('next').disabled=true
  }
  function reset() {
    for (const field of filters) field.value=field.tagName==='SELECT'?'all':''
    page=0
  }
  function clear(message) {
    ticket++
    library=null
    $('file').value=''
    $('result').hidden=true
    $('filters').open=true
    $('status').textContent=message
    $('status').removeAttribute('data-error')
    reset()
    clearRows()
  }
  function invalid(error) {
    const hint=error?.name==='NotReadableError'?'기기에 파일을 내려받은 뒤 다시 선택하세요.':
      !globalThis.crypto?.subtle?'개인 프리뷰의 HTTPS 열람기에서 다시 시도하세요.':
      '2 MiB 이하의 원래 회의 결과 JSON 파일인지 확인하세요.'
    clear('파일을 열 수 없습니다. '+hint)
    $('status').setAttribute('data-error','')
  }
  const stamp=ms=>new Date(ms+32400000).toISOString().slice(0,23).replace('T',' ')
  const number=n=>n.toLocaleString('ko-KR',{maximumSignificantDigits:10})
  function when(parent,label,ms) {
    const p=add(parent,'p',label+' ','meta')
    add(p,'time',stamp(ms)).dateTime=new Date(ms).toISOString()
  }
  function grade(row,opinion) {
    // Compare only with the REVIEW window. A WAIT is never a failed forecast.
    if (opinion.status!=='OBSERVED' || opinion.direction==='WAIT' || !row.assessment) return null
    const change=row.closing/row.opening-1
    return opinion.direction==='LONG'?change>0:change<0
  }
  function matching(opinion) {
    return ($('agent').value==='all' || $('agent').value===opinion.agent) &&
      ($('finding').value==='all' || $('finding').value===opinion.status)
  }
  function renderSummary(rows,asof) {
    const parent=$('summary')
    when(parent,'조회 기준 · KST',asof)
    const counts=add(parent,'dl',null,'stats')
    for (const [state,label] of Object.entries(states)) {
      const block=add(counts,'div')
      add(block,'dt',label)
      add(block,'dd',rows.filter(r=>r.state===state).length+'건')
    }
    if ($('agent').value!=='all' && rows.length) {
      let hits=0, samples=0
      for (const row of rows) {
        const hit=grade(row,row.opinions.find(matching))
        if (hit!==null) samples++
        if (hit) hits++
      }
      add(parent,'p',$('agent').value+' · '+(samples?'검토 구간 방향 일치 '+hits+' / '+samples+'건':
        '방향을 비교할 수 있는 평가 없음'),'outlook')
      add(parent,'p','평가가 있는 상승·하락 의견만 비교합니다. 같은 구간도 검토별로 따로 셉니다.','meta')
    }
  }
  function renderItem(row) {
    const item=add($('items'),'li')
    item.dataset.seq=row.seq
    item.dataset.state=row.state
    const heading=add(item,'div',null,'card-head')
    add(heading,'h3','검토 #'+row.seq)
    add(heading,'span',states[row.state],'state')
    add(item,'p',row.purposes?.map(p=>libraryPurposes[p]).join(' · ') || '목적 미지정','meta')
    const labels=add(item,'div',null,'labels')
    add(labels,'strong',libraryDecisions[row.decision])
    add(labels,'span',libraryRegimes[row.regime])
    add(labels,'span','SHIELD 거부권 '+(row.shield_veto?'발동':'미발동'),row.shield_veto?'warn':null)
    when(item,'종료',row.finished_ms)
    const score=row.assessment
    if (score) {
      const price=add(item,'p','평가 #'+score.audit_seq+' · BTC 6봉 ','change')
      const percent=score.change_pct.toLocaleString('ko-KR',{maximumSignificantDigits:5,signDisplay:'exceptZero'})
      add(price,'b',percent+'%')
      const range=add(item,'p','시가 ','meta')
      add(range,'span',number(row.opening),'amount')
      range.append(' → 종가 ')
      add(range,'span',number(row.closing)+' USDT','amount')
      when(item,'평가 기록',score.recorded_ms)
    } else add(item,'p',row.state==='due'?'평가 구간 종료 · 저장된 평가 없음':'평가 구간 마감 전','meta')
    const opinions=row.opinions.filter(matching)
    const details=add(item,'details')
    details.open=$('agent').value!=='all'
    add(details,'summary','담당자 의견 '+opinions.length+'명 · 관측 상태와 방향')
    add(details,'p','최종 검토 근거 #'+row.initial_seq+' · 종료 #'+row.finish_seq,'meta')
    when(details,'기준 봉 마감',row.close_ms)
    when(details,'검토 게시',row.created_ms)
    if (score) {
      when(details,'평가 시작',score.start_ms)
      when(details,'평가 종료',score.end_ms)
    }
    for (const opinion of opinions) {
      const line=add(details,'div',null,'opinion')
      line.dataset.agent=opinion.agent
      add(line,'b',opinion.agent)
      add(line,'span',findings[opinion.status],'basis').dataset.status=opinion.status
      const hit=grade(row,opinion)
      add(line,'span',opinion.status==='OBSERVED'?directions[opinion.direction]:'판단 보류')
      add(line,'span',hit===null?'비교 제외':hit?'방향 일치':'방향 불일치',hit?'match':null)
    }
  }
  function filterRows(asof,seq) {
    const purpose=$('purpose').value, veto=$('veto').value
    const state=$('state').value, regime=$('regime').value
    // Always cut by time FIRST. Nothing below should see the complete archive.
    return libraryAt(library,asof).filter(row=>
      (!seq || row.seq===seq) && (regime==='all' || row.regime===regime) &&
      (state==='all' || row.state===state) && (veto==='all' || (veto==='yes')===row.shield_veto) &&
      (purpose==='all' || (purpose==='unassigned'?!row.purposes?.length:row.purposes?.includes(purpose))) &&
      row.opinions.some(matching))
  }
  function render(index=0) {
    if (!library) return
    clearRows()
    const date=$('asof'), query=$('number').value.trim()
    // The datetime-local value is a civil Korean time even on a device abroad.
    const limit=library.archive.asof_ms
    const at=date.value?Date.parse(date.value+'+09:00'):limit
    if (!date.validity.valid || !Number.isSafeInteger(at) || at<=0 ||
        (query && (!/^[1-9][0-9]*$/.test(query) || !Number.isSafeInteger(Number(query))))) {
      $('count').textContent='한국 시간과 검토 번호를 확인하세요. 검토 번호는 1 이상의 정수입니다.'
      $('count').setAttribute('data-error','')
      return
    }
    try {
      const asof=Math.min(limit,at)
      const rows=filterRows(asof,Number(query))
      const pages=Math.ceil(rows.length/size)
      page=Math.max(0,Math.min(index,pages-1))
      renderSummary(rows,asof)
      const position=(page+1)+' / '+pages+'쪽'
      $('count').textContent='조건 일치 '+rows.length+'건 · '+(pages?position:'이 시점과 조건에 맞는 회의가 없습니다.')
      for (const row of rows.slice(page*size,(page+1)*size)) renderItem(row)
      $('pages').hidden=pages<2
      $('page').textContent=pages?position:''
      $('prev').disabled=!page
      $('next').disabled=page+1>=pages
    } catch {invalid()}
  }
  for (const field of filters) {
    const update=()=>render()
    field.addEventListener('input',update)
    field.addEventListener('change',update)
  }
  for (const [button,delta] of [['prev',-1],['next',1]])
    $(button).onclick=()=>{
      render(page+delta)
      $('count').focus({preventScroll:true})
      $('count').scrollIntoView({block:'start'})
    }
  $('reset').onclick=()=>{reset();render()}
  $('clear').onclick=()=>{clear('화면에서 자료를 지웠습니다.');$('file').focus()}
  // A delayed read, including a rejection, must never overwrite a later file.
  const empty='저장한 회의 결과 파일을 선택하세요.'
  $('file').onclick=()=>clear(empty)
  $('file').oncancel=()=>clear(empty)
  $('file').onchange=async event=>{
    const file=event.target.files[0]
    clear(file?'자료를 확인하고 있습니다.':empty)
    if (!file) return
    const current=ticket
    try {
      const doc=await readLibrary(file)
      if (current!==ticket) return
      library=doc
      $('status').textContent='파일을 열었습니다. 모든 시각은 한국 시간입니다.'
      $('result').hidden=false
      render()
    } catch (error) {if (current===ticket) invalid(error)}
  }
  window.addEventListener('pagehide',()=>clear(empty))
  window.addEventListener('pageshow',event=>{if (event.persisted) clear(empty)})
  clear(empty)
}
