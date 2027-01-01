// Read and TXT share this gate. Synthetic trades mirror the five events per
// round trip or three per cancelled buy and the two different 30-row caps.
import assert from 'node:assert/strict'
import {verifiedPaperHistory,validCallReport,sessionDeadline,observerState} from '../web/analysis/desk.js'
// A later read of the public observer can invalidate a proposal without
// changing its price or the user's private paper book.
{
  const end=1800000000000, at=offset=>new Date(end+offset).toISOString()
  const flags={paper_only:true,orders_enabled:false}
  const info={state:'MATCHED',gap_bars:0,close_ms:end}
  const levels={daily_stopped:false,drawdown_halted:false}
  const view={...flags,status:'CURRENT',close_ms:end,checked:at(0),
    chart_check:{status:'MATCHED',differences:0},ledger:{close:100,quantity:0,levels}}
  const data={...flags,source:'BYBIT',status:'CURRENT',symbol:'BTCUSDT',live_trading_approved:false,
    market:{close_ms:end,bars:[{timestamp_ms:end-300000,close:100}]},asof:at(2000),
    desk:{observer:info},observations:{bybit:view}}
  const state=(extra={})=>observerState(data,{current:true,priceVerified:true,...extra})
  assert.equal(state(),'MATCHED')
  assert.equal(state({lost:true}),'OFFLINE')
  assert.equal(state({checking:true}),'CHECKING')
  assert.equal(state({current:false}),'STALE_MARKET')
  for (const bad of [{priceVerified:false},{lost:true,fault:'invalid close'}])
    assert.equal(state(bad),'UNVERIFIED')
  for (const mutate of [
    d=>d.desk.observer.state={toString:0},d=>d.desk.observer.state='HISTORY',
    d=>d.orders_enabled=true,d=>d.symbol='ETHUSDT',d=>d.asof=at(300000),
    d=>d.observations.bybit.checked=at(2001),d=>d.observations.bybit.chart_check.differences=1,
    d=>d.observations.bybit.ledger.levels.daily_stopped=true,d=>d.market.bars[0].close++,
    d=>d.observations.bybit.ledger.quantity=1,d=>delete d.desk.observer,
  ]) {
    const copy=structuredClone(data)
    mutate(copy)
    assert.equal(observerState(copy,{current:true,priceVerified:true}),'UNVERIFIED')
  }
  info.state='POSITION_OPEN'
  view.ledger.quantity=1
  assert.equal(state(),'POSITION_OPEN')
  view.status=info.state='FAILED'
  assert.equal(state(),'FAILED')
  view.status=info.state='DELAYED'
  assert.equal(state(),'UNVERIFIED')
  view.close_ms=info.close_ms=end-22*300000
  info.gap_bars=22
  assert.equal(state(),'DELAYED')
  info.gap_bars=21
  assert.equal(state(),'UNVERIFIED')
  console.log('Public observer: verified, delayed, conflicting, offline and open-position controls OK')
}

// An adjusted clock followed by sleep must preserve both original limits.
const initial=sessionDeadline(null,{wall:0,tick:0},100000)
const corrected=sessionDeadline(initial,{wall:21000,tick:1000},97000)
assert.deepEqual(corrected,{wall:100000,tick:98000})
assert.deepEqual(sessionDeadline(corrected,{wall:2000,tick:6000},96000),{wall:98000,tick:98000})

function sample(count,cancelled=false) {
  const step=300000, base=1800000000000, asof_ms=base+count*8*step
  const flags={paper_only:true,orders_enabled:false}
  const events=cancelled?3:5
  const meta={...flags,owner:'fixture',version:count*events}
  const audit={...flags,total:count,scored:0,pending:count,used_for_book:false,items:[],
    statistics:{agents:[],windows:0,overlaps:0}}
  const orders=[],items=[],settlements=[],closed=[]
  // V145 impacts on 100 and 101 reference prices.
  const buyPrice=100*1.0004, sellPrice=101*.9996
  const fees=(buyPrice+sellPrice)*.00055, net=sellPrice-buyPrice-fees
  const spread=.0201, slippage=.0603
  for (let n=count-1;n>=0;n--) {
    const seq=n*events+1, signal_ms=base+n*8*step, opened_ms=signal_ms+2*step, closed_ms=opened_ms+2*step
    const start_ms=signal_ms+step, end_ms=start_ms+6*step
    audit.items.push({seq,kind:'SUBMIT',decision:'LONG',source:'BYBIT',status:'READY',
      close_ms:signal_ms,published_ms:signal_ms+1,start_ms,end_ms})
    const signal={submission:seq,signal_ms,grade:'READY',audit_seq:null,change_pct:null,start_ms,end_ms}
    if (cancelled) {
      const buy={seq:seq+1,side:'BUY',status:'CANCELLED'}
      orders.push({...signal,...buy,quantity:1,remaining:1,settled_seq:null,limit:null,exit_reason:null,
        created_ms:signal_ms+2,first_close_ms:opened_ms,expires_ms:closed_ms,
        history:[{...buy,at_ms:signal_ms+3,reason:'USER_CANCEL',quantity:0,price:0,fee:0}]})
      items.push({seq,state:'UNFILLED',buy_seq:buy.seq,sell_seqs:[],settlement_seq:null,
        bought:0,sold:0,held:0,fees:0})
      continue
    }
    const reason='USER_EXIT'
    const fill=(id,side,at_ms,price)=>({...signal,seq:id,side,status:'FILLED',quantity:1,remaining:0,
      settled_seq:seq+4,limit:null,exit_reason:side==='SELL'?reason:null,
      created_ms:at_ms-2*step+2,first_close_ms:at_ms,expires_ms:at_ms+2*step,
      history:[{seq:id,side,status:'FILLED',at_ms,reason:'MARKET',quantity:1,price,fee:price*.00055}]})
    orders.push(fill(seq+3,'SELL',closed_ms,sellPrice),fill(seq+1,'BUY',opened_ms,buyPrice))
    items.push({seq,state:'CLOSED',buy_seq:seq+1,sell_seqs:[seq+3],settlement_seq:seq+4,
      bought:1,sold:1,held:0,fees})
    const round={submission:seq,signal_ms,opened_ms,closed_ms,reason,gross:1,net,fees,spread,slippage}
    closed.push(round)
    settlements.push({...round,...signal,sync_seq:seq+4,created_ms:closed_ms+1})
  }
  const realized=net*closed.length, cash=10000+realized
  const paper={...flags,closed:closed.slice(0,30),history:orders.slice(0,30).flatMap(r=>r.history),
    quantity:0,average_entry:0,fees:fees*closed.length,spread:spread*closed.length,slippage:slippage*closed.length,realized,unrealized:0,
    cash,equity:cash,day_open:10000,peak:cash,close_ms:closed[0]?.closed_ms??orders[0].signal_ms,price:101,
    daily_stopped:false,drawdown_halted:false,pending:null,proposal:null}
  const doc={source:'BYBIT',symbol:'BTCUSDT',asof_ms,items:structuredClone(cancelled?orders:settlements)}
  return {
    journal:{...meta,paper,audit:{...audit,items:audit.items.slice(0,30)},session_expires:asof_ms/1000+60},
    trades:cancelled?{...meta,order_review:doc}:{...meta,trade_review:doc},
    full:{...meta,outcomes:{format:'SPACE_BAR_OUTCOMES_V1',asof_ms:asof_ms+1,audit,orders,items,settlements}}
  }
}

async function check(input,change=()=>{},status=200,interrupt='') {
  const {journal,trades,full}=structuredClone(input)
  const orders=!!trades.order_review
  change((trades.order_review??trades.trade_review).items,full)
  const controller=new AbortController(), signal=controller.signal
  let active=true,closed=false,calls=0
  const original=globalThis.fetch
  globalThis.fetch=async(url,options)=>{
    calls++
    assert.equal(url,'/api/desk')
    assert.equal(options.method,'POST')
    assert.equal(options.cache,'no-store')
    assert.equal(options.signal,signal)
    assert.deepEqual(JSON.parse(options.body),{action:'outcomes',owner:journal.owner,expected:journal.version})
    if (interrupt==='replaced') active=false
    return {ok:status===200,status,json:async()=>{
      if (interrupt==='hidden') active=false
      if (interrupt==='aborted') controller.abort()
      return full
    }}
  }
  try {
    const ok=await verifiedPaperHistory(trades,journal,{orders,signal,active:()=>active,close:()=>{closed=true}})
    assert.equal(closed,[401,403].includes(status) && interrupt!=='replaced')
    return {ok,calls}
  } finally { globalThis.fetch=original }
}

const [short,cap,older]=[29,30,31].map(n=>sample(n))
assert.deepEqual(await check(short),{ok:true,calls:0})
assert.deepEqual(await check(cap),{ok:true,calls:1})
assert.deepEqual(await check(older),{ok:true,calls:1})
const wrongBalance=structuredClone(older)
wrongBalance.journal.paper.realized+=.01
assert.deepEqual(await check(wrongBalance),{ok:false,calls:1})
delete wrongBalance.journal.paper.realized
assert.deepEqual(await check(wrongBalance),{ok:false,calls:0})
assert.deepEqual(await check(older,items=>items[0].net++),{ok:false,calls:0})
// The oldest row passes a recent-only check. The last case also changes
// the second report, so comparing lists alone would still be insufficient.
const alter=items=>{items.at(-1).gross-=100;items.at(-1).net-=100}
for (const change of [
  items=>items.pop(),alter,items=>items.at(-1).created_ms++,
  (_,r)=>r.version++,(_,r)=>r.owner='another',(_,r)=>r.outcomes.asof_ms-=2,
  (_,r)=>r.outcomes.asof_ms=older.journal.session_expires*1000,
  (_,r)=>r.outcomes.orders.pop(),
  (items,r)=>{for (const a of [items,r.outcomes.settlements]) { a.at(-1).gross+=10; a.at(-1).spread+=10 }},
  (items,r)=>{alter(items);alter(r.outcomes.settlements)}
]) assert.deepEqual(await check(older,change),{ok:false,calls:1},change.toString())
for (const status of [401,403,409,500])
  assert.equal((await check(older,undefined,status)).ok,false)
for (const interruption of ['replaced','hidden','aborted'])
  assert.equal((await check(older,undefined,200,interruption)).ok,false)
assert.equal((await check(older,undefined,403,'replaced')).ok,false)
console.log('Settlement history: 29/30/31, full fills, missing and altered rows, stale sessions')

const [few,limit,all]=[29,30,31].map(n=>sample(n,true))
assert.deepEqual(await check(few),{ok:true,calls:0})
assert.deepEqual(await check(limit),{ok:true,calls:1})
assert.deepEqual(await check(all),{ok:true,calls:1})
assert.deepEqual(await check(all,items=>items.pop()),{ok:false,calls:1})
assert.deepEqual(await check(all,items=>items.at(-1).history[0].reason='ADMIN_STOP'),{ok:false,calls:1})
assert.deepEqual(await check(all,items=>items[0].history[0].reason='ADMIN_STOP'),{ok:false,calls:0})
assert.deepEqual(await check(all,(_,r)=>r.version++),{ok:false,calls:1})
assert.equal((await check(all,undefined,401)).ok,false)
assert.equal((await check(all,undefined,200,'replaced')).ok,false)
console.log('Order history: 29/30/31 zero-fill cancellations, omissions and changed reasons')

// No journal write is needed when the 30-minute observation window closes
// between the initial document and the full-history cross-check.
for (const cancelled of [false,true]) for (const count of [30,31]) {
  const state=sample(count,cancelled)
  const doc=state.trades.trade_review??state.trades.order_review
  const end=doc.items[0].end_ms
  state.journal.audit.items[0]={...state.journal.audit.items[0],status:'PENDING'}
  doc.asof_ms=end-1
  doc.items[0].grade='PENDING'
  state.full.outcomes.asof_ms=end
  assert.deepEqual(await check(state,items=>Object.freeze(items[0])),{ok:true,calls:1})
  for (const change of [
    items=>items[0].created_ms++,
    (_,r)=>r.version++,
    (_,r)=>r.outcomes.asof_ms--, // READY one millisecond too early
    (_,r)=>r.outcomes.asof_ms-=2,
    (_,r)=>(cancelled?r.outcomes.orders:r.outcomes.settlements)[0].grade='SCORED'
  ]) assert.equal((await check(state,change)).ok,false,change.toString())
}
console.log('Order and settlement history: PENDING to READY only at the window close')

// A draft call can have linked questions and unrelated actions on another
// candle. Only the server's last 30 private actions are visible in the desk.
{
  const close_ms=1800000000000, source='BYBIT', meeting_id='a'.repeat(32)
  const active={source,close_ms,meeting_id}
  const meta={owner:'fixture',version:5,paper_only:true,orders_enabled:false}
  const audit={paper_only:true,orders_enabled:false,total:0,scored:0,pending:0,used_for_book:false,
    items:[],statistics:{agents:[],windows:0,overlaps:0}}
  const events=[
    {seq:2,created_ms:close_ms+1,kind:'CONVENE',data:{...active,rows:{COMMANDER:{decision:'WAIT'}}}},
    {seq:3,created_ms:close_ms+2,kind:'ASK',data:active},
    {seq:5,created_ms:close_ms+4,kind:'RUN',data:{source:'CSV',close_ms,meeting_id:null}}
  ]
  const journal={...meta,total:3,session_expires:close_ms/1000+60,events,active,audit}
  const call={seq:2,created_ms:close_ms+1,source,close_ms,initial:'WAIT',runs:0,questions:1,state:'OPEN',submit_seq:null}
  const valid=calls=>validCallReport({...meta,audit_history:{asof_ms:close_ms+5,audit},calls},journal)
  assert.ok(valid([call]))
  assert.ok(valid(null))
  assert.ok(!valid([{...call,questions:0,runs:1}]))
  assert.ok(!valid([{...call,questions:0}]))
  assert.ok(!valid([{...call,runs:1}]))
  assert.ok(!valid([call,{...call,seq:1,created_ms:close_ms,questions:0,state:'REPLACED'}]))
  assert.ok(!valid([]))
}
