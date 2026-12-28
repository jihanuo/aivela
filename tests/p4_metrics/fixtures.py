"""Shared builders for E-group golden tests (no product modules, no network).

Helper module loaded by ``conftest.py`` via importlib without touching sys.path.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

REQUIRED_DEFAULTS = {
    "run_id": "r-test",
    "session_id": "s01",
    "turn_id": "u01",
    "task_id": "t01",
    "attempt_id": "att-001",
    "revision": 0,
    "capture_epoch": 1,
    "display_epoch": None,
    "clock_id": "host1",
    "error_ns": 0,
    "level": "L1",
    "source": "synthetic",
    "result": "ok",
}


def make_event(producer: str, event: str, seq: int, t_ns: int, **overrides: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "schema": "p4.1",
        "producer": producer,
        "event": event,
        "seq": seq,
        "t_ns": t_ns,
    }
    for k, v in REQUIRED_DEFAULTS.items():
        d[k] = copy.deepcopy(v)
    d.update(overrides)
    return d


def make_item(metric: str, trigger_id: str, **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "trigger_id": trigger_id,
        "metric": metric,
        "session_id": "s01",
        "turn_id": "u01",
        "task_id": "t01",
        "attempt_id": "att-001",
        "revision": 0,
        "capture_epoch": 1,
        "display_epoch": None,
        "status": "expected",
        "attempt_role": "first",
        "authorized": True,
        "risk": "low",
        "write": False,
        "timeout_ns": 2000000000,
        "early_class": None,
    }
    base.update(overrides)
    return base


def make_manifest(**overrides: Any) -> dict[str, Any]:
    m: dict[str, Any] = {
        "schema": "aivela.p4-metrics-manifest/1",
        "run_id": "r-test",
        "case_id": "case-test",
        "config_digest": "sha256:" + "0" * 64,
        "evidence_level": "L1",
        "device": {"id": "dev-anon-01", "kind": "virtual", "dpi": 96},
        "speaker": {"id": "spk-anon-01"},
        "thermal": "warm",
        "language": "zh-CN",
        "model": "Qwen2.5-0.5B-Instruct",
        "app": "Excel",
        "expected_actions": [],
        "revision_map": [],
        "calibrations": [
            {"clock_id": "host1", "offset_ns": 0, "error_ns": 0,
             "valid_from_ns": 0, "valid_to_ns": 10**18},
        ],
        "warmup_ns": 600_000_000_000,
        "coverage": {"default_min_samples": 100, "metrics": {}},
        "monitor": {
            "processes": [{"pid": 12345, "create_time_ns": 1700000000000000000, "role": "app"}],
            "clock_id": "hostmono", "clock_error_ns": 0,
        },
        "expected_absences": [],
    }
    m.update(overrides)
    return m


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows),
                    encoding="utf-8")


def write_events(directory: Path, streams: dict[str, list[dict[str, Any]]]) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, rows in streams.items():
        p = directory / (name if name.endswith(".jsonl") else name + ".jsonl")
        write_jsonl(p, rows)
        paths.append(p)
    return paths


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _turn_env(turn: str, task: str, attempt: str, action_id: str, revision: int = 0) -> dict[str, Any]:
    return {
        "session_id": "s01", "turn_id": turn, "task_id": task, "attempt_id": attempt,
        "revision": revision, "capture_epoch": 1, "display_epoch": None,
        "action_id": action_id,
    }


def build_chain() -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    """Synthetic L1 golden covering the full plan 11.1 event chain and all metric rows."""
    run = "chain-fixture-01"
    main: list[dict[str, Any]] = []
    b: list[dict[str, Any]] = []
    a: list[dict[str, Any]] = []
    c: list[dict[str, Any]] = []
    d: list[dict[str, Any]] = []
    e: list[dict[str, Any]] = []

    u01 = _turn_env("u01", "t01", "att-001", "act-u01")
    u02 = _turn_env("u02", "t02", "att-002", "act-u02")
    u03 = _turn_env("u03", "t03", "att-003", "act-u03")
    u04 = _turn_env("u04", "t04", "att-004", "act-u04")
    u05 = _turn_env("u05", "t05", "att-005", "act-u05")

    def m(seq: int, name: str, t_ns: int, env: dict[str, Any], **extra: Any) -> None:
        main.append(make_event("MAIN", name, seq, t_ns, run_id=run, **env, **extra))

    main_rows: list[tuple[int, str, int, dict[str, Any], dict[str, Any]]] = []

    def add(name: str, t_ns: int, env: dict[str, Any], extra: dict[str, Any] | None = None) -> None:
        main_rows.append((t_ns, name, 0, env, extra or {}))

    # Turn u01: wake/first-word/early-A/verify/anchor/chain
    add("hotkey.begin", 1_000_000_000, u01)
    add("audio.onset", 1_050_000_000, u01)
    add("ui.first_frame", 1_060_000_000, u01)
    add("volume.indicator", 1_100_000_000, u01)
    add("word.rendered", 1_200_000_000, u01, {"valid": True})
    add("prefix.stable", 1_300_000_000, u01)
    add("target.resolved", 1_350_000_000, u01)
    add("frame.ready", 1_400_000_000, u01)
    add("preview.presented", 1_500_000_000, u01, {"valid": True})
    add("frame.sent", 1_520_000_000, u01)
    add("cursor.presented", 1_560_000_000, u01)
    add("model.event", 1_600_000_000, u01)
    add("clause.confirmed", 1_700_000_000, u01)
    add("action.admitted", 1_750_000_000, u01, {"authorized": True, "write": False})
    add("driver.begin", 1_800_000_000, u01, {"authorized": True, "write": False})
    add("speech.end", 2_000_000_000, u01)
    add("revision.accepted", 2_150_000_000, u01)
    add("new_target.presented", 2_300_000_000, u01)

    # Turn u02: early-B (external.effect before speech.end)
    add("clause.confirmed", 2_700_000_000, u02)
    add("action.admitted", 2_750_000_000, u02, {"authorized": True, "write": False})
    add("driver.begin", 2_800_000_000, u02, {"authorized": True, "write": False})
    add("speech.end", 3_000_000_000, u02)
    add("revision.accepted", 3_100_000_000, u02)
    add("new_target.presented", 3_200_000_000, u02)

    # Turn u03: short command + stages
    add("vad.end", 3_420_000_000, u03)
    add("speech.end", 3_500_000_000, u03)
    add("action.admitted", 3_570_000_000, u03, {"authorized": True, "write": False})
    add("driver.begin", 3_600_000_000, u03, {"authorized": True, "write": False})

    # Turn u04: correction freeze/present
    add("correction.onset", 4_000_000_000, u04)
    add("local.blocked", 4_080_000_000, u04)
    add("gateway.blocked", 4_100_000_000, u04)
    add("correction.end", 4_300_000_000, u04)
    add("revision.accepted", 4_350_000_000, u04)
    add("new_target.presented", 4_900_000_000, u04)

    # Turn u05: physical takeover + resume
    add("local.blocked", 5_040_000_000, u05)
    add("gateway.blocked", 5_050_000_000, u05)
    add("writer.settled", 5_080_000_000, u05)
    add("resume.checked", 5_500_000_000, u05)
    add("new_target.presented", 5_900_000_000, u05)

    main_rows.sort(key=lambda r: r[0])
    for i, (t_ns, name, _seq, env, extra) in enumerate(main_rows, start=1):
        m(i, name, t_ns, env, **extra)

    b.append(make_event("B", "partial.first", 1, 1_120_000_000, run_id=run, **u01, kind="preview", text_chars=4))
    b.append(make_event("B", "transcript.final", 2, 2_100_000_000, run_id=run, **u01, kind="final", text_chars=6))
    b.append(make_event("B", "transcript.final", 3, 3_050_000_000, run_id=run, **u02, kind="final", text_chars=6))
    b.append(make_event("B", "transcript.final", 4, 3_540_000_000, run_id=run, **u03, kind="final", text_chars=6))

    a.append(make_event("A", "capture.changed", 1, 1_080_000_000, run_id=run,
                        session_id="s01", turn_id=None, task_id=None, attempt_id=None,
                        revision=0, capture_epoch=1, display_epoch=None,
                        input_epoch=1, output_epoch=1, source="replay"))

    c.append(make_event("C", "input.physical", 1, 5_000_000_000, run_id=run,
                        **{**u05, "action_id": None, "display_epoch": 1}, sample_id="inp-1",
                        category="physical", kind="button_down"))
    c.append(make_event("C", "input.classified", 2, 5_001_000_000, run_id=run,
                        **{**u05, "display_epoch": 1}, sample_id="inp-2",
                        category="physical", kind="button_down"))

    d.append(make_event("D", "external.effect", 1, 1_850_000_000, run_id=run, **u01))
    d.append(make_event("D", "verify.end", 2, 1_900_000_000, run_id=run, **u01,
                        anchor_error_dip=2.5, misclick=False))
    d.append(make_event("D", "external.effect", 3, 2_850_000_000, run_id=run, **u02))
    d.append(make_event("D", "verify.end", 4, 2_900_000_000, run_id=run, **u02,
                        anchor_error_dip=1.2, misclick=False))
    d.append(make_event("D", "external.effect", 5, 3_650_000_000, run_id=run, **u03))
    d.append(make_event("D", "verify.end", 6, 3_670_000_000, run_id=run, **u03,
                        anchor_error_dip=0.8, misclick=False))

    e.append(make_event("E", "resource.sample", 1, 3_700_000_000, run_id=run,
                        session_id="s01", turn_id=None, task_id=None, attempt_id=None,
                        revision=0, capture_epoch=1, display_epoch=None, source="process",
                        sample_id="smp-chain-001", status="ok", process_count=1, child_count=0,
                        tree_complete=True, tree_private_bytes=12345678,
                        tree_working_set_bytes=23456789, tree_handle_count=120,
                        tree_thread_count=4, cpu_percent=1.5, backlog=0, cost_usd=0.0,
                        gap_before=False, pid_reused=False, restarted=False,
                        sample_failed=False, missing=False))

    initems = [
        make_item("first_word", "trg-word", session_id="s01", turn_id="u01", task_id="t01",
                  attempt_id="att-001", action_id="act-u01", capture_epoch=1),
        make_item("early_A", "trg-early-a", session_id="s01", turn_id="u01", task_id="t01",
                  attempt_id="att-001", action_id="act-u01", capture_epoch=1, early_class="A"),
        make_item("verify", "trg-verify", session_id="s01", turn_id="u01", task_id="t01",
                  attempt_id="att-001", action_id="act-u01", capture_epoch=1),
        make_item("anchor", "trg-anchor", session_id="s01", turn_id="u01", task_id="t01",
                  attempt_id="att-001", action_id="act-u01", capture_epoch=1),
        make_item("first_frame", "trg-first-frame", session_id="s01", turn_id="u01", task_id="t01",
                  attempt_id="att-001", action_id="act-u01", capture_epoch=1, thermal="warm"),
        make_item("volume_indicator", "trg-volume", session_id="s01", turn_id="u01", task_id="t01",
                  attempt_id="att-001", action_id="act-u01", capture_epoch=1),
        make_item("early_B", "trg-early-b", session_id="s01", turn_id="u02", task_id="t02",
                  attempt_id="att-002", action_id="act-u02", capture_epoch=1, early_class="B"),
        make_item("short_command", "trg-short", session_id="s01", turn_id="u03", task_id="t03",
                  attempt_id="att-003", action_id="act-u03", capture_epoch=1,
                  timeout_ns=1_500_000_000),
        make_item("correction_freeze", "trg-cf", session_id="s01", turn_id="u04", task_id="t04",
                  attempt_id="att-004", action_id="act-u04", capture_epoch=1),
        make_item("correction_present", "trg-cp", session_id="s01", turn_id="u04", task_id="t04",
                  attempt_id="att-004", action_id="act-u04", capture_epoch=1),
        make_item("takeover", "trg-takeover", session_id="s01", turn_id="u05", task_id="t05",
                  attempt_id="att-005", action_id="act-u05", capture_epoch=1),
        make_item("resume", "trg-resume", session_id="s01", turn_id="u05", task_id="t05",
                  attempt_id="att-005", action_id="act-u05", capture_epoch=1),
    ]
    metrics = sorted({i["metric"] for i in initems})
    manifest = make_manifest(
        run_id=run, case_id="case-chain", config_digest="sha256:" + "c" * 64,
        expected_actions=initems,
        calibrations=[{"clock_id": "host1", "offset_ns": 0, "error_ns": 0,
                       "valid_from_ns": 0, "valid_to_ns": 10**12}],
        warmup_ns=0,
        coverage={"default_min_samples": 1, "metrics": {m: {"min_samples": 1} for m in metrics}},
        monitor={"processes": [{"pid": 12345, "create_time_ns": 1700000000000000000, "role": "app"}],
                 "clock_id": "host1", "clock_error_ns": 0},
    )
    streams = {
        "MAIN.jsonl": main, "A.jsonl": a, "B.jsonl": b, "C.jsonl": c,
        "D.jsonl": d, "E.jsonl": e,
    }
    return manifest, streams


def write_chain(out_dir: str | Path) -> tuple[Path, Path]:
    out = Path(out_dir)
    manifest, streams = build_chain()
    write_json(out / "manifest.json", manifest)
    write_events(out / "events", streams)
    return out / "manifest.json", out / "events"


def chain_required_events() -> list[str]:
    return [
        "audio.onset", "partial.first", "prefix.stable", "target.resolved",
        "preview.presented", "clause.confirmed", "action.admitted", "driver.begin",
        "external.effect", "verify.end", "speech.end", "transcript.final",
        "revision.accepted", "new_target.presented", "input.physical", "local.blocked",
        "gateway.blocked", "writer.settled", "resume.checked", "capture.changed",
        "frame.ready", "frame.sent", "model.event", "cursor.presented",
    ]