#!/usr/bin/env python3
"""Pure-stdlib MCP (Model Context Protocol) stdio server for chain-of-why.

Exposes task-board reading, claiming, event logging, submission, and approval
tools over newline-delimited JSON-RPC 2.0 on stdin/stdout. Never writes logs
to stdout (stderr only).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent
_CORE_PATH = _SCRIPTS_DIR / "render_tasklog.py"


def _load_core():
    spec = importlib.util.spec_from_file_location("render_tasklog", _CORE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {_CORE_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


core = _load_core()

SUPPORTED_PROTOCOLS = ("2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "chain-of-why", "version": "1.0.0"}

_DEFAULT_ROOT: Path | None = None


def _resolve_root(project_dir: str | None = None) -> Path:
    """Resolve target .whylog root.
    Priority:
      1. Explicit per-tool project_dir (uses directly if named .whylog, else <dir>/.whylog)
      2. CLI --root argument (_DEFAULT_ROOT)
      3. WHYLOG_ROOT env var
      4. Walk upward from cwd looking for .whylog or .git, else cwd/.whylog
    """
    if project_dir and str(project_dir).strip():
        p = Path(str(project_dir).strip()).expanduser().resolve()
        return p if p.name == ".whylog" else p / ".whylog"
    if _DEFAULT_ROOT is not None:
        return _DEFAULT_ROOT
    env_root = os.environ.get("WHYLOG_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser().resolve()
    cwd = Path.cwd().resolve()
    for base in (cwd, *cwd.parents):
        if (base / ".whylog").is_dir():
            return base / ".whylog"
        if (base / ".git").exists():
            return base / ".whylog"
    return cwd / ".whylog"


_DELIVERABLES_SCHEMA: dict[str, Any] = {
    "type": "array",
    "description": "Deliverable links: objects {label, url} or strings 'label|url' / path / URL.",
    "items": {
        "oneOf": [
            {"type": "string"},
            {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "url": {"type": "string"},
                },
                "required": ["url"],
            },
        ]
    },
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "why_list_tasks",
        "description": (
            "List tasks on the chain-of-why Kanban board. Filter by status and/or lifecycle "
            "tier (adr, rfc, spike, archived). Use tier='adr' to list officially adopted "
            "deliverables, or status='todo' and unassigned_only=true to find claimable cards."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "description": "Optional comma-separated statuses: todo,in_progress,pending_review,blocked,done.",
                },
                "tier": {
                    "type": "string",
                    "description": "Optional comma-separated lifecycle tiers: adr,rfc,spike,archived.",
                },
                "unit": {"type": "string", "description": "Optional module/unit prefix filter."},
                "assignee": {"type": "string", "description": "Optional assignee filter."},
                "unassigned_only": {"type": "boolean", "description": "If true, return only unassigned tasks."},
                "include_done": {"type": "boolean", "description": "Include done tasks (default true)."},
                "include_archived": {"type": "boolean", "description": "Include archived tasks when tier is unset (default false)."},
                "project_dir": {"type": "string", "description": "Optional project root or .whylog path."},
            },
        },
    },
    {
        "name": "why_get_task",
        "description": "Get full detail of a single task card including its event chain, deliverables, and links.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task ID (e.g. T-20261230-1) or @last."},
                "project_dir": {"type": "string", "description": "Optional project root or .whylog path."},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "why_create_task",
        "description": (
            "Create a new task card on the Kanban board (defaults to status='todo', tier='spike'). "
            "Creating directly as tier='adr' (officially adopted) requires user_approved=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Concise task title."},
                "unit": {"type": "string", "description": "Module/unit key (e.g. 0-data, 1-risk, misc)."},
                "tier": {
                    "type": "string",
                    "enum": list(core.TIERS),
                    "description": "Lifecycle tier: spike (default, exploratory) | rfc | adr (requires user_approved=true) | archived.",
                },
                "parent": {"type": "string", "description": "Optional parent task ID when forking a subtask (e.g. T-20261230-2)."},
                "status": {
                    "type": "string",
                    "enum": list(core.STATUSES),
                    "description": "Initial status (default 'todo').",
                },
                "content": {"type": "string", "description": "Task description, progress, or summary."},
                "purpose": {"type": "string", "description": "Contract purpose."},
                "deliverables": _DELIVERABLES_SCHEMA,
                "assignee": {"type": "string", "description": "Optional assignee."},
                "by": {"type": "string", "description": "Author identifier (default 'antigravity')."},
                "user_approved": {"type": "boolean", "description": "Attest explicit user approval when tier='adr'."},
                "project_dir": {"type": "string", "description": "Optional project root or .whylog path."},
            },
            "required": ["title", "unit"],
        },
    },
    {
        "name": "why_claim_task",
        "description": (
            "Claim a task card before working on it: transitions status to in_progress "
            "and sets assignee. Rejects if done, pending_review, or claimed by another agent "
            "unless force=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task ID or @last."},
                "by": {"type": "string", "description": "Claimant name (default 'antigravity')."},
                "note": {"type": "string", "description": "Optional claim note."},
                "force": {"type": "boolean", "description": "Force takeover of an in-progress card."},
                "project_dir": {"type": "string", "description": "Optional project root or .whylog path."},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "why_unclaim_task",
        "description": "Release a claimed task card back to 'todo' or 'blocked' and clear assignee.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task ID or @last."},
                "by": {"type": "string", "description": "Actor name (default 'antigravity')."},
                "state": {"type": "string", "enum": ["todo", "blocked"], "description": "Target state (default 'todo')."},
                "note": {"type": "string", "description": "Optional reason for unclaiming or blocking."},
                "project_dir": {"type": "string", "description": "Optional project root or .whylog path."},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "why_log_event",
        "description": (
            "Append a structured event (obs/finding/option/decision/impact/link/note/update) "
            "to an existing task card. Decisions by agents require user_approved=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task ID or @last."},
                "event_type": {
                    "type": "string",
                    "enum": ["obs", "finding", "option", "decision", "impact", "link", "note", "update"],
                },
                "text": {"type": "string"},
                "kind": {"type": "string", "enum": ["survey", "cause", "trial"]},
                "evidence": {"type": "string"},
                "option_id": {"type": "string"},
                "effect": {"type": "string"},
                "cost": {"type": "string"},
                "ref": {"type": "string"},
                "chosen": {"type": "string"},
                "rationale": {"type": "string"},
                "paper_line": {"type": "string"},
                "system_line": {"type": "string"},
                "supersedes": {"type": "string"},
                "to": {"type": "string"},
                "why": {"type": "string"},
                "title": {"type": "string"},
                "unit": {"type": "string"},
                "parent": {"type": "string"},
                "tier": {"type": "string", "enum": list(core.TIERS)},
                "content": {"type": "string"},
                "deliverables": _DELIVERABLES_SCHEMA,
                "by": {"type": "string", "description": "Actor name (default 'antigravity')."},
                "user_approved": {"type": "boolean", "description": "Attest explicit user approval for a decision or promotion to tier='adr'."},
                "raw": {"type": "boolean", "description": "Bypass trivial-word gate explicitly."},
                "project_dir": {"type": "string", "description": "Optional project root or .whylog path."},
            },
            "required": ["task_id", "event_type"],
        },
    },
    {
        "name": "why_submit_task",
        "description": (
            "Submit finished work for human review: updates content, merges deliverable links, "
            "and transitions the card to 'pending_review' (待验收)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task ID or @last."},
                "by": {"type": "string", "description": "Actor name (default 'antigravity')."},
                "content": {"type": "string", "description": "Summary of what was completed."},
                "deliverables": _DELIVERABLES_SCHEMA,
                "note": {"type": "string", "description": "Optional handoff note for the reviewer."},
                "project_dir": {"type": "string", "description": "Optional project root or .whylog path."},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "why_approve_task",
        "description": (
            "Mark a task card as 'done'. Because acceptance belongs to the user, agents "
            "must pass user_approved=true witnessing explicit user confirmation."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task ID or @last."},
                "by": {"type": "string", "description": "Actor name (default 'antigravity')."},
                "note": {"type": "string", "description": "Optional approval note."},
                "user_approved": {"type": "boolean", "description": "Attest explicit user acceptance."},
                "project_dir": {"type": "string", "description": "Optional project root or .whylog path."},
            },
            "required": ["task_id"],
        },
    },
]


def _dispatch_tool(name: str, args: dict[str, Any]) -> Any:
    root = _resolve_root(args.get("project_dir"))
    if name == "why_list_tasks":
        items = core.list_tasks(
            root,
            status=args.get("status"),
            tier=args.get("tier"),
            unit=args.get("unit"),
            assignee=args.get("assignee"),
            unassigned_only=bool(args.get("unassigned_only", False)),
            include_archived=bool(args.get("include_archived", False)),
            include_done=bool(args.get("include_done", True)),
        )
        res: dict[str, Any] = {"ok": True, "count": len(items), "tasks": items}
        drifted = sum(1 for it in items if it.get("drift"))
        lagging = sum(1 for it in items if it.get("lag"))
        if drifted:
            res["drifted_count"] = drifted
        if lagging:
            res["lagging_count"] = lagging
        return res

    if name == "why_get_task":
        task_id = str(args.get("task_id") or "").strip()
        if not task_id:
            raise ValueError("task_id is required")
        return {"ok": True, "task": core.get_task_detail(root, task_id)}

    if name == "why_create_task":
        body = {
            "title": args.get("title"),
            "unit": args.get("unit"),
            "parent": args.get("parent") or "",
            "tier": args.get("tier") or core.DEFAULT_TIER,
            "status": args.get("status") or "todo",
            "content": args.get("content") or "",
            "purpose": args.get("purpose") or "",
            "deliverables": args.get("deliverables") or [],
            "assignee": args.get("assignee") or "",
            "by": args.get("by") or "antigravity",
            "user_approved": bool(args.get("user_approved", False)),
        }
        tid = core._api_create_task(root, body)
        return {"ok": True, "id": tid, "task": core.get_task_detail(root, tid)}

    if name == "why_claim_task":
        task_id = str(args.get("task_id") or "").strip()
        if not task_id:
            raise ValueError("task_id is required")
        task = core.claim_task(
            root,
            task_id,
            by=str(args.get("by") or "antigravity"),
            note=str(args.get("note") or ""),
            force=bool(args.get("force", False)),
        )
        return {"ok": True, "task": task}

    if name == "why_unclaim_task":
        task_id = str(args.get("task_id") or "").strip()
        if not task_id:
            raise ValueError("task_id is required")
        task = core.unclaim_task(
            root,
            task_id,
            by=str(args.get("by") or "antigravity"),
            state=str(args.get("state") or "todo"),
            note=str(args.get("note") or ""),
        )
        return {"ok": True, "task": task}

    if name == "why_log_event":
        task_id = str(args.get("task_id") or "").strip()
        ev_type = str(args.get("event_type") or "").strip()
        if not task_id or not ev_type:
            raise ValueError("task_id and event_type are required")
        payload_fields = (
            "text", "kind", "evidence", "option_id", "effect", "cost", "ref",
            "chosen", "rationale", "paper_line", "system_line", "supersedes",
            "to", "why", "title", "unit", "parent", "tier", "content", "deliverables",
        )
        payload = {k: args[k] for k in payload_fields if k in args and args[k] is not None}
        return core.log_task_event(
            root,
            task_id,
            ev_type,
            payload,
            by=str(args.get("by") or "antigravity"),
            raw=bool(args.get("raw", False)),
            user_approved=bool(args.get("user_approved", False)),
        )

    if name == "why_submit_task":
        task_id = str(args.get("task_id") or "").strip()
        if not task_id:
            raise ValueError("task_id is required")
        task = core.submit_task(
            root,
            task_id,
            by=str(args.get("by") or "antigravity"),
            content=str(args.get("content") or ""),
            deliverables=args.get("deliverables"),
            note=str(args.get("note") or ""),
        )
        return {"ok": True, "task": task}

    if name == "why_approve_task":
        task_id = str(args.get("task_id") or "").strip()
        if not task_id:
            raise ValueError("task_id is required")
        task = core.approve_task(
            root,
            task_id,
            by=str(args.get("by") or "antigravity"),
            note=str(args.get("note") or ""),
            user_approved=bool(args.get("user_approved", False)),
        )
        return {"ok": True, "task": task}

    raise KeyError(f"unknown tool: {name}")


def _ok_resp(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _err_resp(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle_request(req: dict[str, Any]) -> dict[str, Any] | None:
    """Handle one parsed JSON-RPC 2.0 request. Returns None for notifications."""
    if not isinstance(req, dict):
        return _err_resp(None, -32600, "Invalid Request")
    method = req.get("method")
    req_id = req.get("id")
    params = req.get("params")

    if not isinstance(method, str):
        return _err_resp(req_id, -32600, "Invalid Request: missing method")

    # Notifications (no id)
    if req_id is None and method.startswith("notifications/"):
        return None

    if method == "initialize":
        requested = ""
        if isinstance(params, dict):
            requested = str(params.get("protocolVersion") or "")
        version = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        return _ok_resp(req_id, {
            "protocolVersion": version,
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
        })

    if method == "ping":
        return _ok_resp(req_id, {})

    if method == "tools/list":
        return _ok_resp(req_id, {"tools": TOOLS})

    if method == "tools/call":
        if not isinstance(params, dict):
            return _err_resp(req_id, -32602, "Invalid params: expected object")
        name = params.get("name")
        args = params.get("arguments") or {}
        if not isinstance(name, str) or not isinstance(args, dict):
            return _err_resp(req_id, -32602, "Invalid params: name must be string, arguments object")
        try:
            payload = _dispatch_tool(name, args)
            return _ok_resp(req_id, {
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                "isError": False,
            })
        except KeyError as e:
            return _err_resp(req_id, -32602, str(e))
        except (ValueError, SystemExit) as e:
            return _ok_resp(req_id, {
                "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)}],
                "isError": True,
            })
        except Exception as e:
            return _ok_resp(req_id, {
                "content": [{"type": "text", "text": json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False)}],
                "isError": True,
            })

    return _err_resp(req_id, -32601, f"Method not found: {method}")


def serve_stdio() -> None:
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except json.JSONDecodeError as e:
            resp = _err_resp(None, -32700, f"Parse error: {e}")
        else:
            resp = handle_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


def main(argv: list[str] | None = None) -> None:
    global _DEFAULT_ROOT
    parser = argparse.ArgumentParser(description="chain-of-why MCP stdio server")
    parser.add_argument("--root", type=Path, default=None, help="explicit .whylog store path")
    args = parser.parse_args(argv)
    if args.root is not None:
        _DEFAULT_ROOT = args.root.expanduser().resolve()
    serve_stdio()


if __name__ == "__main__":
    main()
