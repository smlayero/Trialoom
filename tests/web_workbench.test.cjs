const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const read = path => readFileSync(join(__dirname, '..', path), 'utf8');
const source = read('src/trialoom/web/dist/app.js');

function accountView(replies) {
  const elements = new Map();
  const storage = new Map();
  const requests = [];
  const context = vm.createContext({
    location: new URL('http://127.0.0.1/'),
    URLSearchParams,
    document: {
      querySelector(id) {
        if (!elements.has(id)) elements.set(id, {
          classList: { toggle() {} },
          showModal() { this.open = true; }, close() { this.open = false; },
          replaceChildren() { this.innerHTML = ''; },
        });
        return elements.get(id);
      },
      querySelectorAll: () => [],
    },
    sessionStorage: {
      getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value),
      removeItem: key => storage.delete(key),
    },
    fetch: async (path, options) => {
      requests.push({ path, ...options });
      const reply = replies[path];
      assert.ok(reply, `unexpected request to ${path}`);
      return { ok: true, json: async () => reply };
    },
  });
  vm.runInContext(source.slice(0, source.indexOf('document.addEventListener("click"')), context);
  return { context, elements, requests, state: vm.runInContext('state', context) };
}

test('automatic history refresh keeps expanded pages and requests only suite summaries', async () => {
  const rows = Array.from({ length: 101 }, (_, i) => ({
    space_id: String(i).padStart(32, '0'), scenario: 'create', status: 'PASS',
  }));
  const cursor = rows[99].space_id;
  const { context, requests, state } = accountView({
    '/v1/spaces?limit=100': { spaces: rows.slice(0, 100), next_cursor: cursor },
    ['/v1/spaces?limit=100&after=' + cursor]: { spaces: rows.slice(100), next_cursor: null },
    '/v1/suites/history': { suites: [] },
  });
  let tick;
  context.setInterval = fn => { tick = fn; };
  const timer = source.indexOf('setInterval(async () => {');
  vm.runInContext(source.slice(timer, source.indexOf('state.page = titles[location.hash', timer)), context);
  Object.assign(state, { account: { id: 'owner' }, restoringAccount: false, page: 'spaces' });
  await tick();
  assert.equal(state.spaces.length, 100);
  const fetch = context.fetch;
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  let delayFirstPage = true;
  context.fetch = async (path, options) => {
    if (delayFirstPage && path === '/v1/spaces?limit=100') {
      delayFirstPage = false;
      await gate;
    }
    return fetch(path, options);
  };
  const slowRefresh = tick();
  await context.handleAction('more-spaces', { dataset: {} });
  assert.equal(state.spaces.length, 101);
  release();
  await slowRefresh;
  assert.equal(state.spaces.length, 101);
  await tick();
  assert.deepEqual(Array.from(state.spaces, row => row.space_id), rows.map(row => row.space_id));
  assert.equal(state.nextCursor, null);
  assert.ok(requests.every(r => !r.path.endsWith('/result') && r.path !== '/v1/suites'));
});

test('opening a community link loads the exact version without creating a run or a private copy', async () => {
  const definition = {
    name: 'Original release', description: 'Support workflows',
    test_points: ['billing', 'technical'].map(id => ({
      id, name: id, definition: { expected_claim: 'completed', scenario: { task: id, assertions: [1] } },
    })),
  };
  const { context, state, requests } = accountView({ '/v1/community/support/v/1': definition });
  state.account = { id: 'reader' };
  context.location.search = '?community=support&revision=1';
  await context.openLinkedRelease();
  assert.equal(state.page, 'workbench');
  assert.equal(state.selected.communityVersion, '1');
  assert.equal(state.selected.info.name, definition.name);
  assert.equal(state.selected.info.test_points.length, 2);
  assert.deepEqual(requests.map(r => [r.method, r.path]), [['GET', '/v1/community/support/v/1']]);
});

test('the editor shows scores and failed goals from actual reference runs', async () => {
  const reference = {
    actions: [{ tool: 'route', arguments: { value: 'billing' } }],
    claim: 'completed', score: 100, qualified: true, unmet: [], blockers: [],
  };
  const { context, elements, state } = accountView({
    '/v1/environments/rehearse': { rehearsal: [{
      workflow: 'billing-flow', status: 'VERIFIED', positive: reference,
      negative: { ...reference, qualified: false, score: 25, unmet: ['Correct queue'], blockers: ['score'] },
    }] },
  });
  state.account = { id: 'owner' };
  context.readEditor = () => ({ test_points: [] });
  context.document.querySelector('#rehearsal-results').isConnected = true;
  await context.validateDraft(false);
  const html = elements.get('#rehearsal-results').innerHTML;
  assert.match(html, /billing-flow/);
  assert.match(html, /100 分/);
  assert.match(html, /25 分/);
  assert.match(html, /Correct queue/);
});

test('local workspace opens without asking for an access key and respects sign-out', async () => {
  const local = { id: 'local-owner', name: 'local', administrator: false };
  const { context, elements, requests } = accountView({
    '/v1/session': { account: null, local_login: true },
    '/v1/session/local': { account: local, local_login: true },
    '/v1/session/logout': { account: null, local_login: true },
    '/v1/environment-suites': { environments: [], single_points: [] },
    '/v1/spaces?limit=100': { spaces: [] },
    '/v1/suites/history': { suites: [] },
  });
  await context.restoreAccount();
  assert.deepEqual(requests.slice(0, 2).map(r => [r.path, r.method]), [
    ['/v1/session', 'GET'], ['/v1/session/local', 'POST'],
  ]);
  const market = requests.find(r => r.path === '/v1/environment-suites');
  assert.equal(market.headers['X-Trialoom-Account'], local.id);
  assert.equal(market.headers.Authorization, undefined);
  assert.equal(elements.get('#account-state').textContent, '本机账户');
  assert.equal(elements.get('#admin-nav').hidden, true);
  assert.match(elements.get('#main').innerHTML, /可加载环境/);

  await context.changeSession('/v1/session/logout', {});
  await context.restoreAccount();
  assert.equal(requests.filter(r => r.path === '/v1/session/local').length, 1);
  assert.match(elements.get('#main').innerHTML, /使用本机账户/);
});

test('team accounts show login and reserve member controls for administrators', async () => {
  const administrator = { id: 'admin-owner', name: 'alice', enabled: true, administrator: true };
  const member = { id: 'member-owner', name: '<member>', enabled: false, administrator: false };
  const { context, elements, requests, state } = accountView({
    '/v1/session': { account: null, local_login: false },
    '/v1/accounts': { accounts: [administrator, member] },
  });
  await context.restoreAccount();
  assert.equal(requests.length, 1);
  context.openAccount();
  assert.match(elements.get('#account-content').innerHTML, /账号名/);
  assert.match(elements.get('#account-content').innerHTML, /访问密钥/);

  state.account = { ...member, enabled: true };
  context.render();
  assert.equal(elements.get('#admin-nav').hidden, true);
  context.openAccount();
  assert.doesNotMatch(elements.get('#account-content').innerHTML, /data-action="users"/);

  state.account = administrator;
  state.page = 'users';
  await context.refreshMembers();
  context.render();
  assert.equal(elements.get('#admin-nav').hidden, false);
  assert.match(elements.get('#main').innerHTML, /创建账户/);
  assert.match(elements.get('#main').innerHTML, /&lt;member&gt;/);
  assert.match(elements.get('#main').innerHTML, /已停用/);
  assert.match(elements.get('#main').innerHTML, /重置密钥/);
});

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
  state.account = { id: 'test-owner', name: 'tester' };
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

test('market searches and loads a whole environment and keeps private points below the catalog', async () => {
  const template = JSON.parse(read('examples/environments/support-workflows.json'));
  const elements = {
    '#main': {}, '#environment-cards': {}, '#single-points': {}, '#details-content': {},
    '#details-dialog': { showModal() {} },
  };
  const replies = {
    '/v1/spaces?limit=100': { spaces: [] }, '/v1/suites/history': { suites: [] },
    '/v1/environment-suites/support': { definition: template },
  };
  const context = vm.createContext({
    document: { querySelector: id => elements[id] || null },
    location: { origin: 'http://127.0.0.1:7324' },
    fetch: async path => {
      assert.ok(replies[path], `unexpected request to ${path}`);
      return { ok: true, json: async () => replies[path] };
    },
  });
  vm.runInContext(source.slice(0, source.indexOf('document.addEventListener("click"')), context);
  const state = vm.runInContext('state', context);
  state.account = { id: 'test-owner', name: 'tester' };
  const suite = context.packageInfo(template, 'support', { visibility: 'preset' });
  replies['/v1/environment-suites'] = {
    environments: [{ ...suite, engine: 'records' }],
    single_points: [{ environment: 'private:example', visibility: 'private', name: '我的单点用例' }],
  };
  await context.refresh();
  state.search = suite.test_points[1].name;
  context.renderMarket();
  assert.match(elements['#main'].innerHTML, /1<small>套可加载环境/);
  assert.equal((elements['#environment-cards'].innerHTML.match(/<article /g) || []).length, 1);
  assert.match(elements['#environment-cards'].innerHTML, /data-ref="support">加载整套/);
  assert.equal(elements['#single-points'].hidden, true);

  await context.detail('support');
  assert.equal((elements['#details-content'].innerHTML.match(/<details>/g) || []).length, 3);
  vm.runInContext('navigate = () => {}', context);
  await context.selectEnvironment('support');
  assert.equal(state.selected.definition.test_points.length, 3);

  state.search = '';
  state.filter = 'private';
  context.renderCards();
  assert.doesNotMatch(elements['#environment-cards'].innerHTML, /<article /);
  assert.equal(elements['#single-points'].hidden, false);
  assert.match(elements['#single-points'].innerHTML, /我的单点用例/);
});

test('guided editor adds, edits and removes a scored tool order condition', () => {
  const draft = JSON.parse(read('examples/environments/support-workflows.json'));
  const elements = {
    '#main': {}, '#simple-name': { value: draft.name },
    '#simple-case': { value: draft.test_points[0].name },
    '#simple-task': { value: draft.test_points[0].definition.scenario.task },
  };
  const selections = [];
  const context = vm.createContext({
    draft, structuredClone, crypto: { randomUUID: () => 'order-rule' },
    document: {
      querySelector: id => elements[id] || null,
      querySelectorAll: selector => selector === '[data-order-index]' ? selections : [],
    },
  });
  vm.runInContext(source.slice(0, source.indexOf('document.addEventListener("click"')), context);
  vm.runInContext('state.draft = draft; renderEditor()', context);
  assert.match(elements['#main'].innerHTML, /添加工具调用顺序/);
  context.addToolOrder();
  assert.match(elements['#main'].innerHTML, /data-order-index="4".*data-order-field="before"/);
  selections.push({ dataset: { orderIndex: '4', orderField: 'after' }, value: 'close_ticket' });
  const definition = context.readGuided().test_points[0].definition;
  assert.deepEqual(definition.scenario.assertions[4], {
    kind: 'tool_order', before: 'read_ticket', after: 'close_ticket',
  });
  assert.equal(definition.scoring.goals[4].critical, true);
  assert.match(context.renderPointEditor(definition), /data-field="after" required value="close_ticket"/);
  context.removeToolOrder(4);
  assert.doesNotMatch(elements['#main'].innerHTML, /data-order-index/);
  assert.equal(vm.runInContext('state.draft.test_points[0].definition.scoring.goals.length', context), 4);
});

test('tool order report explains a late prerequisite using the actual step numbers', () => {
  const evidence = {
    check: {
      kind: 'tool_order', passed: false,
      expected: { before: 'read_ticket', after: 'assign_queue' },
      actual: { before_step: 2, first_after_step: 1, successful_after_step: 1 },
    },
    changed_steps: [],
  };
  const context = vm.createContext({ document: { querySelector: () => ({}) } });
  vm.runInContext(source.slice(0, source.indexOf('document.addEventListener("click"')), context);
  const html = context.renderGoalEvidence(evidence);
  assert.match(html, /首次后置调用发生在前置工具成功之前/);
  assert.match(html, /前置成功：第 2 步/);
  assert.match(html, /首次后置调用：第 1 步/);
});
