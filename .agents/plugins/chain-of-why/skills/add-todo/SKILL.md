---
name: add-todo
description: >-
  Create concise planned tasks (计划要做) or shelved idea notes (想过未落地) on the
  four-quadrant Chain of Why board without editing code or executing the task.
  触发词："add-todo"、"用 add-todo"、"建待办"、"记待办"、"排待办"、"记到看板里以后做"、"记个想过未落地"、"这个方案先搁置"、"记个备忘暂不做"。
---

# add-todo — 登记「计划要做」与「想过未落地」（绝不动代码）

## 1. 核心原则

- 调用 `add-todo` 时，**严禁修改项目业务代码、配置或运行实验**；只负责查重、归属并在看板上登记卡片。
- 支持两种轻量记账：
  1. **计划要做（`status="planned", tier="spike"`）**：明确打算以后做的事；
  2. **想过未落地（`status="shelved", tier="spike"`）**：聊过想法、调研过或出过方案，但决定暂不做 / 搁置的事。**从当前对话自动提炼「想过什么 + 备选方案/核心原因 + 为什么暂不落地」浓缩写入 `content`**，让它可见但绝不污染「计划要做」。

> **分工约定**：`add-todo` 只记账不动代码；看全景 / 清理看板 / 晋升正式交付用 [`view-board`](../view-board/SKILL.md)；要 AI 动手完成任务用 [`run-task`](../run-task/SKILL.md)。

## 2. 标准流程

1. **查重与归属**：调用 `why_list_tasks(project_dir=<当前项目根>)`：
   - 若已有高度重复卡片，向用户确认，不重复建卡；
   - 若属于某张已有主卡的派生想法或子项，填入 `parent=<父卡ID>`；
   - 按项目阶段匹配 `unit`（如 `0-data`、`1-risk`、`3-optimization`）。
2. **建极薄卡片**：调用 `why_create_task`：
   - 默认 `tier="spike"`（未经用户明确拍板，禁止设为 `tier="deliverable"`）；
   - `status="planned"`（计划要做）或 `status="shelved"`（想过未落地）；
   - 若是聊完想法刚收敛出的结论，自动把讨论中的**关键取舍或放弃原因**浓缩成 1–3 句写进 `content`（必要时可补 `option` / `finding` 事件），不抄冗长公式或代码细节。
3. **精炼回执**：仅简短列出新卡标题（ID 放括号内）、所属象限（计划要做 / 想过未落地）及模块。

## 3. 多工作区与 CLI 回退

- **多工作区必传 `project_dir`**：每次调用 `why_*` 工具均显式传入当前项目绝对路径。
- **无 MCP 环境回退 CLI**：
  ```bash
  # 记「计划要做」
  python3 scripts/render_tasklog.py add task \
    --title "..." --unit "..." --tier spike --state planned \
    [--parent <ID>] [--content "..."]
  # 记「想过未落地」
  python3 scripts/render_tasklog.py add task \
    --title "..." --unit "..." --tier spike --state shelved \
    [--parent <ID>] [--content "想过什么 + 为什么暂不落地"]
  ```
