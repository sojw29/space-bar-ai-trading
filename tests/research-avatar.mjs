// Three's CPU-side matrices and geometry only. No WebGL context or network.
import {readFileSync} from "node:fs";
import assert from "node:assert/strict";
import {resolve} from "node:path";
import {pathToFileURL} from "node:url";
const threeURL = pathToFileURL(resolve(process.env.THREE_DIR||"web/e2e/node_modules/three","build/three.module.js"));
const THREE = await import(threeURL);

function moduleURL(file) {
  const source = readFileSync(new URL("../web/analysis/"+file, import.meta.url),"utf8");
  return "data:text/javascript;charset=utf-8,"+encodeURIComponent(source);
}
const avatarURL=moduleURL("research-avatar.js"), layoutURL=moduleURL("research-layout.js");
const {createAvatar} = await import(avatarURL);
const {pose, stations, chair, room} = await import(layoutURL);
const avatar = createAvatar(THREE, 0x35c6bd);
const {group, update} = avatar;
assert.ok(group.isGroup);
assert.equal(group.children.length, 2);
const [body, lights] = group.children;
assert.ok(body.isInstancedMesh && lights.isInstancedMesh);
assert.equal(body.count, 23);
assert.equal(lights.count, 3);
assert.equal(body.geometry, lights.geometry);
const positions = body.geometry.attributes.position;
const mat = new THREE.Matrix4(), vertex = new THREE.Vector3();
const point = (mesh, i) => {
  mesh.getMatrixAt(i, mat);
  return new THREE.Vector3().setFromMatrixPosition(mat);
};
const capture = () => group.children.map(m => Array.from(m.instanceMatrix.array));
const active = pose("ATLAS", .414);
group.position.set(1,2,3);
group.rotation.y = .16;
update(active);
assert.deepEqual(group.position.toArray(), [1,2,3]);
assert.equal(group.rotation.y, .16);
const baseline = capture();
const visor = point(body, 1);
const oldColor = lights.material.color.getHex();
update(active, 0, true);
assert.deepEqual(capture(), baseline);
assert.notEqual(lights.material.color.getHex(), oldColor);
update(active, 80);
assert.equal(lights.material.color.getHex(), oldColor);
assert.ok(point(body,1).x > visor.x);
const positive = capture();
update(active, .78);
assert.deepEqual(positive, capture());
update(active, -.78);
assert.ok(point(body,1).x < visor.x);
update(active, -Infinity);
assert.deepEqual(capture(), baseline);
update(pose("ATLAS",.5));
assert.notDeepEqual(capture(), baseline);
assert.notEqual(point(body,13).y, point(body,22).y);
update(active);
assert.deepEqual(capture(), baseline);
update(pose("ATLAS"));
assert.ok(Math.abs(point(body, 4).y - .085 - chair.seatHeight) < 1e-6);
assert.ok(point(body, 13).z > chair.depth/2 && point(body, 22).z > chair.depth/2);

let maxRadius = 0, minY = Infinity, maxY = 0, poses = 0, vertices = 0;
let cushionViolations = 0;
function check(station, progress, reverse) {
  const p = pose(station.name, progress, {reverse});
  const seat = progress <= .5 ? station.home : station.meeting;
  const angle = p.yaw-seat.yaw;
  const sx = (p.x-seat.x)*Math.cos(seat.yaw) - (p.z-seat.z)*Math.sin(seat.yaw);
  const sz = (p.x-seat.x)*Math.sin(seat.yaw) + (p.z-seat.z)*Math.cos(seat.yaw);
  const cos = Math.cos(angle), sin = Math.sin(angle);
  update(p, Math.sin(progress*18), true);
  poses++;
  for (const mesh of group.children) {
    for (let i = 0; i < mesh.count; ++i) {
      mesh.getMatrixAt(i, mat);
      for (let j = 0; j < positions.count; ++j) {
        const {x, y, z} = vertex.fromBufferAttribute(positions,j).applyMatrix4(mat);
        vertices++;
        maxRadius = Math.max(maxRadius, x*x+z*z);
        minY = Math.min(minY, y);
        maxY = Math.max(maxY, y);
        if (y < chair.seatHeight-1e-6 && Math.abs(sx + cos*x + sin*z) <= chair.width/2 &&
            Math.abs(sz - sin*x + cos*z) <= chair.depth/2) cushionViolations++;
      }
    }
  }
}
for (const [i,station] of stations.entries()) {
  const n = i === 0 ? 1024 : 32;
  for (let j = 0; j <= n; ++j) for (const reverse of [false,true]) check(station, j/n, reverse);
}
maxRadius = Math.sqrt(maxRadius);
console.log(JSON.stringify({three:THREE.REVISION, poses,vertices,minY,maxY,maxRadius,cushionViolations}));
assert.ok(maxRadius <= room.personRadius);
assert.ok(maxY <= room.personHeight && minY >= -1e-6);
assert.equal(cushionViolations, 0);

const disposals = new Map();
for(const target of [body,lights,body.geometry,body.material,lights.material]) {
  disposals.set(target,0);
  target.addEventListener("dispose",()=>disposals.set(target,disposals.get(target)+1));
}
avatar.dispose();
avatar.dispose();
assert.deepEqual([...disposals.values()], [1,1,1,1,1]);

// Use the browser's hit test with actual Three camera and instance matrices.
// A seated WHALE's dot is nearer CHART's torso on a narrow screen.
const office=readFileSync(new URL("../web/analysis/research-office.js",import.meta.url),"utf8")
  .replace("/three/three.module.min.js", threeURL.href)
  .replace("./research-layout.js",layoutURL).replace("./research-avatar.js",avatarURL);
const {pickResearchSeat,bindSeatSelection,deskLights,buildResearchRoom}=await import(
  "data:text/javascript;charset=utf-8,"+encodeURIComponent(office));
const {assignmentSummary,answerPlan,workState,workTimes}=await import(moduleURL("research-floor.js"));
const roster=stations.map(s=>s.name);
const dots=new THREE.InstancedMesh(new THREE.SphereGeometry(.15,10,8),new THREE.MeshBasicMaterial(),roster.length);
const scene=new THREE.Scene(), lamps=deskLights(scene), [strip]=scene.children;
const states=["RUNNING","WAITING","RETURNED","ERROR","EXCLUDED"];
const review=workState({action:"review",source:"CSV",close_ms:1800000000000,
  roles:Object.fromEntries(roster.map((name,i)=>[name,states[i%states.length]]))});
const roles=Object.fromEntries(roster.map(n=>[n,n==="CHART"?"RUNNING":"UNASSIGNED"]));
const verify=workState({action:"verify",round_seq:1,source:"CSV",close_ms:1800000000000,roles});
let lightChecks=0;
let checked=0;
for (const [width,zoom,progress] of [[240,false,1],[720,false,1],[720,true,1],[720,false,0],[720,false,.5]]) {
  const rect={left:21,top:75,width,height:width/1.2};
  const half=1.2*(zoom?4.8:8.92);
  const camera=new THREE.OrthographicCamera(-half,half,half/1.2,-half/1.2,.1,100);
  camera.position.set(0,23,16);
  camera.lookAt(0,.55,0);
  camera.updateMatrixWorld();
  const pointer=p=>{
    const {x,y}=p.clone().project(camera);
    return {clientX:Math.round(rect.left+(x+1)*width/2),clientY:Math.round(rect.top+(1-y)*rect.height/2)};
  };
  const people=new Map();
  for (const [i,name] of roster.entries()) {
    const {x,z,seated}=pose(name,progress);
    people.set(name,{person:{group:{position:new THREE.Vector3(x,0,z)}}});
    dots.setMatrixAt(i,mat.makeTranslation(x,2.32-.16*seated,z));
  }
  const pick=p=>pickResearchSeat(people,dots,roster,camera,rect,pointer(p));
  dots.visible=true;
  for (const [i,name] of roster.entries()) {
    assert.equal(pick(point(dots,i)),name);
    assert.equal(pick(people.get(name).person.group.position.clone().setY(.82)),name);
    checked++;
  }
  // Analysis is anchored to desks, even while all 15 reply markers are at
  // the table. Use the actual mesh transforms, including rotated bar ends.
  if (!zoom) {
    const pickDesk=event=>pickResearchSeat(people,dots,roster,camera,rect,event,lamps);
    lamps.update(review.workers);
    for (const [i,name] of roster.entries()) {
      strip.getMatrixAt(i,mat);
      for (const offset of [-.49,0,.49]) {
        const desk=new THREE.Vector3(offset*strip.geometry.parameters.width,0,0).applyMatrix4(mat);
        assert.equal(pickDesk(pointer(desk)),name);
        lightChecks++;
      }
      assert.equal(pickDesk(pointer(point(dots,i))),name);
      assert.equal(pickDesk(pointer(people.get(name).person.group.position.clone().setY(.82))),name);
    }
    lamps.update(verify.workers);
    if (progress===1) {
      for (const [i,name] of roster.entries()) {
        const location=pointer(point(strip,i));
        assert.equal(pickDesk(location),name==="CHART"?"CHART":undefined);
      }
      const canvas=new EventTarget(), selected=[], at=pointer(point(strip,roster.indexOf("CHART")));
      const unbind=bindSeatSelection(canvas,pickDesk,name=>selected.push(name));
      const send=type=>canvas.dispatchEvent(Object.assign(new Event(type),at,
        {pointerId:1,pointerType:"touch",button:0,isPrimary:true,detail:type==="click"?1:0}));
      send("pointerdown"); send("pointerup"); send("click");
      send("pointerdown"); lamps.update(null); send("pointerup"); send("click");
      assert.deepEqual(selected,["CHART"]);
      assert.equal(pickDesk(at),undefined);
      unbind();
    }
    lamps.update(null);
    assert.equal(strip.visible,false);
  }
  dots.visible=false;
  if (progress===1) assert.equal(pick(point(dots,roster.indexOf("WHALE"))),width===240?"CHART":undefined);
  assert.equal(pick(new THREE.Vector3(0,0,0)),undefined);
  if (width===240) {
    const canvas=new EventTarget(), selected=[];
    const spot=pointer(point(dots,roster.indexOf("WHALE")));
    const unbind=bindSeatSelection(canvas,event=>pickResearchSeat(people,dots,roster,camera,rect,event),
      name=>selected.push(name));
    function send(type,overrides={}) {
      canvas.dispatchEvent(Object.assign(new Event(type),spot,{pointerId:8,pointerType:"touch",
        button:0,isPrimary:true,detail:type==="click"?1:0},overrides));
    }
    // Underlying CHART must not replace the WHALE target during either
    // half of the gesture, even if the next frame has finished rendering.
    for (const hideBeforeRelease of [true,false]) {
      dots.visible=true;
      send("pointerdown");
      if (hideBeforeRelease) dots.visible=false;
      send("pointerup");
      dots.visible=false;
      send("click");
    }
    send("pointerdown"); send("pointercancel"); send("pointerup"); send("click");
    send("pointerdown"); send("pointerup",{pointerId:9}); send("click");
    send("pointerdown"); send("pointerup"); send("click",{pointerId:9});
    assert.deepEqual(selected,[]);
    send("pointerdown"); send("pointerup"); send("click");
    dots.visible=true;
    send("pointerdown"); send("pointerup");
    send("click",{pointerType:undefined,pointerId:undefined}); // MouseEvent after a touch
    send("click",{detail:0,pointerType:"",pointerId:-1});
    send("pointerdown"); unbind(); send("pointerup"); send("click");
    send("click",{detail:0,pointerType:"",pointerId:-1});
    assert.deepEqual(selected,["CHART","WHALE","WHALE"]);
    console.log("WHALE → CHART held pointer, cancellation, touch click and cleanup checked");
  }
}

// Drive the real room's frame loop and Three camera on the CPU. The fake
// renderer below only records submissions and lets a fence stay pending.
// A pending camera or offscreen selection must never accept a seat click.
{
  const canvas=Object.assign(new EventTarget(),{style:{},isConnected:true,
    setAttribute(){},remove(){this.isConnected=false;},
    getBoundingClientRect:()=>({left:0,top:0,width:600,height:500})});
  const frames=new Map(), submitted=[], activity=[], selected=[], labels=[], motion={matches:true};
  let blocked=false, camera, intersection, id=0, clock=0, rendered, chart;
  const gl={TIMEOUT_EXPIRED:1,WAIT_FAILED:2,clientWaitSync:()=>blocked?1:0,
    isContextLost:()=>false,deleteSync(){},fenceSync:()=>({}),flush(){}};
  function makeRenderer() {
    return {domElement:canvas,getContext:()=>gl,setSize(){},setPixelRatio(){},
      dispose(){},forceContextLoss(){},render(scene,view){
        camera=view;
        view.updateMatrixWorld();
        scene.updateMatrixWorld();
        rendered=scene;
        submitted.push(labels.slice());
        const visible=scene.children.filter(m=>m.visible && m.isInstancedMesh);
        activity.push({
          dots:visible.find(m=>m.geometry.type==="SphereGeometry")?.count || 0,
          desks:visible.some(m=>m.geometry.parameters.width===1.32)
        });
      }};
  }
  const test={makeRenderer,devicePixelRatio:1,performance:{now:()=>clock},
    Path2D:class {
      points=[];
      lineTo(x,y){this.points.push([x,y]);}
    },
    document:{hidden:false,createElement:()=>({getContext:()=>({
      fillRect(){labels.length=0;chart=null;},fillText(t){labels.push(t);},
      stroke(path){chart=path.points;}
    })})},
    matchMedia:()=>motion,window:{IntersectionObserver:true},
    IntersectionObserver:class {
      constructor(cb){intersection=on=>cb([{isIntersecting:on}]);}
      observe(){} disconnect(){}
    },
    ResizeObserver:class {observe(){} disconnect(){}},
    requestAnimationFrame(cb){frames.set(++id,cb);return id;},
    cancelAnimationFrame(n){frames.delete(n);}
  };
  function draw() {
    assert.equal(frames.size,1);
    const [[key,cb]]=frames;
    frames.delete(key);
    cb(clock+=16);
  }
  function tap(name,progress=1,afterPress) {
    const {x,z}=pose(name,progress);
    for(const type of ["pointerdown","pointerup","click"]) {
      const p=new THREE.Vector3(x,.82,z).project(camera);
      assert.ok(Math.abs(p.x)<1 && Math.abs(p.y)<1);
      canvas.dispatchEvent(Object.assign(new Event(type),{pointerId:1,pointerType:"touch",
        isPrimary:true,button:0,detail:type==="click"?1:0,clientX:(1+p.x)*300,clientY:(1-p.y)*250}));
      if (type==="pointerdown") afterPress?.();
    }
  }
  // Inject the platform boundary into this module only.
  const platform="const {"+Object.keys(test).join(",")+"}=globalThis.researchTest;\n";
  globalThis.researchTest=test;
  const {createResearchOffice}=await import("data:text/javascript;charset=utf-8,"+
    encodeURIComponent(platform+office.replace("new THREE.WebGLRenderer(","makeRenderer(")));
  delete globalThis.researchTest;
  let replay;
  const roomView=createResearchOffice({append(){},clientWidth:600,clientHeight:500},
    {onSelect:name=>{
      selected.push(name);
      if (replay) roomView.update({...replay,speaker:name,citation:"참조 "+name});
    },onError:()=>assert.fail("frame loop")});
  const recording={seq:1,phase:"PAUSED",agents:roster.map(agent=>({agent})),answering:[]};
  roomView.update({...recording,speaker:"ATLAS"});
  intersection(true);
  draw();
  tap("ATLAS");
  assert.deepEqual(selected.splice(0),["ATLAS"]);
  intersection(false);
  for(const speaker of ["QUANT","MEMORY","CHART"]) roomView.update({...recording,speaker});
  assert.equal(frames.size,0);
  assert.equal(submitted.length,1);
  intersection(true);
  blocked=true;
  draw();
  tap("ATLAS");
  assert.deepEqual(selected,[],"stale recording accepted a click on return");
  assert.equal(canvas.style.opacity,"0");
  blocked=false;
  draw();
  assert.ok(submitted.length===2 && submitted.at(-1).includes("CHART"));
  assert.notEqual(canvas.style.opacity,"0");
  tap("CHART");
  assert.deepEqual(selected.splice(0),["CHART"]);
  roomView.focus(true);
  blocked=true;
  draw();
  tap("WHALE");
  assert.deepEqual(selected,[],"new projection accepted before the camera rendered");
  blocked=false;
  draw();
  tap("WHALE");
  assert.deepEqual(selected.splice(0),["WHALE"]);
  roomView.update({...recording,speaker:"WHALE"});
  assert.notEqual(canvas.style.opacity,"0","ordinary visible selections must not flicker");
  draw();
  // A click changes the selected record synchronously. The second tap
  // must still hit its drawn chair while the GPU holds the first update.
  replay={...recording,phase:"REVIEWED",frame_id:"a".repeat(64),round:1,seatRevision:1};
  roomView.update({...replay,speaker:"ATLAS",citation:"참조 ATLAS"});
  draw();
  const before=submitted.length;
  blocked=true;
  tap("CHART");
  draw();
  tap("WHALE");
  assert.equal(submitted.length,before);
  assert.deepEqual(selected.splice(0),["CHART","WHALE"],"stable seated replay lost the second tap");
  blocked=false;
  draw();
  assert.ok(submitted.at(-1).includes("WHALE"));
  const seated={...replay,speaker:"WHALE",citation:"참조 WHALE"};
  replay=null;
  const work={workers:verify.workers,work:"CHART 재계산 중",verifying:true};
  const reply={answering:["CHART","MEMORY"],answerRound:"현재 분석 #1"};
  for (const change of [{seq:2},{round:2},{frame_id:"b".repeat(64)},{phase:"PAUSED"},
      {seatRevision:2},{agents:seated.agents.slice()},work,reply]) {
    blocked=true;
    roomView.update({...seated,...change});
    draw();
    tap("WHALE");
    assert.deepEqual(selected,[],"old seat accepted after change to "+Object.keys(change));
    blocked=false;
    roomView.update(seated);
    draw();
  }
  // The role can match on both sides of a redraw without being the same
  // gesture. Reproject WHALE after the camera moves to keep both hits real.
  tap("WHALE",1,()=>{roomView.update({...seated,seq:2,round:2});draw();});
  assert.deepEqual(selected,[],"press survived a new round");
  roomView.update(seated);
  draw();
  tap("WHALE",1,()=>{roomView.focus(false);draw();});
  assert.deepEqual(selected,[],"press survived a camera change");
  roomView.focus(true);
  draw();
  // The same chairs no longer have the same projection during a zoom.
  roomView.focus(false);
  blocked=true;
  roomView.update({...seated,speaker:"CHART"});
  draw();
  tap("WHALE");
  assert.deepEqual(selected,[],"pending zoom accepted a speaker change");
  blocked=false;
  draw();
  // At half travel, the exact point hit before a speaker change must
  // not transfer to the newer selection until its pose is submitted.
  motion.matches=false;
  const moving={...seated,seq:2,round:2};
  roomView.update(moving);
  clock+=2350/2-16;
  draw();
  tap("WHALE",.5);
  assert.deepEqual(selected.splice(0),["WHALE"]);
  blocked=true;
  roomView.update({...moving,speaker:"CHART"});
  draw();
  tap("WHALE",.5);
  assert.deepEqual(selected,[],"speaker change during travel accepted an old pose");
  blocked=false;
  motion.matches=true;
  console.log("Delayed draw: seated CHART → WHALE taps accepted; changed frame, work, reply, zoom and travel refused");
  // A watch may lose a reply, a computation, or both while a valid
  // recording remains selected. Its saved receipt is independent of them.
  roomView.focus(false);
  const saved={...recording,phase:"REVIEWED",speaker:"CHART",receipt:9};
  // Another tab replaces the selected analyst's personal answer, then
  // older answers leave the history window. Neither changes live rosters.
  roomView.update({...saved,seatRevision:3});
  draw();
  for (const [seatRevision,previous,receipt] of [[4,9,10],[5,10,null]]) {
    const prior=submitted.length;
    assert.ok(submitted.at(-1).includes("저장된 개인 답변 #"+previous));
    blocked=true;
    if (!receipt) {
      // The last submission still shows CHART, even though the pending
      // selection has no receipt. A speaker change alone must not flicker.
      roomView.update({...saved,seatRevision:4,speaker:"MEMORY",receipt:null});
      draw();
      assert.notEqual(canvas.style.opacity,"0");
    }
    roomView.update({...saved,seatRevision,receipt});
    draw();
    assert.equal(submitted.length,prior);
    assert.equal(canvas.style.opacity,"0","stale personal receipt visible on a busy GPU");
    tap("CHART");
    assert.deepEqual(selected,[]);
    blocked=false;
    draw();
    assert.notEqual(canvas.style.opacity,"0");
    assert.deepEqual(submitted.at(-1).filter(t=>t?.includes("개인 답변")),receipt?["저장된 개인 답변 #"+receipt]:[]);
  }
  console.log("Delayed draw: replaced and evicted answers hidden until the next submission");
  for (const [next,dots,desks] of [[work,0,true],[reply,2,false],[{},0,false]]) {
    roomView.update({...saved,...work,...reply});
    draw();
    assert.deepEqual(activity.at(-1),{dots:2,desks:true});
    const prior=submitted.length;
    blocked=true;
    roomView.update({...saved,...work,...reply,speaker:"MEMORY",receipt:null});
    draw();
    assert.notEqual(canvas.style.opacity,"0","same rosters can remain visible while selecting a record");
    roomView.update({...saved,...next});
    draw();
    assert.equal(submitted.length,prior);
    assert.equal(canvas.style.opacity,"0","expired live indicators outlived the watch on a busy GPU");
    tap("CHART");
    assert.deepEqual(selected,[]);
    blocked=false;
    draw();
    assert.notEqual(canvas.style.opacity,"0");
    assert.deepEqual(activity.at(-1),{dots,desks});
    const screen=submitted.at(-1).join(" ");
    assert.ok(screen.includes("저장된 개인 답변 #9"));
    assert.equal(screen.includes("답변 담당"),!!dots);
    assert.equal(screen.includes("재계산 중"),desks);
    tap("CHART");
    assert.deepEqual(selected.splice(0),["CHART"]);
  }
  console.log("Delayed draw: expired replies, desk lights and joint expiry hidden; saved receipt preserved");
  // A newly saved consultation can keep the same recorded speaker and
  // phase. Suppress the old monitor until the replacement is submitted.
  const consultation={...recording,phase:"REVIEWED",speaker:"CHART",saved:"최근 저장 #5 · 사용자 질문에 CHART 답변"};
  roomView.update(consultation);
  draw();
  blocked=true;
  const updated={...consultation,saved:"최근 저장 #6 · 사용자 질문에 CHART 답변"};
  roomView.update(updated);
  draw();
  assert.equal(canvas.style.opacity,"0","old consultation visible while the new save is pending");
  tap("CHART");
  assert.deepEqual(selected,[]);
  blocked=false;
  draw();
  assert.ok(submitted.at(-1).includes(updated.saved));
  assert.notEqual(canvas.style.opacity,"0");
  // A new choice during a delayed animation must not restart its clock.
  // A resize discards hit-test positions but the previous pixels can remain.
  motion.matches=false;
  roomView.focus(false);
  blocked=true;
  roomView.update({...recording,phase:"FINISHED",speaker:"ATLAS"});
  draw();
  clock+=2450;
  roomView.update({...recording,phase:"FINISHED",speaker:"MEMORY"});
  assert.equal(canvas.style.opacity,"0","resizing exposed the old meeting while FINISHED was pending");
  blocked=false;
  draw();
  assert.notEqual(canvas.style.opacity,"0");
  assert.ok(submitted.at(-1).includes("MEMORY"));
  assert.equal(frames.size,0,"selection reset the return to desks");
  tap("MEMORY",0);
  assert.deepEqual(selected.splice(0),["MEMORY"]);
  roomView.dispose();
  assert.equal(frames.size,0);
  console.log("CPU frame loop: hidden selections, pending zoom, animation clock and post-render touch OK");

  // Before the first publication the desk-only monitor has no recorded
  // speaker or chart. Keep the origin across a scheduler's two phases and
  // drop it on an otherwise identical manual watch.
  const live=createResearchOffice({append(node){node.isConnected=true;},clientWidth:600,clientHeight:500},
    {workOnly:true,onError:()=>assert.fail("live monitor")});
  intersection(true);
  for (const [action,title] of [["research","첫 분석"],["review","의견 검산"]]) {
    const info={action,source:"BYBIT",close_ms:1800000000000,roles:Object.fromEntries(
      roster.map(name=>[name,name==="CHART"?"RUNNING":"WAITING"]))};
    for (const scheduled of action==="research"?[false,true]:[true,false]) {
      const state=workState(scheduled?{...info,scheduled:true}:info);
      live.update(state);
      draw();
      assert.equal(submitted.at(-1)[0],"저장 전 · "+title+(scheduled?" · 예약 실행":""));
      assert.equal(submitted.at(-1)[1],action==="research"?"분석 중 1명":"검산 중 1명");
      assert.equal(assignmentSummary(state,null).calculation.includes("예약 실행"),scheduled);
    }
  }
  live.dispose();
  assert.equal(frames.size,0);
  console.log("CPU live monitor: scheduled first round, review and manual return OK");

  // Exercise the actual scene across compatible publications and watches.
  // The schedule needs a closed room. A pause still permits questions and
  // verification of earlier rounds. A revision needs a reviewed proposal.
  motion.matches=true;
  const view=createResearchOffice({append(node){node.isConnected=true;},clientWidth:600,clientHeight:500},
    {onSelect:()=>assert.fail("unexpected selection"),onError:()=>assert.fail("combined room")});
  intersection(true);
  const close=Date.UTC(2027,0,1,3), source="BYBIT";
  const rounds=[12,4,1].map(seq=>({seq,remaining:1}));
  const phases={PUBLISHED:"의견 제출",PAUSED:"정지",REVIEWED:"검토 완료",FINISHED:"종료"};
  const minutes={PUBLISHED:"#12 · 최초 서면 의견",PAUSED:"#14 · 회의 일시정지",
    REVIEWED:"#14 · 상호 검토 · 발언 4건",FINISHED:"#14 · 회의 종료"};
  const colors={WAITING:0x72859e,RUNNING:0x58ffb8,RETURNED:0x84c8ff,ERROR:0xff8277,
    EXCLUDED:0xcf9ff3,UNASSIGNED:0x374b64,UNAVAILABLE:0xffc075};
  const color=new THREE.Color();
  const prices=Array.from({length:45},(_,i)=>60000+i);
  const group=(round_seq,...roles)=>({round_seq,roles});
  const assignments=[[],[group(4,"MEMORY")],[group(4,"CHART")],
    [group(1,"CHART"),group(4,"CHART","MEMORY")],
    [group(12,"CHART")],[group(4,"CHART"),group(12,"CHART","MEMORY")]];
  let combinations=0, resets=0, seatRevision=0;
  function paint(frame,state,plan) {
    const answering=plan?.names || [];
    const answerRound=plan?.labels.CHART;
    const status=state?.workers.CHART;
    const label=status==="UNASSIGNED" && answerRound?"재계산 대상 아님":state?.labels[status];
    const work=state?"저장 전 · "+state.title+" · CHART "+label:"";
    const times=workTimes(state,frame);
    view.update({...frame,seatRevision:++seatRevision,work,times,answering,answerRound,
      workers:state?.workers,reviewing:state?.reviewing,verifying:state?.verifying});
    draw();
    assert.notEqual(canvas.style.opacity,"0");
    const desks=rendered.children.find(m=>m.isInstancedMesh && m.geometry.parameters.width===1.32);
    const dots=rendered.children.find(m=>m.isInstancedMesh && m.geometry.type==="SphereGeometry");
    const people=rendered.children.filter(m=>m.isGroup);
    assert.equal(desks.visible,!!state);
    assert.equal(dots.visible,!!answering.length);
    assert.equal(dots.count,answering.length);
    for (const [i,name] of roster.entries()) {
      const {x,z}=frame.phase==="FINISHED"?stations[i].home:stations[i].meeting;
      const position=new THREE.Vector3(x,0,z);
      assert.ok(people[i].position.distanceTo(position)<1e-6);
      if (state) {
        desks.getColorAt(i,color);
        assert.equal(color.getHex(),colors[state.workers[name]],name);
      }
      if (answering.includes(name))
        assert.ok(point(dots,answering.indexOf(name)).distanceTo(position.setY(2.16))<1e-5,name);
    }
    // Only the selected analyst's answer belongs on the monitor. Neither
    // its subject nor a different computation close may replace the chart.
    const expected=["기록 · "+phases[frame.phase]+"   /   서면 의견 · "+frame.speakerState,"CHART",frame.citation];
    if (frame.receipt) expected.push((work || answerRound?"현재 분석 #12 · ":"")+"저장된 개인 답변 #13");
    if (work) expected.push(work+" · "+times.task+" KST");
    if (answerRound) expected.push("CHART · 답변 담당 · "+answerRound);
    expected.push(work?"BTC 5분 차트 12:00 KST · 60,044":"BTC  5분   60,044",
      frame.ballot || "저장된 투표 없음",frame.saved);
    assert.deepEqual(submitted.at(-1),expected);
    assert.equal(chart.length,45);
    assert.deepEqual(chart[0],[24,325]);
    assert.equal(chart.at(-1)[0],744);
    assert.ok(chart.at(-1)[1]<325);
  }
  for (const phase of Object.keys(phases)) {
    const workCases=[null];
    function include(action,slot,title,scheduled=false) {
      const verifying=action==="verify", reviewing=action==="review";
      const statuses=verifying?[...states.slice(0,4),"UNAVAILABLE","UNASSIGNED"]:reviewing?states:states.slice(0,4);
      for (const code of statuses) {
        // The verification gate accepts a person or a real department.
        const members=code==="UNASSIGNED"?["ATLAS","MEMORY","SECRETARY"]:
          ["NOVA","CHART","WHALE","PULSE","FLOW","HUNTER"];
        const roles=Object.fromEntries(roster.map(name=>[name,name==="CHART"?code:
          verifying && !members.includes(name)?"UNASSIGNED":"WAITING"]));
        const state=workState({action,roles,source,close_ms:close+slot*300000,
          ...(scheduled?{scheduled:true}:{}),...(verifying?{round_seq:slot?4:12}:{})});
        assert.equal(state.title,title+(scheduled?" · 예약 실행":""));
        assert.equal(workTimes(state,{seq:12,source,close_ms:close}).task,["11:55","12:00","12:05"][slot+1]);
        workCases.push(state);
      }
    }
    include("verify",-1,"독립 재계산 · 분석 #4");
    if (phase!=="PAUSED") {
      include("verify",0,"독립 재계산 · 분석 #12");
      include("research",1,"새 분석");
    }
    if (phase==="PUBLISHED") include("review",0,"의견 검산");
    if (phase==="REVIEWED") include("revise",1,"재분석");
    if (phase==="FINISHED") {
      include("research",1,"새 분석",true);
      include("review",1,"의견 검산",true);
    }
    for (const groups of assignments) {
      if (phase==="PAUSED" && groups.some(g=>g.round_seq===12)) continue;
      const names=roster.filter(n=>groups.some(g=>g.roles.includes(n)));
      const plan=answerPlan(names,groups,rounds);
      assert.deepEqual(plan?.names || [],names);
      const subjects=groups.filter(g=>g.roles.includes("CHART")).reverse()
        .map(g=>(g.round_seq===12?"현재":"이전")+" 분석 #"+g.round_seq);
      assert.equal(plan?.labels.CHART,subjects.join(", ") || undefined);
      for (const state of workCases) for (const receipt of [null,13]) {
        const failed=state?.close==="2027-01-01 12:00:00 KST" && ["EXCLUDED","UNAVAILABLE"].includes(state.workers.CHART);
        const frame={...recording,seq:12,source,close_ms:close,closes:prices,phase,speaker:"CHART",receipt,
          speakerState:failed?"분석 오류":"관측 완료",recordRole:"서면 의견",
          citation:failed?"참조 CHART · 계산 실패 · 투표 제외":"참조 CHART · 관측 완료",
          ballot:phase==="REVIEWED"?"상승 3 · 하락 1 · 관망 10 · 집계 제외 1":"",
          saved:"최근 저장 "+minutes[phase]};
        paint(frame,state,plan);
        combinations++;
        if (state || plan) {
          paint(frame,null,null);
          resets++;
        }
      }
    }
  }
  view.dispose();
  assert.equal(frames.size,0);
  assert.equal(combinations,(22+21+26)*6*2 + 7*4*2);
  assert.equal(resets,combinations-8); // No lamps or dots to remove in two cases per phase.
  console.log("CPU room combinations:",{combinations,resets});
}

// At the turn into the meeting chairs a reply dot can project over a
// neighbour's lower leg. Check the actual surface (including furniture)
// rather than assuming that every pixel near a dot is part of that dot.
{
  buildResearchRoom(scene);
  scene.add(dots);
  dots.visible=true;
  lamps.update(review.workers);
  const people=new Map(roster.map(name=>{
    const person=createAvatar(THREE,0x35c6bd);
    scene.add(person.group);
    return [name,{person}];
  }));
  const camera=new THREE.OrthographicCamera(-10.704,10.704,8.92,-8.92,.1,100);
  camera.position.set(0,23,16);
  camera.lookAt(0,.55,0);
  camera.updateMatrixWorld();
  const cast=new THREE.Raycaster();
  let bodies=0, replies=0;
  for (const step of [42,48,52,54]) {
    for (const [i,name] of roster.entries()) {
      const {person}=people.get(name), p=pose(name,step/64);
      person.update(p);
      person.group.position.set(p.x,0,p.z);
      person.group.rotation.y=p.yaw;
      dots.setMatrixAt(i,mat.makeTranslation(p.x,2.32-.16*p.seated,p.z));
    }
    scene.updateMatrixWorld();
    dots.computeBoundingSphere();
    for (const width of [240,360,720]) {
      const height=width/1.2, rect={left:0,top:0,width,height};
      for (const name of ["AUDITOR","WHALE","NOVA"]) {
        const [shell]=people.get(name).person.group.children;
        for (const part of [12,13,21,22]) {
          const p=point(shell,part).applyMatrix4(shell.matrixWorld).project(camera);
          const clientX=Math.round((1+p.x)*width/2), clientY=Math.round((1-p.y)*height/2);
          cast.setFromCamera({x:2*clientX/width-1,y:1-2*clientY/height},camera);
          const front=cast.intersectObjects(scene.children,true)[0];
          if (front?.object!==shell && front?.object!==dots) continue;
          const expected=front.object===shell ? name : roster[front.instanceId];
          if (front.object===shell) bodies++;
          else replies++;
          assert.equal(pickResearchSeat(people,dots,roster,camera,rect,{clientX,clientY},lamps),
            expected,`${width}px, step ${step}/64, ${name} part ${part}`);
        }
      }
    }
  }
  assert.ok(bodies>0 && replies>0);
  console.log("Concurrent foreground targets checked:",{bodies,replies});
  for (const {person} of people.values()) person.dispose();
  scene.clear();
}
dots.dispose();
dots.geometry.dispose();
dots.material.dispose();
strip.dispose();
strip.geometry.dispose();
strip.material.dispose();
console.log("Projected response dots and body targets checked:",checked);
console.log("Active desk bar projections with 15 concurrent reply dots checked:",lightChecks);

// A zoomed table cannot show the desk lights or all markers after a meeting.
// Ensure the compact alternative covers even roles outside the camera and
// never assigns old replies to the currently selected recording.
const rounds=Array.from({length:12},(_,i)=>({seq:12-i,remaining:1}));
const mixed=assignmentSummary(verify,answerPlan(["MEMORY"],[{round_seq:12,roles:["MEMORY"]}],rounds));
assert.equal(mixed.calculation,"독립 재계산 · 분석 #1 · CHART 재계산 중");
assert.equal(mixed.replies,"답변 · 현재 분석 #12 · 담당 MEMORY");
assert.deepEqual(assignmentSummary(),{calculation:"",replies:"",more:""});
for (let mask=1;mask<1<<roster.length;mask++) {
  const members=roster.filter((_,i)=>mask&(1<<i));
  const plan=answerPlan(members,[{round_seq:12,roles:members}],rounds);
  const view=assignmentSummary(null,plan);
  assert.equal(view.more || view.replies,"답변 · 현재 분석 #12 · 담당 "+members.join(", "));
  assert.ok(view.replies.length<=56);
}
for (let mask=1;mask<1<<rounds.length;mask++) {
  const active=rounds.filter((_,i)=>mask&(1<<i)).map(r=>r.seq);
  const groups=active.map(round_seq=>({round_seq,roles:["CHART"]})).reverse();
  const view=assignmentSummary(verify,answerPlan(["CHART"],groups,rounds));
  const scopes=active.map(seq=>(seq===12?"현재":"이전")+" 분석 #"+seq+" · 담당 CHART");
  assert.equal(view.more || view.replies,"답변 · "+scopes.join(" / "));
  assert.equal(view.calculation,mixed.calculation);
}
console.log("Zoom assignment labels: 32767 single-round rosters and 4095 CHART round sets checked");
