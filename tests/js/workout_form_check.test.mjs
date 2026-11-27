import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { loadStatic, REPO_ROOT } from './shim.mjs';

const REL = 'apps/personal/workout/pages/form-check-logic.js';
const present = fs.existsSync(path.join(REPO_ROOT, REL));
const logic = present ? loadStatic(REL).SquatCoachLogic : null;

function sample(time, pose = 'stand', visible = true) {
  const landmarks = Array.from({ length: 33 }, () => ({ x: 0, y: 0, visibility: 0 }));
  const points = pose === 'stand'
    ? [[0.5, 0.2], [0.5, 0.4], [0.5, 0.6], [0.5, 0.8]]
    : [[0.55, 0.37], [0.58, 0.65], [0.5, 0.63], [0.5, 0.82]];
  [11, 23, 25, 27].forEach((index, n) => {
    landmarks[index] = { x: points[n][0], y: points[n][1], visibility: visible ? 0.95 : 0.1 };
  });
  return { time, width: 600, height: 600, landmarks };
}

test('personal Workout form logic loads', { skip: !present }, () => {
  assert.equal(typeof logic.analyzeSamples, 'function');
});

test('standing, descent, and return count as one rep with a replay point', { skip: !present }, () => {
  const report = logic.analyzeSamples([
    sample(0), sample(0.2), sample(0.4, 'bottom'),
    sample(0.6, 'bottom'), sample(0.8), sample(1),
  ]);
  assert.equal(report.reps.length, 1);
  assert.equal(report.reps[0].bottomTime, 0.4);
  assert.ok(report.reps[0].kneeAngle < 135);
  assert.equal(report.reps[0].cues.length >= 1, true);
  assert.equal(report.limitedVisibility, false);
});

test('partial motion and a descent without a standing return are not reps', { skip: !present }, () => {
  const partial = [sample(0), sample(0.2), sample(0.4)];
  assert.equal(logic.analyzeSamples(partial).reps.length, 0);
  const unfinished = [sample(0), sample(0.3, 'bottom'), sample(0.6, 'bottom')];
  assert.equal(logic.analyzeSamples(unfinished).reps.length, 0);
});

test('missing landmarks are reported as limited visibility', { skip: !present }, () => {
  const report = logic.analyzeSamples([
    sample(0), sample(0.2, 'bottom', false), sample(0.4, 'bottom', false),
    sample(0.6, 'bottom', false), sample(0.8),
  ]);
  assert.equal(report.limitedVisibility, true);
  assert.equal(report.validCount, 2);
  assert.equal(report.reps.length, 0);
});

test('a long gap cannot join two halves of a rep', { skip: !present }, () => {
  const report = logic.analyzeSamples([
    sample(0), sample(0.2, 'bottom'), sample(1.2),
  ]);
  assert.equal(report.reps.length, 0);
});

test('a hidden frame cannot bridge descent to a standing return', { skip: !present }, () => {
  const report = logic.analyzeSamples([
    sample(0), sample(1 / 6, 'bottom'),
    sample(2 / 6, 'bottom', false), sample(3 / 6, 'bottom', false),
    sample(4 / 6, 'bottom', false), sample(5 / 6),
  ]);
  assert.equal(report.reps.length, 0);
});

test('replay uses the hip landmark lowest in the frame, even if the knee moved', { skip: !present }, () => {
  const laterBottom = sample(0.6, 'bottom');
  laterBottom.landmarks[23] = { x: 0.6, y: 0.67, visibility: 0.95 };
  laterBottom.landmarks[25] = { x: 0.5, y: 0.72, visibility: 0.95 };
  const report = logic.analyzeSamples([
    sample(0), sample(0.2), sample(0.4, 'bottom'), laterBottom, sample(0.8),
  ]);
  assert.equal(report.reps.length, 1);
  assert.equal(report.reps[0].bottomTime, 0.6);
});
