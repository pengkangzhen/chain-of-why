---
name: chain-of-why
description: >-
  Manage and execute task cards on the local Chain of Why Kanban board.
  Use when the user asks to view completed/pending tasks, check claimable
  cards, claim a task to execute, fork a subtask, log research findings or
  decisions, check delivery boundaries (ADR / RFC / Spike), or submit
  finished work and deliverables for review.
  当用户提到“看看板/待办任务/待认领卡片/认领任务/裂变子任务/补录已完成/提交待验收/落账/交付边界”时使用。
---

# Chain of Why — 任务卡片认领、裂变与边界规程

本地 `.whylog/chain.jsonl` 是唯一写入源；`.whylog/tasks.json` 是自动投影的合并终态 JSON 快照（供外部程序及无 MCP 环境按需读取）；`.whylog/view/*.html` 是面向人类的交互看板。

**已挂载 MCP 时，一律通过 `why_*` 工具按需查询，禁止用 `read_file` 全量读取 `.whylog/tasks.json` 或 `.whylog/chain.jsonl`**（避免把历史 `done`/`archived` 记录整本塞进上下文，也避免与 MCP 重复读取）。仅在未挂载 MCP 的环境（如 Claude Code / Codex）才回退到 CLI `python3 scripts/render_tasklog.py` 或按需读取 `.whylog/tasks.json`。**无需常驻 Hook 开局注入或关键词拦截，按需拉取即可。**

## 工具对照表

| 动作 | MCP 工具（优先） | CLI 回退 |
|---|---|---|
| 查看未结进度 / 接下来做什么 | `why_list_tasks(include_done=false)` | `python3 scripts/render_tasklog.py ls --json` |
| 查看待认领任务 | `why_list_tasks(status="todo", unassigned_only=true)` | `python3 scripts/render_tasklog.py ls --status todo --unassigned --json` |
| 按层查交付边界 | `why_list_tasks(tier="adr")` | `python3 scripts/render_tasklog.py delivery --tier adr`（或读 `.whylog/tasks.json`） |
| 打开交互看板 / 批量收口验收 | `why_open_board(status=..., tier=...)` | `python3 scripts/render_tasklog.py serve --open` |
| 读取单卡详情 | `why_get_task(task_id=...)` | `python3 scripts/render_tasklog.py show <ID> --json` |
| 新增 / 裂变任务 | `why_create_task(title=..., unit=..., tier="spike", parent=..., status="todo")` | `python3 scripts/render_tasklog.py add task --title "..." --unit "..." --tier spike --parent <ID> --state todo` |
| 认领任务 | `why_claim_task(task_id=..., by="antigravity")` | `python3 scripts/render_tasklog.py claim <ID> --by antigravity` |
| 记录过程节点 | `why_log_event(task_id=..., event_type=..., ...)` | `python3 scripts/render_tasklog.py add <obs\|finding\|option\|decision\|impact\|link\|note\|update> --task <ID> ...` |
| 提交待验收 | `why_submit_task(task_id=..., content=..., deliverables=[...])` | `python3 scripts/render_tasklog.py submit <ID> --content "..." --deliverable "名称\|路径"` |
| 释放 / 阻塞 | `why_unclaim_task(task_id=..., state="todo"\|"blocked", note=...)` | `python3 scripts/render_tasklog.py unclaim <ID> --state blocked --note "..."` |
| 验收通过 | `why_approve_task(task_id=..., user_approved=true)` | `python3 scripts/render_tasklog.py approve <ID> --by antigravity --user-approved` |

> **多工作区环境（必传 `project_dir`）**：调用任意 `why_*` MCP 工具（含 `why_open_board`）时，显式传入当前工作区根目录 `project_dir`（如当前项目绝对路径），避免复用其他工作区启动的 MCP 进程时落到错误的默认目录。

## 生命周期与防污染铁律

1. **安全默认**：所有新建或探索性任务，默认 `tier="spike"`、文档落入 `spikes/` 或 `rfc/`。
2. **晋升锁死在用户**：未经用户在对话中明确拍板，禁止将任务新建或晋升为 `tier="adr"`（须带 `user_approved=true` / `--user-approved`）。
3. **遇分叉即裂变，禁污染 ADR 主文档**：
   - 修改已定案 `adr` 文档时，仅限于修复 Bug 或补全已拍板细节；
   - 若对话中衍生出新思路、候选对比方案或未拍板构想，**禁止写入原 ADR 主文档**——必须物理拆到 `rfc/` 或 `spikes/`，并调用 `why_create_task(..., parent=<ADR_ID>, tier="rfc"|"spike")` 绑定父卡。
4. **交付边界按需拉取**：凡涉及项目进展总结、模型/I/O 盘点或对外业务汇报，优先调用 `why_list_tasks(tier="adr")`（无 MCP 时回退 CLI `delivery --tier adr` 或 `.whylog/tasks.json`），**仅 `adr` 可纳入正式交付清单**；`rfc` 单列为待决策项；`spike` 与 `archived` 严禁混入。
5. **漂移与滞后校准（防上下文腐烂）**：若 `why_list_tasks` / `why_get_task` 返回的卡片带有 `drift`（`modified_after_card` 文件比卡片新，或 `missing` 文件缺失）或 `lag`（相对项目最新活动明显滞后），**不得把卡片旧摘要直接当作当前事实**——应先核对关联文件或用 `git log --since=<ts1> -- <path>` 检查增量改动，并在回复中明确提示用户是否同步更新或归档该卡。
6. **卡片粒度 = 本轮阶段任务，禁建「无限期持续维护」卡**：
   - 每张卡片只代表当前阶段可验收的一步，不代表某份活文档（如术语表、用户故事、建模文档）的整个项目周期。
   - 建卡或更新卡片 `title`/`content`/`purpose` 时，禁止只写无边界动词（如「持续维护」「持续迭代」「配合推进」），必须写明本轮阶段目标与收口口径。
   - **阶段产出落地即进 `pending_review`**：只要本轮交付物或阶段结论完成，即使该文档后续迭代还会再改，AI 必须立即调用 `why_submit_task` 推进到 `pending_review`，不得把已出产出的卡滞留在 `in_progress`。
   - **后续再更新 = 开新卡 + 衔接**：未来迭代再次修订同一活文档时，新建一张阶段任务卡并用 `parent` 或 `link` 挂回前序卡片，保持因果链连续、看板清爽。

## 标准认领与执行流程

1. **查队列**：调用 `why_list_tasks(status="todo", unassigned_only=true)` 拿到待认领卡片，向用户简要报出标题（ID 放括号内）。
2. **读详情**：调用 `why_get_task(task_id)` 确认任务目的、现有内容、已有交付物、父子关系和关联因果链。
3. **先认领再动手**：正式执行前调用 `why_claim_task(task_id, by="antigravity")`。若提示已被他人认领或已处于 `pending_review`/`done`，停下来询问用户，不要擅自 `--force` 接管。
4. **过程留痕**：遇到有价值的现象、调研结论、根因、实证结果时，调用 `why_log_event` 记 `finding`（`kind`: `survey` / `cause` / `trial`）或 `obs` / `impact`。
   - **裁决权在用户**：未经用户在对话中明确拍板，禁止调用 `why_log_event(event_type="decision", user_approved=true)`。
5. **交差到「待验收」**：完成工作后，调用 `why_submit_task` 写入精炼结果摘要与交付物链接（本地相对路径如 `outputs/report.md` 或 URL），状态自动变为 `pending_review`（待验收）。
   - **验收权在用户**：不要自行标 `done`；只有用户在对话中明确说“验收通过/标为已完成”时，才可带 `user_approved=true` 调用 `why_approve_task`。
   - **批量收口提示**：完成一批阶段任务，或发现多张 `in_progress` 卡已带交付物 / 明显滞后时，主动调用 `why_open_board` 弹出交互看板供用户在 Antigravity 内直接勾选并批量标为 `done`（或在无面板环境列出分组收口清单供用户一次性批复）。
6. **卡住时及时释放**：缺少外部输入、权限或需要用户裁决时，调用 `why_unclaim_task(task_id, state="blocked", note="卡点说明")`，把控制权交回看板。
