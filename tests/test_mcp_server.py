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
        "why_claim_task",
        "why_unclaim_task",
        "why_log_event",
        "why_submit_task",
        "why_approve_task",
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


def test_mcp_full_task_lifecycle(tmp_path):
    mcp = _load_mcp()
    proj = str(tmp_path / "demo")

    err, created = _call_tool(mcp, "why_create_task", {
        "title": "验证 MCP 认领链路",
        "unit": "0-data",
        "content": "通过 MCP 工具创建并完成任务",
        "project_dir": proj,
    })
    assert not err and created["ok"]
    tid = created["id"]
    assert created["task"]["status"] == "todo"
    assert created["task"]["tier"] == "spike"

    # agent cannot create directly as tier=adr without user_approved
    err, adr_denied = _call_tool(mcp, "why_create_task", {
        "title": "未经拍板的交付卡",
        "unit": "0-data",
        "tier": "adr",
        "project_dir": proj,
    })
    assert err and "晋升权在用户" in adr_denied["error"]

    # agent cannot promote to tier=adr via why_log_event(update) without user_approved
    err, promo_denied = _call_tool(mcp, "why_log_event", {
        "task_id": tid,
        "event_type": "update",
        "tier": "adr",
        "project_dir": proj,
    })
    assert err and "晋升权在用户" in promo_denied["error"]

    err, promo_ok = _call_tool(mcp, "why_log_event", {
        "task_id": tid,
        "event_type": "update",
        "tier": "adr",
        "user_approved": True,
        "project_dir": proj,
    })
    assert not err and promo_ok["task"]["tier"] == "adr"

    err, listed = _call_tool(mcp, "why_list_tasks", {
        "status": "todo",
        "tier": "adr",
        "unassigned_only": True,
        "project_dir": proj,
    })
    assert not err and [t["id"] for t in listed["tasks"]] == [tid]

    err, detail = _call_tool(mcp, "why_get_task", {"task_id": tid, "project_dir": proj})
    assert not err and detail["task"]["title"] == "验证 MCP 认领链路"

    # claim by antigravity, reject by other agent
    err, claimed = _call_tool(mcp, "why_claim_task", {
        "task_id": tid,
        "by": "antigravity",
        "project_dir": proj,
    })
    assert not err and claimed["task"]["assignee"] == "antigravity"
    err, conflict = _call_tool(mcp, "why_claim_task", {
        "task_id": tid,
        "by": "claude-code",
        "project_dir": proj,
    })
    assert err and not conflict["ok"]

    # log finding + option, decision rejected without user_approved
    err, _ = _call_tool(mcp, "why_log_event", {
        "task_id": tid,
        "event_type": "finding",
        "kind": "trial",
        "text": "stdio 协议握手通过",
        "project_dir": proj,
    })
    assert not err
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

    # submit -> pending_review
    err, submitted = _call_tool(mcp, "why_submit_task", {
        "task_id": tid,
        "by": "antigravity",
        "content": "完成全部工具与测试",
        "deliverables": [{"label": "MCP 脚本", "url": "scripts/mcp_server.py"}],
        "project_dir": proj,
    })
    assert not err and submitted["task"]["status"] == "pending_review"
    assert submitted["task"]["deliverables"][0]["url"] == "scripts/mcp_server.py"

    # approve gated without user_approved, succeeds with user_approved=True
    err, ap_denied = _call_tool(mcp, "why_approve_task", {
        "task_id": tid,
        "by": "antigravity",
        "project_dir": proj,
    })
    assert err and "验收权在用户" in ap_denied["error"]

    err, approved = _call_tool(mcp, "why_approve_task", {
        "task_id": tid,
        "by": "antigravity",
        "user_approved": True,
        "note": "用户确认验收",
        "project_dir": proj,
    })
    assert not err and approved["task"]["status"] == "done"

    # fork child spike task from parent tid via MCP
    err, forked = _call_tool(mcp, "why_create_task", {
        "title": "衍生探索子课题",
        "unit": "0-data",
        "tier": "spike",
        "parent": tid,
        "project_dir": proj,
    })
    assert not err and forked["task"]["parent"] == tid
    cid = forked["id"]

    err, parent_detail = _call_tool(mcp, "why_get_task", {"task_id": tid, "project_dir": proj})
    assert not err and len(parent_detail["task"]["children"]) == 1
    assert parent_detail["task"]["children"][0]["id"] == cid

    # clear parent via why_log_event(update)
    err, unlinked = _call_tool(mcp, "why_log_event", {
        "task_id": cid,
        "event_type": "update",
        "parent": "",
        "project_dir": proj,
    })
    assert not err and unlinked["task"]["parent"] is None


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
    assert len(lines) == 6  # notification emits no response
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
    assert len(plugin_json["suggestedPrompts"]) == 3

    mcp_cfg = json.loads((PLUGIN_DIR / "mcp_config.json").read_text(encoding="utf-8"))
    assert "chain-of-why" in mcp_cfg["mcpServers"]

    hooks_cfg = json.loads((PLUGIN_DIR / "hooks.json").read_text(encoding="utf-8"))
    assert hooks_cfg == {}

    skill_md = (PLUGIN_DIR / "skills" / "chain-of-why" / "SKILL.md").read_text(encoding="utf-8")
    assert skill_md.startswith("---\nname: chain-of-why\n")
    assert "why_claim_task" in skill_md and "why_submit_task" in skill_md
    assert "why_open_board" in skill_md
    assert "卡片粒度 = 本轮阶段任务" in skill_md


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

    # Unknown resource returns -32002
    missing = mcp.handle_request({
        "jsonrpc": "2.0",
        "id": 3,
        "method": "resources/read",
        "params": {"uri": "ui://chain-of-why/nope.html"},
    })
    assert missing["error"]["code"] == -32002

    # WHYLOG_APP_HTML override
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
        "status": "in_progress",
        "project_dir": proj,
    })
    _, c2 = _call_tool(mcp, "why_create_task", {
        "title": "一期班轮数据清洗",
        "unit": "0-data",
        "status": "pending_review",
        "project_dir": proj,
    })
    t1, t2 = c1["id"], c2["id"]

    # why_open_board returns full structuredContent + lean content text
    resp = mcp.handle_request({
        "jsonrpc": "2.0",
        "id": 10,
        "method": "tools/call",
        "params": {"name": "why_open_board", "arguments": {"project_dir": proj}},
    })
    result = resp["result"]
    assert result["isError"] is False
    sc = result["structuredContent"]
    assert sc["counts"]["in_progress"] == 1
    assert sc["counts"]["pending_review"] == 1
    assert len(sc["tasks"]) == 2
    summary = json.loads(result["content"][0]["text"])
    assert summary["open_count"] == 2
    assert "counts" in summary

    # Direct human UI single update
    err, upd = _call_tool(mcp, "why_app_update_task", {
        "task_id": t1,
        "status": "pending_review",
        "tier": "rfc",
        "project_dir": proj,
    })
    assert not err and upd["ok"] and upd["updated_id"] == t1
    t1_after = next(t for t in upd["board"]["tasks"] if t["id"] == t1)
    assert t1_after["status"] == "pending_review" and t1_after["tier"] == "rfc"

    # Direct human UI batch closeout to done + adr
    err, batch = _call_tool(mcp, "why_app_batch_update", {
        "task_ids": [t1, t2],
        "status": "done",
        "tier": "adr",
        "note": "一期收口",
        "project_dir": proj,
    })
    assert not err and batch["ok"] and set(batch["updated_ids"]) == {t1, t2}
    assert batch["board"]["counts"]["done"] == 2
    assert all(t["tier"] == "adr" for t in batch["board"]["tasks"])

    # Create next-phase card linked to t1 from UI
    err, next_card = _call_tool(mcp, "why_app_create_task", {
        "title": "二期术语对齐：补充路由接口口径",
        "unit": "0-data",
        "parent": t1,
        "status": "todo",
        "tier": "spike",
        "project_dir": proj,
    })
    assert not err and next_card["ok"]
    created = next(t for t in next_card["board"]["tasks"] if t["id"] == next_card["id"])
    assert created["parent"] == t1 and created["status"] == "todo"


def test_batch_update_tasks_agent_gate(tmp_path):
    mcp = _load_mcp()
    whylog = tmp_path / ".whylog"
    tid = mcp.core._api_create_task(whylog, {
        "title": "待验收卡",
        "unit": "0-data",
        "status": "pending_review",
    })

    # Agent cannot batch-mark done without user_approved
    try:
        mcp.core.batch_update_tasks(whylog, [tid], status="done", by="antigravity")
    except ValueError as e:
        assert "验收权在用户" in str(e)
    else:
        raise AssertionError("expected ValueError for unapproved agent batch done")

    # Agent cannot batch-promote to adr without user_approved
    try:
        mcp.core.batch_update_tasks(whylog, [tid], tier="adr", by="antigravity")
    except ValueError as e:
        assert "晋升权在用户" in str(e)
    else:
        raise AssertionError("expected ValueError for unapproved agent batch adr")

    # Succeeds with user_approved=True
    updated = mcp.core.batch_update_tasks(
        whylog, [tid], status="done", tier="adr", by="antigravity", user_approved=True
    )
    assert updated == [tid]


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
        "status": "in_progress",
    })

    # Simulate MCP server spawned inside tool_repo (has .git, no .whylog)
    monkeypatch.chdir(tool_repo)

    # First explicit open registers work_repo as last_project
    err, res1 = _call_tool(mcp, "why_open_board", {"project_dir": str(work_repo)})
    assert not err
    assert res1["project_dir"] == str(work_repo.resolve())

    # Subsequent empty-arg open (e.g. side-pane '+' click) lands on work_repo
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

