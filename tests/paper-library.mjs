// Local exports must be safe to open without access to the source journal.
// Deliberately rebuild the checksum after tampering to exercise reconciliation.
import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import {encodePaperLibrary as encode,readPaperLibrary as read,readSubmissionLibrary,readLibrary,screeningText}
  from '../web/analysis/library.js'

const t=1800000000000, step=300000, asof=t+8*step
const signal={source:'BYBIT',decision:'LONG',close_ms:t,published_ms:t+1,status:'SCORED',
  start_ms:t+step,end_ms:t+7*step,change_pct:100*(101/100-1),open:100,close:101,
  audit_seq:9,recorded_ms:asof,owner:'private'}
const noOrder={seq:1,state:'NO_ORDER',signal,orders:[],settlement:null,bought:0,sold:0,held:0,
  fees:0,duplicate:null,question:'private'}
const fill=(seq,side,at_ms,price)=>({seq,side,at_ms,price,quantity:1,fee:price*.00055,status:'FILLED',reason:'MARKET'})
const order=(h,exit_reason)=>({seq:h.seq,side:h.side,exit_reason,status:'FILLED',quantity:1,remaining:0,
  limit:null,first_close_ms:h.at_ms,expires_ms:h.at_ms+2*step,created_ms:h.at_ms-2*step+2,
  history:[h],request_id:'private'})
const orders=[order(fill(3,'BUY',t+2*step,100.04),null),order(fill(5,'SELL',t+4*step,98.9604),'STOP')]
const fees=(100.04+98.9604)*.00055
const settlement={sync_seq:6,created_ms:t+4*step+1,opened_ms:t+2*step,closed_ms:t+4*step,reason:'STOP',
  gross:-1,net:-1-.0796-fees,fees,spread:.0199,slippage:.0597}
const closed={...noOrder,seq:2,state:'CLOSED',bought:1,sold:1,fees,orders,settlement,duplicate:1}
const raw=await encode([closed,noOrder],asof,9)
const blob=new Blob([raw])
assert(!raw.includes('private'))
const doc=await read(blob)
assert.equal(doc.items[0].settlement.net,settlement.net)
assert.equal(doc.items[0].duplicate,1)
assert.equal(doc.items[1].settlement,null)
await assert.rejects(readSubmissionLibrary(blob))
await assert.rejects(readLibrary(blob))
await assert.rejects(read(new Blob([raw+' '])))
await assert.rejects(read(new Blob([raw.replace('STOP','TAKE')])))
await assert.rejects(read(new Blob([new Uint8Array(2097153)])))
const changes=[
  (r,d)=>d.items.pop(),(r,d)=>d.items.reverse(),(r,d)=>d.version--,(r,d)=>d.asof_ms--,
  (r,d)=>d.source='CSV',r=>r.duplicate=null,r=>r.state='HELD',r=>r.signal.audit_seq=6,
  r=>r.signal.open=90,r=>r.signal.close_ms++,r=>r.signal.status='READY',r=>r.signal.decision='WAIT',
  r=>r.signal.recorded_ms--,r=>r.signal.start_ms--,r=>r.signal.change_pct=0,
  r=>r.orders.reverse(),r=>r.orders.pop(),r=>r.orders[0].quantity=2,r=>r.orders[1].created_ms-=step,
  r=>r.orders[0].history[0].price++,r=>r.orders[1].history[0].fee++,r=>r.orders[0].history[0].seq++,
  r=>r.orders[1].exit_reason='TAKE',r=>r.orders[0].history[0].reason='unknown',r=>r.held=1,
  r=>r.sold--,r=>r.bought--,r=>r.fees++,r=>r.settlement=null,r=>r.settlement.fees=0,
  r=>r.settlement.opened_ms++,r=>r.settlement.closed_ms++,r=>r.settlement.created_ms=asof+1,
  r=>r.settlement.sync_seq=5,r=>r.settlement.reason='TAKE',r=>r.settlement.slippage=-1,
  r=>r.settlement.spread++,r=>{r.settlement.net--;r.settlement.gross--},
  // Rewriting the checksum and both sides of the same net equation
  // must not change a price loss to a cost-only loss.
  r=>{r.settlement.gross+=10;r.settlement.spread+=10},
  r=>{r.settlement.slippage+=.01;r.settlement.spread-=.01},
  r=>{r.orders[1].history[0].fee+=.01;r.fees+=.01;r.settlement.fees+=.01;r.settlement.net-=.01},
  r=>r.orders[0].history[0].key='private',r=>r.signal.uid='private'
]
for (const change of changes) {
  const data=JSON.parse(raw)
  change(data.document.items[0],data.document)
  data.sha256=createHash('sha256').update(JSON.stringify(data.document)).digest('hex')
  await assert.rejects(read(new Blob([JSON.stringify(data)])),change.toString())
}
const ungraded={...noOrder,signal:{...signal,status:'PENDING',open:null,close:null,change_pct:null,
  audit_seq:null,recorded_ms:null}}
for (const [status,source,published_ms,time] of [
  ['PENDING','BYBIT',t,t+7*step-1],['READY','BYBIT',t,t+7*step],['LATE','BYBIT',t+step,asof],
  ['UNPINNED','BYBIT',t,asof],['ARCHIVE','CSV',t,asof]
]) {
  const s={...ungraded.signal,status,source,published_ms,start_ms:published_ms+step,end_ms:published_ms+7*step}
  const loaded=await read(new Blob([await encode([{...ungraded,signal:s}],time,1)]))
  assert.equal(loaded.items[0].signal.status,status)
}
const max=Array.from({length:1017},(_,i)=>({...ungraded,seq:1017-i}))
assert.equal((await read(new Blob([await encode(max,t+step,1017)]))).items.length,1017)
assert.equal((await read(new Blob([await encode([ungraded],t+step,1018)]))).version,1018)
await assert.rejects(encode([{...ungraded,seq:1018}],t+step,1018))
await assert.rejects(encode(max,t+step,1019))
{
  const batch=Array.from({length:25},(_,i)=>({...noOrder,seq:25-i,duplicate:i===24?null:1,
    signal:{...signal,audit_seq:29}}))
  await assert.rejects(encode(batch,asof,29))
  await assert.rejects(encode(batch,asof,29,28))
  const text=await encode(batch,asof,29,29)
  const saved=await read(new Blob([text]))
  assert.deepEqual(saved.audit_final,{seq:29,count:25})
  assert.equal(saved.items[0].duplicate,1)
  for (const change of [d=>delete d.audit_final,d=>d.audit_final.count=24,d=>d.version++,
      d=>d.items[0].seq=28,d=>d.items[0].signal.recorded_ms--]) {
    const data=JSON.parse(text)
    change(data.document)
    data.sha256=createHash('sha256').update(JSON.stringify(data.document)).digest('hex')
    await assert.rejects(read(new Blob([JSON.stringify(data)])),change.toString())
  }
  const ready={...ungraded,seq:26,signal:{...ungraded.signal,status:'READY'}}
  await assert.rejects(encode([ready,...batch],asof,29,29))
  const open={...batch[0],state:'PENDING',orders:[{...orders[0],seq:26,history:[],remaining:1,status:'OPEN'}]}
  await assert.rejects(encode([open,...batch.slice(1)],asof,29,29))
  assert.equal(await encode(batch.slice(1),asof,29),await encode(batch.slice(1),asof,29,29))
}
console.log('Paper library: independent clocks, six grades, sealed 25, 1017 rows and',changes.length,'rechecksummed mutations OK')

// A later balance of zero does not prove that two cancelled orders were
// possible on the same account. A ballot without orders may be between them.
function cancelled(seq,time,when) {
  const signal={...ungraded.signal,status:'READY',close_ms:time,published_ms:time+1,
    start_ms:time+step,end_ms:time+7*step}
  const order={seq:seq+1,side:'BUY',quantity:1,remaining:1,created_ms:time+2,status:'CANCELLED',
    limit:null,exit_reason:null,first_close_ms:time+2*step,expires_ms:time+4*step,
    history:[{seq:seq+1,side:'BUY',status:'CANCELLED',at_ms:when,price:0,quantity:0,fee:0,reason:'USER_CANCEL'}]}
  return {...ungraded,seq,signal,state:'UNFILLED',orders:[order]}
}
// #5 can cancel BUY #2 before BUY #6 at the same millisecond. Moving
// the second submission to #5 would leave only #4, too early to cancel.
const collision=(when,seq=4)=>encode([{...cancelled(5,t+step,t+step+3),seq},{...ungraded,seq:3,
  signal:{...ungraded.signal,status:'READY',published_ms:t+3}},cancelled(1,t,when)],asof,7)
await read(new Blob([await collision(t+step+2)]))
await assert.rejects(collision(t+step+2,5))
await assert.rejects(collision(t+step+3))
await assert.rejects(collision(t+2*step-1))
console.log('Paper library: order cancellation before the next buy, including ties and intervening submissions OK')

// A limit records the submission price. Size the whole order from the flat
// book, even when only part fills or it is cancelled without an execution.
{
  const limit=98765.4
  function entry(seq,time,equity) {
    const row=cancelled(seq,time,time+2*step+1)
    const quantity=equity*.1/limit
    Object.assign(row.orders[0],{limit,quantity,remaining:quantity})
    return row
  }
  await read(new Blob([await encode([entry(1,t,10000)],asof,3)]))
  const next=JSON.parse(JSON.stringify(closed),(key,value)=>
    key.endsWith('_ms')?value+9*step:key==='seq' || key.endsWith('_seq')?value+9:value)
  next.duplicate=null
  const equity=10000+settlement.net+next.settlement.net
  const skipped=entry(20,t+18*step,equity)
  const partial=entry(24,t+21*step,equity+1e-11) // small accumulated rounding
  const buy=partial.orders[0], quantity=buy.quantity/4, price=limit-1, fee=quantity*price*.00055
  buy.remaining-=quantity
  buy.history.unshift({...buy.history[0],status:'PARTIAL',reason:'LIMIT',at_ms:buy.first_close_ms,
    quantity,price,fee})
  Object.assign(partial,{state:'HELD',bought:quantity,held:quantity,fees:fee})
  const file=await encode([partial,skipped,next,closed,noOrder],t+29*step,27)
  assert.equal((await read(new Blob([file]))).items[0].held,quantity)
  for (const index of [0,1]) {
    const data=JSON.parse(file)
    const order=data.document.items[index].orders[0]
    // Dropping either one or both net results preserves all fills and fees.
    const stale=(10000+index*settlement.net)*.1/limit
    order.remaining+=stale-order.quantity
    order.quantity=stale
    data.sha256=createHash('sha256').update(JSON.stringify(data.document)).digest('hex')
    await assert.rejects(read(new Blob([JSON.stringify(data)])))
  }
  console.log('Paper limit allocation: starting balance, prior net, cancellation and partial fill OK')
}

// Even if timestamps tie, only the last SUBMIT before BUY owns its fills.
// A later ballot between the buy and the sale must not take over that cycle.
{
  const cycle=structuredClone(closed)
  cycle.duplicate=null
  cycle.signal.audit_seq=11
  for (const [i,o] of cycle.orders.entries()) o.seq=o.history[0].seq=i?9:5
  cycle.settlement.sync_seq=10
  const later={...noOrder,seq:7,duplicate:2,signal:{...cycle.signal,published_ms:cycle.orders[0].created_ms}}
  const data=JSON.parse(await encode([later,cycle],asof,11))
  const loaded=await read(new Blob([JSON.stringify(data)]))
  assert.equal(loaded.items[1].settlement.net,cycle.settlement.net)
  assert.equal(loaded.items[0].settlement,null)
  data.document.items[0].seq=4
  data.sha256=createHash('sha256').update(JSON.stringify(data.document)).digest('hex')
  await assert.rejects(read(new Blob([JSON.stringify(data)])))
  console.log('Paper attribution: only the latest ballot before BUY owns the settlement, including timestamp ties')
}

const screened=screening=>encode([{...ungraded,screening}],t+1,1)
// The observer can hold a position while the personal balance is flat and vice versa.
for (const [reason,reasons,label] of [
  ['SHIELD_VETO',['POSITION_OPEN'],'SHIELD 거부 · 공개 관측 원장 · 기존 포지션 보유'],
  ['POSITION_OPEN',['POSITION_OPEN'],'개인 모의 원장 · 기존 포지션 보유'],
  ['SHIELD_VETO',['DAILY_STOP','DRAWDOWN_HALT'],'SHIELD 거부 · 공개 관측 원장 · 일일 손실 정지 · 낙폭 정지'],
  ['DAILY_STOP',['DAILY_STOP'],'개인 모의 원장 · 일일 손실 정지'],
  ['ORDER_PENDING',['ORDER_PENDING'],'개인 모의 원장 · 미체결 주문 있음'],
  ['MISSING_LEDGER',['MISSING_LEDGER'],'공개 관측 원장 · 원장 자료 부족'],
  ['ADMIN_STOP',['ADMIN_STOP'],'관리자 긴급 정지'],
  ['CALCULATION_FAILED',['CALCULATION_FAILED'],'계산 오류']
]) {
  const screening={reason,reasons}
  assert.equal(screeningText({screening}),label)
  if (['POSITION_OPEN','ORDER_PENDING'].includes(reason)) {
    await assert.rejects(screened(screening)) // no prior BUY
    continue
  }
  const saved=await read(new Blob([await screened(screening)]))
  assert.equal(screeningText(saved.items[0]),label)
  assert.deepEqual(saved.items[0].screening,screening)
}
for (const [reason,reasons] of [['READY',[]],['PAPER_STALE',[]],['ADMIN_STOP',['ADMIN_STOP']],
  ['SHIELD_VETO',['EXPOSURE_REJECTED','CAPACITY_REJECTED']]]) {
  const saved=await read(new Blob([await screened({reason,reasons})]))
  assert.deepEqual(saved.items[0].screening,{reason,reasons})
}
for (const invalid of [null,{}, {reason:'SHIELD_VETO',reasons:[]},
  {reason:'SHIELD_VETO',reasons:['ADMIN_STOP','ADMIN_STOP']},
  {reason:'SHIELD_VETO',reasons:['READY']},{reason:'SHIELD_VETO',reasons:['<script>']},
  {reason:'READY',reasons:['ADMIN_STOP']},{reason:'READY',reasons:[],secret:'private'},
  {reason:'ADMIN_STOP',reasons:['CALCULATION_FAILED']},{reason:'USER_CANCEL',reasons:['USER_CANCEL']}])
  await assert.rejects(screened(invalid))
const ready={reason:'READY',reasons:[]}
await assert.rejects(encode([{...closed,screening:ready},noOrder],asof,9))
await assert.rejects(encode([{...ungraded,signal:{...ungraded.signal,decision:'WAIT'},screening:ready}],t+1,1))
console.log('Paper library: optional submission-time checks, veto reasons, no retroactive attribution OK')

{
  const pending='ORDER_PENDING', held='POSITION_OPEN', flat='READY'
  const check=reason=>({reason,reasons:reason===flat?[]:[reason]})
  // The authenticated report and an independently checksummed V1 file
  // share the same link validation, even without a same-slot block.
  const {linkOutcomes}=await import('../web/analysis/outcomes.js')
  const {activeOrder,totalOf,near}=await import('../web/analysis/library.js')
  const exact=(r,keys)=>Object.keys(r).length===keys.length && keys.every(k=>Object.hasOwn(r,k))
  const first={audit:{items:[{...ungraded.signal,kind:'SUBMIT',seq:1}]},orders:[],settlements:[],
    items:[{seq:1,state:'NO_ORDER',bought:0,sold:0,held:0,fees:0,buy_seq:null,sell_seqs:[],settlement_seq:null}]}
  for (const reason of [flat,pending,held]) {
    first.items[0].screening=check(reason)
    assert.equal(!!linkOutcomes(first,{exact,activeOrder,totalOf,near}),reason===flat)
  }
  async function verify(cycle,seq,at,possible) {
    const close=Math.floor(at/step)*step, end=close+7*step
    const signal={...ungraded.signal,close_ms:close,published_ms:at,start_ms:close+step,
      end_ms:end,status:end<=asof?'READY':'PENDING'}
    const file=reason=>encode([{...ungraded,signal,seq,screening:check(reason)},cycle],asof,12)
    const packet=JSON.parse(await file(possible[0]))
    for (const reason of [pending,held,flat,'EXPOSURE_REJECTED','DAILY_STOP','DRAWDOWN_HALT',
        'CAPACITY_REJECTED','INVALID_LEDGER']) {
      if (possible.includes([pending,held].includes(reason)?reason:flat)) {
        const saved=await read(new Blob([await file(reason)]))
        assert.deepEqual(saved.items[0].screening,check(reason))
      } else {
        await assert.rejects(file(reason))
        packet.document.items[0].screening=check(reason)
        packet.sha256=createHash('sha256').update(JSON.stringify(packet.document)).digest('hex')
        await assert.rejects(read(new Blob([JSON.stringify(packet)])))
      }
    }
  }
  const when=t+2*step+2
  await verify(cancelled(1,t,t+3),5,t+3,[pending,flat])
  await verify(cancelled(1,t,t+3),5,t+4,[flat])
  const partial=cancelled(1,t,when), buy=partial.orders[0]
  const lot={...fill(2,'BUY',t+2*step,100.04),status:'PARTIAL'}
  Object.assign(partial,{state:'HELD',bought:1,held:1,fees:lot.fee})
  buy.quantity=2
  buy.history.unshift(lot)
  // Syncing a partial and then cancelling the remainder takes two commits.
  await read(new Blob([await encode([partial],asof,4)]))
  await assert.rejects(encode([partial],asof,3))
  await verify(partial,5,when-1,[pending])
  await verify(partial,5,when,[pending,held])
  await verify(partial,5,when+1,[held])
  buy.history.pop()
  for (const status of ['PARTIAL','SETTLE_FIRST']) {
    buy.status=status
    await verify(partial,5,t+5*step,[pending]) // no sync even after expiry
    const stale=structuredClone(partial)
    stale.orders[0].history[0].at_ms=buy.expires_ms
    await assert.rejects(encode([stale],asof,5))
  }
  const cycle=structuredClone(closed)
  cycle.signal={...ungraded.signal,status:'READY'}
  cycle.duplicate=null
  cycle.orders[1].seq=cycle.orders[1].history[0].seq=8
  Object.assign(cycle.settlement,{sync_seq:10,created_ms:t+5*step})
  await verify(cycle,4,when-1,[pending]) // no intervening event after BUY #3
  await verify(cycle,5,when-1,[pending,held]) // BUY fill may be recorded late
  await verify(cycle,9,t+5*step,[pending]) // SELL fill recorded at #10
  await verify(cycle,11,t+5*step,[flat]) // same millisecond, after settlement
  // Before SELL #8 the same BUY cannot go back to pending or finish
  // without a free journal slot for the synchronization.
  const report=(seq,reason)=>({...ungraded,seq,signal:{...ungraded.signal,close_ms:t+2*step,
    published_ms:when-1,start_ms:t+3*step,end_ms:t+9*step},screening:check(reason)})
  const batch=(...rows)=>encode([...rows,cycle],asof,12)
  await batch(report(6,held),report(5,held))
  await batch(report(6,held),report(4,pending))  // #5 may synchronize
  await batch(report(6,pending),report(5,pending))
  await assert.rejects(batch(report(6,pending),report(5,held)))
  await assert.rejects(batch(report(5,held),report(4,pending)))
  await assert.rejects(batch(report(6,held),report(5,'MISSING_LEDGER'),report(4,pending)))
  console.log('Paper screens: prior order, partial fill, cancellation, delayed sync and settlement order OK')
}

{
  const {paperPeriods,paperPeriodText,gradeFilters,gradeLines}=await import('../web/analysis/library.js')
  // Sunday 23:55 KST final fill, Monday 00:00 journal sync, 00:10 price window end.
  // The second of two identical signals owns the trade, not the first ballot.
  const monday=Date.parse('2024-04-01T00:00:00+09:00'), close=monday-5*step, end=close+7*step
  const opened=close+2*step, sold=close+4*step
  const cycle=structuredClone(closed)
  const shift=close-cycle.signal.close_ms
  for (const order of cycle.orders) {
    for (const key of ['created_ms','first_close_ms','expires_ms']) order[key]+=shift
    for (const fill of order.history) fill.at_ms+=shift
  }
  Object.assign(cycle.settlement,{opened_ms:opened,closed_ms:sold,created_ms:monday+1})
  let baseline
  for (const [status,at] of [['PENDING',end-1],['READY',end],['SCORED',end+1]]) {
    const graded=status==='SCORED'
    const quote={...(graded?signal:ungraded.signal),status,close_ms:close,published_ms:close+1,
      start_ms:close+step,end_ms:end,recorded_ms:graded?at:null}
    const rows=[{...cycle,signal:quote,duplicate:graded?1:null},{...noOrder,signal:{...quote,published_ms:close}}]
    const saved=await read(new Blob([await encode(rows,at,graded?9:6)]))
    assert.equal(saved.items[0].signal.status,status)
    assert.equal(saved.items[0].duplicate,graded?1:null)
    const details=gradeLines(saved.items)
    assert.ok(details[1].includes('평가 마감 대기 '+(status==='PENDING'?2:0)+'건 · 마감 후 미평가 '+(status==='READY'?2:0)+'건'))
    assert.equal(saved.items.filter(gradeFilters.due).length,status==='READY'?2:0)
    assert.equal(saved.items.filter(gradeFilters.pending_grade).length,status==='PENDING'?2:0)
    assert.equal(saved.items.filter(gradeFilters.excluded_grade).length,0)
    assert.equal(details.filter(s=>s.includes('순손익')).length,graded?0:1)
    if (!graded) {
      assert.ok(details[2].includes('2024-04-01 00:10 KST · 제출 #1'))
      assert.ok(details[3].includes('· 청산 1건 · 순손익 -'))
    }
    assert.deepEqual(gradeLines(saved.items.slice().reverse()),details)
    assert.deepEqual(paperPeriods(saved.items).map(g=>[g.kind,g.start,g.count,g.net,g.cited.seq]),[
      ['month','2024-03',1,cycle.settlement.net,2],['week','2024-03-25',1,cycle.settlement.net,2]])
    const text=paperPeriodText(saved.items)
    baseline??=text
    assert.deepEqual(text,baseline)
    assert.ok(text.some(line=>line.includes('제출 #2 · 청산 기록 #6 · 2024-03-31 23:55 KST')))
  }
  console.log('KST final fill: same March settlement across PENDING, READY and SCORED in April OK')
}

{
  const {paperFillPeriods,paperPeriods,paperPeriodText,validPaperFills}=await import('../web/analysis/library.js')
  // One weighted entry. A single delayed journal write confirms a Sunday
  // sale and a Monday sale on opposite sides of a KST month boundary.
  const midnight=Date.parse('2026-06-01T00:00:00+09:00'), start=midnight-6*step
  const quote={...ungraded.signal,close_ms:start,published_ms:start+1,start_ms:start+step,end_ms:start+7*step}
  const lot=(seq,side,offset,price,quantity,status='FILLED')=>({
    ...fill(seq,side,midnight+offset*step,price),quantity,status,fee:price*quantity*.00055})
  const a=lot(2,'BUY',-4,96*1.0004,.25,'PARTIAL'), b=lot(2,'BUY',-3,104*1.0004,.75)
  const first=lot(4,'SELL',-1,100*.9996,.4,'PARTIAL'), last=lot(4,'SELL',0,105*.9996,.6)
  const buy={...order(a,null),history:[a,b]}
  const partial={...order(first,'USER_EXIT'),status:'PARTIAL',remaining:.6}
  const open={...ungraded,state:'EXITING',signal:quote,orders:[buy,partial],sold:.4,
    bought:1,held:.6,fees:a.fee+b.fee+first.fee}
  const saved=async (row,at,version)=> (await read(new Blob([await encode([row],at,version)]))).items
  const before=await saved(open,midnight-step+1,5)
  const expected=h=>(h.price-102*1.0004)*h.quantity-(a.fee+b.fee)*h.quantity-h.fee
  const closeTo=(x,y)=>assert.ok(Math.abs(x-y)<1e-12,x+' vs '+y)
  assert.ok(validPaperFills(before,expected(first)))
  assert.equal(validPaperFills(before,0),false)
  assert.deepEqual(paperPeriods(before),[])
  assert.deepEqual(paperFillPeriods(before).map(g=>g.start),['2026-05','2026-05-25'])
  const pending=paperPeriodText(before).join('\n')
  assert.match(pending,/주별·월별 실현 손익/)
  assert.match(pending,/매도 체결 기준 · 부분 매도 포함/)
  assert.match(pending,/월간 2026-05 · 매도 체결 1건 · 실현 순손익 -/)
  assert.match(pending,/최근 체결 · 제출 #1 · 매도 #4 · 2026-05-31 23:55 KST · 0.4 BTC/)
  assert.doesNotMatch(pending,/주별·월별 청산 손익|2026-06/)
  await assert.rejects(encode([open],midnight-step-1,5))

  // Exercise both directions. A valid checksum must not turn a journal
  // with no possible PAPER_SYNC into realized monthly profit or loss.
  async function impossible(rows,at,version,mutate) {
    const packet=JSON.parse(await encode(rows,at,version))
    await read(new Blob([JSON.stringify(packet)]))
    const d=packet.document
    mutate(d)
    await assert.rejects(encode(d.items,d.asof_ms,d.version))
    packet.sha256=createHash('sha256').update(JSON.stringify(d)).digest('hex')
    await assert.rejects(read(new Blob([JSON.stringify(packet)])),mutate.toString())
  }
  const moveSale=(row,seq)=>{
    const sell=row.orders[1]
    sell.seq=sell.history[0].seq=seq
  }
  const at=first.at_ms+1
  await impossible([open],at,5,d=>d.version=4) // #4 is the order itself
  await impossible([open],at,5,d=>moveSale(d.items[0],3)) // #2 BUY still pending
  const invested={...open,state:'HELD',orders:[buy],fees:a.fee+b.fee,sold:0,held:1}
  await impossible([invested],at,3,d=>d.version=2) // no later observation or sale
  const reserve=structuredClone(open)
  moveSale(reserve,1015)
  await impossible([reserve],at,1017,d=>moveSale(d.items[0],1016)) // #1017 reserved for stop
  const automatic=structuredClone(open)
  moveSale(automatic,3)
  automatic.orders[1].exit_reason='STOP' // protective sale in the BUY sync
  closeTo(paperFillPeriods(await saved(automatic,at,4))[0].net,expected(first))
  const observation=(seq,time,reason='ORDER_PENDING')=>{
    const close=Math.floor(time/step)*step
    return {...ungraded,seq,screening:{reason,reasons:[reason]},signal:{...quote,close_ms:close,
      published_ms:time,start_ms:close+step,end_ms:close+7*step}}
  }
  // A free event before the last pending screen cannot clear the BUY.
  const manual=structuredClone(open)
  moveSale(manual,5)
  await impossible([observation(3,b.at_ms),manual],at,6,d=>d.items[0].seq=4)
  await read(new Blob([await encode([observation(4,b.at_ms,'POSITION_OPEN'),manual],at,6)]))
  // A free #5 is too early for this partial sale. A later #7 would work.
  await impossible([observation(6,first.at_ms-1),open],at,7,d=>d.version=6)
  await read(new Blob([await encode([observation(6,first.at_ms),open],at,6)]))
  // No gap in 36 later submissions. A truncated recent-event view would
  // lose the original order and could not establish this contradiction.
  const occupied=Array.from({length:36},(_,i)=>observation(40-i,at))
  await impossible([...occupied,open],at,41,d=>d.version=40)
  const graded={...open,signal:{...quote,status:'SCORED',audit_seq:5,recorded_ms:quote.end_ms,
    change_pct:signal.change_pct,open:signal.open,close:signal.close}}
  await impossible([graded],quote.end_ms,6,d=>d.version=5) // #5 is a price audit

  const sale={...order(first,'USER_EXIT'),history:[first,last]}
  const fees=open.fees+last.fee, net=1-205*.0004-fees
  const settlement={sync_seq:5,opened_ms:a.at_ms,closed_ms:last.at_ms,created_ms:midnight+10000,
    reason:'USER_EXIT',gross:1,net,fees,spread:205*.0001,slippage:205*.0003}
  const done={...open,state:'CLOSED',orders:[buy,sale],held:0,sold:1,fees,settlement}
  const rows=await saved(done,midnight+10000,5)
  const groups=paperFillPeriods(rows)
  assert.deepEqual(groups.map(g=>[g.start,g.count]),[['2026-06',1],['2026-05',1],['2026-06-01',1],['2026-05-25',1]])
  for (const [i,g] of groups.entries()) {
    const h=i%2?first:last
    assert.equal(g.quantity,h.quantity)
    closeTo(g.net,expected(h))
    closeTo(g.entry_fee,(a.fee+b.fee)*h.quantity)
    closeTo(g.exit_fee,h.fee)
  }
  closeTo(groups[0].net+groups[1].net,net)
  assert.deepEqual(paperPeriods(rows).map(g=>[g.start,g.net]),[['2026-06',net],['2026-06-01',net]])
  assert.ok(validPaperFills(rows,net))
  const deferred=a.fee+b.fee
  assert.equal(groups[0].entry_fee,deferred-deferred*first.quantity)
  assert.equal(validPaperFills(rows,expected(last)),false)
  const moved=structuredClone(rows)
  moved[0].settlement.net++
  assert.equal(validPaperFills(moved,net),false)
  const text=paperPeriodText(rows).join('\n')
  assert.match(text,/주간 2026-06-01 시작 · 매도 체결 1건 · 실현 순손익 \+/)
  assert.match(text,/배분 매수 수수료 .* USDT · 매도 수수료 .* USDT/)
  const delayed=JSON.parse(JSON.stringify(done),(k,v)=>k.endsWith('_ms') && v!==null?v+step:v)
  const merged=paperFillPeriods(await saved(delayed,midnight+step+10000,5))
  assert.deepEqual(merged.map(g=>g.start),['2026-06','2026-06-01'])
  for (const g of merged) {
    assert.equal(g.count,2)
    assert.equal(g.last.at_ms,midnight+step)
    closeTo(g.net,net)
    closeTo(g.entry_fee+g.exit_fee,fees)
  }

  // Expiry of the unfinished sale creates neither a fill nor a new fee.
  const expiry={...partial,status:'EXPIRED',history:[first,{...lot(4,'SELL',1,0,0,'EXPIRED'),reason:'TTL'}]}
  const held={...open,state:'HELD',orders:[buy,expiry],signal:{...quote,status:'READY'}}
  assert.deepEqual(paperFillPeriods(await saved(held,midnight+step+1,6)),paperFillPeriods(before))
  // The file may be written long after an earlier partial, but a partial
  // on the last eligible bar requires an immediate terminal transition.
  const late={...open,signal:held.signal}, asof=partial.expires_ms+1
  assert.deepEqual(paperFillPeriods(await saved(late,asof,5)),paperFillPeriods(before))
  const packet=JSON.parse(await encode([late],asof,5))
  packet.document.items[0].orders[1].history[0].at_ms=partial.expires_ms
  packet.sha256=createHash('sha256').update(JSON.stringify(packet.document)).digest('hex')
  await assert.rejects(read(new Blob([JSON.stringify(packet)])))
  const atExpiry=structuredClone(held)
  atExpiry.orders[1].history[0].at_ms=partial.expires_ms
  const justified=paperFillPeriods(await saved(atExpiry,asof,6))
  assert.deepEqual(justified.map(g=>[g.start,g.count]),[['2026-06',1],['2026-06-01',1]])
  closeTo(justified[0].net,expected(first))
  const second=lot(7,'SELL',3,last.price,last.quantity)
  const reissued={...done,signal:held.signal,orders:[buy,expiry,{...order(second,'USER_EXIT'),quantity:.6}],
    settlement:{...settlement,sync_seq:8,closed_ms:second.at_ms,created_ms:second.at_ms+1}}
  const again=paperFillPeriods(await saved(reissued,second.at_ms+1,8))
  assert.deepEqual(again.map(g=>g.last.sell),[7,4,7,4])
  closeTo(again[0].net+again[1].net,net)
  // A replacement may reuse the expiry sync, even for USER_EXIT.
  const adjacent=structuredClone(reissued)
  adjacent.orders[2].seq=adjacent.orders[2].history[0].seq=5
  adjacent.settlement.sync_seq=6
  const afterExpiry=paperFillPeriods(await saved(adjacent,second.at_ms+1,6))
  assert.deepEqual(afterExpiry.map(g=>g.last.sell),[5,4,5,4])
  closeTo(afterExpiry[0].net+afterExpiry[1].net,net)
  console.log('Paper journal slots: manual, protective, expiry, pending, timestamps, audit and 36 later ballots OK')
  assert.deepEqual(paperFillPeriods(max),[])
  console.log('KST sell fills: weighted entry, open partial, expiry, reissue, cutoff, fees and monthly/weekly reconciliation OK')
}

{
  // V147 keeps the first purchase price exactly. Dividing its notional
  // back by the quantity changes the sign of this near-break-even exit.
  const {paperFillPeriods}=await import('../web/analysis/library.js')
  const cycle=structuredClone(closed)
  const qty=.003, prices=[90038.70108,90137.79815457902]
  cycle.bought=cycle.sold=qty
  cycle.fees=0
  for (const [i,o] of cycle.orders.entries()) {
    const price=prices[i], fee=qty*price*5.5/10000
    o.quantity=qty
    Object.assign(o.history[0],{quantity:qty,price,fee})
    cycle.fees+=fee
  }
  const cost=qty*prices[0]/1.0004, proceeds=qty*prices[1]/.9996
  const net=2.1094237467877974e-14 // PositionLedger.apply in offline_position_ledger_v147
  Object.assign(cycle.settlement,{gross:proceeds-cost,net,fees:cycle.fees,
    spread:(proceeds+cost)*.0001,slippage:(proceeds+cost)*.0003})
  const file=await read(new Blob([await encode([cycle,noOrder],asof,9)]))
  assert.deepEqual(paperFillPeriods(file.items).map(g=>g.net),[net,net])
  console.log('V147 realized net: first price and sequential entry fees preserve signs at break-even OK')
}

// Offline V1 has no sealed COMMANDER hit flag. Count the actual BUY owner's
// exit using only the checked score window, including a second same-bar ballot.
{
  const {savedCrossOutcome: classify,crossSummary,crossFilters,crossOutcome} =
    await import('../web/analysis/library.js')
  const [exit,skipped]=doc.items
  assert.equal(crossOutcome(exit),null)
  assert.equal(classify(exit),'hit_price_loss')
  assert.equal(classify(skipped),null)
  assert.equal(crossSummary(doc.items,classify).duplicates,1)
  assert.equal(crossSummary(doc.items,classify).hit_loss,1)
  assert.equal(crossFilters.hit_loss(classify(exit)),true)
  assert.equal(crossFilters.miss_profit(classify(exit)),false)
  const flat={...closed,duplicate:null,signal:{...signal,change_pct:0,close:100}}
  const same=await read(new Blob([await encode([flat],asof,9)]))
  assert.equal(classify(same.items[0]),'miss_price_loss')
  const early={...closed,duplicate:null,signal:{...ungraded.signal}}
  for (const [when,status] of [[t+5*step,'PENDING'],[asof,'READY'],[asof,'UNPINNED']]) {
    const record={...early,signal:{...early.signal,status}}
    const loaded=await read(new Blob([await encode([record],when,9)]))
    const code=classify(loaded.items[0])
    assert.equal(code,status==='UNPINNED'?'excluded':'waiting')
    assert.equal(crossFilters.waiting(code),status!=='UNPINNED')
    assert.equal(crossSummary(loaded.items,classify).compared,0)
  }
  for (const signal of [{...exit.signal,open:null},{...exit.signal,close:99},{...exit.signal,change_pct:0}])
    assert.equal(classify({...exit,signal}),'excluded')
  assert.equal(classify({...exit,state:'EXITING'}),null)
  console.log('Paper V1 rechecked six-bar comparisons, matching prices, waiting and duplicate ownership OK')
}

{
  const {gradeFilters,gradeLines}=await import('../web/analysis/library.js')
  const before=await read(new Blob([await encode([ungraded],t+1,1)]))
  assert.ok(before.asof_ms<before.items[0].signal.start_ms)
  assert.ok(gradeLines(before.items)[1].startsWith('평가 마감 대기 1건'))
  const rows=['ARCHIVE','UNPINNED','LATE','READY','READY','PENDING','SCORED'].map((status,i)=>
    ({...noOrder,seq:i+1,signal:{...signal,status,end_ms:t+i*step}}))
  assert.deepEqual(gradeLines([]),[])
  assert.deepEqual(rows.filter(gradeFilters.excluded_grade).map(r=>r.seq),[1,2,3])
  const mixed=gradeLines(rows.reverse())
  assert.ok(mixed.includes('평가 마감 대기 1건 · 마감 후 미평가 2건 · 평가 제외 3건'))
  assert.ok(mixed.some(line=>line.endsWith('제출 #4')))
  assert.ok(mixed.some(line=>line.endsWith('제출 #6')))
  assert.ok(!mixed.some(line=>/손익|시세 공백/.test(line)))
  const settled=rows.filter(r=>r.seq>=4 && r.seq<7).map((row,i)=>({...row,
    state:'CLOSED',settlement:{sync_seq:row.seq+10,net:[1.5,2.5,-4.5][i]}}))
  const parts=gradeLines(settled)
  assert.ok(parts.some(line=>line.endsWith('제출 #4 · 청산 기록 #14')))
  assert.ok(parts.some(line=>line.endsWith('제출 #6 · 청산 기록 #16')))
  assert.ok(parts.includes('마감 후 미평가 · 청산 2건 · 순손익 -2 USDT'))
  assert.ok(parts.includes('평가 마감 대기 · 청산 1건 · 순손익 +1.5 USDT'))
  console.log('Frozen submission deadlines, separate realized amounts and exclusion reasons OK')
}
