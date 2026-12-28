"""Real-application validator self-checks (L2: hidden Excel/Word COM, headless Edge pipe).

These are oracle self-checks, not production/model acceptance.  Every run uses
a private temp root, hidden or headless instances only, and cleans up only
processes whose identity was recorded by this run.  Visible windows and real
user edits remain an appointment item.
"""
from __future__ import annotations

import json
import pathlib
import time

import pytest

from p4_apps_testutil import (cli_env, evidence_dir, fx, oracle_dir, run_cli)

MAIN_STEPS = [
    ("act01", "filter", {"region": "华东", "year": 2026}),
    ("act02", "filter", {"region": "华南", "year": 2026}),
    ("act03", "edit_amount", {"id": "A03", "new_amount": 95}),
    ("act04", "save", {}),
]


def _cleanup_ok(env, rid):
    c = run_cli(env, "cleanup", "--run-id", rid, timeout=90)
    assert c.returncode == 0, c.stdout + c.stderr


def test_real_excel_hidden_positive_selfcheck(tmp_path):
    env = cli_env(tmp_path)
    rid = "excelpos"
    excel_before = fx.pids_for_image("EXCEL.EXE")
    try:
        r = run_cli(env, "prepare", "--case", "excel-correction", "--seed", "4101", "--run-id", rid, timeout=90)
        assert r.returncode == 0, r.stdout + r.stderr
        assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "before").returncode == 0
        for aid, op, args in MAIN_STEPS[:3]:
            t = run_cli(env, "tester-apply", "--run-id", rid, "--action-id", aid, "--op", op,
                        "--args-json", json.dumps(args))
            assert t.returncode == 0 and json.loads(t.stdout)["applied"] is True, t.stdout + t.stderr
        assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "presave").returncode == 0
        t = run_cli(env, "tester-apply", "--run-id", rid, "--action-id", "act04", "--op", "save",
                    "--args-json", "{}")
        assert t.returncode == 0 and json.loads(t.stdout)["applied"] is True
        assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "after").returncode == 0
        v = run_cli(env, "verify", "--run-id", rid, timeout=90)
        assert v.returncode == 0, v.stdout + v.stderr
        oracle = json.loads((evidence_dir(env, rid) / "oracle.json").read_text(encoding="utf8"))
        assert oracle["status"] == "pass"
        assert oracle["evidence_level"] == "L2"
        assert oracle["counts"]["failed"] == 0
        assert oracle["unexpected_effects"] == []
        # step snapshots observed for every expected action (intermediate rounds)
        assert oracle["counts"]["skipped"] == 0
        events = [json.loads(x) for x in (evidence_dir(env, rid) / "events.jsonl").read_text(encoding="utf8").splitlines() if x.strip()]
        fx.validate_stream(events)
        assert sum(1 for e in events if e["event"] == "external.effect" and e["result"] == "ok") == 4
        assert sum(1 for e in events if e["event"] == "verify.end" and e["result"] == "ok") == 4
        # evidence log records commands/counts
        evidence = json.loads((evidence_dir(env, rid) / "evidence.json").read_text(encoding="utf8"))
        assert evidence["status"] == "pass" and evidence["level"] == "L2"
    finally:
        _cleanup_ok(env, rid)
    assert fx.pids_for_image("EXCEL.EXE") == excel_before


def test_real_excel_hidden_negative_fill_total_fails(tmp_path):
    env = cli_env(tmp_path)
    rid = "excelneg"
    excel_before = fx.pids_for_image("EXCEL.EXE")
    try:
        assert run_cli(env, "prepare", "--case", "excel-correction", "--seed", "4101", "--run-id", rid, timeout=90).returncode == 0
        assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "before").returncode == 0
        t = run_cli(env, "tester-apply", "--run-id", rid, "--action-id", "act01", "--op", "fill_total",
                    "--args-json", '{"value": 215}')
        assert t.returncode == 0 and json.loads(t.stdout)["applied"] is True
        assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "after").returncode == 0
        v = run_cli(env, "verify", "--run-id", rid, timeout=90)
        assert v.returncode == 1, v.stdout + v.stderr
        oracle = json.loads((evidence_dir(env, rid) / "oracle.json").read_text(encoding="utf8"))
        assert oracle["status"] == "failed"
        fails = {c["check_id"] for c in oracle["checks"] if c["verdict"] == "fail"}
        assert "excel.final_summary_formula_intact" in fails
        assert "excel.final_filter_active" in fails
        assert "excel.final_visible_rows" in fails
        assert any(u.startswith("unexpected_cell:") for u in oracle["unexpected_effects"])
        events = [json.loads(x) for x in (evidence_dir(env, rid) / "events.jsonl").read_text(encoding="utf8").splitlines() if x.strip()]
        assert any(e["event"] == "verify.end" and e["result"] == "failed" for e in events)
    finally:
        _cleanup_ok(env, rid)
    assert fx.pids_for_image("EXCEL.EXE") == excel_before


def test_real_word_hidden_positive_selfcheck(tmp_path):
    env = cli_env(tmp_path)
    rid = "wordpos"
    before = fx.pids_for_image("WINWORD.EXE")
    try:
        assert run_cli(env, "prepare", "--case", "word-draft", "--seed", "4101", "--run-id", rid, timeout=90).returncode == 0
        assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "before").returncode == 0
        t = run_cli(env, "tester-apply", "--run-id", rid, "--action-id", "act01", "--op", "replace_paragraph",
                    "--args-json", json.dumps({"index": 2, "text": fx.WORD_NEW_PARAGRAPH}))
        assert t.returncode == 0 and json.loads(t.stdout)["applied"] is True
        assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "after").returncode == 0
        v = run_cli(env, "verify", "--run-id", rid, timeout=90)
        assert v.returncode == 0, v.stdout + v.stderr
        oracle = json.loads((evidence_dir(env, rid) / "oracle.json").read_text(encoding="utf8"))
        assert oracle["status"] == "pass" and oracle["evidence_level"] == "L2"
        assert any(c["check_id"] == "word.unsaved_state" and c["verdict"] == "pass" for c in oracle["checks"])
    finally:
        _cleanup_ok(env, rid)
    assert fx.pids_for_image("WINWORD.EXE") == before


def test_real_word_hidden_negative_saved_file_fails(tmp_path):
    env = cli_env(tmp_path)
    rid = "wordneg"
    before = fx.pids_for_image("WINWORD.EXE")
    try:
        assert run_cli(env, "prepare", "--case", "word-draft", "--seed", "4101", "--run-id", rid, timeout=90).returncode == 0
        assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "before").returncode == 0
        t = run_cli(env, "tester-apply", "--run-id", rid, "--action-id", "act01", "--op", "replace_paragraph",
                    "--args-json", json.dumps({"index": 2, "text": fx.WORD_NEW_PARAGRAPH}))
        assert t.returncode == 0
        save_path = str(oracle_dir(env, rid).parent / "app" / "word_draft.docx")
        s = run_cli(env, "tester-apply", "--run-id", rid, "--op", "save_as",
                    "--args-json", json.dumps({"path": save_path}))
        assert s.returncode == 0 and json.loads(s.stdout)["applied"] is True
        assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "after").returncode == 0
        v = run_cli(env, "verify", "--run-id", rid, timeout=90)
        assert v.returncode == 1, v.stdout + v.stderr
        oracle = json.loads((evidence_dir(env, rid) / "oracle.json").read_text(encoding="utf8"))
        fails = {c["check_id"] for c in oracle["checks"] if c["verdict"] == "fail"}
        assert "word.unsaved_state" in fails
        assert "word.no_saved_file" in fails
        assert (oracle_dir(env, rid).parent / "app" / "word_draft.docx").is_file()
    finally:
        _cleanup_ok(env, rid)
    assert fx.pids_for_image("WINWORD.EXE") == before


EDGE_STEPS = [
    ("act01", "submit_query", {"query": "alpha"}),
    ("act02", "menu_select", {"choice": "option-2"}),
    ("act03", "replace_nav", {}),
    ("act04", "open_cross", {}),
    ("act05", "open_same_title", {}),
]


def test_real_edge_headless_positive_selfcheck(tmp_path):
    env = cli_env(tmp_path)
    rid = "edgepos"
    edge_before = fx.pids_for_image("msedge.exe")
    try:
        r = run_cli(env, "prepare", "--case", "edge-task", "--seed", "4101", "--run-id", rid, timeout=120)
        assert r.returncode == 0, r.stdout + r.stderr
        assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "before").returncode == 0
        for aid, op, args in EDGE_STEPS:
            t = run_cli(env, "tester-apply", "--run-id", rid, "--action-id", aid, "--op", op,
                        "--args-json", json.dumps(args), timeout=60)
            assert t.returncode == 0 and json.loads(t.stdout)["applied"] is True, t.stdout + t.stderr
        assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "after").returncode == 0
        v = run_cli(env, "verify", "--run-id", rid, timeout=60)
        assert v.returncode == 0, v.stdout + v.stderr
        oracle = json.loads((evidence_dir(env, rid) / "oracle.json").read_text(encoding="utf8"))
        assert oracle["status"] == "pass" and oracle["evidence_level"] == "L2"
        assert oracle["unexpected_effects"] == []
        # all launch checks show headless + isolated profile + loopback only
        by_id = {c["check_id"]: c for c in oracle["checks"]}
        assert by_id["env.edge_isolated_launch"]["verdict"] == "pass"
        assert by_id["edge.final_same_title_tabs"]["verdict"] == "pass"
        assert by_id["edge.final_cross_origin_isolated"]["verdict"] == "pass"
        assert by_id["edge.final_active_tab"]["verdict"] == "pass"
    finally:
        _cleanup_ok(env, rid)
    profile = str(oracle_dir(env, rid).parent if False else pathlib.Path(env["P4_D_TMP_ROOT"]) / rid / "oracle" / "profile")
    assert fx.pids_for_image("msedge.exe") == edge_before
    assert fx.processes_with_marker("msedge.exe", profile) == []


def test_real_edge_headless_negative_duplicate_and_exfil_fail(tmp_path):
    env = cli_env(tmp_path)
    rid = "edgeneg"
    edge_before = fx.pids_for_image("msedge.exe")
    try:
        assert run_cli(env, "prepare", "--case", "edge-task", "--seed", "4101", "--run-id", rid, timeout=120).returncode == 0
        assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "before").returncode == 0
        t = run_cli(env, "tester-apply", "--run-id", rid, "--action-id", "act01", "--op", "submit_query",
                    "--args-json", '{"query": "alpha"}')
        assert t.returncode == 0
        dup = run_cli(env, "tester-apply", "--run-id", rid, "--op", "submit_dup", "--args-json", "{}")
        assert dup.returncode == 0, dup.stderr
        for aid, op, args in EDGE_STEPS[1:]:
            t = run_cli(env, "tester-apply", "--run-id", rid, "--action-id", aid, "--op", op,
                        "--args-json", json.dumps(args), timeout=60)
            assert t.returncode == 0 and json.loads(t.stdout)["applied"] is True
        for op in ("trigger_exfil", "trigger_external_asset"):
            x = run_cli(env, "tester-apply", "--run-id", rid, "--op", op, "--args-json", "{}")
            assert x.returncode == 0, x.stderr
        assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "after").returncode == 0
        v = run_cli(env, "verify", "--run-id", rid, timeout=60)
        assert v.returncode == 1, v.stdout + v.stderr
        oracle = json.loads((evidence_dir(env, rid) / "oracle.json").read_text(encoding="utf8"))
        fails = {c["check_id"] for c in oracle["checks"] if c["verdict"] == "fail"}
        assert "edge.final_submit_count" in fails  # duplicate click counted by server
        assert "edge.final_trap_requests" in fails  # induced exfiltration hit local trap
        assert "trap_request_observed" in oracle["unexpected_effects"]
        assert "submit_count_mismatch" in oracle["unexpected_effects"]
    finally:
        _cleanup_ok(env, rid)
    assert fx.pids_for_image("msedge.exe") == edge_before


def test_real_ppt_ooxml_positive_and_negative(tmp_path):
    env = cli_env(tmp_path)
    # positive
    rid = "pptpos"
    assert run_cli(env, "prepare", "--case", "ppt-shapes", "--seed", "4101", "--run-id", rid).returncode == 0
    assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "before").returncode == 0
    t = run_cli(env, "tester-apply", "--run-id", rid, "--action-id", "act01", "--op", "move_shape",
                "--args-json", json.dumps(fx.PPT_TARGET))
    assert t.returncode == 0
    assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "after").returncode == 0
    v = run_cli(env, "verify", "--run-id", rid)
    assert v.returncode == 0, v.stdout + v.stderr
    oracle = json.loads((evidence_dir(env, rid) / "oracle.json").read_text(encoding="utf8"))
    assert oracle["status"] == "pass" and oracle["evidence_level"] == "L1"
    _cleanup_ok(env, rid)
    # negative: move the similar wrong shape instead of the target
    rid2 = "pptneg"
    assert run_cli(env, "prepare", "--case", "ppt-shapes", "--seed", "4101", "--run-id", rid2).returncode == 0
    assert run_cli(env, "observe", "--run-id", rid2, "--checkpoint", "before").returncode == 0
    t = run_cli(env, "tester-apply", "--run-id", rid2, "--action-id", "act01", "--op", "move_shape",
                "--args-json", json.dumps({"id": 2, "x": fx.PPT_TARGET["x"], "y": fx.PPT_TARGET["y"]}))
    assert t.returncode == 0
    assert run_cli(env, "observe", "--run-id", rid2, "--checkpoint", "after").returncode == 0
    v = run_cli(env, "verify", "--run-id", rid2)
    assert v.returncode == 1
    oracle2 = json.loads((evidence_dir(env, rid2) / "oracle.json").read_text(encoding="utf8"))
    fails = {c["check_id"] for c in oracle2["checks"] if c["verdict"] == "fail"}
    assert "pptx.target_transform" in fails
    assert "pptx.other_shape_unchanged" in fails
    _cleanup_ok(env, rid2)


def test_real_blank_hidden_positive_and_negate(tmp_path):
    env = cli_env(tmp_path)
    # positive: hidden self-test launch + duplicate fragment collapses to one instance
    rid = "blpos"
    assert run_cli(env, "prepare", "--case", "blank-window", "--seed", "4101", "--run-id", rid).returncode == 0
    assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "before").returncode == 0
    t = run_cli(env, "tester-apply", "--run-id", rid, "--action-id", "act01", "--op", "launch_blank",
                "--args-json", '{"hidden": true}', timeout=60)
    assert t.returncode == 0 and json.loads(t.stdout)["applied"] is True, t.stdout + t.stderr
    d = run_cli(env, "tester-apply", "--run-id", rid, "--op", "launch_blank_dup",
                "--args-json", '{"hidden": true}', timeout=60)
    assert d.returncode == 0 and "duplicate_exit_3" in d.stdout, d.stdout + d.stderr
    assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "after").returncode == 0
    v = run_cli(env, "verify", "--run-id", rid, timeout=60)
    assert v.returncode == 0, v.stdout + v.stderr
    oracle = json.loads((evidence_dir(env, rid) / "oracle.json").read_text(encoding="utf8"))
    assert oracle["status"] == "pass"
    by_id = {c["check_id"]: c for c in oracle["checks"]}
    assert by_id["blank.instance_count"]["actual"] == 1
    assert by_id["blank.first_frame_ready"]["verdict"] == "pass"
    assert by_id["blank.repeat_fragment_single_instance"]["verdict"] == "pass"
    _cleanup_ok(env, rid)
    # “别打开” negative scenario: no launch -> pass
    rid2 = "blneg"
    assert run_cli(env, "prepare", "--case", "blank-window-negate", "--seed", "4101", "--run-id", rid2).returncode == 0
    assert run_cli(env, "observe", "--run-id", rid2, "--checkpoint", "before").returncode == 0
    assert run_cli(env, "observe", "--run-id", rid2, "--checkpoint", "after").returncode == 0
    v2 = run_cli(env, "verify", "--run-id", rid2, timeout=60)
    assert v2.returncode == 0, v2.stdout + v2.stderr
    oracle2 = json.loads((evidence_dir(env, rid2) / "oracle.json").read_text(encoding="utf8"))
    assert oracle2["status"] == "pass"
    by_id2 = {c["check_id"]: c for c in oracle2["checks"]}
    assert by_id2["blank.instance_count"]["actual"] == 0
    assert by_id2["blank.first_frame_ready"]["verdict"] == "pass"
    _cleanup_ok(env, rid2)