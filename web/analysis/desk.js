// Public rule evidence is always available independently of the optional
// models and the private journal. Only a signed-in session can write minutes.
const $=id=>document.getElementById(id)
const names=['ATLAS','ORBIT','ECHO','PULSE','QUANT','APEX','COMMANDER']
const labels={COMPLETE:'분석 완료',ABSTAIN:'판단 유보',INSUFFICIENT:'데이터 부족',ERROR:'분석 오류'}
const actions={CONVENE:'회의 소집',RUN:'분석 실행',ASK:'질문',SUBMIT:'최종 의견 제출',RESEARCH:'15명 독립 분석',
  REVIEW:'의견 검토',REVISE:'새 봉 재분석',CONSULT:'담당자 답변',PAUSE:'회의 일시정지',RESUME:'회의 재개',FINISH:'회의 종료',
  RISK_SET:'위험 한도 변경',RISK_STOP:'SHIELD 긴급 정지',RISK_RESUME:'SHIELD 검증 후 재개'}
const riskActions=['risk_set','risk_stop','risk_resume']
const tripReasons={DAILY_STOP:'일일 손실 정지',DRAWDOWN_HALT:'낙폭 정지'}
const riskCaps={daily_bps:200,drawdown_bps:500,volatility_bps:200,exposure_bps:2000,participation_bps:100}
const riskLabels={daily_bps:'일일 손실',drawdown_bps:'최대 낙폭',volatility_bps:'변동성',
  exposure_bps:'비용 포함 자산 노출',participation_bps:'거래량 참여'}
const percent=bps=>(bps/100).toFixed(2)
const storedActions=['consult','pause','resume','finish']
const maxRounds=4, maxQuestions=12
const reasons={
  RISK_INVALID:'위험 한도가 유효하지 않습니다. 각 항목의 허용 범위를 확인하세요.',
  RISK_UNCHANGED:'이미 적용한 위험 설정입니다. 변경 이력을 확인하세요.',
  RISK_RESUME_BLOCKED:'SHIELD가 재개를 거부했습니다. 정지 상태와 최근 확정봉, 원장, 한도를 다시 확인하세요.',
  RISK_RESEARCH_STALE:'위험 정책이 변경되었습니다. 새 회의에서 다시 분석하세요.',
  RISK_REPORT_STALE:'시장 자료가 위험 정책 적용보다 앞섭니다. 최신 자료를 다시 확인하세요.',
  RESEARCH_LEDGER_CHANGED:'최초 분석 이후 모의 원장 또는 위험 상태가 달라졌습니다. 자료를 확인하고 새 회의를 여세요.',
  TEAM_CAPACITY:'개인 기록 저장 한도에 도달했습니다. 이미 저장된 회의록은 다시 열어 내보낼 수 있습니다.',
  RESEARCH_REQUIRED:'같은 기준 봉의 독립 분석을 먼저 실행하세요.',
  RESEARCH_PAUSED:'일시정지한 회의입니다. 기록을 확인하고 회의를 재개하세요.',
  RESEARCH_FINISHED:'이미 종료한 회의입니다. 최신 기록을 확인하세요.',
  RESEARCH_LIMIT:'한 회의에서 4차 검토와 질문 12건까지 가능합니다.',
  RESEARCH_UNCHANGED:'회의 상태와 새 확정봉을 확인한 뒤 다시 요청하세요.',
  RESEARCH_REPLAY_MISMATCH:'저장된 의견을 재현할 수 없습니다. 기준 자료를 확인하고 다시 분석하세요.',
  RESEARCH_BUSY:'다른 분석을 처리 중입니다. 잠시 후 기록을 다시 확인하세요.',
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
const researchers=['ATLAS','NOVA','CHART','WHALE','PULSE','QUANT','FLOW','HUNTER','STRATEGY',
  'SHIELD','DEVIL','EXECUTOR','AUDITOR','MEMORY','SECRETARY']
const findings={OBSERVED:'관측 완료',PARTIAL:'부분 확인',INSUFFICIENT:'자료 부족',ERROR:'분석 오류'}
const conclusions={HALTED:'거래 중지',RISK_LIMIT:'위험 한도 초과',INSUFFICIENT:'자료 부족',
  WAIT:'관망',MORE_ANALYSIS:'추가 분석 필요'}
const issues={
  TIMEOUT:'분석 시간 초과',ANALYSIS_FAILED:'계산 실패',WORKER_START:'분석 시작 실패',
  STALE_MARKET:'최근 봉과 불일치',MISSING_BARS:'확정봉 누락',INVALID_BARS:'봉 검증 실패',
  MISSING_LEDGER:'모의 원장 누락',INVALID_LEDGER:'모의 원장 불일치',MISSING_RISK:'위험 한도 누락',
  INVALID_RISK:'한도 검증 실패',INVALID_POLICY:'위험 정책 불일치',ADMIN_STOP:'관리자 긴급 정지',
  DAILY_STOP:'일일 손실 정지',DRAWDOWN_HALT:'최대 낙폭 정지',
  POSITION_OPEN:'이미 보유 중',VOLATILITY_VETO:'변동성 한도 초과',CAPACITY_REJECTED:'거래량 한도 초과',
  EXPOSURE_REJECTED:'진입 비용 한도 초과',CALCULATION_FAILED:'계산 오류',CLOSED_TRADES:'완료 거래',
  FORECAST_ATLAS:'ATLAS 예측 성과',FORECAST_ECHO:'ECHO 예측 성과',FORECAST_ORBIT:'ORBIT 예측 성과',
  ENTRY:'진입',EXIT:'청산'
}
const measures={
  close:'종가',sma20:'20봉 이동평균',sma50:'50봉 이동평균',low20:'직전 20봉 저점',high20:'직전 20봉 고점',
  rsi14:'RSI 14',atr14:'ATR 14',adx14:'ADX 14',macd:'MACD',macd_signal9:'MACD 신호선',
  band_lower:'밴드 하단',band_upper:'밴드 상단',momentum5_pct:'5봉 모멘텀 (%)',hlc3_vwap20_proxy:'20봉 VWAP 근삿값',
  samples:'수익률 표본',mean_pct:'평균 (%)',sample_sd_pct:'표준편차 (%)',max_drawdown_pct:'최대 낙폭 (%)',
  matched_cases:'유사 구간',matched_mean_pct:'유사 구간 평균 (%)',matched_worst_pct:'유사 구간 최저 (%)',
  horizon_bars:'평가 봉 수',skipped_bars:'건너뛴 봉 수',breakout_cases:'돌파 표본',recovery_cases:'복귀 표본',
  breakout_mean_pct:'돌파 평균 (%)',recovery_mean_pct:'복귀 평균 (%)',volume:'거래량',prior_mean20:'직전 20봉 평균',
  volume_ratio:'거래량 배수',body_pct:'시가 대비 변화 (%)',observed_symbols:'관측 종목 수',candidate:'검토 후보',
  change5_pct:'최근 5봉 변화 (%)',previous5_pct:'앞선 5봉 변화 (%)',prior_high:'이전 고점',prior_low:'이전 저점',
  guards:'위험 정지',agenda:'안건',tested_breaks:'검토한 이탈',failed_breaks:'이탈 유지 실패',
  reasons:'차단 사유',equity:'모의 평가액 (USDT)',cash:'모의 현금 (USDT)',held:'보유량 (BTC)',
  exposure_pct:'노출 비율 (%)',entry_cost_cap:'진입 총액 한도 (USDT)',all_in_cost:'비용 포함 진입 총액 (USDT)',
  basis:'검토 대상',quantity:'수량 (BTC)',
  capacity:'거래량 한도 (BTC)',daily_margin:'일일 손실 여유',drawdown_margin:'낙폭 한도 여유',
  daily_floor:'일일 손실선 (USDT)',drawdown_floor:'최대 낙폭선 (USDT)',entry_capacity:'신규 진입 한도 (BTC)',
  volatility_pct:'변동성 (%)',fee:'수수료',slippage:'슬리피지',spread:'스프레드',cost:'예상 비용',
  veto:'거부권 발동',entry_blocked:'신규 진입 차단',closed_trades:'완료 거래',net_pnl:'실현 손익 (USDT)',
  net_wins:'순이익 거래',net_win_rate:'순이익 비율',forecast_scores:'예측 평가',scored:'표본 수',
  brier:'브라이어 점수',frequency_brier:'빈도 기준',difference:'점수 차이',fees_paid:'누적 수수료',
  costs_paid:'누적 비용',rejected:'체결 거절',fills:'모의 체결',records:'기록 수',closes:'마감 봉 수',
  submissions:'최종 제출',reference_seq:'참조 순번',source_count:'매체 수',article_count:'기사 수',
  cluster_count:'제목 묶음',potentially_repeated_articles:'중복 후보',btc_mentions:'BTC 언급',
  etf_mentions:'ETF 언급',security_mentions:'보안 언급',regulation_mentions:'규제 언급',
  macro_clusters:'거시 기사 묶음',monetary_policy:'통화정책',inflation:'물가',
  policy_version:'위험 정책 버전',policy_effective_ms:'정책 적용 시각',policy_halted:'긴급 정지',limits:'위험 한도',
  ...riskLabels
}
for (const [key,label] of [['15m','15분'],['1h','1시간'],['4h','4시간']]) {
  measures['change_'+key+'_pct']=label+' 변화 (%)'
  measures['close_'+key+'_ms']=label+' 마감'
}

function validRisk(risk,version) {
  const valid=entry=>Number.isSafeInteger(entry.version) && entry.version>=0 && entry.version<=version &&
    typeof entry.halted==='boolean' && (entry.version===0?entry.effective_ms===null:
      Number.isSafeInteger(entry.effective_ms) && entry.effective_ms>0) &&
    Object.entries(riskCaps).every(([k,max])=>Number.isSafeInteger(entry.limits[k]) &&
      entry.limits[k]>=1 && entry.limits[k]<=max)
  return risk && valid(risk) && Array.isArray(risk.history) && risk.history.length<=20 &&
    risk.history.every(entry=>valid(entry) && (riskActions.includes(entry.action) ||
      (entry.action==='risk_trip' && entry.halted && Object.hasOwn(tripReasons,entry.reason))))
}

function validStudy(team) {
  if (!Number.isSafeInteger(team.seq) || team.seq<1 || !Array.isArray(team.opinions) ||
      !Number.isSafeInteger(team.policy_version) || team.policy_version<0 ||
      team.opinions.length!==researchers.length || !['BYBIT','CSV'].includes(team.source) ||
      !Number.isSafeInteger(team.close_ms) || !Number.isSafeInteger(team.round) ||
      team.round<1 || team.round>maxRounds || typeof team.finished!=='boolean' ||
      typeof team.paused!=='boolean' || (team.paused && team.finished) ||
      !Array.isArray(team.questions) || team.questions.length>maxQuestions ||
      !Array.isArray(team.revisions) || (team.round===1 ? team.previous_seq!==null :
        !Number.isSafeInteger(team.previous_seq) || team.previous_seq<1 || team.previous_seq>=team.seq)) return false
  const current=r=>team.opinions.find(o=>o.agent===r.agent)?.opinion_id
  if (!team.questions.every(q=>researchers.includes(q.agent) && typeof q.question==='string' &&
      typeof q.answer==='string' && typeof q.reference==='string' && Number.isSafeInteger(q.created_ms)) ||
      !team.revisions.every(r=>researchers.includes(r.agent) && current(r)===r.current &&
        typeof r.previous==='string' && r.previous!==r.current && Array.isArray(r.reasons))) return false
  const agents=new Set(team.opinions.map(r=>r?.agent))
  return researchers.every(name=>agents.has(name)) && team.opinions.every(r=>
    r.source===team.source && r.close_ms===team.close_ms && r.frame_id===team.opinions[0].frame_id &&
    r.symbol==='BTCUSDT' && typeof r.opinion_id==='string' && Number.isSafeInteger(r.asof_ms) &&
    Object.hasOwn(findings,r.status) && r.metrics && Array.isArray(r.missing) &&
    ['evidence','counter','scenarios','invalid_if'].every(key=>Array.isArray(r[key]))) &&
    (team.review===null || (team.review && Object.hasOwn(conclusions,team.review.decision) &&
      team.review.frame_id===team.opinions[0].frame_id && team.review.paper_only===true &&
      team.review.orders_enabled===false && team.review.used_for_book===false &&
      Array.isArray(team.review.invalid_if) && Array.isArray(team.review.exchanges)))
}

// Export only the documented research fields. The journal also contains
// account and session metadata which must never enter a downloaded file.
function minutes(team) {
  const pick=(item,keys)=>Object.fromEntries(keys.filter(k=>Object.hasOwn(item,k)).map(k=>[k,item[k]]))
  const {review,opinions}=team
  return {
    paper_only:true,orders_enabled:false,used_for_book:false,
    ...pick(team,['seq','previous_seq','source','close_ms','asof','round','paused','finished','policy_version','trip_version']),
    opinions:opinions.map(o=>({
      ...pick(o,['agent','agent_id','title','task','opinion_id','frame_id','asof_ms','symbol','source','close_ms',
        'market_status','family','status','verifiable','direction','summary','evidence','counter','scenarios',
        'invalid_if','uncertainty','missing']),
      metrics:pick(o.metrics,Object.keys(measures))
    })),
    questions:team.questions.map(q=>pick(q,['agent','question','answer','reference','created_ms'])),
    revisions:team.revisions.map(r=>pick(r,['agent','previous','current','old','new','reasons'])),
    review:review && {
      ...pick(review,['frame_id','decision','reason','invalid_if','shield_veto','paper_only','orders_enabled',
        'entry_blocked','used_for_book']),
      votes:pick(review.votes,researchers),missing:pick(review.missing,researchers),
      families:pick(review.families,opinions.map(o=>o.family)),conflicts:pick(review.conflicts,['LONG','SHORT']),
      exchanges:review.exchanges.map(e=>pick(e,['speaker','target','reference','text']))
    }
  }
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
  for (const name of researchers) add($('team-agent'),'option',name).value=name
  const limits=$('risk-form').elements
  for (const [key,max] of Object.entries(riskCaps)) {
    const label=add($('risk-limits'),'label')
    add(add(label,'span',riskLabels[key]+' (%)'),'small','기본 한도 '+percent(max)+'%')
    Object.assign(add(label,'input'),{name:key,type:'number',min:'0.01',step:'0.01',
      max:percent(max),inputMode:'decimal',required:true})
  }
  let data, health, journal, op, expiry, tab, message='', access='', rendered
  const source=()=>data.status==='HISTORY'?'CSV':'BYBIT'
  const matches=d=>d && d.close_ms===data.market.close_ms && d.source===source()
  const study=()=>journal?.team
  const triggeredStop=()=>study()?.trip_version && study().trip_version===journal.risk.version
  const oldPolicy=()=>study() && !triggeredStop() && (study().policy_version!==journal.risk.version ||
    study().opinions[0].asof_ms<journal.risk.effective_ms)
  const oldReport=()=>journal?.risk.effective_ms!=null && !(Date.parse(data.asof)>=journal.risk.effective_ms)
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
    if (tab==='team') {
      const saved=study()
      return [!saved?'연구 대기':saved.finished?'회의 종료':saved.paused?'일시정지':
        oldPolicy()?'이전 정책':saved.review?'검토 완료':saved.round>1?'수정 의견 저장':'최초 의견 저장','']
    }
    return [labels[row().status],row().status==='INSUFFICIENT'?row().invalid_if:'']
  }
  function canWrite(status) {
    return journal && !op && ['분석 완료','판단 유보'].includes(status)
  }
  function teamAllowed(action) {
    if (tab!=='team' || !journal || op || access || health.lost || document.hidden) return false
    const saved=study()
    if (action==='export') return !!saved
    if (storedActions.includes(action)) {
      if (!saved || saved.finished) return false
      if (action==='finish') return true
      if (action==='resume') return saved.paused
      return !saved.paused && (action!=='consult' || saved.questions.length<maxQuestions)
    }
    // Only commands that recalculate market evidence require a fresh bar.
    if (saved?.paused || displayState()[1] || (oldReport() && !(action==='review' && triggeredStop()))) return false
    if (action==='research') return true
    if (!saved || saved.finished) return false
    if (action==='review') return matches(saved) && !saved.review && !oldPolicy()
    return action==='revise' && !!saved.review && saved.round<maxRounds &&
      saved.source===source() && saved.close_ms<data.market.close_ms
  }

  function requestedLimits() {
    const result={}
    for (const key of Object.keys(riskCaps)) {
      const input=limits.namedItem(key), value=input.valueAsNumber
      const bps=Math.round(value*100)
      if (!input.validity.valid || bps/100!==value || bps<1 || bps>riskCaps[key]) return null
      result[key]=bps
    }
    return result
  }
  function riskAllowed(action) {
    if (tab!=='team' || !journal || op || access || document.hidden) return false
    const risk=journal.risk
    if (action==='risk_stop') return !risk.halted
    if (action==='risk_set') {
      const next=requestedLimits()
      return next && Object.keys(next).some(k=>next[k]!==risk.limits[k])
    }
    // Only a fresh, matched paper ledger qualifies for a server-side check.
    // SHIELD enforces all thresholds again before lifting the stop.
    const book=data.observations?.bybit
    return action==='risk_resume' && risk.halted && !oldReport() && !health.lost &&
      !health.checking && !health.fault && health.current && data.status==='CURRENT' &&
      data.source==='BYBIT' && book?.status==='CURRENT' && book.chart_check?.status==='MATCHED' &&
      book.paper_only===true && book.orders_enabled===false && book.close_ms===data.market.close_ms &&
      book.ledger?.levels?.daily_stopped===false && book.ledger.levels.drawdown_halted===false &&
      book.ledger.quantity===0
  }
  let shownPolicy
  function hideRisk() {
    $('team-risk').hidden=true
    if (shownPolicy==null) return
    shownPolicy=null
    $('risk-panel').open=false
    $('risk-form').reset()
    for (const id of ['risk-history','risk-status','risk-effective','risk-note']) $(id).replaceChildren()
  }
  function drawRisk() {
    if (tab!=='team' || !journal) return hideRisk()
    const risk=journal.risk
    $('team-risk').hidden=false
    $('risk-stop').hidden=risk.halted
    $('risk-resume').hidden=!risk.halted
    $('risk-stop').disabled=!riskAllowed('risk_stop')
    $('risk-resume').disabled=!riskAllowed('risk_resume')
    for (const key of Object.keys(riskCaps)) limits.namedItem(key).disabled=!!op
    // A market refresh must not overwrite a partially edited limit.
    if (shownPolicy!==risk.version) {
      shownPolicy=risk.version
      const lastStop=risk.history.find(e=>e.action!=='risk_set')
      const reason=lastStop?.action==='risk_trip'?lastStop.reason:null
      $('risk-status').textContent='SHIELD · '+(risk.halted?tripReasons[reason]||'긴급 정지':'연구 한도')+' v'+risk.version
      $('risk-note').textContent=risk.halted?'신규 모의 진입 검토를 중지했습니다. '+
        (reason==='DAILY_STOP'?'다음 UTC 거래일의 확정봉부터 재개를 검토합니다. ':'')+
        '현재 시세와 모의 원장이 일치하고 SHIELD 검증을 통과해야 재개됩니다.':''
      $('risk-effective').textContent=risk.effective_ms?stamp(risk.effective_ms)+' 적용':'기본 정책'
      for (const key of Object.keys(riskCaps)) limits.namedItem(key).value=percent(risk.limits[key])
      const history=$('risk-history')
      history.replaceChildren()
      if (!risk.history.length) add(history,'li','변경 이력이 없습니다.')
      for (const item of risk.history) {
        const li=add(history,'li')
        const label=item.action==='risk_trip'?tripReasons[item.reason]:actions[item.action.toUpperCase()]
        add(li,'b','v'+item.version+' · '+label)
        add(li,'small',stamp(item.effective_ms)+(item.halted?' · 정지 중':''))
        add(li,'p',Object.keys(riskCaps).map(k=>riskLabels[k]+' '+percent(item.limits[k])+'%').join(' · '))
      }
    }
    $('risk-set').disabled=!riskAllowed('risk_set')
  }

  function teamMetrics(parent,metrics) {
    const list=add(parent,'dl',null,'desk-values')
    function entry(key,value,prefix='') {
      const label=prefix+(Object.hasOwn(measures,key)?measures[key]:key)
      if (value && typeof value==='object' && !Array.isArray(value)) {
        for (const [k,v] of Object.entries(value)) entry(k,v,label+' · ')
        return
      }
      const item=add(list,'div')
      add(item,'dt',label)
      const format=v=>typeof v==='boolean'?(v?'예':'아니요'):
        typeof v==='string' && Object.hasOwn(issues,v)?issues[v]:display(v)
      add(item,'dd',value==null?'미산출':Array.isArray(value)?value.map(format).join(' · ')||'없음':
        key.endsWith('_ms')?stamp(value):Object.hasOwn(riskCaps,key)?percent(value)+'%':format(value))
    }
    for (const [key,value] of Object.entries(metrics)) entry(key,value)
    if (!list.childElementCount) list.remove()
  }
  function teamView() {
    const saved=study()
    if (!saved) {
      add(content,'b','15개 역할의 독립 분석과 교차 검토')
      add(content,'p','같은 기준 시각의 자료를 역할별로 계산합니다. 최초 의견을 저장하면 반론과 위험 검토를 확인할 수 있습니다.')
      add(content,'p','규칙 기반 연구입니다. 자료가 부족한 역할은 판단을 보류합니다.')
      return
    }
    const {opinions,review}=saved
    if (saved.questions.length) {
      const asked=add(content,'div')
      asked.id='team-questions'
      add(asked,'b','직접 질문 · '+saved.questions.length+'건')
      for (const q of saved.questions) {
        const reply=add(asked,'div',null,'desk-speech')
        const current=opinions.some(o=>o.agent===q.agent && o.opinion_id===q.reference)
        add(reply,'small',stamp(q.created_ms)+' · '+(current?'이번 회차':'이전 회차'))
        add(reply,'b',q.agent+' · '+q.question)
        const citation='의견 ID '+q.reference
        add(reply,'p',q.answer.endsWith(citation)?q.answer.slice(0,-citation.length):q.answer)
        add(reply,'small','참조 의견 · '+q.reference.slice(0,12))
      }
    }
    if (review) {
      const result=add(content,'div')
      result.id='team-conclusion'
      if (oldPolicy()) add(result,'small','과거 판단 · 위험 정책 v'+saved.policy_version+' 기준','desk-limit')
      add(result,'small',saved.round+'차 의견 검토 결과 · '+stamp(saved.close_ms)+' 마감')
      add(result,'h3',conclusions[review.decision])
      add(result,'p',review.reason)
      const shield=opinions.find(o=>o.agent==='SHIELD').metrics
      if (shield.reasons?.includes('EXPOSURE_REJECTED') &&
          Number.isFinite(shield.all_in_cost) && Number.isFinite(shield.entry_cost_cap)) {
        add(result,'p','비용 포함 진입 총액 '+display(shield.all_in_cost)+' USDT · 상한 '+
          display(shield.entry_cost_cap)+' USDT','desk-limit')
      }
      add(result,'b','방향 투표 · 주문 권한 없음')
      const eligible=opinions.filter(o=>o.verifiable && o.status==='OBSERVED').map(o=>o.agent)
      for (const direction of ['LONG','SHORT','WAIT']) {
        const group=eligible.filter(name=>review.votes[name]===direction)
        if (group.length) add(result,'p',decision[direction]+' '+group.length+'명 · '+group.join(', '))
      }
      const abstain=researchers.filter(name=>!eligible.includes(name))
      if (abstain.length) add(result,'p','판단 유보 '+abstain.length+'명 · '+abstain.join(', '))
      add(result,'b','재검토 조건')
      for (const condition of review.invalid_if) add(result,'p',condition)
      const debate=add(content,'details')
      add(debate,'summary','질문과 반론 · '+review.exchanges.length+'건')
      for (const exchange of review.exchanges) {
        const speech=add(debate,'div',null,'desk-speech')
        add(speech,'b',exchange.speaker+' → '+exchange.target)
        add(speech,'p',exchange.text)
        if (exchange.reference) add(speech,'small','참조 의견 · '+exchange.reference.slice(0,12))
      }
    }
    if (saved.previous_seq) {
      const changes=add(content,'div')
      changes.id='team-revisions'
      add(changes,'h3','이전 의견과 비교 · 기록 '+saved.previous_seq+'번 → '+saved.seq+'번','team-subtitle')
      add(changes,'p','검증 가능한 새 근거가 있는 '+saved.revisions.length+'명의 판단을 비교합니다.')
      for (const r of saved.revisions) {
        const item=add(changes,'details')
        add(item,'summary',r.agent+' · '+decision[r.old]+' → '+decision[r.new]+(r.old===r.new?' 유지':' 변경'))
        for (const reason of r.reasons) add(item,'p',reason)
        add(item,'small','참조 의견 · '+r.previous.slice(0,12)+' → '+r.current.slice(0,12))
      }
    }
    add(content,'h3',(saved.round===1?'최초 의견':saved.round+'차 독립 의견')+' · '+opinions.length+'명','team-subtitle')
    const counts=Object.entries(findings).map(([status,label])=>{
      const n=opinions.filter(r=>r.status===status).length
      return n?label+' '+n+'명':''
    })
    add(content,'p',counts.filter(Boolean).join(' · '))
    const list=add(content,'div')
    list.id='desk-team'
    for (const r of opinions) {
      const item=add(list,'details')
      item.dataset.agent=r.agent
      const heading=add(item,'summary')
      const who=add(heading,'span')
      add(who,'b',r.agent)
      add(who,'small',r.title)
      add(heading,'span',findings[r.status],r.status)
      add(item,'p',r.task)
      add(item,'b',decision[r.direction]+' · '+r.summary,'desk-verdict')
      teamMetrics(item,r.metrics)
      for (const [label,lines] of [['판단 근거',r.evidence],['반대 근거',r.counter],['시나리오',r.scenarios],
        ['재검토 조건',r.invalid_if],['불확실성',[r.uncertainty]],['누락 자료',r.missing]]) {
        if (!lines.length) continue
        const block=add(item,'div',null,'desk-line')
        add(block,'b',label)
        for (const line of lines) add(block,'span',Object.hasOwn(issues,line)?issues[line]:line)
      }
      add(item,'small','의견 ID · '+r.opinion_id.slice(0,12))
    }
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
    if (tab==='team') return teamView()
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
      const events=recent().filter(e=>e.data.rows?.[select.value])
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
    const locked=!canWrite(status), team=tab==='team', saved=study()
    const latest=recent().find(e=>matches(e.data) && e.data.rows?.[name])
    select.hidden=team
    $('desk-team-label').hidden=!team
    const history=data.status==='HISTORY', next=data.market.close_ms+300000
    const meta=$('desk-meta')
    meta.replaceChildren()
    const wait=data.market_waits?.bybit
    const limited=wait?.reason==='MARKET_RATE_LIMITED'
    const warning=!limited && data.failed.includes('market')?' · 공개 시세 수집 실패':''
    add(meta,'b',(history?'과거 CSV':'Bybit 무기한')+' · '+stamp(data.market.close_ms)+' 마감'+warning)
    if (limited) add(meta,'span','Bybit 요청 제한 · '+(wait.remaining_seconds===null?
      '자동 요청 중지':'허용 시각 이후 접속 중 자동 재확인'),'desk-limit')
    if (team) {
      if (triggeredStop()) add(meta,'span','이 회의의 위험 한도 초과로 자동 정지했습니다. 같은 회차의 근거를 검토할 수 있습니다.','desk-limit')
      else if (oldReport()) add(meta,'span','정책 적용 이후의 시장 자료를 기다립니다. 다시 확인을 눌러 갱신하세요.','desk-limit')
      if (saved) {
        add(meta,'span',saved.round+'차 회의 · 기록 '+saved.seq+'번 · 분석 기준 '+stamp(saved.opinions[0].asof_ms)).id='team-round'
        if (oldPolicy()) {
          const nextStep=saved.review && !saved.finished && saved.round<maxRounds?
            '새 회의나 다음 봉 재분석에서 최신 한도를 적용합니다.':'새 회의를 시작해 최신 한도를 적용하세요.'
          add(meta,'span','이전 위험 정책 v'+saved.policy_version+'의 기록입니다. '+nextStep,'desk-limit').id='risk-stale'
        }
        if (!matches(saved)) {
          const newer=saved.source===source() && saved.close_ms<data.market.close_ms
          const nextStep=saved.finished?'종료된 회의입니다.':!saved.review || !newer || saved.round>=maxRounds?
            '현재 봉의 검토는 새 회의로 시작하세요.':'재분석하면 새 봉을 적용합니다.'
          add(meta,'span','이전 자료 · '+saved.source+' '+stamp(saved.close_ms)+' 마감 기준입니다. '+nextStep,'desk-limit').id='team-stale'
        } else if (!saved.finished && saved.review && !oldPolicy()) {
          add(meta,'span',saved.round>=maxRounds?'4차 검토 완료 · 다음 분석은 새 회의로 시작하세요.':
            '같은 출처의 다음 확정봉부터 재분석과 재투표가 가능합니다.')
        }
      }
      add(meta,'span','연구 전용 · 주문과 모의 원장 변경은 없습니다.')
    } else {
      add(meta,'span','마지막 분석 '+stamp(latest?.created_ms || data.desk?.checked))
      add(meta,'span',data.source==='CSV'?'다음 분석 · 직접 실행':
        '다음 분석 · '+(health.current?stamp(next)+' 마감 후':'다음 확정봉 수신 후')+' · 접속 중')
      add(meta,'span',active()?'7명 회의 참석 중 · 추가 분석은 전체 근거를 다시 대조합니다.':
        latest?.kind==='SUBMIT'?'회의 종료 · 최종 의견 저장됨':'규칙 검토 참여 · 소집 대기')
    }
    if (history) add(meta,'span','과거 검증용 · 현재 시장과 별개입니다.')
    const prompt=!data.sandbox?'개인 명령은 보관함이 설정된 비공개 서버에서 사용할 수 있습니다.':
      team && access==='login'?'내 보관함에 로그인하면 연구를 실행하고 결과를 다시 열 수 있습니다.':
      access==='login'?'근거는 바로 볼 수 있습니다. 분석 요청과 회의는 내 보관함 로그인 후 자동 저장됩니다.':''
    text('notice',[why,message,prompt].filter(Boolean).join(' '))
    drawRisk()
    $('desk-login').hidden=access!=='login'
    $('desk-retry').hidden=!why && !['offline','error'].includes(access) && !(team && oldReport())
    $('desk-retry').disabled=!!op
    $('desk-controls').hidden=!data.sandbox && !why
    for (const k of ['run','all','submit','convene']) {
      const b=$('desk-'+k)
      b.hidden=team || !journal || (k==='submit' && !active()) || (k==='convene' && !!active())
      b.disabled=locked || team
    }
    $('desk-research').hidden=$('desk-review').hidden=!team || !journal
    $('desk-research').disabled=!teamAllowed('research')
    $('desk-review').disabled=!teamAllowed('review')
    text('research',saved?'새 회의 시작':'15명 독립 분석')
    text('review',saved?.review?'검토 완료':saved?.round>1?'재투표':'의견 검토')
    $('team-session').hidden=!team || !saved
    $('team-revise').hidden=!team || !saved?.review || saved.finished
    $('team-pause').hidden=!!saved?.paused || !!saved?.finished
    $('team-resume').hidden=!saved?.paused
    $('team-finish').hidden=$('team-ask').hidden=!!saved?.finished
    for (const action of ['pause','resume','finish','revise','export'])
      $('team-'+action).disabled=!teamAllowed(action)
    for (const input of $('team-ask').elements) input.disabled=!teamAllowed('consult')
    $('team-count').textContent=saved?saved.questions.length+'/'+maxQuestions:''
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
    const key=JSON.stringify([data.snapshot_id,data.desk?.checked,journal?.owner,journal?.version,
      saved?.seq,!!saved?.review,tab,name,$('zone').textContent])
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
    $('team-question').value=''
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
    $('team-question').value=''
    $('team-agent').selectedIndex=0
    $('team-session').hidden=true
    $('team-count').textContent=''
    hideRisk()
    for (const key of ['answer','notice','meta','content','state']) text(key,'')
  }
  function close() {
    clear()
    dialog.close()
  }
  async function send(action,agent) {
    if (op || !dialog.open || !data.sandbox || document.hidden) return
    const writing=action!=='view', pinned=storedActions.includes(action)
    const policy=riskActions.includes(action)
    const newRound=action==='research' || action==='revise', team=pinned || newRound || action==='review'
    const saved=study()
    const payload={action}
    if (writing) {
      if (policy?!riskAllowed(action):team?!teamAllowed(action):!canWrite(displayState()[0])) return
      Object.assign(payload,{owner:journal.owner,expected:journal.version,request_id:id()})
      if (action==='risk_set') payload.limits=requestedLimits()
      if (!policy) Object.assign(payload,{agent,source:pinned?saved.source:source(),
        close_ms:pinned?saved.close_ms:data.market.close_ms})
      if (action==='ask') payload.question=$('desk-question').value.trim()
      if (action==='consult') payload.question=$('team-question').value.trim()
    }
    const controller=new AbortController()
    op={controller,writing}
    access=message=''
    draw()
    const started=performance.now()
    const timeout=setTimeout(()=>controller.abort(),team?30000:10000)
    try {
      const response=await fetch('/api/desk',{method:'POST',cache:'no-store',signal:controller.signal,
        headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})
      if (!response.ok) {
        const error=[400,409].includes(response.status)?await response.json().catch(()=>({})):null
        const reason=error?.reason
        if (action==='risk_resume' && reason==='RISK_RESUME_BLOCKED' && journal?.risk.halted &&
            op?.controller===controller) {
          const checks=Array.isArray(error.checks)?error.checks.filter(k=>Object.hasOwn(issues,k)):[]
          if (error.recorded===true) {
            // A newly observed loss can advance the journal even on a refusal.
            // Fetch the committed version before offering further controls.
            op=null
            await send('view')
            if (!journal || op || !dialog.open) return
          }
          message=checks.length?'재개 거부 · '+checks.map(k=>issues[k]).join(' · ')+
            '. 정지 상태를 유지합니다.':reasons.RISK_RESUME_BLOCKED
          $('desk-body').scrollTop=0
          draw()
          return
        }
        throw Error(Object.hasOwn(reasons,reason)?reason:String(response.status))
      }
      const result=await response.json()
      if (op?.controller!==controller || document.hidden || !dialog.open) return
      if (result.paper_only!==true || result.orders_enabled!==false || !Array.isArray(result.events) ||
          typeof result.owner!=='string' || !result.owner || (journal && journal.owner!==result.owner) ||
          !Number.isSafeInteger(result.version) || !Number.isSafeInteger(result.session_remaining_ms) ||
          (writing && (payload.owner!==result.owner || result.version<=payload.expected))) throw Error('503')
      if (!validRisk(result.risk,result.version) || (result.team!=null &&
          (!validStudy(result.team) || result.team.policy_version>result.risk.version))) throw Error('503')
      if (policy && (result.risk.version!==payload.expected+1 || result.risk.history[0]?.action!==action ||
          result.risk.halted!==(action==='risk_set'?journal.risk.halted:action==='risk_stop') ||
          Object.keys(riskCaps).some(k=>result.risk.limits[k]!== (payload.limits || journal.risk.limits)[k])))
        throw Error('503')
      const next=result.team
      if (team && (!next || next.close_ms!==payload.close_ms || next.source!==payload.source ||
            next.seq!==(newRound?payload.expected+1:saved.seq) || (newRound && next.review) ||
            (action==='revise' && (next.previous_seq!==saved.seq || next.round!==saved.round+1)) ||
            (action==='review' && !next.review) || (action==='pause' && !next.paused) ||
            (action==='resume' && next.paused) || (action==='finish' && !next.finished) ||
            (action==='consult' && (next.questions.length!==saved.questions.length+1 ||
              next.questions.at(-1).agent!==agent || next.questions.at(-1).question!==payload.question)))) throw Error('503')
      const remaining=result.session_remaining_ms-(performance.now()-started)
      if (remaining<=0) throw Error('403')
      journal=result
      clearTimeout(expiry)
      expiry=setTimeout(close,remaining)
      if (writing) {
        message=actions[action.toUpperCase()]+' · 개인 기록에 저장했습니다.'
        if ((policy || newRound) && oldReport()) refresh()
        if (!pinned && !policy && !matches(payload)) message+=team?' 기준 봉이 바뀌었습니다. 새 분석이 필요합니다.':
          ' 기준 봉이 바뀌었습니다. 이전 결과는 기록에서 확인하세요.'
        if (action==='ask') $('desk-question').value=''
        if (newRound || action==='consult' || action==='finish') $('team-question').value=''
        if (action==='submit') select.value='COMMANDER'
        if (['convene','submit'].includes(action)) tab='meeting'
        if (action==='run' && tab!=='meeting') tab=agent==='ALL'?'compare':'detail'
        $('desk-body').scrollTop=0
      }
    } catch (error) {
      if (op?.controller!==controller) return
      journal=null
      $('team-question').value=''
      access=error.message==='403'?'login':reasons[error.message]?'error':'offline'
      message=reasons[error.message] || (access==='offline'?'저장 여부는 기록을 다시 확인하세요.':'')
      if (['DESK_MARKET_CHANGED','RISK_REPORT_STALE','RESEARCH_LEDGER_CHANGED'].includes(error.message)) refresh()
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
  $('desk-research').onclick=()=>send('research','ALL')
  $('desk-review').onclick=()=>send('review','ALL')
  $('risk-stop').onclick=()=>send('risk_stop')
  $('risk-resume').onclick=()=>send('risk_resume')
  $('risk-form').onsubmit=e=>{e.preventDefault();send('risk_set')}
  $('risk-form').oninput=()=>{$('risk-set').disabled=!riskAllowed('risk_set')}
  for (const action of ['pause','resume','finish','revise']) $('team-'+action).onclick=()=>send(action,'ALL')
  $('team-ask').onsubmit=e=>{e.preventDefault();send('consult',$('team-agent').value)}
  $('desk-ask').onsubmit=e=>{e.preventDefault();send('ask',select.value)}
  $('desk-login').onclick=()=>{close();$('profile').click()}
  $('desk-retry').onclick=()=>{refresh();send('view')}
  document.addEventListener('visibilitychange',()=>{if (document.hidden) close()})
  window.addEventListener('pagehide',close)
  window.addEventListener('offline',()=>{clear();access='offline';draw()})
  // A login on another device revokes this cookie without a local broadcast.
  async function signedIn() {
    if (!dialog.open || !journal || document.hidden || op) return false
    const current=journal
    const controller=new AbortController()
    const timer=setTimeout(()=>controller.abort(),6000)
    try {
      const response=await fetch('/api/sandbox',{method:'POST',cache:'no-store',signal:controller.signal,
        headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'check_session',account:current.owner})})
      const check=await response.json()
      if (!response.ok || check.signed_in!==true || check.session_expires!==current.session_expires) throw Error()
      return journal===current && dialog.open && !op && !document.hidden
    } catch {
      if (journal===current) close()
    } finally {clearTimeout(timer)}
  }
  setInterval(signedIn,30000)
  $('team-export').onclick=async()=>{
    if (!teamAllowed('export') || !await signedIn() || !teamAllowed('export')) return
    const doc=minutes(study())
    const url=URL.createObjectURL(new Blob([JSON.stringify(doc,null,2)],{type:'application/json'}))
    const link=add(document.body,'a')
    link.href=url
    link.download='space-bar-btc-'+doc.close_ms+'-round-'+doc.round+'.json'
    link.click()
    link.remove()
    setTimeout(()=>URL.revokeObjectURL(url),1000)
  }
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
