// Shared office geometry. The caller supplies its Three.js instance and owns
// all data access, voting, display controls and rendering.
export const names=["ATLAS","ORBIT","ECHO","PULSE","QUANT","APEX","COMMANDER"];
export const positions={ATLAS:[-4,-2.5],ORBIT:[0,-3.1],ECHO:[4,-2.5],PULSE:[-4,2.6],QUANT:[0,3.2],APEX:[4,2.6],COMMANDER:[0,0]};
const characterStyles={
 ATLAS:{body:0x477bbb,head:0x8bb5e2,emblem:"crest"},
 ORBIT:{body:0x397c86,head:0x79cad4,emblem:"satellite"},
 ECHO:{body:0x725dac,head:0xb09adc,emblem:"antenna"},
 PULSE:{body:0xa16776,head:0xdf9caa,emblem:"pulse"},
 QUANT:{body:0x65748d,head:0xabb8cc,emblem:"cube"},
 APEX:{body:0xa07b46,head:0xe1bc79,emblem:"shield"},
 COMMANDER:{body:0x997f46,head:0xe2c987,emblem:"crown"}
};
export const colors={LONG:0x39d8a6,SHORT:0xef637e,WAIT:0xdbad68,OFFLINE:0x496078};

export function furnish(THREE,scene){
 const keys=new Map();
 const ambient=new THREE.HemisphereLight(0x9dc7ee,0x162238,2.1);scene.add(ambient);
 const keyLight=new THREE.DirectionalLight(0xe2ecff,2.5);keyLight.position.set(-6,12,5);scene.add(keyLight);
 // Independent primitive geometry: local, deterministic 3D decorations only.
 const overhead=new THREE.Group();scene.add(overhead);
 for(const pos of [[-5,3.4,-4],[0,3.4,-4],[5,3.4,-4]]){
  const fixture=new THREE.Mesh(new THREE.BoxGeometry(2.3,.09,.34),
   new THREE.MeshStandardMaterial({color:0xa7d3e4,emissive:0x193a52,roughness:.4}));
  fixture.position.set(...pos);overhead.add(fixture);
 }
 const ground=new THREE.Mesh(new THREE.BoxGeometry(16,.25,12),new THREE.MeshStandardMaterial({color:0x243951,roughness:.9}));
 ground.position.y=-.22;scene.add(ground);
 const grid=new THREE.GridHelper(16,16,0x45617c,0x2f465e);grid.position.y=-.081;grid.scale.z=.75;scene.add(grid);
 const backWall=new THREE.Mesh(new THREE.BoxGeometry(16,3,.18),new THREE.MeshStandardMaterial({color:0x182c43,roughness:1}));
 backWall.position.set(0,1.4,-6.1);scene.add(backWall);
 const sideWall=new THREE.Mesh(new THREE.BoxGeometry(.18,3,12),new THREE.MeshStandardMaterial({color:0x15253a,roughness:1}));
 sideWall.position.set(-8.1,1.4,0);scene.add(sideWall);
 function block(group,w,h,d,color,x,y,z){
  const obj=new THREE.Mesh(new THREE.BoxGeometry(w,h,d),new THREE.MeshStandardMaterial({color,roughness:.65,metalness:.13}));
  obj.position.set(x,y,z);group.add(obj);return obj;
 }
 for(let i=0;i<4;i++){
  const lightWindow=block(scene,2.3,1.5,.05,0x214c70,-5.7+i*3.8,1.8,-5.98);
  block(scene,2.15,1.36,.03,0x4580a0,-5.7+i*3.8,1.8,-5.94);
 }
 const pickables=[];
 for(const name of names){
  const [x,z]=positions[name];const group=new THREE.Group();group.position.set(x,0,z);
  group.userData.agent=name;scene.add(group);
  const isCommander=name==="COMMANDER";
  const style=characterStyles[name];
  block(group,2.15,.18,1.20,isCommander?0x785d39:0x3a5573,0,.83,0);
  for(const dx of [-.88,.88])for(const dz of [-.43,.43])block(group,.12,.8,.12,0x28384a,dx,.38,dz);
  const monitor=block(group,1,.65,.12,0x0d1827,0,1.34,-.26);
  const screen=block(group,.89,.53,.018,colors.OFFLINE,0,1.34,-.189);
  block(group,.10,.24,.1,0x53657b,0,1.04,-.26);
  const robotBody=new THREE.Mesh(new THREE.CylinderGeometry(.32,.42,.67,12),new THREE.MeshStandardMaterial({color:style.body,metalness:.25,roughness:.6}));
  robotBody.position.set(0,.47,.75);group.add(robotBody);
  const head=new THREE.Mesh(new THREE.SphereGeometry(.32,16,12),new THREE.MeshStandardMaterial({color:style.head,roughness:.55}));
  head.position.set(0,1.08,.75);group.add(head);
  // V51 deterministic, visually distinct role insignia. These aren't autonomous agents.
  const insignia=new THREE.Group();group.add(insignia);insignia.position.set(0,1.43,.75);
  const trim=new THREE.MeshStandardMaterial({color:style.head,metalness:.25,roughness:.45});
  if(style.emblem==="crest"||style.emblem==="shield"){
   const shape=new THREE.Mesh(new THREE.ConeGeometry(.15,.21,4),trim);
   shape.rotation.z=style.emblem==="shield"?Math.PI:0;insignia.add(shape);
  }else if(style.emblem==="satellite"){
   const sphere=new THREE.Mesh(new THREE.SphereGeometry(.10,10,8),trim);insignia.add(sphere);
   const ring=new THREE.Mesh(new THREE.TorusGeometry(.17,.022,6,24),trim);
   ring.rotation.x=.7;insignia.add(ring);
  }else if(style.emblem==="antenna"){
   insignia.add(new THREE.Mesh(new THREE.ConeGeometry(.09,.25,8),trim));
   block(insignia,.32,.025,.025,style.head,0,-.03,0);
  }else if(style.emblem==="pulse"){
   const shape=new THREE.Mesh(new THREE.OctahedronGeometry(.14),trim);insignia.add(shape);
  }else if(style.emblem==="cube"){
   insignia.add(new THREE.Mesh(new THREE.BoxGeometry(.19,.19,.19),trim));
  }else if(style.emblem==="crown"){
   for(const offset of [-.13,0,.13]){
    const tip=new THREE.Mesh(new THREE.ConeGeometry(.055,.20,6),trim);
    tip.position.x=offset;insignia.add(tip);
   }
  }
  const badge=new THREE.Mesh(new THREE.SphereGeometry(.08,10,8),new THREE.MeshBasicMaterial({color:colors.OFFLINE}));
  badge.position.set(0,1.11,1.05);group.add(badge);
  // Workstations have local 3D accessories, not live numerical data.
  const keyboard=block(group,.72,.035,.18,0x29384c,0,.96,.27);
  const mouse=block(group,.11,.055,.16,0x668aa4,.6,.98,.25);
  const pedestal=block(group,1.5,.08,.44,isCommander?0x8f7044:0x233d59,0,.18,1.2);
  pedestal.userData.agent=name;
  const pick=new THREE.Mesh(new THREE.BoxGeometry(2.3,2.2,2.0),new THREE.MeshBasicMaterial({visible:false}));
  pick.position.set(0,1.0,.25);pick.userData.agent=name;group.add(pick);pickables.push(pick);
  keys.set(name,{group,screen,badge,monitor,head,insignia,style,signalState:"OFFLINE"});
 }
 return {keys,pickables,overhead};
}
