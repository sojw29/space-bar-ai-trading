// Bundled after the library verifier. Nothing from the selected file leaves this page.
{
  const $=name=>document.getElementById(name.startsWith('paper-')?name:'reader-'+name)
  const states={scored:'평가 완료',due:'평가 확인 필요',pending:'마감 대기'}
  const findings={OBSERVED:'관측 완료',PARTIAL:'부분 확인',INSUFFICIENT:'자료 부족',ERROR:'분석 오류'}
  const submissionStates={COMPLETE:'분석 완료',ABSTAIN:'판단 유보',INSUFFICIENT:'자료 부족',ERROR:'분석 오류'}
  const directions={LONG:'상승',SHORT:'하락',WAIT:'관망'}
  const exclusions={DUPLICATE:'같은 평가 구간',OVERLAP:'평가 구간 중복',UNSCORED:'당시 평가 기록 없음',UNOBSERVED:'관측 미완료',WAIT:'관망'}
  const filters=['asof','number','purpose','regime','state','veto','agent','finding'].map($)
  const size=10
  const opened='파일을 열었습니다. 모든 시각은 한국 시간입니다.'
  let library=null, ticket=0, page=0
  let search=null, reference=null, memoryPage=0
  let seven=null, sevenPage=0
  let paper=null, paperPage=0

  function add(parent,tag,text,cls) {
    const node=document.createElement(tag)
    if (text!=null) node.textContent=text
    if (cls) node.className=cls
    parent.append(node)
    return node
  }
  for (const [key,options] of [['purpose',libraryPurposes],['regime',libraryRegimes],['state',states],['finding',findings]])
    for (const [value,label] of Object.entries(options)) add($(key),'option',label).value=value
  for (const agent of libraryRoles) {
    add($('agent'),'option',agent).value=agent
    add($('memory-agent'),'option',agent).value=agent
  }

  for (const name of analysts) add($('seven-agent'),'option',name).value=name

  function clearRows(prefix='') {
    $(prefix+'items').replaceChildren()
    $(prefix+'summary').replaceChildren()
    $(prefix+'count').textContent=$(prefix+'page').textContent=''
    $(prefix+'count').removeAttribute('data-error')
    $(prefix+'pages').hidden=true
    $(prefix+'prev').disabled=$(prefix+'next').disabled=true
  }
  function clearMemory() {
    search=reference=null
    memoryPage=0
    $('memory').hidden=true
    $('memory-agent').value='CHART'
    $('reference').value=''
    clearRows('memory-')
  }
  function reset() {
    for (const field of filters) field.value=field.tagName==='SELECT'?'all':''
    page=0
  }
  function clear(message) {
    ticket++
    library=null
    paper=null
    $('paper-file').value=''
    $('paper-status').textContent=''
    $('paper-status').removeAttribute('data-error')
    $('paper-result').hidden=true
    $('paper-filters').open=true
    resetPaper()
    clearRows('paper-')
    seven=null
    $('seven-file').value=''
    $('seven-status').textContent=''
    $('seven-status').removeAttribute('data-error')
    $('seven-result').hidden=true
    $('seven-filters').open=true
    resetSeven()
    clearRows('seven-')
    $('file').value=''
    $('result').hidden=true
    $('filters').open=true
    $('status').textContent=message
    $('status').removeAttribute('data-error')
    reset()
    clearRows()
    clearMemory()
  }
  function invalid(error,comparison=false) {
    const hint=error?.name==='NotReadableError'?'기기에 파일을 내려받은 뒤 다시 선택하세요.':
      !globalThis.crypto?.subtle?'개인 프리뷰의 HTTPS 열람기에서 다시 시도하세요.':
      comparison?'결과 파일을 다시 연 뒤 원래 분석 기준 JSON 파일을 선택하세요.':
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
        const hit=libraryGrade(row,row.opinions.find(matching))
        if (hit!==null) samples++
        if (hit) hits++
      }
      add(parent,'p',$('agent').value+' · '+(samples?'검토 구간 방향 일치 '+hits+' / '+samples+'건':
        '방향을 비교할 수 있는 평가 없음'),'outlook')
      add(parent,'p','평가가 있는 상승·하락 의견만 비교합니다. 같은 구간도 검토별로 따로 셉니다.','meta')
    }
  }
  function renderOpinion(parent,opinion,hit) {
    const line=add(parent,'div',null,'opinion')
    line.dataset.agent=opinion.agent
    add(line,'b',opinion.agent)
    add(line,'span',findings[opinion.status],'basis').dataset.status=opinion.status
    add(line,'span',opinion.status==='OBSERVED'?directions[opinion.direction]:'판단 보류')
    add(line,'span',hit===null?'비교 제외':hit?'방향 일치':'방향 불일치',hit?'match':null)
  }
  function renderItem(row,comparison=false) {
    const item=add($(comparison?'memory-items':'items'),'li')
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
    if (comparison) when(item,'기준 봉 마감',row.close_ms)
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
    if (comparison) {
      item.dataset.reason=row.reason
      item.tabIndex=-1
      renderOpinion(item,row.opinion,row.grade)
      if (row.grade===null) add(item,'p','비교 제외 · '+exclusions[row.reason],'meta')
      return
    }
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
    for (const opinion of opinions) renderOpinion(details,opinion,libraryGrade(row,opinion))
    const before=add(item,'button','이 시점의 이전 회의','reader-before')
    before.type='button'
    before.setAttribute('aria-label','이 시점의 이전 회의 · 검토 #'+row.seq+' 기준')
    before.onclick=()=>{
      if (!before.isConnected || !library || search) return
      beginComparison(row.seq)
      compare({cutoff_ms:row.close_ms,regime:row.regime})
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
    if (!library || search) return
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
      renderSummary(rows,asof)
      page=renderPage(rows,index,false)
    } catch {invalid()}
  }
  function renderPage(rows,index,comparison,submissions=false) {
    const prefix=submissions?'seven-':comparison?'memory-':''
    const emptyText=submissions?'이 시점과 조건에 맞는 제출이 없습니다.':
      comparison?'같은 국면의 이전 회의가 없습니다.':'이 시점과 조건에 맞는 회의가 없습니다.'
    return renderList(rows,index,prefix,emptyText,submissions?renderSubmission:row=>renderItem(row,comparison))
  }
  function renderList(rows,index,prefix,emptyText,renderRow) {
    const pages=Math.ceil(rows.length/size)
    const current=Math.max(0,Math.min(index,pages-1))
    const position=(current+1)+' / '+pages+'쪽'
    $(prefix+'count').textContent=(prefix==='memory-'?'비교 근거 ':'조건 일치 ')+rows.length+'건 · '+(pages?position:emptyText)
    for (const row of rows.slice(current*size,(current+1)*size)) renderRow(row)
    $(prefix+'pages').hidden=pages<2
    $(prefix+'page').textContent=pages?position:''
    $(prefix+'prev').disabled=!current
    $(prefix+'next').disabled=current+1>=pages
    return current
  }
  function resetSeven() {
    $('seven-asof').value=$('seven-number').value=''
    $('seven-agent').value='all'
    sevenPage=0
  }
  function renderSubmission(row) {
    const item=add($('seven-items'),'li')
    item.dataset.seq=row.seq
    const head=add(item,'div',null,'card-head')
    add(head,'h3','제출 #'+row.seq)
    add(head,'span','평가 #'+row.audit_seq,'state')
    if (row.reason) {
      item.dataset.reason=row.reason
      item.tabIndex=-1
      add(item,'p',row.reason==='INCLUDED'?'방향 비교 포함':'비교 제외 · '+exclusions[row.reason],'meta')
    }
    when(item,'평가 기록',row.recorded_ms)
    const price=add(item,'p','BTC 6봉 ','change')
    const change=100*((row.close-row.open)/row.open)
    add(price,'b',change.toLocaleString('ko-KR',{maximumSignificantDigits:6,signDisplay:'exceptZero'})+'%')
    const range=add(item,'p','시가 ','meta')
    add(range,'span',row.open.toLocaleString('ko-KR',{maximumSignificantDigits:17}),'amount')
    range.append(' → 종가 ')
    add(range,'span',row.close.toLocaleString('ko-KR',{maximumSignificantDigits:17})+' USDT','amount')
    const times=add(item,'details')
    add(times,'summary','제출 시각과 평가 구간 · KST')
    when(times,'신호 봉 마감',row.close_ms)
    when(times,'제출 게시',row.published_ms)
    when(times,'평가 시작',row.start_ms)
    when(times,'평가 종료',row.end_ms)
    for (const vote of row.rows) {
      const complete=vote.status==='COMPLETE'
      const hit=row.reason?row.grade:!complete || vote.direction==='WAIT'?null:
        vote.direction==='LONG'?row.close>row.open:row.close<row.open
      const line=add(item,'div',null,'opinion reader-seven-vote')
      line.dataset.agent=vote.agent
      line.dataset.hit=hit===null?'excluded':hit?'hit':'miss'
      add(line,'b',vote.agent)
      add(line,'span',submissionStates[vote.status],'basis').dataset.status=vote.status
      add(line,'span',complete?directions[vote.direction]:'판단 보류')
      add(line,'span',hit===null?'방향 평가 제외':hit?'방향 일치':'방향 불일치',hit?'match':null)
    }
  }
  function renderSeven(index=0) {
    if (!seven) return
    clearRows('seven-')
    const date=$('seven-asof'), query=$('seven-number').value.trim()
    const cutoff=date.value?Date.parse(date.value+'+09:00'):null
    if (!date.validity.valid || (cutoff!==null && (!Number.isSafeInteger(cutoff) || cutoff<=0)) ||
        (query && (!/^[1-9][0-9]*$/.test(query) || !Number.isSafeInteger(Number(query))))) {
      $('seven-count').textContent='한국 시간과 제출 번호를 확인하세요. 제출 번호는 1 이상의 정수입니다.'
      $('seven-count').setAttribute('data-error','')
      return
    }
    // This is the strict pre-analysis boundary, unlike the inclusive 15-role timeline.
    const parent=$('seven-summary'), agent=$('seven-agent').value
    when(parent,cutoff===null?'보관 시각 · KST':'이 시각 직전 · KST',cutoff??seven.asof_ms)
    if (agent==='all') {
      const rows=seven.items.filter(row=>(cutoff===null || row.recorded_ms<cutoff) && (!query || row.seq===Number(query)))
      sevenPage=renderPage(rows,index,false,true)
      return
    }
    const data=submissionPatterns(seven,agent,cutoff,query?Number(query):null)
    add(parent,'p',agent+' · 전체 국면 · 비교 '+(data.hits+data.misses)+'건','outlook')
    add(parent,'p','관망·보류 '+data.neutral+'건 · 같은 구간 '+data.duplicates+'건 · 일부 겹침 '+data.overlaps+'건','meta')
    renderDirections(parent,data,true)
    sevenPage=renderPage(data.rows,index,false,true)
  }
  const sevenFile=$('seven-file'), sevenStatus=$('seven-status')
  const clearSeven=()=>clear('')
  sevenFile.onclick=sevenFile.oncancel=clearSeven
  sevenFile.onchange=async event=>{
    const file=event.target.files[0]
    clearSeven()
    if (!file) return
    const current=ticket
    sevenStatus.textContent='7인 제출 평가를 확인하고 있습니다.'
    try {
      const doc=await readSubmissionLibrary(file)
      if (current!==ticket) return
      seven=doc
      sevenStatus.textContent=opened+' 파일의 진본 여부는 확인할 수 없습니다.'
      $('seven-result').hidden=false
      renderSeven()
    } catch {
      if (current!==ticket) return
      clearSeven()
      sevenStatus.textContent='파일을 열 수 없습니다. 기기에 내려받은 원래 7인 제출 평가 JSON을 선택하세요.'
      sevenStatus.setAttribute('data-error','')
    }
  }
  $('seven-clear').onclick=()=>{
    clearSeven()
    sevenStatus.textContent='화면에서 자료를 지웠습니다.'
    sevenFile.focus()
  }
  $('seven-agent').onchange=()=>renderSeven()
  $('seven-reset').onclick=()=>{resetSeven(); renderSeven()}
  for (const field of [$('seven-asof'),$('seven-number')]) {
    field.oninput=field.onchange=()=>renderSeven()
  }
  // The paper collection is a single, validated snapshot. A submission number
  // is meaningful only inside that file, never as a key into another archive.
  const paperStates={NO_ORDER:'주문 없음',PENDING:'체결 대기',UNFILLED:'미체결 종료',
    HELD:'보유 중',EXITING:'청산 진행',CLOSED:'청산 완료'}
  const grades={PENDING:'마감 대기',READY:'마감 후 미평가',ARCHIVE:'과거 자료',
    LATE:'발표 지연',UNPINNED:'기준 미확정'}
  const reasons={USER_EXIT:'전량 매도 요청',STOP:'손실 제한',TAKE:'목표 수익 도달',
    TIME_LIMIT:'보유 기간 도달',DAILY_STOP:'일일 손실 정지',DRAWDOWN_HALT:'낙폭 정지',
    VOLATILITY_VETO:'변동성 한도 초과',OPPOSING_CONSENSUS:'반대 방향 합의',
    ADMIN_STOP:'관리자 긴급 정지',USER_CANCEL:'사용자 취소',SHIELD_VETO:'SHIELD 거부',
    POLICY_CHANGED:'위험 정책 변경',INVALID_BARS:'시세 검증 실패',INVALID_POLICY:'위험 정책 불일치',
    CALCULATION_FAILED:'계산 오류',EXPOSURE_REJECTED:'진입 비용 한도 초과',TTL:'체결 기한 만료'}
  const btc=n=>number(n)+' BTC', usdt=n=>number(n)+' USDT'
  const paperFile=$('paper-file'), paperStatus=$('paper-status')
  const paperFilter=$('paper-filter'), paperNumber=$('paper-number')
  for (const [state,label] of Object.entries(paperStates)) add(paperFilter,'option',label).value=state
  for (const [value,label] of [['shield','주문 없음 · SHIELD 기록'],
      ['due','마감 후 미평가'],['pending_grade','평가 기간 진행 중'],['excluded_grade','가격 평가 제외'],
      ['hit_loss','적중 후 순손실'],['miss_profit','오판 후 순이익'],['waiting','정산 후 방향 평가 대기']])
    add(paperFilter,'option',label).value=value
  function resetPaper() {
    paperPage=0
    paperFilter.value='all'
    paperNumber.value=''
  }
  function entry(parent,label,value,cls='') {
    const line=add(parent,'p',null,'paper-entry')
    add(line,'span',label)
    add(line,'b',value,cls)
  }
  function paperDirection(parent,signal,duplicate) {
    const box=add(parent,'div',null,'paper-direction')
    box.dataset.grade=signal.status
    const scored=signal.status==='SCORED'
    const excluded=signal.decision==='WAIT'
    if (scored) {
      const hit=signal.decision==='LONG'?signal.close>signal.open:signal.close<signal.open
      const grade=excluded?'방향 평가 제외':hit?'방향 적중':'방향 오판'
      entry(box,'BTC 30분 · 평가 #'+signal.audit_seq,grade)
      const pct=signal.change_pct.toLocaleString('ko-KR',{maximumSignificantDigits:7,signDisplay:'exceptZero'})
      entry(box,'가격 변화',pct+'%')
      if (duplicate) add(box,'p','제출 #'+duplicate+'와 같은 구간으로 적중률 집계에서 제외됩니다.','meta')
    } else entry(box,'BTC 30분',grades[signal.status])
    const details=add(box,'details')
    add(details,'summary',scored?'평가 시세와 시각':'제출과 평가 시각')
    when(details,'신호 봉 마감',signal.close_ms)
    when(details,'제출 게시',signal.published_ms)
    if (signal.start_ms!=null && signal.end_ms!=null) {
      when(details,'평가 시작',signal.start_ms)
      when(details,'평가 종료',signal.end_ms)
    }
    if (scored) {
      entry(details,'시가',usdt(signal.open))
      entry(details,'종가',usdt(signal.close))
      when(details,'평가 기록',signal.recorded_ms)
    }
  }
  function paperSettlement(parent,t) {
    const box=add(parent,'div',null,'paper-settlement')
    entry(box,'정산 #'+t.sync_seq+' · 순손익',usdt(t.net),t.net<0?'warn':t.net>0?'match':'')
    entry(box,'매도 사유',reasons[t.reason])
    const details=add(box,'details')
    add(details,'summary','손익과 비용 · 보유 기간')
    entry(details,'비용 전 손익',usdt(t.gross))
    entry(details,'수수료',usdt(t.fees))
    entry(details,'스프레드',usdt(t.spread))
    entry(details,'슬리피지',usdt(t.slippage))
    when(details,'첫 매수 체결',t.opened_ms)
    when(details,'전량 매도 체결',t.closed_ms)
    when(details,'정산 기록',t.created_ms)
  }
  function paperOrder(parent,order) {
    const details=add(parent,'details',null,'paper-order')
    const name=paperSides[order.side]+' #'+order.seq
    add(details,'summary',name+' · '+paperStatuses[order.status])
    when(details,'주문 요청',order.created_ms)
    entry(details,order.limit===null?'시장가':'지정가 '+usdt(order.limit),btc(order.quantity))
    entry(details,'미체결 잔량',btc(order.remaining))
    if (order.exit_reason) entry(details,'매도 사유',reasons[order.exit_reason])
    for (const h of order.history) {
      const fill=add(details,'div',null,'paper-fill')
      when(fill,paperStatuses[h.status],h.at_ms)
      if (h.quantity) {
        entry(fill,'체결량',btc(h.quantity))
        entry(fill,'체결가',usdt(h.price))
        entry(fill,'체결 수수료',usdt(h.fee))
      } else entry(fill,'처리 사유',reasons[h.reason])
    }
  }
  function renderPaperRow(row) {
    const card=add($('paper-items'),'li')
    Object.assign(card.dataset,{seq:row.seq,state:row.state})
    const head=add(card,'div',null,'card-head')
    add(head,'h3','제출 #'+row.seq)
    add(head,'span',paperStates[row.state],'state')
    const signal=row.signal
    add(card,'p',signal.source+' · COMMANDER '+directions[signal.decision],'meta')
    when(card,'제출',signal.published_ms)
    const cross=savedCrossOutcome(row)
    if (cross) {
      card.dataset.cross=cross
      add(card,'p',crossLabel(cross),'meta')
    }
    if (row.settlement) paperSettlement(card,row.settlement)
    else if (row.orders.length) {
      const box=add(card,'div',null,'paper-position')
      entry(box,'보유량',btc(row.held))
      entry(box,'체결 수수료 합계',usdt(row.fees))
    }
    if (row.state==='NO_ORDER' && signal.source==='BYBIT' && signal.decision==='LONG') {
      entry(card,'제출 당시 사전 심사',screeningText(row))
      if (row.screening?.block?.reason==='SHIELD_VETO')
        add(card,'p','이 파일에는 거부 기록을 대조할 15인 회의 원본이 없습니다.','meta')
      add(card,'p','현재 진입 가능 여부와 주문하지 않은 이유는 이 기록으로 판단할 수 없습니다.','meta')
    }
    paperDirection(card,signal,row.duplicate)
    if (row.orders.length) {
      entry(card,'매수 체결',btc(row.bought))
      entry(card,'매도 체결',btc(row.sold))
      for (const order of row.orders) paperOrder(card,order)
    }
  }
  function renderPaper(index=0) {
    if (!paper) return
    clearRows('paper-')
    const query=paperNumber.value.trim(), state=paperFilter.value
    if (query && (!/^[1-9][0-9]*$/.test(query) || !Number.isSafeInteger(Number(query)))) {
      $('paper-count').textContent='제출 번호는 1 이상의 정수입니다.'
      $('paper-count').setAttribute('data-error','')
      return
    }
    const byExit=Object.hasOwn(crossFilters,state)?crossFilters[state]:null
    const byGrade=Object.hasOwn(gradeFilters,state)?gradeFilters[state]:null
    const rows=paper.items.filter(r=>(!query || Number(query)===r.seq) &&
      (state==='shield'?shieldRecord(r):byGrade?byGrade(r):byExit?byExit(savedCrossOutcome(r)):state==='all' || state===r.state))
    const summary=$('paper-summary')
    when(summary,'보관 시각 · KST',paper.asof_ms)
    add(summary,'p','저장 당시 전체 제출 '+paper.items.length+'건 · 이 파일 한 개만 조회합니다.','meta')
    for (const line of gradeLines(rows)) amountLine(add(summary,'p',null,'meta'),line)
    for (const line of shieldLines(rows)) add(summary,'p',line,'meta')
    const closed=rows.filter(r=>r.settlement)
    if (closed.length) {
      const sum=key=>closed.reduce((total,r)=>total+r.settlement[key],0)
      const net=sum('net'), cost=sum('fees')+sum('slippage')+sum('spread')
      entry(summary,'검색 결과 중 청산 '+closed.length+'건 · 순손익',usdt(net),net<0?'warn':net>0?'match':'')
      entry(summary,'청산 거래 총비용',usdt(cost))
      const comparison=add(summary,'div')
      comparison.dataset.crossSummary=''
      add(comparison,'b','검색 결과 기준 · 6봉 방향은 저장 가격으로 재계산')
      for (const line of crossLines(closed,savedCrossOutcome)) add(comparison,'p',line,'meta')
      renderPaperPeriods(summary,closed)
      add(summary,'p','여러 쪽에 걸친 검색 결과를 합산합니다. 보유 중인 수량과 미체결 주문은 제외합니다.','meta')
    }
    paperPage=renderList(rows,index,'paper-','조건에 맞는 제출이 없습니다.',renderPaperRow)
  }
  paperFile.onclick=paperFile.oncancel=()=>clear('')
  paperFile.onchange=async event=>{
    const file=event.target.files[0]
    clear('')
    if (!file) return
    const current=ticket
    paperStatus.textContent='모의 기록을 확인하고 있습니다.'
    try {
      const doc=await readPaperLibrary(file)
      if (current!==ticket) return
      paper=doc
      paperStatus.textContent=opened+' 파일의 진본 여부는 확인할 수 없습니다.'
      $('paper-result').hidden=false
      renderPaper()
    } catch {
      if (current!==ticket) return
      clear('')
      paperStatus.textContent='파일을 열 수 없습니다. ‘7인 제출 결과 비교’에서 저장한 원래 모의 기록 JSON을 선택하세요.'
      paperStatus.setAttribute('data-error','')
    }
  }
  $('paper-clear').onclick=()=>{
    clear('')
    paperStatus.textContent='화면에서 자료를 지웠습니다.'
    paperFile.focus()
  }
  paperNumber.oninput=paperNumber.onchange=paperFilter.onchange=()=>renderPaper()
  $('paper-reset').onclick=()=>{resetPaper();renderPaper()}
  // Search may contain later dates, prices and record numbers. Remove it
  // from the DOM before reading a reference, including while a read is pending.
  function beginComparison(seq) {
    ticket++
    search={seq,page,values:filters.map(field=>field.value)}
    $('result').hidden=true
    reset()
    clearRows()
  }
  function compare({cutoff_ms,regime}) {
    reference={cutoff_ms,regime}
    $('status').textContent='결과 파일 한 개를 기기에서 비교합니다. 모든 시각은 한국 시간입니다.'
    $('memory').hidden=false
    renderMemory()
    if (reference) {
      $('memory-title').focus({preventScroll:true})
      $('memory').scrollIntoView({block:'start'})
    }
  }
  function renderDirections(parent,data,submissions) {
    const items=$(submissions?'seven-items':'memory-items'), label=submissions?'제출 #':'검토 #'
    const stats=add(parent,'dl',null,'stats')
    for (const [label,count] of [['방향 일치',data.hits],['방향 불일치',data.misses],
                                 ['비교 제외',data.rows.length-data.hits-data.misses]]) {
      const block=add(stats,'div')
      add(block,'dt',label+' ')
      add(block,'dd',count+'건')
    }
    for (const [direction,ids] of Object.entries(data.repeated)) {
      if (ids.length<2) continue
      const pattern=add(parent,'p',directions[direction]+' 예상 반복 불일치 '+ids.length+'건','pattern')
      for (const id of ids) {
        const jump=add(pattern,'button',label+id)
        jump.dataset.seq=id
        jump.type='button'
        jump.setAttribute('aria-label',label+id+'의 불일치 근거 보기')
        jump.onclick=()=>{
          if (!jump.isConnected || !(submissions?seven:reference)) return
          const position=data.rows.findIndex(row=>row.seq===id)
          items.replaceChildren()
          const pageIndex=renderPage(data.rows,Math.floor(position/size),!submissions,submissions)
          if (submissions) sevenPage=pageIndex
          else memoryPage=pageIndex
          const card=items.querySelector('[data-seq="'+id+'"]')
          card.focus({preventScroll:true})
          card.scrollIntoView({block:'start'})
        }
      }
    }
  }
  function renderMemory(index=0) {
    if (!reference || !library) return
    clearRows('memory-')
    try {
      const data=memoryBefore(library,reference,$('memory-agent').value)
      const parent=$('memory-summary')
      add(parent,'p',libraryRegimes[data.regime]+' · '+data.agent,'outlook')
      when(parent,'분석 기준 · KST',data.cutoff_ms)
      when(parent,'조회 기준 · KST',data.asof_ms)
      add(parent,'p','동일 국면 종료 '+data.rows.length+'건 · SHIELD 거부권 발동 '+data.vetoes+'건','meta')
      renderDirections(parent,data,false)
      memoryPage=renderPage(data.rows,index,true)
    } catch (error) {invalid(error,true)}
  }
  $('memory-agent').onchange=()=>renderMemory()
  $('reference').onchange=async event=>{
    const file=event.target.files[0]
    event.target.value=''
    if (!file || !library || search) return
    beginComparison(null)
    const current=ticket
    $('status').textContent='분석 기준 파일을 확인하고 있습니다.'
    try {
      const key=await readMemoryReference(file)
      if (current===ticket) compare(key)
    } catch (error) {if (current===ticket) invalid(error,true)}
  }
  $('back').onclick=()=>{
    if (!search || !library) return
    ticket++
    const saved=search
    clearMemory()
    filters.forEach((field,i)=>{field.value=saved.values[i]})
    $('status').textContent=opened
    $('result').hidden=false
    render(saved.page)
    const target=$('items').querySelector('[data-seq="'+saved.seq+'"] .reader-before') || $('reference')
    target.focus()
  }
  for (const field of filters) {
    const update=()=>render()
    field.addEventListener('input',update)
    field.addEventListener('change',update)
  }
  for (const [button,delta] of [['prev',-1],['next',1]]) {
    for (const prefix of ['','memory-','seven-','paper-']) $(prefix+button).onclick=()=>{
      if (prefix==='paper-') renderPaper(paperPage+delta)
      else if (prefix==='seven-') renderSeven(sevenPage+delta)
      else if (prefix) renderMemory(memoryPage+delta)
      else render(page+delta)
      $(prefix+'count').focus({preventScroll:true})
      $(prefix+'count').scrollIntoView({block:'start'})
    }
  }
  $('reset').onclick=()=>{reset();render()}
  $('memory-clear').onclick=$('clear').onclick=()=>{clear('화면에서 자료를 지웠습니다.');$('file').focus()}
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
      $('status').textContent=opened
      $('result').hidden=false
      render()
    } catch (error) {if (current===ticket) invalid(error)}
  }
  window.addEventListener('pagehide',()=>clear(empty))
  window.addEventListener('pageshow',event=>{if (event.persisted) clear(empty)})
  clear(empty)
}
