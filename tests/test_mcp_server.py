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
    assert init["result"]["serverInfo"]["name"] == "chain-of-why"

    assert mcp.handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert mcp.handle_request({"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"] == {}

    tools = mcp.handle_request({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})["result"]["tools"]
    by_name = {t["name"]: t for t in tools}
    assert set(by_name) == {
        "why_list_tasks",
        "why_get_task",
        "why_create_task",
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
    ep_by_type = {ep["type"]: ep for ep in open_board["_meta"]["com.google.antigravity/ui"]["entrypoints"]}
    assert ep_by_type["aux_pane"]["hideFloatingComposer"] is True
    assert "global" in ep_by_type

    for app_tool in ("why_app_board_state", "why_app_update_task", "why_app_batch_update", "why_app_create_task"):
        assert by_name[app_tool]["_meta"]["ui"]["visibility"] == ["app"]

    assert mcp.handle_request({"jsonrpc": "2.0", "id": 4, "method": "nope/method"})["error"]["code"] == -32601


def test_mcp_two_state_lifecycle(tmp_path):
    mcp = _load_mcp()
    proj = str(tmp_path / "demo")

    # 1. Default creates todo directly (zero approval)
    err, created = _call_tool(mcp, "why_create_task", {
        "title": "验证两态 MCP 链路",
        "unit": "0-data",
        "content": "完成数据验证原型",
        "deliverables": [{"label": "MCP 脚本", "url": "scripts/mcp_server.py"}],
        "project_dir": proj,
    })
    assert not err and created["ok"]
    tid = created["id"]
    assert created["task"]["status"] == "todo"

    # 2. Agent can create directly as done without approval
    err, created_done = _call_tool(mcp, "why_create_task", {
        "title": "直接完成卡",
        "unit": "0-data",
        "status": "done",
        "project_dir": proj,
    })
    assert not err and created_done["task"]["status"] == "done"

    # 3. Updating todo -> done requires no approval
    err, done_ok = _call_tool(mcp, "why_update_task", {
        "task_id": tid,
        "status": "done",
        "project_dir": proj,
    })
    assert not err and done_ok["task"]["status"] == "done"

    # 4. Reopening done -> todo requires no approval
    err, reopen_ok = _call_tool(mcp, "why_update_task", {
        "task_id": tid,
        "status": "todo",
        "project_dir": proj,
    })
    assert not err and reopen_ok["task"]["status"] == "todo"

    # 5. Filter by status='todo'
    err, listed = _call_tool(mcp, "why_list_tasks", {"status": "todo", "project_dir": proj})
    assert not err and [t["id"] for t in listed["tasks"]] == [tid]

    # 6. Decision still gated by user_approved
    err, _ = _call_tool(mcp, "why_log_event", {
        "task_id": tid, "event_type": "option", "option_id": "A", "text": "方案 A", "project_dir": proj,
    })
    assert not err
    err, dec_denied = _call_tool(mcp, "why_log_event", {
        "task_id": tid, "event_type": "decision", "chosen": "A", "rationale": "零依赖", "project_dir": proj,
    })
    assert err and "裁决权在用户" in dec_denied["error"]


def test_mcp_stdio_subprocess_roundtrip(tmp_path):
    whylog = tmp_path / ".whylog"
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "why_list_tasks", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
        {"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": "ui://chain-of-why/board.html"}},
        "not-valid-json",
    ]
    stdin_payload = "\n".join(r if isinstance(r, str) else json.dumps(r, ensure_ascii=False) for r in requests) + "\n"
    proc = subprocess.run(
        [sys.executable, str(MCP_SCRIPT), "--root", str(whylog)],
        input=stdin_payload, text=True, capture_output=True, check=True,
    )
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert len(lines) == 6
    parsed = [json.loads(ln) for ln in lines]
    assert parsed[0]["result"]["serverInfo"]["name"] == "chain-of-why"
    assert len(parsed[1]["result"]["tools"]) == 11
    assert parsed[2]["result"]["isError"] is False
    assert parsed[3]["result"]["resources"][0]["uri"] == "ui://chain-of-why/board.html"
    assert parsed[4]["result"]["contents"][0]["mimeType"] == "text/html;profile=mcp-app"
    assert parsed[5]["error"]["code"] == -32700


def test_antigravity_plugin_bundle_valid():
    plugin_json = json.loads((PLUGIN_DIR / "plugin.json").read_text(encoding="utf-8"))
    assert plugin_json["name"] == "chain-of-why"
    assert len(plugin_json["suggestedPrompts"]) == 4

    mcp_cfg = json.loads((PLUGIN_DIR / "mcp_config.json").read_text(encoding="utf-8"))
    assert "chain-of-why" in mcp_cfg["mcpServers"]

    assert json.loads((PLUGIN_DIR / "hooks.json").read_text(encoding="utf-8")) == {}
    assert (PLUGIN_DIR / "skills" / "add-todo" / "SKILL.md").exists()

    board_md = (PLUGIN_DIR / "skills" / "view-board" / "SKILL.md").read_text(encoding="utf-8")
    assert board_md.startswith("---\nname: view-board\n")
    assert "why_list_tasks" in board_md and "why_open_board" in board_md

    todo_md = (PLUGIN_DIR / "skills" / "add-todo" / "SKILL.md").read_text(encoding="utf-8")
    assert todo_md.startswith("---\nname: add-todo\n")
    assert 'status: "todo"' in todo_md or '"status": "todo"' in todo_md

    do_md = (PLUGIN_DIR / "skills" / "run-task" / "SKILL.md").read_text(encoding="utf-8")
    assert do_md.startswith("---\nname: run-task\n")
    assert "why_create_task" in do_md and '"status": "done"' in do_md


def test_why_list_tasks_reports_drift_count(tmp_path):
    repo = tmp_path / "proj"
    whylog = repo / ".whylog"
    whylog.mkdir(parents=True)
    server = _load_mcp()
    server.core.append_event(whylog, {
        "ts": "2026-01-01T10:00", "by": "human", "task": "T-20260101-1",
        "type": "task.new", "title": "missing file", "unit": "1-risk",
        "deliverables": [{"label": "gone", "url": "docs/gone.md"}],
    })
    is_err, res = _call_tool(server, "why_list_tasks", {"project_dir": str(repo)})
    assert is_err is False and res["count"] == 1 and res["drifted_count"] == 1


def test_mcp_app_resources_list_and_read(tmp_path, monkeypatch):
    mcp = _load_mcp()
    rlist = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "resources/list"})
    assert len(rlist["result"]["resources"]) == 1
    rread = mcp.handle_request({
        "jsonrpc": "2.0", "id": 2, "method": "resources/read",
        "params": {"uri": "ui://chain-of-why/board.html"},
    })
    text = rread["result"]["contents"][0]["text"]
    assert 0 < len(text.encode("utf-8")) < 1024 * 1024
    assert "<script src=" not in text and "<link rel=" not in text

    missing = mcp.handle_request({
        "jsonrpc": "2.0", "id": 3, "method": "resources/read",
        "params": {"uri": "ui://chain-of-why/nope.html"},
    })
    assert missing["error"]["code"] == -32002

    custom = tmp_path / "custom.html"
    custom.write_text("<html><body>override</body></html>", encoding="utf-8")
    monkeypatch.setenv("WHYLOG_APP_HTML", str(custom))
    override = mcp.handle_request({
        "jsonrpc": "2.0", "id": 4, "method": "resources/read",
        "params": {"uri": "ui://chain-of-why/board.html"},
    })
    assert "override" in override["result"]["contents"][0]["text"]


def test_mcp_app_board_and_batch_toggle(tmp_path):
    mcp = _load_mcp()
    proj = str(tmp_path / "sc_demo")
    _, c1 = _call_tool(mcp, "why_create_task", {"title": "一期术语对齐", "unit": "0-data", "project_dir": proj})
    _, c2 = _call_tool(mcp, "why_create_task", {"title": "一期班轮清洗", "unit": "0-data", "project_dir": proj})
    t1, t2 = c1["id"], c2["id"]

    resp = mcp.handle_request({
        "jsonrpc": "2.0", "id": 10, "method": "tools/call",
        "params": {"name": "why_open_board", "arguments": {"project_dir": proj}},
    })
    sc = resp["result"]["structuredContent"]
    assert sc["counts"] == {"todo": 2, "done": 0}
    summary = json.loads(resp["result"]["content"][0]["text"])
    assert summary["total"] == 2 and summary["counts"]["todo"] == 2 and summary["todo_count"] == 2
    assert len(summary["todo_tasks"]) == 2

    err, batch = _call_tool(mcp, "why_app_batch_update", {
        "task_ids": [t1, t2], "status": "done", "note": "全部完成", "project_dir": proj,
    })
    assert not err and set(batch["updated_ids"]) == {t1, t2}
    assert batch["board"]["counts"] == {"todo": 0, "done": 2}

    err, child = _call_tool(mcp, "why_app_create_task", {
        "title": "后续子卡", "unit": "0-data", "parent": t1, "status": "todo", "project_dir": proj,
    })
    assert not err and child["ok"]
    created = next(t for t in child["board"]["tasks"] if t["id"] == child["id"])
    assert created["parent"] == t1 and created["status"] == "todo"

    import re
    app_html = mcp.handle_request({
        "jsonrpc": "2.0", "id": 11, "method": "resources/read",
        "params": {"uri": "ui://chain-of-why/board.html"},
    })["result"]["contents"][0]["text"]
    decoded = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), app_html)
    for marker in ("td-panel", "td-subcard", "badge-parent", "badge-fork", "q-badge", "待做", "已完成"):
        assert marker in decoded
    for stale in ("正式交付", "降为内部 Spike"):
        assert stale not in decoded


def test_batch_update_tasks_zero_gate(tmp_path):
    mcp = _load_mcp()
    whylog = tmp_path / ".whylog"
    tid = mcp.core._api_create_task(whylog, {"title": "待办卡", "unit": "0-data"})
    assert mcp.core.batch_update_tasks(whylog, [tid], status="done", by="antigravity") == [tid]
    assert mcp.core.batch_update_tasks(whylog, [tid], status="todo", by="antigravity") == [tid]


def test_project_registry_and_smart_fallback(tmp_path, monkeypatch):
    reg_file = tmp_path / "projects.json"
    monkeypatch.setenv("WHYLOG_REGISTRY", str(reg_file))
    tool_repo = tmp_path / "tool_repo"
    (tool_repo / ".git").mkdir(parents=True)
    work_repo = tmp_path / "work_repo"
    (work_repo / ".whylog").mkdir(parents=True)

    mcp = _load_mcp()
    tid = mcp.core._api_create_task(work_repo / ".whylog", {"title": "一期术语对齐", "unit": "0-data"})
    monkeypatch.chdir(tool_repo)

    err, res1 = _call_tool(mcp, "why_open_board", {"project_dir": str(work_repo)})
    assert not err and res1["project_dir"] == str(work_repo.resolve())

    sc = mcp.handle_request({
        "jsonrpc": "2.0", "id": 99, "method": "tools/call",
        "params": {"name": "why_open_board", "arguments": {}},
    })["result"]["structuredContent"]
    assert sc["project_dir"] == str(work_repo.resolve())
    assert [t["id"] for t in sc["tasks"]] == [tid]


def test_mcp_contract_fields_create_update(tmp_path):
    mcp = _load_mcp()
    proj = str(tmp_path / "contract_proj")
    err, created = _call_tool(mcp, "why_create_task", {
        "title": "路径风险评分原型", "unit": "3-optimization",
        "purpose": "在寻路中纳入地缘风险", "input": "风险面板", "action": "上偏矩罚项", "output": "原型",
        "project_dir": proj,
    })
    assert not err and created["task"]["status"] == "todo"
    tid = created["id"]

    err, upd = _call_tool(mcp, "why_log_event", {
        "task_id": tid, "event_type": "update",
        "input": "风险面板与航线", "output": "评分模块", "project_dir": proj,
    })
    assert not err and upd["task"]["contract"]["input"] == "风险面板与航线"
    assert upd["task"]["contract"]["output"] == "评分模块"
