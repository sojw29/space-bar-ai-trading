// Three's CPU-side matrices and geometry only. No WebGL context or network.
import {readFileSync} from "node:fs";
import assert from "node:assert/strict";
import {resolve} from "node:path";
import {pathToFileURL} from "node:url";
const THREE = await import(pathToFileURL(resolve(process.env.THREE_DIR||"web/e2e/node_modules/three","build/three.module.js")));

function moduleAt(file) {
  const source = readFileSync(new URL("../web/analysis/"+file, import.meta.url),"utf8");
  return import("data:text/javascript;charset=utf-8,"+encodeURIComponent(source));
}
const {createAvatar} = await moduleAt("research-avatar.js");
const {pose, stations, chair, room} = await moduleAt("research-layout.js");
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
