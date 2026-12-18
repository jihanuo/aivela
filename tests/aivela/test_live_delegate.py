"""P3: the OpenCode backend behind the Live delegate hook — one note per
completion, verified facts only, "state to verify" when it cannot be known."""

import asyncio
from types import SimpleNamespace

from aivela.integration.live import OpenCodeDelegate, make_live_agent
from aivela.runtime.opencode.backend import OpenCodeBackend
from aivela.tasks.journal import TaskJournal
from freefall.clock import SessionClock
from freefall.live.agent import NativeDelegate
from freefall.live.fake import FakeLiveBackend

from opencode_fakes import FakeClient


class NoteBackend(FakeLiveBackend):
    def __init__(self):
        super().__init__()
        self.notes: list[str] = []

    async def send_text(self, text: str) -> None:
        self.notes.append(text)


def session():
    return SimpleNamespace(clock=SessionClock(), emit=AsyncMockEmit(), emit_media=None, live=None)


class AsyncMockEmit:
    def __init__(self):
        self.calls = []

    async def __call__(self, *a, **k):
        self.calls.append((a, k))


def journal_for(tmp_path):
    from freefall.tasks import TaskStore

    store = TaskStore(tmp_path / "tasks.sqlite")
    journal = TaskJournal(store.db, path=tmp_path / "tasks.sqlite")
    journal.migrate()
    return journal, store


def test_the_delegate_waits_on_the_backend_completion_and_notes_once(tmp_path):
    async def run():
        journal, store = journal_for(tmp_path)
        client = FakeClient()
        backend = OpenCodeBackend(client)
        delegate = OpenCodeDelegate(backend, journal)
        s = session()
        agent = make_live_agent(s, NoteBackend(), None, None, planner_backend="opencode", opencode_backend=backend, journal=journal)
        result = await agent.tool_task("delegate", text="write 10 records")
        tid = result["task_id"]
        assert result["state"] == "running"
        # Verified progress is counted from the journal, not from the model.
        sid = backend._state(tid).session_id
        journal.record_prepared("a1", tid, 0, "act:type", "field", {"count": 1})
        journal.mark_executing("a1")
        journal.mark_succeeded("a1", {"result_count": 1})
        journal.mark_verified("a1", {"written": 1})
        await asyncio.sleep(0.02)
        assert agent.backend.notes == []  # no note before the end
        client.emit(sid, "session.idle")
        await asyncio.sleep(0.05)
        assert agent.backend.notes == ["[Freefall note] Delegated task #oc_1 ended (done): verified actions: 1"]
        # A repeated idle changes nothing: one completion, one note.
        client.emit(sid, "session.idle")
        await asyncio.sleep(0.02)
        assert len(agent.backend.notes) == 1
        status = await agent.tool_task("status")
        assert status["ok"] and status["tasks"][0]["status"] == "done"
        assert status["tasks"][0]["progress"] == "verified actions: 1"
        await agent.tool_task("stop")
        assert agent.delegate.notes_sent == [tid]
        await backend.close()
        store.close()

    asyncio.run(run())


def test_a_lost_stream_says_the_state_is_to_verify(tmp_path):
    async def run():
        client = FakeClient()
        backend = OpenCodeBackend(client)
        delegate = OpenCodeDelegate(backend)
        s = session()
        agent = make_live_agent(s, NoteBackend(), None, None, planner_backend="opencode", opencode_backend=backend)
        result = await agent.tool_task("delegate", text="write 10 records")
        sid = backend._state(result["task_id"]).session_id
        client.end_stream(sid)  # the server went away mid-turn
        await asyncio.sleep(0.05)
        assert len(agent.backend.notes) == 1
        assert "ended (unknown): state to verify" in agent.backend.notes[0]
        await backend.close()

    asyncio.run(run())


def test_cancel_interrupts_the_running_task():
    async def run():
        client = FakeClient()
        backend = OpenCodeBackend(client)
        delegate = OpenCodeDelegate(backend)
        s = session()
        agent = make_live_agent(s, NoteBackend(), None, None, planner_backend="opencode", opencode_backend=backend)
        result = await agent.tool_task("delegate", text="write 10 records")
        await agent.tool_task("stop")
        assert len(client.interrupts) == 1
        state = backend._state(result["task_id"])
        assert state.status == "interrupted" and state.completion.is_set()
        await backend.close()

    asyncio.run(run())


def test_the_native_path_is_the_default_and_injects_nothing():
    async def run():
        agent = make_live_agent(session(), NoteBackend(), None, None)
        assert isinstance(agent.delegate, NativeDelegate)
        # An OpenCode backend given with the native path is not used.
        client = FakeClient()
        backend = OpenCodeBackend(client)
        agent2 = make_live_agent(session(), NoteBackend(), None, None, planner_backend="native", opencode_backend=backend)
        assert isinstance(agent2.delegate, NativeDelegate)
        await backend.close()

    asyncio.run(run())


def test_the_opencode_path_requires_a_backend():
    import pytest

    with pytest.raises(ValueError, match="needs opencode_backend"):
        make_live_agent(session(), NoteBackend(), None, None, planner_backend="opencode")
    with pytest.raises(ValueError, match="native or opencode"):
        make_live_agent(session(), NoteBackend(), None, None, planner_backend="other")
