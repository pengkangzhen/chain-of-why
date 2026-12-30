#!/usr/bin/env python3
"""chain-of-why (CLI entry: render_tasklog.py) -- append-only exploration/decision event log with static HTML views.

Single source of truth:  .whylog/chain.jsonl (one JSON object per line, append-only).
Derived views (regenerable, never hand-edit): .whylog/view/index.html + <task-id>.html.
Local only: .whylog/ is gitignored by the main repo; an inner git repo (if present)
receives an automatic commit after every add.

Usage (repo root):
  uv run --no-sync python scripts/render_tasklog.py add task --title "..." --unit "..." [--parent ID]
      [--purpose ... --input ... --action ... --output ...]
  uv run --no-sync python scripts/render_tasklog.py add obs     --task @last --text "..."
  uv run --no-sync python scripts/render_tasklog.py add finding --task @last --text "..." --kind {survey,cause,trial} [--evidence path]
  uv run --no-sync python scripts/render_tasklog.py add option  --task @last --opt-id A --text "..." [--effect ... --cost ...]
  uv run --no-sync python scripts/render_tasklog.py add decision --task @last --chosen A --rationale "..."
      [--paper-line ... --system-line ... --supersedes TS --user-approved]
  uv run --no-sync python scripts/render_tasklog.py add impact  --task @last --text "..."
  uv run --no-sync python scripts/render_tasklog.py add link    --task @last --to ID --why "..."
  uv run --no-sync python scripts/render_tasklog.py add status  --task @last --state {in_progress,pending_review,blocked,todo,done}
      [--note ... --method-doc doc#anchor]
  uv run --no-sync python scripts/render_tasklog.py add note    --task @last --text "..."
  uv run --no-sync python scripts/render_tasklog.py add update  --task @last [--title ... --unit ... --scope ... --purpose ... --content ... --deliverable "名称|路径或URL"]
  uv run --no-sync python scripts/render_tasklog.py stage {ls,add,update,rm,reorder} ...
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
from urllib.parse import quote, unquote, urlparse, urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]

STATUSES = ("in_progress", "pending_review", "blocked", "todo", "done")
STATUS_ZH = {
    "todo": "未完成",
    "in_progress": "进行中",
    "pending_review": "待验收",
    "blocked": "阻塞",
    "done": "已完成",
}
_LEGACY_STATUS = {
    "active": "in_progress",
    "decided": "pending_review",
    "promoted": "done",
    "dropped": "todo",
}
_LINKABLE_EXTS = (
    ".html", ".htm", ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".svg",
    ".md", ".csv", ".json", ".xlsx", ".pptx", ".docx", ".ipynb",
)


def _norm_status(state: str) -> str:
    return _LEGACY_STATUS.get(state, state)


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
    "task.new": (["title", "unit"], ["parent", "purpose", "input", "action", "output", "scope", "content", "deliverables"]),
    "task.update": ([], ["title", "unit", "scope", "purpose", "content", "deliverables"]),
    "obs": (["text"], ["evidence"]),
    "finding": (["text"], ["evidence", "kind"]),
    "option": (["option_id", "text"], ["effect", "cost", "ref"]),
    "decision": (["chosen", "rationale"], ["paper_line", "system_line", "supersedes"]),
    "impact": (["text"], []),
    "link": (["to", "why"], []),
    "status": (["state"], ["note", "method_doc", "scope"]),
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
            for k in ("title", "unit", "scope", "purpose", "content", "deliverables")):
        raise SystemExit("[why] task.update: requires at least one of title/unit/scope/purpose/content/deliverables")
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
    tasks: dict[str, dict] = {}
    for ev in events:
        t = ev.get("task")
        if ev["type"] == "task.new":
            delivs = [_parse_deliverable(d) for d in (ev.get("deliverables") or [])]
            tasks[t] = {"id": t, "title": ev["title"], "unit": ev.get("unit", ""),
                        "parent": ev.get("parent"), "ts0": ev["ts"], "ts1": ev["ts"],
                        "scope": ev.get("scope"),
                        "content": ev.get("content") or "",
                        "deliverables": delivs,
                        "contract": {k: ev.get(k) for k in ("purpose", "input", "action", "output")},
                        "status": "in_progress", "events": []}
        task = tasks.get(t)
        if task is None:
            raise SystemExit(f"[why] event {ev.get('ts')} {ev['type']} -> unknown task {t}")
        task["events"].append(ev)
        task["ts1"] = max(task["ts1"], ev.get("ts", task["ts1"]))
        if ev["type"] == "status":
            task["status"] = _norm_status(ev["state"])
            if ev.get("scope"):
                task["scope"] = ev["scope"]
        elif ev["type"] == "task.update":
            if ev.get("title"):
                task["title"] = ev["title"]
            if "unit" in ev and ev["unit"] is not None:
                task["unit"] = ev["unit"]
            if ev.get("scope"):
                task["scope"] = ev["scope"]
            if "purpose" in ev and ev["purpose"] is not None:
                task["contract"]["purpose"] = ev["purpose"]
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
.c-todo{background:#f1f5f9;color:#475569} .c-in_progress{background:#dbeafe;color:#1d4ed8}
.c-pending_review{background:#fef3c7;color:#b45309} .c-blocked{background:#fee2e2;color:#dc2626}
.c-done{background:#dcfce7;color:#15803d}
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
.kb-col{flex:0 0 316px;min-width:300px;background:#eff1f5;border-radius:12px;padding:10px 10px 12px}
.kb-col.kb-ext{background:#fdf6ec}
.kb-board.kb-hide-empty .kb-col.is-empty{display:none}
.kb-head{display:flex;align-items:center;gap:8px;padding:2px 4px 8px}
.kb-badge{display:inline-flex;align-items:center;gap:5px;padding:3px 9px;border-radius:7px;
background:#e2e6ee;color:#1f2937;font-size:13px;font-weight:600;line-height:1.3}
.kb-col.kb-misc .kb-badge{background:#e5e7eb;color:#4b5563}
.kb-col.kb-ext .kb-badge{background:#fde68a;color:#92400e}
.kb-cnt{color:var(--muted);font-size:12px;font-weight:500}
.kb-q{font-size:12px;color:var(--muted);padding:0 4px 8px;line-height:1.4}
.kb-list{display:flex;flex-direction:column;gap:10px}
.kb-empty{border:1px dashed #d1d5db;border-radius:8px;padding:18px 12px;text-align:center;
color:#9ca3af;font-size:12.5px}
.kb-card{background:#fff;border:1px solid var(--line);border-radius:9px;padding:12px 13px;
box-shadow:0 1px 2px rgba(15,23,42,.04);transition:border-color .15s,box-shadow .15s}
.kb-card:hover{border-color:#cbd5e1;box-shadow:0 3px 10px rgba(15,23,42,.07)}
.kb-card.no-hit{display:none}
.kc-title{display:block;font-size:14px;font-weight:600;line-height:1.45;color:#111827;word-break:break-word}
.kc-title:hover{color:var(--blue);text-decoration:none}
.kc-pills{display:flex;flex-wrap:wrap;gap:5px;margin-top:7px;align-items:center}
.kc-pill{display:inline-block;padding:1px 7px;border-radius:6px;font-size:11px;line-height:1.5;
background:#f3f4f6;color:#4b5563;max-width:190px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.kc-pill.is-mod{background:#eef2ff;color:#3730a3;font-weight:600}
.kc-pill.is-inb{background:#ccfbf1;color:#0f766e;font-weight:600}
.kc-sum{margin:8px 0 0;font-size:12.5px;line-height:1.55;color:#374151;
display:-webkit-box;-webkit-line-clamp:4;-webkit-box-orient:vertical;overflow:hidden;word-break:break-word;white-space:pre-line}
.kc-sum.is-empty{color:#9ca3af;font-style:italic}
.kc-sum .kc-dec-mark{color:var(--violet);font-weight:600}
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
.kb-hidden-panel{margin-top:18px;background:#fff;border:1px solid var(--line);border-radius:12px;padding:12px 16px}
.kb-hidden-panel h3{margin:0 0 10px;font-size:13px;color:var(--muted)}
.kb-hidden-list{display:flex;flex-direction:column;gap:8px}
.kb-hidden-row{display:flex;align-items:center;justify-content:space-between;gap:12px;
padding:6px 10px;border:1px solid var(--line);border-radius:8px;font-size:13px}
.kb-hidden-meta{color:var(--muted);font-size:12px;margin-left:8px}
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

STATUS_DOT = {
    "todo": "#64748b",
    "in_progress": "#1d4ed8",
    "pending_review": "#b45309",
    "blocked": "#dc2626",
    "done": "#15803d",
}


def _task_content_html(task: dict) -> str:
    """Explicit content if set; otherwise distill from the event stream."""
    content = (task.get("content") or "").strip()
    if content:
        return f'<p class="kc-sum" title="{esc(content)}">{esc(content)}</p>'
    cur = current_decision(task)
    if cur:
        chosen = cur.get("chosen", "")
        rat = cur.get("rationale") or cur.get("paper_line") or cur.get("system_line") or ""
        prefix = f"◆ 选 {esc(chosen)}：" if chosen and chosen != "none" else "◆ 裁决："
        return f'<p class="kc-sum" title="{esc(rat)}"><span class="kc-dec-mark">{prefix}</span>{esc(rat)}</p>'
    finds = [e for e in task["events"] if e["type"] == "finding"]
    if finds:
        f = finds[-1]
        k = KIND_ZH.get(f.get("kind"), "")
        prefix = f'<span class="kc-kind-mark">{esc(k)}：</span>' if k else ""
        return f'<p class="kc-sum" title="{esc(f["text"])}">{prefix}{esc(f["text"])}</p>'
    obs = [e for e in task["events"] if e["type"] == "obs"]
    if obs:
        tx = obs[-1]["text"]
        return f'<p class="kc-sum" title="{esc(tx)}">{esc(tx)}</p>'
    pur = task["contract"].get("purpose") or ""
    if pur:
        return f'<p class="kc-sum" title="{esc(pur)}">{esc(pur)}</p>'
    return '<p class="kc-sum is-empty">暂无内容</p>'


def _module_label(task: dict, stages: list) -> str:
    if task.get("scope") == "external":
        return "项目外"
    if task.get("scope") == "hidden":
        return "已隐藏"
    u = task["unit"][len("docs/"):] if task["unit"].startswith("docs/") else task["unit"]
    head = u.split("/", 1)[0].strip()
    if stages:
        for r in stages:
            if str(r[0]) == head:
                return str(r[1])
        return "未分组"
    return head or "未分组"


def _sub_unit(unit: str, stage_key: str) -> str:
    u = unit[len("docs/"):] if unit.startswith("docs/") else unit
    u = u.strip("/")
    if not u:
        return ""
    if stage_key and u == stage_key:
        return ""
    if stage_key and u.startswith(stage_key + "/"):
        u = u[len(stage_key) + 1:]
    parts = [p for p in u.split("/") if p]
    return parts[-1] if parts else ""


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
    """Group visible tasks into Kanban columns:
    [未分组 (if any)] + configured stages (in order, preserving empty stages) + [项目外 (if any)].
    Tasks with scope='hidden' are excluded from all columns.
    Without config stages, auto-derive columns from unit prefixes."""
    visible = [t for t in tasks.values() if t.get("scope") != "hidden"]
    ext_tasks = [t for t in visible if t.get("scope") == "external"]
    buckets: dict[str, list] = {}
    for t in visible:
        if t.get("scope") == "external":
            continue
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
            cols.append({"key": "", "label": "未分组", "question": "",
                         "tasks": _order_cards(misc), "kind": "misc"})
        for r in stages:
            key, label = str(r[0]), str(r[1])
            q = str(r[2]) if len(r) > 2 else ""
            cols.append({"key": key, "label": label, "question": q,
                         "tasks": _order_cards(buckets.get(key, [])), "kind": "stage"})
    else:
        if "" in buckets:
            cols.append({"key": "", "label": "未分组", "question": "",
                         "tasks": _order_cards(buckets.pop("")), "kind": "misc"})
        def sort_key(head: str):
            p = head.split("-", 1)[0]
            return (0, int(p), head) if p.isdigit() else (1, 0, head)
        for head in sorted(buckets, key=sort_key):
            cols.append({"key": head, "label": head, "question": "",
                         "tasks": _order_cards(buckets[head]), "kind": "stage"})

    if ext_tasks:
        cols.append({"key": "", "label": "项目外", "question": "另一项目的主线，与本项目平行推进",
                     "tasks": _order_cards(ext_tasks), "kind": "ext"})
    return cols


def kanban_board(tasks: dict, stages: list) -> str:
    """Module-column Kanban board: each configured stage (plus 未分组 / 项目外) is
    a column of task cards with drag-and-drop reordering/moves and inline CRUD.
    Each card surfaces the 5 required fields: title, status, module, content,
    and deliverable links, plus an optional collapsible reasoning chain."""
    cols = board_columns(tasks, stages)

    inbound: dict[str, int] = {}
    for t in tasks.values():
        if t.get("scope") == "hidden":
            continue
        for e in t["events"]:
            if e["type"] == "link" and e.get("to") in tasks and e["to"] != t["id"]:
                inbound[e["to"]] = inbound.get(e["to"], 0) + 1

    col_htmls: list[str] = []
    for col in cols:
        cards: list[str] = []
        for t in col["tasks"]:
            tid, st = t["id"], t["status"]
            sub = _sub_unit(t["unit"], col["key"])
            inb = inbound.get(tid, 0)
            pills = [
                f'<span class="chip c-{st}">{STATUS_ZH.get(st, st)}</span>',
                f'<span class="kc-pill is-mod" title="所属模块">{esc(col["label"])}</span>',
            ]
            if sub:
                pills.append(f'<span class="kc-pill" title="{esc(t["unit"])}">{esc(sub)}</span>')
            if inb:
                pills.append(f'<span class="kc-pill is-inb" title="被其他任务衔接">↩{inb}</span>')

            delivs = _effective_deliverables(t)
            if delivs:
                d_links = "".join(_deliverable_link_html(d) for d in delivs)
                deliv_html = f'<div class="kc-delivs"><span class="kc-deliv-lbl">交付物</span>{d_links}</div>'
            else:
                deliv_html = (
                    '<div class="kc-delivs is-none"><span class="kc-deliv-lbl">交付物：</span>'
                    '<button type="button" class="kc-deliv-add js-edit-task">+ 添加链接</button></div>'
                )

            d0, d1 = t["ts0"][5:10], t["ts1"][5:10]
            date_span = d0 if d0 == d1 else f"{d0} ~ {d1}"
            evs = [e for e in t["events"] if e["type"] not in ("task.new", "task.update")]
            chain_html = ""
            if evs:
                items = "".join(_card_event_li(e, tasks) for e in evs)
                chain_html = (f'<details class="kc-chain"><summary>推理链 · {len(evs)} 条</summary>'
                              f'<ul class="kc-evs">{items}</ul></details>')

            acts_html = (
                '<span class="kc-acts">'
                '<button type="button" class="kb-ibtn js-edit-task" title="编辑卡片">✎</button>'
                '<button type="button" class="kb-ibtn is-danger js-hide-task" title="移出视图（隐藏）">⊘</button>'
                '</span>')
            pur = t["contract"].get("purpose") or ""
            scope_val = t.get("scope") or "internal"
            delivs_json = json.dumps(t.get("deliverables") or [], ensure_ascii=False)
            cards.append(
                f'<article class="kb-card st-{st}" id="{esc(tid)}" data-id="{esc(tid)}" '
                f'data-st="{st}" data-has-deliv="{1 if delivs else 0}" '
                f'data-title="{esc(t["title"])}" data-unit="{esc(t["unit"])}" '
                f'data-scope="{esc(scope_val)}" data-purpose="{esc(pur)}" '
                f'data-content="{esc(t.get("content") or "")}" '
                f'data-deliverables="{esc(delivs_json)}" draggable="true">'
                f'<div class="kc-top">'
                f'<a class="kc-title" href="{esc(tid)}.html">{esc(t["title"])}</a>{acts_html}</div>'
                f'<div class="kc-pills">{"".join(pills)}</div>'
                f'{_task_content_html(t)}'
                f'{deliv_html}'
                f'<div class="kc-foot"><span class="kc-date" title="{esc(t["ts0"])} ~ {esc(t["ts1"])}">'
                f'{esc(date_span)}</span><span title="任务 ID">{esc(tid)}</span></div>'
                f'{chain_html}</article>')

        body = "".join(cards) if cards else '<div class="kb-empty">暂无任务</div>'
        kind_cls = f" kb-{col['kind']}" if col["kind"] != "stage" else ""
        empty_cls = " is-empty" if not cards else ""
        q_html = f'<div class="kb-q">{esc(col["question"])}</div>' if col["question"] else ""
        head_drag = ""
        col_acts = ""
        if col["kind"] == "stage":
            head_drag = ' draggable="true" title="拖拽调整模块顺序"'
            col_acts = (
                '<span class="kb-col-acts">'
                '<button type="button" class="kb-ibtn js-edit-col" title="编辑模块">✎</button>'
                '<button type="button" class="kb-ibtn is-danger js-del-col" title="删除模块">×</button>'
                '</span>')
        add_btn = '<button type="button" class="kb-add-card js-add-card">+ 添加</button>'
        col_htmls.append(
            f'<section class="kb-col{kind_cls}{empty_cls}" data-total="{len(cards)}" '
            f'data-kind="{col["kind"]}" data-key="{esc(col["key"])}" '
            f'data-label="{esc(col["label"])}" data-question="{esc(col["question"])}">'
            f'<div class="kb-head"{head_drag}><span class="kb-badge">{esc(col["label"])}</span>'
            f'<span class="kb-cnt">{len(cards)} 项</span>{col_acts}</div>'
            f'{q_html}<div class="kb-list">{body}</div>{add_btn}</section>')

    col_htmls.append('<button type="button" class="kb-add-col js-add-col">+ 新增模块</button>')
    return f'<div class="kb-board" id="kb-board">{"".join(col_htmls)}</div>'


def bar_html(hidden_count: int = 0) -> str:
    items = [("all", "全部"), ("open", "未完结"), ("has-deliv", "有交付物"), ("t-obs", "问题"),
             ("k-survey", "调研"), ("k-cause", "原因"), ("k-trial", "实证"),
             ("t-option", "方案"), ("t-decision", "裁决"), ("t-link", "衔接")]
    chips = "".join(f'<button class="fch{" on" if k == "all" else ""}" data-f="{k}">{v}</button>'
                    for k, v in items)
    hid_btn = (f'<button type="button" class="fch" id="toggle-hidden">已隐藏 {hidden_count}</button>'
               if hidden_count else "")
    return ('<div class="bar"><input id="q" type="search" placeholder="筛选：标题 / 结论 / 环节 / 子模块…">'
            f'<span class="fchips" id="fchips">{chips}</span>'
            '<span class="bar-right">'
            f'{hid_btn}'
            '<label class="bar-tog"><input type="checkbox" id="hide-empty"> 隐藏空列</label>'
            '<span class="meta" id="cnt"></span></span></div>')


def _hidden_panel_html(hidden_tasks: list[dict]) -> str:
    if not hidden_tasks:
        return ""
    rows = []
    for t in sorted(hidden_tasks, key=lambda x: (x["ts1"], x["id"]), reverse=True):
        rows.append(
            f'<div class="kb-hidden-row">'
            f'<div><a href="{esc(t["id"])}.html">{esc(t["title"])}</a>'
            f'<span class="kb-hidden-meta">{esc(t["id"])} · {esc(t["unit"])}</span></div>'
            f'<button type="button" class="kb-btn js-restore-task" data-id="{esc(t["id"])}">恢复显示</button>'
            f'</div>')
    return (f'<section class="kb-hidden-panel" id="kb-hidden" hidden>'
            f'<h3>已从看板隐藏的任务（{len(hidden_tasks)}）— 仍保留在 chain.jsonl 中</h3>'
            f'<div class="kb-hidden-list">{"".join(rows)}</div></section>')


def _edit_dialogs_html(stages: list) -> str:
    opts = ['<option value="internal|misc">未分组</option>']
    for r in stages:
        k, lbl = str(r[0]), str(r[1])
        opts.append(f'<option value="internal|{esc(k)}">{esc(lbl)}</option>')
    opts.append('<option value="external|external">项目外</option>')
    st_opts = "".join(f'<option value="{s}">{STATUS_ZH[s]}</option>' for s in STATUSES)
    return (
        '<dialog class="kb-dlg" id="dlg-col"><form method="dialog" id="form-col">'
        '<h3 id="dlg-col-title">新增模块</h3>'
        '<label class="kb-field">模块名称<input id="col-label" required maxlength="40" placeholder="例如：数据基建"></label>'
        '<label class="kb-field">阶段问题（可选）<input id="col-question" maxlength="120" placeholder="这个阶段要回答什么问题？"></label>'
        '<label class="kb-field" id="col-key-wrap">目录键名（可选，留空自动生成）'
        '<input id="col-key" maxlength="40" placeholder="例如：0-data"></label>'
        '<div class="kb-err" id="col-err"></div>'
        '<div class="kb-dlg-foot"><button type="button" class="kb-btn js-dlg-cancel">取消</button>'
        '<button type="submit" class="kb-btn is-primary">保存</button></div></form></dialog>'
        '<dialog class="kb-dlg" id="dlg-task"><form method="dialog" id="form-task">'
        '<h3 id="dlg-task-title">添加任务</h3>'
        '<label class="kb-field">任务名称<input id="task-title" required maxlength="120" placeholder="简洁描述任务名称"></label>'
        f'<label class="kb-field">所属模块<select id="task-col">{"".join(opts)}</select></label>'
        f'<label class="kb-field">状态<select id="task-status">{st_opts}</select></label>'
        '<label class="kb-field">内容<textarea id="task-content" placeholder="任务内容、关键进展或结论（留空时自动从推理链提炼）"></textarea></label>'
        '<div class="kb-field"><span>交付物链接（图表 HTML / PDF / PNG / Wiki 等）</span>'
        '<div class="kd-rows" id="task-delivs"></div>'
        '<button type="button" class="kb-btn" id="add-deliv-row" style="align-self:flex-start">+ 添加交付物</button></div>'
        '<label class="kb-field" id="task-note-wrap">追加批注（可选）<input id="task-note" placeholder="变更原因或补充说明"></label>'
        '<div class="kb-err" id="task-err"></div>'
        '<div class="kb-dlg-foot"><button type="button" class="kb-btn is-danger" id="task-hide-btn" hidden>移出视图</button>'
        '<button type="button" class="kb-btn js-dlg-cancel">取消</button>'
        '<button type="submit" class="kb-btn is-primary">保存</button></div></form></dialog>')


SCRIPT = """
<script>
const q=document.getElementById('q'),board=document.getElementById('kb-board'),
      hideEmpty=document.getElementById('hide-empty');
let mode='all',stFilter='';
function cardHit(c){
 const s=q.value.trim().toLowerCase();
 if(s&&!c.textContent.toLowerCase().includes(s))return false;
 if(stFilter&&c.dataset.st!==stFilter)return false;
 if(mode==='open')return c.dataset.st!=='done';
 if(mode==='has-deliv')return c.dataset.hasDeliv==='1';
 if(mode!=='all')return !!c.querySelector('.kc-evs .'+mode);
 return true;}
function apply(){
 let vis=0,tot=0;
 document.querySelectorAll('.kb-col').forEach(col=>{
  const cards=col.querySelectorAll('.kb-card');
  let cv=0;
  cards.forEach(c=>{const ok=cardHit(c);c.classList.toggle('no-hit',!ok);if(ok)cv++;});
  tot+=cards.length;vis+=cv;
  col.classList.toggle('is-empty',cv===0);
  const cnt=col.querySelector('.kb-cnt');
  if(cnt)cnt.textContent=(cv===cards.length)?(cards.length+' 项'):(cv+' / '+cards.length+' 项');
 });
 document.getElementById('cnt').textContent=vis+' / '+tot+' 任务';}
q.addEventListener('input',apply);
document.querySelectorAll('.fch[data-f]').forEach(b=>b.addEventListener('click',()=>{
 document.querySelectorAll('.fch[data-f]').forEach(x=>x.classList.remove('on'));b.classList.add('on');
 mode=b.dataset.f;apply();}));
document.querySelectorAll('.s-count').forEach(b=>b.addEventListener('click',()=>{
 const st=b.dataset.st;
 stFilter=(stFilter===st)?'':st;
 document.querySelectorAll('.s-count').forEach(x=>x.classList.toggle('on',x.dataset.st===stFilter));
 apply();}));
if(hideEmpty&&board)hideEmpty.addEventListener('change',()=>{
 board.classList.toggle('kb-hide-empty',hideEmpty.checked);});
apply();
async function api(url,body){
 if(location.protocol==='file:')throw new Error('请通过 render_tasklog.py render --open（或 serve --open）打开看板以保存修改');
 const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 const d=await r.json().catch(()=>({}));
 if(!r.ok)throw new Error(d.error||('HTTP '+r.status));
 return d;}
document.querySelectorAll('.js-dlg-cancel').forEach(b=>b.addEventListener('click',()=>{
 b.closest('dialog').close();}));
const hidTog=document.getElementById('toggle-hidden'),hidPanel=document.getElementById('kb-hidden');
if(hidTog&&hidPanel)hidTog.addEventListener('click',()=>{
 hidPanel.hidden=!hidPanel.hidden;hidTog.classList.toggle('on',!hidPanel.hidden);});
const dlgCol=document.getElementById('dlg-col'),formCol=document.getElementById('form-col');
let colMode='add',colKey='';
document.querySelector('.js-add-col')?.addEventListener('click',()=>{
 colMode='add';colKey='';
 document.getElementById('dlg-col-title').textContent='新增模块';
 document.getElementById('col-label').value='';
 document.getElementById('col-question').value='';
 document.getElementById('col-key').value='';
 document.getElementById('col-key-wrap').hidden=false;
 document.getElementById('col-err').textContent='';
 dlgCol.showModal();});
document.querySelectorAll('.js-edit-col').forEach(b=>b.addEventListener('click',()=>{
 const col=b.closest('.kb-col');colMode='update';colKey=col.dataset.key;
 document.getElementById('dlg-col-title').textContent='编辑模块';
 document.getElementById('col-label').value=col.dataset.label;
 document.getElementById('col-question').value=col.dataset.question||'';
 document.getElementById('col-key-wrap').hidden=true;
 document.getElementById('col-err').textContent='';
 dlgCol.showModal();}));
formCol?.addEventListener('submit',async e=>{
 e.preventDefault();
 try{
  const body={action:colMode,label:document.getElementById('col-label').value.trim(),
              question:document.getElementById('col-question').value.trim()};
  if(colMode==='add')body.key=document.getElementById('col-key').value.trim();
  else body.key=colKey;
  await api('/api/stages',body);location.reload();
 }catch(err){document.getElementById('col-err').textContent=err.message;}});
document.querySelectorAll('.js-del-col').forEach(b=>b.addEventListener('click',async()=>{
 const col=b.closest('.kb-col'),n=+col.dataset.total||0;
 const msg=n?`删除模块「${col.dataset.label}」？该列 ${n} 个任务不会丢失，会自动移入「未分组」。`:`删除空模块「${col.dataset.label}」？`;
 if(!confirm(msg))return;
 try{await api('/api/stages',{action:'delete',key:col.dataset.key});location.reload();}
 catch(err){alert(err.message);}}));
const dlgTask=document.getElementById('dlg-task'),formTask=document.getElementById('form-task');
let taskMode='add',taskId='';
function setColSelect(scope,unit){
 const sel=document.getElementById('task-col');
 if(scope==='external'){sel.value='external|external';return;}
 const u=(unit||'').replace(/^docs\\//,'').split('/')[0];
 const target='internal|'+u;
 sel.value=[...sel.options].some(o=>o.value===target)?target:'internal|misc';}
const delivBox=document.getElementById('task-delivs');
function addDelivRow(label='',url=''){
 const row=document.createElement('div');row.className='kd-row';
 const il=document.createElement('input');il.type='text';il.placeholder='名称（可选）';il.value=label;il.className='kd-label';
 const iu=document.createElement('input');iu.type='text';iu.placeholder='路径或 URL，如 outputs/fig.html';iu.value=url;iu.className='kd-url';
 const rm=document.createElement('button');rm.type='button';rm.className='kb-ibtn is-danger';rm.textContent='×';rm.title='删除';
 rm.addEventListener('click',()=>row.remove());
 row.append(il,iu,rm);delivBox.append(row);}
document.getElementById('add-deliv-row')?.addEventListener('click',()=>addDelivRow());
function resetDelivs(list){
 delivBox.innerHTML='';
 (list||[]).forEach(d=>addDelivRow(d.label||'',d.url||''));
 if(!(list&&list.length))addDelivRow();}
function collectDelivs(){
 const out=[];
 delivBox.querySelectorAll('.kd-row').forEach(r=>{
  const label=r.querySelector('.kd-label').value.trim();
  const url=r.querySelector('.kd-url').value.trim();
  if(url)out.push({label,url});});
 return out;}
document.querySelectorAll('.js-add-card').forEach(b=>b.addEventListener('click',()=>{
 const col=b.closest('.kb-col');taskMode='add';taskId='';
 document.getElementById('dlg-task-title').textContent='添加任务';
 document.getElementById('task-title').value='';
 document.getElementById('task-status').value='in_progress';
 document.getElementById('task-content').value='';
 resetDelivs([]);
 document.getElementById('task-note').value='';
 document.getElementById('task-note-wrap').hidden=true;
 document.getElementById('task-hide-btn').hidden=true;
 document.getElementById('task-err').textContent='';
 if(col.dataset.kind==='ext')setColSelect('external','external');
 else if(col.dataset.kind==='stage')setColSelect('internal',col.dataset.key);
 else setColSelect('internal','misc');
 dlgTask.showModal();}));
document.querySelectorAll('.js-edit-task').forEach(b=>b.addEventListener('click',()=>{
 const c=b.closest('.kb-card');taskMode='update';taskId=c.dataset.id;
 document.getElementById('dlg-task-title').textContent='编辑卡片 · '+taskId;
 document.getElementById('task-title').value=c.dataset.title;
 document.getElementById('task-status').value=c.dataset.st;
 document.getElementById('task-content').value=c.dataset.content||'';
 let list=[];try{list=JSON.parse(c.dataset.deliverables||'[]');}catch(_){}
 resetDelivs(list);
 document.getElementById('task-note').value='';
 document.getElementById('task-note-wrap').hidden=false;
 document.getElementById('task-hide-btn').hidden=false;
 document.getElementById('task-err').textContent='';
 setColSelect(c.dataset.scope,c.dataset.unit);
 dlgTask.showModal();}));
formTask?.addEventListener('submit',async e=>{
 e.preventDefault();
 try{
  const [scope,key]=document.getElementById('task-col').value.split('|');
  const title=document.getElementById('task-title').value.trim();
  const status=document.getElementById('task-status').value;
  const content=document.getElementById('task-content').value.trim();
  const deliverables=collectDelivs();
  const note=document.getElementById('task-note').value.trim();
  if(taskMode==='add'){
   await api('/api/tasks',{title,unit:key,scope,status,content,deliverables});
  }else{
   const body={title,unit:key,scope,status,content,deliverables};
   if(note)body.note=note;
   await api('/api/tasks/'+encodeURIComponent(taskId)+'/update',body);
  }
  location.reload();
 }catch(err){document.getElementById('task-err').textContent=err.message;}});
document.getElementById('task-hide-btn')?.addEventListener('click',async()=>{
 if(!taskId)return;
 try{await api('/api/tasks/'+encodeURIComponent(taskId)+'/update',{scope:'hidden'});location.reload();}
 catch(err){document.getElementById('task-err').textContent=err.message;}});
document.querySelectorAll('.js-hide-task').forEach(b=>b.addEventListener('click',async()=>{
 const c=b.closest('.kb-card');
 try{await api('/api/tasks/'+encodeURIComponent(c.dataset.id)+'/update',{scope:'hidden'});location.reload();}
 catch(err){alert(err.message);}}));
document.querySelectorAll('.js-restore-task').forEach(b=>b.addEventListener('click',async()=>{
 try{await api('/api/tasks/'+encodeURIComponent(b.dataset.id)+'/update',{scope:'internal'});location.reload();}
 catch(err){alert(err.message);}}));
let dragCardId='',dragColKey='';
function clearDropMarks(){
 document.querySelectorAll('.kb-col').forEach(x=>x.classList.remove('drop-over','col-drop-left','col-drop-right'));}
document.querySelectorAll('.kb-card[draggable="true"]').forEach(c=>{
 c.addEventListener('dragstart',e=>{e.stopPropagation();dragCardId=c.dataset.id;dragColKey='';
  c.classList.add('is-dragging');e.dataTransfer.effectAllowed='move';e.dataTransfer.setData('text/plain',dragCardId);});
 c.addEventListener('dragend',()=>{dragCardId='';c.classList.remove('is-dragging');clearDropMarks();});});
document.querySelectorAll('.kb-col[data-kind="stage"] .kb-head[draggable="true"]').forEach(h=>{
 h.addEventListener('dragstart',e=>{
  if(e.target.closest('button')){e.preventDefault();return;}
  const col=h.closest('.kb-col');dragColKey=col.dataset.key;dragCardId='';
  col.classList.add('is-col-dragging');e.dataTransfer.effectAllowed='move';e.dataTransfer.setData('text/plain',dragColKey);});
 h.addEventListener('dragend',()=>{dragColKey='';
  document.querySelectorAll('.kb-col.is-col-dragging').forEach(x=>x.classList.remove('is-col-dragging'));
  clearDropMarks();});});
document.querySelectorAll('.kb-col').forEach(col=>{
 col.addEventListener('dragover',e=>{
  if(dragCardId){e.preventDefault();col.classList.add('drop-over');return;}
  if(dragColKey&&col.dataset.kind==='stage'&&col.dataset.key!==dragColKey){
   e.preventDefault();
   const r=col.getBoundingClientRect(),left=e.clientX<r.left+r.width/2;
   col.classList.toggle('col-drop-left',left);
   col.classList.toggle('col-drop-right',!left);}});
 col.addEventListener('dragleave',e=>{
  if(!col.contains(e.relatedTarget))col.classList.remove('drop-over','col-drop-left','col-drop-right');});
 col.addEventListener('drop',async e=>{
  e.preventDefault();
  const isLeft=col.classList.contains('col-drop-left');
  clearDropMarks();
  if(dragCardId){
   const tid=dragCardId;dragCardId='';
   const body=col.dataset.kind==='ext'?{scope:'external'}:
              (col.dataset.kind==='stage'?{scope:'internal',unit:col.dataset.key}:{scope:'internal',unit:'misc'});
   try{await api('/api/tasks/'+encodeURIComponent(tid)+'/update',body);location.reload();}
   catch(err){alert(err.message);}
   return;}
  if(dragColKey&&col.dataset.kind==='stage'&&col.dataset.key!==dragColKey){
   const src=dragColKey,dst=col.dataset.key;dragColKey='';
   const keys=[...document.querySelectorAll('.kb-col[data-kind="stage"]')].map(x=>x.dataset.key);
   const filtered=keys.filter(k=>k!==src);
   const di=filtered.indexOf(dst);
   if(di<0)return;
   filtered.splice(isLeft?di:di+1,0,src);
   if(filtered.join('\n')===keys.join('\n'))return;
   try{await api('/api/stages',{action:'reorder',keys:filtered});location.reload();}
   catch(err){alert(err.message);}}});});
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
        if task["parent"] in tasks:
            parent_html = (f' <span class="meta">父任务 '
                           f'<a href="{esc(task["parent"])}.html">{esc(task["parent"])}</a></span>')
        else:
            parent_html = f' <span class="meta">父任务 {esc(task["parent"])}</span>'
    header = (
        f'<h1>{esc(task["title"])}</h1>'
        f'<div class="kc-pills" style="margin-top:4px">'
        f'<span class="chip c-{st}">{STATUS_ZH.get(st, st)}</span>'
        f'<span class="kc-pill is-mod" title="所属模块">{esc(mod_label)}</span>'
        f'<span class="meta">{esc(tid)} · {esc(task["unit"])}'
        f' · {esc(task["ts0"])} ~ {esc(task["ts1"])}{parent_html}</span></div>')

    parts: list[str] = []
    if (task.get("content") or "").strip():
        parts.append(f'<h2>内容</h2><div class="card" style="white-space:pre-line">{esc(task["content"])}</div>')

    delivs = _effective_deliverables(task)
    if delivs:
        d_links = "".join(_deliverable_link_html(d) for d in delivs)
        parts.append(f'<h2>交付物链接</h2><div class="card"><div class="deliv-list">{d_links}</div></div>')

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
    the human -- the agent records decisions, it never makes them), warn on
    jargon (discipline: plain words first)."""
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
        st = _norm_status(e.get("state", ""))
        p = STATUS_ZH.get(st, st)
        return f'{p}（{e["note"]}）' if e.get("note") else p
    if e["type"] == "option":
        return f'{e.get("option_id", "")} · {e.get("text", "")}'
    if e["type"] == "link":
        return f'→ {e.get("to", "")} · {e.get("why", "")}'
    if e["type"] == "task.update":
        parts = []
        for k in ("title", "unit", "scope", "purpose", "content"):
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
    """Single unified Kanban board: module columns with drag-and-drop, 5-field
    task cards, inline CRUD, and a collapsed recovery panel for hidden tasks.
    Cards T-*.html keep the per-task deep dive."""
    visible = [t for t in tasks.values() if t.get("scope") != "hidden"]
    hidden_tasks = [t for t in tasks.values() if t.get("scope") == "hidden"]
    counts = {s: sum(1 for t in visible if t["status"] == s) for s in STATUSES}
    chips = "".join(
        f'<button class="s-count" type="button" data-st="{s}" title="按状态筛选">'
        f'<i class="sdot" style="background:{STATUS_DOT[s]}"></i>{STATUS_ZH[s]} {counts[s]}</button>'
        for s in STATUSES)
    header = "<h1>进展看板</h1>"
    if goal:
        header += f'<div class="goal">{esc(goal)}</div>'
    header += f'<div class="s-counts">{chips}</div>'
    body = (bar_html(hidden_count=len(hidden_tasks))
            + kanban_board(tasks, stages)
            + _hidden_panel_html(hidden_tasks)
            + _edit_dialogs_html(stages)
            + SCRIPT)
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
    s.add_argument("--state", choices=STATUSES, help="initial status (default: in_progress)")
    s.add_argument("--deliverable", action="append", dest="deliverables",
                   help="交付物链接，格式：名称|路径或URL 或直接填路径/URL，可重复")
    s.add_argument("--scope", choices=("internal", "external", "hidden"), dest="scope",
                   help="internal=本项目（默认） external=另一项目的线 hidden=非业务开发/目录整理，不进看板视图")
    with_by(s)

    s = at.add_parser("update")
    with_task(s)
    s.add_argument("--title")
    s.add_argument("--unit")
    s.add_argument("--purpose")
    s.add_argument("--content")
    s.add_argument("--deliverable", action="append", dest="deliverables",
                   help="交付物链接，格式：名称|路径或URL 或直接填路径/URL，可重复（替换原列表）")
    s.add_argument("--clear-deliverables", action="store_true", dest="clear_deliverables",
                   help="清空交付物列表")
    s.add_argument("--scope", choices=("internal", "external", "hidden"), dest="scope",
                   help="internal=本项目 external=项目外 hidden=隐藏（不进看板视图）")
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
    s.add_argument("--scope", choices=("internal", "external", "hidden"), dest="scope",
                   help="re-affirm scope: external=项目外列 hidden=非业务开发，不进看板视图")
    with_by(s)

    s = at.add_parser("note")
    with_task(s)
    s.add_argument("--text", required=True)
    with_by(s)

PAYLOAD_KEYS = {
    "update": ("title", "unit", "scope", "purpose", "content"),
    "obs": ("text", "evidence"),
    "finding": ("text", "evidence", "kind"),
    "option": ("option_id", "text", "effect", "cost", "ref"),
    "decision": ("chosen", "rationale", "paper_line", "system_line", "supersedes"),
    "impact": ("text",),
    "link": ("to", "why"),
    "status": ("state", "note", "method_doc", "scope"),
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
        for k in ("parent", "purpose", "input", "action", "output", "scope", "content"):
            v = getattr(args, k, None)
            if v:
                ev[k] = v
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
            if v is not None and (v != "" or args.etype == "update" and k in ("unit", "purpose", "content")):
                ev[k] = v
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
    check_gates(ev, load_wordlists(REPO_ROOT), getattr(args, "raw", False),
                getattr(args, "user_approved", False))
    append_event(root, ev)
    if args.etype == "task" and getattr(args, "state", None) and args.state != "in_progress":
        append_event(root, {"ts": ts, "by": args.by, "task": task_id,
                            "type": "status", "state": args.state})
    render_views(root)
    inner_git_commit(root, f"{ev['type']} {task_id}")
    _update_runlog_marker(REPO_ROOT, root)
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
            path = unquote(urlparse(self.path).path)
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
    scope = str(body.get("scope") or "internal").strip()
    if scope not in ("internal", "external", "hidden"):
        raise ValueError(f"非法 scope：{scope}")
    status = _norm_status(str(body.get("status") or "in_progress").strip())
    if status not in STATUSES:
        raise ValueError(f"非法状态：{status}")
    purpose = str(body.get("purpose") or "").strip()
    content = str(body.get("content") or "").strip()
    delivs = [_parse_deliverable(d) for d in (body.get("deliverables") or [])]
    lock = _acquire_add_lock(root)
    try:
        ts = now_ts()
        task_id = next_task_id(root, ts)
        ev = {"ts": ts, "by": "human", "task": task_id, "type": "task.new",
              "title": title, "unit": unit}
        if scope != "internal":
            ev["scope"] = scope
        if purpose:
            ev["purpose"] = purpose
        if content:
            ev["content"] = content
        if delivs:
            ev["deliverables"] = delivs
        append_event(root, ev)
        if status != "in_progress":
            append_event(root, {"ts": ts, "by": "human", "task": task_id,
                                "type": "status", "state": status})
        render_views(root)
        inner_git_commit(root, f"task.new {task_id}")
        return task_id
    finally:
        lock.unlink(missing_ok=True)


def _api_update_task(root: Path, task_id: str, body: dict) -> None:
    lock = _acquire_add_lock(root)
    try:
        tasks = build_tasks(load_events(root))
        if task_id not in tasks:
            raise ValueError(f"未知任务：{task_id}")
        task = tasks[task_id]
        ts = now_ts()
        upd: dict = {}
        if "title" in body:
            t = str(body["title"] or "").strip()
            if not t:
                raise ValueError("标题不能为空")
            if t != task["title"]:
                upd["title"] = t
        if "unit" in body and body["unit"] is not None:
            u = str(body["unit"]).strip()
            if u != task["unit"]:
                upd["unit"] = u
        if "scope" in body and body["scope"] is not None:
            sc = str(body["scope"]).strip()
            if sc not in ("internal", "external", "hidden"):
                raise ValueError(f"非法 scope：{sc}")
            if sc != (task.get("scope") or "internal"):
                upd["scope"] = sc
        if "purpose" in body and body["purpose"] is not None:
            p = str(body["purpose"]).strip()
            if p != (task["contract"].get("purpose") or ""):
                upd["purpose"] = p
        if "content" in body and body["content"] is not None:
            c = str(body["content"]).strip()
            if c != (task.get("content") or ""):
                upd["content"] = c
        if "deliverables" in body and body["deliverables"] is not None:
            if not isinstance(body["deliverables"], list):
                raise ValueError("交付物必须是列表")
            norm_delivs = [_parse_deliverable(d) for d in body["deliverables"]]
            if norm_delivs != (task.get("deliverables") or []):
                upd["deliverables"] = norm_delivs
        if upd:
            append_event(root, {"ts": ts, "by": "human", "task": task_id,
                                "type": "task.update", **upd})
        note = str(body.get("note") or "").strip()
        status_written = False
        if "status" in body and body["status"] is not None:
            st = _norm_status(str(body["status"]).strip())
            if st not in STATUSES:
                raise ValueError(f"非法状态：{st}")
            if st != task["status"]:
                sev = {"ts": ts, "by": "human", "task": task_id, "type": "status", "state": st}
                if note:
                    sev["note"] = note
                append_event(root, sev)
                status_written = True
        if note and not status_written:
            append_event(root, {"ts": ts, "by": "human", "task": task_id,
                                "type": "note", "text": note})
        if upd or status_written or note:
            render_views(root)
            inner_git_commit(root, f"update {task_id}")
    finally:
        lock.unlink(missing_ok=True)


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
        if not ('"type":"user"' in line or '"type": "user"' in line
                or '"type":"assistant"' in line or '"type": "assistant"' in line):
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if entry.get("type") not in ("user", "assistant"):
            continue
        content = (entry.get("message") or {}).get("content")
        if isinstance(content, str):
            texts.append(content)
        elif isinstance(content, list):
            texts.append(" ".join(p.get("text", "") for p in content
                                  if isinstance(p, dict) and p.get("type") == "text"))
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
    tp = str(hook.get("transcript_path") or "") or newest_transcript(REPO_ROOT)
    reason = should_nudge(transcript_signals(tp), age)
    if reason:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("1", encoding="utf-8")
        print(json.dumps({"decision": "block", "reason": f"[why] {reason}"}, ensure_ascii=False))

def run_brief(root: Path) -> None:
    """Open tasks (not done, not hidden) + RUNLOG drift, for session-start injection; silent when none."""
    lines: list[str] = []
    if chain_file(root).exists():
        tasks = build_tasks(load_events(root))
        open_tasks = [t for t in tasks.values() if t.get("scope") != "hidden" and t["status"] != "done"]
        if open_tasks:
            lines.append("[why] 未结任务（决策发生即记账 add … --task @last；落账凭 [why] 回执即完成，"
                         "勿在回复里另写落账总结；视图 .whylog/view/index.html）")
            for t in sorted(open_tasks, key=lambda x: x["ts1"], reverse=True)[:5]:
                lines.append(f"- {t['title']}（{t['id']}）[{STATUS_ZH[t['status']]}] "
                             f"单位 {t['unit']} 最后活动 {t['ts1']}")
    lines += _runlog_drift(REPO_ROOT, root)
    if lines:
        print("\n".join(lines))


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

    wired = {"SessionStart": "brief", "Stop": "nudge"}
    sp = repo_root / ".claude" / "settings.json"
    missing = list(wired)
    if sp.exists():
        try:
            hooks = json.loads(sp.read_text(encoding="utf-8")).get("hooks", {})
            missing = [ev for ev, needle in wired.items()
                       if not any(needle in h.get("command", "")
                                  for grp in hooks.get(ev, []) for h in grp.get("hooks", []))]
        except json.JSONDecodeError:
            warn(".claude/settings.json invalid JSON -- hooks state unknown")
    if missing:
        warn(f"hooks not wired: {', '.join(missing)} (brief/nudge automation off -- see README)")
    else:
        ok("hooks wired: SessionStart brief + Stop nudge")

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

    print(f"[why] doctor: {'FAIL' if fails else 'PASS'}" + (f" ({fails} failing)" if fails else ""))
    if fails:
        raise SystemExit(1)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(
        prog="render_tasklog.py",
        description="Append-only exploration/decision event log with HTML views (see module docstring).")
    parser.add_argument("--root", type=Path, default=REPO_ROOT / ".whylog",
                        help="store root dir (default: <repo>/.whylog)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    build_add_parser(sub.add_parser("add", help="append an event (validates, re-renders, inner-git commits)"))
    build_stage_parser(sub.add_parser("stage", help="manage Kanban module columns in configs/tasklog/config.json"))
    rp = sub.add_parser("render", help="regenerate all HTML views")
    rp.add_argument("--open", action="store_true", help="open index.html in the browser (macOS)")
    sv = sub.add_parser("serve", help="serve the local Kanban board (Ctrl-C to stop)")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8765)
    sv.add_argument("--open", action="store_true", help="open the Kanban board in the browser (macOS)")
    sub.add_parser("brief", help="print open tasks + RUNLOG drift (for SessionStart hook injection)")
    sub.add_parser("nudge", help="Stop hook: remind once on unlogged decision signals (reads hook JSON on stdin)")
    sub.add_parser("doctor", help="one-shot health check: store/views/hooks/config/goal/lock")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    if args.cmd == "add":
        run_add(root, args)
    elif args.cmd == "stage":
        run_stage(root, args)
    elif args.cmd == "serve":
        run_serve(root, args)
    elif args.cmd == "brief":
        run_brief(root)
    elif args.cmd == "nudge":
        run_nudge(root)
    elif args.cmd == "doctor":
        run_doctor(root, REPO_ROOT)
    else:
        run_render(root, args)

if __name__ == "__main__":
    main()
