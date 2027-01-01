// Node + local Python only. Check the dashboard against the registered
// calculator, including incomplete pairs, two rejected legs, and empty folds.
import assert from 'node:assert/strict'
import {execFileSync} from 'node:child_process'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'

const source=readFileSync(new URL('../web/analysis/app.js',import.meta.url),'utf8')
const start=source.indexOf('const filterScenarios=')
const end=source.indexOf('let displayedFilterStudy',start)
assert.ok(start>=0 && end>start)
const state={data:{asof:'2024-10-01T00:00:00Z'}}
runInNewContext(source.slice(start,end),state)

// Unit fixtures supply only the opportunity schedule, never estimates or
// statistics. Use the real price, fee, eligibility and summary calculations.
const script=`
import json, sys
from unittest.mock import patch
sys.path.insert(0, ".")
from agents import paper_room_filter_study as engine, paper_room_trial as trial

start = 1725753600000  # 2024-09-08 00:00 UTC
rows = [dict(timestamp_ms=start+(i-engine.TRAIN_BARS)*engine.I, open=100., high=100.,
             low=100., close=100., volume=1000.) for i in range(engine.BARS)]

def case(selected, exit_open, entry_volume=2000., exit_volume=2000.):
    inputs = dict(entry_open=100., exit_open=exit_open, quantity=10.,
                  entry_volume=entry_volume, exit_volume=exit_volume)
    return dict(selected=selected, **{s: engine._quote(inputs, s) for s in engine.SCENARIOS})

def result(schedule):
    with patch.object(engine, "_period", side_effect=schedule):
        study = engine.study(rows)
    del study["limitations"]
    for fold in study["folds"]:
        del fold["cases"]
    end = rows[-1]["timestamp_ms"] + engine.I
    return dict(version="PAPER_FILTER_RESULT_1", comparison=study, timing="HISTORICAL",
                source="BYBIT_USDT_PERPETUAL_5M", symbol="BTCUSDT", test_start_ms=start,
                end_exclusive_ms=end, captured_ms=end+1, screen=study["screen"],
                plan_sha256="1"*64, protocol_sha256="2"*64, capture_sha256="3"*64, input_sha256="4"*64,
                version_sha256="5"*64, report_sha256="6"*64,
                parent_screen="BLOCKED", observed_forecasts=False, used_for_book=False, weights_changed=False,
                **trial.SAFETY)

good = [case(True, 101.)]*35 + [case(False, 99.)]
mixed = [[case(True, 101.), case(False, 99.)], [], [case(True, 99.), case(True, 101., 0., 500.)]]
print(json.dumps([result([[], [], []]), result(mixed), result([good]*3)], allow_nan=False))
`
const [empty,mixed,review]=JSON.parse(execFileSync('python',['-ISB','-c',script],
  {cwd:new URL('..',import.meta.url),encoding:'utf8',stdio:['ignore','pipe','inherit']}))
assert.equal(review.screen,'REVIEW_REQUIRED')
assert.equal(mixed.screen,'BLOCKED')
assert.equal(mixed.comparison.totals.base.delta_net_usdt,null)
const artifact=Object.fromEntries(Object.entries(empty).filter(([key])=>key.endsWith('_sha256')))
state.data.filter_registration={report:'LOCAL',artifact}
for (const result of [empty,mixed,review]) assert.equal(state.visibleFilterStudy(result),result)
for (const key of Object.keys(artifact)) {
  assert.equal(state.visibleFilterStudy({...empty,[key]:'0'.repeat(64)}),undefined,key)
}
const registered={...empty,state:'ENDED',registered_ms:empty.end_exclusive_ms}
state.data.filter_registration={report:'sample',windows:{sample:registered},artifact}
assert.equal(state.visibleFilterStudy(empty),empty)
for (const [key,value] of Object.entries({state:'WAITING',version_sha256:'9'.repeat(64),
        registered_ms:empty.captured_ms+1,protocol_sha256:empty.plan_sha256,test_start_ms:0})) {
  state.data.filter_registration.windows.sample={...registered,[key]:value}
  assert.equal(state.visibleFilterStudy(empty),undefined,key)
}
state.data.filter_registration.windows.sample=registered

let checked=0
function reject(result,change) {
  const copy=structuredClone(result)
  change(copy.comparison)
  assert.equal(state.visibleFilterStudy(copy),undefined,String(change))
  checked++
}
for (const change of [
  s=>s.timing.volume_lag_bars=0, s=>s.timing.lookback=1, s=>s.timing.warmup_bars=0,
  s=>s.policy.fee_bps=0, s=>s.policy.max_participation=1, s=>s.policy.stop=0,
  s=>s.allocation=.99, s=>s.initial_equity_per_case=1,
  s=>s.failures.pop(), s=>s.failures[0]=s.failures[1], s=>s.failures[0].reasons.pop(),
  s=>s.totals.base.delta_net_usdt=12345, s=>s.totals.base.filtered.wins=1,
  s=>s.totals.base.filtered.closed_curve_max_drawdown_usdt=0
]) reject(empty,change)
for (const change of [
  s=>s.folds[2].base.filtered.rejection_reasons={}, s=>s.totals.base.rules.rejection_reasons.EXIT_PARTIAL_REJECTED++,
  s=>s.folds[2].base.paired_windows++, s=>s.folds[0].base.delta_per_opportunity_usdt++,
  s=>s.totals.base.rules.worst_loss_usdt=null, s=>s.totals.base.rules.loss_sum_usdt=0,
  s=>s.totals.base.filtered.wins_erased_by_costs++,
  s=>{s.totals.base.rules.fees_usdt+=.1; s.totals.base.rules.slippage_usdt-=.1}
]) reject(mixed,change)
reject(mixed,s=>s.totals.base.rules.closed_curve_max_drawdown_usdt=0)
reject(mixed,s=>s.totals.base.rules.closed_curve_max_drawdown_usdt=-s.totals.base.rules.loss_sum_usdt+1)
reject(review,s=>s.folds[0].base.filtered.closed_curve_max_drawdown_usdt=1)
reject(review,s=>s.totals.double_cost.delta_net_usdt=0)
reject(review,s=>s.folds[0].double_cost.filtered.losses++)
console.log('V26 comparison • 3 calculator projections and',checked,'inconsistent attachments checked')
