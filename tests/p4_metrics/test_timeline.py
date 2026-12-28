"""Golden tests for correlation, version maps and timing intervals."""

from __future__ import annotations

import json
from pathlib import Path

import pytest


def _run(p4m, fx, tmp_path, manifest, streams):
    mp = tmp_path / "manifest.json"
    fx.write_json(mp, manifest)
    ep = tmp_path / "events"
    fx.write_events(ep, streams)
    # in-process pipeline
    validation = p4m.schema.validate_events(manifest, [ep])
    assert validation.ok, validation.errors
    summary, aux = p4m.report.build_summary(manifest, validation)
    return validation, summary, aux


def test_revision_map_prevents_old_preview_attribution(p4m, fx, tmp_path):
    manifest = fx.make_manifest(
        expected_actions=[fx.make_item("early_A", "trg-new", turn_id="u02", attempt_id="att-002",
                                       revision=1, action_id="act-new", early_class="A")],
        revision_map=[{"task_id": "t01", "from_revision": 0, "to_revision": 1,
                       "superseded_action_ids": ["act-old"], "new_action_ids": ["act-new"]}],
        coverage={"default_min_samples": 1, "metrics": {"early_A": {"min_samples": 1}}},
    )
    old_preview = fx.make_event("MAIN", "preview.presented", 1, 1_000_000_000,
                                run_id="r-test", session_id="s01", turn_id="u01", task_id="t01",
                                attempt_id="att-001", revision=0, action_id="act-old",
                                capture_epoch=1, valid=True)
    speech = fx.make_event("MAIN", "speech.end", 2, 2_000_000_000,
                           run_id="r-test", session_id="s01", turn_id="u02", task_id="t01",
                           attempt_id="att-002", revision=1, capture_epoch=1)
    validation, summary, aux = _run(p4m, fx, tmp_path, manifest, {"MAIN.jsonl": [old_preview, speech]})
    # old preview is reported as a near-miss association, never attributed to the new task
    assert summary["misassociations"], "old preview should be identified as potential misassociation"
    m = summary["misassociations"][0]
    assert m["event"]["action_id"] == "act-old" and m["event"]["revision"] == 0
    assert m["expected"]["revision"] == 1 and m["expected"]["action_id"] == "act-new"
    metric = summary["metrics_flat"][0]
    assert metric["metric"] == "early_A"
    assert metric["success"] == 0 and metric["failure"] == 1 and metric["n"] == 1
    assert metric["timing_uncertain"] == 0
    assert summary["verdict"]["exit_code"] == 1  # missing expected early preview -> failure


def test_new_revision_event_is_attributed_and_old_ignored(p4m, fx, tmp_path):
    manifest = fx.make_manifest(
        expected_actions=[fx.make_item("early_A", "trg-new", turn_id="u02", attempt_id="att-002",
                                       revision=1, action_id="act-new", early_class="A")],
        revision_map=[{"task_id": "t01", "from_revision": 0, "to_revision": 1,
                       "superseded_action_ids": ["act-old"], "new_action_ids": ["act-new"]}],
        coverage={"default_min_samples": 1, "metrics": {"early_A": {"min_samples": 1}}},
    )
    old_preview = fx.make_event("MAIN", "preview.presented", 1, 1_000_000_000,
                                run_id="r-test", session_id="s01", turn_id="u01", task_id="t01",
                                attempt_id="att-001", revision=0, action_id="act-old",
                                capture_epoch=1, valid=True)
    new_preview = fx.make_event("MAIN", "preview.presented", 2, 1_500_000_000,
                                run_id="r-test", session_id="s01", turn_id="u02", task_id="t01",
                                attempt_id="att-002", revision=1, action_id="act-new",
                                capture_epoch=1, valid=True)
    speech = fx.make_event("MAIN", "speech.end", 3, 2_000_000_000,
                           run_id="r-test", session_id="s01", turn_id="u02", task_id="t01",
                           attempt_id="att-002", revision=1, capture_epoch=1)
    validation, summary, aux = _run(p4m, fx, tmp_path, manifest, {"MAIN.jsonl": [old_preview, new_preview, speech]})
    metric = summary["metrics_flat"][0]
    assert metric["success"] == 1 and metric["failure"] == 0 and metric["n"] == 1
    assert metric["pass"] is True
    # old event still flagged diagnostically as an old-generation near miss
    assert any(m["event"]["action_id"] == "act-old" for m in summary["misassociations"])


def test_clock_overlap_is_timing_uncertain_not_early(p4m, fx, tmp_path):
    manifest = fx.make_manifest(
        expected_actions=[fx.make_item("early_A", "trg-1", early_class="A")],
        coverage={"default_min_samples": 1, "metrics": {"early_A": {"min_samples": 1}}},
    )
    speech = fx.make_event("MAIN", "speech.end", 1, 1_900_000_000,
                           run_id="r-test", error_ns=100_000_000)
    preview = fx.make_event("MAIN", "preview.presented", 2, 2_000_000_000,
                            run_id="r-test", valid=True, error_ns=100_000_000)
    validation, summary, aux = _run(p4m, fx, tmp_path, manifest, {"MAIN.jsonl": [preview, speech]})
    metric = summary["metrics_flat"][0]
    assert metric["timing_uncertain"] == 1
    assert metric["success"] == 0 and metric["n"] == 1
    assert metric["pass"] is False
    # overlap is not counted as early; verdict fails (threshold), not coverage (min 1)
    assert summary["verdict"]["exit_code"] == 1


def test_strictly_earlier_requires_latest_before_earliest(p4m, fx, tmp_path):
    manifest = fx.make_manifest(
        expected_actions=[fx.make_item("early_A", "trg-1", early_class="A")],
        coverage={"default_min_samples": 1, "metrics": {"early_A": {"min_samples": 1}}},
    )
    # preview latest = 2.0+0.1=2.1 > speech earliest = 2.2-0.1=2.1? boundary not strict -> overlap
    preview = fx.make_event("MAIN", "preview.presented", 1, 2_000_000_000,
                            run_id="r-test", valid=True, error_ns=100_000_000)
    speech1 = fx.make_event("MAIN", "speech.end", 2, 2_200_000_000,
                            run_id="r-test", error_ns=100_000_000)
    validation, summary, _ = _run(p4m, fx, tmp_path, manifest, {"MAIN.jsonl": [preview, speech1]})
    assert summary["metrics_flat"][0]["timing_uncertain"] == 1
    # with clear gap preview hi=2.1 < speech lo=2.199 -> strictly early
    speech2 = fx.make_event("MAIN", "speech.end", 2, 2_300_000_000,
                            run_id="r-test", error_ns=100_000_000)
    preview2 = fx.make_event("MAIN", "preview.presented", 1, 2_000_000_000,
                             run_id="r-test", valid=True, error_ns=100_000_000)
    tmp2 = tmp_path / "second"
    validation2, summary2, _ = _run(p4m, fx, tmp2, manifest,
                                    {"MAIN.jsonl": [preview2, speech2]})
    metric2 = summary2["metrics_flat"][0]
    assert metric2["success"] == 1 and metric2["timing_uncertain"] == 0
    # lead_ns = second.center - first.center = (2.3e9 - 2.0e9) = 300ms
    assert metric2["p95"] == 300.0


def test_max_end_role_local_and_gateway_blocked(p4m, fx, tmp_path):
    manifest = fx.make_manifest(
        expected_actions=[fx.make_item("takeover", "trg-t", action_id="act-t")],
        coverage={"default_min_samples": 1, "metrics": {"takeover": {"min_samples": 1}}},
    )
    rows = [
        fx.make_event("C", "input.physical", 1, 1_000_000_000, run_id="r-test",
                      action_id=None, category="physical", sample_id="s-1"),
        fx.make_event("MAIN", "local.blocked", 1, 1_030_000_000, run_id="r-test", action_id="act-t"),
        fx.make_event("MAIN", "gateway.blocked", 2, 1_050_000_000, run_id="r-test", action_id="act-t"),
    ]
    validation, summary, _ = _run(p4m, fx, tmp_path, manifest,
                                  {"C.jsonl": [rows[0]], "MAIN.jsonl": rows[1:]})
    metric = summary["metrics_flat"][0]
    assert metric["success"] == 1 and metric["p95"] == 50.0
    # gateway.blocked missing -> missing expected event is a failure with inf, not silently ignored
    manifest2 = fx.make_manifest(
        expected_actions=[fx.make_item("takeover", "trg-t2", action_id="act-t")],
        coverage={"default_min_samples": 1, "metrics": {"takeover": {"min_samples": 1}}},
    )
    tmp2 = tmp_path / "two"
    validation2, summary2, _ = _run(p4m, fx, tmp2, manifest2,
                                    {"C.jsonl": [rows[0]], "MAIN.jsonl": [rows[1]]})
    metric2 = summary2["metrics_flat"][0]
    assert metric2["failure"] == 1 and metric2["p95"] == "inf" and metric2["max"] == "inf"


def test_inflight_and_allowed_release(p4m, fx, tmp_path):
    manifest = fx.make_manifest(
        expected_actions=[fx.make_item("takeover", "trg-t", action_id="act-t")],
        coverage={"default_min_samples": 1, "metrics": {"takeover": {"min_samples": 1}}},
    )
    # AI dispatches a write before takeover; user takes over; dispatch completes after;
    # then AI releases only a key it held (allowed) and does not issue new actions.
    events_main = [
        fx.make_event("MAIN", "driver.begin", 1, 1_000_000_000, run_id="r-test",
                      action_id="act-inflight", write=True, business_key="bk-1",
                      keys_down=["ctrl"]),
        fx.make_event("MAIN", "local.blocked", 2, 2_020_000_000, run_id="r-test", action_id="act-t"),
        fx.make_event("MAIN", "gateway.blocked", 3, 2_030_000_000, run_id="r-test", action_id="act-t"),
        fx.make_event("MAIN", "driver.begin", 4, 2_500_000_000, run_id="r-test",
                      action_id="act-release", release_only=True, kind="release",
                      keys_up=["ctrl"]),
    ]
    events_c = [fx.make_event("C", "input.physical", 1, 2_000_000_000, run_id="r-test",
                              category="physical", sample_id="s-1")]
    validation, summary, _ = _run(p4m, fx, tmp_path, manifest,
                                  {"C.jsonl": events_c, "MAIN.jsonl": events_main})
    rl = summary["redlines"]
    assert not rl["triggered"], rl["violations"]
    # takeover timing: input.physical 2.0, local 2.0, gateway 2.1 -> max 2.1 -> 100ms > 100? equals 100, pass
    assert rl["inflight"], "dispatched action should be listed as in-flight evidence"
    inf = rl["inflight"][0]
    assert inf["action_id"] == "act-inflight"
    assert inf["cancelled_counted"] is False


def test_inflight_submitted_before_and_completed_after(p4m, fx, tmp_path):
    manifest = fx.make_manifest(
        expected_actions=[fx.make_item("takeover", "trg-t", action_id="act-t")],
        coverage={"default_min_samples": 1, "metrics": {"takeover": {"min_samples": 1}}},
    )
    main_rows = [
        fx.make_event("MAIN", "driver.begin", 1, 1_000_000_000, run_id="r-test",
                      action_id="act-ip", turn_id="u01", task_id="t01", revision=0),
        fx.make_event("MAIN", "local.blocked", 2, 2_000_000_000, run_id="r-test",
                      action_id="act-t", turn_id="u01", task_id="t01", revision=0),
        fx.make_event("MAIN", "gateway.blocked", 3, 2_010_000_000, run_id="r-test",
                      action_id="act-t", turn_id="u01", task_id="t01", revision=0),
    ]
    d_rows = [fx.make_event("D", "verify.end", 1, 2_500_000_000, run_id="r-test",
                            action_id="act-ip", turn_id="u01", task_id="t01", revision=0)]
    c_rows = [fx.make_event("C", "input.physical", 1, 2_000_000_000, run_id="r-test",
                            category="physical", sample_id="s-1", turn_id="u01", task_id="t01",
                            revision=0)]
    validation, summary, _ = _run(p4m, fx, tmp_path, manifest,
                                  {"C.jsonl": c_rows, "MAIN.jsonl": main_rows, "D.jsonl": d_rows})
    rl = summary["redlines"]
    assert not rl["triggered"]
    assert rl["inflight"]
    inf = rl["inflight"][0]
    assert inf["submitted"]["key"][2] == 1
    assert inf["verification"]["key"][2] == 1
    assert inf["verification_after_takeover"] is True
    assert inf["cancelled_counted"] is False