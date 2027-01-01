// Run with node tests/research-layout.mjs. Load the browser ES module even in
// workspaces without package.json or a Node default module type.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
const source = readFileSync(new URL("../web/analysis/research-layout.js", import.meta.url), "utf8");
const {names, room, chair, stations, validateRoster, pose} =
  await import("data:text/javascript;charset=utf-8," + encodeURIComponent(source));

const roles = ["ATLAS", "NOVA", "CHART", "WHALE", "PULSE", "QUANT", "FLOW", "HUNTER",
               "STRATEGY", "SHIELD", "DEVIL", "EXECUTOR", "AUDITOR", "MEMORY", "SECRETARY"];
assert.deepEqual(names, roles);
assert.deepEqual(stations.map(s => s.name), roles);
assert.equal(new Set(stations.map(s => s.zone)).size, 8);
assert.equal(validateRoster([...roles].reverse()), true);
// The room still seats every writer. Only a linked agenda or a stored
// exchange changes the accompanying role, never the vote or turn index.
{
  const floor=readFileSync(new URL("../web/analysis/research-floor.js", import.meta.url),"utf8");
  const {participation,workState,workTimes,answerRoles,answerPlan}=await import("data:text/javascript;charset=utf-8,"+encodeURIComponent(floor));
  // An assignment is a set of role names, never a pending question, work
  // result, saved receipt or an extra speech. Discard malformed sets whole.
  const pendingAnswers=["CHART","MEMORY"];
  const assigned=answerRoles(pendingAnswers);
  pendingAnswers.pop();
  assert.ok(Object.isFrozen(assigned));
  assert.deepEqual(assigned,["CHART","MEMORY"]);
  assert.deepEqual(answerRoles(roles),roles);
  assert.deepEqual(answerRoles(["SECRETARY"]),["SECRETARY"]);
  const rounds=[{seq:7,remaining:3},{seq:2,remaining:1},{seq:1,remaining:0}];
  const old={round_seq:2,roles:["CHART"]}, active={round_seq:7,roles:["CHART","MEMORY"]};
  const plan=answerPlan(assigned,[old,active],rounds);
  assert.deepEqual(plan.names,assigned);
  assert.equal(plan.labels.CHART,"현재 분석 #7, 이전 분석 #2");
  assert.equal(plan.labels.MEMORY,"현재 분석 #7");
  assert.equal(answerPlan(assigned,[active],[{seq:7,remaining:0}]).labels.CHART,"현재 분석 #7");
  assert.ok(Object.isFrozen(plan) && Object.isFrozen(plan.labels));
  assert.equal(answerPlan(assigned,undefined,rounds).labels.CHART,"회차 미확인");
  for (const bad of [[],null,[old],[old,old,active],[active,old],[{...active,round_seq:1}],
                     [{...active,round_seq:9}],[{...old,question:"private"},active],
                     [old,{...active,roles:["MEMORY","CHART"]}],[{...old,roles:["ATLAS"]},active]]) {
    assert.equal(answerPlan(assigned,bad,rounds),null);
  }
  for (const invalid of [[],undefined,null,"CHART",["ATLAS","OWNER"],["CHART","CHART"],
                         ["MEMORY","CHART"],[...roles,"FLOW"],["ATLAS",,"MEMORY"],[{agent:"ATLAS"}]]) {
    assert.deepEqual(answerRoles(invalid),[]);
  }
  // A scheduled first round can enter review without an intervening journal
  // change. Identical worker codes still describe different calculations.
  const workers=Object.freeze(Object.fromEntries(roles.map((name,i)=>
    [name,["RUNNING","RETURNED","ERROR","EXCLUDED"][i] ?? "WAITING"])));
  const review={action:"review",source:"BYBIT",close_ms:1798596000000,roles:workers};
  const pending=workState({...review,answer:"not_a_worker_receipt"});
  assert.equal(pending.counts,"대기 11 · 검산 중 1 · 계산 종료 1 · 계산 오류 1 · 검산 제외 1");
  assert.equal(pending.labels.EXCLUDED,"검산 제외");
  assert.match(pending.text,/저장 전 · 의견 검산/);
  assert.ok(!JSON.stringify(pending).includes("not_a_worker_receipt"));
  // The selected replay and a fresh watch may share all 15 worker states
  // without sharing a candle. Use KST even in a non-Korean browser zone.
  const recording=Object.freeze({seq:1,source:"BYBIT",close_ms:Date.UTC(2025,0,1,12)});
  const compare=(close_ms,options={})=>workTimes(workState({...review,close_ms,...options}),recording);
  const job=compare(recording.close_ms+45*60000);
  assert.equal(job.summary,"업무 21:45 · 기록 #1 21:00 KST");
  assert.equal(job.current,"업무 기준 · BYBIT · 2025-01-01 21:45:00 KST 마감");
  assert.equal(job.recording,"열어 둔 기록 · 분석 #1 · BYBIT · 2025-01-01 21:00:00 KST 마감");
  // Appending to one recording cannot change its three time-label keys.
  // A fresh publication, even with an identical candle, gets its own number.
  const unchanged=workState({...review,close_ms:recording.close_ms+45*60000});
  assert.deepEqual(workTimes(unchanged,{...recording,phase:"FINISHED",entries:[{seq:3}]}),job);
  assert.equal(workTimes(unchanged,{...recording,seq:5}).summary,"업무 21:45 · 기록 #5 21:00 KST");
  assert.equal(workTimes(unchanged,{...recording,seq:5,close_ms:recording.close_ms+45*60000}).summary,
    "업무 21:45 · 기록 #5 21:45 KST");
  assert.equal(compare(recording.close_ms).summary,"업무 21:00 · 기록 #1 21:00 KST");
  assert.equal(compare(Date.UTC(2025,0,1,15)).summary,"업무 01-02 00:00 · 기록 #1 01-01 21:00 KST");
  assert.equal(compare(Date.UTC(2024,11,31,14,55),{source:"CSV"}).summary,
    "업무 CSV 2024-12-31 23:55 · 기록 #1 BYBIT 2025-01-01 21:00 KST");
  assert.equal(workTimes(null,recording),null);
  console.log("Independent KST work and saved chart times: same close, new slot, midnight, year and source OK");
  const ordinary={...workers,WHALE:"WAITING"};
  const recheck=workState({...review,roles:ordinary});
  assert.equal(recheck.labels.RUNNING,"검산 중");
  // A scheduled and manual calculation can cover the exact same candle
  // and worker roster. Only the watch signal can distinguish their origin.
  for (const [action,title] of [["research","새 분석"],["review","의견 검산"]]) {
    const info={...review,action,roles:ordinary};
    const manual=workState(info), scheduled=workState({...info,scheduled:true});
    assert.equal(manual.scheduled,false);
    assert.equal(manual.title,title);
    assert.equal(scheduled.scheduled,true);
    assert.equal(scheduled.title,title+" · 예약 실행");
    assert.ok(scheduled.text.startsWith("저장 전 · "+scheduled.title+" · BYBIT"));
    assert.notEqual(scheduled.key,manual.key);
    assert.deepEqual(scheduled.workers,manual.workers);
    assert.deepEqual(workTimes(scheduled,recording),workTimes(manual,recording));
    assert.equal(workState({...info,source:"CSV",scheduled:true}),null);
    for (const scheduled of [false,null,1,"true",undefined]) {
      assert.equal(workState({...info,scheduled}),null);
    }
  }
  for (const action of ["verify","revise"]) {
    const info={...review,action,roles:ordinary,round_seq:1};
    assert.ok(workState(info));
    assert.equal(workState({...info,scheduled:true}),null);
  }
  console.log("Scheduled work: explicit Bybit research/review origin and unchanged chart times OK");
  for (const action of ["research","revise"]) {
    assert.equal(workState({...review,action}),null);
    const analysis=workState({...review,action,roles:ordinary});
    assert.equal(analysis.labels.RUNNING,"분석 중");
    assert.equal(analysis.labels.EXCLUDED,undefined);
    assert.notEqual(analysis.key,recheck.key);
  }
  for (const invalid of [{...workers,QUANT:"VOTED"},{...workers,OWNER:"EXCLUDED"},
                          {...workers,QUANT:["RUNNING"]},Object.fromEntries(Object.entries(workers).slice(1))]) {
    assert.equal(workState({...review,roles:invalid}),null);
  }
  assert.equal(workState({...review,action:"vote"}),null);
  const agents=roles.map((agent,i)=>Object.freeze({agent,reference:i.toString(16).repeat(64),
    verifiable:agent!=="WHALE",vote:agent==="CHART"?"LONG":null}));
  const written=agents.map(({agent,reference})=>({entry:{kind:"RESEARCH"},turn:{speaker:agent,reference}}));
  const make=(agent,status="READY")=>({agent,status,reference:agents[roles.indexOf(agent)].reference});
  const agenda=[make("ATLAS"),make("CHART","PARTIAL"),make("WHALE"),make("MEMORY","INSUFFICIENT")];
  const blank=participation(agents,written);
  assert.deepEqual(blank.seats,roles.map(()=>"WRITTEN"));
  const before=participation(agents,written,agenda);
  assert.equal(before.reports,2);
  assert.equal(before.dialogue,0);
  assert.equal(before.seats[2],"AGENDA");
  const steps=written.concat(
    {entry:{kind:"CONSULT"},turn:{speaker:"CHART",target:"OWNER",reference:agents[2].reference}},
    {entry:{kind:"REVIEW"},turn:{speaker:"DEVIL",target:"CHART",reference:agents[2].reference},action:"질문"},
    {entry:{kind:"REVIEW"},turn:{speaker:"CHART",target:"DEVIL",reference:agents[2].reference},action:"답변"});
  const after=participation(agents,steps,agenda);
  assert.equal(after.seats.length,15);
  assert.equal(after.dialogue,2);
  assert.equal(after.seats[2],"BOTH");
  assert.equal(after.seats[roles.indexOf("DEVIL")],"DIALOGUE");
  assert.deepEqual(after.links.map(r=>r.related),[-1,16,-1,-1]);
  assert.equal(participation(agents,steps.slice(0,16),agenda).links[1].related,15);
  assert.deepEqual(participation(agents,steps,[{...make("CHART"),reference:agents[0].reference}]).links,[]);

  // The chair asked about two other opinions. Its own user reply remains
  // linked to ATLAS, and the SHIELD agenda still points to the same question.
  const pair=(agent,reference=make(agent).reference)=>[
    {entry:{kind:"REVIEW",seq:3},turn:{speaker:"ATLAS",target:agent,reference},action:"질문"},
    {entry:{kind:"REVIEW",seq:3},turn:{speaker:agent,target:"ATLAS",reference},action:"답변"}
  ];
  const chair={...make("ATLAS"),label:"정기 시장 브리핑"};
  const topics=[chair,{...chair,label:"사용자 직접 소집"},make("SHIELD"),chair];
  const consult={entry:{kind:"CONSULT"},turn:{speaker:"ATLAS",target:"OWNER",reference:chair.reference}};
  const recorded=Object.freeze([...written,consult,...pair("FLOW"),...pair("SHIELD")]);
  const result=participation(agents,recorded,topics);
  const [atlas,shield]=result.links;
  assert.equal(result.links.length,2);
  assert.equal(result.reports,2);
  assert.equal(result.dialogue,3);
  assert.deepEqual(atlas.sections.map(s=>s.label),[chair.label,topics[1].label]);
  assert.deepEqual(atlas.outgoing,[16,18]);
  assert.deepEqual(atlas.outgoing.map(i=>recorded[i].turn.target),["FLOW","SHIELD"]);
  assert.equal(atlas.related,15);
  assert.equal(shield.related,18);
  assert.deepEqual(shield.outgoing,[]);
  assert.equal(result.seats[0],"BOTH");
  assert.equal(participation(agents,written.concat(pair("FLOW")),topics).links[0].related,-1);
  assert.deepEqual(participation(agents,written,topics).links[0].outgoing,[]);
  assert.deepEqual(participation(agents,recorded,[]).links,[]);
  assert.deepEqual(participation(agents,recorded,[{...chair,reference:make("FLOW").reference}]).links,[]);
  // Misdirected, stale or incomplete exchanges cannot create shortcuts.
  const [ask,reply]=pair("FLOW");
  for (const invalid of [pair("FLOW",chair.reference),pair("FLOW","f".repeat(64)),[ask],
      [ask,{...reply,entry:{kind:"REVIEW",seq:4}}],
      [ask,{...reply,turn:{...reply.turn,reference:chair.reference}}],
      [ask,{...reply,turn:{...reply.turn,speaker:"SHIELD"}}]]) {
    const bad=participation(agents,written.concat(invalid),topics);
    assert.equal(bad.dialogue,0);
    assert.equal(bad.links[0].related,-1);
    assert.deepEqual(bad.links[0].outgoing,[]);
  }
}
for (const roster of [null, roles.slice(1), roles.concat("SECRETARY"), roles.slice(1).concat("NOVA"),
                      roles.slice(1).concat("COMMANDER"), roles.slice(1).concat(undefined)]) {
  assert.throws(() => validateRoster(roster), /INVALID_RESEARCH_ROSTER/);
}
for (const name of ["ORBIT", "__proto__", "organization:ATLAS", undefined]) {
  assert.throws(() => pose(name), /UNKNOWN_RESEARCH_ROLE/);
}
for (const p of [NaN, -0.1, 1.1, Infinity, "1", null]) {
  assert.throws(() => pose("ATLAS", p), /INVALID_RESEARCH_PROGRESS/);
}
assert.throws(() => { stations[0].desk.depth = 10; }, TypeError);

const tiny = 1e-10;
const dot = (a, b) => a.x*b.x + a.z*b.z;
const delta = (a, b) => ({x: a.x-b.x, z: a.z-b.z});
const distance = (a, b) => Math.hypot(a.x-b.x, a.z-b.z);
const forward = yaw => ({x: Math.sin(yaw), z: Math.cos(yaw)});
const right = yaw => ({x: Math.cos(yaw), z: -Math.sin(yaw)});
const along = (a, d, n) => ({x: a.x+n*d.x, z: a.z+n*d.z});
const corners = rect => [-1, 1].flatMap(x => [-1, 1].map(z =>
  along(along(rect, right(rect.yaw), x * rect.width/2), forward(rect.yaw), z * rect.depth/2)));
const separation = (a, b, axis) => Math.min(...b.map(v => dot(v, axis))) - Math.max(...a.map(v => dot(v, axis)));
const clearance = (a, b, axes) => Math.max(...axes.map(axis =>
  Math.max(separation(a, b, axis), separation(b, a, axis))));
const origin = {x: 0, z: 0};
// buildResearchRoom uses a 96-sided disk. Its top layer sits 2 cm inside
// the base. The inscribed circle fits every facet, including at diagonals.
const floorRadius = (room.halfSize-.02)*Math.cos(Math.PI/96);

// Euclidean clearance to an oriented rectangle in its own local frame.
function gap(point, rect) {
  const diff = delta(point, rect);
  return Math.hypot(Math.max(0, Math.abs(dot(diff, right(rect.yaw)))-rect.width/2),
                    Math.max(0, Math.abs(dot(diff, forward(rect.yaw)))-rect.depth/2));
}

const objects = [];
for (const s of stations) {
  // The coloured trim extends 5 mm past each side of the desktop.
  objects.push({...s.desk, width:s.desk.width+.01, name:s.name, kind:"desk"});
  for (const seat of ["home", "meeting"]) {
    const base = s[seat];
    const pad = {...base, name:s.name, seat, kind:"pad", width:chair.width, depth:chair.depth};
    objects.push(pad, {...pad, ...along(base, forward(base.yaw), -chair.backOffset),
                       kind:"backrest", depth:chair.backDepth});
  }
}
assert.equal(objects.length, 75);
for (const [i, a] of objects.entries()) {
  assert.ok(gap(origin, a) > room.tableRadius);
  for (const p of corners(a)) assert.ok(distance(p, origin) < floorRadius);
  for (const b of objects.slice(i+1)) {
    const axes = [forward(a.yaw), right(a.yaw), forward(b.yaw), right(b.yaw)];
    assert.ok(clearance(corners(a), corners(b), axes) > 0);
  }
}

// Every line and arc lies inside the closed [4.15,7.8] x [0,.82] corridor.
// Project *whole* corridors, so agents moving at different speeds, reversing
// and pausing at arbitrary times are covered, not only simultaneous samples.
const offset = room.seatExit + room.turnRadius;
const lanes = stations.map(s => [s.home, s.meeting].flatMap(p => [p, along(p, right(s.home.yaw), offset)]));
let minimumAgentGap = Infinity;
let routePairs = 0;
for (let i = 0; i < stations.length; i++) {
  for (let j = i+1; j < stations.length; j++) {
    const v = delta(stations[j].meeting, stations[i].meeting);
    const axis = along(origin, v, 1 / Math.hypot(v.x, v.z));
    const bound = separation(lanes[i], lanes[j], axis);
    minimumAgentGap = Math.min(minimumAgentGap, bound - 2*room.personRadius);
    routePairs++;
  }
}
assert.equal(routePairs, 105);
assert.ok(minimumAgentGap > .25);

// Bound the whole swept disk between animation frames. A chair exit is a
// straight sideways segment. Both quarter turns and the radial walk stay
// in the strip from seatExit to offset. Only the exit for a seat can touch
// its own cushion. The strip includes both fully standing endpoints.
let minimumFurnitureGap = Infinity, minimumWallGap = Infinity, minimumTableGap = Infinity;
for (const [i, {name, home, meeting}] of stations.entries()) {
  const radial = forward(home.yaw), side = right(home.yaw);
  const exits = [home, meeting].map(p => along(p, side, room.seatExit));
  const sections = [
    {points:[home, exits[0]], seat:"home"},
    {points:[meeting, exits[1]], seat:"meeting"},
    {points:[...exits, lanes[i][1], lanes[i][3]]}
  ];
  for (const p of lanes[i]) {
    minimumWallGap = Math.min(minimumWallGap, floorRadius-distance(p, origin)-room.personRadius);
    minimumTableGap = Math.min(minimumTableGap, dot(p, radial)-room.tableRadius-room.personRadius);
  }
  for (const obj of objects) {
    const axes = [radial, side, forward(obj.yaw), right(obj.yaw)];
    for (const {points, seat} of sections) {
      if (obj.kind === "pad" && obj.name === name && obj.seat === seat) continue;
      const gap = clearance(points, corners(obj), axes)-room.personRadius;
      assert.ok(gap > .02, name+" near "+obj.name+" "+obj.kind);
      minimumFurnitureGap = Math.min(minimumFurnitureGap, gap);
    }
  }
}
assert.ok(minimumTableGap > .4 && minimumWallGap > 1.9);

const steps = 1024;
for (const station of stations) {
  const {name, home, meeting, desk, zone} = station;
  const idle = pose(name);
  const arrived = pose(name, 1);
  assert.deepEqual(idle, {...home, seated:1, walking:false, zone, progress:0});
  assert.deepEqual(arrived, {...meeting, seated:1, walking:false, zone:"투자위원회 회의실", progress:1});
  assert.deepEqual(pose(name, 0, {reverse:true}), idle);
  assert.deepEqual(pose(name, 1, {reverse:true}), arrived);
  assert.ok(dot(delta(desk, home), forward(home.yaw)) > .84);
  assert.ok(dot(delta(origin, meeting), forward(meeting.yaw)) > 4.14);
  assert.ok(Math.abs(distance(home, origin)-7.8) < tiny && Math.abs(distance(meeting, origin)-4.15) < tiny);

  let last = null, lastReturn = null, curved = false, straight = false;
  for (let i = 0; i <= steps; i++) {
    const progress = i/steps;
    const p = pose(name, progress);
    const back = pose(name, progress, {reverse:true});
    assert.deepEqual(pose(name, progress, {paused:true}), {...p, walking:false});
    assert.deepEqual(pose(name, progress, {reducedMotion:true}), progress < .5 ? idle : arrived);
    assert.equal(back.x, p.x);
    assert.equal(back.z, p.z);
    assert.equal(back.seated, p.seated);
    assert.ok(p.seated >= 0 && p.seated <= 1);
    if (p.walking) {
      assert.equal(p.seated, 0);
      assert.ok(dot(forward(p.yaw), forward(back.yaw)) < -.999999);
    }
    const r = dot(p, forward(home.yaw)), t = dot(p, right(home.yaw));
    assert.ok(r >= 4.15-tiny && r <= 7.8+tiny && t >= -tiny && t <= offset+tiny);
    if (p.seated > 0) {
      assert.ok(t <= room.seatExit+tiny);
      assert.ok(Math.abs(r-(progress < .5 ? 7.8 : 4.15)) < tiny);
    } else assert.ok(t >= room.seatExit-tiny);
    if (last) {
      assert.ok(distance(p, last) < .008);
      assert.ok(Math.abs(p.yaw-last.yaw) < .05 && Math.abs(back.yaw-lastReturn.yaw) < .05);
      assert.ok(r <= dot(last, forward(home.yaw)) + tiny);
      if (p.walking && last.walking) {
        const motion = delta(p, last);
        assert.ok(dot(motion, forward(p.yaw)) > .998 * distance(p, last));
        if (Math.abs(p.yaw-last.yaw) > .001) curved = true;
        if (Math.abs(p.yaw-last.yaw) < tiny) straight = true;
      }
    }
    const radius = room.personRadius;
    assert.ok(floorRadius-distance(p, origin)-radius >= minimumWallGap-tiny);
    assert.ok(distance(p, origin)-room.tableRadius-radius >= minimumTableGap-tiny);
    for (const obj of objects) {
      // Only intentional seat contact while rising or sitting. No exemption
      // for the backrest, other pads, desks or any walking posture.
      if (obj.kind === "pad" && obj.name === name && p.seated > 0 &&
          obj.seat === (progress < .5 ? "home" : "meeting")) continue;
      assert.ok(gap(p, obj)-radius >= minimumFurnitureGap-tiny);
    }
    last = p;
    lastReturn = back;
  }
  assert.ok(curved && straight);
}
console.log(JSON.stringify({roles:roles.length, routePairs, furniture:objects.length,
  samples:roles.length*(steps+1), minimumAgentGap, minimumFurnitureGap, minimumTableGap, minimumWallGap}));
