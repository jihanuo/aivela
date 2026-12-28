"""P4.1 producer B - diagnostic events (L1): schema, privacy, sink behaviour."""

from __future__ import annotations

import asyncio
import json
import os
import threading

import pytest

from aivela.p4_asr import (
    EVENT_FINAL, EVENT_PARTIAL_FIRST, REQUIRED_EVENT_FIELDS, AsrEngine, AsrFailed, AsrRejected, AsrTimeout,
    ContractDecoder, DoubleScript, EventSink, event_code,
)
from p4_async_helpers import run, until
from p4_asr_samples import Scenario, silence, speech_like

TEXTS = ["不是华东，是华南", "别继续", "把停止写进去", "改为一万，不，一千"]


def validate_records(records: list[dict]) -> None:
    keys = set()
    prev = 0
    for rec in records:
        for field in REQUIRED_EVENT_FIELDS:
            assert field in rec, f"missing {field}"
        assert rec["schema"] == "p4.1" and rec["producer"] == "B"
        assert type(rec["seq"]) is int and rec["seq"] == prev + 1
        prev = rec["seq"]
        assert type(rec["t_ns"]) is int and rec["t_ns"] > 0
        assert rec["error_ns"] is None or (type(rec["error_ns"]) is int and rec["error_ns"] >= 0)
        assert rec["level"] in ("L1", "L2", "L3", "L4")
        assert rec["source"] in ("physical", "synthetic", "replay", "process", "model", "oracle")
        assert rec["result"] in ("ok", "blocked", "failed", "timeout", "unknown")
        assert rec["event"] in (EVENT_PARTIAL_FIRST, EVENT_FINAL)
        # P4.1: revision is a required int (only capture_epoch/display_epoch may be null); unbound -> 0
        assert type(rec["revision"]) is int and rec["revision"] >= 0
        for opt in ("task_id", "attempt_id", "revision", "display_epoch"):
            assert opt in rec
        key = (rec["run_id"], rec["producer"], rec["seq"])
        assert key not in keys
        keys.add(key)
        for field in ("sample_start", "sample_end", "input_bytes", "decode_seq"):
            if field in rec:
                assert type(rec[field]) is int


def dump(records: list[dict]) -> str:
    return "\n".join(json.dumps(r, ensure_ascii=False) for r in records)


def test_records_have_required_fields_contiguous_seq_and_unique_key(engine_factory, sink):
    pcm = speech_like(900)

    async def go():
        eng = await engine_factory([Scenario("x", pcm, text=TEXTS[0], partial_at=((12000, "不是"),)).script()],
                                   sink=sink)
        s = eng.open("s01", "u01", 3)
        await s.preview_local(pcm[: 12000 * 2])
        await s.preview_local(pcm)
        await s.transcribe_local(pcm)
        await s.close()
        await eng.close()
    run(go())
    validate_records(sink.lines)
    kinds = [(r["event"], r["result"]) for r in sink.lines]
    assert kinds == [(EVENT_PARTIAL_FIRST, "ok"), (EVENT_FINAL, "ok")]
    assert sink.lines[0]["capture_epoch"] == 3 and sink.lines[0]["turn_id"] == "u01"
    assert sink.lines[-1]["sample_end"] == len(pcm) // 2 and sink.lines[-1]["sample_start"] == 0
    assert sink.lines[-1]["final_count"] == 1 and sink.lines[-1]["stable_prefix_chars"] >= 0
    assert sink.lines[-1]["engine"] == "contract-double" and sink.lines[-1]["is_double"] is True


def test_events_never_contain_transcripts_audio_or_private_paths(engine_factory, sink, monkeypatch):
    monkeypatch.setenv("USERPROFILE", os.environ.get("USERPROFILE", "C:\\Users\\someone"))
    pcm = speech_like(600)

    async def go():
        eng = await engine_factory([Scenario("x", pcm, text=TEXTS[1]).script(),
                                    Scenario("y", pcm, text=TEXTS[2]).script()], sink=sink)
        for uid, text in (("u01", TEXTS[1]), ("u02", TEXTS[2])):
            s = eng.open("s01", uid, 1)
            await s.transcribe_local(pcm)
            await s.close()
        await eng.close()
    run(go())
    text = dump(sink.lines)
    for secret in TEXTS:
        assert secret not in text
        for piece in secret.split("，"):
            assert piece not in text
    assert "\\" not in text and "/" not in text
    assert "Users" not in text and os.environ.get("USERNAME", "\x00never") not in text


def test_double_forces_level_l1_and_synthetic_source(engine_factory):
    sink = EventSink("r-strict", level="L4", source="physical")   # a host claim the double must override
    pcm = speech_like(300)

    async def go():
        eng = await engine_factory([Scenario("x", pcm, text=TEXTS[1]).script()], sink=sink)
        s = eng.open("s01", "u01", 1)
        await s.transcribe_local(pcm)
        await s.close()
        await eng.close()
    run(go())
    assert sink.lines and all(r["level"] == "L1" and r["source"] == "synthetic" for r in sink.lines)


def test_file_sink_is_exclusive_utf8_and_matches_memory(tmp_path):
    path = tmp_path / "events.jsonl"

    async def go():
        sink = EventSink("r001", path=path, clock_id="host1", error_ns=500000)
        eng = AsrEngine(ContractDecoder([Scenario("x", speech_like(300), text=TEXTS[1]).script()]), sink=sink)
        await eng.warmup()
        s = eng.open("s01", "u01", 1)
        await s.preview_local(speech_like(300))
        await s.transcribe_local(speech_like(300))
        await s.close()
        await eng.close()
        assert sink.closed                               # released by engine.close()
    run(go())
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2                               # partial.first + transcript.final
    on_disk = [json.loads(line) for line in lines]
    assert [r["seq"] for r in on_disk] == [1, 2]
    assert on_disk[0]["clock_id"] == "host1" and on_disk[0]["error_ns"] == 500000
    validate_records(on_disk)
    with pytest.raises(FileExistsError):              # one producer per file: no second appender
        EventSink("r002", path=path)


def test_sink_refuses_leaky_or_invalid_input(tmp_path):
    with pytest.raises(ValueError):
        EventSink("Bad Run")
    with pytest.raises(ValueError):
        EventSink("r001", level="L9")
    with pytest.raises(ValueError):
        EventSink("r001", source="cloud")
    with pytest.raises(ValueError):
        EventSink("r001", error_ns=-1)
    with pytest.raises(ValueError):
        EventSink("r001", clock_id="host\\name")
    sink = EventSink("r001")
    base = dict(session_id="s", turn_id="u", capture_epoch=1, event=EVENT_FINAL)
    with pytest.raises(ValueError):
        sink.emit(**base, result="maybe")
    with pytest.raises(ValueError):
        sink.emit(**base, seq=5)                       # reserved field
    with pytest.raises(ValueError):
        sink.emit(**base, text="不是华东，是华南")        # transcript text (non-ASCII)
    with pytest.raises(ValueError):
        sink.emit(**base, note="open notepad now")        # free text, even in ASCII
    with pytest.raises(ValueError):
        sink.emit(**base, model_dir="D:\\private\\model")
    with pytest.raises(ValueError):
        sink.emit(**base, path="D:/private/model")
    assert sink.lines == []
    assert event_code("device/removed: mic 2") == "device_removed_mic_2"
    assert event_code(None, "closed") == "closed"


def test_unbound_ids_are_null_and_only_the_host_can_bind(engine_factory, sink):
    """E-COMPAT-001: revision defaults to the int 0 when unbound; explicit bind(revision=N) wins."""
    pcm = speech_like(300)

    async def go():
        eng = await engine_factory([Scenario("x", pcm, text=TEXTS[1]).script()], sink=sink)
        s = eng.open("s01", "u01", 1)
        await s.transcribe_local(pcm)
        await s.close()
        s2 = eng.open("s01", "u02", 1)
        with pytest.raises(AsrRejected):
            s2.bind(task_id="../x")
        with pytest.raises(AsrRejected):
            s2.bind(revision=-1)
        s2.bind(task_id="t01", attempt_id="a01", revision=2, display_epoch=None)
        await s2.transcribe_local(pcm)
        await s2.close()
        s3 = eng.open("s01", "u03", 1)
        s3.bind(revision=None)                       # explicit None keeps the P4.1 default 0
        await s3.transcribe_local(pcm)
        await s3.close()
        await eng.close()
    run(go())
    unbound = [r for r in sink.lines if r["turn_id"] == "u01"]
    assert unbound and all(r["task_id"] is None and r["attempt_id"] is None and r["display_epoch"] is None
                           and r["revision"] == 0 and type(r["revision"]) is int for r in unbound)
    bound = [r for r in sink.lines if r["turn_id"] == "u02"]
    assert bound and all(r["task_id"] == "t01" and r["attempt_id"] == "a01" and r["revision"] == 2 for r in bound)
    defaulted = [r for r in sink.lines if r["turn_id"] == "u03"]
    assert defaulted and all(r["revision"] == 0 and type(r["revision"]) is int and r["task_id"] is None
                             for r in defaulted)


def test_emit_revision_is_always_a_non_negative_int():
    sink = EventSink("r001")
    base = dict(session_id="s", turn_id="u", capture_epoch=1, event=EVENT_FINAL, result="ok")
    r0 = sink.emit(**base, ids={"revision": None})
    r1 = sink.emit(**base, ids={"task_id": "t01", "revision": 3})
    with pytest.raises(ValueError):
        sink.emit(**base, ids={"revision": -1})
    with pytest.raises(ValueError):
        sink.emit(**base, ids={"revision": "0"})
    with pytest.raises(ValueError):
        sink.emit(**base, ids={"revision": True})
    assert r0["revision"] == 0 and type(r0["revision"]) is int
    assert r1["revision"] == 3 and r1["task_id"] == "t01"
    assert sink.lines == [r0, r1]


def test_event_results_cover_ok_failed_blocked_and_timeout(engine_factory, sink):
    """Produces the sample set used for samples.jsonl: at least two ok and two non-ok records."""
    pcm = speech_like(400)
    block_revoked = threading.Event()
    block_timeout = threading.Event()

    async def go():
        eng = await engine_factory([
            Scenario("ok", pcm, text=TEXTS[0]).script(),                 # ok partial + ok final
            Scenario("fail", pcm, text="", fail_finish=True).script(),   # failed final
            DoubleScript(text=TEXTS[1], total_samples=len(pcm) // 2, block=block_revoked),   # blocked
            DoubleScript(text=TEXTS[2], total_samples=len(pcm) // 2, block=block_timeout),  # timeout
        ], sink=sink)
        s = eng.open("s01", "u01", 1)
        await s.preview_local(pcm)
        await s.transcribe_local(pcm)
        await s.close()
        s = eng.open("s01", "u02", 1)
        with pytest.raises(AsrFailed):
            await s.transcribe_local(pcm)
        await s.close()
        s = eng.open("s01", "u03", 1)
        task = asyncio.create_task(s.transcribe_local(pcm))
        await until(lambda: s._final_job is not None and s._final_job.started_ns != 0)
        eng.revoke("capture.revoked", capture_epoch=1)                # device revoked mid-decode
        block_revoked.set()
        with pytest.raises(AsrRejected):
            await task
        await s.close()
        s = eng.open("s02", "u01", 2)                                   # another epoch after the revoke
        with pytest.raises(AsrTimeout):
            await s.transcribe_local(pcm, timeout_s=0.05)
        block_timeout.set()
        await until(lambda: s._final_job.settled)
        assert await s.transcribe_local(pcm) == TEXTS[2]                # the late final is delivered once
        await s.close()
        await eng.close()
    run(go())
    validate_records(sink.lines)
    results = [r["result"] for r in sink.lines]
    assert results.count("ok") >= 2
    assert len([r for r in results if r != "ok"]) >= 2
    assert set(results) >= {"ok", "failed", "blocked", "timeout"}
    codes = {r["result"]: r.get("code") for r in sink.lines}
    assert codes["blocked"] == "capture.revoked" and codes["timeout"] == "timeout" and codes["failed"] == "scripted_failure"
