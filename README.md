# Chain of Why — 四象限项目全景看板与决策日志

[中文](#chain-of-why--四象限项目全景看板与决策日志) · [English](#english)

> Append-only decision log & four-quadrant project asset board for exploratory research. 本地 JSONL 事件流（`.whylog/chain.jsonl`）是唯一事实源，HTML 视图随写随生，纯 Python 3 标准库、零依赖。

**解决什么问题**：日常用 AI 做研究/开发，不需要一套繁琐的 Jira 工单流（`todo → in_progress → pending_review → blocked → done`）。你真正需要的是打开 `http://127.0.0.1:8765/` 一眼看清**四个问题**：

| 象限 (`quadrant`) | 组合条件 | 含义 |
|---|---|---|
| **正式交付 (`delivered`)** | `status="done"` + `tier="deliverable"` | 已完成，纳入正式主线 / 可对外汇报交付 |
| **探索已完成 (`spike_done`)** | `status="done"` + `tier="spike"` | 已完成，Spike 探索备查，不对外交付（AI 完工默认自动落入此处，**免人工审批**） |
| **计划要做 (`planned`)** | `status="planned"` | 明确准备做，尚未落地 |
| **想过未落地 (`shelved`)** | `status="shelved"` | 聊过、调研过、出过方案，但决定暂不做 / 搁置（可见，不污染待办） |

> 历史 `.whylog/chain.jsonl` 中的旧状态（`todo / in_progress / pending_review / blocked / active / decided / promoted / dropped`）与旧层级（`spike / rfc / archived`）在**读取时自动无损归一化**到四象限模型，无需手动迁移旧数据。

## 本地看板（`http://127.0.0.1:8765/`）

- **双视图切换**：`按模块` | `按四象限`（偏好保存在 `localStorage`）。四象限视图固定展示 `计划要做 / 探索已完成 / 正式交付 / 想过未落地` 四列，拖拽卡片直接切换象限。
- **顶部筛选栏**：四象限计数胶囊、全文搜索、默认全部开启的四象限开关芯片、内容筛选（`全部 / 有交付物 / 有方案 / 有裁决 / 有衔接`）、隐藏空列。
- **卡片一键直达操作**：
  - `计划要做`：`✓ 已落地`（落入探索已完成） | `⏸ 暂未落地`（落入想过未落地）
  - `探索已完成`：`★ 设为对外交付`（升入正式交付 Deliverable）
  - `正式交付`：`↩ 降为 Spike`
  - `想过未落地`：`↻ 重新计划`
- **子任务抽屉与详情页**：点击卡片打开右侧抽屉查看/裂变子任务；单卡 `T-*.html` 保留完整因果树（`obs / finding / option / decision / link`）。
- **JSON 快照自动投影**：每次写入同步更新 `.whylog/tasks.json`（`schema_version: 2`），包含 `by_quadrant`、`by_status`、`by_tier` 计数。

## Quick start

```bash
# 1. 验证
uv run --with pytest pytest -q

# 2. 记「计划要做」 / 「想过未落地」 / 直接落「探索已完成」
python3 scripts/render_tasklog.py add task \
    --title "调研某新数据源" --unit "0-data" --tier spike --state planned \
    --content "评估覆盖率与更新频率"
python3 scripts/render_tasklog.py add task \
    --title "候选方案 X（暂不采纳）" --unit "1-risk" --tier spike --state shelved \
    --content "成本过高且收益不明显，先保留备忘"
python3 scripts/render_tasklog.py done @last --by antigravity --content "已完成验证"

# 3. 晋升为正式对外交付（agent 须 --user-approved）
python3 scripts/render_tasklog.py promote T-20270101-1 --done --user-approved

# 4. 打开本地交互看板（127.0.0.1:8765）
python3 scripts/render_tasklog.py serve --open

# 5. 查看四象限清单与体检
python3 scripts/render_tasklog.py delivery
python3 scripts/render_tasklog.py ls --quadrant delivered --json
python3 scripts/render_tasklog.py doctor
```

## Antigravity Plugin（MCP + Skills）

内置零依赖插件 `.agents/plugins/chain-of-why/`：

- **MCP Server**（`scripts/mcp_server.py`）：
  - `why_list_tasks` / `why_get_task` / `why_create_task`
  - `why_complete_task`（直接完成落入 `spike_done`，免人工审批；传 `tier="deliverable"` 须 `user_approved=true`）
  - `why_shelve_task`（标为 `shelved` 想过未落地）
  - `why_update_task` / `why_batch_update`（支持看板大扫除批量清理；碰 `adr` 须 `user_approved=true`）
  - `why_log_event`（追加 `obs/finding/option/decision/impact/link/note/update`；`decision` 须 `user_approved=true`）
  - `why_open_board`（打开嵌入式 MCP App 看板 `scripts/mcp_app.html`）
- **Skills**：
  - `view-board`：查看四象限全景、交付边界、打开看板、执行看板大扫除；
  - `add-todo`：不动代码，只登记「计划要做」或「想过未落地」；
  - `run-task`：执行任务并直接落入「探索已完成」，免人工验收排队。

## License

MIT

---

## English

# Chain of Why — Four-Quadrant Project Asset Board & Decision Log

> Append-only decision log & four-quadrant project asset board for exploratory research. `.whylog/chain.jsonl` is the single source of truth; HTML views and `.whylog/tasks.json` regenerate automatically; pure Python 3 stdlib, zero runtime dependencies.

Instead of a heavy Jira-style workflow (`todo → in_progress → pending_review → blocked → done`), Chain of Why focuses on **four questions**:

| Quadrant | Condition | Meaning |
|---|---|---|
| **Delivered (`delivered`)** | `status="done"` + `tier="deliverable"` | Completed and approved for external delivery |
| **Internal Done (`spike_done`)** | `status="done"` + `tier="spike"` | Completed internally for reference, not external delivery (default for AI completion, no approval queue) |
| **Planned (`planned`)** | `status="planned"` | Planned work not yet completed |
| **Shelved (`shelved`)** | `status="shelved"` | Explored or discussed ideas not pursued / shelved (visible without cluttering planned work) |

Legacy events in `.whylog/chain.jsonl` (`todo/in_progress/pending_review/blocked/active/decided/promoted/dropped`, `spike/rfc/archived`) are normalized automatically on read.

## Quick start

```bash
uv run --with pytest pytest -q
python3 scripts/render_tasklog.py serve --open
python3 scripts/render_tasklog.py delivery
python3 scripts/render_tasklog.py doctor
```

## License

MIT
