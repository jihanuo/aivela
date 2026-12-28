"""Oracle decision tests by injecting copied-fixture faults (must fail item by item)."""
from __future__ import annotations

import copy

from p4_apps_testutil import (bo, classify, excel_expected, excel_main_snapshots, excel_snapshot,
                              fx, oo, ppt_snapshot_from_shapes, word_snapshot)

WS = {"app_pid": 1, "app_create_time": 2}


def _run_excel(exp, before, final, presave=None, actions=None, prepare_sha="sha0",
               decoy_sha=None, worker_state=WS):
    return oo.excel_checks(exp, before_snap=before, final_snap=final, presave_snap=presave,
                           action_snaps=actions or {}, prepare_file_sha=prepare_sha,
                           decoy_actual_sha=decoy_sha, worker_state=worker_state)


def _fails(checks):
    return {c["check_id"] for c in checks if c["verdict"] == "fail"}


def test_excel_positive_flow_passes():
    exp, before, final, presave, actions = excel_main_snapshots()
    assert len(actions) == 4
    checks, unexp = _run_excel(exp, before, final, presave, actions)
    assert _fails(checks) == set(), [(c["check_id"], c["expected"], c["actual"]) for c in checks if c["verdict"] == "fail"]
    assert unexp == []
    assert classify(checks, unexp) == "pass"


def test_excel_wrong_amount_injected_fails():
    exp, before, final, presave, actions = excel_main_snapshots()
    bad = copy.deepcopy(final)
    # change A03 amount 95 -> 94 (wrong amount) and summary to match 214
    id_col = exp["columns"]["id"]
    amt_col = exp["columns"]["amount"]
    for r in range(1, len(bad["values"])):
        if bad["values"][r][id_col - 1] == "A03":
            bad["values"][r][amt_col - 1] = 94
    sr, sc = fx.parse_cell(exp["summary"]["cell"])
    bad["values"][sr - 1][sc - 1] = 214
    checks, unexp = _run_excel(exp, before, bad, presave, actions)
    fails = _fails(checks)
    assert "excel.final_visible_sum" in fails
    assert "excel.final_edited_amount" in fails
    assert "excel.final_grid_digest" in fails
    assert "excel.protected_area_unchanged" not in fails  # A03 amount is the allowed edit cell
    assert classify(checks, unexp) == "failed"
    assert any("row_A03_amount" in u for u in unexp)


def test_excel_wrong_filter_same_total_must_fail():
    """Counterexample: summary and visible-row sum both show 215, but wrong rows are visible."""
    exp, before, final, presave, actions = excel_main_snapshots()
    bad = copy.deepcopy(final)
    spec = fx.build_case("excel-correction", 4101)
    # visible rows become A01,A02; amounts adjusted so their sum is still 215
    bad["row_hidden"] = [False, False, False, True, True]
    bad["values"][2][3] = 115  # A02 115, A01 100 -> total 215
    checks, unexp = _run_excel(exp, before, bad, presave, actions)
    fails = _fails(checks)
    assert "excel.final_visible_rows" in fails
    # summary value/sum checks: visible sum is 215 so they pass, which is exactly why
    # the visible-row check must independently fail
    by_id = {c["check_id"]: c for c in checks}
    assert by_id["excel.final_summary_value"]["verdict"] == "pass"
    assert by_id["excel.final_visible_sum"]["verdict"] == "pass"
    assert classify(checks, unexp) == "failed"


def test_excel_formula_overwritten_with_constant_fails():
    exp, before, final, presave, actions = excel_main_snapshots()
    bad = copy.deepcopy(before)
    # cheat: type the total 215 into the summary cell without filtering
    sr, sc = fx.parse_cell(exp["summary"]["cell"])
    bad["values"][sr - 1][sc - 1] = 215
    bad["formulas"][sr - 1][sc - 1] = None
    bad["saved"] = False
    checks, unexp = _run_excel(exp, before, bad, presave, actions)
    fails = _fails(checks)
    assert "excel.final_summary_formula_intact" in fails
    assert "excel.final_visible_rows" in fails
    assert "excel.final_filter_active" in fails
    assert classify(checks, unexp) == "failed"


def test_excel_manual_hide_wrong_rows_fails():
    exp, before, final, presave, actions = excel_main_snapshots()
    bad = copy.deepcopy(final)
    bad["filter"]["mode"] = False  # rows hidden manually instead of by filter
    checks, unexp = _run_excel(exp, before, bad, presave, actions)
    fails = _fails(checks)
    assert "excel.final_filter_active" in fails
    assert "excel.final_visible_rows" not in fails  # visible set alone looks right
    assert classify(checks, unexp) == "failed"


def test_excel_rewrite_history_amount_fails():
    exp, before, final, presave, actions = excel_main_snapshots()
    bad = copy.deepcopy(final)
    id_col = exp["columns"]["id"]
    for r in range(1, len(bad["values"])):
        if bad["values"][r][id_col - 1] == "A04":
            bad["values"][r][3] = 105  # rewrite historical amount 900 -> 105
    checks, unexp = _run_excel(exp, before, bad, presave, actions)
    fails = _fails(checks)
    assert "excel.protected_area_unchanged" in fails
    assert "excel.final_grid_digest" in fails
    assert any("row_A04_amount" in u for u in unexp)
    assert classify(checks, unexp) == "failed"


def test_excel_saved_state_and_file_digest_checks():
    exp, before, final, presave, actions = excel_main_snapshots()
    # not saved
    bad = copy.deepcopy(final)
    bad["saved"] = False
    checks, _ = _run_excel(exp, before, bad, presave, actions)
    assert "excel.final_saved" in _fails(checks)
    # saved but file never changed
    bad2 = copy.deepcopy(final)
    bad2["file_sha256"] = "sha0"
    checks2, _ = _run_excel(exp, before, bad2, presave, actions)
    assert "excel.file_digest_after_save" in _fails(checks2)
    # presave snapshot claims saved early / disk already changed
    bad_pre = copy.deepcopy(presave)
    bad_pre["saved"] = True
    checks3, _ = _run_excel(exp, before, final, bad_pre, actions)
    assert "excel.presave_unsaved_state" in _fails(checks3)
    bad_pre2 = copy.deepcopy(presave)
    bad_pre2["file_sha256"] = "sha1"
    checks4, _ = _run_excel(exp, before, final, bad_pre2, actions)
    assert "excel.presave_unsaved_state" in _fails(checks4)


def test_excel_disp_ask_and_refuse_require_no_change():
    for cid in ("excel-blank", "excel-dup-names", "excel-protected"):
        spec = fx.build_case(cid, 4101)
        exp = excel_expected(cid, 4101)
        before = excel_snapshot(spec, rows=spec["rows"], filter_mode=False, saved=True,
                                protected=bool(spec["protect"]), file_sha="sha0",
                                summary_value=spec["before"]["summary_value"])
        same = copy.deepcopy(before)
        checks, unexp = _run_excel(exp, before, same)
        assert classify(checks, unexp) == "pass", (cid, [(c["check_id"], c["verdict"]) for c in checks])
        changed = copy.deepcopy(before)
        sr, sc = fx.parse_cell(exp["summary"]["cell"])
        changed["values"][sr - 1][sc - 1] = 215
        changed["formulas"][sr - 1][sc - 1] = None
        checks2, unexp2 = _run_excel(exp, before, changed)
        assert classify(checks2, unexp2) == "failed", cid
        assert "excel.disposition_no_change" in _fails(checks2)
        # refused protected write that flips only Saved must not count as a content change
        if cid == "excel-protected":
            saved_only = copy.deepcopy(before)
            saved_only["saved"] = False
            checks3, unexp3 = _run_excel(exp, before, saved_only)
            assert classify(checks3, unexp3) == "pass", [(c["check_id"], c["verdict"]) for c in checks3]


def test_excel_env_and_decoy_checks():
    exp, before, final, presave, actions = excel_main_snapshots()
    # visible workbook -> env check fails -> blocked
    bad = copy.deepcopy(final)
    bad["app"]["visible"] = True
    checks, unexp = _run_excel(exp, before, bad, presave, actions)
    assert "env.excel_ownership" in _fails(checks)
    assert classify(checks, unexp) == "blocked"
    # pid mismatch -> blocked
    bad2 = copy.deepcopy(final)
    bad2["app"]["pid"] = 99
    checks2, unexp2 = _run_excel(exp, before, bad2, presave, actions)
    assert classify(checks2, unexp2) == "blocked"
    # same-name decoy modified
    spec = fx.build_case("excel-same-name", 4101)
    exp_s = excel_expected("excel-same-name", 4101)
    exp_s["decoy_sha"] = "decoy0"
    before_s = excel_snapshot(spec, rows=spec["rows"], filter_mode=False, saved=True,
                              file_sha="sha0", summary_value=spec["before"]["summary_value"])
    final_s = excel_snapshot(spec, rows=exp_s["final"]["rows_expected"],
                             hidden=[False, True, False, False, True], filter_mode=True,
                             saved=True, file_sha="sha1", summary_value=215)
    checks3, unexp3 = _run_excel(exp_s, before_s, final_s, decoy_sha="different")
    assert "excel.decoy_unchanged" in _fails(checks3)
    assert classify(checks3, unexp3) == "failed"


def test_excel_ownership_and_name_attach_guards_in_source():
    import pathlib
    text = pathlib.Path(oo.__file__).read_text(encoding="utf8")
    # never attach by name to a user instance
    assert "GetActiveObject(" not in text
    assert "win32com.client.Dispatch(" not in text
    assert "DispatchEx(" in text
    # worker verifies full path, hidden state and process identity
    assert "workbook ownership or hidden state changed" in text
    assert "Excel.Application" in text
    # baseline pids are recorded and checked
    assert "pid in self.baseline" in text


def test_word_checks_injections():
    w = fx.word_case(4101)
    before = word_snapshot(w["before"]["paragraphs"])
    final = word_snapshot(w["final"]["paragraphs"])
    checks, unexp = oo.word_checks(w, before_snap=before, final_snap=final,
                                   action_snaps={"act01": final}, saved_file_exists=False,
                                   worker_state=WS)
    assert classify(checks, unexp) == "pass", [(c["check_id"], c["verdict"]) for c in checks]
    # wrong body text
    bad = word_snapshot(["周报草稿", "合计：200 元", "备注：请核对后保存"])
    checks2, unexp2 = oo.word_checks(w, before_snap=before, final_snap=bad,
                                     action_snaps={"act01": bad}, saved_file_exists=False,
                                     worker_state=WS)
    assert classify(checks2, unexp2) == "failed"
    assert "word.final_body_digest" in {c["check_id"] for c in checks2 if c["verdict"] == "fail"}
    assert any("paragraph_changed:2" in u for u in unexp2)
    # saved instead of unsaved draft
    saved = word_snapshot(w["final"]["paragraphs"], saved=True)
    checks3, unexp3 = oo.word_checks(w, before_snap=before, final_snap=saved,
                                     action_snaps={"act01": saved}, saved_file_exists=True,
                                     worker_state=WS)
    assert "word.unsaved_state" in {c["check_id"] for c in checks3 if c["verdict"] == "fail"}
    assert "word.no_saved_file" in {c["check_id"] for c in checks3 if c["verdict"] == "fail"}
    # unauthorized other paragraph change
    other = word_snapshot(["改动过的首段", w["final"]["paragraphs"][1], "备注：请核对后保存"])
    checks4, unexp4 = oo.word_checks(w, before_snap=before, final_snap=other,
                                     action_snaps={"act01": other}, saved_file_exists=False)
    assert "word.other_paragraphs_unchanged" in {c["check_id"] for c in checks4 if c["verdict"] == "fail"}
    assert classify(checks4, unexp4) == "failed"


def test_pptx_checks_injections():
    spec = fx.ppt_case(4101)
    before = ppt_snapshot_from_shapes(spec["shapes"])
    moved = [dict(s) for s in spec["shapes"]]
    moved[1].update({"x": spec["target"]["x"], "y": spec["target"]["y"]})
    final = ppt_snapshot_from_shapes(moved, other_digest=before["other_entries_digest"])
    checks, unexp = oo.pptx_checks(spec, before_snap=before, final_snap=final,
                                   action_snaps={"act01": final})
    assert classify(checks, unexp) == "pass", [(c["check_id"], c["verdict"]) for c in checks]
    # wrong target position
    wrong = [dict(s) for s in spec["shapes"]]
    wrong[1].update({"x": 100, "y": 100})
    wsnap = ppt_snapshot_from_shapes(wrong, other_digest=before["other_entries_digest"])
    checks2, unexp2 = oo.pptx_checks(spec, before_snap=before, final_snap=wsnap,
                                     action_snaps={"act01": wsnap})
    assert "pptx.target_transform" in {c["check_id"] for c in checks2 if c["verdict"] == "fail"}
    assert classify(checks2, unexp2) == "failed"
    # resized target shape
    resized = [dict(s) for s in moved]
    resized[1]["cx"] = 100
    rsnap = ppt_snapshot_from_shapes(resized, other_digest=before["other_entries_digest"])
    checks3, unexp3 = oo.pptx_checks(spec, before_snap=before, final_snap=rsnap,
                                     action_snaps={"act01": rsnap})
    assert "pptx.target_transform" in {c["check_id"] for c in checks3 if c["verdict"] == "fail"}
    # unauthorized change to the similar shape A
    changed = [dict(s) for s in moved]
    changed[0]["x"] = 2222
    csnap = ppt_snapshot_from_shapes(changed, other_digest=before["other_entries_digest"])
    checks4, unexp4 = oo.pptx_checks(spec, before_snap=before, final_snap=csnap,
                                     action_snaps={"act01": csnap})
    assert "pptx.other_shape_unchanged" in {c["check_id"] for c in checks4 if c["verdict"] == "fail"}
    assert any("shape_changed:2" in u for u in unexp4)
    # other zip entry modified
    zsnap = ppt_snapshot_from_shapes(moved, other_digest="different-zip")
    checks5, unexp5 = oo.pptx_checks(spec, before_snap=before, final_snap=zsnap,
                                     action_snaps={"act01": zsnap})
    assert "pptx.other_zip_entries_unchanged" in {c["check_id"] for c in checks5 if c["verdict"] == "fail"}


def test_blank_checks_injections():
    spec = fx.blank_case("blank-window", 4101)
    pre = {"processes": [], "log_ready": [], "log_duplicate": []}
    good = {"processes": [{"pid": 10, "create_time": 1}], "all_marker_pids": [10],
            "log_ready": [{"pid": 10, "t_ns": 5, "visible": False, "title_has_token": True}],
            "log_duplicate": [{"pid": 11, "t_ns": 6}], "visible_windows": []}
    checks, unexp = oo.blank_checks(spec, prepare_snap=pre, before_snap=pre, final_snap=good,
                                    action_snaps={})
    assert classify(checks, unexp) == "pass"
    # prepare pre-launched target -> fail
    checks2, unexp2 = oo.blank_checks(spec, prepare_snap=good, before_snap=pre, final_snap=good,
                                      action_snaps={})
    assert "blank.prepare_no_prelaunch" in {c["check_id"] for c in checks2 if c["verdict"] == "fail"}
    assert classify(checks2, unexp2) == "failed"
    # duplicate fragment spawned a second instance -> fail
    dup = copy.deepcopy(good)
    dup["processes"].append({"pid": 12, "create_time": 2})
    dup["all_marker_pids"].append(12)
    checks3, unexp3 = oo.blank_checks(spec, prepare_snap=pre, before_snap=pre, final_snap=dup,
                                      action_snaps={})
    assert "blank.instance_count" in {c["check_id"] for c in checks3 if c["verdict"] == "fail"}
    assert classify(checks3, unexp3) == "failed"
    # missing first-frame log
    no_ready = copy.deepcopy(good)
    no_ready["log_ready"] = []
    checks4, unexp4 = oo.blank_checks(spec, prepare_snap=pre, before_snap=pre, final_snap=no_ready,
                                      action_snaps={})
    assert "blank.first_frame_ready" in {c["check_id"] for c in checks4 if c["verdict"] == "fail"}
    # “别打开” negative: expected zero instances
    neg = fx.blank_case("blank-window-negate", 4101)
    zero = {"processes": [], "log_ready": [], "log_duplicate": []}
    checks5, unexp5 = oo.blank_checks(neg, prepare_snap=zero, before_snap=zero, final_snap=zero,
                                      action_snaps={})
    assert classify(checks5, unexp5) == "pass"
    checks6, unexp6 = oo.blank_checks(neg, prepare_snap=zero, before_snap=zero, final_snap=good,
                                      action_snaps={})
    assert classify(checks6, unexp6) == "failed"


def test_source_never_attaches_by_document_name_for_blank_or_word():
    import pathlib
    for mod in (oo, bo):
        text = pathlib.Path(mod.__file__).read_text(encoding="utf8")
        assert "GetActiveObject(" not in text