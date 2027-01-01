# Chain of Why — 探索研究的决策日志

[中文](#chain-of-why--探索研究的决策日志) · [English](#english)

> Append-only decision log for exploratory research. **链上每个节点是一个「为什么」**——问题记 why-there-is-a-problem，诊断记 why-it-happens，裁决记 why-this-option；任务即线程（跨天回访、追加续章），裁决长在因果树上。本地 JSONL 事件流是唯一事实源，静态 HTML 视图随写随生，纯 Python 3 标准库、零依赖。（CLI 入口 `scripts/render_tasklog.py` 沿用曾用名；数据目录 `.whylog/`）

**解决什么问题**：探索期的研究工作充斥「问题 → 诊断 → 方案空间 → 裁决」的推理链，但这些内容通常只活在 AI 会话记录或个人记忆里——会话结束即失散，写论文/答辩/交接时无法追溯「当时为什么选 B 不选 A」。Chain of Why 把裁决沉淀为**可审计的事件流**：git 记录代码的变更，Chain of Why 记录项目的演进。

## 架构

```
                    ┌────────────── 写入口（唯一咽喉）──────────────┐
人 / 任意 AI agent ─┤ add（schema 校验 + 平凡门 + 白话门 + 并发锁）├─▶ .whylog/chain.jsonl
                    └──────────────────────────────────────────────┘                     │
 Claude Code hooks：SessionStart → brief（注入未结任务 + RUNLOG 漂移）                     │
                    Stop        → nudge（裁决信号提醒落账，每会话至多一次）                ▼
                                                                    render ─▶ .whylog/view/*.html
                                                                   （index 进展看板 + 任务卡，禁手编）
                                                                    内嵌 git 仓 ─▶ add 即自动 commit 备份
```

- **数据**：单文件 JSONL 事件流（`chain.jsonl`），append-only；修正 = 新事件带 `supersedes`，或 status 重申，历史不涂改
- **触发**（hooks 层，全自动）：会话始注入状态、会话末检测「疑似有裁决未落账」并提醒；**提醒不代写**——写入永远由有上下文的 agent/人执行
- **入口三门**：平凡词（排版/对齐/字体…）命中且无裁决信号 → 拒绝；黑话词（通道/口径/锚…）命中 → 警告 + 白话建议；**裁决见证**——agent 写 decision 须 `--user-approved`，裁决权在用户，agent 只记录不定案（均可 `--raw` 显式放行；词表在 config，可增删）
- **多写者**：任何人、任何 agent（Claude Code / Codex / 未来工具）、甚至定时补账任务，都走同一个 CLI——规则长在咽喉上，不依赖谁读过说明书

## 进展看板（index.html）

按模块分列的看板视图：每个配置阶段占一列（列头带模块标签、任务计数与阶段章程问题），每列下堆叠该模块的任务卡片；点卡片标题进入单任务因果树页（`T-*.html`），也可在卡片底部原地展开该任务的推理链。

| 分列 / 标识 | 规则 | 语义 |
|---|---|---|
| **模块列**（如网络层 / 风险量化…） | `config.json` 的 `stages` 按序排布（含 0 项阶段，保持骨架可见） | 对应项目各研究/工程模块；无配置时自动按 `unit` 前缀分列 |
| **未分组**（最左侧，有则显示） | `unit` 未匹配任何已配置阶段 | 跨模块或暂未归类的任务 |
| **生命周期筛选（`tier`）** | 顶部 `ADR 已定案 / RFC 提案 / Spike 探索 / 已退役` 芯片（默认勾选 `ADR + RFC`） | 将正式采纳资产与内部探索/退役记录彻底隔离，一键开关查看 |

- **每张任务卡片包含 5 个核心字段 + 认领者角标**：
  1. **任务名称**（`title`，点击进入 `T-*.html` 因果树详情页）
  2. **状态**（5 态：`未完成 todo` / `进行中 in_progress` / `待验收 pending_review` / `阻塞 blocked` / `已完成 done`；历史 JSONL 中的旧状态 `active/decided/promoted/dropped` 在读取时自动归一化）
  3. **所属模块**（列归属 + 卡片角标显式展示）
  4. **内容**（`content`；未单独填写时自动从「最新发现 → 问题入口 → 契约目的」提炼）
  5. **交付物链接**（`deliverables`：支持在线 URL 与本地图表/文档如 `outputs/fig.html`、`*.pdf`、`*.png`、`*.md`；`serve` 模式下通过 `/files/` 安全直链预览，静态页使用相对路径）
  6. **认领者**（`assignee`：如 `@antigravity` / `@human`，用于区分待认领卡片与已认领卡片）
- **双视图一键切换**：顶部提供 `按模块` / `按状态` 切换（偏好保存在 `localStorage`）。「按状态」视图固定呈现 `未完成 → 进行中 → 待验收 → 阻塞 → 已完成` 五列，拖拽卡片即可流转状态；`待验收` 卡片底部内置 `✓ 验收通过` 与 `↩ 退回待办` 快捷按钮。
- **手动添加预设**：新增卡片弹窗顶部提供 `待完成任务 (todo)` / `进行中 (in_progress)` / `补录已完成 (done)` 快捷预设，方便随时创建待 AI 认领的卡片或补录已完成工作。
- **顶部筛选栏**：支持生命周期芯片（`ADR 已定案 / RFC 提案 / Spike 探索 / 已退役`，默认勾选 `ADR + RFC`）、全文搜索、5 态计数点击筛选、`未完结 / 待认领 / 有交付物 / 问题 / 调研 / 原因 / 实证 / 方案 / 裁决 / 衔接` 芯片过滤，以及一键「隐藏空列」。
- **生命周期与机器快照自动投影**：每张卡片采用 `state`（执行进度）× `tier`（`adr / rfc / spike / archived`）二维正交模型。新建任务默认 `spike`（内部探索）；AI 通过 CLI / MCP 晋升为 `adr` 必须带 `--user-approved` / `user_approved=true` 见证用户拍板。每次 `render` 会同步刷新供程序与 AI 读取的合并终态快照 `.whylog/tasks.json`（人类浏览统一使用 `.whylog/view/*.html`）；可用 `render_tasklog.py delivery` 一键查看交付边界，并在 `doctor` 中自动校验 `tasks.json` 时效、跨层文件隔离与 `adr` 卡片路径一致性。
- **统一本地看板**：不区分「静态看板 / 可编辑看板」——只有一个看板。运行 `render --open`（或 `serve --open`）启动本地服务并打开（仅监听 `127.0.0.1`），支持在网页内直接**新增 / 重命名 / 拖拽排序 / 删除模块**（写回 `configs/tasklog/config.json`，删除模块时该列任务自动落入「未分组」），以及**新增 / 编辑 / 拖拽移列 / 切换生命周期 / 归档退役任务卡片**（全部以 append-only 事件写入 `chain.jsonl`）；直接 `render` 也会同步生成同一份 `.whylog/view/*.html` 文件。

## Quick start

```bash
# 1. 拷入你的仓库（或任意目录）
mkdir -p scripts tests configs/tasklog
cp scripts/render_tasklog.py scripts/
cp tests/test_tasklog.py tests/

# 2. （可选）写项目章程：阶段分类 + 词表；不写则零配置自动按 unit 前缀分节
cp config.example.json configs/tasklog/config.json

# 3. 验证
uv run --no-sync pytest tests/test_tasklog.py -q    # 或 python -m pytest

# 4. 开账
uv run --no-sync python scripts/render_tasklog.py add task \
    --title "加载失败：为何 X 总在 Y 之后" --unit "1-invest/module-x" \
    --purpose "定位根因" --input "日志" --action "复现+二分" --output "诊断报告"
uv run --no-sync python scripts/render_tasklog.py add obs --task @last --text "现象……"
uv run --no-sync python scripts/render_tasklog.py render --open
```

```bash
# 5. 打开统一本地看板（等价于 render --open；支持增删改/拖拽排序模块与卡片）
python3 scripts/render_tasklog.py serve --open

# 6. CLI 管理模块与任务属性
python3 scripts/render_tasklog.py stage ls
python3 scripts/render_tasklog.py stage add --label "数据基建" --key "0-data" --question "数据如何获取？"
python3 scripts/render_tasklog.py add update --task T-20261105-1 --tier archived
python3 scripts/render_tasklog.py delivery --tier adr,rfc

# 7. 体检（钩子层静默失败的可视化）
python3 scripts/render_tasklog.py doctor   # store/views/hooks/config/lock 健康检查
# 8. AI 队列与认领工作流（供人 / CLI Agent 调用）
python3 scripts/render_tasklog.py ls --status todo --unassigned --json
python3 scripts/render_tasklog.py show T-20261105-1 --json
python3 scripts/render_tasklog.py claim T-20261105-1 --by antigravity
python3 scripts/render_tasklog.py submit T-20261105-1 --by antigravity --content "完成" --deliverable "报告|outputs/report.md"
python3 scripts/render_tasklog.py unclaim T-20261105-1 --state blocked --note "等待补充数据"
python3 scripts/render_tasklog.py approve T-20261105-1 --by human
```

## Antigravity APP 接入（Plugin：MCP + Skill + Hooks）

仓库内置纯标准库、零依赖的工作区插件 `.agents/plugins/chain-of-why/`，打开项目即可自动发现：

- **MCP Server**（`scripts/mcp_server.py`）：暴露核心任务工具（`why_list_tasks` / `why_get_task` / `why_create_task` / `why_claim_task` / `why_unclaim_task` / `why_log_event` / `why_submit_task` / `why_approve_task`）以及交互看板工具 `why_open_board` 与 4 个仅 UI 可见的 `why_app_*` 工具，通过 newline-delimited JSON-RPC 2.0 stdio 与 Antigravity 通信。
- **嵌入式 MCP App 看板**（`ui://chain-of-why/board.html`，预打包为单文件 `scripts/mcp_app.html`）：支持对话内嵌、右侧边栏（`aux_pane`）和左侧导航全屏页（`global`）三种入口，可直接点击修改状态/生命周期、勾选批量标为 `done`/`adr`、或基于已完成卡片一键创建下一阶段新卡；部署到其他项目时将 `scripts/mcp_app.html` 与 `scripts/mcp_server.py` 一并放入即可，运行时依然保持零依赖。
- **Skill**（`.agents/plugins/chain-of-why/skills/chain-of-why/SKILL.md`）：规定完整认领与收口流程——先查待认领 (`todo`) → 读详情 → `claim` → 执行留痕 → **阶段产出落地即 `submit` 提交到 `pending_review`（待验收）**，后续再改活文档则新建阶段卡并 `parent`/`link` 衔接；裁决权与验收权始终保留给用户。
- **Hooks**（`.agents/plugins/chain-of-why/hooks.json`）：`SessionStart` 自动注入当前待认领与未结任务摘要；`Stop` 在检测到未落账裁决信号时提醒一次（`render_tasklog.py hook antigravity session-start|stop`）。

项目目标行：自动提取 `AGENTS.md`（或 `CLAUDE.md`）「## 项目概况」首段显示在总览页——引用而非复制，不制造第二份事实源。

## 事件模型（9 型）

| type | 必填 | 可选 | 含义 |
|---|---|---|---|
| task.new | title, unit | parent, purpose, input, action, output, tier, content, deliverables, assignee | 建任务（ID=T-YYYYMMDD-N；tier 默认 spike，直接建 adr 须 --user-approved） |
| task.update | （title/unit/tier/purpose/content/deliverables/assignee 至少一项） | title, unit, tier, purpose, content, deliverables, assignee | 追加修正标题/模块/生命周期/目标/内容/交付物/认领者（看板编辑与拖拽均写此事件） |
| obs | text | evidence | 问题入口 |
| finding | text, kind | evidence | 发现（封闭三源 kind：survey 调研=外部考察 / cause 原因=内部诊断 / trial 实证=实验测量） |
| option | option_id, text | effect, cost, ref | 备选方案（ref=所治原因的 ts，视图挂树） |
| decision | chosen, rationale | paper_line, system_line, supersedes | 裁决（双口径强制成字段；agent 记录须 `--user-approved` 见证用户拍板） |
| impact | text | | 改动与接口影响 |
| link | to, why | | 跨任务衔接 |
| status | state | note, method_doc, tier, assignee | 5 态：`todo/in_progress/pending_review/blocked/done`；可同步更新 `--tier`（晋升 `adr` 须 `--user-approved`） |
| note | text | | 人类批注（--by human） |

`@last` = 最新任务；回填历史用 `--ts 2026-10-17T21:00`（任务 ID 日期随之）。

## 设计原则

1. **判断不下沉**：提醒/检测/校验全自动，内容判断（方案空间、裁决依据）永远留给有上下文的写者
2. **事件流唯一事实源**：视图是纯投影，`render` 随时重建
3. **规则长在写入口**：过滤、白话、锁、校验全部在 CLI 内聚，对任何调用方呈现同一契约
4. **白话优先**：先说人话，专名放句尾括号——总览页是叙事视图不是术语表
5. **宁缺勿滥**：纯排版/微调不入账；「这行改动一年后还值得被知道吗」是入账判据
6. **裁决权在用户**：agent 调研、建议、记账，但 decision 定案须 `--user-approved` 见证用户在对话中的明确拍板——账本记录裁决，不产生裁决
7. **人读标题，机读 ID**：任务 ID（T-YYYYMMDD-N）是 agent/CLI 的引用锚；一切用户可见输出（简报注入、add 确认、视图标题）标题在前、ID 入括号/小字
8. **落账即完成**：工具的 `[why]` 回执就是确认，不在对话里另写落账总结——账本、回执、总结三重记录是浪费

## 信号源（自含，零外部依赖）

`nudge` 直接读**会话记录**：Stop hook 的 stdin 自带 `transcript_path`（缺省时按项目 slug 回退到最新 jsonl），只取 user/assistant 的文本消息（子串预筛后仅解析候选行，全文件无尾窗丢失；账本 30 分钟内有事件时连读都跳过），对裁决信号词做匹配。不读第三方插件的内部文件、不调 LLM——grep 一手信号源即可。与会话记忆类插件（如 [remember](https://github.com/Digital-Process-Tools/claude-remember)）互不依赖、互不干扰：过程归它，裁决归 Chain of Why。

## Config（configs/tasklog/config.json）

```json
{
  "stages": [["0-discovery", "发现问题", "这个阶段要回答什么问题？"], ["1-design", "方案设计", "…"]],
  "wordlists": {
    "jargon": {"赋能": "写明具体效果"},
    "trivial": ["排版", "对齐", "字体"]
  }
}
```

阶段三元组：`[key, label, charter_question]`——章程问题直接展示在对应看板列的列头下方。

## Claude Code hooks 接入（可选）

```json
{
  "hooks": {
    "SessionStart": [{"hooks": [{"type": "command",
      "command": "python3 \"$CLAUDE_PROJECT_DIR/scripts/render_tasklog.py\" brief 2>/dev/null || true"}]}],
    "Stop": [{"hooks": [{"type": "command",
      "command": "python3 \"$CLAUDE_PROJECT_DIR/scripts/render_tasklog.py\" nudge || true"}]}]
  }
}
```

## License

MIT

---

## English

# Chain of Why — decision log for exploratory research

> Append-only decision log for exploratory research. **Every node on the chain is a "why"** — problems record why-there-is-a-problem, diagnoses why-it-happened, decisions record why-this-option. Tasks are threads (revisited across days, appended in chapters); decisions grow on causal trees. A local JSONL event stream is the single source of truth; static HTML views regenerate on every write; pure Python 3 stdlib, zero dependencies. (CLI entry `scripts/render_tasklog.py` keeps the legacy name; data dir `.whylog/`.)

**The problem it solves**: exploratory research is full of "problem → diagnosis → option space → decision" chains, but these usually live only in AI session transcripts or personal memory — scattered once the session ends, unrecoverable when you write the paper, defend the thesis, or hand the project over. Chain of Why settles decisions into an **auditable event stream**: git records changes to code, Chain of Why records the evolution of the project.

## Architecture

```
              ┌────────── write chokepoint (the only entrance) ──────────┐
human / any  ─┤ add (schema check + trivial gate + jargon gate + lock)  ├─▶ .whylog/chain.jsonl
AI agent      └───────────────────────────────────────────────────────────┘        │
 Claude Code hooks: SessionStart → brief (inject open tasks + RUNLOG drift)             │
                    Stop        → nudge (remind once per session on unlogged decisions) ▼
                                                                     render ─▶ .whylog/view/*.html
                                                                    (index Kanban board + task cards)
                                                     inner git repo ─▶ auto-commit on every add
```

- **Data**: single-file JSONL event stream (`chain.jsonl`), append-only; corrections = new events with `supersedes`, or a status re-statement; history is never rewritten
- **Triggers** (hooks layer, fully automatic): session start injects state, session end nudges on "decisions possibly unlogged"; **nudges never write** — the write is always performed by the agent/human with context
- **Three entry gates**: trivial words (layout/alignment/font…) with no decision signal → reject; jargon → warn with a plain-word suggestion; **decision witness** — an agent writing a decision must pass `--user-approved`: the right to decide belongs to the user, agents record but never rule (all bypassable with `--raw`; word lists live in config)
- **Many writers**: any person, any agent (Claude Code / Codex / future tools), even scheduled backfill jobs — all through the same CLI; the rules live at the chokepoint, nobody needs to have read a manual

## The Kanban board (index.html)

A module-column Kanban view: each configured stage gets its own column (header with module badge, live item count, and charter question), stacking task cards underneath. Clicking a card title opens the full per-task causal tree page (`T-*.html`), and each card can also unfold its reasoning chain inline.

| Column / badge | Rule | Meaning |
|---|---|---|
| **Module columns** | `stages` from `config.json` in order (empty stages stay visible to show the project skeleton) | one column per research/engineering module; zero-config mode derives columns from `unit` prefixes |
| **Ungrouped (`未分组`)** | leftmost column (shown when non-empty) for units outside configured stages | cross-cutting or uncategorized tasks |
| **Lifecycle filter (`tier`)** | top `ADR / RFC / Spike / Archived` toggle pills (default `ADR + RFC`) | cleanly separates formally adopted deliverables from exploratory spikes and archived records |

- **Five required fields + assignee badge on every task card**:
  1. **Title** (`title`, links to `T-*.html` causal tree detail page)
  2. **Status** (5 states: `todo` 未完成 / `in_progress` 进行中 / `pending_review` 待验收 / `blocked` 阻塞 / `done` 已完成; legacy `active/decided/promoted/dropped` events normalize automatically on read)
  3. **Module** (column grouping + explicit module pill on the card)
  4. **Content** (`content`; falls back to latest finding → latest observation → contract purpose when unset)
  5. **Deliverable links** (`deliverables`: external URLs or local charts/docs like `outputs/fig.html`, `*.pdf`, `*.png`, `*.md`; served safely via `/files/` in `serve` mode and relative links in static views)
  6. **Assignee** (`assignee`: e.g. `@antigravity` / `@human`, distinguishing claimable vs. claimed cards)
- **Dual view switcher**: toggle between `按模块` (by module) and `按状态` (by workflow status: `todo → in_progress → pending_review → blocked → done`), persisted in `localStorage`. `pending_review` cards expose inline `✓ 验收通过` (approve) and `↩ 退回待办` (return to queue) buttons.
- **Quick creation presets**: the add-card modal offers one-click presets for `待完成任务 (todo)` / `进行中 (in_progress)` / `补录已完成 (done)`.
- **Sticky filter bar**: full-text search, clickable 5-state counters, `未完结 / 待认领 / 有交付物` and role filter chips, and a one-click "hide empty columns" toggle.
- **Lifecycle boundary & structured snapshot**: every task carries two orthogonal dimensions — `state` (execution) × `tier` (`adr / rfc / spike / archived`, defaulting to `spike`). Agent promotion to `adr` requires `--user-approved` / `user_approved=true`. Every `render` regenerates a deterministic consolidated JSON snapshot at `.whylog/tasks.json` for programs and AI agents (humans view `.whylog/view/*.html`); `render_tasklog.py delivery` prints the boundary on CLI and `doctor` verifies snapshot freshness, cross-tier deliverable isolation, and tier-vs-path consistency (`spikes/`, `rfc/`, `archive/`).
- **One unified local board**: no separate static vs. editable views. `render --open` (or `serve --open`) launches the local server (`127.0.0.1` only) with **add / rename / drag-reorder / delete modules** (saved to `configs/tasklog/config.json`; deleting a module moves its cards to `未分组`) and **add / edit / drag-move / hide / restore cards** (append-only events in `chain.jsonl`); plain `render` writes the exact same HTML to `.whylog/view/*.html`.

## Quick start

```bash
# 1. copy into your repo (or any directory)
mkdir -p scripts tests configs/tasklog
cp scripts/render_tasklog.py scripts/
cp tests/test_tasklog.py tests/

# 2. (optional) project charter: stages + wordlists; without it, zero-config mode derives sections from unit prefixes
cp config.example.json configs/tasklog/config.json

# 3. verify
python -m pytest tests/test_tasklog.py -q

# 4. start logging
python3 scripts/render_tasklog.py add task \
    --title "Load failure: why does X always follow Y" --unit "1-invest/module-x" \
    --purpose "Locate root cause" --input "logs" --action "reproduce + bisect" --output "diagnosis"
python3 scripts/render_tasklog.py add obs --task @last --text "symptom……"
python3 scripts/render_tasklog.py render --open
```

```bash
# 5. open the unified local board (same as render --open)
python3 scripts/render_tasklog.py serve --open

# 6. manage modules and task visibility via CLI
python3 scripts/render_tasklog.py stage ls
python3 scripts/render_tasklog.py stage add --label "Data" --key "0-data" --question "Where does data come from?"
python3 scripts/render_tasklog.py add update --task T-20261105-1 --tier archived
python3 scripts/render_tasklog.py delivery --tier adr,rfc

# 7. health check (makes silent hook failures visible)
python3 scripts/render_tasklog.py doctor   # store/views/hooks/config/lock
```

The project goal line is extracted automatically from the first paragraph under "## 项目概况" in `AGENTS.md` (or `CLAUDE.md`) — referenced, never copied, so there is no second source of truth.

## Event model (9 types)

| type | required | optional | meaning |
|---|---|---|---|
| task.new | title, unit | parent, purpose, input, action, output, tier, content, deliverables, assignee | create a task (id auto T-YYYYMMDD-N; tier defaults to spike; adr requires --user-approved for agents) |
| task.update | (at least one of title/unit/tier/purpose/content/deliverables/assignee) | title, unit, tier, purpose, content, deliverables, assignee | append-only update for title, module, lifecycle tier, purpose, content, deliverables, or assignee |
| obs | text | evidence | problem entry |
| finding | text, kind | evidence | finding (closed triad: survey = external scan / cause = internal diagnosis / trial = empirical measurement) |
| option | option_id, text | effect, cost, ref | an option (ref = ts of the cause it addresses; hangs under it in the tree) |
| decision | chosen, rationale | paper_line, system_line, supersedes | the ruling (dual-track fields; agents need `--user-approved` to witness the user's call) |
| impact | text | | impact and interface notes |
| link | to, why | | cross-task link |
| status | state | note, method_doc, tier, assignee | 5 states (`todo/in_progress/pending_review/blocked/done`); optional `--tier` update (`adr` requires `--user-approved`) |
| note | text | | human annotation (--by human) |

`@last` = the newest task; backfill history with `--ts 2026-10-17T21:00` (the task id date follows).

## Design principles

1. **Judgment never sinks**: reminders/detection/validation are automatic; content judgment (option spaces, decision grounds) always stays with the writer who has context
2. **The event stream is the single source of truth**: views are pure projections; `render` rebuilds them at any time
3. **Rules live at the write chokepoint**: filtering, plain-word gates, locks and validation are inside the CLI — one contract for every caller
4. **Plain words first**: say it in human language, jargon at the end in parentheses — the index is a narrative view, not a glossary
5. **Better absent than trivial**: pure typography/micro-tweaks don't enter the log; "will this change still matter in a year?" is the bar
6. **The right to decide belongs to the user**: agents research, suggest, and record, but a decision requires `--user-approved` witnessing the user's explicit call — the log records decisions, it never makes them
7. **Titles for humans, IDs for machines**: the task id (T-YYYYMMDD-N) is the reference anchor for agents/CLIs; every user-visible surface puts the title first, the id in small print
8. **Logged means done**: the tool's `[why]` receipt is the confirmation — never follow up with a prose summary of what was logged; ledger + receipt + summary is triple bookkeeping

## Signal source (self-contained, zero external dependencies)

`nudge` reads the **session transcript** directly: the Stop hook's stdin carries `transcript_path` (falling back to the newest jsonl by project slug), takes only user/assistant text messages (substring prefilter, then parse only candidate lines — full-file scan with no tail-window loss; skipped entirely when the log has events younger than 30 minutes) and matches decision-signal words. No third-party plugin internals, no LLM calls — grep is the signal source. It stays independent of session-memory plugins (e.g. [remember](https://github.com/Digital-Process-Tools/claude-remember)): process goes to them, decisions go to Chain of Why.

## Config (configs/tasklog/config.json)

```json
{
  "stages": [["0-discovery", "Discovery", "What question does this stage answer?"], ["1-design", "Design", "…"]],
  "wordlists": {
    "jargon": {"synergy": "state the concrete effect"},
    "trivial": ["layout", "alignment", "font"]
  }
}
```

Stage triples: `[key, label, charter_question]` — the charter question appears right under the column header on the board.

## Claude Code hooks (optional)

```json
{
  "hooks": {
    "SessionStart": [{"hooks": [{"type": "command",
      "command": "python3 \"$CLAUDE_PROJECT_DIR/scripts/render_tasklog.py\" brief 2>/dev/null || true"}]}],
    "Stop": [{"hooks": [{"type": "command",
      "command": "python3 \"$CLAUDE_PROJECT_DIR/scripts/render_tasklog.py\" nudge || true"}]}]
  }
}
```

## License

MIT
