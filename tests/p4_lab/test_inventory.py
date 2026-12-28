"""inventory: read-only survey with the three groups (missing / version
mismatch / unverified), the disk and commit budget, the recovery steps for a
full D: drive and Windows 1455, and the A/B requirements receiver."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from p4_lab.conftest import HISTORICAL_STAGE, lab, run_cli

I = lab("inventory")
L = lab("_p4lab")


def _events(tmp_path: Path):
    return L.EventStream(tmp_path / "events.jsonl", "run-inv")


def test_requirements_file_is_validated(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text('[{"name": "x", "version": "1", "kind": "wheel"}]', encoding="utf-8")
    with pytest.raises(L.LabError, match="unknown requirements kind"):
        I.load_requirements(bad)
    bad.write_text('{"name": "x"}', encoding="utf-8")
    with pytest.raises(L.LabError):
        I.load_requirements(bad)
    good = tmp_path / "good.json"
    good.write_text('{"items": [{"name": "httpx", "version": "0.29.0", "kind": "pip", "required_for": "B"}]}', encoding="utf-8")
    assert I.load_requirements(good)[0]["required_for"] == "B"


def test_requirements_are_classified_against_the_stage(tmp_path):
    site = tmp_path / "stage" / "brain" / "python" / "Lib" / "site-packages"
    site.mkdir(parents=True)
    (site / "httpx-0.29.0.dist-info").mkdir()
    (site / "onnxruntime-1.20.1.dist-info").mkdir()
    (tmp_path / "stage" / "weights.bin").write_bytes(b"model-bytes")
    items = [
        {"name": "httpx", "version": "0.29.0", "kind": "pip", "required_for": "B"},
        {"name": "onnxruntime", "version": "1.22.0", "kind": "pip", "required_for": "A"},
        {"name": "numpy", "version": "1.26.4", "kind": "pip", "required_for": "A"},
        {"name": "weights.bin", "version": "1", "kind": "model", "path": "weights.bin", "sha256": "0" * 64, "required_for": "B"},
        {"name": "missing.bin", "version": "1", "kind": "model", "path": "missing.bin", "required_for": "B"},
        {"name": "version.dll", "version": "10.0.26100.1", "kind": "dll", "required_for": "A"},
    ]
    results = {r["name"]: r for r in I.check_requirements(items, tmp_path / "stage")}
    assert results["httpx"]["status"] == "present"
    assert results["onnxruntime"]["status"] == "version_mismatch" and results["onnxruntime"]["found"] == "1.20.1"
    assert results["numpy"]["status"] == "missing"
    assert results["weights.bin"]["status"] == "version_mismatch" and results["weights.bin"]["sha256"] != "0" * 64
    assert results["missing.bin"]["status"] == "missing"  # reported, never silently dropped
    assert results["version.dll"]["status"] in ("present", "version_mismatch")  # read from the System32 PE version resource


def test_budget_flags_small_disks_low_commit_and_unknown_target(monkeypatch, tmp_path):
    monkeypatch.setattr(I.shutil, "disk_usage", lambda path: type("U", (), {"free": 5 * 2**30, "total": 100 * 2**30})())
    monkeypatch.setattr(L, "memory_status", lambda: {"status": "ok", "commit_available_gib": 0.5, "commit_limit_gib": 10})
    result = I.budget(700 * 2**20, tmp_path, None)
    assert not result["ok"]
    assert any("free" in p and "< 10 GiB" in p for p in result["problems"])
    assert any("1455" in p for p in result["problems"])
    assert any("cargo target drive unknown" in p for p in result["problems"])
    assert result["estimate"]["commit_headroom_bytes_min"] == 2 * 2**30
    monkeypatch.setattr(I.shutil, "disk_usage", lambda path: type("U", (), {"free": 50 * 2**30, "total": 100 * 2**30})())
    monkeypatch.setattr(L, "memory_status", lambda: {"status": "ok", "commit_available_gib": 20, "commit_limit_gib": 48})
    assert I.budget(700 * 2**20, tmp_path, tmp_path)["ok"]


def test_recovery_steps_cover_the_d_drive_and_windows_1455_without_self_action():
    text = json.dumps(I.RECOVERY, ensure_ascii=False)
    assert "1455" in text and "paging file" in text
    assert "never changes the page file" in text and "never removes them by itself" in text
    assert any("C:" in step for entry in I.RECOVERY for step in entry["steps"])


def test_inventory_runs_read_only_and_groups_the_host(tmp_path):
    out = tmp_path / "o"
    events = _events(out)
    try:
        result, code = I.run(None, None, out, signature=False, events=events)
    finally:
        events.close()
    assert code in (0, L.EXIT_BLOCKED)
    assert result["read_only"] is True and result["level"] == "L1"
    assert set(result["groups"]) == {"missing", "version_mismatch", "unverified"}
    assert any("A/B dependency list" in u["item"] for u in result["groups"]["unverified"])
    assert result["host"]["windows"]["build"] and result["tools"]["webview2"]["status"] in ("present", "missing")
    assert result["budget"]["drives"]["memory"]["status"] == "ok" and result["budget"]["recovery"] == I.RECOVERY
    text = (out / "inventory.json").read_text(encoding="utf-8")
    assert os.environ.get("USERNAME", "\0") not in text
    # Only the interface alias and the category are kept; no SSID or other network name is recorded.
    assert all(set(profile) == {"alias", "category"} for profile in result["host"]["network_profiles"])
    assert "SSID" not in text
    lines = [json.loads(line) for line in (out / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert lines[-1]["event"] == "install.checked" and lines[-1]["check"] == "inventory"


def test_inventory_cli_and_missing_stage(tmp_path):
    missing = tmp_path / "no-such-stage"
    code, evidence, out, err = run_cli(["inventory", "--stage", str(missing), "--no-signature"], tmp_path)
    assert code == L.EXIT_BLOCKED
    inventory = json.loads((tmp_path / "cli-out" / "inventory.json").read_text(encoding="utf-8"))
    assert any(m["item"] == "stage" for m in inventory["groups"]["missing"])
    assert inventory["stage"]["exists"] is False


@pytest.mark.skipif(not HISTORICAL_STAGE.is_dir(), reason="historical R1 install not on this machine")
def test_historical_r1_inventory_fingerprints_key_files(tmp_path):
    out = tmp_path / "o"
    events = _events(out)
    try:
        result, code = I.run(HISTORICAL_STAGE, None, out, signature=False, events=events)
    finally:
        events.close()
    keys = result["stage"]["key_files"]
    assert keys["Aivela.exe"]["sha256"] == "ba6f505c523f8a21a79b77aeb86ce13038f07ee6b61d5361c65cf295526e8abb"
    assert keys["resources/opencode.exe"]["sha256"] == "9a735720499bfaed8fc62db6f45123aebff929f33af885038068e8068da51cf5"
    assert result["stage"]["pinned"]["python_bundled"] == "3.12.14"
    assert result["stage"]["pinned"]["opencode_required_by_product"] == "1.19.6"
    assert keys["resources/opencode.exe"]["pe"]["machine"] == "x64"
    unverified = {u["item"] for u in result["groups"]["unverified"]}
    assert "stage:resources/opencode.exe version" in unverified
    # Each shipped helper script is compared with the working tree; the flag must equal a direct comparison.
    from p4_lab.conftest import REPO_ROOT
    for name in ("Install-Aivela.ps1", "Uninstall-Aivela.ps1", "Loopback-Aivela.ps1", "check_loopback.py"):
        shipped = (HISTORICAL_STAGE / name).read_bytes()
        tree = (REPO_ROOT / "packaging" / "release" / "install" / name).read_bytes()
        assert keys[name]["matches_worktree"] is (shipped == tree), name
    assert os.environ.get("USERNAME", "\0") not in json.dumps(result)
