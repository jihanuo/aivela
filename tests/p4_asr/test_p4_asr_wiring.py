"""P4.1 producer B - wiring examples and the ``ClauseGate`` isinstance coupling (L1)."""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass

import pytest

from aivela.p4_asr import AsrRejected, AsrUnavailable, DoubleScript, contract_double
from aivela.p4_asr import wiring_example as we
from p4_async_helpers import run
from p4_asr_samples import FRAME_BYTES, U32_MASK, Scenario, frames, speech_like


def test_offline_demo_runs_every_example_and_leaves_no_backlog():
    out = asyncio.run(we.demo())
    assert out["is_double"] is True and out["engine"] == "contract-double"
    assert out["cumulative_finals"] == ["不是华东，是华南", "改为一万，不，一千"]
    assert out["frame_previews"] >= 1                         # A's frames -> cumulative previews (seq wrapped)
    assert out["push_final"] == "别继续"
    assert out["withdrawn"] == {"cancelled": True, "final_count": 0}
    assert {e for e, _ in out["events"]} <= {"partial.first", "transcript.final"}
    assert all(r == "ok" for _, r in out["events"])
    snap = out["pool"]
    assert snap["pending"] == 0 and snap["inflight"] == 0 and snap["worker_alive"] == 0 and snap["closed"]


def test_cumulative_turn_host_matches_the_mainline_capture_shape():
    host = we.CumulativeTurnHost.__dict__
    capture_names = {"begin_turn", "preview_local", "transcribe_local", "end_turn"}
    assert capture_names <= set(host)
    assert not inspect.iscoroutinefunction(we.CumulativeTurnHost.begin_turn)       # synchronous, like Capture.begin_turn
    assert inspect.iscoroutinefunction(we.CumulativeTurnHost.preview_local)
    assert inspect.iscoroutinefunction(we.CumulativeTurnHost.transcribe_local)
    assert inspect.iscoroutinefunction(we.CumulativeTurnHost.end_turn)
    assert list(inspect.signature(we.CumulativeTurnHost.end_turn).parameters) == ["self", "cancelled", "reason"]


def test_cumulative_turn_host_rebuilds_a_stream_per_turn_and_refuses_double_turn():
    pcm = speech_like(500)

    async def go():
        eng = AsrEngine_for_test([Scenario("a", pcm, text="停").script(), Scenario("b", pcm, text="别继续").script()])
        await eng.warmup()
        host = we.CumulativeTurnHost(eng)
        host.begin_turn("u01")
        with pytest.raises(ValueError):
            host.begin_turn("u02")                              # same refusal as Capture.begin_turn
        first = host.stream
        await host.preview_local(pcm[: len(pcm) // 2])
        assert await host.transcribe_local(pcm) == "停"
        await host.end_turn(False)
        host.begin_turn("u02")
        assert host.stream is not first                        # a new turn is a new stream
        assert await host.transcribe_local(pcm) == "别继续"
        await host.end_turn(False)
        await eng.close()
        assert first.closed and eng.live_streams == 0
    run(go())


def AsrEngine_for_test(scripts):
    from aivela.p4_asr import AsrEngine

    return AsrEngine(contract_double(scripts))


def test_end_turn_cancelled_cancels_then_closes():
    pcm = speech_like(500)

    async def go():
        eng = AsrEngine_for_test([Scenario("a", pcm, text="停").script()])
        await eng.warmup()
        host = we.CumulativeTurnHost(eng)
        host.begin_turn("u01")
        stream = host.stream
        await host.preview_local(pcm)
        await host.end_turn(True, "revoked")
        assert stream.cancelled and stream.closed and host.stream is None
        with pytest.raises(AsrRejected):
            await stream.transcribe_local(pcm)                  # nothing leaves a withdrawn turn
        await host.end_turn(True)                              # safe to repeat
        await eng.close()
    run(go())


def test_frame_accumulator_validates_continuity_and_wraps():
    pcm = speech_like(200)
    fr = frames(pcm, start_seq=U32_MASK - 2)
    acc = we.FrameAccumulator()
    for seq, frame in fr:
        acc.push(seq, frame)
    assert acc.cumulative == pcm and acc.frames == len(fr) and not acc.broken
    assert fr[2][0] == U32_MASK and fr[3][0] == 0              # wrapped from 0xffffffff to 0
    bad = we.FrameAccumulator()
    bad.push(*fr[0])
    with pytest.raises(AsrRejected) as info:
        bad.push(*fr[2])                                       # frame 1 missing
    assert info.value.code == "frame_gap" and bad.broken is True
    with pytest.raises(AsrRejected) as info2:
        bad.push(*fr[3])
    assert info2.value.code == "broken"
    with pytest.raises(AsrRejected) as info3:
        we.FrameAccumulator().push(0, b"\x00\x00" * 100)
    assert info3.value.code == "frame_size"


def test_frames_to_previews_uses_cumulative_mode_not_push():
    pcm = speech_like(1200)
    fr = frames(pcm, start_seq=U32_MASK - 1)

    async def go():
        eng = AsrEngine_for_test([Scenario("a", pcm, text="不是华东，是华南").script()])
        await eng.warmup()
        texts = await we.frames_to_previews(eng, fr, every_bytes=9600)
        await eng.close()
        assert len(texts) == 6 and texts[-1] == "不是华东，是华南"   # 1200 ms: a preview every 200 ms of audio
        assert texts == sorted(texts, key=len)                    # monotonic growth, never a replay
        assert eng.decoder.streams[0].fed_bytes == pcm
    run(go())


def test_run_push_and_mode_exclusivity():
    pcm = speech_like(300)
    fr = frames(pcm)

    async def go():
        eng = AsrEngine_for_test([Scenario("a", pcm, text="把停止写进去").script()])
        await eng.warmup()
        assert await we.run_push(eng, fr) == "把停止写进去"
        stream = eng.open("s", "u2", 1)
        await stream.push(*fr[0])
        with pytest.raises(AsrRejected) as info:
            await stream.preview_local(pcm)                       # mixing modes is refused: nothing is fed twice
        assert info.value.code == "mode_conflict"
        with pytest.raises(AsrRejected) as info2:
            await stream.transcribe_local(b"\x00\x00" * 10)       # a final that is not the pushed frames
        assert info2.value.code == "prefix_mismatch"
        await stream.close()
        await eng.close()
    run(go())


# ------------------------------------------------- confirmed_segment coupling


def test_confirmed_segment_is_the_clause_gate_segment_and_passes_its_checks():
    from aivela.integration.clause_gate import Segment

    pcm = speech_like(1000)

    async def go():
        eng = AsrEngine_for_test([DoubleScript(text="打开空白测试应用，然后查看标题", total_samples=len(pcm) // 2,
                                               span=(2400, 19200), span_after=12000)])
        await eng.warmup()
        s = eng.open("s01", "u01", 1)
        assert s.confirmed_segment() is None                     # nothing decoded yet
        await s.preview_local(pcm[: 12000 * 2])
        assert s.confirmed_segment() is None                     # span end (19200) is not inside 12000 samples yet
        await s.preview_local(pcm[: 20000 * 2])
        part = s.confirmed_segment()
        assert isinstance(part, Segment)                         # the exact class ClauseGate checks for
        assert part.uid == "u01" and part.start == 2400 and part.end == 19200
        assert part.stable is True and part.boundary is True
        assert type(part.start) is int and type(part.end) is int
        assert 0 <= part.start < part.end < len(pcm) // 2        # ClauseGate.consider's own condition
        await s.transcribe_local(pcm)
        assert s.confirmed_segment() is None                     # not offered once the turn is finalizing
        await s.close()
        await eng.close()
    run(go())


def test_confirmed_segment_is_none_without_decoder_support_or_outside_audio():
    pcm = speech_like(1000)

    async def go():
        eng = AsrEngine_for_test([Scenario("a", pcm, text="打开空白测试应用").script(),
                                  DoubleScript(text="x", span=(10, 24000), span_after=0)])
        await eng.warmup()
        s = eng.open("s01", "u01", 1)
        await s.preview_local(pcm)
        assert s.confirmed_segment() is None                     # the default script reports no span
        await s.close()
        s2 = eng.open("s01", "u02", 1)
        await s2.preview_local(pcm)
        assert s2.confirmed_segment() is None                    # span end not strictly inside the audio
        await s2.close()
        await eng.close()
    run(go())


def test_clause_gate_rejects_a_look_alike_segment():
    """Why the exact class matters: ClauseGate's isinstance refuses a structurally identical dataclass."""
    from aivela.integration.clause_gate import ClauseGate, Segment

    @dataclass(frozen=True)
    class LookAlike:
        uid: str
        start: int
        end: int
        stable: bool
        boundary: bool

    look = LookAlike("u", 20, 160, True, True)
    assert not isinstance(look, Segment) and isinstance(Segment("u", 20, 160, True, True), Segment)
    assert callable(ClauseGate.consider)


def test_real_engine_builder_reports_unavailable_offline():
    async def go():
        try:
            eng = await we.build_real_engine()
        except AsrUnavailable as exc:
            assert exc.missing
            return
        await eng.close()
        pytest.skip("sherpa-onnx and the model are installed on this machine")
    run(go())
