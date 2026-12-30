// Exercise the same verifier used by the authenticated export and the standalone HTML.
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {createHash} from 'node:crypto'
const source=readFileSync(new URL('../web/analysis/library.js',import.meta.url),'utf8')
const {libraryRoles,libraryAt,readLibrary,encodeLibrary}=await import('data:text/javascript;charset=utf-8,'+encodeURIComponent(source))
const t=1800000000000, step=300000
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
