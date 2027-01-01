// Public rule evidence is always available independently of the optional
// models and the private journal. Only a signed-in session can write minutes.
import {analysisErrors,answerPlan,citedAnswer,createResearchFloor,failureReason,ruleText,speechText,workState,workText} from './research-floor.js'
import {libraryRoles as researchers, libraryRegimes as regimes, libraryDecisions as conclusions,
  paperStatuses,paperSides,tradeReasons,orderFields,historyFields,cancelReasons,
  activeOrder,totalOf,near,validOrderHistory,encodePaperLibrary,priceLoss,
  purposes, validPurposes, validCommitteeRows, archiveState, checksum, encodeLibrary, encodeSubmissionLibrary, encodeMemoryReference, validLibrary, libraryGrade} from './library.js'
import {createSchedule} from './schedule.js'
import {createOutcomes,linkOutcomes} from './outcomes.js'

const $=id=>document.getElementById(id)
const names=['ATLAS','ORBIT','ECHO','PULSE','QUANT','APEX','COMMANDER']
const labels={COMPLETE:'분석 완료',ABSTAIN:'판단 유보',INSUFFICIENT:'데이터 부족',ERROR:'분석 오류'}
const actions={CONVENE:'회의 소집',RUN:'분석 실행',ASK:'질문',SUBMIT:'최종 의견 제출',RESEARCH:'15명 독립 분석',
  REVIEW:'의견 검토',REVISE:'새 봉 재분석',CONSULT:'담당자 답변',PAUSE:'회의 일시정지',RESUME:'회의 재개',FINISH:'회의 종료',
  RISK_SET:'위험 한도 변경',RISK_STOP:'SHIELD 긴급 정지',RISK_RESUME:'SHIELD 검증 후 재개',
  PAPER_BUY:'개인 모의 매수 요청',PAPER_SELL:'개인 모의 매도 요청',PAPER_SYNC:'개인 모의 원장 갱신',
  PAPER_CANCEL:'잔여 모의 주문 취소',BRIEF:'연구팀 업무·질문',AUDIT:'회의 성과 평가'}
const paperActions=['paper_buy','paper_sell','paper_sync','paper_cancel']

const paperReasons={READY:'진입 검토 가능',SHIELD_VETO:'SHIELD 거부',ORDER_PENDING:'미체결 주문 있음',
  NO_LONG:'7인 회의의 상승 결론이 필요합니다.',POLICY_CHANGED:'위험 정책 변경 · 새 회의가 필요합니다.',
  USED:'이미 사용한 최종 의견입니다.',STALE:'이전 확정봉의 최종 의견입니다.',HISTORY:'과거 CSV에서는 매수할 수 없습니다.',
  REVIEW_REQUIRED:'7인 회의 최종 제출이 필요합니다.',MARKET:'시장가',LIMIT:'지정가',TTL:'체결 기한 만료',
  USER_CANCEL:'사용자 취소',USER:'사용자 취소',USER_EXIT:'전량 매도 요청',STOP:'손실 제한',
  TAKE:'목표 수익 도달',TIME_LIMIT:'보유 기간 도달',OPPOSING_CONSENSUS:'반대 방향 합의'}
const riskActions=['risk_set','risk_stop','risk_resume']
const tripReasons={DAILY_STOP:'일일 손실 정지',DRAWDOWN_HALT:'낙폭 정지'}
const riskCaps={daily_bps:200,drawdown_bps:500,volatility_bps:200,exposure_bps:2000,participation_bps:100}
const riskLabels={daily_bps:'일일 손실',drawdown_bps:'최대 낙폭',volatility_bps:'변동성',
  exposure_bps:'비용 포함 자산 노출',participation_bps:'거래량 참여'}
const percent=bps=>(bps/100).toFixed(2)
const storedActions=['consult','pause','resume','finish']
const maxRounds=4, maxQuestions=12
const auditKinds={SUBMIT:'7인 최종 의견',RESEARCH:'15인 독립 분석',REVISE:'15인 재분석',REVIEW:'15인 최종 검토'}
const auditStatuses={PENDING:'마감 대기',READY:'구간 마감 · 평가 가능 여부 확인 필요',ARCHIVE:'과거 자료',LATE:'발표 지연',
  UNPINNED:'기준 미확정',INVALID:'검증 실패',SCORED:'평가 완료'}
const auditGroups={V26:'7인',TEAM:'15인'}
const historyKinds={submission:'7인 제출',analysis:'15인 분석·재분석',review:'15인 검토'}
const historyStates={pending:'마감 대기',ready:'마감 후 미평가',scored:'평가 완료',excluded:'평가 제외'}
const historyOrigins={direct:'직접 확인',bridge:'관측 원장',witness:'후속 분석',reused:'이전 감사',paper:'개인 모의 원장',
  quote:'후속 7인 제출'}
const historyKind=e=>e.kind==='SUBMIT'?'submission':e.kind==='REVIEW'?'review':'analysis'
const historyState=e=>e.status==='PENDING'?'pending':e.status==='READY'?'ready':e.status==='SCORED'?'scored':'excluded'
const historyOrigin=e=>e.status!=='SCORED'?'':e.quote_submission_seq?'quote':e.paper_buy_seq?'paper':
  e.reused_audit_seq?'reused':e.witness_seq?'witness':e.bridged?'bridge':'direct'
const paperAuditTarget=e=>e.kind==='SUBMIT' && e.source==='BYBIT' && e.decision==='LONG' &&
  e.close_ms%300000===0 && e.published_ms<e.close_ms+300000
const reasons={
  AUDIT_NOT_DUE:'지금 평가할 회의가 없습니다. 평가 종료 시각과 기존 결과를 확인하세요.',
  AUDIT_GAP:'평가 구간의 확정봉이 부족합니다. 누락 구간 복구 후 다시 평가하세요.',
  DESK_PRICE_CONFLICT:'저장된 기록과 Bybit 확정봉이 달라 요청을 보류했습니다. 원래 시세가 복구되면 다시 시도하세요.',
  AUDIT_CONFLICT:'시세 불일치로 평가를 보류했습니다. 저장된 기록과 같은 시각의 Bybit 확정봉을 대조하세요.',
  AUDIT_MISMATCH:'기준 자료와 감사 기록이 일치하지 않아 평가를 중단했습니다.',
  AUDIT_STALE:'최신 Bybit 시세를 확인한 뒤 다시 평가하세요.',
  AUDIT_FINAL_UNAVAILABLE:'마지막 평가 불가 · 미저장 상태입니다. 모든 구간의 마감, 누락·불일치 시세와 마지막 저장 공간을 확인하세요.',
  SCHEDULE_INVALID:'예약 시각과 실행 조건을 확인하세요.',
  SCHEDULE_OFFLINE:'자동 회의 서버에 연결할 수 없습니다. 상태를 갱신하세요.',
  SCHEDULE_CONFLICT:'예약이 변경되었습니다. 최신 저장값을 확인하세요.',
  PAPER_BLOCKED:'모의 진입 차단 · 최근 의견과 위험 한도를 확인하세요.',
  PAPER_STALE:'모의 기준 자료가 변경되었습니다. 최근 확정봉과 회의 결과를 확인하세요.',
  PAPER_CANCEL_LATE:'체결 가능 봉이 마감되었습니다. 모의 원장을 먼저 갱신하세요.',
  PAPER_NO_CHANGE:'새로 반영할 확정봉이 없습니다.',
  PAPER_GAP:'확정봉에 누락이 있어 모의 원장을 갱신할 수 없습니다.',
  PAPER_ORDER_REQUIRED:'취소할 대기 주문이 없습니다.',
  PAPER_POSITION_REQUIRED:'개인 모의 원장에 매도할 잔고가 없습니다.',
  PAPER_SETTLE_FIRST:'모의 원장을 먼저 갱신하세요.',
  PAPER_LIMIT:'개인 모의 원장의 처리 한도에 도달했습니다.',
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
  DESK_QUESTION_PRIVATE:'복구 코드와 비밀값을 빼고 질문하세요.',
  DESK_QUESTION_INVALID:'질문은 꺾쇠 없이 80자 이내로 입력하세요.',
  DESK_REPORT_INVALID:'시장 검증 실패 · 차트를 다시 확인하세요.',
  400:'분석 오류 · 입력과 시장 자료를 다시 확인하세요.',
  409:'다른 화면에서 기록이 바뀌었거나 보관 한도에 도달했습니다. 기록을 다시 확인하세요.',
  413:'요청이 깁니다. 질문을 줄여주세요.',
  503:'기록 검증 또는 저장 실패 · 보관함 상태를 확인하고 다시 시도하세요.'
}
const purposeOrder=Object.keys(purposes)
const agendaStates={READY:'요약 준비됨',PARTIAL:'일부 자료만 확인',INSUFFICIENT:'자료 부족'}
const channels=['ORG','MARKET','STRATEGY_DESK','CONTROL','OFFICE']
const prompts={ASK:'질문을 입력하세요.',COUNTER:'분석의 반대 근거를 검토해 주세요.',GAPS:'분석에 빠진 자료를 확인해 주세요.',
  CONDITIONS:'판단을 무효화하는 조건을 설명해 주세요.',VERIFY:'저장한 원본 자료로 독립 재계산해 주세요.'}
const checks={MATCH:'재계산 일치',MISMATCH:'재계산 불일치',UNAVAILABLE:'재계산 불가',NONE:''}
const findings={OBSERVED:'관측 완료',PARTIAL:'부분 확인',INSUFFICIENT:'자료 부족',ERROR:'분석 오류'}
const inputStates={READY:'수신',PARTIAL:'일부 수신',EMPTY:'표본 없음',UNAVAILABLE:'확인 불가'}
// Mirror analysis_research_roles.ROLES for attribution only. A valid receipt
// for one specialist cannot be attached to a different role in this view.
const inputRoles={
  bars:['ATLAS','CHART','QUANT','FLOW','HUNTER','STRATEGY','SHIELD','DEVIL','EXECUTOR'],
  news:['NOVA','PULSE','SECRETARY'],rss:['NOVA','PULSE','SECRETARY'],macro:['NOVA'],treasury:['NOVA'],
  cpi:['NOVA'],empsit:['NOVA'],fx:['NOVA'],ecb_policy:['NOVA'],broad_dollar:['NOVA'],
  trades:['WHALE','FLOW'],trade_gap:['WHALE'],depth:['FLOW'],perp:['FLOW'],oi_change:['FLOW'],flow:['FLOW'],universe:['HUNTER'],onchain:['WHALE'],
  statistics:['QUANT','STRATEGY','DEVIL'],paired:['QUANT'],risk:['ATLAS','SHIELD','DEVIL','EXECUTOR'],
  ledger:['SHIELD','EXECUTOR','AUDITOR','SECRETARY'],outcomes:['AUDITOR'],memory:['MEMORY']
}
const rssStates={OK:'수신 완료',PARTIAL:'일부 수신',EMPTY:'유효 기사 없음',PENDING:'수신 대기',DELAYED:'수신 지연',UNAVAILABLE:'수신 실패'}
const controlIssues={
  ...analysisErrors,
  STALE_MARKET:'최근 봉과 불일치',MISSING_BARS:'확정봉 누락',INVALID_BARS:'봉 검증 실패',
  MISSING_LEDGER:'모의 원장 누락',INVALID_LEDGER:'모의 원장 불일치',MISSING_RISK:'위험 한도 누락',
  INVALID_RISK:'한도 검증 실패',INVALID_POLICY:'위험 정책 불일치',ADMIN_STOP:'관리자 긴급 정지',
  DAILY_STOP:'일일 손실 정지',DRAWDOWN_HALT:'최대 낙폭 정지',
  POSITION_OPEN:'이미 보유 중',VOLATILITY_VETO:'변동성 한도 초과',CAPACITY_REJECTED:'거래량 한도 초과',
  EXPOSURE_REJECTED:'진입 비용 한도 초과',CALCULATION_FAILED:'계산 오류'
}
const issues={
  ...controlIssues,CLOSED_TRADES:'완료 거래',
  FORECAST_ATLAS:'ATLAS 예측 성과',FORECAST_ECHO:'ECHO 예측 성과',FORECAST_ORBIT:'ORBIT 예측 성과',
  PRICE_LOSS:'가격 하락에 따른 손실',COST_LOSS:'비용 반영 후 손실',PRICE_GAIN:'비용을 넘긴 가격 상승',FLAT:'손익 없음',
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
  paper_outcomes:'유효한 개인 모의 성과 수',paper_last:'최근 모의 성과',submission:'7인 최종 의견 번호',
  committee_count:'종료된 연구 회의',similar_count:'같은 시장 국면의 회의',committee_last:'최근 종료 회의',
  committee_similar:'같은 국면의 최근 회의',current_regime:'현재 국면',shield_veto:'SHIELD 거부',
  initial_seq:'분석 번호',finish_seq:'종료 번호',finished_ms:'종료 시각',
  audit_count:'사후 평가 건수',audit_windows:'고유 평가 구간',audit_overlaps:'겹친 평가 구간',audit_last:'최근 사후 평가',
  seq:'원본 번호',kind:'기록 유형',audit_seq:'평가 번호',recorded_ms:'평가 시각',source:'자료 출처',
  close_ms:'기준 봉 마감',decision:'결론',regime:'시장 국면',start_ms:'평가 시작',end_ms:'평가 종료',change_pct:'가격 변화 (%)',
  signal_ms:'신호 봉 마감',opened_ms:'첫 매수 체결',closed_ms:'전량 매도 체결',created_ms:'기록 시각',
  gross:'비용 전 손익 (USDT)',net:'순손익 (USDT)',fees:'수수료 (USDT)',reason:'청산 이유',
  sync_seq:'갱신 번호',driver:'손익 원인',
  submissions:'최종 제출',reference_seq:'참조 순번',source_count:'매체 수',article_count:'기사 수',
  cluster_count:'제목 묶음',potentially_repeated_articles:'중복 후보',btc_mentions:'BTC 언급',
  etf_mentions:'ETF 언급',security_mentions:'보안 언급',regulation_mentions:'규제 언급',
  macro_clusters:'거시 기사 묶음',monetary_policy:'통화정책',inflation:'물가',
  rss_status:'RSS 수신 상태',rss_checked_ms:'RSS 확인 시각',rss_general:'일반 기사',rss_topics:'추가 주제 기사',rss_accepted:'선별 전 기사',
  policy_version:'위험 정책 버전',policy_effective_ms:'정책 적용 시각',policy_halted:'긴급 정지',limits:'위험 한도',
  ...riskLabels
}
for (const [key,label] of [['15m','15분'],['1h','1시간'],['4h','4시간']]) {
  measures['change_'+key+'_pct']=label+' 변화 (%)'
  measures['close_'+key+'_ms']=label+' 마감'
}

function validPaper(book,version) {
  const positive=n=>Number.isFinite(n) && n>0
  const instant=n=>Number.isSafeInteger(n) && n>0 && n<=8640000000000000
  const seq=n=>instant(n) && n<=version
  const side=s=>Object.hasOwn(paperSides,s)
  if (!book || book.paper_only!==true || book.orders_enabled!==false ||
      !['cash','quantity','average_entry','equity','fees','spread','slippage','day_open','peak']
        .every(k=>Number.isFinite(book[k]) && book[k]>=0) ||
      ![book.realized,book.unrealized].every(Number.isFinite) ||
      typeof book.daily_stopped!=='boolean' || typeof book.drawdown_halted!=='boolean' ||
      (book.close_ms===null?book.price!==null:!instant(book.close_ms) || !positive(book.price)) ||
      !Array.isArray(book.history) || book.history.length>30 ||
      !Array.isArray(book.closed) || book.closed.length>30 ||
      !book.closed.every(r=>seq(r.submission) && [r.signal_ms,r.opened_ms,r.closed_ms].every(instant) &&
        r.signal_ms<r.opened_ms && r.opened_ms<r.closed_ms && typeof r.reason==='string' &&
        [r.gross,r.net].every(Number.isFinite) && [r.fees,r.spread,r.slippage].every(v=>Number.isFinite(v) && v>=0)))
    return false
  const {pending:p,proposal:q}=book
  return (p===null || p && seq(p.seq) && side(p.side) && typeof p.status==='string' &&
      positive(p.quantity) && positive(p.remaining) && p.remaining<=p.quantity &&
      (p.limit===null || positive(p.limit)) && [p.created_ms,p.first_close_ms,p.expires_ms].every(instant)) &&
    (q===null || q && seq(q.seq) && instant(q.close_ms) && ['BYBIT','CSV'].includes(q.source) &&
      ['LONG','WAIT','SHORT'].includes(q.decision) && typeof q.eligible==='boolean' &&
      typeof q.reason==='string' && Number.isSafeInteger(q.policy_version) &&
      (!q.eligible || [q.price,q.quantity,q.estimate].every(positive))) &&
    book.history.every(h=>seq(h.seq) && instant(h.at_ms) && typeof h.status==='string' &&
      [h.quantity,h.price,h.fee].every(v=>Number.isFinite(v) && v>=0))
}

// Both downloads exclude session details and source documents at every level.
const exact=(obj,keys)=>obj && typeof obj==='object' && !Array.isArray(obj) &&
  Object.keys(obj).length===keys.length && keys.every(k=>Object.hasOwn(obj,k))
const code=(dict,value)=>typeof value==='string' && Object.hasOwn(dict,value)
const purposeLabel=row=>'회의 목적 · '+(row.purposes?.map(key=>purposes[key][0]).join(' / ') || '미지정')
// A broken optional briefing must not invalidate the verified meeting or
// prevent a protective stop. Never display or export an unlinked section.
function agendaFor(team) {
  const rows=team.agenda
  if (team.agenda_error || !Array.isArray(rows) || rows.length>purposeOrder.length ||
      !validPurposes(rows.map(r=>r?.purpose))) return null
  for (const r of rows) {
    if (!exact(r,['purpose','agent','reference','status','lines']) || !code(agendaStates,r.status) ||
        r.agent!==purposes[r.purpose][1] || typeof r.reference!=='string' || !/^[0-9a-f]{64}$/.test(r.reference) ||
        !team.opinions.some(o=>o.agent===r.agent && o.opinion_id===r.reference) ||
        !Array.isArray(r.lines) || !r.lines.length || r.lines.length>5 ||
        !r.lines.every(s=>typeof s==='string' && s.length<=600 && Array.from(s).length<=300 &&
          /[가-힣]/u.test(s) && !/[\p{C}\p{Zl}\p{Zp}<>]/u.test(s))) return null
  }
  return rows
}
// Recommendations are tied to written opinions. A stored reply is a separate
// journal entry, and the author of a report need not have spoken in the review.
function focusFor(team,agenda) {
  const rows=team.focus
  if (!agenda || !Array.isArray(rows) || !rows.length || rows.length>researchers.length) return null
  const owners=new Set()
  for (const row of rows) {
    if (!exact(row,['agent','reference','purposes','task']) || owners.has(row.agent) ||
        !validPurposes(row.purposes) || !row.purposes.every(p=>agenda.some(a=>a.purpose===p)) ||
        !code(prompts,row.task) || row.task==='ASK') return null
    const original=team.opinions.find(o=>o.agent===row.agent)
    if (!original || original.opinion_id!==row.reference || !/^[0-9a-f]{64}$/.test(row.reference) ||
        (original.status!=='OBSERVED' || original.verifiable!==true || !!original.missing.length)!==
          (row.task==='GAPS')) return null
    owners.add(row.agent)
  }
  for (const {purpose,agent} of agenda)
    for (const name of [agent,'ATLAS','SHIELD'])
      if (!rows.some(r=>r.agent===name && r.purposes.includes(purpose))) return null
  return rows
}
const pageSize=30
// The server verifies the candles. Here the later submission itself (never
// its grade or verdict) must cover both the original close and all 7 bars.
function coversSubmission(target,quote,asof) {
  const bar=300000
  return target.source==='BYBIT' && target.close_ms%bar===0 && target.published_ms<target.close_ms+bar &&
    quote?.kind==='SUBMIT' && quote.source===target.source && ['READY','PENDING','SCORED'].includes(quote.status) &&
    quote.seq>target.seq && quote.close_ms%bar===0 && quote.close_ms>=target.end_ms &&
    quote.close_ms<=target.close_ms+54*bar && quote.published_ms>=quote.close_ms &&
    quote.published_ms<quote.close_ms+bar && quote.published_ms<=asof
}
const auditPrice=n=>Number.isFinite(n) && n>0
const sides=['LONG','SHORT','WAIT']
function validMeasuredRows(item,kind,paper) {
  const legacy=kind==='SUBMIT', members=legacy?names:kind==='REVIEW'?[]:researchers
  const correct=(side,change)=>!side || side==='WAIT'?null:side==='LONG'?change>0:change<0
  if (![item.open,item.close].every(auditPrice) ||
      !Number.isFinite(item.change_pct) || item.change_pct<=-100 || Math.abs((item.close/item.open-1)*100-item.change_pct)>1e-8 ||
      !Array.isArray(item.rows) || item.rows.length!==members.length ||
      new Set(item.rows.map(r=>r?.agent)).size!==members.length ||
      (paper && !item.rows.some(r=>r?.agent==='COMMANDER' && r.status==='COMPLETE' && r.direction==='LONG'))) return false
  return item.rows.every(r=>exact(r,['agent','status','direction','hit','reference','previous','previous_hit']) &&
    members.includes(r.agent) && code(legacy?labels:findings,r.status) &&
    (r.reference===null || typeof r.reference==='string' && /^[a-f0-9]{64}$/.test(r.reference)) &&
    sides.includes(r.direction) &&
    (r.previous===null || sides.includes(r.previous)) && r.hit===correct(r.direction,item.change_pct) &&
    r.previous_hit===correct(r.previous,item.change_pct))
}
function validAudit(audit,version,complete=false,finalVersion=null) {
  const count=n=>Number.isSafeInteger(n) && n>=0
  const seq=n=>count(n) && n>0 && n<=version
  const stamp=n=>count(n) && n<=8640000000000000
  if (!exact(audit,['items','total','scored','pending','statistics','paper_only','orders_enabled','used_for_book']) ||
      audit.paper_only!==true || audit.orders_enabled!==false || audit.used_for_book!==false ||
      ![audit.total,audit.scored,audit.pending].every(count) || audit.scored+audit.pending>audit.total ||
      !Array.isArray(audit.items) || audit.items.length!==(complete?audit.total:Math.min(pageSize,audit.total))) return false
  const stats=audit.statistics
  if (!exact(stats,['agents','windows','overlaps']) || !count(stats.windows) || !count(stats.overlaps) ||
      stats.overlaps>stats.windows || stats.windows>audit.scored || !Array.isArray(stats.agents) ||
      stats.agents.length>names.length+researchers.length) return false
  const totals=['samples','hits','misses','abstained','duplicates','improved','worsened']
  const seen=new Set()
  for (const a of stats.agents) {
    if (!exact(a,['group','agent','regimes',...totals]) || !code(auditGroups,a.group) ||
        !(a.group==='V26'?names:researchers).includes(a.agent) || seen.has(a.group+a.agent) ||
        !totals.every(k=>count(a[k])) || a.hits+a.misses!==a.samples || a.samples+a.abstained>stats.windows ||
        a.improved>a.hits || a.worsened>a.misses ||
        !exact(a.regimes,Object.keys(regimes)) || !Object.values(a.regimes).every(r=>
          exact(r,['samples','hits']) && count(r.samples) && count(r.hits) && r.hits<=r.samples)) return false
    for (const k of ['samples','hits'])
      if (Object.values(a.regimes).reduce((sum,r)=>sum+r[k],0)!==a[k]) return false
    seen.add(a.group+a.agent)
  }
  const meta=['seq','kind','source','close_ms','published_ms','start_ms','end_ms','decision','status']
  const score=['open','close','change_pct','reference_price','rows','prior_seq','regime','audit_seq','recorded_ms',
    'bridged','indirect']
  // Newest first. Even the recent 30 must contain any later price witness.
  const frames=new Map(), subjects=new Map(audit.items.map(e=>[e?.seq,e]))
  const receipts=new Set(audit.items.map(e=>e?.audit_seq)), paperEvents=new Set()
  const batches=new Map()
  if (finalVersion!==null && (version!==finalVersion || !audit.scored || audit.pending ||
      audit.total>finalLimit || subjects.has(version-1) || subjects.has(version) || receipts.has(version-1) ||
      (audit.items.length===audit.total && !receipts.has(version)))) return false
  return audit.items.every((item,i)=>{
    const scored=item?.status==='SCORED'
    const witnessed=scored && Object.hasOwn(item,'witness_seq')
    const reused=scored && Object.hasOwn(item,'reused_audit_seq')
    const paper=scored && Object.hasOwn(item,'paper_buy_seq')
    const quoted=scored && Object.hasOwn(item,'quote_submission_seq')
    const origin=witnessed?['witness_seq']:reused?['reused_audit_seq','reused_subject_seq']:
      paper?['paper_buy_seq','paper_sync_seq']:quoted?['quote_submission_seq']:[]
    if (!exact(item,scored?[...meta,...score,...origin]:meta) ||
        !seq(item.seq) || i && item.seq>=audit.items[i-1].seq ||
        !code(auditStatuses,item.status) || !code(auditKinds,item.kind) ||
        ![item.close_ms,item.published_ms].every(stamp)) return false
    if (item.status==='INVALID') return ['UNKNOWN','CSV','BYBIT'].includes(item.source) && item.decision==='UNKNOWN' &&
      [item.start_ms,item.end_ms].every(n=>n===null || stamp(n))
    if (!['CSV','BYBIT'].includes(item.source) || !item.close_ms || item.published_ms<item.close_ms ||
        item.start_ms!==(Math.floor(item.published_ms/300000)+1)*300000 || item.end_ms!==item.start_ms+1800000 ||
        !(item.kind==='SUBMIT'?sides.includes(item.decision):item.kind==='REVIEW'?
          code(conclusions,item.decision):item.decision==='OPINIONS')) return false
    if (['RESEARCH','REVISE'].includes(item.kind) && ['SCORED','PENDING','READY'].includes(item.status))
      frames.set(item.seq,item)
    if (!scored) return finalVersion===null || !['PENDING','READY'].includes(item.status)
    const batch=batches.get(item.audit_seq)
    const limit=item.audit_seq===finalVersion?finalLimit:checkLimit
    if (batch && (batch.time!==item.recorded_ms || batch.count>=limit)) return false
    batches.set(item.audit_seq,{time:item.recorded_ms,count:(batch?.count||0)+1})
    if (quoted) {
      const id=item.quote_submission_seq
      // Any newer subject must be present even in the latest 30. An AUDIT
      // journal number cannot also identify a submission or another subject.
      if (!seq(id) || id>=item.audit_seq || receipts.has(id) || subjects.has(item.audit_seq) ||
          item.bridged!==0 || item.indirect!==0 ||
          !coversSubmission(item,subjects.get(id),item.recorded_ms)) return false
    }
    if (paper) {
      const {paper_buy_seq:buy,paper_sync_seq:sync}=item
      // A paper price window belongs only to its own submission. Neither
      // receipt can also be a ballot, an audit or another order's source.
      if (!paperAuditTarget(item) || item.prior_seq!==null || item.bridged!==0 || item.indirect!==0 ||
          !seq(buy) || !seq(sync) || !(item.seq<buy && buy<sync && sync<item.audit_seq) ||
          (finalVersion!==null && sync>=finalVersion-1) ||
          [buy,sync].some(n=>subjects.has(n) || receipts.has(n) || paperEvents.has(n))) return false
      paperEvents.add(buy)
      paperEvents.add(sync)
    }
    if (witnessed) {
      const frame=frames.get(item.witness_seq)
      if (!frame || item.bridged || frame.seq<=item.seq || frame.seq>=item.audit_seq ||
          frame.source!==item.source || frame.close_ms<item.end_ms || frame.published_ms>item.recorded_ms ||
          frame.close_ms%300000 || frame.published_ms>=frame.close_ms+300000 ||
          frame.close_ms-item.close_ms>=200*300000) return false
    }
    if (reused) {
      const {reused_subject_seq:subject,reused_audit_seq:receipt}=item
      if (!seq(subject) || !seq(receipt) || subject>=item.seq || item.seq>=receipt ||
          receipt>=item.audit_seq || item.bridged || item.indirect || subjects.has(receipt) ||
          (finalVersion!==null && receipt>=finalVersion-1) ||
          item.close_ms%300000 || item.published_ms>=item.close_ms+300000) return false
      const original=subjects.get(subject)
      // An older subject can fall outside the recent 30. The complete
      // history must always supply it and may never follow a chain of reuse.
      if (!original) {
        if (complete || audit.total<=pageSize || subject>=audit.items.at(-1)?.seq) return false
      } else if (original.status!=='SCORED' || original.audit_seq!==receipt ||
          Object.hasOwn(original,'reused_audit_seq') || Object.hasOwn(original,'witness_seq') ||
          Object.hasOwn(original,'paper_buy_seq') || Object.hasOwn(original,'quote_submission_seq') ||
          original.published_ms>item.published_ms ||
          original.recorded_ms>item.recorded_ms || original.recorded_ms<item.end_ms ||
          !['source','close_ms','start_ms','end_ms','reference_price','open','close','change_pct']
            .every(k=>original[k]===item[k])) return false
    }
    if (item.source!=='BYBIT' || !seq(item.audit_seq) || item.audit_seq<=item.seq ||
        !count(item.bridged) || !count(item.indirect) || item.indirect>item.bridged ||
        !stamp(item.recorded_ms) || item.recorded_ms<item.end_ms ||
        (item.prior_seq!==null && (!seq(item.prior_seq) || item.prior_seq>=item.seq)) ||
        !code(regimes,item.regime) || !auditPrice(item.reference_price)) return false
    return validMeasuredRows(item,item.kind,paper)
  })
}

const kstOffset=9*60*60*1000
const reportClock=ms=>new Date(ms).toISOString().replace('T',' ').replace('Z','')
const reportTime=ms=>reportClock(ms+kstOffset)+' KST ('+reportClock(ms)+' UTC)'
function validReport(result,journal,key) {
  return Number.isFinite(journal.session_expires) && exact(result,['owner','version','paper_only','orders_enabled',key]) &&
    result.owner===journal.owner && result.version===journal.version && result.paper_only===true && result.orders_enabled===false
}
const hasOriginal=e=>e.kind==='SUBMIT' && e.source==='BYBIT' && ['PENDING','READY','SCORED'].includes(e.status)
function anchoredHistory(result,journal) {
  if (!result) return false
  const {anchors,...report}=result
  if (!validCallReport(report,journal) || !Array.isArray(anchors)) return false
  const entries=report.audit_history.audit.items.filter(hasOriginal)
  if (anchors.length!==entries.length || !anchors.every((a,i)=>exact(a,['seq','digest']) &&
      a.seq===entries[i].seq && typeof a.digest==='string' && /^[0-9a-f]{64}$/.test(a.digest))) return false
  return new Map(anchors.map(a=>[a.seq,a.digest]))
}
async function submissionEvidence(result,journal,entry,history) {
  if (!validReport(result,journal,'submission_evidence')) return
  const doc=result.submission_evidence, scored=entry.status==='SCORED'
  if (!exact(doc,['seq','audit_seq','asof_ms','close_ms','published_ms','rows','discussion']) ||
      !['seq','close_ms','published_ms'].every(k=>doc[k]===entry[k]) || doc.audit_seq!==(scored?entry.audit_seq:null) ||
      !reportInstant(doc.asof_ms) || doc.asof_ms<history.asof_ms || doc.asof_ms>=journal.session_expires*1000 ||
      !exact(doc.rows,names) || !Array.isArray(doc.discussion)) return
  const rows={}
  for (const name of names) {
    const text=doc.rows[name], grade=entry.rows?.find(r=>r.agent===name)
    if (typeof text!=='string' || (scored && await checksum(text)!==grade?.reference)) return
    const r=JSON.parse(text)
    if (!exact(r,['agent','task','decision','status','metrics','result','evidence','counter','risk','invalid_if']) ||
        r.agent!==name || !code(labels,r.status) || !sides.includes(r.decision) ||
        (r.status!=='COMPLETE' && r.decision!=='WAIT') || typeof r.task!=='string' || typeof r.invalid_if!=='string' ||
        !r.metrics || typeof r.metrics!=='object' || Array.isArray(r.metrics) ||
        !Object.values(r.metrics).every(v=>typeof v==='string' || Number.isFinite(v)) ||
        (scored && (r.status!==grade.status || r.decision!==grade.direction))) return
    rows[name]=r
  }
  if (rows.COMMANDER.decision!==entry.decision || !validTranscript(rows,doc.discussion)) return
  // Bind every word of the debate as well as the seven originals to the
  // selected submission. Keep canonical row strings (1.0 must not become 1).
  const values=[doc.seq,doc.close_ms,doc.published_ms,...names.map(k=>doc.rows[k]),
    ...doc.discussion.map(line=>[line.agent,line.target,line.text])]
  if (await checksum(JSON.stringify(values))!==history.anchors.get(doc.seq)) return
  return {rows,discussion:doc.discussion}
}
function validTranscript(rows,lines) {
  if (!Array.isArray(lines) || !exact(rows,names) || !names.every(name=>rows[name]?.agent===name &&
      ['result','evidence','counter','risk'].every(k=>typeof rows[name][k]==='string'))) return false
  // The server regenerates the discussion from the verified bars. Also bind
  // these lines to the exact speakers, opening evidence and final conclusion.
  const chair=rows.COMMANDER
  if (lines.length!==(chair.status==='COMPLETE'?13:7) ||
      !lines.every(l=>exact(l,['agent','text','target']) && names.includes(l.agent) &&
        typeof l.text==='string' && l.text && (l.target===null || names.includes(l.target))) ||
      !names.slice(0,-1).every((name,i)=>lines[i].agent===name && lines[i].target===null &&
        lines[i].text===rows[name].result+' '+rows[name].evidence) ||
      lines.at(-1).agent!=='COMMANDER' || lines.at(-1).target!==null ||
      lines.at(-1).text!==chair.evidence+' '+chair.result+' '+chair.risk) return false
  if (chair.status==='COMPLETE') {
    const pairs=[['ATLAS','ORBIT'],['PULSE','ECHO'],['QUANT','APEX']]
    for (const [i,[left,right]] of pairs.entries()) {
      const question=lines[6+i*2], reply=lines[7+i*2]
      const quoted=left==='QUANT'?rows[left].counter:rows[left].evidence
      if (question.agent!==left || question.target!==right || reply.agent!==right || reply.target!==left ||
          !question.text.startsWith(quoted+' ') ||
          !reply.text.endsWith(' '+rows[right].evidence+' '+rows[right].counter)) return false
    }
  }
  return true
}
// Check the validated recent projection without relying on JSON property order.
function sameAudit(a,b) {
  return a===b || (a!==null && b!==null && typeof a==='object' && typeof b==='object' &&
    Array.isArray(a)===Array.isArray(b) && Object.keys(a).length===Object.keys(b).length &&
    Object.keys(a).every(k=>Object.hasOwn(b,k) && sameAudit(a[k],b[k])))
}
const checkLabels={
  DIRECT:'평가 가능 · 현재 차트', BRIDGE:'평가 가능 · 관측 원장', WITNESS:'평가 가능 · 후속 분석 시세',
  REUSED:'평가 가능 · 이전 감사 시세', PAPER:'평가 가능 · 개인 모의 원장 시세',
  SUBMISSION:'평가 가능 · 후속 7인 제출 시세',
  GAP:'확정봉 누락', CONFLICT:'시세 대조 실패', QUEUED:'다음 평가 대기'
}
// The preview is never merged with saved grades or exported statistics.
// Check it against the original subjects, every available price and the
// verified saved results for the same evaluation window.
function validPreview(preview,eligible,audit,bars) {
  if (!Array.isArray(preview) || preview.length!==eligible.length) return false
  const prices=new Map(audit.items.filter(e=>e.status==='SCORED').map(e=>[e.start_ms,e]))
  const chart=new Map(bars.map(b=>[b.timestamp_ms,b]))
  return preview.every((score,index)=>{
    const {subject,state}=eligible[index]
    if (!exact(score,['seq','open','close','change_pct','rows']) || score.seq!==subject.seq ||
        subject.source!=='BYBIT' || !validMeasuredRows(score,subject.kind,state==='PAPER')) return false
    const first=chart.get(subject.start_ms), last=chart.get(subject.end_ms-300000)
    const same=prices.get(subject.start_ms)
    // The server uses the current chart whenever it covers the decision
    // boundary. An alternative price source cannot supersede that window.
    if ((state==='DIRECT')!==chart.has(subject.close_ms) ||
        (score.close/score.open-1)*100!==score.change_pct ||
        (state==='DIRECT' && (!first || !last)) || (first && first.open!==score.open) ||
        (last && last.close!==score.close) || (same && (same.open!==score.open || same.close!==score.close))) return false
    prices.set(subject.start_ms,score)
    return score.rows.every(r=>r.reference!==null &&
      (r.previous!==null)===(subject.kind==='REVISE') &&
      (r.status===(subject.kind==='SUBMIT'?'COMPLETE':'OBSERVED') || r.direction==='WAIT') &&
      (subject.kind!=='SUBMIT' || r.agent!=='COMMANDER' || r.direction===subject.decision))
  })
}
const checkLimit=24, finalLimit=1000
// Only the server can confirm that the ordinary journal is full. Require
// the same owner's emergency stop to still be the very last record.
function stoppedAuditBook({version,risk,paper},stopVersion) {
  const stop=risk?.history?.[0]
  return stopVersion>0 && validRisk(risk,version) && risk.halted && risk.version===stopVersion &&
    stop?.action==='risk_stop' && stop.halted && stop.version===stopVersion &&
    stop.effective_ms===risk.effective_ms && sameAudit(stop.limits,risk.limits) &&
    validPaper(paper,version) && paper.quantity===0 && paper.pending===null && !paper.proposal?.eligible
}
function finalAuditReady(journal,count,all=false) {
  return !journal.audit_sealed && Number.isSafeInteger(count) &&
    (all?count>checkLimit && count<=finalLimit:count>=1 && count<=checkLimit) && journal.audit?.pending===count &&
    stoppedAuditBook(journal,journal.version)
}
// Only a validated, sealed journal may expand the last receipt in readers.
const sealedVersion=journal=>journal.audit_sealed===true && stoppedAuditBook(journal,journal.version-1)?journal.version:null
function validCheck(result,journal,{asof_ms:since,audit},{close_ms:close,bars},turn,all=false) {
  if (!validReport(result,journal,'audit_check')) return false
  const doc=result.audit_check
  const blocked=doc?.save_blocked==='TEAM_CAPACITY'
  const offered=blocked && !turn && Object.hasOwn(doc,'prefix')
  if (all && (turn!==null || !offered || doc.prefix?.all!==true || doc.prefix.final!==true ||
      !finalAuditReady(journal,audit.pending,true))) return false
  if (!exact(doc,['close_ms','asof_ms','items',...(blocked?['save_blocked','preview']:[]),
      ...(offered?['prefix']:[]),
      ...(blocked && turn?['page']:[])])) return false
  const {close_ms,asof_ms:asof,items}=doc
  if (close_ms!==close || !reportInstant(close) || close%300000 || !reportInstant(asof) || asof<since || asof<close || asof>=close+300000 ||
      asof>=journal.session_expires*1000 || !Array.isArray(items)) return false
  const due=audit.items.filter(e=>['PENDING','READY'].includes(e.status) && e.end_ms<=close).reverse()
  const eligible=[], queued=[]
  function accept(item,subject,extra=false) {
    if (!exact(item,['seq','state']) || item.seq!==subject.seq || !code(checkLabels,item.state)) return false
    if (!all && !extra && eligible.length===checkLimit) {
      queued.push(subject)
      return item.state==='QUEUED'
    }
    if (item.state==='QUEUED') return false
    if (item.state==='DIRECT' && close-subject.close_ms>200*300000) return false
    if (item.state==='PAPER' && !paperAuditTarget(subject)) return false
    if (item.state==='SUBMISSION' && !audit.items.some(r=>coversSubmission(subject,r,asof))) return false
    if (!['GAP','CONFLICT'].includes(item.state)) eligible.push({subject,state:item.state})
    return true
  }
  if (due.length!==items.length || !items.every((item,i)=>accept(item,due[i]))) return false
  if (!blocked) return true
  if (!eligible.length) return false
  if (offered) {
    const {prefix}=doc, final=prefix?.final===true
    if (!exact(prefix,['count','token',...(final?['final']:[]),...(all?['all']:[])]) ||
        !Number.isSafeInteger(prefix.count) || prefix.count<1 ||
        typeof prefix.token!=='string' || !/^[a-f0-9]{64}$/.test(prefix.token)) return false
    if (final) {
      if (prefix.count!==eligible.length || eligible.length!==items.length || items.length!==audit.pending ||
          !finalAuditReady(journal,prefix.count,all)) return false
    } else if (prefix.count>=eligible.length) return false
  }
  if (turn) {
    // The queued subjects are still pending in the original journal. Only
    // accept the exact requested slice, including gaps and conflicts.
    const slice=queued.slice((turn-1)*checkLimit,turn*checkLimit)
    eligible.length=0
    if (!slice.length || !exact(doc.page,['number','items']) || doc.page.number!==turn ||
        !Array.isArray(doc.page.items) || doc.page.items.length!==slice.length ||
        !doc.page.items.every((item,i)=>accept(item,slice[i],true))) return false
  }
  return validPreview(doc.preview,eligible,audit,bars)
}
// The save response contains only the latest 30 subjects. Bind each visible
// grade to its preview and require all other visible subjects to be unchanged.
function matchesFinalPreview(result,before,inspection) {
  const scores=new Map(inspection.preview.map(s=>[s.seq,s]))
  return result.audit.items.every((item,i)=>{
    const prior=before.items[i], score=scores.get(prior.seq)
    if (!score) return sameAudit(item,prior)
    const source=item.quote_submission_seq?'SUBMISSION':historyOrigin(item).toUpperCase()
    return item.status==='SCORED' && source===inspection.bySeq.get(item.seq) &&
      item.audit_seq===result.version && item.recorded_ms>=inspection.asof &&
      Object.keys(prior).every(k=>k==='status' || item[k]===prior[k]) &&
      Object.keys(score).every(k=>sameAudit(item[k],score[k]))
  })
}
// A private desk response has a rolling tail. Never infer a meeting from
// a shared candle: two separate calls can use exactly the same prices.
function sameCall(entry,opening) {
  const d=entry?.data, o=opening?.data
  return !!d && typeof d==='object' && !!o && Number.isSafeInteger(entry.seq) && reportInstant(entry.created_ms) &&
    entry.created_ms>=opening.created_ms && d.meeting_id===o.meeting_id && d.source===o.source &&
    d.close_ms===o.close_ms && d.symbol===o.symbol && !('audit_bars' in d || 'audit_quote_id' in d)
}
function validTurn(entry) {
  const d=entry.data
  if (entry.kind==='ASK') return names.includes(d.agent) && d.rows?.[d.agent]?.agent===d.agent &&
    typeof d.question==='string' && typeof d.answer==='string' && d.answer.length>0 && d.discussion?.length===0
  return validTranscript(d.rows,d.discussion)
}
export function restoredCall(journal) {
  const extra=journal?.meeting_history
  if (!extra) return null
  const {opening,final,omitted}=extra, first=journal.events[0]
  if (!first || opening?.kind!=='CONVENE' || opening.seq<1 || opening.seq>=first.seq ||
      !sameCall(opening,opening) || !validTurn(opening) || typeof opening.request_id!=='string' ||
      opening.data.meeting_id!==opening.request_id || !Number.isSafeInteger(omitted) || omitted<0 ||
      journal.events.some(e=>e.kind==='CONVENE')) return null
  const linked=journal.events.filter(e=>e.data.meeting_id===opening.request_id)
  if (linked.some(e=>!sameCall(e,opening) || !validTurn(e))) return null
  if (final===null) {
    if (journal.active?.meeting_id!==opening.request_id || journal.active.source!==opening.data.source ||
        journal.active.close_ms!==opening.data.close_ms || linked.some(e=>e.kind==='SUBMIT')) return null
  } else {
    if (journal.active || final?.kind!=='SUBMIT' || !sameCall(final,opening) || !validTurn(final) ||
        final.seq<=opening.seq || final.seq>journal.version ||
        (final.seq>=first.seq && !sameAudit(linked.at(-1),final)) ||
        linked.some(e=>e.seq>final.seq || (e.kind==='SUBMIT' && e.seq!==final.seq))) return null
  }
  const cursor=final && final.seq<first.seq?final:first
  return omitted<cursor.seq-opening.seq && opening.created_ms<=cursor.created_ms &&
    (!final || final.created_ms<= (final.seq<first.seq?first.created_ms:journal.events.at(-1).created_ms))?{opening,final,omitted,cursor}:null
}
export function validEarlier(result,journal,opening,cursor,remaining) {
  if (!validReport(result,journal,'meeting_entries')) return false
  const page=result.meeting_entries
  if (!exact(page,['opening_seq','before_seq','remaining','items']) || page.opening_seq!==opening.seq ||
      page.before_seq!==cursor.seq || !Array.isArray(page.items) || page.items.length!==Math.min(10,remaining) ||
      page.remaining!==remaining-page.items.length) return false
  let limit=cursor
  for (const e of page.items) {
    if (!sameCall(e,opening) || e.seq<=opening.seq || e.seq>=limit.seq || e.created_ms>limit.created_ms ||
        !['ASK','RUN'].includes(e.kind) || !validTurn(e)) return false
    limit=e
  }
  return page.remaining<limit.seq-opening.seq
}

export function validCallReport(result,journal) {
  if (!result) return false
  const {calls,...report}=result
  if (!validHistory(report,journal)) return false
  if (calls===null) return true // Unlinkable legacy records do not erase the audit.
  if (!Array.isArray(calls) || calls.length>journal.version) return false
  const {audit,asof_ms:asof}=report.audit_history
  const submitted=audit.items.filter(e=>e.kind==='SUBMIT')
  const occupied=new Set(audit.items.flatMap(e=>[e.seq,e.audit_seq]))
  const visible=new Map(journal.events.map(e=>[e.seq,e]))
  const count=n=>Number.isSafeInteger(n) && n>=0
  const standalone=journal.events.filter(e=>['RUN','ASK'].includes(e.kind) && !e.data.meeting_id).length
  let actions=calls.length+submitted.length+standalone
  const firstVisible=visible.size===journal.total?1:Math.min(...visible.keys())
  let limit=journal.version+1, before=asof, index=0
  for (const c of calls) {
    if (!exact(c,['seq','created_ms','source','close_ms','state','initial','submit_seq','runs','questions']) ||
        !Number.isSafeInteger(c.seq) || c.seq<=0 || c.seq>=limit || occupied.has(c.seq) ||
        !reportInstant(c.created_ms) || c.created_ms>before || !reportInstant(c.close_ms) ||
        c.close_ms%300000 || c.close_ms>c.created_ms || !['BYBIT','CSV'].includes(c.source) ||
        !['LONG','SHORT','WAIT'].includes(c.initial) || !count(c.runs) || !count(c.questions)) return false
    const local=visible.get(c.seq)
    // If the opening is still visible then all of its subsequent actions
    // are visible too. Recount by meeting ID, never by the shared close.
    if (c.seq>=firstVisible) {
      if (local?.kind!=='CONVENE' || local.created_ms!==c.created_ms || local.data.source!==c.source ||
          local.data.close_ms!==c.close_ms || local.data.rows?.COMMANDER?.decision!==c.initial) return false
      const linked=journal.events.filter(e=>e.data.meeting_id===local.data.meeting_id)
      if (linked.filter(e=>e.kind==='RUN').length!==c.runs || linked.filter(e=>e.kind==='ASK').length!==c.questions ||
          (linked.find(e=>e.kind==='SUBMIT')?.seq??null)!==c.submit_seq) return false
    }
    actions+=c.runs+c.questions
    if (actions>journal.total) return false
    let end=limit
    if (c.state==='SUBMITTED') {
      const item=submitted[index++]
      if (!item || item.seq!==c.submit_seq || item.seq>=limit || item.published_ms<c.created_ms ||
          item.published_ms>before || item.source!==c.source || item.close_ms!==c.close_ms) return false
      end=item.seq
    } else {
      const expired=c.source==='BYBIT' && asof>=c.close_ms+300000
      if (c.submit_seq!==null || c.state!==(limit<=journal.version?'REPLACED':expired?'EXPIRED':'OPEN')) return false
    }
    if (c.runs+c.questions>=end-c.seq) return false
    limit=c.seq
    before=c.created_ms
  }
  const active=calls[0]?.submit_seq===null?calls[0]:null
  return index===submitted.length && (active?journal.active?.source===active.source &&
    journal.active.close_ms===active.close_ms:journal.active===null) &&
    journal.events.filter(e=>e.kind==='CONVENE').every(e=>calls.some(c=>c.seq===e.seq))
}
function validHistory(result,journal) {
  if (!validReport(result,journal,'audit_history') || !exact(result.audit_history,['audit','asof_ms'])) return false
  const {audit,asof_ms:asof}=result.audit_history, recent=journal.audit
  if (!reportInstant(asof) || asof>=journal.session_expires*1000 ||
      !validAudit(audit,journal.version,true,sealedVersion(journal)) ||
      audit.total>journal.version || !['total','scored','pending','statistics'].every(k=>sameAudit(audit[k],recent[k])))
    return false
  const subjects=new Map(audit.items.map(e=>[e.seq,e])), windows=new Map()
  let scored=0, pending=0, latest=asof
  for (const [i,e] of audit.items.entries()) {
    const head=recent.items[i]
    // The same journal version may straddle a window close.
    if (head && !sameAudit(e,head.status==='PENDING' && e.status==='READY'?{...head,status:'READY'}:head)) return false
    if (!e.published_ms || e.published_ms>latest) return false
    latest=e.published_ms
    if (e.status==='INVALID') continue
    if (e.close_ms%300000 || !reportInstant(e.end_ms) ||
        (e.source==='CSV')!==(e.status==='ARCHIVE') ||
        (e.source==='BYBIT' && (e.published_ms>=e.close_ms+300000)!==(e.status==='LATE'))) return false
    if (e.status==='UNPINNED' && e.kind!=='SUBMIT') return false
    if (['PENDING','READY'].includes(e.status)) {
      if ((e.end_ms<=asof)!==(e.status==='READY')) return false
      pending++
    }
    if (e.status!=='SCORED') continue
    scored++
    const prior=subjects.get(e.prior_seq), revision=e.kind==='REVISE'
    if (e.recorded_ms>asof || subjects.has(e.audit_seq) || e.change_pct<=-100) return false
    if (revision || e.kind==='REVIEW') {
      if (!prior || !['RESEARCH','REVISE'].includes(prior.kind) || prior.source!==e.source ||
          (revision?prior.close_ms>=e.close_ms:prior.close_ms!==e.close_ms)) return false
    } else if (e.prior_seq!==null) return false
    const legacy=e.kind==='SUBMIT', members=legacy?names:researchers
    if (e.rows.some((row,j)=>row.agent!==members[j] || !row.reference ||
        (row.status!==(legacy?'COMPLETE':'OBSERVED') && row.direction!=='WAIT') ||
        (row.previous!==null)!==revision ||
        (revision && prior.status==='SCORED' && row.previous!==prior.rows[j].direction))) return false
    const observed=windows.get(e.start_ms)
    if (observed && (e.open!==observed.open || e.close!==observed.close)) return false
    windows.set(e.start_ms,e)
  }
  const starts=[...windows.keys()].sort((a,b)=>a-b)
  const overlaps=starts.filter((n,i)=>i && n<windows.get(starts[i-1]).end_ms).length
  return scored===audit.scored && pending===audit.pending &&
    windows.size===audit.statistics.windows && overlaps===audit.statistics.overlaps
}
const coverageReasons={
  ACTIVE:'종료 전 · 마지막 회차를 검토하고 회의를 종료하세요.',
  REPLACED:'종료 기록 없이 다음 회의가 시작됐습니다.',
  UNREVIEWED:'마지막 회차의 의장 검토 없이 종료했습니다.',
  ARCHIVE:'과거 CSV로 검토한 회의입니다.',
  LATE:'다음 봉이 마감된 뒤 검토가 게시됐습니다.'
}
function validArchive(result,journal) {
  const {coverage,...report}=result
  const doc=report.archive
  if (!validReport(report,journal,'archive') || !validCommittees(doc,journal) ||
      !Array.isArray(coverage) || coverage.length!==doc.total) return false
  // An audit can score multiple subjects. It cannot itself be an analysis,
  // review or closure. Compare the last round and its own review separately.
  const subjects=new Map(journal.audit.items.map(r=>[r.seq,r]))
  const oldest=journal.audit.total===subjects.size?1:journal.audit.items.at(-1)?.seq
  const used=new Set(subjects.keys()), receipts=new Set(journal.audit.items.map(r=>r.audit_seq))
  const seq=n=>Number.isSafeInteger(n) && n>0 && n<=journal.version
  function subject(id,kind,receipt) {
    const seen=subjects.get(id)
    if (id>=oldest && (!seen || seen.kind!==kind || (seen.audit_seq??null)!==receipt)) return false
    used.add(id)
    if (receipt===null) return true
    if (!seq(receipt) || receipt<=id) return false
    receipts.add(receipt)
    return true
  }
  let upper=journal.version+1, included=0
  for (const row of coverage) {
    if (!exact(row,['seq','round_seq','review_seq','finish_seq','state','round_audit_seq','review_audit_seq'])) return false
    const {seq:start,round_seq:round,review_seq:vote,finish_seq:end,state}=row
    if (!seq(start) || !seq(round) || start>round || round>=upper ||
        (start>=oldest && subjects.get(start)?.kind!=='RESEARCH') ||
        !subject(round,round===start?'RESEARCH':'REVISE',row.round_audit_seq)) return false
    used.add(start)
    if (vote===null) {
      if (row.review_audit_seq!==null) return false
    } else if (!seq(vote) || vote<=round || vote>=upper || !subject(vote,'REVIEW',row.review_audit_seq)) return false
    if (end===null) {
      if (state!==(upper===journal.version+1?'ACTIVE':'REPLACED')) return false
    } else {
      if (!seq(end) || end<=(vote??round) || end>=upper || used.has(end)) return false
      used.add(end)
      if (vote===null) {
        if (state!=='UNREVIEWED') return false
      } else if (state==='INCLUDED') {
        const item=doc.items[included++]
        if (item?.seq!==vote || item.initial_seq!==round || item.finish_seq!==end ||
            (item.assessment?.audit_seq??null)!==row.review_audit_seq) return false
      } else if (!['ARCHIVE','LATE'].includes(state) || row.review_audit_seq!==null ||
                 (subjects.has(vote) && subjects.get(vote).status!==state)) return false
    }
    upper=start
  }
  return included===doc.items.length && ![...receipts].some(n=>used.has(n))
}
function validCommittees(doc,journal,before=null) {
  const {version,audit}=journal
  if (!validCommitteeRows(doc,version,before,sealedVersion(journal)) || doc.asof_ms>=journal.session_expires*1000 ||
      doc.total<audit.items.filter(e=>e.kind==='RESEARCH' && (before===null || e.published_ms<=doc.asof_ms)).length ||
      doc.total>audit.total) return false
  const score=['audit_seq','recorded_ms','start_ms','end_ms','change_pct']
  const times=new Map(audit.items.filter(e=>e.status==='SCORED').map(e=>[e.audit_seq,e.recorded_ms]))
  for (const r of doc.items) {
    const a=r.assessment
    // A receipt shared with a recent submission has a single commit time,
    // even when this particular review is no longer on the first page.
    if (a && times.has(a.audit_seq) && times.get(a.audit_seq)!==a.recorded_ms) return false
    // Older reviews need not be in the desk's last 30 entries.
    const seen=audit.items.find(e=>e.seq===r.seq)
    // A score in today's journal may not have been published at this cutoff.
    const scored=seen?.status==='SCORED' && (before===null || seen.recorded_ms<=doc.asof_ms)
    if (seen && (seen.kind!=='REVIEW' || seen.source!=='BYBIT' || seen.close_ms!==r.close_ms ||
        seen.published_ms!==r.created_ms || seen.decision!==r.decision || scored!==(a!==null) ||
        (a && (seen.prior_seq!==r.initial_seq || seen.regime!==r.regime || score.some(k=>seen[k]!==a[k]))))) return false
  }
  return true
}

function validLibraryReport(result,journal) {
  if (!validReport(result,journal,'library') || !validCommittees(result.library?.archive,journal)) return false
  // A REVIEW has prices but deliberately no votes. Cross-check its ballot
  // against the corresponding RESEARCH or REVISE when that receipt is visible.
  return matchingBallots(result.library,journal)
}

function matchingBallots(library,journal) {
  return library.details.every((detail,i)=>{
    const item=library.archive.items[i]
    const entry=journal.audit.items.find(item=>item.seq===detail.seq)
    if (item.assessment && entry?.status==='SCORED' && (entry.open!==detail.opening || entry.close!==detail.closing)) return false
    const source=journal.audit.items.find(row=>row.seq===item.initial_seq)
    if (!source) return true
    if (!canRecall(source) || source.close_ms!==item.close_ms || source.published_ms>item.created_ms) return false
    return source.status!=='SCORED' || source.rows.every(({agent,status,direction})=>
      detail.opinions.some(row=>row.agent===agent && row.status===status && row.direction===direction))
  })
}

const canRecall=e=>['RESEARCH','REVISE'].includes(e.kind) && e.source==='BYBIT' &&
  ['PENDING','READY','SCORED'].includes(e.status)
function validRecall(result,journal,round) {
  return validReport(result,journal,'recall') && validCutoff(result.recall,journal,round)
}

function validBallots(result,journal,round) {
  const payload=result.recall_library
  if (!validReport(result,journal,'recall_library') || !exact(payload,['recall','details']) ||
      !validCutoff(payload.recall,journal,round)) return false
  const library={format:'SPACE_BAR_LIBRARY_V1',source:'BYBIT',symbol:'BTCUSDT',interval_ms:300000,
    paper_only:true,orders_enabled:false,used_for_book:false,archive:payload.recall.archive,details:payload.details}
  return validLibrary(library) && matchingBallots(library,journal)
}

function validCutoff(doc,journal,round) {
  if (!exact(doc,['format','asof_ms','round_seq','cutoff_ms','regime','memory_count','included','assessed','archive']) ||
      doc.format!=='SPACE_BAR_RECALL_V1' || !Number.isSafeInteger(round) || round<1 || round>journal.version ||
      doc.round_seq!==round || !code(regimes,doc.regime) ||
      !Number.isSafeInteger(doc.asof_ms) || doc.asof_ms>=journal.session_expires*1000 ||
      !Number.isSafeInteger(doc.cutoff_ms) || doc.cutoff_ms%300000!==0 || doc.cutoff_ms>doc.asof_ms ||
      !validCommittees(doc.archive,journal,round) || doc.archive.asof_ms!==doc.cutoff_ms-1 ||
      !Number.isSafeInteger(doc.memory_count) || doc.memory_count<0 || doc.memory_count>100 ||
      !Array.isArray(doc.included) || !Array.isArray(doc.assessed) ||
      doc.included.length+doc.assessed.length>doc.memory_count) return false
  const target=journal.audit.items.find(e=>e.seq===round)
  if (target && (!canRecall(target) || target.close_ms!==doc.cutoff_ms || target.published_ms>doc.asof_ms ||
      target.status==='SCORED' && target.regime!==doc.regime)) return false
  const known=journal.dialogue?.rounds.find(e=>e.seq===round)
  if (known && (known.source!=='BYBIT' || known.close_ms!==doc.cutoff_ms)) return false
  const included=new Set(doc.included), assessed=new Set(doc.assessed)
  const rows=doc.archive.items
  return sameAudit(doc.included,rows.filter(r=>included.has(r.seq)).map(r=>r.seq)) &&
    sameAudit(doc.assessed,rows.filter(r=>r.assessment && assessed.has(r.seq)).map(r=>r.seq))
}


const tradeCost=r=>r.fees+r.spread+r.slippage
// Gross is reconstructed from net plus costs. A flat round trip can leave a
// sub-cent residual. Use the same USDT tolerance as settlement reconciliation.
const tradeCause=r=>priceLoss(r)?'가격 하락 손실':r.net<0?'비용 손실':r.net>0?'비용 차감 후 이익':'손익 없음'
const signalGrades=['audit_seq','start_ms','end_ms','change_pct']
const reportInstant=n=>Number.isSafeInteger(n) && n>0 && n<=8640000000000000-kstOffset
function validSignal(r,journal,asof) {
  const interval=300000, grades=signalGrades, ms=reportInstant
  const seq=n=>Number.isSafeInteger(n) && n>0 && n<=journal.version
  const subject=journal.audit.items.find(e=>e.seq===r.submission)
  if (subject && (subject.kind!=='SUBMIT' || subject.source!=='BYBIT' || subject.decision!=='LONG' ||
      subject.close_ms!==r.signal_ms || (subject.status==='SCORED')!==(r.grade==='SCORED') ||
      (subject.status==='UNPINNED')!==(r.grade==='UNPINNED'))) return false
  if (r.grade==='UNPINNED') return grades.every(k=>r[k]===null)
  if (![r.start_ms,r.end_ms].every(ms) || r.start_ms!==r.signal_ms+interval ||
      r.end_ms!==r.start_ms+6*interval) return false
  if (r.grade==='SCORED') return seq(r.audit_seq) && r.audit_seq>r.submission && r.audit_seq!==r.sync_seq && r.audit_seq!==r.seq && r.audit_seq!==r.settled_seq &&
    r.end_ms<=asof && Number.isFinite(r.change_pct) && r.change_pct>-100 &&
    (!subject || grades.every(k=>subject[k]===r[k]))
  return r.audit_seq===null && r.change_pct===null && r.grade===(r.end_ms>asof?'PENDING':'READY')
}
function validPaperReport(result,journal,key) {
  if (!validReport(result,journal,key) || !validPaper(journal.paper,journal.version)) return false
  const doc=result[key]
  return exact(doc,['symbol','source','asof_ms','items']) && doc.symbol==='BTCUSDT' && doc.source==='BYBIT' &&
    reportInstant(doc.asof_ms) && doc.asof_ms<journal.session_expires*1000 && Array.isArray(doc.items)
}
function validTrades(result,journal) {
  if (!validPaperReport(result,journal,'trade_review')) return false
  const doc=result.trade_review, interval=300000, recent=journal.paper.closed, ms=reportInstant
  const seq=n=>Number.isSafeInteger(n) && n>0 && n<=journal.version
  if (doc.items.length>journal.audit.total || Math.min(30,doc.items.length)!==recent.length) return false
  const fields=['submission','signal_ms','opened_ms','closed_ms','reason','gross','net','fees','spread','slippage']
  const seen=new Set()
  return doc.items.every((r,i)=>{
    const prior=doc.items[i-1]
    if (!exact(r,[...fields,'sync_seq','created_ms','grade',...signalGrades]) ||
        !seq(r.submission) || !seq(r.sync_seq) || r.sync_seq<=r.submission || seen.has(r.submission) ||
        (prior && (r.sync_seq>=prior.sync_seq || r.created_ms>prior.created_ms || r.closed_ms>=prior.opened_ms)) ||
        ![r.signal_ms,r.opened_ms,r.closed_ms].every(n=>ms(n) && n%interval===0) ||
        r.opened_ms<r.signal_ms+2*interval || r.closed_ms<r.opened_ms+2*interval || !ms(r.created_ms) ||
        r.created_ms<r.closed_ms || r.created_ms>doc.asof_ms || !tradeReasons.includes(r.reason) ||
        ![r.fees,r.spread,r.slippage].every(n=>Number.isFinite(n) && n>=0) ||
        ![r.gross,r.net,tradeCost(r)].every(Number.isFinite) ||
        Math.abs(r.gross-tradeCost(r)-r.net)>Math.max(1e-8,Math.abs(r.net)*1e-12) ||
        (recent[i] && fields.some(k=>r[k]!==recent[i][k]))) return false
    seen.add(r.submission)
    return validSignal(r,journal,doc.asof_ms)
  })
}

// This is the buy as it was known before the meeting, never the current book.
function priorEntry(opinion,roundSeq) {
  const {entry_count:count,entry_last:r}=opinion.metrics
  const fields=['seq','submission','signal_ms','created_ms','mode','status','quantity','filled','remaining',
    'fees','reason','at_ms','event_seq','recorded_ms']
  if (opinion.agent!=='MEMORY' || opinion.source!=='BYBIT' || opinion.verifiable!==true || !exact(r,fields) ||
      ![count,r.seq,r.submission,r.event_seq].every(n=>Number.isSafeInteger(n) && n>0) ||
      count>r.seq || r.submission>=r.seq || r.seq>r.event_seq || r.event_seq>=roundSeq ||
      ![r.signal_ms,r.created_ms,r.at_ms,r.recorded_ms].every(reportInstant) ||
      r.signal_ms%300000 || r.created_ms<r.signal_ms || r.created_ms>=r.signal_ms+300000 ||
      r.at_ms<r.created_ms || r.at_ms>r.recorded_ms || r.at_ms>r.signal_ms+1200000 ||
      r.recorded_ms>=Math.min(opinion.asof_ms,opinion.close_ms) ||
      !['MARKET','LIMIT'].includes(r.mode) || !code(paperStatuses,r.status) ||
      ![r.quantity,r.filled,r.remaining,r.fees].every(n=>Number.isFinite(n) && n>=0) ||
      !r.quantity || r.filled>r.quantity || r.remaining>r.quantity ||
      Math.abs(r.filled+r.remaining-r.quantity)>1e-12*r.quantity ||
      (r.filled>0)!==(r.fees>0) || (r.filled && r.at_ms<r.signal_ms+600000) ||
      (r.status==='FILLED')!==(r.remaining===0) || (r.status==='FILLED')!==(r.filled===r.quantity)) return null
  if (r.status==='OPEN') return !r.filled && r.reason===null && r.at_ms===r.created_ms &&
    r.recorded_ms===r.created_ms && r.event_seq===r.seq?r:null
  if (r.event_seq===r.seq) return null
  if (['PARTIAL','SETTLE_FIRST'].includes(r.status) && r.at_ms>=r.signal_ms+1200000) return null
  if (r.status==='SETTLE_FIRST') {
    if (r.recorded_ms<Math.max(r.signal_ms+600000,r.at_ms+300000)) return null
    if (!r.filled) return r.reason===null && r.at_ms===r.created_ms?r:null
  }
  if (r.status==='CANCELLED') return r.reason!=='USER_EXIT' && cancelReasons.includes(r.reason)?r:null
  if (r.status==='EXPIRED') return r.reason==='TTL' && r.at_ms===r.signal_ms+1200000?r:null
  if (r.at_ms%300000 || r.at_ms<r.signal_ms+600000) return null
  if (r.status==='REJECTED') return ['EXPOSURE_REJECTED','DAILY_STOP','DRAWDOWN_HALT'].includes(r.reason)?r:null
  return r.filled>0 && r.reason===r.mode?r:null
}

function validOrders(result,journal) {
  if (!validPaperReport(result,journal,'order_review')) return false
  const {items,asof_ms:asof}=result.order_review, book=journal.paper
  const seq=n=>Number.isSafeInteger(n) && n>0 && n<=journal.version
  const fields=[...orderFields,'submission','signal_ms','exit_reason','settled_seq','grade',...signalGrades,'history']
  const shared=['submission','signal_ms','settled_seq','grade',...signalGrades]
  const history=[], closed=[]
  let buy=null, held=0, fees=0, pending=false, buys=0
  if (items.length>journal.version) return false
  // Rebuild quantities oldest first. A cancelled remainder never reverses previous fills.
  for (let i=items.length-1;i>=0;i--) {
    const r=items[i], prior=items[i+1]
    if (!exact(r,fields) || !seq(r.seq) || !seq(r.submission) || r.seq<=r.submission ||
        (r.settled_seq!==null && (!seq(r.settled_seq) || r.settled_seq<=r.seq)) ||
        !code(paperSides,r.side) || !code(paperStatuses,r.status) ||
        (prior && (r.seq<=prior.seq || r.created_ms<(prior.history.at(-1)?.at_ms??prior.created_ms))) ||
        ![r.created_ms,r.first_close_ms,r.expires_ms,r.signal_ms].every(reportInstant) ||
        r.created_ms>asof || r.first_close_ms!==(Math.floor(r.created_ms/300000)+2)*300000 ||
        r.expires_ms!==r.first_close_ms+600000 || !Number.isFinite(r.quantity) || r.quantity<=0 ||
        !Number.isFinite(r.remaining) || r.remaining<0 || r.remaining>r.quantity ||
        !validOrderHistory(r,asof) || !validSignal(r,journal,asof)) return false
    if (activeOrder(r)) {
      if (i || r.settled_seq!==null || !book.pending || orderFields.some(k=>r[k]!==book.pending[k])) return false
      pending=true
    }
    if (r.side==='BUY') {
      if (held || r.exit_reason!==null || r.signal_ms!==r.first_close_ms-600000 ||
          (r.limit!==null && !(Number.isFinite(r.limit) && r.limit>0)) ||
          (prior && (r.submission<=(prior.settled_seq??prior.seq) || r.signal_ms<=prior.signal_ms))) return false
      buy=r
      buys++
      held=totalOf(r,'quantity')
    } else {
      if (!buy || !held || !near(r.quantity,held) || shared.some(k=>buy[k]!==r[k]) ||
          r.limit!==null || !tradeReasons.includes(r.exit_reason)) return false
      held-=totalOf(r,'quantity')
      if (r.status==='FILLED') {
        if (!r.settled_seq || !near(held,0)) return false
        held=0
        closed.push({submission:r.submission,signal_ms:r.signal_ms,reason:r.exit_reason,
          opened_ms:buy.history[0].at_ms,closed_ms:r.history.at(-1).at_ms})
      }
    }
    if (r.settled_seq && !held && !(r.side==='SELL' && r.status==='FILLED')) return false
    history.push(...r.history)
    fees+=totalOf(r,'fee')
  }
  history.reverse()
  closed.reverse()
  return buys<=journal.audit.total && pending===!!book.pending && (!held || !buy.settled_seq) &&
    near(held,book.quantity) && near(fees,book.fees) &&
    book.history.length===Math.min(30,history.length) &&
    book.history.every((h,i)=>historyFields.every(k=>h[k]===history[i][k])) &&
    book.closed.length===Math.min(30,closed.length) &&
    book.closed.every((c,i)=>Object.keys(closed[i]).every(k=>c[k]===closed[i][k]))
}

function verifiedOutcomes(result,journal) {
  if (!validReport(result,journal,'outcomes')) return null
  const {outcomes:doc,...envelope}=result
  if (!exact(doc,['format','asof_ms','audit','orders','settlements','items']) ||
      doc.format!=='SPACE_BAR_OUTCOMES_V1') return null
  const {asof_ms,audit}=doc
  if (!validHistory({...envelope,audit_history:{asof_ms,audit}},journal) ||
      audit.items.some(r=>r.status==='INVALID')) return null
  // Validate every order and settlement against full history, including
  // submissions outside the recent 30 rows shown in the live desk.
  const all={...journal,audit}, source={symbol:'BTCUSDT',source:'BYBIT',asof_ms}
  if (!validOrders({...envelope,order_review:{...source,items:doc.orders}},all) ||
      !validTrades({...envelope,trade_review:{...source,items:doc.settlements}},all)) return null
  const rows=linkOutcomes(doc,{exact,activeOrder,near,totalOf,realized:journal.paper.realized})
  return rows?.every(r=>!r.signal.paper_buy_seq || r.signal.paper_buy_seq===r.buy_seq)?rows:null
}

// At the 30-row cap, even an omitted cancellation can leave quantities and
// fees unchanged. Verify against the full journal, including at exactly 30.
export async function verifiedPaperHistory(result,journal,{orders,signal,active,close}) {
  const validate=orders?validOrders:validTrades
  if (!active() || signal.aborted || !validate(result,journal)) return false
  const recent=orders?journal.paper.history:journal.paper.closed
  if (recent.length<30) return true
  const doc=orders?result.order_review:result.trade_review
  const response=await fetch('/api/desk',{method:'POST',cache:'no-store',signal,
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({action:'outcomes',owner:journal.owner,expected:journal.version})})
  if (!active() || signal.aborted) return false
  if (response.status===401 || response.status===403) close()
  if (!response.ok) return false
  const full=await response.json()
  if (!active() || signal.aborted || !verifiedOutcomes(full,journal) ||
      full.outcomes.asof_ms<doc.asof_ms) return false
  // Both receipts have passed validSignal at their own server times. Only
  // the window closing can change a grade without a new journal version.
  const expected=doc.items.map(r=>r.grade==='PENDING' && doc.asof_ms<r.end_ms &&
    r.end_ms<=full.outcomes.asof_ms?{...r,grade:'READY'}:r)
  return sameAudit(expected,orders?full.outcomes.orders:full.outcomes.settlements)
}

const archiveScope='진행 중인 회의, 마지막 검토 없이 종료한 회의, 과거 CSV와 늦게 게시한 검토는 제외합니다. 기록 검증에 실패하면 파일 전체를 저장하지 않습니다.'
const archiveStates={scored:'평가 완료',due:'평가 확인 필요',pending:'마감 대기'}
const recallStates={...archiveStates,due:'마감 후 미저장'}
// Eligible reviews are published within their close slot. Skip that slot and
// wait for six full bars. Reaching the boundary does not prove price coverage.
const archiveEnd=row=>row.close_ms+7*300000
function archiveCoverage(doc,labels=archiveStates) {
  const counts={scored:0,due:0,pending:0}
  for (const row of doc.items) counts[archiveState(row,doc.asof_ms)]++
  return Object.keys(counts).map(k=>labels[k]+' '+counts[k]+'건').join(' · ')
}
// Only the archived prefix ends immediately before the selected cutoff.
// A current price check cannot explain a missing score in this older snapshot.
const recallState=(doc,r)=>archiveState(r,doc.archive.asof_ms)
function recallCoverage(doc) {
  const note=doc.archive.items.some(r=>recallState(doc,r)==='due')?' · 미저장 사유는 당시 기록으로 확인할 수 없습니다.':''
  return '당시 전체 · '+archiveCoverage(doc.archive,recallStates)+note
}
const recallEnd=(doc,r)=>recallState(doc,r)==='pending'?'평가 구간 종료 예정 ':'평가 구간 종료 '
function recallLabel(doc,r) {
  return doc.included.includes(r.seq)?'당시 입력 포함':'당시 입력 제외'
}
function recallScore(doc,r) {
  if (!r.assessment) return '당시 평가 없음 · '+recallStates[recallState(doc,r)]
  if (!doc.assessed.includes(r.seq)) return '이 평가는 당시 입력에서 제외'
  return doc.included.includes(r.seq)?'평가도 당시 입력에 포함':'평가만 당시 입력에 포함'
}
function archiveText(doc,recall=null,selection=null) {
  const at=reportTime
  const count=doc.items.length
  const scope=recall?'분석 기준 시점 이전':'내 계정 전 기간'
  const lines=['SPACE BAR · 15인 종료 회의 보관본','Bybit BTCUSDT · 5분봉 · '+scope+' · 최근 종료순',
    '조회 기준 '+at(doc.asof_ms),'전체 회의 '+doc.total+'건 · 수록 '+count+'건 · 제외 '+(doc.total-count)+'건',
    archiveScope,'재분석한 회의는 마지막 검토만 수록합니다. 원본 번호는 해당 회차의 독립 분석 기록입니다.',
    '검토 게시 다음 5분 경계부터 6개 확정봉의 첫 시가와 마지막 종가를 비교합니다.',
    '가격 변화는 매매 손익이나 예측 적중을 뜻하지 않습니다. 평가 없음은 이 검토에 연결된 평가가 없다는 뜻입니다.',
    '개인 보관용 평문입니다. 발언 원문과 계정 정보는 제외했습니다. 이 파일로 기록이나 접근 권한을 복원할 수 없습니다.']
  if (recall) lines.unshift('분석 #'+recall.round_seq+' · '+regimes[recall.regime]+' · '+at(recall.cutoff_ms)+' 직전',
    '당시 기억 자료 총 '+recall.memory_count+'행 · 종료 회의 '+recall.included.length+'건 포함 · 연결 평가 '+recall.assessed.length+'건 포함',
    recallCoverage(recall),'기준 시점 전에 확인된 기록을 대조합니다. 원본 입력과 판단은 변경하지 않습니다.')
  else {
    lines.push('전체 수록 기준 · '+archiveCoverage(doc),'평가 확인 필요는 구간이 끝났으나 평가가 없는 상태입니다. 시세 검증이 필요합니다.')
    if (selection) {
      const {state,purpose,rows}=selection
      lines.push('저장 조건 · '+(state==='all'?'전체 상태':archiveStates[state])+' · '+
        (purpose==='all'?'전체 목적':purpose==='unassigned'?'목적 미지정':purposes[purpose][0]),
        '조건 일치 '+rows.length+'건 · 다른 수록 회의 '+(count-rows.length)+'건은 이 파일에서 제외했습니다.')
    } else lines.push('필터와 관계없이 수록된 전체 회의를 저장했습니다.')
  }
  for (const r of selection?.rows??doc.items) {
    lines.push('', '원본 #'+r.initial_seq+' · 검토 #'+r.seq+' · 종료 #'+r.finish_seq,
      purposeLabel(r),
      '결론 · '+conclusions[r.decision]+' · '+regimes[r.regime]+' · SHIELD 거부권 '+(r.shield_veto?'발동':'미발동'),
      '기준 봉 마감 '+at(r.close_ms),'검토 게시 '+at(r.created_ms),'회의 종료 '+at(r.finished_ms))
    if (recall) lines.push(recallLabel(recall,r)+' · '+recallScore(recall,r))
    else lines.push('조회 시점 · '+archiveStates[archiveState(r,doc.asof_ms)])
    const a=r.assessment
    if (!a) {
      if (!recall) lines.push('평가 없음')
      lines.push((recall?recallEnd(recall,r):'평가 구간 종료 ')+at(archiveEnd(r)))
      continue
    }
    const delta=a.change_pct
    lines.push('평가 #'+a.audit_seq+' · 기록 '+at(a.recorded_ms),
      '평가 시작 '+at(a.start_ms),'평가 종료 '+at(a.end_ms),
      '6개 확정봉 가격 변화 '+(delta>0?'+':'')+delta+'%')
  }
  return lines.join('\r\n')+'\r\n'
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

function validDialogue(dialogue,team,version) {
  const seq=n=>Number.isSafeInteger(n) && n>0 && n<=version
  const instant=n=>Number.isSafeInteger(n) && n>0 && n<=8640000000000000
  const market=row=>['CSV','BYBIT'].includes(row.source) && instant(row.close_ms)
  const list=(rows,max)=>Array.isArray(rows) && rows.length<=max
  const string=s=>typeof s==='string' && s.length>0
  if (!dialogue || !channels.every(code=>{
    const c=dialogue.channels?.[code]
    return string(c?.label) && list(c.members,15) && c.members.length>0 && new Set(c.members).size===c.members.length &&
      c.members.every(name=>researchers.includes(name)) && (code!=='ORG' || c.members.length===15)
  })) return false
  const {rounds,items}=dialogue
  if (!list(rounds,12) || !list(items,12) || rounds[0]?.seq!==team?.seq ||
      !rounds.every((r,i)=>r && seq(r.seq) && (!i || r.seq<rounds[i-1].seq) && market(r) &&
        Number.isInteger(r.round) && r.round>=1 && r.round<=maxRounds &&
        Number.isInteger(r.remaining) && r.remaining>=0 && r.remaining<=12)) return false
  if (rounds.length && (rounds[0].round!==team.round || rounds[0].source!==team.source ||
      rounds[0].close_ms!==team.close_ms)) return false
  return items.every((m,i)=>{
    if (!m || !seq(m.seq) || i && m.seq<=items[i-1].seq || !instant(m.created_ms) || !market(m) ||
        !seq(m.round_seq) || m.seq<=m.round_seq || !Object.hasOwn(prompts,m.task) || !string(m.question) ||
        !Number.isInteger(m.depth) || m.depth<0 || m.depth>3 || (m.depth===0?m.reply_seq!==0:
          !seq(m.reply_seq) || m.reply_seq>=m.seq || m.reply_seq<=m.round_seq)) return false
    const target=channels.includes(m.agent)?dialogue.channels[m.agent].members:
      researchers.includes(m.agent)?[m.agent]:null
    const round=rounds.find(r=>r.seq===m.round_seq)
    if (!round || m.source!==round.source || m.close_ms!==round.close_ms) return false
    const parent=items.find(x=>x?.seq===m.reply_seq)
    if (parent && (parent.round_seq!==m.round_seq || parent.agent!==m.agent || parent.depth+1!==m.depth)) return false
    return target && list(m.replies,15) && m.replies.length===target.length &&
      m.replies.every((r,index)=>
        r && target[index]===r.agent && string(r.answer) && string(r.reference) &&
        Object.hasOwn(findings,r.status) && Object.hasOwn(checks,r.verification) &&
        (m.task==='VERIFY' ? r.verification!=='NONE' : r.verification==='NONE') &&
        (m.round_seq!==team?.seq || team.opinions.some(o=>o.agent===r.agent &&
          o.opinion_id===r.reference && o.status===r.status)))
  })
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

// A source receipt describes what was passed to a role, not what it proved.
// Keep this optional view independent of current feeds and of risk controls.
function evidenceFor(team,feed='') {
  let doc=team.evidence
  const hash=s=>typeof s==='string' && /^[0-9a-f]{64}$/.test(s)
  const map=v=>v && typeof v==='object' && !Array.isArray(v)
  if (!exact(doc,['round_seq','frame_id','asof_ms','inputs']) || doc.round_seq!==team.seq ||
      !hash(doc.frame_id) || !reportInstant(doc.asof_ms) || doc.asof_ms<team.close_ms ||
      !map(doc.inputs) || !Object.hasOwn(doc.inputs,'bars')) return null
  // The full table requires every link. Independent cards still check their
  // own receipts when an unrelated optional block or ECB link is lost.
  const omit=feed?['onchain','fx','ecb_policy','broad_dollar'].filter(k=>k!==feed):[]
  if (omit.some(k=>Object.hasOwn(doc.inputs,k))) {
    const inputs=Object.fromEntries(Object.entries(doc.inputs).filter(([k])=>!omit.includes(k)))
    doc={...doc,inputs}
  }
  for (const [key,r] of Object.entries(doc.inputs)) {
    if (!code(inputRoles,key) || !exact(r,['id','count','label','status']) || !hash(r.id) ||
        !Number.isSafeInteger(r.count) || r.count<0 || !code(inputStates,r.status) ||
        (r.count===0)!==['EMPTY','UNAVAILABLE'].includes(r.status) ||
        typeof r.label!=='string' || r.label.length>600 || Array.from(r.label).length>300 ||
        !/[가-힣]/u.test(r.label) || /[\p{C}\p{Zl}\p{Zp}<>]|:\/\/|[a-f0-9]{64}/iu.test(r.label)) return null
  }
  const seen=new Set()
  for (const r of team.opinions) {
    const keys=Object.keys(doc.inputs).filter(k=>inputRoles[k].includes(r.agent))
    // A missing or malformed optional ID invalidates that card and the full
    // table, not other feeds. Only its designated role may omit that link.
    const optional=omit.filter(k=>inputRoles[k].includes(r.agent))
    const separate=optional.filter(k=>Object.hasOwn(r.input_ids??{},k))
    const detached=separate.length || optional.some(k=>Object.hasOwn(team.evidence.inputs,k))
    if (r.frame_id!==doc.frame_id || r.asof_ms!==doc.asof_ms || !hash(r.opinion_id) || seen.has(r.opinion_id) ||
        r.verifiable!==['OBSERVED','PARTIAL'].includes(r.status) || r.verifiable!==!!r.evidence.length ||
        (r.status!=='OBSERVED' && (!r.missing.length || r.direction!=='WAIT')) ||
        (r.verifiable && !keys.length && !detached) || !exact(r.input_ids,[...keys,...separate]) ||
        !keys.every(k=>doc.inputs[k].id===r.input_ids[k])) return null
    seen.add(r.opinion_id)
  }
  return doc
}

const pick=(item,keys)=>Object.fromEntries(keys.filter(k=>Object.hasOwn(item,k)).map(k=>[k,item[k]]))
const comparisons=['ETHUSDT','SOLUSDT']
const feedLabels={READY:'수신 완료',WAITING:'수신 대기',COLLECTING:'수집 중',RATE_LIMIT:'요청 제한',
  FAILED:'연결 실패',INVALID:'검증 실패',EXPIRED:'자료 만료',EMPTY:'표본 없음'}
const revisions={EMPTY:'표시 없음',FLAGGED:'수정 표시',UNKNOWN:'확인 불가'}
const rateKeys=['source','effective_date','received_ms','effr_pct','sofr_pct','target_low_pct','target_high_pct',
  'effr_revision','sofr_revision','spread_bps']
const curveReceiptKeys=['source','date','updated_ms','received_ms','two_pct','ten_pct']
const treasuryKeys=[...curveReceiptKeys,'slope_bps']
const blsSeries={cpi:'CPI-U',empsit:'고용'}
const blsTimes={embargo_ms:'공개 가능',received_ms:'서버 수신',scheduled_ms:'다음 발표 예정'}
const printKeys=['source','symbol','received_ms','provider_ms','first_ms','last_ms','count','volume_btc']
const confirmationKeys=['confirm_provider_ms','confirm_received_ms']
const printRoles={WHALE:['median_btc','p99_btc','max_btc'],FLOW:['buy_count','buy_btc','sell_count','sell_btc']}
const depthKeys=['source','symbol','snapshot_ms','provider_ms','received_ms','levels','best_bid','best_ask',
  'spread','spread_bps','bid_btc','ask_btc','imbalance_pct']
const perpKeys=['source','symbol','provider_ms','received_ms','next_funding_ms','interval_hours',
  'mark_price','index_price','oi_btc','oi_value_usdt','funding_rate','funding_cap','funding_pct','basis_bps']
const oiChangeKeys=['previous_seq','close_ms','asof_ms','created_ms','provider_ms','received_ms',
  'oi_btc','elapsed_ms','delta_btc','delta_pct']
const baseKeys={NOVA:['macro_clusters','inflation','monetary_policy'],WHALE:[],
  FLOW:['close','volume','prior_mean20','volume_ratio','body_pct']}

// Use civil dates for release calendars, including across daylight saving.
function civilDays(timeZone,...times) {
  const calendar=new Intl.DateTimeFormat('en-US',{timeZone,year:'numeric',month:'2-digit',day:'2-digit'})
  return times.map(ms=>{
    const fields=Object.fromEntries(calendar.formatToParts(ms).map(p=>[p.type,p.value]))
    return Date.UTC(+fields.year,+fields.month-1,+fields.day)
  })
}
function civilDay(day) {
  if (typeof day!=='string' || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return NaN
  const stamp=Date.parse(day)
  return Number.isFinite(stamp) && new Date(stamp).toISOString().slice(0,10)===day?stamp:NaN
}
// Current feed diagnostic only. A saved NOVA result and its answers must
// always come from the selected round, never from this dashboard receipt.
function rateDateGap({macro,close_ms:close,rate_gap:gap},asof) {
  if (macro!=='INVALID' || !exact(gap,['source','status','received_ms','effr_date','sofr_date']) ||
      gap.source!=='NYFED' || gap.status!=='DATE_MISMATCH' || gap.effr_date===gap.sofr_date ||
      typeof asof!=='string' || !/(?:Z|[+-]\d\d:\d\d)$/.test(asof)) return null
  const cutoff=Date.parse(asof), received=gap.received_ms
  if (![close,received,cutoff].every(flowTime) || close%300000 || received<close ||
      received>cutoff || cutoff>=close+300000) return null
  try {
    const dates=civilDays('America/New_York',received,cutoff)
    for (const day of [gap.effr_date,gap.sofr_date]) {
      const stamp=civilDay(day)
      if (!dates.every(date=>date-stamp>=86400000 && date-stamp<=5*86400000)) return null
    }
    return gap
  } catch {return null} // A missing time-zone database cannot establish either date.
}

// Only signed-off aggregate fields belong in a report. Keep the provider's
// rows, trade identifiers and any additional payload out of the UI and JSON.
function sourceMetrics(team,opinion) {
  const {agent,source,close_ms,asof_ms,metrics:m}=opinion
  if (source!=='BYBIT' || asof_ms<close_ms || asof_ms>=close_ms+300000) return {}
  const instant=n=>Number.isSafeInteger(n) && n>0 && n<=asof_ms && n<8640000000000000-32400000
  const flag=k=>typeof k==='string' && Object.hasOwn(revisions,k)
  if (agent==='NOVA' && m.source==='NYFED' && instant(m.received_ms) && asof_ms-m.received_ms<=7200000 &&
      typeof m.effective_date==='string' && /^\d{4}-\d{2}-\d{2}$/.test(m.effective_date) &&
      Date.parse(m.effective_date)<m.received_ms &&
      [m.effr_pct,m.sofr_pct,m.spread_bps,m.target_low_pct,m.target_high_pct].every(Number.isFinite) &&
      Math.abs((m.sofr_pct-m.effr_pct)*100-m.spread_bps)<1e-8 && m.target_low_pct<=m.target_high_pct &&
      flag(m.effr_revision) && flag(m.sofr_revision))
    return pick(m,rateKeys)
  const p=m.prints
  if (!Object.hasOwn(printRoles,agent) || !p || p.source!=='BYBIT' || p.symbol!=='BTCUSDT' ||
      ![close_ms,asof_ms,p.received_ms,p.provider_ms,p.first_ms,p.last_ms].every(flowTime) || close_ms%300000 ||
      p.first_ms<close_ms-300000 || p.first_ms>p.last_ms || p.last_ms>=close_ms ||
      (p.count===1 && p.first_ms!==p.last_ms) ||
      p.last_ms>p.provider_ms || p.provider_ms>p.received_ms || p.received_ms>asof_ms ||
      !Number.isSafeInteger(p.count) || p.count<1 || p.count>1000 || !printVolume(p.count,p.volume_btc) ||
      !printRoles[agent].every(k=>Number.isFinite(p[k]) && p[k]>=0)) return {}
  const early=confirmationKeys.some(k=>Object.hasOwn(p,k))
  const keys=[...printKeys,...printRoles[agent],...(early?confirmationKeys:[])]
  if (!exact(p,keys)) return {}
  if (early) {
    if (![p.confirm_provider_ms,p.confirm_received_ms].every(flowTime) || p.received_ms>=close_ms ||
        p.confirm_provider_ms<close_ms || p.confirm_provider_ms>p.confirm_received_ms ||
        p.confirm_received_ms>asof_ms) return {}
  } else if (p.provider_ms<close_ms) return {}
  // A pre-close sample must be linked to that saved round, even on reload.
  // Only ordinary post-close samples can predate the evidence projection.
  if (early || Object.hasOwn(team,'evidence')) {
    const receipt=evidenceFor(team,'trades')?.inputs.trades
    if (receipt?.status!=='PARTIAL' || receipt.count!==p.count || receipt.id!==opinion.input_ids?.trades ||
        receipt.label.includes('마감 전 수신')!==early || opinion.market_status!=='CURRENT' ||
        opinion.status!=='PARTIAL' || opinion.family!=='VOLUME' || opinion.direction!=='WAIT') return {}
  }
  if (agent==='WHALE' && (p.count<100 || p.median_btc<1e-12 || p.median_btc>p.p99_btc ||
      p.p99_btc>p.max_btc || p.max_btc>1e12 || p.max_btc>p.volume_btc)) return {}
  if (agent==='FLOW' && (!printVolume(p.buy_count,p.buy_btc) || !printVolume(p.sell_count,p.sell_btc) ||
      p.buy_count+p.sell_count!==p.count || !flowAgrees(p.volume_btc,p.buy_btc+p.sell_btc))) return {}
  return {prints:pick(p,keys)}
}
// Miner timestamps are not ordered clocks. Use the links and heights of
// this meeting's six blocks. Only the aggregate enters the downloaded report.
function chainMetrics(team,opinion) {
  const {close_ms,asof_ms,metrics:{onchain:d,prints}}=opinion
  if (opinion.agent!=='WHALE' || !exact(d,['source','received_ms','blocks']) || d.source!=='MEMPOOL' ||
      opinion.source!=='BYBIT' || opinion.symbol!=='BTCUSDT' || opinion.market_status!=='CURRENT' ||
      opinion.status!=='PARTIAL' || opinion.direction!=='WAIT' || opinion.family!==(prints?'VOLUME':'ONCHAIN') ||
      ![close_ms,asof_ms,d.received_ms].every(flowTime) || close_ms%300000 || d.received_ms<close_ms ||
      d.received_ms>asof_ms || asof_ms>=close_ms+300000 || !Array.isArray(d.blocks) || d.blocks.length!==6) return {}
  const doc=evidenceFor(team,'onchain')
  if (!readyInput(doc,opinion,'onchain',6)) return {}
  const keys=['height','id','previous','timestamp_ms','tx_count','weight','fees_sat','output_sat']
  const id=s=>typeof s==='string' && /^[0-9a-f]{64}$/.test(s) && !/^0+$/.test(s)
  const within=(n,low,high)=>Number.isSafeInteger(n) && n>=low && n<=high
  const seen=new Set(), totals={tx_count:0,fees_sat:0,output_sat:0}
  for (const [i,b] of d.blocks.entries()) {
    const newer=d.blocks[i-1]
    if (!exact(b,keys) || !id(b.id) || !id(b.previous) || seen.has(b.id) ||
        !within(b.height,1,2**31-1) || !within(b.tx_count,1,20000) || !within(b.weight,324+240*b.tx_count,4000000) ||
        !within(b.fees_sat,0,21000000*1e8) || !within(b.output_sat,0,Number.MAX_SAFE_INTEGER) ||
        !flowTime(b.timestamp_ms) || b.timestamp_ms%1000 || b.timestamp_ms>d.received_ms ||
        asof_ms-b.timestamp_ms>(i?24:2)*3600000 ||
        (i && (newer.height!==b.height+1 || newer.previous!==b.id))) return {}
    seen.add(b.id)
    if (seen.has(b.previous)) return {}
    for (const key of Object.keys(totals)) totals[key]+=b[key]
  }
  if (!Object.values(totals).every(Number.isSafeInteger)) return {}
  const first_height=d.blocks[5].height, last_height=d.blocks[0].height
  const label='mempool.space BTC · 블록 '+first_height+'~'+last_height
  const fact=label+' · 거래 '+totals.tx_count.toLocaleString('en-US')+'건(채굴 보상 거래 포함) · 수수료 '+
    totals.fees_sat.toLocaleString('en-US')+' sat · 출력액 '+totals.output_sat.toLocaleString('en-US')+
    ' sat · 서버 수신 '+reportClock(d.received_ms+kstOffset)+' KST'
  const challenge='출력액에는 거스름돈이 포함될 수 있습니다. 순이체액이나 거래소 순유입, 특정 투자자의 의도를 확인할 수 없습니다.'
  const scope='한 공급원의 수신 당시 블록 6개이며 5분간의 거래량이나 확정된 송금 기록으로 해석할 수 없습니다.'
  const recheck='블록 연결이 바뀌거나 표본이 만료되면 새로 수집해 검토합니다.'
  if (!exact(opinion.metrics,prints?['prints','onchain']:['onchain']) ||
      doc.inputs.onchain.label!==label || opinion.evidence.length!==(prints?2:1) ||
      opinion.evidence.at(-1)!==fact || !Array.isArray(opinion.counter) || opinion.counter.at(-1)!==challenge ||
      typeof opinion.uncertainty!=='string' || !opinion.uncertainty.endsWith(scope) ||
      !Array.isArray(opinion.invalid_if) || opinion.invalid_if.at(-1)!==recheck) return {}
  return {onchain:{source:d.source,received_ms:d.received_ms,first_height,last_height,...totals}}
}
function printVolume(count,volume) {
  return Number.isSafeInteger(count) && count>=0 && Number.isFinite(volume) &&
    volume>=count/1e12 && volume<=count*1e12
}
// Each snapshot belongs to a saved round, independently of current coverage.
const flowTime=t=>Number.isSafeInteger(t) && t>=1e12 && t<1e13
function readyInput(doc,opinion,key,count) {
  const receipt=doc?.inputs?.[key]
  return receipt?.status==='READY' && receipt.count===count && typeof receipt.id==='string' &&
    /^[a-f0-9]{64}$/.test(receipt.id) && receipt.id===opinion.input_ids?.[key]
}
const curveUnits=n=>Math.round(n*1e6)
const validYields=d=>[d.two_pct,d.ten_pct].every(n=>Number.isFinite(n) && n>-100 && n<=100 && curveUnits(n)/1e6===n)

// A separate, same-candle lookup can explain a missing month. Never attach
// this quote to the NOVA opinion, its citations or a saved meeting.
function previousCurve({close_ms:close,treasury_history:d},asof) {
  if (!exact(d,curveReceiptKeys) || d.source!=='UST' || !validYields(d) ||
      typeof asof!=='string' || !/(?:Z|[+-]\d\d:\d\d)$/.test(asof)) return null
  const cutoff=Date.parse(asof), day=civilDay(d.date)
  if (![close,d.updated_ms,d.received_ms,cutoff].every(flowTime) || close%300000 ||
      d.updated_ms>d.received_ms || d.received_ms<close || d.received_ms>cutoff ||
      cutoff>=close+300000 || !Number.isFinite(day)) return null
  try {
    const [updated,...dates]=civilDays('America/New_York',d.updated_ms,d.received_ms,cutoff)
    // Within five days, a different month can only be the preceding one.
    if (day<=updated && dates.every(t=>t>day && t-day<=5*86400000 &&
        new Date(t).getUTCMonth()!==new Date(day).getUTCMonth())) return d
  } catch {return null}
  return null
}
function treasuryMetrics(team,opinion) {
  const d=opinion.metrics.treasury, {close_ms,asof_ms}=opinion
  if (opinion.agent!=='NOVA' || !exact(d,treasuryKeys) || d.source!=='UST' ||
      opinion.source!=='BYBIT' || opinion.symbol!=='BTCUSDT' || opinion.market_status!=='CURRENT' ||
      opinion.status!=='PARTIAL' || opinion.direction!=='WAIT' || opinion.family!=='MACRO' ||
      ![close_ms,asof_ms,d.updated_ms,d.received_ms].every(flowTime) || close_ms%300000 ||
      asof_ms<close_ms || asof_ms>=close_ms+300000 || d.updated_ms>d.received_ms ||
      d.received_ms>asof_ms || asof_ms-d.received_ms>7200000) return {}
  const day=civilDay(d.date)
  if (!Number.isFinite(day)) return {}
  const doc=evidenceFor(team,'treasury')
  if (!readyInput(doc,opinion,'treasury',2) ||
      doc.inputs.treasury.label!=='미국 재무부 · 2년물·10년물 · 기준일 '+d.date) return {}
  try {
    const [updated,...dates]=civilDays('America/New_York',d.updated_ms,d.received_ms,asof_ms)
    if (day>updated || !dates.every(t=>t>=day && t-day<=5*86400000 &&
        new Date(t).toISOString().slice(0,7)===d.date.slice(0,7))) return {}
  } catch {return {}}
  // The Treasury feed quotes at most six decimals in percent. Subtract
  // those integers first to avoid rounding a small inversion to zero.
  if (!validYields(d) || d.slope_bps!==(curveUnits(d.ten_pct)-curveUnits(d.two_pct))/1e4) return {}
  return {treasury:pick(d,treasuryKeys)}
}
// Both rates are per euro. Keep the unrounded fractions until the final
// four-decimal display and round ties away from zero, as in the meeting.
function fxRates(d) {
  const units=s=>{
    const [whole,fraction='']=s.split('.')
    return BigInt(whole+fraction.padEnd(6,'0'))
  }
  const format=(n,den,signed=false)=>{
    const digits=String(((n<0?-n:n)*BigInt(10000)+den/BigInt(2))/den).padStart(5,'0')
    return (n<0?'-':signed?'+':'')+digits.slice(0,-4)+'.'+digits.slice(-4)
  }
  const [old,now]=[d.previous,d.current].map(r=>[units(r.krw),units(r.usd)])
  const before=old[0]*now[1], after=now[0]*old[1]
  return {previous:format(...old),current:format(...now),change:format((after-before)*BigInt(100),before,true)+'%'}
}
function macroReceipt(team,opinion,key,series) {
  const d=opinion.metrics[key], {close_ms,asof_ms}=opinion
  const dollar=key==='broad_dollar', keys=['provider','received_ms','previous','current']
  if (dollar) keys.push('series')
  if (opinion.agent!=='NOVA' || !exact(d,keys) ||
      (dollar?d.provider!=='FRED' || d.series!=='DTWEXBGS':d.provider!=='ECB') ||
      opinion.source!=='BYBIT' || opinion.symbol!=='BTCUSDT' || opinion.market_status!=='CURRENT' ||
      opinion.status!=='PARTIAL' || opinion.direction!=='WAIT' || opinion.family!=='MACRO' ||
      ![close_ms,asof_ms,d.received_ms].every(flowTime) || close_ms%300000 ||
      asof_ms<close_ms || asof_ms>=close_ms+300000 || d.received_ms>asof_ms ||
      asof_ms-d.received_ms>7200000 || ![d.previous,d.current].every(r=>Number.isFinite(civilDay(r?.date)))) return null
  const doc=evidenceFor(team,key)
  const label=dollar?dollarLabel(d):'유럽중앙은행 · '+series+' · '+d.previous.date+' → '+d.current.date
  if (!readyInput(doc,opinion,key,2) || doc.inputs[key].label!==label) return null
  return d
}
// NOVA appends H.10, ECB policy, FX, BLS, then Treasury. Match each passage
// against its saved position even when another feed loses its receipt.
// Both BLS releases share one counterargument.
function macroEvidence(opinion,key,facts,challenge,limit,recheck) {
  const {metrics,evidence,counter,summary,uncertainty,invalid_if}=opinion
  const has=k=>Object.hasOwn(metrics,k)
  const bls=Object.keys(blsSeries).filter(has).length, curve=Number(has('treasury'))
  const laterECB=Number(key==='broad_dollar' && has('ecb_policy'))+Number(key!=='fx' && has('fx'))
  const start=evidence.length-facts.length-3*laterECB-2*(bls+curve)
  const laterCounters=laterECB+Number(bls>0)+curve
  const primary=!laterCounters && !has('spread_bps')
  if (start<0 || !facts.every((line,i)=>evidence[start+i]===line) ||
      !Array.isArray(counter) || counter[counter.length-1-laterCounters]!==challenge ||
      (primary && summary!==facts[1]) || typeof uncertainty!=='string' || !uncertainty.includes(limit) ||
      !Array.isArray(invalid_if) || !invalid_if.includes(recheck)) return {}
  return {[key]:metrics[key]}
}
// H.10 reports daily observations on a weekly schedule. Keep both dates
// separate from the receiving server's clock, including during replay.
const dollarLabel=d=>'연준 H.10 · FRED DTWEXBGS · '+d.previous.date+' → '+d.current.date
function dollarChange(d) {
  // Both published levels have exactly four decimals. Use millionths
  // of the ratio to round the percentage once to four decimal places.
  const [previous,current]=[d.previous,d.current].map(r=>BigInt(r.value.replace('.','')))
  const diff=current-previous
  const digits=String(((diff<0?-diff:diff)*BigInt(1000000)+previous/BigInt(2))/previous).padStart(5,'0')
  return (diff<0?'-':'+')+digits.slice(0,-4)+'.'+digits.slice(-4)+'%'
}
function dollarMetrics(team,opinion) {
  const d=macroReceipt(team,opinion,'broad_dollar')
  if (!d || typeof BigInt!=='function') return {}
  for (const r of [d.previous,d.current]) {
    if (!exact(r,['date','value']) || typeof r.value!=='string' || r.value.length>9 ||
        !/^(?:0|[1-9]\d{0,3})\.\d{4}$/.test(r.value) || +r.value<=0 || r.date<'2006-01-02' ||
        ![1,2,3,4,5].includes(new Date(civilDay(r.date)).getUTCDay())) return {}
  }
  const first=civilDay(d.previous.date), last=civilDay(d.current.date)
  try {
    const [received,cutoff]=civilDays('America/New_York',d.received_ms,opinion.asof_ms)
    if (!(last>first && last-first<=7*86400000 && last<received && cutoff-last<=12*86400000)) return {}
  } catch { return {} }
  const facts=[dollarLabel(d)+' · '+d.previous.value+' → '+d.current.value,
    '명목 광의 달러지수 · 직전 관측 대비 '+dollarChange(d)+' · 서버 수신 '+reportClock(d.received_ms+kstOffset)+' KST']
  const challenge='교역 상대국 가중치와 공표 시차 때문에 이 변화만으로 BTC 방향이나 자금 이동을 판단할 수 없습니다.'
  const limit='연준 H.10의 일별 관측값을 주간 단위로 확인합니다. DXY와 다른 지수이며 실시간 시세와 발표 시각은 확인할 수 없습니다.'
  const recheck='다음 H.10 공표나 정정 시 또는 수신 후 2시간이 지나면 광의 달러지수를 다시 확인합니다.'
  return macroEvidence(opinion,'broad_dollar',facts,challenge,limit,recheck)
}
const policyNames={deposit:'예금',refinancing:'주요 재융자',lending:'한계대출'}
function policyChanges(d) {
  // Decimal strings contain exactly two places. Subtract integer basis
  // points to preserve negative rates and unchanged rates across dates.
  const bp=s=>Number(s.replace('.',''))
  return Object.fromEntries(Object.keys(policyNames).map(k=>{
    const delta=bp(d.current[k])-bp(d.previous[k])
    return [k,(delta>=0?'+':'')+delta+'bp']
  }))
}
function policyMetrics(team,opinion) {
  const d=macroReceipt(team,opinion,'ecb_policy','정책금리')
  if (!d) return {}
  const keys=Object.keys(policyNames)
  const rate=s=>typeof s==='string' && /^-?(?:0|[1-9]\d?)\.\d{2}$/.test(s) && s!=='-0.00'
  for (const r of [d.previous,d.current]) {
    if (!exact(r,['date',...keys]) || !keys.every(k=>rate(r[k])) ||
        +r.deposit>=+r.refinancing || +r.refinancing>=+r.lending) return {}
  }
  if (keys.every(k=>d.previous[k]===d.current[k])) return {}
  // Policy rates may remain in force for months. The *receipt*, not the
  // effective date, must belong to this Berlin calendar day.
  try {
    const [received,cutoff]=civilDays('Europe/Berlin',d.received_ms,opinion.asof_ms)
    if (received!==cutoff || d.previous.date<'2008-10-15' || d.previous.date>=d.current.date ||
        civilDay(d.current.date)>received) return {}
  } catch {return {}}
  const changes=policyChanges(d)
  const facts=[d.previous,d.current].map(r=>'ECB 적용일 '+r.date+' · '+
    keys.map(k=>policyNames[k]+'금리 '+r[k]+'%').join(' · '))
  facts.push('ECB 정책금리 · 직전 변경 대비 '+keys.map(k=>policyNames[k]+' '+changes[k]).join(' · ')+
    ' · 서버 수신 '+reportClock(d.received_ms+kstOffset)+' KST')
  const challenge='유로 지역의 정책금리 변화만으로 미국 금리나 달러지수(DXY), BTC 방향 또는 다음 결정을 예측할 수 없습니다.'
  const limit='유럽중앙은행(ECB)이 공시한 적용일은 의결일이나 발표일과 다를 수 있습니다. 서버 수신 시각은 발표 시각을 뜻하지 않습니다.'
  const recheck='금리가 변경 또는 정정되거나 수신 후 2시간이 지나거나 유럽 현지 날짜가 바뀌면 다시 확인합니다.'
  return macroEvidence(opinion,'ecb_policy',facts,challenge,limit,recheck)
}
function fxMetrics(team,opinion) {
  const d=macroReceipt(team,opinion,'fx','원달러 기준환율')
  if (!d || typeof BigInt!=='function') return {}
  const decimal=s=>typeof s==='string' && /^(?:0|[1-9]\d{0,5})(?:\.\d{1,6})?$/.test(s) && +s>0
  for (const r of [d.previous,d.current]) {
    if (!exact(r,['date','usd','krw']) || !decimal(r.usd) || !decimal(r.krw) ||
        ![1,2,3,4,5].includes(new Date(civilDay(r.date)).getUTCDay())) return {}
  }
  const previous=civilDay(d.previous.date), current=civilDay(d.current.date)
  try {
    const [received,cutoff]=civilDays('Europe/Berlin',d.received_ms,opinion.asof_ms)
    if (current<=previous || current-previous>7*86400000 || current>received || cutoff-current>5*86400000) return {}
  } catch {return {}}
  const rates=fxRates(d)
  const facts=['previous','current'].map(k=>'ECB '+d[k].date+' · 1 EUR = '+d[k].usd+' USD = '+d[k].krw+
    ' KRW · 1 USD = '+rates[k]+' KRW')
  facts.push('원달러 기준환율 · 직전 고시 대비 '+rates.change+' · 서버 수신 '+reportClock(d.received_ms+kstOffset)+' KST')
  const challenge='한 통화쌍의 변화로 달러지수(DXY)나 BTC 방향을 예측할 수 없습니다.'
  const limit='유럽중앙은행의 유로 기준 고시값으로 계산한 교차환율입니다. 실시간 시세가 아니며 고시 시각과 서버 수신 시각, BTC 봉 마감 시각은 다를 수 있습니다.'
  const recheck='다음 고시나 정정이 있거나 수신 후 2시간이 지나면 다시 확인합니다.'
  return macroEvidence(opinion,'fx',facts,challenge,limit,recheck)
}
// Match the frozen BLS release, not the calendar or availability at viewing
// time. The two releases can refer to different months around publication.
function blsCalendar(d) {
  if (typeof d.period!=='string' || !/^20\d\d-(?:0[1-9]|1[0-2])$/.test(d.period) ||
      typeof d.issue!=='string' || !/^USDL-\d\d-\d{4}$/.test(d.issue)) return false
  try {
    const ny=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',hourCycle:'h23',hour:'2-digit',minute:'2-digit'})
    const [year,month]=d.period.split('-').map(Number)
    if (Object.hasOwn(d,'previous_period') &&
        d.previous_period!==new Date(Date.UTC(year,month-2,1)).toISOString().slice(0,7)) return false
    // At 08:30 in New York the UTC date is the same in both EST and EDT.
    return [d.embargo_ms,d.scheduled_ms].every((t,index)=>{
      const date=new Date(t), expected=new Date(Date.UTC(year,month+index,1))
      return t%60000===0 && ny.format(t)==='08:30' && ![0,6].includes(date.getUTCDay()) &&
        date.getUTCFullYear()===expected.getUTCFullYear() && date.getUTCMonth()===expected.getUTCMonth() &&
        (index===1 || d.issue.slice(5,7)===String(date.getUTCFullYear()).slice(-2))
    })
  } catch {return false}
}
function blsMetrics(team,opinion) {
  const {close_ms,asof_ms,metrics}=opinion
  if (opinion.agent!=='NOVA' || opinion.source!=='BYBIT' || opinion.symbol!=='BTCUSDT' ||
      opinion.market_status!=='CURRENT' || opinion.status!=='PARTIAL' || opinion.direction!=='WAIT' ||
      opinion.family!=='MACRO' || !flowTime(close_ms) || close_ms%300000 || !flowTime(asof_ms) ||
      asof_ms<close_ms || asof_ms>=close_ms+300000 || !Object.keys(blsSeries).some(k=>Object.hasOwn(metrics,k))) return {}
  const doc=evidenceFor(team,'bls'), result={}
  for (const [key,label] of Object.entries(blsSeries)) {
    const d=metrics[key], cpi=key==='cpi'
    const paired=cpi && Object.hasOwn(d??{},'previous_period')
    const fields=cpi?['monthly_sa_pct','yearly_nsa_pct']:['nonfarm_change','unemployment_pct']
    if (paired) fields.push('previous_period','previous_monthly_sa_pct')
    const keys=['provider','release','issue','period',...Object.keys(blsTimes),...fields]
    if (!exact(d,keys) || d.provider!=='BLS' || d.release!==key ||
        !Object.keys(blsTimes).every(k=>flowTime(d[k])) || d.embargo_ms>d.received_ms ||
        d.received_ms>asof_ms || asof_ms-d.received_ms>7200000 || asof_ms>=d.scheduled_ms ||
        !blsCalendar(d) || !readyInput(doc,opinion,key,paired?3:2) ||
        doc.inputs[key].label!=='미국 노동통계국 · '+label+' · 기준월 '+d.period) continue
    const pct=n=>Number.isFinite(n) && n>=-99.9 && n<100 && Math.round(n*10)/10===n
    if (cpi ? !pct(d.monthly_sa_pct) || !pct(d.yearly_nsa_pct) || (paired && !pct(d.previous_monthly_sa_pct)) :
        !pct(d.unemployment_pct) || d.unemployment_pct<0 || !Number.isSafeInteger(d.nonfarm_change) ||
        Math.abs(d.nonfarm_change)<1000 || Math.abs(d.nonfarm_change)>999999999) continue
    const fact='미국 노동통계국 · '+d.period+' '+label+' · '+blsRows(d)
      .map(([,name,value,adjustment])=>name+' '+value+(adjustment?' ('+adjustment+')':'')).join(' · ')
    const timing=[d.issue,...Object.entries(blsTimes).map(([k,name])=>name+' '+reportClock(d[k]+kstOffset)+' KST')].join(' · ')
    if (opinion.evidence.includes(fact) && opinion.evidence.includes(timing)) result[key]=pick(d,keys)
  }
  return result
}
function blsRows(d) {
  const signed=n=>(n<0 || Object.is(n,-0)?'-':'+')+Math.abs(n).toFixed(1)+'%'
  if (d.release==='cpi') {
    const rows=[
      ['monthly_sa_pct','전월 대비',signed(d.monthly_sa_pct),'계절조정'],
      ['yearly_nsa_pct','전년 대비',signed(d.yearly_nsa_pct),'계절조정 전']
    ]
    if (Object.hasOwn(d,'previous_period')) {
      // Compare the published tenths. Preserve signed observations but
      // normalize an unchanged rate to +0.0 percentage points.
      const change=Math.round(d.monthly_sa_pct*10)-Math.round(d.previous_monthly_sa_pct*10)
      rows.push(['previous_monthly_sa_pct',d.previous_period+' 전월비',signed(d.previous_monthly_sa_pct)],
        ['monthly_sa_change_pp','전월비 차이',signed(change/10 || 0)+'p'])
    }
    return rows
  }
  return [
    ['nonfarm_change','비농업 고용 증감',(d.nonfarm_change>0?'+':'')+d.nonfarm_change.toLocaleString('en-US')+'명'],
    ['unemployment_pct','실업률',d.unemployment_pct.toFixed(1)+'%']
  ]
}
function flowSnapshot(team,opinion,key,keys,count) {
  const d=opinion.metrics[key]
  if (opinion.agent!=='FLOW' || !d) return null
  const {close_ms,asof_ms}=opinion
  const doc=team.evidence
  if (!exact(d,keys) || opinion.verifiable!==true || opinion.market_status!=='CURRENT' ||
      opinion.status!=='PARTIAL' || opinion.direction!=='WAIT' || opinion.family!=='VOLUME' ||
      opinion.source!=='BYBIT' || d.source!==opinion.source || d.symbol!=='BTCUSDT' ||
      !readyInput(doc,opinion,key,count) ||
      doc.frame_id!==opinion.frame_id || doc.round_seq!==team.seq || doc.asof_ms!==asof_ms ||
      ![close_ms,d.provider_ms,d.received_ms,asof_ms].every(flowTime) ||
      close_ms%300000 || d.provider_ms<close_ms || d.provider_ms>d.received_ms ||
      d.received_ms-d.provider_ms>10000 || d.received_ms>asof_ms || asof_ms>=close_ms+300000) return null
  return d
}
// Convert six-place decimals to safe integers before subtracting adjacent prices.
function flowUnits(n,levels=1) {
  if (!Number.isFinite(n)) return 0
  const scaled=Math.round(n*1e6)
  return scaled>=levels && scaled<=levels*99999999999999 && scaled/1e6===n?scaled:0
}
const flowAgrees=(n,value)=>Number.isFinite(n) && Math.abs(n-value)<=8*Number.EPSILON*Math.abs(value)
function depthMetrics(team,opinion) {
  const d=flowSnapshot(team,opinion,'depth',depthKeys,5)
  if (!d || d.levels!==5 || !flowTime(d.snapshot_ms) || d.snapshot_ms<opinion.close_ms ||
      d.snapshot_ms>d.provider_ms || d.provider_ms-d.snapshot_ms>5000) return {}
  const bid=flowUnits(d.best_bid), ask=flowUnits(d.best_ask)
  const buy=flowUnits(d.bid_btc,5), sell=flowUnits(d.ask_btc,5)
  if (!bid || bid>=ask || !buy || !sell || d.spread!==(ask-bid)/1e6 ||
      !flowAgrees(d.spread_bps,20000*(ask-bid)/(ask+bid)) ||
      !flowAgrees(d.imbalance_pct,100*(buy-sell)/(buy+sell))) return {}
  return {depth:pick(d,depthKeys)}
}
function perpMetrics(team,opinion) {
  const d=flowSnapshot(team,opinion,'perp',perpKeys,1)
  const interval=8*3600000
  if (!d || d.interval_hours!==8 || !flowTime(d.next_funding_ms) ||
      d.next_funding_ms!==(Math.floor(d.provider_ms/interval)+1)*interval) return {}
  const mark=flowUnits(d.mark_price), index=flowUnits(d.index_price), oi=flowUnits(d.oi_btc)
  const rate=n=>Number.isFinite(n) && Math.round(n*1e8)/1e8===n
  if (!mark || !index || !oi || !flowAgrees(d.basis_bps,10000*(mark-index)/index) ||
      !rate(d.funding_rate) || Object.is(d.funding_rate,-0) || !rate(d.funding_cap) ||
      d.funding_cap<=0 || d.funding_cap>=1 || Math.abs(d.funding_rate)>d.funding_cap ||
      d.funding_pct!==Math.round(d.funding_rate*1e8)/1e6) return {}
  // Both factors have six decimals. Compare their product with the quoted
  // value in integer trillionths to include the exact one-cent boundary.
  const value=d.oi_value_usdt
  if (typeof BigInt!=='function' || !Number.isFinite(value) || value<=0 ||
      !/^\d{1,16}(?:\.\d{1,2})?$/.test(String(value))) return {}
  const [whole,fraction='']=String(value).split('.')
  const cent=BigInt(1e10), cents=BigInt(whole+fraction.padEnd(2,'0'))
  const difference=BigInt(mark)*BigInt(oi)-cents*cent
  if (difference < -cent || difference > cent) return {}
  return {perp:pick(d,perpKeys),...oiChangeMetrics(team,opinion,d)}
}
// Only compare a verified current ticker to a saved input from the immediately
// preceding candle. The two exchange observations can be less or more than 5m apart.
function oiChangeMetrics(team,opinion,current) {
  const p=opinion.metrics.oi_change
  if (!exact(p,oiChangeKeys) || !readyInput(team.evidence,opinion,'oi_change',1) ||
      opinion.input_ids.oi_change===opinion.input_ids.perp ||
      !Number.isSafeInteger(p.previous_seq) || p.previous_seq<1 || p.previous_seq>=team.seq ||
      ![p.close_ms,p.provider_ms,p.received_ms,p.asof_ms,p.created_ms].every(flowTime) ||
      p.close_ms!==opinion.close_ms-300000 || p.provider_ms<p.close_ms ||
      p.received_ms<p.provider_ms || p.received_ms-p.provider_ms>10000 ||
      p.received_ms>p.asof_ms || p.asof_ms>p.created_ms || p.created_ms>=opinion.close_ms ||
      p.elapsed_ms!==current.provider_ms-p.provider_ms) return {}
  const prior=flowUnits(p.oi_btc), delta=flowUnits(current.oi_btc)-prior
  if (!prior || p.delta_btc!==delta/1e6 || !flowAgrees(p.delta_pct,delta*100/prior)) return {}
  return {oi_change:pick(p,oiChangeKeys)}
}
function baseMetrics({agent,metrics:m,asof_ms,input_ids}) {
  const keys=Object.hasOwn(baseKeys,agent)?baseKeys[agent].filter(k=>Number.isFinite(m[k])):Object.keys(measures)
  const values=pick(m,keys.filter(k=>!k.startsWith('rss_')))
  if (!inputRoles.rss.includes(agent) || !code(rssStates,m.rss_status) ||
      typeof input_ids?.rss!=='string' || !/^[a-f0-9]{64}$/.test(input_ids.rss)) return values
  const counts=['rss_checked_ms','rss_general','rss_topics','rss_accepted']
  // At startup the feed can have a known state without any check or count.
  if (['PENDING','UNAVAILABLE','DELAYED'].includes(m.rss_status) && counts.every(k=>!Object.hasOwn(m,k)))
    values.rss_status=m.rss_status
  else if (m.rss_status!=='PENDING' && reportInstant(m.rss_checked_ms) && m.rss_checked_ms<=asof_ms &&
      [m.rss_general,m.rss_topics,m.rss_accepted].every(n=>Number.isSafeInteger(n) && n>=0) &&
      m.rss_general<=12 && m.rss_topics<=24 && m.rss_general+m.rss_topics<=m.rss_accepted)
    Object.assign(values,pick(m,['rss_status',...counts]))
  return values
}
// Use only the immutable meeting projection. Current coverage is not evidence
// for an older round, and raw venue bars never enter the minutes.
function peerMetrics({agent,source,close_ms,asof_ms,metrics:{universe,peer}}) {
  if (source!=='BYBIT') return {}
  const when=n=>Number.isSafeInteger(n) && n>=close_ms && n<=asof_ms && n<8640000000000000-32400000
  const keys=['source','symbol','volume_ratio','received_ms','provider_ms']
  const volume=p=>p && Number.isFinite(p.volume_ratio) && p.volume_ratio>=0
  if (agent==='FLOW' && volume(peer) && peer.source==='OKX' && peer.symbol==='BTCUSDT' &&
      peer.provider_ms===null && when(peer.received_ms) && Number.isFinite(peer.price_diff_bps) &&
      Number.isFinite(peer.close) && peer.close>0)
    return {peer:pick(peer,[...keys,'close','price_diff_bps'])}
  if (agent==='HUNTER' && Array.isArray(universe) && universe.length>=2 && universe.length<=3 &&
      universe.every(p=>volume(p) && p.source==='BYBIT' && typeof p.reason==='string' &&
        typeof p.candidate==='boolean' && Number.isInteger(p.rank) && p.rank>=1 && p.rank<=universe.length &&
        [p.change5_pct,p.previous5_pct,p.relative_pct].every(Number.isFinite) &&
        (p.symbol==='BTCUSDT'?p.received_ms===null && p.provider_ms===null:
          comparisons.includes(p.symbol) && when(p.received_ms) && when(p.provider_ms))) &&
      universe.some(p=>p.symbol==='BTCUSDT') && new Set(universe.map(p=>p.symbol)).size===universe.length)
    return {universe:universe.map(p=>pick(p,[...keys,'rank','candidate','reason','change5_pct','previous5_pct','relative_pct']))}
  return {}
}
// The receipt and the frozen specialist opinion must cover the same symbols.
// A zero coefficient is meaningful. A missing coefficient has no position on the scale.
function correlationMetrics(team,o) {
  if (o.agent!=='QUANT' || o.source!=='BYBIT' || o.status!=='PARTIAL' || !o.verifiable ||
      o.direction!=='WAIT' || o.market_status!=='CURRENT' || !Array.isArray(o.metrics.correlations)) return {}
  const receipt=evidenceFor(team,'paired')?.inputs.paired
  const rows=o.metrics.correlations, close=o.close_ms
  if (!receipt || receipt.id!==o.input_ids.paired || receipt.count!==rows.length ||
      ![1,2].includes(rows.length) || receipt.status!==(rows.length===2?'READY':'PARTIAL') ||
      close%300000 || o.asof_ms>=close+300000) return {}
  const fields=['symbol','start_ms','end_ms','samples','provider_ms','received_ms','r']
  const when=n=>reportInstant(n) && n>=close && n<=o.asof_ms
  if (!rows.every((p,i)=>exact(p,fields) && comparisons.includes(p.symbol) &&
      (!i || comparisons.indexOf(p.symbol)>comparisons.indexOf(rows[i-1].symbol)) &&
      p.samples===20 && p.end_ms===close && p.start_ms===close-20*300000 && reportInstant(p.start_ms) &&
      when(p.provider_ms) && when(p.received_ms) && p.provider_ms<=p.received_ms+1000 &&
      (p.r===null || Number.isFinite(p.r) && Math.abs(p.r)<=1))) return {}
  return {correlations:rows.map(p=>pick(p,fields))}
}
function briefRecords({rounds,items}) {
  return {paper_only:true,orders_enabled:false,used_for_book:false,
    rounds:rounds.map(r=>pick(r,['seq','source','close_ms','round','remaining'])),
    items:items.map(m=>({
      ...pick(m,['seq','created_ms','round_seq','reply_seq','depth','source','close_ms','agent','question','task']),
      replies:m.replies.map(r=>pick(r,['agent','answer','reference','status','verification']))
    }))}
}

// Export only the documented research fields. The journal also contains
// account and session metadata which must never enter a downloaded file.
function minutes(team) {
  const {review,opinions}=team
  const agenda=agendaFor(team)
  const focus=focusFor(team,agenda)
  return {
    paper_only:true,orders_enabled:false,used_for_book:false,
    ...(focus && {suggested_reviews:focus.map(r=>pick(r,['agent','reference','purposes','task']))}),
    ...(agenda && {agenda:agenda.map(({purpose,agent,reference,status,lines})=>
      ({purpose,agent,reference,status,lines:lines.slice()}))}),
    ...pick(team,['seq','previous_seq','source','close_ms','asof','round','paused','finished','policy_version','trip_version']),
    opinions:opinions.map(o=>({
      ...pick(o,['agent','agent_id','title','task','opinion_id','frame_id','asof_ms','symbol','source','close_ms',
        'market_status','family','status','verifiable','direction','summary','evidence','counter','scenarios',
        'invalid_if','uncertainty','missing']),
      metrics:{...baseMetrics(o),...peerMetrics(o),...correlationMetrics(team,o),
        ...sourceMetrics(team,o),...chainMetrics(team,o),...treasuryMetrics(team,o),...policyMetrics(team,o),
        ...fxMetrics(team,o),...dollarMetrics(team,o),...blsMetrics(team,o),
        ...depthMetrics(team,o),...perpMetrics(team,o)}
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
// Keep the quoted answer byte-for-byte searchable. Only an allowlisted metric
// in a reproduced calculation can supply a display label.
function verifiedMetrics(body) {
  const pair=/\b([a-z][a-z0-9_]{1,40}) ([+-]?\d{1,18}(?:\.\d{1,18})?(?:e[+-]?\d{1,3})?)(?=\s|$)/g
  for (const node of [...body.childNodes]) {
    if (node.nodeType!==Node.TEXT_NODE) continue
    const fragment=document.createDocumentFragment()
    let offset=0
    for (const {index,0:raw,1:key,2:value} of node.data.matchAll(pair)) {
      if (!code(measures,key)) continue
      fragment.append(node.data.slice(offset,index))
      const row=add(fragment,'span',null,'answer-metric')
      const name=add(row,'abbr',key)
      name.title=measures[key]+(key.endsWith('_ms')?' (ms)':'')
      row.append(' ')
      add(row,'span',value,'answer-amount')
      offset=index+raw.length
    }
    if (offset) {
      fragment.append(node.data.slice(offset))
      node.replaceWith(fragment)
    }
  }
}
function answerText(parent,reply) {
  const body=citedAnswer(reply)
  if (!body) {
    add(parent,'small','답변과 원본 의견을 대조할 수 없습니다. 회의를 다시 열어 확인하세요.','desk-limit')
    return
  }
  const paragraph=speechText(parent,body)
  // Keep the stored answer byte-for-byte searchable. Separate only the
  // seven original ballot sentences, never infer a missing result.
  if (reply.agent==='MEMORY' && body.includes('7인 제출 #')) {
    const items=[...body.matchAll(/ ([A-Z]+)(?:\(최종 판단\))? · [^.]+ · 방향 (?:일치|불일치|평가 제외)\./g)]
    if (items.length===names.length && items.every((m,i)=>m[1]===names[i])) {
      paragraph.replaceChildren()
      let offset=0
      for (const item of items) {
        paragraph.append(body.slice(offset,item.index))
        add(paragraph,'span',item[0],'answer-ballot')
        offset=item.index+item[0].length
      }
      paragraph.append(body.slice(offset))
    }
  }
  if (reply.agent==='MEMORY' && /당시 개인 원장 기준 · 전체 7인 제출 \d+건 · /.test(body)) {
    groupAnswer(/ (?=출처 · |주문 없음 \d+건|미주문 내역 · |상승 미주문 심사 · |가격 평가 · |평가 구간 · |COMMANDER · |전량 청산 손익은 |청산 거래 중 |청산한 거래의 |이 중 가격 하락 |대조 사례 · |개인 모의 전량 청산 |비용 전 [+-]|수수료 [\d.]|비용 전부터 손실 |최대 손실은 |최근 청산은 |미체결·보유·부분)/,
      /(?:7인 제출|평가|청산 기록) #\d+|\d{4}-\d\d-\d\d \d\d:\d\d KST|(?:(?:주문 없음|매수 대기|미체결 종료|보유|매도 중|청산 완료) )?\d+(?:\/\d+)?건|[+-]?\d+(?:\.\d+)?(?:e[+-]?\d+)? USDT|[+-]?\d+\.\d+(?:e[+-]?\d+)?/g)
  } else if (reply.agent==='MEMORY' && body.includes('매도 체결 기준 · 부분 매도 포함.')) {
    groupAnswer(/ (?=\d{4}-\d\d-\d\d부터 |매도 체결 \d+건|실현 순손익 |배분 매수 수수료 |수수료는 순손익에|최근 체결 · |정산 기록 #|미실현 손익은 |이 기간에 확인된 )/,
      /(?:7인 제출|매도|정산 기록) #\d+|\d{4}-\d\d-\d\d(?: \d\d:\d\d(?::\d\d)? KST)?|[+-]?\d+(?:\.\d+)?(?:e[+-]?\d+)? (?:USDT|BTC)/g)
  } else if (reply.agent==='MEMORY' && body.includes('당시 개인 원장 기준 · ') && body.includes('누적 실현 순손익 ')) {
    groupAnswer(/ (?=전량 청산 \d+건|최근 청산 · |미종결|누적 실현 순손익 |미실현 손익은 )/,
      /(?:7인 제출|청산 기록|매도|체결 기록) #\d+|\d{4}-\d\d-\d\d \d\d:\d\d KST|[+-]?\d+(?:\.\d+)?(?:e[+-]?\d+)? (?:USDT|BTC)/g)
  } else if (reply.agent==='MEMORY' && body.includes('KST 전까지 청산 기준.')) {
    groupAnswer(/ (?=개인 모의 전량 청산 |비용 전 [+-]|수수료 [\d.]|비용 전부터 손실 |최대 손실은 |최근 청산은 |미체결·보유·부분|제출 원본이 |청산한 거래의 |이 중 가격 하락 |대조 사례 · )/,
      /(?:7인 제출|제출|평가|청산 기록) #\d+|\d{4}-\d\d-\d\d(?: \d\d:\d\d KST)?|[+-]?\d+(?:\.\d+)?(?:e[+-]?\d+)? USDT|[+-]?\d+\.\d+(?:e[+-]?\d+)?/g)
  } else if (reply.agent==='MEMORY' && body.includes('개인 모의 원장 · ') && body.includes('7인 제출 #')) {
    groupAnswer(/ (?=7인 제출 #|전량 청산 기록 #|수수료 [\d.]|(?:잔여|보유량) [\d.])/,
      /(?:7인 제출|매수|전량 청산 기록) #\d+|\d\d:\d\d KST|[+-]?\d+(?:\.\d+)?(?:e[+-]?\d+)? (?:USDT|BTC)/g)
  } else if (reply.agent==='HUNTER' && (body.includes('변동성(RMS).') || body.includes('5봉 상대강도.')) && body.includes('증감 ')) {
    groupAnswer(/ (?=이전 \d{4}-|최근 \d{4}-|(?:BTC|ETH|SOL)USDT |각 종목의 최근 값|우위는 BTC 대비)/,
      /\d{4}-\d\d-\d\d \d\d:\d\d(?: KST)?|(?:증감 )?[+-]?\d+(?:\.\d+)?(?:e[+-]?\d+)?%p?/g)
  } else if (reply.agent==='FLOW' && body.includes('5단계 호가 비교 (KST).')) {
    groupAnswer(/ (?=(?:직전|이번) 분석 #|관측 간격 |매수 잔량 증감 |불균형 증감 |불균형은 |직전 의견 ID )/,
      /(?:직전|이번) 분석 #\d+|\d{4}-\d\d-\d\d \d\d:\d\d|\d\d:\d\d:\d\d\.\d{3}|[+-]?\d+(?:\.\d+)?(?: (?:BTC|USDT|bp)|%p?|초)|\d+\.\d+/g)
  } else if (reply.agent==='FLOW' && body.includes('괴리율 증감 ') && body.includes(' bp.')) {
    groupAnswer(/ (?=직전 분석 #|이번 관측 · |실제 관측 간격 |각 시점의 괴리율)/,
      /직전 분석 #\d+|\d{4}-\d\d-\d\d|\d\d:\d\d:\d\d\.\d{3} KST|[+-]?\d+(?:\.\d+)? (?:bp|USDT)|\d+\.\d{3}초/g)
  } else if (reply.agent==='FLOW' && body.includes('펀딩비율 증감 ') && body.includes('%p.')) {
    groupAnswer(/ (?=직전 분석 #|이번 관측 · |실제 관측 간격 |정산 전 공개 비율)/,
      /\d{4}-\d\d-\d\d|\d\d:\d\d:\d\d\.\d{3} KST|[+-]\d+(?:\.\d+)?%p?|\d+\.\d{3}초/g)
  } else if (['QUANT','STRATEGY'].includes(reply.agent) && body.includes('가상 매수 · 한 봉 건너뛴 뒤 6봉')) {
    groupAnswer(/ (?=가상 매수 · |매수·매도 각각 |상단 돌파 · 표본 |하단 이탈 후 복귀 · 표본 |같은 이동평균 배열 |비용으로 사라진 상승|비용 후 변화율은 )/,
      /\d{4}-\d\d-\d\d \d\d:\d\d KST|표본 \d+건|[+-]\d+(?:\.\d+)?(?:e[+-]?\d+)?%|\d+(?:\.\d+)?bp/g)
  } else if (reply.agent==='QUANT' && body.includes('쌍의 피어슨 상관계수입니다.')) {
    groupAnswer(/ (?=(?:ETH|SOL)USDT (?:r =|·)|한 구간의|추가 확인 필요)/,
      /(?:ETH|SOL)USDT r = [+-]\d\.\d{4}|\d{4}-\d\d-\d\d \d\d:\d\d/g)
  } else if (reply.agent==='MEMORY' && /당시 보관함 기준 · 15인 (?:[A-Z]+ · )?여러 회의/.test(body)) {
    groupAnswer(/ (?=\d{4}-\d{2}-\d{2} |방향을 바꾼 |제외 · |비교 \d+건 · 방향|최근 (?:개선|악화|동일) · |[A-Z]+ · 비교 |수정 후 방향이 |연속 오류를 |BTC 가격 방향만 )/,
      /(?:회의|직전 분석|재분석|평가) #\d+|(?:개선|악화|불일치|일치 여부 동일) \d+건|BTC [+-]?\d+(?:\.\d+)?(?:e[+-]?\d+)?%/g)
  } else if (reply.agent==='MEMORY' && /당시 보관함 기준 · 15인 회의 #\d+ · 재분석 #\d+/.test(body)) {
    groupAnswer(/ (?=평가 #\d+|수정 전 (?:상승|하락)|이 구간에서만 )/,
      /(?:15인 회의|직전 분석|재분석|평가) #\d+|수정 [전후] (?:상승|하락) · (?:불일치|일치)|[+-]?\d+(?:\.\d+)?(?:e[+-]?\d+)?(?: USDT|%)/g)
  } else if (reply.agent==='WHALE' && body.includes('mempool.space BTC 블록 · 직전 → 이번 (KST).')) {
    groupAnswer(/ (?=분석 #\d+ · |공통 \d+개 · |새 블록 \d+|두 표본이 같습니다|두 수신 시점의 |직전 WHALE 의견 ID )/,
      /분석 #\d+|\d{4}-\d\d-\d\d \d\d:\d\d|\d\d:\d\d:\d\d\.\d{3}|\d+~\d+|새로 관측한 블록 \d+개|[\d,]+(?:건| sat)/g)
  } else if (reply.agent==='MEMORY' && names.some(name=>body.includes('당시 보관함 기준 · 7인 '+name+' · '))) {
    groupAnswer(/ (?=같은 국면 평가 |방향 일치 \d|(?:상승|하락) 예상 \d|최근 일치 사례|같은 방향의 불일치|비교할 방향 예측)/,
      /제출 #\d+ · 평가 #\d+ \([+\-\d.e]+%\)/g)
  }
  // Preserve the exact saved answer. Keep each citation and decimal value
  // together on narrow screens without inferring any missing figures.
  function groupAnswer(split,group) {
    paragraph.replaceChildren()
    for (const line of body.split(split)) {
      if (paragraph.childNodes.length) paragraph.append(' ')
      const row=add(paragraph,'span',null,'answer-pattern')
      let offset=0
      for (const citation of line.matchAll(group)) {
        row.append(line.slice(offset,citation.index))
        add(row,'span',citation[0],'answer-citation')
        offset=citation.index+citation[0].length
      }
      row.append(line.slice(offset))
    }
  }
  if (reply.verification==='MATCH') verifiedMetrics(paragraph)
  add(parent,'small','참조 의견 · '+reply.reference.slice(0,12))
}
function id() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('')
}

// Independently cap each clock. Replacing their shared anchor can extend
// one deadline after a wall clock adjustment followed by sleep.
export function sessionDeadline(previous,start,ms) {
  return {wall:Math.min(previous?.wall??Infinity,start.wall+ms),
    tick:Math.min(previous?.tick??Infinity,start.tick+ms)}
}

const feedStates={
  HISTORY:['과거 CSV','과거 자료 분석에는 현재 원장과 위험 한도를 연결하지 않습니다.'],
  STALE_MARKET:['시세 대기','최신 Bybit 확정봉을 받은 뒤 다시 확인하세요.'],
  MISSING:['연결 안 됨','서버의 Bybit 관측 원장 연결을 확인하세요. 개인 모의 잔고로 대체할 수 없습니다.'],
  PENDING:['검산 중','서버가 저장된 원장과 관측 이력을 확인하고 있습니다.'],
  DELAYED:['마감 지연','서버에서 다음 관측 기록을 받아야 합니다. 멈췄다면 원장과 관측 이력을 검증한 뒤 수집을 재개하세요.'],
  FAILED:['수집 실패','거래소 응답과 요청 제한을 확인하세요. 정상 관측이 저장되면 다시 대조합니다.'],
  UNVERIFIED:['검증 보류','원장과 관측 이력의 무결성 및 기준 시각을 확인하세요.'],
  PRICE_CONFLICT:['시세 불일치','거래소와 원장의 같은 시각 확정봉이 일치해야 합니다. 원본 자료를 보존하고 다시 대조하세요.'],
  NO_COMPARISON:['차트 대조 대기','같은 마감의 원장과 차트가 모두 검증된 뒤 다시 확인하세요.'],
  INVALID_LEDGER:['잔고 검산 실패','관측 원장의 잔고와 체결 비용, 손익을 다시 대조해야 합니다.'],
  INVALID_RISK:['위험 검산 실패','관측 원장의 평가액과 일일 손실·낙폭 한도를 다시 대조해야 합니다.'],
  POSITION_OPEN:['관측 포지션 보유','독립 관측 원장에 보유 수량이 있어 신규 진입 검토를 차단합니다. 개인 보유분과는 별개입니다.'],
  DAILY_STOP:['일일 손실 제한','다음 UTC 거래일에 관측 한도와 새 확정봉을 확인하세요.'],
  DRAWDOWN_HALT:['낙폭 제한','관측 원장의 최대 낙폭 제한이 적용 중입니다. 한도 검증 전에는 재개할 수 없습니다.'],
  MATCHED:['동일 마감 확인','관측 자료를 대조했습니다. 신규 모의 진입은 개인 한도와 SHIELD의 별도 심사를 받습니다.'],
  OFFLINE:['연결 실패','연결을 복구한 뒤 현재 시세와 관측 원장을 다시 확인하세요.'],
  CHECKING:['재확인 중','서버에서 새 기준 시각과 시세를 확인하고 있습니다.']
}

// A diagnostic can narrow the controls offered by the UI. Never trust a
// positive label independently of the latest chart and public snapshot.
export function observerState(data,health) {
  if (health.fault) return 'UNVERIFIED'
  if (health.lost) return 'OFFLINE'
  if (health.checking) return 'CHECKING'
  const info=data?.desk?.observer, code=info?.state
  if (data?.paper_only!==true || data.orders_enabled!==false ||
      data.live_trading_approved!==false || data.symbol!=='BTCUSDT') return 'UNVERIFIED'
  if (data.source==='CSV' && data.status==='HISTORY') return 'HISTORY'
  if (data.source!=='BYBIT' || !health.current || data.status!=='CURRENT') return 'STALE_MARKET'
  if (typeof code!=='string' || !Object.hasOwn(feedStates,code) ||
      ['HISTORY','STALE_MARKET','OFFLINE','CHECKING'].includes(code)) return 'UNVERIFIED'
  const view=data.observations?.bybit, end=data.market?.close_ms, asof=Date.parse(data.asof)
  if (!Number.isSafeInteger(end) || end<=0 || end%300000 || !(end<=asof && asof<end+300000)) return 'UNVERIFIED'
  if (code==='MISSING') return view===undefined?code:'UNVERIFIED'
  if (code==='PENDING') return view?.status==='PENDING'?code:'UNVERIFIED'
  const close=info.close_ms, checked=Date.parse(view?.checked)
  if (view?.orders_enabled!==false || view.paper_only!==true ||
      !Number.isSafeInteger(close) || close<=0 || close%300000 || close!==view.close_ms ||
      !(close<=checked && checked<=asof) || !Number.isSafeInteger(info.gap_bars) ||
      info.gap_bars<0 || end-close!==info.gap_bars*300000) return 'UNVERIFIED'
  if (code==='FAILED') return view.status==='FAILED'?code:'UNVERIFIED'
  if (code==='DELAYED') return info.gap_bars && view.status==='DELAYED'?code:'UNVERIFIED'
  if (info.gap_bars || view.status!=='CURRENT') return 'UNVERIFIED'
  if (!['POSITION_OPEN','DAILY_STOP','DRAWDOWN_HALT','MATCHED'].includes(code)) return code
  const book=view.ledger, last=Array.isArray(data.market.bars) && data.market.bars.at(-1)
  if (!health.priceVerified || view.chart_check?.status!=='MATCHED' || view.chart_check.differences!==0 ||
      last?.timestamp_ms!==end-300000 || !Number.isFinite(last.close) || last.close<=0 ||
      book?.close!==last.close || !Number.isFinite(book.quantity) || book.quantity<0) return 'UNVERIFIED'
  const {daily_stopped:daily,drawdown_halted:halted}=book.levels??{}
  if (typeof daily!=='boolean' || typeof halted!=='boolean') return 'UNVERIFIED'
  if (code==='DAILY_STOP') return daily?code:'UNVERIFIED'
  if (code==='DRAWDOWN_HALT') return halted?code:'UNVERIFIED'
  if (daily || halted || (book.quantity>0)!==(code==='POSITION_OPEN')) return 'UNVERIFIED'
  return code
}

export function createDesk({time,checkedAt,decision,refresh}) {
  const dialog=$('research-desk'), select=$('desk-name'), content=$('desk-content')
  const stamp=value=>value?time(value,true,true)+' '+$('zone').textContent:'확인 대기'
  const text=(key,value)=>{$('desk-'+key).textContent=value}
  for (const name of names) add(select,'option',name).value=name
  for (const name of researchers) add($('team-agent'),'option',name).value=name
  const drafts=$('team-ask').querySelectorAll('[data-prompt-for]')
  function questionPrompts() {
    const field=$('team-question')
    for (const group of drafts) {
      group.hidden=field.disabled || !!field.value || $('team-agent').value!==group.dataset.promptFor
      if (!group.hidden && group.id==='whale-block-prompts') {
        // Only the server can verify the previous round. Require this
        // round's own six linked blocks before offering the comparison.
        const saved=study(), whale=saved?.opinions.find(o=>o.agent==='WHALE')
        group.hidden=!whale || !chainMetrics(saved,whale).onchain
      }
      if (!group.hidden && ['fx-prompts','policy-prompts','dollar-prompts'].includes(group.id)) {
        const saved=study(), nova=saved?.opinions.find(o=>o.agent==='NOVA')
        group.hidden=!nova || !(group.id==='fx-prompts'?fxMetrics(saved,nova).fx:
          group.id==='dollar-prompts'?dollarMetrics(saved,nova).broad_dollar:policyMetrics(saved,nova).ecb_policy)
      }
    }
  }
  $('team-agent').addEventListener('change',questionPrompts)
  $('team-question').addEventListener('input',questionPrompts)
  for (const group of drafts) for (const prompt of group.querySelectorAll('[data-question]')) prompt.onclick=()=>{
    const field=$('team-question')
    if (group.hidden || field.disabled || field.value || $('team-agent').value!==group.dataset.promptFor) return
    field.value=prompt.dataset.question
    questionPrompts()
    field.focus()
  }
  const teamPurpose=$('team-purpose'), recallPurpose=$('recall-purpose')
  for (const key of purposeOrder) {
    const label=purposes[key][0]
    add(teamPurpose,'option',label+(key==='ASSET'?' · BTC':'')).value=key
    add(recallPurpose,'option',label).value=key
    add($('archive-purpose'),'option',label).value=key
  }
  // Only a choice made for this session can change a new research request.
  let chosenPurpose=''
  function clearPurpose() {teamPurpose.value=chosenPurpose=''}
  clearPurpose()
  teamPurpose.onchange=()=>{
    if (!teamAllowed('research') || !code(purposes,teamPurpose.value)) return clearPurpose()
    chosenPurpose=teamPurpose.value
  }
  const limits=$('risk-form').elements
  for (const [key,max] of Object.entries(riskCaps)) {
    const label=add($('risk-limits'),'label')
    add(add(label,'span',riskLabels[key]+' (%)'),'small','기본 한도 '+percent(max)+'%')
    Object.assign(add(label,'input'),{name:key,type:'number',min:'0.01',step:'0.01',
      max:percent(max),inputMode:'decimal',required:true})
  }
  let data, health, journal, op, expiry, tab, message='', access='', rendered
  // Some mobile clocks pause in sleep. Count transit from request start
  // on both clocks; a backwards wall-clock adjustment cannot add time.
  const clock=()=>({wall:Date.now(),tick:performance.now()})
  const elapsed=start=>Math.max(0,Date.now()-start.wall,performance.now()-start.tick)
  const hintLifetime=2500
  let sessionLimit=null, hintLimit=null
  const sessionLeft=()=>Math.min(sessionLimit.wall-Date.now(),sessionLimit.tick-performance.now())
  function sessionActive() {
    if (!sessionLimit || sessionLeft()>0) return true
    close()
    return false
  }
  function boundSession(result,start) {
    const ms=result.session_remaining_ms
    if (!Number.isSafeInteger(ms) || ms<=0 || ms>8*3600000 ||
        !Number.isSafeInteger(result.session_expires) || result.session_expires<=0 ||
        (journal && result.session_expires!==journal.session_expires)) return false
    // An identical session has one deadline, even across successful writes,
    // watch polls and reconnects. A reply can only shorten it.
    sessionLimit=sessionDeadline(sessionLimit,start,ms)
    const left=sessionLeft()
    if (left<=0) return false
    clearTimeout(expiry)
    expiry=setTimeout(close,left)
    return true
  }
  function checkClock() {
    if (dialog.open && sessionActive() && hintLimit && elapsed(hintLimit)>=hintLifetime) expireHints()
  }
  window.addEventListener('focus',checkClock)
  const schedule=createSchedule({inspect:openScheduled,submit:enabled=>send('schedule',null,{enabled}),refresh:()=>send('view')})
  const source=()=>data.status==='HISTORY'?'CSV':'BYBIT'
  const matches=d=>d && d.close_ms===data.market.close_ms && d.source===source()
  const study=()=>journal?.team
  const triggeredStop=()=>study()?.trip_version && study().trip_version===journal.risk.version
  const oldPolicy=()=>study() && !triggeredStop() && (study().policy_version!==journal.risk.version ||
    study().opinions[0].asof_ms<journal.risk.effective_ms)
  const oldReport=()=>journal?.risk.effective_ms!=null && !(Date.parse(data.asof)>=journal.risk.effective_ms)
  const active=()=>matches(journal?.active)
  const missingJournal=()=>access==='offline' || access==='error'
  const newerHeads=new WeakMap()
  const pendingSeven=()=>tab!=='team' && newerHeads.has(journal)
  const recent=()=>journal?.events.slice().reverse()||[]
  const latestMeeting=(extra=restoredCall(journal))=>
    extra?.final || recent().find(e=>e.data.meeting_id) || extra?.opening
  const publicRow=name=>data?.desk?.status==='READY'?data.desk.rows?.[name]:null
  const row=()=>publicRow(select.value)
  const display=value=>typeof value==='number'?
    value.toLocaleString('ko-KR',{maximumSignificantDigits:9}):value
  function displayState(heading=false) {
    if (health.fault) return ['분석 오류',health.fault+' · 차트를 다시 확인하세요.']
    if (health.lost || access==='offline') return ['서버 연결 실패',journal?
      '시세 연결을 복구한 뒤 다시 확인하세요. 저장된 기록만 표시합니다.':
      '네트워크 연결을 복구한 뒤 다시 확인하세요.']
    if (health.checking || (data.status==='HISTORY' && data.pending.includes('market')))
      return ['데이터 수집 중','공개 시세를 확인하는 동안 이전 분석만 표시합니다.']
    if (data.status!=='HISTORY' && !health.current)
      return ['데이터 만료',tab!=='team' && active()?
        '시세를 다시 확인하세요. 기준 봉이 바뀌면 새 회의를 소집하세요.':
        '최근 확정봉을 기다립니다. 만료된 근거로 새 회의를 열 수 없습니다.']
    if (!data.desk) return ['분석 대기','분석가 정보가 없는 서버 응답입니다. 프리뷰를 다시 여세요.']
    if (data.desk.status!=='READY' || !row())
      return ['분석 오류','분석 근거를 검증하지 못했습니다. ‘다시 확인’을 눌러 최신 근거를 불러오세요.']
    if (access==='error')
      return ['분석 오류','개인 기록을 불러오지 못했습니다. 보관함 연결을 확인한 뒤 다시 확인하세요.']
    if (op?.scheduling) return ['예약 저장 중','']
    if (op?.reply) return ['답변 요청 중','저장한 근거에 대한 답변을 기다립니다.']
    if (heading && tab==='team' && workHeading) return [workHeading,'']
    if (op?.observing?.action==='review') return ['검토 요청 중','저장된 의견의 검산과 검토 결과를 기다립니다.']
    if (op?.observing?.action==='verify') return ['재계산 요청 중','지정한 회차의 원본과 비교할 수 있는 의견을 확인합니다.']
    if (op?.writing) return ['분석 진행 중','서버에서 같은 기준 봉으로 계산하고 있습니다.']
    if (op) return ['분석 대기','개인 기록을 확인하고 있습니다.']
    if (tab==='team') {
      const saved=study()
      return [!saved?'연구 대기':saved.finished?'회의 종료':saved.paused?'일시정지':
        oldPolicy()?'이전 정책':saved.review?'검토 완료':saved.round>1?'수정 의견 저장':'최초 의견 저장','']
    }
    return [labels[row().status],row().status==='INSUFFICIENT'?row().invalid_if:'']
  }
  function showState([label,reason]) {
    const state=$('desk-state')
    if (state.textContent!==label) state.textContent=label
    state.dataset.tone=health.lost || health.fault || missingJournal() || label===labels.ERROR?'error':
      reason || label===labels.ABSTAIN?'hold':'normal'
  }
  function canWrite(status) {
    return journal && !journal.audit_sealed && !op && !pendingSeven() && ['분석 완료','판단 유보'].includes(status)
  }
  function teamAllowed(action) {
    if (tab!=='team' || !journal || op || access || health.lost || document.hidden) return false
    const saved=study()
    if (action==='export') return !!saved
    if (journal.audit_sealed) return false
    if (storedActions.includes(action)) {
      if (!saved || saved.finished) return false
      if (action==='finish') return true
      if (action==='resume') return saved.paused
      return !saved.paused && (action!=='consult' || (!briefActive && saved.questions.length<maxQuestions))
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
    if (tab!=='team' || !journal || journal.audit_sealed || access || document.hidden) return false
    const risk=journal.risk
    if (action==='risk_stop') return !risk.halted && watchable()
    if (op) return false
    if (action==='risk_set') {
      const next=requestedLimits()
      return next && Object.keys(next).some(k=>next[k]!==risk.limits[k])
    }
    // Only a fresh, matched paper ledger qualifies for a server-side check.
    // SHIELD enforces all thresholds again before lifting the stop.
    return action==='risk_resume' && risk.halted && !oldReport() && observerReady()
  }
  // The public observer is not the owner's paper book. This live check must
  // never be used as a diagnosis of an older saved committee decision.
  const feed=$('risk-feed'), feedRefresh=$('risk-feed-refresh')
  const feedState=()=>observerState(data,health)
  const observerReady=()=>!refreshingFeed && !newerHeads.has(journal) && feedState()==='MATCHED'
  function drawFeed() {
    const info=data.desk?.observer, code=feedState()
    const [label,advice]=feedStates[code]
    const timed=Number.isSafeInteger(info?.gap_bars) && info.state===code && code!=='UNVERIFIED'
    const gap=timed && info.gap_bars?' · '+info.gap_bars+'봉 차이':''
    const title='관측 원장 · '+label+gap
    const lines=[]
    if (timed) lines.push('Bybit BTCUSDT · 5분봉','차트 마감 '+stamp(data.market.close_ms),
      '원장 마감 '+stamp(info.close_ms))
    lines.push(advice)
    if (code!=='HISTORY') lines.push('현재 자료만 확인합니다. 저장된 회의와 개인 모의 원장은 바뀌지 않습니다.')
    const detail=lines.join('\n')
    if (feed.dataset.state!==code) feed.dataset.state=code
    if ($('risk-feed-title').textContent!==title) $('risk-feed-title').textContent=title
    if ($('risk-feed-detail').textContent!==detail) $('risk-feed-detail').textContent=detail
    feed.hidden=false
    feedRefresh.disabled=!!op || document.hidden || refreshingFeed
  }
  let refreshingFeed=false
  feedRefresh.onclick=async()=>{
    if (refreshingFeed || feed.hidden || !dialog.open || !journal || op || document.hidden) return
    refreshingFeed=true
    drawRisk()
    drawPaper()
    try { await refresh() }
    finally {
      refreshingFeed=false
      if (!feed.hidden && journal && dialog.open) { drawRisk(); drawPaper() }
    }
  }
  let shownPolicy
  function hideRisk() {
    $('team-risk').hidden=true
    if (!feed.hidden) {
      feed.hidden=true
      feed.open=false
      delete feed.dataset.state
      $('risk-feed-title').replaceChildren()
      $('risk-feed-detail').replaceChildren()
    }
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
    drawFeed()
    $('risk-stop').hidden=risk.halted
    $('risk-resume').hidden=!risk.halted
    $('risk-stop').disabled=!riskAllowed('risk_stop')
    $('risk-resume').disabled=!riskAllowed('risk_resume')
    for (const key of Object.keys(riskCaps)) limits.namedItem(key).disabled=!!op || !!journal.audit_sealed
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
    if (journal.audit_sealed) $('risk-note').textContent=sealedGuide
    $('risk-set').disabled=!riskAllowed('risk_set')
  }

  // This owner-only ledger is separate from the public observer and the
  // 15-person review. It can only use an explicit seven-person submission.
  const paper=$('team-paper')
  const paperText=(key,value)=>{$('paper-'+key).textContent=value}
  const explainPaper=code=>Object.hasOwn(paperReasons,code)?paperReasons[code]:
    Object.hasOwn(issues,code)?issues[code]:Object.hasOwn(reasons,code)?reasons[code]:code||'검토 대기'
  const paperCurrent=()=>!health.lost && !health.checking && !health.fault && health.current &&
    data.status==='CURRENT' && data.source==='BYBIT'
  const needsSettlement=book=>book.pending && paperCurrent() && data.market.close_ms>book.close_ms &&
    data.market.close_ms>=book.pending.first_close_ms
  function sameCloseBlock(q) {
    // A recovered observer can pass its own check while a prior team veto
    // still applies. The optional explanation never grants permission.
    const v=q.slot_veto
    if (q.reason!=='SHIELD_VETO' || q.source!=='BYBIT' || q.decision!=='LONG' ||
        !exact(v,['seq','agent','reasons']) || !Number.isSafeInteger(v.seq) ||
        v.seq<1 || v.seq>journal.version || !['SHIELD','EXECUTOR'].includes(v.agent) ||
        !Array.isArray(v.reasons) || !v.reasons.length || new Set(v.reasons).size!==v.reasons.length ||
        !v.reasons.every(key=>code(controlIssues,key))) return ''
    return '같은 봉의 15인 회의 #'+v.seq+' · '+v.agent+' · '+
      v.reasons.map(key=>controlIssues[key]).join(' · ')+'. 다음 확정봉에서 위험을 다시 검토하세요.'
  }
  function entryBlock(book) {
    const q=book.proposal
    if (journal.risk.halted) return 'SHIELD 정지 중'
    if (book.drawdown_halted) return '최대 낙폭 정지'
    // A new UTC day can clear the last recorded daily stop on a flat book.
    if (book.daily_stopped && !q?.eligible) return '일일 손실 정지'
    if (book.pending) return '미체결 주문 있음'
    if (book.quantity>0) return '보유 중 · 추가 매수 불가'
    if (!q) return paperReasons.REVIEW_REQUIRED
    if (!q.eligible) {
      const reasons=q.reason==='SHIELD_VETO' && Array.isArray(q.reasons)?
        q.reasons.filter(code=>typeof code==='string' && code!==q.reason).map(explainPaper):[]
      const prior=sameCloseBlock(q)
      const check=reasons.length?explainPaper(q.reason)+' · 공개 관측 원장 · '+reasons.join(' · '):
        prior?'신규 모의 진입 차단':explainPaper(q.reason)
      return [check,prior].filter(Boolean).join(' · ')
    }
    if (q.decision!=='LONG') return paperReasons.NO_LONG
    if (q.policy_version!==journal.risk.version) return paperReasons.POLICY_CHANGED
    if (q.source!=='BYBIT' || !matches(q)) return paperReasons.STALE
    if (!paperCurrent() || oldReport()) return '현재 시세와 위험 정책을 다시 확인하세요.'
    if (q.reason!=='READY') return explainPaper(q.reason)
    return observerReady()?'':'현재 관측 원장과 최신 기록을 다시 확인하세요.'
  }
  function paperAllowed(action) {
    if (tab!=='team' || !journal || journal.audit_sealed || op || access || document.hidden ||
        !validPaper(journal.paper,journal.version)) return false
    const book=journal.paper
    if (action==='paper_cancel') return book.pending?.side==='BUY' &&
      book.pending.status!=='SETTLE_FIRST' && !needsSettlement(book)
    if (!paperCurrent()) return false
    if (action==='paper_buy') return !entryBlock(book) && ['MARKET','LIMIT'].includes($('paper-mode').value)
    const newer=data.market.close_ms>book.close_ms
    if (action==='paper_sync') return newer && (!!book.pending || book.quantity>0)
    // A protective sale remains available while new entries are stopped.
    return action==='paper_sell' && !book.pending && book.quantity>0 && data.market.close_ms===book.close_ms
  }
  let displayedBook
  function hidePaper() {
    if (paper.hidden) return
    paper.hidden=true
    paper.open=false
    $('paper-terms').open=false
    displayedBook=null
    $('paper-mode').value='MARKET'
    for (const key of ['status','proposal','block','pending','guide','asof','balance','performance','history']) paperText(key,'')
    for (const control of paper.querySelectorAll('button,select')) control.disabled=true
  }
  function paperPerformance(closed) {
    const box=$('paper-performance')
    box.replaceChildren()
    if (!closed.length) {
      add(box,'small','전량 매도까지 완료한 모의 거래가 없습니다.')
      return
    }
    function result(parent,entry) {
      const cell=add(parent,'div',null,'paper-result')
      add(cell,'b','7인 회의 · 최종 의견 #'+entry.submission)
      const sign=entry.net>0?'+':''
      add(cell,'strong','순손익 '+sign+display(entry.net)+' USDT',entry.net>0?'gain':entry.net<0?'loss':'')
      const cost=entry.fees+entry.spread+entry.slippage
      const totals=add(cell,'p','비용 전 손익 ')
      add(totals,'span',display(entry.gross)+' USDT')
      totals.append(' · 총비용 ')
      add(totals,'span',display(cost)+' USDT')
      add(cell,'small','수수료 '+display(entry.fees)+' · 스프레드 '+display(entry.spread)+' · 슬리피지 '+display(entry.slippage)+' USDT')
      add(cell,'p','청산 이유 · '+explainPaper(entry.reason))
      for (const key of ['signal_ms','opened_ms','closed_ms']) add(cell,'small',measures[key]+' · '+stamp(entry[key]))
    }
    result(box,closed[0])
    if (closed.length>1) {
      const earlier=add(box,'details')
      add(earlier,'summary','이전 완료 내역 '+(closed.length-1)+'건')
      for (const entry of closed.slice(1)) result(earlier,entry)
    }
  }
  function drawPaper() {
    if (tab!=='team' || !journal || !validPaper(journal.paper,journal.version)) return hidePaper()
    const book=journal.paper, p=book.pending, q=book.proposal, held=book.quantity>0
    paper.hidden=false
    const block=entryBlock(book)
    paperText('block',p || held?'':block)
    $('paper-buy-options').hidden=!!p || held
    $('paper-cancel').hidden=p?.side!=='BUY'
    $('paper-sync').hidden=!p && !held
    $('paper-sell').hidden=!!p || !held
    for (const action of paperActions) $('paper-'+action.slice(6)).disabled=!paperAllowed(action)
    $('paper-mode').disabled=$('paper-buy').disabled
    const hint=p?.status==='SETTLE_FIRST'?'신규 매수 체결은 중지됩니다. 갱신하면 정책 변경 전 마감 봉을 정산하고 잔여분을 취소합니다.':
      p?.side==='SELL'?'보호 매도는 취소할 수 없습니다. 후속 봉에서 갱신해야 체결됩니다.':
      p?'체결 가능 봉 마감 후에는 먼저 갱신하세요.':held?'새 확정봉이 있으면 매도 요청 전에 갱신하세요.':''
    paperText('guide',hint?hint+' 200봉 이내 수동 갱신을 권장합니다.':'')
    if (displayedBook===book) return
    if (displayedBook?.proposal?.seq!==q?.seq) $('paper-mode').value='MARKET'
    displayedBook=book
    const status=s=>Object.hasOwn(paperStatuses,s)?paperStatuses[s]:s
    paperText('status',p?paperSides[p.side]+' · '+status(p.status):held?'보유 중':q?'7인 최종 의견 · '+decision[q.decision]:'7인 회의 대기')
    const proposal=$('paper-proposal')
    proposal.replaceChildren()
    if (q) {
      add(proposal,'b','7인 최종 의견 #'+q.seq+' · '+decision[q.decision])
      add(proposal,'small',q.source+' · '+stamp(q.close_ms)+' 마감')
      if (q.eligible) {
        add(proposal,'p',display(q.quantity)+' BTC · 신호 종가 '+display(q.price)+' USDT')
        add(proposal,'b','비용 포함 예상액 '+display(q.estimate)+' USDT')
      }
    } else add(proposal,'b','아직 제출된 7인 최종 의견이 없습니다.')
    const pending=$('paper-pending')
    pending.replaceChildren()
    if (p) {
      add(pending,'b',paperSides[p.side]+' #'+p.seq+' · '+status(p.status))
      if (p.side==='SELL' && book.exit_reason) add(pending,'p','보호 매도 · '+explainPaper(book.exit_reason))
      add(pending,'p',(p.limit===null?'시장가':'지정가 '+display(p.limit)+' USDT')+
        ' · 미체결 '+display(p.remaining)+' / '+display(p.quantity)+' BTC')
      for (const [label,value] of [['요청',p.created_ms],['첫 체결 가능 봉 마감',p.first_close_ms],['만료',p.expires_ms]])
        add(pending,'small',label+' · '+stamp(value))
    }
    const stop=book.drawdown_halted?' · 낙폭 정지':book.daily_stopped?' · 마감 당시 일일 손실 정지':''
    paperText('asof',book.close_ms?stamp(book.close_ms)+' 마감 · '+display(book.price)+' USDT'+stop:'초기 잔고')
    const balance=$('paper-balance')
    balance.replaceChildren()
    for (const [key,label] of [['equity','평가 자산'],['cash','현금'],['quantity','보유량 (BTC)'],
      ['average_entry','평균 진입가'],['realized','실현 손익'],['unrealized','미실현 손익'],['fees','수수료'],
      ['spread','스프레드'],['slippage','슬리피지'],['day_open','일일 기준액'],['peak','최고 평가액']]) {
      const cell=add(balance,'div')
      add(cell,'dt',label)
      add(cell,'dd',key==='average_entry' && !held?'—':display(book[key]))
    }
    paperPerformance(book.closed)
    const history=$('paper-history')
    history.replaceChildren()
    if (!book.history.length) add(history,'li','처리 이력이 없습니다.')
    for (const event of book.history) {
      const item=add(history,'li')
      add(item,'b','#'+event.seq+' · '+(paperSides[event.side]||'평가')+' · '+status(event.status))
      add(item,'small',stamp(event.at_ms))
      if (event.quantity>0) add(item,'p',display(event.quantity)+' BTC × '+display(event.price)+' USDT · 수수료 '+display(event.fee)+' USDT')
      if (event.reason) add(item,'small',explainPaper(event.reason))
    }
  }

  const auditPanel=$('team-audit'), auditQueue=$('audit-queue')
  const floorRoot=$('private-floor')
  function openOpinion(name) {
    const row=Array.from(content.querySelectorAll('#desk-team details[data-agent]')).find(n=>n.dataset.agent===name)
    if (row && tab==='team') {
      row.open=true
      row.querySelector('summary').focus({preventScroll:true})
      const body=$('desk-body')
      body.scrollTop+=row.getBoundingClientRect().top-body.getBoundingClientRect().top-8
    }
  }
  const room=createResearchFloor(floorRoot,{
    onSelect:openOpinion,
    onReceipt:openSeatReceipt,
    // Only the validated purpose label and frozen opinion link are needed.
    agenda:team=>agendaFor(team)?.map(({purpose,agent,status,reference})=>
      ({label:purposes[purpose][0],agent,status,reference}))
  })
  let roomOwner=null, roomExpiry=null, firstWorkJournal=null
  function hideRoom() {
    room.clear()
    roomOwner=roomExpiry=null
    floorRoot.replaceChildren()
    floorRoot.hidden=true
    if (firstWorkJournal) $('team-purpose-picker').before(floorRoot)
    firstWorkJournal=null
  }
  function drawRoom(info=null) {
    if (tab!=='team' || !journal?.owner || document.hidden || !dialog.open ||
        !Number.isFinite(journal.session_expires) || !(journal.session_remaining_ms>0)) return hideRoom()
    if (firstWorkJournal && (firstWorkJournal!==journal || journal.team)) hideRoom()
    // A redraw cannot start a preview or refresh its deadline. Only watch can.
    if (!journal.team && !info) {
      if (!firstWorkJournal) hideRoom()
      return
    }
    // The open-room preference belongs only to this authenticated visit.
    if (roomOwner!==journal.owner || roomExpiry!==journal.session_expires || !floorRoot.firstElementChild) hideRoom()
    roomOwner=journal.owner
    roomExpiry=journal.session_expires
    floorRoot.hidden=false
    if (!journal.team) {
      if (!firstWorkJournal) work.after(floorRoot)
      firstWorkJournal=journal
      if (!room.showWork(info,data.office===true)) hideRoom()
      return
    }
    if (!journal.scene || journal.scene_error || !room.show(journal.scene,journal.team,journal.version,data.office===true)) {
      room.clear()
      floorRoot.textContent='저장된 회의와 재생 정보를 대조할 수 없습니다. 아래 회의록을 확인하거나 데스크를 다시 여세요.'
    }
  }
  let auditData=null, auditZone='', archiveTask=null, auditClose=0
  const archiveButton=$('archive-save'), archiveStatus=$('archive-status'), archiveRefresh=$('archive-refresh')
  const libraryButton=$('library-save')
  const archiveRead=$('archive-read'), archiveFiltered=$('archive-filtered-save'), archiveClose=$('archive-close')
  const archiveFilter=$('archive-filter'), archivePurpose=$('archive-purpose'), archiveItems=$('archive-items')
  const archivePrev=$('archive-prev'), archiveNext=$('archive-next'), archiveSize=10
  const omissions=$('archive-omissions'), excluded=$('archive-excluded')
  let archiveView=null
  function archiveNotice(message='',retry=false) {
    archiveView=null
    omissions.hidden=true
    omissions.open=false
    omissions.querySelector('summary').textContent=''
    excluded.replaceChildren()
    archiveFilter.value=archivePurpose.value='all'
    $('archive-result').hidden=$('archive-nav').hidden=archiveFiltered.hidden=$('archive-selection').hidden=true
    $('archive-count').textContent=''
    $('archive-summary').replaceChildren()
    archiveItems.replaceChildren()
    archiveStatus.textContent=message
    archiveStatus.toggleAttribute('data-error',retry)
    archiveRefresh.hidden=!retry
  }
  function showOmissions(coverage) {
    for (const r of coverage) {
      if (r.state==='INCLUDED') continue
      const item=add(excluded,'li')
      item.dataset.state=r.state
      add(item,'strong','시작 #'+r.seq+(r.round_seq!==r.seq?' · 마지막 재분석 #'+r.round_seq:''))
      add(item,'span',coverageReasons[r.state])
      const trail=[]
      if (r.review_seq) trail.push('검토 #'+r.review_seq)
      if (r.finish_seq) trail.push('종료 #'+r.finish_seq)
      if (r.round_audit_seq) trail.push('분석 평가 #'+r.round_audit_seq)
      if (r.review_audit_seq) trail.push('검토 평가 #'+r.review_audit_seq)
      if (trail.length) add(item,'small',trail.join(' · '))
    }
    if (!excluded.childElementCount) return
    omissions.querySelector('summary').textContent='제외된 회의 '+excluded.childElementCount+'건 · 사유와 기록 번호'
    omissions.hidden=false
    excluded.scrollTop=0
  }
  function renderArchive(doc,state,purpose,index,links=archiveView.links) {
    const rows=doc.items.filter(r=>(state==='all' || state===archiveState(r,doc.asof_ms)) &&
      (purpose==='all' || (purpose==='unassigned'?!r.purposes:r.purposes?.includes(purpose))))
    const pages=Math.ceil(rows.length/archiveSize)
    const page=Math.max(0,Math.min(index,pages-1))
    archiveView={doc,state,purpose,page,rows,links}
    archiveFilter.value=state
    archivePurpose.value=purpose
    $('archive-count').textContent=pages?'조건 일치 '+rows.length+'건 · '+(page+1)+' / '+pages+'쪽':
      '조건 일치 0건 · 이 조건에 맞는 종료 회의가 없습니다.'
    archiveFiltered.hidden=$('archive-selection').hidden=!pages || (state==='all' && purpose==='all')
    $('archive-nav').hidden=pages<2
    archivePrev.disabled=!page
    archiveNext.disabled=page+1>=pages
    archiveItems.replaceChildren()
    for (const r of rows.slice(page*archiveSize,(page+1)*archiveSize)) {
      const item=add(archiveItems,'li')
      item.dataset.seq=r.seq
      item.dataset.state=archiveState(r,doc.asof_ms)
      add(item,'strong','검토 #'+r.seq+' · '+archiveStates[item.dataset.state])
      const link=links.get(r.seq)
      add(item,'small',(link.seq!==r.initial_seq?'시작 #'+link.seq+' · ':'')+'원본 #'+r.initial_seq+' · 종료 #'+r.finish_seq)
      if (link.round_audit_seq) add(item,'small','독립 분석 평가 #'+link.round_audit_seq)
      add(item,'small',purposeLabel(r))
      add(item,'span',conclusions[r.decision]+' · '+regimes[r.regime]+' · SHIELD '+(r.shield_veto?'거부':'거부권 미발동'))
      add(item,'small','회의 종료 '+shortReport(r.finished_ms))
      const a=r.assessment
      if (a) {
        add(item,'b','30분 가격 변화 '+a.change_pct.toLocaleString('ko-KR',
          {maximumSignificantDigits:4,signDisplay:'exceptZero'})+'%')
        add(item,'small','평가 #'+a.audit_seq+' · '+shortReport(a.recorded_ms))
      } else add(item,'small','평가 구간 종료 '+shortReport(archiveEnd(r)))
    }
  }
  function showArchive({archive:doc,coverage},button,version,prior) {
    const count=doc.items.length, filtered=button===archiveFiltered
    if (!count) {
      archiveNotice((button===archiveRead?'조회할':'저장할')+' 종료 회의가 없습니다. '+
        (doc.total?'전체 '+doc.total+'건 제외 · '+archiveScope:'15인 연구를 시작하고 의장 검토 후 회의를 종료하세요.'))
      showOmissions(coverage)
      return
    }
    archiveNotice('종료 회의 '+count+'건 · 제외 '+(doc.total-count)+'건')
    if (button===archiveRead || prior) {
      showOmissions(coverage)
      const summary=$('archive-summary')
      $('archive-result').hidden=false
      add(summary,'small',shortReport(doc.asof_ms)+' 조회 기준')
      add(summary,'b','전체 시작 '+doc.total+'건 · 수록 '+count+'건 · 제외 '+(doc.total-count)+'건')
      add(summary,'strong',archiveCoverage(doc))
      if (doc.items.some(r=>archiveState(r,doc.asof_ms)==='due'))
        add(summary,'small','구간이 끝난 미평가 회의가 있습니다. 전체 감사 조회에서 미평가 사유를 확인하세요. 시세와 저장 한도를 함께 검사합니다.')
      const links=new Map(coverage.filter(r=>r.state==='INCLUDED').map(r=>[r.review_seq,r]))
      renderArchive(doc,prior?.state??'all',prior?.purpose??'all',prior?.page??0,links)
    }
    if (button===archiveRead) return
    if (filtered && !archiveView.rows.length) {
      archiveStatus.textContent='다시 확인한 결과 조건에 맞는 회의가 없어 저장하지 않았습니다.'
      return
    }
    saveFile(archiveText(doc,null,filtered?archiveView:null),'text/plain;charset=utf-8',
      'space-bar-committee-'+(filtered?'filtered-':'')+'v'+version+'.txt')
    if (filtered) archiveStatus.textContent='조건 일치 '+archiveView.rows.length+'건'
    archiveStatus.textContent+=' · TXT 저장 요청 완료'
  }
  async function browseArchive(event) {
    const button=event.currentTarget, view=archiveView
    const filtering=button===archiveFilter || button===archivePurpose
    if (!view || button.disabled || (!filtering && !event.isTrusted) || archiveTask || !archiveAllowed()) return
    const state=archiveFilter.value, purpose=archivePurpose.value
    if (!(state==='all' || code(archiveStates,state)) ||
        !(['all','unassigned'].includes(purpose) || code(purposes,purpose))) return
    if (!await signedIn() || archiveTask || view!==archiveView || state!==archiveFilter.value ||
        purpose!==archivePurpose.value || !archiveAllowed()) return
    renderArchive(view.doc,state,purpose,filtering?0:view.page+(button===archivePrev?-1:1))
    if (!filtering) $('archive-count').scrollIntoView({block:'nearest'})
  }
  archiveFilter.onchange=archivePurpose.onchange=archivePrev.onclick=archiveNext.onclick=browseArchive
  archiveClose.onclick=event=>{
    if (!event.isTrusted || !archiveView || archiveTask || !archiveAllowed()) return
    archiveNotice()
    archiveRead.focus()
  }
  const tradeItems=$('trade-items'),tradeButton=$('trade-review'),tradeExport=$('trade-export')
  const orderItems=$('order-items'),orderButton=$('order-review'),orderExport=$('order-export')
  const reviewNotice=prefix=>(message='',retry=false)=>{
    $(prefix+'-status').textContent=message
    $(prefix+'-status').toggleAttribute('data-error',retry)
    $(prefix+'-refresh').hidden=!retry
    $(prefix+'-items').replaceChildren()
    $(prefix+'-export').hidden=true
  }
  const orderNotice=reviewNotice('order'),tradeNotice=reviewNotice('trade')
  const submissionLibrary=$('history-library')
  const historyButton=$('audit-history'), historyExport=$('history-export'), historyItems=$('history-items')
  const previous=$('history-prev'), nextPage=$('history-next'), historyClose=$('history-close')
  const historyMessage=reviewNotice('history')
  const historyFilters=[
    [$('history-kind'),historyKinds,historyKind],
    [$('history-state'),historyStates,historyState],
    [$('history-origin'),historyOrigins,historyOrigin]
  ]
  for (const [control,labels] of historyFilters) {
    for (const [key,label] of Object.entries(labels)) add(control,'option',label).value=key
    control.onchange=browseHistory
  }
  const historySelection=()=>historyFilters.map(([control])=>control.value)
  const checkButton=$('history-check'), checkStatus=$('history-check-status')
  const diagnosis=$('history-diagnosis')
  let fullAudit=null, page=0, checkedPrices=null
  // Only remember a checked batch for this owner snapshot and price close.
  const fullBatches=new WeakMap()
  const sealedGuide='마지막 평가 저장 완료 · SHIELD 긴급 정지 유지 · 개인 기록은 읽기 전용입니다.'
  const spaceGuide='개인 기록 한도 초과로 전체 묶음을 저장할 수 없습니다. 전체 감사 조회에서 ‘미평가 사유 확인’을 누르면 미저장 평가 첫 쪽에서 일부 저장 가능 여부를 확인할 수 있습니다. 기존 감사 JSON을 내보내도 저장 공간은 늘지 않습니다.'
  const noAuditSpace=()=>journal && fullBatches.has(journal) && fullBatches.get(journal)===data.market?.close_ms
  function checkNotice(text='',retry=false) {
    const offered=checkedPrices?.prefix
    checkedPrices=null
    diagnosis.hidden=true
    diagnosis.replaceChildren()
    checkStatus.textContent=text
    delete checkStatus.dataset.blocked
    $('history-refresh').hidden=!retry
    for (const node of historyItems.querySelectorAll('[data-check],[data-check-info]')) node.remove()
    if (offered && journal?.audit && tab==='team') updateAuditAction(journal.audit)
  }
  // Take all dates and kinds from the same
  // validated, unfiltered owner snapshot, including rows beyond the first page.
  function checkWindows({close,bySeq}) {
    const gaps=new Map(), urgent=new Map()
    for (const e of fullAudit.audit.items) {
      const state=bySeq.get(e.seq)
      if (state!=='GAP' && state!=='DIRECT') continue
      const remaining=200-(close-e.close_ms)/300000
      if (state==='DIRECT' && (remaining<0 || remaining>12)) continue
      const groups=state==='GAP'?gaps:urgent
      const key=[e.source,e.close_ms,e.start_ms,e.end_ms].join('/')
      if (!groups.has(key)) groups.set(key,{rows:[],remaining})
      groups.get(key).rows.push(e)
    }
    return {gaps,urgent}
  }
  function showWindows(groups,direct,parent=diagnosis) {
    if (!groups.size) return
    const panel=add(parent,'details')
    const queued=parent!==diagnosis
    panel.id=(queued?'preview-':'history-')+(direct?'urgent':'gaps')
    const windows=[...groups.values()].reverse()
    const count=windows.reduce((sum,w)=>sum+w.rows.length,0)
    const heading=direct?(noAuditSpace()?'직접 시세 만료 임박 ':'직접 평가 우선 '):'시세 공백 '
    add(panel,'summary',(queued?'현재 페이지 · ':'')+heading+groups.size+'구간 · '+count+'건')
    add(panel,'small',direct && checkedPrices?.prefix?.final?'현재 차트에서 곧 빠질 수 있습니다. 미저장 평가에서 마지막 평가를 확인하세요.':
      direct && noAuditSpace()?'현재 차트에서 곧 빠질 수 있는 구간입니다. 개인 기록 한도로 전체 묶음을 저장할 수 없습니다.':direct?
      '현재 차트는 최대 200봉입니다. 실제로는 더 일찍 빠질 수 있으니 위의 ‘성과 평가’로 지금 다시 검증하세요.':
      '발표 중인 1봉과 다음 6봉을 연속으로 확인하지 못했습니다. 아래는 필요한 전체 구간이며 누락된 봉의 수는 알 수 없습니다.')
    if (direct) add(panel,'small','발표 중인 1봉은 검증에만 쓰고 다음 6봉의 가격 변화를 평가합니다.')
    else add(panel,'small','관측 원장 등에서 근거가 확보되면 다시 확인하세요. 복구 여부는 시세 검증 결과에 달려 있습니다.')
    const range=(parent,label,from,to)=>{
      const line=add(parent,'div',null,'check-period')
      add(line,'span',label)
      for (const t of [from,to]) {
        if (t===to) add(line,'span','~')
        add(line,'time',reportClock(t+kstOffset).slice(0,16)).dateTime=new Date(t).toISOString()
      }
    }
    for (const {rows,remaining} of windows) {
      const group=add(panel,'article')
      const {close_ms:base,start_ms:start,end_ms:end}=rows[0]
      if (direct) {
        group.dataset.direct=base
        group.dataset.remaining=remaining
        add(group,'b','200봉 기준 '+(remaining?remaining+'봉 남음':'마지막 봉'))
      } else group.dataset.gap=base
      const list=add(group,'ul')
      for (const row of rows.reverse()) add(list,'li','#'+row.seq+' · '+auditKinds[row.kind])
      range(group,'필요 7봉',base,end)
      range(group,'평가 6봉',start,end)
    }
  }
  function showPreview({preview,page:batch,items,prefix,close_ms},queued,turning,inspection) {
    const {offered,canInspectAll}=inspection
    const panel=add(diagnosis,'details')
    const states=new Map((batch?.items||items).map(e=>[e.seq,e.state]))
    panel.id='history-preview'
    add(panel,'summary','미저장 평가 '+preview.length+'건')
    add(panel,'small','발표 중인 봉을 제외한 다음 6개 확정봉의 가격 변화입니다. 적중률·감사 파일·모의 손익에는 반영하지 않습니다.')
    if (canInspectAll) {
      const all=add(panel,'button','마지막 평가 전체 '+journal.audit.pending+'건 미리보기')
      all.id='preview-all-final'
      all.type='button'
      all.disabled=true
      const status=add(panel,'small','모든 평가 구간이 마감되고 시세와 저장 공간이 확인되어야 합니다. 미리보기로 저장되지는 않습니다.')
      status.id='preview-all-status'
      status.setAttribute('role','status')
      all.onclick=event=>{
        if (event.isTrusted && panel.open && panel.isConnected && !all.disabled && checkedPrices===inspection)
          readReport(all)
      }
    }
    if (prefix) {
      add(panel,'small',prefix.final?
        '남은 미평가 기록을 한 번에 모두 저장합니다. SHIELD 긴급 정지는 유지되며 모의 주문을 만들지 않습니다. 보호 주문과 정산을 위한 저장 공간은 별도입니다.':
        '남은 공간에 아래 목록의 앞 '+prefix.count+'건을 순서대로 저장할 수 있습니다. 나머지는 미평가로 남습니다.')
      if (prefix.all) {
        // The second tap must explicitly acknowledge a read-only journal.
        // A redraw, synthetic click or a restored form value cannot consent.
        const label=add(panel,'label',null,'preview-confirm')
        const confirm=add(label,'input')
        confirm.id='preview-confirm-final'
        confirm.type='checkbox'
        confirm.autocomplete='off'
        confirm.disabled=true
        add(label,'span',prefix.count+'건 저장 후 이 기록이 읽기 전용으로 바뀌는 것을 확인했습니다.')
        label.onclick=event=>{
          if (!event.isTrusted || !panel.open || !panel.isConnected || confirm.disabled || checkedPrices!==inspection)
            return event.preventDefault()
          if (event.target===confirm) {
            inspection.confirmed=confirm.checked
            archiveControls()
          }
        }
        panel.ontoggle=()=>{
          if (!panel.open && panel.isConnected && checkedPrices===inspection) {
            inspection.confirmed=confirm.checked=false
            archiveControls()
          }
        }
      }
      const save=add(panel,'button',prefix.final?'마지막 평가 '+prefix.count+'건 저장':'앞 '+prefix.count+'건 평가 저장')
      save.id='preview-save'
      save.type='button'
      save.disabled=true
      save.onclick=event=>{
        if (event.isTrusted && panel.open && panel.isConnected && !save.disabled)
          send('audit',null,{prefix})
      }
    }
    if (queued) {
      const current=batch?.number||0, last=Math.ceil(queued/checkLimit)
      const nav=add(panel,'div',null,'preview-nav')
      const control=(id,title,to)=>{
        const button=add(nav,'button',title)
        button.id=id
        button.type='button'
        button.disabled=to<0 || to>last
        button.onclick=event=>{
          if (event.isTrusted && panel.isConnected && !button.disabled) readReport(checkButton,to)
        }
      }
      control('preview-previous','이전',current-1)
      add(nav,'span',(current+1)+' / '+(last+1)+'쪽').id='preview-count'
      control('preview-next','다음',current+1)
    }
    if (batch) {
      // Only this page was checked beyond the first batch. Keep these
      // windows separate from the journal's queue and its save order.
      add(panel,'small','대기 목록 중 현재 페이지만 대조했습니다. 일부 저장 가능 여부는 첫 쪽에서 확인하세요.')
      const {gaps,urgent}=checkWindows({close:close_ms,bySeq:states})
      if (gaps.size || urgent.size) add(panel,'small','Bybit BTCUSDT · 5분봉 · KST')
      showWindows(urgent,true,panel)
      showWindows(gaps,false,panel)
      for (const {seq,state} of batch.items) {
        if (state==='GAP' || state==='CONFLICT') add(panel,'small','#'+seq+' · '+checkLabels[state])
      }
    }
    const subjects=new Map(fullAudit.audit.items.map(e=>[e.seq,e]))
    let group=panel
    for (const [index,score] of preview.entries()) {
      // Keep the entire verified list in order but defer the agent rows and
      // collapse later groups on small screens. No further price requests.
      if (prefix?.all && index%checkLimit===0) {
        group=add(panel,'details')
        const last=Math.min(index+checkLimit,preview.length)
        add(group,'summary',(index+1)+(last>index+1?'~'+last:'')+'번째 평가')
        group.open=!index
      }
      const e=subjects.get(score.seq)
      const box=add(group,'details')
      box.dataset.previewSeq=e.seq
      const title=add(box,'summary','#'+e.seq+' · '+auditKinds[e.kind])
      if (prefix) add(title,'small',prefix.final?'마지막 평가에 포함':
        offered.has(e.seq)?'앞 '+prefix.count+'건에 포함':'이번 저장에서 제외')
      add(title,'small','30분 가격 변화 '+display(score.change_pct)+'%')
      const details=()=>{
        add(box,'small','Bybit BTCUSDT · '+checkLabels[states.get(e.seq)].split(' · ')[1])
        add(box,'small',stamp(e.start_ms)+' ~ '+stamp(e.end_ms))
        auditPrices(box,{...score,kind:e.kind})
        auditRows(box,score.rows,e.kind==='SUBMIT')
      }
      if (prefix?.all) box.addEventListener('toggle',details,{once:true})
      else details()
    }
    diagnosis.hidden=false
    if (turning) {
      panel.open=true
      panel.querySelector('summary').focus({preventScroll:true})
      panel.scrollIntoView({block:'start'})
    }
  }
  function showCheck(doc,turning) {
    const states=doc.items.map(e=>e.state)
    const count=state=>states.filter(s=>s===state).length
    const gap=count('GAP'), conflict=count('CONFLICT'), queued=count('QUEUED'), quoted=count('SUBMISSION')
    const possible=states.length-gap-conflict-queued
    const blocked=doc.save_blocked==='TEAM_CAPACITY'
    if (blocked) fullBatches.set(journal,doc.close_ms)
    else fullBatches.delete(journal)
    const lines=[shortReport(doc.asof_ms)+' 대조 · 전체 미평가 중 마감 '+states.length+'건',
      (blocked?'시세 확인 ':'평가 가능 ')+possible+'건 · 미저장']
    if (blocked) lines.push('개인 기록 한도 초과 · 아래에서 미저장 평가를 펼쳐 확인하세요.')
    if (quoted) lines.push('후속 7인 제출 시세 '+quoted+'건')
    // A missing or disputed price can interrupt the sequence. Only the
    // validated preview order identifies the rows in a current offer.
    const offered=new Set(doc.prefix?doc.preview.slice(0,doc.prefix.count).map(e=>e.seq):[])
    const canInspectAll=blocked && queued>0 && !doc.page && !newerHeads.has(journal) &&
      finalAuditReady(journal,journal.audit.pending,true)
    const result={close:doc.close_ms,prefix:doc.prefix,offered,queuedPage:!!doc.page,canInspectAll,
      asof:doc.asof_ms,preview:doc.preview,
      bySeq:new Map(doc.items.map(e=>[e.seq,e.state]))}
    if (doc.prefix) lines.push(doc.prefix.final?'남은 '+doc.prefix.count+'건 전부를 마지막 평가로 저장할 수 있습니다.':
      '앞 '+doc.prefix.count+'건은 미저장 평가에서 묶어서 저장할 수 있습니다.')
    const {gaps,urgent}=checkWindows(result)
    if (urgent.size) lines.push((blocked?'직접 시세 만료 임박 ':'직접 평가 우선 ')+urgent.size+'구간 · 200봉 한도 임박')
    if (gap) lines.push('확정봉 누락 '+gap+'건 · 시세 공백 '+gaps.size+'구간')
    if (conflict) lines.push('시세 대조 실패 '+conflict+'건 · Bybit 원본과 관측 기록의 일치를 확인하세요.')
    if (queued) lines.push(blocked?'추가 '+queued+'건 · 미저장 평가에서 쪽별로 확인할 수 있습니다.':'다음 평가 대기 '+queued+'건 · 이번 24건을 평가한 뒤 다시 확인하세요.')
    if (possible && !blocked) lines.push('상단의 성과 평가를 누르면 시세를 다시 검증하고 저장합니다.')
    result.summary=lines.join(' · ')
    checkNotice(result.summary)
    if (blocked) checkStatus.dataset.blocked='capacity'
    if (blocked) showPreview(doc,queued,turning,result)
    checkedPrices=result
    updateAuditAction(journal.audit)
    if (gaps.size || urgent.size) {
      add(diagnosis,'small','전체 대조 기준 · Bybit BTCUSDT · 5분봉 · KST'+(queued?' · 대기 목록 제외':''))
      showWindows(urgent,true)
      showWindows(gaps,false)
      if (!blocked && journal.schedule?.available===true && !$('team-schedule').hidden)
        add(diagnosis,'small','누락 예방 · 서버 자동 회의에서 ‘5분마다 사후 평가 확인’을 선택할 수 있습니다. 서버 실행과 유효한 로그인 세션, 최신 Bybit 시세가 필요합니다.')
      diagnosis.hidden=false
    }
    showPage(page)
  }
  function historyNotice(message='',retry=false) {
    if (fullAudit) schedule.historyRows(journal)
    fullAudit=null
    $('history-calls').replaceChildren()
    $('history-calls').hidden=true
    $('history-calls').open=false
    checkNotice()
    page=0
    historyMessage(message,retry)
    $('history-summary').replaceChildren()
    for (const [control] of historyFilters) control.value='all'
    $('history-controls').hidden=$('history-nav').hidden=historyClose.hidden=true
    previous.disabled=nextPage.disabled=true
    if (archiveAllowed()) updateAuditAction(journal.audit)
  }
  function summarizeHistory(rows) {
    const summary=$('history-summary')
    summary.replaceChildren()
    for (const [,labels,category] of historyFilters) {
      const line=add(summary,'div')
      for (const [key,label] of Object.entries(labels)) {
        const n=rows.filter(e=>category(e)===key).length
        add(line,'span',label+' '+n+'건').dataset.key=key
      }
    }
    if (rows.some(e=>e.status==='READY'))
      add(summary,'small','마감 후 미평가 기록은 시세 대조가 필요합니다. 성과 평가에서 확인한 기록만 저장합니다.')
  }
  function showPage(index,saved=false) {
    if (!fullAudit) return
    const {audit,asof_ms:asof}=fullAudit
    const choices=historySelection()
    const rows=audit.items.filter(e=>historyFilters.every(([,labels,category],i)=>
      choices[i]==='all' || (code(labels,choices[i]) && choices[i]===category(e))))
    const pages=Math.ceil(rows.length/pageSize)
    page=Math.max(0,Math.min(index,pages-1))
    const start=page*pageSize
    const status=$('history-status')
    status.textContent='전체 '+audit.total+'건 · '+(pages?'조건 일치 '+rows.length+'건 · '+(page+1)+' / '+pages+'쪽':
      '조건에 맞는 기록이 없습니다.')+(saved?' · 전체 JSON 저장 요청 완료':'')
    add(status,'small',shortReport(asof)+' 조회 기준')
    previous.disabled=!page
    nextPage.disabled=page+1>=pages
    $('history-controls').hidden=historyExport.hidden=historyClose.hidden=false
    $('history-nav').hidden=pages<2
    auditItems(rows.slice(start,start+pageSize),historyItems)
  }
  async function openScheduled(entry) {
    const current=journal
    if (archiveTask || !current?.schedule?.history.includes(entry) || auditPanel.hidden) return
    auditPanel.open=true
    archiveControls()
    if (!archiveAllowed() || historyButton.disabled) return
    $('history-status').scrollIntoView({block:'center'})
    await readReport(historyButton)
    if (current!==journal || !archiveAllowed() || archiveTask || !fullAudit) return
    const review=schedule.assessment(entry,current,fullAudit.audit)
    if (!review) {
      historyNotice('예약 기록과 전체 감사의 분석·검토 번호 또는 시세가 일치하지 않습니다.',true)
      return
    }
    showPage(Math.floor(fullAudit.audit.items.indexOf(review)/pageSize))
    const detail=historyItems.querySelector('details[data-seq="'+review.seq+'"]')
    detail.open=true
    detail.querySelector('summary').focus({preventScroll:true})
    detail.scrollIntoView({block:'start'})
  }
  function showCalls(calls,doc) {
    const box=$('history-calls')
    if (calls?.length===0) return
    box.hidden=historyClose.hidden=false
    if (!calls) {
      add(box,'summary','7인 소집 기록 연결 불가')
      add(box,'small','회의 번호나 기준 봉을 확인할 수 없습니다. 개인 기록을 새로고침하세요. 제출 감사는 별도로 확인할 수 있습니다.')
      return
    }
    const labels={SUBMITTED:'제출 완료',OPEN:'미제출 · 진행 중',EXPIRED:'미제출 · 기준 봉 만료',REPLACED:'미제출 · 재소집'}
    const submitted=new Map(doc.audit.items.filter(e=>e.kind==='SUBMIT').map(e=>[e.seq,e]))
    add(box,'summary','7인 소집 '+calls.length+'건 · 제출 '+submitted.size+'건 · 미제출 '+(calls.length-submitted.size)+'건')
    add(box,'small',shortReport(doc.asof_ms)+' 조회 기준 · 소집 당시 COMMANDER 의견은 평가 대상이 아닙니다. 소집 내역은 감사 JSON에서 제외됩니다.')
    const select=add(box,'select'), card=add(box,'div')
    select.setAttribute('aria-label','7인 소집 기록')
    card.setAttribute('aria-live','polite')
    for (const c of calls) add(select,'option','소집 #'+c.seq+' · '+labels[c.state]).value=String(c.seq)
    const ready=c=>select.isConnected && !archiveTask && archiveAllowed() && select.value===String(c.seq)
    function show(c) {
      card.replaceChildren()
      add(card,'b','소집 #'+c.seq+' · '+labels[c.state])
      add(card,'small',shortReport(c.created_ms)+' 소집')
      add(card,'small',c.source+' · '+shortReport(c.close_ms)+' 마감')
      add(card,'span','소집 당시 '+decision[c.initial]+' · 추가 분석 '+c.runs+'회 · 질문 '+c.questions+'회')
      const item=submitted.get(c.submit_seq)
      if (!item) {
        const guide={OPEN:'7인 회의에서 의견을 검토하고 제출하세요.',EXPIRED:'최신 봉을 확인한 뒤 다시 소집하세요.',
          REPLACED:'다음 소집 기록을 확인하세요.'}
        add(card,'small','최종 제출이 없어 평가와 모의 주문 대상에서 제외됩니다. '+guide[c.state])
        return
      }
      add(card,'span','최종 #'+item.seq+' · '+(decision[item.decision] || '확인 불가')+' · '+auditStatuses[item.status])
      const jump=add(card,'button','필터 초기화 후 제출 #'+item.seq+' 보기')
      jump.type='button'
      jump.onclick=async event=>{
        if (!event.isTrusted || !ready(c) || !await signedIn() || !ready(c) || fullAudit!==doc) return
        for (const [control] of historyFilters) control.value='all'
        showPage(Math.floor(doc.audit.items.indexOf(item)/pageSize))
        const detail=historyItems.querySelector('details[data-seq="'+item.seq+'"]')
        detail.open=true
        detail.querySelector('summary').focus({preventScroll:true})
        detail.scrollIntoView({block:'start'})
      }
    }
    select.onchange=async()=>{
      const c=calls[select.selectedIndex]
      if (!c || !ready(c) || !await signedIn() || !ready(c)) return
      show(c)
    }
    show(calls[0])
  }
  function showHistory({audit_history,calls},download,version,index,choices,anchors) {
    const doc={...audit_history,anchors}
    if (!doc.audit.total) {
      historyNotice('감사 기록이 없습니다.')
      return showCalls(calls,doc)
    }
    showCalls(calls,doc)
    fullAudit=doc
    schedule.historyRows(journal,doc.audit)
    if (choices) historyFilters.forEach(([control],i)=>{control.value=choices[i]})
    summarizeHistory(doc.audit.items)
    showPage(index,download)
    updateAuditAction(journal.audit)
    if (download) saveJson(doc.audit,'space-bar-audit-all-v'+version+'.json')
  }
  historyClose.onclick=event=>{
    if (!event.isTrusted || (!fullAudit && $('history-calls').hidden) || archiveTask || !archiveAllowed()) return
    historyNotice()
    historyButton.focus()
  }
  previous.onclick=nextPage.onclick=browseHistory
  async function browseHistory(event) {
    const control=event.currentTarget, filter=historyFilters.some(([node])=>node===control)
    if ((!filter && !event.isTrusted) || !fullAudit || archiveTask || !archiveAllowed() || control.disabled) return
    const current=fullAudit, index=page, choices=historySelection()
    if (!await signedIn() || archiveTask || current!==fullAudit || index!==page || !archiveAllowed() ||
        !sameAudit(choices,historySelection())) return
    showPage(filter?0:index+(control===previous?-1:1))
    if (!filter) $('history-status').scrollIntoView({block:'nearest'})
  }
  const shortReport=n=>(reportClock(n+kstOffset).slice(0,19)+' KST').replaceAll(' ','\u00a0')
  const outcomes=createOutcomes({add,available:()=>!archiveTask && archiveAllowed(),signedIn,decision,
    auditStatuses,paperStatuses,explainPaper,tradeCause,tradeCost,shortReport,reportTime,display,saveFile})
  const recallPanel=$('recall-panel'), recallRound=$('recall-round'), recallRead=$('recall-read')
  const recallReference=$('recall-reference')
  const recallSave=$('recall-save'), recallFilter=$('recall-filter'), recallItems=$('recall-items')
  const recallStatus=$('recall-status'), recallPrev=$('recall-prev'), recallNext=$('recall-next')
  const recallBallots=$('recall-ballots'), recallRole=$('recall-role'), comparisonBox=$('recall-comparison')
  const series=$('recall-series'), seriesFields=$('recall-series-fields')
  for (const name of researchers) add(recallRole,'option',name).value=name
  let ballots=null
  const recallSize=10
  let recallData=null, recallPage=0, recallTask=null, recallEditing=false
  function recallNotice(message='',retry=false) {
    recallData=null
    series.open=false
    seriesFields.replaceChildren()
    recallReference.disabled=$('recall-reference-tools').hidden=true
    ballots=null
    recallRole.value=''
    comparisonBox.hidden=true
    recallBallots.hidden=false
    recallPage=0
    recallStatus.textContent=message
    recallStatus.toggleAttribute('data-error',retry)
    $('recall-refresh').hidden=!retry
    $('recall-result').hidden=$('recall-nav').hidden=true
    $('recall-count').textContent=''
    recallPurpose.value=recallFilter.value='all'
    recallItems.replaceChildren()
  }
  function recallDefault() {
    if (!recallPanel.open || !archiveAllowed() || recallRound.value) return
    const recent=journal.audit.items.find(canRecall)
    const latest=study()
    recallRound.value=recent?.seq ?? (latest?.source==='BYBIT'?latest.seq:'')
  }
  function closeRecall() {
    if (recallTask && archiveTask===recallTask) {
      recallTask.abort()
      archiveTask=null
    }
    recallTask=null
    recallEditing=false
    recallRound.value=''
    recallNotice()
  }
  function openRecall(seq) {
    auditPanel.open=recallPanel.open=true
    recallRound.value=seq
    archiveControls()
    readReport(recallRead)
    recallPanel.scrollIntoView({block:'start'})
  }
  // The server uses the selected historical cutoff, never the filtered list,
  // the displayed REVIEW grade or a remembered subset of earlier meetings.
  function seriesQuestions(doc) {
    if (journal?.audit_sealed) return add(seriesFields,'small',sealedGuide)
    const round=briefData?.rounds.find(r=>r.seq===doc.round_seq && r.source==='BYBIT')
    if (!round) return add(seriesFields,'small','MEMORY 질문은 최근 연구 12회차에서만 가능합니다.')
    if (!round.remaining) return add(seriesFields,'small','이 분석의 업무·질문 12건을 모두 사용했습니다.')
    if (study()?.seq===round.seq && study().paused)
      return add(seriesFields,'small','회의를 재개한 뒤 MEMORY에 질문할 수 있습니다.')
    add(seriesFields,'small','MEMORY가 분석 #'+round.seq+' 기준 시점 전에 종료된 회의의 최종 재분석을 확인합니다. 아래 목록 필터는 적용하지 않습니다.')
    add(seriesFields,'small','BTC 예측 방향을 바꾼 경우만 담당자별로 최신순으로 비교합니다. 30분 평가 구간이 겹치면 이전 건은 제외합니다.')
    const label=add(seriesFields,'label','수정 효과를 볼 담당자')
    const role=add(label,'select')
    role.id='recall-series-role'
    role.autocomplete='off'
    add(role,'option','담당자 선택').value=''
    for (const name of researchers) add(role,'option',name).value=name
    const ask=add(seriesFields,'button','수정 효과 질문 채우기')
    ask.id='recall-series-ask'
    ask.disabled=true
    add(seriesFields,'small','전체 15명 중 수정 후 방향이 두 번 이상 빗나간 담당자를 확인합니다.')
    const repeat=add(seriesFields,'button','전체 반복 오류 질문 채우기')
    repeat.id='recall-series-repeat'
    const note=add(seriesFields,'small')
    note.id='recall-series-note'
    note.setAttribute('role','status')
    role.onchange=()=>{
      ask.disabled=!researchers.includes(role.value)
      note.textContent=''
    }
    for (const button of [ask,repeat]) {
      button.type='button'
      button.setAttribute('aria-controls','brief-form')
      button.onclick=event=>{
        const name=role.value, all=button===repeat
        const ready=()=>series.open && recallPanel.open && doc===recallData &&
          (all || (name===role.value && researchers.includes(name)))
        const prompt=all?'당시 보관함 기준 15인 여러 회의에서 의견 수정 후 반복 오류를 알려줘.':
          '당시 보관함 기준 15인 '+name+'의 여러 회의 의견 수정 효과를 알려줘.'
        preparePrediction(event,round,note,ready,prompt)
      }
    }
  }
  // Both sources are tied to the selected cutoff, never today's archive.
  // The meeting number in the question is the REVIEW sequence.
  function recallPrediction(item,doc,row) {
    if (journal?.audit_sealed) return
    // The REVIEW and the REVISE it approved are evaluated independently.
    // An older analysis can be outside the latest 30 audit subjects.
    const analysis=(fullAudit?.audit || journal.audit).items.find(e=>e.seq===row.initial_seq)
    const compare=analysis?analysis.kind==='REVISE':row.initial_seq>=3
    if (!row.assessment && !compare) return
    // A retained assessment can outlive its review at the memory cap.
    // Only the server can verify the original finish against the cutoff.
    let mode='archive'
    if (doc.assessed.includes(row.seq)) {
      if (doc.included.includes(row.seq)) mode='memory'
      else if (doc.memory_count===100) mode='assessment'
    }
    const round=briefData?.rounds.find(r=>r.seq===doc.round_seq)
    if (!round) return add(item,'small','MEMORY 질문은 최근 연구 12회차에서만 가능합니다.')
    const available=()=>recallPanel.open && doc===recallData
    if (row.assessment) predictionForm(item,round,row.seq,false,available,mode)
    if (!compare || !round.remaining || (study()?.seq===round.seq && study().paused)) return
    const panel=add(item,'details',null,'recall-revision')
    add(panel,'summary',analysis?'의견 수정 전후 비교':'의견 수정 이력 확인')
    add(panel,'small','분석 #'+round.seq+' 당시 보관함 · 회의 #'+row.seq+' · '+
      (analysis?'재분석 #':'분석 #')+row.initial_seq)
    add(panel,'small','재분석 평가가 있으면 수정 전후의 예측을 같은 30분 구간의 BTC 가격 방향과 비교합니다.')
    const role=add(add(panel,'label','비교할 담당자'),'select',null,'recall-revision-agent')
    add(role,'option','담당자 선택').value=''
    for (const name of researchers) add(role,'option',name).value=name
    if (researchers.includes(recallRole.value)) role.value=recallRole.value
    const ask=add(panel,'button','MEMORY에 비교 질문 채우기','recall-revision-ask')
    ask.type='button'
    ask.setAttribute('aria-controls','brief-form')
    const note=add(panel,'small')
    note.setAttribute('role','status')
    role.onchange=()=>{
      ask.disabled=!researchers.includes(role.value)
      note.textContent=''
    }
    role.onchange()
    ask.onclick=event=>{
      const name=role.value
      preparePrediction(event,round,note,()=>panel.open && available() && name===role.value &&
        researchers.includes(name),'당시 보관함 기준 15인 회의 #'+row.seq+'에서 '+name+' 의견 변경이 맞았어?')
    }
  }
  async function preparePrediction(event,round,note,available,prompt) {
    const button=event.currentTarget
    const ready=()=>button.isConnected && !button.disabled && available() && !archiveTask &&
      archiveAllowed() && !journal.audit_sealed && briefData===journal.dialogue && briefData?.rounds.includes(round) &&
      round.remaining>0 && !(study()?.seq===round.seq && study().paused)
    if (!event.isTrusted || !ready() || !await signedIn() || !ready()) return
    if (draft || replySeq || question.value || $('team-question').value) {
      note.textContent='작성 중인 질문을 먼저 보내거나 입력을 지우고 후속 질문을 해제하세요.'
      note.scrollIntoView({block:'nearest'})
      return
    }
    note.textContent=''
    openBrief({agent:'MEMORY',roundSeq:round.seq,question:prompt})
  }
  function submissionPrediction(box,row,audit,archived) {
    if (journal.audit_sealed) return add(box,'small',sealedGuide)
    // Keep the newest cutoff selected even when it is blocked. An older
    // meeting can have different prices or orders and needs an explicit choice.
    const rounds=journal.dialogue?.rounds.filter(r=>r.source===row.source &&
      r.seq>row.seq && r.close_ms>row.published_ms)
    if (!rounds?.length) return add(box,'small',row.status==='SCORED'?
      '평가를 저장한 뒤 다음 확정봉으로 연구 회의를 열면 MEMORY에 질문할 수 있습니다.':
      '제출 이후 새 확정봉으로 연구 회의를 열면 MEMORY에 모의 주문과 손익을 물어볼 수 있습니다.')
    const current=()=>box.open && audit===(archived?fullAudit?.audit:auditData)
    const graded=r=>row.status==='SCORED' && r.seq>row.audit_seq && r.close_ms>row.recorded_ms
    function render(target,round,available) {
      predictionForm(target,round,row.seq,true,available,graded(round)?'memory':'paper')
    }
    if (rounds.length===1) return render(box,rounds[0],current)
    const label=add(box,'label','MEMORY에 물어볼 연구 회차','recall-round-label')
    const select=add(label,'select',null,'recall-round')
    select.autocomplete='off'
    for (const r of rounds) {
      const state=!r.remaining?'질문 소진':study()?.seq===r.seq && study().paused?'일시정지':
        graded(r)?'평가 후':'평가 전'
      // Leave room for the native iOS disclosure arrow. The full timestamp,
      // including the year, stays in the live status directly below.
      const stamp=reportClock(r.close_ms+kstOffset)
      const option=add(select,'option','#'+r.seq+' '+stamp.slice(5,16).replace('-','/')+' '+state)
      option.value=r.seq
      option.setAttribute('aria-label','#'+r.seq+' · '+stamp.slice(0,16)+' KST · '+state)
    }
    const target=add(box,'div')
    select.value=rounds[0].seq
    function choose() {
      target.replaceChildren()
      const round=rounds.find(r=>String(r.seq)===select.value)
      if (!round) return
      const cutoff=add(target,'small','분석 #'+round.seq+' · '+shortReport(round.close_ms)+' 마감 전 기록')
      cutoff.setAttribute('role','status')
      render(target,round,()=>current() && select.value===String(round.seq))
    }
    select.onchange=choose
    choose()
  }
  function predictionForm(item,round,seq,seven,available,mode='memory') {
    if (!round.remaining) return add(item,'small','이 분석의 업무·질문 12건을 모두 사용했습니다.')
    if (study()?.seq===round.seq && study().paused)
      return add(item,'small','회의를 재개한 뒤 MEMORY에 질문할 수 있습니다.')
    const archiveOnly=mode==='archive', paperOnly=mode==='paper'
    const panel=add(item,seven?'div':'details',null,archiveOnly?'recall-archive-prediction':'recall-prediction')
    add(panel,seven?'b':'summary',paperOnly?'모의 주문과 손익 확인':archiveOnly?'당시 보관함에서 예측 확인':'담당자별 예측 확인')
    const source=add(add(panel,'label','조회 기준'),'select',null,'recall-source')
    if (!archiveOnly) add(source,'option','당시 기억').value='memory'
    add(source,'option','당시 보관함').value='archive'
    source.value=archiveOnly?'archive':'memory'
    source.disabled=archiveOnly
    const hint=add(panel,'small')
    hint.setAttribute('aria-live','polite')
    function describeSource() {
      const analysis='분석 #'+round.seq
      if (paperOnly) hint.textContent=analysis+' 기준 시각 전 7인 제출 #'+seq+'의 기록을 '+
        (source.value==='archive'?'당시 보관함과 개인 모의 원장에서':'당시 기억에서')+' 확인합니다. 이 분석 시점에는 가격 평가가 없습니다.'
      else if (source.value==='archive') hint.textContent=analysis+' 기준 시각 전에 저장된 '+(seven?'7인 제출 #':'회의 #')+
        seq+'의 원본과 평가를 서버가 보관함에서 대조합니다. 당시 분석에 사용한 기억은 그대로 유지됩니다.'
      else if (mode==='assessment') hint.textContent=analysis+'의 기억 100건에는 회의 #'+seq+
        '의 평가만 남았습니다. 질문을 보내면 서버가 당시 보관함의 회의 원본과 평가를 대조합니다.'
      else hint.textContent=seven?analysis+' 당시 기억에서 7인 제출 #'+seq+'을 찾습니다. 관망과 기권은 제외합니다. 기록이 없으면 당시 보관함을 선택하세요.':
        analysis+'의 기억에서 회의 #'+seq+'의 예측을 확인합니다. 관망은 적중 판정에서 제외합니다.'
    }
    describeSource()
    const options=seven?[...names,'ALL']:researchers
    let agent,ask
    if (!paperOnly) {
      agent=add(add(panel,'label','예측한 담당자'),'select',null,'recall-agent')
      add(agent,'option','담당자 선택').value=''
      for (const name of options) add(agent,'option',name==='ALL'?'7명 전체':name).value=name
      ask=add(panel,'button','MEMORY 질문 채우기','recall-ask')
      ask.type='button'
      ask.disabled=true
      ask.setAttribute('aria-controls','brief-form')
    }
    const subjectAsk=add(panel,'button',seven?'제출 #'+seq+' 모의 손익 질문 채우기':
      '회의 #'+seq+' 결론·평가 질문 채우기','recall-subject')
    subjectAsk.type='button'
    subjectAsk.setAttribute('aria-controls','brief-form')
    const screening=seven?add(panel,'button','제출 #'+seq+' 주문 심사 질문 채우기','recall-screening'):null
    if (screening) {
      screening.type='button'
      screening.setAttribute('aria-controls','brief-form')
    }
    const note=add(panel,'small')
    note.setAttribute('role','status')
    const validSource=()=>source.value==='archive' || (!archiveOnly && source.value==='memory')
    source.onchange=()=>{
      describeSource()
      if (ask) ask.disabled=!validSource() || !options.includes(agent.value)
      note.textContent=''
    }
    const prepareSubject=(event,prompt)=>{
      const selected=source.value
      const ready=()=>available() && validSource() && source.value===selected && (seven || panel.open)
      const prefix=selected==='archive'?'당시 보관함 기준 ':''
      preparePrediction(event,round,note,ready,prefix+prompt)
    }
    subjectAsk.onclick=event=>prepareSubject(event,seven?'7인 제출 #'+seq+'의 청산 손익은?':
      '15인 회의 #'+seq+' 결과가 맞았어?')
    if (screening) screening.onclick=event=>prepareSubject(event,'7인 제출 #'+seq+'의 주문 심사 결과는?')
    if (paperOnly) return
    agent.onchange=source.onchange
    ask.onclick=event=>{
      const name=agent.value, selected=source.value
      const ready=()=>(seven || panel.open) && available() &&
        name===agent.value && options.includes(name) && selected===source.value && validSource()
      const prefix=selected==='archive'?'당시 보관함 기준 ':''
      const subject=seven?'7인 제출 #':'지난 15인 회의 #'
      const target=name==='ALL'?'누가':name+' 예측이'
      preparePrediction(event,round,note,ready,prefix+subject+seq+'에서 '+target+' 맞았어?')
    }
  }
  function renderRecall(index) {
    if (!recallData) return
    const doc=recallData, filter=recallFilter.value, purpose=recallPurpose.value
    const rows=doc.archive.items.filter(r=>
      (purpose==='all' || (purpose==='unassigned'?!r.purposes:r.purposes?.includes(purpose))) &&
      (filter==='all' || (filter==='regime'?r.regime===doc.regime:doc.included.includes(r.seq)===(filter==='input'))))
    const pages=Math.ceil(rows.length/recallSize)
    recallPage=Math.min(index,Math.max(0,pages-1))
    $('recall-count').textContent=pages?rows.length+'건 · '+(recallPage+1)+' / '+pages+'쪽':'이 조건에 맞는 종료 회의가 없습니다.'
    $('recall-nav').hidden=pages<2
    recallPrev.disabled=!recallPage
    recallNext.disabled=recallPage+1>=pages
    recallItems.replaceChildren()
    for (const r of rows.slice(recallPage*recallSize,(recallPage+1)*recallSize)) {
      const li=add(recallItems,'li')
      li.dataset.input=doc.included.includes(r.seq)
      li.dataset.state=recallState(doc,r)
      add(li,'strong','회의 #'+r.seq+' · '+conclusions[r.decision]+' · '+regimes[r.regime])
      add(li,'small',purposeLabel(r))
      add(li,'span',recallLabel(doc,r)+' · SHIELD '+(r.shield_veto?'거부':'거부권 미발동'))
      add(li,'small','종료 '+shortReport(r.finished_ms))
      const a=r.assessment
      if (a) add(li,'b','30분 가격 변화 '+a.change_pct.toLocaleString('ko-KR',
        {maximumSignificantDigits:4,signDisplay:'exceptZero'})+'%')
      add(li,'small',recallScore(doc,r))
      if (a) add(li,'small','평가 #'+a.audit_seq+' · '+shortReport(a.recorded_ms))
      else add(li,'small',recallEnd(doc,r)+shortReport(archiveEnd(r)))
      const ballot=ballots?.get(r.seq)
      const opinion=ballot?.opinions.find(row=>row.agent===recallRole.value)
      if (opinion) {
        const grade=libraryGrade({...ballot,assessment:a},opinion)
        const prediction=opinion.status==='OBSERVED'?decision[opinion.direction]:'판단 보류'
        const label=!a?recallScore(doc,r):grade===null?'비교 제외':grade?'방향 일치':'방향 불일치'
        add(li,'b',opinion.agent+' · '+prediction+' · '+label,'recall-opinion')
        add(li,'small','최종 검토 근거 #'+r.initial_seq+' · '+findings[opinion.status])
        if (a) add(li,'small','시가 '+ballot.opening+' → 종가 '+ballot.closing+' USDT')
      }
      recallPrediction(li,doc,r)
    }
  }
  function showRecall(doc,version,download,filter,purpose,index,details=null) {
    recallData=doc
    // The first analysis can be compared with a file saved in an earlier trial.
    $('recall-reference-tools').hidden=false
    const count=doc.archive.items.length
    recallStatus.textContent='분석 #'+doc.round_seq+' · '+regimes[doc.regime]+' · 종료 회의 '+count+'건'
    add(recallStatus,'small',shortReport(doc.cutoff_ms)+' 직전 기준')
    if (count) add(recallStatus,'small',recallCoverage(doc))
    add(recallStatus,'small','당시 기억 '+doc.memory_count+'행 중 종료 회의 '+doc.included.length+'건 · 연결 평가 '+doc.assessed.length+'건')
    if (!count) {
      add(recallStatus,'small',doc.archive.total?'당시 기준으로 검토와 종료가 모두 확인된 회의가 없습니다.':'이 분석 이전에 시작한 회의가 없습니다.')
      return
    }
    if (details) {
      ballots=new Map(details.map(row=>[row.seq,row]))
      recallBallots.hidden=true
      comparisonBox.hidden=false
    }
    $('recall-result').hidden=false
    seriesQuestions(doc)
    recallFilter.value=filter
    recallPurpose.value=purpose
    renderRecall(index)
    if (download) {
      saveFile(archiveText(doc.archive,doc),'text/plain;charset=utf-8','space-bar-recall-'+doc.round_seq+'-v'+version+'.txt')
      add(recallStatus,'small','전체 '+count+'건 · TXT 저장 요청 완료')
    }
  }
  recallPanel.ontoggle=()=>{
    if (recallPanel.open) recallDefault()
    else closeRecall()
    archiveControls()
  }
  recallRound.oninput=()=>{
    recallEditing=true
    recallNotice()
  }
  recallRound.onkeydown=event=>{
    if (event.isTrusted && event.key==='Enter' && !event.isComposing) {
      event.preventDefault()
      readReport(recallRead)
    }
  }
  async function browseRecall(event) {
    if (!recallData || archiveTask || !archiveAllowed() || event.currentTarget.disabled) return
    const doc=recallData, index=recallPage, filter=recallFilter.value, button=event.currentTarget
    const purpose=recallPurpose.value, role=recallRole.value
    const choosing=button===recallRole, filtering=button===recallFilter || button===recallPurpose || choosing
    if (!filtering && !event.isTrusted) return
    if (!await signedIn() || archiveTask || doc!==recallData || index!==recallPage ||
        filter!==recallFilter.value || purpose!==recallPurpose.value || role!==recallRole.value || !archiveAllowed()) return
    renderRecall(choosing?index:filtering?0:index+(button===recallPrev?-1:1))
    if (!filtering) recallFilter.scrollIntoView({block:'nearest'})
  }
  recallRole.onchange=recallPurpose.onchange=recallFilter.onchange=recallPrev.onclick=recallNext.onclick=browseRecall
  const signalBlock=(r,at,format)=>['7인 상승 의견 · 30분 방향 평가',
    r.grade==='SCORED'?'평가 #'+r.audit_seq+' · 가격 변화 '+format(r.change_pct)+'%':auditStatuses[r.grade],
    ['신호 봉 마감',at(r.signal_ms)],
    ...(r.grade==='UNPINNED'?['당시 기준봉을 확인할 수 없어 가격 변화를 계산하지 않습니다.']:
      [['평가 시작',at(r.start_ms)],['평가 종료',at(r.end_ms)],'6개 확정봉의 시가 대비 종가입니다. 개인 수익이 아닙니다.'])]
  function reviewCard(card,lines,title,report,download,category='') {
    for (const [j,[label,value,...notes]] of lines(shortReport,display).entries()) {
      const block=add(card,'section')
      add(block,'b',label)
      add(block,'strong',value,j===0?category:'')
      for (const note of notes) {
        const line=add(block,'small')
        if (Array.isArray(note)) {
          line.className='trade-pair'
          for (const part of note) add(line,'span',part)
        } else line.textContent=note
      }
    }
    if (download) report.push('',title,...lines(reportTime,String).flat().map(n=>Array.isArray(n)?n.join(' '):n))
  }
  function showOrders(doc,download,version,requested) {
    const count=doc.items.length, buys=doc.items.filter(r=>r.side==='BUY').length
    const selected=requested===null?null:doc.items.find(r=>r.seq===requested)
    if (requested!==null && !selected) return orderNotice('주문 #'+requested+' · 찾을 수 없습니다. 모의 주문 번호를 확인하세요.')
    if (!count) return orderNotice('모의 주문이 없습니다. 7인 제출을 바탕으로 요청한 개인 주문만 표시합니다.')
    const summary='모의 주문 '+count+'건 · 매수 '+buys+'건 · 매도 '+(count-buys)+'건'
    orderNotice(selected?'주문 #'+requested+' · '+paperSides[selected.side]+' · '+paperStatuses[selected.status]:
      summary+(download?' · TXT 저장 요청 완료':''))
    const report=['SPACE BAR · 개인 모의 주문 회고','Bybit BTCUSDT · 내 계정 전 기간 · 최근 주문순',
      '조회 기준 '+reportTime(doc.asof_ms),summary,
      '같은 7인 제출 번호의 주문은 하나의 신호를 공유합니다. 신호 제출 다음 5분 경계부터 6개 완결봉을 평가합니다.',
      '30분 가격 변화는 개인 수익이 아닙니다. 미체결 수량의 가상 손익은 계산하지 않습니다.',
      '체결 비용을 포함한 전량 청산 손익은 모의 청산 회고에서 확인하세요. 개인 보관용 평문이며 계정과 원장을 복원할 수 없습니다.']
    add(orderItems,'small','조회 기준 · '+shortReport(doc.asof_ms))
    add(orderItems,'small',selected?'전체 내역과 TXT는 모의 주문 회고에서 확인하세요.':
      '제출 번호가 같으면 같은 신호입니다. 미체결분의 가상 손익은 계산하지 않습니다.')
    const balances=new Map()
    for (const r of doc.items) {
      const delta=totalOf(r,'quantity')*(r.side==='BUY'?1:-1)
      balances.set(r.submission,(balances.get(r.submission)||0)+delta)
    }
    for (const [i,r] of (selected?[selected]:doc.items).entries()) {
      const title=paperSides[r.side]+' #'+r.seq+' · 7인 제출 #'+r.submission
      const card=add(orderItems,'details')
      Object.assign(card.dataset,{seq:r.seq,grade:r.grade,status:r.status,side:r.side})
      card.open=i===0
      add(card,'summary',title)
      const filled=totalOf(r,'quantity'), held=balances.get(r.submission)
      const residual={CANCELLED:'취소 잔량',EXPIRED:'만료 잔량',REJECTED:'거절 잔량'}[r.status]||'미체결 잔량'
      const last=r.history.at(-1)
      const lines=(at,format)=>{
        const btc=n=>format(n)+' BTC', usdt=n=>format(n)+' USDT'
        const label=r.limit===null?'시장가':'지정가 '+usdt(r.limit)
        const summary=[paperSides[r.side]+' · '+label,
          (filled && r.remaining && !activeOrder(r)?'부분 체결 후 잔량 ':'')+paperStatuses[r.status],
          ['주문 수량',btc(r.quantity)],['체결 수량',btc(filled)],[residual,btc(r.remaining)]]
        if (last && !last.quantity) summary.push('처리 사유 · '+explainPaper(last.reason))
        if (r.exit_reason) summary.push('매도 사유 · '+explainPaper(r.exit_reason))
        summary.push(r.settled_seq?'전량 청산 · 정산 #'+r.settled_seq:
          held>0?['보유 중',btc(held)]:'미체결 · 보유 없음',
          ['주문 요청',at(r.created_ms)],['첫 체결 가능 봉 마감',at(r.first_close_ms)],['만료 기준',at(r.expires_ms)])
        const sections=[summary]
        if (r.history.length) {
          const history=['처리 이력 · 시간순','체결 수수료 '+usdt(totalOf(r,'fee'))]
          for (const h of r.history) {
            history.push(paperStatuses[h.status]+' · '+explainPaper(h.reason),['처리 시각',at(h.at_ms)])
            if (h.quantity) history.push(['체결량',btc(h.quantity)],['체결가',usdt(h.price)],['수수료',usdt(h.fee)])
          }
          sections.push(history)
        }
        sections.push(signalBlock(r,at,format))
        return sections
      }
      reviewCard(card,lines,title,report,download)
    }
    if (selected) {
      orderItems.querySelector('summary').focus({preventScroll:true})
      $('order-status').scrollIntoView({block:'start'})
      return
    }
    orderExport.hidden=false
    if (download) saveFile(report.join('\r\n')+'\r\n','text/plain;charset=utf-8','space-bar-orders-v'+version+'.txt')
  }
  function showTrades(doc,download,version) {
    const count=doc.items.length
    if (!count) return tradeNotice('전량 청산한 모의 거래가 없습니다. 미체결·취소·보유 중인 주문은 제외합니다.')
    const summary='전량 청산 '+count+'건 · 가격 하락 손실 '+doc.items.filter(priceLoss).length+
      '건 · 비용 손실 '+doc.items.filter(r=>!priceLoss(r) && r.net<0).length+'건'
    tradeNotice(summary+(download?' · TXT 저장 요청 완료':''))
    const report=['SPACE BAR · 개인 모의 청산 회고','Bybit BTCUSDT · 내 계정 전 기간 · 최근 정산순',
      '조회 기준 '+reportTime(doc.asof_ms),summary,
      '7인 상승 의견 제출 다음 5분 경계부터 6개 확정봉의 첫 시가와 마지막 종가를 비교합니다.',
      '30분 가격 변화율과 실제 모의 체결의 보유 기간 및 비용 차감 손익은 별개입니다.',
      '전량 청산된 모의 거래만 수록합니다. 개인 보관용 평문이며 계정과 원장을 복원할 수 없습니다.']
    add(tradeItems,'small','조회 기준 · '+shortReport(doc.asof_ms))
    for (const [i,r] of doc.items.entries()) {
      const title='7인 제출 #'+r.submission+' · 정산 #'+r.sync_seq
      const card=add(tradeItems,'details')
      card.dataset.grade=r.grade
      card.open=i===0
      add(card,'summary',title)
      const cost=tradeCost(r), cause=tradeCause(r)
      const category=r.net<0?'loss':r.net>0?'gain':''
      const lines=(at,format)=>[
        ['개인 모의 체결 · '+cause,
          '순손익 '+format(r.net)+' USDT',
          ['비용 전 손익',format(r.gross)+' USDT'],['총비용',format(cost)+' USDT'],
          ['수수료',format(r.fees)+' USDT'],['스프레드',format(r.spread)+' USDT'],['슬리피지',format(r.slippage)+' USDT'],
          '청산 이유 · '+explainPaper(r.reason),
          ['첫 매수 체결',at(r.opened_ms)],['전량 매도 체결',at(r.closed_ms)],['정산 기록',at(r.created_ms)]],
        signalBlock(r,at,format)
      ]
      reviewCard(card,lines,title,report,download,category)
    }
    tradeExport.hidden=false
    if (download) saveFile(report.join('\r\n')+'\r\n','text/plain;charset=utf-8','space-bar-trades-v'+version+'.txt')
  }
  function archiveAllowed() {
    return tab==='team' && !op && !access && dialog.open && !document.hidden && data.sandbox &&
      !auditPanel.hidden && auditPanel.open && journal?.audit && journal.audit===auditData
  }
  function resetArchive() {
    archiveTask?.abort()
    archiveTask=null
    archiveNotice()
    tradeNotice()
    orderNotice()
    outcomes.notice()
    historyNotice()
    closeRecall()
    archiveControls(true)
  }
  function archiveControls(disabled=!!archiveTask || !archiveAllowed()) {
    outcomes.controls(disabled)
    libraryButton.disabled=archiveRead.disabled=disabled
    archiveFilter.disabled=archivePurpose.disabled=archiveClose.disabled=archiveFiltered.disabled=disabled || !archiveView
    historyButton.disabled=historyExport.disabled=historyClose.disabled=disabled
    for (const control of $('history-calls').querySelectorAll('select,button')) control.disabled=disabled
    submissionLibrary.disabled=disabled || !fullAudit
    if (checkedPrices && (!health.current || health.lost || health.fault || data.status!=='CURRENT' ||
        data.source!=='BYBIT' || data.market?.close_ms!==checkedPrices.close))
      checkNotice('기준 시세가 바뀌었습니다. 최신 시세로 다시 확인하세요.')
    checkButton.hidden=!fullAudit?.audit.pending
    checkButton.disabled=disabled || checkButton.hidden || !paperCurrent() || !auditDue(fullAudit.audit)
    const all=$('preview-all-final'), confirm=$('preview-confirm-final'), save=$('preview-save')
    if (all) all.disabled=checkButton.disabled || !checkedPrices?.canInspectAll || newerHeads.has(journal)
    if (save) {
      const blocked=checkButton.disabled || !auditAllowed(checkedPrices?.prefix)
      if (confirm) confirm.disabled=blocked
      save.disabled=blocked || (checkedPrices.prefix.all===true && (!checkedPrices.confirmed || !confirm?.checked))
    }
    for (const [control] of historyFilters) control.disabled=disabled || !fullAudit
    recallBallots.disabled=recallRole.disabled=recallRound.disabled=recallRead.disabled=recallSave.disabled=recallFilter.disabled=recallPurpose.disabled=disabled || !recallPanel.open
    recallReference.disabled=recallRead.disabled || !recallData
    archiveButton.disabled=tradeButton.disabled=tradeExport.disabled=orderButton.disabled=orderExport.disabled=disabled
  }
  auditPanel.ontoggle=()=>{
    if (!auditPanel.open) {
      resetArchive()
      auditQueue.replaceChildren()
    }
    else {archiveControls();recallDefault()}
  }
  archiveRefresh.onclick=$('outcome-refresh').onclick=$('recall-refresh').onclick=$('history-refresh').onclick=$('trade-refresh').onclick=$('order-refresh').onclick=event=>{
    if (event.isTrusted && !archiveTask && !event.currentTarget.hidden && archiveAllowed()) send('view')
  }
  function hideAudit() {
    if (auditPanel.hidden) return
    resetArchive()
    auditPanel.hidden=true
    auditPanel.open=$('audit-breakdown').open=recallPanel.open=false
    auditData=null
    auditClose=0
    for (const key of ['status','guide','queue','statistics','agents','items']) $('audit-'+key).replaceChildren()
    $('audit-run').disabled=$('audit-export').disabled=true
  }
  function auditDue(audit) {
    const rows=fullAudit?.audit.items || audit.items
    const visible=rows.filter(r=>['PENDING','READY'].includes(r.status))
    if (visible.some(r=>r.end_ms<=data.market.close_ms)) return true
    return audit.pending>visible.length?null:false
  }
  function auditAllowed(prefix) {
    return tab==='team' && !op && !access && !document.hidden && journal?.audit && !journal.audit_sealed &&
      paperCurrent() && auditDue(journal.audit)!==false && (prefix?
        noAuditSpace() && checkedPrices?.prefix===prefix && !archiveTask && archiveAllowed() &&
          !newerHeads.has(journal) && (!prefix.final || finalAuditReady(journal,prefix.count,prefix.all)):!noAuditSpace())
  }
  function updateAuditAction(audit) {
    $('audit-run').disabled=!auditAllowed()
    const due=auditDue(audit)
    $('audit-guide').textContent=journal?.audit_sealed?sealedGuide:!audit.total?'7인 최종 의견을 제출하거나 15인 연구를 시작하세요.':
      !audit.pending?'새로 평가할 회의가 없습니다.':!paperCurrent()?'최신 Bybit 시세가 필요합니다.':
      noAuditSpace() && checkedPrices?.prefix?.final?'긴급 정지 상태입니다. 미저장 평가에서 마지막 '+checkedPrices.prefix.count+'건을 함께 저장할 수 있습니다.':
      noAuditSpace() && checkedPrices?.prefix?'전체 묶음은 저장 공간이 부족합니다. 미저장 평가에서 앞 '+checkedPrices.prefix.count+'건을 저장할 수 있습니다.':
      noAuditSpace()?spaceGuide:
      due===null?'최근 30건보다 앞선 미평가 기록이 있습니다. 전체 감사 조회에서 마감 여부를 확인하세요.':
      due?'전체 감사 조회에서 미평가 사유와 저장 한도를 확인할 수 있습니다. 성과 평가 시 검증된 기록을 최대 24건까지 저장합니다.':'아직 평가 구간이 마감되지 않았습니다.'
  }
  // This describes one manual attempt, never the persisted audit or its exports.
  function showAuditQueue(payload,before,queue,rejection='') {
    const after=journal?.audit
    if (!after || tab!=='team' || !auditPanel.open || auditPanel.hidden || document.hidden ||
        journal.owner!==payload.owner || journal.version!==payload.expected+(rejection?0:1)) return
    if (rejection) auditQueue.textContent=reasons[rejection]
    if (rejection==='AUDIT_GAP' || !exact(queue,['scored','missing','conflicts','remaining']) ||
        !Object.values(queue).every(n=>Number.isSafeInteger(n) && n>=0 && n<=before.pending)) return
    const {scored,missing,conflicts,remaining}=queue
    if (after.total!==before.total || scored!==after.scored-before.scored || scored!==before.pending-after.pending ||
        missing+conflicts+remaining>after.pending || !(missing || conflicts || remaining) ||
        (rejection?scored || !conflicts || remaining:!scored || scored>24)) return
    const counts=['이번 평가 '+scored+'건 저장']
    if (missing) counts.push('확정봉 누락 '+missing+'건 보류')
    if (conflicts) counts.push('시세 불일치 '+conflicts+'건 보류')
    if (remaining) counts.push('다음 평가 '+remaining+'건 대기')
    auditQueue.replaceChildren()
    add(auditQueue,'b',counts.join(' · '))
    if (missing) add(auditQueue,'small','누락된 확정봉이 복구되면 전체 감사 조회에서 미평가 사유를 다시 확인하세요.')
    if (conflicts) add(auditQueue,'small','저장된 기록과 같은 시각의 Bybit 확정봉을 대조하세요.')
    if (remaining) add(auditQueue,'small','남은 기록은 전체 감사 조회에서 시세와 저장 한도를 다시 확인하세요.')
  }
  function auditStats(audit) {
    const stats=$('audit-statistics'), people=$('audit-agents')
    const {agents,windows,overlaps}=audit.statistics
    stats.replaceChildren()
    add(stats,'b','전체 '+audit.total+'건 · 평가 완료 '+audit.scored+'건 · 미평가 '+audit.pending+'건 · 제외 '+
      (audit.total-audit.scored-audit.pending)+'건')
    add(stats,'p','고유 평가 구간 '+windows+'개 · 이전 구간과 겹침 '+overlaps+'개')
    add(stats,'small','게시 다음 5분 경계부터 6개 확정봉의 시가 대비 종가를 비교합니다. '+
      '구간이 겹치면 결과가 독립적이지 않습니다. 비용과 체결을 반영한 거래 손익이 아닙니다.')
    const ratio=r=>r.samples?r.hits+'/'+r.samples+' ('+(100*r.hits/r.samples).toFixed(1)+'%)':'방향 표본 없음'
    people.replaceChildren()
    $('audit-breakdown').hidden=!agents.length
    for (const a of agents) {
      const box=add(people,'details')
      box.dataset.agent=a.agent
      box.dataset.group=a.group
      add(box,'summary',auditGroups[a.group]+' · '+a.agent+' · '+ratio(a))
      add(box,'p','적중 '+a.hits+' · 오판 '+a.misses+' · 유보 '+a.abstained+' · 중복 '+a.duplicates)
      for (const [k,label] of Object.entries(regimes)) add(box,'small',label+' · '+ratio(a.regimes[k]))
      if (a.group==='TEAM') add(box,'p','같은 구간에서 의견 수정 후 개선 '+a.improved+'건 · 악화 '+a.worsened+'건')
    }
  }
  function auditPrices(box,e) {
    const prices=add(box,'b','시가 '+display(e.open)+' → 종가 '+display(e.close)+' USDT · ')
    add(prices,'span',display(e.change_pct)+'%','audit-move')
    if (e.kind==='REVIEW') add(box,'p','최종 검토 뒤의 가격 변화만 표시합니다. 담당자 표본에 다시 포함하지 않습니다.')
  }
  const directionGrade=value=>value===null?'방향 평가 제외':value?'적중':'오판'
  function auditRows(box,rows,seven) {
    for (const r of rows) {
      const row=add(box,'div',null,'audit-row')
      row.dataset.agent=r.agent
      const observed=r.status===(seven?'COMPLETE':'OBSERVED')
      const state=(seven?labels:findings)[r.status]
      add(row,'b',r.agent+' · '+(observed?decision[r.direction]:state)+' · '+directionGrade(r.hit),
        r.hit===null?'':r.hit?'correct':'missed')
      if (r.previous) add(row,'p','같은 구간의 이전 의견 · '+decision[r.previous]+' · '+directionGrade(r.previous_hit))
      if (observed || r.reference) add(row,'small',(observed?state:'')+
        (r.reference?(observed?' · ':'')+'참조 '+r.reference.slice(0,12):''))
    }
  }
  function addSubmissionEvidence(box,entry) {
    const scored=entry.status==='SCORED'
    const label='제출 #'+entry.seq+' 당시 7인 분석과 토론 보기'
    const button=add(box,'button',label,'submission-open')
    button.type='button'
    button.setAttribute('aria-expanded','false')
    const status=add(box,'p')
    status.setAttribute('role','status')
    const panel=add(box,'div',null,'submission-evidence')
    const history=fullAudit
    let turn=null
    function reset() {
      turn?.task?.abort()
      turn=null
      status.textContent=''
      panel.replaceChildren()
      button.setAttribute('aria-expanded','false')
      button.textContent=label
    }
    box.addEventListener('toggle',()=>{if (!box.open) reset()})
    button.onclick=event=>{
      if (!event.isTrusted || !box.open) return
      if (turn) return reset()
      if (archiveTask || !archiveAllowed() || fullAudit!==history) return
      const notice=text=>{status.textContent=text}
      const active=()=>turn===view && box.open && box.isConnected && history===fullAudit
      const view={entry,active,notice,show(doc) {
        notice('제출 #'+entry.seq+' · '+(scored?'감사 #'+entry.audit_seq+'와 7명 원본 대조 완료':
          '7명 원본 대조 완료 · 조회 당시 '+(entry.status==='PENDING'?'평가 구간 마감 대기':'마감 후 평가 미저장')))
        add(panel,'small','7인 제출 #'+entry.seq+' · Bybit BTCUSDT 5분봉 · '+stamp(entry.close_ms)+' 기준')
        const select=add(panel,'select')
        select.setAttribute('aria-label','제출 #'+entry.seq+' 분석 담당자 또는 토론')
        for (const name of names) {
          const r=doc.rows[name]
          add(select,'option',name+' · '+(r.status==='COMPLETE'?decision[r.decision]:labels[r.status])).value=name
        }
        add(select,'option','토론과 결론 · '+doc.discussion.length+'개 발언').value='discussion'
        const report=add(panel,'div')
        const show=()=>{
          report.replaceChildren()
          if (!active()) return
          if (select.value==='discussion') transcript(report,doc)
          else {
            detail(report,doc.rows[select.value])
            if (!scored) return
            const grade=entry.rows.find(r=>r.agent===select.value)
            add(report,'p','사후 평가 · 30분 가격 변화 '+display(entry.change_pct)+'% · '+directionGrade(grade.hit),'submission-grade')
          }
        }
        select.onchange=async()=>{
          report.replaceChildren()
          const name=select.value
          const ready=()=>active() && archiveAllowed() && select.value===name
          if (ready() && await signedIn() && ready()) show()
        }
        show()
        button.textContent='당시 분석과 토론 접기'
        button.setAttribute('aria-expanded','true')
      }}
      turn=view
      button.textContent='조회 취소'
      readReport(button,null,view).finally(()=>{
        if (active() && !panel.childElementCount) {
          turn=null
          button.textContent='당시 7인 분석 다시 조회'
        }
      })
    }
  }
  function auditItems(rows,items=$('audit-items')) {
    items.replaceChildren()
    if (!rows.length && items!==historyItems) add(items,'p','평가할 회의가 없습니다.')
    const archived=items===historyItems, audit=archived?fullAudit.audit:auditData
    // Never identify the first submission from an incomplete or filtered page.
    const first=audit.items.length===audit.total?outcomes.firstSubmissions(audit.items):null
    for (const e of rows) {
      const box=add(items,'details')
      box.dataset.seq=e.seq
      box.dataset.status=e.status
      box.dataset.kind=historyKind(e)
      const title=add(box,'summary','#'+e.seq+' · '+auditKinds[e.kind]+' · ')
      const status=archived && e.status==='READY'?historyStates.ready:
        archived && e.status==='PENDING'?'조회 당시 마감 대기':auditStatuses[e.status]
      add(title,'span',status,'audit-state')
      const check=archived && checkedPrices?.bySeq.get(e.seq)
      if (check) {
        const held=noAuditSpace()
        const included=held && checkedPrices.offered.has(e.seq)
        const capacity=included && checkedPrices.prefix.final?'마지막 평가 저장 가능':
          included?'앞 '+checkedPrices.prefix.count+'건 묶음 저장 가능':
          checkedPrices.queuedPage?'전체 묶음 저장 불가':'저장 불가'
        const label=held && check==='QUEUED'?'대조 대기':held?checkLabels[check].replace('평가 가능',capacity):checkLabels[check]
        const badge=add(title,'small',label)
        badge.dataset.check=check
        if (held && !included) badge.dataset.blocked='capacity'
      }
      add(title,'small',e.source+' · '+stamp(e.published_ms)+' 게시')
      if (e.status==='INVALID') continue
      const seven=e.kind==='SUBMIT'
      if (seven && e.status==='SCORED' && (e.rows.find(r=>r.agent==='COMMANDER')?.direction!==e.decision ||
          e.rows.some(r=>!r.reference || (r.status!=='COMPLETE' && r.direction!=='WAIT')))) {
        add(box,'p','제출 판단과 담당자 기록을 대조할 수 없습니다. 전체 감사를 다시 확인하세요.')
        continue
      }
      const opinion=e.decision==='OPINIONS'?'개별 의견':conclusions[e.decision] || decision[e.decision]
      add(box,'b',(seven?'COMMANDER ':'')+opinion+' · '+stamp(e.close_ms)+' 기준')
      if (seven) {
        const jump=add(box,'button','제출 #'+e.seq+' 판단과 모의 체결 확인','recall-link')
        jump.type='button'
        jump.onclick=event=>{
          if (event.isTrusted) readReport(outcomes.review,e.seq)
        }
      }
      const unavailable={ARCHIVE:'과거 자료는 사후 평가에서 제외합니다.',LATE:'다음 봉 마감 후 발표된 기록입니다.',
        UNPINNED:'당시 기준봉을 재현할 수 없어 제외합니다.'}
      if (unavailable[e.status]) {
        add(box,'p',unavailable[e.status])
        continue
      }
      add(box,'p','평가 구간 · '+stamp(e.start_ms)+' ~ '+stamp(e.end_ms))
      if (canRecall(e)) {
        const jump=add(box,'button','분석 #'+e.seq+' 당시 회의 조회','recall-link')
        jump.type='button'
        jump.onclick=event=>{
          if (!event.isTrusted || archiveTask || !archiveAllowed()) return
          openRecall(e.seq)
        }
      }
      if (check==='PAPER' && !noAuditSpace()) add(box,'small','이 제출의 모의 매수 후 저장한 시세로 평가할 수 있습니다. 체결 손익은 사용하지 않습니다.').dataset.checkInfo=check
      if (check==='SUBMISSION' && !noAuditSpace()) add(box,'small','후속 7인 제출에 저장된 Bybit 확정봉으로 평가할 수 있습니다. 평가를 저장하면 출처 번호가 표시됩니다.').dataset.checkInfo=check
      if (e.status!=='SCORED') {
        if (archived && hasOriginal(e)) {
          addSubmissionEvidence(box,e)
          submissionPrediction(box,e,audit,archived)
        }
        continue
      }
      box.dataset.origin=historyOrigin(e)
      add(box,'small','감사 #'+e.audit_seq+' · '+stamp(e.recorded_ms)+' 기록'+(e.prior_seq?' · 참조 #'+e.prior_seq:''))
      if (e.quote_submission_seq) {
        add(box,'small','후속 7인 제출 #'+e.quote_submission_seq+'의 Bybit 확정봉 7개로 검증 · 발표 중 1개 제외')
        add(box,'small','이후 6개 봉의 가격 변화만 확인합니다. 후속 의견과 모의 체결 손익은 반영하지 않습니다.')
      } else if (e.paper_buy_seq) {
        add(box,'small','개인 모의 원장 · 매수 #'+e.paper_buy_seq+' · 동기화 #'+e.paper_sync_seq)
        add(box,'small','Bybit 확정봉 7개 · 발표 중 1개 제외 · 이후 6개 봉의 가격 변화만 평가합니다. 모의 체결 손익과 별개입니다.')
      } else if (e.reused_audit_seq) {
        const original=audit.items.find(r=>r.seq===e.reused_subject_seq)
        add(box,'small','이전 감사 #'+e.reused_audit_seq+' · 대상 #'+e.reused_subject_seq+
          '의 동일 구간 시세 재사용 · '+(original?'원본 출처 '+historyOrigins[historyOrigin(original)]:
            '원본은 전체 감사 조회에서 확인하세요.'))
      } else if (!e.witness_seq && !e.bridged) add(box,'small','Bybit 확정봉 직접 확인')
      if (e.bridged) add(box,'small','관측 원장으로 연결한 봉 '+e.bridged+'개 · 간접 확인 '+e.indirect+'개')
      if (e.witness_seq) add(box,'small','후속 분석 #'+e.witness_seq+'에 저장된 Bybit 확정봉 7개로 검증 · 발표 중 1개 제외')
      add(box,'p','기준가 '+display(e.reference_price)+' USDT · 당시 '+regimes[e.regime])
      auditPrices(box,e)
      if (seven) {
        const original=first?.get(e.start_ms)
        add(box,'small',!original?'중복 구간 여부는 전체 감사 조회에서 확인하세요.':
          original===e.seq?'같은 구간에서 평가된 첫 제출입니다. 상승·하락만 적중률에 반영합니다.':
          '제출 #'+original+'와 중복된 구간입니다. 아래 결과는 적중률에서 제외합니다.')
      }
      if (archived && hasOriginal(e)) addSubmissionEvidence(box,e)
      if (seven) submissionPrediction(box,e,audit,archived)
      auditRows(box,e.rows,seven)
    }
  }
  function drawAudit() {
    const audit=journal?.audit
    if (op) auditQueue.replaceChildren()
    if (auditData && (op || auditData!==audit)) resetArchive()
    if (tab==='team' && journal?.audit_error==='AUDIT_MISMATCH') {
      if (auditData) hideAudit()
      auditPanel.hidden=false
      $('audit-run').disabled=$('audit-export').disabled=$('audit-breakdown').hidden=true
      $('audit-status').textContent='기록 검증 실패'
      $('audit-guide').textContent=reasons.AUDIT_MISMATCH
      $('audit-statistics').textContent='기존 결과 확인과 JSON 저장을 중지했습니다.'
      return
    }
    if (tab!=='team' || !audit) return hideAudit()
    auditPanel.hidden=false
    updateAuditAction(audit)
    $('audit-export').disabled=!!op || !audit.total
    const unchanged=auditData===audit && auditZone===$('zone').textContent
    auditData=audit
    archiveControls()
    if (paperCurrent()) auditClose=Math.max(auditClose,data.market.close_ms)
    // A close can mature a window without changing the journal version.
    // Change only recent labels. Keep snapshots, JSON and open details intact.
    if (!unchanged) auditItems(audit.items)
    for (const box of $('audit-items').querySelectorAll('details[data-status=PENDING]')) {
      const item=audit.items.find(r=>r.seq===Number(box.dataset.seq))
      if (item && item.end_ms<=auditClose) {
        box.dataset.status='READY'
        box.querySelector('.audit-state').textContent=auditStatuses.READY
      }
    }
    if (unchanged) return
    recallDefault()
    auditZone=$('zone').textContent
    $('audit-status').textContent='평가 '+audit.scored+' · 미평가 '+audit.pending
    auditStats(audit)
    if (fullAudit) showPage(page)
  }

  function teamMetrics(parent,opinion) {
    const {metrics,agent}=opinion
    const list=add(parent,'dl',null,'desk-values')
    function entry(key,value,prefix='') {
      const label=prefix+(prefix && key==='cost'?'총비용 (USDT)':Object.hasOwn(measures,key)?measures[key]:key)
      if (value && typeof value==='object' && !Array.isArray(value)) {
        for (const [k,v] of Object.entries(value)) entry(k,v,label+' · ')
        return
      }
      const item=add(list,'div')
      add(item,'dt',label)
      const format=v=>typeof v==='boolean'?(v?'예':'아니요'):
        typeof v==='string' && key==='reason'?explainPaper(v):
        key==='rss_status' && code(rssStates,v)?rssStates[v]:
        key==='kind' && Object.hasOwn(auditKinds,v)?auditKinds[v]:
        (key==='regime' || key==='current_regime') && Object.hasOwn(regimes,v)?regimes[v]:
        key==='decision' && v==='OPINIONS'?'개별 의견':
        key==='decision' && Object.hasOwn(conclusions,v)?conclusions[v]:
        key==='decision' && Object.hasOwn(decision,v)?decision[v]:
        typeof v==='string' && Object.hasOwn(issues,v)?issues[v]:display(v)
      add(item,'dd',value==null?'미산출':Array.isArray(value)?value.map(format).join(' · ')||'없음':
        key.endsWith('_ms')?stamp(value):Object.hasOwn(riskCaps,key)?percent(value)+'%':format(value))
    }
    const values=Object.hasOwn(baseKeys,agent) || inputRoles.rss.includes(agent)?baseMetrics(opinion):metrics
    for (const [key,value] of Object.entries(values)) {
      if (['universe','peer','correlations','treasury','depth','perp','oi_change','entry_last','entry_count'].includes(key)) continue
      const origin=metrics.peer?'BYBIT · ':metrics.universe && key!=='observed_symbols'?'BTC · ':''
      entry(key,value,origin)
    }
    if (!list.childElementCount) list.remove()
  }
  function memoryEntry(parent,opinion,saved) {
    const entry=priorEntry(opinion,saved.seq)
    if (!entry) return
    const panel=add(parent,'div',null,'source-report')
    panel.id='memory-entry'
    panel.dataset.status=entry.status
    add(panel,'small','회의 전 모의 매수 '+opinion.metrics.entry_count+'건 중 마지막 기록')
    add(panel,'b','매수 #'+entry.seq+' · 7인 제출 #'+entry.submission)
    const partial=entry.filled>0 && entry.remaining>0 && !activeOrder(entry)
    const result=entry.status==='FILLED'?'전량 체결':(partial?'부분 체결 후 잔량 ':'')+paperStatuses[entry.status]
    add(panel,'strong',explainPaper(entry.mode)+' · '+result)
    const stats=add(panel,'dl')
    const row=(label,value)=>{
      const pair=add(stats,'div')
      add(pair,'dt',label)
      add(pair,'dd',value)
    }
    const residual={CANCELLED:'취소 잔량',EXPIRED:'만료 잔량',REJECTED:'거절 잔량'}[entry.status]||'미체결 잔량'
    row('주문 수량',display(entry.quantity)+' BTC')
    row('체결 수량',display(entry.filled)+' BTC')
    row(residual,display(entry.remaining)+' BTC')
    row('매수 수수료',display(entry.fees)+' USDT')
    if (entry.reason) row('처리 사유',explainPaper(entry.reason))
    row('신호 봉 마감',stamp(entry.signal_ms))
    row('매수 요청',stamp(entry.created_ms))
    if (entry.reason) row('마지막 처리',stamp(entry.at_ms))
    row('상태 기록 #'+entry.event_seq,stamp(entry.recorded_ms))
    add(panel,'small','매수 주문의 처리 기록입니다. 이후 매도와 현재 보유량은 개인 모의 원장에서 확인하세요.')
    if (!briefData) return
    const ask=add(panel,'button','MEMORY에 질문 준비')
    ask.id='memory-entry-ask'
    ask.type='button'
    ask.setAttribute('aria-controls','brief-form')
    ask.setAttribute('aria-describedby','memory-entry-hint')
    add(panel,'small','질문을 미리 채웁니다. 확인 후 직접 보내세요.').id='memory-entry-hint'
    ask.onclick=event=>{
      if (!event.isTrusted || !ask.isConnected || ask.disabled || study()?.seq!==saved.seq ||
          briefData?.rounds[0]?.seq!==saved.seq || document.hidden || !dialog.open) return
      openBrief({agent:'MEMORY',question:'이 회의 이전의 마지막 모의 매수 주문은 어떻게 처리됐어?'})
    }
  }
  // Match analysis_prints.valid_gap at this dashboard cutoff. The row count
  // includes duplicates and block trades and is never a count of fills.
  function tradeGapLabel({close_ms:close,trade_gap:g},asof) {
    if (!exact(g,['source','symbol','status','provider_ms','received_ms','page_count','first_ms','last_ms']) ||
        g.source!=='BYBIT' || g.symbol!=='BTCUSDT' || g.status!=='NO_CLOSED_PRINTS' ||
        typeof asof!=='string' || !/(?:Z|[+-]\d\d:\d\d)$/.test(asof)) return null
    const cutoff=Date.parse(asof)
    const {provider_ms:provider,received_ms:received,page_count:n,first_ms:first,last_ms:last}=g
    if (![close,provider,received,cutoff].every(flowTime) || close%300000 || provider<close ||
        provider>received || received>cutoff || cutoff>=close+300000 ||
        !Number.isSafeInteger(n) || n<0 || n>1000) return null
    if (!n) return first===null && last===null?'조회 목록이 비었습니다':null
    if (!flowTime(first) || !flowTime(last) || first>last || last>provider || (n===1 && first!==last)) return null
    if (first>=close) return '조회한 '+n+'행이 모두 다음 봉에 속합니다'
    if (last<close-300000) return '조회한 '+n+'행이 모두 대상 봉보다 앞섭니다'
    return '조회한 '+n+'행에 직전 봉의 일반 체결이 없습니다'
  }
  function sourceCoverage(meta) {
    const coverage=data.source_coverage
    if (!journal || !paperCurrent() || coverage?.close_ms!==data.market.close_ms) return
    const names={macro:'뉴욕 연은 금리',treasury:'미국 국채 2년·10년',cpi:'미국 CPI-U',empsit:'미국 고용',fx:'ECB 원달러 기준환율',
      ecb_policy:'ECB 정책금리',broad_dollar:'연준 광의 달러지수',trades:'Bybit 체결',
      depth:'Bybit 5단계 호가',perp:'Bybit 펀딩·미결제약정',onchain:'BTC 블록 집계'}
    const feeds=Object.keys(names).filter(k=>code(feedLabels,coverage[k]) &&
      (!['depth','perp'].includes(k) || coverage[k]!=='EMPTY'))
    if (!feeds.length) return
    const box=add(meta,'div')
    box.id='team-sources'
    add(box,'span','새 회의 자료')
    const gap=rateDateGap(coverage,data.asof)
    const reason=coverage.trades==='EMPTY' && tradeGapLabel(coverage,data.asof)
    const invalidGap=coverage.trades==='EMPTY' && (Object.hasOwn(coverage,'trades_origin') ||
      Object.hasOwn(coverage,'trade_gap') && !reason)
    for (const key of feeds) {
      const status=key==='trades' && invalidGap?'INVALID':coverage[key]
      const text=key==='macro' && gap?'적용일 불일치':key==='trades' && status==='READY'?'일부 수신':
        key==='treasury' && status==='EMPTY'?'이번 달 자료 없음':
        key==='treasury' && status==='FAILED'?'수집 실패':feedLabels[status]
      const label=add(box,'span',names[key]+' · '+text)
      label.dataset.feed=key
      label.dataset.status=status
    }
    const missingCurve=coverage.treasury==='FAILED' && coverage.treasury_error==='HTTP_404'
    if (missingCurve) {
      const note=add(box,'small','미국 재무부의 이번 달 국채 자료를 찾지 못했습니다(HTTP 404). 새 회의에는 이전 달 금리를 대신 넣지 않습니다.')
      note.id='team-treasury-error'
      add(note,'span',' 다음 5분봉 마감 15초 뒤 대시보드에서 ‘데이터 새로고침’으로 다시 확인하세요.')
      const prior=previousCurve(coverage,data.asof)
      if (prior) {
        const ref=add(box,'small')
        ref.id='team-treasury-history'
        add(ref,'b','미국 재무부 · 전월 참고용 · 회의 입력 제외')
        add(ref,'span',prior.date+' 기준 · 2년물 '+prior.two_pct+'% · 10년물 '+prior.ten_pct+'%')
        add(ref,'span','자료 수신 '+stamp(prior.received_ms))
      }
    }
    if (gap) {
      const note=add(box,'small','뉴욕 기준 적용일 · EFFR '+gap.effr_date+' / SOFR '+gap.sofr_date+
        '. 두 적용일이 달라 EFFR와 SOFR 비교를 보류합니다.')
      note.id='team-rate-gap'
      add(note,'span',' 다음 5분봉 마감 15초 뒤 대시보드에서 ‘데이터 새로고침’으로 다시 확인하세요.')
    }
    if (['INVALID','EXPIRED','FAILED','EMPTY','RATE_LIMIT'].includes(coverage.broad_dollar)) {
      const note=add(box,'small','FRED에서 광의 달러지수 두 관측값을 확인하지 못했습니다. '+
        '다음 5분봉 마감 후 새로고침하세요. 최신 관측일이 오래됐다면 다음 주간 공표를 기다려야 합니다.')
      note.id='team-dollar-gap'
    }
    if (['INVALID','EXPIRED','FAILED','EMPTY','RATE_LIMIT'].includes(coverage.ecb_policy)) {
      const note=add(box,'small','ECB 정책금리의 두 적용일을 확인하지 못해 새 회의의 금리 비교를 보류합니다. '+
        '다음 5분봉 마감 후 ‘데이터 새로고침’으로 다시 확인하세요.')
      note.id='team-policy-gap'
    }
    if (['INVALID','EXPIRED','FAILED','EMPTY','RATE_LIMIT'].includes(coverage.fx)) {
      const note=add(box,'small','ECB 고시 2건을 확인하지 못해 새 회의의 환율 비교를 보류합니다. '+
        '다음 5분봉 마감 후 ‘데이터 새로고침’으로 다시 확인하세요.')
      note.id='team-fx-gap'
    }
    const withheld=Object.keys(blsSeries).filter(k=>['INVALID','EXPIRED','FAILED','EMPTY'].includes(coverage[k]))
    if (withheld.length) {
      const note=add(box,'small',withheld.map(k=>names[k]).join('·')+
        ' 발표를 확인하지 못해 해당 수치를 보류합니다. 다음 5분봉 마감 15초 뒤 ‘데이터 새로고침’으로 다시 확인하세요.')
      note.id='team-bls-gap'
    }
    if (['INVALID','EXPIRED','FAILED','EMPTY'].includes(coverage.onchain))
      add(box,'small','mempool.space의 BTC 블록 6개를 확인하지 못했습니다. 다음 5분봉 마감 후 ‘데이터 새로고침’으로 다시 확인하세요.')
    if (coverage.trades==='READY' && coverage.trades_origin==='PRE_CLOSE')
      add(box,'small','마감 후 조회에 해당 봉의 일반 체결 없음 · 마감 전 수신한 일부 표본을 이번 봉에서만 사용합니다.')
    if (coverage.trades==='INVALID' && coverage.trades_error==='CHART_CONFLICT')
      add(box,'small','Bybit BTCUSDT 차트와 관측 기록의 일치를 확인할 수 없어 체결 표본을 사용하지 않습니다. 차트 대조가 끝나면 다시 확인하세요.')
    if (invalidGap)
      add(box,'small','체결 조회 기록을 검증하지 못했습니다. 다음 5분봉 마감 후 데이터를 새로고침하세요.')
    else if (coverage.trades==='EMPTY') {
      if (reason) {
        const note=add(box,'small','Bybit BTCUSDT · '+reason+'. 서버 수신 · ')
        note.id='team-trade-gap'
        const ms=coverage.trade_gap.received_ms
        add(note,'time',reportClock(ms+kstOffset)+' KST').dateTime=new Date(ms).toISOString()
        add(note,'span','. 거래량이 0이라는 뜻은 아닙니다.')
      } else add(box,'small','최근 최대 1,000건 중 직전 5분봉에 해당하는 일반 체결을 찾지 못했습니다. 거래량이 0이라는 뜻은 아닙니다.')
      add(box,'small','같은 봉에서 내 회의에 저장한 표본이 있으면 다시 검증해 사용할 수 있습니다.')
      add(box,'small','다음 5분봉이 마감될 때 대시보드를 열어 두고, 체결 수신 후 새 회의를 시작하세요.')
    }
    if (feeds.some(k=>coverage[k]==='RATE_LIMIT'))
      add(box,'small','요청 제한이 풀리고 새 자료가 도착한 뒤 회의를 시작하세요. 저장된 근거는 유지됩니다.')
    else if (coverage.collecting) add(box,'small','수집 중인 자료는 수신 후 새 회의에서 확인할 수 있습니다.')
    else if (feeds.some(k=>!(k==='macro' && gap) && !['READY','EMPTY'].includes(coverage[k])))
      add(box,'small','새 자료가 도착하면 새 회의를 시작하세요. 저장된 근거는 유지됩니다.')
  }
  function sourceTime(panel,label,ms) {
    const line=add(panel,'small',label+' · ')
    add(line,'time',reportClock(ms+kstOffset)+' KST').dateTime=new Date(ms).toISOString()
  }
  function snapshotPanel(parent,feed,d,title,timeLabel,ms) {
    const change=feed==='change'
    const panel=add(parent,'div',null,'source-report source-'+(change?'oi-change':feed))
    add(panel,'b','FLOW · Bybit BTCUSDT · '+title)
    add(panel,'small',change?'USDT 무기한 · 직전 분석 #'+d.previous_seq+'와 비교':'USDT 무기한 · 봉 마감 후 단일 시점')
    const timestamp=(label,ms)=>sourceTime(panel,label,ms)
    timestamp(timeLabel,ms)
    const stats=add(panel,'dl')
    function row(key,label,unit) {
      const cell=add(stats,'div')
      add(cell,'dt',label)
      const sign=['imbalance_pct','funding_pct','basis_bps','delta_btc','delta_pct'].includes(key) && d[key]>0?'+':''
      const rate=['spread_bps','imbalance_pct','basis_bps','delta_pct'].includes(key)
      const digits=key!=='delta_pct'?12:(Number(d[key].toPrecision(8))===-100?16:8)
      const amount=key==='elapsed_ms'?(d[key]/1000).toFixed(3):
        d[key].toLocaleString('ko-KR',rate?{maximumSignificantDigits:digits}:{maximumFractionDigits:6})
      add(cell,'dd',sign+amount+unit).dataset[feed]=key
    }
    return {panel,timestamp,row}
  }
  function teamDepth(parent,team,opinion) {
    const {depth:d}=depthMetrics(team,opinion)
    if (!d) return
    const {panel,timestamp,row}=snapshotPanel(parent,'depth',d,'5단계 호가','호가 시각',d.snapshot_ms)
    row('best_bid','최우선 매수',' USDT')
    row('best_ask','최우선 매도',' USDT')
    row('spread','가격 차이',' USDT')
    row('spread_bps','중간가 대비',' bp')
    row('bid_btc','매수 잔량 · 5단계',' BTC')
    row('ask_btc','매도 잔량 · 5단계',' BTC')
    row('imbalance_pct','잔량 불균형','%')
    timestamp('거래소 응답',d.provider_ms)
    timestamp('Bybit 수신',d.received_ms)
    add(panel,'small','불균형은 매수 잔량에서 매도 잔량을 뺀 뒤 양쪽 합계로 나눈 비율입니다. '+
      '이 표본만으로 현재 잔량이나 체결 방향, 주문 의도를 알 수 없습니다.')
  }
  function teamPerp(parent,team,opinion) {
    const {perp:d,oi_change:change}=perpMetrics(team,opinion)
    if (!d) return
    const {panel,timestamp,row}=snapshotPanel(parent,'perp',d,'펀딩과 미결제약정','거래소 시각',d.provider_ms)
    row('mark_price','기준가 · 표시가격',' USDT')
    row('index_price','지수가',' USDT')
    row('basis_bps','지수가 대비 괴리',' bp')
    row('oi_btc','미결제약정',' BTC')
    row('oi_value_usdt','미결제약정 평가액',' USDT')
    row('funding_pct','펀딩비율','%')
    row('interval_hours','정산 간격','시간')
    timestamp('다음 정산 예정',d.next_funding_ms)
    timestamp('Bybit 수신',d.received_ms)
    add(panel,'small','펀딩비율은 정산 전까지 바뀔 수 있어 확정 비용을 뜻하지 않습니다. '+
      '한 시점의 미결제약정만으로 증감이나 매매 방향을 알 수 없습니다.')
    if (!change) return
    const comparison=snapshotPanel(parent,'change',{...change,current_oi_btc:d.oi_btc},
      '미결제약정 변화','직전 거래소 시각',change.provider_ms)
    comparison.row('oi_btc','직전 미결제약정',' BTC')
    comparison.row('current_oi_btc','이번 미결제약정',' BTC')
    comparison.row('delta_btc','변화량',' BTC')
    comparison.row('delta_pct','직전 대비 변화율','%')
    comparison.row('elapsed_ms','관측 간격','초')
    comparison.timestamp('이번 거래소 시각',d.provider_ms)
    add(comparison.panel,'small','연속된 두 5분봉 마감 후의 관측값입니다. '+
      '미결제약정 변화만으로 자금 유입이나 매수·매도 방향을 알 수 없습니다.')
  }
  function teamTreasury(parent,team,opinion) {
    if (opinion.agent!=='NOVA' || opinion.status==='ERROR' || !Object.hasOwn(opinion.metrics,'treasury')) return
    const {treasury:d}=treasuryMetrics(team,opinion)
    if (!d) return add(parent,'p','미국 국채 수익률과 저장된 근거를 대조할 수 없습니다.','desk-limit')
    const panel=add(parent,'div',null,'source-report source-treasury')
    add(panel,'b','NOVA · 미국 재무부 일별 국채 수익률')
    add(panel,'small','기준일 · '+d.date+' 뉴욕 기준')
    const stats=add(panel,'dl')
    function row(key,label,value) {
      const cell=add(stats,'div')
      add(cell,'dt',label)
      add(cell,'dd',value).dataset.treasury=key
    }
    const pct=n=>n.toLocaleString('ko-KR',{minimumFractionDigits:2,maximumFractionDigits:6})+'%'
    row('two_pct','2년물',pct(d.two_pct))
    row('ten_pct','10년물',pct(d.ten_pct))
    row('slope_bps','10년물 − 2년물',(d.slope_bps>0?'+':'')+display(d.slope_bps)+' bp')
    add(panel,'small',d.slope_bps<0?'장단기 역전 · 2년물 금리가 더 높습니다.':
      d.slope_bps>0?'10년물 금리가 더 높습니다.':'두 만기의 금리가 같습니다.')
    sourceTime(panel,'재무부 자료 갱신',d.updated_ms)
    sourceTime(panel,'서버 수신',d.received_ms)
    add(panel,'small','장중 실시간 금리와 실제 발표 시각은 확인할 수 없습니다.')
  }
  function teamDollar(parent,team,opinion) {
    if (opinion.agent!=='NOVA' || opinion.status==='ERROR' ||
        (!Object.hasOwn(opinion.metrics,'broad_dollar') && !Object.hasOwn(opinion.input_ids||{},'broad_dollar'))) return
    const {broad_dollar:d}=dollarMetrics(team,opinion)
    if (!d) return add(parent,'p','광의 달러지수와 회의에 저장된 근거를 대조할 수 없습니다.','desk-limit')
    const panel=add(parent,'div',null,'source-report source-dollar')
    add(panel,'b','명목 광의 달러지수')
    add(panel,'small','연준 H.10 · FRED DTWEXBGS · 2006년 1월 기준 100')
    const stats=add(panel,'dl')
    for (const key of ['current','previous']) {
      const cell=add(stats,'div'), row=d[key]
      add(cell,'dt',row.date+' 관측')
      add(cell,'dd',row.value).dataset.dollar=key
    }
    const delta=add(stats,'div')
    add(delta,'dt','직전 관측 대비')
    add(delta,'dd',dollarChange(d)).dataset.dollar='change'
    sourceTime(panel,'서버 수신',d.received_ms)
    add(panel,'small','주간 공표 자료로 시차가 있습니다. DXY와 구성 통화 및 가중치가 다릅니다.')
  }
  function teamPolicy(parent,team,opinion) {
    if (opinion.agent!=='NOVA' || opinion.status==='ERROR' ||
        (!Object.hasOwn(opinion.metrics,'ecb_policy') && !Object.hasOwn(opinion.input_ids||{},'ecb_policy'))) return
    const {ecb_policy:d}=policyMetrics(team,opinion)
    if (!d) return add(parent,'p','ECB 정책금리와 회의에 저장된 근거를 대조할 수 없습니다.','desk-limit')
    const changes=policyChanges(d)
    const panel=add(parent,'div',null,'source-report source-policy')
    add(panel,'b','유럽중앙은행 (ECB) · 정책금리')
    add(panel,'small','적용일 · '+d.previous.date+' → '+d.current.date)
    const stats=add(panel,'dl')
    for (const [key,name] of Object.entries(policyNames)) {
      const cell=add(stats,'div')
      add(cell,'dt',name+'금리')
      add(cell,'dd',d.current[key]+'%').dataset.policy=key
      const prior=add(cell,'small','직전 '+d.previous[key]+'% · 변화 ')
      add(prior,'span',changes[key]).dataset.bp=key
    }
    sourceTime(panel,'서버 수신',d.received_ms)
    add(panel,'small','직전 변경 대비 금리 차이입니다. 1bp는 0.01%p이며 적용일은 금리가 효력을 갖는 날입니다.')
  }
  function teamFx(parent,team,opinion) {
    if (opinion.agent!=='NOVA' || opinion.status==='ERROR' ||
        (!Object.hasOwn(opinion.metrics,'fx') && !Object.hasOwn(opinion.input_ids||{},'fx'))) return
    const {fx:d}=fxMetrics(team,opinion)
    if (!d) return add(parent,'p','ECB 기준환율과 회의에 저장된 근거를 대조할 수 없습니다.','desk-limit')
    const rates=fxRates(d)
    const panel=add(parent,'div',null,'source-report source-fx')
    add(panel,'b','원달러 기준환율 · 1 USD')
    add(panel,'small','유럽중앙은행 (ECB) · 유로 기준 고시 환율로 환산')
    const stats=add(panel,'dl')
    for (const key of ['current','previous']) {
      const cell=add(stats,'div'), r=d[key]
      add(cell,'dt',r.date+' 고시')
      add(cell,'dd',rates[key]+'원').dataset.fx=key
      add(cell,'small','1 EUR = '+r.usd+' USD = '+r.krw+' KRW')
    }
    const change=add(stats,'div')
    add(change,'dt','직전 고시 대비')
    add(change,'dd',rates.change).dataset.fx='change'
    sourceTime(panel,'서버 수신',d.received_ms)
    add(panel,'small','고시일 기준 참고값입니다. 실시간 거래 환율과 다를 수 있으며 정확한 발표 시각은 제공되지 않습니다.')
  }
  function teamBls(parent,team,opinion) {
    if (opinion.agent!=='NOVA' || opinion.status==='ERROR') return
    const verified=blsMetrics(team,opinion)
    for (const [key,label] of Object.entries(blsSeries)) {
      if (!Object.hasOwn(opinion.metrics,key) && !Object.hasOwn(opinion.input_ids||{},key)) continue
      const d=verified[key]
      if (!d) {
        add(parent,'p','미국 '+label+' 발표와 회의에 저장된 근거를 대조할 수 없습니다.','desk-limit')
        continue
      }
      const panel=add(parent,'div',null,'source-report source-bls source-'+key)
      add(panel,'b',d.period+' 미국 '+(key==='cpi'?'소비자물가 (CPI-U)':'고용'))
      add(panel,'small','미국 노동통계국 · '+d.issue)
      const stats=add(panel,'dl')
      for (const [field,name,value,adjustment] of blsRows(d)) {
        const cell=add(stats,'div')
        add(cell,'dt',name+(adjustment?' · '+adjustment:''))
        add(cell,'dd',value).dataset.bls=field
      }
      if (Object.hasOwn(d,'previous_period'))
        add(panel,'small','이번 달 계절조정 전월비에서 직전 달 전월비를 뺀 차이입니다. 단위는 퍼센트포인트(%p)입니다.')
      for (const [field,name] of Object.entries(blsTimes)) sourceTime(panel,name,d[field])
    }
  }
  function teamChain(parent,team,opinion) {
    if (opinion.agent!=='WHALE' || opinion.status==='ERROR' ||
        (!Object.hasOwn(opinion.metrics,'onchain') && !Object.hasOwn(opinion.input_ids||{},'onchain'))) return
    const {onchain:d}=chainMetrics(team,opinion)
    if (!d) return add(parent,'p','BTC 블록 집계와 회의에 저장된 근거를 대조할 수 없습니다.','desk-limit')
    const panel=add(parent,'div',null,'source-report source-onchain')
    add(panel,'b','BTC 블록 집계 · mempool.space')
    add(panel,'small','회의 당시 6개 블록 · 높이 '+d.first_height+'~'+d.last_height)
    const stats=add(panel,'dl')
    for (const [field,label,unit] of [['tx_count','거래 수','건'],['fees_sat','수수료 합계',' sat'],['output_sat','출력액 합계',' sat']]) {
      const cell=add(stats,'div')
      add(cell,'dt',label)
      add(cell,'dd',d[field].toLocaleString('ko-KR')+unit).dataset.onchain=field
    }
    sourceTime(panel,'서버 수신',d.received_ms)
    add(panel,'small','블록 시각은 채굴자가 기록합니다. 채굴 보상 거래도 집계하며 출력액에는 거스름돈이 포함될 수 있습니다. '+
      '이 집계로 순이체액이나 특정 투자자의 의도를 알 수 없습니다.')
  }
  function teamSources(parent,team,opinion) {
    const {metrics,agent}=opinion
    if (!(agent==='NOVA' && metrics.source==='NYFED') && !metrics.prints) return
    const result=sourceMetrics(team,opinion), p=result.prints
    if (!p && !result.source) return add(parent,'p','회의에 저장된 추가 자료를 검증하지 못했습니다.','desk-limit')
    const panel=add(parent,'div',null,'source-report '+(p?'source-prints':'source-rates'))
    const heading=add(panel,'b',agent+(p?' · Bybit BTCUSDT 체결 표본':' · 뉴욕 연은 일일 금리'))
    const stats=add(panel,'dl')
    function row(label,value) {
      const cell=add(stats,'div')
      add(cell,'dt',label)
      add(cell,'dd',value)
    }
    if (!p) {
      const pct=n=>n.toLocaleString('ko-KR',{minimumFractionDigits:2,maximumFractionDigits:6})+'%'
      add(heading,'small','적용일 · '+result.effective_date+' 뉴욕 기준')
      row('EFFR · 실효 연방기금금리',pct(result.effr_pct))
      row('SOFR · 담보부 익일물금리',pct(result.sofr_pct))
      row('SOFR − EFFR',(result.spread_bps>0?'+':'')+display(result.spread_bps)+' bp')
      row('연방기금금리 목표 범위',pct(result.target_low_pct)+' ~ '+pct(result.target_high_pct))
      add(panel,'small','수정 여부 · EFFR '+revisions[result.effr_revision]+' / SOFR '+revisions[result.sofr_revision])
      add(panel,'small','NYFED 수신 · '+stamp(result.received_ms))
      add(panel,'small','적용일의 관측치입니다. 금리 전망이나 자산 가격의 방향을 단정할 수 없습니다.')
      return
    }
    const btc=n=>display(n)+' BTC'
    const precise=n=>time(n,true,true)+'.'+String(n%1000).padStart(3,'0')+' '+$('zone').textContent
    add(heading,'small','직전 5분봉 일부 · '+p.count+'건 · 총 '+btc(p.volume_btc))
    if (agent==='WHALE') {
      row('중앙값',btc(p.median_btc))
      row('99백분위',btc(p.p99_btc))
      row('최대 체결',btc(p.max_btc))
    } else {
      row('테이커 매수 · '+p.buy_count+'건',btc(p.buy_btc))
      row('테이커 매도 · '+p.sell_count+'건',btc(p.sell_btc))
    }
    add(panel,'small','첫 체결 · '+precise(p.first_ms))
    add(panel,'small','마지막 체결 · '+precise(p.last_ms))
    add(panel,'small','거래소 시각 · '+precise(p.provider_ms))
    if (p.confirm_received_ms) {
      add(panel,'small','마감 전 수신 · '+precise(p.received_ms))
      add(panel,'small','마감 후 조회 · 거래소 시각 '+precise(p.confirm_provider_ms))
      add(panel,'small','마감 후 재확인 · '+precise(p.confirm_received_ms))
      add(panel,'small','마감 후 조회에 해당 봉의 일반 체결 없음 · 마감 전 표본을 이 봉에서만 사용했습니다.')
    } else add(panel,'small','Bybit 수신 · '+precise(p.received_ms))
    add(panel,'small',agent==='WHALE'?'이 표본으로 온체인 이동이나 특정 투자자의 의도를 식별할 수 없습니다.':
      '표본의 체결 방향만 집계합니다. 전체 봉의 매수·매도량이나 호가를 보여주지 않습니다.')
  }
  function teamCorrelations(parent,team,opinion) {
    if (opinion.agent!=='QUANT' || opinion.status==='ERROR' || team.source!=='BYBIT') return
    const {correlations:rows}=correlationMetrics(team,opinion)
    if (!rows) {
      const received=Object.hasOwn(opinion.metrics,'correlations') || Object.hasOwn(opinion.input_ids || {},'paired')
      return add(parent,'p',received?'상관계수의 저장 근거를 확인할 수 없습니다. 회차를 다시 열어 검산하세요.':
        '이 회차에는 상관계수가 없습니다. 비교 종목 자료 수신 후 새 연구 분석을 요청하세요.','desk-limit')
    }
    const panel=add(parent,'div',null,'peer-report pair-report')
    add(panel,'b','BTCUSDT와의 수익률 상관계수')
    add(panel,'small','Bybit · 5분 수익률 20쌍 · 피어슨 r')
    add(panel,'small',stamp(rows[0].start_ms)+' ~ '+stamp(rows[0].end_ms))
    for (const p of rows) {
      const item=add(panel,'div',null,'peer-row')
      item.dataset.symbol=p.symbol
      const header=add(item,'div',null,'peer-heading')
      add(header,'b',p.symbol)
      add(header,'strong',p.r===null?'계산 보류':'r = '+(p.r>=0?'+':'')+p.r.toFixed(4))
      if (p.r===null) add(item,'span','한쪽 이상의 수익률이 일정합니다.')
      else {
        const scale=add(item,'div',null,'pair-scale')
        scale.setAttribute('aria-hidden','true')
        const bar=add(scale,'i')
        bar.style.left=(50+Math.min(0,p.r)*50)+'%'
        bar.style.width=(Math.abs(p.r)*50)+'%'
        const labels=add(item,'small',null,'pair-labels')
        for (const label of ['−1 반대 방향','0','+1 같은 방향']) add(labels,'span',label)
      }
      add(item,'small','거래소 시각 · '+stamp(p.provider_ms))
      add(item,'small','Bybit 수신 · '+stamp(p.received_ms))
    }
    add(panel,'small','짧은 구간의 동행 정도입니다. 인과관계나 다음 가격 방향을 뜻하지 않습니다.')
    if (!briefData) return
    const ask=add(panel,'button','QUANT에게 상관계수 묻기','pair-ask')
    const note=add(panel,'small')
    note.setAttribute('role','status')
    ask.type='button'
    ask.setAttribute('aria-controls','brief-form')
    ask.disabled=!focusAvailable(team)
    ask.onclick=event=>{
      if (event.isTrusted && ask.isConnected)
        prepareTask(team,'QUANT','ASK',note,'이번 회차 BTC의 5분 수익률 상관계수를 알려줘.')
    }
  }
  function teamPeers(parent,opinion) {
    if (!Object.hasOwn(opinion.metrics,'universe') && !Object.hasOwn(opinion.metrics,'peer')) return
    const {universe,peer}=peerMetrics(opinion)
    if (!universe && !peer) return add(parent,'p','저장된 비교 자료를 확인할 수 없습니다.','desk-limit')
    const panel=add(parent,'div',null,'peer-report')
    // Keep small, nonzero return differences distinguishable from tied ranks.
    const signed=n=>(n>0?'+':'')+(n && Math.abs(n)<0.00005 ? n.toPrecision(4) : n.toFixed(4))
    const multiple=n=>n.toLocaleString('ko-KR',{maximumFractionDigits:4})
    add(panel,'b',universe?'HUNTER · 5봉 변화율 순위':'FLOW · 거래소별 BTC 종가 비교')
    add(panel,'small','회의 기록 · '+stamp(opinion.close_ms)+' 마감')
    for (const p of universe || [peer]) {
      const item=add(panel,'div',null,'peer-row')
      item.dataset.symbol=p.symbol
      item.dataset.source=p.source
      const header=add(item,'div',null,'peer-heading')
      add(header,'b',(universe?p.rank+'위 · ':'OKX · ')+p.symbol)
      add(header,'strong',universe?signed(p.change5_pct)+'%':display(p.close)+' USDT')
      if (universe) {
        item.dataset.candidate=String(p.candidate)
        add(item,'span',(p.symbol==='BTCUSDT'?'비교 기준':'BTC 대비 '+signed(p.relative_pct)+'%p')+
          ' · 앞선 5봉 '+signed(p.previous5_pct)+'%')
        add(item,'span','거래량 '+multiple(p.volume_ratio)+'배 · '+p.reason,'peer-reason')
      } else {
        if (Number.isFinite(opinion.metrics.close)) add(item,'span','BYBIT 종가 '+display(opinion.metrics.close)+' USDT')
        add(item,'span','OKX 대비 BYBIT 종가 차이 '+signed(p.price_diff_bps)+' bp')
        add(item,'span','OKX 거래량 '+multiple(p.volume_ratio)+'배')
      }
      add(item,'small',p.received_ms===null?'BYBIT · 기준 봉':
        p.source+' 수신 · '+stamp(p.received_ms))
      if (p.provider_ms!==null) add(item,'small','거래소 시각 · '+stamp(p.provider_ms))
    }
    add(panel,'small','거래량은 각 시장의 직전 20봉 평균 대비 배수입니다.'+
      (universe?' 순위는 비교 자료가 있는 종목에 한합니다.':' 종가 차이로 실제 체결 가능성을 판단할 수 없습니다.'))
  }
  const roundSelect=$('brief-round'), agentSelect=$('brief-agent'), taskSelect=$('brief-task')
  const question=$('brief-question')
  const errors=$('brief-errors'), errorRole=$('brief-error-role')
  const errorAsk=$('brief-error-ask'), errorNote=$('brief-error-note')
  for (const name of names) add(errorRole,'option',name).value=name
  let briefData=null, briefActive=false, replySeq=0

  function clearBrief() {
    briefActive=false
    replySeq=0
    briefData=null
    for (const id of ['brief-items','brief-round','brief-agent','brief-parent','brief-members','brief-count'])
      $(id).replaceChildren()
    question.value=''
    question.setCustomValidity('')
    taskSelect.value='ASK'
    errors.open=false
    errors.hidden=true
    errorRole.value='PULSE'
    errorNote.textContent=''
    $('brief-modes').hidden=$('brief-panel').hidden=true
  }
  function briefRound() {
    return briefData?.rounds.find(r=>r.seq===Number(roundSelect.value))
  }
  function briefEnabled(round) {
    return tab==='team' && journal && !journal.audit_sealed && briefActive && !op && !access && !document.hidden && round &&
      round.remaining>0 && !(round.seq===study()?.seq && study().paused)
  }
  function updateBrief() {
    const round=briefRound()
    if (!round) return
    const enabled=briefEnabled(round)
    const parent=briefData.items.find(item=>item.seq===replySeq)
    errors.hidden=round.source!=='BYBIT'
    if (errors.hidden) errors.open=false
    errorRole.disabled=errorAsk.disabled=errors.hidden || !enabled || !!replySeq
    errorNote.textContent=parent?'후속 질문을 해제한 뒤 회고를 준비하세요.':''
    const group=briefData.channels[agentSelect.value]
    $('brief-members').textContent=group?group.members.join(' · '):''
    $('brief-count').textContent=journal?.audit_sealed?'읽기 전용':round.seq===study().seq && study().paused?'회의 일시정지 중':
      round.remaining?'이 회차에서 '+round.remaining+'건 남음':'회차별 12건 소진'
    $('brief-context').hidden=!parent
    $('brief-parent').textContent=parent?'#'+parent.seq+' 후속 '+(parent.depth+1)+'/3 · '+parent.question:''
    roundSelect.disabled=agentSelect.disabled=!!op || !!parent
    taskSelect.disabled=question.disabled=$('brief-send').disabled=!enabled
    $('brief-clear').disabled=!!op
    question.required=taskSelect.value==='ASK'
    question.placeholder=prompts[taskSelect.value]
    $('brief-send').textContent=question.required?'질문 보내기':'업무 지시'
    $('brief-export').disabled=!!op || !briefData.items.length
    for (const button of $('brief-items').querySelectorAll('.brief-follow')) {
      const item=briefData.items.find(m=>m.seq===Number(button.dataset.seq))
      button.disabled=item.depth>=3 || !briefEnabled(briefData.rounds.find(r=>r.seq===item.round_seq))
    }
  }
  function openBrief({agent,task='ASK',question:prompt='',reply,roundSeq=reply?.round_seq}={}) {
    if (!briefData || op || tab!=='team' || !Object.hasOwn(prompts,task) ||
        !(researchers.includes(agent) || channels.includes(agent))) return false
    const round=roundSeq===undefined?briefData.rounds[0]:briefData.rounds.find(r=>r.seq===roundSeq)
    if (!round || (study().paused && round.seq===study().seq) || reply?.depth>=3) return false
    briefActive=true
    replySeq=reply?.seq||0
    roundSelect.value=String(round.seq)
    agentSelect.value=agent
    taskSelect.value=task
    question.value=prompt
    question.setCustomValidity('')
    $('team-question').value=''
    draw()
    $('brief-form').scrollIntoView({block:'start'})
    question.focus({preventScroll:true})
    return true
  }
  // A retrospective is scoped to the selected round, which may be older
  // than the meeting on screen. Never silently substitute the latest one.
  errorAsk.onclick=async event=>{
    const round=briefRound(), name=errorRole.value
    const ready=()=>errors.open && !errors.hidden && !errorAsk.disabled && !archiveTask &&
      dialog.open && briefData===journal?.dialogue && briefEnabled(round) &&
      round===briefRound() && round.source==='BYBIT' && !replySeq &&
      names.includes(name) && name===errorRole.value
    if (!event.isTrusted || !ready() || !await signedIn() || !ready()) return
    if (draft || question.value || $('team-question').value) {
      errorNote.textContent=!question.value && $('team-question').value?'회의 중 1대1에서 작성 중인 질문을 먼저 보내거나 입력을 지우세요.':
        '작성 중인 질문을 먼저 보내거나 입력을 지운 뒤 회고를 준비하세요.'
      errorNote.scrollIntoView({block:'nearest'})
      return
    }
    errors.open=false
    openBrief({agent:'MEMORY',task:'ASK',roundSeq:round.seq,
      question:'당시 보관함 기준 7인 '+name+'의 같은 국면 반복 오류를 알려줘'})
  }
  function briefHistory() {
    const items=$('brief-items')
    items.replaceChildren()
    if (!briefData.items.length) add(items,'small','저장한 업무와 질문이 없습니다.')
    for (const item of [...briefData.items].reverse()) {
      const thread=add(items,'details')
      thread.open=items.childElementCount===1
      thread.dataset.seq=item.seq
      const label=briefData.channels[item.agent]?.label || item.agent
      const task=taskSelect.querySelector('option[value="'+item.task+'"]').textContent
      const title=add(thread,'summary','#'+item.seq+' · '+label+' · '+task+' · '+item.replies.length+'명')
      add(title,'small',stamp(item.created_ms)+(item.reply_seq?' · #'+item.reply_seq+'의 후속':''))
      add(thread,'small','기록 #'+item.round_seq+' · '+item.source+' '+stamp(item.close_ms)+' 마감')
      add(thread,'p',item.question)
      const follow=add(thread,'button',item.depth>=3?'후속 3회 완료':'후속 질문','brief-follow')
      follow.dataset.seq=item.seq
      follow.onclick=()=>openBrief({agent:item.agent,reply:item})
      for (const reply of item.replies) {
        const node=add(thread,'div',null,'brief-answer')
        node.dataset.agent=reply.agent
        add(node,'b',reply.agent+' · '+findings[reply.status])
        if (reply.verification!=='NONE') add(node,'small',checks[reply.verification],reply.verification)
        answerText(node,reply)
      }
    }
  }
  function drawBrief() {
    const saved=study(), next=journal?.dialogue
    if (tab!=='team' || !saved || !next) {
      if (briefData) clearBrief()
      return
    }
    if (briefData!==next) {
      const previous=briefRound(), target=agentSelect.value
      if (saved.seq!==briefData?.rounds[0]?.seq) clearBrief()
      briefData=next
      roundSelect.replaceChildren()
      for (const r of next.rounds)
        add(roundSelect,'option','#'+r.seq+' · '+r.round+'차 · '+stamp(r.close_ms)+' · '+r.source).value=r.seq
      if (previous && next.rounds.some(r=>r.seq===previous.seq) && briefActive)
        roundSelect.value=String(previous.seq)
      agentSelect.replaceChildren()
      const people=add(agentSelect,'optgroup'), groups=add(agentSelect,'optgroup')
      people.label='개인'
      groups.label='전체·부서'
      for (const name of researchers) add(people,'option',name).value=name
      for (const code of channels) add(groups,'option',next.channels[code].label).value=code
      if (target && briefActive) agentSelect.value=target
      if (!next.items.some(item=>item.seq===replySeq)) replySeq=0
      briefHistory()
    }
    if (saved.finished) briefActive=true
    $('brief-modes').hidden=false
    $('brief-direct').disabled=saved.finished || !!op
    $('brief-open').disabled=!!op
    $('brief-direct').ariaPressed=String(!briefActive)
    $('brief-open').ariaPressed=String(briefActive)
    $('brief-panel').hidden=!briefActive
    $('team-ask').hidden=briefActive
    updateBrief()
  }
  const agendaPanel=$('team-agenda'), focusPanel=$('team-focus')
  let agendaTeam=null
  function focusAvailable(team) {
    const current=briefData?.rounds[0]
    return team===study() && tab==='team' && dialog.open && !document.hidden && !op && !access &&
      briefData===journal?.dialogue && current?.seq===team.seq && current.remaining>0 && !team.paused
  }
  function taskReceipt(team,agent,reference,task) {
    // A group reply or a different round can cite the very same opinion.
    // Validate the latest match, never fall back to an older answer on damage.
    const item=briefData?.items.slice().reverse().find(m=>m.round_seq===team.seq &&
      m.agent===agent && (!task || m.task===task))
    const reply=item?.replies[0]
    return reply && item.replies.length===1 && reply.agent===agent &&
      reply.reference===reference && citedAnswer(reply)?item:null
  }
  function seatReceipts(team) {
    const numbers={}
    if (team && briefData && briefData===journal?.dialogue && briefData.rounds[0]?.seq===team.seq) {
      for (const {agent,opinion_id} of team.opinions) {
        const item=taskReceipt(team,agent,opinion_id)
        if (item) numbers[agent]=item.seq
      }
    }
    room.receipts(team,journal?.version,Object.freeze(numbers))
  }
  async function openSeatReceipt(agent,seq,selected) {
    const team=study(), current=journal, version=current?.version
    const reference=team?.opinions.find(o=>o.agent===agent)?.opinion_id
    const ready=()=>selected() && dialog.open && tab==='team' && !document.hidden && !op && !access &&
      reference && team===study() && current===journal && current.version===version &&
      briefData===current.dialogue && taskReceipt(team,agent,reference)?.seq===seq
    if (!ready() || !await signedIn() || !ready()) return
    // Read only. Do not prefill a question, consume a turn or reset either draft.
    const card=$('brief-items').querySelector(':scope > details[data-seq="'+seq+'"]')
    if (!card) return
    briefActive=true
    drawBrief()
    card.open=true
    card.querySelector('summary').focus({preventScroll:true})
    const body=$('desk-body')
    body.scrollTop+=card.getBoundingClientRect().top-body.getBoundingClientRect().top-8
  }
  function prepareTask(team,agent,task,note,prompt='') {
    if (!focusAvailable(team)) return
    if (draft || replySeq || question.value || $('team-question').value) {
      note.textContent='작성 중인 질문을 먼저 보내거나 입력을 지우고 후속 질문을 해제하세요.'
      note.scrollIntoView({block:'nearest'})
      return
    }
    note.textContent=''
    openBrief({agent,task,question:prompt})
  }
  const evidencePanel=$('team-evidence'), evidenceRows=$('evidence-rows'), evidenceFilter=$('evidence-filter')
  function filterEvidence() {
    let count=0
    for (const row of evidenceRows.children) {
      const status=row.dataset.status, filter=evidenceFilter.value
      row.hidden=filter!=='all' && (filter==='attention'?['PARTIAL','OBSERVED'].includes(status):
        status!==filter.toUpperCase())
      if (!row.hidden) count++
    }
    $('evidence-count').textContent=count+'명 표시 · 전체 '+evidenceRows.childElementCount+'명'
  }
  evidenceFilter.onchange=filterEvidence
  function drawEvidence(team) {
    if (team===agendaTeam) {
      for (const b of evidenceRows.querySelectorAll('.evidence-gaps')) b.disabled=!focusAvailable(team)
      return
    }
    const same=team && team.seq===agendaTeam?.seq
    if (!same) {
      evidenceFilter.value='all'
      evidencePanel.open=false
    }
    const note=$('evidence-notice')
    evidenceRows.replaceChildren()
    $('evidence-round').textContent=$('evidence-time').textContent=$('evidence-count').textContent=note.textContent=''
    $('evidence-body').hidden=true
    evidencePanel.hidden=!team || !Object.hasOwn(team,'evidence')
    if (evidencePanel.hidden) return
    const doc=evidenceFor(team)
    if (!doc) {
      note.textContent='이 회차의 자료와 의견을 연결할 수 없습니다. 저장 기록을 다시 확인하세요.'
      return
    }
    $('evidence-body').hidden=false
    $('evidence-round').textContent='· 분석 #'+team.seq
    $('evidence-time').textContent=team.source+' · '+stamp(doc.asof_ms)+' 기준'
    const current=briefData?.rounds[0]
    note.textContent=team.paused?'회의를 재개한 뒤 요청하세요.':
      current?.seq!==team.seq?'대화 기록을 다시 확인하세요.':!current.remaining?'이번 회차의 요청 한도를 모두 사용했습니다.':''
    for (const opinion of team.opinions) {
      const {agent,opinion_id,status,input_ids,missing}=opinion
      const row=add(evidenceRows,'article')
      Object.assign(row.dataset,{agent,status})
      add(row,'b',agent+' · '+findings[status])
      add(row,'small','의견 '+opinion_id.slice(0,12))
      if (!Object.keys(input_ids).length) add(row,'p','전달된 자료 없음')
      for (const key of Object.keys(input_ids)) {
        const r=doc.inputs[key]
        // RSS health is a distinct receipt, including when no article made
        // it into the research window. Don't count failed sources as news.
        const label=key==='news' && !r.count && Object.hasOwn(input_ids,'rss')?'분석에 전달된 기사 0건':r.label
        const detail=key==='rss' && !r.count?label:label+' · '+inputStates[r.status]
        const input=add(row,'div',detail)
        Object.assign(input.dataset,{input:key,status:r.status})
        add(input,'small','참조 '+r.id.slice(0,12))
      }
      if (missing.length) {
        add(row,'p',status==='ERROR'?failureReason(opinion)+' · 투표 제외. 누락 확인은 저장 기록만 조회합니다.':
          '확인 필요 · '+missing.map(k=>code(issues,k)?issues[k]:k).join(' · '))
        const receipt=taskReceipt(team,agent,opinion_id,'GAPS')
        if (receipt) add(row,'small','누락 확인 답변 #'+receipt.seq)
      }
      const actions=add(row,'div',null,'evidence-actions')
      const detail=add(actions,'button','의견 보기','evidence-details')
      detail.type='button'
      detail.setAttribute('aria-label',agent+' 의견 보기')
      detail.onclick=()=>{if (team===study() && detail.isConnected && !document.hidden) openOpinion(agent)}
      if (!missing.length) continue
      const gaps=add(actions,'button','누락 확인','evidence-gaps')
      gaps.type='button'
      gaps.setAttribute('aria-label',agent+' 누락 확인 준비')
      gaps.setAttribute('aria-controls','brief-form')
      gaps.disabled=!focusAvailable(team)
      gaps.onclick=async event=>{
        if (!event.isTrusted || !gaps.isConnected || !focusAvailable(team) || !await signedIn()) return
        if (gaps.isConnected && evidencePanel.open && !row.hidden) prepareTask(team,agent,'GAPS',note)
      }
    }
    filterEvidence()
  }
  function drawFocus(team,agenda) {
    focusPanel.replaceChildren()
    focusPanel.hidden=!agenda || !Object.hasOwn(team,'focus')
    focusPanel.open=false
    if (focusPanel.hidden) return
    const reviewers=focusFor(team,agenda)
    if (!reviewers) {
      add(focusPanel,'summary','추가 검토 대상 확인 필요')
      add(focusPanel,'p','이번 회차의 서면 의견과 담당자를 연결하지 못했습니다. 저장 기록을 다시 확인하세요.')
      return
    }
    add(focusPanel,'summary','안건별 추가 검토 · '+reviewers.length+'명')
    add(focusPanel,'p','이번 회차의 서면 의견을 검토합니다. 담당자를 고른 뒤 업무 지시를 눌러야 전송됩니다.')
    const note=add(focusPanel,'p',team.paused?'회의를 재개한 뒤 요청하세요.':
      !briefData?'대화 기록을 확인한 뒤 요청하세요.':!briefData.rounds[0]?.remaining?'이번 회차의 요청 한도를 모두 사용했습니다.':'','desk-limit')
    note.setAttribute('role','status')
    for (const {agent,reference,purposes:keys,task} of reviewers) {
      const opinion=team.opinions.find(o=>o.agent===agent)
      const row=add(focusPanel,'article'), who=add(row,'div')
      add(who,'b',agent)
      add(who,'span',findings[opinion.status]+' · '+reference.slice(0,8))
      const label=taskSelect.querySelector('option[value="'+task+'"]').textContent
      const button=add(row,'button',label)
      button.dataset.agent=agent
      button.type='button'
      button.setAttribute('aria-label',agent+' '+label+' 준비')
      button.setAttribute('aria-controls','brief-form')
      button.disabled=!focusAvailable(team)
      if (agenda.length>1) add(row,'small',keys.map(k=>purposes[k][0]).join(' · '))
      if (task==='GAPS' && opinion.missing.length)
        add(row,'small',opinion.missing.map(k=>code(issues,k)?issues[k]:k).join(' · '))
      const receipt=taskReceipt(team,agent,reference,task)
      if (receipt) add(row,'small','저장된 답변 #'+receipt.seq+' · '+(checks[receipt.replies[0].verification] || label))
      button.onclick=event=>{
        if (event.isTrusted && button.isConnected) prepareTask(team,agent,task,note)
      }
    }
  }
  function drawAgenda(team) {
    drawEvidence(team)
    if (team===agendaTeam) {
      const retry=$('team-agenda-retry')
      if (retry) retry.disabled=!!op
      for (const button of focusPanel.querySelectorAll('button')) button.disabled=!focusAvailable(team)
      return
    }
    agendaTeam=team
    agendaPanel.replaceChildren()
    agendaPanel.hidden=!team || (!Object.hasOwn(team,'agenda') && !team.agenda_error)
    const sections=agendaPanel.hidden?null:agendaFor(team)
    drawFocus(team,sections)
    if (agendaPanel.hidden) return
    if (!sections) {
      add(agendaPanel,'p','회의 목적과 분석 근거를 확인할 수 없습니다. 저장한 기록을 다시 확인하세요.')
      const retry=add(agendaPanel,'button','기록 다시 확인')
      retry.id='team-agenda-retry'
      retry.type='button'
      retry.disabled=!!op
      retry.onclick=event=>{
        if (event.isTrusted && !op && team===study() && tab==='team') send('view')
      }
      return
    }
    add(agendaPanel,'small','분석 #'+team.seq+' · '+(team.finished?'종료된 회의':'이번 회의')+' 목적')
    for (const {purpose,agent,reference,status,lines} of sections) {
      const article=add(agendaPanel,sections.length>1?'details':'article')
      Object.assign(article.dataset,{purpose,agent,status})
      const title=add(article,sections.length>1?'summary':'h3',purposes[purpose][0])
      add(title,'span',agendaStates[status])
      for (const line of lines) speechText(article,line)
      const cite=add(article,'button',agent+' 근거 보기')
      cite.type='button'
      cite.onclick=()=>{if (team===study()) openOpinion(agent)}
      add(article,'small','참조 의견 · '+reference.slice(0,12))
    }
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
        answerText(reply,q)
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
        speechText(speech,exchange.text)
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
      const failure=failureReason(r)
      add(item,'b',failure?failure+' · 투표 제외':decision[r.direction]+' · '+r.summary,'desk-verdict')
      if (r.agent==='MEMORY') memoryEntry(item,r,saved)
      teamMetrics(item,r)
      teamDepth(item,saved,r)
      teamPerp(item,saved,r)
      teamSources(item,saved,r)
      teamChain(item,saved,r)
      teamTreasury(item,saved,r)
      teamDollar(item,saved,r)
      teamPolicy(item,saved,r)
      teamFx(item,saved,r)
      teamBls(item,saved,r)
      teamPeers(item,r)
      teamCorrelations(item,saved,r)
      for (const [label,lines] of [['판단 근거',r.evidence],['반대 근거',r.counter],['시나리오',r.scenarios],
        ['재검토 조건',r.invalid_if],['불확실성',[r.uncertainty]],['누락 자료',failure?[]:r.missing]]) {
        if (!lines.length) continue
        const block=add(item,'div',null,'desk-line')
        add(block,'b',label)
        for (const line of lines) add(block,'span',Object.hasOwn(issues,line)?issues[line]:line)
      }
      add(item,'small','의견 ID · '+r.opinion_id.slice(0,12))
      if (briefData) {
        const button=add(item,'button',r.agent+' 업무 지시','brief-role')
        button.disabled=saved.paused
        button.onclick=()=>openBrief({agent:r.agent})
      }
    }
  }

  function detail(parent,r) {
    if (!r) return
    const head=add(parent,'div',null,'desk-heading')
    add(head,'b',r.agent+' · '+r.task)
    add(head,'strong',decision[r.decision],r.decision)
    ruleText(add(parent,'p',null,'desk-verdict'),r.result)
    const list=add(parent,'dl',null,'desk-values')
    for (const [key,value] of Object.entries(r.metrics)) {
      const item=add(list,'div')
      add(item,'dt',key)
      add(item,'dd',display(value))
    }
    for (const [title,key] of [['판단 근거','evidence'],['반대 근거','counter'],['위험 요소','risk'],['재검토 조건','invalid_if']]) {
      const line=add(parent,'div',null,'desk-line')
      add(line,'b',title)
      ruleText(add(line,'span'),r[key])
    }
  }
  function transcript(parent,d) {
    for (const line of d.discussion) {
      const block=add(parent,'div',null,'desk-speech')
      add(block,'b',line.agent+(line.target?' → '+line.target:''))
      ruleText(add(block,'p'),line.text)
    }
  }
  function meetingTurn(parent,event,expanded=false) {
    const item=add(parent,'details')
    item.dataset.turn=event.seq
    const role=event.kind==='ASK'?' · '+event.data.agent:''
    add(item,'summary',actions[event.kind]+' #'+event.seq+role+' · '+stamp(event.created_ms))
    item.open=expanded
    if (event.data.answer) add(item,'p',event.data.question+' — '+event.data.answer)
    transcript(item,event.data)
    return item
  }
  function earlierTurns({opening,cursor,omitted},jump) {
    const original=journal
    const entries=add(content,'div')
    entries.id='desk-older-entries'
    const button=add(content,'button')
    button.id='desk-earlier'
    button.type='button'
    button.setAttribute('aria-controls',entries.id)
    const note=add(content,'p')
    note.setAttribute('role','status')
    const label=()=>{
      if (jump) jump.hidden=!omitted
      button.hidden=!omitted
      button.textContent='이전 질문·분석 더 보기 · 남은 '+omitted+'건'
    }
    label()
    if (jump) jump.onclick=()=>{button.focus();button.scrollIntoView({block:'center'})}
    const current=()=>button.isConnected && tab==='meeting' && dialog.open && !document.hidden &&
      journal?.owner===original.owner && journal.version===original.version &&
      !op && !access && !pendingSeven() && sessionActive()
    button.onclick=async event=>{
      if (!event.isTrusted || !omitted || button.disabled || !current()) return
      const controller=new AbortController()
      const timeout=setTimeout(()=>controller.abort(),10000)
      button.disabled=true
      note.textContent='저장된 회의록을 확인하고 있습니다.'
      try {
        const response=await fetch('/api/desk',{method:'POST',cache:'no-store',signal:controller.signal,
          headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'meeting_entries',
            owner:original.owner,expected:original.version,opening_seq:opening.seq,before_seq:cursor.seq})})
        if (!current()) return
        if (response.status===403) return close()
        if (response.status===409) {
          note.textContent='기록이 변경됐습니다. 분석가 데스크를 다시 열어 최신 기록을 확인하세요.'
          return
        }
        if (!response.ok) throw Error()
        const result=await response.json()
        if (!current()) return
        if (!validEarlier(result,original,opening,cursor,omitted)) throw Error()
        const page=result.meeting_entries
        const batch=document.createDocumentFragment()
        for (const entry of page.items) meetingTurn(batch,entry)
        const first=batch.firstElementChild
        entries.append(batch)
        cursor=page.items.at(-1)
        omitted=page.remaining
        label()
        note.textContent=omitted?'이전 기록 '+page.items.length+'건을 불러왔습니다.':'이 회의의 질문과 분석을 모두 불러왔습니다.'
        first.querySelector('summary').focus()
      } catch {
        if (current()) note.textContent='이전 기록을 확인하지 못했습니다. 연결을 확인하고 다시 시도하세요.'
      } finally {
        clearTimeout(timeout)
        button.disabled=false
        if (button.isConnected && note.textContent==='저장된 회의록을 확인하고 있습니다.') note.textContent=''
      }
    }
  }
  function drawContent() {
    content.replaceChildren()
    if (tab==='team') return teamView()
    if (tab==='detail') return detail(content,row())
    if (tab==='compare') {
      add(content,'p','같은 마감 봉을 기준으로 비교합니다. 최종 판단은 표결에 더하지 않습니다.')
      for (const name of names) {
        const r=publicRow(name)
        if (!r) continue
        const item=add(content,'button',null,'desk-compare')
        item.dataset.compare=name
        add(item,'b',name+' · '+(r.status==='COMPLETE'?decision[r.decision]:labels[r.status]))
        add(item,'span',r.evidence)
        item.onclick=()=>choose(name,'detail')
      }
      return
    }
    if (tab==='history') {
      const events=recent().filter(e=>e.data.rows?.[select.value])
      add(content,'p',journal?'최근 '+journal.events.length+'건 중 '+select.value+' 참여 '+events.length+'건 · 계정 만료 시 삭제됩니다.':
        missingJournal()?'저장 기록을 불러오지 못했습니다. 연결과 보관함을 다시 확인하세요.':
          '내 보관함에 로그인하면 분석·질문·회의 기록을 확인할 수 있습니다.')
      for (const {kind,data:d,created_ms,seq} of events) {
        const item=add(content,'details')
        const row=d.rows[select.value]
        const result=row.status==='COMPLETE'?decision[row.decision]:labels[row.status]
        const number=kind==='SUBMIT'?' #'+seq:''
        add(item,'summary',stamp(created_ms)+' · '+actions[kind]+number+' · '+result)
        add(item,'p',d.source+' · '+stamp(d.close_ms)+' 마감')
        if (d.answer) add(item,'p',d.question+' — '+d.answer)
        detail(item,d.rows[select.value])
        transcript(item,d)
      }
      return
    }
    const extra=restoredCall(journal), latest=latestMeeting(extra)
    if (journal?.meeting_history && !extra) {
      add(content,'p','이 회의의 원본 기록을 확인할 수 없습니다. 보관함을 다시 열어 주세요.','desk-limit')
      return
    }
    if (!latest) {
      add(content,'p',missingJournal()?'참석 상태 확인 대기 · 보관함에서 회의록을 다시 확인하세요.':
        '회의를 소집하면 독립 분석 6건을 발표하고 서로의 근거를 검토합니다. COMMANDER가 위험 조건을 확인한 뒤 결론을 기록합니다.')
      return
    }
    const finished=latest.kind==='SUBMIT'
    add(content,'b').id='desk-meeting-status'
    add(content,'p',latest.data.source+' · '+stamp(latest.data.close_ms)+' 마감')
    if (finished) {
      add(content,'p',latest.data.rows.COMMANDER.result,'desk-verdict')
      if (validPaper(journal.paper,journal.version)) {
        const opener=add(content,'button','개인 모의 원장 보기')
        opener.id='paper-open'
        opener.onclick=()=>{
          choose('COMMANDER','team')
          paper.open=true
          paper.querySelector('summary').focus()
          paper.scrollIntoView({block:'start'})
        }
      }
    }
    const rounds=recent().filter(e=>e.data.meeting_id===latest.data.meeting_id)
    let jump
    if (extra) {
      if (extra.omitted && rounds.length) {
        jump=add(content,'button','이전 기록 더 보기로 이동')
        jump.type='button'
        jump.setAttribute('aria-controls','desk-earlier')
      }
      if (extra.final) meetingTurn(content,extra.final,true)
      const opening=meetingTurn(content,extra.opening,!extra.final)
      opening.id='desk-opening'
      opening.querySelector('summary').textContent='최초 발표와 반박 · '+stamp(extra.opening.created_ms)
    }
    const tail=extra?rounds.filter(e=>e.kind!=='SUBMIT'):rounds
    for (const [index,event] of tail.entries()) meetingTurn(content,event,index===0 && (!finished || !extra))
    if (extra?.omitted) earlierTurns(extra,jump)
  }
  function showFailures(meta,saved) {
    const failed=saved.opinions.filter(o=>o.status==='ERROR')
    if (!failed.length || document.hidden) return
    const box=add(meta,'div')
    box.id='team-errors'
    const message=add(box,'div')
    message.setAttribute('role','status')
    add(message,'b','분석 오류 '+failed.length+'명 · 투표 제외','desk-limit')
    for (const role of failed) add(message,'div',role.agent+' · '+failureReason(role))
    add(message,'div','의견 검토는 실패한 담당자를 다시 실행하지 않습니다.')
    if (saved.source==='BYBIT' && failed.some(o=>['SHIELD','EXECUTOR'].includes(o.agent)))
      add(message,'div','해당 봉의 신규 모의 진입은 차단됩니다. 같은 봉에서 다시 계산해도 차단은 유지됩니다. 다음 확정봉에서 위험을 다시 검토하세요.','desk-limit')
    if (op) return
    const action=saved.paused?'resume':teamAllowed('revise')?'revise':'research'
    const button=$(action==='research'?'desk-research':'team-'+action)
    const hint=saved.paused?'일시정지 중입니다. 회의를 재개하거나 종료한 뒤 새 회의를 시작하세요.':
      !teamAllowed(action)?'자료와 연결 상태를 다시 확인한 뒤 새 회의를 시작하세요.':
      action==='revise'?'새 봉 재분석으로 다음 회차를 시작할 수 있습니다.':
      (saved.finished?'종료된 회의입니다. ':'')+'새 회의를 시작하면 15명이 다시 분석합니다. 기존 기록은 유지됩니다.'
    add(message,'div',hint)
    if (!teamAllowed(action) || button.disabled || button.closest('[hidden]')) return
    // Navigation only. A separate explicit action uses the existing controls
    // and all their normal session, freshness and policy checks.
    const jump=add(box,'button',button.textContent+' 버튼으로 이동')
    jump.id='team-error-action'
    jump.type='button'
    jump.setAttribute('aria-controls',button.id)
    jump.onclick=event=>{
      if (!event.isTrusted || !jump.isConnected || saved!==study() || !dialog.open ||
          !teamAllowed(action) || button.disabled || button.closest('[hidden]')) return
      button.focus({preventScroll:true})
      button.scrollIntoView({block:'center'})
    }
  }
  function draw() {
    if (!dialog.open || !data) return
    const [status,why]=displayState(), name=select.value
    showState(workHeading?displayState(true):[status,why])
    const locked=!canWrite(status), team=tab==='team', saved=study()
    const latest=recent().find(e=>matches(e.data) && e.data.rows?.[name])
    select.hidden=team
    $('desk-team-label').hidden=!team
    const history=data.status==='HISTORY', next=data.market.close_ms+300000
    const meta=$('desk-meta')
    meta.replaceChildren()
    if (journal?.audit_sealed) add(meta,'span',sealedGuide,'desk-limit')
    const wait=data.market_waits?.bybit
    const limited=wait?.reason==='MARKET_RATE_LIMITED'
    const warning=!limited && data.failed.includes('market')?' · 공개 시세 수집 실패':''
    add(meta,'b',(history?'과거 CSV':'Bybit 무기한')+' · '+stamp(data.market.close_ms)+' 마감'+warning)
    if (limited) add(meta,'span','Bybit 요청 제한 · '+(wait.remaining_seconds===null?
      '자동 요청 중지':'연결되면 허용 시각 이후 자동 재확인'),'desk-limit')
    if (team) {
      const coverage=data.peer_coverage
      if (journal && paperCurrent() && coverage?.close_ms===data.market.close_ms &&
          Array.isArray(coverage.symbols) && typeof coverage.okx==='boolean') {
        const primary=coverage.blocked_chart==='bybit'
        const secondary=coverage.blocked_chart==='okx'
        const peers=primary?[]:comparisons.filter(s=>coverage.symbols.includes(s))
        if (coverage.okx && !primary && !secondary) peers.push('OKX BTC')
        const waiting=coverage.collecting===true
        const label=peers.length?'새 회의 비교 가능 · '+peers.join(' · ')+(waiting?' · 추가 자료 수집 중':''):
          waiting?'이번 봉의 비교 자료를 수집하고 있습니다.':'이번 봉 비교 자료 미수신 · 새 회의는 BTC만 분석합니다.'
        const blocked=primary?'Bybit 차트 검증 실패 · 새 회의의 종목 순위, 상관관계와 거래소 비교를 보류합니다.':
          secondary?'OKX 차트 검증 실패 · 새 회의의 거래소 비교를 보류합니다.':''
        if (blocked) {
          add(meta,'span',blocked+' 관측 기록이 갱신되면 다시 확인하세요.','desk-limit').id='team-coverage'
          if (peers.length) add(meta,'span',label)
        } else add(meta,'span',label).id='team-coverage'
      }
      sourceCoverage(meta)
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
      add(meta,'span','15명 연구팀에는 주문 권한이 없습니다. 개인 원장은 모의 전용입니다.')
    } else {
      const last=latest?stamp(latest.created_ms):data.desk?.status==='READY'?checkedAt(data.desk.checked,true):'확인 대기'
      add(meta,'span','마지막 분석 '+last)
      const nextRun=missingJournal()?'보관함 재확인 후':health.lost?'연결 복구 후':
        health.checking?'시세 확인 후':health.fault || data.desk?.status!=='READY'?'자료 검증 후':
        history?(data.pending.includes('market')?'시세 확인 후':'직접 실행'):
        health.current?stamp(next)+' 마감 후 · 접속 중':'다음 확정봉 수신 후'
      add(meta,'span','다음 분석 · '+nextRun)
      add(meta,'span',pendingSeven()?'저장 기록 변경 · 참석 상태 확인 대기':
        missingJournal()?'참석 상태 확인 대기':
        active() && locked?'7명 회의 기록 보존 · 추가 분석 보류':
        active()?'7명 회의 참석 중 · 추가 분석은 전체 근거를 다시 대조합니다.':
        latestMeeting()?.kind==='SUBMIT'?'회의 종료 · 최종 의견 저장됨':'규칙 검토 참여 · 소집 대기')
    }
    if (history) add(meta,'span','과거 검증용 · 현재 시장과 별개입니다.')
    const prompt=!data.sandbox?'개인 명령은 보관함이 설정된 비공개 서버에서 사용할 수 있습니다.':
      team && access==='login'?'내 보관함에 로그인하면 연구를 실행하고 결과를 다시 열 수 있습니다.':
      access==='login' && !why?'근거는 바로 볼 수 있습니다. 분석 요청과 회의는 내 보관함 로그인 후 자동 저장됩니다.':''
    text('notice',[why,message,prompt].filter(Boolean).join(' '))
    drawRisk()
    drawPaper()
    drawAudit()
    drawRoom()
    follow()
    if (team && journal && !document.hidden) schedule.show(journal,!!op,paperCurrent())
    else schedule.clear()
    $('library-public').hidden=$('desk-login').hidden=access!=='login'
    $('desk-retry').hidden=!why && !missingJournal() && !(team && oldReport())
    $('desk-retry').disabled=!!op
    $('desk-controls').hidden=!data.sandbox && !why
    for (const k of ['run','all','submit','convene']) {
      const b=$('desk-'+k)
      b.hidden=team || !journal || (k==='submit' && !active()) || (k==='convene' && !!active())
      b.disabled=locked || team
    }
    $('desk-research').hidden=$('desk-review').hidden=!team || !journal
    $('desk-research').disabled=!teamAllowed('research')
    $('team-purpose-picker').hidden=!team || !journal
    teamPurpose.disabled=$('desk-research').disabled
    if (!journal) clearPurpose()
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
    if (team && saved) showFailures(meta,saved)
    drawBrief()
    seatReceipts(team?saved:null)
    drawAgenda(team && saved && !document.hidden?saved:null)
    for (const input of $('team-ask').elements) input.disabled=!teamAllowed('consult')
    questionPrompts()
    $('team-count').textContent=saved?saved.questions.length+'/'+maxQuestions:''
    text('run',active()?'추가 분석':latest?'재분석 요청':'개별 분석 실행')
    $('desk-ask').hidden=!journal || !['detail','meeting'].includes(tab)
    $('desk-ask').querySelector('button').disabled=locked
    $('desk-routing').hidden=$('desk-ask').hidden
    $('desk-assist').disabled=!!op || pendingSeven()
    $('desk-question').disabled=!!op || !journal
    const answer=recent().find(e=>e.kind==='ASK' && matches(e.data) && e.data.agent===name &&
      (tab!=='meeting' || (active() && e.data.meeting_id===journal.active.meeting_id)))
    $('desk-answer').hidden=!answer || $('desk-ask').hidden
    text('answer',answer?answer.data.question+' — '+answer.data.answer:'')
    select.disabled=!!op
    for (const b of $('desk-tabs').children) b.ariaPressed=String(b.value===tab)
    // Meeting and history entries come from the private journal. A public
    // CURRENT/DELAYED transition must not reset the reader's open entries.
    const journalOnly=tab==='meeting' || tab==='history'
    // A rule audit can fail or recover independently of the market digest.
    // Its optional check time may be missing on both sides of the change.
    const ballots=tab==='detail' || tab==='compare'
    const evidence=ballots?[data.desk?.status,tab==='detail'?row():names.map(publicRow)]:
      journalOnly?null:data.desk?.checked
    const key=JSON.stringify([journalOnly?null:data.snapshot_id,evidence,
      journal?.owner,journal?.version,
      saved?.seq,!!saved?.review,tab,name,pendingSeven(),missingJournal(),$('zone').textContent])
    if (key!==rendered) {
      const focused=tab==='compare' && content.querySelector('.desk-compare:focus')?.dataset.compare
      const scroll=ballots && $('desk-body').scrollTop
      rendered=key
      drawContent()
      if (focused) content.querySelector('[data-compare="'+focused+'"]')?.focus({preventScroll:true})
      if (scroll) $('desk-body').scrollTop=scroll
    }
    // Availability can change without a new snapshot. Update only the label
    // so the reader's expanded speeches survive expiry and reconnection.
    if (tab==='meeting') {
      const heading=$('desk-meeting-status')
      if (heading) {
        const finished=latestMeeting()?.kind==='SUBMIT'
        const label=pendingSeven()?'새 기록 확인 중 · 이전 회의록':finished?'최종 의견 제출 완료':
          !active()?'기준 봉 변경 · 이전 회의':locked?'저장된 회의록 · 추가 분석 보류':'7명 참석 중 · 추가 분석 가능'
        if (heading.textContent!==label) heading.textContent=label
      }
    }
    const ask=$('memory-entry-ask')
    if (ask) ask.disabled=!!op || !!access || !saved || saved.paused || !briefData?.rounds[0]?.remaining
  }
  function choose(name,view) {
    draft=null
    select.value=name
    tab=view
    message=''
    $('desk-question').value=''
    $('team-question').value=''
    $('desk-body').scrollTop=0
    draw()
  }
  function clear() {
    resetSync()
    draft=null
    clearTimeout(expiry)
    sessionLimit=null
    op?.controller.abort()
    op=null
    journal=null
    rendered=null
    clearPurpose()
    $('team-purpose-picker').hidden=teamPurpose.disabled=true
    drawAgenda(null)
    message=access=''
    $('desk-question').value=''
    $('team-question').value=''
    $('team-agent').selectedIndex=0
    $('team-session').hidden=true
    $('team-count').textContent=''
    hideRisk()
    hidePaper()
    hideAudit()
    hideRoom()
    schedule.clear()
    clearBrief()
    for (const key of ['answer','notice','meta','content','state']) text(key,'')
  }
  function close() {
    clear()
    dialog.close()
  }
  // Suggestions only navigate to an existing, separately authorized control.
  // Typed text, model output and stored answers cannot trigger a write.
  let draft=null
  function suggest(route,question) {
    let focus='desk-notice'
    if (route.view==='BRIEF' && Object.hasOwn(prompts,route.task) &&
        (researchers.includes(route.agent) || channels.includes(route.agent))) {
      const target={agent:route.agent,task:route.task,question}
      choose('COMMANDER','team')
      if (openBrief(target)) return
      if (!study()) {
        draft=target
        message='연구팀 첫 회의가 필요합니다. 15명 독립 분석 후 질문을 확인하고 보내세요.'
        focus='desk-research'
      } else {
        message=study().paused?reasons.RESEARCH_PAUSED:reasons.RESEARCH_REQUIRED
      }
    } else if (route.view==='LEGACY' && names.includes(route.agent)) {
      choose(route.agent,'detail')
      $('desk-question').value=question
      message='7인 분석가 '+route.agent+'의 현재 근거를 확인하려면 질문을 누르세요.'
      focus='desk-question'
    } else if (route.view==='MEETING') {
      choose('COMMANDER','meeting')
      message=active()?'이 봉의 7인 회의가 진행 중입니다.':'BTC 7인 회의를 열려면 회의 소집을 누르세요.'
      if (!active()) focus='desk-convene'
    } else if (route.view==='RESEARCH' && exact(route,['view','purpose']) && code(purposes,route.purpose)) {
      choose('COMMANDER','team')
      const label=purposes[route.purpose][0]
      if (chosenPurpose && chosenPurpose!==route.purpose) {
        message=label+' 요청과 기존 선택이 다릅니다. '+purposes[chosenPurpose][0]+' 선택을 유지했습니다. 새 회의 목적을 확인하세요.'
        focus='team-purpose'
      } else {
        teamPurpose.value=chosenPurpose=route.purpose
        message='15인 '+label+' · 아직 소집하지 않았습니다. '+(teamAllowed('research')?
          '목적을 확인하고 '+$('desk-research').textContent+'을 눌러주세요.':
          study()?.paused?reasons.RESEARCH_PAUSED:'새 회의가 가능할 때 직접 시작하세요.')
        focus='desk-research'
      }
    } else if (['ORDERS','RECALL','OUTCOMES'].includes(route.view) && exact(route,['view','seq']) &&
        ((route.view!=='RECALL' && route.seq===null) || (Number.isSafeInteger(route.seq) && route.seq>0))) {
      choose('COMMANDER','team')
      if (!journal.audit || auditPanel.hidden) {
        message='평가 기록을 검증할 수 없어 조회를 중단했습니다. 개인 기록을 새로고침하세요.'
      } else if (route.view==='RECALL') {
        return openRecall(route.seq)
      } else {
        auditPanel.open=true
        archiveControls()
        if (route.view==='OUTCOMES') readReport(outcomes.review,route.seq)
        else {
          readReport(orderButton,route.seq)
          $('order-status').scrollIntoView({block:'start'})
        }
        return
      }
    } else if (route.view==='PAPER' && validPaper(journal.paper,journal.version)) {
      choose('COMMANDER','team')
      paper.open=true
      paper.querySelector('summary').focus()
      paper.scrollIntoView({block:'start'})
      return
    } else if (route.view==='STOP') {
      choose('COMMANDER','team')
      message=journal.risk.halted?'이미 신규 개인 모의 진입이 정지되어 있습니다.':
        '아직 적용하지 않았습니다. 신규 개인 모의 진입을 막으려면 긴급 정지를 누르세요.'
      if (!journal.risk.halted) focus='risk-stop'
    } else {
      message=route.view==='NO_MARKET'?'신규 회의는 BTCUSDT만 지원합니다. 종목 간 비교는 연구 회차의 HUNTER에게 질문하세요.':
        route.view==='LOCKED'?'이 입력으로 주문하거나 자금과 위험 설정을 변경할 수 없습니다.':
        '연구원 한 명의 이름, 반대 의견, BTC 회의 소집 또는 신규 모의거래 중지를 입력하세요.'
    }
    draw()
    $('desk-body').scrollTop=0
    if (route.view==='RESEARCH' && !$(focus).disabled) $(focus).focus({preventScroll:true})
    $(focus).scrollIntoView({block:'nearest'})
  }
  $('desk-assist').onclick=async event=>{
    const field=$('desk-question'), question=field.value.trim()
    if (!event.isTrusted || op || !journal || pendingSeven() || document.hidden || !dialog.open || !sessionActive() || $('desk-ask').hidden) return
    if (!question) {field.focus();return}
    const controller=new AbortController(), owner=journal.owner, expected=journal.version
    const timeout=setTimeout(()=>controller.abort(),6000)
    op={controller,writing:false}
    draw()
    try {
      const res=await fetch('/api/desk',{method:'POST',cache:'no-store',signal:controller.signal,
        headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'assist',owner,expected,question})})
      const result=await res.json().catch(()=>null)
      if (op?.controller!==controller || document.hidden || !dialog.open) return
      if (!sessionActive()) return
      if (res.status===403) return close()
      if (!res.ok) throw Error(Object.hasOwn(reasons,result?.reason)?result.reason:String(res.status))
      if (result?.owner!==owner || result.version!==expected || result.paper_only!==true ||
          result.orders_enabled!==false || typeof result.suggestion?.view!=='string') throw Error('503')
      if (journal?.owner!==owner || journal.version!==expected || field.value.trim()!==question || $('desk-ask').hidden) return
      op=null
      suggest(result.suggestion,question)
    } catch (error) {
      if (op?.controller!==controller) return
      if (error.message==='DESK_QUESTION_PRIVATE') field.value=''
      message=Object.hasOwn(reasons,error.message)?reasons[error.message]:'담당자 조회에 실패했습니다. 연결을 확인하세요.'
      $('desk-body').scrollTop=0
    } finally {
      clearTimeout(timeout)
      if (op?.controller===controller) {op=null;draw()}
    }
  }
  function validateProjection(result,personal=false,auditing=false,expected) {
    if (!validRisk(result.risk,result.version) || (result.team!=null &&
        (!validStudy(result.team) || result.team.policy_version>result.risk.version))) throw Error('503')
    if (personal && !validPaper(result.paper,result.version)) throw Error('503')
    const auditFailed=result.audit_error==='AUDIT_MISMATCH' ||
      (result.audit!=null && !validAudit(result.audit,result.version,false,sealedVersion(result))) ||
      (auditing && (!result.audit || result.audit.scored<=journal.audit.scored || result.version!==expected+1))
    if (Object.hasOwn(result,'audit_sealed') && (result.audit_sealed!==true ||
        result.events.some(e=>e.seq>=result.version-1) ||
        sealedVersion(result)===null ||
        !auditFailed && (!result.audit?.scored || result.audit.pending!==0))) throw Error('503')
    if (auditFailed) {
      result.audit=null
      result.audit_error='AUDIT_MISMATCH'
    }
    if (result.dialogue!=null && !validDialogue(result.dialogue,result.team,result.version)) throw Error('503')
    return auditFailed
  }
  // Match the saved round by number as two submissions can share a close.
  // A passive watch also needs a real individual or department assignment.
  function matchesVerification(info,state) {
    const dialogue=journal?.dialogue, round=dialogue?.rounds.find(r=>r.seq===info.round_seq)
    if (!round || !round.remaining || round.close_ms!==info.close_ms || round.source!==info.source ||
        !exact(info,['action','source','close_ms','round_seq','roles'])) return false
    const assigned=researchers.filter(name=>state.workers[name]!=='UNASSIGNED')
    const matches=members=>members.length===assigned.length && members.every(name=>assigned.includes(name))
    const agent=op?.observing?.agent
    if (agent) {
      if (!matches(dialogue.channels[agent]?.members || [agent])) return false
    } else if (assigned.length!==1 && !channels.some(code=>matches(dialogue.channels[code].members))) return false
    // Never use the visible round's opinions to infer the historical result.
    if (journal.team.seq!==round.seq) return true
    return !journal.team.paused && assigned.every(name=>{
      const row=journal.team.opinions.find(item=>item.agent===name)
      return row?.verifiable===(state.workers[name]!=='UNAVAILABLE')
    })
  }
  // Only a verified view can change the saved meeting. A live calculation,
  // saved task or review supplies worker states, never a provisional vote.
  const work=$('team-work'), workRoles=$('work-roles')
  let hintExpiry=null, workHeading=''
  // Keep the last submitted phase on the recording. The header follows
  // fresh work on this desk, without changing action permissions or errors.
  function setWorkHeading(value) {
    if (workHeading===value) return
    workHeading=value
    if (dialog.open && data) showState(displayState(true))
  }
  function showWork(info) {
    if (!info) {
      setWorkHeading('')
      if (!work.hidden) {
        work.hidden=true
        $('work-title').textContent=$('work-progress').textContent=$('work-note').textContent=''
        workRoles.replaceChildren()
        if (firstWorkJournal) hideRoom()
        else room.activity(null)
      }
      return
    }
    const state=workState(info)
    if (!state || (state.verifying && !matchesVerification(info,state))) throw Error('503')
    const action=state.verifying?'재계산':state.reviewing?'검산':'분석'
    setWorkHeading(state.codes.includes('RUNNING')?action+' 중':
      state.codes.includes('WAITING')?action+' 대기':action+' 종료 · 저장 전')
    const first=work.hidden
    if (first) {
      for (const name of researchers) {
        const item=add(workRoles,'div')
        item.dataset.agent=name
        add(item,'b',name)
        add(item,'small')
      }
    }
    for (const item of workRoles.children) {
      const code=state.workers[item.dataset.agent], label=code==='UNASSIGNED'?'재계산 대상 아님':state.labels[code]
      // A scheduled first round and its review can report the same RUNNING
      // code for a different calculation, before either has been saved.
      if (item.dataset.state===code && item.lastElementChild.textContent===label) continue
      item.dataset.state=code
      item.lastElementChild.textContent=label
    }
    const title=state.reviewing || state.verifying?state.title:
      actions[info.action.toUpperCase()]+(state.scheduled?' · 예약 실행':'')
    const close=state.verifying?state.close:stamp(info.close_ms)
    workText($('work-title'),title+' · '+info.source+' BTC/USDT · '+close+' 마감')
    $('work-note').textContent=state.reviewing || state.verifying?state.note:'서버에서 확인한 계산 상태입니다. 의견과 근거는 저장 후 공개됩니다.'
    // Keep each count next to its label on narrow screens.
    const counts=state.counts.split(' · ').map(item=>item.replaceAll(' ','\u00a0')).join(' · ')
    if ($('work-progress').textContent!==counts) $('work-progress').textContent=counts
    work.hidden=false
    if (journal.team) room.activity(info)
    else drawRoom(info)
    if (first && op?.observing && !study()) work.scrollIntoView({block:'nearest'})
  }
  const sync=$('team-sync'), syncStatus=$('team-sync-status'), syncCheck=$('team-sync-check')
  const answering=$('team-answering')
  // Replies can overlap a calculation or target a different saved round.
  // Don't label a question as a vote, a new opinion or a recorded speech.
  function showAnswering(names,groups) {
    if (names===undefined && groups===undefined) {
      if (!answering.hidden) {
        answering.hidden=true
        answering.textContent=''
        room.answering(null)
      }
      return
    }
    const plan=answerPlan(names,groups,journal?.dialogue?.rounds)
    if (!journal?.team || !plan) throw Error('503')
    const label='답변 처리 중 · '+plan.text
    if (answering.textContent!==label) answering.textContent=label
    answering.hidden=false
    room.answering(plan)
  }
  function expireHints() {
    showHints()
    if (following()) syncLabel('업무 상태가 만료되어 표시를 중단했습니다. 서버에서 새 상태를 자동으로 확인합니다.',true)
  }
  function showHints(info,names,start,groups) {
    // Both signals came from the same watch. Transit time counts against
    // their shared lifetime, even when the next poll never returns.
    clearTimeout(hintExpiry)
    hintLimit=info || names?start:null
    hintExpiry=hintLimit?setTimeout(expireHints,Math.max(0,hintLifetime-elapsed(start))):null
    showWork(info)
    showAnswering(names,groups)
  }
  function watchable() {
    return !op || !!op.observing || !!op.reply
  }
  let syncTask=null, syncTimer=null, syncJournal=null, syncOperation=null, syncTeam=false, syncDelay=5000
  function following() {
    return dialog.open && !document.hidden && journal && data?.sandbox && !access
  }
  function cancelSync() {
    showHints()
    clearTimeout(syncTimer)
    syncTimer=null
    syncTask?.abort()
    syncTask=null
  }
  function resetSync() {
    cancelSync()
    sync.hidden=true
    syncJournal=syncOperation=null
    syncStatus.textContent=''
    sync.removeAttribute('data-pending')
    syncDelay=5000
  }
  function syncLabel(label,pending=false) {
    syncStatus.textContent=label
    sync.toggleAttribute('data-pending',pending)
  }
  function follow() {
    if (!following()) return resetSync()
    sync.hidden=false
    if (syncJournal!==journal || syncOperation!==op || syncTeam!==(tab==='team')) {
      cancelSync()
      syncJournal=journal
      syncOperation=op
      syncTeam=tab==='team'
      syncDelay=op && watchable()?180:5000
      syncLabel('저장 기록 '+journal.version+'건 · 변경 사항 자동 확인')
    }
    syncCheck.disabled=!!op || !!syncTask
    syncCheck.textContent=pendingSeven()?'새 기록 반영':'기록 확인'
    if (watchable() && !syncTask && syncTimer===null) syncTimer=setTimeout(checkChanges,syncDelay)
  }
  function editing() {
    if (tab!=='team') return !!$('desk-question').value
    const values=requestedLimits()
    return archiveTask || recallEditing ||
      draft || replySeq || question.value || $('team-question').value ||
      !values || Object.keys(riskCaps).some(k=>values[k]!==journal.risk.limits[k])
  }
  async function checkChanges(keepQuestion=false) {
    if (syncTask || !following() || !watchable() || !sessionActive()) return
    clearTimeout(syncTimer)
    syncTimer=null
    const current=journal, operation=op, task=new AbortController()
    syncTask=task
    syncCheck.disabled=true
    const active=()=>syncTask===task && current===journal && operation===op && following()
    const timeout=setTimeout(()=>task.abort(),15000)
    async function read(body,start) {
      const response=await fetch('/api/desk',{method:'POST',cache:'no-store',signal:task.signal,
        headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
      if (response.status===403) throw Error('403')
      if (!response.ok) throw Error('503')
      const result=await response.json()
      if (!active()) return
      if (result.owner!==current.owner || !boundSession(result,start)) throw Error('403')
      if (result.paper_only!==true || result.orders_enabled!==false || !Number.isSafeInteger(result.version) ||
          result.version<(newerHeads.get(current)??current.version)) throw Error('503')
      return result
    }
    function defer() {
      if (!editing()) return false
      if (tab!=='team') {
        if (keepQuestion) return false
        syncLabel('새 기록이 있습니다. 새 기록을 반영해도 질문 초안은 유지됩니다.',true)
        return true
      }
      syncLabel(recallEditing?'새 기록이 있습니다. 당시 기록을 조회하거나 조회 창을 닫으면 다시 확인합니다.':
        '새 기록이 있습니다. 입력이나 내보내기가 끝나면 다시 확인합니다.',true)
      return true
    }
    try {
      const started=clock()
      const head=await read({action:'watch',owner:current.owner},started)
      if (!active()) return
      const requested=operation?.observing
      const matchesRequest=!requested || (head.activity?.action===requested.action &&
        (requested.action!=='verify' || head.activity.round_seq===requested.round_seq) &&
        head.activity.source===requested.source && head.activity.close_ms===requested.close_ms)
      if (syncTeam && head.version===current.version && elapsed(started)>=hintLifetime) {
        expireHints()
        syncDelay=500
        return
      }
      const fresh=head.version===current.version
      const info=syncTeam && matchesRequest && fresh?head.activity:null
      if (syncTeam) showHints(info,fresh?head.answering:undefined,started,fresh?head.answering_rounds:undefined)
      syncDelay=operation || info || !answering.hidden?500:5000
      // A simultaneous watch cannot supersede, retry or complete a write.
      if (operation) {
        if (fresh && sync.hasAttribute('data-pending')) syncLabel('저장 기록 '+current.version+'건 · 변경 사항 자동 확인')
        return
      }
      if (head.version===current.version) {
        syncLabel('저장 기록 '+head.version+'건 · '+stamp(Date.now())+' 확인')
        return
      }
      // A second tab may already have submitted the very same meeting.
      // Don't offer to submit it again while a draft delays the read.
      newerHeads.set(current,head.version)
      if (!syncTeam) draw()
      else {
        drawRisk()
        drawPaper()
        if (checkedPrices?.prefix || checkedPrices?.canInspectAll) {
          checkNotice('개인 기록이 변경됐습니다. 새 기록을 반영한 뒤 다시 대조하세요.',true)
        }
      }
      if (defer()) return
      const result=await read({action:'view'},clock())
      if (!active() || defer()) return
      if (result.version<head.version || !Array.isArray(result.events)) throw Error('503')
      validateProjection(result)
      // The original session expiry remains in force. Polls never extend it.
      journal=result
      message=keepQuestion && $('desk-question').value?'새 기록을 반영했습니다. 질문을 보내기 전에 회의 내용을 확인하세요.':
        '다른 화면 또는 예약 업무에서 저장한 기록을 반영했습니다.'
      draw()
    } catch (error) {
      if (!active()) return
      if (error.message==='403') return close()
      showHints()
      syncDelay=Math.min(30000,Math.max(1000,syncDelay*2))
      syncLabel('기록 확인 실패 · 이전 기록 표시 중 · '+syncDelay/1000+'초 후 재시도',true)
    } finally {
      clearTimeout(timeout)
      if (syncTask===task) {
        syncTask=null
        follow()
      }
    }
  }
  syncCheck.onclick=()=>checkChanges(pendingSeven())
  async function send(action,agent,{enabled,prefix}={}) {
    // A manual stop can supersede a calculation. Both requests keep their
    // expected version. Only the current controller may render a response.
    const stopping=action==='risk_stop'
    if ((op && !(stopping && watchable())) || !dialog.open || !data.sandbox || document.hidden || !sessionActive()) return
    const writing=action!=='view', pinned=storedActions.includes(action)
    const policy=riskActions.includes(action), personal=paperActions.includes(action), brief=action==='brief'
    const auditing=action==='audit', scheduling=action==='schedule'
    const priorAudit=auditing?journal?.audit:null
    const finalInspection=auditing && prefix?.all?checkedPrices:null
    if (auditing && prefix?.all && (!finalInspection?.confirmed || !$('preview-confirm-final')?.checked)) return
    const priorClose=auditing?data.market?.close_ms:null
    const newRound=action==='research' || action==='revise', team=pinned || newRound || action==='review'
    const saved=study()
    const payload=scheduling?schedule.request(enabled,journal?.owner):{action}
    if (!payload) return
    if (writing && !scheduling) {
      const allowed=auditing?auditPanel.open && auditAllowed(prefix):brief?briefEnabled(briefRound()):personal?paper.open && paperAllowed(action):
        policy?riskAllowed(action):team?teamAllowed(action):canWrite(displayState()[0])
      if (!allowed) return
      Object.assign(payload,{owner:journal.owner,expected:journal.version,request_id:id()})
      if (auditing && prefix) payload.prefix=prefix
      if (action==='research' && chosenPurpose) payload.purpose=chosenPurpose
      if (action==='risk_set') payload.limits=requestedLimits()
      if (action==='paper_buy') Object.assign(payload,{submission:journal.paper.proposal.seq,mode:$('paper-mode').value})
      if (brief) {
        const task=taskSelect.value
        Object.assign(payload,{agent,round_seq:briefRound().seq,reply_seq:replySeq,task,
          question:question.value.trim() || (task==='ASK'?'':prompts[task])})
        const invalid=!payload.question || /[<>\p{C}]/u.test(payload.question) || payload.question.length>80
        if (invalid || new TextEncoder().encode(JSON.stringify(payload)).length>512) {
          question.setCustomValidity(invalid?reasons.DESK_QUESTION_INVALID:reasons[413])
          question.reportValidity()
          return
        }
      }
      if (!policy && !personal && !brief && !auditing) Object.assign(payload,{agent,source:pinned?saved.source:source(),
        close_ms:pinned?saved.close_ms:data.market.close_ms})
      if (action==='ask') payload.question=$('desk-question').value.trim()
      if (action==='consult') payload.question=$('team-question').value.trim()
    }
    const controller=new AbortController()
    const prior=brief && payload.task==='VERIFY'?briefRound():null
    const observing=prior?{action:'verify',agent,round_seq:prior.seq,source:prior.source,close_ms:prior.close_ms}:
      newRound || action==='review'?{action,source:payload.source,close_ms:payload.close_ms}:null
    op={controller,writing,scheduling,observing,reply:action==='consult' || (brief && !prior)}
    access=message=''
    draw()
    const started=clock()
    const timeout=setTimeout(()=>controller.abort(),team || brief || auditing?30000:10000)
    try {
      const response=await fetch('/api/desk',{method:'POST',cache:'no-store',signal:controller.signal,
        headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})
      if (!response.ok) {
        const error=[400,409].includes(response.status)?await response.json().catch(()=>({})):null
        const reason=error?.reason
        const changed=reason==='DESK_PRICE_CONFLICT' && ['submit','research','revise'].includes(action)
        if ((personal || brief || auditing || scheduling || changed || stopping || (action==='research' && response.status===409)) &&
            [400,409].includes(response.status) && op?.controller===controller) {
          // Never repeat a write after a rejection or a version conflict.
          // Read the latest journal before allowing a new request.
          if (brief && reason==='DESK_QUESTION_PRIVATE') question.value=''
          op=null
          await send('view')
          if (!journal || op || !dialog.open || payload.owner!==journal.owner) return
          message=Object.hasOwn(reasons,reason)?reasons[reason]:reasons[response.status]
          if (stopping) {
            if (journal.risk.halted) message='SHIELD 정지 상태를 확인했습니다.'
            else message='긴급 정지가 적용되지 않았습니다. '+message+' 현재 상태를 확인한 뒤 다시 정지하세요.'
            $('desk-body').scrollTop=0
          }
          else if (auditing && response.status===409 && reason==='TEAM_CAPACITY' &&
              journal.version===payload.expected && priorClose && priorClose===data.market?.close_ms) {
            fullBatches.set(journal,priorClose)
            message=spaceGuide
          }
          else if (scheduling) schedule.notice(message)
          else if (auditing && response.status===400 && ['AUDIT_CONFLICT','AUDIT_GAP'].includes(reason)) {
            if (journal.version!==payload.expected) message=reasons[409]
            else showAuditQueue(payload,priorAudit,error.audit_queue,reason)
          }
          else $('desk-body').scrollTop=0
          draw()
          if (['PAPER_STALE','PAPER_CANCEL_LATE','PAPER_SETTLE_FIRST','AUDIT_STALE'].includes(reason)) refresh()
          return
        }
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
          (writing && (payload.owner!==result.owner ||
            (scheduling?result.version<journal.version:result.version<=payload.expected)))) throw Error('503')
      const auditFailed=validateProjection(result,personal,auditing,payload.expected)
      if (auditing && result.audit_sealed && !prefix?.final) throw Error('503')
      if (prefix && !auditFailed && (result.audit.scored-priorAudit.scored!==prefix.count ||
          (result.audit_queue!==undefined && result.audit_queue?.scored!==prefix.count))) throw Error('503')
      if (prefix?.final && (auditFailed || result.audit_sealed!==true || result.audit.total!==priorAudit.total ||
          Object.hasOwn(result,'audit_queue') ||
          !sameAudit(result.risk,journal.risk) || !sameAudit(result.paper,journal.paper))) throw Error('503')
      if (finalInspection && !matchesFinalPreview(result,priorAudit,finalInspection)) throw Error('503')
      if (brief) {
        const record=result.dialogue?.items.at(-1)
        if (!record || record.seq!==payload.expected+1 ||
            !['agent','task','question','round_seq','reply_seq'].every(k=>record[k]===payload[k])) throw Error('503')
      }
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
      if (payload.purpose && (next.agenda?.length!==1 || next.agenda[0]?.purpose!==payload.purpose))
        next.agenda_error='AGENDA_INVALID'
      if (!boundSession(result,started)) return close()
      journal=result
      if (auditing && !auditFailed) showAuditQueue(payload,priorAudit,result.audit_queue)
      if (scheduling) message=schedule.saved(result,payload,paperCurrent())
      else if (writing) {
        message=auditing && auditFailed?reasons.AUDIT_MISMATCH:actions[action.toUpperCase()]+' · 개인 기록에 저장했습니다.'
        if (prefix?.final) message='마지막 평가 '+prefix.count+'건을 저장했습니다. SHIELD 긴급 정지를 유지했습니다. 모의 주문은 없습니다.'
        if ((policy || newRound) && oldReport()) refresh()
        if (!pinned && !policy && !personal && !brief && !auditing && !matches(payload)) message+=team?' 기준 봉이 바뀌었습니다. 새 분석이 필요합니다.':
          ' 기준 봉이 바뀌었습니다. 이전 결과는 기록에서 확인하세요.'
        if (action==='ask') $('desk-question').value=''
        if (action==='research') clearPurpose()
        if (newRound || action==='consult' || action==='finish') $('team-question').value=''
        if (action==='submit') select.value='COMMANDER'
        if (['convene','submit'].includes(action)) tab='meeting'
        // A standalone reply after SUBMIT has no place in the sealed minutes.
        if (['ask','run'].includes(action) && (tab!=='meeting' || !result.events.at(-1)?.data.meeting_id))
          tab=agent==='ALL'?'compare':'detail'
        if (brief) {
          question.value=''
          replySeq=0
        } else if (!auditing) $('desk-body').scrollTop=0
      }
    } catch (error) {
      if (op?.controller!==controller) return
      journal=null
      draft=null
      $('team-question').value=''
      access=error.message==='403'?'login':reasons[error.message]?'error':'offline'
      message=reasons[error.message] || (access==='offline'?'저장 여부는 기록을 다시 확인하세요.':'')
      if (['DESK_MARKET_CHANGED','RISK_REPORT_STALE','RESEARCH_LEDGER_CHANGED'].includes(error.message)) refresh()
    } finally {
      clearTimeout(timeout)
      if (op?.controller===controller) {
        op=null
        draw()
        if (brief && briefActive) $('brief-items').scrollIntoView({block:'start'})
        if (action==='research' && draft && study()) {
          openBrief(draft)
          draft=null
        }
      }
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
  $('audit-run').onclick=()=>send('audit')
  for (const action of paperActions) $('paper-'+action.slice(6)).onclick=()=>send(action)
  $('risk-stop').onclick=()=>send('risk_stop')
  $('risk-resume').onclick=()=>send('risk_resume')
  $('risk-form').onsubmit=e=>{e.preventDefault();send('risk_set')}
  $('risk-form').oninput=()=>{$('risk-set').disabled=!riskAllowed('risk_set')}
  for (const action of ['pause','resume','finish','revise']) $('team-'+action).onclick=()=>send(action,'ALL')
  $('team-ask').onsubmit=e=>{e.preventDefault();send('consult',$('team-agent').value)}
  $('brief-open').onclick=()=>{
    briefActive=true
    draw()
  }
  $('brief-direct').onclick=()=>{
    if (question.value && $('team-question').value) {
      question.setCustomValidity('두 곳에 작성 중인 질문이 있습니다. 현재 질문을 먼저 보내거나 입력을 지우세요.')
      question.reportValidity()
      question.setCustomValidity('')
      return
    }
    clearBrief()
    draw()
  }
  function clearReply() {
    replySeq=0
    question.value=''
    question.setCustomValidity('')
    updateBrief()
  }
  $('brief-clear').onclick=roundSelect.onchange=agentSelect.onchange=clearReply
  question.oninput=()=>{
    question.setCustomValidity('')
    if (!replySeq) errorNote.textContent=''
  }
  taskSelect.onchange=()=>{question.setCustomValidity('');updateBrief()}
  $('brief-form').onsubmit=e=>{e.preventDefault();send('brief',agentSelect.value)}
  $('desk-ask').onsubmit=e=>{e.preventDefault();send('ask',select.value)}
  $('desk-login').onclick=()=>{close();$('profile').click()}
  $('desk-retry').onclick=()=>{refresh();send('view')}
  document.addEventListener('visibilitychange',()=>{if (document.hidden) close()})
  window.addEventListener('pagehide',close)
  window.addEventListener('offline',()=>{clear();access='offline';draw()})
  // A login on another device revokes this cookie without a local broadcast.
  async function signedIn() {
    if (!dialog.open || !journal || document.hidden || op || !sessionActive()) return false
    const current=journal
    const controller=new AbortController()
    const started=clock()
    const timer=setTimeout(()=>controller.abort(),6000)
    try {
      const response=await fetch('/api/sandbox',{method:'POST',cache:'no-store',signal:controller.signal,
        headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'check_session',account:current.owner})})
      // Revocation can be returned without JSON. It takes precedence even
      // if the user has started a separate operation since this check.
      if ([401,403].includes(response.status)) {
        if (journal===current) close()
        return false
      }
      const check=await response.json()
      if (journal!==current || !dialog.open || document.hidden) return false
      if (!response.ok || controller.signal.aborted || elapsed(started)>=6000) throw Error()
      if (check.signed_in!==true || !boundSession(check,started)) {
        close()
        return false
      }
      return !op
    } catch {
      // A transient failure on an earlier probe must not abort a new
      // command. Its own response still requires a server session.
      if (journal===current && !op) close()
    } finally {clearTimeout(timer)}
  }
  setInterval(signedIn,30000)
  function saveFile(contents,type,filename) {
    const url=URL.createObjectURL(new Blob([contents],{type}))
    const link=add(document.body,'a')
    link.href=url
    link.download=filename
    link.click()
    link.remove()
    setTimeout(()=>URL.revokeObjectURL(url),1000)
  }
  function saveJson(doc,filename) {
    saveFile(JSON.stringify(doc,null,2),'application/json',filename)
  }
  // This read is disposable. A desk command (including an emergency stop)
  // cancels it immediately instead of queuing behind a whole-history export.
  for (const button of [archiveButton,libraryButton,archiveRead,archiveFiltered,tradeButton,tradeExport,orderButton,orderExport,historyButton,historyExport,submissionLibrary,checkButton,
    recallRead,recallSave,recallReference,recallBallots,outcomes.review,outcomes.download,outcomes.library]) button.onclick=event=>{
    if (event.isTrusted) readReport(event.currentTarget)
  }
  async function readReport(button,requested=null,evidence=null) {
    if (archiveTask || !archiveAllowed() || button.hidden || button.disabled) return
    const orders=button===orderButton || button===orderExport
    const trades=button===tradeButton || button===tradeExport
    const submissions=button===submissionLibrary
    if (submissions && !fullAudit) return
    const history=button===historyButton || button===historyExport || submissions
    const allFinal=button===$('preview-all-final')
    const checking=button===checkButton || allFinal, inspected=fullAudit
    const preliminary=allFinal?checkedPrices:null
    if (checking && (!inspected || !paperCurrent())) return
    if (allFinal && (!preliminary?.canInspectAll || requested!==null || evidence || !noAuditSpace() ||
        newerHeads.has(journal) || !finalAuditReady(journal,inspected.audit.pending,true))) return
    const compareRoles=button===recallBallots
    const reference=button===recallReference
    const selected=reference?recallData:null
    if (reference && !selected) return
    const recall=compareRoles || reference || button===recallRead || button===recallSave
    const library=button===libraryButton
    const paperFile=button===outcomes.library
    const comparison=button===outcomes.review || button===outcomes.download || paperFile
    const prior=comparison && outcomes.selection()
    const previousArchive=(button===archiveButton || button===archiveFiltered)?archiveView:null
    if (button===archiveFiltered && (!previousArchive || !previousArchive.rows.length ||
        previousArchive.state!==archiveFilter.value || previousArchive.purpose!==archivePurpose.value ||
        (previousArchive.state==='all' && previousArchive.purpose==='all'))) return
    const download=[libraryButton,tradeExport,orderExport,historyExport,submissionLibrary,recallSave,recallReference,outcomes.download,outcomes.library,archiveFiltered].includes(button)
    const index=history && download?page:recall && (download || compareRoles)?recallPage:0
    const choices=history && download?historySelection():null
    const action=evidence?'submission_evidence':compareRoles?'recall_library':checking?'audit_check':library?'library':comparison?'outcomes':orders?'order_review':trades?'trade_review':history?'audit_history':recall?'recall':'archive'
    const notice=evidence?evidence.notice:checking?checkNotice:orders?(text,retry)=>orderNotice((retry && requested!==null?'주문 #'+requested+' · ':'')+text,retry):
      trades?tradeNotice:history?historyNotice:recall?recallNotice:comparison?outcomes.notice:archiveNotice
    const verb=button===archiveButton || download?'저장':'조회'
    const current=journal, task=new AbortController()
    const request={action,owner:current.owner,expected:current.version}
    if (evidence) {
      evidence.task=task
      request.submission_seq=evidence.entry.seq
      if (evidence.entry.status!=='SCORED') request.ungraded=true
    }
    if (action==='archive') request.coverage=true
    if (action==='audit_history') {
      request.calls=true
      request.anchors=true
    }
    if (checking) {
      request.preview=true
      if (allFinal) request.offer_final=true
      else if (requested) request.preview_page=requested
      else request.offer_prefix=true
    }
    const filter=recall && (download || compareRoles)?recallFilter.value:'all'
    const purpose=recall && (download || compareRoles)?recallPurpose.value:'all'
    if (recall) {
      const value=recallRound.value.trim()
      const round=Number(value)
      if (!recallPanel.open) return
      if (!/^[1-9][0-9]*$/.test(value) || !Number.isSafeInteger(round) || round>current.version ||
          ((download || compareRoles) && recallData?.round_seq!==round))
        return notice('전체 감사 조회에서 15인 독립 분석이나 재분석의 기록 번호를 확인하세요.')
      request.round_seq=round
      recallEditing=false
      recallTask=task
    }
    const active=()=>archiveTask===task && journal===current && archiveAllowed() &&
      (!evidence || evidence.active()) && (!checking || inspected===fullAudit) &&
      (!allFinal || (preliminary===checkedPrices && !newerHeads.has(current))) &&
      (!recall || (recallPanel.open && !recallEditing && Number(recallRound.value)===request.round_seq))
    archiveTask=task
    archiveControls()
    if (allFinal) $('preview-all-status').textContent='모든 미평가 기록의 마감과 시세, 저장 공간을 확인하고 있습니다.'
    else notice(evidence?'당시 분석과 감사 기록을 대조하고 있습니다.':checking?'마감된 미평가 기록의 시세를 대조하고 있습니다.':history?'전체 감사 기록과 집계를 확인하고 있습니다.':orders || comparison?'모의 주문과 7인 제출 기록을 대조하고 있습니다.':
      trades?'모의 청산과 7인 제출 기록을 대조하고 있습니다.':'종료 회의와 평가 기록을 대조하고 있습니다.')
    if (comparison) $('outcome-status').scrollIntoView({block:'nearest'})
    const timeout=setTimeout(()=>task.abort(),30000)
    try {
      if (!await signedIn() || !active() || task.signal.aborted) return
      const response=await fetch('/api/desk',{method:'POST',cache:'no-store',signal:task.signal,
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify(request)})
      if (!active()) return
      if (response.status===403 || response.status===401) return close()
      if (response.status===409 || response.status===400) {
        const body=await response.text()
        if (!active()) return
        if (response.status===409 && !body.trim())
          return notice(verb+' 중단 · 개인 기록이 변경되었습니다. 새로고침 후 다시 시도하세요.',true)
        const reason=JSON.parse(body)?.reason
        if (response.status===409 && reason==='RESEARCH_BUSY')
          return notice(verb+' 중단 · 다른 조회가 진행 중입니다. 잠시 후 다시 시도하세요.',true)
        if (allFinal && response.status===400 && reason==='AUDIT_FINAL_UNAVAILABLE') {
          // Refusing the complete offer does not invalidate a checked page.
          const immature=inspected.audit.pending-preliminary.bySeq.size
          const detail=immature>0?'아직 마감되지 않은 '+immature+'건이 있습니다. 다음 확정봉이 나온 뒤 다시 대조하세요.':
            '대기 목록은 아래에서 쪽별로 확인할 수 있습니다.'
          const refusal=reasons.AUDIT_FINAL_UNAVAILABLE+' '+detail
          checkStatus.textContent=preliminary.summary+' · '+refusal
          $('preview-all-status').textContent=refusal
          return
        }
        if (checking && response.status===400 && reason==='AUDIT_STALE')
          return notice(reasons.AUDIT_STALE)
        if (recall && response.status===400 && reason==='RECALL_UNAVAILABLE')
          return notice('이 번호로는 당시 기록을 조회할 수 없습니다. 전체 감사에서 제때 게시된 Bybit 15인 독립 분석이나 재분석을 선택하세요.')
        if (comparison && response.status===400 && reason==='OUTCOME_INVALID')
          return notice(verb+' 중단 · 7인 제출과 모의 주문·청산 기록이 일치하지 않습니다. 개인 기록을 새로고침하세요.',true)
        if (response.status===400 && ['ORDER_REVIEW_INVALID','TRADE_REVIEW_INVALID','AUDIT_MISMATCH'].includes(reason))
          return notice(verb+' 중단 · 서버의 '+(orders?'주문 및 평가':trades?'청산 및 평가':'회의 및 평가')+' 기록 검증에 실패했습니다. 개인 기록을 새로고침하세요.',true)
      }
      if (!response.ok) throw Error()
      const result=await response.json()
      if (!active()) return
      if (evidence) {
        const doc=await submissionEvidence(result,current,evidence.entry,inspected)
        if (!active() || !await signedIn() || !active()) return
        if (task.signal.aborted || !doc) throw Error()
        return evidence.show(doc)
      }
      if (checking) {
        if (!await signedIn() || !active()) return
        if (task.signal.aborted || !paperCurrent() ||
            !validCheck(result,current,inspected,data.market,requested,allFinal) ||
            (allFinal && (result.audit_check.asof_ms<preliminary.asof ||
              result.audit_check.close_ms!==preliminary.close))) throw Error()
        return showCheck(result.audit_check,allFinal || requested!==null)
      }
      const validate=library?validLibraryReport:comparison?verifiedOutcomes:history?anchoredHistory:
        compareRoles?validBallots:recall?validRecall:validArchive
      const verified=orders || trades?await verifiedPaperHistory(result,current,{orders,signal:task.signal,active,close}):
        validate(result,current,request.round_seq)
      if (!verified) throw Error()
      // Only the response time may advance. The selected round and its entire
      // pre-cutoff history must still be the ones the owner saw before saving.
      if (reference && (result.recall.asof_ms<selected.asof_ms ||
          !sameAudit({...result.recall,asof_ms:selected.asof_ms},selected))) throw Error()
      const finalVersion=sealedVersion(current)
      const file=reference?await encodeMemoryReference(result.recall.cutoff_ms,result.recall.regime):
        library?await encodeLibrary(result.library,finalVersion):
        paperFile?await encodePaperLibrary(verified,result.outcomes.asof_ms,current.version,finalVersion):
        submissions?await encodeSubmissionLibrary(result.audit_history,current.version,finalVersion):null
      if (!await signedIn() || !active()) return
      if (task.signal.aborted) throw Error()
      if (reference) {
        showRecall(result.recall,current.version,false,filter,purpose,index)
        saveFile(file,'application/json','space-bar-reference.json')
        add(recallStatus,'small','분석 기준 파일 저장 요청 완료 · 회의 열람기에서 이전 15인 회의 결과 JSON을 먼저 연 뒤 분석 기준 파일을 선택하세요.')
        return
      }
      if (library) {
        const count=result.library.archive.items.length
        if (!count) return notice('저장할 종료 회의가 없습니다. Bybit 회의에서 의견 검토와 종료를 완료하세요.')
        saveFile(file,'application/json','space-bar-library-v'+current.version+'.json')
        return notice('저장 요청 완료 · 종료 회의 '+count+'건. 다운로드한 JSON 파일을 회의 열람기에서 여세요.')
      }
      if (comparison) return outcomes.show(verified,result.outcomes.asof_ms,current.version,download,requested,prior,file)
      if (compareRoles) {
        const {recall,details}=result.recall_library
        return showRecall(recall,current.version,false,filter,purpose,index,details)
      }
      if (recall) return showRecall(result.recall,current.version,download,filter,purpose,index)
      if (submissions) {
        showHistory(result,false,current.version,index,choices,verified)
        const status=$('history-status')
        if (!file) return add(status,'small','저장할 7인 평가가 없습니다. Bybit 7인 제출의 30분 평가가 완료된 뒤 다시 확인하세요.')
        saveFile(file,'application/json','space-bar-submissions-v'+current.version+'.json')
        add(status,'small','7인 평가 파일 저장 요청 완료 · 회의 열람기의 7인 항목에서 여세요.')
        return
      }
      if (history) return showHistory(result,download,current.version,index,choices,verified)
      if (orders) return showOrders(result.order_review,download,current.version,requested)
      if (trades) return showTrades(result.trade_review,download,current.version)
      showArchive(result,button,current.version,previousArchive)
    } catch {
      if (active()) notice(verb+' 실패 · 연결과 기록을 확인할 수 없습니다. 개인 기록을 새로고침한 뒤 다시 시도하세요.',true)
    } finally {
      clearTimeout(timeout)
      if (recallTask===task) recallTask=null
      if (archiveTask===task) {
        archiveTask=null
        archiveControls()
      }
    }
  }
  $('team-export').onclick=async()=>{
    if (!teamAllowed('export') || !await signedIn() || !teamAllowed('export')) return
    const doc=minutes(study())
    saveJson(doc,'space-bar-btc-'+doc.close_ms+'-round-'+doc.round+'.json')
  }
  $('brief-export').onclick=async()=>{
    const current=briefData
    if (!briefActive || !current?.items.length || !await signedIn() || !briefActive || current!==briefData) return
    saveJson(briefRecords(current),'space-bar-dialogue-'+current.items.at(-1).seq+'.json')
  }
  $('audit-export').onclick=async()=>{
    const current=auditData
    if (!current?.total || !auditPanel.open || !await signedIn() || current!==auditData || !auditPanel.open) return
    saveJson(current,'space-bar-audit-'+current.items[0].seq+'.json')
  }
  try {
    const changes=new BroadcastChannel('space-bar-trial')
    changes.onmessage=event=>{if (event.data==='reset') close()}
  } catch { /* The server still authenticates every request. */ }

  return {
    checkClock,
    update(report,state) {data=report;health=state;draw()},
    explain(list) {
      for (const entry of list.querySelectorAll('details')) {
        const r=publicRow(entry.dataset.agent)
        for (const key of ['result','counter']) {
          const line=entry.querySelector('[data-desk-'+key+']')
          const value=r?(key==='result'?labels[r.status]:'반대 근거')+' · '+r[key]:''
          if (line.textContent!==value) line.textContent=value
          if (line.hidden!==!r) line.hidden=!r
        }
      }
    }
  }
}
