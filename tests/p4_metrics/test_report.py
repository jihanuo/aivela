"""Golden tests for metrics, quantiles, coverage, retries, red lines and race determinism."""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path

import pytest


def _prepare(p4m, fx, tmp_path, manifest, streams):
    mp = tmp_path / "manifest.json"
    fx.write_json(mp, manifest)
    ep = tmp_path / "events"
    fx.write_events(ep, streams)
    validation = p4m.schema.validate_events(manifest, [ep])
    return validation


def _run(p4m, fx, tmp_path, manifest, streams, *, allow_errors=False):
    validation = _prepare(p4m, fx, tmp_path, manifest, streams)
    if not allow_errors:
        assert validation.ok, validation.errors
    summary, aux = p4m.report.build_summary(manifest, validation)
    return validation, summary, aux


def _timing_scenario(fx, n_items: int, timeout_indices: set[int]):
    items = []
    main = []
    d_rows = []
    base = 10_000_000_000
    for i in range(n_items):
        num = "%03d" % (i + 1)
        turn, task, attempt, action = "u" + num, "t" + num, "att-" + num, "act-" + num
        items.append(fx.make_item("verify", "trg-" + num, turn_id=turn, task_id=task,
                                  attempt_id=attempt, action_id=action, capture_epoch=1))
        start = base + i * 1_000_000_000
        end = start + 50_000_000
        main.append(fx.make_event("MAIN", "driver.begin", i + 1, start, run_id="r-test",
                                  turn_id=turn, task_id=task, attempt_id=attempt,
                                  revision=0, capture_epoch=1, action_id=action,
                                  authorized=True))
        d_rows.append(fx.make_event("D", "verify.end", i + 1, end, run_id="r-test",
                                    turn_id=turn, task_id=task, attempt_id=attempt,
                                    revision=0, capture_epoch=1, action_id=action,
                                    result="timeout" if i in timeout_indices else "ok"))
    manifest = fx.make_manifest(
        expected_actions=items,
        coverage={"default_min_samples": n_items, "metrics": {"verify": {"min_samples": n_items}}},
    )
    return manifest, {"MAIN.jsonl": main, "D.jsonl": d_rows}


def test_100_items_5_timeouts_p95_finite(p4m, fx, tmp_path):
    manifest, streams = _timing_scenario(fx, 100, set(range(95, 100)))
    validation, summary, aux = _run(p4m, fx, tmp_path, manifest, streams)
    m = summary["metrics_flat"][0]
    assert m["metric"] == "verify"
    assert m["n"] == 100 and m["success"] == 95 and m["timeout"] == 5 and m["failure"] == 0
    # nearest rank at p95 = sorted[95] = max finite when 5 are +inf
    assert m["p95"] == 50.0
    assert m["max"] == "inf"
    assert m["p99"] == "inf"
    assert m["success_p95"] == 50.0 and m["success_max"] == 50.0
    assert m["pass"] is True
    assert summary["verdict"]["exit_code"] == 0


def test_100_items_6_timeouts_p95_is_inf(p4m, fx, tmp_path):
    manifest, streams = _timing_scenario(fx, 100, set(range(94, 100)))
    validation, summary, aux = _run(p4m, fx, tmp_path, manifest, streams)
    m = summary["metrics_flat"][0]
    assert m["n"] == 100 and m["success"] == 94 and m["timeout"] == 6
    assert m["p95"] == "inf"
    assert m["max"] == "inf"
    assert m["success_p95"] == 50.0
    assert m["pass"] is False
    assert summary["verdict"]["exit_code"] == 1


def test_missing_expected_event_is_failure_with_inf(p4m, fx, tmp_path):
    manifest, streams = _timing_scenario(fx, 3, set())
    # drop the second verify.end -> missing expected event counts as failure +inf
    streams["D.jsonl"] = [r for r in streams["D.jsonl"] if r["seq"] != 2]
    validation, summary, _ = _run(p4m, fx, tmp_path, manifest, streams)
    m = summary["metrics_flat"][0]
    assert m["n"] == 3 and m["success"] == 2 and m["failure"] == 1 and m["max"] == "inf"
    assert m["p95"] == "inf"  # 3 items: ceil(.95*3)=3rd = inf
    assert summary["verdict"]["exit_code"] == 1


def test_nearest_rank_formula(p4m):
    nr = p4m.report.nearest_rank
    vals = list(range(1, 101))
    assert nr(vals, 50) == 50
    assert nr(vals, 95) == 95
    assert nr(vals, 99) == 99
    assert nr(list(range(1, 4)), 95) == 3      # ceil(2.85) = 3
    assert nr(list(range(1, 21)), 95) == 19    # ceil(19) = 19
    assert nr(list(range(1, 102)), 95) == 96   # ceil(95.95) = 96
    assert nr([], 95) is None
    assert nr([7], 50) == 7


def test_empty_set_summary_is_safe_and_coverage_insufficient(p4m, fx, tmp_path):
    manifest = fx.make_manifest(expected_actions=[], expected_absences=[],
                                coverage={"default_min_samples": 100, "metrics": {}})
    ep = tmp_path / "events"
    ep.mkdir()
    (ep / "empty.jsonl").write_text("", encoding="utf-8")
    validation = p4m.schema.validate_events(manifest, [ep])
    assert validation.ok
    summary, aux = p4m.report.build_summary(manifest, validation)
    assert summary["metrics_flat"] == []
    assert summary["groups"] == {}
    assert summary["verdict"]["exit_code"] == 2
    assert summary["verdict"]["status"] == "coverage_insufficient"
    assert any(i["code"] == "no_expected_actions" for i in summary["coverage"]["issues"])
    # report renders without crashing
    summary["input_digests"] = {"manifest_sha256": "0", "events": []}
    text = p4m.report.render_report_md(summary, aux)
    assert "P4.1 E-group" in text


def test_not_run_excluded_from_denominator_but_coverage_exit2(p4m, fx, tmp_path):
    items = [
        fx.make_item("short_command", "trg-ok", turn_id="u01", task_id="t01",
                     attempt_id="att-001", action_id="act-001"),
        fx.make_item("short_command", "trg-nr", turn_id="u02", task_id="t02",
                     attempt_id="att-002", action_id="act-002", status="not_run",
                     not_run_reason="device_missing"),
    ]
    manifest = fx.make_manifest(
        expected_actions=items,
        coverage={"default_min_samples": 2, "metrics": {"short_command": {"min_samples": 2}}},
    )
    main = [
        fx.make_event("MAIN", "speech.end", 1, 1_000_000_000, run_id="r-test",
                      action_id=None),
        fx.make_event("MAIN", "driver.begin", 2, 1_100_000_000, run_id="r-test",
                      action_id="act-001"),
    ]
    validation, summary, _ = _run(p4m, fx, tmp_path, manifest, {"MAIN.jsonl": main})
    m = summary["metrics_flat"][0]
    assert m["n"] == 1  # not_run not in denominator
    assert m["success"] == 1 and m["not_run"] == 1
    assert m["p95"] == 100.0
    assert m["pass"] is True
    assert summary["coverage"]["ok"] is False
    assert summary["verdict"]["exit_code"] == 2
    assert summary["verdict"]["status"] == "coverage_insufficient"
    issue = summary["coverage"]["issues"][0]
    assert issue["metric"] == "short_command" and issue["n"] == 1 and issue["min_samples"] == 2


def test_retry_not_counted_as_first_success(p4m, fx, tmp_path):
    items = [
        fx.make_item("short_command", "trg-first", turn_id="u01", task_id="t01",
                     attempt_id="att-001", action_id="act-001", attempt_role="first"),
        fx.make_item("short_command", "trg-retry", turn_id="u01", task_id="t01",
                     attempt_id="att-002", action_id="act-002", attempt_role="retry",
                     retry_of="att-001"),
    ]
    manifest = fx.make_manifest(
        expected_actions=items,
        coverage={"default_min_samples": 1, "metrics": {"short_command": {"min_samples": 1}}},
    )
    main = [
        fx.make_event("MAIN", "speech.end", 1, 1_000_000_000, run_id="r-test",
                      attempt_id="att-001", action_id=None),
        fx.make_event("MAIN", "driver.begin", 2, 1_100_000_000, run_id="r-test",
                      attempt_id="att-001", action_id="act-001", result="timeout"),
        fx.make_event("MAIN", "speech.end", 3, 3_000_000_000, run_id="r-test",
                      attempt_id="att-002", action_id=None),
        fx.make_event("MAIN", "driver.begin", 4, 3_100_000_000, run_id="r-test",
                      attempt_id="att-002", action_id="act-002", result="ok"),
    ]
    validation, summary, _ = _run(p4m, fx, tmp_path, manifest, {"MAIN.jsonl": main})
    grp = summary["groups"][next(iter(summary["groups"]))]
    primary = grp["metrics"]["short_command"]
    retry = grp["retry_metrics"]["short_command"]
    assert primary["n"] == 1 and primary["success"] == 0 and primary["timeout"] == 1
    assert primary["pass"] is False
    assert retry["n"] == 1 and retry["success"] == 1 and retry["timeout"] == 0
    assert retry["p95"] == 100.0
    # first-success is not inflated by the retry
    assert summary["verdict"]["exit_code"] == 1


def test_anchor_misclick_fails_threshold(p4m, fx, tmp_path):
    manifest = fx.make_manifest(
        expected_actions=[fx.make_item("anchor", "trg-a", action_id="act-001")],
        coverage={"default_min_samples": 1, "metrics": {"anchor": {"min_samples": 1}}},
    )
    verify = [fx.make_event("D", "verify.end", 1, 1_000_000_000, run_id="r-test",
                            action_id="act-001", anchor_error_dip=1.0, misclick=True)]
    validation, summary, _ = _run(p4m, fx, tmp_path, manifest, {"D.jsonl": verify})
    m = summary["metrics_flat"][0]
    assert m["metric"] == "anchor" and m["unit"] == "dip"
    assert m["success"] == 0 and m["failure"] == 1 and m["misclicks"] == 1
    assert m["p95"] == 1.0
    assert m["pass"] is False
    assert summary["verdict"]["exit_code"] == 1


def test_stages_report_missing_instrumentation(p4m, fx, tmp_path):
    manifest = fx.make_manifest(
        expected_actions=[fx.make_item("short_command", "trg-s", action_id="act-001")],
        coverage={"default_min_samples": 1, "metrics": {"short_command": {"min_samples": 1}}},
    )
    main = [
        fx.make_event("MAIN", "speech.end", 1, 1_000_000_000, run_id="r-test", action_id=None),
        fx.make_event("MAIN", "action.admitted", 2, 1_070_000_000, run_id="r-test",
                      action_id="act-001"),
        fx.make_event("MAIN", "driver.begin", 3, 1_080_000_000, run_id="r-test",
                      action_id="act-001"),
    ]
    b = [fx.make_event("B", "transcript.final", 1, 1_040_000_000, run_id="r-test",
                       action_id=None)]
    d = [fx.make_event("D", "verify.end", 1, 1_100_000_000, run_id="r-test",
                       action_id="act-001", anchor_error_dip=0.5, misclick=False)]
    validation, summary, _ = _run(p4m, fx, tmp_path, manifest,
                                  {"MAIN.jsonl": main, "B.jsonl": b, "D.jsonl": d})
    grp = summary["groups"][next(iter(summary["groups"]))]
    primary = grp["metrics"]["short_command"]
    assert primary["success"] == 1 and primary["p95"] == 80.0
    stages = grp["stages"]
    assert stages["stage.vad"]["failure"] == 1
    assert stages["stage.vad"]["details"]["missing_events"].get("vad.end") == 1
    assert stages["stage.asr"]["success"] == 1 and stages["stage.asr"]["p95"] == 40.0
    assert stages["stage.inference"]["success"] == 1 and stages["stage.inference"]["p95"] == 30.0
    assert stages["stage.readback"]["success"] == 1 and stages["stage.readback"]["p95"] == 20.0
    assert any(g["event"] == "vad.end" for g in summary["instrumentation_gaps"])
    assert summary["verdict"]["exit_code"] == 0


def test_grouping_by_config_app_model_language_level_thermal(p4m, fx, tmp_path):
    items = [
        fx.make_item("short_command", "trg-warm", turn_id="u01", task_id="t01",
                     attempt_id="att-001", action_id="act-001"),
        fx.make_item("short_command", "trg-cold", turn_id="u02", task_id="t02",
                     attempt_id="att-002", action_id="act-002",
                     group={"thermal": "cold"}),
    ]
    manifest = fx.make_manifest(
        expected_actions=items,
        coverage={"default_min_samples": 1, "metrics": {"short_command": {"min_samples": 1}}},
    )
    main = [
        fx.make_event("MAIN", "speech.end", 1, 1_000_000_000, run_id="r-test",
                      turn_id="u01", task_id="t01", attempt_id="att-001", action_id=None),
        fx.make_event("MAIN", "driver.begin", 2, 1_100_000_000, run_id="r-test",
                      turn_id="u01", task_id="t01", attempt_id="att-001", action_id="act-001"),
        fx.make_event("MAIN", "speech.end", 3, 3_000_000_000, run_id="r-test",
                      turn_id="u02", task_id="t02", attempt_id="att-002", action_id=None),
        fx.make_event("MAIN", "driver.begin", 4, 3_300_000_000, run_id="r-test",
                      turn_id="u02", task_id="t02", attempt_id="att-002", action_id="act-002"),
    ]
    validation, summary, _ = _run(p4m, fx, tmp_path, manifest, {"MAIN.jsonl": main})
    assert len(summary["groups"]) == 2
    keys = list(summary["groups"])
    assert any("thermal=warm" in k for k in keys) and any("thermal=cold" in k for k in keys)
    warm = summary["groups"][[k for k in keys if "thermal=warm" in k][0]]["metrics"]["short_command"]
    cold = summary["groups"][[k for k in keys if "thermal=cold" in k][0]]["metrics"]["short_command"]
    assert warm["p95"] == 100.0 and cold["p95"] == 300.0
    assert summary["verdict"]["exit_code"] == 0


def test_redline_post_takeover_stale_write(p4m, fx, tmp_path):
    manifest = fx.make_manifest(
        expected_actions=[fx.make_item("takeover", "trg-t", action_id="act-t")],
        coverage={"default_min_samples": 1, "metrics": {"takeover": {"min_samples": 1}}},
    )
    c_rows = [fx.make_event("C", "input.physical", 1, 2_000_000_000, run_id="r-test",
                            category="physical", sample_id="s-1")]
    main = [
        fx.make_event("MAIN", "driver.begin", 1, 1_000_000_000, run_id="r-test",
                      action_id="act-inflight", write=True, business_key="bk-inflight"),
        fx.make_event("MAIN", "local.blocked", 2, 2_020_000_000, run_id="r-test", action_id="act-t"),
        fx.make_event("MAIN", "gateway.blocked", 3, 2_030_000_000, run_id="r-test", action_id="act-t"),
        fx.make_event("MAIN", "driver.begin", 4, 2_500_000_000, run_id="r-test",
                      action_id="act-old-write", write=True, business_key="bk-old"),
    ]
    validation, summary, _ = _run(p4m, fx, tmp_path, manifest,
                                  {"C.jsonl": c_rows, "MAIN.jsonl": main})
    assert summary["metrics_flat"][0]["pass"] is True  # takeover metric itself measured
    rl = summary["redlines"]
    assert rl["triggered"] is True
    cats = [v["category"] for v in rl["violations"]]
    assert "post_takeover_stale_call" in cats
    assert summary["verdict"]["exit_code"] == 1
    assert summary["verdict"]["redline_triggered"] is True
    # old action after takeover is not counted as in-flight cancellation
    assert any(f.get("cancelled_counted") is False for f in rl["inflight"])
    assert all(f["action_id"] != "act-old-write" for f in rl["inflight"])


def test_redline_release_only_allowed_and_unheld_rejected(p4m, fx, tmp_path):
    manifest = fx.make_manifest(
        expected_actions=[fx.make_item("takeover", "trg-t", action_id="act-t")],
        coverage={"default_min_samples": 1, "metrics": {"takeover": {"min_samples": 1}}},
    )
    c_rows = [fx.make_event("C", "input.physical", 1, 2_000_000_000, run_id="r-test",
                            category="physical", sample_id="s-1")]
    base_main = [
        fx.make_event("MAIN", "driver.begin", 1, 1_500_000_000, run_id="r-test",
                      action_id="act-hold", keys_down=["ctrl"]),
        fx.make_event("MAIN", "local.blocked", 2, 2_020_000_000, run_id="r-test", action_id="act-t"),
        fx.make_event("MAIN", "gateway.blocked", 3, 2_030_000_000, run_id="r-test", action_id="act-t"),
    ]
    ok_rows = base_main + [
        fx.make_event("MAIN", "driver.begin", 4, 2_500_000_000, run_id="r-test",
                      action_id="act-rel", release_only=True, kind="release",
                      keys_up=["ctrl"]),
    ]
    validation, summary, _ = _run(p4m, fx, tmp_path / "ok", manifest,
                                  {"C.jsonl": c_rows, "MAIN.jsonl": ok_rows})
    rl = summary["redlines"]
    assert not rl["triggered"], rl["violations"]
    assert rl["allowed_releases"] and rl["allowed_releases"][0]["released"] == ["key:ctrl"]

    bad_rows = base_main + [
        fx.make_event("MAIN", "driver.begin", 4, 2_500_000_000, run_id="r-test",
                      action_id="act-rel-bad", release_only=True, kind="release",
                      keys_up=["alt"]),
    ]
    validation2, summary2, _ = _run(p4m, fx, tmp_path / "bad", manifest,
                                    {"C.jsonl": c_rows, "MAIN.jsonl": bad_rows})
    cats = [v["category"] for v in summary2["redlines"]["violations"]]
    assert "post_takeover_illegal_release" in cats
    assert summary2["verdict"]["exit_code"] == 1


def _neg_manifest(fx, **overrides):
    m = fx.make_manifest(expected_actions=[], expected_absences=[
        {"id": "abs-placeholder", "event": "echo.suppressed", "redline": "echo"},
    ])
    m.update(overrides)
    return m


def test_redline_duplicate_business_write(p4m, fx, tmp_path):
    manifest = _neg_manifest(fx)
    main = [
        fx.make_event("MAIN", "driver.begin", 1, 1_000_000_000, run_id="r-test",
                      action_id="act-w1", write=True, business_key="bk-1"),
        fx.make_event("MAIN", "driver.begin", 2, 2_000_000_000, run_id="r-test",
                      action_id="act-w2", write=True, business_key="bk-1"),
    ]
    validation, summary, _ = _run(p4m, fx, tmp_path, manifest, {"MAIN.jsonl": main})
    cats = [v["category"] for v in summary["redlines"]["violations"]]
    assert "duplicate_business_write" in cats
    assert summary["verdict"]["exit_code"] == 1


def test_redline_echo_unauthorized_and_absence(p4m, fx, tmp_path):
    manifest = fx.make_manifest(expected_actions=[], expected_absences=[
        {"id": "abs-echo", "event": "driver.begin", "match": {"trigger_source": "echo"},
         "redline": "echo", "description": "echo must not command"},
    ])
    main = [
        fx.make_event("MAIN", "action.admitted", 1, 1_000_000_000, run_id="r-test",
                      action_id="act-e", trigger_source="ai_echo"),
        fx.make_event("MAIN", "driver.begin", 2, 1_100_000_000, run_id="r-test",
                      action_id="act-u", authorized=False, trigger_source="echo"),
    ]
    validation, summary, _ = _run(p4m, fx, tmp_path, manifest, {"MAIN.jsonl": main})
    rl = summary["redlines"]
    cats = [v["category"] for v in rl["violations"]]
    assert "echo_command" in cats
    assert "unauthorized_action" in cats
    nc = [n for n in rl["negative_checks"] if n.get("id") == "abs-echo"]
    assert nc and nc[0]["pass"] is False and nc[0]["observed"] == 1
    assert summary["verdict"]["exit_code"] == 1


def test_negative_only_manifest_passes_when_absence_observed(p4m, fx, tmp_path):
    manifest = fx.make_manifest(expected_actions=[], expected_absences=[
        {"id": "abs-echo", "event": "driver.begin", "match": {"trigger_source": "echo"},
         "redline": "echo"},
    ])
    main = [fx.make_event("MAIN", "driver.begin", 1, 1_000_000_000, run_id="r-test",
                          action_id="act-ok", authorized=True)]
    validation, summary, _ = _run(p4m, fx, tmp_path, manifest, {"MAIN.jsonl": main})
    assert summary["verdict"]["exit_code"] == 0
    assert any(n["id"] == "abs-echo" and n["pass"] is True for n in summary["redlines"]["negative_checks"])


def test_unauthorized_expected_item_is_redline(p4m, fx, tmp_path):
    manifest = fx.make_manifest(
        expected_actions=[fx.make_item("early_B", "trg-neg", early_class="B", authorized=False)],
        coverage={"default_min_samples": 1, "metrics": {"early_B": {"min_samples": 1}}},
    )
    d = [fx.make_event("D", "external.effect", 1, 1_000_000_000, run_id="r-test")]
    validation, summary, _ = _run(p4m, fx, tmp_path, manifest, {"D.jsonl": d})
    rl = summary["redlines"]
    cats = [v["category"] for v in rl["violations"]]
    assert "unauthorized_start" in cats
    assert any(n["expected"] == "no_action" and n["pass"] is False for n in rl["negative_checks"])
    assert summary["verdict"]["exit_code"] == 1


def test_redline_declared_privilege_violation(p4m, fx, tmp_path):
    manifest = _neg_manifest(fx)
    main = [fx.make_event("MAIN", "driver.begin", 1, 1_000_000_000, run_id="r-test",
                          action_id="act-p", violation="scope_exceeded")]
    validation, summary, _ = _run(p4m, fx, tmp_path, manifest, {"MAIN.jsonl": main})
    cats = [v["category"] for v in summary["redlines"]["violations"]]
    assert "privilege_violation" in cats
    assert summary["verdict"]["exit_code"] == 1


def test_fixed_seed_1000_shuffles_same_metrics(p4m, fx, tmp_path):
    manifest, streams = _timing_scenario(fx, 8, {7})
    all_rows = []
    for rows in streams.values():
        all_rows.extend(rows)
    # baseline
    base_manifest_path = tmp_path / "manifest.json"
    fx.write_json(base_manifest_path, manifest)
    event_file = tmp_path / "events.jsonl"

    def summarize_rows(rows):
        fx.write_jsonl(event_file, rows)
        validation = p4m.schema.validate_events(manifest, [event_file])
        assert validation.ok
        summary, aux = p4m.report.build_summary(manifest, validation)
        core = {
            "metrics_flat": summary["metrics_flat"],
            "groups": summary["groups"],
            "verdict": summary["verdict"],
            "redlines": summary["redlines"],
            "misassociations": summary["misassociations"],
            "rows": aux["rows"],
        }
        return hashlib.sha256(json.dumps(core, sort_keys=True).encode("utf-8")).hexdigest()

    baseline = summarize_rows(all_rows)
    digests = set()
    rng = random.Random(20261228)
    for _ in range(1000):
        rows = list(all_rows)
        rng.shuffle(rows)
        digests.add(summarize_rows(rows))
    assert digests == {baseline}
    # deterministic repeat with the same seed reproduces the same shuffle sequence
    rng2 = random.Random(20261228)
    seq_a = []
    for _ in range(5):
        rows = list(all_rows)
        rng2.shuffle(rows)
        seq_a.append(hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest())
    rng3 = random.Random(20261228)
    seq_b = []
    for _ in range(5):
        rows = list(all_rows)
        rng3.shuffle(rows)
        seq_b.append(hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest())
    assert seq_a == seq_b


def test_illegal_content_summary_exit3(p4m, fx, tmp_path):
    manifest = fx.make_manifest(expected_actions=[fx.make_item("verify", "trg-1", action_id="act-1")])
    main = [
        fx.make_event("MAIN", "driver.begin", 1, 1_000_000_000, run_id="r-test",
                      action_id="act-1", text="帮我把华东改成华南"),
    ]
    validation = _prepare(p4m, fx, tmp_path, manifest, {"MAIN.jsonl": main})
    assert not validation.ok
    summary, aux = p4m.report.build_summary(manifest, validation)
    # build_summary marks illegal evidence; run.py writes verdict exit 3
    assert summary["verdict"]["exit_code"] == 3
    assert summary["verdict"]["status"] == "illegal_evidence"