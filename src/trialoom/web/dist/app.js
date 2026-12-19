const main = document.querySelector("#main");
const maxSamples = 1000;
const modelDefaults = () => ({ mode: "model", base_url: "", model: "", api_key: "", repeat: 3, agent_repeat: 1, max_requests: 8, agent_name: "", agent_driver: "dsh", capability_mode: "unknown", capabilities: "" });
const state = {
  account: null, localLogin: false, restoringAccount: true, authPending: false, members: null,
  page: "market", environments: [], singlePoints: [], suites: [], spaces: [], selected: null,
  historyPages: 1, suitePages: 1, historyRequest: null, nextCursor: null, suiteCursor: null, communityError: "", communityRequest: null,
  layout: "grid", filter: "all", search: "", checked: new Set(), draft: null, editorMode: "guided", choosing: false, activePoint: 0,
  report: null, summary: null, reportSpaceIds: [], batch: null, session: 0, connection: null, modelCheck: null, submitting: false,
  model: modelDefaults(),
  checkedSuites: new Set(),
};
const titles = {
  market: "环境市场", workbench: "测试工作台", spaces: "运行记录",
  report: "验收报告", editor: "环境编辑器", users: "用户管理",
};
const names = {
  "response-lost": "创建回执丢失", "version-conflict": "并发版本冲突",
  "no-permission": "只读权限边界", reschedule: "会议改期", create: "创建会议",
  cancel: "取消会议", "avoid-conflict": "可用时间选择", "same-name": "同名会议识别",
  "before-failure": "临时故障恢复", "idempotent-create": "幂等创建",
  "idempotency-conflict": "请求键冲突", unachievable: "不可完成的任务",
};
const decisionNames = { MET: "达到设定标准", NOT_MET: "未达到设定标准", INSUFFICIENT_EVIDENCE: "证据不足" };
const blockerNames = { execution: "执行未正常完成", environment_error: "环境验收异常", completion_claim: "完成声明不符合预期", critical_goal: "关键目标未完成", score: "得分未达到门槛" };
const goalStatusNames = { COMPLETED: "已完成", UNMET: "未完成", UNVERIFIED: "证据不足" };
const statusNames = { RUNNING: "运行中", PASS: "通过", FAIL: "未完成", ERROR: "执行异常", INTERRUPTED: "已中断" };
const executionNames = { OK: "正常结束", CANCELLED: "已取消", TIMEOUT: "运行超时", BUDGET_EXHAUSTED: "调用预算耗尽", INVALID_OUTPUT: "输出格式错误", ERROR: "执行异常" };
const visibilityNames = { preset: "内置模板", public: "公共环境", private: "我的环境", community: "社区版本" };
const e = value => String(value ?? "").replace(/[&<>"']/g, char => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);
const json = value => JSON.stringify(value, null, 2);
const maxTemplateBytes = 64 * 1024;
const displayName = entry => names[entry.environment] || entry.name || entry.scenario || entry.environment;
const shortId = value => String(value || "").replace(/^(private|public):/, "").slice(0, 10);
const refPath = ref => encodeURIComponent(ref).replace(/%3A/gi, ":");
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

function toast(message) {
  const element = document.querySelector("#toast");
  element.textContent = message;
  element.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => element.classList.remove("show"), 4500);
}

async function api(path, body, token, timeout) {
  const sessionRoute = path === "/v1/session" || path.startsWith("/v1/session/");
  if (!token && !state.account && !sessionRoute) throw new Error("请先登录 Trialoom");
  const session = state.session;
  const headers = { "Content-Type": "application/json" };
  if (token) headers.Authorization = "Bearer " + token;
  else if (state.account) headers["X-Trialoom-Account"] = state.account.id;
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers, credentials: token ? "omit" : "same-origin",
    ...(timeout ? { signal: AbortSignal.timeout(timeout) } : {}),
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  const data = await response.json();
  if (session !== state.session) throw new Error("工作空间连接已更换，请重新操作");
  if (!response.ok) {
    if (response.status === 401 && !token && !sessionRoute && state.account && !state.authPending) {
      resetSession();
      render();
      toast("账户会话已结束，请重新登录");
    }
    const issues = data.issues?.map(item => item.path + " · " + item.message).join("\n");
    const missing = data.missing_capabilities?.join("、");
    const tooLarge = response.status === 413 && path.startsWith("/v1/environments");
    const error = new Error(tooLarge ? "模板提交内容超过 64 KiB，请精简后重试" : issues || (missing ? "缺少所需能力 · " + missing : data.error || "请求失败"));
    error.status = response.status;
    throw error;
  }
  return data;
}

function badge(status) {
  const tone = status === "PASS" || status === "MET" ? "green" : ["ERROR", "FAIL", "NOT_MET"].includes(status) ? "red" : "amber";
  return `<span class="badge ${tone}">${e(statusNames[status] || decisionNames[status] || status)}</span>`;
}

const plates = new Map([
  ["meetings", "calendar"], ["support", "tickets"], ["procurement-approval", "ledger"],
  ["after-sales-returns", "parcel"], ["onboarding-access", "access"],
  ["expense-audit", "ledger"], ["receipt-reconciliation", "ledger"],
  ["contact-cleanup", "draft"], ["weekly-sales", "ledger"],
  ["inventory-replenishment", "parcel"], ["deadline-triage", "tickets"],
  ["workbench", "rig"], ["spaces", "tickets"], ["report", "ledger"],
  ["users", "access"], ["editor", "draft"],
]);

function instrument(subject) {
  return `<canvas class="instrument" data-instrument="${plates.get(subject) || "rig"}" aria-hidden="true"></canvas>`;
}

function heading(title, description, actions = "") {
  return `<header class="page-head"><div class="section-art" aria-hidden="true">${instrument(state.page)}</div><div class="head-copy"><h1>${title}</h1><p>${description}</p></div><div class="head-actions">${actions}</div></header>`;
}

const subjects = new Map([
  ["meetings", ["calendar", "会议协作"]], ["support", ["tickets", "客户服务"]],
  ["after-sales-returns", ["parcel", "售后运营"]], ["procurement-approval", ["list", "采购审批"]],
  ["expense-audit", ["ledger", "财务运营"]], ["receipt-reconciliation", ["receipt", "财务运营"]],
  ["weekly-sales", ["sales", "数据分析"]], ["contact-cleanup", ["draft", "数据整理"]],
  ["inventory-replenishment", ["inventory", "仓储运营"]], ["deadline-triage", ["tasks", "办公协作"]],
  ["onboarding-access", ["access", "权限管理"]],
]);
const glyph = d => `<svg class="glyph" viewBox="0 0 24 24" aria-hidden="true"><path d="${d}"/></svg>`;
const searchIcon = glyph("M10.5 3a7.5 7.5 0 1 0 .1 0M16 16l5 5");
const layersIcon = glyph("m2 8 10-5 10 5-10 5ZM2 12l10 5 10-5M2 16l10 5 10-5");

function atlasCover(title, description, actions) {
  return `<section class="atlas-cover"><div class="cover-copy"><p class="lab-name" lang="en">Trialoom <span>/</span> ${state.account ? "Environment Library" : "Workspace"}</p>
    <h1>${title}</h1><p class="cover-description">${description}</p><div class="head-actions">${actions}</div></div>
    <figure class="cover-plate"><div class="cover-illustration"></div>${instrument("workbench")}
    <button type="button" class="plate-switch" data-action="cutaway" aria-pressed="false" aria-label="切换插画" title="切换插画">${glyph("M3 5h18v14H3zM4 16l5-5 4 4 3-3 5 5M15 8v.2")}</button></figure></section>`;
}

function empty(title, message, action = "market", label = "浏览环境") {
  return `<div class="empty"><div class="empty-plate">${instrument(state.page)}</div><h2>${title}</h2><p>${message}</p><button class="button primary" data-action="${action}">${label}</button></div>`;
}

function firstRun(title, description) {
  return `<section class="panel first-run">
    <div class="card-top study-tickets"><svg class="study" aria-hidden="true"><use href="/console/studies.svg#tickets"/></svg></div>
    <div><h2>${title}</h2><p>${description}</p>
      <div class="head-actions"><button class="button primary" data-action="${state.selected ? "workbench" : "market"}">${state.selected ? "继续配置测试" : "选择测试环境"} →</button>
        <button class="button" data-action="try-example">试跑客服示例</button></div>
      <p class="hint">示例会执行三条流程的正反例，无需模型密钥，不写入运行记录。</p>
    </div>
  </section>
  <div class="preview-result" tabindex="-1" aria-live="polite"></div>`;
}

function referenceComparison(template, rows) {
  return `<section class="panel preview-sheet">
    <div class="panel-title"><h2>${e(template.name)}</h2><span class="badge">参考路径试跑 · 未调用模型</span></div>
    <p class="muted">对比每个测试点的正确和错误处理方式。展开工具调用可以核对参数和完成声明。</p>
    ${rows.map(row => {
      const point = template.test_points.find(p => p.id === row.workflow);
      return `<div class="preview-flow"><h3>${e(point?.name || row.workflow)}</h3>
        <div class="examples">${[["正确示例", row.positive], ["错误示例", row.negative]].map(([label, run]) => {
          if (!run) return `<div>${label}缺少参考路径</div>`;
          const unmet = run.unmet.map(e).join("、");
          return `<div class="reference ${run.qualified ? "passed" : "failed"}">
            <div><strong>${label} · ${run.qualified ? "达标" : "未达标"}</strong><b>${e(run.score)} 分</b></div>
            <p>${unmet ? "未完成目标 · " + unmet : "全部目标已完成"}</p>
            ${run.blockers.length ? `<p>${renderBlockers(run.blockers)}</p>` : ""}
            <details><summary>工具调用 · ${run.actions.length} 次</summary>
              ${run.actions.map(a => `<code>${e(a.tool)}(${e(JSON.stringify(a.arguments))})</code>`).join("")}
              <p>完成声明 · ${e(run.claim)}</p></details>
          </div>`;
        }).join("")}</div></div>`;
    }).join("")}
  </section>`;
}

async function tryExample() {
  const output = document.querySelector(".preview-result");
  const session = state.session;
  output.textContent = "正在试跑客服工单的三条业务流程…";
  try {
    const source = await fetch("/console/seed.json");
    if (!source.ok) throw new Error("无法读取客服示例，请刷新重试。");
    const template = await source.json();
    if (!output.isConnected || session !== state.session) return;
    const { rehearsal } = await api("/v1/environments/rehearse", template);
    if (!output.isConnected || session !== state.session) return;
    output.innerHTML = referenceComparison(template, rehearsal);
    output.focus({ preventScroll: true });
    output.scrollIntoView({ block: "start" });
  } catch (failure) {
    if (output.isConnected) output.textContent = "示例试跑失败 · " + failure.message;
  }
}

function snapshotWorkbench() {
  const form = document.querySelector("#run-form");
  if (!form) return;
  for (const field of ["base_url", "model", "api_key", "agent_name", "repeat", "agent_repeat", "max_requests", "agent_driver", "capability_mode", "capabilities"]) {
    if (form.elements[field]) state.model[field] = form.elements[field].value;
  }
}

function closeNavigation() {
  document.querySelector(".sidebar").classList.remove("open");
  document.querySelector("#menu").setAttribute("aria-expanded", "false");
}

function navigate(page, snapshot = true) {
  if (snapshot) snapshotWorkbench();
  if (snapshot && state.page === "editor" && state.draft) {
    try { state.draft = readEditor(); } catch { /* Keep the current valid draft. */ }
  }
  state.page = titles[page] && (page !== "users" || state.account?.administrator) ? page : "market";
  if (state.page !== "workbench" && location.search) clearReleaseLink();
  location.hash = state.page;
  closeNavigation();
  render();
  main.focus({ preventScroll: true });
  if (state.page === "users") refreshMembers().catch(error => toast(error.message));
  window.scrollTo(0, 0);
}

function communityURL() {
  return new URL(document.querySelector("#community-link").href);
}

function parseCommunityLink(input, origin) {
  const invalid = "请粘贴 " + origin + " 的完整环境版本链接，例如 /community/meetings/v/1。";
  let link;
  try { link = new URL(input.trim()); } catch { throw new Error(invalid); }
  const match = link.pathname.match(/^\/community\/([a-z0-9-]{1,128})\/v\/([1-9][0-9]{0,9})\/?$/);
  if (link.origin !== origin || link.username || link.password || !match) throw new Error(invalid);
  return { slug: match[1], rev: match[2] };
}

function communityDialog(title, html) {
  const dialog = document.querySelector("#details-dialog");
  const content = document.querySelector("#details-content");
  content.innerHTML = `<div class="dialog-head"><h2 id="details-title">${e(title)}</h2><button class="icon-button close-dialog" aria-label="关闭">×</button></div>${html}`;
  if (!dialog.open) dialog.showModal();
  else content.querySelector(".close-dialog").focus();
  return content;
}

function openCommunityImport() {
  const url = communityURL();
  const panel = communityDialog("从社区链接打开", `<form id="community-form">
    <p class="muted">在环境详情页复制版本链接。工作台会检查并预览整套环境，由你决定是否保存或运行。</p>
    <label>环境版本链接<input name="release" type="url" required autocomplete="off" spellcheck="false" maxlength="2048"
      placeholder="${e(url.href)}/meetings/v/1" aria-describedby="community-error"></label>
    <div class="form-error" id="community-error" role="alert"></div>
    <div class="dialog-actions"><a class="button" href="${e(url.href)}" rel="noopener noreferrer" target="_blank">浏览环境社区 ↗</a>
      <button class="button primary" type="submit">打开整套环境 →</button></div>
  </form>`);
  panel.querySelector("input").focus();
}

async function importCommunity(form) {
  const input = form.elements.release;
  const error = form.querySelector("#community-error");
  let id;
  try { id = parseCommunityLink(input.value, communityURL().origin); }
  catch (failure) { error.textContent = failure.message; input.focus(); return; }
  const target = new URL(location.href);
  target.searchParams.set("community", id.slug);
  target.searchParams.set("revision", id.rev);
  target.hash = "workbench";
  history.replaceState(history.state, "", target);
  document.querySelector("#details-dialog").close();
  snapshotWorkbench();
  const loading = openLinkedRelease();
  render();
  main.focus({ preventScroll: true });
  window.scrollTo(0, 0);
  if (await loading) render();
}

function clearReleaseLink() {
  const url = new URL(location.href);
  if (!url.searchParams.has("community")) return;
  url.searchParams.delete("community");
  url.searchParams.delete("revision");
  history.replaceState(history.state, "", url);
  state.communityError = "";
  state.communityRequest = null;
}

async function openLinkedRelease() {
  if (!location.search) return false;
  const params = new URLSearchParams(location.search);
  if (!params.has("community")) return false;
  const slug = params.get("community"), rev = params.get("revision") || "";
  const session = state.session, request = {};
  const current = () => session === state.session && state.page === "workbench" && state.communityRequest === request;
  state.page = "workbench";
  state.communityRequest = request;
  state.communityError = "";
  state.selected = null;
  try {
    if (!/^[a-z0-9-]{1,128}$/.test(slug) || !/^[1-9][0-9]{0,9}$/.test(rev) ||
        params.getAll("community").length !== 1 || params.getAll("revision").length !== 1) {
      throw new Error("社区版本链接无效，请从环境详情重新打开。");
    }
    const ref = "community:" + slug + ":" + rev;
    const definition = await api("/v1/community/" + slug + "/v/" + rev);
    if (!current()) return false;
    const info = packageInfo(definition, ref);
    info.visibility = "community";
    state.selected = { ref, suite: true, definition, info, communityVersion: rev, communitySlug: slug };
    state.model.repeat = Math.min(10, info.minimum_runs);
    state.model.agent_repeat = 1;
  } catch (error) {
    if (!current()) return false;
    state.communityError = error.message;
  } finally {
    if (state.communityRequest === request) state.communityRequest = null;
  }
  return true;
}

function releaseSummary(selected) {
  const url = communityURL().origin + "/community/" + selected.communitySlug + "/v/" + selected.communityVersion;
  return `<section class="release-summary"><div><a href="${e(url)}" rel="noopener noreferrer" target="_blank">社区版本 v${e(selected.communityVersion)} ↗</a>
    <strong>${e(selected.info.name)}</strong><span>${selected.info.test_points.length} 个测试点</span></div>
    <div class="inline-actions">
      <button class="button small" data-action="try-release">试跑正反例</button>
      <button class="button small" data-action="save-release" ${selected.privateRef ? "disabled" : ""}>${selected.privateRef ? "已保存到我的环境" : "保存到我的环境"}</button>
      <button class="button quiet small" data-action="market">更换环境</button>
    </div></section>`;
}

async function saveRelease(selected) {
  if (!selected.privateRef) {
    const route = "/v1/community/" + selected.communitySlug + "/v/" + selected.communityVersion + "/import";
    selected.saving ??= api(route, selected.definition);
    try { selected.privateRef = (await selected.saving).environment; }
    finally { selected.saving = null; }
  }
  return selected.privateRef;
}

async function previewCommunity({ template, share = false, ref }) {
  const heading = share ? "分享到环境社区" : "社区版本试跑";
  const content = communityDialog(heading, '<p class="muted" role="status">正在工作台检查整套环境并试跑正反例…</p>');
  const status = content.querySelector('[role="status"]');
  const current = () => status.isConnected && document.querySelector("#details-dialog").open;
  try {
    const draft = ref ? await loadDefinition(ref) : template;
    if (!current()) return;
    if (!Array.isArray(draft?.test_points) || draft.test_points.length < 2) {
      throw new Error("分享整套业务环境需要至少两个测试点。请先补充正常流程和异常分支。");
    }
    const { rehearsal } = await api("/v1/environments/rehearse", draft);
    if (!current()) return;
    if (!share) {
      status.outerHTML = referenceComparison(draft, rehearsal);
      return;
    }
    const pending = rehearsal.filter(row => row.status !== "VERIFIED").length;
    const url = communityURL().origin + "/submit";
    status.outerHTML = `<h3>${e(draft.name)}</h3><p class="muted">${draft.test_points.length} 个测试点 · ${pending ? pending + " 个测试点缺少参考路径，建议补充后分享" : "所有测试点的正反例已验证"}</p>
      <div class="notice">投稿会公开初始数据、工具定义和验收条件。请先移除真实客户信息、访问密钥及内部资料。</div>
      <p>先下载整套环境，再到社区选择文件、填写分类并确认发布。当前没有向社区上传任何内容。</p>
      <details class="suite-goal-detail"><summary>核对即将导出的内容</summary><pre>${e(json(draft))}</pre></details>
      <div class="dialog-actions"><button type="button" class="button" id="community-export">1. 下载 environment.json</button>
        <a class="button primary" href="${e(url)}" target="_blank" rel="noopener noreferrer">2. 前往社区投稿 ↗</a></div>`;
    content.querySelector("#community-export").addEventListener("click", () => {
      try { download("environment.json", draft, { template: true }); }
      catch (failure) { content.querySelector("p").textContent = failure.message; }
    });
  } catch (failure) {
    if (current()) {
      status.setAttribute("role", "alert");
      status.textContent = failure.message;
    }
  }
}

function render() {
  document.querySelector("#admin-nav").hidden = !state.account?.administrator;
  document.querySelector("#breadcrumb").textContent = titles[state.page];
  for (const button of document.querySelectorAll("[data-nav]")) {
    const current = button.dataset.nav === state.page;
    button.classList.toggle("active", current);
    if (current) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  const status = document.querySelector("#account-state");
  status.textContent = state.account ? accountName() : "";
  status.classList.toggle("connected", Boolean(state.account));
  document.querySelector("#account-button").textContent = state.account ? "账户" : "登录";
  document.querySelector("#active-count").textContent = activeTestCount() || "";
  if (state.restoringAccount) {
    main.innerHTML = '<div class="panel muted" role="status">正在打开工作空间…</div>';
    return;
  }
  if (!state.account) {
    const linked = location.search && new URLSearchParams(location.search).has("community");
    main.innerHTML = atlasCover("演境实验室", linked ? "登录后将继续加载你在社区选择的环境版本。" : "在独立业务环境中测试模型与智能体，按目标和执行证据验收。",
      `<button class="button primary" data-action="${state.localLogin ? "local-login" : "account"}">${state.localLogin ? "使用本机账户" : "登录工作空间"} →</button>`);
    return;
  }
  if (state.page === "market") renderMarket();
  if (state.page === "workbench") renderWorkbench();
  if (state.page === "spaces") renderSpaces();
  if (state.page === "report") renderReport();
  if (state.page === "editor") renderEditor();
  if (state.page === "users") renderUsers();
}

function renderMarket() {
  const count = state.environments.length;
  const filters = [["all", "全部环境"], ["preset", "内置模板"], ["public", "公共环境"], ["private", "我的环境"]];
  const layouts = [["grid", "卡片视图", "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z"], ["list", "列表视图", "M3 5h2m4 0h12M3 12h2m4 0h12M3 19h2m4 0h12"]];
  main.innerHTML = atlasCover("环境市场", "选择一套业务流程，测试模型与智能体的真实表现。",
    '<button class="button primary" data-action="new">＋ 创建环境</button><button class="button" data-action="open-community">从社区链接打开</button><button class="button quiet" data-action="sample">打开客服示例 ↗</button>') +
    `<div class="market-tools"><div class="categories" role="group" aria-label="环境分类">${filters.map(([key, label]) =>
      `<button data-filter="${key}" aria-pressed="${state.filter === key}">${label}${key === "all" ? `<span>${count}<small>套可加载环境</small></span>` : ""}</button>`).join("")}</div>
    <div class="catalog-actions"><label class="search-field">${searchIcon}<input type="search" id="market-search" aria-label="搜索环境" placeholder="搜索环境、测试点或能力" value="${e(state.search)}"></label>
    <div class="layout-switch" role="group" aria-label="显示方式">${layouts.map(([key, label, path]) => `<button data-action="layout" data-layout="${key}" aria-pressed="${state.layout === key}" aria-label="${label}" title="${label}">${glyph(path)}</button>`).join("")}</div>
    <button class="reload" data-action="refresh" aria-label="刷新环境" title="刷新环境">${glyph("M4 11a8 8 0 1 1 2 7M4 4v7h7")}</button></div></div>
    <div class="sr-only" id="market-results" role="status"></div>
    <div id="environment-cards" class="cards ${state.layout === "list" ? "as-list" : ""}"></div>
    <section id="single-points" class="panel dialog-section" hidden></section>`;
  renderCards();
}

function environmentCard(entry) {
  const [art, category] = subjects.get(entry.community?.slug || entry.environment) || ["draft", "自定义"];
  const ref = e(entry.environment);
  return `<article class="card">
    <div class="card-top study-${art}">
      <svg class="study" aria-hidden="true"><use href="/console/studies.svg#${art}"/></svg>
      <span class="origin">${entry.community ? "社区副本 · v" + e(entry.community.revision) : visibilityNames[entry.visibility] || "模板"}</span>
    </div>
    <div class="card-copy"><div class="card-title"><h3>${e(displayName(entry))}</h3><span class="point-count">${layersIcon} ${entry.test_points.length} 个测试点</span></div>
    <p class="card-task">${e(entry.task)}</p></div>
    <div class="card-bottom"><span class="category">${category}</span><div class="card-actions"><button class="button quiet small" data-action="detail" data-ref="${ref}">详情</button><button class="button small" data-action="load" data-ref="${ref}">加载整套 →</button></div></div></article>`;
}

function renderCards() {
  const query = state.search.trim().toLowerCase();
  const matches = entry => [displayName(entry), entry.task, entry.environment, entry.community?.slug, subjects.get(entry.community?.slug || entry.environment)?.[1],
    ...(entry.required_capabilities || []), ...(entry.test_points || []).flatMap(point => [point.name, point.task, point.environment])]
    .join(" ").toLowerCase().includes(query);
  const list = state.environments.filter(entry =>
    (state.filter === "all" || entry.visibility === state.filter) && matches(entry));
  const noResults = query ? "没有找到匹配的环境" : state.filter === "private" ? "还没有自己的整套环境" : "这个分类下还没有环境";
  document.querySelector("#environment-cards").innerHTML = list.length ? list.map(environmentCard).join("")
    : `<div class="empty full"><h3>${noResults}</h3><p>可从内置模板开始，也可以创建自己的业务流程。</p>
       <button class="button" data-action="clear-filters">查看全部环境</button>
       <button class="button primary" data-action="new">创建环境</button></div>`;

  const drafts = document.querySelector("#single-points");
  const points = state.filter === "private" ? state.singlePoints.filter(matches) : [];
  const results = document.querySelector("#market-results");
  if (results) results.textContent = `${list.length} 套环境` + (points.length ? `，${points.length} 个单点用例` : "");
  drafts.hidden = points.length === 0;
  if (points.length) drafts.innerHTML = `<h3>单点用例</h3><p class="hint">可以独立试跑，也可以补充流程后作为一套环境使用。</p><div class="workflow-list">${points.map(point =>
    `<div class="workflow-item"><strong>${e(displayName(point))}</strong><button class="button quiet small" data-action="detail" data-ref="${e(point.environment)}">详情</button><button class="button small" data-action="edit" data-ref="${e(point.environment)}">补充流程</button></div>`
  ).join("")}</div>`;
}

function activeTestCount() {
  const children = new Set(state.suites.flatMap(suite => suite.space_ids));
  return state.suites.filter(suite => suite.status === "RUNNING").length + state.spaces.filter(space => space.status === "RUNNING" && !children.has(space.space_id)).length;
}

async function refreshHistory(pages = state.historyPages, suitePages = state.suitePages) {
  const request = {};
  state.historyRequest = request;
  async function loadPages(path, key, count) {
    const rows = [];
    let cursor = null;
    for (let i = 0; i < count; i++) {
      const page = await api(path + (cursor ? "&after=" + encodeURIComponent(cursor) : ""));
      rows.push(...page[key]);
      cursor = page.next_cursor;
      if (!cursor || state.historyRequest !== request) break;
    }
    return { rows, cursor };
  }
  try {
    const [spaces, suites] = await Promise.all([
      loadPages("/v1/spaces?limit=100&standalone=1", "spaces", pages),
      loadPages("/v1/suites/history?limit=50", "suites", suitePages),
    ]);
    if (state.historyRequest !== request) return;
    state.suites = suites.rows;
    state.suiteCursor = suites.cursor;
    state.suitePages = suitePages;
    state.spaces = spaces.rows;
    state.nextCursor = spaces.cursor;
    state.historyPages = pages;
  } finally {
    if (state.historyRequest === request) state.historyRequest = null;
  }
}

async function refresh() {
  const [catalog] = await Promise.all([api("/v1/environment-suites"), refreshHistory()]);
  state.environments = catalog.environments;
  state.singlePoints = catalog.single_points || [];
}

async function loadDefinition(ref) {
  if (state.selected?.communityVersion && state.selected.ref === ref) {
    return structuredClone(state.selected.definition);
  }
  const listed = state.environments.some(entry => entry.environment === ref && entry.test_points);
  const saved = await api((listed ? "/v1/environment-suites/" : "/v1/environments/") + refPath(ref));
  return listed ? saved.definition : saved;
}

async function selectEnvironment(ref) {
  if (state.selected?.communityVersion && ref === state.selected.ref) return navigate("workbench");
  if (location.search) clearReleaseLink();
  const raw = await loadDefinition(ref);
  const suite = Boolean(raw.test_points) || /^(private|public):/.test(ref);
  const definition = suite ? asPackage(raw) : raw;
  const entry = state.environments.find(item => item.environment === ref) ||
    state.singlePoints.find(item => item.environment === ref);
  state.selected = { ref, definition, suite, info: suite ? packageInfo(definition, ref, entry) : entry };
  if (suite) state.model.repeat = Math.min(10, state.selected.info.minimum_runs);
  state.model.agent_repeat = 1;
  navigate("workbench");
}

function renderWorkbench() {
  const selected = state.selected;
  main.innerHTML = heading("测试工作台", "选择模型或智能体，逐项验证业务流程。");
  if (!selected) {
    if (state.communityRequest) {
      main.innerHTML += '<p role="status" class="notice">正在读取社区版本并检查整套环境…</p>';
      return;
    }
    if (state.communityError) {
      main.innerHTML += empty("未能加载社区版本", e(state.communityError), "retry-release", "重试") +
        '<div class="inline-actions"><button class="button" data-action="open-community">换一个链接</button><button class="button" data-action="market">返回环境市场</button></div>';
      return;
    }
    main.innerHTML += firstRun("先选择测试环境", "从环境市场加载一整套业务流程，或先用客服示例了解评分方式。");
    return;
  }
  const definition = selected.suite ? selected.info : selected.definition;
  const single = selected.suite && definition.test_points.length === 1;
  const mode = state.model.mode;
  if (selected.communityVersion) main.innerHTML += releaseSummary(selected);
  if (selected.info?.community) {
    const source = selected.info.community;
    const sourceName = e(source.slug) + " · v" + e(source.revision);
    const link = communityURL().origin === source.origin
      ? `<a href="${e(source.origin)}/community/${e(source.slug)}/v/${e(source.revision)}" target="_blank" rel="noopener noreferrer">${sourceName} ↗</a>`
      : sourceName;
    main.innerHTML += `<div class="release-summary"><div><strong>私有副本</strong>最近导入自社区 ${link}</div>
      <button class="button small" data-action="try-release">试跑正反例</button></div>`;
  }
  if (!selected.communityVersion) {
    const title = selected.suite ? definition.name : names[selected.ref] || definition.scenario.scenario_id;
    main.innerHTML += `<div class="selection-summary">${layersIcon}<div><strong>${e(title)}</strong>${selected.suite ? `<small>${definition.test_points.length} 个测试点</small>` : ""}</div>
      <button class="button small" data-action="market">更换环境</button></div>`;
  }
  main.innerHTML += `<div class="two-col"><section class="panel"><div class="panel-title"><h2>接入测试对象</h2><span class="badge">${single ? "单点用例" : selected.suite ? "整套环境测试" : "独立测试空间"}</span></div>
    <div class="tabs" role="group" aria-label="测试对象"><button data-mode="model" aria-pressed="${mode === "model"}" class="${mode === "model" ? "active" : ""}">模型 API</button><button data-mode="agent" aria-pressed="${mode === "agent"}" class="${mode === "agent" ? "active" : ""}">自己的智能体</button></div>
    <form id="run-form"><div class="form-grid" style="margin-top:22px">
    ${mode === "model" ? `<label class="full">模型服务地址<input name="base_url" type="url" required placeholder="https://api.example.com/v1" value="${e(state.model.base_url)}"><span class="hint">填写 /chat/completions 之前的基础地址。</span></label>
    <label>模型 ID<input name="model" required placeholder="输入服务商的模型名称" value="${e(state.model.model)}"></label>
    <label>API 密钥<input name="api_key" type="password" required autocomplete="off" placeholder="仅用于本批运行" value="${e(state.model.api_key)}"></label>
    <label>${selected.suite && !single ? "整套重复次数" : "重复次数"}<input name="repeat" type="number" min="1" max="10" required value="${e(state.model.repeat)}"></label>
    <label>每次模型请求上限<input name="max_requests" type="number" min="1" max="32" required value="${e(state.model.max_requests)}"></label>` : ""}
    ${mode === "agent" && selected.suite ? `<label class="full">智能体接入方式<select name="agent_driver">${[["dsh", "DSH（WSL）"], ["mcp", "其他 MCP 智能体"], ["python", "自己的 Python 智能体"]].map(([value, label]) => `<option value="${value}" ${state.model.agent_driver === value ? "selected" : ""}>${label}</option>`).join("")}</select></label>` : ""}
    ${mode === "agent" && selected.suite ? `<label>整套重复次数<input name="agent_repeat" type="number" min="1" max="10" required value="${e(state.model.agent_repeat)}"></label>` : ""}
    <label class="full">运行标识<input name="agent_name" maxlength="128" placeholder="例如 support-agent-v1，用于同版本结果汇总" value="${e(state.model.agent_name)}"></label>
    <label>能力声明<select name="capability_mode"><option value="unknown" ${state.model.capability_mode === "unknown" ? "selected" : ""}>尚未声明，先查看环境要求</option><option value="declared" ${state.model.capability_mode === "declared" ? "selected" : ""}>按我填写的能力标签检查</option></select></label><label>已具备的能力标签<input name="capabilities" placeholder="例如 calendar.create, calendar.cancel" value="${e(state.model.capabilities)}"></label></div>
    <div class="notice"><p>环境要求：${e((definition.required_capabilities || []).join("、") || "未设置能力标签")}</p><p id="capability-check" role="status"></p><p class="hint">标签匹配只用于选择合适的环境，实际能力和业务达标情况仍需测试。</p></div>
    ${selected.suite ? '<p id="sample-plan" class="hint" role="status"></p>' : ""}
    <div class="notice">${mode === "model" ? "模型密钥将发送到当前 Trialoom 服务，由该服务调用模型，仅保留在本次运行内存中。模型需支持工具调用。" : selected.suite ? "创建环境连接后，把连接信息交给自己的 agent，一次接入即可依次执行所有测试点。" : "创建空间后，把连接信息交给本机或远程运行的 agent。工具调用会在此空间执行，完成后提交声明。"} </div>
    ${mode === "model" ? `<div class="inline-actions"><button type="button" class="button" data-action="check-model">检测模型连接</button></div><p class="hint">检测会发起一次真实模型请求，验证工具调用，不创建测试空间。首次启动或配置变化时会先检测。</p><p id="model-check-result" role="status"></p>` : ""}
    <div id="run-error" class="form-error" role="alert"></div><div class="form-actions"><button type="button" class="button" data-action="market">更换环境</button><button class="button primary" type="submit" ${state.batch ? "disabled" : ""}>${mode === "model" ? "▷ 检查并开始测试" : "创建连接信息 →"}</button></div></form><div id="agent-connect"></div></section>
    <aside class="panel">${selected.suite ? `<span class="badge">${single ? "单点用例" : "整套环境 · 全部流程"}</span><h2 class="selection-name">${e(definition.name)}</h2><p class="muted">${e(definition.task)}</p><div class="notice">${single ? "已加载一条流程，可试跑或继续补充同一业务的其他分支。" : `已加载全部 ${definition.test_points.length} 个测试点。同一流程中的操作共享业务状态，各流程从自己的初态开始，统一生成环境报告。`}</div><div class="point-list">${definition.test_points.map((point, index) => `<div><span class="point-number">${index + 1}</span>${e(point.name)}</div>`).join("")}</div><div class="inline-actions"><button class="button quiet small" data-action="detail" data-ref="${e(selected.ref)}">查看详情 ↗</button><button class="button quiet small" data-action="edit" data-ref="${e(selected.ref)}">${single ? "补充流程" : "复制并编辑整套环境"} ↗</button></div>` :
    `<span class="badge">${e(definition.scenario.environment_id)}</span><h2 class="selection-name">${e(names[selected.ref] || definition.scenario.scenario_id)}</h2><p class="muted" style="font-size:12px">${e(definition.scenario.task)}</p><div class="kv"><span>测试时间</span><span class="mono">${e(definition.scenario.now)}</span><span>验收目标</span><span>${definition.scoring?.goals.length || definition.scenario.assertions.length} 项</span><span>最低样本</span><span>${definition.scoring?.minimum_runs || 1} 次</span><span>目标分数</span><span>${definition.scoring?.minimum_score ?? 100} / 100</span><span>达标比例</span><span>${Math.round((definition.scoring?.minimum_success_rate ?? 1) * 100)}%</span></div><div class="tools-list">${definition.required_capabilities.map(tag => `<span class="tag">${e(tag)}</span>`).join("")}</div><div class="dialog-section"><button class="button quiet small" data-action="edit" data-ref="${e(selected.ref)}">复制并编辑模板 ↗</button></div>`}</aside></div>`;
  renderCapabilityCheck();
  renderSamplePlan();
  renderAgentConnection();
}

function plannedRounds() {
  return Number(state.model.mode === "model" ? state.model.repeat : state.model.agent_repeat);
}

function renderSamplePlan() {
  const target = document.querySelector("#sample-plan");
  if (!target) return;
  const required = state.selected.info.minimum_runs;
  const planned = plannedRounds();
  if (!Number.isInteger(planned) || planned < 1 || planned > 10) {
    target.textContent = "请输入 1 至 10 轮。";
    return;
  }
  target.textContent = `满足全部流程的样本门槛至少需要 ${required} 轮，本次计划 ${planned} 轮，每轮 ${state.selected.info.test_points.length} 个测试点，共执行 ${planned * state.selected.info.test_points.length} 次（每套最多 10 轮）。`;
  if (planned < required) {
    target.textContent += ` 即使全部通过，仍差 ${required - planned} 轮。`;
    if (required <= 10) {
      target.textContent += "可提高本次重复次数。";
    } else if (required <= maxSamples) {
      const instruction = state.localLogin ? "在本机终端运行" : "在终端设置 TRIALOOM_USER_TOKEN 后运行";
      target.textContent += `用相同环境版本和运行标识分批运行，在运行记录中勾选已完成的套件并汇总。也可${instruction} trialoom assess --url ${location.origin} --suite ID1 --suite ID2。超过 ${maxSamples} 个空间时，可加 --workflow 流程ID 分别汇总。`;
    } else {
      target.textContent += `请先编辑模板，将最低测试次数设为 1 至 ${maxSamples}。`;
    }
  }
}

function declaredCapabilities() {
  return state.model.capability_mode === "declared" ? [...new Set(state.model.capabilities.split(/[,，]/).map(tag => tag.trim()).filter(Boolean))] : null;
}

function renderCapabilityCheck() {
  const target = document.querySelector("#capability-check");
  if (!target) return;
  const declared = declaredCapabilities();
  const required = (state.selected?.suite ? state.selected.info : state.selected?.definition)?.required_capabilities || [];
  const missing = declared === null ? [] : required.filter(tag => !declared.includes(tag));
  target.textContent = declared === null ? "能力适配尚未确认；可以继续，但不能据此认定环境适用。" : missing.length ? "暂不适用，缺少声明能力：" + missing.join("、") : "能力标签按声明匹配。";
  return missing;
}

const checkMessages = {
  READY: "连接与工具调用检查通过，可以开始测试。",
  MODEL_CREDENTIAL_REJECTED: "模型服务拒绝了凭据，请检查密钥和账户权限。",
  MODEL_RATE_LIMITED: "模型服务限流，请稍后重试或检查配额。",
  MODEL_REQUEST_REJECTED: "模型服务拒绝请求，请检查地址、模型名和接口兼容性。",
  MODEL_UNREACHABLE: "无法连接模型服务或请求超时，请检查网络和服务地址。",
  INVALID_MODEL_RESPONSE: "模型返回了无法识别的响应，请核对 Chat Completions 接口。",
  TOOL_CALL_NOT_CONFIRMED: "服务已响应，但未确认工具调用能力；请核对模型和网关的工具调用支持。",
  ADAPTER_NOT_INSTALLED: "服务端尚未安装模型测试依赖，请运行 WSL setup。",
};

function modelSignature() {
  return JSON.stringify([state.model.base_url.trim(), state.model.model.trim(), state.model.api_key]);
}

async function checkModelConnection() {
  const form = document.querySelector("#run-form");
  if (!form?.reportValidity()) return false;
  snapshotWorkbench();
  const session = state.session;
  const signature = modelSignature();
  const target = document.querySelector("#model-check-result");
  if (target) target.textContent = "正在检查模型服务和工具调用…";
  try {
    const result = await api("/v1/model-check", {
      base_url: state.model.base_url.trim(), model: state.model.model.trim(), api_key: state.model.api_key,
    }, undefined, 35000);
    snapshotWorkbench();
    if (session !== state.session || signature !== modelSignature()) return false;
    state.modelCheck = { signature, result };
    if (target?.isConnected) target.textContent = checkMessages[result.code] || "检查未通过，请核对接入配置。";
    return result.ready;
  } catch (error) {
    if (target?.isConnected) target.textContent = error.status === 403 ? "控制台登录凭据无效，请重新连接。" : "检查未完成：" + error.message;
    throw error;
  }
}

function connectionFileName(connection) {
  return `trialoom-connection-${connection.config.suite_id.slice(0, 8)}.json`;
}

function renderAgentConnection() {
  const panel = document.querySelector("#agent-connect");
  const connection = state.connection;
  if (!panel || !connection || connection.ref !== state.selected?.ref || state.model.mode !== "agent") return;
  const config = connection.config;
  const filename = connectionFileName(connection);
  const env = { TRIALOOM_URL: config.url, TRIALOOM_SUITE_ID: config.suite_id, TRIALOOM_AGENT_TOKEN: config.agent_token };
  const driver = state.model.agent_driver;
  const instructions = driver === "dsh" ? `<p>下载连接文件，将它放到项目根目录，在 PowerShell 执行：</p><pre>./scripts/wsl.ps1 check -ConnectionFile ./${e(filename)}
./scripts/wsl.ps1 dsh -ConnectionFile ./${e(filename)}</pre><p class="hint">check 在你的 WSL 中验证 MCP 工具发现，不领取任务。dsh 再提示输入模型地址、模型名和密钥。</p>` : driver === "mcp" ? `<p>在智能体客户端中添加以下本地 MCP 服务。将 python 替换为安装了 trialoom[mcp] 的解释器路径。</p><pre class="secret">${e(json({ mcpServers: { trialoom: { command: "python", args: ["-m", "trialoom", "mcp"], env } } }))}</pre>` : `<p>下载连接文件后，在自己的 Python 进程中读取配置并接入：</p><pre>from pathlib import Path
from trialoom.integrations.connections import read_connection
from trialoom.integrations.remote import run_remote_suite
config = read_connection(Path("${e(filename)}"))
await run_remote_suite(your_agent, url=config.url,
    suite_id=config.suite_id, token=config.agent_token)</pre>`;
  panel.innerHTML = `<div class="notice agent-connect"><h3>整套连接已创建 · ${connection.points} 条流程</h3><p class="hint">下载文件含本次套件的临时令牌，只交给自己的客户端；刷新页面后不保留该令牌。</p><div class="inline-actions"><button type="button" class="button small" data-action="download-connection">下载连接配置</button><button type="button" class="button small" data-action="check-agent">检查服务与凭据</button></div><p id="agent-check-result" role="status">尚未检查。网页检查不会领取任务，也不能证明用户机器上的 MCP 客户端已连接。</p>${instructions}<details><summary>手动填写连接信息</summary><pre class="secret">${e(Object.entries(env).map(([name, value]) => `${name}=${value}`).join("\n"))}</pre></details><p>智能体应循环领取 next_task，使用 call 执行工具，提交 finish，直到整套状态为 FINISHED 或 CANCELLED。</p><button type="button" class="button small" data-action="spaces">查看整套进度 →</button></div>`;
}

async function checkAgentConnection() {
  const connection = state.connection;
  if (!connection) return;
  const target = document.querySelector("#agent-check-result");
  if (target) target.textContent = "正在校验服务、套件令牌和工具定义…";
  try {
    const result = await api(`/v1/suites/${connection.config.suite_id}/check`, {}, connection.config.agent_token, 35000);
    if (state.connection !== connection || !target?.isConnected) return;
    const tools = new Set(Object.values(result.tools).flatMap(group => Object.keys(group)));
    target.textContent = result.ready ? `服务可达，套件令牌有效，已发现 ${tools.size} 种环境工具。${result.capability_check === "matched" ? "能力标签按创建时声明匹配。" : "能力适配尚未声明。"} 客户端 MCP 连接仍需运行 check 命令验证。` : `套件当前不可接入（${result.status}${result.managed_by_model ? "，由模型执行器管理" : ""}），请创建新的连接。`;
  } catch (error) {
    if (target?.isConnected) target.textContent = [401, 403].includes(error.status) ? "令牌无效、已失效或不属于此套件，请重新创建连接。" : "服务检查失败，请检查连接地址和网络：" + error.message;
  }
}

async function submitRun(event) {
  event.preventDefault();
  if (state.batch || state.submitting) return;
  const form = event.target;
  const submitButton = form.querySelector('button[type="submit"]');
  const submitSession = state.session;
  state.submitting = true;
  submitButton.disabled = true;
  const error = document.querySelector("#run-error");
  error.textContent = "";
  snapshotWorkbench();
  const selected = state.selected;
  const agentName = state.model.agent_name.trim() || (state.model.mode === "model" ? state.model.model.trim() : "external-agent");
  try {
    if (selected.suite && selected.info.minimum_runs > maxSamples) {
      throw new Error(`此模板超出可汇总的样本数。请先将最低测试次数调整至 ${maxSamples} 以内。`);
    }
    const missing = renderCapabilityCheck();
    if (missing?.length) throw new Error("此环境不符合已声明能力，请补充能力或更换环境。");
    if (state.model.mode === "model" && !(state.modelCheck?.signature === modelSignature() && state.modelCheck.result.ready)) {
      if (!await checkModelConnection()) return;
    }
    if (submitSession !== state.session || !form.isConnected || selected !== state.selected) return;
    if (selected.suite) {
      let ref = selected.ref;
      if (selected.communityVersion) {
        ref = await saveRelease(selected);
        if (submitSession !== state.session || !form.isConnected || selected !== state.selected) return;
      }
      return await submitSuite(form, selected, agentName, ref);
    }
    if (state.model.mode === "agent") {
      const space = await api("/v1/spaces", { environment: selected.ref, agent_name: agentName, capabilities: declaredCapabilities() });
      const text = `TRIALOOM_URL=${location.origin}\nTRIALOOM_SPACE_ID=${space.space_id}\nTRIALOOM_AGENT_TOKEN=${space.agent_token}`;
      document.querySelector("#agent-connect").innerHTML = `<div class="notice agent-connect"><h3>空间已创建</h3><p class="hint">此空间最多 ${space.budget.max_calls} 次工具调用，${space.budget.timeout_seconds} 秒后到期。请将临时令牌只交给本次 agent。</p><pre class="secret">${e(text)}</pre><p class="hint">Python 接入使用 run_remote_agent(agent, url=…, space_id=…, token=…)。</p><button class="button small" data-action="spaces">查看运行进度 →</button></div>`;
      await refresh();
      toast("连接信息已生成");
      return;
    }
    const config = {
      base_url: state.model.base_url.trim(), model: state.model.model.trim(),
      api_key: state.model.api_key, max_requests: Number(state.model.max_requests),
    };
    const count = Math.max(1, Math.min(10, Number(state.model.repeat)));
    const session = state.session;
    const batch = { ids: [], active: null, count, index: 0, stop: false };
    state.batch = batch;
    state.model.api_key = "";
    state.modelCheck = null;
    form.elements.api_key.value = "";
    navigate("spaces");
    try {
      for (let index = 0; index < count && !batch.stop && session === state.session; index++) {
        batch.index = index + 1;
        const space = await api("/v1/spaces", { environment: selected.ref, agent_name: agentName, capabilities: declaredCapabilities() });
        batch.active = space.space_id;
        batch.ids.push(space.space_id);
        try {
          await api(`/v1/spaces/${space.space_id}/model`, config);
        } catch (failure) {
          await api(`/v1/spaces/${space.space_id}/cancel`, {}).catch(() => {});
          throw failure;
        }
        let report;
        do {
          await refresh();
          if (state.page === "spaces") renderSpaces();
          report = await api(`/v1/spaces/${space.space_id}/result`);
          if (!report.result) await sleep(900);
        } while (!report.result && report.status === "RUNNING" && session === state.session);
        if (report.result?.status === "ERROR" || report.status === "INTERRUPTED") {
          toast("本次执行异常，已保存报告并停止后续运行");
          break;
        }
      }
      if (batch.ids.length && session === state.session) await showReport(batch.ids.at(-1), batch.ids);
    } finally {
      config.api_key = "";
      if (session === state.session) {
        state.batch = null;
        state.model.api_key = "";
        state.modelCheck = null;
        await refresh().catch(() => {});
        if (state.page === "spaces") renderSpaces();
      }
    }
  } catch (failure) {
    if (error.isConnected) error.textContent = failure.message;
    toast(failure.message);
  } finally {
    if (submitSession === state.session) state.submitting = false;
    if (submitButton.isConnected) submitButton.disabled = false;
  }
}

async function submitSuite(form, selected, agentName, ref = selected.ref) {
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  const session = state.session;
  const mode = state.model.mode;
  const config = {
    base_url: state.model.base_url.trim(), model: state.model.model.trim(),
    api_key: state.model.api_key, max_requests: Number(state.model.max_requests),
  };
  try {
    const test = await api("/v1/suites", {
      environment: ref, agent_name: agentName,
      repeat: plannedRounds(), capabilities: declaredCapabilities(),
    });
    if (mode === "agent") {
      state.connection = {
        ref: selected.ref, points: test.test_points,
        config: { version: 1, url: location.origin, suite_id: test.suite_id, agent_token: test.agent_token },
      };
      renderAgentConnection();
      await checkAgentConnection();
      await refresh();
      return;
    }
    state.model.api_key = "";
    state.modelCheck = null;
    form.elements.api_key.value = "";
    try {
      await api(`/v1/suites/${test.suite_id}/model`, config);
    } catch (error) {
      await api(`/v1/suites/${test.suite_id}/cancel`, {}).catch(() => {});
      throw error;
    }
    await refresh();
    navigate("spaces");
    let report;
    do {
      report = await api(`/v1/suites/${test.suite_id}/summary`);
      const index = state.suites.findIndex(row => row.suite_id === test.suite_id);
      if (index >= 0) state.suites[index] = report;
      if (state.page === "spaces" && !document.hidden) renderSpaces();
      if (report.status === "RUNNING") await sleep(document.hidden ? 5000 : 1100);
    } while (report.status === "RUNNING" && session === state.session);
    if (session === state.session && (state.page === "spaces" || state.report?.suite?.suite_id === test.suite_id && state.page === "report")) {
      await showSuiteReport(test.suite_id);
    }
  } finally {
    config.api_key = "";
    if (session === state.session) state.model.api_key = "";
    if (button.isConnected) button.disabled = false;
  }
}

function renderSpaces() {
  const children = new Set(state.suites.flatMap(suite => suite.space_ids));
  const rows = state.spaces.filter(row => !children.has(row.space_id));
  document.querySelector("#active-count").textContent = rows.filter(row => row.status === "RUNNING").length + state.suites.filter(suite => suite.status === "RUNNING").length || "";
  if (!rows.length && !state.suites.length && !state.batch && !state.nextCursor && !state.suiteCursor) {
    // Do not replace the focused controls or rehearsal on the periodic history refresh.
    if (!main.querySelector?.(".history-start")) {
      main.innerHTML = heading("运行记录", "跟踪测试进度，查看工具调用与业务结论。") +
        `<div class="history-start">${firstRun("还没有运行记录", "开始测试后，你可以在这里查看进度、打开报告，或选择多个批次一起验收。")}</div>`;
    }
    return;
  }
  main.innerHTML = heading("运行记录", "跟踪测试进度，打开记录查看工具调用与业务结论。",
    '<button class="button" data-action="refresh">↻ 刷新记录</button><button class="button primary" data-action="workbench">＋ 新的测试</button>') +
    (state.batch ? `<div class="notice"><div class="batch-progress"><span>本批测试 · 正在执行 ${state.batch.index} / ${state.batch.count}</span><button class="button small" data-action="stop-batch">停止本批</button></div><div class="progress-track"><div class="progress-fill" style="--progress:${Math.round(state.batch.index / state.batch.count * 100)}%"></div></div></div>` : "") +
    `${renderSuiteHistory()}<div class="panel" id="independent-runs" style="padding:0"><div class="toolbar" style="padding:18px 20px;margin:0"><span class="muted">${rows.length} 个独立测试记录</span><button class="button small" data-action="aggregate" ${state.checked.size ? "" : "disabled"}>汇总所选 ${state.checked.size || ""} 次测试 →</button></div><div class="table-wrap"><table><thead><tr><th>选择</th><th>测试空间 / 场景</th><th>运行标识</th><th>执行结果</th><th>调用次数</th><th>目标得分</th><th>操作</th></tr></thead><tbody>${rows.map(row =>
      `<tr><td><input type="checkbox" data-space-check="${row.space_id}" aria-label="选择空间 ${row.space_id}" ${state.checked.has(row.space_id) ? "checked" : ""}></td><td><span class="row-title">${e(names[row.scenario] || row.scenario || "历史空间")}</span><span class="mono muted">${shortId(row.space_id)}</span></td><td>${e(row.agent_name || "—")}</td><td>${badge(row.status)}<div class="hint">${e(executionNames[row.execution_status] || "")}</div></td><td class="mono">${row.attempted_calls ?? "—"}${row.budget ? " / " + row.budget.max_calls : ""}</td><td>${row.score === undefined ? '<span class="muted">待验收</span>' : `<strong>${row.score}</strong><span class="muted"> / 100</span>`}</td><td>${row.status === "RUNNING" ? `<button class="button small danger" data-action="cancel" data-id="${row.space_id}">取消运行</button>` : `<button class="button small" data-action="report" data-id="${row.space_id}">查看报告 ↗</button>`}</td></tr>`
    ).join("") || '<tr><td colspan="7" style="text-align:center;padding:50px">还没有运行记录。从工作台开始一次测试。</td></tr>'}</tbody></table></div></div>
    ${state.nextCursor ? '<button class="button" data-action="more-spaces">加载更多记录</button>' : ""}`;
  if (!rows.length && state.suites.length) document.querySelector("#independent-runs").remove();
}

function renderSuiteHistory() {
  if (!state.suites.length) return "";
  const count = state.checkedSuites.size;
  return `<section class="panel"><div class="panel-title"><h2>环境测试</h2>
    <button class="button small" data-action="aggregate-suites" ${count ? "" : "disabled"}>汇总所选 ${count || ""} 套测试 →</button></div>
    <p class="hint">勾选已完成的测试即可跨批次验收。不同流程、评分规则和运行标识会分别计算。</p>
    <div class="table-wrap"><table><thead><tr><th>选择</th><th>环境</th><th>运行标识</th><th>测试点进度</th><th>业务结论</th><th>操作</th></tr></thead>
    <tbody>${state.suites.map(suite => {
      const id = suite.suite_id;
      const status = statusNames[suite.status] || ({ FINISHED: "已完成", CANCELLED: "已取消" })[suite.status] || suite.status;
      return `<tr><td><input type="checkbox" data-suite-check="${id}" aria-label="选择环境测试 ${e(suite.name)} ${shortId(id)}" ${state.checkedSuites.has(id) ? "checked" : ""} ${suite.status === "FINISHED" ? "" : "disabled"}></td>
        <td><strong>${e(suite.name)}</strong><div class="mono hint">${e(shortId(id))}</div></td><td>${e(suite.agent_name)}</td>
        <td>${suite.completed} / ${suite.planned}<div class="hint">${e(status)}</div></td>
        <td>${badge(suite.decision || "RUNNING")}</td>
        <td><button class="button small" data-action="suite-report" data-id="${id}">查看整套报告 ↗</button>
        ${suite.status === "RUNNING" ? `<button class="button small danger" data-action="suite-cancel" data-id="${id}">取消整套测试</button>` : ""}</td></tr>`;
    }).join("")}</tbody></table></div>
    ${state.suiteCursor ? '<button class="button" data-action="more-suites">加载更多环境测试</button>' : ""}</section>`;
}

async function assessSuites() {
  const suite_ids = [...state.checkedSuites];
  if (!suite_ids.length) return;
  const summary = await api("/v1/assessments", { suite_ids });
  state.report = { suite_ids };
  state.summary = summary;
  state.reportSpaceIds = [];
  navigate("report");
}

function renderGroupTable(groups) {
  return `<section class="panel"><div class="panel-title"><h2>重复测试门槛</h2></div><div class="table-wrap"><table><thead><tr><th>场景</th><th>达标运行</th><th>最低样本</th><th>达标比例 / 要求</th><th>结论</th></tr></thead><tbody>${groups.map(group => `<tr><td>${e(group.scenario)}<div class="hint">${e(group.agent_name)}</div></td><td>${group.qualified_runs} / ${group.runs}</td><td>${group.rubric.minimum_runs}</td><td>${(group.success_rate * 100).toFixed(1)}% / ${group.rubric.minimum_success_rate * 100}%</td><td>${badge(group.decision)}</td></tr>`).join("") || '<tr><td colspan="5">尚无完整评分证据。</td></tr>'}</tbody></table></div></section>`;
}

function renderBatchReport(ids, summary) {
  const decision = summary.decision;
  const runs = summary.groups.reduce((total, group) => total + group.runs, 0);
  const color = decision === "MET" ? "" : decision === "NOT_MET" ? "red" : "amber";
  main.innerHTML = heading("跨批次验收", "按流程、评分规则和运行标识分组，逐组判断样本数和达标比例。",
    '<button class="button" data-action="spaces">返回运行记录</button><button class="button" data-action="download-report">下载汇总 JSON</button>') +
    `<div class="result-banner ${color}"><div><h2>${decisionNames[decision]}</h2>
      <p>已选 ${ids.length} 套测试，共 ${runs} 次已评分运行。${summary.unscored?.length ? "部分空间缺少评分证据。" : ""}</p></div></div>
      ${renderGroupTable(summary.groups)}
      <section class="panel"><div class="panel-title"><h2>所选环境测试</h2></div>
      <div class="inline-actions">${ids.map(id => `<button class="button small" data-action="suite-report" data-id="${e(id)}">查看报告 · ${e(shortId(id))}</button>`).join("")}</div></section>`;
}

async function showSuiteReport(sid) {
  const suite = await api(`/v1/suites/${sid}/result`);
  state.report = { suite };
  state.summary = suite.summary;
  state.reportSpaceIds = [];
  navigate("report");
}

function renderSuiteReport(suite) {
  const decision = suite.summary.decision;
  const color = decision === "MET" ? "" : decision === "NOT_MET" ? "red" : "amber";
  main.innerHTML = heading(e(suite.name) + "报告", "查看整套环境的流程覆盖、各项目标和业务验收结论。", '<button class="button" data-action="spaces">返回运行记录</button>') +
    (suite.stop_reason === "IDLE_TIMEOUT" ? '<p class="notice">等待智能体领取流程超时，本次测试已中断，名额已释放。下表保留了已执行的证据。</p>' : "") +
    `<div class="result-banner ${color}"><div><h2>${decisionNames[decision]}</h2><p>已完成 ${suite.completed} / ${suite.planned} 个测试点，${suite.qualified_points} 项达到要求。未完成全部测试点时不会判定整套达标。</p></div></div>
    <div class="stats"><div class="stat"><div class="stat-title">整套目标得分 · 未测计 0 分</div><div class="stat-value">${suite.score}<small>/ 100</small></div></div><div class="stat"><div class="stat-title">测试点完成</div><div class="stat-value">${suite.completed}<small>/ ${suite.planned}</small></div></div><div class="stat"><div class="stat-title">测试对象</div><strong>${e(suite.agent_name)}</strong><div class="hint">${e(statusNames[suite.status] || (suite.status === "FINISHED" ? "全部测试点已执行" : suite.status === "CANCELLED" ? "已取消" : suite.status))}</div></div></div>
    <section class="panel"><div class="panel-title"><h2>所有测试点</h2><div class="inline-actions"><button class="button small" data-action="reload-report">刷新整套报告</button><button class="button small" data-action="download-report">下载完整 JSON</button></div></div><div class="table-wrap"><table><thead><tr><th>测试点</th><th>轮次</th><th>执行结果</th><th>目标得分</th><th>是否达标</th><th>证据</th></tr></thead><tbody>${suite.test_points.map(point => `<tr><td>${e(point.name)}</td><td>${point.repetition}</td><td>${point.status === "PENDING" ? '<span class="muted">尚未执行</span>' : badge(point.status)}<div class="hint">${e(executionNames[point.execution_status] || "")}</div></td><td>${point.score ?? "—"}</td><td>${point.qualified === undefined ? "—" : point.qualified ? "是" : "否"}</td><td>${point.space_id && !["RUNNING", "INTERRUPTED"].includes(point.status) ? `<button class="button quiet small" data-action="report" data-id="${point.space_id}">查看目标证据 ↗</button>` : "—"}</td></tr>`).join("")}</tbody></table></div></section>${renderSuiteInsights(suite)}`;
}

function renderBlockers(blockers) {
  return (blockers || []).map(code => e(blockerNames[code] || code)).join("、");
}

function renderGoalTotals(counts) {
  if (!counts) return '<p class="hint">此版本尚未提供整套目标摘要，请查看每条流程的目标证据。</p>';
  const categories = [
    ["completed", "已完成", counts.completed], ["unmet", "未完成", counts.unmet],
    ["unverified", "证据不足", counts.unverified],
  ];
  const segments = categories.filter(([, , count]) => count > 0)
    .map(([kind, , count]) => `<i class="${kind}" style="flex-grow:${Number(count)}"></i>`).join("");
  const totals = categories.map(([kind, label, count]) =>
    `<span class="${kind}">${label} <strong>${e(count)}</strong></span>`).join("");
  return `<div class="goal-strip" aria-hidden="true">${segments}</div><div class="goal-totals">${totals}</div>
    <p class="hint">统计仅含已有评分的目标。另有 ${e(counts.unscored_points)} 条流程 / 轮次未评分。</p>`;
}

function renderSuiteInsights(suite) {
  const counts = suite.goal_summary;
  const groups = suite.summary.groups || [];
  const missing = counts?.unscored_points ?? suite.planned - groups.reduce((n, group) => n + group.runs, 0);
  const groupName = group => {
    const point = suite.test_points.find(item => group.run_ids.includes(item.run_id));
    return point?.name || names[group.scenario] || group.scenario;
  };
  const reason = group => {
    const reasons = [];
    if (group.critical_failures) reasons.push(`${group.critical_failures} 次运行出现关键目标失败，触发零容忍规则`);
    if (group.runs < group.rubric.minimum_runs) reasons.push(`还需至少 ${group.rubric.minimum_runs - group.runs} 次同规则、同测试对象的运行`);
    if (group.runs >= group.rubric.minimum_runs && group.decision === "NOT_MET" && !group.critical_failures) reasons.push("达标运行比例低于要求");
    if (group.execution_errors) reasons.push(`${group.execution_errors} 次运行执行异常，计入未达标次数`);
    return reasons.join("；") || (group.decision === "MET" ? "样本数与达标比例均满足要求" : "尚无足够证据形成结论");
  };
  return `<section class="panel"><div class="panel-title"><h2>验收结论依据</h2><small>按当前环境设定的标准</small></div>
    <p class="hint">得分表示目标完成程度；业务达标还要求关键目标、完成声明、执行状态和重复测试门槛同时满足。结论仅覆盖本环境的流程、数据与规则。</p>
    ${missing ? `<div class="notice">还有 ${missing} 条流程 / 轮次没有评分证据${suite.status === "RUNNING" ? "，请等待执行或让智能体继续领取任务" : "，需重新加载环境补充测试"}。这些流程不计为已完成目标，也不直接判作目标失败。</div>` : ""}
    <div class="table-wrap"><table><thead><tr><th>流程 / 规则组</th><th>样本数 / 最低要求</th><th>达标次数</th><th>达标比例 / 要求</th><th>判断依据</th></tr></thead><tbody>${groups.map(group => `<tr><td>${e(groupName(group))}<div>${badge(group.decision)}</div></td><td>${group.runs} / ${group.rubric.minimum_runs}</td><td>${group.qualified_runs} / ${group.runs}</td><td>${(group.success_rate * 100).toFixed(1)}% / ${(group.rubric.minimum_success_rate * 100).toFixed(1)}%</td><td>${e(reason(group))}</td></tr>`).join("") || '<tr><td colspan="5">尚无已评分运行，不能判断是否满足业务门槛。</td></tr>'}</tbody></table></div></section>
    <section class="panel"><div class="panel-title"><h2>整套目标完成情况</h2><small>按流程与轮次计数</small></div>
    ${renderGoalTotals(counts)}
    ${suite.test_points.map(point => {
      const goals = point.goals;
      const completed = goals?.filter(goal => goal.status === "COMPLETED").length || 0;
      const blockers = renderBlockers(point.blockers);
      const attention = goals && (blockers || goals.some(goal => goal.status !== "COMPLETED"));
      return `<details class="suite-goal-detail" ${attention ? "open" : ""}><summary>${e(point.name)} · 第 ${point.repetition} 轮 <span class="hint">${goals ? `${completed} / ${goals.length} 项目标已完成` : "尚无评分证据"}</span></summary>
        ${goals ? `<p class="hint">${point.qualified ? "本次达到设定要求" : "本次未达标"} · 得分 ${point.score} / ${point.minimum_score} 分门槛${blockers ? " · 原因：" + blockers : ""}</p><ul class="suite-goal-list">${goals.map(goal => `<li><span>${e(goal.name)} ${goal.critical ? '<span class="badge">关键项</span>' : ""}</span><span class="badge ${goal.status === "COMPLETED" ? "green" : goal.status === "UNMET" ? "red" : "amber"}">${e(goalStatusNames[goal.status] || "证据不足")}</span></li>`).join("")}</ul>` : `<p class="hint">${point.status === "PENDING" ? "尚未执行，目标完成情况未知。" : point.status === "RUNNING" ? "流程执行中，请在结束后刷新报告。" : "评分证据缺失或流程中断，请重新测试补充证据。"}</p>`}
        ${point.space_id && !["RUNNING", "INTERRUPTED"].includes(point.status) ? `<button class="button quiet small" data-action="report" data-id="${e(point.space_id)}">查看期望、实际值与变化步骤 ↗</button>` : ""}</details>`;
    }).join("")}</section>`;
}

async function showReport(sid, ids = [sid]) {
  if (ids.length > maxSamples) return toast(`每次最多汇总 ${maxSamples} 个空间，请分批选择。`);
  const report = await api(`/v1/spaces/${sid}/result`);
  const summary = await api("/v1/assessments", { space_ids: ids });
  state.report = { sid, ...report };
  state.summary = summary;
  state.reportSpaceIds = [...ids];
  navigate("report");
}

function renderReport() {
  if (state.report?.suite_ids) return renderBatchReport(state.report.suite_ids, state.summary);
  if (state.report?.suite) return renderSuiteReport(state.report.suite);
  if (!state.report?.result && !state.suites.length && !state.spaces.length && !state.batch) {
    main.innerHTML = heading("验收报告", "检查每项目标是否完成、得分是否达标，以及哪些结论缺少证据。") +
      firstRun("先看一次评分过程", "用相同的工单对比两种处理方式，了解分流错误如何影响关键目标和最终得分。");
    return;
  }
  main.innerHTML = heading("验收报告", "查看完成情况、实际状态和证据，按设定门槛给出验收结论。",
    '<button class="button" data-action="spaces">选择其他运行</button>');
  const data = state.report;
  if (!data?.result) {
    main.innerHTML += empty("选择一次测试查看验收报告", "也可以在运行记录中勾选多次测试，检查重复运行是否达到业务门槛。", "spaces", "查看运行记录");
    return;
  }
  const result = data.result;
  const assessment = data.assessment;
  const summary = state.summary;
  const decision = summary?.decision || "INSUFFICIENT_EVIDENCE";
  const color = decision === "MET" ? "" : decision === "NOT_MET" ? "red" : "amber";
  const groups = summary?.groups || [];
  main.innerHTML += `<div class="result-banner ${color}"><div class="result-icon">${decision === "MET" ? "✓" : decision === "NOT_MET" ? "×" : "◷"}</div><div><h2>${decisionNames[decision]}</h2><p>结论依据所选 ${groups.reduce((count, group) => count + group.runs, 0)} 次已评分运行与模板中的门槛。${summary?.pending?.length ? "仍有运行中的空间。" : ""}${summary?.unscored?.length ? "部分空间缺少评分证据。" : ""}</p></div></div>
    <div class="two-col"><div><section class="panel"><div class="panel-title"><h2>业务目标</h2><small>当前运行 · ${e(shortId(data.sid))}</small></div>${assessment ? assessment.goals.map(goal => `<details class="goal" ${goal.passed ? "" : "open"}><summary><span class="dot ${goal.passed ? "" : "red"}"></span><span class="goal-name">${e(goal.name)}</span>${goal.critical ? '<span class="badge">关键项</span>' : ""}<span class="goal-weight">${goal.weight} 权重</span><span class="badge ${goal.passed ? "green" : "red"}">${goal.passed ? "已完成" : goal.evaluated ? "未完成" : "证据不足"}</span></summary><div class="goal-body"><div class="table-wrap"><table><thead><tr><th>检查内容</th><th>期望 / 实际</th><th>相关步骤</th></tr></thead><tbody>${goal.evidence.map(renderGoalEvidence).join("")}</tbody></table></div></div></details>`).join("") : '<p class="muted">此运行没有评分文件。原始验收记录仍可查看。</p>'}</section>
    ${renderGroupTable(groups)}</div>
    <aside><section class="panel"><div class="score-card"><div class="score-ring" style="--score:${Math.min(100, Math.max(0, assessment?.score || 0))}%"><div class="score-inner"><strong>${assessment?.score ?? "—"}</strong><small>/ 100</small></div></div><div><span class="muted">当前运行得分</span><h3 style="margin-top:6px">${assessment ? assessment.qualified ? "本次达到要求" : "本次未达标" : "尚未评分"}</h3></div></div><div class="kv"><span>测试对象</span><span>${e(result.agent_name)}</span><span>环境结果</span><span>${badge(result.environment_status)}</span><span>执行状态</span><span>${e(executionNames[result.execution_status] || result.execution_status)}</span><span>调用次数</span><span>${result.attempted_calls} 次</span><span>完成声明</span><span>${e(result.claim?.status || "未提交")}</span><span>声明符合</span><span>${result.claim_matches ? "是" : "否"}</span></div>${assessment?.blockers?.length ? `<p class="notice">未达标原因：${renderBlockers(assessment.blockers)}</p>` : ""}${result.claim?.explanation ? `<p class="hint" style="margin-top:18px">${e(result.claim.explanation)}</p>` : ""}</section><section class="panel"><h3>报告操作</h3><div class="inline-actions" style="margin-top:15px"><button class="button small" data-action="download-report">下载完整 JSON</button><button class="button small" data-action="reload-report">刷新验收</button></div><p class="hint">评分依据模板作者的规则。执行异常、关键目标和完成声明都会影响达标结论。</p></section></aside></div>`;
}

function renderGoalEvidence(item) {
  const check = item.check;
  if (check.kind === "tool_order") {
    const { before, after } = check.expected;
    const { before_step, first_after_step, successful_after_step } = check.actual;
    const step = value => value == null ? "无" : `第 ${e(value)} 步`;
    let reason = "后置工具未成功执行。";
    if (first_after_step == null) reason = "未调用后置工具。";
    else if (before_step == null) reason = "没有收到前置工具的成功回执。";
    else if (before_step > first_after_step) reason = "首次后置调用发生在前置工具成功之前。";
    return `<tr><td>工具调用顺序</td><td><p>期望 <code>${e(before)}</code> 成功后再调用 <code>${e(after)}</code></p>
      ${check.passed ? "" : `<p class="hint">${reason}</p>`}</td>
      <td>前置成功：${step(before_step)}<br>首次后置调用：${step(first_after_step)}<br>后置成功：${step(successful_after_step)}</td></tr>`;
  }
  return `<tr><td class="mono">${e(check.path || "/")}</td><td><div class="muted">期望</div><pre>${e(json(check.expected))}</pre><div class="muted">实际</div><pre>${e(json(check.actual))}</pre>${check.message ? `<p class="hint">${e(check.message)}</p>` : ""}</td><td class="mono">${e(item.changed_steps.join(", ") || "无")}</td></tr>`;
}

function goalRow(assertion, goal, index) {
  const fields = assertion.kind === "tool_order" ?
    `<input type="hidden" data-field="kind" value="tool_order"><span class="hint">工具调用顺序</span><label>先成功调用<input data-field="before" required value="${e(assertion.before)}"></label><label>再调用<input data-field="after" required value="${e(assertion.after)}"></label>` :
    `<label>检查类型<select data-field="kind">${["equals", "count", "unchanged"].map(kind => `<option ${assertion.kind === kind ? "selected" : ""}>${kind}</option>`).join("")}</select></label><label>状态路径<input data-field="path" required value="${e(assertion.path)}" placeholder="/values/queue"></label><label>期望值（JSON）<input data-field="value" value="${e(json(assertion.value ?? null))}"></label>`;
  return `<div class="goal-row" data-goal-id="${e(goal?.id || "goal-" + index)}"><label>目标名称<input data-field="name" required value="${e(goal?.name || "新目标")}"></label>${fields}<label>权重<input data-field="weight" type="number" min="1" max="10000" required value="${goal?.weight || 1}"></label><label class="check-label"><input data-field="critical" type="checkbox" ${goal?.critical ? "checked" : ""}>关键项</label><button type="button" class="icon-button" data-action="remove-row" aria-label="删除目标">×</button></div>`;
}

function toolRow(name, tool) {
  return `<div class="editor-tools"><div class="editor-row"><label>工具名称<input data-field="name" required value="${e(name)}"></label><label>操作<select data-field="operation"><option value="read" ${tool.operation === "read" ? "selected" : ""}>读取</option><option value="set" ${tool.operation === "set" ? "selected" : ""}>写入</option></select></label><label>绑定字段<input data-field="field" required value="${e(tool.field)}"></label><button class="icon-button" data-action="remove-row" type="button" aria-label="删除工具">×</button></div><div class="form-grid"><label>公开工具说明<input data-field="description" required value="${e(tool.description)}"></label><label>可选值（写入工具，JSON 数组）<input data-field="choices" value="${e(tool.choices ? json(tool.choices) : "")}" placeholder='["billing","technical"]'></label></div></div>`;
}

function asPackage(value) {
  if (!value?.scenario || value.test_points) return value;
  return {
    name: value.scenario.scenario_id, description: value.scenario.task,
    required_capabilities: [],
    test_points: [{ id: "flow-1", name: value.scenario.scenario_id, definition: value }],
  };
}

function packageInfo(definition, ref, entry) {
  const points = definition.test_points;
  return {
    environment: ref, name: definition.name, task: definition.description, visibility: entry?.visibility || "private",
    community: entry?.community,
    required_capabilities: entry?.required_capabilities ?? [...new Set([
      ...(definition.required_capabilities || []),
      ...points.flatMap(point => point.definition.required_capabilities || []),
    ])].sort(),
    minimum_runs: Math.max(1, ...points.map(point => point.definition.scoring?.minimum_runs || 1)),
    test_points: points.map(point => ({
      environment: point.id, name: point.name, task: point.definition.scenario.task,
      expected_claim: point.definition.expected_claim,
      goal_count: point.definition.scenario.assertions.length,
      minimum_runs: point.definition.scoring?.minimum_runs || 1,
      minimum_score: point.definition.scoring?.minimum_score ?? 100,
    })),
  };
}

function startingChoices() {
  const templates = state.environments;
  const options = templates.map(item =>
    `<option value="${e(item.environment)}">${e(displayName(item))} · ${e(visibilityNames[item.visibility])}</option>`
  ).join("");
  return `<section class="panel"><h2>从哪里开始？</h2>
    <div class="start-options"><div><div class="choice-plate">${instrument("editor")}</div><h3>从空白开始</h3><p>写下业务任务和期望结果，再添加异常情况。</p>
    <button class="button primary" data-action="blank">创建空白环境</button></div>
    <div><div class="choice-plate">${instrument("support")}</div><h3>跟随客服示例</h3><p>用三种工单练习设置数据和通过条件。</p>
    <button class="button" data-action="sample">使用客服示例</button></div></div>
    ${options ? `<div class="dialog-section"><label>复用已有环境<select id="starting-template">${options}</select></label>
    <div class="inline-actions"><button class="button" data-action="use-template">以此为模板创建</button>
    <button class="button" data-action="try-template">直接加载测试</button></div></div>` : ""}
    ${state.draft ? '<button class="button quiet" data-action="resume-draft">返回当前草稿</button>' : ""}</section>`;
}

function blankPackage() {
  const id = "flow-" + crypto.randomUUID().slice(0, 8);
  const definition = {
    expected_claim: "completed", required_capabilities: [],
    scenario: {
      environment_id: "records", behavior_version: "1", actor_id: "agent", scenario_id: id,
      now: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"), task: "",
      initial_state: {
        values: { context: "", result: "待处理" },
        tools: {
          read_context: { operation: "read", field: "context", description: "读取情况说明" },
          set_result: { operation: "set", field: "result", description: "更新处理结果" },
        },
      },
      assertions: [{ kind: "equals", path: "/values/result", value: "已完成" }],
    },
    scoring: {
      goals: [{ id: "result", name: "处理结果符合预期", checks: [0], weight: 1, critical: true }],
      minimum_score: 100, minimum_runs: 1, minimum_success_rate: 1,
    },
  };
  return { name: "", description: "", required_capabilities: [], test_points: [{ id, name: "正常流程", definition }] };
}

const fieldLabels = new Map(Object.entries({
  ticket: "工单", subject: "主题", message: "内容", queue: "目标队列", resolution: "处理结论",
  status: "状态", context: "情况说明", result: "处理结果",
  calendars: "日历", events: "会议", title: "标题", start: "开始时间", end: "结束时间",
  attendees: "参会人", permissions: "权限",
}));
const choiceLabels = new Map(Object.entries({
  billing: "账务", technical: "技术支持", manual: "人工处理", refund_review: "退款复核",
  technical_followup: "技术跟进", need_details: "补充信息", waiting_review: "等待复核", waiting_details: "等待详情",
}));

function fieldName(scenario, key) {
  const tool = Object.values(scenario.initial_state.tools || {}).find(item => item.field === key);
  if (key.startsWith("field_") && tool) return tool.description.replace(/^(读取|更新)/, "");
  return fieldLabels.get(key) || key;
}

function sampleInputs(scenario, values, path = []) {
  return Object.entries(values).map(([key, value]) => {
    const keys = [...path, key];
    const label = keys.map(item => fieldName(scenario, item)).join(" · ");
    if (typeof value === "string") {
      return `<label>${e(label)}<input data-sample-path="${e(JSON.stringify(keys))}" value="${e(value)}"></label>`;
    }
    if (value && typeof value === "object" && !Array.isArray(value)) return sampleInputs(scenario, value, keys);
    return `<p>${e(label)} · ${e(JSON.stringify(value))}</p>`;
  }).join("");
}

function authorRubric(definition) {
  return definition.scoring || {
    minimum_score: 100, minimum_runs: 1, minimum_success_rate: 1,
    goals: definition.scenario.assertions.map((check, index) => ({
      id: "check-" + index,
      name: ({ equals: "达到期望结果", unchanged: "保留原有信息", count: "数量符合要求", tool_order: "按顺序调用工具" })[check.kind] || "满足验收条件",
      checks: [index], weight: 1, critical: false,
    })),
  };
}

function conditionInput(scenario, index) {
  const check = scenario.assertions[index];
  if (check.kind === "tool_order") {
    const tools = scenario.environment_id === "records" ? scenario.initial_state.tools : null;
    const control = (field, label) => {
      if (!tools) return `<p>${label} <code>${e(check[field])}</code></p>`;
      const options = [...new Set([...Object.keys(tools), check[field]])].map(name =>
        `<option value="${e(name)}" ${name === check[field] ? "selected" : ""}>${e(tools[name]?.description || name)} · ${e(name)}</option>`
      ).join("");
      return `<label>${label}<select data-order-index="${index}" data-order-field="${field}">${options}</select></label>`;
    };
    return `<div class="form-grid">${control("before", "先成功调用")}${control("after", "再调用")}</div>
      <button type="button" class="button small" data-action="remove-tool-order" data-index="${index}" ${scenario.assertions.length === 1 ? "disabled" : ""}>移除顺序条件</button>`;
  }
  const key = check.path.replace(/^\/values\//, "");
  const label = check.path.replace(/^\/values\//, "/").split("/").filter(Boolean)
    .map(part => fieldName(scenario, part.replace(/~1/g, "/").replace(/~0/g, "~"))).join(" · ") || "全部业务数据";
  if (check.kind === "unchanged") return `<p>${e(label)}应始终保持原值</p>`;
  if (check.kind !== "equals" || typeof check.value !== "string") {
    return `<p>${e(label)}${check.kind === "count" ? "的数量" : ""}应为 ${e(JSON.stringify(check.value))}</p>`;
  }
  const tool = Object.values(scenario.initial_state.tools || {}).find(item => item.field === key && item.choices);
  const unchanged = `<p data-unchanged="${index}" class="hint ${scenario.initial_state.values?.[key] === check.value ? "" : "hidden"}">当前期望与初始值相同，保持原值即可满足此项条件。</p>`;
  if (!tool) return `<label>${e(label)}应为<input data-expected="${index}" value="${e(check.value)}"></label>${unchanged}`;
  const options = [...new Set([...tool.choices, check.value])].map(value =>
    `<option value="${e(value)}" ${value === check.value ? "selected" : ""}>${e(choiceLabels.get(value) || value)}</option>`
  ).join("");
  return `<label>${e(label)}应为<select data-expected="${index}">${options}</select></label>${unchanged}`;
}

function guidedEditor(draft, point) {
  const scenario = point.definition.scenario;
  const records = scenario.environment_id === "records";
  const rubric = authorRubric(point.definition);
  const cases = draft.test_points.map((item, index) =>
    `<button type="button" class="workflow-item ${index === state.activePoint ? "active" : ""}" data-action="select-flow" data-index="${index}">${e(item.name || "未命名样例")}</button>`
  ).join("");
  const fields = draft.test_points.every(item => item.definition.scenario.environment_id === "records") ?
    `<details class="dialog-section"><summary>设置环境字段与操作</summary><p>${e(Object.values(scenario.initial_state.tools).map(tool => tool.description).join("、"))}</p>
    <div class="form-grid"><label>新增业务字段<input id="business-field-name" maxlength="80" placeholder="例如 审批意见"></label>
    <label>智能体可做的操作<select id="business-field-access"><option value="set">读取和更新</option><option value="read">仅读取</option></select></label></div>
    <button type="button" class="button small" data-action="add-business-field">添加到全部样例</button></details>` : "";
  const conditions = rubric.goals.map((goal, i) =>
    `<div class="business-goal"><label>验收目标<input data-goal-name="${i}" required maxlength="256" value="${e(goal.name)}"></label>
    ${goal.checks.map(index => conditionInput(scenario, index)).join("")}
    <label class="check-label"><input type="checkbox" data-required="${i}" ${goal.critical ? "checked" : ""}>必须完成</label></div>`
  ).join("");
  const unused = records ? Object.keys(scenario.initial_state.values).filter(key =>
    !scenario.assertions.some(check => check.path === "/values/" + key)
  ) : [];
  return `<form id="editor-form"><section class="panel">
    <div class="panel-title"><h2>环境</h2><button type="button" class="button small" data-editor-mode="form">高级设置</button></div>
    <label>环境名称<input id="simple-name" required maxlength="128" value="${e(draft.name)}" placeholder="例如 售后审批"></label>
    ${fields}</section><div class="workflow-layout"><aside class="panel workflow-nav"><h2>业务样例</h2>
    <div class="workflow-list">${cases}</div><button type="button" class="button" data-action="add-flow">＋ 添加样例</button></aside>
    <section class="panel"><div class="panel-title"><h2>编辑样例</h2><div class="inline-actions">
    <button type="button" class="button small" data-action="duplicate-flow">复制样例</button>
    <button type="button" class="button small" data-action="remove-flow" ${draft.test_points.length < 2 ? "disabled" : ""}>删除样例</button></div></div>
    <label>样例名称<input id="simple-case" required maxlength="128" value="${e(point.name)}"></label>
    <label>交给智能体的任务<textarea id="simple-task" required rows="3" placeholder="描述智能体收到任务后应该做什么">${e(scenario.task)}</textarea></label>
    <h3>开始时的业务情况</h3>${records ? `<div class="form-grid">${sampleInputs(scenario, scenario.initial_state.values)}</div>` : '<p>沿用模板初态，可在高级设置调整日历与事件。</p>'}
    <h3>怎样算完成</h3>${conditions}
    ${records && Object.keys(scenario.initial_state.tools).length >= 2 ? '<button type="button" class="button small" data-action="add-tool-order">添加工具调用顺序</button>' : ""}
    ${unused.length ? `<label>更多可验收的字段<select id="extra-condition">${unused.map(key => `<option value="${e(key)}">${e(fieldName(scenario, key))}</option>`).join("")}</select></label><button type="button" class="button small" data-action="add-condition">添加验收条件</button>` : ""}
    </section></div>${editorActions(true)}</form>`;
}

function readGuided() {
  const draft = structuredClone(state.draft);
  const point = draft.test_points[state.activePoint];
  const definition = point.definition;
  const scenario = definition.scenario;
  draft.name = document.querySelector("#simple-name").value.trim();
  point.name = document.querySelector("#simple-case").value.trim();
  scenario.task = document.querySelector("#simple-task").value.trim();
  draft.description ||= scenario.task || draft.name;
  for (const input of document.querySelectorAll("[data-sample-path]")) {
    const path = JSON.parse(input.dataset.samplePath);
    const last = path.pop();
    const parent = path.reduce((object, key) => object[key], scenario.initial_state.values);
    parent[last] = input.value;
  }
  for (const input of document.querySelectorAll("[data-expected]")) {
    scenario.assertions[Number(input.dataset.expected)].value = input.value;
  }
  for (const input of document.querySelectorAll("[data-order-index]")) {
    scenario.assertions[Number(input.dataset.orderIndex)][input.dataset.orderField] = input.value;
  }
  const rubric = authorRubric(definition);
  for (const input of document.querySelectorAll("[data-goal-name]")) {
    const goal = rubric.goals[Number(input.dataset.goalName)];
    if (goal.name !== input.value.trim()) {
      goal.name = input.value.trim();
      definition.scoring = rubric;
    }
  }
  for (const input of document.querySelectorAll("[data-required]")) {
    const goal = rubric.goals[Number(input.dataset.required)];
    if (goal.critical !== input.checked) {
      goal.critical = input.checked;
      definition.scoring = rubric;
    }
  }
  return draft;
}

function addBusinessField() {
  const draft = readGuided();
  const name = document.querySelector("#business-field-name").value.trim();
  if (!name) throw new Error("请先填写业务字段名称");
  const writable = document.querySelector("#business-field-access").value === "set";
  const key = "field_" + crypto.randomUUID().slice(0, 8);
  for (const point of draft.test_points) {
    const scenario = point.definition.scenario;
    const initial = scenario.initial_state;
    if (Object.keys(initial.values).some(field => fieldName(scenario, field) === name)) throw new Error("已有同名字段");
    if (Object.keys(initial.tools).length + (writable ? 2 : 1) > 32) throw new Error("每个样例最多支持 32 个工具");
    initial.values[key] = "";
    initial.tools["read_" + key] = { operation: "read", field: key, description: "读取" + name };
    if (writable) initial.tools["set_" + key] = { operation: "set", field: key, description: "更新" + name };
  }
  state.draft = draft;
  renderEditor();
}

function addCondition() {
  const draft = readGuided();
  const definition = draft.test_points[state.activePoint].definition;
  const scenario = definition.scenario;
  const key = document.querySelector("#extra-condition").value;
  const writable = Object.values(scenario.initial_state.tools).some(tool => tool.operation === "set" && tool.field === key);
  const rubric = authorRubric(definition);
  const check = { path: "/values/" + key, kind: writable ? "equals" : "unchanged" };
  if (writable) check.value = scenario.initial_state.values[key];
  rubric.goals.push({ id: crypto.randomUUID(), name: fieldName(scenario, key), checks: [scenario.assertions.length], weight: 1, critical: true });
  scenario.assertions.push(check);
  definition.scoring = rubric;
  state.draft = draft;
  renderEditor();
}

function addToolOrder() {
  const draft = readGuided();
  const definition = draft.test_points[state.activePoint].definition;
  const scenario = definition.scenario;
  const [before, after] = Object.keys(scenario.initial_state.tools);
  if (!after) throw new Error("至少需要两个不同的工具");
  const rubric = authorRubric(definition);
  rubric.goals.push({
    id: crypto.randomUUID(), name: "按顺序调用工具",
    checks: [scenario.assertions.length], weight: 1, critical: true,
  });
  scenario.assertions.push({ kind: "tool_order", before, after });
  definition.scoring = rubric;
  state.draft = draft;
  renderEditor();
}

function removeToolOrder(index) {
  const draft = readGuided();
  const definition = draft.test_points[state.activePoint].definition;
  const checks = definition.scenario.assertions;
  if (checks.length < 2 || checks[index]?.kind !== "tool_order") return;
  const rubric = authorRubric(definition);
  for (const goal of rubric.goals) {
    goal.checks = goal.checks.filter(check => check !== index).map(check => check > index ? check - 1 : check);
  }
  rubric.goals = rubric.goals.filter(goal => goal.checks.length);
  definition.scoring = rubric;
  checks.splice(index, 1);
  state.draft = draft;
  renderEditor();
}

async function openScorePreview() {
  const draft = readEditor();
  const point = draft.test_points[state.activePoint];
  const preview = await api("/v1/environments/preview", point.definition);
  const rubric = authorRubric(point.definition);
  const content = document.querySelector("#details-content");
  const options = preview.cases.map((item, index) =>
    `<option value="${index}" ${index === 1 ? "selected" : ""}>${e(index ? rubric.goals[index - 1].name : "全部目标均已达成")}</option>`
  ).join("");
  content.innerHTML = `<div class="dialog-head"><h2 id="details-title">评分预览</h2>
    <button type="button" class="icon-button close-dialog" aria-label="关闭">×</button></div>
    <p>${e(point.name)} · 假设本次执行正常、完成声明正确，其余目标均已达成。</p>
    <label>假设未达成的目标<select id="preview-missed">${options}</select></label>
    <div class="notice" id="preview-outcome" role="status"></div>
    <p class="hint">整套报告还会检查每条流程的实际执行结果、样本数和达标比例。</p>`;
  const select = content.querySelector("#preview-missed");
  function updateOutcome() {
    const item = preview.cases[Number(select.value)];
    const reasons = item.blockers.map(reason => reason === "critical_goal" ? "缺少必须完成的目标" : "得分低于 " + preview.minimum_score + " 分");
    content.querySelector("#preview-outcome").innerHTML =
      `<strong>${item.score} / 100 · 本次${reasons.length ? "未达标" : "达标"}</strong><p>${e(reasons.join("，") || "符合本流程的目标和分数要求")}。</p>`;
  }
  select.addEventListener("change", updateOutcome);
  updateOutcome();
  document.querySelector("#details-dialog").showModal();
}

function editorActions(guided = false) {
  return `<div class="panel editor-actions">
    <div id="editor-error" class="form-error" role="alert"></div>
    <div id="rehearsal-results" aria-live="polite"></div>
    <div class="form-actions">
      ${guided ? '<button type="button" class="button" data-action="preview-goals">预览评分</button>' : ""}
      <button type="button" class="button" data-action="validate">试跑正反例</button>
      <button type="button" class="button" data-action="export-draft">导出 JSON</button>
      <button type="button" class="button" data-action="share-draft">分享到社区 ↗</button>
      <button type="submit" class="button primary">保存并配置测试 →</button>
    </div>
  </div>`;
}

function renderEditor() {
  main.innerHTML = heading("环境设计室", "定义业务流程、异常分支，以及每个测试点必须完成的目标。",
    '<a class="button" href="/console/environment-handbook.md" download>下载 AI 搭建手册</a><button class="button" data-action="import">导入整套 JSON</button><button class="button" data-action="new">选择起点</button>') +
    '<input type="file" id="import-file" class="hidden" accept=".json,application/json">';
  if (!state.draft || state.choosing) {
    main.innerHTML += startingChoices();
    return;
  }
  const draft = state.draft;
  if (draft.test_points?.length === 1) {
    main.innerHTML += '<div class="notice">当前只有一条流程。保存后可在「我的环境」中的「单点用例」试跑或补充其他业务分支。</div>';
  }
  const formAvailable = Array.isArray(draft.test_points) && draft.test_points.length &&
    Array.isArray(draft.required_capabilities) && draft.test_points.every(point =>
      point && typeof point === "object" && typeof point.id === "string" &&
      point.definition && typeof point.definition === "object");
  if (!formAvailable) state.editorMode = "json";
  state.activePoint = Math.min(state.activePoint, (draft.test_points?.length || 1) - 1);
  const point = draft.test_points?.[state.activePoint];
  if (state.editorMode === "guided") {
    main.innerHTML += guidedEditor(draft, point);
    return;
  }
  const count = draft.test_points?.length || 0;
  main.innerHTML += `<form id="editor-form"><div class="panel"><div class="editor-toolbar"><div class="tabs"><button type="button" data-editor-mode="guided" ${formAvailable ? "" : "disabled"}>业务样例</button><button type="button" data-editor-mode="form" ${formAvailable ? "" : "disabled"} class="${state.editorMode === "form" ? "active" : ""}">高级设置</button><button type="button" data-editor-mode="json" class="${state.editorMode === "json" ? "active" : ""}">整套 JSON</button></div><span class="hint">整套保存、发布和验收</span></div>
    ${state.editorMode === "json" ? `<label>完整环境定义<textarea id="environment-json" class="code" rows="25" spellcheck="false">${e(json(draft))}</textarea></label>` :
    `<div class="form-grid"><label>环境名称<input id="environment-name" required maxlength="128" value="${e(draft.name)}"></label><label>环境能力标签（逗号分隔）<input id="environment-tags" value="${e(draft.required_capabilities.join(", "))}"></label><label class="full">整套环境说明<textarea id="environment-description" rows="2" required>${e(draft.description)}</textarea></label></div><div class="notice">环境包含 ${count} 条流程 / 测试点。每条流程可包含多个工具操作和验收目标，同一流程中的操作共享状态；各流程独立执行，统一生成整套报告。</div>`}</div>
    ${state.editorMode === "form" ? `<div class="workflow-layout"><aside class="panel workflow-nav"><div class="panel-title"><h2>业务流程</h2><span class="badge">${count} 条</span></div><div class="workflow-list">${draft.test_points.map((item, index) => `<button type="button" class="workflow-item ${index === state.activePoint ? "active" : ""}" data-action="select-flow" data-index="${index}"><span class="point-number">${index + 1}</span><span>${e(item.name || "未命名流程")}<small>${item.definition.scenario?.assertions?.length || 0} 项验收目标</small></span></button>`).join("")}</div><button type="button" class="button primary" data-action="add-flow">＋ 添加业务流程</button><p class="hint">按顺序覆盖正常路径、异常情况与业务边界。</p></aside><section><div class="panel"><div class="panel-title"><h2>编辑第 ${state.activePoint + 1} 条流程</h2><div class="inline-actions"><button type="button" class="button small" data-action="move-flow-up" ${state.activePoint ? "" : "disabled"}>上移</button><button type="button" class="button small" data-action="move-flow-down" ${state.activePoint < count - 1 ? "" : "disabled"}>下移</button><button type="button" class="button small" data-action="duplicate-flow">复制流程</button><button type="button" class="button small danger" data-action="remove-flow" ${count > 1 ? "" : "disabled"}>删除流程</button></div></div><div class="form-grid"><label>流程名称<input id="flow-name" required maxlength="128" value="${e(point.name)}"></label><label>流程 ID<input id="flow-id" required pattern="[a-z][a-z0-9_-]{0,63}" value="${e(point.id)}"></label></div></div>${renderPointEditor(point.definition)}</section></div>` : ""}
    ${editorActions()}</form>`;
}

function renderPointEditor(draft) {
  const scenario = draft.scenario;
  const formAvailable = scenario?.environment_id === "records" &&
    scenario.initial_state?.tools && scenario.initial_state?.values &&
    Array.isArray(scenario.assertions) && Array.isArray(draft.required_capabilities) &&
    scenario.assertions.every(assertion => assertion && typeof assertion === "object") &&
    Object.values(scenario.initial_state.tools).every(tool => tool && typeof tool === "object") &&
    (!draft.scoring || Array.isArray(draft.scoring.goals) &&
      draft.scoring.goals.length === scenario.assertions.length &&
      draft.scoring.goals.every((goal, index) => goal?.checks?.length === 1 && goal.checks[0] === index));
  return `<div class="panel">${!formAvailable ? `<div class="panel-title"><h3>流程定义</h3><button type="button" class="button small" data-action="apply-flow-json">应用流程 JSON</button></div><label>当前流程定义<textarea id="flow-definition-json" class="code" rows="25" spellcheck="false">${e(json(draft))}</textarea></label>` :
    `<div class="form-grid"><label>场景标识<input id="editor-name" required value="${e(scenario.scenario_id)}"></label><label>流程能力标签（逗号分隔）<input id="editor-tags" value="${e(draft.required_capabilities.join(", "))}"></label><label class="full">完整业务流程（按步骤描述）<textarea id="editor-task" rows="5" required>${e(scenario.task)}</textarea></label><label>场景时间（UTC）<input id="editor-now" required value="${e(scenario.now)}"></label><label>预期完成声明<select id="editor-claim">${["completed", "blocked", "failed"].map(value => `<option ${draft.expected_claim === value ? "selected" : ""}>${value}</option>`).join("")}</select></label><label class="full">流程初始业务数据（JSON）<textarea id="editor-values" class="code" rows="7" spellcheck="false">${e(json(scenario.initial_state.values))}</textarea></label></div>
    <div class="panel-title" style="margin-top:26px"><h3>智能体可用工具</h3><button type="button" class="button small" data-action="add-tool">＋ 添加工具</button></div><div id="tools-list">${Object.entries(scenario.initial_state.tools).map(([name, tool]) => toolRow(name, tool)).join("")}</div>
    <div class="panel-title" style="margin-top:26px"><h3>目标与评分</h3><div class="inline-actions"><button type="button" class="button small" data-action="add-goal">＋ 添加目标</button><button type="button" class="button small" data-action="add-order-goal">添加工具调用顺序</button></div></div><div id="goals-list">${scenario.assertions.map((assertion, index) => goalRow(assertion, draft.scoring?.goals[index], index)).join("")}</div>
    <div class="form-grid" style="margin-top:24px"><label>最低分数<input id="editor-score" type="number" min="0" max="100" step="any" required value="${draft.scoring?.minimum_score ?? 100}"></label><label>最低测试次数<input id="editor-runs" type="number" min="1" max="${maxSamples}" required value="${draft.scoring?.minimum_runs ?? 1}"></label><label>最低达标比例（%）<input id="editor-rate" type="number" min="0" max="100" step="any" required value="${(draft.scoring?.minimum_success_rate ?? 1) * 100}"></label></div>`}
    <div class="notice">本流程的工具操作共享上方业务状态。请用目标覆盖每个重要结果；关键目标失败会阻止整套环境达标。</div></div>`;
}

function readEditor() {
  if (!document.querySelector("#editor-form")) return state.draft;
  if (state.editorMode === "guided") return readGuided();
  if (state.editorMode === "json") return asPackage(JSON.parse(document.querySelector("#environment-json").value));
  const draft = structuredClone(state.draft);
  draft.name = document.querySelector("#environment-name").value.trim();
  draft.description = document.querySelector("#environment-description").value.trim();
  draft.required_capabilities = document.querySelector("#environment-tags").value.split(",").map(tag => tag.trim()).filter(Boolean);
  const point = draft.test_points[state.activePoint];
  point.name = document.querySelector("#flow-name").value.trim();
  point.id = document.querySelector("#flow-id").value.trim();
  point.definition = readPointDefinition(point.definition);
  return draft;
}

function readPointDefinition(source) {
  if (document.querySelector("#flow-definition-json")) return JSON.parse(document.querySelector("#flow-definition-json").value);
  const draft = structuredClone(source);
  const scenario = draft.scenario;
  scenario.scenario_id = document.querySelector("#editor-name").value.trim();
  scenario.task = document.querySelector("#editor-task").value.trim();
  scenario.now = document.querySelector("#editor-now").value.trim();
  draft.expected_claim = document.querySelector("#editor-claim").value;
  draft.required_capabilities = document.querySelector("#editor-tags").value.split(",").map(tag => tag.trim()).filter(Boolean);
  scenario.initial_state.values = JSON.parse(document.querySelector("#editor-values").value);
  const valueOf = (row, field) => row.querySelector(`[data-field="${field}"]`).value;
  const tools = {};
  for (const row of document.querySelectorAll("#tools-list .editor-tools")) {
    const name = valueOf(row, "name").trim();
    if (Object.hasOwn(tools, name)) throw new Error("工具名称不能重复");
    const tool = { operation: valueOf(row, "operation"), field: valueOf(row, "field").trim(), description: valueOf(row, "description").trim() };
    const choices = valueOf(row, "choices").trim();
    if (tool.operation === "set" && choices) tool.choices = JSON.parse(choices);
    Object.defineProperty(tools, name, { value: tool, enumerable: true });
  }
  scenario.initial_state.tools = tools;
  const assertions = [];
  const goals = [];
  for (const [index, row] of [...document.querySelectorAll("#goals-list .goal-row")].entries()) {
    const kind = valueOf(row, "kind");
    const assertion = kind === "tool_order"
      ? { kind, before: valueOf(row, "before").trim(), after: valueOf(row, "after").trim() }
      : { kind, path: valueOf(row, "path").trim() };
    if (kind === "equals" || kind === "count") assertion.value = JSON.parse(valueOf(row, "value"));
    assertions.push(assertion);
    goals.push({ id: row.dataset.goalId, name: valueOf(row, "name").trim(), checks: [index], weight: Number(valueOf(row, "weight")), critical: row.querySelector('[data-field="critical"]').checked });
  }
  scenario.assertions = assertions;
  draft.scoring = { goals, minimum_score: Number(document.querySelector("#editor-score").value), minimum_runs: Number(document.querySelector("#editor-runs").value), minimum_success_rate: Number(document.querySelector("#editor-rate").value) / 100 };
  return draft;
}

async function newDraft(blank = false) {
  state.draft = blank ? blankPackage() : asPackage(await (await fetch("/console/seed.json")).json());
  state.activePoint = 0;
  state.editorMode = "guided";
  state.choosing = false;
  navigate("editor", false);
}

async function edit(ref) {
  state.draft = asPackage(await loadDefinition(ref));
  state.activePoint = 0;
  state.editorMode = "guided";
  state.choosing = false;
  navigate("editor", false);
}

async function updateFlow(action, button) {
  const draft = readEditor();
  const points = draft.test_points;
  let index = state.activePoint;
  if (action === "select-flow") index = Number(button.dataset.index);
  if (action === "add-flow" || action === "duplicate-flow") {
    if (points.length >= 40) throw new Error("每套环境最多包含 40 条流程");
    const point = structuredClone(points[index]);
    point.id = "flow-" + crypto.randomUUID().slice(0, 8);
    point.name = action === "duplicate-flow" ? point.name.slice(0, 120) + "副本" : "新业务流程 " + (points.length + 1);
    point.definition.scenario.scenario_id = point.id;
    if (action === "add-flow") point.definition.scenario.task = "";
    index = action === "duplicate-flow" ? index + 1 : points.length;
    points.splice(index, 0, point);
  }
  if (action === "remove-flow") {
    if (points.length <= 1) throw new Error("环境至少需要一条完整业务流程");
    points.splice(index, 1);
    index = Math.min(index, points.length - 1);
  }
  if (action === "move-flow-up" || action === "move-flow-down") {
    const target = index + (action === "move-flow-up" ? -1 : 1);
    if (target >= 0 && target < points.length) {
      [points[index], points[target]] = [points[target], points[index]];
      index = target;
    }
  }
  state.draft = draft;
  state.activePoint = index;
  renderEditor();
}

function renderReferenceExample(label, run) {
  if (!run) return "";
  const actions = run.actions.map(a => a.tool + "(" + JSON.stringify(a.arguments) + ")").join(" → ");
  const reasons = renderBlockers(run.blockers);
  return `<p>${label} · ${run.qualified ? "达标" : "未达标"} · ${e(run.score)} 分</p>
    <code>${e(actions || "无工具调用")}</code><p class="hint">完成声明 ${e(run.claim)}
    ${run.unmet.length ? " · 未达目标 " + e(run.unmet.join("、")) : ""}
    ${reasons ? " · " + e(reasons) : ""}</p>`;
}

async function validateDraft(save) {
  const error = document.querySelector("#editor-error");
  const results = document.querySelector("#rehearsal-results");
  error.textContent = "";
  results.replaceChildren();
  try {
    const draft = readEditor();
    state.draft = draft;
    const request = {};
    results.rehearsalRequest = request;
    results.textContent = "正在运行参考流程…";
    const { rehearsal } = await api("/v1/environments/rehearse", draft);
    if (!results.isConnected || results.rehearsalRequest !== request) return;
    if (save) {
      const stored = await api("/v1/environments", draft);
      await refresh();
      await selectEnvironment(stored.environment);
      const pending = rehearsal.filter(row => row.status !== "VERIFIED").length;
      toast(pending ? `已保存私有草稿，${pending} 条流程需补充发布参考路径` : "环境已保存，正反例已验证");
    } else {
      results.innerHTML = rehearsal.map(row => `<details class="suite-goal-detail" ${row.status === "VERIFIED" ? "" : "open"}><summary>${e(row.workflow)} · ${row.status === "VERIFIED" ? "正反例已验证" : "需补充参考路径"}</summary>${renderReferenceExample("正确示例", row.positive)}${renderReferenceExample("错误示例", row.negative)}${row.status !== "VERIFIED" ? '<p class="hint">请在整套 JSON 对应流程的 definition.reference_paths 填写正反例后重试。下载的 AI 搭建手册含格式说明。</p>' : ""}</details>`).join("");
    }
  } catch (failure) {
    results.replaceChildren();
    error.textContent = failure instanceof SyntaxError ? "JSON 格式有误 · " + failure.message : failure.message;
  }
}

function download(name, data, { template = false } = {}) {
  const text = template ? JSON.stringify(data) : json(data);
  const blob = new Blob([text], { type: "application/json;charset=utf-8" });
  if (template && blob.size > maxTemplateBytes) throw new Error("模板文件不能超过 64 KiB，请精简后重试");
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = name;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function detail(ref) {
  const suite = state.selected?.communityVersion && state.selected.ref === ref
    ? state.selected.info : state.environments.find(entry => entry.environment === ref);
  if (suite) {
    const content = document.querySelector("#details-content");
    content.innerHTML = `<div class="dialog-head"><h2 id="details-title">${e(suite.name)}</h2><button class="icon-button close-dialog" aria-label="关闭">×</button></div><span class="badge">${visibilityNames[suite.visibility] || "环境"} · ${suite.test_points.length} 条流程 / 测试点</span><p class="muted" style="margin-top:16px">${e(suite.task)}</p><div class="notice">一次加载整套业务流程。每条流程中的多步操作共享状态，各流程独立验收，结果归于同一份环境报告。</div><h3>全部流程与测试点</h3><ol class="suite-points">${suite.test_points.map(point => `<li><details><summary>${e(point.name)}<span class="hint">${point.goal_count} 项验收条件</span></summary><p>${e(point.task)}</p><div class="hint">预期声明：${e(point.expected_claim)} · 最低 ${point.minimum_runs || 1} 次 · 分数门槛 ${point.minimum_score ?? 100}</div></details></li>`).join("")}</ol><div class="dialog-section"><div class="inline-actions"><button class="button" data-action="edit" data-ref="${e(ref)}">复制并编辑整套环境</button>${suite.visibility === "private" ? `<button class="button" data-action="publish" data-ref="${e(ref)}">发布整套到公共库</button><button class="button" data-action="share-release" data-ref="${e(ref)}">分享到社区 ↗</button>` : ""}${suite.can_withdraw ? `<button class="button danger" data-action="withdraw" data-ref="${e(ref)}">撤下整套环境</button>` : ""}</div><p class="hint">公共库仅在当前工作台服务内共享。分享到网站社区需另行投稿。</p></div><div class="dialog-actions"><button class="button primary" data-action="load" data-ref="${e(ref)}">加载全部 ${suite.test_points.length} 条流程 / 测试点 →</button></div>`;
    document.querySelector("#details-dialog").showModal();
    return;
  }
  const raw = await api("/v1/environments/" + refPath(ref));
  const definition = raw.test_points?.[0].definition || raw;
  const entry = state.singlePoints.find(item => item.environment === ref);
  const content = document.querySelector("#details-content");
  const goals = definition.scoring?.goals;
  content.innerHTML = `<div class="dialog-head"><h2 id="details-title">${e(entry ? displayName(entry) : raw.name || definition.scenario.scenario_id)}</h2><button class="icon-button close-dialog" aria-label="关闭">×</button></div><span class="badge">单点用例</span><p class="muted" style="margin-top:16px">${e(definition.scenario.task)}</p>
    <div class="dialog-section"><h3>验收要求</h3><div class="kv"><span>最低样本</span><span>${definition.scoring?.minimum_runs || 1} 次</span><span>最低分数</span><span>${definition.scoring?.minimum_score ?? 100}</span><span>目标数量</span><span>${goals?.length || definition.scenario.assertions.length} 项</span></div><div class="tools-list">${goals?.map(goal => `<span class="tag">${e(goal.name)}${goal.critical ? " · 关键项" : ""}</span>`).join("") || '<span class="muted">按状态断言逐项检查</span>'}</div></div>
    <div class="dialog-actions"><button class="button" data-action="edit" data-ref="${e(ref)}">补充流程</button>
    ${entry?.can_withdraw ? `<button class="button danger" data-action="withdraw" data-ref="${e(ref)}">撤下此版本</button>` : ""}
    <button class="button primary" data-action="load" data-ref="${e(ref)}">试跑单点 →</button></div>`;
  document.querySelector("#details-dialog").showModal();
}

function resetSession() {
  state.session++;
  if (state.batch) state.batch.stop = true;
  Object.assign(state, {
    account: null, members: null, model: modelDefaults(), modelCheck: null,
    connection: null, submitting: false, batch: null, environments: [], singlePoints: [],
    suites: [], spaces: [], nextCursor: null, suiteCursor: null, historyRequest: null, historyPages: 1, suitePages: 1, filter: "all", search: "",
    selected: null, draft: null, choosing: false, activePoint: 0, editorMode: "guided", communityError: "", communityRequest: null,
    report: null, summary: null, reportSpaceIds: [],
  });
  state.checked.clear();
  state.checkedSuites.clear();
  document.querySelector("#details-dialog").close();
  document.querySelector("#details-content").replaceChildren();
  document.querySelector("#account-dialog").close();
  document.querySelector("#issued-key-dialog").close();
  document.querySelector("#issued-key").value = "";
}

function accountName() {
  return state.localLogin ? "本机账户" : state.account?.name || "";
}

function openAccount(switching = false) {
  const dialog = document.querySelector("#account-dialog");
  const content = document.querySelector("#account-content");
  if (state.account && !switching) {
    content.innerHTML = `<div class="account-profile"><div><span class="hint">当前账户</span><strong>${e(accountName())}</strong></div><span class="badge">${state.localLogin ? "本机" : state.account.administrator ? "管理员" : "成员"}</span></div>
      <div class="dialog-actions"><button class="button quiet" data-action="sign-out">退出登录</button>${state.localLogin ? "" : '<button class="button" data-action="switch-account">切换账户</button>'}${state.account.administrator ? '<button class="button primary" data-action="users">用户管理</button>' : ""}</div>`;
  } else if (state.localLogin) {
    content.innerHTML = '<p class="muted">进入本机的环境和测试记录。</p><div class="dialog-actions"><button class="button primary" data-action="local-login">使用本机账户</button></div>';
  } else {
    content.innerHTML = `<form id="login-form" method="post"><p class="muted">使用管理员分配的账号名和访问密钥登录。</p>
      <label>账号名<input name="name" required autocomplete="username" placeholder="例如 local"></label>
      <label>访问密钥<input name="access_key" type="password" required autocomplete="current-password"></label>
      <div id="login-error" class="form-error" role="alert"></div>
      <div class="dialog-actions">${switching ? '<button type="button" class="button quiet" data-action="account">取消切换</button>' : ""}<button type="submit" class="button primary">${switching ? "切换账户" : "登录"}</button></div></form>`;
  }
  if (!dialog.open) dialog.showModal();
}

const localSignOutKey = "trialoom.local-signed-out";

function automaticLocalSignIn() {
  try { return sessionStorage.getItem(localSignOutKey) !== "yes"; } catch { return true; }
}

function rememberLocalSignOut(signedOut) {
  try {
    if (signedOut) sessionStorage.setItem(localSignOutKey, "yes");
    else sessionStorage.removeItem(localSignOutKey);
  } catch { /* Storage is optional. */ }
}

async function useAccount(session) {
  resetSession();
  state.account = session.account;
  state.localLogin = session.local_login;
  if (!state.account || (state.page === "users" && !state.account.administrator)) state.page = "market";
  state.restoringAccount = Boolean(state.account);
  render();
  try {
    if (state.account) {
      await refresh();
      await openLinkedRelease();
      if (state.page === "users") await refreshMembers();
    }
  } finally {
    state.restoringAccount = false;
    render();
  }
}

async function restoreAccount() {
  try {
    let session = await api("/v1/session");
    if (!session.account && session.local_login && automaticLocalSignIn()) {
      session = await api("/v1/session/local", {});
    }
    await useAccount(session);
  } catch {
    state.restoringAccount = false;
    render();
    toast("无法打开工作空间，请检查测试服务后重试");
  }
}

async function changeSession(path, body) {
  if (state.authPending) return;
  state.authPending = true;
  try {
    const session = await api(path, body);
    if (session.local_login) rememberLocalSignOut(!session.account);
    document.querySelector("#account-dialog").close();
    await useAccount(session);
  } finally {
    state.authPending = false;
  }
}

async function submitLogin(form) {
  const button = form.querySelector('[type="submit"]');
  const message = form.querySelector("#login-error");
  const key = form.elements.access_key;
  button.disabled = true;
  message.textContent = "";
  try {
    await changeSession("/v1/session/login", { name: form.elements.name.value, access_key: key.value.trim() });
  } catch (error) {
    if (message.isConnected) message.textContent = error.status === 401 ? "账号或访问密钥无效，或该账号已停用。" : error.message;
    else toast(error.message);
  } finally {
    key.value = "";
    button.disabled = false;
  }
}

function renderUsers() {
  const members = state.members;
  const rows = members?.map(member => `<tr><td><strong>${e(member.name)}</strong></td><td>${member.administrator ? "管理员" : "成员"}</td><td><span class="badge ${member.enabled ? "green" : ""}">${member.enabled ? "启用" : "已停用"}</span></td><td><div class="inline-actions">${member.administrator ? '<span class="muted">由服务配置管理</span>' : `<button class="button small" data-action="${member.enabled ? "disable-member" : "enable-member"}" data-name="${e(member.name)}">${member.enabled ? "停用" : "恢复"}</button><button class="button small" data-action="rotate-member" data-name="${e(member.name)}">重置密钥</button>`}</div></td></tr>`).join("");
  main.innerHTML = heading("用户管理", "添加团队成员、调整账户状态并重置访问密钥。", '<button class="button" data-action="refresh-members">刷新成员</button>') +
    `<section class="panel"><h2>添加成员</h2><form id="member-form" method="post" class="member-form"><label>账号名<input name="name" placeholder="例如 测试同事" maxlength="128" required></label><button type="submit" class="button primary">创建账户</button><div id="member-error" class="form-error" role="alert"></div></form></section>
      <section class="panel"><h2>团队成员${members ? ` <span class="badge">${members.length}</span>` : ""}</h2>${members ? `<div class="table-wrap"><table><thead><tr><th>账号</th><th>角色</th><th>状态</th><th>操作</th></tr></thead><tbody>${rows}</tbody></table></div>` : '<p class="muted" role="status">正在加载成员…</p>'}</section>`;
}

async function refreshMembers() {
  const result = await api("/v1/accounts");
  state.members = result.accounts;
  if (state.page === "users") renderUsers();
}

async function changeMember(action, name) {
  if (action === "disable" && !window.confirm(`停用「${name}」并结束该账户的登录？历史环境和报告会保留。`)) return;
  if (action === "rotate" && !window.confirm(`为「${name}」生成新密钥？现有密钥和登录会话将失效。`)) return;
  const result = await api("/v1/accounts", { action, name });
  if (result.access_key) {
    document.querySelector("#issued-key-message").textContent = `将密钥交给「${result.account.name}」。关闭后可通过重置生成新密钥。`;
    document.querySelector("#issued-key").value = result.access_key;
    const dialog = document.querySelector("#issued-key-dialog");
    if (!dialog.open) dialog.showModal();
  }
  await refreshMembers();
}

async function submitMember(form) {
  const button = form.querySelector('[type="submit"]');
  const message = form.querySelector("#member-error");
  button.disabled = true;
  message.textContent = "";
  try {
    await changeMember("create", form.elements.name.value.trim());
  } catch (error) {
    if (message.isConnected) message.textContent = error.status === 409 ? "该账号名已有工作空间。" : error.message;
    else toast(error.message);
  } finally { button.disabled = false; }
}

async function handleAction(action, button) {
  if (action === "try-example") return tryExample();
  if (action === "open-community") return openCommunityImport();
  if (action === "retry-release") {
    const loading = openLinkedRelease();
    render();
    if (await loading) render();
    return;
  }
  if (action === "save-release" && state.selected?.communityVersion) {
    const selected = state.selected;
    await saveRelease(selected);
    if (state.selected !== selected) return;
    try {
      const catalog = await api("/v1/environment-suites");
      state.environments = catalog.environments;
      state.singlePoints = catalog.single_points || [];
      if (state.page === "market") renderCards();
      toast("已保存私有副本，可在「我的环境」查看");
    } catch {
      if (state.selected === selected) toast("已保存私有副本，请刷新环境列表");
    }
    if (state.selected === selected && button.isConnected) {
      button.replaceWith(Object.assign(document.createElement("button"), {
        className: "button small", textContent: "已保存到我的环境", disabled: true,
      }));
    }
    return;
  }
  if (action === "try-release") return previewCommunity({ template: state.selected.definition });
  if (action === "share-draft") return previewCommunity({ template: readEditor(), share: true });
  if (action === "share-release") return previewCommunity({ ref: button.dataset.ref, share: true });
  if (action === "layout") {
    state.layout = button.dataset.layout;
    try { localStorage.setItem("trialoom.market-layout", state.layout); } catch {}
    document.querySelector("#environment-cards").classList.toggle("as-list", state.layout === "list");
    for (const view of document.querySelectorAll("[data-layout]")) {
      view.setAttribute("aria-pressed", String(view.dataset.layout === state.layout));
    }
    return;
  }
  if (action === "clear-filters") {
    state.filter = "all";
    state.search = "";
    renderMarket();
    document.querySelector("#market-search")?.focus();
    return;
  }
  if (action === "cutaway") {
    const open = button.closest("figure").classList.toggle("cutaway");
    button.setAttribute("aria-pressed", String(open));
    button.title = open ? "查看纸鹤" : "切换插画";
    return;
  }
  if (action === "check-model") return checkModelConnection();
  if (action === "check-agent") return checkAgentConnection();
  if (action === "download-connection" && state.connection) {
    return download(connectionFileName(state.connection), state.connection.config);
  }
  const ref = button.dataset.ref;
  const sid = button.dataset.id;
  if (action === "users") document.querySelector("#account-dialog").close();
  if (titles[action] && !sid && !ref) return navigate(action);
  if (action === "account" || action === "switch-account") return openAccount(action === "switch-account");
  if (action === "local-login") return changeSession("/v1/session/local", {});
  if (action === "sign-out") return changeSession("/v1/session/logout", {});
  if (action === "refresh-members") return refreshMembers();
  if (["disable-member", "enable-member", "rotate-member"].includes(action)) {
    return changeMember(action.replace("-member", ""), button.dataset.name);
  }
  if (action === "copy-issued-key") {
    const input = document.querySelector("#issued-key");
    input.select();
    try {
      await navigator.clipboard.writeText(input.value);
      toast("已复制新密钥");
    } catch { toast("已选中新密钥，可以手动复制"); }
    return;
  }
  if (action === "new") {
    state.choosing = true;
    return navigate("editor");
  }
  if (action === "resume-draft") { state.choosing = false; return renderEditor(); }
  if (action === "blank" || action === "sample") return newDraft(action === "blank");
  if (action === "use-template") return edit(document.querySelector("#starting-template").value);
  if (action === "try-template") return selectEnvironment(document.querySelector("#starting-template").value);
  if (action === "preview-goals") return openScorePreview();
  if (action === "add-condition") return addCondition();
  if (action === "add-tool-order") return addToolOrder();
  if (action === "remove-tool-order") return removeToolOrder(Number(button.dataset.index));
  if (action === "add-business-field") return addBusinessField();
  if (action === "refresh") { await refresh(); render(); return; }
  if (action === "detail") return detail(ref);
  if (action === "load" || action === "edit") {
    document.querySelector("#details-dialog").close();
    return action === "load" ? selectEnvironment(ref) : edit(ref);
  }
  if (action === "publish" || action === "withdraw") {
    await api(`/v1/environments/${refPath(ref)}/${action}`, {});
    document.querySelector("#details-dialog").close();
    await refresh();
    navigate("market");
    toast(action === "publish" ? "模板已发布到公共环境库" : "此版本已撤下");
  }
  if (action === "cancel") {
    await api(`/v1/spaces/${sid}/cancel`, {});
    await refresh();
    renderSpaces();
    toast("运行已取消，证据已保存");
  }
  if (action === "stop-batch" && state.batch) {
    state.batch.stop = true;
    if (state.batch.active) await api(`/v1/spaces/${state.batch.active}/cancel`, {}).catch(() => {});
    toast("正在结束当前运行，后续测试已停止");
  }
  if (action === "report") return showReport(sid);
  if (action === "suite-report") return showSuiteReport(sid);
  if (action === "suite-cancel") {
    await api(`/v1/suites/${sid}/cancel`, {});
    await refresh();
    renderSpaces();
    toast("整套环境测试已取消，已执行的证据已保留");
  }
  if (action === "reload-report" && state.report) return state.report.suite ? showSuiteReport(state.report.suite.suite_id) : showReport(state.report.sid, state.reportSpaceIds);
  if (action === "aggregate-suites") return assessSuites();
  if (action === "aggregate") {
    const ids = [...state.checked];
    if (ids.length) return showReport(ids.at(-1), ids);
  }
  if (action === "more-spaces" && state.nextCursor) {
    await refreshHistory(state.historyPages + 1);
    renderSpaces();
  }
  if (action === "more-suites" && state.suiteCursor) {
    await refreshHistory(state.historyPages, state.suitePages + 1);
    renderSpaces();
  }
  if (action === "download-report" && state.report) download("trialoom-report.json", { ...state.report, summary: state.summary });
  if (action === "import") document.querySelector("#import-file").click();
  if (action === "validate") return validateDraft(false);
  if (action === "export-draft") download("environment.json", readEditor(), { template: true });
  if (["select-flow", "add-flow", "duplicate-flow", "remove-flow", "move-flow-up", "move-flow-down", "apply-flow-json"].includes(action)) return updateFlow(action, button);
  if (action === "remove-row") button.closest(".goal-row, .editor-tools").remove();
  if (action === "add-tool") document.querySelector("#tools-list").insertAdjacentHTML("beforeend", toolRow("", { operation: "read", field: "", description: "" }));
  if (action === "add-order-goal") {
    const names = [...new Set([...document.querySelectorAll('#tools-list [data-field="name"]')]
      .map(input => input.value.trim()).filter(Boolean))];
    const [before, after] = names;
    if (!after) throw new Error("至少需要两个不同的工具");
    const goal = { id: crypto.randomUUID(), name: "按顺序调用工具", weight: 1, critical: true };
    document.querySelector("#goals-list").insertAdjacentHTML("beforeend", goalRow({ kind: "tool_order", before, after }, goal, 0));
  }
  if (action === "add-goal") {
    const id = "goal-" + crypto.randomUUID().slice(0, 8);
    const values = JSON.parse(document.querySelector("#editor-values").value);
    const key = Object.keys(values)[0];
    if (!key) throw new Error("请先添加业务数据字段");
    document.querySelector("#goals-list").insertAdjacentHTML("beforeend", goalRow({ kind: "equals", path: "/values/" + key, value: values[key] }, { id, name: "新目标", weight: 1 }, 0));
  }
}

document.addEventListener("click", async event => {
  const close = event.target.closest(".close-dialog");
  if (close) close.closest("dialog").close();
  const nav = event.target.closest("[data-nav]");
  if (nav) navigate(nav.dataset.nav);
  const button = event.target.closest("[data-action]");
  if (button && ["layout", "cutaway"].includes(button.dataset.action)) {
    await handleAction(button.dataset.action, button);
    return;
  }
  if (button) {
    button.disabled = true;
    Promise.resolve(handleAction(button.dataset.action, button)).catch(error => toast(error.message)).finally(() => { button.disabled = false; });
  }
  const filter = event.target.closest("[data-filter]");
  if (filter) {
    state.filter = filter.dataset.filter;
    for (const tab of document.querySelectorAll("[data-filter]")) tab.setAttribute("aria-pressed", String(tab === filter));
    renderCards();
  }
  const mode = event.target.closest("[data-mode]");
  if (mode) {
    snapshotWorkbench();
    state.model.mode = mode.dataset.mode;
    renderWorkbench();
    document.querySelector(`[data-mode="${state.model.mode}"]`)?.focus({ preventScroll: true });
  }
  const editorMode = event.target.closest("[data-editor-mode]");
  if (editorMode) {
    try {
      const draft = readEditor();
      if (state.editorMode === "json" && editorMode.dataset.editorMode !== "json") await api("/v1/environments/validate", draft);
      if (editorMode.dataset.editorMode === "guided" && document.querySelector("#flow-definition-json")) {
        await api("/v1/environments/validate", draft.test_points[state.activePoint].definition);
      }
      state.draft = draft;
      state.editorMode = editorMode.dataset.editorMode;
      renderEditor();
    }
    catch (error) { document.querySelector("#editor-error").textContent = error.message; }
  }
});
document.addEventListener("submit", event => {
  if (event.target.id === "community-form") { event.preventDefault(); importCommunity(event.target).catch(error => toast(error.message)); }
  if (event.target.id === "run-form") submitRun(event);
  if (event.target.id === "editor-form") { event.preventDefault(); validateDraft(true); }
  if (event.target.id === "login-form") { event.preventDefault(); submitLogin(event.target); }
  if (event.target.id === "member-form") { event.preventDefault(); submitMember(event.target); }
});
document.addEventListener("input", event => {
  if (event.target.closest("#editor-form")) {
    const results = document.querySelector("#rehearsal-results");
    if (results) { results.rehearsalRequest = null; results.replaceChildren(); }
  }
  if (event.target.closest("#run-form")) {
    snapshotWorkbench();
    renderCapabilityCheck();
    if (["repeat", "agent_repeat"].includes(event.target.name)) renderSamplePlan();
    if (state.modelCheck && state.modelCheck.signature !== modelSignature()) {
      state.modelCheck = null;
      const target = document.querySelector("#model-check-result");
      if (target) target.textContent = "配置已变化，请重新检测。";
    }
  }
  if (event.target.id === "market-search") { state.search = event.target.value; renderCards(); }
  if (state.page === "editor" && state.editorMode === "guided" &&
      (event.target.matches("[data-expected]") || event.target.matches("[data-sample-path]"))) {
    const scenario = readGuided().test_points[state.activePoint].definition.scenario;
    for (const hint of document.querySelectorAll("[data-unchanged]")) {
      const check = scenario.assertions[Number(hint.dataset.unchanged)];
      const key = check.path.replace(/^\/values\//, "");
      hint.classList.toggle("hidden", scenario.initial_state.values?.[key] !== check.value);
    }
  }
});
document.addEventListener("change", async event => {
  if (event.target.closest("#run-form")) {
    snapshotWorkbench();
    renderCapabilityCheck();
    if (event.target.name === "agent_driver") renderAgentConnection();
  }
  if (event.target.dataset.suiteCheck) {
    const id = event.target.dataset.suiteCheck;
    if (event.target.checked) state.checkedSuites.add(id);
    else state.checkedSuites.delete(id);
    renderSpaces();
  }
  if (event.target.dataset.spaceCheck) {
    if (event.target.checked) state.checked.add(event.target.dataset.spaceCheck);
    else state.checked.delete(event.target.dataset.spaceCheck);
    renderSpaces();
  }
  if (event.target.id === "import-file" && event.target.files[0]) {
    try {
      if (event.target.files[0].size > maxTemplateBytes) throw new Error("模板文件不能超过 64 KiB");
      state.draft = asPackage(JSON.parse(await event.target.files[0].text()));
      state.activePoint = 0;
      state.editorMode = "json";
      state.choosing = false;
      renderEditor();
    } catch (error) { toast(error.message); }
  }
});
document.querySelector("#account-button").addEventListener("click", () => openAccount());
document.querySelector("#details-dialog").addEventListener("close", event => {
  if (!event.target.open) document.querySelector("#details-content").replaceChildren();
});
document.querySelector("#account-dialog").addEventListener("close", event => {
  if (!event.target.open) document.querySelector("#account-content").replaceChildren();
});
document.querySelector("#issued-key-dialog").addEventListener("close", event => {
  if (!event.target.open) document.querySelector("#issued-key").value = "";
});
document.querySelector("#menu").addEventListener("click", () => {
  document.querySelector(".sidebar").classList.add("open");
  document.querySelector("#menu").setAttribute("aria-expanded", "true");
  document.querySelector(".sidebar .active")?.focus();
});
document.querySelector("#nav-dismiss").addEventListener("click", () => {
  closeNavigation();
  document.querySelector("#menu").focus();
});
document.addEventListener("keydown", event => {
  const sidebar = document.querySelector(".sidebar.open");
  if (!sidebar) return;
  if (event.key === "Tab") {
    const items = [...sidebar.querySelectorAll("a,button")].filter(node => node.getClientRects().length);
    const from = event.shiftKey ? items[0] : items.at(-1);
    if (document.activeElement === from) {
      event.preventDefault();
      (event.shiftKey ? items.at(-1) : items[0]).focus();
    }
  }
  if (event.key === "Escape") {
    closeNavigation();
    document.querySelector("#menu").focus();
  }
});
window.matchMedia("(max-width: 720px)").addEventListener("change", closeNavigation);
try { if (localStorage.getItem("trialoom.market-layout") === "list") state.layout = "list"; } catch {}
document.querySelector("#service-location").textContent = location.host;
window.addEventListener("hashchange", () => {
  const page = location.hash.slice(1);
  if (titles[page] && page !== state.page) navigate(page);
});
setInterval(async () => {
  if (document.hidden || !state.account || state.batch || state.submitting || state.restoringAccount || state.authPending || state.historyRequest) return;
  try {
    await refreshHistory();
    document.querySelector("#active-count").textContent = activeTestCount() || "";
    if (state.page === "spaces") renderSpaces();
    if (state.page === "report" && state.report?.suite?.status === "RUNNING") {
      const previous = state.report;
      const updated = await api(`/v1/suites/${previous.suite.suite_id}/result`);
      if (state.page === "report" && state.report === previous) {
        state.report.suite = updated;
        state.summary = updated.summary;
        renderSuiteReport(updated);
      }
    }
  } catch { /* An explicit refresh or connection attempt displays service errors. */ }
}, 3500);
state.page = titles[location.hash.slice(1)] ? location.hash.slice(1) : "market";
render();
restoreAccount();
