import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps/app-with-deps";

interface Deliverable {
  label: string;
  url: string;
}

interface DriftItem {
  path: string;
  kind: string;
  file_ts?: string;
}

interface LagInfo {
  behind_latest_days: number;
  newer_project_events: number;
}

interface TaskItem {
  id: string;
  title: string;
  status: string;
  status_zh: string;
  tier: string;
  tier_zh: string;
  unit: string;
  module: string;
  assignee: string;
  content: string;
  effective_content: string;
  purpose: string;
  parent?: string | null;
  deliverables?: Deliverable[];
  drift?: DriftItem[];
  lag?: LagInfo;
  ts1?: string;
}

interface StageItem {
  key: string;
  label: string;
  question: string;
}

interface KnownProject {
  name: string;
  path: string;
}

interface BoardSnapshot {
  ok: boolean;
  project_dir: string;
  project_name: string;
  whylog_root: string;
  has_store: boolean;
  known_projects?: KnownProject[];
  stages: StageItem[];
  statuses: string[];
  status_zh: Record<string, string>;
  tiers: string[];
  tier_zh: Record<string, string>;
  counts: Record<string, number>;
  tasks: TaskItem[];
  initial_filter?: {
    status?: string;
    tier?: string;
    unit?: string;
    include_done?: boolean;
  };
}

type ViewTab = "closeout" | "open" | "todo" | "done" | "all";

interface UiState {
  board: BoardSnapshot | null;
  projectDirOverride: string;
  showProjectSwitcher: boolean;
  showCreateDrawer: boolean;
  createPrefill: {
    title: string;
    unit: string;
    parent: string;
    status: string;
    tier: string;
    content: string;
  };
  tab: ViewTab;
  moduleFilter: string;
  tierFilters: Set<string>;
  search: string;
  selected: Set<string>;
  expanded: Set<string>;
  busyIds: Set<string>;
  batchBusy: boolean;
  initialFilterApplied: boolean;
  toastTimer: number | null;
}

const DEFAULT_PREFILL = {
  title: "",
  unit: "",
  parent: "",
  status: "todo",
  tier: "spike",
  content: "",
};

const state: UiState = {
  board: null,
  projectDirOverride: "",
  showProjectSwitcher: false,
  showCreateDrawer: false,
  createPrefill: { ...DEFAULT_PREFILL },
  tab: "closeout",
  moduleFilter: "",
  tierFilters: new Set(["adr", "rfc", "spike"]),
  search: "",
  selected: new Set(),
  expanded: new Set(),
  busyIds: new Set(),
  batchBusy: false,
  initialFilterApplied: false,
  toastTimer: null,
};

const app = new App({ name: "Chain of Why", version: "1.1.0" }, {});
let hostCapabilities: Record<string, unknown> = {};
let receivedResult = false;

function passthroughSchema<T>() {
  return {
    "~standard": {
      version: 1 as const,
      vendor: "chain-of-why",
      validate: (value: unknown) => ({ value: value as T }),
    },
  };
}

function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  attrs?: Record<string, string | boolean | undefined>,
  children?: (Node | string | null | undefined | false)[],
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === false) continue;
      if (k === "class") {
        node.className = String(v);
      } else if (v === true) {
        node.setAttribute(k, "");
      } else {
        node.setAttribute(k, String(v));
      }
    }
  }
  if (children) {
    for (const child of children) {
      if (!child) continue;
      node.append(typeof child === "string" ? document.createTextNode(child) : child);
    }
  }
  return node;
}

function showToast(msg: string, isError = false) {
  let toast = document.getElementById("cow-toast");
  if (!toast) {
    toast = el("div", { id: "cow-toast", class: "toast" });
    document.body.append(toast);
  }
  toast.textContent = msg;
  toast.className = isError ? "toast show error" : "toast show";
  if (state.toastTimer !== null) {
    window.clearTimeout(state.toastTimer);
  }
  state.toastTimer = window.setTimeout(() => {
    toast?.classList.remove("show");
  }, isError ? 3600 : 2200);
}

function parseToolPayload(result: {
  structuredContent?: unknown;
  content?: Array<{ type?: string; text?: string }>;
}): BoardSnapshot | null {
  if (result.structuredContent && typeof result.structuredContent === "object") {
    const sc = result.structuredContent as Record<string, unknown>;
    if (Array.isArray(sc.tasks)) {
      return sc as unknown as BoardSnapshot;
    }
    if (sc.board && typeof sc.board === "object") {
      return sc.board as BoardSnapshot;
    }
  }
  const textBlock = result.content?.find((c) => c.type === "text" && c.text);
  if (textBlock?.text) {
    try {
      const parsed = JSON.parse(textBlock.text) as Record<string, unknown>;
      if (Array.isArray(parsed.tasks)) {
        return parsed as unknown as BoardSnapshot;
      }
      if (parsed.board && typeof parsed.board === "object") {
        return parsed.board as BoardSnapshot;
      }
    } catch {
      return null;
    }
  }
  return null;
}

function applyInitialFilter(board: BoardSnapshot) {
  if (state.initialFilterApplied) return;
  state.initialFilterApplied = true;
  const f = board.initial_filter;
  if (f?.tier) {
    state.tierFilters = new Set(f.tier.split(",").map((s) => s.trim()).filter(Boolean));
  }
  if (f?.unit) {
    state.moduleFilter = f.unit;
  }
  if (f?.status) {
    const s = f.status.trim();
    if (s === "todo") state.tab = "todo";
    else if (s === "done") state.tab = "done";
    else if (s === "in_progress" || s === "pending_review" || s.includes("in_progress")) state.tab = "closeout";
    else state.tab = "all";
    return;
  }
  const closeoutCount = (board.counts.in_progress || 0) + (board.counts.pending_review || 0);
  if (closeoutCount > 0) {
    state.tab = "closeout";
  } else if (board.tasks.some((t) => t.status !== "done")) {
    state.tab = "open";
  } else {
    state.tab = "all";
  }
}

function filteredTasks(): TaskItem[] {
  const board = state.board;
  if (!board) return [];
  const q = state.search.trim().toLowerCase();
  return board.tasks.filter((t) => {
    if (!state.tierFilters.has(t.tier)) return false;
    if (state.tab === "closeout" && t.status !== "in_progress" && t.status !== "pending_review") return false;
    if (state.tab === "open" && t.status === "done") return false;
    if (state.tab === "todo" && (t.status !== "todo" || Boolean(t.assignee))) return false;
    if (state.tab === "done" && t.status !== "done") return false;
    if (state.moduleFilter) {
      if (t.module !== state.moduleFilter && !t.unit.startsWith(state.moduleFilter)) return false;
    }
    if (q) {
      const hay = `${t.id} ${t.title} ${t.effective_content} ${t.module} ${t.unit} ${t.assignee}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function activeProjectDirArg(): string | undefined {
  const val = state.projectDirOverride.trim();
  return val || state.board?.project_dir || undefined;
}

async function callAppTool(name: string, args: Record<string, unknown>): Promise<Record<string, unknown>> {
  const res = await app.callServerTool({ name, arguments: args });
  if (res.isError) {
    const txt = res.content?.find((c) => c.type === "text")?.text || "操作失败";
    let errMsg = txt;
    try {
      const parsed = JSON.parse(txt) as { error?: string };
      if (parsed.error) errMsg = parsed.error;
    } catch {
      // keep raw
    }
    throw new Error(errMsg);
  }
  const board = parseToolPayload(res);
  if (board) {
    state.board = board;
    const validIds = new Set(board.tasks.map((t) => t.id));
    for (const id of [...state.selected]) {
      if (!validIds.has(id)) state.selected.delete(id);
    }
  }
  return (res.structuredContent as Record<string, unknown>) || {};
}

async function refreshBoard(projectDir?: string) {
  try {
    if (projectDir !== undefined) {
      state.projectDirOverride = projectDir.trim();
      state.selected.clear();
      state.initialFilterApplied = false;
    }
    await callAppTool("why_app_board_state", {
      project_dir: projectDir !== undefined ? (projectDir.trim() || undefined) : activeProjectDirArg(),
      include_archived: state.tierFilters.has("archived"),
    });
    if (state.board) applyInitialFilter(state.board);
    render();
    showToast("看板已刷新");
  } catch (err) {
    showToast(`刷新失败：${err instanceof Error ? err.message : String(err)}`, true);
  }
}

async function updateTask(taskId: string, patch: { status?: string; tier?: string; note?: string }, okMsg: string) {
  state.busyIds.add(taskId);
  render();
  try {
    await callAppTool("why_app_update_task", {
      task_id: taskId,
      ...patch,
      project_dir: activeProjectDirArg(),
      include_archived: state.tierFilters.has("archived"),
    });
    if (patch.status === "done") {
      state.selected.delete(taskId);
    }
    showToast(okMsg);
  } catch (err) {
    showToast(`更新失败：${err instanceof Error ? err.message : String(err)}`, true);
  } finally {
    state.busyIds.delete(taskId);
    render();
  }
}

async function batchUpdate(patch: { status?: string; tier?: string; note?: string }, label: string) {
  const ids = [...state.selected];
  if (!ids.length) return;
  state.batchBusy = true;
  render();
  try {
    await callAppTool("why_app_batch_update", {
      task_ids: ids,
      ...patch,
      project_dir: activeProjectDirArg(),
      include_archived: state.tierFilters.has("archived"),
    });
    state.selected.clear();
    showToast(`${label}（${ids.length} 项）`);
  } catch (err) {
    showToast(`批量操作失败：${err instanceof Error ? err.message : String(err)}`, true);
  } finally {
    state.batchBusy = false;
    render();
  }
}

async function openDeliverable(url: string) {
  if (url.startsWith("http://") || url.startsWith("https://")) {
    if (hostCapabilities.openLinks) {
      await app.openLink({ url });
    } else {
      showToast("当前视图不支持直接打开外链");
    }
    return;
  }
  const proj = state.board?.project_dir || "";
  if (!proj) return;
  const rel = url.split("#")[0].split("?")[0].replace(/^\.\//, "").replace(/^\/+/, "");
  const fullPath = `${proj.replace(/\/+$/, "")}/${rel}`;
  const fileUri = `file://${fullPath.split("/").map(encodeURIComponent).join("/").replace(/^%2F/, "/")}`;
  try {
    const result = await app.request(
      {
        method: "com.google.antigravity/toggle-aux-pane",
        params: { tabType: "fileView", uri: fileUri },
      },
      passthroughSchema<{ isError?: boolean }>(),
    );
    if (result?.isError) {
      showToast(`无法在侧栏打开：${rel}`);
    }
  } catch {
    showToast(`当前环境不支持侧栏预览文件：${rel}`);
  }
}

function openCreateDrawer(prefill?: Partial<typeof DEFAULT_PREFILL>) {
  const defaultUnit = state.board?.stages?.[0]?.key || "misc";
  state.createPrefill = {
    ...DEFAULT_PREFILL,
    unit: defaultUnit,
    ...prefill,
  };
  state.showCreateDrawer = true;
  render();
}

function renderHeader(board: BoardSnapshot): HTMLElement {
  const c = board.counts || {};
  const known = board.known_projects || [];
  let projControl: HTMLElement;
  if (known.length > 0) {
    const sel = el("select", { class: "select proj-select", title: board.project_dir, "aria-label": "切换项目" }) as HTMLSelectElement;
    let matched = false;
    for (const kp of known) {
      sel.append(el("option", { value: kp.path }, [kp.name]));
      if (kp.path === board.project_dir) matched = true;
    }
    if (!matched) {
      const cur = el("option", { value: board.project_dir }, [board.project_name || board.project_dir]);
      sel.prepend(cur);
    }
    sel.append(el("option", { value: "__custom__" }, ["＋ 其他路径…"]));
    sel.value = board.project_dir;
    sel.addEventListener("change", () => {
      if (sel.value === "__custom__") {
        sel.value = board.project_dir;
        state.showProjectSwitcher = true;
        render();
      } else if (sel.value && sel.value !== board.project_dir) {
        void refreshBoard(sel.value);
      }
    });
    projControl = el("div", { class: "proj-badge", title: board.project_dir }, [
      el("span", { class: "proj-dot" }),
      sel,
    ]);
  } else {
    projControl = el("div", { class: "proj-badge", title: board.project_dir }, [
      el("span", { class: "proj-dot" }),
      el("span", {}, [board.project_name || "Chain of Why"]),
    ]);
  }
  return el("div", { class: "header" }, [
    el("div", { class: "header-left" }, [
      projControl,
      el("div", { class: "stat-pills" }, [
        el("span", { class: "stat-pill is-review" }, ["待验收 ", el("strong", {}, [String(c.pending_review || 0)])]),
        el("span", { class: "stat-pill is-progress" }, ["进行中 ", el("strong", {}, [String(c.in_progress || 0)])]),
        el("span", { class: "stat-pill" }, ["未完成 ", el("strong", {}, [String(c.todo || 0)])]),
        el("span", { class: "stat-pill is-done" }, ["已完成 ", el("strong", {}, [String(c.done || 0)])]),
      ]),
    ]),
    el("div", { class: "header-actions" }, [
      el("button", { class: "btn btn-sm btn-subtle", title: "手动输入项目目录" }, ["切换项目"]),
      el("button", { class: "btn btn-sm", title: "刷新看板" }, ["↻ 刷新"]),
      el("button", { class: "btn btn-sm btn-primary" }, ["+ 新建阶段任务"]),
    ]),
  ]);
}

function renderProjectSwitcher(board: BoardSnapshot): HTMLElement | null {
  if (!state.showProjectSwitcher) return null;
  const input = el("input", {
    class: "input",
    type: "text",
    value: state.projectDirOverride || board.project_dir,
    placeholder: "输入项目根目录绝对路径（含 .whylog）",
  }) as HTMLInputElement;
  const applyBtn = el("button", { class: "btn btn-sm btn-primary" }, ["加载"]);
  applyBtn.addEventListener("click", () => {
    void refreshBoard(input.value);
    state.showProjectSwitcher = false;
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      void refreshBoard(input.value);
      state.showProjectSwitcher = false;
    }
  });
  const closeBtn = el("button", { class: "btn btn-sm btn-subtle" }, ["收起"]);
  closeBtn.addEventListener("click", () => {
    state.showProjectSwitcher = false;
    render();
  });
  return el("div", { class: "panel-drawer" }, [
    el("div", { class: "drawer-title" }, ["切换项目目录", closeBtn]),
    el("div", { class: "inline-row" }, [input, applyBtn]),
  ]);
}

function renderCreateDrawer(board: BoardSnapshot): HTMLElement | null {
  if (!state.showCreateDrawer) return null;
  const titleInput = el("input", {
    class: "input",
    type: "text",
    value: state.createPrefill.title,
    placeholder: "例如：二期术语对齐：补充仓网与路由接口口径",
  }) as HTMLInputElement;

  const unitSelect = el("select", { class: "select" }) as HTMLSelectElement;
  const unitKeys = new Set<string>();
  for (const s of board.stages) {
    unitKeys.add(s.key);
    unitSelect.append(el("option", { value: s.key }, [`${s.label} (${s.key})`]));
  }
  for (const t of board.tasks) {
    if (t.unit && !unitKeys.has(t.unit)) {
      unitKeys.add(t.unit);
      unitSelect.append(el("option", { value: t.unit }, [t.unit]));
    }
  }
  if (!unitKeys.has("misc")) {
    unitSelect.append(el("option", { value: "misc" }, ["misc"]));
  }
  if (state.createPrefill.unit) unitSelect.value = state.createPrefill.unit;

  const statusSelect = el("select", { class: "select" }) as HTMLSelectElement;
  for (const st of ["todo", "in_progress"]) {
    statusSelect.append(el("option", { value: st }, [board.status_zh[st] || st]));
  }
  statusSelect.value = state.createPrefill.status || "todo";

  const tierSelect = el("select", { class: "select" }) as HTMLSelectElement;
  for (const tr of ["spike", "rfc", "adr"]) {
    tierSelect.append(el("option", { value: tr }, [board.tier_zh[tr] || tr]));
  }
  tierSelect.value = state.createPrefill.tier || "spike";

  const parentInput = el("input", {
    class: "input",
    type: "text",
    value: state.createPrefill.parent,
    placeholder: "可选，如 T-20261230-12",
  }) as HTMLInputElement;

  const contentInput = el("textarea", {
    class: "textarea",
    placeholder: "写明本轮阶段目标与收口标准（避免“持续维护”等无边界动词）",
  }) as HTMLTextAreaElement;
  contentInput.value = state.createPrefill.content;

  const cancelBtn = el("button", { class: "btn btn-sm btn-subtle" }, ["取消"]);
  cancelBtn.addEventListener("click", () => {
    state.showCreateDrawer = false;
    render();
  });

  const submitBtn = el("button", { class: "btn btn-sm btn-primary" }, ["创建阶段任务"]);
  submitBtn.addEventListener("click", async () => {
    const title = titleInput.value.trim();
    if (!title) {
      showToast("请填写任务标题", true);
      titleInput.focus();
      return;
    }
    submitBtn.setAttribute("disabled", "true");
    try {
      await callAppTool("why_app_create_task", {
        title,
        unit: unitSelect.value || "misc",
        status: statusSelect.value,
        tier: tierSelect.value,
        parent: parentInput.value.trim() || undefined,
        content: contentInput.value.trim(),
        project_dir: activeProjectDirArg(),
        include_archived: state.tierFilters.has("archived"),
      });
      state.showCreateDrawer = false;
      state.createPrefill = { ...DEFAULT_PREFILL };
      render();
      showToast("已创建新阶段任务");
    } catch (err) {
      showToast(`创建失败：${err instanceof Error ? err.message : String(err)}`, true);
      submitBtn.removeAttribute("disabled");
    }
  });

  return el("div", { class: "panel-drawer" }, [
    el("div", { class: "drawer-title" }, [
      state.createPrefill.parent ? `新建下一阶段任务（衔接 ${state.createPrefill.parent}）` : "新建阶段任务",
      cancelBtn,
    ]),
    el("div", { class: "form-grid" }, [
      el("div", { class: "field form-row-full" }, [el("label", {}, ["阶段任务标题（须有本轮边界）"]), titleInput]),
      el("div", { class: "field" }, [el("label", {}, ["所属模块"]), unitSelect]),
      el("div", { class: "field" }, [el("label", {}, ["前序父卡（可选）"]), parentInput]),
      el("div", { class: "field" }, [el("label", {}, ["初始状态"]), statusSelect]),
      el("div", { class: "field" }, [el("label", {}, ["生命周期"]), tierSelect]),
      el("div", { class: "field form-row-full" }, [el("label", {}, ["本轮目标 / 收口口径"]), contentInput]),
    ]),
    el("div", { class: "inline-row", style: "justify-content:flex-end" }, [submitBtn]),
  ]);
}

function renderFilterBar(board: BoardSnapshot, visible: TaskItem[]): HTMLElement {
  const c = board.counts || {};
  const closeoutCnt = (c.in_progress || 0) + (c.pending_review || 0);
  const openCnt = board.tasks.filter((t) => t.status !== "done").length;
  const todoCnt = board.tasks.filter((t) => t.status === "todo" && !t.assignee).length;

  const tabDefs: Array<{ id: ViewTab; label: string }> = [
    { id: "closeout", label: `待收口 (${closeoutCnt})` },
    { id: "open", label: `全部未完成 (${openCnt})` },
    { id: "todo", label: `待认领 (${todoCnt})` },
    { id: "done", label: `已完成 (${c.done || 0})` },
    { id: "all", label: `全部 (${board.tasks.length})` },
  ];

  const tabsEl = el("div", { class: "tabs" }, tabDefs.map((td) => {
    const b = el("button", { class: state.tab === td.id ? "tab active" : "tab" }, [td.label]);
    b.addEventListener("click", () => {
      state.tab = td.id;
      render();
    });
    return b;
  }));

  const searchInput = el("input", {
    class: "input search-input",
    type: "search",
    value: state.search,
    placeholder: "搜索标题 / ID / 内容…",
  }) as HTMLInputElement;
  searchInput.addEventListener("input", () => {
    state.search = searchInput.value;
    renderCardsOnly();
  });

  const moduleSelect = el("select", { class: "select module-select" }) as HTMLSelectElement;
  moduleSelect.append(el("option", { value: "" }, ["所有模块"]));
  const seenMods = new Set<string>();
  for (const t of board.tasks) {
    if (t.module && !seenMods.has(t.module)) {
      seenMods.add(t.module);
      moduleSelect.append(el("option", { value: t.module }, [t.module]));
    }
  }
  moduleSelect.value = state.moduleFilter;
  moduleSelect.addEventListener("change", () => {
    state.moduleFilter = moduleSelect.value;
    render();
  });

  const tierChips = el("div", { class: "tier-chips" }, [
    ...["adr", "rfc", "spike", "archived"].map((tr) => {
      const active = state.tierFilters.has(tr);
      const chip = el("button", {
        class: active ? `chip active tier-${tr}` : "chip",
        type: "button",
      }, [board.tier_zh[tr] || tr]);
      chip.addEventListener("click", async () => {
        if (state.tierFilters.has(tr)) {
          state.tierFilters.delete(tr);
          render();
        } else {
          state.tierFilters.add(tr);
          if (tr === "archived" && !board.tasks.some((t) => t.tier === "archived")) {
            await refreshBoard();
          } else {
            render();
          }
        }
      });
      return chip;
    }),
    el("label", { class: "select-all-label" }, [
      (() => {
        const cb = el("input", { type: "checkbox" }) as HTMLInputElement;
        cb.checked = visible.length > 0 && visible.every((t) => state.selected.has(t.id));
        cb.addEventListener("change", () => {
          if (cb.checked) {
            for (const t of visible) state.selected.add(t.id);
          } else {
            for (const t of visible) state.selected.delete(t.id);
          }
          render();
        });
        return cb;
      })(),
      `全选当前 (${visible.length})`,
    ]),
  ]);

  return el("div", { class: "filter-bar" }, [
    tabsEl,
    el("div", { class: "filter-controls" }, [searchInput, moduleSelect]),
    tierChips,
  ]);
}

function renderCard(board: BoardSnapshot, t: TaskItem): HTMLElement {
  const isSelected = state.selected.has(t.id);
  const isBusy = state.busyIds.has(t.id) || state.batchBusy;
  const isExpanded = state.expanded.has(t.id);

  const cb = el("input", { type: "checkbox", class: "card-check" }) as HTMLInputElement;
  cb.checked = isSelected;
  cb.addEventListener("change", () => {
    if (cb.checked) state.selected.add(t.id);
    else state.selected.delete(t.id);
    render();
  });

  const badges: HTMLElement[] = [];
  if (t.assignee) {
    badges.push(el("span", { class: "badge" }, [`@${t.assignee}`]));
  }
  if (t.drift && t.drift.length > 0) {
    const hasMissing = t.drift.some((d) => d.kind === "missing");
    badges.push(el("span", { class: hasMissing ? "badge badge-err" : "badge badge-warn" }, [
      hasMissing ? "文件缺失" : "文件已变动",
    ]));
  }
  if (t.lag && t.lag.behind_latest_days > 0) {
    badges.push(el("span", { class: "badge badge-warn" }, [`滞后 ${t.lag.behind_latest_days} 天`]));
  }

  const contentText = (t.effective_content || t.content || t.purpose || "").trim();
  const contentEl = contentText
    ? el("div", { class: isExpanded ? "card-content expanded" : "card-content", title: "点击展开/收起" }, [contentText])
    : null;
  contentEl?.addEventListener("click", () => {
    if (state.expanded.has(t.id)) state.expanded.delete(t.id);
    else state.expanded.add(t.id);
    contentEl.className = state.expanded.has(t.id) ? "card-content expanded" : "card-content";
  });

  const delivRow = (t.deliverables && t.deliverables.length > 0)
    ? el("div", { class: "deliv-row" }, t.deliverables.map((d) => {
        const chip = el("button", { class: "deliv-chip", type: "button", title: d.url }, [`↗ ${d.label}`]);
        chip.addEventListener("click", () => void openDeliverable(d.url));
        return chip;
      }))
    : null;

  const statusSel = el("select", { class: "select compact-select", "aria-label": "任务状态" }) as HTMLSelectElement;
  for (const st of board.statuses) {
    statusSel.append(el("option", { value: st }, [board.status_zh[st] || st]));
  }
  statusSel.value = t.status;
  statusSel.addEventListener("change", () => {
    void updateTask(t.id, { status: statusSel.value }, `${t.id} → ${board.status_zh[statusSel.value] || statusSel.value}`);
  });

  const tierSel = el("select", { class: "select compact-select", "aria-label": "生命周期" }) as HTMLSelectElement;
  for (const tr of board.tiers) {
    tierSel.append(el("option", { value: tr }, [board.tier_zh[tr] || tr]));
  }
  tierSel.value = t.tier;
  tierSel.addEventListener("change", () => {
    void updateTask(t.id, { tier: tierSel.value }, `${t.id} → ${board.tier_zh[tierSel.value] || tierSel.value}`);
  });

  const primaryBtn = t.status !== "done"
    ? el("button", { class: "btn btn-sm btn-success", type: "button" }, ["✓ 标为已完成"])
    : el("button", { class: "btn btn-sm", type: "button" }, ["+ 下阶段新卡"]);

  primaryBtn.addEventListener("click", () => {
    if (t.status !== "done") {
      void updateTask(t.id, { status: "done" }, `已收口 ${t.id}`);
    } else {
      openCreateDrawer({
        title: `${t.title}（新阶段）`,
        unit: t.unit,
        parent: t.id,
        status: "todo",
        tier: "spike",
        content: "",
      });
    }
  });

  const canMsg = Boolean(hostCapabilities.message);
  const msgBtn = canMsg
    ? el("button", { class: "btn btn-sm btn-subtle", type: "button", title: "发给当前对话让 AI 处理" }, ["发给对话"])
    : null;
  msgBtn?.addEventListener("click", () => {
    void app.sendMessage({
      role: "user",
      content: [{ type: "text", text: `请查看并处理任务卡片「${t.title}」（${t.id}，当前状态：${t.status_zh}）。` }],
    });
  });

  return el("div", {
    class: `card${isSelected ? " selected" : ""}${isBusy ? " busy" : ""}`,
  }, [
    el("div", { class: "card-top" }, [
      cb,
      el("div", { class: "card-main" }, [
        el("div", { class: "card-title-row" }, [
          el("span", { class: "card-title" }, [t.title]),
          el("span", { class: "card-id" }, [t.id]),
          ...badges,
        ]),
        contentEl,
        delivRow,
      ]),
    ]),
    el("div", { class: "card-controls" }, [
      statusSel,
      tierSel,
      el("div", { class: "card-actions-right" }, [msgBtn, primaryBtn]),
    ]),
  ]);
}

function buildGroupsNode(board: BoardSnapshot, visible: TaskItem[]): HTMLElement {
  if (!board.has_store && board.tasks.length === 0) {
    const known = (board.known_projects || []).filter((kp) => kp.path !== board.project_dir);
    const quickRow = known.length > 0
      ? el("div", { class: "quick-proj-row" }, known.map((kp) => {
          const btn = el("button", { class: "btn btn-sm btn-primary", type: "button", title: kp.path }, [
            `切换到 ${kp.name}`,
          ]);
          btn.addEventListener("click", () => void refreshBoard(kp.path));
          return btn;
        }))
      : null;
    return el("div", { class: "empty-state" }, [
      el("div", {}, [
        `当前目录（${board.project_dir}）尚未初始化 .whylog 看板。点击右上角「切换项目」可选择其他项目目录，或直接「+ 新建阶段任务」开始记录。`,
      ]),
      quickRow,
    ]);
  }
  if (visible.length === 0) {
    return el("div", { class: "empty-state" }, ["当前筛选条件下没有任务卡片。"]);
  }

  const byMod = new Map<string, TaskItem[]>();
  for (const t of visible) {
    const key = t.module || t.unit || "未分组";
    const arr = byMod.get(key) || [];
    arr.push(t);
    byMod.set(key, arr);
  }

  return el("div", { class: "groups", id: "cow-groups" }, [...byMod.entries()].map(([mod, items]) =>
    el("div", { class: "group" }, [
      el("div", { class: "group-header" }, [
        el("span", {}, [mod]),
        el("span", { class: "group-count" }, [String(items.length)]),
      ]),
      ...items.map((t) => renderCard(board, t)),
    ]),
  ));
}

function renderCardsOnly() {
  const board = state.board;
  const old = document.getElementById("cow-groups");
  if (!board || !old) {
    render();
    return;
  }
  const next = buildGroupsNode(board, filteredTasks());
  old.replaceWith(next);
}

function renderBatchBar(): HTMLElement {
  const n = state.selected.size;
  const bar = el("div", { class: n > 0 ? "batch-bar" : "batch-bar hidden" });
  if (n === 0) return bar;

  const doneBtn = el("button", {
    class: "btn btn-sm btn-success",
    type: "button",
    disabled: state.batchBusy,
  }, ["✓ 批量标为已完成"]);
  doneBtn.addEventListener("click", () => void batchUpdate({ status: "done" }, "已批量标为已完成"));

  const doneAdrBtn = el("button", {
    class: "btn btn-sm btn-primary",
    type: "button",
    disabled: state.batchBusy,
  }, ["✓ 完成并升 ADR"]);
  doneAdrBtn.addEventListener("click", () => void batchUpdate({ status: "done", tier: "adr" }, "已批量完成并升 ADR"));

  const adrBtn = el("button", {
    class: "btn btn-sm",
    type: "button",
    disabled: state.batchBusy,
  }, ["★ 批量升为 ADR"]);
  adrBtn.addEventListener("click", () => void batchUpdate({ tier: "adr" }, "已批量升为 ADR"));

  const clearBtn = el("button", { class: "btn btn-sm btn-subtle", type: "button" }, ["取消选择"]);
  clearBtn.addEventListener("click", () => {
    state.selected.clear();
    render();
  });

  bar.append(
    el("span", { class: "batch-count" }, [`已选 ${n} 项`]),
    el("div", { class: "batch-buttons" }, [doneBtn, doneAdrBtn, adrBtn, clearBtn]),
  );
  return bar;
}

function render() {
  const root = document.getElementById("app");
  if (!root) return;
  const board = state.board;
  if (!board) {
    root.replaceChildren(el("div", { class: "loading-state" }, ["正在加载看板数据…"]));
    return;
  }

  const visible = filteredTasks();
  const header = renderHeader(board);
  const headerBtns = header.querySelectorAll(".header-actions button");
  headerBtns[0]?.addEventListener("click", () => {
    state.showProjectSwitcher = !state.showProjectSwitcher;
    render();
  });
  headerBtns[1]?.addEventListener("click", () => void refreshBoard());
  headerBtns[2]?.addEventListener("click", () => openCreateDrawer());

  const children: Node[] = [header];
  const sw = renderProjectSwitcher(board);
  if (sw) children.push(sw);
  const cd = renderCreateDrawer(board);
  if (cd) children.push(cd);
  children.push(renderFilterBar(board, visible));
  children.push(buildGroupsNode(board, visible));
  children.push(renderBatchBar());
  root.replaceChildren(...children);
}

// Register handlers BEFORE connect() so no initial notification is missed.
app.ontoolinput = () => {
  if (!state.board) render();
};

app.ontoolresult = (result) => {
  receivedResult = true;
  const board = parseToolPayload(result);
  if (board) {
    state.board = board;
    applyInitialFilter(board);
    render();
  }
};

app.onhostcontextchanged = (ctx) => {
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
};

async function init() {
  await app.connect();
  hostCapabilities = (app.getHostCapabilities() as Record<string, unknown>) || {};
  const ctx = app.getHostContext();
  if (ctx?.theme) applyDocumentTheme(ctx.theme);
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);

  // Fallback load if the host opened/reloaded the view without re-delivering toolresult.
  window.setTimeout(() => {
    if (!receivedResult && !state.board) {
      void refreshBoard();
    }
  }, 300);
}

void init();
