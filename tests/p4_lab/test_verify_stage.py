"""verify-stage: the frozen manifest is the only trust anchor. A stage that
matches it is verified; anything else is refused with a named code: missing
file, wrong hash, wrong size, wrong version, extra file (unknown origin),
path traversal, duplicate entries, reparse points, missing DLLs, test pages,
debug ports, secrets, bad archives. Without a manifest only a candidate is
written and it can never certify itself."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import zipfile
from pathlib import Path

import pytest

from p4_lab.conftest import HISTORICAL_STAGE, PAGES, PREVIEW_PAGE, build_fixture_stage, lab, run_cli, write_ui_source

V = lab("verify_stage")
L = lab("_p4lab")


@pytest.fixture
def stage(tmp_path, system_pe_sources):
    return build_fixture_stage(tmp_path, system_pe_sources)


@pytest.fixture
def ui(tmp_path):
    return write_ui_source(tmp_path, with_preview=True)


def _verify(stage: Path, out: Path, **kw):
    events = L.EventStream(out / "events.jsonl", "run-test")
    try:
        report, code = V.verify(stage, out=out, events=events, **kw)
    finally:
        events.close()
    return report, code


def _codes(report: dict) -> set[str]:
    return {p["code"] for p in report["problems"]}


def _frozen(stage: Path, out: Path, ui: Path) -> Path:
    """Turn the candidate into a properly frozen manifest (what the mainline does)."""
    report, code = _verify(stage, out, manifest_path=None, archive=None, requirements=None, ui_source=ui, strict=False)
    assert code == L.EXIT_BLOCKED and report["problems"] == []
    candidate = json.loads((out / "candidate-manifest.json").read_text(encoding="utf-8"))
    assert candidate["trust"] == V.CANDIDATE_TRUST and candidate["frozen"] is False and candidate["candidate_only"] is True
    # The mainline reviews, classifies and re-freezes into a NEW file; the candidate marker must be gone.
    for entry in candidate["files"]:
        entry["source"] = "fixture"
    candidate.update(frozen=True, frozen_by="mainline", trust="frozen", candidate_only=False)
    candidate.pop("note", None)
    path = out / "frozen.json"
    path.write_text(json.dumps(candidate), encoding="utf-8")
    return path


def test_the_candidate_marker_cannot_be_laundered_into_a_frozen_manifest(stage, tmp_path, ui):
    """frozen=true on the candidate file itself is still refused: the file is not a trust anchor."""
    report, code = _verify(stage, tmp_path / "f", manifest_path=None, archive=None, requirements=None, ui_source=ui, strict=False)
    candidate = json.loads((tmp_path / "f" / "candidate-manifest.json").read_text(encoding="utf-8"))
    candidate.update(frozen=True, frozen_by="mainline")
    laundered = tmp_path / "f" / "laundered.json"
    laundered.write_text(json.dumps(candidate), encoding="utf-8")
    with pytest.raises(V.ManifestError, match="CANDIDATE_SELF_ATTEST"):
        V.load_manifest(laundered)


def test_clean_fixture_without_manifest_is_candidate_only(stage, tmp_path, ui):
    report, code = _verify(stage, tmp_path / "o1", manifest_path=None, archive=None, requirements=None, ui_source=ui, strict=False)
    assert code == L.EXIT_BLOCKED and report["verdict"] == "candidate_only" and report["trust"] == V.CANDIDATE_TRUST
    assert report["problems"] == [] and report["ui"]["pages"]["center.html"]["status"] == "ok"
    assert set(report["ui"]["pages"]) == {"center.html", "floating.html", "quick.html", "confirm.html"}
    text = (tmp_path / "o1" / "candidate-manifest.json").read_text(encoding="utf-8")
    assert "NOT A TRUST ANCHOR" in text and '"candidate_only": true' in text
    assert json.loads(text)["ui_pages"]["confirm.html"]["sha256"] == hashlib.sha256(PAGES["confirm.html"]).hexdigest()
    # The stage did not change: the scan is read-only.
    assert sorted(p.name for p in stage.iterdir())[0] == "Aivela.exe"


def test_frozen_manifest_verifies_and_a_candidate_cannot_self_certify(stage, tmp_path, ui):
    frozen = _frozen(stage, tmp_path / "f", ui)
    report, code = _verify(stage, tmp_path / "o2", manifest_path=frozen, archive=None, requirements=None, ui_source=None, strict=False)
    assert code == L.EXIT_OK and report["verdict"] == "verified" and report["problems"] == []
    assert report["ui"]["pages"]["confirm.html"]["sha256"] == hashlib.sha256(PAGES["confirm.html"]).hexdigest()
    # The same files offered as a "manifest" without the mainline's freeze are refused.
    candidate = tmp_path / "f" / "candidate-manifest.json"
    report, code = _verify(stage, tmp_path / "o3", manifest_path=candidate, archive=None, requirements=None, ui_source=None, strict=False)
    assert code == L.EXIT_BLOCKED and report["verdict"] == "rejected"
    assert "CANDIDATE_SELF_ATTEST" in report["problems"][0]["detail"]
    assert report["problems"][0]["code"] == "MANIFEST_REFUSED"


def test_a_manifest_that_only_says_frozen_without_the_mainline_is_refused(stage, tmp_path, ui):
    frozen = _frozen(stage, tmp_path / "f", ui)
    data = json.loads(frozen.read_text(encoding="utf-8"))
    data["frozen_by"] = "someone"
    other = tmp_path / "f" / "not-mainline.json"
    other.write_text(json.dumps(data), encoding="utf-8")
    report, code = _verify(stage, tmp_path / "o", manifest_path=other, archive=None, requirements=None, ui_source=None, strict=False)
    assert code == L.EXIT_BLOCKED and report["problems"][0]["code"] == "MANIFEST_REFUSED"
    assert "NOT_FROZEN" in report["problems"][0]["detail"]


def test_missing_file_is_a_failure(stage, tmp_path, ui):
    frozen = _frozen(stage, tmp_path / "f", ui)
    (stage / "resources" / "opencode.exe").unlink()
    report, code = _verify(stage, tmp_path / "o", manifest_path=frozen, archive=None, requirements=None, ui_source=None, strict=False)
    assert code == L.EXIT_FAIL and report["verdict"] == "rejected"
    assert {"MISSING_FILE", "REQUIRED_FILE_MISSING"} <= _codes(report)


def test_wrong_hash_and_wrong_size_are_failures(stage, tmp_path, ui):
    frozen = _frozen(stage, tmp_path / "f", ui)
    (stage / "VERSION.txt").write_text("0.2.0-dev-preview\nplatform=windows-x64\nextra=1\n", encoding="utf-8")
    # Same length, different bytes: only the digest can tell.
    script = (stage / "Loopback-Aivela.ps1").read_bytes()
    assert script.count(b"$ErrorActionPreference = 'Stop'") == 1
    (stage / "Loopback-Aivela.ps1").write_bytes(script.replace(b"$ErrorActionPreference = 'Stop'", b"$ErrorActionPreference = 'stop'", 1))
    report, code = _verify(stage, tmp_path / "o", manifest_path=frozen, archive=None, requirements=None, ui_source=None, strict=False)
    assert code == L.EXIT_FAIL
    problems = {p["path"]: p for p in report["problems"]}
    assert problems["VERSION.txt"]["code"] == "SIZE_MISMATCH"
    assert problems["Loopback-Aivela.ps1"]["code"] == "HASH_MISMATCH"
    assert problems["Loopback-Aivela.ps1"]["detail"]["stage"] == L.sha256_file(stage / "Loopback-Aivela.ps1")


def test_wrong_version_is_a_failure_and_the_right_one_passes(stage, tmp_path, ui):
    frozen = _frozen(stage, tmp_path / "f", ui)
    data = json.loads(frozen.read_text(encoding="utf-8"))
    dll = next(e for e in data["files"] if e["path"] == "brain/python/python312.dll")
    real = L.parse_pe(stage / "brain" / "python" / "python312.dll")["version"]["FixedFileVersion"]
    dll["version"] = "9.9.9.9"
    bad = tmp_path / "f" / "bad-version.json"
    bad.write_text(json.dumps(data), encoding="utf-8")
    report, code = _verify(stage, tmp_path / "o", manifest_path=bad, archive=None, requirements=None, ui_source=None, strict=False)
    assert code == L.EXIT_FAIL and {"VERSION_MISMATCH"} <= _codes(report)
    dll["version"] = real
    good = tmp_path / "f" / "good-version.json"
    good.write_text(json.dumps(data), encoding="utf-8")
    report, code = _verify(stage, tmp_path / "o", manifest_path=good, archive=None, requirements=None, ui_source=None, strict=False)
    assert code == L.EXIT_OK


def test_an_extra_file_is_an_unknown_origin(stage, tmp_path, ui):
    frozen = _frozen(stage, tmp_path / "f", ui)
    (stage / "resources" / "extra-plugin.dll").write_bytes(b"MZ" + b"\0" * 64)
    report, code = _verify(stage, tmp_path / "o", manifest_path=frozen, archive=None, requirements=None, ui_source=None, strict=False)
    assert code == L.EXIT_FAIL and "EXTRA_FILE" in _codes(report)
    assert next(p for p in report["problems"] if p["code"] == "EXTRA_FILE")["path"] == "resources/extra-plugin.dll"
    # Excluded classes (pyc, logs, the WebView2 user data folder) never enter the package and are reported, not refused.
    (stage / "resources" / "extra-plugin.dll").unlink()
    (stage / "brain" / "python" / "__pycache__").mkdir()
    (stage / "brain" / "python" / "__pycache__" / "x.cpython-312.pyc").write_bytes(b"\0")
    (stage / "Aivela.exe.WebView2" / "EBWebView").mkdir(parents=True)
    (stage / "Aivela.exe.WebView2" / "EBWebView" / "Preferences").write_text("{}", encoding="utf-8")
    report, code = _verify(stage, tmp_path / "o2", manifest_path=frozen, archive=None, requirements=None, ui_source=None, strict=False)
    assert code == L.EXIT_OK and report["scan"]["excluded_count"] == 2


@pytest.mark.parametrize("path, reason", [
    ("../escape.dll", "path traversal"), ("C:\\abs\\x.dll", "absolute path"), ("/rooted/x", "absolute path"), ("a\\..\\b", "path traversal"),
])
def test_manifest_path_traversal_is_refused(stage, tmp_path, ui, path, reason):
    frozen = _frozen(stage, tmp_path / "f", ui)
    data = json.loads(frozen.read_text(encoding="utf-8"))
    data["files"].append({"path": path, "size": 1, "sha256": "0" * 64, "source": "x"})
    bad = tmp_path / "f" / "traversal.json"
    bad.write_text(json.dumps(data), encoding="utf-8")
    report, code = _verify(stage, tmp_path / "o", manifest_path=bad, archive=None, requirements=None, ui_source=None, strict=False)
    assert code == L.EXIT_BLOCKED and report["problems"][0]["code"] == "MANIFEST_REFUSED"
    assert reason in report["problems"][0]["detail"]


def test_duplicate_manifest_entries_are_refused(stage, tmp_path, ui):
    frozen = _frozen(stage, tmp_path / "f", ui)
    data = json.loads(frozen.read_text(encoding="utf-8"))
    entry = next(e for e in data["files"] if e["path"] == "VERSION.txt")
    data["files"].append({**entry, "path": "version.TXT"})
    bad = tmp_path / "f" / "dup.json"
    bad.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(V.ManifestError, match="DUPLICATE_PATH"):
        V.load_manifest(bad)


@pytest.mark.parametrize("mutation", ["no_source", "bad_hash", "not_frozen", "empty_files"])
def test_incomplete_manifests_are_refused(stage, tmp_path, ui, mutation):
    frozen = _frozen(stage, tmp_path / "f", ui)
    data = json.loads(frozen.read_text(encoding="utf-8"))
    if mutation == "no_source":
        del data["files"][0]["source"]
    elif mutation == "bad_hash":
        data["files"][0]["sha256"] = "zz"
    elif mutation == "not_frozen":
        data["frozen"] = "yes"
    else:
        data["files"] = []
    bad = tmp_path / "f" / f"{mutation}.json"
    bad.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(V.ManifestError):
        V.load_manifest(bad)


def test_a_reparse_point_in_the_stage_is_never_followed(stage, tmp_path, ui):
    frozen = _frozen(stage, tmp_path / "f", ui)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("outside", encoding="utf-8")
    junction = stage / "resources" / "linked"
    _winapi = pytest.importorskip("_winapi")
    _winapi.CreateJunction(str(outside), str(junction))
    try:
        report, code = _verify(stage, tmp_path / "o", manifest_path=frozen, archive=None, requirements=None, ui_source=None, strict=False)
        assert code == L.EXIT_FAIL and "REPARSE_POINT" in _codes(report)
        assert "resources/linked/secret.txt" not in {p["path"] for p in report["problems"]}
    finally:
        os.rmdir(junction)
    assert (outside / "secret.txt").read_text(encoding="utf-8") == "outside"


def test_missing_dll_and_wrong_location_are_failures(stage, tmp_path, ui):
    frozen = _frozen(stage, tmp_path / "f", ui)
    # No System32 at all (a clean machine without the VC++ runtime): vcruntime140.dll is gone too.
    (stage / "brain" / "python" / "vcruntime140.dll").unlink()
    scan = V.scan_stage(stage)
    empty_system32 = tmp_path / "no-system32"
    empty_system32.mkdir()
    dll = V.check_dlls(scan, stage, system32=empty_system32)
    missing = {(p["path"], p["detail"]["dll"]) for p in dll["problems"] if p["code"] == "DLL_MISSING"}
    assert ("brain/python/python312.dll", "VCRUNTIME140.dll") in missing
    assert all(p["code"] == "DLL_MISSING" for p in dll["problems"]) and dll["soft"] == []
    assert dll["machines"] == {"x64": 6}
    # The same stage on a machine that has the redist in System32: soft, not fatal (strict makes it fatal).
    dll = V.check_dlls(scan, stage)
    assert not dll["problems"] and any(p["code"] == "DLL_NOT_APPLOCAL_MSVC" for p in dll["soft"])
    report, code = _verify(stage, tmp_path / "o-strict", manifest_path=frozen, archive=None, requirements=None, ui_source=None, strict=True)
    assert code == L.EXIT_FAIL and "DLL_NOT_APPLOCAL_MSVC" in _codes(report)
    # python312.dll copied to the stage root needs vcruntime140.dll, which lives only in brain\python: the loader would not find it.
    shutil.copy2(stage / "brain" / "python" / "vcruntime140_1.dll", stage / "brain" / "python" / "vcruntime140.dll")
    shutil.copy2(stage / "brain" / "python" / "python312.dll", stage / "tool.dll")
    scan = V.scan_stage(stage)
    dll = V.check_dlls(scan, stage)
    wrong = [p for p in dll["problems"] + dll["soft"] if p["code"] == "DLL_WRONG_LOCATION"]
    assert wrong and all(p["path"] == "tool.dll" for p in wrong)
    assert {p["detail"]["dll"] for p in wrong} >= {"VCRUNTIME140.dll"}


def test_test_page_debug_port_and_secret_in_the_embedded_ui_are_failures(tmp_path, system_pe_sources):
    ui = write_ui_source(tmp_path, with_preview=True)
    bad = build_fixture_stage(tmp_path / "bad", system_pe_sources, exe_extra=PREVIEW_PAGE)
    report, code = _verify(bad, tmp_path / "o", manifest_path=None, archive=None, requirements=None, ui_source=ui, strict=False)
    assert "UI_TEST_ARTIFACT_EMBEDDED" in _codes(report)
    debug_page = PAGES["center.html"].replace(b"CENTER-PAGE", b"Center<script>ws://localhost:5173/x</script>")
    (tmp_path / "ui-source" / "center.html").write_bytes(debug_page)
    debug_exe = system_pe_sources["small_dll"].read_bytes() + debug_page + b"".join(PAGES[k] for k in ("floating.html", "quick.html", "confirm.html"))
    (bad / "Aivela.exe").write_bytes(debug_exe)
    report, code = _verify(bad, tmp_path / "o2", manifest_path=None, archive=None, requirements=None, ui_source=tmp_path / "ui-source", strict=False)
    assert "DEBUG_PORT_IN_UI" in _codes(report)


def test_a_page_that_is_not_this_round_s_build_fails(tmp_path, system_pe_sources):
    ui = write_ui_source(tmp_path, with_preview=False)
    stage = build_fixture_stage(tmp_path / "st", system_pe_sources)
    (tmp_path / "ui-source" / "center.html").write_bytes(PAGES["center.html"].replace(b"CENTER-PAGE", b"NEW-BUILD"))
    report, code = _verify(stage, tmp_path / "o", manifest_path=None, archive=None, requirements=None, ui_source=ui, strict=False)
    page = report["ui"]["pages"]["center.html"]
    assert page["status"] == "failed" and page["code"] == "UI_PAGE_NOT_EMBEDDED"
    assert report["ui"]["pages"]["floating.html"]["status"] == "ok"


def test_manifest_ui_hash_drift_is_a_failure(stage, tmp_path, ui):
    frozen = _frozen(stage, tmp_path / "f", ui)
    data = json.loads(frozen.read_text(encoding="utf-8"))
    data["ui_pages"]["center.html"]["sha256"] = "0" * 64
    bad = tmp_path / "f" / "ui-drift.json"
    bad.write_text(json.dumps(data), encoding="utf-8")
    report, code = _verify(stage, tmp_path / "o", manifest_path=bad, archive=None, requirements=None, ui_source=None, strict=False)
    assert code == L.EXIT_FAIL and "UI_PAGE_HASH_MISMATCH" in _codes(report)
    # Without any source or manifest entry the page is "unverified", never "ok".
    (tmp_path / "ui-source" / "quick.html").unlink()
    report, code = _verify(stage, tmp_path / "o2", manifest_path=None, archive=None, requirements=None, ui_source=tmp_path / "ui-source", strict=False)
    assert report["ui"]["pages"]["quick.html"]["status"] == "unverified" and "UI_SOURCE_UNAVAILABLE" in _codes(report)


def test_test_artifacts_personal_config_and_secrets_in_the_stage_are_failures(stage, tmp_path, ui):
    (stage / "tests").mkdir()
    (stage / "tests" / "test_stage.py").write_text("def test_x(): pass\n", encoding="utf-8")
    (stage / "resources" / "auth.json").write_text('{"api_key": "sk-abcdefghijklmnopqrstuvwxyz012345"}', encoding="utf-8")
    (stage / "resources" / "notes.txt").write_text("token = \"ABCDEFGHIJKLMNOPQRSTUVWXYZ123456\"\n", encoding="utf-8")
    report, code = _verify(stage, tmp_path / "o", manifest_path=None, archive=None, requirements=None, ui_source=None, strict=False)
    codes = _codes(report)
    assert {"TEST_ARTIFACT_IN_STAGE", "PERSONAL_CONFIG_IN_STAGE", "SECRET_IN_STAGE"} <= codes
    assert os.environ.get("USERNAME", "\0") not in json.dumps(report)


def _zip(stage: Path, path: Path, *, top="Aivela-top", duplicates=(), traversal=(), corrupt=None):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in ("Aivela.exe", "VERSION.txt", "brain/python/python.exe", "resources/opencode.exe"):
            zf.write(stage / rel, f"{top}/{rel}")
        for rel in duplicates:
            zf.write(stage / rel, f"{top}/{rel}")
        for name in traversal:
            zf.writestr(name, b"evil")
    if corrupt:
        raw = bytearray(path.read_bytes())
        pos = raw.find(b"PK\x03\x04", 8)
        raw[pos + 30:pos + 32] = b"\xff\xff"
        path.write_bytes(bytes(raw))


def test_archive_crc_digests_duplicates_and_traversal(stage, tmp_path):
    good = tmp_path / "good.zip"
    _zip(stage, good)
    sidecar = good.with_name(good.name + ".sha256")
    sidecar.write_text(L.sha256_file(good) + "  good.zip\n", encoding="utf-8")
    scan = V.scan_stage(stage)
    result = V.check_archive(good, scan)
    assert result["crc_ok"] and result["problems"] == [] and result["sidecar"]["matches"] is True and result["top"] == "Aivela-top"
    sidecar.write_text("0" * 64 + "  good.zip\n", encoding="utf-8")
    assert "ARCHIVE_DIGEST_MISMATCH" in {p["code"] for p in V.check_archive(good, scan)["problems"]}
    dup = tmp_path / "dup.zip"
    _zip(stage, dup, duplicates=("VERSION.txt",))
    assert "ARCHIVE_DUPLICATE_ENTRY" in {p["code"] for p in V.check_archive(dup, scan)["problems"]}
    evil = tmp_path / "evil.zip"
    _zip(stage, evil, traversal=("../outside.txt", "Aivela-top/../../x.txt"))
    assert "ARCHIVE_TRAVERSAL" in {p["code"] for p in V.check_archive(evil, scan)["problems"]}
    broken = tmp_path / "broken.zip"
    _zip(stage, broken, corrupt=True)
    assert "ARCHIVE_CRC" in {p["code"] for p in V.check_archive(broken, scan)["problems"]}


def test_cli_exit_codes_and_stage_diff_files(stage, tmp_path, ui):
    code, evidence, out, err = run_cli(["verify-stage", "--stage", str(stage), "--ui-source", str(ui)], tmp_path / "cli1")
    assert code == 2 and evidence["verdict"] == "candidate_only" and evidence["level"] == "L1"
    assert (tmp_path / "cli1" / "cli-out" / "stage-diff.json").is_file()
    frozen = _frozen(stage, tmp_path / "f", ui)
    code, evidence, out, err = run_cli(["verify-stage", "--stage", str(stage), "--manifest", str(frozen)], tmp_path / "cli2")
    assert code == 0 and evidence["verdict"] == "verified"
    (stage / "LICENSE").unlink(missing_ok=True)
    (stage / "aivela.ico").write_bytes(b"x")
    code, evidence, out, err = run_cli(["verify-stage", "--stage", str(stage), "--manifest", str(frozen)], tmp_path / "cli3")
    assert code == 1 and evidence["verdict"] == "rejected" and "EXTRA_FILE" in out


def test_requirements_are_checked_inside_the_stage(stage, tmp_path, ui):
    reqs = tmp_path / "reqs.json"
    reqs.write_text(json.dumps([{"name": "httpx", "version": "0.29.0", "kind": "pip", "required_for": "B"},
                                {"name": "numpy", "version": "1.26.4", "kind": "pip", "required_for": "A"}]), encoding="utf-8")
    site = stage / "brain" / "python" / "Lib" / "site-packages"
    site.mkdir(parents=True)
    (site / "httpx-0.29.0.dist-info").mkdir()
    report, code = _verify(stage, tmp_path / "o", manifest_path=None, archive=None, requirements=reqs, ui_source=None, strict=False)
    codes = _codes(report)
    assert "DEPENDENCY_PRESENT" not in codes and "DEPENDENCY_MISSING" in codes
    assert {r["name"] for r in report["requirements"] if r["status"] == "missing"} == {"numpy"}


@pytest.mark.skipif(not HISTORICAL_STAGE.is_dir(), reason="historical R1 install not on this machine")
def test_historical_r1_package_reports_its_real_gaps():
    """The V3.4-R1 build: Aivela.exe needs the VC runtime only present under brain\\python,
    and the three ui-next pages are older than this round's build."""
    out = Path(os.environ.get("TEMP", ".")) / "p4lab-historical-test"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir()
    report, code = _verify(HISTORICAL_STAGE, out, manifest_path=None, archive=None, requirements=None, ui_source=None, strict=False)
    codes = _codes(report)
    assert code == L.EXIT_BLOCKED and report["verdict"] == "candidate_only"
    assert {"DLL_WRONG_LOCATION", "UI_PAGE_NOT_EMBEDDED"} <= codes
    wrong = [p for p in report["problems"] if p["code"] == "DLL_WRONG_LOCATION"]
    assert {p["path"] for p in wrong} == {"Aivela.exe"}
    assert report["ui"]["pages"]["confirm.html"]["sha256"] == "1465a6e16babe279539d669f3a2e2a3c5df7a596711f14e73b891e2d3265da8c"
    assert "SECRET_IN_STAGE" not in codes and "TEST_ARTIFACT_IN_STAGE" not in codes
    shutil.rmtree(out, ignore_errors=True)
