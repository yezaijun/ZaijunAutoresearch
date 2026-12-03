"use strict";

const $ = id => document.getElementById(id);
const project = new URLSearchParams(window.location.search).get("project");
const labels = {
  running: "运行中", queued: "排队中", awaiting: "待评价", evaluated: "已评价",
  finished: "运行已结束", failed: "失败或取消", planned: "计划中", unknown: "待核验"
};
const activeStates = new Set(["RUNNING", "COMPLETING", "CONFIGURING", "SUSPENDED", "RESIZING", "SIGNALING", "STAGE_OUT"]);
const failureStates = new Set(["FAILED", "CANCELLED", "TIMEOUT", "OUT_OF_MEMORY", "NODE_FAIL", "BOOT_FAIL", "DEADLINE", "PREEMPTED", "REVOKED"]);
const timeFormat = new Intl.DateTimeFormat("zh-CN", {dateStyle: "short", timeStyle: "short", timeZone: "Asia/Shanghai"});
const shortDay = new Intl.DateTimeFormat("zh-CN", {month: "numeric", day: "numeric", timeZone: "Asia/Shanghai"});
const decisionDay = new Intl.DateTimeFormat("zh-CN", {year: "numeric", month: "2-digit", day: "2-digit", timeZone: "Asia/Shanghai"});
const decisionClock = new Intl.DateTimeFormat("zh-CN", {hour: "2-digit", minute: "2-digit", timeZone: "Asia/Shanghai"});
const compactNumber = new Intl.NumberFormat("zh-CN", {notation: "compact", maximumFractionDigits: 2});
let snapshot = null;
let initialized = false;
let detailRequest = 0;
let waiting = false;
let visibleJobs = [];
let experimentPage = 0;
let jobPage = 0;
let literaturePage = 0;
let routeSelection = "";
let explorationObserver;
let treeView = "";
let treeAgentTimer;
let treeAgentState;
let usageRetry;
const unassignedRoute = "unassigned";
let decisionLimit = 8;
const openDecisionCards = new Set();
const pageSize = 25;
let activeColumnDrag = false;
const minColumnWidth = 76;
const defaultColumnWeights = {
  experiments: [27, 27, 15, 17, 14], literature: [32, 17, 38, 13], jobs: [26, 18, 16, 20, 20]
};

function element(tag, cls = "", text = "") {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== "" && text !== null && text !== undefined) node.textContent = text;
  return node;
}

function projectEndpoint(path, parameters = {}) {
  const query = new URLSearchParams(parameters);
  if (project !== null) query.set("project", project);
  const search = query.toString();
  return search ? `${path}?${search}` : path;
}

async function loadProjects() {
  try {
    const response = await fetch("/api/projects");
    if (!response.ok) return;
    const projects = await response.json();
    if (projects.length < 2) return;
    const picker = $("project-picker");
    picker.replaceChildren(...projects.map(item => new Option(item.name, item.id)));
    picker.value = project ?? projects[0].id;
    if (picker.selectedIndex < 0) picker.add(new Option("请选择项目", "", true, true), 0);
    picker.addEventListener("change", () => {
      const url = new URL(window.location.href);
      url.searchParams.set("project", picker.value);
      window.location.assign(url);
    });
    $("project-name").hidden = true;
    picker.hidden = false;
  } catch {
    // The current project can still load if the project list is unavailable.
  }
}

function parseTime(time) {
  return time ? Date.parse(time) : NaN;
}

function timestamp(value) {
  const time = parseTime(value);
  return Number.isFinite(time) ? timeFormat.format(time) : "—";
}

function button(label, action, type = "record-button") {
  const control = element("button", type, label);
  control.type = "button";
  control.addEventListener("click", action);
  return control;
}

function badge(status, text = labels[status]) {
  return element("span", `badge ${status}`, text);
}

function sourceButton(path, label) {
  return button(label || path, () => showDetail(path, label || path));
}

function evidenceTitle(path) {
  return path.endsWith("/notes.md") ? path.split("/").at(-2) : path.split("/").at(-1);
}

function empty(text) {
  return element("p", "empty", text);
}

function resizableColumns(table, headers, key) {
  const storageKey = key ? `workbench.column-widths.${key}` : null;
  const group = element("colgroup");
  const columns = headers.map(() => element("col"));
  const defaults = defaultColumnWeights[key] || columns.map(() => 1);
  group.append(...columns);
  table.prepend(group);
  table.classList.add("resizable-table");
  const defaultTotal = defaults.reduce((sum, weight) => sum + weight, 0);
  table.style.minWidth = `${Math.ceil(defaultTotal / Math.min(...defaults) * minColumnWidth)}px`;

  let widths;
  function apply(values) {
    widths = values;
    const weights = values || defaults;
    const total = weights.reduce((sum, width) => sum + width, 0);
    columns.forEach((column, index) => {
      column.style.width = `${weights[index] / total * 100}%`;
    });
  }
  function save() {
    if (!storageKey) return;
    try {
      if (widths) localStorage.setItem(storageKey, JSON.stringify(widths));
      else localStorage.removeItem(storageKey);
    } catch {
      // Column adjustment still works when browser storage is unavailable.
    }
  }
  function current() {
    return headers.map(header => header.getBoundingClientRect().width);
  }
  function limits(start, index) {
    const left = Math.max(0, start[index] - minColumnWidth);
    const right = Math.max(0, start[index + 1] - minColumnWidth);
    return [-left, right];
  }

  headers.slice(0, -1).forEach((header, index) => {
    const handle = element("span", "column-resize");
    handle.tabIndex = 0;
    handle.title = "拖动调整相邻两列，也可用左右方向键。双击恢复默认列宽。";
    handle.setAttribute("role", "separator");
    handle.setAttribute("aria-label", `调整“${header.textContent}”与“${headers[index + 1].textContent}”之间的列宽`);
    handle.setAttribute("aria-orientation", "vertical");
    header.append(handle);

    function updateAccessibleWidth() {
      const measured = current();
      const [lower, upper] = limits(measured, index);
      handle.setAttribute("aria-valuemin", String(Math.round(measured[index] + lower)));
      handle.setAttribute("aria-valuemax", String(Math.round(measured[index] + upper)));
      handle.setAttribute("aria-valuenow", String(Math.round(measured[index])));
    }
    function resize(start, delta) {
      const [lower, upper] = limits(start, index);
      const adjustment = Math.min(upper, Math.max(lower, delta));
      const values = [...start];
      values[index] += adjustment;
      values[index + 1] -= adjustment;
      apply(values);
      updateAccessibleWidth();
    }

    let drag = null;
    handle.addEventListener("pointerdown", event => {
      if (event.button !== 0 || activeColumnDrag) return;
      handle.focus({preventScroll: true});
      drag = {x: event.clientX, pointer: event.pointerId, start: current()};
      activeColumnDrag = true;
      handle.setPointerCapture(event.pointerId);
    });
    handle.addEventListener("pointermove", event => {
      if (drag?.pointer !== event.pointerId || event.clientX === drag.x && !drag.moved) return;
      drag.moved = true;
      resize(drag.start, event.clientX - drag.x);
    });
    handle.addEventListener("lostpointercapture", () => {
      if (drag?.moved) save();
      drag = null;
      activeColumnDrag = false;
    });
    handle.addEventListener("keydown", event => {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      event.preventDefault();
      resize(current(), event.key === "ArrowLeft" ? -16 : 16);
      save();
    });
    handle.addEventListener("focus", updateAccessibleWidth);
    handle.addEventListener("dblclick", () => { apply(null); updateAccessibleWidth(); save(); });
  });
  let saved;
  if (storageKey) {
    try {
      saved = JSON.parse(localStorage.getItem(storageKey));
    } catch {
      // Use the default widths for invalid or unavailable saved settings.
    }
  }
  apply(Array.isArray(saved) && saved.length === columns.length &&
      saved.every(width => Number.isFinite(width) && width > 0) && Number.isFinite(saved.reduce((a, b) => a + b, 0)) ? saved : null);
}

function table(columns, rows, resizeKey) {
  const result = element("table");
  const header = result.createTHead().insertRow();
  columns.forEach(column => {
    const th = element("th", "", column);
    th.scope = "col";
    header.append(th);
  });
  const body = result.createTBody();
  rows.forEach(cells => {
    const row = body.insertRow();
    cells.forEach(content => {
      const cell = row.insertCell();
      if (content instanceof Node) cell.append(content);
      else cell.textContent = content ?? "—";
    });
  });
  if (resizeKey !== undefined) resizableColumns(result, [...header.cells], resizeKey);
  return result;
}

function renderRecordTable(id, columns, rows, resizeKey, emptyMessage) {
  const result = table(columns, rows, resizeKey);
  const body = result.tBodies[0];
  body.id = `${id}-rows`;
  if (!rows.length) {
    const cell = body.insertRow().insertCell();
    cell.colSpan = columns.length;
    cell.append(empty(emptyMessage));
  }
  $(id).replaceChildren(result);
}

function paginated(items, page, container, change, name) {
  const last = Math.max(0, Math.ceil(items.length / pageSize) - 1);
  page = Math.min(page, last);
  const previous = button("上一页", () => change(page - 1), "button");
  const next = button("下一页", () => change(page + 1), "button");
  previous.disabled = page === 0;
  next.disabled = page === last;
  previous.setAttribute("aria-label", `${name}上一页`);
  next.setAttribute("aria-label", `${name}下一页`);
  $(container).replaceChildren(...(last ? [previous, element("span", "", `${page + 1} / ${last + 1}`), next] : []));
  return items.slice(page * pageSize, (page + 1) * pageSize);
}

function appendInline(node, text, links) {
  const token = /!?\[([^\]\n]+)\]\((<[^>\n]+>|[^\s)]+)\)|`([^`]+)`|\*\*([^*]+)\*\*/g;
  let position = 0;
  for (const match of text.matchAll(token)) {
    node.append(text.slice(position, match.index));
    if (match[1]) {
      const target = match[2].replace(/^<|>$/g, "");
      const entry = links.find(link => link.reference === match[2]);
      if (entry?.path) node.append(sourceButton(entry.path, match[1]));
      else if (/^https?:\/\//i.test(target)) {
        const link = element("a", "", match[1]);
        link.href = target;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        node.append(link);
      } else {
        const label = element("span", "", match[1]);
        label.title = target;
        node.append(label);
      }
    } else node.append(element(match[3] ? "code" : "strong", "", match[3] || match[4]));
    position = match.index + match[0].length;
  }
  node.append(text.slice(position));
  return node;
}

function renderDocument(text, path, links) {
  const fragment = document.createDocumentFragment();
  if (!path.endsWith(".md")) {
    fragment.append(element("pre", "", text));
    return fragment;
  }
  const lines = text.split("\n");
  const columns = line => line.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map(cell => cell.trim());
  for (let index = 0; index < lines.length; index++) {
    const line = lines[index].trim();
    if (!line) continue;
    if (/^```/.test(line)) {
      const code = [];
      while (++index < lines.length && !lines[index].trim().startsWith("```")) code.push(lines[index]);
      fragment.append(element("pre", "", code.join("\n")));
    } else if (/^\|/.test(line) && /^\s*\|\s*:?-{3,}/.test(lines[index + 1] || "")) {
      const heading = columns(line);
      const rows = [];
      index++;
      while (/^\s*\|/.test(lines[index + 1] || "")) {
        rows.push(columns(lines[++index]).map(cell => appendInline(element("span"), cell, links)));
      }
      const wrapper = element("div", "scroll-table");
      wrapper.append(table(heading, rows, ""));
      fragment.append(wrapper);
    } else {
      const head = /^#{1,6}\s+(.+)$/.exec(line);
      fragment.append(appendInline(element(head ? "h3" : "p"), head?.[1] || line, links));
    }
  }
  return fragment;
}

async function showDetail(path, title, record, progression = []) {
  const request = ++detailRequest;
  $("detail-title").textContent = title;
  $("detail-path").textContent = path;
  $("detail-content").replaceChildren(empty("正在读取记录…"));
  if (!$("detail").open) $("detail").showModal();
  try {
    const response = await fetch(projectEndpoint("/api/source", {path}));
    if (!response.ok) throw new Error("原始文件暂不可读取");
    const {text, links} = await response.json();
    if (request !== detailRequest) return;
    const content = $("detail-content");
    content.replaceChildren();
    for (const item of progression) {
      content.append(element("h3", "", `递进自 ${item.title}`));
      for (const proof of item.evidence) {
        if (proof.quote) content.append(element("p", "tree-quote", proof.quote));
        const decision = snapshot.decisions.find(candidate => candidate.id === proof.decision);
        if (decision) content.append(button("查看依据决策", () => {
          $("detail").close();
          showDecision(decision);
        }));
        else if (proof.path) content.append(sourceButton(proof.path, proof.label || "查看依据原文"));
      }
    }
    if (record?.status) {
      content.append(badge(record.currentStatus));
      if (record.conclusion || !record.has_analysis) content.append(element("p", "", record.conclusion || "科学判定待记录"));
      if (record.next || record.owner) content.append(element("p", "", `下一步 ${record.next || "待记录"} · ${record.owner || "待分配"}`));
      if (record.analysis_path) content.append(sourceButton(record.analysis_path, "打开分析记录"));
      if (record.results_path) content.append(sourceButton(record.results_path, "打开指标文件"));
      const decision = snapshot.decisions.find(item => item.experiments.includes(path));
      if (decision) content.append(button("查看关联决定", () => {
        $("detail").close();
        showDecision(decision);
      }));
      const related = snapshot.scheduler.jobs.filter(job => job.experiments.includes(path));
      if (related.length) {
        const actions = element("div", "phase-list");
        related.forEach(job => actions.append(sourceButton(job.receipt, `${job.id} · ${job.state}`)));
        content.append(actions);
      }
    }
    if (links.length) {
      const items = element("div", "evidence-list");
      links.filter(link => link.path).slice(0, 20).forEach(link => items.append(sourceButton(link.path, link.label)));
      if (items.childElementCount) content.append(items);
    }
    content.append(renderDocument(text, path, links));
  } catch (error) {
    if (request === detailRequest) $("detail-content").replaceChildren(empty(error.message));
  }
}

function experimentStatus(experiment, jobs) {
  if (jobs.some(job => job.fresh && activeStates.has(job.live_state))) return "running";
  if (jobs.some(job => job.fresh && job.live_state === "PENDING")) return "queued";
  if (["evaluated", "awaiting", "failed", "finished"].includes(experiment.status)) return experiment.status;
  if (jobs.some(job => failureStates.has(job.state))) return "failed";
  if (jobs.length && jobs.every(job => job.state === "COMPLETED")) return "finished";
  if (jobs.length && jobs.some(job => !job.fresh || job.state === "UNKNOWN")) return "unknown";
  if (["running", "queued"].includes(experiment.status)) return "unknown";
  return experiment.status;
}

function tally(jobs, unit, property) {
  const known = jobs.map(job => job[property]?.[unit]).filter(Number.isFinite);
  return {total: known.reduce((sum, value) => sum + value, 0), partial: known.length < jobs.length, empty: !known.length && jobs.length > 0};
}

function quantity(value) {
  return value.empty ? "—" : `${value.total}${value.partial ? "（部分）" : ""}`;
}

function metric(label, value, hint) {
  const card = element("article", "metric");
  card.append(element("p", "metric-label", label), element("p", "metric-value", value), element("p", "metric-detail", hint));
  return card;
}

function renderAgentUsage(usage) {
  const cards = $("agent-usage-metrics");
  if (usage?.status !== "snapshot") {
    const csv = usage?.source === "csv";
    const messages = {
      loading: "正在读取 Codex 会话用量…",
      unavailable: csv ? "无法读取回合统计 CSV" : "本机 Codex 会话记录不可读取",
      empty: csv ? "统计文件中没有这个项目的回合" : "本机 Codex 会话记录中没有这个项目的回合"
    };
    $("agent-usage-range").textContent = messages[usage?.status] || "当前项目未接入回合统计";
    cards.replaceChildren();
    return;
  }
  const source = usage.source === "codex" ? "本机 Codex 会话记录" : "项目审计快照";
  $("agent-usage-range").textContent = `${source} · ${timestamp(usage.start)} 至 ${timestamp(usage.end)}`;
  const tokens = usage.tokens;
  const tokenCard = metric("累计 Token", tokens ? compactNumber.format(tokens.total) : "—",
    tokens ? `输入 ${compactNumber.format(tokens.input)} · 输出 ${compactNumber.format(tokens.output)}` : "缺少请求级用量");
  if (tokens) tokenCard.title = `${tokens.total.toLocaleString("zh-CN")} Token · 覆盖 ${usage.token_turns} / ${usage.turns} 回合`;
  const hours = usage.duration_ms === null ? "—" : `${(usage.duration_ms / 3600000).toFixed(2)} 小时`;
  cards.replaceChildren(tokenCard, metric("主对话", usage.chats, `另有 ${usage.subagents} 个子 Agent 会话`),
    metric("回合", usage.turns, `${usage.token_turns} 回合有 Token 记录`),
    metric("累计回合时长", hours, `${usage.timed_turns} 回合有时长 · 含等待和并行重叠`));
}

function taskPart(label, value) {
  const part = element("dl", "task-item");
  part.append(element("dt", "", label), element("dd", "", value));
  return part;
}

function filterExperiments({scroll = false} = {}) {
  if (!snapshot) return;
  experimentPage = 0;
  render();
  if (scroll) $("experiments").scrollIntoView({behavior: "smooth"});
}

function decisionEvidence(item) {
  const list = element("ul", "decision-evidence");
  for (const source of item.evidence) {
    const row = element("li");
    if (source.path) {
      const control = sourceButton(source.path, evidenceTitle(source.path));
      control.title = source.path;
      row.append(control);
    } else if (/^https?:\/\//i.test(source.reference)) {
      const link = element("a", "text-link", source.reference);
      link.href = source.reference;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      row.append(link);
    } else {
      const reference = element("span", "unresolved-evidence", source.reference);
      reference.title = "此引用在当前工作台中无可打开的文件";
      row.append(reference);
    }
    list.append(row);
  }
  return list;
}

function decisionValue(value) {
  const display = item => typeof item === "object" && item !== null ? JSON.stringify(item) : String(item);
  if (Array.isArray(value)) {
    const list = element("ul");
    for (const item of value) list.append(element("li", "", display(item)));
    return list;
  }
  if (value && typeof value === "object") {
    const facts = element("dl", "decision-facts");
    for (const [label, item] of Object.entries(value)) {
      facts.append(element("dt", "", label), element("dd", "", display(item)));
    }
    return facts;
  }
  return element("p", "decision-text", display(value));
}

function timelineDecisions() {
  if ($("decision-scope").value !== "route") return snapshot.decisions;
  if (showingCuratedTree()) {
    const paths = new Set(selectedDirections().flatMap(direction => direction.nodes.map(node => node.path)));
    return snapshot.decisions.filter(item => [...item.experiments, ...item.protocols].some(path => paths.has(path)));
  }
  const plan = $("route-protocol").value;
  if (plan === unassignedRoute) {
    const paths = new Set(snapshot.experiments.filter(item => !item.protocol).map(item => item.path));
    return snapshot.decisions.filter(item => item.experiments.some(path => paths.has(path)));
  }
  return snapshot.decisions.filter(item => item.protocols.includes(plan));
}

function renderDecisionTimeline() {
  const decisions = timelineDecisions();
  const visible = decisions.slice(0, decisionLimit);
  $("decision-count").textContent = `显示 ${visible.length} / ${decisions.length} 条决定`;
  $("decisions-more").hidden = visible.length >= decisions.length;
  if (!visible.length) {
    $("decision-list").replaceChildren(empty($("decision-scope").value === "route" ? "所选路线暂无已关联的决定" : "暂无决策记录"));
    return;
  }

  const chronology = element("div", "decision-chronology");
  const protocols = new Map(snapshot.protocols.map(item => [item.path, item]));
  const experiments = new Map(snapshot.experiments.map(item => [item.path, item]));
  let day, group;
  for (const item of visible) {
    const parsed = parseTime(item.date);
    const dateOnly = /^\d{4}-\d{2}-\d{2}$/.test(item.date);
    const knownDate = Number.isFinite(parsed);
    const date = dateOnly ? item.date.replaceAll("-", "/") : knownDate ? decisionDay.format(parsed) : "日期未记录";
    if (date !== day) {
      day = date;
      group = element("ol", "decision-day");
      chronology.append(element("h4", "decision-date", day), group);
    }

    const row = element("li");
    const card = element("details", "decision-card");
    card.id = `decision-${item.id}`;
    card.open = openDecisionCards.has(item.id);
    card.addEventListener("toggle", () => {
      if (!card.isConnected) return;
      if (card.open) openDecisionCards.add(item.id);
      else openDecisionCards.delete(item.id);
    });
    const summary = element("summary", "decision-summary");
    const time = element("time", "", dateOnly ? "当日" : knownDate ? decisionClock.format(parsed) : item.date || "时间未记录");
    if (item.date) {
      time.dateTime = item.date;
      time.title = item.date;
    }
    summary.append(time, element("span", "", item.text));

    const detail = element("dl", "decision-detail");
    const field = (label, content) => {
      const value = element("dd");
      value.append(content);
      detail.append(element("dt", "", label), value);
    };
    if (item.phase) field("阶段", element("span", "", item.phase));
    field("观察", item.observation ? decisionValue(item.observation) : element("span", "unresolved-evidence", "原记录未写"));
    if (item.reason) field("理由", decisionValue(item.reason));
    if (item.evidence.length) field("证据", decisionEvidence(item));
    const action = element("div", "decision-action");
    if (item.next) action.append(element("p", "", item.next));
    const next = protocols.get(item.next_protocol);
    if (next) action.append(button(next.title, () => {
      $("route-protocol").value = next.path;
      $("route-protocol").dispatchEvent(new Event("change"));
      $("exploration-heading").scrollIntoView({block: "start"});
    }));
    const nextExperiment = experiments.get(item.next_experiment);
    if (nextExperiment) action.append(button(nextExperiment.title, () => showDetail(nextExperiment.path, nextExperiment.title, nextExperiment)));
    if (item.owner) action.append(element("p", "", `接手人 ${item.owner}`));
    if (action.childElementCount) field("下一步", action);

    card.append(summary, detail);
    row.append(card);
    group.append(row);
  }
  $("decision-list").replaceChildren(chronology);
}

function showDecision(item) {
  if (!timelineDecisions().includes(item)) $("decision-scope").value = "all";
  decisionLimit = Math.max(decisionLimit, 1 + timelineDecisions().indexOf(item));
  openDecisionCards.add(item.id);
  renderDecisionTimeline();
  const summary = $(`decision-${item.id}`).querySelector("summary");
  summary.scrollIntoView({block: "start"});
  summary.focus({preventScroll: true});
}

function explorationNode(record, experiments) {
  const entry = element("article", "exploration-node");
  const experiment = experiments.get(record.path);
  const jobs = experiment ? snapshot.scheduler.jobs.filter(job => job.experiments.includes(record.path)) : [];
  const action = experiment ? button(record.title, () => showDetail(record.path, record.title, {
    ...record, currentStatus: experimentStatus(record, jobs)
  })) :
    sourceButton(record.path, record.title);
  entry.append(element("small", "", experiment ? "实验" : "方案"), action);
  if (experiment) {
    const recorded = ["evaluated", "awaiting"].includes(record.status) ? "unknown" : record.status;
    const run = experimentStatus({...record, status: recorded}, jobs);
    entry.append(badge(run));
    const analysis = record.conclusion || (record.has_analysis ? "有分析记录" : "科学判定待记录");
    entry.append(element("p", "exploration-judgment", analysis));
  }
  return entry;
}

function renderProgressions(edges, graph, records, experiments) {
  const scroller = element("div", "exploration-scroll");
  scroller.tabIndex = 0;
  scroller.setAttribute("aria-label", "递进关系，可横向滚动");
  const layout = element("div", "exploration-layout");
  const canvas = element("canvas", "exploration-edges");
  canvas.setAttribute("aria-hidden", "true");
  layout.append(canvas);
  scroller.append(layout);
  const incoming = new Map();
  for (const edge of edges) {
    if (!incoming.has(edge.to)) incoming.set(edge.to, []);
    incoming.get(edge.to).push(edge);
  }
  const decisions = new Map(snapshot.decisions.map(item => [item.id, item]));
  const paths = [...new Set(edges.flatMap(edge => [edge.from, edge.to]))];
  const levels = [...new Set(paths.map(path => graph.levels[path]))].sort((a, b) => a - b);
  const cards = new Map();
  for (const depth of levels) {
    const column = element("section", "exploration-layer");
    column.append(element("h5", "", `第 ${depth} 层`));
    for (const path of paths.filter(path => graph.levels[path] === depth)) {
      const card = explorationNode(records.get(path), experiments);
      cards.set(path, card);
      const parents = incoming.get(path) || [];
      if (parents.length) {
        const evidence = element("details", "exploration-proof");
        evidence.append(element("summary", "", `递进依据 · ${parents.length} 条`));
        const list = element("ul");
        for (const edge of parents) {
          const item = element("li");
          item.append(element("p", "", `前序：${records.get(edge.from).title}`));
          for (const proof of edge.evidence) {
            const decision = decisions.get(proof.decision);
            if (decision) item.append(button("查看决策记录", () => showDecision(decision)));
            else if (proof.path) item.append(sourceButton(proof.path, proof.label || "查看原文"));
          }
          list.append(item);
        }
        evidence.append(list);
        card.append(evidence);
      }
      column.append(card);
    }
    layout.append(column);
  }

  drawTreeEdges(layout, canvas, cards, edges);
  return scroller;
}

function drawTreeEdges(layout, canvas, cards, edges) {
  explorationObserver = new ResizeObserver(() => {
    const area = layout.getBoundingClientRect();
    if (!area.width || !area.height) return;
    const ratio = Math.min(window.devicePixelRatio || 1, 2, 8192 / Math.max(area.width, area.height));
    canvas.width = Math.ceil(area.width * ratio);
    canvas.height = Math.ceil(area.height * ratio);
    const context = canvas.getContext("2d");
    if (!context) return;
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.strokeStyle = getComputedStyle(layout).getPropertyValue("--tree-edge").trim() || "#7897bd";
    context.lineWidth = 1.5;
    for (const edge of edges) {
      const from = cards.get(edge.from).getBoundingClientRect();
      const to = cards.get(edge.to).getBoundingClientRect();
      const x = from.right - area.left, endX = to.left - area.left;
      const y = from.top - area.top + 23, endY = to.top - area.top + 23;
      const middle = (x + endX) / 2;
      context.beginPath();
      context.moveTo(x, y);
      context.bezierCurveTo(middle, y, middle, endY, endX, endY);
      context.stroke();
    }
  });
  explorationObserver.observe(layout);
  for (const card of cards.values()) explorationObserver.observe(card);
}

function showingCuratedTree() {
  return Boolean(snapshot?.exploration.curated) && treeView !== "auto";
}

function selectedDirections() {
  const focus = $("curated-direction").value;
  return snapshot.exploration.curated.directions.filter((_, index) => !focus || String(index) === focus);
}

function renderCuratedTree() {
  explorationObserver?.disconnect();
  const tree = snapshot.exploration.curated;
  const directions = selectedDirections();
  const maxDepth = Math.max(1, ...directions.map(direction => direction.depth || 1));
  const records = new Map([...snapshot.protocols, ...snapshot.experiments].map(item => [item.path, item]));
  const clocks = new Intl.DateTimeFormat("zh-CN", {hour: "2-digit", minute: "2-digit", timeZone: "Asia/Shanghai"});
  const scroller = element("div", "exploration-scroll");
  scroller.tabIndex = 0;
  scroller.setAttribute("aria-label", "探索树，可横向滚动");
  const layout = element("div", "curated-layout");
  layout.style.setProperty("--tree-depth", maxDepth);
  const canvas = element("canvas", "exploration-edges");
  canvas.setAttribute("aria-hidden", "true");
  const root = element("div", "curated-root");
  root.append(element("h4", "", tree.title));
  if (tree.summary) root.append(element("p", "", tree.summary));
  const axis = element("div", "curated-row curated-axis");
  axis.setAttribute("aria-hidden", "true");
  axis.append(element("span"));
  for (let layer = 1; layer <= maxDepth; layer++) axis.append(element("span", "", `第 ${layer} 层`));
  const rows = element("ul", "curated-directions");
  const cards = new Map(), allEdges = [];
  for (const [index, direction] of directions.entries()) {
    const row = element("li", "curated-row");
    const heading = element("div", "curated-heading");
    heading.append(element("strong", "", direction.title));
    if (direction.summary) heading.append(element("p", "", direction.summary));
    heading.append(element("small", "", direction.depth ? `${direction.depth} 层` : `${direction.nodes.length} 项探索`));
    row.append(heading);
    const columns = Array.from({length: maxDepth}, () => element("div", "curated-column"));
    const titleByPath = new Map(direction.nodes.map(node => [node.path, node.title]));
    const outgoing = new Set(direction.edges.map(edge => edge.from));
    const incoming = new Map();
    for (const edge of direction.edges) {
      const list = incoming.get(edge.to) || [];
      list.push({title: titleByPath.get(edge.from), evidence: edge.evidence});
      incoming.set(edge.to, list);
      allEdges.push({from: `${index}:${edge.from}`, to: `${index}:${edge.to}`});
    }
    for (const node of direction.nodes) {
      const record = records.get(node.path);
      const recordStatus = record?.status ?? "";
      const card = button(node.title, () => {
        const item = recordStatus ? {...record, currentStatus: experimentStatus(record, snapshot.scheduler.jobs.filter(job => job.experiments.includes(node.path)))} : undefined;
        showDetail(node.path, node.title, item, incoming.get(node.path) || []);
      }, `curated-node${outgoing.has(node.path) ? "" : " curated-terminal"}`);
      const stamp = parseTime(node.date);
      card.replaceChildren(element("small", "", Number.isFinite(stamp) ? clocks.format(stamp) : recordStatus ? "实验" : "方案"),
        element("strong", "", node.title));
      cards.set(`${index}:${node.path}`, card);
      columns[(direction.levels[node.path] || 1) - 1].append(card);
    }
    row.append(...columns);
    rows.append(row);
  }
  layout.append(canvas, root, axis, rows);
  scroller.append(layout);
  const section = $("curated-tree");
  const direction = $("curated-direction").value;
  const previous = section.dataset.direction === direction ? section.querySelector(".exploration-scroll")?.scrollLeft : undefined;
  section.dataset.direction = direction;
  section.replaceChildren(scroller);
  if (previous !== undefined) scroller.scrollLeft = previous;
  drawTreeEdges(layout, canvas, cards, allEdges);
}

function renderExploration() {
  explorationObserver?.disconnect();
  const graph = snapshot.exploration;
  const chosen = $("route-protocol").value;
  const counts = new Map();
  for (const item of snapshot.experiments) counts.set(item.protocol, (counts.get(item.protocol) || 0) + 1);
  const branches = [...snapshot.protocols].sort((a, b) => Number(b.path === chosen) - Number(a.path === chosen) ||
    (counts.get(b.path) || 0) - (counts.get(a.path) || 0)).slice(0, 6);
  if (counts.get(null)) branches.push({path: unassignedRoute, title: "归属待确认"});
  $("exploration-branches").replaceChildren(...branches.map(plan => {
    const item = element("li");
    const count = counts.get(plan.path === unassignedRoute ? null : plan.path) || 0;
    const control = button(plan.title, () => {
      $("route-protocol").value = plan.path;
      $("route-protocol").dispatchEvent(new Event("change"));
      $("route-protocol").focus({preventScroll: true});
    }, "exploration-branch");
    control.append(element("small", "", `${count} 项实验`));
    control.setAttribute("aria-pressed", String(plan.path === chosen));
    item.append(control);
    return item;
  }));

  const plan = snapshot.protocols.find(item => item.path === chosen);
  const focus = $("exploration-focus");
  const sameRoute = focus.dataset.route === chosen;
  const wasExpanded = sameRoute ? focus.querySelector(".exploration-members")?.open : undefined;
  const previousScroll = sameRoute ? focus.querySelector(".exploration-scroll")?.scrollLeft : undefined;
  focus.dataset.route = chosen;
  if (!plan && chosen !== unassignedRoute) {
    focus.replaceChildren(empty("暂无方案或实验记录"));
    return;
  }
  const experiments = new Map(snapshot.experiments.map(item => [item.path, item]));
  const records = new Map([...snapshot.protocols, ...snapshot.experiments].map(item => [item.path, item]));
  const related = snapshot.experiments.filter(item => item.protocol === (plan?.path || null));
  const seeds = new Set([plan?.path, ...related.map(item => item.path)]);
  const edges = graph.edges.filter(edge => seeds.has(edge.from) || seeds.has(edge.to));
  const connected = new Set(edges.flatMap(edge => [edge.from, edge.to]));
  const independent = related.filter(item => !connected.has(item.path));
  const header = element("div", "exploration-focus-head");
  header.append(element("h4", "", plan?.title || "归属待确认"));
  if (plan) {
    header.append(sourceButton(plan.path, "方案原文"));
    if (plan.summary) header.append(element("p", "", plan.summary));
  }
  const sections = [header];
  if (edges.length) {
    sections.push(element("p", "exploration-caption", `实线表示有依据的递进 · ${edges.length} 条`),
      renderProgressions(edges, graph, records, experiments));
  } else {
    sections.push(element("p", "exploration-caption", "本方向暂无有据的递进关系"));
  }
  if (independent.length) {
    const details = element("details", "exploration-members");
    details.open = wasExpanded ?? !edges.length;
    details.append(element("summary", "", chosen === unassignedRoute ? `${independent.length} 项归属待确认实验` :
      `同方案下的其他实验 · ${independent.length} 项`));
    const list = element("ul");
    const populate = () => {
      if (!details.open || list.childElementCount) return;
      for (const record of independent) {
        const item = element("li");
        item.append(explorationNode(record, experiments));
        list.append(item);
      }
    };
    details.append(list);
    details.addEventListener("toggle", populate);
    populate();
    sections.push(details);
  }
  const conflicts = graph.conflicts.filter(edge => seeds.has(edge.from) || seeds.has(edge.to));
  if (conflicts.length) sections.push(element("p", "exploration-caption", `${conflicts.length} 条前后关系形成循环，深度统计已排除`));
  focus.replaceChildren(...sections);
  const scroller = focus.querySelector(".exploration-scroll");
  if (scroller && previousScroll !== undefined) scroller.scrollLeft = previousScroll;
}

function renderWorkflow() {
  const options = $("route-protocol");
  const plans = snapshot.protocols;
  const experiments = snapshot.experiments;
  const graph = snapshot.exploration;
  const owners = new Map(experiments.map(item => [item.path, item.protocol]));
  const covered = new Set(experiments.map(item => item.protocol).filter(Boolean));
  const unassigned = experiments.filter(item => !item.protocol).length;
  const paths = new Set(plans.map(item => item.path));
  if (unassigned) paths.add(unassignedRoute);
  const focused = paths.has(snapshot.state.protocol) ? snapshot.state.protocol : owners.get(snapshot.state.experiment);
  const firstEdge = graph.edges[0];
  const evidencePlan = firstEdge ? [firstEdge.to, firstEdge.from].map(path => owners.get(path) || path).find(path => paths.has(path)) : null;
  const latest = snapshot.decisions.find(item => item.protocols.length)?.protocols[0];
  const chosen = [routeSelection, $("scope").value, snapshot.state.stop ? null : focused, evidencePlan, latest,
    ...covered, plans[0]?.path, unassignedRoute].find(path => paths.has(path));
  options.replaceChildren(...plans.map(item => new Option(item.title, item.path)));
  if (unassigned) options.add(new Option("归属待确认", unassignedRoute));
  options.disabled = !chosen;
  options.value = chosen || "";
  const root = $("exploration-root");
  root.replaceChildren(element("small", "", "研究任务"));
  const title = snapshot.task.title || snapshot.title;
  root.append(snapshot.task.path ? sourceButton(snapshot.task.path, title) : element("strong", "", title));
  if (snapshot.task.summary) root.append(element("p", "", snapshot.task.summary));
  const curated = graph.curated;
  const previousDirection = $("curated-direction").value;
  $("curated-direction").replaceChildren(new Option("全部方向", ""),
    ...(curated?.directions || []).map((direction, index) => new Option(direction.title, index)));
  $("curated-direction").value = [...$("curated-direction").options].some(option => option.value === previousDirection) ? previousDirection : "";
  const isCurated = showingCuratedTree();
  $("tree-view").value = isCurated ? "curated" : "auto";
  $("tree-view-label").hidden = !curated;
  $("route-protocol-label").hidden = isCurated;
  $("curated-direction-label").hidden = !isCurated;
  $("curated-tree").hidden = !isCurated;
  $("auto-exploration").hidden = isCurated;
  $("tree-file").hidden = !graph.tree_source;
  $("decision-scope").options[1].textContent = isCurated ? "所示方向" : "所选方案";
  if (isCurated) {
    const depths = curated.directions.map(direction => direction.depth || 1);
    $("exploration-metrics").replaceChildren(metric("探索方向", curated.directions.length, "条"),
      metric("展示节点", new Set(curated.directions.flatMap(direction => direction.nodes.map(node => node.path))).size, "项"),
      metric("有据递进", curated.directions.reduce((total, direction) => total + direction.edges.length, 0), "条"),
      metric("最长路径", Math.max(...depths), "层"));
    $("tree-legend").textContent = "虚线表示方向归属，实线表示有据递进。点节点看依据。";
    renderCuratedTree();
  } else {
    $("exploration-metrics").replaceChildren(metric("登记方案", plans.length, "个"),
      metric("有归属实验的方案", covered.size, "个"),
      metric("可确认递进", graph.edges.length, "条"),
      metric("最长可追溯路径", graph.depth ?? "—", graph.depth ? "层" : "暂无递进"));
    $("tree-legend").textContent = graph.tree_error ? `已保存的树暂无法显示：${graph.tree_error}` : "按方案查看实验与原文明确记录的递进。";
    renderExploration();
  }
  renderDecisionTimeline();
}

async function updateTreeAgent(start = false) {
  clearTimeout(treeAgentTimer);
  const control = $("tree-agent");
  if (start) control.disabled = true;
  try {
    const response = await fetch(projectEndpoint("/api/tree-agent"), {method: start ? "POST" : "GET"});
    if (!response.ok && response.status !== 409) throw new Error("读取 Agent 整理状态失败");
    const state = await response.json();
    const changed = treeAgentState?.phase === "running" || start;
    treeAgentState = state;
    control.disabled = state.phase === "running";
    control.textContent = state.phase === "running" ? "Agent 整理中" : "请 Agent 整理";
    $("tree-agent-status").textContent = state.message;
    if (!state.enabled && start) openTreeHandoff();
    if (state.phase === "running") treeAgentTimer = setTimeout(updateTreeAgent, 2000);
    if (state.phase === "done" && changed) {
      treeView = "curated";
      await refresh();
    }
  } catch (error) {
    control.disabled = false;
    $("tree-agent-status").textContent = error.message;
  }
}

function openTreeHandoff() {
  $("tree-agent-instructions").value = treeAgentState.instructions;
  $("copy-tree-instructions").textContent = "复制指令";
  $("tree-agent-handoff").showModal();
}

function renderLiterature() {
  if (!snapshot) return;
  const {documents, papers, other} = snapshot.literature;
  const query = $("literature-search").value.trim().toLowerCase();
  const matching = values => values.join(" ").toLowerCase().includes(query);
  const docsByPath = new Map(documents.map(item => [item.path, item]));
  const matches = papers.filter(paper => matching([paper.title, ...paper.notes.flatMap(path => {
    const note = docsByPath.get(path);
    return [note?.title, note?.excerpt];
  }),
    ...paper.links.flatMap(link => [link.label, link.url]), ...paper.sources.flatMap(source => [source.topic, source.context])]));
  const matchingDocs = documents.filter(item => matching([item.title, item.path]));
  const matchingOther = other.filter(item => matching([item.label, item.url, item.topic, item.context]));
  $("literature-count").textContent = `文献 ${matches.length} / ${papers.length}`;
  const listRow = (...children) => {
    const row = element("li", "paper-links");
    row.append(...children);
    return row;
  };
  const externalLink = item => {
    const link = element("a", "text-link", item.label);
    link.href = item.url;
    link.title = item.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  };
  $("literature-document-label").textContent = `本地文献索引与笔记（${matchingDocs.length}）`;
  $("literature-document-group").hidden = !matchingDocs.length;
  $("literature-documents").replaceChildren(...matchingDocs.map(item => listRow(sourceButton(item.path, item.title))));
  $("literature-other-label").textContent = `其他检索来源（${matchingOther.length}）`;
  $("literature-other-group").hidden = !matchingOther.length;
  $("literature-other").replaceChildren(...matchingOther.map(item =>
    listRow(externalLink(item), sourceButton(item.path, item.topic || "检索记录"))));
  const list = paginated(matches, literaturePage, "literature-pages", page => { literaturePage = page; renderLiterature(); }, "文献");
  const rows = list.map(paper => {
    const original = element("div", "paper-links");
    original.append(...paper.links.map(externalLink));
    const notes = element("div");
    for (const [index, path] of paper.notes.entries()) {
      const note = element("div", "paper-note");
      const excerpt = docsByPath.get(path)?.excerpt;
      if (excerpt) note.append(element("p", "", excerpt));
      note.append(sourceButton(path, paper.notes.length === 1 ? "查看完整笔记" : `查看完整笔记 ${index + 1}`));
      notes.append(note);
    }
    const sources = element("div", "paper-links");
    sources.append(...paper.sources.map((source, i) => {
      const control = sourceButton(source.path, paper.sources.length === 1 ? "检索记录" : `检索记录 ${i + 1}`);
      control.title = source.topic || source.context;
      return control;
    }));
    return [element("strong", "", paper.title), paper.links.length ? original : "—", paper.notes.length ? notes : "—", paper.sources.length ? sources : "—"];
  });
  renderRecordTable("literature-references", ["论文题目", "原文链接", "阅读笔记", "项目记录"], rows, "literature", "没有符合条件的文献");
}

function allocatedHours(jobs, unit) {
  const known = jobs.filter(job => Number.isFinite(job.seconds) && Number.isFinite(job.allocation?.[unit]));
  if (!known.length) return "—";
  return new Intl.NumberFormat("zh-CN", {maximumFractionDigits: 2}).format(known.reduce((total, job) => total + job.seconds * job.allocation[unit] / 3600, 0));
}

function chart() {
  const canvas = $("trend");
  const unit = $("unit").value;
  const day = 86400000;
  const zoneOffset = day / 3;
  const today = Math.floor((Date.now() + zoneOffset) / day) * day - zoneOffset;
  const first = today - 13 * day;
  const intervals = visibleJobs.flatMap(job => {
    const start = parseTime(job.start);
    const end = activeStates.has(job.live_state) && job.fresh ? parseTime(job.queue_at) : parseTime(job.end);
    const value = job.allocation?.[unit];
    return Number.isFinite(start) && end > start && end > first && Number.isFinite(value) ? [{start, end, value}] : [];
  });
  $("trend-description").textContent = `近 14 天 · 按日汇总 ${unit.toUpperCase()}·小时`;
  $("chart-empty").hidden = Boolean(intervals.length);
  canvas.hidden = !intervals.length;
  if (!intervals.length) return;
  const points = Array.from({length: 14}, (_, index) => {
    const start = first + index * day;
    return intervals.reduce((sum, item) => sum + Math.max(0, Math.min(item.end, start + day) - Math.max(item.start, start)) * item.value / 3600000, 0);
  });
  const width = canvas.clientWidth;
  if (!width) return;
  const ratio = window.devicePixelRatio || 1;
  const height = 190;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  const c = canvas.getContext("2d");
  c.scale(ratio, ratio);
  c.font = "12px system-ui";
  c.textBaseline = "middle";
  const max = Math.max(1, ...points);
  const baseline = 161;
  const top = 16;
  const step = (width - 45) / points.length;
  for (let level = 0; level <= 4; level++) {
    const y = baseline - level * (baseline - top) / 4;
    c.strokeStyle = "#dce4ed";
    c.beginPath();
    c.moveTo(39, y);
    c.lineTo(width, y);
    c.stroke();
    c.fillStyle = "#516175";
    c.textAlign = "right";
    c.fillText(Number((level * max / 4).toPrecision(2)), 32, y);
  }
  points.forEach((value, index) => {
    const h = value / max * (baseline - top);
    const x = 41 + step * index;
    c.fillStyle = "#377cba";
    c.fillRect(x + step * 0.15, baseline - h, step * 0.7, h);
    if ([0, 4, 8, 13].includes(index)) {
      c.fillStyle = "#516175";
      c.textAlign = index === 13 ? "right" : "left";
      c.fillText(shortDay.format(first + index * day), index === 13 ? width - 1 : x, 178);
    }
  });
  canvas.setAttribute("aria-label", points.map((value, index) => `${shortDay.format(first + index * day)} ${value.toFixed(2)}`).join("；"));
}

function render() {
  if (activeColumnDrag) return;
  const scope = $("scope").value;
  const protocols = snapshot.protocols.filter(item => !scope || item.path === scope);
  const experiments = snapshot.experiments.filter(item => !scope || item.protocol === scope).map(item => ({
    ...item, currentStatus: experimentStatus(item, snapshot.scheduler.jobs.filter(job => job.experiments.includes(item.path)))
  }));
  const priority = ["running", "queued", "awaiting", "unknown", "planned", "failed", "evaluated", "finished"];
  experiments.sort((a, b) => priority.indexOf(a.currentStatus) - priority.indexOf(b.currentStatus));
  const allowed = new Set(experiments.map(item => item.path));
  visibleJobs = snapshot.scheduler.jobs.filter(job => job.experiments.some(path => allowed.has(path)));
  const active = visibleJobs.filter(job => job.fresh && activeStates.has(job.live_state));
  const queued = visibleJobs.filter(job => job.fresh && job.live_state === "PENDING");
  const decisions = snapshot.decisions.slice(0, 50).filter(item => !scope || item.protocols.includes(scope));
  const counts = Object.fromEntries(Object.keys(labels).map(key => [key, experiments.filter(item => item.currentStatus === key).length]));
  const handoff = experiments.find(item => item.next && item.path === snapshot.state.experiment) ||
    decisions.find(item => item.next) || experiments.find(item => item.next);
  $("heading").textContent = snapshot.title;
  $("project-name").textContent = snapshot.title;
  $("question").textContent = (scope && protocols[0]?.summary) || snapshot.task.summary || "研究问题待记录";
  const focus = snapshot.state.experiment && (!scope || allowed.has(snapshot.state.experiment));
  const task = [taskPart(scope ? "方案评价规则" : "研究完成条件", (scope && protocols[0]?.criteria) || snapshot.task.criteria || "待记录"),
    taskPart("下一步与接手人", handoff ? `${handoff.next} · ${handoff.owner || "待分配"}` : "待记录")];
  if (focus && snapshot.state.observed_at) task.push(taskPart("最近一次状态记录", `${snapshot.state.phase || "阶段未记录"} · ${timestamp(snapshot.state.observed_at)}`));
  if (decisions[0]) task.push(taskPart("最近决策", decisions[0].text));
  $("task-details").replaceChildren(...task);
  const canCount = visibleJobs.some(job => job.fresh);
  const incomplete = visibleJobs.some(job => !job.fresh);
  const occupancy = (jobs, unit, property) => {
    if (!canCount) return "—";
    const value = tally(jobs, unit, property);
    value.partial ||= incomplete;
    return quantity(value);
  };
  const gpu = occupancy(active, "gpu", "allocation");
  const cpu = occupancy(active, "cpu", "allocation");
  const isSnapshot = snapshot.scheduler.mode === "snapshot";
  const awaiting = experiments.filter(item => item.status === "awaiting" || /排队|等待|待评价|待评估/.test(item.evaluation)).length;
  $("metrics").replaceChildren(metric("运行中", counts.running, "实验"), metric("排队中", counts.queued, "实验"),
    metric("待评价", awaiting, `${counts.evaluated} 项已评价`), metric(isSnapshot ? "采集时 GPU 分配" : "当前 GPU 分配", gpu, `${cpu} CPU 核${snapshot.scheduler.mode === "stale" ? " · 部分观测中断" : ""}`));
  renderAgentUsage(snapshot.agent_usage);
  $("experiment-total").textContent = `${experiments.length} 项实验`;
  $("distribution").replaceChildren(...Object.entries(counts).filter(([, count]) => count > 0).map(([key, count]) => {
    const bar = button("", () => { $("filter").value = key; filterExperiments({scroll: true}); }, "bar-row");
    bar.dataset.status = key;
    bar.setAttribute("aria-label", `${labels[key]} ${count} 项，筛选实验`);
    const progress = element("progress");
    progress.max = experiments.length;
    progress.value = count;
    progress.setAttribute("aria-hidden", "true");
    bar.append(element("span", "", labels[key]), progress, element("strong", "", count));
    return bar;
  }));
  if (!experiments.length) $("distribution").append(empty("本范围暂无实验"));
  renderWorkflow();
  const search = $("search").value.trim().toLowerCase();
  const filter = $("filter").value;
  const shown = experiments.filter(item => (!filter || item.currentStatus === filter) &&
    (!search || `${item.title} ${item.path} ${item.summary} ${item.conclusion}`.toLowerCase().includes(search)));
  $("filter-count").textContent = `${shown.length} / ${experiments.length} 项符合筛选`;
  const pageExperiments = paginated(shown, experimentPage, "experiment-pages", page => { experimentPage = page; render(); }, "实验");
  renderRecordTable("experiment-table", ["实验", "方案", "运行与评价", "科学判定", "下一步"], pageExperiments.map(item => {
    const plan = snapshot.protocols.find(p => p.path === item.protocol);
    const state = element("div");
    state.append(badge(item.currentStatus));
    if (item.currentStatus === "unknown" && ["running", "queued"].includes(item.status)) state.append(element("small", "", `原记录 ${labels[item.status]}`));
    if (item.evaluation && item.evaluation !== labels[item.currentStatus]) state.append(element("small", "", `评价 ${item.evaluation}`));
    let conclusion = item.conclusion || (item.has_analysis ? button("查看分析记录", () => showDetail(item.analysis_path || item.path, "分析记录")) : "待记录");
    if (item.conclusion && item.conclusion_source) conclusion = sourceButton(item.conclusion_source, item.conclusion);
    if (!item.conclusion && !item.has_analysis && item.results_path) conclusion = sourceButton(item.results_path, "查看指标 · 判定待记录");
    const planDetail = plan ? sourceButton(plan.path, plan.title) : element("div", "", "待确认");
    if (!plan && item.related_protocols.length) {
      const related = snapshot.protocols.find(candidate => candidate.path === item.related_protocols[0]);
      const hint = element("small", "", "被方案引用 ");
      if (related) hint.append(sourceButton(related.path, related.title));
      if (item.related_protocols.length > 1) hint.append(` 等 ${item.related_protocols.length} 个`);
      planDetail.append(hint);
    }
    const handoffText = item.next || item.owner ? `${item.next || "待记录"} · ${item.owner || "待分配"}` : "待记录";
    return [button(item.title, () => showDetail(item.path, item.title, item)), planDetail,
      state, conclusion, item.next_source ? sourceButton(item.next_source, handoffText) : handoffText];
  }), "experiments", "没有符合当前筛选的实验");
  const mode = {live: "调度查询正常", snapshot: "Slurm 只读快照", stale: "部分调度查询中断", unavailable: "Slurm 查询不可用", disabled: "已关闭 Slurm 查询", empty: "当前项目暂无已登记的调度作业"}[snapshot.scheduler.mode];
  $("scheduler-status").textContent = `${mode}${snapshot.scheduler.queue_at ? ` · 队列观测 ${timestamp(snapshot.scheduler.queue_at)}` : ""}${snapshot.scheduler.history_partial && canCount ? " · 记账可能不完整" : ""}`;
  const resourceSummary = visibleJobs.length ? [`${canCount ? active.length : "—"} 个作业正在分配`, `${canCount ? queued.length : "—"} 个作业排队`,
    `排队申请 ${occupancy(queued, "gpu", "request")} GPU / ${occupancy(queued, "cpu", "request")} CPU`,
    `累计分配 ${allocatedHours(visibleJobs, "gpu")} GPU·小时 / ${allocatedHours(visibleJobs, "cpu")} CPU·小时`] : [];
  $("resource-summary").replaceChildren(...resourceSummary.map(line => element("span", "", line)));
  const orderedJobs = [...visibleJobs].sort((a, b) => Number(b.fresh && (activeStates.has(b.live_state) || b.live_state === "PENDING")) -
    Number(a.fresh && (activeStates.has(a.live_state) || a.live_state === "PENDING")) || (parseTime(b.start) || 0) - (parseTime(a.start) || 0));
  const pageJobs = paginated(orderedJobs, jobPage, "job-pages", page => { jobPage = page; render(); }, "作业");
  renderRecordTable("job-table", ["作业", "状态", "CPU / GPU", "资源口径", "前序依赖"], pageJobs.map(job => {
    const description = element("div");
    description.append(sourceButton(job.receipt, job.cluster ? `${job.cluster} / ${job.id}` : job.id));
    if (job.completion) description.append(sourceButton(job.completion, "完成回执"));
    const current = job.state === "PENDING" ? job.request : job.allocation;
    const state = activeStates.has(job.state) ? "running" : job.state === "PENDING" ? "queued" : failureStates.has(job.state) ? "failed" : "unknown";
    const entry = element("div");
    entry.append(badge(state, job.state));
    if (!job.fresh && job.live_state) entry.append(element("small", "", "上次队列观测"));
    if (job.reason && job.state === "PENDING") entry.append(element("small", "", job.reason));
    return [description, entry, `${current.cpu ?? "—"} / ${current.gpu ?? "—"}`, job.state === "PENDING" ? "申请量" : "分配量",
      job.dependency ? `${job.dependency} · ${job.condition ?? "依赖"}` : "—"];
  }), "jobs", "本范围暂无关联作业记录");
  $("record-links").replaceChildren(...snapshot.navigation.map(link => sourceButton(link.path, link.label)));
  renderLiterature();
  chart();
}

async function refresh() {
  if (waiting || activeColumnDrag) return;
  waiting = true;
  $("refresh").disabled = true;
  try {
    const response = await fetch(projectEndpoint("/api/workbench"));
    if (!response.ok) throw new Error(response.status === 404 && project !== null
      ? "找不到此项目，请切换到已配置的项目" : "工作台数据暂不可读取");
    snapshot = await response.json();
    snapshot.decisions.sort((a, b) => (parseTime(b.date) || 0) - (parseTime(a.date) || 0));
    const select = $("scope");
    const old = select.value;
    select.replaceChildren(new Option("全部方案", ""), ...snapshot.protocols.map(item => new Option(item.title, item.path)));
    const active = snapshot.experiments.filter(item => snapshot.scheduler.jobs.some(job => job.experiments.includes(item.path) && job.fresh && (activeStates.has(job.live_state) || job.live_state === "PENDING")));
    const scopes = new Set(active.map(item => item.protocol));
    const defaultScope = scopes.size === 1 ? [...scopes][0] : "";
    select.value = initialized ? old : (defaultScope || "");
    initialized = true;
    $("updated").textContent = `记录 ${timestamp(snapshot.read_at)}`;
    $("error").hidden = true;
    render();
    clearTimeout(usageRetry);
    if (snapshot.agent_usage?.status === "loading") {
      usageRetry = setTimeout(() => { if (!document.hidden) refresh(); }, 2500);
    }
  } catch (error) {
    $("error").textContent = error.message;
    $("error").hidden = false;
  } finally {
    waiting = false;
    $("refresh").disabled = false;
  }
}

Object.entries(labels).forEach(([value, label]) => $("filter").add(new Option(label, value)));
$("filter").addEventListener("change", filterExperiments);
$("search").addEventListener("input", filterExperiments);
$("literature-search").addEventListener("input", () => { literaturePage = 0; renderLiterature(); });
$("scope").addEventListener("change", () => {
  jobPage = 0;
  routeSelection = $("scope").value;
  filterExperiments();
});
$("route-protocol").addEventListener("change", () => {
  routeSelection = $("route-protocol").value;
  renderExploration();
  renderDecisionTimeline();
});
$("tree-view").addEventListener("change", () => {
  treeView = $("tree-view").value;
  renderWorkflow();
});
$("curated-direction").addEventListener("change", () => {
  renderCuratedTree();
  renderDecisionTimeline();
});
$("tree-agent").addEventListener("click", () => {
  if (treeAgentState?.enabled === false) openTreeHandoff();
  else updateTreeAgent(true);
});
$("tree-file").addEventListener("click", () => showDetail(snapshot.exploration.tree_source, "探索树原文"));
$("copy-tree-instructions").addEventListener("click", async () => {
  const input = $("tree-agent-instructions");
  try {
    await navigator.clipboard.writeText(input.value);
    $("copy-tree-instructions").textContent = "已复制";
  } catch {
    input.select();
  }
});
$("decision-scope").addEventListener("change", () => {
  if (!snapshot) return;
  decisionLimit = 8;
  renderDecisionTimeline();
});
$("decisions-more").addEventListener("click", () => {
  decisionLimit += 12;
  renderDecisionTimeline();
});
$("unit").addEventListener("change", chart);
$("refresh").addEventListener("click", refresh);
document.querySelectorAll("[data-table-toggle]").forEach(control => {
  const panel = control.closest("section");
  control.addEventListener("click", () => {
    const collapsed = panel.toggleAttribute("data-table-collapsed");
    control.setAttribute("aria-expanded", String(!collapsed));
    control.textContent = collapsed ? "展开表格" : "收起表格";
  });
});
new ResizeObserver(chart).observe($("chart-container"));
document.querySelectorAll(".sidebar nav a").forEach(link => link.addEventListener("click", () => {
  document.querySelector(".sidebar nav .active")?.classList.remove("active");
  link.classList.add("active");
}));
loadProjects();
refresh();
updateTreeAgent();
window.setInterval(() => { if (!document.hidden) refresh(); }, 30000);
