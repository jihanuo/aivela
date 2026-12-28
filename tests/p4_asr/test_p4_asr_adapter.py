"""P4.1 producer B - adapter contracts (L1: synthetic PCM + contract double).

Covers: silence, noise, short/long, two speakers, amount homophones, dates,
mixed English/Chinese, mid-way retraction, repeated prefix (no replay),
cross-turn isolation, cancel, out-of-order input, broken frames, device revoke
(output 0), blocked decode, late final undeliverable, one valid final per turn,
failure never masquerades as silence, no background backlog, input length and
sample ranges.
"""

from __future__ import annotations

import asyncio
import threading

import pytest

from aivela.p4_asr import (
    AsrConfig, AsrEngine, AsrFailed, AsrRejected, AsrUnavailable, ContractDecoder, DoubleScript,
)
from p4_async_helpers import run, until
from p4_asr_samples import U32_MASK, Scenario, frames, noise, scenario, silence, speech_like


def fed_total(engine) -> int:
    return sum(len(s.fed) for s in engine.decoder.streams)


# ------------------------------------------------------------- cumulative mode


def test_cumulative_feeds_only_new_bytes_and_final_covers_everything(engine_factory):
    pcm1, pcm2 = speech_like(500), speech_like(500) + speech_like(500)

    async def go():
        eng = await engine_factory([Scenario("x", pcm2, text="不是华东，是华南").script()])
        s = eng.open("s01", "u01", 1)
        assert await s.preview_local(pcm1) == "不是华东"
        assert await s.preview_local(pcm2) == "不是华东，是华南"
        final = await s.transcribe_local(pcm2)
        await s.close()
        ds = eng.decoder.streams[0]
        assert final == "不是华东，是华南"
        assert ds.fed_bytes == pcm2                    # every input byte reached the decoder exactly once
        assert ds.feeds == 2 and ds.decodes == 2 and ds.finishes == 1
        assert s.final_count == 1
        d = s.diagnostics()
        assert d["final_count"] == 1 and d["accepted_bytes"] == len(pcm2)
        assert d["sample_end"] == len(pcm2) // 2 and d["sample_start"] == 0
    run(go())


def test_repeated_prefix_is_not_replayed(engine_factory):
    pcm = speech_like(700)

    async def go():
        eng = await engine_factory([Scenario("x", pcm, text="停").script()])
        s = eng.open("s01", "u01", 1)
        for _ in range(5):
            assert await s.preview_local(pcm) == "停"
        ds = eng.decoder.streams[0]
        await s.close()
        assert ds.decodes == 1                         # five identical previews, one decode
        assert ds.fed_bytes == pcm
    run(go())


def test_out_of_order_preview_is_rejected_and_feeds_nothing(engine_factory):
    long_pcm = speech_like(600)
    short_pcm = long_pcm[: len(long_pcm) // 2]
    changed = b"\x01\x00" + long_pcm[2:]

    async def go():
        eng = await engine_factory([Scenario("x", long_pcm, text="停").script()])
        s = eng.open("s01", "u01", 1)
        await s.preview_local(long_pcm)
        for bad in (short_pcm, changed):                 # truncated, then changed prefix
            with pytest.raises(AsrRejected) as info:
                await s.preview_local(bad)
            assert info.value.code == "prefix_mismatch"
        ds = eng.decoder.streams[0]
        await s.close()
        assert ds.fed_bytes == long_pcm and ds.feeds == 1   # nothing spliced, nothing replayed
        assert s.diagnostics()["accepted_bytes"] == len(long_pcm)
    run(go())


@pytest.mark.parametrize("bad", [b"\x00", b"\x00\x01\x02", "abc", None, 123])
def test_invalid_pcm_rejected_before_feeding(engine_factory, bad):
    pcm = speech_like(300)

    async def go():
        eng = await engine_factory([Scenario("x", pcm, text="停").script()])
        s = eng.open("s01", "u01", 1)
        with pytest.raises(AsrRejected) as info:
            await s.preview_local(bad)
        assert info.value.code == "invalid_pcm"
        assert eng.decoder.streams == []                 # rejected input created no decoder work
        assert await s.preview_local(b"") == ""          # empty is valid: nothing to decode
        await s.close()
    run(go())


def test_oversize_rejected(engine_factory):
    big = speech_like(100) * 201                         # 20.1 s: over the 960000 byte budget

    async def go():
        eng = await engine_factory([])
        s = eng.open("s01", "u01", 1)
        assert len(big) > AsrConfig().max_utterance_bytes
        for call in (s.preview_local(big), s.transcribe_local(big)):
            with pytest.raises(AsrRejected) as info:
                await call
            assert info.value.code == "oversize"
        await s.close()
        assert eng.decoder.streams == []
    run(go())


def test_final_idempotent_and_one_valid_final_per_turn(engine_factory):
    pcm = speech_like(600)

    async def go():
        eng = await engine_factory([Scenario("x", pcm, text="把停止写进去").script()])
        s = eng.open("s01", "u01", 1)
        f1, f2 = await asyncio.gather(s.transcribe_local(pcm), s.transcribe_local(pcm))
        assert f1 == f2 == "把停止写进去"
        assert await s.transcribe_local(pcm) == "把停止写进去"
        ds = eng.decoder.streams[0]
        assert s.final_count == 1 and ds.finishes == 1
        with pytest.raises(AsrRejected) as info:
            await s.transcribe_local(pcm + speech_like(100))   # a different final for the same turn
        assert info.value.code == "final_conflict"
        assert s.final_count == 1
        await s.close()
    run(go())


def test_final_never_reuses_a_partial(engine_factory):
    pcm = speech_like(900)

    async def go():
        sc = Scenario("x", pcm, text="打开空白测试应用", partial_at=((len(pcm) // 2, "打开"),),
                      final_text="不对，别打开空白测试应用")
        eng = await engine_factory([sc.script()])
        s = eng.open("s01", "u01", 1)
        assert await s.preview_local(pcm) == "打开"       # the last partial is incomplete
        assert await s.transcribe_local(pcm) == "不对，别打开空白测试应用"
        await s.close()
        assert s.final_count == 1
        assert s.diagnostics()["retractions"] == 1
    run(go())


def test_silence_returns_empty_without_decoding(engine_factory):
    pcm = silence(800)

    async def go():
        eng = await engine_factory([Scenario("x", pcm, text="不应出现").script()])
        s = eng.open("s01", "u01", 1)
        assert await s.preview_local(pcm) == ""
        assert await s.transcribe_local(pcm) == ""
        await s.close()
        assert eng.decoder.streams == []                 # silence never creates a decoder stream
        d = s.diagnostics()
        assert d["code"] == "silence" and d["silence"] is True and d["decoded"] is False
        assert s.final_count == 1
    run(go())


def test_noise_without_text_is_no_text_not_silence(engine_factory):
    pcm = noise(900)

    async def go():
        eng = await engine_factory([scenario("noise").script()])
        s = eng.open("s01", "u01", 1)
        assert await s.transcribe_local(pcm) == ""
        await s.close()
        d = s.diagnostics()
        assert d["code"] == "no_text" and d.get("silence") is not True and d["decoded"] is True
        assert d["audible"] is True
    run(go())


@pytest.mark.parametrize("name", [
    "short", "long", "amount_homophone", "date", "mixed", "retract_midway",
    "negative_stop", "negative_write_stop", "negative_amount", "correction_region",
])
def test_scenario_finals_keep_negations_numbers_corrections_verbatim(engine_factory, name):
    sc = scenario(name)

    async def go():
        eng = await engine_factory([sc.script()])
        s = eng.open("s01", "u01", 1)
        final = await s.transcribe_local(sc.pcm)
        await s.close()
        assert final == sc.text                            # no rewrite of negatives, numbers, units, pronouns
        assert eng.decoder.streams[0].fed_bytes == sc.pcm
    run(go())


def test_decoder_failure_raises_and_is_never_silence(engine_factory, sink):
    pcm = speech_like(900)

    async def go():
        eng = await engine_factory([scenario("fail").script()], sink=sink)
        s = eng.open("s01", "u01", 1)
        with pytest.raises(AsrFailed) as info:
            await s.transcribe_local(pcm)
        assert info.value.code == "scripted_failure"
        await s.close()
        assert s.final_count == 0                          # a failed final is not a valid final
        final_events = [r for r in sink.lines if r["event"] == "transcript.final"]
        assert final_events and final_events[-1]["result"] == "failed"
        assert final_events[-1]["code"] == "scripted_failure"
    run(go())


def test_text_too_long_is_refused_not_truncated(engine_factory):
    pcm = speech_like(500)

    async def go():
        eng = await engine_factory([Scenario("x", pcm, text="不要删除" * 1200).script()])
        s = eng.open("s01", "u01", 1)
        with pytest.raises(AsrFailed) as info:
            await s.transcribe_local(pcm)
        assert info.value.code == "text_too_long"
        await s.close()
    run(go())


# ------------------------------------------------------------- cancellation


def test_cancel_discards_late_final_and_blocks_all_output(engine_factory, sink):
    pcm = speech_like(900)
    block = threading.Event()

    async def go():
        eng = await engine_factory([DoubleScript(text="打开空白测试应用", total_samples=len(pcm) // 2, block=block)],
                             sink=sink)
        s = eng.open("s01", "u01", 1)
        task = asyncio.create_task(s.transcribe_local(pcm))
        await asyncio.sleep(0.05)
        assert await s.cancel("revoked") is True
        block.set()
        with pytest.raises(AsrRejected) as info:
            await task
        assert info.value.code == "cancelled"
        assert s.final_count == 0
        for coro in (s.preview_local(pcm), s.transcribe_local(pcm)):
            with pytest.raises(AsrRejected) as info2:
                await coro
            assert info2.value.code == "cancelled"
        assert await s.close() is None                     # close after cancel is safe
        assert await s.close() is None
        assert await s.cancel("again") is False
        snap = eng.pool.snapshot()
        assert snap["discarded"] == 1 and snap["inflight"] == 0 and snap["pending"] == 0
        blocked = [r for r in sink.lines if r["event"] == "transcript.final" and r["result"] == "blocked"]
        assert blocked and blocked[0]["delivered"] is False
    run(go())


def test_broken_stream_old_final_is_undeliverable(engine_factory, sink):
    """A final in flight when the stream is closed (e.g. the mainline's 12 s timeout) is never delivered."""
    pcm = speech_like(900)
    block = threading.Event()

    async def go():
        eng = await engine_factory([DoubleScript(text="打开", total_samples=len(pcm) // 2, block=block)], sink=sink)
        s = eng.open("s01", "u01", 1)
        task = asyncio.create_task(s.transcribe_local(pcm))
        await asyncio.sleep(0.05)
        await s.close()
        block.set()
        with pytest.raises(AsrRejected) as info:
            await task
        assert info.value.code == "closed"
        assert s.final_count == 0
        await asyncio.sleep(0)
        assert [r for r in sink.lines if r["event"] == "transcript.final" and r["result"] == "ok"] == []
        blocked = [r for r in sink.lines if r["event"] == "transcript.final" and r["result"] == "blocked"]
        assert blocked and blocked[0]["code"] == "closed"
    run(go())


def test_close_without_cancel_releases_turn_and_is_idempotent(engine_factory):
    pcm = speech_like(400)

    async def go():
        eng = await engine_factory([Scenario("x", pcm, text="停").script()])
        s = eng.open("s01", "u01", 1)
        await s.transcribe_local(pcm)
        await s.close()
        await s.close()
        assert s.closed and not s.cancelled
        with pytest.raises(AsrRejected) as info:
            await s.preview_local(pcm)
        assert info.value.code == "closed"
    run(go())


def test_device_revoke_outputs_zero(engine_factory, sink):
    pcm = speech_like(900)
    block = threading.Event()

    async def go():
        eng = await engine_factory([DoubleScript(text="打开", total_samples=len(pcm) // 2, block=block)], sink=sink)
        s = eng.open("s01", "u01", 7)
        task = asyncio.create_task(s.transcribe_local(pcm))
        await asyncio.sleep(0.05)
        assert eng.revoke("capture.revoked", capture_epoch=7) == 1
        block.set()
        with pytest.raises(AsrRejected):
            await task
        assert s.final_count == 0 and s.cancelled is True
        with pytest.raises(AsrRejected) as info:
            await s.preview_local(speech_like(200))
        assert info.value.code in ("cancelled", "identity")
        with pytest.raises(AsrRejected) as info2:
            eng.open("s01", "u02", 7)                     # the revoked epoch cannot open new turns
        assert info2.value.code == "identity"
        with pytest.raises(AsrRejected) as info3:
            eng.open("s02", "u01", 7)
        assert info3.value.code == "identity"
        assert eng.open("s02", "u02", 8) is not None      # another epoch is unaffected
        await s.close()
        assert eng.pool.snapshot()["discarded"] == 1
        assert [r for r in sink.lines if r["result"] == "ok" and r["turn_id"] == "u01"] == []
    run(go())


def test_revoke_from_another_thread_is_thread_safe(engine_factory):
    pcm = speech_like(600)

    async def go():
        eng = await engine_factory([Scenario("x", pcm, text="停").script()])
        s = eng.open("s01", "u01", 3)
        await s.preview_local(pcm[: len(pcm) // 2])
        n = await asyncio.to_thread(eng.revoke, "device/removed", capture_epoch=3)
        assert n == 1
        assert s.cancelled is True                           # the flag is set before revoke() returns
        await until(lambda: eng.live_streams == 0)           # loop-side cleanup runs afterwards
        with pytest.raises(AsrRejected):
            await s.transcribe_local(pcm)
        await s.close()
    run(go())


# ------------------------------------------------------------- push mode


def test_push_mode_continuous_with_u32_wraparound(engine_factory):
    pcm = speech_like(700)
    fr = frames(pcm, start_seq=U32_MASK - 1)

    async def go():
        eng = await engine_factory([Scenario("x", pcm, text="停").script()])
        s = eng.open("s01", "u01", 1)
        for seq, frame in fr:
            await s.push(seq, frame)
        final = await s.transcribe_local(pcm)
        await s.close()
        assert final == "停" and s.mode == "push"
        assert eng.decoder.streams[0].fed_bytes == pcm
        assert fr[1][0] == U32_MASK and fr[2][0] == 0       # ...ffffffff -> 0 counts as continuous
    run(go())


def test_push_gap_breaks_stream_and_refuses_final(engine_factory):
    fr = frames(speech_like(600))
    pcm = b"".join(f for _, f in fr)

    async def go():
        eng = await engine_factory([Scenario("x", pcm, text="停").script()])
        s = eng.open("s01", "u01", 1)
        await s.push(*fr[0])
        with pytest.raises(AsrRejected) as info:
            await s.push(*fr[2])                          # frame 1 is missing
        assert info.value.code == "frame_gap"
        assert s.broken is True
        with pytest.raises(AsrRejected) as info2:
            await s.push(*fr[3])
        assert info2.value.code == "broken"
        with pytest.raises(AsrRejected) as info3:
            await s.transcribe_local(pcm)                 # the old final is undeliverable
        assert info3.value.code == "broken"
        await s.close()
        assert s.final_count == 0
        assert eng.decoder.streams[0].fed_bytes == fr[0][1]   # only the frame before the gap was fed
    run(go())


def test_push_validates_frame_size_and_seq(engine_factory):
    fr = frames(speech_like(200))

    async def go():
        eng = await engine_factory([])
        s = eng.open("s01", "u01", 1)
        with pytest.raises(AsrRejected) as info:
            await s.push(0, b"\x00\x00" * 100)
        assert info.value.code == "frame_size"
        with pytest.raises(AsrRejected) as info2:
            await s.push(-1, fr[0][1])
        assert info2.value.code == "invalid_seq"
        with pytest.raises(AsrRejected) as info3:
            await s.push(2 ** 32, fr[0][1])
        assert info3.value.code == "invalid_seq"
        assert eng.decoder.streams == []
        await s.close()
    run(go())


def test_mode_conflict_refuses_double_feeding(engine_factory):
    pcm = speech_like(500)
    fr = frames(pcm)

    async def go():
        eng = await engine_factory([Scenario("x", pcm, text="停").script()])
        s = eng.open("s01", "u01", 1)
        await s.preview_local(pcm)
        with pytest.raises(AsrRejected) as info:
            await s.push(*fr[0])
        assert info.value.code == "mode_conflict"
        assert eng.decoder.streams[0].fed_bytes == pcm       # nothing fed twice
        await s.close()
        s2 = eng.open("s01", "u02", 1)
        await s2.push(*fr[0])
        with pytest.raises(AsrRejected) as info2:
            await s2.preview_local(pcm)
        assert info2.value.code == "mode_conflict"
        assert eng.decoder.streams[1].fed_bytes == fr[0][1]
        await s2.close()
    run(go())


def test_final_after_prefix_change_is_rebuilt_from_scratch(engine_factory):
    a = speech_like(700, seed=2)
    b = speech_like(700, seed=3)

    async def go():
        eng = await engine_factory([Scenario("x", b, text="别继续").script()])
        s = eng.open("s01", "u01", 1)
        await s.preview_local(a)
        final = await s.transcribe_local(b)
        await s.close()
        assert final == "别继续" and s.rebuilds == 1
        assert len(eng.decoder.streams) == 2
        assert eng.decoder.streams[0].fed_bytes == a         # the old stream is left alone
        assert eng.decoder.streams[1].fed_bytes == b         # the fresh stream decodes the whole final input
        assert eng.decoder.streams[1].finishes == 1
    run(go())


def test_identity_mismatch_rejected(engine_factory):
    pcm = speech_like(300)

    async def go():
        eng = await engine_factory([Scenario("x", pcm, text="停").script()])
        s = eng.open("s01", "u01", 1)
        with pytest.raises(AsrRejected) as info:
            s.check_identity(session_id="other")
        assert info.value.code == "identity"
        with pytest.raises(AsrRejected) as info2:
            await s.preview_local(pcm, capture_epoch=2)
        assert info2.value.code == "identity"
        with pytest.raises(AsrRejected) as info3:
            eng.open("s01", "u01", 1)                       # duplicate turn
        assert info3.value.code == "duplicate_turn"
        with pytest.raises(AsrRejected) as info4:
            eng.open("s01", "u02", 2)                      # same session, another epoch while one is open
        assert info4.value.code == "identity"
        with pytest.raises(AsrRejected) as info5:
            eng.open("", "u09", 1)
        assert info5.value.code == "identity"
        assert eng.decoder.streams == []
        await s.close()
        s2 = eng.open("s01", "u02", 2)                     # after close a new epoch is fine
        await s2.close()
    run(go())


# ------------------------------------------------------------- isolation / backlog


def test_cross_turn_isolation_late_result_never_reaches_next_turn(engine_factory):
    """隔轮污染: turn 1 is still decoding when turn 2 starts; nothing of turn 1 leaks into turn 2."""
    a, b = speech_like(600, seed=1), speech_like(600, seed=2)
    block = threading.Event()

    async def go():
        eng = await engine_factory([
            DoubleScript(text="打开空白测试应用", total_samples=len(a) // 2, block=block),
            Scenario("y", b, text="别继续").script(),
        ])
        s1 = eng.open("s01", "u01", 1)
        t1 = asyncio.create_task(s1.preview_local(a))
        await asyncio.sleep(0.05)
        await s1.cancel("superseded")
        block.set()
        with pytest.raises(AsrRejected):
            await t1
        s2 = eng.open("s01", "u02", 1)
        assert await s2.preview_local(b) == "别继续"
        assert await s2.transcribe_local(b) == "别继续"
        await s1.close()
        await s2.close()
        assert eng.decoder.streams[0].fed_bytes == a
        assert eng.decoder.streams[1].fed_bytes == b        # turn 2 only ever saw its own PCM
        assert s2.final_count == 1 and s1.final_count == 0
    run(go())


def test_two_concurrent_sessions_do_not_cross(engine_factory):
    """双讲 (two overlapping speakers = two concurrent streams): each gets its own hypothesis."""
    a, b = speech_like(700, seed=3), speech_like(700, seed=4)
    block = threading.Event()

    async def go():
        eng = await engine_factory(by_key={
            "sA/u01": DoubleScript(text="不是华东，是华南", total_samples=len(a) // 2, block=block),
            "sB/u01": DoubleScript(text="改为一万，不，一千", total_samples=len(b) // 2),
        })
        sa = eng.open("sA", "u01", 1)
        sb = eng.open("sB", "u01", 1)
        ta = asyncio.create_task(sa.transcribe_local(a))
        await asyncio.sleep(0.03)
        tb = asyncio.create_task(sb.transcribe_local(b))
        block.set()
        fa, fb = await asyncio.gather(ta, tb)
        await sa.close()
        await sb.close()
        assert fa == "不是华东，是华南" and fb == "改为一万，不，一千"
        assert eng.decoder.streams[0].fed_bytes == a and eng.decoder.streams[1].fed_bytes == b
    run(go())


def test_engine_close_leaves_no_background_backlog(engine_factory):
    async def go():
        eng = await engine_factory([Scenario("x", speech_like(300), text="停").script() for _ in range(12)])
        for i in range(12):
            s = eng.open("s01", f"u{i:03d}", 1)
            await s.preview_local(speech_like(300, seed=i + 1))
            await s.transcribe_local(speech_like(300, seed=i + 1))
            await s.close()
        assert eng.live_streams == 0
        await eng.close()
        snap = eng.pool.snapshot()
        assert snap["pending"] == 0 and snap["inflight"] == 0 and snap["worker_alive"] == 0 and snap["slots"] == 0
        assert snap["closed"] is True
        await eng.close()                                   # idempotent
    run(go())


def test_timeout_raises_and_late_final_is_delivered_once_on_retry(engine_factory, sink):
    pcm = speech_like(600)
    block = threading.Event()

    async def go():
        eng = await engine_factory([DoubleScript(text="别继续", total_samples=len(pcm) // 2, block=block)], sink=sink)
        s = eng.open("s01", "u01", 1)
        task = asyncio.create_task(s.transcribe_local(pcm, timeout_s=0.05))
        with pytest.raises(AsrFailed) as info:
            await task
        assert info.value.code == "timeout"
        block.set()
        await until(lambda: s._final_job.settled)         # the job finishes late and caches its result
        assert s.final_count == 1
        assert await s.transcribe_local(pcm) == "别继续"    # idempotent: the cached final, no second decode
        assert eng.decoder.streams[0].finishes == 1
        await s.close()
        results = [r["result"] for r in sink.lines if r["event"] == "transcript.final"]
        assert results == ["timeout", "ok"]
    run(go())


# ------------------------------------------------------------- engine lifecycle


def test_engine_without_decoder_is_unavailable_not_a_crash():
    async def go():
        eng = AsrEngine()                                    # would need sherpa-onnx + weights
        try:
            await eng.warmup()
        except AsrUnavailable as exc:
            assert exc.code == "unavailable" and exc.missing
            assert eng.state == "unavailable"
            assert eng.capabilities()["status"] == "unavailable"
            with pytest.raises(AsrUnavailable):
                eng.open("s", "u", 1)
            with pytest.raises(AsrUnavailable):
                await eng.warmup()
        else:
            pytest.skip("sherpa-onnx and the model are installed on this machine")
        await eng.close()
    run(go())


def test_warmup_is_idempotent_and_open_requires_warmup():
    eng = AsrEngine(ContractDecoder([]))
    with pytest.raises(AsrRejected) as info:
        eng.open("s", "u", 1)
    assert info.value.code == "not_warmed"

    async def go():
        a = await eng.warmup()
        b = await eng.warmup()
        assert a == b and a["status"] == "ready" and a["is_double"] is True
        with pytest.raises(AsrRejected) as info2:
            await eng.warmup(AsrConfig(max_utterance_s=10))
        assert info2.value.code == "rewarm"
        assert (await eng.warmup(AsrConfig()))["status"] == "ready"   # the same config is fine
        await eng.close()
        with pytest.raises(AsrRejected):
            await eng.warmup()
    run(go())


def test_capabilities_declare_the_double(engine_factory):
    async def go():
        eng = await engine_factory([])
        caps = eng.capabilities()
        await eng.close()
        assert caps["is_double"] is True and caps["engine"] == "contract-double"
        assert caps["input"] == {"sample_rate": 24000, "frame_samples": 480, "frame_bytes": 960,
                                 "max_utterance_s": 20.0, "max_utterance_bytes": 960000, "encoding": "PCM16LE mono"}
        assert caps["modes"] == ["cumulative", "push"] and caps["events"] == ["partial.first", "transcript.final"]
    run(go())
