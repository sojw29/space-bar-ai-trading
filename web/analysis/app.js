import {plot, fitChart, number, chartIssue, chartShift, updateCoverage, coverageText, validBallots, validGaps, gapLines, pollReason} from './chart.js'
import {createDesk} from './desk.js'

const $ = id => document.getElementById(id)
const titles = {paper:'모의 원장', home:'트레이딩룸', office:'3D 룸', meeting:'AI 회의록', test:'백테스트', news:'시장 뉴스', report:'분석 보고서'}
const icons = {
  profile:'M15.5 7a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0M4 21v-2q0-5 8-5t8 5v2z',
  download:'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
  phone:'M8 2h8q2 0 2 2v16q0 2-2 2H8q-2 0-2-2V4q0-2 2-2M11 18h2',
  refresh:'M20 4v6h-6M4 20v-6h6M20 10A8.2 8.2 0 0 0 5 7M4 14a8.2 8.2 0 0 0 15 3',
  shield:'M12 2 3 6v6q0 6 9 10 9-4 9-10V6zM8 12l3 3 5-6',
  line:'M2 17 9 9l4 5 8-10M2 21h20',arrow:'m9 5 7 7-7 7',
  news:'M6 5H2v14q0 2 2 2h15q2 0 2-2V3H6v16q0 2-2 2M10 8h7m-7 4h7m-7 4h4',
  test:'M3 21h18M6 17v-6m6 6V3m6 14V8',
  spark:'M10 3q1 8 8 9-7 1-8 9-1-8-8-9 7-1 8-9M19 2v6m-3-3h6',
  ATLAS:'m2 17 7-8 4 5 8-10m-6 0h6v6', ORBIT:'M4 15v3m5-9v9m5-14v14m5-7v7',
  ECHO:'M12 2 2 8l10 5 10-5zM2 12l10 5 10-5M2 16l10 5 10-5',
  PULSE:'M2 12h5l3-9 4 18 3-9h5',QUANT:'m2 7 10-5 10 5v10l-10 5-10-5zM2 7l10 5 10-5m-10 5v10'
}
icons.APEX = icons.shield
const icon = key => '<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="'+icons[key]+'"/></svg>'
document.querySelectorAll('[data-icon]').forEach(el => el.innerHTML = icon(el.dataset.icon))
const role = {ATLAS:'추세',ORBIT:'거래량',ECHO:'돌파',PULSE:'모멘텀',QUANT:'통계 검증',APEX:'리스크'}
const decision = {LONG:'상승',WAIT:'관망',SHORT:'하락'}
const desk=createDesk({time,checkedAt,decision,refresh})
const outcomeLabel = {...decision,WAIT:'중립'}
const reason = {
  NO_CONSENSUS:'한 방향으로 3표 이상 모이고 반대가 없어야 합니다.',
  VOLATILITY_VETO:'변동성이 한도를 넘어 리스크 검토에서 보류했습니다.',
  VOLUME_UNCONFIRMED:'가격 상승 의견을 거래량이 뒷받침하지 못했습니다.',
  CONSENSUS:'방향 합의와 위험 검토를 통과한 모의 판단입니다.',
  RISK_VETO:'위험 한도 초과',INCOMPLETE_EVIDENCE:'일부 모델의 입력 부족',
  DISAGREEMENT:'모델 간 방향 충돌',NO_CONFIRMATION:'규칙과 일치하는 방향 합의 부족',CONFIRMED:'규칙 판단을 두 모델 이상이 지지',
  MISSING_FEATURE:'입력 부족',INSUFFICIENT_TRAINING:'학습 표본 부족',NEUTRAL_CLASS:'중립 클래스 우세',
  WEAK_MARGIN:'판단 기준 미달',DIRECTIONAL:'방향 판단 기준 충족'
}
const signed = v => (v>0?'+':'')+number(v)+'%'
const tone = v => v>0?'up':v<0?'down':''
const stats = pairs => '<div class="stats">'+pairs.map(([k,v])=>'<div><small>'+k+'</small><b>'+v+'</b></div>').join('')+'</div>'
let accountModule, received=0, data, hours=6, zone=9, page='home', stress=0, timer, request, lost=false, checking=false, wallStart=0
let chartFault=''
const faultTitle='차트 검증 실패'
function time(value, full=true, seconds=false) {
  const iso = new Date(+new Date(value)+zone*3600000).toISOString()
  return full ? iso.slice(0,seconds?19:16).replace('T',' ') : iso.slice(11,16)
}

// A rules-only chart can lack a display timestamp. Never infer one from
// the close or polling clock. chartIssue still verifies model and ledger times.
function checkedAt(value, full=false) {
  const instant=typeof value==='string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)$/i.test(value)
  const at=instant?Date.parse(value):NaN
  // A delayed check can follow the next close. CSV checks refer to the
  // archive load, independent of any historical candle.
  if (!Number.isFinite(at) || (data.status!=='HISTORY' && (at<data.market.close_ms || at>Date.parse(data.asof))))
    return '시각 미상 · 새로고침하세요.'
  return full?time(at,true,true)+' '+$('zone').textContent:time(at,false)
}

function priceChart() {
  const {bars,metrics} = data.market, last = bars.at(-1)
  const slice = bars.slice(-hours*12), delta = 100*(last.close/bars.at(-hours*12-1).close-1)
  $('price').textContent=number(last.close)
  $('change').textContent=signed(delta)
  $('change').className=tone(delta)
  $('period').textContent=hours+'시간 전 대비'
  $('source').textContent=(data.status==='HISTORY'?'과거 CSV':'Bybit 무기한')+' · 5분봉'
  $('ma20').title='20개 종가 이동평균'
  $('ma50').title='50개 종가 이동평균'
  $('stats').innerHTML=[
    ['구간 고가',number(Math.max(...slice.map(r=>r.high)))],
    ['구간 저가',number(Math.min(...slice.map(r=>r.low)))],
    ['거래량 (BTC)',number(slice.reduce((s,r)=>s+r.volume,0))],
    ['MA 200',number(metrics.sma200)]
  ].map(([k,v])=>'<div><small>'+k+'</small><b>'+v+'</b></div>').join('')
  plot(data.market,hours,time,visibleObservations().bybit)
  indicatorPanel(data.market)
}

function studyLabel(point) {
  return 'RSI 14 · '+number(point.rsi14)+'　ATR 14 · '+number(point.atr14)+' USDT'
}

function indicatorPanel({studies,close_ms}) {
  const points=studies.points.slice(-hours*12)
  $('study-label').textContent=studyLabel(points.at(-1))
  const line=(name,label,unit,color)=>{
    const values=points.map(p=>p[name])
    const low=Math.min(...values), high=Math.max(...values)
    // RSI spans its natural scale. ATR uses the visible range, in USDT.
    const flat=number(high)===number(low)
    const y=v=>name==='rsi14'?96-v*.92:flat?50:96-92*(v-low)/(high-low)
    const path=values.map((v,i)=>(400*i/(values.length-1)).toFixed(2)+','+y(v).toFixed(2)).join(' ')
    return '<div><b>'+label+'</b><svg viewBox="0 0 400 100" preserveAspectRatio="none" aria-hidden="true">'+
      '<polyline points="'+path+'" stroke="'+color+'" stroke-width="2" vector-effect="non-scaling-stroke" fill="none"/></svg>'+
      '<small>최저 '+number(low)+' · 최고 '+number(high)+unit+'</small></div>'
  }
  $('study-lines').innerHTML=line('rsi14','RSI 14 · 상대 강도','','#385bd5')+
    line('atr14','ATR 14 · 변동폭',' USDT','#007962')
  $('study-window').textContent=time(close_ms)+' '+$('zone').textContent+' 마감 · 최근 '+hours+'시간 · 각 지표는 해당 봉을 포함한 최근 '+studies.lookback+'개 확정봉으로 계산합니다.'
}

const comparisonStatus={
  DISABLED:'단일 출처',PRIMARY_UNAVAILABLE:'기준 시세 대기',PENDING:'OKX 확인 중',
  UNAVAILABLE:'OKX 확인 불가',EXPIRED:'최신 시세 대기'
}
const volumeRatio=n=>n===null?'산출 불가':number(n,4)+'배'
const bp=n=>(n>0?'+':'')+number(n)+' bp'

function visibleComparison(now) {
  const pair=data.comparison
  if (pair.status!=='PAIRED') return pair
  if (checking || lost || !currentBar(now) || pair.close_ms!==data.market.close_ms) return {status:'EXPIRED'}
  return pair
}

function pairVolume(pair,market) {
  if (pair.rules?.indicators.primary.open!=null) return 'ORBIT 기준 1.3배 이상이면 시가와 종가로 방향을 정합니다. 배수는 직전 20개 봉 평균 대비입니다.'
  return '직전 20개 봉 평균 대비 거래량 · Bybit '+volumeRatio(market.metrics.volume_ratio)+
    ' / OKX '+volumeRatio(pair.reference_volume_ratio)+' · ORBIT 기준 1.3배'
}

function pairEvidence(pair) {
  const rules=pair.rules
  if (!rules) return ''
  const {primary:a,reference:b,indicators,minimum_changes:changes}=rules
  const votes=pair.vote_differences
  const veto=a.risk_veto!==b.risk_veto
  if (!votes.length && !veto) return '<p>두 거래소의 방향 표결과 변동성 판정이 모두 같습니다.</p>'
  const review={CONSENSUS:'합의',NO_CONSENSUS:'합의 부족',VOLUME_UNCONFIRMED:'거래량 미확인',VOLATILITY_VETO:'변동성 초과'}
  const row=(label,left,right,changed=false)=>'<tr'+(changed?' class="changed"':'')+'><th scope="row">'+label+
    '</th><td>'+left+'</td><td>'+right+'</td></tr>'
  const tally=v=>v.long_votes+' / '+v.short_votes
  let rows=row('상승 / 하락 표',tally(a),tally(b))+row('판정 근거',review[a.review],review[b.review])
  for (const vote of votes) rows+=row(vote.agent,decision[vote.primary],decision[vote.reference],true)
  if (veto) rows+=row('APEX 거부권',a.risk_veto?'행사':'미행사',b.risk_veto?'행사':'미행사',true)
  if ('open' in indicators.primary) rows+=row('거래량 배수',volumeRatio(a.volume_ratio),volumeRatio(b.volume_ratio))
  const fields={open:'시가',sma20:'MA 20',sma50:'MA 50',high20:'직전 20봉 고가',low20:'직전 20봉 저가',
    momentum_pct:'5봉 수익률',volatility_pct:'20봉 변동성'}
  for (const [key,label] of Object.entries(fields)) {
    if (!(key in indicators.primary)) continue
    const display=values=>key.endsWith('_pct')?number(values[key],4)+'%':number(values[key],4)
    rows+=row(label,display(indicators.primary),display(indicators.reference))
  }
  let detail='<table aria-label="거래소별 규칙 판단 근거"><thead><tr><th scope="col">규칙 판단</th>'+
    '<th scope="col">Bybit · '+decision[a.verdict]+'</th><th scope="col">OKX · '+decision[b.verdict]+'</th></tr></thead>'+
    '<tbody>'+rows+'</tbody></table>'
  if (a.verdict===b.verdict) detail+='<p>일부 판단 근거가 다르지만 최종 결론은 같습니다.</p>'
  else if (votes.length+Number(veto)===1) {
    const name=veto?'APEX 거부권':votes[0].agent+' 한 표'
    const substitute=(venue,side,target)=>{
      const change=veto?(target.risk_veto?'거부권을 적용하면':'거부권을 해제하면'):
        '표를 '+decision[votes[0][side]]+'으로 바꾸면'
      return '<span>'+venue+'에서 '+change+' → '+decision[target.verdict]+'</span>'
    }
    detail+='<div class="recount"><b>가상 재집계 · '+name+'의 영향</b>'+
      substitute('Bybit','reference',b)+substitute('OKX','primary',a)+'실제 판단에는 반영하지 않습니다.</div>'
  } else {
    const groups=sets=>sets.map(group=>group.map(key=>key==='APEX'?'APEX 거부권':key).join(' + ')).join(' 또는 ')
    detail+='<div class="recount"><b>가상 재집계 · 상대 결론을 재현하는 최소 조합</b>'+
      '<span>Bybit → OKX · '+groups(changes.to_reference)+'</span><span>OKX → Bybit · '+groups(changes.to_primary)+'</span>'+
      '표나 거부권을 상대 값으로 바꿔 다시 센 결과입니다. +는 함께 바꾸는 항목입니다. 실제 판단에는 반영하지 않습니다.</div>'
  }
  const notes=[]
  if ('momentum_pct' in indicators.primary) notes.push('PULSE는 5봉 수익률이 ±0.3% 범위를 벗어나면 투표합니다.')
  if (veto) notes.push('APEX는 20봉 변동성이 2%를 넘으면 방향 판단을 보류합니다.')
  notes.push('차이가 있는 표와 거부권만 표시합니다. 가격은 USDT 기준이며 판정에는 반올림 전 값을 씁니다.')
  return '<div class="pair-evidence">'+detail+'<p>'+notes.join(' ')+'</p></div>'
}

function receiptLine(view, separator=' · ') {
  if (!view.observed_utc) return ''
  return separator+'모의 원장 시세 재사용 · 관측 '+time(view.observed_utc,true,true).slice(11)
}

function desktopWindow(history) {
  const file=history?.desktop
  if (!file) return ''
  const selected=file.excluded_bars?
    '최근 '+count(history.bars)+'개 분석 · 앞쪽 '+count(file.excluded_bars)+'개 제외':'전체 분석'
  return '데스크톱 CSV · '+count(file.input_bars)+'개 봉 검증 · '+selected
}

// Keep only comparison data across navigations. Never render from storage.
const checkpointKey='space-bar.bybit.BTCUSDT.5m.v1'
const memoryOnly='탭 저장소를 사용할 수 없어 현재 화면에서만 시세를 대조합니다.'
let storageNotice=''
function readCheckpoint() {
  let raw
  try { raw=sessionStorage.getItem(checkpointKey) }
  catch { storageNotice=memoryOnly; return null }
  if (raw===null) return null
  try {
    if (raw.length>=14000) throw Error()
    const {asof_ms,close_ms,hashes}=JSON.parse(raw)
    if (Number.isSafeInteger(close_ms) && close_ms>60000000 && close_ms%300000===0 &&
        Number.isSafeInteger(asof_ms) && asof_ms>=close_ms && Number.isFinite(+new Date(asof_ms+9*3600000)) &&
        Array.isArray(hashes) && hashes.length===200 &&
        hashes.every(h=>typeof h==='string' && /^[0-9a-f]{64}$/.test(h)))
      return {asof_ms,close_ms,hashes}
  } catch { /* A truncated entry cannot establish a match. */ }
  storageNotice='이전 시세 비교 기록을 읽을 수 없어 새 기준으로 시작합니다.'
  return null
}

async function digestHex(bytes) {
  const hash=await crypto.subtle.digest('SHA-256',bytes)
  return Array.from(new Uint8Array(hash),v=>v.toString(16).padStart(2,'0')).join('')
}

let lastLive, restored=readCheckpoint()
async function chartHashes(next) {
  if (next.status==='HISTORY') return null
  // chartIssue already compared every shared bar with the in-memory
  // chart. Reuse those hashes, never hashes read from session storage.
  const shared=lastLive?lastLive.hashes.slice(chartShift(next.market,lastLive)):[]
  const encoder=new TextEncoder()
  const fresh=await Promise.all(next.market.bars.slice(shared.length).map(
    ({timestamp_ms,open,high,low,close,volume})=>
      digestHex(encoder.encode(JSON.stringify([timestamp_ms,open,high,low,close,volume])))))
  return shared.concat(fresh)
}

function reloadIssue(next,hashes) {
  if (!restored) return ''
  if (Date.parse(next.asof)<restored.asof_ms) return '마감 시각과 조회 시각을 확인할 수 없습니다.'
  if (next.status==='HISTORY') return ''
  const shift=chartShift(next.market,restored)
  if (shift<0) return '이전보다 오래된 차트입니다.'
  if (restored.hashes.slice(shift).some((h,i)=>h!==hashes[i]))
    return '이미 확인한 확정봉의 값이 변경됐습니다.'
  return ''
}

function acceptChart(next,hashes) {
  let evidence=null
  const prior=restored||lastLive
  if (prior) {
    const previous_close_ms=prior.close_ms
    if (next.status==='HISTORY') evidence={status:'CSV_FALLBACK',previous_close_ms}
    else {
      const shift=chartShift(next.market,prior)
      const overlap_bars=Math.max(0,prior.hashes.length-shift)
      if (restored || data.status==='HISTORY' || !overlap_bars) {
        evidence={status:overlap_bars?'MATCHED':'NO_OVERLAP',previous_close_ms,overlap_bars}
      } else if (!shift) evidence=data.chart_continuity
    }
    if (restored) evidence.restored=true
  }
  if (next.status!=='HISTORY') {
    lastLive={close_ms:next.market.close_ms,bars:next.market.bars,hashes}
    restored=null
  }
  const reference=restored||lastLive
  if (reference && storageNotice!==memoryOnly) {
    const checkpoint={asof_ms:Date.parse(next.asof),close_ms:reference.close_ms,hashes:reference.hashes}
    try { sessionStorage.setItem(checkpointKey,JSON.stringify(checkpoint)) }
    catch {
      storageNotice=memoryOnly
      try { sessionStorage.removeItem(checkpointKey) } catch { /* Storage blocked. */ }
    }
  }
  next.chart_continuity=evidence
}

function continuityText(record) {
  if (!record) return ''
  const stamp=time(record.previous_close_ms)+' '+$('zone').textContent
  const source=record.restored?'이 화면을 다시 열기 전 확인한':'이 탭의 이전'
  if (record.status==='CSV_FALLBACK') return source+' Bybit 봉은 '+stamp+' 마감입니다. 현재 차트는 별도 CSV 자료입니다.'
  const before=source+' Bybit 차트('+stamp+' 마감)와 '
  return before+(record.status==='MATCHED'?'공통 봉 '+record.overlap_bars+'개 일치 · 시가·고가·저가·종가·거래량 대조':
    '공통 봉이 없어 두 차트의 연속성을 확인할 수 없습니다.')
}

let qualityKey
const priceFields={timestamp_ms:'시각',open:'시가',high:'고가',low:'저가',close:'종가',volume:'거래량'}
function validPriceCheck(key,view,now) {
  const c=view.chart_check, end=view.close_ms
  if (!c || view.status!=='CURRENT' || !currentBar(now) || data.source!=='BYBIT' ||
      end!==data.market.close_ms || !Number.isSafeInteger(end)) return false
  const chart=key==='bybit'?data.market:visibleComparison(now)
  if (key==='okx' && chart.status!=='PAIRED') return false
  const {bars,direct,backfilled,warmup,differences,first_close_ms:first,fields}=c
  if (c.source!==(chart.observed_utc?'LEDGER':'PUBLIC') ||
      ![bars,direct,backfilled,warmup,differences,view.observations,view.backfilled].every(n=>Number.isInteger(n) && n>=0) ||
      bars!==Math.min(200,54+view.observations+view.backfilled) ||
      warmup!==Math.max(0,bars-view.observations-view.backfilled) ||
      direct<1 || direct>view.observations || backfilled>view.backfilled || direct+backfilled+warmup!==bars) return false
  if (c.status==='MATCHED') return differences===0 && first===undefined && fields===undefined
  return c.status==='DIFFERENT' && differences>0 && differences<=bars &&
    Number.isSafeInteger(first) && first%freshnessMs===0 && first>end-bars*freshnessMs &&
    first<=end-(differences-1)*freshnessMs && Array.isArray(fields) && fields.length>0 &&
    new Set(fields).size===fields.length && fields.every(f=>typeof f==='string' && Object.hasOwn(priceFields,f))
}

function priceEvidence(view) {
  return JSON.stringify([view?.chart_check,view?.chart_reuse_blocker])
}

function showPriceChecks(id,views) {
  const box=$(id), rows=[]
  for (const [key,label] of Object.entries(venueLabel)) {
    const view=views[key], c=view?.chart_check
    if (!c) continue
    const row=document.createElement('div'), title=document.createElement('b')
    const line=text=>{
      const span=document.createElement('span')
      span.textContent=text
      row.append(span)
    }
    row.classList.toggle('different',c.differences>0)
    title.textContent=label+' · 모의 원장과 '+c.bars+'봉 '+(c.differences?'중 '+c.differences+'개 불일치':'일치')
    row.append(title)
    if (c.differences) line('첫 차이 · '+time(c.first_close_ms)+' '+$('zone').textContent+' 마감 · '+c.fields.map(f=>priceFields[f]).join(', '))
    line((c.source==='LEDGER'?'원장 시세 재사용':'별도 조회')+' · 직접 관측 '+c.direct+'개 · 복구 '+c.backfilled+'개'+
         (c.warmup?' · 초기 자료 '+c.warmup+'개':''))
    if (view.chart_reuse_blocker==='MISSING_MARKET_CLOCK') line('거래소 응답 시각이 없어 원장 시세 재사용 불가')
    if (view.chart_reuse_blocker==='SHORT_HISTORY') line('원장 시세 재사용에 최소 200봉 필요')
    rows.push(row)
  }
  box.hidden=!rows.length
  box.replaceChildren(...rows)
}

function quality(views) {
  const pair=visibleComparison()
  const {market,status,history}=data
  const chartTime=checkedAt(market.model_check?.recovery?.chart_checked_utc || market.checked)
  const pairTime=checkedAt(pair.checked)
  const clocks=JSON.stringify([market.checked,pair.checked,chartTime,pairTime])
  const key=[status,history.desktop?.input_bars,history.bars,market.close_ms,clocks,market.observed_utc,pair.status,pair.observed_utc,zone,JSON.stringify(data.chart_incidents),JSON.stringify(data.chart_continuity),...Object.values(views).map(priceEvidence)].join('/')
  if (qualityKey===key) return
  qualityKey=key
  showPriceChecks('price-checks',views)
  const continuity=$('chart-continuity')
  continuity.hidden=!data.chart_continuity
  continuity.textContent=continuityText(data.chart_continuity)
  continuity.classList.toggle('matched',data.chart_continuity?.status==='MATCHED')
  const records=chartIncidents(data.chart_incidents)
  const box=$('chart-incidents')
  box.hidden=!records.length
  box.replaceChildren(...records.map(record=>{
    const row=document.createElement('p'), heading=document.createElement('b')
    if (record.recovered) row.className='recovered'
    heading.textContent=record.title+' · '+$('zone').textContent
    row.append(heading)
    for (const [name,value] of record.rows) {
      const line=document.createElement('span'), cell=document.createElement('span')
      cell.textContent=value
      line.append(name,cell)
      row.append(line)
    }
    return row
  }))
  const label=$('quality-label')
  const paired=pair.status==='PAIRED'
  const conflict=paired && pair.primary_verdict!==pair.reference_verdict
  label.className=conflict || pair.status==='UNAVAILABLE'?'warning':paired?'paired':''
  label.textContent=paired ? 'OKX 대비 '+bp(pair.difference_bps)+(conflict?' · 판단 차이':'') :
    status==='HISTORY'?'과거 CSV':comparisonStatus[pair.status]
  const stamp=' · '+time(market.close_ms)+' '+$('zone').textContent+' 마감'
  $('primary-check').textContent=status==='HISTORY' ?
    (desktopWindow(history)||'CSV · 5분봉 '+number(history.bars,0)+'개 연속성 확인')+stamp :
    'Bybit · 5분봉 '+market.quality+'개 연속성 확인'+stamp+' · 확인 '+chartTime+receiptLine(market,'\n')
  $('comparison').hidden=!paired
  $('comparison-note').textContent=status==='HISTORY'?'CSV만으로는 거래소와 원본 출처를 확인할 수 없습니다.' :
    paired?'OKX는 비교용입니다. 차트와 모의 판단에는 Bybit 시세를 사용합니다.' :
    pair.status==='DISABLED'?'다른 거래소와 비교하지 않은 시세입니다.':'같은 시각의 두 거래소 확정봉이 모두 확인되면 비교 결과가 표시됩니다.'
  if (!paired) {
    $('pair-votes').replaceChildren()
    return
  }
  $('pair-prices').innerHTML=stats([
    ['Bybit 종가',number(market.bars.at(-1).close)],['OKX 종가',number(pair.reference_close)],
    ['현재 차이',bp(pair.difference_bps)],['최대 절대 차이',number(pair.max_absolute_bps)+' bp']])
  $('pair-review').classList.toggle('warning',conflict)
  $('pair-review').textContent='규칙 판단 · Bybit '+decision[pair.primary_verdict]+' / OKX '+decision[pair.reference_verdict]
  $('pair-votes').innerHTML=pairEvidence(pair)
  $('pair-volume').textContent=pairVolume(pair,market)
  $('pair-method').textContent='두 거래소의 최근 '+pair.paired_bars+'개 마감 시각 일치 · OKX 확인 '+pairTime+
    ' · 종가 단위 USDT. 가격 차이는 (Bybit 종가 ÷ OKX 종가 − 1) × 10,000입니다. 1bp는 0.01%입니다.'+receiptLine(pair,'\n')
}

function analyst(vote, detail='') {
  const {agent,decision:d}=vote
  return '<div class="analyst '+agent+'"><i>'+icon(agent)+'</i><b>'+agent+'</b><small>'+role[agent]+'</small>'+
    (detail?'<div>'+detail+'</div>':'')+'<span class="signal '+d+'">'+decision[d]+'</span></div>'
}

function ruleInputs(bars) {
  const prior=bars.slice(-21,-1)
  return {low_20:Math.min(...prior.map(r=>r.low)),high_20:Math.max(...prior.map(r=>r.high)),close_5_ago:bars.at(-6).close}
}

function analysisNotes({bars, meeting, close, rule_inputs:inputs}) {
  const {commander,metrics:m}=meeting.analysis
  if (bars) {
    close=bars.at(-1).close
    inputs=ruleInputs(bars)
  }
  const absent='이전 기록에 가격 근거가 저장되지 않았습니다.'
  return {
    ATLAS:'종가 '+number(close)+' · MA 20 '+number(m.sma20)+' · MA 50 '+number(m.sma50),
    ORBIT:'직전 20개 봉 평균 대비 거래량 '+(m.volume_ratio===null?'산출 불가':number(m.volume_ratio)+'배')+' · 기준 1.3배',
    ECHO:inputs?'직전 20개 봉 범위 '+number(inputs.low_20)+' ~ '+number(inputs.high_20):absent,
    PULSE:inputs?'5개 봉 가격 변화 '+signed((close/inputs.close_5_ago-1)*100)+' · 기준 ±0.30%':absent,
    QUANT:'독립적으로 검증된 통계 모델이 없어 판단을 유보합니다.',
    APEX:'실현 변동성 '+number(m.realized_volatility*100,3)+'% · 한도 2% '+(commander.risk_veto?'초과':'이내')
  }
}

const unavailableModel={
  NOT_REQUESTED:'과거 CSV 구간에는 별도의 모델 검토가 없습니다.',
  AWAITING_BAR:'학습 구간 이후의 확정봉을 기다리고 있습니다.',
  EXPIRED:'학습 기준 시각에서 24시간을 넘겼습니다. 최근 학습 자료가 필요합니다.',
  UNMATCHED_HISTORY:'학습 자료와 최근 Bybit 확정봉의 공통 구간을 검증할 수 없습니다.',
  UNVERIFIED:'모델 3개의 응답을 모두 검증하지 못해 이번 검토를 보류했습니다.'
}
function reviewMessage(market) {
  return unavailableModel[market.model_check?.status] || unavailableModel.UNVERIFIED
}

function excludedDirections(market) {
  const excluded=market.model_check?.limits?.excluded_consensus
  if (!market.models || !excluded?.length) return ''
  return excluded.map(side=>decision[side]).join('·')+' 합의 불가'
}

function modelSummary(market) {
  const {models,meeting}=market
  if (!models) return reviewMessage(market)
  const explanation=models.reason==='NO_CONFIRMATION' && meeting.verdict==='WAIT'
    ? '규칙 방향 제안 없음' : reason[models.reason]
  return [explanation,excludedDirections(market)].filter(Boolean).join(' · ')
}

// Use the verified features from this ballot, never the latest chart or rounded metrics.
const modelLabels=['LONG','WAIT','SHORT']
const probabilityText=scores=>modelLabels.map(key=>outcomeLabel[key]+' '+number(scores[key]*100,1)+'%').join(' · ')
const modelTarget='다음 봉 시가부터 30분간의 가격 변화를 분류합니다. ±0.19% 이내는 중립입니다. 확률은 거래 승률이 아닙니다.'
// The scoring grid samples every seventh bar. Match journal timestamps to
// the actual venue close, independently of the chart and of grid counts.
function forecastReceipt(view) {
  const {forecasts:f,close_ms:close}=view
  if (view.status!=='CURRENT') return {state:'inactive',label:logStatus[view.status]}
  // A retry of an existing bar changes last_poll, not its original receipt.
  const observed=Date.parse(view.news_evidence?.committed?.observed_utc)
  const collected=Number.isSafeInteger(close) && close<=observed && observed<close+freshnessMs
    ?time(observed,true,true).slice(11):'—'
  const invalid={state:'invalid',label:'AI 기록 검증 불가',collected}
  const signal=f?.forecast_timing?.latest?.signal_ms
  if (f?.status!=='VERIFIED' || !Number.isSafeInteger(close) || !Number.isSafeInteger(signal)) return invalid
  if (signal+freshnessMs<close) return {state:'waiting',label:'AI 기록 대기',collected}
  const issued=Date.parse(f.latest_record_utc)
  if (signal!==close-freshnessMs || !(issued>=close && issued<close+freshnessMs && issued<=Date.parse(f.checked))
      || (Number.isFinite(observed) && issued<observed)) return invalid
  const stamp=time(issued,true,true).slice(11)
  if (view.chart_review==='DIFFERENT') return {state:'conflict',label:'차트와 기록 불일치',collected,stamp}
  return {state:'recorded',label:view.chart_review==='MATCHED'?'차트와 기록 일치':'AI 기록 확인',collected,stamp}
}

function journalLine(market,view) {
  if (!view?.forecasts) return ''
  const unavailable='\nBybit 예측 원장 · 대조 불가'
  if (view.close_ms!==market.close_ms) return unavailable
  const receipt=forecastReceipt(view)
  if (receipt.state==='waiting') return '\nBybit 예측 원장 · 이 봉의 기록 대기 중'
  if (!receipt.stamp) return unavailable
  const stamp='\nBybit 예측 기록 '+receipt.stamp+' · '
  if (view.chart_review==='MATCHED') return stamp+'55봉·AI 회의 일치'+(market.observed_utc?' · 시세 자료 공유':'')
  if (view.chart_review==='DIFFERENT') return stamp+'55봉 또는 AI 회의 불일치'
  return unavailable
}

function modelWindow(market,view) {
  const target=market.model_check?.target
  if (!target) return '이전 회의록에는 분류 구간과 서버 검산 시각이 저장되지 않았습니다.'
  const start=time(target.start_ms), end=time(target.end_ms)
  const until=start.slice(0,10)===end.slice(0,10)?end.slice(11):end
  const checked=Date.parse(target.checked_utc)
  const seconds=Math.floor((checked-target.start_ms)/1000)
  const lag=seconds?'시작 '+seconds+'초 후':'시작과 같은 초'
  const r=market.model_check.recovery
  const recovery=r?'\nBybit 원장으로 누적 자료 '+count(r.bars)+'봉 복구 · 직접 관측 외 '+count(r.indirect)+'봉'+
    '\n기존 자료 '+count(r.history_overlap)+'봉 · 차트 '+count(market.model_check.overlap)+'봉 대조':''
  const review=r?.chart_checked_utc?'시세 확인 '+time(r.chart_checked_utc,true,true).slice(11)+' → AI 재검토 ':'서버 검산 '
  return '분류 기준 시가 · '+start+' → '+until+' '+$('zone').textContent+
    '\n'+review+time(checked,true,true).slice(11)+' · '+lag+journalLine(market,view)+recovery
}
const inputGuide='가격 변화율은 ±3%로 제한합니다. 거래량은 직전 20봉 평균의 최대 4배까지 반영하고 시가 대비 변화율에 이 배수를 곱합니다. 가격 위치는 직전 20봉 저점이 −1, 고점이 +1이며 ±2로 제한합니다.'

const featureNames={
  return_5:'5봉 전 대비',close_vs_sma20:'MA 20 대비',sma20_vs_sma50:'MA 50 대비 MA 20',
  volume_ratio_minus_one:'거래량 배수 − 1',body:'시가 대비',body_times_volume_ratio:'거래량 가중값',
  range_position:'가격 위치',above_high:'상단 돌파',below_low:'하단 이탈'
}
function modelInputs({agent,features:f}) {
  if (!Array.isArray(f) || f.length!==3 || !f.every(Number.isFinite)) return []
  const value=n=>(n>0?'+':'')+(n!==0 && Math.abs(n)<.00005?n.toExponential(2):number(n,4))
  const pct=n=>value(n)+'%'
  const names=featureNames
  if (agent==='ATLAS') return [[names.return_5,pct(f[0])],[names.close_vs_sma20,pct(f[1])],[names.sma20_vs_sma50,pct(f[2])]]
  if (agent==='ORBIT') return [[names.volume_ratio_minus_one,value(f[0])],[names.body,pct(f[1])],[names.body_times_volume_ratio,value(f[2])]]
  if (agent==='ECHO') return [[names.range_position,value(f[0])],[names.above_high,f[1]?'예':'아니요'],[names.below_low,f[2]?'예':'아니요']]
  return []
}

const gap=value=>value>0&&value<.005?'0.01%p 미만':number(value,2)+'%p'
const diagnosticGuide='방향 확률 50%와 가장 강한 대안 대비 격차 10%p가 기준입니다. 기본값은 학습된 절편이며, 주요 입력은 두 분류의 점수 차이에 가장 크게 기여한 시장 입력입니다. 상한이 기준 이상이어도 투표 가능성이 보장되지는 않습니다.'

function voteBlocked(bound) {
  return bound && (bound.probability_bp<5000 || bound.lead_bp<1000)
}

function voteDiagnostics(check,vote) {
  const rows=check?.diagnostics?.[vote.agent]
  if (check?.status!=='VERIFIED' || !rows || !vote.probabilities) return []
  const lines=[]
  for (const side of ['LONG','SHORT']) {
    const row=rows[side]
    if (!row) continue
    const bound=check.limits?.bounds?.[vote.agent]?.[side]
    const target=decision[side], rival=outcomeLabel[row.rival]
    const deficits=[]
    if (row.probability_shortfall_pp>0) deficits.push('확률 '+gap(row.probability_shortfall_pp))
    if (row.margin_shortfall_pp>0) deficits.push('격차 '+gap(row.margin_shortfall_pp))
    const title=target+' 표 · '+(deficits.length?deficits.join(' / ')+' 부족':'기준 충족')
    const factors=['비교 대상 '+rival]
    if (row.bias_for) factors.push('기본값 → '+outcomeLabel[row.bias_for])
    if (Object.hasOwn(featureNames,row.feature)) factors.push('주요 입력 '+featureNames[row.feature]+' → '+outcomeLabel[row.feature_for])
    const blocked=voteBlocked(bound)
    const limit=bound?'확률 상한 '+number(bound.probability_bp/100,2)+'% · 격차 상한 '+number(bound.lead_bp/100,2)+'%p':'상한 산출 불가'
    lines.push({title,factors:factors.join(' · '),limit:limit+(blocked?' · 이 학습 상태에서 '+target+' 표 불가':''),blocked})
  }
  return lines
}

function modelAlignment({meeting,models}) {
  const side=meeting.verdict
  const group=(label,direction)=>{
    const names=models.votes.filter(v=>v.decision===direction).map(v=>v.agent)
    return label+' '+(names.join(', ')||'없음')
  }
  const directional=side==='WAIT'
    ? ['규칙 방향 제안 없음',group('상승','LONG'),group('하락','SHORT')]
    : ['규칙 '+decision[side]+' 제안',group('지지',side),group('반대',side==='LONG'?'SHORT':'LONG')]
  return [...directional,group('관망','WAIT')].join(' · ')
}

function peerNote(v,peers) {
  if (v.decision==='WAIT') return '관망 표는 지지·반대로 집계하지 않습니다.'
  if (!peers) return '동료 검토 기록 없음'
  return '동료 지지 '+(peers.support.join(', ')||'없음')+' · 반대 '+(peers.opposition.join(', ')||'없음')
}

// Reports and archived meetings share a compact text-only view of their own snapshot.
function appendModelRecord(parent,market,view) {
  const {models}=market
  function add(tag,text,container=parent) {
    const node=document.createElement(tag)
    node.textContent=text
    container.append(node)
    return node
  }
  if (!models) {
    add('p',reviewMessage(market))
    return
  }
  add('p',modelSummary(market))
  add('p',modelWindow(market,view)).className='model-window'
  add('p',modelAlignment(market)).className='model-alignment'
  let diagnosed=false
  for (const vote of models.votes) {
    const row=add('div','')
    row.className='saved-model'
    add('b',vote.agent+' · '+decision[vote.decision]+' · '+reason[vote.reason],row)
    const inputs=modelInputs(vote)
    add('small',inputs.map(pair=>pair.join(' ')).join(' · ')||'입력값 없음',row).className='model-values'
    if (vote.probabilities) add('small',probabilityText(vote.probabilities),row)
    add('small',peerNote(vote,models.peer_reviews.find(peer=>peer.agent===vote.agent)),row)
    for (const entry of voteDiagnostics(market.model_check,vote)) {
      diagnosed=true
      add('small',[entry.title,entry.factors,entry.limit].join(' · '),row).className='vote-explanation'
    }
  }
  if (diagnosed) add('p',diagnosticGuide)
  add('p',modelTarget)
  add('p',inputGuide)
}

function modelCard(v,peers,check) {
  const rows=voteDiagnostics(check,v)
  const diagnostics=rows.length?'<details class="vote-diagnostics"><summary>방향별 투표 근거</summary>'+
    rows.map(row=>'<div class="vote-explanation"><b>'+row.title+'</b><p>'+row.factors+'</p><p'+
      (row.blocked?' class="vote-blocked"':'')+'>'+row.limit+'</p></div>').join('')+'</details>':''
  const scores=v.probabilities
  const inputs=modelInputs(v)
  const evidence=inputs.length?'<dl class="model-inputs" aria-label="모델 입력값">'+inputs.map(([label,value])=>
    '<div><dt>'+label+'</dt><dd>'+value+'</dd></div>').join('')+'</dl>':'<p>입력값 없음</p>'
  const distribution=scores?'<div class="probability">'+modelLabels.map(side=>
    '<div><small>'+outcomeLabel[side]+'</small><b>'+number(scores[side]*100,1)+'%</b></div>').join('')+
    '</div><div class="track" aria-hidden="true"><div class="up"></div><div></div><div class="down"></div></div>':''
  return '<article>'+analyst(v)+evidence+distribution+'<p>'+reason[v.reason]+'</p><p>'+peerNote(v,peers)+
    '</p>'+diagnostics+'<small>학습 표본 '+number(v.training_samples,0)+'개</small></article>'
}

function modelReview(market) {
  const {models,model_check:check}=market
  if (!models) return '<section><h2>모델 교차 검토 · 미제공</h2><p>'+reviewMessage(market)+'</p></section>'
  const header='<div class="row"><h2>모델 교차 검토 · '+decision[models.decision]+'</h2><small>입력·확률·표결 검산 완료</small></div>'
  const excluded=excludedDirections(market)
  const warning=excluded?'<div class="fit-warning"><b>현재 모델 · '+excluded+
    '</b><p>해당 방향은 어떤 입력에서도 두 모델이 투표 기준을 함께 충족할 수 없습니다. 재학습 후 달라질 수 있습니다.</p></div>':''
  const cards=models.votes.map((v,i)=>modelCard(v,models.peer_reviews[i],check)).join('')
  return '<section id="model-review">'+header+
    '<p>다항 로지스틱 회귀 모델 3개가 독립적으로 판단합니다. '+modelTarget+'</p>'+
    '<p class="model-window"></p>'+
    '<small>검산 시각은 서버가 결과를 확인한 때입니다. 시작 시가에 체결할 수 있었다는 뜻은 아닙니다. 모의 원장에서는 이 구간을 5분 늦춰 채점합니다.</small>'+
    '<p class="model-alignment">'+modelAlignment(market)+'</p>'+
    warning+'<div class="model-cards">'+cards+'</div>'+
    '<details><summary>모델 입력값 계산 방법</summary><p>'+inputGuide+'</p></details>'+
    '<p>'+diagnosticGuide+'</p>'+
    '<p>'+(check.daily?'288봉마다 갱신 · 최근 7일 학습':'고정 학습')+' · 마지막 학습 봉 시작 '+time(check.trained_through_ms)+' '+$('zone').textContent+
    '<br>'+(check.daily?'누적 자료':'학습 자료')+'와 최근 확정봉 '+check.overlap+'개 대조</p></section>'
}

function reviewSteps(market) {
  const {meeting,models}=market
  const {agents,commander}=meeting.analysis
  const tally='상승 '+commander.long_votes+' · 관망 '+(agents.length-commander.long_votes-commander.short_votes)+' · 하락 '+commander.short_votes
  const change=commander.decision!==meeting.verdict
  const label=models?decision[models.decision]:'미제공'
  const summary=modelSummary(market)
  return '<section id="rounds"><div class="row"><h2>판단 과정</h2><small>'+time(market.close_ms)+' '+$('zone').textContent+' 마감</small></div>'+
    '<ol><li><small>01 · 규칙 표결</small><strong>'+tally+'</strong><p>한 방향으로 3표 이상이고 반대 표가 없어야 합니다.</p></li>'+
    '<li><small>02 · 규칙 최종 판단</small><strong>'+(change?decision[commander.decision]+' → ':'')+decision[meeting.verdict]+'</strong><p>'+reason[meeting.review]+'</p></li>'+
    '<li><small>03 · 모델 참고 의견</small><strong>'+label+'</strong><p>'+summary+'</p></li></ol>'+
    '<p>모의매매는 규칙 판단과 별도 위험 한도를 따릅니다. 모델 의견은 매매에 반영하지 않습니다.</p></section>'
}

function ballotClock(current) {
  const {market}=data
  const status=chartFault?faultTitle:checking?'다시 확인 중':lost?'연결 끊김':current?'확정봉':data.status==='HISTORY'?'과거 CSV':'갱신 지연'
  const clock=$('ballot-clock')
  const retry=current && data.pending.includes('review')
  const label=status+' · '+time(market.close_ms)+' '+$('zone').textContent+' 마감'+(retry?' · AI 재검토 중':'')
  if (clock.textContent!==label) clock.textContent=label
  clock.classList.toggle('historical',!current)
  const prompt=current?'규칙 '+decision[market.meeting.verdict]+' · AI '+
    (market.models?decision[market.models.decision]:retry?'재검토 중':'미제공'):'이전 판단 보기'
  const jump=$('jump-ballots').firstElementChild
  if (jump.textContent!==prompt) jump.textContent=prompt
}

$('jump-ballots').onclick=()=>{
  $('ballot-title').focus({preventScroll:true})
  $('ballots').scrollIntoView({block:'start'})
}

function ballotRow(rule,note,models) {
  const {agent,decision:side}=rule
  const model=models?.votes.find(v=>v.agent===agent)
  const hasModel=!!model || ['ATLAS','ORBIT','ECHO'].includes(agent)
  const label=model?decision[model.decision]:hasModel?'미제공':'—'
  const accessible=agent+' '+role[agent]+' · 규칙 '+decision[side]+' · '+(hasModel?'AI '+label:'규칙 전용')
  const details=['<p><b>규칙 · '+decision[side]+'</b><br>'+note+'</p>']
  if (model) {
    const inputs=modelInputs(model).map(pair=>pair.join(' ')).join(' · ')
    const peer=models.peer_reviews.find(p=>p.agent===agent)
    const scores=model.probabilities
    const distribution=scores?probabilityText(scores):''
    details.push('<p><b>AI · '+decision[model.decision]+'</b> · '+reason[model.reason]+'<br>'+
      (inputs||'입력값 없음')+'</p><p>'+peerNote(model,peer)+'</p>'+
      (distribution?'<p class="ballot-probability">'+distribution+'<br>'+modelTarget+'</p>':''))
  }
  return '<details name="home-analyst" data-agent="'+agent+'"><summary class="analyst ballot-columns '+agent+
    '" aria-label="'+accessible+'"><span class="analyst-id"><i>'+icon(agent)+'</i><span><b>'+agent+'</b><small>'+
    role[agent]+'</small></span></span><span class="signal '+side+'">'+decision[side]+'</span>'+
    '<span class="model-side '+(model?model.decision:'absent')+'">'+label+'</span></summary>'+
    '<div class="ballot-detail">'+details.join('')+'<p data-desk-result hidden></p><p data-desk-counter hidden></p>'+
    (!models && hasModel?'<p>별도 AI 모델 · '+reviewMessage(data.market)+'</p>':'')+
    '<button type="button" class="inspect" data-inspect="'+agent+'">상세 분석 · 질문</button></div></details>'
}

let homeSnapshot
function homeBallots() {
  // The optional rule audit may recover without a new market snapshot.
  // Patch only its lines so the expanded ballot and its focus survive.
  const list=$('agents')
  if (homeSnapshot===data.snapshot_id) return desk.explain(list)
  const windowLabel=$('ballot-window')
  windowLabel.hidden=!data.market.models
  updateModelWindow(windowLabel)
  const {meeting,models}=data.market
  const {agents,commander} = meeting.analysis
  const labels = [['상승',commander.long_votes,'up'],['관망',agents.length-commander.short_votes-commander.long_votes,''],['하락',commander.short_votes,'down']]
  $('outcome').innerHTML='<div><small>규칙 최종 판단</small><strong>'+decision[meeting.verdict]+'</strong><p>'+
    reason[meeting.review]+'</p></div><div><small>AI 참고 의견</small><b>'+
    (models?decision[models.decision]:'미제공')+'</b><p>'+modelSummary(data.market)+'</p></div>'
  $('votes').innerHTML='<div class="vote"><span>규칙 표결</span>'+labels.map(([k,n,c])=>'<b class="'+c+'">'+k+' '+n+'</b>').join('')+'</div><div class="track"></div>'
  for (const [key,count,c] of labels) {
    if (!count) continue
    const part = document.createElement('div')
    part.className=c
    part.style.flexGrow=count
    part.title=key+' '+count+'표'
    $('votes').lastChild.append(part)
  }
  const selected=list.querySelector('details[open]')?.dataset.agent
  const focus=list.querySelector('summary:focus')?.parentElement.dataset.agent
  const notes=analysisNotes(data.market)
  list.innerHTML=agents.map(v=>ballotRow(v,notes[v.agent],models)).join('')
  desk.explain(list)
  for (const row of list.children) {
    if (row.dataset.agent===selected) row.open=true
    if (row.dataset.agent===focus) row.firstElementChild.focus({preventScroll:true})
  }
  homeSnapshot=data.snapshot_id
}

// Journal audits can complete between two identical market snapshots.
function updateModelWindow(node) {
  if (!node) return
  const label=data.market.models?modelWindow(data.market,visibleObservations().bybit):''
  if (node.textContent!==label) node.textContent=label
}

function meeting() {
  if (page==='home') return homeBallots()
  const {meeting,models}=data.market
  const {agents}=meeting.analysis
  const notes=analysisNotes(data.market)
  const rule = '<section><h2>규칙별 근거</h2><p>상승 의견은 거래량으로 한 번 더 확인합니다. 변동성 한도가 우선입니다.</p>'+
    agents.map(v=>analyst(v,notes[v.agent])).join('')+'</section>'
  $('meeting').innerHTML='<div class="desk-launch"><button data-inspect="ATLAS" data-tab="compare">7명 분석 비교</button>'+
    '<button data-inspect="COMMANDER" data-tab="meeting">회의 소집 · 진행 기록</button></div>'+
    reviewSteps(data.market)+rule+modelReview(data.market)
  if (models) {
    updateModelWindow(document.querySelector('#model-review .model-window'))
    const tracks=$('model-review').querySelectorAll('article')
    models.votes.forEach((vote,index)=>{
      const parts=tracks[index].querySelectorAll('.track div')
      parts.forEach((part,i)=>part.style.flexGrow=vote.probabilities[modelLabels[i]])
    })
  }
}

function curve(values,trial,label='모의 자산 추이') {
  const min=Math.min(...values), range=Math.max(...values)-min
  const pts=values.map((v,i)=>numberPoint(i*800/(values.length-1))+','+numberPoint(range?97-(v-min)/range*94:50)).join(' ')
  function numberPoint(n){return n.toFixed(1)}
  const color = values.at(-1)===values[0]?'#59708b':values.at(-1)>values[0]?'#00a388':'#e34e68'
  const dip=trial?.drawdown
  let band=''
  if (dip) {
    const x=close=>800*(close-trial.first-300000)/(trial.last-trial.first)
    const start=x(dip.peak_close_ms), end=x(dip.trough_close_ms)
    band='<rect class="dip-band" x="'+start+'" width="'+(end-start)+'" height="100" fill="#fff1db"/>'+
      '<path d="M'+start+' 0v100M'+end+' 0v100" stroke="#ba7116" stroke-dasharray="4 3" vector-effect="non-scaling-stroke"/>'
  }
  return '<svg class="sparkline" viewBox="0 0 800 100" role="img" aria-label="'+label+(dip?' · 최대 낙폭 구간 강조':'')+'" preserveAspectRatio="none">'+band+
    '<polygon points="0,100 '+pts+' 800,100" fill="'+color+'" opacity=".08"/><polyline points="'+pts+'" vector-effect="non-scaling-stroke" fill="none" stroke="'+color+'" stroke-width="1.6"/></svg>'
}
const count=n=>number(n,0)
const loss=v=>v==null?'—':number(v,5)
const directions=['LONG','SHORT']

function fitSummary(study) {
  const total=study.periods.length
  return directions.map(side=>{
    const blocked=study.periods.filter(p=>p.excluded_consensus.includes(side)).length
    return decision[side]+' 합의 불가 '+blocked+' / '+total+'구간'
  }).join(' · ')
}

function fitMap(periods) {
  return periods.map((period,i)=>{
    const sides=directions.map(side=>{
      const rows=Object.values(period.agents).map(agent=>agent.directions[side])
      const blocked=rows.filter(row=>voteBlocked(row.bound)).length
      const unknown=rows.filter(row=>!row.bound).length
      return '<span'+(blocked>=2?' class="excluded"':'')+'>'+decision[side]+' '+blocked+'개'+
        (unknown?' (미산출 '+unknown+')':'')+'</span>'
    }).join('')
    return '<button type="button" aria-controls="fit-cards" aria-pressed="false">'+
      '<b>구간 '+(i+1)+'</b>'+sides+'</button>'
  }).join('')
}

function directionHistory(fits,name,selected) {
  const peak=(v,unit)=>v===null?'—':number(100*v,2)+unit
  return directions.map(side=>{
    const rows=fits.map(fit=>fit.agents[name].directions[side])
    const votes=rows.reduce((sum,row)=>sum+row.votes,0)
    const blocked=rows.filter(row=>voteBlocked(row.bound)).length
    const unknown=rows.filter(row=>!row.bound).length
    const label=selected?(unknown?'상한 미산출':blocked?'투표 불가':'상한으로 배제 못함'):
      '투표 불가 '+blocked+' / '+rows.length+'구간'+(unknown?' · 상한 미산출 '+unknown+'구간':'')
    const title='<div class="row"><b>'+decision[side]+' '+count(votes)+'표</b><small'+(blocked?' class="warning"':'')+'>'+label+'</small></div>'
    if (!selected) return '<div class="fit-direction">'+title+'</div>'
    const {bound,peak_probability:p,peak_lead:lead}=rows[0]
    const metric=(key,value,upper,unit)=>'<div><dt>'+key+'</dt><dd>'+peak(value,unit)+'</dd><dd>'+
      (bound?number(upper/100,2)+unit:'—')+'</dd></div>'
    return '<div class="fit-direction">'+title+'<dl><div><dt>항목</dt><dd>관측 최고</dd><dd>학습 상한</dd></div>'+
      metric('확률',p,bound?.probability_bp,'%')+metric('격차',lead,bound?.lead_bp,'%p')+'</dl></div>'
  }).join('')
}

function classDifference(row) {
  const delta=row.brier-row.frequency_brier
  if (delta===0) return loss(0)
  if (Math.abs(delta)<.000005) return delta>0?'0 초과 0.00001 미만':'−0.00001 초과 0 미만'
  return (delta>0?'+':'')+loss(delta)
}

function classComparison(study) {
  const selected=$('fit-select').selectedIndex
  const scope=study.periods[selected-1]||study
  const name=$('class-agent').querySelector('[aria-pressed=true]').value
  const {scored,class_errors:errors}=scope.agents[name]
  const title=(selected?'구간 '+selected:'전체')+' · '+name+' · '+count(scope.windows)+'개 중 '+count(scored)+'개 채점'
  $('class-coverage').textContent=title+(scored===scope.windows?'':' · 예측이 없는 시점은 비교에서 제외')
  renderClassErrors($('class-comparison'),errors)
  $('ballot-outcomes').innerHTML=ballotOutcomes(name,scope.agents[name].vote_outcomes)
}

const ballotLabels={LONG:'상승 투표',SHORT:'하락 투표',NEUTRAL_CLASS:'관망 · 중립 1위',
  WEAK_LONG:'관망 · 상승 1위',WEAK_SHORT:'관망 · 하락 1위'}
const ballotGuide='행은 모델 판단, 열은 이후 가격 변화입니다. 상승 또는 하락이 확률 1위여도 투표 기준을 하나라도 충족하지 못하면 관망합니다.'

function ballotOutcomes(name,ballots,compact=false) {
  if (!ballots) return '<p>'+name+' · 채점된 예측이 없어 판단별 결과를 표시할 수 없습니다.</p>'
  const {rows,shortfalls:s}=ballots
  const body=Object.entries(ballotLabels).map(([key,label])=>{
    const row=rows[key], total=row.LONG+row.WAIT+row.SHORT
    if (compact && !total) return ''
    return '<tr'+(total?'':' class="empty"')+'><th scope="row">'+label+'</th>'+
      [row.LONG,row.WAIT,row.SHORT,total].map(v=>'<td>'+count(v)+'</td>').join('')+'</tr>'
  }).join('')
  const weak=s.probability_only+s.lead_only+s.both
  return '<table class="ballot-results"><caption>'+name+' · 판단별 실제 결과 (건)</caption>'+
    '<thead><tr>'+['판단','상승','중립','하락','합계'].map(t=>'<th scope="col">'+t+'</th>').join('')+
    '</tr></thead><tbody>'+body+'</tbody></table>'+
    (weak?'<p class="ballot-shortfall"><b>확신 부족 '+count(weak)+'건</b> · 확률만 미달 '+count(s.probability_only)+
      '건 · 격차만 미달 '+count(s.lead_only)+'건 · 모두 미달 '+count(s.both)+'건</p>':'')
}

function meetingReview(scope,title) {
  const {stops,proposals}=scope.meeting_review
  const labels={CONFIRMED:'합의',ZERO_SUPPORT:'지지 0표',ONE_SUPPORT:'지지 1표',
    DISAGREEMENT:'의견 충돌',INCOMPLETE_EVIDENCE:'자료 부족'}
  const n=Object.values(stops).reduce((a,b)=>a+b,0)
  const tables=['LONG','SHORT'].map(side=>{
    const {reviews,excluded}=proposals[side]
    let total=0
    const body=Object.entries(labels).map(([key,label])=>{
      const row=reviews[key],sum=row.LONG+row.WAIT+row.SHORT
      total+=sum
      return sum?'<tr><th scope="row">'+label+'</th>'+
        [row.LONG,row.WAIT,row.SHORT,sum].map(v=>'<td>'+count(v)+'</td>').join('')+'</tr>':''
    }).join('')
    const heading=decision[side]+' 제안 '+count(total)+'건'
    if (!total) return '<div><b>'+heading+'</b><p>검토할 제안이 없습니다.</p></div>'
    return '<div><table class="ballot-results"><caption>'+heading+' · 합의 '+count(reviews.CONFIRMED.LONG+
      reviews.CONFIRMED.WAIT+reviews.CONFIRMED.SHORT)+'건</caption><thead><tr>'+
      ['AI 검토','상승','중립','하락','합계'].map(t=>'<th scope="col">'+t+'</th>').join('')+
      '</tr></thead><tbody>'+body+'</tbody></table><p>제안 중 학습 상한으로 합의 불가 <b>'+
      count(excluded)+'건</b></p></div>'
  }).join('')
  return '<h3>규칙 제안과 AI 합의 · '+title+'</h3><p>'+count(scope.windows)+'건 중 방향 제안 <b>'+
    count(scope.windows-n)+'건</b> · 제안 없음 '+count(n)+'건</p><p>제안 제외 사유 · 규칙 미합의 '+
    count(stops.NO_CONSENSUS)+'건 · 변동성 제한 '+count(stops.VOLATILITY_VETO)+'건 · 거래량 미확인 '+
    count(stops.VOLUME_UNCONFIRMED)+'건</p><div class="proposal-pair">'+tables+'</div>'+
    '<p>자료 부족과 의견 충돌을 먼저 구분하고, 남은 제안은 같은 방향 2표 이상이면 합의합니다. 학습 상한으로 합의가 불가능한 건수는 제안에 포함됩니다.</p>'+
    '<p>열은 판단 후 2번째와 8번째 봉의 시가 변화입니다. ±0.19% 이내는 중립이며 관측 구간이 겹칩니다. 매매 건수나 수익률을 뜻하지 않습니다.</p>'
}

function reportBallots(study) {
  return '<div id="report-ballots"><h3>모델 판단과 이후 가격 변화 · 전체 기간</h3>'+
    '<p>'+ballotGuide+' 판단 기준은 확률 50% 이상과 2위와의 격차 10%p 이상입니다. 채점한 예측 중 기록이 있는 행만 표시합니다.</p>'+
    Object.entries(study.agents).map(([name,agent])=>'<div>'+ballotOutcomes(name,agent.vote_outcomes,true)+'</div>').join('')+
    '<p>판단 후 두 번째 봉과 여덟 번째 봉의 시가를 비교합니다. ±0.19% 이내는 중립입니다. 가격 구간이 서로 겹치며 매매 수익률을 뜻하지 않습니다.</p></div>'
}

function renderClassErrors(body,errors) {
  if (!errors) {
    body.innerHTML='<p>채점할 예측이 없어 분류별 비교를 표시할 수 없습니다.</p>'
    return
  }
  const bar=(label,value,kind)=>'<div class="class-bar '+kind+'"><span>'+label+'</span>'+
    '<svg viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true">'+
    '<rect width="100" height="6" fill="#edf1f7"/><rect width="'+(value*100)+'" height="6" fill="currentColor"/></svg>'+
    '<b>'+number(value*100,2)+'%</b></div>'
  body.innerHTML=modelLabels.map(side=>{
    const row=errors[side]
    return '<div class="class-result"><b>'+outcomeLabel[side]+'</b>'+
      bar('평균 예측',row.mean_probability,'forecast')+bar('실제 비중',row.observed_frequency,'observed')+
      bar('학습 기준',row.mean_reference,'reference')+
      '<dl><div><dt>모델 오차</dt><dd>'+loss(row.brier)+'</dd></div>'+
      '<div><dt>기준 오차</dt><dd>'+loss(row.frequency_brier)+'</dd></div>'+
      '<div><dt>차이</dt><dd>'+classDifference(row)+'</dd></div></dl></div>'
  }).join('')
}

function reportClassErrors(study) {
  const rows=Object.entries(study.agents).map(([name,agent])=>{
    const errors=agent.class_errors
    const summary=errors?modelLabels.map(side=>outcomeLabel[side]+' '+classDifference(errors[side])).join(' · '):'채점 자료 없음'
    return '<p>'+name+' · '+count(agent.scored)+'개 채점 · '+summary+'</p>'
  })
  return '<div id="report-class-errors"><b>전체 기간 분류별 오차 차이 · 모델 − 학습 기준</b>'+
    rows.join('')+'<p>양수는 모델 오차가 더 큽니다. 각 모델이 예측한 시점만 집계했습니다.</p></div>'
}

function forecastCards(study) {
  classComparison(study)
  const selected=study.periods[$('fit-select').selectedIndex-1]
  const fits=selected?[selected]:study.periods
  const {windows,outcomes,agents,first_close_ms,last_close_ms}=selected||study
  $('fit-review').innerHTML=meetingReview(selected||study,selected?'구간 '+$('fit-select').selectedIndex:'전체')
  $('evaluation-period').textContent=time(first_close_ms)+' ~ '+time(last_close_ms)+' '+$('zone').textContent+' 마감'
  $('fit-outcomes').textContent='실제 가격 변화 · 상승 '+count(outcomes.LONG)+'개 · 중립 '+count(outcomes.WAIT)+'개 · 하락 '+count(outcomes.SHORT)+'개'
  $('fit-map').querySelectorAll('button').forEach((button,i)=>{
    button.setAttribute('aria-pressed',String(study.periods[i]===selected))
  })
  $('fit-guide').textContent=selected?
    '관측 최고는 채점한 봉에서 측정한 최댓값입니다. 격차는 해당 방향 확률에서 가장 강한 대안의 확률을 뺀 값이며, 두 최댓값은 서로 다른 봉에서 나올 수 있습니다. 대시는 자료가 없음을 뜻합니다.':
    '구간을 선택하면 각 방향의 관측 최고 확률과 격차를 당시 학습 상한과 비교할 수 있습니다. 같은 구간을 다시 누르면 전체로 돌아갑니다.'
  const excluded=selected?.excluded_consensus.map(side=>decision[side]).join('·')
  const warning=selected?(excluded?excluded+' 합의 불가':''):
    fits.some(fit=>fit.excluded_consensus.length)?fitSummary(study):''
  $('fit-warning').hidden=!warning
  $('fit-warning').textContent=warning?warning+' · 해당 방향의 투표 기준을 충족할 수 있는 모델이 2개 미만입니다.':''
  $('fit-cards').innerHTML=Object.entries(agents).map(([name,a])=>{
    const complete=a.scored===windows
    const delta=complete?a.brier-a.frequency_brier:null
    const label=!complete?'표본 부족':Math.abs(delta)<.000005?'기준과 유사':delta>0?'기준보다 오차 큼':'기준보다 오차 작음'
    const mark=complete && delta>=.000005?'warning':''
    const tally=reason=>count(fits.reduce((n,f)=>n+(f.agents[name].reasons[reason]||0),0))
    const missing=complete?'':'<p class="missing-score">채점 제외 · 입력 부족 '+tally('MISSING_FEATURE')+'개 · 학습 부족 '+tally('INSUFFICIENT_TRAINING')+'개</p>'
    const detail=selected?'':'<p>기준보다 오차가 작은 시작점 '+(a.positive_grids===null?'비교 불가':a.positive_grids+' / '+study.offsets.length+'개')+'</p>'
    return '<article><div class="row"><b>'+name+'</b><small class="'+mark+'">'+label+'</small></div>'+
      '<div class="loss-pair"><div><small>모델 오차</small><strong>'+loss(a.brier)+'</strong></div>'+
      '<div><small>기준 오차</small><strong>'+loss(a.frequency_brier)+'</strong></div></div>'+
      '<p>채점 '+count(a.scored)+'개 · 방향 판단 '+count(a.directional)+'개</p>'+
      '<div class="abstentions"><b>관망 '+count(a.scored-a.directional)+'개</b>'+
      '<p>중립 우세 '+tally('NEUTRAL_CLASS')+'개 · 확신 부족 '+tally('WEAK_MARGIN')+'개</p></div>'+
      missing+directionHistory(fits,name,selected)+detail+'</article>'
  }).join('')
}
function forecastEvaluation(study) {
  const box=$('evaluation')
  box.hidden=!study
  if (!study) return
  if (box.dataset.input===study.input_sha256) {
    forecastCards(study)
    return
  }
  const {windows,pending,daily_fits,agents,offsets,periods}=study
  const names=Object.keys(agents)
  const options=periods.map((p,i)=>'<option>구간 '+(i+1)+' · '+count(p.windows)+'개</option>').join('')
  const pairs=offsets.map(g=>'<tr><td>+'+g.offset+'봉<span class="mobile-count">'+count(g.windows)+'개</span></td><td>'+count(g.windows)+'</td>'+
    names.map(name=>{
      const a=g.agents[name]
      return '<td>'+loss(a.brier)+'<span class="loss-divider"> / </span><span class="baseline">'+loss(a.frequency_brier)+'</span>'+(a.scored===g.windows?'':' <small>'+count(a.scored)+'개 채점</small>')+'</td>'
    }).join('')+'</tr>').join('')
  $('evaluation-body').innerHTML='<p>CSV 전체 · 일일 학습 '+daily_fits+'회 · 결과 확인 '+count(windows)+'개 · 마지막 '+pending+'개 제외</p>'+
    '<div class="row fit-filter"><label for="fit-select">학습 구간별 평가</label>'+
    '<select id="fit-select"><option>전체 · '+count(windows)+'개</option>'+options+'</select></div>'+
    '<p id="fit-map-label">구간별 투표 불가 모델 수 · 전체 3개 모델</p>'+
    '<div id="fit-map" role="group" aria-labelledby="fit-map-label">'+fitMap(periods)+'</div>'+
    '<div aria-live="polite"><p id="fit-guide"></p><p id="fit-outcomes"></p><p id="fit-warning" hidden></p>'+
    '<div id="fit-review" class="proposal-review"></div><div id="fit-cards" class="score-cards"></div></div>'+
    '<p>학습 상한이 확률 50% 또는 격차 10%p 기준 중 하나라도 밑돌면 해당 방향으로 투표할 수 없습니다. 상한이 기준 이상이어도 투표 가능성이 보장되지는 않습니다.</p>'+
    '<p>중립 확률이 가장 높으면 관망합니다. 상승 또는 하락이 우세해도 확률이 50% 미만이거나 2위와의 차이가 10%p 미만이면 확신 부족으로 관망합니다.</p>'+
    '<p>브라이어 점수는 상승·하락·중립의 예측 확률과 실제 결과의 차이를 제곱해 더한 뒤 평균한 값입니다. 낮을수록 오차가 작습니다. 각 모델의 학습 기간에 관측한 세 범주의 빈도를 비교 기준으로 사용합니다.</p>'+
    '<div id="class-review"><div class="row"><h3>분류별 예측 오차</h3>'+
    '<div class="switch" id="class-agent" role="group" aria-label="분류별 비교 모델">'+
    names.map((name,i)=>'<button type="button" value="'+name+'" aria-pressed="'+(i===0)+'">'+name+'</button>').join('')+
    '</div></div><div aria-live="polite"><p id="class-coverage"></p><div id="class-comparison"></div></div>'+
    '<p>막대는 같은 시점의 평균 예측 확률, 실제 발생 비중, 학습 당시 기준 빈도입니다. 오차는 각 시점에서 계산한 뒤 평균합니다. 차이는 모델 오차에서 기준 오차를 뺀 값이며, 양수일수록 기준보다 오차가 큽니다.</p>'+
    '<div id="ballot-outcomes" aria-live="polite"></div><p>'+ballotGuide+'</p></div>'+
    '<details><summary>전체 기간 · 7개 시작점의 오차와 평가 방법</summary>'+
    '<p>모델 오차 다음에 기준 오차를 표시합니다. 첫 판단 시점을 0~6봉씩 옮겨 7봉 간격으로 비교합니다. 전체 기간 점수는 채점한 개수에 따라 가중 평균했습니다.</p>'+
    '<div class="scroll" tabindex="0" aria-label="시작점별 브라이어 점수"><table><thead><tr><th>시작점</th><th>대상</th>'+
    names.map(n=>'<th>'+n+'</th>').join('')+'</tr></thead><tbody>'+pairs+'</tbody></table></div>'+
    '<p>첫 2,016개 봉으로 학습한 뒤 288봉마다 직전 7일 자료로 갱신합니다. 판단 봉 이후 두 번째 봉과 여덟 번째 봉의 시가를 비교해 ±0.19% 이내를 중립으로 분류합니다. 채점하지 못한 예측은 평균과 관망 수에서 제외합니다.</p></details>'+
    '<p>인접한 평가 시점의 가격 구간은 겹칩니다. 과거 자료를 재생한 결과이며 실시간 예측 실적이나 수익성을 보장하지 않습니다.</p>'
  const buttons=$('class-agent').querySelectorAll('button')
  buttons.forEach(button=>{
    button.onclick=()=>{
      buttons.forEach(b=>b.setAttribute('aria-pressed',String(b===button)))
      classComparison(study)
    }
  })
  $('fit-select').onchange=()=>forecastCards(study)
  $('fit-map').querySelectorAll('button').forEach((button,i)=>{
    button.onclick=()=>{
      const select=$('fit-select')
      select.selectedIndex=select.selectedIndex===i+1?0:i+1
      forecastCards(study)
    }
  })
  forecastCards(study)
  box.dataset.input=study.input_sha256
}

function drawdownPeriod(d) {
  if (!d) return '평가 자산 하락 없음'
  const recovered=d.recovery_close_ms!=null
  const minutes=d.observed_bars*5
  const duration=(minutes>=60?Math.floor(minutes/60)+'시간 ':'')+(minutes%60?minutes%60+'분':'')
  return (recovered?'회복 '+time(d.recovery_close_ms):'종료까지 미회복')+' · 고점부터 '+duration.trim()
}

function drawdownReview(trial) {
  const d=trial.drawdown
  $('review-dip').hidden=$('dip-filter').hidden=!d
  if (!d) {
    $('dip-only').checked=false
    $('drawdown').innerHTML='<h3>최대 낙폭</h3><p>'+drawdownPeriod(d)+'</p>'
    return
  }
  const price=v=>number(v,4)
  const mark=(title,ms,value)=>'<div><small>'+title+' · '+time(ms)+'</small><b>'+price(value)+' USDT</b></div>'
  $('drawdown').innerHTML='<div class="row"><h3>최대 낙폭 구간 · '+number(trial.summary.max_drawdown_pct,4)+'%</h3>'+
    '<small>주황색 영역 · 5분봉 마감 · '+$('zone').textContent+'</small></div>'+
    '<div class="dip-marks">'+mark('고점',d.peak_close_ms,d.peak_equity)+mark('저점',d.trough_close_ms,d.trough_equity)+'</div>'+
    '<p>하락 '+count(d.decline_bars)+'개 봉 · '+drawdownPeriod(d)+'</p>'+
    stats([['자산 변화',price(d.change)],['실현 손익 변화',price(d.realized_change)],['미실현 손익 변화',price(d.unrealized_change)],['반영 비용',price(d.costs.total)]])+
    '<p>고점부터 저점까지 · USDT · 체결 '+count(d.fills)+'건 · 거절 '+count(d.rejections)+'건<br>'+
    '수수료 '+price(d.costs.fees)+' · 슬리피지 '+price(d.costs.slippage)+' · 스프레드 '+price(d.costs.spread)+'<br>'+
    '비용은 손익에 이미 반영됐습니다. 구간 전부터 보유한 포지션의 평가 변화도 포함합니다.</p>'
}

function trialFills(trial) {
  const d=trial.drawdown, filter=$('dip-only').checked && d
  const events=filter?trial.executions.filter(e=>e.timestamp_ms>=d.peak_close_ms && e.timestamp_ms<d.trough_close_ms):trial.executions
  $('fill-count').textContent=(stress?'비용 2배':'기본 비용')+' · '+(filter?'고점 마감부터 저점 마감 직전까지':'전체 기간')+
    ' · 시도 '+count(events.length)+'건 · '+$('zone').textContent+' · USDT'
  $('fills').innerHTML='<table><thead><tr>'+['가정 시각','유형','결과','판단 근거','체결가','수량 (BTC)','수수료','실현 손익'].map(t=>'<th>'+t+'</th>').join('')+'</tr></thead><tbody>'+
    events.slice().reverse().map(e=>'<tr><td>'+time(e.timestamp_ms)+'</td><td>'+(e.intent.side==='BUY'?'모의 매수':'모의 매도')+'</td>'+
    '<td>'+executionStatus[e.status]+'</td><td>'+paperReason[e.intent.reason]+'</td>'+
    (e.fill?'<td>'+number(e.fill.fill_price)+'</td><td>'+number(e.fill.quantity,6)+'</td><td>'+number(e.fill.fee,4)+'</td><td>'+number(e.realized_pnl,4)+'</td>':'<td colspan="4">체결 거절</td>')+'</tr>').join('')+'</tbody></table>'+
    (!events.length?'<p>이 구간에 체결 요청이 없습니다.</p>':'')
}

const foldReasons={LOW_SAMPLE:'표본 부족',NONPOSITIVE_RESULT:'실현 손익 또는 수익률 0 이하',
  RISK_HALT:'손실 한도 중단',OPEN_EXPOSURE:'미청산 잔량',REJECTED_FILL:'체결 거절'}
const passiveBlocks={OPEN_ACTIVE_BOOK:'전략 미청산',BUY_CAPACITY_REJECTED:'보유 기준 매수 거절',
  SELL_CAPACITY_REJECTED:'보유 기준 매도 거절',EXPOSURE_REJECTED:'보유 기준 노출 한도'}
const foldPct=(v,unit='%')=>(v>0?'+':'')+number(v,4)+unit

function foldReview(base,compact=false) {
  const study=base.research
  const heading=compact?'h3':'h2'
  const title='<'+heading+'>규칙 전략 · 기간별 검증</'+heading+'>'
  if (!study) return title+'<p>기간별 검증 결과를 확인할 수 없습니다.</p>'
  const reasons=(index,scenario)=>{
    const failure=study.failures.find(f=>f.fold===index && f.scenario===scenario)
    return failure?.reasons.map(code=>foldReasons[code]).join(', ')||'미달 항목 없음'
  }
  const status=study.screen==='REVIEW_REQUIRED'?'추가 검토 필요':'검증 기준 미달'
  const rule='구간별 최소 청산 '+count(study.minimum_closed_trades_per_fold)+'건 · 전체 기간 기본 비용은 '+reasons(null,'continuous')
  const method='각 구간은 '+number(base.initial,0)+' USDT로 새로 시작합니다. 구간 수익률은 합산할 수 없습니다. 독립적인 표본 외 검증은 완료되지 않았습니다.'
  const period=f=>time(f.first_close_ms)+' ~ '+time(f.last_close_ms)+' '+$('zone').textContent
  if (compact) {
    const rows=study.folds.map(f=>'<p><b>구간 '+f.index+'</b> · '+period(f)+' 마감<br>'+
      [f.base,f.double_cost].map((s,i)=>(i?'비용 2배':'기본 비용')+' '+foldPct(s.summary.return_pct)+
        ' · 청산 '+s.summary.closed_trades+'건').join(' / ')+'</p>').join('')
    return title+'<p>'+status+' · '+rule+'</p>'+rows+'<p>'+method+'</p>'
  }
  const allocation=number(100*study.passive_allocation,0)+'%'
  const cards=study.folds.map(f=>{
    const row=(name,show)=>'<tr><th scope="row">'+name+'</th><td>'+show(f.base)+'</td><td>'+show(f.double_cost)+'</td></tr>'
    const notes=['base','double_cost'].map((scenario,i)=>{
      const passive=f[scenario].passive
      const blocked=passive.status==='COMPARABLE'?'':' · 비교 제외 ('+passiveBlocks[passive.status]+')'
      return '<p><b>'+(i?'비용 2배':'기본 비용')+'</b> '+reasons(f.index,scenario)+blocked+'</p>'
    }).join('')
    return '<article><div class="row"><b>구간 '+f.index+'</b><small>'+count(f.bars)+'개 봉</small></div>'+
      '<p>'+period(f)+'</p><table aria-label="구간 '+f.index+' 비용 비교"><thead><tr><th>지표</th><th>기본 비용</th><th>비용 2배</th></tr></thead><tbody>'+
      row('순수익률',s=>'<b class="'+tone(s.summary.return_pct)+'">'+foldPct(s.summary.return_pct)+'</b>')+
      row('최대 낙폭',s=>number(s.summary.max_drawdown_pct,4)+'%')+
      row('청산',s=>count(s.summary.closed_trades)+'건')+
      row('비용으로 이익 소멸',s=>count(s.wins_erased_by_costs)+'건')+
      row(allocation+' 보유',s=>s.passive.status==='COMPARABLE'?foldPct(s.passive.passive_return_pct):'—')+
      row('보유 대비',s=>s.passive.status==='COMPARABLE'?foldPct(s.passive.excess_pct_points,'%p'):'—')+
      '</tbody></table>'+notes+'</article>'
  }).join('')
  return '<div class="row">'+title+'<b class="fold-state">'+status+'</b></div>'+
    '<p>'+rule+'</p><div class="score-cards">'+cards+'</div>'+
    '<p>시각은 첫 판단 봉과 마지막 봉의 마감 기준입니다. '+method+'</p>'+
    '<p>보유 기준은 초기 자산의 '+allocation+'에 해당하는 수량을 첫 체결 가능 봉 시가에 매수하고 마지막 봉 시가에 청산합니다. '+
    '보유 대비는 같은 비용 조건에서 두 수익률의 차이입니다. 비용으로 이익이 사라진 건수는 비용 전 이익이 청산 후 0 이하가 된 거래만 셉니다.</p>'
}

// Use the verified replay payload once per digest. The gross figure keeps
// each replay's actual quantities, fills and final mark, including open risk.
function costImpact(trials) {
  const summarize=({initial,summary,checks})=>{
    const {fees,spread,slippage,total}=checks.settlement
    const net=summary.marked_equity-initial
    return {gross:net+total,fees,spread,slippage,total,net,fills:checks.buys+checks.sells}
  }
  const [base,doubled]=trials.map(summarize)
  const [a,b]=trials.map(t=>t.executions.filter(e=>e.status==='FILLED'))
  // Compare execution order only for equal lengths. A changed timestamp
  // does not establish that two fills came from the same signal.
  const differences=a.length===b.length?{time:0,side:0,quantity:0}:null
  if (differences) a.forEach((e,i)=>{
    if (e.timestamp_ms!==b[i].timestamp_ms) differences.time++
    if (e.fill.side!==b[i].fill.side) differences.side++
    if (e.fill.quantity!==b[i].fill.quantity) differences.quantity++
  })
  const path=!differences || differences.time || differences.side?'DIFFERENT_FILLS':
    !a.length?'NO_FILLS':differences.quantity?'DIFFERENT_QUANTITY':'SAME'
  const change={gross:doubled.gross-base.gross,total:doubled.total-base.total,net:doubled.net-base.net}
  return {base,double_cost:doubled,change,fill_comparison:path,fill_differences:differences}
}

function impactTable(trials,impact,report=false) {
  const label=report?'과거 전략 비용 비교':'전체 기간 거래 비용 비교'
  const {change,fill_differences:diff}=impact
  const description=!diff?'체결 건수가 달라 순번별 비교를 생략합니다.':
    impact.fill_comparison==='NO_FILLS'?'두 조건 모두 체결이 없습니다.':
    impact.fill_comparison==='SAME'?'체결 시각·방향·수량이 같습니다.':
    '체결 순번별 차이 · 시각 '+count(diff.time)+'건 · 방향 '+count(diff.side)+'건 · 수량 '+count(diff.quantity)+'건'
  const parts=[impact.base,impact.double_cost]
  const amount=value=>money(Math.abs(value)<.00005?0:value)
  const row=(name,format)=>'<tr><th scope="row">'+name+'</th>'+
    parts.map((p,i)=>'<td>'+format(p,trials[i])+'</td>').join('')+'</tr>'
  return '<div class="impact-note"><b>비용 2배 적용 시 순손익 변화 '+amount(change.net)+' USDT</b>'+
    '<p>기본 대비 비용 전 손익 변화 '+amount(change.gross)+' · 총비용 변화 '+amount(change.total)+'</p>'+
    '<p>'+description+'</p></div>'+
    '<table aria-label="'+label+'"><thead><tr><th scope="col">지표</th>'+
    '<th scope="col">기본 비용</th><th scope="col">비용 2배</th></tr></thead><tbody>'+
    row('순손익',p=>amount(p.net))+
    row('비용 전 손익',p=>amount(p.gross))+
    row('총비용',p=>number(p.total,4))+
    row('수수료',p=>number(p.fees,4))+
    row('스프레드',p=>number(p.spread,4))+
    row('슬리피지',p=>number(p.slippage,4))+
    row('체결',p=>count(p.fills)+'건')+
    (report?row('순수익률',(_,t)=>signed(t.summary.return_pct))+
      row('최대 낙폭',(_,t)=>number(t.summary.max_drawdown_pct)+'%')+
      row('실현 손익',(_,t)=>money(t.checks.settlement.realized))+
      row('미실현 손익',(_,t)=>money(t.checks.settlement.unrealized))+
      row('청산',(_,t)=>count(t.summary.closed_trades)+'건')+
      row('체결 거절',(_,t)=>count(t.summary.rejections)+'건'):'')+
    '</tbody></table><p>전체 기간 · USDT 기준입니다. 순손익은 마지막 평가 자산에서 초기 자산을 뺀 값입니다. '+
    '비용 전 손익은 각 조건의 체결과 미청산 평가액을 유지하고 순손익에 총비용을 더해 계산합니다.</p>'
}

// This optional comparison has its own registered window, source and cash
// model. A malformed attachment must not disable the existing CSV backtest.
const filterScenarios={base:'기본 비용',double_cost:'비용 2배'}
const filterArms={rules:'V26',filtered:'필터'}
// PAPER_FILTER_STUDY_1 projects the same policy in both registered windows.
// Check the receipt only. These values never configure a desk or a paper order.
const filterPolicy={allocation:.1,entry_cost_cap:.2,fee_bps:5.5,spread_bps:2,slippage_bps:3,
  max_participation:.01,max_holding_bars:12,stop:.006,take:.018,daily_loss:.02,drawdown:.05}
const filterRejects=['ENTRY_CAPACITY_REJECTED','ENTRY_PARTIAL_REJECTED','EXIT_CAPACITY_REJECTED',
  'EXIT_PARTIAL_REJECTED','EXPOSURE_REJECTED']
const studyClockNotice='서버 시각이 이전으로 돌아갔습니다. 시각을 다시 확인할 때까지 필터 비교와 새 보고서 작성을 보류합니다.'
let studyClockHold=false
function validFilterStudy(result) {
  const study=result.comparison, week=7*86400000
  const record=data.filter_registration
  // This is a projection, so it cannot reproduce the complete file digest.
  // Match its identities against the server's independent analysis response.
  const names=['plan','protocol','input','capture','version','report']
  if (!names.every(name=>{
    const key=name+'_sha256'
    return typeof result[key]==='string' && /^[a-f0-9]{64}$/.test(result[key]) &&
      record?.artifact?.[key]===result[key]
  })) return false
  if (record.report!=='LOCAL') {
    const row=record.windows?.[record.report]
    if (row?.state!=='ENDED' || row.timing!==result.timing || row.version_sha256!==result.version_sha256 ||
        row.plan_sha256!==result.plan_sha256 || row.protocol_sha256!==result.protocol_sha256 ||
        row.test_start_ms!==result.test_start_ms || row.end_exclusive_ms!==result.end_exclusive_ms ||
        !Number.isSafeInteger(row.registered_ms) || row.registered_ms>result.captured_ms) return false
  }
  const safe=r=>r.paper_only===true && ['used_for_book','orders_enabled','weights_changed','strategy_approved',
    'live_trading_approved','independent_oos_verified','validated_edge'].every(k=>r[k]===false)
  const integer=n=>Number.isSafeInteger(n) && n>=0
  const near=(a,b)=>Number.isFinite(a) && Number.isFinite(b) && Math.abs(a-b)<1e-7
  if (result.version!=='PAPER_FILTER_RESULT_1' || study?.version!=='PAPER_FILTER_STUDY_1' ||
      !safe(result) || !safe(study) || result.observed_forecasts!==false || study.candidate!=='filtered' ||
      result.source!=='BYBIT_USDT_PERPETUAL_5M' || result.symbol!=='BTCUSDT' ||
      !['HISTORICAL','FUTURE_TEST_WINDOW'].includes(result.timing) ||
      !['BLOCKED','REVIEW_REQUIRED'].includes(result.parent_screen) ||
      !integer(result.test_start_ms) || result.test_start_ms%86400000!==0 ||
      result.end_exclusive_ms!==result.test_start_ms+3*week || !integer(result.captured_ms) ||
      result.captured_ms<result.end_exclusive_ms || result.captured_ms>8640000000000000 ||
      !Array.isArray(study.folds) || study.folds.length!==3 || !Array.isArray(study.failures) ||
      study.minimum_total_per_scenario!==100 || study.minimum_trades_per_fold!==30 ||
      study.timing.interval_ms!==300000 || study.timing.entry_offset_bars!==2 ||
      study.timing.exit_offset_bars!==8 || study.timing.price!=='OPEN' ||
      study.timing.volume_lag_bars!==2 || study.timing.lookback!==55 || study.timing.warmup_bars!==2016 ||
      study.initial_equity_per_case!==10000 || study.allocation!==filterPolicy.allocation ||
      !Object.entries(filterPolicy).every(([key,value])=>study.policy?.[key]===value) ||
      study.screen!==result.screen || result.screen!==(study.failures.length?'BLOCKED':'REVIEW_REQUIRED')) return false
  const {folds,totals}=study
  if (study.failures.length>16) return false
  let failed=0
  const sums=['opportunities','selected','closed_trades','rejected','wins','losses','flat','wins_erased_by_costs',
    'gross_usdt','net_usdt','cost_usdt','fees_usdt','spread_usdt','slippage_usdt','loss_sum_usdt']
  function validSummary(row,rules,parts) {
    const n=row.closed_trades
    if (![row.opportunities,row.selected,row.skipped,row.rejected,n,row.wins,row.losses,row.flat,
          row.wins_erased_by_costs].every(integer) ||
        row.selected+row.skipped!==row.opportunities || row.rejected+n!==row.selected ||
        row.wins+row.losses+row.flat!==n || row.wins_erased_by_costs>row.losses+row.flat) return false
    if (![row.fees_usdt,row.spread_usdt,row.slippage_usdt].every(v=>Number.isFinite(v) && v>=0) ||
        !near(row.fees_usdt+row.spread_usdt+row.slippage_usdt,row.cost_usdt) || row.cost_usdt<0 ||
        !Number.isFinite(row.gross_usdt) || !Number.isFinite(row.loss_sum_usdt) ||
        !near(row.gross_usdt-row.cost_usdt,row.net_usdt)) return false
    const drawdown=row.closed_curve_max_drawdown_usdt
    if (n) {
      if (!near(row.mean_net_usdt,row.net_usdt/n) || !Number.isFinite(drawdown) || drawdown<0) return false
      // The full path isn't shipped. Its peak-to-trough loss must still
      // cover every single loss, the final deficit and every weekly drop.
      const minimum=Math.max(0,-row.net_usdt,-row.worst_loss_usdt,
        ...(parts||[]).map(p=>p.closed_curve_max_drawdown_usdt??0))
      if ((drawdown<minimum && !near(drawdown,minimum)) ||
          (drawdown>-row.loss_sum_usdt && !near(drawdown,-row.loss_sum_usdt)) ||
          (!row.losses && drawdown!==0) || (!row.wins && !near(row.net_usdt,row.loss_sum_usdt))) return false
    } else if (row.mean_net_usdt!==null || row.closed_curve_max_drawdown_usdt!==null ||
               row.cost_usdt!==0 || row.net_usdt!==0 || row.gross_usdt!==0) return false
    if (row.losses) {
      if (!Number.isFinite(row.worst_loss_usdt) || row.worst_loss_usdt>=0 ||
          row.loss_sum_usdt>row.worst_loss_usdt) return false
    } else if (row.worst_loss_usdt!==null || row.loss_sum_usdt!==0) return false

    // Each rejected opportunity can have one cause on each leg. The filter
    // selects a subset of the exact same quotes used by the baseline.
    const rejected=row.rejection_reasons
    if (!rejected || typeof rejected!=='object' || Array.isArray(rejected)) return false
    let entries=0, exits=0
    for (const [code,count] of Object.entries(rejected)) {
      if (!filterRejects.includes(code) || !integer(count) || !count ||
          count>(rules.rejection_reasons[code]??0)) return false
      if (code.startsWith('EXIT_')) exits+=count
      else entries+=count
    }
    if (entries>row.rejected || exits>row.rejected || entries+exits<row.rejected) return false
    if (!parts) return true
    return sums.every(key=>near(row[key],parts.reduce((sum,p)=>sum+p[key],0))) &&
      filterRejects.every(k=>(rejected[k]??0)===parts.reduce((sum,p)=>sum+(p.rejection_reasons[k]??0),0)) &&
      (!row.losses || row.worst_loss_usdt===Math.min(...parts.map(p=>p.worst_loss_usdt??Infinity)))
  }
  if (!folds.every((f,i)=>f.index===i+1 && f.test_first_ms===result.test_start_ms+i*week &&
      f.test_last_ms===f.test_first_ms+week-300000 && integer(f.opportunities) && integer(f.selected) &&
      f.selected<=f.opportunities && !Object.hasOwn(f,'cases'))) return false
  for (const scenario of Object.keys(filterScenarios)) {
    for (const pair of [...folds,totals]) {
      const comparison=pair[scenario], {rules,filtered}=comparison
      const fold=pair===totals?null:pair.index
      // A rejection makes the paired difference unknown, even if the filter skipped that trade.
      const opportunities=rules.opportunities, complete=opportunities>0 && rules.closed_trades===opportunities
      const delta=filtered.net_usdt-rules.net_usdt
      if (rules.opportunities!==filtered.opportunities || rules.selected!==rules.opportunities ||
          filtered.closed_trades>rules.closed_trades || filtered.rejected>rules.rejected ||
          comparison.paired_windows!==rules.closed_trades ||
          (complete?!near(comparison.delta_net_usdt,delta) || !near(comparison.delta_per_opportunity_usdt,delta/opportunities):
            comparison.delta_net_usdt!==null || comparison.delta_per_opportunity_usdt!==null) ||
          (pair!==totals && (pair.selected!==filtered.selected || pair.opportunities!==rules.opportunities))) return false
      for (const arm of Object.keys(filterArms)) {
        const row=comparison[arm], parts=pair===totals?folds.map(f=>f[scenario][arm]):null
        if (!validSummary(row,rules,parts)) return false
        const reasons=Object.keys(row.rejection_reasons).sort()
        // Reproduce the fixed gates from the projected counts and net figures.
        const minimum=parts?study.minimum_total_per_scenario:study.minimum_trades_per_fold
        if (row.closed_trades<minimum) reasons.push(parts?'LOW_TOTAL_SAMPLE':'LOW_SAMPLE')
        if (row.net_usdt<=0) reasons.push('NONPOSITIVE_RESULT')
        if (arm==='filtered') {
          if (!complete) reasons.push('NO_COMPLETE_COMPARISON')
          else if (delta<=0) reasons.push('NO_INCREMENTAL_RETURN')
        }
        if (reasons.length) {
          failed++
          if (!study.failures.some(f=>f.fold===fold && f.scenario===scenario && f.arm===arm &&
              Array.isArray(f.reasons) && f.reasons.length===reasons.length &&
              reasons.every((k,i)=>f.reasons[i]===k))) return false
        }
      }
    }
  }
  return failed===study.failures.length
}

function filterRegistration(result) {
  const record=data.filter_registration
  let panel=$('filter-registration')
  if (!panel) {
    panel=document.createElement('section')
    panel.id='filter-registration'
    $('filter-study').before(panel)
  }
  panel.replaceChildren()
  const put=(tag,text)=>{
    const node=document.createElement(tag)
    node.textContent=text
    panel.append(node)
    return node
  }
  put('h2','V26 필터 등록 대조')
  if (studyClockHold) {
    put('p',studyClockNotice)
    return false
  }
  const labels={WAITING:'준비 구간 시작 전',WARMUP:'준비 구간',TESTING:'평가 구간',ENDED:'기간 종료'}
  const issues={MISSING:'등록 자료 또는 코드 없음',MISMATCH:'등록 원본 대조 실패',
    BEFORE_REGISTRATION:'등록 시각 이전'}
  const utc=ms=>new Date(ms).toISOString().slice(0,10)
  const now=Date.parse(data.asof), week=7*86400000
  let pinned=false
  for (const [id,title,timing] of [
    ['forward-2027-01','독립 평가','FUTURE_TEST_WINDOW'],['historical-2026-11','과거 비교','HISTORICAL']
  ]) {
    const row=record?.windows?.[id]
    const line=put('p',title+' · '+(Object.hasOwn(issues,row?.state)?issues[row.state]:'등록 원본 미확인'))
    line.dataset.registration=id
    if (!row || !Object.hasOwn(labels,row.state)) continue
    const {registered_ms,training_start_ms:w,test_start_ms:s,end_exclusive_ms:e}=row
    if (![registered_ms,w,s,e].every(n=>Number.isSafeInteger(n) && n>0 && n<8640000000000000) ||
        w%86400000 || w+week!==s || s+3*week!==e || row.timing!==timing || !(registered_ms<=now) ||
        (timing==='HISTORICAL'?registered_ms<e:registered_ms>=w) ||
        row.state!==(now<w?'WAITING':now<s?'WARMUP':now<e?'TESTING':'ENDED')) continue
    const match=record.report===id && row.state==='ENDED' && result?.timing===timing &&
      result.plan_sha256===row.plan_sha256 && result.protocol_sha256===row.protocol_sha256 &&
      result.test_start_ms===s && result.end_exclusive_ms===e && result.captured_ms<=now
    pinned ||= match
    line.dataset.state=row.state
    line.textContent=title+' · 등록 원본과 소스 31개 일치 · '+labels[row.state]+
      (row.state==='ENDED'?(match?' · 결과 불러옴':' · 결과 미확인'):'')
    put('p','준비 '+utc(w)+' · 평가 '+utc(s)+' ~ '+utc(e)+' 미포함 (UTC)')
  }
  if (!result && data.trials?.[0]?.filter_study)
    put('p','필터 비교 자료의 출처나 계산을 확인하지 못했습니다. 새로고침 후 다시 확인하세요. 이 결과는 보고서에서 제외합니다.')
  else if (record?.report==='UNAVAILABLE') put('p','지정한 비교 결과를 확인할 수 없습니다.')
  put('p','시작 시 등록 자료를 대조합니다. 날짜는 검증 일정입니다. 수익성 미검증 · 자동 승격 없음')
  return pinned
}

function visibleFilterStudy(result) {
  try {
    if (!studyClockHold && result && result.captured_ms<=Date.parse(data.asof) && validFilterStudy(result)) return result
  } catch { /* A damaged comparison must not disable the CSV results. */ }
}

let displayedFilterStudy
function filterStudy(result) {
  const panel=$('filter-study')
  result=visibleFilterStudy(result)
  const pinned=filterRegistration(result)
  if (result && displayedFilterStudy===result && !panel.hidden && panel.dataset.pinned===String(pinned)) return
  displayedFilterStudy=null
  panel.hidden=true
  panel.replaceChildren()
  if (!result) return
  const add=(parent,tag,text)=>{
    const node=document.createElement(tag)
    if (text!=null) node.textContent=text
    parent.append(node)
    return node
  }
  const utc=ms=>new Date(ms).toISOString().slice(0,10)
  const cash=value=>value==null?'—':(value>0?'+':'')+number(value)
  function compare(parent,scope,label) {
    const pair=add(parent,'div')
    pair.className='filter-pair'
    for (const [scenario,title] of Object.entries(filterScenarios)) {
      const card=add(pair,'article'), report=scope[scenario]
      card.dataset.scenario=scenario
      add(card,'h3',title+' · USDT')
      const table=add(card,'table')
      table.setAttribute('aria-label',label+' '+title+' 비용 차감 후 손익')
      const head=add(add(table,'thead'),'tr')
      for (const text of ['구분','청산','건당 손익','총손익']) add(head,'th',text).scope='col'
      const rows=add(table,'tbody')
      for (const [arm,name] of Object.entries(filterArms)) {
        const r=report[arm], tr=add(rows,'tr')
        tr.dataset.arm=arm
        add(tr,'th',name).scope='row'
        add(tr,'td',count(r.closed_trades)+'건')
        for (const v of [r.mean_net_usdt,r.net_usdt]) add(tr,'td',cash(v)).className=tone(v)
      }
      const {rules,filtered}=report
      add(card,'p','공통 기회 '+count(rules.opportunities)+'건 · 필터 선택 '+count(filtered.selected)+'건 · 제외 '+count(filtered.skipped)+'건')
      add(card,'p','체결 거절 · V26 '+count(rules.rejected)+'건 / 필터 '+count(filtered.rejected)+'건')
    }
    return pair
  }
  try {
    panel.dataset.pinned=String(pinned)
    const study=result.comparison, heading=add(panel,'div')
    heading.className='row'
    add(heading,'h2','V26 필터 검증')
    const state=add(heading,'b',study.screen==='BLOCKED'?'검증 기준 미달':'추가 검토 필요')
    state.id='filter-state'
    state.className='fold-state'
    state.dataset.screen=study.screen
    const timing=!pinned?'로컬 비교 · 등록 원본 미확인':
      result.timing==='HISTORICAL'?'등록 원본 일치 · 과거 구간 재생':'등록 원본 일치 · 사전 등록 구간 재생'
    add(panel,'p',timing+' · Bybit BTC/USDT 무기한 · UTC '+utc(result.test_start_ms)+' ~ '+
      utc(result.end_exclusive_ms)+' 미포함').id='filter-period'
    add(panel,'p','V26 상승 기회 중 CHART와 ORBIT가 모두 상승이고 HUNTER 후보의 최근 5봉 변화율이 양수인 경우만 선택합니다. '+
      '같은 가격·거래량 정보를 사용하므로 세 신호를 독립 근거로 셀 수 없습니다.')
    add(panel,'p','3주 합계 · 수수료, 스프레드, 슬리피지를 뺀 손익입니다. 건당 손익은 청산 건수로 나눕니다.')
    compare(panel,study.totals,'3주 전체').id='filter-comparison'
    const pairs=scope=>Object.keys(filterScenarios).map(s=>scope[s])
    const scopes=[...study.folds,study.totals].flatMap(pairs)
    const short=(scope,min)=>pairs(scope).some(p=>p.rules.closed_trades<min || p.filtered.closed_trades<min)
    const warnings=['두 비용 조건에서 V26과 필터 모두 매주 30건 이상, 전체 100건 이상의 청산이 필요합니다.']
    if (study.folds.some(f=>short(f,30)) || short(study.totals,100)) warnings.push('표본이 부족한 구간이 있습니다.')
    if (scopes.some(p=>p.rules.net_usdt<=0 || p.filtered.net_usdt<=0)) warnings.push('순손익이 0 이하인 구간이 있습니다.')
    if (scopes.some(p=>p.rules.rejected || p.filtered.rejected))
      warnings.push('거절 건은 손익에서 제외해 상대 성과 판정을 보류합니다.')
    else if (scopes.some(p=>p.filtered.net_usdt<=p.rules.net_usdt)) warnings.push('필터가 V26보다 개선되지 않은 구간이 있습니다.')
    add(panel,'p',warnings.join(' ')).id='filter-warnings'
    const folds=add(panel,'div')
    folds.id='filter-folds'
    for (const fold of study.folds) {
      const item=add(folds,'details'), label=fold.index+'주차'
      add(item,'summary',label+' · '+utc(fold.test_first_ms)+' ~ '+utc(fold.test_last_ms)+' UTC')
      compare(item,fold,label)
    }
    add(panel,'p','각 기회는 '+number(study.initial_equity_per_case,0)+' USDT에서 '+number(study.allocation*100,0)+
      '%를 새로 배정합니다. 신호 봉에서 두 봉 뒤 시가로 진입하고 여덟 봉 뒤 시가로 청산합니다. 연속 운용 수익률은 산출하지 않습니다.')
    add(panel,'p','새로운 독립 자료에서의 성과와 수익성은 아직 검증하지 않았습니다. 자동 승격, 원장 반영, 실제 주문은 없습니다.')
    const identity=add(panel,'details')
    identity.id='filter-identity'
    add(identity,'summary','복원 자료 대조 · SHA-256')
    add(identity,'p','복원한 소스 버전과 축약 전 결과 파일을 각각 대조하세요. 같은 버전도 평가 기간과 시세에 따라 결과가 달라집니다.')
    for (const [key,label] of [['version','소스 버전'],['report','전체 결과 파일'],['capture','수집 원본'],['input','계산에 사용한 시세']]) {
      add(identity,'b',label)
      add(identity,'code',result[key+'_sha256'])
    }
    displayedFilterStudy=result
    panel.hidden=false
  } catch {
    panel.replaceChildren()
  }
}

function backtest() {
  if (page==='test') forecastEvaluation(data.evaluation)
  if (page==='test' || !data.trials) filterStudy(data.trials?.[0]?.filter_study)
  for (const id of ['costs','dip-filter','cost-impact','folds']) $(id).hidden=!data.trials
  if (!data.trials) {
    for (const id of ['summary','trial']) $(id).textContent=data.trialIssue
    for (const id of ['drawdown','fills','fill-count','cost-impact','folds']) $(id).replaceChildren()
    $('review-dip').hidden=true
    return
  }
  const base = data.trials[0], r = base.summary
  if (page==='test') {
    $('cost-impact').innerHTML='<h2>거래 비용 영향</h2>'+impactTable(data.trials,data.cost_impact)
    $('folds').innerHTML=foldReview(base)
  }
  $('summary').innerHTML='<div class="row"><div><small>기본 비용 적용 수익률</small><br><strong class="'+tone(r.return_pct)+'">'+signed(r.return_pct)+'</strong></div>'+curve(base.equity)+'</div><p>'+
    time(base.first).slice(0,10)+' ~ '+time(base.last).slice(0,10)+'</p>'+
    stats([['최대 낙폭',number(r.max_drawdown_pct)+'%'],['청산',r.closed_trades+'건'],['비용 (USDT)',number(base.checks.settlement.total)]])
  // The home summary is complete. Build the fill ledger only when its tab opens.
  if (page==='home') return
  const trial = data.trials[stress], s=trial.summary, costs=trial.costs
  $('trial').innerHTML='<p>BTC / USDT · 과거 CSV '+number(data.history.bars,0)+'개 봉 · 첫 판단 봉 '+time(trial.first)+' ~ 마지막 봉 '+time(trial.last)+'</p>'+
    (data.history.desktop?'<p>'+desktopWindow(data.history)+'</p>':'')+
    curve(trial.equity,trial)+stats([['초기 자산 (USDT)',number(trial.initial)],['마지막 평가 자산',number(s.marked_equity)],
    ['비용 차감 수익률',signed(s.return_pct)],['최대 낙폭',number(s.max_drawdown_pct)+'%'],
    ['총 수수료',number(s.total_fees)],['슬리피지 비용',number(trial.checks.settlement.slippage)],
    ['스프레드 비용',number(trial.checks.settlement.spread)],['미청산 수량 (BTC)',number(s.open_quantity,6)]])+
    '<p>54개 준비 봉 이후 '+trial.checks.checked_bars+'회 판단을 검증했습니다. 기존 규칙 전략에 다음 봉 시가 체결을 가정합니다. 수수료 '+costs.fee_bps+'bp, 슬리피지 '+costs.slippage_bps+'bp, 호가 간격 '+costs.spread_bps+'bp를 적용합니다. 1bp는 0.01%입니다.</p>'+
    '<p>같은 구간에서 비용만 변경한 모의 결과입니다. 체결 지연과 실제 시장 충격은 다를 수 있으며 전략의 수익성은 검증되지 않았습니다.</p>'
  drawdownReview(trial)
  trialFills(trial)
}

const publishers={coindesk:'CoinDesk',cointelegraph:'Cointelegraph',theblock:'The Block'}
const categories={MONETARY_POLICY:'통화 정책',INFLATION:'인플레이션',REGULATION:'규제',ETF:'ETF',
  EXCHANGE_SECURITY:'보안',TOKEN_SUPPLY:'토큰 공급',NETWORK:'네트워크'}
const riskLabels={WITHDRAWAL_PAUSE:'출금 중단',WALLET_INCIDENT:'지갑 사고',BREACH:'보안 침해',PHISHING:'피싱'}
function riskMentions(item) {
  return Object.entries(riskLabels).flatMap(([code,label])=>{
    const phrase=item.risk_mentions?.[code]
    return typeof phrase==='string' && phrase.trim() && item.title.includes(phrase)?[{label,phrase}]:[]
  })
}
const topics=[()=>true, item=>item.assets.includes('BTC'),
  item=>item.categories.some(c=>c==='REGULATION' || c==='EXCHANGE_SECURITY') || riskMentions(item).length>0]
let topic=0
const feedLabels={OK:'정상',PARTIAL:'일부 수집',STALE:'기간 초과',EMPTY:'기사 없음',INVALID:'검증 실패',UNAVAILABLE:'응답 없음'}
const newsLabels={OK:'수집 완료',PARTIAL:'일부 출처만 확인',DELAYED:'갱신 지연',EMPTY:'최근 기사 없음',
  UNAVAILABLE:'수집 실패',PENDING:'수집 중',DISABLED:'수집 꺼짐',OFFLINE:'연결 확인 대기'}
const newsErrors={RATE_LIMIT:'요청 제한',SERVER:'서버 오류',ACCESS_DENIED:'접근 거부',REDIRECT:'이동 응답 차단',
  TIMEOUT:'응답 시간 초과',DNS:'주소 확인 실패',TLS:'보안 연결 실패',HTTP:'HTTP 오류',NETWORK:'통신 오류'}

function newsState(check,feed) {
  return check.status==='EMPTY' && feed?.degraded?'일부 출처 미확인 · 표시할 기사 없음':newsLabels[check.status]
}

function sourceResults(check) {
  const stale=check.status==='OFFLINE' || check.status==='DELAYED'
  return Object.entries(check.sources||{}).map(([key,value])=>{
    const failure=check.failures?.[key]
    const count=check.accepted?.[key]
    const parts=[(stale?'이전 확인 · ':'')+(newsErrors[failure?.reason]||feedLabels[value])]
    if (failure?.attempted===false) parts.push('요청 생략')
    if (failure?.remaining_seconds===null) parts.push('재요청 보류')
    else if (failure?.remaining_seconds>0) parts.push('확인 당시 '+number(failure.remaining_seconds,0)+'초 대기')
    if (Number.isInteger(count) && value!=='UNAVAILABLE' && value!=='INVALID') parts.push('검증 '+count+'건')
    return {text:publishers[key]+' '+parts.join(' · '),warning:stale || value!=='OK'}
  })
}

function elapsedMs() {
  // Some mobile browsers suspend the monotonic clock during sleep.
  return Math.max(performance.now()-received,Date.now()-wallStart)
}

function viewTime() {
  return Date.parse(data.asof)+Math.floor(elapsedMs())
}

const freshnessMs=300000, headlineAgeMs=86400000
function eligibleHeadlines(rows,now) {
  return rows.filter(a=>{
    const age=now-Date.parse(a.published_claim_utc)
    return age>=0 && age<=headlineAgeMs
  })
}

function headlineSources(items) {
  return Object.entries(publishers).flatMap(([key,label])=>{
    const n=items.filter(item=>item.source===key).length
    return n?[label+' '+n+'건']:[]
  }).join(' · ')
}

function visibleNews(now=viewTime()) {
  const feed=data.news, check=data.news_health
  // Topic-only overflow is for the local filters, never the general report.
  const {topic_articles, ...general}=feed||{}
  const items=eligibleHeadlines(general.articles||[],now)
  let status=check.status
  if (status!=='DISABLED' && (lost || checking)) status='OFFLINE'
  else if (feed && status!=='UNAVAILABLE') {
    if (now-Date.parse(feed.observed)>=freshnessMs) status='DELAYED'
    else if (!items.length) status='EMPTY'
  }
  return {news:feed?{...general,articles:items}:null,
    news_health:{...check,server_status:check.status,status}}
}

const titleState={NEW:'비교 시작',REPEATED:'제목 유지',REVISED:'제목 변경'}
function hasHeadlineReceipt(item,feed) {
  const first=Date.parse(item.first_seen_utc), title=Date.parse(item.title_since_utc)
  const seen=Date.parse(item.observed_at_utc), claim=Date.parse(item.published_claim_utc)
  return /^[a-f0-9]{64}$/.test(item.article_id) && Object.hasOwn(titleState,item.change) &&
    first<=title && title<=seen && claim<=seen && seen<=Date.parse(feed.observed) &&
    (item.change!=='NEW' || first===seen) && (item.change!=='REVISED' || title===seen)
}

function headlineReceipt(item,mentions) {
  const panel=document.createElement('div')
  panel.className='story-receipt'
  const status=document.createElement('b')
  status.textContent=publishers[item.source]+' · '+titleState[item.change]
  const times=document.createElement('dl')
  for (const [label,stamp] of [['게시처 표기',item.published_claim_utc],['앱 첫 확인',item.first_seen_utc],
                               ['현재 제목 첫 확인',item.title_since_utc],['최근 수신',item.observed_at_utc]]) {
    const term=document.createElement('dt'), value=document.createElement('dd')
    term.textContent=label
    value.textContent=time(stamp,true,true)+' '+$('zone').textContent
    times.append(term,value)
  }
  const note=document.createElement('p')
  note.textContent='앱 첫 확인은 연속으로 수집한 기록의 시작입니다. 게시처 표기는 실제 최초 공개 시각과 다를 수 있습니다.'
  panel.append(status,times,note)
  if (mentions.length) {
    const evidence=document.createElement('div')
    evidence.className='risk-mentions'
    for (const {label,phrase} of mentions) {
      const line=document.createElement('div')
      line.textContent=label+' 언급 · “'+phrase+'”'
      evidence.append(line)
    }
    const context=document.createElement('p')
    context.textContent='제목에서 찾은 표현입니다. 사고 발생 여부와 현재 상태는 해당 기관의 공식 공지를 확인하세요.'
    evidence.append(context)
    panel.append(evidence)
  }
  return panel
}

let shownNews
function news(force=false) {
  const now=viewTime()
  const {news:feed,news_health:check}=visibleNews(now)
  const items=feed?.articles||[]
  const matches=topic?items.concat(eligibleHeadlines(data.news?.topic_articles||[],now))
    .filter(topics[topic]).slice(0,12):items
  const {status}=check
  const key=JSON.stringify([check,items,topic?matches:null,feed?.observed,data.pending.includes('news'),zone,topic])
  if (!force && shownNews===key) return
  shownNews=key
  const state=newsState(check,feed)
  const label=$('news-status')
  const retained=items.length && ['UNAVAILABLE','DELAYED','OFFLINE'].includes(status)
  label.textContent=state+(feed?' · '+(retained?'이전 수집 ':'')+time(feed.observed,false):'')
  label.classList.toggle('warning',feed?.degraded || ['OFFLINE','DELAYED','UNAVAILABLE','PARTIAL'].includes(status))
  $('sources').replaceChildren()
  for (const {text,warning} of sourceResults(check)) {
    const source=document.createElement('small')
    source.textContent=text
    source.classList.toggle('warning',warning)
    $('sources').append(source)
  }
  $('news-detail').textContent=[state,feed?(retained?'이전 수집 ':'수집 ')+time(feed.observed)+' '+$('zone').textContent:'',
    check.checked && check.checked!==feed?.observed?'출처 확인 '+time(check.checked)+' '+$('zone').textContent:''].filter(Boolean).join(' · ')
  $('news-selection').hidden=!items.length
  $('news-count').textContent=$('topics').children[topic].textContent+' '+matches.length+'건'
  $('news-mix').textContent=headlineSources(matches)
  $('news-risk-note').hidden=topic!==2 || !items.length
  const emptyMessage={UNAVAILABLE:'뉴스를 확인할 수 없습니다. 다음 수집을 기다리고 있습니다.',
    DISABLED:'이 환경에서는 뉴스 수집을 사용하지 않습니다.',OFFLINE:'연결 후 다시 확인하세요.',
    DELAYED:'뉴스 갱신이 지연되고 있습니다.',EMPTY:feed?.degraded?'확인한 출처에서 표시할 기사가 없습니다.':''}
  for (const [el,list] of [[$('brief'),items.slice(0,3)],[$('articles'),matches]]) {
    const open=new Set(Array.from(el.querySelectorAll('details[open]'),row=>row.dataset.receipt))
    const focused=el.contains(document.activeElement)?document.activeElement.closest('details')?.dataset.receipt:null
    el.replaceChildren()
    if (!items.length) el.textContent=emptyMessage[status]||
      (data.pending.includes('news')?'뉴스를 수집하고 있습니다.':'최근 24시간 내 확인된 헤드라인이 없습니다.')
    if (items.length && !list.length) el.textContent='수집한 제목 중 이 조건에 맞는 기사가 없습니다.'
    for (const item of list) {
      const mentions=riskMentions(item)
      const receipt=el.id==='articles' && hasHeadlineReceipt(item,feed)
      const node=document.createElement(receipt?'details':'div')
      const heading=document.createElement(receipt?'summary':'div')
      heading.className='story-heading'
      node.className='story'
      node.append(heading)
      for (const [tag,text] of [['strong',publishers[item.source]],['span',item.title],['small',time(item.published_claim_utc).slice(5)]]) {
        const part=document.createElement(tag)
        part.textContent=text
        heading.append(part)
      }
      if (el.id==='articles') {
        const labels=[...item.assets,...item.categories.map(c=>categories[c]).filter(Boolean),
          ...mentions.map(m=>m.label+' 언급')]
        if (labels.length) {
          const tags=document.createElement('small')
          tags.className='tags'
          tags.textContent=labels.join(' · ')
          node.querySelector('span').append(tags)
        }
      }
      if (receipt) {
        const key=JSON.stringify([item.source,item.article_id,item.first_seen_utc])
        node.dataset.receipt=key
        node.open=open.has(key)
        if (item.change==='REVISED') {
          const badge=document.createElement('b')
          badge.textContent=titleState.REVISED
          heading.querySelector('strong').append(badge)
        }
        node.append(headlineReceipt(item,mentions))
      }
      el.append(node)
      if (focused && focused===node.dataset.receipt) heading.focus({preventScroll:true})
    }
  }
}

const logStatus={CURRENT:'최근 봉 확인',FAILED:'수집 실패',DELAYED:'갱신 지연',UNVERIFIED:'검증 실패',PENDING:'검증 중',OFFLINE:'연결 끊김'}
const venueLabel={bybit:'Bybit',okx:'OKX'}
const refreshLabels={market:'Bybit 차트',reference:'OKX 차트',news:'뉴스',bybit:'Bybit 원장',okx:'OKX 원장'}

function receiptCard(venue,view) {
  if (!view?.forecasts) return ''
  const receipt=forecastReceipt(view)
  const close=view.close_ms
  const cell=(name,value)=>'<div><dt>'+name+'</dt><dd>'+value+'</dd></div>'
  const details=receipt.state==='inactive'?'':('<dl>'+
    cell('봉 마감',Number.isSafeInteger(close)?time(close,false):'—')+
    cell('원장 수집',receipt.collected)+
    cell('AI 기록',receipt.stamp||'—')+'</dl>')
  return '<div class="receipt-card '+receipt.state+'"><div class="row"><b>'+venueLabel[venue]+
    ' <small>'+$('zone').textContent+'</small></b><span>'+receipt.label+'</span></div>'+details+'</div>'
}

function showReceipts(id,entries) {
  const node=$(id)
  const html=entries.map(([venue,view])=>receiptCard(venue,view)).join('')
  if (node.innerHTML!==html) node.innerHTML=html
}
const journalNewsStatus={COVERED:'기본 출처 정상',BACKUP:'대체 출처 확인',PARTIAL:'일부 출처 정상',
  NO_COVERAGE:'연속 수집 중단',UNKNOWN:'시세 수집 실패로 미확인'}

function journalNews(view) {
  const news=view.news_evidence
  if (!news) return ''
  const saved=news.committed
  const stamp=value=>time(value,true,true)+' '+$('zone').textContent
  const healthy=saved.healthy_sources.map(key=>publishers[key]).join(', ')||'없음'
  const sources=sourceResults(news).map(s=>s.text).join(' / ')
  const same=view.last_poll===saved.observed_utc && news.status==='COVERED' &&
    saved.healthy_sources.length===Object.keys(news.sources).length &&
    saved.healthy_sources.every(key=>news.sources[key]==='OK')
  const interrupted=news.status==='NO_COVERAGE'
  const warning=view.status!=='CURRENT' || news.status!=='COVERED'
  const tally='총 '+count(saved.total)+'건 · 최초 관측 '+count(saved.new)+'건 · 제목 변경 '+count(saved.revised)+'건'
  return '<div class="journal-news'+(warning?' warning':'')+'">'+
    '<div class="row"><b>원장 뉴스'+(view.status==='CURRENT'?'':' · 과거 기록')+'</b>'+
    '<span>'+journalNewsStatus[news.status]+'</span></div>'+
    '<p>'+(same?'마지막 요청 및 저장 ':'마지막 요청 ')+stamp(view.last_poll)+(sources?'<br>'+sources:'')+
    (same?'<br>'+tally:'')+'</p>'+
    (interrupted?'<p>정상 출처가 있는 새 봉을 저장해야 연속 관측이 다시 시작됩니다.</p>':'')+
    (same?'':'<p>마지막 저장 '+stamp(saved.observed_utc)+'<br>저장 당시 정상 출처 '+healthy+'<br>'+tally+'</p>')+'</div>'
}

function reportJournalNews(observations) {
  const rows=Object.entries(observations).map(([venue,view])=>{
    const heading=venueLabel[venue]+' · '+logStatus[view.status]
    return '<div><b>'+heading+'</b>'+(journalNews(view)||'<p>검증된 뉴스 기록이 없습니다.</p>')+'</div>'
  })
  if (!rows.length) return ''
  return '<div id="report-journal-news"><h3>모의 원장 · 뉴스 관측</h3><div>'+rows.join('')+'</div>'+
    '<p>시장 뉴스와 별도로 수집합니다. 같은 봉의 재시도는 저장된 기사를 바꾸지 않습니다. 매매 판단에 사용하지 않습니다.</p></div>'
}

function validChartCoverage(view) {
  const coverage=view.chart_coverage, end=view.close_ms
  if (!coverage || view.status!=='CURRENT' || data.status!=='CURRENT' || data.source!=='BYBIT' ||
      end!==data.market.close_ms || !Number.isSafeInteger(end)) return false
  const {bars,recovered_close_ms:gaps}=coverage
  if (!Number.isSafeInteger(view.observations) || view.observations<1 ||
      !Number.isSafeInteger(view.backfilled) || view.backfilled<0 ||
      !Number.isInteger(bars) || bars<1 || bars!==Math.min(144,view.observations+view.backfilled) ||
      !Array.isArray(gaps) || gaps.length>view.backfilled || bars-gaps.length>view.observations ||
      !gaps.every((t,i)=>Number.isSafeInteger(t) && t%freshnessMs===0 && t<end &&
        t>end-bars*freshnessMs && (!i || gaps[i-1]<t))) return false
  // The independent two-hour strip must describe the same trailing closes.
  const recent=view.recent_closes
  return Array.isArray(recent) && recent.length===Math.min(24,bars) &&
    recent.every((r,i)=>r?.close_ms===end-(recent.length-1-i)*freshnessMs && r.direct===!gaps.includes(r.close_ms))
}

function visibleObservations(now=viewTime()) {
  const result={}
  for (const [key,entry] of Object.entries(data.observations||{})) {
    if (!(key in venueLabel)) continue
    let status=entry.status
    if (lost || checking) status=chartFault?'UNVERIFIED':lost?'OFFLINE':'PENDING'
    else if (status==='CURRENT' && !(now>=entry.close_ms && now<entry.close_ms+freshnessMs)) status='DELAYED'
    result[key]={...entry,status}
    if (status!=='CURRENT') delete result[key].chart_review
    if (!validPriceCheck(key,result[key],now)) {
      delete result[key].chart_check
      delete result[key].chart_reuse_blocker
    }
    if (key!=='bybit' || !validChartCoverage(result[key])) {
      delete result[key].chart_gaps
      delete result[key].chart_coverage
      delete result[key].chart_ballots
    }
  }
  return result
}

function recoveryNote(view) {
  const {incident:r,recovery}=view
  if (!r) return '<p>기록된 요청 실패가 없습니다.</p>'
  const stamp=value=>time(value,true,true)
  const last=r.failures>1 && recovery?'<br>마지막 실패 '+stamp(recovery.last_failure_utc)+' · '+pollReason(r.last_code):''
  const pending=r.recovery==='PENDING'
  const detail=pending?'복구 대기':(r.recovery==='SAME_SLOT'?'같은 봉에서 복구':'이후 봉에서 복구')+
    ' · '+number(r.elapsed_ms/1000,3)+'초 소요<br>'+stamp(r.next_success_utc)+' · '+(r.inserted?'새 봉 저장':'기존 봉 재확인')
  return '<p class="incident'+(pending?' pending':'')+'"><b>최근 장애 · 연속 '+count(r.failures)+'회 실패</b><br>'+
    '첫 실패 '+stamp(r.first_failure_utc)+' · '+pollReason(r.first_code)+last+'<br>'+detail+'</p>'
}

function backfillNote(view) {
  const summary=view.backfill_summary
  if (!summary?.ranges) return ''
  const {latest,longest}=summary
  const combined=latest.first_close_ms===longest.first_close_ms
  const interval=(label,row)=>{
    const start=time(row.first_close_ms)
    const end=row.bars>1?' ~ '+time(row.last_close_ms):''
    return '<p><b>'+label+' · '+count(row.bars)+'개 봉</b><br>마감 '+start+end+
      '<br>복구 확인 '+time(row.received_utc,true,true)+'</p>'
  }
  return '<div class="backfill-summary"><b>직접 관측 공백 · '+count(summary.ranges)+'개 구간</b>'+
    '<p>복구 봉 중 요청 실패 기록 있음 '+count(summary.with_failure)+'개 · 기록 없음 '+count(summary.without_failure)+'개</p>'+
    (combined?interval('최근 · 최장',latest):interval('최근',latest)+interval('최장',longest))+'</div>'
}

function forecastTiming(view) {
  const f=view.forecasts
  if (!f) return ''
  if (f.status!=='VERIFIED' || forecastReceipt(view).state==='invalid')
    return '<p>예측 기록 검산 실패 · 소요 시간 미제공</p>'
  const timing=f.forecast_timing
  if (!timing) return ''
  const {latest,tightest}=timing
  const seconds=us=>us>0 && us<1000?'0.001초 미만':number(us/1e6,3)+'초'
  const close=row=>row.signal_ms+300000
  const behind=close(latest)!==view.close_ms
  return '<div class="forecast-clock"><b>예측 기록 시간 · '+count(timing.samples)+'건</b>'+
    '<p>마지막 예측 기준 봉 마감 '+time(close(latest))+'<br>기록 시각 '+time(f.latest_record_utc,true,true)+'</p>'+
    (behind?'<p class="pending">최근 관측 봉의 예측 기록이 없습니다.</p>':'')+
    '<p>마감 → 수집 '+seconds(latest.close_to_observation_us)+'<br>수집 → 기록 '+seconds(latest.observation_to_issue_us)+
    '<br>마감 → 기록 '+seconds(latest.elapsed_us)+' · 95백분위 '+seconds(timing.p95_elapsed_us)+'</p>'+
    '<p>기록 기한까지 최소 여유 '+seconds(tightest.remaining_us)+'<br>'+time(close(tightest))+' 마감 봉 기준</p></div>'
}

function pollSummary(view) {
  if (!view?.checked) return '<p>검증된 관측 기록이 없습니다.</p>'
  const r=view.recovery
  const runs=r && r.total?'<p>장애 '+count(r.total)+'건 · 같은 봉 복구 '+count(r.same_slot)+'건 · 이후 봉 복구 '+
    count(r.later_slot)+'건'+(view.incident?.recovery==='PENDING'?' · 대기 1건':'')+'</p>':''
  return '<div class="poll-summary"><b>수집 기록 · '+$('zone').textContent+'</b>'+
    '<p>마지막 요청 '+time(view.last_poll,true,true)+'<br>요청 '+count(view.attempts)+'회 · 실패 '+count(view.failures)+'회'+
    (r?' · 기존 봉 재확인 '+count(r.duplicates)+'회':'')+'</p>'+runs+recoveryNote(view)+backfillNote(view)+forecastTiming(view)+'</div>'
}

function receiptSummary(view) {
  if (!view.forecasts || view.status!=='CURRENT') return ''
  const receipt=forecastReceipt(view)
  return '<p class="receipt-summary">'+time(view.close_ms)+' '+$('zone').textContent+' 마감 · '+receipt.label+
    '<br>원장 수집 '+receipt.collected+' · AI 기록 '+(receipt.stamp||'—')+'</p>'
}

function reportPolls(observations) {
  const rows=Object.entries(observations).map(([venue,v])=>
    '<article><b>'+venueLabel[venue]+' · '+logStatus[v.status]+'</b>'+
    receiptSummary(v)+
    (v.checked?'<p>직접 관측 '+count(v.observations)+'개 · 복구 봉 '+count(v.backfilled)+'개</p>'+coverageRuns(v,true):'')+pollSummary(v)+'</article>')
  return rows.length?'<div id="report-polls"><h3>모의 원장 · 수집 장애와 예측 기록</h3><div>'+rows.join('')+
    '</div><p>'+pollMethod+'</p></div>':''
}

const pollMethod='연속 실패는 한 건의 장애로 묶습니다. 기존 봉 재확인은 직접 관측 수를 늘리지 않습니다. 공백은 나중에 복구한 봉만 집계하며, 각 봉의 마감 후 5분간 요청 실패 기록을 확인합니다. 예측 시간은 검산된 기록만 집계하며 기록 기한은 봉 마감 5분 뒤입니다.'

const paperReason={
  CONFIRMED_LONG:'규칙 상승 합의', HOLD:'보유 유지', LONG_ONLY:'하락 의견 · 공매도 미지원',
  COOLDOWN:'청산 직후 재진입 제한', STOP:'손절 기준 도달', TAKE:'익절 기준 도달',
  TIME_LIMIT:'보유 기한 도달', OPPOSING_CONSENSUS:'하락 의견 합의', VOLATILITY_VETO:'변동성 한도 초과',
  DAILY_STOP:'일일 손실 한도 도달', DRAWDOWN_HALT:'최대 낙폭 한도 도달',
  NO_CONSENSUS:'방향 합의 부족', VOLUME_UNCONFIRMED:'거래량 확인 부족'
}
const executionStatus={FILLED:'체결',CAPACITY_REJECTED:'거래량 한도 초과',EXPOSURE_REJECTED:'노출 한도 초과'}
const paperSide={BUY:'매수',SELL:'청산'}
let selectedBook='bybit', bookKey

function ledgerAlert(book) {
  if (!book) return ''
  const reasons=[]
  if (book.guard) reasons.push(paperReason[book.guard])
  if (book.pending==='SELL') {
    reasons.push('청산 대기')
    if (book.reason!==book.guard) reasons.push(paperReason[book.reason])
    if (book.entry?.rejected_exits) reasons.push('청산 거절 '+count(book.entry.rejected_exits)+'회')
  }
  return reasons.join(' · ')
}

function paperDecision(book) {
  const pending=book.pending?paperSide[book.pending]+' 대기':'추가 동작 없음'
  return pending+' · '+paperReason[book.reason]
}

function signalTiming(event) {
  const lag=event.signal_lag_us
  if (lag==null) return event.signal_recovered?'판단 봉 복구 · 직접 관측 시각 없음':'판단 봉 관측 시각 미확인'
  if (!lag) return '시가와 같은 시각'
  return '시가보다 '+(lag<1000?'1밀리초 미만':'약 '+number(lag/1e6,3)+'초')+' 늦음'
}

function receiptTimes(timing) {
  if (!timing) return ''
  const stamp=value=>time(value,true,true)+' '+$('zone').textContent
  const signal=timing.signal_observed_utc?'판단 봉 수집 '+stamp(timing.signal_observed_utc)+'<br>':''
  const price=timing.price_observed_utc?'가격 봉 수집 '+stamp(timing.price_observed_utc):
    timing.price_recovered?'가격 봉 복구 · 직접 관측 시각 없음':'가격 봉 관측 시각 미확인'
  return '<span class="receipt-times">'+signal+signalTiming(timing)+'<br>'+price+'</span>'
}

function fillLeg(title,ms,open,price,timing) {
  return '<div class="fill-leg"><b>'+title+' · '+time(ms)+' '+$('zone').textContent+'</b>'+
    '<p>시가 '+number(open,4)+' · 모의 체결가 '+number(price,4)+' USDT</p>'+receiptTimes(timing)+'</div>'
}

function exitReview(position,reason,result) {
  const r=position?.exit_review
  if (!r) return ''
  const pending=r.exit_cost==null
  const row=(label,value)=>'<div><dt>'+label+'</dt><dd>'+value+'</dd></div>'
  const source=r.recovered?'복구 봉':'직접 관측'
  const retry=position.rejected_exits?' · 거절 '+count(position.rejected_exits)+'회':''
  return '<div class="exit-review'+(pending?' awaiting':'')+'">'+
    '<b>'+(pending?'모의 청산 대기':'모의 청산 완료')+' · '+paperReason[reason]+retry+'</b>'+
    '<p>최초 판단 '+time(r.close_ms)+' '+$('zone').textContent+' 마감 · '+source+'<br>'+
    '판단 종가 '+number(r.close,4)+' USDT</p><dl>'+
    row('판단 시 미실현 손익',money(r.unrealized))+
    row(pending?'최근 종가까지 변동':'체결 봉 시가까지 변동',money(r.price_move))+
    row('청산 비용',pending?'미확정':'−'+number(r.exit_cost,4))+
    row(pending?'검산 시 미실현 손익':'실현 손익',money(result))+'</dl>'+
    '<small>USDT · 진입 비용 반영. '+(pending?'체결 전으로 실현 손익에서 제외합니다.':
      '청산 비용은 수수료, 스프레드, 슬리피지를 포함합니다.')+'</small></div>'
}

function entryReview(f,stamp) {
  if (!f || stamp==null) return ''
  const r=f.status==='VERIFIED'?f.entry_reviews?.find(item=>item.close_ms===stamp):null
  const zone=$('zone').textContent
  const header='<div class="entry-review"><b>규칙 매수 판단 · '+time(stamp)+' '+zone+'</b>'
  if (r?.status!=='VERIFIED') {
    const missing={RECOVERED:'복구 봉 · 직접 관측한 AI 기록 없음',MISSING:'해당 봉의 AI 기록 없음',
      AWAITING_RECORD:'검산 당시 AI 기록 대기'}
    return header+'<small>'+(missing[r?.status]||'AI 기록 검증 불가')+'</small></div>'
  }
  const ballots=['ATLAS','ORBIT','ECHO'].map(name=>{
    const vote=r.vote_details?.[name]
    const heading='<span>'+name+' '+decision[r.votes[name]]+'</span>'
    if (!vote) return heading
    return '<div>'+heading+'<small>'+reason[vote.reason]+'</small><small>'+
      (vote.probabilities?probabilityText(vote.probabilities):'확률 없음')+'</small></div>'
  }).join('')
  const outcome=f.entry_assessments?.find(item=>item.close_ms===stamp)
  const guide=r.vote_details?'<small>방향 투표 기준은 확률 50% 이상, 2위와의 차이 10%p 이상입니다. '+
    '확률은 30분 가격 변화에 대한 모델 추정치이며 반올림해 표시합니다.</small>':''
  const constraint=r.excluded?' · 당시 모델로 상승 합의 불가':''
  const lag=signalTiming({signal_lag_us:r.lag_us})
  return header+'<p>AI '+decision[r.decision]+' · '+reason[r.reason]+constraint+'</p>'+
    '<div class="entry-votes">'+ballots+'</div>'+guide+
    '<small>AI 기록 '+time(r.recorded_utc,true,true)+' '+zone+' · '+
    '<time datetime="PT'+(r.lag_us/1e6).toFixed(6)+'S">가정 '+lag+'</time>'+
    '<br>모의 매수는 규칙으로만 결정했습니다.</small>'+
    (outcome?proposalAssessment(outcome,zone,'매수 제안 · 30분 가격 변화'):'')+'</div>'
}

function currentEntryReview(view) {
  const book=view.ledger
  return entryReview(view.forecasts,book.pending==='BUY'?view.close_ms:book.entry?.open_ms)
}

function tradeLegs(t,forecasts) {
  return '<div class="trade-legs">'+fillLeg('진입',t.entry_ms,t.entry_open,t.entry_price,t.entry_timing)+
    fillLeg('청산',t.exit_ms,t.exit_open,t.exit_price,t.exit_timing)+'</div>'+entryReview(forecasts,t.entry_ms)+exitReview(t,t.reason,t.net_pnl)
}

function ledgerEvents(book,forecasts) {
  if (!book.recent.length) return '<p>검산한 구간에 모의 체결 시도가 없습니다.</p>'
  return '<p class="fill-note">다음 봉 시가를 가정한 모의 기록입니다. 판단 봉을 확인한 뒤 이 가격에 체결할 수 있었는지는 검증되지 않았습니다.</p><ol>'+book.recent.map(event=>{
    const recovered=[event.signal_recovered?'판단 봉':'',event.price_recovered?'체결 시도 봉':''].filter(Boolean)
    const source=recovered.length?recovered.join('·')+' 복구':'직접 관측'
    const cost=event.fee==null?'체결 없음':number(event.price)+' USDT × '+number(event.quantity,6)+' BTC · 수수료 '+number(event.fee,4)+' USDT'
    const rejected=event.side==='BUY' && event.status!=='FILLED'?entryReview(forecasts,event.open_ms):''
    return '<li><div><b>'+paperSide[event.side]+' · '+executionStatus[event.status]+'</b><p>'+paperReason[event.reason]+'</p>'+rejected+'</div>'+
      '<div><small>'+time(event.open_ms)+' 시가 가정 · '+source+'</small><p>'+cost+'</p>'+receiptTimes(event)+'</div></li>'
  }).join('')+'</ol>'
}

const money=v=>(v>0?'+':'')+number(v,4)
const tradeCosts=t=>t.fees+t.spread_cost+t.slippage_cost
const selectedExit=new Map()

const ruleScopes={followed:'후속 7봉 직접 관측',strict:'분석 55봉까지 직접 관측',half_hour:'정각·30분 판단만'}
const ruleNames=[...Object.keys(role),'COMMANDER']

function verifiedDirections(view) {
  const d=view?.rule_direction
  if (!d) return null
  const size=n=>Number.isSafeInteger(n) && n>=0
  if (d.end_ms!==view.close_ms || d.observed!==view.observations || d.used_for_book!==false ||
      ![d.end_ms,d.observed,d.pending,d.gaps].every(size) || d.end_ms>8640000000000000 ||
      d.pending>7 || d.end_ms%300000 || d.followed?.count+d.pending+d.gaps!==d.observed) return null
  // One score consumes a signal and seven later receipts. Strict also
  // requires 54 earlier ones. Grid signals start at least six bars apart.
  if (d.followed.count>Math.max(0,d.observed-7) ||
      d.strict?.count>Math.max(0,d.observed-61) ||
      d.half_hour?.count>Math.max(0,Math.floor((d.observed-2)/6))) return null
  for (const key of Object.keys(ruleScopes)) {
    const sample=d[key]
    if (!size(sample?.count) || sample.count>d.followed.count) return null
    for (const name of ruleNames) {
      const row=sample.agents?.[name]
      if (!row || ![row.hits,row.misses,row.long,row.short,row.wait].every(size) ||
          row.long+row.short+row.wait!==sample.count || row.hits+row.misses!==row.long+row.short ||
          ((name==='QUANT'||name==='APEX') && row.wait!==sample.count)) return null
      const all=d.followed.agents[name]
      if (['long','short','wait','hits','misses'].some(field=>row[field]>all[field])) return null
      const m=row.last_miss
      if (!row.misses && m===null) continue
      if (!row.misses || !size(m?.close_ms) || m.close_ms>all.last_miss.close_ms || m.close_ms%300000 || m.close_ms+2100000>d.end_ms ||
          (key==='half_hour' && m.close_ms%1800000) ||
          ![m.open,m.close].every(n=>Number.isFinite(n) && n>0) ||
          !(m.direction==='LONG' && row.long && m.close<=m.open ||
            m.direction==='SHORT' && row.short && m.close>=m.open)) return null
    }
  }
  return d
}

function directionRows(sample,detail) {
  if (!sample.count) return '<p>조건을 충족하는 평가 구간이 없습니다. 관측 상태와 누락 건수를 확인하세요.</p>'
  const mistakes=[]
  const rows=ruleNames.map(name=>{
    const a=sample.agents[name], n=a.long+a.short, m=a.last_miss
    if (m && detail) mistakes.push('<li><b>'+name+' · '+decision[m.direction]+'</b> · '+time(m.close_ms)+' 판단<br>'+
      time(m.close_ms+300000)+' ~ '+time(m.close_ms+2100000)+'<br>'+
      number(m.open)+' → '+number(m.close)+' USDT</li>')
    const ratio=n?count(a.hits)+' / '+count(n):'—'
    const label={QUANT:'기권',APEX:'위험 검토',COMMANDER:'최종 판단'}[name]||role[name]
    return '<tr><th scope="row">'+name+'<small>'+label+'</small></th><td>'+ratio+'</td><td>'+count(a.misses)+'</td><td>'+count(a.wait)+'</td></tr>'
  }).join('')
  return '<table class="rule-table"><thead><tr><th>담당자</th><th>적중 / 방향</th><th>오판</th><th>무방향</th></tr></thead><tbody>'+rows+
    '</tbody></table>'+(mistakes.length?'<details><summary>담당자별 최근 오판 · '+$('zone').textContent+
      '</summary><ul>'+mistakes.join('')+'</ul></details>':'')
}

function directionCounts(d) {
  return '직접 관측 '+count(d.observed)+'건 · 후속 봉 누락 '+count(d.gaps)+'건 · 평가 대기 '+count(d.pending)+'건'
}

function showRuleDirections(view,current) {
  const panel=$('rule-direction'), picker=$('rule-scope'), content=$('rule-results')
  const same=panel.dataset.venue===selectedBook
  const details=same && content.querySelector('details[open]')
  if (!same) picker.value='followed'
  panel.dataset.venue=selectedBook
  panel.hidden=!view?.ledger
  picker.onchange=null
  content.replaceChildren()
  const d=verifiedDirections(view)
  picker.hidden=!d
  $('rule-coverage').textContent=d?(current?'':'이전 검산 기록 · ')+directionCounts(d):
    '방향 평가 자료를 확인할 수 없습니다. 모의 원장을 새로고침해 주세요.'
  if (!d) return
  function render(restore) {
    const key=picker.value, sample=d[key]
    const note={followed:'가까운 판단은 평가 기간이 겹칩니다.',
      strict:'분석에 쓴 55개 봉 중 보충한 봉이나 초기 준비 자료가 있으면 제외합니다.',
      half_hour:'평가 기간이 겹치지 않도록 매시 정각과 30분에 마감한 판단만 비교합니다.'}[key]
    content.innerHTML='<p><b>'+count(sample.count)+'건 평가</b> · '+note+'</p>'+directionRows(sample,true)
    if (restore && content.querySelector('details')) content.querySelector('details').open=true
  }
  picker.onchange=()=>render(false)
  render(details)
}

function reportDirections(observations) {
  const rows=[]
  for (const [venue,view] of Object.entries(observations)) {
    const d=verifiedDirections(view)
    if (!d || !view.ledger) continue
    rows.push('<article><p><b>'+venueLabel[venue]+' · '+logStatus[view.status]+' · '+time(d.end_ms)+' '+$('zone').textContent+
      ' 마감</b><br>'+directionCounts(d)+'</p><p>후속 7봉 직접 관측 '+count(d.followed.count)+'건 평가 · 분석 55봉까지 직접 관측 '+
      count(d.strict.count)+'건 · 정각과 30분 판단 '+count(d.half_hour.count)+'건</p>'+directionRows(d.followed,false)+'</article>')
  }
  return rows.length?'<div id="report-directions"><h3>7인 규칙 · 30분 방향 평가</h3><p>'+$('rule-method').textContent+
    ' 표는 후속 7봉을 모두 관측한 판단 기준이며 평가 기간은 겹칠 수 있습니다.</p>'+rows.join('')+'</div>':''
}

function exitBreakdown(closed) {
  const groups=closed.by_exit
  if (!groups?.length) return ''
  const rows=groups.map(row=>{
    const flat=row.closed_trades-row.net_wins-row.net_losses
    const label=row.recovered?'복구 봉 포함':'직접 관측'
    const costHits=row.wins_erased_by_costs?' · 비용 반영 후 이익 소멸 '+count(row.wins_erased_by_costs)+'건':''
    return '<li><div><b>'+paperReason[row.reason]+'</b><span>'+label+'</span></div>'+
      '<div><span>'+count(row.closed_trades)+'건 · 이익 '+count(row.net_wins)+' · 손실 '+count(row.net_losses)+
      (flat?' · 보합 '+count(flat):'')+'</span><strong class="'+tone(row.net_pnl)+'">'+money(row.net_pnl)+' USDT</strong></div>'+
      '<small>비용 전 '+money(row.gross_pnl)+' · 왕복 비용 '+number(tradeCosts(row),4)+costHits+'</small></li>'
  })
  return '<ul class="exit-groups">'+rows.join('')+'</ul>'+
    '<p class="exit-guide">진입 판단부터 청산까지 보충한 봉이 하나라도 있으면 따로 묶습니다. '+
    '손익은 수수료·스프레드·슬리피지를 뺀 값입니다. 청산 사유만으로 손익의 원인을 단정할 수 없습니다.</p>'
}

function closedTrades(closed,current,forecasts) {
  const select=$('closed-select'), summary=$('closed-summary'), detail=$('closed-detail')
  const rows=closed?.recent||[], total=closed?.totals
  const expanded=summary.querySelector('details[open]')?.dataset.venue===selectedBook
  const tz=$('zone').textContent
  select.onchange=null
  select.replaceChildren()
  select.hidden=rows.length<2
  detail.replaceChildren()
  summary.replaceChildren()
  if (!closed) return
  const prefix=current?'':'이전 검산 기록 · '
  if (!rows.length) {
    summary.innerHTML='<p>'+prefix+'청산이 완료된 거래가 없습니다. 보유 중인 거래와 체결 거절은 실현 손익에 포함되지 않습니다.</p>'
    return
  }
  summary.innerHTML='<p>'+prefix+'전체 청산 '+count(total.closed_trades)+'건 · 복구 봉 포함 '+count(closed.with_recovery)+'건 · USDT</p>'+
    stats([['비용 전 손익',money(total.gross_pnl)],['왕복 비용',number(tradeCosts(total),4)],
      ['실현 손익',money(total.net_pnl)],['비용으로 이익 소멸',count(total.wins_erased_by_costs)+'건']])
  if (closed.by_exit?.length) {
    const breakdown=document.createElement('details')
    breakdown.open=expanded
    breakdown.dataset.venue=selectedBook
    breakdown.innerHTML='<summary>전체 기간 · 청산 사유별 손익</summary>'+exitBreakdown(closed)
    summary.append(breakdown)
  }
  select.add(new Option('가장 최근 청산',''))
  for (const item of rows) select.add(new Option(time(item.exit_ms)+' '+tz,String(item.exit_ms)))
  function show(stamp) {
    const t=stamp?rows.find(r=>String(r.exit_ms)===stamp):rows[0]
    select.value=stamp
    if (!t) {
      select.hidden=false
      detail.innerHTML='<p>선택한 거래가 최근 8건에서 벗어났습니다. 다른 청산을 선택하세요.</p>'
      return
    }
    const source=t.recovered_bars?'진입 판단부터 청산까지 복구 봉 '+count(t.recovered_bars)+'개 포함':'진입 판단부터 청산까지 직접 관측'
    detail.innerHTML='<article><div class="row"><b>'+paperReason[t.reason]+' · '+count(t.held_bars*5)+'분 보유</b>'+
      '<strong class="'+tone(t.net_pnl)+'">'+money(t.net_pnl)+' USDT</strong></div>'+
      tradeLegs(t,forecasts)+
      '<p>'+number(t.quantity,6)+' BTC · 청산 거절 '+count(t.rejected_exits)+'회 · '+source+'</p>'+
      '<p>비용 전 손익 '+money(t.gross_pnl)+' − 왕복 비용 '+number(tradeCosts(t),4)+' = 실현 손익 '+money(t.net_pnl)+' USDT</p>'+
      '<p>수수료 '+number(t.fees,4)+' · 스프레드 '+number(t.spread_cost,4)+' · 슬리피지 '+number(t.slippage_cost,4)+' USDT</p></article>'+
      '<p>최근 청산 8건까지 표시합니다. 비용 전 손익은 두 시가의 차이에 수량을 곱한 값입니다. 스프레드와 슬리피지는 모의 체결가에 이미 반영됩니다. 다음 봉 시가 체결은 가정이며 표시값은 반올림했습니다.</p>'
  }
  select.onchange=()=>{
    selectedExit.set(selectedBook,select.value)
    show(select.value)
  }
  show(selectedExit.get(selectedBook)||'')
}

function reportClosedTrades(observations) {
  const lines=[]
  for (const [venue,view] of Object.entries(observations)) {
    const trades=view.ledger?.closed
    if (!trades?.totals.closed_trades) continue
    const t=trades.totals
    const latest=trades.recent[0]
    lines.push('<article><p><b>'+venueLabel[venue]+' · '+logStatus[view.status]+' · '+time(view.close_ms)+' '+$('zone').textContent+' 마감</b><br>'+
      '청산 '+count(t.closed_trades)+'건 · 복구 봉 포함 '+count(trades.with_recovery)+'건 · 비용 전 손익 '+money(t.gross_pnl)+
      ' · 왕복 비용 '+number(tradeCosts(t),4)+' · 실현 손익 '+money(t.net_pnl)+' USDT</p>'+
      exitBreakdown(trades)+'<b>최근 청산 1건 · '+money(latest.net_pnl)+' USDT</b>'+tradeLegs(latest,view.forecasts)+'</article>')
  }
  return lines.length?'<div id="report-closed"><h3>모의 원장 · 청산 손익</h3>'+lines.join('')+
    '<p>다음 봉 시가를 가정한 규칙 기반 모의 결과입니다. 보유 중인 거래는 제외했습니다. 수집 시각은 해당 봉의 마감 후이며 실제 체결 가능성을 입증하지 않습니다.</p></div>':''
}

const stopLabel=stopped=>stopped?'중단 유지':'미작동'
const riskDay=levels=>new Date(levels.day_start_ms).toISOString().slice(0,10)+' UTC'

function reportRisk(observations) {
  const rows=Object.entries(observations).map(([venue,view])=>{
    const book=view.ledger, levels=book?.levels
    const title='<div class="row"><b>'+venueLabel[venue]+'</b><span>'+logStatus[view.status]+'</span></div>'
    if (!levels) return '<article>'+title+'<p>검증된 한도 자료가 없습니다.</p></article>'
    const limit=(name,stopped,floor)=>'<div class="risk-limit"><div class="row"><b>'+name+'</b>'+
      '<span class="'+(stopped?'warning':'')+'">'+stopLabel(stopped)+'</span></div>'+
      '중단 기준 '+number(floor)+' · 차이 '+money(book.equity-floor)+'</div>'
    const position=book.entry?'보유 '+number(book.quantity,6)+' BTC':'미보유'
    const historical=view.status!=='CURRENT'
    return '<article>'+title+
      '<small>'+time(view.close_ms)+' '+$('zone').textContent+' 마감'+(historical?' · 이전 검산 기록':'')+'</small>'+
      '<p class="paper-decision'+(ledgerAlert(book)?' warning':'')+'">'+position+'<br>'+paperDecision(book)+'</p>'+
      '<p>평가 자산 '+number(book.equity)+' · 미실현 손익 '+money(book.costs.unrealized)+'<br>'+
      '일일 손익 '+money(levels.day_pnl)+' · 현재 낙폭 '+number(levels.current_drawdown_pct,4)+'%</p>'+
      limit('일일 손실 · '+riskDay(levels),levels.daily_stopped,levels.daily_floor)+
      limit('누적 낙폭',levels.drawdown_halted,levels.drawdown_floor)+currentEntryReview(view)+exitLevels(book)+'</article>'
  })
  if (!rows.length) return ''
  return '<div id="report-risk"><h3>모의 원장 · 보유 및 손실 한도</h3><div>'+rows.join('')+'</div>'+
    '<p>금액은 USDT 기준입니다. 차이는 평가 자산에서 중단 기준을 뺀 값입니다. 자산이 회복돼도 일일 중단은 다음 UTC 날짜의 첫 봉까지, 낙폭 중단은 운용 종료까지 유지됩니다. 대기 중인 거래는 체결 전입니다. 진입은 다음 봉 시가를 가정하며 실제 체결 가능성은 검증되지 않았습니다.</p></div>'
}

function riskLevels(book,current) {
  const l=book.levels
  if (!l) return '<p>검산된 한도 자료가 없습니다.</p>'
  const row=(title,stopped,reference,amount,metric,value,floor)=>
    '<article><div class="row"><b>'+title+'</b><span class="'+(stopped?'warning':'')+'">'+
      stopLabel(stopped)+'</span></div>'+
    stats([[reference,number(amount)],[metric,value],['중단 기준',number(floor)],['기준과 차이',money(book.equity-floor)]])+'</article>'
  return '<div class="row"><h2>손실 한도 점검</h2><small>'+(current?'최근 마감':'이전 검산 기록')+' · USDT</small></div>'+
    row('일일 손실 · '+riskDay(l),l.daily_stopped,'시작 자산',l.day_open,'일일 손익',money(l.day_pnl),l.daily_floor)+
    row('누적 낙폭',l.drawdown_halted,'최고 평가 자산',l.peak,'마감 시 낙폭',number(l.current_drawdown_pct,4)+'%',l.drawdown_floor)+
    '<p>차이는 평가 자산에서 중단 기준을 뺀 값입니다. 중단 후 자산이 회복돼도 일일 제한은 다음 UTC 날짜의 첫 봉까지, 낙폭 제한은 이 모의 운용이 끝날 때까지 유지됩니다.</p>'
}

function exitLevels(book) {
  const p=book.levels?.protection
  if (!p) return ''
  const entry=book.entry
  const evidence=entry?.rejected_exits==null?'':'<p>진입 판단부터 복구 봉 '+count(entry.recovered_bars)+
    '개 · 청산 거절 '+count(entry.rejected_exits)+'회</p>'
  const leg=entry?.timing?fillLeg('진입',entry.open_ms,entry.reference_price,entry.price,entry.timing):''
  return leg+exitReview(entry,book.reason,book.costs.unrealized)+'<div class="exit-levels"><b>보유분 청산 기준</b>'+
    evidence+
    '<p>손절 종가 '+number(p.stop_close,4)+' · 익절 종가 '+number(p.take_close,4)+' USDT</p>'+
    '<p>보유 기한 '+time(p.limit_close_ms)+' '+$('zone').textContent+' 마감 · 다음 봉 체결은 보장되지 않습니다.</p></div>'
}

let delayCost='base'
const delayFailures={LOW_SAMPLE:'청산 표본 부족',NONPOSITIVE_RESULT:'수익 기준 미달',RISK_HALT:'낙폭 중단',
  OPEN_EXPOSURE:'미청산 보유',REJECTED_FILL:'체결 거절',PENDING_ACTION:'체결 대기',ACTIVE_GUARD:'한도 작동',
  NO_INCREMENTAL_RETURN:'모델 개선 효과 미확인'}
const delayNotes=run=>run.failures.map(key=>delayFailures[key]||'추가 확인 필요').join(' · ')
const delayScreen=d=>(d.screen==='BLOCKED'?'성과 판단 보류':'추가 검토 필요')+
  ' · 청산 표본 기준은 조건별 '+count(d.minimum_closed_trades)+'건입니다.'
const delayMethod='판단 봉 마감 5분 뒤의 시가를 가정합니다. 두 조건 모두 진입 전에 예측 기록이 필요합니다. 모델 확인 조건은 상승 합의가 있어야 진입합니다. 기본 원장은 바뀌지 않습니다.'
const delaySources='진입 판단부터 청산까지 모든 봉을 직접 관측했는지 확인합니다. 체결가 복구는 매수나 청산에 복구한 봉의 시가를 쓴 거래입니다. 중간 공백은 두 체결가는 직접 관측했지만 그 외에 누락된 봉이 있는 거래입니다. 거래당 한 번만 집계합니다.'
const delayFootnote='금액은 USDT 기준입니다. 판단 종가 차이는 진입 판단부터 첫 청산 판단까지의 종가 변화에 수량을 곱한 값입니다. 대기와 재시도는 그동안의 가격 변화를 반영합니다. 청산한 거래의 수수료·스프레드·슬리피지는 실현 손익에 포함됐습니다. 이 차이만으로 모델의 효과를 판단할 수 없습니다.'

function delayCoverage(d) {
  return '<p>최초 판단 봉 마감 '+time(d.first_signal_ms+300000)+' · 검산 '+time(d.checked)+' '+$('zone').textContent+
    ' · '+count(d.bars)+'개 봉 · 예측 '+count(d.recorded)+'건</p>'+
    '<p>관측 공백 '+count(d.market_gaps)+'개 · 예측 누락 '+count(d.missing_records)+'건 · 검산 당시 기록 대기 '+count(d.awaiting_record)+'건</p>'
}

function delayBreakdown(pair,label,report=false) {
  const {rules,reviewed,control_outcomes:outcomes}=pair
  const row=(title,value,cls='')=>'<tr class="'+cls+'"><th scope="row">'+title+'</th><td>'+value(rules)+'</td><td>'+value(reviewed)+'</td></tr>'
  const part=key=>run=>run.closed?money(run.closed_parts[key]):'—'
  const costs=({fees,spread,slippage})=>fees+spread+slippage
  const settled=rules.closed || reviewed.closed
  const extra=report?row('진입 후보',r=>count(r.candidates)+'건')+
    row('모델 보류',r=>r===rules?'—':count(r.vetoes)+'건')+
    row('미실현 손익',r=>money(r.unrealized))+row('최대 낙폭',r=>number(r.drawdown_pct,4)+'%'):''
  const parts=settled?row('판단 종가 차이',part('signal_move'))+row('진입 대기',part('entry_wait'))+
    row('청산 대기',part('exit_wait'))+row('청산 재시도',part('retry_move'))+
    row('왕복 비용 차감',r=>r.closed?money(-costs(r.closed_parts)):'—'):''
  const source=(title,key)=>row(title,run=>{
    const group=run.closed_coverage[key]
    return '<span>'+count(group.closed)+'건</span> <span>'+(group.closed?money(group.realized_pnl):'—')+'</span>'
  })
  const coverage=settled?'<tbody class="delay-sources"><tr><th colspan="3" scope="rowgroup">관측 상태별 청산 건수와 실현 손익 (USDT)</th></tr>'+
    source('전체 직접 관측','direct')+source('중간 공백','other_gap')+source('체결가 복구','recovered_fill')+'</tbody>':''
  const table='<table><caption>'+label+' · 청산 손익 분석</caption><thead><tr><th scope="col">항목</th>'+
    '<th scope="col">규칙만</th><th scope="col">모델 확인</th></tr></thead><tbody>'+extra+
    row('청산',r=>count(r.closed)+'건')+row('공백 포함',r=>count(r.closed_with_gaps)+'건')+
    parts+row('실현 손익',r=>money(r.realized),'delay-net')+'</tbody>'+coverage+'</table>'
  const empty=!settled?'두 조건 모두 청산 기록이 없습니다.':!reviewed.closed?'모델 확인 조건의 청산 기록이 없습니다.':
    !rules.closed?'규칙만 적용한 조건의 청산 기록이 없습니다.':''
  const note=empty?'<p class="delay-flag">'+empty+' 차이를 성과 개선으로 해석할 수 없습니다.</p>':''
  const difference='<div class="delay-difference"><b>모델 확인 − 규칙만</b><br>실현 손익 차이 '+money(pair.realized_increment_usdt)+
    ' USDT<br>미실현 포함 수익률 차이 '+money(pair.increment_pct_points)+'%p'+note+'</div>'
  const outcome=(title,group)=>title+' '+count(group.closed)+'건'+(group.closed?' ('+money(group.realized_pnl)+')':'')
  const split=rules.closed?'<p>규칙 청산을 진입 당시 모델 판단별로 구분한 결과입니다. '+
    [outcome('상승 합의',outcomes.confirmed),outcome('보류',outcomes.vetoed),outcome('관측 공백',outcomes.gap)].join(' · ')+
    '. 공백이 있는 거래는 따로 집계했습니다.</p>':''
  const flags=report?[['규칙만',rules],['모델 확인',reviewed]].map(([name,r])=>
    r.failures.length?'<p class="delay-flag">'+name+' · '+delayNotes(r)+'</p>':'').join(''):''
  return '<div class="delay-breakdown">'+table+difference+split+flags+'</div>'
}

function closedCostComparison(d) {
  const {base,double_cost:stress}=d.scenarios
  const rounded=v=>Math.abs(v)<.00005?0:v
  const amount=v=>money(rounded(v))
  function column(label,run) {
    const gaps=run.closed_with_gaps?' · 공백 '+count(run.closed_with_gaps)+'건':''
    return '<div><dt>'+label+'</dt><dd class="'+tone(rounded(run.realized))+'">'+
      (run.closed?amount(run.realized):'—')+'<small>청산 '+count(run.closed)+'건'+gaps+'</small></dd></div>'
  }
  function book(key,title) {
    const a=base[key], b=stress[key]
    if (!a.closed && !b.closed) return ''
    const change=d.closed_cost_change?.[key]
    const first=rounded(a.realized), last=rounded(b.realized)
    const flip=change && first*last<0?(first>0?'이익 → 손실':'손실 → 이익'):''
    const details=change?'<div class="cost-factors"><span>비용 전 손익 변화 <b>'+amount(change.gross)+
      '</b></span><span>왕복 비용 변화 <b>'+amount(change.costs)+'</b></span></div>':
      '<div>두 조건 모두 청산한 기록이 있어야 차이를 계산합니다.</div>'
    return '<div class="cost-book"><div class="row"><b>'+title+'</b>'+
      (flip?'<strong>'+flip+'</strong>':'')+'</div><dl>'+column('기본 비용',a)+column('비용 2배',b)+
      '<div><dt>손익 변화</dt><dd>'+(change?amount(change.realized):'—')+'</dd></div></dl>'+details+'</div>'
  }
  const books=book('rules','규칙만 적용')+book('reviewed','모델 확인 추가')
  if (!books) return ''
  return '<div class="closed-costs"><b>비용에 따른 실현 손익 · USDT</b><div class="cost-books">'+books+'</div>'+
    '<div>기본 대비 손익 변화는 비용 전 손익 변화에서 왕복 비용 변화를 뺀 값입니다. '+
    '미청산 비용은 제외하며 체결 시점과 수량은 조건마다 다를 수 있습니다.</div></div>'
}

function reportDelayed(observations) {
  const sections=[]
  let hasTrades=false
  for (const [venue,view] of Object.entries(observations)) {
    const d=view.delayed
    if (!d) continue
    const title='<b>'+venueLabel[venue]+' · '+logStatus[view.status]+'</b>'
    if (d.status!=='VERIFIED') {
      sections.push('<article>'+title+'<p>예측 기록 검산 실패 · 비교 수치 미제공</p></article>')
      continue
    }
    if (Object.values(d.scenarios).some(pair=>pair.rules.closed||pair.reviewed.closed)) hasTrades=true
    sections.push('<article>'+title+'<p class="delay-flag">'+delayScreen(d)+'</p>'+delayCoverage(d)+closedCostComparison(d)+
      '<div class="delay-tables">'+delayBreakdown(d.scenarios.base,'기본 비용',true)+
      delayBreakdown(d.scenarios.double_cost,'비용 2배',true)+'</div></article>')
  }
  if (!sections.length) return ''
  // Keep the method and footnote with their adjacent tables when printed.
  sections[0]='<h3>모의 원장 · 지연 체결 비교</h3><p>'+delayMethod+'</p>'+sections[0]
  sections[sections.length-1]+=(hasTrades?'<p>'+delaySources+'</p>':'')+'<p>'+delayFootnote+'</p>'
  return '<div id="report-delayed">'+sections.map(block=>'<div>'+block+'</div>').join('')+'</div>'
}

function delayedResults(d,current) {
  $('delayed').hidden=!d
  const result=$('delay-results')
  const status=$('delay-status')
  const verified=d?.status==='VERIFIED'
  $('delay-cost').hidden=!verified
  if (!verified) {
    result.replaceChildren()
    status.textContent=d?'예측 기록을 검산할 수 없어 비교를 보류했습니다.':''
    return
  }
  const pair=d.scenarios[delayCost]
  status.textContent=(current?'':'이전 검산 기록 · ')+delayScreen(d)
  function card(title,run,review) {
    const notes=delayNotes(run)
    return '<article><div class="row"><b>'+title+'</b><span>청산 '+run.closed+'건</span></div>'+
      stats([['실현 손익',number(run.realized,4)],['미실현 손익',number(run.unrealized,4)],
        ['누적 비용',number(run.costs,4)],['최대 낙폭',number(run.drawdown_pct,4)+'%']])+
      '<p>진입 후보 '+run.candidates+'건'+(review?' · 모델 보류 '+run.vetoes+'건':'')+
      ' · 예측 미기록으로 제외 '+run.unrecorded_candidates+'건'+
      ' · 복구 봉 체결 시도 '+run.recovered+'건</p>'+
      (notes?'<small>'+notes+'</small>':'')+'</article>'
  }
  result.innerHTML='<p>'+delayMethod+'</p>'+closedCostComparison(d)+
    '<div class="delay-grid">'+card('규칙만 적용',pair.rules,false)+card('모델 확인 추가',pair.reviewed,true)+'</div>'+
    delayBreakdown(pair,delayCost==='base'?'기본 비용':'비용 2배')+delayCoverage(d)+
    (pair.rules.closed||pair.reviewed.closed?'<p>'+delaySources+'</p>':'')+'<p>'+delayFootnote+'</p>'
}

function consensusSummary(f,label) {
  if (f?.status!=='VERIFIED'||!f.consensus) return ''
  const {LONG,SHORT,WAIT}=f.consensus
  const held=WAIT.NO_CONSENSUS+WAIT.VOLUME_UNCONFIRMED+WAIT.VOLATILITY_VETO
  const total=LONG.proposed+SHORT.proposed
  const header='<b>'+label+' <span>· 전체 기록 '+count(f.recorded)+'건</span></b>'+
    '<p>규칙 관망 '+count(held)+'건 · 방향 제안 '+count(total)+'건</p>'
  const detail=held?'<p>관망 사유 <span>· 합의 부족 '+count(WAIT.NO_CONSENSUS)+'</span> <span>· 거래량 미확인 '+
    count(WAIT.VOLUME_UNCONFIRMED)+'</span> <span>· 변동성 차단 '+count(WAIT.VOLATILITY_VETO)+'</span></p>':''
  const row=(name,key)=>'<tr><th scope="row">'+name+'</th><td>'+count(LONG[key])+'</td><td>'+count(SHORT[key])+'</td></tr>'
  const table='<table aria-label="방향별 AI 검토 결과"><thead><tr><th scope="col">AI 검토 결과</th>'+
    '<th scope="col">상승</th><th scope="col">하락</th></tr></thead><tbody>'+
    row('규칙 제안','proposed')+row('AI 동의','CONFIRMED')+row('찬성 2표 미만','NO_CONFIRMATION')+
    row('모델 간 방향 충돌','DISAGREEMENT')+row('입력 부족','INCOMPLETE_EVIDENCE')+
    '</tbody><tfoot>'+row('보류 중 합의 불가','excluded')+'</tfoot></table>'+
    '<p>보류 사유는 입력 부족, 방향 충돌, 찬성 부족 순으로 한 가지만 셉니다.</p>'+
    '<p>합의 불가는 당시 모델로 찬성 2표를 얻을 수 없었던 건으로, 위 보류 건에 포함됩니다. 그 외 제안도 합의가 가능하다고 단정할 수 없습니다.</p>'
  return '<div class="consensus">'+header+detail+(total?table:'')+'</div>'
}

function proposalAssessment(item,tz,label='선택한 제안') {
  const a=item.assessment
  if (!a) return ''
  let text
  if (a.status==='scored') {
    const w=a.window
    text='<b>채점 완료 · 이후 '+outcomeLabel[w.target]+' '+signed(w.move_pct)+'</b>'+
      '<p>'+time(w.start_ms)+' → '+time(w.end_ms)+' '+tz+' 시가</p>'+
      '<p>'+number(w.start_open)+' → '+number(w.end_open)+' USDT · 제안 방향과 '+
      (w.target===item.proposal?'일치':'불일치')+'</p><p>결과 관측 '+time(a.observed_utc,true,true)+' '+tz+'</p>'
  } else if (a.status==='overlap') {
    text='<b>채점 제외 · 앞선 제안과 구간 중복</b><p>'+time(a.anchor_ms)+' 마감 제안이 '+
      time(a.through_ms)+' '+tz+' 마감까지 포함합니다.</p>'
  } else if (a.status==='pending') {
    text='<b>결과 대기</b><p>'+time(a.available_after_ms)+' '+tz+' 마감 봉까지 관측한 뒤 확인합니다.</p>'
  } else if (a.status==='gap'||a.status==='incomplete') {
    text='<b>채점 제외 · '+(a.status==='gap'?'직접 관측 공백':'모델 확률 누락')+'</b>'
  } else return ''
  return '<div class="signal-result"><small>'+label+' · 중복 제외 평가</small>'+text+'</div>'
}

function proposalStudy(f,label) {
  if (f?.status!=='VERIFIED'||!f.signal_skill) return ''
  const {LONG,SHORT}=f.signal_skill.sides, sides=[LONG,SHORT]
  const row=(name,values)=>'<tr><th scope="row">'+name+'</th>'+values.map(v=>'<td>'+v+'</td>').join('')+'</tr>'
  const metric=(name,read)=>row(name,sides.map(s=>s.scores?number(read(s.scores),6):'—'))
  const excluded={indirect:'사후 복구',overlap:'구간 중복',unrecorded:'예측 미기록',pending:'결과 대기',
    gap:'관측 공백',incomplete:'확률 누락',no_reference:'기준 누락'}
  const skips=Object.entries(excluded).map(([k,name])=>sides.some(s=>s.excluded[k])?
    row(name,sides.map(s=>count(s.excluded[k]))):'').join('')
  const scored=LONG.scored+SHORT.scored
  const losses=scored?'<tr><th colspan="3" scope="rowgroup">방향 확률 오차 · 낮을수록 좋음</th></tr>'+
    ['ATLAS','ORBIT','ECHO','mean'].map(k=>metric(k==='mean'?'세 모델 평균':k,s=>s.forecasts[k].brier)).join('')+
    metric('학습 빈도',s=>s.frequency_brier)+metric('이전 일치율',s=>s.prior_brier):''
  return '<div class="signal-study"><h3>'+label+' · 중복 제외 평가</h3>'+
    '<p>첫 예측 기록부터 규칙 제안 '+count(LONG.proposals+SHORT.proposals)+'건 중 '+count(scored)+'건 채점</p>'+
    '<table aria-label="방향 제안 평가"><thead><tr><th scope="col">항목</th><th scope="col">상승 제안</th>'+
    '<th scope="col">하락 제안</th></tr></thead><tbody>'+
    row('전체 제안',sides.map(s=>count(s.proposals)))+skips+row('채점 완료',sides.map(s=>count(s.scored)))+
    row('그중 방향 일치',sides.map(s=>count(s.hits)))+'</tbody>'+(losses?'<tbody>'+losses+'</tbody>':'')+'</table>'+
    '<p>사후 복구된 봉과 예측 미기록 봉의 제안도 전체에 포함합니다. 직접 관측한 첫 제안부터 방향에 관계없이 다음 8개 봉의 제안은 건너뜁니다. 미기록은 검산 시점 기준입니다.</p>'+
    '<p>제안 후 2번째와 8번째 봉의 시가를 비교합니다. ±0.19% 이내는 중립으로 방향 불일치에 포함합니다. 거래 승률이나 수익률을 뜻하지 않습니다.</p>'+
    (scored?'<p>이진 브라이어 점수로 각 모델과 세 모델의 평균 확률을 비교합니다. 기준은 당시 학습 빈도와 그 빈도를 1건으로 반영한 같은 방향의 이전 일치율입니다. 대시는 채점 자료가 없음을 뜻합니다.</p>':
      '<p>채점을 마친 제안이 없어 확률 오차를 표시하지 않습니다.</p>')+'</div>'
}

function reportConsensus(observations) {
  const summaries=Object.entries(observations).map(([venue,view])=>{
    const f=view.forecasts
    if (f?.status!=='VERIFIED') return ''
    const label=venueLabel[venue]+' · '+logStatus[view.status]+' · '+time(f.checked)+' '+$('zone').textContent+' 검산'
    return consensusSummary(f,label)+proposalStudy(f,label)
  }).join('')
  return summaries?'<div id="report-consensus"><h3>모의 원장 · 규칙 제안과 AI 검토</h3>'+summaries+'</div>':''
}

const proposalChoices=new Map()
function proposalReview(f,current) {
  const section=$('proposal-review'), select=$('proposal-select')
  const state=$('proposal-state'), body=$('proposal-body')
  const verified=f?.status==='VERIFIED'
  section.hidden=!verified
  $('proposal-summary').innerHTML=consensusSummary(f,(current?'':'이전 검산 기록 · ')+venueLabel[selectedBook])
  $('proposal-study').innerHTML=proposalStudy(f,(current?'':'이전 검산 기록 · ')+venueLabel[selectedBook])
  const proposals=verified?f.proposals||[]:[]
  const tz=$('zone').textContent
  const prior=proposalChoices.get(selectedBook)
  const chosen=prior?proposals.find(p=>p.close_ms===prior):proposals[0]
  const options=proposals.map(p=>new Option(time(p.close_ms)+' '+tz+' · '+decision[p.proposal],String(p.close_ms)))
  if (options.length) options.unshift(new Option('가장 최근 제안',''))
  select.replaceChildren(...options)
  select.hidden=!options.length
  body.replaceChildren()
  if (!verified) {
    state.textContent=''
    return
  }
  const prefix=current?'':'이전 검산 기록 · '
  if (!chosen) {
    state.textContent=prefix+(prior?'선택한 제안이 최근 목록에 없습니다. 다른 제안을 선택하세요.':'예측을 기록한 방향 제안이 없습니다.')
    if (prior) select.selectedIndex=-1
    return
  }
  select.value=prior?String(prior):''
  const side=decision[chosen.proposal]
  state.textContent=prefix+time(chosen.close_ms)+' '+tz+' 마감 · 규칙 '+side+' → AI 검토 '+decision[chosen.decision]+
    ' · '+reason[chosen.reason]
  const votes=Object.entries(chosen.rules).map(([name,v])=>
    '<span>'+name+' <b class="'+({LONG:'up',SHORT:'down'}[v]||'')+'">'+decision[v]+'</b></span>').join('')
  const cards=chosen.traders.map(t=>{
    const c=t.contrast, b=t.bound
    const details=c?stats([[side+' 확률',number(100*c.probability,2)+'%'],
      [outcomeLabel[c.rival]+' 확률',number(100*c.rival_probability,2)+'%']])+
      '<p>확률 기준 부족분 '+gap(c.probability_shortfall_pp)+'<br>격차 기준 부족분 '+gap(c.margin_shortfall_pp)+'</p>':
      '<p>예측 확률을 산출하지 못했습니다.</p>'
    const limit=b?side+' 확률 상한 '+number(b.probability_bp/100,2)+'% · 격차 상한 '+number(b.lead_bp/100,2)+'%p':'상한 산출 불가'
    return '<article><div class="row"><b><i>'+icon(t.agent)+'</i>'+t.agent+'</b><strong>'+decision[t.decision]+'</strong></div>'+
      '<p>'+reason[t.reason]+'</p>'+details+'<p class="proposal-limit">'+limit+'</p></article>'
  }).join('')
  const warning=chosen.excluded?'<p class="proposal-warning">당시 모델로는 '+side+' 합의가 불가능했습니다. 두 모델 이상이 투표 기준에 도달할 수 없었습니다.</p>':''
  body.innerHTML=proposalAssessment(chosen,tz)+'<p>규칙 분석가 6명의 표결</p><div class="proposal-votes">'+votes+'</div>'+warning+
    '<p>AI 모델별 검토</p><div class="score-cards">'+cards+'</div>'+
    '<p>학습 자료 마지막 봉 마감 '+time(chosen.trained_close_ms)+' · 시세 관측 '+time(chosen.observed_utc,true,true)+
    ' · 예측 기록 '+time(chosen.recorded_utc,true,true)+' '+tz+'</p>'+
    '<p>각 모델의 제안 방향과 가장 강한 대안의 확률을 비교합니다. 제안 방향에 투표하려면 확률 50% 이상, 대안과의 격차 10%p 이상이 필요합니다. 상한은 당시 모델과 입력 범위로 계산하며, 기준을 넘는 상한만으로 투표 가능성을 확정할 수 없습니다.</p>'+
    '<p>예측이 기록된 최근 방향 제안을 최대 8건까지 표시합니다. AI 검토 결과는 기본 모의 원장에 반영하지 않습니다.</p>'
}

const forwardAgents=new Map()
const unavailableIntervals={
  AWAITING_OUTCOME:'첫 결과 대기',
  MISSING_WINDOWS:'관측 공백 또는 예측 누락',
  INCOMPLETE_PROBABILITIES:'일부 모델의 확률 누락',
  UNORDERED_OUTCOMES:'예측·관측 순서 미확인',
  NO_REFERENCE:'비교 기준 미확인'
}

function intervalNote(f,a) {
  const span=a.loss_interval
  if (!span) return '오차 차이 범위 미제공 · '+(unavailableIntervals[f.uncertainty.status]||'자료 미확인')
  // Round endpoints outward, retaining the sign at zero.
  const lo=Math.floor(span.lower*100000)/100000
  const hi=Math.ceil(span.upper*100000)/100000
  return '기대 오차 차이 범위 '+loss(lo)+' ~ '+loss(hi)+(lo<=0 && hi>=0?' · 0 포함':'')
}

function forwardClasses(f) {
  const buttons=$('forward-agent').querySelectorAll('button')
  const show=name=>{
    forwardAgents.set(selectedBook,name)
    buttons.forEach(button=>button.setAttribute('aria-pressed',String(button.value===name)))
    const agent=f.agents[name]
    $('forward-coverage').textContent=venueLabel[selectedBook]+' · '+name+' · 완료 '+count(f.matured)+
      '구간 중 '+count(agent.scored)+'구간 채점 · 확률 누락 '+count(f.matured-agent.scored)+'구간'
    renderClassErrors($('forward-classes'),agent.class_errors)
    $('forward-interval').textContent=(agent.scored?'전체 오차 차이 '+classDifference(agent)+' · ':'')+
      intervalNote(f,agent)
  }
  buttons.forEach(button=>button.onclick=()=>show(button.value))
  show(forwardAgents.get(selectedBook)||buttons[0].value)
}

const openExclusions=new Set()
const exclusionLabels={
  RECOVERED_SIGNAL:'판단 봉 복구',
  UNRECORDED_SIGNAL:'직접 관측 후 예측 미기록',
  INTERRUPTED:'예측 기록 후 관측 공백'
}

function exclusionSummary(detail) {
  return Object.entries(exclusionLabels).map(([key,label])=>label+' '+count(detail.reasons[key])+'구간').join(' · ')
}

function exclusionEvidence(f) {
  const d=f.exclusions
  if (!d) return ''
  const early=d.early_missing?'결과 확인 시점 전 예측 미기록 '+count(d.early_missing)+'구간 · ':''
  const waiting='<p>'+early+'검산 당시 예측 기록 대기 '+count(f.awaiting_record)+'구간</p>'
  if (!d.total) return waiting
  const tz=$('zone').textContent
  const cards=d.recent.map(row=>{
    const stamp=time(row.close_ms)
    const clock=ms=>time(ms).startsWith(stamp.slice(0,10))?time(ms,false):time(ms)
    const issued=row.recorded_utc?'예측 기록 '+time(row.recorded_utc,true,true).slice(11):'예측 기록 없음'
    const gaps=row.recovered_closes_ms
    return '<li><b>'+exclusionLabels[row.reason]+'</b><span>판단 봉 마감 '+stamp+'</span><span>'+issued+
      '</span><span>비교 시가 '+clock(row.close_ms+300000)+' → '+clock(row.close_ms+f.stride*300000)+
      '</span><span>복구 봉 마감 '+(gaps.length?gaps.map(clock).join(' · '):'없음')+'</span></li>'
  })
  return '<details id="forward-exclusions"'+(openExclusions.has(selectedBook)?' open':'')+'>'+
    '<summary>채점 제외 근거 · '+count(f.uncertainty.elapsed_windows)+'구간 중 '+count(d.total)+'구간 제외</summary>'+
    '<p>'+exclusionSummary(d)+'</p><p>제외 구간에서 복구한 봉은 중복을 뺀 '+count(d.recovered_bars)+
    '개입니다. 같은 봉이 두 구간에 걸칠 수 있습니다. 판단 봉에 예측이 없으면 그 사유를 먼저 집계합니다.</p>'+
    '<p>최근 제외 '+count(cards.length)+'구간 · '+tz+'</p><ul>'+cards.join('')+'</ul></details>'+waiting
}

const windowChoices=new Map()
function windowSummary(f) {
  const w=f.window_comparison
  return '채점한 '+count(f.matured)+'구간 중 분류가 달라진 구간 '+count(w.changed)+'개 · 그중 상승·하락 반전 '+count(w.reversals)+'개'
}

function windowPrice(window) {
  const start=time(window.start_ms),end=time(window.end_ms)
  const until=start.slice(0,10)===end.slice(0,10)?end.slice(11):end
  const change=window.move_pct
  return '<span>'+start+' → '+until+'</span><span>'+number(window.start_open)+' → '+number(window.end_open)+
    ' USDT</span><strong>'+outcomeLabel[window.target]+' '+(change>0?'+':'')+number(change,4)+'%</strong>'
}

function forwardWindows(f) {
  const rows=f.window_comparison.recent
  const select=$('window-select'),body=$('window-detail')
  const zone=$('zone').textContent,venue=selectedBook
  const options=rows.map(row=>new Option(time(row.close_ms)+' · '+outcomeLabel[row.training.target]+' → '+
    outcomeLabel[row.scored.target],String(row.close_ms)))
  select.replaceChildren(new Option('가장 최근 채점',''),...options)
  const show=()=>{
    const stamp=windowChoices.get(venue)
    const row=stamp?rows.find(item=>item.close_ms===stamp):rows[0]
    if (!row) {
      if (select.value!==String(stamp)) select.add(new Option(time(stamp)+' · 목록에서 제외',String(stamp)))
      select.value=String(stamp)
      body.textContent='선택한 구간이 최근 목록을 벗어났습니다. 다른 구간을 선택하세요.'
      return
    }
    select.value=stamp?String(stamp):''
    const votes=Object.entries(row.decisions).map(([name,v])=>name+' '+decision[v]).join(' · ')
    body.innerHTML='<p>판단 봉 마감 '+time(row.close_ms)+' '+zone+' <span class="issue-time">예측 기록 '+time(row.recorded_utc,true,true).slice(11)+
      '</span></p><div class="window-pair"><div><b>학습 기준 · 참고용</b>'+windowPrice(row.training)+
      '</div><div><b>원장 기준 · 채점에 사용</b>'+windowPrice(row.scored)+'</div></div>'+
      '<p>'+votes+'<br>결과 관측 '+time(row.observed_utc,true,true)+' '+zone+'</p>'
  }
  select.onchange=()=>{
    windowChoices.set(venue,Number(select.value))
    show()
  }
  show()
}

function windowPanel(f) {
  if (!f.window_comparison?.recent.length) {
    const last=f.last
    if (!last) return '<p class="forward-result">아직 채점이 끝난 구간이 없습니다.</p>'
    return '<p class="forward-result">최근 채점 · '+outcomeLabel[last.target]+' '+signed(last.move_pct)+
      '<br>비교 시가 '+time(last.start_ms)+' ~ '+time(last.end_ms)+' '+$('zone').textContent+'</p>'
  }
  return '<div id="forward-windows"><div class="row"><h3>비교 시점에 따른 실제 변동</h3>'+
    '<label>최근 '+count(f.window_comparison.recent.length)+'개 · 판단 봉 마감 '+$('zone').textContent+' <select id="window-select"></select></label></div>'+
    '<p>학습 기준의 첫 시가는 예측을 기록할 때 이미 지났을 수 있습니다. 원장은 두 시가를 5분씩 늦춰 채점합니다.</p>'+
    '<p class="window-summary">'+windowSummary(f)+'</p>'+
    '<div id="window-detail" aria-live="polite"></div></div>'
}

function reportForwardErrors(observations) {
  const sections=[]
  for (const [venue,view] of Object.entries(observations)) {
    const f=view.forecasts
    if (f?.status!=='VERIFIED' || (!f.matured && !f.exclusions?.total)) continue
    const rows=Object.entries(f.agents).map(([name,a])=>'<p>'+name+' · '+count(a.scored)+'구간 채점 · '+
      (a.scored?'오차 차이 '+classDifference(a)+' · '+intervalNote(f,a):'채점 자료 없음')+'</p>')
    const d=f.exclusions
    const windows=f.window_comparison?.recent.length?'<p class="report-windows">'+windowSummary(f)+'</p>':''
    const excluded=d?.total?'<p class="report-exclusions">채점 제외 '+count(d.total)+'구간 · '+exclusionSummary(d)+
      '<br>최근 제외 판단 봉 마감 '+time(d.recent[0].close_ms)+' '+$('zone').textContent+' · '+exclusionLabels[d.recent[0].reason]+'</p>':''
    sections.push('<div><b>'+venueLabel[venue]+' · '+logStatus[view.status]+' · '+time(f.checked)+' '+$('zone').textContent+
      ' 검산 · 결과 확인 '+count(f.matured)+'구간</b>'+windows+excluded+rows.join('')+'</div>')
  }
  if (!sections.length) return ''
  return '<div id="report-forward"><h3>모의 원장 · 예측 사후 검증</h3>'+sections.join('')+
    '<p>원장 채점은 예측 기록 이후의 시가를 쓰기 위해 학습 기준보다 5분 늦게 시작하고 끝납니다. 분류 변화는 실제 가격 변동을 두 구간에서 비교한 결과입니다.</p>'+
    '<p>모델 오차에서 학습 기준 오차를 뺀 값입니다. 범위는 예측 당시의 평균 기대 오차 차이에 대한 탐색용 추정치입니다. 수익성 판단에 사용하지 않습니다.</p></div>'
}

function forwardScores(f,current) {
  const body=$('forward-body')
  const stamp=$('forward-stamp')
  const verified=f?.status==='VERIFIED'
  $('forward').hidden=!verified
  if (!verified) {
    stamp.textContent=''
    body.replaceChildren()
    return
  }
  const tz=$('zone').textContent
  stamp.textContent=(current?'검산 ':'이전 검산 기록 · ')+time(f.checked)+' '+tz
  const tally=f.class_counts
  const cards=Object.entries(f.agents).map(([name,a])=>{
    const votes=a.ballots
    const up=votes.LONG||0, down=votes.SHORT||0
    const waits=['NEUTRAL_CLASS','WEAK_MARGIN','MISSING_FEATURE','INSUFFICIENT_TRAINING']
      .filter(key=>votes[key]).map(key=>reason[key]+' '+count(votes[key])+'회')
    return '<article><div class="row"><b><i>'+icon(name)+'</i>'+name+'</b><small>채점 '+count(a.scored)+'구간</small></div>'+
      stats([['모델 오차',loss(a.brier)],['기준 오차',loss(a.frequency_brier)]])+
      '<p>상승 '+count(up)+' · 하락 '+count(down)+' · 관망 '+count(f.recorded-up-down)+'</p>'+
      (waits.length?'<p>'+waits.join(' · ')+'</p>':'')+'</article>'
  }).join('')
  body.innerHTML='<p>예측 기록 '+count(f.recorded)+'회 · 채점 완료 '+count(f.matured)+'구간 · 결과 대기 '+count(f.pending)+'구간</p>'+
    '<p>채점 구간의 실제 움직임 · 상승 '+count(tally.LONG)+' · 중립 '+count(tally.WAIT)+' · 하락 '+count(tally.SHORT)+'</p>'+
    '<div class="score-cards">'+cards+'</div>'+windowPanel(f)+
    '<div id="forward-review"><div class="row"><h3>기록된 예측 · 분류별 오차</h3>'+
    '<div class="switch" id="forward-agent" role="group" aria-label="사후 검증 모델">'+
    Object.keys(f.agents).map(name=>'<button type="button" value="'+name+'">'+name+'</button>').join('')+
    '</div></div><div aria-live="polite"><p id="forward-coverage"></p><div id="forward-classes"></div>'+
    '<p id="forward-interval"></p></div>'+
    '<p>차이 = 모델 오차 − 학습 기준 오차입니다. 양수이면 모델 오차가 더 큽니다. 범위는 예측 시점별 기대 오차 차이의 평균을 추정하며, 0을 포함하면 우열을 가리기 어렵습니다.</p>'+
    '<p>시점이 지난 '+count(f.uncertainty.elapsed_windows)+'구간 중 관측이나 예측이 빠지면 세 모델 모두 범위를 표시하지 않습니다. 채점된 구간의 수치만으로 성능을 단정할 수 없습니다.</p></div>'+
    (f.next_available_ms?'<p>다음 채점 가능 시각 · '+time(f.next_available_ms)+' '+tz+' 이후</p>':'')+
    exclusionEvidence(f)+
    '<p>투표 횟수는 전체 기록 기준입니다. 첫 예측부터 '+f.stride+'개 봉마다 채점합니다. 판단 봉 마감 5분 뒤와 35분 뒤의 시가를 비교해 변동이 <span class="band">±'+number(f.label_band_pct,2)+'%</span> 이내면 중립으로 봅니다. 관측이 끊긴 구간은 채점에서 제외합니다.</p>'+
    '<p>브라이어 점수는 예측 확률의 오차를 나타내며 낮을수록 좋습니다. 각 모델의 확률과 당시 학습 기간의 빈도를 같은 구간에서 채점합니다. 대시(—)는 채점할 자료가 없다는 뜻입니다. 이 수치로 매매 수익성을 판단할 수 없습니다.</p>'
  if ($('window-select')) forwardWindows(f)
  const detail=$('forward-exclusions'), venue=selectedBook
  if (detail) detail.ontoggle=()=>{
    if (!detail.isConnected) return
    if (detail.open) openExclusions.add(venue)
    else openExclusions.delete(venue)
  }
  forwardClasses(f)
}

function paperLedger() {
  const venues=visibleObservations()
  if (!venues[selectedBook]) selectedBook=Object.keys(venues)[0]||'bybit'
  const view=venues[selectedBook]
  const book=view?.ledger
  const current=view?.status==='CURRENT' && !!book
  $('health').classList.toggle('good',current)
  setStatusText('health',view?logStatus[view.status]:'기록 없음')
  setStatusText('stamp',view?.close_ms?time(view.close_ms)+' '+$('zone').textContent+' 마감':'')
  const key=JSON.stringify([zone,selectedBook,delayCost,Object.keys(venues),view])
  if (bookKey===key) return
  bookKey=key
  for (const button of $('paper-venue').children) {
    button.hidden=!venues[button.dataset.venue]
    button.ariaPressed=String(button.dataset.venue===selectedBook)
  }
  $('paper-venue').hidden=!view
  $('paper-ledger').hidden=!book
  showRuleDirections(view,current)
  closedTrades(book?.closed,current,view?.forecasts)
  delayedResults(view?.delayed,current)
  proposalReview(view?.forecasts,current)
  forwardScores(view?.forecasts,current)
  $('paper-name').textContent=view?venueLabel[selectedBook]+' · BTC / USDT':'모의 관측기 미연결'
  const warning=ledgerAlert(book)
  const message=!view?'연결된 모의 원장이 없습니다.':!book?'검증된 원장 자료가 없습니다.':
    !current?'마지막 검산 시점의 기록입니다. 최신 상태를 확인할 수 없습니다.':
    warning?'위험 확인 · '+warning:'모의 원장 검산 완료 · 실제 주문 차단'
  $('paper-message').textContent=message
  $('paper-message').classList.toggle('warning',!current || !!warning)
  showReceipts('paper-receipt',[[selectedBook,view]])
  $('paper-news').innerHTML=view?journalNews(view):''
  $('paper-polls').hidden=!view?.checked
  $('paper-poll-detail').innerHTML=view?.checked?coverageRuns(view)+pollSummary(view)+'<p>'+pollMethod+'</p>':''
  if (!book) {
    for (const id of ['paper-equity','paper-risk','paper-levels','paper-trades']) $(id).replaceChildren()
    return
  }
  const {costs,entry,limits}=book
  const pnl=book.equity-book.initial
  const state=entry?'보유 중':'미보유'
  $('paper-equity').innerHTML='<h2>모의 평가 자산</h2><div class="row"><strong>'+number(book.equity)+' USDT</strong>'+
    '<b class="'+tone(pnl)+'">'+(pnl>0?'+':'')+number(pnl,4)+' USDT</b></div>'+
    stats([['초기 자산',number(book.initial)],['실현 손익',number(costs.realized,4)],['미실현 손익',number(costs.unrealized,4)],['누적 비용',number(costs.total,4)]])+
    '<p>수수료 '+number(costs.fees,4)+' · 슬리피지 '+number(costs.slippage,4)+' · 스프레드 '+number(costs.spread,4)+' USDT</p>'+
    '<p>비용은 손익에 반영했습니다. 보유 중인 수량의 진입 비용은 청산 전까지 미실현 손익에 포함됩니다.</p>'
  const pct=value=>number(100*value,1)+'%'
  $('paper-risk').innerHTML='<div class="row"><h2>보유 및 위험 한도</h2><b>'+state+'</b></div>'+
    '<p class="paper-decision">'+(current?'':'마지막 검산 당시 · ')+paperDecision(book)+'</p>'+
    stats([['보유 수량 (BTC)',number(book.quantity,6)],['최근 종가',number(book.close)],['진입가',entry?number(entry.price):'—'],
      ['보유 봉 수',(entry?entry.held_bars:0)+' / '+limits.max_holding_bars]])+
    '<p>최대 낙폭 '+number(book.drawdown_pct)+'% · 낙폭 중단 기준 '+pct(limits.drawdown)+' · 일일 손실 한도 '+pct(limits.daily_loss)+' (UTC)</p>'+
    '<p>종가 기준 손절 '+pct(limits.stop)+' · 익절 '+pct(limits.take)+' · 한도 작동 '+book.guarded_bars+'개 봉</p>'+currentEntryReview(view)+exitLevels(book)
  $('paper-levels').innerHTML=riskLevels(book,current)
  $('paper-trades').innerHTML='<div class="row"><h2>최근 모의 체결 시도</h2><small>전체 매수 '+book.buys+' · 청산 '+book.sells+' · 거절 '+book.rejected+'</small></div>'+
    ledgerEvents(book,view.forecasts)+'<p>최근 8건까지 표시합니다. 관측 시각은 시세와 뉴스 수집을 마친 시점입니다. 복구된 봉은 별도로 표시합니다.</p>'+
    '<p>검산한 봉 '+book.checked_bars+'개 · 복구 봉 '+view.backfilled+'개 · 확인 '+time(view.checked)+' '+$('zone').textContent+'</p>'
}

function recentCloses(bars) {
  const gaps=bars.filter(b=>!b.direct)
  const cells=bars.map(b=>'<i class="'+(b.direct?'direct':'recovered')+'"></i>').join('')
  const times=gaps.map(b=>time(b.close_ms,false)).join(' · ')
  return '<div class="close-history"><div class="row"><b>최근 '+bars.length+'개 봉</b>'+
    '<small>'+time(bars[0].close_ms,false)+' ~ '+time(bars.at(-1).close_ms,false)+' '+$('zone').textContent+'</small></div>'+
    '<div class="receipt-strip" aria-hidden="true">'+cells+'</div>'+
    '<div class="receipt-key"><span>직접 관측 '+(bars.length-gaps.length)+'개</span><span>복구 '+gaps.length+'개</span></div>'+
    (times?'<p>복구한 봉 마감 · '+times+'</p>':'')+'</div>'
}

function coverageRuns(d,compact=false) {
  if (!d.coverage) return ''
  const current=d.status==='CURRENT'
  const reasons={BACKFILL:'복구 후 집계 재시작',MARKET_FAILURE:'시세 수집 실패',NO_USABLE_FEED:'유효 뉴스 없음'}
  const duration=(s,short=false)=>{
    const values=[Math.floor(s/3600),Math.floor(s/60)%60,s%60]
    const units=['시간','분','초']
    return values.map((n,i)=>short && !n?'':n+units[i]).filter(Boolean).join(' ')
  }
  const line=(label,run,met)=>{
    const bars=label+' '+count(run.bars)+' / '+count(d.required_bars)+'개'
    const elapsed=duration(run.elapsed_seconds)
    const stop=run.last_interruption
    const note=stop?'<small>'+time(stop.poll_utc,true,true)+' · '+reasons[stop.reason]+'</small>':''
    let verdict=''
    if (current) {
      const left=[]
      if (run.remaining_bars>0) left.push('봉 '+count(run.remaining_bars)+'개')
      if (run.remaining_seconds>0) left.push(duration(run.remaining_seconds,true))
      if (left.length) verdict='<span class="day-left">남은 조건 · '+left.join(' · ')+'</span>'
      else if (met && run.remaining_bars===0 && run.remaining_seconds===0) verdict='<strong>24시간 충족</strong>'
    }
    if (compact) return '<p>'+bars+' · '+elapsed+(verdict?'<br>'+verdict:'')+'</p>'
    const meter=current?'<progress aria-label="'+label+' 연속 관측 봉 수" max="'+d.required_bars+
      '" value="'+Math.min(run.bars,d.required_bars)+'"></progress>':''
    return '<div><div class="row"><b>'+bars+'</b><span>'+elapsed+'</span></div>'+meter+verdict+note+'</div>'
  }
  return '<div class="coverage"><b>연속 관측 · '+(current?'최근 확인 기준':'이전 검산 기록')+'</b>'+
    line('시세',d.coverage.market,d.market_day)+line('뉴스',d.coverage.news,d.news_day)+
    (current?'<small>마지막 요청 기준 · '+count(d.required_bars)+'개 봉과 24시간을 모두 채워야 합니다.</small>':'')+'</div>'
}

let observationKey
function observationHistory() {
  const observed=visibleObservations()
  updateCoverage(observed.bybit,data.market.close_ms)
  const entries=Object.entries(observed)
  $('observation-panel').hidden=!entries.length
  if (!entries.length) return
  const key=JSON.stringify([zone,entries])
  if (observationKey===key) return
  observationKey=key
  showReceipts('home-receipts',entries)
  const warnings=entries.filter(([,v])=>v.status==='CURRENT' && ledgerAlert(v.ledger))
  $('paper-alert').textContent=warnings.map(([v,d])=>venueLabel[v]+' · '+ledgerAlert(d.ledger)).join(' / ')
  $('paper-alert').hidden=!warnings.length
  const newsIssue=d=>d.status==='CURRENT' && d.news_evidence && d.news_evidence.status!=='COVERED'
  const label=([venue,d])=>venueLabel[venue]+' · '+logStatus[d.status]+
    (newsIssue(d)?' · 뉴스 '+journalNewsStatus[d.news_evidence.status]:'')
  $('observation-label').textContent=entries.map(label).join('　')
  $('observation-label').classList.toggle('warning',entries.some(([,d])=>d.status!=='CURRENT'||newsIssue(d)))
  $('venue-logs').innerHTML=entries.map(([venue,d])=>{
    const heading='<div class="row"><b>'+venueLabel[venue]+'</b><small>'+logStatus[d.status]+'</small></div>'
    if (!d.checked) return '<article>'+heading+'<p>검증된 기록을 기다리고 있습니다.</p></article>'
    const stamp='최근 관측 봉 마감 '+time(d.close_ms)+' '+$('zone').textContent
    return '<article>'+heading+'<p>'+stamp+'</p>'+
      stats([['직접 관측',number(d.observations,0)+'개'],['복구 봉',number(d.backfilled,0)+'개'],
        ['수집 실패',number(d.failures,0)+'회']])+
      recentCloses(d.recent_closes)+coverageRuns(d)+journalNews(d)+
      pollSummary(d)+'<small>일지 검산 '+time(d.checked)+' '+$('zone').textContent+'</small></article>'
  }).join('')
}

function currentBar(now=viewTime()) {
  const age=now-data.market.close_ms
  return data.status==='CURRENT' && age>=0 && age<freshnessMs
}

const chartReasons={...newsErrors,REJECTED:'거래소 응답 거절',INVALID_RESPONSE:'응답 형식 오류',
  IDENTITY:'종목 정보 불일치 또는 누락',CLOCK:'시각 검증 실패',SHORT_HISTORY:'봉 수 부족',
  STALE_OR_SHORT:'시세 지연 또는 봉 수 부족',INVALID_BAR:'봉 값 오류',DUPLICATE:'중복 봉',
  GAP:'봉 간격 불연속',STALE:'최신 확정봉 누락',WINDOW_CHANGED:'검증 중 기준 봉 변경',
  HISTORY_CONFLICT:'과거 자료와 불일치',REVISED:'기존 확정봉 값 변경',UNVERIFIED:'시세 검증 실패'}

function chartIncidents(incidents) {
  const records=[]
  const stamp=value=>time(value,true,true)
  for (const [venue,label] of Object.entries(venueLabel)) {
    const issue=incidents?.[venue]
    if (!issue) continue
    const recovered=issue.status==='RECOVERED'
    const reason=chartReasons[issue.reason]||chartReasons.UNVERIFIED
    const title=label+' 차트 · '+(recovered?'재검증 성공':'복구 미확인')+' · '+count(issue.attempts)+'회 실패'
    const rows=[['마지막 사유',reason]]
    if (issue.attempts>1) rows.push(['첫 시도',stamp(issue.first_attempt)])
    rows.push(['마지막 실패 요청',stamp(issue.last_attempt)],
      ['당시 유지한 봉 마감',issue.retained_close_ms===null?'이전 검증 봉 없음':stamp(issue.retained_close_ms)])
    if (recovered) rows.push(['복구 확인',stamp(issue.recovered_at)],['복구 봉 마감',stamp(issue.recovered_close_ms)])
    records.push({venue,recovered,title,rows,alert:label+' 차트 · '+reason+' · 복구 미확인'})
  }
  return records
}

function waitDuration(wait,elapsed) {
  if (wait.remaining_seconds===null) return '자동 요청 중지'
  const seconds=wait.remaining_seconds-Math.floor(elapsed/1000)
  const scheduled=wait.source==='SCHEDULE'
  if (seconds>0) return '약 '+count(seconds)+(scheduled?'초 후 확인':'초 후 요청 가능')
  return scheduled?'관측 결과 확인 중':'대기 종료 여부 확인 중'
}

function marketWaitMessages(report,elapsed=0,current=report.status==='CURRENT') {
  const messages=[]
  for (const [venue,label] of Object.entries(venueLabel)) {
    const wait=report.market_waits?.[venue]
    if (!wait) continue
    if (wait.source==='SCHEDULE') {
      messages.push({venue,wait,title:label+' 차트 · 모의 원장 대기'})
      continue
    }
    const source=wait.reason==='HTTP_UNAVAILABLE'?'거래소 일시 중단':
      wait.source==='OBSERVER'?'관측기 요청 제한':'요청 제한'
    const chart=venue==='bybit'?report.market:report.comparison
    const reused=current && chart?.observed_utc && chart.close_ms===report.market.close_ms &&
      (venue==='bybit' || chart.status==='PAIRED')
    const book=report.observations?.[venue]
    let action=''
    if (reused) action='원장 시세 표시 · 거래소 직접 조회 대기'
    else if (book?.status==='CURRENT' && Date.parse(report.asof)+elapsed<book.close_ms+freshnessMs) {
      if (wait.local_blocker==='MISSING_MARKET_CLOCK') action='원장에 거래소 응답 시각이 없어 차트에 사용할 수 없습니다'
      if (wait.local_blocker==='SHORT_HISTORY') action='원장에 차트 검증용 봉 200개가 필요합니다'
    }
    messages.push({venue,wait,title:label+' 차트 · '+source,action})
  }
  return messages
}

function showNotices(id,messages) {
  const panel=$(id), live=id==='notice'
  panel.hidden=!messages.length
  panel.replaceChildren(...messages.map(message=>{
    const row=document.createElement('span')
    row.className='notice-row'
    if (typeof message==='string') {
      row.textContent=message
      return row
    }
    const {venue,wait,title,action}=message
    const heading=document.createElement('strong')
    heading.textContent=(live?'':'조회 당시 ')+title
    const timer=document.createElement('span')
    timer.className='wait-time'
    timer.textContent=waitDuration(wait,live?elapsedMs():0)
    if (live && wait.remaining_seconds>0) timer.dataset.venue=venue
    row.append(heading,timer)
    if (action) {
      const detail=document.createElement('span')
      detail.className='wait-action'
      detail.textContent=action
      row.append(detail)
    }
    return row
  }))
}

// Responses, navigation and connectivity changes always run health(). Between
// them only the clock can change what is visible. The two ledgers can have
// different closes, and an article is still eligible at exactly 24 hours.
let previousTick, nextChange
function nextClockChange(now) {
  let next=Infinity
  function consider(at) {
    if (at>now && at<next) next=at
  }
  for (const view of [data.market,...Object.values(data.observations||{})]) {
    if (!Number.isFinite(view.close_ms)) continue
    consider(view.close_ms)
    consider(view.close_ms+freshnessMs)
  }
  if (data.news) {
    consider(Date.parse(data.news.observed)+freshnessMs)
    for (const item of data.news.articles.concat(data.news.topic_articles||[])) {
      const published=Date.parse(item.published_claim_utc)
      consider(published)
      consider(published+headlineAgeMs+1)
    }
  }
  return next
}

function clockTick() {
  if (!data || document.hidden) return
  desk.checkClock()
  // Font loads and sibling panels can change the plot without a viewport event.
  if (!$('home').hidden) fitChart()
  const now=viewTime()
  if (now<previousTick || now>=nextChange) health()
  else {
    previousTick=now
    // Countdown changes do not invalidate chart evidence, news or a frozen report.
    for (const timer of $('notice').querySelectorAll('.wait-time[data-venue]')) {
      const text=waitDuration(data.market_waits[timer.dataset.venue],elapsedMs())
      if (timer.textContent!==text) timer.textContent=text
    }
  }
}

function setStatusText(id,text) {
  const node=$(id)
  if (node.textContent!==text) node.textContent=text
}

function health() {
  const view=data?.observations?.bybit
  desk.update(data,{lost,checking,fault:chartFault,current:data && currentBar(),
    priceVerified:!!view && !lost && !checking && !chartFault && validPriceCheck('bybit',view,viewTime())})
  if (data) {
    previousTick=viewTime()
    nextChange=nextClockChange(previousTick)
  }
  if (data && page==='paper') {
    showNotices('notice',chartFault?[faultTitle+' · '+chartFault+' 이전 검산 기록을 표시합니다.']:[])
    paperLedger()
    return
  }
  const current=!checking && !lost && data && currentBar()
  $('health').classList.toggle('good',!!current)
  setStatusText('health',chartFault?faultTitle:checking?'다시 확인 중':lost?'연결 끊김':current?'확정봉 확인':data?.status==='HISTORY'?'과거 데이터':'수집 지연')
  setStatusText('stamp',data?time(data.market.close_ms)+' '+$('zone').textContent+' 마감':'')
  const alerts=[]
  if (chartFault) alerts.push(chartFault+' 새 응답을 반영하지 않았습니다.')
  else if (checking) alerts.push('복귀 후 최신 자료를 확인하고 있습니다.')
  else if (lost) alerts.push('연결이 끊겼습니다. 다시 연결하기 전까지 새 분석을 확인할 수 없습니다.')
  if (storageNotice) alerts.push(storageNotice)
  if (data?.trialIssue) alerts.push(data.trialIssue)
  if (data?.chart_continuity?.status==='NO_OVERLAP') alerts.push(continuityText(data.chart_continuity))
  if (data?.status==='HISTORY') alerts.push(continuityText(data.chart_continuity)||'CSV에 기록된 과거 시점의 분석입니다.')
  else if (data && !current) alerts.push('마지막으로 확인한 봉의 분석입니다. 최신 시장 상황과 다를 수 있습니다.')
  const views=data?visibleObservations():{}
  if (data && !lost && !checking) {
    const deferred=Object.keys(refreshLabels).filter(key=>Array.isArray(data.refresh_deferred) && data.refresh_deferred.includes(key))
    if (deferred.length) alerts.push('서버 갱신 지연 · '+deferred.map(key=>refreshLabels[key]).join(', ')+
      ' · 자동으로 다시 시도합니다.')
    for (const [key,view] of Object.entries(views)) {
      const check=view.chart_check
      if (check?.differences) alerts.push(venueLabel[key]+' 시세 불일치 · 모의 원장과 '+check.differences+'개 봉의 값이 다릅니다.')
    }
    alerts.push(...marketWaitMessages(data,elapsedMs(),current))
    for (const issue of chartIncidents(data.chart_incidents)) {
      if (!issue.recovered && !data.market_waits?.[issue.venue]) alerts.push(issue.alert)
    }
    if (data.failed.includes('market') && !data.market_waits?.bybit && !data.chart_incidents?.bybit)
      alerts.push('시세 검증 실패 · 다음 수집을 기다리고 있습니다.')
  }
  if (data?.news_health.status==='UNAVAILABLE') alerts.push('뉴스 갱신 실패 · 다음 수집을 기다리고 있습니다.')
  if (data && page==='home') {
    updateModelWindow($('ballot-window'))
    ballotClock(current)
    quality(views)
    observationHistory()
  }
  if (data && page==='meeting') updateModelWindow(document.querySelector('#model-review .model-window'))
  if (data && (page==='home' || page==='news')) news()
  showNotices('notice',alerts)
  $('reissue').disabled=!data?.trials || lost || checking
  if (page==='report' && frozen) reportState()
  if (page==='office' && office) office.availability(!checking && !lost && (current || data?.status==='HISTORY'))
}

let office, officeLoading
function roomFallback(text) {
  office?.pause()
  $('scene-note').hidden=false
  $('scene-note').textContent=text
  $('camera').hidden=true
  $('desk').hidden=true
  $('office').classList.add('unavailable')
}

function showOffice() {
  if (!data.office) {
    roomFallback('이 서버에는 3D 모듈이 없습니다. 2D 차트와 회의록을 이용하세요.')
    return
  }
  if ($('office').classList.contains('unavailable') && (office || !officeLoading)) {
    $('office').classList.remove('unavailable')
    $('desk').hidden=false
    $('camera').hidden=false
    $('scene-note').textContent='3D 룸을 준비하고 있습니다.'
  }
  if (!office && !officeLoading) {
    officeLoading=import('./office.js').then(({createOffice})=>{
      office=createOffice({analyst,decision,reason,number})
      if (page==='office') showOffice()
    }).catch(()=>roomFallback('3D 화면을 열 수 없습니다. WebGL 2 지원을 확인하거나 2D 차트를 이용하세요.'))
  }
  if (office) {
    office.show(data,analysisNotes(data.market),time)
    office.availability(!checking && !lost && (currentBar() || data.status==='HISTORY'))
  }
}

function render() {
  if (!data) return
  health()
  $('loading').hidden=true
  $('pages').hidden=false
  $('office-link').hidden=!data.office
  if (page==='office') showOffice()
  if (page==='report') showReport()
  if (page==='home') priceChart()
  if (page==='meeting' || page==='home') meeting()
  if (page==='test' || page==='home') backtest()
}

function navigate() {
  if (page==='office') office?.pause()
  if (page==='report') frozen=null
  page=Object.keys(titles).find(k=>'#'+k===location.hash)||'home'
  document.querySelector('h1').textContent=titles[page]
  document.title='SPACE BAR · '+titles[page]
  for (const key in titles) $(key).hidden=key!==page
  for (const a of document.querySelectorAll('nav a')) {
    if (a.hash==='#'+page) a.setAttribute('aria-current','page')
    else a.removeAttribute('aria-current')
  }
  render()
  window.scrollTo(0,0)
}
function interrupt(offline) {
  clearTimeout(timer)
  request?.abort()
  request=null
  chartFault=''
  checking=!offline
  lost=offline
  $('refresh').disabled=false
  health()
}

let ballotVersion, firstAnalysisRead=true
// A missing historical simulation cannot invalidate independently verified
// market data. Only cache results after checking their content and cost pair.
async function loadTrials(next,signal,started,wall) {
  if (!studyClockHold && data?.trials && data.trials_path===next.trials_path) {
    next.trials=data.trials
    next.cost_impact=data.cost_impact
    return
  }
  // A zero-delay timer still starts the request. After a slow first body
  // or tab suspension, reserve the remaining time for chart checks.
  const budget=8500-Math.max(performance.now()-started,Date.now()-wall)
  if (budget<=0) {
    next.trialIssue='백테스트 자료 수신 보류 · 시세 응답이 늦어 과거 전략 결과와 새 시장 보고서를 다음 확인까지 보류합니다.'
    return
  }
  const controller=new AbortController()
  const stop=()=>controller.abort()
  signal.addEventListener('abort',stop,{once:true})
  // Leave time for the chart's own verification inside its ten-second deadline.
  const timeout=setTimeout(stop,Math.min(5000,budget))
  let received=false
  try {
    const response=await fetch(next.trials_path,{cache:'no-store',signal:controller.signal})
    if (!response.ok) throw Error()
    const bytes=await response.arrayBuffer()
    received=true
    if (!next.trials_path.endsWith(await digestHex(bytes))) throw Error()
    const trials=JSON.parse(new TextDecoder().decode(bytes))
    if (!Array.isArray(trials) || trials.length!==2) throw Error()
    next.cost_impact=costImpact(trials)
    next.trials=trials
  } catch {
    signal.throwIfAborted()
    next.trialIssue=(received?'백테스트 자료 검증 실패':'백테스트 자료 수신 실패')+
      ' · 과거 전략 결과와 새 시장 보고서는 보류합니다. 새로고침으로 다시 확인하세요.'
  } finally {
    clearTimeout(timeout)
    signal.removeEventListener('abort',stop)
  }
}

// One optional dashboard read near the next close. A local observer's
// scheduled chart check is independent of the trade page. Provider waits
// and the regular refresh deadlines remain under server control.
let lastSourceClose=0
function sourceRefresh(report,delay,latency) {
  const hint=report.source_refresh_ms, book=report.observations?.bybit
  if (!Number.isSafeInteger(hint) || hint<=1000 || hint>63000 || report.source!=='BYBIT' ||
      report.sandbox!==true || book?.close_ms!==report.market.close_ms ||
      !['CURRENT','DELAYED'].includes(book.status)) return null
  const wait=report.market_waits?.bybit
  if (wait && (wait.source!=='SCHEDULE' || wait.reason!=='POLL_SCHEDULE' ||
      !Number.isSafeInteger(wait.remaining_seconds) || wait.remaining_seconds<=0)) return null
  const close=report.market.close_ms, target=close+freshnessMs
  const until=target-Date.parse(report.asof)
  if (target<=lastSourceClose || until>60000 || until<=-2000 || Math.abs(hint-(until+3000))>1) return null
  if (until>0 ? report.status!=='CURRENT' || report.source_coverage?.close_ms!==close :
      report.status!=='DELAYED' || !wait) return null
  const ms=Math.max(2500,hint-Math.min(5000,Math.max(0,Math.floor(latency))))
  return ms<delay?{target,ms}:null
}

async function refresh() {
  if (request || document.hidden) return
  clearTimeout(timer)
  $('refresh').disabled=true
  const controller=new AbortController()
  request=controller
  const wall=Date.now()
  const deadline=setTimeout(()=>controller.abort(),10000)
  const started=performance.now()
  let issue='', responseAt, retryStartup=false
  let waitingAtStartup=firstAnalysisRead && !data
  firstAnalysisRead=false
  try {
    const previous=data?.observations?.bybit
    const sent=!lost && !checking && previous?.chart_ballots && ballotVersion
    const headers={'X-Research-Page':'dashboard'}
    if (sent) headers['X-Chart-Ballots']=sent
    const response=await fetch('/api/analysis',{cache:'no-store',headers,signal:controller.signal})
    responseAt=performance.now()
    if (!response.ok) throw Error()
    const next=await response.json()
    waitingAtStartup=false
    if (request!==controller) return
    // A rejected chart leaves the last verified CSV in place. Do not keep
    // showing its optional study or issue a partial report under its digest.
    const study=data?.trials?.[0]?.filter_study
    const asof=typeof next?.asof==='string'?Date.parse(next.asof):NaN
    if (study && asof<Date.parse(data.asof) && (asof<study.captured_ms || next.trials_path!==data.trials_path)) {
      studyClockHold=true
      filterStudy(null)
    }
    if (!/^[0-9a-f]{64}$/.test(next.snapshot_id)) throw Error()
    if (next.orders_enabled!==false || next.paper_only!==true || next.live_trading_approved!==false ||
        next.validated_edge!==false || next.symbol!=='BTCUSDT') throw Error()
    issue=chartIssue(next,data,lastLive)
    if (issue) throw Error()
    const book=next.observations?.bybit
    const version=response.headers.get('X-Chart-Ballots')
    if (book) {
      if (book.chart_ballots_unchanged===true && sent && sent===version &&
          previous.close_ms===book.close_ms && !Object.hasOwn(book,'chart_ballots')) {
        book.chart_ballots=previous.chart_ballots
      }
      delete book.chart_ballots_unchanged
      if (!validBallots(book,next.market)) delete book.chart_ballots
      if (!validGaps(book)) delete book.chart_gaps
    }
    if (!/^\/api\/trials\/[0-9a-f]{64}$/.test(next.trials_path)) throw Error()
    // These fields belong to the validated secondary response only.
    delete next.trials
    delete next.cost_impact
    delete next.trialIssue
    await loadTrials(next,controller.signal,started,wall)
    const hashes=await chartHashes(next)
    issue=reloadIssue(next,hashes)
    if (issue) throw Error()
    // A restore may start a new fetch before the previous body or hash resolves.
    if (request!==controller) return
    controller.signal.throwIfAborted()
    if (document.hidden || Date.now()-wall>=10000 || performance.now()-started>=10000) throw Error()
    wallStart=wall
    received=started
    chartFault=''
    checking=false
    lost=false
    // Pending jobs and RSS updates flow through health(). Replacing the full
    // meeting on these responses would close an analyst's open evidence.
    const changed=next.snapshot_id!==data?.snapshot_id || next.history?.desktop?.input_bars!==data?.history?.desktop?.input_bars ||
      next.office!==data?.office || next.trials_path!==data?.trials_path ||
      next.market.close_ms!==data?.market.close_ms || next.status!==data?.status
    ballotVersion=book?.chart_ballots && /^[a-f0-9]{64}$/.test(version)?version:null
    acceptChart(next,hashes)
    const trialChange=studyClockHold || next.trialIssue!==data?.trialIssue ||
      JSON.stringify(next.filter_registration)!==JSON.stringify(data?.filter_registration)
    studyClockHold=false
    data=next
    if (data.sandbox && !accountModule) {
      accountModule=import('./account.js').then(({attach})=>attach(savableAnalysis,time,{
        analysisNotes,decision,reason,number,appendModelRecord,downloadJSON,desktopWindow
      }))
        .catch(()=>{accountModule=null})
    }
    // A first render can fail before it reveals the pages. Even an
    // identical verified snapshot must finish that interrupted render.
    if (changed || $('pages').hidden) render()
    else {
      health()
      if (page==='home') homeBallots()
      // Preserve an open analyst, question or chart while retrying the CSV.
      if (trialChange && (page==='home' || page==='test')) backtest()
      if (trialChange && page==='report' && !frozen) showReport()
    }
  } catch (error) {
    if (request!==controller) return
    // Retry only the first analysis transport deadline. An HTTP refusal,
    // rejected chart, trial timeout or later poll keeps its usual backoff.
    retryStartup=waitingAtStartup && controller.signal.aborted && error?.name==='AbortError' &&
      !document.hidden && navigator.onLine!==false
    chartFault=issue
    checking=false
    lost=true
    health()
    $('loading').textContent=retryStartup?'첫 응답이 늦어 잠시 후 한 번 더 확인합니다.':
      issue?'분석 오류 · '+issue+' 새로고침으로 다시 확인하세요.':
      '서버 연결 실패 · 비공개 프리뷰와 네트워크를 확인한 뒤 새로고침하세요.'
  } finally {
    clearTimeout(deadline)
    if (request!==controller) return
    request=null
    $('refresh').disabled=false
    const remaining = data && currentBar() ? data.market.close_ms+freshnessMs-Date.parse(data.asof) : 0
    let delay=lost ? (retryStartup?2500:30000) : data.pending.length ? 2500 :
      remaining ? Math.min(60000,remaining+2500) : 30000
    if (!lost) {
      if (data.peer_coverage?.collecting || data.source_coverage?.collecting) delay=Math.min(delay,2500)
      const retry=data.refresh_retry_ms
      if (Array.isArray(data.refresh_deferred) && data.refresh_deferred.length &&
          Number.isSafeInteger(retry) && retry>0 && retry<=15000)
        delay=Math.min(delay,Math.max(2500,retry))
      // Keep the usual in-flight poll and bar-expiry deadlines. An earlier
      // journal check only shortens an idle wait for a current chart.
      const journal=data.journal_refresh_ms
      if (remaining && !data.pending.length && Number.isSafeInteger(journal) && journal>0 && journal<delay)
        delay=Math.min(delay,Math.max(2500,journal))
      for (const wait of Object.values(data.market_waits||{})) {
        if (wait.source==='SCHEDULE' && Number.isInteger(wait.remaining_seconds) && wait.remaining_seconds>0)
          delay=Math.min(delay,wait.remaining_seconds*1000)
      }
    }
    if (!lost && data.trialIssue) delay=Math.min(delay,30000)
    // The upstream part of the round trip can precede asof. Credit at most
    // half a second of it, plus measured body verification and rendering.
    const early=!lost && sourceRefresh(data,delay,performance.now()-responseAt+Math.min(500,responseAt-started))
    timer=setTimeout(()=>{
      // A cancelled timer must not consume this slot. A replay of the same
      // response after the read must not keep shortening the ordinary poll.
      if (early) lastSourceClose=early.target
      refresh()
    },early?early.ms:delay)
  }
}
function choose(id, callback) {
  const buttons=Array.from($(id).children)
  buttons.forEach((b,i)=>b.onclick=()=>{
    for (const item of buttons) item.ariaPressed=String(item===b)
    callback(b,i)
  })
}
$('proposal-select').onchange=event=>{
  proposalChoices.set(selectedBook,Number(event.target.value))
  bookKey=null
  paperLedger()
}
choose('delay-cost', (_,i)=>{delayCost=i?'double_cost':'base';paperLedger()})
choose('paper-venue', b=>{selectedBook=b.dataset.venue;paperLedger()})
choose('topics', (_,i)=>{topic=i;news(true)})
choose('ranges', b=>{hours=Number(b.dataset.hours);priceChart()})
choose('costs', (_,i)=>{stress=i;backtest()})
$('dip-only').onchange=()=>{if (data?.trials) trialFills(data.trials[stress])}
$('review-dip').onclick=()=>{
  if (!data?.trials) return
  $('dip-only').checked=true
  trialFills(data.trials[stress])
  $('dip-only').focus({preventScroll:true})
  $('dip-filter').scrollIntoView({block:'center'})
}
$('zone').onclick=()=>{zone=zone?0:9;$('zone').textContent=zone?'KST':'UTC';render()}
function setupInstall() {
  const mode=matchMedia('(display-mode: standalone)')
  const button=$('install-app')
  let offer=null, installed=false, pending=false, message=''
  function update() {
    const app=mode.matches || navigator.standalone===true
    const ready=!app && !installed && navigator.onLine && !pending && !!offer
    button.hidden=!ready
    $('install-steps').hidden=app || installed || pending || ready
    $('install-status').textContent=app?'독립 앱 창에서 사용 중입니다.':
      installed?'브라우저에서 설치를 확인했습니다. 앱 목록에서 SPACE BAR를 열어 보세요.':
      !navigator.onLine?'연결이 끊겼습니다. 인터넷에 연결한 뒤 다시 시도하세요.':
      pending?'브라우저의 설치 창에서 선택해 주세요.':
      ready?'이 브라우저에서 바로 설치할 수 있습니다.':
      message || '기기에 맞는 설치 방법을 확인하세요.'
  }
  window.addEventListener('beforeinstallprompt',event=>{
    if (typeof event.prompt!=='function' || mode.matches || navigator.standalone===true) return
    event.preventDefault()
    offer=event
    installed=false
    message=''
    update()
  })
  window.addEventListener('appinstalled',()=>{
    installed=true
    offer=null
    update()
  })
  button.onclick=async ()=>{
    if (!offer || pending || button.hidden || !navigator.onLine) return
    const event=offer
    offer=null
    pending=true
    update()
    try {
      const choice=await event.prompt() ?? await event.userChoice
      message=choice?.outcome==='accepted'?'설치를 요청했습니다. 기기의 앱 목록에서 확인하세요.':
        '설치를 취소했습니다. 브라우저 메뉴에서 다시 시도할 수 있습니다.'
    } catch {
      message='설치 창을 열 수 없습니다. 브라우저 메뉴를 확인하세요.'
    } finally {
      pending=false
      update()
    }
  }
  mode.addEventListener('change',update)
  for (const name of ['online','offline','pageshow']) window.addEventListener(name,update)
  $('install').onclick=()=>{update();$('guide').showModal()}
  $('close-guide').onclick=()=>$('guide').close()
}
setupInstall()
$('refresh').onclick=refresh
// Freeze the report as a single snapshot. Polling must never splice two bars
// or a refreshed headline collection into a report being read or printed.
let frozen=null
function savableAnalysis() {
  if (!data?.trials || lost || checking || (data.status==='CURRENT' && !currentBar())) return null
  if (page==='report' && (!frozen || frozen.snapshot_id!==data.snapshot_id || frozen.status!==data.status)) return null
  return data
}
// Keep the live comparison outside the immutable print sheet and JSON.
// Each response creates new observation objects. Ignore audit-only timestamps
// and cache their evidence so the one-second clock never rescans the ledger.
const ledgerKeys=new WeakMap()
function ledgerKey(view) {
  if (!view) return null
  if (!ledgerKeys.has(view)) {
    // The top-level status ages independently. Retain nested verification states.
    const {status,chart_review,chart_coverage,chart_check,chart_reuse_blocker,...evidence}=view
    ledgerKeys.set(view,JSON.stringify(evidence,(key,value)=>key==='checked'?undefined:value))
  }
  return ledgerKeys.get(view)
}

function reportChanges(now) {
  const changed=[]
  const status=data.status==='CURRENT' && !currentBar(now)?'DELAYED':data.status
  if (status!==frozen.status || data.snapshot_id!==frozen.snapshot_id) changed.push('시세·분석')
  if (desktopWindow(data.history)!==desktopWindow(frozen.history)) changed.push('CSV 분석 범위')
  const chartKey=view=>JSON.stringify([view.chart_incidents,view.chart_continuity,Object.keys(venueLabel).map(venue=>{
    const wait=view.market_waits?.[venue]
    return wait && [wait.source,wait.reason,wait.remaining_seconds===null,wait.local_blocker]
  })])
  if (chartKey(data)!==chartKey(frozen)) changed.push('차트 수집 상태')
  if (JSON.stringify(visibleComparison(now))!==JSON.stringify(frozen.comparison)) changed.push('거래소 비교')
  const news=visibleNews(now)
  if (JSON.stringify(news.news_health)!==JSON.stringify(frozen.news_health) ||
      JSON.stringify(news.news)!==JSON.stringify(frozen.news)) changed.push('뉴스')
  const observed=visibleObservations(now)
  for (const [venue,label] of Object.entries(venueLabel)) {
    const issued=frozen.observations[venue]
    if (observed[venue]?.status!==issued?.status || observed[venue]?.chart_review!==issued?.chart_review ||
        JSON.stringify(observed[venue]?.chart_coverage)!==JSON.stringify(issued?.chart_coverage) ||
        priceEvidence(observed[venue])!==priceEvidence(issued) ||
        ledgerKey(data.observations?.[venue])!==ledgerKey(issued))
      changed.push(label+' 모의 원장')
  }
  return changed
}

function reportState() {
  const box=$('report-state')
  const paused=lost || checking
  const changes=paused?[]:reportChanges(viewTime())
  const state=paused?'unavailable':changes.length?'changed':'fixed'
  const title=chartFault?faultTitle+' · 변경 확인 불가':paused?(lost?'연결 끊김 · 변경 확인 불가':'재연결 확인 중'):changes.length?
    '작성 후 변경된 항목 · '+changes.join(' / '):'작성 시점 고정'
  const detail=chartFault?'검증된 차트를 받을 때까지 다시 작성할 수 없습니다.':paused?'연결을 확인할 때까지 다시 작성할 수 없습니다.':
    changes.length?'현재 불러온 자료를 반영하려면 ‘다시 작성’을 누르세요.':'새 자료를 불러와도 보고서는 자동으로 바뀌지 않습니다.'
  const message='본문과 내보내기는 '+time(frozen.display_asof,true,true)+' '+$('zone').textContent+' 기준입니다. '+detail
  if (box.dataset.state!==state) box.dataset.state=state
  if ($('report-state-title').textContent!==title) $('report-state-title').textContent=title
  if ($('report-state-detail').textContent!==message) $('report-state-detail').textContent=message
  box.hidden=false
}

function reportTrend(prices,closeMs,view) {
  const coverage=view?.chart_coverage
  const gaps=(view?.chart_gaps||[]).filter(g=>g.close_ms>closeMs-prices.length*300000)
  const latest=gaps.at(-1)
  const zoneLabel=$('zone').textContent
  const stamp=i=>time(closeMs-(prices.length-1-i)*300000).slice(5)
  const first=prices[0], last=prices.at(-1), delta=signed((last/first-1)*100)
  const low=Math.min(...prices), high=Math.max(...prices)
  const label='BTC / USDT · 6시간 종가 추이 · '+number(first)+' → '+number(last)+' USDT · '+delta
  const extreme=(name,value)=>'<span>'+name+' <b>'+number(value)+'</b> · '+stamp(prices.indexOf(value))+'</span>'
  return '<figure class="report-chart"><figcaption class="row"><b>6시간 종가 추이 · '+zoneLabel+'</b>'+
    '<span>'+number(first)+' → '+number(last)+' USDT · <b>'+delta+'</b></span></figcaption>'+
    curve(prices,null,label)+
    '<div class="row trend-times"><span>'+stamp(0)+'</span><span>'+stamp(prices.length-1)+'</span></div>'+
    '<div class="row trend-range">'+(low===high?'모든 종가 동일 · '+number(low)+' USDT':
      extreme('최저 종가',low)+extreme('최고 종가',high))+'</div>'+
    (coverage?'<p class="trend-coverage">종가 '+prices.length+'개 · '+coverageText(coverage,closeMs,prices.length)+'</p>':'')+
    (latest?'<p class="trend-gap"><b>최근 복구 봉 · '+time(latest.close_ms)+' 마감</b><br>'+
      gapLines(latest,time).join('<br>')+'</p>':'')+
    '</figure>'
}

function reportTrials(trials,history,impact) {
  const base=trials[0]
  return '<div id="report-trials"><h3>과거 전략 검증 · CSV</h3>'+
    (history.desktop?'<p>'+desktopWindow(history)+'</p>':'')+
    '<p>판단 봉 시작 시각 '+time(base.first)+' ~ '+time(base.last)+' '+$('zone').textContent+
    ' · 초기 '+number(base.initial,0)+' USDT · '+base.checks.checked_bars+'회 대조</p>'+
    impactTable(trials,impact,true)+'</div>'
}

function showReport() {
  const unavailable=!frozen && (!data.trials || studyClockHold)
  $('print').disabled=$('json').disabled=unavailable
  if (unavailable) {
    $('report-state').hidden=true
    $('sheet').textContent=studyClockHold?studyClockNotice:data.trialIssue
    return
  }
  if (!frozen) {
    const {history,market,source,status,asof,trials}=data
    const now=viewTime()
    frozen={snapshot_id:data.snapshot_id,symbol:data.symbol,asof,source:status==='HISTORY'?'CSV':source,
      status:chartFault?'UNVERIFIED':lost || checking?'OFFLINE':status==='CURRENT'&&!currentBar(now)?'DELAYED':status,history,
      market:{...market,bars:undefined,rule_inputs:ruleInputs(market.bars)},
      trials:trials.map(t=>({...t,equity:undefined,filter_study:visibleFilterStudy(t.filter_study)})),
      filter_registration:visibleFilterStudy(trials[0].filter_study)?data.filter_registration:undefined,
      display_asof:new Date(now).toISOString(),...visibleNews(now),
      observations:visibleObservations(now),comparison:visibleComparison(now),market_waits:data.market_waits||{},
      chart_incidents:data.chart_incidents||{},chart_continuity:data.chart_continuity,
      close:market.bars.at(-1).close,closes_6h:market.bars.slice(-73).map(b=>b.close),
      evaluation:data.evaluation, cost_impact:data.cost_impact, trial_digest:data.trials_path.split('/').at(-1),
      paper_only:true,orders_enabled:false,validated_edge:false}
  }
  reportState()
  const {market,close,source,asof,status,trials,comparison}=frozen
  const crossCheck=comparison.status==='PAIRED' ?
    '<div id="report-venues"><h3>거래소별 규칙 판단</h3><p>OKX 종가 '+number(comparison.reference_close)+' USDT · Bybit 차이 '+bp(comparison.difference_bps)+
    ' · '+comparison.paired_bars+'개 봉 시각 일치 · OKX 규칙 판단 '+decision[comparison.reference_verdict]+
    ' (비교용)'+receiptLine(comparison)+'</p><p>'+pairVolume(comparison,market)+'</p>'+pairEvidence(comparison)+'</div>' : ''
  const {meeting,models,metrics:m}=market
  const {commander,agents}=meeting.analysis
  const labels={CURRENT:'수집 확인',HISTORY:'과거 자료',DELAYED:'수집 지연',OFFLINE:'연결 끊김',UNVERIFIED:'차트 검증 실패 · 이전 자료'}
  const base=trials[0]
  const prices=frozen.closes_6h
  const chart=reportTrend(prices,market.close_ms,frozen.observations.bybit)
  const windows=trials.map(({drawdown:d},i)=>'<p>'+(i?'비용 2배':'기본 비용')+' · '+
    (d?'고점 '+time(d.peak_close_ms)+' → 저점 '+time(d.trough_close_ms)+' · '+number(d.change,4)+' USDT · ':'')+
    drawdownPeriod(d)+'</p>').join('')
  const votes=agents.map(v=>'<div><b>'+v.agent+'</b><small>'+role[v.agent]+' · '+decision[v.decision]+'</small></div>').join('')
  const notes=analysisNotes({...market,close})
  $('sheet').innerHTML='<div class="row"><strong>SPACE BAR</strong><small>연구 전용 · 실제 주문 차단</small></div>'+
    '<h2>BTC / USDT 시장 분석</h2><p>'+source+receiptLine(market)+' · '+labels[status]+' · 5분봉 마감 '+time(market.close_ms)+' · 자료 조회 '+time(asof,true,true)+' '+$('zone').textContent+
    '<br>보고서 작성 기준 '+time(frozen.display_asof,true,true)+' '+$('zone').textContent+' · 모든 상태는 작성 당시 기준입니다.</p>'+
    '<h3>시장 요약</h3>'+stats([['종가 (USDT)',number(close)],['MA 20',number(m.sma20)],['MA 50',number(m.sma50)],['MA 200',number(m.sma200)]])+
    chart+'<p id="report-studies">'+studyLabel(market.studies.points.at(-1))+' · 확정봉 '+market.studies.lookback+'개 기준</p>'+
    '<p>직전 20개 봉 대비 거래량 '+(m.volume_ratio===null?'산출 불가':number(m.volume_ratio)+'배')+' · 실현 변동성 '+number(m.realized_volatility*100,3)+'% · '+(commander.risk_veto?'변동성 한도 초과':'변동성 한도 이내')+'</p>'+
    '<p id="report-continuity" hidden></p><div id="report-price-checks" class="price-checks" hidden></div><p id="report-incidents" hidden></p><p id="report-waits" hidden></p><p id="report-news"></p><p id="report-feeds" hidden></p>'+
    '<div id="report-rules"><h3>규칙 기반 회의 결론 · '+decision[meeting.verdict]+'</h3><div class="vote-list">'+votes+'</div>'+
    '<p>상승 '+commander.long_votes+'표 · 하락 '+commander.short_votes+'표 · 관망 '+(agents.length-commander.long_votes-commander.short_votes)+'표. '+reason[meeting.review]+'</p>'+
    '<p id="report-rule-inputs">ECHO · '+notes.ECHO+'<br>PULSE · '+notes.PULSE+'</p></div>'+
    crossCheck+'<h3>로컬 AI 교차 검토 · '+(models?decision[models.decision]:'미제공')+'</h3><div id="report-models"></div><p>모델 의견은 참고용이며 모의 체결에 반영되지 않습니다.</p>'+
    reportRisk(frozen.observations)+
    reportPolls(frozen.observations)+
    reportJournalNews(frozen.observations)+
    reportDirections(frozen.observations)+
    reportClosedTrades(frozen.observations)+
    reportDelayed(frozen.observations)+
    reportConsensus(frozen.observations)+
    reportForwardErrors(frozen.observations)+
    reportTrials(trials,frozen.history,frozen.cost_impact)+
    '<div id="report-drawdown"><b>최대 낙폭 구간 · 마감 시각 '+$('zone').textContent+'</b>'+windows+'</div>'+
    '<div id="report-folds">'+foldReview(base,true)+'</div>'+
    '<div id="report-assumptions">'+
    (frozen.evaluation?'<p id="report-evaluation">AI 예측 검증 · 별도 CSV 전체 · 결과 확인 '+count(frozen.evaluation.windows)+'개<br>'+
      fitSummary(frozen.evaluation)+' · 해당 방향의 투표 기준에 도달할 수 없는 모델이 2개 이상인 구간입니다.</p>'+
      '<div class="proposal-review" id="report-review">'+meetingReview(frozen.evaluation,'전체 기간')+'</div>'+
      reportClassErrors(frozen.evaluation)+reportBallots(frozen.evaluation):'')+
    '<p>다음 봉 시가 체결을 가정합니다. 기본 수수료 '+base.costs.fee_bps+'bp, 슬리피지 '+base.costs.slippage_bps+'bp, 호가 간격 '+base.costs.spread_bps+'bp를 적용했습니다. 미청산 잔량은 마지막 종가로 평가합니다.</p>'+
    '<p class="caution">과거 모의 결과이며 실거래 수익이 아닙니다. 전략의 수익성이 검증되지 않았습니다. 투자 권유나 미래 수익 보장을 제공하지 않습니다.</p></div>'
  appendModelRecord($('report-models'),market,frozen.observations.bybit)
  $('report-continuity').hidden=!frozen.chart_continuity
  $('report-continuity').textContent=continuityText(frozen.chart_continuity)
  showPriceChecks('report-price-checks',frozen.observations)
  const records=chartIncidents(frozen.chart_incidents)
  $('report-incidents').hidden=!records.length
  $('report-incidents').textContent=records.map(r=>'조회 당시 '+r.title+' · '+$('zone').textContent+'\n'+r.rows.map(pair=>pair.join(' ')).join(' · ')).join('\n')
  showNotices('report-waits',marketWaitMessages(frozen))
  const feed=frozen.news
  const check=frozen.news_health
  const revised=feed?.articles.filter(item=>item.change==='REVISED' && hasHeadlineReceipt(item,feed)).length
  $('report-news').textContent='뉴스 · '+newsState(check,feed)+
    (feed?' · '+feed.articles.length+'건 · 수집 '+time(feed.observed)+' '+$('zone').textContent:'')+
    (feed?.articles.length?' · 전체 목록 기준 · '+headlineSources(feed.articles):'')+
    (revised?' · 수집 당시 제목 변경 '+revised+'건':'')+
    ' · 매매 판단에 미사용'
  const sources=sourceResults(check)
  $('report-feeds').hidden=!sources.length
  $('report-feeds').textContent=sources.length?'출처 확인 '+time(check.checked)+' '+$('zone').textContent+
    ' · 표시 전 검증 결과 / '+sources.map(s=>s.text).join(' / '):''
}
$('reissue').onclick=()=>{frozen=null;showReport()}
$('print').onclick=()=>window.print()
function downloadJSON(report,filename) {
  const a=document.createElement('a')
  a.href=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)],{type:'application/json'}))
  a.download=filename
  a.click()
  setTimeout(()=>URL.revokeObjectURL(a.href),1000)
}
$('json').onclick=()=>downloadJSON(frozen,'SPACE-BAR-BTCUSDT-'+frozen.market.close_ms+'.json')
window.onhashchange=navigate
document.addEventListener('visibilitychange',()=>{
  if (document.hidden) interrupt(false)
  else refresh()
})
window.addEventListener('pagehide',()=>interrupt(false))
window.addEventListener('pageshow',event=>{
  if (!event.persisted) return
  // Another document in this tab may have seen a later live window.
  const saved=readCheckpoint()
  if (saved && (!data || saved.asof_ms>Date.parse(data.asof)) &&
      saved.close_ms>=(lastLive?.close_ms||0)) restored=saved
  refresh()
})
window.addEventListener('online',refresh)
window.addEventListener('offline',()=>{
  interrupt(true)
  timer=setTimeout(refresh,30000)
})
setInterval(clockTick,1000)
navigate()
refresh()
if ('serviceWorker' in navigator) navigator.serviceWorker.register('/worker.js').catch(()=>{})
