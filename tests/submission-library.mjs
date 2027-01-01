// Offline 7-person export and read-only file validation.
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {createHash} from 'node:crypto'
const src=readFileSync(new URL('../web/analysis/library.js',import.meta.url),'utf8')
const {encodeSubmissionLibrary:encode,readSubmissionLibrary:read,readLibrary,readMemoryReference,submissionPatterns}=
  await import('data:text/javascript;charset=utf-8,'+encodeURIComponent(src))

const names=['ATLAS','ORBIT','ECHO','PULSE','QUANT','APEX','COMMANDER']
const t=1800000000000, step=300000
const item=(seq=2,close_ms=t,audit_seq=8,recorded_ms=t+8*step+1,open=45276.3,close=45394.4)=>{
  const change_pct=100*(close/open-1)
  const rows=names.map(agent=>{
    const direction=agent==='ORBIT'?'LONG':agent==='PULSE'?'SHORT':'WAIT'
    return {agent,direction,status:agent==='QUANT'?'ABSTAIN':'COMPLETE',
      hit:direction==='WAIT'?null:direction==='LONG'?change_pct>0:change_pct<0,
      previous:null,previous_hit:null,reference:'a'.repeat(64)}
  })
  return {kind:'SUBMIT',source:'BYBIT',status:'SCORED',seq,close_ms,published_ms:close_ms+10000,
    start_ms:close_ms+step,end_ms:close_ms+7*step,audit_seq,recorded_ms,open,close,change_pct,
    reference_price:45111.5,decision:'WAIT',prior_seq:null,regime:'RANGE',bridged:0,indirect:0,rows}
}
const history=(items,asof_ms=t+9*step)=>({asof_ms,audit:{items,total:items.length,
  scored:items.filter(r=>r.status==='SCORED').length,pending:items.filter(r=>r.status==='PENDING').length,
  paper_only:true,orders_enabled:false,used_for_book:false,statistics:{agents:[],windows:2,overlaps:1}}})
const other={...item(7),kind:'REVIEW',decision:'HALTED',rows:[],prior_seq:6}
const later={...item(6),kind:'RESEARCH',decision:'OPINIONS'}
const pending={seq:9,kind:'SUBMIT',source:'BYBIT',status:'PENDING'}
const archive={seq:1,kind:'SUBMIT',source:'CSV',status:'ARCHIVE'}
const original=history([pending,other,later,item(5,t+step,8,t+8*step+1,45000,45000),item(4),item(),archive])
const version=9
const before=structuredClone(original)
const text=await encode(original,version)
assert.deepEqual(original,before)
const decode=s=>read(new Blob([s]))
const doc=await decode(text)
assert.deepEqual(Object.keys(doc),['source','symbol','version','asof_ms','items'])
assert.deepEqual([doc.source,doc.symbol,doc.version,doc.asof_ms],['BYBIT','BTCUSDT',9,t+9*step])
assert.deepEqual(doc.items.map(r=>r.seq),[5,4,2])
assert.deepEqual(doc.items[2].rows.map(r=>r.agent),names)
assert.deepEqual(Object.keys(doc.items[0]),['seq','close_ms','published_ms','start_ms','end_ms','audit_seq','recorded_ms','open','close','rows'])
for (const entry of doc.items) for (const r of entry.rows)
  assert.deepEqual(Object.keys(r),['agent','status','direction'])
assert.doesNotMatch(text,/reference|change_pct|owner|agent_id|statistics|hit|previous|journal|private|HALTED|RESEARCH|CSV|regime|directional/i)
const format='SPACE_BAR_SUBMISSION_FILE_V1'
function wrap(document) {
  const sha256=createHash('sha256').update(JSON.stringify(document)).digest('hex')
  return JSON.stringify({format,sha256,document})
}
assert.equal(text,wrap(doc))
const lastGrade=await decode(await encode(history([item(2,t,1018)]),1018))
assert.equal(lastGrade.items[0].audit_seq,1018)
await assert.rejects(encode(history([item(2,t,1019)]),1019))
assert.equal(await encode(history([]),0),null)
assert.equal(await encode(history([pending,other,later,archive]),9),null)
await assert.rejects(readLibrary(new Blob([text])))
await assert.rejects(readMemoryReference(new Blob([text])))

const damaged=['',new Uint8Array([0xff]),new Uint8Array(2097153),'\uFEFF'+text,text+' ',
  text.replace('ORBIT','ATLAS'),text.replace('{"format"', '{"format":null,"format"'),
  text.replace('"items":','"items":[],"items":'),text.replace('SUBMISSION_FILE','LIBRARY_FILE')]
for (const raw of damaged) await assert.rejects(decode(raw))
await assert.rejects(read({size:100,arrayBuffer:()=>new Uint8Array()}))

// Reject semantically false statements even with a recomputed checksum.
const changes=[
 d=>d.source='OKX',d=>d.symbol='ETHUSDT',d=>d.owner='x',d=>d.version=7,d=>d.version=1019,
 d=>d.version='9',d=>d.asof_ms=t+8*step,d=>d.asof_ms=8640000000000000,d=>d.items=[],
 d=>d.items.reverse(),d=>d.items[2].seq=4,d=>d.items[1].seq=0,d=>d.items[0].seq=8,
 d=>d.items[0].seq=4.5,d=>d.items[1].audit_seq=5,d=>d.items[0].recorded_ms++,
 d=>d.items[0].audit_seq=10,d=>d.items[1].audit_seq=4,d=>d.items[0].change_pct=1,
 d=>d.items[2].published_ms++,d=>d.items[0].close_ms++,d=>d.items[0].start_ms--,
 d=>d.items[0].end_ms--,d=>d.items[0].recorded_ms=t+step*8-1,
 d=>d.items[2].published_ms=t-1,d=>d.items[0].published_ms=t+step*2,
 d=>d.items[2].open++,d=>d.items[2].close++,d=>d.items[0].open='45000',
 d=>d.items[0].close=0,d=>d.items[0].close=-1,d=>d.items[0].open=Number.MIN_VALUE,
 d=>d.items[0].close=Number.MAX_VALUE,d=>d.items[0].rows.pop(),d=>d.items[1].rows.reverse(),
 d=>d.items[0].rows[1].agent='ATLAS',d=>d.items[0].rows[1].hit=true,
 d=>d.items[0].rows[0].direction='UP',d=>d.items[0].rows[0].status='PARTIAL',
 d=>d.items[0].rows[1].status='INSUFFICIENT',d=>d.items[0].rows[4].status='COMPLETE',
 d=>d.items[0].rows[5].direction='SHORT',d=>d.items[0].rows[6].direction='SHORT',
 d=>d.items[0].rows[6].status='ERROR',d=>d.items[0].rows[2].status='ERROR',
 d=>{d.items[1].audit_seq=9; d.items[1].recorded_ms--}
]
for (const change of changes) {
  const invalid=structuredClone(doc)
  change(invalid)
  await assert.rejects(decode(wrap(invalid)),change.toString())
}
const invalidHistory=[
 h=>h.audit.total++,h=>h.audit.scored++,h=>h.audit.paper_only=false,
 h=>h.audit.used_for_book=true,h=>h.audit.orders_enabled=true,h=>h.asof_ms=0,
 h=>h.audit.items[3].source='CSV',h=>h.audit.items[3].prior_seq=1,
 h=>h.audit.items[3].change_pct+=1e-10,h=>h.audit.items[3].decision='SHORT',
 h=>h.audit.items[3].rows[0].hit=false,h=>h.audit.items[3].rows[1].hit=true,
 h=>h.audit.items[3].rows[0].previous='WAIT',h=>h.audit.items[3].rows[0].previous_hit=true
]
for (const change of invalidHistory) {
  const invalid=structuredClone(original)
  change(invalid)
  await assert.rejects(encode(invalid,version),change.toString())
}
// Exact boundary, null fills, same timestamp non-directional votes, valid V26 veto, and 24-score cap.
for (const side of ['LONG','SHORT']) {
  const r=item(2,t,3,t+7*step)
  r.published_ms=t
  r.decision=side
  for (const i of [0,1,3,6]) Object.assign(r.rows[i],{direction:side,hit:side==='LONG'})
  const live=await decode(await encode(history([r],r.recorded_ms),3))
  assert.equal(live.items[0].rows[6].direction,side)
  assert.equal(submissionPatterns(live,'COMMANDER').rows[0].grade,side==='LONG')
  r.decision='WAIT'
  Object.assign(r.rows[6],{direction:'WAIT',hit:null})
  await decode(await encode(history([r]),3))
}
for (const status of ['INSUFFICIENT','ERROR']) {
  const r=item()
  Object.assign(r.rows[1],{status,direction:'WAIT',hit:null})
  if (status==='ERROR') r.rows[6].status='ERROR'
  const failed=await decode(await encode(history([r]),version))
  assert.equal(submissionPatterns(failed,'ORBIT').rows[0].reason,'UNOBSERVED')
}
const batch=Array.from({length:25},(_,i)=>item(50-2*i,t,51))
await decode(await encode(history(batch.slice(1)),51))
await assert.rejects(encode(history(batch),51))
{
  const group=(n,head)=>Array.from({length:n},(_,i)=>item(n-i,t,head))
  const stopped=history(group(25,27))
  const saved=await decode(await encode(stopped,27,27))
  assert.deepEqual(saved.audit_final,{seq:27,count:25})
  await assert.rejects(encode(stopped,27))
  await assert.rejects(encode(stopped,27,26))
  await assert.rejects(encode(history([pending,...stopped.audit.items]),27,27))
  await assert.rejects(encode(history(batch),51,51)) // #50 must be reserved for the stop.
  const both=history(group(50,53))
  for (const r of both.audit.items.slice(25)) r.audit_seq=51
  await assert.rejects(encode(both,53,53)) // Earlier receipts remain bounded.
  both.audit.items[25].audit_seq=53
  const mixed=await decode(await encode(both,53,53))
  assert.deepEqual(mixed.audit_final,{seq:53,count:26})
  for (const change of [d=>delete d.audit_final,d=>d.audit_final.count--,d=>d.version++,
      d=>d.items[0].recorded_ms++,d=>d.items[0].seq=26]) {
    const bad=structuredClone(saved)
    change(bad)
    await assert.rejects(decode(wrap(bad)),change.toString())
  }
  const limit=await decode(await encode(history(group(1000,1002)),1002,1002))
  assert.equal(submissionPatterns(limit,'ORBIT').duplicates,999)
  await assert.rejects(encode(history(group(1001,1018)),1018,1018))
  assert.equal(await encode(history(group(24,26)),26),await encode(history(group(24,26)),26,26))
}
console.log('Submission library: strict 7-person projection, shared prices, ordinary 24, sealed 25 to 1000 and veto cases OK;',
  damaged.length+1,'bad files,',changes.length,'rehashed mutations and',invalidHistory.length,'invalid exports rejected')


// A newer WAIT cannot erase an older directional vote for that start. The
// first direction in an overlapping window only blocks duplicate starts.
const recorded=t+31*step
const submissions=[0,6,8,8,12,18,18,18,24].map((offset,i)=>{
  const r=item(2*i+2,t+offset*step,19,recorded,100,offset===18?99:offset===12?100:101)
  if (i===7) Object.assign(r.rows[1],{direction:'WAIT',hit:null})
  return r
}).reverse()
const series=await decode(await encode(history(submissions,recorded),19))
const originalSeries=structuredClone(series)
const orbit=submissionPatterns(series,'ORBIT',recorded+1)
assert.deepEqual(orbit.rows.map(r=>[r.seq,r.reason,r.grade]),[
  [18,'INCLUDED',true],[16,'WAIT',null],[14,'INCLUDED',false],[12,'DUPLICATE',null],
  [10,'INCLUDED',false],[8,'OVERLAP',null],[6,'DUPLICATE',null],[4,'INCLUDED',true],[2,'INCLUDED',true]])
assert.ok(orbit.rows.every(r=>r.rows.length===1 && r.rows[0].agent==='ORBIT'))
assert.deepEqual([orbit.hits,orbit.misses,orbit.neutral,orbit.duplicates,orbit.overlaps],[3,2,1,2,1])
assert.deepEqual(orbit.repeated,{LONG:[14,10],SHORT:[]})
assert.deepEqual(submissionPatterns(series,'PULSE').repeated,{LONG:[],SHORT:[18,10,4,2]})
for (const role of names) {
  const empty=submissionPatterns(series,role,recorded)
  assert.deepEqual(empty,{agent:role,rows:[],hits:0,misses:0,neutral:0,duplicates:0,overlaps:0,
    repeated:{LONG:[],SHORT:[]}})
  if (!['PULSE','ORBIT'].includes(role)) assert.equal(submissionPatterns(series,role).neutral,9)
}
assert.equal(submissionPatterns(series,'QUANT').rows[0].reason,'UNOBSERVED')
assert.equal(submissionPatterns(series,'APEX').rows[0].reason,'WAIT')
assert.equal(submissionPatterns(series,'ORBIT',null,12).misses,1)
assert.equal(submissionPatterns(series,'ORBIT',null,20).rows.length,0)
for (const args of [['CHART'],['__proto__'],['ORBIT',0],['ORBIT',Infinity],['ORBIT',null,'4']])
  assert.throws(()=>submissionPatterns(series,...args))
assert.deepEqual(series,originalSeries)
const corrupted=structuredClone(series)
corrupted.items[1].close++
assert.throws(()=>submissionPatterns(corrupted,'ORBIT'))
console.log('7-person comparisons: exclusive cutoff, adjacent, shared, overlapping, flat, neutrality and repeated misses OK')

// The forecast uses six full bars. A two-bar paper exit can lose money
// despite an accurate direction, including on a duplicate submission.
{
  const {linkOutcomes}=await import('../web/analysis/outcomes.js')
  const {crossOutcome,crossSummary}=await import('../web/analysis/library.js')
  const {activeOrder,near,totalOf}=await import('../web/analysis/library.js')
  const exact=(o,keys)=>Object.keys(o).length===keys.length && keys.every(k=>Object.hasOwn(o,k))
  function forecast(seq,hit) {
    const r=item(seq,t,seq+6,t+8*step+1,100,hit?101:99)
    r.decision='LONG'
    for (const i of [0,1,3,6]) Object.assign(r.rows[i],{direction:'LONG',hit})
    return r
  }
  const owner=forecast(2,true), earlier=item(1,t,8,t+8*step+1,100,101)
  const leg=(seq,side,n,price)=>({seq,side,submission:2,signal_ms:t,settled_seq:6,
    status:'FILLED',grade:'SCORED',created_ms:t+(n-2)*step+11000,exit_reason:side==='SELL'?'USER_EXIT':null,
    history:[{seq,side,quantity:1,status:'FILLED',reason:'MARKET',at_ms:t+n*step,price,fee:price*.00055}]})
  const buy=leg(3,'BUY',2,100.04), sale=leg(5,'SELL',4,98.9604)
  const fees=(100.04+98.9604)*.00055
  const settlement={sync_seq:6,submission:2,signal_ms:t,grade:'SCORED',created_ms:t+4*step+1,
    opened_ms:t+2*step,closed_ms:t+4*step,reason:'USER_EXIT',fees,gross:-1,net:-1-.0796-fees,
    spread:.0199,slippage:.0597}
  const closed={seq:2,state:'CLOSED',buy_seq:3,sell_seqs:[5],settlement_seq:6,bought:1,sold:1,held:0,fees}
  const none={seq:1,state:'NO_ORDER',buy_seq:null,sell_seqs:[],settlement_seq:null,bought:0,sold:0,held:0,fees:0}
  const rows=linkOutcomes({items:[closed,none],audit:{items:[owner,earlier]},orders:[sale,buy],
    settlements:[settlement]},{exact,activeOrder,near,totalOf})
  assert.ok(rows)
  assert.equal(rows[0].duplicate,1)
  assert.equal(crossOutcome(rows[0]),'hit_price_loss')
  assert.equal(crossOutcome(rows[1]),null)
  assert.equal(crossSummary(rows).compared,1)
  assert.equal(crossSummary(rows).duplicates,1)
  const mismatched=linkOutcomes({items:[closed,none],audit:{items:[owner,earlier]},orders:[sale,buy],
    settlements:[{...settlement,submission:1}]},{exact,activeOrder,near,totalOf})
  assert.equal(mismatched,null)

  const exit=(seq,hit,gross,net)=>({seq,state:'CLOSED',duplicate:null,signal:forecast(seq,hit),
    settlement:{...settlement,submission:seq,sync_seq:seq+4,gross,net}})
  const cases=[rows[0],exit(3,true,.05,-.14),exit(4,true,1,.81),exit(5,true,.19,0),
    exit(6,false,-1,-1.19),exit(7,false,.05,-.14),exit(8,false,1,.81),exit(9,false,.19,0)]
  assert.deepEqual(cases.map(crossOutcome),['hit_price_loss','hit_cost_loss','hit_profit','hit_flat',
    'miss_price_loss','miss_cost_loss','miss_profit','miss_flat'])
  // Keep the same tiny negative-gross tolerance as the paper trade review.
  assert.equal(crossOutcome(exit(3,true,-1e-8,-.19)),'hit_cost_loss')
  assert.equal(crossOutcome(exit(3,true,-1.000001e-8,-.19)),'hit_price_loss')
  assert.equal(crossOutcome(exit(3,true,-1e-9,-1e-8)),'hit_price_loss')
  assert.equal(crossOutcome(exit(3,false,0,-.19)),'miss_cost_loss')
  const ungraded=(seq,status)=>({seq,state:'CLOSED',signal:{...forecast(seq,true),status,rows:undefined},
    settlement:{...settlement,submission:seq,sync_seq:seq+4,grade:status}})
  const waiting=[ungraded(10,'READY'),ungraded(11,'PENDING')]
  assert.deepEqual(waiting.map(crossOutcome),['waiting','waiting'])
  const missing=exit(12,true,1,.81), abstained=exit(13,true,1,.81)
  missing.signal.rows.pop()
  abstained.signal.rows.at(-1).hit=null
  const excluded=[missing,abstained,ungraded(14,'UNPINNED')]
  assert.deepEqual(excluded.map(crossOutcome),['excluded','excluded','excluded'])
  const ignored=['NO_ORDER','UNFILLED','PENDING','HELD','EXITING'].map(state=>({...rows[0],state}))
  ignored.push(rows[1],{...rows[0],settlement:null},exit(15,true,NaN,-1),exit(16,true,1,Infinity))
  for (const change of [{kind:'RESEARCH'},{source:'CSV'},{decision:'SHORT'},{seq:1}])
    ignored.push({...rows[0],signal:{...owner,...change}})
  for (const change of [{submission:1},{grade:'READY'}])
    ignored.push({...rows[0],settlement:{...settlement,...change}})
  assert.ok(ignored.every(r=>crossOutcome(r)===null))
  const all=[...cases,...waiting,...excluded,...ignored]
  const before=structuredClone(all)
  const totals={hit_price_loss:1,hit_cost_loss:1,hit_profit:1,hit_flat:1,
    miss_price_loss:1,miss_cost_loss:1,miss_profit:1,miss_flat:1,
    waiting:2,excluded:3,compared:8,duplicates:1,hit_loss:2}
  assert.deepEqual(crossSummary(all),totals)
  assert.deepEqual(crossSummary([...all].reverse()),totals)
  assert.deepEqual(crossSummary([]),Object.fromEntries(Object.keys(totals).map(k=>[k,0])))
  assert.deepEqual(all,before)
}
console.log('Paper exits: six-bar direction, execution costs, duplicate ownership and excluded grades OK')
