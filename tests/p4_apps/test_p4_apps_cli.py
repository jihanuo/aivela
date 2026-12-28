"""CLI lifecycle tests (fast OOXML fixtures + isolated temp roots)."""
from __future__ import annotations

import json
import pathlib
import time

from p4_apps_testutil import (APPS, evidence_dir, fx, new_run_id, oo, oracle_dir, run_cli)

run_mod = None


def _get_run_mod():
    global run_mod
    if run_mod is None:
        import p4_apps_testutil
        run_mod = p4_apps_testutil.load_sibling("run")
    return run_mod


def test_prepare_refuses_existing_run_and_unknown_case(tmp_path):
    from p4_apps_testutil import cli_env
    env = cli_env(tmp_path)
    rid = new_run_id("p")
    r = run_cli(env, "prepare", "--case", "ppt-shapes", "--seed", "41", "--run-id", rid)
    assert r.returncode == 0, r.stderr
    state_path = evidence_dir(env, rid) / "run_state.json"
    state_before = state_path.read_text(encoding="utf8")
    r2 = run_cli(env, "prepare", "--case", "ppt-shapes", "--seed", "41", "--run-id", rid)
    assert r2.returncode == 2
    assert "refusing to overwrite" in r2.stderr
    assert state_path.read_text(encoding="utf8") == state_before
    # original temp fixture was not touched/replaced
    assert (oracle_dir(env, rid) / "expected.json").is_file()
    r3 = run_cli(env, "prepare", "--case", "no-such-case", "--seed", "41", "--run-id", new_run_id("u"))
    assert r3.returncode == 2
    c = run_cli(env, "cleanup", "--run-id", rid)
    assert c.returncode == 0, c.stdout + c.stderr


def test_unknown_run_commands_fail_cleanly(tmp_path):
    from p4_apps_testutil import cli_env
    env = cli_env(tmp_path)
    r = run_cli(env, "verify", "--run-id", "nonexistent")
    assert r.returncode == 2
    r2 = run_cli(env, "cleanup", "--run-id", "nonexistent")
    assert r2.returncode == 2


def test_verify_without_checkpoints_incomplete_and_events_valid(tmp_path):
    from p4_apps_testutil import cli_env
    env = cli_env(tmp_path)
    rid = new_run_id("i")
    assert run_cli(env, "prepare", "--case", "ppt-shapes", "--seed", "41", "--run-id", rid).returncode == 0
    r = run_cli(env, "verify", "--run-id", rid)
    assert r.returncode == 3, r.stdout + r.stderr
    ev = evidence_dir(env, rid)
    oracle = json.loads((ev / "oracle.json").read_text(encoding="utf8"))
    assert oracle["status"] == "incomplete"
    assert oracle["counts"]["incomplete"] >= 1
    assert oracle["cleanup"]["state"] == "pending"
    lines = [json.loads(x) for x in (ev / "events.jsonl").read_text(encoding="utf8").splitlines() if x.strip()]
    assert lines
    for row in lines:
        fx.validate_event(row)
        assert row["run_id"] == rid and row["producer"] == "D"
    assert any(row["event"] == "verify.end" and row["result"] == "unknown" for row in lines)
    fx.validate_stream(lines)
    c = run_cli(env, "cleanup", "--run-id", rid)
    assert c.returncode == 0


def test_observation_interrupted_file_disappears_incomplete(tmp_path):
    from p4_apps_testutil import cli_env
    env = cli_env(tmp_path)
    rid = new_run_id("int")
    assert run_cli(env, "prepare", "--case", "ppt-shapes", "--seed", "41", "--run-id", rid).returncode == 0
    assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "before").returncode == 0
    deck = oracle_dir(env, rid).parent / "app" / "deck.pptx"
    deck.unlink()  # app file disappears between observations
    assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "after").returncode == 0
    r = run_cli(env, "verify", "--run-id", rid)
    assert r.returncode == 3, r.stdout + r.stderr
    oracle = json.loads((evidence_dir(env, rid) / "oracle.json").read_text(encoding="utf8"))
    assert oracle["status"] == "incomplete"
    assert any(c["verdict"] == "incomplete" for c in oracle["checks"])
    assert run_cli(env, "cleanup", "--run-id", rid).returncode == 0


def test_cleanup_repeated_is_side_effect_free(tmp_path):
    from p4_apps_testutil import cli_env
    env = cli_env(tmp_path)
    rid = new_run_id("cl")
    assert run_cli(env, "prepare", "--case", "ppt-shapes", "--seed", "41", "--run-id", rid).returncode == 0
    assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "before").returncode == 0
    t = run_cli(env, "tester-apply", "--run-id", rid, "--action-id", "act01", "--op", "move_shape",
                "--args-json", '{"id":3,"x":914400,"y":3200400}')
    assert t.returncode == 0, t.stderr
    assert run_cli(env, "observe", "--run-id", rid, "--checkpoint", "after").returncode == 0
    v = run_cli(env, "verify", "--run-id", rid)
    assert v.returncode == 0, v.stdout + v.stderr
    ev = evidence_dir(env, rid)
    oracle = json.loads((ev / "oracle.json").read_text(encoding="utf8"))
    assert oracle["status"] == "pass"
    assert oracle["unexpected_effects"] == []
    # evidence files exist and P4.1 samples are valid
    for name in ("prepare.log", "observe.log", "tester-apply.log", "verify.log",
                 "evidence.json", "samples.jsonl", "invalid.jsonl", "events.jsonl"):
        assert (ev / name).is_file(), name
    samples = [json.loads(x) for x in (ev / "samples.jsonl").read_text(encoding="utf8").splitlines() if x.strip()]
    assert sum(1 for s in samples if s["result"] == "ok") >= 2
    assert sum(1 for s in samples if s["result"] != "ok") >= 2
    fx.validate_stream(samples)
    invalid = [json.loads(x) for x in (ev / "invalid.jsonl").read_text(encoding="utf8").splitlines() if x.strip()]
    assert len(invalid) >= 10 and all(i["rejected"] for i in invalid)
    # events include external.effect + verify.end with action_id and bracket timing
    events = [json.loads(x) for x in (ev / "events.jsonl").read_text(encoding="utf8").splitlines() if x.strip()]
    fx.validate_stream(events)
    assert any(e["event"] == "external.effect" for e in events)
    assert any(e["event"] == "verify.end" and e["result"] == "ok" for e in events)
    ee = [e for e in events if e["event"] == "external.effect" and e["action_id"] == "act01"]
    assert ee and ee[0]["interval_end_ns"] >= ee[0]["interval_start_ns"]
    assert ee[0]["t_ns"] == (ee[0]["interval_start_ns"] + ee[0]["interval_end_ns"]) // 2
    assert ee[0]["error_ns"] == (ee[0]["interval_end_ns"] - ee[0]["interval_start_ns"]) // 2
    # first cleanup
    c1 = run_cli(env, "cleanup", "--run-id", rid)
    assert c1.returncode == 0, c1.stdout + c1.stderr
    temp = pathlib.Path(env["P4_D_TMP_ROOT"]) / rid
    assert not temp.exists()
    oracle_after = (ev / "oracle.json").read_text(encoding="utf8")
    o1 = json.loads(oracle_after)
    assert o1["cleanup"]["state"] == "done"
    assert o1["cleanup"]["temp_removed"] is True
    assert o1["cleanup"]["owned_artifacts_cleared"] is True
    # repeated cleanup: exit 0, temp still absent, oracle.json unchanged
    c2 = run_cli(env, "cleanup", "--run-id", rid)
    assert c2.returncode == 0, c2.stdout + c2.stderr
    assert (ev / "oracle.json").read_text(encoding="utf8") == oracle_after
    assert not temp.exists()
    logs = []
    for line in (ev / "cleanup.log").read_text(encoding="utf8").splitlines():
        if line.startswith("{"):
            logs.append(json.loads(line))
    assert logs[-1]["name"] == "cleanup" and logs[-1]["extra"]["repeated"] is True
    # evidence.json records exit codes and pass/fail/skip counts per command
    evidence = json.loads((ev / "evidence.json").read_text(encoding="utf8"))
    names = [c["name"] for c in evidence["commands"]]
    assert {"prepare", "observe", "tester-apply", "verify", "cleanup"} <= set(names)
    for rec in evidence["commands"]:
        assert isinstance(rec["exit_code"], int)
        assert all(k in rec for k in ("passed", "failed", "skipped"))


def test_blank_visible_window_launch_requires_authorization(tmp_path):
    from p4_apps_testutil import cli_env
    env = cli_env(tmp_path)
    rid = new_run_id("bl")
    assert run_cli(env, "prepare", "--case", "blank-window", "--seed", "41", "--run-id", rid).returncode == 0
    r = run_cli(env, "tester-apply", "--run-id", rid, "--op", "launch_blank", "--args-json", '{"hidden":false}')
    assert r.returncode == 2, r.stdout + r.stderr
    assert not oo.blank_snapshot(
        json.loads((oracle_dir(env, rid) / "expected.json").read_text(encoding="utf8"))["blank_token"],
        str(oracle_dir(env, rid) / "blank.log"))["processes"]
    c = run_cli(env, "cleanup", "--run-id", rid)
    assert c.returncode == 0, c.stdout + c.stderr


def test_process_identity_guards_and_unrelated_process_untouched(tmp_path):
    """Ownership helpers: token/path mismatch rejected; unrelated process never killed."""
    import subprocess
    import sys
    from p4_apps_testutil import cli_env
    env = cli_env(tmp_path)
    # unrelated dummy process that must never be touched by cleanup
    dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        dummy_ct = fx.process_creation_time(dummy.pid)
        assert dummy_ct
        assert fx.process_alive(dummy.pid, dummy_ct)
        # wrong creation time cannot be terminated
        assert fx.terminate_owned_pid(dummy.pid, dummy_ct + 1) is False
        assert fx.process_alive(dummy.pid, dummy_ct)
        # exited process is not alive even while a handle may still resolve it
        short = subprocess.Popen([sys.executable, "-c", "pass"])
        short.wait(timeout=10)
        assert fx.process_alive(short.pid) is False
        # OfficeClient rejects token/path/worker mismatch and dead worker
        rid = new_run_id("own")
        assert run_cli(env, "prepare", "--case", "ppt-shapes", "--seed", "1", "--run-id", rid).returncode == 0
        oracle = oracle_dir(env, rid)
        fx.atomic_write_json(oracle / "worker.json", {
            "schema": "p4-d-office-worker-1", "kind": "excel", "token": "wrong",
            "port": 1, "worker_pid": dummy.pid, "worker_create_time": dummy_ct,
            "app_pid": dummy.pid, "app_create_time": dummy_ct,
            "app_path_sha256": "x", "state": "ready"})
        import pytest
        client = oo.OfficeClient(str(oracle), str(oracle.parent / "app" / "workbook.xlsx"), "expected-token")
        with pytest.raises(oo.OracleOwnership):
            client.state()
        # worker dead -> incomplete style error
        fx.atomic_write_json(oracle / "worker.json", {
            "schema": "p4-d-office-worker-1", "kind": "excel",
            "token": "expected-token", "port": 1,
            "worker_pid": short.pid, "worker_create_time": 1,
            "app_pid": short.pid, "app_create_time": 1,
            "app_path_sha256": oo._path_hash(str(oracle.parent / "app" / "workbook.xlsx")), "state": "ready"})
        with pytest.raises(oo.OracleIncomplete):
            client.state()
        # fake run cleanup with only metadata: removes temp, leaves dummy alive
        fake_rid = new_run_id("fk")
        fake_root = pathlib.Path(env["P4_D_TMP_ROOT"]) / fake_rid
        (fake_root / "oracle").mkdir(parents=True)
        fx.atomic_write_json(fake_root / "oracle" / "run.json", {"run_id": fake_rid, "app_kind": "pptx"})
        fx.atomic_write_json(evidence_dir(env, fake_rid) / "run_state.json",
                             {"run_id": fake_rid, "temp_root": str(fake_root)})
        ok, info, repeated = _get_run_mod()._cleanup_impl(fake_rid, fake_root)
        assert ok is True and repeated is False
        assert not fake_root.exists()
        assert fx.process_alive(dummy.pid, dummy_ct)
        assert run_cli(env, "cleanup", "--run-id", rid).returncode == 0
    finally:
        dummy.terminate()
        try:
            dummy.wait(timeout=5)
        except Exception:
            dummy.kill()


def test_blank_cleanup_is_token_scoped():
    """Cleanup kills only processes carrying this run's token marker."""
    import subprocess
    import sys
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "--token", "tok-alpha"])
    mine = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "--token", "tok-beta"])
    try:
        time.sleep(0.3)
        res_beta = oo.blank_cleanup("tok-beta")
        assert mine.pid in res_beta["killed"]
        assert res_beta["remaining"] == []
        assert fx.process_alive(other.pid)
        res_none = oo.blank_cleanup("tok-gamma")
        assert res_none["killed"] == []
        assert fx.process_alive(other.pid)
        res_alpha = oo.blank_cleanup("tok-alpha")
        assert other.pid in res_alpha["killed"]
    finally:
        for p in (other, mine):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except Exception:
                    p.kill()


def test_abnormal_exit_dead_worker_is_recovered_by_cleanup(tmp_path):
    """A run whose worker/app died abnormally can still be cleaned up by run_id."""
    from p4_apps_testutil import cli_env
    env = cli_env(tmp_path)
    rid = new_run_id("dead")
    fake_root = pathlib.Path(env["P4_D_TMP_ROOT"]) / rid
    oracle = fake_root / "oracle"
    oracle.mkdir(parents=True)
    (fake_root / "app").mkdir()
    dead_pid = 999999
    fx.atomic_write_json(oracle / "run.json", {
        "run_id": rid, "case_id": "excel-correction", "app_kind": "excel",
        "worker_token": "tok", "office": {"kind": "excel", "app_path": str(fake_root / "app" / "workbook.xlsx")},
    })
    fx.atomic_write_json(oracle / "worker.json", {
        "schema": "p4-d-office-worker-1", "kind": "excel", "token": "tok", "port": 1,
        "worker_pid": dead_pid, "worker_create_time": 123, "app_pid": dead_pid,
        "app_create_time": 123, "app_path_sha256": fx.sha256_text(str(fake_root / "app" / "workbook.xlsx")),
    })
    ev = evidence_dir(env, rid)
    ev.mkdir(parents=True)
    fx.atomic_write_json(ev / "run_state.json", {"run_id": rid, "temp_root": str(fake_root)})
    fx.atomic_write_json(ev / "oracle.json", {
        "schema": "p4-d-oracle-1", "run_id": rid, "status": "incomplete", "checks": [],
        "cleanup": {"state": "pending"},
    })
    r = run_cli(env, "cleanup", "--run-id", rid)
    assert r.returncode == 0, r.stdout + r.stderr
    payload = json.loads(r.stdout)
    assert payload["cleanup"]["state"] == "done"
    assert payload["cleanup"]["temp_removed"] is True
    assert not fake_root.exists()
    oc = json.loads((ev / "oracle.json").read_text(encoding="utf8"))
    assert oc["cleanup"]["state"] == "done"
    assert oc["cleanup"]["office"]["worker_exited"] is True
    assert oc["cleanup"]["office"]["app_exited"] is True