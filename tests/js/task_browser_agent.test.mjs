import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import {runInNewContext} from 'node:vm';

const script = readFileSync(new URL('../../apps/public/core/task/pages/browser-agent.js', import.meta.url), 'utf8');

function openPage({supported = true, api} = {}) {
  const tools = [];
  const requests = [];
  const attributes = new Map();
  const buttonEvents = new Map();
  const windowEvents = new Map();
  const button = {
    setAttribute: (key, value) => attributes.set(key, value),
    addEventListener: (event, fn) => buttonEvents.set(event, fn),
  };
  const controls = [];
  runInNewContext(script, {
    AbortController,
    AbortSignal,
    document: {
      modelContext: supported ? {
        registerTool: (tool, options) => tools.push({...tool, signal: options.signal}),
      } : undefined,
      querySelector: () => ({append: control => controls.push(control)}),
      createElement: () => button,
    },
    window: {addEventListener: (event, fn) => windowEvents.set(event, fn)},
    EOS: {api: (path, options) => {
      requests.push(path);
      return api(path, options);
    }},
  });
  return {tools, requests, controls, attributes, buttonEvents, windowEvents};
}

test('requires user opt-in and only returns open agenda titles and due dates', async () => {
  const rows = Array.from({length: 30}, (_, index) => ({
    text: `Task ${index}`, due: '2026-11-27', file: 'private.md', task_ids: ['internal'],
  }));
  const page = openPage({api: async () => ({tasks: rows, count: rows.length})});
  assert.equal(page.controls.length, 1);
  assert.equal(page.attributes.get('aria-pressed'), 'false');
  assert.equal(page.tools.length, 0);
  assert.deepEqual(page.requests, []);

  await page.buttonEvents.get('click')({isTrusted: false});
  assert.equal(page.tools.length, 0);

  await page.buttonEvents.get('click')({isTrusted: true});
  assert.equal(page.attributes.get('aria-pressed'), 'true');
  const [tool] = page.tools;
  assert.equal(tool.annotations.readOnlyHint, true);
  assert.equal(tool.annotations.untrustedContentHint, true);
  await assert.rejects(tool.execute({when: 'not a period'}), /supported due-date period/);
  assert.deepEqual(page.requests, []);

  const result = JSON.parse(JSON.stringify(await tool.execute({when: 'today'})));
  assert.deepEqual(page.requests, ['/task/api/agenda?when=today']);
  assert.deepEqual(result, {
    when: 'today', total: 30, tasks: rows.slice(0, 25).map(({text, due}) => ({title: text, due})),
  });

  await page.buttonEvents.get('click')({isTrusted: true});
  assert.equal(page.attributes.get('aria-pressed'), 'false');
  assert.equal(tool.signal.aborted, true);
  await assert.rejects(tool.execute({when: 'today'}), {name: 'AbortError'});
  assert.equal(page.requests.length, 1);
});

test('leaving the tab revokes a call that is already fetching the agenda', async () => {
  let finish;
  const page = openPage({api: () => new Promise(resolve => { finish = resolve; })});
  await page.buttonEvents.get('click')({isTrusted: true});
  const pending = page.tools[0].execute({when: 'overdue'});
  page.windowEvents.get('pagehide')();
  finish({tasks: [{text: 'Pending', due: '2026-11-26'}], count: 1});
  await assert.rejects(pending, {name: 'AbortError'});
  assert.equal(page.attributes.get('aria-pressed'), 'false');
});

test('forwards the browser invocation abort signal to the agenda request', async () => {
  let requestSignal;
  const page = openPage({api: (_path, {signal}) => {
    requestSignal = signal;
    return new Promise((_resolve, reject) => {
      signal.addEventListener('abort', () => reject(signal.reason), {once: true});
    });
  }});
  await page.buttonEvents.get('click')({isTrusted: true});
  const cancel = new AbortController();
  const pending = page.tools[0].execute({when: 'overdue'}, {signal: cancel.signal});
  cancel.abort();
  assert.equal(requestSignal.aborted, true);
  await assert.rejects(pending, {name: 'AbortError'});
  assert.equal(page.tools[0].signal.aborted, false);
});

test('leaves no controls or tools in browsers without WebMCP', () => {
  const page = openPage({supported: false});
  assert.deepEqual(page.controls, []);
  assert.deepEqual(page.tools, []);
});
