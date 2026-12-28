"""P4.1 producer B - benchmark and raw stream diagnostics (L1: synthetic PCM, contract double)."""

from __future__ import annotations

import importlib.util
import json

import pytest

from aivela.p4_asr import EVENT_FINAL, EVENT_PARTIAL_FIRST, AsrEngine, ContractDecoder, DoubleScript, EventSink
from aivela.p4_asr import benchmark as bm
from p4_async_helpers import run
from p4_asr_samples import FRAME_BYTES, U32_MASK, audible, frames, speech_like

from test_p4_asr_events import validate_records

HAS_SHERPA = importlib.util.find_spec("sherpa_onnx") is not None


# ------------------------------------------------------------- capabilities


def test_capabilities_cli_prints_a_truthful_probe(capsys):
    code = bm.main(["--capabilities"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["schema"] == "p4.1" and out["producer"] == "B"
    assert out["sherpa_onnx_installed"] is HAS_SHERPA
    assert out["available"] is (HAS_SHERPA and out["model_available"])
    assert "network" in out and out["network"].startswith("none")
    assert out["contract_double"]["test_only"] is True


@pytest.mark.skipif(HAS_SHERPA, reason="sherpa-onnx is installed here")
def test_capabilities_strict_exits_unavailable_on_this_machine(capsys):
    capsys.readouterr()
    assert bm.main(["--capabilities", "--strict"]) == 3


def test_capabilities_report_missing_items_explicitly(capsys):
    bm.main(["--capabilities"])
    out = json.loads(capsys.readouterr().out)
    if not out["sherpa_onnx_installed"]:
        assert "sherpa_onnx" in out["missing"]
    if not out["model_available"]:
        assert "model" in out["missing"]
    assert out["reason"] == ("ready" if out["available"] else "unavailable")


# ------------------------------------------------------------- synthetic PCM


def test_synth_pcm_is_deterministic_and_segmentable():
    a, b = bm.synth_pcm(seconds=2.0), bm.synth_pcm(seconds=2.0)
    assert a == b and len(a) == 2 * 24000 * 2
    plan = (("silence", 0.5, 0.0), ("speech", 1.0, 0.3), ("silence", 0.8, 0.0), ("speech", 1.0, 0.3), ("silence", 0.8, 0.0))
    pcm = bm.synth_pcm(plan=plan)
    assert audible(pcm[int(0.6 * 48000):int(1.4 * 48000)])
    assert not audible(pcm[: int(0.4 * 48000)]) and not audible(pcm[int(1.6 * 48000):int(2.2 * 48000)])
    assert bm.synth_pcm(plan=(("noise", 0.2, 0.2),)) != bm.synth_pcm(plan=(("noise", 0.2, 0.2),), seed=99)


def test_synth_out_writes_raw_pcm16(tmp_path, capsys):
    path = tmp_path / "synth.raw"
    assert bm.main(["--synth-out", str(path), "--synth-seconds", "1.5"]) == 0
    out = json.loads(capsys.readouterr().out)
    data = path.read_bytes()
    assert out["bytes"] == len(data) == 72000 and out["samples"] == 36000 and out["rate"] == 24000
    assert "Users" not in out["written"] and "\\" not in out["written"].split("%")[0]   # profile path redacted


# ------------------------------------------------------------- stream diagnostics


def test_stream_diagnostics_without_sidecar_say_unavailable():
    d = bm.analyze_raw_stream(speech_like(1000) + b"\x01")
    out = d.as_dict()
    assert out["cumulative_bytes"] == 48001 and out["samples"] == 24000 and out["frames"] == 50
    assert out["trailing_partial_bytes"] == 1 and out["sample_ranges"] == [[0, 24000]]
    assert out["duration_ms"] == pytest.approx(1000.0)
    assert out["frame_check"].startswith("unavailable")
    assert out["broken_frames"] is None and out["wraparounds"] is None and out["late_frames"] is None


def test_stream_diagnostics_detect_gap_wrap_out_of_order_and_late():
    pcm = speech_like(2000)
    n = len(pcm) // FRAME_BYTES
    seqs = [(1000 + i) & U32_MASK for i in range(n)]
    times = [i * 20_000_000 for i in range(n)]
    clean = bm.analyze_raw_stream(pcm, seqs=seqs, times_ns=times)
    assert (clean.broken_frames, clean.wraparounds, clean.out_of_order, clean.late_frames) == (0, 0, 0, 0)
    # start near 2**32 so a genuine wrap-around occurs and must NOT count as a gap
    wrap_seqs = [(U32_MASK - 3 + i) & U32_MASK for i in range(n)]
    wrap = bm.analyze_raw_stream(pcm, seqs=wrap_seqs, times_ns=times)
    assert wrap.wraparounds == 1 and wrap.broken_frames == 0
    gapped = list(wrap_seqs)
    gapped[10] = (gapped[9] + 4) & U32_MASK                   # three frames missing
    for i in range(11, n):
        gapped[i] = (gapped[i - 1] + 1) & U32_MASK
    d = bm.analyze_raw_stream(pcm, seqs=gapped, times_ns=times)
    assert d.broken_frames == 1 and d.missing_frames == 3
    assert d.discontinuities[0]["kind"] == "gap" and d.discontinuities[0]["sample"] == 10 * 480
    late_times = list(times)
    late_times[20] = times[19] + 80_000_000                   # 80 ms after the previous frame: late
    for i in range(21, n):
        late_times[i] = late_times[i - 1] + 20_000_000
    back = list(late_times)
    back[30] = back[29] - 5_000_000                           # clock went backwards
    d2 = bm.analyze_raw_stream(pcm, seqs=seqs, times_ns=back)
    # one genuine late frame, plus the frame after the backwards jump (its gap is 45 ms: 20 + 25)
    assert d2.late_frames == 2 and d2.clock_backwards == 1
    assert sum(1 for x in d2.discontinuities if x["kind"] == "late") == 2
    reordered = list(seqs)
    reordered[15], reordered[16] = reordered[16], reordered[15]
    d3 = bm.analyze_raw_stream(pcm, seqs=reordered, times_ns=times)
    assert d3.out_of_order >= 1
    with pytest.raises(ValueError):
        bm.analyze_raw_stream(pcm, seqs=seqs[:-1])


def test_seq_sidecar_reader(tmp_path):
    side = tmp_path / "frames.txt"
    side.write_text("# frame sidecar\n1,1000\n2,21000\n\n3\n4,63000\n", encoding="utf-8")
    seqs, times = bm.read_seq_sidecar(str(side))
    assert seqs == [1, 2, 3, 4] and times == [1000, 21000, None, 63000]


# ------------------------------------------------------------- replay


def _double_engine(sink=None):
    scripts = [DoubleScript(text=t, total_samples=40000) for t in
               ("不是华东，是华南", "把 A03 改为 95 元", "别继续，等一下", "把停止写进去")]
    return AsrEngine(ContractDecoder(scripts), sink=sink)


def test_replay_emulates_the_mainline_calling_pattern():
    plan = (("silence", 0.5, 0.0), ("speech", 1.4, 0.3), ("silence", 0.8, 0.0), ("speech", 1.2, 0.3),
            ("silence", 0.8, 0.0))
    pcm = bm.synth_pcm(plan=plan)

    async def go():
        sink = EventSink("r-replay")
        eng = _double_engine(sink)
        await eng.warmup()
        out = await bm.replay(eng, pcm)
        await eng.close()
        return sink, out
    sink, out = run(go())
    assert len(out["utterances"]) == 2 and out["errors"] == [] and out["chunks"] == len(pcm) // FRAME_BYTES
    u1, u2 = out["utterances"]
    assert u1.final_ms is not None and u1.previews >= 1 and u1.code == "ok"
    assert u1.first_valid_audio_ms is not None and u1.first_valid_wall_ms is not None
    assert u2.text == "把 A03 改为 95 元"
    validate_records(sink.lines)
    assert {r["event"] for r in sink.lines} <= {EVENT_PARTIAL_FIRST, EVENT_FINAL}
    assert [r["turn_id"] for r in sink.lines if r["event"] == EVENT_FINAL] == ["u0001", "u0002"]


def test_replay_pool_has_no_backlog_after_close():
    pcm = bm.synth_pcm(seconds=3.0)

    async def go():
        eng = _double_engine()
        await eng.warmup()
        await bm.replay(eng, pcm)
        await eng.close()
        return eng.pool.snapshot()
    snap = run(go())
    assert snap["pending"] == 0 and snap["inflight"] == 0 and snap["worker_alive"] == 0 and snap["slots"] == 0


# ------------------------------------------------------------- CLI


def test_cli_replay_with_double_writes_report_and_events(tmp_path, capsys):
    raw = tmp_path / "a.raw"
    raw.write_bytes(bm.synth_pcm(plan=(("silence", 0.4, 0.0), ("speech", 1.2, 0.3), ("silence", 0.9, 0.0))))
    out = tmp_path / "out"
    code = bm.main(["--replay", str(raw), "--allow-double", "--out", str(out), "--run-id", "r01", "--strict"])
    capsys.readouterr()
    assert code == 0
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    events = [json.loads(line) for line in (out / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    validate_records(events)
    assert report["schema"] == "p4.1" and report["producer"] == "B" and report["run_id"] == "r01"
    assert report["level"] == "L1" and report["engine"]["is_double"] is True and report["source"] == "synthetic"
    assert "contract double" in report["level_reason"]
    assert report["pcm"]["cumulative_bytes"] == raw.stat().st_size and report["pcm"]["samples"] * 2 == raw.stat().st_size
    m = report["metrics"]
    for name in ("character_error_rate", "negation_preservation", "number_preservation", "real_time_factor"):
        assert m[name]["status"] == "unavailable" and m[name]["value"] is None and m[name]["reason"]
    for name in ("first_valid_word_ms", "final_after_endpoint_ms", "warmup_ms"):
        assert m[name]["status"] == "ok" and m[name]["synthetic"] is True
    assert m["memory"]["status"] == ("ok" if importlib.util.find_spec("psutil") else "unavailable")
    assert report["replay"]["pool_after_close"]["worker_alive"] == 0
    assert report["privacy"]["transcripts_included"] is False
    text = (out / "report.json").read_text(encoding="utf-8") + (out / "events.jsonl").read_text(encoding="utf-8")
    assert "不是华东" not in text and "95 元" not in text and "Users" not in text
    assert (out / "events.jsonl").read_text(encoding="utf-8").count("\n") == len(events) == report["replay"]["utterances"] * 2


@pytest.mark.skipif(HAS_SHERPA, reason="sherpa-onnx is installed here")
def test_cli_replay_without_engine_reports_unavailable(tmp_path, capsys):
    raw = tmp_path / "b.raw"
    raw.write_bytes(bm.synth_pcm(seconds=1.0))
    out = tmp_path / "out2"
    code = bm.main(["--replay", str(raw), "--out", str(out), "--run-id", "r02"])
    capsys.readouterr()
    assert code == 3
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["engine"]["status"] == "unavailable" and "sherpa_onnx" in report["engine"]["problem"]
    assert all(v["status"] == "unavailable" for v in report["metrics"].values())
    assert report["pcm"]["cumulative_bytes"] == raw.stat().st_size   # stream diagnostics still work
    assert (out / "events.jsonl").read_text(encoding="utf-8") == ""


def test_cli_replay_with_references_computes_a_labelled_self_check(tmp_path, capsys):
    raw = tmp_path / "c.raw"
    raw.write_bytes(bm.synth_pcm(plan=(("silence", 0.3, 0.0), ("speech", 1.0, 0.3), ("silence", 0.8, 0.0))))
    refs = tmp_path / "refs.jsonl"
    refs.write_text(json.dumps({"sample_id": "u0001", "ref": "不是华东，是华南"}) + "\n", encoding="utf-8")
    out = tmp_path / "out3"
    code = bm.main(["--replay", str(raw), "--allow-double", "--references", str(refs), "--out", str(out),
                    "--run-id", "r03", "--include-text"])
    capsys.readouterr()
    assert code == 0
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    check = report["metrics"]["quality_self_check"]
    assert check["cer"] == 0.0 and check["reference_chars"] == 7 and "synthetic" in check["note"]
    assert report["metrics"]["character_error_rate"]["status"] == "unavailable"   # a double is never a CER claim
    assert report["utterances_debug"][0]["text"] == "不是华东，是华南"              # only with --include-text


def test_cli_rejects_bad_arguments(tmp_path, capsys):
    with pytest.raises(SystemExit):
        bm.main(["--replay", str(tmp_path / "missing.raw"), "--run-id", "Bad Run"])
    with pytest.raises(SystemExit):
        bm.main([])
