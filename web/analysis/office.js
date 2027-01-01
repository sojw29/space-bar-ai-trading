import * as THREE from '/three/three.module.min.js'
import {furnish, names, colors} from '/office_scene.js'

const $ = id => document.getElementById(id)

// Both walls are local canvas textures drawn from the same API result as the chart.
function wall(scene, width, height, x, pixels) {
  const canvas=document.createElement('canvas')
  canvas.width=pixels
  canvas.height=384
  const texture=new THREE.CanvasTexture(canvas)
  texture.colorSpace=THREE.SRGBColorSpace
  const screen=new THREE.Mesh(new THREE.PlaneGeometry(width,height),new THREE.MeshBasicMaterial({map:texture}))
  screen.position.set(x,1.7,-5.88)
  scene.add(screen)
  return (paint)=>{
    const ctx=canvas.getContext('2d')
    ctx.fillStyle='#081526'
    ctx.fillRect(0,0,pixels,384)
    ctx.fillStyle='#eef5ff'
    paint(ctx)
    texture.needsUpdate=true
  }
}

export function createOffice({analyst,decision,reason,number}) {
  const floor=$('floor'), note=$('scene-note')
  const renderer=new THREE.WebGLRenderer({antialias:true,powerPreference:'low-power'})
  const canvas=renderer.domElement
  canvas.setAttribute('aria-hidden','true')
  floor.prepend(canvas)
  const scene=new THREE.Scene()
  scene.background=new THREE.Color(0x101c32)
  const {keys,pickables,overhead}=furnish(THREE,scene)
  overhead.visible=false
  // Stagger the middle column so projected labels never cover the lead desk.
  const positions={ATLAS:[-4.9,-2.65],ORBIT:[-1.25,-2.65],ECHO:[4.45,-2.65],
    PULSE:[-4.9,2.85],QUANT:[-1.25,2.85],APEX:[4.45,2.85],COMMANDER:[1.45,0]}
  const face=new THREE.SphereGeometry(1,14,10)
  const visor=new THREE.MeshBasicMaterial({color:0x152741})
  const eye=new THREE.MeshBasicMaterial({color:0xa5f8ff})
  const shade=new THREE.MeshBasicMaterial({color:0x08172c,transparent:true,opacity:.4})
  const shadow=new THREE.CircleGeometry(1,30)
  for(const [id,seat] of keys) {
    const [x,z]=positions[id]
    seat.group.position.set(x,0,z)
    const glasses=new THREE.Mesh(face,visor)
    glasses.scale.set(.295,.18,.19)
    glasses.position.set(0,.065,.18)
    glasses.rotation.x=-.48
    seat.head.add(glasses)
    for (const side of [-1,1]) {
      const light=new THREE.Mesh(face,eye)
      light.position.set(side*.107,.165,.334)
      light.scale.set(.03,.05,.029)
      seat.head.add(light)
    }
    seat.badge.position.set(0,.56,1.12)
    seat.badge.scale.setScalar(.8)
    const pad=new THREE.Mesh(shadow,shade)
    pad.rotation.x=-Math.PI/2
    pad.position.set(.03,-.075,.25)
    pad.scale.set(1.23,1.34,1)
    seat.group.add(pad)
    const display=document.createElement('canvas')
    display.width=256
    display.height=150
    seat.texture=new THREE.CanvasTexture(display)
    seat.texture.colorSpace=THREE.SRGBColorSpace
    seat.screen.material.dispose()
    seat.screen.material=new THREE.MeshBasicMaterial({map:seat.texture})
  }
  const camera=new THREE.OrthographicCamera(-8,8,6,-6,.1,100)
  const marketWall=wall(scene,8,2.6,2,1152)
  const reviewWall=wall(scene,4.4,2.6,-4.6,640)
  const picker=new THREE.Raycaster()
  const glow=new THREE.Mesh(new THREE.RingGeometry(1.42,1.47,48),
    new THREE.MeshBasicMaterial({color:0xa2d5ff,side:THREE.DoubleSide}))
  glow.rotation.x=-Math.PI/2
  scene.add(glow)
  let selected='COMMANDER', mode=0, active=false, available=false, broken=false, frame=0
  let market, votes, notes, session, heading, format
  const buttons=[], labels=new Map()
  const projected=new THREE.Vector3()

  function queue(){
    if (!frame && active && !broken && !document.hidden) frame=requestAnimationFrame(draw)
  }
  function cancel(){
    cancelAnimationFrame(frame)
    frame=0
  }
  function unavailable(){
    broken=true
    cancel()
    note.hidden=false
    note.textContent='그래픽 연결이 끊겼습니다. 아래 분석 근거와 2D 차트는 계속 이용할 수 있습니다.'
    floor.classList.add('interrupted')
    $('camera').hidden=true
  }
  function draw(){
    frame=0
    const w=floor.clientWidth, h=floor.clientHeight
    if (!active || broken || document.hidden || !w || !h) return
    try {
      const ratio=Math.min(devicePixelRatio||1,1.65)
      if (renderer.getPixelRatio()!==ratio) renderer.setPixelRatio(ratio)
      if (canvas.width!==Math.floor(w*ratio) || canvas.height!==Math.floor(h*ratio)) renderer.setSize(w,h,false)
      const [x,z]=positions[selected]
      const near=mode===2
      const center=new THREE.Vector3(near?x:0,near?1:1.24,near?z:-.65)
      const span=near?Math.max(5,5.3*w/h):Math.max(14.3,(mode===1?12.8:11.55)*w/h)
      camera.left=-span/2
      camera.right=span/2
      camera.top=span*h/w/2
      camera.bottom=-camera.top
      camera.position.set(near?7:mode===1?0:1.3,mode===1?33:near?11:19,mode===1?9:19).add(center)
      camera.lookAt(center)
      camera.updateProjectionMatrix()
      glow.position.set(x,-.061,z+.25)
      renderer.render(scene,camera)
      for (const [id,label] of labels) {
        const [a,b]=positions[id]
        projected.set(a,mode===1?1.65:2.1,b).project(camera)
        label.hidden=near && id!==selected
        label.style.left=((1+projected.x)*50)+'%'
        label.style.top=((1-projected.y)*50)+'%'
      }
      note.hidden=true
      floor.dataset.ready='true'
    } catch { unavailable() }
  }

  function updateSignals(){
    for (const [id,seat] of keys) {
      const d=available ? votes.get(id).decision : 'OFFLINE'
      const screen=seat.texture.image.getContext('2d')
      screen.fillStyle='#061931'
      screen.fillRect(0,0,256,150)
      screen.fillStyle='#'+colors[d].toString(16).padStart(6,'0')
      screen.font='bold 65px sans-serif'
      screen.textAlign='center'
      screen.fillText(d,128,97,238)
      screen.fillRect(14,121,228,8)
      seat.texture.needsUpdate=true
      seat.badge.material.color.setHex(colors[d])
      labels.get(id).dataset.side=d
    }
    const verdict=market.meeting.verdict
    const bars=market.bars.slice(-72)
    marketWall(ctx=>{
      ctx.font='bold 62px sans-serif'
      ctx.fillText('BTC / USDT   ·   5m',40,80)
      if (!available) {ctx.fillText('DELAYED',40,250);return}
      const lo=Math.min(...bars.map(b=>b.close)), hi=Math.max(...bars.map(b=>b.close))
      ctx.lineWidth=9
      ctx.strokeStyle=bars.at(-1).close>=bars[0].close?'#53e6be':'#ff7b8d'
      ctx.beginPath()
      bars.forEach((b,i)=>ctx.lineTo(40+15*i,335-195*(b.close-lo)/(hi-lo||1)))
      ctx.stroke()
    })
    reviewWall(ctx=>{
      ctx.font='bold 62px sans-serif'
      ctx.fillText(available?session:'DELAYED',38,83)
      if (!available) return
      ctx.font='bold 82px sans-serif'
      ctx.fillText(number(bars.at(-1).close),38,204)
      ctx.fillStyle='#'+colors[verdict].toString(16).padStart(6,'0')
      ctx.fillText(verdict,38,322)
    })
    $('room-source').textContent=(available?heading:'최근 기록')+' · '+format(market.close_ms,false)+' 마감'
    $('room-key').textContent=available?'책상을 선택해 판단 근거를 확인하세요.':'갱신 대기 중 · 마지막 분석만 표시합니다.'
    queue()
  }
  function select(id){
    selected=id
    for (const [key,seat] of keys) {
      const current=key===selected
      labels.get(key).ariaPressed=String(current)
      seat.monitor.material.color.setHex(current?0x96ccff:0x0d1827)
    }
    for(const button of buttons) button.ariaPressed=String(button.dataset.id===id)
    $('focus-inspect').dataset.inspect=id
    $('focus-inspect').textContent=id+' 상세 분석 · 질문'
    const title=id==='COMMANDER'?'COMMANDER · 최종 판단':id
    $('focus-note').innerHTML='<strong>'+title+' · '+decision[votes.get(id).decision]+'</strong><p>'+
      (id==='COMMANDER'?reason[market.meeting.review]:notes[id])+'</p>'
    queue()
  }

  for (const id of names) {
    const label=document.createElement('button')
    label.textContent=id==='COMMANDER'?'최종 판단':id
    label.className='desk-label'
    label.dataset.id=id
    label.onclick=()=>select(id)
    floor.append(label)
    labels.set(id,label)
  }
  canvas.addEventListener('click',event=>{
    if (broken || !active) return
    const box=canvas.getBoundingClientRect()
    picker.setFromCamera({x:2*(event.clientX-box.left)/box.width-1,y:1-2*(event.clientY-box.top)/box.height},camera)
    const hit=picker.intersectObjects(pickables,false)[0]
    if (hit) select(hit.object.userData.agent)
  })
  Array.from($('camera').children).forEach((b,i)=>{
    b.onclick=()=>{
      mode=i
      for (const child of $('camera').children) child.ariaPressed=String(b===child)
      queue()
    }
  })
  canvas.addEventListener('webglcontextlost',e=>{e.preventDefault();unavailable()})
  canvas.addEventListener('webglcontextrestored',()=>{
    broken=false
    floor.classList.remove('interrupted')
    $('camera').hidden=false
    queue()
  })
  document.addEventListener('visibilitychange',()=>document.hidden?cancel():queue())
  new ResizeObserver(queue).observe(floor)

  return {
    pause(){active=false;cancel()},
    availability(ok){
      if (!active || available===ok) return
      available=ok
      updateSignals()
    },
    show(data,details,time){
      active=true
      format=time
      notes=details
      market=data.market
      session=data.status==='HISTORY'?'CSV':'BYBIT'
      heading=session==='CSV'?'과거 CSV':'Bybit'
      const agents=market.meeting.analysis.agents
      votes=new Map(agents.map(v=>[v.agent,v]))
      votes.set('COMMANDER',{agent:'COMMANDER',decision:market.meeting.verdict})
      if (!buttons.length) {
        for(const id of names) {
          const button=document.createElement('button')
          button.dataset.id=id
          button.onclick=()=>select(id)
          $('stations').append(button)
          buttons.push(button)
        }
      }
      for(const button of buttons) {
        const v=votes.get(button.dataset.id)
        if (v.agent==='COMMANDER') button.textContent='COMMANDER · 최종 판단 · '+decision[v.decision]
        else button.innerHTML=analyst(v)
      }
      updateSignals()
      select(selected)
    }
  }
}
