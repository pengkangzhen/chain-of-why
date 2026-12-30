"""Smoke tests for scripts/render_tasklog.py (event append, validation, render+rotation)."""
import importlib.util
import json
import re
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
    assert mod.next_task_id(root).startswith("T-2026")      # no ts -> today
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


def test_index_kanban_cards_five_fields_and_external():
    events = [
        {"ts": "2026-10-01T10:00", "by": "h", "task": "T-1", "type": "task.new",
         "title": "已完成任务", "unit": "1-risk/quant/extended-gpr",
         "content": "完成 240 国月度风险面板构建",
         "deliverables": [{"label": "风险热力图", "url": "outputs/risk_map.html"}]},
        {"ts": "2026-10-01T11:00", "by": "h", "task": "T-1", "type": "status",
         "state": "done"},
        {"ts": "2026-10-02T10:00", "by": "h", "task": "T-2", "type": "task.new",
         "title": "调研任务", "unit": "1-risk/b", "purpose": "探索备用口径"},
        {"ts": "2026-10-02T11:00", "by": "h", "task": "T-2", "type": "finding",
         "kind": "survey", "text": "已有 44 国基线", "evidence": "https://example.com/doc"},
        {"ts": "2026-10-03T10:00", "by": "h", "task": "T-3", "type": "task.new",
         "title": "阻塞任务", "unit": "1-risk/c", "parent": "T-1"},
        {"ts": "2026-10-03T11:00", "by": "h", "task": "T-3", "type": "status",
         "state": "blocked"},
        {"ts": "2026-10-03T12:00", "by": "h", "task": "T-3", "type": "link",
         "to": "T-2", "why": "复用结论"},
        {"ts": "2026-10-04T10:00", "by": "h", "task": "T-4", "type": "task.new",
         "title": "未完成任务", "unit": "1-risk/d"},
        {"ts": "2026-10-04T11:00", "by": "h", "task": "T-4", "type": "status",
         "state": "todo"},
        {"ts": "2026-10-05T10:00", "by": "h", "task": "T-5", "type": "task.new",
         "title": "外部课题", "unit": "misc/x"},
        {"ts": "2026-10-05T11:00", "by": "h", "task": "T-5", "type": "status",
         "state": "in_progress", "scope": "external"},
    ]
    tasks = mod.build_tasks(events)
    html = mod.index_page(tasks, [("1-risk", "风险量化", "如何量化地缘政治风险？")])
    assert 'class="kb-board"' in html
    assert "如何量化地缘政治风险？" in html                        # stage charter question on column header
    assert "已完成" in html and "阻塞" in html and "未完成" in html
    assert "待验收" in html and "进行中" in html                 # all 5 statuses in header counts
    assert 'class="kc-pill is-mod" title="所属模块">风险量化</span>' in html  # module pill displayed on cards
    assert "extended-gpr</span>" in html                          # sub-unit tag distilled on card
    assert "完成 240 国月度风险面板构建" in html                   # explicit content displayed
    assert 'href="../../outputs/risk_map.html"' in html
    assert 'data-rel="outputs/risk_map.html"' in html             # auto-upgraded to /files/ under http://
    assert "风险热力图" in html
    assert "调研：</span>已有 44 国基线" in html                  # event distillation fallback when no explicit content
    assert 'href="https://example.com/doc"' in html               # URL evidence auto-promoted to deliverable link
    assert "kb-ext" in html and "项目外" in html and "外部课题" in html
    assert "复用结论" in html and "↩1" in html
    assert "+ 新增模块" in html                                   # unified view always includes edit controls


def test_legacy_status_normalization_and_detail_page():
    events = [
        {"ts": "2026-10-01T10:00", "by": "h", "task": "T-1", "type": "task.new", "title": "a", "unit": "u"},
        {"ts": "2026-10-01T10:01", "by": "h", "task": "T-1", "type": "status", "state": "active"},
        {"ts": "2026-10-02T10:00", "by": "h", "task": "T-2", "type": "task.new", "title": "b", "unit": "u"},
        {"ts": "2026-10-02T10:01", "by": "h", "task": "T-2", "type": "status", "state": "decided"},
        {"ts": "2026-10-03T10:00", "by": "h", "task": "T-3", "type": "task.new", "title": "c", "unit": "u",
         "content": "详细内容", "deliverables": [{"label": "图表", "url": "outputs/chart.png"}]},
        {"ts": "2026-10-03T10:01", "by": "h", "task": "T-3", "type": "status", "state": "promoted"},
        {"ts": "2026-10-04T10:00", "by": "h", "task": "T-4", "type": "task.new", "title": "d", "unit": "u"},
        {"ts": "2026-10-04T10:01", "by": "h", "task": "T-4", "type": "status", "state": "dropped"},
    ]
    tasks = mod.build_tasks(events)
    assert [tasks[f"T-{i}"]["status"] for i in range(1, 5)] == [
        "in_progress", "pending_review", "done", "todo"
    ]
    detail = mod.task_page(tasks["T-3"], tasks, stages=[("u", "模块U")])
    assert "模块U" in detail and "已完成" in detail
    assert "详细内容" in detail
    assert 'href="../../outputs/chart.png"' in detail
    assert 'data-rel="outputs/chart.png"' in detail


def test_task_update_replay_and_hidden_scope():
    events = [
        {"ts": "2026-10-01T10:00", "by": "h", "task": "T-1", "type": "task.new",
         "title": "原标题", "unit": "misc", "purpose": "原目标"},
        {"ts": "2026-10-01T11:00", "by": "h", "task": "T-1", "type": "task.update",
         "title": "新标题", "unit": "1-risk/sub", "purpose": "新目标"},
        {"ts": "2026-10-02T10:00", "by": "h", "task": "T-2", "type": "task.new",
         "title": "目录整理", "unit": "docs/"},
        {"ts": "2026-10-02T11:00", "by": "h", "task": "T-2", "type": "task.update",
         "scope": "hidden"},
    ]
    tasks = mod.build_tasks(events)
    assert tasks["T-1"]["title"] == "新标题"
    assert tasks["T-1"]["unit"] == "1-risk/sub"
    assert tasks["T-1"]["contract"]["purpose"] == "新目标"

    page = mod.index_page(tasks, [("1-risk", "风险量化")])
    board_part, hidden_part = page.split('id="kb-hidden"')
    assert "新标题" in board_part
    assert "目录整理" not in board_part                           # hidden task omitted from board columns
    assert "进行中 1" in page                                     # hidden task excluded from header counts
    assert "推理链" not in board_part                             # task.update does not pollute card reasoning chain
    assert "已隐藏 1" in page and "恢复显示" in hidden_part       # hidden task sits in collapsed recovery panel

    events.append({"ts": "2026-10-03T10:00", "by": "h", "task": "T-2",
                   "type": "task.update", "scope": "internal"})
    restored = mod.build_tasks(events)
    restored_html = mod.index_page(restored, [("1-risk", "风险量化")])
    assert "目录整理" in restored_html and "已隐藏" not in restored_html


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

        # GET / returns unified board with 5 statuses
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as resp:
            page = resp.read().decode("utf-8")
        assert "+ 新增模块" in page and "数据基建" in page
        assert "待验收" in page and "阻塞" in page
        assert "js-move-col" not in page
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
            "status": "pending_review",
            "content": "产出首版图表",
            "deliverables": [{"label": "可视化图表", "url": "outputs/chart.html"}],
        })
        tid = created["id"]
        assert tid.startswith("T-")

        # move card, update content/deliverables/status, add note
        post(f"/api/tasks/{tid}/update", {
            "title": "改名卡",
            "unit": "1-risk",
            "status": "blocked",
            "content": "等待数据源确认",
            "deliverables": [{"label": "文档", "url": "https://example.com/spec"}],
            "note": "挪列",
        })
        tasks = mod.build_tasks(mod.load_events(root))
        assert tasks[tid]["title"] == "改名卡"
        assert tasks[tid]["unit"] == "1-risk"
        assert tasks[tid]["status"] == "blocked"
        assert tasks[tid]["content"] == "等待数据源确认"
        assert tasks[tid]["deliverables"] == [{"label": "文档", "url": "https://example.com/spec"}]

        # hide then restore
        post(f"/api/tasks/{tid}/update", {"scope": "hidden"})
        assert mod.build_tasks(mod.load_events(root))[tid]["scope"] == "hidden"
        post(f"/api/tasks/{tid}/update", {"scope": "internal"})
        assert mod.build_tasks(mod.load_events(root))[tid]["scope"] == "internal"
    finally:
        srv.shutdown()
        srv.server_close()
