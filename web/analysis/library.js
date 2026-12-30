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

// The same audit batch limit applies to both offline formats.
const maxPerAudit=24
export function validCommitteeRows(doc,version,before=null) {
  const interval=300000, kstOffset=9*3600000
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
        ![r.initial_seq,r.seq,r.finish_seq].every(seq) ||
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
    if (a!==null) {
      if (!exact(a,score) || !seq(a.audit_seq) || a.audit_seq<=r.seq ||
          ![a.start_ms,a.end_ms,a.recorded_ms].every(stamp) ||
          a.start_ms!==r.close_ms+interval || a.end_ms!==a.start_ms+6*interval ||
          a.recorded_ms<a.end_ms || a.recorded_ms>doc.asof_ms ||
          (a.audit_seq<r.finish_seq?a.recorded_ms>r.finished_ms:a.recorded_ms<r.finished_ms) ||
          !Number.isFinite(a.change_pct) || a.change_pct<=-100) return false
      const batch=assessments.get(a.audit_seq)
      if (batch && (batch.time!==a.recorded_ms || batch.count>=maxPerAudit)) return false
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

// Same cap as analysis_team_store, including the emergency reserve.
const maxEvents=1017, maxBytes=2*1024*1024
export function validLibrary(doc) {
  if (!exact(doc,['format','source','symbol','interval_ms','paper_only','orders_enabled','used_for_book','archive','details']) ||
      doc.format!=='SPACE_BAR_LIBRARY_V1' || doc.source!=='BYBIT' || doc.symbol!=='BTCUSDT' ||
      doc.interval_ms!==300000 || doc.paper_only!==true || doc.orders_enabled!==false || doc.used_for_book!==false ||
      !validCommitteeRows(doc.archive,maxEvents) || !Array.isArray(doc.details) ||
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
async function checksum(text) {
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
export async function encodeLibrary(doc) {
  if (!validLibrary(doc)) throw Error()
  return envelope(fileFormat,doc,maxBytes)
}

export async function readLibrary(file) {
  const doc=await readEnvelope(file,maxBytes,fileFormat,encodeLibrary)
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
  if (!exact(doc,['source','symbol','version','asof_ms','items']) ||
      doc.source!=='BYBIT' || doc.symbol!=='BTCUSDT' || !submissionStamp(doc.asof_ms) ||
      !seq(doc.version) || doc.version>maxEvents || !Array.isArray(doc.items) ||
      !doc.items.length || doc.items.length>=doc.version) throw Error()
  const prices=new Map(), times=new Map(), batches=new Map()
  for (const [i,r] of doc.items.entries()) {
    if (!exact(r,['seq','close_ms','published_ms','start_ms','end_ms','audit_seq','recorded_ms','open','close','rows']) ||
        !seq(r.seq) || !seq(r.audit_seq) || r.seq>=r.audit_seq || (i && r.seq>=doc.items[i-1].seq) ||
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
    // One audit may grade up to 24 different submissions at one timestamp.
    const count=batches.get(r.audit_seq) || 0
    if (times.has(r.seq) || count>=maxPerAudit ||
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
export async function encodeSubmissionLibrary(history,version) {
  if (!exact(history,['audit','asof_ms']) || !submissionStamp(history.asof_ms) ||
      !Number.isSafeInteger(version) || version<0 || version>maxEvents) throw Error()
  const {audit,asof_ms}=history, items=[]
  if (audit?.paper_only!==true || audit.orders_enabled!==false || audit.used_for_book!==false ||
      !Array.isArray(audit.items) || audit.items.length!==audit.total || audit.total>version ||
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
  return items.length?submissionFile({source:'BYBIT',symbol:'BTCUSDT',version,asof_ms,items}):null
}

export async function readSubmissionLibrary(file) {
  return readEnvelope(file,maxBytes,submissionFormat,submissionFile)
}
