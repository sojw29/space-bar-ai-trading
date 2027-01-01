// Exercise the same verifier used by the authenticated export and the standalone HTML.
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {createHash} from 'node:crypto'
const source=readFileSync(new URL('../web/analysis/library.js',import.meta.url),'utf8')
const {paperPeriods,paperPeriodText,shieldLines,libraryRoles,libraryAt,readLibrary,encodeLibrary,encodeMemoryReference,readMemoryReference,memoryBefore}=await import('data:text/javascript;charset=utf-8,'+encodeURIComponent(source))
const t=1800000000000, step=300000
{
  const record=(i,close,fields={})=>({state:'NO_ORDER',screening:{reason:'SHIELD_VETO'},
    signal:{source:'BYBIT',decision:'LONG',status:'SCORED',open:100,close,
      start_ms:t+i*step,end_ms:t+(i+6)*step},...fields})
  const blocked={screening:{reason:'READY',block:{reason:'SHIELD_VETO'}}}
  const rows=[record(21,101,{duplicate:5}),record(12,102),record(8,101),record(6,99,blocked),
    record(5,101),record(0,100),record(-6,98,{screening:{reason:'READY',block:{reason:'USED'}}})]
  const lines=shieldLines(rows)
  assert.match(lines[0],/SHIELD 기록 6건 · 공개 관측 심사 5건 · 같은 봉 15인 진입 제한 1건/)
  assert.match(lines[1],/상승 1건 · 보합 1건 · 하락 1건 · 미평가 0건 · 중복 제외 1건 · 겹침 제외 2건/)
  assert.deepEqual(shieldLines([rows.at(-1),record(1,101,{state:'CLOSED'})]),[])
}
const opening=60100.7, closing=60890.1
const review={seq:2,initial_seq:1,finish_seq:3,created_ms:t+10,finished_ms:t+20,close_ms:t,
  regime:'UP',decision:'RISK_LIMIT',shield_veto:true,purposes:['MARKET','WEEKLY'],
  assessment:{audit_seq:7,recorded_ms:t+7*step+8,start_ms:t+step,end_ms:t+7*step,change_pct:100*(closing/opening-1)}}
const opinions=libraryRoles.map(agent=>({agent,status:'OBSERVED',direction:agent==='CHART'?'LONG':'WAIT'}))
const doc={format:'SPACE_BAR_LIBRARY_V1',source:'BYBIT',symbol:'BTCUSDT',interval_ms:step,paper_only:true,
  orders_enabled:false,used_for_book:false,archive:{format:'SPACE_BAR_COMMITTEE_V1',asof_ms:t+8*step,total:2,
    items:[{...review,initial_seq:4,seq:5,finish_seq:6,created_ms:t+30,finished_ms:t+40},review]},
  details:[{seq:5,opening,closing,opinions},{seq:2,opening,closing,opinions}]}
const decode=text=>readLibrary(new Blob([text]))
function envelope(document) {
  const sha256=createHash('sha256').update(JSON.stringify(document)).digest('hex')
  return JSON.stringify({format:'SPACE_BAR_LIBRARY_FILE_V1',sha256,document})
}
const text=await encodeLibrary(doc)
assert.equal(text,envelope(doc))
assert.deepEqual(await decode(text),doc)
assert.equal(libraryAt(doc,t+19).length,0)
assert.equal(libraryAt(doc,t+20).length,1)
assert.equal(libraryAt(doc,t+7*step-1)[0].state,'pending')
const before=libraryAt(doc,t+7*step+7)
assert.ok(before.every(r=>r.state==='due' && r.assessment===null && r.opening===null && r.closing===null))
assert.ok(libraryAt(doc,t+7*step+8).every(r=>r.state==='scored' && r.closing===closing))
for (const cutoff of [Infinity,0,t+8*step+1,NaN,'']) assert.throws(()=>libraryAt(doc,cutoff))

for (const corrupted of ['\uFEFF'+text,text+' ',text.replace('LONG','WAIT'),text.replace('{"format"','{"format":null,"format"'),
  new Uint8Array([0xff]),new Uint8Array(2097153)]) await assert.rejects(decode(corrupted))

// Recompute the checksum to prove semantic errors are rejected independently.
const changes=[
  d=>d.owner='redacted',
  d=>d.details[0].opinions[0].agent='__proto__',
  d=>d.details[0].opinions[0].status='FAKE',
  d=>d.details[0].opinions[2].status='PARTIAL',
  d=>d.details[0].opinions.reverse(),
  d=>d.details[0].opinions.pop(),
  d=>d.orders_enabled=true,
  d=>d.used_for_book=true,
  d=>d.symbol='ETHUSDT',
  d=>d.details[1].seq=5,
  d=>d.details[0].opening=0,
  d=>d.details[0].closing+=1,
  d=>{d.details[0].opening*=2;d.details[0].closing*=2},
  d=>d.archive.items[0].assessment=null,
  d=>d.archive.asof_ms=t+7*step,
  d=>d.archive.items[1].finish_seq=5,
  d=>d.archive.items[0].purposes.reverse(),
  d=>d.archive.items[1].purposes=['ASSET','ASSET'],
  d=>d.archive.items[1].shield_veto=false,
  d=>d.archive.items[0].close_ms+=1,
  d=>d.archive.items[1].assessment.audit_seq=4,
  d=>{d.archive.items[0].assessment.audit_seq=8;d.archive.items[0].assessment.recorded_ms--},
]
for (const change of changes) {
  const invalid=JSON.parse(text).document
  change(invalid)
  await assert.rejects(decode(envelope(invalid)),change.toString())
}
console.log('Committee library: time cutoffs, shared receipt and',changes.length,'invalid documents rejected')

// The server resolves failures and risk limits before it considers direction
// or disagreement. Older V1 meetings need not have a purpose.
function ballot(decision,shield_veto,updates={}) {
  const sample=structuredClone(doc)
  const row=sample.archive.items[0]
  delete row.purposes
  Object.assign(row,{decision,shield_veto})
  // The base fixture shares one opinions array between its two reviews.
  sample.details[0].opinions=structuredClone(opinions)
  for (const opinion of sample.details[0].opinions) {
    const value=updates[opinion.agent]
    if (!value) continue
    if (['LONG','SHORT','WAIT'].includes(value)) opinion.direction=value
    else Object.assign(opinion,{status:value,direction:'WAIT'})
  }
  return sample
}
const accepted=[
  ballot('WAIT',false,{CHART:'WAIT',DEVIL:'PARTIAL',WHALE:'ERROR'}),
  ballot('MORE_ANALYSIS',false), // CHART alone votes LONG.
  ballot('MORE_ANALYSIS',false,{STRATEGY:'SHORT'}),
  ballot('RISK_LIMIT',true,{STRATEGY:'SHORT',EXECUTOR:'ERROR'}),
  ballot('INSUFFICIENT',true,{SHIELD:'INSUFFICIENT'}),
  ballot('INSUFFICIENT',false,{CHART:'ERROR'}),
  ballot('HALTED',true,{SHIELD:'ERROR'}),
  ballot('HALTED',true,{SHIELD:'INSUFFICIENT'}),
  ballot('HALTED',false,{EXECUTOR:'ERROR'})
]
for (const sample of accepted) assert.deepEqual(await decode(await encodeLibrary(sample)),sample)
const impossible=[
  ballot('RISK_LIMIT',true,{SHIELD:'ERROR'}),
  ballot('RISK_LIMIT',true,{SHIELD:'INSUFFICIENT'}),
  ballot('INSUFFICIENT',true,{SHIELD:'ERROR'}),
  ballot('WAIT',false), // A directional ballot cannot produce WAIT.
  ballot('WAIT',false,{CHART:'WAIT',EXECUTOR:'ERROR'}),
  ballot('MORE_ANALYSIS',false,{CHART:'WAIT'}),
  ballot('MORE_ANALYSIS',false,{DEVIL:'INSUFFICIENT'})
]
for (const sample of impossible) {
  await assert.rejects(encodeLibrary(sample))
  await assert.rejects(decode(envelope(sample)))
}

// #4 is an analysis, #5 an audit of the earlier review #2 and #6 a new
// review. #5 may coincide with the new close, but cannot be even 1 ms
// earlier. Its own 6-bar window was already complete at t + 7 * step.
const interleaved=structuredClone(doc), boundary=t+8*step
interleaved.archive.asof_ms=boundary+100
Object.assign(interleaved.archive.items[0],{initial_seq:4,seq:6,finish_seq:7,
  close_ms:boundary,created_ms:boundary+50,finished_ms:boundary+80,assessment:null})
Object.assign(interleaved.details[0],{seq:6,opening:null,closing:null})
const receipt=interleaved.archive.items[1].assessment
receipt.audit_seq=5
for (const offset of [0,1,50]) {
  receipt.recorded_ms=boundary+offset
  assert.deepEqual(await decode(await encodeLibrary(interleaved)),interleaved)
}
for (const offset of [-1,51]) {
  receipt.recorded_ms=boundary+offset
  await assert.rejects(encodeLibrary(interleaved))
  await assert.rejects(decode(envelope(interleaved)))
  assert.throws(()=>memoryBefore(interleaved,{cutoff_ms:boundary+step,regime:'UP'},'CHART'))
}
console.log('Committee library: legacy decisions, vetoes, conflicts and interleaved analysis/audit chronology OK')

// One authenticated analysis supplies only a cutoff and a market regime.
const later=t+60*step
const key=(cutoff_ms,regime='UP')=>({cutoff_ms,regime})
const readKey=s=>readMemoryReference(new Blob([s]))
const refText=await encodeMemoryReference(later,'UP')
const reference=await readKey(refText)
assert.deepEqual(reference,{source:'BYBIT',symbol:'BTCUSDT',interval_ms:step,...key(later)})
for (const bad of [null,0,t-1,t+1,Infinity,8640000000000000,NaN,String(t)])
  await assert.rejects(encodeMemoryReference(bad,'UP'))
for (const invalid of ['constructor','UP ',null,'LONG'])
  await assert.rejects(encodeMemoryReference(t,invalid))
for (const corrupt of [text,new Uint8Array(513),refText+' ',refText.replace('UP','DOWN'),
  refText.replace('"document":','"document":null,"document":')])
  await assert.rejects(readKey(corrupt))
await assert.rejects(decode(refText))
// A checksum is not authority. Rehashing still cannot add an owner, change
// markets or carry a probability, decision or trade into the older archive.
for (const extra of [{owner:'private'},{symbol:'ETHUSDT'},{source:'OKX'},{interval_ms:1},
  {probability:0.8},{decision:'WAIT'},{orders_enabled:true},key(t+1),key(t,'NEUTRAL')]) {
  const altered=envelope({...reference,...extra}).replace('LIBRARY_FILE','REFERENCE_FILE')
  await assert.rejects(readKey(altered))
}
assert.throws(()=>memoryBefore(doc,reference,'UNKNOWN'))
assert.throws(()=>memoryBefore(doc,key(t+1),'CHART'))
assert.throws(()=>memoryBefore(doc,key(t,'INVALID'),'CHART'))
assert.equal(memoryBefore(doc,key(t),'CHART').rows.length,0)
assert.equal(memoryBefore(doc,reference,'CHART').asof_ms,doc.archive.asof_ms)
const shared=memoryBefore(doc,reference,'CHART')
assert.deepEqual(shared.rows.map(r=>[r.seq,r.reason,r.grade]),[[5,'INCLUDED',true],[2,'OVERLAP',null]])
assert.equal(shared.hits,1)
assert.equal(shared.vetoes,2)
assert.equal(memoryBefore(doc,reference,'MEMORY').rows[0].reason,'WAIT')
const atClose=structuredClone(doc)
atClose.archive.items[0].finished_ms=t+step
assert.deepEqual(memoryBefore(atClose,key(t+step),'CHART').rows.map(r=>r.seq),[2])
const beforeGrade=memoryBefore(doc,key(t+7*step),'CHART')
assert.ok(beforeGrade.rows.every(r=>r.reason==='UNSCORED' && r.opening===null &&
  r.closing===null && r.assessment===null && r.grade===null))
assert.equal(beforeGrade.asof_ms,t+7*step-1)

// Include a publication gap, overlapping and adjacent windows, both directions,
// unchanged prices, missing observations and another regime in the same file.
const series=structuredClone(doc)
const points=[0,6,8,12,18,24,30,36,42,48]
series.archive={...doc.archive,total:points.length,asof_ms:later+step,items:[]}
series.details=[]
for (const [i,n] of points.entries()) {
  const close=t+n*step, seq=i*3+2, end=close+7*step, recorded=later
  const price=n===18?100:[12,24].includes(n)?105:95
  const assessment={audit_seq:31,start_ms:close+step,end_ms:end,recorded_ms:recorded,change_pct:100*(price/100-1)}
  const row={...review,seq,initial_seq:seq-1,finish_seq:seq+1,close_ms:close,
    created_ms:close+10,finished_ms:close+20,regime:n===30?'DOWN':'UP',assessment}
  const votes=structuredClone(opinions)
  Object.assign(votes[2],{status:n===42?'PARTIAL':'OBSERVED',
    direction:n>=42?'WAIT':[6,24].includes(n)?'SHORT':'LONG'})
  series.archive.items.unshift(row)
  series.details.unshift({seq,opening:100,closing:price,opinions:votes})
}
const archive=await decode(await encodeLibrary(series))
const then=memoryBefore(archive,reference,'CHART')
assert.equal(then.hits+then.misses,0)
assert.ok(then.rows.every(r=>!r.assessment && r.closing===null && r.opening===null))
// Later prices must not change any field of the earlier result.
const rewrite=structuredClone(archive)
rewrite.details[0].closing=200
rewrite.archive.items[0].assessment.change_pct=100
assert.deepEqual(memoryBefore(rewrite,reference,'CHART'),then)
const current=memoryBefore(archive,key(later+step),'CHART')
assert.deepEqual(current.rows.map(r=>[r.seq,r.reason,r.grade]),[
  [29,'WAIT',null],[26,'UNOBSERVED',null],[23,'INCLUDED',false],[17,'INCLUDED',false],
  [14,'INCLUDED',false],[11,'INCLUDED',true],[8,'OVERLAP',null],[5,'INCLUDED',true],[2,'INCLUDED',false]])
assert.deepEqual(current.repeated,{LONG:[23,14,2],SHORT:[17]})
assert.deepEqual([current.vetoes,current.hits,current.misses],[9,2,4])
assert.equal(memoryBefore(archive,key(later+step,'DOWN'),'CHART').rows[0].seq,20)
assert.equal(memoryBefore(archive,key(later+step,'RANGE'),'CHART').rows.length,0)
assert.deepEqual(archive,series)
console.log('Local MEMORY: reference scope, strict cutoff, later prices, regimes, overlaps and repeated misses OK')

// A valid checksum cannot create a 25th assessment in one receipt. Two
// independent receipts at exactly the same timestamp are permitted.
const many=structuredClone(doc)
many.archive.asof_ms=t+152*step
many.archive.total=25
many.archive.items=Array.from({length:25},(_,i)=>{
  const seq=3*i+2, close_ms=t+6*i*step
  return {...review,seq,initial_seq:seq-1,finish_seq:seq+1,close_ms,
    created_ms:close_ms+10,finished_ms:close_ms+20,
    assessment:{...review.assessment,audit_seq:76,recorded_ms:many.archive.asof_ms,
      start_ms:close_ms+step,end_ms:close_ms+7*step}}
}).reverse()
many.details=many.archive.items.map(({seq})=>({seq,opening,closing,opinions}))
await assert.rejects(encodeLibrary(many))
await assert.rejects(decode(envelope(many)))
assert.throws(()=>memoryBefore(many,key(t+153*step,'UP'),'CHART'))
{
  const {validCommitteeRows}=await import('../web/analysis/library.js')
  const stopped=structuredClone(many)
  // #75 ended the latest meeting. #76 must belong to the stop.
  await assert.rejects(encodeLibrary(many,76))
  for (const r of stopped.archive.items) r.assessment.audit_seq=77
  assert.equal(validCommitteeRows(stopped.archive,77),false)
  assert.equal(validCommitteeRows(stopped.archive,77,null,77),true)
  assert.equal(validCommitteeRows(stopped.archive,78,null,77),false)
  assert.equal(validCommitteeRows(stopped.archive,77,77,77),false)
  const saved=await decode(await encodeLibrary(stopped,77))
  assert.deepEqual(saved.audit_final,{seq:77,count:25})
  assert.equal(memoryBefore(saved,key(t+153*step,'UP'),'CHART').hits,25)
  assert.equal(memoryBefore(saved,key(t+152*step,'UP'),'CHART').hits,0)
  await assert.rejects(encodeLibrary(saved)) // A payload cannot supply its own permission.
  for (const change of [d=>delete d.audit_final,d=>d.audit_final.count--,d=>d.audit_final.seq++,
      d=>d.audit_final.extra=true,d=>d.archive.items[0].assessment.recorded_ms--]) {
    const bad=structuredClone(saved)
    change(bad)
    await assert.rejects(decode(envelope(bad)),change.toString())
  }
  const reserve=structuredClone(doc)
  for (const r of reserve.archive.items) r.assessment.audit_seq=1018
  await assert.rejects(encodeLibrary(reserve))
  assert.deepEqual((await decode(await encodeLibrary(reserve,1018))).audit_final,{seq:1018,count:2})
  await assert.rejects(encodeLibrary(reserve,1019))

  // Exercise the private desk validators in memory, without adding a public API.
  const path=new URL('../web/analysis/desk.js',import.meta.url)
  const desk=readFileSync(path,'utf8').replaceAll("from './","from '"+new URL('.',path).href)
  const {validAudit,validCommittees}=await import('data:text/javascript;charset=utf-8,'+
    encodeURIComponent(desk+'\nexport {validAudit,validCommittees}'))
  const at=stopped.archive.asof_ms, close_ms=at-8*step
  const rows=['ATLAS','ORBIT','ECHO','PULSE','QUANT','APEX','COMMANDER'].map(agent=>{
    const long=['ATLAS','ORBIT','ECHO','COMMANDER'].includes(agent)
    return {agent,status:agent==='QUANT'?'ABSTAIN':'COMPLETE',direction:long?'LONG':'WAIT',
      hit:long?true:null,reference:'a'.repeat(64),previous:null,previous_hit:null}
  })
  const item={seq:2,kind:'SUBMIT',source:'BYBIT',close_ms,published_ms:close_ms+30,start_ms:close_ms+step,
    end_ms:close_ms+7*step,decision:'LONG',status:'SCORED',open:opening,close:closing,rows,
    change_pct:100*(closing/opening-1),reference_price:opening,prior_seq:null,regime:'UP',
    audit_seq:6,recorded_ms:at,bridged:0,indirect:0}
  const audit={items:[{...item,paper_buy_seq:3,paper_sync_seq:4}],total:1,pending:0,scored:1,
    statistics:{agents:[],windows:1,overlaps:0},paper_only:true,orders_enabled:false,used_for_book:false}
  assert.equal(validAudit(audit,6,true,6),true)
  audit.items[0].paper_sync_seq=5 // #5 is the stop, never a price sync.
  assert.equal(validAudit(audit,6,true,6),false)

  // The last receipt covers older reviews and 30 newer submissions. No
  // subject overlaps, but every row on this receipt must share one time.
  const stop={version:136,halted:true,effective_ms:at-1,limits:{daily_bps:100,drawdown_bps:300,
    volatility_bps:100,exposure_bps:1000,participation_bps:50}}
  const paper={paper_only:true,orders_enabled:false,cash:10000,quantity:0,average_entry:0,equity:10000,
    fees:0,spread:0,slippage:0,day_open:10000,peak:10000,realized:0,unrealized:0,daily_stopped:false,
    drawdown_halted:false,close_ms:null,price:null,history:[],closed:[],proposal:null,pending:null}
  const items=Array.from({length:30},(_,i)=>({...item,seq:135-i*2,audit_seq:137}))
  const journal={version:137,session_expires:at/1000+60,paper,audit_sealed:true,
    risk:{...stop,history:[{...stop,action:'risk_stop'}]},audit:{...audit,items,total:80,scored:80}}
  for (const r of stopped.archive.items) r.assessment.audit_seq=137
  assert.equal(validCommittees(stopped.archive,journal),true)
  for (const r of stopped.archive.items) r.assessment.recorded_ms--
  assert.equal(validCommittees(stopped.archive,journal),false)
}
many.archive.items[0].assessment.audit_seq=77
const split=await decode(await encodeLibrary(many))
assert.equal(memoryBefore(split,key(t+153*step,'UP'),'CHART').hits,25)
console.log('Committee library: ordinary 24, simultaneous batches, sealed 25, cutoff and reserve #1018 OK')

await import('./submission-library.mjs')

await import('./paper-library.mjs')
// A passing preflight may still have an independent same-candle entry block.
// Test the live join, its TXT label and the exact V1 projection the reader uses.
{
  const {encodePaperLibrary,readPaperLibrary,screeningText,activeOrder,near,totalOf}=await import('../web/analysis/library.js')
  const {linkOutcomes}=await import('../web/analysis/outcomes.js')
  const exact=(o,keys)=>Object.keys(o).length===keys.length && keys.every(k=>Object.hasOwn(o,k))
  const linked=doc=>linkOutcomes(doc,{exact,activeOrder,near,totalOf})
  const signal={kind:'SUBMIT',source:'BYBIT',seq:6,close_ms:t,published_ms:t+3,
    decision:'LONG',status:'PENDING',start_ms:t+step,end_ms:t+7*step}
  const none={seq:6,state:'NO_ORDER',buy_seq:null,sell_seqs:[],settlement_seq:null,bought:0,sold:0,held:0,fees:0}
  const ready={reason:'READY',reasons:[]}
  const buy={seq:3,submission:2,signal_ms:t,grade:'PENDING',settled_seq:null,exit_reason:null,side:'BUY',
    status:'CANCELLED',quantity:1,remaining:1,limit:null,created_ms:t+2,first_close_ms:t+2*step,expires_ms:t+4*step,
    history:[{seq:3,side:'BUY',status:'CANCELLED',reason:'USER_CANCEL',at_ms:t+3,price:0,quantity:0,fee:0}]}
  const used={audit:{items:[signal,{...signal,seq:2,published_ms:t+1}]},orders:[buy],settlements:[],
    items:[{...none,screening:{...ready,block:{reason:'USED',seq:3}}},{...none,seq:2,state:'UNFILLED',buy_seq:3}]}
  const control={...signal,seq:4,kind:'RESEARCH',decision:'OPINIONS'}
  const veto={audit:{items:[signal,control]},orders:[],settlements:[],
    items:[{...none,screening:{...ready,block:{reason:'SHIELD_VETO',seq:4}}}]}
  const file=rows=>encodePaperLibrary(rows,t+4,6)
  const load=raw=>readPaperLibrary(new Blob([raw]))
  // An intervening submission supersedes even a same-millisecond LONG.
  // A cancelled BUY still belongs to the latest ballot at entry.
  const superseded=structuredClone(used)
  delete superseded.items[0].screening
  superseded.audit.items[0].published_ms=buy.created_ms
  superseded.audit.items[0].seq=superseded.items[0].seq=7
  superseded.orders[0].seq=superseded.orders[0].history[0].seq=superseded.items[1].buy_seq=5
  assert.ok(linked(superseded))
  superseded.audit.items[0].seq=superseded.items[0].seq=4
  assert.equal(linked(superseded),null)
  for (const [doc,label] of [[used,'선행 매수 #3'],[veto,'SHIELD 거부 기록 #4']]) {
    const rows=linked(doc)
    const expected='사전 심사 통과 · 같은 마감 봉의 진입 제한 · '+label
    assert.equal(screeningText(rows[0]),expected)
    assert.equal(screeningText((await load(await file(rows))).items[0]),expected)
    // Historical exports did not carry the block. Never fabricate one.
    rows[0].screening=ready
    assert.equal(screeningText((await load(await file(rows))).items[0]),'사전 심사 통과')
  }
  for (const kind of ['RESEARCH','REVISE','REVIEW']) {
    const doc=structuredClone(veto)
    Object.assign(doc.audit.items[1],{kind,decision:kind==='REVIEW'?'RISK_LIMIT':'OPINIONS'})
    assert.ok(linked(doc))
  }
  for (const invalid of [null,{}, {seq:4,reason:'ADMIN_STOP'}, {seq:4,reason:'USED',raw:'redacted'},
    ...[0,-1,1.1,'4',false,6,7].map(seq=>({seq,reason:'SHIELD_VETO'}))]) {
    const doc=structuredClone(veto)
    doc.items[0].screening.block=invalid
    assert.equal(linked(doc),null)
  }
  for (const patch of [{seq:5},{source:'CSV'},{kind:'REVIEW',decision:'WAIT'},{close_ms:t-step},
      {published_ms:t+4}]) {
    const doc=structuredClone(veto)
    Object.assign(doc.audit.items[1],patch)
    assert.equal(linked(doc),null)
  }
  // Rebuild each checksum so an internally contradictory receipt is still rejected.
  for (const mutate of [
    (s)=>s.block.seq=2, (s)=>s.block.seq=5, (s)=>s.block.seq=6, (s)=>s.block=null,
    (s)=>s.block.note='private', (s)=>s.block.reason='SHIELD_VETO', (s)=>s.reason='PAPER_STALE',
    (s)=>s.reasons.push('ADMIN_STOP'), (s,b)=>b.history[0].at_ms=t+4,
    (s,b)=>Object.assign(b,{status:'OPEN',history:[]})
  ]) {
    const changed=structuredClone(used)
    mutate(changed.items[0].screening,changed.orders[0])
    assert.equal(linked(changed),null)
    const packet=JSON.parse(await file(linked(used)))
    const [row,prior]=packet.document.items
    mutate(row.screening,prior.orders[0])
    if (prior.orders[0].status==='OPEN') prior.state='PENDING'
    packet.sha256=createHash('sha256').update(JSON.stringify(packet.document)).digest('hex')
    await assert.rejects(load(JSON.stringify(packet)),mutate.toString())
  }
  console.log('Screening: earlier cancelled BUY, 15-person veto, older READY, invalid references and checksummed mutations OK')
}
await import('./analysis_trade_history.mjs')

{
  // Synthetic terminal fills. All were written to the journal in March.
  const item=(seq,date,gross,net)=>({seq,state:'CLOSED',settlement:{sync_seq:seq+20,
    closed_ms:Date.parse(date+'+09:00'),created_ms:Date.parse('2024-03-31T16:00:00Z'),
    gross,net,fees:(gross-net)/2,slippage:(gross-net)/4,spread:(gross-net)/4}})
  const rows=[item(8,'2024-03-04T00:00:00',4,3),item(5,'2024-03-03T23:59:59',-1e-10,-1),
    item(3,'2024-03-01T00:00:00',-.25,-1),item(1,'2024-02-29T23:59:59',.5,-.5),
    {seq:9,state:'EXITING',settlement:null}]
  const original=structuredClone(rows)
  const groups=paperPeriods(rows)
  assert.deepEqual(groups.map(x=>[x.kind,x.start,x.count,x.net,x.priceLosses,x.costLosses,x.cited.seq]),[
    ['month','2024-03',3,1,1,1,3],['month','2024-02',1,-.5,0,1,1],
    ['week','2024-03-04',1,3,0,0,8],['week','2024-02-26',3,-2.5,1,2,3]])
  assert.deepEqual(groups,paperPeriods(rows.slice().reverse()))
  for (const g of groups) assert.ok(Math.abs(g.net-(g.gross-g.fees-g.spread-g.slippage))<1e-12)
  const text=paperPeriodText(rows).join('\n')
  assert.ok(text.includes('최대 손실 · 제출 #3 · 청산 기록 #23 · 2024-03-01 00:00 KST'))
  assert.ok(text.includes('최근 청산 · 제출 #8 · 청산 기록 #28 · 2024-03-04 00:00 KST'))
  assert.deepEqual(paperPeriodText(rows.slice(-1)),[])
  assert.deepEqual(rows,original)
  console.log('KST paper periods: leap day, final fill, Monday, costs, citations and filters OK')
}
