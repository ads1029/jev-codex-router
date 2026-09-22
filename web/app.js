let ROUTES = [];

const state = {
  cases: [],
  results: new Map(),
  running: false,
  total: 0,
  complete: 0,
  filter: "all",
  policy: null,
  policyRevision: null,
};

const $ = (selector) => document.querySelector(selector);
const els = {
  statusLight: $("#statusLight"), serviceLabel: $("#serviceLabel"), policyVersion: $("#policyVersion"),
  runButton: $("#runButton"), repeats: $("#repeatCount"), progressText: $("#progressText"),
  progressCount: $("#progressCount"), progressBar: $("#progressBar"), accuracy: $("#accuracyMetric"),
  passes: $("#passesMetric"), latency: $("#latencyMetric"), unstable: $("#unstableMetric"),
  routeGrid: $("#routeGrid"), rows: $("#caseRows"), empty: $("#emptyState"),
  policyJson: $("#policyJson"), policySource: $("#policySource"),
  policyStatus: $("#policyStatus"), savePolicy: $("#savePolicy"),
};

function policyRoutes(config) {
  const main = Object.keys(config.main.efforts).map((effort) => [config.main.model, effort]);
  const children = Object.values(config.subagents.routes).map((route) => [route.model, route.effort]);
  const unique = new Map([...main, ...children].map(([model, effort]) => [`${model}@${effort}`, [model, effort]]));
  return [...unique.values()].map(([model, effort]) => [model, effort,
    `${model.replace("gpt-5.6-", "").replace("gpt-6-", "").toUpperCase()} / ${effort.toUpperCase()}`]);
}

function routeKey(route) {
  return route ? `${route.model}@${route.effort}` : "—";
}

function shortRoute(route) {
  if (!route) return "—";
  const model = route.model.replace("gpt-5.6-", "").replace("gpt-6-", "").toUpperCase();
  return `${model} / ${route.effort.toUpperCase()}`;
}

function median(values) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : Math.round((sorted[middle - 1] + sorted[middle]) / 2);
}

function caseResults(id) {
  return state.results.get(id) || [];
}

function isUnstable(results) {
  return new Set(results.filter((item) => item.observed).map((item) => routeKey(item.observed))).size > 1;
}

function renderMetrics() {
  const all = [...state.results.values()].flat();
  const passed = all.filter((result) => result.pass).length;
  const accuracy = all.length ? (passed / all.length) * 100 : null;
  const times = all.map((result) => result.ms).filter(Number.isFinite);
  const unstable = [...state.results.values()].filter(isUnstable).length;
  els.accuracy.textContent = accuracy === null ? "—" : `${accuracy.toFixed(1)}%`;
  els.passes.textContent = all.length ? `${passed}/${all.length}` : "—";
  els.latency.textContent = times.length ? `${median(times)} ms` : "—";
  els.unstable.textContent = all.length ? String(unstable) : "—";
}

function renderRouteMap() {
  const all = [...state.results.values()].flat();
  const maxCount = Math.max(1, ...ROUTES.map(([model, effort]) =>
    all.filter((result) => result.observed?.model === model && result.observed?.effort === effort).length));
  els.routeGrid.innerHTML = ROUTES.map(([model, effort, label]) => {
    const observed = all.filter((result) => result.observed?.model === model && result.observed?.effort === effort);
    const hits = observed.filter((result) => result.pass).length;
    const misses = observed.length - hits;
    const hitWidth = (hits / maxCount) * 100;
    const missWidth = (misses / maxCount) * 100;
    return `<article class="route-cell">
      <span class="route-name">${label}</span>
      <strong class="route-count">${observed.length}</strong>
      <div class="route-bar" aria-label="${hits} 命中，${misses} 偏差">
        <span class="hit" style="width:${hitWidth}%"></span><span class="miss" style="width:${missWidth}%"></span>
      </div>
      <span class="route-detail">${hits} HIT · ${misses} DEVIATION</span>
    </article>`;
  }).join("");
}

function latestResult(id) {
  const results = caseResults(id);
  return results[results.length - 1];
}

function shouldShow(testCase) {
  const latest = latestResult(testCase.id);
  if (state.filter === "all") return true;
  if (state.filter === "failed") return Boolean(latest && !latest.pass);
  return testCase.role === state.filter;
}

function renderRows() {
  const visible = state.cases.filter(shouldShow);
  els.rows.innerHTML = visible.map((testCase) => {
    const results = caseResults(testCase.id);
    const latest = results[results.length - 1];
    const passes = results.filter((result) => result.pass).length;
    const status = !testCase.expect_enabled ? "disabled" : !latest ? "pending" : latest.pass ? "pass" : "fail";
    const confidence = Number.isFinite(latest?.confidence) ? latest.confidence : null;
    const stability = !results.length ? "—" : `${passes}/${results.length}${isUnstable(results) ? " · SHIFT" : ""}`;
    const observed = !testCase.expect_enabled ? "POLICY DISABLED" : latest?.error ? latest.error : shortRoute(latest?.observed);
    return `<tr data-role="${testCase.role}">
      <td><span class="status-mark ${status}" title="${status}">${status === "pass" ? "✓" : status === "fail" ? "×" : status === "disabled" ? "–" : "·"}</span></td>
      <td><span class="case-title">${escapeHtml(testCase.text)}</span><span class="case-meta">${escapeHtml(testCase.id)} · ${escapeHtml(testCase.role.toUpperCase())} · ${escapeHtml(testCase.principle)}</span></td>
      <td><span class="route-code">${shortRoute(testCase.expect)}</span></td>
      <td><span class="route-code ${latest && !latest.pass ? "mismatch" : ""}">${escapeHtml(observed)}</span></td>
      <td>${confidence === null ? "—" : `<div class="confidence"><span>${confidence.toFixed(2)}</span><span class="confidence-line"><i style="width:${confidence * 100}%"></i></span></div>`}</td>
      <td><span class="route-code">${stability}</span></td>
      <td><span class="route-code">${Number.isFinite(latest?.ms) ? `${latest.ms} ms` : "—"}</span></td>
    </tr>`;
  }).join("");
  els.empty.hidden = visible.length > 0;
  if (!visible.length) els.empty.textContent = state.filter === "failed" ? "当前没有偏差样例。" : "没有符合筛选条件的样例。";
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>'"]/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;",
  })[char]);
}

function render() {
  renderMetrics();
  renderRouteMap();
  renderRows();
  const percent = state.total ? (state.complete / state.total) * 100 : 0;
  els.progressBar.style.width = `${percent}%`;
  els.progressCount.textContent = `${state.complete} / ${state.total}`;
}

function setRunning(running) {
  state.running = running;
  els.runButton.disabled = running;
  els.repeats.disabled = running;
  els.runButton.querySelector("span").textContent = running ? "RUNNING" : "RUN SUITE";
}

async function loadCases() {
  try {
    const response = await fetch("/test-suite/api/cases", { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    state.cases = data.cases;
    els.policyVersion.textContent = `policy ${data.policy_version}`;
    els.serviceLabel.textContent = `${data.cases.length} 条语料就绪`;
    els.statusLight.classList.add("online");
    els.empty.hidden = true;
    render();
  } catch (error) {
    els.serviceLabel.textContent = "服务不可用";
    els.statusLight.classList.add("error");
    els.empty.textContent = `无法读取测试集：${error.message}`;
  }
}

async function loadPolicy() {
  const response = await fetch("/test-suite/api/policy", { cache: "no-store" });
  if (!response.ok) throw new Error(await readError(response));
  const data = await response.json();
  state.policy = data.config;
  state.policyRevision = data.revision;
  ROUTES = policyRoutes(data.config);
  els.policyJson.value = JSON.stringify(data.config, null, 2);
  els.policySource.textContent = `${data.source} · ${data.revision.slice(0, 15)}…`;
  els.policyStatus.textContent = `已载入 ${ROUTES.length} 条候选路线。保存会自动备份并热加载。`;
  els.policyStatus.classList.remove("error");
  renderRouteMap();
}

async function savePolicy() {
  els.savePolicy.disabled = true;
  els.policyStatus.classList.remove("error");
  els.policyStatus.textContent = "正在校验并保存…";
  try {
    const config = JSON.parse(els.policyJson.value);
    const response = await fetch("/test-suite/api/policy", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ expected_revision: state.policyRevision, config }),
    });
    if (!response.ok) throw new Error(await readError(response));
    const data = await response.json();
    state.policy = data.config;
    state.policyRevision = data.revision;
    ROUTES = policyRoutes(data.config);
    els.policyJson.value = JSON.stringify(data.config, null, 2);
    els.policySource.textContent = `${data.source} · ${data.revision.slice(0, 15)}…`;
    els.policyStatus.textContent = "保存成功。新 Main root turn 与新 Sub-Agent 将使用新策略；已锁定任务不变。";
    renderRouteMap();
    await loadCases();
  } catch (error) {
    els.policyStatus.textContent = `保存失败：${error.message}`;
    els.policyStatus.classList.add("error");
  } finally {
    els.savePolicy.disabled = false;
  }
}

async function readError(response) {
  try {
    const data = await response.json();
    return data.error?.message || `HTTP ${response.status}`;
  } catch {
    return `HTTP ${response.status}`;
  }
}

function acceptEvent(event) {
  if (event.type === "start") {
    state.total = event.total;
    els.progressText.textContent = `正在运行 ${event.cases} 条语料 × ${event.repeats} 轮`;
  } else if (event.type === "result") {
    const results = caseResults(event.id);
    results.push(event);
    state.results.set(event.id, results);
    state.complete = event.index;
    els.progressText.textContent = event.error ? `${event.id} 运行错误` : `${event.id} · ${event.pass ? "命中" : "偏差"}`;
  } else if (event.type === "complete") {
    els.progressText.textContent = `完成 · ${(event.accuracy * 100).toFixed(1)}% 完整路由命中`;
    els.progressBar.classList.toggle("failed", event.passed !== event.total);
  }
  render();
}

async function runSuite() {
  const enabledIds = state.cases.filter((item) => item.expect_enabled).map((item) => item.id);
  if (state.running || !enabledIds.length) return;
  state.results.clear();
  state.total = 0;
  state.complete = 0;
  els.progressBar.classList.remove("failed");
  els.progressText.textContent = "正在建立 Jev 测试流…";
  setRunning(true);
  render();
  try {
    const response = await fetch("/test-suite/api/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ repeats: Number(els.repeats.value), ids: enabledIds }),
    });
    if (!response.ok) throw new Error(await readError(response));
    if (!response.body) throw new Error("浏览器不支持流式响应");
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
      const lines = buffer.split("\n");
      buffer = lines.pop() || "";
      for (const line of lines) if (line.trim()) acceptEvent(JSON.parse(line));
      if (done) break;
    }
    if (buffer.trim()) acceptEvent(JSON.parse(buffer));
  } catch (error) {
    els.progressText.textContent = `运行失败：${error.message}`;
    els.progressBar.classList.add("failed");
  } finally {
    setRunning(false);
  }
}

els.runButton.addEventListener("click", runSuite);
els.savePolicy.addEventListener("click", savePolicy);
document.querySelectorAll(".filter").forEach((button) => {
  button.addEventListener("click", () => {
    document.querySelectorAll(".filter").forEach((item) => item.classList.remove("active"));
    button.classList.add("active");
    state.filter = button.dataset.filter;
    renderRows();
  });
});

Promise.all([loadPolicy(), loadCases()]).catch((error) => {
  els.serviceLabel.textContent = "服务不可用";
  els.statusLight.classList.add("error");
  els.policyStatus.textContent = `初始化失败：${error.message}`;
  els.policyStatus.classList.add("error");
});
