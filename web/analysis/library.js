// Shared with the downloaded reader. This module must stay self-contained:
// no network, account, storage or trading APIs are available in the reader.
const researchers=['ATLAS','NOVA','CHART','WHALE','PULSE','QUANT','FLOW','HUNTER','STRATEGY',
  'SHIELD','DEVIL','EXECUTOR','AUDITOR','MEMORY','SECRETARY']
export const purposes={
  MARKET:['정기 시장 브리핑','ATLAS'],CANDIDATE:['신규 투자 후보','HUNTER'],
  ASSET:['특정 종목 분석','CHART'],EMERGENCY:['긴급 시장 대응','SHIELD'],
  POSITION:['보유 포지션 검토','EXECUTOR'],LOSS:['손실 원인 분석','MEMORY'],
  STRATEGY:['전략 개발','STRATEGY'],WEEKLY:['주간 성과 평가','AUDITOR'],
  MONTHLY:['월간 투자위원회','AUDITOR'],DIRECT:['사용자 직접 소집','ATLAS']
}
const regimes={UP:'상승장',DOWN:'하락장',RANGE:'횡보장'}
const conclusions={HALTED:'거래 중지',RISK_LIMIT:'위험 한도 초과',INSUFFICIENT:'자료 부족',
  WAIT:'관망',MORE_ANALYSIS:'추가 분석 필요'}
export const libraryRoles=researchers, libraryRegimes=regimes, libraryDecisions=conclusions
const purposeOrder=Object.keys(purposes)
export const libraryPurposes=Object.fromEntries(purposeOrder.map(key=>[key,purposes[key][0]]))

const exact=(obj,keys)=>obj && typeof obj==='object' && !Array.isArray(obj) &&
  Object.keys(obj).length===keys.length && keys.every(k=>Object.hasOwn(obj,k))
const code=(dict,value)=>typeof value==='string' && Object.hasOwn(dict,value)
export const validPurposes=values=>Array.isArray(values) && values.length>0 && values.length<=purposeOrder.length &&
  values.every((key,i)=>code(purposes,key) && (!i || purposeOrder.indexOf(key)>purposeOrder.indexOf(values[i-1])))

// A stopped journal may use one extra slot after 1,000 ordinary events,
// 16 protective events and the emergency stop. Only the last receipt can
// span multiple pages. Its immediately preceding slot belongs to the stop.
const maxPerAudit=24, maxFinalAudit=1000, maxEvents=1017, maxVersion=maxEvents+1, maxBytes=2*1024*1024
const finalHead=n=>Number.isSafeInteger(n) && n>=3 && n<=maxVersion
const ordinary=(n,head)=>head===null || n<head-1
const auditLimit=(n,head)=>n===head?maxFinalAudit:maxPerAudit
const committeeSeq=r=>r?.assessment?.audit_seq, submissionSeq=r=>r?.audit_seq, paperSeq=r=>r?.signal?.audit_seq

// Only the authenticated export supplies a verified sealed head. A file
// projects just one kind of subject, so count that subset, never the full
// receipt. Keep ordinary V1 projections byte-for-byte unchanged.
function finalFields(items,head,receipt) {
  if (head===null) return {}
  if (!finalHead(head)) throw Error()
  const count=items.filter(r=>receipt(r)===head).length
  if (count<=maxPerAudit && !(receipt===committeeSeq && head===maxVersion && count)) return {}
  return {audit_final:{seq:head,count}}
}
function fileShape(doc,keys,items,receipt) {
  if (exact(doc,keys)) return true
  if (!exact(doc,[...keys,'audit_final']) || !exact(doc.audit_final,['seq','count']) || !Array.isArray(items)) return false
  const {seq,count}=doc.audit_final
  return finalHead(seq) && (receipt===committeeSeq || seq===doc.version) &&
    Number.isSafeInteger(count) && count<=maxFinalAudit &&
    finalFields(items,seq,receipt).audit_final?.count===count
}

export function validCommitteeRows(doc,version,before=null,finalVersion=null) {
  const interval=300000, kstOffset=9*3600000
  if (finalVersion!==null && (!finalHead(finalVersion) || finalVersion!==version)) return false
  const seq=n=>Number.isSafeInteger(n) && n>0 && n<=version && (before===null || n<before)
  const stamp=n=>Number.isSafeInteger(n) && n>0 && n<=8640000000000000-kstOffset
  if (!exact(doc,['format','asof_ms','total','items']) || doc.format!=='SPACE_BAR_COMMITTEE_V1' ||
      !stamp(doc.asof_ms) || !Number.isSafeInteger(doc.total) || doc.total<0 ||
      doc.total>version || (before!==null && doc.total>=before) ||
      !Array.isArray(doc.items) || doc.items.length>doc.total) return false
  const fields=['seq','initial_seq','finish_seq','created_ms','finished_ms','close_ms','regime',
    'decision','shield_veto','assessment']
  const score=['audit_seq','recorded_ms','start_ms','end_ms','change_pct']
  const meetings=new Set(), assessments=new Map()
  for (const [i,r] of doc.items.entries()) {
    if (!(exact(r,fields) || (exact(r,[...fields,'purposes']) && validPurposes(r.purposes))) ||
        ![r.initial_seq,r.seq,r.finish_seq].every(seq) || !ordinary(r.finish_seq,finalVersion) ||
        !(r.initial_seq<r.seq && r.seq<r.finish_seq) ||
        ![r.close_ms,r.created_ms,r.finished_ms].every(stamp) || r.close_ms%interval!==0 ||
        r.created_ms<r.close_ms || r.created_ms>=r.close_ms+interval ||
        r.finished_ms<r.created_ms || r.finished_ms>doc.asof_ms ||
        (i && (r.finish_seq>=doc.items[i-1].initial_seq || r.finished_ms>doc.items[i-1].created_ms)) ||
        !code(regimes,r.regime) || !code(conclusions,r.decision) || typeof r.shield_veto!=='boolean' ||
        (r.decision==='RISK_LIMIT' && !r.shield_veto) ||
        (r.shield_veto && ['WAIT','MORE_ANALYSIS'].includes(r.decision))) return false
    for (const n of [r.initial_seq,r.seq,r.finish_seq]) meetings.add(n)
    const a=r.assessment
    if (a===null && finalVersion!==null && before===null) return false
    if (a!==null) {
      if (!exact(a,score) || !seq(a.audit_seq) || a.audit_seq<=r.seq ||
          (!ordinary(a.audit_seq,finalVersion) && (before!==null || a.audit_seq!==finalVersion)) ||
          ![a.start_ms,a.end_ms,a.recorded_ms].every(stamp) ||
          a.start_ms!==r.close_ms+interval || a.end_ms!==a.start_ms+6*interval ||
          a.recorded_ms<a.end_ms || a.recorded_ms>doc.asof_ms ||
          (a.audit_seq<r.finish_seq?a.recorded_ms>r.finished_ms:a.recorded_ms<r.finished_ms) ||
          !Number.isFinite(a.change_pct) || a.change_pct<=-100) return false
      const batch=assessments.get(a.audit_seq)
      if (batch && (batch.time!==a.recorded_ms || batch.count>=auditLimit(a.audit_seq,finalVersion))) return false
      assessments.set(a.audit_seq,{time:a.recorded_ms,count:(batch?.count||0)+1})
    }
  }
  return !Array.from(assessments.keys()).some(n=>meetings.has(n))
}

// Necessary conditions from analysis_team_review._decision. The V1 file has
// final votes but no policy or missing-input details. In particular, a halt
// or an insufficient-data result can precede a directional disagreement.
function plausibleDecision({decision,shield_veto},opinions) {
  const status=name=>opinions[researchers.indexOf(name)].status
  if (status('SHIELD')!=='OBSERVED') {
    if (!shield_veto) return false
    if (status('SHIELD')==='ERROR') return decision==='HALTED'
    return decision==='INSUFFICIENT' || decision==='HALTED'
  }
  if (decision!=='WAIT' && decision!=='MORE_ANALYSIS') return true
  if (status('EXECUTOR')!=='OBSERVED' ||
      ['CHART','ATLAS','DEVIL'].some(name=>!['OBSERVED','PARTIAL'].includes(status(name)))) return false
  return opinions.some(row=>row.direction!=='WAIT')===(decision==='MORE_ANALYSIS')
}

export function validLibrary(doc) {
  const keys=['format','source','symbol','interval_ms','paper_only','orders_enabled','used_for_book','archive','details']
  if (!fileShape(doc,keys,doc?.archive?.items,committeeSeq) ||
      doc.format!=='SPACE_BAR_LIBRARY_V1' || doc.source!=='BYBIT' || doc.symbol!=='BTCUSDT' ||
      doc.interval_ms!==300000 || doc.paper_only!==true || doc.orders_enabled!==false || doc.used_for_book!==false ||
      !validCommitteeRows(doc.archive,doc.audit_final?.seq??maxEvents,null,doc.audit_final?.seq) || !Array.isArray(doc.details) ||
      doc.details.length!==doc.archive.items.length) return false
  const prices=new Map(), times=[]
  for (const [i,item] of doc.archive.items.entries()) {
    const d=doc.details[i], a=item.assessment
    if (!exact(d,['seq','opening','closing','opinions']) || d.seq!==item.seq ||
        !Array.isArray(d.opinions) || d.opinions.length!==researchers.length) return false
    for (const [index,row] of d.opinions.entries()) {
      if (!exact(row,['agent','status','direction']) || row.agent!==researchers[index] ||
          !['OBSERVED','PARTIAL','INSUFFICIENT','ERROR'].includes(row.status) ||
          !['LONG','SHORT','WAIT'].includes(row.direction) ||
          (row.status!=='OBSERVED' && row.direction!=='WAIT')) return false
    }
    if (!plausibleDecision(item,d.opinions)) return false
    // The RESEARCH/REVISE timestamp is not exported. It may be anywhere
    // between the candle close and REVIEW, even after another same-bar vote.
    times.push([item.initial_seq,item.close_ms,item.created_ms],
      [item.seq,item.created_ms],[item.finish_seq,item.finished_ms])
    if (!a) {
      if (d.opening!==null || d.closing!==null) return false
      continue
    }
    if (![d.opening,d.closing].every(n=>Number.isFinite(n) && n>0) ||
        100*(d.closing/d.opening-1)!==a.change_pct) return false
    const pair=prices.get(a.start_ms)
    if (pair && (pair.opening!==d.opening || pair.closing!==d.closing)) return false
    prices.set(a.start_ms,d)
    times.push([a.audit_seq,a.recorded_ms])
  }
  // A nondecreasing journal is feasible iff its earliest possible time at
  // each sequence fits that event's bounds. Single timestamps are exact.
  let earliest=0
  for (const [,start,end=start] of times.sort((a,b)=>a[0]-b[0])) {
    earliest=Math.max(earliest,start)
    if (earliest>end) return false
  }
  return true
}

// A checksum catches copy errors. It is not proof of origin. Files are never
// submitted to the service, restored to the journal, or used to make decisions.
export async function checksum(text) {
  const bytes=new TextEncoder().encode(text)
  const hash=await crypto.subtle.digest('SHA-256',bytes)
  return [...new Uint8Array(hash)].map(n=>n.toString(16).padStart(2,'0')).join('')
}
async function envelope(format,doc,limit) {
  const content=JSON.stringify(doc)
  const sha256=await checksum(content)
  const file='{"format":"'+format+'","sha256":"'+sha256+'","document":'+content+'}'
  // The entire whitelist is ASCII.
  if (file.length>limit) throw Error()
  return file
}

async function readEnvelope(file,limit,format,encode) {
  if (!(file instanceof Blob) || file.size<1 || file.size>limit) throw Error()
  const text=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(await file.arrayBuffer())
  const data=JSON.parse(text)
  // Reject duplicate keys, trailing data, alternate encodings and extra fields.
  if (!exact(data,['format','sha256','document']) || data.format!==format ||
      typeof data.sha256!=='string' || !/^[0-9a-f]{64}$/.test(data.sha256) ||
      await encode(data.document)!==text) throw Error()
  return data.document
}

const fileFormat='SPACE_BAR_LIBRARY_FILE_V1'
function libraryFile(doc) {
  if (!validLibrary(doc)) throw Error()
  return envelope(fileFormat,doc,maxBytes)
}

export async function encodeLibrary(doc,finalVersion=null) {
  // The server returns the original narrow projection. A payload cannot
  // opt itself into the wider batch limit.
  if (Object.hasOwn(doc,'audit_final')) throw Error()
  return libraryFile({...doc,...finalFields(doc.archive.items,finalVersion,committeeSeq)})
}

export async function readLibrary(file) {
  const doc=await readEnvelope(file,maxBytes,fileFormat,libraryFile)
  if (!doc.archive.items.length) throw Error()
  return doc
}

// The older file remains the sole source of opinions and prices. A second
// trial can supply a search key, never a journal key, score or instruction.
const referenceFormat='SPACE_BAR_REFERENCE_FILE_V1', referenceBytes=512
function checkReference(cutoff,regime) {
  if (!Number.isSafeInteger(cutoff) || cutoff<=0 || cutoff%300000 ||
      cutoff>8640000000000000-32400000 || !code(regimes,regime)) throw Error()
}

export async function encodeMemoryReference(cutoff_ms,regime) {
  checkReference(cutoff_ms,regime)
  return envelope(referenceFormat,{source:'BYBIT',symbol:'BTCUSDT',interval_ms:300000,cutoff_ms,regime},referenceBytes)
}

export async function readMemoryReference(file) {
  return readEnvelope(file,referenceBytes,referenceFormat,doc=>encodeMemoryReference(doc.cutoff_ms,doc.regime))
}

export function libraryGrade(row,opinion) {
  // Compare only with the REVIEW window. A WAIT is never a failed forecast.
  if (opinion.status!=='OBSERVED' || opinion.direction==='WAIT' || !row.assessment) return null
  const change=row.closing/row.opening-1
  return opinion.direction==='LONG'?change>0:change<0
}

export function archiveState(row,asof) {
  return row.assessment?'scored':row.close_ms+7*300000<=asof?'due':'pending'
}

export function libraryAt(doc,atMs=doc.archive.asof_ms) {
  if (!Number.isSafeInteger(atMs) || atMs<1 || atMs>doc.archive.asof_ms) throw Error()
  const rows=[]
  for (const [i,item] of doc.archive.items.entries()) {
    if (item.finished_ms>atMs) continue
    const d=doc.details[i], visible=item.assessment?.recorded_ms<=atMs
    const row={...item,opinions:d.opinions,assessment:visible?item.assessment:null,
      opening:visible?d.opening:null,closing:visible?d.closing:null}
    rows.push({...row,state:archiveState(row,atMs)})
  }
  return rows
}

// Mirror the server's exclusive MEMORY cutoff. Neither the count of later
// meetings nor results filed at the boundary are part of this projection.
export function memoryBefore(library,{cutoff_ms,regime},agent) {
  checkReference(cutoff_ms,regime)
  if (!researchers.includes(agent) || !validLibrary(library)) throw Error()
  const asof_ms=Math.min(library.archive.asof_ms,cutoff_ms-1)
  const repeated={LONG:[],SHORT:[]}, rows=[]
  let vetoes=0, hits=0, misses=0, nextStart=Infinity
  for (const row of libraryAt(library,asof_ms)) {
    if (row.regime!==regime) continue
    if (row.shield_veto) vetoes++
    const opinion=row.opinions.find(o=>o.agent===agent)
    // Newest eligible observation wins, irrespective of outcome. Windows
    // have equal duration, so comparing the nearest selected start suffices.
    const reason=opinion.status!=='OBSERVED'?'UNOBSERVED':
      opinion.direction==='WAIT'?'WAIT':!row.assessment?'UNSCORED':
      row.assessment.end_ms>nextStart?'OVERLAP':'INCLUDED'
    const grade=reason==='INCLUDED'?libraryGrade(row,opinion):null
    if (grade!==null) {
      nextStart=row.assessment.start_ms
      if (grade) hits++
      else {
        misses++
        repeated[opinion.direction].push(row.seq)
      }
    }
    rows.push({...row,opinion,reason,grade})
  }
  return {asof_ms,cutoff_ms,regime,agent,vetoes,hits,misses,repeated,rows}
}

// Independent of the 15-person archive. Only validated, scored V26 submissions
// can leave the authenticated history, never private journal IDs or raw inputs.
const submissionFormat='SPACE_BAR_SUBMISSION_FILE_V1'
const analysts=['ATLAS','ORBIT','ECHO','PULSE','QUANT','APEX','COMMANDER']
const submissionStamp=n=>Number.isSafeInteger(n) && n>0 && n<=8640000000000000-32400000
function validBallots(rows) {
  if (!Array.isArray(rows) || rows.length!==analysts.length) return false
  for (const [i,r] of rows.entries()) {
    if (!exact(r,['agent','status','direction']) || r.agent!==analysts[i] ||
        !['LONG','SHORT','WAIT'].includes(r.direction) ||
        (r.status!=='COMPLETE' && r.direction!=='WAIT')) return false
    if (r.status==='ERROR') continue
    if (r.agent==='QUANT') {
      if (r.status!=='ABSTAIN') return false
    } else if (r.status!=='COMPLETE' && !(r.agent==='ORBIT' && r.status==='INSUFFICIENT')) return false
    if (r.agent==='APEX' && r.direction!=='WAIT') return false
  }
  const chair=rows.at(-1), votes=rows.slice(0,-1)
  if (votes.some(r=>r.status==='ERROR')!==(chair.status==='ERROR')) return false
  // The veto is not archived. Only test necessary conditions for a direction.
  return chair.direction==='WAIT' ||
    (votes.filter(r=>r.direction===chair.direction).length>=3 &&
      votes.every(r=>r.direction==='WAIT' || r.direction===chair.direction) &&
      (chair.direction!=='LONG' || rows[1].direction==='LONG'))
}

function validateSubmissions(doc) {
  const interval=300000
  const seq=n=>Number.isSafeInteger(n) && n>0 && n<=doc.version
  if (!fileShape(doc,['source','symbol','version','asof_ms','items'],doc?.items,submissionSeq) ||
      doc.source!=='BYBIT' || doc.symbol!=='BTCUSDT' || !submissionStamp(doc.asof_ms) ||
      !seq(doc.version) || doc.version>maxVersion || !Array.isArray(doc.items) ||
      !doc.items.length || doc.items.length>=doc.version) throw Error()
  const head=doc.audit_final?.seq??null
  const prices=new Map(), times=new Map(), batches=new Map()
  for (const [i,r] of doc.items.entries()) {
    if (!exact(r,['seq','close_ms','published_ms','start_ms','end_ms','audit_seq','recorded_ms','open','close','rows']) ||
        !seq(r.seq) || r.seq>maxEvents || !seq(r.audit_seq) || r.seq>=r.audit_seq || (i && r.seq>=doc.items[i-1].seq) ||
        !ordinary(r.seq,head) || (!ordinary(r.audit_seq,head) && r.audit_seq!==head) ||
        ![r.close_ms,r.published_ms,r.start_ms,r.end_ms,r.recorded_ms].every(submissionStamp) ||
        r.close_ms%interval || r.published_ms<r.close_ms || r.published_ms>=r.start_ms ||
        r.start_ms!==r.close_ms+interval || r.end_ms!==r.start_ms+6*interval ||
        r.recorded_ms<r.end_ms || r.recorded_ms>doc.asof_ms ||
        ![r.open,r.close].every(n=>Number.isFinite(n) && n>0 && n<=Number.MAX_SAFE_INTEGER) ||
        !validBallots(r.rows)) throw Error()
    const change=100*(r.close/r.open-1), pair=prices.get(r.start_ms)
    if (!Number.isFinite(change) || change<=-100 ||
        (pair && (pair.open!==r.open || pair.close!==r.close))) throw Error()
    prices.set(r.start_ms,r)
    // Every submission on one receipt must share its timestamp.
    const count=batches.get(r.audit_seq) || 0
    if (times.has(r.seq) || count>=auditLimit(r.audit_seq,head) ||
        (times.has(r.audit_seq) && (!count || times.get(r.audit_seq)!==r.recorded_ms))) throw Error()
    batches.set(r.audit_seq,count+1)
    times.set(r.seq,r.published_ms)
    times.set(r.audit_seq,r.recorded_ms)
  }
  const order=[...times.keys()].sort((a,b)=>a-b)
  if (order.some((n,i)=>i && times.get(n)<times.get(order[i-1]))) throw Error()
}

function submissionFile(doc) {
  validateSubmissions(doc)
  return envelope(submissionFormat,doc,maxBytes)
}

// V1 does not carry a regime. Work only with this file's validated ballots,
// in descending publication order, before the optional exclusive cutoff.
export function submissionPatterns(doc,agent,cutoff_ms=null,number=null) {
  if (!analysts.includes(agent) || (cutoff_ms!==null && !submissionStamp(cutoff_ms)) ||
      (number!==null && (!Number.isSafeInteger(number) || number<1))) throw Error()
  validateSubmissions(doc)
  const rows=[], repeated={LONG:[],SHORT:[]}, seen=new Set()
  let hits=0, misses=0, neutral=0, duplicates=0, overlaps=0, nextStart=Infinity
  for (const row of doc.items) {
    if ((cutoff_ms!==null && row.recorded_ms>=cutoff_ms) || (number!==null && row.seq!==number)) continue
    const vote=row.rows[analysts.indexOf(agent)]
    let reason, grade=null
    if (vote.status!=='COMPLETE' || vote.direction==='WAIT') {
      reason=vote.status==='COMPLETE'?'WAIT':'UNOBSERVED'
      neutral++
    } else if (seen.has(row.start_ms)) {
      reason='DUPLICATE'
      duplicates++
    } else {
      // A neutral ballot cannot displace a direction. Only included intervals
      // block an older one, and touching endpoints share no candles.
      seen.add(row.start_ms)
      if (row.end_ms>nextStart) {
        reason='OVERLAP'
        overlaps++
      } else {
        reason='INCLUDED'
        nextStart=row.start_ms
        grade=vote.direction==='LONG'?row.close>row.open:row.close<row.open
        if (grade) hits++
        else {
          misses++
          repeated[vote.direction].push(row.seq)
        }
      }
    }
    rows.push({...row,rows:[vote],reason,grade})
  }
  return {agent,rows,hits,misses,neutral,duplicates,overlaps,repeated}
}

// Call only after validHistory has matched this full response to the active
// journal and session. Reconcile the fields deliberately dropped by projection.
export async function encodeSubmissionLibrary(history,version,finalVersion=null) {
  if (!exact(history,['audit','asof_ms']) || !submissionStamp(history.asof_ms) ||
      !Number.isSafeInteger(version) || version<0 || version>maxVersion) throw Error()
  const {audit,asof_ms}=history, items=[]
  if (audit?.paper_only!==true || audit.orders_enabled!==false || audit.used_for_book!==false ||
      !Array.isArray(audit.items) || audit.items.length!==audit.total || audit.total>version ||
      (finalVersion!==null && (version!==finalVersion || audit.pending!==0)) ||
      audit.scored!==audit.items.filter(r=>r.status==='SCORED').length) throw Error()
  for (const item of audit.items) {
    if (item.kind!=='SUBMIT' || item.status!=='SCORED') continue
    const {seq,close_ms,published_ms,start_ms,end_ms,audit_seq,recorded_ms,open,close}=item
    const change=100*(close/open-1)
    if (item.source!=='BYBIT' || item.prior_seq!==null || item.change_pct!==change ||
        !Array.isArray(item.rows) || item.decision!==item.rows.at(-1)?.direction) throw Error()
    const rows=item.rows.map(({agent,status,direction,hit,previous,previous_hit})=>{
      const expected=direction==='WAIT'?null:direction==='LONG'?change>0:change<0
      if (hit!==expected || previous!==null || previous_hit!==null) throw Error()
      return {agent,status,direction}
    })
    items.push({seq,close_ms,published_ms,start_ms,end_ms,audit_seq,recorded_ms,open,close,rows})
  }
  return items.length?submissionFile({source:'BYBIT',symbol:'BTCUSDT',version,asof_ms,items,
    ...finalFields(items,finalVersion,submissionSeq)}):null
}

export async function readSubmissionLibrary(file) {
  return readEnvelope(file,maxBytes,submissionFormat,submissionFile)
}

// Apply identical fill rules to authenticated reports and local snapshots.
export const paperStatuses={OPEN:'체결 대기',PARTIAL:'부분 체결',FILLED:'체결',CANCELLED:'취소',REJECTED:'거절',
  EXPIRED:'기한 만료',SETTLE_FIRST:'변경 전 마감 봉 정산 필요'}
export const paperSides={BUY:'매수',SELL:'매도'}
export const tradeReasons=['USER_EXIT','STOP','TAKE','TIME_LIMIT','DAILY_STOP','DRAWDOWN_HALT','VOLATILITY_VETO','OPPOSING_CONSENSUS']
export const orderFields=['seq','side','quantity','remaining','created_ms','limit','status','first_close_ms','expires_ms']
export const historyFields=['seq','side','status','reason','at_ms','quantity','price','fee']
export const cancelReasons=['ADMIN_STOP','USER_CANCEL','SHIELD_VETO','POLICY_CHANGED','INVALID_BARS','INVALID_POLICY',
  'CALCULATION_FAILED',...tradeReasons]
export const activeOrder=r=>['OPEN','PARTIAL','SETTLE_FIRST'].includes(r.status)
export const totalOf=(order,key)=>order.history.reduce((sum,h)=>sum+h[key],0)
export const near=(a,b)=>Number.isFinite(a) && Number.isFinite(b) && Math.abs(a-b)<=1e-12*Math.max(1,Math.abs(a),Math.abs(b))
export function validOrderHistory(r,asof) {
  if (!Array.isArray(r.history) || r.history.length>4) return false
  let previous=r.created_ms
  for (const [i,h] of r.history.entries()) {
    if (!exact(h,historyFields) || h.seq!==r.seq || h.side!==r.side ||
        !submissionStamp(h.at_ms) || h.at_ms<previous || h.at_ms>asof || h.at_ms>r.expires_ms ||
        (i<r.history.length-1 && h.status!=='PARTIAL')) return false
    if (h.status==='PARTIAL' || h.status==='FILLED') {
      if (h.at_ms<r.first_close_ms || h.at_ms%300000 || h.at_ms===previous ||
          h.reason!==(r.limit===null?'MARKET':'LIMIT') || (r.limit!==null && h.price>r.limit) ||
          ![h.quantity,h.price,h.fee].every(v=>Number.isFinite(v) && v>0)) return false
    } else {
      if (h.quantity!==0 || h.price!==0 || h.fee!==0) return false
      if (h.status==='EXPIRED') {
        if (h.reason!=='TTL' || h.at_ms!==r.expires_ms) return false
      } else if (r.side!=='BUY' || (h.status==='CANCELLED'?!cancelReasons.includes(h.reason):
          h.status!=='REJECTED' || !['EXPOSURE_REJECTED','DAILY_STOP','DRAWDOWN_HALT'].includes(h.reason) ||
          h.at_ms<r.first_close_ms || h.at_ms%300000)) return false
    }
    previous=h.at_ms
  }
  const last=r.history.at(-1)?.status||'OPEN'
  // The third eligible bar consumes the remainder's TTL immediately.
  // An earlier partial may still await sync even when asof is later.
  if (last==='PARTIAL' && previous>=r.expires_ms) return false
  return (r.status==='SETTLE_FIRST'?r.side==='BUY' && ['OPEN','PARTIAL'].includes(last):r.status===last) &&
    (r.status==='FILLED'?r.remaining<=1e-12:r.remaining>0) &&
    near(totalOf(r,'quantity')+r.remaining,r.quantity)
}

// An independent, read-only snapshot. A six-bar score and a paper settlement
// are separate observations. Neither is required to have happened first.
const paperFormat='SPACE_BAR_PAPER_FILE_V1'
const paperRow=['seq','state','bought','sold','held','fees','duplicate']
const paperSignal=['source','decision','close_ms','published_ms','status','start_ms','end_ms']
const paperScore=['change_pct','open','close','audit_seq','recorded_ms']
const paperOrder=[...orderFields,'exit_reason']
const paperClose=['sync_seq','created_ms','opened_ms','closed_ms','reason','gross','net','fees','spread','slippage']
const fields=(row,keys)=>Object.fromEntries(keys.map(k=>[k,row[k]??null]))
const nonnegative=n=>Number.isFinite(n) && n>=0
const cashMatches=(a,b)=>Number.isFinite(a) && Number.isFinite(b) &&
  Math.abs(a-b)<=Math.max(1e-8,Math.abs(a)*1e-12)

function checkPaperWindow(r,asof,windows,record) {
  const s=r.signal, step=300000
  if (!exact(s,[...paperSignal,...paperScore]) || !['BYBIT','CSV'].includes(s.source) ||
      !['LONG','SHORT','WAIT'].includes(s.decision) || !submissionStamp(s.close_ms) ||
      s.close_ms%step || s.close_ms>s.published_ms ||
      s.start_ms!==(Math.floor(s.published_ms/step)+1)*step ||
      !submissionStamp(s.end_ms) || s.end_ms!==s.start_ms+6*step) throw Error()
  record(r.seq,s.published_ms)
  const status=s.source==='CSV'?'ARCHIVE':s.published_ms>=s.close_ms+step?'LATE':
    s.status==='UNPINNED'?'UNPINNED':s.status==='SCORED'?'SCORED':s.end_ms<=asof?'READY':'PENDING'
  if (s.status!==status) throw Error()
  if (status!=='SCORED') {
    if (r.duplicate!==null || paperScore.some(key=>s[key]!==null)) throw Error()
    return
  }
  record(s.audit_seq,s.recorded_ms,true)
  const first=windows.get(s.start_ms)
  if (s.audit_seq<=r.seq || s.recorded_ms<s.end_ms ||
      ![s.open,s.close].every(n=>Number.isFinite(n) && n>0 && n<=Number.MAX_SAFE_INTEGER) ||
      !Number.isFinite(s.change_pct) || s.change_pct<=-100 || s.change_pct!==100*(s.close/s.open-1) ||
      r.duplicate!==(first?.seq??null) || (first && (s.open!==first.signal.open || s.close!==first.signal.close)))
    throw Error()
  if (!first) windows.set(s.start_ms,r)
}

// BTC paper V1 uses the fixed V145 policy from analysis_paper_book._COSTS.
// Reconstruct reference notionals from impacted fills. A matching net alone
// cannot detect a gross loss shifted into the spread by a rewritten file.
export function validPaperCosts(orders,settlement) {
  const halfSpread=1/10000, slippage=3/10000, fee=5.5/10000
  let turnover=0
  for (const order of orders) {
    const impact=(order.side==='BUY'?1:-1)*(halfSpread+slippage)
    for (const fill of order.history) {
      const notional=fill.quantity*fill.price
      if (!near(fill.fee,notional*fee)) return false
      turnover+=notional/(1+impact)
    }
  }
  return !settlement || (near(settlement.spread,turnover*halfSpread) &&
    near(settlement.slippage,turnover*slippage))
}

// Replay buys, partial fills and exits in journal order. Never represent an
// unfinished position by a zero-valued settlement.
function checkPaperCycle(r,asof,previous,record) {
  const {orders,signal,settlement:t}=r
  const [buy,...sales]=orders, last=orders.at(-1)
  if (buy && (signal.decision!=='LONG' || signal.source!=='BYBIT' || signal.status==='LATE' ||
      previous.active || buy.created_ms<previous.at || r.seq<=previous.seq || signal.close_ms<=previous.close)) throw Error()
  let seq=r.seq, at=signal.published_ms, bought=0, sold=0, fees=0, proceeds=0
  for (const [i,o] of orders.entries()) {
    if (!exact(o,[...paperOrder,'history']) || o.side!==(i?'SELL':'BUY') || !code(paperStatuses,o.status) ||
        o.seq<=seq || o.created_ms<at || o.first_close_ms!==(Math.floor(o.created_ms/300000)+2)*300000 ||
        !submissionStamp(o.expires_ms) || o.expires_ms!==o.first_close_ms+600000 ||
        !nonnegative(o.quantity) || !o.quantity || !nonnegative(o.remaining) || o.remaining>o.quantity ||
        (activeOrder(o) && o!==last) || !validOrderHistory(o,asof)) throw Error()
    record(o.seq,o.created_ms)
    if (i===0) {
      if (o.exit_reason!==null || o.created_ms>=signal.start_ms ||
          (o.limit!==null && !(Number.isFinite(o.limit) && o.limit>0))) throw Error()
      // Only a LIMIT stores the signal close in V1. Compare the requested
      // notional in USDT, not the quantity that happened to fill.
      if (o.limit!==null && !cashMatches(o.quantity*o.limit,previous.equity*.1)) throw Error()
      bought=totalOf(o,'quantity')
    } else {
      if (o.limit!==null || !tradeReasons.includes(o.exit_reason) ||
          !(bought>sold) || !near(o.quantity,bought-sold) ||
          (o.status==='FILLED' && o!==last)) throw Error()
      sold+=totalOf(o,'quantity')
    }
    fees+=totalOf(o,'fee')
    for (const h of o.history) proceeds+=(i?1:-1)*h.quantity*h.price
    seq=o.seq
    at=o.history.at(-1)?.at_ms??o.created_ms
  }
  if (!validPaperCosts(orders,t)) throw Error()
  const held=t?0:bought-sold
  const state=!buy?'NO_ORDER':!bought?(activeOrder(buy)?'PENDING':'UNFILLED'):
    t?'CLOSED':sales.length && activeOrder(last)?'EXITING':'HELD'
  if (state!==r.state || !Number.isFinite(proceeds) || (!t && bought && !(held>0)) ||
      [bought,sold,held,fees].some((n,i)=>{
        const value=[r.bought,r.sold,r.held,r.fees][i]
        return !nonnegative(value) || !near(n,value) || (value===0)!==(n===0)
      })) throw Error()
  if (t!==null) {
    if (!exact(t,paperClose) || !sales.length || !near(sold,bought) || last.status!=='FILLED' ||
        t.reason!==last.exit_reason || t.sync_seq<=seq || t.created_ms<at ||
        t.opened_ms!==buy.history[0]?.at_ms || t.closed_ms!==at || t.closed_ms<t.opened_ms+600000 ||
        ![t.fees,t.spread,t.slippage].every(nonnegative) || !near(fees,t.fees) ||
        !cashMatches(t.net,proceeds-fees) || !cashMatches(t.net,t.gross-t.fees-t.spread-t.slippage) ||
        !Number.isFinite(t.gross)) throw Error()
    record(t.sync_seq,t.created_ms)
  } else if (sales.length && last.status==='FILLED') throw Error()
  if (buy) return {active:!!held || activeOrder(last),seq:t?.sync_seq??seq,close:signal.close_ms,
    at:t?.created_ms??at,equity:previous.equity+(t?.net??0)}
  return previous
}

// V1 drops individual receipt sequences. A batch can confirm several bars,
// but opening an order cannot also fill it. Check feasibility, never infer a
// particular sync time from a candle or allocate a second event to a batch.
function validOrderSlots(doc,events,bounds) {
  const free=new Map(), head=doc.audit_final?.seq??null
  let ceiling=doc.asof_ms
  for (let seq=doc.version;seq>0;seq--) {
    if (events.has(seq)) ceiling=events.get(seq).time
    // The last two reserve events are an emergency stop and a final audit.
    else if (seq<maxEvents && ordinary(seq,head)) free.set(seq,ceiling)
  }
  for (const row of doc.items) if (row.screening?.block) free.delete(row.screening.block.seq)
  const orders=doc.items.slice().reverse().flatMap(row=>row.orders)
  for (const [i,o] of orders.entries()) {
    const last=o.history.at(-1), next=orders[i+1]
    // A final sale already has a dedicated, validated settlement sync.
    if (!last || (o.side==='SELL' && o.status==='FILLED')) continue
    const {after=o.seq,before=next?.seq??doc.version+1}=bounds.get(o)??{}
    const cancel=last.reason==='USER_CANCEL'
    // A risk event may itself cancel a BUY (even a reserved veto). Only
    // its preceding fills require separate evidence of a PAPER_SYNC.
    const risk=last.status==='CANCELLED' && ['ADMIN_STOP','POLICY_CHANGED','SHIELD_VETO'].includes(last.reason)
    const fill=cancel || risk?o.history.at(-2):last
    // A protective exit, or reissue after SELL expiry, may be created by
    // this very sync. A first manual exit requires an earlier sync.
    const shared=next?.side==='SELL' && before===next.seq && !cancel &&
      (o.side==='SELL' || next.exit_reason!=='USER_EXIT')
    let synced=!fill || shared, cancelled=!cancel
    for (let seq=o.seq+1;seq<before && (!synced || !cancelled);seq++) {
      // Unlike late candle syncs, PAPER_CANCEL is stamped at commit.
      if (cancel && events.get(seq)?.time>last.at_ms) return false
      if (!free.has(seq)) continue
      if (!synced && free.get(seq)>=fill.at_ms && (cancel || risk || activeOrder(o) || seq>after)) synced=true
      else if (synced && cancel && seq>after && free.get(seq)>=last.at_ms) cancelled=true
    }
    if (!synced || !cancelled) return false
  }
  return true
}

function paperFile(doc) {
  if (!fileShape(doc,['version','source','symbol','asof_ms','items'],doc?.items,paperSeq) || doc.source!=='BYBIT' ||
      doc.symbol!=='BTCUSDT' || !submissionStamp(doc.asof_ms) ||
      !Number.isSafeInteger(doc.version) || doc.version<1 || doc.version>maxVersion ||
      !Array.isArray(doc.items) || !doc.items.length || doc.items.length>doc.version) throw Error()
  const head=doc.audit_final?.seq??null
  const windows=new Map(), events=new Map()
  function record(seq,time,audit=false) {
    const prior=events.get(seq)
    if (!Number.isSafeInteger(seq) || seq<1 || seq>doc.version || (!audit && seq>maxEvents) || !submissionStamp(time) ||
        (!ordinary(seq,head) && (!audit || seq!==head)) ||
        time>doc.asof_ms || (prior && (!audit || !prior.audit || time!==prior.time || prior.count>=auditLimit(seq,head))))
      throw Error()
    events.set(seq,{time,audit,count:(prior?.count??0)+1})
  }
  // V1 exports the entire account, regardless of the display filter. Only
  // a fully closed cycle changes capital available to the next BUY.
  let previous={seq:0,close:0,at:0,equity:10000}, seq=0
  for (let i=doc.items.length-1;i>=0;i--) {
    const r=doc.items[i]
    const keys=[...paperRow,'signal','orders','settlement']
    if (Object.hasOwn(r,'screening')) keys.push('screening')
    if (!exact(r,keys) || !validScreening(r,r.signal) || r.seq<=seq ||
        !Array.isArray(r.orders) || r.orders.length>doc.version) throw Error()
    checkPaperWindow(r,doc.asof_ms,windows,record)
    previous=checkPaperCycle(r,doc.asof_ms,previous,record)
    if (head!==null && ['PENDING','READY'].includes(r.signal.status)) throw Error()
    seq=r.seq
  }
  const ordered=[...events.keys()].sort((a,b)=>a-b), bounds=new Map()
  if ((head!==null && previous.active) ||
      ordered.some((n,i)=>i && events.get(n).time<events.get(ordered[i-1]).time) ||
      !validScreeningLinks(doc.items,null,bounds) || !validOrderSlots(doc,events,bounds) ||
      !validPaperFills(doc.items)) throw Error()
  return envelope(paperFormat,doc,maxBytes)
}

// Only authenticated, linked outcomes reach this projection. Do not export
// the journal, prompts, account identifiers or raw data feeds.
export async function encodePaperLibrary(rows,asof_ms,version,finalVersion=null) {
  if (finalVersion!==null && version!==finalVersion) throw Error()
  const items=rows.map(r=>({
    ...fields(r,paperRow),...(Object.hasOwn(r,'screening')?{screening:r.screening}:{}),
    signal:fields(r.signal,[...paperSignal,...paperScore]),
    orders:r.orders.map(o=>({...fields(o,paperOrder),history:o.history.map(h=>fields(h,historyFields))})),
    settlement:r.settlement===null?null:fields(r.settlement,paperClose)
  }))
  return paperFile({version,source:'BYBIT',symbol:'BTCUSDT',asof_ms,items,...finalFields(items,finalVersion,paperSeq)})
}

export async function readPaperLibrary(file) {
  return readEnvelope(file,maxBytes,paperFormat,paperFile)
}

// Optional submission-time evidence. A successful screen is not an order,
// and an absent order does not tell us why the user did not request one.
const screenReasons={
  READY:'사전 심사 통과',PAPER_STALE:'시세 확인 불가',SHIELD_VETO:'SHIELD 거부',
  ADMIN_STOP:'관리자 긴급 정지',CALCULATION_FAILED:'계산 오류',CAPACITY_REJECTED:'거래량 한도 초과',
  DAILY_STOP:'일일 손실 정지',DRAWDOWN_HALT:'낙폭 정지',EXPOSURE_REJECTED:'노출 한도 초과',
  INVALID_BARS:'시세 검증 실패',INVALID_LEDGER:'원장 검증 실패',INVALID_POLICY:'위험 정책 검증 실패',
  MISSING_LEDGER:'원장 자료 부족',ORDER_PENDING:'미체결 주문 있음',POSITION_OPEN:'기존 포지션 보유',
  MISSING_BARS:'시세 자료 부족',MISSING_RISK:'위험 자료 부족',INVALID_RISK:'위험 자료 검증 실패',
  STALE_MARKET:'시세 만료',VOLATILITY_VETO:'변동성 한도 초과'
}
const shieldChecks=['ADMIN_STOP','DAILY_STOP','DRAWDOWN_HALT','POSITION_OPEN','VOLATILITY_VETO',
  'CAPACITY_REJECTED','EXPOSURE_REJECTED','CALCULATION_FAILED','STALE_MARKET','MISSING_BARS',
  'INVALID_BARS','MISSING_LEDGER','INVALID_LEDGER','MISSING_RISK','INVALID_POLICY','INVALID_RISK']
export function validScreening(row,signal) {
  if (!Object.hasOwn(row,'screening')) return true
  const hasBlock=row.screening && Object.hasOwn(row.screening,'block')
  if (row.state!=='NO_ORDER' || signal.source!=='BYBIT' || signal.decision!=='LONG' ||
      !['PENDING','READY','SCORED'].includes(signal.status) ||
      signal.published_ms>=signal.close_ms+300000 ||
      !exact(row.screening,hasBlock?['reason','reasons','block']:['reason','reasons'])) return false
  const {reason,reasons,block}=row.screening
  if (!code(screenReasons,reason) || !Array.isArray(reasons)) return false
  if (hasBlock && (reason!=='READY' || !exact(block,['reason','seq']) ||
      !['USED','SHIELD_VETO'].includes(block.reason) ||
      !Number.isSafeInteger(block.seq) || block.seq<=0 || block.seq>=row.seq)) return false
  if (reason==='READY' || reason==='PAPER_STALE') return !reasons.length
  if (reason==='SHIELD_VETO') return reasons.length>0 && reasons.length<=shieldChecks.length &&
    new Set(reasons).size===reasons.length && reasons.every(s=>shieldChecks.includes(s))
  return !['VOLATILITY_VETO','MISSING_BARS','MISSING_RISK','INVALID_RISK'].includes(reason) &&
    reasons.length===1 && reasons[0]===reason
}

// The full account includes every BUY, SELL and final settlement. V1 omits
// sync times for individual fills, so a past candle alone cannot clear a
// pending order. Never attribute the public SHIELD's reasons to this book.
function validPersonalScreens(rows,audit,bounds) {
  const fixed=new Set()
  for (const {seq,signal,screening} of rows) {
    fixed.add(seq)
    if (signal.audit_seq) fixed.add(signal.audit_seq)
    if (screening?.block) fixed.add(screening.block.seq)
  }
  for (const item of audit??[]) {
    fixed.add(item.seq)
    if (item.audit_seq) fixed.add(item.audit_seq)
  }
  let cycle=null, index=0, observed=null, confirmed=false, after=0
  for (let i=rows.length-1;i>=0;i--) {
    const row=rows[i], reason=row.screening?.reason
    if (row.orders.length) {
      cycle=row
      index=0
      continue
    }
    const pending=reason==='ORDER_PENDING', held=reason==='POSITION_OPEN'
    if (!pending && !held && !['READY','EXPOSURE_REJECTED','CAPACITY_REJECTED',
        'DAILY_STOP','DRAWDOWN_HALT','INVALID_LEDGER'].includes(reason)) continue
    if (!cycle || cycle.settlement?.sync_seq<row.seq) {
      if (pending || held) return false
      continue
    }
    while (cycle.orders[index+1]?.seq<row.seq) index++
    const order=cycle.orders[index], last=order.history.at(-1), at=row.signal.published_ms
    if (observed!==order) {
      observed=order
      confirmed=false
      after=order.seq
    }
    if (pending) {
      if (confirmed) return false
      after=row.seq
      bounds?.set(order,{after})
      // Explicit user cancellation is synchronous. A timestamp tie leaves
      // the order of the two events unknown in this projection.
      if (last?.reason==='USER_CANCEL' && last.at_ms<at) return false
      continue
    }
    // A pending order has priority even after a partial fill. A final SELL
    // and its settlement share one journal event, possibly recorded late.
    // A fill or cancellation needs an event after the last pending
    // observation. An unrelated submission or audit cannot serve as one.
    if (!confirmed) {
      let slot=after+1
      while (slot<row.seq && fixed.has(slot)) slot++
      if (slot>=row.seq) return false
      bounds?.set(order,{after,before:row.seq})
      confirmed=true
    }
    if (activeOrder(order) || last.at_ms>at ||
        (order.side==='SELL' && order.status==='FILLED')) return false
    // Between BUY and settlement, a cycle with any fills must be either
    // pending or held. A zero-fill cycle cannot produce a position.
    if (held!==(cycle.bought>0)) return false
  }
  return true
}

// Only the complete, linked collection can establish which BUY owns a candle.
// A cancellation never frees that candle. Older V1 files have no block field.
export function validScreeningLinks(rows,audit=null,bounds=null) {
  // Newest first. As in analysis_paper_session._proposal, a BUY must follow the latest
  // submission, even when the timestamps tie. Later ballots cannot reassign
  // an existing position or its sales. This also applies to pre-screen files.
  if (rows.some((r,i)=>i && r.orders.length && r.orders[0].seq>=rows[i-1].seq)) return false
  if (!validPersonalScreens(rows,audit,bounds)) return false
  if (!rows.some(r=>r.screening?.block)) return true
  const buys=new Map(), occupied=new Set(), vetoes=new Map(), firstVeto=new Map()
  const subjects=audit && new Map(audit.map(s=>[s.seq,s]))
  for (const {seq,signal,orders,settlement} of rows) {
    occupied.add(seq)
    if (signal.audit_seq) occupied.add(signal.audit_seq)
    if (settlement) occupied.add(settlement.sync_seq)
    for (const o of orders) {
      occupied.add(o.seq)
      if (o.side!=='BUY') continue
      if (buys.has(signal.close_ms)) return false
      buys.set(signal.close_ms,o)
    }
  }
  for (const {signal,screening} of rows) {
    if (!screening?.block) continue
    const {reason,seq}=screening.block, {close_ms,published_ms}=signal
    const buy=buys.get(close_ms)
    if (reason==='USED') {
      // READY requires an empty book. No same-candle order can have
      // reached its first fill yet, so it must already have been cancelled.
      if (buy?.seq!==seq || buy.created_ms>published_ms || buy.status!=='CANCELLED' ||
          buy.history.length!==1 || buy.history[0].at_ms>published_ms) return false
      continue
    }
    // A V1 paper file does not contain the underlying 15-person meetings.
    // Reject impossible references there; also require the actual same-candle
    // publication when the authenticated full audit is available.
    if (buy || occupied.has(seq) || (vetoes.has(seq) && vetoes.get(seq)!==close_ms) ||
        (firstVeto.has(close_ms) && firstVeto.get(close_ms)!==seq)) return false
    vetoes.set(seq,close_ms)
    firstVeto.set(close_ms,seq)
    if (subjects) {
      const prior=subjects.get(seq)
      if (prior?.source!=='BYBIT' || prior.close_ms!==close_ms || prior.published_ms>published_ms ||
          !['RESEARCH','REVISE','REVIEW'].includes(prior.kind) ||
          (prior.kind==='REVIEW' && !['RISK_LIMIT','HALTED','INSUFFICIENT'].includes(prior.decision))) return false
    }
  }
  return true
}
export function screeningText(row) {
  if (!row.screening) return '확인할 수 있는 기록 없음'
  const {reason,reasons,block}=row.screening
  // Only the top-level reason identifies the check. Nested SHIELD codes
  // describe the observer and block references describe earlier meetings.
  if (reason==='SHIELD_VETO')
    return screenReasons[reason]+' · 공개 관측 원장 · '+reasons.map(s=>screenReasons[s]).join(' · ')
  if (reason==='MISSING_LEDGER') return '공개 관측 원장 · '+screenReasons[reason]
  if (['POSITION_OPEN','ORDER_PENDING','DAILY_STOP','DRAWDOWN_HALT',
       'INVALID_LEDGER','CAPACITY_REJECTED','EXPOSURE_REJECTED'].includes(reason))
    return '개인 모의 원장 · '+screenReasons[reason]
  const limit=block?' · 같은 마감 봉의 진입 제한 · '+
    (block.reason==='USED'?'선행 매수':'SHIELD 거부 기록')+' #'+block.seq:''
  return screenReasons[reason]+limit
}

// A public preflight and a same-close 15-role control record have different
// sources. Neither proves why the owner never requested a BUY. Older files
// may lack both, even when the final decision was LONG.
export function shieldRecord(row) {
  const {state,signal,screening}=row
  if (state!=='NO_ORDER' || signal.source!=='BYBIT' || signal.decision!=='LONG') return null
  if (screening?.reason==='SHIELD_VETO') return 'observer'
  return screening?.reason==='READY' && screening.block?.reason==='SHIELD_VETO'?'same_close':null
}

export function shieldLines(rows) {
  let observer=0, prior=0, unscored=0, duplicates=0, up=0, flat=0, down=0
  let start=Infinity, overlaps=0
  for (const row of rows) {
    const record=shieldRecord(row)
    if (!record) continue
    if (record==='observer') observer++
    else prior++
    // The first scored ballot may be outside the filter. Never count a
    // duplicate as a new outcome just because it is the only visible row.
    const s=row.signal
    if (s.status!=='SCORED') unscored++
    else if (row.duplicate) duplicates++
    // Both verified collections are newest first. A discarded overlap
    // must not displace an earlier interval that touches the chosen one.
    else if (s.end_ms>start) overlaps++
    else {
      start=s.start_ms
      if (s.close>s.open) up++
      else if (s.close<s.open) down++
      else flat++
    }
  }
  if (!observer && !prior) return []
  const prices=up+flat+down?'상승 '+up+'건 · 보합 '+flat+'건 · 하락 '+down+'건 · ':''
  return ['주문 없는 상승 제출 중 SHIELD 기록 '+(observer+prior)+'건 · 공개 관측 심사 '+observer+'건 · 같은 봉 15인 진입 제한 '+prior+'건',
    'BTC 30분 · '+prices+'미평가 '+unscored+'건 · 중복 제외 '+duplicates+'건 · 겹침 제외 '+overlaps+'건',
    '같은 구간은 첫 평가 제출만 사용하고, 겹치는 구간은 최신 제출부터 선택합니다.',
    '주문하지 않은 이유나 가상 손익은 추정하지 않습니다.']
}

// Only compare a validated submission with its own settlement. An earlier
// ballot in the same window can own the rate sample, never this trade.
export function crossOutcome(r) {
  const e=r?.signal, t=r?.settlement
  if (r?.state!=='CLOSED' || !t || !Number.isFinite(t.gross) || !Number.isFinite(t.net) ||
      e?.kind!=='SUBMIT' || e.source!=='BYBIT' || e.decision!=='LONG' || r.seq!==e.seq ||
      t.submission!==e.seq || t.grade!==e.status) return null
  if (e.status==='PENDING' || e.status==='READY') return 'waiting'
  if (e.status!=='SCORED' || !Array.isArray(e.rows)) return 'excluded'
  const chair=e.rows.find(a=>a.agent==='COMMANDER')
  if (chair?.status!=='COMPLETE' || chair.direction!=='LONG' || typeof chair.hit!=='boolean') return 'excluded'
  return classifyExit(t,chair.hit)
}

// A V1 file contains the score window, not an authenticated analyst ballot.
// Use only prices already checked by checkPaperWindow and checkPaperCycle.
export function savedCrossOutcome(r) {
  const s=r?.signal, t=r?.settlement
  if (r?.state!=='CLOSED' || !t || s?.source!=='BYBIT' || s.decision!=='LONG' ||
      !Number.isFinite(t.net) || !Number.isFinite(t.gross)) return null
  if (s.status==='PENDING' || s.status==='READY') return 'waiting'
  if (s.status!=='SCORED' || ![s.open,s.close].every(n=>Number.isFinite(n) && n>0) ||
      s.change_pct!==100*(s.close/s.open-1)) return 'excluded'
  return classifyExit(t,s.change_pct>0)
}

function classifyExit(t,hit) {
  const result=t.net===0?'flat':t.net>0?'profit':priceLoss(t)?'price_loss':'cost_loss'
  return (hit?'hit_':'miss_')+result
}

export const crossFilters={
  hit_loss:code=>code==='hit_price_loss' || code==='hit_cost_loss',
  miss_profit:code=>code==='miss_profit',
  waiting:code=>code==='waiting'
}

export function crossSummary(rows, classify=crossOutcome) {
  const counts={hit_price_loss:0,hit_cost_loss:0,hit_profit:0,hit_flat:0,
    miss_price_loss:0,miss_cost_loss:0,miss_profit:0,miss_flat:0,
    waiting:0,excluded:0,compared:0,duplicates:0,hit_loss:0}
  for (const r of rows) {
    const code=classify(r)
    if (!code) continue
    counts[code]++
    if (code==='waiting' || code==='excluded') continue
    counts.compared++
    if (r.duplicate) counts.duplicates++
  }
  counts.hit_loss=counts.hit_price_loss+counts.hit_cost_loss
  return counts
}

export function crossLabel(code) {
  if (code==='waiting') return '정산 후 방향 평가 대기'
  if (code==='excluded') return '방향 근거 미확인 · 비교 제외'
  const direction=code.startsWith('hit_')?'적중':'오판'
  const result=code.endsWith('_flat')?'손익 없음':code.endsWith('_profit')?'순이익':'순손실'
  return '6봉 방향 '+direction+' · '+result
}

export function crossLines(rows, classify=crossOutcome) {
  const c=crossSummary(rows,classify)
  return ['6봉 방향과 청산 손익 비교 '+c.compared+'건 · 중복 구간 '+c.duplicates+'건 포함',
    '적중 후 순손실 '+c.hit_loss+'건 · 가격 하락 '+c.hit_price_loss+'건 · 비용 손실 '+c.hit_cost_loss+'건',
    '오판 후 순이익 '+c.miss_profit+'건 · 정산 후 방향 평가 대기 '+c.waiting+'건 · 비교 제외 '+c.excluded+'건',
    '6봉 평가 기간과 보유 기간은 다를 수 있습니다. 중복 제출은 적중률에서 제외하고 실제 모의 청산은 제출별로 비교합니다.']
}

// A tiny negative round-off before a material net loss is a cost loss.
export const priceLoss=r=>r.gross<0 && !(r.gross>=-1e-8 && r.net < -1e-8)

// Both callers have reconciled the final sell fill with its submission.
// A delayed journal write can fall in a different week or month.
const periodNote='검색한 모든 쪽의 전량 청산만 집계합니다. 마지막 매도 체결일 기준이며 한국 시간으로 월요일에 한 주가 시작됩니다. 주간과 월간은 같은 거래를 포함합니다.'
const fillNote='매도 체결 기준 · 부분 매도 포함. 검색한 모든 쪽에서 매도한 수량만 체결일에 반영합니다. 미실현 손익은 제외합니다. 한국 시간으로 월요일에 한 주가 시작됩니다. 주간·월간·청산 손익은 서로 겹치므로 더하지 마세요.'
const paperDate=ms=>new Date(ms+9*3600000)
const paperDay=date=>date.toISOString().slice(0,10)
// The authenticated response and the offline file have already checked
// end_ms against their own cutoff. A later clock cannot turn a saved
// PENDING record into READY, or prove that a missing score is a price gap.
export const gradeFilters={
  due:r=>r.signal.status==='READY',
  pending_grade:r=>r.signal.status==='PENDING',
  excluded_grade:r=>!['SCORED','READY','PENDING'].includes(r.signal.status)
}

function sumBy(rows,value) {
  // Preserve small net amounts between large gains and losses.
  let sum=0, correction=0
  for (const row of rows) {
    const x=value(row), next=sum+x
    correction+=Math.abs(sum)>=Math.abs(x)?(sum-next)+x:(x-next)+sum
    sum=next
  }
  const result=sum+correction
  if (!Number.isFinite(result)) throw Error()
  return result
}
const sumSettlements=(rows,key)=>sumBy(rows,r=>r.settlement[key])

// Replay V147 in fill order. Reconstructing even the first price from
// notional can reverse the sign near break-even. Execution prices include
// spread and slippage, and V149 forbids reversing an existing position.
// Both callers have verified the source, order sequence, costs and cutoff.
function sellFills(rows) {
  const fills=[]
  for (const row of rows) {
    if (!row.sold) continue
    const [buy,...sales]=row.orders
    let held=0, average=0, deferred=0
    for (const h of buy.history) {
      if (!h.quantity) continue
      average=held?(average*held+h.price*h.quantity)/(held+h.quantity):h.price
      held+=h.quantity
      deferred+=h.fee
      if (held<=1e-12 || ![held,average,deferred].every(Number.isFinite)) throw Error()
    }
    const cycle=[]
    for (const order of sales) {
      for (const h of order.history) {
        if (!h.quantity) continue // Expiry never reverses a partial sale.
        if (h.quantity>held) throw Error()
        const entry_fee=deferred*(h.quantity/held)
        const net=(h.price-average)*h.quantity-entry_fee-h.fee
        deferred-=entry_fee
        held-=h.quantity
        if (held<=1e-12) held=0
        cycle.push({submission:row.seq,sell:order.seq,at_ms:h.at_ms,quantity:h.quantity,
          entry_fee,exit_fee:h.fee,net})
      }
    }
    if (!cycle.length || (held===0)!==!!row.settlement ||
        (row.settlement && !cashMatches(sumBy(cycle,f=>f.net),row.settlement.net))) throw Error()
    fills.push(...cycle)
  }
  return fills
}

// Before filtering, compare all sales (even from open positions) with
// the authenticated book. A V1 offline file has no independent balance.
export function validPaperFills(rows,realized) {
  try {
    const total=sumBy(sellFills(rows),f=>f.net)
    return realized===undefined || cashMatches(total,realized)
  } catch {
    return false
  }
}

export function gradeLines(rows) {
  if (!rows.length) return []
  const due=rows.filter(gradeFilters.due), pending=rows.filter(gradeFilters.pending_grade)
  const excluded=rows.filter(gradeFilters.excluded_grade).length
  const scored=rows.length-pending.length-due.length-excluded
  const lines=['가격 평가 '+scored+'건 중 중복 '+rows.filter(r=>r.duplicate).length+'건',
    '평가 마감 대기 '+pending.length+'건 · 마감 후 미평가 '+due.length+'건 · 평가 제외 '+excluded+'건']
  for (const [label,group] of [['마감 후 미평가',due],['평가 마감 대기',pending]]) {
    if (!group.length) continue
    const sales=group.filter(r=>r.state==='CLOSED' && r.settlement)
    const first=group.reduce((a,b)=>a.signal.end_ms<b.signal.end_ms ||
      (a.signal.end_ms===b.signal.end_ms && a.seq<b.seq)?a:b)
    const time=paperDate(first.signal.end_ms).toISOString().slice(0,16).replace('T',' ')
    lines.push(label+' · '+(group===due?'가장 이른 마감':'다음 마감')+' '+time+' KST · 제출 #'+first.seq+
      (first.settlement?' · 청산 기록 #'+first.settlement.sync_seq:''))
    if (sales.length) lines.push(label+' · 청산 '+sales.length+'건 · 순손익 '+signedPeriod(sumSettlements(sales,'net')))
  }
  if (due.length) lines.push('마감 후 미평가 사유는 회의 성과 감사에서 시세와 저장 상태를 확인하세요.')
  return lines
}

function mapPeriods(rows,at,summarize) {
  const buckets=new Map()
  for (const row of rows) {
    const date=paperDate(at(row))
    const month=paperDay(date).slice(0,7)
    date.setUTCDate(date.getUTCDate()-(date.getUTCDay()+6)%7)
    for (const key of [month,paperDay(date)]) {
      if (!buckets.has(key)) buckets.set(key,[])
      buckets.get(key).push(row)
    }
  }
  return [...buckets.keys()].sort((a,b)=>a.length-b.length || b.localeCompare(a)).map(start=>{
    const group=buckets.get(start)
    return {start,kind:start.length===7?'month':'week',count:group.length,...summarize(group)}
  })
}

export function paperPeriods(rows) {
  const closed=rows.filter(r=>r.state==='CLOSED' && r.settlement)
  return mapPeriods(closed,r=>r.settlement.closed_ms,group=>{
    const losses=group.filter(r=>r.settlement.net<0)
    const priceLosses=losses.filter(r=>priceLoss(r.settlement))
    const cited=losses.length?losses.sort(({settlement:a},{settlement:b})=>a.net-b.net || a.sync_seq-b.sync_seq)[0]:
      group.sort(({settlement:a},{settlement:b})=>b.closed_ms-a.closed_ms || b.sync_seq-a.sync_seq)[0]
    const result={losses:losses.length,priceLosses:priceLosses.length,costLosses:losses.length-priceLosses.length,cited}
    for (const key of ['gross','net','fees','spread','slippage']) result[key]=sumSettlements(group,key)
    return result
  })
}

export function paperFillPeriods(rows) {
  return mapPeriods(sellFills(rows),f=>f.at_ms,group=>{
    const result={last:group.reduce((a,b)=>a.at_ms>b.at_ms?a:b)}
    for (const key of ['quantity','net','entry_fee','exit_fee']) result[key]=sumBy(group,f=>f[key])
    return result
  })
}

const periodValue=new Intl.NumberFormat('ko-KR',{maximumSignificantDigits:9}).format
const signedPeriod=x=>(x>0?'+':'')+periodValue(x)+' USDT'
const periodTitle=r=>r.kind==='month'?'월간 '+r.start:'주간 '+r.start+' 시작'
function periodLines(r) {
  const t=r.cited.settlement
  const date=paperDate(t.closed_ms).toISOString().slice(0,16).replace('T',' ')
  return [
    periodTitle(r)+' · '+r.count+'건 · 순손익 '+signedPeriod(r.net),
    '비용 전 '+signedPeriod(r.gross)+' · 수수료 '+periodValue(r.fees)+' · 스프레드 '+periodValue(r.spread)+' · 슬리피지 '+periodValue(r.slippage)+' USDT',
    '손실 '+r.losses+'건 · 비용 전부터 손실 '+r.priceLosses+'건 · 비용 반영 후 손실 전환 '+r.costLosses+'건',
    (r.losses?'최대 손실':'최근 청산')+' · 제출 #'+r.cited.seq+' · 청산 기록 #'+t.sync_seq+' · '+date+' KST · '+signedPeriod(t.net)
  ]
}
function fillLines(r) {
  const f=r.last
  const date=paperDate(f.at_ms).toISOString().slice(0,16).replace('T',' ')
  return [
    periodTitle(r)+' · 매도 체결 '+r.count+'건 · 실현 순손익 '+signedPeriod(r.net),
    '매도 수량 '+periodValue(r.quantity)+' BTC · 배분 매수 수수료 '+periodValue(r.entry_fee)+' USDT · 매도 수수료 '+periodValue(r.exit_fee)+' USDT',
    '수수료는 순손익에, 스프레드와 슬리피지는 체결가에 반영했습니다.',
    '최근 체결 · 제출 #'+f.submission+' · 매도 #'+f.sell+' · '+date+' KST · '+periodValue(f.quantity)+' BTC · '+signedPeriod(f.net)
  ]
}
function periodReports(rows) {
  return [
    {title:'주별·월별 청산 손익',cls:'paper-periods',key:'period',note:periodNote,groups:paperPeriods(rows),lines:periodLines},
    {title:'주별·월별 실현 손익',cls:'paper-fills',key:'fillPeriod',note:fillNote,groups:paperFillPeriods(rows),lines:fillLines}
  ].filter(report=>report.groups.length)
}
export function paperPeriodText(rows) {
  return periodReports(rows).flatMap(({title,note,groups,lines})=>['',title,note,...groups.flatMap(lines)])
}
// Keep each decimal intact, including WebKit's Korean line breaks.
export function amountLine(node,line) {
  let offset=0
  for (const match of line.matchAll(/[+-]?[\d,]+(?:\.\d+)? (?:USDT|BTC)|[+-]?[\d,]+\.\d+/g)) {
    node.append(line.slice(offset,match.index))
    const value=document.createElement('span')
    value.textContent=match[0]
    value.className='period-value'
    node.append(value)
    offset=match.index+match[0].length
  }
  node.append(line.slice(offset))
}
export function renderPaperPeriods(parent,rows) {
  function add(node,tag,text) {
    const item=document.createElement(tag)
    if (text) item.textContent=text
    node.append(item)
    return item
  }
  for (const report of periodReports(rows)) {
    const panel=add(parent,'details')
    panel.className=report.cls
    add(panel,'summary',report.title+' · KST')
    add(panel,'p',report.note)
    for (const group of report.groups) {
      const card=add(panel,'details')
      card.dataset[report.key]=group.kind
      const [title,...lines]=report.lines(group)
      amountLine(add(add(card,'summary'),'span'),title)
      for (const line of lines) amountLine(add(card,'p'),line)
    }
  }
}
