---
name: view-board
description: >-
  Inspect and manage the two-state Chain of Why task board:
  todo (待做) vs done (已完成). Open the interactive board UI,
  review pending items, and batch-toggle card status.
  触发词："view-board"、"看看板"、"待办清单"、"任务看板"、"批量切换"、"打开看板"。
---

# view-board — 两态任务看板（`todo` / `done`）

本地 `.whylog/chain.jsonl` 是唯一写入源；`.whylog/tasks.json` 是自动投影的 JSON 快照（`schema_version: 3`）；`.whylog/view/*.html`（或 `http://127.0.0.1:8765/`）是面向人类的交互看板。

全库只有 **单轴 2 态**（不维护 `Doing` 过程态，也没有审批队列）：

| 状态 (`status`) | 含义 |
|---|---|
| **`todo`**（待做） | 计划要做，尚未完成 |
| **`done`**（已完成） | 已完成 |

> 历史 `.whylog/chain.jsonl` 中的旧状态与层级（`done` / `promoted` / `delivered` / `pending_review` / `decided` → `done`；其余全部 → `todo`，忽略旧 `tier` / `assignee`）会在读取时自动归一化，无需迁移旧文件。

**已挂载 MCP 时，一律通过 `why_*` 工具按需查询，禁止用 `read_file` 全量读取 `.whylog/tasks.json` 或 `.whylog/chain.jsonl`**。仅在未挂载 MCP 时回退 CLI `python3 scripts/render_tasklog.py`。

## 工具对照表

| 动作 | MCP 工具（优先） | CLI 回退 |
|---|---|---|
| 查看全部 / 按状态筛选 | `why_list_tasks(status="todo" \| "done")` | `python3 scripts/render_tasklog.py ls --status ... --json` |
| 打开交互看板 | `why_open_board(status=...)` | `python3 scripts/render_tasklog.py serve --open` |
| 读取单卡详情 | `why_get_task(task_id=...)` | `python3 scripts/render_tasklog.py show <ID> --json` |
| 标为已完成 | `why_update_task(task_id=..., status="done")` | `python3 scripts/render_tasklog.py done <ID>` |
| 退回待做 | `why_update_task(task_id=..., status="todo")` | `python3 scripts/render_tasklog.py reopen <ID>` |
| 批量切换状态 | `why_batch_update(task_ids=[...], status="todo" \| "done")` | — |

> **多工作区必传 `project_dir`**：调用任意 `why_*` MCP 工具（含 `why_open_board`）时，显式传入当前项目绝对路径。

## 规则

1. **零审批切换状态**：`todo ↔ done` 可由用户或 agent 直接切换，无需 `user_approved`。
2. **裁决权仍在用户**：通过 `why_log_event(event_type="decision")` 写入正式决策裁决时，仍须 `user_approved=true`。
3. **漂移校准**：若 `why_list_tasks` 返回的卡片带 `drift`（关联文件缺失或比卡片新），先核对文件再提示用户。
