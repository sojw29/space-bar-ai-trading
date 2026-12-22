const canvas = document.querySelector('#chart')
const tip = document.querySelector('#tip')
const candle = document.querySelector('#candle')
const earlier = document.querySelector('#earlier')
const later = document.querySelector('#later')
const ctx = canvas.getContext('2d')
let touch = false
const UP = '#00aa8b', DOWN = '#ed5369'
const average = (rows, end, n) => rows.slice(end-n, end).reduce((sum, r) => sum+r.close, 0)/n
let rows = [], points = [], metrics, length = 72, selected = null, line = false, displayTime
export const number = (v, digits=2) => v.toLocaleString('en-US', {
  minimumFractionDigits: digits, maximumFractionDigits: digits
})

export function plot(market, hours, time) {
  const {bars, studies} = market
  points = studies.points.slice(-hours*12)
  metrics = market.metrics
  if (rows.at(-1)?.timestamp_ms !== bars.at(-1).timestamp_ms || length !== hours*12) selected = null
  rows = bars
  length = hours*12
  displayTime = time
  draw()
}

function draw() {
  const w = canvas.clientWidth, h = canvas.clientHeight
  if (!rows.length || !w || !h) return
  const ratio = Math.min(devicePixelRatio || 1, 2)
  canvas.width = w*ratio
  canvas.height = h*ratio
  ctx.scale(ratio, ratio)
  ctx.font = '11px Arial, sans-serif'
  const bars = rows.slice(-length), end = bars.at(-1)
  const width = w-64, step = width/bars.length, bottom = h-25
  const x = i => (i+.5)*step
  const height = (bottom-12)*.79
  const lines = [[20,'#586bff'],[50,'#e9a132']].map(([n, color]) => {
    const series = bars.map((_,i) => average(rows, rows.length-length+i+1, n))
    const button = document.querySelector('#ma'+n)
    button.querySelector('b').textContent = number(metrics['sma'+n])
    return {color, series:button.ariaPressed === 'true' ? series : []}
  })
  const values = lines.flatMap(l => l.series)
  const low = Math.min(...bars.map(b=>b.low), ...values)
  const high = Math.max(...bars.map(b=>b.high), ...values)
  const pad = Math.max((high-low)*.09, high*.00001)
  const y = value => 8+height*(high+pad-value)/(high-low+2*pad)
  const stroke = (points, color, size=1) => {
    ctx.beginPath()
    points.forEach(([a,b], i) => i ? ctx.lineTo(a,b) : ctx.moveTo(a,b))
    ctx.strokeStyle = color
    ctx.lineWidth = size
    ctx.stroke()
  }
  const label = (value, a, b, align='left', color='#7b879e') => {
    ctx.fillStyle = color
    ctx.textAlign = align
    ctx.fillText(value, a, b)
  }
  for (let i=0; i<=5; i++) {
    const value = high+pad-(high-low+pad*2)*i/5
    stroke([[0,y(value)],[width,y(value)]], '#edf0f5')
    if (Math.abs(y(end.close)-y(value))>16) label(number(value,0), w-3, y(value)+4,'right')
  }
  const ticks = width>520 ? 7 : width>310 ? 5 : 3
  for (let i=0; i<ticks; i++) {
    const index = Math.round(i*(length-1)/(ticks-1))
    label(displayTime(bars[index].timestamp_ms, false),x(index),h-3,
      !i ? 'left' : i === ticks-1 ? 'right' : 'center')
  }
  const maxVolume = Math.max(1, ...bars.map(b=>b.volume))
  const size = Math.max(1,Math.min(18,step*.68))
  bars.forEach((b,i)=>{
    const color = b.close>=b.open ? UP : DOWN
    const mid = x(i)
    if (!line) {
      stroke([[mid,y(b.high)],[mid,y(b.low)]],color)
      ctx.fillStyle = color
      ctx.fillRect(mid-size/2,Math.min(y(b.open),y(b.close)),size,Math.max(1,Math.abs(y(b.close)-y(b.open))))
    }
    ctx.fillStyle = color+'6b'
    ctx.fillRect(mid-size/2,bottom,size,-b.volume/maxVolume*bottom*.15)
  })
  if (line) stroke(bars.map((b,i)=>[x(i),y(b.close)]),'#1a8e84',2)
  for (const l of lines) stroke(l.series.map((v,i)=>[x(i),y(v)]), l.color, 1.5)
  const price = y(end.close), color = end.close>=end.open ? UP : DOWN
  ctx.setLineDash([4,4])
  stroke([[0,price],[width,price]],color)
  ctx.fillStyle = color
  ctx.fillRect(width,price-10,64,20)
  label(number(end.close),width+32,price+4,'center','white')
  tip.hidden = selected === null || touch
  candle.hidden = selected === null || !touch
  if (selected === null) return
  const b = bars[selected]
  stroke([[x(selected),0],[x(selected),bottom]],'#526077')
  const stamp = displayTime(b.timestamp_ms)+' '+document.querySelector('#zone').textContent
  const fields = ['시가   '+number(b.open),'고가   '+number(b.high),'저가   '+number(b.low),
    '종가   '+number(b.close),'거래량   '+number(b.volume)+' BTC']
  const point = points[selected]
  if (point?.open_ms===b.timestamp_ms) {
    fields.push('RSI 14   '+number(point.rsi14),'ATR 14   '+number(point.atr14)+' USDT')
  }
  if (touch) {
    document.querySelector('#candle-time').textContent=stamp
    document.querySelector('#candle-values').replaceChildren(...fields.map(value=>{
      const span=document.createElement('span')
      span.textContent=value
      return span
    }))
    earlier.disabled=selected===0
    later.disabled=selected===length-1
  } else {
    tip.style.left = x(selected)>width/2 ? '0' : 'auto'
    tip.style.right = x(selected)>width/2 ? 'auto' : '0'
    tip.textContent = [stamp+' 시가 기준', ...fields].join('\n')
  }
}

function select(i, byTouch=false) {
  const next = i === null ? null : Math.min(length-1,Math.max(0,i))
  if (next !== selected || byTouch !== touch) {
    selected = next
    touch = byTouch
    requestAnimationFrame(draw)
  }
}
canvas.onpointermove = canvas.onpointerdown = e => {
  if (e.isPrimary) select(Math.floor(e.offsetX*length/(canvas.clientWidth-64)),e.pointerType==='touch')
}
// Touch releases generate pointerleave even when the tap ended on the chart.
canvas.onpointerleave = canvas.onblur = () => { if (!touch) select(null) }
canvas.onpointercancel = () => select(null)
earlier.onclick = () => select(selected-1,true)
later.onclick = () => select(selected+1,true)
document.querySelector('#dismiss').onclick = () => select(null)
// Mobile WebKit can omit click on non-interactive text.
document.addEventListener('pointerup',e=>{
  if (touch && e.target!==canvas && !candle.contains(e.target)) select(null)
})
canvas.onkeydown = e => {
  if (e.key==='Escape') select(null)
  if (e.key==='ArrowLeft' || e.key==='ArrowRight') {
    e.preventDefault()
    select((selected ?? length-1) + (e.key==='ArrowLeft' ? -1 : 1))
  }
}
for (const button of document.querySelectorAll('.legend [aria-pressed]')) {
  button.onclick = () => {
    button.ariaPressed = String(button.ariaPressed!=='true')
    draw()
  }
}
document.querySelector('#type').onclick = e => {
  line = !line
  e.currentTarget.ariaLabel = line ? '캔들 차트로 변경' : '선 차트로 변경'
  draw()
}
new ResizeObserver(draw).observe(canvas)
