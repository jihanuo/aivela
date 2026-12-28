"""CLI golden tests: validate / summarize / monitor contracts, exit codes, determinism."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts" / "acceptance" / "p4_metrics"
GOLDEN_CHAIN = Path(__file__).resolve().parent / "golden_chain"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_validate_golden_chain_and_required_events(cli, fx):
    code, payload, out, err = cli([
        "validate",
        "--manifest", str(GOLDEN_CHAIN / "manifest.json"),
        "--events", str(GOLDEN_CHAIN / "events"),
    ])
    assert code == 0, (out, err)
    assert payload["ok"] is True
    assert payload["counts"]["lines_valid"] == 53
    assert payload["counts"]["errors"] == 0
    names = payload["diagnostics"]["events_by_name"]
    for ev in fx.chain_required_events():
        assert ev in names, "missing chain event: %s" % ev
    assert all(v["count"] > 0 for v in payload["diagnostics"]["streams"].values())


def test_summarize_golden_chain_passes_and_repeat_is_byte_identical(cli, tmp_path):
    out1 = tmp_path / "run1"
    out2 = tmp_path / "run2"
    args = [
        "summarize",
        "--manifest", str(GOLDEN_CHAIN / "manifest.json"),
        "--events", str(GOLDEN_CHAIN / "events"),
    ]
    code1, payload1, so1, se1 = cli(args + ["--out", str(out1)])
    assert code1 == 0, (so1, se1)
    code2, payload2, so2, se2 = cli(args + ["--out", str(out2)])
    assert code2 == 0
    for name in ("summary.json", "timeline.csv", "failures.jsonl", "report.md",
                 "inputs.sha256.json"):
        assert (out1 / name).is_file(), name
        assert (out1 / name).read_bytes() == (out2 / name).read_bytes(), name
    summary = json.loads((out1 / "summary.json").read_text(encoding="utf-8"))
    assert summary["verdict"]["status"] == "pass" and summary["verdict"]["exit_code"] == 0
    assert summary["redlines"]["triggered"] is False
    assert summary["coverage"]["ok"] is True
    assert summary["instrumentation_gaps"] == []
    m = {x["metric"]: x for x in summary["metrics_flat"]}
    for metric in ("first_word", "early_A", "early_B", "short_command", "takeover",
                   "resume", "correction_freeze", "correction_present", "anchor",
                   "verify", "first_frame", "volume_indicator"):
        assert metric in m, metric
        assert m[metric]["pass"] is True, (metric, m[metric])
        assert m[metric]["n"] == 1
    for stage in ("stage.vad", "stage.asr", "stage.inference", "stage.readback"):
        assert stage in m, stage
        assert m[stage]["success"] == 1
    # inputs digest matches actual bytes
    digests = summary["input_digests"]
    assert digests["manifest_sha256"] == _sha(GOLDEN_CHAIN / "manifest.json")
    by_name = {e["name"]: e["sha256"] for e in digests["events"]}
    for p in (GOLDEN_CHAIN / "events").glob("*.jsonl"):
        assert by_name[p.name] == _sha(p)
    # timeline rows cover all 12 expected items
    csv_text = (out1 / "timeline.csv").read_text(encoding="utf-8")
    assert csv_text.count("\n") >= 13
    # failures.jsonl empty when everything passes
    assert (out1 / "failures.jsonl").read_text(encoding="utf-8") == ""


def test_own_samples_valid_zero_errors_and_invalid_rejected(cli):
    code, payload, out, err = cli([
        "validate", "--manifest", str(SCRIPTS_DIR / "manifest.json"),
        "--events", str(SCRIPTS_DIR / "samples.jsonl"),
    ])
    assert code == 0, (out, err)
    assert payload["ok"] is True and payload["counts"]["lines_valid"] == 6
    assert payload["counts"]["errors"] == 0
    results = payload["diagnostics"]["results_by_value"]
    assert results.get("ok", 0) >= 2
    assert sum(v for k, v in results.items() if k != "ok") >= 2

    code2, payload2, out2, err2 = cli([
        "validate", "--manifest", str(SCRIPTS_DIR / "manifest.json"),
        "--events", str(SCRIPTS_DIR / "invalid.jsonl"),
    ])
    assert code2 == 3, (code2, out2, err2)
    assert payload2["ok"] is False
    assert payload2["counts"]["lines_invalid"] == 19
    assert payload2["counts"]["lines_valid"] == 0
    assert payload2["counts"]["errors"] >= 19


def test_validate_other_groups_samples_read_only(cli):
    files = {
        "A": REPO_ROOT / "build/v35/p4/A/r002/samples.jsonl",
        "B": REPO_ROOT / "build/v35/p4/B/r001/samples.jsonl",
        "C": REPO_ROOT / "build/v35/p4/C/r001/samples.jsonl",
        "F": REPO_ROOT / "build/v35/p4/F/r011/samples.jsonl",
    }
    missing = [k for k, p in files.items() if not p.is_file()]
    if missing:
        pytest.skip("group sample files not present: %s" % missing)
    manifest = str(SCRIPTS_DIR / "manifest.json")
    for grp in ("A", "C", "F"):
        code, payload, out, err = cli(["validate", "--manifest", manifest,
                                        "--events", str(files[grp])])
        assert code == 0, (grp, out, err)
        assert payload["ok"] is True and payload["counts"]["errors"] == 0
    # B samples now use integer revisions after E-COMPAT-002.
    code_b, payload_b, out_b, err_b = cli(["validate", "--manifest", manifest,
                                           "--events", str(files["B"])])
    assert code_b == 0, (out_b, err_b)
    assert payload_b["counts"]["errors"] == 0
    code_bc, payload_bc, out_bc, err_bc = cli(["validate", "--manifest", manifest,
                                               "--events", str(files["B"]),
                                               "--compat-null-revision"])
    assert code_bc == 0, (out_bc, err_bc)
    assert payload_bc["ok"] is True and payload_bc["counts"]["errors"] == 0
    assert payload_bc["diagnostics"]["compat_null_revision"] == 0


def test_illegal_content_summarize_returns_3_and_no_leak(cli, fx, tmp_path):
    secret = "secret transcript text 华东"
    manifest = fx.make_manifest(expected_actions=[fx.make_item("verify", "trg-1", action_id="act-1")])
    ev = fx.make_event("MAIN", "driver.begin", 1, 1_000_000_000, run_id="r-test",
                       action_id="act-1", text=secret)
    mp = tmp_path / "manifest.json"
    fx.write_json(mp, manifest)
    ep = tmp_path / "events"
    fx.write_events(ep, {"MAIN.jsonl": [ev]})
    out = tmp_path / "out"
    code, payload, so, se = cli(["summarize", "--manifest", str(mp),
                                 "--events", str(ep), "--out", str(out)])
    assert code == 3, (code, so, se)
    assert payload["status"] == "illegal_evidence"
    for name in ("summary.json", "timeline.csv", "failures.jsonl", "report.md",
                 "inputs.sha256.json"):
        assert (out / name).is_file()
        text = (out / name).read_text(encoding="utf-8")
        assert secret not in text, "private content leaked into %s" % name
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert summary["verdict"]["status"] == "illegal_evidence" and summary["verdict"]["exit_code"] == 3


def test_missing_manifest_and_protected_out_path(cli, fx, tmp_path):
    code, payload, so, se = cli(["validate", "--manifest", str(tmp_path / "nope.json"),
                                 "--events", str(GOLDEN_CHAIN / "events")])
    assert code == 2 and payload["error"] == "manifest_file_missing"

    tmp_out = tmp_path / "should_not_exist"
    code2, payload2, so2, se2 = cli(["summarize", "--manifest", str(tmp_path / "nope.json"),
                                     "--events", str(GOLDEN_CHAIN / "events"),
                                     "--out", str(tmp_out)])
    assert code2 == 2
    assert not tmp_out.exists()

    # output inside the product scripts directory must be refused
    guarded = SCRIPTS_DIR / "should_never_be_created"
    code3, payload3, so3, se3 = cli(["summarize", "--manifest", str(GOLDEN_CHAIN / "manifest.json"),
                                     "--events", str(GOLDEN_CHAIN / "events"),
                                     "--out", str(guarded)])
    assert code3 == 2 and payload3["error"] == "invalid_out"
    assert not guarded.exists()
    # output inside the events input directory must be refused
    events_sub = GOLDEN_CHAIN / "events" / "sub_out"
    code4, payload4, so4, se4 = cli(["summarize", "--manifest", str(GOLDEN_CHAIN / "manifest.json"),
                                     "--events", str(GOLDEN_CHAIN / "events"),
                                     "--out", str(events_sub)])
    assert code4 == 2 and payload4["error"] == "invalid_out"
    assert not events_sub.exists()


def test_validate_with_out_writes_validate_json(cli, tmp_path):
    out = tmp_path / "vout"
    code, payload, so, se = cli([
        "validate", "--manifest", str(SCRIPTS_DIR / "manifest.json"),
        "--events", str(SCRIPTS_DIR / "samples.jsonl"), "--out", str(out),
    ])
    assert code == 0
    assert (out / "validate.json").is_file()
    data = json.loads((out / "validate.json").read_text(encoding="utf-8"))
    assert data["ok"] is True and data["exit_code"] == 0