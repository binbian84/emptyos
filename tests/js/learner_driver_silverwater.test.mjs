import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';
import {REPO_ROOT} from './shim.mjs';

const dir=path.join(REPO_ROOT,'apps/personal/learner-driver/pages');
const FILES=['engine','drive-world','drive-sim','silverwater-route','silverwater-core'];
const present=FILES.every(f=>fs.existsSync(path.join(dir,f+'.js')));
const skip={skip:!present&&'personal learner-driver is absent'};
let C;
function load(){
  if(C)return C;
  globalThis.window=globalThis;
  for(const f of FILES)vm.runInThisContext(fs.readFileSync(path.join(dir,f+'.js'),'utf8'),{filename:f});
  C=globalThis.SWCORE;assert.equal(typeof C.Run,'function');return C;
}
function plan(sc){
  return ['belt','mirror','signalL','signalR','left','right','slow','five','stop','wait','scan','headL','headR','gap','buffer','speed40','speed50','speed80','enter','exitL','move','leave','park'].filter(x=>sc.required.includes(x));
}
function frozen(r){return JSON.stringify({t:r.sim.t,p:r.sim.p,ai:r.sim.ai.map(a=>a.live),peds:r.sim.peds.map(a=>a.live)});}
function fixture(id,seed=1){load();return new C.Run({index:C.SPECS.findIndex(c=>c.id===id),seed});}

test('Silverwater source geometry closes the real northern road loop including the missing Hope Street connection',skip,()=>{
  load();const d=globalThis.SWROUTE,m=C.build(),segs=d.segments;
  assert.equal(segs.length,41);
  assert.equal(d.routeSource,'https://audrive.net/en/route/76');
  assert.ok(d.lengthM>11000&&d.lengthM<12000);
  assert.deepEqual(segs[0].coords[0],segs.at(-1).coords.at(-1));
  for(let i=1;i<segs.length;i++)assert.deepEqual(segs[i].coords[0],segs[i-1].coords.at(-1),`disconnected ${i}`);
  assert.deepEqual(segs.slice(25,31).map(s=>s.name),['Lancaster Avenue','Hope Street','Hope Street roundabout','Hope Street','Hope Street roundabout','Hughes Avenue']);
  assert.ok(segs.every(s=>s.wayIds.length&&s.coords.every(p=>p.every(Number.isFinite))));
  assert.equal(m.checkpoints.length,17);
  assert.ok(m.checkpoints.every((c,i,a)=>i===0||c.s>=a[i-1].s));
  assert.ok(m.checkpoints.every(c=>c.heading>=0&&c.heading<360&&c.pos.lat<0&&c.pos.lon>150));
});

test('each checkpoint accepts a safe sequence on both traffic variants',skip,()=>{
  load();for(const cp of C.build().checkpoints)for(const seed of [1,2,3,4,5,6]){
    const sc=C.scene(cp,seed),answer=C.evaluate(sc,plan(sc));
    assert.equal(answer.ok,true,`${cp.id} seed ${seed}: ${JSON.stringify(answer)}`);
  }
});

test('lane observation and signal may be ordered either way before the manoeuvre',skip,()=>{
  const r=fixture('lane-north'),sc={...r.current,blocked:false,red:false,required:['mirror','signalR','headR','gap','move']};
  for(const seq of [['mirror','signalR','headR','gap','move'],['signalR','mirror','gap','headR','move']])assert.equal(C.evaluate(sc,seq).ok,true);
  assert.equal(C.evaluate(sc,['mirror','signalR','gap','move']).ok,false,'missing blind-spot check');
  assert.equal(C.evaluate(sc,['mirror','signalR','move','headR','gap','move']).ok,false,'a second manoeuvre cannot erase the unsafe first one');
});

test('blocked lane permits remaining safely in lane, but moving requires fresh checks after the wait',skip,()=>{
  const r=fixture('lane-north');const sc={...r.current,blocked:true,red:false,required:['mirror','signalR','headR','gap','move','wait']};
  assert.equal(C.evaluate(sc,['mirror','headR','wait']).ok,true);
  assert.equal(C.evaluate(sc,['mirror','signalR','headR','gap','move']).ok,false);
  assert.equal(C.evaluate(sc,['mirror','signalR','headR','gap','wait','move']).ok,false,'stale observations before waiting');
  assert.equal(C.evaluate(sc,['mirror','signalR','wait','headR','gap','move']).ok,true);
});

test('roundabout exit indication follows entry and precedes the selected exit',skip,()=>{
  const r=fixture('round-east'),sc=r.current,seq=plan(sc);
  assert.equal(C.evaluate(sc,seq).ok,true);
  const wrong=seq.filter(x=>x!=='exitL');wrong.splice(wrong.indexOf('enter'),0,'exitL');
  assert.equal(C.evaluate(sc,wrong).ok,false);
  const right=fixture('round-return');const clear={...right.current,blocked:false,red:false,required:right.current.required.filter(x=>x!=='wait')};
  assert.equal(C.evaluate(clear,['gap','enter','mirror','signalR','slow','scan','exitL','leave']).ok,false,'observation, signal and deceleration are required BEFORE entering');
});

test('officer directions cover turns between decision checkpoints',skip,()=>{
  const r=fixture('narrow');
  assert.match(r.directionFor(8).en,/right into Marguerette Street/);
  assert.match(r.directionFor(9).en,/left into Spofforth Street/);
  assert.match(r.directionFor(10).en,/left into Saunders Road/);
  r.submit(plan(r.current));r.resume();
  const seg=r.sim.route.segs.find(s=>s.kind==='lane'&&s.leg===8);
  r.sim.routeS=seg.s1-30;
  const q=r.model.world.geo.pathAt(r.sim.route.P,r.sim.routeS);Object.assign(r.sim.p,{x:q.x,z:q.z,h:q.h});r.sim._loc=null;
  r.step(1/60);assert.match(r.nav.en,/Marguerette Street/);
  const nav=r.nav;r.directions();assert.equal(r.nav,nav,'a direction is not repeated each frame');
  assert.match(r.directionFor(28).en,/third exit onto Hughes Avenue/);
  assert.match(r.directionFor(2).en,/towards Victoria Road/);
  assert.match(r.directionFor(31).en,/towards Silverwater Road/,'the return ramp has a different destination');
});

test('roundabout entry uses the planned movement rather than its geometrical leftward entry curve',skip,()=>{
  for(const [id,leg,indicator] of [['round-east',15,null],['round-return',28,'R']]){
    const r=fixture(id);r.submit(plan(r.current));r.resume();
    const seg=r.sim.route.segs.find(s=>s.kind==='conn'&&s.leg===leg),q=r.model.world.geo.pathAt(r.sim.route.P,seg.s0+0.05);
    r.sim.routeS=seg.s0+0.05;Object.assign(r.sim.p,{x:q.x,z:q.z,h:q.h,ind:indicator,v:1});r.sim._loc=null;
    r.monitor();assert.equal(r.errors.filter(e=>e.kind==='signal').length,0,JSON.stringify(r.errors));
  }
});

test('a move-off must recheck the blind spot and mirror after a long wait',skip,()=>{
  const r=fixture('start');r.submit(plan(r.current));r.resume();r.key('KeyM',true);r.key('KeyD',true);
  for(let i=0;i<30;i++)r.step(1/60);r.key('KeyD',false);
  for(let i=0;i<1800;i++)r.step(1/60);
  r.sim.p.belt=true;r.sim.p.v=3/3.6;r.monitor();
  assert.ok(r.errors.some(e=>e.text.includes('重新完成右侧回头观察')));
  assert.ok(r.errors.some(e=>e.text.includes('重新用 M')));
});

test('unsafe gap, wrong lane and acceleration before the sign are rejected',skip,()=>{
  for(const [id,bad] of [['exit','force'],['trumper-turn','wrong'],['speed-up','early']]){
    const r=fixture(id);assert.equal(C.evaluate(r.current,plan(r.current)).ok,true);
    const result=C.evaluate(r.current,plan(r.current).concat(bad));assert.equal(result.ok,false);assert.ok(result.risks.length);
  }
});

test('decision and feedback freeze physics, traffic, pedestrians and time even through direct simulation calls',skip,()=>{
  const r=fixture('lane-north',2),before=frozen(r);
  for(let i=0;i<120;i++){r.step(1/60);r.sim.step(1/60);r.key('ArrowUp',true);}
  assert.equal(frozen(r),before);
  r.submit(plan(r.current));const feedback=frozen(r);
  for(let i=0;i<120;i++){r.step(1/60);r.sim.step(1/60);}
  assert.equal(frozen(r),feedback);
  r.resume();r.step(1/60);assert.ok(r.sim.t>0);
  const pedestrian=Array.from({length:20},(_,i)=>fixture('exit',i)).find(r=>r.sim.peds.length);
  assert.ok(pedestrian,'a real pedestrian variant is present');const f=frozen(pedestrian);
  for(let i=0;i<120;i++)pedestrian.sim.step(1/60);
  assert.equal(frozen(pedestrian),f);
});

test('an answer does not set indicators, log observations or move the vehicle',skip,()=>{
  const r=fixture('start'),p={...r.sim.p};r.submit(plan(r.current));r.resume();
  assert.equal(r.sim.p.ind,null);assert.equal(r.sim.heads.length,0);assert.equal(r.sim.signals.length,0);
  assert.equal(r.sim.p.gear,p.gear);assert.equal(r.sim.p.belt,p.belt);assert.equal(r.sim.p.x,p.x);
});

test('pause and resume clear held keys and pedal pressure without jumping elapsed time',skip,()=>{
  const r=fixture('start');r.submit(plan(r.current));r.resume();r.key('ArrowUp',true);r.key('KeyD',true);r.step(1/60);
  r.pause();const f=frozen(r);assert.ok(Object.values(r.sim.input).every(v=>v===0));
  r.key('ArrowUp',true);r.step(30);assert.equal(frozen(r),f);
  r.unpause();assert.ok(Object.values(r.sim.input).every(v=>v===0));assert.equal(r.sim.p.thr,0);r.step(1/60);assert.ok(r.sim.t<0.1);
});

test('actual speeding is reported independently of a correct decision and school speed starts at the exercise sign',skip,()=>{
  const r=fixture('school');r.submit(plan(r.current));r.resume();
  assert.equal(r.limit(),50);r.sim.routeS=r.current.cp.s+21;assert.equal(r.limit(),40);
  r.sim.p.v=45/3.6;r.monitor();assert.ok(r.errors.some(x=>x.kind==='speed'));assert.equal(r.reports[0].ok,true);
  r.sim.p.v=35/3.6;const count=r.errors.length;r.monitor();assert.equal(r.errors.length,count);
});

test('a correct start decision cannot replace the actual five-second indication and head check',skip,()=>{
  const r=fixture('start');r.submit(plan(r.current));r.resume();r.sim.p.belt=true;r.sim.p.v=3/3.6;r.monitor();
  assert.ok(r.errors.some(x=>x.kind==='signal'));assert.ok(r.errors.some(x=>x.kind==='observation'));
});

test('a kerb stop gates the next question until the car actually reaches the kerb and stops',skip,()=>{
  const r=fixture('kerb');r.submit(plan(r.current));r.resume();r.sim.routeS=r.model.checkpoints[r.index].s+1;
  r.sim.p.v=1;r.step(1/60);assert.equal(r.phase,'drive');assert.equal(r.task,'kerb');
  const D=r.model.world,e=D.EDGES.s10,q=D.geo.pathAt(D.lane('s10',1,0),e.P.L*0.35),off=-(e.hw-D.LW/2-r.sim.p.W/2-0.25);
  Object.assign(r.sim.p,{x:q.x+Math.cos(q.h)*off,z:q.z-Math.sin(q.h)*off,h:q.h,v:0});r.sim._loc=null;
  r.monitor();assert.equal(r.task,null);r.step(1/60);assert.equal(r.phase,'decision');assert.equal(r.current.cp.id,'restart');
});

test('a closed or replaced run cannot continue, and early exit is saved as incomplete',skip,()=>{
  const old=fixture('start');old.submit(plan(old.current));old.close();const snapshot=frozen(old);
  old.resume();old.key('ArrowUp',true);old.step(30);assert.equal(frozen(old),snapshot);
  const r=fixture('start');r.finish('quit');assert.equal(r.summary().completed,false);
  const single=new C.Run({stage:1});single.submit(plan(single.current));single.resume();assert.equal(single.phase,'results');assert.equal(single.summary().completed,true);
});

test('traffic variants are deterministic and can change the conflict condition',skip,()=>{
  const r=fixture('lane-north'),cp=r.current.cp;
  assert.deepEqual(C.scene(cp,1),C.scene(cp,1));
  assert.equal(new Set(Array.from({length:20},(_,i)=>C.scene(cp,i).blocked)).size,2);
});

test('versioned local history does not touch original HPT or drive keys, and blocked storage is tolerated',skip,()=>{
  load();const map=new Map([['hpt-history','keep'],['hpt-drive-history','keep-drive']]);
  const store={getItem:k=>map.get(k),setItem:(k,v)=>map.set(k,v)};
  const r=fixture('start');r.finish('quit');assert.equal(C.save(store,r.summary()),true);
  assert.equal(C.history(store).length,1);assert.equal(map.get('hpt-history'),'keep');assert.equal(map.get('hpt-drive-history'),'keep-drive');
  assert.equal(C.save({getItem:()=>{throw Error();},setItem:()=>{throw Error();}},r.summary()),false);
  map.set(C.KEY,'{"broken":true}');assert.deepEqual(C.history(store),[]);
  map.set(C.KEY,JSON.stringify([{version:1,routeId:globalThis.SWROUTE.id}]));assert.deepEqual(C.history(store),[]);
});

test('worlds and traffic signal changes remain isolated from the original 25-zone town',skip,()=>{
  load();const town=globalThis.DRVWORLD,route=globalThis.DRVSIM.buildRoute(town.LEGS,{laneChange:town.LANECHANGE});
  const r=fixture('ramp');assert.notEqual(r.model.world,town);assert.equal(town.ZB.length,25);assert.equal(town.EDGES.eA0.name,'Test Centre Rd');
  assert.equal(globalThis.DRVSIM.buildRoute(town.LEGS,{laneChange:town.LANECHANGE}).P.L,route.P.L);
  assert.notEqual(r.model.world.signals.n5,town.signals.N4);
});

test('the entire road loop is physically traversable in order using the shipped bicycle model',skip,()=>{
  load();const m=C.build(),sim=new m.api.Sim({route:m.route}),visited=new Set();
  sim.p.gear='D';sim.p.belt=true;sim.reroute=()=>{};sim.endWhenDone=true;
  for(let i=0;i<100000&&!sim.ended;i++){
    const p=sim.p,g=m.world.geo,look=3,target=g.pathAt(sim.route.P,sim.routeS+look);
    const a=g.wrap(Math.atan2(target.x-p.x,target.z-p.z)-p.h),steer=Math.atan(2*m.api.CAR.wb*Math.sin(a)/look),v=Math.abs(steer)>0.25?1.7:4;
    sim.ctrl={thr:p.v<v?0.35:0,brk:p.v>v+0.3?0.3:0,steer};sim.step(1/30);
    visited.add(m.api.segAtS(sim.route,sim.routeS).leg);
  }
  assert.equal(sim.endReason,'done');assert.equal(visited.size,41);
  assert.ok(sim.route.P.L-sim.routeS<=3,'the car reached the final stop approach');
});
