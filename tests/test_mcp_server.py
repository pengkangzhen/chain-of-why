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
    assert init["result"]["serverInfo"]["name"] == "chain-of-why"

    assert mcp.handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert mcp.handle_request({"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"] == {}

    tools_resp = mcp.handle_request({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    names = {t["name"] for t in tools_resp["result"]["tools"]}
    assert names == {
        "why_list_tasks",
        "why_get_task",
        "why_create_task",
        "why_claim_task",
        "why_unclaim_task",
        "why_log_event",
        "why_submit_task",
        "why_approve_task",
    }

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
    assert len(lines) == 4  # notification emits no response
    parsed = [json.loads(ln) for ln in lines]
    assert parsed[0]["id"] == 1 and parsed[0]["result"]["serverInfo"]["name"] == "chain-of-why"
    assert parsed[1]["id"] == 2 and len(parsed[1]["result"]["tools"]) == 8
    assert parsed[2]["id"] == 3 and parsed[2]["result"]["isError"] is False
    assert parsed[3]["error"]["code"] == -32700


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

