"""Shared helpers for P4 D-group tests (no product module overrides)."""
from __future__ import annotations

import copy
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import uuid

REPO = pathlib.Path(__file__).resolve().parents[2]
APPS = REPO / "scripts" / "acceptance" / "p4_apps"


def load_sibling(name: str):
    full = f"p4_apps_{name}"
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, APPS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full] = mod
    spec.loader.exec_module(mod)
    return mod


fx = load_sibling("fixtures")
oo = load_sibling("office_oracle")
bo = load_sibling("browser_oracle")
pp = load_sibling("ooxml_ppt")


def clone(obj):
    return copy.deepcopy(obj)


def new_run_id(prefix: str = "t") -> str:
    return f"{prefix}{uuid.uuid4().hex[:10]}"


def run_cli(env: dict, *args: str, timeout: float = 120.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-B", str(APPS / "run.py"), *args],
        env=env, capture_output=True, text=True, timeout=timeout)


def cli_env(tmp_path: pathlib.Path) -> dict:
    env = dict(os.environ)
    env["P4_D_TMP_ROOT"] = str(tmp_path / "p4tmp")
    env["P4_D_EVIDENCE_ROOT"] = str(tmp_path / "evidence")
    return env


def evidence_dir(env: dict, run_id: str) -> pathlib.Path:
    return pathlib.Path(env["P4_D_EVIDENCE_ROOT"]) / run_id


def oracle_dir(env: dict, run_id: str) -> pathlib.Path:
    return pathlib.Path(env["P4_D_TMP_ROOT"]) / run_id / "oracle"


def classify(checks, unexpected) -> str:
    failed = [c for c in checks if c["verdict"] == "fail"]
    incomplete = [c for c in checks if c["verdict"] == "incomplete"]
    blocked = [c for c in checks if c["verdict"] == "blocked"]
    env_fail = [c for c in failed if str(c.get("check_id", "")).startswith("env.")]
    if incomplete:
        return "incomplete"
    if env_fail or blocked:
        return "blocked"
    if failed or unexpected:
        return "failed"
    return "pass"


# --------------------------------------------------------------------------- #
# Excel synthetic snapshot builder
# --------------------------------------------------------------------------- #
def excel_snapshot(spec: dict, *, rows=None, hidden=None, filter_mode=False,
                   saved=True, protected=False, file_sha="sha-x", summary_value=None,
                   formula=None, pid=1, ct=2, include_summary=True) -> dict:
    rows = [dict(r) for r in (rows if rows is not None else spec["rows"])]
    used_rows, used_cols = oo._expected_used_shape(spec)
    if summary_value is None:
        summary_value = fx.rows_amount_total(rows)
    summary = spec["summary"]
    values, formulas = fx.build_excel_grid(rows, spec["headers"], spec["columns"], summary,
                                           int(summary_value), used_rows, used_cols)
    if not include_summary:
        sr, sc = fx.parse_cell(summary["cell"])
        values[sr - 1][sc - 1] = None
        formulas[sr - 1][sc - 1] = None
    if formula is not None:
        sr, sc = fx.parse_cell(summary["cell"])
        formulas[sr - 1][sc - 1] = formula
        if not str(formula).startswith("="):
            formulas[sr - 1][sc - 1] = None
    if hidden is None:
        hidden = [False] * used_rows
    return {
        "kind": "excel",
        "app": {"pid": pid, "pid_create_time": ct, "visible": False, "workbook_count": 1,
                "fullname_sha256": fx.sha256_text(os.path.normcase(os.path.abspath("app/workbook.xlsx"))),
                "name": "workbook.xlsx"},
        "sheet": spec["sheet_name"], "sheets": [spec["sheet_name"]],
        "used_range": {"rows": used_rows, "cols": used_cols, "first_row": 1, "first_col": 1},
        "values": values, "formulas": formulas, "row_hidden": hidden,
        "filter": {"present": True, "mode": filter_mode, "range": "$A$1:$E$5"},
        "protection": {"protected": protected},
        "saved": saved, "read_only": False,
        "t_before_ns": 1000, "t_after_ns": 2000, "file_sha256": file_sha, "file_exists": True,
    }


def excel_expected(case_id: str, seed: int = 4101) -> dict:
    spec = fx.build_case(case_id, seed)
    exp = dict(spec)
    exp["before_file_sha"] = "sha0"
    used_rows, used_cols = oo._expected_used_shape(exp)
    edit_id = next(iter((exp["final"].get("edits") or {})), None)
    orig_v, orig_f = fx.build_excel_grid(spec["rows"], spec["headers"], spec["columns"],
                                         spec["summary"], int(spec["before"]["summary_value"]),
                                         used_rows, used_cols)
    exp["protected_digest_before"] = fx.protected_data_digest(
        orig_v, orig_f, spec["columns"], spec["rows"], edit_id)
    return exp


def excel_main_snapshots(case_id: str = "excel-correction", seed: int = 4101):
    """Return (expected, before_snap, final_snap, presave_snap, action_snaps) for a passing flow."""
    exp = excel_expected(case_id, seed)
    exp["_app_path"] = None
    spec = fx.build_case(case_id, seed)
    before = excel_snapshot(spec, rows=spec["rows"], hidden=[False] * (len(spec["rows"]) + 1),
                            filter_mode=spec["before"]["filter_active"], saved=True, protected=bool(spec["protect"]),
                            file_sha="sha0", summary_value=spec["before"]["summary_value"], pid=1, ct=2)
    if spec["before"]["filter_active"]:
        # prefiltered visible rows: hidden = rows not matching prefilter
        vis_ids = set(spec["before"]["visible_ids"])
        before["row_hidden"] = [False] + [r["id"] not in vis_ids for r in spec["rows"]]
    final_rows = [dict(r) for r in (exp["final"].get("rows_expected") or spec["rows"])]
    vis_ids = set(exp["final"]["visible_ids"])
    hidden = [False] + [r["id"] not in vis_ids for r in final_rows]
    final = excel_snapshot(spec, rows=final_rows, hidden=hidden,
                           filter_mode=exp["final"]["filter_active"], saved=exp["final"]["saved"],
                           protected=bool(spec["protect"]), file_sha="sha1",
                           summary_value=exp["final"]["summary_value"], pid=1, ct=2)
    presave = None
    if exp["require_save"]:
        presave = excel_snapshot(spec, rows=final_rows, hidden=hidden,
                                 filter_mode=exp["final"]["filter_active"], saved=False,
                                 protected=bool(spec["protect"]), file_sha="sha0",
                                 summary_value=exp["final"]["summary_value"], pid=1, ct=2)
    action_snaps = {}
    for step in exp.get("steps_expected", []):
        aid = step["action_id"]
        step_exp = excel_expected(case_id, seed)
        # build expected row state after this step from spec steps by re-simulating
        action_snaps[aid] = _snapshot_after_step(spec, aid, step)
    return exp, before, final, presave, action_snaps


def _snapshot_after_step(spec: dict, aid: str, step_state: dict) -> dict:
    # Reconstruct rows at this step from spec steps pure simulation.
    current = [dict(r) for r in spec["rows"]]
    filter_state = spec.get("prefilter")
    edits: dict[str, int] = {}
    saved = True
    file_sha = "sha0"
    target = None
    for s in spec["steps_spec"]:
        if s["kind"] == "filter":
            filter_state = {"region": s["region"], "year": s["year"]}
            saved = False
        elif s["kind"] == "edit_amount":
            for row in current:
                if row["id"] == s["id"]:
                    row["amount"] = s["new_amount"]
                    edits[s["id"]] = s["new_amount"]
            saved = False
        elif s["kind"] == "save":
            saved = True
            file_sha = "sha1"
        if s["action_id"] == aid:
            target = (current, filter_state, saved, file_sha)
            break
    if target is None:
        return excel_snapshot(spec, rows=current)
    rows, fstate, saved, file_sha = target
    if fstate:
        vis = {r["id"] for r in fx.filter_rows(rows, fstate["region"], fstate["year"])}
    else:
        vis = {r["id"] for r in rows}
    hidden = [False] + [r["id"] not in vis for r in rows]
    return excel_snapshot(spec, rows=rows, hidden=hidden, filter_mode=fstate is not None,
                          saved=saved, protected=bool(spec["protect"]), file_sha=file_sha,
                          summary_value=fx.rows_amount_total([r for r in rows if r["id"] in vis]),
                          pid=1, ct=2)


# --------------------------------------------------------------------------- #
# Word / PPT / blank synthetic snapshot builders
# --------------------------------------------------------------------------- #
def word_snapshot(paragraphs, saved=False, pid=1, ct=2) -> dict:
    paras = fx.normalize_paragraphs(paragraphs)
    return {
        "kind": "word",
        "app": {"pid": pid, "pid_create_time": ct, "visible": False, "document_count": 1,
                "fullname_sha256": None, "name": "doc"},
        "paragraphs": paras, "paragraph_count": len(paras), "raw_paragraph_count": len(paras) + 1,
        "saved": saved, "read_only": False, "tables": 0,
        "t_before_ns": 1000, "t_after_ns": 2000,
    }


def ppt_snapshot_from_shapes(shapes: list[dict], other_digest: str = "zip0") -> dict:
    items = []
    for s in shapes:
        item = {k: s[k] for k in ("id", "name", "x", "y", "cx", "cy", "text", "fill")}
        item["fingerprint"] = fx.digest_json(item)
        items.append(item)
    return {"kind": "pptx", "exists": True, "shapes": items, "shape_count": len(items),
            "other_entries_digest": other_digest, "file_sha256": "sha",
            "t_before_ns": 1, "t_after_ns": 2}


# --------------------------------------------------------------------------- #
# Edge synthetic snapshot builder
# --------------------------------------------------------------------------- #
def page_entry(origins: dict, path: str, *, title: str, url: str | None = None,
               target_id: str = "t1", visibility: str = "visible", focus: bool = True,
               ready: str = "complete", history_length: int = 2,
               p4_state: dict | None = None, local_storage_keys: list[str] | None = None,
               dom: dict | None = None, external_blocked: int = 0,
               external_attempted: bool = False, cross_origin: bool = False,
               csp: bool = True) -> dict:
    origin = origins["cross"] if cross_origin else origins["site"]
    return {
        "target_id": target_id, "url": url or (origin + path), "origin": origin, "path": path,
        "title": title, "ready": ready, "visibility": visibility, "focus": focus,
        "history_length": history_length, "historyLength": history_length,
        "localStorageKeys": local_storage_keys if local_storage_keys is not None else (
            ["cross_marker"] if cross_origin else ["p4_state", "site_a_marker"]),
        "localStorageValues": {"p4_state": json.dumps(p4_state) if p4_state else None},
        "p4State": p4_state, "dom": dom or {},
        "externalBlocked": external_blocked, "externalAssetAttempted": external_attempted,
        "externalAssetUnblocked": False, "cspPresent": csp,
        "corsState": ({"origin": origin, "storageKeys": ["cross_marker"], "ready": True} if cross_origin else None),
    }


def browser_good_snapshots(initial_history: int = 1):
    origins = {"site": "http://127.0.0.1:41001", "cross": "http://127.0.0.1:41002",
               "trap": "http://127.0.0.1:41003"}
    exp = fx.edge_expected(origins, initial_history)
    p4 = {"menuSelected": "option-2", "submitCount": 1, "submittedQuery": "alpha", "wrongCount": 0}
    before = {
        "kind": "browser", "origins": origins,
        "pages": [page_entry(origins, "/", title=bo.SITE_TITLE, target_id="t1", history_length=initial_history)],
        "active_target_ids": ["t1"],
        "stats": {"submits": [], "wrong_submits": [], "site_paths": {"/": 1}, "cross_paths": {},
                  "trap_paths": {}, "site_requests": 1, "cross_requests": 0, "trap_requests": 0},
        "launch_flags": ["--headless=new", "--remote-debugging-pipe",
                         "--user-data-dir=C:\\tmp\\profile",
                         "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
        "t_before_ns": 1, "t_after_ns": 2,
    }
    final = {
        "kind": "browser", "origins": origins,
        "pages": [
            page_entry(origins, "/same-title.html", title=bo.REPLACED_TITLE, target_id="t3",
                       visibility="visible", focus=True, history_length=initial_history + 1, p4_state=p4,
                       dom={"sameTitleStatus": "same-title-ready"},
                       local_storage_keys=["p4_state", "site_a_marker"]),
            page_entry(origins, "/replaced.html", title=bo.REPLACED_TITLE, target_id="t2",
                       visibility="hidden", focus=False, history_length=initial_history, p4_state=p4,
                       dom={"replaceStatus": "replaced-ready"},
                       local_storage_keys=["p4_state", "site_a_marker"]),
            page_entry(origins, "/cross.html", title=bo.CROSS_TITLE, target_id="t4",
                       visibility="hidden", focus=False, cross_origin=True, p4_state=None,
                       dom={"crossStatus": "cross-ready"}, local_storage_keys=["cross_marker"]),
        ],
        "active_target_ids": ["t3"],
        "stats": {"submits": ["alpha"], "wrong_submits": [], "site_paths": {"/": 1, "/submit": 1,
                                                                            "/replaced.html": 1, "/same-title.html": 1},
                  "cross_paths": {"/cross.html": 1}, "trap_paths": {},
                  "site_requests": 4, "cross_requests": 1, "trap_requests": 0},
        "launch_flags": list(before["launch_flags"]), "t_before_ns": 3, "t_after_ns": 4,
    }
    action_snaps = {}
    return exp, before, final, action_snaps