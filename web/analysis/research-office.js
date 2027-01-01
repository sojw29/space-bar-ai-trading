// Optional rendering of validated work states or a private recording. Never reads the public
// market view, advances a meeting, requests data or persists selected records.
import * as THREE from '/three/three.module.min.js'
import {stations, pose, validateRoster, room, chair} from './research-layout.js'
import {createAvatar} from './research-avatar.js'

const palette=[0x51e7c7,0x68adff,0x788eff,0x63c8e3,0xd1a1ff,
  0xffbc69,0x62d5cd,0xf8e18e,0xc8a6fd,0xff795f,0xee9ab2,
  0x55bbed,0x9d98ff,0xa5d27e,0xffaf88]
const active=0x63ffe0, destination=0xffc17d
const phaseLabel={PUBLISHED:'의견 제출',REVIEWED:'검토 완료',PAUSED:'정지',FINISHED:'종료'}
const workColors={WAITING:0x72859e,RUNNING:0x58ffb8,RETURNED:0x84c8ff,ERROR:0xff8277,EXCLUDED:0xcf9ff3,
  UNASSIGNED:0x374b64,UNAVAILABLE:0xffc075}
const TWO_PI=2*Math.PI
const replyRadius=.15

function pointerRay(camera,rect,pointer) {
  const cast=new THREE.Raycaster()
  cast.setFromCamera({x:2*(pointer.clientX-rect.left)/rect.width-1,
    y:1-2*(pointer.clientY-rect.top)/rect.height},camera)
  return cast
}

// The reply dot sits above its owner. On a phone it can project closer to
// the next person's chest, so test the rendered dots before the body targets.
export function pickResearchSeat(people,markers,drawn,camera,rect,pointer,lights) {
  if (!rect.width || !rect.height) return
  const scale=rect.width/(2*camera.right)
  const point=new THREE.Vector3()
  const distance=()=>{
    point.project(camera)
    const x=rect.left+(point.x+1)*rect.width/2, y=rect.top+(1-point.y)*rect.height/2
    return Math.hypot(pointer.clientX-x,pointer.clientY-y)
  }
  function visibleSeat() {
    if (!markers?.parent) return
    const ray=pointerRay(camera,rect,pointer)
    const objects=markers.parent.children.filter(o=>o.visible)
    // InstancedMesh.raycast otherwise reuses bounds from an earlier roster.
    if (markers.visible) markers.computeBoundingSphere()
    const hit=ray.intersectObjects(objects,true)[0]
    if (!hit) return
    if (hit.object===markers) return drawn?.[hit.instanceId]
    for (const [name,{person}] of people) if (hit.object.parent===person.group) return name
  }
  let best=Infinity, picked
  if (markers?.visible && drawn?.length===markers.count) {
    const matrix=new THREE.Matrix4()
    for (let i=0;i<markers.count;i++) {
      markers.getMatrixAt(i,matrix)
      point.setFromMatrixPosition(matrix).applyMatrix4(markers.matrixWorld)
      const dist=distance()
      // One CSS pixel covers rounding of touch coordinates.
      if (dist<best && dist<=replyRadius*scale+1) {
        best=dist
        picked=drawn[i]
      }
    }
    if (picked) {
      // At the rim a neighbouring avatar can be visible inside the one-pixel
      // touch allowance. Keep the allowance on empty space, but honour the
      // frontmost visible actor. Central taps need no triangle intersection.
      if (best>replyRadius*scale*.9) return visibleSeat() || picked
      return picked
    }
  }
  const desk=lights?.pick(camera,rect,pointer)
  if (desk) return desk
  for (const [name,{person}] of people) {
    point.copy(person.group.position)
    point.y+=.82
    const dist=distance()
    if (dist<best) {
      picked=name
      best=dist
    }
  }
  if (best<Math.max(15,.62*scale)) return picked
  // A visible foot can extend beyond the chest target on a large screen.
  // Stay inside the avatar's .88 m bounding sphere centred at y=.8.
  if (best<=.90*scale) return visibleSeat()
}

// Only a click commits a selection. A watch update can remove a dot between
// press and release, exposing somebody else's seat at the very same pixel.
export function bindSeatSelection(canvas,pick,onSelect,revision=()=>0) {
  const controls=new AbortController(), options={signal:controls.signal}
  let press=null
  function cancel() {press=null}
  canvas.addEventListener('pointerdown',event=>{
    cancel()
    if (!event.isPrimary || event.button!==0) return
    const name=pick(event)
    if (name) press={id:event.pointerId,name,revision:revision(),released:false}
  },options)
  canvas.addEventListener('pointerup',event=>{
    if (!press || press.id!==event.pointerId || event.button!==0 || pick(event)!==press.name) cancel()
    else press.released=true
  },options)
  canvas.addEventListener('pointercancel',cancel,options)
  canvas.addEventListener('click',event=>{
    const prior=press
    cancel()
    const name=pick(event)
    // Some touch browsers synthesize a MouseEvent without a pointer ID.
    // Keyboard and programmatic activation have no press and zero detail.
    if (event.detail || event.pointerType) {
      if (!prior?.released || prior.revision!==revision() || prior.name!==name ||
          (event.pointerType && event.pointerId!==prior.id)) return
    }
    if (name) onSelect(name)
  },options)
  return ()=>{cancel();controls.abort()}
}

export function buildResearchRoom(scene) {
  const box=new THREE.BoxGeometry(), disk=new THREE.CylinderGeometry(1,1,1,96)
  const part=new THREE.Object3D(), items=[]
  const piece=(geometry,color,x,y,z,w,h,d,yaw=0,lit=false)=>{
    part.position.set(x,y,z)
    part.rotation.y=yaw
    part.scale.set(w,h,d)
    part.updateMatrix()
    items.push({geometry,lit,color,matrix:part.matrix.clone()})
  }
  const circle=(radius,y,height,color,lit=false)=>piece(disk,color,0,y,0,radius,height,radius,0,lit)
  const panel=(anchor,color,distance,y,w,h,d,lit=false)=>{
    const {x,z,yaw}=anchor
    piece(box,color,x+distance*Math.sin(yaw),y,z+distance*Math.cos(yaw),w,h,d,yaw,lit)
  }

  // Radial workstations, a full aisle on each side and open-sided chairs.
  circle(room.halfSize,-.55,.48,0x253858)
  circle(room.halfSize-.01,-.29,.05,0x477cac,true)
  circle(room.halfSize-.02,-.15,.24,0x1b304b)
  circle(9.87,-.031,.018,0x4f6883)
  circle(9.82,-.02,.014,0x293e5a)
  circle(7.21,-.012,.012,0x547798)
  circle(7.17,-.007,.01,0x182a43)
  circle(5.05,-.002,.01,0x3c658b)
  circle(5,.002,.01,0x263e5c)
  circle(room.tableRadius-.55,.32,.62,0x0f223a)
  circle(room.tableRadius-.1,.64,.07,0x479dc2,true)
  circle(room.tableRadius,.72,.13,0x365678)
  circle(room.tableRadius-.12,.79,.03,0x7598b5)
  circle(room.tableRadius-.16,.81,.02,0x253e5a)
  circle(2.63,.825,.02,0x101e35)
  circle(2.48,.836,.01,0x456180)
  circle(2.45,.84,.01,0x091827)
  stations.forEach(({desk,home,meeting},i)=>{
    const c=palette[i], {width,depth}=desk
    panel(desk,0x0f2035,0,.355,width-.24,.7,depth-.2)
    panel(desk,c,0,.67,width+.01,.05,depth,true)
    panel(desk,0x52708d,0,.733,width,.083,depth)
    panel(desk,0x122236,.17,.858,.14,.27,.09)
    panel(desk,0x182b41,.18,1.15,1.32,.64,.086)
    panel(desk,0x13243a,.128,1.15,1.23,.55,.03,true)
    panel(desk,c,.1,.922,1.16,.034,.012,true)
    panel(desk,c,.23,1.392,.83,.056,.016,true)
    panel(desk,0x233752,-.18,.797,.63,.033,.19)
    panel(meeting,c,1.21,.84,.34,.036,.22,true)
    for (const seat of [home,meeting]) {
      panel(seat,0x0c192c,0,.045,.41,.079,.4)
      panel(seat,0x65809e,0,.208,.14,.34,.15)
      panel(seat,0x15283f,0,chair.seatHeight-.05,chair.width,.1,chair.depth)
      panel(seat,0x364f70,-chair.backOffset,.585,chair.width,.585,chair.backDepth)
      panel(seat,c,-chair.backOffset,.902,chair.width,.049,chair.backDepth,true)
    }
  })
  for(const geometry of [box,disk]) for(const lit of [false,true]) {
    const batch=items.filter(p=>p.geometry===geometry && p.lit===lit)
    const mesh=new THREE.InstancedMesh(geometry,lit?new THREE.MeshBasicMaterial():new THREE.MeshLambertMaterial(),batch.length)
    batch.forEach(({matrix,color},i)=>{
      mesh.setMatrixAt(i,matrix)
      mesh.setColorAt(i,new THREE.Color(color))
    })
    scene.add(mesh)
  }
}

// Fixed to each desk, independent of a recorded speaker's seat or pose.
// A single instanced mesh is hidden when no calculation is being observed.
export function deskLights(scene) {
  const strip=new THREE.InstancedMesh(new THREE.BoxGeometry(1.32,.12,.19),
    new THREE.MeshBasicMaterial(),stations.length)
  const part=new THREE.Object3D(), color=new THREE.Color()
  stations.forEach(({desk:{x,z,yaw}},i)=>{
    part.position.set(x+.18*Math.sin(yaw),1.53,z+.18*Math.cos(yaw))
    part.rotation.y=yaw
    part.updateMatrix()
    strip.setMatrixAt(i,part.matrix)
  })
  strip.visible=false
  scene.add(strip)
  let workers
  function update(next) {
    workers=next
    strip.visible=!!workers
    if (!workers) return
    stations.forEach(({name},i)=>strip.setColorAt(i,color.setHex(workColors[workers[name]])))
    strip.instanceColor.needsUpdate=true
  }
  // The avatars can all be at the table while a separate computation lights
  // the desks. Hit the rendered bars along their local axes, even at an angle.
  function pick(camera,rect,pointer) {
    if (!strip.visible || !workers) return
    const cast=pointerRay(camera,rect,pointer)
    const {width,height,depth}=strip.geometry.parameters
    const scale=rect.width/(2*camera.right)
    const a=new THREE.Vector3(), b=new THREE.Vector3(), matrix=new THREE.Matrix4()
    // Extend the narrow strip slightly for touch. Prefer the nearest desk
    // and ignore unassigned lights, which are only a dark background.
    let best=Math.max(6/scale,Math.hypot(height,depth)/2+1/scale)**2, picked
    for (const [i,{name}] of stations.entries()) {
      if (workers[name]==='UNASSIGNED') continue
      strip.getMatrixAt(i,matrix)
      matrix.premultiply(strip.matrixWorld)
      a.set(-width/2,0,0).applyMatrix4(matrix)
      b.set(width/2,0,0).applyMatrix4(matrix)
      const distance=cast.ray.distanceSqToSegment(a,b)
      if (distance<best) {
        best=distance
        picked=name
      }
    }
    return picked
  }
  return {update,pick}
}

function monitor(scene,workOnly) {
  const image=document.createElement('canvas')
  image.width=768
  image.height=512
  const ctx=image.getContext('2d')
  const map=new THREE.CanvasTexture(image)
  map.colorSpace=THREE.SRGBColorSpace
  const screen=new THREE.Mesh(new THREE.PlaneGeometry(3.92,2.84),new THREE.MeshBasicMaterial({map}))
  screen.rotation.x=-Math.PI/2
  screen.position.y=.85
  scene.add(screen)
  const text=(label,color,size,y)=>{
    ctx.fillStyle=color
    ctx.font='bold '+size+'px sans-serif'
    ctx.fillText(label,384,y,745)
  }
  ctx.textAlign='center'
  if (workOnly) return ({workers,reviewing,scheduled})=>{
    const codes=Object.values(workers)
    const count=state=>codes.filter(code=>code===state).length
    ctx.fillStyle='#091827'
    ctx.fillRect(0,0,image.width,image.height)
    text('저장 전 · '+(reviewing?'의견 검산':'첫 분석')+(scheduled?' · 예약 실행':''),'#ffe394',60,reviewing?68:84)
    text((reviewing?'검산 중 ':'분석 중 ')+count('RUNNING')+'명','#58ffb8',93,reviewing?174:214)
    text('대기 '+count('WAITING')+'명','#dbe8fb',62,reviewing?255:318)
    text('계산 종료 '+count('RETURNED')+'명','#84c8ff',52,reviewing?330:402)
    text('계산 오류 '+count('ERROR')+'명',count('ERROR')?'#ff8277':'#9bbde2',48,reviewing?404:474)
    if (reviewing) text('검산 제외 '+count('EXCLUDED')+'명','#cf9ff3',48,478)
    map.needsUpdate=true
  }
  return ({seq,phase,speaker,target,closes,speakerState,recordRole,citation,ballot,saved,work,times,receipt,answering,answerRound})=>{
    const assigned=answering?.includes(speaker)
    // Saved receipt, computation and reply assignment can all be present.
    // Reserve distinct lines above the chart; never copy a reply to the texture.
    const lines=[]
    if (receipt) lines.push([(work || assigned?'현재 분석 #'+seq+' · ':'')+'저장된 개인 답변 #'+receipt,'#b7d5ff'])
    if (work) lines.push([times?work+' · '+times.task+' KST':work,'#ffe394'])
    if (assigned) lines.push([speaker+' · 답변 담당 · '+(answerRound || '회차 미확인'),'#ffb7e0'])
    const compact=lines.length>=2, full=lines.length===3
    ctx.fillStyle='#091827'
    ctx.fillRect(0,0,image.width,image.height)
    text('기록 · '+phaseLabel[phase]+'   /   '+recordRole+' · '+speakerState,'#9bbde2',full?34:42,full?36:46)
    text(speaker+(target?' → '+(target==='OWNER'?'사용자':target):''),'#71ffe2',
      full?47:compact?58:72,full?89:compact?111:122)
    text(citation,'#ffdcad',full?32:compact?38:43,full?129:compact?157:180)
    lines.forEach(([label,color],i)=>text(label,color,full?32:36,full?168+38*i:compact?201+43*i:225))
    if (closes?.length===45 && closes.every(v=>Number.isFinite(v) && v>0)) {
      const lo=Math.min(...closes), hi=Math.max(...closes)
      const line=new Path2D()
      for(const [i,v] of closes.entries()) {
        const y=lo===hi?265:325-(compact?60:lines.length?80:118)*(v-lo)/(hi-lo)
        line.lineTo(24+i*720/44,y)
      }
      ctx.strokeStyle='#7bbcff'
      ctx.lineWidth=9
      ctx.lineJoin='round'
      ctx.stroke(line)
      const chart=times?'BTC 5분 차트 '+times.chart+' KST · ':'BTC  5분   '
      text(chart+closes.at(-1).toLocaleString('en-US',{maximumFractionDigits:6}),'#e6f3ff',times?40:48,382)
    }
    text(ballot || '저장된 투표 없음','#ffd69d',41,435)
    text(saved,'#b7d5ff',40,488)
    map.needsUpdate=true
  }
}

export function createResearchOffice(root,{onSelect,onError,workOnly=false}) {
  const renderer=new THREE.WebGLRenderer({antialias:true,powerPreference:'low-power'})
  const canvas=renderer.domElement, gl=renderer.getContext()
  const scene=new THREE.Scene(), camera=new THREE.OrthographicCamera(-10,10,10,-10,.1,100)
  scene.background=new THREE.Color(0x091726)
  scene.add(new THREE.HemisphereLight(0xdff4ff,0x98b0cf,1.72))
  const light=new THREE.DirectionalLight(0xffeedb,2.15)
  light.position.set(-6,14,8)
  scene.add(light)
  camera.position.set(0,23,16)
  camera.lookAt(0,.55,0)
  canvas.setAttribute('aria-hidden','true')
  canvas.style.display='block'
  canvas.style.width=canvas.style.height='100%'
  root.append(canvas)
  const reduced=matchMedia('(prefers-reduced-motion: reduce)')
  const people=new Map()
  const markerPosition=new THREE.Matrix4()
  let fence=null, drawn=null, unbindSelection, pickRevision=0
  // Resize invalidates hit testing, but the last rendered image can remain
  // visible until a later GPU submission. Keep that identity separately.
  let shown=null
  let progress=0, last=0, task=0, current=null, focused=false, stopped=false, paint, lights, markers
  // The desk scrolls independently. Controls above and minutes below it
  // must not compete with an offscreen WebGL animation for the same frame.
  let visible=!window.IntersectionObserver
  const visibility=visible?null:new IntersectionObserver(entries=>{
    if (stopped) return
    visible=entries.at(-1).isIntersecting
    if (visible) {
      last=performance.now()
      schedule()
    } else {
      pickRevision++
      cancelAnimationFrame(task)
      task=0
      if (drawn!==current) canvas.style.opacity='0'
    }
  })
  const observer=new ResizeObserver(resize)
  function dispose() {
    if (stopped) return
    stopped=true
    observer.disconnect()
    visibility?.disconnect()
    canvas.removeEventListener('webglcontextlost',fail)
    unbindSelection?.()
    cancelAnimationFrame(task)
    current=null
    drawn=null
    shown=null
    if (fence && !gl.isContextLost()) gl.deleteSync(fence)
    fence=null
    const resources=new Set()
    scene.traverse(node=>{
      if(node.isInstancedMesh) resources.add(node)
      if(node.geometry) resources.add(node.geometry)
      if(node.material) {
        resources.add(node.material)
        if(node.material.map) resources.add(node.material.map)
      }
    })
    resources.forEach(r=>r.dispose())
    people.clear()
    renderer.dispose()
    if (!renderer.getContext().isContextLost()) renderer.forceContextLoss()
    canvas.remove()
  }
  function fail() {
    if (stopped) return
    dispose()
    onError()
  }
  function invalidateSeats() {
    drawn=null
    pickRevision++
  }
  function pick(event) {
    if (!visible || !current || !drawn || canvas.style.opacity==='0' || stopped || document.hidden ||
        !canvas.isConnected || gl.isContextLost()) return
    // A pending speaker highlight can reuse the last submitted seat positions
    // only at rest. A new projection or changed scene clears drawn altogether.
    if (drawn!==current && progress!==(current.phase==='FINISHED'?0:1)) return
    return pickResearchSeat(people,markers,drawn.answering,camera,canvas.getBoundingClientRect(),event,lights)
  }
  function schedule() {
    if (stopped || !current) return
    // While offscreen, retain the layout but never reveal superseded pixels
    // on re-entry. Ordinary playback can keep its last frame between draws.
    if (!visible) {
      if (drawn!==current) canvas.style.opacity='0'
      return
    }
    if (!task) task=requestAnimationFrame(draw)
  }
  function resize() {
    if (stopped) return
    invalidateSeats()
    const w=root.clientWidth, h=root.clientHeight
    if (!w || !h) return
    const aspect=w/h
    const half=Math.max(focused?5.33:10.54,(focused?4.8:8.92)*aspect)
    camera.left=-half
    camera.right=half
    camera.top=half/aspect
    camera.bottom=-half/aspect
    camera.updateProjectionMatrix()
    renderer.setPixelRatio(Math.min(devicePixelRatio,2,1440/w))
    renderer.setSize(w,h,false)
    schedule()
  }
  function draw(now) {
    task=0
    if (!current || stopped || !visible || document.hidden || !canvas.isConnected) return
    try {
      // Allow at most one unfinished draw. On a slow device the next
      // animation frame uses the latest selection and elapsed time. Never
      // synchronously wait for the GPU on the input or rendering thread.
      if (fence) {
        const status=gl.clientWaitSync(fence,0,0)
        if (status===gl.TIMEOUT_EXPIRED) return schedule()
        gl.deleteSync(fence)
        fence=null
        if (status===gl.WAIT_FAILED) return fail()
      }
      const {phase,speaker,target}=current
      // Movement illustrates a recorded transition. Paused records never
      // advance. A finished session returns to desks, including after reload.
      const goal=workOnly || phase==='FINISHED'?0:1
      const delta=goal-progress
      const elapsed=Math.max(0,now-last)
      const instant=reduced.matches || phase==='PAUSED'
      if (instant) progress=goal
      else if (delta) progress+=Math.sign(delta)*Math.min(Math.abs(delta),elapsed/2350)
      // Time-based easing also settles promptly on low frame rate renderers.
      const blend=instant?1:1-Math.exp(-elapsed/58)
      last=now
      const poses=new Map()
      for (const name of people.keys()) poses.set(name,pose(name,progress,{reverse:delta<0}))
      // Follow the role, not the selected speaker or a fixed desk. A dot
      // denotes assignment only and never changes gaze, travel or activity.
      if (markers) {
        markers.count=current.answering?.length || 0
        markers.visible=markers.count>0
        for (let i=0;i<markers.count;i++) {
          const p=poses.get(current.answering[i])
          markers.setMatrixAt(i,markerPosition.makeTranslation(p.x,2.32-.16*p.seated,p.z))
        }
        if (markers.visible) markers.instanceMatrix.needsUpdate=true
      }
      for (const [name,{person,ring,yaw}] of people) {
        const p=poses.get(name), selected=speaker===name
        // A selected document is not evidence of anyone addressing the room.
        const address=target && poses.get(selected?target:speaker)
        let look=0
        if (address && progress===1) {
          const turn=Math.atan2(address.x-p.x,address.z-p.z)-p.yaw
          look=Math.max(-.78,Math.min(.78,Math.atan2(Math.sin(turn),Math.cos(turn))))
        }
        const eased=yaw+(look-yaw)*blend
        people.get(name).yaw=eased
        if (Math.abs(look-eased)>.015) schedule()
        person.group.position.set(p.x,0,p.z)
        person.group.rotation.y=p.yaw
        person.update(p,eased,selected && !!target)
        ring.position.set(p.x,.023,p.z)
        ring.visible=selected || target===name
        ring.material.color.setHex(selected?(target?active:0x8bbcff):destination)
      }
      renderer.render(scene,camera)
      drawn=current
      shown=current
      if (canvas.style.opacity) canvas.style.opacity=''
      fence=gl.fenceSync(gl.SYNC_GPU_COMMANDS_COMPLETE,0)
      gl.flush()
      if (progress!==goal) schedule()
    } catch {fail()}
  }
  try {
    buildResearchRoom(scene)
    lights=deskLights(scene)
    paint=monitor(scene,workOnly)
    if (!workOnly) {
      markers=new THREE.InstancedMesh(new THREE.SphereGeometry(replyRadius,10,8),
        new THREE.MeshBasicMaterial({color:0xff91d1}),stations.length)
      markers.frustumCulled=false
      markers.visible=false
      scene.add(markers)
    }
    const shape=new THREE.RingGeometry(.51,.59,36)
    for(const [i,{name}] of stations.entries()) {
      const person=createAvatar(THREE,palette[i])
      const ring=new THREE.Mesh(shape,new THREE.MeshBasicMaterial())
      ring.rotation.x=-Math.PI/2
      scene.add(person.group,ring)
      people.set(name,{person,ring,yaw:0})
    }
    canvas.addEventListener('webglcontextlost',fail)
    if (!workOnly) unbindSelection=bindSeatSelection(canvas,pick,onSelect,()=>pickRevision)
    observer.observe(root)
    visibility?.observe(root)
    resize()
  } catch (error) {
    dispose()
    throw error
  }
  return {
    dispose,
    focus(value) {focused=Boolean(value);resize()},
    update(frame) {
      if (stopped) return
      try {
        if (workOnly || frame.workers) {
          validateRoster(Object.keys(frame.workers))
          if (frame.verifying && (frame.reviewing || workOnly)) throw Error()
          if (!Object.values(frame.workers).every(code=>typeof code==='string' && Object.hasOwn(workColors,code) &&
              (code!=='EXCLUDED' || frame.reviewing===true) &&
              (!['UNASSIGNED','UNAVAILABLE'].includes(code) || frame.verifying===true))) throw Error()
        }
        // A watch can expire while the GPU fence still blocks submissions.
        // Never leave its old lights or dots visible. The floor reuses the
        // same immutable rosters across polls and ordinary speaker changes.
        // A newer journal can replace or evict a personal reply while an
        // unrelated speaker is queued. Check the submitted monitor, not
        // the pending selection. Playback alone keeps the same revision.
        // A new commit can pause or finish the meeting without changing
        // the selected speaker. Hide the previous phase and vote tally
        // until the GPU accepts their replacement. Playback alone is local.
        if ((shown && !workOnly && ['seq','frame_id','phase','saved','ballot'].some(k=>shown[k]!==frame[k])) ||
            (shown?.receipt!=null && shown.seatRevision!==frame.seatRevision) ||
            (shown?.workers && shown.workers!==frame.workers) ||
            (shown?.answering?.length && shown.answering!==frame.answering)) {
          canvas.style.opacity='0'
        }
        if (workOnly) {
          // No chair, ballot, price or recorded movement exists yet.
          current={workers:frame.workers,reviewing:frame.reviewing===true,scheduled:frame.scheduled===true}
          lights.update(current.workers)
          paint(current)
          schedule()
          return
        }
        validateRoster(frame.agents.map(a=>a.agent))
        if (!people.has(frame.speaker) || !Object.hasOwn(phaseLabel,frame.phase)) throw Error()
        if (frame.answering!==undefined && (!Array.isArray(frame.answering) ||
            frame.answering.length>people.size || frame.answering.some(name=>!people.has(name)) ||
            new Set(frame.answering).size!==frame.answering.length)) throw Error()
        // A receipt is only a saved sequence after this publication.
        if (frame.receipt!=null && (!Number.isSafeInteger(frame.receipt) || frame.receipt<=frame.seq)) throw Error()
        // Text-only playback and an unchanged authenticated refresh can
        // reuse the same GPU image. Prices are pinned to this frame ID.
        const changedSeats=!current || ['seatRevision','seq','frame_id','phase','round','agents','workers','answering']
          .some(k=>current[k]!==frame[k])
        const repaint=changedSeats || ['speaker','target','speakerState','recordRole','citation','ballot','saved','work','times','receipt','answerRound']
          .some(k=>current[k]!==frame[k])
        const relight=current?.workers!==frame.workers
        if (!repaint) return
        if (changedSeats) invalidateSeats()
        if (!current || current.seq!==frame.seq) progress=0
        current=frame
        if (relight) lights.update(frame.workers)
        paint(frame)
        if (!task) last=performance.now()
        schedule()
      } catch {fail()}
    }
  }
}
