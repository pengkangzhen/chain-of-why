# Chain of Why

[English](#english) | [中文说明](#中文说明)

---

## English

A zero-dependency, local-first **two-state task board and decision log** for AI-assisted development and research.

- **Single-axis 2-state model** — only `todo` (pending) and `done` (completed). No `Doing` / `pending_review` / `blocked` workflow overhead, no tiers, no approval queues for status toggles.
- **Zero-gate status transitions** — both humans and agents can create `todo` cards (`add-todo`), mark work `done` (`run-task` / `done`), and reopen cards (`reopen`) freely. Only formal `decision` events keep the `user_approved` gate (`裁决权在用户`).
- **Read-only legacy normalization** — older `.whylog/chain.jsonl` ledgers load automatically without migration (`done`/`promoted`/`delivered`/`pending_review`/`decided` → `done`, everything else → `todo`; legacy `tier`/`assignee` ignored).
- **Single source of truth** — `.whylog/chain.jsonl` (append-only JSONL); `.whylog/tasks.json` (`schema_version: 3`) and `.whylog/view/*.html` are regenerable derived views.

### Quick Start

```bash
# List tasks
python3 scripts/render_tasklog.py ls

# Add a todo card / mark done / reopen
python3 scripts/render_tasklog.py add task --title "Add export script" --unit 0-data --state todo
python3 scripts/render_tasklog.py done @last --note "Implemented and verified"
python3 scripts/render_tasklog.py reopen @last

# Serve interactive local Kanban board (http://127.0.0.1:8765/)
python3 scripts/render_tasklog.py serve --open

# Other commands: add | ls | show | done | reopen | stage | render | serve | brief | nudge | doctor
python3 scripts/render_tasklog.py doctor
```

### Antigravity Plugin & MCP Server

The plugin bundle at `.agents/plugins/chain-of-why/` exposes:

- **3 skills**:
  - `view-board` — open the interactive board, inspect `todo` vs `done`, and batch-toggle card status.
  - `add-todo` — capture ideas and discussion outcomes as `todo` cards without editing code.
  - `run-task` — execute a bounded task and mark it `done` directly (no `Doing`, no approval queue).
- **MCP server (`scripts/mcp_server.py`)** with 7 model-visible tools (`why_list_tasks`, `why_get_task`, `why_create_task`, `why_update_task`, `why_batch_update`, `why_log_event`, `why_open_board`) + embedded MCP App (`scripts/mcp_app.html`, built via `npm --prefix ui run build`).
- **Zero-hook default**: `.agents/plugins/chain-of-why/hooks.json` is `{}`.

### Tests

```bash
uv run --with pytest pytest -q
```

---

## 中文说明

面向 AI 辅助研发与科研的零依赖、本地优先 **两态任务看板与决策日志**。

- **单轴两态**：全库只有 `todo`（待做）与 `done`（已完成）。没有 `Doing`、`pending_review`、`blocked` 过程态，也不区分层级。
- **零审批状态流转**：用户和 agent 都可以直接新建 `todo` 待办、完工直接标为 `done`、或退回 `todo`。仅正式记录 `decision`（方案裁决）时保留 `user_approved` 门控（裁决权在用户）。
- **历史账本只读兼容**：旧版 `.whylog/chain.jsonl` 可直接读取，无需迁移（`done`/`promoted`/`delivered`/`pending_review`/`decided` → `done`，其余全部 → `todo`，自动忽略旧 `tier`/`assignee` 字段）。
- **唯一事实源**：`.whylog/chain.jsonl`（追加写 JSONL）；`.whylog/tasks.json`（`schema_version: 3`）和 `.whylog/view/*.html` 均为可重新生成的派生视图。

### 常用命令

```bash
# 查看任务列表
python3 scripts/render_tasklog.py ls

# 建待办 / 标已完成 / 退回待做
python3 scripts/render_tasklog.py add task --title "补全导出脚本" --unit 0-data --state todo
python3 scripts/render_tasklog.py done @last --note "已实现并通过测试"
python3 scripts/render_tasklog.py reopen @last

# 启动本地交互看板（http://127.0.0.1:8765/）
python3 scripts/render_tasklog.py serve --open

# 其他命令：add | ls | show | done | reopen | stage | render | serve | brief | nudge | doctor
python3 scripts/render_tasklog.py doctor
```

### 技能与 MCP

`.agents/plugins/chain-of-why/` 包含：

- **3 个技能**：
  - `view-board`：打开交互看板，查看待做 vs 已完成，批量切换状态。
  - `add-todo`：把想法或讨论结论记成 `todo` 待办卡片，不动业务代码。
  - `run-task`：执行有界任务并直接标为 `done`（无 `Doing`，免审批）。
- **MCP 服务**（`scripts/mcp_server.py`）与内嵌交互面板（`scripts/mcp_app.html`，修改 `ui/` 后运行 `npm --prefix ui run build` 重新构建）。
- **默认无钩子**：`.agents/plugins/chain-of-why/hooks.json` 保持 `{}`。
