const canvas = document.querySelector('#chart')
const tip = document.querySelector('#tip')
const candle = document.querySelector('#candle')
const refresh = document.querySelector('#refresh')
const earlier = document.querySelector('#earlier')
const later = document.querySelector('#later')
const jump = document.querySelector('#jump-recovered')
const proposalButton = document.querySelector('#jump-proposal')
const scoredButton = document.querySelector('#jump-scored')
const outcome = document.querySelector('#candle-outcome')
const links = document.querySelector('#candle-links')
const ctx = canvas.getContext('2d')
let pinned = false
const UP = '#00aa8b', DOWN = '#ed5369'
const average = (rows, end, n) => rows.slice(end-n, end).reduce((sum, r) => sum+r.close, 0)/n

// Independently check the values the browser will plot. Never substitute
// client calculations for the server's meeting, studies or decision.
function matchesPoint(bars,end,point) {
  if (point?.open_ms!==bars[end].timestamp_ms || !Number.isFinite(point.rsi14) ||
      point.rsi14<0 || point.rsi14>100 || !Number.isFinite(point.atr14) || point.atr14<0) return false
  let gain=0, loss=0, atr=0
  const start=end-54, seed=start+14
  for (let i=start+1;i<=end;i++) {
    const bar=bars[i], previous=bars[i-1].close, move=bar.close-previous
    const range=Math.max(bar.high,previous)-Math.min(bar.low,previous)
    // First 14 changes seed the Wilder averages, followed by 40 updates.
    const weight=i>seed?13:1, divisor=i>=seed?14:1
    gain=(weight*gain+Math.max(move,0))/divisor
    loss=(weight*loss+Math.max(-move,0))/divisor
    atr=(weight*atr+range)/divisor
  }
  const rsi=loss===0?(gain===0?50:100):100-100/(1+gain/loss)
  return Math.abs(rsi-point.rsi14)<=1e-8 && Math.abs(atr-point.atr14)<=1e-8
}

// Adjacent meetings can share a training cutoff. Check each model's
// unrounded inputs against the received bars, including abstentions.
function matchingInputs(bars,models) {
  const last=bars.at(-1), prior=bars.slice(-21,-1)
  const scale=ratio=>Math.max(-3,Math.min(3,100*(ratio-1)))
  const fast=average(bars,bars.length,20), slow=average(bars,bars.length,50)
  const volume=prior.reduce((total,b)=>total+b.volume,0)/20
  const ratio=volume?Math.min(4,last.volume/volume):0
  const body=scale(last.close/last.open)
  const high=Math.max(...prior.map(b=>b.high)), low=Math.min(...prior.map(b=>b.low))
  const inputs={
    ATLAS:[scale(last.close/bars.at(-6).close),scale(last.close/fast),scale(fast/slow)],
    ORBIT:volume && last.volume?[ratio-1,body,body*ratio]:null,
    ECHO:high===low?null:[Math.max(-2,Math.min(2,2*(last.close-low)/(high-low)-1)),
      Number(last.close>high),Number(last.close<low)]
  }
  return Object.entries(inputs).every(([agent,expected],i)=>{
    const vote=models.votes[i]
    if (vote.agent!==agent) return false
    const given=vote.features
    if (!expected) return given===null && vote.probabilities===null &&
      vote.decision==='WAIT' && vote.reason==='MISSING_FEATURE'
    return Array.isArray(given) && given.length===3 &&
      expected.every((value,j)=>Number.isFinite(given[j]) && Math.abs(value-given[j])<=1e-8)
  })
}

// Recount the published meeting. These checks never issue a replacement signal.
const classes=['LONG','SHORT','WAIT'] // Stable tie order in paper_room_advisors.
const directions=classes.slice(0,2)
const sameList=(a,b)=>Array.isArray(a) && a.length===b.length && b.every((v,i)=>a[i]===v)

function matchingRuleReview(meeting,bars) {
  const {agents,commander:c,metrics:m}=meeting.analysis
  const names=['ATLAS','ORBIT','ECHO','PULSE','QUANT','APEX']
  if (!Array.isArray(agents) || agents.length!==names.length || !c ||
      !agents.every((v,i)=>v?.agent===names[i] && classes.includes(v.decision) &&
        (i<4 || v.decision==='WAIT'))) return false
  const prior=bars.slice(-21,-1), volume=prior.reduce((n,b)=>n+b.volume,0)/20
  const closes=bars.slice(-21).map(b=>b.close)
  const volatility=Math.sqrt(prior.reduce((n,b,i)=>n+(closes[i+1]/b.close-1)**2,0)/20)
  // The displayed ratio and volatility are rounded to 4 and 6 places.
  if ((volume===0 ? m.volume_ratio!==null : !Number.isFinite(m.volume_ratio) ||
       Math.abs(m.volume_ratio-bars.at(-1).volume/volume)>.0000500001) ||
      !Number.isFinite(m.realized_volatility) || Math.abs(m.realized_volatility-volatility)>.0000005001 ||
      typeof c.risk_veto!=='boolean' ||
      (Math.abs(volatility-.02)>1e-12 && c.risk_veto!==(volatility>.02))) return false
  const [longs,shorts]=directions.map(side=>agents.filter(v=>v.decision===side).length)
  const proposal=c.risk_veto?'WAIT':longs>=3 && !shorts?'LONG':shorts>=3 && !longs?'SHORT':'WAIT'
  const review=c.risk_veto?'VOLATILITY_VETO':proposal==='WAIT'?'NO_CONSENSUS':
    proposal==='LONG' && agents[1].decision!=='LONG'?'VOLUME_UNCONFIRMED':'CONSENSUS'
  return c.long_votes===longs && c.short_votes===shorts && c.decision===proposal &&
    meeting.review===review && meeting.verdict===(review==='CONSENSUS'?proposal:'WAIT')
}

function matchingVote({probabilities:p,decision,reason,features,training_samples:n}) {
  if (!Number.isInteger(n) || n<0 || n>2016) return false
  if (p===null) return decision==='WAIT' &&
    reason===(features===null?'MISSING_FEATURE':'INSUFFICIENT_TRAINING')
  return n>=500 && matchingScores(p,decision,reason)
}

function matchingScores(p,decision,reason) {
  if (!p || Object.keys(p).length!==3 ||
      !classes.every(k=>Number.isFinite(p[k]) && p[k]>=0 && p[k]<=1) ||
      Math.abs(p.LONG+p.SHORT+p.WAIT-1)>1e-12) return false
  const [best,second]=[...classes].sort((a,b)=>p[b]-p[a])
  const why=best==='WAIT'?'NEUTRAL_CLASS':p[best]<.5 || p[best]-p[second]<.1?'WEAK_MARGIN':'DIRECTIONAL'
  return reason===why && decision===(why==='DIRECTIONAL'?best:'WAIT')
}

function matchingDiagnostics({votes},check) {
  const limits=check.limits
  if (limits?.used_for_book!==false || limits.used_for_screen!==false) return false
  const excluded=[]
  for (const side of directions) {
    let blocked=0
    for (const {agent,probabilities:p} of votes) {
      const bound=limits.bounds?.[agent]?.[side], row=check.diagnostics?.[agent]?.[side]
      if (bound!==null) {
        if (![bound?.probability_bp,bound?.lead_bp].every(n=>Number.isInteger(n) && n>=0 && n<=10000)) return false
        if (bound.probability_bp<5000 || bound.lead_bp<1000) blocked++
      }
      if (!p) {
        if (row!==undefined) return false
        continue
      }
      const rival=classes.filter(k=>k!==side).sort((a,b)=>p[b]-p[a])[0]
      const lead=p[side]-p[rival]
      const matches=(given,target)=>Number.isFinite(given) && given>=0 && Math.abs(given-100*Math.max(0,target))<=1e-10
      if (row?.rival!==rival || !matches(row.probability_shortfall_pp,.5-p[side]) ||
          !matches(row.margin_shortfall_pp,.1-lead) ||
          (bound && (p[side]*10000>bound.probability_bp || lead*10000>bound.lead_bp))) return false
    }
    if (blocked>=2) excluded.push(side)
  }
  return sameList(limits.excluded_consensus,excluded)
}

function matchesConsensus(votes,proposal,veto,incomplete,decision,reason) {
  const count=side=>votes.filter(v=>v.decision===side).length
  const why=veto?'RISK_VETO':incomplete?'INCOMPLETE_EVIDENCE':
    count('LONG') && count('SHORT')?'DISAGREEMENT':
    proposal!=='WAIT' && count(proposal)>=2?'CONFIRMED':'NO_CONFIRMATION'
  return reason===why && decision===(why==='CONFIRMED'?proposal:'WAIT')
}

function matchingDiscussion({votes,peer_reviews:reviews,decision,reason},meeting) {
  if (!Array.isArray(reviews) || reviews.length!==votes.length) return false
  const positions=side=>votes.filter(v=>v.decision===side).map(v=>v.agent)
  const longs=positions('LONG'), shorts=positions('SHORT')
  for (const [i,v] of votes.entries()) {
    const row=reviews[i], abstain=v.decision==='WAIT'
    const support=abstain?[]:positions(v.decision).filter(name=>name!==v.agent)
    const opposed=abstain?[]:v.decision==='LONG'?shorts:longs
    if (row?.agent!==v.agent || !sameList(row.support,support) || !sameList(row.opposition,opposed)) return false
  }
  return matchesConsensus(votes,meeting.verdict,meeting.analysis.commander.risk_veto,
    votes.some(v=>v.probabilities===null),decision,reason)
}

function meetingIssue(market,asof) {
  const {close_ms:end,meeting,metrics,models,model_check:check}=market
  const rules=meeting?.analysis
  if (rules?.symbol!=='BTCUSDT' || rules.timeframe!=='5m' ||
      Date.parse(rules.last_closed_candle_utc)!==end-300000 ||
      ['sma20','sma50','volume_ratio','realized_volatility'].some(key=>rules.metrics?.[key]!==metrics[key]))
    return '회의의 판단 봉 또는 규칙 지표가 차트와 일치하지 않습니다.'
  if (rules.schema_version!=='26.0' || rules.paper_only!==true || rules.orders_enabled!==false ||
      rules.live_trading_approved!==false || rules.independent_oos_verified!==false || check?.used_for_book!==false)
    return '회의의 모의 분석 전용 설정을 확인할 수 없습니다.'
  if (!matchingRuleReview(meeting,market.bars)) return '규칙 투표 집계와 위험 검토 결과를 확인할 수 없습니다.'
  if (models===null && !check.target &&
      ['NOT_REQUESTED','AWAITING_BAR','EXPIRED','UNMATCHED_HISTORY','UNVERIFIED'].includes(check.status)) return ''
  const target=check?.target, checked=Date.parse(market.checked)
  if (!models || check.status!=='VERIFIED' || models.orders_enabled!==false ||
      target?.start_ms!==end || target.end_ms!==end+1800000 || target.label_band_pct!==.19 ||
      target.checked_utc!==market.checked || !Number.isFinite(checked) || checked<end ||
      checked>=end+300000 || checked>asof)
    return '회의의 모델 분류 구간 또는 검산 시각이 차트와 일치하지 않습니다.'
  const cutoff=check.trained_through_ms
  if (!Number.isSafeInteger(cutoff) || cutoff%300000!==0 || cutoff>=end-300000 ||
      !/^[0-9a-f]{64}$/.test(models.training_sha256) ||
      end-300000-cutoff>86400000 || !Array.isArray(models.votes) || models.votes.length!==3 ||
      models.votes.some(v=>v?.trained_through_ms!==cutoff))
    return '회의의 모델별 학습 기준 시각을 확인할 수 없습니다.'
  if (check.recovery!==undefined) {
    const r=check.recovery, first=end-market.quality*300000
    if (!check.daily || !r || ![r.previous_ms,r.through_ms,r.bars,r.indirect,r.history_overlap,
        market.quality,check.overlap].every(Number.isSafeInteger) ||
        market.quality<200 || market.quality>220 || r.previous_ms<=0 || r.previous_ms%300000!==0 ||
        r.previous_ms>=first || r.through_ms<first || r.through_ms>end-600000 ||
        r.bars<1 || r.bars>10000 || r.through_ms-r.previous_ms!==r.bars*300000 ||
        r.indirect<0 || r.indirect>r.bars || r.history_overlap<1 || r.history_overlap>2304 ||
        check.overlap!==(r.through_ms-first)/300000+1)
      return '일별 학습 자료의 복구 구간을 확인할 수 없습니다.'
    if (r.chart_checked_utc!==undefined) {
      const firstCheck=Date.parse(r.chart_checked_utc)
      if (typeof r.chart_checked_utc!=='string' || !(end<=firstCheck && firstCheck<=checked) ||
          r.through_ms!==end-600000 || (market.observed_utc && Date.parse(market.observed_utc)>firstCheck))
        return '시세 확인과 AI 재검토의 순서를 확인할 수 없습니다.'
    }
  }
  if (!matchingInputs(market.bars,models)) return '회의의 모델 입력값이 확정봉과 일치하지 않습니다.'
  if (!models.votes.every(matchingVote)) return '모델 확률과 투표 사유가 일치하지 않습니다.'
  if (!matchingDiagnostics(models,check)) return '모델별 판단 기준과 확률 근거가 일치하지 않습니다.'
  if (!matchingDiscussion(models,meeting)) return '동료 검토와 AI 회의 결론이 투표 기록과 일치하지 않습니다.'
  return ''
}

export function chartShift(market,prior) {
  return (market.close_ms-prior.close_ms)/300000
}

export function chartIssue(next,previous,lastLive) {
  const {bars,close_ms:end,studies,metrics}=next.market||{}
  const asof=Date.parse(next.asof)
  if (typeof next.asof!=='string' || !Number.isFinite(asof) ||
      !Number.isSafeInteger(end) || end%300000!==0 || end>asof ||
      !['CURRENT','DELAYED','HISTORY'].includes(next.status) ||
      (next.status==='CURRENT' && asof-end>=300000) ||
      (previous && asof<Date.parse(previous.asof))) return '마감 시각과 조회 시각을 확인할 수 없습니다.'
  for (const view of [next.market,next.comparison]) {
    if (view?.observed_utc===undefined) continue
    const observed=Date.parse(view.observed_utc), checked=Date.parse(view.checked)
    if (next.status==='HISTORY' || view.close_ms!==end || typeof view.observed_utc!=='string' ||
        !(end<=observed && observed<=checked && checked<end+300000 && checked<=asof))
      return '모의 원장 시세의 관측 시각을 확인할 수 없습니다.'
  }
  if (!Array.isArray(bars) || bars.length!==200) return '확정봉 200개가 필요합니다.'
  // Check the clock against the last response, but live prices against
  // the last accepted live bars, even across a server's startup CSV.
  const prior=next.status==='HISTORY'?null:previous?.status==='HISTORY'?lastLive:previous?.market
  const shift=prior?chartShift(next.market,prior):200
  if (shift<0) return '이전보다 오래된 차트입니다.'
  for (let i=0;i<bars.length;i++) {
    const bar=bars[i]
    if (!(bar?.timestamp_ms>0) || bar.timestamp_ms!==end-(200-i)*300000)
      return '5분봉 시각이 연속되지 않습니다.'
    const {open,high,low,close,volume}=bar
    if (![open,high,low,close,volume].every(Number.isFinite) || low<=0 || volume<0 ||
        low>Math.min(open,close) || high<Math.max(open,close)) return '가격 또는 거래량이 올바르지 않습니다.'
    if (i+shift<200) {
      const old=prior.bars[i+shift]
      if (open!==old.open || high!==old.high || low!==old.low || close!==old.close || volume!==old.volume)
        return '이미 확인한 확정봉의 값이 변경됐습니다.'
    }
  }
  for (const n of [20,50,200]) {
    const value=metrics?.['sma'+n]
    if (!Number.isFinite(value) || Math.abs(value-average(bars,200,n))>1e-8)
      return '이동평균이 확정봉과 일치하지 않습니다.'
  }
  if (studies?.lookback!==55 || studies.used_for_decisions!==false ||
      !Array.isArray(studies.points) || studies.points.length!==144 ||
      !studies.points.every((p,i)=>matchesPoint(bars,56+i,p)))
    return 'RSI 또는 ATR이 확정봉과 일치하지 않습니다.'
  return meetingIssue(next.market,asof)
}

let rows = [], points = [], metrics, length = 72, selected = null, line = false, displayTime
export const number = (v, digits=2) => v.toLocaleString('en-US', {
  minimumFractionDigits: digits, maximumFractionDigits: digits
})

// A candle is indexed by its open. Ledger receipts use its close.
const interval=300000
const traders=['ATLAS','ORBIT','ECHO']
const noEvidence=['MISSING_FEATURE','INSUFFICIENT_TRAINING']
const choice={LONG:'상승',SHORT:'하락',WAIT:'관망'}
const voteReason={NEUTRAL_CLASS:'중립 우세',WEAK_MARGIN:'확률·격차 부족',DIRECTIONAL:'방향 기준 충족',
  MISSING_FEATURE:'입력 부족',INSUFFICIENT_TRAINING:'학습 부족'}
const ruling={NO_CONSENSUS:'규칙 합의 부족',VOLUME_UNCONFIRMED:'거래량 확인 부족',VOLATILITY_VETO:'변동성 한도 초과'}
const verdict={RISK_VETO:'위험 한도 초과',INCOMPLETE_EVIDENCE:'분석 근거 부족',DISAGREEMENT:'분석가 의견 충돌',
  CONFIRMED:'두 명 이상 동의',NO_CONFIRMATION:'동의한 분석가 2명 미만'}

// Reject the optional history independently of price, studies and the current meeting.
export function validBallots(view,market) {
  const {chart_ballots:list,chart_coverage:coverage,forecasts:f,close_ms:end}=view
  if (!Array.isArray(list) || !coverage || !Number.isInteger(coverage.bars) || coverage.bars>144 ||
      f?.status!=='VERIFIED' || f.used_for_book!==false ||
      f.orders_enabled!==false || list.length>coverage.bars || !Array.isArray(coverage.recovered_close_ms)) return false
  const latest=f.forecast_timing?.latest?.signal_ms+interval
  const start=end-coverage.bars*interval
  if (!Number.isSafeInteger(latest) || latest>end || (latest>start
      ? list.at(-1)?.close_ms!==latest || list.at(-1)?.recorded_utc!==f.latest_record_utc : list.length)) return false
  return list.every((row,i)=>{
    const t=row?.close_ms, issued=Date.parse(row?.recorded_utc)
    if (!Number.isSafeInteger(t) || t%interval!==0 || t<=(i?list[i-1].close_ms:start) || t>end ||
        coverage.recovered_close_ms.includes(t) || typeof row.recorded_utc!=='string' ||
        !(t<=issued && issued<t+interval && issued<=Date.parse(f.checked)) ||
        !classes.includes(row.proposal) || (row.proposal==='WAIT'
          ? !Object.hasOwn(ruling,row.review) : row.review!=='CONSENSUS')) return false
    const votes=traders.map(name=>row.votes?.[name])
    if (Object.keys(row.votes||{}).length!==3 || !votes.every(v=>classes.includes(v?.decision) &&
        (v.probabilities===null ? v.decision==='WAIT' && noEvidence.includes(v.reason)
          : matchingScores(v.probabilities,v.decision,v.reason)))) return false
    if (t===end && view.chart_review==='MATCHED') {
      const panel=market.models
      if (!panel || market.meeting.verdict!==row.proposal || market.meeting.review!==row.review ||
          panel.decision!==row.decision || panel.reason!==row.reason ||
          panel.votes.some(v=>{
            const saved=row.votes[v.agent]
            return v.decision!==saved?.decision || v.reason!==saved.reason ||
              classes.some(k=>v.probabilities?.[k]!==saved.probabilities?.[k])
          })) return false
    }
    return matchesConsensus(votes,row.proposal,row.review==='VOLATILITY_VETO',
      votes.some(v=>noEvidence.includes(v.reason)),row.decision,row.reason)
  })
}

// A recovered close must have arrived with the very next direct close.
// Failures on that direct close are never evidence for the preceding gap.
export function validGaps(view) {
  const {chart_gaps:list,chart_coverage:coverage,close_ms:end,forecasts:f,delayed}=view
  const closes=coverage?.recovered_close_ms
  if (!Array.isArray(list) || !list.length || list.length>144 || !Array.isArray(closes) ||
      list.length!==closes.length || !Number.isSafeInteger(view.failures)) return false
  const linked=Object.hasOwn(list[0]||{},'excluded_signals_ms'), affected=new Set()
  let direct=end, received, attempts=0
  for (let i=list.length-1;i>=0;i--) {
    const g=list[i], t=g?.close_ms
    if (!Number.isSafeInteger(t) || t!==closes[i] || t%interval || t>=end ||
        !Number.isSafeInteger(g.failures) || g.failures<0) return false
    if (closes[i+1]!==t+interval) {
      direct=t+interval
      received=g.received_utc
    }
    const arrival=Date.parse(g.received_utc)
    if (typeof g.received_utc!=='string' || received!==g.received_utc ||
        !(direct<=arrival && arrival<direct+interval && arrival<=Date.parse(view.checked))) return false
    attempts+=g.failures
    if (g.failures) {
      const last=Date.parse(g.last_failure_utc)
      if (typeof g.last_code!=='string' || !/^[A-Z_]{1,48}$/.test(g.last_code) ||
          typeof g.last_failure_utc!=='string' || !(t<=last && last<t+interval)) return false
    } else if (g.last_code!==null || g.last_failure_utc!==null) return false
    if (Object.hasOwn(g,'excluded_signals_ms')!==linked) return false
    if (linked) {
      // Reconstruct the anchored seven-bar grid, including both endpoints.
      const first=delayed?.first_signal_ms+interval
      if (!view.chart_ballots || delayed?.status!=='VERIFIED' || f?.status!=='VERIFIED' ||
          f.stride!==7 || !Number.isSafeInteger(first) || first%interval || first>end) return false
      const expected=[]
      for (let signal=t-8*interval; signal<=t; signal+=interval) {
        if (signal>=first && signal+8*interval<=end && (signal-first)%(7*interval)===0) expected.push(signal)
      }
      if (!sameList(g.excluded_signals_ms,expected)) return false
      for (const signal of expected) affected.add(signal)
    }
  }
  return attempts<=view.failures && (!linked ||
    (Number.isSafeInteger(f.exclusions?.total) && affected.size<=f.exclusions.total))
}

// Match the journal's most recent scored decisions to the verified chart.
// Never infer an outcome from price alone or shift the grid past a gap.
export function chartOutcomes(view,bars) {
  const f=view?.forecasts, recent=f?.window_comparison?.recent
  const first=view?.delayed?.first_signal_ms+interval, end=view?.close_ms
  const coverage=view?.chart_coverage
  if (!coverage || !view.chart_ballots || f?.status!=='VERIFIED' || view.delayed?.status!=='VERIFIED' ||
      !Number.isSafeInteger(first) || first%interval || first>end-8*interval || f.stride!==7 || f.label_band_pct!==.19 ||
      !Number.isSafeInteger(f.matured) || !Array.isArray(recent) || !recent.length ||
      recent.length!==Math.min(12,f.matured)) return []
  const start=end-(coverage.bars-1)*interval
  const votes=new Map(view.chart_ballots.map(row=>[row.close_ms,row]))
  const result=[]
  const latest=end-8*interval
  for (let t=latest-(latest-first)%(7*interval); t>=first && t>=start && result.length<12; t-=7*interval) {
    const ballot=votes.get(t), due=t+8*interval
    if (!ballot || coverage.recovered_close_ms.some(g=>g>=t && g<=due)) continue
    const row=recent[result.length], w=row?.scored
    const observed=Date.parse(row?.observed_utc)
    if (row?.close_ms!==t || row.recorded_utc!==ballot.recorded_utc ||
        typeof row.observed_utc!=='string' || !(due<=observed && observed<due+interval && observed<=Date.parse(f.checked)) ||
        traders.some(n=>row.decisions?.[n]!==ballot.votes[n].decision) ||
        w?.start_ms!==t+interval || w.end_ms!==t+7*interval) return []
    const i=bars.length-1-(end-t)/interval
    if (bars[i+2]?.timestamp_ms!==w.start_ms || bars[i+8]?.timestamp_ms!==w.end_ms ||
        bars[i+2].open!==w.start_open || bars[i+8].open!==w.end_open) return []
    const move=w.end_open/w.start_open-1
    if (w.move_pct!==100*move || w.target!==(move>.0019?'LONG':move<-.0019?'SHORT':'WAIT')) return []
    if (!result.length) {
      const last=f.last
      if (last?.signal_ms!==t-interval || last.recorded_utc!==row.recorded_utc ||
          last.observed_utc!==row.observed_utc || traders.some(n=>last.decisions?.[n]!==row.decisions[n]) ||
          ['start_ms','end_ms','move_pct','target'].some(k=>last[k]!==w[k])) return []
    }
    result.push(row)
  }
  if (recent.slice(result.length).some(row=>!Number.isSafeInteger(row?.close_ms) || row.close_ms>=start)) return []
  return result
}

export function pollReason(code) {
  if (code.endsWith('RATE_LIMITED')) return '요청 제한'
  if (code.includes('TIMEOUT')) return '시간 초과'
  if (code.startsWith('STALE_')) return '최신 봉 확인 실패'
  if (code.endsWith('WINDOW_EXPIRED')) return '수집 시간 초과'
  if (code==='NETWORK_ERROR' || code==='CONNECTION_FAILED') return '통신 오류'
  if (code==='MARKET_SERVER_ERROR' || code==='TEMPORARY_HTTP_FAILURE') return '서버 오류'
  if (code==='REVISED_CLOSED_CANDLE') return '확정봉 변경'
  return code==='UNCLASSIFIED'?'원인 미분류':'수집 오류'
}

export function gapLines(g,format) {
  const lines=[g.failures?'요청 실패 '+number(g.failures,0)+'회 · 마지막 실패 '+format(g.last_failure_utc,true,true).slice(11)+
    ' ('+pollReason(g.last_code)+')':'해당 봉의 요청 실패 기록 없음']
  lines.push('가격 복구 확인 '+format(g.received_utc,true,true)+' · 마감 후 '+
    number((Date.parse(g.received_utc)-g.close_ms)/1000,1)+'초')
  const excluded=g.excluded_signals_ms
  if (excluded) {
    const day=format(g.close_ms).slice(0,10)
    const clocks=excluded.map(t=>{
      const stamp=format(t)
      return stamp.startsWith(day)?stamp.slice(11):stamp.slice(5)
    })
    lines.push(clocks.length?'채점 제외 '+clocks.length+'구간 · 판단 봉 마감 '+clocks.join(' / '):
      '현재까지 이 봉을 포함한 채점 제외 구간 없음')
  }
  return lines
}

export function coverageText(coverage, end, size) {
  const n=Math.min(size,coverage.bars)
  const gaps=coverage.recovered_close_ms.filter(t=>t>end-n*interval).length
  return '직접 관측 '+(n-gaps)+'개 · 복구 '+gaps+'개'+(n<size?' · 대조 전 '+(size-n)+'개':'')
}

let coverageKey, firstCovered=0, recovered=[], gapDetails, proposals=[], ballots, conflict=false
let linkKey, firstReceipt
let outcomes=new Map(), scoredIndices=[]
const interruptions=new Map()
export function updateCoverage(view, end, repaint=true) {
  if (!rows.length || rows.at(-1).timestamp_ms+interval!==end) return
  const coverage=view?.chart_coverage, records=view?.chart_ballots
  const matches=chartOutcomes(view,rows)
  const key=JSON.stringify([coverage,view?.chart_gaps,records,view?.chart_review,matches,end,length])
  if (key===coverageKey) return
  coverageKey=key
  firstCovered=length-Math.min(length,coverage?.bars||0)
  recovered=(coverage?.recovered_close_ms||[]).map(t=>length-1-(end-t)/interval).filter(i=>i>=0)
  gapDetails=new Map((view?.chart_gaps||[]).map(g=>[g.close_ms,g]))
  firstReceipt=end-((coverage?.bars||0)-1)*interval
  linkKey=undefined
  interruptions.clear()
  for (const gap of gapDetails.values()) {
    for (const signal of gap.excluded_signals_ms||[]) {
      if (!interruptions.has(signal)) interruptions.set(signal,[])
      interruptions.get(signal).push(gap.close_ms)
    }
  }
  conflict=view?.chart_review==='DIFFERENT'
  ballots=records && new Map(records.map(r=>[r.close_ms,r]))
  outcomes=new Map(matches.map(r=>[r.close_ms,r]))
  scoredIndices=matches.map(r=>length-1-(end-r.close_ms)/interval).filter(i=>i>=0).reverse()
  scoredButton.hidden=!scoredIndices.length
  scoredButton.textContent='최근 채점 '+scoredIndices.length+'건'
  proposals=[]
  for (const row of records||[]) {
    const i=length-1-(end-row.close_ms)/interval
    if (i>=0 && row.proposal!=='WAIT') proposals.push(i)
  }
  proposalButton.hidden=!proposals.length
  proposalButton.textContent='규칙 제안 '+proposals.length+'건'
  document.querySelector('#chart-coverage').hidden=!coverage
  document.querySelector('#chart-counts').textContent=coverage?coverageText(coverage,end,length):''
  jump.hidden=!recovered.length
  jump.textContent=recovered.length>1?'복구 봉 넘겨보기':'복구 봉 보기'
  if (repaint) draw()
}

export function plot(market, hours, time, view) {
  const {bars, studies} = market
  points = studies.points.slice(-hours*12)
  metrics = market.metrics
  if (rows.at(-1)?.timestamp_ms !== bars.at(-1).timestamp_ms || length !== hours*12) {
    selected = null
    pinned = false
  }
  rows = bars
  length = hours*12
  displayTime = time
  updateCoverage(view,market.close_ms,false)
  draw()
}

function selectedBallot(close, gap) {
  if (selected<firstCovered) return []
  if (gap) return ['사후 복구한 봉에는 AI 투표가 없습니다.']
  if (!ballots) return []
  const row=ballots.get(close)
  if (!row) return [selected===length-1?'AI 기록 대기':'이 봉의 AI 기록 없음']
  const why=row.reason==='NO_CONFIRMATION' && row.proposal==='WAIT'?ruling[row.review]:verdict[row.reason]
  const recorded=displayTime(row.recorded_utc,true,true).slice(11)
  const heading='규칙 '+choice[row.proposal]+' · AI '+choice[row.decision]+' · '+recorded+' 기록'
  const note=selected===length-1 && conflict?'차트와 원장 불일치 · 원장 기준':why
  if (!pinned) return [heading,note,traders.map(n=>n+' '+choice[row.votes[n].decision]).join('  ')]
  return [heading,note,...traders.map(name=>{
    const v=row.votes[name]
    return name+' · '+choice[v.decision]+' · '+voteReason[v.reason]
  })]
}

function relativeClock(close) {
  const day=displayTime(close).slice(0,10)
  return t=>{
    const full=displayTime(t)
    return full.slice(0,10)===day?full.slice(11):full.slice(5)
  }
}

function outcomeDetails(close) {
  const row=outcomes.get(close)
  outcome.hidden=!row
  outcome.replaceChildren()
  if (!row) return
  const w=row.scored, label=w.target==='WAIT'?'중립':choice[w.target]
  const clock=relativeClock(close)
  const title=document.createElement('b'), prices=document.createElement('p')
  title.textContent='30분 가격 변화 · '+label+' '+(w.move_pct>0?'+':'')+number(w.move_pct,4)+'%'
  const from=document.createElement('span'), to=document.createElement('span')
  from.textContent='시가 '+clock(w.start_ms)+' '+number(w.start_open)
  to.textContent='→ '+clock(w.end_ms)+' '+number(w.end_open)+' USDT'
  prices.append(from,' ',to)
  const table=document.createElement('table')
  const head=table.createTHead().insertRow()
  for (const text of ['분석가',label+' 예측 확률','브라이어 점수']) {
    const th=document.createElement('th')
    th.scope='col'
    th.textContent=text
    head.append(th)
  }
  const body=table.createTBody()
  for (const name of traders) {
    const p=ballots.get(close).votes[name].probabilities
    const tr=body.insertRow(), th=document.createElement('th')
    th.scope='row'
    th.textContent=name
    tr.append(th)
    tr.insertCell().textContent=p?number(100*p[w.target],1)+'%':'—'
    const loss=p && classes.reduce((sum,k)=>sum+(p[k]-Number(k===w.target))**2,0)
    tr.insertCell().textContent=p?number(loss,4):'—'
  }
  const note=document.createElement('p')
  note.textContent='결과 확인 '+clock(row.observed_utc)+' · 세 방향의 확률 오차를 각각 제곱해 더한 값입니다. 점수가 낮을수록 이 구간의 예측이 정확합니다.'
  outcome.append(title,prices,table,note)
}

function ballotDetails(review, close) {
  const details=document.querySelector('#candle-ballot')
  details.hidden=!review.length
  const items=[]
  let scored=false
  for (const [i,text] of review.entries()) {
    const line=document.createElement(i===0?'b':'span')
    line.textContent=text
    items.push(line)
    if (i<2) continue
    const p=ballots.get(close).votes[traders[i-2]].probabilities
    if (!p) continue
    scored=true
    const scores=document.createElement('div')
    scores.className='candle-scores'
    const highest=Math.max(...classes.map(k=>p[k]))
    for (const k of ['LONG','WAIT','SHORT']) {
      const cell=document.createElement(p[k]===highest?'strong':'span')
      cell.textContent=(k==='WAIT'?'중립':choice[k])+' '+number(p[k]*100,1)+'%'
      scores.append(cell)
    }
    items.push(scores)
  }
  const gap=gapDetails?.get(close)
  details.classList.toggle('gap',!!gap)
  if (gap) {
    const lines=gapLines(gap,displayTime)
    if (gap.excluded_signals_ms?.length) lines.pop() // Interactive rows replace the static summary.
    for (const text of lines) {
      const line=document.createElement('span')
      line.textContent=text
      items.push(line)
    }
  }
  if (scored) {
    const guide=document.createElement('p')
    guide.textContent='다음 봉 시가부터 30분간의 가격 변화 확률입니다. ±0.19% 이내는 중립입니다. '+
      '상승·하락 투표에는 반올림 전 1위 확률 50% 이상, 2위와의 격차 10%p 이상이 필요합니다. 거래 승률과는 다릅니다.'
    items.push(guide)
  }
  details.replaceChildren(...items)
}

// Receipt times are closes. Only the selected chart index uses the candle open.
function reviewLinks(close) {
  const signals=gapDetails?.get(close)?.excluded_signals_ms
  const gaps=interruptions.get(close)
  const targets=signals?.length?signals:gaps
  const key=targets?.length?displayTime(close):null
  if (key===linkKey) return
  linkKey=key
  links.hidden=!key
  links.replaceChildren()
  if (!key) return
  const clock=relativeClock(close)
  const title=document.createElement('b'), note=document.createElement('p')
  if (signals?.length) {
    title.textContent='채점 제외 '+signals.length+'구간'
    note.textContent='판단 봉부터 40분 뒤까지 모든 봉을 직접 관측해야 합니다.'
  } else {
    title.textContent='채점 제외 · 직접 관측 공백'
    note.textContent='시가 비교 '+clock(close+interval)+' → '+clock(close+7*interval)+
      ' · 확인 마감 '+clock(close+8*interval)
  }
  links.append(title,note)
  for (const t of targets) {
    const outside=t<firstReceipt
    const label=clock(t)+(signals?.length?' 판단 봉 마감':' 복구 봉 마감')
    const hint=outside?'차트 범위 밖':t===close?'이 봉 · 투표 없음':
      signals?.length?'확인 마감 '+clock(t+8*interval):'복구 기록 보기'
    const row=document.createElement(outside || t===close?'div':'button')
    const name=document.createElement('span'), detail=document.createElement('span')
    name.textContent=label
    detail.textContent=hint
    row.append(name,detail)
    if (row.tagName==='BUTTON') {
      row.setAttribute('aria-controls','candle')
      row.onclick=()=>followClose(t)
    }
    links.append(row)
  }
}

function followClose(target) {
  const distance=(rows.at(-1).timestamp_ms+interval-target)/interval
  if (distance>=length) {
    // Use the same range control so price, indicators and chart stay together.
    const range=Array.from(document.querySelectorAll('#ranges button')).find(b=>distance<Number(b.dataset.hours)*12)
    if (!range) return
    range.click()
  }
  const index=length-1-distance
  if (index<firstCovered || index>=length) return
  select(index,true)
  requestAnimationFrame(()=>{
    if (pinned && selected===index) document.querySelector('#candle-time').focus()
  })
}

function draw(bitmapOnly=false) {
  const w = canvas.clientWidth, h = canvas.clientHeight
  if (!rows.length || !w || !h) return
  const ratio = Math.min(devicePixelRatio || 1, 2)
  canvas.width = w*ratio
  canvas.height = h*ratio
  ctx.scale(ratio, ratio)
  ctx.font = '11px Arial, sans-serif'
  const bars = rows.slice(-length), end = bars.at(-1)
  const width = w-64, step = width/bars.length, bottom = h-25
  const x = i => (i+.5)*step
  const height = (bottom-12)*.79
  const lines = [[20,'#586bff'],[50,'#e9a132']].map(([n, color]) => {
    const series = bars.map((_,i) => average(rows, rows.length-length+i+1, n))
    const button = document.querySelector('#ma'+n)
    if (!bitmapOnly) button.querySelector('b').textContent = number(metrics['sma'+n])
    return {color, series:button.ariaPressed === 'true' ? series : []}
  })
  const values = lines.flatMap(l => l.series)
  const low = Math.min(...bars.map(b=>b.low), ...values)
  const high = Math.max(...bars.map(b=>b.high), ...values)
  const pad = Math.max((high-low)*.09, high*.00001)
  const y = value => 8+height*(high+pad-value)/(high-low+2*pad)
  const stroke = (points, color, size=1) => {
    ctx.beginPath()
    points.forEach(([a,b], i) => i ? ctx.lineTo(a,b) : ctx.moveTo(a,b))
    ctx.strokeStyle = color
    ctx.lineWidth = size
    ctx.stroke()
  }
  const label = (value, a, b, align='left', color='#7b879e') => {
    ctx.fillStyle = color
    ctx.textAlign = align
    ctx.fillText(value, a, b)
  }
  for (let i=0; i<=5; i++) {
    const value = high+pad-(high-low+pad*2)*i/5
    stroke([[0,y(value)],[width,y(value)]], '#edf0f5')
    if (Math.abs(y(end.close)-y(value))>16) label(number(value,0), w-3, y(value)+4,'right')
  }
  const ticks = width>520 ? 7 : width>310 ? 5 : 3
  for (let i=0; i<ticks; i++) {
    const index = Math.round(i*(length-1)/(ticks-1))
    label(displayTime(bars[index].timestamp_ms, false),x(index),h-3,
      !i ? 'left' : i === ticks-1 ? 'right' : 'center')
  }
  const maxVolume = Math.max(1, ...bars.map(b=>b.volume))
  const size = Math.max(1,Math.min(18,step*.68))
  bars.forEach((b,i)=>{
    const color = b.close>=b.open ? UP : DOWN
    const mid = x(i)
    if (!line) {
      stroke([[mid,y(b.high)],[mid,y(b.low)]],color)
      ctx.fillStyle = color
      ctx.fillRect(mid-size/2,Math.min(y(b.open),y(b.close)),size,Math.max(1,Math.abs(y(b.close)-y(b.open))))
    }
    ctx.fillStyle = color+'6b'
    ctx.fillRect(mid-size/2,bottom,size,-b.volume/maxVolume*bottom*.15)
  })
  if (line) stroke(bars.map((b,i)=>[x(i),y(b.close)]),'#1a8e84',2)
  for (const l of lines) stroke(l.series.map((v,i)=>[x(i),y(v)]), l.color, 1.5)
  // Keep recovery marks between price and volume in both chart modes.
  ctx.fillStyle='#c6690c'
  for (const i of recovered) {
    const mid=x(i), top=bottom*.82
    ctx.beginPath()
    ctx.moveTo(mid,top-4)
    ctx.lineTo(mid+3.5,top)
    ctx.lineTo(mid,top+4)
    ctx.lineTo(mid-3.5,top)
    ctx.fill()
  }
  const price = y(end.close), color = end.close>=end.open ? UP : DOWN
  ctx.setLineDash([4,4])
  stroke([[0,price],[width,price]],color)
  ctx.fillStyle = color
  ctx.fillRect(width,price-10,64,20)
  label(number(end.close),width+32,price+4,'center','white')
  if (bitmapOnly) {
    if (selected!==null) stroke([[x(selected),0],[x(selected),bottom]],'#526077')
    return
  }
  tip.hidden = selected === null || pinned
  candle.hidden = selected === null || !pinned
  if (candle.hidden && !outcome.hidden) outcomeDetails(null)
  if (candle.hidden && !links.hidden) {
    linkKey=null
    links.hidden=true
    links.replaceChildren()
  }
  if (selected === null) return
  const b = bars[selected]
  stroke([[x(selected),0],[x(selected),bottom]],'#526077')
  const stamp = displayTime(b.timestamp_ms)+' '+document.querySelector('#zone').textContent
  const fields = ['시가   '+number(b.open),'고가   '+number(b.high),'저가   '+number(b.low),
    '종가   '+number(b.close),'거래량   '+number(b.volume)+' BTC']
  const point = points[selected]
  if (point?.open_ms===b.timestamp_ms) {
    fields.push('RSI 14   '+number(point.rsi14),'ATR 14   '+number(point.atr14)+' USDT')
  }
  const gap=recovered.includes(selected)
  const review=selectedBallot(b.timestamp_ms+interval,gap)
  if (firstCovered<length) {
    const source=selected<firstCovered?'대조 전':gap?'사후 복구':'직접 관측'
    fields.push(displayTime(b.timestamp_ms+interval,false)+' 마감 · '+source)
  }
  if (pinned) {
    document.querySelector('#candle-time').textContent=stamp
    document.querySelector('#candle-values').replaceChildren(...fields.map((value,index)=>{
      const span=document.createElement('span')
      span.textContent=value
      if (firstCovered<length && index===fields.length-1) span.className=gap?'bar-source recovered':'bar-source'
      return span
    }))
    outcomeDetails(b.timestamp_ms+interval)
    ballotDetails(review,b.timestamp_ms+interval)
    reviewLinks(b.timestamp_ms+interval)
    earlier.disabled=selected===0
    later.disabled=selected===length-1
  } else {
    tip.style.left = x(selected)>width/2 ? '0' : 'auto'
    tip.style.right = x(selected)>width/2 ? 'auto' : '0'
    tip.textContent = [stamp+' 시가 기준', ...fields,...review].join('\n')
  }
}

function select(i, pin=false) {
  const next = i === null ? null : Math.min(length-1,Math.max(0,i))
  if (next !== selected || pin !== pinned) {
    selected = next
    pinned = pin
    requestAnimationFrame(()=>draw())
  }
}
canvas.onpointermove = canvas.onpointerdown = e => {
  if (!e.isPrimary || (e.type==='pointerdown' && e.button!==0)) return
  const pin=e.type==='pointerdown' || e.pointerType==='touch'
  if (!pinned || pin) select(Math.floor(e.offsetX*length/(canvas.clientWidth-64)),pin)
}
// Touch releases generate pointerleave even when the tap ended on the chart.
canvas.onpointerleave = canvas.onblur = () => { if (!pinned) select(null) }
canvas.onpointercancel = () => select(null)
earlier.onclick = () => select(selected-1,true)
later.onclick = () => select(selected+1,true)
function cycle(indices) {
  if (!indices.length) return
  // Start at the newest match and wrap when the oldest has been reached.
  const i=pinned?indices.indexOf(selected):-1
  select(i>0?indices[i-1]:indices.at(-1),true)
}
jump.onclick=()=>cycle(recovered)
proposalButton.onclick=()=>cycle(proposals)
scoredButton.onclick=()=>cycle(scoredIndices)
document.querySelector('#dismiss').onclick = () => select(null)
// Mobile WebKit can omit click on non-interactive text.
document.addEventListener('pointerup',e=>{
  // A manual refresh follows the same close/range invalidation as an automatic one.
  if (pinned && e.target!==canvas && !refresh.contains(e.target) && !jump.contains(e.target) && !proposalButton.contains(e.target) && !scoredButton.contains(e.target) &&
      !candle.contains(e.target)) select(null)
})
canvas.onkeydown = e => {
  if (e.key==='Escape') select(null)
  if (e.key==='Enter') select(selected ?? length-1,true)
  if (e.key==='ArrowLeft' || e.key==='ArrowRight') {
    e.preventDefault()
    select((selected ?? length-1) + (e.key==='ArrowLeft' ? -1 : 1),pinned)
  }
}
for (const button of document.querySelectorAll('.legend [aria-pressed]')) {
  button.onclick = () => {
    button.ariaPressed = String(button.ariaPressed!=='true')
    draw()
  }
}
document.querySelector('#type').onclick = e => {
  line = !line
  e.currentTarget.ariaLabel = line ? '캔들 차트로 변경' : '선 차트로 변경'
  draw()
}
// Never resize the backing bitmap inside a ResizeObserver delivery. WebKit
// can invalidate that layout pass while a dialog or a safe area is changing.
export function fitChart() {
  if (!rows.length || document.hidden) return
  const w=canvas.clientWidth, h=canvas.clientHeight
  const scale=Math.min(devicePixelRatio || 1,2)
  if (w && h && (canvas.width!==Math.floor(w*scale) || canvas.height!==Math.floor(h*scale))) draw(true)
}

// A viewport event can precede the new CSS grid. Coalesce notifications and
// check again after layout. No continuous animation or DOM label updates.
let fitFrame=0
function scheduleFit() {
  if (fitFrame || document.hidden) return
  fitFrame=requestAnimationFrame(()=>{
    fitChart()
    fitFrame=requestAnimationFrame(()=>{
      fitFrame=0
      fitChart()
    })
  })
}
window.addEventListener('resize',scheduleFit)
window.visualViewport?.addEventListener('resize',scheduleFit)
window.addEventListener('pageshow',scheduleFit)
document.addEventListener('visibilitychange',scheduleFit)
new MutationObserver(scheduleFit).observe(document.documentElement,{attributes:true,attributeFilter:['style']})
