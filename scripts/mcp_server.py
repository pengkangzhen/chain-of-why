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
import tempfile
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
SERVER_INFO = {"name": "chain-of-why", "version": "2.0.0"}

APP_URI = "ui://chain-of-why/board.html"
APP_MIME = "text/html;profile=mcp-app"
DEFAULT_APP_HTML = _SCRIPTS_DIR / "mcp_app.html"
DEFAULT_REGISTRY = Path.home() / ".config" / "chain-of-why" / "projects.json"

_DEFAULT_ROOT: Path | None = None


def _registry_path() -> Path | None:
    if "WHYLOG_REGISTRY" in os.environ:
        val = os.environ["WHYLOG_REGISTRY"].strip()
        if not val:
            return None
        return Path(val).expanduser().resolve()
    return DEFAULT_REGISTRY


def _is_temp_path(p: Path) -> bool:
    try:
        resolved = p.resolve()
    except OSError:
        resolved = p
    tmp_roots = {Path(tempfile.gettempdir()).resolve(), Path("/tmp"), Path("/private/tmp")}
    for tr in tmp_roots:
        try:
            resolved.relative_to(tr)
            return True
        except ValueError:
            continue
    return False


def _load_registry() -> dict[str, Any]:
    reg_path = _registry_path()
    if reg_path is None or not reg_path.is_file():
        return {"last_project": "", "projects": []}
    try:
        data = json.loads(reg_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"last_project": "", "projects": []}
        projects = [str(p) for p in data.get("projects", []) if isinstance(p, str) and p.strip()]
        last_project = str(data.get("last_project") or "").strip()
        return {"last_project": last_project, "projects": projects}
    except (OSError, json.JSONDecodeError):
        return {"last_project": "", "projects": []}


def _register_project(root: Path, *, set_last: bool = True) -> None:
    if not (core.chain_file(root).exists() or root.is_dir()):
        return
    reg_path = _registry_path()
    if reg_path is None:
        return
    if "WHYLOG_REGISTRY" not in os.environ and _is_temp_path(root):
        return
    proj = str(core._repo_for(root).resolve())
    data = _load_registry()
    projects = [proj] + [p for p in data["projects"] if p != proj]
    data["projects"] = projects[:20]
    if set_last or not data["last_project"]:
        data["last_project"] = proj
    try:
        reg_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = reg_path.with_suffix(reg_path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(reg_path)
    except OSError:
        pass


def _list_known_projects() -> list[dict[str, str]]:
    data = _load_registry()
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    candidates = ([data["last_project"]] if data["last_project"] else []) + data["projects"]
    for raw in candidates:
        if not raw or raw in seen:
            continue
        p = Path(raw).expanduser()
        if (p / ".whylog").is_dir():
            seen.add(raw)
            out.append({"name": p.name, "path": str(p.resolve())})
    return out


def _load_app_html() -> str:
    override = os.environ.get("WHYLOG_APP_HTML", "").strip()
    target = Path(override).expanduser().resolve() if override else DEFAULT_APP_HTML
    if not target.is_file():
        raise FileNotFoundError(f"MCP App HTML not found: {target}")
    text = target.read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError(f"MCP App HTML is empty: {target}")
    return text


def _resolve_root(project_dir: str | None = None) -> Path:
    """Resolve target .whylog root.
    Priority:
      1. Explicit per-tool project_dir (uses directly if named .whylog, else <dir>/.whylog)
      2. CLI --root argument (_DEFAULT_ROOT)
      3. WHYLOG_ROOT env var
      4. Walk upward from cwd looking ONLY for an existing .whylog directory
      5. Registry last_project (when its .whylog directory exists)
      6. Walk upward from cwd looking for .git, else cwd/.whylog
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
    last_project = _load_registry().get("last_project") or ""
    if last_project:
        lp = Path(last_project).expanduser()
        if (lp / ".whylog").is_dir():
            return lp.resolve() / ".whylog"
    for base in (cwd, *cwd.parents):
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
            "List tasks on the four-quadrant Chain of Why project asset board. "
            "Filter by quadrant (delivered, spike_done, planned, shelved), status, tier, or unit. "
            "Use quadrant='delivered' (or tier='deliverable') for formally adopted external deliverables."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "quadrant": {
                    "type": "string",
                    "description": "Optional comma-separated quadrants: delivered,spike_done,planned,shelved.",
                },
                "status": {
                    "type": "string",
                    "description": "Optional comma-separated statuses: planned,done,shelved.",
                },
                "tier": {
                    "type": "string",
                    "description": "Optional comma-separated delivery boundaries: deliverable,spike.",
                },
                "unit": {"type": "string", "description": "Optional module/unit prefix filter."},
                "include_done": {"type": "boolean", "description": "Include done tasks (default true)."},
                "include_shelved": {"type": "boolean", "description": "Include shelved tasks (default true)."},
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
            "Create a new card on the project asset board (defaults to status='planned', tier='spike'). "
            "Set status='done' for already-completed internal work, or status='shelved' for discussed ideas "
            "not pursued. Setting tier='deliverable' (external delivery) requires user_approved=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Concise card title."},
                "unit": {"type": "string", "description": "Module/unit key (e.g. 0-data, 1-risk, misc)."},
                "tier": {
                    "type": "string",
                    "enum": list(core.TIERS),
                    "description": "Delivery boundary: spike (default) | deliverable (external delivery; requires user_approved=true).",
                },
                "parent": {"type": "string", "description": "Optional parent task ID when forking a subtask."},
                "status": {
                    "type": "string",
                    "enum": list(core.STATUSES),
                    "description": "Initial status: planned (default) | done | shelved.",
                },
                "content": {"type": "string", "description": "Concise summary, outcome, or reason not pursued."},
                "purpose": {"type": "string", "description": "One-sentence goal for this bounded phase."},
                "input": {"type": "string", "description": "One-sentence semantic input summary."},
                "action": {"type": "string", "description": "One-sentence core method/approach."},
                "output": {"type": "string", "description": "One-sentence semantic output summary."},
                "deliverables": _DELIVERABLES_SCHEMA,
                "by": {"type": "string", "description": "Author identifier (default 'antigravity')."},
                "user_approved": {"type": "boolean", "description": "Attest explicit user approval when tier='deliverable'."},
                "project_dir": {"type": "string", "description": "Optional project root or .whylog path."},
            },
            "required": ["title", "unit"],
        },
    },
    {
        "name": "why_complete_task",
        "description": (
            "Mark finished work as 'done' directly (defaults to spike_done with NO human approval required). "
            "Updates content, merges deliverable links, and optionally updates contract fields. "
            "Only passing tier='deliverable' (external delivery) requires user_approved=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task ID or @last."},
                "by": {"type": "string", "description": "Actor name (default 'antigravity')."},
                "content": {"type": "string", "description": "Concise summary of what was completed."},
                "purpose": {"type": "string", "description": "Optional revised one-sentence goal."},
                "input": {"type": "string", "description": "Optional revised one-sentence semantic input."},
                "action": {"type": "string", "description": "Optional revised one-sentence core approach."},
                "output": {"type": "string", "description": "Optional revised one-sentence semantic output."},
                "deliverables": _DELIVERABLES_SCHEMA,
                "tier": {"type": "string", "enum": list(core.TIERS), "description": "Optional delivery boundary override."},
                "note": {"type": "string", "description": "Optional completion note."},
                "user_approved": {"type": "boolean", "description": "Attest explicit user approval when tier='deliverable'."},
                "project_dir": {"type": "string", "description": "Optional project root or .whylog path."},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "why_shelve_task",
        "description": (
            "Move an idea or task to 'shelved' (想过未落地) so it stays visible without cluttering planned work. "
            "Shelving an existing ADR requires user_approved=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task ID or @last."},
                "by": {"type": "string", "description": "Actor name (default 'antigravity')."},
                "content": {"type": "string", "description": "Optional updated summary."},
                "note": {"type": "string", "description": "Why this idea was not pursued or shelved."},
                "user_approved": {"type": "boolean", "description": "Attest explicit user approval if shelving an ADR."},
                "project_dir": {"type": "string", "description": "Optional project root or .whylog path."},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "why_update_task",
        "description": (
            "Update a single task card's status, delivery boundary (tier), title, unit, parent, content, or deliverables. "
            "Promoting to or modifying tier='deliverable' requires user_approved=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task ID or @last."},
                "status": {"type": "string", "enum": list(core.STATUSES)},
                "tier": {"type": "string", "enum": list(core.TIERS)},
                "title": {"type": "string"},
                "unit": {"type": "string"},
                "parent": {"type": "string"},
                "content": {"type": "string"},
                "deliverables": _DELIVERABLES_SCHEMA,
                "note": {"type": "string"},
                "by": {"type": "string", "description": "Actor name (default 'antigravity')."},
                "user_approved": {"type": "boolean", "description": "Attest explicit user approval when touching tier='deliverable'."},
                "project_dir": {"type": "string", "description": "Optional project root or .whylog path."},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "why_batch_update",
        "description": (
            "Batch-update status/tier/note across multiple task cards (useful for board triage/hygiene). "
            "Promoting to or modifying tier='deliverable' requires user_approved=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_ids": {"type": "array", "items": {"type": "string"}},
                "status": {"type": "string", "enum": list(core.STATUSES)},
                "tier": {"type": "string", "enum": list(core.TIERS)},
                "note": {"type": "string"},
                "by": {"type": "string", "description": "Actor name (default 'antigravity')."},
                "user_approved": {"type": "boolean", "description": "Attest explicit user approval when touching tier='deliverable'."},
                "project_dir": {"type": "string", "description": "Optional project root or .whylog path."},
            },
            "required": ["task_ids"],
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
                "purpose": {"type": "string"},
                "input": {"type": "string"},
                "action": {"type": "string"},
                "output": {"type": "string"},
                "content": {"type": "string"},
                "deliverables": _DELIVERABLES_SCHEMA,
                "by": {"type": "string", "description": "Actor name (default 'antigravity')."},
                "user_approved": {"type": "boolean", "description": "Attest explicit user approval for a decision or promotion to tier='deliverable'."},
                "raw": {"type": "boolean", "description": "Bypass trivial-word gate explicitly."},
                "project_dir": {"type": "string", "description": "Optional project root or .whylog path."},
            },
            "required": ["task_id", "event_type"],
        },
    },
    {
        "name": "why_open_board",
        "description": (
            "Open the interactive four-quadrant Chain of Why board UI in Antigravity (inline or side pane) "
            "so the user can view delivered/spike_done/planned/shelved items and toggle quadrants directly."
        ),
        "_meta": {
            "ui": {"resourceUri": APP_URI},
            "com.google.antigravity/ui": {
                "entrypoints": [
                    {"type": "aux_pane", "title": "Chain of Why", "hideFloatingComposer": True},
                    {"type": "global", "title": "Chain of Why"},
                ]
            },
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "quadrant": {
                    "type": "string",
                    "description": "Optional initial quadrant tab: delivered | spike_done | planned | shelved.",
                },
                "status": {
                    "type": "string",
                    "description": "Optional initial status filter: planned | done | shelved.",
                },
                "tier": {
                    "type": "string",
                    "description": "Optional initial delivery boundary filter: deliverable | spike.",
                },
                "unit": {
                    "type": "string",
                    "description": "Optional initial module/unit filter.",
                },
                "project_dir": {
                    "type": "string",
                    "description": "Optional project root or .whylog path.",
                },
            },
        },
    },
    {
        "name": "why_app_board_state",
        "description": "App-only: refresh the full Chain of Why board snapshot for the embedded UI.",
        "_meta": {"ui": {"visibility": ["app"]}},
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string"},
            },
        },
    },
    {
        "name": "why_app_update_task",
        "description": "App-only: direct human UI update for a single task card.",
        "_meta": {"ui": {"visibility": ["app"]}},
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "status": {"type": "string", "enum": list(core.STATUSES)},
                "tier": {"type": "string", "enum": list(core.TIERS)},
                "title": {"type": "string"},
                "unit": {"type": "string"},
                "content": {"type": "string"},
                "note": {"type": "string"},
                "project_dir": {"type": "string"},
            },
            "required": ["task_id"],
        },
    },
    {
        "name": "why_app_batch_update",
        "description": "App-only: direct human UI batch update for multiple task cards.",
        "_meta": {"ui": {"visibility": ["app"]}},
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "status": {"type": "string", "enum": list(core.STATUSES)},
                "tier": {"type": "string", "enum": list(core.TIERS)},
                "note": {"type": "string"},
                "project_dir": {"type": "string"},
            },
            "required": ["task_ids"],
        },
    },
    {
        "name": "why_app_create_task",
        "description": "App-only: direct human UI creation of a new card.",
        "_meta": {"ui": {"visibility": ["app"]}},
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "unit": {"type": "string"},
                "parent": {"type": "string"},
                "status": {"type": "string", "enum": list(core.STATUSES)},
                "tier": {"type": "string", "enum": list(core.TIERS)},
                "content": {"type": "string"},
                "project_dir": {"type": "string"},
            },
            "required": ["title", "unit"],
        },
    },
]

def _build_board_snapshot(
    root: Path,
    *,
    initial_filter: dict[str, Any] | None = None,
) -> dict[str, Any]:
    repo = core._repo_for(root)
    stages = core.load_stages(repo)
    items = core.list_tasks(
        root,
        include_done=True,
        include_shelved=True,
    )
    counts = {st: 0 for st in core.STATUSES}
    quad_counts = {q: 0 for q in core.QUADRANTS}
    for it in items:
        st = it.get("status")
        if st in counts:
            counts[st] += 1
        q = it.get("quadrant")
        if q in quad_counts:
            quad_counts[q] += 1
    known = _list_known_projects()
    repo_str = str(repo.resolve())
    if (repo / ".whylog").is_dir() and all(kp["path"] != repo_str for kp in known):
        known.insert(0, {"name": repo.name, "path": repo_str})
    return {
        "ok": True,
        "project_dir": str(repo),
        "project_name": repo.name,
        "whylog_root": str(root),
        "has_store": core.chain_file(root).exists(),
        "known_projects": known,
        "stages": [{"key": k, "label": lbl, "question": q} for k, lbl, q in stages],
        "quadrants": list(core.QUADRANTS),
        "quadrant_zh": core.QUADRANT_ZH,
        "quadrant_counts": quad_counts,
        "statuses": list(core.STATUSES),
        "status_zh": core.STATUS_ZH,
        "tiers": list(core.TIERS),
        "tier_zh": core.TIER_SHORT_ZH,
        "counts": counts,
        "tasks": items,
        "initial_filter": initial_filter or {},
    }


def _dispatch_tool(name: str, args: dict[str, Any]) -> Any:
    explicit_dir = bool(args.get("project_dir") and str(args.get("project_dir")).strip())
    root = _resolve_root(args.get("project_dir"))
    if name in ("why_open_board", "why_app_board_state") and root.is_dir():
        _register_project(root, set_last=explicit_dir)
    elif core.chain_file(root).exists():
        _register_project(root, set_last=explicit_dir)
    if name == "why_list_tasks":
        items = core.list_tasks(
            root,
            quadrant=args.get("quadrant"),
            status=args.get("status"),
            tier=args.get("tier"),
            unit=args.get("unit"),
            include_done=bool(args.get("include_done", True)),
            include_shelved=bool(args.get("include_shelved", True)),
        )
        quad_counts = {q: 0 for q in core.QUADRANTS}
        for it in items:
            qv = it.get("quadrant")
            if qv in quad_counts:
                quad_counts[qv] += 1
        res: dict[str, Any] = {
            "ok": True,
            "count": len(items),
            "quadrant_counts": quad_counts,
            "tasks": items,
        }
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
            "status": args.get("status") or "planned",
            "content": args.get("content") or "",
            "purpose": args.get("purpose") or "",
            "input": args.get("input") or "",
            "action": args.get("action") or "",
            "output": args.get("output") or "",
            "deliverables": args.get("deliverables") or [],
            "by": args.get("by") or "antigravity",
            "user_approved": bool(args.get("user_approved", False)),
        }
        tid = core._api_create_task(root, body)
        return {"ok": True, "id": tid, "task": core.get_task_detail(root, tid)}

    if name == "why_complete_task":
        task_id = str(args.get("task_id") or "").strip()
        if not task_id:
            raise ValueError("task_id is required")
        contract = {
            k: args[k]
            for k in ("purpose", "input", "action", "output")
            if k in args and args[k] is not None
        }
        task = core.complete_task(
            root,
            task_id,
            by=str(args.get("by") or "antigravity"),
            content=str(args.get("content") or ""),
            deliverables=args.get("deliverables"),
            contract=contract or None,
            note=str(args.get("note") or ""),
            tier=args.get("tier"),
            user_approved=bool(args.get("user_approved", False)),
        )
        return {"ok": True, "task": task}

    if name == "why_shelve_task":
        task_id = str(args.get("task_id") or "").strip()
        if not task_id:
            raise ValueError("task_id is required")
        task = core.shelve_task(
            root,
            task_id,
            by=str(args.get("by") or "antigravity"),
            note=str(args.get("note") or ""),
            content=str(args.get("content") or ""),
            user_approved=bool(args.get("user_approved", False)),
        )
        return {"ok": True, "task": task}

    if name == "why_update_task":
        task_id = str(args.get("task_id") or "").strip()
        if not task_id:
            raise ValueError("task_id is required")
        task = core.update_task(
            root,
            task_id,
            status=args.get("status"),
            tier=args.get("tier"),
            title=args.get("title") if "title" in args else None,
            unit=args.get("unit") if "unit" in args else None,
            parent=args.get("parent") if "parent" in args else None,
            content=args.get("content") if "content" in args else None,
            deliverables=args.get("deliverables") if "deliverables" in args else None,
            note=str(args.get("note") or ""),
            by=str(args.get("by") or "antigravity"),
            user_approved=bool(args.get("user_approved", False)),
        )
        return {"ok": True, "task": task}

    if name == "why_batch_update":
        task_ids = args.get("task_ids")
        if not isinstance(task_ids, list) or not task_ids:
            raise ValueError("task_ids must be a non-empty list")
        updated = core.batch_update_tasks(
            root,
            task_ids,
            status=args.get("status"),
            tier=args.get("tier"),
            note=str(args.get("note") or ""),
            by=str(args.get("by") or "antigravity"),
            user_approved=bool(args.get("user_approved", False)),
        )
        return {"ok": True, "updated_ids": updated}

    if name == "why_log_event":
        task_id = str(args.get("task_id") or "").strip()
        ev_type = str(args.get("event_type") or "").strip()
        if not task_id or not ev_type:
            raise ValueError("task_id and event_type are required")
        payload_fields = (
            "text", "kind", "evidence", "option_id", "effect", "cost", "ref",
            "chosen", "rationale", "paper_line", "system_line", "supersedes",
            "to", "why", "title", "unit", "parent", "tier",
            "purpose", "input", "action", "output", "content", "deliverables",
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

    if name == "why_open_board":
        initial_filter: dict[str, Any] = {}
        for key in ("quadrant", "status", "tier", "unit"):
            val = args.get(key)
            if val is not None and str(val).strip():
                initial_filter[key] = str(val).strip()
        return _build_board_snapshot(
            root,
            initial_filter=initial_filter,
        )

    if name == "why_app_board_state":
        return _build_board_snapshot(root)

    if name == "why_app_update_task":
        task_id = str(args.get("task_id") or "").strip()
        if not task_id:
            raise ValueError("task_id is required")
        resolved = core.resolve_task_ref(root, task_id) if task_id.startswith("@") else task_id
        body = {
            k: args[k]
            for k in ("status", "tier", "title", "unit", "content", "note")
            if k in args and args[k] is not None
        }
        core._api_update_task(root, resolved, body)
        return {
            "ok": True,
            "updated_id": resolved,
            "board": _build_board_snapshot(root),
        }

    if name == "why_app_batch_update":
        task_ids = args.get("task_ids")
        if not isinstance(task_ids, list) or not task_ids:
            raise ValueError("task_ids must be a non-empty list")
        updated = core.batch_update_tasks(
            root,
            task_ids,
            status=args.get("status"),
            tier=args.get("tier"),
            note=str(args.get("note") or ""),
            by="human",
        )
        return {
            "ok": True,
            "updated_ids": updated,
            "board": _build_board_snapshot(root),
        }

    if name == "why_app_create_task":
        body = {
            "title": args.get("title"),
            "unit": args.get("unit"),
            "parent": args.get("parent") or "",
            "tier": args.get("tier") or core.DEFAULT_TIER,
            "status": args.get("status") or "planned",
            "content": args.get("content") or "",
            "by": "human",
            "user_approved": True,
        }
        tid = core._api_create_task(root, body)
        _register_project(root, set_last=True)
        return {
            "ok": True,
            "id": tid,
            "board": _build_board_snapshot(root),
        }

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
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": SERVER_INFO,
        })

    if method == "ping":
        return _ok_resp(req_id, {})

    if method == "resources/list":
        return _ok_resp(req_id, {
            "resources": [
                {
                    "uri": APP_URI,
                    "name": "Chain of Why Board",
                    "description": "Interactive Kanban and phase-task closeout board for Chain of Why.",
                    "mimeType": APP_MIME,
                    "_meta": {"ui": {"prefersBorder": False}},
                }
            ]
        })

    if method == "resources/read":
        if not isinstance(params, dict):
            return _err_resp(req_id, -32602, "Invalid params: expected object")
        uri = params.get("uri")
        if uri != APP_URI:
            return _err_resp(req_id, -32002, f"Resource not found: {uri}")
        try:
            html_text = _load_app_html()
        except Exception as e:
            return _err_resp(req_id, -32603, f"Failed to read app resource: {e}")
        return _ok_resp(req_id, {
            "contents": [
                {
                    "uri": APP_URI,
                    "mimeType": APP_MIME,
                    "text": html_text,
                    "_meta": {"ui": {"prefersBorder": False}},
                }
            ]
        })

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
            if name == "why_open_board" and isinstance(payload, dict):
                planned_items = [
                    {
                        "id": t["id"],
                        "title": t["title"],
                        "quadrant": t["quadrant"],
                        "module": t["module"],
                    }
                    for t in payload.get("tasks", [])
                    if t.get("status") == "planned"
                ]
                summary = {
                    "ok": True,
                    "project_name": payload.get("project_name", ""),
                    "project_dir": payload.get("project_dir", ""),
                    "total": len(payload.get("tasks", [])),
                    "quadrant_counts": payload.get("quadrant_counts", {}),
                    "planned_count": len(planned_items),
                    "planned_tasks": planned_items,
                }
                content_text = json.dumps(summary, ensure_ascii=False)
            else:
                content_text = json.dumps(payload, ensure_ascii=False)
            result: dict[str, Any] = {
                "content": [{"type": "text", "text": content_text}],
                "isError": False,
            }
            if isinstance(payload, dict):
                result["structuredContent"] = payload
            return _ok_resp(req_id, result)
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
