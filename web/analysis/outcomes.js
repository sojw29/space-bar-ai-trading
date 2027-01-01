import {validPaperCosts,validPaperFills,validScreening,validScreeningLinks,screeningText,shieldRecord,shieldLines,renderPaperPeriods,paperPeriodText,
  gradeFilters,gradeLines,amountLine,crossFilters,crossOutcome,crossLabel,crossLines} from './library.js'

// Private BTC submission history. Only the seven-person final ballot can own a
// personal order. Fifteen-person reviews may share a window but never a fill.
const stateLabels={NO_ORDER:'주문 없음',PENDING:'체결 대기',UNFILLED:'미체결 종료',
  HELD:'보유 중',EXITING:'청산 진행',CLOSED:'청산 완료'}
const ballotStates={COMPLETE:'분석 완료',ABSTAIN:'판단 유보',INSUFFICIENT:'데이터 부족',ERROR:'분석 오류'}
const filters={...gradeFilters,all:()=>true,no_order:r=>r.state==='NO_ORDER',shield:shieldRecord,unfilled:r=>r.state==='UNFILLED',
  active:r=>['PENDING','HELD','EXITING'].includes(r.state),closed:r=>r.state==='CLOSED',
  ...Object.fromEntries(Object.entries(crossFilters).map(([key,match])=>[key,r=>match(crossOutcome(r))]))}
const pageSize=10
const $=id=>document.getElementById('outcome-'+id)

// Verified history is newest first. Only Bybit six-bar periods can be
// scored, so the start identifies a window. Keep the earliest scored
// submission even when it abstained. A 15-role review is a separate group.
function firstSubmissions(items) {
  const first=new Map()
  for (const r of items) {
    if (r.kind==='SUBMIT' && r.status==='SCORED') first.set(r.start_ms,r.seq)
  }
  return first
}

// Desk validates the three source reports against the authenticated journal.
// Reconstruct every join before displaying a single row or offering a file.
export function linkOutcomes(doc,{exact,activeOrder,near,totalOf,realized}) {
  const signals=doc.audit.items.filter(r=>r.kind==='SUBMIT')
  if (!Array.isArray(doc.items) || doc.items.length!==signals.length) return null
  const ballots=new Map(signals.map(r=>[r.seq,{signal:r,orders:[],settlement:null}]))
  const subjects=new Set(doc.audit.items.map(r=>r.seq))
  const receipts=new Set(doc.audit.items.filter(r=>r.status==='SCORED').map(r=>r.audit_seq))
  const filledIds=new Set(doc.orders.map(r=>r.seq))
  const links=entry=>{
    const row=ballots.get(entry.submission), signal=row?.signal
    if (!signal || signal.source!=='BYBIT' || signal.decision!=='LONG' || signal.close_ms!==entry.signal_ms ||
        signal.status!==entry.grade || signal.published_ms>entry.created_ms) return null
    return row
  }
  for (let i=doc.orders.length-1;i>=0;i--) {
    const order=doc.orders[i], row=links(order)
    if (!row || subjects.has(order.seq) || receipts.has(order.seq) ||
        order.side!==(row.orders.length?'SELL':'BUY')) return null
    row.orders.push(order)
  }
  for (const trade of doc.settlements) {
    const row=links(trade)
    if (!row || row.settlement || !row.orders.length || subjects.has(trade.sync_seq) ||
        receipts.has(trade.sync_seq) || filledIds.has(trade.sync_seq)) return null
    row.settlement=trade
  }
  // The audit counts the first scored ballot per window. A second submission
  // may own a fill even though it cannot add another performance sample.
  const first=firstSubmissions(signals)
  for (const r of signals) {
    if (r.status!=='SCORED') continue
    if (r.rows.find(row=>row.agent==='COMMANDER')?.direction!==r.decision) return null
  }
  const rows=[]
  const keys=['seq','state','buy_seq','sell_seqs','settlement_seq','bought','sold','held','fees']
  for (const [i,signal] of signals.entries()) {
    const r=doc.items[i], {orders,settlement}=ballots.get(signal.seq)
    const [buy,...sales]=orders, last=orders.at(-1)
    const expected=Object.hasOwn(r,'screening')?[...keys,'screening']:keys
    if (!exact(r,expected) || !validScreening(r,signal) || r.seq!==signal.seq || !Object.hasOwn(stateLabels,r.state) ||
        r.buy_seq!==(buy?.seq??null) || !Array.isArray(r.sell_seqs) || r.sell_seqs.length!==sales.length ||
        sales.some((o,j)=>o.seq!==r.sell_seqs[j]) || r.settlement_seq!==(settlement?.sync_seq??null) ||
        orders.some(o=>o.settled_seq!==r.settlement_seq) ||
        ![r.bought,r.sold,r.held,r.fees].every(n=>Number.isFinite(n) && n>=0)) return null
    const bought=buy?totalOf(buy,'quantity'):0
    const sold=sales.reduce((sum,s)=>sum+totalOf(s,'quantity'),0)
    const fees=orders.reduce((sum,o)=>sum+totalOf(o,'fee'),0)
    if (!validPaperCosts(orders,settlement)) return null
    const held=settlement?0:bought-sold
    if (!near(r.bought,bought) || !near(r.sold,sold) || !near(r.held,held) || !near(r.fees,fees) ||
        (bought===0)!==(r.bought===0) || (sold===0)!==(r.sold===0) ||
        (held===0)!==(r.held===0) || (fees===0)!==(r.fees===0)) return null
    const state=!buy?'NO_ORDER':!bought?(activeOrder(buy)?'PENDING':'UNFILLED'):
      settlement?'CLOSED':sales.length && activeOrder(last)?'EXITING':'HELD'
    if (state!==r.state || (sales.length && !bought) || (!settlement && bought && !(held>0))) return null
    if (settlement) {
      const amount=o=>o.history.reduce((sum,h)=>sum+h.price*h.quantity,0)
      const proceeds=sales.reduce((sum,o)=>sum+amount(o),0)
      const net=proceeds-amount(buy)-fees
      if (!sales.length || last.status!=='FILLED' || last.exit_reason!==settlement.reason ||
          !near(bought,sold) || !near(fees,settlement.fees) ||
          settlement.opened_ms!==buy.history[0]?.at_ms || settlement.closed_ms!==last.history.at(-1)?.at_ms ||
          !Number.isFinite(net) || Math.abs(net-settlement.net)>Math.max(1e-8,Math.abs(net)*1e-12)) return null
    }
    const duplicate=signal.status==='SCORED' && first.get(signal.start_ms)!==signal.seq
    rows.push({...r,signal,orders,settlement,duplicate:duplicate?first.get(signal.start_ms):null})
  }
  return validScreeningLinks(rows,doc.audit.items) && validPaperFills(rows,realized)?rows:null
}

// Both the visible page and the full plain-text report use the same values.
// A missing fill never acquires a price, a hypothetical trade or a zero P&L.
export function createOutcomes({add,available,signedIn,decision,auditStatuses,paperStatuses,
  explainPaper,tradeCause,tradeCost,shortReport,reportTime,display,saveFile}) {
  const review=$('review'),download=$('export'),library=$('library')
  const filter=$('filter'),prev=$('prev'),next=$('next')
  const status=$('status'),summary=$('summary'),items=$('items')
  let records=null, page=0
  function notice(text='',retry=false) {
    records=null
    page=0
    status.textContent=text
    status.toggleAttribute('data-error',retry)
    $('refresh').hidden=!retry
    $('controls').hidden=$('hint').hidden=$('nav').hidden=download.hidden=library.hidden=true
    $('count').textContent=''
    filter.value='all'
    items.replaceChildren()
    summary.replaceChildren()
    $('periods').replaceChildren()
  }
  function controls(disabled) {
    review.disabled=download.disabled=library.disabled=filter.disabled=disabled
    prev.disabled=disabled || !page
    next.disabled=disabled || !records || (page+1)*pageSize>=records.filtered.length
  }
  const title=r=>'제출 #'+r.seq+' · COMMANDER '+decision[r.signal.decision]+' · '+stateLabels[r.state]
  function sections(r,at,format) {
    const e=r.signal, t=r.settlement
    const btc=n=>format(n)+' BTC', usdt=n=>format(n)+' USDT'
    const price=['BTC 30분 가격 변화',auditStatuses[e.status]]
    if (e.status==='SCORED') {
      const commander=e.rows.find(a=>a.agent==='COMMANDER')
      const grade=commander.hit===null?'방향 평가 제외':commander.hit?'방향 적중':'방향 오판'
      price[1]=(e.change_pct>0?'+':'')+format(e.change_pct)+'% · '+(r.duplicate?'중복 구간':'COMMANDER '+grade)
      if (r.duplicate) price.push('제출 #'+r.duplicate+'와 같은 평가 구간으로 적중률에서 제외')
      price.push(['평가 #'+e.audit_seq,at(e.recorded_ms)])
      if (e.quote_submission_seq) price.push(['평가 시세','후속 7인 제출 #'+e.quote_submission_seq],
        'Bybit 확정봉 7개 확인 · 발표 중 1개 제외 · 이후 6개 봉의 가격만 평가합니다.')
    }
    if (['SCORED','PENDING','READY'].includes(e.status))
      price.push(['시작',at(e.start_ms)],['종료',at(e.end_ms)])
    const parts=[]
    if (t) parts.push(['정산 #'+t.sync_seq+' · '+tradeCause(t),'순손익 '+usdt(t.net),
      ['비용 전 손익',usdt(t.gross)],['총비용',usdt(tradeCost(t))],['수수료',usdt(t.fees)],
      ['스프레드',usdt(t.spread)],['슬리피지',usdt(t.slippage)],'청산 사유 · '+explainPaper(t.reason),
      ['첫 매수 체결',at(t.opened_ms)],['전량 매도 체결',at(t.closed_ms)]])
    const cross=crossOutcome(r)
    if (cross) parts[0].push(crossLabel(cross))
    parts.push(price)
    if (!r.orders.length) {
      const reason=e.source==='CSV'?'과거 CSV 자료로는 모의 매수를 요청할 수 없습니다.':
        e.decision!=='LONG'?'7인 최종 의견이 상승일 때만 모의 매수를 검토합니다.':
        '이 제출에 연결된 매수 요청이 없습니다.'
      const none=['개인 모의 원장','주문 없음',reason]
      if (e.source==='BYBIT' && e.decision==='LONG')
        none.push(['제출 당시 사전 심사',screeningText(r)],'제출 당시의 기록입니다. 현재 진입 가능 여부와 주문하지 않은 이유는 확인할 수 없습니다.')
      parts.push(none)
    } else {
      const fills=['개인 모의 원장','보유 '+btc(r.held),['매수 체결',btc(r.bought)],['매도 체결',btc(r.sold)]]
      if (!t) fills.push(['기록된 수수료',usdt(r.fees)])
      for (const o of r.orders) {
        const last=o.history.at(-1)
        const state=paperStatuses[o.status]
        const name=(o.side==='BUY'?'매수 #':'매도 #')+o.seq
        fills.push([name+(o.limit===null?' · 시장가':' · 지정가'),state])
        if (o.remaining) fills.push([o.status==='CANCELLED'?'취소 잔량':o.status==='EXPIRED'?'만료 잔량':'미체결 수량',btc(o.remaining)])
        if (last && !last.quantity) fills.push('처리 사유 · '+explainPaper(last.reason))
      }
      parts.push(fills)
    }
    if (e.status==='SCORED') {
      const ballots=['7인 담당자별 방향 · 평가 #'+e.audit_seq,
        r.duplicate?'중복 구간 · 적중률 집계 제외':'같은 구간에서 평가된 첫 제출',
        'COMMANDER는 최종 판단입니다. 관망과 방향을 내지 않은 담당자는 적중률에서 제외합니다.']
      for (const row of e.rows) {
        // WAIT is also the legacy sentinel for a failed or unavailable
        // analysis. Only an actual completed opinion can mean 관망.
        const state=ballotStates[row.status]+(row.status==='COMPLETE'?' · '+decision[row.direction]:'')
        const grade=row.hit===null?'방향 평가 제외':row.hit?'적중':'오판'
        ballots.push([row.agent,state+' · '+grade,'참조 '+row.reference.slice(0,12)])
      }
      parts.push(ballots)
    }
    return parts
  }
  function render(index,selected=null) {
    const {filtered}=records
    $('periods').replaceChildren()
    if (filter.value!=='all' && filtered.some(r=>r.sold))
      add($('periods'),'small','선택한 조건에 맞는 모든 쪽의 매도 체결을 합산합니다.')
    renderPaperPeriods($('periods'),filtered)
    const pages=Math.ceil(filtered.length/pageSize)
    page=Math.max(0,Math.min(index,pages-1))
    $('count').textContent=pages?filtered.length+'건 · '+(page+1)+' / '+pages+'쪽':'이 상태에 해당하는 제출이 없습니다.'
    $('nav').hidden=pages<2
    items.replaceChildren()
    for (const [i,r] of filtered.slice(page*pageSize,(page+1)*pageSize).entries()) {
      const card=add(items,'details')
      Object.assign(card.dataset,{seq:r.seq,state:r.state})
      const cross=crossOutcome(r)
      if (cross) card.dataset.cross=cross
      card.open=selected===null?i===0:r.seq===selected
      const heading=add(card,'summary',title(r))
      add(heading,'small',r.signal.source+' · '+shortReport(r.signal.published_ms))
      for (const [j,[label,value,...lines]] of sections(r,shortReport,display).entries()) {
        const part=add(card,'section')
        add(part,'b',label)
        const net=j===0?r.settlement?.net:null
        add(part,'strong',value,net<0?'loss':net>0?'gain':'')
        for (const line of lines) {
          if (!Array.isArray(line)) add(part,'small',line)
          else {
            const pair=add(part,'small',null,'line')
            if (line.length===3) pair.dataset.agent=line[0]
            for (const value of line) add(pair,'span',value)
          }
        }
      }
    }
    if (selected!==null) {
      const heading=items.querySelector('details[open] summary')
      heading.focus({preventScroll:true})
      heading.scrollIntoView({block:'start'})
    }
  }
  function save(rows,at,version,counts) {
    const lines=['SPACE BAR · 7인 제출별 예측과 모의 체결','BTCUSDT · 내 계정 전체 · '+reportTime(at),counts,
      '주문과 정산은 최종 제출 번호로만 연결합니다. 30분 가격 변화는 매매 손익과 별개입니다.',
      '같은 구간에서 평가된 첫 제출만 담당자별 적중률에 반영합니다. 이후 중복 제출도 각각의 결과를 표시합니다.',
      '청산 손익은 전량 매도일에, 실현 손익은 각 매도 체결일에 반영합니다. 미체결분의 가상 손익은 계산하지 않습니다.',
      '개인 보관용 평문입니다. 계정이나 원장을 복원할 수 없습니다.']
    lines.push(...gradeLines(rows),...shieldLines(rows),...crossLines(rows),...paperPeriodText(rows))
    for (const r of rows) {
      lines.push('',title(r),r.signal.source+' · 제출 '+reportTime(r.signal.published_ms))
      for (const section of sections(r,reportTime,String))
        for (const line of section) lines.push(Array.isArray(line)?line.join(' '):line)
    }
    saveFile(lines.join('\r\n')+'\r\n','text/plain;charset=utf-8','space-bar-outcomes-v'+version+'.txt')
  }
  function show(rows,asof,version,exporting,requested,prior,file) {
    if (!rows.length) return notice('7인 최종 제출이 없습니다. 7인 회의에서 최종 의견을 제출하세요.')
    const selected=rows.findIndex(r=>r.seq===requested)
    if (requested!==null && selected<0)
      return notice('제출 #'+requested+' · 7인 최종 제출을 찾지 못했습니다. 전체 감사에서 번호를 확인하세요.')
    const count=name=>rows.filter(filters[name]).length
    const counts='전체 '+rows.length+'건 · 주문 없음 '+count('no_order')+'건 · 미체결 종료 '+count('unfilled')+
      '건 · 진행 중 '+count('active')+'건 · 청산 완료 '+count('closed')+'건'
    const saved=file?' · JSON 저장 요청 완료 · 회의 열람기의 모의 기록에서 여세요.':exporting?' · TXT 저장 요청 완료':''
    status.textContent=(selected>=0?title(rows[selected]):'7인 최종 제출 '+rows.length+'건')+saved
    add(summary,'b',counts)
    for (const line of gradeLines(rows)) amountLine(add(summary,'small'),line)
    for (const line of shieldLines(rows)) add(summary,'small',line)
    add(summary,'b','전체 제출 기준 · Bybit BTCUSDT 모의 청산')
    const comparison=add(summary,'div')
    comparison.dataset.crossSummary=''
    for (const line of crossLines(rows)) add(comparison,'small',line)
    add(summary,'small',shortReport(asof)+' 기준')
    add(summary,'small','같은 구간에서 평가된 첫 제출만 담당자별 적중률에 반영합니다. 미체결 수량의 가상 손익은 계산하지 않습니다.')
    $('controls').hidden=$('hint').hidden=download.hidden=library.hidden=false
    filter.value=exporting?prior.filter:'all'
    records={rows,filtered:rows.filter(filters[filter.value])}
    render(exporting?prior.page:Math.floor(selected/pageSize),requested)
    if (file) saveFile(file,'application/json','space-bar-paper-v'+version+'.json')
    else if (exporting) save(rows,asof,version,counts)
  }
  async function browse(event) {
    const control=event.currentTarget
    if (!records || !available() || control.disabled || (control!==filter && !event.isTrusted)) return
    const current=records, index=page, value=filter.value
    if (!Object.hasOwn(filters,value) || !await signedIn() || !available() || records!==current ||
        index!==page || value!==filter.value) return
    status.textContent='7인 최종 제출 '+current.rows.length+'건'
    if (control===filter) {
      records={rows:current.rows,filtered:current.rows.filter(filters[value])}
      render(0)
    } else {
      render(page+(control===prev?-1:1))
      filter.scrollIntoView({block:'nearest'})
    }
    controls(false)
  }
  filter.onchange=prev.onclick=next.onclick=browse
  return {review,download,library,notice,show,controls,firstSubmissions,selection:()=>({filter:filter.value,page})}
}
