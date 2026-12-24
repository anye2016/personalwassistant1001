/* 本机工作助手 — M1 前端（无构建步骤） */

const state = {
  status: null,
  settings: null,
  settingsMeta: null,
  milestones: [],
  logs: [],
  logFilter: "",
  pageTimer: null,
  classifyStatus: null,
  profileKind: "profile",
  profileDirty: false,
  todos: {
    filter: "all",
    due: "all",
    data: null,
    status: null,
  },
  search: {
    open: false,
    query: "",
    data: null,
    timer: null,
    active: 0,
    seq: 0,
  },
  inbox: {
    data: null,
    filter: "all",
  },
  intel: {
    data: null,
    open: false,
    timer: null,
  },
  brief: {
    data: null,
  },
  chat: {
    status: null,
    sessions: [],
    sessionId: null,
    detail: null,
    draft: "",
    sending: false,
    controller: null,
    estimate: null,
    estimateTimer: null,
    focusMsg: null,
    templateId: "",
    templates: [],
    templateCounts: {},
  },
};

const NAV = [
  { id: "overview", label: "总览" },
  { id: "workdir", label: "工作目录" },
  { id: "model", label: "模型层" },
  { id: "chat", label: "对话" },
  { id: "inbox", label: "收集箱" },
  { id: "classify", label: "归类结果" },
  { id: "todos", label: "待办" },
  { id: "profile", label: "画像与风格" },
  { id: "intel", label: "每日情报" },
  { id: "brief", label: "收尾简报" },
  { id: "settings", label: "设置" },
  { id: "logs", label: "操作日志" },
];

const PAGE_META = {
  overview: { title: "总览", sub: "新建待办、进行中与已办、今日重点信息" },
  workdir: { title: "工作目录", sub: "选择素材来源目录，查看三处落盘位置" },
  model: { title: "模型层", sub: "双通道状态、任务路由、调用确认与费用" },
  chat: { title: "对话", sub: "多轮对话、上下文注入开关、生成并保存 .docx" },
  inbox: { title: "收集箱", sub: "随手记文字与链接，一键转待办或带入对话" },
  classify: { title: "归类结果", sub: "分批扫描工作目录，按类别查看结果，非 .docx 单独列出" },
  todos: { title: "待办", sub: "待办列表、状态与 disk_state、手动办结与归档" },
  profile: { title: "画像与风格", sub: "两页签编辑、两套独立版本链、差异确认后写入、可回滚" },
  intel: { title: "每日情报", sub: "右侧 320px 可折叠栏、来源档位、每日 08:30 触发与当天补跑" },
  brief: { title: "收尾简报", sub: "一键汇总今天新增与办结的待办、生成的文档与情报要点，可导出 .docx" },
  settings: { title: "设置", sub: "目录、联网、模型通道、路由与成本" },
  logs: { title: "操作日志", sub: "全部写操作与模型调用留痕，文件类写操作可撤销" },
};

const PLACEHOLDER_TEXT = {};

const ACTIVITY_LABEL = {
  dir_create: "创建目录",
  file_write: "写入文件",
  move: "移动",
  archive: "归档",
  undo: "撤销",
  model_call: "模型调用",
  intel_fetch: "情报抓取",
  intel_withdraw: "情报撤回",
  intel_cleanup: "情报清理",
  scan: "目录扫描",
  disk_check: "磁盘检查",
  template_add: "新增模板",
  template_update: "编辑模板",
  template_delete: "删除模板",
  brief_export: "导出简报",
  inbox_add: "收集箱新增",
  inbox_delete: "删除收集箱",
  inbox_convert: "收集箱转待办",
  inbox_to_chat: "收集箱带入对话",
};

const KIND_LABEL = { file: "文件", model: "模型", intel: "情报" };

/* ---------- 基础工具 ---------- */

function el(id) {
  return document.getElementById(id);
}

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

let toastTimer = null;
function toast(message, isError = false) {
  const node = el("toast");
  node.textContent = message;
  node.classList.toggle("err", isError);
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    node.hidden = true;
  }, isError ? 5200 : 2600);
}

async function api(path, options = {}) {
  const opts = { headers: { "Content-Type": "application/json" }, ...options };
  if (opts.body && typeof opts.body !== "string") opts.body = JSON.stringify(opts.body);
  const res = await fetch(path, opts);
  let data = {};
  try {
    data = await res.json();
  } catch (err) {
    data = {};
  }
  if (!res.ok) {
    if (data.detail && typeof data.detail === "object") {
      const err = new Error(data.detail.message || "请求需要确认");
      err.detail = data.detail;
      throw err;
    }
    const detail = typeof data.detail === "string" ? data.detail : "请求失败，请稍后重试";
    throw new Error(detail);
  }
  return data;
}

function fmtMoney(value) {
  const n = Number(value) || 0;
  if (n === 0) return "0 元";
  return `¥${n.toFixed(6).replace(/0+$/, "").replace(/\.$/, "")}`;
}

function fmtTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

/* ---------- 导航 ---------- */

function buildNav() {
  const nav = el("nav");
  nav.innerHTML = NAV.map((item) => {
    const tag = item.milestone ? `<span class="tag">${item.milestone}</span>` : "";
    return `<a href="#/${item.id}" data-page="${item.id}" class="${item.milestone ? "placeholder" : ""}">
      <span>${item.label}</span>${tag}</a>`;
  }).join("");
}

function routeInfo() {
  const raw = location.hash.replace(/^#\/?/, "");
  const [pathPart, queryPart] = raw.split("?");
  const segments = pathPart.split("/").filter(Boolean).map((item) => decodeURIComponent(item));
  const page = PAGE_META[segments[0]] ? segments[0] : "overview";
  return { page, segments, query: new URLSearchParams(queryPart || "") };
}

function currentPage() {
  return routeInfo().page;
}

async function render() {
  clearPageTimer();
  const route = routeInfo();
  const page = route.page;
  const meta = PAGE_META[page];
  el("pageTitle").textContent = meta.title;
  el("pageSub").textContent = meta.sub;
  el("pageActions").innerHTML = "";
  document.querySelectorAll(".nav a").forEach((a) => {
    a.classList.toggle("active", a.dataset.page === page);
  });
  updateNetPill();

  if (page === "overview") return renderOverview();
  if (page === "settings") return renderSettings();
  if (page === "logs") return renderLogs();
  if (page === "workdir") return renderWorkdirPage();
  if (page === "model") return renderModelPage();
  if (page === "classify") return renderClassifyPage();
  if (page === "profile") return renderProfilePage();
  if (page === "chat") {
    if (route.segments[1]) state.chat.sessionId = route.segments[1];
    state.chat.focusMsg = route.query.get("m");
    return renderChatPage();
  }
  if (page === "inbox") return renderInboxPage();
  if (page === "todos") return renderTodosPage();
  if (page === "intel") return renderIntelPage();
  if (page === "brief") return renderBriefPage();
  return renderPlaceholder(page);
}

function clearPageTimer() {
  if (state.pageTimer) {
    clearInterval(state.pageTimer);
    state.pageTimer = null;
  }
}

/* ---------- 总览 ---------- */

async function refreshStatus() {
  try {
    state.status = await api("/api/status");
    if (!state.milestones.length) {
      const data = await api("/api/milestones");
      state.milestones = data.items || [];
    }
  } catch (err) {
    toast(err.message, true);
  }
}

async function renderOverview() {
  const view = el("view");
  // 先出骨架屏，避免首屏空白；随后只发一个聚合请求
  view.innerHTML = overviewSkeletonHtml();
  let data;
  try {
    data = await api("/api/overview");
  } catch (err) {
    view.innerHTML = `<div class="card"><h2>首页加载失败</h2><p class="hint mb0">${esc(err.message)}</p>
      <div class="row" style="margin-top:12px"><button class="btn" id="homeRetry">重试</button></div></div>`;
    const retry = el("homeRetry");
    if (retry) retry.onclick = () => renderOverview();
    return;
  }
  view.innerHTML = overviewHtml(data);
  wireOverview(data);
}

function overviewSkeletonHtml() {
  const block = (rows) =>
    `<div class="home-card card">
      <div class="skel skel-title"></div>
      ${Array.from({ length: rows }).map(() => '<div class="skel skel-row"></div>').join("")}
    </div>`;
  return `<div class="home-grid">
    <div class="home-col">
      ${block(1)}
      ${block(4)}
      ${block(3)}
    </div>
    <div class="home-col">
      ${block(5)}
    </div>
  </div>`;
}

function overviewHtml(data) {
  const todos = data.todos || {};
  const intel = data.intel || {};
  return `<div class="home-grid">
    <div class="home-col">
      ${homeNewTodoHtml()}
      ${homeActiveHtml(todos, data.reminders || {})}
      ${homeDoneHtml(todos)}
    </div>
    <div class="home-col">
      ${homeIntelHtml(intel)}
    </div>
  </div>`;
}

function homeNewTodoHtml() {
  return `<div class="home-card card home-new">
    <div>
      <h2>新建待办</h2>
      <p class="hint mb0">建一个文件夹，把这次要做的事和产出文档放在一起。</p>
    </div>
    <button class="btn primary lg" id="homeNewTodo">新建待办</button>
  </div>`;
}

function homeReminderHtml(reminders) {
  const counts = (reminders && reminders.counts) || { today: 0, overdue: 0 };
  if (!counts.today && !counts.overdue) return "";
  const chip = (key, label, cls, items) => {
    const names = (items || []).map((item) => item.name).join("、");
    return `<button class="due-chip ${cls}" type="button" data-due-link="${key}" title="${esc(names)}">${label} ${counts[key]}</button>`;
  };
  return `<div class="home-reminders">
    ${counts.overdue ? chip("overdue", "已逾期", "warn", reminders.overdue) : ""}
    ${counts.today ? chip("today", "今天到期", "ok", reminders.today) : ""}
  </div>`;
}

function homeActiveHtml(todos, reminders) {
  const rows = (todos.active || [])
    .map(
      (item) => `<li class="home-row">
        <div class="home-row-main">
          <strong>${esc(item.name)}</strong>
          <span class="tiny">成立 ${esc(item.created_date)}${item.disk_state === "on_disk" ? "" : " · 目录未落盘"}</span>
        </div>
        <span class="badge ${item.has_doc ? "ok" : "mute"}">${item.has_doc ? "有产出文档" : "暂无文档"}</span>
      </li>`,
    )
    .join("");
  const body = rows
    ? `<ul class="home-list">${rows}</ul>`
    : `<div class="empty home-empty">还没有进行中的待办。点上面的「新建待办」开始。</div>`;
  const more =
    todos.active_total > (todos.active || []).length
      ? `<a class="tiny" href="#/todos">查看全部 ${todos.active_total} 条进行中</a>`
      : "";
  return `<div class="home-card card">
    <div class="row spread">
      <h2>待办事项${todos.active_total ? `（${todos.active_total}）` : ""}</h2>
      ${more}
    </div>
    <p class="hint mb0">进行中，最多显示 5 条。</p>
    ${homeReminderHtml(reminders)}
    ${body}
  </div>`;
}

function homeDoneHtml(todos) {
  const rows = (todos.done || [])
    .map(
      (item) => `<li class="home-row">
        <div class="home-row-main">
          <strong>${esc(item.name)}</strong>
          <span class="tiny">办结 ${esc(fmtTime(item.done_at))}</span>
        </div>
        <span class="badge mute">已办结</span>
      </li>`,
    )
    .join("");
  const body = rows
    ? `<ul class="home-list">${rows}</ul>`
    : `<div class="empty home-empty">还没有已办结的待办。办结后会自动出现在这里。</div>`;
  const link = `<a class="tiny" href="#/todos" id="homeDoneLink">查看全部${todos.done_total ? ` ${todos.done_total} 条` : ""}已办</a>`;
  return `<div class="home-card card">
    <div class="row spread"><h2>已办事项</h2>${link}</div>
    <p class="hint mb0">最近办结的 5 条。</p>
    ${body}
  </div>`;
}

function homeIntelHtml(intel) {
  const items = intel.items || [];
  if (!items.length) {
    const notice = intel.network_enabled
      ? `今天还没有生成情报。系统每天 ${esc(intel.fetch_time || "08:20")} 抓取、${esc(intel.scheduled_time || "08:30")} 生成，服务需保持运行。`
      : "联网总开关已关闭，不会抓取情报。开启后可手动生成。";
    return `<div class="home-card card">
      <div class="row spread"><h2>重点信息</h2><a class="tiny" href="#/intel">去情报页</a></div>
      <p class="hint mb0">${esc(notice)}</p>
      <div class="empty home-empty">
        <div>暂无今日情报</div>
        <button class="btn sm" id="homeIntelRefresh" style="margin-top:8px">立即生成 / 刷新</button>
      </div>
    </div>`;
  }
  const rows = items
    .map(
      (item) => `<details class="home-intel">
        <summary>
          <div class="home-intel-main">
            <div class="home-intel-title">${esc(item.title)}</div>
            <div class="tiny">${esc(item.advice)}</div>
          </div>
          <div class="home-intel-meta">
            <span class="badge ${item.topic === "finance" ? "mute" : "ok"}">${esc(item.topic_label)}</span>
            <span class="badge mute">${esc(item.tier_label)}</span>
          </div>
        </summary>
        <div class="home-intel-body">
          <div class="tiny" style="color:var(--muted)">来源：${esc(item.source_name)}</div>
          <p style="margin:6px 0">${esc(item.points)}</p>
          <div class="row" style="gap:10px;flex-wrap:wrap">
            ${(item.links || [])
              .slice(0, 3)
              .map(
                (link) =>
                  `<a class="tiny" href="${esc(link.url)}" target="_blank" rel="noopener noreferrer">${esc(link.source_name)}${link.column ? `·${esc(link.column)}` : ""}</a>`,
              )
              .join("")}
          </div>
        </div>
      </details>`,
    )
    .join("");
  return `<div class="home-card card">
    <div class="row spread"><h2>重点信息（${items.length}）</h2><a class="tiny" href="#/intel">去情报页</a></div>
    <p class="hint mb0">今日 ${esc(intel.fetch_time || "08:20")} 抓取 · 能源优先、财经补充；点条目展开详情。</p>
    <div class="home-intel-list">${rows}</div>
  </div>`;
}

function wireOverview(data) {
  const newBtn = el("homeNewTodo");
  if (newBtn) newBtn.onclick = () => openNewTodoModal(async () => renderOverview());
  const doneLink = el("homeDoneLink");
  if (doneLink) {
    doneLink.onclick = () => {
      state.todos.filter = "done";
    };
  }
  const refresh = el("homeIntelRefresh");
  if (refresh) {
    refresh.onclick = async () => {
      refresh.disabled = true;
      refresh.textContent = "正在生成…";
      try {
        await api("/api/intel/tick", { method: "POST", body: {} });
        toast("情报已刷新");
      } catch (err) {
        toast(err.message, true);
      }
      await renderOverview();
    };
  }
  document.querySelectorAll("[data-due-link]").forEach((btn) => {
    btn.onclick = () => {
      state.todos.due = btn.dataset.dueLink;
      state.todos.filter = "active";
      if (location.hash === "#/todos") {
        renderTodosPage();
      } else {
        location.hash = "#/todos";
      }
    };
  });
}

/* ---------- 全局搜索 ---------- */

const SEARCH_GROUPS = [
  { key: "messages", label: "会话消息" },
  { key: "todos", label: "待办" },
  { key: "docs", label: "文档" },
  { key: "intel", label: "情报" },
];

const SEARCH_HINT = "输入关键词开始搜索。空查询不会发请求；只在本地数据与三处目录中查找，不联网。";

function openSearch() {
  const modal = el("searchModal");
  if (!modal) return;
  modal.hidden = false;
  const input = el("searchInput");
  input.value = state.search.query || "";
  input.focus();
  input.select();
  if (state.search.data) renderSearchResults(state.search.data);
}

function closeSearch() {
  const modal = el("searchModal");
  if (modal) modal.hidden = true;
}

function scheduleSearch() {
  const input = el("searchInput");
  const query = input.value.trim();
  state.search.query = input.value;
  clearTimeout(state.search.timer);
  if (!query) {
    state.search.data = null;
    state.search.seq += 1;
    el("searchResults").innerHTML = `<div class="search-empty">${SEARCH_HINT}</div>`;
    el("searchCount").textContent = "";
    return;
  }
  el("searchResults").innerHTML = `<div class="search-empty">搜索中…</div>`;
  state.search.timer = setTimeout(() => runSearch(query), 220);
}

async function runSearch(query) {
  const seq = ++state.search.seq;
  try {
    const data = await api(`/api/search?q=${encodeURIComponent(query)}&limit=10`);
    if (seq !== state.search.seq) return;
    state.search.data = data;
    state.search.active = 0;
    renderSearchResults(data);
  } catch (err) {
    if (seq !== state.search.seq) return;
    el("searchResults").innerHTML = `<div class="search-empty">搜索失败：${esc(err.message)}</div>`;
  }
}

function searchItemHtml(kind, item) {
  if (kind === "messages") {
    return `<button class="search-item" type="button" data-kind="message" data-session="${esc(item.session_id)}" data-id="${item.id}">
      <div class="search-item-main">
        <strong>${esc(item.session_title || "未命名会话")}</strong>
        <span class="tiny">${esc(item.snippet)}</span>
      </div>
      <span class="search-item-meta">${esc(item.role_label)} · ${esc(fmtTime(item.created_at))}</span>
    </button>`;
  }
  if (kind === "todos") {
    const docs = (item.matched_docs || []).length
      ? `<span class="tiny">命中文档：${esc(item.matched_docs.join("、"))}</span>`
      : "";
    const due = item.due_date ? `<span class="tiny">截止 ${esc(item.due_date)}</span>` : "";
    return `<button class="search-item" type="button" data-kind="todo" data-id="${item.id}">
      <div class="search-item-main">
        <strong>${esc(item.name)}</strong>
        ${docs}${due}
      </div>
      <span class="search-item-meta">${esc(item.status_label)} · ${esc(item.created_date)}</span>
    </button>`;
  }
  if (kind === "docs") {
    return `<button class="search-item" type="button" data-kind="doc" data-path="${esc(item.path)}">
      <div class="search-item-main">
        <strong>${esc(item.name)}</strong>
        <span class="tiny mono">${esc(item.path)}</span>
      </div>
      <span class="search-item-meta">${esc(item.role_label)}</span>
    </button>`;
  }
  return `<button class="search-item" type="button" data-kind="intel" data-id="${item.id}">
    <div class="search-item-main">
      <strong>${esc(item.title)}</strong>
      <span class="tiny">${esc(item.snippet)}</span>
    </div>
    <span class="search-item-meta">${esc(item.topic_label)} · ${esc(item.tier_label)} · ${esc(item.batch_date)}</span>
  </button>`;
}

function renderSearchResults(data) {
  const groups = data.groups || {};
  const parts = [];
  SEARCH_GROUPS.forEach((group) => {
    const items = groups[group.key] || [];
    if (!items.length) return;
    parts.push(`<div class="search-group">
      <div class="search-group-title">${group.label}<span>${items.length}</span></div>
      ${items.map((item) => searchItemHtml(group.key, item)).join("")}
    </div>`);
  });
  const count = el("searchCount");
  if (count) count.textContent = `${data.total || 0} 条结果 · ${data.at ? data.at.slice(11, 19) : ""}`;
  el("searchResults").innerHTML = parts.length
    ? parts.join("")
    : `<div class="search-empty">${esc(data.notice || `没有找到「${data.query}」相关内容`)}</div>`;
  wireSearchResults();
}

function wireSearchResults() {
  const items = Array.from(el("searchResults").querySelectorAll(".search-item"));
  items.forEach((btn, index) => {
    btn.onclick = () => activateSearchItem(btn);
    btn.onmouseenter = () => {
      state.search.active = index;
      highlightSearchItem(items);
    };
  });
  highlightSearchItem(items);
}

function highlightSearchItem(items) {
  items.forEach((btn, index) => btn.classList.toggle("active", index === state.search.active));
  const current = items[state.search.active];
  if (current) current.scrollIntoView({ block: "nearest" });
}

async function activateSearchItem(btn) {
  const kind = btn.dataset.kind;
  closeSearch();
  if (kind === "message") {
    const target = `#/chat/${btn.dataset.session}?m=${btn.dataset.id}`;
    if (location.hash === target) {
      render();
    } else {
      location.hash = target;
    }
    return;
  }
  if (kind === "todo") {
    state.todos.filter = "active";
    state.todos.due = "all";
    if (location.hash === "#/todos") renderTodosPage();
    else location.hash = "#/todos";
    return;
  }
  if (kind === "doc") {
    try {
      const result = await api("/api/chat/reveal", { method: "POST", body: { path: btn.dataset.path } });
      toast(result.message, !result.ok);
    } catch (err) {
      toast(err.message, true);
    }
    return;
  }
  if (location.hash === "#/intel") renderIntelPage();
  else location.hash = "#/intel";
}

function searchKeydown(event) {
  const items = Array.from(el("searchResults").querySelectorAll(".search-item"));
  if (event.key === "Escape") {
    closeSearch();
    return;
  }
  if (!items.length) return;
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    const delta = event.key === "ArrowDown" ? 1 : -1;
    state.search.active = (state.search.active + delta + items.length) % items.length;
    highlightSearchItem(items);
    return;
  }
  if (event.key === "Enter") {
    event.preventDefault();
    const current = items[state.search.active];
    if (current) current.click();
  }
}

/* ---------- 收集箱 ---------- */

function inboxContentHtml(item) {
  if (item.kind === "link") {
    const match = item.content.match(/https?:\/\/\S+/);
    const url = match ? match[0] : "";
    return `<div class="inbox-content">
      <div class="inbox-text">${esc(item.content)}</div>
      ${url ? `<a class="tiny" href="${esc(url)}" target="_blank" rel="noopener noreferrer">打开链接</a>` : ""}
    </div>`;
  }
  return `<div class="inbox-content"><div class="inbox-text">${esc(item.content)}</div></div>`;
}

async function renderInboxPage() {
  const view = el("view");
  view.innerHTML = `<div class="card"><p class="tiny">正在读取收集箱…</p></div>`;
  let data;
  try {
    data = await api("/api/inbox");
  } catch (err) {
    view.innerHTML = `<div class="card">读取收集箱失败：${esc(err.message)}</div>`;
    return;
  }
  state.inbox.data = data;
  const counts = data.counts || {};
  const rows = data.items.length
    ? data.items
        .map((item) => {
          const converted = item.converted
            ? `<span class="badge ok">已转待办 #${item.converted_todo_id}</span>`
            : `<span class="badge mute">未处理</span>`;
          return `<tr>
            <td>${inboxContentHtml(item)}</td>
            <td class="nowrap"><span class="badge ${item.kind === "link" ? "ok" : "mute"}">${esc(item.kind_label)}</span></td>
            <td class="nowrap">${esc(fmtTime(item.created_at))}</td>
            <td class="nowrap">${converted}</td>
            <td class="nowrap">
              <button class="btn sm primary" data-inbox-todo="${item.id}" ${item.converted ? "disabled" : ""}>转待办</button>
              <button class="btn sm" data-inbox-chat="${item.id}">带入对话</button>
              <button class="btn sm danger" data-inbox-del="${item.id}">删除</button>
            </td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="5"><div class="empty">收集箱还是空的。上面随手记一条想法或贴一个链接，稍后可以一键转成待办。</div></td></tr>`;

  view.innerHTML = `
    <div class="grid">
      <div class="stat"><div class="label">总数</div><div class="value">${counts.total || 0}</div></div>
      <div class="stat"><div class="label">文字</div><div class="value">${counts.text || 0}</div></div>
      <div class="stat"><div class="label">链接</div><div class="value">${counts.links || 0}</div></div>
      <div class="stat"><div class="label">已转待办</div><div class="value">${counts.converted || 0}</div></div>
    </div>

    <div class="card">
      <h2>随手记</h2>
      <p class="hint mb0">文字或链接都可以；以 http(s):// 开头会自动识别为链接。内容只存本机数据库，不联网。</p>
      <textarea id="inboxContent" rows="3" class="inbox-input" placeholder="例如：跟供应商确认下季度返点；或粘贴一条政策链接…"></textarea>
      <div class="row spread" style="margin-top:8px">
        <div class="row">
          <label class="tiny" for="inboxKind">类型</label>
          <select id="inboxKind">
            <option value="">自动识别</option>
            <option value="text">文字</option>
            <option value="link">链接</option>
          </select>
          <span class="tiny" id="inboxHint">最多 4000 字</span>
        </div>
        <button class="btn primary" id="inboxAdd">存入收集箱</button>
      </div>
    </div>

    <div class="card">
      <div class="row spread">
        <h2>收集箱列表（${counts.total || 0}）</h2>
        <button class="btn" id="inboxRefresh">刷新</button>
      </div>
      <table>
        <thead><tr><th>内容</th><th>类型</th><th>添加时间</th><th>状态</th><th>操作</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
      <p class="tiny" style="margin:12px 0 0">转待办会复用「YYYY-MM-DD 事项名」建夹流程；带入对话会新建会话并把内容作为首条消息，可继续讨论。</p>
    </div>

    <div class="card">
      <div class="row spread">
        <div>
          <h2>收集箱自检</h2>
          <p class="hint mb0">用临时数据库与临时目录验证新增、类型识别、校验、删除、转待办、带入对话与重启持久化，不改动你的真实数据。</p>
        </div>
        <button class="btn" id="runInboxSelftest">运行自检</button>
      </div>
      <div id="inboxSelftestOutput"></div>
    </div>
  `;

  el("inboxAdd").onclick = addInboxItem;
  el("inboxRefresh").onclick = () => renderInboxPage();
  el("runInboxSelftest").onclick = () =>
    runSelftestBlock("runInboxSelftest", "inboxSelftestOutput", "/api/inbox/selftest");
  view.querySelectorAll("[data-inbox-todo]").forEach((btn) => {
    btn.onclick = () => openInboxToTodoModal(Number(btn.dataset.inboxTodo));
  });
  view.querySelectorAll("[data-inbox-chat]").forEach((btn) => {
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        const result = await api(`/api/inbox/${btn.dataset.inboxChat}/to-chat`, { method: "POST", body: {} });
        toast(result.message);
        state.chat.sessionId = result.session.id;
        sessionStorage.setItem("lwa.chatSession", result.session.id);
        location.hash = `#/chat/${result.session.id}?m=${result.message_id}`;
        if (location.hash === `#/chat/${result.session.id}?m=${result.message_id}`) render();
      } catch (err) {
        toast(err.message, true);
        btn.disabled = false;
      }
    };
  });
  view.querySelectorAll("[data-inbox-del]").forEach((btn) => {
    btn.onclick = async () => {
      if (!window.confirm("删除后不可恢复，确认删除这条收集箱内容？")) return;
      btn.disabled = true;
      try {
        const result = await api(`/api/inbox/${btn.dataset.inboxDel}`, { method: "DELETE" });
        toast(result.message);
        await renderInboxPage();
      } catch (err) {
        toast(err.message, true);
        btn.disabled = false;
      }
    };
  });
}

async function addInboxItem() {
  const input = el("inboxContent");
  const button = el("inboxAdd");
  const content = input.value.trim();
  if (!content) {
    toast("请先写点内容", true);
    input.focus();
    return;
  }
  button.disabled = true;
  button.textContent = "保存中…";
  try {
    const result = await api("/api/inbox", {
      method: "POST",
      body: { content, kind: el("inboxKind").value },
    });
    toast(result.message);
    await renderInboxPage();
  } catch (err) {
    toast(err.message, true);
    button.disabled = false;
    button.textContent = "存入收集箱";
  }
}

function openInboxToTodoModal(itemId) {
  const item = ((state.inbox.data || {}).items || []).find((entry) => entry.id === itemId);
  if (!item) {
    toast("该条内容已不存在，请刷新后重试", true);
    return;
  }
  const modal = el("modal");
  const card = el("modalCard");
  const defaultName = item.content.split("\n")[0].replace(/^[-*•·\d.、\s]+/, "").slice(0, 40);
  modal.hidden = false;
  card.innerHTML = `
    <div class="modal-head">
      <h3>转成待办</h3>
      <button class="btn ghost" id="inboxTodoClose">关闭</button>
    </div>
    <div class="modal-body">
      <p class="tiny">会复用「YYYY-MM-DD 事项名」建夹流程；同名待办会归并到既有目录。</p>
      <div class="form-grid" style="margin-top:10px">
        <div class="field">
          <label>待办名称</label>
          <input type="text" id="inboxTodoName" value="${esc(defaultName)}" />
        </div>
        <div class="field">
          <label>截止日期（可选）</label>
          <input type="date" id="inboxTodoDue" />
          <div class="desc">设置后会在首页和待办页标出今天到期 / 已逾期</div>
        </div>
      </div>
      <div id="inboxTodoResult"></div>
    </div>
    <div class="modal-foot">
      <button class="btn" id="inboxTodoCancel">取消</button>
      <button class="btn primary" id="inboxTodoSave">创建待办</button>
    </div>
  `;
  const close = () => {
    modal.hidden = true;
    card.innerHTML = "";
    modal.onclick = null;
  };
  el("inboxTodoClose").onclick = close;
  el("inboxTodoCancel").onclick = close;
  modal.onclick = (event) => {
    if (event.target === modal) close();
  };
  el("inboxTodoSave").onclick = async () => {
    const button = el("inboxTodoSave");
    const name = el("inboxTodoName").value.trim();
    if (!name) {
      toast("请填写待办名称", true);
      return;
    }
    button.disabled = true;
    button.textContent = "创建中…";
    try {
      const result = await api(`/api/inbox/${itemId}/to-todo`, {
        method: "POST",
        body: { name, due_date: el("inboxTodoDue").value || null },
      });
      const warnings = result.warnings || [];
      el("inboxTodoResult").innerHTML = `
        <div class="notice" style="margin-top:12px">
          <strong>${esc(result.message)}</strong>
          <div class="tiny mono" style="margin-top:4px">${esc(result.todo.dir_path || "未落盘")}</div>
          ${warnings.length ? `<div class="tiny" style="margin-top:4px">${warnings.map((line) => esc(line)).join("<br/>")}</div>` : ""}
          <div class="row" style="margin-top:8px">
            <button class="btn sm" id="inboxTodoDone">完成</button>
            <button class="btn sm" id="inboxTodoGo">去待办页</button>
          </div>
        </div>`;
      el("inboxTodoDone").onclick = close;
      el("inboxTodoGo").onclick = () => {
        close();
        location.hash = "#/todos";
        if (location.hash === "#/todos") renderTodosPage();
      };
      await renderInboxPage();
    } catch (err) {
      el("inboxTodoResult").innerHTML = `<div class="notice warn" style="margin-top:12px"><strong>创建失败</strong><div>${esc(err.message)}</div></div>`;
      button.disabled = false;
      button.textContent = "创建待办";
    }
  };
}

async function runSelftestBlock(buttonId, outputId, path) {
  const btn = el(buttonId);
  const out = el(outputId);
  if (!btn || !out) return;
  btn.disabled = true;
  btn.textContent = "运行中…";
  out.innerHTML = `<p class="tiny" style="margin-top:12px">正在用临时数据执行用例…</p>`;
  try {
    const data = await api(path, { method: "POST" });
    const rows = data.cases
      .map(
        (item) => `<tr>
          <td>${esc(item.title)}</td>
          <td class="nowrap">${item.passed ? '<span class="badge ok">通过</span>' : '<span class="badge warn">失败</span>'}</td>
          <td class="tiny">${esc(item.detail || item.error || "")}</td>
        </tr>`,
      )
      .join("");
    out.innerHTML = `<div style="margin-top:14px">
      <div class="row spread">
        <strong>结果：${data.passed} / ${data.total} 通过 · ${data.duration_ms} ms</strong>
        <span class="badge ${data.ok ? "ok" : "warn"}">${data.ok ? "全部通过" : "存在失败"}</span>
      </div>
      <p class="tiny" style="margin:6px 0 10px">${esc(data.environment.note)}</p>
      <table>
        <thead><tr><th>用例</th><th>结果</th><th>说明</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
  } catch (err) {
    out.innerHTML = `<div class="notice warn" style="margin-top:14px">自检失败：${esc(err.message)}</div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = "运行自检";
  }
}

/* ---------- 工作目录 ---------- */

async function renderWorkdirPage() {
  const view = el("view");
  let data;
  try {
    data = await api("/api/workdir");
  } catch (err) {
    view.innerHTML = `<div class="card">读取工作目录失败：${esc(err.message)}</div>`;
    return;
  }

  const dirRows = ["todo", "output", "completed"]
    .map((role) => {
      const d = data.dirs[role];
      return `<tr>
        <td>${esc(d.label)}</td>
        <td class="mono">${d.path ? esc(d.path) : "—"}</td>
        <td><span class="badge ${d.exists ? "ok" : "mute"}">${d.exists ? "已就绪" : "未创建"}</span></td>
        <td>${d.is_default ? '<span class="badge mute">默认位置</span>' : '<span class="badge warn">自定义</span>'}</td>
      </tr>`;
    })
    .join("");

  view.innerHTML = `
    <div class="card">
      <h2>当前工作目录</h2>
      <p class="hint">助手只读取该目录下的 .docx 文件；写入仅限下面的三处目录。</p>
      ${
        data.configured
          ? `<div class="stat" style="margin-bottom:14px">
              <div class="label">已接入</div>
              <div class="value mono">${esc(data.work_dir)}</div>
              <div style="margin-top:6px"><span class="badge ${data.exists ? "ok" : "warn"}">${data.exists ? "目录存在" : "目录已不可访问"}</span></div>
            </div>`
          : `<div class="notice warn" style="margin-bottom:14px">还没有选择工作目录。选一个你放工作资料的文件夹即可开始。</div>`
      }
      <div class="row">
        <button class="btn primary" id="pickDir">${data.configured ? "更换工作目录" : "选择工作目录"}</button>
        ${data.configured && Object.values(data.dirs).some((d) => !d.exists) ? '<button class="btn" id="ensureDirs">创建缺失目录</button>' : ""}
        <span class="tiny">也可以直接在上面的弹窗里粘贴文件夹路径</span>
      </div>
    </div>

    <div class="card flush">
      <div style="padding:16px 20px 0">
        <h2>三处落盘目录</h2>
        <p class="hint">默认位于工作目录下，可在「设置」中修改为其它名字或绝对路径。</p>
      </div>
      <table>
        <thead><tr><th>用途</th><th>实际路径</th><th>状态</th><th>来源</th></tr></thead>
        <tbody>${dirRows}</tbody>
      </table>
    </div>

    <div class="card">
      <h2>安全边界</h2>
      <ul class="tiny" style="margin:0;padding-left:18px;line-height:2">
        <li>写入仅限待办目录、输出目录、「已完成」目录（含子目录）；其它位置一律只读。</li>
        <li>覆盖已有文件前会先备份，备份位置记录在操作日志。</li>
        <li>服务只监听 127.0.0.1，仅这台电脑能打开。</li>
      </ul>
    </div>
  `;

  el("pickDir").addEventListener("click", () => openDirPicker(data.work_dir || ""));
  const ensureBtn = el("ensureDirs");
  if (ensureBtn) {
    ensureBtn.addEventListener("click", async () => {
      ensureBtn.disabled = true;
      try {
        const result = await api("/api/workdir/dirs", { method: "POST" });
        toast(result.created.length ? `已创建 ${result.created.length} 个目录` : "目录均已存在");
        renderWorkdirPage();
      } catch (err) {
        toast(err.message, true);
        ensureBtn.disabled = false;
      }
    });
  }
}

async function openDirPicker(startPath) {
  const modal = el("modal");
  const card = el("modalCard");
  modal.hidden = false;

  card.innerHTML = `
    <div class="modal-head">
      <h3>选择工作目录</h3>
      <button class="btn ghost" id="pickerClose">关闭</button>
    </div>
    <div class="modal-body">
      <div class="row">
        <input type="text" id="pickerPath" style="flex:1;min-width:220px;border:1px solid var(--line);border-radius:8px;padding:8px 10px;font-family:inherit;font-size:13px" placeholder="粘贴文件夹路径后点「前往」" />
        <button class="btn" id="pickerGo">前往</button>
      </div>
      <div class="chips" id="pickerChips"></div>
      <div class="row spread" style="margin-top:4px">
        <span class="tiny" id="pickerHint">只显示文件夹</span>
        <button class="btn sm" id="pickerUp">上一级</button>
      </div>
      <div class="dir-list" id="pickerList"></div>
    </div>
    <div class="modal-foot">
      <button class="btn" id="pickerCancel">取消</button>
      <button class="btn primary" id="pickerConfirm">选择当前文件夹</button>
    </div>
  `;

  const close = () => {
    modal.hidden = true;
    card.innerHTML = "";
  };
  modal.onclick = (e) => {
    if (e.target === modal) close();
  };
  el("pickerClose").onclick = close;
  el("pickerCancel").onclick = close;

  let current = startPath;
  let shortcuts = [];

  const renderList = (data) => {
    current = data.path;
    el("pickerPath").value = data.path;
    shortcuts = data.shortcuts || [];
    el("pickerChips").innerHTML = shortcuts
      .map((s) => `<span class="chip" data-path="${esc(s.path)}">${esc(s.name)}</span>`)
      .join("");
    el("pickerChips").querySelectorAll(".chip").forEach((chip) => {
      chip.onclick = () => load(chip.dataset.path);
    });
    el("pickerList").innerHTML = data.dirs.length
      ? data.dirs
          .map(
            (d) => `<div class="dir-item" data-path="${esc(d.path)}">
              <span class="n">${esc(d.name)}</span>
              <span class="tiny">进入 ›</span>
            </div>`,
          )
          .join("")
      : `<div class="empty">这个文件夹里没有子文件夹</div>`;
    el("pickerList").querySelectorAll(".dir-item").forEach((item) => {
      item.onclick = () => load(item.dataset.path);
    });
    el("pickerUp").disabled = !data.parent;
    el("pickerUp").onclick = () => data.parent && load(data.parent);
  };

  const load = async (path) => {
    el("pickerHint").textContent = "读取中…";
    try {
      const data = await api(`/api/fs/dirs?path=${encodeURIComponent(path || "")}`);
      renderList(data);
      el("pickerHint").textContent = "只显示文件夹";
    } catch (err) {
      el("pickerHint").textContent = "只显示文件夹";
      toast(err.message, true);
    }
  };

  el("pickerGo").onclick = () => {
    const value = el("pickerPath").value.trim();
    if (!value) return;
    load(value);
  };
  el("pickerPath").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      el("pickerGo").click();
    }
  });
  el("pickerConfirm").onclick = async () => {
    if (!current) return;
    const btn = el("pickerConfirm");
    btn.disabled = true;
    btn.textContent = "正在接入…";
    try {
      const result = await api("/api/workdir", { method: "POST", body: { path: current } });
      close();
      const created = result.created || [];
      toast(created.length ? `已接入工作目录，并创建了 ${created.length} 个目录` : "已接入工作目录");
      render();
    } catch (err) {
      toast(err.message, true);
      btn.disabled = false;
      btn.textContent = "选择当前文件夹";
    }
  };

  await load(current || "");
}

/* ---------- 模型层 ---------- */

const MODEL_STATE_LABEL = { ok: "可用", unknown: "尚未检测", not_configured: "未配置" };

function modelSessionId() {
  let id = sessionStorage.getItem("lwa.modelSession");
  if (!id) {
    id = `s-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`;
    sessionStorage.setItem("lwa.modelSession", id);
  }
  return id;
}

function channelBadgeClass(state) {
  if (state === "ok") return "ok";
  if (state === "unknown" || state === "not_configured") return "mute";
  return "warn";
}

async function renderModelPage() {
  const view = el("view");
  let status;
  let calls;
  try {
    status = await api("/api/model/status");
    calls = await api("/api/model/calls?limit=20");
  } catch (err) {
    view.innerHTML = `<div class="card">读取模型层状态失败：${esc(err.message)}</div>`;
    return;
  }
  state.modelStatus = status;
  if (!state.trial) {
    state.trial = {
      task: "classify",
      channel: "",
      input: "为下季度的供应商评估写一份要点清单。",
    };
  }

  el("pageActions").innerHTML = `<button class="btn" id="checkAllChannels">检测全部通道</button>`;

  const channelCard = (key) => {
    const c = status.channels[key];
    return `<div class="stat">
      <div class="row spread" style="align-items:flex-start">
        <div>
          <div class="label">${esc(c.channel_label)}</div>
          <div class="value mono">${esc(c.model || "未填写模型名")}</div>
        </div>
        <span class="badge ${channelBadgeClass(c.state)}">${esc(c.state === "ok" ? "可用" : c.label)}</span>
      </div>
      <div class="tiny mono" style="margin-top:6px">${esc(c.base_url || "未填写地址")}</div>
      <div class="tiny" style="margin-top:4px">${esc(c.message)}</div>
      ${c.hint ? `<div class="tiny" style="margin-top:2px;color:var(--amber)">${esc(c.hint)}</div>` : ""}
      <div class="row" style="margin-top:10px">
        <button class="btn sm" data-check="${key}">检测连通性</button>
        <span class="tiny">${c.checked_at ? `上次检测 ${esc(fmtTime(c.checked_at))}` : "尚未检测"}</span>
      </div>
    </div>`;
  };

  const taskRows = Object.entries(status.tasks)
    .map(([key, task]) => {
      const option = (value, label, channel) =>
        `<option value="${value}" ${task.channel === value ? "selected" : ""}>${label}${channel.available ? "" : `（${channel.label}）`}</option>`;
      return `<tr>
        <td>${esc(task.label)}</td>
        <td class="tiny">${task.kind === "light" ? "轻任务" : "重任务"}</td>
        <td>
          <select data-task-route="${esc(key)}" style="border:1px solid var(--line);border-radius:8px;padding:6px 8px;font-family:inherit;font-size:13px;background:#fcfcfd">
            ${option("local", "本地 Ollama", status.channels.local)}
            ${option("external", "外部 DeepSeek", status.channels.external)}
          </select>
        </td>
        <td class="tiny">${task.channel_available ? "当前通道可用" : "当前通道未就绪，运行时按规则降级或提示"}</td>
      </tr>`;
    })
    .join("");

  const trialTaskOptions = Object.entries(status.tasks)
    .map(
      ([key, task]) =>
        `<option value="${key}" ${state.trial.task === key ? "selected" : ""}>${esc(task.label)}（${task.kind === "light" ? "轻" : "重"}）</option>`,
    )
    .join("");

  const trialChannelOptions = [
    `<option value="" ${state.trial.channel === "" ? "selected" : ""}>按默认路由</option>`,
    `<option value="local" ${state.trial.channel === "local" ? "selected" : ""} ${status.channels.local.available ? "" : "disabled"}>本地 Ollama${status.channels.local.available ? "" : "（不可用）"}</option>`,
    `<option value="external" ${state.trial.channel === "external" ? "selected" : ""} ${status.channels.external.available ? "" : "disabled"}>外部 DeepSeek${status.channels.external.available ? "" : "（不可用）"}</option>`,
  ].join("");

  const cap = status.cap;
  const capPct = cap.enabled && cap.cny > 0 ? Math.min(100, Math.round((cap.spent_today / cap.cny) * 100)) : 0;

  const callRows = calls.items.length
    ? calls.items
        .map(
          (item) => `<tr>
            <td class="nowrap">${esc(fmtTime(item.at))}</td>
            <td class="nowrap">${esc(item.task)}</td>
            <td class="nowrap">${esc(item.channel === "local" ? "本地" : "外部")}${item.degraded ? ' <span class="badge warn">降级</span>' : ""}</td>
            <td class="mono">${esc(item.model)}</td>
            <td class="nowrap">${item.duration_ms} ms</td>
            <td class="nowrap">${fmtMoney(item.cost_cny)}</td>
            <td class="nowrap">${item.result === "ok" ? '<span class="badge ok">成功</span>' : `<span class="badge warn">失败</span><div class="tiny">${esc(item.error_kind || "")}</div>`}</td>
          </tr>`,
        )
        .join("")
    : `<tr><td colspan="7"><div class="empty">还没有模型调用记录。可在下方试运行或运行自检。</div></td></tr>`;

  view.innerHTML = `
    <div class="grid two">
      ${channelCard("local")}
      ${channelCard("external")}
    </div>

    <div class="card flush">
      <div style="padding:16px 20px 0">
        <h2>任务路由</h2>
        <p class="hint">轻任务（归类、摘要、待办识别）默认走本地；重任务（写文档、出主意、情报提炼）默认走外部。改动立即保存。</p>
      </div>
      <table>
        <thead><tr><th>任务</th><th>类型</th><th style="width:210px">执行通道</th><th>可用性</th></tr></thead>
        <tbody>${taskRows}</tbody>
      </table>
    </div>

    <div class="card">
      <h2>试运行与费用预估</h2>
      <p class="hint">选择任务与通道，先看预估花费和耗时，再执行。没有真实密钥时会明确报错，不会伪造回复。</p>
      <div class="form-grid">
        <div class="field">
          <label>任务类型</label>
          <select id="trialTask">${trialTaskOptions}</select>
        </div>
        <div class="field">
          <label>本次通道</label>
          <select id="trialChannel">${trialChannelOptions}</select>
          <span class="desc">只列出已配置且检测可用的通道；未检测前请先点「检测连通性」</span>
        </div>
      </div>
      <div class="field" style="margin-top:12px">
        <label>输入内容</label>
        <textarea id="trialInput" rows="4" style="border:1px solid var(--line);border-radius:8px;padding:9px 11px;font-family:inherit;font-size:13px;background:#fcfcfd;color:var(--text);resize:vertical">${esc(state.trial.input)}</textarea>
      </div>
      <div class="row" style="margin-top:12px">
        <button class="btn" id="trialEstimate">预估花费与耗时</button>
        <button class="btn primary" id="trialRun">执行</button>
        <span class="tiny">调用前会显示预估（±30%），调用后显示实际用量与耗时</span>
      </div>
      <div id="trialOutput"></div>
    </div>

    <div class="card">
      <div class="row spread">
        <div>
          <h2>今日额度</h2>
          <p class="hint mb0">单日软上限 ${cap.enabled ? fmtMoney(cap.cny) : "已关闭"}，达到上限时二次确认后可继续（不硬阻断）。</p>
        </div>
        <div class="row">
          <span class="badge ${cap.reached ? "warn" : "mute"}">已用 ${fmtMoney(cap.spent_today)}</span>
          <span class="badge mute">剩余 ${cap.enabled ? fmtMoney(cap.remaining) : "不限"}</span>
        </div>
      </div>
      <div style="height:8px;background:#eef1f6;border-radius:999px;overflow:hidden;margin-top:12px">
        <div style="width:${cap.enabled ? capPct : 0}%;height:100%;background:${cap.reached ? "#c2410c" : "#2b5cf0"}"></div>
      </div>
      <p class="tiny" style="margin-top:8px">今日调用 ${status.today.calls} 次（成功 ${status.today.ok} / 失败 ${status.today.failed}）· 按实际用量计费</p>
    </div>

    <div class="card flush">
      <div style="padding:16px 20px 0">
        <h2>最近调用</h2>
        <p class="hint">记录实际执行通道、模型、耗时与费用；降级会标注。</p>
      </div>
      <table>
        <thead><tr><th>时间</th><th>任务</th><th>通道</th><th>模型</th><th>耗时</th><th>费用</th><th>结果</th></tr></thead>
        <tbody>${callRows}</tbody>
      </table>
    </div>

    <div class="card">
      <div class="row spread">
        <div>
          <h2>模型层自检（模拟环境）</h2>
          <p class="hint mb0">用本机临时模拟服务端跑通真实 HTTP 客户端链路，不需要密钥，也不会访问互联网。</p>
        </div>
        <button class="btn" id="runSelftest">运行自检</button>
      </div>
      <div id="selftestOutput"></div>
    </div>
  `;

  bindModelEvents(status);
}

function bindModelEvents(status) {
  el("checkAllChannels").onclick = async () => {
    const btn = el("checkAllChannels");
    btn.disabled = true;
    btn.textContent = "检测中…";
    try {
      const res = await api("/api/model/check", { method: "POST", body: {} });
      const failed = Object.values(res.channels).filter((c) => !c.ok);
      toast(failed.length ? `检测完成，${failed.length} 个通道不可用` : "两个通道均可用", failed.length > 0);
      await renderModelPage();
    } catch (err) {
      toast(err.message, true);
      btn.disabled = false;
      btn.textContent = "检测全部通道";
    }
  };

  document.querySelectorAll("[data-check]").forEach((btn) => {
    btn.onclick = async () => {
      const channel = btn.dataset.check;
      btn.disabled = true;
      btn.textContent = "检测中…";
      try {
        const res = await api("/api/model/check", { method: "POST", body: { channels: [channel] } });
        const result = res.channels[channel];
        toast(result.ok ? `${result.channel_label} 可用` : `${result.label}：${result.message}`, !result.ok);
        await renderModelPage();
      } catch (err) {
        toast(err.message, true);
        btn.disabled = false;
        btn.textContent = "检测连通性";
      }
    };
  });

  document.querySelectorAll("[data-task-route]").forEach((select) => {
    select.onchange = async () => {
      const task = select.dataset.taskRoute;
      try {
        await api("/api/settings", { method: "PATCH", body: { payload: { routing: { [task]: select.value } } } });
        toast("路由已保存");
        await renderModelPage();
      } catch (err) {
        toast(err.message, true);
      }
    };
  });

  el("trialTask").onchange = (e) => {
    state.trial.task = e.target.value;
  };
  el("trialChannel").onchange = (e) => {
    state.trial.channel = e.target.value;
  };
  el("trialInput").oninput = (e) => {
    state.trial.input = e.target.value;
  };
  el("trialEstimate").onclick = () => runEstimate();
  el("trialRun").onclick = () => runModelTrial({});
  el("runSelftest").onclick = () => runModelSelftest();
}

function trialInput() {
  const task = el("trialTask").value;
  const channel = el("trialChannel").value;
  const input = el("trialInput").value.trim();
  return { task, channel, input };
}

async function runEstimate() {
  const { task, channel, input } = trialInput();
  const out = el("trialOutput");
  if (!input) {
    toast("请先输入内容", true);
    return;
  }
  try {
    const data = await api("/api/model/estimate", {
      method: "POST",
      body: { task, input, model_override: channel || null },
    });
    const est = data.estimate;
    const costLine =
      est.channel === "local"
        ? "本地调用，无费用"
        : `预估 ${fmtMoney(est.cost_cny)}（±30%） · 区间 ${fmtMoney(est.cost_low)} ~ ${fmtMoney(est.cost_high)} · 预估耗时约 ${est.duration_s} 秒`;
    const degradeLine =
      data.degraded && data.degrade_reasons.length
        ? data.degrade_reasons.map((r) => `将降级到本地（${esc(r.label)}：${esc(r.message)}）`).join("；")
        : "";
    out.innerHTML = `<div class="notice" style="margin-top:14px">
      <strong>${esc(est.task_label)}</strong> · ${esc(est.channel_label)} · 模型 ${esc(est.model || "未配置")}
      <div style="margin-top:4px">${costLine}</div>
      <div class="tiny" style="margin-top:4px">输入约 ${est.input_tokens_est} tokens，输出约 ${est.output_tokens_est} tokens；${esc(est.basis)}</div>
      ${degradeLine ? `<div class="tiny" style="margin-top:4px;color:var(--amber)">${degradeLine}</div>` : ""}
      ${data.requires_confirm ? `<div class="tiny" style="margin-top:4px;color:var(--amber)">执行前需要确认：${esc((data.consent_items || []).map((i) => i.title).join("、"))}</div>` : ""}
    </div>`;
  } catch (err) {
    showTrialError(err);
  }
}

function showTrialError(err) {
  const out = el("trialOutput");
  const detail = err.detail || {};
  const lines = (detail.details || []).map((d) => `${d.label || d.kind}：${d.message}`);
  out.innerHTML = `<div class="notice warn" style="margin-top:14px">
    <strong>${esc(err.message)}</strong>
    ${lines.length ? `<ul class="tiny" style="margin:6px 0 0 16px">${lines.map((line) => `<li>${esc(line)}</li>`).join("")}</ul>` : ""}
    <div class="tiny" style="margin-top:6px">输入已保留，可更换通道或稍后重试。</div>
  </div>`;
}

function openConsentModal(payload) {
  return new Promise((resolve) => {
    const modal = el("modal");
    const card = el("modalCard");
    modal.hidden = false;
    const items = payload.items || [];
    const canRemember = items.some((item) => item.can_remember);
    card.innerHTML = `
      <div class="modal-head">
        <h3>执行前确认</h3>
        <button class="btn ghost" id="consentClose">关闭</button>
      </div>
      <div class="modal-body">
        <p class="tiny">任务：${esc(payload.task_label || "")} · 指定通道：${esc(payload.requested_channel_label || "")}</p>
        ${items
          .map(
            (item) => `<div class="notice ${item.code === "daily_cap" ? "warn" : ""}" style="margin-bottom:10px">
              <strong>${esc(item.title)}</strong>
              ${item.message ? `<div>${esc(item.message)}</div>` : ""}
              ${item.reason ? `<div class="tiny">原因：${esc(item.reason.label)} · ${esc(item.reason.message)}</div>` : ""}
              ${item.quality_note ? `<div class="tiny">${esc(item.quality_note)}</div>` : ""}
              ${item.estimate ? `<div class="tiny">预计：${item.estimate.channel === "local" ? "本地调用，无费用" : `预估 ${fmtMoney(item.estimate.cost_cny)}（±30%）`} · 约 ${item.estimate.duration_s} 秒</div>` : ""}
            </div>`,
          )
          .join("")}
        ${
          canRemember
            ? `<label class="check"><input type="checkbox" id="consentRemember" />
                <span class="txt"><strong>记住本次选择</strong><span>同一会话内重任务降级不再弹窗</span></span>
              </label>`
            : ""
        }
      </div>
      <div class="modal-foot">
        <button class="btn" id="consentCancel">取消</button>
        <button class="btn primary" id="consentOk">确认继续</button>
      </div>
    `;
    const finish = (ok) => {
      const remember = canRemember && el("consentRemember") ? el("consentRemember").checked : false;
      modal.hidden = true;
      card.innerHTML = "";
      modal.onclick = null;
      resolve({
        ok,
        acks: ok
          ? {
              allow_degrade: items.some((item) => item.code === "degrade"),
              allow_over_cap: items.some((item) => item.code === "daily_cap"),
              remember_degrade: remember,
            }
          : {},
      });
    };
    el("consentClose").onclick = () => finish(false);
    el("consentCancel").onclick = () => finish(false);
    el("consentOk").onclick = () => finish(true);
    modal.onclick = (e) => {
      if (e.target === modal) finish(false);
    };
  });
}

async function runModelTrial(acks) {
  const { task, channel, input } = trialInput();
  const btn = el("trialRun");
  if (!input) {
    toast("请先输入内容", true);
    return;
  }
  btn.disabled = true;
  btn.textContent = "执行中…";
  try {
    const result = await api("/api/model/run", {
      method: "POST",
      body: {
        task,
        input,
        model_override: channel || null,
        session_id: modelSessionId(),
        acks,
      },
    });
    renderRunResult(result);
    state.trial.input = input;
    await renderModelPage();
    // 重新渲染后把结果贴回输出区
    const out = el("trialOutput");
    if (out) renderRunResult(result, out);
  } catch (err) {
    if (err.detail && err.detail.code === "consent_required") {
      const choice = await openConsentModal(err.detail);
      btn.disabled = false;
      btn.textContent = "执行";
      if (choice.ok) {
        await runModelTrial(choice.acks);
      } else {
        el("trialOutput").innerHTML = `<div class="notice" style="margin-top:14px">已取消本次调用，输入内容保留。</div>`;
      }
      return;
    }
    showTrialError(err);
    btn.disabled = false;
    btn.textContent = "执行";
  }
}

function renderRunResult(result, target) {
  const out = target || el("trialOutput");
  if (!out) return;
  const reasons = (result.degrade_reasons || [])
    .map((reason) => `${reason.label}：${reason.message}`)
    .join("；");
  out.innerHTML = `<div class="card" style="margin-top:14px">
    <div class="row spread" style="align-items:flex-start">
      <div>
        <h2>执行结果</h2>
        <p class="hint mb0">${esc(result.task_label)} · ${esc(result.channel_label)} · ${esc(result.model)}</p>
      </div>
      <div class="row">
        ${result.degraded ? '<span class="badge warn">已降级</span>' : '<span class="badge ok">正常执行</span>'}
        <span class="badge mute">${result.duration_ms} ms</span>
        <span class="badge mute">${fmtMoney(result.cost_cny)}</span>
      </div>
    </div>
    ${result.degraded ? `<div class="notice warn" style="margin-top:10px">已降级，原因：${esc(reasons)}。本次由 ${esc(result.channel_label)} / ${esc(result.model)} 完成。</div>` : ""}
    <div class="notice" style="margin-top:10px;white-space:pre-wrap">${esc(result.content)}</div>
    <p class="tiny" style="margin-top:8px">
      用量：输入 ${result.usage.input_tokens} / 输出 ${result.usage.output_tokens} tokens ·
      今日累计 ${fmtMoney(result.cap.spent_today)}${result.cap.enabled ? ` / 上限 ${fmtMoney(result.cap.cny)}` : ""}
    </p>
  </div>`;
}

async function runModelSelftest() {
  const btn = el("runSelftest");
  const out = el("selftestOutput");
  btn.disabled = true;
  btn.textContent = "运行中…";
  out.innerHTML = `<p class="tiny" style="margin-top:12px">正在启动本机模拟服务端并执行用例…</p>`;
  try {
    const data = await api("/api/model/selftest", { method: "POST" });
    const rows = data.cases
      .map(
        (item) => `<tr>
          <td>${esc(item.title)}</td>
          <td class="nowrap">${item.passed ? '<span class="badge ok">通过</span>' : '<span class="badge warn">失败</span>'}</td>
          <td class="tiny">${esc(item.detail || item.error || "")}</td>
        </tr>`,
      )
      .join("");
    out.innerHTML = `<div style="margin-top:14px">
      <div class="row spread">
        <strong>结果：${data.passed} / ${data.total} 通过 · ${data.duration_ms} ms</strong>
        <span class="badge ${data.ok ? "ok" : "warn"}">${data.ok ? "全部通过" : "存在失败"}</span>
      </div>
      <p class="tiny" style="margin:6px 0 10px">${esc(data.environment.network_scope)}。${esc(data.environment.note)}</p>
      <table>
        <thead><tr><th>用例</th><th>结果</th><th>说明</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
  } catch (err) {
    out.innerHTML = `<div class="notice warn" style="margin-top:14px">自检失败：${esc(err.message)}</div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = "运行自检";
  }
}

/* ---------- 归类结果（M3） ---------- */

const SCAN_BADGE = { idle: "mute", running: "ok", done: "ok", paused: "warn", interrupted: "warn", failed: "warn" };
const SCAN_METHOD_LABEL = { rule: "规则", model: "模型", fallback: "规则（模型回退）" };

function fmtSize(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

function scanMetricsHtml(st) {
  if (!st.has_job) {
    return `<p class="hint" style="margin:12px 0 0">还没有扫描记录。点「开始扫描」后会先清点文件，再分批归类；扫描只读，不会改动工作目录里的任何文件。</p>`;
  }
  const barPct = st.status === "done" ? 100 : st.percent;
  const barColor =
    st.status === "failed" ? "#b42318" : st.status === "paused" || st.status === "interrupted" ? "#d97706" : "#2b5cf0";
  const modelLine = st.use_model
    ? `已开启模型增强：模型判定 ${st.model_used} 份，回退规则 ${st.model_fallback} 份`
    : "归类方式：本地规则（未开启模型增强）";
  return `
    <div class="row spread" style="margin-top:12px;align-items:flex-end">
      <div>
        <div class="tiny">${esc(st.phase_label)} · 已处理 ${st.processed} / 总数 ${st.total}${
          st.phase === "enumerating" ? ` · 已清点 ${st.total + st.excluded} 个文件` : ""
        }</div>
        <div class="tiny" style="margin-top:2px">可归类 .docx ${st.supported} 份，已归类 ${st.classified} 份${
          st.unsupported ? `；不支持 ${st.unsupported} 份` : ""
        }${st.excluded ? `；按规则排除 ${st.excluded} 个文件` : ""}</div>
      </div>
      <span class="badge mute">${st.batch_size} 个/批</span>
    </div>
    <div style="height:8px;background:#eef1f6;border-radius:999px;overflow:hidden;margin-top:8px">
      <div style="width:${barPct}%;height:100%;background:${barColor};transition:width .2s"></div>
    </div>
    <div class="tiny" style="margin-top:6px">
      ${
        st.current_file
          ? `当前：<span class="mono">${esc(st.current_file)}</span>`
          : st.status === "done"
            ? `完成于 ${esc(fmtTime(st.finished_at))}`
            : "准备中…"
      }
    </div>
    <div class="tiny" style="margin-top:4px;color:${st.use_model ? "var(--amber)" : "var(--muted)"}">${esc(modelLine)}</div>
    ${st.error ? `<div class="notice warn" style="margin-top:10px">${esc(st.error)}</div>` : ""}
  `;
}

function scanControlsHtml(st) {
  const parts = [];
  if (!st.has_job) parts.push(`<button class="btn primary" id="scanStart">开始扫描</button>`);
  if (st.status === "running") parts.push(`<button class="btn" id="scanPause">暂停</button>`);
  if (st.status === "paused" || st.status === "interrupted") {
    parts.push(`<button class="btn primary" id="scanResume">继续扫描</button>`);
  }
  if (st.has_job && st.status !== "running") parts.push(`<button class="btn" id="scanRescan">重新扫描</button>`);
  return `${parts.join("")}<span class="tiny">扫描不会往工作目录写入任何内容</span>`;
}

function classifyGroupsHtml(filesData) {
  const groups = (filesData && filesData.categories) || [];
  if (!groups.length) {
    return `<div class="card">
      <h2>分类结果</h2>
      <p class="hint mb0">${filesData && filesData.has_job ? "没有可归类的 .docx 文件。" : "扫描完成后，这里按类别列出 .docx 文件。"}</p>
    </div>`;
  }
  const blocks = groups
    .map((group) => {
      const rows = group.items
        .map(
          (item) => `<tr>
            <td class="mono">${esc(item.rel_path)}${
              item.error ? `<div class="tiny" style="color:var(--amber)">${esc(item.error)}</div>` : ""
            }</td>
            <td class="tiny nowrap">${fmtSize(item.size)}</td>
            <td class="tiny nowrap">${esc(SCAN_METHOD_LABEL[item.method] || item.method || "—")}</td>
            <td class="tiny nowrap">${item.confidence != null ? `${Math.round(item.confidence * 100)}%` : "—"}</td>
          </tr>`,
        )
        .join("");
      return `<div class="scan-group">
        <div class="scan-group-head"><strong>${esc(group.name)}</strong><span class="badge mute">${group.count} 份</span></div>
        <table>
          <thead><tr><th>文件</th><th style="width:86px">大小</th><th style="width:120px">判定方式</th><th style="width:72px">置信度</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
        ${group.truncated ? `<div class="tiny" style="padding:8px 14px">仅展示前 ${group.items.length} 份，共 ${group.count} 份</div>` : ""}
      </div>`;
    })
    .join("");
  return `<div class="card flush">
    <div style="padding:16px 20px 0">
      <h2>分类结果</h2>
      <p class="hint">按类别分组，只读展示；v1 不支持人工修正归类。</p>
    </div>
    ${blocks}
  </div>`;
}

function classifyUnsupportedHtml(filesData) {
  if (!filesData || !filesData.has_job) return "";
  const data = filesData.unsupported || { count: 0, items: [] };
  const excluded = filesData.excluded || { count: 0, reasons: [], dirs: 0 };
  const rows = (data.items || [])
    .map(
      (item) => `<tr>
        <td class="mono">${esc(item.rel_path)}</td>
        <td class="tiny nowrap">${esc(item.ext || "无后缀")}</td>
        <td class="tiny nowrap">${fmtSize(item.size)}</td>
        <td class="tiny">${esc(item.reason)}</td>
      </tr>`,
    )
    .join("");
  const reasonChips = (excluded.reasons || [])
    .map((r) => `<span class="chip plain">${esc(r.reason)} · ${r.count}</span>`)
    .join("");
  return `<div class="card flush">
    <div style="padding:16px 20px 0">
      <h2>未读取文件（非 .docx） ${data.count ? `<span class="badge warn">${data.count}</span>` : ""}</h2>
      <p class="hint">v1 只解析 .docx。以下文件没有读取内容，也不会被修改或移动。</p>
    </div>
    ${
      data.count
        ? `<table>
            <thead><tr><th>文件</th><th style="width:90px">格式</th><th style="width:86px">大小</th><th style="width:260px">原因</th></tr></thead>
            <tbody>${rows}</tbody>
          </table>
          ${data.truncated ? `<div class="tiny" style="padding:10px 20px">仅展示前 ${data.items.length} 份，共 ${data.count} 份</div>` : ""}`
        : `<div class="empty">没有发现不支持的格式。</div>`
    }
    ${
      excluded.count
        ? `<div style="padding:12px 20px 16px;border-top:1px solid var(--line)">
            <div class="tiny">按排除规则跳过 ${excluded.count} 个文件${excluded.dirs ? `、${excluded.dirs} 个目录` : ""}：</div>
            <div class="chips" style="margin-top:6px">${reasonChips}</div>
          </div>`
        : ""
    }
  </div>`;
}

async function renderClassifyPage() {
  clearPageTimer();
  const view = el("view");
  let status;
  let settingsData;
  try {
    [status, settingsData] = await Promise.all([api("/api/scan/status"), api("/api/settings")]);
  } catch (err) {
    view.innerHTML = `<div class="card">读取扫描状态失败：${esc(err.message)}</div>`;
    return;
  }
  const filesData = status.has_job ? await api("/api/scan/files").catch(() => null) : null;
  state.classifyStatus = status;

  const configured = !!(state.status && state.status.work_dir.configured);
  if (!configured) {
    view.innerHTML = `
      <div class="card">
        <h2>先选择工作目录</h2>
        <p class="hint">扫描会从工作目录读取 .docx 文件并归类。请先在工作目录页选择素材文件夹。</p>
        <a class="btn primary" href="#/workdir">选择工作目录</a>
      </div>`;
    return;
  }

  const scan = settingsData.settings.scan || {};
  const rulesLine = `排除目录：${(scan.exclude_dirs || []).join("、") || "无"} · 排除后缀：${
    (scan.exclude_exts || []).join("、") || "无"
  } · 单文件上限 ${scan.max_file_mb} MB · 模型增强：${scan.use_model ? "已开启" : "关闭"}`;

  view.innerHTML = `
    <div class="card">
      <div class="row spread" style="align-items:flex-start">
        <div>
          <h2>扫描进度</h2>
          <p class="hint mb0">分批处理，可随时暂停；服务重启后中断的任务可以继续。</p>
        </div>
        <span class="badge ${SCAN_BADGE[status.status] || "mute"}">${esc(status.status_label || "尚未扫描")}</span>
      </div>
      <div id="scanMetrics">${scanMetricsHtml(status)}</div>
      <div class="row" style="margin-top:14px">${scanControlsHtml(status)}</div>
    </div>

    ${classifyGroupsHtml(filesData)}
    ${classifyUnsupportedHtml(filesData)}

    <div class="card">
      <div class="row spread" style="align-items:flex-start">
        <div>
          <h2>扫描规则</h2>
          <p class="hint mb0">${esc(rulesLine)}</p>
          <p class="hint" style="margin-top:4px">模型增强默认关闭；开启后若通道不可用会自动回退规则，不影响扫描完成。</p>
        </div>
        <a class="btn" href="#/settings">调整规则</a>
      </div>
    </div>

    <div class="card">
      <div class="row spread">
        <div>
          <h2>扫描自检</h2>
          <p class="hint mb0">在系统临时目录生成真实 .docx，验证清点、排除、暂停续跑、模型回退与「不写入工作目录」。</p>
        </div>
        <button class="btn" id="runScanSelftest">运行自检</button>
      </div>
      <div id="scanSelftestOutput"></div>
    </div>
  `;

  bindClassifyEvents(status);
  if (status.status === "running") {
    state.pageTimer = setInterval(refreshScanProgress, 1500);
  }
}

async function refreshScanProgress() {
  if (currentPage() !== "classify") {
    clearPageTimer();
    return;
  }
  const target = el("scanMetrics");
  if (!target) {
    clearPageTimer();
    return;
  }
  try {
    const st = await api("/api/scan/status");
    target.innerHTML = scanMetricsHtml(st);
    const prev = state.classifyStatus;
    state.classifyStatus = st;
    if (st.status !== "running") {
      clearPageTimer();
      // 任务刚结束或出错时整页刷新，带出完整结果
      if (!prev || prev.status !== st.status || st.status === "done") await renderClassifyPage();
    } else {
      const controls = el("scanPause");
      if (!controls) await renderClassifyPage();
    }
  } catch (err) {
    clearPageTimer();
  }
}

function bindClassifyEvents(status) {
  const runAction = async (btn, path, body, okMessage) => {
    btn.disabled = true;
    try {
      await api(path, { method: "POST", body: body || {} });
      if (okMessage) toast(okMessage);
      await renderClassifyPage();
    } catch (err) {
      toast(err.message, true);
      btn.disabled = false;
    }
  };

  if (el("scanStart")) {
    el("scanStart").onclick = () => runAction(el("scanStart"), "/api/scan/start", {}, "开始扫描");
  }
  if (el("scanPause")) {
    el("scanPause").onclick = () => runAction(el("scanPause"), "/api/scan/pause", {}, "已暂停，可随时继续");
  }
  if (el("scanResume")) {
    el("scanResume").onclick = () => runAction(el("scanResume"), "/api/scan/resume", {}, "继续扫描");
  }
  if (el("scanRescan")) {
    el("scanRescan").onclick = () => {
      if (!window.confirm("重新扫描会清空当前归类结果（不会改动工作目录里的文件），确认继续？")) return;
      runAction(el("scanRescan"), "/api/scan/start", { force: true }, "已开始重新扫描");
    };
  }
  el("runScanSelftest").onclick = runScanSelftest;
  if (status.status === "interrupted") {
    toast("上次扫描被中断，可点「继续扫描」接着跑", true);
  }
}

async function runScanSelftest() {
  const btn = el("runScanSelftest");
  const out = el("scanSelftestOutput");
  btn.disabled = true;
  btn.textContent = "运行中…";
  out.innerHTML = `<p class="tiny" style="margin-top:12px">正在临时目录生成测试文件并执行用例…</p>`;
  try {
    const data = await api("/api/scan/selftest", { method: "POST" });
    const rows = data.cases
      .map(
        (item) => `<tr>
          <td>${esc(item.title)}</td>
          <td class="nowrap">${item.passed ? '<span class="badge ok">通过</span>' : '<span class="badge warn">失败</span>'}</td>
          <td class="tiny">${esc(item.detail || item.error || "")}</td>
        </tr>`,
      )
      .join("");
    out.innerHTML = `<div style="margin-top:14px">
      <div class="row spread">
        <strong>结果：${data.passed} / ${data.total} 通过 · ${data.duration_ms} ms</strong>
        <span class="badge ${data.ok ? "ok" : "warn"}">${data.ok ? "全部通过" : "存在失败"}</span>
      </div>
      <p class="tiny" style="margin:6px 0 10px">${esc(data.environment.network_scope)}。${esc(data.environment.note)}</p>
      <table>
        <thead><tr><th>用例</th><th>结果</th><th>说明</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
  } catch (err) {
    out.innerHTML = `<div class="notice warn" style="margin-top:14px">自检失败：${esc(err.message)}</div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = "运行自检";
  }
}

/* ---------- 画像与风格（M4） ---------- */

const PROFILE_KINDS = { profile: "个人工作画像", style: "写作风格" };

function diffHtml(diff) {
  if (!diff || !diff.changed) {
    return `<div class="notice" style="margin-top:8px">内容与当前版本一致，无需写入。</div>`;
  }
  const lines = diff.lines
    .map(
      (line) => `<div class="diff-line ${line.op}">
        <span class="ln">${line.old_no ?? ""}</span>
        <span class="ln">${line.new_no ?? ""}</span>
        <span class="tx">${esc(line.text === "" ? " " : line.text)}</span>
      </div>`,
    )
    .join("");
  return `<div class="diff">${lines}</div>${diff.truncated ? `<div class="tiny">差异过长，仅展示前 400 行</div>` : ""}`;
}

function openProfileDiffModal(payload, { title, confirmText, onConfirm, readOnly = false }) {
  const modal = el("modal");
  const card = el("modalCard");
  const previews = payload.previews || [];
  modal.hidden = false;
  const meta = payload.channel_label
    ? `<p class="tiny">来源：${esc(payload.channel_label)}${payload.model ? ` · ${esc(payload.model)}` : ""}${
        payload.degraded ? ' · <span class="badge warn">已降级</span>' : ""
      }</p>`
    : "";
  card.innerHTML = `
    <div class="modal-head">
      <h3>${esc(title)}</h3>
      <button class="btn ghost" id="diffClose">关闭</button>
    </div>
    <div class="modal-body">
      ${meta}
      ${previews
        .map(
          (p) => `<div class="diff-block">
            <div class="row spread">
              <strong>${esc(p.kind_label)}</strong>
              <span class="tiny">相对 v${p.current_version}：新增 ${p.diff.added} 行、删除 ${p.diff.removed} 行</span>
            </div>
            ${diffHtml(p.diff)}
          </div>`,
        )
        .join("")}
      <p class="tiny" style="margin-top:10px">${
        readOnly ? "仅供查看，不会写入任何版本。" : "确认后追加新版本；取消不会产生任何变更。"
      }</p>
    </div>
    <div class="modal-foot">
      <button class="btn" id="diffCancel">${readOnly ? "关闭" : "取消"}</button>
      ${
        readOnly
          ? ""
          : `<button class="btn primary" id="diffOk" ${previews.some((p) => p.diff.changed) ? "" : "disabled"}>${esc(confirmText)}</button>`
      }
    </div>
  `;
  const close = () => {
    modal.hidden = true;
    card.innerHTML = "";
    modal.onclick = null;
  };
  el("diffClose").onclick = close;
  el("diffCancel").onclick = close;
  modal.onclick = (e) => {
    if (e.target === modal) close();
  };
  if (readOnly) return;
  el("diffOk").onclick = async () => {
    const btn = el("diffOk");
    btn.disabled = true;
    btn.textContent = "写入中…";
    try {
      await onConfirm();
      close();
      await renderProfilePage();
    } catch (err) {
      toast(err.message, true);
      btn.disabled = false;
      btn.textContent = confirmText;
    }
  };
}

function openContentModal(title, content, meta) {
  const modal = el("modal");
  const card = el("modalCard");
  modal.hidden = false;
  card.innerHTML = `
    <div class="modal-head"><h3>${esc(title)}</h3><button class="btn ghost" id="viewClose">关闭</button></div>
    <div class="modal-body">
      ${meta ? `<p class="tiny">${esc(meta)}</p>` : ""}
      <pre class="content-pre">${esc(content)}</pre>
    </div>
    <div class="modal-foot"><button class="btn" id="viewOk">关闭</button></div>
  `;
  const close = () => {
    modal.hidden = true;
    card.innerHTML = "";
    modal.onclick = null;
  };
  el("viewClose").onclick = close;
  el("viewOk").onclick = close;
  modal.onclick = (e) => {
    if (e.target === modal) close();
  };
}

async function applyPreviews(previews, note) {
  const saved = [];
  try {
    for (const p of previews) {
      saved.push(
        await api("/api/profile/save", {
          method: "POST",
          body: {
            kind: p.kind,
            content: p.content,
            base_version: p.base_version,
            summary: note || p.summary || "",
            source: p.source,
          },
        }),
      );
    }
  } catch (err) {
    if (saved.length) {
      throw new Error(`${saved.map((s) => `${s.kind_label} v${s.version}`).join("、")} 已保存；其余写入失败：${err.message}`);
    }
    throw err;
  }
  return saved;
}

async function renderProfilePage() {
  const kind = state.profileKind;
  const view = el("view");
  let status;
  let versions;
  try {
    [status, versions] = await Promise.all([
      api("/api/profile"),
      api(`/api/profile/versions?kind=${kind}`),
    ]);
  } catch (err) {
    view.innerHTML = `<div class="card">读取画像与风格失败：${esc(err.message)}</div>`;
    return;
  }
  state.profileDirty = false;
  const item = status.kinds[kind];
  const gen = status.generation;
  const scan = status.scan;
  const canGenerate = gen.available && scan.has_scan;
  const canExtract = scan.has_scan;
  const scanLine = scan.has_scan
    ? `依据最近扫描：${scan.total_docx} 份 .docx${
        scan.categories.length ? `（${scan.categories.map((c) => `${c.name} ${c.count}`).join("、")}）` : ""
      }`
    : "";

  const tabs = Object.entries(PROFILE_KINDS)
    .map(
      ([key, label]) => `<button class="tab ${key === kind ? "active" : ""}" data-profile-tab="${key}">
        ${label}<span class="badge mute">v${status.kinds[key].version}</span>
      </button>`,
    )
    .join("");

  const versionRows = versions.items.length
    ? versions.items
        .map(
          (v) => `<tr>
            <td class="nowrap">v${v.version} ${v.is_current ? '<span class="badge ok">当前</span>' : ""}</td>
            <td class="nowrap">${esc(fmtTime(v.created_at))}</td>
            <td class="nowrap">${esc(v.source_label)}</td>
            <td>${esc(v.summary || "—")}</td>
            <td class="tiny nowrap">${v.chars} 字符</td>
            <td class="nowrap">
              <button class="btn sm" data-view="${v.version}">查看</button>
              ${
                v.is_current
                  ? ""
                  : `<button class="btn sm" data-compare="${v.version}">对比当前</button>
                     <button class="btn sm danger" data-rollback="${v.version}">回滚</button>`
              }
            </td>
          </tr>`,
        )
        .join("")
    : `<tr><td colspan="6"><div class="empty">还没有版本记录。</div></td></tr>`;

  view.innerHTML = `
    <div class="tabs">${tabs}</div>

    <div class="card">
      <div class="row spread" style="align-items:flex-start">
        <div>
          <h2>生成初版</h2>
          <p class="hint mb0">两阶段蒸馏：先生成工作画像，再据此生成写作风格。生成结果先展示差异，确认后才写入新版本。</p>
        </div>
        <div class="row">
          <button class="btn" id="genCurrent" ${canGenerate ? "" : "disabled"}>生成${PROFILE_KINDS[kind]}</button>
          <button class="btn" id="genBoth" ${canGenerate ? "" : "disabled"}>两阶段一起生成</button>
          <button class="btn primary" id="extractCurrent" ${canExtract ? "" : "disabled"}>从已扫描文档提取</button>
        </div>
      </div>
      ${
        gen.available
          ? `<p class="tiny" style="margin-top:10px">模型通道：${esc(gen.channel_label)}${gen.model ? ` · ${esc(gen.model)}` : ""}${
              gen.state === "unknown" ? "（尚未检测连通性，失败会给出具体原因）" : ""
            }</p>`
          : `<div class="notice warn" style="margin-top:10px">${esc(gen.reason)}</div>`
      }
      ${
        scan.has_scan
          ? `<p class="tiny" style="margin-top:6px">${esc(scanLine)}</p>`
          : `<div class="notice warn" style="margin-top:8px">还没有扫描结果，暂时无法提取或生成。<a href="#/classify">去归类结果页扫描</a></div>`
      }
      <p class="tiny" style="margin-top:6px">「从已扫描文档提取」只做本地统计，不调用模型、不产生费用。</p>
      <div id="profileGenMessage"></div>
    </div>

    <div class="card">
      <div class="row spread" style="align-items:flex-start">
        <div>
          <h2>${esc(PROFILE_KINDS[kind])}</h2>
          <p class="hint mb0">当前 v${item.version} · ${esc(item.source_label)} · ${esc(fmtTime(item.created_at))} · 共 ${item.versions_count} 个版本</p>
        </div>
        <span class="badge ${item.is_seed ? "warn" : "ok"}">${item.is_seed ? "内置示例" : esc(item.source_label)}</span>
      </div>
      ${
        item.is_seed
          ? `<div class="notice" style="margin-top:10px">当前是内置示例初版，可直接编辑；也可以点上方「从已扫描文档提取」用你自己的资料生成，确认差异后才写入。</div>`
          : ""
      }
      <div class="field" style="margin-top:12px">
        <textarea id="profileEditor" rows="18" class="editor">${esc(item.content)}</textarea>
        <span class="desc" id="profileCounter">共 ${item.content.length} 字符</span>
      </div>
      <div class="row" style="margin-top:10px">
        <button class="btn primary" id="saveProfile">保存为新版本</button>
        <button class="btn" id="resetProfile">放弃修改</button>
        <span class="tiny">保存前展示差异并等待确认；旧版本一律保留。</span>
      </div>
    </div>

    <div class="card flush">
      <div style="padding:16px 20px 0">
        <h2>版本链（${esc(PROFILE_KINDS[kind])}）</h2>
        <p class="hint">画像与风格各自独立编号、独立回滚；回滚会追加一个新版本，不删除历史。</p>
      </div>
      <table>
        <thead><tr><th>版本</th><th>时间</th><th>来源</th><th>说明</th><th>大小</th><th>操作</th></tr></thead>
        <tbody>${versionRows}</tbody>
      </table>
    </div>

    <div class="card">
      <div class="row spread">
        <div>
          <h2>画像与风格自检</h2>
          <p class="hint mb0">用临时数据库验证双版本链、差异确认、回滚、规则提取与两阶段生成，不改动你的真实内容。</p>
        </div>
        <button class="btn" id="runProfileSelftest">运行自检</button>
      </div>
      <div id="profileSelftestOutput"></div>
    </div>
  `;

  bindProfileEvents(kind);
}

function bindProfileEvents(kind) {
  document.querySelectorAll("[data-profile-tab]").forEach((btn) => {
    btn.onclick = () => {
      const target = btn.dataset.profileTab;
      if (target === kind) return;
      if (state.profileDirty && !window.confirm("当前页签有未保存的修改，切换会丢弃，确认继续？")) return;
      state.profileKind = target;
      renderProfilePage();
    };
  });

  const editor = el("profileEditor");
  editor.oninput = () => {
    state.profileDirty = true;
    el("profileCounter").textContent = `共 ${editor.value.length} 字符`;
  };
  el("resetProfile").onclick = () => {
    if (state.profileDirty && !window.confirm("放弃当前未保存的修改？")) return;
    renderProfilePage();
  };
  el("saveProfile").onclick = () => saveProfileDraft(kind);
  el("genCurrent").onclick = () => runProfileGenerate(kind);
  el("genBoth").onclick = () => runProfileGenerate("both");
  el("extractCurrent").onclick = () => runProfileExtract(kind);

  document.querySelectorAll("[data-view]").forEach((btn) => {
    btn.onclick = async () => {
      try {
        const data = await api(`/api/profile/versions/${kind}/${btn.dataset.view}`);
        openContentModal(
          `${PROFILE_KINDS[kind]} v${data.item.version}`,
          data.item.content,
          `${data.item.source_label} · ${fmtTime(data.item.created_at)}`,
        );
      } catch (err) {
        toast(err.message, true);
      }
    };
  });
  document.querySelectorAll("[data-compare]").forEach((btn) => {
    btn.onclick = async () => {
      const version = btn.dataset.compare;
      try {
        const data = await api(`/api/profile/versions/${kind}/${version}`);
        const preview = await api("/api/profile/preview", { method: "POST", body: { kind, content: data.item.content } });
        preview.previews[0].kind_label = `当前 → v${version}`;
        openProfileDiffModal(preview, {
          title: `对比：当前版本 vs v${version}`,
          readOnly: true,
        });
      } catch (err) {
        toast(err.message, true);
      }
    };
  });
  document.querySelectorAll("[data-rollback]").forEach((btn) => {
    btn.onclick = () => rollbackProfileVersion(kind, btn.dataset.rollback);
  });

  el("runProfileSelftest").onclick = runProfileSelftest;
}

async function saveProfileDraft(kind) {
  const btn = el("saveProfile");
  const content = el("profileEditor").value;
  if (!content.trim()) {
    toast("内容不能为空", true);
    return;
  }
  btn.disabled = true;
  btn.textContent = "生成差异…";
  try {
    const res = await api("/api/profile/preview", { method: "POST", body: { kind, content } });
    openProfileDiffModal(res, {
      title: "保存前确认差异",
      confirmText: "确认写入新版本",
      onConfirm: async () => {
        const preview = res.previews[0];
        const saved = await api("/api/profile/save", {
          method: "POST",
          body: { kind, content: preview.content, base_version: preview.base_version, summary: "手动编辑" },
        });
        toast(`已保存：${saved.kind_label} v${saved.version}`);
      },
    });
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "保存为新版本";
  }
}

async function runProfileGenerate(kind) {
  const both = kind === "both";
  const btn = el(both ? "genBoth" : "genCurrent");
  const original = btn.textContent;
  btn.disabled = true;
  btn.textContent = "生成中…";
  try {
    let res;
    try {
      res = await api("/api/profile/generate", { method: "POST", body: { kind } });
    } catch (err) {
      if (err.detail && err.detail.code === "consent_required" && err.detail.consent) {
        const choice = await openConsentModal(err.detail.consent);
        if (!choice.ok) {
          toast("已取消本次生成，未写入任何版本");
          return;
        }
        res = await api("/api/profile/generate", { method: "POST", body: { kind, acks: choice.acks } });
      } else {
        throw err;
      }
    }
    openProfileDiffModal(res, {
      title: "模型生成结果（确认后写入）",
      confirmText: "确认写入新版本",
      onConfirm: async () => {
        const saved = await applyPreviews(res.previews, "模型生成");
        toast(`已写入：${saved.map((s) => `${s.kind_label} v${s.version}`).join("、")}`);
      },
    });
  } catch (err) {
    const message = err.detail && err.detail.details && err.detail.details.length
      ? `${err.message}（${err.detail.details.map((d) => d.label || d.kind).join("、")}）`
      : err.message;
    toast(message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = original;
  }
}

async function runProfileExtract(kind) {
  const btn = el("extractCurrent");
  const original = btn.textContent;
  btn.disabled = true;
  btn.textContent = "提取中…";
  try {
    const res = await api("/api/profile/extract", { method: "POST", body: { kind } });
    openProfileDiffModal(res, {
      title: "规则提取结果（确认后写入）",
      confirmText: "确认写入新版本",
      onConfirm: async () => {
        const saved = await applyPreviews(res.previews, "规则提取");
        toast(`已写入：${saved.map((s) => `${s.kind_label} v${s.version}`).join("、")}`);
      },
    });
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = original;
  }
}

async function rollbackProfileVersion(kind, version) {
  try {
    const res = await api("/api/profile/rollback", { method: "POST", body: { kind, version: Number(version), confirm: false } });
    openProfileDiffModal(res, {
      title: `回滚到 v${version}（确认差异）`,
      confirmText: "确认回滚",
      onConfirm: async () => {
        const result = await api("/api/profile/rollback", {
          method: "POST",
          body: { kind, version: Number(version), confirm: true },
        });
        toast(`已回滚：${result.kind_label} v${result.version}（内容等于 v${version}）`);
      },
    });
  } catch (err) {
    toast(err.message, true);
  }
}

async function runProfileSelftest() {
  const btn = el("runProfileSelftest");
  const out = el("profileSelftestOutput");
  btn.disabled = true;
  btn.textContent = "运行中…";
  out.innerHTML = `<p class="tiny" style="margin-top:12px">正在用临时数据库执行用例…</p>`;
  try {
    const data = await api("/api/profile/selftest", { method: "POST" });
    const rows = data.cases
      .map(
        (item) => `<tr>
          <td>${esc(item.title)}</td>
          <td class="nowrap">${item.passed ? '<span class="badge ok">通过</span>' : '<span class="badge warn">失败</span>'}</td>
          <td class="tiny">${esc(item.detail || item.error || "")}</td>
        </tr>`,
      )
      .join("");
    out.innerHTML = `<div style="margin-top:14px">
      <div class="row spread">
        <strong>结果：${data.passed} / ${data.total} 通过 · ${data.duration_ms} ms</strong>
        <span class="badge ${data.ok ? "ok" : "warn"}">${data.ok ? "全部通过" : "存在失败"}</span>
      </div>
      <p class="tiny" style="margin:6px 0 10px">${esc(data.environment.note)}</p>
      <table>
        <thead><tr><th>用例</th><th>结果</th><th>说明</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
  } catch (err) {
    out.innerHTML = `<div class="notice warn" style="margin-top:14px">自检失败：${esc(err.message)}</div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = "运行自检";
  }
}

/* ---------- 对话（M5） ---------- */

const CHANNEL_SHORT = { local: "本地 Ollama", external: "外部 DeepSeek", mock: "模拟通道" };

function inlineMd(text) {
  return esc(text)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`]+)`/g, "<code>$1</code>");
}

function renderMarkdown(text) {
  const lines = String(text || "").split(/\r?\n/);
  let html = "";
  let list = null;
  let para = [];
  const flushPara = () => {
    if (para.length) {
      html += `<p>${inlineMd(para.join(" "))}</p>`;
      para = [];
    }
  };
  const closeList = () => {
    if (list) {
      html += `</${list}>`;
      list = null;
    }
  };
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) {
      flushPara();
      closeList();
      continue;
    }
    if (line.startsWith("## ")) {
      flushPara();
      closeList();
      html += `<h3 class="chat-h">${inlineMd(line.slice(3))}</h3>`;
      continue;
    }
    if (line.startsWith("### ")) {
      flushPara();
      closeList();
      html += `<h4 class="chat-sub">${inlineMd(line.slice(4))}</h4>`;
      continue;
    }
    if (/^[-*]\s+/.test(line)) {
      flushPara();
      if (list !== "ul") {
        closeList();
        html += "<ul>";
        list = "ul";
      }
      html += `<li>${inlineMd(line.replace(/^[-*]\s+/, ""))}</li>`;
      continue;
    }
    if (/^\d+[.、]\s*/.test(line)) {
      flushPara();
      if (list !== "ol") {
        closeList();
        html += "<ol>";
        list = "ol";
      }
      html += `<li>${inlineMd(line.replace(/^\d+[.、]\s*/, ""))}</li>`;
      continue;
    }
    if (list) closeList();
    para.push(line);
  }
  flushPara();
  closeList();
  return html || `<p>${inlineMd(text)}</p>`;
}

function chatSessionTitle(session) {
  return session && session.title ? session.title : "新会话";
}

function chatContextChips(context) {
  if (!context || context.enabled === undefined) return "";
  if (!context.enabled) {
    return `<div class="chips"><span class="chip plain">上下文注入已关闭</span></div>`;
  }
  const chips = [];
  if (context.profile && context.profile.included) chips.push(`画像 v${context.profile.version}`);
  if (context.style && context.style.included) chips.push(`风格 v${context.style.version}`);
  if (context.history && context.history.count) chips.push(`历史 ${context.history.count} 条`);
  if (!chips.length) chips.push("无可带入内容");
  return `<div class="chips">${chips.map((item) => `<span class="chip plain">${esc(item)}</span>`).join("")}<span class="tiny">${esc(context.note || "")}</span></div>`;
}

function chatMessageHtml(message) {
  const isUser = message.role === "user";
  const meta = message.meta || {};
  const context = message.context_used || {};
  const mock = message.mock ? '<span class="badge warn">模拟通道 · 未调用模型</span>' : "";
  const degraded = message.degraded ? '<span class="badge warn">已降级</span>' : "";
  const aborted = message.status === "aborted" ? '<span class="badge mute">已中止</span>' : "";
  const metaLine = isUser
    ? ""
    : `<div class="chat-meta">
        <span>${esc(fmtTime(message.created_at))}</span>
        ${message.channel ? `<span>· ${esc(CHANNEL_SHORT[message.channel] || message.channel)}</span>` : ""}
        ${message.model && !message.mock ? `<span>· ${esc(message.model)}</span>` : ""}
        ${mock}${degraded}${aborted}
        ${meta.duration_ms ? `<span>· ${meta.duration_ms} ms</span>` : ""}
        ${meta.cost_cny ? `<span>· ${fmtMoney(meta.cost_cny)}</span>` : ""}
      </div>`;
  const body =
    message.status === "aborted"
      ? `<div class="chat-aborted">已中止生成，本条未保存回复。用户消息已保留，可直接重发。</div>`
      : `<div class="chat-md">${renderMarkdown(message.content)}</div>`;
  const chips = isUser ? "" : chatContextChips(context);
  const actions =
    !isUser && message.status === "ok"
      ? `<div class="chat-actions">
          <button class="btn sm" data-docx-msg="${message.id}">保存为 .docx</button>
          <button class="btn sm" data-todo-msg="${message.id}">建为待办</button>
          <button class="btn sm" data-ctx-msg="${message.id}">查看上下文</button>
        </div>`
      : "";
  return `<div class="chat-msg ${isUser ? "user" : "bot"}" id="msg-${message.id}" data-msg-id="${message.id}">
    <div class="chat-bubble">
      ${metaLine}
      ${body}
      ${chips}
      ${actions}
    </div>
  </div>`;
}

async function renderChatPage() {
  const view = el("view");
  let status;
  let sessions;
  let templates = { items: [], counts: {} };
  try {
    const results = await Promise.all([
      api("/api/chat/status"),
      api("/api/chat/sessions?limit=60"),
      api("/api/templates").catch(() => ({ items: [], counts: {} })),
    ]);
    status = results[0];
    sessions = results[1];
    templates = results[2] || templates;
  } catch (err) {
    view.innerHTML = `<div class="card">读取对话状态失败：${esc(err.message)}</div>`;
    return;
  }
  state.chat.status = status;
  state.chat.sessions = sessions.items || [];
  state.chat.templates = templates.items || [];
  state.chat.templateCounts = templates.counts || {};

  if (!state.chat.sessionId) {
    const stored = sessionStorage.getItem("lwa.chatSession");
    const match = state.chat.sessions.find((item) => item.id === stored);
    state.chat.sessionId = (match && match.id) || (state.chat.sessions[0] && state.chat.sessions[0].id) || null;
  }
  let detail = null;
  if (state.chat.sessionId) {
    try {
      detail = await api(`/api/chat/sessions/${state.chat.sessionId}`);
      sessionStorage.setItem("lwa.chatSession", state.chat.sessionId);
    } catch (err) {
      state.chat.sessionId = null;
      detail = null;
    }
  }
  state.chat.detail = detail;
  const session = detail ? detail.session : null;
  const messages = detail ? detail.messages : [];

  el("pageActions").innerHTML = `<button class="btn" id="chatNew">新会话</button>`;

  const sessionItems = state.chat.sessions.length
    ? state.chat.sessions
        .map(
          (item) => `<button class="chat-session ${item.id === state.chat.sessionId ? "active" : ""}" data-session="${item.id}">
            <span class="t">${esc(chatSessionTitle(item))}</span>
            <span class="s">${esc(fmtTime(item.updated_at))} · ${item.message_count} 条</span>
            ${item.last_snippet ? `<span class="s">${esc(item.last_snippet)}</span>` : ""}
          </button>`,
        )
        .join("")
    : `<div class="empty" style="padding:22px 14px">还没有会话</div>`;

  const channels = status.channels;
  const channelNote =
    status.effective_channel === "mock"
      ? `<div class="notice" style="margin:0;border-left:0;border-right:0;border-radius:0">${esc(status.mock.note)}</div>`
      : status.effective_channel === "none"
        ? `<div class="notice warn" style="margin:0;border-left:0;border-right:0;border-radius:0">当前没有可用的模型通道：请到「设置」填写 Ollama 模型名或 DeepSeek 密钥，或开启模拟通道。</div>`
        : "";

  const contextBar = `<div class="chat-ctxbar ${status.context_injection ? "" : "off"}">
    <div class="row" style="gap:8px">
      <label class="chat-switch"><input type="checkbox" id="ctxSwitch" ${status.context_injection ? "checked" : ""}/> 上下文注入</label>
      <span class="badge ${status.context_injection ? "ok" : "warn"}">${status.context_injection ? "已开启" : "已关闭"}</span>
      <span class="tiny">${esc(status.context_note)}</span>
    </div>
    <div class="row" style="gap:6px">
      <span class="tiny">通道</span>
      <span class="badge ${status.effective_channel === "none" ? "warn" : "mute"}">${esc(status.effective_label)}</span>
      ${channels.local.configured ? "" : `<span class="tiny">本地未配置</span>`}
      ${channels.external.configured ? "" : `<span class="tiny">外部未配置${channels.external.network_blocked ? "（联网已关闭）" : ""}</span>`}
    </div>
  </div>`;

  const messagesHtml = messages.length
    ? messages.map(chatMessageHtml).join("")
    : `<div class="chat-empty">
        <strong>开始一段对话</strong>
        <p class="tiny" style="margin:6px 0 0">先在下面输入问题；描述一件要做的事时，回复会包含问题理解、至少两个方案、推荐理由与下一步。</p>
      </div>`;

  view.innerHTML = `
    <div class="chat-layout">
      <aside class="card flush chat-sessions">
        <div class="chat-sessions-head">
          <strong>历史会话</strong>
          <span class="tiny">${state.chat.sessions.length} 个</span>
        </div>
        <div class="chat-session-list">${sessionItems}</div>
      </aside>
      <section class="card flush chat-panel">
        ${contextBar}
        ${channelNote}
        <div class="chat-messages" id="chatMessages">${messagesHtml}</div>
        <div id="chatError"></div>
        <div class="chat-tplbar">
          <span class="tiny">模板</span>
          <select id="tplSelect" aria-label="选择模板">${templateOptionsHtml()}</select>
          <button class="btn sm" id="tplApply">套用到输入框</button>
          <span class="tiny" id="tplHint">套用后提示词会预填，可继续修改再发送</span>
        </div>
        <div class="chat-composer">
          <textarea id="chatInput" rows="3" placeholder="输入问题……「新事情」类问题会给出问题理解、至少两个方案、推荐与下一步。">${esc(state.chat.draft)}</textarea>
          <div class="row spread" style="margin-top:8px">
            <span class="tiny" id="chatChannelHint"></span>
            <div class="row">
              <button class="btn primary" id="chatSend">发送</button>
              <button class="btn danger" id="chatStop" hidden>中止</button>
            </div>
          </div>
          <p class="tiny" style="margin:6px 0 0">Ctrl / ⌘ + Enter 发送 · 会话与消息保存在本机数据库，刷新或重启后仍可查看</p>
        </div>
      </section>
    </div>

    <div class="card">
      <div class="row spread">
        <div>
          <h2>模板库（${state.chat.templates.length}）</h2>
          <p class="hint mb0">内置周报 / 会议纪要 / 方案 / 复盘，可本地新增、编辑、删除。模板只负责预填提示词，生成文档仍走现有 .docx 流程。</p>
        </div>
        <div class="row">
          <button class="btn" id="tplNew">新增模板</button>
          <button class="btn" id="runTemplateSelftest">运行自检</button>
        </div>
      </div>
      ${templateTableHtml()}
      <div id="templateSelftestOutput"></div>
    </div>

    <div class="card">
      <div class="row spread">
        <div>
          <h2>对话与文档自检</h2>
          <p class="hint mb0">用临时数据库与临时目录跑通会话持久化、上下文开关、中止、docx 渲染与越界拒绝，不改动你的真实会话与文件。</p>
        </div>
        <button class="btn" id="runChatSelftest">运行自检</button>
      </div>
      <div id="chatSelftestOutput"></div>
    </div>
  `;

  bindChatEvents();
  renderChatEstimateHint();
  const box = el("chatMessages");
  if (box) box.scrollTop = box.scrollHeight;
  if (state.chat.focusMsg) {
    const target = document.getElementById(`msg-${state.chat.focusMsg}`);
    if (target) {
      target.classList.add("chat-hit");
      target.scrollIntoView({ block: "center" });
      setTimeout(() => target.classList.remove("chat-hit"), 2600);
    }
    state.chat.focusMsg = null;
  }
}

function templateOptionsHtml() {
  const items = state.chat.templates || [];
  if (!items.length) return `<option value="">暂无模板</option>`;
  const current = state.chat.templateId || "";
  const options = items
    .map(
      (item) =>
        `<option value="${item.id}" ${String(item.id) === String(current) ? "selected" : ""}>${esc(item.category)} · ${esc(item.name)}</option>`,
    )
    .join("");
  return `<option value="">选择模板…</option>${options}`;
}

function templateTableHtml() {
  const items = state.chat.templates || [];
  if (!items.length) {
    return `<div class="empty" style="margin-top:12px">模板库是空的。点右上角「新增模板」，或重新初始化内置模板。</div>`;
  }
  const rows = items
    .map(
      (item) => `<tr>
        <td><strong>${esc(item.name)}</strong><div class="tiny">${esc(item.summary || "—")}</div></td>
        <td class="nowrap">${esc(item.category)}</td>
        <td class="nowrap"><span class="badge ${item.builtin ? "mute" : "ok"}">${esc(item.source_label)}</span></td>
        <td class="nowrap tiny">${item.prompt_chars} 字</td>
        <td class="nowrap">
          <button class="btn sm" data-tpl-apply="${item.id}">套用</button>
          <button class="btn sm" data-tpl-edit="${item.id}">编辑</button>
          <button class="btn sm danger" data-tpl-del="${item.id}">删除</button>
        </td>
      </tr>`,
    )
    .join("");
  return `<table style="margin-top:12px">
    <thead><tr><th>名称与说明</th><th>分类</th><th>来源</th><th>提示词</th><th>操作</th></tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

function applyTemplate(templateId) {
  const items = state.chat.templates || [];
  const id = templateId || (el("tplSelect") ? el("tplSelect").value : "");
  if (!id) {
    toast("请先选择一个模板", true);
    return;
  }
  const template = items.find((item) => String(item.id) === String(id));
  if (!template) {
    toast("模板不存在，可能已被删除，请刷新后重试", true);
    return;
  }
  const input = el("chatInput");
  if (!input) return;
  if (input.value.trim() && !window.confirm("输入框已有内容，套用模板会覆盖。确认继续？")) return;
  state.chat.templateId = String(template.id);
  input.value = template.prompt;
  state.chat.draft = template.prompt;
  state.chat.clientMsgId = null;
  state.chat.estimate = null;
  input.focus();
  input.selectionStart = input.selectionEnd = input.value.length;
  if (el("tplSelect")) el("tplSelect").value = String(template.id);
  if (el("tplHint")) el("tplHint").textContent = `已套用「${template.name}」，可修改后发送`;
  scheduleChatEstimate();
  toast(`已套用模板：${template.name}`);
}

function openTemplateModal(template) {
  const modal = el("modal");
  const card = el("modalCard");
  const isEdit = Boolean(template);
  modal.hidden = false;
  card.innerHTML = `
    <div class="modal-head">
      <h3>${isEdit ? "编辑模板" : "新增模板"}</h3>
      <button class="btn ghost" id="tplModalClose">关闭</button>
    </div>
    <div class="modal-body">
      <div class="form-grid">
        <div class="field">
          <label>模板名称</label>
          <input type="text" id="tplName" value="${esc(isEdit ? template.name : "")}" placeholder="例如：供应商评估" />
        </div>
        <div class="field">
          <label>分类</label>
          <input type="text" id="tplCategory" value="${esc(isEdit ? template.category : "通用")}" placeholder="例如：汇报 / 协作 / 决策" />
        </div>
      </div>
      <div class="field" style="margin-top:10px">
        <label>一句话说明（可选）</label>
        <input type="text" id="tplSummary" value="${esc(isEdit ? template.summary : "")}" placeholder="会显示在模板列表里" />
      </div>
      <div class="field" style="margin-top:10px">
        <label>提示词</label>
        <textarea id="tplPrompt" rows="10" placeholder="把希望模型遵循的结构与要求写在这里，套用后会预填到对话输入框">${esc(isEdit ? template.prompt : "")}</textarea>
        <div class="desc">最多 4000 字；套用后仍可在输入框里继续修改。</div>
      </div>
      <div id="tplModalError"></div>
    </div>
    <div class="modal-foot">
      <button class="btn" id="tplModalCancel">取消</button>
      <button class="btn primary" id="tplModalSave">${isEdit ? "保存" : "创建"}</button>
    </div>
  `;
  const close = () => {
    modal.hidden = true;
    card.innerHTML = "";
    modal.onclick = null;
  };
  el("tplModalClose").onclick = close;
  el("tplModalCancel").onclick = close;
  modal.onclick = (event) => {
    if (event.target === modal) close();
  };
  el("tplModalSave").onclick = async () => {
    const button = el("tplModalSave");
    const body = {
      name: el("tplName").value.trim(),
      category: el("tplCategory").value.trim(),
      summary: el("tplSummary").value.trim(),
      prompt: el("tplPrompt").value,
    };
    if (!body.name) {
      el("tplModalError").innerHTML = `<div class="notice warn" style="margin-top:10px">请填写模板名称</div>`;
      return;
    }
    if (!body.prompt.trim()) {
      el("tplModalError").innerHTML = `<div class="notice warn" style="margin-top:10px">请填写提示词内容</div>`;
      return;
    }
    button.disabled = true;
    button.textContent = "保存中…";
    try {
      const result = isEdit
        ? await api(`/api/templates/${template.id}`, { method: "PATCH", body })
        : await api("/api/templates", { method: "POST", body });
      toast(result.message);
      close();
      await renderChatPage();
    } catch (err) {
      el("tplModalError").innerHTML = `<div class="notice warn" style="margin-top:10px">保存失败：${esc(err.message)}</div>`;
      button.disabled = false;
      button.textContent = isEdit ? "保存" : "创建";
    }
  };
}

async function deleteTemplate(templateId) {
  const template = (state.chat.templates || []).find((item) => String(item.id) === String(templateId));
  if (!template) {
    toast("模板不存在，可能已被删除", true);
    return;
  }
  const extra = template.builtin ? "（内置模板删除后不会自动重建）" : "";
  if (!window.confirm(`确认删除模板「${template.name}」？${extra}`)) return;
  try {
    const result = await api(`/api/templates/${templateId}`, { method: "DELETE" });
    toast(result.message);
    await renderChatPage();
  } catch (err) {
    toast(err.message, true);
  }
}

function bindChatEvents() {
  el("chatNew").onclick = async () => {
    const draft = el("chatInput") ? el("chatInput").value.trim() : "";
    if (draft && !window.confirm("当前输入尚未发送，新建会话会丢弃，确认继续？")) return;
    try {
      await createChatSession();
      const target = `#/chat/${state.chat.sessionId}`;
      if (location.hash === target) renderChatPage();
      else location.hash = target;
    } catch (err) {
      toast(err.message, true);
    }
  };

  document.querySelectorAll("[data-session]").forEach((btn) => {
    btn.onclick = () => {
      if (btn.dataset.session === state.chat.sessionId) return;
      const draft = el("chatInput") ? el("chatInput").value.trim() : "";
      if (draft && !window.confirm("当前输入尚未发送，切换会话会丢弃，确认继续？")) return;
      state.chat.sessionId = btn.dataset.session;
      state.chat.draft = "";
      state.chat.clientMsgId = null;
      const target = `#/chat/${btn.dataset.session}`;
      if (location.hash === target) renderChatPage();
      else location.hash = target;
    };
  });

  const input = el("chatInput");
  input.oninput = () => {
    state.chat.draft = input.value;
    state.chat.clientMsgId = null;
    state.chat.estimate = null;
    scheduleChatEstimate();
  };
  input.onkeydown = (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
      event.preventDefault();
      sendChat({});
    }
  };
  el("chatSend").onclick = () => sendChat({});
  el("chatStop").onclick = stopChat;

  const ctxSwitch = el("ctxSwitch");
  if (ctxSwitch) {
    ctxSwitch.onchange = async (event) => {
      ctxSwitch.disabled = true;
      try {
        await api("/api/settings", { method: "PATCH", body: { payload: { context_injection: event.target.checked } } });
        toast(event.target.checked ? "上下文注入已开启，立即生效" : "上下文注入已关闭，立即生效");
        await refreshStatus();
        await renderChatPage();
      } catch (err) {
        toast(err.message, true);
        ctxSwitch.checked = !event.target.checked;
        ctxSwitch.disabled = false;
      }
    };
  }

  document.querySelectorAll("[data-docx-msg]").forEach((btn) => {
    btn.onclick = () => openDocxModal(Number(btn.dataset.docxMsg));
  });
  document.querySelectorAll("[data-todo-msg]").forEach((btn) => {
    btn.onclick = () => openCreateTodoModal(Number(btn.dataset.todoMsg));
  });
  document.querySelectorAll("[data-ctx-msg]").forEach((btn) => {
    btn.onclick = () => {
      const message = (state.chat.detail ? state.chat.detail.messages : []).find(
        (item) => item.id === Number(btn.dataset.ctxMsg),
      );
      if (message) openChatContextModal(message);
    };
  });

  el("runChatSelftest").onclick = runChatSelftest;

  el("tplApply").onclick = () => applyTemplate();
  const tplSelect = el("tplSelect");
  if (tplSelect) {
    tplSelect.onchange = () => {
      state.chat.templateId = tplSelect.value;
      if (el("tplHint")) el("tplHint").textContent = "套用后提示词会预填，可继续修改再发送";
    };
  }
  el("tplNew").onclick = () => openTemplateModal(null);
  document.querySelectorAll("[data-tpl-apply]").forEach((btn) => {
    btn.onclick = () => applyTemplate(btn.dataset.tplApply);
  });
  document.querySelectorAll("[data-tpl-edit]").forEach((btn) => {
    btn.onclick = () => {
      const template = (state.chat.templates || []).find(
        (item) => String(item.id) === String(btn.dataset.tplEdit),
      );
      if (template) openTemplateModal(template);
      else toast("模板不存在，可能已被删除", true);
    };
  });
  document.querySelectorAll("[data-tpl-del]").forEach((btn) => {
    btn.onclick = () => deleteTemplate(btn.dataset.tplDel);
  });
  el("runTemplateSelftest").onclick = () =>
    runSelftestBlock("runTemplateSelftest", "templateSelftestOutput", "/api/templates/selftest");
}

async function createChatSession() {
  const result = await api("/api/chat/sessions", { method: "POST", body: { title: "" } });
  state.chat.sessionId = result.session.id;
  sessionStorage.setItem("lwa.chatSession", result.session.id);
  state.chat.draft = "";
  state.chat.clientMsgId = null;
  state.chat.estimate = null;
}

function setChatBusy(busy) {
  const send = el("chatSend");
  const stop = el("chatStop");
  if (send) {
    send.disabled = busy;
    send.hidden = busy;
  }
  if (stop) {
    stop.hidden = !busy;
    stop.disabled = false;
  }
  const input = el("chatInput");
  if (input) input.readOnly = busy;
  const ctxSwitch = el("ctxSwitch");
  if (ctxSwitch) ctxSwitch.disabled = busy;
}

function appendChatPending() {
  const box = el("chatMessages");
  if (!box) return;
  const node = document.createElement("div");
  node.className = "chat-msg bot";
  node.id = "chatPending";
  node.innerHTML = `<div class="chat-bubble chat-pending">
    <span class="typing"><i></i><i></i><i></i></span>
    <span>生成中…</span>
    <span class="tiny">可点「中止」停止等待</span>
  </div>`;
  box.appendChild(node);
  box.scrollTop = box.scrollHeight;
}

async function stopChat() {
  const controller = state.chat.controller;
  if (!controller) return;
  const button = el("chatStop");
  if (button) button.disabled = true;
  try {
    await api(`/api/chat/sessions/${state.chat.sessionId}/cancel`, { method: "POST" });
  } catch (err) {
    // 中止请求失败也照样断开前端等待
  }
  controller.abort();
}

async function sendChat(acks) {
  if (state.chat.sending) return;
  const input = el("chatInput");
  const text = (input ? input.value : state.chat.draft).trim();
  if (!text) {
    toast("请先输入内容", true);
    return;
  }
  state.chat.draft = input ? input.value : text;
  if (!state.chat.sessionId) {
    try {
      await createChatSession();
    } catch (err) {
      toast(err.message, true);
      return;
    }
  }
  const clientId = state.chat.clientMsgId || `c-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`;
  state.chat.clientMsgId = clientId;
  state.chat.sending = true;
  setChatBusy(true);
  const controller = new AbortController();
  state.chat.controller = controller;
  const errorBox = el("chatError");
  if (errorBox) errorBox.innerHTML = "";
  appendChatPending();

  let retryAcks = null;
  try {
    const result = await api(`/api/chat/sessions/${state.chat.sessionId}/messages`, {
      method: "POST",
      body: { content: text, client_msg_id: clientId, acks: acks || {} },
      signal: controller.signal,
    });
    state.chat.draft = "";
    state.chat.clientMsgId = null;
    if (result.aborted) toast("已中止生成，用户消息已保留");
  } catch (err) {
    if (err.name === "AbortError") {
      toast("已中止等待，正在保存中止状态…");
      await new Promise((resolve) => setTimeout(resolve, 350));
    } else if (err.detail && err.detail.code === "consent_required" && err.detail.consent) {
      state.chat.sending = false;
      setChatBusy(false);
      const choice = await openConsentModal(err.detail.consent);
      if (choice.ok) {
        retryAcks = choice.acks;
      } else {
        state.chat.clientMsgId = null;
        toast("已取消本次调用，输入内容保留");
      }
    } else {
      showChatError(err);
      toast(err.message, true);
    }
  }

  state.chat.sending = false;
  state.chat.controller = null;
  setChatBusy(false);
  await renderChatPage();
  if (retryAcks) return sendChat(retryAcks);
}

function showChatError(err) {
  const box = el("chatError");
  if (!box) return;
  const detail = err.detail || {};
  const details = (detail.details || [])
    .map((item) => `${item.label || item.kind || ""}：${item.message || ""}`)
    .filter(Boolean);
  const hint =
    detail.code === "no_channel"
      ? "到「设置」填写 Ollama 模型名或 DeepSeek 密钥，或开启模拟通道后重试。"
      : "输入已保留，可检查通道状态或稍后重试。";
  box.innerHTML = `<div class="notice warn" style="margin:0 16px 12px">
    <strong>发送失败：${esc(err.message)}</strong>
    ${details.length ? `<ul class="tiny" style="margin:6px 0 0 16px">${details.map((line) => `<li>${esc(line)}</li>`).join("")}</ul>` : ""}
    <div class="tiny" style="margin-top:4px">${esc(hint)}</div>
  </div>`;
}

function scheduleChatEstimate() {
  const status = state.chat.status;
  clearTimeout(state.chat.estimateTimer);
  if (!status || status.effective_channel !== "external") {
    renderChatEstimateHint();
    return;
  }
  const input = el("chatInput");
  const text = input ? input.value.trim() : "";
  if (!text) {
    state.chat.estimate = null;
    renderChatEstimateHint();
    return;
  }
  state.chat.estimateTimer = setTimeout(async () => {
    try {
      state.chat.estimate = await api("/api/model/estimate", {
        method: "POST",
        body: { task: "ideate", input: text },
      });
    } catch (err) {
      state.chat.estimate = null;
    }
    renderChatEstimateHint();
  }, 500);
}

function renderChatEstimateHint() {
  const node = el("chatChannelHint");
  const status = state.chat.status;
  if (!node || !status) return;
  const channel = status.effective_channel;
  if (channel === "mock") {
    node.textContent = "本次：模拟通道 · 未调用真实模型、无费用";
    return;
  }
  if (channel === "none") {
    node.innerHTML = '本次：<span style="color:var(--amber)">没有可用通道</span>，请到设置填写模型名或密钥';
    return;
  }
  if (channel === "local") {
    node.textContent = "本次：本地 Ollama · 无费用";
    return;
  }
  const estimate = state.chat.estimate && state.chat.estimate.estimate;
  if (estimate) {
    node.innerHTML = `本次：外部 DeepSeek · 预估 ${fmtMoney(estimate.cost_cny)}（±30%）· 约 ${estimate.duration_s} 秒 <span class="tiny">（预估，调用后显示实际值）</span>`;
  } else {
    node.textContent = "本次：外部 DeepSeek · 输入问题后显示预估花费与耗时";
  }
}

function openChatContextModal(message) {
  const context = message.context_used || {};
  const modal = el("modal");
  const card = el("modalCard");
  modal.hidden = false;
  const block = (title, item) => {
    if (!item || !item.included) return `<p class="tiny">${esc(title)}：未带入</p>`;
    return `<div class="ctx-block">
      <div class="row spread"><strong>${esc(title)} v${item.version}</strong><span class="tiny">${item.chars} 字符</span></div>
      <pre class="content-pre">${esc(item.excerpt || "")}</pre>
    </div>`;
  };
  const history =
    context.history && context.history.count
      ? `<div class="ctx-block">
          <strong>历史片段 ${context.history.count} 条</strong>
          <ul class="tiny" style="margin:8px 0 0 16px">
            ${context.history.items.map((item) => `<li>${item.role === "user" ? "用户" : "助手"}：${esc(item.excerpt)}</li>`).join("")}
          </ul>
        </div>`
      : `<p class="tiny">历史片段：未带入</p>`;
  card.innerHTML = `
    <div class="modal-head">
      <h3>本次使用的上下文</h3>
      <button class="btn ghost" id="ctxClose">关闭</button>
    </div>
    <div class="modal-body">
      <p class="tiny">${esc(context.note || "")}</p>
      ${context.enabled === false ? `<div class="notice warn">上下文注入已关闭，本次没有读取画像、写作风格与历史片段。</div>` : ""}
      ${block("个人工作画像", context.profile)}
      ${block("写作风格", context.style)}
      ${history}
    </div>
    <div class="modal-foot"><button class="btn" id="ctxOk">关闭</button></div>
  `;
  const close = () => {
    modal.hidden = true;
    card.innerHTML = "";
    modal.onclick = null;
  };
  el("ctxClose").onclick = close;
  el("ctxOk").onclick = close;
  modal.onclick = (event) => {
    if (event.target === modal) close();
  };
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("路径已复制");
  } catch (err) {
    toast(`复制失败，请手动选择路径：${text}`, true);
  }
}

function openDocxModal(messageId) {
  const status = state.chat.status;
  const session = state.chat.detail ? state.chat.detail.session : null;
  if (!session) {
    toast("请先开始一段对话", true);
    return;
  }
  const modal = el("modal");
  const card = el("modalCard");
  const targets = Object.entries(status.dirs).filter(([, item]) => item.path);
  const defaultTarget = targets.some(([key]) => key === "output") ? "output" : (targets[0] || [])[0] || "";
  const options = targets
    .map(
      ([key, item]) =>
        `<option value="${key}" ${key === defaultTarget ? "selected" : ""}>${esc(item.label)}（${esc(item.path)}）</option>`,
    )
    .join("");
  modal.hidden = false;
  card.innerHTML = `
    <div class="modal-head">
      <h3>保存为 .docx</h3>
      <button class="btn ghost" id="docxClose">关闭</button>
    </div>
    <div class="modal-body">
      <p class="tiny">模型只出结构化大纲，文档由服务端渲染（标题 + 分节，按当前写作风格）；只能保存到输出目录或待办目录，覆盖同名文件前会自动备份。</p>
      ${
        targets.length
          ? `<div class="form-grid" style="margin-top:10px">
              <div class="field">
                <label>保存位置</label>
                <select id="docxTarget">${options}</select>
              </div>
              <div class="field">
                <label>文档标题</label>
                <input type="text" id="docxTitle" value="${esc(session.title || "")}" placeholder="例如：供应商年度评估方案" />
              </div>
              <div class="field">
                <label>文件名（留空自动命名）</label>
                <input type="text" id="docxFilename" placeholder="自动：YYYY-MM-DD 标题.docx" />
              </div>
            </div>
            <p class="tiny" id="docxPreview" style="margin-top:8px"></p>`
          : `<div class="notice warn">还没有可用的输出目录：请先选择工作目录，或在设置中填写输出目录 / 待办目录。</div>`
      }
      <div id="docxResult"></div>
    </div>
    <div class="modal-foot">
      <button class="btn" id="docxCancel">取消</button>
      <button class="btn primary" id="docxSave" ${targets.length ? "" : "disabled"}>保存</button>
    </div>
  `;
  const close = () => {
    modal.hidden = true;
    card.innerHTML = "";
    modal.onclick = null;
  };
  el("docxClose").onclick = close;
  el("docxCancel").onclick = close;
  modal.onclick = (event) => {
    if (event.target === modal) close();
  };
  const preview = () => {
    const node = el("docxPreview");
    const key = el("docxTarget") ? el("docxTarget").value : "";
    const dir = status.dirs[key];
    if (node) node.textContent = dir ? `将保存到：${dir.path}` : "";
  };
  if (el("docxTarget")) {
    el("docxTarget").onchange = preview;
    preview();
  }
  el("docxSave").onclick = async () => {
    const button = el("docxSave");
    button.disabled = true;
    button.textContent = "生成中…";
    try {
      const result = await api("/api/chat/docx", {
        method: "POST",
        body: {
          session_id: session.id,
          target: el("docxTarget").value,
          title: el("docxTitle").value.trim(),
          filename: el("docxFilename").value.trim(),
          message_id: messageId,
        },
      });
      const backup = result.backup
        ? `<div class="tiny" style="color:var(--amber)">已备份原文件：<span class="mono">${esc(result.backup)}</span></div>`
        : "";
      el("docxResult").innerHTML = `<div class="notice" style="margin-top:12px">
        <strong>已保存</strong>
        <div class="tiny mono" style="margin-top:4px">${esc(result.path)}</div>
        <div class="tiny">${esc(result.target_label)} · ${result.sections.length} 个分节 · ${Math.max(1, Math.round(result.bytes / 1024))} KB · ${esc(result.outline_note || "")}</div>
        ${backup}
        <div class="row" style="margin-top:8px">
          <button class="btn sm" id="docxCopy">复制路径</button>
          <button class="btn sm" id="docxOpen">打开所在位置</button>
        </div>
      </div>`;
      el("docxCopy").onclick = () => copyText(result.path);
      el("docxOpen").onclick = async () => {
        try {
          const opened = await api("/api/chat/reveal", { method: "POST", body: { path: result.path } });
          toast(opened.message, !opened.ok);
        } catch (err) {
          toast(err.message, true);
        }
      };
      button.disabled = false;
      button.textContent = "再次保存";
    } catch (err) {
      el("docxResult").innerHTML = `<div class="notice warn" style="margin-top:12px">
        <strong>保存失败</strong>
        <div>${esc(err.message)}</div>
        <div class="tiny" style="margin-top:4px">可检查目录权限、磁盘空间或目录设置后重试；对话内容不受影响。</div>
      </div>`;
      button.disabled = false;
      button.textContent = "保存";
    }
  };
}

async function runChatSelftest() {
  const btn = el("runChatSelftest");
  const out = el("chatSelftestOutput");
  btn.disabled = true;
  btn.textContent = "运行中…";
  out.innerHTML = `<p class="tiny" style="margin-top:12px">正在用临时数据库与临时目录执行用例…</p>`;
  try {
    const data = await api("/api/chat/selftest", { method: "POST" });
    const rows = data.cases
      .map(
        (item) => `<tr>
          <td>${esc(item.title)}</td>
          <td class="nowrap">${item.passed ? '<span class="badge ok">通过</span>' : '<span class="badge warn">失败</span>'}</td>
          <td class="tiny">${esc(item.detail || item.error || "")}</td>
        </tr>`,
      )
      .join("");
    out.innerHTML = `<div style="margin-top:14px">
      <div class="row spread">
        <strong>结果：${data.passed} / ${data.total} 通过 · ${data.duration_ms} ms</strong>
        <span class="badge ${data.ok ? "ok" : "warn"}">${data.ok ? "全部通过" : "存在失败"}</span>
      </div>
      <p class="tiny" style="margin:6px 0 10px">${esc(data.environment.note)}</p>
      <table>
        <thead><tr><th>用例</th><th>结果</th><th>说明</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
  } catch (err) {
    out.innerHTML = `<div class="notice warn" style="margin-top:14px">自检失败：${esc(err.message)}</div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = "运行自检";
  }
}

/* ---------- 待办（M6） ---------- */

function todoStatusBadge(item) {
  return item.status === "done"
    ? '<span class="badge mute">已办结</span>'
    : '<span class="badge ok">进行中</span>';
}

function todoDiskBadge(item) {
  return item.disk_state === "on_disk"
    ? '<span class="badge ok">已落盘</span>'
    : '<span class="badge warn">未落盘</span>';
}

function todoDocsHtml(item) {
  if (!item.doc_count) return '<span class="tiny">无产出文档</span>';
  const items = (item.doc_paths || [])
    .slice(-3)
    .map((doc) => `<div class="tiny mono">${esc(doc.path)}</div>`)
    .join("");
  const more = item.doc_count > 3 ? `<div class="tiny">… 共 ${item.doc_count} 个</div>` : "";
  return `<div>${item.doc_count} 个</div>${items}${more}`;
}

async function renderTodosPage() {
  const view = el("view");
  let data;
  let status;
  try {
    [data, status] = await Promise.all([
      api(`/api/todos?status=${state.todos.filter}&check=1&due=${state.todos.due}`),
      api("/api/todos/status"),
    ]);
  } catch (err) {
    view.innerHTML = `<div class="card">读取待办失败：${esc(err.message)}</div>`;
    return;
  }
  state.todos.data = data;
  state.todos.status = status;
  const counts = data.counts || {};
  const dirs = status.dirs || {};
  const reminders = data.reminders || { counts: { today: 0, overdue: 0 } };

  const rows = data.items.length
    ? data.items
        .map((item) => {
          const missing = item.disk_state !== "on_disk";
          const openDisabled = missing ? "disabled title=\"目录未落盘，无法打开\"" : "";
          const actions =
            item.status === "done"
              ? `<button class="btn sm" data-open="${item.id}" ${openDisabled}>打开归档位置</button>`
              : `<button class="btn sm" data-open="${item.id}" ${openDisabled}>打开位置</button>
                 <button class="btn sm primary" data-complete="${item.id}">办结</button>`;
          const mergeNote = item.merged ? `<div class="tiny">已归并 ${item.merged} 次</div>` : "";
          const doneNote =
            item.status === "done"
              ? `<div class="tiny">办结：${esc(fmtTime(item.done_at))}</div>`
              : "";
          const sessionNote = item.session_id
            ? `<div class="tiny mono">会话 ${esc(item.session_id)}</div>`
            : "";
          const missingNote = missing
            ? `<div class="tiny" style="color:var(--amber)">目录可能被移动或删除，请点「刷新」复核</div>`
            : "";
          const dueCell =
            item.status === "done"
              ? '<span class="tiny">—</span>'
              : `<div class="due-cell">
                  <input type="date" class="due-input" data-due-id="${item.id}" value="${esc(item.due_date || "")}" title="设置截止日期" />
                  ${item.due_state === "overdue" ? '<span class="badge warn">已逾期</span>' : ""}
                  ${item.due_state === "today" ? '<span class="badge ok">今天到期</span>' : ""}
                  ${item.due_state === "upcoming" ? '<span class="badge mute">未到期</span>' : ""}
                </div>`;
          return `<tr class="${item.due_state === "overdue" ? "row-overdue" : ""}">
            <td>
              <strong>${esc(item.name)}</strong>
              ${mergeNote}${doneNote}${sessionNote}
            </td>
            <td class="nowrap">${esc(item.created_date)}</td>
            <td class="nowrap">${dueCell}</td>
            <td class="nowrap">${todoStatusBadge(item)}</td>
            <td class="nowrap">${todoDiskBadge(item)}${missingNote}</td>
            <td>${item.current_path ? `<div class="tiny mono">${esc(item.current_path)}</div>` : '<span class="tiny">—</span>'}</td>
            <td>${todoDocsHtml(item)}</td>
            <td class="nowrap">${actions}</td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="8"><div class="empty">还没有待办。点右上角「新建待办」直接创建，或在「对话」页对助手回复点「建为待办」。</div></td></tr>`;

  const missingNotice = counts.missing
    ? `<div class="notice warn" style="margin:0 0 14px">有 ${counts.missing} 条待办在磁盘上已找不到对应目录（disk_state=未落盘）。这不影响数据记录，但归档前需要先在磁盘上恢复目录。</div>`
    : "";
  const archiveHint = dirs.completed && dirs.completed.exists === false
    ? `<div class="tiny" style="color:var(--amber)">「已完成」目录当前不存在，首次办结时会自动创建。</div>`
    : "";
  const reminderBanner =
    reminders.counts.today || reminders.counts.overdue
      ? `<div class="notice reminder-banner">
          <strong>提醒</strong>
          ${reminders.counts.overdue ? `<button class="due-chip warn" type="button" data-due-filter="overdue">已逾期 ${reminders.counts.overdue}</button>` : ""}
          ${reminders.counts.today ? `<button class="due-chip ok" type="button" data-due-filter="today">今天到期 ${reminders.counts.today}</button>` : ""}
          <span class="tiny">只在应用内提示，不发系统通知。</span>
        </div>`
      : "";

  view.innerHTML = `
    <div class="grid">
      <div class="stat"><div class="label">待办总数</div><div class="value">${counts.total || 0}</div></div>
      <div class="stat"><div class="label">进行中</div><div class="value">${counts.active || 0}</div></div>
      <div class="stat"><div class="label">已办结</div><div class="value">${counts.done || 0}</div></div>
      <div class="stat"><div class="label">未落盘</div><div class="value">${counts.missing || 0}</div></div>
    </div>

    <div class="card">
      <div class="row spread">
        <div class="row">
          <label class="tiny" for="todoFilter">状态筛选</label>
          <select id="todoFilter" style="border:1px solid var(--line);border-radius:8px;padding:6px 10px;font-family:inherit;font-size:13px;background:#fcfcfd">
            <option value="all" ${state.todos.filter === "all" ? "selected" : ""}>全部</option>
            <option value="active" ${state.todos.filter === "active" ? "selected" : ""}>进行中</option>
            <option value="done" ${state.todos.filter === "done" ? "selected" : ""}>已办结</option>
          </select>
          <label class="tiny" for="todoDueFilter">提醒筛选</label>
          <select id="todoDueFilter" style="border:1px solid var(--line);border-radius:8px;padding:6px 10px;font-family:inherit;font-size:13px;background:#fcfcfd">
            <option value="all" ${state.todos.due === "all" ? "selected" : ""}>全部</option>
            <option value="today" ${state.todos.due === "today" ? "selected" : ""}>今天到期</option>
            <option value="overdue" ${state.todos.due === "overdue" ? "selected" : ""}>已逾期</option>
          </select>
          <button class="btn" id="todoRefresh">刷新并检查磁盘</button>
          <button class="btn primary" id="todoNew">新建待办</button>
        </div>
        <div class="tiny right">
          <div>待办目录：${esc(dirs.todo && dirs.todo.path ? dirs.todo.path : "未设置")}${dirs.todo && dirs.todo.exists === false ? "（不存在）" : ""}</div>
          <div>已完成：${esc(dirs.completed && dirs.completed.path ? dirs.completed.path : "未设置")}${dirs.completed && dirs.completed.exists === false ? "（不存在）" : ""}</div>
        </div>
      </div>
      ${reminderBanner}
      ${archiveHint}
      ${missingNotice}
      <table>
        <thead><tr><th>名称</th><th>成立日期</th><th>截止</th><th>状态</th><th>落盘</th><th>所在目录</th><th>产出文档</th><th>操作</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
      <p class="tiny" style="margin:12px 0 0">状态只有「进行中 / 已办结」，未落盘是独立字段、不参与状态筛选。截止日期可留空，也可以直接在表格里改；提醒只在应用内展示。办结必须由你手动确认，系统不自动置为已办结。</p>
    </div>

    <div class="card">
      <div class="row spread">
        <div>
          <h2>待办闭环自检</h2>
          <p class="hint mb0">用临时数据库与临时目录验证建夹命名、同名归并、文档入袋、磁盘一致性、手动办结归档与撤销前 hash 校验，不改动你的真实待办。</p>
        </div>
        <button class="btn" id="runTodoSelftest">运行自检</button>
      </div>
      <div id="todoSelftestOutput"></div>
    </div>
  `;

  el("todoFilter").onchange = (event) => {
    state.todos.filter = event.target.value;
    renderTodosPage();
  };
  el("todoDueFilter").onchange = (event) => {
    state.todos.due = event.target.value;
    renderTodosPage();
  };
  view.querySelectorAll("[data-due-filter]").forEach((btn) => {
    btn.onclick = () => {
      state.todos.due = btn.dataset.dueFilter;
      state.todos.filter = "active";
      renderTodosPage();
    };
  });
  view.querySelectorAll("[data-due-id]").forEach((input) => {
    input.onchange = async () => {
      const todoId = input.dataset.dueId;
      input.disabled = true;
      try {
        const result = await api(`/api/todos/${todoId}`, {
          method: "PATCH",
          body: { due_date: input.value || null },
        });
        const dueState = result.todo.due_state;
        toast(
          dueState === "today"
            ? "已设置截止日期：今天到期"
            : dueState === "overdue"
              ? "已设置截止日期：已逾期"
              : dueState === "upcoming"
                ? `已设置截止日期：${result.todo.due_date}`
                : "已清空截止日期",
        );
        await renderTodosPage();
      } catch (err) {
        toast(err.message, true);
        input.disabled = false;
      }
    };
  });
  el("todoRefresh").onclick = () => renderTodosPage();
  el("todoNew").onclick = () => openNewTodoModal();
  view.querySelectorAll("[data-open]").forEach((btn) => {
    btn.onclick = async () => {
      try {
        const opened = await api(`/api/todos/${btn.dataset.open}/reveal`, { method: "POST", body: {} });
        toast(opened.message, !opened.ok);
      } catch (err) {
        toast(err.message, true);
      }
    };
  });
  view.querySelectorAll("[data-complete]").forEach((btn) => {
    btn.onclick = () => openCompleteModal(Number(btn.dataset.complete));
  });
  el("runTodoSelftest").onclick = runTodoSelftest;
}

function openCompleteModal(todoId) {
  const modal = el("modal");
  const card = el("modalCard");
  card.innerHTML = `<div class="modal-body"><p class="tiny">正在读取待归档内容…</p></div>`;
  modal.hidden = false;
  const close = () => {
    modal.hidden = true;
    card.innerHTML = "";
    modal.onclick = null;
  };
  modal.onclick = (event) => {
    if (event.target === modal) close();
  };
  api(`/api/todos/${todoId}/complete`, { method: "POST", body: { confirm: false } })
    .then((preview) => {
      const p = preview.preview;
      const files = p.files.length
        ? `<ul class="tiny" style="margin:6px 0 0;padding-left:18px;max-height:160px;overflow:auto">${p.files
            .map((name) => `<li class="mono">${esc(name)}</li>`)
            .join("")}</ul>`
        : `<p class="tiny" style="margin:6px 0 0">该文件夹当前为空（无产出文档）。</p>`;
      const more = p.file_count > p.files.length ? `<div class="tiny">… 还有 ${p.file_count - p.files.length} 个文件</div>` : "";
      const autoCreate = p.archive_exists ? "" : `<div class="tiny" style="color:var(--amber)">「已完成」目录尚不存在，将自动创建。</div>`;
      const conflict = p.conflict
        ? `<div class="tiny" style="color:var(--amber)">归档目录已有同名文件夹，本次会自动加序号以避免覆盖。</div>`
        : "";
      card.innerHTML = `
        <div class="modal-head">
          <h3>办结并归档</h3>
          <button class="btn ghost" id="completeClose">关闭</button>
        </div>
        <div class="modal-body">
          <div class="notice warn" style="margin-top:0">
            <strong>这是二次确认</strong>
            <div class="tiny" style="margin-top:4px">办结后整个待办文件夹会移动到「已完成」，原位置不再保留；系统不会自动办结，必须由你确认。</div>
          </div>
          <div class="field" style="margin-top:12px">
            <label>源路径</label>
            <div class="tiny mono">${esc(p.from)}</div>
          </div>
          <div class="field" style="margin-top:8px">
            <label>归档到</label>
            <div class="tiny mono">${esc(p.to)}</div>
          </div>
          <div style="margin-top:10px"><strong style="font-size:13px">将移动 ${p.file_count} 个文件</strong>${files}${more}</div>
          ${autoCreate}${conflict}
        </div>
        <div class="modal-foot">
          <button class="btn" id="completeCancel">取消</button>
          <button class="btn primary" id="completeConfirm">确认办结并归档</button>
        </div>
      `;
      el("completeClose").onclick = close;
      el("completeCancel").onclick = close;
      el("completeConfirm").onclick = async () => {
        const button = el("completeConfirm");
        button.disabled = true;
        button.textContent = "归档中…";
        try {
          const result = await api(`/api/todos/${todoId}/complete`, {
            method: "POST",
            body: { confirm: true },
          });
          toast(result.message);
          close();
          await renderTodosPage();
        } catch (err) {
          toast(err.message, true);
          button.disabled = false;
          button.textContent = "确认办结并归档";
        }
      };
    })
    .catch((err) => {
      toast(err.message, true);
      close();
    });
}

function openCreateTodoModal(messageId) {
  const detail = state.chat.detail;
  if (!detail) {
    toast("请先开始一段对话", true);
    return;
  }
  const session = detail.session;
  const message = (detail.messages || []).find((item) => item.id === messageId);
  const attachable = Boolean(message);
  const defaultName = (session.title || "").trim() || "新待办";
  const modal = el("modal");
  const card = el("modalCard");
  modal.hidden = false;
  card.innerHTML = `
    <div class="modal-head">
      <h3>建为待办</h3>
      <button class="btn ghost" id="todoClose">关闭</button>
    </div>
    <div class="modal-body">
      <p class="tiny">系统会在待办目录下新建「YYYY-MM-DD 事项名」文件夹；同名待办复用同一目录并提示已归并，v1 不支持改名。</p>
      <div class="form-grid" style="margin-top:10px">
        <div class="field">
          <label>待办名称</label>
          <input type="text" id="todoName" value="${esc(defaultName)}" placeholder="例如：供应商年度评估" />
          <div class="desc">非法字符 \\ / : * ? " &lt; &gt; | 会替换为 _；超过 60 字符会截断</div>
        </div>
        <div class="field">
          <label>截止日期（可选）</label>
          <input type="date" id="todoDue" />
          <div class="desc">设置后会在首页与待办页标出今天到期 / 已逾期</div>
        </div>
        <div class="field">
          <label>产出文档</label>
          <label class="check" style="margin-top:2px">
            <input type="checkbox" id="todoAttach" ${attachable ? "checked" : "disabled"} />
            <span class="txt"><strong>把本条回复生成 .docx 放入待办文件夹</strong><span>可选；不勾选只建待办，不会生成空文档</span></span>
          </label>
          ${attachable ? "" : '<div class="tiny" style="color:var(--amber);margin-top:6px">没找到这条回复，本次只建待办，不生成文档。</div>'}
        </div>
      </div>
      <div id="todoCreateResult"></div>
    </div>
    <div class="modal-foot">
      <button class="btn" id="todoCancel">取消</button>
      <button class="btn primary" id="todoSave">创建待办</button>
    </div>
  `;
  const close = () => {
    modal.hidden = true;
    card.innerHTML = "";
    modal.onclick = null;
  };
  el("todoClose").onclick = close;
  el("todoCancel").onclick = close;
  modal.onclick = (event) => {
    if (event.target === modal) close();
  };
  el("todoSave").onclick = async () => {
    const button = el("todoSave");
    const name = el("todoName").value.trim();
    if (!name) {
      toast("请填写待办名称", true);
      return;
    }
    button.disabled = true;
    button.textContent = "创建中…";
    try {
      const result = await api("/api/todos", {
        method: "POST",
        body: {
          name,
          session_id: session.id,
          message_id: message ? message.id : null,
          attach_doc: attachable && el("todoAttach").checked,
          due_date: el("todoDue").value || null,
        },
      });
      const todo = result.todo;
      const warnings = [];
      if (result.truncated) warnings.push(`名称超过 60 字符，已截断为：${todo.name}`);
      (result.warnings || []).forEach((item) => warnings.push(item));
      const warnHtml = warnings.length
        ? `<div class="notice warn" style="margin-top:10px">${warnings.map((item) => `<div class="tiny">${esc(item)}</div>`).join("")}</div>`
        : "";
      const docHtml = result.document
        ? `<div class="field" style="margin-top:10px"><label>产出文档</label><div class="tiny mono">${esc(result.document.path)}</div></div>`
        : "";
      el("todoCreateResult").innerHTML = `
        <div class="notice" style="margin-top:12px">
          <strong>${esc(result.message)}</strong>
          <div class="tiny" style="margin-top:4px">${esc(todo.status_label)} · ${esc(todo.disk_label)}</div>
          <div class="tiny mono" style="margin-top:4px">${esc(todo.dir_path || "未落盘")}</div>
          ${docHtml}
          <div class="row" style="margin-top:8px">
            <button class="btn sm" id="todoOpen" ${todo.disk_state === "on_disk" ? "" : "disabled"}>打开所在位置</button>
            <button class="btn sm" id="todoGoList">去待办页</button>
          </div>
        </div>
        ${warnHtml}
      `;
      el("todoOpen").onclick = async () => {
        try {
          const opened = await api(`/api/todos/${todo.id}/reveal`, { method: "POST", body: {} });
          toast(opened.message, !opened.ok);
        } catch (err) {
          toast(err.message, true);
        }
      };
      el("todoGoList").onclick = () => {
        close();
        location.hash = "#/todos";
      };
      button.disabled = false;
      button.textContent = "再次创建";
    } catch (err) {
      el("todoCreateResult").innerHTML = `<div class="notice warn" style="margin-top:12px"><strong>创建失败</strong><div>${esc(err.message)}</div><div class="tiny" style="margin-top:4px">可检查待办目录权限或设置后重试；对话内容不受影响。</div></div>`;
      button.disabled = false;
      button.textContent = "创建待办";
    }
  };
}

async function openNewTodoModal(onCreated) {
  const modal = el("modal");
  const card = el("modalCard");
  modal.hidden = false;
  card.innerHTML = `
    <div class="modal-head">
      <h3>新建待办</h3>
      <button class="btn ghost" id="newTodoClose">关闭</button>
    </div>
    <div class="modal-body">
      <p class="tiny">系统会在待办目录下新建「YYYY-MM-DD 事项名」文件夹；产出文档是可选项，不选就不生成，也不会建空文档。</p>
      <div class="form-grid" style="margin-top:10px">
        <div class="field">
          <label>待办名称</label>
          <input type="text" id="newTodoName" placeholder="例如：供应商年度评估" />
          <div class="desc">非法字符 \\ / : * ? " &lt; &gt; | 会替换为 _；超过 60 字符会截断</div>
        </div>
        <div class="field">
          <label>截止日期（可选）</label>
          <input type="date" id="newTodoDue" />
          <div class="desc">设置后首页与待办页会标出今天到期 / 已逾期，只在应用内提示</div>
        </div>
        <div class="field">
          <label>关联会话（可选）</label>
          <select id="newTodoSession"><option value="">不关联会话</option></select>
          <div class="desc">关联后可以把该会话最近一条回复生成 .docx 放进待办文件夹</div>
        </div>
        <div class="field">
          <label>产出文档</label>
          <label class="check" style="margin-top:2px">
            <input type="checkbox" id="newTodoAttach" disabled />
            <span class="txt"><strong>生成 .docx 放入待办文件夹</strong><span>需先选择关联会话；没有可导出回复时会提示原因</span></span>
          </label>
        </div>
      </div>
      <div id="newTodoResult"></div>
    </div>
    <div class="modal-foot">
      <button class="btn" id="newTodoCancel">取消</button>
      <button class="btn primary" id="newTodoSave">创建待办</button>
    </div>
  `;
  const close = () => {
    modal.hidden = true;
    card.innerHTML = "";
    modal.onclick = null;
  };
  el("newTodoClose").onclick = close;
  el("newTodoCancel").onclick = close;
  modal.onclick = (event) => {
    if (event.target === modal) close();
  };
  el("newTodoSession").onchange = (event) => {
    const attach = el("newTodoAttach");
    attach.disabled = !event.target.value;
    if (!event.target.value) attach.checked = false;
  };
  try {
    const data = await api("/api/chat/sessions?limit=20");
    const select = el("newTodoSession");
    (data.items || []).forEach((session) => {
      const option = document.createElement("option");
      option.value = session.id;
      option.textContent = `${session.title || "未命名会话"} · ${session.message_count} 条`;
      select.appendChild(option);
    });
  } catch (err) {
    // 会话列表读取失败不影响只建待办，界面保持「不关联会话」
  }
  el("newTodoSave").onclick = async () => {
    const button = el("newTodoSave");
    const name = el("newTodoName").value.trim();
    if (!name) {
      toast("请填写待办名称", true);
      return;
    }
    const sessionId = el("newTodoSession").value;
    button.disabled = true;
    button.textContent = "创建中…";
    try {
      const result = await api("/api/todos", {
        method: "POST",
        body: {
          name,
          session_id: sessionId || null,
          attach_doc: Boolean(sessionId) && el("newTodoAttach").checked,
          due_date: el("newTodoDue").value || null,
        },
      });
      const todo = result.todo;
      const warnings = [];
      (result.warnings || []).forEach((item) => warnings.push(item));
      const warnHtml = warnings.length
        ? `<div class="notice warn" style="margin-top:10px">${warnings.map((item) => `<div class="tiny">${esc(item)}</div>`).join("")}</div>`
        : "";
      const docHtml = result.document
        ? `<div class="field" style="margin-top:10px"><label>产出文档</label><div class="tiny mono">${esc(result.document.path)}</div></div>`
        : "";
      el("newTodoResult").innerHTML = `
        <div class="notice" style="margin-top:12px">
          <strong>${esc(result.message)}</strong>
          <div class="tiny" style="margin-top:4px">${esc(todo.status_label)} · ${esc(todo.disk_label)}</div>
          <div class="tiny mono" style="margin-top:4px">${esc(todo.dir_path || "未落盘")}</div>
          ${docHtml}
          <div class="row" style="margin-top:8px">
            <button class="btn sm" id="newTodoDone">${typeof onCreated === "function" ? "完成" : "关闭并查看列表"}</button>
          </div>
        </div>
        ${warnHtml}
      `;
      el("newTodoDone").onclick = close;
      // 建完后立即刷新来源页（首页或待办页），保证两处都能马上看到
      if (typeof onCreated === "function") {
        await onCreated();
      } else {
        await renderTodosPage();
      }
      button.disabled = false;
      button.textContent = "再次创建";
    } catch (err) {
      el("newTodoResult").innerHTML = `<div class="notice warn" style="margin-top:12px"><strong>创建失败</strong><div>${esc(err.message)}</div><div class="tiny" style="margin-top:4px">可检查是否已设置工作目录、待办目录权限是否可写，然后重试。</div></div>`;
      button.disabled = false;
      button.textContent = "创建待办";
    }
  };
}

async function runTodoSelftest() {
  const btn = el("runTodoSelftest");
  const out = el("todoSelftestOutput");
  btn.disabled = true;
  btn.textContent = "运行中…";
  out.innerHTML = `<p class="tiny" style="margin-top:12px">正在用临时数据库与临时目录执行用例…</p>`;
  try {
    const data = await api("/api/todos/selftest", { method: "POST" });
    const rows = data.cases
      .map(
        (item) => `<tr>
          <td>${esc(item.title)}</td>
          <td class="nowrap">${item.passed ? '<span class="badge ok">通过</span>' : '<span class="badge warn">失败</span>'}</td>
          <td class="tiny">${esc(item.detail || item.error || "")}</td>
        </tr>`,
      )
      .join("");
    out.innerHTML = `<div style="margin-top:14px">
      <div class="row spread">
        <strong>结果：${data.passed} / ${data.total} 通过 · ${data.duration_ms} ms</strong>
        <span class="badge ${data.ok ? "ok" : "warn"}">${data.ok ? "全部通过" : "存在失败"}</span>
      </div>
      <p class="tiny" style="margin:6px 0 10px">${esc(data.environment.note)}</p>
      <table>
        <thead><tr><th>用例</th><th>结果</th><th>说明</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
  } catch (err) {
    out.innerHTML = `<div class="notice warn" style="margin-top:14px">自检失败：${esc(err.message)}</div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = "运行自检";
  }
}

/* ---------- 设置 ---------- */

/* ---------- 每日情报（M7） ---------- */

const INTEL_TIER_BADGE = {
  1: '<span class="badge ok">一档</span>',
  2: '<span class="badge mute">二档</span>',
  3: '<span class="badge warn">三档</span>',
};

const INTEL_TOPIC_BADGE = {
  energy_policy: '<span class="badge ok">能源政策</span>',
  energy_company: '<span class="badge mute">能源企业</span>',
  finance: '<span class="badge mute">财经</span>',
};

async function refreshIntel({ silent = true } = {}) {
  try {
    const data = await api("/api/intel/today");
    state.intel.data = data;
    renderIntelTab();
    if (state.intel.open) renderIntelDrawer();
    return data;
  } catch (err) {
    if (!silent) toast(err.message, true);
    return null;
  }
}

function renderIntelTab() {
  const tab = el("intelTab");
  if (!tab) return;
  const data = state.intel.data;
  tab.hidden = false;
  const unread = data ? Number(data.unread) || 0 : 0;
  ["intelBadge", "intelTopBadge"].forEach((id) => {
    const badge = el(id);
    if (!badge) return;
    badge.textContent = unread ? String(unread) : "";
    badge.hidden = !unread;
  });
  tab.classList.toggle("warn", !!(data && !data.network_enabled));
  tab.title = data ? data.notice || "查看今日情报" : "查看今日情报";
  if (state.intel.open) tab.hidden = true;
}

function intelMetaText(data) {
  if (!data) return "读取中…";
  if (data.batch) {
    const batch = data.batch;
    const when = batch.is_catchup ? "补跑" : batch.trigger_label || "定时触发";
    return `${when} · 生成于 ${fmtTime(batch.generated_at || batch.finished_at)} · ${data.items.length} 条`;
  }
  if (!data.network_enabled) return "联网已关闭，今日不会生成";
  const fetchTime = data.fetch_time || "08:20";
  return `每日 ${fetchTime} 抓取 · ${data.scheduled_time || "08:30"} 生成 · ${data.sources.ready} 个来源已配置`;
}

function intelItemHtml(item, expanded = false) {
  const tags = (item.source_tags || []).filter(Boolean).map((tag) => `<span class="badge warn">${esc(tag)}</span>`).join("");
  const links = (item.links || [])
    .map(
      (link) =>
        `<a class="intel-link" href="${esc(link.url)}" target="_blank" rel="noopener noreferrer">${esc(link.source_name)}${
          link.column ? `·${esc(link.column)}` : ""
        }（${esc(link.tier_label)}）</a>`,
    )
    .join("");
  return `<details class="intel-item" ${expanded ? "open" : ""}>
    <summary>
      <div class="intel-title">${esc(item.title)}</div>
      <div class="intel-meta">
        ${INTEL_TOPIC_BADGE[item.topic] || ""}${INTEL_TIER_BADGE[item.source_tier] || ""}${tags}
        <span class="tiny">来源：${esc(item.source_name)}</span>
      </div>
    </summary>
    <div class="intel-body">
      <div><div class="tiny">提炼要点</div><div>${esc(item.points)}</div></div>
      <div><div class="tiny">对用户意味着什么</div><div>${esc(item.advice)}</div></div>
      <div><div class="tiny">原文链接</div>${links || '<span class="tiny">—</span>'}</div>
      <div class="tiny">抓取时间：${esc(fmtTime(item.fetched_at))}</div>
      <button class="btn sm" data-withdraw-intel="${item.id}">从本地撤下</button>
    </div>
  </details>`;
}

function intelItemsHtml(data, expanded = false) {
  if (!data) return "";
  const parts = [];
  if (!data.network_enabled) {
    parts.push('<div class="notice warn" style="margin:0">联网总开关已关闭：不会抓取外部来源，也不会发起外部模型调用。</div>');
  }
  if (data.batch && data.batch.sources_failed) {
    parts.push(
      `<div class="notice warn" style="margin:0">本次有 ${data.batch.sources_failed} 个来源未取到：${esc(data.batch.failure_note || "原因见操作日志")}</div>`,
    );
  }
  if (!data.items.length) {
    parts.push(
      `<div class="intel-empty"><strong>今日无值得关注的信息</strong><div class="tiny" style="margin-top:6px">${
        data.batch ? "本次没有取到有效条目，不生成空条目、不编造内容。" : esc(data.notice || "")
      }</div></div>`,
    );
  } else {
    parts.push(data.items.map((item) => intelItemHtml(item, expanded)).join(""));
  }
  if (data.sources.pending) {
    parts.push(
      `<div class="tiny">${data.sources.pending} 个来源待配置：<a href="#/settings">到设置页补全栏目 URL</a>（三档默认可为空）</div>`,
    );
  }
  return parts.join("");
}

function renderIntelDrawer() {
  const data = state.intel.data;
  const sub = el("intelDrawerSub");
  const body = el("intelBody");
  if (!body) return;
  if (sub) sub.textContent = intelMetaText(data);
  if (!data) {
    body.innerHTML = `<div class="intel-empty">读取中…</div>`;
    return;
  }
  const modelNote = data.batch
    ? `<div class="tiny">提炼：${esc(data.batch.model_label || "—")}${
        data.batch.model_note ? ` · ${esc(data.batch.model_note)}` : ""
      }</div>`
    : "";
  body.innerHTML = `
    ${modelNote}
    ${intelItemsHtml(data, false)}
    <div class="row" style="margin-top:6px">
      <button class="btn sm" id="intelRefresh">刷新</button>
      <a class="btn sm" href="#/intel">说明与来源</a>
    </div>
  `;
  el("intelRefresh").onclick = async () => {
    await refreshIntel();
    toast("已刷新（只读当日批次，不重复消耗模型调用）");
  };
  bindIntelWithdrawButtons();
}

async function openIntelDrawer() {
  state.intel.open = true;
  el("intelDrawer").hidden = false;
  el("intelTab").hidden = true;
  await refreshIntel();
  await markIntelSeen();
}

function closeIntelDrawer() {
  state.intel.open = false;
  el("intelDrawer").hidden = true;
  renderIntelTab();
  if (state.intel.data) el("intelTab").hidden = false;
}

async function markIntelSeen() {
  const data = state.intel.data;
  if (!data || !data.unread) return;
  try {
    const result = await api("/api/intel/seen", { method: "POST", body: {} });
    state.intel.data = result.today;
    renderIntelTab();
    if (state.intel.open) renderIntelDrawer();
  } catch (err) {
    /* 已读标记失败不影响阅读 */
  }
}

function bindIntelWithdrawButtons() {
  document.querySelectorAll("[data-withdraw-intel]").forEach((btn) => {
    btn.onclick = async (event) => {
      event.preventDefault();
      if (!window.confirm("确认从本地展示撤下这条情报？只撤下本地展示，不撤销已经发生的抓取。")) return;
      btn.disabled = true;
      try {
        const result = await api(`/api/intel/items/${btn.dataset.withdrawIntel}/withdraw`, {
          method: "POST",
          body: {},
        });
        toast(result.message);
        await refreshIntel();
        if (currentPage() === "intel") await renderIntelPage();
      } catch (err) {
        toast(err.message, true);
        btn.disabled = false;
      }
    };
  });
}

async function renderIntelPage() {
  const view = el("view");
  let data;
  try {
    data = await api("/api/intel/today");
  } catch (err) {
    view.innerHTML = `<div class="card">读取情报失败：${esc(err.message)}</div>`;
    return;
  }
  state.intel.data = data;
  renderIntelTab();
  const batch = data.batch;
  const sourceRows = (data.sources.items || [])
    .map((item) => {
      const badge =
        item.state === "ready"
          ? '<span class="badge ok">已配置</span>'
          : item.state === "pending"
            ? '<span class="badge warn">待配置</span>'
            : item.state === "invalid"
              ? '<span class="badge warn">URL 无效</span>'
              : '<span class="badge mute">未启用</span>';
      return `<tr>
        <td class="nowrap">${esc(item.tier_label)}</td>
        <td class="nowrap">${esc(item.topic_label || "财经")}</td>
        <td>${esc(item.site)}</td>
        <td>${esc(item.column || "—")}</td>
        <td>${item.url ? `<span class="tiny mono">${esc(item.url)}</span>` : '<span class="tiny">—（待配置）</span>'}</td>
        <td class="nowrap">${esc(item.fetch.toUpperCase())}</td>
        <td class="nowrap">${badge}</td>
      </tr>`;
    })
    .join("");

  const batchCard = batch
    ? `<div class="card">
        <div class="row spread">
          <div>
            <h2>今日批次</h2>
            <p class="hint mb0">${esc(intelMetaText(data))}</p>
          </div>
          <span class="badge ${batch.status === "ok" ? "ok" : "warn"}">${esc(batch.status_label)}</span>
        </div>
        <div class="grid" style="margin-top:12px">
          <div class="stat"><div class="label">条目数</div><div class="value">${batch.item_count}</div></div>
          <div class="stat"><div class="label">候选 / 合并</div><div class="value">${batch.candidates} / ${batch.merged}</div></div>
          <div class="stat"><div class="label">来源成功 / 失败</div><div class="value">${batch.sources_ok} / ${batch.sources_failed}</div></div>
          <div class="stat"><div class="label">触发方式</div><div class="value">${esc(batch.trigger_label)}${batch.is_catchup ? "（补跑）" : ""}</div></div>
        </div>
        <p class="tiny" style="margin:10px 0 0">提炼：${esc(batch.model_label || "—")}${batch.model_note ? ` · ${esc(batch.model_note)}` : ""}</p>
        ${
          data.model && (data.model.estimate_cny || data.model.cost_cny || data.model.input_tokens)
            ? `<p class="tiny" style="margin:4px 0 0">费用：调用前预估 ¥${Number(data.model.estimate_cny || 0).toFixed(4)} · 实际 ¥${Number(data.model.cost_cny || 0).toFixed(4)} · 输入 ${data.model.input_tokens} / 输出 ${data.model.output_tokens} tokens${data.model.duration_ms ? ` · 耗时 ${(data.model.duration_ms / 1000).toFixed(1)}s` : ""}</p>`
            : ""
        }
        ${batch.failure_note ? `<div class="notice warn" style="margin-top:8px">部分来源未取到：${esc(batch.failure_note)}</div>` : ""}
      </div>`
    : "";

  view.innerHTML = `
    <div class="grid">
      <div class="stat"><div class="label">今日情报</div><div class="value">${data.items.length} 条</div></div>
      <div class="stat"><div class="label">已配置来源</div><div class="value">${data.sources.ready} / ${data.sources.total}</div></div>
      <div class="stat"><div class="label">待配置来源</div><div class="value">${data.sources.pending}</div></div>
      <div class="stat"><div class="label">未读</div><div class="value">${data.unread}</div></div>
    </div>

    <div class="card">
      <div class="row spread">
        <div>
          <h2>今日情报栏</h2>
          <p class="hint mb0">${esc(data.notice)}</p>
        </div>
        <div class="row">
          <button class="btn" id="intelOpen">展开右侧情报栏</button>
          <button class="btn" id="intelTick">按当前时间重新判定</button>
          <button class="btn" id="intelRefreshPage">刷新</button>
        </div>
      </div>
      <div style="margin-top:12px">${intelItemsHtml(data, true)}</div>
    </div>

    ${batchCard}

    <div class="card">
      <div class="row spread">
        <div>
          <h2>情报来源</h2>
          <p class="hint mb0">档位与主题由来源配置直接赋值，模型不参与判断。默认 14 条来源，只做财经 + 能源：能源政策（国家能源局、发改委）与企业动态优先，财经作为补充；抓取时按条目日期过滤旧稿，并用主题关键词做兜底过滤，选题、合并、提炼与建议由模型层完成。</p>
        </div>
        <a class="btn" href="#/settings">编辑来源</a>
      </div>
      <table style="margin-top:12px">
        <thead><tr><th>档位</th><th>主题</th><th>站点</th><th>栏目</th><th>URL</th><th>抓取</th><th>状态</th></tr></thead>
        <tbody>${sourceRows || '<tr><td colspan="7"><div class="empty">还没有配置来源</div></td></tr>'}</tbody>
      </table>
    </div>

    <div class="card">
      <h2>边界说明</h2>
      <p class="hint">v1 只展示当日情报，不提供历史回看入口；本地库保留最近 30 天用于跨天去重与排障，30 天后自动清理。每日 08:20 抓取、08:30 生成。关闭联网总开关后不抓取、不调用任何模型。情报提炼按重任务路由：默认 DeepSeek，不可用降级 Ollama，两者都不可用才回退本地规则并在批次里标注降级原因。</p>
    </div>

    <div class="card">
      <div class="row spread">
        <div>
          <h2>每日情报自检</h2>
          <p class="hint mb0">用临时数据库与注入的本地抓取器/模型替身验证触发、补跑、档位、合并、失败明示与留存，不访问互联网。</p>
        </div>
        <button class="btn" id="runIntelSelftest">运行自检</button>
      </div>
      <div id="intelSelftestOutput"></div>
    </div>
  `;

  el("intelOpen").onclick = openIntelDrawer;
  el("intelRefreshPage").onclick = async () => {
    await refreshIntel();
    await renderIntelPage();
  };
  el("intelTick").onclick = async () => {
    const btn = el("intelTick");
    btn.disabled = true;
    btn.textContent = "判定中…";
    try {
      const result = await api("/api/intel/tick", { method: "POST", body: {} });
      toast(result.result.message || "已重新判定");
      await refreshIntel();
      await renderIntelPage();
    } catch (err) {
      toast(err.message, true);
      btn.disabled = false;
      btn.textContent = "按当前时间重新判定";
    }
  };
  el("runIntelSelftest").onclick = runIntelSelftest;
  bindIntelWithdrawButtons();
  await markIntelSeen();
}

async function runIntelSelftest() {
  const btn = el("runIntelSelftest");
  const out = el("intelSelftestOutput");
  btn.disabled = true;
  btn.textContent = "运行中…";
  out.innerHTML = `<p class="tiny" style="margin-top:12px">正在用临时数据库与本地替身执行用例…</p>`;
  try {
    const data = await api("/api/intel/selftest", { method: "POST" });
    const rows = data.cases
      .map(
        (item) => `<tr>
          <td>${esc(item.title)}</td>
          <td class="nowrap">${item.passed ? '<span class="badge ok">通过</span>' : '<span class="badge warn">失败</span>'}</td>
          <td class="tiny">${esc(item.detail || item.error || "")}</td>
        </tr>`,
      )
      .join("");
    out.innerHTML = `<div style="margin-top:14px">
      <div class="row spread">
        <strong>结果：${data.passed} / ${data.total} 通过 · ${data.duration_ms} ms</strong>
        <span class="badge ${data.ok ? "ok" : "warn"}">${data.ok ? "全部通过" : "存在失败"}</span>
      </div>
      <p class="tiny" style="margin:6px 0 10px">${esc(data.environment.note)}</p>
      <table>
        <thead><tr><th>用例</th><th>结果</th><th>说明</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
  } catch (err) {
    out.innerHTML = `<div class="notice warn" style="margin-top:14px">自检失败：${esc(err.message)}</div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = "运行自检";
  }
}

/* ---------- 收尾简报 ---------- */

async function renderBriefPage() {
  const view = el("view");
  view.innerHTML = `<div class="card"><p class="tiny">正在汇总今天的本机数据…</p></div>`;
  let data;
  try {
    data = await api("/api/brief/today");
  } catch (err) {
    view.innerHTML = `<div class="card"><h2>简报读取失败</h2><p class="hint mb0">${esc(err.message)}</p>
      <div class="row" style="margin-top:12px"><button class="btn" id="briefRetry">重试</button></div></div>`;
    if (el("briefRetry")) el("briefRetry").onclick = () => renderBriefPage();
    return;
  }
  state.brief = data;
  el("pageActions").innerHTML = `<button class="btn primary" id="briefExport">导出 .docx</button>`;

  const counts = data.counts || {};
  const stats = [
    ["新增待办", counts.new_todos || 0],
    ["办结待办", counts.done_todos || 0],
    ["生成文档", counts.documents || 0],
    ["情报要点", counts.intel || 0],
  ]
    .map(([label, value]) => `<div class="stat"><div class="label">${label}</div><div class="value">${value}</div></div>`)
    .join("");

  view.innerHTML = `
    <div class="card">
      <div class="row spread">
        <div>
          <h2>${esc(data.title)}</h2>
          <p class="hint mb0">生成于 ${esc(fmtTime(data.generated_at))} · ${esc(data.note)}</p>
        </div>
        <button class="btn primary" id="briefExportInline">导出 .docx</button>
      </div>
      <div class="grid" style="margin-top:14px">${stats}</div>
      ${data.has_data ? "" : `<div class="notice" style="margin-bottom:0">今天还没有可汇总的数据。新增待办、生成文档或等情报产出后再来看，也可以直接导出一份写清「今天没有…」的简报。</div>`}
      <div id="briefExportResult"></div>
    </div>
    ${data.sections.map(briefSectionHtml).join("")}
    <div class="card">
      <h2>数据来源与口径</h2>
      <ul class="tiny" style="margin:8px 0 0">
        ${(data.sources || []).map((item) => `<li>${esc(item)}</li>`).join("")}
      </ul>
      <p class="tiny" style="margin:10px 0 0">按本机日期 ${esc(data.date)} 统计；只读本地数据库与文档记录，不联网、不调用模型；导出文件只写输出目录，可在「操作日志」撤销。</p>
    </div>
    <div class="card">
      <div class="row spread">
        <div>
          <h2>简报自检</h2>
          <p class="hint mb0">用临时数据库与临时输出目录验证四段汇总口径、空数据如实说明、导出 docx 与撤销，不改动真实数据。</p>
        </div>
        <button class="btn" id="runBriefSelftest">运行自检</button>
      </div>
      <div id="briefSelftestOutput"></div>
    </div>
  `;

  el("briefExport").onclick = exportBrief;
  el("briefExportInline").onclick = exportBrief;
  el("runBriefSelftest").onclick = () =>
    runSelftestBlock("runBriefSelftest", "briefSelftestOutput", "/api/brief/selftest");
}

function briefSectionHtml(section) {
  const body = section.empty
    ? `<div class="empty">${esc(section.note)}</div>`
    : `<ul class="home-list">${section.items.map((item) => briefItemHtml(section.key, item)).join("")}</ul>`;
  return `<div class="card">
    <div class="row spread">
      <h2>${esc(section.title)}</h2>
      <span class="badge ${section.count ? "ok" : "mute"}">${section.count} 条</span>
    </div>
    ${body}
  </div>`;
}

function briefItemHtml(key, item) {
  if (key === "new_todos") {
    const due = item.due_date ? `<span class="badge mute">截止 ${esc(item.due_date)}</span>` : "";
    return `<li class="home-row">
      <div class="home-row-main"><strong>${esc(item.name)}</strong>
        <span class="tiny">${esc(item.status_label)}${item.doc_count ? ` · ${item.doc_count} 份文档` : ""}</span></div>
      ${due}
    </li>`;
  }
  if (key === "done_todos") {
    return `<li class="home-row">
      <div class="home-row-main"><strong>${esc(item.name)}</strong>
        <span class="tiny">办结 ${esc(fmtTime(item.done_at))}</span></div>
      <span class="badge mute">${item.doc_count ? `${item.doc_count} 份文档` : "无文档"}</span>
    </li>`;
  }
  if (key === "documents") {
    return `<li class="home-row">
      <div class="home-row-main"><strong>${esc(item.filename)}</strong>
        <span class="tiny mono">${esc(item.path)}</span></div>
      <span class="badge mute">${esc(item.target_label)}</span>
    </li>`;
  }
  if (key === "intel") {
    return `<li class="home-row">
      <div class="home-row-main"><strong>${esc(item.title)}</strong>
        <span class="tiny">${esc(item.advice || "暂无建议")}</span></div>
      <span class="badge mute">${esc(item.source_name)}${item.tier_label ? ` · ${esc(item.tier_label)}` : ""}</span>
    </li>`;
  }
  return `<li class="home-row"><div class="home-row-main"><span>${esc(item)}</span></div></li>`;
}

async function exportBrief() {
  const buttons = [el("briefExport"), el("briefExportInline")].filter(Boolean);
  buttons.forEach((btn) => {
    btn.disabled = true;
    btn.textContent = "导出中…";
  });
  const box = el("briefExportResult");
  if (box) box.innerHTML = "";
  try {
    const result = await api("/api/brief/export", { method: "POST" });
    if (box) {
      box.innerHTML = `<div class="notice" style="margin-top:14px">
        <strong>${esc(result.message)}</strong>
        <div class="tiny mono" style="margin-top:4px">${esc(result.path)}</div>
        <div class="tiny" style="margin-top:4px">${result.bytes} 字节 · 已留痕，可在「操作日志」撤销本次写入</div>
      </div>`;
    }
    toast("简报已导出到输出目录");
  } catch (err) {
    if (box) {
      box.innerHTML = `<div class="notice warn" style="margin-top:14px"><strong>导出失败</strong><div>${esc(err.message)}</div></div>`;
    }
    toast(err.message, true);
  } finally {
    buttons.forEach((btn) => {
      btn.disabled = false;
      btn.textContent = "导出 .docx";
    });
  }
}

function intelSourceRowHtml(item = {}) {
  const source = Object.assign(
    { id: "", tier: 3, topic: "finance", site: "", column: "", url: "", fetch: "html", enabled: true, domain: "" },
    item || {},
  );
  const tierOptions = [1, 2, 3]
    .map((tier) => `<option value="${tier}" ${Number(source.tier) === tier ? "selected" : ""}>${["一档", "二档", "三档"][tier - 1]}</option>`)
    .join("");
  const topicOptions = [
    ["finance", "财经"],
    ["energy_policy", "能源政策"],
    ["energy_company", "能源企业"],
  ]
    .map(([value, label]) => `<option value="${value}" ${source.topic === value ? "selected" : ""}>${label}</option>`)
    .join("");
  return `<div class="intel-source-row" data-id="${esc(source.id)}" data-domain="${esc(source.domain)}">
    <select data-field="tier">${tierOptions}</select>
    <select data-field="topic">${topicOptions}</select>
    <input data-field="site" value="${esc(source.site)}" placeholder="站点" />
    <input data-field="column" value="${esc(source.column)}" placeholder="栏目" />
    <input data-field="url" value="${esc(source.url)}" placeholder="栏目 URL（留空=待配置）" />
    <select data-field="fetch">
      <option value="html" ${source.fetch === "html" ? "selected" : ""}>HTML</option>
      <option value="rss" ${source.fetch === "rss" ? "selected" : ""}>RSS</option>
    </select>
    <label class="tiny" style="display:flex;gap:4px;align-items:center;justify-content:center">
      <input type="checkbox" data-field="enabled" ${source.enabled ? "checked" : ""} style="width:auto" />启用
    </label>
    <button class="btn sm danger" data-remove-source>删除</button>
  </div>`;
}

function bindIntelSourceRows() {
  document.querySelectorAll("[data-remove-source]").forEach((btn) => {
    btn.onclick = () => btn.closest(".intel-source-row").remove();
  });
}

async function renderSettings() {
  const view = el("view");
  let data;
  try {
    data = await api("/api/settings");
  } catch (err) {
    view.innerHTML = `<div class="card">读取设置失败：${esc(err.message)}</div>`;
    return;
  }
  state.settings = data.settings;
  state.settingsMeta = data;
  const s = data.settings;

  const keyState = s.models.deepseek.has_api_key
    ? `<span class="badge ok">已保存密钥</span>`
    : `<span class="badge mute">未填写</span>`;

  view.innerHTML = `
    <div class="card">
      <h2>三处落盘目录</h2>
      <p class="hint">相对路径以工作目录为基准；也可以填写绝对路径。工作目录的其它位置不会被写入。</p>
      <div class="form-grid">
        <div class="field">
          <label>待办目录</label>
          <input type="text" id="dirTodo" value="${esc(s.dirs.todo)}" />
          <span class="desc">每条待办在此建一个文件夹，默认「待办」</span>
        </div>
        <div class="field">
          <label>输出目录</label>
          <input type="text" id="dirOutput" value="${esc(s.dirs.output)}" />
          <span class="desc">生成的 .docx 默认保存在这里，默认「输出」</span>
        </div>
        <div class="field">
          <label>「已完成」归档目录</label>
          <input type="text" id="dirCompleted" value="${esc(s.dirs.completed)}" />
          <span class="desc">办结后的待办文件夹整体移入这里，默认「已完成」</span>
        </div>
      </div>
    </div>

    <div class="card">
      <h2>对话与联网</h2>
      <p class="hint">联网总开关关闭后，助手不会发起任何外部请求（本机 Ollama 不受影响）。</p>
      <div class="form-grid">
        <label class="check">
          <input type="checkbox" id="ctxInject" ${s.context_injection ? "checked" : ""} />
          <span class="txt">
            <strong>上下文注入</strong>
            <span>对话时自动带入画像、写作风格与历史片段（M5 生效）</span>
          </span>
        </label>
        <label class="check">
          <input type="checkbox" id="netEnabled" ${s.network.enabled ? "checked" : ""} />
          <span class="txt">
            <strong>联网总开关</strong>
            <span>关闭后停用 DeepSeek 与信息源抓取</span>
          </span>
        </label>
      </div>
    </div>

    <div class="card">
      <h2>成本与额度</h2>
      <p class="hint">调用外部模型前会显示预估花费（预估 X 元 ±30%）与预估耗时，调用后显示实际值（M2 生效）。</p>
      <div class="form-grid">
        <label class="check">
          <input type="checkbox" id="capEnabled" ${s.daily_cap.enabled ? "checked" : ""} />
          <span class="txt">
            <strong>单日软上限</strong>
            <span>达到上限时二次确认后可继续，不硬性阻断</span>
          </span>
        </label>
        <div class="field">
          <label>单日上限金额（元）</label>
          <input type="number" id="capCny" min="0" step="0.5" value="${s.daily_cap.cny}" />
          <span class="desc">默认 5 元；可关闭</span>
        </div>
        <div class="field">
          <label>DeepSeek 输入单价（元 / 百万 tokens）</label>
          <input type="number" id="priceIn" min="0" step="0.1" value="${s.prices.deepseek_input_per_mtok}" />
        </div>
        <div class="field">
          <label>DeepSeek 输出单价（元 / 百万 tokens）</label>
          <input type="number" id="priceOut" min="0" step="0.1" value="${s.prices.deepseek_output_per_mtok}" />
          <span class="desc">${esc(s.prices.note)}</span>
        </div>
      </div>
    </div>

    <div class="card">
      <h2>模型通道</h2>
      <p class="hint">本地通道走本机回环，数据不出本机；外部通道仅调用 DeepSeek。连通性检测随 M2 交付。</p>
      <div class="form-grid">
        <div class="field">
          <label>Ollama 地址</label>
          <input type="text" id="ollamaUrl" value="${esc(s.models.ollama.base_url)}" />
          <span class="desc">必须是本机回环地址</span>
        </div>
        <div class="field">
          <label>Ollama 模型名</label>
          <input type="text" id="ollamaName" value="${esc(s.models.ollama.name)}" placeholder="例如 qwen2.5:7b" />
          <span class="desc">请填写本机已拉取的模型名</span>
        </div>
        <div class="field">
          <label>DeepSeek 地址</label>
          <input type="text" id="dsUrl" value="${esc(s.models.deepseek.base_url)}" />
        </div>
        <div class="field">
          <label>DeepSeek 模型名</label>
          <input type="text" id="dsName" value="${esc(s.models.deepseek.name)}" />
        </div>
        <div class="field">
          <label>DeepSeek 密钥 ${keyState}</label>
          <input type="password" id="dsKey" value="" placeholder="${s.models.deepseek.has_api_key ? "已保存，留空表示不修改" : "粘贴 API Key"}" autocomplete="off" />
          <span class="desc">只保存在本机数据库，不会上传</span>
        </div>
        <div class="field">
          <label>清除已保存的密钥</label>
          <label class="check" style="margin-top:2px">
            <input type="checkbox" id="dsKeyClear" />
            <span class="txt"><span>勾选后保存将删除本机保存的密钥</span></span>
          </label>
        </div>
      </div>
      <label class="check" style="margin-top:12px">
        <input type="checkbox" id="mockEnabled" ${s.models.mock && s.models.mock.enabled ? "checked" : ""} />
        <span class="txt">
          <strong>无真实通道时使用模拟通道（演示用）</strong>
          <span>模拟通道只在本地按规则生成回复，不调用真实模型、不产生费用；每条回复会明确标注「模拟通道 · 未调用模型」</span>
        </span>
      </label>
    </div>

    <div class="card">
      <div class="row spread">
        <div>
          <h2>任务路由</h2>
          <p class="hint mb0">轻任务默认走本地 Ollama，重任务默认走 DeepSeek；路由与连通性检测已移到「模型层」页，可按通道可用状态调整。</p>
        </div>
        <a class="btn" href="#/model">前往模型层</a>
      </div>
    </div>

    <div class="card">
      <h2>扫描与情报</h2>
      <p class="hint">排除规则用于避免扫描无关文件；归类页的扫描控制与结果已随 M3 生效。</p>
      <div class="form-grid">
        <div class="field">
          <label>排除的目录名（逗号分隔）</label>
          <input type="text" id="excludeDirs" value="${esc((s.scan.exclude_dirs || []).join(", "))}" />
        </div>
        <div class="field">
          <label>排除的后缀（逗号分隔）</label>
          <input type="text" id="excludeExts" value="${esc((s.scan.exclude_exts || []).join(", "))}" />
        </div>
        <div class="field">
          <label>单文件大小上限（MB）</label>
          <input type="number" id="maxFileMb" min="1" step="1" value="${s.scan.max_file_mb}" />
        </div>
        <div class="field">
          <label>每日情报生成时间</label>
          <input type="text" id="intelTime" value="${esc(s.intel.time)}" placeholder="08:30" />
          <span class="desc">格式 HH:MM；服务运行期间触发，已过点时启动会在 1 分钟内补跑</span>
        </div>
        <div class="field">
          <label>每日抓取时间</label>
          <input type="text" id="intelFetchTime" value="${esc(s.intel.fetch_time || "08:20")}" placeholder="08:20" />
          <span class="desc">到点先把来源取回本地缓存，到生成时间再提炼，避免抓取拖慢产出</span>
        </div>
        <div class="field">
          <label>旧稿过滤天数</label>
          <input type="number" id="intelMaxAge" min="0" max="30" step="1" value="${Number(s.intel.max_age_days ?? 7)}" />
          <span class="desc">按条目 URL 里的日期判断，超过天数的旧稿丢弃；0 表示不过滤（只到月份的专题按当月/上月放行）</span>
        </div>
        <label class="check">
          <input type="checkbox" id="intelTopicEnabled" ${s.intel.topic_filter && s.intel.topic_filter.enabled ? "checked" : ""} />
          <span class="txt">
            <strong>主题兜底过滤（财经 / 能源）</strong>
            <span>先排除时政、体育、娱乐等话题，再要求命中对应主题关键词；只影响抓取阶段，最终选题与提炼由模型层完成。关闭后不做主题过滤</span>
          </span>
        </label>
        <div class="field">
          <label>财经关键词（逗号分隔）</label>
          <textarea id="intelTopicFinance" rows="3">${esc(((s.intel.topic_filter && s.intel.topic_filter.topics && s.intel.topic_filter.topics.finance) || []).join(", "))}</textarea>
          <span class="desc">财经类来源按这组词过滤；留空表示不做「必须命中」的限制</span>
        </div>
        <div class="field">
          <label>能源关键词（逗号分隔）</label>
          <textarea id="intelTopicEnergy" rows="3">${esc(((s.intel.topic_filter && s.intel.topic_filter.topics && s.intel.topic_filter.topics.energy) || []).join(", "))}</textarea>
          <span class="desc">能源政策与能源企业来源按这组词过滤，覆盖电力、油气、新能源与重点企业名称</span>
        </div>
        <div class="field">
          <label>排除词（逗号分隔）</label>
          <textarea id="intelTopicExclude" rows="3">${esc(((s.intel.topic_filter && s.intel.topic_filter.exclude) || []).join(", "))}</textarea>
          <span class="desc">优先生效：命中任一排除词直接丢弃，例如体育、天气、娱乐、时政类会见与出访</span>
        </div>
        <label class="check">
          <input type="checkbox" id="scanUseModel" ${s.scan.use_model ? "checked" : ""} />
          <span class="txt">
            <strong>模型增强归类</strong>
            <span>默认关闭；开启后通道不可用会自动回退规则，不影响扫描完成</span>
          </span>
        </label>
      </div>
    </div>

    <div class="card">
      <div class="row spread">
        <div>
          <h2>每日情报来源</h2>
          <p class="hint mb0">只做财经 + 能源，不做时政。默认 14 条：一档 5 条（2 条中央经济工作会议专题 + 国家能源局、国家发改委两个政策栏目），二档 9 条（新华网/人民网/经济日报财经、新华网/经济日报/中国电力报能源、南方电网与国家电投要闻）。全部 URL 经实测（HTTP 200、可解析、日期新鲜）；企业官网 JS 渲染抓不到的，改用权威媒体企业频道。档位与主题由这里的配置直接赋值，模型只做选题、合并、提炼与建议。</p>
        </div>
        <button class="btn" id="addIntelSource">添加自定义来源</button>
      </div>
      <div class="intel-source-head" style="margin-top:12px;display:grid;grid-template-columns:64px 92px 1fr 1.2fr 1.8fr 76px 62px 54px;gap:8px">
        <span>档位</span><span>主题</span><span>站点</span><span>栏目</span><span>URL</span><span>抓取</span><span>启用</span><span>操作</span>
      </div>
      <div id="intelSourceRows">${(s.intel.sources || []).map(intelSourceRowHtml).join("")}</div>
    </div>

    <div class="row" style="justify-content:flex-end;gap:10px">
      <button class="btn" id="reloadSettings">放弃修改</button>
      <button class="btn primary" id="saveSettings">保存设置</button>
    </div>
  `;

  el("reloadSettings").onclick = () => renderSettings();
  el("saveSettings").onclick = saveSettings;
  el("addIntelSource").onclick = () => {
    el("intelSourceRows").insertAdjacentHTML("beforeend", intelSourceRowHtml({ tier: 3 }));
    bindIntelSourceRows();
  };
  bindIntelSourceRows();
}

function readNumber(id, label) {
  const raw = el(id).value.trim();
  const value = Number(raw);
  if (raw === "" || Number.isNaN(value)) {
    throw new Error(`${label}需填写数字`);
  }
  return value;
}

function splitList(value) {
  return value
    .split(/[,，]/)
    .map((v) => v.trim())
    .filter(Boolean);
}

async function saveSettings() {
  const btn = el("saveSettings");
  btn.disabled = true;
  btn.textContent = "保存中…";
  try {
    const payload = {
      dirs: {
        todo: el("dirTodo").value.trim(),
        output: el("dirOutput").value.trim(),
        completed: el("dirCompleted").value.trim(),
      },
      context_injection: el("ctxInject").checked,
      network: { enabled: el("netEnabled").checked },
      daily_cap: { enabled: el("capEnabled").checked, cny: readNumber("capCny", "单日上限金额") },
      models: {
        ollama: { base_url: el("ollamaUrl").value.trim(), name: el("ollamaName").value.trim() },
        deepseek: { base_url: el("dsUrl").value.trim(), name: el("dsName").value.trim() },
        mock: { enabled: el("mockEnabled").checked },
      },
      prices: {
        deepseek_input_per_mtok: readNumber("priceIn", "输入单价"),
        deepseek_output_per_mtok: readNumber("priceOut", "输出单价"),
      },
      scan: {
        exclude_dirs: splitList(el("excludeDirs").value),
        exclude_exts: splitList(el("excludeExts").value),
        max_file_mb: readNumber("maxFileMb", "单文件大小上限"),
        use_model: el("scanUseModel").checked,
      },
      intel: {
        time: el("intelTime").value.trim(),
        fetch_time: el("intelFetchTime").value.trim(),
        max_age_days: readNumber("intelMaxAge", "旧稿过滤天数"),
        topic_filter: {
          enabled: el("intelTopicEnabled").checked,
          topics: {
            finance: splitList(el("intelTopicFinance").value),
            energy: splitList(el("intelTopicEnergy").value),
          },
          exclude: splitList(el("intelTopicExclude").value),
        },
        sources: Array.from(document.querySelectorAll(".intel-source-row")).map((row) => ({
          id: row.dataset.id || "",
          domain: row.dataset.domain || "",
          tier: Number(row.querySelector('[data-field="tier"]').value),
          topic: row.querySelector('[data-field="topic"]').value,
          site: row.querySelector('[data-field="site"]').value.trim(),
          column: row.querySelector('[data-field="column"]').value.trim(),
          url: row.querySelector('[data-field="url"]').value.trim(),
          fetch: row.querySelector('[data-field="fetch"]').value,
          enabled: row.querySelector('[data-field="enabled"]').checked,
        })),
      },
    };

    const apiKey = el("dsKey").value.trim();
    if (el("dsKeyClear").checked) {
      payload.models.deepseek.api_key = "";
    } else if (apiKey) {
      payload.models.deepseek.api_key = apiKey;
    }

    await api("/api/settings", { method: "PATCH", body: { payload } });
    toast("设置已保存");
    await refreshStatus();
    await renderSettings();
  } catch (err) {
    toast(err.message, true);
    btn.disabled = false;
    btn.textContent = "保存设置";
  }
}

/* ---------- 操作日志 ---------- */

async function renderLogs() {
  const view = el("view");
  let data;
  try {
    data = await api(`/api/logs?limit=200${state.logFilter ? `&kind=${state.logFilter}` : ""}`);
  } catch (err) {
    view.innerHTML = `<div class="card">读取日志失败：${esc(err.message)}</div>`;
    return;
  }
  state.logs = data.items;

  const rows = data.items.length
    ? data.items
        .map((row) => {
          const canUndo = row.kind === "file" && row.undoable && !row.undone_at;
          const paths = [];
          if (row.detail && row.detail.path) paths.push(row.detail.path);
          if (row.detail && row.detail.backup) paths.push(`备份 ${row.detail.backup}`);
          if (row.detail && row.detail.src) paths.push(`从 ${row.detail.src}`);
          if (row.detail && row.detail.dst) paths.push(`到 ${row.detail.dst}`);
          let undoCell = '<span class="tiny">不可撤销</span>';
          if (row.undone_at) {
            undoCell = '<span class="badge mute">已撤销</span>';
          } else if (canUndo) {
            undoCell = `<button class="btn sm" data-undo="${row.id}">撤销</button>`;
          }
          const resultBadge =
            row.result === "ok"
              ? '<span class="badge ok">成功</span>'
              : `<span class="badge warn">失败</span>`;
          const errorNote =
            row.undo_error && !row.undone_at
              ? `<div class="tiny" style="color:var(--red)">撤销失败：${esc(row.undo_error)}</div>`
              : "";
          return `<tr>
            <td class="nowrap">${esc(fmtTime(row.at))}</td>
            <td class="nowrap">${esc(KIND_LABEL[row.kind] || row.kind)}</td>
            <td class="nowrap">${esc(ACTIVITY_LABEL[row.action] || row.action)}</td>
            <td>${esc(row.summary || "—")}
              ${paths.length ? `<div class="tiny mono">${esc(paths.join(" · "))}</div>` : ""}
              ${errorNote}
            </td>
            <td class="nowrap">${resultBadge}</td>
            <td class="nowrap">${undoCell}</td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="6"><div class="empty">还没有操作记录。首次选择工作目录后，这里会出现建目录记录。</div></td></tr>`;

  view.innerHTML = `
    <div class="card flush">
      <div style="padding:16px 20px;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
        <div>
          <h2>操作记录</h2>
          <p class="hint mb0">撤销范围：最近 ${data.undo_window.count} 条文件写操作或 ${data.undo_window.days} 天内，先到为准。模型调用与情报抓取只留痕、不可撤销。</p>
        </div>
        <div class="row">
          <select id="logFilter" style="border:1px solid var(--line);border-radius:8px;padding:6px 10px;font-family:inherit;font-size:13px;background:#fcfcfd">
            <option value="">全部类型</option>
            <option value="file" ${state.logFilter === "file" ? "selected" : ""}>文件</option>
            <option value="model" ${state.logFilter === "model" ? "selected" : ""}>模型</option>
            <option value="intel" ${state.logFilter === "intel" ? "selected" : ""}>情报</option>
          </select>
          <button class="btn" id="refreshLogs">刷新</button>
        </div>
      </div>
      <table>
        <thead><tr><th>时间</th><th>类型</th><th>操作</th><th>说明</th><th>结果</th><th>撤销</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
  `;

  el("logFilter").onchange = (e) => {
    state.logFilter = e.target.value;
    renderLogs();
  };
  el("refreshLogs").onclick = () => renderLogs();
  view.querySelectorAll("[data-undo]").forEach((btn) => {
    btn.onclick = async () => {
      const id = btn.dataset.undo;
      if (!window.confirm("确认撤销这条操作？撤销会按日志回滚对应的文件动作。")) return;
      btn.disabled = true;
      try {
        const result = await api(`/api/logs/${id}/undo`, { method: "POST" });
        toast(result.message || "已撤销");
        await renderLogs();
      } catch (err) {
        toast(err.message, true);
        btn.disabled = false;
      }
    };
  });
}

/* ---------- 占位页 ---------- */

function renderPlaceholder(page) {
  const ms = state.milestones.find((m) => m.id === (NAV.find((n) => n.id === page) || {}).milestone);
  const items = ms ? ms.deliverables.map((d) => `<li>${esc(d)}</li>`).join("") : "";
  el("view").innerHTML = `
    <div class="placeholder-card">
      <h2>${ms ? `${esc(ms.id)} · ${esc(ms.name)}` : "后续里程碑"}</h2>
      <p>${esc(PLACEHOLDER_TEXT[page] || "该模块尚未交付。")}</p>
      ${items ? `<ul>${items}</ul>` : ""}
    </div>
  `;
}

/* ---------- 启动 ---------- */

async function boot() {
  buildNav();
  try {
    const health = await api("/api/health");
    el("brandMeta").textContent = `v${health.version}`;
  } catch (err) {
    el("brandMeta").textContent = "服务未连接";
  }
  await refreshStatus();
  updateNetPill();
  el("intelTab").onclick = openIntelDrawer;
  el("intelTop").onclick = openIntelDrawer;
  el("intelClose").onclick = closeIntelDrawer;
  const searchTop = el("searchTop");
  if (searchTop) searchTop.onclick = openSearch;
  const searchModal = el("searchModal");
  if (searchModal) {
    searchModal.onclick = (event) => {
      if (event.target === searchModal) closeSearch();
    };
  }
  const searchInput = el("searchInput");
  if (searchInput) {
    searchInput.oninput = scheduleSearch;
    searchInput.onkeydown = searchKeydown;
  }
  document.addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
      event.preventDefault();
      const modal = el("searchModal");
      if (modal && !modal.hidden) closeSearch();
      else openSearch();
    }
  });
  await refreshIntel();
  state.intel.timer = setInterval(() => refreshIntel(), 60000);
  window.addEventListener("hashchange", render);
  await render();
}

function updateNetPill() {
  const pill = el("netPill");
  if (!state.status) {
    pill.textContent = "服务未连接";
    pill.classList.add("off");
    return;
  }
  const on = state.status.network_enabled;
  pill.textContent = on ? "联网：已开启" : "联网：已关闭";
  pill.classList.toggle("off", !on);
}

boot();
