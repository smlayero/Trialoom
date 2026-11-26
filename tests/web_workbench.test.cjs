const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const read = path => readFileSync(join(__dirname, '..', path), 'utf8');
const source = read('src/trialoom/web/dist/app.js');

async function openWorkbench(template, entry) {
  const elements = { '#main': {}, '#sample-plan': {}, '#capability-check': {} };
  const requests = [];
  const context = vm.createContext({
    document: { querySelector: id => elements[id] || null },
    location: { origin: 'http://127.0.0.1:7324' },
    fetch: async (path, options) => {
      requests.push(options.method);
      return { ok: true, json: async () => template };
    },
  });
  vm.runInContext(source.slice(0, source.indexOf('document.addEventListener("click"')), context);
  const state = vm.runInContext('state', context);
  state.token = 'test';
  if (entry) state.environments.push({ environment: 'private:example', ...entry });
  vm.runInContext('navigate = renderWorkbench', context);
  await context.selectEnvironment('private:example');
  return { context, state, elements, requests };
}

test('old ticket template blocks a calendar-only declaration before model preflight', async () => {
  const template = JSON.parse(read('examples/environments/ticket-triage-scored.json'));
  const { context, state, elements, requests } = await openWorkbench(template);
  Object.assign(state.model, { capability_mode: 'declared', capabilities: 'calendar.create' });
  const button = {};
  elements['#run-error'] = { isConnected: true };
  vm.runInContext('toast = () => {}', context);
  await context.submitRun({ preventDefault() {}, target: { isConnected: true, querySelector: () => button } });
  assert.match(elements['#capability-check'].textContent, /缺少声明能力：support.triage/);
  assert.match(elements['#run-error'].textContent, /更换环境/);
  assert.deepEqual(requests, ['GET']);
  state.model.capabilities = 'support.triage';
  assert.equal(context.renderCapabilityCheck().length, 0);
});

test('workbench uses the catalog capability summary and the highest per-flow sample gate', async () => {
  const template = JSON.parse(read('examples/environments/support-workflows.json'));
  template.test_points[1].definition.scoring.minimum_runs = 11;
  const { context, state, elements } = await openWorkbench(template, { required_capabilities: ['catalog.tag'] });
  assert.match(elements['#main'].innerHTML, /环境要求：catalog\.tag/);
  assert.equal(state.model.repeat, 10);
  assert.match(elements['#sample-plan'].textContent, /至少需要 11 轮，本次计划 10 轮/);
  assert.match(elements['#sample-plan'].textContent, /仍差 1 轮.*trialoom assess/);
  state.model.repeat = '8';
  context.renderSamplePlan();
  assert.match(elements['#sample-plan'].textContent, /仍差 3 轮/);
  state.model.mode = 'agent';
  context.renderWorkbench();
  assert.match(elements['#sample-plan'].textContent, /本次计划 1 轮.*仍差 10 轮/);
});
