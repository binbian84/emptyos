import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { REPO_ROOT } from './shim.mjs';
const base = path.join(REPO_ROOT,'apps/personal/learner-driver/pages');
const opts = {skip:!fs.existsSync(path.join(base,'drive-body.js')) && 'personal app absent'};
const ctx = vm.createContext({});
if(!opts.skip) for(const name of ['drive-camera.js','procedures.js','drive-body.js']) vm.runInContext(fs.readFileSync(path.join(base,name),'utf8'),ctx);
function observation({foot=0,head=0,visibility=1}={}) {
  const p=Array.from({length:33},()=>({x:.5,y:.5,visibility:1}));
  for(const [i,x,y] of [[0,.5+head,.2],[7,.55,.21],[8,.45,.21],[11,.35,.35],[12,.65,.35],[15,.35,.45],[16,.65,.45],
    [25,.4,.6],[26,.6,.6],[27,.4,.8],[28,.6,.8],[29,.4,.85],[30,.6,.85],[31,.4,.9],[32,.6,.9]]) p[i]={x,y,visibility:1};
  for(const i of [28,30,32]) {p[i].x+=foot*.08;p[i].y-=Math.abs(foot)*.04;p[i].visibility=visibility;}
  return {poseLandmarks:[p],rightHandLandmarks:[]};
}
function calibrated(scale=1, upper=false) {
  const b=new ctx.DRVBODY.Body(upper);
  for(const [key,pose,t] of [['neutral',{},0],['throttle',{foot:1},100],['brake',{foot:-1},200],['left',{head:.03},300],['right',{head:-.03},400]]) {
    if(upper && ['throttle','brake'].includes(key))continue;
    b.observe(observation({...pose,foot:(pose.foot||0)*scale}),t); assert.equal(b.capture(key,t),null,key);
  }
  b.observe(observation(),500);return b;
}
test('full-body samples must exist and pedal/left/right samples must be distinct',opts,()=>{
  assert.equal(typeof ctx.DRVBODY.Body,'function');
  const b=new ctx.DRVBODY.Body(); b.observe(observation(),0);assert.equal(b.ready(0),false);
  assert.equal(b.capture('neutral',0),null);
  assert.match(b.capture('throttle',0),/幅度太小/);
  b.observe(observation({foot:1}),100);assert.equal(b.capture('throttle',100),null);
  assert.match(b.capture('brake',100),/过于接近/);
  b.observe(observation({head:.03}),200);assert.equal(b.capture('left',200),null);
  assert.match(b.capture('right',200),/两个方向/);
});
test('desk camera needs only three poses and never infers pedals from unseen feet',opts,()=>{
  const b=calibrated(1,true);
  b.observe(observation({visibility:.1,foot:1}),600);assert.equal(b.ready(600),true);
  assert.equal(b.thr,0);assert.equal(b.brk,.35);
  b.pedal('thrUp');b.observe(observation({visibility:.1,foot:-1}),700);
  assert.ok(Math.abs(b.thr-.1)<1e-10);assert.equal(b.brk,0);
  b.pedal('brkUp');b.observe(observation({visibility:.1}),800);
  assert.equal(b.thr,0);assert.ok(Math.abs(b.brk-.1)<1e-10);
  b.pedal('thrUp');b.hold();b.observe(observation({visibility:.1}),900);
  assert.equal(b.thr,0);assert.equal(b.brk,.35,'new menu clears previous throttle demand');
});
test('automatic calibration records three held desk poses without per-step clicks',opts,()=>{
  for(const mirrored of [false,true]) {
  const b=new ctx.DRVBODY.Body(true), a=new ctx.DRVBODY.AutoCapture(b);a.start();
  for(const [start,head] of [[0,0],[1600,.03],[3200,-.03]]) {
    for(let t=start;t<=start+1500;t+=100){const o=observation({head,visibility:.1});if(mirrored)for(const p of o.poseLandmarks[0])p.x=1-p.x;b.observe(o,t);a.observe(t);}
  }
  assert.equal(a.stage,3);assert.equal(b.calibrated(),true);
  assert.deepEqual(Object.keys(b.samples).sort(),['left','neutral','right']);
  }
});
test('automatic capture resets on missing observations and long frame gaps',opts,()=>{
  const b=new ctx.DRVBODY.Body(true), a=new ctx.DRVBODY.AutoCapture(b);a.start();
  for(let t=0;t<=1000;t+=100){b.observe(observation(),t);a.observe(t);}
  assert.ok(a.progress>.6);
  const missing=observation();missing.poseLandmarks[0][11].visibility=.1;
  b.observe(missing,1100);a.observe(1100);assert.equal(a.progress,0);assert.equal(a.stage,0);
  b.observe(observation(),1200);a.observe(1200);
  b.observe(observation(),4000);a.observe(4000);assert.equal(a.stage,0);assert.equal(a.progress,0);
  for(let t=4100;t<=5500;t+=100){b.observe(observation(),t);a.observe(t);}
  assert.equal(a.stage,1);
  for(let t=5600;t<=8000;t+=100){b.observe(observation(),t);a.observe(t);}
  assert.equal(a.stage,1,'front pose cannot be accepted as a left shoulder check');
  for(let t=8100;t<=10000;t+=100){const o=observation({head:.03});for(const i of [15,16])o.poseLandmarks[0][i].visibility=.1;b.observe(o,t);a.observe(t);}
  assert.equal(a.stage,1,'occluded hands cannot complete a head pose');
  for(let t=10100;t<=12000;t+=100){b.observe(observation({head:-.03}),t);a.observe(t);}
  assert.equal(a.stage,1,'accidental right turn cannot be saved as left');
});
test('one right foot controls mutually exclusive proportional pedals without an accumulating ramp',opts,()=>{
  const b=calibrated();assert.equal(b.ready(500),true);
  for(let t=600;t<=2600;t+=100)b.observe(observation({foot:.5}),t);
  assert.ok(Math.abs(b.thr-(.5-.08)/.92)<1e-10);assert.equal(b.brk,0);
  b.observe(observation({foot:-1}),2700);assert.equal(b.thr,0);assert.ok(Math.abs(b.brk-1)<1e-10);
  b.observe(observation(),2800);assert.equal(b.thr,0);assert.equal(b.brk,0);
});
test('moving the unused left foot cannot accelerate or brake',opts,()=>{
  const b=calibrated(), o=observation();
  for(const i of [27,29,31]) { o.poseLandmarks[0][i].x-=.04;o.poseLandmarks[0][i].y+=.02; }
  b.observe(o,600);assert.equal(b.ready(600),true);assert.equal(b.thr,0);assert.equal(b.brk,0);
});
test('small accepted pedal calibration remains proportional across its neutral boundary',opts,()=>{
  const b=calibrated(.34);
  for(const amount of [.07,.09,.25,.75,.79,1]) {
    b.observe(observation({foot:amount*.34}),600+amount*100);
    const expected=Math.max(0,(amount-.08)/.92);
    assert.ok(Math.abs(b.thr-expected)<1e-10,`${amount}: ${b.thr} expected ${expected}`);
  }
});
test('occluded foot, stale frames and off-calibration foot positions fail closed',opts,()=>{
  const b=calibrated();b.observe(observation({foot:1}),600);assert.ok(b.thr>.99);
  b.observe(observation({foot:1,visibility:.59}),700);assert.equal(b.ready(700),false);assert.equal(b.thr,0);assert.equal(b.brk,.35);
  b.observe(observation({foot:1}),800);assert.equal(b.thr,0,'tracking recovery cannot replay held throttle');
  b.observe(observation(),900);b.observe(observation({foot:1}),1000);assert.ok(b.thr>.99);
  assert.equal(b.ready(1700),false);
  b.observe(observation({foot:2}),1800);assert.equal(b.ready(1800),false);assert.equal(b.thr,0);
});
test('pause requires right foot to return to neutral before throttle is armed again',opts,()=>{
  const b=calibrated();b.hold();b.observe(observation({foot:1}),600);
  assert.equal(b.thr,0);assert.equal(b.brk,.35);
  b.observe(observation(),700);b.observe(observation({foot:1}),800);assert.ok(b.thr>.99);
});
test('calibrated left and right head turns do not steer the car and mirror-size motion remains smaller',opts,()=>{
  const b=calibrated();b.observe(observation({head:.03}),600);assert.ok(Math.abs(b.look+1.9)<1e-10);assert.equal(b.wheel.angle,0);
  b.observe(observation({head:-.03}),700);assert.ok(Math.abs(b.look-1.9)<1e-10);assert.equal(b.wheel.angle,0);
  b.observe(observation({head:.006}),800);assert.ok(Math.abs(b.look)<.5);
});
test('pointing requires an extended index, folded other fingers and fresh visible body reference',opts,()=>{
  const f=ctx.DRVBODY.frame(observation()), h=Array.from({length:21},()=>({x:.5,y:.27}));
  Object.assign(h[0],{y:.29});Object.assign(h[5],{y:.27});Object.assign(h[6],{y:.25});Object.assign(h[8],{y:.23});
  for(const i of [10,14,18])h[i].y=.25;
  for(const i of [12,16,20])h[i].y=.28;
  const c=ctx.DRVBODY.pointing(h,f);assert.ok(c && c.x===.5 && c.y<.4);assert.equal(c.pinched,false);
  h[4]={...h[8]};assert.equal(ctx.DRVBODY.pointing(h,f).pinched,true);
  h[8].y=.285;assert.equal(ctx.DRVBODY.pointing(h,f),null,'a steering fist cannot be a pointer');
  h[4]={...h[8]};assert.ok(ctx.DRVBODY.pointing(h,f,true),'an intentional pinch may bend the index after entering pointer mode');
  assert.equal(ctx.DRVBODY.pointing(h,null),null);
});
test('home-card prompts preserve waiting/recheck conditions and distinguish five-second kerb signalling',opts,()=>{
  const routines=ctx.DRVBODY.ROUTINES;assert.equal(routines.length,4);
  assert.ok(routines[0][1].some(s=>s.includes('五秒')));
  assert.ok(routines[3][1].some(s=>s.includes('不是所有变道')));
  assert.ok(routines[3][1].some(s=>s.includes('等待后重新检查')));
  assert.ok(routines[2][1].some(s=>s.includes('前轮朝前')));
});
test('body look controls reach the existing head-check event path without steering or replacing keyboard input',opts,()=>{
  const carCtx=vm.createContext({});
  for(const name of ['drive-world.js','drive-sim.js'])vm.runInContext(fs.readFileSync(path.join(base,name),'utf8'),carCtx);
  const s=new carCtx.DRVSIM.Sim();s.ctrl={thr:0,brk:.35,steer:0,look:-1.9};
  for(let i=0;i<40;i++)s.stepPlayer(1/60);
  assert.equal(s.heads.length,1);assert.equal(s.heads[0].side,'L');assert.equal(s.p.steer,0);
  s.ctrl=null;s.input.lookR=1;
  for(let i=0;i<65;i++)s.stepPlayer(1/60);
  assert.equal(s.heads.at(-1).side,'R');
});
