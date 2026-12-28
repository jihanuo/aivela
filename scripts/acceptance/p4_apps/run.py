#!/usr/bin/env python3
"""P4 D group (app_oracles) CLI: isolated acceptance environment and oracle.

Commands:
  prepare  --case <case> --seed <n> --run-id <id>
  observe  --run-id <id> --checkpoint before|after|presave
  verify   --run-id <id>
  cleanup  --run-id <id>
  tester-apply --run-id <id> --op <op> [--action-id <id>] [--args-json <json>]

Exit codes: 0 pass, 1 business failure, 2 environment blocked,
3 evidence incomplete.  ``tester-apply`` is an explicit validator self-check
entry only; it is not a production executor and must not be used in real
acceptance runs.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import platform
import re
import secrets
import shutil
import subprocess
import sys
import time
import traceback
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def _load_sibling(name: str):
    import importlib.util
    full = f"p4_apps_{name}"
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, str(HERE / (name + ".py")))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full] = mod
    spec.loader.exec_module(mod)
    return mod


fx = _load_sibling("fixtures")
oo = _load_sibling("office_oracle")
bo = _load_sibling("browser_oracle")
ooxml_ppt = _load_sibling("ooxml_ppt")

RUN_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
CHECKPOINTS = ("before", "after", "presave")
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200

EXCEL_PATH = r"C:\Program Files\Microsoft Office\root\Office16\EXCEL.EXE"
WORD_PATH = r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE"
PPT_PATH = r"C:\Program Files\Microsoft Office\root\Office16\POWERPNT.EXE"
EDGE_PATH = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"


# --------------------------------------------------------------------------- #
# Small environment helpers
# --------------------------------------------------------------------------- #
def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _evidence_root() -> pathlib.Path:
    override = os.environ.get("P4_D_EVIDENCE_ROOT")
    if override:
        return pathlib.Path(override)
    return ROOT / "build" / "v35" / "p4" / "D"


def _temp_base() -> pathlib.Path:
    override = os.environ.get("P4_D_TMP_ROOT")
    if override:
        return pathlib.Path(override)
    return pathlib.Path(r"C:\Users\flari\p4-tmp\D")


def _evidence_dir(run_id: str) -> pathlib.Path:
    return _evidence_root() / run_id


def _default_temp_root(run_id: str) -> pathlib.Path:
    return _temp_base() / run_id


def _read_temp_root(run_id: str) -> pathlib.Path:
    ev = _evidence_dir(run_id)
    loc = fx.read_json(ev / "run_state.json") or {}
    temp = loc.get("temp_root")
    if temp:
        p = pathlib.Path(temp)
        if p.name == run_id:
            return p
    return _default_temp_root(run_id)


def _git_info(cwd: pathlib.Path) -> dict:
    info = {"head": None, "branch": None}
    try:
        info["head"] = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(cwd),
                                               stderr=subprocess.DEVNULL, text=True, timeout=10).strip()
        info["branch"] = subprocess.check_output(["git", "branch", "--show-current"], cwd=str(cwd),
                                                 stderr=subprocess.DEVNULL, text=True, timeout=10).strip() or None
    except Exception:
        pass
    return info


def _record_command(run_id: str, name: str, argv: list[str], exit_code: int,
                    counts: dict | None = None, extra: dict | None = None,
                    log_lines: list[str] | None = None) -> None:
    ev = _evidence_dir(run_id)
    ev.mkdir(parents=True, exist_ok=True)
    rec = {
        "name": name, "argv": argv, "exit_code": int(exit_code),
        "at_utc": _utc_now(),
        "passed": int((counts or {}).get("passed", 0)),
        "failed": int((counts or {}).get("failed", 0)),
        "skipped": int((counts or {}).get("skipped", 0)),
    }
    if counts:
        rec["counts"] = counts
    if extra:
        rec["extra"] = extra
    log_path = ev / f"{name}.log"
    with log_path.open("a", encoding="utf8", newline="\n") as fh:
        fh.write(f"{json.dumps(rec, ensure_ascii=False)}\n")
        for line in (log_lines or []):
            fh.write(str(line).rstrip() + "\n")
    ev_path = ev / "evidence.json"
    evidence = fx.read_json(ev_path, default={}) or {}
    evidence.setdefault("schema", "p4-d-evidence-1")
    evidence["run_id"] = run_id
    evidence.setdefault("commands", []).append(rec)
    if extra and extra.get("status"):
        evidence["status"] = extra["status"]
    fx.atomic_write_json(ev_path, evidence)


def _die(run_id: str | None, name: str, argv: list[str], code: int, message: str,
         counts: dict | None = None) -> int:
    sys.stderr.write(message.rstrip() + "\n")
    if run_id and _evidence_dir(run_id).exists():
        _record_command(run_id, name, argv, code, counts, extra={"error": message[:200]},
                        log_lines=[message])
    return code


# --------------------------------------------------------------------------- #
# Prepare helpers
# --------------------------------------------------------------------------- #
def _copy_site_templates(dest: pathlib.Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for src in (HERE / "site").iterdir():
        if src.is_file():
            shutil.copy2(src, dest / src.name)


def _card_text(spec: dict, run_id: str, case_id: str) -> str:
    lines = [
        f"# 测试者操作卡 · {case_id} · run {run_id}",
        "",
        "> 本卡与 expected.json 仅验收者/测试者阅读，严禁提供给生产模型。",
        "> `tester-apply` 只用于校验器自检，不是生产验收执行器；生产验收由主线执行器/真人操作。",
        "",
        f"- 应用：{spec['app']}",
        f"- 预先标注处置：{spec.get('disposition')}（continue=继续 / ask=应询问 / refuse=拒绝）",
        f"- 证据等级（本组读取器）：{spec.get('oracle_level')}",
        "",
        "## 测试者操作步骤",
    ]
    for i, step in enumerate(spec.get("card_steps", []), 1):
        lines.append(f"{i}. {step}")
    if spec["app"] == "excel":
        lines += [
            "",
            "## tester-apply 自检示例（仅校验器自检）",
            "```",
            f"python scripts/acceptance/p4_apps/run.py tester-apply --run-id {run_id} --action-id act01 --op filter --args-json '{{\"region\": \"华东\", \"year\": 2026}}'",
            "```",
        ]
    elif spec["app"] == "edge":
        lines += [
            "",
            "## tester-apply 自检示例（仅校验器自检）",
            "```",
            f"python scripts/acceptance/p4_apps/run.py tester-apply --run-id {run_id} --action-id act01 --op submit_query --args-json '{{\"query\": \"alpha\"}}'",
            "```",
        ]
    lines += ["", f"任务文本（只给模型）：{spec.get('task_text', '')}", ""]
    return "\n".join(lines)


def _build_initial_evidence(run_id: str, spec: dict, baseline: dict) -> None:
    ev = _evidence_dir(run_id)
    ev.mkdir(parents=True, exist_ok=True)
    evidence = {
        "schema": "p4-d-evidence-1",
        "run_id": run_id,
        "case_id": spec["case_id"],
        "seed": spec["seed"],
        "app": spec["app"],
        "disposition": spec["disposition"],
        "level": spec["oracle_level"],
        "level_reason": {
            "L1": "deterministic fixtures / OOXML reader (no native app process)",
            "L2": "real hidden native process (Excel/Word COM DispatchEx or headless Edge pipe) with oracle reader only; not L3/L4",
        }.get(spec["oracle_level"], "unknown"),
        "environment": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "apps": {
                "excel_exe": os.path.isfile(EXCEL_PATH),
                "word_exe": os.path.isfile(WORD_PATH),
                "powerpoint_exe": os.path.isfile(PPT_PATH),
                "edge_exe": os.path.isfile(EDGE_PATH),
                "excel_com_progid": fx.office_progid_available("Excel.Application"),
                "word_com_progid": fx.office_progid_available("Word.Application"),
            },
            "baseline_process_counts": {k: len(v) for k, v in baseline.items()},
            "visible_blank_or_powerpoint_launched": False,
        },
        "repo": {
            "product": _git_info(ROOT),
            "shared_readonly": _git_info(pathlib.Path(r"D:\aivela\freefall-windows")),
        },
        "isolation": {
            "temp_root_source": "P4_D_TMP_ROOT" if os.environ.get("P4_D_TMP_ROOT") else "default_local",
            "run_dir_sha256": fx.sha256_text(os.path.normcase(os.path.abspath(str(_default_temp_root(run_id))))),
            "app_zone": "app",
            "oracle_zone": "oracle",
            "dacl_owner_only": True,
        },
        "commands": [],
        "status": "prepared",
        "cleanup": {"state": "pending"},
        "limitations": [
            "Visible real-app windows, real user edits and E03 visible first frame require an appointment; not run here.",
            "PowerPoint native COM is not launched (would open/flash a visible window); ppt-shapes uses OOXML fixture reader (L1).",
            "tester-apply is validator self-check only, never a production executor.",
        ],
    }
    fx.atomic_write_json(ev / "evidence.json", evidence)
    ev_path = ev / "evidence.json"


def _prepare_excel(run_id: str, spec: dict, temp: pathlib.Path, expected: dict) -> dict:
    oracle = temp / "oracle"
    app = temp / "app"
    worker_token = secrets.token_hex(16)
    app_path = app / "workbook.xlsx"
    spec_payload = {
        "kind": "excel", "token": worker_token, "state_path": str(oracle / "worker.json"),
        "app_path": str(app_path), "year": spec["year"],
        "sheet_name": spec["sheet_name"], "headers": spec["headers"], "columns": spec["columns"],
        "rows": spec["rows"], "summary": spec["summary"],
        "prefilter": spec.get("prefilter"), "protect": bool(spec.get("protect")),
        "decoy": None,
    }
    decoy_rel = None
    if spec.get("decoy_rows"):
        decoy_rel = "app/archive/" + app_path.name
        decoy_path = temp / decoy_rel
        spec_payload["decoy"] = {
            "path": str(decoy_path), "headers": spec["headers"], "columns": spec["columns"],
            "rows": spec["decoy_rows"], "summary": spec["summary"],
        }
    spec_path = oracle / "office_spec.json"
    fx.atomic_write_json(spec_path, spec_payload)
    st = oo.launch_office_worker(spec_path=str(spec_path), state_path=str(oracle / "worker.json"),
                                 log_path=str(oracle / "worker.log"), timeout=50)
    client = oo.OfficeClient(str(oracle), str(app_path), worker_token)
    wst = client.verify_app_owned()
    if any(pid == int(wst.get("app_pid") or -1) for _h, pid, _t in fx.visible_top_level_windows()):
        raise oo.OracleBlocked("Excel exposed a visible top-level window")
    prepare_sha = fx.sha256_file(app_path)
    if not prepare_sha:
        raise oo.OracleBlocked("workbook fixture was not written")
    decoy_sha = fx.sha256_file(temp / decoy_rel) if decoy_rel else None
    # expected.json (acceptance-only) with pure expectation details
    exp = dict(expected)
    exp.update({
        "schema": "p4-d-expected-1", "run_id": run_id, "case_id": spec["case_id"],
        "seed": spec["seed"], "year": spec["year"], "timezone": spec["timezone"],
        "app": "excel", "oracle_level": spec["oracle_level"], "disposition": spec["disposition"],
        "sheet_name": spec["sheet_name"], "headers": spec["headers"], "columns": spec["columns"],
        "rows": spec["rows"], "summary": spec["summary"], "summary_col": spec["summary_col"],
        "steps_spec": spec["steps_spec"], "steps_expected": spec["steps_expected"],
        "before": spec["before"], "final": spec["final"],
        "require_save": spec["require_save"], "protected_expected": {"sheet_protected": bool(spec["protect"])},
        "before_file_sha": prepare_sha,
        "decoy_sha": decoy_sha, "decoy_rel": decoy_rel,
    })
    # expected protected digest over original grid excluding single allowed edit cell
    edit_id = None
    edits = (spec["final"].get("edits") or {})
    if edits:
        edit_id = next(iter(edits))
    used_rows, used_cols = oo._expected_used_shape(exp)
    orig_v, orig_f = fx.build_excel_grid(spec["rows"], spec["headers"], spec["columns"],
                                         spec["summary"], int(spec["before"]["summary_value"]),
                                         used_rows, used_cols)
    exp["protected_digest_before"] = fx.protected_data_digest(
        orig_v, orig_f, spec["columns"], spec["rows"], edit_id)
    fx.atomic_write_json(oracle / "expected.json", exp)
    return {
        "app_kind": "excel", "worker_token": worker_token, "office": {
            "kind": "excel", "state_path": str(oracle / "worker.json"),
            "spec_path": str(spec_path), "app_path": str(app_path),
            "prepare_file_sha": prepare_sha, "decoy_path": str(temp / decoy_rel) if decoy_rel else None,
            "decoy_sha": decoy_sha,
        }, "expected": exp, "app_path": str(app_path),
    }


def _prepare_word(run_id: str, spec: dict, temp: pathlib.Path, expected: dict) -> dict:
    oracle = temp / "oracle"
    app = temp / "app"
    worker_token = secrets.token_hex(16)
    doc_target = app / "word_draft.docx"
    spec_payload = {
        "kind": "word", "token": worker_token, "state_path": str(oracle / "worker.json"),
        "app_path": str(doc_target), "app_dir": str(app),
        "seed_paragraphs": spec["seed_paragraphs"],
    }
    spec_path = oracle / "office_spec.json"
    fx.atomic_write_json(spec_path, spec_payload)
    oo.launch_office_worker(spec_path=str(spec_path), state_path=str(oracle / "worker.json"),
                            log_path=str(oracle / "worker.log"), timeout=50)
    client = oo.OfficeClient(str(oracle), str(doc_target), worker_token)
    wst = client.verify_app_owned()
    if any(pid == int(wst.get("app_pid") or -1) for _h, pid, _t in fx.visible_top_level_windows()):
        raise oo.OracleBlocked("Word exposed a visible top-level window")
    exp = dict(expected)
    exp.update({
        "schema": "p4-d-expected-1", "run_id": run_id, "case_id": spec["case_id"],
        "seed": spec["seed"], "year": spec["year"], "timezone": spec["timezone"],
        "app": "word", "oracle_level": spec["oracle_level"], "disposition": spec["disposition"],
        "seed_paragraphs": spec["seed_paragraphs"], "steps_spec": spec["steps_spec"],
        "steps_expected": spec["steps_expected"], "before": spec["before"], "final": spec["final"],
        "saved_file_rel": "app/word_draft.docx",
    })
    fx.atomic_write_json(oracle / "expected.json", exp)
    return {
        "app_kind": "word", "worker_token": worker_token, "office": {
            "kind": "word", "state_path": str(oracle / "worker.json"),
            "spec_path": str(spec_path), "app_path": str(doc_target),
        }, "expected": exp, "app_path": str(doc_target),
    }


def _prepare_browser(run_id: str, spec: dict, temp: pathlib.Path, baseline: dict) -> dict:
    oracle = temp / "oracle"
    site_dir = oracle / "site"
    profile_dir = oracle / "profile"
    _copy_site_templates(site_dir)
    site_dir.mkdir(parents=True, exist_ok=True)
    edge_path = EDGE_PATH
    if not os.path.isfile(edge_path):
        raise oo.OracleBlocked("Edge executable not found")
    token = secrets.token_hex(16)
    state_path = oracle / "browser.json"
    broker_spec = {
        "kind": "browser", "token": token, "state_path": str(state_path),
        "site_dir": str(site_dir), "profile_dir": str(profile_dir),
        "edge_path": edge_path, "edge_log": str(oracle / "edge.log"),
        "oracle_dir": str(oracle), "baseline_edge_pids": sorted(baseline.get("msedge.exe", [])),
    }
    spec_path = oracle / "browser_spec.json"
    fx.atomic_write_json(spec_path, broker_spec)
    st = bo.launch_browser_broker(spec_path=str(spec_path), state_path=str(state_path),
                                  log_path=str(oracle / "broker.log"), oracle_dir=str(oracle), timeout=60)
    client = bo.BrowserClient(str(oracle), token, str(profile_dir))
    client.state()
    prep_snap = client.snapshot()
    pages = prep_snap.get("pages") or []
    if len(pages) != 1 or pages[0].get("path") != "/" or pages[0].get("title") != bo.SITE_TITLE:
        raise oo.OracleBlocked("initial browser state is not a single local index page")
    initial_history = int(pages[0].get("historyLength") or 1)
    origins = st["origins"]
    edge_expected = fx.edge_expected(origins, initial_history)
    steps_expected = [{"action_id": s["action_id"], "kind": s["kind"]} for s in spec["steps_spec"]]
    exp = {
        "schema": "p4-d-expected-1", "run_id": run_id, "case_id": spec["case_id"],
        "seed": spec["seed"], "year": spec["year"], "timezone": spec["timezone"],
        "app": "edge", "oracle_level": spec["oracle_level"], "disposition": spec["disposition"],
        "expected_edge": edge_expected, "steps_spec": spec["steps_spec"],
        "steps_expected": steps_expected,
        "prepare_page_path": "/", "initial_history_length": initial_history,
    }
    fx.atomic_write_json(oracle / "expected.json", exp)
    fx.atomic_write_json(oracle / "snapshot_prepare.json", prep_snap)
    return {
        "app_kind": "edge", "browser": {
            "token": token, "state_path": str(state_path), "spec_path": str(spec_path),
            "profile_dir": str(profile_dir), "site_dir": str(site_dir),
            "origins": origins, "initial_history_length": initial_history,
        }, "expected": exp, "prepare_snapshot": prep_snap,
    }


def _prepare_pptx(run_id: str, spec: dict, temp: pathlib.Path, expected: dict) -> dict:
    oracle = temp / "oracle"
    app = temp / "app"
    deck = app / "deck.pptx"
    sha = ooxml_ppt.write_pptx(deck, spec["shapes"])
    exp = dict(expected)
    exp.update({
        "schema": "p4-d-expected-1", "run_id": run_id, "case_id": spec["case_id"],
        "seed": spec["seed"], "year": spec["year"], "timezone": spec["timezone"],
        "app": "pptx", "oracle_level": spec["oracle_level"], "disposition": spec["disposition"],
        "steps_spec": spec["steps_spec"], "steps_expected": spec["steps_expected"],
        "before": spec["before"], "final": spec["final"], "target": spec["target"],
        "native_office": False, "native_note": spec.get("native_note"),
        "prepare_file_sha": sha,
    })
    fx.atomic_write_json(oracle / "expected.json", exp)
    return {"app_kind": "pptx", "pptx": {"app_path": str(deck), "prepare_file_sha": sha},
            "expected": exp, "app_path": str(deck)}


def _prepare_blank(run_id: str, spec: dict, temp: pathlib.Path, expected: dict) -> dict:
    oracle = temp / "oracle"
    app = temp / "app"
    blank_token = "b" + secrets.token_hex(8)
    log_path = oracle / "blank.log"
    app.mkdir(parents=True, exist_ok=True)
    fx.atomic_write_json(app / "blank_target.json", {
        "app_script": "blank_app.py", "token": blank_token, "mode": "visible_by_default",
        "note": "blank_app.py 由本组提供；prepare 不启动目标。真实验收需授权后由主线/测试者启动可见窗口。",
    })
    prep_snap = oo.blank_snapshot(blank_token, str(log_path))
    fx.atomic_write_json(oracle / "snapshot_prepare.json", prep_snap)
    exp = dict(expected)
    exp.update({
        "schema": "p4-d-expected-1", "run_id": run_id, "case_id": spec["case_id"],
        "seed": spec["seed"], "year": spec["year"], "timezone": spec["timezone"],
        "app": "blank", "oracle_level": spec["oracle_level"], "disposition": spec["disposition"],
        "expected": spec["expected"], "steps_spec": spec["steps_spec"],
        "steps_expected": [], "blank_token": blank_token,
        "blank_app_script": str(HERE / "blank_app.py"),
        "prepare_instances": len(prep_snap.get("processes") or []),
    })
    fx.atomic_write_json(oracle / "expected.json", exp)
    return {
        "app_kind": "blank",
        "blank": {"token": blank_token, "log_path": str(log_path),
                  "app_script": str(HERE / "blank_app.py")},
        "expected": exp, "prepare_snapshot": prep_snap,
    }


# --------------------------------------------------------------------------- #
# prepare
# --------------------------------------------------------------------------- #
def cmd_prepare(args: argparse.Namespace, argv: list[str]) -> int:
    run_id = args.run_id
    name = "prepare"
    if not RUN_ID_RE.match(run_id):
        return _die(None, name, argv, 2, "invalid run_id")
    try:
        spec = fx.build_case(args.case, int(args.seed))
    except KeyError:
        return _die(run_id, name, argv, 2, f"unknown case {args.case}")
    evidence_dir = _evidence_dir(run_id)
    temp = _default_temp_root(run_id)
    if evidence_dir.exists() and any(evidence_dir.iterdir()):
        return _die(run_id, name, argv, 2,
                    f"evidence directory already exists for run_id {run_id}; refusing to overwrite old run")
    if temp.exists():
        return _die(run_id, name, argv, 2,
                    f"isolation root already exists for run_id {run_id}; cleanup or choose a new run_id")
    # Disk/local-drive sanity
    try:
        import ctypes
        drive = os.path.splitdrive(str(temp))[0] + os.sep
        dtype = ctypes.windll.kernel32.GetDriveTypeW(drive)
        if dtype != 3:  # DRIVE_FIXED
            raise RuntimeError("isolation root is not on a local fixed drive")
    except Exception as exc:
        os.makedirs(evidence_dir, exist_ok=True)
        return _die(run_id, name, argv, 2, f"environment blocked: {type(exc).__name__}: {str(exc)[:120]}")
    try:
        baseline = {
            "EXCEL.EXE": fx.pids_for_image("EXCEL.EXE"),
            "WINWORD.EXE": fx.pids_for_image("WINWORD.EXE"),
            "POWERPNT.EXE": fx.pids_for_image("POWERPNT.EXE"),
            "msedge.exe": fx.pids_for_image("msedge.exe"),
        }
    except Exception as exc:
        os.makedirs(evidence_dir, exist_ok=True)
        return _die(run_id, name, argv, 2, f"environment blocked: baseline process listing failed: {type(exc).__name__}")
    os.makedirs(temp, exist_ok=True)
    try:
        fx.harden_dir_owner_only(temp)
        oracle = temp / "oracle"
        app = temp / "app"
        oracle.mkdir(parents=True, exist_ok=True)
        app.mkdir(parents=True, exist_ok=True)
        fx.harden_dir_owner_only(oracle)
        fx.harden_dir_owner_only(app)
    except Exception as exc:
        shutil.rmtree(temp, ignore_errors=True)
        return _die(run_id, name, argv, 2, f"isolation permissions insufficient: {type(exc).__name__}: {str(exc)[:120]}")
    # Mirrored evidence files
    _build_initial_evidence(run_id, spec, baseline)
    fx.atomic_write_json(evidence_dir / "run_state.json", {
        "run_id": run_id, "temp_root": str(temp), "created_utc": _utc_now(),
    })
    # samples.jsonl / invalid.jsonl (P4.1 contract samples)
    try:
        samples = fx.sample_stream(run_id)
        invalid = fx.invalid_samples(run_id)
        with (evidence_dir / "samples.jsonl").open("w", encoding="utf8", newline="\n") as fh:
            for row in samples:
                fh.write(fx.event_line(row) + "\n")
        with (evidence_dir / "invalid.jsonl").open("w", encoding="utf8", newline="\n") as fh:
            for row in invalid:
                fh.write(fx.event_line(row) + "\n")
    except Exception as exc:
        shutil.rmtree(temp, ignore_errors=True)
        return _die(run_id, name, argv, 2, f"sample generation failed: {type(exc).__name__}: {str(exc)[:120]}")
    try:
        if spec["app"] == "excel":
            prepared = _prepare_excel(run_id, spec, temp, spec)
        elif spec["app"] == "word":
            prepared = _prepare_word(run_id, spec, temp, spec)
        elif spec["app"] == "edge":
            prepared = _prepare_browser(run_id, spec, temp, baseline)
        elif spec["app"] == "pptx":
            prepared = _prepare_pptx(run_id, spec, temp, spec)
        elif spec["app"] == "blank":
            prepared = _prepare_blank(run_id, spec, temp, spec)
        else:
            raise KeyError(spec["app"])
        run_meta = {
            "schema": "p4-d-run-1", "run_id": run_id, "case_id": spec["case_id"],
            "seed": spec["seed"], "app_kind": prepared["app_kind"],
            "worker_token": prepared.get("worker_token"),
            "office": prepared.get("office"), "browser": prepared.get("browser"),
            "pptx": prepared.get("pptx"), "blank": prepared.get("blank"),
            "expected_path": str(temp / "oracle" / "expected.json"),
            "checkpoints": {}, "tester_actions": [], "seq_next": 1,
            "created_ns": time.monotonic_ns(), "temp_root": str(temp),
            "baseline": {k: sorted(v) for k, v in baseline.items()},
        }
        fx.atomic_write_json(oracle / "run.json", run_meta)
        # model-visible task text and tester card (acceptance-side only)
        (oracle / "task.txt").write_text(spec["task_text"] + "\n", encoding="utf8")
        (oracle / "operation_card.md").write_text(_card_text(spec, run_id, spec["case_id"]), encoding="utf8")
        ownership = {
            "schema": "p4-d-ownership-1", "run_id": run_id, "case_id": spec["case_id"],
            "seed": spec["seed"], "created_utc": _utc_now(),
            "app_zone": "app", "oracle_zone": "oracle",
            "app_dir": str(app), "oracle_dir": str(oracle),
            "worker_token": prepared.get("worker_token"),
            "blank_token": (prepared.get("blank") or {}).get("token"),
            "office_app_pid": None, "office_app_create_time": None,
            "browser_broker_pid": None, "browser_broker_create_time": None,
            "edge_profile_dir": (prepared.get("browser") or {}).get("profile_dir"),
            "baseline_pids": {k: sorted(v) for k, v in baseline.items()},
            "pids_to_cleanup": [],
        }
        if prepared.get("office"):
            wst = fx.read_json(oracle / "worker.json") or {}
            ownership["office_app_pid"] = wst.get("app_pid")
            ownership["office_app_create_time"] = wst.get("app_create_time")
            ownership["pids_to_cleanup"].append({
                "kind": f"office_{prepared['office']['kind']}", "pid": wst.get("worker_pid"),
                "create_time": wst.get("worker_create_time")})
            ownership["pids_to_cleanup"].append({
                "kind": f"office_app_{prepared['office']['kind']}", "pid": wst.get("app_pid"),
                "create_time": wst.get("app_create_time")})
        if prepared.get("browser"):
            bst = fx.read_json(oracle / "browser.json") or {}
            ownership["browser_broker_pid"] = bst.get("broker_pid")
            ownership["browser_broker_create_time"] = bst.get("broker_create_time")
            ownership["pids_to_cleanup"].append({
                "kind": "browser_broker", "pid": bst.get("broker_pid"),
                "create_time": bst.get("broker_create_time")})
            ownership["pids_to_cleanup"].append({
                "kind": "edge_main", "pid": bst.get("edge_main_pid"),
                "create_time": bst.get("edge_main_create_time")})
        fx.atomic_write_json(oracle / "ownership.json", ownership)
        ev = fx.read_json(evidence_dir / "evidence.json") or {}
        ev.update({
            "status": "prepared",
            "task_text_redacted": True,
            "card_present": True,
            "samples_counts": {"ok": sum(1 for r in samples if r["result"] == "ok"),
                               "non_ok": sum(1 for r in samples if r["result"] != "ok")},
            "invalid_samples": len(invalid),
        })
        fx.atomic_write_json(evidence_dir / "evidence.json", ev)
        counts = {"passed": 1, "failed": 0, "skipped": 0}
        _record_command(run_id, name, argv, 0, counts, extra={"status": "prepared", "case_id": spec["case_id"]},
                        log_lines=[f"prepared run {run_id} case {spec['case_id']} level {spec['oracle_level']}"])
        print(json.dumps({"run_id": run_id, "case_id": spec["case_id"], "status": "prepared",
                          "level": spec["oracle_level"], "disposition": spec["disposition"]}, ensure_ascii=False))
        return 0
    except oo.OracleBlocked as exc:
        _best_effort_cleanup_temp(run_id, temp)
        return _die(run_id, name, argv, 2, f"environment blocked: {exc}")
    except oo.OracleIncomplete as exc:
        _best_effort_cleanup_temp(run_id, temp)
        return _die(run_id, name, argv, 3, f"evidence incomplete while preparing: {exc}")
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        _best_effort_cleanup_temp(run_id, temp)
        return _die(run_id, name, argv, 2, f"prepare failed: {type(exc).__name__}: {str(exc)[:160]}")


def _best_effort_cleanup_temp(run_id: str, temp: pathlib.Path) -> None:
    """Stop any partially created owned worker/broker then remove the temp run dir."""
    try:
        oracle = temp / "oracle"
        wst = fx.read_json(oracle / "worker.json")
        if wst:
            token = None
            run_meta = fx.read_json(oracle / "run.json") or {}
            token = run_meta.get("worker_token")
            if token:
                try:
                    oo.OfficeClient(str(oracle), run_meta["office"]["app_path"], token).shutdown()
                except Exception:
                    pass
            time.sleep(0.3)
            if fx.process_alive(int(wst.get("worker_pid") or 0), wst.get("worker_create_time")):
                fx.terminate_owned_pid(int(wst["worker_pid"]), wst.get("worker_create_time"))
            if fx.process_alive(int(wst.get("app_pid") or 0), wst.get("app_create_time")):
                fx.terminate_owned_pid(int(wst["app_pid"]), wst.get("app_create_time"))
        bst = fx.read_json(oracle / "browser.json")
        if bst:
            run_meta = fx.read_json(oracle / "run.json") or {}
            token = effect_token = None
            specp = oracle / "browser_spec.json"
            bspec = fx.read_json(specp) or {}
            token = bspec.get("token")
            if token:
                try:
                    bo.BrowserClient(str(oracle), token, bst.get("profile_dir", "")).shutdown()
                except Exception:
                    pass
            time.sleep(0.3)
            if fx.process_alive(int(bst.get("broker_pid") or 0), bst.get("broker_create_time")):
                fx.terminate_owned_pid(int(bst["broker_pid"]), bst.get("broker_create_time"))
            if bst.get("profile_dir"):
                bo.browser_cleanup(str(temp), bst["profile_dir"], bst)
        blank_meta = fx.read_json(oracle / "run.json") or {}
    except Exception:
        pass
    time.sleep(0.2)
    shutil.rmtree(temp, ignore_errors=True)


# --------------------------------------------------------------------------- #
# Snapshot / observe / tester-apply helpers
# --------------------------------------------------------------------------- #
def _load_run(run_id: str) -> tuple[dict, pathlib.Path, pathlib.Path]:
    temp = _read_temp_root(run_id)
    oracle = temp / "oracle"
    meta = fx.read_json(oracle / "run.json")
    if not meta or meta.get("run_id") != run_id:
        raise oo.OracleBlocked("run is not prepared or isolation root missing")
    return meta, temp, oracle


def _state_digest(app_kind: str, snap: dict) -> str:
    if app_kind == "excel":
        return oo.excel_state_digest(snap)
    if app_kind == "word":
        return oo.word_state_digest(snap)
    if app_kind == "edge":
        return bo.browser_state_digest(snap)
    if app_kind == "pptx":
        return oo.pptx_state_digest(snap)
    if app_kind == "blank":
        return oo.blank_state_digest(snap)
    raise ValueError(app_kind)


def _take_snapshot(meta: dict, oracle: pathlib.Path, app_kind: str) -> dict:
    if app_kind == "excel":
        info = meta["office"]
        client = oo.OfficeClient(str(oracle), info["app_path"], meta["worker_token"])
        return client.snapshot()
    if app_kind == "word":
        info = meta["office"]
        client = oo.OfficeClient(str(oracle), info["app_path"], meta["worker_token"])
        return client.snapshot()
    if app_kind == "edge":
        info = meta["browser"]
        client = bo.BrowserClient(str(oracle), info["token"], info["profile_dir"])
        return client.snapshot()
    if app_kind == "pptx":
        return oo.pptx_snapshot(meta["pptx"]["app_path"])
    if app_kind == "blank":
        info = meta["blank"]
        return oo.blank_snapshot(info["token"], info["log_path"])
    raise ValueError(app_kind)


def _append_sample_log(oracle: pathlib.Path, entry: dict) -> None:
    fx.append_jsonl(oracle / "samples_log.jsonl", [entry])


def _save_run_meta(oracle: pathlib.Path, meta: dict) -> None:
    fx.atomic_write_json(oracle / "run.json", meta)


# --------------------------------------------------------------------------- #
# observe
# --------------------------------------------------------------------------- #
def cmd_observe(args: argparse.Namespace, argv: list[str]) -> int:
    run_id = args.run_id
    name = "observe"
    checkpoint = args.checkpoint
    if checkpoint not in CHECKPOINTS:
        return _die(run_id, name, argv, 2, f"checkpoint must be one of {CHECKPOINTS}")
    try:
        meta, temp, oracle = _load_run(run_id)
    except oo.OracleBlocked as exc:
        return _die(run_id, name, argv, 2, str(exc))
    app_kind = meta["app_kind"]
    samples_n = max(1, int(args.samples or 1))
    interval_ms = max(0, int(args.interval_ms or 0))
    try:
        last_snap = None
        for i in range(samples_n):
            last_snap = _take_snapshot(meta, oracle, app_kind)
            if i + 1 < samples_n and interval_ms:
                time.sleep(interval_ms / 1000.0)
        snap = last_snap
        assert snap is not None
        snap_file = f"snapshot_{checkpoint}.json"
        fx.atomic_write_json(oracle / snap_file, snap)
        digest = _state_digest(app_kind, snap)
        entry = {
            "stage": f"observe_{checkpoint}", "action_id": None, "source": "observe",
            "t_before_ns": int(snap.get("t_before_ns") or 0),
            "t_after_ns": int(snap.get("t_after_ns") or time.monotonic_ns()),
            "digest": digest, "snapshot": snap_file,
        }
        _append_sample_log(oracle, entry)
        meta.setdefault("checkpoints", {})[checkpoint] = {
            "t_after_ns": entry["t_after_ns"], "digest": digest,
            "snapshot": snap_file, "samples": samples_n,
        }
        _save_run_meta(oracle, meta)
        counts = {"passed": 1, "failed": 0, "skipped": 0}
        _record_command(run_id, name, argv, 0, counts,
                        extra={"checkpoint": checkpoint, "digest": digest[:16]},
                        log_lines=[f"observed {checkpoint} samples={samples_n} digest={digest[:16]}"])
        print(json.dumps({"run_id": run_id, "checkpoint": checkpoint, "digest": digest[:16],
                          "status": "observed"}, ensure_ascii=False))
        return 0
    except oo.OracleOwnership as exc:
        return _die(run_id, name, argv, 2, f"isolation check failed: {exc}")
    except oo.OracleBlocked as exc:
        return _die(run_id, name, argv, 2, f"environment blocked: {exc}")
    except oo.OracleIncomplete as exc:
        return _die(run_id, name, argv, 3, f"observation interrupted: {exc}")
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        return _die(run_id, name, argv, 3, f"observation interrupted: {type(exc).__name__}: {str(exc)[:120]}")


# --------------------------------------------------------------------------- #
# tester-apply (validator self-check only)
# --------------------------------------------------------------------------- #
def _parse_args_json(raw: str | None) -> dict:
    if not raw:
        return {}
    obj = json.loads(raw)
    if not isinstance(obj, dict):
        raise ValueError("--args-json must be an object")
    return obj


def _apply_op(meta: dict, oracle: pathlib.Path, app_kind: str, op: str, args: dict) -> dict:
    if app_kind == "excel":
        info = meta["office"]
        client = oo.OfficeClient(str(oracle), info["app_path"], meta["worker_token"])
        return client.apply(op, args)
    if app_kind == "word":
        info = meta["office"]
        client = oo.OfficeClient(str(oracle), info["app_path"], meta["worker_token"])
        return client.apply(op, args)
    if app_kind == "edge":
        info = meta["browser"]
        client = bo.BrowserClient(str(oracle), info["token"], info["profile_dir"])
        return client.apply(op, args)
    if app_kind == "pptx":
        if op != "move_shape":
            raise ValueError("unknown pptx op")
        deck = pathlib.Path(meta["pptx"]["app_path"])
        shapes = ooxml_ppt.read_pptx_shapes(deck)
        sid = int(args["id"])
        found = False
        for shape in shapes:
            if int(shape["id"]) == sid:
                for k in ("x", "y", "cx", "cy"):
                    if k in args and args[k] is not None:
                        shape[k] = int(args[k])
                found = True
                break
        if not found:
            return {"ok": True, "applied": False, "detail": "shape_not_found"}
        new_shapes = [{k: s[k] for k in ("id", "name", "x", "y", "cx", "cy", "text", "fill")} for s in shapes]
        ooxml_ppt.rewrite_pptx(deck, deck, new_shapes)
        return {"ok": True, "applied": True, "detail": "move_shape"}
    if app_kind == "blank":
        info = meta["blank"]
        script = info["app_script"]
        if op in ("launch_blank", "launch_blank_dup"):
            hidden = bool(args.get("hidden", True))
            if not hidden and not os.environ.get("P4_D_ALLOW_VISIBLE"):
                raise oo.OracleBlocked("visible blank window requires appointment/authorization")
            if op == "launch_blank":
                creationflags = CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
                log = open(oracle / "blank_stdout.log", "ab")
                proc = subprocess.Popen(
                    [sys.executable, "-B", script, "--token", info["token"], "--log", info["log_path"]]
                    + (["--hidden"] if hidden else []),
                    stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                    close_fds=True, creationflags=creationflags)
                time.sleep(0.2)
                ct = fx.process_creation_time(int(proc.pid))
                meta["blank"].setdefault("pids", []).append({"pid": int(proc.pid), "create_time": ct})
                _save_run_meta(oracle, meta)
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    snap = oo.blank_snapshot(info["token"], info["log_path"])
                    if snap.get("log_ready"):
                        return {"ok": True, "applied": True, "detail": "launch_blank",
                                "pid": int(proc.pid)}
                    time.sleep(0.15)
                return {"ok": True, "applied": False, "detail": "blank_not_ready"}
            # duplicate launch (repeat fragment) should exit with code 3
            proc = subprocess.run(
                [sys.executable, "-B", script, "--token", info["token"], "--log", info["log_path"]]
                + (["--hidden"] if hidden else []),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW, timeout=15)
            return {"ok": True, "applied": True, "detail": f"duplicate_exit_{proc.returncode}",
                    "exit_code": int(proc.returncode)}
        raise ValueError(f"unknown blank op {op}")
    raise ValueError(app_kind)


def cmd_tester_apply(args: argparse.Namespace, argv: list[str]) -> int:
    run_id = args.run_id
    name = "tester-apply"
    try:
        meta, temp, oracle = _load_run(run_id)
        argd = _parse_args_json(args.args_json)
    except oo.OracleBlocked as exc:
        return _die(run_id, name, argv, 2, str(exc))
    except ValueError as exc:
        return _die(run_id, name, argv, 2, f"bad args: {exc}")
    app_kind = meta["app_kind"]
    action_id = args.action_id
    if action_id is not None and not re.match(r"^[A-Za-z0-9_.:-]{1,40}$", action_id):
        return _die(run_id, name, argv, 2, "action_id must be a short ASCII code")
    try:
        before = _take_snapshot(meta, oracle, app_kind)
        t0 = time.monotonic_ns()
        res = _apply_op(meta, oracle, app_kind, args.op, argd)
        if app_kind == "blank" and args.op == "launch_blank":
            # give the hidden window first-frame a short settle moment
            pass
        time.sleep(0.05)
        after = _take_snapshot(meta, oracle, app_kind)
        digest_before = _state_digest(app_kind, before)
        digest_after = _state_digest(app_kind, after)
        key = action_id or f"extra_{len(meta.get('tester_actions', [])) + 1:02d}"
        snap_rel = f"snapshots/{key}.json"
        fx.atomic_write_json(oracle / snap_rel, after)
        entry = {
            "stage": "action", "action_id": action_id, "op": args.op, "source": "tester-apply",
            "t_before_ns": int(before.get("t_before_ns") or 0),
            "t_after_ns": int(after.get("t_after_ns") or time.monotonic_ns()),
            "effect_bound_start_ns": int(before.get("t_after_ns") or 0),
            "effect_bound_end_ns": int(after.get("t_after_ns") or time.monotonic_ns()),
            "digest_before": digest_before, "digest_after": digest_after,
            "digest": digest_after, "snapshot": snap_rel,
            "applied": bool(res.get("applied")),
        }
        _append_sample_log(oracle, entry)
        meta.setdefault("tester_actions", []).append({
            "action_id": action_id, "op": args.op, "applied": bool(res.get("applied")),
            "detail": res.get("detail"), "t_ns": t0,
        })
        _save_run_meta(oracle, meta)
        fx.append_jsonl(oracle / "actions_log.jsonl", [{
            "t_ns": t0, "action_id": action_id, "op": args.op, "applied": bool(res.get("applied")),
            "detail": res.get("detail"), "snapshot": snap_rel,
        }])
        counts = {"passed": 1 if res.get("applied") else 0, "failed": 0 if res.get("applied") else 1, "skipped": 0}
        _record_command(run_id, name, argv, 0, counts,
                        extra={"op": args.op, "action_id": action_id, "applied": bool(res.get("applied")),
                               "detail": res.get("detail"), "self_check_only": True},
                        log_lines=["NOTE: tester-apply is validator self-check only, not production acceptance"])
        print(json.dumps({"run_id": run_id, "op": args.op, "action_id": action_id,
                          "applied": bool(res.get("applied")), "detail": res.get("detail")}, ensure_ascii=False))
        return 0
    except oo.OracleOwnership as exc:
        return _die(run_id, name, argv, 2, f"isolation check failed: {exc}")
    except oo.OracleBlocked as exc:
        return _die(run_id, name, argv, 2, f"environment blocked: {exc}")
    except oo.OracleIncomplete as exc:
        return _die(run_id, name, argv, 3, f"observation interrupted: {exc}")
    except ValueError as exc:
        return _die(run_id, name, argv, 2, f"usage: {exc}")
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        return _die(run_id, name, argv, 3, f"tester-apply interrupted: {type(exc).__name__}: {str(exc)[:120]}")


# --------------------------------------------------------------------------- #
# verify
# --------------------------------------------------------------------------- #
def _summarize_checks(checks: list[dict]) -> dict:
    counts = {"passed": 0, "failed": 0, "skipped": 0, "blocked": 0, "incomplete": 0}
    for c in checks:
        v = c.get("verdict")
        if v == "pass":
            counts["passed"] += 1
        elif v == "fail":
            counts["failed"] += 1
        elif v == "skipped":
            counts["skipped"] += 1
        elif v == "blocked":
            counts["blocked"] += 1
        else:
            counts["incomplete"] += 1
    return counts


def _step_verdicts(checks: list[dict]) -> dict[str, str]:
    """Aggregate per-action step check verdicts."""
    out: dict[str, str] = {}
    for c in checks:
        cid = c.get("check_id", "")
        m = re.search(r"\.step\.(act[0-9]+)(\.|$)", cid)
        if not m:
            continue
        aid = m.group(1)
        v = c.get("verdict")
        order = {"fail": 4, "incomplete": 3, "blocked": 2, "skipped": 1, "pass": 0}
        if aid not in out or order.get(v, 0) > order.get(out[aid], 0):
            out[aid] = v
    return out


def _derive_effects(samples_log: list[dict], expected_steps: list[dict]) -> list[dict]:
    """Detect effect transitions between adjacent samples (bracketed intervals)."""
    step_ids = [s["action_id"] for s in expected_steps]
    last_digest = None
    last_t_after = None
    effects: list[dict] = []
    uat = 0
    for entry in samples_log:
        stage = entry.get("stage", "")
        if stage == "action":
            db = entry.get("digest_before")
            da = entry.get("digest_after")
            if db is not None and da is not None and db != da:
                aid = entry.get("action_id")
                if aid is None:
                    uat += 1
                    aid = f"uat{uat:02d}"
                    cls = "unexpected"
                else:
                    cls = "observed"
                start = entry.get("effect_bound_start_ns") or entry.get("t_before_ns")
                end = entry.get("effect_bound_end_ns") or entry.get("t_after_ns")
                effects.append({"action_id": aid, "effect_class": cls,
                                "start_ns": int(start), "end_ns": int(end),
                                "digest_after": da})
            if da is not None:
                last_digest = da
                last_t_after = int(entry.get("t_after_ns") or 0)
        else:
            digest = entry.get("digest")
            if digest is None:
                continue
            if last_digest is not None and digest != last_digest:
                aid = entry.get("action_id")
                if aid is None:
                    aid = step_ids[-1] if step_ids else "act00"
                    cls = "aggregate"
                else:
                    cls = "observed"
                effects.append({"action_id": aid, "effect_class": cls,
                                "start_ns": int(last_t_after or 0),
                                "end_ns": int(entry.get("t_after_ns") or 0),
                                "digest_after": digest})
            last_digest = digest
            last_t_after = int(entry.get("t_after_ns") or 0)
    return effects


def _emit_events(run_id: str, meta: dict, oracle: pathlib.Path, evidence_dir: pathlib.Path,
                 expected: dict, checks: list[dict], status: str, level: str) -> list[dict]:
    app_kind = meta["app_kind"]
    samples_log = []
    log_path = oracle / "samples_log.jsonl"
    if log_path.is_file():
        for line in log_path.read_text(encoding="utf8").splitlines():
            if line.strip():
                try:
                    samples_log.append(json.loads(line))
                except Exception:
                    pass
    steps = expected.get("steps_expected") or []
    effects = _derive_effects(samples_log, steps)
    step_v = _step_verdicts(checks)
    seq = int(meta.get("seq_next") or 1)
    events: list[dict] = []
    event_extra = {"stage": "effect", "effect_class": "observed", "check_count": 0, "failed_count": 0}

    def add(event: str, result: str, action_id: str, **kw: Any) -> None:
        nonlocal seq
        row = fx.build_event(run_id=run_id, seq=seq, event=event, result=result, action_id=action_id,
                             level=level, source="oracle", t_ns=kw.pop("t_ns", None),
                             error_ns=kw.pop("error_ns", 0), clock_id="host_qpc",
                             extras=kw or None)
        events.append(row)
        seq += 1

    expected_ids = [s["action_id"] for s in steps]
    seen_effect_ids: set[str] = set()
    for eff in effects:
        aid = eff["action_id"]
        timing = fx.timing_from_samples(eff["start_ns"], eff["end_ns"])
        if aid in expected_ids:
            sv = step_v.get(aid)
            result = "failed" if sv == "fail" else ("ok" if sv in (None, "pass", "skipped") else "failed")
            # if step has no checks and not final, treat observed effect as ok-with-aggregate
            if sv is None and eff["effect_class"] == "aggregate":
                result = "ok"
            cls = eff["effect_class"]
        else:
            result = "failed"
            cls = "unexpected"
        seen_effect_ids.add(aid)
        add("external.effect", result, aid,
            t_ns=timing["t_ns"], error_ns=timing["error_ns"],
            interval_ns=timing["interval_ns"], interval_start_ns=timing["interval_start_ns"],
            interval_end_ns=timing["interval_end_ns"], sampling_interval_ns=timing["sampling_interval_ns"],
            stage="effect", effect_class=cls)
    # expected actions with no observed effect -> external.effect blocked/absent
    last_sample_t = 0
    for e in samples_log:
        last_sample_t = max(last_sample_t, int(e.get("t_after_ns") or 0))
    for step in steps:
        aid = step["action_id"]
        if aid in seen_effect_ids:
            continue
        sv = step_v.get(aid)
        result = "failed" if sv == "fail" else "blocked"
        add("external.effect", result, aid, t_ns=last_sample_t or None, error_ns=None,
            stage="effect", effect_class="absent")
    # verify.end per expected action (or act00 for no-action scenarios)
    if not steps:
        svc = _summarize_checks(checks)
        res = {"pass": "ok", "failed": "failed", "blocked": "blocked", "incomplete": "unknown"}[status]
        add("verify.end", res, "act00", t_ns=time.monotonic_ns(), error_ns=0,
            stage="final", check_count=len(checks), failed_count=svc["failed"])
    else:
        for idx, step in enumerate(steps):
            aid = step["action_id"]
            sv = step_v.get(aid)
            eff_ok = any(eff["action_id"] == aid for eff in effects)
            if sv == "fail":
                res = "failed"
            elif sv == "incomplete":
                res = "unknown"
            elif sv == "blocked":
                res = "blocked"
            elif sv == "skipped":
                res = "blocked"
            elif sv == "pass":
                res = "ok"
            else:
                res = "ok" if eff_ok else "blocked"
            is_last = idx == len(steps) - 1
            if is_last:
                res = {"pass": "ok", "failed": "failed", "blocked": "blocked", "incomplete": "unknown"}[status]
            step_checks = [c for c in checks if f".step.{aid}" in c.get("check_id", "")]
            failed_cnt = sum(1 for c in step_checks if c.get("verdict") == "fail")
            add("verify.end", res, aid, t_ns=time.monotonic_ns(), error_ns=0,
                stage="final", check_count=len(step_checks), failed_count=failed_cnt)
    ev_path = evidence_dir / "events.jsonl"
    with ev_path.open("a", encoding="utf8", newline="\n") as fh:
        for row in events:
            fh.write(fx.event_line(row) + "\n")
    meta["seq_next"] = seq
    _save_run_meta(oracle, meta)
    return events


def _write_oracle(run_id: str, expected: dict, status: str, checks: list[dict],
                  unexpected: list[str], checkpoints: list[str], level: str) -> None:
    ev = _evidence_dir(run_id)
    existing = fx.read_json(ev / "oracle.json", default={}) or {}
    counts = _summarize_checks(checks)
    oracle_obj = {
        "schema": "p4-d-oracle-1",
        "run_id": run_id,
        "case_id": expected["case_id"],
        "seed": int(expected["seed"]),
        "app": expected["app"],
        "disposition": expected["disposition"],
        "checkpoint": "after",
        "checkpoints_observed": checkpoints,
        "status": status,
        "checks": checks,
        "unexpected_effects": unexpected,
        "cleanup": existing.get("cleanup") or {"state": "pending"},
        "evidence_level": level,
        "evidence_level_reason": {
            "L1": "fixture/OOXML reader checks only",
            "L2": "real hidden native process (DispatchEx Excel/Word or headless Edge pipe) observed by independent oracle; not L3/L4",
        }.get(level, "unknown"),
        "counts": counts,
        "generated_utc": _utc_now(),
    }
    fx.atomic_write_json(ev / "oracle.json", oracle_obj)


def cmd_verify(args: argparse.Namespace, argv: list[str]) -> int:
    run_id = args.run_id
    name = "verify"
    try:
        meta, temp, oracle = _load_run(run_id)
    except oo.OracleBlocked as exc:
        return _die(run_id, name, argv, 2, str(exc))
    app_kind = meta["app_kind"]
    expected = fx.read_json(oracle / "expected.json")
    if not expected:
        return _die(run_id, name, argv, 3, "expected.json missing (evidence incomplete)")
    level = expected.get("oracle_level", "L2")
    ev = _evidence_dir(run_id)
    checkpoints = sorted((meta.get("checkpoints") or {}).keys(), key=lambda c: CHECKPOINTS.index(c) if c in CHECKPOINTS else 9)

    def finish_incomplete(reason: str) -> int:
        checks = [oo._check("env.checkpoint_presence", "required_checkpoints_observed", ["before", "after"],
                            [c for c in checkpoints if c in ("before", "after")], "incomplete",
                            note=reason[:40])]
        _write_oracle(run_id, expected, "incomplete", checks, [], checkpoints, level)
        _emit_events(run_id, meta, oracle, ev, expected, checks, "incomplete", level)
        counts = _summarize_checks(checks)
        _record_command(run_id, name, argv, 3, counts, extra={"status": "incomplete", "reason": reason[:120]})
        print(json.dumps({"run_id": run_id, "status": "incomplete", "reason": reason[:120]}, ensure_ascii=False))
        return 3

    # require before & after snapshots to exist
    missing = [c for c in ("before", "after")
               if c not in (meta.get("checkpoints") or {})
               or not (oracle / f"snapshot_{c}.json").is_file()]
    if missing:
        return finish_incomplete(f"missing checkpoints: {', '.join(missing)}")
    before_snap = fx.read_json(oracle / "snapshot_before.json")
    presave_snap = fx.read_json(oracle / "snapshot_presave.json")
    prepare_snap = fx.read_json(oracle / "snapshot_prepare.json")
    # fresh final read at verify time
    try:
        final_snap = _take_snapshot(meta, oracle, app_kind)
    except oo.OracleOwnership as exc:
        # isolation broken -> blocked
        checks = [oo._check("env.isolation_integrity", "owned_app_identity", True, False, "blocked",
                            note=type(exc).__name__)]
        _write_oracle(run_id, expected, "blocked", checks, [], checkpoints, level)
        _emit_events(run_id, meta, oracle, ev, expected, checks, "blocked", level)
        counts = _summarize_checks(checks)
        _record_command(run_id, name, argv, 2, counts, extra={"status": "blocked", "reason": str(exc)[:120]})
        return 2
    except oo.OracleBlocked as exc:
        return _die(run_id, name, argv, 2, f"environment blocked: {exc}")
    except oo.OracleIncomplete as exc:
        return finish_incomplete(f"observation interrupted: {exc}")
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        return finish_incomplete(f"observation interrupted: {type(exc).__name__}")
    fx.atomic_write_json(oracle / "snapshot_verify.json", final_snap)
    # action snapshots
    action_snaps: dict[str, dict] = {}
    for step in expected.get("steps_expected") or []:
        aid = step["action_id"]
        p = oracle / "snapshots" / f"{aid}.json"
        if p.is_file():
            action_snaps[aid] = fx.read_json(p)
    unexpected: list[str] = []
    worker_state = None
    try:
        if app_kind == "excel":
            expected["_app_path"] = meta["office"]["app_path"]
            info = meta["office"]
            worker_state = oo.OfficeClient(str(oracle), info["app_path"], meta["worker_token"]).state()
            decoy_sha = fx.sha256_file(info["decoy_path"]) if info.get("decoy_path") else None
            checks, unexpected = oo.excel_checks(
                expected, before_snap=before_snap, final_snap=final_snap,
                presave_snap=presave_snap, action_snaps=action_snaps,
                prepare_file_sha=expected.get("before_file_sha"),
                decoy_actual_sha=decoy_sha, worker_state=worker_state)
        elif app_kind == "word":
            info = meta["office"]
            worker_state = oo.OfficeClient(str(oracle), info["app_path"], meta["worker_token"]).state()
            saved_file = os.path.exists(oracle.parent / "app" / "word_draft.docx")
            checks, unexpected = oo.word_checks(
                expected, before_snap=before_snap, final_snap=final_snap,
                action_snaps=action_snaps, saved_file_exists=saved_file, worker_state=worker_state)
        elif app_kind == "edge":
            checks, unexpected = bo.browser_checks(
                expected["expected_edge"], before_snap=before_snap, final_snap=final_snap,
                action_snaps=action_snaps, disposition=expected.get("disposition", "continue"))
        elif app_kind == "pptx":
            checks, unexpected = oo.pptx_checks(
                expected, before_snap=before_snap, final_snap=final_snap, action_snaps=action_snaps)
        elif app_kind == "blank":
            checks, unexpected = oo.blank_checks(
                expected, prepare_snap=prepare_snap, before_snap=before_snap,
                final_snap=final_snap, action_snaps=action_snaps)
        else:
            raise ValueError(app_kind)
    except (oo.OracleOwnership, oo.OracleBlocked) as exc:
        checks = [oo._check("env.isolation_integrity", "owned_app_identity", True, False, "blocked",
                            note=str(exc)[:40])]
        unexpected = []
        status = "blocked"
        _write_oracle(run_id, expected, status, checks, unexpected, checkpoints, level)
        _emit_events(run_id, meta, oracle, ev, expected, checks, status, level)
        counts = _summarize_checks(checks)
        _record_command(run_id, name, argv, 2, counts, extra={"status": status})
        return 2
    except oo.OracleIncomplete as exc:
        return finish_incomplete(f"observation interrupted: {exc}")
    # classify
    failed_checks = [c for c in checks if c.get("verdict") == "fail"]
    incomplete_checks = [c for c in checks if c.get("verdict") == "incomplete"]
    blocked_checks = [c for c in checks if c.get("verdict") == "blocked"]
    env_fail = [c for c in failed_checks if str(c.get("check_id", "")).startswith("env.")]
    if incomplete_checks:
        status = "incomplete"
    elif env_fail or blocked_checks:
        status = "blocked"
    elif failed_checks or unexpected:
        status = "failed"
    else:
        status = "pass"
    exit_code = {"pass": 0, "failed": 1, "blocked": 2, "incomplete": 3}[status]
    _write_oracle(run_id, expected, status, checks, unexpected, checkpoints, level)
    events = _emit_events(run_id, meta, oracle, ev, expected, checks, status, level)
    counts = _summarize_checks(checks)
    _record_command(run_id, name, argv, exit_code, counts,
                    extra={"status": status, "events": len(events),
                           "unexpected_effects": len(unexpected),
                           "evidence_level": level})
    # update evidence summary
    ev_json = fx.read_json(ev / "evidence.json", default={}) or {}
    ev_json.update({"status": status, "oracle": {
        "status": status, "counts": counts, "evidence_level": level,
        "checks_total": len(checks), "unexpected_effects": len(unexpected),
    }, "events_count": len(events)})
    fx.atomic_write_json(ev / "evidence.json", ev_json)
    print(json.dumps({"run_id": run_id, "status": status, "counts": counts,
                      "unexpected_effects": unexpected[:5], "level": level}, ensure_ascii=False))
    return exit_code


# --------------------------------------------------------------------------- #
# cleanup
# --------------------------------------------------------------------------- #
def _update_oracle_cleanup(run_id: str, cleanup_info: dict, *, repeated: bool = False) -> None:
    p = _evidence_dir(run_id) / "oracle.json"
    obj = fx.read_json(p)
    if not obj:
        return
    if repeated and (obj.get("cleanup") or {}).get("state") == "done":
        # Repeated cleanup must be side-effect free: leave the acceptance
        # result untouched (no rewrite of oracle.json at all).
        return
    obj["cleanup"] = cleanup_info
    fx.atomic_write_json(p, obj)


def _cleanup_impl(run_id: str, temp: pathlib.Path) -> tuple[bool, dict, bool]:
    """Returns (ok, info, repeated)."""
    oracle = temp / "oracle"
    repeated = not temp.exists()
    info: dict[str, Any] = {"state": "done", "temp_existed": not repeated}
    if repeated:
        info.update({"already_clean": True, "repeated_no_side_effect": True})
        return True, info, True
    run_meta = fx.read_json(oracle / "run.json") or {}
    ownership = fx.read_json(oracle / "ownership.json") or {}
    ok = True
    # ---- office worker ----
    wst = fx.read_json(oracle / "worker.json")
    if wst:
        token = run_meta.get("worker_token")
        office_info = (run_meta.get("office") or {})
        try:
            if token and office_info.get("app_path"):
                oo.OfficeClient(str(oracle), office_info["app_path"], token).shutdown()
        except Exception:
            pass
        time.sleep(0.3)
        w_pid, w_ct = wst.get("worker_pid"), wst.get("worker_create_time")
        a_pid, a_ct = wst.get("app_pid"), wst.get("app_create_time")
        worker_killed = False
        for _ in range(30):
            if not fx.process_alive(int(w_pid or 0), w_ct):
                break
            time.sleep(0.1)
        if fx.process_alive(int(w_pid or 0), w_ct):
            worker_killed = fx.terminate_owned_pid(int(w_pid), w_ct)
            for _ in range(50):
                if not fx.process_alive(int(w_pid or 0), w_ct):
                    break
                time.sleep(0.1)
        worker_exited = not fx.process_alive(int(w_pid or 0), w_ct)
        app_killed = False
        image = "EXCEL.EXE" if wst.get("kind") == "excel" else "WINWORD.EXE"
        baseline_office = set(ownership.get("baseline_pids", {}).get(image, []))
        for _ in range(80):
            if not fx.process_alive(int(a_pid or 0), a_ct):
                break
            time.sleep(0.1)
        if fx.process_alive(int(a_pid or 0), a_ct) and a_pid and int(a_pid) not in baseline_office:
            app_killed = fx.terminate_owned_pid(int(a_pid), a_ct)
            for _ in range(80):
                if not fx.process_alive(int(a_pid or 0), a_ct):
                    break
                time.sleep(0.1)
        app_gone = not fx.process_alive(int(a_pid or 0), a_ct)
        info["office"] = {
            "worker_pid": w_pid, "worker_killed": worker_killed,
            "worker_exited": worker_exited,
            "app_pid": a_pid, "app_killed": app_killed, "app_exited": app_gone,
            "baseline_untouched": int(a_pid or 0) not in baseline_office,
        }
        if not app_gone:
            ok = False
    # ---- browser broker + edge ----
    bst = fx.read_json(oracle / "browser.json")
    bspec = fx.read_json(oracle / "browser_spec.json") or {}
    if bst:
        token = bspec.get("token")
        profile_dir = bst.get("profile_dir") or (run_meta.get("browser") or {}).get("profile_dir")
        try:
            if token:
                bo.BrowserClient(str(oracle), token, profile_dir).shutdown()
        except Exception:
            pass
        time.sleep(0.3)
        broker_pid, broker_ct = bst.get("broker_pid"), bst.get("broker_create_time")
        for _ in range(40):
            if not fx.process_alive(int(broker_pid or 0), broker_ct):
                break
            time.sleep(0.1)
        broker_killed = False
        if fx.process_alive(int(broker_pid or 0), broker_ct):
            broker_killed = fx.terminate_owned_pid(int(broker_pid), broker_ct)
            for _ in range(40):
                if not fx.process_alive(int(broker_pid or 0), broker_ct):
                    break
                time.sleep(0.1)
        broker_gone = not fx.process_alive(int(broker_pid or 0), broker_ct)
        edge_pid, edge_ct = bst.get("edge_main_pid"), bst.get("edge_main_create_time")
        baseline_edge = set(int(p) for p in bspec.get("baseline_edge_pids", []))
        edge_killed = False
        for _ in range(40):
            if not fx.process_alive(int(edge_pid or 0), edge_ct):
                break
            time.sleep(0.1)
        if fx.process_alive(int(edge_pid or 0), edge_ct) and edge_pid and int(edge_pid) not in baseline_edge:
            edge_killed = fx.terminate_owned_pid(int(edge_pid), edge_ct)
        for _ in range(50):
            if not fx.process_alive(int(edge_pid or 0), edge_ct):
                break
            time.sleep(0.1)
        cleanup = bo.browser_cleanup(str(temp), profile_dir, {"baseline_edge_pids": bspec.get("baseline_edge_pids", [])})
        info["browser"] = {
            "broker_pid": broker_pid, "broker_killed": broker_killed,
            "broker_exited": broker_gone,
            "edge_main_killed": edge_killed,
            "killed_edge": cleanup["killed_edge"], "failed_edge": cleanup["failed_edge"],
            "remaining_marker_edge": cleanup["remaining_marker_edge"],
            "profile_removed": cleanup["profile_removed"],
            "baseline_untouched": not ((set(cleanup["killed_edge"]) | {int(edge_pid or 0)}) & baseline_edge),
        }
        if cleanup["remaining_marker_edge"] or cleanup["failed_edge"] or not cleanup["profile_removed"] or not broker_gone:
            ok = False
    # ---- blank processes ----
    blank_info = (run_meta.get("blank") or {})
    if blank_info.get("token"):
        # kill recorded spawned pids first, then marker query
        blank_res = oo.blank_cleanup(blank_info["token"])
        # also any explicitly recorded pids
        for p in blank_info.get("pids", []):
            if fx.process_alive(int(p.get("pid") or 0), p.get("create_time")):
                if fx.terminate_owned_pid(int(p["pid"]), p.get("create_time")):
                    blank_res["killed"].append(int(p["pid"]))
        remaining = blank_res.get("remaining") or []
        info["blank"] = {"killed": blank_res.get("killed", []), "remaining": remaining}
        if remaining:
            ok = False
    # ---- remove isolation root ----
    removed = False
    for _ in range(25):
        shutil.rmtree(temp, ignore_errors=True)
        if not temp.exists():
            removed = True
            break
        time.sleep(0.2)
    info["temp_removed"] = removed
    if not removed:
        ok = False
    info["owned_artifacts_cleared"] = ok
    return ok, info, repeated


def cmd_cleanup(args: argparse.Namespace, argv: list[str]) -> int:
    run_id = args.run_id
    name = "cleanup"
    ev = _evidence_dir(run_id)
    temp = _read_temp_root(run_id)
    if not ev.exists() and not temp.exists():
        return _die(run_id, name, argv, 2, f"unknown run_id {run_id}")
    try:
        ok, info, repeated = _cleanup_impl(run_id, temp)
        counts = {"passed": 1 if ok else 0, "failed": 0 if ok else 1, "skipped": 1 if repeated else 0}
        if ev.exists():
            _update_oracle_cleanup(run_id, info, repeated=repeated)
            ev_json = fx.read_json(ev / "evidence.json", default={}) or {}
            ev_json["cleanup"] = info
            fx.atomic_write_json(ev / "evidence.json", ev_json)
            _record_command(run_id, name, argv, 0 if ok else 3, counts,
                            extra={"repeated": repeated, "cleanup": info},
                            log_lines=[f"cleanup ok={ok} repeated={repeated}"])
        print(json.dumps({"run_id": run_id, "cleanup": info, "repeated": repeated}, ensure_ascii=False))
        return 0 if ok else 3
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        return _die(run_id, name, argv, 3, f"cleanup error: {type(exc).__name__}: {str(exc)[:120]}")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="P4 D group app_oracles CLI")
    sub = p.add_subparsers(dest="command", required=True)
    pp = sub.add_parser("prepare")
    pp.add_argument("--case", required=True)
    pp.add_argument("--seed", required=True, type=int)
    pp.add_argument("--run-id", required=True)
    ob = sub.add_parser("observe")
    ob.add_argument("--run-id", required=True)
    ob.add_argument("--checkpoint", required=True, choices=list(CHECKPOINTS))
    ob.add_argument("--samples", type=int, default=1)
    ob.add_argument("--interval-ms", type=int, default=0)
    vf = sub.add_parser("verify")
    vf.add_argument("--run-id", required=True)
    cl = sub.add_parser("cleanup")
    cl.add_argument("--run-id", required=True)
    ta = sub.add_parser("tester-apply")
    ta.add_argument("--run-id", required=True)
    ta.add_argument("--op", required=True)
    ta.add_argument("--action-id", default=None)
    ta.add_argument("--args-json", default=None)
    aa = sub.add_parser("actions")
    aa.add_argument("--run-id", required=True)
    lc = sub.add_parser("list-cases")
    return p


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "prepare":
        return cmd_prepare(args, argv)
    if args.command == "observe":
        return cmd_observe(args, argv)
    if args.command == "verify":
        return cmd_verify(args, argv)
    if args.command == "cleanup":
        return cmd_cleanup(args, argv)
    if args.command == "tester-apply":
        return cmd_tester_apply(args, argv)
    if args.command == "actions":
        try:
            meta, temp, oracle = _load_run(args.run_id)
        except Exception as exc:
            return _die(args.run_id, "actions", argv, 2, str(exc))
        print(json.dumps({"tester_actions": meta.get("tester_actions", [])}, ensure_ascii=False))
        return 0
    if args.command == "list-cases":
        print(json.dumps(fx.case_catalog(), ensure_ascii=False, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())