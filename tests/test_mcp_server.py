"""Tests for scripts/mcp_server.py and the Antigravity workspace plugin bundle."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MCP_SCRIPT = REPO_ROOT / "scripts" / "mcp_server.py"
PLUGIN_DIR = REPO_ROOT / ".agents" / "plugins" / "chain-of-why"


def _load_mcp():
    spec = importlib.util.spec_from_file_location("mcp_server", MCP_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _call_tool(mcp, name, arguments):
    resp = mcp.handle_request({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    })
    assert resp is not None
    result = resp["result"]
    payload = json.loads(result["content"][0]["text"])
    return result["isError"], payload


def test_mcp_protocol_basics():
    mcp = _load_mcp()
    init = mcp.handle_request({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-03-26"},
    })
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert "tools" in init["result"]["capabilities"]
    assert "resources" in init["result"]["capabilities"]
    assert init["result"]["serverInfo"]["name"] == "chain-of-why"

    assert mcp.handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert mcp.handle_request({"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"] == {}

    tools_resp = mcp.handle_request({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    tools = tools_resp["result"]["tools"]
    by_name = {t["name"]: t for t in tools}
    assert set(by_name) == {
        "why_list_tasks",
        "why_get_task",
        "why_create_task",
        "why_complete_task",
        "why_shelve_task",
        "why_update_task",
        "why_batch_update",
        "why_log_event",
        "why_open_board",
        "why_app_board_state",
        "why_app_update_task",
        "why_app_batch_update",
        "why_app_create_task",
    }

    open_board = by_name["why_open_board"]
    assert open_board["_meta"]["ui"]["resourceUri"] == "ui://chain-of-why/board.html"
    entrypoints = open_board["_meta"]["com.google.antigravity/ui"]["entrypoints"]
    ep_by_type = {ep["type"]: ep for ep in entrypoints}
    assert ep_by_type["aux_pane"]["hideFloatingComposer"] is True
    assert "global" in ep_by_type

    for app_tool in ("why_app_board_state", "why_app_update_task", "why_app_batch_update", "why_app_create_task"):
        assert by_name[app_tool]["_meta"]["ui"]["visibility"] == ["app"]

    unknown = mcp.handle_request({"jsonrpc": "2.0", "id": 4, "method": "nope/method"})
    assert unknown["error"]["code"] == -32601


def test_mcp_four_quadrant_lifecycle(tmp_path):
    mcp = _load_mcp()
    proj = str(tmp_path / "demo")

    # 1. Create a planned internal card (default)
    err, created = _call_tool(mcp, "why_create_task", {
        "title": "验证四象限 MCP 链路",
        "unit": "0-data",
        "content": "计划完成数据验证",
        "project_dir": proj,
    })
    assert not err and created["ok"]
    tid = created["id"]
    assert created["task"]["status"] == "planned"
    assert created["task"]["tier"] == "spike"
    assert created["task"]["quadrant"] == "planned"

    # 2. Agent cannot create directly as tier=deliverable without user_approved
    err, adr_denied = _call_tool(mcp, "why_create_task", {
        "title": "未经拍板的交付卡",
        "unit": "0-data",
        "tier": "deliverable",
        "project_dir": proj,
    })
    assert err and "晋升权在用户" in adr_denied["error"]

    # 3. AI completes internal task directly with NO user_approved needed -> spike_done
    err, done_internal = _call_tool(mcp, "why_complete_task", {
        "task_id": tid,
        "by": "antigravity",
        "content": "已完成全部验证",
        "deliverables": [{"label": "MCP 脚本", "url": "scripts/mcp_server.py"}],
        "project_dir": proj,
    })
    assert not err and done_internal["task"]["status"] == "done"
    assert done_internal["task"]["tier"] == "spike"
    assert done_internal["task"]["quadrant"] == "spike_done"

    # 4. Promoting to delivered (tier=deliverable) is gated without user_approved
    err, promo_denied = _call_tool(mcp, "why_update_task", {
        "task_id": tid,
        "tier": "deliverable",
        "project_dir": proj,
    })
    assert err and "晋升权在用户" in promo_denied["error"]

    err, promo_ok = _call_tool(mcp, "why_update_task", {
        "task_id": tid,
        "tier": "deliverable",
        "user_approved": True,
        "project_dir": proj,
    })
    assert not err and promo_ok["task"]["quadrant"] == "delivered"

    # 5. Filter by quadrant='delivered'
    err, listed = _call_tool(mcp, "why_list_tasks", {
        "quadrant": "delivered",
        "project_dir": proj,
    })
    assert not err and [t["id"] for t in listed["tasks"]] == [tid]

    # 6. Shelving an ADR requires user_approved; shelving an internal card does not
    err, shelve_adr_denied = _call_tool(mcp, "why_shelve_task", {
        "task_id": tid,
        "note": "尝试搁置",
        "project_dir": proj,
    })
    assert err and "搁置对外交付项（Deliverable）" in shelve_adr_denied["error"]

    err, idea = _call_tool(mcp, "why_create_task", {
        "title": "备用数据源方案",
        "unit": "0-data",
        "parent": tid,
        "project_dir": proj,
    })
    cid = idea["id"]
    err, shelved = _call_tool(mcp, "why_shelve_task", {
        "task_id": cid,
        "note": "成本过高暂不落地",
        "project_dir": proj,
    })
    assert not err and shelved["task"]["quadrant"] == "shelved"

    # 7. log finding + option; decision still gated by user_approved
    err, _ = _call_tool(mcp, "why_log_event", {
        "task_id": tid,
        "event_type": "option",
        "option_id": "A",
        "text": "采用纯标准库实现",
        "project_dir": proj,
    })
    assert not err
    err, dec_denied = _call_tool(mcp, "why_log_event", {
        "task_id": tid,
        "event_type": "decision",
        "chosen": "A",
        "rationale": "零依赖",
        "project_dir": proj,
    })
    assert err and "裁决权在用户" in dec_denied["error"]


def test_mcp_stdio_subprocess_roundtrip(tmp_path):
    whylog = tmp_path / ".whylog"
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "why_list_tasks", "arguments": {}},
        },
        {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "resources/read",
            "params": {"uri": "ui://chain-of-why/board.html"},
        },
        "not-valid-json",
    ]
    stdin_payload = "\n".join(
        r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)
        for r in requests
    ) + "\n"
    proc = subprocess.run(
        [sys.executable, str(MCP_SCRIPT), "--root", str(whylog)],
        input=stdin_payload,
        text=True,
        capture_output=True,
        check=True,
    )
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert len(lines) == 6
    parsed = [json.loads(ln) for ln in lines]
    assert parsed[0]["id"] == 1 and parsed[0]["result"]["serverInfo"]["name"] == "chain-of-why"
    assert parsed[1]["id"] == 2 and len(parsed[1]["result"]["tools"]) == 13
    assert parsed[2]["id"] == 3 and parsed[2]["result"]["isError"] is False
    assert parsed[3]["id"] == 4 and parsed[3]["result"]["resources"][0]["uri"] == "ui://chain-of-why/board.html"
    assert parsed[4]["id"] == 5 and parsed[4]["result"]["contents"][0]["mimeType"] == "text/html;profile=mcp-app"
    assert parsed[5]["error"]["code"] == -32700


def test_antigravity_plugin_bundle_valid():
    plugin_json = json.loads((PLUGIN_DIR / "plugin.json").read_text(encoding="utf-8"))
    assert plugin_json["name"] == "chain-of-why"
    assert len(plugin_json["suggestedPrompts"]) == 4

    mcp_cfg = json.loads((PLUGIN_DIR / "mcp_config.json").read_text(encoding="utf-8"))
    assert "chain-of-why" in mcp_cfg["mcpServers"]

    hooks_cfg = json.loads((PLUGIN_DIR / "hooks.json").read_text(encoding="utf-8"))
    assert hooks_cfg == {}

    board_md = (PLUGIN_DIR / "skills" / "view-board" / "SKILL.md").read_text(encoding="utf-8")
    assert board_md.startswith("---\nname: view-board\n")
    assert "why_list_tasks" in board_md and "why_open_board" in board_md
    assert "why_batch_update" in board_md

    todo_md = (PLUGIN_DIR / "skills" / "add-todo" / "SKILL.md").read_text(encoding="utf-8")
    assert todo_md.startswith("---\nname: add-todo\n")
    assert 'status="planned"' in todo_md and 'status="shelved"' in todo_md

    do_md = (PLUGIN_DIR / "skills" / "run-task" / "SKILL.md").read_text(encoding="utf-8")
    assert do_md.startswith("---\nname: run-task\n")
    assert "why_complete_task" in do_md and "spike_done" in do_md


def test_why_list_tasks_reports_drift_and_lag_counts(tmp_path):
    repo = tmp_path / "proj"
    whylog = repo / ".whylog"
    whylog.mkdir(parents=True)
    server = _load_mcp()
    server.core.append_event(whylog, {
        "ts": "2026-01-01T10:00", "by": "human", "task": "T-20260101-1",
        "type": "task.new", "title": "old missing", "unit": "1-risk",
        "deliverables": [{"label": "gone", "url": "docs/gone.md"}],
    })
    server.core.append_event(whylog, {
        "ts": "2026-02-01T10:00", "by": "human", "task": "T-20260201-1",
        "type": "task.new", "title": "active", "unit": "1-risk",
    })
    for i in range(4):
        server.core.append_event(whylog, {
            "ts": f"2026-02-01T10:0{i + 1}", "by": "human", "task": "T-20260201-1",
            "type": "obs", "text": f"obs {i}",
        })
    is_err, res = _call_tool(server, "why_list_tasks", {"project_dir": str(repo)})
    assert is_err is False
    assert res["ok"] is True
    assert res["count"] == 2
    assert res["drifted_count"] == 1
    assert res["lagging_count"] == 1


def test_mcp_app_resources_list_and_read(tmp_path, monkeypatch):
    mcp = _load_mcp()
    rlist = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "resources/list"})
    resources = rlist["result"]["resources"]
    assert len(resources) == 1
    assert resources[0]["uri"] == "ui://chain-of-why/board.html"
    assert resources[0]["mimeType"] == "text/html;profile=mcp-app"

    rread = mcp.handle_request({
        "jsonrpc": "2.0",
        "id": 2,
        "method": "resources/read",
        "params": {"uri": "ui://chain-of-why/board.html"},
    })
    content = rread["result"]["contents"][0]
    assert content["mimeType"] == "text/html;profile=mcp-app"
    assert 0 < len(content["text"].encode("utf-8")) < 1024 * 1024
    assert "<script src=" not in content["text"]
    assert "<link rel=" not in content["text"]

    missing = mcp.handle_request({
        "jsonrpc": "2.0",
        "id": 3,
        "method": "resources/read",
        "params": {"uri": "ui://chain-of-why/nope.html"},
    })
    assert missing["error"]["code"] == -32002

    custom = tmp_path / "custom.html"
    custom.write_text("<html><body>override</body></html>", encoding="utf-8")
    monkeypatch.setenv("WHYLOG_APP_HTML", str(custom))
    override = mcp.handle_request({
        "jsonrpc": "2.0",
        "id": 4,
        "method": "resources/read",
        "params": {"uri": "ui://chain-of-why/board.html"},
    })
    assert "override" in override["result"]["contents"][0]["text"]


def test_mcp_app_board_and_batch_closeout(tmp_path):
    mcp = _load_mcp()
    proj = str(tmp_path / "sc_demo")

    _, c1 = _call_tool(mcp, "why_create_task", {
        "title": "一期术语对齐",
        "unit": "0-data",
        "status": "planned",
        "project_dir": proj,
    })
    _, c2 = _call_tool(mcp, "why_create_task", {
        "title": "一期班轮数据清洗",
        "unit": "0-data",
        "status": "done",
        "tier": "spike",
        "project_dir": proj,
    })
    t1, t2 = c1["id"], c2["id"]

    resp = mcp.handle_request({
        "jsonrpc": "2.0",
        "id": 10,
        "method": "tools/call",
        "params": {"name": "why_open_board", "arguments": {"project_dir": proj}},
    })
    result = resp["result"]
    assert result["isError"] is False
    sc = result["structuredContent"]
    assert sc["quadrant_counts"]["planned"] == 1
    assert sc["quadrant_counts"]["spike_done"] == 1
    assert len(sc["tasks"]) == 2
    summary = json.loads(result["content"][0]["text"])
    assert summary["planned_count"] == 1
    assert "quadrant_counts" in summary

    # Direct human UI batch update -> delivered (done + adr)
    err, batch = _call_tool(mcp, "why_app_batch_update", {
        "task_ids": [t1, t2],
        "status": "done",
        "tier": "deliverable",
        "note": "一期正式交付",
        "project_dir": proj,
    })
    assert not err and batch["ok"] and set(batch["updated_ids"]) == {t1, t2}
    assert batch["board"]["quadrant_counts"]["delivered"] == 2

    # Create shelved child card from UI
    err, next_card = _call_tool(mcp, "why_app_create_task", {
        "title": "暂缓探索方向",
        "unit": "0-data",
        "parent": t1,
        "status": "shelved",
        "tier": "spike",
        "project_dir": proj,
    })
    assert not err and next_card["ok"]
    created = next(t for t in next_card["board"]["tasks"] if t["id"] == next_card["id"])
    assert created["parent"] == t1 and created["quadrant"] == "shelved"

    res_read = mcp.handle_request({
        "jsonrpc": "2.0",
        "id": 11,
        "method": "resources/read",
        "params": {"uri": "ui://chain-of-why/board.html"},
    })
    app_html = res_read["result"]["contents"][0]["text"]
    for marker in ("td-panel", "td-subcard", "badge-parent", "badge-fork", "q-badge"):
        assert marker in app_html


def test_batch_update_tasks_agent_gate(tmp_path):
    mcp = _load_mcp()
    whylog = tmp_path / ".whylog"
    tid = mcp.core._api_create_task(whylog, {
        "title": "内部卡片",
        "unit": "0-data",
        "status": "planned",
    })

    # Agent can batch-mark internal cards done/shelved WITHOUT user_approved
    updated = mcp.core.batch_update_tasks(whylog, [tid], status="done", by="antigravity")
    assert updated == [tid]

    # Agent CANNOT batch-promote to adr without user_approved
    try:
        mcp.core.batch_update_tasks(whylog, [tid], tier="deliverable", by="antigravity")
    except ValueError as e:
        assert "晋升权在用户" in str(e)
    else:
        raise AssertionError("expected ValueError for unapproved agent batch adr")

    # Succeeds with user_approved=True
    updated = mcp.core.batch_update_tasks(
        whylog, [tid], tier="deliverable", by="antigravity", user_approved=True
    )
    assert updated == [tid]

    # Agent CANNOT batch-shelve an existing ADR without user_approved
    try:
        mcp.core.batch_update_tasks(whylog, [tid], status="shelved", by="antigravity")
    except ValueError as e:
        assert "搁置对外交付项（Deliverable）" in str(e)
    else:
        raise AssertionError("expected ValueError for unapproved agent batch shelve of ADR")


def test_project_registry_and_smart_fallback(tmp_path, monkeypatch):
    reg_file = tmp_path / "projects.json"
    monkeypatch.setenv("WHYLOG_REGISTRY", str(reg_file))
    tool_repo = tmp_path / "tool_repo"
    (tool_repo / ".git").mkdir(parents=True)
    work_repo = tmp_path / "work_repo"
    (work_repo / ".whylog").mkdir(parents=True)

    mcp = _load_mcp()
    tid = mcp.core._api_create_task(work_repo / ".whylog", {
        "title": "一期术语对齐",
        "unit": "0-data",
        "status": "planned",
    })

    monkeypatch.chdir(tool_repo)

    err, res1 = _call_tool(mcp, "why_open_board", {"project_dir": str(work_repo)})
    assert not err
    assert res1["project_dir"] == str(work_repo.resolve())

    resp = mcp.handle_request({
        "jsonrpc": "2.0",
        "id": 99,
        "method": "tools/call",
        "params": {"name": "why_open_board", "arguments": {}},
    })
    sc = resp["result"]["structuredContent"]
    assert sc["project_dir"] == str(work_repo.resolve())
    assert [t["id"] for t in sc["tasks"]] == [tid]
    assert any(kp["path"] == str(work_repo.resolve()) for kp in sc["known_projects"])


def test_mcp_contract_fields_create_update_complete(tmp_path):
    mcp = _load_mcp()
    proj = str(tmp_path / "contract_proj")

    err, created = _call_tool(mcp, "why_create_task", {
        "title": "路径风险评分原型",
        "unit": "3-optimization",
        "status": "planned",
        "purpose": "在寻路中纳入地缘风险",
        "input": "国家月度风险面板与航线网络",
        "action": "上偏矩罚项寻路",
        "output": "风险评分与避险对比",
        "project_dir": proj,
    })
    assert not err and created["ok"]
    tid = created["id"]

    err, upd = _call_tool(mcp, "why_log_event", {
        "task_id": tid,
        "event_type": "update",
        "input": "国家月度风险面板、港口/咽喉映射与海空航线",
        "action": "内环上偏矩罚项，外环国家共因去重",
        "project_dir": proj,
    })
    assert not err and upd["event"]["type"] == "task.update"
    assert upd["task"]["contract"]["input"] == "国家月度风险面板、港口/咽喉映射与海空航线"

    err, done = _call_tool(mcp, "why_complete_task", {
        "task_id": tid,
        "content": "完成原型与典型 O-D 灵敏度对照。",
        "output": "风险评分模块与灵敏度报告",
        "deliverables": ["方案文档|docs/rfc.md"],
        "project_dir": proj,
    })
    assert not err and done["ok"]
    assert done["task"]["quadrant"] == "spike_done"
    assert done["task"]["contract"]["output"] == "风险评分模块与灵敏度报告"
    assert done["task"]["deliverables"] == [{"label": "方案文档", "url": "docs/rfc.md"}]
