---
name: run-task
description: >-
  Execute a bounded research or engineering task and record it straight into
  the Chain of Why board as spike_done (no manual acceptance queue needed).
  Opt-in only: do NOT trigger on trivial tweaks, renames, or casual Q&A.
  触发词："run-task"、"用 run-task"、"边做边建卡"、"建卡执行"、"捡张卡做"、"做这个任务并落账"、"把刚才的工作补张卡"。
---

# run-task — 执行任务并直接落入「探索已完成」

不再走 `claim → in_progress → submit → pending_review → approve` 的繁琐流转。AI 完成阶段任务后，**直接调 `why_complete_task`（或以 `status="done", tier="spike"` 建薄卡）自动落入「探索已完成」**；用户事后在看板上只需对少数需要对外交付的成果一键点「设为对外交付」。

> **不建卡红线**：改名、目录整理、排版微调、临时演示、纯问答一律不建卡（留给 git 历史即可）。

## 1. 薄卡护栏（「对话详尽，卡片极薄」）

| 字段 | 卡片写法 | 严禁写入 |
|---|---|---|
| `title` | 有明确收口边界的阶段标题 | 「持续维护」「持续迭代」等无边界词 |
| `content` | 2–3 句白话结论（做了什么、验证结果、是否含本次讨论确定的取舍理由） | 完整推导、开发流水账 |
| `deliverables` | **1–3 个稳定锚点**（核心文档 / 图表报告 / 核心模块入口） | `__init__.py`、单元测试、临时脚本、全量改动文件列表 |

## 2. 执行流程

1. **查重**：调用 `why_list_tasks(project_dir=<当前项目根>)`：
   - 已有匹配的 `planned` 卡 → 执行完直接调用 `why_complete_task(task_id, ...)`；
   - 无匹配卡 → 直接正常执行任务；若中途遇到方案分叉且决定暂不做某分支，可用 `add-todo` 记为 `shelved`（想过未落地）。
2. **带着思考结论直接落账**：
   - 若本轮工作之前与用户聊过多个候选方案，**自动回溯对话**，把「最终选了什么 + 为什么没选其他」浓缩进 `content`（重要取舍也可补 `why_log_event(event_type="option"|"finding")`）。
   - 已有卡：`why_complete_task(task_id, content="...", deliverables=[...], project_dir=...)`；
   - 新卡：`why_create_task(title="...", unit="...", status="done", tier="spike", content="...", deliverables=[...], project_dir=...)`。
3. **对外交付门禁**：
   - 默认一律 `tier="spike"`（探索已完成，**免人工验收**）；
   - 只有用户在对话中明确拍板纳入对外交付时，才允许传 `tier="deliverable", user_approved=true`。

## 3. CLI 回退

```bash
# 已有计划卡直接完工
python3 scripts/render_tasklog.py done <ID> \
  --by antigravity --content "..." --deliverable "锚点名|相对路径"

# 事后补录一张探索已完成卡片
python3 scripts/render_tasklog.py add task \
  --title "..." --unit "..." --tier spike --state done \
  --content "..." --deliverable "锚点名|相对路径"
```
