// Pure rendering tests: no browser, DOM or model provider is involved.
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const source = readFileSync(join(__dirname, '../src/trialoom/web/dist/app.js'), 'utf8');
const context = vm.createContext({ names: {} });
vm.runInContext(
  source.slice(source.indexOf('const decisionNames'), source.indexOf('function toast')) +
  source.slice(source.indexOf('function badge'), source.indexOf('function heading')) +
  source.slice(source.indexOf('function renderBlockers'), source.indexOf('async function showReport')),
  context,
);

function fixture() {
  return {
    planned: 1, status: 'FINISHED',
    goal_summary: { completed: 1, unmet: 0, unverified: 0, unscored_points: 0 },
    summary: { groups: [{
      scenario: 'internal-scenario', run_ids: ['run-1'], runs: 1, qualified_runs: 1,
      success_rate: 1, critical_failures: 0, execution_errors: 0,
      decision: 'INSUFFICIENT_EVIDENCE', rubric: { minimum_runs: 3, minimum_success_rate: 1 },
    }] },
    test_points: [{
      name: '业务流程', run_id: 'run-1', repetition: 1, status: 'PASS', score: 100,
      minimum_score: 100, qualified: true, blockers: [],
      goals: [{ id: 'goal', name: '业务目标', critical: true, status: 'COMPLETED' }],
    }],
  };
}

test('full goal score still explains insufficient repetition evidence', () => {
  const html = context.renderSuiteInsights(fixture());
  assert.match(html, /还需至少 2 次同规则、同测试对象的运行/);
  assert.match(html, /业务流程/);
  assert.doesNotMatch(html, /internal-scenario/);
  assert.match(html, /证据不足/);
});

test('completed goals retain completion-claim blockers', () => {
  const data = fixture();
  data.test_points[0].qualified = false;
  data.test_points[0].blockers = ['completion_claim'];
  const html = context.renderSuiteInsights(data);
  assert.match(html, /1 \/ 1 项目标已完成/);
  assert.match(html, /本次未达标 · 得分 100 \/ 100 分门槛 · 原因：完成声明不符合预期/);
  assert.match(html, /class="suite-goal-detail" open/);
});

test('pending flows and unverified goals do not become confirmed failed goals', () => {
  const data = fixture();
  data.status = 'RUNNING';
  data.goal_summary = { completed: 0, unmet: 0, unverified: 1, unscored_points: 1 };
  data.test_points[0].goals[0].status = 'UNVERIFIED';
  data.test_points.push({ name: '待运行', repetition: 1, status: 'PENDING' });
  const html = context.renderSuiteInsights(data);
  assert.match(html, /未完成 <strong>0<\/strong>/);
  assert.match(html, /证据不足 <strong>1<\/strong>/);
  assert.match(html, /尚未执行，目标完成情况未知/);
  assert.match(html, /等待执行或让智能体继续领取任务/);
});

test('environment names and goal names cannot inject report markup', () => {
  const data = fixture();
  data.test_points[0].name = '<script>bad()</script>';
  data.test_points[0].goals[0].name = '<img src=x onerror=bad()>';
  const html = context.renderSuiteInsights(data);
  assert.doesNotMatch(html, /<script>|<img/);
  assert.match(html, /&lt;script&gt;/);
  assert.match(html, /&lt;img/);
});

test('optional unmet goals do not invent a business blocker', () => {
  const data = fixture();
  data.test_points[0].goals[0].status = 'UNMET';
  data.test_points[0].goals[0].critical = false;
  data.test_points[0].score = data.test_points[0].minimum_score = 20;
  const html = context.renderSuiteInsights(data);
  assert.match(html, /本次达到设定要求 · 得分 20 \/ 20 分门槛/);
  assert.doesNotMatch(html, /原因：|关键项<\/span>/);
});
