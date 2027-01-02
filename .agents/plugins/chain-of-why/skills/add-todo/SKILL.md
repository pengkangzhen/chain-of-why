---
name: add-todo
description: >-
  Create todo task cards in Chain of Why without editing project code.
  Use when capturing ideas, discussion outcomes, or follow-up plans for later.
  触发词："add-todo"、"记个待办"、"建个待办卡片"、"先记下来以后做"、"规划任务"、"把讨论结果记成待办"。
---

# add-todo — 只记待办，不动代码（`status="todo"`）

全库只有 **单轴 2 态**：`todo`（待做）与 `done`（已完成）。没有 `Doing`、审批队列或层级区分。

## 规则

1. **只建 `todo` 卡，不改业务代码**：本技能只负责把想法/方案/待办写入 `.whylog/chain.jsonl`，不顺手实现。
2. **多工作区必传 `project_dir`**：调用 `why_*` MCP 工具时显式传入当前项目绝对路径。
3. **薄卡原则**：标题简洁；`content` 写 1–3 句白话（要做什么、关键约束或讨论结论）。

## 操作方式

### MCP（优先）

```json
{
  "title": "待办标题",
  "unit": "0-data",
  "status": "todo",
  "content": "1-3 句目标与讨论结论",
  "parent": "<可选父卡 ID>",
  "project_dir": "<当前项目绝对路径>"
}
```

若本轮讨论中用户已经明确拍板了某个方案取舍，可额外调用一次 `why_log_event(event_type="decision", user_approved=true, ...)` 把裁决挂到这张卡片下。

### CLI 回退

```bash
python3 scripts/render_tasklog.py add task \
  --title "..." --unit "..." --state todo \
  --content "..." [--parent ID]
```
