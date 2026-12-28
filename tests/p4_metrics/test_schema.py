"""Golden tests for P4.1 schema, anonymity, stream diagnostics and clocks."""

from __future__ import annotations

import json
from pathlib import Path

import pytest


def _write(tmp_path: Path, rows_or_text, name="events.jsonl") -> Path:
    p = tmp_path / name
    if isinstance(rows_or_text, str):
        p.write_text(rows_or_text, encoding="utf-8")
    else:
        p.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows_or_text), encoding="utf-8")
    return p


def test_valid_sample_line_accepted(p4m, fx, tmp_path):
    m = fx.make_manifest()
    ev = [fx.make_event("E", "resource.sample", 1, 1000, sample_id="smp-1", status="ok")]
    p = _write(tmp_path, ev)
    res = p4m.schema.validate_events(m, [p])
    assert res.ok and not res.errors
    assert res.counts["lines_valid"] == 1 and res.counts["records_kept"] == 1
    assert len(res.events) == 1 and res.events[0]["event"] == "resource.sample"


def test_missing_required_field_rejected(p4m, fx, tmp_path):
    m = fx.make_manifest()
    ev = fx.make_event("E", "resource.sample", 1, 1000, sample_id="smp-1")
    del ev["result"]
    p = _write(tmp_path, [ev])
    res = p4m.schema.validate_events(m, [p])
    assert not res.ok
    assert any(e["code"] == "missing_field" and e["field"] == "result" for e in res.errors)


@pytest.mark.parametrize("field,value,code", [
    ("schema", "p4.0", "invalid_schema"),
    ("producer", "G", "invalid_producer"),
    ("level", "L5", "invalid_level"),
    ("source", "network", "invalid_source"),
    ("result", "maybe", "invalid_result"),
    ("seq", 0, "invalid_seq"),
    ("error_ns", -1, "invalid_error_ns"),
    ("t_ns", True, "invalid_t_ns"),
    ("revision", -2, "invalid_revision"),
    ("capture_epoch", -1, "invalid_epoch"),
    ("clock_id", "clock/slash", "invalid_clock_id"),
    ("run_id", "r" * 100, "invalid_run_id"),
])
def test_type_and_enum_rejections(p4m, fx, tmp_path, field, value, code):
    m = fx.make_manifest()
    ev = fx.make_event("E", "resource.sample", 1, 1000, sample_id="smp-1")
    ev[field] = value
    p = _write(tmp_path, [ev])
    res = p4m.schema.validate_events(m, [p])
    assert not res.ok
    assert any(e["code"] == code for e in res.errors), (code, res.errors)


def test_bool_is_not_int_for_revision(p4m, fx, tmp_path):
    m = fx.make_manifest()
    ev = fx.make_event("E", "resource.sample", 1, 1000, sample_id="smp-1")
    ev["revision"] = True
    p = _write(tmp_path, [ev])
    res = p4m.schema.validate_events(m, [p])
    assert any(e["code"] == "invalid_revision" for e in res.errors)


def test_revision_null_is_strict_by_default_and_compat_warns(p4m, fx, tmp_path):
    m = fx.make_manifest()
    ev = fx.make_event("E", "resource.sample", 1, 1000, sample_id="smp-1")
    ev["revision"] = None
    p = _write(tmp_path, [ev])
    strict = p4m.schema.validate_events(m, [p])
    assert not strict.ok
    assert any(e["code"] == "invalid_revision" for e in strict.errors)
    compat = p4m.schema.validate_events(m, [p], compat_null_revision=True)
    assert compat.ok
    assert compat.diagnostics["compat_null_revision"] == 1
    assert any(w["code"] == "compat_null_revision" for w in compat.warnings)


def test_event_namespace_is_enforced(p4m, fx, tmp_path):
    m = fx.make_manifest()
    rows = [
        fx.make_event("E", "transcript.final", 1, 1000, sample_id="smp-1"),
        fx.make_event("MAIN", "resource.sample", 1, 1000, sample_id="smp-1"),
        fx.make_event("E", "resource.sample", 1, 1000),  # missing sample_id
        fx.make_event("C", "input.physical", 1, 1000, action_id="a1"),
    ]
    p = _write(tmp_path, rows)
    res = p4m.schema.validate_events(m, [p])
    codes = {e["code"] for e in res.errors}
    assert "event_namespace" in codes
    assert "missing_sample_id" in codes
    assert res.counts["lines_valid"] == 1  # only C input.physical is fine


def test_illegal_content_transcript_and_coordinates_rejected(p4m, fx, tmp_path):
    m = fx.make_manifest()
    rows = [
        fx.make_event("E", "resource.sample", 1, 1000, sample_id="smp-1", text="改为华南订单"),
        fx.make_event("E", "resource.sample", 2, 2000, sample_id="smp-2", point_px=[100, 200]),
        fx.make_event("E", "resource.sample", 3, 3000, sample_id="smp-3", detail="C:\\Users\\alice\\a.txt"),
        fx.make_event("E", "resource.sample", 4, 4000, sample_id="smp-4", note="中文内容"),
        fx.make_event("E", "resource.sample", 5, 5000, sample_id="smp-5", transcript="secret words"),
        fx.make_event("E", "resource.sample", 6, 6000, sample_id="smp-6", nested={"x": 1, "y": 2}),
    ]
    p = _write(tmp_path, rows)
    res = p4m.schema.validate_events(m, [p])
    assert not res.ok and res.counts["lines_valid"] == 0
    codes = {e["code"] for e in res.errors}
    assert "forbidden_content_key" in codes
    assert "illegal_content_value" in codes
    # error messages must not echo the private content
    joined = json.dumps(res.errors, ensure_ascii=False)
    assert "改为华南订单" not in joined and "alice" not in joined and "secret words" not in joined


def test_unknown_optional_fields_accepted(p4m, fx, tmp_path):
    m = fx.make_manifest()
    ev = fx.make_event("E", "resource.sample", 1, 1000, sample_id="smp-1",
                       some_new_field=42, nested={"a": True, "b": [1, 2, 3]})
    res = p4m.schema.validate_events(m, [_write(tmp_path, [ev])])
    assert res.ok


def test_duplicate_identical_dedup_and_key_conflict(p4m, fx, tmp_path):
    m = fx.make_manifest()
    ev1 = fx.make_event("E", "resource.sample", 1, 1000, sample_id="smp-1", tree_private_bytes=10)
    ev2 = fx.make_event("E", "resource.sample", 2, 2000, sample_id="smp-2", tree_private_bytes=20)
    p = _write(tmp_path, [ev1, ev1, ev2])
    res = p4m.schema.validate_events(m, [p])
    assert res.ok
    assert res.diagnostics["duplicates_dropped"] == 1
    assert any(d["code"] == "duplicate_identical" for d in res.info)
    assert res.counts["records_kept"] == 2

    conflict = dict(ev1)
    conflict["tree_private_bytes"] = 999
    rows = [ev1, conflict]
    p2 = _write(tmp_path, rows, name="conflict.jsonl")
    res2 = p4m.schema.validate_events(m, [p2])
    assert not res2.ok
    assert any(e["code"] == "key_conflict" for e in res2.errors)
    assert res2.diagnostics["conflicts"]
    # conflict evidence must not leak content, only digests/keys
    assert "999" not in json.dumps(res2.errors)


def test_stream_order_missing_seq_stale_generation(p4m, fx, tmp_path):
    m = fx.make_manifest()
    rows = [
        fx.make_event("C", "input.physical", 2, 2000, capture_epoch=2, sample_id="i2", category="physical"),
        fx.make_event("C", "input.physical", 1, 1000, capture_epoch=1, sample_id="i1", category="physical"),
        fx.make_event("C", "input.physical", 4, 4000, capture_epoch=1, sample_id="i4", category="physical"),
    ]
    p = _write(tmp_path, rows)
    res = p4m.schema.validate_events(m, [p])
    # out-of-order and missing seq are diagnostics (warnings), stale epoch is warning
    wcodes = {w["code"] for w in res.warnings}
    assert "out_of_order" in wcodes
    assert "missing_seq" in wcodes
    assert "stale_generation" in wcodes
    assert res.ok
    assert res.diagnostics["stale_generation"][0]["value"] == 1
    assert res.diagnostics["stale_generation"][0]["max_seen"] == 2
    missing = res.diagnostics["missing_seq"][0]
    assert missing["missing"] == [3]


def test_non_monotonic_t_ns_is_illegal(p4m, fx, tmp_path):
    m = fx.make_manifest()
    rows = [
        fx.make_event("E", "resource.sample", 1, 2000, sample_id="smp-1"),
        fx.make_event("E", "resource.sample", 2, 1000, sample_id="smp-2"),
    ]
    res = p4m.schema.validate_events(m, [_write(tmp_path, rows)])
    assert not res.ok
    assert any(e["code"] == "non_monotonic_t_ns" for e in res.errors)


def test_orphan_event_diagnostic_against_manifest(p4m, fx, tmp_path):
    m = fx.make_manifest(expected_actions=[fx.make_item("short_command", "trg-1")])
    rows = [
        fx.make_event("E", "resource.sample", 1, 1000, sample_id="smp-1", session_id="s01",
                      turn_id="u99", task_id="t99", action_id="act-unknown"),
        fx.make_event("E", "resource.sample", 2, 2000, sample_id="smp-2", session_id=None),
    ]
    res = p4m.schema.validate_events(m, [_write(tmp_path, rows)])
    assert res.ok  # warnings only
    orphan_fields = {(o["field"], o["value"]) for o in res.diagnostics["orphans"]}
    assert ("turn_id", "u99") in orphan_fields
    assert ("task_id", "t99") in orphan_fields
    assert ("action_id", "act-unknown") in orphan_fields
    assert res.diagnostics["unassociated_events"] == 1


def test_duplicate_json_key_and_non_finite_rejected(p4m, fx, tmp_path):
    m = fx.make_manifest()
    base = fx.make_event("E", "resource.sample", 1, 1000, sample_id="smp-1")
    line_dup = json.dumps(base)[:-1] + ', "seq": 2}'
    line_nan = json.dumps(base).replace('"error_ns": 0', '"error_ns": 0')[:-1] + ', "cpu_percent": NaN}'
    text = line_dup + "\n" + line_nan + "\n"
    res = p4m.schema.validate_events(m, [_write(tmp_path, text)])
    codes = {e["code"] for e in res.errors}
    assert "duplicate_json_key" in codes
    assert "invalid_json" in codes or "non_finite_constant" in codes


def test_manifest_validation_rejects_missing_and_unsafe_values(p4m, fx):
    bad = fx.make_manifest()
    del bad["config_digest"]
    errs, _ = p4m.schema.validate_manifest(bad)
    assert any(e["code"] == "manifest_missing_field" for e in errs)
    bad2 = fx.make_manifest()
    bad2["expected_actions"] = [fx.make_item("nope_metric", "trg-1")]
    errs2, _ = p4m.schema.validate_manifest(bad2)
    assert any(e["code"] == "manifest_unknown_metric" for e in errs2)
    bad3 = fx.make_manifest(device={"id": "C:\\Users\\alice"})
    errs3, _ = p4m.schema.validate_manifest(bad3)
    assert any(e["code"] in ("manifest_private_path", "manifest_invalid") for e in errs3)


def test_calibration_overlap_and_intervals(p4m, fx):
    m = fx.make_manifest(calibrations=[
        {"clock_id": "a", "offset_ns": 100, "error_ns": 10, "valid_from_ns": 0, "valid_to_ns": 1000},
        {"clock_id": "a", "offset_ns": 200, "error_ns": 10, "valid_from_ns": 900, "valid_to_ns": 2000},
    ])
    cal, issues = p4m.schema.build_calibration(m)
    assert any(i["code"] == "calibration_overlap" for i in issues)
    # non-overlapping piecewise calibration works
    m2 = fx.make_manifest(calibrations=[
        {"clock_id": "clk", "offset_ns": 1000, "error_ns": 50, "valid_from_ns": 0, "valid_to_ns": 100},
        {"clock_id": "clk", "offset_ns": 2000, "error_ns": 50, "valid_from_ns": 101, "valid_to_ns": 300},
    ])
    cal2, issues2 = p4m.schema.build_calibration(m2)
    assert not issues2
    ev = {"t_ns": 40, "error_ns": 5, "clock_id": "clk"}
    iv = p4m.schema.event_mapped_interval(ev, cal2)
    assert iv.comparable and iv.lo == 1000 + 40 - 55 and iv.hi == 1000 + 40 + 55


def test_clock_error_accumulation_and_not_early(p4m, fx):
    m = fx.make_manifest(calibrations=[
        {"clock_id": "clkA", "offset_ns": 100, "error_ns": 10, "valid_from_ns": 0, "valid_to_ns": 10**6},
        {"clock_id": "clkB", "offset_ns": 200, "error_ns": 20, "valid_from_ns": 0, "valid_to_ns": 10**6},
    ])
    cal, _ = p4m.schema.build_calibration(m)
    e1 = {"t_ns": 1000, "error_ns": 5, "clock_id": "clkA"}
    e2 = {"t_ns": 900, "error_ns": 5, "clock_id": "clkB"}
    # mapped A = [1100-15, 1100+15]; mapped B = [1100-25, 1100+25] -> overlap
    cmp1 = p4m.schema.compare_events(e1, e2, cal)
    assert cmp1["relation"] == "overlap"
    assert cmp1["error_ns"] == 40  # summed error (5+10)+(5+20)
    # strictly earlier only when latest possible of first < earliest of second
    e3 = {"t_ns": 2000, "error_ns": 5, "clock_id": "clkA"}  # mapped [2080, 2110]
    e4 = {"t_ns": 2000, "error_ns": 5, "clock_id": "clkB"}  # mapped [2180, 2230]
    cmp2 = p4m.schema.compare_events(e3, e4, cal)
    assert cmp2["relation"] == "before"
    # equal intervals overlap at boundary -> not strictly earlier
    e5 = {"t_ns": 1000, "error_ns": 10, "clock_id": "host1"}
    e6 = {"t_ns": 1020, "error_ns": 10, "clock_id": "host1"}
    cmp3 = p4m.schema.compare_events(e5, e6, {})
    assert cmp3["relation"] == "overlap"
    e7 = {"t_ns": 1000, "error_ns": 10, "clock_id": "host1"}
    e8 = {"t_ns": 1021, "error_ns": 10, "clock_id": "host1"}
    assert p4m.schema.compare_events(e7, e8, {})["relation"] == "before"
    # null error -> uncomparable
    e9 = {"t_ns": 1000, "error_ns": None, "clock_id": "host1"}
    assert p4m.schema.compare_events(e9, e8, {})["relation"] == "unknown"
    # same clock without calibration uses direct intervals
    e10 = {"t_ns": 5000, "error_ns": 0, "clock_id": "virtual"}
    e11 = {"t_ns": 6000, "error_ns": 0, "clock_id": "virtual"}
    assert p4m.schema.compare_events(e10, e11, {})["relation"] == "before"