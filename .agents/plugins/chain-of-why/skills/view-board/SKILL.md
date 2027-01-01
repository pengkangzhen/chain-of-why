---
name: view-board
description: >-
  Manage and inspect the four-quadrant Chain of Why project asset board: view
  delivered (Deliverable), internal done, planned work, and shelved ideas; open the
  interactive board UI; run triage/hygiene cleanup; and promote deliverables.
  触发词："view-board"、"看看板"、"看进度"、"项目全景"、"待办任务"、"想过未落地"、"交付边界"、"Deliverable 清单"、"批量收口"、"清理看板"、"打开看板"。
---

# view-board — 四象限项目全景与交付边界规程

本地 `.whylog/chain.jsonl` 是唯一写入源；`.whylog/tasks.json` 是自动投影的 JSON 快照；`.whylog/view/*.html`（或 `http://127.0.0.1:8765/`）是面向人类的交互看板。

核心是回答四个问题，形成 **2×2 四象限**：

| 象限 (`quadrant`) | 组合条件 | 含义 |
|---|---|---|
| **正式交付 (`delivered`)** | `status="done"` + `tier="deliverable"` | 已完成，纳入正式主线 / 可对外汇报交付 |
| **探索已完成 (`spike_done`)** | `status="done"` + `tier="spike"` | 已完成，Spike 探索备查，不对外交付（AI 完工默认落入此处，免审批） |
| **计划要做 (`planned`)** | `status="planned"` | 明确准备做，尚未落地 |
| **想过未落地 (`shelved`)** | `status="shelved"` | 聊过、调研过、出过方案，但决定暂不做 / 搁置（可见但不污染待办） |

**已挂载 MCP 时，一律通过 `why_*` 工具按需查询，禁止用 `read_file` 全量读取 `.whylog/tasks.json` 或 `.whylog/chain.jsonl`**。仅在未挂载 MCP 的环境才回退到 CLI `python3 scripts/render_tasklog.py`。

> **分工约定**：`view-board` 负责**看全景、查交付边界、看板大扫除与晋升对外交付**；不动代码只记「计划要做」或「想过未落地」用 [`add-todo`](../add-todo/SKILL.md)；要 AI **动手完成任务并自动标为探索已完成**用 [`run-task`](../run-task/SKILL.md)。

## 工具对照表

| 动作 | MCP 工具（优先） | CLI 回退 |
|---|---|---|
| 查看项目全景 / 按象限筛选 | `why_list_tasks(quadrant=...)` | `python3 scripts/render_tasklog.py ls --quadrant ... --json` |
| 查正式交付边界 | `why_list_tasks(quadrant="delivered")` | `python3 scripts/render_tasklog.py delivery --quadrant delivered` |
| 打开交互看板 | `why_open_board(quadrant=...)` | `python3 scripts/render_tasklog.py serve --open` |
| 读取单卡详情 | `why_get_task(task_id=...)` | `python3 scripts/render_tasklog.py show <ID> --json` |
| 标为想过未落地 | `why_shelve_task(task_id=..., note=...)` | `python3 scripts/render_tasklog.py shelve <ID> --note "..."` |
| 批量更新 / 看板大扫除 | `why_batch_update(task_ids=[...], status=..., tier=...)` | — |
| 晋升为正式交付（Deliverable） | `why_update_task(task_id=..., tier="deliverable", status="done", user_approved=true)` | `python3 scripts/render_tasklog.py promote <ID> --done --user-approved` |

> **多工作区环境（必传 `project_dir`）**：调用任意 `why_*` MCP 工具（含 `why_open_board`）时，显式传入当前项目绝对路径。

## 边界与门禁规则

1. **晋升权在用户**：未经用户在对话中明确拍板，禁止将卡片设为 `tier="deliverable"`（正式交付）或降级/搁置已有 `adr`（须带 `user_approved=true`）。
2. **交付边界隔离**：凡涉及对外汇报或正式清单盘点，仅取 `delivered`（`status="done"` + `tier="deliverable"`）；`spike_done` 单列为Spike 探索，`shelved` 仅作备忘，严禁混入正式交付。
3. **漂移与滞后校准**：若 `why_list_tasks` 返回的卡片带 `drift`（文件比卡片新或缺失）或 `lag`（`planned` 卡片相对项目最新活动明显滞后），先核对关联文件或 `git log`，再提示用户是否更新或收口。
4. **一键看板大扫除（Triage / Hygiene）**：当用户说“清理一下看板”时，AI 自动盘点所有陈旧 `planned` 卡、标题含“搁置”的卡、以及已产出结果的卡，整理成一张**带建议动作（`done` / `shelved` / 保留）的精简清单**；用户确认后调用 `why_batch_update` 一次性清理完毕。
