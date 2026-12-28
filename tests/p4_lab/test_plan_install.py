"""plan-install and the E19/E20 matrix: plans only, never an installation. The
firewall rule policy and the uninstall check are pure functions tested with
fixtures; the plan proves it wrote nothing outside --out; matrix.ps1 in
DryRun reads the system and refuses to act; Execute without a valid
authorization is refused before anything runs."""
from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from p4_lab.conftest import LAB_DIR, REPO_ROOT, build_fixture_stage, lab, run_cli

A = lab("plan_install")
L = lab("_p4lab")

TARGET = Path(r"C:\p4-disposable\Public-fixed-fresh-install\Aivela")
GID = A.group_id(TARGET)


def _good_rules(target: Path = TARGET) -> list[dict]:
    gid = A.group_id(target)
    return [
        {"name": f"{gid}-python", "group": f"Aivela-Loopback-{gid}", "program": str(target / "brain" / "python" / "python.exe"),
         "direction": "Inbound", "action": "Allow", "profile": "Public", "enabled": "True", "local": ["127.0.0.1"],
         "remote": ["127.0.0.1"], "protocol": "TCP", "edge": "Block", "store": "PersistentStore"},
        {"name": f"{gid}-opencode", "group": f"Aivela-Loopback-{gid}", "program": str(target / "resources" / "opencode.exe"),
         "direction": "Inbound", "action": "Allow", "profile": "Public", "enabled": "True", "local": ["127.0.0.1"],
         "remote": ["127.0.0.1"], "protocol": "TCP", "edge": "Block", "store": "PersistentStore"},
    ]


def _codes(verdict: dict) -> list[str]:
    return sorted(p["code"] for p in verdict["problems"])


def test_group_id_matches_the_official_scripts_formula():
    # Loopback-Aivela.ps1: SHA-256 of the lower-cased full path, upper-case hex, first 24 chars.
    import hashlib
    raw = hashlib.sha256(str(TARGET).lower().encode()).hexdigest()[:24].upper()
    assert GID == raw and len(GID) == 24
    assert A.group_id("C:\\X\\Y") == A.group_id("c:\\x\\y\\") == A.group_id(Path("c:/x/y"))


def test_exactly_the_two_expected_rules_pass():
    verdict = A.evaluate_rules(_good_rules(), TARGET, firewall_profiles={"Public": True, "Private": False})
    assert verdict["verdict"] == "ok" and verdict["problems"] == []
    assert A.evaluate_rules([], TARGET)["verdict"] == "missing"


@pytest.mark.parametrize("mutation, codes", [
    ({"remote": ["Any"]}, ["RULE_ADDRESS_SCOPE"]),
    ({"local": ["127.0.0.1", "10.0.0.0/8"]}, ["RULE_ADDRESS_SCOPE"]),
    ({"profile": "Any"}, ["RULE_PROFILE"]),
    ({"profile": "Private"}, ["RULE_PROFILE"]),
    ({"enabled": "False"}, ["RULE_DISABLED"]),
    ({"direction": "Outbound"}, ["RULE_DIRECTION"]),
    ({"action": "Block"}, ["RULE_ACTION"]),
    ({"protocol": "UDP"}, ["RULE_PROTOCOL"]),
    ({"edge": "Allow"}, ["RULE_EDGE_TRAVERSAL"]),
    ({"program": "Any"}, ["RULE_PROGRAM_WILDCARD", "RULE_PROGRAM_FORBIDDEN"]),
    ({"program": "C:\\Windows\\System32\\svchost.exe"}, ["RULE_PROGRAM_CONFLICT", "RULE_PROGRAM_FORBIDDEN"]),
    ({"program": r"C:\p4-disposable\Aivela.exe.WebView2\EBWebView\msedgewebview2.exe"}, ["RULE_PROGRAM_CONFLICT", "RULE_PROGRAM_FORBIDDEN"]),
    ({"program": r"C:\Python312\python.exe"}, ["RULE_PROGRAM_CONFLICT"]),  # a shared Python: path differs from the installed one
    ({"program": r"C:\p4-disposable\OtherInstall\brain\python\python.exe"}, ["RULE_PROGRAM_CONFLICT"]),
])
def test_every_deviation_from_the_two_rule_policy_is_a_conflict(mutation, codes):
    rules = _good_rules()
    rules[0].update(mutation)
    verdict = A.evaluate_rules(rules, TARGET, firewall_profiles={"Public": True})
    assert verdict["verdict"] == "conflict"
    assert set(codes) <= set(_codes(verdict)), (codes, _codes(verdict))


def test_missing_extra_and_firewall_off_are_conflicts():
    rules = _good_rules()
    verdict = A.evaluate_rules(rules[:1], TARGET)
    assert verdict["verdict"] == "conflict" and "RULE_MISSING" in _codes(verdict)
    extra = dict(rules[0], name=f"Aivela-Loopback-{GID}-webview", program=r"C:\x\msedgewebview2.exe")
    verdict = A.evaluate_rules([*rules, extra], TARGET)
    assert verdict["verdict"] == "conflict" and "RULE_UNEXPECTED" in _codes(verdict)
    verdict = A.evaluate_rules(_good_rules(), TARGET, firewall_profiles={"Public": False})
    assert verdict["verdict"] == "conflict" and "FIREWALL_DISABLED" in _codes(verdict)
    # Rules of another install directory never count for this one.
    other = _good_rules(Path(r"C:\p4-disposable\Other\Aivela"))
    other_group = f"Aivela-Loopback-{A.group_id(Path(r'C:\p4-disposable\Other\Aivela'))}"
    assert A.evaluate_rules(other, TARGET)["verdict"] == "missing"
    others = A.other_group_rules(other + _good_rules(), TARGET)
    assert len(others) == 2 and {r["group"] for r in others} == {other_group}


def test_uninstall_residuals_are_detected():
    before = {"rules": _good_rules() + _good_rules(Path(r"C:\p4-disposable\Other\Aivela")), "registry": {"install_location": str(TARGET)},
              "targets": {str(TARGET): {"exists": True}}, "user_data": {"Aivela/config.json": [10, 1]}}
    clean_after = {"rules": _good_rules(Path(r"C:\p4-disposable\Other\Aivela")), "registry": {}, "targets": {str(TARGET): {"exists": False}},
                   "user_data": {"Aivela/config.json": [10, 1]}}
    assert A.evaluate_uninstall(before, clean_after, TARGET)["verdict"] == "ok"
    residual = dict(clean_after, rules=before["rules"])
    assert "UNINSTALL_RULE_RESIDUAL" in _codes(A.evaluate_uninstall(before, residual, TARGET))
    lost_other = {"rules": [], "registry": {}, "targets": {str(TARGET): {"exists": False}}, "user_data": {"Aivela/config.json": [10, 1]}}
    assert "UNINSTALL_TOUCHED_OTHER_GROUP" in _codes(A.evaluate_uninstall(before, lost_other, TARGET))
    still_there = dict(clean_after, targets={str(TARGET): {"exists": True}}, registry={"install_location": str(TARGET)})
    verdict = A.evaluate_uninstall(before, still_there, TARGET)
    assert {"UNINSTALL_DIR_REMAINS", "UNINSTALL_REGISTRY_REMAINS"} <= set(_codes(verdict))
    touched = dict(clean_after, user_data={"Aivela/config.json": [12, 2]})
    assert "UNINSTALL_USER_DATA_CHANGED" in _codes(A.evaluate_uninstall(before, touched, TARGET))


def test_planned_commands_never_enable_shortcuts_registry_launch_or_uac():
    for scenario in A.SCENARIOS:
        for command in A.planned_commands(Path(r"C:\stage"), TARGET, scenario, allow_loopback=False):
            if "Install-Aivela.ps1" in command:
                assert "-Silent" in command and "-NoShortcuts" in command and "-NoRegistry" in command and "-NoLaunch" in command
                assert "AllowLoopback" not in command
            assert "RunAs" not in command and "-Verb" not in command
    approved = A.planned_commands(Path(r"C:\stage"), TARGET, "repair-approved-fixed-dir", allow_loopback=True)
    assert any("-AllowLoopback" in c for c in approved)  # only with an explicit, separate UAC authorization


def test_preconditions_refuse_default_install_stage_and_running_processes(tmp_path):
    snapshot = {"processes": [{"pid": 1, "path": str(TARGET / "Aivela.exe")}], "rules": []}
    checks, failed = A.preconditions("fresh-install", "fixed", TARGET, Path(r"C:\stage"), snapshot, True)
    assert "PROCESS_RUNNING" in failed
    default = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Aivela"
    _, failed = A.preconditions("fresh-install", "fixed", default, Path(r"C:\stage"), {"processes": []}, True)
    assert "TARGET_DEFAULT_INSTALL" in failed
    # Target == stage is refused on path equality alone, and a non-empty target is never a fresh install.
    same = tmp_path / "stage-as-target"
    same.mkdir()
    (same / "Aivela.exe").write_bytes(b"MZ")
    _, failed = A.preconditions("fresh-install", "fixed", same, same, {"processes": []}, True)
    assert {"TARGET_IS_STAGE", "TARGET_NOT_EMPTY"} <= set(failed)
    _, failed = A.preconditions("fresh-install", "fixed", Path(r"C:\not-yet-there"), Path(r"C:\not-yet-there"), {"processes": []}, True)
    assert "TARGET_IS_STAGE" in failed
    _, failed = A.preconditions("upgrade-in-place", "fixed", TARGET, Path(r"C:\stage"), {"processes": [], "targets": {}}, True)
    assert "NO_EXISTING_INSTALL" in failed
    _, failed = A.preconditions("fresh-install", "fixed", TARGET, Path(r"C:\stage"), {"processes": []}, False)
    assert failed == ["STAGE_UNVERIFIED"]


def _snapshot(targets: dict | None = None, rules: list | None = None) -> dict:
    return {"schema": "aivela.p4-snapshot/1", "mode": "DryRun", "stage": "C:\\stage",
            "firewall_profiles": {"Domain": False, "Private": False, "Public": True},
            "network_profiles": [{"alias": "WLAN", "category": "Public"}],
            "rules": rules or [], "processes": [],
            "registry": {"uninstall_key_present": False, "install_location": None},
            "targets": targets or {}}


def test_plan_install_writes_nothing_outside_out(tmp_path, system_pe_sources):
    stage = build_fixture_stage(tmp_path / "fx", system_pe_sources)
    disposable = tmp_path / "disposable-root"
    disposable.mkdir()
    (disposable / "sentinel.txt").write_text("keep", encoding="utf-8")
    target = disposable / "Aivela"
    before = A.tree_manifest(disposable)
    snapshot_file = tmp_path / "snapshot.json"
    snapshot_file.write_text(json.dumps(_snapshot()), encoding="utf-8")
    out = tmp_path / "o"
    events = L.EventStream(out / "events.jsonl", "run-plan")
    try:
        result, code = A.plan(stage, target, out, stage_diff=None, snapshot=snapshot_file, events=events)
    finally:
        events.close()
    assert code == L.EXIT_BLOCKED and result["status"] == "blocked" and result["executed"] is False
    assert result["authorization"] == "not_granted" and "STAGE_UNVERIFIED" in result["reasons"]
    assert result["writes_outside_out"] == []
    assert A.tree_manifest(disposable) == before
    assert sorted(p.name for p in disposable.iterdir()) == ["sentinel.txt"]
    assert (disposable / "sentinel.txt").read_text(encoding="utf-8") == "keep"
    assert (out / "install-plan.json").is_file() and (out / "rollback.md").is_file()
    assert result["loopback"]["verdict"] == "missing"
    lines = [json.loads(line) for line in (out / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(e["event"], e["result"]) for e in lines] == [("install.checked", "blocked"), ("loopback.checked", "blocked")]


def test_plan_install_detects_a_conflicting_rule_in_the_target_group(tmp_path, system_pe_sources):
    stage = build_fixture_stage(tmp_path / "fx", system_pe_sources)
    disposable = tmp_path / "disposable-root"
    disposable.mkdir()
    target = disposable / "Aivela"
    bad = _good_rules(target)
    bad[0]["remote"] = ["Any"]
    snapshot_file = tmp_path / "snapshot.json"
    snapshot_file.write_text(json.dumps(_snapshot(rules=bad)), encoding="utf-8")
    out = tmp_path / "o"
    events = L.EventStream(out / "events.jsonl", "run-plan")
    try:
        result, code = A.plan(stage, target, out, stage_diff=None, snapshot=snapshot_file, events=events)
    finally:
        events.close()
    assert result["loopback"]["verdict"] == "conflict" and "RULE_ADDRESS_SCOPE" in [p["code"] for p in result["loopback"]["problems"]]
    lines = [json.loads(line) for line in (out / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert lines[-1]["event"] == "loopback.checked" and lines[-1]["result"] == "failed"
    assert f"Aivela-Loopback-{A.group_id(target)}" in (out / "rollback.md").read_text(encoding="utf-8")


def test_matrix_has_every_cell_and_executes_none(tmp_path, system_pe_sources):
    stage = build_fixture_stage(tmp_path / "fx", system_pe_sources)
    out = tmp_path / "o"
    events = L.EventStream(out / "events.jsonl", "run-matrix")
    try:
        result, code = A.matrix(_snapshot(rules=_good_rules(TARGET)), stage, Path(r"C:\p4-disposable"), out, events=events)
    finally:
        events.close()
    assert code == L.EXIT_BLOCKED and result["executed_any"] is False
    cells = {c["cell_id"]: c for c in result["cells"]}
    assert len(cells) == 24
    for network in ("Public", "Private"):
        for layout in ("portable", "fixed"):
            for scenario in A.SCENARIOS:
                assert f"{network}-{layout}-{scenario}" in cells
    assert all(c["executed"] is False for c in cells.values())
    assert all(c["authorization"] in ("not_granted", "not_applicable") for c in cells.values())
    assert sum(1 for c in cells.values() if c["result"] == "not_applicable") == 2  # portable repair-approved
    assert cells["Public-fixed-fresh-install"]["loopback"]["verdict"] == "ok"
    assert cells["Public-fixed-repair-approved-fixed-dir"]["loopback"]["verdict"] == "missing"
    assert cells["Private-fixed-fresh-install"]["loopback"]["verdict"] == "missing"
    assert cells["Public-portable-upgrade-in-place"]["first_failure"] in ("NO_EXISTING_INSTALL", "STAGE_UNVERIFIED", "ARCHIVE_NOT_GIVEN", "SECOND_ARCHIVE_NOT_GIVEN")
    rows = list(csv.DictReader((out / "matrix.csv").open(encoding="utf-8", newline="")))
    assert len(rows) == 24 and set(rows[0]) == set(A.CSV_COLUMNS)
    assert (out / "rollback.md").is_file() and "Rollback plan" in (out / "rollback.md").read_text(encoding="utf-8")
    lines = [json.loads(line) for line in (out / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    installs = [e for e in lines if e["event"] == "install.checked"]
    loops = [e for e in lines if e["event"] == "loopback.checked"]
    assert len(installs) == 22 and all(e["result"] == "blocked" for e in installs)
    assert len(loops) == 12 and {e["result"] for e in loops} == {"ok", "blocked"}
    assert all(e["cell"] for e in installs)


def test_matrix_ps1_dry_run_reads_the_system_and_executes_nothing(tmp_path, system_pe_sources):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Windows PowerShell not available")
    stage = build_fixture_stage(tmp_path / "fx", system_pe_sources)
    disposable = tmp_path / "disposable-root"
    disposable.mkdir()
    before = A.tree_manifest(disposable)
    out = tmp_path / "o"
    done = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(LAB_DIR / "matrix.ps1"),
                           "-Stage", str(stage), "-TargetRoot", str(disposable), "-Out", str(out), "-Python", sys.executable],
                          capture_output=True, text=True, timeout=600)
    assert done.returncode == 0, done.stderr
    assert "dry-run complete: 24 cells, none executed" in done.stdout
    rows = list(csv.DictReader((out / "matrix.csv").open(encoding="utf-8", newline="")))
    # Booleans are JSON-encoded in matrix.csv ("false"), never 1/0 or a word.
    assert len(rows) == 24 and all(r["executed"] == "false" for r in rows)
    assert all(r["authorization"] in ("not_granted", "not_applicable") for r in rows)
    assert sorted(r["result"] for r in rows).count("not_applicable") == 2
    assert A.tree_manifest(disposable) == before
    snapshot = json.loads((out / "snapshot.json").read_text(encoding="utf-8")) if (out / "snapshot.json").is_file() else json.loads((out / "matrix.json").read_text(encoding="utf-8"))
    assert os.environ.get("USERNAME", "\0") not in json.dumps(snapshot)
    for name in os.listdir(out):
        assert os.environ.get("USERNAME", "\0") not in (out / name).read_text(encoding="utf-8", errors="replace")


@pytest.mark.parametrize("extra", [["-Mode", "Execute"], ["-Mode", "Execute", "-Cell", "Public-fixed-fresh-install"],
                                   ["-Mode", "Execute", "-Cell", "Public-fixed-fresh-install", "-ConfirmCell", "Public-fixed-fresh-install"]])
def test_matrix_ps1_execute_is_refused_without_an_authorization(tmp_path, system_pe_sources, extra):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Windows PowerShell not available")
    stage = build_fixture_stage(tmp_path / "fx", system_pe_sources)
    disposable = tmp_path / "disposable-root"
    disposable.mkdir()
    (disposable / "keep.txt").write_text("k", encoding="utf-8")
    out = tmp_path / "o"
    before = A.tree_manifest(disposable)
    done = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(LAB_DIR / "matrix.ps1"),
                           "-Stage", str(stage), "-TargetRoot", str(disposable), "-Out", str(out), "-Python", sys.executable, *extra],
                          capture_output=True, text=True, timeout=600)
    assert done.returncode == 3 and "Execute needs -Authorization" in done.stderr
    assert A.tree_manifest(disposable) == before
    assert not (disposable / "Public-fixed-fresh-install").exists()


def test_matrix_ps1_execute_refuses_a_bad_or_expired_authorization(tmp_path, system_pe_sources):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Windows PowerShell not available")
    stage = build_fixture_stage(tmp_path / "fx", system_pe_sources)
    disposable = tmp_path / "disposable-root"
    disposable.mkdir()
    auth = tmp_path / "auth.json"
    auth.write_text(json.dumps({"schema": "aivela.p4-authorization/1", "approval_id": "x", "approved_by": "nobody", "expires_at": "2000-01-01T00:00:00Z",
                                "disposable_root": str(disposable), "approved_cells": ["Public-fixed-fresh-install"]}), encoding="utf-8")
    out = tmp_path / "o"
    before = A.tree_manifest(disposable)
    done = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(LAB_DIR / "matrix.ps1"),
                           "-Stage", str(stage), "-TargetRoot", str(disposable), "-Out", str(out), "-Python", sys.executable,
                           "-Mode", "Execute", "-Cell", "Public-fixed-fresh-install", "-ConfirmCell", "Public-fixed-fresh-install", "-Authorization", str(auth)],
                          capture_output=True, text=True, timeout=600)
    assert done.returncode == 3 and "expired" in done.stderr
    assert A.tree_manifest(disposable) == before


def test_plan_install_cli_and_tree_manifest(tmp_path, system_pe_sources):
    stage = build_fixture_stage(tmp_path / "fx", system_pe_sources)
    disposable = tmp_path / "disposable-root"
    disposable.mkdir()
    (disposable / "Aivela").mkdir()
    (disposable / "Aivela" / "x.txt").write_text("old", encoding="utf-8")
    manifest = A.tree_manifest(disposable)
    assert set(manifest) == {"Aivela/", "Aivela/x.txt"} and manifest["Aivela/x.txt"][0] == 3
    snapshot_file = tmp_path / "snapshot.json"
    snapshot_file.write_text(json.dumps(_snapshot()), encoding="utf-8")
    code, evidence, out, err = run_cli(["plan-install", "--stage", str(stage), "--target", str(disposable / "Aivela"), "--snapshot", str(snapshot_file)], tmp_path)
    assert code == L.EXIT_BLOCKED and evidence["verdict"] == "blocked"
    assert "TARGET_NOT_EMPTY" in out and "writes_outside_out\": []" in out
    assert (tmp_path / "cli-out" / "install-plan.json").is_file() and (tmp_path / "cli-out" / "rollback.md").is_file()
