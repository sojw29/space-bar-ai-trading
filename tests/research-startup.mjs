// Run with node tests/research-startup.mjs. Exercise the dashboard's actual
// refresh, deadline, interrupt, trial loading and render paths without a server.
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'
import {setImmediate as settle} from 'node:timers/promises'

const source=readFileSync(new URL('../web/analysis/app.js',import.meta.url),'utf8')
const start=source.indexOf('function render()')
const end=source.indexOf('function choose(',start)
assert.ok(start>=0 && end>start)
const dashboard=source.slice(start,end)
const digest='d'.repeat(64)

function harness(mode) {
  const nodes={pages:{hidden:true},loading:{hidden:false},refresh:{},'office-link':{}}
  const timers=new Map()
  let now=0, wallOffset=0
  function fire(ms) {
    const entry=[...timers].find(([,delay])=>delay===ms)
    assert.ok(entry,'timer not scheduled at '+ms)
    timers.delete(entry[0])
    now+=ms
    entry[0]()
  }
  const state={
    mode, nodes, fire, reads:0, trials:0, ballots:0,
    AbortController, TextDecoder, document:{hidden:false}, navigator:{onLine:true},
    Date:{now:()=>now+wallOffset,parse:Date.parse},performance:{now:()=>now},
    setTimeout(fn,ms){timers.set(fn,ms);return fn},
    clearTimeout(fn){timers.delete(fn)},
    delays:()=>[...timers.values()],
    $:id=>nodes[id],page:'home',data:undefined,timer:null,request:null,studyClockHold:false,
    lost:false,checking:false,lastLive:null,chartFault:'',wallStart:0,received:0,
    currentBar:()=>false,chartHashes:async()=>[],acceptChart(){},reloadIssue:()=>'',
    chartIssue:()=>state.mode==='chart'?'invalid chart':'',
    digestHex:async()=>digest,costImpact:()=>({}),
    health(){
      if (state.mode==='render') {
        state.mode='ok'
        throw Error('one interrupted first render')
      }
    },
    priceChart(){},meeting(){state.ballots++},backtest(){},
    async fetch(url,{signal}) {
      if (url==='/api/trials/'+digest) {
        state.trials++
        if (state.mode==='lateTrial') {fire(10000);signal.throwIfAborted()}
        return {ok:true,arrayBuffer:async()=>new TextEncoder().encode('[{},{}]').buffer}
      }
      assert.equal(url,'/api/analysis')
      state.reads++
      if (state.mode==='headers') {fire(10000);signal.throwIfAborted()}
      if (state.mode==='network') throw new TypeError('connection unavailable')
      if (state.mode==='abort') throw new DOMException('unrelated abort','AbortError')
      const status=typeof state.mode==='number'?state.mode:200
      return {ok:status===200,status,headers:{get:()=>null},async json(){
        if (state.mode==='slowAnalysis') now+=8500
        if (state.mode==='wall') wallOffset+=9000
        if (state.mode==='expired') now+=10000
        if (state.mode==='body') {fire(10000);signal.throwIfAborted()}
        if (state.mode==='invalid') throw new SyntaxError('invalid JSON')
        return {snapshot_id:digest,trials_path:'/api/trials/'+digest,symbol:'BTCUSDT',paper_only:true,
          live_trading_approved:false,orders_enabled:state.mode==='unsafe',validated_edge:false,
          pending:[],market:{close_ms:1800000000000}}
      }}
    }
  }
  runInNewContext(dashboard,state)
  return state
}

for (const mode of ['headers','body']) {
  const app=harness(mode)
  await app.refresh()
  assert.equal(app.nodes.pages.hidden,true)
  assert.equal(app.data,undefined)
  assert.equal(app.trials,0)
  assert.deepEqual(app.delays(),[2500])
  app.mode='ok'
  app.fire(2500)
  await settle()
  assert.equal(app.reads,2)
  assert.equal(app.nodes.pages.hidden,false)
  assert.equal(app.ballots,1)
  assert.equal(app.lost,false)
  const last=app.data
  app.mode=mode
  await app.refresh()
  assert.equal(app.data,last)
  assert.equal(app.nodes.pages.hidden,false)
  assert.equal(app.lost,true)
  assert.deepEqual(app.delays(),[30000])
}

{
  const app=harness('body')
  await app.refresh()
  app.fire(2500)
  await settle()
  assert.equal(app.reads,2)
  assert.deepEqual(app.delays(),[30000])
  assert.equal(app.ballots,0)
}

for (const mode of [429,503,'network','abort','invalid','chart','unsafe','lateTrial','offline']) {
  const app=harness(mode==='offline'?'body':mode)
  if (mode==='offline') app.navigator.onLine=false
  await app.refresh()
  assert.deepEqual(app.delays(),[30000],String(mode))
  assert.equal(app.data,undefined)
  assert.equal(app.ballots,0)
  assert.equal(app.lost,true)
}

{
  const app=harness('body')
  await app.refresh()
  app.document.hidden=true
  app.interrupt(false)
  await app.refresh()
  assert.deepEqual(app.delays(),[])
  assert.equal(app.reads,1)
}

{
  const app=harness('render')
  await app.refresh()
  assert.ok(app.data)
  assert.equal(app.nodes.pages.hidden,true)
  assert.deepEqual(app.delays(),[30000])
  await app.refresh()
  assert.equal(app.nodes.pages.hidden,false)
  assert.equal(app.nodes.loading.hidden,true)
  assert.equal(app.ballots,1)
  await app.refresh()
  assert.equal(app.ballots,1,'visible identical refresh must preserve expanded evidence')
  assert.equal(app.trials,1)
}
// Spare the chart's verification budget even when timers have not fired.
// A slow phone can advance wall time while its monotonic clock is paused.
for (const mode of ['slowAnalysis','wall','expired']) {
  const app=harness(mode)
  await app.refresh()
  assert.equal(app.trials,0,'do not start an optional fetch without time to verify it')
  if (mode==='expired') {
    assert.equal(app.data,undefined)
    assert.equal(app.lost,true)
    assert.equal(app.ballots,0)
    continue
  }
  assert.equal(app.nodes.pages.hidden,false)
  assert.equal(app.lost,false)
  assert.equal(app.ballots,1)
  assert.match(app.data.trialIssue,/백테스트 자료 수신 보류/)
  assert.equal(app.data.trials,undefined)
  assert.equal(app.data.cost_impact,undefined)
  app.mode='ok'
  await app.refresh()
  assert.equal(app.trials,1)
  assert.equal(app.data.trialIssue,undefined)
  assert.equal(app.data.trials.length,2)
  assert.equal(app.ballots,1)
  app.mode=mode
  await app.refresh()
  assert.equal(app.trials,1)
  assert.equal(app.data.trials.length,2,'already verified same-path evidence stays available')
}
console.log('Dashboard startup deadline, bounded retry, offline and error backoff, stale chart and render recovery OK')
