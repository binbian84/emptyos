import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { REPO_ROOT } from './shim.mjs';
const base=path.join(REPO_ROOT,'apps/personal/learner-driver/pages');
const opts={skip:!fs.existsSync(path.join(base,'drive-body.js')) && 'personal app absent'};
const ctx=vm.createContext({});
if(!opts.skip)for(const name of ['drive-camera.js','procedures.js','drive-body.js'])vm.runInContext(fs.readFileSync(path.join(base,name),'utf8'),ctx);
function pose(head=0,mirror=false) {
  const p=Array.from({length:33},()=>({x:.5,y:.5,visibility:1}));
  // Anatomical left ear is on the viewer's right in an unmirrored frontal camera.
  for(const [i,x,y] of [[0,.5+head,.2],[7,.55,.21],[8,.45,.21],[11,.35,.35],[12,.65,.35],[15,.35,.45],[16,.65,.45]])p[i]={x,y,visibility:1};
  if(mirror)for(const point of p)point.x=1-point.x;
  return {poseLandmarks:[p],rightHandLandmarks:[]};
}
function start(mirror=false) {
  const b=new ctx.DRVBODY.Body(true),a=new ctx.DRVBODY.AutoCapture(b);a.start();
  for(let t=0;t<=1500;t+=100){b.observe(pose(0,mirror),t);a.observe(t);}
  assert.equal(a.stage,1);return {b,a};
}
for(const mirror of [false,true])test(`head calibration follows anatomical left/right with mirrored pixels=${mirror}`,opts,()=>{
  const {b,a}=start(mirror);
  for(let t=1600;t<=2300;t+=100){b.observe(pose(-.03,mirror),t);a.observe(t);}
  assert.equal(a.stage,1,'the opposite direction cannot be saved as left');
  for(let t=2400;t<=3100;t+=100){b.observe(pose(.03,mirror),t);a.observe(t);}
  assert.equal(a.stage,2,'a short left glance must finish without a prolonged hold');
  for(let t=3200;t<=3900;t+=100){b.observe(pose(-.03,mirror),t);a.observe(t);}
  assert.equal(a.stage,3);assert.equal(b.calibrated(),true);
  b.observe(pose(.03,mirror),4000);assert.ok(b.look< -1.8);assert.equal(b.wheel.angle,0);
  b.observe(pose(-.03,mirror),4100);assert.ok(b.look>1.8);assert.equal(b.wheel.angle,0);
});
test('natural head amplitude jitter in one direction completes and records an averaged calibration',opts,()=>{
  const {b,a}=start();
  for(let t=1600;t<=2300;t+=100){b.observe(pose(t%200===0?.018:.04),t);a.observe(t);}
  assert.equal(a.stage,2,'amplitude variation must not continuously restart the turn timer');
  assert.ok(b.samples.left.head>.06 && b.samples.left.head<.13,'store a representative range, not the last noisy frame');
});
test('head calibration requires a continuous correct turn and resets on missing or wrong-side frames',opts,()=>{
  const {b,a}=start();
  for(let t=1600;t<=1900;t+=100){b.observe(pose(.03),t);a.observe(t);}
  b.observe(pose(-.03),2000);a.observe(2000);assert.equal(a.progress,0);
  for(let t=2100;t<=2400;t+=100){b.observe(pose(.03),t);a.observe(t);}
  assert.equal(a.stage,1,'time on opposite sides cannot be accumulated');
  const missing=pose(.03);missing.poseLandmarks=[];b.observe(missing,2500);a.observe(2500);
  assert.equal(a.progress,0);assert.equal(a.stage,1);
  for(let t=2600;t<=3300;t+=100){b.observe(pose(.03),t);a.observe(t);}
  assert.equal(a.stage,2);
});
