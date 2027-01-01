"""Smoke tests for scripts/render_tasklog.py (event append, validation, render+rotation)."""
import importlib.util
import json
import re
from datetime import datetime
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "render_tasklog.py"


def _load():
    spec = importlib.util.spec_from_file_location("render_tasklog", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mod = _load()


def test_append_and_load_roundtrip(tmp_path):
    root = tmp_path / "tasklog"
    mod.append_event(root, {"ts": "2026-10-19T10:00", "by": "human", "task": "T-20261019-1",
                            "type": "task.new", "title": "t", "unit": "u"})
    mod.append_event(root, {"ts": "2026-10-19T10:05", "by": "claude-code",
                            "task": "T-20261019-1", "type": "obs", "text": "phenomenon"})
    events = mod.load_events(root)
    assert [e["type"] for e in events] == ["task.new", "obs"]
    assert events[1]["text"] == "phenomenon"
    assert mod.build_tasks(events)["T-20261019-1"]["title"] == "t"


def test_event_for_unknown_task_rejected(tmp_path):
    events = [{"ts": "2026-10-19T10:00", "by": "human", "task": "T-20261019-9",
               "type": "obs", "text": "x"}]
    with pytest.raises(SystemExit):
        mod.build_tasks(events)


def test_render_reads_handwritten_chain_and_appends(tmp_path):
    root = tmp_path / "tasklog"
    root.mkdir(parents=True)
    (root / "chain.jsonl").write_text(
        json.dumps({"ts": "2026-06-01T09:00", "by": "human", "task": "T-20260601-1",
                    "type": "task.new", "title": "旧任务", "unit": "u"}, ensure_ascii=False) + "\n",
        encoding="utf-8")
    mod.append_event(root, {"ts": "2026-10-19T10:00", "by": "human", "task": "T-20261019-1",
                            "type": "task.new", "title": "新任务", "unit": "u"})
    written = mod.render_views(root)
    assert {"index.html", "T-20260601-1.html", "T-20261019-1.html"} <= {p.name for p in written}
    index = (root / "view" / "index.html").read_text(encoding="utf-8")
    assert "旧任务" in index and "新任务" in index
    raw = (root / "chain.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(raw) == 2                                   # append lands in the same single file


def test_brief_lists_open_tasks_only(tmp_path, capsys):
    root = tmp_path / "tasklog"
    mod.append_event(root, {"ts": "2026-10-19T10:00", "by": "human", "task": "T-20261019-1",
                            "type": "task.new", "title": "未结", "unit": "u"})
    mod.append_event(root, {"ts": "2026-10-19T10:01", "by": "human", "task": "T-20261019-2",
                            "type": "task.new", "title": "已完成", "unit": "u"})
    mod.append_event(root, {"ts": "2026-10-19T10:02", "by": "human", "task": "T-20261019-2",
                            "type": "status", "state": "done"})
    mod.run_brief(root)
    out = capsys.readouterr().out
    assert "T-20261019-1" in out and "未结" in out
    assert "未结（T-20261019-1）" in out                    # title first, id in parens (human-facing)
    assert "T-20261019-2" not in out
    mod.run_brief(tmp_path / "empty")  # no store at all -> silent
    assert capsys.readouterr().out == ""


def test_task_tree_attaches_options_to_causes():
    events = [
        {"ts": "2026-10-19T10:00", "by": "human", "task": "T-1", "type": "task.new",
         "title": "t", "unit": "u"},
        {"ts": "2026-10-19T10:01", "by": "human", "task": "T-1", "type": "obs", "text": "问题"},
        {"ts": "2026-10-19T10:02", "by": "human", "task": "T-1", "type": "finding", "text": "原因一",
         "evidence": "fig.pdf"},
        {"ts": "2026-10-19T10:03", "by": "human", "task": "T-1", "type": "option",
         "option_id": "A", "text": "治因一", "ref": "2026-10-19T10:02"},
        {"ts": "2026-10-19T10:04", "by": "human", "task": "T-1", "type": "option",
         "option_id": "Z", "text": "全局方案"},
    ]
    tasks = mod.build_tasks(events)
    html = mod.task_node(tasks["T-1"], tasks)
    i_cause, i_opt = html.index("原因一"), html.index("治因一")
    assert i_cause < i_opt                                   # ref'd option nests under its cause
    assert html.index('<ul class="tree">', i_cause) < i_opt  # inside a sublist after the cause
    assert "全局方案" in html                                # unref'd option stays at task root
    assert 'class="evd"' in html and "fig.pdf" in html        # evidence surfaces in tree rows


def test_options_grouped_under_single_problem():
    events = [
        {"ts": "2026-10-17T15:00", "by": "h", "task": "T-1", "type": "task.new",
         "title": "t", "unit": "1-risk/x"},
        {"ts": "2026-10-17T15:01", "by": "h", "task": "T-1", "type": "obs", "text": "问题"},
        {"ts": "2026-10-17T15:02", "by": "h", "task": "T-1", "type": "finding",
         "text": "原因", "kind": "cause"},
        {"ts": "2026-10-17T15:03", "by": "h", "task": "T-1", "type": "option",
         "option_id": "A", "text": "甲"},
        {"ts": "2026-10-17T15:04", "by": "h", "task": "T-1", "type": "option",
         "option_id": "B", "text": "乙"},
        {"ts": "2026-10-17T15:05", "by": "h", "task": "T-1", "type": "option",
         "option_id": "C", "text": "丙"},
        {"ts": "2026-10-17T15:06", "by": "h", "task": "T-1", "type": "decision",
         "chosen": "B", "rationale": "选乙"},
        {"ts": "2026-10-17T15:07", "by": "h", "task": "T-1", "type": "status", "state": "pending_review"},
    ]
    tasks = mod.build_tasks(events)
    html = mod.task_node(tasks["T-1"], tasks)
    seq = ['tag t-obs">问题', 'k-cause">原因', "3 个备选", "A ·", "B ·", "C ·",
           'tag t-decision">裁决', "选乙", 'tag t-status">状态']
    pos = [html.index(x) for x in seq]
    assert pos == sorted(pos)                                # full chain nests under the problem
    assert "3 个备选" in html                                 # options collapsed into one node


def test_backfill_ts_controls_id_date(tmp_path):
    root = tmp_path / "tasklog"
    mod.append_event(root, {"ts": "2026-10-17T21:00", "by": "claude-code", "task": "T-20261017-1",
                            "type": "task.new", "title": "旧", "unit": "u"})
    assert mod.next_task_id(root, "2026-10-17T21:30") == "T-20261017-2"
    assert mod.next_task_id(root).startswith(f"T-{datetime.now().strftime('%Y')}")  # no ts -> today
    assert mod.norm_ts(None)                                # None -> now, no error
    with pytest.raises(SystemExit):
        mod.norm_ts("2026-10-17 21:00")                     # space instead of T


def test_index_kanban_groups_by_stage_and_orders_columns():
    events = [
        {"ts": "2026-10-01T10:00", "by": "h", "task": "T-1", "type": "task.new",
         "title": "韧性卡", "unit": "2-resilience/metrics"},
        {"ts": "2026-10-02T10:00", "by": "h", "task": "T-2", "type": "task.new",
         "title": "风险后", "unit": "1-risk/quant"},
        {"ts": "2026-09-01T10:00", "by": "h", "task": "T-3", "type": "task.new",
         "title": "风险前", "unit": "1-risk/quant"},
        {"ts": "2026-10-03T10:00", "by": "h", "task": "T-4", "type": "task.new",
         "title": "杂项", "unit": "misc"},
    ]
    stages = [("0-network", "网络层"), ("1-risk", "风险量化"), ("2-resilience", "韧性量化")]
    html = mod.index_page(mod.build_tasks(events), stages, goal="研究目标一句话")
    assert "研究目标一句话" in html                                  # charter goal on index
    col_order = [html.index(s) for s in ("未分组", "网络层", "风险量化", "韧性量化")]
    assert col_order == sorted(col_order)                            # ungrouped left, then configured stages (incl. empty)
    assert html.index("风险后") < html.index("风险前")                # newer activity rises to top within column
    assert "杂项" in html and "暂无任务" in html                      # ungrouped card + empty stage placeholder


def test_board_columns_autoderive_without_config():
    events = [
        {"ts": "2026-10-01T10:00", "by": "h", "task": "T-1", "type": "task.new",
         "title": "a", "unit": "2-resilience/x"},
        {"ts": "2026-10-02T10:00", "by": "h", "task": "T-2", "type": "task.new",
         "title": "b", "unit": "1-risk/y"},
        {"ts": "2026-10-03T10:00", "by": "h", "task": "T-3", "type": "task.new",
         "title": "c", "unit": "misc"},
    ]
    labels = [c["label"] for c in mod.board_columns(mod.build_tasks(events), [])]
    assert labels == ["1-risk", "2-resilience", "misc"]              # numeric prefixes first, zero config


def test_board_columns_strips_docs_prefix():
    events = [{"ts": "2026-10-01T10:00", "by": "h", "task": "T-1", "type": "task.new",
               "title": "a", "unit": "docs/1-risk/quant/x"}]
    cols = mod.board_columns(mod.build_tasks(events), [("1-risk", "风险量化")])
    assert cols[0]["label"] == "风险量化" and len(cols[0]["tasks"]) == 1  # docs/ prefix tolerated


def test_load_goal_reads_agents_md_first_paragraph(tmp_path):
    (tmp_path / "AGENTS.md").write_text(
        "# t\n\n## 项目概况\n\n研究**目标**一句话：\n\n后续段落不取。\n\n## 其他\n", encoding="utf-8")
    assert mod.load_goal(tmp_path) == "研究目标一句话"
    assert mod.load_goal(tmp_path / "nope") == ""                  # missing file -> silent


def test_add_lock_blocks_second_holder(tmp_path):
    root = tmp_path / "tasklog"
    lock = mod._acquire_add_lock(root)
    assert lock.exists()
    with pytest.raises(SystemExit):
        mod._acquire_add_lock(root)                                # live holder -> refuse
    lock.unlink()
    assert mod._acquire_add_lock(root) is not None                 # released -> re-acquirable


def test_runlog_drift_reports_only_above_threshold(tmp_path):
    repo = tmp_path / "repo"
    (repo / "docs" / "u").mkdir(parents=True)
    rl = repo / "docs" / "u" / "RUNLOG.md"
    rl.write_text("x\n" * 10, encoding="utf-8")
    mod._update_runlog_marker(repo, tmp_path)                      # seed at 10 lines
    assert mod._runlog_drift(repo, tmp_path) == []
    rl.write_text("x\n" * 35, encoding="utf-8")                    # +25 lines
    msgs = mod._runlog_drift(repo, tmp_path)
    assert len(msgs) == 1 and "+25 行" in msgs[0]


def test_should_nudge_requires_keyword_and_stale_ledger():
    assert mod.should_nudge("裁决：选定方案 B", 9999) is not None
    assert mod.should_nudge("改了个 typo", 9999) is None           # no decision signal
    assert mod.should_nudge("裁决：选定方案 B", 60) is None        # ledger fresh -> silent
    assert mod.should_nudge("", None) is None                      # no signal source -> silent


def test_transcript_signals_extracts_text_messages(tmp_path):
    tp = tmp_path / "session.jsonl"
    tp.write_text(
        '{"type":"user","message":{"content":"我们敲定方案 B 吧"}}\n'
        '{"type":"assistant","message":{"content":[{"type":"text","text":"好的，已选定 B"}]}}\n'
        '{"type":"system","message":{"content":"meta 裁决"}}\n'
        'partial-garbage-line\n', encoding="utf-8")
    sig = mod.transcript_signals(str(tp))
    assert "敲定" in sig and "选定 B" in sig
    assert "meta 裁决" not in sig                    # non-conversation lines skipped
    assert mod.transcript_signals(str(tmp_path / "nope.jsonl")) == ""


def test_add_gates_trivial_reject_and_jargon_warn(capsys):
    wl = {"trivial": ["排版", "对齐"], "jargon": {"通道": "一套报道热度统计"}}
    with pytest.raises(SystemExit):
        mod.check_gates({"type": "obs", "text": "调整了卡片对齐"}, wl, raw=False)
    mod.check_gates({"type": "obs", "text": "调整对齐，但裁决：选定新布局"}, wl, raw=False)  # decision word passes
    mod.check_gates({"type": "obs", "text": "调整了卡片对齐"}, wl, raw=True)                 # raw bypass
    capsys.readouterr()
    mod.check_gates({"type": "obs", "text": "通道合并"}, wl, raw=False)                      # jargon warns only
    assert "白话提醒" in capsys.readouterr().out


def test_doctor_passes_on_healthy_store(tmp_path, capsys):
    repo = tmp_path / "repo"
    (repo / "configs" / "tasklog").mkdir(parents=True)
    (repo / "configs" / "tasklog" / "config.json").write_text(
        '{"stages": [["1-risk", "风险"]], "wordlists": {"trivial": ["排版"], "jargon": {}}}',
        encoding="utf-8")
    (repo / ".claude").mkdir()
    (repo / ".claude" / "settings.json").write_text(
        '{"hooks": {"SessionStart": [{"hooks": [{"command": "render_tasklog.py brief"}]}],'
        ' "Stop": [{"hooks": [{"command": "render_tasklog.py nudge"}]}]}}', encoding="utf-8")
    (repo / "AGENTS.md").write_text("# t\n\n## 项目概况\n\n目标。\n", encoding="utf-8")
    root = repo / ".whylog"
    mod.append_event(root, {"ts": "2026-10-20T06:00", "by": "h", "task": "T-20261020-1",
                            "type": "task.new", "title": "t", "unit": "u"})
    mod.run_doctor(root, repo)                              # no SystemExit on a healthy store
    out = capsys.readouterr().out
    assert "PASS" in out and "1 events, 1 tasks" in out and "hooks wired" in out


def test_doctor_fails_on_corrupt_store(tmp_path, capsys):
    root = tmp_path / "whylog"
    root.mkdir()
    (root / "chain.jsonl").write_text('{"broken\n', encoding="utf-8")
    with pytest.raises(SystemExit):
        mod.run_doctor(root, tmp_path)
    out = capsys.readouterr().out
    assert "[FAIL]" in out and "invalid JSON" in out


def test_transcript_signals_full_file_no_loss(tmp_path):
    tp = tmp_path / "session.jsonl"
    pad = '{"type":"assistant","message":{"content":[{"type":"text","text":"填充行"}]}}\n' * 6000
    tp.write_text('{"type":"user","message":{"content":"早期敲定方案 B"}}\n' + pad, encoding="utf-8")
    sig = mod.transcript_signals(str(tp))
    assert "敲定方案 B" in sig                    # early line still seen: no tail-window loss


def test_decision_gate_requires_user_attestation():
    wl = {}
    dec = {"type": "decision", "by": "claude-code", "chosen": "B", "rationale": "r"}
    with pytest.raises(SystemExit):
        mod.check_gates(dec, wl, raw=False)                  # agent self-ruling rejected
    mod.check_gates(dec, wl, raw=False, user_approved=True)  # attested record passes
    mod.check_gates({**dec, "by": "human"}, wl, raw=False)   # human decides, no attestation
    mod.check_gates(dec, wl, raw=True)                       # --raw explicit override


def test_finding_kinds_render_closed_triad_badges():
    tasks = mod.build_tasks([
        {"ts": "2026-10-01T10:00", "by": "h", "task": "T-1", "type": "task.new",
         "title": "t", "unit": "u"},
        {"ts": "2026-10-01T10:01", "by": "h", "task": "T-1", "type": "finding",
         "text": "调研结果", "kind": "survey"},
        {"ts": "2026-10-01T10:02", "by": "h", "task": "T-1", "type": "finding", "text": "旧发现"},
    ])
    html = mod.task_node(tasks["T-1"], tasks)
    assert 'k-survey">调研' in html                # kind badge (closed triad)
    assert '">发现</span>' in html                  # legacy no-kind falls back to 发现


def test_index_roots_stage_question_and_chains_events():
    events = [
        {"ts": "2026-08-11T09:00", "by": "h", "task": "T-1", "type": "task.new",
         "title": "GPR 44国缺口", "unit": "1-risk/x"},
        {"ts": "2026-08-11T09:10", "by": "h", "task": "T-1", "type": "obs", "text": "GPR 只覆盖 44 国"},
        {"ts": "2026-08-11T09:20", "by": "h", "task": "T-1", "type": "decision",
         "chosen": "B", "rationale": "走 GDELT 扩展"},
    ]
    html = mod.index_page(mod.build_tasks(events),
                          [("1-risk", "风险量化", "如何量化地缘政治风险？")])
    assert "如何量化地缘政治风险？" in html                    # founding question roots the chain
    assert 'tag t-obs">问题' in html and 'tag t-decision">裁决' in html
    assert "走 GDELT 扩展" in html and 'href="T-1.html"' in html


def test_index_chain_shows_link_nodes_and_inbound_markers():
    events = [
        {"ts": "2026-10-01T10:00", "by": "h", "task": "T-1", "type": "task.new",
         "title": "父任务", "unit": "u"},
        {"ts": "2026-10-02T10:00", "by": "h", "task": "T-2", "type": "task.new",
         "title": "调整父任务", "unit": "u"},
        {"ts": "2026-10-02T11:00", "by": "h", "task": "T-2", "type": "link",
         "to": "T-1", "why": "口径调整"},
    ]
    html = mod.index_page(mod.build_tasks(events), [])
    assert 't-link">衔接' in html and "口径调整" in html        # link events surface as chain nodes
    assert "↩1" in html                                         # inbound marker on the divider


def test_index_kanban_cards_five_fields_and_quadrants():
    events = [
        {"ts": "2026-10-01T10:00", "by": "h", "task": "T-1", "type": "task.new",
         "title": "正式交付任务", "unit": "1-risk/quant/extended-gpr", "tier": "deliverable",
         "content": "完成 240 国月度风险面板构建",
         "deliverables": [{"label": "风险热力图", "url": "outputs/risk_map.html"}]},
        {"ts": "2026-10-01T11:00", "by": "h", "task": "T-1", "type": "status",
         "state": "done"},
        {"ts": "2026-10-02T10:00", "by": "h", "task": "T-2", "type": "task.new",
         "title": "探索已完成任务", "unit": "1-risk/b", "purpose": "探索备用口径", "tier": "spike"},
        {"ts": "2026-10-02T11:00", "by": "h", "task": "T-2", "type": "finding",
         "kind": "survey", "text": "已有 44 国基线", "evidence": "https://example.com/doc"},
        {"ts": "2026-10-02T12:00", "by": "h", "task": "T-2", "type": "status",
         "state": "done"},
        {"ts": "2026-10-03T10:00", "by": "h", "task": "T-3", "type": "task.new",
         "title": "计划要做任务", "unit": "1-risk/c", "parent": "T-1", "tier": "spike"},
        {"ts": "2026-10-03T12:00", "by": "h", "task": "T-3", "type": "link",
         "to": "T-2", "why": "复用结论"},
        {"ts": "2026-10-04T10:00", "by": "h", "task": "T-4", "type": "task.new",
         "title": "想过未落地任务", "unit": "misc/x", "tier": "spike"},
        {"ts": "2026-10-04T11:00", "by": "h", "task": "T-4", "type": "status",
         "state": "shelved"},
    ]
    tasks = mod.build_tasks(events)
    html = mod.index_page(tasks, [("1-risk", "风险量化", "如何量化地缘政治风险？")])
    assert 'class="kb-board"' in html
    assert "如何量化地缘政治风险？" in html
    assert "正式交付 1" in html and "探索已完成 1" in html
    assert "计划要做 1" in html and "想过未落地 1" in html
    assert 'class="kc-pill is-mod" title="所属模块">风险量化</span>' in html
    assert "extended-gpr</span>" in html
    assert "完成 240 国月度风险面板构建" in html
    assert 'href="../../outputs/risk_map.html"' in html
    assert 'data-rel="outputs/risk_map.html"' in html
    assert "风险热力图" in html
    assert "调研：</span>已有 44 国基线" in html
    assert 'href="https://example.com/doc"' in html
    assert 'data-quad="delivered"' in html and 'data-quad="spike_done"' in html
    assert 'data-quad="planned"' in html and 'data-quad="shelved"' in html
    assert 'data-qf="delivered"' in html and 'data-qf="shelved"' in html
    assert 'id="kb-quad-board" hidden' in html
    assert 'data-v="quadrant">按四象限' in html
    assert "复用结论" in html and "↩1" in html
    assert "+ 新增模块" in html


def test_legacy_status_and_tier_normalization():
    events = [
        {"ts": "2026-10-01T10:00", "by": "h", "task": "T-1", "type": "task.new", "title": "a", "unit": "u", "tier": "spike"},
        {"ts": "2026-10-01T10:01", "by": "h", "task": "T-1", "type": "status", "state": "in_progress", "assignee": "antigravity"},
        {"ts": "2026-10-02T10:00", "by": "h", "task": "T-2", "type": "task.new", "title": "b", "unit": "u", "tier": "rfc"},
        {"ts": "2026-10-02T10:01", "by": "h", "task": "T-2", "type": "status", "state": "pending_review"},
        {"ts": "2026-10-03T10:00", "by": "h", "task": "T-3", "type": "task.new", "title": "c", "unit": "u", "tier": "adr",
         "content": "详细内容", "deliverables": [{"label": "图表", "url": "outputs/chart.png"}]},
        {"ts": "2026-10-03T10:01", "by": "h", "task": "T-3", "type": "status", "state": "promoted"},
        {"ts": "2026-10-04T10:00", "by": "h", "task": "T-4", "type": "task.new", "title": "d", "unit": "u", "tier": "archived"},
        {"ts": "2026-10-05T10:00", "by": "h", "task": "T-5", "type": "task.new", "title": "e", "unit": "u"},
        {"ts": "2026-10-05T10:01", "by": "h", "task": "T-5", "type": "status", "state": "dropped"},
        {"ts": "2026-10-06T10:00", "by": "h", "task": "T-6", "type": "task.new", "title": "f", "unit": "u"},
        {"ts": "2026-10-06T10:01", "by": "h", "task": "T-6", "type": "status", "state": "blocked"},
    ]
    tasks = mod.build_tasks(events)
    assert mod.task_quadrant(tasks["T-1"]["status"], tasks["T-1"]["tier"]) == "planned"
    assert mod.task_quadrant(tasks["T-2"]["status"], tasks["T-2"]["tier"]) == "spike_done"
    assert mod.task_quadrant(tasks["T-3"]["status"], tasks["T-3"]["tier"]) == "delivered"
    assert mod.task_quadrant(tasks["T-4"]["status"], tasks["T-4"]["tier"]) == "shelved"
    assert mod.task_quadrant(tasks["T-5"]["status"], tasks["T-5"]["tier"]) == "shelved"
    assert mod.task_quadrant(tasks["T-6"]["status"], tasks["T-6"]["tier"]) == "planned"

    detail = mod.task_page(tasks["T-3"], tasks, stages=[("u", "模块U")])
    assert "模块U" in detail and "正式交付" in detail
    assert "详细内容" in detail
    assert 'href="../../outputs/chart.png"' in detail
    assert 'data-rel="outputs/chart.png"' in detail


def test_task_update_replay_and_tier_transitions():
    events = [
        {"ts": "2026-10-01T10:00", "by": "h", "task": "T-1", "type": "task.new",
         "title": "原标题", "unit": "misc", "purpose": "原目标"},
        {"ts": "2026-10-01T11:00", "by": "h", "task": "T-1", "type": "task.update",
         "title": "新标题", "unit": "1-risk/sub", "purpose": "新目标", "tier": "deliverable"},
        {"ts": "2026-10-02T10:00", "by": "h", "task": "T-2", "type": "task.new",
         "title": "目录整理", "unit": "docs/"},
        {"ts": "2026-10-02T11:00", "by": "h", "task": "T-2", "type": "task.update",
         "tier": "archived"},
    ]
    tasks = mod.build_tasks(events)
    assert tasks["T-1"]["title"] == "新标题"
    assert tasks["T-1"]["unit"] == "1-risk/sub"
    assert tasks["T-1"]["contract"]["purpose"] == "新目标"
    assert tasks["T-1"]["tier"] == "deliverable"
    assert tasks["T-2"]["tier"] == "spike"
    assert tasks["T-2"]["status"] == "shelved"

    page = mod.index_page(tasks, [("1-risk", "风险量化")])
    assert "新标题" in page and "目录整理" in page
    assert "计划要做 1" in page and "想过未落地 1" in page
    assert 'class="kc-chain"' not in page


def test_config_example_trivial_gate_blocks_housekeeping():
    repo = Path(__file__).resolve().parents[1]
    cfg_path = repo / "config.example.json"
    if not cfg_path.exists():
        cfg_path = repo / "configs" / "tasklog" / "config.json"
    wl = json.loads(cfg_path.read_text(encoding="utf-8"))["wordlists"]
    with pytest.raises(SystemExit):
        mod.check_gates({"type": "task.new", "title": "项目文档归置调整：根目录散件归位"}, wl, raw=False)


def test_save_and_mutate_stages_preserves_wordlists(tmp_path):
    repo = tmp_path / "proj"
    root = repo / ".whylog"
    cfg = repo / "configs" / "tasklog" / "config.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"stages": [], "wordlists": {"trivial": ["排版"], "jargon": {}}},
                              ensure_ascii=False), encoding="utf-8")
    mod.append_event(root, {"ts": "2026-10-01T10:00", "by": "h", "task": "T-1",
                            "type": "task.new", "title": "现有任务", "unit": "1-risk/x"})

    # zero-config seeding keeps existing column when adding the first configured stage
    stages = mod.mutate_stages(root, "add", {"label": "数据基建", "question": "数据怎么来？"})
    assert [s[1] for s in stages] == ["1-risk", "数据基建"]
    new_key = stages[1][0]

    # update label & question
    stages = mod.mutate_stages(root, "update", {"key": new_key, "label": "数据层", "question": "口径？"})
    assert stages[1] == (new_key, "数据层", "口径？")

    # reorder
    stages = mod.mutate_stages(root, "reorder", {"keys": [new_key, "1-risk"]})
    assert [s[0] for s in stages] == [new_key, "1-risk"]

    # delete
    stages = mod.mutate_stages(root, "delete", {"key": new_key})
    assert [s[0] for s in stages] == ["1-risk"]

    saved = json.loads(cfg.read_text(encoding="utf-8"))
    assert saved["wordlists"]["trivial"] == ["排版"]              # wordlists preserved


def test_editable_server_crud_roundtrip(tmp_path):
    import threading
    import urllib.error
    import urllib.request

    repo = tmp_path / "proj"
    root = repo / ".whylog"
    root.mkdir(parents=True)
    cfg = repo / "configs" / "tasklog" / "config.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"stages": [["0-data", "数据基建"]], "wordlists": {}},
                              ensure_ascii=False), encoding="utf-8")
    out_dir = repo / "outputs"
    out_dir.mkdir()
    (out_dir / "chart.html").write_text("<h1>Chart OK</h1>", encoding="utf-8")

    srv = mod.create_server(root, "127.0.0.1", 0)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        def post(path, payload):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req) as resp:
                assert resp.status == 200
                return json.loads(resp.read().decode("utf-8"))

        # GET / returns unified four-quadrant board
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as resp:
            page = resp.read().decode("utf-8")
        assert "+ 新增模块" in page and "数据基建" in page
        assert "正式交付" in page and "想过未落地" in page
        assert '<div class="kb-head" draggable="true"' in page

        # GET /files/ serves local deliverable and blocks traversal
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/files/outputs/chart.html") as resp:
            assert resp.status == 200
            assert "Chart OK" in resp.read().decode("utf-8")
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/files/../../etc/passwd")
        assert exc.value.code == 403

        # add stage and reorder via drag-drop API
        res = post("/api/stages", {"action": "add", "key": "1-risk", "label": "风险量化"})
        assert [s[0] for s in res["stages"]] == ["0-data", "1-risk"]
        res = post("/api/stages", {"action": "reorder", "keys": ["1-risk", "0-data"]})
        assert [s[0] for s in res["stages"]] == ["1-risk", "0-data"]

        # create task card with content + deliverable + status
        created = post("/api/tasks", {
            "title": "新卡",
            "unit": "0-data",
            "status": "planned",
            "content": "产出首版图表",
            "deliverables": [{"label": "可视化图表", "url": "outputs/chart.html"}],
        })
        tid = created["id"]
        assert tid.startswith("T-")

        # move card, update content/deliverables/status, add note
        post(f"/api/tasks/{tid}/update", {
            "title": "改名卡",
            "unit": "1-risk",
            "status": "shelved",
            "content": "暂缓探索",
            "deliverables": [{"label": "文档", "url": "https://example.com/spec"}],
            "note": "搁置",
        })
        tasks = mod.build_tasks(mod.load_events(root))
        assert tasks[tid]["title"] == "改名卡"
        assert tasks[tid]["unit"] == "1-risk"
        assert tasks[tid]["status"] == "shelved"
        assert tasks[tid]["content"] == "暂缓探索"
        assert tasks[tid]["deliverables"] == [{"label": "文档", "url": "https://example.com/spec"}]

        # promote to delivered (done + adr) via batch endpoint
        batch_res = post("/api/tasks/batch", {"task_ids": [tid], "status": "done", "tier": "deliverable"})
        assert batch_res["updated_ids"] == [tid]
        t_after = mod.build_tasks(mod.load_events(root))[tid]
        assert t_after["status"] == "done" and t_after["tier"] == "deliverable"
    finally:
        srv.shutdown()
        srv.server_close()


def test_tier_promotion_gate_projection_and_doctor(tmp_path, capsys):
    repo = tmp_path / "proj"
    (repo / "docs" / "1-risk" / "spikes").mkdir(parents=True)
    root = repo / ".whylog"

    # Default tier is internal, status is planned
    mod.main(["--root", str(root), "add", "task", "--title", "探索新源", "--unit", "1-risk"])
    tid = mod.resolve_task_ref(root, "@last")
    t0 = mod.build_tasks(mod.load_events(root))[tid]
    assert t0["tier"] == "spike" and t0["status"] == "planned"

    # Agent cannot promote to adr without --user-approved
    with pytest.raises(SystemExit) as exc:
        mod.main(["--root", str(root), "promote", tid, "--by", "claude-code"])
    assert "晋升权在用户" in str(exc.value)

    # Agent completes internal card directly without --user-approved
    mod.main(["--root", str(root), "done", tid, "--by", "claude-code", "--content", "内部完成"])
    t1 = mod.build_tasks(mod.load_events(root))[tid]
    assert t1["status"] == "done" and t1["tier"] == "spike"

    # Agent promotes to adr with --user-approved
    mod.main(["--root", str(root), "add", "update", "--task", tid,
              "--tier", "deliverable", "--by", "claude-code", "--user-approved",
              "--deliverable", "探索稿|docs/1-risk/spikes/demo.md"])
    assert mod.build_tasks(mod.load_events(root))[tid]["tier"] == "deliverable"

    # Automatic consolidated JSON snapshot written to .whylog/tasks.json
    snap_path = root / "tasks.json"
    assert snap_path.exists()
    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    assert snap["schema_version"] == 2
    assert snap["counts"]["by_quadrant"]["delivered"] == 1
    assert snap["tasks"][0]["id"] == tid
    assert snap["tasks"][0]["quadrant"] == "delivered"

    # delivery CLI outputs grouped quadrants
    capsys.readouterr()
    mod.main(["--root", str(root), "delivery", "--quadrant", "delivered"])
    out = capsys.readouterr().out
    assert "正式交付 (1)" in out and "探索新源" in out

    # doctor verifies structured snapshot and warns when an adr card links to a spikes/ path
    capsys.readouterr()
    mod.run_doctor(root, repo)
    doc_out = capsys.readouterr().out
    assert "structured snapshot: tasks.json up to date" in doc_out
    assert "tier/path mismatch" in doc_out and "docs/1-risk/spikes/demo.md" in doc_out


def test_inline_scripts_pass_js_syntax_check(tmp_path):
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")

    events = [
        {"ts": "2026-10-01T10:00", "by": "h", "task": "T-1", "type": "task.new",
         "title": "t", "unit": "0-data", "deliverables": [{"label": "d", "url": "outputs/a.html"}]},
    ]
    tasks = mod.build_tasks(events)
    pages = [
        ("index", mod.index_page(tasks, [("0-data", "数据基建")])),
        ("task", mod.task_page(tasks["T-1"], tasks, stages=[("0-data", "数据基建")])),
    ]
    for name, page in pages:
        for i, script in enumerate(re.findall(r"<script>(.*?)</script>", page, re.S)):
            js_file = tmp_path / f"{name}_{i}.js"
            js_file.write_text(script, encoding="utf-8")
            r = subprocess.run([node, "--check", str(js_file)], capture_output=True, text=True)
            assert r.returncode == 0, f"{name} script[{i}] failed node --check:\n{r.stderr}"


def test_card_content_skips_decision_prefix():
    events = [
        {"ts": "2026-10-01T10:00", "by": "h", "task": "T-1", "type": "task.new",
         "title": "归置任务", "unit": "0-data", "purpose": "统一归置项目文档"},
        {"ts": "2026-10-01T10:05", "by": "h", "task": "T-1", "type": "option",
         "option_id": "C", "text": "方案C"},
        {"ts": "2026-10-01T10:10", "by": "h", "task": "T-1", "type": "decision",
         "chosen": "C", "rationale": "收紧入库范围"},
    ]
    tasks = mod.build_tasks(events)
    html = mod.index_page(tasks, [("0-data", "数据基建")])
    assert "kc-dec-mark" not in html and "◆ 选 " not in html
    assert '<p class="kc-sum" title="统一归置项目文档">统一归置项目文档</p>' in html
    assert "收紧入库范围" in html                                  # decision still available in reasoning chain


def test_four_quadrant_complete_shelve_and_promote(tmp_path):
    root = tmp_path / "proj" / ".whylog"
    mod.append_event(root, {"ts": "2026-12-01T09:00", "by": "human", "task": "T-20261201-1",
                            "type": "task.new", "title": "计划任务A", "unit": "0-data",
                            "deliverables": [{"label": "旧文档", "url": "docs/old.md"}]})
    mod.append_event(root, {"ts": "2026-12-01T09:02", "by": "human", "task": "T-20261201-2",
                            "type": "task.new", "title": "想法B", "unit": "1-risk"})

    assert [t["id"] for t in mod.list_tasks(root, quadrant="planned")] == ["T-20261201-2", "T-20261201-1"]

    # AI completes directly -> spike_done (no approval required)
    done = mod.complete_task(
        root, "T-20261201-1", by="antigravity",
        content="完成验证",
        deliverables=[{"label": "报告", "url": "outputs/report.md"}],
    )
    assert done["quadrant"] == "spike_done"
    assert [d["url"] for d in done["deliverables"]] == ["docs/old.md", "outputs/report.md"]

    # Shelve idea B -> shelved
    shelved = mod.shelve_task(root, "T-20261201-2", by="antigravity", note="暂不做")
    assert shelved["quadrant"] == "shelved"

    # Promoting to ADR requires human or user_approved=True
    with pytest.raises(ValueError, match="晋升权在用户"):
        mod.update_task(root, "T-20261201-1", tier="deliverable", by="antigravity")
    delivered = mod.update_task(root, "T-20261201-1", tier="deliverable", by="antigravity", user_approved=True)
    assert delivered["quadrant"] == "delivered"


def test_dual_view_quadrant_board_and_quick_controls():
    events = [
        {"ts": "2026-12-01T10:00", "by": "human", "task": "T-1", "type": "task.new",
         "title": "计划卡", "unit": "0-data"},
        {"ts": "2026-12-01T10:02", "by": "human", "task": "T-2", "type": "task.new",
         "title": "内部完成卡", "unit": "0-data"},
        {"ts": "2026-12-01T10:03", "by": "antigravity", "task": "T-2", "type": "status",
         "state": "done"},
    ]
    tasks = mod.build_tasks(events)
    html = mod.index_page(tasks, [("0-data", "数据基建")])
    assert 'data-v="module">按模块' in html
    assert 'data-v="quadrant">按四象限' in html
    assert 'id="kb-quad-board" hidden' in html
    assert 'js-quick-act' in html and '✓ 已落地' in html
    assert '★ 设为对外交付' in html
    assert 'id="task-presets"' in html and '想过未落地' in html


def test_server_batch_and_quadrant_api_endpoints(tmp_path):
    import threading
    import urllib.request

    root = tmp_path / "proj" / ".whylog"
    root.mkdir(parents=True)
    srv = mod.create_server(root, "127.0.0.1", 0)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        def get(path):
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}") as resp:
                assert resp.status == 200
                return json.loads(resp.read().decode("utf-8"))

        def post(path, payload):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req) as resp:
                assert resp.status == 200
                return json.loads(resp.read().decode("utf-8"))

        tid = post("/api/tasks", {"title": "API任务", "unit": "0-data"})["id"]
        assert get("/api/tasks?quadrant=planned")["tasks"][0]["id"] == tid
        post(f"/api/tasks/{tid}/update", {"status": "done"})
        assert get("/api/tasks?quadrant=spike_done")["tasks"][0]["id"] == tid
        post("/api/tasks/batch", {"task_ids": [tid], "tier": "deliverable"})
        assert get("/api/tasks?quadrant=delivered")["tasks"][0]["id"] == tid
    finally:
        srv.shutdown()
        srv.server_close()


def test_antigravity_hooks_and_doctor(tmp_path, capsys):
    import io

    repo = tmp_path / "proj"
    root = repo / ".whylog"
    plugin_dir = repo / ".agents" / "plugins" / "chain-of-why"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "hooks.json").write_text(
        json.dumps({"chain-of-why": {"SessionStart": [{"command": "python3 ../../../scripts/render_tasklog.py hook antigravity session-start"}]}}),
        encoding="utf-8",
    )

    # empty store -> {}
    old_stdin = __import__("sys").stdin
    try:
        __import__("sys").stdin = io.StringIO(json.dumps({"cwd": str(repo)}))
        mod.run_antigravity_hook(root, "session-start")
        assert json.loads(capsys.readouterr().out) == {}

        # with todo task -> strict injectSteps protojson
        mod.append_event(root, {"ts": "2026-12-01T10:00", "by": "human", "task": "T-20261201-1",
                                "type": "task.new", "title": "待认领项", "unit": "0-data"})
        mod.append_event(root, {"ts": "2026-12-01T10:00", "by": "human", "task": "T-20261201-1",
                                "type": "status", "state": "todo"})
        __import__("sys").stdin = io.StringIO(json.dumps({"cwd": str(repo)}))
        mod.run_antigravity_hook(root, "session-start")
        out = json.loads(capsys.readouterr().out)
        assert "injectSteps" in out
        msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
        assert "计划要做 1" in msg and "待认领项" in msg

        # stop hook: continuationActive guard returns {}
        tp = tmp_path / "agy.jsonl"
        tp.write_text('{"role":"user","content":"敲定方案 B"}\n', encoding="utf-8")
        # make chain.jsonl look stale
        cf = mod.chain_file(root)
        old_t = __import__("time").time() - 7200
        __import__("os").utime(cf, (old_t, old_t))
        __import__("sys").stdin = io.StringIO(json.dumps({
            "cwd": str(repo), "conversationId": "conv1", "transcriptPath": str(tp),
            "terminationReason": "NO_TOOL_CALL", "continuationActive": True,
        }))
        mod.run_antigravity_hook(root, "stop")
        assert json.loads(capsys.readouterr().out) == {}

        # stop hook: fires once with decision=continue, second time {}
        __import__("sys").stdin = io.StringIO(json.dumps({
            "cwd": str(repo), "conversationId": "conv1", "transcriptPath": str(tp),
            "terminationReason": "NO_TOOL_CALL", "continuationActive": False,
        }))
        mod.run_antigravity_hook(root, "stop")
        out1 = json.loads(capsys.readouterr().out)
        assert out1["decision"] == "continue" and "敲定" in out1["reason"]

        __import__("sys").stdin = io.StringIO(json.dumps({
            "cwd": str(repo), "conversationId": "conv1", "transcriptPath": str(tp),
            "terminationReason": "NO_TOOL_CALL", "continuationActive": False,
        }))
        mod.run_antigravity_hook(root, "stop")
        assert json.loads(capsys.readouterr().out) == {}
    finally:
        __import__("sys").stdin = old_stdin

    mod.run_doctor(root, repo)
    doc_out = capsys.readouterr().out
    assert "hooks wired: Antigravity" in doc_out


def test_parent_fork_lineage_views_and_cross_tier_doctor(tmp_path, capsys):
    repo = tmp_path / "proj"
    (repo / "docs" / "1-risk" / "methodology").mkdir(parents=True)
    (repo / "docs" / "1-risk" / "spikes").mkdir(parents=True)
    root = repo / ".whylog"

    # 1. Create parent ADR task (by human)
    mod.main(["--root", str(root), "add", "task",
              "--title", "物理层国家风险量化", "--unit", "1-risk",
              "--tier", "deliverable", "--by", "human",
              "--deliverable", "主文档|docs/1-risk/methodology/00-mainline.md"])
    pid = mod.resolve_task_ref(root, "@last")

    # Unknown parent rejected on CLI add task
    with pytest.raises(SystemExit) as exc:
        mod.main(["--root", str(root), "add", "task",
                  "--title", "坏父卡", "--unit", "1-risk", "--parent", "T-99999999-9"])
    assert "invalid --parent" in str(exc.value)

    # 2. Fork an internal child task via --parent
    mod.main(["--root", str(root), "add", "task",
              "--title", "货流层冲击探索", "--unit", "1-risk",
              "--tier", "spike", "--parent", pid,
              "--deliverable", "共享冲突文件|docs/1-risk/methodology/00-mainline.md"])
    cid = mod.resolve_task_ref(root, "@last")

    # Self-parent rejected on CLI add update
    with pytest.raises(SystemExit) as exc:
        mod.main(["--root", str(root), "add", "update", "--task", cid, "--parent", cid])
    assert "invalid --parent" in str(exc.value)

    # 3. Doctor detects cross-tier deliverable sharing (adr + internal on same file)
    capsys.readouterr()
    mod.run_doctor(root, repo)
    doc_out = capsys.readouterr().out
    assert "cross-tier deliverable sharing" in doc_out
    assert "docs/1-risk/methodology/00-mainline.md" in doc_out

    # 4. Split child deliverable to spikes/ -> doctor reports isolation clean
    mod.main(["--root", str(root), "add", "update", "--task", cid,
              "--deliverable", "货流层草案|docs/1-risk/spikes/trade-policy.md"])
    capsys.readouterr()
    mod.run_doctor(root, repo)
    doc_out = capsys.readouterr().out
    assert "cross-tier deliverable sharing" not in doc_out
    assert "deliverable isolation: no local file shared across deliverable/spike tiers" in doc_out

    # 5. Verify board HTML, task detail HTML, and JSON snapshot lineage markers
    tasks = mod.build_tasks(mod.load_events(root))
    summary = mod.task_summary_dict(tasks[pid], tasks, [("1-risk", "风险量化")])
    assert len(summary["children"]) == 1 and summary["children"][0]["id"] == cid

    idx_html = mod.index_page(tasks, [("1-risk", "风险量化")])
    assert f"↳ {pid}" in idx_html
    assert "⎇ 子任务 1" in idx_html
    assert 'id="task-parent"' in idx_html
    assert 'id="task-drawer"' in idx_html
    assert 'id="why-tasks-data"' in idx_html
    assert "js-open-drawer" in idx_html
    assert f'class="kc-pill is-parent js-open-parent" data-parent="{pid}"' in idx_html
    assert f'data-nested-in="{pid}"' in idx_html
    m_data = re.search(r'<script type="application/json" id="why-tasks-data">(.*?)</script>', idx_html, re.S)
    assert m_data
    embedded = json.loads(m_data.group(1).replace(r"<\/", "</"))
    assert cid in embedded[pid]["children_ids"]

    # Cross-module child keeps data-nested-in=""
    mod.main(["--root", str(root), "add", "task",
              "--title", "跨模块子任务", "--unit", "0-data",
              "--tier", "spike", "--parent", pid])
    cid_cross = mod.resolve_task_ref(root, "@last")
    tasks_cross = mod.build_tasks(mod.load_events(root))
    idx_cross = mod.index_page(tasks_cross, [("0-data", "数据基建"), ("1-risk", "风险量化")])
    m_cross = re.search(rf'<article[^>]*id="{cid_cross}"[^>]*>', idx_cross)
    assert m_cross and 'data-nested-in=""' in m_cross.group(0)

    parent_html = mod.task_page(tasks[pid], tasks, stages=[("1-risk", "风险量化")])
    assert "<h2>衍生子任务（1）</h2>" in parent_html
    assert f'href="{cid}.html"' in parent_html and "货流层冲击探索" in parent_html

    snap = json.loads((root / "tasks.json").read_text(encoding="utf-8"))
    by_id = {item["id"]: item for item in snap["tasks"]}
    assert by_id[cid]["parent"] == pid
    assert [sub["id"] for sub in by_id[pid]["children"]] == [cid_cross, cid]
    assert not (repo / "docs" / "DELIVERY_STATUS.md").exists()

    # 6. Clearing parent via --parent "" works
    mod.main(["--root", str(root), "add", "update", "--task", cid, "--parent", ""])
    assert mod.build_tasks(mod.load_events(root))[cid]["parent"] is None


def test_server_api_parent_lineage_validation(tmp_path):
    import threading
    import urllib.error
    import urllib.request

    root = tmp_path / "proj" / ".whylog"
    root.mkdir(parents=True)
    srv = mod.create_server(root, "127.0.0.1", 0)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        def post(path, payload):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req) as resp:
                return json.loads(resp.read().decode("utf-8"))

        pid = post("/api/tasks", {"title": "父任务", "unit": "1-risk", "tier": "deliverable"})["id"]
        cid = post("/api/tasks", {"title": "子探索", "unit": "1-risk", "tier": "spike", "parent": pid})["id"]
        tasks = mod.build_tasks(mod.load_events(root))
        assert tasks[cid]["parent"] == pid

        # reject self-parent via HTTP API
        with pytest.raises(urllib.error.HTTPError) as exc:
            post(f"/api/tasks/{cid}/update", {"parent": cid})
        assert exc.value.code == 400

        # clear parent via HTTP API
        post(f"/api/tasks/{cid}/update", {"parent": ""})
        assert mod.build_tasks(mod.load_events(root))[cid]["parent"] is None
    finally:
        srv.shutdown()
        srv.server_close()


def test_drift_modified_missing_and_clean(tmp_path):
    import os
    from datetime import datetime
    repo = tmp_path / "proj"
    whylog = repo / ".whylog"
    docs = repo / "docs"
    docs.mkdir(parents=True)
    whylog.mkdir(parents=True)
    doc = docs / "model.md"
    doc.write_text("v1", encoding="utf-8")
    t1 = datetime.fromisoformat("2026-01-10T10:00").timestamp()
    t2 = datetime.fromisoformat("2026-01-12T10:00").timestamp()
    os.utime(doc, (t1, t1))

    mod.append_event(whylog, {
        "ts": "2026-01-10T10:00", "by": "human", "task": "T-20260110-1",
        "type": "task.new", "title": "clean card", "unit": "1-risk",
        "deliverables": [{"label": "model", "url": "docs/model.md"}],
    })
    mod.append_event(whylog, {
        "ts": "2026-01-10T10:00", "by": "human", "task": "T-20260110-2",
        "type": "task.new", "title": "missing card", "unit": "1-risk",
        "deliverables": [{"label": "gone", "url": "docs/gone.md"}],
    })
    items = {it["id"]: it for it in mod.list_tasks(whylog)}
    assert "drift" not in items["T-20260110-1"]
    assert "lag" not in items["T-20260110-1"]
    assert items["T-20260110-2"]["drift"] == [{"path": "docs/gone.md", "kind": "missing"}]

    # bump mtime past card ts1 -> modified_after_card
    os.utime(doc, (t2, t2))
    items = {it["id"]: it for it in mod.list_tasks(whylog)}
    assert items["T-20260110-1"]["drift"][0]["kind"] == "modified_after_card"
    assert items["T-20260110-1"]["drift"][0]["path"] == "docs/model.md"
    detail = mod.get_task_detail(whylog, "T-20260110-1")
    assert detail["drift"][0]["kind"] == "modified_after_card"


def test_drift_git_clean_mtime_immune(tmp_path):
    import os
    import subprocess
    from datetime import datetime
    repo = tmp_path / "gitproj"
    whylog = repo / ".whylog"
    docs = repo / "docs"
    docs.mkdir(parents=True)
    whylog.mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    doc = docs / "spec.md"
    doc.write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "docs/spec.md"], check=True)
    env = dict(os.environ, GIT_AUTHOR_DATE="2026-01-10T10:00:00", GIT_COMMITTER_DATE="2026-01-10T10:00:00")
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True, env=env)

    mod.append_event(whylog, {
        "ts": "2026-01-11T10:00", "by": "human", "task": "T-20260111-1",
        "type": "task.new", "title": "git card", "unit": "1-risk",
        "deliverables": [{"label": "spec", "url": "docs/spec.md"}],
    })
    # bump mtime on clean working tree -> no drift
    future = datetime.fromisoformat("2026-01-20T10:00").timestamp()
    os.utime(doc, (future, future))
    assert "drift" not in mod.get_task_detail(whylog, "T-20260111-1")

    # modify file (dirty working tree) -> modified_after_card
    doc.write_text("v2 updated\n", encoding="utf-8")
    os.utime(doc, (future + 60, future + 60))
    detail = mod.get_task_detail(whylog, "T-20260111-1")
    assert detail["drift"][0]["kind"] == "modified_after_card"


def test_relative_lag_immune_to_global_pause(tmp_path):
    repo = tmp_path / "proj"
    whylog = repo / ".whylog"
    whylog.mkdir(parents=True)
    mod.append_event(whylog, {
        "ts": "2026-01-01T10:00", "by": "human", "task": "T-20260101-1",
        "type": "task.new", "title": "old open", "unit": "1-risk",
    })
    # No newer events in ledger -> must NOT lag even if wall-clock is much later
    assert "lag" not in mod.get_task_detail(whylog, "T-20260101-1")

    # Add 5 newer events on another task 31 days later
    mod.append_event(whylog, {
        "ts": "2026-02-01T10:00", "by": "human", "task": "T-20260201-1",
        "type": "task.new", "title": "active", "unit": "1-risk",
    })
    for i in range(4):
        mod.append_event(whylog, {
            "ts": f"2026-02-01T10:0{i + 1}", "by": "human", "task": "T-20260201-1",
            "type": "obs", "text": f"obs {i}",
        })
    items = {it["id"]: it for it in mod.list_tasks(whylog)}
    assert items["T-20260101-1"]["lag"] == {"behind_latest_days": 31, "newer_project_events": 5}
    assert "lag" not in items["T-20260201-1"]


def test_contract_fields_update_done_and_render(tmp_path):
    root = tmp_path / ".whylog"
    root.mkdir(parents=True)
    mod.main([
        "--root", str(root), "add", "task",
        "--title", "路径风险原型", "--unit", "3-optimization",
        "--purpose", "纳入途中风险",
        "--input", "国家风险面板",
        "--action", "上偏矩罚项",
        "--output", "风险评分原型",
        "--state", "planned",
    ])
    tid = mod.resolve_task_ref(root, "@last")
    mod.main([
        "--root", str(root), "add", "update",
        "--task", tid,
        "--input", "国家风险面板与港口/咽喉映射",
        "--action", "内环上偏矩罚项，外环共因去重",
    ])
    detail = mod.get_task_detail(root, tid)
    assert detail["contract"]["purpose"] == "纳入途中风险"
    assert detail["contract"]["input"] == "国家风险面板与港口/咽喉映射"
    assert detail["contract"]["action"] == "内环上偏矩罚项，外环共因去重"
    assert detail["contract"]["output"] == "风险评分原型"

    mod.main([
        "--root", str(root), "done", tid,
        "--content", "已完成原型验证",
        "--input", "国家月度风险面板与海空航线",
        "--output", "候选路径风险评分与灵敏度对照",
        "--deliverable", "方案文档|docs/rfc.md",
    ])
    after = mod.get_task_detail(root, tid)
    assert after["quadrant"] == "spike_done"
    assert after["contract"]["input"] == "国家月度风险面板与海空航线"
    assert after["contract"]["output"] == "候选路径风险评分与灵敏度对照"
    html = (root / "view" / f"{tid}.html").read_text(encoding="utf-8")
    assert "输入" in html and "国家月度风险面板与海空航线" in html
    assert "动作" in html and "内环上偏矩罚项，外环共因去重" in html
    assert "输出" in html and "候选路径风险评分与灵敏度对照" in html




