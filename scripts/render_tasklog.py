#!/usr/bin/env python3
"""chain-of-why (CLI entry: render_tasklog.py) -- append-only exploration/decision event log with static HTML views.

Single source of truth:  .whylog/chain.jsonl (one JSON object per line, append-only).
Derived views (regenerable, never hand-edit): .whylog/view/index.html + <task-id>.html.
Local only: .whylog/ is gitignored by the main repo; an inner git repo (if present)
receives an automatic commit after every add.

Usage (repo root):
  uv run --no-sync python scripts/render_tasklog.py add task --title "..." --unit "..." [--parent ID]
      [--state {todo,done}] [--purpose ... --input ... --action ... --output ...]
  uv run --no-sync python scripts/render_tasklog.py add obs     --task @last --text "..."
  uv run --no-sync python scripts/render_tasklog.py add finding --task @last --text "..." --kind {survey,cause,trial} [--evidence path]
  uv run --no-sync python scripts/render_tasklog.py add option  --task @last --opt-id A --text "..." [--effect ... --cost ...]
  uv run --no-sync python scripts/render_tasklog.py add decision --task @last --chosen A --rationale "..."
      [--paper-line ... --system-line ... --supersedes TS --user-approved]
  uv run --no-sync python scripts/render_tasklog.py add impact  --task @last --text "..."
  uv run --no-sync python scripts/render_tasklog.py add link    --task @last --to ID --why "..."
  uv run --no-sync python scripts/render_tasklog.py add status  --task @last --state {todo,done}
      [--note ... --method-doc doc#anchor]
  uv run --no-sync python scripts/render_tasklog.py add note    --task @last --text "..."
  uv run --no-sync python scripts/render_tasklog.py add update  --task @last [--title ... --unit ... --purpose ... --content ... --deliverable "名称|路径或URL"]
  uv run --no-sync python scripts/render_tasklog.py stage {ls,add,update,rm,reorder} ...
  uv run --no-sync python scripts/render_tasklog.py ls [--status todo,done] [--unit ...] [--json]
  uv run --no-sync python scripts/render_tasklog.py done <task> [--note ...] [--json]
  uv run --no-sync python scripts/render_tasklog.py reopen <task> [--note ...] [--json]
  uv run --no-sync python scripts/render_tasklog.py render [--open]
  uv run --no-sync python scripts/render_tasklog.py serve [--host 127.0.0.1] [--port 8765] [--open]
  uv run --no-sync python scripts/render_tasklog.py brief    # print open tasks + RUNLOG drift (SessionStart hook)
  uv run --no-sync python scripts/render_tasklog.py nudge    # Stop hook: remind once on unlogged decision signals
  uv run --no-sync python scripts/render_tasklog.py doctor  # one-shot health check: store/views/hooks/config/goal/lock
  # any add accepts --ts 2026-10-17T21:00 to backfill a historical event (task id date follows)

`@last` resolves to the most recently created task. Stdlib only.
"""

from __future__ import annotations

import argparse
import html
import json
import mimetypes
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse, urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]

STATUSES = ("todo", "done")
DEFAULT_STATUS = "todo"
STATUS_ORDER = ("todo", "done")
STATUS_ZH = {
    "todo": "待做",
    "done": "已完成",
}
STATUS_SHORT_ZH = {
    "todo": "待做",
    "done": "已完成",
}
STATUS_SUB = {
    "todo": "计划要做，尚未完成",
    "done": "已完成",
}
STATUS_DOT = {
    "todo": "#64748b",
    "done": "#15803d",
}
_LINKABLE_EXTS = (
    ".html", ".htm", ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".svg",
    ".md", ".csv", ".json", ".xlsx", ".pptx", ".docx", ".ipynb",
)


def _norm_status(state: str) -> str:
    s = str(state or "").strip().lower()
    if s not in STATUSES:
        raise ValueError(f"非法状态：{state}（可选：{', '.join(STATUSES)}）")
    return s


def _parse_deliverable(item) -> dict[str, str]:
    if isinstance(item, dict):
        label = str(item.get("label") or "").strip()
        url = str(item.get("url") or "").strip()
    elif isinstance(item, str):
        s = item.strip()
        if "|" in s:
            label, url = s.split("|", 1)
            label, url = label.strip(), url.strip()
        else:
            label, url = "", s
    else:
        raise ValueError(f"交付物格式无效：{item!r}")
    if not url:
        raise ValueError("交付物链接不能为空")
    if not label:
        base = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
        label = base or url
    return {"label": label, "url": url}


def _deliverable_href(url: str) -> tuple[str, str]:
    """Return (href, rel) for a deliverable link.
    External URLs keep rel=''. Repo-relative paths use ../../ in static files and
    get upgraded to /files/<rel> automatically when opened over http://."""
    if url.startswith(("http://", "https://", "file://")):
        return url, ""
    parts = urlsplit(url)
    rel = parts.path.lstrip("/")
    if rel.startswith("./"):
        rel = rel[2:]
    suffix = (f"?{parts.query}" if parts.query else "") + (f"#{parts.fragment}" if parts.fragment else "")
    enc = quote(rel, safe="/") + suffix
    return "../../" + enc, enc


def _deliverable_link_html(d: dict[str, str]) -> str:
    href, rel = _deliverable_href(d["url"])
    rel_attr = f' data-rel="{esc(rel)}"' if rel else ""
    return (f'<a class="kc-deliv" href="{esc(href)}"{rel_attr} '
            f'target="_blank" rel="noopener" title="{esc(d["url"])}">↗ {esc(d["label"])}</a>')


def _is_linkable_ref(raw: str) -> bool:
    s = raw.strip()
    if not s:
        return False
    if s.startswith(("http://", "https://")):
        return True
    path = urlsplit(s).path.lower()
    return any(path.endswith(ext) for ext in _LINKABLE_EXTS)


def _effective_deliverables(task: dict) -> list[dict[str, str]]:
    if task.get("deliverables"):
        return list(task["deliverables"])
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for e in task["events"]:
        candidates = []
        if e["type"] == "status" and e.get("method_doc"):
            candidates.append(str(e["method_doc"]))
        if e.get("evidence"):
            candidates.append(str(e["evidence"]))
        for raw in candidates:
            if _is_linkable_ref(raw) and raw not in seen:
                seen.add(raw)
                out.append(_parse_deliverable(raw))
    return out


# chain-role labels for the timeline view (narrative register; ledger terms live on task cards)
ROLE_ZH = {"task.new": "任务", "task.update": "更新", "obs": "问题", "finding": "发现", "option": "方案",
           "decision": "裁决", "impact": "影响", "link": "衔接", "status": "状态", "note": "批注"}
# closed triad of knowledge origins: external survey / internal diagnosis / empirical trial
KIND_ZH = {"survey": "调研", "cause": "原因", "trial": "实证"}

# event type -> (required payload keys, optional payload keys); meta keys: ts/by/task/type
SCHEMA = {
    "task.new": (["title", "unit"], ["parent", "purpose", "input", "action", "output", "content", "deliverables"]),
    "task.update": ([], ["title", "unit", "parent", "purpose", "input", "action", "output", "content", "deliverables"]),
    "obs": (["text"], ["evidence"]),
    "finding": (["text"], ["evidence", "kind"]),
    "option": (["option_id", "text"], ["effect", "cost", "ref"]),
    "decision": (["chosen", "rationale"], ["paper_line", "system_line", "supersedes"]),
    "impact": (["text"], []),
    "link": (["to", "why"], []),
    "status": (["state"], ["note", "method_doc"]),
    "note": (["text"], []),
}

# ---------------------------------------------------------------- event store

def now_ts() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M")

def chain_file(root: Path) -> Path:
    return root / "chain.jsonl"

def load_events(root: Path) -> list[dict]:
    fp = chain_file(root)
    if not fp.exists():
        return []
    events: list[dict] = []
    for ln, line in enumerate(fp.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError as e:
            raise SystemExit(f"[why] {fp.name}:{ln} invalid JSON: {e}")
    events.sort(key=lambda e: e.get("ts", ""))  # stable: physical order breaks ties
    return events

def append_event(root: Path, ev: dict) -> None:
    if ev["type"] not in SCHEMA:
        raise SystemExit(f"[why] unknown event type {ev['type']!r}")
    req, opt = SCHEMA[ev["type"]]
    missing = [k for k in req if not ev.get(k)]
    if missing:
        raise SystemExit(f"[why] {ev['type']}: missing required {missing}")
    if ev["type"] == "task.update" and not any(
            k in ev and ev[k] is not None
            for k in ("title", "unit", "parent", "purpose", "input", "action", "output", "content", "deliverables")):
        raise SystemExit("[why] task.update: requires at least one of title/unit/parent/purpose/input/action/output/content/deliverables")
    if ev["type"] == "status":
        if str(ev.get("state") or "") not in STATUSES:
            raise SystemExit(f"[why] invalid status {ev.get('state')!r} (allowed: {', '.join(STATUSES)})")
    if "deliverables" in ev and ev["deliverables"] is not None:
        if not isinstance(ev["deliverables"], list):
            raise SystemExit("[why] deliverables must be a list")
        for d in ev["deliverables"]:
            if not isinstance(d, dict) or not str(d.get("url") or "").strip():
                raise SystemExit(f"[why] invalid deliverable entry {d!r}")
    stray = set(ev) - {"ts", "by", "task", "type", *req, *opt}
    if stray:
        raise SystemExit(f"[why] {ev['type']}: unknown fields {sorted(stray)}")
    fp = chain_file(root)
    fp.parent.mkdir(parents=True, exist_ok=True)
    with fp.open("a", encoding="utf-8") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")

def norm_ts(ts: str | None) -> str:
    ts = ts or now_ts()
    if len(ts) != 16 or ts[4] != "-" or ts[7] != "-" or ts[10] != "T" or ts[13] != ":":
        raise SystemExit(f"[why] --ts must look like YYYY-MM-DDTHH:MM, got {ts!r}")
    return ts

def next_task_id(root: Path, ts: str = "") -> str:
    day = ts[:10].replace("-", "")
    if len(day) != 8 or not day.isdigit():
        day = datetime.now().strftime("%Y%m%d")
    prefix = "T-" + day + "-"
    used = {e["task"] for e in load_events(root)
            if e["type"] == "task.new" and str(e.get("task", "")).startswith(prefix)}
    n = 1
    while f"{prefix}{n}" in used:
        n += 1
    return f"{prefix}{n}"

def resolve_task_ref(root: Path, ref: str) -> str:
    if ref != "@last":
        return ref
    news = [e for e in load_events(root) if e["type"] == "task.new"]
    if not news:
        raise SystemExit("[why] @last: no tasks exist yet")
    return news[-1]["task"]

def existing_options(events: list[dict], task_id: str) -> set[str]:
    return {e["option_id"] for e in events
            if e["type"] == "option" and e.get("task") == task_id}

def build_tasks(events: list[dict]) -> dict[str, dict]:
    """Replay events into a single-axis 2-state task map ('todo' | 'done').
    Legacy chain.jsonl ledgers normalize read-only: completed states
    ('done', 'promoted', 'delivered', 'pending_review', 'decided') map to 'done';
    everything else maps to 'todo'. Legacy 'tier'/'assignee' fields are ignored."""
    tasks: dict[str, dict] = {}
    for ev in events:
        t = ev.get("task")
        if ev["type"] == "task.new":
            delivs = [_parse_deliverable(d) for d in (ev.get("deliverables") or [])]
            tasks[t] = {"id": t, "title": ev["title"], "unit": ev.get("unit", ""),
                        "parent": ev.get("parent"), "ts0": ev["ts"], "ts1": ev["ts"],
                        "content": ev.get("content") or "",
                        "deliverables": delivs,
                        "contract": {k: ev.get(k) for k in ("purpose", "input", "action", "output")},
                        "status": DEFAULT_STATUS, "events": []}
        task = tasks.get(t)
        if task is None:
            raise SystemExit(f"[why] event {ev.get('ts')} {ev['type']} -> unknown task {t}")
        task["events"].append(ev)
        task["ts1"] = max(task["ts1"], ev.get("ts", task["ts1"]))
        if ev["type"] == "status":
            raw_state = str(ev.get("state") or "").strip().lower()
            if raw_state in ("done", "promoted", "delivered", "pending_review", "decided"):
                task["status"] = "done"
            else:
                task["status"] = "todo"
        elif ev["type"] == "task.update":
            if ev.get("title"):
                task["title"] = ev["title"]
            if "unit" in ev and ev["unit"] is not None:
                task["unit"] = ev["unit"]
            if "parent" in ev and ev["parent"] is not None:
                task["parent"] = str(ev["parent"]).strip() or None
            for ck in ("purpose", "input", "action", "output"):
                if ck in ev and ev[ck] is not None:
                    task["contract"][ck] = ev[ck]
            if "content" in ev and ev["content"] is not None:
                task["content"] = ev["content"]
            if "deliverables" in ev and ev["deliverables"] is not None:
                task["deliverables"] = [_parse_deliverable(d) for d in ev["deliverables"]]
    return tasks

def current_decision(task: dict) -> dict | None:
    decs = [e for e in task["events"] if e["type"] == "decision"]
    superseded = {d.get("supersedes") for d in decs if d.get("supersedes")}
    live = [d for d in decs if d["ts"] not in superseded]
    return live[-1] if live else None

def _effective_content_text(task: dict) -> str:
    content = (task.get("content") or "").strip()
    if content:
        return content
    finds = [e for e in task["events"] if e["type"] == "finding"]
    if finds:
        return str(finds[-1].get("text") or "").strip()
    obs = [e for e in task["events"] if e["type"] == "obs"]
    if obs:
        return str(obs[-1].get("text") or "").strip()
    return str(task["contract"].get("purpose") or "").strip()


def _merge_deliverables(existing: list[dict], incoming: list) -> list[dict]:
    merged: list[dict[str, str]] = [dict(d) for d in existing]
    idx_by_url: dict[str, int] = {d["url"]: i for i, d in enumerate(merged)}
    for raw in incoming:
        parsed = _parse_deliverable(raw)
        url = parsed["url"]
        if url in idx_by_url:
            merged[idx_by_url[url]] = parsed
        else:
            idx_by_url[url] = len(merged)
            merged.append(parsed)
    return merged


DRIFT_GRACE_S = 60
LAG_DAYS_THRESHOLD = 14
LAG_EVENTS_THRESHOLD = 5


def _parse_ts_epoch(ts: str) -> float | None:
    raw = str(ts or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _normalize_local_deliverable_path(url: str) -> str | None:
    raw = str(url or "").strip()
    if not raw or raw.startswith(("http://", "https://", "mailto:", "file://")):
        return None
    raw = raw.split("#", 1)[0].split("?", 1)[0].strip()
    while raw.startswith("./"):
        raw = raw[2:]
    return raw or None


def _git_dirty_paths(repo: Path) -> set[str] | None:
    if not (repo / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", "-C", str(repo), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    dirty: set[str] = set()
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        entry = line[3:].strip()
        if " -> " in entry:
            entry = entry.split(" -> ", 1)[1].strip()
        if len(entry) >= 2 and entry[0] == '"' and entry[-1] == '"':
            entry = entry[1:-1]
        if entry:
            dirty.add(entry)
    return dirty


def _git_last_commit_epoch(repo: Path, rel_path: str) -> float | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "log", "-1", "--format=%ct", "--", rel_path],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = proc.stdout.strip()
    if proc.returncode == 0 and out.isdigit():
        return float(out)
    return None


def _compute_task_drift(
    task: dict,
    repo: Path | None,
    dirty_paths: set[str] | None = None,
) -> list[dict]:
    if repo is None:
        return []
    card_epoch = _parse_ts_epoch(task.get("ts1") or "")
    is_git = (repo / ".git").exists()
    repo_resolved = repo.resolve()
    drifts: list[dict] = []
    for d in _effective_deliverables(task):
        rel = _normalize_local_deliverable_path(str(d.get("url") or ""))
        if not rel:
            continue
        p_rel = Path(rel)
        if p_rel.is_absolute():
            full = p_rel
        else:
            try:
                full = (repo_resolved / p_rel).resolve()
                full.relative_to(repo_resolved)
            except (OSError, ValueError):
                continue
        if not full.exists():
            drifts.append({"path": rel, "kind": "missing"})
            continue
        if card_epoch is None:
            continue
        try:
            mtime = full.stat().st_mtime
        except OSError:
            continue
        if mtime <= card_epoch + DRIFT_GRACE_S:
            continue
        effective_ts = mtime
        if is_git and dirty_paths is not None and rel not in dirty_paths:
            commit_ts = _git_last_commit_epoch(repo, rel)
            if commit_ts is not None:
                if commit_ts <= card_epoch + DRIFT_GRACE_S:
                    continue
                effective_ts = commit_ts
        file_ts = datetime.fromtimestamp(effective_ts).strftime("%Y-%m-%dT%H:%M")
        drifts.append({"path": rel, "kind": "modified_after_card", "file_ts": file_ts})
    return drifts


def task_summary_dict(
    task: dict,
    tasks: dict,
    stages: list,
    *,
    include_events: bool = False,
    repo: Path | None = None,
    dirty_paths: set[str] | None = None,
) -> dict:
    tid = task["id"]
    st = task["status"]
    out: dict = {
        "id": tid,
        "title": task["title"],
        "status": st,
        "status_zh": STATUS_ZH.get(st, st),
        "unit": task["unit"],
        "module": _module_label(task, stages),
        "content": task.get("content") or "",
        "effective_content": _effective_content_text(task),
        "purpose": task["contract"].get("purpose") or "",
        "contract": dict(task["contract"]),
        "deliverables": _effective_deliverables(task),
        "ts0": task["ts0"],
        "ts1": task["ts1"],
        "parent": task.get("parent"),
        "children": [
            {"id": sub["id"], "title": sub["title"], "status": sub["status"]}
            for sub in sorted(tasks.values(), key=lambda x: (x["ts1"], x["id"]), reverse=True)
            if sub.get("parent") == tid
        ],
        "event_count": len([e for e in task["events"] if e["type"] not in ("task.new", "task.update")]),
    }
    if include_events:
        out["events"] = list(task["events"])
        out["current_decision"] = current_decision(task)
        out["links_out"] = [
            {"to": e["to"], "why": e.get("why", ""), "ts": e["ts"]}
            for e in task["events"] if e["type"] == "link"
        ]
        out["links_in"] = [
            {"from": x["id"], "why": e.get("why", ""), "ts": e["ts"]}
            for x in tasks.values() for e in x["events"]
            if e["type"] == "link" and e.get("to") == tid
        ]
    if repo is not None:
        drift = _compute_task_drift(task, repo, dirty_paths)
        if drift:
            out["drift"] = drift
    return out


def list_tasks(root: Path, *, status: str | None = None, unit: str | None = None) -> list[dict]:
    tasks = build_tasks(load_events(root))
    stages = load_stages(_repo_for(root))
    wanted_statuses = None
    if status:
        wanted_statuses = {_norm_status(raw_s.strip()) for raw_s in str(status).split(",") if raw_s.strip()}
    unit_prefix = ""
    if unit:
        u = str(unit).strip()
        if u.startswith("docs/"):
            u = u[len("docs/"):]
        unit_prefix = u.strip("/")
    out = []
    for t in tasks.values():
        if wanted_statuses is not None and t["status"] not in wanted_statuses:
            continue
        if unit_prefix:
            tu = t["unit"]
            if tu.startswith("docs/"):
                tu = tu[len("docs/"):]
            tu = tu.strip("/")
            if not (tu == unit_prefix or tu.startswith(unit_prefix + "/")):
                continue
        out.append(t)
    out.sort(key=lambda t: (t["ts1"], t["id"]), reverse=True)
    repo = _repo_for(root)
    dirty_paths = _git_dirty_paths(repo)
    return [task_summary_dict(t, tasks, stages, repo=repo, dirty_paths=dirty_paths) for t in out]


def get_task_detail(root: Path, task_id: str) -> dict:
    resolved = resolve_task_ref(root, task_id)
    tasks = build_tasks(load_events(root))
    if resolved not in tasks:
        raise ValueError(f"未知任务：{resolved}")
    repo = _repo_for(root)
    stages = load_stages(repo)
    dirty_paths = _git_dirty_paths(repo)
    return task_summary_dict(tasks[resolved], tasks, stages, include_events=True, repo=repo, dirty_paths=dirty_paths)


def update_task(
    root: Path, task_id: str, *, status: str | None = None, title: str | None = None,
    unit: str | None = None, parent: str | None = None, content: str | None = None,
    deliverables: list | None = None, contract: dict | None = None, note: str = "",
    by: str = "human",
) -> dict:
    by = str(by or "").strip() or "human"
    lock = _acquire_add_lock(root)
    try:
        resolved = resolve_task_ref(root, task_id) if str(task_id).startswith("@") else str(task_id).strip()
        tasks = build_tasks(load_events(root))
        if resolved not in tasks:
            raise ValueError(f"未知任务：{resolved}")
        task = tasks[resolved]
        cur_status = task["status"]
        ts = now_ts()
        upd: dict = {}
        if title is not None:
            t_val = str(title).strip()
            if not t_val:
                raise ValueError("标题不能为空")
            if t_val != task["title"]:
                upd["title"] = t_val
        if unit is not None:
            u_val = str(unit).strip()
            if u_val != task["unit"]:
                upd["unit"] = u_val
        if parent is not None:
            par = str(parent).strip()
            if par and (par == resolved or par not in tasks):
                raise ValueError(f"非法父任务：{par}（必须为已存在的其他任务 ID）")
            if par != (task.get("parent") or ""):
                upd["parent"] = par
        if contract:
            for ck in ("purpose", "input", "action", "output"):
                if ck in contract and contract[ck] is not None:
                    val = str(contract[ck]).strip()
                    if val != (task["contract"].get(ck) or ""):
                        upd[ck] = val
        if content is not None:
            c_val = str(content).strip()
            if c_val != (task.get("content") or ""):
                upd["content"] = c_val
        if deliverables is not None:
            if not isinstance(deliverables, list):
                raise ValueError("交付物必须是列表")
            norm_delivs = [_parse_deliverable(d) for d in deliverables]
            if norm_delivs != (task.get("deliverables") or []):
                upd["deliverables"] = norm_delivs
        norm_status = _norm_status(str(status).strip()) if status is not None and str(status).strip() else None
        clean_note = str(note or "").strip()
        if upd:
            append_event(root, {"ts": ts, "by": by, "task": resolved, "type": "task.update", **upd})
        status_written = False
        if norm_status is not None and norm_status != cur_status:
            sev: dict = {"ts": ts, "by": by, "task": resolved, "type": "status", "state": norm_status}
            if clean_note:
                sev["note"] = clean_note
            append_event(root, sev)
            status_written = True
        if clean_note and not status_written:
            append_event(root, {"ts": ts, "by": by, "task": resolved, "type": "note", "text": clean_note})
        if upd or status_written or clean_note:
            render_views(root)
            inner_git_commit(root, f"update {resolved}")
            _update_runlog_marker(_repo_for(root), root)
        return get_task_detail(root, resolved)
    finally:
        lock.unlink(missing_ok=True)


def batch_update_tasks(
    root: Path, task_ids: list[str], *, status: str | None = None,
    note: str = "", by: str = "human",
) -> list[str]:
    by = str(by or "").strip() or "human"
    if not isinstance(task_ids, list) or not task_ids:
        raise ValueError("task_ids 必须是非空列表")
    deduped = list(dict.fromkeys(str(r or "").strip() for r in task_ids if str(r or "").strip()))
    if not deduped:
        raise ValueError("task_ids 不能为空")
    norm_status = _norm_status(str(status).strip()) if status is not None and str(status).strip() else None
    clean_note = str(note or "").strip()
    if norm_status is None and not clean_note:
        raise ValueError("status、note 至少需提供一项")
    lock = _acquire_add_lock(root)
    try:
        tasks = build_tasks(load_events(root))
        resolved_ids: list[str] = []
        for raw_id in deduped:
            tid = resolve_task_ref(root, raw_id) if raw_id.startswith("@") else raw_id
            if tid not in tasks:
                raise ValueError(f"未知任务：{tid}")
            if tid not in resolved_ids:
                resolved_ids.append(tid)
        ts = now_ts()
        updated_ids: list[str] = []
        for tid in resolved_ids:
            task = tasks[tid]
            changed = False
            if norm_status is not None and norm_status != task["status"]:
                sev: dict = {"ts": ts, "by": by, "task": tid, "type": "status", "state": norm_status}
                if clean_note:
                    sev["note"] = clean_note
                append_event(root, sev)
                changed = True
            elif clean_note:
                append_event(root, {"ts": ts, "by": by, "task": tid, "type": "note", "text": clean_note})
                changed = True
            if changed:
                updated_ids.append(tid)
        if updated_ids:
            render_views(root)
            inner_git_commit(root, f"batch update {len(updated_ids)} tasks")
            _update_runlog_marker(_repo_for(root), root)
        return updated_ids
    finally:
        lock.unlink(missing_ok=True)


def log_task_event(
    root: Path, task_id: str, ev_type: str, payload: dict, *,
    by: str = "antigravity", ts: str | None = None, raw: bool = False, user_approved: bool = False,
) -> dict:
    allowed_types = {"obs", "finding", "option", "decision", "impact", "link", "note", "update"}
    if ev_type not in allowed_types:
        raise ValueError(f"不支持的事件类型：{ev_type}")
    lock = _acquire_add_lock(root)
    try:
        events = load_events(root)
        known = {e["task"] for e in events if e["type"] == "task.new"}
        resolved = resolve_task_ref(root, task_id)
        if resolved not in known:
            raise ValueError(f"未知任务：{resolved}")
        schema_type = "task.update" if ev_type == "update" else ev_type
        ev: dict = {"ts": norm_ts(ts), "by": str(by or "antigravity").strip(), "task": resolved, "type": schema_type}
        for k in PAYLOAD_KEYS[ev_type]:
            if k in payload and payload[k] is not None:
                v = payload[k]
                if v != "" or (ev_type == "update" and k in ("unit", "parent", "purpose", "input", "action", "output", "content")):
                    ev[k] = v
        if ev_type == "update" and "deliverables" in payload and payload["deliverables"] is not None:
            if not isinstance(payload["deliverables"], list):
                raise ValueError("deliverables 必须是列表")
            ev["deliverables"] = [_parse_deliverable(d) for d in payload["deliverables"]]
        if ev_type == "update" and "parent" in ev:
            p_val = str(ev["parent"]).strip()
            if p_val and (p_val == resolved or p_val not in known):
                raise ValueError(f"非法父任务：{p_val}")
        if ev_type == "link" and ev.get("to") not in known:
            raise ValueError(f"link target {ev.get('to')} does not exist")
        if ev_type == "decision":
            allowed_opts = existing_options(events, resolved) | {"none"}
            if ev.get("chosen") not in allowed_opts:
                raise ValueError(f"chosen must be an existing option id {sorted(allowed_opts)} (or 'none')")
        repo = _repo_for(root)
        check_gates(ev, load_wordlists(repo), raw, user_approved)
        append_event(root, ev)
        render_views(root)
        inner_git_commit(root, f"{ev['type']} {resolved}")
        _update_runlog_marker(repo, root)
        return {"event": ev, "task": get_task_detail(root, resolved)}
    finally:
        lock.unlink(missing_ok=True)


def inner_git_commit(root: Path, msg: str) -> None:
    """Commit to the inner backup repo if .whylog/.git exists (best effort)."""
    if not (root / ".git").exists():
        return
    subprocess.run(["git", "-C", str(root), "add", "-A"], capture_output=True)
    for extra in ([], ["-c", "user.name=tasklog", "-c", "user.email=tasklog@local"]):
        r = subprocess.run(["git", "-C", str(root), *extra, "commit", "-m", msg],
                           capture_output=True, text=True)
        if r.returncode == 0 or "nothing to commit" in r.stdout + r.stderr:
            return

# ---------------------------------------------------------------- HTML views

CSS = """
:root{--ink:#1f2937;--muted:#6b7280;--line:#e5e7eb;--bg:#f6f7f9;--hover:#f1f5f9;
--blue:#1d4ed8;--violet:#6d28d9;--green:#15803d;--gray:#6b7280;--amber:#b45309}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.6 system-ui,-apple-system,"Hiragino Sans GB","Microsoft YaHei",sans-serif}
.wrap{max-width:1280px;margin:0 auto;padding:20px 20px 60px}
.wrap.board-page{max-width:none;padding:18px 24px 48px}
.brand{font-weight:700;letter-spacing:.08em;color:var(--muted);text-transform:uppercase;font-size:12px}
h1{font-size:21px;margin:4px 0 8px} h2{font-size:14px;margin:24px 0 10px;color:var(--muted);letter-spacing:.04em}
.goal{color:var(--muted);font-size:13.5px;margin:0 0 12px;max-width:86ch}
a{color:var(--blue);text-decoration:none} a:hover{text-decoration:underline}
.meta{color:var(--muted);font-size:12.5px}
.chip{display:inline-block;padding:1px 9px;border-radius:999px;font-size:11.5px;font-weight:600}
.c-todo{background:#f1f5f9;color:#475569;border:1px solid #cbd5e1}
.c-done{background:#f0fdf4;color:#15803d;border:1px solid #bbf7d0}
.st-pill{display:inline-block;padding:1px 8px;border-radius:6px;font-size:11px;font-weight:700;letter-spacing:.02em}
.st-todo{background:#f1f5f9;color:#475569;border:1px solid #cbd5e1}
.st-done{background:#f0fdf4;color:#15803d;border:1px solid #bbf7d0}
.schips{display:flex;gap:5px;flex-wrap:wrap;align-items:center}
.sch{border:1px solid var(--line);background:#fff;border-radius:999px;padding:2px 10px;
font-size:12px;cursor:pointer;color:var(--muted);font-weight:500;transition:border-color .12s,background .12s}
.sch:hover{border-color:var(--muted);color:var(--ink)}
.sch.on[data-sf="todo"]{background:#64748b;color:#fff;border-color:#64748b}
.sch.on[data-sf="done"]{background:#15803d;color:#fff;border-color:#15803d}
.bar-sep{width:1px;height:18px;background:var(--line);flex:none}
/* ---- filter bar ---- */
.bar{position:sticky;top:0;z-index:5;display:flex;gap:8px;align-items:center;flex-wrap:wrap;
background:#fff;border:1px solid var(--line);border-radius:10px;padding:8px 12px;margin:12px 0 16px;
box-shadow:0 1px 2px rgba(15,23,42,.03)}
.bar input[type="search"]{border:1px solid var(--line);border-radius:8px;padding:4px 10px;font-size:13px;min-width:220px;outline:none}
.bar input[type="search"]:focus{border-color:var(--blue)}
.fchips{display:flex;gap:5px;flex-wrap:wrap}
.fch{border:1px solid var(--line);background:#fff;border-radius:999px;padding:2px 10px;
font-size:12px;cursor:pointer;color:var(--muted);transition:border-color .12s,background .12s}
.fch:hover{border-color:var(--muted);color:var(--ink)}
.fch.on{background:var(--ink);color:#fff;border-color:var(--ink)}
.bar-right{margin-left:auto;display:flex;align-items:center;gap:12px}
.bar-tog{display:inline-flex;align-items:center;gap:5px;font-size:12px;color:var(--muted);cursor:pointer;user-select:none}
.s-counts{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.s-count{display:inline-flex;align-items:center;gap:5px;padding:2px 9px;border-radius:999px;
border:1px solid transparent;background:transparent;color:var(--muted);font-size:12.5px;cursor:pointer}
.s-count:hover{background:#fff;border-color:var(--line);color:var(--ink)}
.s-count.on{background:#fff;border-color:var(--ink);color:var(--ink);font-weight:600}
.sdot{display:inline-block;width:9px;height:9px;border-radius:50%}
/* ---- module Kanban board ---- */
.kb-board{display:flex;gap:14px;align-items:flex-start;overflow-x:auto;padding-bottom:16px}
.kb-board[hidden]{display:none}
.kb-col{flex:0 0 316px;min-width:300px;background:#eff1f5;border-radius:12px;padding:10px 10px 12px}
.kb-col[data-kind="status"]{flex:1 1 360px;min-width:300px}
.kb-board.kb-hide-empty .kb-col.is-empty{display:none}
.view-seg{display:inline-flex;border:1px solid var(--line);border-radius:8px;overflow:hidden;background:#f8fafc;flex:none}
.vseg{border:none;background:transparent;color:var(--muted);padding:3px 10px;font-size:12px;cursor:pointer;font-weight:500}
.vseg:hover{color:var(--ink)}
.vseg.on{background:var(--ink);color:#fff;font-weight:600}
.kc-quick{display:flex;gap:6px;margin-top:8px;padding-top:7px;border-top:1px dashed var(--line);flex-wrap:wrap}
.kc-qbtn{border:1px solid var(--line);background:#fff;border-radius:6px;padding:2px 8px;
font-size:11.5px;font-weight:600;cursor:pointer;color:var(--ink);font-family:inherit}
.kc-qbtn:hover{background:#f1f5f9;border-color:#cbd5e1}
.kc-qbtn.is-done{background:#f0fdf4;border-color:#bbf7d0;color:#15803d}
.kc-qbtn.is-done:hover{background:#dcfce7}
.kc-qbtn.is-adr{background:#ecfdf5;border-color:#6ee7b7;color:#047857}
.kc-qbtn.is-adr:hover{background:#d1fae5}
.kc-qbtn.is-shelve{background:#fffbeb;border-color:#fde68a;color:#b45309}
.kc-qbtn.is-shelve:hover{background:#fef3c7}
.kc-qbtn.is-replan{background:#f8fafc;border-color:#cbd5e1;color:#334155}
.kc-qbtn.is-replan:hover{background:#e2e8f0}
.kb-presets{display:flex;gap:6px;flex-wrap:wrap;margin:-4px 0 12px}
.kb-preset{border:1px solid var(--line);background:#f8fafc;color:var(--muted);border-radius:999px;
padding:2px 10px;font-size:12px;cursor:pointer}
.kb-preset:hover{border-color:var(--blue);color:var(--blue)}
.kb-preset.on{background:var(--ink);border-color:var(--ink);color:#fff}
.kb-head{display:flex;align-items:center;gap:8px;padding:2px 4px 8px}
.kb-badge{display:inline-flex;align-items:center;gap:5px;padding:3px 9px;border-radius:7px;
background:#e2e6ee;color:#1f2937;font-size:13px;font-weight:600;line-height:1.3}
.kb-col.kb-misc .kb-badge{background:#e5e7eb;color:#4b5563}
.kb-cnt{color:var(--muted);font-size:12px;font-weight:500}
.kb-q{font-size:12px;color:var(--muted);padding:0 4px 8px;line-height:1.4}
.kb-list{display:flex;flex-direction:column;gap:10px}
.kb-empty{border:1px dashed #d1d5db;border-radius:8px;padding:18px 12px;text-align:center;
color:#9ca3af;font-size:12.5px}
.kb-card{background:#fff;border:1px solid var(--line);border-radius:9px;padding:12px 13px;
box-shadow:0 1px 2px rgba(15,23,42,.04);transition:border-color .15s,box-shadow .15s;cursor:pointer}
.kb-card:hover{border-color:#cbd5e1;box-shadow:0 3px 10px rgba(15,23,42,.07)}
.kb-card.is-inspecting{border-color:var(--blue);box-shadow:0 0 0 2px rgba(29,78,216,.16)}
.kb-card.no-hit{display:none}
.kc-title{display:block;font-size:14px;font-weight:600;line-height:1.45;color:#111827;word-break:break-word}
.kc-title:hover{color:var(--blue);text-decoration:none}
.kc-pills{display:flex;flex-wrap:wrap;gap:5px;margin-top:7px;align-items:center}
.kc-pill{display:inline-block;padding:1px 7px;border-radius:6px;font-size:11px;line-height:1.5;
background:#f3f4f6;color:#4b5563;max-width:190px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.kc-pill.is-mod{background:#eef2ff;color:#3730a3;font-weight:600}
.kc-pill.is-inb{background:#ccfbf1;color:#0f766e;font-weight:600}
.kc-pill.is-parent{background:#f8fafc;color:#475569;border:1px solid #e2e8f0;cursor:pointer;font-family:inherit}
.kc-pill.is-parent:hover{border-color:#94a3b8;color:var(--ink)}
.kc-pill.is-fork{background:#fefce8;color:#854d0e;border:1px solid #fef08a;font-weight:600;cursor:pointer;font-family:inherit}
.kc-pill.is-fork:hover{background:#fef08a}
.kb-card.is-nested-hidden{display:none}
[hidden]{display:none!important}
.td-mask{position:fixed;inset:0;background:rgba(15,23,42,.24);z-index:40}
.td-panel{position:fixed;top:0;right:0;bottom:0;width:min(500px,94vw);background:#fff;
border-left:1px solid var(--line);box-shadow:-12px 0 32px rgba(15,23,42,.14);z-index:50;
display:flex;flex-direction:column}
.td-head{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:11px 14px;
border-bottom:1px solid var(--line);background:#f8fafc;flex:none}
.td-crumbs{display:flex;align-items:center;flex-wrap:wrap;gap:4px;font-size:12px;color:var(--muted);min-width:0;flex:1}
.td-crumb{border:none;background:transparent;color:var(--muted);font:inherit;padding:2px 5px;
border-radius:5px;cursor:pointer;max-width:160px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.td-crumb:hover{background:#e2e8f0;color:var(--ink)}
.td-crumb.is-cur{color:var(--ink);font-weight:600;cursor:default;max-width:220px}
.td-crumb.is-cur:hover{background:transparent}
.td-sep{color:#94a3b8;user-select:none}
.td-close{font-size:18px;line-height:1;padding:2px 7px}
.td-body{flex:1;overflow-y:auto;padding:14px 16px 24px;display:flex;flex-direction:column;gap:14px}
.td-hero{background:#f8fafc;border:1px solid var(--line);border-radius:10px;padding:13px 14px;
display:flex;flex-direction:column;gap:8px}
.td-hero-title{margin:0;font-size:16px;font-weight:700;line-height:1.4;color:var(--ink);word-break:break-word}
.td-hero-desc{margin:0;font-size:12.5px;line-height:1.6;color:#334155;white-space:pre-line;word-break:break-word}
.td-hero-acts{display:flex;flex-wrap:wrap;gap:6px;align-items:center;padding-top:4px}
.td-act-btn{display:inline-flex;align-items:center;gap:4px;border:1px solid var(--line);background:#fff;
color:var(--ink);border-radius:6px;padding:4px 9px;font-size:12px;font-weight:500;cursor:pointer;
text-decoration:none;font-family:inherit}
.td-act-btn:hover{background:#f1f5f9;border-color:#cbd5e1;text-decoration:none}
.td-act-btn.is-approve{background:#f0fdf4;border-color:#bbf7d0;color:#15803d;font-weight:600}
.td-act-btn.is-approve:hover{background:#dcfce7}
.td-act-btn.is-reject{background:#fff7ed;border-color:#fed7aa;color:#b45309;font-weight:600}
.td-act-btn.is-reject:hover{background:#ffedd5}
.td-act-btn.is-primary{background:var(--ink);border-color:var(--ink);color:#fff}
.td-act-btn.is-primary:hover{opacity:.9}
.td-sub-sec{display:flex;flex-direction:column;gap:9px}
.td-sub-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px}
.td-sub-head-l{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.td-sub-head-l h3{margin:0;font-size:13.5px;font-weight:700;color:var(--ink)}
.td-sub-prog{font-size:11.5px;color:var(--muted)}
.td-sub-head-r{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.td-arch-tog{display:inline-flex;align-items:center;gap:4px;font-size:11.5px;color:var(--muted);cursor:pointer;user-select:none}
.td-sublist{display:flex;flex-direction:column;gap:9px}
.td-subcard{background:#fff;border:1px solid var(--line);border-left:3px solid #94a3b8;border-radius:9px;
padding:11px 12px;display:flex;flex-direction:column;gap:6px;cursor:pointer;
box-shadow:0 1px 2px rgba(15,23,42,.03);transition:border-color .14s,box-shadow .14s}
.td-subcard:hover{border-color:#cbd5e1;box-shadow:0 3px 10px rgba(15,23,42,.07)}
.td-subcard.st-todo{border-left-color:#64748b}
.td-subcard.st-done{border-left-color:#15803d}
.td-sub-top{display:flex;align-items:flex-start;justify-content:space-between;gap:8px}
.td-sub-title{font-size:13.5px;font-weight:600;color:var(--ink);line-height:1.4;word-break:break-word}
.td-sub-desc{margin:0;font-size:12px;line-height:1.5;color:#475569;display:-webkit-box;
-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden;word-break:break-word;white-space:pre-line}
.td-sub-delivs{display:flex;flex-wrap:wrap;gap:5px;align-items:center}
.td-sub-foot{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:6px;
padding-top:6px;border-top:1px solid #f1f5f9}
.td-sub-foot-l,.td-sub-foot-r{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.td-empty{border:1px dashed #cbd5e1;border-radius:9px;padding:20px 14px;text-align:center;
color:var(--muted);font-size:12.5px;display:flex;flex-direction:column;align-items:center;gap:10px}
.kc-sum{margin:8px 0 0;font-size:12.5px;line-height:1.55;color:#374151;
display:-webkit-box;-webkit-line-clamp:4;-webkit-box-orient:vertical;overflow:hidden;word-break:break-word;white-space:pre-line}
.kc-sum.is-empty{color:#9ca3af;font-style:italic}
.kc-sum .kc-kind-mark{color:#0369a1;font-weight:600}
.kc-delivs{display:flex;flex-wrap:wrap;gap:5px;align-items:center;margin-top:8px;font-size:11.5px}
.kc-delivs.is-none{color:#9ca3af}
.kc-deliv-lbl{color:var(--muted);font-size:11px}
.kc-deliv{display:inline-flex;align-items:center;gap:3px;padding:1px 7px;border-radius:6px;
background:#eff6ff;color:#1d4ed8;border:1px solid #bfdbfe;max-width:100%;overflow:hidden;
text-overflow:ellipsis;white-space:nowrap;font-size:11.5px;text-decoration:none}
.kc-deliv:hover{background:#dbeafe;text-decoration:none}
.kc-deliv-add{border:none;background:transparent;color:#9ca3af;font:inherit;padding:0;cursor:pointer}
.kc-deliv-add:hover{color:var(--blue);text-decoration:underline}
.kc-foot{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:9px;
padding-top:7px;border-top:1px solid #f1f5f9;font-size:11.5px;color:var(--muted)}
.kc-date{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;white-space:nowrap}
.kc-chain{margin-top:7px}
.kc-chain>summary{font-size:11.5px;color:var(--muted);cursor:pointer;list-style:none;user-select:none}
.kc-chain>summary::-webkit-details-marker{display:none}
.kc-chain>summary::before{content:"▸ ";font-size:10px}
.kc-chain[open]>summary::before{content:"▾ "}
.kc-chain>summary:hover{color:var(--ink)}
.kc-evs{list-style:none;margin:7px 0 0;padding:7px 0 0;border-top:1px dashed var(--line);
display:flex;flex-direction:column;gap:6px}
.kc-ev{display:flex;gap:6px;align-items:flex-start;font-size:12px;line-height:1.45}
.kc-ev .tag{font-size:10.5px;padding:0 5px;margin-top:1px}
.kc-ev-tx{min-width:0;color:#374151;word-break:break-word;flex:1}
.kc-ev-ts{color:var(--muted);font:10.5px/1.4 ui-monospace,SFMono-Regular,Menlo,monospace;white-space:nowrap}
/* ---- causal tree (task card detail page) ---- */
.tree{list-style:none;margin:0;padding:0}
.tree ul{list-style:none;margin:0;padding:0}
.tree li{position:relative;padding:1px 0 1px 24px}
.tree li::before{content:"";position:absolute;left:9px;top:0;height:100%;border-left:2px solid var(--lane,var(--line))}
.tree li::after{content:"";position:absolute;left:9px;top:14px;width:13px;border-top:2px solid var(--lane,var(--line))}
.tree li:last-child::before{height:14px}
.tree>li{padding-left:4px}
.tree>li::before,.tree>li::after{display:none}
.n-obs{--lane:#93c5fd}.n-finding{--lane:#fcd34d}.n-option{--lane:#67e8f9}.n-decision{--lane:#c4b5fd}
.n-status{--lane:#cbd5e1}.n-impact{--lane:#fda4af}.n-link{--lane:#5eead4}.n-note{--lane:#d6d3d1}
.row{display:grid;grid-template-columns:50px 84px minmax(0,1fr) auto;gap:10px;align-items:baseline;
padding:2px 6px 2px 18px;border-radius:6px;position:relative}
.row:hover{background:var(--hover)}
summary.row{cursor:pointer;list-style:none}
summary.row::-webkit-details-marker{display:none}
summary.row::before{content:"▸";position:absolute;left:4px;top:50%;transform:translateY(-55%);
font-size:9px;color:var(--muted)}
details[open]>summary.row::before{content:"▾"}
.trow{grid-template-columns:50px minmax(0,1fr) auto auto}
.trow .ts-meta{max-width:34ch;overflow:hidden;text-overflow:ellipsis}
.tag{flex:none;display:inline-block;padding:0 7px;border-radius:6px;font-size:11.5px;font-weight:600;text-align:center}
.t-task{background:#1f2937;color:#fff}
.t-obs{background:#dbeafe;color:#1d4ed8}
.t-finding{background:#f3f4f6;color:#4b5563}
.k-survey{background:#e0f2fe;color:#0369a1}
.k-cause{background:#fef3c7;color:#b45309}
.k-trial{background:#dcfce7;color:#15803d}
.t-option{background:#cffafe;color:#0e7490}
.t-decision{background:#6d28d9;color:#fff}
.t-status{background:#f1f5f9;color:#475569}
.t-impact{background:#ffe4e6;color:#be123c}
.t-link{background:#ccfbf1;color:#0f766e}
.t-note{background:#f5f5f4;color:#57534e}
.ts{color:var(--muted);font:11.5px/1.6 ui-monospace,SFMono-Regular,Menlo,monospace;white-space:nowrap}
.ts-meta{color:var(--muted);font-size:12px;white-space:nowrap}
.tx{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.evd{justify-self:end;max-width:24ch;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;
color:var(--muted);font:11px/1.6 ui-monospace,SFMono-Regular,Menlo,monospace}
/* ---- task card page ---- */
.card{background:#fff;border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin-bottom:12px}
blockquote{margin:0 0 10px;padding:8px 14px;border-left:3px solid #93c5fd;background:#f8fafc;border-radius:0 8px 8px 0}
.tl{list-style:none;margin:0;padding:0}
.tl li{position:relative;padding:0 0 14px 22px;border-left:2px solid var(--line)}
.tl li::before{content:"";position:absolute;left:-5px;top:6px;width:8px;height:8px;border-radius:50%;background:var(--blue)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px}
.opt{border:1px solid var(--line);border-radius:10px;padding:12px 14px;background:#fff}
.opt.chosen{border-color:var(--green);background:#f0fdf4;box-shadow:0 0 0 1px var(--green)}
.opt .id{font-weight:700}
.duo{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.panel{border-radius:10px;padding:10px 14px;font-size:14px}
.p-paper{background:#eff6ff;border:1px solid #bfdbfe} .p-sys{background:#fffbeb;border:1px solid #fde68a}
.sup{text-decoration:line-through;opacity:.65}
code{background:#f3f4f6;border-radius:4px;padding:1px 6px;font-size:12.5px;
font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.note-h{border-left:4px solid #b45309} .note-a{border-left:4px solid #93c5fd}
.ev{font-size:13.5px;padding:6px 0;border-bottom:1px dashed var(--line)}
footer{margin-top:30px;color:var(--muted);font-size:12px;text-align:center}
/* ---- Kanban interactive controls ---- */
.kb-col.drop-over{outline:2px dashed var(--blue);outline-offset:-2px;background:#e8f0fe}
.kb-col[data-kind="stage"] .kb-head[draggable="true"]{cursor:grab}
.kb-col.is-col-dragging{opacity:.45}
.kb-col.col-drop-left{box-shadow:-4px 0 0 var(--blue)}
.kb-col.col-drop-right{box-shadow:4px 0 0 var(--blue)}
.kb-col-acts{margin-left:auto;display:flex;gap:2px;opacity:.45;transition:opacity .15s}
.kb-col:hover .kb-col-acts,.kb-col-acts:focus-within{opacity:1}
.kb-ibtn{border:none;background:transparent;color:var(--muted);cursor:pointer;
padding:2px 5px;border-radius:5px;font-size:12px;line-height:1.2}
.kb-ibtn:hover{background:#dbe1ea;color:var(--ink)}
.kb-ibtn.is-danger:hover{background:#fee2e2;color:#b91c1c}
.kb-ibtn:disabled{opacity:.3;cursor:default}
.kb-add-card{width:100%;margin-top:10px;padding:7px 10px;border:1px dashed #cbd5e1;
border-radius:8px;background:transparent;color:var(--muted);font-size:12.5px;cursor:pointer;
text-align:left;transition:background .12s,border-color .12s,color .12s}
.kb-add-card:hover{background:#fff;border-color:#94a3b8;color:var(--ink)}
.kb-add-col{flex:0 0 180px;min-width:160px;align-self:flex-start;padding:12px 14px;
border:1.5px dashed #cbd5e1;border-radius:12px;background:rgba(255,255,255,.55);
color:var(--muted);font-size:13px;font-weight:600;cursor:pointer;text-align:center;
transition:background .12s,border-color .12s,color .12s}
.kb-add-col:hover{background:#fff;border-color:var(--blue);color:var(--blue)}
.kb-card[draggable="true"]{cursor:grab}
.kb-card.is-dragging{opacity:.45}
.kc-top{display:flex;align-items:flex-start;gap:6px;justify-content:space-between}
.kc-acts{flex:none;display:flex;gap:1px;opacity:0;transition:opacity .12s;margin:-2px -4px 0 0}
.kb-card:hover .kc-acts,.kb-card:focus-within .kc-acts{opacity:1}
.kb-btn{border:1px solid var(--line);background:#fff;color:var(--ink);border-radius:7px;
padding:4px 11px;font-size:12.5px;cursor:pointer}
.kb-btn:hover{border-color:#94a3b8}
.kb-btn.is-primary{background:var(--ink);border-color:var(--ink);color:#fff}
.kb-btn.is-primary:hover{background:#111827}
.kb-btn.is-danger{color:#b91c1c;border-color:#fecaca}
.kb-btn.is-danger:hover{background:#fee2e2}
dialog.kb-dlg{border:1px solid var(--line);border-radius:12px;padding:18px 20px;width:min(460px,92vw);
box-shadow:0 20px 50px rgba(15,23,42,.18);background:#fff;color:var(--ink)}
dialog.kb-dlg::backdrop{background:rgba(15,23,42,.28)}
dialog.kb-dlg h3{margin:0 0 14px;font-size:15px}
.kb-field{display:flex;flex-direction:column;gap:4px;margin-bottom:11px;font-size:12.5px;color:#374151}
.kb-field input,.kb-field select,.kb-field textarea{border:1px solid var(--line);border-radius:7px;
padding:6px 9px;font:inherit;font-size:13px;color:var(--ink);background:#fff}
.kb-field textarea{min-height:68px;resize:vertical}
.kb-field input:focus,.kb-field select:focus,.kb-field textarea:focus{outline:none;border-color:var(--blue)}
.kb-dlg-foot{display:flex;justify-content:flex-end;gap:8px;margin-top:14px}
.kb-err{color:#b91c1c;font-size:12px;margin-top:6px;min-height:16px}
.kd-rows{display:flex;flex-direction:column;gap:6px;margin-bottom:6px}
.kd-row{display:grid;grid-template-columns:1fr 1.6fr auto;gap:6px;align-items:center}
.kd-row input{border:1px solid var(--line);border-radius:7px;padding:5px 8px;font:inherit;font-size:12.5px}
.deliv-list{display:flex;flex-wrap:wrap;gap:8px}
"""

def _quick_action_buttons_html(st: str) -> str:
    if st == "done":
        return '<div class="kc-quick"><button type="button" class="kc-qbtn is-replan js-quick-act" data-act="todo">↩ 退回待做</button></div>'
    return '<div class="kc-quick"><button type="button" class="kc-qbtn is-adr js-quick-act" data-act="done">✓ 标为已完成</button></div>'


def _task_content_html(task: dict) -> str:
    content = (task.get("content") or "").strip()
    if content:
        short = content[:220] + ("…" if len(content) > 220 else "")
        return f'<p class="kc-sum" title="{esc(content)}">{esc(short)}</p>'
    finds = [e for e in task["events"] if e["type"] == "finding"]
    if finds:
        e = finds[-1]
        tx = str(e.get("text") or "")
        k = KIND_ZH.get(e.get("kind"), "发现")
        return f'<p class="kc-sum" title="{esc(tx)}"><span class="kc-kind-mark">{esc(k)}：</span>{esc(tx[:200])}</p>'
    obs = [e for e in task["events"] if e["type"] == "obs"]
    if obs:
        tx = str(obs[-1].get("text") or "")
        return f'<p class="kc-sum" title="{esc(tx)}">{esc(tx[:200])}</p>'
    pur = str(task["contract"].get("purpose") or "").strip()
    if pur:
        return f'<p class="kc-sum" title="{esc(pur)}">{esc(pur[:200])}</p>'
    return '<p class="kc-sum is-empty">（暂无摘要）</p>'


def _module_label(task: dict, stages: list) -> str:
    unit = task["unit"]
    if unit.startswith("docs/"):
        unit = unit[len("docs/"):]
    head = unit.split("/", 1)[0].strip()
    for r in stages:
        if str(r[0]) == head:
            return str(r[1])
    return head or "未分组"


def _sub_unit(unit: str, stage_key: str) -> str:
    u = unit
    if u.startswith("docs/"):
        u = u[len("docs/"):]
    if stage_key and u.startswith(stage_key + "/"):
        u = u[len(stage_key) + 1:]
    elif u == stage_key:
        return ""
    u = u.strip("/")
    return u.rsplit("/", 1)[-1] if u else ""


def _card_event_li(e: dict, tasks: dict) -> str:
    p = event_preview(e)
    tag = (KIND_ZH.get(e.get("kind"), ROLE_ZH["finding"]) if e["type"] == "finding"
           else ROLE_ZH.get(e["type"], e["type"]))
    role = e["type"].split(".")[0]
    kcls = f" k-{e['kind']}" if e["type"] == "finding" and e.get("kind") else ""
    short_ts = e["ts"][5:10]
    if e["type"] == "link" and e.get("to") in tasks:
        tx = f'<a href="{esc(e["to"])}.html">→ {esc(e["to"])}</a> · {esc(e.get("why", ""))}'
    else:
        tx = esc(p[:120] + ("…" if len(p) > 120 else ""))
    return (f'<li class="kc-ev"><span class="tag t-{role}{kcls}">{tag}</span>'
            f'<span class="kc-ev-tx" title="{esc(p)}">{tx}</span>'
            f'<span class="kc-ev-ts" title="{esc(e["ts"])}">{esc(short_ts)}</span></li>')


def board_columns(tasks: dict, stages: list) -> list[dict]:
    buckets: dict[str, list] = {}
    for t in tasks.values():
        unit = t["unit"]
        if unit.startswith("docs/"):
            unit = unit[len("docs/"):]
        head = unit.split("/", 1)[0].strip()
        buckets.setdefault(head, []).append(t)

    def _order_cards(group: list[dict]) -> list[dict]:
        return sorted(group, key=lambda t: (t["ts1"], t["id"]), reverse=True)

    cols: list[dict] = []
    if stages:
        stage_keys = {str(r[0]) for r in stages}
        misc = [t for k, grp in buckets.items() if k not in stage_keys for t in grp]
        if misc:
            cols.append({"key": "", "label": "未分组", "question": "", "tasks": _order_cards(misc), "kind": "misc"})
        for r in stages:
            key, label = str(r[0]), str(r[1])
            q = str(r[2]) if len(r) > 2 else ""
            cols.append({"key": key, "label": label, "question": q, "tasks": _order_cards(buckets.get(key, [])), "kind": "stage"})
    else:
        if "" in buckets:
            cols.append({"key": "", "label": "未分组", "question": "", "tasks": _order_cards(buckets.pop("")), "kind": "misc"})
        def sort_key(head: str):
            p = head.split("-", 1)[0]
            return (0, int(p), head) if p.isdigit() else (1, 0, head)
        for head in sorted(buckets, key=sort_key):
            cols.append({"key": head, "label": head, "question": "", "tasks": _order_cards(buckets[head]), "kind": "stage"})
    return cols


def kanban_board(tasks: dict, stages: list) -> str:
    cols = board_columns(tasks, stages)
    col_of = {t["id"]: (col["kind"], col["key"]) for col in cols for t in col["tasks"]}
    inbound: dict[str, int] = {}
    children_by_parent: dict[str, list[dict]] = {}
    for t in tasks.values():
        p = t.get("parent")
        if p and p in tasks and p != t["id"]:
            children_by_parent.setdefault(p, []).append(t)
        for e in t["events"]:
            if e["type"] == "link" and e.get("to") in tasks and e["to"] != t["id"]:
                inbound[e["to"]] = inbound.get(e["to"], 0) + 1
    children_count = {p: len(p_kids) for p, p_kids in children_by_parent.items()}

    col_htmls: list[str] = []
    for col in cols:
        cards: list[str] = []
        for t in col["tasks"]:
            tid, st = t["id"], t["status"]
            sub = _sub_unit(t["unit"], col["key"])
            inb = inbound.get(tid, 0)
            fork_n = children_count.get(tid, 0)
            par_id = (t.get("parent") or "").strip()
            nested_in = par_id if (par_id and par_id in tasks and col_of.get(tid) == col_of.get(par_id)) else ""
            pills = [
                f'<span class="st-pill st-{st}" title="状态">{esc(STATUS_SHORT_ZH[st])}</span>',
                f'<span class="kc-pill is-mod" title="所属模块">{esc(col["label"])}</span>',
            ]
            if sub:
                pills.append(f'<span class="kc-pill" title="{esc(t["unit"])}">{esc(sub)}</span>')
            if par_id:
                par_title = tasks[par_id]["title"] if par_id in tasks else par_id
                pills.append(f'<button type="button" class="kc-pill is-parent js-open-parent" data-parent="{esc(par_id)}" title="派生自：{esc(par_title)}">↳ {esc(par_id)}</button>')
            if fork_n:
                pills.append(f'<button type="button" class="kc-pill is-fork js-open-drawer">⎇ 子卡 {fork_n}</button>')
            if inb:
                pills.append(f'<span class="kc-pill is-inb" title="被其他任务衔接">↩{inb}</span>')
            delivs = _effective_deliverables(t)
            if delivs:
                deliv_html = f'<div class="kc-delivs"><span class="kc-deliv-lbl">交付物</span>{"".join(_deliverable_link_html(d) for d in delivs)}</div>'
            else:
                deliv_html = '<div class="kc-delivs is-none"><span class="kc-deliv-lbl">交付物：</span><button type="button" class="kc-deliv-add js-edit-task">+ 添加链接</button></div>'
            d0, d1 = t["ts0"][5:10], t["ts1"][5:10]
            date_span = d0 if d0 == d1 else f"{d0} ~ {d1}"
            evs = [e for e in t["events"] if e["type"] not in ("task.new", "task.update")]
            chain_html = (f'<details class="kc-chain"><summary>推理链 · {len(evs)} 条</summary><ul class="kc-evs">{"".join(_card_event_li(e, tasks) for e in evs)}</ul></details>') if evs else ""
            acts_html = '<span class="kc-acts"><button type="button" class="kb-ibtn js-edit-task" title="编辑卡片">✎</button></span>'
            pur = t["contract"].get("purpose") or ""
            delivs_json = json.dumps(t.get("deliverables") or [], ensure_ascii=False)
            cards.append(
                f'<article class="kb-card st-{st}" id="{esc(tid)}" data-id="{esc(tid)}" data-st="{st}" data-ts1="{esc(t["ts1"])}" '
                f'data-col-kind="{col["kind"]}" data-col-key="{esc(col["key"])}" data-has-deliv="{1 if delivs else 0}" '
                f'data-title="{esc(t["title"])}" data-unit="{esc(t["unit"])}" data-parent="{esc(par_id)}" '
                f'data-nested-in="{esc(nested_in)}" data-purpose="{esc(pur)}" data-content="{esc(t.get("content") or "")}" '
                f'data-deliverables="{esc(delivs_json)}" draggable="true">'
                f'<div class="kc-top"><a class="kc-title" href="{esc(tid)}.html">{esc(t["title"])}</a>{acts_html}</div>'
                f'<div class="kc-pills">{"".join(pills)}</div>{_task_content_html(t)}{deliv_html}{_quick_action_buttons_html(st)}'
                f'<div class="kc-foot"><span class="kc-date">{esc(date_span)}</span><span title="任务 ID">{esc(tid)}</span></div>{chain_html}</article>')

        body = "".join(cards) if cards else '<div class="kb-empty">暂无卡片</div>'
        kind_cls = f" kb-{col['kind']}" if col["kind"] != "stage" else ""
        empty_cls = " is-empty" if not cards else ""
        q_html = f'<div class="kb-q">{esc(col["question"])}</div>' if col["question"] else ""
        head_drag = ' draggable="true" title="拖拽调整模块顺序"' if col["kind"] == "stage" else ""
        col_acts = ('<span class="kb-col-acts"><button type="button" class="kb-ibtn js-edit-col" title="编辑模块">✎</button>'
                    '<button type="button" class="kb-ibtn is-danger js-del-col" title="删除模块">×</button></span>') if col["kind"] == "stage" else ""
        col_htmls.append(
            f'<section class="kb-col{kind_cls}{empty_cls}" data-total="{len(cards)}" data-kind="{col["kind"]}" '
            f'data-key="{esc(col["key"])}" data-label="{esc(col["label"])}" data-question="{esc(col["question"])}">'
            f'<div class="kb-head"{head_drag}><span class="kb-badge">{esc(col["label"])}</span><span class="kb-cnt">{len(cards)} 项</span>{col_acts}</div>'
            f'{q_html}<div class="kb-list">{body}</div><button type="button" class="kb-add-card js-add-card">+ 添加</button></section>')
    col_htmls.append('<button type="button" class="kb-add-col js-add-col">+ 新增模块</button>')
    return f'<div class="kb-board" id="kb-board">{"".join(col_htmls)}</div>'


def status_board_html() -> str:
    cols = [
        f'<section class="kb-col" data-kind="status" data-st="{st}" data-key="{st}" data-label="{esc(STATUS_ZH[st])}">'
        f'<div class="kb-head"><span class="kb-badge"><i class="sdot" style="background:{STATUS_DOT[st]}"></i>{esc(STATUS_ZH[st])}</span><span class="kb-cnt">0 项</span></div>'
        f'<div class="kb-q">{esc(STATUS_SUB[st])}</div><div class="kb-list"><div class="kb-empty">暂无卡片</div></div>'
        f'<button type="button" class="kb-add-card js-add-card">+ 添加</button></section>'
        for st in STATUS_ORDER
    ]
    return f'<div class="kb-board" id="kb-status-board" hidden>{"".join(cols)}</div>'


def bar_html(counts: dict[str, int] | None = None) -> str:
    sc = counts or {k: 0 for k in STATUSES}
    st_chips = "".join(f'<button type="button" class="sch on" data-sf="{k}">{STATUS_ZH[k]} {sc.get(k, 0)}</button>' for k in STATUSES)
    chips = "".join(f'<button class="fch{" on" if k == "all" else ""}" data-f="{k}">{v}</button>'
                    for k, v in [("all", "全部"), ("has-deliv", "有交付物"), ("t-option", "有方案"), ("t-decision", "有裁决"), ("t-link", "有衔接")])
    view_seg = ('<span class="view-seg" id="view-seg"><button type="button" class="vseg on" data-v="module">按模块</button>'
                '<button type="button" class="vseg" data-v="status">按状态</button></span>')
    return (f'<div class="bar">{view_seg}<input id="q" type="search" placeholder="筛选：标题 / 结论 / 交付物 / 推理链…">'
            f'<span class="schips" id="schips">{st_chips}</span><span class="bar-sep"></span>'
            f'<span class="fchips" id="fchips">{chips}</span><span class="bar-right">'
            '<label class="bar-tog"><input type="checkbox" id="hide-empty"> 隐藏空列</label><span class="meta" id="cnt"></span></span></div>')


def _board_tasks_payload(tasks: dict, stages: list) -> dict:
    children_map: dict[str, list[str]] = {}
    for sub in sorted(tasks.values(), key=lambda x: (x["ts1"], x["id"]), reverse=True):
        par = (sub.get("parent") or "").strip()
        if par and par in tasks and par != sub["id"]:
            children_map.setdefault(par, []).append(sub["id"])
    return {
        tid: {
            "id": tid, "title": t["title"], "status": t["status"],
            "status_zh": STATUS_ZH.get(t["status"], t["status"]),
            "status_short": STATUS_SHORT_ZH.get(t["status"], t["status"]),
            "unit": t["unit"], "module": _module_label(t, stages),
            "content": t.get("content") or "", "effective_content": _effective_content_text(t),
            "deliverables": _effective_deliverables(t), "parent": (t.get("parent") or "").strip() or None,
            "children_ids": children_map.get(tid, []), "ts0": t["ts0"], "ts1": t["ts1"],
            "event_count": len([e for e in t["events"] if e["type"] not in ("task.new", "task.update")]),
        }
        for tid, t in tasks.items()
    }


def _task_drawer_html(tasks: dict, stages: list) -> str:
    data_json = json.dumps(_board_tasks_payload(tasks, stages), ensure_ascii=False).replace("</", r"<\/")
    return (
        f'<script type="application/json" id="why-tasks-data">{data_json}</script>'
        '<div class="td-mask" id="task-drawer-mask" hidden></div>'
        '<aside class="td-panel" id="task-drawer" aria-hidden="true" hidden>'
        '<div class="td-head"><nav class="td-crumbs" id="td-crumbs"></nav>'
        '<button type="button" class="kb-ibtn td-close" id="td-close" title="关闭（Esc）">×</button></div>'
        '<div class="td-body" id="td-body"></div></aside>'
    )


def _edit_dialogs_html(stages: list) -> str:
    opts = ['<option value="misc">未分组</option>'] + [f'<option value="{esc(r[0])}">{esc(r[1])}</option>' for r in stages]
    st_opts = "".join(f'<option value="{s}">{STATUS_ZH[s]}</option>' for s in STATUS_ORDER)
    return (
        '<dialog class="kb-dlg" id="dlg-col"><form method="dialog" id="form-col">'
        '<h3 id="dlg-col-title">新增模块</h3>'
        '<label class="kb-field">模块名称<input id="col-label" required maxlength="40" placeholder="例如：数据基建"></label>'
        '<label class="kb-field">阶段问题（可选）<input id="col-question" maxlength="120" placeholder="这个阶段要回答什么问题？"></label>'
        '<label class="kb-field" id="col-key-wrap">目录键名（可选，留空自动生成）<input id="col-key" maxlength="40" placeholder="例如：0-data"></label>'
        '<div class="kb-err" id="col-err"></div>'
        '<div class="kb-dlg-foot"><button type="button" class="kb-btn js-dlg-cancel">取消</button>'
        '<button type="submit" class="kb-btn is-primary">保存</button></div></form></dialog>'
        '<dialog class="kb-dlg" id="dlg-task"><form method="dialog" id="form-task">'
        '<h3 id="dlg-task-title">添加卡片</h3>'
        '<div class="kb-presets" id="task-presets">'
        '<button type="button" class="kb-preset" data-st="todo">待做</button>'
        '<button type="button" class="kb-preset" data-st="done">已完成</button></div>'
        '<label class="kb-field">名称<input id="task-title" required maxlength="120" placeholder="简洁描述要做的事或已完成的工作"></label>'
        f'<label class="kb-field">所属模块<select id="task-col">{"".join(opts)}</select></label>'
        f'<label class="kb-field">状态<select id="task-status">{st_opts}</select></label>'
        '<label class="kb-field">父任务 ID（可选，派生来源）<input id="task-parent" maxlength="40" placeholder="留空表示独立卡片"></label>'
        '<label class="kb-field">内容<textarea id="task-content" placeholder="结论或产出说明"></textarea></label>'
        '<div class="kb-field"><span>交付物链接</span><div class="kd-rows" id="task-delivs"></div>'
        '<button type="button" class="kb-btn" id="add-deliv-row" style="align-self:flex-start">+ 添加交付物</button></div>'
        '<label class="kb-field" id="task-note-wrap">追加批注（可选）<input id="task-note" placeholder="变更原因或补充说明"></label>'
        '<div class="kb-err" id="task-err"></div>'
        '<div class="kb-dlg-foot"><button type="button" class="kb-btn js-dlg-cancel">取消</button>'
        '<button type="submit" class="kb-btn is-primary">保存</button></div></form></dialog>')


SCRIPT = r"""
<script>
const q=document.getElementById('q'),board=document.getElementById('kb-board'),
      sBoard=document.getElementById('kb-status-board'),
      hideEmpty=document.getElementById('hide-empty');
let mode='all',stFilter='',viewMode='module';
const activeStatuses=new Set(['todo','done']);
function sortCardsDesc(list){
 const cards=[...list.querySelectorAll('.kb-card')];
 cards.sort((a,b)=>(b.dataset.ts1||'').localeCompare(a.dataset.ts1||'')||(b.dataset.id||'').localeCompare(a.dataset.id||''));
 cards.forEach(c=>list.appendChild(c));}
function syncEmptyPlaceholders(){
 document.querySelectorAll('.kb-board .kb-col .kb-list').forEach(list=>{
  const has=!!list.querySelector('.kb-card');let emp=list.querySelector('.kb-empty');
  if(!has&&!emp){emp=document.createElement('div');emp.className='kb-empty';emp.textContent='暂无卡片';list.appendChild(emp);}
  else if(has&&emp){emp.remove();}});}
function findModuleCol(c){
 const ck=c.dataset.colKind,key=c.dataset.colKey||'';
 if(ck==='stage')return [...board.querySelectorAll('.kb-col[data-kind="stage"]')].find(x=>x.dataset.key===key)||board.querySelector('.kb-col[data-kind="misc"]');
 return board.querySelector('.kb-col[data-kind="misc"]')||board.querySelector('.kb-col[data-kind="stage"]');}
function setViewMode(v,persist=true){
 if(!board||!sBoard)return;viewMode=(v==='status')?'status':'module';
 document.querySelectorAll('.vseg').forEach(b=>b.classList.toggle('on',b.dataset.v===viewMode));
 const cards=[...document.querySelectorAll('.kb-card')];
 if(viewMode==='status'){
  cards.forEach(c=>{const col=sBoard.querySelector(`.kb-col[data-st="${c.dataset.st}"] .kb-list`);if(col)col.appendChild(c);});
  sBoard.querySelectorAll('.kb-list').forEach(sortCardsDesc);
  board.hidden=true;sBoard.hidden=false;sBoard.classList.toggle('kb-hide-empty',!!(hideEmpty&&hideEmpty.checked));
 }else{
  cards.forEach(c=>{const col=findModuleCol(c);const list=col?.querySelector('.kb-list');if(list)list.appendChild(c);});
  board.querySelectorAll('.kb-list').forEach(sortCardsDesc);
  sBoard.hidden=true;board.hidden=false;board.classList.toggle('kb-hide-empty',!!(hideEmpty&&hideEmpty.checked));
 }
 syncEmptyPlaceholders();if(persist){try{localStorage.setItem('whylog_view_mode',viewMode);}catch(_){}}apply();}
function activeBoard(){return (viewMode==='status'&&sBoard)?sBoard:board;}
function cardHit(c){
 const cs=c.dataset.st||'todo';if(activeStatuses.size&&!activeStatuses.has(cs))return false;
 const s=q.value.trim().toLowerCase();if(s&&!c.textContent.toLowerCase().includes(s))return false;
 if(stFilter&&cs!==stFilter)return false;if(mode==='has-deliv')return c.dataset.hasDeliv==='1';
 if(mode!=='all')return !!c.querySelector('.kc-evs .'+mode);return true;}
function apply(){
 const ab=activeBoard();if(!ab)return;const s=q.value.trim().toLowerCase();let vis=0,tot=0;
 if(viewMode==='status'){
  ab.querySelectorAll('.kb-col').forEach(col=>{
   const cards=col.querySelectorAll('.kb-card');let cv=0;
   cards.forEach(c=>{c.classList.remove('is-nested-hidden');const ok=cardHit(c);c.classList.toggle('no-hit',!ok);if(ok)cv++;});
   tot+=cards.length;vis+=cv;col.classList.toggle('is-empty',cv===0);
   const cnt=col.querySelector('.kb-cnt');if(cnt)cnt.textContent=(cv===cards.length)?(cards.length+' 项'):(cv+' / '+cards.length+' 项');});
 }else{
  const rawHit=new Map();ab.querySelectorAll('.kb-card').forEach(c=>rawHit.set(c.dataset.id,cardHit(c)));
  ab.querySelectorAll('.kb-col').forEach(col=>{
   const cards=[...col.querySelectorAll('.kb-card')];let colShown=0,colTopTotal=0;
   cards.forEach(c=>{
    const ni=c.dataset.nestedIn||'';const par=ni?document.getElementById(ni):null;
    const nested=!s&&!!(ni&&par&&col.contains(par)&&rawHit.get(ni));
    if(nested){c.classList.add('is-nested-hidden');c.classList.remove('no-hit');}
    else{c.classList.remove('is-nested-hidden');colTopTotal++;const ok=!!rawHit.get(c.dataset.id);c.classList.toggle('no-hit',!ok);if(ok)colShown++;}});
   tot+=colTopTotal;vis+=colShown;col.classList.toggle('is-empty',colShown===0);
   const cnt=col.querySelector('.kb-cnt');if(cnt)cnt.textContent=(colShown===colTopTotal)?(colTopTotal+' 项'):(colShown+' / '+colTopTotal+' 项');});
 }
 document.getElementById('cnt').textContent=vis+' / '+tot+' 项';}
q.addEventListener('input',apply);
document.querySelectorAll('.vseg').forEach(b=>b.addEventListener('click',()=>setViewMode(b.dataset.v)));
document.querySelectorAll('.sch[data-sf]').forEach(b=>b.addEventListener('click',()=>{
 const sf=b.dataset.sf;if(activeStatuses.has(sf)){activeStatuses.delete(sf);b.classList.remove('on');}else{activeStatuses.add(sf);b.classList.add('on');}apply();}));
document.querySelectorAll('.fch[data-f]').forEach(b=>b.addEventListener('click',()=>{
 document.querySelectorAll('.fch[data-f]').forEach(x=>x.classList.remove('on'));b.classList.add('on');mode=b.dataset.f;apply();}));
document.querySelectorAll('.s-count').forEach(b=>b.addEventListener('click',()=>{
 const sk=b.dataset.st;stFilter=(stFilter===sk)?'':sk;
 document.querySelectorAll('.s-count').forEach(x=>x.classList.toggle('on',x.dataset.st===stFilter));apply();}));
if(hideEmpty&&board)hideEmpty.addEventListener('change',()=>{
 board.classList.toggle('kb-hide-empty',hideEmpty.checked);if(sBoard)sBoard.classList.toggle('kb-hide-empty',hideEmpty.checked);});
let savedView='module';try{savedView=localStorage.getItem('whylog_view_mode')||'module';}catch(_){}
setViewMode(savedView==='status'?'status':'module',false);
async function api(url,body){
 if(location.protocol==='file:')throw new Error('请通过 render_tasklog.py serve --open 打开看板以保存修改');
 const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.error||('HTTP '+r.status));return d;}
document.querySelectorAll('.js-dlg-cancel').forEach(b=>b.addEventListener('click',()=>b.closest('dialog').close()));
const dlgCol=document.getElementById('dlg-col'),formCol=document.getElementById('form-col');
let colMode='add',colKey='';
document.querySelector('.js-add-col')?.addEventListener('click',()=>{
 colMode='add';colKey='';document.getElementById('dlg-col-title').textContent='新增模块';
 document.getElementById('col-label').value='';document.getElementById('col-question').value='';
 document.getElementById('col-key').value='';document.getElementById('col-key-wrap').hidden=false;
 document.getElementById('col-err').textContent='';dlgCol.showModal();});
document.querySelectorAll('.js-edit-col').forEach(b=>b.addEventListener('click',()=>{
 const col=b.closest('.kb-col');colMode='update';colKey=col.dataset.key;
 document.getElementById('dlg-col-title').textContent='编辑模块';
 document.getElementById('col-label').value=col.dataset.label;
 document.getElementById('col-question').value=col.dataset.question||'';
 document.getElementById('col-key-wrap').hidden=true;document.getElementById('col-err').textContent='';dlgCol.showModal();}));
formCol?.addEventListener('submit',async e=>{
 e.preventDefault();
 try{const body={action:colMode,label:document.getElementById('col-label').value.trim(),question:document.getElementById('col-question').value.trim()};
  body.key=colMode==='add'?document.getElementById('col-key').value.trim():colKey;
  await api('/api/stages',body);location.reload();}catch(err){document.getElementById('col-err').textContent=err.message;}});
document.querySelectorAll('.js-del-col').forEach(b=>b.addEventListener('click',async()=>{
 const col=b.closest('.kb-col'),n=+col.dataset.total||0;
 if(!confirm(n?`删除模块「${col.dataset.label}」？该列 ${n} 张卡片会移入「未分组」。`:`删除空模块「${col.dataset.label}」？`))return;
 try{await api('/api/stages',{action:'delete',key:col.dataset.key});location.reload();}catch(err){alert(err.message);}}));
const dlgTask=document.getElementById('dlg-task'),formTask=document.getElementById('form-task');
let taskMode='add',taskId='';
function setColSelect(unit){
 const sel=document.getElementById('task-col');const u=(unit||'').replace(/^docs\//,'').split('/')[0];
 sel.value=[...sel.options].some(o=>o.value===u)?u:'misc';}
const delivBox=document.getElementById('task-delivs');
function addDelivRow(label='',url=''){
 const row=document.createElement('div');row.className='kd-row';
 const il=document.createElement('input');il.type='text';il.placeholder='名称（可选）';il.value=label;il.className='kd-label';
 const iu=document.createElement('input');iu.type='text';iu.placeholder='路径或 URL';iu.value=url;iu.className='kd-url';
 const rm=document.createElement('button');rm.type='button';rm.className='kb-ibtn is-danger';rm.textContent='×';
 rm.addEventListener('click',()=>row.remove());row.append(il,iu,rm);delivBox.append(row);}
document.getElementById('add-deliv-row')?.addEventListener('click',()=>addDelivRow());
function resetDelivs(list){delivBox.innerHTML='';(list||[]).forEach(d=>addDelivRow(d.label||'',d.url||''));if(!(list&&list.length))addDelivRow();}
function collectDelivs(){
 const out=[];delivBox.querySelectorAll('.kd-row').forEach(r=>{
  const label=r.querySelector('.kd-label').value.trim(),url=r.querySelector('.kd-url').value.trim();if(url)out.push({label,url});});return out;}
const presetWrap=document.getElementById('task-presets');
function syncPresetActive(){const st=document.getElementById('task-status').value;presetWrap?.querySelectorAll('.kb-preset').forEach(b=>b.classList.toggle('on',b.dataset.st===st));}
presetWrap?.querySelectorAll('.kb-preset').forEach(b=>b.addEventListener('click',()=>{document.getElementById('task-status').value=b.dataset.st;syncPresetActive();}));
document.getElementById('task-status')?.addEventListener('change',syncPresetActive);
document.querySelectorAll('.js-add-card').forEach(b=>b.addEventListener('click',()=>{
 const col=b.closest('.kb-col');taskMode='add';taskId='';
 document.getElementById('dlg-task-title').textContent='添加卡片';
 document.getElementById('task-title').value='';
 document.getElementById('task-status').value=col.dataset.kind==='status'?(col.dataset.st||'todo'):'todo';
 document.getElementById('task-parent').value='';if(presetWrap)presetWrap.hidden=false;syncPresetActive();
 document.getElementById('task-content').value='';resetDelivs([]);
 document.getElementById('task-note').value='';document.getElementById('task-note-wrap').hidden=true;
 document.getElementById('task-err').textContent='';
 setColSelect(col.dataset.kind==='stage'?col.dataset.key:'misc');dlgTask.showModal();}));
function openEditDialogForCard(c){
 if(!c)return;taskMode='update';taskId=c.dataset.id;
 document.getElementById('dlg-task-title').textContent='编辑卡片 · '+taskId;
 document.getElementById('task-title').value=c.dataset.title;
 document.getElementById('task-status').value=c.dataset.st||'todo';
 document.getElementById('task-parent').value=c.dataset.parent||'';
 if(presetWrap)presetWrap.hidden=false;syncPresetActive();
 document.getElementById('task-content').value=c.dataset.content||'';
 let list=[];try{list=JSON.parse(c.dataset.deliverables||'[]');}catch(_){}resetDelivs(list);
 document.getElementById('task-note').value='';document.getElementById('task-note-wrap').hidden=false;
 document.getElementById('task-err').textContent='';setColSelect(c.dataset.unit);dlgTask.showModal();}
document.querySelectorAll('.js-edit-task').forEach(b=>b.addEventListener('click',()=>openEditDialogForCard(b.closest('.kb-card'))));
const WHY_TASKS=(()=>{try{return JSON.parse(document.getElementById('why-tasks-data')?.textContent||'{}');}catch(_){return {};}})();
const tdPanel=document.getElementById('task-drawer'),tdMask=document.getElementById('task-drawer-mask'),
      tdCrumbs=document.getElementById('td-crumbs'),tdBody=document.getElementById('td-body'),tdClose=document.getElementById('td-close');
let drawerTaskId='';
function reloadKeepingDrawer(tid){
 const keep=(tid!==undefined)?tid:drawerTaskId;
 try{if(keep)sessionStorage.setItem('whylog_open_drawer',keep);else sessionStorage.removeItem('whylog_open_drawer');}catch(_){}location.reload();}
function openAddChildDialog(parentId,unit){
 taskMode='add';taskId='';document.getElementById('dlg-task-title').textContent='裂变子卡 · '+parentId;
 document.getElementById('task-title').value='';document.getElementById('task-status').value='todo';
 document.getElementById('task-parent').value=parentId||'';if(presetWrap)presetWrap.hidden=false;syncPresetActive();
 document.getElementById('task-content').value='';resetDelivs([]);
 document.getElementById('task-note').value='';document.getElementById('task-note-wrap').hidden=true;
 document.getElementById('task-err').textContent='';setColSelect(unit||'misc');dlgTask.showModal();}
function tdMk(tag,cls,text){const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined&&text!==null)n.textContent=String(text);return n;}
function tdDelivLink(d){
 const raw=(d.url||'').trim();const isExt=/^https?:\/\//.test(raw);
 const href=(!isExt&&location.protocol.startsWith('http'))?('/files/'+raw.replace(/^\.?\//,'')):raw;
 const a=tdMk('a','kc-deliv','↗ '+(d.label||raw));a.href=href;a.target='_blank';a.rel='noopener';
 a.addEventListener('click',e=>e.stopPropagation());return a;}
function makeQuickBtn(tid,targetSt,label,cls,keepDrawer){
 const b=tdMk('button','td-act-btn '+cls,label);b.type='button';
 b.addEventListener('click',async e=>{e.stopPropagation();
  try{await api('/api/tasks/'+encodeURIComponent(tid)+'/update',{status:targetSt});reloadKeepingDrawer(keepDrawer);}catch(err){alert(err.message);}});return b;}
function syncInspectingCard(){document.querySelectorAll('.kb-card.is-inspecting').forEach(c=>c.classList.remove('is-inspecting'));if(drawerTaskId){const el=document.getElementById(drawerTaskId);if(el)el.classList.add('is-inspecting');}}
function closeTaskDrawer(){drawerTaskId='';if(tdPanel){tdPanel.hidden=true;tdPanel.setAttribute('aria-hidden','true');}if(tdMask)tdMask.hidden=true;syncInspectingCard();}
function renderTaskDrawer(){
 if(!tdPanel||!tdCrumbs||!tdBody)return;const cur=WHY_TASKS[drawerTaskId];if(!cur){closeTaskDrawer();return;}
 tdCrumbs.replaceChildren();const rootBtn=tdMk('button','td-crumb','看板');rootBtn.type='button';rootBtn.addEventListener('click',closeTaskDrawer);tdCrumbs.append(rootBtn);
 const chain=[],seen=new Set([cur.id]);let p=cur.parent;
 while(p&&WHY_TASKS[p]&&!seen.has(p)){seen.add(p);chain.unshift(WHY_TASKS[p]);p=WHY_TASKS[p].parent;}
 chain.forEach(anc=>{tdCrumbs.append(tdMk('span','td-sep','›'));const ab=tdMk('button','td-crumb',anc.title);ab.type='button';ab.addEventListener('click',()=>openTaskDrawer(anc.id));tdCrumbs.append(ab);});
 tdCrumbs.append(tdMk('span','td-sep','›'));tdCrumbs.append(tdMk('span','td-crumb is-cur',cur.title));
 tdBody.replaceChildren();const hero=tdMk('section','td-hero');hero.append(tdMk('h2','td-hero-title',cur.title));
 const pills=tdMk('div','kc-pills');pills.append(tdMk('span','st-pill st-'+cur.status,cur.status_short),tdMk('span','kc-pill is-mod',cur.module),tdMk('span','kc-date',cur.id));
 hero.append(pills);
 if((cur.effective_content||'').trim())hero.append(tdMk('p','td-hero-desc',cur.effective_content));
 if(cur.deliverables&&cur.deliverables.length){const dw=tdMk('div','td-sub-delivs');dw.append(tdMk('span','kc-deliv-lbl','交付物'));cur.deliverables.forEach(d=>dw.append(tdDelivLink(d)));hero.append(dw);}
 const acts=tdMk('div','td-hero-acts');
 acts.append(cur.status==='done'?makeQuickBtn(cur.id,'todo','↩ 退回待做','',cur.id):makeQuickBtn(cur.id,'done','✓ 标为已完成','is-approve',cur.id));
 const ed=tdMk('button','td-act-btn','✎ 编辑');ed.type='button';ed.addEventListener('click',()=>openEditDialogForCard(document.getElementById(cur.id)));
 const ln=tdMk('a','td-act-btn','↗ 完整详情页');ln.href=encodeURIComponent(cur.id)+'.html';
 acts.append(ed,ln);hero.append(acts);tdBody.append(hero);
 const shownKids=(cur.children_ids||[]).map(id=>WHY_TASKS[id]).filter(Boolean);
 const sec=tdMk('section','td-sub-sec');const sh=tdMk('div','td-sub-head');const shl=tdMk('div','td-sub-head-l');
 shl.append(tdMk('h3','','子卡 ('+shownKids.length+')'));
 const addBtn=tdMk('button','td-act-btn is-primary','+ 裂变子卡');addBtn.type='button';addBtn.addEventListener('click',()=>openAddChildDialog(cur.id,cur.unit));
 sh.append(shl,addBtn);sec.append(sh);
 if(!shownKids.length){sec.append(tdMk('div','td-empty','暂无子卡'));}
 else{const list=tdMk('div','td-sublist');shownKids.forEach(sub=>{
  const card=tdMk('article','td-subcard st-'+sub.status);card.addEventListener('click',e=>{if(e.target.closest('button,a'))return;openTaskDrawer(sub.id);});
  const top=tdMk('div','td-sub-top');top.append(tdMk('div','td-sub-title',sub.title),tdMk('span','kc-date',sub.id));card.append(top);
  const sp=tdMk('div','kc-pills');sp.append(tdMk('span','st-pill st-'+sub.status,sub.status_short));card.append(sp);
  if((sub.effective_content||'').trim())card.append(tdMk('p','td-sub-desc',sub.effective_content));
  const foot=tdMk('div','td-sub-foot');const fl=tdMk('div','td-sub-foot-l');const enter=tdMk('button','td-act-btn','进入子卡 →');enter.type='button';enter.addEventListener('click',e=>{e.stopPropagation();openTaskDrawer(sub.id);});fl.append(enter);
  const fr=tdMk('div','td-sub-foot-r');fr.append(sub.status==='done'?makeQuickBtn(sub.id,'todo','↩ 退回待做','',cur.id):makeQuickBtn(sub.id,'done','✓ 标为已完成','is-approve',cur.id));
  foot.append(fl,fr);card.append(foot);list.append(card);});sec.append(list);}
 tdBody.append(sec);}
function openTaskDrawer(tid){if(!WHY_TASKS[tid])return;drawerTaskId=tid;if(tdPanel){tdPanel.hidden=false;tdPanel.setAttribute('aria-hidden','false');}if(tdMask)tdMask.hidden=false;syncInspectingCard();renderTaskDrawer();}
tdClose?.addEventListener('click',closeTaskDrawer);tdMask?.addEventListener('click',closeTaskDrawer);
document.addEventListener('keydown',e=>{if(e.key==='Escape'&&drawerTaskId&&!document.querySelector('dialog[open]'))closeTaskDrawer();});
document.querySelectorAll('.js-open-drawer').forEach(b=>b.addEventListener('click',e=>{e.stopPropagation();const c=b.closest('.kb-card');if(c)openTaskDrawer(c.dataset.id);}));
document.querySelectorAll('.js-open-parent').forEach(b=>b.addEventListener('click',e=>{e.stopPropagation();openTaskDrawer(b.dataset.parent);}));
document.querySelectorAll('.kb-card').forEach(c=>c.addEventListener('click',e=>{
 if(e.target.closest('button,input,select,textarea,summary,details,.kc-deliv,.kc-acts,.kc-quick'))return;
 const tl=e.target.closest('a.kc-title');if(tl){if(e.metaKey||e.ctrlKey||e.shiftKey||e.altKey||e.button!==0)return;e.preventDefault();openTaskDrawer(c.dataset.id);return;}
 if(e.target.closest('a'))return;openTaskDrawer(c.dataset.id);}));
try{const reopen=sessionStorage.getItem('whylog_open_drawer');if(reopen){sessionStorage.removeItem('whylog_open_drawer');if(WHY_TASKS[reopen])openTaskDrawer(reopen);}}catch(_){}
formTask?.addEventListener('submit',async e=>{
 e.preventDefault();
 try{const unit=document.getElementById('task-col').value,title=document.getElementById('task-title').value.trim(),
           parent=document.getElementById('task-parent').value.trim(),status=document.getElementById('task-status').value,
           content=document.getElementById('task-content').value.trim(),deliverables=collectDelivs(),note=document.getElementById('task-note').value.trim();
  if(taskMode==='add'){await api('/api/tasks',{title,unit,parent,status,content,deliverables});reloadKeepingDrawer(parent||drawerTaskId);}
  else{const body={title,unit,parent,status,content,deliverables};if(note)body.note=note;await api('/api/tasks/'+encodeURIComponent(taskId)+'/update',body);reloadKeepingDrawer();}
 }catch(err){document.getElementById('task-err').textContent=err.message;}});
document.querySelectorAll('.js-quick-act').forEach(b=>b.addEventListener('click',async e=>{
 e.stopPropagation();const c=b.closest('.kb-card');
 try{await api('/api/tasks/'+encodeURIComponent(c.dataset.id)+'/update',{status:b.dataset.act});reloadKeepingDrawer();}catch(err){alert(err.message);}}));
let dragCardId='',dragColKey='';
function clearDropMarks(){document.querySelectorAll('.kb-col').forEach(x=>x.classList.remove('drop-over','col-drop-left','col-drop-right'));}
document.querySelectorAll('.kb-card[draggable="true"]').forEach(c=>{
 c.addEventListener('dragstart',e=>{e.stopPropagation();dragCardId=c.dataset.id;dragColKey='';c.classList.add('is-dragging');e.dataTransfer.effectAllowed='move';e.dataTransfer.setData('text/plain',dragCardId);});
 c.addEventListener('dragend',()=>{dragCardId='';c.classList.remove('is-dragging');clearDropMarks();});});
document.querySelectorAll('.kb-col[data-kind="stage"] .kb-head[draggable="true"]').forEach(h=>{
 h.addEventListener('dragstart',e=>{if(e.target.closest('button')){e.preventDefault();return;}const col=h.closest('.kb-col');dragColKey=col.dataset.key;dragCardId='';col.classList.add('is-col-dragging');e.dataTransfer.effectAllowed='move';e.dataTransfer.setData('text/plain',dragColKey);});
 h.addEventListener('dragend',()=>{dragColKey='';document.querySelectorAll('.kb-col.is-col-dragging').forEach(x=>x.classList.remove('is-col-dragging'));clearDropMarks();});});
document.querySelectorAll('.kb-col').forEach(col=>{
 col.addEventListener('dragover',e=>{
  if(dragCardId){e.preventDefault();col.classList.add('drop-over');return;}
  if(dragColKey&&col.dataset.kind==='stage'&&col.dataset.key!==dragColKey){e.preventDefault();const r=col.getBoundingClientRect(),left=e.clientX<r.left+r.width/2;col.classList.toggle('col-drop-left',left);col.classList.toggle('col-drop-right',!left);}});
 col.addEventListener('dragleave',e=>{if(!col.contains(e.relatedTarget))col.classList.remove('drop-over','col-drop-left','col-drop-right');});
 col.addEventListener('drop',async e=>{
  e.preventDefault();const isLeft=col.classList.contains('col-drop-left');clearDropMarks();
  if(dragCardId){const tid=dragCardId;dragCardId='';const body=col.dataset.kind==='delivery'?{status:col.dataset.st}:(col.dataset.kind==='stage'?{unit:col.dataset.key}:{unit:'misc'});
   try{await api('/api/tasks/'+encodeURIComponent(tid)+'/update',body);location.reload();}catch(err){alert(err.message);}return;}
  if(dragColKey&&col.dataset.kind==='stage'&&col.dataset.key!==dragColKey){const src=dragColKey,dst=col.dataset.key;dragColKey='';
   const keys=[...document.querySelectorAll('.kb-col[data-kind="stage"]')].map(x=>x.dataset.key);const filtered=keys.filter(k=>k!==src);const di=filtered.indexOf(dst);if(di<0)return;
   filtered.splice(isLeft?di:di+1,0,src);if(filtered.join('\\n')===keys.join('\\n'))return;
   try{await api('/api/stages',{action:'reorder',keys:filtered});location.reload();}catch(err){alert(err.message);}}});});
</script>"""

def esc(v) -> str:
    return html.escape(str(v if v is not None else ""))

def _page(title: str, header: str, body: str, wrap_cls: str = "", footer: str = "") -> str:
    cls = f"wrap {wrap_cls}".strip()
    ft = footer or "Chain of Why · 本地看板 — 所有变更写入 config.json 与 chain.jsonl"
    link_fix = ("<script>if(location.protocol.startsWith('http'))"
                "document.querySelectorAll('a[data-rel]').forEach(a=>a.href='/files/'+a.dataset.rel);</script>")
    return (
        '<!DOCTYPE html>\n<html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{esc(title)} · chain-of-why</title><style>{CSS}</style></head>"
        f'<body><div class="{cls}"><header><div class="brand">Chain of Why · 探索决策日志</div>'
        f"{header}</header>{body}"
        f"<footer>{esc(ft)}</footer>"
        f"</div>{link_fix}</body></html>\n")

def task_page(task: dict, tasks: dict, stages: list | None = None) -> str:
    tid, st = task["id"], task["status"]
    mod_label = _module_label(task, stages or [])
    parent_html = ""
    if task.get("parent"):
        parent_html = (f' <span class="meta">父任务 <a href="{esc(task["parent"])}.html">{esc(task["parent"])}</a></span>'
                       if task["parent"] in tasks else f' <span class="meta">父任务 {esc(task["parent"])}</span>')
    header = (
        f'<h1>{esc(task["title"])}</h1>'
        f'<div class="kc-pills" style="margin-top:4px">'
        f'<span class="st-pill st-{st}" title="状态">{esc(STATUS_ZH.get(st, st))}</span>'
        f'<span class="kc-pill is-mod" title="所属模块">{esc(mod_label)}</span>'
        f'<span class="meta">{esc(tid)} · {esc(task["unit"])} · {esc(task["ts0"])} ~ {esc(task["ts1"])}{parent_html}</span></div>')
    parts: list[str] = []
    if (task.get("content") or "").strip():
        parts.append(f'<h2>内容</h2><div class="card" style="white-space:pre-line">{esc(task["content"])}</div>')
    delivs = _effective_deliverables(task)
    if delivs:
        parts.append(f'<h2>交付物链接</h2><div class="card"><div class="deliv-list">{"".join(_deliverable_link_html(d) for d in delivs)}</div></div>')
    children = sorted([sub for sub in tasks.values() if sub.get("parent") == tid], key=lambda x: (x["ts1"], x["id"]), reverse=True)
    if children:
        c_rows = [
            f'<div class="ev"><span class="st-pill st-{sub["status"]}">{esc(STATUS_SHORT_ZH.get(sub["status"], sub["status"]))}</span> '
            f'<a href="{esc(sub["id"])}.html"><b>{esc(sub["title"])}</b></a> '
            f'<span class="meta">{esc(sub["id"])} · {esc(sub["unit"])}</span></div>'
            for sub in children
        ]
        parts.append(f'<h2>衍生子卡（{len(children)}）</h2><div class="card">{"".join(c_rows)}</div>')
    parts.append('<h2>契约</h2><div class="grid">' + "".join(
        f'<div class="card"><div class="meta">{zh}</div><div>{esc(task["contract"].get(k) or "—")}</div></div>'
        for zh, k in (("目的", "purpose"), ("输入", "input"), ("动作", "action"), ("输出", "output"))
    ) + "</div>")

    kids = causal_children(task, tasks)
    if kids:
        parts.append('<h2>因果树</h2><ul class="tree">' + "".join(kids) + "</ul>")

    decs = [e for e in task["events"] if e["type"] == "decision"]
    if decs:
        superseded = {d.get("supersedes") for d in decs if d.get("supersedes")}
        blocks = []
        for e in decs:
            sup = " sup" if e["ts"] in superseded else ""
            note = (f' <span class="meta">（已被 {esc(e["supersedes"])} 修正）</span>'
                    if e.get("supersedes") else "")
            pp = f'<div class="panel p-paper"><b>论文线</b>：{esc(e.get("paper_line") or "未区分")}</div>'
            ss = f'<div class="panel p-sys"><b>系统线</b>：{esc(e.get("system_line") or "未区分")}</div>'
            blocks.append(f'<div class="card{sup}"><div class="meta">{esc(e["ts"])} · {esc(e["by"])}'
                          f' · 选 <b>{esc(e["chosen"])}</b>{note}</div>'
                          f"<p>{esc(e['rationale'])}</p><div class=\"duo\">{pp}{ss}</div></div>")
        parts.append("<h2>裁决</h2>" + "".join(blocks))

    imps = [e for e in task["events"] if e["type"] == "impact"]
    if imps:
        parts.append("<h2>影响面</h2>" + "".join(
            f'<div class="ev"><span class="meta">{esc(e["ts"])}</span> · {esc(e["text"])}</div>'
            for e in imps))

    links = [e for e in task["events"] if e["type"] == "link"]
    inb = [(x["id"], e.get("why", "")) for x in tasks.values() for e in x["events"]
           if e["type"] == "link" and e.get("to") == tid]
    if links or inb:
        rows = []
        for e in links:
            a = (f'<a href="{esc(e["to"])}.html">{esc(e["to"])}</a>'
                 if e["to"] in tasks else esc(e["to"]))
            rows.append(f'<div class="ev"><span class="meta">{esc(e["ts"])}</span> → {a} · {esc(e["why"])}</div>')
        for src, why in inb:
            rows.append(f'<div class="ev"><span class="meta">↩</span> '
                        f'<a href="{esc(src)}.html">{esc(src)}</a> · {esc(why)}</div>')
        parts.append("<h2>衔接</h2>" + "".join(rows))

    notes = [e for e in task["events"] if e["type"] == "note"]
    if notes:
        rows = []
        for e in notes:
            cls = "note-h" if e.get("by") == "human" else "note-a"
            rows.append(f'<div class="card {cls}"><span class="meta">{esc(e["ts"])} · {esc(e["by"])}</span>'
                        f"<div>{esc(e['text'])}</div></div>")
        parts.append("<h2>批注</h2>" + "".join(rows))

    return _page(f"{tid} {task['title']}", header, "".join(parts))

# Tool config (stage taxonomy) lives in configs/tasklog/config.json -- mechanical render
# parameters only. Project goal is project CONTENT, not tool config: it is referenced, never
# copied -- load_goal() extracts the first paragraph under "## 项目概况" in AGENTS.md.
def config_file(repo_root: Path) -> Path:
    return repo_root / "configs" / "tasklog" / "config.json"


def load_stages(repo_root: Path) -> list[tuple[str, str, str]]:
    fp = config_file(repo_root)
    if not fp.exists():
        return []
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
        return [(str(r[0]), str(r[1]), str(r[2]) if len(r) > 2 else "")
                for r in data.get("stages", [])]
    except (json.JSONDecodeError, OSError):
        return []


def save_stages(repo_root: Path, stages: list[tuple[str, str, str]]) -> None:
    seen: set[str] = set()
    rows: list[list[str]] = []
    for k, lbl, q in stages:
        k, lbl, q = k.strip(), lbl.strip(), q.strip()
        if not k or not lbl:
            raise ValueError("模块键名与名称不能为空")
        if k in seen:
            raise ValueError(f"模块键名重复：{k}")
        seen.add(k)
        rows.append([k, lbl, q] if q else [k, lbl])
    fp = config_file(repo_root)
    data: dict = {}
    if fp.exists():
        try:
            loaded = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (json.JSONDecodeError, OSError) as e:
            raise ValueError(f"配置文件无法解析：{e}")
    data["stages"] = rows
    fp.parent.mkdir(parents=True, exist_ok=True)
    tmp = fp.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(fp)


def _auto_stage_key(label: str, existing: set[str]) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
    n = len(existing)
    cand = f"{n}-{slug}" if slug else f"m-{n}"
    while cand in existing:
        n += 1
        cand = f"{n}-{slug}" if slug else f"m-{n}"
    return cand


def mutate_stages(root: Path, action: str, payload: dict) -> list[tuple[str, str, str]]:
    repo = _repo_for(root)
    stages = load_stages(repo)
    if not stages:
        tasks = build_tasks(load_events(root))
        stages = [(c["key"], c["label"], c["question"])
                  for c in board_columns(tasks, []) if c["kind"] == "stage"]
    if action == "add":
        label = str(payload.get("label") or "").strip()
        question = str(payload.get("question") or "").strip()
        if not label:
            raise ValueError("模块名称不能为空")
        existing = {s[0] for s in stages}
        key = str(payload.get("key") or "").strip() or _auto_stage_key(label, existing)
        if key in existing:
            raise ValueError(f"模块键名已存在：{key}")
        stages.append((key, label, question))
    elif action == "update":
        key = str(payload.get("key") or "").strip()
        label = str(payload.get("label") or "").strip()
        question = str(payload.get("question") or "").strip()
        if not key or not label:
            raise ValueError("模块键名与名称不能为空")
        for i, (k, _, _) in enumerate(stages):
            if k == key:
                stages[i] = (k, label, question)
                break
        else:
            raise ValueError(f"未找到模块：{key}")
    elif action == "delete":
        key = str(payload.get("key") or "").strip()
        new_stages = [s for s in stages if s[0] != key]
        if len(new_stages) == len(stages):
            raise ValueError(f"未找到模块：{key}")
        stages = new_stages
    elif action == "reorder":
        raw_keys = payload.get("keys")
        if not isinstance(raw_keys, list):
            raise ValueError("keys 必须是模块键名列表")
        keys = [str(k).strip() for k in raw_keys]
        by_key = {s[0]: s for s in stages}
        if len(keys) != len(stages) or set(keys) != set(by_key):
            raise ValueError("模块顺序列表与现有模块不匹配")
        stages = [by_key[k] for k in keys]
    else:
        raise ValueError(f"未知模块操作：{action}")
    save_stages(repo, stages)
    render_views(root)
    return stages

def load_goal(repo_root: Path) -> str:
    fp = repo_root / "AGENTS.md"
    try:
        lines = fp.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    try:
        i = next(k for k, ln in enumerate(lines) if ln.strip() == "## 项目概况")
    except StopIteration:
        return ""
    para: list[str] = []
    for ln in lines[i + 1:]:
        s = ln.strip()
        if s.startswith("#"):
            break
        if not s:
            if para:
                break
            continue
        para.append(s)
    return " ".join(para).replace("**", "").rstrip("：:")

def load_wordlists(repo_root: Path) -> dict:
    fp = repo_root / "configs" / "tasklog" / "config.json"
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
        return data.get("wordlists", {})
    except (json.JSONDecodeError, OSError):
        return {}

def check_gates(ev: dict, wordlists: dict, raw: bool, user_approved: bool = False) -> None:
    """Entry gates on the single write chokepoint: reject trivial-change events
    (bypass with --raw), reject unattested agent decisions (rulings belong to
    the human), and warn on jargon (discipline: plain words first)."""
    text = " ".join(str(v) for k, v in ev.items()
                    if k in ("title", "purpose", "content", "text", "rationale", "note") and v)
    if not raw:
        if ev["type"] == "decision" and ev.get("by") != "human" and not user_approved:
            raise SystemExit("[why] 裁决权在用户：agent 记 decision 须 --user-approved"
                             "（见证用户已在对话中明确拍板）；模型自拟结论请记 finding/note，勿定案")
        trivial = wordlists.get("trivial", [])
        if trivial and not any(w in text for w in NUDGE_WORDS):
            hits = [w for w in trivial if w in text]
            if hits:
                raise SystemExit("[why] 疑似无信息价值改动（命中平凡词：" + "、".join(hits) +
                                 "）——纯排版/视觉微调不入账；确有裁决请改写文案体现决策，或加 --raw 显式放行")
    jargon = wordlists.get("jargon", {})
    hits = [w for w in jargon if w in text]
    if hits:
        tips = "；".join(f"{w}→{jargon[w]}" for w in hits[:3])
        print(f"[why] ⚠ 白话提醒（先说人话，专名放句尾括号）：{tips}")

def event_preview(e: dict) -> str:
    if e["type"] == "decision":
        return f'{e.get("chosen", "")} — {e.get("rationale", "")}'
    if e["type"] == "status":
        st = str(e.get("state", ""))
        p = STATUS_ZH.get(st, st)
        return f'{p}（{e["note"]}）' if e.get("note") else p
    if e["type"] == "option":
        return f'{e.get("option_id", "")} · {e.get("text", "")}'
    if e["type"] == "link":
        return f'→ {e.get("to", "")} · {e.get("why", "")}'
    if e["type"] == "task.update":
        parts = []
        for k in ("title", "unit", "parent", "tier", "purpose", "content"):
            if k in e and e[k] is not None:
                parts.append(f"{k}={e[k]}")
        if "deliverables" in e and e["deliverables"] is not None:
            parts.append(f"deliverables={len(e['deliverables'])}")
        return "，".join(parts)
    return str(e.get("text") or e.get("title") or e.get("why") or "")

def _node(e: dict, inner: str = "", tasks: dict | None = None) -> str:
    p = event_preview(e)
    tag = (KIND_ZH.get(e.get("kind"), ROLE_ZH["finding"]) if e["type"] == "finding"
           else ROLE_ZH.get(e["type"], e["type"]))
    role = e["type"].split(".")[0]
    kcls = f" k-{e['kind']}" if e["type"] == "finding" and e.get("kind") else ""
    short_ts = e["ts"][5:].replace("T", " ")      # 10-19 09:34 (full ts in title attr)
    if e["type"] == "link" and tasks and e.get("to") in tasks:
        text = f'<a href="{esc(e["to"])}.html">→ {esc(e["to"])}</a> · {esc(e.get("why", ""))}'
    else:
        text = esc(p[:100] + ("…" if len(p) > 100 else ""))
    row = (f'<span class="tag t-{role}{kcls}">{tag}</span>'
           f'<span class="ts" title="{esc(e["ts"])}">{esc(short_ts)}</span>'
           f'<span class="tx" title="{esc(p)}">{text}</span>'
           + (f'<span class="evd" title="{esc(e["evidence"])}">{esc(e["evidence"])}</span>'
              if e.get("evidence") else ""))
    if inner:  # nodes with children are collapsible
        return f'<li class="n-{role}"><details open><summary class="row">{row}</summary>{inner}</details></li>'
    return f'<li class="n-{role}"><div class="row">{row}</div></li>'

def _options_node(opts: list[dict]) -> list[str]:
    """Render options: collapse >=2 siblings into one folded 方案（N 个备选） node."""
    if len(opts) >= 2:
        inner = f'<ul class="tree">{"".join(_node(o) for o in opts)}</ul>'
        return [f'<li class="n-option"><details><summary class="row">'
                f'<span class="tag t-option">方案</span>'
                f'<span class="tx ts-meta">{len(opts)} 个备选</span></summary>{inner}</details></li>']
    return [_node(o) for o in opts]

def causal_children(t: dict, tasks: dict) -> list[str]:
    """Causal chain. Single-problem task: everything hangs under the problem node
    (问题 -> 原因s -> 方案s -> 裁决 -> 状态 -> 衔接/批注). Multi-problem: options/
    decision/status stay at task level (task-wide convergence)."""
    problems: list[list] = []   # [obs, [findings...]] -- findings hang under the latest obs
    orphans: list[dict] = []    # findings that arrived before any obs
    opts_by_ref: dict[str, list] = {}  # option.ref (finding ts) -> options addressing that cause
    root_opts: list[dict] = []         # options without ref (address the task as a whole)
    for e in t["events"]:
        if e["type"] == "obs":
            problems.append([e, []])
        elif e["type"] == "finding":
            (problems[-1][1] if problems else orphans).append(e)
        elif e["type"] == "option":
            (opts_by_ref.setdefault(e["ref"], []) if e.get("ref") else root_opts).append(e)
    tail = _options_node(root_opts)
    cur = current_decision(t)
    if cur:
        tail.append(_node(cur))
    last_status = next((e for e in reversed(t["events"]) if e["type"] == "status"), None)
    if last_status:
        tail.append(_node(last_status))
    tail += [_node(e, tasks=tasks) for e in t["events"] if e["type"] == "link"]
    tail += [_node(e) for e in t["events"] if e["type"] == "note"]
    tail += [task_node(sub, tasks) for sub in tasks.values() if sub.get("parent") == t["id"]]
    single = len(problems) == 1
    children = [_node(e) for e in orphans]
    for obs, causes in problems:
        cause_lis = []
        for c in causes:
            subs = _options_node(opts_by_ref.get(c["ts"], []))
            sub = f'<ul class="tree">{"".join(subs)}</ul>' if subs else ""
            cause_lis.append(_node(c, sub))
        inner_lis = cause_lis + (tail if single else [])
        inner = f'<ul class="tree">{"".join(inner_lis)}</ul>' if inner_lis else ""
        children.append(_node(obs, inner))
    if not single:
        children += tail
    if not children:  # young task, no obs/option yet: fall back to contract purpose
        pur = t["contract"].get("purpose")
        if pur:
            children.append(f'<li class="n-task"><div class="row"><span class="tag t-task">目的</span>'
                            f'<span class="tx">{esc(pur[:100] + ("…" if len(pur) > 100 else ""))}</span></div></li>')
    return children

def task_node(t: dict, tasks: dict) -> str:
    inb = sum(1 for x in tasks.values() for e in x["events"]
              if e["type"] == "link" and e.get("to") == t["id"])
    inb_html = f'<span class="ts-meta" title="被其他任务衔接">↩{inb}</span>' if inb else ""
    summary = (f'<summary class="row trow"><span class="tag t-task">任务</span>'
               f'<a class="tx" href="{esc(t["id"])}.html">{esc(t["title"])}</a>'
               f'<span class="ts-meta">{esc(t["id"])} · {esc(t["unit"])}</span>{inb_html}'
               f'<span class="chip c-{t["status"]}">{STATUS_ZH.get(t["status"], t["status"])}</span></summary>')
    kids = causal_children(t, tasks)
    body = f'<ul class="tree">{"".join(kids)}</ul>' if kids else ""
    return f"<li><details>{summary}{body}</details></li>"

def index_page(tasks: dict, stages: list, goal: str = "") -> str:
    all_tasks = list(tasks.values())
    counts = {s: sum(1 for t in all_tasks if t["status"] == s) for s in STATUSES}
    chips = "".join(
        f'<button class="s-count" type="button" data-st="{s}" title="点击只看「{STATUS_ZH[s]}」">'
        f'<i class="sdot" style="background:{STATUS_DOT[s]}"></i>{STATUS_ZH[s]} {counts[s]}</button>'
        for s in STATUSES)
    header = "<h1>任务看板</h1>"
    if goal:
        header += f'<div class="goal">{esc(goal)}</div>'
    header += f'<div class="s-counts">{chips}</div>'
    body = (bar_html(counts=counts) + kanban_board(tasks, stages) + status_board_html()
            + _task_drawer_html(tasks, stages) + _edit_dialogs_html(stages) + SCRIPT)
    return _page("index", header, body, wrap_cls="board-page")

def _repo_for(root: Path) -> Path:
    parent = root.parent
    if (parent / "configs" / "tasklog" / "config.json").exists() or (parent / "AGENTS.md").exists():
        return parent
    if root.name == ".whylog":
        return parent
    if root.resolve().is_relative_to(REPO_ROOT.resolve()):
        return REPO_ROOT
    return parent


def tasks_snapshot_file(root: Path) -> Path:
    return root / "tasks.json"


def render_tasks_snapshot_json(tasks: dict, stages: list) -> str:
    status_rank = {k: i for i, k in enumerate(STATUSES)}
    children_map: dict[str, list[dict]] = {}
    for t in tasks.values():
        par = t.get("parent")
        if par and par in tasks and par != t["id"]:
            children_map.setdefault(par, []).append(t)
    for kids in children_map.values():
        kids.sort(key=lambda x: (x["ts1"], x["id"]), reverse=True)
    ordered = sorted(tasks.values(), key=lambda t: (status_rank.get(t["status"], len(STATUSES)),))
    by_status_list: list[dict] = []
    for st in STATUSES:
        grp = [t for t in ordered if t["status"] == st]
        grp.sort(key=lambda x: (x["ts1"], x["id"]), reverse=True)
        by_status_list.extend(grp)
    items = []
    for t in by_status_list:
        tid = t["id"]
        decs = [e for e in t["events"] if e["type"] == "decision"]
        superseded = {d.get("supersedes") for d in decs if d.get("supersedes")}
        active_decs = [{k: d[k] for k in ("ts", "chosen", "rationale", "paper_line", "system_line") if d.get(k) or k in ("ts", "chosen", "rationale")}
                       for d in decs if d["ts"] not in superseded]
        items.append({
            "id": tid, "title": t["title"], "status": t["status"], "unit": t["unit"],
            "module": _module_label(t, stages), "parent": t.get("parent"),
            "children": [{"id": s["id"], "title": s["title"], "status": s["status"]} for s in children_map.get(tid, [])],
            "content": _effective_content_text(t), "deliverables": _effective_deliverables(t),
            "decisions": active_decs, "ts0": t["ts0"], "ts1": t["ts1"],
        })
    all_t = list(tasks.values())
    payload = {
        "schema_version": 3, "generated_from": "chain.jsonl",
        "generated_at": max((t["ts1"] for t in all_t), default=""),
        "policy": {"todo": "计划要做，尚未完成", "done": "已完成"},
        "counts": {"total": len(tasks), "by_status": {s: sum(1 for t in all_t if t["status"] == s) for s in STATUSES}},
        "stages": [{"key": str(r[0]), "label": str(r[1]), "question": str(r[2]) if len(r) > 2 else ""} for r in stages],
        "tasks": items,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"

def render_views(root: Path) -> list[Path]:
    view = root / "view"
    view.mkdir(parents=True, exist_ok=True)
    events = load_events(root)
    tasks = build_tasks(events)
    repo = _repo_for(root)
    stages = load_stages(repo)
    written = []
    for tid, task in tasks.items():
        fp = view / f"{tid}.html"
        fp.write_text(task_page(task, tasks, stages=stages), encoding="utf-8")
        written.append(fp)
    fp = view / "index.html"
    fp.write_text(index_page(tasks, stages, load_goal(repo)), encoding="utf-8")
    written.append(fp)
    sfp = tasks_snapshot_file(root)
    sfp.write_text(render_tasks_snapshot_json(tasks, stages), encoding="utf-8")
    written.append(sfp)
    return written

# ---------------------------------------------------------------- CLI

def build_add_parser(add: argparse.ArgumentParser) -> None:
    at = add.add_subparsers(dest="etype", required=True, metavar="etype")

    def with_by(s):
        s.add_argument("--by", default="claude-code",
                       help="who wrote this event: human | claude-code | codex ...")
        s.add_argument("--ts", help="override timestamp for backfill, e.g. 2026-10-17T21:00")
        s.add_argument("--raw", action="store_true", help="bypass the trivial-change gate (explicit override)")
        return s

    def with_task(s):
        s.add_argument("--task", required=True, help="task id, or @last for the newest task")
        return s

    s = at.add_parser("task")
    s.add_argument("--title", required=True)
    s.add_argument("--unit", required=True)
    for k in ("parent", "purpose", "input", "action", "output", "content"):
        s.add_argument(f"--{k.replace('_', '-')}")
    s.add_argument("--state", choices=STATUSES, default=None,
                   help="status: todo(默认·待做) | done(已完成)")
    s.add_argument("--deliverable", action="append", dest="deliverables",
                   help="交付物链接，格式：名称|路径或URL 或直接填路径/URL，可重复")
    with_by(s)

    s = at.add_parser("update")
    with_task(s)
    s.add_argument("--title")
    s.add_argument("--unit")
    s.add_argument("--parent", help="父任务 ID（留空字符串清除）")
    s.add_argument("--purpose")
    s.add_argument("--input")
    s.add_argument("--action")
    s.add_argument("--output")
    s.add_argument("--content")
    s.add_argument("--deliverable", action="append", dest="deliverables",
                   help="交付物链接，格式：名称|路径或URL 或直接填路径/URL，可重复（替换原列表）")
    s.add_argument("--clear-deliverables", action="store_true", dest="clear_deliverables",
                   help="清空交付物列表")

    with_by(s)

    for name in ("obs", "finding"):
        s = at.add_parser(name)
        with_task(s)
        s.add_argument("--text", required=True)
        s.add_argument("--evidence")
        if name == "finding":
            s.add_argument("--kind", required=True, choices=("survey", "cause", "trial"),
                           help="survey=调研(外部考察) cause=原因(内部诊断) trial=实证(实验测量)")
        with_by(s)

    s = at.add_parser("option")
    with_task(s)
    s.add_argument("--opt-id", required=True, dest="option_id", help="short label like A/B/C")
    s.add_argument("--text", required=True)
    s.add_argument("--effect")
    s.add_argument("--cost")
    s.add_argument("--ref", help="ts of the finding this option addresses (tree attachment)")
    with_by(s)

    s = at.add_parser("decision")
    with_task(s)
    s.add_argument("--chosen", required=True)
    s.add_argument("--rationale", required=True)
    s.add_argument("--paper-line")
    s.add_argument("--system-line")
    s.add_argument("--supersedes", help="ts of the decision event this one replaces")
    s.add_argument("--user-approved", action="store_true", dest="user_approved",
                   help="attest the user explicitly approved this choice in conversation "
                        "(agents record decisions; they never make them)")
    with_by(s)

    s = at.add_parser("impact")
    with_task(s)
    s.add_argument("--text", required=True)
    with_by(s)

    s = at.add_parser("link")
    with_task(s)
    s.add_argument("--to", required=True)
    s.add_argument("--why", required=True)
    with_by(s)

    s = at.add_parser("status")
    with_task(s)
    s.add_argument("--state", required=True, choices=STATUSES)
    s.add_argument("--note")
    s.add_argument("--method-doc", help="doc anchor, e.g. docs/2-resilience/x.md#sec")
    with_by(s)

    s = at.add_parser("note")
    with_task(s)
    s.add_argument("--text", required=True)
    with_by(s)

PAYLOAD_KEYS = {
    "update": ("title", "unit", "parent", "purpose", "input", "action", "output", "content"),
    "obs": ("text", "evidence"),
    "finding": ("text", "evidence", "kind"),
    "option": ("option_id", "text", "effect", "cost", "ref"),
    "decision": ("chosen", "rationale", "paper_line", "system_line", "supersedes"),
    "impact": ("text",),
    "link": ("to", "why"),
    "status": ("state", "note", "method_doc"),
    "note": ("text",),
}

def run_add(root: Path, args: argparse.Namespace) -> None:
    lock = _acquire_add_lock(root)
    try:
        _run_add_locked(root, args)
    finally:
        lock.unlink(missing_ok=True)

def _run_add_locked(root: Path, args: argparse.Namespace) -> None:
    events = load_events(root)
    known = {e["task"] for e in events if e["type"] == "task.new"}
    ts = norm_ts(getattr(args, "ts", None))
    if args.etype == "task":
        task_id = next_task_id(root, ts)
        ev = {"ts": ts, "by": args.by, "task": task_id, "type": "task.new",
              "title": args.title, "unit": args.unit}
        for k in ("parent", "purpose", "input", "action", "output", "content"):
            v = getattr(args, k, None)
            if v:
                ev[k] = v
        if ev.get("parent") and ev["parent"] not in known:
            raise SystemExit(f"[why] invalid --parent {ev['parent']!r} (unknown task id)")
        raw_delivs = getattr(args, "deliverables", None)
        if raw_delivs:
            ev["deliverables"] = [_parse_deliverable(d) for d in raw_delivs]
    else:
        task_id = resolve_task_ref(root, args.task)
        if task_id not in known:
            raise SystemExit(f"[why] unknown task {task_id}")
        ev_type = "task.update" if args.etype == "update" else args.etype
        ev = {"ts": ts, "by": args.by, "task": task_id, "type": ev_type}
        for k in PAYLOAD_KEYS[args.etype]:
            v = getattr(args, k, None)
            if v is not None and (v != "" or (args.etype == "update" and k in ("unit", "parent", "purpose", "input", "action", "output", "content"))):
                ev[k] = v
        if args.etype == "update" and "parent" in ev and ev["parent"]:
            if ev["parent"] == task_id or ev["parent"] not in known:
                raise SystemExit(f"[why] invalid --parent {ev['parent']!r} (must be another existing task id)")
        if args.etype == "update":
            if getattr(args, "clear_deliverables", False):
                ev["deliverables"] = []
            elif getattr(args, "deliverables", None):
                ev["deliverables"] = [_parse_deliverable(d) for d in args.deliverables]
        if args.etype == "link" and ev["to"] not in known:
            raise SystemExit(f"[why] link target {ev['to']} does not exist")
        if args.etype == "decision":
            allowed = existing_options(events, task_id) | {"none"}
            if ev["chosen"] not in allowed:
                raise SystemExit(f"[why] --chosen must be an existing option id "
                                 f"{sorted(allowed)} (or 'none')")
    repo = _repo_for(root)
    check_gates(ev, load_wordlists(repo), getattr(args, "raw", False),
                getattr(args, "user_approved", False))
    init_st = getattr(args, "state", None) or DEFAULT_STATUS
    if args.etype == "task" and init_st != DEFAULT_STATUS:
        sev = {"ts": ts, "by": args.by, "task": task_id, "type": "status", "state": init_st}
        append_event(root, ev)
        append_event(root, sev)
    else:
        append_event(root, ev)
    render_views(root)
    inner_git_commit(root, f"{ev['type']} {task_id}")
    _update_runlog_marker(repo, root)
    title = ev.get("title") or next((e.get("title", "") for e in events
                                     if e["type"] == "task.new" and e["task"] == task_id), "")
    print(f"[why] + {ev['ts']} {ev['type']} -> {task_id} · {title} (views regenerated)")

def run_render(root: Path, args: argparse.Namespace) -> None:
    written = render_views(root)
    print(f"[why] rendered {len(written)} views under {root / 'view'}")
    if args.open:
        run_serve(root, argparse.Namespace(host="127.0.0.1", port=8765, open=True))


# ---------------------------------------------------------------- stage CLI

def build_stage_parser(sp: argparse.ArgumentParser) -> None:
    ss = sp.add_subparsers(dest="saction", required=True, metavar="action")
    ss.add_parser("ls", help="list configured modules")
    a = ss.add_parser("add", help="add a module column")
    a.add_argument("--label", required=True)
    a.add_argument("--key", default="")
    a.add_argument("--question", default="")
    u = ss.add_parser("update", help="rename a module or update its charter question")
    u.add_argument("--key", required=True)
    u.add_argument("--label", required=True)
    u.add_argument("--question", default="")
    d = ss.add_parser("rm", help="delete a module column (tasks fall back to 未分组)")
    d.add_argument("--key", required=True)
    r = ss.add_parser("reorder", help="reorder module columns by comma-separated keys")
    r.add_argument("--keys", required=True, help="comma-separated module keys in target order")


def run_stage(root: Path, args: argparse.Namespace) -> None:
    repo = _repo_for(root)
    if args.saction == "ls":
        stages = load_stages(repo)
        if not stages:
            print("[why] no configured stages (zero-config mode)")
            return
        for i, (k, lbl, q) in enumerate(stages, 1):
            suffix = f"  — {q}" if q else ""
            print(f"{i}. {lbl} ({k}){suffix}")
        return
    action = "delete" if args.saction == "rm" else args.saction
    payload = {k: getattr(args, k) for k in ("key", "label", "question") if hasattr(args, k)}
    if action == "reorder":
        payload["keys"] = [k.strip() for k in args.keys.split(",") if k.strip()]
    try:
        stages = mutate_stages(root, action, payload)
    except ValueError as e:
        raise SystemExit(f"[why] {e}")
    print(f"[why] stage {action} ok ({len(stages)} modules, views regenerated)")


# ---------------------------------------------------------------- local Kanban server

def create_server(root: Path, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:  # quiet stdout/stderr in tests
            pass

        def _send_bytes(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, code: int, obj: dict) -> None:
            self._send_bytes(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                             "application/json; charset=utf-8")

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("请求体必须是 JSON 对象")
            return data

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            qs = parse_qs(parsed.query)
            repo = _repo_for(root)
            if path.startswith("/files/"):
                rel = path[len("/files/"):]
                target = (repo / rel).resolve()
                if not target.is_relative_to(repo.resolve()):
                    self._send_bytes(403, b"Forbidden", "text/plain; charset=utf-8")
                    return
                if not target.is_file():
                    self._send_bytes(404, b"Not Found", "text/plain; charset=utf-8")
                    return
                ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                if ctype.startswith("text/") or ctype == "application/json":
                    ctype += "; charset=utf-8"
                self._send_bytes(200, target.read_bytes(), ctype)
                return
            if path == "/api/tasks":
                try:
                    def _qflag(name: str, default: bool = False) -> bool:
                        v = (qs.get(name) or [""])[0].strip().lower()
                        if not v:
                            return default
                        return v in ("1", "true", "yes", "on")
                    items = list_tasks(root, status=(qs.get("status") or [None])[0], unit=(qs.get("unit") or [None])[0])
                    self._send_json(200, {"ok": True, "tasks": items})
                except ValueError as e:
                    self._send_json(400, {"error": str(e)})
                return
            m_get = re.fullmatch(r"/api/tasks/([^/]+)", path)
            if m_get:
                try:
                    detail = get_task_detail(root, m_get.group(1))
                    self._send_json(200, {"ok": True, "task": detail})
                except ValueError as e:
                    self._send_json(404, {"error": str(e)})
                return
            tasks = build_tasks(load_events(root))
            stages = load_stages(repo)
            if path in ("/", "/index.html"):
                html_str = index_page(tasks, stages, load_goal(repo))
                self._send_bytes(200, html_str.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path.endswith(".html") and "/" not in path[1:]:
                tid = path[1:-5]
                if tid in tasks:
                    self._send_bytes(200, task_page(tasks[tid], tasks, stages=stages).encode("utf-8"),
                                     "text/html; charset=utf-8")
                    return
            self._send_bytes(404, b"Not Found", "text/plain; charset=utf-8")

        def do_POST(self) -> None:
            path = unquote(urlparse(self.path).path)
            try:
                body = self._read_json()
                if path == "/api/stages":
                    action = str(body.get("action") or "")
                    stages = mutate_stages(root, action, body)
                    self._send_json(200, {"ok": True, "stages": [list(s) for s in stages]})
                    return
                if path == "/api/tasks":
                    tid = _api_create_task(root, body)
                    self._send_json(200, {"ok": True, "id": tid})
                    return
                if path == "/api/tasks/batch":
                    task_ids = body.get("task_ids")
                    if not isinstance(task_ids, list) or not task_ids:
                        raise ValueError("task_ids 必须是非空列表")
                    updated = batch_update_tasks(root, task_ids, status=body.get("status"), note=str(body.get("note") or ""), by="human")
                    self._send_json(200, {"ok": True, "updated_ids": updated})
                    return
                m = re.fullmatch(r"/api/tasks/([^/]+)/update", path)
                if m:
                    _api_update_task(root, m.group(1), body)
                    self._send_json(200, {"ok": True})
                    return
                self._send_json(404, {"error": "unknown endpoint"})
            except (ValueError, json.JSONDecodeError) as e:
                self._send_json(400, {"error": str(e)})
            except SystemExit as e:
                self._send_json(400, {"error": str(e)})

    class _Server(ThreadingHTTPServer):
        allow_reuse_address = True

    return _Server((host, port), _Handler)


def _api_create_task(root: Path, body: dict) -> str:
    title = str(body.get("title") or "").strip()
    if not title:
        raise ValueError("标题不能为空")
    unit = str(body.get("unit") if body.get("unit") is not None else "misc").strip() or "misc"
    status = _norm_status(str(body.get("status") or DEFAULT_STATUS).strip())
    by = str(body.get("by") or "human").strip() or "human"
    parent = str(body.get("parent") or "").strip()
    contract = {ck: str(body.get(ck) or "").strip() for ck in ("purpose", "input", "action", "output")}
    content = str(body.get("content") or "").strip()
    delivs = [_parse_deliverable(d) for d in (body.get("deliverables") or [])]
    lock = _acquire_add_lock(root)
    try:
        if parent:
            known = {e["task"] for e in load_events(root) if e["type"] == "task.new"}
            if parent not in known:
                raise ValueError(f"未知父任务：{parent}")
        ts = now_ts()
        task_id = next_task_id(root, ts)
        ev = {"ts": ts, "by": by, "task": task_id, "type": "task.new", "title": title, "unit": unit}
        if parent:
            ev["parent"] = parent
        for ck, val in contract.items():
            if val:
                ev[ck] = val
        if content:
            ev["content"] = content
        if delivs:
            ev["deliverables"] = delivs
        append_event(root, ev)
        if status != DEFAULT_STATUS:
            append_event(root, {"ts": ts, "by": by, "task": task_id, "type": "status", "state": status})
        render_views(root)
        inner_git_commit(root, f"task.new {task_id}")
        return task_id
    finally:
        lock.unlink(missing_ok=True)


def _api_update_task(root: Path, task_id: str, body: dict) -> None:
    contract = {ck: body[ck] for ck in ("purpose", "input", "action", "output") if ck in body and body[ck] is not None}
    update_task(
        root, task_id,
        status=body.get("status"),
        title=body.get("title") if "title" in body else None,
        unit=body.get("unit") if "unit" in body else None,
        parent=body.get("parent") if "parent" in body else None,
        content=body.get("content") if "content" in body else None,
        deliverables=body.get("deliverables") if "deliverables" in body else None,
        contract=contract or None,
        note=str(body.get("note") or ""),
        by="human",
    )

def run_serve(root: Path, args: argparse.Namespace) -> None:
    try:
        srv = create_server(root, args.host, args.port)
    except OSError:
        if args.port == 0:
            raise
        srv = create_server(root, args.host, 0)
    host, port = srv.server_address[:2]
    url = f"http://{host}:{port}/"
    print(f"[why] listening on {url} (Ctrl-C to stop)", flush=True)
    if args.open and sys.platform == "darwin":
        subprocess.run(["open", url])
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[why] server stopped")
    finally:
        srv.server_close()

# ------------- borrowed from .remember: locks / position pointer / nudge (mechanical only)

RUNLOG_DRIFT_LINES = 20
NUDGE_WORDS = ("裁决", "敲定", "选定", "定稿", "否决", "判死", "采纳", "最终选择")
NUDGE_FRESH_S = 30 * 60

def _acquire_add_lock(root: Path) -> Path:
    """Atomic noclobber lock guarding append+render+commit; a dead holder is taken over."""
    lock = root / "tmp" / "add.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        holder = lock.read_text().strip()
        try:
            pid = int(holder)
        except ValueError:
            pid = 0
        if pid:
            try:
                os.kill(pid, 0)
                raise SystemExit(f"[why] another add is running (pid {pid}); retry in a moment")
            except ProcessLookupError:
                pass  # holder died: take over
        lock.unlink(missing_ok=True)
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    return lock

def runlog_lines(repo_root: Path) -> dict[str, int]:
    out: dict[str, int] = {}
    docs = repo_root / "docs"
    if not docs.is_dir():
        return out
    for fp in docs.rglob("RUNLOG.md"):
        try:
            out[str(fp.relative_to(repo_root))] = len(fp.read_text(encoding="utf-8").splitlines())
        except OSError:
            continue
    return out

def _update_runlog_marker(repo_root: Path, root: Path) -> None:
    """Position pointer (last-save.json pattern): RUNLOG line counts as of the last add."""
    mp = root / "tmp" / "runlog-marker.json"
    mp.parent.mkdir(parents=True, exist_ok=True)
    mp.write_text(json.dumps({"lines": runlog_lines(repo_root)}, ensure_ascii=False), encoding="utf-8")

def _runlog_drift(repo_root: Path, root: Path) -> list[str]:
    mp = root / "tmp" / "runlog-marker.json"
    if not mp.exists():
        _update_runlog_marker(repo_root, root)  # seed silently on first run
        return []
    try:
        marker = json.loads(mp.read_text(encoding="utf-8"))["lines"]
    except (json.JSONDecodeError, OSError, KeyError):
        return []
    msgs = []
    for path, now_lines in runlog_lines(repo_root).items():
        drift = now_lines - int(marker.get(path, now_lines))
        if drift >= RUNLOG_DRIFT_LINES:
            msgs.append(f"- RUNLOG 漂移：{path} +{drift} 行未见落账——检查是否有裁决待补")
    return msgs

def should_nudge(entries_text: str, last_event_age_s: float | None) -> str | None:
    """Reminder reason when decision signals meet a stale ledger; None to stay quiet.
    A wrong nudge is harmless -- it never writes, and fires at most once per session."""
    if not entries_text:
        return None
    if last_event_age_s is not None and last_event_age_s < NUDGE_FRESH_S:
        return None
    hits = [w for w in NUDGE_WORDS if w in entries_text]
    if not hits:
        return None
    words = "、".join(hits[:4])
    return (f"检测到疑似未落账的裁决信号（{words}）。用户已拍板 → add decision 记录"
            f"（须 --user-approved 见证拍板）；仅模型自拟的结论不得定案——记 finding/note "
            f"并保持 in_progress（进行中）；确无裁决则直接结束（每会话至多提醒一次）。")

def transcript_signals(transcript_path: str) -> str:
    """Human/assistant text from a Claude Code session transcript -- the
    self-contained signal source for nudge (grep-only: no distillation).
    Full-file scan, no tail-window loss: candidate lines are substring-
    prefilters before JSON parsing, so tool-result bulk never pays parse cost."""
    try:
        chunk = Path(transcript_path).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    texts: list[str] = []
    for line in chunk.splitlines():
        line = line.strip()
        if not any(k in line for k in ('"type":"user"', '"type": "user"',
                                       '"type":"assistant"', '"type": "assistant"',
                                       '"role":"user"', '"role": "user"',
                                       '"role":"assistant"', '"role": "assistant"',
                                       '"role":"model"', '"role": "model"')):
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        etype = entry.get("type")
        erole = entry.get("role")
        if etype == "system":
            continue
        if etype not in ("user", "assistant") and erole not in ("user", "assistant", "model"):
            continue
        content = (entry.get("message") or {}).get("content")
        if content is None:
            content = entry.get("content")
        if isinstance(content, str):
            texts.append(content)
        elif isinstance(content, list):
            texts.append(" ".join(p.get("text", "") for p in content
                                  if isinstance(p, dict) and p.get("type") in ("text", None)
                                  and isinstance(p.get("text"), str)))
    return "\n".join(texts)

def newest_transcript(repo_root: Path) -> str:
    """Newest session jsonl under ~/.claude/projects/<slug>/ (fallback when the hook
    payload carries no transcript_path)."""
    slug = re.sub(r"[^a-zA-Z0-9]", "-", str(repo_root))
    d = Path.home() / ".claude" / "projects" / slug
    try:
        return str(max(d.glob("*.jsonl"), key=lambda p: p.stat().st_mtime))
    except ValueError:
        return ""

def run_nudge(root: Path) -> None:
    """Stop hook: read hook JSON on stdin, block-once with the nudge reminder."""
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    try:
        hook = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        hook = {}
    sid = "".join(c for c in str(hook.get("session_id", "")) if c.isalnum() or c == "-")[:64] or "nosession"
    marker = root / "tmp" / f"nudged-{sid}"
    if marker.exists():
        return
    cf = chain_file(root)
    age = time.time() - cf.stat().st_mtime if cf.exists() else None
    if age is not None and age < NUDGE_FRESH_S:
        return  # fresh ledger means the signals are already logged -- skip the transcript read
    tp = str(hook.get("transcript_path") or "") or newest_transcript(_repo_for(root))
    reason = should_nudge(transcript_signals(tp), age)
    if reason:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("1", encoding="utf-8")
        print(json.dumps({"decision": "block", "reason": f"[why] {reason}"}, ensure_ascii=False))

def _brief_summary_text(root: Path, repo: Path) -> str:
    lines: list[str] = []
    if chain_file(root).exists():
        tasks = build_tasks(load_events(root))
        all_t = list(tasks.values())
        if all_t:
            todo_t = [t for t in all_t if t["status"] == "todo"]
            d_cnt = sum(1 for t in all_t if t["status"] == "done")
            lines.append(f"[why] 任务概览：待做 {len(todo_t)} / 已完成 {d_cnt}")
            sample = sorted(todo_t if todo_t else all_t, key=lambda x: x["ts1"], reverse=True)[:5]
            for t in sample:
                lines.append(f"- [{STATUS_SHORT_ZH[t['status']]}] {t['title']}（{t['id']}）单位 {t['unit']} {t['ts1']}")
    lines += _runlog_drift(repo, root)
    return "\n".join(lines)

def run_brief(root: Path) -> None:
    text = _brief_summary_text(root, _repo_for(root))
    if text:
        print(text)

def _resolve_hook_root(default_root: Path, hook: dict) -> Path:
    candidates: list[Path] = []
    if hook.get("cwd"):
        candidates.append(Path(str(hook["cwd"])))
    for wp in hook.get("workspacePaths") or []:
        if wp:
            candidates.append(Path(str(wp)))
    for base in candidates:
        cand = base.resolve() / ".whylog"
        if cand.exists():
            return cand
    return default_root

def run_antigravity_hook(default_root: Path, event: str) -> None:
    """Antigravity lifecycle hook adapter emitting strict protojson on stdout."""
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    try:
        hook = json.loads(raw) if raw.strip() else {}
        if not isinstance(hook, dict):
            hook = {}
    except json.JSONDecodeError:
        hook = {}
    root = _resolve_hook_root(default_root, hook)
    if event == "session-start":
        text = _brief_summary_text(root, _repo_for(root))
        if not text:
            print("{}")
            return
        print(json.dumps({
            "injectSteps": [{"systemMessage": {"systemMessage": text}}]
        }, ensure_ascii=False))
        return
    if event == "stop":
        if hook.get("continuationActive"):
            print("{}")
            return
        reason_code = str(hook.get("terminationReason") or "")
        if reason_code not in ("", "NO_TOOL_CALL"):
            print("{}")
            return
        cid = "".join(c for c in str(hook.get("conversationId", "")) if c.isalnum() or c == "-")[:64] or "nosession"
        marker = root / "tmp" / f"nudged-agy-{cid}"
        if marker.exists():
            print("{}")
            return
        cf = chain_file(root)
        age = time.time() - cf.stat().st_mtime if cf.exists() else None
        if age is not None and age < NUDGE_FRESH_S:
            print("{}")
            return
        tp = str(hook.get("transcriptPath") or "")
        reason = should_nudge(transcript_signals(tp), age) if tp else None
        if reason:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("1", encoding="utf-8")
            print(json.dumps({"decision": "continue", "reason": f"[why] {reason}"}, ensure_ascii=False))
            return
        print("{}")
        return
    raise SystemExit(f"[why] unknown antigravity hook event: {event!r}")


# ---------------------------------------------------------------- doctor

def run_doctor(root: Path, repo_root: Path) -> None:
    """One-shot health check (borrowed from remember's doctor): every hook runs
    under `2>/dev/null || true`, so breakage is silent by design -- this makes
    it visible in one command. Exit 1 on FAILs; warns do not fail."""
    fails = 0

    def ok(msg: str) -> None:
        print(f"[ok]   {msg}")

    def warn(msg: str) -> None:
        print(f"[warn] {msg}")

    def fail(msg: str) -> None:
        nonlocal fails
        fails += 1
        print(f"[FAIL] {msg}")

    print(f"[why] doctor -- store {root}")

    cf = chain_file(root)
    events_n = 0
    if not cf.exists():
        fail(f"{cf.name} missing -- no ledger (first `add task` creates it)")
    else:
        bad = 0
        last_ts = ""
        for line in cf.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            events_n += 1
            try:
                last_ts = max(last_ts, json.loads(line).get("ts", ""))
            except json.JSONDecodeError:
                bad += 1
        if bad:
            fail(f"{cf.name}: {bad} invalid JSON line(s) -- add/brief/nudge will refuse to load")
        else:
            tasks_n = sum(1 for e in load_events(root) if e["type"] == "task.new")
            ok(f"{cf.name}: {events_n} events, {tasks_n} tasks, last ts {last_ts or '?'}")

    view = root / "view"
    pages = sorted(view.glob("*.html")) if view.is_dir() else []
    if not pages:
        warn("view/ empty or missing -- run `render` to (re)build")
    elif cf.exists() and max(p.stat().st_mtime for p in pages) < cf.stat().st_mtime:
        warn("views older than the ledger -- run `render`")
    else:
        ok(f"view/: {len(pages)} pages, up to date")

    cfg = repo_root / "configs" / "tasklog" / "config.json"
    if cfg.exists():
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
            wl = data.get("wordlists", {})
            ok(f"config: {len(data.get('stages', []))} stages, "
               f"{len(wl.get('trivial', []))} trivial / {len(wl.get('jargon', {}))} jargon words")
        except json.JSONDecodeError as e:
            fail(f"config invalid JSON ({e}) -- gates silently disabled (load_* swallows errors)")
    else:
        warn("configs/tasklog/config.json absent -- zero-config mode (autoderived stages, no gates)")

    wired_clients: list[str] = []
    claude_wired = {"SessionStart": "brief", "Stop": "nudge"}
    sp = repo_root / ".claude" / "settings.json"
    if sp.exists():
        try:
            hooks = json.loads(sp.read_text(encoding="utf-8")).get("hooks", {})
            c_missing = [ev for ev, needle in claude_wired.items()
                         if not any(needle in h.get("command", "")
                                    for grp in hooks.get(ev, []) for h in grp.get("hooks", []))]
            if not c_missing:
                wired_clients.append("Claude Code (SessionStart brief + Stop nudge)")
        except json.JSONDecodeError:
            warn(".claude/settings.json invalid JSON -- hooks state unknown")
    for agy_hp in (repo_root / ".agents" / "hooks.json",
                   repo_root / ".agents" / "plugins" / "chain-of-why" / "hooks.json"):
        if agy_hp.exists():
            try:
                agy_data = json.loads(agy_hp.read_text(encoding="utf-8"))
                raw_txt = json.dumps(agy_data, ensure_ascii=False)
                if "render_tasklog.py" in raw_txt and "session-start" in raw_txt:
                    wired_clients.append(f"Antigravity ({agy_hp.relative_to(repo_root)})")
            except json.JSONDecodeError:
                warn(f"{agy_hp.relative_to(repo_root)} invalid JSON -- hooks state unknown")
    if wired_clients:
        ok(f"hooks wired: {'; '.join(wired_clients)}")
    else:
        warn("hooks not wired: SessionStart, Stop (brief/nudge automation off -- see README)")

    if load_goal(repo_root):
        ok("goal: AGENTS.md 项目概况 first paragraph found")
    else:
        warn("goal: AGENTS.md 项目概况 missing -- index page loses the goal line")

    lock = root / "tmp" / "add.lock"
    if lock.exists():
        try:
            pid = int(lock.read_text().strip())
            os.kill(pid, 0)
            warn(f"add.lock held by live pid {pid} -- an add is running (or crashed mid-run)")
        except ValueError:
            ok("add.lock unreadable -- next add takes it over automatically")
        except ProcessLookupError:
            ok("add.lock stale (dead holder) -- next add takes it over automatically")
        except PermissionError:
            warn(f"add.lock held by pid {pid} (no permission to probe) -- check for a stuck add")
    else:
        ok("no add.lock residue")

    if (root / ".git").exists():
        r = subprocess.run(["git", "-C", str(root), "log", "-1", "--format=%h %s"],
                           capture_output=True, text=True)
        ok(f"inner backup git: {r.stdout.strip() or 'no commits yet'}")
    else:
        warn("no inner git repo in store -- optional local backup off")

    # Structured JSON snapshot & tier-vs-path consistency checks
    sfp = tasks_snapshot_file(root)
    if not sfp.exists():
        warn("tasks.json missing -- run `render` to generate structured snapshot")
    elif cf.exists() and sfp.stat().st_mtime < cf.stat().st_mtime:
        warn("tasks.json older than chain.jsonl -- run `render`")
    else:
        try:
            snap = json.loads(sfp.read_text(encoding="utf-8"))
            ok(f"structured snapshot: {sfp.name} up to date ({len(snap.get('tasks', []))} tasks)")
        except json.JSONDecodeError as e:
            fail(f"tasks.json invalid JSON ({e}) -- run `render` to regenerate")

    print(f"[why] doctor: {'FAIL' if fails else 'PASS'}" + (f" ({fails} failing)" if fails else ""))
    if fails:
        raise SystemExit(1)


def _print_task_brief(t: dict) -> None:
    st = t["status"]
    print(f"- [{STATUS_SHORT_ZH.get(st, st)}] {t['title']} ({t['id']}) · {t['module']} · {t['ts1']}")


def _run_ls(root: Path, args: argparse.Namespace) -> None:
    try:
        items = list_tasks(root, status=args.status, unit=args.unit)
    except ValueError as e:
        raise SystemExit(f"[why] {e}")
    if args.json:
        print(json.dumps(items, ensure_ascii=False, indent=2))
        return
    if not items:
        print("[why] no matching tasks")
        return
    for t in items:
        _print_task_brief(t)


def _run_show(root: Path, args: argparse.Namespace) -> None:
    try:
        detail = get_task_detail(root, args.task)
    except ValueError as e:
        raise SystemExit(f"[why] {e}")
    if args.json:
        print(json.dumps(detail, ensure_ascii=False, indent=2))
        return
    _print_task_brief(detail)
    if detail["effective_content"]:
        print(f"  内容：{detail['effective_content']}")
    if detail["deliverables"]:
        print("  交付物：" + "、".join(f"{d['label']} ({d['url']})" for d in detail["deliverables"]))


def _run_done(root: Path, args: argparse.Namespace) -> None:
    try:
        detail = update_task(root, args.task, status="done", note=args.note or "", by=args.by)
    except ValueError as e:
        raise SystemExit(f"[why] {e}")
    if args.json:
        print(json.dumps(detail, ensure_ascii=False, indent=2))
        return
    print(f"[why] done {detail['id']} ({detail['title']})")


def _run_reopen(root: Path, args: argparse.Namespace) -> None:
    try:
        detail = update_task(root, args.task, status="todo", note=args.note or "", by=args.by)
    except ValueError as e:
        raise SystemExit(f"[why] {e}")
    if args.json:
        print(json.dumps(detail, ensure_ascii=False, indent=2))
        return
    print(f"[why] reopened {detail['id']} -> todo ({detail['title']})")


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="render_tasklog.py", description="Two-state task board (todo | done) & decision log.")
    parser.add_argument("--root", type=Path, default=REPO_ROOT / ".whylog", help="store root dir (default: <repo>/.whylog)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    build_add_parser(sub.add_parser("add", help="append an event"))
    build_stage_parser(sub.add_parser("stage", help="manage Kanban module columns"))

    lp = sub.add_parser("ls", help="list cards")
    lp.add_argument("--status", help="comma-separated statuses (todo,done)")
    lp.add_argument("--unit", help="filter by unit/module prefix")
    lp.add_argument("--json", action="store_true", help="output JSON")

    sh = sub.add_parser("show", help="show single card detail")
    sh.add_argument("task", help="task id or @last")
    sh.add_argument("--json", action="store_true", help="output JSON")

    dn = sub.add_parser("done", help="mark a card as done")
    dn.add_argument("task", help="task id or @last")
    dn.add_argument("--by", default="human")
    dn.add_argument("--note", default="")
    dn.add_argument("--json", action="store_true")

    ro = sub.add_parser("reopen", help="reopen a done card back to todo")
    ro.add_argument("task", help="task id or @last")
    ro.add_argument("--by", default="human")
    ro.add_argument("--note", default="")
    ro.add_argument("--json", action="store_true")

    hk = sub.add_parser("hook", help="lifecycle hook adapter")
    hk.add_argument("client", choices=("antigravity",))
    hk.add_argument("event", choices=("session-start", "stop"))

    rp = sub.add_parser("render", help="regenerate all HTML views")
    rp.add_argument("--open", action="store_true", help="open index.html in the browser (macOS)")
    sv = sub.add_parser("serve", help="serve the local Kanban board (Ctrl-C to stop)")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8765)
    sv.add_argument("--open", action="store_true", help="open the Kanban board in the browser (macOS)")
    sub.add_parser("brief", help="print 2-state task summary + RUNLOG drift")
    sub.add_parser("nudge", help="Stop hook: remind once on unlogged decision signals")
    sub.add_parser("doctor", help="one-shot health check")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if args.cmd == "hook":
        run_antigravity_hook(root, args.event)
        return
    root.mkdir(parents=True, exist_ok=True)
    if args.cmd == "add": run_add(root, args)
    elif args.cmd == "stage": run_stage(root, args)
    elif args.cmd == "ls": _run_ls(root, args)
    elif args.cmd == "show": _run_show(root, args)
    elif args.cmd == "done": _run_done(root, args)
    elif args.cmd == "reopen": _run_reopen(root, args)
    elif args.cmd == "serve": run_serve(root, args)
    elif args.cmd == "brief": run_brief(root)
    elif args.cmd == "nudge": run_nudge(root)
    elif args.cmd == "doctor": run_doctor(root, _repo_for(root))
    else: run_render(root, args)

if __name__ == "__main__":
    main()
