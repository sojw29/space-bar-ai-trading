// Two instanced batches per avatar. The scene owns the world transform, clock
// and event selection. Reapplying one pose always gives the same joint angles.
export function createAvatar(THREE, color) {
  const group = new THREE.Group();
  const shape = new THREE.SphereGeometry(1, 14, 10);
  const shell = new THREE.MeshLambertMaterial();
  const light = new THREE.MeshBasicMaterial();
  const body = new THREE.InstancedMesh(shape, shell, 23);
  const eyes = new THREE.InstancedMesh(shape, light, 3);
  group.add(body, eyes);
  for (const mesh of [body, eyes]) {
    mesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
    mesh.boundingSphere = new THREE.Sphere(new THREE.Vector3(0, .8, 0), .88);
  }
  const trim = new THREE.Color(color);
  const pearl = trim.clone().lerp(new THREE.Color(0xddeefc), .59);
  const rubber = new THREE.Color(0x223b57);
  const visor = new THREE.Color(0x102238);
  const part = new THREE.Object3D();
  const head = new THREE.Matrix4(), legs = new THREE.Matrix4();
  let count = 0, lit = 0, disposed = false, painted = false;

  // A single unit sphere supplies rounded shells, joints and short segments.
  function oval(tint, x, y, z, width, height, depth, pitch = 0, parent = null) {
    part.position.set(x, y, z);
    part.rotation.set(pitch, 0, 0);
    part.scale.set(width, height, depth);
    part.updateMatrix();
    if (parent) part.matrix.premultiply(parent);
    if (tint) {
      if (!painted) body.setColorAt(count, tint);
      body.setMatrixAt(count++, part.matrix);
    } else {
      eyes.setMatrixAt(lit++, part.matrix);
    }
  }
  function link(tint, x, y, z, endY, endZ, width, depth, parent) {
    const dy = endY-y, dz = endZ-z;
    oval(tint, x, (y+endY)/2, (z+endZ)/2, width, Math.hypot(dy, dz)/2 + .025,
         depth, Math.atan2(dz, dy), parent);
  }
  function ease(value) {
    const u = Math.max(0, Math.min(1, value));
    return u*u*(3-2*u);
  }
  function update(p, lookYaw = 0, featured = false) {
    count = lit = 0;
    const sit = p.seated;
    // A stride is tied to distance along the route. No autonomous idle motion.
    const distance = ease(p.progress);
    const moving = p.walking ? ease((Math.min(distance, 1-distance)-.125)/.04) : 0;
    const phase = distance * 16 * Math.PI;
    const step = moving * Math.sin(phase);
    const hip = .675 - .16*sit + .011*step*step;
    const gaze = Number.isFinite(lookYaw) ? Math.max(-.78, Math.min(.78, lookYaw)) : 0;
    head.makeRotationY(gaze).setPosition(0, hip+.635, 0);

    // A raised visor keeps the face readable from the elevated office camera.
    oval(pearl, 0, 0, 0, .261, .244, .222, 0, head);
    oval(visor, 0, .054, .137, .235, .147, .14, -.40, head);
    oval(trim, 0, hip+.226, 0, .201, .239, .159);
    oval(rubber, 0, hip+.433, 0, .112, .096, .107);
    oval(rubber, 0, hip, 0, .161, .085, .129);
    oval(null, 0, hip+.26, .156, .051, .023, .013);

    // Keep the lower legs in front of the cushion while rising to the side.
    // Once clear, retract the feet before turning the hips into the aisle.
    const bend = ease((sit-.08)/.19);
    const front = Math.atan2(p.x, p.z) + (p.progress > .5 ? Math.PI : 0);
    const angle = front - p.yaw;
    legs.makeRotationY(ease(sit/.08) * Math.atan2(Math.sin(angle), Math.cos(angle)));
    for (const side of [-1, 1]) {
      oval(trim, side*.247, .004, -.015, .038, .082, .081, 0, head);
      oval(null, side*.085, .123, .263, .026, .044, .024, -.4, head);

      const arm = side*.223, swing = side * step;
      const elbowY = hip+.158, elbowZ = .01 + .032*sit - .072*swing;
      const wristY = hip+.015 + .105*sit, wristZ = .03 + .113*sit - .114*swing;
      oval(pearl, arm, hip+.332, 0, .066, .073, .072);
      link(rubber, arm, hip+.33, 0, elbowY, elbowZ, .046, .046);
      link(trim, arm, elbowY, elbowZ, wristY, wristZ, .055, .054);
      oval(pearl, arm, wristY, wristZ, .055, .058, .054);

      const x = side*.075;
      const lift = moving * Math.max(0, side*Math.cos(phase)) * .065;
      const kneeY = .37 + .125*bend + lift*.45;
      const kneeZ = .029 + .259*bend + .062*swing + lift;
      const footY = .053 + lift, footZ = .023 + .265*bend + .128*swing;
      link(trim, x, hip, 0, kneeY, kneeZ, .065, .061, legs);
      oval(rubber, x, kneeY, kneeZ, .058, .049, .049-.025*bend, 0, legs);
      link(pearl, x, kneeY, kneeZ, footY+.023, footZ, .052, .051-.029*bend, legs);
      oval(rubber, x, footY, footZ, .06, .053, .096-.073*bend, 0, legs);
    }
    if (!painted) {
      body.instanceColor.needsUpdate = true;
      painted = true;
    }
    body.instanceMatrix.needsUpdate = eyes.instanceMatrix.needsUpdate = true;
    shell.emissive.setHex(featured ? 0x294154 : 0x000000);
    light.color.setHex(featured ? 0xffdf9e : 0xa5f8ff);
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    body.dispose();
    eyes.dispose();
    shape.dispose();
    shell.dispose();
    light.dispose();
  }
  update({x:0, z:1, yaw:0, progress:0, seated:1, walking:false});
  return {group, update, dispose};
}
