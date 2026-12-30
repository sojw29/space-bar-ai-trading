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
const {assignmentSummary,answerPlan,workState}=await import(moduleURL("research-floor.js"));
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
