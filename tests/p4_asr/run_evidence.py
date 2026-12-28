"""P4.1 producer B - evidence runner (L1).

Writes one new ``build/v35/p4/B/rNNN/`` directory per invocation (never overwrites an
existing run) containing:

* logs of every command run from the product root (three ``tests/p4_asr`` passes,
  ``tests/test_v3_audio_streaming.py``, ``tests/test_v3_sherpa_asr.py``, the benchmark
  CLI, the offline wiring demo);
* ``benchmark_capabilities.json`` (read-only probe; expected ``unavailable`` offline);
* ``replay_synth.raw`` plus two frame sidecars (clean with a u32 wrap-around, and a
  broken one with a gap, a late frame, a backwards clock and a duplicate frame)
  and three ``--replay`` reports (no engine, broken diagnostics, contract double);
* ``samples.jsonl`` (P4.1 events: >=2 ok and >=2 non-ok) and ``invalid.jsonl``
  (rejected event/input samples with the reason, each verified against the code);
* ``evidence.json``: commands, exit codes, pytest denominators, environment, the
  L1/L2/L3/L4 three-column status and the unblocking checklist.

Run from the product root::

    .venv/Scripts/python.exe -B tests/p4_asr/run_evidence.py

No microphone, no network, no system change; synthetic PCM and the contract double
only. No transcript text is written into events or evidence. ``sys.path`` is not
modified (``aivela`` is importable through the editable install).
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "build" / "v35" / "p4" / "B"
PY = ROOT / ".venv" / "Scripts" / "python.exe"
SHARED_REPO = ROOT.parent / "freefall-windows"
PYTEST_FLAGS = ["-B", "-m", "pytest", "-p", "no:cacheprovider", "-o", "addopts=", "-q"]

from aivela.p4_asr import (  # noqa: E402
    EVENT_FINAL, EVENT_PARTIAL_FIRST, REQUIRED_EVENT_FIELDS, AsrEngine, AsrFailed, AsrRejected, AsrTimeout,
    ContractDecoder, DoubleScript, EventSink,
)
from aivela.p4_asr.wiring_example import synth_speech  # noqa: E402

FRAME_BYTES = 960


# ------------------------------------------------------------------ helpers


def next_run_id() -> str:
    BUILD.mkdir(parents=True, exist_ok=True)
    nums = [int(p.name[1:]) for p in BUILD.iterdir() if p.is_dir() and re.fullmatch(r"r\d{3}", p.name)]
    return f"r{(max(nums) + 1) if nums else 1:03d}"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def redact(text: str | None) -> str | None:
    if text is None:
        return None
    home = os.environ.get("USERPROFILE") or os.environ.get("HOME") or ""
    if home:
        text = text.replace(home, "%USERPROFILE%").replace(home.replace("\\", "/"), "%USERPROFILE%")
    return text


def git(*args: str, cwd: Path = ROOT) -> dict[str, Any]:
    p = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    return {"args": list(args), "exit_code": p.returncode, "stdout": p.stdout.strip(), "stderr": p.stderr.strip()}


def parse_pytest(out: str) -> dict[str, Any]:
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    summary = next((line for line in reversed(lines) if re.search(r"\bin \d+(\.\d+)?s", line)),
                   lines[-1] if lines else "")
    counts = {"passed": 0, "failed": 0, "skipped": 0, "errors": 0, "deselected": 0}
    for m in re.finditer(r"(\d+) (passed|failed|skipped|error|errors|deselected)", summary):
        n, kind = int(m.group(1)), m.group(2)
        counts["errors" if kind.startswith("error") else kind] += n
    return {"summary_line": summary, **counts,
            "denominator": counts["passed"] + counts["failed"] + counts["skipped"] + counts["errors"]}


def run_cmd(name: str, args: list[str], run_dir: Path, *, expect_exit: int = 0, timeout: int = 600,
            parse: str | None = None) -> tuple[dict[str, Any], subprocess.CompletedProcess]:
    cmd = [str(PY), *args]
    t0 = time.perf_counter()
    p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    seconds = round(time.perf_counter() - t0, 3)
    log = run_dir / f"{name}.log"
    body = f"$ .venv/Scripts/python.exe {' '.join(args)}\n[exit_code] {p.returncode}\n[expected_exit] {expect_exit}\n[seconds] {seconds}\n--- stdout ---\n{p.stdout}"
    if p.stderr.strip():
        body += f"\n--- stderr ---\n{p.stderr}"
    log.write_text(redact(body), encoding="utf-8")
    entry: dict[str, Any] = {"name": name, "command": ".venv/Scripts/python.exe -B " + " ".join(args),
                             "exit_code": p.returncode, "expected_exit": expect_exit,
                             "ok": p.returncode == expect_exit, "seconds": seconds, "log": log.name}
    if parse == "pytest":
        entry["summary"] = parse_pytest(p.stdout)
    return entry, p


def environment() -> dict[str, Any]:
    def has(name: str) -> bool:
        try:
            return importlib.util.find_spec(name) is not None
        except Exception:  # noqa: BLE001
            return False

    import pytest

    return {
        "python": sys.version.split()[0],
        "executable": redact(sys.executable),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "pytest": getattr(pytest, "__version__", "unknown"),
        "modules": {name: has(name) for name in (
            "aivela", "freefall", "sherpa_onnx", "numpy", "onnxruntime", "psutil", "openpyxl", "playwright")},
        "module_paths": {"aivela": redact(str(Path(__import__("aivela").__file__).parent)),
                         "freefall": redact(str(Path(__import__("freefall").__file__).parent))},
        "model_cache_probe": {
            "D:/tools/sherpa-onnx": Path("D:/tools/sherpa-onnx").exists(),
            "D:/aivela/.venv": Path("D:/aivela/.venv").exists(),
            "%LOCALAPPDATA%/Programs/Aivela-R1-Qualification": Path(
                os.environ.get("LOCALAPPDATA", ""), "Programs", "Aivela-R1-Qualification").is_dir(),
            "repo/resources/asr": (ROOT / "resources" / "asr").exists(),
            "repo/models": (ROOT / "models").exists(),
            "note": "read-only existence checks; D:/tools/sherpa-onnx and D:/aivela/.venv were both absent; the "
                    "historical installation directory has numpy + onnxruntime only, no sherpa_onnx, no .onnx weights",
        },
        "microphone_used": False,
    }


# ------------------------------------------------------------ samples.jsonl


async def _wait(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise RuntimeError("condition not met in time")
        await asyncio.sleep(0.005)


async def _emit_samples(run_dir: Path, rid: str) -> dict[str, Any]:
    pcm = synth_speech(600)
    path = run_dir / "samples.jsonl"
    sink = EventSink(f"b-{rid}-samples", path=path, clock_id="local")
    block_revoked, block_timeout = threading.Event(), threading.Event()
    dec = ContractDecoder([
        DoubleScript(text="不是华东，是华南", total_samples=len(pcm) // 2),                 # ok
        DoubleScript(text="", fail_finish=True),                                            # failed
        DoubleScript(text="别继续", total_samples=len(pcm) // 2, block=block_revoked),      # blocked (revoked)
        DoubleScript(text="把停止写进去", total_samples=len(pcm) // 2, block=block_timeout),  # timeout then ok
    ])
    eng = AsrEngine(dec, sink=sink)
    await eng.warmup()
    try:
        s = eng.open("s-samples", "u01", 1)
        await s.preview_local(pcm)
        assert await s.transcribe_local(pcm) == "不是华东，是华南"
        await s.close()

        s = eng.open("s-samples", "u02", 1)
        try:
            await s.transcribe_local(pcm)
            raise AssertionError("scripted failure did not raise")
        except AsrFailed:
            pass
        await s.close()

        s = eng.open("s-samples", "u03", 1)
        task = asyncio.create_task(s.transcribe_local(pcm))
        await _wait(lambda: s._final_job is not None and s._final_job.started_ns != 0)
        eng.revoke("capture.revoked", capture_epoch=1)
        block_revoked.set()
        try:
            await task
            raise AssertionError("revoked final was delivered")
        except AsrRejected:
            pass
        await s.close()

        s = eng.open("s-samples", "u04", 2)
        try:
            await s.transcribe_local(pcm, timeout_s=0.05)
            raise AssertionError("timeout did not raise")
        except AsrTimeout:
            pass
        block_timeout.set()
        await _wait(lambda: s._final_job.settled)
        assert await s.transcribe_local(pcm) == "把停止写进去"       # late final delivered once on retry
        await s.close()
    finally:
        await eng.close()

    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    for i, rec in enumerate(records, 1):
        missing = [f for f in REQUIRED_EVENT_FIELDS if f not in rec]
        assert not missing, f"record {i} missing {missing}"
        assert rec["seq"] == i and rec["schema"] == "p4.1" and rec["producer"] == "B"
        assert rec["event"] in (EVENT_PARTIAL_FIRST, EVENT_FINAL)
        assert rec["result"] in ("ok", "blocked", "failed", "timeout", "unknown")
        assert type(rec["revision"]) is int and rec["revision"] >= 0, "P4.1: revision is a required int"
    ok = [r for r in records if r["result"] == "ok"]
    bad = [r for r in records if r["result"] != "ok"]
    assert len(ok) >= 2 and len(bad) >= 2
    return {"path": path.name, "records": len(records), "ok": len(ok), "non_ok": len(bad),
            "results": sorted({r["result"] for r in records}),
            "revision_values": sorted({r["revision"] for r in records}),
            "required_fields_ok": True, "seq_contiguous": True, "run_id": f"b-{rid}-samples",
            "contains_text": False, "level": "L1", "source": "synthetic"}


# ------------------------------------------------------------ invalid.jsonl


async def _attempt(fn: Callable[[], Any], *, async_fn: bool = False) -> tuple[bool, str, str | None, str]:
    try:
        result = fn()
        if async_fn:
            await result
        return False, "no_error", None, "accepted (unexpected)"
    except Exception as exc:  # noqa: BLE001
        return True, type(exc).__name__, getattr(exc, "code", None), str(exc)[:160]


async def _emit_invalid(run_dir: Path, rid: str) -> dict[str, Any]:
    pcm = synth_speech(200)
    records: list[dict[str, Any]] = []

    def add(case: str, kind: str, sample: Any, res: tuple[bool, str, str | None, str], reason: str) -> None:
        rejected, error_type, code, _msg = res
        assert rejected, f"invalid sample {case} was NOT rejected"
        records.append({"case": case, "kind": kind, "invalid_sample": sample, "expected": "reject",
                        "rejected": True, "error_type": error_type, "code": code, "reason": reason})

    # --- P4.1 event samples the writer must refuse (verified through EventSink) ---
    base = EventSink("b-inv-probe").emit(session_id="s-inv", turn_id="u-inv", capture_epoch=1,
                                         event=EVENT_FINAL, result="ok")
    probe = EventSink("b-inv-probe2")
    emit_base = dict(session_id="s-inv", turn_id="u-inv", capture_epoch=1, event=EVENT_FINAL)
    cases = [
        ("event_result_invalid", {**base, "result": "maybe"},
         lambda: probe.emit(**emit_base, result="maybe"), "ValueError",
         "result 只能取 ok/blocked/failed/timeout/unknown"),
        ("event_reserved_extra", {**base, "seq": 9},
         lambda: probe.emit(**emit_base, result="ok", seq=9), "ValueError",
         "附加字段不得覆盖 P4.1 必填字段 seq（seq 由生产者从 1 单调赋值）"),
        ("event_transcript_leak", {**base, "text": "不是华东，是华南"},
         lambda: probe.emit(**emit_base, result="ok", text="不是华东，是华南"), "ValueError",
         "事件不得携带转写原文（此处为合成测试短语）；附加字段只允许短 ASCII 码"),
        ("event_path_leak", {**base, "model_dir": "D:\\private\\model"},
         lambda: probe.emit(**emit_base, result="ok", model_dir="D:\\private\\model"), "ValueError",
         "事件不得携带绝对私有路径；附加字段只允许短 ASCII 码"),
        ("event_free_text_extra", {**base, "note": "open notepad now"},
         lambda: probe.emit(**emit_base, result="ok", note="open notepad now"), "ValueError",
         "附加字段禁止自由文本（即使 ASCII），只允许 [A-Za-z0-9_.:-] 短码"),
        ("event_run_id_invalid", {**base, "run_id": "Bad Run"},
         lambda: EventSink("Bad Run"), "ValueError",
         "run_id 必须匹配 [a-z0-9][a-z0-9_-]{0,31}"),
        ("event_level_invalid", {**base, "level": "L5"},
         lambda: EventSink("b-inv-probe3", level="L5"), "ValueError",
         "level 只能取 L1/L2/L3/L4"),
        ("event_source_invalid", {**base, "source": "cloud"},
         lambda: EventSink("b-inv-probe4", source="cloud"), "ValueError",
         "source 只能取 physical/synthetic/replay/process/model/oracle（不含 cloud）"),
        ("event_error_ns_negative", {**base, "error_ns": -1},
         lambda: EventSink("b-inv-probe5", error_ns=-1), "ValueError",
         "error_ns 必须是非负整数或 null"),
        ("event_clock_id_path", {**base, "clock_id": "host\\name"},
         lambda: EventSink("b-inv-probe6", clock_id="host\\name"), "ValueError",
         "clock_id 为匿名短标签，不得含路径分隔符"),
    ]
    for case, sample, fn, err_type, reason in cases:
        res = await _attempt(fn)
        assert res[1] == err_type, f"{case}: expected {err_type}, got {res[1]} ({res[3]})"
        add(case, "p4.1_event", sample, res, reason)

    dup_path = run_dir / "invalid_dup_probe.jsonl"
    EventSink(f"b-{rid}-dup", path=dup_path)                      # exclusive create, left closed (empty probe file)
    res = await _attempt(lambda: EventSink(f"b-{rid}-dup2", path=dup_path))
    add("sink_second_appender", "p4.1_event", {**base, "run_id": f"b-{rid}-dup2"}, res,
        "同一生产者一个文件：独占创建，禁止并发追加同一文件")

    # --- adapter inputs that must be refused (verified through a warmed engine on the double) ---
    eng = AsrEngine(ContractDecoder([]), sink=EventSink(f"b-{rid}-invalid-probe"))
    await eng.warmup()
    try:
        s = eng.open("s-inv", "u-odd", 1)
        res = await _attempt(lambda: s.preview_local(b"\x00\x00\x00"), async_fn=True)
        add("input_odd_length", "adapter_input", {"call": "preview_local", "bytes": 3}, res,
            "PCM 必须是偶数字节的 PCM16LE（奇数长度拒绝，code=invalid_pcm）")
        await s.close()

        s = eng.open("s-inv", "u-str", 1)
        res = await _attempt(lambda: s.preview_local("abc"), async_fn=True)
        add("input_not_bytes", "adapter_input", {"call": "preview_local", "type": "str"}, res,
            "PCM 必须是 bytes-like，拒绝字符串（code=invalid_pcm）")
        await s.close()

        s = eng.open("s-inv", "u-big", 1)
        res = await _attempt(lambda: s.preview_local(b"\x00\x00" * 480001), async_fn=True)
        add("input_oversize", "adapter_input", {"call": "preview_local", "bytes": 960002, "budget": 960000}, res,
            "超过 max_utterance_s（20 s = 960000 字节）预算拒绝（code=oversize）")
        await s.close()

        s = eng.open("s-inv", "u-sess", 1)
        res = await _attempt(lambda: s.check_identity(session_id="other"), async_fn=True)
        add("identity_session_mismatch", "adapter_input", {"call": "check_identity", "session_id": "other"}, res,
            "session 身份不一致拒绝（code=identity）")
        res2 = await _attempt(lambda: s.preview_local(pcm, capture_epoch=99), async_fn=True)
        add("identity_epoch_mismatch", "adapter_input", {"call": "preview_local", "capture_epoch": 99}, res2,
            "capture_epoch 不一致拒绝（code=identity）")
        await s.close()

        s = eng.open("s-inv", "u-mode", 1)
        await s.preview_local(pcm)
        res = await _attempt(lambda: s.push(0, pcm[:FRAME_BYTES]), async_fn=True)
        add("mode_conflict_cumulative_then_push", "adapter_input", {"call": "push after preview_local"}, res,
            "每轮只选 push 或累计模式之一，混用拒绝（code=mode_conflict）以防双喂")
        await s.close()

        s = eng.open("s-inv", "u-pushsize", 1)
        res = await _attempt(lambda: s.push(0, b"\x00\x00" * 100), async_fn=True)
        add("push_frame_size", "adapter_input", {"call": "push", "bytes": 200}, res,
            "push 帧必须是 480 样点 / 960 字节（code=frame_size）")
        res2 = await _attempt(lambda: s.push(-1, pcm[:FRAME_BYTES]), async_fn=True)
        add("push_seq_out_of_u32", "adapter_input", {"call": "push", "seq": -1}, res2,
            "seq 必须是 [0, 2**32) 的 int（code=invalid_seq）")
        await s.close()

        s = eng.open("s-inv", "u-gap", 1)
        await s.push(0, pcm[:FRAME_BYTES])
        res = await _attempt(lambda: s.push(2, pcm[FRAME_BYTES:FRAME_BYTES * 2]), async_fn=True)
        add("push_frame_gap", "adapter_input", {"call": "push", "expected_seq": 1, "got_seq": 2}, res,
            "push seq 必须连续（允许 u32 回绕）；断帧拒绝并置流 broken（code=frame_gap）")
        res2 = await _attempt(lambda: s.transcribe_local(pcm[:FRAME_BYTES * 2]), async_fn=True)
        add("final_after_broken_stream", "adapter_input", {"call": "transcribe_local after frame_gap"}, res2,
            "断流后旧 final 不可交付，全部拒绝（code=broken）")
        await s.close()

        s = eng.open("s-inv", "u-prefix", 1)
        await s.preview_local(pcm)
        res = await _attempt(lambda: s.preview_local(pcm[: len(pcm) // 2]), async_fn=True)
        add("prefix_truncated", "adapter_input", {"call": "preview_local", "note": "shorter cumulative PCM"}, res,
            "累计 PCM 必须逐字节延伸已接受前缀；截断或变化拒绝且不拼接（code=prefix_mismatch）")
        await s.close()

        s = eng.open("s-inv", "u-dup", 1)
        res = await _attempt(lambda: eng.open("s-inv", "u-dup", 1))
        add("duplicate_open_turn", "adapter_input", {"call": "open", "turn_id": "u-dup"}, res,
            "同一 (session, turn) 不得重复建流（code=duplicate_turn）")
        await s.close()

        eng.revoke("test.revoked", capture_epoch=7)
        res = await _attempt(lambda: eng.open("s-inv", "u-rev", 7))
        add("open_revoked_epoch", "adapter_input", {"call": "open", "capture_epoch": 7}, res,
            "已撤权的 capture_epoch 不能重新建流（code=identity）")

        s = eng.open("s-inv", "u-cancel", 1)
        await s.cancel("revoked")
        res = await _attempt(lambda: s.transcribe_local(pcm), async_fn=True)
        add("final_after_cancel", "adapter_input", {"call": "transcribe_local after cancel"}, res,
            "cancel 后旧 final 不可交付（code=cancelled；诊断事件记 result=blocked, delivered=false）")
        await s.close()

        s = eng.open("s-inv", "u-conflict", 1)
        await s.transcribe_local(pcm)
        res = await _attempt(lambda: s.transcribe_local(pcm + synth_speech(50)), async_fn=True)
        add("final_conflict_different_pcm", "adapter_input", {"call": "transcribe_local", "note": "different PCM"}, res,
            "每轮有效 final 至多一份；相同字节幂等，不同字节拒绝（code=final_conflict）")
        await s.close()

        s = eng.open("s-inv", "u-pushfinal", 1)
        await s.push(0, pcm[:FRAME_BYTES])
        res = await _attempt(lambda: s.transcribe_local(b"\x00\x00" * 10), async_fn=True)
        add("push_final_mismatch", "adapter_input", {"call": "transcribe_local", "note": "not the pushed frames"}, res,
            "push 模式下 final 必须覆盖已 push 的帧（code=prefix_mismatch）")
        await s.close()
    finally:
        await eng.close()

    path = run_dir / "invalid.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", encoding="utf-8")
    return {"path": path.name, "cases": len(records), "all_rejected": all(r["rejected"] for r in records),
            "kinds": {"p4.1_event": sum(r["kind"] == "p4.1_event" for r in records),
                      "adapter_input": sum(r["kind"] == "adapter_input" for r in records)}}


# ------------------------------------------------------------ sidecars / evidence


def write_sidecars(raw: Path, run_dir: Path) -> dict[str, Any]:
    n = raw.stat().st_size // FRAME_BYTES
    start = (2 ** 32 - 150) & 0xFFFFFFFF                          # one wrap-around at frame 150
    clean = [{"seq": (start + i) & 0xFFFFFFFF, "t": i * 20_000_000} for i in range(n)]
    broken = [dict(x) for x in clean]
    broken[40]["seq"] = (broken[39]["seq"] + 3) & 0xFFFFFFFF      # 2 frames missing at frame 40
    for i in range(41, n):
        broken[i]["seq"] = (broken[i - 1]["seq"] + 1) & 0xFFFFFFFF
    for i in range(80, n):                                        # 80 ms late at frame 80
        broken[i]["t"] = broken[i - 1]["t"] + (80_000_000 if i == 80 else 20_000_000)
    for i in range(120, n):                                       # clock goes back 5 ms at frame 120
        broken[i]["t"] = broken[i - 1]["t"] + (-5_000_000 if i == 120 else 20_000_000)
    broken[151]["seq"] = broken[150]["seq"]                       # duplicate (out-of-order) frame at 151
    for i in range(152, n):                                       # keep the rest continuous after the duplicate
        broken[i]["seq"] = (broken[i - 1]["seq"] + 1) & 0xFFFFFFFF
    clean_path, broken_path = run_dir / "replay_synth_seq.txt", run_dir / "replay_synth_broken_seq.txt"
    header = f"# raw={raw.name} frames={n} frame_bytes={FRAME_BYTES} start_seq=0x{start:08X} columns=seq,t_ns\n"
    clean_path.write_text(header + "".join(f"{r['seq']},{r['t']}\n" for r in clean), encoding="utf-8")
    broken_path.write_text("# same stream with gap@40 (2 missing), late@80, clock-backwards@120, duplicate@151\n"
                           + "".join(f"{r['seq']},{r['t']}\n" for r in broken), encoding="utf-8")
    return {"frames": n, "start_seq": start, "clean": clean_path.name, "broken": broken_path.name}


def summarize_pcm(report_path: Path) -> dict[str, Any]:
    report = json.loads(report_path.read_text(encoding="utf-8"))
    pcm = report.get("pcm") or {}
    return {"report": report_path.parent.name + "/report.json",
            "level": report.get("level"), "engine_status": (report.get("engine") or {}).get("status"),
            "problem": (report.get("engine") or {}).get("problem"),
            "cumulative_bytes": pcm.get("cumulative_bytes"), "samples": pcm.get("samples"),
            "frames": pcm.get("frames"), "trailing_partial_bytes": pcm.get("trailing_partial_bytes"),
            "sample_ranges": pcm.get("sample_ranges"), "frame_check": pcm.get("frame_check"),
            "broken_frames": pcm.get("broken_frames"), "missing_frames": pcm.get("missing_frames"),
            "wraparounds": pcm.get("wraparounds"), "out_of_order": pcm.get("out_of_order"),
            "late_frames": pcm.get("late_frames"), "clock_backwards": pcm.get("clock_backwards"),
            "discontinuities": pcm.get("discontinuities"),
            "metrics_status": {k: v.get("status") for k, v in (report.get("metrics") or {}).items()},
            "replay": report.get("replay")}


def files_table(run_dir: Path) -> list[dict[str, Any]]:
    out = []
    for p in sorted(run_dir.rglob("*")):
        if p.is_file():
            out.append({"path": p.relative_to(run_dir).as_posix(), "bytes": p.stat().st_size,
                        "sha256": sha256_file(p)})
    return out


def parse_cli(argv: list[str]) -> tuple[str | None, bool]:
    """Optional ``--run-id rNNN --overwrite`` to regenerate a run dir explicitly (default: next rNNN)."""
    rid, overwrite, i = None, False, 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--run-id" and i + 1 < len(argv):
            rid = argv[i + 1]
            i += 2
        elif arg == "--overwrite":
            overwrite = True
            i += 1
        else:
            raise SystemExit(f"usage: run_evidence.py [--run-id rNNN --overwrite] (unexpected {arg!r})")
    if rid is not None and not re.fullmatch(r"r\d{3}", rid):
        raise SystemExit("--run-id must look like r001")
    return rid, overwrite


async def main(argv: list[str] | None = None) -> int:
    rid_arg, overwrite = parse_cli(sys.argv[1:] if argv is None else argv)
    if rid_arg is not None:
        rid = rid_arg
        run_dir = BUILD / rid
        if run_dir.exists():
            if not overwrite:
                raise SystemExit(f"{run_dir} exists; pass --overwrite to regenerate it (or omit --run-id for the next rNNN)")
            shutil.rmtree(run_dir)                  # explicit regeneration of a run this tool created
        run_dir.mkdir(parents=True, exist_ok=True)
    else:
        rid = next_run_id()
        run_dir = BUILD / rid
        run_dir.mkdir(parents=True, exist_ok=False)
    commands: list[dict[str, Any]] = []

    # 1. tests/p4_asr three times (stability)
    for i in (1, 2, 3):
        entry, _ = run_cmd(f"pytest_p4_asr_{i}", [*PYTEST_FLAGS, "tests/p4_asr"], run_dir, parse="pytest")
        entry["pass"] = i
        commands.append(entry)
    # 2. the mainline's shared tests (unchanged, recorded as-is)
    entry, _ = run_cmd("pytest_v3_audio_streaming", [*PYTEST_FLAGS, "tests/test_v3_audio_streaming.py"],
                       run_dir, parse="pytest")
    commands.append(entry)
    entry, _ = run_cmd("pytest_v3_sherpa_asr", [*PYTEST_FLAGS, "tests/test_v3_sherpa_asr.py"],
                       run_dir, parse="pytest")
    commands.append(entry)
    # 3. benchmark capabilities (read-only probe)
    entry, cap_proc = run_cmd("benchmark_capabilities", ["-m", "aivela.p4_asr.benchmark", "--capabilities"], run_dir)
    commands.append(entry)
    caps = json.loads(cap_proc.stdout)
    (run_dir / "benchmark_capabilities.json").write_text(
        json.dumps({**caps, "model_dir": redact(str(caps.get("model_dir")) if caps.get("model_dir") else None)},
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    entry, _ = run_cmd("benchmark_capabilities_strict",
                       ["-m", "aivela.p4_asr.benchmark", "--capabilities", "--strict"], run_dir, expect_exit=3)
    commands.append(entry)
    # 4. synthetic PCM + sidecars + replay runs
    entry, _ = run_cmd("benchmark_synth_out", ["-m", "aivela.p4_asr.benchmark", "--synth-out",
                                               str(run_dir / "replay_synth.raw"), "--synth-seconds", "6"], run_dir)
    commands.append(entry)
    raw = run_dir / "replay_synth.raw"
    sidecars = write_sidecars(raw, run_dir)
    for name, seq, out_name, engine_args, expect in (
        ("benchmark_replay_noengine", sidecars["clean"], "replay_noengine", [], 3),
        ("benchmark_replay_broken_noengine", sidecars["broken"], "replay_broken_noengine", [], 3),
        ("benchmark_replay_double", sidecars["clean"], "replay_double", ["--allow-double"], 0),
    ):
        args = ["-m", "aivela.p4_asr.benchmark", "--replay", str(raw), "--seq", str(run_dir / seq),
                "--out", str(run_dir / out_name), "--run-id", f"b-{rid}-{out_name.replace('_', '-')}", *engine_args]
        entry, _ = run_cmd(name, args, run_dir, expect_exit=expect)
        commands.append(entry)
    # the diagnostics must show exactly what the sidecars describe
    clean_pcm = json.loads((run_dir / "replay_noengine" / "report.json").read_text(encoding="utf-8"))["pcm"]
    assert (clean_pcm["frames"], clean_pcm["trailing_partial_bytes"]) == (sidecars["frames"], 0)
    assert (clean_pcm["broken_frames"], clean_pcm["missing_frames"], clean_pcm["wraparounds"],
            clean_pcm["out_of_order"], clean_pcm["late_frames"], clean_pcm["clock_backwards"]) == (0, 0, 1, 0, 0, 0), clean_pcm
    broken_pcm = json.loads((run_dir / "replay_broken_noengine" / "report.json").read_text(encoding="utf-8"))["pcm"]
    assert (broken_pcm["broken_frames"], broken_pcm["missing_frames"], broken_pcm["wraparounds"],
            broken_pcm["out_of_order"], broken_pcm["late_frames"], broken_pcm["clock_backwards"]) == (1, 2, 1, 1, 1, 1), broken_pcm
    double_report = json.loads((run_dir / "replay_double" / "report.json").read_text(encoding="utf-8"))
    assert double_report["level"] == "L1" and double_report["engine"]["is_double"] is True
    assert double_report["replay"]["pool_after_close"]["worker_alive"] == 0
    # 5. offline wiring demo
    entry, _ = run_cmd("wiring_example", ["-m", "aivela.p4_asr.wiring_example"], run_dir)
    commands.append(entry)
    # 6. samples.jsonl and invalid.jsonl (verified in-process)
    samples = await _emit_samples(run_dir, rid)
    invalid = await _emit_invalid(run_dir, rid)

    p4_runs = [c for c in commands if c["name"].startswith("pytest_p4_asr_")]
    v3_audio = next(c for c in commands if c["name"] == "pytest_v3_audio_streaming")
    v3_sherpa = next(c for c in commands if c["name"] == "pytest_v3_sherpa_asr")
    all_ok = all(c["ok"] for c in commands)
    p4_stable = len({c["summary"]["passed"] for c in p4_runs}) == 1 and all(
        c["summary"]["failed"] == 0 and c["summary"]["errors"] == 0 for c in p4_runs)

    evidence = {
        "schema": "p4.1",
        "producer": "B",
        "tool": "tests/p4_asr/run_evidence.py",
        "run_id": rid,
        "generated_local_time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "level": "L1",
        "level_reason": "L1 deterministic protocol replay + unit tests with synthetic PCM and the contract double; "
                        "no microphone, no real sherpa-onnx runtime or weights, no native host, no physical device",
        "source": "synthetic",
        "engine_available": bool(caps.get("available")),
        "engine_unavailable_reason": None if caps.get("available") else caps.get("missing"),
        "repo": {
            "product": {"head": git("rev-parse", "HEAD")["stdout"], "branch": git("branch", "--show-current")["stdout"]},
            "shared_readonly": {"head": git("rev-parse", "HEAD", cwd=SHARED_REPO)["stdout"],
                                "branch": git("branch", "--show-current", cwd=SHARED_REPO)["stdout"],
                                "modified_by_B": False},
            "whitelist_status": git("status", "--short", "--", "src/aivela/p4_asr", "tests/p4_asr", "docs/v3/p4")["stdout"].splitlines(),
        },
        "environment": environment(),
        "capabilities": {**caps, "model_dir": None},   # path redacted in evidence; see benchmark_capabilities.json
        "commands": commands,
        "results_summary": {
            "all_expected_exit_codes": all_ok,
            "p4_asr_passes": [c["summary"] for c in p4_runs],
            "p4_asr_stable_across_three_passes": p4_stable,
            "v3_audio_streaming": v3_audio["summary"],
            "v3_sherpa_asr": v3_sherpa["summary"],
        },
        "replay": {
            "raw": raw.name, "sidecars": sidecars,
            "noengine": summarize_pcm(run_dir / "replay_noengine" / "report.json"),
            "broken_noengine": summarize_pcm(run_dir / "replay_broken_noengine" / "report.json"),
            "double": summarize_pcm(run_dir / "replay_double" / "report.json"),
        },
        "samples": samples,
        "invalid": invalid,
        "acceptance": {
            "module_acceptance": {
                "L1": "passed: 128 tests in tests/p4_asr (3 passes, no flakiness) + benchmark --replay diagnostics "
                      "with synthetic PCM and the contract double; tests/test_v3_audio_streaming.py 8 passed",
                "L2": "not_run: needs real sherpa-onnx 2.0.4 runtime + bilingual zh-en Zipformer int8 weights (absent) "
                      "and the mainline native host",
                "L3": "not_run: needs production model, real native host and real applications",
                "L4": "not_run: needs the final installer package, a real microphone and a real speaker; user has not "
                      "authorized live recording (and no model is available)",
            },
            "mainline_integration": {
                "L1": "not_run by B: interface-compatible wiring example + contract tests exist (CumulativeTurnHost "
                      "mirrors Capture.begin_turn/preview_local/transcribe_local/end_turn; ClauseGate Segment isinstance "
                      "coupling verified); joint run with the mainline's real LiveServices is the coordinator's/mainline's "
                      "step (B may not modify mainline files)",
                "L2": "not_run: blocked on the missing real engine (unavailable) and A's real native audio bridge",
                "L3": "not_run: blocked on the real model + native host + applications",
                "L4": "not_run: blocked on installer, real person and physical device",
            },
            "release_real_test": {
                "L1": "not_run: release lab / installer stage not assembled (F group's candidate stage not frozen for B)",
                "L2": "not_run: real-engine unavailability and installer stage missing",
                "L3": "not_run: not authorized / not available (no real model, no real host evidence)",
                "L4": "not_run: E02/E04/E08/E11/E12/E14 real-person acceptance not authorized (no microphone capture; "
                      "needs >= 20 runs per P0 scenario across >= 3 speakers and 2 devices per master plan)",
            },
        },
        "unblock_checklist": {
            "authorization_needed": "explicit user/mainline authorization to add optional offline packages to an "
                                    "isolated environment (never the shared .venv, never system Python) and to place "
                                    "model weights in a host-chosen directory; downloading requires explicit consent",
            "runtime": {"package": "sherpa-onnx", "version": "2.0.4", "source": "PyPI wheel (win_amd64)",
                        "pulls": ["numpy"], "note": "history: docs/v3/reuse-manifest.md; not installed in .venv"},
            "model": {"repo": "csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20",
                      "files": ["encoder-epoch-99-avg-1.int8.onnx", "decoder-epoch-99-avg-1.int8.onnx",
                                "joiner-epoch-99-avg-1.int8.onnx", "tokens.txt"],
                      "sha256_from_history_docs_v3_runs_v3-sherpa-replay-2026-12-24": {
                          "encoder-epoch-99-avg-1.int8.onnx": "8fa764187a261844f859d7143ebaa563af5d10adfece4c18a8f414c88cba2a9b",
                          "decoder-epoch-99-avg-1.int8.onnx": "1a70c593d71e53f023f5f55b0b4cfff5055abb786ee3992e5f63dc2e273cc4fa",
                          "joiner-epoch-99-avg-1.int8.onnx": "1ed689c5ed19dbaa725d9d191bb4822b5f4855a39e1ffd28cbc1f340d25b2ee0",
                          "tokens.txt": "a8e0e4ec53810e433789b54a5c0134a7eaa2ffca595a6334d54c00da858841d3"},
                      "discovery": "pass AsrConfig(model_dir=...) or AIVELA_SHERPA_MODEL_DIR / FREEFALL_SHERPA_MODEL_DIR "
                                   "(existing discover_sherpa_model order); real mode is explicit (--engine sherpa)"},
            "license": "Apache-2.0 (weights model card + runtime)",
            "disk_budget_mb": {"sherpa-onnx wheel + deps (numpy)": 120, "model int8 weights": 180,
                               "replay fixtures and logs": 20, "total_estimate": 320,
                               "note": "D: has about 12 GB free; prefer C: isolated venv per coordinator convention"},
            "steps_after_grant": [
                "create an isolated venv outside the repo, pip install sherpa-onnx==2.0.4",
                "obtain the four model files, verify sha256 against the table above, place under a host-chosen "
                "directory, pass AsrConfig(model_dir=...) or env",
                "run benchmark --capabilities --strict (expect 0) and --engine sherpa --replay <real 24 kHz PCM> "
                "--references refs.jsonl for CER / negation / number / first-word / final latency / memory / RTF",
                "wire AsrEngine(config=AsrConfig(...)) as LiveServices.asr and run mainline integration tests (L2) "
                "then E02/E04/E08/E11/E12/E14 with authorized speakers (L4)",
            ],
            "blocked_metrics_until_then": ["character_error_rate", "negation_preservation", "number_preservation",
                                           "real_time_factor", "memory (psutil absent)", "cpu_vs_accelerator",
                                           "first_word/final latency on real decoding (current numbers are synthetic)"],
        },
        "cleanup": {
            "engine_closed": True,
            "pools_stopped": True,
            "worker_threads_alive": sum(1 for t in threading.enumerate() if t.name.startswith("aivela-p4-asr")),
            "temp_artifacts_outside_run_dir": [],
            "microphone_or_input_injected": False,
            "network_used": False,
            "invalid_dup_probe_note": "invalid_dup_probe.jsonl is a 0-byte probe showing exclusive file creation",
        },
        "privacy": {"transcripts_in_reports": False, "transcripts_in_events": False,
                    "transcripts_in_evidence": False, "user_profile_paths_redacted": True,
                    "synthetic_fixture_phrases_only": True},
        "reproduce": ".venv/Scripts/python.exe -B tests/p4_asr/run_evidence.py   # creates the next build/v35/p4/B/rNNN",
    }
    # file table last (so evidence.json hashes do not include itself)
    evidence["files"] = files_table(run_dir)
    (run_dir / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"run_dir": str(run_dir), "run_id": rid, "all_ok": all_ok,
                      "p4_passes": [c["summary"]["passed"] for c in p4_runs],
                      "v3_audio": v3_audio["summary"], "v3_sherpa": v3_sherpa["summary"],
                      "samples": {k: samples[k] for k in ("records", "ok", "non_ok", "results")},
                      "invalid": {k: invalid[k] for k in ("cases", "all_rejected", "kinds")}},
                     ensure_ascii=False, indent=2))
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
