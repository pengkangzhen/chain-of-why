---
name: chain-of-why
description: >-
  Manage and execute task cards on the local Chain of Why Kanban board.
  Use when the user asks to view completed/pending tasks, check claimable
  cards, claim a task to execute, log research findings or decisions, or
  submit finished work and deliverables for review.
  当用户提到“看看板/待办任务/待认领卡片/认领任务/补录已完成/提交待验收/落账”时使用。
---

# Chain of Why — 任务卡片认领与推进规程

本地 `.whylog/chain.jsonl` 是唯一事实源。优先调用 MCP 工具（`why_*`）；若当前环境未挂载 MCP（如 Claude Code / Codex），则回退到 CLI `python3 scripts/render_tasklog.py`。

## 工具对照表

| 动作 | MCP 工具（优先） | CLI 回退 |
|---|---|---|
| 查看待认领任务 | `why_list_tasks(status="todo", unassigned_only=true)` | `python3 scripts/render_tasklog.py ls --status todo --unassigned --json` |
| 查看全部任务 | `why_list_tasks(include_done=true)` | `python3 scripts/render_tasklog.py ls --all --json` |
| 读取单卡详情 | `why_get_task(task_id=...)` | `python3 scripts/render_tasklog.py show <ID> --json` |
| 新增任务卡片 | `why_create_task(title=..., unit=..., status="todo")` | `python3 scripts/render_tasklog.py add task --title "..." --unit "..." --state todo` |
| 认领任务 | `why_claim_task(task_id=..., by="antigravity")` | `python3 scripts/render_tasklog.py claim <ID> --by antigravity` |
| 记录过程节点 | `why_log_event(task_id=..., event_type=..., ...)` | `python3 scripts/render_tasklog.py add <obs\|finding\|option\|decision\|impact\|link\|note> --task <ID> ...` |
| 提交待验收 | `why_submit_task(task_id=..., content=..., deliverables=[...])` | `python3 scripts/render_tasklog.py submit <ID> --content "..." --deliverable "名称\|路径"` |
| 释放 / 阻塞 | `why_unclaim_task(task_id=..., state="todo"\|"blocked", note=...)` | `python3 scripts/render_tasklog.py unclaim <ID> --state blocked --note "..."` |
| 验收通过 | `why_approve_task(task_id=..., user_approved=true)` | `python3 scripts/render_tasklog.py approve <ID> --by antigravity --user-approved` |

## 标准认领与执行流程

1. **查队列**：先调用 `why_list_tasks(status="todo", unassigned_only=true)` 拿到待认领卡片，向用户简要报出标题（ID 放括号内）。
2. **读详情**：调用 `why_get_task(task_id)` 确认任务目的、现有内容、已有交付物和关联因果链。
3. **先认领再动手**：正式执行前调用 `why_claim_task(task_id, by="antigravity")`。若提示已被他人认领或已处于 `pending_review`/`done`，停下来询问用户，不要擅自 `--force` 接管。
4. **过程留痕**：遇到有价值的现象、调研结论、根因、实证结果时，调用 `why_log_event` 记 `finding`（`kind`: `survey` / `cause` / `trial`）或 `obs` / `impact`。
   - **裁决权在用户**：未经用户在对话中明确拍板，禁止调用 `why_log_event(event_type="decision", user_approved=true)`。
5. **交差到「待验收」**：完成工作后，调用 `why_submit_task` 写入精炼结果摘要与交付物链接（本地相对路径如 `outputs/report.md` 或 URL），状态自动变为 `pending_review`（待验收）。
   - **验收权在用户**：不要自行标 `done`；只有用户在对话中明确说“验收通过/标为已完成”时，才可带 `user_approved=true` 调用 `why_approve_task`。
6. **卡住时及时释放**：缺少外部输入、权限或需要用户裁决时，调用 `why_unclaim_task(task_id, state="blocked", note="卡点说明")`，把控制权交回看板。
