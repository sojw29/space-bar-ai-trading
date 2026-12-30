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
          !Number.isFinite(a.change_pct) || a.change_pct<=-100 ||
          (assessments.has(a.audit_seq) && assessments.get(a.audit_seq)!==a.recorded_ms)) return false
      assessments.set(a.audit_seq,a.recorded_ms)
    }
  }
  return !Array.from(assessments.keys()).some(n=>meetings.has(n))
}

// Same cap as analysis_team_store, including the emergency reserve.
const maxEvents=1017, maxBytes=2*1024*1024
export function validLibrary(doc) {
  if (!exact(doc,['format','source','symbol','interval_ms','paper_only','orders_enabled','used_for_book','archive','details']) ||
      doc.format!=='SPACE_BAR_LIBRARY_V1' || doc.source!=='BYBIT' || doc.symbol!=='BTCUSDT' ||
      doc.interval_ms!==300000 || doc.paper_only!==true || doc.orders_enabled!==false || doc.used_for_book!==false ||
      !validCommitteeRows(doc.archive,maxEvents) || !Array.isArray(doc.details) ||
      doc.details.length!==doc.archive.items.length) return false
  const prices=new Map(), times=new Map()
  for (const [i,item] of doc.archive.items.entries()) {
    const d=doc.details[i], a=item.assessment
    if (!exact(d,['seq','opening','closing','opinions']) || d.seq!==item.seq ||
        !Array.isArray(d.opinions) || d.opinions.length!==researchers.length) return false
    for (const [index,row] of d.opinions.entries()) {
      if (!exact(row,['agent','status','direction']) || row.agent!==researchers[index] ||
          !['OBSERVED','PARTIAL','INSUFFICIENT','ERROR'].includes(row.status) ||
          !['LONG','SHORT','WAIT'].includes(row.direction) ||
          (row.status!=='OBSERVED' && row.direction!=='WAIT')) return false
      if (row.agent==='SHIELD' && row.status!=='OBSERVED' && !item.shield_veto) return false
    }
    times.set(item.seq,item.created_ms)
    times.set(item.finish_seq,item.finished_ms)
    if (!a) {
      if (d.opening!==null || d.closing!==null) return false
      continue
    }
    if (![d.opening,d.closing].every(n=>Number.isFinite(n) && n>0) ||
        100*(d.closing/d.opening-1)!==a.change_pct) return false
    const pair=prices.get(a.start_ms)
    if (pair && (pair.opening!==d.opening || pair.closing!==d.closing)) return false
    prices.set(a.start_ms,d)
    times.set(a.audit_seq,a.recorded_ms)
  }
  const order=[...times.keys()].sort((a,b)=>a-b)
  return order.every((n,i)=>!i || times.get(n)>=times.get(order[i-1]))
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
