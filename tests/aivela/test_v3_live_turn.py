"""V3 live turn loop tests: context resolution → coordinator → cancellable TTS
replies (fake controller/voice; no real mic, desktop or paid model)."""

from __future__ import annotations

import asyncio
import time
import types

import pytest

from aivela.integration.live_coordinator import LiveCoordinator, LiveTurnController
from freefall.audio.streaming import SpeechEvent
from freefall.audio.tts import SynthesisResult, TtsPlaybackService
from freefall.computer_use.context import ContextProjection, Observation

SESSION = types.SimpleNamespace(owner=True, closed=False, origin="s_turn")


class FakeState:
    def __init__(self, task_id, status="running", revision=0):
        self.task_id = task_id
        self.status = status
        self.revision = revision


class FakeController:
    def __init__(self):
        self.states = {}
        self.controls = []

    async def status(self, task_id):
        return {"progress": {"verified": 2, "actions": 3}, "control": {"status": self.states[task_id].status}}

    async def cancel(self, task_id):
        self.controls.append(("cancel", task_id))
        self.states[task_id].status = "cancelled"
        return {"status": "cancelled", "revision": self.states[task_id].revision}

    async def pause(self, task_id):
        self.controls.append(("pause", task_id))
        self.states[task_id].status = "paused"
        return {"status": "paused", "revision": self.states[task_id].revision}


class FakeTaskControl:
    def __init__(self, ctl):
        self.ctl = ctl
        self.calls = []

    async def _control(self, op, request, request_id):
        self.calls.append((op, dict(request)))
        st = self.ctl.states[request["task_id"]]
        if op == "cancel":
            st.status = "cancelled"
        elif op == "pause":
            st.status = "paused"
        elif op == "update":
            st.revision += 1
            st.status = "updating"
        return {"accepted": True, "phase": st.status, "revision": st.revision}


class RecordingTts:
    def __init__(self):
        self.spoken = []
        self.stopped = 0
        self.barged = 0

    async def speak(self, response_id, text):
        self.spoken.append((response_id, text))
        return {"status": "played", "response_id": response_id}

    async def stop(self):
        self.stopped += 1
        return True

    async def barge_in(self):
        self.barged += 1
        return True


def _anchor_obs(proj, *, eid, source, now_ms, names=()):
    proj.update(Observation(
        entity_id=eid, window_id="win_001", source=source, revision=1,
        observed_at_ms=now_ms, valid_until_ms=now_ms + 30000,
        bounds={"x": 10, "y": 20, "w": 100, "h": 30}, coordinate_space="global_physical_px",
        app="Excel", document_id="book1", semantic_names=tuple(names),
    ))


def test_final_annotate_turn_resolves_selection_and_passes_reference():
    async def go():
        from freefall.computer_use.context import ContextProjection, Observation
        proj = ContextProjection()
        now = time.monotonic() * 1000.0
        _anchor_obs(proj, eid="excel:book1:B5", source="selection", now_ms=now, names=("B5", "Total"))
        _anchor_obs(proj, eid="excel:book1:C7", source="pointer", now_ms=now, names=("C7",))
        annotate_calls = []

        async def annotate(instruction, intent, session):
            annotate_calls.append((instruction, intent.as_dict(), session.origin))
            return {"annotation_id": "ann-1", "status": "ok"}

        coord = LiveCoordinator(annotate=annotate)
        tts = RecordingTts()
        turn = LiveTurnController(coord, tts=tts, context=proj)
        turn.anchor = proj.capture_anchor(now_ms=now, window_id="win_001")
        ev = SpeechEvent("s", "u1", 2, "final", "这个公式在哪里？", generation=1)
        out = await turn.handle_speech_event(ev, SESSION)
        assert out["status"] == "ok" and out["intent"] == "annotate"
        assert annotate_calls and annotate_calls[0][1]["references"][0]["entity_id"] == "excel:book1:B5"
        assert out["references"] == ["excel:book1:B5"]
        assert tts.spoken == []  # annotation callback, no spoken reply needed

    asyncio.run(go())


def test_stale_or_missing_deictic_context_asks_and_speaks_clarification():
    async def go():
        proj = ContextProjection()
        annotate_calls = []

        async def annotate(*a, **k):
            annotate_calls.append(1)
            return {"status": "ok"}

        coord = LiveCoordinator(annotate=annotate)
        tts = RecordingTts()
        turn = LiveTurnController(coord, tts=tts, context=proj)
        ev = SpeechEvent("s", "u1", 2, "final", "这个在哪里？", generation=1)
        out = await turn.handle_speech_event(ev, SESSION)
        assert out["status"] == "clarify" and out["reference_status"] == "clarify"
        assert not annotate_calls
        assert tts.spoken and "Which target" in tts.spoken[0][1]
        assert out["response_id"] and out["response_id"].startswith("resp_")

    asyncio.run(go())


def test_status_turn_speaks_reply_and_partial_is_ignored():
    async def go():
        ctl = FakeController()
        ctl.states["t1"] = FakeState("t1", "running", 2)
        tc = FakeTaskControl(ctl)
        coord = LiveCoordinator(controller=ctl, task_control=tc)
        tts = RecordingTts()
        turn = LiveTurnController(coord, tts=tts)
        partial = SpeechEvent("s", "u1", 1, "partial", "进度", generation=1)
        out = await turn.handle_speech_event(partial, SESSION)
        assert out["status"] == "ignored" and tts.spoken == []
        final = SpeechEvent("s", "u1", 2, "final", "进度怎么样了？", generation=1)
        out = await turn.handle_speech_event(final, SESSION)
        assert out["status"] == "ok" and out["intent"] == "query_status"
        assert any("t1 is running" in text for _, text in tts.spoken)
        assert tc.calls == []  # status does not control/pause the task

    asyncio.run(go())


def test_barge_in_cancels_inflight_tts_and_late_audio_never_plays():
    async def go():
        gate = asyncio.Event()

        class SlowTts:
            async def synthesize(self, text):
                await gate.wait()
                return SynthesisResult(pcm=b"\x00\x00" * 20, sample_rate=22050, duration_s=0.01)

        ctl = FakeController()
        ctl.states["t1"] = FakeState("t1", "running", 0)
        tc = FakeTaskControl(ctl)
        coord = LiveCoordinator(controller=ctl, task_control=tc)
        played = []
        svc = TtsPlaybackService(SlowTts(), writer=lambda pcm, label: played.append(label))
        turn = LiveTurnController(coord, tts=svc)
        task = asyncio.create_task(turn.handle_text("进度怎么样了？", SESSION))
        await asyncio.sleep(0.02)
        assert svc.playback.speaking is True
        cancelled = await turn.barge_in()
        assert cancelled is True and svc.playback.speaking is False
        gate.set()
        out = await task
        await asyncio.sleep(0.01)
        assert played == []  # late synthesis did not play
        assert out is not None
        assert svc.cancelled >= 1

    asyncio.run(go())


def test_stop_final_goes_through_fast_control_path_with_spoken_ack():
    async def go():
        ctl = FakeController()
        ctl.states["t1"] = FakeState("t1", "running", 1)
        tc = FakeTaskControl(ctl)
        coord = LiveCoordinator(controller=ctl, task_control=tc)
        tts = RecordingTts()
        turn = LiveTurnController(coord, tts=tts)
        ev = SpeechEvent("s", "u2", 2, "final", "please stop", generation=1)
        out = await turn.handle_speech_event(ev, SESSION)
        assert out["status"] == "ok" and out["intent"] == "cancel"
        assert tc.calls[-1][0] == "cancel" and ctl.states["t1"].status == "cancelled"
        assert any("Stopping" in text for _, text in tts.spoken)

    asyncio.run(go())
