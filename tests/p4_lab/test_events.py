"""P4.1 event lines from the F producer: valid samples pass, invalid ones are
refused with a reason, the stream never writes an invalid line, outputs are
scrubbed, and evidence directories are allocated, never reused."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from p4_lab.conftest import LAB_DIR, lab


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _cli(*args: str) -> tuple[int, dict]:
    done = subprocess.run([sys.executable, "-B", str(LAB_DIR / "run.py"), *args], capture_output=True, text=True)
    report = json.loads(done.stdout.strip().splitlines()[-1]) if done.stdout.strip() else {}
    return done.returncode, report


def test_every_sample_line_is_valid():
    L = lab("_p4lab")
    lines = _lines(LAB_DIR / "samples.jsonl")
    assert len(lines) >= 7
    for obj in lines:
        assert L.validate_event(obj) == [], obj
    ok = [o for o in lines if o["result"] == "ok"]
    not_ok = [o for o in lines if o["result"] != "ok"]
    assert len(ok) >= 2 and len(not_ok) >= 2
    assert {o["event"] for o in lines} <= {"install.checked", "loopback.checked"}
    assert {o["result"] for o in not_ok} <= {"blocked", "failed", "timeout", "unknown"}
    keys = [(o["run_id"], o["producer"], o["seq"]) for o in lines]
    assert len(set(keys)) == len(keys)
    assert [o["seq"] for o in lines] == sorted(o["seq"] for o in lines)
    assert [o["t_ns"] for o in lines] == sorted(o["t_ns"] for o in lines)
    assert all(o["level"] in ("L1", "L2") for o in lines)  # the lab never claims L3/L4


@pytest.mark.parametrize("number", range(1, 20))
def test_every_invalid_line_is_refused_with_its_reason(number):
    L = lab("_p4lab")
    raw = [l for l in (LAB_DIR / "invalid.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(raw) == 19
    line = raw[number - 1]
    if number in (18, 19):  # not JSON at all / truncated
        with pytest.raises(ValueError):
            json.loads(line)
        return
    obj = json.loads(line)
    if number == 15:  # duplicate "seq" key: json.loads keeps the last value, any strict reader must refuse it
        def unique(pairs):
            out = {}
            for key, value in pairs:
                assert key not in out, "duplicate key"
                out[key] = value
            return out
        with pytest.raises(AssertionError, match="duplicate key"):
            json.loads(line, object_pairs_hook=unique)
        return
    if number == 16:
        assert L.validate_event(obj) == ["not an object"]
        return
    if number == 17:
        assert L.has_secret(line)
        return
    reasons = L.validate_event(obj)
    assert reasons, f"line {number} was accepted"
    assert "reason" in obj, f"line {number} must state why it is invalid"
    keyword = {1: "seq", 2: "run_id", 3: "only emit", 4: "error_ns", 5: "level", 6: "source", 7: "result",
               8: "event", 9: "schema", 10: "t_ns", 11: "producer", 12: "revision", 13: "capture_epoch", 14: "clock_id"}[number]
    assert any(keyword in r for r in reasons), (number, reasons)


def test_validate_events_cli_accepts_samples_and_refuses_invalid():
    code, report = _cli("validate-events", str(LAB_DIR / "samples.jsonl"))
    assert code == 0 and report["lines"] == 7 and report["valid"] == 7 and report["reasons"] == []
    code, report = _cli("validate-events", str(LAB_DIR / "invalid.jsonl"))
    assert code == 1 and report["valid"] == 0 and len(report["reasons"]) >= 19


def test_stream_rules_reject_duplicate_seq_duplicate_keys_and_backwards_clock(tmp_path):
    good = json.loads((LAB_DIR / "samples.jsonl").read_text(encoding="utf-8").splitlines()[0])
    dup = dict(good, seq=1)
    backwards = dict(good, seq=2, t_ns=good["t_ns"] - 1)
    duplicated_key = json.dumps(dict(good, seq=3))[:-1] + ', "seq": 4}'
    path = tmp_path / "stream.jsonl"
    path.write_text("\n".join(json.dumps(o) for o in (good, dup, backwards)) + "\n" + duplicated_key + "\n", encoding="utf-8")
    code, report = _cli("validate-events", str(path))
    assert code == 1 and report["lines"] == 4 and report["valid"] == 1
    assert any("duplicate (run_id, producer, seq)" in r for r in report["reasons"])
    assert any("backwards" in r for r in report["reasons"])
    assert any("duplicate key" in r for r in report["reasons"])


def test_event_stream_never_writes_an_invalid_line_and_keeps_seq(tmp_path):
    L = lab("_p4lab")
    stream = L.EventStream(tmp_path / "events.jsonl", "run-x")
    first = stream.emit("install.checked", "ok", check="a")
    second = stream.emit("loopback.checked", "failed", check="b")
    assert first["seq"] == 1 and second["seq"] == 2
    assert first["run_id"] == second["run_id"] == "run-x" and first["schema"] == "p4.1"
    assert first["error_ns"] is None or first["error_ns"] >= 0
    with pytest.raises(L.LabError):
        stream.emit("local.blocked", "ok")  # a mainline-only decision event
    with pytest.raises(L.LabError):
        stream.emit("install.checked", "success")  # unknown result
    with pytest.raises(L.LabError):
        stream.emit("install.checked", "ok", seq=5)  # required fields are the stream's to set
    stream.close()
    lines = _lines(tmp_path / "events.jsonl")
    assert [o["seq"] for o in lines] == [1, 2]
    assert all(o["event"] in ("install.checked", "loopback.checked") for o in lines)
    assert stream.counts == {"ok": 1, "blocked": 0, "failed": 1, "timeout": 0, "unknown": 0}
    assert not (tmp_path / "events.jsonl.lock").exists()


def test_a_restart_appends_with_a_new_run_id_and_seq_from_one(tmp_path):
    L = lab("_p4lab")
    path = tmp_path / "events.jsonl"
    first = L.EventStream(path, "run-1")
    first.emit("install.checked", "ok")
    second = L.EventStream(path, "run-2")
    second.emit("install.checked", "blocked")
    first.close()
    second.close()
    lines = _lines(path)
    assert [(o["run_id"], o["seq"]) for o in lines] == [("run-1", 1), ("run-2", 1)]
    keys = [(o["run_id"], o["producer"], o["seq"]) for o in lines]
    assert len(set(keys)) == len(keys)
    code, report = _cli("validate-events", str(path))
    assert code == 0


def test_scrub_replaces_user_paths_names_and_credentials():
    L = lab("_p4lab")
    user, local = os.environ.get("USERNAME", ""), os.environ.get("LOCALAPPDATA", "")
    if user:
        assert user not in L.scrub(f"C:\\Users\\{user}\\x user={user}")
        assert "%USER%" in L.scrub(f"C:\\Users\\{user}\\x") or "%USERPROFILE%" in L.scrub(f"C:\\Users\\{user}\\x")
        assert "%USER%" in L.scrub(f"hello {user} world")  # a bare user name anywhere
    if local:
        assert local not in L.scrub(local + "\\Programs\\Aivela")
        assert "%LOCALAPPDATA%" in L.scrub(local + "\\Programs\\Aivela")
    assert L.scrub("key sk-abcdefghijklmnopqrstuvwxyz0123") == "key <redacted>"
    tree = L.scrub_tree({"p": Path(local) / "A", "l": [Path("C:/x")], "n": 5, "s": {"b"}})
    assert tree["n"] == 5 and isinstance(tree["p"], str) and tree["l"] == ["C:\\x"] and tree["s"] == ["b"]
    assert not L.has_secret("hello world") and L.has_secret("AKIAABCDEFGHIJKLMNOP")


def test_evidence_directory_is_allocated_never_reused(tmp_path):
    L = lab("_p4lab")
    root = tmp_path / "F"
    a, b, c = L.alloc_run_dir(root), L.alloc_run_dir(root), L.alloc_run_dir(root)
    assert (a.name, b.name, c.name) == ("r001", "r002", "r003")
    (a / "keep.txt").write_text("x", encoding="utf-8")
    again = L.alloc_run_dir(root)
    assert again.name == "r004" and (a / "keep.txt").read_text(encoding="utf-8") == "x"
    for _ in range(4):
        L.alloc_run_dir(root)
    assert L.alloc_run_dir(root).name == "r009"


def test_cli_evidence_records_command_exit_code_and_level(tmp_path):
    from p4_lab.conftest import run_cli
    code, evidence, out, err = run_cli(["inventory", "--no-signature"], tmp_path)
    assert code in (0, 2)
    assert evidence["command"] == "inventory" and evidence["exit_code"] == code and evidence["level"] == "L1"
    assert "event_counts" in evidence
    text = (tmp_path / "cli-out" / "evidence.json").read_text(encoding="utf-8")
    assert os.environ.get("USERNAME", "\0") not in text
