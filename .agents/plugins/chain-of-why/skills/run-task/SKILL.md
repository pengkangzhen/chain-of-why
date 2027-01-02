---
name: run-task
description: >-
  Execute a bounded research or engineering task and mark it done in Chain of Why
  (no Doing state, no approval queue). Opt-in only: do NOT trigger on trivial
  tweaks, renames, or casual Q&A.
  触发词："run-task"、"用 run-task"、"边做边建卡"、"做这个任务并落账"、"把刚才的工作补张卡"。
---

# run-task — 执行任务并直接标为 `done`（零审批）

全库只有 **单轴 2 态**：`todo`（待做）与 `done`（已完成）。没有 `Doing` 过程态，也不需要人工审批。

> **不建卡红线**：改名、目录整理、排版微调、临时演示、纯问答一律不建卡（留给 git 历史即可）。

## 1. 薄卡护栏（「对话详尽，卡片极薄」）

| 字段 | 卡片写法 | 严禁写入 |
|---|---|---|
| `title` | 简洁明了的任务标题 | 「持续维护」「持续迭代」等无边界词 |
| `content` | 2–3 句白话结论（做了什么、验证结果、本次讨论确定的方案取舍） | 完整推导、开发流水账 |
| `deliverables` | **1–3 个稳定锚点**（核心文档 / 图表报告 / 核心模块入口） | `__init__.py`、单元测试、临时脚本、全量改动文件列表 |

## 2. 执行流程

1. **认领或新建**：
   - 已有待做卡：用 `why_list_tasks(status="todo")` 找到对应卡片 ID（或直接使用用户指定的 ID）。
   - 新任务：直接执行，完工时新建 `status="done"` 卡片。
2. **完成任务并直接标为 `done`**：
   - 已有卡片：调用 `why_update_task`：
     ```json
     {
       "task_id": "T-...",
       "status": "done",
       "content": "2-3 句结论与取舍理由",
       "deliverables": [{"label": "锚点名", "url": "相对路径"}],
       "project_dir": "<当前项目绝对路径>"
     }
     ```
   - 新卡片：调用 `why_create_task` 并传 `status="done"`：
     ```json
     {
       "title": "任务标题",
       "unit": "0-data",
       "status": "done",
       "content": "2-3 句结论与取舍理由",
       "deliverables": [{"label": "锚点名", "url": "相对路径"}],
       "project_dir": "<当前项目绝对路径>"
     }
     ```
3. **无须审批**：`todo ↔ done` 状态切换免 `user_approved`。仅在调用 `why_log_event(event_type="decision")` 记录用户拍板的正式裁决时，才需要 `user_approved=true`。

## 3. CLI 回退

```bash
# 已有卡片标为已完成
python3 scripts/render_tasklog.py done <ID> --note "..."

# 新建并直接落账为已完成
python3 scripts/render_tasklog.py add task \
  --title "..." --unit "..." --state done \
  --content "..." --deliverable "锚点名|相对路径"
```
