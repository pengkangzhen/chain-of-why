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

interface TaskChild {
  id: string;
  title: string;
  tier: string;
  status: string;
  quadrant: string;
}

interface TaskItem {
  id: string;
  title: string;
  status: string;
  status_zh: string;
  tier: string;
  tier_zh: string;
  quadrant: string;
  quadrant_zh: string;
  unit: string;
  module: string;
  content: string;
  effective_content: string;
  purpose: string;
  parent?: string | null;
  children?: TaskChild[];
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
  quadrants: string[];
  quadrant_zh: Record<string, string>;
  quadrant_counts: Record<string, number>;
  statuses: string[];
  status_zh: Record<string, string>;
  tiers: string[];
  tier_zh: Record<string, string>;
  counts: Record<string, number>;
  tasks: TaskItem[];
  initial_filter?: {
    quadrant?: string;
    status?: string;
    tier?: string;
    unit?: string;
  };
}

type ViewTab = "all" | "delivered" | "spike_done" | "planned" | "shelved";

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
  search: string;
  selected: Set<string>;
  drawerTaskId: string | null;
  returnToDrawerId: string | null;
  highlightedId: string | null;
  highlightTimer: number | null;
  busyIds: Set<string>;
  batchBusy: boolean;
  initialFilterApplied: boolean;
  toastTimer: number | null;
}

const DEFAULT_PREFILL = {
  title: "",
  unit: "",
  parent: "",
  status: "planned",
  tier: "spike",
  content: "",
};

const QUAD_ZH_FALLBACK: Record<string, string> = {
  delivered: "正式交付",
  spike_done: "探索已完成",
  planned: "计划要做",
  shelved: "想过未落地",
};

const state: UiState = {
  board: null,
  projectDirOverride: "",
  showProjectSwitcher: false,
  showCreateDrawer: false,
  createPrefill: { ...DEFAULT_PREFILL },
  tab: "all",
  moduleFilter: "",
  search: "",
  selected: new Set(),
  drawerTaskId: null,
  returnToDrawerId: null,
  highlightedId: null,
  highlightTimer: null,
  busyIds: new Set(),
  batchBusy: false,
  initialFilterApplied: false,
  toastTimer: null,
};

const app = new App({ name: "Chain of Why", version: "2.0.0" }, {});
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

function taskQuad(t: { quadrant?: string; status: string; tier: string }): string {
  if (t.quadrant) return t.quadrant;
  if (t.status === "shelved") return "shelved";
  if (t.status === "planned") return "planned";
  return t.tier === "deliverable" ? "delivered" : "spike_done";
}

function quadLabel(board: BoardSnapshot, q: string): string {
  return board.quadrant_zh?.[q] || QUAD_ZH_FALLBACK[q] || q;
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
  if (f?.unit) {
    state.moduleFilter = f.unit;
  }
  const q = f?.quadrant?.trim();
  if (q === "delivered" || q === "spike_done" || q === "planned" || q === "shelved") {
    state.tab = q;
    return;
  }
  const st = f?.status?.trim();
  const tr = f?.tier?.trim();
  if (st === "planned") state.tab = "planned";
  else if (st === "shelved") state.tab = "shelved";
  else if (st === "done" && tr === "deliverable") state.tab = "delivered";
  else if (st === "done" || tr === "spike") state.tab = "spike_done";
  else if (tr === "deliverable") state.tab = "delivered";
  else state.tab = "all";
}

function filteredTasks(): TaskItem[] {
  const board = state.board;
  if (!board) return [];
  const q = state.search.trim().toLowerCase();
  return board.tasks.filter((t) => {
    const tq = taskQuad(t);
    if (state.tab !== "all" && tq !== state.tab) return false;
    if (state.moduleFilter) {
      if (t.module !== state.moduleFilter && !t.unit.startsWith(state.moduleFilter)) return false;
    }
    if (q) {
      const hay = `${t.id} ${t.title} ${t.effective_content} ${t.module} ${t.unit} ${t.parent || ""}`.toLowerCase();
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
      state.drawerTaskId = null;
      state.initialFilterApplied = false;
    }
    await callAppTool("why_app_board_state", {
      project_dir: projectDir !== undefined ? (projectDir.trim() || undefined) : activeProjectDirArg(),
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
    });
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

function quickButtonsForTask(t: TaskItem, disabled: boolean): HTMLElement[] {
  const q = taskQuad(t);
  if (q === "planned") {
    const doneBtn = el("button", { class: "btn btn-sm btn-success", type: "button", disabled }, ["✓ 已落地"]);
    doneBtn.addEventListener("click", () => void updateTask(t.id, { status: "done" }, `已落地 ${t.id}`));
    const shelveBtn = el("button", { class: "btn btn-sm btn-warn", type: "button", disabled }, ["⏸ 暂未落地"]);
    shelveBtn.addEventListener("click", () => void updateTask(t.id, { status: "shelved", tier: "spike" }, `已标为想过未落地 ${t.id}`));
    return [doneBtn, shelveBtn];
  }
  if (q === "spike_done") {
    const promoteBtn = el("button", { class: "btn btn-sm btn-success", type: "button", disabled }, ["★ 设为对外交付"]);
    promoteBtn.addEventListener("click", () => void updateTask(t.id, { tier: "deliverable", status: "done" }, `${t.id} 已设为正式交付`));
    return [promoteBtn];
  }
  if (q === "delivered") {
    const demoteBtn = el("button", { class: "btn btn-sm", type: "button", disabled }, ["↩ 降为 Spike"]);
    demoteBtn.addEventListener("click", () => void updateTask(t.id, { tier: "spike" }, `${t.id} 已降为 Spike`));
    return [demoteBtn];
  }
  const replanBtn = el("button", { class: "btn btn-sm", type: "button", disabled }, ["↻ 重新计划"]);
  replanBtn.addEventListener("click", () => void updateTask(t.id, { status: "planned" }, `${t.id} 已重新列入计划要做`));
  return [replanBtn];
}

function openTaskDrawer(taskId: string) {
  const target = state.board?.tasks.find((x) => x.id === taskId);
  if (!target) {
    showToast(`未找到卡片：${taskId}`, true);
    return;
  }
  state.drawerTaskId = taskId;
  render();
}

function closeTaskDrawer() {
  if (!state.drawerTaskId) return;
  state.drawerTaskId = null;
  render();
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
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function openCreateFromDrawer(parentTask: TaskItem) {
  state.returnToDrawerId = parentTask.id;
  state.drawerTaskId = null;
  openCreateDrawer({
    title: "",
    unit: parentTask.unit,
    parent: parentTask.id,
    status: "planned",
    tier: "spike",
    content: "",
  });
}

function getChildrenForTask(board: BoardSnapshot, t: TaskItem): TaskChild[] {
  if (Array.isArray(t.children)) return t.children;
  return board.tasks
    .filter((x) => x.parent === t.id)
    .map((x) => ({
      id: x.id,
      title: x.title,
      tier: x.tier,
      status: x.status,
      quadrant: taskQuad(x),
    }));
}

function renderTaskDrawer(board: BoardSnapshot): HTMLElement | null {
  if (!state.drawerTaskId) return null;
  const taskById = new Map<string, TaskItem>(board.tasks.map((x) => [x.id, x]));
  const cur = taskById.get(state.drawerTaskId);
  if (!cur) return null;

  const isBusy = state.busyIds.has(cur.id) || state.batchBusy;
  const curQuad = taskQuad(cur);

  // Breadcrumbs
  const crumbs: HTMLElement[] = [];
  const rootBtn = el("button", { type: "button", class: "td-crumb" }, ["看板"]);
  rootBtn.addEventListener("click", closeTaskDrawer);
  crumbs.push(rootBtn);
  const chain: TaskItem[] = [];
  const seen = new Set<string>([cur.id]);
  let p = (cur.parent || "").trim();
  while (p && taskById.has(p) && !seen.has(p)) {
    seen.add(p);
    const anc = taskById.get(p)!;
    chain.unshift(anc);
    p = (anc.parent || "").trim();
  }
  for (const anc of chain) {
    crumbs.push(el("span", { class: "td-sep" }, ["›"]));
    const ancBtn = el("button", { type: "button", class: "td-crumb", title: `${anc.id} · ${anc.title}` }, [anc.title]);
    ancBtn.addEventListener("click", () => openTaskDrawer(anc.id));
    crumbs.push(ancBtn);
  }
  crumbs.push(el("span", { class: "td-sep" }, ["›"]));
  crumbs.push(el("span", { class: "td-crumb is-cur", title: `${cur.id} · ${cur.title}` }, [cur.title]));

  const closeBtn = el("button", { type: "button", class: "btn btn-sm btn-subtle td-close", title: "关闭（Esc）" }, ["×"]);
  closeBtn.addEventListener("click", closeTaskDrawer);

  const heroBadges: HTMLElement[] = [
    el("span", { class: `q-badge q-${curQuad}` }, [quadLabel(board, curQuad)]),
    el("span", { class: "badge" }, [cur.module || cur.unit]),
    el("span", { class: "card-id" }, [cur.id]),
  ];
  if (cur.drift && cur.drift.length > 0) {
    const hasMissing = cur.drift.some((d) => d.kind === "missing");
    heroBadges.push(el("span", { class: hasMissing ? "badge badge-err" : "badge badge-warn" }, [
      hasMissing ? "文件缺失" : "文件已变动",
    ]));
  }
  if (cur.lag && cur.lag.behind_latest_days > 0) {
    heroBadges.push(el("span", { class: "badge badge-warn" }, [`滞后 ${cur.lag.behind_latest_days} 天`]));
  }

  const contentText = (cur.effective_content || cur.content || cur.purpose || "").trim();
  const delivRow = (cur.deliverables && cur.deliverables.length > 0)
    ? el("div", { class: "deliv-row" }, cur.deliverables.map((d) => {
        const chip = el("button", { type: "button", class: "deliv-chip", title: d.url }, [`↗ ${d.label}`]);
        chip.addEventListener("click", () => void openDeliverable(d.url));
        return chip;
      }))
    : null;

  const statusSel = el("select", { class: "select compact-select", "aria-label": "落地状态", disabled: isBusy }) as HTMLSelectElement;
  for (const st of board.statuses) {
    statusSel.append(el("option", { value: st }, [board.status_zh[st] || st]));
  }
  statusSel.value = cur.status;
  statusSel.addEventListener("change", () => {
    void updateTask(cur.id, { status: statusSel.value }, `${cur.id} → ${board.status_zh[statusSel.value] || statusSel.value}`);
  });

  const tierSel = el("select", { class: "select compact-select", "aria-label": "交付边界", disabled: isBusy }) as HTMLSelectElement;
  for (const tr of board.tiers) {
    tierSel.append(el("option", { value: tr }, [board.tier_zh[tr] || tr]));
  }
  tierSel.value = cur.tier;
  tierSel.addEventListener("change", () => {
    void updateTask(cur.id, { tier: tierSel.value }, `${cur.id} → ${board.tier_zh[tierSel.value] || tierSel.value}`);
  });

  const canMsg = Boolean(hostCapabilities.message);
  const msgBtn = canMsg
    ? el("button", { type: "button", class: "btn btn-sm btn-subtle" }, ["发给对话"])
    : null;
  msgBtn?.addEventListener("click", () => {
    void app.sendMessage({
      role: "user",
      content: [{ type: "text", text: `请查看并处理卡片「${cur.title}」（${cur.id}，当前象限：${quadLabel(board, curQuad)}）。` }],
    });
  });

  const kids = getChildrenForTask(board, cur);
  const doneKids = kids.filter((k) => k.status === "done").length;

  const addChildBtn = el("button", { type: "button", class: "btn btn-sm btn-primary" }, ["+ 裂变子任务"]);
  addChildBtn.addEventListener("click", () => openCreateFromDrawer(cur));

  const subSectionBody: HTMLElement = kids.length === 0
    ? el("div", { class: "td-empty" }, [
        el("div", {}, ["该卡片下暂无子任务卡片"]),
        (() => {
          const b = el("button", { type: "button", class: "btn btn-sm" }, ["+ 裂变子任务"]);
          b.addEventListener("click", () => openCreateFromDrawer(cur));
          return b;
        })(),
      ])
    : el("div", { class: "td-sublist" }, kids.map((ch) => {
        const full = taskById.get(ch.id);
        const chBusy = state.busyIds.has(ch.id) || state.batchBusy;
        const chQuad = taskQuad(ch);
        const desc = full ? (full.effective_content || full.content || full.purpose || "").trim() : "";
        const nestedCount = full ? getChildrenForTask(board, full).length : 0;

        const subCard = el("div", { class: `td-subcard q-${chQuad}${chBusy ? " busy" : ""}` });
        subCard.addEventListener("click", (e) => {
          if ((e.target as HTMLElement).closest("button, a, input, select")) return;
          openTaskDrawer(ch.id);
        });

        const subDelivs = (full?.deliverables || []).map((d) => {
          const chip = el("button", { type: "button", class: "deliv-chip deliv-chip-xs", title: d.url }, [`↗ ${d.label}`]);
          chip.addEventListener("click", () => void openDeliverable(d.url));
          return chip;
        });

        const nestedBadge = nestedCount > 0
          ? (() => {
              const nb = el("button", { type: "button", class: "badge badge-fork" }, [`⎇ 子任务 ${nestedCount} →`]);
              nb.addEventListener("click", () => openTaskDrawer(ch.id));
              return nb;
            })()
          : null;

        const enterBtn = el("button", { type: "button", class: "btn btn-xs" }, ["进入子卡 →"]);
        enterBtn.addEventListener("click", () => openTaskDrawer(ch.id));

        const subActBtns = full ? quickButtonsForTask(full, chBusy) : [];

        subCard.append(
          el("div", { class: "td-sub-top" }, [
            el("div", { class: "td-sub-title-wrap" }, [
              el("span", { class: `sub-dot q-${chQuad}`, title: quadLabel(board, chQuad) }),
              el("span", { class: "td-sub-title" }, [ch.title]),
            ]),
            el("span", { class: "card-id" }, [ch.id]),
          ]),
          el("div", { class: "td-sub-pills" }, [
            el("span", { class: `q-badge q-${chQuad}` }, [quadLabel(board, chQuad)]),
            nestedBadge,
          ]),
          desc ? el("div", { class: "td-sub-desc" }, [desc]) : null,
          subDelivs.length > 0 ? el("div", { class: "deliv-row" }, subDelivs) : null,
          el("div", { class: "td-sub-foot" }, [
            enterBtn,
            el("div", { class: "card-actions-right" }, subActBtns),
          ]),
        );
        return subCard;
      }));

  const backdrop = el("div", { class: "td-backdrop" });
  backdrop.addEventListener("click", closeTaskDrawer);

  const panel = el("aside", { class: "td-panel", "aria-label": "子任务详情面板" }, [
    el("div", { class: "td-head" }, [
      el("nav", { class: "td-crumbs" }, crumbs),
      closeBtn,
    ]),
    el("div", { class: "td-body" }, [
      el("section", { class: `td-hero${isBusy ? " busy" : ""}` }, [
        el("h2", { class: "td-hero-title" }, [cur.title]),
        el("div", { class: "td-sub-pills" }, heroBadges),
        contentText ? el("div", { class: "td-hero-desc" }, [contentText]) : null,
        delivRow,
        el("div", { class: "td-hero-acts" }, [
          statusSel,
          tierSel,
          el("div", { class: "card-actions-right" }, [msgBtn, ...quickButtonsForTask(cur, isBusy)]),
        ]),
      ]),
      el("section", { class: "td-sub-sec" }, [
        el("div", { class: "td-sub-head" }, [
          el("div", { class: "td-sub-head-l" }, [
            el("h3", {}, [`子任务卡片 (${kids.length})`]),
            kids.length > 0 ? el("span", { class: "td-sub-prog" }, [`已落地 ${doneKids}/${kids.length}`]) : null,
          ]),
          el("div", { class: "td-sub-head-r" }, [addChildBtn]),
        ]),
        subSectionBody,
      ]),
    ]),
  ]);

  return el("div", { class: "td-overlay" }, [backdrop, panel]);
}

function renderHeader(board: BoardSnapshot): HTMLElement {
  const qc = board.quadrant_counts || {};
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
        el("span", { class: "stat-pill is-delivered" }, ["正式交付 ", el("strong", {}, [String(qc.delivered || 0)])]),
        el("span", { class: "stat-pill is-spike_done" }, ["探索已完成 ", el("strong", {}, [String(qc.spike_done || 0)])]),
        el("span", { class: "stat-pill is-planned" }, ["计划要做 ", el("strong", {}, [String(qc.planned || 0)])]),
        el("span", { class: "stat-pill is-shelved" }, ["想过未落地 ", el("strong", {}, [String(qc.shelved || 0)])]),
      ]),
    ]),
    el("div", { class: "header-actions" }, [
      el("button", { class: "btn btn-sm btn-subtle", title: "手动输入项目目录" }, ["切换项目"]),
      el("button", { class: "btn btn-sm", title: "刷新看板" }, ["↻ 刷新"]),
      el("button", { class: "btn btn-sm btn-primary" }, ["+ 新建卡片"]),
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
    placeholder: "简洁描述任务或想法",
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
  for (const st of board.statuses) {
    statusSelect.append(el("option", { value: st }, [board.status_zh[st] || st]));
  }
  statusSelect.value = state.createPrefill.status || "planned";

  const tierSelect = el("select", { class: "select" }) as HTMLSelectElement;
  for (const tr of board.tiers) {
    tierSelect.append(el("option", { value: tr }, [board.tier_zh[tr] || tr]));
  }
  tierSelect.value = state.createPrefill.tier || "spike";

  const presets = [
    { quad: "planned", label: "计划要做", status: "planned", tier: "spike" },
    { quad: "spike_done", label: "探索已完成", status: "done", tier: "spike" },
    { quad: "delivered", label: "正式交付", status: "done", tier: "deliverable" },
    { quad: "shelved", label: "想过未落地", status: "shelved", tier: "spike" },
  ];
  const presetRow = el("div", { class: "preset-row" }, presets.map((pr) => {
    const curQ = taskQuad({ status: statusSelect.value, tier: tierSelect.value });
    const b = el("button", {
      type: "button",
      class: curQ === pr.quad ? `chip active q-${pr.quad}` : "chip",
    }, [pr.label]);
    b.addEventListener("click", () => {
      statusSelect.value = pr.status;
      tierSelect.value = pr.tier;
      state.createPrefill.status = pr.status;
      state.createPrefill.tier = pr.tier;
      render();
    });
    return b;
  }));

  const parentInput = el("input", {
    class: "input",
    type: "text",
    value: state.createPrefill.parent,
    placeholder: "可选，如 T-20261230-12",
  }) as HTMLInputElement;

  const contentInput = el("textarea", {
    class: "textarea",
    placeholder: "结论、想法或未落地原因",
  }) as HTMLTextAreaElement;
  contentInput.value = state.createPrefill.content;

  const cancelBtn = el("button", { class: "btn btn-sm btn-subtle" }, ["取消"]);
  cancelBtn.addEventListener("click", () => {
    state.showCreateDrawer = false;
    if (state.returnToDrawerId) {
      state.drawerTaskId = state.returnToDrawerId;
      state.returnToDrawerId = null;
    }
    render();
  });

  const submitBtn = el("button", { class: "btn btn-sm btn-primary" }, ["创建卡片"]);
  submitBtn.addEventListener("click", async () => {
    const title = titleInput.value.trim();
    if (!title) {
      showToast("请填写标题", true);
      titleInput.focus();
      return;
    }
    const parentId = parentInput.value.trim();
    submitBtn.setAttribute("disabled", "true");
    try {
      await callAppTool("why_app_create_task", {
        title,
        unit: unitSelect.value || "misc",
        status: statusSelect.value,
        tier: tierSelect.value,
        parent: parentId || undefined,
        content: contentInput.value.trim(),
        project_dir: activeProjectDirArg(),
      });
      const reopenId = parentId || state.returnToDrawerId;
      state.returnToDrawerId = null;
      if (reopenId) {
        state.drawerTaskId = reopenId;
      }
      state.showCreateDrawer = false;
      state.createPrefill = { ...DEFAULT_PREFILL };
      render();
      showToast("已创建卡片");
    } catch (err) {
      showToast(`创建失败：${err instanceof Error ? err.message : String(err)}`, true);
      submitBtn.removeAttribute("disabled");
    }
  });

  return el("div", { class: "panel-drawer" }, [
    el("div", { class: "drawer-title" }, [
      state.createPrefill.parent ? `新建子任务（派生自 ${state.createPrefill.parent}）` : "新建卡片",
      cancelBtn,
    ]),
    presetRow,
    el("div", { class: "form-grid" }, [
      el("div", { class: "field form-row-full" }, [el("label", {}, ["标题"]), titleInput]),
      el("div", { class: "field" }, [el("label", {}, ["所属模块"]), unitSelect]),
      el("div", { class: "field" }, [el("label", {}, ["前序父卡（可选）"]), parentInput]),
      el("div", { class: "field" }, [el("label", {}, ["落地状态"]), statusSelect]),
      el("div", { class: "field" }, [el("label", {}, ["交付边界"]), tierSelect]),
      el("div", { class: "field form-row-full" }, [el("label", {}, ["内容 / 结论 / 未落地原因"]), contentInput]),
    ]),
    el("div", { class: "inline-row", style: "justify-content:flex-end" }, [submitBtn]),
  ]);
}

function renderFilterBar(board: BoardSnapshot, visible: TaskItem[]): HTMLElement {
  const qc = board.quadrant_counts || {};
  const tabDefs: Array<{ id: ViewTab; label: string }> = [
    { id: "all", label: `全部 (${board.tasks.length})` },
    { id: "delivered", label: `正式交付 (${qc.delivered || 0})` },
    { id: "spike_done", label: `探索已完成 (${qc.spike_done || 0})` },
    { id: "planned", label: `计划要做 (${qc.planned || 0})` },
    { id: "shelved", label: `想过未落地 (${qc.shelved || 0})` },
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

  const selectAllLabel = el("label", { class: "select-all-label" }, [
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
    `全选 (${visible.length})`,
  ]);

  return el("div", { class: "filter-bar" }, [
    tabsEl,
    el("div", { class: "filter-controls" }, [searchInput, moduleSelect, selectAllLabel]),
  ]);
}

function renderCard(board: BoardSnapshot, t: TaskItem, taskById: Map<string, TaskItem>): HTMLElement {
  const isSelected = state.selected.has(t.id);
  const isBusy = state.busyIds.has(t.id) || state.batchBusy;
  const isInspecting = state.drawerTaskId === t.id;
  const q = taskQuad(t);

  const cb = el("input", { type: "checkbox", class: "card-check" }) as HTMLInputElement;
  cb.checked = isSelected;
  cb.addEventListener("change", () => {
    if (cb.checked) state.selected.add(t.id);
    else state.selected.delete(t.id);
    render();
  });

  const badges: HTMLElement[] = [
    el("span", { class: `q-badge q-${q}` }, [quadLabel(board, q)]),
  ];
  const parentId = (t.parent || "").trim();
  if (parentId) {
    const parentTask = taskById.get(parentId);
    const parentBadge = el("button", {
      type: "button",
      class: "badge badge-parent",
      title: `派生自：${parentTask ? parentTask.title : parentId}（点击打开父卡）`,
    }, [`↳ ${parentId}`]);
    parentBadge.addEventListener("click", () => openTaskDrawer(parentId));
    badges.push(parentBadge);
  }
  const kids = getChildrenForTask(board, t);
  if (kids.length > 0) {
    const forkBadge = el("button", {
      type: "button",
      class: "badge badge-fork",
      title: "点击在右侧面板查看子任务卡片",
    }, [`⎇ 子任务 ${kids.length}`]);
    forkBadge.addEventListener("click", () => openTaskDrawer(t.id));
    badges.push(forkBadge);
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
    ? el("div", { class: "card-content", title: "点击卡片查看详情与子任务" }, [contentText])
    : null;

  const delivRow = (t.deliverables && t.deliverables.length > 0)
    ? el("div", { class: "deliv-row" }, t.deliverables.map((d) => {
        const chip = el("button", { class: "deliv-chip", type: "button", title: d.url }, [`↗ ${d.label}`]);
        chip.addEventListener("click", () => void openDeliverable(d.url));
        return chip;
      }))
    : null;

  const statusSel = el("select", { class: "select compact-select", "aria-label": "落地状态", disabled: isBusy }) as HTMLSelectElement;
  for (const st of board.statuses) {
    statusSel.append(el("option", { value: st }, [board.status_zh[st] || st]));
  }
  statusSel.value = t.status;
  statusSel.addEventListener("change", () => {
    void updateTask(t.id, { status: statusSel.value }, `${t.id} → ${board.status_zh[statusSel.value] || statusSel.value}`);
  });

  const tierSel = el("select", { class: "select compact-select", "aria-label": "交付边界", disabled: isBusy }) as HTMLSelectElement;
  for (const tr of board.tiers) {
    tierSel.append(el("option", { value: tr }, [board.tier_zh[tr] || tr]));
  }
  tierSel.value = t.tier;
  tierSel.addEventListener("change", () => {
    void updateTask(t.id, { tier: tierSel.value }, `${t.id} → ${board.tier_zh[tierSel.value] || tierSel.value}`);
  });

  const canMsg = Boolean(hostCapabilities.message);
  const msgBtn = canMsg
    ? el("button", { class: "btn btn-sm btn-subtle", type: "button", title: "发给当前对话让 AI 处理" }, ["发给对话"])
    : null;
  msgBtn?.addEventListener("click", () => {
    void app.sendMessage({
      role: "user",
      content: [{ type: "text", text: `请查看并处理卡片「${t.title}」（${t.id}，当前象限：${quadLabel(board, q)}）。` }],
    });
  });

  const cls = `card${isSelected ? " selected" : ""}${isBusy ? " busy" : ""}${isInspecting ? " inspecting" : ""}${state.highlightedId === t.id ? " flash-highlight" : ""}`;
  const cardEl = el("div", {
    id: `card-${t.id}`,
    class: cls,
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
      el("div", { class: "card-actions-right" }, [msgBtn, ...quickButtonsForTask(t, isBusy)]),
    ]),
  ]);
  cardEl.addEventListener("click", (e) => {
    if ((e.target as HTMLElement).closest("input, button, select, textarea, a")) return;
    openTaskDrawer(t.id);
  });
  return cardEl;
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
        `当前目录（${board.project_dir}）尚未初始化 .whylog 看板。点击右上角「切换项目」可选择其他项目目录，或直接「+ 新建卡片」开始记录。`,
      ]),
      quickRow,
    ]);
  }
  if (visible.length === 0) {
    return el("div", { class: "empty-state" }, ["当前筛选条件下没有卡片。"]);
  }

  const taskById = new Map<string, TaskItem>(board.tasks.map((x) => [x.id, x]));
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
      ...items.map((t) => renderCard(board, t, taskById)),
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

  const internalDoneBtn = el("button", {
    class: "btn btn-sm btn-primary",
    type: "button",
    disabled: state.batchBusy,
  }, ["✓ 标为探索已完成"]);
  internalDoneBtn.addEventListener("click", () => void batchUpdate({ status: "done", tier: "spike" }, "已标为探索已完成"));

  const deliveredBtn = el("button", {
    class: "btn btn-sm btn-success",
    type: "button",
    disabled: state.batchBusy,
  }, ["★ 标为正式交付"]);
  deliveredBtn.addEventListener("click", () => void batchUpdate({ status: "done", tier: "deliverable" }, "已标为正式交付"));

  const shelveBtn = el("button", {
    class: "btn btn-sm btn-warn",
    type: "button",
    disabled: state.batchBusy,
  }, ["⏸ 标为想过未落地"]);
  shelveBtn.addEventListener("click", () => void batchUpdate({ status: "shelved", tier: "spike" }, "已标为想过未落地"));

  const clearBtn = el("button", { class: "btn btn-sm btn-subtle", type: "button" }, ["取消选择"]);
  clearBtn.addEventListener("click", () => {
    state.selected.clear();
    render();
  });

  bar.append(
    el("span", { class: "batch-count" }, [`已选 ${n} 项`]),
    el("div", { class: "batch-buttons" }, [internalDoneBtn, deliveredBtn, shelveBtn, clearBtn]),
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
  const td = renderTaskDrawer(board);
  if (td) children.push(td);
  root.replaceChildren(...children);
}

window.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && state.drawerTaskId) {
    closeTaskDrawer();
  }
});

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

  window.setTimeout(() => {
    if (!receivedResult && !state.board) {
      void refreshBoard();
    }
  }, 300);
}

void init();
