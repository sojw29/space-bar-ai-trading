// Authenticated, read-only work indicators and the most recent published round.
// Entries carry references only. Keep just one record's text in the DOM.
const roles=['ATLAS','NOVA','CHART','WHALE','PULSE','QUANT','FLOW','HUNTER','STRATEGY',
  'SHIELD','DEVIL','EXECUTOR','AUDITOR','MEMORY','SECRETARY']
const phases={PUBLISHED:'의견 제출 완료',REVIEWED:'검토 완료',PAUSED:'회의 일시정지',FINISHED:'회의 종료'}
const kinds={RESEARCH:'최초 서면 의견',REVISE:'수정 서면 의견',REVIEW:'상호 검토',CONSULT:'사용자 질문 답변',
  PAUSE:'회의 일시정지',RESUME:'회의 재개',FINISH:'회의 종료'}
const states={OBSERVED:'관측 완료',PARTIAL:'부분 확인',INSUFFICIENT:'자료 부족',ERROR:'분석 오류'}
// A live worker state carries no diagnostic. Only a published opinion
// can identify a failure; never copy an unknown missing field onto the board.
export const analysisErrors=Object.freeze({TIMEOUT:'분석 시간 초과',WORKER_START:'분석 시작 실패',ANALYSIS_FAILED:'계산 실패'})
export function failureReason(opinion) {
  if (opinion?.status!=='ERROR') return ''
  const code=Array.isArray(opinion.missing) && opinion.missing.length===1?opinion.missing[0]:null
  return typeof code==='string' && Object.hasOwn(analysisErrors,code)?analysisErrors[code]:states.ERROR
}
const votes={LONG:'상승',SHORT:'하락',WAIT:'관망'}
const digest=v=>typeof v==='string' && /^[0-9a-f]{64}$/.test(v)
const positive=n=>Number.isSafeInteger(n) && n>0
const text=v=>typeof v==='string' && v.trim().length>0
const utc=n=>new Date(n).toISOString().slice(0,19).replace('T',' ')+' UTC'
const kst=n=>new Date(n+9*3600000).toISOString().slice(0,19).replace('T',' ')+' KST'
const check=condition=>{if (!condition) throw Error('INVALID_RESEARCH_FLOOR')}

// Transient worker receipts are independent of the currently selected recording.
// Project only role states. A returned calculation is not a verified opinion.
export const workLabels=Object.freeze({WAITING:'대기',RUNNING:'분석 중',RETURNED:'계산 종료',ERROR:'계산 오류'})
const reviewLabels=Object.freeze({...workLabels,RUNNING:'검산 중',EXCLUDED:'검산 제외'})
const verifyLabels=Object.freeze({...workLabels,RUNNING:'재계산 중',UNAVAILABLE:'비교 불가',UNASSIGNED:'대상 아님'})
const noAnswers=Object.freeze([])
// Only a canonical subset is needed for the assignment overlay. It has no
// relationship to the recording's turn order, round, votes or saved replies.
export function answerRoles(names) {
  if (!Array.isArray(names) || !names.length || names.length>roles.length) return noAnswers
  let previous=-1
  for (const name of names) {
    const index=roles.indexOf(name)
    if (index<=previous) return noAnswers
    previous=index
  }
  return Object.freeze([...names])
}
// The same analyst can answer several meetings at once. Keep one marker
// per person and retain only validated journal numbers, never question text.
export function answerPlan(names,groups,rounds) {
  const list=answerRoles(names)
  if (!list.length || !Array.isArray(rounds) || !rounds.length) return null
  const labels={}, lines=[]
  if (groups===undefined) {
    for (const name of list) labels[name]='회차 미확인'
    lines.push('회차 미확인 · 담당 '+list.join(', '))
  } else {
    if (!Array.isArray(groups) || !groups.length || groups.length>rounds.length) return null
    let previous=0
    for (const group of groups) {
      const seq=group?.round_seq, members=answerRoles(group?.roles)
      // Current-round CONSULT has a separate allowance from BRIEF.
      if (!positive(seq) || seq<=previous || !members.length || Object.keys(group).length!==2 ||
          !rounds.some((r,i)=>r.seq===seq && (!i || r.remaining>0))) return null
      previous=seq
      const title=(seq===rounds[0].seq?'현재':'이전')+' 분석 #'+seq
      lines.unshift(title+' · 담당 '+members.join(', '))
      for (const name of members) {
        if (!list.includes(name)) return null
        labels[name]=title+(labels[name]?', '+labels[name]:'')
      }
    }
    if (list.some(name=>!labels[name])) return null
  }
  return Object.freeze({names:list,labels:Object.freeze(labels),text:lines.join(' / ')})
}
export function workState(info) {
  if (!info || !['research','revise','review','verify'].includes(info.action) || !['BYBIT','CSV'].includes(info.source) ||
      !positive(info.close_ms) || info.close_ms>253402300799999 || !info.roles || Array.isArray(info.roles) ||
      Object.keys(info.roles).length!==roles.length) return null
  const reviewing=info.action==='review', verifying=info.action==='verify'
  // Only the server's Bybit scheduler can mark a running batch. Never infer
  // the origin from the saved meeting or the owner's current schedule.
  const scheduled=Object.hasOwn(info,'scheduled')
  if (scheduled && (info.scheduled!==true || info.source!=='BYBIT' || !(reviewing || info.action==='research'))) return null
  const labels=verifying?verifyLabels:reviewing?reviewLabels:workLabels
  const codes=roles.map(name=>Object.hasOwn(info.roles,name)?info.roles[name]:null)
  if (!codes.every(code=>typeof code==='string' && Object.hasOwn(labels,code))) return null
  if (verifying && (!positive(info.round_seq) || !codes.some(code=>Object.hasOwn(workLabels,code)))) return null
  const task=verifying?'독립 재계산 · 분석 #'+info.round_seq:reviewing?'의견 검산':info.action==='research'?'새 분석':'재분석'
  const title=task+(scheduled?' · 예약 실행':'')
  const counts=Object.entries(labels).map(([code,label])=>label+' '+codes.filter(c=>c===code).length).join(' · ')
  const workers=Object.freeze(Object.fromEntries(roles.map((name,i)=>[name,codes[i]])))
  const note=verifying?'지정한 담당자의 당시 입력으로 계산합니다. 비교 결과는 저장 후 공개되며 기존 투표는 유지됩니다.':
    reviewing?'기존 분석 오류는 검산 제외로 표시합니다. 검토 결과는 저장 후 공개됩니다.':
    '계산이 끝난 의견은 검증과 저장 후 공개됩니다.'
  const close=kst(info.close_ms)
  return {codes,title,counts,workers,reviewing,verifying,scheduled,labels,note,close,source:info.source,
    key:[info.action,title,info.source,info.close_ms,...codes].join('|'),
    text:'저장 전 · '+title+' · '+info.source+' · 기준 봉 '+close+'\n'+counts+'\n'+note}
}

// A scheduled review can be for a newer candle while the previously
// published chart stays on screen. Never infer a new publication number.
export function workTimes(work,scene) {
  if (!work) return null
  const saved=kst(scene.close_ms), active=work.close
  const start=saved.slice(0,10)===active.slice(0,10)?11:saved.slice(0,4)===active.slice(0,4)?5:0
  const short=(source,time)=>(work.source===scene.source?'':source+' ')+time.slice(start,16)
  const task=short(work.source,active), chart=short(scene.source,saved)
  return Object.freeze({
    task,chart,summary:'업무 '+task+' · 기록 #'+scene.seq+' '+chart+' KST',
    current:'업무 기준 · '+work.source+' · '+active+' 마감',
    recording:'열어 둔 기록 · 분석 #'+scene.seq+' · '+scene.source+' · '+saved+' 마감'
  })
}

const liveTitle=state=>'저장 전 · '+(state.reviewing?'의견 검산':'첫 분석')+(state.scheduled?' · 예약 실행':'')

export function citedAnswer({answer,reference}) {
  const suffix=' 의견 ID '+reference
  return digest(reference) && text(answer) && answer.endsWith(suffix)?
    answer.slice(0,-suffix.length).trimEnd():''
}

function timeline(scene,team,version) {
  const {seq,round,source,close_ms,frame_id,agents,entries}=scene
  check(positive(version) && positive(seq) && seq===team.seq && positive(round) && round<=4 && round===team.round &&
    ['BYBIT','CSV'].includes(source) && source===team.source && positive(close_ms) && close_ms===team.close_ms &&
    digest(frame_id) && Array.isArray(scene.closes) && scene.closes.length===45 &&
    scene.closes.every(n=>Number.isFinite(n) && n>0) && Array.isArray(agents) && agents.length===roles.length &&
    Array.isArray(team.opinions) && team.opinions.length===roles.length &&
    Array.isArray(team.questions) && team.questions.length<=12 && Array.isArray(entries) && entries.length>0)
  const review=team.review
  check(review===null || (review.frame_id===frame_id && review.paper_only===true &&
    review.orders_enabled===false && review.used_for_book===false && Array.isArray(review.exchanges)))
  const references=new Map()
  for (const [i,name] of roles.entries()) {
    const a=agents[i], o=team.opinions[i]
    check(a.agent===name && o.agent===name && a.agent_id==='organization:'+name && a.agent_id===o.agent_id &&
      o.frame_id===frame_id && o.source===source && o.close_ms===close_ms && o.symbol==='BTCUSDT' &&
      digest(a.reference) && a.reference===o.opinion_id && !references.has(a.reference) &&
      typeof a.verifiable==='boolean' && a.verifiable===o.verifiable &&
      typeof a.status==='string' && Object.hasOwn(states,a.status) && a.status===o.status &&
      typeof o.direction==='string' && Object.hasOwn(votes,o.direction) && text(o.summary))
    const qualified=a.verifiable && a.status==='OBSERVED'
    check(a.vote===(review && qualified?o.direction:null))
    if (review) check(review.votes[name]===(qualified?o.direction:'WAIT'))
    references.set(a.reference,name)
  }
  // Questions from a preceding round may still exist in the meeting summary.
  const questions=team.questions.filter(q=>references.has(q.reference))
  let paused=false, finished=false, reviewed=false, answered=0, last=0, stamp=close_ms
  const steps=[]
  for (const [i,entry] of entries.entries()) {
    const {kind,turns,created_ms}=entry
    check(!finished && positive(entry.seq) && entry.seq>last && entry.seq<=version &&
      positive(created_ms) && created_ms>=stamp && created_ms<=8640000000000000 && Array.isArray(turns))
    last=entry.seq
    stamp=created_ms
    if (i===0) {
      check(last===seq && kind===(round===1?'RESEARCH':'REVISE') && turns.length===roles.length)
      for (const [j,turn] of turns.entries()) {
        check(turn.speaker===roles[j] && turn.target===null && turn.reference===agents[j].reference)
        steps.push({entry,turn,record:team.opinions[j]})
      }
    } else if (kind==='REVIEW') {
      check(!paused && !reviewed && review && turns.length===review.exchanges.length && turns.length%2===0)
      reviewed=true
      for (const [j,turn] of turns.entries()) {
        const record=review.exchanges[j], question=turns[j-j%2]
        // Each challenge and response cite the respondent's published
        // opinion. Its evidence status need not match the questioner's.
        check(roles.includes(turn.speaker) && roles.includes(turn.target) && turn.speaker!==turn.target &&
          references.get(turn.reference)===question.target && text(record.text) &&
          (j%2===0 || (turn.speaker===question.target && turn.target===question.speaker)) &&
          record.speaker===turn.speaker && record.target===turn.target && record.reference===turn.reference)
        // Pair within this review, independent of preceding user questions.
        steps.push({entry,turn,record,pair:steps.length+(j%2?-1:1),action:j%2?'답변':'질문'})
      }
    } else if (kind==='CONSULT') {
      const record=questions[answered++], turn=turns[0]
      check(!paused && turns.length===1 && turn.target==='OWNER' && references.get(turn.reference)===turn.speaker &&
        record.agent===turn.speaker && record.reference===turn.reference && record.created_ms===created_ms &&
        text(record.question) && citedAnswer(record))
      steps.push({entry,turn,record})
    } else {
      check(!turns.length && (kind==='FINISH' || kind===(paused?'RESUME':'PAUSE')))
      paused=kind==='PAUSE'
      finished=kind==='FINISH'
    }
  }
  check(answered===questions.length && reviewed===!!review && paused===team.paused && finished===team.finished &&
    scene.phase===(finished?'FINISHED':paused?'PAUSED':reviewed?'REVIEWED':'PUBLISHED'))
  return steps
}

function activity(step) {
  return step.action?step.action+' → '+step.turn.target:kinds[step.entry.kind]
}

// Roles can overlap. The 15 written statements do not count as dialogue.
// An agenda points to an existing written opinion, never an extra speech.
const participationLabels={WRITTEN:'서면',AGENDA:'안건 보고',DIALOGUE:'문답',BOTH:'보고·문답'}
export function participation(agents,steps,agenda=[]) {
  const speakers=new Set(), reporters=new Set(), leads=new Map()
  const written=new Map(), questions=[], consultations=[]
  for (const [i,{agent,reference}] of agents.entries()) {
    const step=steps[i]
    if (digest(reference) && ['RESEARCH','REVISE'].includes(step?.entry.kind) &&
        step.turn.speaker===agent && step.turn.reference===reference) written.set(agent,i)
  }
  for (const [i,{entry,turn,action}] of steps.entries()) {
    const {speaker,target,reference}=turn
    if (!written.has(speaker)) continue
    if (entry.kind==='CONSULT' && target==='OWNER' && agents[written.get(speaker)].reference===reference) {
      speakers.add(speaker)
      consultations.push(i)
    }
    // A review pair cites the respondent's opinion, never the asker's.
    if (entry.kind!=='REVIEW' || action!=='질문' || speaker===target ||
        !written.has(target) || agents[written.get(target)].reference!==reference) continue
    const reply=steps[i+1]
    if (reply?.entry.kind!=='REVIEW' || reply.entry.seq!==entry.seq || reply.action!=='답변' ||
        reply.turn.speaker!==target || reply.turn.target!==speaker || reply.turn.reference!==reference) continue
    questions.push(i)
    speakers.add(speaker)
    speakers.add(target)
  }
  for (const {label,agent,status,reference} of agenda) {
    const index=written.get(agent)
    if (index===undefined || agents[index].reference!==reference || !['READY','PARTIAL','INSUFFICIENT'].includes(status)) continue
    const reported=agents[index].verifiable && status!=='INSUFFICIENT'
    if (reported) reporters.add(agent)
    // Several purposes can share one lead. Keep each purpose's availability,
    // but offer the same written opinion and question shortcuts just once.
    if (!leads.has(agent)) {
      const cites=i=>steps[i].turn.reference===reference
      const related=questions.find(cites) ?? consultations.find(cites) ?? -1
      const outgoing=questions.filter(i=>steps[i].turn.speaker===agent)
      leads.set(agent,{agent,index,related,outgoing,sections:[]})
    }
    const {sections}=leads.get(agent)
    if (!sections.some(s=>s.label===label)) sections.push({label,status:reported?status:'INSUFFICIENT'})
  }
  const seats=agents.map(({agent})=>reporters.has(agent)?
    (speakers.has(agent)?'BOTH':'AGENDA'):(speakers.has(agent)?'DIALOGUE':'WRITTEN'))
  return {seats,links:[...leads.values()],reports:reporters.size,dialogue:speakers.size}
}

function selectedRole(step,seat) {
  if (step.entry.kind==='REVIEW') return '검토 '+step.action
  if (step.entry.kind==='CONSULT') return '사용자 질문 답변'
  return seat==='AGENDA' || seat==='BOTH'?'안건 담당 서면':'서면 의견'
}

// A review or publication is a single commit. Only a consultation has a
// single respondent. Its sequence distinguishes even same-millisecond saves.
function savedLabel({seq,kind,turns}) {
  const label=kind==='CONSULT'?'사용자 질문에 '+turns[0].speaker+' 답변':
    kind==='REVIEW'?'상호 검토 · 발언 '+turns.length+'건':kinds[kind]
  return '최근 저장 #'+seq+' · '+label
}

function add(parent,tag,id,value) {
  const node=document.createElement(tag)
  if (id) node.id=id
  if (value!=null) node.textContent=value
  if (tag==='button') node.type='button'
  parent.append(node)
  return node
}

// Narrow screens can split a time at the colon, making a saved close
// indistinguishable from a later work slot. Keep the timestamp selectable.
export function workText(node,value) {
  node.replaceChildren(...value.split(/(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d KST)/).map((part,i)=>{
    if (!(i%2)) return part
    const stamp=document.createElement('bdi')
    stamp.className='work-stamp'
    stamp.textContent=part
    return stamp
  }))
}

export function speechText(parent,text) {
  const body=add(parent,'p')
  if (typeof text!=='string') return
  // Keep the exact, searchable text while grouping each quantity with its unit.
  const amount=/(?:\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} KST\.?|\d{1,18}(?:\.\d{1,18})?~\d{1,18}(?:\.\d{1,18})?(?: USDT)?|(?:체결량 |잔량 |매수 수수료 )?[+-]?\d{1,18}(?:\.\d{1,18})?(?:e[+-]?\d{1,3})? (?:BTC|USDT)\b[.,]?)/g
  // The same recorded CHART text is also used on the meeting floor.
  // Keep signed slopes, prices and their units together on narrow screens.
  const chart=/(?:\d{4}-\d\d-\d\d \d\d:\d\d KST|(?:RSI\(14\)|ATR\(14\)|ADX\(14\)|SMA\((?:20|50)\)|rsi14|atr14) \d{1,18}(?:\.\d{1,18})?(?:e[+-]?\d{1,3})?(?: USDT)?|[+-]?\d{1,18}(?:\.\d{1,18})?(?:e[+-]?\d{1,3})?(?:%| USDT(?:\/봉)?)|[+-]?\d{1,18}\.\d{1,18}(?:e[+-]?\d{1,3})?)/g
  const share=/(?:\d{4}-\d\d-\d\d \d\d:\d\d KST|\d{1,18}(?:\.\d{1,18})?(?: BTC|%))/g
  const volatility=/(?:\d{4}-\d\d-\d\d \d\d:\d\d(?: KST)?|[+-]?\d{1,18}(?:\.\d{1,18})?(?:e[+-]?\d{1,3})?%p?)/g
  const pattern=text.startsWith('HUNTER 규칙 기반 답변 ·') && (text.includes('변동성(RMS)') || text.includes('5봉 상대강도.'))?volatility:
    text.startsWith('WHALE 규칙 기반 답변 ·') && text.includes('거래량 비중은 약 ')?share:
    text.startsWith('CHART 규칙 기반 답변 ·') && text.includes(' KST 마감 · ')?chart:amount
  appendAmounts(body,text,pattern,'span')
  return body
}

// Both current and archived seven-seat reports keep the original wording.
// Keep a decimal ratio together even when Safari wraps after the period.
export function ruleText(body,text) {
  if (typeof text==='string')
    appendAmounts(body,text,/[-+]?\d{1,18}\.\d{1,18}(?:e[+-]?\d{1,3})?(?:%p?|배| USDT)?/g,'bdi')
}
function appendAmounts(body,text,pattern,tag) {
  let start=0
  for (const match of text.matchAll(pattern)) {
    body.append(text.slice(start,match.index))
    add(body,tag,null,match[0]).className='answer-amount'
    start=match.index+match[0].length
  }
  body.append(text.slice(start))
}

// The wide view shows unlabeled desk lights, while zoom excludes many
// markers. Neither camera should require selecting a different recording.
// Derive this summary from the validated work and assignment snapshots only.
// The recorded speaker has no bearing on who is doing either job.
export function assignmentSummary(work,plan) {
  const more=[]
  let calculation='', replies=''
  if (work) {
    const labels=[]
    for (const state of ['RUNNING','WAITING','ERROR','RETURNED','UNAVAILABLE','EXCLUDED']) {
      for (const name of roles) if (work.workers[name]===state) labels.push(name+' '+work.labels[state])
    }
    if (labels.length) {
      calculation=work.title+' · '+labels[0]
      if (labels.length>1) {
        calculation+=' · '+labels.length+'명 상태'
        more.push(work.title+' · '+labels.join(', '))
      }
    }
  }
  if (plan) {
    replies='답변 · '+plan.text
    if (plan.names.length>2 || plan.text.length>56) {
      more.push(replies)
      const first=plan.names[0], scopes=plan.labels[first].split(', ')
      replies='답변 담당 · '+first+' · '+scopes[0]+(scopes.length>1?' 외 '+(scopes.length-1)+'회차':'')
      if (plan.names.length>1) replies+=' · 총 '+plan.names.length+'명'
    }
  }
  return {calculation,replies,more:more.join('\n')}
}

// Keep this control mounted as the polls change. Never take camera control
// away from the reader, restart playback or pass the roster text to WebGL.
function assignmentPanel(parent,listen,restore) {
  const panel=add(parent,'section','research-scope')
  panel.setAttribute('aria-label','진행 중인 업무')
  const summary=add(panel,'div')
  const work=add(summary,'small','research-scope-work')
  const times=add(summary,'small','research-scope-closes')
  const replies=add(summary,'small','research-scope-answers')
  const more=add(summary,'details','research-scope-more')
  add(more,'summary',null,'담당자와 회차 모두 보기')
  const list=add(more,'small')
  const button=add(panel,'button','research-overview','전체에서 보기')
  button.setAttribute('aria-controls','research-view')
  button.setAttribute('aria-label','전체에서 보기 · 책상과 답변 담당자')
  panel.hidden=true
  listen(button,'click',()=>{if (!panel.hidden && !button.hidden) restore()})
  return (zoom=false,state=null,plan=null,closes=null)=>{
    const text=assignmentSummary(state,plan)
    const calculation=text.calculation?'저장 전 · '+text.calculation:''
    for (const [node,value] of [[work,calculation],[times,closes?.summary || ''],[replies,text.replies],[list,text.more]]) {
      if (node.textContent!==value) node.textContent=value
      node.hidden=!value
    }
    more.hidden=!text.more
    if (more.hidden) more.open=false
    button.hidden=!zoom
    panel.hidden=!text.calculation && !text.replies
  }
}

// The text controls remain usable without WebGL, including while an import
// is pending. No renderer module or context is requested until a direct click.
function graphics(host,listen,live,move,assignments) {
  const parent=add(host,'div','research-stage')
  const workOnly=!move
  const tools=add(parent,'div','research-graphics')
  const toggle=add(tools,'button','research-3d','3D 켜기')
  toggle.setAttribute('aria-controls','research-view')
  toggle.setAttribute('aria-expanded','false')
  const wide=add(tools,'button','research-wide','전체')
  const table=add(tools,'button','research-table','회의탁자')
  const status=add(parent,'small','research-graphics-status')
  status.setAttribute('role','status')
  const view=add(parent,'div','research-view')
  const scope=workOnly?null:assignmentPanel(parent,listen,()=>{
    focus(false)
    if (viewer) {
      wide.focus({preventScroll:true})
      tools.scrollIntoView({block:'nearest'})
    }
  })
  const caption=add(parent,'div','research-caption')
  wide.hidden=table.hidden=view.hidden=caption.hidden=true
  let viewer=null, loading=false, frame=null, zones=null, epoch=0, sizing=null
  // The dialog's scrollport already excludes the header, tabs and safe
  // areas. Use that measured height instead of guessing from the screen.
  function fitDesk() {
    const body=host.closest('#desk-body')
    if (!body) return
    const fit=()=>{
      if (view.hidden || !live() || !body.clientHeight) return
      parent.style.setProperty('--room-height',Math.max(1,body.clientHeight-16)+'px')
      parent.dataset.fit=''
    }
    sizing=new ResizeObserver(fit)
    sizing.observe(body)
    fit()
  }
  function release(instance) {
    try {instance?.dispose()} catch { /* A lost context can already be gone. */ }
  }
  function close(error=false) {
    epoch++
    loading=false
    zones=null
    const previous=viewer
    viewer=null
    sizing?.disconnect()
    sizing=null
    delete parent.dataset.fit
    parent.style.removeProperty('--room-height')
    release(previous)
    view.replaceChildren()
    scope?.()
    caption.replaceChildren()
    wide.hidden=table.hidden=view.hidden=caption.hidden=true
    toggle.setAttribute('aria-expanded','false')
    toggle.textContent=error?'3D 재시도':'3D 켜기'
    status.textContent=!error?'':workOnly?'3D를 열 수 없습니다. 아래에서 담당자별 상태를 확인하세요.':
      '3D를 열 수 없습니다. 아래에서 담당자를 선택하거나 기록을 재생할 수 있습니다.'
  }
  function showScope(zoom) {
    if (!scope) return
    scope(zoom,...assignments())
    // A finished meeting returns everyone to their desks outside the table
    // camera. Keep the user's zoom and announce how to find the seats.
    const hint=zoom && frame.phase==='FINISHED'?'회의가 끝났습니다. 개인 좌석은 ‘전체’에서 확인하세요.':''
    if (status.textContent!==hint) status.textContent=hint
  }
  function update(next) {
    frame=next
    if (!viewer || !live()) return
    showScope(table.getAttribute('aria-pressed')==='true')
    caption.replaceChildren()
    if (workOnly) add(caption,'b',null,liveTitle(frame))
    else {
      const {speaker,target,playing,index,total,phase,speakerState,citation,ballot,saved}=frame
      const who=target==='OWNER'?'사용자':target
      add(caption,'b',null,'선택 · '+speaker+(who?' → '+who:''))
      add(caption,'small',null,frame.recordRole+' · '+speakerState+' · '+zones.get(speaker))
      add(caption,'small',null,citation)
      if (ballot) add(caption,'small',null,ballot)
      add(caption,'small',null,phases[phase]+' · '+(playing?'기록 재생 중':'기록 선택')+' '+(index+1)+' / '+total)
      add(caption,'small',null,saved)
      if (frame.receipt) add(caption,'small','research-receipt',
        speaker+' · 저장된 개인 답변 #'+frame.receipt+' · 현재 분석 #'+frame.seq)
    }
    if (frame.work) {
      const work=add(caption,'small','research-work',frame.work)
      if (frame.times) {
        workText(add(work,'span','research-work-close'),frame.times.current)
        workText(add(work,'span','research-record-close'),frame.times.recording)
      }
      add(work,'span',null,workOnly?'책상 표시':
        '전체 보기에서 켜진 책상 표시등을 누르면 열어 둔 회차의 담당자 서면 의견을 볼 수 있습니다.')
      for (const [code,label] of Object.entries(frame.verifying?verifyLabels:frame.reviewing?reviewLabels:workLabels))
        add(work,'span',null,code==='UNASSIGNED' && frame.answering?.length?'재계산 대상 아님':label).dataset.work=code
    }
    if (frame.answering?.length) {
      const selected=frame.answering.includes(frame.speaker)
      add(caption,'small','research-answering',(selected?frame.speaker+' · 답변 담당 · '+frame.answerRound+' · ':'')+
        '분홍 점은 현재 답변을 맡은 '+frame.answering.length+'명을 나타냅니다.')
    }
    try {viewer.update(frame)} catch {close(true)}
  }
  function focus(zoom) {
    if (!viewer) return
    wide.setAttribute('aria-pressed',String(!zoom))
    table.setAttribute('aria-pressed',String(zoom))
    showScope(zoom)
    try {viewer.focus(zoom)} catch {close(true)}
  }
  listen(wide,'click',()=>focus(false))
  listen(table,'click',()=>focus(true))
  listen(toggle,'click',()=>loading || viewer?close():open())
  async function open() {
    if (!live() || loading || viewer) return
    const attempt=++epoch
    const current=()=>attempt===epoch && live()
    loading=true
    toggle.textContent='3D 취소'
    status.textContent=workOnly?'3D 업무 공간을 불러오는 중입니다.':'3D 회의실을 불러오는 중입니다.'
    try {
      const [{createResearchOffice},{stations}]=await Promise.all([
        import('./research-office.js'),import('./research-layout.js')
      ])
      if (!current()) return
      zones=new Map(stations.map(s=>[s.name,s.zone]))
      check(roles.every(name=>text(zones.get(name))))
      view.hidden=false
      fitDesk()
      const instance=createResearchOffice(view,{
        workOnly,
        onSelect(name){if (current() && move && roles.includes(name)) move(roles.indexOf(name))},
        onError(){if (current()) close(true)}
      })
      // A factory may report context loss before it returns its handle.
      if (!current()) return release(instance)
      viewer=instance
      loading=false
      check(viewer && ['focus','update','dispose'].every(k=>typeof viewer[k]==='function'))
      toggle.textContent='3D 끄기'
      toggle.setAttribute('aria-expanded','true')
      status.textContent=''
      wide.hidden=table.hidden=workOnly
      caption.hidden=false
      update(frame)
      focus(false)
    } catch {
      if (current()) close(true)
    }
  }
  return {update,open,get enabled(){return !!viewer},
    cancelLoad(){if (loading) close()},dispose(){close();frame=null}}
}

export function createResearchFloor(root,options={}) {
  let current=null
  // Optional graphics must never interrupt the accessible record controls.
  function notify(frame) {
    try {options.onFrame?.(frame)}
    catch { /* Keep text playback available when a renderer cannot start. */ }
  }
  function clear() {
    const old=current
    if (!old) return
    current=null
    old.dispose()
  }
  function protect(active,signal) {
    document.addEventListener('visibilitychange',()=>{if (document.hidden) clear()},{signal})
    window.addEventListener('pagehide',clear,{signal})
    if (window.MutationObserver) {
      const hidden=new MutationObserver(()=>{if (current===active && root.closest('[hidden]')) clear()})
      for (let node=root;node;node=node.parentElement) hidden.observe(node,{attributes:true,attributeFilter:['hidden']})
      signal.addEventListener('abort',()=>hidden.disconnect(),{once:true})
    }
  }
  // Before the first commit there is no recording or speaker. Only a
  // validated watch receipt may light the desks. Never start playback here.
  function showWork(info,canRender=false) {
    if (current?.scene) return false
    const next=workState(info)
    // A scheduled meeting can reach review before the first atomic save.
    if (!next || next.verifying || info.action==='revise' || document.hidden || root.closest('[hidden]')) {
      clear()
      return false
    }
    if (current && current.canRender===canRender) {
      current.setWork(next)
      return true
    }
    clear()
    const controller=new AbortController()
    const panel=add(root,'details','research-live')
    const title=add(panel,'summary','research-live-title',liveTitle(next))
    const body=add(panel,'div','research-live-body')
    let state=next, office=null, controls=null, refresh=null
    const active={canRender,dispose,setWork}
    current=active
    const live=()=>current===active && panel.open && panel.isConnected && !document.hidden && !panel.closest('[hidden]')
    function setWork(value) {
      if (state.key===value.key) return
      state=value
      title.textContent=liveTitle(state)
      if (live()) refresh?.()
    }
    function hide() {
      controls?.abort()
      office?.dispose()
      controls=office=refresh=null
      body.replaceChildren()
    }
    function dispose() {
      controller.abort()
      hide()
      panel.remove()
    }
    function mount() {
      if (!live()) return hide()
      if (controls) return
      controls=new AbortController()
      const listen=(node,type,handler)=>node.addEventListener(type,event=>{
        if (event.isTrusted && live()) handler()
      },{signal:controls.signal})
      const label=add(body,'small','floor-work')
      if (canRender) office=graphics(body,listen,live)
      else add(body,'small','floor-text-only','3D 없이도 담당자별 분석 상태를 확인할 수 있습니다.')
      const seats=add(body,'div','floor-agents')
      const cards=roles.map(name=>{
        const card=add(seats,'div')
        card.dataset.agent=name
        add(card,'b',null,name)
        return add(card,'small')
      })
      refresh=()=>{
        workText(label,state.text)
        cards.forEach((value,i)=>{
          value.parentElement.dataset.work=state.codes[i]
          value.textContent=state.labels[state.codes[i]]
        })
        office?.update({workers:state.workers,work:state.text,reviewing:state.reviewing,scheduled:state.scheduled})
      }
      refresh()
    }
    panel.addEventListener('toggle',mount,{signal:controller.signal})
    protect(active,controller.signal)
    return true
  }
  function show(scene,team,version,canRender=false) {
    if (current && !current.scene) clear()
    let steps
    try {steps=timeline(scene,team,version)}
    catch {clear();return false}
    if (document.hidden || root.closest('[hidden]')) {clear();return false}
    if (current && version<current.version) {clear();return false}
    if (current && current.canRender!==canRender) clear()
    if (current && current.scene===scene && current.team===team && current.version===version) return true
    if (current && current.scene.seq===scene.seq && current.scene.frame_id===scene.frame_id) {
      // Only an append to the same verified publication can retain the WebGL
      // context. A changed round starts collapsed, with no playback or camera.
      const prior=current.scene, previous=current.team
      if (prior.source!==scene.source || prior.close_ms!==scene.close_ms || prior.round!==scene.round ||
          prior.closes.some((n,i)=>n!==scene.closes[i]) ||
          !prior.entries.every((e,i)=>JSON.stringify(e)===JSON.stringify(scene.entries[i])) ||
          !previous.questions.every((q,i)=>JSON.stringify(q)===JSON.stringify(team.questions[i])) ||
          JSON.stringify(previous.opinions)!==JSON.stringify(team.opinions) ||
          previous.review && JSON.stringify(previous.review)!==JSON.stringify(team.review)) {
        clear()
        return false
      }
      current.replace(scene,team,version,steps)
      return true
    }
    // A new publication must postdate the entire previously observed journal.
    // Only display preferences may cross this boundary. Discard the old round's
    // controls, selection, graphics, timers and unsaved worker states.
    if (current && (scene.seq<=current.version ||
        scene.entries[0].created_ms<current.scene.entries.at(-1).created_ms)) {
      clear()
      return false
    }
    let continuation=current?.follow()
    clear()
    let index=0
    const panel=add(root,'details','research-floor')
    const summary=add(panel,'summary',null,'연구 회의실 · 15명 ')
    const phaseLabel=add(summary,'span','floor-phase',phases[scene.phase])
    const body=add(panel,'div','floor-body')
    const controller=new AbortController()
    const active={get scene(){return scene},get team(){return team},get version(){return version},canRender,replace,dispose,setWork,setReceipts,setAnswering,
      follow(){return live() && follow?.checked?{graphics:office?.enabled===true}:null}}
    current=active
    let timer=null, generation=0, visible=false, controls=null, office=null, refresh=null
    let work=null, times=null, syncWork=null, follow=null
    let receipts=Object.freeze({}), syncReceipts=null
    let plan=null, answering=noAnswers, syncAnswering=null
    // Navigating between turns leaves the seating and live observations intact.
    // A journal refresh or a changed overlay invalidates any held gesture.
    let seatRevision=0
    function setAnswering(next) {
      if (plan?.text===next?.text) return
      seatRevision++
      plan=next
      answering=next?.names || noAnswers
      if (live()) syncAnswering?.()
    }
    function setReceipts(next) {
      if (roles.every(name=>receipts[name]===next[name])) return
      seatRevision++
      receipts=next
      if (live()) syncReceipts?.()
    }
    function setWork(next) {
      if (work?.key===next?.key) return
      seatRevision++
      work=next
      times=workTimes(work,scene)
      if (live()) syncWork?.()
    }
    const live=()=>current===active && panel.open && panel.isConnected && !document.hidden && !panel.closest('[hidden]')
    function replace(next,records,revision,links) {
      if (revision!==version) setAnswering(null)
      // A journal append (e.g. a separate briefing) may leave the entire
      // verified scene untouched. Keep the selected turn, timer and camera.
      if (JSON.stringify(scene)===JSON.stringify(next) && JSON.stringify(team)===JSON.stringify(records)) {
        version=revision
        scene=next
        team=records
        steps=links
        return
      }
      if (version!==revision) office?.cancelLoad()
      scene=next
      team=records
      version=revision
      steps=links
      phaseLabel.textContent=phases[scene.phase]
      if (!live()) return hide()
      stop()
      if (refresh) refresh()
      else mount()
    }
    function stop() {
      generation++
      clearTimeout(timer)
      timer=null
    }
    function hide() {
      stop()
      follow=continuation=null
      office?.dispose()
      office=null
      controls?.abort()
      controls=null
      refresh=null
      syncWork=syncReceipts=syncAnswering=null
      // Collapsing the panel only releases its view. The desk still owns
      // the expiry timer and clears both hints even while it is collapsed.
      body.replaceChildren()
      if (visible) {
        visible=false
        notify(null)
      }
    }
    function dispose() {
      controller.abort()
      panel.remove()
      hide()
    }
    function mount() {
      if (current!==active) return
      if (!live()) return hide()
      if (visible) return
      visible=true
      controls=new AbortController()
      const listen=(node,type,handler)=>node.addEventListener(type,()=>{
        if (live()) handler()
      },{signal:controls.signal})
      const {seq,round,source,close_ms,frame_id}=scene
      let agents,closes,ballot,saved,seatRolesByIndex,displayed=-1
      add(body,'b','floor-round','기록 #'+seq+' · '+round+'차 · '+source+' BTC/USDT')
      add(body,'small',null,'기준 봉 마감 '+utc(close_ms))
      add(body,'p',null,'저장된 이번 회차 기록입니다. 서면 의견은 명단 순으로 표시하며 재생해도 실제 회의 상태는 바뀌지 않습니다.')
      const preference=add(body,'label','floor-follow-label')
      follow=add(preference,'input','floor-follow')
      follow.type='checkbox'
      follow.autocomplete='off'
      follow.checked=!!continuation
      follow.setAttribute('aria-describedby','floor-follow-help')
      const description=add(preference,'span',null,'새 회차 따라보기')
      add(description,'small','floor-follow-help','새로 저장된 회차의 첫 의견을 표시합니다. 회의실을 닫으면 해제됩니다.')
      const recent=add(body,'div','floor-recent')
      recent.setAttribute('role','status')
      recent.setAttribute('aria-atomic','true')
      const recentJump=turnLink(body,'floor-recent-jump')
      const votesLabel=add(body,'small','floor-votes')
      const roster=add(body,'small','floor-participation')
      const focus=add(body,'div','floor-focus')
      focus.setAttribute('role','group')
      focus.setAttribute('aria-label','안건별 서면 의견과 저장된 문답')
      const workLabel=add(body,'small','floor-work')
      workLabel.setAttribute('role','status')
      workLabel.setAttribute('aria-atomic','true')
      const answerLabel=add(body,'small','floor-answering')
      answerLabel.setAttribute('role','status')
      answerLabel.setAttribute('aria-atomic','true')
      if (canRender) office=graphics(body,listen,live,move,()=>[work,plan,times])
      else add(body,'small','floor-text-only','이 서버에서는 3D 없이 발언을 선택하고 기록을 재생할 수 있습니다.')
      const position=add(body,'label','floor-position')
      position.htmlFor='floor-index'
      const select=add(body,'select','floor-index')
      listen(select,'change',()=>move(select.selectedIndex))
      const bar=add(body,'div','floor-controls')
      const prev=add(bar,'button','floor-prev','이전')
      const play=add(bar,'button','floor-play')
      const next=add(bar,'button','floor-next','다음')
      const card=add(body,'article','floor-turn')
      card.tabIndex=-1
      card.setAttribute('aria-atomic','true')
      const links=add(body,'div','floor-links')
      const pair=turnLink(links,'floor-pair')
      const latest=turnLink(links,'floor-latest')
      const bySpeaker=new Map()
      const detail=turnLink(links,'floor-detail')
      const sourceDetail=turnLink(links,'floor-source')
      const receiptHint=add(body,'small','floor-receipt-hint','최근 업무·질문 12건 중 이번 회차의 마지막 개인 답변입니다. 담당자를 선택해 확인하세요.')
      const seats=add(body,'div','floor-agents')
      seats.setAttribute('role','group')
      seats.setAttribute('aria-label','담당자별 서면 의견 선택')
      const buttons=roles.map((name,i)=>{
        const button=add(seats,'button',null,name)
        button.dataset.agent=name
        button.setAttribute('aria-controls','floor-turn')
        listen(button,'click',()=>jump(i))
        return button
      })
      const seatLabels=buttons.map(button=>add(button,'small'))
      const seatVotes=buttons.map(button=>add(button,'small'))
      const seatRoles=buttons.map(button=>add(button,'em'))
      const seatWork=buttons.map(button=>add(button,'span'))
      const assignments=buttons.map(button=>add(button,'strong'))
      const labels=buttons.map(button=>add(button,'b'))
      let selectedFrame, receiptButton
      function showReceipt(name) {
        const seq=receipts[name]
        if (receiptButton?.dataset.receipt===String(seq)) return
        receiptButton?.remove()
        receiptButton=null
        if (!seq) return
        const button=add(links,'button','floor-receipt',name+' 개인 답변 #'+seq+' 열기')
        receiptButton=button
        button.dataset.receipt=String(seq)
        button.setAttribute('aria-controls','brief-items')
        const selected=()=>live() && button===receiptButton && button.isConnected &&
          selectedFrame.speaker===name && receipts[name]===seq
        button.onclick=event=>{
          if (event.isTrusted && selected()) options.onReceipt?.(name,seq,selected)
        }
      }
      function workerLabel(i) {
        const code=work.codes[i]
        return code==='UNASSIGNED' && answering.includes(roles[i])?'재계산 대상 아님':work.labels[code]
      }
      function publish(overlayOnly=false) {
        if (!selectedFrame) return
        const name=selectedFrame.speaker
        showReceipt(name)
        const label=work?'저장 전 · '+work.title+' · '+name+' '+workerLabel(roles.indexOf(name)):''
        const frame=Object.freeze({...selectedFrame,work:label,workers:work?.workers,reviewing:work?.reviewing,
          verifying:work?.verifying,workClose:work?.verifying?work.close:undefined})
        // Receipts belong to this saved round. A separate, transient job
        // (possibly on an older round) neither replaces nor owns the receipt.
        office?.update(Object.freeze({...frame,seatRevision,times,answering,answerRound:plan?.labels[name],
          receipt:receipts[name] || null}))
        if (!overlayOnly && live()) notify(frame)
      }
      syncReceipts=()=>{
        receiptHint.hidden=!Object.keys(receipts).length
        for (const [i,button] of buttons.entries()) {
          const seq=receipts[roles[i]]
          if (seq) button.dataset.receipt=String(seq)
          else delete button.dataset.receipt
          labels[i].hidden=!seq
          labels[i].textContent=seq?'답변 #'+seq:''
        }
        publish(true)
      }
      syncReceipts()
      // Never reselect a turn, change focus or restart playback on a status poll.
      function showWorkers() {
        for (const [i,button] of buttons.entries()) {
          if (work) button.dataset.work=work.codes[i]
          else delete button.dataset.work
          seatWork[i].hidden=!work
          seatWork[i].textContent=work?(work.verifying?'업무 · ':'저장 전 · ')+workerLabel(i):''
        }
      }
      syncAnswering=()=>{
        answerLabel.hidden=!answering.length
        answerLabel.textContent=plan?'답변 처리 중 · '+plan.text:''
        for (const [i,button] of buttons.entries()) {
          const assigned=answering.includes(roles[i])
          if (assigned) button.dataset.answering='true'
          else delete button.dataset.answering
          assignments[i].hidden=!assigned
          assignments[i].textContent=assigned?'답변 담당 · '+plan.labels[roles[i]]:''
        }
        if (work?.verifying) showWorkers()
        publish(true)
      }
      syncAnswering()
      syncWork=()=>{
        workLabel.hidden=!work
        workText(workLabel,work?work.text+(times?'\n'+times.recording:''):'')
        showWorkers()
        publish()
      }
      syncWork()
      listen(prev,'click',()=>move(index-1))
      listen(next,'click',()=>move(index+1))
      listen(play,'click',()=>{
        if (timer!==null) return move(index)
        if (index===steps.length-1) index=0
        advance()
      })
      function move(i) {
        if (!steps[i]) return
        stop()
        index=i
        paint()
      }
      function jump(i) {
        if (!steps[i]) return
        move(i)
        // The selected seat can be below the record on a phone. Keep the
        // text and the next keyboard action reachable even if a link hides.
        if (!live()) return
        card.focus({preventScroll:true})
        card.scrollIntoView({block:'nearest'})
      }
      function turnLink(parent,id) {
        // An append or playback tick can arrive during a press. Bind the
        // immutable turn, even if the same speaker now cites another opinion.
        let link=add(parent,'button',id), destination=null
        return (i,label,opinion)=>{
          if (destination===i) return
          destination=i
          const next=document.createElement('button')
          next.type='button'
          next.id=id
          next.hidden=i===undefined
          if (!opinion) next.setAttribute('aria-controls','floor-turn')
          if (!next.hidden) {
            next.textContent=label
            next.onclick=()=>{
              if (!live() || link!==next || !next.isConnected) return
              if (!opinion) return jump(i)
              move(i)
              if (live() && link===next) options.onSelect?.(opinion)
            }
          }
          link.replaceWith(next)
          link=next
        }
      }
      function advance() {
        const ticket=++generation
        if (index<steps.length-1) timer=setTimeout(()=>{
          if (ticket!==generation || current!==active) return
          if (!live()) return hide()
          timer=null
          index++
          advance()
        },5000)
        paint()
      }
      function paint() {
        const step=steps[index], {entry,turn}=step, playing=timer!==null
        const {speaker,target,reference}=turn
        const agent=agents.find(a=>a.agent===speaker)
        const cited=agents.find(a=>a.reference===reference)
        const speakerState=states[agent.status]
        const recordRole=selectedRole(step,seatRolesByIndex[roles.indexOf(speaker)])
        const failure=failureReason(team.opinions[roles.indexOf(cited.agent)])
        const citation='참조 '+cited.agent+' · '+(failure?failure+' · 투표 제외':states[cited.status])
        for (const button of buttons) {
          button.setAttribute('aria-pressed',String(button.dataset.agent===speaker))
          button.toggleAttribute('data-target',button.dataset.agent===target)
        }
        prev.disabled=index===0
        next.disabled=index===steps.length-1
        play.textContent=playing?'재생 멈춤':next.disabled?'다시 재생':'기록 재생'
        position.textContent=(playing?'5초 간격 재생 중':'기록 선택')+' · '+(index+1)+' / '+steps.length
        select.selectedIndex=index
        const counterpart=steps[step.pair], recentIndex=bySpeaker.get(speaker)
        pair(step.pair,counterpart && counterpart.action+' 보기 · '+counterpart.turn.speaker)
        latest(recentIndex===index?undefined:recentIndex,'최근 발언 · '+activity(steps[recentIndex]))
        detail(index,speaker+' 분석 상세',speaker)
        sourceDetail(speaker===cited.agent?undefined:index,cited.agent+' 근거 보기',cited.agent)
        card.setAttribute('aria-live',playing?'off':'polite')
        // Appends preserve the selected turn. Leave its text selection and
        // screen-reader position intact while announcing the separate save.
        if (displayed!==index) {
          displayed=index
          showCard(step,cited,speakerState,citation)
        }
        selectedFrame={phase:scene.phase,seq,round,source,close_ms,frame_id,agents,closes,selected:speaker,speaker,target,reference,
          speakerState,recordRole,citation,ballot,saved,kind:entry.kind,entry_seq:entry.seq,created_ms:entry.created_ms,index,total:steps.length,playing}
        publish()
      }
      function showCard({entry,turn,record,action},cited,speakerState,citation) {
        const {speaker,target,reference}=turn
        card.replaceChildren()
        add(card,'b',null,speaker+(target?' → '+(target==='OWNER'?'사용자':target):''))
        add(card,'small','floor-activity',kinds[entry.kind]+(action?' · '+action:'')+' · 기록 #'+entry.seq)
        add(card,'small',null,'저장 '+utc(entry.created_ms))
        if (entry.kind==='CONSULT') {
          add(card,'p',null,'질문 · '+record.question)
          speechText(card,citedAnswer(record))
        } else speechText(card,entry.kind==='REVIEW'?record.text:record.summary)
        if (speaker!==cited.agent) add(card,'small','floor-speaker','발언 '+speaker+' · '+speakerState)
        add(card,'small','floor-reference',citation+' · '+(cited.verifiable?'검증 가능':'검증 보류')+
          ' · '+reference.slice(0,12))
      }
      function showParticipation() {
        const {seats,links,reports,dialogue}=participation(agents,steps,options.agenda?.(team))
        seatRolesByIndex=seats
        roster.textContent='저장 기록 · 서면 '+agents.length+'명 · 안건 보고 '+reports+'명 · 문답 '+dialogue+'명 (중복 가능)'
        for (const [i,code] of seats.entries()) {
          buttons[i].dataset.participation=code
          seatRoles[i].textContent=participationLabels[code]
        }
        focus.replaceChildren()
        focus.hidden=!links.length
        function shortcut(group,label,i) {
          const button=add(group,'button',null,label)
          button.setAttribute('aria-controls','floor-turn')
          button.onclick=()=>{if (live() && focus.contains(button)) jump(i)}
          return button
        }
        for (const {sections,agent,index,related,outgoing} of links) {
          const group=add(focus,'div')
          for (const {label,status} of sections) {
            const limit=status==='INSUFFICIENT'?' · 자료 부족':status==='PARTIAL'?' · 일부 자료':''
            add(group,'small',null,label+' · '+agent+limit)
          }
          shortcut(group,agent+' 서면',index)
          if (related>=0) shortcut(group,steps[related].entry.kind==='CONSULT'?'사용자 답변 보기':'관련 문답 보기',related)
          for (const i of outgoing) {
            const target=steps[i].turn.target
            const button=shortcut(group,agent+'의 질문 → '+target,i)
            Object.assign(button.dataset,{asker:agent,target})
          }
        }
      }
      refresh=()=>{
        seatRevision++
        // Keep statement text, questions and personal data out of graphics.
        agents=Object.freeze(scene.agents.map(({agent,agent_id,status,reference,verifiable,vote})=>
          Object.freeze({agent,agent_id,status,reference,verifiable,vote})))
        closes=Object.freeze(scene.closes.slice())
        const last=scene.entries.at(-1)
        saved=savedLabel(last)
        recent.replaceChildren()
        add(recent,'b',null,saved)
        add(recent,'small',null,source+' · '+utc(last.created_ms))
        if (last.kind==='CONSULT') recentJump(steps.length-1,'#'+last.seq+' '+last.turns[0].speaker+' 답변 보기')
        else recentJump()
        const counts=Object.entries(votes).map(([code,label])=>label+' '+agents.filter(a=>a.vote===code).length)
        counts.push('집계 제외 '+agents.filter(a=>a.vote===null).length)
        ballot=team.review?counts.join(' · '):''
        votesLabel.textContent=ballot?'저장된 투표 · '+ballot:''
        showParticipation()
        for (const [i,a] of agents.entries()) {
          const state=a.verifiable || a.status!=='OBSERVED'?states[a.status]:'검증 보류'
          const failure=failureReason(team.opinions[i])
          seatLabels[i].textContent=failure || state
          seatVotes[i].hidden=!team.review && !failure
          seatVotes[i].textContent=failure?'투표 제외':team.review?(a.vote?'투표 · '+votes[a.vote]:'집계 제외'):''
        }
        select.replaceChildren()
        bySpeaker.clear()
        for (const [i,step] of steps.entries()) {
          bySpeaker.set(step.turn.speaker,i)
          add(select,'option',null,(i+1)+'. '+step.turn.speaker+' · '+activity(step)).value=String(i)
        }
        index=Math.min(index,steps.length-1)
        paint()
      }
      refresh()
      if (continuation?.graphics) office?.open()
      continuation=null
    }
    panel.addEventListener('toggle',mount,{signal:controller.signal})
    protect(active,controller.signal)
    if (continuation) {
      panel.open=true
      mount()
    }
    return true
  }
  return {show,showWork,clear,receipts(team,version,numbers){
    if (current?.scene && current.team===team && current.version===version) current.setReceipts(numbers)
  },answering(plan){
    if (current?.scene) current.setAnswering(plan)
  },activity(info){
    if (current?.scene) current.setWork(workState(info))
    else if (current) showWork(info,current.canRender)
  }}
}
