"""Golden tests for resource sampling, PID reuse/restart/gaps and long-run analysis."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest


class FakeApi:
    def __init__(self, procs: dict[int, dict], parents: dict[int, int] | None = None):
        self.procs = procs
        self.parents = parents or {pid: 1 for pid in procs}
        self.snapshot_procs: dict[int, dict] = {pid: {"ppid": self.parents.get(pid, 1), "threads": 2}
                                                for pid in procs}
        self.open_fail: dict[int, int] = {}
        self.times_fail: set[int] = set()
        self.mem_fail: set[int] = set()
        self.handle_fail: set[int] = set()
        self.closed: list[int] = []

    def snapshot(self):
        return dict(self.snapshot_procs)

    def open_process(self, pid):
        if pid in self.open_fail:
            return None, self.open_fail[pid]
        if pid not in self.procs:
            return None, 6
        return pid, 0

    def close(self, handle):
        self.closed.append(handle)

    def process_times(self, handle):
        if handle in self.times_fail:
            return None
        p = self.procs[handle]
        return {"create_time_ns": p["create"], "kernel_ns": p.get("cpu", 0),
                "user_ns": 0, "cpu_ns": p.get("cpu", 0)}

    def memory(self, handle):
        if handle in self.mem_fail:
            return None
        p = self.procs[handle]
        return {"working_set_bytes": p.get("working", 100), "private_bytes": p.get("private", 50),
                "pagefile_bytes": p.get("private", 50)}

    def handle_count(self, handle):
        if handle in self.handle_fail:
            return None
        return self.procs[handle].get("handles", 7)


def _spec(pid: int, create_ns: int, role: str = "app"):
    return {"pid": pid, "create_time_ns": create_ns, "role": role}


def test_collect_sample_detects_pid_reuse_restart_and_sample_failure(p4m, fx, monkeypatch):
    api = FakeApi({100: {"create": 111, "cpu": 1000, "private": 500, "working": 800, "handles": 9}},
                  parents={100: 1})
    monkeypatch.setattr(p4m.resources, "_WIN", api)
    state = p4m.resources.MonitorState()
    spec = [_spec(100, 111)]
    s1 = p4m.resources.collect_sample(spec, state, wall_ns=10_000, interval_ns=1_000)
    assert s1["status"] == "ok" and s1["tree_complete"] is True
    assert s1["tree_private_bytes"] == 500 and s1["tree_handle_count"] == 9
    # first sample where PID exists but creation time differs -> pid_reused
    state2 = p4m.resources.MonitorState()
    s2 = p4m.resources.collect_sample([_spec(100, 999)], state2, wall_ns=10_000, interval_ns=1_000)
    assert s2["status"] == "pid_reused" and s2["pid_reused"] is True
    assert s2["processes"][0]["pid_reused"] is True
    assert s2["tree_private_bytes"] is None  # no zero-fill
    # process disappears, then same PID reappears with a new creation time -> restarted
    api.snapshot_procs = {}
    s3 = p4m.resources.collect_sample(spec, state, wall_ns=20_000, interval_ns=1_000)
    assert s3["status"] == "missing" and s3["missing"] is True
    assert s3["tree_private_bytes"] is None and s3["tree_cpu_ns"] is None
    api.procs[100] = {"create": 222, "cpu": 2000, "private": 600, "working": 900, "handles": 10}
    api.snapshot_procs = {100: {"ppid": 1, "threads": 2}}
    s4 = p4m.resources.collect_sample(spec, state, wall_ns=30_000, interval_ns=1_000)
    assert s4["status"] == "restarted" and s4["restarted"] is True and s4["pid_reused"] is True
    assert s4["tree_private_bytes"] is None
    # open failure -> explicit sample_failed with error code, not zero
    api.open_fail[100] = 5
    api.snapshot_procs = {100: {"ppid": 1, "threads": 2}}
    s5 = p4m.resources.collect_sample(spec, p4m.resources.MonitorState(), wall_ns=40_000, interval_ns=1_000)
    assert s5["status"] == "sample_failed" and s5["sample_failed"] is True
    assert s5["processes"][0]["error_code"] == 5
    assert s5["tree_private_bytes"] is None and s5["tree_handle_count"] is None


def test_collect_sample_process_tree_and_totals(p4m, fx, monkeypatch):
    procs = {
        100: {"create": 111, "cpu": 100, "private": 500, "working": 800, "handles": 10},
        101: {"create": 211, "cpu": 50, "private": 200, "working": 300, "handles": 4},
        102: {"create": 311, "cpu": 25, "private": 150, "working": 250, "handles": 3},
    }
    parents = {100: 1, 101: 100, 102: 101}
    api = FakeApi(procs, parents=parents)
    monkeypatch.setattr(p4m.resources, "_WIN", api)
    state = p4m.resources.MonitorState()
    s = p4m.resources.collect_sample([_spec(100, 111)], state, wall_ns=10_000, interval_ns=1_000)
    assert s["status"] == "ok"
    p = s["processes"][0]
    assert p["child_count"] == 2
    assert sorted(c["pid"] for c in p["children"]) == [101, 102]
    assert s["tree_cpu_ns"] == 175
    assert s["tree_private_bytes"] == 850
    assert s["tree_working_set_bytes"] == 1350
    assert s["tree_handle_count"] == 17
    # child memory failure -> totals are not zero-filled and marked incomplete
    api.mem_fail.add(101)
    s2 = p4m.resources.collect_sample([_spec(100, 111)], state, wall_ns=20_000, interval_ns=1_000)
    assert s2["status"] in ("partial", "sample_failed")
    assert s2["tree_complete"] is False
    assert s2["tree_private_bytes"] is None and s2["tree_handle_count"] is None


def test_monitor_loop_marks_gap_without_zero_fill(p4m, fx, tmp_path):
    manifest = fx.make_manifest(warmup_ns=0)
    clock = {"wall": 1_000_000_000_000, "mono": 0}
    now = {"wall": clock["wall"], "mono": 0}
    calls = {"sleep": 0}

    def wall_ns():
        return now["wall"]

    def mono_ns():
        return now["mono"]

    def sleep_fn(seconds):
        calls["sleep"] += 1
        step = 5_000_000_000 if calls["sleep"] == 2 else int(round(seconds * 1e9))
        now["wall"] += step
        now["mono"] += step

    def collect_fn(expected_processes, state, wall_ns, interval_ns, frame_ctx):
        idx = calls["sleep"]
        return {
            "sample_index": None, "t_wall_ns": wall_ns, "t_mono_ns": 0,
            "status": "ok", "tree_complete": True,
            "processes": [{"role": "app", "pid": 1, "status": "ok", "pid_reused": False,
                           "restarted": False, "children": [], "child_count": 0}],
            "child_count": 0,
            "tree_cpu_ns": None, "tree_private_bytes": None if idx == 3 else 1000,
            "tree_working_set_bytes": 2000, "tree_handle_count": 10,
            "tree_thread_count": 1, "cpu_delta_ns": None, "cpu_percent": None,
            "pid_reused": False, "restarted": False, "sample_failed": False,
            "missing": False, "gap_before": None, "frame_age_ns": None,
            "backlog": None, "cost_usd": None, "notes": [], "_tree_cpu_raw": idx * 100,
        }

    out = tmp_path / "mon_out"
    result = p4m.resources.run_monitor(
        manifest, out, interval=1.0, minutes=0.1, self_test=True,
        hooks={"wall_ns": wall_ns, "mono_ns": mono_ns, "sleep": sleep_fn, "collect": collect_fn},
    )
    assert len(result["samples"]) == 6
    assert len(result["gaps"]) == 1
    gap = result["gaps"][0]
    assert gap["after_sample_index"] == 1
    assert gap["missing_estimated"] == 4  # 5s elapsed at 1s interval
    assert result["samples"][2]["gap_before"]["after_sample_index"] == 1
    assert result["samples"][3]["tree_private_bytes"] is None  # missing value preserved, no zero
    assert result["verdict"]["status"] == "self_test_gap"
    assert result["verdict"]["exit_code"] == 2
    assert (out / "resources.json").exists()
    assert (out / "monitor.md").exists()
    assert (out / "events.jsonl").exists()
    # emitted resource.sample events are valid P4.1 lines
    validation = p4m.schema.validate_events(manifest, [out / "events.jsonl"])
    assert validation.ok, validation.errors
    assert validation.counts["lines_valid"] == 6
    assert validation.diagnostics["events_by_name"].get("resource.sample") == 6


def test_long_run_analysis_growth_rules_and_missing_segments(p4m, fx):
    def make_samples(n=130, private_fn=None, handle_fn=None, t_start=1_000_000_000_000,
                     interval_ns=60_000_000_000):
        rows = []
        for i in range(n):
            rows.append({
                "sample_index": i, "t_wall_ns": t_start + i * interval_ns, "t_mono_ns": i,
                "status": "ok", "tree_complete": True, "processes": [], "child_count": 0,
                "tree_cpu_ns": 1000 + i, "tree_private_bytes": private_fn(i) if private_fn else 1000,
                "tree_working_set_bytes": 2000, "tree_handle_count": handle_fn(i) if handle_fn else 100,
                "tree_thread_count": 1, "cpu_delta_ns": None, "cpu_percent": 1.0,
                "pid_reused": False, "restarted": False, "sample_failed": False,
                "missing": False, "gap_before": None, "frame_age_ns": 1000,
                "backlog": 3, "cost_usd": 0.1, "notes": [],
            })
        return rows

    manifest = fx.make_manifest(warmup_ns=0)
    events_info = {"available": False}
    # growth within 15%: memory +10%, handles +10% -> pass
    samples = make_samples(private_fn=lambda i: 1000 if i < 120 else 1100,
                           handle_fn=lambda i: 100 if i < 120 else 110)
    res = p4m.resources.analyze_long_run(samples, manifest, self_test=False, gaps=[],
                                         events_info=events_info, interval_s=60.0)
    a = res["analysis"]
    assert a["memory"]["growth_pct"] == 10.0 and a["handles"]["growth_pct"] == 10.0
    assert res["verdict"]["status"] == "pass" and res["verdict"]["exit_code"] == 0
    assert a["max_backlog"] == 3
    # memory growth 20% -> fail exit 1
    samples2 = make_samples(private_fn=lambda i: 1000 if i < 120 else 1200,
                            handle_fn=lambda i: 100 if i < 120 else 110)
    res2 = p4m.resources.analyze_long_run(samples2, manifest, self_test=False, gaps=[],
                                          events_info=events_info, interval_s=60.0)
    assert res2["verdict"]["status"] == "fail" and res2["verdict"]["exit_code"] == 1
    # baseline zero -> needs_review, not pass
    samples3 = make_samples(handle_fn=lambda i: 0)
    res3 = p4m.resources.analyze_long_run(samples3, manifest, self_test=False, gaps=[],
                                          events_info=events_info, interval_s=60.0)
    assert res3["analysis"]["handles"]["reason"] == "baseline_zero_needs_review"
    assert res3["verdict"]["exit_code"] == 1
    # missing segment (gap) -> coverage insufficient exit 2 even with good growth
    gap = {"after_sample_index": 10, "from_wall_ns": samples[11]["t_wall_ns"],
           "to_wall_ns": samples[12]["t_wall_ns"], "elapsed_ns": 120_000_000_000,
           "interval_ns": 60_000_000_000, "missing_estimated": 1}
    res4 = p4m.resources.analyze_long_run(samples, manifest, self_test=False, gaps=[gap],
                                          events_info=events_info, interval_s=60.0)
    assert res4["verdict"]["status"] == "insufficient" and res4["verdict"]["exit_code"] == 2
    assert res4["analysis"]["gaps_count"] == 1
    # missing values in the last window -> insufficient data, no zero-fill, not pass
    samples5 = make_samples(private_fn=lambda i: None if i >= 120 else 1000)
    res5 = p4m.resources.analyze_long_run(samples5, manifest, self_test=False, gaps=[],
                                          events_info=events_info, interval_s=60.0)
    assert res5["analysis"]["memory"]["available"] is False
    assert res5["verdict"]["status"] in ("insufficient", "fail")
    assert res5["verdict"]["exit_code"] in (1, 2)
    # self-test skips growth verdict
    res6 = p4m.resources.analyze_long_run(make_samples(), manifest, self_test=True, gaps=[],
                                          events_info=events_info, interval_s=60.0)
    assert res6["verdict"]["status"] == "self_test_ok" and res6["verdict"]["exit_code"] == 0


def test_frame_age_backlog_and_incidents_from_events(p4m, fx, tmp_path):
    manifest = fx.make_manifest(
        warmup_ns=0,
        calibrations=[{"clock_id": "host1", "offset_ns": 5_000_000_000,
                       "error_ns": 0, "valid_from_ns": 0, "valid_to_ns": 10**12}],
    )
    events = [
        fx.make_event("MAIN", "frame.ready", 1, 1_000_000_000, run_id="r-test"),
        fx.make_event("MAIN", "preview.presented", 2, 2_000_000_000, run_id="r-test", valid=True),
        fx.make_event("A", "capture.changed", 1, 1_500_000_000, run_id="r-test",
                      session_id="s01", turn_id=None, task_id=None, attempt_id=None,
                      reason="device_changed", capture_epoch=2, source="replay"),
        fx.make_event("MAIN", "network.offline", 3, 3_000_000_000, run_id="r-test"),
        fx.make_event("MAIN", "network.online", 4, 4_000_000_000, run_id="r-test"),
        fx.make_event("E", "resource.sample", 1, 5_000_000_000, run_id="r-test",
                      sample_id="smp-ev-1", status="ok", backlog=7, cost_usd=0.25),
    ]
    ep = tmp_path / "events"
    fx.write_events(ep, {"events.jsonl": events})
    info = p4m.resources.scan_events(manifest, ep)
    assert info["available"] is True and info["event_count"] == 6
    assert len(info["reconnects"]) == 1
    assert len(info["offline_periods"]) == 1
    assert info["offline_periods"][0].get("open_at_end") is None
    ctx = {
        "available": True, "events": info["events"], "cal_map": info["cal_map"],
        "frame_names": p4m.resources.DEFAULT_FRAME_NAMES,
        "backlog_fields": p4m.resources.BACKLOG_FIELDS,
        "cost_rate_per_hour": None, "start_wall_ns": 0,
    }
    got = p4m.resources._frame_backlog_cost(ctx, wall_ns=7_000_000_000)
    # preview presented mapped wall center = 2e9+5e9=7e9 -> age 0; backlog 7; cost 0.25
    assert got["frame_age_ns"] == 0
    assert got["backlog"] == 7
    assert got["cost_usd"] == 0.25
    # no events directory -> unavailable, values None (never zero-filled)
    info2 = p4m.resources.scan_events(manifest, None)
    assert info2["available"] is False
    got2 = p4m.resources._frame_backlog_cost({"available": False}, wall_ns=1)
    assert got2 == {"frame_age_ns": None, "backlog": None, "cost_usd": None}


def _spawn_tree() -> tuple[subprocess.Popen, int]:
    code = ("import subprocess,sys,time;"
            "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
            "print(p.pid, flush=True); time.sleep(60)")
    child = subprocess.Popen([sys.executable, "-B", "-c", code], stdout=subprocess.PIPE, text=True)
    gp = int(child.stdout.readline().strip())
    return child, gp


def _cleanup(proc: subprocess.Popen | None, gp: int | None) -> None:
    if proc is not None:
        pid = proc.pid
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        try:
            proc.stdout.close()
        except Exception:
            pass
    if gp:
        subprocess.run(["taskkill", "/PID", str(gp), "/T", "/F"], capture_output=True)


def test_real_monitor_self_test_child_tree_and_events(p4m, fx, tmp_path):
    child, gp = _spawn_tree()
    try:
        time.sleep(0.4)
        ct = p4m.resources.process_create_time_ns(child.pid)
        assert ct is not None
        manifest = fx.make_manifest(
            run_id="r-mon-selftest",
            monitor={"processes": [{"pid": child.pid, "create_time_ns": ct, "role": "app"}],
                     "clock_id": "hostmono", "clock_error_ns": 0},
        )
        mp = tmp_path / "manifest.json"
        fx.write_json(mp, manifest)
        out = tmp_path / "out"
        proc = subprocess.run(
            [sys.executable, "-B", "run.py", "monitor", "--manifest", str(mp),
             "--interval", "0.2", "--minutes", "0.02", "--self-test", "--out", str(out)],
            cwd=str(Path(p4m.run.__file__).parent), capture_output=True, text=True,
        )
        assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
        data = json.loads((out / "resources.json").read_text(encoding="utf-8"))
        assert data["config"]["samples_taken"] == 6
        assert all(s["status"] == "ok" for s in data["samples"])
        pids = set()
        for s in data["samples"]:
            assert s["tree_complete"] is True
            assert isinstance(s["tree_private_bytes"], int) and s["tree_private_bytes"] > 0
            assert isinstance(s["tree_handle_count"], int) and s["tree_handle_count"] > 0
            for p in s["processes"]:
                for c in p["children"]:
                    pids.add(c["pid"])
        assert gp in pids, "grandchild process must appear in the authorized tree"
        # emitted events validate as P4.1 resource.sample with >=2 ok and >=2 non-ok not required here
        validation = p4m.schema.validate_events(manifest, [out / "events.jsonl"])
        assert validation.ok, validation.errors
        assert validation.diagnostics["events_by_name"]["resource.sample"] == 6
    finally:
        _cleanup(child, gp)


def test_real_monitor_detects_pid_reuse_and_missing(p4m, fx, tmp_path):
    child, gp = _spawn_tree()
    try:
        time.sleep(0.4)
        ct = p4m.resources.process_create_time_ns(child.pid)
        manifest = fx.make_manifest(
            run_id="r-mon-reuse",
            monitor={"processes": [{"pid": child.pid, "create_time_ns": ct - 1_000_000, "role": "app"}],
                     "clock_id": "hostmono", "clock_error_ns": 0},
        )
        mp = tmp_path / "manifest_reuse.json"
        fx.write_json(mp, manifest)
        out = tmp_path / "reuse_out"
        proc = subprocess.run(
            [sys.executable, "-B", "run.py", "monitor", "--manifest", str(mp),
             "--interval", "0.2", "--minutes", "0.001", "--self-test", "--out", str(out)],
            cwd=str(Path(p4m.run.__file__).parent), capture_output=True, text=True,
        )
        assert proc.returncode == 1, (proc.returncode, proc.stdout, proc.stderr)
        data = json.loads((out / "resources.json").read_text(encoding="utf-8"))
        s = data["samples"][0]
        assert s["status"] == "pid_reused" and s["pid_reused"] is True
        assert s["processes"][0]["pid_reused"] is True
        assert s["tree_private_bytes"] is None
        assert data["verdict"]["status"] == "self_test_failed"
    finally:
        _cleanup(child, gp)

    # missing PID: spawn a short-lived process and wait until it exits
    short = subprocess.Popen([sys.executable, "-B", "-c", "pass"])
    short.wait(timeout=10)
    dead_pid = short.pid
    assert p4m.resources.process_exists(dead_pid) is False
    manifest = fx.make_manifest(
        run_id="r-mon-missing",
        monitor={"processes": [{"pid": dead_pid, "create_time_ns": 1, "role": "app"}],
                 "clock_id": "hostmono", "clock_error_ns": 0},
    )
    mp = tmp_path / "manifest_missing.json"
    fx.write_json(mp, manifest)
    out = tmp_path / "missing_out"
    proc = subprocess.run(
        [sys.executable, "-B", "run.py", "monitor", "--manifest", str(mp),
         "--interval", "0.2", "--minutes", "0.001", "--self-test", "--out", str(out)],
        cwd=str(Path(p4m.run.__file__).parent), capture_output=True, text=True,
    )
    assert proc.returncode == 1
    data = json.loads((out / "resources.json").read_text(encoding="utf-8"))
    s = data["samples"][0]
    assert s["status"] == "missing" and s["missing"] is True
    assert s["processes"][0]["found"] is False
    assert s["tree_private_bytes"] is None and s["tree_handle_count"] is None
    assert any(a["code"] == "process_missing" for a in data["analysis"]["anomalies"])