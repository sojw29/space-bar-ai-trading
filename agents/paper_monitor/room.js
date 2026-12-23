'use strict';
const $ = id => document.getElementById(id);
const fmt = (v,d=2) => v.toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d});
const utc = (ms,seconds=false) => new Date(ms).toISOString().slice(5,seconds?19:16).replace('T',' ')+' UTC';
const elapsedTime = seconds => Math.floor(seconds/3600)+'시간 '+Math.floor(seconds%3600/60)+'분 '+seconds%60+'초';
const directions = {LONG:'상승',SHORT:'하락',WAIT:'관망'};
const reasons = {
  OBSERVATION_GAP:'관측 누락 후 보호 청산',
  CONFIRMED_LONG:'거래량이 상승 합의를 뒷받침했습니다.', NO_CONSENSUS:'세 표 이상이 같은 방향으로 모이지 않았거나 반대 표가 있습니다.',
  LONG_ONLY:'하락 합의가 나왔습니다. 이 전략은 매수 포지션만 보유합니다.',
  VOLUME_UNCONFIRMED:'거래량 확인 조건을 충족하지 못했습니다.', VOLATILITY_VETO:'변동성 한도를 초과했습니다.',
  DAILY_STOP:'하루 손실 한도에 도달했습니다.', DRAWDOWN_HALT:'최대 낙폭 한도에 도달했습니다.',
  STOP:'손절 기준에 도달했습니다.',TAKE:'목표 수익 기준에 도달했습니다.',
  TIME_LIMIT:'최대 보유 기간에 도달했습니다.',OPPOSING_CONSENSUS:'보유 방향과 반대되는 합의가 나왔습니다.',
  HOLD:'청산 조건에 도달하지 않았습니다.',COOLDOWN:'청산 직후에는 재진입하지 않습니다.'
};
const sources = {OK:'정상',PARTIAL:'일부 누락',STALE:'24시간 초과',INVALID:'형식 오류',EMPTY:'기사 없음',UNAVAILABLE:'연결 실패'};
const voteReasons = {
  'Price > SMA20 > SMA50':'종가 > 20봉 이평 > 50봉 이평',
  'Price < SMA20 < SMA50':'종가 < 20봉 이평 < 50봉 이평',
  'Moving averages not aligned':'이동평균 방향 불일치',
  'Volume expansion with candle direction':'거래량 증가와 봉 방향 일치',
  'No volume expansion confirmation':'거래량 증가 확인 불가',
  'Closed above previous 20-bar high':'직전 20봉 고점 돌파',
  'Closed below previous 20-bar low':'직전 20봉 저점 이탈',
  'Inside previous 20-bar range':'직전 20봉 범위 안',
  'Five-bar momentum threshold':'5봉 모멘텀 기준 초과',
  'Five-bar momentum below threshold':'5봉 모멘텀 기준 이내',
  'No independently validated statistical model; abstaining':'독립 검증된 통계 모델이 없어 기권',
  'Volatility exceeds paper risk gate':'변동성 한도 초과',
  'No risk veto; not a trade approval':'변동성 거부권 미행사'
};
let token;
function readToken(){
  const fragment = location.hash.slice(1);
  history.replaceState(null,'','/');
  token = fragment;
  try {
    if (!fragment) token = sessionStorage.getItem('monitor-token');
    else sessionStorage.removeItem('monitor-token');
  } catch { /* The private URL works without storage. */ }
}
readToken();

function node(tag,text,cls=''){
  const el = document.createElement(tag);
  el.textContent = text;
  el.className = cls;
  return el;
}

function metrics(id,entries){
  $(id).replaceChildren(...entries.map(([title,value])=>{
    const item = document.createElement('div');
    item.append(node('dt',title),node('dd',value));
    return item;
  }));
}

let bars = [], candleSources = [], selectedStamp = null, plotWidth = 0;
const originLabels = {DIRECT:'직접 관측',BACKFILLED:'누락 후 복구',WARMUP:'초기 계산용'};

function setCandles(m){
  bars = m.candles;
  candleSources = m.candle_sources;
  if (!bars.length || bars.length!==candleSources.length || candleSources.at(-1).kind!=='DIRECT' ||
      bars.at(-1).timestamp_ms!==m.latest.bar_open_ms) throw Error();
  const counts = {DIRECT:0,BACKFILLED:0,WARMUP:0};
  candleSources.forEach((source,i)=>{
    if (source.bar_open_ms!==bars[i].timestamp_ms || !Object.hasOwn(counts,source.kind) ||
        !Number.isFinite(Date.parse(source.received_utc))) throw Error();
    counts[source.kind]++;
  });
  $('candle-legend').replaceChildren(...Object.entries(counts).map(([kind,n])=>{
    const item=node('span',originLabels[kind]+' '+n+'봉');
    item.dataset.kind=kind;
    return item;
  }));
  const pinned = bars.findIndex(bar=>bar.timestamp_ms===selectedStamp);
  if (pinned<0) selectedStamp=null;
  $('candle-range').max=String(bars.length-1);
  $('candle-range').value=String(pinned<0?bars.length-1:pinned);
}

function chart(){
  const svg = $('chart');
  if (!bars.length || !svg.clientWidth) return;
  svg.replaceChildren();
  const w=svg.clientWidth, h=svg.clientHeight;
  const hi=Math.max(...bars.map(b=>b.high)), lo=Math.min(...bars.map(b=>b.low));
  const y=value=> hi===lo ? h/2 : 12+(hi-value)/(hi-lo)*(h-24);
  const axis=Math.max(56,fmt(hi).length*7+10);
  plotWidth=w-axis;
  $('chart-times').style.width=$('candle-range').style.width='calc(100% - '+axis+'px)';
  const slot=plotWidth/bars.length;
  const selected=Number($('candle-range').value);
  function shape(tag,attrs){
    const el=document.createElementNS('http://www.w3.org/2000/svg',tag);
    for (const [key,value] of Object.entries(attrs)) el.setAttribute(key,value);
    svg.append(el);
    return el;
  }
  for (let i=0;i<(hi===lo?1:5);i++){
    const value=hi-i*(hi-lo)/4, level=y(value);
    shape('line',{x1:0,y1:level,x2:plotWidth,y2:level,stroke:'#27364a'});
    shape('text',{x:w-1,y:level+4,fill:'#a4b4cc','font-size':11,'text-anchor':'end'}).textContent=fmt(value);
  }
  bars.forEach((b,i)=>{
    const x=(i+.5)*slot, kind=candleSources[i].kind;
    if (kind==='BACKFILLED'){
      shape('rect',{x:i*slot,y:0,width:slot,height:h,fill:'#ffd088',opacity:.16});
      shape('circle',{cx:x,cy:5,r:2,fill:'#ffd088','data-recovered':b.timestamp_ms});
    }
    if (i===selected){
      shape('line',{x1:x,y1:0,x2:x,y2:h,stroke:'#fff','stroke-dasharray':'3 3',opacity:.8});
    }
    const color=b.close>=b.open?'#64e4c7':'#ff928c';
    const opacity=kind==='WARMUP' && i!==selected ? .4 : 1;
    const width=Math.max(1.5,slot*.62);
    shape('line',{x1:x,y1:y(b.high),x2:x,y2:y(b.low),stroke:color,opacity});
    shape('rect',{x:x-width/2,y:Math.min(y(b.open),y(b.close)),width,
      height:Math.max(1,Math.abs(y(b.open)-y(b.close))),fill:color,opacity});
  });
  const b=bars[selected], source=candleSources[selected];
  const label=utc(b.timestamp_ms)+' 시작';
  const origin=originLabels[source.kind];
  $('candle-range').setAttribute('aria-valuetext',label+' · '+origin+' · 종가 '+fmt(b.close)+' USDT');
  $('candle-at').textContent=label;
  $('candle-reset').disabled=selectedStamp===null;
  $('candle-origin').textContent=origin+' · '+utc(Date.parse(source.received_utc),true)+' 수신';
  $('candle-origin').classList.toggle('warning',source.kind==='BACKFILLED');
  metrics('candle-values',[['시가',fmt(b.open)],['고가',fmt(b.high)],['저가',fmt(b.low)],['종가',fmt(b.close)]]);
}
function selectCandle(i,pin=false){
  if (!bars.length) return;
  selectedStamp=!pin && i===bars.length-1 ? null : bars[i].timestamp_ms;
  $('candle-range').value=String(i);
  chart();
}
$('candle-range').oninput=event=>selectCandle(Number(event.target.value));
$('candle-reset').onclick=()=>selectCandle(bars.length-1);
$('chart').onclick=event=>{
  const x=event.clientX-$('chart').getBoundingClientRect().left;
  if (x>=0 && x<plotWidth) selectCandle(Math.floor(x/plotWidth*bars.length));
};
new ResizeObserver(chart).observe($('chart'));

const panelReason = {RISK_VETO:'변동성 거부권 행사',INCOMPLETE_EVIDENCE:'입력 또는 학습 자료 부족',
    DISAGREEMENT:'모델 간 반대 의견',NO_CONFIRMATION:'같은 방향 두 표 또는 원안 합의 부족',CONFIRMED:'원안과 두 모델 이상 일치'};
const voteBasis = {DIRECTIONAL:'방향 기준 충족',NEUTRAL_CLASS:'중립 우세',WEAK_MARGIN:'확률 또는 격차 부족',
    MISSING_FEATURE:'지표 산출 불가',INSUFFICIENT_TRAINING:'학습 표본 부족'};

function showMinutes(meeting,latestMs){
  $('minutes').hidden = true;
  $('minutes-result').textContent = $('minutes-time').textContent = '';
  $('minutes-votes').replaceChildren();
  if(!meeting) return;
  if(meeting.orders_enabled!==false || meeting.used_for_book!==false || meeting.signal_ms>latestMs) throw Error();
  const current = meeting.signal_ms===latestMs;
  $('minutes-time').textContent = (current?'최신 관측 봉':'이전 관측 봉')+' · '+utc(meeting.signal_ms)+
    ' 시작 · '+utc(Date.parse(meeting.recorded_utc))+' 저장';
  $('minutes-time').classList.toggle('warning',!current);
  $('minutes-result').textContent = '규칙 원안 '+directions[meeting.proposal]+
    ' → 모델 결론 '+directions[meeting.decision]+' · '+panelReason[meeting.reason];
  for(const voter of meeting.participants){
    const item = document.createElement('li');
    const peers = [];
    if(voter.support.length) peers.push('같은 방향 '+voter.support.join(', '));
    if(voter.opposition.length) peers.push('반대 '+voter.opposition.join(', '));
    item.append(node('b',voter.agent),node('strong',directions[voter.decision]),
      node('span',[voteBasis[voter.reason],...peers].join(' · ')));
    $('minutes-votes').append(item);
  }
  $('minutes').hidden = false;
}

function windowSeconds(us){
  if (!Number.isSafeInteger(us) || us<0 || us>300000000) throw Error();
  return fmt(us/1000000,us%1000 ? 6 : 3)+'초';
}

function showTiming(id,data,count,signal){
  const panel = $(id), box = panel.querySelector('div');
  panel.hidden = true;
  box.replaceChildren();
  if (!data) return;
  const forecast = id==='forecast-timing';
  const {latest,tightest,samples,p95_elapsed_us:p95} = data;
  if (!samples || samples!==count || latest.signal_ms!==signal ||
      tightest.signal_ms>signal || tightest.elapsed_us<Math.max(latest.elapsed_us,p95)) throw Error();
  const stages = forecast ?
    [['마감 → 관측','close_to_observation_us'],['관측 → 발행','observation_to_issue_us']] :
    [['마감 → 발행','close_to_issue_us'],['발행 → 점검','issue_to_check_us']];
  const rows = tightest.signal_ms===signal ? [latest] : [latest,tightest];
  for (const row of rows){
    if (row[stages[0][1]]+row[stages[1][1]]!==row.elapsed_us ||
        row.elapsed_us+row.remaining_us!==300000000 || row.remaining_us<=0) throw Error();
  }
  const table = document.createElement('table');
  table.setAttribute('aria-label',panel.querySelector('summary').textContent);
  const head = table.createTHead().insertRow();
  head.append(node('th','구간'),node('th','최근'));
  if (rows.length>1) head.append(node('th','최소 여유'));
  const body = table.createTBody();
  for (const [label,key] of [...stages,['총 소요','elapsed_us'],['당시 여유','remaining_us']]){
    const line = body.insertRow();
    line.append(node('th',label),...rows.map(row=>node('td',windowSeconds(row[key]))));
  }
  box.append(node('p','검증 '+samples+'건 중 95% 이상이 봉 마감 후 '+windowSeconds(p95)+' 이내'),table);
  receiptBar(box,'여유가 가장 적었던 봉',tightest.signal_ms);
  panel.hidden = false;
}

function recordingLabel(parent,label){
  // A local timeout cannot tell whether the recorder committed in the meantime.
  parent.append(node('span',label,'record-open'),node('span','저장 여부 재확인 필요','record-recheck'));
}

function showForward(votes,latestMs){
  showGainBounds(null);
  showSignalSkill(null);
  showMinutes(null);
  showTiming('forecast-timing',null);
  $('forward').hidden = !votes;
  $('forward-counts').replaceChildren();
  const select = $('fit-select');
  const previous = select.value;
  select.onchange = null;
  select.replaceChildren();
  $('fit-scope').hidden = true;
  $('fit-counts').textContent = $('fit-targets').textContent = '';
  $('fit-limits').replaceChildren();
  $('forward-scores').replaceChildren();
  $('forward-outcome').textContent = $('forward-next').textContent = '';
  $('forward-reference').hidden = true;
  showProfiles(null);
  showContributions(null);
  showProposal(null);
  if (!votes) return;
  const valid = votes.status==='VERIFIED' && votes.orders_enabled===false && votes.used_for_book===false;
  $('forward-status').classList.toggle('warning',!valid || votes.expired);
  if (!valid){
    $('forward-status').textContent = '예측 기록을 검증할 수 없어 점수를 숨겼습니다.';
    return;
  }
  showMinutes(votes.last_meeting,latestMs);
  showGainBounds(votes);
  showSignalSkill(votes.signal_skill);
  showTiming('forecast-timing',votes.forecast_timing,votes.recorded,votes.latest_bar_open_ms);
  $('forward-status').textContent = '마지막 저장 '+utc(Date.parse(votes.latest_record_utc))+
    (votes.daily_fits?' · 일별 학습 '+votes.daily_fits+'회 · 현재 모델 결과 확정 '+votes.active_matured+'개':'')+
    (votes.expired?' · 모델 유효기간 만료':'');
  if (votes.awaiting_record){
    $('forward-status').append(' · ');
    recordingLabel($('forward-status'),'다음 기록 대기');
  }
  metrics('forward-counts',[
    ['저장한 예측',votes.recorded+'회'], ['결과 확정',votes.matured+'개'], ['결과 대기',votes.pending+'개'],
    ['시세 누락',votes.gap+'개'], ['예측 미기록',votes.missing+'개']
  ]);
  const result = votes.last_outcome;
  if (result){
    const target = result.target==='WAIT'?'중립':directions[result.target];
    $('forward-outcome').textContent = '최근 채점 '+utc(result.start_ms)+' → '+utc(result.end_ms)+
      ' · '+target+' ('+(result.move_pct>0?'+':'')+fmt(result.move_pct,3)+'%)';
  }
  const next = votes.next_outcome;
  if (next) $('forward-next').textContent = '다음 채점은 '+utc(next.available_after_ms)+' 이후 확정 봉 수집 시 가능합니다.';
  $('forward-reference').hidden = votes.reference!=='TRAINING_DELAYED_FREQUENCY';
  // Keep a selected fit pinned to the actual training history on refresh.
  // The meeting and next outcome above always describe the full journal.
  const fits = new Map(votes.fit_scores.map(fit=>[fit.training_sha256,fit]));
  if (!fits.has(votes.training_sha256) || fits.size!==votes.fit_scores.length) throw Error();
  select.add(new Option('전체 기간',''));
  for (const [id,fit] of [...fits].reverse()){
    const label = id!==votes.training_sha256?'이전':votes.expired?'만료':'현재';
    select.add(new Option(label+' · '+utc(fit.trained_through_ms),id));
  }
  select.value = fits.has(previous) ? previous : '';
  const renderScores = ()=>{
    const chosen = fits.get(select.value);
    showScores(chosen || votes);
    showProposal((chosen || votes).last_proposal,chosen,fits,votes.latest_bar_open_ms);
    showVoteLimits(chosen || fits.get(votes.training_sha256),
      chosen?'선택한 모델':votes.expired?'마지막 만료 모델':'현재 모델');
  };
  select.onchange = renderScores;
  renderScores();
  $('fit-scope').hidden = false;
}

function showVoteLimits(fit,label){
  const box = $('fit-limits');
  const joint = fit.joint_vote_limits;
  const excluded = (joint || fit.vote_limits).excluded_consensus;
  const blocked = excluded.map(side=>directions[side]).join('·');
  box.replaceChildren(node('small',label+' · '+utc(fit.trained_through_ms)+' 학습 종료'));
  if (blocked) box.append(node('strong',blocked+' 합의 불가','warning'));
  if (!joint){
    const percent = value=>value===null?'산출 불가':fmt(value/100)+'%';
    box.append(node('small','이전 버전의 확률 상한입니다. 2순위와의 격차는 확인하지 않았습니다.'));
    for (const [name,limits] of Object.entries(fit.vote_limits.upper_bp)){
      box.append(node('small',name+' · 상승 상한 '+percent(limits.LONG)+' · 하락 상한 '+percent(limits.SHORT)));
    }
    return;
  }
  if (joint.used_for_book!==false || joint.used_for_screen!==false) throw Error();
  box.append(node('small','한 방향에 두 표가 필요합니다. 각 표는 확률 50%와 다른 후보 중 최고 확률 대비 격차 10%p를 모두 충족해야 합니다.'));
  const table = document.createElement('table');
  table.setAttribute('aria-label','방향별 모델 투표 상한');
  table.createTHead().insertRow().append(node('th','모델'),node('th','상승'),node('th','하락'));
  const body = table.createTBody();
  const counts = {LONG:0,SHORT:0};
  for (const name of ['ATLAS','ORBIT','ECHO']){
    const row = body.insertRow();
    row.append(node('th',name));
    for (const side of Object.keys(counts)){
      const bound = joint.bounds[name][side];
      const cell = row.insertCell();
      if (bound===null){
        cell.textContent = '산출 불가';
        continue;
      }
      const {probability_bp:p,lead_bp:lead} = bound;
      if (![p,lead].every(n=>Number.isSafeInteger(n) && n>=0 && n<=10000) || lead>p) throw Error();
      if (p<5000 || lead<1000) counts[side]++;
      cell.append(node('span','확률 '+fmt(p/100)+'%',p<5000?'warning':''),
        node('span','격차 '+fmt(lead/100)+'%p',lead<1000?'warning':''));
    }
  }
  if (Object.keys(counts).filter(side=>counts[side]>=2).join()!==excluded.join()) throw Error();
  box.append(table,node('small','표의 값은 입력 범위와 모델 가중치로 구한 상한입니다. 기준에 못 미치는 상한은 노란색입니다. 상한이 높아도 투표 가능성을 보장하지 않습니다.'));
}

function showProfiles(agents){
  const box = $('profile-traders');
  box.replaceChildren();
  $('forecast-profile').hidden = true;
  if (!agents) return;
  const percent = value=>{
    if (!Number.isFinite(value) || value<0 || value>1) throw Error();
    return fmt(value*100,1)+'%';
  };
  for (const [name,stats] of Object.entries(agents)){
    const profile = stats.forecast_profile;
    if (!profile) continue;
    const {fits,within_fit_samples:n,frequency_minus_fit_mean:level,fit_mean_minus_model:change} = profile;
    if (fits<1 || fits>stats.scored || n<0 || n>stats.scored || n===1 ||
        !Number.isFinite(stats.frequency_minus_model) ||
        Math.abs(level+change-stats.frequency_minus_model)>1e-10) throw Error();
    const card = node('div','');
    const table = node('table','');
    table.setAttribute('aria-label',name+' 평균 확률과 실제 결과 비율');
    const header = table.createTHead().insertRow();
    for (const label of ['결과','학습 빈도','평균 예측','실제']) header.append(node('th',label));
    const body = table.createTBody();
    for (const [key,label] of Object.entries(targetLabels)){
      const row = body.insertRow();
      row.append(node('th',label));
      for (const values of [profile.mean_reference,profile.mean_probabilities,profile.observed_frequencies]){
        row.append(node('td',percent(values[key])));
      }
    }
    card.append(node('strong',name+' · 채점 '+stats.scored+'개'),table,
      node('small','평균 효과 '+signedAmount(level,6)),
      node('small',n?'시점별 효과 '+signedAmount(change,6):'시점별 비교 대기'));
    card.append(node('b','학습 빈도 대비 '+signedAmount(stats.frequency_minus_model,6),'profile-total'));
    if (n<stats.scored) card.append(node('small','같은 모델로 2개 이상 채점한 구간 '+n+'개 · 단일 표본은 시점별 효과 0으로 집계'));
    box.append(card);
  }
  $('forecast-profile').hidden = !box.childElementCount;
}

function showSignalSkill(data){
  const box = $('signal-report');
  box.replaceChildren();
  $('signal-skill').hidden = true;
  if (data==null) return;
  if (data.span_bars!==9 || data.used_for_book!==false || data.used_for_screen!==false) throw Error();
  const reasons = {indirect:'간접 관측',overlap:'구간 중복',unrecorded:'저장 기록 없음',
    pending:'결과 대기',gap:'시세 누락',incomplete:'확률 누락',no_reference:'기준 없음'};
  const validLoss = v=>Number.isFinite(v) && v>=0 && v<=1;
  for (const side of ['LONG','SHORT']){
    const {proposals,scored,hits,excluded,scores} = data.sides[side];
    const omitted = Object.keys(reasons).map(k=>excluded[k]);
    if (![proposals,scored,hits,...omitted].every(n=>Number.isSafeInteger(n) && n>=0) ||
        proposals!==omitted.reduce((sum,n)=>sum+n,scored) || hits>scored ||
        (scored===0)!==(scores===null)) throw Error();
    const card = node('div','');
    card.append(node('b',directions[side]+' 원안 '+proposals+'건 · 채점 '+scored+'건'+
      (scored?' · 적중 '+hits+'건':'')));
    const summary = Object.keys(reasons).filter(k=>excluded[k]).map(k=>reasons[k]+' '+excluded[k]+'건');
    if (summary.length) card.append(node('small',summary.join(' · ')));
    if (scored){
      const {frequency_brier:freq,prior_brier:prior,forecasts} = scores;
      if (![freq,prior].every(validLoss)) throw Error();
      const table = node('table','');
      table.setAttribute('aria-label',directions[side]+' 원안의 브라이어 점수 개선폭');
      const header = table.createTHead().insertRow();
      for (const text of ['개선폭','학습 빈도 대비','이전 적중률 대비']) header.append(node('th',text));
      const body = table.createTBody();
      for (const name of ['ATLAS','ORBIT','ECHO','mean']){
        const {brier,frequency_minus_model:a,prior_minus_model:b} = forecasts[name];
        if (!validLoss(brier) || ![a,b].every(Number.isFinite) ||
            Math.abs(freq-brier-a)>1e-12 || Math.abs(prior-brier-b)>1e-12) throw Error();
        const row = body.insertRow();
        row.append(node('th',name==='mean'?'평균 확률':name),node('td',signedAmount(a,6)),node('td',signedAmount(b,6)));
      }
      card.append(table);
    }
    box.append(card);
  }
  $('signal-skill').hidden = false;
}

function showGainBounds(votes){
  const box = $('gain-bounds'), data = votes?.gain_uncertainty;
  box.replaceChildren();
  $('gain-uncertainty').hidden = true;
  if (!data) return;
  const {status,bounds,elapsed_windows:n} = data;
  if (data.used_for_book!==false || data.used_for_screen!==false ||
      data.method!=='HOEFFDING_NORMAL_MIXTURE_1' || data.family_coverage!==0.95 ||
      data.comparisons!==12 || data.streams!==2 || !Number.isSafeInteger(n) || n<0) throw Error();
  if (status==='AVAILABLE'){
    if (!n || n!==votes.matured) throw Error();
    box.append(node('p','전체 기록 · 확정 구간 '+n+'개 · 학습 기간 선택과 무관'));
    for (const name of ['ATLAS','ORBIT','ECHO']){
      const {lower,observed,upper} = bounds[name];
      const gain = votes.agents[name].frequency_minus_model;
      if (![lower,observed,upper,gain].every(Number.isFinite) || lower>observed ||
          upper<observed || Math.abs(gain-observed)>1e-10) throw Error();
      const card = node('div','');
      const low = Math.floor(lower*1e6)/1e6, high = Math.ceil(upper*1e6)/1e6;
      card.append(node('b',name+' · 관측 개선폭 '+signedAmount(observed,6)),
        node('small','기대 개선폭 구간 '+signedAmount(low,6)+' ~ '+signedAmount(high,6)));
      if (low<=0 && high>=0) card.append(node('small','0 포함 · 우열 판단 보류','warning'));
      box.append(card);
    }
  } else {
    const reasons = {AWAITING_OUTCOME:'첫 결과 대기 중',NO_REFERENCE:'학습 빈도 기준 없음',
      MISSING_WINDOWS:'확정 구간에 예측 또는 시세 누락',INCOMPLETE_PROBABILITIES:'모델 확률 누락',
      UNORDERED_OUTCOMES:'예측과 결과의 시간 순서 확인 필요'};
    if (!Object.hasOwn(reasons,status) || bounds!==null) throw Error();
    box.append(node('p','구간 산출 보류 · '+reasons[status]));
  }
  $('gain-uncertainty').hidden = false;
}

const proposalTerms = {
  ATLAS:{return_5:'5봉 수익률',close_vs_sma20:'종가와 20봉 이평 차이',sma20_vs_sma50:'20봉과 50봉 이평 차이'},
  ORBIT:{volume_ratio_minus_one:'평균 대비 거래량 변화',body:'시가 대비 종가 변화',body_times_volume_ratio:'가격 변화 × 거래량 비율'},
  ECHO:{range_position:'직전 20봉 범위 내외 위치',above_high:'고점 돌파',below_low:'저점 이탈'}
};

function showProposal(record,chosen,fits,latest){
  const box = $('proposal-report');
  box.replaceChildren();
  $('proposal').hidden = true;
  if (!record) return;
  const {signal_ms:stamp,proposal,training_sha256:id,traders} = record;
  const fit = fits.get(id);
  if (!fit || (chosen && chosen!==fit) || !Number.isSafeInteger(stamp) ||
      stamp<=fit.trained_through_ms || stamp>latest || !['LONG','SHORT'].includes(proposal) ||
      record.orders_enabled!==false || record.used_for_book!==false || record.used_for_screen!==false ||
      traders.map(t=>t.agent).join()!=='ATLAS,ORBIT,ECHO') throw Error();
  receiptBar(box,'과거 원안 · 시작 봉',stamp);
  box.append(node('p',utc(fit.trained_through_ms)+' 학습 종료 · '+utc(Date.parse(record.recorded_utc),true)+' 저장'),
    node('strong','원안 '+directions[proposal]+' → 모델 결론 '+directions[record.decision]+' · '+panelReason[record.reason]));
  const cards = node('div','');
  cards.id = 'proposal-traders';
  const deficit = n => n===0?'충족':(n<.005?'0.005%p 미만':fmt(n)+'%p')+' 부족';
  for (const {agent,decision,reason,contrast:c} of traders){
    const card = node('div','');
    cards.append(card);
    card.append(node('b',agent+' · '+directions[decision]+' · '+voteBasis[reason]));
    if (!c) continue;
    const rival = c.rival==='WAIT'?'중립':directions[c.rival];
    card.append(node('p','원안 '+fmt(100*c.probability)+'% · 대안 '+rival+' '+fmt(100*c.rival_probability)+'%'),
      node('p','확률 '+deficit(c.probability_shortfall_pp)+' · 격차 '+deficit(c.margin_shortfall_pp)));
    if (!c.terms){
      card.append(node('small','로그 확률비 계산 불가'));
      continue;
    }
    const list = node('dl','');
    const labels = {intercept:'기본값',...proposalTerms[agent],total:'로그 확률비 합계'};
    for (const [key,label] of Object.entries(labels)){
      const row = node('div','');
      row.append(node('dt',label),node('dd',signedAmount(key==='total'?c.log_ratio:c.terms[key])));
      list.append(row);
    }
    card.append(list);
  }
  box.append(cards);
  $('proposal').hidden = false;
}

function showContributions(scope){
  const box = $('contribution-report'), data = scope?.contributions;
  box.replaceChildren();
  $('contributions').hidden = true;
  if (!data) return;
  const {decisions,ballots,scored,incomplete,mean_probability_brier:loss,
    frequency_brier:frequency,without_minus_all:gains} = data;
  if (data.used_for_book!==false || data.used_for_screen!==false ||
      scored+incomplete!==scope.matured || Object.keys(ballots).length!==3) throw Error();
  const counts = (rows,labels)=>{
    const parts = [];
    let total = 0;
    for (const [key,label] of Object.entries(labels)){
      const n = rows[key]??0;
      if (!Number.isSafeInteger(n) || n<0) throw Error();
      if (n) parts.push(label+' '+n+'회');
      total += n;
    }
    if (total!==scope.recorded) throw Error();
    return parts.join(' · ');
  };
  const outcomes = {LONG:'상승 확인',SHORT:'하락 확인',RISK_VETO:panelReason.RISK_VETO,
    INCOMPLETE_EVIDENCE:panelReason.INCOMPLETE_EVIDENCE,DISAGREEMENT:panelReason.DISAGREEMENT,
    NO_PROPOSAL:'규칙 원안 관망',TOO_FEW_SUPPORTERS:'원안 지지 2표 미만'};
  box.append(node('strong','저장 회의 '+scope.recorded+'회'),
    node('p',counts(decisions,outcomes) || '저장된 회의 없음'));
  const skipped = incomplete ? ' · 확률 누락으로 제외 '+incomplete+'개' : '';
  box.append(node('strong','공통 채점 '+scored+'개'+skipped));
  if (scored){
    if (!Number.isFinite(loss)) throw Error();
    const baseline = frequency===null ? '' : ' · 학습 빈도 기준 '+fmt(frequency,6);
    box.append(node('p','세 모델 평균 확률의 브라이어 점수 '+fmt(loss,6)+baseline));
  }
  for (const [name,row] of Object.entries(ballots)){
    const card = node('div','');
    const tally = counts(row,{LONG:'상승',SHORT:'하락',...voteBasis});
    const gain = scored ? signedAmount(gains[name],6) : '비교 대기';
    card.append(node('b',name+' · 기여도 '+gain),node('small',tally));
    box.append(card);
  }
  $('contributions').hidden = false;
}

function showScores(scope){
  showProfiles(scope.agents);
  showContributions(scope);
  const classes = scope.class_counts;
  $('fit-counts').hidden = Boolean(scope.fit_scores);
  $('fit-counts').textContent = '저장 '+scope.recorded+'회 · 결과 확정 '+scope.matured+'개 · 결과 대기 '+
    scope.pending+'개 · 시세 누락 '+scope.gap+'개 · 예측 미기록 '+scope.missing+'개';
  if (scope.awaiting_record){
    $('fit-counts').append(' · ');
    recordingLabel($('fit-counts'),'저장 대기 '+scope.awaiting_record+'개');
  }
  $('fit-targets').textContent = '실제 결과 · 상승 '+classes.LONG+'개 · 하락 '+classes.SHORT+'개 · 중립 '+classes.WAIT+'개';
  $('forward-scores').replaceChildren();
  for(const [name,stats] of Object.entries(scope.agents)){
    const item = document.createElement('li');
    const empty = scope.matured ? '채점 불가' : '채점 대기';
    item.append(node('b',name),
      node('span',stats.brier===null?empty:'브라이어 '+fmt(stats.brier,4)+' · '+stats.scored+'개'),
      node('small',stats.directional?'방향 적중 '+stats.correct_direction+' / '+stats.directional:'방향 의견 없음'));
    if (Number.isFinite(stats.frequency_brier)){
      const delta = stats.frequency_minus_model;
      item.append(node('small','학습 빈도 기준 '+fmt(stats.frequency_brier,4)+' · 개선폭 '+signedAmount(delta,6)));
      const ranges = node('div','','score-ranges');
      for (const range of stats.omission_ranges){
        const {omitted,retained,min_improvement:low,max_improvement:high} = range;
        if (stats.scored!==scope.matured || ![1,2].includes(omitted) ||
            retained!==stats.scored-omitted || retained<1 || low>high) throw Error();
        const flips = low<=-.0000005 && high>=.0000005;
        const band = node('small',omitted+'건 제외 시 개선폭 '+signedAmount(low,6)+' ~ '+signedAmount(high,6),
          flips?'score-range warning':'score-range');
        if (flips) band.append(node('strong','우열 변동 가능'));
        ranges.append(band);
      }
      if (ranges.childElementCount) item.append(ranges);
    }
    if (stats.scored<scope.matured) item.append(node('small','확률 미산출 '+(scope.matured-stats.scored)+'개','warning'));
    if (scope.last_outcome) item.append(node('small','최근 채점 당시 의견 · '+directions[scope.last_outcome.decisions[name]]));
    $('forward-scores').append(item);
  }
}

function showControlOutcomes(label,stats){
  const item = document.createElement('li');
  const v = stats.vetoed;
  item.append(node('b',label+' · 진입 보류 '+v.closed+'건'),
    node('small','진입 동의 '+stats.confirmed.closed+'건 · 시세 누락으로 분류 제외 '+stats.gap.closed+'건'));
  if (v.closed){
    item.append(node('div','수익 '+v.wins+'건 · '+fmt(v.winning_pnl,3)+' USDT','up'),
      node('div','손실 '+v.losses+'건 · '+fmt(v.losing_pnl,3)+' USDT','down'),
      node('div','손익 없음 '+v.flat+'건 · 합계 '+fmt(v.realized_pnl,3)+' USDT'));
    for (const [reason,group] of Object.entries(stats.veto_reasons)){
      item.append(node('small',panelReason[reason]+' '+group.closed+'건'));
    }
    for (const [agent,choices] of Object.entries(stats.veto_votes)){
      const votes = [];
      for (const [direction,bases] of Object.entries(choices)){
        for (const [basis,group] of Object.entries(bases)){
          votes.push(directions[direction]+'('+voteBasis[basis]+') '+group.closed+'회');
        }
      }
      item.append(node('small',agent+' · '+votes.join(' · ')));
    }
  } else {
    item.append(node('small','보류 의견과 대조할 청산 거래가 없습니다.'));
  }
  $('control-outcomes').append(item);
}

function showProtection(item,run){
  const p = run.protection;
  if (Boolean(run.summary.open_quantity)!==Boolean(p)) throw Error();
  if (p){
    const text = node('div','','protection');
    text.append(node('small','진입 '+fmt(p.entry_price)+' USDT · '+utc(p.entry_ms)),
      node('small','종가 기준 손절 '+fmt(p.stop_close)+' · 익절 '+fmt(p.take_close)+' USDT'),
      node('small','보유 '+p.held_bars+'봉 · '+p.limit_bars+'봉 기한 '+utc(p.limit_close_ms)));
    item.append(text);
  }
  const pending = run.pending?.side==='SELL' ? run.pending : null;
  const last = run.last_execution;
  const exit = pending || (last?.side==='SELL' && last.status==='FILLED' ? last : null);
  if (!exit) return;
  const reason = reasons[exit.reason];
  const state = pending ? (last?.status==='CAPACITY_REJECTED'?'청산 재시도':'청산 가격 대기') : '모의 청산 완료';
  item.append(node('small',state+' · '+reason+' · 기준 시가 '+utc(exit.open_ms),
    pending?'exit-detail warning':'exit-detail'));
}

function receiptBar(box, label, stamp){
  const index = bars.findIndex(bar=>bar.timestamp_ms===stamp);
  const time = node('div','','receipt-bar');
  time.append(node('small',label+' '+utc(stamp)));
  if (index>=0){
    const jump = node('button','차트');
    jump.type = 'button';
    jump.setAttribute('aria-label',label+' '+utc(stamp)+' 차트에서 보기');
    jump.onclick = ()=>{
      selectCandle(index,true);
      $('candle-range').focus();
      $('chart').scrollIntoView({block:'center'});
    };
    time.append(jump);
  }
  box.append(time);
  return index;
}

function showReceipt(item,event,pending,book,expanded){
  if (!event) return;
  const {signal_ms:signal,evidence_ms:recorded,open_ms:opening,quantity,side} = event;
  const entry = side==='BUY';
  const interval = 300000;
  const result = {FILLED:'모의 체결',CAPACITY_REJECTED:'거래량 한도 거절',EXPOSURE_REJECTED:'노출 한도 거절'};
  if (![signal,recorded,opening].every(Number.isSafeInteger) || opening!==signal+2*interval ||
      recorded<signal+interval || recorded>=opening || (!entry && side!=='SELL') ||
      !Number.isFinite(quantity) || quantity<=0 ||
      pending!==(opening>bars.at(-1).timestamp_ms) ||
      (pending ? Object.hasOwn(event,'status') || Object.hasOwn(event,'price') :
        !Object.hasOwn(result,event.status) || typeof event.backfilled!=='boolean' ||
        (event.status!=='FILLED' && event.price!==null))) throw Error();
  const box = node('details','','fill-receipt');
  box.dataset.key = book+'-'+signal;
  box.open = expanded.has(box.dataset.key);
  const title = (entry?'진입':'청산')+' 근거 · ';
  const state = pending ? utc(opening+interval)+' 이후' : result[event.status];
  box.append(node('summary',title+state));
  const signalIndex = receiptBar(box,'신호 봉 시작',signal);
  if (signalIndex>=0 && candleSources[signalIndex].kind!=='DIRECT') throw Error();
  box.append(node('small',(entry?'예측 저장 ':'청산 근거 수신 ')+utc(recorded,true)));
  const index = receiptBar(box,'기준 시가',opening);
  box.append(node('small','모의 수량 '+fmt(quantity,8)+' BTC'));
  if (pending){
    box.append(node('small','기준 봉 마감 후 시가를 수집해야 체결 여부를 확인할 수 있습니다.','warning'));
  } else {
    if (index>=0){
      const source = candleSources[index];
      if (source.kind!==(event.backfilled?'BACKFILLED':'DIRECT')) throw Error();
      box.append(node('small','시가 '+fmt(bars[index].open)+' USDT · '+originLabels[source.kind]),
        node('small','가격 수신 '+utc(Date.parse(source.received_utc),true)));
    } else {
      box.append(node('small',(event.backfilled?'누락 후 복구':'직접 관측')+' · 최근 48봉 범위 밖'));
    }
    if (event.status==='FILLED'){
      if (!Number.isFinite(event.price) || event.price<=0) throw Error();
      box.append(node('small','모의 체결가 '+fmt(event.price,4)+' USDT'));
    }
  }
  item.append(box);
}

function signedAmount(value,digits=4){
  if (!Number.isFinite(value)) throw Error();
  return Math.abs(value)<.5*10**(-digits)?fmt(0,digits):(value>0?'+':'')+fmt(value,digits);
}

function pnlColumn(title,parts,closed){
  const rows = [
    [closed?'신호 종가 간 변동':'진입 신호 종가부터 평가 종가까지',parts.signal_move],
    ['진입 대기',parts.entry_wait]
  ];
  if (closed) rows.push(['첫 청산 대기',parts.exit_wait],['청산 재시도',parts.retry_move]);
  rows.push(['수수료',-parts.fees],['스프레드',-parts.spread],['슬리피지',-parts.slippage],
    [closed?'실현 손익':'미실현 손익',parts.net_pnl]);
  const grid = node('dl','');
  for (const [name,value] of rows){
    grid.append(node('dt',name),node('dd',signedAmount(value),value>0?'up':value<0?'down':''));
  }
  const panel = node('div','');
  panel.append(node('small',title+' · USDT'),grid);
  return panel;
}

function showEntryVotes(origin,entry){
  origin.append(node('small','예측 저장 '+utc(entry.evidence_ms,true)+' · '+panelReason[entry.reason]));
  for (const v of entry.votes){
    origin.append(node('small',v.agent+' · '+directions[v.decision]+' · '+voteBasis[v.reason]));
  }
}

function showOpenPosition(item,position,run,book,expanded){
  if (Boolean(run.summary.open_quantity)!==Boolean(position)) throw Error();
  if (!position) return;
  const p = position;
  if (p.quantity!==run.summary.open_quantity || p.entry_open_ms!==run.protection.entry_ms ||
      p.mark_bar_ms!==bars.at(-1).timestamp_ms || p.mark_close!==bars.at(-1).close ||
      p.entry_open_ms!==p.entry_signal_ms+600000 || p.evidence_ms<p.entry_signal_ms+300000 ||
      p.evidence_ms>=p.entry_open_ms || !Number.isFinite(run.settlement.unrealized) ||
      Math.abs(p.parts.net_pnl-run.settlement.unrealized)>1e-8) throw Error();
  const box = node('details','','open-position');
  box.dataset.key = book+'-open-'+p.entry_signal_ms;
  box.open = expanded.has(box.dataset.key);
  const review = p.decision==='LONG'?'진입 동의':'진입 보류';
  box.append(node('summary','보유 손익 · '+signedAmount(p.parts.net_pnl)+' USDT · 당시 모델 '+review));
  if (p.gap) box.append(node('small','진입 신호 이후 관측이 누락된 구간이 있습니다.','warning'));
  if (p.exit_rejections) box.append(node('small','청산 거절 '+p.exit_rejections+'회 · 아직 보유 중','warning'));
  const columns = node('div','','pnl-columns');
  const origin = node('div','','pnl-origin');
  receiptBar(origin,'진입 신호 봉',p.entry_signal_ms);
  showEntryVotes(origin,p);
  receiptBar(origin,'진입 기준 봉',p.entry_open_ms);
  origin.append(node('small','신호 종가 '+fmt(p.entry_close)+' → 진입 시가 '+fmt(p.entry_open)));
  receiptBar(origin,'평가 기준 봉',p.mark_bar_ms);
  origin.append(node('small','보유 '+fmt(p.quantity,8)+' BTC · 평가 종가 '+fmt(p.mark_close)+' USDT'));
  columns.append(origin,pnlColumn('마지막 확인 봉 기준',p.parts,false));
  box.append(columns,node('small','모의 진입 비용만 반영했습니다. 청산 전까지 손익은 확정되지 않습니다.'));
  item.append(box);
}

function renderClosedTrade(columns,detail,closed,totals){
  const t = detail.trade;
  const recent = detail.number===closed;
  const origin = node('div','','pnl-origin');
  origin.append(node('small',(recent?'최근 청산':'선택한 청산')+' · '+utc(t.exit_open_ms)));
  if (t.gap) origin.append(node('small','이 거래에 관측 누락 구간이 있습니다.','warning'));
  origin.append(node('small','청산 수량 '+fmt(t.quantity,8)+' BTC · 당시 모델 '+
    (detail.entry.decision==='LONG'?'진입 동의':'진입 보류')));
  receiptBar(origin,'진입 신호 봉',t.entry_signal_ms);
  showEntryVotes(origin,detail.entry);
  origin.append(node('small','종가 '+fmt(t.entry_close)+' → 진입 시가 '+fmt(t.entry_open)));
  receiptBar(origin,'첫 청산 신호 봉',t.first_exit_signal_ms);
  origin.append(node('small',reasons[detail.first_reason]),
    node('small','근거 수신 '+utc(detail.first_evidence_ms,true)));
  if (detail.threshold_close!==null){
    origin.append(node('small','종가 기준선 '+fmt(detail.threshold_close,4)+' USDT'));
  }
  origin.append(node('small','종가 '+fmt(t.exit_close)+' → 첫 청산 시가 '+fmt(t.first_exit_open)));
  if (t.exit_rejections){
    origin.append(node('small','청산 거절 '+t.exit_rejections+'회 · 최종 시가 '+fmt(t.exit_open),'warning'));
    receiptBar(origin,'최종 청산 신호 봉',detail.final_signal_ms);
    origin.append(node('small','재시도 근거 수신 '+utc(detail.final_evidence_ms,true)+' · '+reasons[detail.final_reason]));
  }
  origin.append(node('small','모의 체결가 '+fmt(detail.entry_price,4)+' → '+fmt(detail.exit_price,4)+' USDT'));
  columns.replaceChildren(origin,pnlColumn(recent?'최근 청산 손익':'선택한 청산 손익',t.parts,true));
  if (closed>1) columns.append(pnlColumn('전체 청산 합계',totals,true));
}

function showClosedAttribution(item,run,book,expanded,reviews,selected){
  const {closed,with_gaps:gaps,totals,latest} = run.closed_attribution;
  if (closed!==run.summary.closed_trades || Boolean(closed)!==Boolean(latest) ||
      gaps<0 || gaps>closed || Boolean(closed)!==Boolean(reviews.length)) throw Error();
  if (!closed) return;
  if (reviews[0].trade.exit_open_ms!==latest.exit_open_ms || reviews[0].number!==closed) throw Error();
  const box = node('details','','pnl-breakdown');
  box.dataset.key = book+'-pnl';
  box.open = expanded.has(box.dataset.key);
  box.append(node('summary','청산 손익 분석 · '+closed+'건 · '+signedAmount(totals.net_pnl)+' USDT'));
  if (gaps) box.append(node('small','관측 누락 구간을 포함한 거래 '+gaps+'건','warning'));
  const columns = node('div','','pnl-columns');
  let current = reviews[0];
  if (reviews.length>1){
    const select = node('select','','closed-select');
    select.dataset.book = book;
    select.setAttribute('aria-label',item.querySelector('b').textContent+' · 청산 거래 선택');
    reviews.forEach((r,i)=>{
      const id = i===0?'':String(r.trade.exit_open_ms);
      select.add(new Option((i===0?'최근 · ':'')+utc(r.trade.exit_open_ms)+' · '+
        signedAmount(r.trade.parts.net_pnl)+' USDT',id));
      if (id===selected){
        select.value = id;
        current = r;
      }
    });
    select.onchange = ()=>renderClosedTrade(columns,reviews[select.selectedIndex],closed,totals);
    box.append(select);
  }
  if (selected && current===reviews[0]){
    box.append(node('small','선택한 거래가 최근 48봉을 벗어나 최신 청산을 표시합니다.','warning'));
  }
  renderClosedTrade(columns,current,closed,totals);
  if (reviews.length<closed) box.append(node('small','상세 내역은 최근 48봉 내 청산 또는 마지막 청산 한 건입니다.'));
  box.append(columns);
  box.append(node('small','신호 봉 종가와 체결 기준 시가의 차이를 모의 수량으로 계산했습니다.'));
  item.append(box);
}

function showBookDifference(label,pair){
  const reasons = {
    LOW_SAMPLE:'청산 표본 부족',OPEN_EXPOSURE:'미청산 포지션',PENDING_ACTION:'체결 대기',
    ACTIVE_GUARD:'손실 제한 적용',REJECTED_FILL:'체결 거절 이력',RISK_HALT:'누적 손실 제한',
    NONPOSITIVE_RESULT:'수익 기준 미달',NO_INCREMENTAL_RETURN:'규칙 대비 개선 미확인'
  };
  const card = node('div','');
  card.append(node('b',label+' · 모델 검토 − 규칙'),
    node('small','실현손익 차이 '+signedAmount(pair.realized_increment_usdt)+' USDT'),
    node('small','미실현 포함 수익률 차이 '+signedAmount(pair.increment_pct_points)+'%p'));
  for (const [name,issues] of [['규칙',pair.control_blockers],['모델 검토',pair.reviewed.failures]]){
    if (issues.length) card.append(node('small',name+' · '+issues.map(code=>reasons[code]||'확인 필요').join(', '),'warning'));
  }
  $('book-differences').append(card);
}

function showSignalOverlap(data){
  const {paired,on_rule_long:on,outside_rule_long:off,confirmed,agents_on_rule_long:agents,
    panel_blocks:panelBlocks,rule_blocks:ruleBlocks,last_rule_long:last,last_outside_majority:outside} = data.signal_overlap;
  const sum = counts=>counts.reduce((a,b)=>a+b,0);
  const proposals = sum(on), majority = off[2]+off[3];
  if (paired!==data.bars-data.market_gaps-data.missing_records-data.awaiting_record ||
      paired!==proposals+sum(off) || proposals!==confirmed+sum(Object.values(panelBlocks)) ||
      majority!==sum(Object.values(ruleBlocks)) || Boolean(last)!==Boolean(proposals) ||
      Boolean(outside)!==Boolean(majority)) throw Error();
  const left = node('div',''), right = node('div','');
  const table = node('table','');
  table.setAttribute('aria-label','모델 상승표 수에 따른 규칙 판단 횟수');
  for (const [i,values] of [['모델 상승표','0표','1표','2표','3표'],['규칙 매수',...on],['그 외',...off]].entries()){
    const row = table.insertRow();
    values.forEach((value,j)=>{
      const cell = node(i && j?'td':'th',value);
      if (!i || !j) cell.scope = i?'row':'col';
      row.append(cell);
    });
  }
  left.append(node('b','비교 '+paired+'봉 · 규칙 매수 '+proposals+'회'),table,
    node('small','최종 매수 동의 '+confirmed+'회'));
  for (const [reason,count] of Object.entries(panelBlocks)){
    left.append(node('small','보류 · '+panelReason[reason]+' '+count+'회'));
  }
  if (last){
    for (const [name,tally] of Object.entries(agents)){
      if (sum(Object.values(tally))!==proposals) throw Error();
      left.append(node('small',name+' · 상승 '+tally.LONG+'회 · 하락 '+tally.SHORT+'회 · 관망 '+tally.WAIT+'회'));
    }
    receiptBar(left,'최근 규칙 매수 신호',last.signal_ms);
    showEntryVotes(left,last.panel);
  }
  right.append(node('b','규칙 매수 신호 없이 모델 상승 2표 이상 '+majority+'회'),
    node('small','상승표가 모여도 규칙 매수 신호와 반대 의견·위험 검토를 모두 통과해야 합니다.'));
  for (const [reason,count] of Object.entries(ruleBlocks)){
    right.append(node('small',count+'회 · '+reasons[reason]));
  }
  if (outside){
    receiptBar(right,'최근 불일치 봉',outside.signal_ms);
    right.append(node('small','규칙 판단 · '+directions[outside.verdict]+' · '+
      reasons[outside.verdict==='SHORT'?'LONG_ONLY':outside.review]));
    right.append(node('small','규칙 투표 · '+Object.entries(outside.rule_votes)
      .map(([name,side])=>name+' '+directions[side]).join(' · ')));
    showEntryVotes(right,outside.panel);
  }
  $('signal-overlap').append(left,right);
}

function showDelayed(data){
  const expanded = new Set([...$('delayed-books').querySelectorAll('details[open]')].map(d=>d.dataset.key));
  const selected = new Map([...$('delayed-books').querySelectorAll('.closed-select')].map(s=>[s.dataset.book,s.value]));
  $('delayed').hidden = true;
  $('book-differences').replaceChildren();
  $('delayed-books').replaceChildren();
  $('control-outcomes').replaceChildren();
  $('signal-overlap').replaceChildren();
  $('delayed-status').textContent = $('delayed-note').textContent = '';
  if (!data) return;
  if (data.orders_enabled!==false || data.paper_only!==true || data.used_for_book!==false ||
      data.validated_edge!==false) throw Error();
  $('delayed-status').textContent = '첫 예측 봉 '+utc(data.first_signal_ms)+' · 시세 누락 '+data.market_gaps+
    '개 · 예측 미기록 '+data.missing_records+'개';
  if (data.awaiting_record){
    $('delayed-status').append(' · ');
    recordingLabel($('delayed-status'),'저장 대기 '+data.awaiting_record+'개');
  }
  for (const [scenario,label] of [['base','기본 비용'],['double_cost','비용 2배']]){
    const pair = data.scenarios[scenario];
    showBookDifference(label,pair);
    showControlOutcomes(label,pair.control_outcomes);
    for (const [key,name] of [['rules','규칙'],['reviewed','모델 검토']]){
      const run = pair[key], s = run.summary;
      const item = document.createElement('li');
      const state = run.pending ? (run.pending.side==='BUY'?'진입':'청산')+' 가격 대기' :
        s.open_quantity?'보유 중':'미보유';
      item.append(node('b',name+' · '+label),
        node('span','청산 '+s.closed_trades+'회 · '+state),
        node('strong',fmt(s.return_pct,3)+'%',s.return_pct>0?'up':s.return_pct<0?'down':''));
      const costs = run.settlement;
      item.append(node('small','총비용 '+fmt(costs.total,3)+' · 실현 '+fmt(costs.realized,3)+
        ' · 미실현 '+fmt(costs.unrealized,3)+' USDT','cash-flow'));
      showProtection(item,run);
      const book = scenario+'-'+key;
      showOpenPosition(item,pair.open_positions[key],run,book,expanded);
      showReceipt(item,run.pending,true,book,expanded);
      showReceipt(item,run.last_execution,false,book,expanded);
      showClosedAttribution(item,run,book,expanded,pair.closed_reviews[key],selected.get(book));
      if (run.guard || s.rejections || run.reconstructed_attempts){
        item.append(node('small',(run.guard?checkValues[run.guard]+' · ':'')+
          '거절 '+s.rejections+'회 · 복구 시가 사용 '+run.reconstructed_attempts+'회','warning'));
      }
      $('delayed-books').append(item);
    }
  }
  showSignalOverlap(data);
  const model = data.scenarios.base.reviewed;
  $('delayed-note').textContent = '기본 비용 기준 진입 후보 '+model.candidates+'건 중 모델 보류 '+
    model.model_vetoes+'건 · 각 비용 조건에서 두 장부 모두 '+data.minimum_closed_trades+'회 이상 청산해야 비교할 수 있습니다.';
  $('delayed').hidden = false;
}

function showReview(history){
  $('panel-review').hidden = true;
  $('model-history').replaceChildren();
  $('panel-coverage').textContent = $('panel-outcomes').textContent = '';
  if (!history || history.used_for_book!==false || history.retrospective!==true) return;
  const approved = history.entry_reviews.CONFIRMED || 0;
  $('panel-coverage').textContent = '관측 '+history.decisions+'회 · 규칙 진입 후보 '+history.entry_intents+
    '건 중 모델 동의 '+approved+'건 · 채점 구간 '+history.windows+'개 · 누락 제외 '+history.skipped_windows+'개';
  for(const [name,stats] of Object.entries(history.agents)){
    const item = document.createElement('li');
    const votes = stats.votes, reasons = stats.entry_reasons;
    const maxLong = stats.max_entry_long_probability;
    const score = stats.brier===null?'채점 대기':'브라이어 '+fmt(stats.brier,4)+' · '+stats.scored+'구간';
    item.append(node('b',name),node('span','상승 '+(votes.LONG||0)+' · 하락 '+(votes.SHORT||0)+' · 관망 '+(votes.WAIT||0)),
      node('small',score));
    if(history.entry_intents){
      item.append(node('small','진입 후보 중 중립 우세 '+(reasons.NEUTRAL_CLASS||0)+
        '건 · 확률 기준 미달 '+(reasons.WEAK_MARGIN||0)+'건 · 최고 상승 확률 '+
        (maxLong===null?'산출 불가':fmt(100*maxLong,1)+'%')));
    }
    $('model-history').append(item);
  }
  const closed = history.rule_outcomes.unconfirmed;
  $('panel-outcomes').textContent = '모델이 동의하지 않은 규칙 거래 중 청산 '+closed.closed+
    '건 · 이익 '+closed.wins+'건 · 손실 '+closed.losses+'건 · 기록 공백으로 분류 제외 '+history.rule_outcomes.gap.closed+'건';
  $('panel-review').hidden = false;
}

const traderChecks = {TIMEOUT:'응답 시간 초과',CHECKED:'확률 대조 완료',NO_EVIDENCE:'자료 부족',MISSING:'참여자 누락',
    INVALID:'검증 실패',UNAVAILABLE:'계산 중단'};
const traderFocus = {ATLAS:'추세와 모멘텀',ORBIT:'거래량과 봉 방향',ECHO:'가격 범위와 돌파'};

function showAdvisory(advisory){
  $('advisory').hidden = !advisory;
  $('panel-votes').replaceChildren();
  $('panel-thresholds').hidden = true;
  showReview(null);
  if (!advisory) return;
  if (advisory.status!=='OBSERVATION_ONLY' || advisory.used_for_book!==false){
    if (advisory.status==='MODEL_UNAVAILABLE' && advisory.used_for_book===false && advisory.diagnostics){
      const batchFailed = advisory.diagnostics.some(d=>d.scope==='BATCH');
      $('panel-status').textContent = batchFailed ?
        '회의 보류 · 오류가 난 트레이더의 전체 응답을 제외했습니다. 나머지는 최신 봉 개별 점검 결과입니다.' :
        '회의 결과 검증 실패 · 최신 봉 개별 점검만 표시합니다.';
      for(const d of advisory.diagnostics){
        const item = document.createElement('li');
        item.append(node('b',d.agent),node('span',traderFocus[d.agent]),
          node('strong',traderChecks[d.status] || '확인 불가',d.status==='CHECKED'?'up':'warning'));
        if (d.scope==='BATCH' && d.status==='INVALID' && Number.isSafeInteger(d.invalid_signal_ms)){
          receiptBar(item,'첫 오류 확인 대상 봉',d.invalid_signal_ms);
        }
        $('panel-votes').append(item);
      }
      return;
    }
    $('panel-status').textContent = advisory.status==='MODEL_UNAVAILABLE'?'모델을 검증할 수 없어 의견을 숨겼습니다.':
      advisory.status==='EXPIRED'?'학습 기준 시각이 24시간을 지났습니다.':'학습 기록과 관측 기록의 연결을 확인할 수 없습니다.';
    return;
  }
  $('panel-thresholds').hidden = false;
  showReview(advisory.history);
  const panel = advisory.discussion;
  $('panel-status').textContent = panelReason[panel.reason]+(advisory.daily_fits?' · 일별 재학습 적용':'')+' · 학습 종료 봉 '+utc(panel.votes[0].trained_through_ms);
  for(const v of panel.votes){
    const item = document.createElement('li');
    const scores = v.probabilities;
    const values = scores ? ['LONG','SHORT','WAIT'].map((k,i)=>
      ['상승','하락','중립'][i]+' '+fmt(scores[k]*100,1)+'%').join(' · ') : '';
    const opposition = panel.peer_reviews.find(r=>r.agent===v.agent).opposition;
    item.append(node('b',v.agent),node('span',values),
      node('small',voteBasis[v.reason]+(opposition.length?' · 반대 '+opposition.join(', '):'')),
      node('strong',directions[v.decision]));
    $('panel-votes').append(item);
  }
}

function failureLabel(code){
  const labels = {STALE_MARKET:'최신 봉 미확인',STALE_OR_INSUFFICIENT_CANDLES:'시세 지연 또는 봉 부족',
    MARKET_WINDOW_EXPIRED:'시세 수집 중 다음 봉 마감',NEWS_WINDOW_EXPIRED:'뉴스 수집 중 다음 봉 마감',
    OHLCV_RESPONSE_TOO_LARGE:'시세 응답 크기 초과',INSUFFICIENT_OHLCV:'시세 봉 수 부족',
    INVALID_OKX_CANDLE:'OKX 봉 형식 오류',INVALID_CANDLE_TIMESTAMP:'봉 시각 오류',
    INVALID_OHLCV_VALUE:'가격 또는 거래량 오류',INVALID_OHLCV_ROW:'시세 봉 형식 오류',
    OHLCV_SOURCE_UNAVAILABLE:'거래소 응답 오류(상세 미기록)',NETWORK_TIMEOUT:'연결 시간 초과',
    MARKET_RATE_LIMITED:'거래소 요청 한도',HTTP_RATE_LIMITED:'HTTP 429 요청 제한',
    MARKET_TIMEOUT:'거래소 처리 시간 초과',MARKET_SERVER_ERROR:'거래소 일시 장애',
    MARKET_INVALID_JSON:'시세 응답 해석 실패',MARKET_STATUS_INVALID:'응답 상태 형식 오류',
    MARKET_REJECTED:'기타 거래소 오류',
    CONNECTION_FAILED:'연결 실패',TEMPORARY_HTTP_FAILURE:'일시적 응답 오류',
    HTTP_REFUSED:'요청 거부',NETWORK_ERROR:'통신 오류',DATA_INVALID:'데이터 검증 오류',
    REVISED_CLOSED_CANDLE:'확정 봉 변경',NO_RECOVERY_OVERLAP:'복구 범위 초과',
    INVALID_RECOVERY_PAGE:'과거 시세 복구 자료 오류',
    CLOCK_MOVED_BACKWARD:'시계 역행',INVALID_MARKET_IDENTITY:'종목 정보 불일치',
    MISSING_MARKET_METADATA:'시세 식별 정보 누락',INVALID_MARKET_CLOCK:'거래소 시각 오류',
    MARKET_MOVED_BACKWARD:'시세 시각 역행',NON_CONTIGUOUS_CANDLES:'연속 봉 누락',
    DUPLICATE_CANDLE:'중복 봉',HISTORY_MISMATCH:'장부 이력 불일치',
    SESSION_CONFIGURATION_CHANGED:'수집 설정 변경',SESSION_CAPACITY_REACHED:'장부 한도 도달',
    OBSERVATION_MISMATCH:'관측 기록 불일치'};
  return Object.hasOwn(labels,code)?labels[code]:'원인 미분류';
}

const checkLabels = {market:'현재 시세',continuity:'시세 24시간',news:'뉴스 출처',news_day:'뉴스 24시간',
  risk:'리스크 통제',forecasts:'사전 예측',execution:'기록 후 모의 체결',strategy:'등록 전략'};
const checkValues = {
  CURRENT:'최신 봉 확인',STALE:'과거 기록',NO_LOG:'수집 로그 없음',DAY_RECORDED:'기록 확보',IN_PROGRESS:'관측 중',
  UNKNOWN:'상태 미확인',NO_COVERAGE:'정상 출처 없음',BACKUP:'예비 출처 사용',PARTIAL:'일부 제한',COVERED:'정상',
  CHECKED:'장부 대조 완료',DAILY_STOP:'일일 손실 제한',DRAWDOWN_HALT:'누적 손실 제한',EXIT_PENDING:'청산 대기',
  NO_JOURNAL:'기록 미연결',UNVERIFIED:'검증 실패',EXPIRED:'학습 기한 만료',GAPS:'기록 누락',
  RECORDER_LATE:'예측 저장 지연',AWAITING_OUTCOME:'결과 대기',INCOMPLETE_SCORES:'일부 채점 불가',SCORED:'채점 기록 있음',
  AWAITING_RECORD:'예측 저장 대기',LOW_SAMPLE:'청산 표본 부족',NO_TRIAL:'검증 미연결',WRONG_VENUE:'거래소 불일치',BLOCKED:'검증 미통과',HISTORICAL_ONLY:'과거 자료만 확인',
  REVIEW_REQUIRED:'추가 검토 필요',CONTROL_BLOCKED:'규칙 장부 비교 보류'
};
function showSupervision(state,detail){
  const progress = $('supervision-progress'), status = $('supervision-status');
  $('supervision').hidden = !state;
  showTiming('check-timing',null);
  progress.hidden = true;
  progress.value = 0;
  progress.classList.toggle('pending',state==='TAIL_CHANGED');
  progress.removeAttribute('aria-valuetext');
  status.classList.remove('complete');
  status.textContent = $('supervision-counts').textContent = $('supervision-note').textContent = '';
  if (!state) return;
  if (state==='STALE' || !detail){
    status.textContent = state==='STALE'?'시세 지연 · 점검 보류':'기록 검증 실패';
    $('supervision-note').textContent = '현재 연속 점검 기록을 확인할 수 없습니다.';
    return;
  }
  const labels = {IN_PROGRESS:'점검 중',AWAITING_CHECK:'이번 봉 점검 대기',
    TAIL_CHANGED:'점검 후 수집 기록 변경',INTERRUPTED:'연속 점검 중단',DAY_RECORDED:'24시간 기록 확보'};
  const signal = Math.floor(Date.parse(detail.last_verified_utc)/300000)*300000-300000;
  showTiming('check-timing',detail.check_timing,detail.verified,signal);
  const seconds = detail.elapsed_seconds;
  const duration = elapsedTime(seconds);
  const last = detail.last_verified_utc ? utc(Date.parse(detail.last_verified_utc),true) : '없음';
  status.textContent = labels[state] || '상태 미확인';
  status.classList.toggle('complete',state==='DAY_RECORDED');
  progress.hidden = false;
  progress.value = Math.min(seconds,progress.max);
  progress.setAttribute('aria-valuetext',duration+' / 24시간 · '+status.textContent);
  $('supervision-counts').textContent = '연속 '+detail.consecutive_checks+'회 / 최소 289회 · '+duration+' / 24시간';
  $('supervision-note').textContent = '최근 확인 '+last+' · 전체 누락 '+detail.missing_slots+
    '회 · 미확인 '+detail.unsuccessful+'회';
  if (state==='TAIL_CHANGED'){
    $('supervision-note').textContent += ' · 다음 봉 점검에서 추가 수집 기록을 확인해야 합니다.';
  }
}

function showDelayTrial(trial){
  const section = $('delay-trial'), box = $('trial-periods');
  section.hidden = true;
  box.replaceChildren();
  $('delay-trial-status').textContent = '';
  const delay = trial?.delay;
  if (!delay?.periods.length) return;
  if (delay.periods.length!==4) throw Error();
  const timing = trial.timing==='HISTORICAL'?'과거 자료 재현':'사전 등록 구간';
  $('delay-trial-status').textContent = timing+' · 기존 실험 '+checkValues[delay.original_screen]+
    ' · 종합 '+checkValues[trial.screen];
  for (const [index,period] of delay.periods.entries()){
    const card = node('div','');
    const name = index===3?'3주 연속':(index+1)+'주차';
    const dates = utc(period.first_ms).slice(0,5)+' ~ '+utc(period.last_ms).slice(0,5);
    const verdict = period.failures.length?'미통과':'추가 검토';
    card.append(node('strong',name+' · '+dates+' · '+verdict));
    const table = node('table','');
    table.setAttribute('aria-label',name+' 모의 수익률과 모델 청산 건수');
    const head = table.createTHead().insertRow();
    for (const title of ['비용','규칙','검토 후','보유','청산']) head.append(node('th',title));
    const body = table.createTBody();
    const pct = value=>value===null?'불가':signedAmount(value,2)+'%';
    for (const [key,label] of [['base','기본'],['double_cost','2배']]){
      const s = period.scenarios[key];
      const row = body.insertRow();
      row.append(node('th',label),node('td',pct(s.rules_pct)),node('td',pct(s.reviewed_pct)),
        node('td',pct(s.passive_pct)),node('td',s.closed+'건'));
    }
    const missed = Object.entries(period.failed_offsets).map(([agent,n])=>agent+' '+n+'/7').join(' · ');
    card.append(table,node('small','학습 빈도 기준을 넘지 못한 채점 시작점 · '+missed));
    box.append(card);
  }
  section.hidden = false;
}

function showRecoveryCapacity(data){
  const box = $('recovery-capacity'), title = box.querySelector('summary');
  box.hidden = true;
  title.textContent = $('recovery-slot').textContent = '';
  $('recovery-counts').replaceChildren();
  if (!data) return;
  const {next_poll_slot_ms:slot,backfill_bars:gap,remaining_bars:bars,remaining_attempts:attempts,
    remaining_supervision_rows:rows,poll_slots:normal,retry_slots:retry} = data;
  const valid = n=>Number.isSafeInteger(n) && n>=0;
  if (![slot,gap,bars,attempts,normal,retry].every(valid) || slot%300000 ||
      (rows!==null && !valid(rows)) || retry>normal || normal>Math.min(bars,attempts)) throw Error();
  const limits = [];
  if (data.retry_deferred) limits.push('거래소 요청 대기 중');
  if (!normal) limits.push('수집 공간 부족');
  else if (!retry) limits.push('재시도 공간 부족');
  if (rows===0) limits.push('점검 로그 가득 참');
  title.classList.toggle('warning',limits.length>0);
  title.textContent = ['복구 후 남는 수집 한도',...limits].join(' · ');
  $('recovery-slot').textContent = data.retry_deferred ? '자동 수집 보류 · 저장 공간만 표시합니다' : '다음 수집 구간 '+utc(slot)+' 기준 · 누락 봉 '+fmt(gap,0)+'개 복구 필요';
  metrics('recovery-counts',[
    ['남은 봉 저장 공간',fmt(bars,0)+'개'],['남은 수집 로그',fmt(attempts,0)+'줄'],
    ['재시도 끔',fmt(normal,0)+'회'],['재시도 1회 허용',fmt(retry,0)+'회'],
    ['남은 점검 로그',rows===null?'미확인':fmt(rows,0)+'줄']
  ]);
  box.hidden = false;
}

function showChecks(report){
  if (report.unattended_approved!==false || report.orders_enabled!==false || report.strategy_approved!==false) throw Error();
  showSupervision(report.checks.supervision,report.supervision);
  showRecoveryCapacity(report.recovery_capacity);
  showDelayTrial(report.trial);
  const entries = Object.entries(checkLabels);
  metrics('checks',entries.map(([key,label])=>[label,checkValues[report.checks[key]]||'상태 미확인']));
  entries.forEach(([key],i)=>{
    if (report.checks[key]==='AWAITING_RECORD'){
      const value = $('checks').children[i].querySelector('dd');
      value.replaceChildren();
      recordingLabel(value,checkValues.AWAITING_RECORD);
    }
    const warn = report.outstanding.includes(key) || (key==='news' && report.checks.news!=='COVERED');
    $('checks').children[i].classList.toggle('warning',warn);
  });
  $('check-note').textContent = '확인한 봉 '+report.risk_checks.checked_bars+'개 · 손실 제한 적용 '+
    report.risk_checks.guarded_bars+'개 · 모의 체결 거절 '+report.risk_checks.rejected+'회';
}

function showCoverage(health){
  const box = $('coverage-runs');
  box.replaceChildren();
  if (!health) return;
  const runs = health.coverage_runs;
  const causes = {MARKET_FAILURE:'시세 수집 실패',BACKFILL:'누락 봉 복구',NO_USABLE_FEED:'정상 뉴스 출처 없음'};
  for (const [key,label] of [['market','시세'],['news','뉴스']]){
    const run = runs[key], seconds = run.elapsed_seconds;
    const part = node('div','');
    const elapsed = elapsedTime(seconds);
    part.append(node('b',label+' 연속 관측 · '+run.bars+'봉 / 최소 '+runs.required_bars+'봉'));
    if (run.start_utc){
      part.append(node('small','시작 '+utc(Date.parse(run.start_utc),true)),
        node('small','마지막 수집 기준 '+elapsed+' / 24시간'));
    } else {
      part.append(node('small','새 관측 봉 대기 중','warning'));
    }
    const last = run.last_interruption;
    if (last) part.append(node('small','최근 중단 요인 · '+causes[last.reason]+' · '+
      utc(Date.parse(last.poll_utc),true)));
    box.append(part);
  }
}

function showFailures(health){
  const box = $('failure-runs'), runs = health?.failure_runs;
  box.replaceChildren();
  box.hidden = !runs?.latest;
  if (box.hidden) return;
  const latest = runs.latest, pending = latest.recovery==='PENDING';
  const header = node('div','','bar');
  header.append(node('strong','시세 수집 복구'),node('small','실패 구간 '+runs.total+'건'));
  const summary = node('p','','counts');
  summary.append(node('span','같은 봉 복구 '+runs.same_slot+'건'),
    node('span','이후 봉 복구 '+runs.later_slot+'건'));
  if (pending) summary.append(node('span','복구 대기 1건','warning'));
  box.append(header,summary);
  const counts = node('p','','counts');
  for (const [code,n] of Object.entries(health.failures_by_code)){
    counts.append(node('span',failureLabel(code)+' '+n+'회'));
  }
  box.append(counts);
  const first = node('p','','counts');
  first.append(node('span','최근 실패 시작 · '+utc(Date.parse(latest.first_failure_utc),true)),
    node('span','연속 '+latest.failures+'회 실패','warning'));
  box.append(first);
  if (pending){
    box.append(node('p','다음 수집 성공을 기다리고 있습니다.','warning'));
  } else {
    const next = node('p','','counts');
    const result = latest.inserted?'새 봉 기록':'기존 봉 재확인';
    next.append(node('span','수집 재개 · '+utc(Date.parse(latest.next_success_utc),true)),
      node('span',(latest.elapsed_ms/1000).toFixed(3)+'초 후 '+result,'up'));
    box.append(next);
  }
}

function showPolls(health){
  $('polls').hidden = !health;
  showCoverage(health);
  showFailures(health);
  if (!health) return;
  const failed = health.market_status==='FAILED';
  const degraded = health.latest_news_status &&
    Object.values(health.latest_news_status).some(s=>s!=='OK');
  $('poll-summary').textContent = (failed?'최근 시세 수집 실패':degraded?'뉴스 일부 제한':'최근 수집 성공')+
    ' · '+utc(Date.parse(health.last_poll_utc));
  $('poll-summary').classList.toggle('warning',failed || degraded);
  metrics('poll-metrics',[
    ['수집 시도',health.attempts+'회'],['시세 실패',health.failures+'회'],
    ['중복 수집',health.duplicates+'회'],['뉴스 제한',health.degraded_news_polls+'회'],
    ['시세 24시간',health.uninterrupted_day?'기록 확보':'미충족'],
    ['뉴스 24시간',health.news_covered_day?'기록 확보':'미충족']
  ]);
  $('poll-notes').textContent = (health.last_failure_utc?'최근 시세 실패 · '+failureLabel(health.last_failure_code)+' · '+utc(Date.parse(health.last_failure_utc))+' · ':'')+
    '시세 수집 실패나 누락 봉 복구 후에는 시세와 뉴스 모두 새 봉부터 계산합니다. 정상 뉴스 출처가 없으면 뉴스 기록만 다시 시작합니다. 5분 간격 점검과는 별개입니다.';
}

const outlet = {coindesk:'CoinDesk',cointelegraph:'Cointelegraph',theblock:'The Block · 예비'};
const category = {MONETARY_POLICY:'통화정책',INFLATION:'인플레이션',REGULATION:'규제',
  ETF:'ETF',EXCHANGE_SECURITY:'보안',TOKEN_SUPPLY:'토큰 공급',NETWORK:'네트워크',OTHER_UNCLASSIFIED:'기타'};

function showBitcoinWindows(study){
  if(study.used_for_decisions!==false || study.causal_effect_verified!==false) throw Error();
  $('btc-count').textContent = '누적 '+study.distinct_urls+'건';
  const rows = study.groups.map(group=>{
    const row = document.createElement('li');
    row.append(node('small',utc(Date.parse(group.observed_utc))+' 관측 · '+group.articles+'건'),
      node('div',outlet[group.sample_source]+' · '+group.sample_title),
      node('small',utc(group.start_ms)+' 시가 기준'));
    const moves = document.createElement('div');
    for(const move of group.moves){
      const observed = move.status==='OBSERVED';
      if(observed && !Number.isFinite(move.move_pct)) throw Error();
      const value = observed ? (move.move_pct>0?'+':'')+fmt(move.move_pct,3)+'%' :
        move.status==='GAP' ? '관측 누락' : '대기';
      moves.append(node('span',move.minutes+'분 '+value,move.status==='GAP'?'warning':''));
    }
    row.append(moves);
    return row;
  });
  $('btc-windows').replaceChildren(...rows);
  if(!rows.length) $('btc-windows').append(node('li','BTC를 언급한 기사가 아직 없습니다.'));
}

function showNews(news, summary, polls){
  showBitcoinWindows(news.btc_windows);
  if (summary.used_for_decisions!==false) throw Error();
  $('news-coverage').textContent = '기록 '+summary.latest_articles+'건 · 신규 '+summary.latest_new+
    '건 · 제목 변경 '+summary.latest_revised+'건';
  const coverage = summary.coverage, healthy = coverage.latest_healthy_sources;
  $('news-dependence').textContent = '마지막 관측 · '+(healthy.length===0?'정상 출처 없음':
    healthy.length===1?outlet[healthy[0]]+' 한 곳만 정상':'정상 출처 '+healthy.length+'곳');
  $('news-dependence').classList.toggle('warning',healthy.length<2);
  metrics('source-counts',[
    ['정상 없음',coverage.without_healthy+'회'],['한 곳 정상',coverage.one_healthy+'회'],
    ['두 곳 이상 정상',coverage.multiple_healthy+'회'],['예비만 정상',coverage.backup_only+'회']
  ]);
  const lastChange = coverage.last_new_or_revised_utc;
  const published = coverage.latest_publication_claim_utc;
  $('news-change').textContent = '최근 신규 기사 또는 제목 변경 관측 · '+(lastChange?utc(Date.parse(lastChange)):'기록 없음');
  $('news-published').textContent = '마지막 목록의 최신 발행 시각 · '+(published?utc(Date.parse(published))+' (매체 기준)':'기사 없음');
  $('sources').replaceChildren(...Object.entries(news.sources).map(([key,record])=>{
    const item = document.createElement('li');
    const stats = summary.sources[key];
    item.append(node('b',outlet[key]),node('small','정상 '+stats.ok+' / '+stats.observations+'회'),
      node('span',sources[record.status],record.status==='OK'?'up':'warning'));
    const run = coverage.source_runs?.[key];
    if (run){
      const count = run.articles+'건';
      const list = run.observations===1 ? count+' · 연속 비교 대기' :
        count+' · '+run.observations+'회 연속 동일 ('+elapsedTime(run.elapsed_seconds)+')';
      const edits = run.claim_changes ? ' · 발행 시각 변경 '+run.claim_changes+'회' : '';
      item.append(node('small',list,'source-run'),
        node('small','관측 당시 최신 기사 발행 후 '+elapsedTime(run.newest_claim_age_seconds)+edits,'source-age'));
    }
    return item;
  }));
  // A same-bar retry can report a different feed state without replacing headlines.
  const retry = polls?.latest_news_status;
  const changed = retry && (Object.keys(retry).length!==Object.keys(news.sources).length ||
    Object.entries(retry).some(([key,value])=>value!==news.sources[key]?.status));
  $('news-retry').hidden = !changed;
  $('news-retry').textContent = changed ? '재수집 상태 · '+Object.entries(retry)
    .map(([key,value])=>outlet[key]+' '+sources[value]).join(' / ')+' · 기사 목록은 기존 기록입니다.' : '';
  $('news').replaceChildren(...news.articles.map(a=>{
    const item = node('li',a.title);
    const topics = [...a.assets,...a.categories.map(c=>category[c])];
    const signal = {NEW:'신규',REVISED:'제목 변경',REPEATED:'재관측'}[a.change];
    item.append(node('small',[outlet[a.source],signal,...topics].join(' · ')),
      node('small','발행 '+utc(Date.parse(a.published_claim_utc))+' · 최초 관측 '+utc(Date.parse(a.first_seen_utc))));
    if(a.title_since_utc!==a.first_seen_utc) {
      item.append(node('small','현재 제목 관측 '+utc(Date.parse(a.title_since_utc))));
    }
    return item;
  }));
  if (!summary.latest_articles) $('news').append(node('li','해당 관측에서 확인한 기사가 없습니다.'));
}

const learnedNames = ['ATLAS','ORBIT','ECHO'];
const targetLabels = {LONG:'상승',SHORT:'하락',WAIT:'중립'};

function showSharedDay(box,data,stamp,primary,peer){
  const day = data.shared_day;
  if (day===undefined) return;
  const {bars,elapsed_seconds:seconds,complete_probability_bars:complete,first_bar_ms:first,last_bar_ms:last} = day;
  const streams = [[primary,day.primary],[peer,day.reference]];
  const limits = streams.flatMap(([,r])=>[r.market,r.news,r.forecasts]);
  const absent = streams.filter(([,r])=>!r.latest_recorded).map(([name])=>name);
  const skip = absent.length ? 1 : 0;
  if (day.required_bars!==289 || day.used_for_screen!==false ||
      !streams.every(([,r])=>typeof r.latest_recorded==='boolean' && r.news<=r.market) ||
      ![bars,seconds,complete,...limits].every(n=>Number.isSafeInteger(n) && n>=0) ||
      bars!==Math.min(...limits) || complete>bars || Math.min(bars,288-skip)>data.paired ||
      day.covered!==(!skip && bars>=289 && seconds>=86400)) throw Error();
  if (bars){
    if (last!==stamp-skip*300000 || first!==last-(bars-1)*300000 ||
        seconds<(bars-2)*300 || seconds>=bars*300 || (bars===1 && seconds!==0)) throw Error();
  } else if (first!==null || last!==null || seconds!==0) throw Error();

  const card = node('div','','shared-day');
  const status = skip?'최신 봉 기록 확인 필요':day.covered?'24시간 충족':'24시간 미충족';
  card.append(node('strong','공통 연속 기록 · '+status,day.covered?'':'warning'));
  if (skip) card.append(node('small',absent.join(' · ')+' 예측 기록 없음 · 직전 봉까지 집계'));
  card.append(node('p',bars+'봉 / 최소 289봉 · '+elapsedTime(seconds)));
  if (bars) card.append(node('small','대상 봉 '+utc(first)+' ~ '+utc(last)));
  const table = node('table','');
  table.setAttribute('aria-label','거래소별 연속 기록 봉 수');
  const header = table.createTHead().insertRow();
  for (const label of ['거래소','시세','뉴스','예측']) header.append(node('th',label));
  const body = table.createTBody();
  for (const [name,run] of streams){
    const row = body.insertRow();
    row.append(node('th',name));
    for (const n of [run.market,run.news,run.forecasts]){
      row.append(node('td',fmt(n,0)+'봉',n===bars?'shortest':''));
    }
  }
  card.append(table,node('small','양쪽 세 모델의 확률이 모두 있는 봉 '+complete+'개'),
    node('small','전체 기록에서 가장 짧은 연속 구간을 봅니다. 첫 봉의 늦은 예측 발행부터 마지막 봉의 이른 시세 수신까지 계산하며 운용 승인과 무관합니다.'));
  box.append(card);
}

function showVenuePanels(c,primary,peer){
  const data = c.recorded_panels;
  if (!data) return;
  const box = $('venue-panels');
  box.hidden = false;
  box.append(node('strong','저장된 모델 판단 비교'));
  if (data.status!=='VERIFIED'){
    box.append(node('p','예측 기록 검증 실패 · 모델 비교 보류','warning'));
    return;
  }
  if (data.orders_enabled!==false || data.used_for_decisions!==false ||
      data.paired+data.primary_only+data.reference_only+data.neither!==c.paired_bars ||
      data.rule_disagreements.length!==c.different_verdicts) throw Error();
  box.append(venueGrid([
    ['양쪽 저장',data.paired],['최종 판단 불일치',data.paired?data.different_decisions:'비교 불가'],
    [primary+'만 저장',data.primary_only],[peer+'만 저장',data.reference_only]
  ]));
  box.append(node('p','양쪽 모두 기록 없음 '+data.neither+'봉 · 양쪽에 저장된 예측만 비교합니다.'));
  showSharedDay(box,data,c.bar_open_ms,primary,peer);
  if (!data.paired) return;
  for (const name of learnedNames){
    const gap = data.probability_gaps[name];
    const text = gap.samples ? targetLabels[gap.direction]+' 확률 차이 최대 '+fmt(gap.max_pp,2)+'%p · '+
      utc(gap.signal_ms)+' · '+gap.samples+'봉 비교' : '확률 비교 불가';
    box.append(node('p',name+' · 투표 불일치 '+data.different_votes[name]+'봉 · '+text,'gap-summary'));
  }
}

function showRecordedOpinions(box,data,stamp,primary,peer){
  if (data?.status!=='VERIFIED') return;
  const item = data.rule_disagreements.find(row=>row.bar_open_ms===stamp);
  if (!item) throw Error();
  const area = node('div','','paired-opinions');
  box.append(area);
  area.append(node('strong','당시 저장된 모델 의견'));
  if (!item.primary_recorded || !item.reference_recorded){
    const missing = [!item.primary_recorded && primary,!item.reference_recorded && peer].filter(Boolean);
    area.append(node('p',missing.join(' · ')+' 예측 기록 없음 · 이 봉은 비교에서 제외했습니다.'));
    return;
  }
  const grid = node('dl','');
  for (const [venue,record] of [[primary,item.primary],[peer,item.reference]]){
    const col = node('div','');
    const stampText = utc(Date.parse(record.recorded_utc),true).slice(6);
    col.append(node('dt',venue+' · '+directions[record.decision]),node('dd',stampText+' 저장'));
    for (const name of learnedNames){
      const v = record.votes[name];
      const vote = node('dd',name+' · '+directions[v.decision]);
      vote.append(node('small',voteBasis[v.reason]));
      if (v.probabilities){
        for (const [key,label] of Object.entries(targetLabels)){
          vote.append(node('small',label+' '+fmt(v.probabilities[key]*100,2)+'%'));
        }
      }
      col.append(vote);
    }
    col.append(node('dd',panelReason[record.reason]));
    grid.append(col);
  }
  area.append(grid,node('p','중립은 가격 변동 구간이고 관망은 투표 결과입니다. 모델 의견은 모의 장부에 반영되지 않습니다.'));
}

function showDisagreement(c,primary,peer,previous){
  const latest = c.last_disagreement;
  const items = [...c.earlier_disagreements];
  if (latest) items.push(latest);
  if (items.length!==c.different_verdicts || items.length>c.paired_bars || items.length>288 ||
      (!latest && items.length)) throw Error();
  if (!latest) return;
  let last = -1;
  for (const detail of items){
    const stamp = detail.bar_open_ms;
    const index = bars.findIndex(bar=>bar.timestamp_ms===stamp);
    if (!Number.isInteger(stamp) || stamp<=last || stamp<c.window_start_ms || stamp>c.bar_open_ms ||
        (c.bar_open_ms-stamp)%300000!==0 || detail.primary.verdict===detail.reference.verdict ||
        (index>=0 && (candleSources[index].kind!=='DIRECT' || bars[index].close!==detail.primary.close))) throw Error();
    last = stamp;
  }
  const box = $('venue-disagreement');
  const panel = node('div','');
  panel.setAttribute('aria-live','polite');
  const render = detail=>{
    panel.replaceChildren();
    showVoteTable(panel,detail,primary,peer,detail===latest);
    showRecordedOpinions(panel,c.recorded_panels,detail.bar_open_ms,primary,peer);
  };
  let selected = latest;
  if (items.length>1){
    const chooser = node('select','');
    chooser.id = 'venue-difference-select';
    chooser.setAttribute('aria-label','규칙 판단이 달랐던 봉 선택');
    for (const item of items.reverse()){
      const option = node('option',(item===latest?'최근 · ':'')+utc(item.bar_open_ms));
      option.value = item===latest?'':String(item.bar_open_ms);
      chooser.append(option);
      if (option.value===previous){
        option.selected = true;
        selected = item;
      }
    }
    chooser.onchange = ()=>render(items[chooser.selectedIndex]);
    box.append(chooser);
  }
  render(selected);
  box.append(panel);
  box.hidden = false;
}

function showVoteTable(box,detail,primary,peer,recent){
  const stamp = detail.bar_open_ms, a = detail.primary, b = detail.reference;
  const heading = node('div','','bar');
  heading.append(node('strong',recent?'최근 규칙 판단 불일치':'이전 규칙 판단 불일치'));
  const index = receiptBar(heading,'봉 시작',stamp);
  const table = document.createElement('table');
  table.setAttribute('aria-label',utc(stamp)+' 거래소별 규칙 판단 비교');
  const head = table.createTHead().insertRow();
  for (const title of ['항목',primary,peer]){
    const cell = node('th',title);
    cell.scope = 'col';
    head.append(cell);
  }
  const body = table.createTBody();
  function row(label,left,right,cls=''){
    const line = body.insertRow();
    line.className = cls;
    const title = node('th',label);
    title.scope = 'row';
    line.append(title);
    for (const value of [left,right]){
      line.append(node('td',value,value==='상승'?'up':value==='하락'?'down':''));
    }
  }
  const review = {CONSENSUS:'합의',NO_CONSENSUS:'합의 부족',VOLUME_UNCONFIRMED:'거래량 미확인',VOLATILITY_VETO:'변동성 거부'};
  const ratio = x=>x.volume_ratio===null?'산출 불가':fmt(x.volume_ratio,4)+'배';
  row('규칙 판단',directions[a.verdict],directions[b.verdict]);
  for (const v of detail.vote_differences){
    row(v.agent,directions[v.primary],directions[v.reference],'vote-difference');
  }
  row('상승 / 하락 표',a.long_votes+' / '+a.short_votes,b.long_votes+' / '+b.short_votes);
  row('검토 결과',review[a.review],review[b.review]);
  row('거부권',a.risk_veto?'행사':'미행사',b.risk_veto?'행사':'미행사');
  row('거래량 비율',ratio(a),ratio(b));
  const indicators = detail.indicators;
  const evidence = [
    ['open','시가'],['sma20','20봉 이평'],['sma50','50봉 이평'],
    ['high20','직전 20봉 고가'],['low20','직전 20봉 저가'],
    ['momentum_pct','5봉 수익률'],['volatility_pct','변동성']
  ];
  for (const [key,label] of evidence){
    if (!(key in indicators.primary)) continue;
    const display = v=>key.endsWith('_pct')?fmt(v,4)+'%':fmt(v);
    row(label,display(indicators.primary[key]),display(indicators.reference[key]));
  }
  row('종가 (USDT)',fmt(a.close),fmt(b.close));
  box.append(heading,table);
  const rules = {
    ATLAS:'ATLAS는 종가, 20봉 이평, 50봉 이평이 차례로 커지면 하락, 작아지면 상승에 투표합니다.',
    ORBIT:'ORBIT는 거래량이 직전 20봉 평균의 1.3배 이상일 때 시가와 종가로 방향을 정합니다.',
    ECHO:'ECHO는 직전 20봉의 고가나 저가를 벗어난 종가를 확인합니다.',
    PULSE:'PULSE는 5봉 수익률이 +0.3%를 넘거나 −0.3%보다 낮을 때 투표합니다.'
  };
  for (const vote of detail.vote_differences) box.append(node('p',rules[vote.agent]));
  if (a.risk_veto!==b.risk_veto) box.append(node('p','APEX는 20봉 변동성이 2%를 넘으면 거부권을 행사합니다.'));
  box.append(node('p','표가 다른 트레이더만 표시합니다. 판정에는 반올림 전 수치를 씁니다.'));
  const changes = detail.minimum_changes;
  function recount(from,to,sets){
    const groups = sets.map(group=>group.map(name=>name==='APEX'?'APEX 거부권':name).join(' + '));
    box.append(node('p',from+' → '+to+' · '+groups.join(' 또는 '),'vote-recount'));
  }
  box.append(node('strong','같은 판단에 필요한 최소 변경'));
  recount(primary,peer,changes.to_reference);
  recount(peer,primary,changes.to_primary);
  box.append(node('p','왼쪽 거래소의 표나 거부권을 오른쪽 값으로 바꿔 다시 센 결과입니다. +는 함께 바꾸는 항목입니다. 실제 판단은 유지됩니다.'));
  if (index<0) box.append(node('p','이 봉은 현재 차트 범위를 벗어났습니다.'));
}

function venueGrid(rows){
  const grid = node('dl','');
  for (const [label,value] of rows){
    const cell = node('div','');
    cell.append(node('dt',label),node('dd',typeof value==='number'?value+'봉':value));
    grid.append(cell);
  }
  return grid;
}

function showVenuePositions(c,primary,peer){
  const book = c.paper_positions;
  if (!book) return;
  const box = $('venue-positions'), last = book.last_intent_difference;
  const current = book.latest;
  const counts = [book.both_long,book.both_flat,book.primary_only,book.reference_only];
  if (![...counts,book.different_intents,book.different_intents_on_agreement]
        .every(n=>Number.isInteger(n) && n>=0 && n<=c.paired_bars) ||
      counts.reduce((a,b)=>a+b)!==c.paired_bars ||
      book.different_intents_on_agreement>book.different_intents ||
      Boolean(last)!==Boolean(book.different_intents)) throw Error();
  function position(state){
    if (typeof state.holding!=='boolean' ||
        (state.next_side!==null && state.next_side!==(state.holding?'SELL':'BUY'))) throw Error();
    const held = state.holding?'보유':'미보유';
    return state.next_side===null ? held : held+(state.holding?' · 청산 대기':' · 진입 대기');
  }
  const heading = node('div','','bar');
  heading.append(node('strong','모의 보유 비교'),node('small','공통 관측 '+c.paired_bars+'봉'));
  box.append(heading,venueGrid([
    [primary+' 현재',position(current.primary)],[peer+' 현재',position(current.reference)],
    ['양쪽 보유',book.both_long],['양쪽 미보유',book.both_flat],
    [primary+'만 보유',book.primary_only],[peer+'만 보유',book.reference_only],
    ['다음 행동 차이',book.different_intents],['그중 판단 일치',book.different_intents_on_agreement]
  ]));
  if (last){
    const stamp = last.bar_open_ms;
    if (!Number.isInteger(stamp) || stamp<c.window_start_ms || stamp>c.bar_open_ms ||
        (c.bar_open_ms-stamp)%300000!==0 || last.primary.next_side===last.reference.next_side) throw Error();
    const line = node('div','','bar intent-difference');
    line.append(node('strong','최근 행동 차이','warning'));
    const index = receiptBar(line,'봉 시작',stamp);
    if (index>=0 && candleSources[index].kind!=='DIRECT') throw Error();
    box.append(line);
    for (const [name,state] of [[primary,last.primary],[peer,last.reference]]){
      const row = node('p','');
      row.append(node('b',name+' · '+directions[state.verdict]+' · '+position(state)),
        node('br',''),reasons[state.reason] || state.reason);
      box.append(row);
    }
    if (index<0) box.append(node('p','이 봉은 현재 차트 범위를 벗어났습니다.'));
  }
  box.append(node('p','각 장부의 시작 시점과 체결 이력이 다를 수 있습니다. 진입·청산 대기는 다음 봉의 모의 계획이며 체결 전입니다.'));
  box.hidden = false;
}

function showVenueNews(c,primary,peer){
  const overlap = c.news_overlap;
  if (!overlap) return;
  const box = $('venue-news'), latest = overlap.latest;
  if (overlap.matching_lists+overlap.different_lists+overlap.both_empty!==c.paired_bars ||
      overlap.both_backup_only>overlap.both_covered || overlap.both_covered>c.paired_bars) throw Error();
  const heading = node('div','','bar');
  heading.append(node('strong','뉴스 수집 비교'),node('small','공통 관측 '+c.paired_bars+'봉'));
  const grid = venueGrid([
    ['양쪽 모두 정상 출처 확보',overlap.both_covered],
    ['양쪽 모두 예비 출처만 정상',overlap.both_backup_only],
    ['정상 출처 구성 차이',overlap.different_healthy_sources],
    ['BTC 기사 목록 차이',overlap.different_btc_lists],
    ['기사 목록 일치',overlap.matching_lists],
    ['기사 목록 차이',overlap.different_lists]
  ]);
  box.append(heading,grid);
  if (overlap.both_empty) box.append(node('p','양쪽 모두 기사 없음 '+overlap.both_empty+'봉','warning'));
  if (overlap.last_difference_ms!==null){
    box.append(node('p','최근 목록 차이 · '+utc(overlap.last_difference_ms)+' 시작 봉','warning'));
  }
  box.append(node('p','최신 봉 · 주소와 제목 일치 '+latest.matching+'건 · 같은 주소의 제목 차이 '+latest.different_titles+'건'),
    node('p',primary+'에만 '+latest.primary_only+'건 · '+peer+'에만 '+latest.reference_only+'건'),
    node('p','BTC 언급 · '+primary+' '+latest.primary_btc+'건 · '+peer+' '+latest.reference_btc+
      '건 · 일치 '+latest.matching_btc+'건'),
    node('p','두 수집기는 같은 뉴스 출처를 사용합니다. 일치한 기사는 한 건으로 봅니다.'));
  box.hidden = false;
}

function showVenueCheck(comparison,stamp,source){
  const previous = $('venue-difference-select')?.value;
  $('venue-check').hidden = !comparison;
  $('venue-metrics').replaceChildren();
  for (const id of ['venue-positions','venue-news','venue-panels','venue-disagreement']){
    $(id).hidden = true;
    $(id).replaceChildren();
  }
  $('venue-note').textContent = $('venue-status').textContent = '';
  if (!comparison) return;
  const c = comparison;
  if (c.used_for_decisions!==false || c.orders_enabled!==false) throw Error();
  if (c.status!=='PAIRED'){
    const reasons = {DIFFERENT_BARS:'거래소별 최신 봉 시각이 다릅니다.',REFERENCE_FAILED:'비교 거래소 시세 수집 실패',
      PRIMARY_STALE:'기준 시세 지연',UNVERIFIED:'다른 거래소의 기록을 검증할 수 없습니다.'};
    $('venue-status').className = 'warning';
    $('venue-status').textContent = '종가 비교 보류 · '+(reasons[c.status]||'기록 미확인');
    return;
  }
  if (c.bar_open_ms!==stamp || !Number.isFinite(c.difference_bps)) throw Error();
  const peer = c.source.split('_')[0];
  const same = c.primary_verdict===c.reference_verdict;
  $('venue-status').className = same ? '' : 'warning';
  $('venue-status').textContent = peer+' 대비 '+(c.difference_bps>0?'+':'')+
    fmt(c.difference_bps,2)+' bp · 규칙 판단 '+(same?'일치':'불일치')+
    (same && c.different_verdicts?' · 이전 불일치 '+c.different_verdicts+'봉':'');
  metrics('venue-metrics',[
    [peer+' 종가',fmt(c.reference_close)+' USDT'],
    ['규칙 판단 · 현재 / '+peer,directions[c.primary_verdict]+' / '+directions[c.reference_verdict]],
    ['공통 관측 / 누락 제외',c.paired_bars+'봉 / '+c.excluded_bars+'봉'],
    ['판단 불일치',c.different_verdicts+'봉'],
    ['최대 종가 차이',fmt(c.max_absolute_bps,2)+' bp']
  ]);
  const primary = source.split('_')[0];
  showVenuePositions(c,primary,peer);
  showVenueNews(c,primary,peer);
  showVenuePanels(c,primary,peer);
  showDisagreement(c,primary,peer,previous);
  $('venue-note').textContent = utc(c.window_start_ms)+'부터 최대 24시간 동안 두 곳에서 직접 관측한 같은 봉을 비교합니다. 1 bp는 0.01%입니다. 비교 결과는 매매에 쓰지 않습니다.';
}

function render(data){
  const m = data.monitor, s = data.summary;
  const {meeting,guard,reason,next_intent:intent} = m.latest;
  if (data.reconciled!==true || data.paper_only!==true || data.orders_enabled!==false ||
      data.strategy_approved!==false || m.model_inference_performed!==false ||
      !Number.isFinite(data.age_ms) || data.age_ms<0) throw Error();
  setCandles(m);
  $('venue').textContent = data.source.split('_')[0]+' · 무기한';
  $('price').textContent = fmt(bars.at(-1).close)+' USDT';
  const start = utc(bars[0].timestamp_ms), end = utc(bars.at(-1).timestamp_ms);
  $('first').textContent = start.slice(0,11);
  $('last').textContent = start.slice(0,5)===end.slice(0,5) ? end.slice(6) : end;
  $('decision').textContent = intent ? (intent.side==='BUY'?'모의 진입 대기':'모의 청산 대기') :
    guard ? '진입 차단' : s.open_quantity ? '모의 보유' : '관망';
  $('reason').textContent = reasons[reason] || reason;
  metrics('review',[
    ['최초 합의',directions[meeting.analysis.commander.decision]],
    ['거래량 검토 후',directions[meeting.verdict]],
    ['변동성 거부권',meeting.analysis.commander.risk_veto?'행사':'미행사'],
    ['손실 제한',guard ? (guard==='DAILY_STOP'?'일일 중단':'누적 중단'):'미발동']
  ]);
  metrics('ledger',[
    ['평가액 · USDT',fmt(s.marked_equity)],['실현 손익',fmt(s.realized_pnl)],['수익률',fmt(s.return_pct)+'%'],
    ['최대 낙폭',fmt(s.max_drawdown_pct)+'%'],['보유량 · BTC',fmt(s.open_quantity,6)],['청산 횟수',s.closed_trades+'회']
  ]);
  const cash = data.risk_checks.settlement;
  metrics('settlement',[
    ['수수료',fmt(cash.fees,3)],['스프레드',fmt(cash.spread,3)],['슬리피지',fmt(cash.slippage,3)],
    ['총비용',fmt(cash.total,3)],['실현손익',fmt(cash.realized,3)],['미실현손익',fmt(cash.unrealized,3)]
  ]);
  $('coverage').textContent = '장부 일치 · 관측 '+data.observations+'회 · 복구 '+data.backfilled+'봉';
  $('votes').replaceChildren(...meeting.analysis.agents.map(v=>{
    const item = document.createElement('li');
    item.append(node('b',v.agent),node('small',voteReasons[v.reason]||v.reason),
      node('strong',directions[v.decision],v.decision==='LONG'?'up':v.decision==='SHORT'?'down':''));
    return item;
  }));
  showChecks(data.readiness);
  showVenueCheck(data.readiness.venue_comparison,m.latest.bar_open_ms,data.source);
  showPolls(data.poll_health);
  showNews(m.news, data.news_health, data.poll_health);
  $('fills').replaceChildren(...m.executions.map(e=>{
    const item = document.createElement('li');
    item.append(node('small',utc(e.timestamp_ms)),node('strong',e.intent.side==='BUY'?'모의 매수':'모의 매도'),
      node('span',fmt(e.intent.quantity,6)+' BTC'),node('b',e.fill?fmt(e.fill.fill_price)+' USDT':
        e.status==='CAPACITY_REJECTED'?'거래량 한도 거절':'노출 한도 거절'));
    return item;
  }));
  if(!m.executions.length) $('fills').append(node('li','아직 체결이나 거절 기록이 없습니다.'));
  showAdvisory(m.advisory);
  showForward(m.forward_votes,m.latest.bar_open_ms);
  showDelayed(data.readiness.delayed);
  $('identity').textContent = '판단 ID · '+m.decision_id;
  $('content').hidden = false;
  chart();
}

let active, closeMs, latest, failed, serverStale, elapsedExpiry, suspended = false;
const clockKey = 'monitor-clock-v1';
function readClock(){
  let raw;
  try { raw = sessionStorage.getItem(clockKey); } catch { return null; }
  if (raw===null) return null;
  const point = JSON.parse(raw);
  if (![point.asOf,point.wall,point.steady].every(t=>Number.isFinite(t) && t>0)) throw Error();
  return point;
}
let clockPoint, highestClock = 0;
function estimateClock(now,wall,point=clockPoint){
  if (!point) return 0;
  // Compare elapsed times, never absolute device time with an exchange timestamp.
  // timeOrigin keeps the monotonic reading comparable across tab reloads.
  const elapsed = Math.max(0,wall-point.wall,performance.timeOrigin+now-point.steady);
  return Math.max(highestClock,point.asOf+elapsed);
}
function rememberClock(asOf,now,wall){
  clockPoint = {asOf,wall,steady:performance.timeOrigin+now};
  try { sessionStorage.setItem(clockKey,JSON.stringify(clockPoint)); } catch { /* In-memory only. */ }
}
function status(){
  if ($('content').hidden) return;
  const now = performance.now(), wall = Date.now();
  const asOf = estimateClock(now,wall);
  highestClock = asOf;
  const maxAge = asOf-closeMs;
  // Save the crossing even if the device clock is corrected before pagehide.
  if (maxAge>=300000 && clockPoint.asOf-closeMs<300000) rememberClock(asOf,now,wall);
  const stale = serverStale || maxAge>=300000;
  $('content').classList.toggle('stale',stale);
  $('status').className = stale ? 'warning':'';
  const label = failed?'시세 수집 실패 · 마지막 기록만 표시':stale?'시세 지연 · 마지막 기록만 표시':'장부 확인 완료';
  if ($('status').textContent!==label) $('status').textContent = label;
  $('age').textContent = '마지막 관측 '+latest+' · 봉 마감 후 '+Math.floor(maxAge/1000)+'초'+
    (elapsedExpiry?' · 서버 경과 시간 반영':'');
  $('readiness').classList.toggle('historical',stale);
  if (stale) {
    $('checks').querySelector('dd').textContent = '과거 기록';
    if (!$('venue-check').hidden) showVenueCheck(null);
    if (!$('supervision').hidden && !$('supervision-progress').hidden) showSupervision('STALE');
    $('check-note').textContent = '마지막 관측 당시의 점검 결과입니다.';
    $('decision').textContent = failed?'과거 판단 · 수집 실패':'과거 판단 · 시세 지연';
    $('reason').textContent = '현재 판단을 확인할 수 없습니다. 아래 수치와 뉴스는 마지막 관측 기록입니다.';
  }
}

const denied = '접근이 제한됩니다. 현재 세션의 개인 주소를 사용하세요.';
const offline = '연결이 끊겼습니다. 연결이 복구되면 장부를 다시 확인합니다.';
const checking = '장부 대조 중…';
const timedOut = '장부 검증 시간이 초과됐습니다. 다음 갱신 때 다시 확인합니다.';
const requestLimit = 60000;

function setActiveRequest(request){
  active = request;
  const button = $('refresh');
  button.disabled = Boolean(request);
  button.textContent = request ? '검증 중…' : '새로고침';
}

function hideRoom(message){
  const previous = active;
  setActiveRequest(null);
  previous?.abort();
  clearRoom(message);
}

function clearRoom(message){
  showRecoveryCapacity(null);
  showGainBounds(null);
  showSignalSkill(null);
  if (clockPoint && !$('content').hidden){
    const now = performance.now(), wall = Date.now();
    rememberClock(estimateClock(now,wall),now,wall);
  }
  $('content').hidden = true;
  showVenueCheck(null);
  showDelayTrial(null);
  showProfiles(null);
  showContributions(null);
  showProposal(null);
  showSupervision(null);
  showTiming('forecast-timing',null);
  bars = [];
  candleSources = [];
  selectedStamp = null;
  $('chart').replaceChildren();
  $('candle-values').replaceChildren();
  $('candle-at').textContent = $('candle-origin').textContent = $('candle-legend').textContent = '';
  $('candle-range').removeAttribute('aria-valuetext');
  $('age').textContent = '';
  $('status').className = message===checking ? '' : 'warning';
  $('status').textContent = message;
}

async function refresh(){
  if (active || suspended || document.hidden) return;
  if (!token || !/^[A-Za-z0-9_-]{43}$/.test(token)) return hideRoom(denied);
  if (!navigator.onLine) return hideRoom(offline);
  const request = new AbortController();
  setActiveRequest(request);
  // Never leave the old book visible past the original timeout. A cold
  // replay may still be computing, so keep one bounded request in flight.
  const slow = setTimeout(()=>{
    if (active===request) clearRoom('장부 검증이 길어져 이전 결과를 숨겼습니다. 검증 중…');
  },12000);
  const timeout = setTimeout(()=>{
    if (active===request) hideRoom(timedOut);
  },requestLimit);
  const started = performance.now(), wall = Date.now();
  try {
    const response = await fetch('/api/room',{cache:'no-store',redirect:'error',
      headers:{Authorization:'Bearer '+token},signal:request.signal});
    if (active!==request) return;
    if (response.status===401) {
      token = null;
      try { sessionStorage.removeItem('monitor-token'); } catch {}
      return hideRoom(denied);
    }
    if (!response.ok) throw Error();
    const data = await response.json();
    if (active!==request || document.hidden) return;
    // A paused timer may not fire until after the response promise resumes.
    if (!navigator.onLine) return hideRoom(offline);
    if (Math.max(performance.now()-started,Date.now()-wall)>=requestLimit) return hideRoom(timedOut);
    // A page restored from the back-forward cache can have an older
    // in-memory reading than the tab's most recently visited page.
    let stored;
    try { stored = readClock(); } catch {
      return hideRoom('저장된 시각을 확인할 수 없습니다. 개인 주소를 새 탭에서 다시 여세요.');
    }
    // New tabs have no saved browser estimate. Respect elapsed time
    // already observed by this server, including on a different device.
    const age = data.freshness_age_ms===undefined ? data.age_ms : data.freshness_age_ms;
    const close = data.monitor.latest.bar_open_ms+300000;
    if (!Number.isSafeInteger(data.monitor.latest.bar_open_ms) ||
        !Number.isSafeInteger(data.age_ms) || !Number.isSafeInteger(age) || age<data.age_ms ||
        !Number.isSafeInteger(close+age) || (age>=300000 && data.stale===false)) throw Error();
    render(data);
    try { sessionStorage.setItem('monitor-token',token); } catch {}
    // A delayed next candle only accounts for one interval of a longer outage.
    // Carry the verified time forward, then subtract the actual candle close.
    const now = performance.now(), wallNow = Date.now();
    closeMs = close;
    elapsedExpiry = age>=300000 && data.age_ms<300000;
    const fromServer = closeMs+age+Math.max(0,now-started,wallNow-wall);
    const previous = Math.max(estimateClock(now,wallNow),estimateClock(now,wallNow,stored));
    rememberClock(Math.max(previous,fromServer),now,wallNow);
    failed = data.poll_health?.market_status==='FAILED';
    serverStale = data.stale!==false || failed;
    latest = utc(Date.parse(data.latest_utc));
    status();
  } catch {
    if (active===request) hideRoom(navigator.onLine ?
      '장부를 검증할 수 없습니다. 다음 갱신 때 다시 확인합니다.' : offline);
  } finally {
    clearTimeout(slow);
    clearTimeout(timeout);
    if (active===request) setActiveRequest(null);
  }
}
$('refresh').onclick = refresh;
window.addEventListener('offline',()=>hideRoom(offline));
window.addEventListener('online',refresh);
function suspend(){
  suspended = true;
  hideRoom(checking);
}
function resume(){
  suspended = false;
  refresh();
}
window.addEventListener('pagehide',suspend);
window.addEventListener('pageshow',event=>{if(event.persisted) resume();});
document.addEventListener('freeze',suspend);
document.addEventListener('resume',resume);
window.addEventListener('hashchange',()=>{
  hideRoom(checking);
  readToken();
  refresh();
});
document.addEventListener('visibilitychange',()=>{
  if (document.hidden) hideRoom(checking);
  else refresh();
});
setInterval(status,1000);
setInterval(refresh,20000);
refresh();
