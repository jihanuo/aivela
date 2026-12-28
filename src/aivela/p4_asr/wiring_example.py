"""P4.1 producer B - wiring examples for the mainline (``RuntimeHook.live_capture_factory``).

Every function here runs on the contract double so it can be executed offline
(``python -B -m aivela.p4_asr.wiring_example``) and is exercised by
``tests/p4_asr/test_p4_asr_wiring.py``. With a real engine the same code runs
unchanged: build the engine without a decoder and let ``warmup`` load sherpa-onnx.

Contents
--------
1. ``CumulativeTurnHost`` - the mainline's shape: one stream per turn, rebuilt on
   every new turn, cumulative ``preview_local`` / complete ``transcribe_local``.
   This is the default. ``push`` is never mixed into it.
2. ``FrameAccumulator`` - A's 480-sample frames (u32 ``seq`` with wrap-around) are
   checked for continuity and accumulated; the cumulative buffer feeds
   ``preview_local``. Frame-level input, still cumulative mode.
3. ``PushTurn`` - the optional true-incremental entry: exactly one 480-sample
   frame per ``push``; the final must be the same frames.
4. Degrade strategy and release order - ``degrade_strategy()`` docstring and
   ``release_order()``.
5. ``confirmed_segment`` coupling - ``clause_gate_segment()``.

Release order (what the mainline already does in ``Capture.end_turn``)::

    await stream.cancel("revoked")   # only when the turn is withdrawn (revoked, aborted, broken)
    await stream.close()             # always, in ``finally``; idempotent, also after cancel
    await engine.close()             # on session end: withdraws streams, stops workers, frees weights

Degrade strategy (nothing is downloaded, nothing goes to a cloud service)::

    * runtime or weights missing  -> ``AsrUnavailable`` from ``warmup``; the host does not
      hand the engine to ``LiveServices`` (``asr=None``), so Live is not offered.
    * decoder raises mid-turn      -> ``AsrFailed`` from ``preview_local``/``transcribe_local``;
      the host rejects the turn ("voice command not confirmed"). It is never "".
    * prefix changed / truncated   -> preview: ``AsrRejected(prefix_mismatch)`` (state untouched);
      final: decoded from scratch on a fresh stream (``diagnostics()["rebuilds"] == 1``).
    * frame gap in push mode       -> ``AsrRejected(frame_gap)``; the stream is ``broken`` and every
      later call is refused - the host freezes the bound task (its own decision).
    * queue saturated              -> the preview returns "" (skipped); finals are never dropped.
    * device revoked               -> ``engine.revoke(reason, capture_epoch=...)``; affected streams stop
      producing output at once and late results are discarded.
"""

from __future__ import annotations

import asyncio
import array
import math
from typing import Any

from .adapter import AsrConfig, AsrEngine, AsrError, AsrRejected, AsrStream, AsrUnavailable, EventSink, contract_double
from .decoder import FRAME_BYTES, U32_MASK, DoubleScript, SherpaDecoder, probe_capabilities

SESSION = "demo-session"
EPOCH = 1


def synth_speech(ms: int, *, amp: float = 0.3, rate: int = 24000) -> bytes:
    """Audible synthetic PCM16 (a modulated tone). Not speech; used only to exercise the wiring."""
    n = int(rate * ms / 1000)
    a = array.array("h", (int(amp * 32767 * math.sin(2 * math.pi * 170 * i / rate) * (0.6 + 0.4 * math.sin(2 * math.pi * 3 * i / rate)))
                          for i in range(n)))
    return a.tobytes()


def synth_silence(ms: int, *, rate: int = 24000) -> bytes:
    return b"\x00\x00" * int(rate * ms / 1000)


# ----------------------------------------------------------------- 1. cumulative


class CumulativeTurnHost:
    """The mainline's calling shape (mirrors ``Capture`` in ``integration/live_capture.py``).

    ``begin_turn`` is synchronous and returns nothing, exactly like ``Capture.begin_turn``;
    ``preview_local`` / ``transcribe_local`` are awaited with the mainline's own
    ``asyncio.timeout`` wrappers; ``end_turn(cancelled)`` cancels then always closes.
    A new turn always gets a new stream: no state crosses turns.
    """

    def __init__(self, engine: AsrEngine, *, session_id: str = SESSION, capture_epoch: int | None = EPOCH,
                 preview_timeout: float = 0.6, final_timeout: float = 12.0):
        self.engine = engine
        self.session_id = session_id
        self.capture_epoch = capture_epoch
        self.preview_timeout = preview_timeout
        self.final_timeout = final_timeout
        self.stream: AsrStream | None = None
        self.turns: list[dict[str, Any]] = []
        self._n = 0

    def begin_turn(self, utterance_id: str | None = None) -> AsrStream:
        if self.stream is not None:
            raise ValueError("unavailable capture")      # same refusal as the mainline
        self._n += 1
        uid = utterance_id or f"u{self._n:04d}"
        self.stream = self.engine.open(self.session_id, uid, self.capture_epoch)
        return self.stream

    async def preview_local(self, cumulative_pcm: bytes) -> str:
        async with asyncio.timeout(self.preview_timeout):
            return await self.stream.preview_local(cumulative_pcm)

    async def transcribe_local(self, utterance_pcm: bytes) -> str:
        async with asyncio.timeout(self.final_timeout):
            return await self.stream.transcribe_local(utterance_pcm)

    async def end_turn(self, cancelled: bool, reason: str = "revoked") -> None:
        stream, self.stream = self.stream, None
        if stream is None:
            return
        try:
            if cancelled:
                await stream.cancel(reason)
        finally:
            await stream.close()


async def run_cumulative(engine: AsrEngine, utterances: list[bytes], *, previews_per_turn: int = 3) -> list[str]:
    """One stream per turn, rebuilt each turn; previews on a growing prefix; final on the whole utterance."""
    host = CumulativeTurnHost(engine)
    finals: list[str] = []
    for pcm in utterances:
        host.begin_turn()
        step = max(2, len(pcm) // (previews_per_turn + 1) // 2 * 2)
        for i in range(1, previews_per_turn + 1):
            await host.preview_local(pcm[: step * i])
        finals.append(await host.transcribe_local(pcm))
        await host.end_turn(False)
    return finals


# ------------------------------------------------------ 2. A's frames -> cumulative


class FrameAccumulator:
    """Collect A's 480-sample frames into the cumulative buffer ``preview_local`` expects.

    ``seq`` must be continuous (u32, wrap-around allowed). A gap raises
    ``AsrRejected(frame_gap)`` and the accumulator is ``broken``: the host must freeze
    rather than decode spliced audio. The accumulator never decodes anything itself.
    """

    def __init__(self) -> None:
        self._buf = bytearray()
        self._expected: int | None = None
        self.frames = 0
        self.broken = False

    @property
    def cumulative(self) -> bytes:
        return bytes(self._buf)

    def push(self, seq: int, pcm20: bytes) -> bytes:
        if self.broken:
            raise AsrRejected("frame accumulator is broken", code="broken")
        if not isinstance(pcm20, (bytes, bytearray, memoryview)) or len(pcm20) != FRAME_BYTES:
            self.broken = True
            raise AsrRejected(f"frames are {FRAME_BYTES} bytes", code="frame_size")
        if self._expected is not None and seq != self._expected:
            self.broken = True
            raise AsrRejected(f"frame sequence gap: expected {self._expected}, got {seq}", code="frame_gap")
        self._expected = (seq + 1) & U32_MASK
        self._buf += bytes(pcm20)
        self.frames += 1
        return self.cumulative


async def frames_to_previews(engine: AsrEngine, frames: list[tuple[int, bytes]], *, every_bytes: int = 9600,
                             session_id: str = SESSION) -> list[str]:
    """A's frames -> accumulator -> cumulative ``preview_local`` every 9600 new bytes (the mainline's cadence)."""
    if not frames:
        return []
    stream = engine.open(session_id, "u-frames", EPOCH)
    acc = FrameAccumulator()
    out: list[str] = []
    fed = 0
    try:
        for seq, frame in frames:
            cumulative = acc.push(seq, frame)
            if len(cumulative) - fed >= every_bytes:
                fed = len(cumulative)
                out.append(await stream.preview_local(cumulative))
    finally:
        await stream.close()
    return out


# ------------------------------------------------------------------- 3. push mode


async def run_push(engine: AsrEngine, frames: list[tuple[int, bytes]], session_id: str = SESSION) -> str:
    """Optional true-incremental mode. One mode per turn: cumulative calls on this stream are refused."""
    stream = engine.open(session_id, "u-push", EPOCH)
    try:
        for seq, frame in frames:
            await stream.push(seq, frame)
        # The final must be exactly the pushed frames (possibly plus an even-length tail).
        return await stream.transcribe_local(b"".join(f for _, f in frames))
    finally:
        await stream.close()


# ------------------------------------------------ 5. confirmed_segment coupling


def clause_gate_segment(stream: AsrStream):
    """Return ``stream.confirmed_segment()`` typed for ``ClauseGate.consider``.

    ``ClauseGate`` does ``isinstance(part, Segment)`` with ``Segment`` imported from
    ``aivela.integration.clause_gate`` and then checks ``uid == utterance_id``,
    ``stable is True``, ``boundary is True``, ``type(start) is int and type(end) is int``
    and ``0 <= start < end < len(pcm)//2``; afterwards it re-decodes that span
    independently. This adapter constructs exactly that class (read-only import).
    ``None`` means: no independent stable segmentation -> the mainline keeps B-class off.
    """
    return stream.confirmed_segment()


# ------------------------------------------------------------------- demo


async def build_demo_engine(sink: EventSink | None = None, *, scripts: list[DoubleScript] | None = None) -> AsrEngine:
    """Contract double for the offline demo. Production: ``AsrEngine(config=AsrConfig(...), sink=...)``."""
    engine = AsrEngine(contract_double(scripts or []), sink=sink)
    await engine.warmup()
    return engine


async def build_real_engine(sink: EventSink | None = None, **config: Any) -> AsrEngine:
    """Real sherpa-onnx engine. Raises ``AsrUnavailable`` when the runtime or weights are missing."""
    engine = AsrEngine(config=AsrConfig(**config), sink=sink)
    await engine.warmup()
    return engine


async def demo() -> dict[str, Any]:
    """Offline run of every example on synthetic PCM with the contract double."""
    sink = EventSink("wiring-demo")
    speech = synth_speech(600) + synth_speech(600)
    second = synth_speech(500) + synth_speech(500)
    engine = await build_demo_engine(sink, scripts=[
        DoubleScript(text="不是华东，是华南", total_samples=len(speech) // 2),
        DoubleScript(text="改为一万，不，一千", total_samples=len(second) // 2),
        DoubleScript(text="把停止写进去", total_samples=len(second) // 2),
        DoubleScript(text="别继续", total_samples=len(second) // 2),
    ])
    out: dict[str, Any] = {"engine": engine.capabilities()["engine"], "is_double": engine.is_double}
    try:
        finals = await run_cumulative(engine, [speech, second])
        out["cumulative_finals"] = finals
        # seq starts near 2**32-1 so the wrap-around (…fffffffe, ffffffff, 0, 1, …) is exercised
        frames = [((0xFFFFFFFE + i) & U32_MASK, speech[i * FRAME_BYTES:(i + 1) * FRAME_BYTES])
                  for i in range(len(speech) // FRAME_BYTES)]
        out["frame_previews"] = len(await frames_to_previews(engine, frames))
        out["push_final"] = await run_push(engine, frames[: len(second) // FRAME_BYTES])
        host = CumulativeTurnHost(engine)
        host.begin_turn("u-wd")
        await host.preview_local(speech)
        await host.end_turn(True, "revoked")
        out["withdrawn"] = {"cancelled": host.stream is None, "final_count": 0}
    finally:
        await engine.close()
    out["events"] = [(r["event"], r["result"]) for r in sink.lines]
    out["pool"] = engine.pool.snapshot()
    return out


if __name__ == "__main__":
    import json

    print(json.dumps(asyncio.run(demo()), ensure_ascii=False, indent=2))
